"""Remove person on the access page: a controller switches a person's account off now, as a
live run, and the engine then proposes taking them out of config.

The press (POST /access/removals {address, confirm}, a controller's alone, the address typed
again) makes a live run on the unit whose deploy block declares the auth.access need
(release-state), carrying one operation: `{kind: access-remove, need, address}`. The run
walks that need alone, approved by the press once its plan is walked, as the unit's Job in
the auth namespace: pubdeploy's executor runs `pubdeploy access-remove ADDRESS --need NEED`
in place of the need's fulfil walk, as the controller (PUBRULES_WALK_BY, the run's
approver), and the script switches the account off and stamps it. The operation is in the
plan's key, so the approval binds to that address. The run's journal stays public() (no
address); the run record carries the operation, which the run page shows to the role
convergence.

Refused: oneself, a controller, an address not in config, one with a removal running, and
one the converger's last check already shows switched off (propose its removal from config
instead). The script refuses the realm's registrant, and the run says so. The operation
records the sets the person was in (`sets`), for the pull request and for Put back.

When the run ends done, the engine opens the removal's pull request through Propose
(proposals.py, change `remove`: the person's entry deleted), naming the controller, when
the account was switched off, and the date Keycloak deletes it, 30 days later, unless it is
put back. A run that ends otherwise opens nothing: the page shows it red, the account still
active, with the Keycloak admin console as the way out. If the engine restarts between the
run's end and the pull request, or the pull request is closed unmerged, the converger's
check still reports the switched-off account in config, and the page offers to propose its
removal again; one open removal per address, so a second proposal finds the first.

Put back (POST /access/restorations {address, confirm}, a controller's alone) undoes a done
removal within its 30 days, the same way: a live run whose operation is `{kind:
access-restore, need, address, sets}`, which switches the account on again, takes its stamp
away and sends a new invitation, in no set. Refused unless the address's latest is a done
removal whose account Keycloak has not deleted yet, and while any proposal for the address is
pending (merge or close it first). Refused too while the person is still in config (their
removal's pull request closed unmerged) and their removal said the record of what was last
applied still names them ("not amended"): no Fulfil would put them back in. Once done, the engine proposes adding the person back with
the sets the removal recorded; with none recorded, or with the person still in config (their
removal's pull request closed unmerged), it opens nothing, and the page says why.

Resend invitation (POST /access/resends {address}, a controller's alone) sends someone in
config their invitation again (a new phone, say): a live run, `{kind: access-resend, need,
address}`, and no pull request. The script refuses an account switched off or stamped.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from . import access
from .proposals import CONTROLLER, blob_sha

OPERATION = "access-remove"
RESTORE = "access-restore"
RESEND = "access-resend"
DAYS = 30  # Keycloak deletes a switched-off account this many days after its stamp (auth's FamilyRemoval)


class Refusal(Exception):
    def __init__(self, said: str, status: int = 409):
        super().__init__(said)
        self.said, self.status = said, status


def may_remove(groups: set[str]) -> bool:
    return CONTROLLER in groups


def _day(moment: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(moment))


def _epoch(text: str) -> float:
    import calendar
    return float(calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ")))


def _amended(run: Any) -> bool:
    """Whether a done Remove person took the person out of the record of what was last applied
    (pubdeploy's access-remove says "not amended" first when it could not): else a later Fulfil
    reports their sets as narrowing drift rather than putting them back in."""
    need = run.needs.get(run.operation.get("need", ""))
    return need is None or "not amended" not in need.result


class Removals:
    """The removals: pressed, run, and proposed once done."""

    def __init__(self, approvals: Any, runs: Any, proposals: Any, engine: Any, *, site: str = "",
                 log: Callable[[str], None] = print, clock: Callable[[], float] = time.time):
        self.approvals, self.runs, self.proposals, self.engine = approvals, runs, proposals, engine
        self.site, self.log, self.clock = site, log, clock
        self.opened: dict[str, dict[str, Any]] = {}  # run id -> its pull request, or why there is none
        self.threads: list[threading.Thread] = []
        runs.ended_hooks.append(self.ended)

    def remove(self, body: Any, actor: str) -> Any:
        """A controller's press: the run's request, or a Refusal saying why not."""
        address = self._address(body, "a removal is {address, confirm}")
        if str(body.get("confirm") or "").strip().lower() != address:
            raise Refusal(f"type the address, {address}, to remove them", 400)
        if address == actor.strip().lower():
            raise Refusal("you cannot remove yourself")
        repository, unit, need, block, found = self._where()
        if address in {str(c).lower() for c in block.get("controllers") or []}:
            raise Refusal(f"{address} is a controller: controllers are changed by hand")
        if address not in (block.get("people") or {}):
            raise Refusal(f"{address} is not in the access config")
        if self._switched_off(address, found):
            raise Refusal(f"{address}'s account is already switched off: propose their removal from config")
        entry = block["people"][address]
        sets = sorted(str(x) for x in (entry.get("sets") or [] if isinstance(entry, dict) else []))
        return self._operate(repository, unit, {"kind": OPERATION, "need": need, "address": address, "sets": sets},
                             actor)

    def restore(self, body: Any, actor: str) -> Any:
        """A controller's Put back: the run's request, or a Refusal saying why not."""
        address = self._address(body, "a put back is {address, confirm}")
        if str(body.get("confirm") or "").strip().lower() != address:
            raise Refusal(f"type the address, {address}, to put them back", 400)
        if address == actor.strip().lower():
            raise Refusal("you cannot put yourself back")
        repository, unit, need, block, _ = self._where()
        latest = self.of().get(address)
        if latest is None or latest["kind"] != "remove" or latest["state"] != "done":
            raise Refusal(f"{address} has no done Remove person to undo")
        if latest.get("deleted_on", "") <= _day(self.clock()):
            raise Refusal(f"{address}'s account was deleted on {latest.get('deleted_on')}: add them as a new person")
        if not latest.get("amended", True) and address in (block.get("people") or {}):
            raise Refusal(f"{address}'s removal was not merged, and their removal could not be taken out of the "
                          "record of what was applied, so no Fulfil would put them back in their sets: propose "
                          "their removal first")
        waiting = [p for p in self.pending(repository) if (p.get("change") or {}).get("address") == address]
        if waiting:
            raise Refusal(f"a proposal for {address} is pending (#{waiting[0]['number']}): merge or close it first")
        return self._operate(repository, unit, {"kind": RESTORE, "need": need, "address": address,
                                                "sets": list(latest.get("sets") or [])}, actor)

    def resend(self, body: Any, actor: str) -> Any:
        """A controller's Resend invitation: the run's request, or a Refusal saying why not."""
        address = self._address(body, "a resend is {address}")
        repository, unit, need, block, found = self._where()
        if address not in (block.get("people") or {}):
            raise Refusal(f"{address} is not in the access config")
        if self._switched_off(address, found):
            raise Refusal(f"{address}'s account is switched off: put them back first")
        return self._operate(repository, unit, {"kind": RESEND, "need": need, "address": address}, actor)

    def _switched_off(self, address: str, found: Any) -> bool:
        """Whether the address's account is switched off: as the converger's last check says,
        unless a Remove person or Put back done since the check says otherwise (the next round's
        check will)."""
        latest = self.of().get(address, {})
        checked = str(found[1].get("checked_at") or "")
        if latest.get("switched_off_at", "") > checked:
            return True
        if latest.get("put_back_at", "") > checked:
            return False
        return address in access.switched_off(found[1])

    @staticmethod
    def _address(body: Any, shape: str) -> str:
        if not isinstance(body, dict) or not isinstance(body.get("address"), str) or not body["address"].strip():
            raise Refusal(shape, 400)
        return body["address"].strip().lower()

    def _where(self) -> tuple[str, str, str, dict[str, Any], Any]:
        """The unit with the auth.access need, the need, the access config, and its last check."""
        services = self.engine.status.services
        where, found = access.unit_of(services), access.converger(services)
        if where is None or found is None:
            raise Refusal("no walk has shown an auth.access need yet", 503)
        repository, unit, need = where
        block, why = access.config(self.engine.clones.path(repository))
        if block is None:
            raise Refusal(why, 503)
        return repository, unit, need, block, found

    def pending(self, repository: str) -> list[dict[str, Any]]:
        """The open access proposals, read afresh; refused when they could not be read."""
        self.proposals.forget()
        pulls, problem = self.proposals.pending(repository)
        if problem:
            raise Refusal(f"the open proposals could not be read ({problem}): try again", 503)
        return list(pulls)

    def _operate(self, repository: str, unit: str, operation: dict[str, Any], actor: str) -> Any:
        taken = self.approvals.operate(repository, unit, operation, actor)
        if isinstance(taken, str):
            raise Refusal(taken)
        return taken

    # --- After the run

    def ended(self, run: Any) -> None:
        """A run's end (Runs.ended_hooks): a removal done is proposed, in a thread of its own."""
        need = run.needs.get(run.operation.get("need", ""))
        kind = run.operation.get("kind")
        if kind not in (OPERATION, RESTORE) or run.state != "done" or need is None or need.state != "ready":
            return
        target = self._propose if kind == OPERATION else self._propose_back
        thread = threading.Thread(target=target, args=(run,), daemon=True, name=f"{kind} {run.id}")
        self.threads = [t for t in self.threads if t.is_alive()]
        self.threads.append(thread)
        thread.start()

    def wait(self, timeout: float = 10.0) -> None:
        while self.threads:
            self.threads.pop(0).join(timeout)

    def _propose(self, run: Any) -> None:
        address, at = run.operation["address"], _epoch(run.journal[-1]["at"])
        sets = run.operation.get("sets") or []
        note = (f"Remove person switched the account off at {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(at))} "
                f"([its run]({self.site}/runs/{run.id})). Keycloak deletes the account {DAYS} days later, on "
                f"{_day(at + DAYS * 86400)}, unless it is put back."
                + (f" They were in: {', '.join(sets)}." if sets else "")
                + ("" if _amended(run) else
                   " The record of what was applied could not be changed to leave them out: run a Fulfil of "
                   "auth.access after this merges, or a later Put back cannot put them in their sets again."))
        self._open(run, {"change": "remove", "address": address}, note)

    def _propose_back(self, run: Any) -> None:
        address, sets = run.operation["address"], list(run.operation.get("sets") or [])
        at = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(_epoch(run.journal[-1]["at"])))
        try:
            block, _ = access.config(self.engine.clones.refresh(run.repository, self.engine.github_token()))
        except Exception as e:  # noqa: BLE001 - the page says it, and the person proposes by hand
            self.opened[run.id] = {"error": f"the access config could not be read ({type(e).__name__}): propose "
                                            "adding them on this page"}
            return
        if block is not None and address in (block.get("people") or {}):
            self.opened[run.id] = {"error": "they are still in config (their removal was not merged), so there is "
                                            "nothing to propose: the next Fulfil of auth.access puts them back in "
                                            "their sets"}
            return
        if not sets:
            self.opened[run.id] = {"error": "no sets were recorded at their removal: propose adding them on this "
                                            "page"}
            return
        note = (f"Put back switched the account on again at {at} and sent a new invitation ([its run]"
                f"({self.site}/runs/{run.id})). This puts them back in the sets they were in when removed.")
        self._open(run, {"change": "add-person", "address": address, "sets": sets}, note)

    def _open(self, run: Any, asked: dict[str, Any], note: str) -> None:
        from .proposals import Refusal as Refused
        from .proposals import change_of
        try:
            clone = self.engine.clones.refresh(run.repository, self.engine.github_token())
            text = (clone / access.FILE).read_text(encoding="utf-8")
            realm, client = access.target(clone)
            opened = self.proposals.propose(run.repository, text, blob_sha(text.encode("utf-8")),
                                            change_of(asked), run.approver, realm, client, note=note)
        except Refused as e:
            self.opened[run.id] = {"error": e.said}
        except Exception as e:  # noqa: BLE001 - the page says it, and offers to propose again
            self.opened[run.id] = {"error": f"the pull request could not be opened ({type(e).__name__})"}
        else:
            self.opened[run.id] = {"number": opened["number"], "url": opened["url"]}
            return
        self.log(f"convergence: {run.operation['kind']} {run.id}: no pull request: {self.opened[run.id]['error']}")

    # --- What the page shows

    def resends(self) -> dict[str, dict[str, Any]]:
        """Each address's latest Resend invitation."""
        return self.of((RESEND,))

    def of(self, kinds: tuple[str, ...] = (OPERATION, RESTORE)) -> dict[str, dict[str, Any]]:
        """Each address's latest Remove person or Put back (or, given `(RESEND,)`, Resend
        invitation): its kind, run, state, why it ended so, and its pull request; a done removal
        also when the account was switched off, the day Keycloak deletes it and the sets it
        recorded; a done Put back when the account was switched on again."""
        out: dict[str, dict[str, Any]] = {}
        named = {OPERATION: "remove", RESTORE: "restore", RESEND: "resend"}
        acting = [r for r in self.runs.runs.values() if r.operation.get("kind") in kinds]
        for run in sorted(acting, key=lambda r: r.created_at):
            ended = [e for e in run.journal if not e.get("need") and e.get("to") == run.state]
            said = str(ended[-1].get("result") or "") if ended and run.ended else ""
            kind = run.operation["kind"]
            entry: dict[str, Any] = {"kind": named[kind], "run": f"/runs/{run.id}", "state": run.state,
                                     "ended": run.ended, "why": said,
                                     "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(run.created_at))}
            if kind == OPERATION:
                entry["sets"] = list(run.operation.get("sets") or [])
            if run.state == "done" and ended and kind == OPERATION:
                at = _epoch(ended[-1]["at"])
                entry.update(switched_off_at=ended[-1]["at"], deleted_on=_day(at + DAYS * 86400),
                             amended=_amended(run))
            if run.state == "done" and ended and kind == RESTORE:
                entry["put_back_at"] = ended[-1]["at"]
            if run.id in self.opened:
                entry["pull"] = self.opened[run.id]
            out[run.operation["address"]] = entry
        return out
