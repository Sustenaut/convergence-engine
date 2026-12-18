"""Fleet runs: the fleet-wide workflows a state repository's `fleet-runs.json` asks the engine to
start, at their times or when a file they name changes, instead of GitHub's `schedule:`, which
starts them hours late. The file's shape, and when a run falls due, are pubfleet's
(`pubfleet.fleet_runs`): this reads it, decides, dispatches and journals.

    {"version": 1, "runs": {"nightly": {"workflow": "Sustenaut/release-controlplane/.github/workflows/fleet-nightly.yml",
                                        "inputs": {}, "at": ["02:41"], "late_after_minutes": 360}}}

Every EVERY seconds the loop looks:

- One row per start, through the journal (head `convergence.fleet-runs`), never GitHub's run
  list alone: GitHub does not show a dispatched run's inputs, so its list can't tell one run's
  start from another's on the same workflow, or the engine's from a person's. A due time with
  no row gets the row first, written to storage before the dispatch, so a restart between the
  two never dispatches twice. Then the dispatch, with a token minted for that one repository
  with `actions: write` alone, used once and not kept. Then, on later looks, the run's id: the
  first run of that workflow created at or after the row, by event `workflow_dispatch` and the
  engine's App, that no other row has; then its status and conclusion.
- One run in flight per workflow: GitHub's concurrency group keeps one running and only one
  pending, and a third silently cancels the pending one. So a due time waits while a row of the
  same workflow is open or GitHub shows a run of it queued or in progress (a person's own
  dispatch too), and tries again on the next look until its `late_after_minutes` run out; then
  it is journaled `skipped`, and said. A run GitHub cancelled is journaled `cancelled` and its
  time stays open, so it is started again while it may be.
- `when.changed`: the blob of each named file at the state repository's main. The first one
  seen is only noted; a different one later starts the run, once per blob.

A person's Run now (POST /fleet-runs/NAME/run, the role convergence) starts a run with the
declared inputs only, journaled with their email; it is refused while that workflow has a run
in flight, and is no time's start, so the next time still runs.
"""

from __future__ import annotations

import datetime
import json
import threading
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from pubfleet.fleet_runs import due, problems, slots

from .approvals import JournalRefused

FILE = "fleet-runs.json"
HEAD = "convergence.fleet-runs"
KEEP = 500  # rows kept in the journal's head document
EVERY = 60.0  # how often the loop looks, in seconds
LOST = 600.0  # a dispatch with no run found after this long is journaled lost
TRIES = 3  # dispatches of one time, at most, a cancelled or refused one included
OPEN = ("dispatching", "dispatched", "queued", "in_progress", "waiting", "requested", "pending")
RETRY = ("cancelled", "not-started")  # a time's row that does not end the time; lost might have run


def _iso(moment: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(moment))


def _epoch(text: str) -> float:
    return datetime.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.UTC).timestamp()


def _utc(moment: float) -> datetime.datetime:
    return datetime.datetime.fromtimestamp(moment, datetime.UTC)


def parts(workflow: str) -> tuple[str, str]:
    """OWNER/REPO and the workflow's file name, from OWNER/REPO/.github/workflows/FILE."""
    owner, repo, rest = workflow.split("/", 2)
    return f"{owner}/{repo}", rest.rsplit("/", 1)[1]


class GitHub:
    """What fleet runs ask of GitHub, through the engine's Caller (proposals.GitHub.call): a workflow's
    runs and a repository's default branch with the rounds' token, a dispatch with one minted for it."""

    def __init__(self, github: Any, read_token: Callable[[], str], dispatch_token: Callable[[str], str]):
        self.github, self.read_token, self.dispatch_token = github, read_token, dispatch_token

    def default_branch(self, repository: str) -> str:
        found = self.github.call(self.read_token(), "GET", f"/repos/{repository}") or {}
        return str(found.get("default_branch") or "main")

    def runs(self, repository: str, file: str) -> list[dict[str, Any]]:
        """The workflow's latest runs: id, status, conclusion, created_at, event, who started it, link."""
        found = self.github.call(self.read_token(), "GET",
                                 f"/repos/{repository}/actions/workflows/{quote(file)}/runs?per_page=30") or {}
        return [{"id": int(r["id"]), "status": str(r.get("status") or ""), "conclusion": str(r.get("conclusion") or ""),
                 "created_at": str(r.get("created_at") or ""), "event": str(r.get("event") or ""),
                 "actor": str((r.get("triggering_actor") or r.get("actor") or {}).get("login") or ""),
                 "url": str(r.get("html_url") or "")}
                for r in found.get("workflow_runs") or []]

    def dispatch(self, repository: str, file: str, ref: str, inputs: dict[str, str]) -> None:
        token = self.dispatch_token(repository.split("/", 1)[1])
        self.github.call(token, "POST", f"/repos/{repository}/actions/workflows/{quote(file)}/dispatches",
                         operation="dispatch", body={"ref": ref, "inputs": inputs})


class FleetRuns:
    def __init__(self, engine: Any, github: Any, ledger: Any, *, app: str, site: str = "",
                 log: Callable[[str], None] = print, clock: Callable[[], float] = time.time):
        self.engine, self.github, self.ledger, self.app, self.site = engine, github, ledger, app, site
        self.log, self.clock = log, clock
        self.rows: list[dict[str, Any]] = []
        self.blobs: dict[str, str] = {}  # NAME:PATH -> the blob last seen at main
        self.since = ""  # when this engine first looked: no time before it is skipped
        self.problem = ""  # why the file could not be read, for the page
        self.lock = threading.RLock()

    # --- The journal

    def start(self) -> None:
        document = self.ledger.load() or {}
        self.rows = list(document.get("rows") or [])
        self.blobs = dict(document.get("blobs") or {})
        self.since = str(document.get("since") or _iso(self.clock()))

    def _write(self) -> None:
        try:
            self.ledger.append({"schema": 1, "since": self.since, "blobs": self.blobs, "rows": self.rows[-KEEP:]})
        except JournalRefused as e:
            raise JournalRefused(f"the fleet-runs journal refused a row ({e})") from None

    # --- The file

    def declared(self) -> dict[str, dict[str, Any]]:
        """Every run of every state repository's file, by name, each with where and at which commit it
        was declared; a file that can't be used is said, and its runs left out."""
        found: dict[str, dict[str, Any]] = {}
        said = []
        for repository in self.engine.settings.states:
            clone = self.engine.clones.path(repository)
            try:
                text = (clone / FILE).read_text(encoding="utf-8")
            except OSError:
                continue
            try:
                block = json.loads(text)
            except ValueError:
                said.append(f"{repository}/{FILE} is not JSON")
                continue
            wrong = problems(block)
            owner = repository.split("/")[0].lower()
            wrong += [f"run {n}: {r['workflow']} is not {owner}'s" for n, r in (block.get("runs") or {}).items()
                      if not wrong and r["workflow"].split("/")[0].lower() != owner]
            if wrong:
                said.append(f"{repository}/{FILE}: {'; '.join(wrong)}")
                continue
            commit = self._git(repository, "rev-parse", "HEAD")
            for name, run in block["runs"].items():
                if name in found:
                    said.append(f"{repository}/{FILE}: run {name} is declared twice; the first one stands")
                    continue
                found[name] = {**run, "state": repository, "commit": f"{repository}@{commit}"}
        self.problem = " ".join(said)
        for line in said:
            self.log(f"convergence: fleet runs: {line}")
        return found

    def _git(self, repository: str, *args: str) -> str:
        clone = self.engine.clones.path(repository)
        ran = self.engine.clones.runner(["git", *args], clone, self.engine.clones.base_env, 30)
        return ran.stdout.strip() if ran.code == 0 else ""

    # --- Each look

    def tick(self) -> list[str]:
        """One look: the runs it started, or waited on, or skipped, each said."""
        now = self.clock()
        declared = self.declared()
        said = self._follow(now)
        for name, run in sorted(declared.items()):
            for key, kind, slot in self._wanted(name, run, now):
                said.append(self._start(name, run, key, kind, slot, now))
        return [s for s in said if s]

    def _wanted(self, name: str, run: dict[str, Any], now: float) -> list[tuple[str, str, str]]:
        """What of `run` wants a start now: its due time, its changed files, and times whose lateness
        ran out with no start (to skip)."""
        out = []
        slot = due(run, _utc(now))
        if slot is not None and slot.timestamp() >= _epoch(self.since) - run["late_after_minutes"] * 60:
            iso = _iso(slot.timestamp())
            out.append((f"{name}@{iso}", "time", iso))
        for path in (run.get("when") or {}).get("changed", []):
            blob = self._git(run["state"], "rev-parse", f"HEAD:{path}")
            key = f"{name}:{path}"
            with self.lock:
                before = self.blobs.get(key)
                if blob and before is None:
                    self.blobs[key] = blob
                    self._write()
                    continue
            if blob and blob != before:
                out.append((f"{name}@change:{path}:{blob}", "change", ""))
        late = datetime.timedelta(minutes=run["late_after_minutes"])
        start = max(_utc(_epoch(self.since)), _utc(now) - datetime.timedelta(days=1)) - late
        for passed in slots(run, start, _utc(now) - late):
            iso = _iso(passed.timestamp())
            if passed.timestamp() >= _epoch(self.since) and not self._ended(f"{name}@{iso}"):
                out.append((f"{name}@{iso}", "skip", iso))
        return out

    def _rows(self, key: str) -> list[dict[str, Any]]:
        return [r for r in self.rows if r["key"] == key]

    def _ended(self, key: str) -> bool:
        """Whether a time or change has its start, or was skipped: a row that is not a retry."""
        return any(r["state"] not in RETRY for r in self._rows(key))

    def in_flight(self, workflow: str) -> str:
        """Why `workflow` has a run in flight, or "": an open row, or GitHub showing one."""
        with self.lock:
            if any(r["workflow"] == workflow and r["state"] in OPEN for r in self.rows):
                return f"a run of {workflow} is in flight"
        repository, file = parts(workflow)
        if any(r["status"] != "completed" for r in self.github.runs(repository, file)):
            return f"GitHub shows a run of {workflow} queued or in progress"
        return ""

    def _start(self, name: str, run: dict[str, Any], key: str, kind: str, slot: str, now: float,
               by: str = "") -> str:
        with self.lock:
            if kind != "person" and self._ended(key):
                return ""
            tries = len(self._rows(key))
            row = {"key": key, "run": name, "kind": kind, "slot": slot, "workflow": run["workflow"],
                   "inputs": dict(run.get("inputs") or {}), "declared": run["commit"], "by": by or "schedule",
                   "at": _iso(now), "github_run": 0, "url": ""}
            if kind == "skip":
                row.update(state="skipped", why=f"no start within {run['late_after_minutes']} minutes of {slot}")
                self.rows.append(row)
                self._write()
                self.log(f"convergence: fleet runs: {name} at {slot}: skipped")
                return f"{name}: skipped {slot}"
            if tries >= TRIES:
                return ""
        try:
            waiting = self.in_flight(run["workflow"])
        except Exception as e:  # noqa: BLE001 - GitHub not read: looked at again next time
            return f"{name}: GitHub could not be read ({type(e).__name__})"
        if waiting:
            return f"{name}: waits, {waiting}"
        with self.lock:
            row["state"] = "dispatching"
            self.rows.append(row)
            self._write()  # before the dispatch: a restart between the two never dispatches twice
        repository, file = parts(run["workflow"])
        try:
            ref = run.get("ref") or self.github.default_branch(repository)
            self.github.dispatch(repository, file, ref, row["inputs"])
        except Exception as e:  # noqa: BLE001 - journaled, and tried again while the time is open
            with self.lock:
                row.update(state="not-started", why=f"{type(e).__name__}: {str(e)[:300]}")
                self._write()
            self.log(f"convergence: fleet runs: {name}: not started: {row['why']}")
            return f"{name}: not started"
        with self.lock:
            row.update(state="dispatched", ref=ref)
            if kind == "change":  # this blob is started: the next start is the next change
                _, path_blob = key.split("@change:", 1)
                path, blob = path_blob.rsplit(":", 1)
                self.blobs[f"{name}:{path}"] = blob
            self._write()
        self.log(f"convergence: fleet runs: {name} ({kind}{' ' + slot if slot else ''}): dispatched {file}")
        return f"{name}: dispatched"

    def _follow(self, now: float) -> list[str]:
        """Each open row: its run found, then followed to its end."""
        said = []
        with self.lock:
            open_ = [r for r in self.rows if r["state"] in OPEN and r["state"] != "dispatching"]
            stuck = [r for r in self.rows if r["state"] == "dispatching"]
        for row in stuck:  # the engine stopped between the row and the dispatch's answer: look for its run
            open_.append(row)
        by_workflow: dict[str, list[dict[str, Any]]] = {}
        for row in open_:
            by_workflow.setdefault(row["workflow"], []).append(row)
        for workflow, rows in by_workflow.items():
            repository, file = parts(workflow)
            try:
                found = self.github.runs(repository, file)
            except Exception as e:  # noqa: BLE001 - looked at again next time
                said.append(f"{workflow}: GitHub could not be read ({type(e).__name__})")
                continue
            with self.lock:
                claimed = {r["github_run"] for r in self.rows if r["github_run"]}
                for row in sorted(rows, key=lambda r: r["at"]):
                    if not row["github_run"]:
                        mine = sorted((r for r in found if r["event"] == "workflow_dispatch"
                                       and r["actor"] == f"{self.app}[bot]" and r["id"] not in claimed
                                       and r["created_at"] and _epoch(r["created_at"]) >= _epoch(row["at"]) - 5),
                                      key=lambda r: r["created_at"])
                        if mine:
                            row.update(github_run=mine[0]["id"], url=mine[0]["url"])
                            claimed.add(mine[0]["id"])
                        elif now - _epoch(row["at"]) > LOST:
                            row.update(state="lost" if row["state"] == "dispatched" else "not-started",
                                       why="no run of it found on GitHub")
                            said.append(f"{row['run']}: {row['state']}")
                            continue
                        else:
                            continue
                    run = next((r for r in found if r["id"] == row["github_run"]), None)
                    if run is None:
                        continue
                    state = run["conclusion"] or run["status"] if run["status"] == "completed" else run["status"]
                    if state != row["state"]:
                        row["state"] = state or row["state"]
                        if run["status"] == "completed":
                            row["ended_at"] = _iso(now)
                            said.append(f"{row['run']}: {row['state']}")
                self._write()
        return said

    # --- A person

    def run_now(self, name: str, actor: str) -> str:
        """A person's Run now: "" when it was dispatched, else why not."""
        run = self.declared().get(name)
        if run is None:
            return f"no run {name} is declared"
        now = self.clock()
        said = self._start(name, run, f"{name}@person:{_iso(now)}", "person", "", now, by=actor)
        return "" if said.endswith("dispatched") else said.split(": ", 1)[-1]

    # --- The page

    def view(self) -> list[dict[str, Any]]:
        """Each declared run: its workflow, times, the next one, and its latest rows."""
        now = self.clock()
        out = []
        for name, run in sorted(self.declared().items()):
            upcoming = next(slots(run, _utc(now), _utc(now) + datetime.timedelta(days=8)), None)
            with self.lock:
                rows = [r for r in self.rows if r["run"] == name][-5:][::-1]
            out.append({"name": name, "workflow": run["workflow"], "inputs": run.get("inputs") or {},
                        "at": run.get("at") or [], "days": run.get("days") or [],
                        "changed": (run.get("when") or {}).get("changed", []),
                        "late_after_minutes": run["late_after_minutes"], "description": run.get("description", ""),
                        "next": _iso(upcoming.timestamp()) if upcoming else "", "rows": rows})
        return out

    def loop(self, stop: threading.Event, every: float = EVERY) -> None:  # pragma: no cover - the pod's thread
        while not stop.wait(every):
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 - looked at again next time
                self.log(f"convergence: fleet runs: {type(e).__name__}: {e}")
