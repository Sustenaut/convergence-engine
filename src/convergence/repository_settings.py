"""What is switched on for each repository of the fleet, for the console's Repositories area.

    GET /console/repositories                      every repository, by the projects they are grouped in
    GET /console/repositories/OWNER/NAME/changes   the changes to one's settings, newest first

A repository's settings are its entry under `repos` in a state repository's state.json, whose README
says what each means. They are read here from the state repository's main as repositories.py last saw
it, and the changes from the latest commits on the file: only those where this repository's entry
differs are of it. A commit never changes, so each is read once.

A repository the engine's App can't see, or could not read yet, is listed with what state.json says.
"""

from __future__ import annotations

import base64
import json
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from .repositories import STATE

FORMAT = "repositories/1"
CHANGES = "repository-changes/1"
PATH = "/console/repositories"
# Each is on or off, and off when it is left out.
SWITCHES = ("board", "protect", "govern", "queue", "deploy")
AREAS = ("repositories", "releases", "services")  # whose jobs a repository's page offers
HISTORY = 30  # the latest commits on state.json that are looked through
AT_ONCE = 8


def settings_of(entry: Any) -> dict[str, Any] | None:
    """A repository's settings, from its entry in state.json: None without one. Of its variables only
    the names are given."""
    if not isinstance(entry, dict):
        return None
    return {"project": str(entry.get("project") or ""), **{name: entry.get(name) is True for name in SWITCHES},
            "variables": sorted(entry.get("variables") or {})}


def entries_of(state: Any) -> dict[str, Any]:
    """The repositories of one state.json, by OWNER/NAME."""
    if not isinstance(state, dict) or not isinstance(state.get("repos"), dict):
        return {}
    return {f"{state.get('owner')}/{name}": entry for name, entry in state["repos"].items()}


def merged_by(settings: dict[str, Any], seen: Any) -> str:
    """Who merges the nightly's update once it is green, as the nightly decides it (pubfleet's
    lib.sh, merges_here): the nightly, for its `setting` or since it only releases a `package`; a
    `person`; `nobody`, since it gets no update; or `unknown` while it is not read."""
    if not settings["govern"]:
        return "nobody"
    if settings["queue"]:
        return "setting"
    if seen is None:
        return "unknown"
    return "package" if seen.ships_only else "person"


def _states(repositories: Any) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """The entries of each state repository, by its name, and which could not be read."""
    found, said = {}, []
    for state in repositories.engine.settings.states:
        seen = repositories.seen.get(state)
        if seen is None or seen.state is None:
            said.append(f"The {STATE} of {state} could not be read, or is not read yet.")
        else:
            found[state] = entries_of(seen.state)
    return found, said


def document(repositories: Any, jobs: Any) -> dict[str, Any]:
    """Every repository with its settings, from the last looks (repositories.py), and the jobs that
    fit it (repojobs.py)."""
    states, said = _states(repositories)
    said += [f"{slug} could not be read ({why})." for slug, why in sorted(repositories.unread.items())]
    rows = []
    for slug, entry in sorted((slug, entry) for entries in states.values() for slug, entry in entries.items()):
        seen, settings = repositories.seen.get(slug), settings_of(entry) or settings_of({})
        rows.append({
            "repository": slug, "settings": settings, "merged_by": merged_by(settings, seen), "read": seen is not None,
            "private": seen is not None and seen.private,
            "version": seen.versions[0] if seen and seen.versions else "",
            "commit": seen.commit if seen else "", "subject": seen.subject if seen else "",
            "pushed": seen.pushed if seen else "",
            "jobs": [job for area in AREAS for job in jobs.of(slug, area)]})
    return {"format": FORMAT, "problem": " ".join(said), "repositories": rows}


def _parents(commit: dict[str, Any]) -> list[str]:
    return [parent["sha"] for parent in commit["parents"]]


class History:
    """The latest changes to state.json. `get` asks GitHub for a path, as repositories.py's does."""

    def __init__(self, get: Callable[[str], Any]):
        self.get = get
        self.lock = threading.Lock()  # one reads, and those who ask meanwhile find it read
        self.commits: dict[str, tuple[str, list[dict[str, Any]]]] = {}  # by state repository: at which main
        self.entries: dict[tuple[str, str], dict[str, Any]] = {}  # by state repository and commit

    def _at(self, state: str, sha: str) -> dict[str, Any]:
        if (state, sha) not in self.entries:
            found = self.get(f"/repos/{state}/contents/{STATE}?ref={sha}") or {}
            try:
                read = json.loads(base64.b64decode(found.get("content") or ""))
            except ValueError:
                read = None  # it was removed there, or was no JSON: nothing was set
            self.entries[state, sha] = entries_of(read)
        return self.entries[state, sha]

    def of(self, repositories: Any, slug: str) -> tuple[list[dict[str, Any]], str]:
        """The changes to one repository's settings, newest first, each with its settings before and
        after (None: not in the file), and why they could not be read."""
        states, said = _states(repositories)
        state = next((state for state, entries in states.items() if slug in entries), None)
        if state is None:
            return [], " ".join(said) or f"No state repository names {slug}."
        try:
            with self.lock:
                main = repositories.seen[state].commit
                if self.commits.get(state, ("", []))[0] != main:
                    self.commits[state] = (main, self.get(
                        f"/repos/{state}/commits?path={STATE}&sha={main}&per_page={HISTORY}") or [])
                commits = self.commits[state][1]
                needed = {sha: None for commit in commits for sha in (commit["sha"], *_parents(commit))}
                with ThreadPoolExecutor(AT_ONCE) as pool:
                    entry = dict(zip(needed, pool.map(lambda sha: self._at(state, sha).get(slug), needed)))
        except Exception as e:  # noqa: BLE001 - said, and asked again the next time
            return [], f"The history of {STATE} could not be read ({type(e).__name__})."
        out = []
        for commit in commits:
            after, befores = entry[commit["sha"]], [entry[sha] for sha in _parents(commit)] or [None]
            if after not in befores:
                out.append({"sha": commit["sha"], "url": commit["html_url"], "at": commit["commit"]["committer"]["date"],
                            "title": commit["commit"]["message"].splitlines()[0],
                            "before": settings_of(befores[0]), "after": settings_of(after)})
        return out, ""


def add(app: FastAPI, sources: Any, headers: dict[str, str]) -> None:
    jobs = sources.repository_jobs
    history = History(jobs.repositories.get) if jobs is not None else None

    @app.get(PATH)
    def repositories() -> JSONResponse:
        """page.py's gate has checked who asks."""
        if jobs is None:
            return JSONResponse({"format": FORMAT, "problem": "", "repositories": []}, headers=headers)
        return JSONResponse(document(jobs.repositories, jobs), headers=headers)

    @app.get(f"{PATH}/{{owner}}/{{name}}/changes")
    def changes(owner: str, name: str) -> JSONResponse:
        found, problem = history.of(jobs.repositories, f"{owner}/{name}") if history is not None else ([], "")
        return JSONResponse({"format": CHANGES, "problem": problem, "changes": found}, headers=headers)
