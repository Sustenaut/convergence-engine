"""Requests to the engine (approvals.py) as the console shows them: a check or a heal of a unit's
needs, a caller's gate, and an operation such as Remove person, each a run in operations.py's
shape. A heal is what approvals.py calls a fulfil.

A run that waits for a person carries the `plan` they decide on, and the `key` it is bound to:

    {"key": "sha256...", "text": "", "group": "", "needs": [
        {"need": "k8s.secret:a", "type": "k8s.secret", "state": "missing", "heals": true, "change": "..."}]}

`heals` is false for a need that is left to a person. A gate has its caller's `text`, and the
`group` whose members alone see it. Its Approve sends the key back, so nobody approves a plan they
were not shown.
"""

from __future__ import annotations

import calendar
import time
from typing import Any

from .approvals import NOT_FULFILS, REASONS, Ask, fulfillable, public

ISO = "%Y-%m-%dT%H:%M:%SZ"
AGAIN = 7 * 24 * 3600  # for so long the latest check or heal of a unit is offered again
CHECK, HEAL = "needs.check", "needs.heal"
KINDS = {"check": "check", "fulfil": "heal", "gate": "gate"}  # approvals.py's kinds, as a run's
JOBS = {"check": CHECK, "heal": HEAL}
# What an operation does (runs.py), as a person says it.
OPERATIONS = {"access-remove": "Switch off an account", "access-restore": "Put an account back",
              "access-resend": "Send an invitation again", "upgrade-check": "Check an upgrade", "drill": "Try the backup"}
STATES = {"planning": ("running", "Looking at what it needs"), "awaiting": ("waiting", "Waits for approval"),
          "approved": ("running", "Approved: starting"), "running": ("running", "Running"),
          "done": ("done", "Done"), "failed": ("failed", "Failed"), "declined": ("stopped", "Declined"),
          "expired": ("stopped", "Nobody decided in time"), "stopped": ("stopped", "Stopped")}
# A need's state (runs.py's, or a walk's), as its step's.
NEED_STATES = {"waiting": "waiting", "checking": "running", "fulfilling": "running", "ready": "done",
               "failed": "failed", "missing": "failed", "drift": "failed", "blocked": "stopped",
               "stopped": "stopped", "unknown": "stopped"}
FULFILS = ("the fulfil makes it again: ", "the fulfil makes it: ")


def unit_name(repository: str, unit: str) -> str:
    """The unit as a person says it: the service alone, when its unit is called the same."""
    name = repository.split("/")[-1]
    return name if unit in ("", name) else f"{name} ({unit})"


def open_for(approvals: Any, kind: str, repository: str, unit: str) -> Ask | None:
    """The open check or fulfil of that unit, if there is one."""
    return next((a for a in list(approvals.asks.values()) if not a.ended and not a.operation and
                 (a.kind, a.repository, a.unit) == (kind, repository, unit)), None)


def blocked(approvals: Any, job: str, repository: str, unit: str) -> str:
    """Why the unit can't be checked or healed now, or ""."""
    kind = "check" if job == CHECK else "fulfil"
    if approvals.runs is None:
        return "This engine has no live runs"
    reason = approvals.engine.can_fulfil(repository, unit)
    if reason and not (kind == "check" and reason == "fulfils-nothing"):  # a check writes nothing
        said = REASONS[reason]
        return said[0].upper() + said[1:]
    if open_for(approvals, kind, repository, unit) is not None:
        return f"A {KINDS[kind]} of {unit_name(repository, unit)} is going. See it under Jobs, Runs."
    return ""


def _change(said: str) -> str:
    """A plan's line without what `heals` says already."""
    for start in (NOT_FULFILS, *FULFILS):
        said = said.removeprefix(start)
    return public(said)


def plan_of(ask: Ask, run: Any) -> dict[str, Any] | None:
    """What a person decides on: a gate's text, or what the heal changes, need by need."""
    if ask.kind == "gate":
        return {"key": ask.plan_sha256, "text": ask.text, "group": ask.group, "needs": []}
    if not ask.plan:
        return None
    checked = {name for name, need in run.needs.items() if need.mode == "check"} if run is not None else set()
    return {"key": ask.plan_sha256, "text": "", "group": "", "needs": [
        {"need": n["need"], "type": n["type"], "state": n["state"], "change": _change(n["change"]),
         "heals": bool(ask.operation) or (fulfillable(n) and n["need"] not in checked)} for n in ask.plan]}


def _steps(ask: Ask, run: Any) -> list[dict[str, Any]]:
    """Each need, where it is: a live run's as it moves, else as the end left it."""
    if run is None:
        # The journal still holds requests of before a need's detail was kept.
        return [{"name": n["need"], "state": NEED_STATES.get(n["state"], "stopped"), "at": "",
                 "said": ": ".join(filter(None, [n["state"] if n["state"] != "ready" else "", n.get("detail")]))}
                for n in ask.needs]
    found = {n["need"]: n["state"] for n in ask.plan or []}
    out = []
    for need in run.needs.values():
        state, said = need.state, public(need.result)
        if state == "found":  # its walk found it missing or drifted: a check ends there, a heal goes on
            state = found.get(need.name, "missing") if need.ended else "checking"
        if state in ("missing", "drift", "unknown", "blocked"):
            said = f"{state}{f': {said}' if said else ''}"
        out.append({"name": need.name, "state": NEED_STATES[state], "at": need.since, "said": said})
    return out


def _state(ask: Ask, run: Any) -> str:
    """The request's state; a live run's own once it walks, which its request stays approved for."""
    return "running" if ask.state == "approved" and run is not None and run.state == "running" else ask.state


def _step(ask: Ask, steps: list[dict[str, Any]], run: Any) -> str:
    state = _state(ask, run)
    said = STATES[state][1]
    if ask.kind == "gate":
        return {"approved": f"Approved by {ask.approver}"}.get(ask.state, said)
    if state == "running" and run is not None and run.needs:
        if run.stopping:
            return "Stopping: what must finish still runs"
        ended = sum(n.ended for n in run.needs.values())
        return f"{ended} of {len(run.needs)} needs looked at"
    if ask.state == "done" and steps and not ask.operation:
        left = sum(s["state"] != "done" for s in steps)
        return f"{left} of {len(steps)} needs are not ready" if left else "Every need is ready"
    return said


def _question(title: str, confirm: str, lines: list[str], typed: str = "") -> dict[str, Any]:
    return {"title": title, "lines": lines, "confirm": confirm, "type": typed}


def _going(ask: Ask, run: Any) -> list[dict[str, Any]]:
    """What may be asked of one under way."""
    if ask.state == "awaiting" and not ask.approve_on_plan:
        return [{"do": "approve", "title": "Approve", "send": {"plan": ask.plan_sha256}},
                {"do": "decline", "title": "Decline", "send": {"plan": ask.plan_sha256}}]
    if run is None or _state(ask, run) != "running":
        return []
    out = []
    if not run.stopping:
        keeps = [f"{n.name} keeps running: {n.stop_warning or 'it must finish'}." for n in run.needs.values()
                 if n.stop == "continue" and n.state in ("checking", "fulfilling")]
        out.append({"do": "stop", "title": "Stop", "send": {}, "question": _question(
            "Stop this run?", "Stop it", ["What has not started never starts.", *keeps])})
    out += [{"do": "break-off", "title": f"Break off {n.name}", "send": {"need": n.name}, "question": _question(
                f"Break off {n.name}?", "Break it off", [f"It should finish: {n.stop_warning or 'it must finish'}."],
                n.name)}
            for n in run.needs.values()
            if n.stop == "continue" and n.state == "fulfilling" and n.name not in run.cancelled]
    return out


def _ended(ask: Ask, steps: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
    """What the latest one of a unit leads to: a heal of what a check found, or the same again."""
    if now - calendar.timegm(time.strptime(ask.changes[-1]["at"], ISO)) > AGAIN:
        return []
    if ask.operation.get("kind") == "drill":
        return [{"do": "again", "title": "Try it again", "send": {}}] if ask.state in ("failed", "stopped") else []
    if ask.operation:
        return [{"do": "again", "title": "Check it again", "send": {}}] \
            if ask.operation.get("kind") == "upgrade-check" and ask.state == "failed" else []
    if ask.requester.kind != "person":  # a GitHub run asks again itself
        return []
    if ask.kind == "check" and ask.state == "done":
        broken = any(fulfillable(n) for n in ask.plan or [])
        return [{"do": "heal", "title": "Heal what it found", "send": {}}] if broken and steps else []
    if ask.state in ("failed", "stopped", "expired"):
        return [{"do": "again", "title": f"{KINDS[ask.kind].capitalize()} it again", "send": {}}]
    return []


def _title(ask: Ask) -> str:
    if ask.operation:
        return f"{OPERATIONS.get(ask.operation.get('kind', ''), 'Operation')}: {unit_name(ask.repository, ask.unit)}"
    if ask.kind == "gate":
        return f"Decision for {unit_name(ask.repository or ask.requester.name, ask.unit)}"
    return f"{KINDS[ask.kind].capitalize()} {unit_name(ask.repository, ask.unit)}"


def _by(ask: Ask) -> str:
    who = ask.requester
    return f"{who.actor or 'a workflow'} (GitHub run of {who.repository})" if who.kind == "github" else who.name


def run_id(ask: Ask) -> str:
    return f"{KINDS[ask.kind]}:{ask.id}"


def of_ask(ask: Ask, run: Any, latest: bool, now: float, whole: bool = False) -> dict[str, Any]:
    """One request as a run. `whole` is for its own page: the steps and the plan after its end too."""
    kind = KINDS[ask.kind]
    steps = _steps(ask, run)
    decided = next((c for c in ask.changes if c["state"] in ("approved", "declined")), None)
    state = "done" if ask.kind == "gate" and ask.state == "approved" else STATES[_state(ask, run)][0]
    area = "approvals" if kind == "gate" else \
        "access" if ask.operation.get("kind", "").startswith("access-") else \
        "health" if ask.operation.get("kind") == "drill" else "services"
    job = "backup.drill" if area == "health" else "" if kind == "gate" or ask.operation else JOBS[kind]
    out = {"id": run_id(ask), "kind": kind, "area": area, "action": job or f"{area}.{kind}",
           "permission": {"check": "needs-check", "heal": "needs-heal", "gate": "approve"}[kind],
           "about": [ask.repository] if ask.repository else [], "title": _title(ask), "state": state,
           "step": _step(ask, steps, run), "steps": steps, "by": _by(ask), "reason": "",
           "since": time.strftime(ISO, time.gmtime(ask.created_at)),
           "expected_end": time.strftime(ISO, time.gmtime(ask.expires_at)) if ask.state == "awaiting" else None,
           "ended_at": ask.changes[-1]["at"] if ask.ended else None, "why": public(ask.error or ask.note), "note": "",
           "journal": ask.run_url or f"/approvals/{ask.id}",
           "decided": {"as": decided["state"], "by": decided["by"], "at": decided["at"]} if decided else None,
           "can": _going(ask, run) if not ask.ended else _ended(ask, steps, now) if latest else []}
    if whole or ask.state == "awaiting":
        out["plan"] = plan_of(ask, run)
    if ask.ended and not whole:
        out["steps"] = []  # a long list of ended runs stays short: its own page has them
    return out


def _run(approvals: Any, ask: Ask) -> Any:
    return approvals.runs.runs.get(ask.id) if ask.mode == "live" and approvals.runs is not None else None


def runs(approvals: Any, groups: set[str], now: float) -> list[dict[str, Any]]:
    """Every request a person in `groups` may see: a gate for a group shows to its members alone."""
    asks = sorted(list(approvals.asks.values()), key=lambda a: a.created_at)
    newest = {(a.repository, a.unit): a.id for a in asks if a.kind != "gate"}
    return [of_ask(a, _run(approvals, a), newest.get((a.repository, a.unit)) == a.id, now)
            for a in asks if a.visible_to(groups)]


def whole(approvals: Any, id_: str, groups: set[str], now: float) -> dict[str, Any] | None:
    """One of them, with all there is about it."""
    ask = approvals.get(id_.partition(":")[2])
    if ask is None or run_id(ask) != id_ or not ask.visible_to(groups):
        return None
    latest = not any(a.kind != "gate" and (a.repository, a.unit) == (ask.repository, ask.unit)
                     and a.created_at > ask.created_at for a in list(approvals.asks.values()))
    return of_ask(ask, _run(approvals, ask), latest, now, whole=True)
