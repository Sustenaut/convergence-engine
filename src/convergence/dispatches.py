"""One start of a GitHub workflow, asked for by the engine and followed to its end: what fleet runs
(fleetruns.py) and repositories' own jobs (repojobs.py) share.

The row is journaled before the dispatch, so a restart between the two never dispatches twice.
The dispatch takes a token minted for that one repository with `actions: write` alone. On later
looks the row finds its run, the first of that workflow created since by event `workflow_dispatch`
and the engine's App that no other row has, and takes its status and conclusion.
"""

from __future__ import annotations

import copy
import datetime
import threading
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

LOST = 600.0  # a dispatch with no run found after this long is journaled lost
OPEN = ("dispatching", "dispatched", "queued", "in_progress", "waiting", "requested", "pending")


def iso_of(moment: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(moment))


def epoch(text: str) -> float:
    return datetime.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.UTC).timestamp()


def refusal(error: Exception, repository: str) -> str:
    """A dispatch's refusal, for its row: GitHub's answer, and what most likely caused it."""
    text = f"{type(error).__name__}: {str(error)[:150]}"  # with the hint, within the fact's 300
    if "app-token" in text and "HTTP 422" in text:
        text += (f" (GitHub would not mint the token: does the engine App's installation have Actions write"
                 f" and access to {repository}?)")
    return text


def parts(workflow: str) -> tuple[str, str]:
    """OWNER/REPO and the workflow's file name, from OWNER/REPO/.github/workflows/FILE."""
    owner, repo, rest = workflow.split("/", 2)
    return f"{owner}/{repo}", rest.rsplit("/", 1)[1]


class GitHub:
    """What a start asks of GitHub, through the engine's Caller (proposals.GitHub.call): a workflow's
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


class Dispatches:
    """The rows of one journal head, each one start of a workflow. A row has at least `run` (its name),
    `workflow`, `inputs`, `at`, `github_run`, `url` and `state`. One with a `proof` has not ended when
    its run has: `proof` then holds when the run began and how it ended, for whoever knows better."""

    says = ""  # whose rows they are, in the log
    _write: Callable[[], None]  # each head's own document, journaled

    def __init__(self, github: Any, ledger: Any, *, app: str, log: Callable[[str], None],
                 clock: Callable[[], float]):
        self.github, self.ledger, self.app, self.log, self.clock = github, ledger, app, log, clock
        self.rows: list[dict[str, Any]] = []
        self.lock = threading.RLock()

    def in_flight(self, workflow: str) -> str:
        """Why `workflow` has a run in flight, or "": an open row, or GitHub showing one."""
        with self.lock:
            if any(r["workflow"] == workflow and r["state"] in OPEN for r in self.rows):
                return f"a run of {workflow} is in flight"
        repository, file = parts(workflow)
        if any(r["status"] != "completed" for r in self.github.runs(repository, file)):
            return f"GitHub shows a run of {workflow} queued or in progress"
        return ""

    def _dispatch(self, row: dict[str, Any], ref: str | None = None) -> bool:
        """Journals `row`, then dispatches its workflow with its inputs: whether GitHub took it."""
        with self.lock:
            row["state"] = "dispatching"
            self.rows.append(row)
            self._write()  # before the dispatch: a restart between the two never dispatches twice
        repository, file = parts(row["workflow"])
        try:
            ref = ref or self.github.default_branch(repository)
            self.github.dispatch(repository, file, ref, row["inputs"])
        except Exception as e:  # noqa: BLE001 - journaled, and a person or its time tries again
            with self.lock:
                row.update(state="not-started", why=refusal(e, repository))
                self._write()
            self.log(f"convergence: {self.says}: {row['run']}: not started: {row['why']}")
            return False
        with self.lock:
            row.update(state="dispatched", ref=ref)
            self._write()
        return True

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
                before = copy.deepcopy(rows)
                claimed = {r["github_run"] for r in self.rows if r["github_run"]}
                for row in sorted(rows, key=lambda r: r["at"]):
                    if not row["github_run"]:
                        mine = sorted((r for r in found if r["event"] == "workflow_dispatch"
                                       and r["actor"] == f"{self.app}[bot]" and r["id"] not in claimed
                                       and r["created_at"] and epoch(r["created_at"]) >= epoch(row["at"]) - 5),
                                      key=lambda r: r["created_at"])
                        if mine:
                            row.update(github_run=mine[0]["id"], url=mine[0]["url"])
                            if "proof" in row:
                                row["proof"]["since"] = mine[0]["created_at"]
                            claimed.add(mine[0]["id"])
                        elif now - epoch(row["at"]) > LOST:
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
                    if run["status"] == "completed" and "proof" in row:
                        row["proof"]["run"] = state  # its end is what the records say (repojobs.py)
                        continue
                    if state != row["state"]:
                        row["state"] = state or row["state"]
                        if run["status"] == "completed":
                            row["ended_at"] = iso_of(now)
                            said.append(f"{row['run']}: {row['state']}")
                if rows != before:
                    self._write()
        return said
