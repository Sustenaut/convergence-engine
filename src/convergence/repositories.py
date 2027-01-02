"""What each repository's main says it has: its jobs, as pub* packages declare them, the package it
releases with what waits (packages.py), and its released versions, read from GitHub without cloning it.

The repositories are the ones the state repositories' state.json names and the engine's App can see.
A look (every EVERY seconds) asks GitHub for the App's repositories, in one call a hundred, and reads
again only one that was pushed to since, or within SETTLES (a release follows its tag), or that it
could not read last time, or whose newest release is not published yet: main's
commit, then at that commit each file it needs whose blob is not known (pubrules.json, the
workflows, a state repository's state.json, and what packages.py asks for), and the releases where a job or a package has them (the tags, where one repository releases several).

A release starts its publishing workflow by itself, so of each job that publishes a version again a
look also reads the newest release's own run. One that failed is read at each look, since a person
may run it again on GitHub.

Of a repository whose deploys can go back to an earlier version, each look also reads what its units
run and whether they are held (ran.py): a deploy pushes nothing.

Which jobs those are is `pubrules.api.repository_jobs`' answer, through the hooks of the pub*
packages this engine pins (pubrules, pubdeploy). They get texts alone: nothing of a repository's is
run or checked out. A repository that can't be read keeps what was read of it last, and is said.

All of it is in memory: a restarted engine reads it again.
"""

from __future__ import annotations

import base64
import json
import re
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import quote

import yaml
from pubdeploy.units import CALLS
from pubrules.api import repository_jobs

from . import packages
from .dispatches import epoch
from .ran import Ran, Reader, called

STATE = "state.json"
EVERY = 300.0  # how often it looks, in seconds
SETTLES = 3600.0  # for so long after a push a repository is read again at each look
AT_ONCE = 8  # how many are read at a time when some are asked for
VERSIONS = 10  # the newest released versions offered
RELEASE = re.compile(r"v(\d+\.\d+\.\d+)")
HELD = ("jobs", "said", "releases", "ships", "config", "broken", "workflows", "state", "texts", "rolls")  # what of Seen comes from the commit's files alone
WORKFLOW = re.compile(r"\.github/workflows/[^/]+\.ya?ml")


@dataclass(frozen=True)
class Rolls:
    """The workflow that deploys a repository's units, where it can go back to an earlier version."""
    workflow: str
    lines: list[tuple[str, str, str]]  # each unit's directory, the unit, and the variable that must be `on` for it, or ""
    after: str  # nobody goes back to before this commit; "" where any may be
    images: bool = False  # it can be told which image of a commit: it takes the input `digest`


@dataclass(frozen=True)
class Seen:
    """One repository, as its main was at the last look that could read it."""
    pushed: str
    branch: str
    commit: str
    subject: str  # what the commit is called (ran.py)
    private: bool = False
    jobs: list[dict[str, Any]] = field(default_factory=list)
    versions: list[str] = field(default_factory=list)
    said: list[str] = field(default_factory=list)  # hooks that failed on it
    releases: packages.Releases | None = None  # what it releases, when it is public
    tags: list[str] = field(default_factory=list)  # every tag, where it releases several packages
    published: dict[str, dict[str, str]] = field(default_factory=dict)  # by job: the newest release's own run
    ships: bool = False  # it has a release.json
    config: Any = None  # its pubrules.json, None without one that can be read
    broken: bool = False  # its pubrules.json is there, and is not JSON
    workflows: list[str] = field(default_factory=list)  # their texts
    state: Any = None  # a state repository's state.json
    texts: dict[str, str] = field(default_factory=dict)  # what all this was read from, by blob
    rolls: Rolls | None = None  # its deploys that can go back
    ran: Ran = field(default_factory=Ran)  # what those did


class Repositories:
    """`get` asks GitHub for a path with the rounds' token: its JSON, or None for a 404.

    `seen` and `unread` are replaced whole and never changed in place: requests read them while a
    look goes on."""

    def __init__(self, engine: Any, get: Callable[[str], Any], *, log: Callable[[str], None] = print,
                 clock: Callable[[], float] = time.time):
        self.engine, self.get, self.log, self.clock = engine, get, log, clock
        self.seen: dict[str, Seen] = {}
        self.unread: dict[str, str] = {}  # what can't be read now -> why
        # The ones a release wave reads: governed, and public. None before GitHub first listed them.
        self.waves: frozenset[str] | None = None
        self.reader = Reader(get)
        self.lock = threading.Lock()  # a look of the loop's, and one a start asks for

    def declared(self) -> dict[str, bool]:
        """The repositories of every state repository's state.json, OWNER/NAME each, and whether it
        governs them."""
        found: dict[str, bool] = {}
        for state in self.engine.settings.states:
            try:
                read = json.loads((self.engine.clones.path(state) / STATE).read_text(encoding="utf-8"))
                found |= {f"{read['owner']}/{name}": roles.get("govern") is True for name, roles in read["repos"].items()}
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue  # not cloned yet, or the engine's own round says what is wrong with it
        return found

    def tick(self) -> None:
        """One look at every repository."""
        declared = self.declared()
        try:
            shown = self._shown()
        except Exception as e:  # noqa: BLE001 - GitHub not read: looked at again next time
            with self.lock:
                self.unread = {**self.unread, "GitHub": type(e).__name__}
            return
        there = declared.keys() & shown.keys()
        with self.lock:
            self.waves = frozenset(slug for slug in there if declared[slug] and not shown[slug].get("private"))
            self.seen = {slug: seen for slug, seen in self.seen.items() if slug in there}
            self.unread = {slug: why for slug, why in self.unread.items() if slug in there}
        for slug in sorted(there):
            pushed, before = str(shown[slug].get("pushed_at") or ""), self.seen.get(slug)
            if (before is None or slug in self.unread or before.pushed != pushed or self.clock() - epoch(pushed) < SETTLES
                    or any(run["state"] != "success" for run in before.published.values())):
                self.look(slug, str(shown[slug].get("default_branch") or "main"), pushed, bool(shown[slug].get("private")))
            elif before.rolls is not None:
                self._look_at_deploys_of(slug, before)

    def _shown(self) -> dict[str, dict[str, Any]]:
        """The App's repositories that are not archived, by OWNER/NAME."""
        found: dict[str, dict[str, Any]] = {}
        page = 1
        while True:
            some = self.get(f"/installation/repositories?per_page=100&page={page}")["repositories"]
            found |= {r["full_name"]: r for r in some if not r.get("archived")}
            if len(some) < 100:
                return found
            page += 1

    def look(self, slug: str, branch: str, pushed: str, private: bool) -> None:
        """Reads one repository again."""
        self._keep(slug, lambda: self._read(slug, branch, pushed, private, self.seen.get(slug)))

    def look_at_deploys(self, slug: str) -> Ran:
        """What the repository's units run now, read again. Raises where GitHub can't be read."""
        seen = self.seen[slug]
        ran = self._ran(slug, seen.rolls, seen.commit)
        with self.lock:
            self.seen = {**self.seen, slug: replace(self.seen.get(slug, seen), ran=ran)}
        return ran

    def holds(self, document: dict[str, Any]) -> list[dict[str, Any]]:
        """Whether a walk's unit is held at a version it went back to, for facts.py: observability's rule
        says it to people once that lasts. Nothing where its deploys can't go back or weren't read."""
        of = document["service"]
        seen = self.seen.get(of["repository"])
        if seen is None or of["unit"] not in seen.ran.deploys or self.unread.keys() & {of["repository"], "GitHub"}:
            return []
        held = seen.ran.held
        return [{"id": "hold:deploy", "type": "deploy.hold", "name": held.commit[:7] if held else "", "grade": "manual",
                 "state": "drift" if held else "ready"}]

    def _look_at_deploys_of(self, slug: str, seen: Seen) -> None:
        self._keep(slug, lambda: replace(seen, ran=self._ran(slug, seen.rolls, seen.commit)))

    def _ran(self, slug: str, rolls: Rolls | None, main: str) -> Ran:
        if rolls is None:
            return Ran()
        lines = [(directory, unit) for directory, unit, variable in rolls.lines if not variable or self._on(slug, variable)]
        return self.reader.read(slug, lines, rolls.after, main, rolls.images)

    def _on(self, slug: str, variable: str) -> bool:
        """Whether a unit's variable is `on`: k8s-deploy.yml leaves the unit out while it isn't."""
        found = self.get(f"/repos/{slug}/actions/variables/{variable}")
        return found is not None and found["value"] == "on"

    def _keep(self, slug: str, read: Callable[[], Seen]) -> None:
        """What `read` gives is what was seen of the repository. When it can't, what was seen before is."""
        try:
            now = read()
            with self.lock:
                self.seen = {**self.seen, slug: now}
                self.unread = {other: why for other, why in self.unread.items() if other != slug}
        except Exception as e:  # noqa: BLE001 - what was read last stands, and this is said
            with self.lock:
                self.unread = {**self.unread, slug: type(e).__name__}
            self.log(f"convergence: repositories: {slug} could not be read ({type(e).__name__})")

    def look_again(self, slugs: Iterable[str]) -> None:
        """Reads these again now, those that were read before: what a person is about to start, or a
        wave has just released, can't wait for the next look."""
        seen = self.seen
        with ThreadPoolExecutor(AT_ONCE) as pool:
            list(pool.map(lambda slug: self.look(slug, seen[slug].branch, seen[slug].pushed, seen[slug].private),
                          [slug for slug in slugs if slug in seen]))

    def head(self, slug: str, branch: str) -> tuple[str, str]:
        """The commit `branch` is at now, and what it is called."""
        found = self.get(f"/repos/{slug}/commits/{quote(branch, safe='')}")
        return str(found["sha"]), called(str(found["commit"]["message"]))

    def released(self, slug: str, version: str) -> bool:
        """Whether the repository has a release of this version now."""
        found = self.get(f"/repos/{slug}/releases/tags/v{quote(version, safe='')}")
        return found is not None and not found.get("draft")

    def _read(self, slug: str, branch: str, pushed: str, private: bool, before: Seen | None) -> Seen:
        commit, subject = self.head(slug, branch)
        if before is not None and before.commit == commit and before.private == private:
            held = {name: getattr(before, name) for name in HELD}
        else:
            held = self._holds(slug, commit, private, before.texts if before else {})
        jobs, releases = held["jobs"], held["releases"]
        versions = []
        if releases is not None or any(asked["values"] == "releases" for job in jobs for asked in job["inputs"]):
            versions = [m[1] for r in self.get(f"/repos/{slug}/releases?per_page=30") or []
                        if (m := RELEASE.fullmatch(r["tag_name"])) and not r.get("draft") and not r.get("prerelease")]
        tags = self._tags(slug) if releases is not None and not releases.alone else []
        return Seen(pushed, branch, commit, subject, private, versions=versions[:VERSIONS], tags=tags,
                    published=self._published(slug, jobs, versions[0]) if versions else {},
                    ran=self._ran(slug, held["rolls"], commit), **held)

    def _published(self, slug: str, jobs: list[dict[str, Any]], version: str) -> dict[str, dict[str, str]]:
        """The run that this release started of each workflow that publishes one, as GitHub has it."""
        found = {}
        for job in jobs:
            if job["area"] != packages.AREA or not any(asked["values"] == "releases" for asked in job["inputs"]):
                continue
            read = self.get(f"/repos/{slug}/actions/workflows/{quote(job['workflow'].rpartition('/')[2])}/runs"
                            f"?event=release&branch=v{version}&per_page=1") or {}
            for run in read.get("workflow_runs") or []:
                found[job["id"]] = {"version": version, "state": str(run.get("conclusion") or run["status"]),
                                    "url": str(run["html_url"]), "at": str(run.get("run_started_at") or run["created_at"])}
        return found

    def _tags(self, slug: str) -> list[str]:
        found: list[str] = []
        page = 1
        while True:
            some = self.get(f"/repos/{slug}/tags?per_page=100&page={page}")
            found += [str(tag["name"]) for tag in some]
            if len(some) < 100:
                return found
            page += 1

    def _holds(self, slug: str, commit: str, private: bool, known: dict[str, str]) -> dict[str, Any]:
        """What Seen keeps (HELD) of the repository's files at this commit. A text whose blob is one
        of `known` is not read again."""
        tree = self.get(f"/repos/{slug}/git/trees/{commit}?recursive=1")
        if tree.get("truncated"):
            raise RuntimeError("GitHub left files out of the tree")  # what is not named may still be there
        files = {f["path"]: f["sha"] for f in tree["tree"] if f["type"] == "blob"}
        texts: dict[str, str] = {}

        def text(path: str) -> str:
            blob = files[path]
            if blob not in texts:
                texts[blob] = known[blob] if blob in known else self._text(slug, blob)
            return texts[blob]

        workflows = {path: text(path) for path in files if WORKFLOW.fullmatch(path)}
        held: dict[str, Any] = {"jobs": [], "said": [], "ships": packages.RELEASE in files, "config": None, "broken": False, "state": None, "rolls": None, "workflows": list(workflows.values()),
                                "texts": texts, "releases": None if private else packages.read(slug, set(files), text)}
        if STATE in files and slug in self.engine.settings.states:
            try:
                held["state"] = json.loads(text(STATE))
            except ValueError:
                pass  # said by who asks for it
        if "pubrules.json" not in files:
            return held
        try:
            config = json.loads(text("pubrules.json"))
        except ValueError:
            return {**held, "broken": True, "said": ["pubrules.json is not JSON"]}
        jobs, said = repository_jobs(config, workflows)
        back = next((job["workflow"] for job in jobs if any(asked["values"] == "ran" for asked in job["inputs"])), "")
        rolls = Rolls(back, _lines(workflows[back]), (config["deploy"].get("go_back") or {}).get("after", ""), _takes(workflows[back], "digest")) if back else None
        return {**held, "jobs": jobs, "said": said, "config": config, "rolls": rolls}

    def _text(self, slug: str, blob: str) -> str:
        found = self.get(f"/repos/{slug}/git/blobs/{blob}")
        return base64.b64decode(found["content"]).decode("utf-8", "replace")

    def problem(self) -> str:
        """What is wrong with what was read, in words."""
        said = [f"{slug} could not be read ({why})." for slug, why in sorted(self.unread.items())]
        said += [f"{slug}: {line}." for slug, seen in sorted(self.seen.items()) for line in seen.said]
        return " ".join(said)

    def loop(self, stop: threading.Event, every: float = EVERY) -> None:  # pragma: no cover - the pod's thread
        while True:
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 - looked at again next time
                self.log(f"convergence: repositories: {type(e).__name__}: {e}")
            if stop.wait(every):
                return


def _takes(workflow: str, name: str) -> bool:
    """Whether a start by hand has an input of that name, of a workflow that has some."""
    return name in yaml.safe_load(workflow)[True]["workflow_dispatch"]["inputs"]  # YAML reads the key `on` as true


def _lines(workflow: str) -> list[tuple[str, str, str]]:
    """The lines of `deploys` of a workflow that calls k8s-deploy.yml, each `DIRECTORY UNIT [VARIABLE]`."""
    calls = [job["with"]["deploys"] for job in yaml.safe_load(workflow)["jobs"].values() if CALLS.search(str(job.get("uses", "")))]
    words = [line.split() for said in calls for line in said.splitlines() if line.strip()]
    return [(line[0], line[1], line[2] if len(line) > 2 else "") for line in words]
