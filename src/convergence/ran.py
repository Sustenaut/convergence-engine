"""What a service's units run, which versions ran before, and whether it is held at one it went back
to, by the deployments k8s-deploy.yml records on GitHub (pubdeploy's records.py has the rule).

A look (repositories.py's, every five minutes, and one at a start) reads the newest KEPT records of
each unit the deploy workflow names, and how each ended: that is asked once for a deploy that ended,
and again only while it is open. A unit whose variable isn't `on` is not deployed, and not read.

A version to go back to is a commit every unit ran well. The ones offered are OFFERED different
ones: a version whose images and manifests are those of what runs now, or of a newer one offered,
is the same thing again. When the newest deploy did not end well, nobody knows what runs, and the
last version known to work is offered too, first. None from before the deploy block's `go_back`.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from pubdeploy import records

from .times import OPEN, Attempt, Times, Went, of

RECORD = "main"  # the environment k8s-deploy.yml records in, where its caller names no other
READ = 100  # how many of a unit's newest records are read, for a going back that many deploys came after
KEPT = 30  # how many of those count for more than a going back
OFFERED = 5
SUBJECT = 60  # characters of what a commit is called
MERGE = re.compile(r"Merge pull request (#\d+) from \S+\s+(\S.*)")


@dataclass(frozen=True)
class Version:
    commit: str
    subject: str  # what it is called (called)
    at: str  # when it was last deployed

    def label(self) -> str:
        return f"{self.commit[:7]} {self.subject}"


@dataclass(frozen=True)
class Ran:
    """One service, as its records were at the last look."""
    now: Version | None = None  # what its newest deploy put there, None before the first record
    state: str = ""  # how that deploy ended, or one of OPEN while any unit's goes on
    known: bool = False  # that deploy ended well, so it is what runs
    held: Version | None = None  # what it went back to and is held at, since when
    brings: str = ""  # while held: what deploying main again would bring, such as "14 merges"
    versions: tuple[Version, ...] = ()  # to go back to, newest first
    deploys: dict[str, list[tuple[records.Deploy, str]]] = field(default_factory=dict)  # by unit, with how each ended
    deployed: Times = field(default_factory=Times)  # how long its ordinary deploys took
    returned: Times = field(default_factory=Times)  # and its goings back


class Reader:
    """`get` asks GitHub for a path. What never changes is asked once: how a deploy ended, a commit's
    name and directories, and how two commits stand to each other. A deploy that failed may still end well,
    by its failed jobs run again, so only a success is kept."""

    def __init__(self, get: Callable[[str], Any]):
        self.get = get
        self.known: dict[str, Any] = {}

    def read(self, slug: str, lines: list[tuple[str, str]], after: str, main: str) -> Ran:
        """`lines` are the (directory, unit) the workflow deploys, `after` the commit nobody goes
        back beyond, or "", and `main` the commit main is at."""
        deploys: dict[str, list[tuple[records.Deploy, str]]] = {}
        holds = []
        for _directory, unit in lines:
            found = records.read(self.get(f"/repos/{slug}/deployments?environment={RECORD}&task={quote(f'deploy:{unit}')}"
                                          f"&per_page={READ}"))
            if found.deploys:
                deploys[unit] = [(d, self._went(slug, d.id).state) for n, d in enumerate(found.deploys) if n < KEPT or d.asked]
                holds += [found.held] if found.held else []
        if not deploys:
            return Ran()
        newest = max((each[0] for each in deploys.values()), key=lambda pair: pair[0].id)
        state = next((each[0][1] for each in deploys.values() if each[0][1] in OPEN), newest[1])
        known = all(each[0][1] == "success" and each[0][0].commit == newest[0].commit for each in deploys.values())
        directories = sorted({directory for directory, unit in lines if unit in deploys})
        held = max(holds, key=lambda d: d.id, default=None)
        deployed, returned = of(((d, self._went(slug, d.id)) for each in deploys.values() for d, _ in each),
                                lambda run, attempt: self._attempt(slug, run, attempt))
        return Ran(self._version(slug, newest[0]), state, known, self._version(slug, held) if held else None,
                   self._brings(slug, held.commit, main) if held else "",
                   tuple(self._versions(slug, deploys, directories, after, newest[0].commit if known else "")), deploys, deployed, returned)

    def _versions(self, slug: str, deploys: dict[str, list[tuple[records.Deploy, str]]], directories: list[str],
                  after: str, now: str) -> list[Version]:
        worked: list[dict[str, records.Deploy]] = []  # each unit's commits that ran well, by their newest deploy
        for each in deploys.values():
            mine: dict[str, records.Deploy] = {}
            for deploy, ended in each:
                if ended == "success":
                    mine.setdefault(deploy.commit, deploy)
            worked.append(mine)

        def same(commit: str) -> tuple[str, ...]:
            return (*(mine[commit].digest for mine in worked), *self._trees(slug, commit, directories))

        found: list[Version] = []
        had = {same(now)} if now else set()
        for commit, deploy in worked[0].items():
            if commit == now or not all(commit in mine for mine in worked):
                continue
            if (what := same(commit)) in had or (after and not self._since(slug, after, commit)):
                continue
            had.add(what)
            found.append(self._version(slug, deploy))
            if len(found) == OFFERED:
                break
        return found

    # --- What is asked once

    def _once(self, path: str, of: Callable[[Any], Any]) -> Any:
        if path not in self.known:
            self.known[path] = of(self.get(path))
        return self.known[path]

    def _went(self, slug: str, deployment: int) -> Went:
        path = f"/repos/{slug}/deployments/{deployment}/statuses?per_page=100"

        def read(found: Any) -> Went:
            began = [str(s["created_at"]) for s in found or [] if s["state"] == "in_progress"]
            return Went(records.ended(found), min(began, default=""), max((str(s["created_at"]) for s in found or []), default=""))
        went: Went = self._once(path, read)
        if went.state != "success":
            self.known.pop(path, None)
        return went

    def _attempt(self, slug: str, run: int, attempt: int) -> Attempt | None:
        path = f"/repos/{slug}/actions/runs/{run}/attempts/{attempt}"
        found: Attempt | None = self._once(path, lambda a: a and Attempt(
            str(a["run_started_at"]), str(a["updated_at"]) if a["status"] == "completed" else ""))
        if found and not found.ended:
            self.known.pop(path, None)
        return found

    def _version(self, slug: str, deploy: records.Deploy) -> Version:
        subject = self._once(f"/repos/{slug}/commits/{deploy.commit}",
                             lambda found: called(str(found["commit"]["message"])))
        return Version(deploy.commit, subject if len(subject) <= SUBJECT else f"{subject[:SUBJECT - 1]}…", deploy.at)

    def _trees(self, slug: str, commit: str, directories: list[str]) -> tuple[str, ...]:
        """What each directory of manifests held at that commit."""
        out = []
        for directory in directories:
            above, _, name = directory.rpartition("/")
            path = f"/repos/{slug}/contents{f'/{quote(above)}' if above else ''}?ref={commit}"
            listed = self._once(path, lambda found: {f["name"]: f["sha"] for f in found or []})
            out.append(str(listed.get(name, "")))
        return tuple(out)

    def _since(self, slug: str, after: str, commit: str) -> bool:
        """Whether the commit is `after`, or comes after it."""
        return self._once(f"/repos/{slug}/compare/{after}...{commit}?per_page=1",
                          lambda found: (found or {}).get("status") in ("ahead", "identical"))

    def _brings(self, slug: str, commit: str, main: str) -> str:
        """What main has that the commit lacks: its merges, along main's own line."""
        def counted(found: Any) -> str:
            listed = {c["sha"]: c["parents"] for c in found["commits"]}
            if found["ahead_by"] > len(listed):  # GitHub lists 250 at most
                return f"{found['ahead_by']} commits"
            count, at = 0, main
            while at in listed:
                count, at = count + 1, listed[at][0]["sha"]
            return f"{count} merge{'' if count == 1 else 's'}"
        return str(self._once(f"/repos/{slug}/compare/{commit}...{main}", counted))


def called(message: str) -> str:
    """What a commit is called: its first line, and a merge by its pull request's number and title."""
    merge = MERGE.match(message)
    return f"{merge[1]} {merge[2]}" if merge else message.partition("\n")[0]


def outcome(ran: Ran, commit: str, since: str) -> str:
    """How going back to `commit`, or with "" ending the hold, went by the records made since it was
    asked for: `success`, `failure`, `open`, or `none` where nothing was recorded. All units have to."""
    said = []
    for each in ran.deploys.values():
        mine = [ended for deploy, ended in each if deploy.at >= since
                and (deploy.asked and deploy.commit == commit if commit else deploy.ends)]
        said.append("none" if not mine else "open" if mine[0] in OPEN else "success" if mine[0] == "success" else "failure")
    return next((word for word in ("failure", "open", "none") if word in said), "success" if said else "none")
