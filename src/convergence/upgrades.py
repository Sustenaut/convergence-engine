"""The nightly upgrade check: a candidate image of a pull request's head, run against a copy of
last night's backup, as an operation the engine starts by itself (approvals.operate_automatic).

A state repository declares it in `upgrade-checks.json`, beside state.json, so turning it on is
a reviewed pull request:

    {"version": 1,
     "checks": {"Sustenaut/auth": {"unit": "auth", "need": "pg.database:postgres",
                                   "image": "ghcr.io/sustenaut/sustenaut-auth", "candidates": "auth-candidate",
                                   "proofs": "auth-proofs", "window": "01:00-04:00",
                                   "account": "upgrade-check", "deadline_minutes": 180}}}

Inside a declaration's window (UTC), once per head: each open pull request whose head is a branch
of the repository itself (a fork's has no candidate: `candidates` runs on push alone, never for a
fork), whose `candidates` workflow made `<image>:candidate-<sha>` and whose `proofs` workflow passed
on that head, gets a run of the need's operation `upgrade-check` with that image. One at a time,
across every declaration: a second waits for the next round. The run is the unit's Job, stripped
(jobs.job_manifest): the declared account, no credentials of the namespace's, no GitHub token, the
declaration's deadline. pubdeploy runs `operate upgrade-check IMAGE --read-only`, which refuses
unless the need type marks it read: two gates, the declaration and the type.

Each head's row is journaled (head `convergence.upgrade-checks`): the pull request, head, image,
run, the declaration's commit, and at the end the outcome and the facts pg-backup printed (`fact:`
lines: the backup and its time, the live and candidate image ids). The head gets the commit status
`upgrade-on-backup`: pending while it runs, then success ("passed"), failure ("failed") or error
("could not run: see run"), never more (the repository is public), its link the run page, which
only the role convergence reads. A head that could not run is tried again the next night; a person
may ask any head again (POST /runs/ID/again), on the next round inside the window.

The Job gets no GitHub token, so it checks out only a public repository: a declared repository
must be public (auth is).

At start, a row still open whose run has ended (the engine restarted while it ran) or is gone is
closed as error, and its status says so.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from .approvals import JournalRefused

FILE = "upgrade-checks.json"
KIND = "upgrade-check"
HEAD = "convergence.upgrade-checks"
CONTEXT = "upgrade-on-backup"
KEEP = 400  # rows kept in the journal's head document
EVERY = 300.0  # how often the loop looks, in seconds
FACT = re.compile(r"(?:^|; )fact: (\S+) ([^;]*)")
WINDOW = re.compile(r"([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)")
SAYS = {"success": "passed", "failure": "failed", "error": "could not run: see run", "pending": "running"}


@dataclass(frozen=True)
class Declaration:
    repository: str
    unit: str
    need: str
    image: str
    candidates: str
    proofs: str
    window: tuple[int, int]  # minutes after midnight UTC: from, to
    account: str
    deadline_minutes: int

    def open_at(self, moment: float) -> bool:
        return open_at(self.window, moment)


def open_at(window: tuple[int, int], moment: float) -> bool:
    now = time.gmtime(moment)
    minute = now.tm_hour * 60 + now.tm_min
    start, end = window
    return start <= minute < end if start < end else minute >= start or minute < end


def read(engine: Any, file: str, parse: Callable[[str, str], list[Any]], says: Callable[[str], None]) -> tuple[list[Any], str, bool]:
    """What every state repository declares in `file`, the commit each was read at, and whether that is
    all: False when a clone or its file could not be read, or a file does not parse, which is said and
    declares nothing. A clone that has no such file declares nothing, and is read."""
    found: list[Any] = []
    commits = []
    whole = True
    for repository in engine.settings.states:
        clone = engine.clones.path(repository)
        with engine.clones.held(repository):  # git takes a file away before it writes the new one
            try:
                text = (clone / file).read_text(encoding="utf-8")
            except OSError as e:
                whole = whole and isinstance(e, FileNotFoundError) and clone.is_dir()
                continue
            try:
                found += parse(text, f"{repository}/{file}")
            except ValueError as e:
                says(str(e))
                whole = False
                continue
            ran = engine.clones.runner(["git", "rev-parse", "HEAD"], clone, engine.clones.base_env, 30)
        commits.append(f"{repository}@{ran.stdout.strip()}")
    return found, " ".join(commits), whole


def declarations(text: str, where: str = FILE) -> list[Declaration]:
    """Every declaration in the file; a ValueError says what is wrong with it."""
    try:
        data = json.loads(text)
    except ValueError:
        raise ValueError(f"{where} is not JSON") from None
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("checks"), dict):
        raise ValueError(f'{where} is not {{"version": 1, "checks": {{...}}}}')
    found = []
    for repository, entry in sorted(data["checks"].items()):
        fields = ("unit", "need", "image", "candidates", "proofs", "window", "account")
        if (not isinstance(entry, dict) or not all(isinstance(entry.get(k), str) and entry[k] for k in fields)
                or not isinstance(entry.get("deadline_minutes"), int) or not 10 <= entry["deadline_minutes"] <= 360):
            raise ValueError(f"{where}: {repository} needs {', '.join(fields)} and deadline_minutes (10 to 360)")
        window = WINDOW.fullmatch(entry["window"])
        if window is None:
            raise ValueError(f"{where}: {repository}'s window is not HH:MM-HH:MM")
        h1, m1, h2, m2 = (int(x) for x in window.groups())
        found.append(Declaration(repository, entry["unit"], entry["need"], entry["image"], entry["candidates"],
                                 entry["proofs"], (h1 * 60 + m1, h2 * 60 + m2), entry["account"],
                                 entry["deadline_minutes"]))
    return found


def facts(said: str) -> dict[str, str]:
    """The `fact: KEY VALUE` lines of what the operation printed, as pubdeploy's executor keeps them."""
    return {k: v.strip() for k, v in FACT.findall(said)}


def outcome(run: Any, need_name: str) -> str:
    """The status a run's end gives its head: success when its need ended ready (passed), failure
    when the operation found the candidate wrong, error when it could not run or was lost."""
    need = run.needs.get(need_name)
    if run.state == "done" and need is not None and need.state == "ready":
        return "success"
    if need is not None and need.state == "failed" and not need.result.startswith("executor lost"):
        return "failure"
    return "error"


class GitHub:
    """What the check asks of GitHub, through the engine's Caller (proposals.GitHub.call): open pull
    requests and workflow runs with the rounds' token, a status with one minted for it."""

    def __init__(self, github: Any, read_token: Callable[[], str], status_token: Callable[[str], str]):
        self.github, self.read_token, self.status_token = github, read_token, status_token

    def heads(self, repository: str) -> list[tuple[int, str]]:
        """Each open pull request's number and head sha, for heads on the repository's own branches."""
        pulls = self.github.call(self.read_token(), "GET", f"/repos/{repository}/pulls?state=open&per_page=100") or []
        return [(int(p["number"]), str(p["head"]["sha"])) for p in pulls
                if ((p.get("head") or {}).get("repo") or {}).get("full_name") == repository]

    def passed(self, repository: str, sha: str, workflow: str) -> bool:
        """Whether the workflow's latest run on that head succeeded."""
        found = self.github.call(self.read_token(), "GET",
                                 f"/repos/{repository}/actions/runs?head_sha={quote(sha)}&per_page=100") or {}
        runs = [r for r in found.get("workflow_runs") or [] if r.get("path") == f".github/workflows/{workflow}.yml"]
        latest = max(runs, key=lambda r: str(r.get("created_at") or ""), default=None)
        return latest is not None and latest.get("conclusion") == "success"

    def status(self, repository: str, sha: str, state: str, url: str) -> None:
        token = self.status_token(repository.split("/", 1)[1])
        self.github.call(token, "POST", f"/repos/{repository}/statuses/{quote(sha)}", operation="status",
                         body={"state": state, "context": CONTEXT, "description": SAYS[state], "target_url": url})


class Upgrades:
    def __init__(self, approvals: Any, runs: Any, engine: Any, github: Any, ledger: Any, *, site: str = "",
                 log: Callable[[str], None] = print, clock: Callable[[], float] = time.time):
        self.approvals, self.runs, self.engine, self.github, self.ledger = approvals, runs, engine, github, ledger
        self.site, self.log, self.clock = site, log, clock
        self.rows: list[dict[str, Any]] = []
        self.lock = threading.RLock()
        self.first: Callable[[], str] = lambda: ""  # why another restore goes first (drills.py), asked under the lock
        self.threads: list[threading.Thread] = []
        runs.ended_hooks.append(self.ended)

    # --- The journal

    def start(self) -> None:
        """The rows, from the head; an open one whose run ended or is gone is closed as error."""
        document = self.ledger.load() or {}
        self.rows = list(document.get("rows") or [])
        for row in [r for r in self.rows if r["state"] == "started"]:
            run = self.runs.runs.get(row["run"])
            if run is None:
                self._close(row, "error", {}, "its run is gone: the engine restarted")
            elif run.ended:
                self._judge(run)

    def _write(self) -> None:
        try:
            self.ledger.append({"schema": 1, "rows": self.rows[-KEEP:]})
        except JournalRefused as e:
            self.log(f"convergence: upgrade check: the journal refused a row ({e})")

    # --- Each round

    def declared(self) -> tuple[list[Declaration], str]:
        """The declarations of every state repository, and the commit each was read at."""
        return read(self.engine, FILE, declarations, lambda said: self.log(f"convergence: upgrade check: {said}"))[:2]

    def running(self) -> dict[str, Any] | None:
        return next((r for r in self.rows if r["state"] == "started"), None)

    def tick(self) -> str:
        """One look: the run it started, or why none."""
        found, commit = self.declared()
        now = self.clock()
        open_ = [d for d in found if d.open_at(now)]
        if not open_:
            return "no declaration's window is open"
        with self.lock:
            if self.running() is not None:
                return "a check is running"
            if other := self.first():
                return other
        for declaration in open_:
            try:
                started = self._one(declaration, commit, now)
            except Exception as e:  # noqa: BLE001 - said, and looked at again next round
                self.log(f"convergence: upgrade check: {declaration.repository}: GitHub could not be read "
                         f"({type(e).__name__})")
                continue
            if started:
                return started
        return "no head to check"

    def _one(self, declaration: Declaration, commit: str, now: float) -> str:
        for number, sha in self.github.heads(declaration.repository):
            if self._seen(declaration.repository, sha, now):
                continue
            if not (self.github.passed(declaration.repository, sha, declaration.candidates)
                    and self.github.passed(declaration.repository, sha, declaration.proofs)):
                continue
            return self._start(declaration, number, sha, commit, now)
        return ""

    def night(self, moment: float) -> str:
        """The night a moment belongs to: the day the window opened (a window past midnight UTC)."""
        return time.strftime("%Y-%m-%d", time.gmtime(moment - 12 * 3600))

    def _seen(self, repository: str, sha: str, now: float) -> bool:
        """Whether the head was checked: a row that is not an error of an earlier night, or asked again."""
        rows = [r for r in self.rows if r["repository"] == repository and r["head"] == sha]
        if not rows or rows[-1].get("again"):
            return False
        last = rows[-1]
        return not (last["state"] == "error" and last["night"] != self.night(now))

    def _start(self, declaration: Declaration, number: int, sha: str, commit: str, now: float) -> str:
        image = f"{declaration.image}:candidate-{sha}"
        operation = {"kind": KIND, "need": declaration.need, "address": image, "account": declaration.account}
        row = {"repository": declaration.repository, "pr": number, "head": sha, "image": image,
               "declaration": commit, "night": self.night(now),
               "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))}
        with self.lock:  # GitHub was asked outside it, so a drill may have begun since
            if other := self.first():
                return other
            taken = self.approvals.operate_automatic(declaration.repository, declaration.unit, operation, commit,
                                                     declaration.deadline_minutes * 60)
            row.update({"run": "", "state": "error", "why": taken} if isinstance(taken, str) else
                       {"run": taken.id, "state": "started"})
            self.rows.append(row)
            self._write()
        if isinstance(taken, str):
            self.log(f"convergence: upgrade check: {declaration.repository}#{number}: not started: {taken}")
            return ""
        self._status(row, "pending")
        self.log(f"convergence: upgrade check: {declaration.repository}#{number} {sha[:12]}: run {taken.id}")
        return taken.id

    def _status(self, row: dict[str, Any], state: str) -> None:
        url = f"{self.site}/runs/{row['run']}" if row["run"] else self.site
        try:
            self.github.status(row["repository"], row["head"], state, url)
        except Exception as e:  # noqa: BLE001 - the row keeps the outcome, and says the status is missing
            self.log(f"convergence: upgrade check: {row['repository']} {row['head'][:12]}: status {state} not "
                      f"set ({type(e).__name__})")
            with self.lock:
                row["status_not_set"] = f"{state} ({type(e).__name__})"
                self._write()

    # --- A run's end

    def ended(self, run: Any) -> None:
        """A run's end (Runs.ended_hooks): an automatic upgrade check's is judged in a thread of its own."""
        if run.operation.get("kind") != KIND or not run.operation.get("automatic"):
            return
        thread = threading.Thread(target=self._judge, args=(run,), daemon=True, name=f"upgrade check {run.id}")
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
        self._close(row, outcome(run, run.operation["need"]), facts(need.result if need is not None else ""),
                    "" if run.state == "done" else run.state)

    def _close(self, row: dict[str, Any], state: str, found: dict[str, str], why: str) -> None:
        with self.lock:
            row.update(state=state, facts=found, ended_at=time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                                         time.gmtime(self.clock())))
            if why:
                row["why"] = why
            self._write()
        self._status(row, state)

    # --- A person

    def again(self, run_id: str) -> str:
        """A person's ask to check a run's head again: "" when it counted, else why not."""
        with self.lock:
            row = next((r for r in reversed(self.rows) if r["run"] == run_id), None)
            if row is None:
                return "that run is not an upgrade check"
            if row["state"] == "started":
                return "it is still running"
            latest = [r for r in self.rows if r["repository"] == row["repository"] and r["head"] == row["head"]][-1]
            latest["again"] = True
            self._write()
        return ""

    def loop(self, stop: threading.Event, every: float = EVERY) -> None:  # pragma: no cover - the pod's thread
        while not stop.wait(every):
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 - looked at again next time
                self.log(f"convergence: upgrade check: {type(e).__name__}: {e}")
