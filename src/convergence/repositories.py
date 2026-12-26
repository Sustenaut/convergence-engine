"""What each repository's main says it has: its jobs, as pub* packages declare them, and its released
versions, read from GitHub without cloning it.

The repositories are the ones the state repositories' state.json names and the engine's App can see.
A look (every EVERY seconds) asks GitHub for the App's repositories, in one call a hundred, and reads
again only one that was pushed to since, or within SETTLES (a release follows its tag): main's
commit, then at that commit pubrules.json and each workflow whose blob is not known, and the
releases where a job asks for one.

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
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from pubrules.api import repository_jobs

from .dispatches import epoch

STATE = "state.json"
EVERY = 300.0  # how often it looks, in seconds
SETTLES = 3600.0  # for so long after a push a repository is read again at each look
VERSIONS = 10  # the newest released versions offered
RELEASE = re.compile(r"v(\d+\.\d+\.\d+)")
WORKFLOW = re.compile(r"\.github/workflows/[^/]+\.ya?ml")


@dataclass(frozen=True)
class Seen:
    """One repository, as its main was at the last look that could read it."""
    pushed: str
    branch: str
    commit: str
    subject: str  # the commit's first line
    jobs: list[dict[str, Any]] = field(default_factory=list)
    versions: list[str] = field(default_factory=list)
    said: list[str] = field(default_factory=list)  # hooks that failed on it


class Repositories:
    """`get` asks GitHub for a path with the rounds' token: its JSON, or None for a 404."""

    def __init__(self, engine: Any, get: Callable[[str], Any], *, log: Callable[[str], None] = print,
                 clock: Callable[[], float] = time.time):
        self.engine, self.get, self.log, self.clock = engine, get, log, clock
        self.seen: dict[str, Seen] = {}
        self.unread: dict[str, str] = {}  # what can't be read now -> why
        self.blobs: dict[str, str] = {}

    def declared(self) -> set[str]:
        """The repositories of every state repository's state.json, OWNER/NAME each."""
        found: set[str] = set()
        for state in self.engine.settings.states:
            try:
                read = json.loads((self.engine.clones.path(state) / STATE).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue  # not cloned yet, or the engine's own round says what is wrong with it
            found |= {f"{read['owner']}/{name}" for name in read["repos"]}
        return found

    def tick(self) -> None:
        """One look at every repository."""
        declared = self.declared()
        try:
            shown = self._shown()
        except Exception as e:  # noqa: BLE001 - GitHub not read: looked at again next time
            self.unread["GitHub"] = type(e).__name__
            return
        self.unread.pop("GitHub", None)
        for slug in set(self.seen) - (declared & set(shown)):
            del self.seen[slug]
        for slug in sorted(declared & set(shown)):
            pushed, before = str(shown[slug].get("pushed_at") or ""), self.seen.get(slug)
            if before is None or before.pushed != pushed or self.clock() - epoch(pushed) < SETTLES:
                self.look(slug, str(shown[slug].get("default_branch") or "main"), pushed)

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

    def look(self, slug: str, branch: str, pushed: str) -> None:
        """Reads one repository again."""
        try:
            self.seen[slug] = self._read(slug, branch, pushed, self.seen.get(slug))
            self.unread.pop(slug, None)
        except Exception as e:  # noqa: BLE001 - what was read last stands, and this is said
            self.unread[slug] = type(e).__name__
            self.log(f"convergence: repositories: {slug} could not be read ({type(e).__name__})")

    def head(self, slug: str, branch: str) -> tuple[str, str]:
        """The commit `branch` is at now, and its first line."""
        found = self.get(f"/repos/{slug}/commits/{quote(branch, safe='')}")
        return str(found["sha"]), str(found["commit"]["message"]).partition("\n")[0]

    def released(self, slug: str, version: str) -> bool:
        """Whether the repository has a release of this version now."""
        found = self.get(f"/repos/{slug}/releases/tags/v{quote(version, safe='')}")
        return found is not None and not found.get("draft")

    def _read(self, slug: str, branch: str, pushed: str, before: Seen | None) -> Seen:
        commit, subject = self.head(slug, branch)
        if before is not None and before.commit == commit:
            jobs, said = before.jobs, before.said
        else:
            jobs, said = self._jobs(slug, commit)
        versions = []
        if any(asked["values"] == "releases" for job in jobs for asked in job["inputs"]):
            versions = [m[1] for r in self.get(f"/repos/{slug}/releases?per_page=30") or []
                        if (m := RELEASE.fullmatch(r["tag_name"])) and not r.get("draft") and not r.get("prerelease")]
        return Seen(pushed, branch, commit, subject, jobs, versions[:VERSIONS], said)

    def _jobs(self, slug: str, commit: str) -> tuple[list[dict[str, Any]], list[str]]:
        """What the packages declare of the repository at this commit."""
        tree = self.get(f"/repos/{slug}/git/trees/{commit}?recursive=1")["tree"]
        files = {f["path"]: f["sha"] for f in tree if f["type"] == "blob"}
        if "pubrules.json" not in files:
            return [], []
        try:
            config = json.loads(self._text(slug, files["pubrules.json"]))
        except ValueError:
            return [], ["pubrules.json is not JSON"]
        return repository_jobs(config, {path: self._text(slug, blob) for path, blob in files.items()
                                        if WORKFLOW.fullmatch(path)})

    def _text(self, slug: str, blob: str) -> str:
        if blob not in self.blobs:
            found = self.get(f"/repos/{slug}/git/blobs/{blob}")
            self.blobs[blob] = base64.b64decode(found["content"]).decode("utf-8", "replace")
        return self.blobs[blob]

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
