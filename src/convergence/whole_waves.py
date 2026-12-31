"""A whole wave: every package that is due, tier after tier, on one approval ("One approval for a
whole wave", approved by design review with AO1-AO6 in reviews/all-releases-waves.md).

    GET  /whole-waves/ID           the list, and what became of each package: for its own run
    POST /whole-waves/ID/approve   {"sha256": HEX}   (the approve job, in the environment release-wave)
    POST /whole-waves/ID/tiers     {"tier": 1, "packages": [...], "out": [...], "held": [...]}

A person presses Start in the console (`begin`). The engine makes the list from what it last read of
each governed, public repository: the package, main's commit, and how big a step its changes are. It
journals it on storage's head `convergence.whole-waves`, then starts release-controlplane's
`whole-wave.yml` with the wave's id and the SHA-256 of the list, which are in the run's inputs and
its name. A restart between the two finds the run again by that name.

**The approval.** The run's approve job comes first and waits in the environment `release-wave`. One
member of the release squad approves it at GitHub, as themselves (consents.py takes them there), and
that covers the list: no later job waits in an environment, and nothing approves one. The engine takes
the approve job on waves.py's own terms, and only from the run it started for this wave.

**A tier** is a wave of waves.py, with its releases, its cut legs and its done job as ever; only it is
opened here, approved already. Its plan job is a job of the approved run (the same repository, commit,
run and attempt) in pubrules' `release-tier.yml`, at the tag and commit the approve job's
`whole-wave.yml` was. It can hold only packages of the list, each once, and only at the commit that was
approved. Whether the approver is in the squad still, and each release.json enrols them still, is read
again for every tier.

A tier says why the packages it doesn't hold can't go (`out`) or wait (`held`), as pubfleet found
(`waves --next --wave`). What became of a package that was in a tier is that tier's word: released
once its done job found it, failed when it failed or was not found.

**Between two tiers** a package that waited may move to the versions just released: that change is made
by a process the approval names, and no other merge is taken (wave_updates.py, wave_changes.py). The
processes are part of what is approved: with any, the SHA-256 is of them and the list.

**It ends** when a tier's plan finds nothing left, or its run is over: `look`, every EVERY seconds while
one is open, asks GitHub. A wave that nobody approves within APPROVE_SECONDS is cancelled there and
ends. Stop, by a person, is journaled: no tier is opened after it, and the one under way goes to its
end. None is opened either once LASTS seconds passed since the approval, or after TIERS of them.

While one is open neither the nightly nor a wave of waves.py is started (`holds`), and none starts while
one of those runs.
"""

from __future__ import annotations

import copy
import hashlib
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import quote

from . import packages
from .approvals import JournalRefused
from .callers import MAIN, Refused, Requester
from .dispatches import OPEN as GOING, epoch, iso_of
from .freezes import Refused as Said
from .packages import BREAKING, FIX, NEW, SIZES
from .releases import HEX64, PACKAGE
from .runner_cuts import canonical
from .wave_changes import names_of
from .wave_updates import Updates
from .waves import CONTROLPLANE, ENVIRONMENT, MAX_ROWS, REPOSITORY, ROW_KEYS, TIER_WORKFLOW, VERSION, Row, Wave, Waves, is_leg
from .waves import WORKFLOW as WAVE_WORKFLOW  # its caller's in the controlplane too: one tier, or one package
from .workflows import minted

JOB = "wave.start"  # the console's (catalogue.py)
HEAD = "convergence.whole-waves"
SCHEMA = "convergence-whole-wave/1"
WORKFLOW = ".github/workflows/whole-wave.yml"  # pubrules' (approve, then the tiers), and its caller's in the controlplane
NIGHTLY = ".github/workflows/fleet-nightly.yml"  # the controlplane's
EVENTS = ("workflow_dispatch",)
TIERS = 8  # the workflow holds so many
MAX_LIST = 200  # a run's matrix takes 256
WHY = 300  # of a reason, which is a line on a page: pubfleet joins every one `pubrel ready` gave
KEEP = 20
RESTORE_EVENTS = 200  # the journal events read back at start: a wave writes one for each tier, and four or five more
RESTORED = 24 * 3600
EVERY = 15.0  # seconds between two looks while a wave is open
APPROVE_SECONDS = 3600.0  # from Start to the approval
LASTS = 6 * 3600.0  # from the approval to the last tier's start
LOST = 600.0  # a start with no run found after this long started none
OPEN = ("starting", "waiting", "approved")
LATER = ("processes", "names", "updates")  # what a wave's record has only where it takes updates
PLAIN = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")  # a version whose steps can be told apart
OUT = ("nothing", "moved", "left-out")  # what a tier's plan may say of a package that can't go


@dataclass
class Listed:
    """One package of the approved list. The approval is of the first four; the last three are only in
    the journal once they say something."""
    repository: str
    package: str
    sha: str
    size: str  # breaking, new or fix
    version: str  # its newest one at Start, "" for none
    tier: int  # the forecast's
    outcome: str = "waiting"  # waiting, released, nothing, failed, moved or left-out
    why: str = ""
    state: str = "planned"  # as waves.py's Row has it, which Waves.not_enrolled reads
    now: str = ""  # the commit an accepted update made of `sha`
    needs: list[str] = field(default_factory=list)  # the repositories of the wave it waited for last
    update: dict[str, Any] = field(default_factory=dict)  # what its one update did (wave_updates.py)

    @property
    def at(self) -> str:
        """The commit the wave takes of it."""
        return self.now or self.sha

    def record(self) -> dict[str, Any]:
        more = {k: v for k in ("now", "needs", "update") if (v := getattr(self, k))}
        return {**self.approved(), "version": self.version, "tier": self.tier, "outcome": self.outcome, "why": self.why, **more}

    def approved(self) -> dict[str, str]:
        return {"repository": self.repository, "package": self.package, "sha": self.sha, "size": self.size}


@dataclass
class Whole:
    id: str
    by: str  # who pressed Start
    rows: list[Listed]
    sha256: str
    at: float
    repository: str = CONTROLPLANE
    run_id: str = ""
    state: str = "starting"  # starting, waiting, approved, done, refused, ended
    why: str = ""
    approver: str = ""
    approve: Requester | None = None
    tiers: list[str] = field(default_factory=list)  # the ids of waves.py's waves, "" for one that held nothing
    stopped: dict[str, str] = field(default_factory=dict)  # by, at
    changes: list[dict[str, str]] = field(default_factory=list)
    processes: list[dict[str, Any]] = field(default_factory=list)  # whose merges it takes, as they were approved
    names: dict[str, list[str]] = field(default_factory=dict)  # of the packages of each repository of ours, at Start
    updates: list[dict[str, Any]] = field(default_factory=list)

    @property
    def run_url(self) -> str:
        return f"https://github.com/{self.repository}/actions/" + (
            f"runs/{self.run_id}" if self.run_id else f"workflows/{WORKFLOW.rpartition('/')[2]}")

    @property
    def awaits(self) -> bool:
        """Whether an approval is what it needs now."""
        return self.state in ("starting", "waiting")

    @property
    def name(self) -> str:
        return f"Release wave {self.id}"

    def since(self, state: str) -> float:
        return next((epoch(c["at"]) for c in self.changes if c["state"] == state), self.at)

    def record(self) -> dict[str, Any]:
        return {"id": self.id, "by": self.by, "sha256": self.sha256, "at": self.at, "repository": self.repository,
                "run_id": self.run_id, "state": self.state, "why": self.why, "approver": self.approver,
                "approve": self.approve.record() if self.approve else None, "tiers": self.tiers,
                "stopped": self.stopped, "changes": self.changes,
                "rows": [r.record() for r in self.rows],
                **{k: v for k in LATER if (v := getattr(self, k))}}

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> Whole | None:
        """The wave as a journal event left it; None for an event that is not one."""
        try:
            approve = record["approve"]
            return cls(**{k: record[k] for k in ("id", "by", "sha256", "at", "repository", "run_id", "state", "why",
                                                 "approver", "tiers", "stopped", "changes")},
                       **{k: record[k] for k in LATER if k in record},
                       rows=[Listed(**r) for r in record["rows"]],
                       approve=Requester.from_record(approve) if approve else None)
        except (KeyError, TypeError, ValueError):
            return None


def list_sha256(rows: list[Listed], processes: list[dict[str, Any]]) -> str:
    """Of what is approved: the list, and the processes whose merges it takes, if any."""
    listed = [r.approved() for r in rows]
    return hashlib.sha256(canonical({"packages": listed, "processes": processes} if processes else listed).encode()).hexdigest()


def bigger(before: str, after: str, size: str) -> bool:
    """Whether `after` is a bigger step from `before` than changes of this size make (pubrel's
    version.rs: from 1.0 a break is a major step, a feature a minor one; below it each is one place on)."""
    if not before:
        return False
    if not all(PLAIN.fullmatch(v) for v in (before, after)):
        return True
    old, new = ([int(n) for n in v.split(".")] for v in (before, after))
    same = next((n for n in range(3) if old[n] != new[n]), 3)  # how many places stay as they are
    least = {BREAKING: 0, NEW: 1, FIX: 2}[size] if old[0] else {BREAKING: 1, NEW: 2, FIX: 2}[size]
    return same < least


def is_tier(approve: Requester, plan: Requester) -> bool:
    """Whether `plan` is a job of the run whose approve job is `approve`, in pubrules' tier workflow at
    the same tag and commit (AO6): with no environment, and a `sub` in the repository's immutable form."""
    workflow, _, ref = approve.job_workflow_ref.partition("@")
    tier = f"{workflow.removesuffix(WORKFLOW)}{TIER_WORKFLOW}@{ref}"
    return plan.job_workflow_ref == tier and is_leg(replace(approve, job_workflow_ref=tier), plan)


class WholeWaves:
    """The whole waves, and the one that is open."""

    def __init__(self, waves: Waves, repositories: Any, fleet_runs: Any, ledger: Any,
                 dispatch_token: Callable[[str], str], *, app: str, clock: Callable[[], float] = time.time,
                 log: Callable[[str], None] = print, processes: list[dict[str, Any]] | None = None):
        self.waves, self.repositories, self.fleet_runs, self.ledger = waves, repositories, fleet_runs, ledger
        self.dispatch_token, self.app, self.clock, self.log = dispatch_token, app, clock, log
        self.wholes: dict[str, Whole] = {}
        self.lock = threading.RLock()
        self.processes, self.updates, self.lost = processes or [], Updates(self), LOST

    def start(self) -> None:
        """The waves of the last day back from the journal, each as its newest event left it."""
        self.ledger.load()
        since, seen, kept = self.clock() - RESTORED, set(), []
        for event in self.ledger.history(RESTORE_EVENTS):  # newest first
            if not isinstance(event, dict) or event.get("schema") != SCHEMA or event.get("id") in seen:
                continue
            seen.add(event.get("id"))
            whole = Whole.from_record({k: v for k, v in event.items() if k not in ("schema", "previous")})
            if whole is not None and whole.at >= since:
                kept.append(whole)
        self.wholes = {w.id: w for w in sorted(kept, key=lambda w: w.at)[-KEEP:]}

    # --- What there is ---------------------------------------------------------------------------

    @property
    def open(self) -> Whole | None:
        return next((w for w in list(self.wholes.values()) if w.state in OPEN), None)

    def holds(self, workflow: str) -> str:
        """Why a fleet run of `workflow` can't start now, or ""."""
        apart = workflow in (f"{self.waves.controlplane}/{path}" for path in (NIGHTLY, WAVE_WORKFLOW))
        return "a release wave is going" if apart and self.open is not None else ""

    def outcomes(self, whole: Whole) -> list[tuple[Listed, str, str]]:
        """Each package with what became of it so far, and why: `releasing` while its tier is under way."""
        out = {r.repository: (r.outcome, r.why) for r in whole.rows}
        for id_ in whole.tiers:
            tier = self.waves.waves.get(id_)
            for row in tier.rows if tier is not None else []:
                if out[row.repository][0] == "waiting":
                    out[row.repository] = self._of_tier(whole, tier, row)
        return [(r, *out[r.repository]) for r in whole.rows]

    def _of_tier(self, whole: Whole, tier: Wave, row: Row) -> tuple[str, str]:
        if row.state == "dropped":
            return ("moved" if row.reason == "moved" else "left-out"), row.reason
        if row.found.get("found"):
            return "released", ""
        release = self.waves.releases.get(row.release)
        if release is not None and release.state in ("failed", "refused"):
            return "failed", release.reason
        if tier.state != "done" and whole.state == "approved" and tier.id == whole.tiers[-1]:
            return "releasing", ""
        return "failed", "not confirmed on its registry"

    def released(self, whole: Whole) -> dict[str, str]:
        """The version it released of each repository so far."""
        return {row.repository: row.version for id_ in whole.tiers if (tier := self.waves.waves.get(id_)) is not None
                for row in tier.rows if row.found.get("found")}

    def _keep_outcomes(self, whole: Whole) -> None:
        """What became of each package so far, kept in the wave's own journal. A package whose tier is
        still under way has no more to say when this is asked, since the run is past that tier."""
        for row, outcome, why in self.outcomes(whole):
            row.outcome, row.why = ("failed", "not confirmed on its registry") if outcome == "releasing" else (outcome, why)

    def over(self, whole: Whole) -> str:
        """Why no other tier is opened, or ""."""
        if whole.state != "approved":
            return f"it is {whole.state}"
        if whole.stopped:
            return "it was stopped"
        if self.clock() - whole.since("approved") > LASTS:
            return f"{LASTS / 3600:.0f} hours passed since its approval"
        if any(id_ and id_ not in self.waves.waves for id_ in whole.tiers):
            return "what an earlier tier released is not known any more"
        return f"it had its {TIERS} tiers" if len(whole.tiers) >= TIERS else ""

    # --- Start -----------------------------------------------------------------------------------

    def listing(self) -> tuple[list[Listed], str]:
        """Every package that is due, in the order they go, or why there is no such list now."""
        due, problem = packages.due_now(self.repositories)
        rows = [Listed(**row) for row in due]
        if problem or not rows:
            return [], problem or "Nothing is due"
        return (rows, "") if len(rows) <= MAX_LIST else ([], f"More than {MAX_LIST} packages are due")

    def blocked(self) -> str:
        """Why a person can't start one now, as far as is known without asking GitHub, or ""."""
        if self.open is not None:
            return "A release wave is going"
        rows = list(self.fleet_runs.rows)
        for path, what in ((NIGHTLY, "The nightly"), (WAVE_WORKFLOW, "A release")):
            if any(r["workflow"] == f"{self.waves.controlplane}/{path}" and r["state"] in GOING for r in rows):
                return f"{what} is running. Wait for it to end."
        return self.listing()[1]

    def _fresh(self) -> list[Listed]:
        """The list, with each package on it read again first."""
        rows, problem = self.listing()
        if not problem:
            self.repositories.look_again([r.repository for r in rows])
            rows, problem = self.listing()
        if problem:
            raise Said(problem)
        return rows

    def job(self) -> dict[str, Any]:
        """The start, as the console lists it."""
        return {"id": JOB, "title": "Start the release wave",
                "help": "Releases every package that is due, tier after tier. You approve once, at GitHub, before the first.",
                "words": ["release", "publish", "tier"], "area": packages.AREA, "permission": "release", "care": "changes",
                "cancel": "none", "when": "", "next": "", "asks": [], "asks_first": True, "blocked": self.blocked(),
                "question": {"title": "", "lines": [], "note": "", "confirm": "See what goes"}}

    def question(self) -> dict[str, Any]:
        """What a person is asked, with every package and its changes, and the list's SHA-256 as `seen`."""
        rows = self._fresh()
        count = max(r.tier for r in rows)
        changes = {slug: s.releases.packages[0].waits for slug, s in self.repositories.seen.items() if s.releases}
        tiers = [[{"name": r.package, "size": r.size, "version": r.version,
                   "changes": sorted(changes[r.repository], key=lambda c: SIZES.index(packages.size_of([c])))}
                  for r in sorted(rows, key=lambda r: (SIZES.index(r.size), r.package)) if r.tier == n]
                 for n in range(1, count + 1)]
        processes = [f"{p['name'].capitalize()} between the tiers are covered too: one {p['does']}, once its checks pass."
                     for p in self.processes]
        return {"seen": list_sha256(rows, self.processes), "question": {
            "title": f"Release {len(rows)} package{'' if len(rows) == 1 else 's'}, signed with your key?",
            "lines": [f"They go in {count} tiers, one after the other. Your approval at GitHub covers all of them." if count > 1
                      else "Your approval at GitHub covers all of them.",
                      "Each is released as its main is now. " + ("Anything else that is merged" if processes else "What is merged")
                      + " into one before its turn takes it out of this wave.", *processes],
            "tiers": tiers, "note": "", "confirm": "Continue to GitHub"}}

    def begin(self, seen: Any, by: str) -> Whole:
        """The wave of the list this person was shown, journaled, then its run started."""
        with self.lock:
            rows = self._fresh()
            if seen != list_sha256(rows, self.processes):
                raise Said("What is due is not what you were shown. Look at it again.")
            if why := self.blocked():
                raise Said(why)
            for path in (NIGHTLY, WAVE_WORKFLOW):
                try:
                    waiting = self.fleet_runs.in_flight(f"{self.waves.controlplane}/{path}")
                except Exception:  # noqa: BLE001 - GitHub not read: nothing is started
                    raise Said("GitHub could not be read: nothing was started") from None
                if waiting:
                    raise Said(f"{waiting[0].upper()}{waiting[1:]}. Wait for it to end.")
            now = self.clock()
            whole = Whole(f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(now))}-{secrets.token_hex(4)}", by, rows,
                          list_sha256(rows, self.processes), now, self.waves.controlplane)
            if self.processes:
                whole.processes = copy.deepcopy(self.processes)
                whole.names = {slug: names_of(slug, seen_) for slug, seen_ in self.repositories.seen.items()}
            try:
                self._move(whole, "starting")
            except Refused:
                raise Said("The journal refused it: nothing was started") from None
            self.wholes[whole.id] = whole
            while len(self.wholes) > KEEP:
                self.wholes.pop(next(iter(self.wholes)))
            self._dispatch(whole)
        if whole.state == "ended":
            raise Said(f"GitHub did not start it: {whole.why}")
        return whole

    def _dispatch(self, whole: Whole) -> None:
        run_id, why = self.dispatch(whole.repository, WORKFLOW.rpartition("/")[2], {"wave": whole.id, "sha256": whole.sha256})
        if why:
            self._settle(whole, "ended", why)
        elif run_id:
            self._found(whole, run_id)

    def dispatch(self, repository: str, file: str, inputs: dict[str, str]) -> tuple[str, str]:
        """A workflow started on main: its run's id, and why none was started. With neither, it may have
        started all the same: `look` finds it by its name."""
        try:
            status, found = self.waves.github.call(
                "POST", f"/repos/{repository}/actions/workflows/{file}/dispatches",
                minted(self.dispatch_token, repository.split("/", 1)[1]),
                {"ref": MAIN.removeprefix("refs/heads/"), "inputs": inputs, "return_run_details": True}, "dispatch")
        except Refused as e:  # with no token minted, nothing was asked
            return "", "the engine's App may not start it" if e.reason == "github-refused" else ""
        if status >= 400:
            return "", f"GitHub answered {status}"
        run_id = str(found.get("workflow_run_id") or "") if isinstance(found, dict) else ""
        return run_id if run_id.isdigit() else "", ""

    def _found(self, whole: Whole, run_id: str) -> None:
        whole.run_id = run_id
        self._settle(whole, "waiting")

    def _find(self, whole: Whole) -> None:
        if run_id := self.named(whole.repository, WORKFLOW.rpartition("/")[2], whole.name):
            self._found(whole, run_id)

    def named(self, repository: str, file: str, name: str) -> str:
        """The run of a workflow the engine started, by its name, or "": the first, whatever came after it."""
        listed = self.waves.github.get(f"/repos/{repository}/actions/workflows/{file}/runs?event=workflow_dispatch&per_page=30") or {}
        mine = [r["id"] for r in listed.get("workflow_runs") or [] if r.get("display_title") == name
                and (r.get("actor") or {}).get("login") == f"{self.app}[bot]"]
        return str(min(mine)) if mine else ""

    # --- The run -----------------------------------------------------------------------------------

    def _of_run(self, id_: str, requester: Requester) -> Whole:
        """The wave, for a job of the run that was started for it and no other."""
        with self.lock:
            whole = self.wholes.get(id_)
            if whole is not None and whole.state == "starting" and not whole.run_id:
                self._find(whole)
        if whole is None or requester.kind != "github" or requester.repository != whole.repository \
                or not whole.run_id or requester.run_id != whole.run_id:
            raise Refused(403, "not-your-wave")
        return whole

    def get(self, id_: str, requester: Requester) -> Whole:
        """The wave for its run. The job a tier begins with asks here, so the update before it starts now."""
        whole = self._of_run(id_, requester)
        with self.lock:
            if whole.processes and whole.approve is not None and is_tier(whole.approve, requester):
                self.updates.begin(whole)
        return whole

    def answer(self, whole: Whole, tier: int = 0) -> dict[str, Any]:
        """The wave as its run reads it. `next` says whether another tier may be opened, and `tier`
        its number; while `updating` it isn't yet. `opened` is the one just asked for, as waves.py answers a wave, null when it holds nothing."""
        over = self.over(whole)
        opened = self.waves.waves.get(whole.tiers[tier - 1]) if 0 < tier <= len(whole.tiers) else None
        return {"id": whole.id, "sha256": whole.sha256, "state": whole.state, "run": whole.run_url,
                "approver": whole.approver, "next": not over, "tier": len(whole.tiers) + 1, "why": whole.why or over,
                "updating": not over and self.updates.going(whole) is not None, "processes": whole.processes,
                "packages": [{**r.approved(), "now": r.at, "version": r.version, "tier": r.tier, "why": why,
                              "outcome": "failed" if outcome == "releasing" else outcome}
                             for r, outcome, why in self.outcomes(whole)],
                "opened": self.waves.answer(opened) if opened is not None else None}

    def approve(self, id_: str, requester: Requester, body: Any) -> Whole:
        """The wave approved by one squad member at GitHub, or refused: waves.py's own terms."""
        self.waves.check_run(requester, WORKFLOW, EVENTS)
        whole = self._of_run(id_, requester)
        self.waves.check_environment(requester)
        if not isinstance(body, dict) or body.get("sha256") != whole.sha256:
            raise Refused(403, "not-the-planned-wave")
        with self.lock:
            if whole.state != "waiting":
                return whole
            try:
                approver = self.waves.approver_of(requester)
            except Refused as e:
                if e.status == 503:
                    raise
                self._settle(whole, "refused", e.reason)
                return whole
            whole.approver, whole.approve = approver, requester
            self._move(whole, "approved")  # not journaled, no tier could be opened after a restart: the job asks again
        return whole

    def tier(self, id_: str, requester: Requester, body: Any) -> tuple[Whole, int]:
        """The next tier opened, approved already: its number, with what of the list can't go or waits."""
        self.waves.check_run(requester, TIER_WORKFLOW, EVENTS)
        whole = self._of_run(id_, requester)
        if whole.approve is None or not is_tier(whole.approve, requester):
            raise Refused(403, "not-a-tier-of-the-approved-run")
        number, rows, out, held = self._asked(whole, body)
        with self.lock:
            if number <= len(whole.tiers):  # its answer was lost, and it asks again
                if whole.tiers[number - 1]:
                    opened = self.waves.waves.get(whole.tiers[number - 1])
                    if opened is None:
                        return whole, 0
                    self.waves.release_tier(opened)
                return whole, number
            if number != len(whole.tiers) + 1:
                raise Refused(409, "not-the-next-tier")
            if self.over(whole):
                return whole, 0
            if self.updates.going(whole) is not None:
                raise Refused(409, "an-update-is-under-way")
            before = [(r.outcome, r.why, r.needs) for r in whole.rows]
            try:
                opened = self._open(whole, requester, rows, out, held)
            except Refused:  # nothing was opened: the same plan may be posted again
                for row, was in zip(whole.rows, before, strict=True):
                    row.outcome, row.why, row.needs = was
                raise
            if opened is None:
                return whole, 0
            self.waves.release_tier(opened)
        return whole, number

    def _open(self, whole: Whole, requester: Requester, rows: list[dict[str, str]], out: list[dict[str, str]],
              held: list[dict[str, Any]]) -> Wave | None:
        """What a tier's plan says kept on the list, and the tier it holds journaled, or None for none."""
        self._keep_outcomes(whole)
        listed = {r.repository: r for r in whole.rows}
        if any(listed[each["repository"]].outcome != "waiting" for each in [*rows, *out, *held]):
            raise Refused(403, "not-waiting-its-turn")
        for each in out:
            listed[each["repository"]].outcome = each["outcome"]
            listed[each["repository"]].why = each["why"]
        for each in held:
            listed[each["repository"]].why = each["why"]
            listed[each["repository"]].needs = each.get("needs", [])
        going = []
        for each in rows:
            mine = listed[each["repository"]]
            if bigger(mine.version, each["version"], mine.size):
                mine.outcome, mine.why = "left-out", f"{each['version']} is a bigger step than was approved"
            else:
                mine.why = ""
                going.append(Row(**each))
        if not going:
            if rows:  # each was left out here: what needs them, and what doesn't, is the next plan's to say
                whole.tiers.append("")
                self._journal_tier(whole)
            else:
                self._settle(whole, "done")
            return None
        if not self.waves.in_squad(whole.repository, whole.approver):
            self._settle(whole, "ended", f"{whole.approver} is not in the release squad any more")
            return None
        opened = self.waves.open_tier(requester, going, whole.approver, whole.id)
        whole.tiers.append(opened.id)
        self._journal_tier(whole)
        return opened

    def _journal_tier(self, whole: Whole) -> None:
        """The wave with its newest tier; one that nobody knows of releases nothing, and is asked for again."""
        try:
            self.journal(whole)
        except Refused:
            whole.tiers.pop()
            raise

    def _asked(self, whole: Whole, body: Any) -> tuple[int, list[dict[str, str]], list[dict[str, str]], list[dict[str, Any]]]:
        """A tier's plan, once each package it names is of the list, and at the commit the wave takes of it.
        What is held may say which repositories it `needs`."""
        bad = Refused(400, "not-a-tier")
        if not isinstance(body, dict) or set(body) != {"tier", "packages", "out", "held"} \
                or type(body["tier"]) is not int or not 1 <= body["tier"] <= TIERS:
            raise bad
        shapes = {"packages": ROW_KEYS, "out": {"repository", "package", "outcome", "why"},
                  "held": {"repository", "package", "why"}}
        listed, named = {r.repository: r for r in whole.rows}, set()
        for key, keys in shapes.items():
            if not isinstance(body[key], list) or len(body[key]) > (MAX_ROWS if key == "packages" else MAX_LIST):
                raise bad
            for row in body[key]:
                needs = row.get("needs", []) if isinstance(row, dict) and key == "held" else []
                if not isinstance(row, dict) or set(row) - ({"needs"} if key == "held" else set()) != keys \
                        or not isinstance(needs, list) or len(needs) > MAX_LIST or not all(isinstance(n, str) and REPOSITORY.fullmatch(n) for n in needs) \
                        or not all(isinstance(v, str) for k, v in row.items() if k != "needs") \
                        or not REPOSITORY.fullmatch(row["repository"]) or not PACKAGE.fullmatch(row["package"]) \
                        or row["repository"] in named:
                    raise bad
                named.add(row["repository"])
                mine = listed.get(row["repository"])
                if mine is None or mine.package != row["package"]:
                    raise Refused(403, "not-on-the-list")
                if key == "out" and row["outcome"] not in OUT:
                    raise bad
                if key == "packages":
                    if not VERSION.fullmatch(row["version"]) or not HEX64.fullmatch(row["plan_sha256"]):
                        raise bad
                    if row["sha"] != mine.at:
                        raise Refused(403, "not-the-approved-commit")
        out, held = ([{**row, "why": row["why"][:WHY]} for row in body[key]] for key in ("out", "held"))
        return body["tier"], body["packages"], out, held

    # --- A person ----------------------------------------------------------------------------------

    def stop(self, id_: str, by: str) -> None:
        """No other tier: one that was not approved yet ends at once, and its run is cancelled."""
        with self.lock:
            whole = self.wholes.get(id_)
            if whole is None or whole.state not in OPEN or whole.stopped:
                raise Said("This wave can't be stopped now")
            whole.stopped = {"by": by, "at": iso_of(self.clock())}
            try:
                self.journal(whole)
            except Refused:
                whole.stopped = {}
                raise Said("The journal refused it: it goes on") from None
            if whole.awaits:
                self._cancel(whole, f"stopped by {by} before it was approved")
            else:
                try:
                    self.updates.look(whole)
                except Refused:
                    pass  # GitHub doesn't answer: the next look does it

    def _cancel(self, whole: Whole, why: str) -> None:
        """Ends a wave that was not approved, and its run. The engine takes no approval of it after this,
        so a run that could not be cancelled releases nothing."""
        self._settle(whole, "ended", why)
        if not whole.run_id:
            return
        try:
            self.waves.github.call("POST", f"/repos/{whole.repository}/actions/runs/{quote(whole.run_id)}/cancel",
                                   minted(self.dispatch_token, whole.repository.split("/", 1)[1]), None, "dispatch")
        except Refused:
            self.log(f"convergence: whole wave {whole.id}: its run could not be cancelled")

    # --- Each look -----------------------------------------------------------------------------------

    def look(self) -> None:
        """The open wave followed: its run found, its hour watched, and its run's end taken as its own."""
        with self.lock:
            whole = self.open
            if whole is None:
                return
            now = self.clock()
            if not whole.run_id:
                self._find(whole)
                if not whole.run_id:
                    if whole.stopped or now - whole.at > LOST:
                        self._settle(whole, "ended", "no run of it was found on GitHub")
                    return
            run = self.waves.github.get(f"/repos/{whole.repository}/actions/runs/{quote(whole.run_id)}")
            if not isinstance(run, dict) or run.get("status") == "completed":
                said = str((run or {}).get("conclusion") or "gone")
                if whole.state == "approved":
                    self.updates.look(whole, "its run ended")
                    if self.updates.going(whole) is not None:
                        return  # its run isn't found yet, so it can't be cancelled either
                    self._keep_outcomes(whole)
                    self._settle(whole, "done", "" if said == "success" else f"its run on GitHub ended: {said}")
                else:
                    self._settle(whole, "ended", f"its run on GitHub ended before it was approved: {said}")
            elif whole.awaits and now - whole.at > APPROVE_SECONDS and not self._just_approved(whole):
                self._cancel(whole, "nobody approved it within an hour")
            elif whole.state == "approved":
                self.updates.look(whole)

    def _just_approved(self, whole: Whole) -> bool:
        """Whether GitHub has an approval that the run's approve job is yet to bring: it has another hour."""
        if self.clock() - whole.at > 2 * APPROVE_SECONDS:
            return False
        return any(e.get("state") == "approved" and any(v.get("name") == ENVIRONMENT for v in e.get("environments") or [])
                   for e in self.waves.approvals_of(whole.repository, whole.run_id))

    def loop(self, stop: threading.Event, every: float = EVERY) -> None:  # pragma: no cover - the pod's thread
        while not stop.wait(every):
            try:
                self.look()
            except Exception as e:  # noqa: BLE001 - looked at again next time
                self.log(f"convergence: whole waves: {type(e).__name__}: {e}")

    # --- The journal ---------------------------------------------------------------------------------

    def journal(self, whole: Whole) -> None:
        try:
            self.ledger.append({"schema": SCHEMA, **whole.record()})
        except JournalRefused:
            raise Refused(503, "journal-refused") from None

    def _move(self, whole: Whole, state: str) -> None:
        was, whole.state = whole.state, state
        whole.changes.append({"state": state, "at": iso_of(self.clock())})
        try:
            self.journal(whole)
        except Refused:
            whole.state = was
            whole.changes.pop()
            raise

    def _settle(self, whole: Whole, state: str, why: str = "") -> None:
        """What happened, kept whether or not the journal takes it."""
        whole.why = why
        try:
            self._move(whole, state)
        except Refused:
            self.log(f"convergence: whole wave {whole.id}: {state} was not journaled")
            whole.state = state
            whole.changes.append({"state": state, "at": iso_of(self.clock())})
        self.log(f"convergence: whole wave {whole.id}: {state}{f' ({why})' if why else ''}")
