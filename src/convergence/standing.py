"""How each repository stands, for the console's Repositories area: the release board's grades, and
what the last nightly did there.

- **The grades** are the board's own (pubfleet's `board`), which release-controlplane makes each hour
  and keeps in its owner's private storage tenant. Nothing is graded here.
- **The nightly** is each fleet run that names the branches its pull requests come from (fleet-runs.json,
  `branches`). Its newest full run has one job for each repository, named `update (OWNER/NAME)`:
  `running`, `failed` or `done`. The security pass alone has those jobs too, and counts for nothing
  here: its success says nothing of what the nightly failed on. A pull request that is still open on such a
  branch is given too: once the run has ended, someone has to look at it.

What was read last stands while a source can't be read, and that is said.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import quote

from .dispatches import parts

BOARD = "board"  # the head that names the newest board
SUBJECTS = ("quality", "security", "delivery")
UPDATE = re.compile(r"(?:^|/ )update \(([\w.-]+/[\w.-]+)\)$")
BRANCH = re.compile(r"[\w./-]+")
FULL = ("nightly (all)", "nightly (updates)")  # the titles of the runs that update repositories (its `passes`)
RUNS = 20  # how many of the newest runs are looked through for a full one
EVERY = 60.0  # how often it looks while a nightly runs, and tries again what it could not read
SELDOM = 300.0  # how often otherwise
JOBS, PULLS, GRADES = "The nightly's last run", "The nightly's pull requests", "The board's grades"


def grades_of(row: dict[str, Any]) -> dict[str, Any]:
    """One repository's grades: of each, its letter, where it started, and what took how many letters off."""
    found: dict[str, Any] = {"overall": str(row["overall"])}
    for subject in SUBJECTS:
        grade = row["grades"][subject]
        found[subject] = {"letter": str(grade["letter"]), "start": str(grade["start"]["text"]),
                          "took": [{"text": str(s["text"]), "off": -int(s["delta"])} for s in grade["steps"] if s["delta"] < 0]}
    return found


def _attempt(run: dict[str, Any]) -> tuple[int, int]:
    return int(run["id"]), int(run["run_attempt"])


class Standing:
    """`get` asks GitHub for a path with the rounds' token; `tenant` gives storage's client for a tenant.

    `grades` and the others are replaced whole: requests read them while a look goes on."""

    def __init__(self, engine: Any, fleet_runs: Any, get: Callable[[str], Any], tenant: Callable[[str], Any], *,
                 log: Callable[[str], None] = print, clock: Callable[[], float] = time.time):
        self.engine, self.fleet_runs, self.get, self.tenant = engine, fleet_runs, get, tenant
        self.log, self.clock = log, clock
        self.grades: dict[str, dict[str, Any]] = {}  # by OWNER/NAME
        self.jobs: dict[str, dict[str, str]] = {}  # by OWNER/NAME: the newest nightly's job there
        self.pulls: dict[str, list[dict[str, Any]]] = {}  # by OWNER/NAME: the nightly's open pull requests
        self.said = {source: ": not read yet" for source in (JOBS, PULLS, GRADES)}  # by source: what is wrong
        self.looked: dict[str, float] = {}  # by source: when it was read last
        self.running = False  # a nightly
        self.ended: dict[tuple[int, int], dict[str, dict[str, str]]] = {}  # an attempt that ended: its jobs stay

    def tick(self) -> None:
        now = self.clock()
        for source, look in ((JOBS, self._look_jobs), (PULLS, self._look_pulls), (GRADES, self._look_grades)):
            every = EVERY if self.running and source != GRADES else SELDOM
            if source in self.looked and now - self.looked[source] < every:
                continue
            try:
                wrong = look()
                self.looked[source] = now
            except Exception as e:  # noqa: BLE001 - what was read last stands, and this is said
                self.looked.pop(source, None)
                wrong = f"could not be read ({type(e).__name__})"
                self.log(f"convergence: standing: {source}: {type(e).__name__}: {str(e)[:200]}")
            self.said = {**{k: v for k, v in self.said.items() if k != source}, **({source: f" {wrong}"} if wrong else {})}

    def _owners(self) -> list[str]:
        return sorted({state.split("/")[0] for state in self.engine.settings.states})

    def _look_grades(self) -> str:
        found = {}
        for owner in self._owners():
            data, _ = self.tenant(f"release-{owner.lower()}").get_head(BOARD)
            found |= {str(row["repo"]): grades_of(row) for row in json.loads(data)["repos"]}
        self.grades = found
        return ""

    def _nightlies(self) -> list[dict[str, Any]]:
        return [run for run in self.fleet_runs.declared().values() if run.get("branches")]

    def _look_jobs(self) -> str:
        found: dict[str, dict[str, str]] = {}
        seen, running, wrong = set(), False, ""
        for run in self._nightlies():
            repository, file = parts(run["workflow"])
            runs = self.get(f"/repos/{repository}/actions/workflows/{quote(file)}/runs?per_page={RUNS}")["workflow_runs"]
            full = [r for r in runs if r["display_title"] in FULL]
            seen |= {_attempt(r) for r in full}
            running = running or any(r["status"] != "completed" for r in full)
            found |= next((jobs for r in full if (jobs := self._jobs(repository, r))), {})
            if full and full[0]["status"] == "completed" and not self._jobs(repository, full[0]):
                wrong = "ended before it reached any repository, so what is shown is from the one before"
        self.jobs, self.running = found, running
        self.ended = {k: v for k, v in self.ended.items() if k in seen}
        return wrong

    def _jobs(self, repository: str, run: dict[str, Any]) -> dict[str, dict[str, str]]:
        """The jobs of one run that update a repository; none while, or where, it reached none."""
        if _attempt(run) in self.ended:
            return self.ended[_attempt(run)]
        found: dict[str, dict[str, str]] = {}
        page = 1
        while True:
            some = self.get(f"/repos/{repository}/actions/runs/{run['id']}/jobs?per_page=100&page={page}")["jobs"]
            for job in some:
                if of := UPDATE.search(job["name"]):
                    state = ("running" if job["status"] != "completed" else
                             "done" if job["conclusion"] == "success" else "failed")
                    found[of[1]] = {"state": state, "url": str(job["html_url"])}
            if len(some) < 100:
                break
            page += 1
        if run["status"] == "completed":
            self.ended[_attempt(run)] = found
        return found

    def _look_pulls(self) -> str:
        branches = sorted({b for run in self._nightlies() for b in run["branches"] if BRANCH.fullmatch(b)})
        found: dict[str, list[dict[str, Any]]] = {}
        wrong = ""
        for owner in self._owners() if branches else []:
            asked = " ".join(["is:pr is:open", f"org:{owner}", *(f"head:{b}" for b in branches)])
            answer = self.get(f"/search/issues?q={quote(asked, safe='')}&per_page=100")
            if answer["incomplete_results"] or answer["total_count"] > len(answer["items"]):
                wrong = "are more than GitHub gave, so some are missing here"
            for pull in answer["items"]:
                if pull["user"]["type"] != "Bot":
                    continue  # anyone can name a branch so
                found.setdefault(pull["repository_url"].partition("/repos/")[2], []).append(
                    {"number": int(pull["number"]), "title": str(pull["title"]), "url": str(pull["html_url"])})
        self.pulls = found
        return wrong

    def of(self, slug: str) -> dict[str, Any]:
        """One repository's `grades`, None while the board has none for it, and its `nightly`."""
        job = self.jobs.get(slug, {"state": "", "url": ""})
        return {"grades": self.grades.get(slug), "nightly": {**job, "pulls": self.pulls.get(slug, [])}}

    def problems(self) -> Iterable[str]:
        return [f"{source}{wrong}." for source, wrong in sorted(self.said.items())]

    def loop(self, stop: threading.Event, every: float = EVERY) -> None:  # pragma: no cover - the pod's thread
        while True:
            self.tick()
            if stop.wait(every):
                return
