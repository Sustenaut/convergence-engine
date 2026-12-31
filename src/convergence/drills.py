"""Drills: the newest backup of a service's database, restored beside it, checked and deleted, as an
operation the engine starts by itself once in a while, or a person at once.

A state repository declares it in `drills.json`, beside state.json, so turning it on is a reviewed
pull request:

    {"version": 1,
     "drills": {"Sustenaut/auth": {"unit": "auth", "need": "pg.database:postgres", "account": "upgrade-check",
                                   "every_days": 30, "window": "01:00-02:30", "deadline_minutes": 60}}}

The run is the unit's Job, stripped as an upgrade check's is (upgrades.py, jobs.job_manifest): the
declared account, no credentials of the namespace's, no GitHub token, the declaration's deadline. It
is that for a person's press too, whose press is the approval. pubdeploy runs `operate drill latest
--read-only`, which refuses unless the need type marks it read.

By itself: inside the window (UTC), when no drill passed in `every_days`, once a night. By a person:
the job `backup.drill` of the console, at any time.

Drills and upgrade checks restore into the same scratch namespace, so one of them runs at a time,
across every declaration, and a drill that is due goes first: it takes minutes, a check may take
hours. Both look and start under one lock, which is the upgrade checks'.

Each drill's row is journaled (head `convergence.drills`): who asked, the run, and at the end the
outcome, why, and the facts pg-backup printed (the slot, the base backup and its time, `until`, the
last commit the copy has, which is missing when nothing was written after the base backup, and the
seconds). The same document keeps when each declaration was first read, so that a restart doesn't
begin its days anew.

What a walk sends to observability (facts.py) gets one row more for a unit with a declaration: the
need `drill:NAME` of type `pg.drill`, `drift` from a drill that failed until one passes, or when none
passed in `every_days` and LATE days more, else `ready`. Observability's rule says it to people.
"""

from __future__ import annotations

import calendar
import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .approvals import JournalRefused
from .freezes import Refused
from .services import value
from .upgrades import EVERY, WINDOW, Upgrades, facts, open_at, outcome, read

FILE = "drills.json"
KIND = "drill"
HEAD = "convergence.drills"
JOB = "backup.drill"
DATABASE = "pg.database"  # the need type that offers the operation
KEEP = 400  # rows kept in the journal's head document
LATE = 10  # days past every_days without one that passed, before it is said to people
SLACK = 12 * 3600  # a drill that passed late one night is due again that night `every_days` later, not the next
DAY = 24 * 3600
ISO = "%Y-%m-%dT%H:%M:%SZ"
FIELDS = {"unit", "need", "account", "every_days", "window", "deadline_minutes"}


@dataclass(frozen=True)
class Declaration:
    repository: str
    unit: str
    need: str
    account: str
    every_days: int
    window: tuple[int, int]  # minutes after midnight UTC: from, to
    deadline_minutes: int

    @property
    def value(self) -> str:
        return value(self.repository, self.unit)


def declarations(text: str, where: str = FILE) -> list[Declaration]:
    """Every declaration in the file; a ValueError says what is wrong with it."""
    try:
        data = json.loads(text)
    except ValueError:
        raise ValueError(f"{where} is not JSON") from None
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("drills"), dict):
        raise ValueError(f'{where} is not {{"version": 1, "drills": {{...}}}}')
    found = []
    for repository, entry in sorted(data["drills"].items()):
        def number(name: str, low: int, high: int, entry: Any = entry) -> bool:
            return type(entry.get(name)) is int and low <= entry[name] <= high
        if (not isinstance(entry, dict) or set(entry) != FIELDS
                or not all(isinstance(entry[k], str) and entry[k] for k in ("unit", "need", "account", "window"))
                or not number("every_days", 1, 90) or not number("deadline_minutes", 10, 360)):
            raise ValueError(f"{where}: {repository} needs unit, need, account, window, every_days (1 to 90) and "
                             "deadline_minutes (10 to 360), and nothing else")
        window = WINDOW.fullmatch(entry["window"])
        if window is None:
            raise ValueError(f"{where}: {repository}'s window is not HH:MM-HH:MM")
        h1, m1, h2, m2 = (int(x) for x in window.groups())
        found.append(Declaration(repository, entry["unit"], entry["need"], entry["account"], entry["every_days"],
                                 (h1 * 60 + m1, h2 * 60 + m2), entry["deadline_minutes"]))
    return found


def why(said: str) -> str:
    """Why a drill did not pass, from what its need's result says: `NEED: STATE: DRILL FAILED: why; fact: ...`."""
    first = said.split("; ", 1)[0]
    parts = first.split(": ", 2)
    first = parts[2] if len(parts) == 3 and parts[1] in ("ready", "drift", "unknown", "blocked", "missing") else first
    return first.removeprefix("DRILL FAILED: ")


def _at(text: str) -> float:
    return calendar.timegm(time.strptime(text, ISO))


class Drills:
    def __init__(self, approvals: Any, runs: Any, engine: Any, ledger: Any, upgrades: Upgrades, *,
                 log: Callable[[str], None] = print, clock: Callable[[], float] = time.time):
        self.approvals, self.runs, self.engine, self.ledger, self.upgrades = approvals, runs, engine, ledger, upgrades
        self.log, self.clock = log, clock
        self.rows: list[dict[str, Any]] = []
        self.first: dict[str, str] = {}  # when each declaration was first read, by its unit
        self.lock = upgrades.lock  # one restore at a time: both look and start under it
        self.threads: list[threading.Thread] = []
        upgrades.first = self.ahead
        engine.more_facts.append(self.states)
        runs.ended_hooks.append(self.ended)

    # --- The journal

    def start(self) -> None:
        """The rows, from the head; an open one whose run ended or is gone is closed."""
        document = self.ledger.load() or {}
        self.rows, self.first = list(document.get("rows") or []), dict(document.get("first") or {})
        for row in [r for r in self.rows if r["state"] == "started"]:
            run = self.runs.runs.get(row["run"])
            if run is None:
                self._close(row, "error", {}, "its run is gone: the engine restarted")
            elif run.ended:
                self._judge(run)

    def _write(self) -> None:
        try:
            self.ledger.append({"schema": 1, "rows": self.rows[-KEEP:], "first": self.first})
        except JournalRefused as e:
            self.log(f"convergence: drill: the journal refused a row ({e})")

    # --- What is declared, and what is due

    def declared(self) -> tuple[list[Declaration], str]:
        """The declarations of every state repository, and the commit each was read at. One not seen
        before is kept with the time. One that is gone is forgotten, but only when every file was read:
        else one bad look would begin its days anew, and nobody would hear that none ever passed."""
        found, commit, whole = read(self.engine, FILE, declarations, lambda said: self.log(f"convergence: drill: {said}"))
        with self.lock:
            units = {d.value for d in found} | (set() if whole else set(self.first))
            if units != set(self.first):
                now = time.strftime(ISO, time.gmtime(self.clock()))
                self.first = {unit: self.first.get(unit, now) for unit in sorted(units)}
                self._write()
        return found, commit

    def _of(self, unit: str) -> list[dict[str, Any]]:
        return [r for r in self.rows if value(r["repository"], r["unit"]) == unit]

    def _passed(self, unit: str) -> dict[str, Any] | None:
        return next((r for r in reversed(self._of(unit)) if r["state"] == "success"), None)

    def due(self, declaration: Declaration, now: float) -> bool:
        """Whether no drill passed in its days."""
        passed = self._passed(declaration.value)
        return passed is None or now - _at(passed["ended_at"]) >= declaration.every_days * DAY - SLACK

    def _tonight(self, declaration: Declaration, now: float) -> bool:
        """Whether the engine is to start one now: due, inside the window, and not tried by itself this night."""
        night = self.upgrades.night(now)
        return (open_at(declaration.window, now) and self.due(declaration, now)
                and not any(r["night"] == night for r in self._of(declaration.value) if not r["by"]))

    def running(self) -> dict[str, Any] | None:
        return next((r for r in self.rows if r["state"] == "started"), None)

    def ahead(self) -> str:
        """Why no upgrade check starts now, or ""; asked under the lock (upgrades.py)."""
        if self.running() is not None:
            return "a drill is running"
        now = self.clock()
        return "a drill is due first" if any(self._tonight(d, now) for d in self.declared()[0]) else ""

    # --- Starting one

    def tick(self) -> str:
        """One look: the run it started, or why none."""
        found, commit = self.declared()
        now = self.clock()
        with self.lock:
            tonight = [d for d in found if self._tonight(d, now)]
            if not tonight:
                return "no drill is due now"
            if busy := self._busy():
                return busy
            for declaration in tonight:
                row = self._start(declaration, commit, now, "")
                if row["run"]:
                    return row["run"]
        return "no drill could be started"

    def begin(self, unit: str, by: str) -> str:
        """A person's drill of a unit, at once: the id of its run. Refused says why not."""
        found, commit = self.declared()
        with self.lock:
            declaration = next((d for d in found if d.value == unit), None)
            if declaration is None:
                raise Refused("No state repository declares a drill of that")
            if busy := self._busy():
                raise Refused(f"{busy[0].upper()}{busy[1:]}, and only one restore runs at a time. "
                              "See it under Jobs, Runs, and try again when it has ended.")
            row = self._start(declaration, commit, self.clock(), by)
        if not row["run"]:
            raise Refused(row["why"][0].upper() + row["why"][1:])
        return row["run"]

    def _busy(self) -> str:
        for what, row in (("a drill", self.running()), ("an upgrade check", self.upgrades.running())):
            if row is not None:
                return f"{what} of {row['repository'].split('/')[-1]} is running"
        return ""

    def _start(self, declaration: Declaration, commit: str, now: float, by: str) -> dict[str, Any]:
        operation = {"kind": KIND, "need": declaration.need, "address": "latest", "account": declaration.account}
        taken = self.approvals.operate_automatic(declaration.repository, declaration.unit, operation, commit,
                                                 declaration.deadline_minutes * 60, by=by)
        row = {"repository": declaration.repository, "unit": declaration.unit, "by": by, "declaration": commit,
               "night": self.upgrades.night(now), "started_at": time.strftime(ISO, time.gmtime(now))}
        if isinstance(taken, str):
            row.update(run="", state="error", why=taken, ended_at=row["started_at"])
        else:
            row.update(run=taken.id, state="started")
        self.log(f"convergence: drill of {declaration.repository}: {row['run'] or 'not started: ' + row['why']}")
        if row["run"] or not by:  # a press that could not start is told to who pressed, and changes nothing
            self.rows.append(row)
            self._write()
        return row

    # --- A run's end

    def ended(self, run: Any) -> None:
        """A run's end (Runs.ended_hooks): a drill's is judged in a thread of its own."""
        if run.operation.get("kind") != KIND:
            return
        thread = threading.Thread(target=self._judge, args=(run,), daemon=True, name=f"drill {run.id}")
        self.threads = [t for t in self.threads if t.is_alive()]
        self.threads.append(thread)
        thread.start()

    def wait(self, timeout: float = 10.0) -> None:
        while self.threads:
            self.threads.pop(0).join(timeout)

    def _judge(self, run: Any) -> None:
        with self.lock:
            row = next((r for r in reversed(self.rows) if r["run"] == run.id and r["state"] == "started"), None)
        if row is None:
            return
        need = run.needs.get(run.operation["need"])
        said = need.result if need is not None else ""
        state = outcome(run, run.operation["need"])
        self._close(row, state, facts(said), "" if state == "success" else why(said) or f"its run is {run.state}")

    def _close(self, row: dict[str, Any], state: str, found: dict[str, str], reason: str) -> None:
        with self.lock:
            row.update(state=state, facts=found, ended_at=time.strftime(ISO, time.gmtime(self.clock())))
            if reason:
                row["why"] = reason
            self._write()

    # --- What people and observability see

    def job(self) -> dict[str, Any]:
        """The catalogue's job (catalogue.py)."""
        found = self.declared()[0]
        return {"id": JOB, "title": "Try a backup", "area": "health", "permission": "needs-heal", "care": "changes",
                "help": "Restores the newest backup of a service's database beside it, checks what is in it, and deletes "
                        "it again. The engine does it by itself too, once in a while.",
                "words": ["drill", "restore", "database", "postgres", "archive"], "cancel": "none", "when": "", "next": "",
                "blocked": "" if found else "No state repository declares a drill.",
                "asks": [{"name": "unit", "kind": "choice", "label": "Of", "help": "", "options": [
                    {"value": d.value, "label": d.repository.split("/")[-1], "max": {}} for d in found]}],
                "question": {"title": "Try the backup of {unit}?", "confirm": "Try it", "note": "",
                             "lines": ["The newest backup is restored beside the live database, checked and deleted.",
                                       "The live database is not touched.",
                                       "It takes some minutes. One that needs 15 or more has failed."]}}

    def of(self, repository: str, unit: str, needs: list[dict[str, Any]]) -> dict[str, Any] | None:
        """What Health says of a unit's backup (services.py); None for a unit with no such database.

            {"every_days": 30, "due": false, "last": ROW, "passed": ROW,
             "job": {"id": "backup.drill", "values": {...}, "blocked": ""}}

        A ROW is {state, at, by, run, why, slot, backup, until, seconds}, or null. `every_days` is 0 and
        `job` null for one that no state repository declares."""
        if not any(n["type"] == DATABASE for n in needs):
            return None
        name = value(repository, unit)
        declaration = next((d for d in self.declared()[0] if d.value == name), None)
        with self.lock:
            rows, passed = self._of(name), self._passed(name)
            busy = self._busy()
        return {"every_days": declaration.every_days if declaration else 0,
                "due": declaration is not None and self.due(declaration, self.clock()),
                "last": _shown(rows[-1]) if rows else None, "passed": _shown(passed) if passed else None,
                "job": {"id": JOB, "values": {"unit": name}, "blocked": busy[:1].upper() + busy[1:]}
                if declaration else None}

    def late(self, declaration: Declaration) -> bool:
        """Whether people are to be told: one failed and none passed since, or none passed for too long."""
        rows = self._of(declaration.value)
        passed = self._passed(declaration.value)
        since = rows[rows.index(passed) + 1:] if passed else rows
        begun = _at(passed["ended_at"] if passed else self.first[declaration.value])
        return any(r["state"] == "failure" for r in since) \
            or self.clock() - begun > (declaration.every_days + LATE) * DAY

    def states(self, document: dict[str, Any]) -> list[dict[str, Any]]:
        """A walk's needs of this module's own, for facts.py: the drill of a declared unit's database."""
        of = document["service"]
        found = [d for d in self.declared()[0] if d.value == value(of["repository"], of["unit"])]
        with self.lock:
            return [{"id": f"drill:{d.need.partition(':')[2]}", "type": "pg.drill", "name": d.need.partition(":")[2],
                     "grade": "manual", "state": "drift" if self.late(d) else "ready"} for d in found]

    def loop(self, stop: threading.Event, every: float = EVERY) -> None:  # pragma: no cover - the pod's thread
        while not stop.wait(every):
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 - looked at again next time
                self.log(f"convergence: drill: {type(e).__name__}: {e}")


def _shown(row: dict[str, Any]) -> dict[str, Any]:
    kept = row.get("facts") or {}
    return {"state": row["state"], "at": row.get("ended_at") or row["started_at"], "by": row["by"], "run": f"heal:{row['run']}" if row["run"] else "",
            "why": row.get("why", ""), "slot": kept.get("slot", ""), "backup": kept.get("backup_time", ""),
            "until": kept.get("until", ""), "seconds": int(kept["seconds"]) if kept.get("seconds", "").isdigit() else None}
