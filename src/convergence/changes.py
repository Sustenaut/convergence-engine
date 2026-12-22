"""Changes to the access config confirmed on /access: one at a time, from pull request to Fulfil.

A person with edit rights (a controller, or a holder of `access-proposer`) confirms a change in
the page's modal: a person's sets joined and left, a new person, a set made or edited. The
confirmation is the approval (David, 2026-12-10). The engine then:

1. opens one pull request on release-state for it (proposals.py: checked as the converger
   would, state.json's blob as the page read it), branch `access/<kind>-<id>`;
2. waits for release-state's required checks, bringing the branch up to date when main has
   moved, and merges it (as a merge commit) as the engine's app, once it has read back that the pull
   request changes state.json's `access` block and nothing else. release-state's ruleset asks
   for no approving review, so no bypass is needed;
3. walks the auth.access unit read-only on the merge, and runs the Fulfil, approved by the
   person who confirmed, only when the plan's operations are exactly what the modal showed.
   Otherwise the change ends `needs-approval`: a Fulfil request awaits a person on /approvals,
   as any does;
4. ends `applied` when that Fulfil is done, else `failed`, saying why.

One change is in flight at a time for the whole team: every change edits the same file, and
the branch must be up to date. A second one is refused (409) naming who holds it, since when,
and its link; Remove person's and Put back's own proposals wait in line for it instead.

Cancel is a request, never assumed (David, 2026-12-10). It is recorded, and the next step
acts on it and reads back what happened: an open pull request is closed and its branch
deleted ("cancelled", once GitHub shows it closed and not merged); a merged one starts no
Fulfil ("not cancelled: already merged", the next approved Fulfil applies it); a running Fulfil
gets the run's own Stop, and the change ends as the run did. A change in flight past
TIMEOUT is cancelled the same way, by the engine. The lock is held until the outcome is read
back, so nothing lands under the next change.

Every step is one event of storage's head `convergence.access-changes` (tenant plane), before
it counts, so a new pod picks the change in flight up where it was.
"""

from __future__ import annotations

import json
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from . import access
from .approvals import JournalRefused, Ledger
from .proposals import FILE, PREFIX, Refusal, blob_sha, change_of

HEAD = "convergence.access-changes"
SCHEMA = "convergence-access-change/1"
TIMEOUT = 30 * 60
KEEP_ENDED = 50
IN_FLIGHT = ("opened", "merged", "fulfilling")
FINAL = ("applied", "failed", "cancelled", "not-cancelled", "needs-approval")
# Each kind of change, and the proposals' changes it may carry: the page's (person, invite,
# set) and the engine's own after a Remove person or Put back run.
KINDS = {"person": ("join", "leave"), "invite": ("add-person",), "set": ("describe", "grant"),
         "remove": ("remove",), "put-back": ("add-person",)}
PAGE_KINDS = ("person", "invite", "set")
BAD = ("failure", "cancelled", "timed_out", "action_required", "startup_failure", "stale")
# An operation line of the access converger's plan (pubdeploy access.plan), without its reason.
OPERATION = re.compile(r"^(?:make the (?:permission|set) \S+|describe the (?:permission|set) \S+: .*|"
                       r"put \S+ in the set \S+|take \S+ (?:from|out of) the set \S+|make an account for \S+)")


def expected(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    """What the converger's plan should do for the change from `before` to `after` (each
    pubdeploy's access.desired), as its operation lines read without their reasons."""
    from pubdeploy.access import granted
    (perms_before, members_before), (perms_after, members_after) = granted(before), granted(after)
    lines = [f"make the set {s}" for s in sorted(set(after["sets"]) - set(before["sets"]))]
    for name in sorted(set(after["sets"]) & set(before["sets"])):
        if after["sets"][name]["description"] != before["sets"][name]["description"]:
            lines.append(f"describe the set {name}: {after['sets'][name]['description']}")
    lines += [f"put {p} in the set {s}" for s, p in sorted(perms_after - perms_before)]
    lines += [f"take {p} from the set {s}" for s, p in sorted(perms_before - perms_after)]
    known = {m for _, m in members_before}
    lines += [f"make an account for {m}" for m in sorted({m for _, m in members_after} - known)]
    lines += [f"put {m} in the set {s}" for s, m in sorted(members_after - members_before)]
    lines += [f"take {m} out of the set {s}" for s, m in sorted(members_before - members_after)]
    return sorted(lines)


def operations(details: list[Any]) -> list[str]:
    """The operation lines of the converger's check, as expected() writes them."""
    return sorted(m.group(0) for d in details if (m := OPERATION.match(str(d))))


def _iso(moment: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(moment))


class Busy(Exception):
    """Another change is in flight: who holds it, since when, and its link."""

    def __init__(self, held: Change):
        super().__init__(f"{held.by}'s change is in flight since {_iso(held.at)}: wait for it to end")
        self.held: Change | None = held
        self.frozen: dict[str, Any] | None = None


class Frozen(Busy):
    """The lock is held by a freeze (freezes.py): auth is being updated, no change starts. A
    removal waits in line, as it does behind a change."""

    def __init__(self, hold: dict[str, Any]):
        Exception.__init__(self, frozen_said(hold))
        self.held, self.frozen = None, dict(hold)


def frozen_said(hold: dict[str, Any]) -> str:
    """The one sentence a freeze's refusals say: "auth is being updated: access changes are
    paused until 13:45 UTC"."""
    until = str(hold.get("until") or "")
    clock = f"{until[11:16]} UTC" if len(until) >= 16 else "it ends"
    return f"{hold.get('what') or 'auth'} is being updated: access changes are paused until {clock}"


@dataclass
class Change:
    id: str
    kind: str
    subject: str  # the person's address, or the set's name
    asked: list[dict[str, Any]]  # the proposals' changes, in order
    lines: list[str]  # what the modal showed: the plan's operations it expects
    by: str
    at: float
    step: str = "opened"
    pull: dict[str, Any] = field(default_factory=dict)  # number, url, branch
    block: dict[str, Any] = field(default_factory=dict)  # the access block as proposed
    merged: str = ""  # the merge commit
    request: str = ""  # the Fulfil's request id (approvals.py), its run /runs/ID
    said: str = ""
    cancel: dict[str, Any] = field(default_factory=dict)  # by, at: a cancel asked for
    history: list[dict[str, Any]] = field(default_factory=list)  # each step: when, and what was said

    @property
    def ended(self) -> bool:
        return self.step in FINAL

    def record(self) -> dict[str, Any]:
        return {"id": self.id, "kind": self.kind, "subject": self.subject, "asked": self.asked, "lines": self.lines,
                "by": self.by, "at": self.at, "step": self.step, "pull": self.pull, "block": self.block,
                "merged": self.merged, "request": self.request, "said": self.said, "cancel": self.cancel,
                "history": self.history}

    @classmethod
    def from_record(cls, data: dict[str, Any]) -> Change:
        return cls(**{k: data[k] for k in cls.__dataclass_fields__ if k in data})

    def shown(self) -> dict[str, Any]:
        """What the page shows of it: everything but the block."""
        out = {k: v for k, v in self.record().items() if k != "block"}
        out.update(started_at=_iso(self.at), ended=self.ended,
                   run=f"/runs/{self.request}" if self.request else "")
        return out


class Changes:
    """The access changes: started, walked step by step, cancelled, journaled."""

    def __init__(self, approvals: Any, runs: Any, proposals: Any, engine: Any, ledger: Ledger, *,
                 log: Callable[[str], None] = print, clock: Callable[[], float] = time.time,
                 new_id: Callable[[], str] = lambda: secrets.token_hex(4), timeout: float = TIMEOUT):
        self.approvals, self.runs, self.proposals, self.engine, self.ledger = approvals, runs, proposals, engine, ledger
        self.log, self.clock, self.new_id, self.timeout = log, clock, new_id, timeout
        self.current: Change | None = None
        self.done: list[Change] = []
        self.waiting: list[tuple[str, str, list[dict[str, Any]], str, str]] = []  # removals' turns, with notes
        # A freeze's hold on the lock (freezes.py): no change starts while it is there. Not a
        # change: it has no pull request, no step, and no timeout; freezes.py journals it and
        # puts it back at start.
        self.hold: dict[str, Any] | None = None
        self.lock = threading.RLock()

    # --- The journal

    def start_up(self) -> None:
        """The head read back: the change in flight and the ended ones (a new pod's)."""
        found = self.ledger.load() or {}
        current = found.get("current")
        self.current = Change.from_record(current) if current else None
        self.done = [Change.from_record(c) for c in found.get("done") or []]
        self.waiting = [(w["kind"], w["subject"], w["asked"], w["by"], w.get("note", ""))
                        for w in found.get("waiting") or []]

    def _save(self) -> None:
        self.ledger.append({"schema": SCHEMA, "current": self.current.record() if self.current else None,
                            "done": [c.record() for c in self.done[-KEEP_ENDED:]],
                            "waiting": [{"kind": k, "subject": s, "asked": a, "by": b, "note": n}
                                        for k, s, a, b, n in self.waiting]})

    def _step(self, change: Change, step: str, said: str = "", **changed: Any) -> None:
        """One step, journaled before it counts; an ended change frees the lock."""
        before = change.record()
        for key, value in changed.items():
            setattr(change, key, value)
        change.step, change.said = step, said or change.said
        change.history.append({"step": step, "at": _iso(self.clock()), "said": said})
        if change.ended and self.current is change:
            self.current = None
            self.done.append(change)
        try:
            self._save()
        except JournalRefused:
            if change.ended and change in self.done:
                self.done.remove(change)
                self.current = change
            for key, value in Change.from_record(before).record().items():
                setattr(change, key, value)
            raise
        self.log(f"convergence: access change {change.id}: {step}{': ' + said if said else ''}")

    # --- Starting

    def where(self) -> tuple[str, str, str]:
        """The repository, unit and need of the auth.access need; refused when no walk shows one."""
        found = access.unit_of(self.engine.status.services)
        if found is None:
            raise Refusal("no walk has shown an auth.access need yet", status=503)
        return found

    def start(self, kind: str, subject: str, asked: list[dict[str, Any]], by: str, blob: str = "",
              note: str = "") -> Change:
        """A confirmed change: its pull request opened, or refused (Busy while another is in
        flight). `blob` is state.json's as the page read it; "" for the engine's own (a removal's)."""
        if not asked:
            raise Refusal("nothing to change", status=400)
        changes = [change_of(a) for a in asked]
        for c in changes:
            if c["change"] not in KINDS.get(kind, ()) or c.get("address", c.get("set")) != subject:
                raise Refusal(f"a {kind} change is {' or '.join(KINDS.get(kind, ('nothing',)))} of "
                              f"{subject or 'its subject'} alone", status=400)
        with self.lock:
            if self.hold is not None:
                raise Frozen(self.hold)
            if self.current is not None:
                raise Busy(self.current)
            repository, _, _ = self.where()
            text = self._state_text(repository)
            realm, client = self._target(repository)
            opened = self.proposals.propose_all(repository, text, blob or blob_sha(text.encode("utf-8")), changes,
                                                by, realm, client, note=note,
                                                title=self._title(kind, subject, changes))
            lines = expected(*opened["want"])
            if kind == "put-back":  # the Put back run switched the account on already: no account to make
                lines = [line for line in lines if not line.startswith("make an account for ")]
            change = Change(self.new_id(), kind, subject, changes, lines, by, self.clock(),
                            pull={"number": opened["number"], "url": opened["url"], "branch": opened["branch"]},
                            block=opened["block"])
            change.history.append({"step": "opened", "at": _iso(change.at), "said": f"pull request #{opened['number']}"})
            self.current = change
            try:
                self._save()
            except JournalRefused:
                self.current = None
                self._close(repository, change)  # nothing records it: it must not merge
                raise Refusal("the journal refused it: the pull request was closed again", status=503) from None
            return change

    def queue(self, kind: str, subject: str, asked: list[dict[str, Any]], by: str, note: str = "") -> str:
        """The engine's own change (a removal's): started now, or once the one in flight ends.
        "" when started or queued, else why not."""
        try:
            self.start(kind, subject, asked, by, note=note)
        except Busy:
            with self.lock:
                self.waiting.append((kind, subject, asked, by, note))
                try:
                    self._save()
                except JournalRefused as e:  # kept in this pod's memory; lost only if it restarts first
                    self.log(f"convergence: access change for {subject}: waiting, not journaled ({e})")
            return ""
        except Refusal as e:
            return e.said
        return ""

    @staticmethod
    def _title(kind: str, subject: str, changes: list[dict[str, Any]]) -> str:
        if len(changes) == 1:
            return apply_title(changes[0])
        return f"access: {len(changes)} changes for {subject}"

    def _state_text(self, repository: str) -> str:
        clone = self.engine.clones.refresh(repository, self.engine.github_token())
        try:
            return (clone / FILE).read_text(encoding="utf-8")
        except OSError:
            raise Refusal(f"{FILE} could not be read", status=503) from None

    def _target(self, repository: str) -> tuple[str, str]:
        return access.target(self.engine.clones.path(repository))

    # --- Cancelling

    def ask_cancel(self, id_: str, by: str) -> Change:
        """A cancel asked for: recorded now, acted on by the next step."""
        with self.lock:
            change = self.current
            if change is None or change.id != id_:
                raise Refusal("that change is not in flight", status=409)
            if change.cancel:
                return change
            change.cancel = {"by": by, "at": _iso(self.clock())}
            change.history.append({"step": "cancel-asked", "at": change.cancel["at"], "said": f"by {by}"})
            try:
                self._save()
            except JournalRefused:
                change.cancel = {}
                change.history.pop()
                raise Refusal("the journal refused it: nothing changed", status=503) from None
            return change

    # --- Each step

    def tick(self) -> None:
        """The change in flight, one step on (the pod's thread calls it every few seconds; so
        does a page asking after it), then the next in line."""
        with self.lock:
            change = self.current
            if change is None:
                self._next()
                return
            if not change.cancel and self.clock() - change.at > self.timeout:
                change.cancel = {"by": "engine", "at": _iso(self.clock()),
                                 "why": f"in flight longer than {int(self.timeout // 60)} minutes"}
                change.history.append({"step": "cancel-asked", "at": change.cancel["at"],
                                       "said": change.cancel["why"]})
            try:
                {"opened": self._opened, "merged": self._merged, "fulfilling": self._fulfilling}[change.step](change)
            except JournalRefused as e:
                self.log(f"convergence: access change {change.id}: the journal refused a step ({e}); trying again")
            except Exception as e:  # noqa: BLE001 - GitHub or a walk failed this time: the next tick tries again
                self.log(f"convergence: access change {change.id}: {type(e).__name__}: {e}")
            if self.current is None:
                self._next()

    # --- A freeze's hold (freezes.py)

    def take_hold(self, hold: dict[str, Any]) -> None:
        """The lock, held by a freeze: refused (Busy) while a change is in flight, since a freeze
        waits for no one. Taking it again (an engine's restart) just puts it back."""
        with self.lock:
            if self.current is not None:
                raise Busy(self.current)
            self.hold = dict(hold)

    def release_hold(self) -> None:
        """The freeze has ended: the next removal in line, if any, starts."""
        with self.lock:
            self.hold = None
            self._next()

    def _next(self) -> None:
        while self.waiting and self.current is None and self.hold is None:
            kind, subject, asked, by, note = self.waiting.pop(0)
            refused = self.queue(kind, subject, asked, by, note)
            if refused:
                self.log(f"convergence: access change for {subject}: not proposed: {refused}")
                try:
                    self._save()  # out of the journaled line too
                except JournalRefused as e:
                    self.log(f"convergence: access change for {subject}: the journal still lists it ({e})")

    def _opened(self, change: Change) -> None:
        repository, _, _ = self.where()
        github = self.proposals.github
        pull = github.call(github.read_token(), "GET", f"/repos/{repository}/pulls/{change.pull['number']}")
        if pull is None:
            self._step(change, "failed", "GitHub shows no such pull request")
            return
        if pull.get("merged"):
            if change.cancel:
                self._step(change, "not-cancelled", "not cancelled: already merged; the next approved Fulfil "
                                                    "applies it", merged=str(pull.get("merge_commit_sha") or ""))
                return
            self._step(change, "merged", "merged", merged=str(pull.get("merge_commit_sha") or ""))
            return
        if pull.get("state") == "closed":
            self._step(change, "cancelled" if change.cancel else "failed",
                       "cancelled: the pull request is closed and not merged" if change.cancel
                       else "the pull request was closed on GitHub without merging")
            return
        if change.cancel:
            self._close(repository, change)
            return  # the next tick reads back what GitHub did
        head = str((pull.get("head") or {}).get("sha") or "")
        runs = github.call(github.read_token(), "GET", f"/repos/{repository}/commits/{head}/check-runs?per_page=100")
        required = self._required(repository)
        failed = sorted({r.get("name") or "?" for r in (runs or {}).get("check_runs") or []
                         if r.get("status") == "completed" and r.get("conclusion") in BAD
                         and r.get("name") in required})
        if failed:
            self._close(repository, change)
            self._step(change, "failed", f"checks failed: {', '.join(failed)}; the pull request was closed")
            return
        state = pull.get("mergeable_state")
        if state == "behind":
            github.call(self._write(repository), "PUT", f"/repos/{repository}/pulls/{change.pull['number']}"
                                                         "/update-branch", operation="open-pr",
                        body={"expected_head_sha": head})
            return
        if state == "dirty":
            self._close(repository, change)
            self._step(change, "failed", "the pull request conflicts with main; it was closed")
            return
        if state not in ("clean", "unstable"):  # unstable: a check main's rules do not require is red
            return  # required checks still running, or GitHub still computing
        problem = self._only_access(repository, change, head)
        if problem:
            self._close(repository, change)
            self._step(change, "failed", f"not merged: {problem}; the pull request was closed")
            return
        merged = github.call(self._write(repository), "PUT", f"/repos/{repository}/pulls/{change.pull['number']}/merge",
                             operation="open-pr", body={"merge_method": "merge", "sha": head})
        if merged and merged.get("merged"):
            self._step(change, "merged", "merged", merged=str(merged.get("sha") or ""))

    def _required(self, repository: str) -> set[str]:
        """The checks main's rules require: only these fail a change (SonarCloud, say, reports
        too, and its outage must not close a confirmed change). None known when GitHub will not
        say: then GitHub's mergeable_state alone holds the merge back."""
        github = self.proposals.github
        rules = github.call(github.read_token(), "GET", f"/repos/{repository}/rules/branches/main") or []
        return {c.get("context") for r in rules if r.get("type") == "required_status_checks"
                for c in (r.get("parameters") or {}).get("required_status_checks") or []}

    def _only_access(self, repository: str, change: Change, head: str) -> str:
        """Why the pull request may not merge, or "": it must change state.json alone, and in
        state.json the access block alone, to the block that was confirmed."""
        import base64
        github = self.proposals.github
        files = github.call(github.read_token(), "GET",
                            f"/repos/{repository}/pulls/{change.pull['number']}/files?per_page=100") or []
        names = sorted({str(f.get("filename")) for f in files})
        if names != [FILE]:
            return f"it changes {', '.join(names) or 'nothing'}, not {FILE} alone"
        text = {}
        for ref in (head, "main"):
            found = github.call(github.read_token(), "GET", f"/repos/{repository}/contents/{FILE}?ref={quote(ref)}")
            text[ref] = json.loads(base64.b64decode((found or {}).get("content") or "e30="))
        if text[head].get("access") != change.block:
            return "its access block is not the one confirmed"
        if {k: v for k, v in text[head].items() if k != "access"} != \
                {k: v for k, v in text["main"].items() if k != "access"}:
            return f"it changes {FILE} outside the access block"
        return ""

    def _close(self, repository: str, change: Change) -> None:
        github = self.proposals.github
        token = self._write(repository)
        github.call(token, "PATCH", f"/repos/{repository}/pulls/{change.pull['number']}", operation="open-pr",
                    body={"state": "closed"})
        github.call(token, "DELETE", f"/repos/{repository}/git/refs/heads/{quote(change.pull['branch'], safe='/')}",
                    operation="open-pr")

    def _write(self, repository: str) -> str:
        return self.proposals.github.propose_token(repository.split("/", 1)[1])

    def _merged(self, change: Change) -> None:
        if change.cancel:
            self._step(change, "not-cancelled", "not cancelled: already merged; the next approved Fulfil applies it")
            return
        repository, unit, need = self.where()
        lock = self.engine.walking(repository)
        if not lock.acquire(timeout=1):
            return  # a round is walking it: the next tick
        try:
            walk = self.engine.check_unit(repository, unit, change.by)
        finally:
            lock.release()
        block, _ = access.config(self.engine.clones.path(repository))
        found = [n for d in walk.documents if d["service"]["unit"] == unit for n in d["needs"] if n["id"] == need]
        if not walk.ok or not found:
            return  # the next tick walks again
        plan = operations(found[0].get("details") or [])
        if block == change.block and not plan:
            self._step(change, "applied", "merged; the realm already holds it, so there is nothing to fulfil")
            return
        same = block == change.block and plan == change.lines
        taken = self.approvals.press(repository, unit, change.by, approve=same)
        if isinstance(taken, str):
            self._step(change, "failed", f"merged, but the Fulfil could not be asked for: {taken}")
            return
        if not same:
            why = ("main's access block has moved on since the merge" if block != change.block else
                   "the converger's plan is not what was confirmed")
            self._step(change, "needs-approval", f"merged; {why}, so the Fulfil awaits a person's approval",
                       request=taken.id)
            return
        self._step(change, "fulfilling", "Fulfil of auth.access started, approved by the confirmation",
                   request=taken.id)

    def _fulfilling(self, change: Change) -> None:
        ask = self.approvals.get(change.request)
        if ask is None:
            self._step(change, "failed", "its Fulfil request is gone")
            return
        if change.cancel and not ask.ended and not change.cancel.get("sent"):
            run = self.runs.get(ask.id) if self.runs is not None else None
            if run is not None:
                try:
                    self.runs.stop(run, change.cancel["by"])
                except Exception as e:  # noqa: BLE001 - said; the run ends as it ends
                    self.log(f"convergence: access change {change.id}: stop refused ({e})")
            change.cancel["sent"] = True
            return
        if ask.state == "awaiting" and not ask.approve_on_plan:
            self._step(change, "needs-approval", "the Fulfil's plan awaits a person's approval")
            return
        if not ask.ended:
            return
        if ask.state == "done":
            said = "applied" if not change.cancel else "not cancelled: the Fulfil finished before the stop; applied"
            self._step(change, "applied", said)
            return
        if ask.state == "stopped":
            self._step(change, "cancelled", "the Fulfil was stopped; its run says what it applied")
            return
        self._step(change, "failed", f"the Fulfil {ask.state}: {ask.error or 'see its run'}")

    # --- What the page shows

    def frozen(self) -> dict[str, str] | None:
        """A freeze's hold as /access shows it (freezes.py): what is updated, until when, and the
        sentence every refusal says; None when no freeze holds the lock."""
        with self.lock:
            hold = self.hold
        if hold is None:
            return None
        return {"what": str(hold.get("what") or "auth"), "until": str(hold.get("until") or ""),
                "said": frozen_said(hold)}

    def holder(self) -> dict[str, Any] | None:
        with self.lock:
            return self.current.shown() if self.current else None

    def get(self, id_: str) -> Change | None:
        with self.lock:
            if self.current and self.current.id == id_:
                return self.current
            return next((c for c in reversed(self.done) if c.id == id_), None)

    def touching(self, address: str) -> list[dict[str, Any]]:
        """The changes that named the address, newest first."""
        with self.lock:
            every = [*self.done, *([self.current] if self.current else [])]
        return [c.shown() for c in reversed(every)
                if c.subject == address or any(a.get("address") == address for a in c.asked)]

    def loop(self, stop: threading.Event, every: float = 3.0) -> None:  # pragma: no cover - the pod's thread
        while not stop.wait(every):
            self.tick()


def apply_title(change: dict[str, Any]) -> str:
    """A one-change pull request's title, as proposals.apply names it."""
    kind = change["change"]
    if kind == "join":
        return f"access: put {change['address']} in {change['set']}"
    if kind == "leave":
        return f"access: take {change['address']} out of {change['set']}"
    if kind == "add-person":
        return f"access: add {change['address']} in {', '.join(change['sets'])}"
    if kind == "remove":
        return f"access: remove {change['address']}"
    if kind == "describe":
        return f"access: describe {change['set']}"
    return f"access: put {change['permission']} in {change['set']}"


__all__ = ["Busy", "Change", "Changes", "expected", "operations", "PREFIX"]
