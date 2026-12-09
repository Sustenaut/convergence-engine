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
instead). The script refuses the realm's registrant, and the run says so.

When the run ends done, the engine opens the removal's pull request through Propose
(proposals.py, change `remove`: the person's entry deleted), naming the controller, when
the account was switched off, and the date Keycloak deletes it, 30 days later, unless it is
put back. A run that ends otherwise opens nothing: the page shows it red, the account still
active, with the Keycloak admin console as the way out. If the engine restarts between the
run's end and the pull request, or the pull request is closed unmerged, the converger's
check still reports the switched-off account in config, and the page offers to propose its
removal again; one open removal per address, so a second proposal finds the first.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from . import access
from .proposals import CONTROLLER, blob_sha

OPERATION = "access-remove"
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


class Removals:
    """The removals: pressed, run, and proposed once done."""

    def __init__(self, approvals: Any, runs: Any, proposals: Any, engine: Any, *, site: str = "",
                 log: Callable[[str], None] = print):
        self.approvals, self.runs, self.proposals, self.engine = approvals, runs, proposals, engine
        self.site, self.log = site, log
        self.opened: dict[str, dict[str, Any]] = {}  # run id -> its pull request, or why there is none
        self.threads: list[threading.Thread] = []
        runs.ended_hooks.append(self.ended)

    def remove(self, body: Any, actor: str) -> Any:
        """A controller's press: the run's request, or a Refusal saying why not."""
        if not isinstance(body, dict) or not isinstance(body.get("address"), str) or not body["address"].strip():
            raise Refusal("a removal is {address, confirm}", 400)
        address = body["address"].strip().lower()
        if str(body.get("confirm") or "").strip().lower() != address:
            raise Refusal(f"type the address, {address}, to remove them", 400)
        if address == actor.strip().lower():
            raise Refusal("you cannot remove yourself")
        services = self.engine.status.services
        where, found = access.unit_of(services), access.converger(services)
        if where is None or found is None:
            raise Refusal("no walk has shown an auth.access need yet", 503)
        repository, unit, need = where
        block, why = access.config(self.engine.clones.path(repository))
        if block is None:
            raise Refusal(why, 503)
        if address in {str(c).lower() for c in block.get("controllers") or []}:
            raise Refusal(f"{address} is a controller: controllers are changed by hand")
        if address not in (block.get("people") or {}):
            raise Refusal(f"{address} is not in the access config")
        latest = self.of().get(address, {})
        checked = str(found[1].get("checked_at") or "")
        if address in access.switched_off(found[1]) or latest.get("switched_off_at", "") > checked:
            # The check says so, or a removal done since the check did (the next round's check will).
            raise Refusal(f"{address}'s account is already switched off: propose their removal from config")
        taken = self.approvals.operate(repository, unit, {"kind": OPERATION, "need": need, "address": address}, actor)
        if isinstance(taken, str):
            raise Refusal(taken)
        return taken

    # --- After the run

    def ended(self, run: Any) -> None:
        """A run's end (Runs.ended_hooks): a removal done is proposed, in a thread of its own."""
        need = run.needs.get(run.operation.get("need", ""))
        if run.operation.get("kind") != OPERATION or run.state != "done" or need is None or need.state != "ready":
            return
        thread = threading.Thread(target=self._propose, args=(run,), daemon=True, name=f"removal {run.id}")
        self.threads = [t for t in self.threads if t.is_alive()]
        self.threads.append(thread)
        thread.start()

    def wait(self, timeout: float = 10.0) -> None:
        while self.threads:
            self.threads.pop(0).join(timeout)

    def _propose(self, run: Any) -> None:
        from .proposals import Refusal as Refused
        from .proposals import change_of
        address, at = run.operation["address"], _epoch(run.journal[-1]["at"])
        note = (f"Remove person switched the account off at {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(at))} "
                f"([its run]({self.site}/runs/{run.id})). Keycloak deletes the account {DAYS} days later, on "
                f"{_day(at + DAYS * 86400)}, unless it is put back.")
        try:
            clone = self.engine.clones.refresh(run.repository, self.engine.github_token())
            text = (clone / access.FILE).read_text(encoding="utf-8")
            realm, client = access.target(clone)
            opened = self.proposals.propose(run.repository, text, blob_sha(text.encode("utf-8")),
                                            change_of({"change": "remove", "address": address}), run.approver,
                                            realm, client, note=note)
        except Refused as e:
            self.opened[run.id] = {"error": e.said}
        except Exception as e:  # noqa: BLE001 - the page says it, and offers to propose again
            self.opened[run.id] = {"error": f"the pull request could not be opened ({type(e).__name__})"}
        else:
            self.opened[run.id] = {"number": opened["number"], "url": opened["url"]}
            return
        self.log(f"convergence: removal {run.id}: no pull request: {self.opened[run.id]['error']}")

    # --- What the page shows

    def of(self) -> dict[str, dict[str, Any]]:
        """Each address's latest removal: its run, state, why it ended so, when the account was
        switched off and the day Keycloak deletes it, and its pull request."""
        out: dict[str, dict[str, Any]] = {}
        removing = [r for r in self.runs.runs.values() if r.operation.get("kind") == OPERATION]
        for run in sorted(removing, key=lambda r: r.created_at):
            ended = [e for e in run.journal if not e.get("need") and e.get("to") == run.state]
            said = str(ended[-1].get("result") or "") if ended and run.ended else ""
            entry: dict[str, Any] = {"run": f"/runs/{run.id}", "state": run.state, "ended": run.ended, "why": said,
                                     "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(run.created_at))}
            if run.state == "done" and ended:
                at = _epoch(ended[-1]["at"])
                entry.update(switched_off_at=ended[-1]["at"], deleted_on=_day(at + DAYS * 86400))
            if run.id in self.opened:
                entry["pull"] = self.opened[run.id]
            out[run.operation["address"]] = entry
        return out
