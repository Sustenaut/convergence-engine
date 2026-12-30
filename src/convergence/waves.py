"""Waves: the night's releases in dependency order, one approval per wave
(all-releases-waves.md, "Step 2 rewritten for runner cuts", approved with R1-R6 in
reviews/all-releases-waves.md).

    POST /waves              Authorization: Bearer <the wave run's OIDC token>
                             {"packages": [{"repository", "package", "version", "sha", "plan_sha256"}]}
    GET /waves/ID            the wave, for its run
    POST /waves/ID/approve   {"sha256": HEX}   (the approve job, in the environment release-wave)
    POST /waves/ID/done      {"packages": [{"repository", "tag", "registry", "found"}]}
                             registry: the places looked at, comma-joined ("tag, github-release, pypi")

pubrules' release-wave workflow runs in release-controlplane. Its plan job finds the next
wave (`pubrel ready` in every repository that releases, and the graph of their pins) and
posts it here. The engine journals it on storage's head `convergence.waves` and answers its
id and SHA-256 (of the rows in pubrel's canonical form), which the run summary shows.

**The approval (R1).** A squad member approves the run's approve job, held in the
environment `release-wave`. That job posts the wave's SHA-256. The engine accepts it when:

- the token is a job of pubrules' `.github/workflows/release-wave.yml` at a release tag on
  its main (workflows.py), in CONTROLPLANE on main, for a `repository_dispatch` or a
  `workflow_dispatch`, attempt 1, in the same run that posted the wave;
- its environment is `release-wave` and its `sub` is the controlplane's, in its immutable
  form, for that environment;
- the SHA-256 is the wave's, as journaled for this run;
- GitHub's approvals of the run hold no rejection and exactly one approval of `release-wave`,
  by an active member of `package-release-squad`.

Then, per package, the engine itself reads the package's main and its release.json there
(R2): a package whose main moved since the plan is dropped ("moved", it is planned again in
the next wave), and one whose release.json enrols no key for the approver is dropped
("not-enrolled"). Every other package becomes a release (releases.py), approved by that
approver for that commit and plan, in this run, and is cut on the run's runner
(runner_cuts.py): the wave's cut legs, jobs of the same run, take each hand-off once (R1,
`leg`). Waves need runner cuts: an engine that cuts in Jobs takes no wave.

**Failures.** A package that failed is planned again in the next wave, once: a repository
with two failed releases from waves in the last day is dropped from every wave after
("failed-twice"), so its dependents stay out too. "Moved" is not a failure. The count is
of the releases in memory: an engine redeployed during the night forgets it, so a repository
failing on both sides of a deploy gets a third try.

**Restarts.** Every journal event holds the whole wave. At start, the engine reads the
journal's newest events back (RESTORE_EVENTS at most) and keeps each wave of the last day as
its newest event left it, so a wave planned before a redeploy is approved after it, and an
approved wave's done job is still taken (the event names the approve job, whose run's legs
the done job must be). What a restart still loses is the releases themselves (releases.py
keeps them in memory): a cut leg whose release was handed out before the restart, or not yet
taken, is told nothing, and that package goes in the next wave.

**Done (R6).** The run's done job waits, up to its own deadline, for each package to be
everywhere its configuration publishes it (its tag, the GitHub release, PyPI, the crates registry), and
posts what it found, those places comma-joined as `registry`; the engine journals it as the
wave's end. A package not found by then is "not confirmed", not failed.

**A tier of a whole wave** (whole_waves.py) is a wave here too, opened by that module as approved
already (`open_tier`), so its cut legs, its releases and its done job are as any other's. Its requester
and its `approve` are both the tier's plan job, whose run a person approved as a whole.

A repository releases in waves only with one package (release.json's `name`): a workspace
of several packages is released by hand.
"""

from __future__ import annotations

import base64
import calendar
import hashlib
import json
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from .callers import MAIN, Refused, Requester
from .releases import HEX64, LOGIN, PACKAGE, SQUAD, Releases
from .runner_cuts import canonical
from .workflows import SHA, GitHubReads, Workflows, minted

HEAD = "convergence.waves"
SCHEMA = "convergence-wave/1"
WORKFLOW = ".github/workflows/release-wave.yml"
TIER_WORKFLOW = ".github/workflows/release-tier.yml"  # a tier of a whole wave (whole_waves.py)
EVENTS = ("repository_dispatch", "workflow_dispatch")
ENVIRONMENT = "release-wave"
CONTROLPLANE = "Sustenaut/release-controlplane"
REPOSITORY = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+")
VERSION = re.compile(r"[0-9A-Za-z.+-]{1,64}")
PLACES = ("tag", "github-release", "pypi", "crates", "none")  # where a done job may say a release is out
MAX_ROWS = 32
KEEP = 50  # the waves kept in memory, newest last
RESTORE_EVENTS = 4 * KEEP  # the journal events read back at start: a wave writes three or four
FAILED_WINDOW = 24 * 3600  # the "night" a repository may fail twice in
ROW_KEYS = {"repository", "package", "version", "sha", "plan_sha256"}


def places(registry: Any) -> bool:
    """Whether a done job's `registry` names known places, each once, comma-joined in PLACES'
    order ("tag, github-release, pypi", or "crates" alone)."""
    if not isinstance(registry, str):
        return False
    named = registry.split(", ")
    return all(p in PLACES for p in named) and named == sorted(set(named), key=PLACES.index)


@dataclass
class Row:
    """One package of a wave."""
    repository: str
    package: str
    version: str
    sha: str
    plan_sha256: str
    state: str = "planned"  # planned, dropped, or the release's id once approved
    reason: str = ""
    release: str = ""
    found: dict[str, Any] = field(default_factory=dict)  # what the done job found (R6)

    def plan(self) -> dict[str, str]:
        return {"repository": self.repository, "package": self.package, "version": self.version,
                "sha": self.sha, "plan_sha256": self.plan_sha256}


@dataclass
class Wave:
    id: str
    requester: Requester  # the plan job
    rows: list[Row]
    sha256: str
    at: float
    state: str = "planned"  # planned, approved, refused, done
    approver: str = ""
    reason: str = ""
    approve: Requester | None = None  # the approve job, whose run's legs take the hand-offs
    changes: list[dict[str, Any]] = field(default_factory=list)
    whole: str = ""  # the whole wave this is a tier of (whole_waves.py)

    @property
    def run_url(self) -> str:
        return f"https://github.com/{self.repository}/actions/runs/{self.run_id}"

    @property
    def repository(self) -> str:
        return self.requester.repository

    @property
    def run_id(self) -> str:
        return self.requester.run_id

    @property
    def awaits(self) -> bool:
        """Whether an approval is what it needs now."""
        return self.state == "planned"

    def record(self) -> dict[str, Any]:
        return {"id": self.id, "requester": self.requester.record(), "run": self.run_url, "sha256": self.sha256,
                "at": self.at, "state": self.state, "approver": self.approver, "reason": self.reason,
                **({"approve": self.approve.record()} if self.approve else {}),
                **({"whole": self.whole} if self.whole else {}),
                "rows": [{**r.plan(), "state": r.state, "reason": r.reason, "release": r.release,
                          **({"found": r.found} if r.found else {})} for r in self.rows],
                "changes": self.changes}

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> Wave | None:
        """The wave as a journal event left it; None for an event that is not one."""
        try:
            at = record.get("at")
            if not isinstance(at, (int, float)):  # an event from before `at` was journaled: the id's time
                at = calendar.timegm(time.strptime(str(record["id"])[:16], "%Y%m%dT%H%M%SZ"))
            rows = [Row(**{k: str(r[k]) for k in ROW_KEYS}, state=str(r.get("state", "planned")),
                        reason=str(r.get("reason", "")), release=str(r.get("release", "")),
                        found=dict(r.get("found") or {})) for r in record["rows"]]
            approve = record.get("approve")
            return cls(str(record["id"]), Requester.from_record(record["requester"]), rows, str(record["sha256"]),
                       float(at), state=str(record["state"]), approver=str(record.get("approver", "")),
                       reason=str(record.get("reason", "")),
                       approve=Requester.from_record(approve) if isinstance(approve, dict) else None,
                       changes=list(record.get("changes") or []), whole=str(record.get("whole", "")))
        except (KeyError, TypeError, ValueError, AttributeError):
            return None


def wave_sha256(rows: list[dict[str, str]]) -> str:
    return hashlib.sha256(canonical(rows).encode()).hexdigest()


def is_leg(approve: Requester, leg: Requester) -> bool:
    """Whether `leg` is a job of the run whose approve job is `approve` (R1): the same
    repository, workflow, commit, run and attempt, with no environment, and a `sub` in the
    repository's immutable form for main."""
    same = ("repository", "repository_id", "workflow_ref", "sha", "run_id", "run_attempt", "job_workflow_ref",
            "job_workflow_sha", "repository_owner_id")
    if leg.kind != "github" or any(getattr(leg, name) != getattr(approve, name) for name in same):
        return False
    owner, _, name = leg.repository.partition("/")
    return leg.environment == "" and bool(leg.repository_id and leg.repository_owner_id) \
        and leg.sub == f"repo:{owner}@{leg.repository_owner_id}/{name}@{leg.repository_id}:ref:{MAIN}"


class Waves:
    """Takes the night's waves from pubrules' release-wave workflow."""

    def __init__(self, workflows: Workflows, github: GitHubReads, releases: Releases,
                 actions_token: Callable[[str], str], members_token: Callable[[], str], read_token: Callable[[], str],
                 ledger: Any, controlplane: str = CONTROLPLANE, clock: Callable[[], float] = time.time,
                 log: Callable[[str], None] = print):
        self.workflows, self.github, self.releases, self.ledger = workflows, github, releases, ledger
        self.actions_token, self.members_token, self.read_token = actions_token, members_token, read_token
        self.controlplane, self.clock, self.log = controlplane, clock, log
        self.waves: dict[str, Wave] = {}
        # Called with a wave's repositories as it ends, before anyone reads that it did (repositories.py).
        self.on_done: Callable[[list[str]], None] = lambda repositories: None
        # A release that is still being cut once every leg of its run is over (runner_cuts.py ends the hand-off too).
        self.end_cut: Callable[[Any, str], None] = lambda release, reason: releases.end(release, "failed", reason)
        self._lock = threading.Lock()

    def start(self) -> None:
        """Where the journal ends, so the first event after a restart follows it, and the waves
        of the last day back from it, each as its newest event left it."""
        self.ledger.load()
        try:
            events = self.ledger.history(RESTORE_EVENTS)
        except Exception as e:  # noqa: BLE001 - the engine starts all the same, with no earlier wave
            self.log(f"convergence: waves: the journal could not be read back ({type(e).__name__}): "
                     "earlier waves are forgotten")
            return
        since, seen, kept = self.clock() - FAILED_WINDOW, set(), []
        for event in events:  # newest first: a wave's first event seen is its last state
            if not isinstance(event, dict) or event.get("schema") != SCHEMA or event.get("id") in seen:
                continue
            seen.add(event.get("id"))
            wave = Wave.from_record(event)
            if wave is not None and wave.at >= since:
                kept.append(wave)
        for wave in sorted(kept, key=lambda w: w.at)[-KEEP:]:
            self.waves[wave.id] = wave
        if kept:
            self.log(f"convergence: waves: {len(self.waves)} brought back from the journal")

    # --- the run -------------------------------------------------------------------------------

    def check_run(self, requester: Requester, path: str = WORKFLOW, events: tuple[str, ...] = EVENTS) -> None:
        """Refuses unless this is a job of pubrules' workflow `path`, run once, by the controlplane on main."""
        self.workflows.check(requester, path, events)
        if requester.repository != self.controlplane:
            raise Refused(403, "not-the-controlplane")
        if requester.ref != MAIN:
            raise Refused(403, "not-main")
        if requester.run_attempt != "1":
            raise Refused(409, "start-a-fresh-run")

    @staticmethod
    def check_environment(requester: Requester) -> None:
        """Refuses unless this is a job in the environment a squad member approves."""
        if requester.environment != ENVIRONMENT or not requester.sub_is(f"environment:{ENVIRONMENT}") \
                or not requester.sub.startswith(f"repo:{requester.repository.split('/', 1)[0]}@"):
            raise Refused(403, "not-this-environment")

    def _of_run(self, id_: str, requester: Requester) -> Wave:
        found = self.waves.get(id_)
        if found is None or not found.requester.same(requester):
            raise Refused(403, "not-your-wave")
        return found

    # --- POST /waves -----------------------------------------------------------------------------

    def plan(self, requester: Requester, body: Any) -> Wave:
        """The wave the run's plan job found, journaled; a repository that failed twice is dropped."""
        self.check_run(requester)
        if requester.environment or not requester.sub_is(f"ref:{MAIN}") \
                or not requester.sub.startswith(f"repo:{requester.repository.split('/', 1)[0]}@"):
            raise Refused(403, "not-the-plan-job")
        rows = body.get("packages") if isinstance(body, dict) and set(body) == {"packages"} else None
        if not isinstance(rows, list) or not 0 < len(rows) <= MAX_ROWS:
            raise Refused(400, "not-a-wave")
        owner = self.controlplane.split("/", 1)[0]
        taken: list[Row] = []
        for row in rows:
            if not isinstance(row, dict) or set(row) != ROW_KEYS or not all(isinstance(v, str) for v in row.values()):
                raise Refused(400, "not-a-wave")
            if not REPOSITORY.fullmatch(row["repository"]) or row["repository"].split("/", 1)[0] != owner \
                    or not PACKAGE.fullmatch(row["package"]) or not VERSION.fullmatch(row["version"]) \
                    or not SHA.fullmatch(row["sha"]) or not HEX64.fullmatch(row["plan_sha256"]):
                raise Refused(400, "not-a-wave")
            if any(t.repository == row["repository"] for t in taken):
                raise Refused(400, "one-package-per-repository")
            taken.append(Row(**row))
        with self._lock:
            for earlier in self.waves.values():
                if earlier.requester.same(requester):
                    return earlier
            failed = self._failed_twice()
            for row in taken:
                if row.repository in failed:
                    row.state, row.reason = "dropped", "failed-twice"
            wave = Wave(self._new_id(), requester, taken, wave_sha256([r.plan() for r in taken]), self.clock())
            self._move(wave, "planned")
            self._keep(wave)
        self.log(f"convergence: wave {wave.id}: {len(taken)} packages planned")
        return wave

    def _new_id(self) -> str:
        return f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(self.clock()))}-{secrets.token_hex(4)}"

    def _keep(self, wave: Wave) -> None:
        self.waves[wave.id] = wave
        while len(self.waves) > KEEP:
            self.waves.pop(next(iter(self.waves)))

    def _failed_twice(self) -> set[str]:
        since = self.clock() - FAILED_WINDOW
        counts: dict[str, int] = {}
        for release in list(self.releases.releases.values()):
            if release.wave and release.state == "failed" and release.at >= since:
                counts[release.target] = counts.get(release.target, 0) + 1
        return {repository for repository, n in counts.items() if n >= 2}

    # --- GET /waves/ID ---------------------------------------------------------------------------

    def get(self, id_: str, requester: Requester) -> Wave:
        return self._of_run(id_, requester)

    def answer(self, wave: Wave) -> dict[str, Any]:
        rows = []
        for r in wave.rows:
            release = self.releases.get(r.release) if r.release else None
            rows.append({**r.plan(), "state": release.state if release else r.state,
                         **({"release": r.release} if r.release else {}),
                         **({"reason": release.reason if release else r.reason}
                            if (release.reason if release else r.reason) else {}),
                         **({"pr": release.pr} if release and release.pr else {})})
        return {"id": wave.id, "sha256": wave.sha256, "state": wave.state, "run": wave.run_url,
                **({"approver": wave.approver} if wave.approver else {}),
                **({"reason": wave.reason} if wave.reason else {}), "packages": rows}

    # --- POST /waves/ID/approve (R1, R2) ---------------------------------------------------------

    def approve(self, id_: str, requester: Requester, body: Any) -> Wave:
        """The wave approved by one squad member, its packages released, or refused."""
        self.check_run(requester)
        wave = self._of_run(id_, requester)
        self.check_environment(requester)
        sha = body.get("sha256") if isinstance(body, dict) else None
        if not isinstance(sha, str) or sha != wave.sha256:
            raise Refused(403, "not-the-planned-wave")
        # One wave approved at a time: the lock is held through GitHub's reads, so a plan or done
        # of another run waits for them.
        with self._lock:
            if wave.state != "planned":
                return wave
            try:
                approver = self.approver_of(requester)
            except Refused as e:
                if e.status == 503:
                    raise
                wave.reason = e.reason
                self._settle(wave, "refused")
                return wave
            wave.approver, wave.approve = approver, requester
            for row in wave.rows:
                if row.state == "planned":
                    self._release(wave, row, requester, approver)
            self._settle(wave, "approved")
        return wave

    def approvals_of(self, repository: str, run_id: str) -> list[dict[str, Any]]:
        """GitHub's record of who approved or rejected a run."""
        listed = self.github.get(f"/repos/{repository}/actions/runs/{quote(run_id)}/approvals",
                                 minted(self.actions_token, repository.split("/", 1)[1]))
        return [e for e in listed or [] if isinstance(e, dict)]

    def approver_of(self, run: Requester) -> str:
        """The one squad member who approved the run at GitHub, with no rejection."""
        entries = [e for e in self.approvals_of(run.repository, run.run_id)
                   if any(isinstance(env, dict) and env.get("name") == ENVIRONMENT for env in e.get("environments") or [])]
        if any(e.get("state") == "rejected" for e in entries):
            raise Refused(403, "rejected")
        approved = [e for e in entries if e.get("state") == "approved"]
        login = str((approved[0].get("user") or {}).get("login", "")) if len(approved) == 1 else ""
        if not LOGIN.fullmatch(login):
            raise Refused(409, "not-one-approval")
        if not self.in_squad(run.repository, login):
            raise Refused(403, "not-in-squad")
        return login

    def in_squad(self, repository: str, login: str) -> bool:
        """Whether `login` is an active member of the release squad of the repository's owner."""
        owner = repository.split("/", 1)[0]
        membership = self.github.get(f"/orgs/{quote(owner)}/teams/{SQUAD}/memberships/{quote(login)}",
                                     minted(self.members_token))
        return isinstance(membership, dict) and membership.get("state") == "active"

    def not_enrolled(self, wave: Wave, login: str) -> list[str]:
        """The packages an approval by `login` would leave out, as their release.json has no key of theirs."""
        token = minted(self.read_token)
        return [r.package for r in wave.rows if r.state == "planned" and not self._keys(r, token).get(login)]

    def _release_json(self, row: Row, token: str) -> Any:
        found = self.github.get(f"/repos/{row.repository}/contents/release.json?ref={row.sha}", token)
        try:
            return json.loads(base64.b64decode(str((found or {}).get("content", ""))))
        except ValueError:
            return None

    def _keys(self, row: Row, token: str) -> dict[str, Any]:
        """The enrolled keys by login, none when its release.json can't be used."""
        release_json = self._release_json(row, token)
        keys = release_json.get("keys") if isinstance(release_json, dict) else None
        return keys if isinstance(keys, dict) else {}

    def _release(self, wave: Wave, row: Row, run: Requester, approver: str) -> None:
        """The row released, or dropped with its reason (R2: the engine's own read of main)."""
        token = minted(self.read_token)
        main = self.github.get(f"/repos/{row.repository}/commits/main", token)
        if not isinstance(main, dict) or main.get("sha") != row.sha:
            row.state, row.reason = "dropped", "moved"
            return
        release_json = self._release_json(row, token)
        if not isinstance(release_json, dict) or release_json.get("name") != row.package:
            row.state, row.reason = "dropped", "not-this-package"
            return
        keys = release_json.get("keys")
        if not isinstance(keys, dict) or not keys.get(approver):
            row.state, row.reason = "dropped", "not-enrolled"
            return
        release = self.releases.open_wave(run, wave.id, row.repository, row.package, row.plan_sha256, row.sha, approver)
        row.state, row.release = "released", release.id

    # --- a tier of a whole wave (whole_waves.py) ---------------------------------------------------

    def open_tier(self, plan: Requester, rows: list[Row], approver: str, whole: str) -> Wave:
        """A wave of these rows that is a tier of `whole`, journaled; `release_tier` releases them.
        whole_waves.py checked the plan job, the list and the approver. Its cut legs are jobs beside
        that plan job."""
        with self._lock:
            failed = self._failed_twice()
            for row in rows:
                if row.repository in failed:
                    row.state, row.reason = "dropped", "failed-twice"
            wave = Wave(self._new_id(), plan, rows, wave_sha256([r.plan() for r in rows]), self.clock(),
                        approver=approver, approve=plan, whole=whole)
            self._move(wave, "planned")
            self._keep(wave)
        return wave

    def release_tier(self, wave: Wave) -> None:
        """The tier's rows released. Asked again after GitHub did not answer, it goes on where it was."""
        with self._lock:
            if wave.state != "planned" or wave.approve is None:
                return
            for row in wave.rows:
                if row.state == "planned":
                    self._release(wave, row, wave.approve, wave.approver)
            self._settle(wave, "approved")

    # --- POST /waves/ID/done (R6) ----------------------------------------------------------------

    def done(self, id_: str, requester: Requester, body: Any) -> Wave:
        """What the run's done job found of each package's tag and registry, journaled as the wave's end."""
        wave = self._of_run(id_, requester)
        self.check_run(requester, TIER_WORKFLOW if wave.whole else WORKFLOW)
        if requester.environment or wave.approve is None or not is_leg(wave.approve, requester):
            raise Refused(403, "not-the-done-job")
        found = body.get("packages") if isinstance(body, dict) and set(body) == {"packages"} else None
        if not isinstance(found, list) or len(found) > MAX_ROWS:
            raise Refused(400, "not-what-was-found")
        rows = {r.repository: r for r in wave.rows}
        for each in found:
            if not isinstance(each, dict) or set(each) != {"repository", "tag", "registry", "found"} \
                    or each["repository"] not in rows or not isinstance(each["tag"], str) or len(each["tag"]) > 100 \
                    or not places(each["registry"]) or not isinstance(each["found"], bool):
                raise Refused(400, "not-what-was-found")
        out = {each["repository"] for each in found if each["found"]}
        # The done job waited for every leg, so one that died says nothing more, and a tier's run goes on for long.
        for row in wave.rows if wave.whole else []:
            release = self.releases.get(row.release) if row.release and row.repository not in out else None
            if release is not None and release.state == "cutting":
                self.end_cut(release, "its cut ended without a bundle")
        self.on_done(sorted(rows))
        with self._lock:
            if wave.state == "done":
                return wave
            for each in found:
                rows[each["repository"]].found = {k: each[k] for k in ("tag", "registry", "found")}
            self._settle(wave, "done")
        return wave

    # --- the journal ---------------------------------------------------------------------------

    def _settle(self, wave: Wave, state: str) -> None:
        try:
            self._move(wave, state)
        except Refused:  # the outcome stands; the log keeps it
            self.log(f"convergence: wave {wave.id}: its outcome ({state}) was not journaled")
            wave.state = state
        self.log(f"convergence: wave {wave.id}: {state}{f' ({wave.reason})' if wave.reason else ''}")

    def _move(self, wave: Wave, state: str) -> None:
        from .approvals import JournalRefused
        was = wave.state
        wave.state = state
        wave.changes.append({"state": state, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.clock()))})
        try:
            self.ledger.append({"schema": SCHEMA, **wave.record()})
        except JournalRefused:
            wave.state = was
            wave.changes.pop()
            raise Refused(503, "journal-refused") from None
