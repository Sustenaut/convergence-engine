"""What is running, or lately ended, in one shape whatever ran it, so the console can draw it
beside the button that started it, on its landing page and behind its bell. `GET /operations` gives
it to a signed-in person, and `GET /console/operations` to the console's server.

    {"format": "operations/1", "operations": [{
        "id": "window:20261223104500", "kind": "window", "area": "maintenance",
        "action": "window.open", "title": "Admin window of auth", "permission": "maintenance-operate",
        "state": "running", "step": "Container started: its pod is Pending",
        "steps": [{"name": "Open: Job made", "state": "done", "at": "..."}, ...],
        "by": "...", "reason": "...", "since": "...", "expected_end": "...", "ended_at": null,
        "why": "", "journal": "/freezes", "retry": null}]}

`id` stays the same from one read to the next. `state` is one of STATES, and so is each step's
(a step not come to yet is "waiting"). `action` names what started it, and `retry` what tries a
failed one again. `ended_at` is null while it goes, and for one that ended before the engine
kept that time.
Freezes and admin windows (freezes.py) are the first two kinds; each later kind (runs, fleet
runs, cuts) is one more function here, over the journal it already keeps.
"""

from __future__ import annotations

from typing import Any

FORMAT = "operations/1"
STATES = ("asked", "waiting", "running", "done", "failed", "stopped")
AREA = "maintenance"
PERMISSION = "maintenance-operate"

# freezes.py's states: the operation's, and what to say when no Job is under way.
FREEZE_STATES = {"freezing": ("running", "Freezing"), "frozen": ("running", "Frozen until {until}"),
                 "unfreezing": ("running", "Unfreezing"), "unfreeze-failed": ("failed", "Not unfrozen"),
                 "opening": ("running", "Opening"), "open": ("running", "Open until {until}"),
                 "closing": ("running", "Closing"), "close-failed": ("failed", "Not closed"),
                 "ended": ("done", "Ended"), "failed": ("failed", "Failed")}
RETRY = {"close-failed": ("window.close", "close"), "unfreeze-failed": ("freeze.end", "unfreeze")}
ACTIONS = {"window": "window.open", "freeze": "freeze.start"}
JOBS = {"window": "Open", "close": "Close", "freeze": "Freeze", "unfreeze": "Unfreeze"}
# A freeze's own steps, before its Jobs and after them; its Jobs' steps are their stages.
BEFORE = {"lock": "Hold access changes", "workflow": "Turn the deploy workflow off"}
AFTER = {"unworkflow": "Turn the deploy workflow on", "dispatch": "Deploy what waited"}
STEP_STATES = {"done": "done", "undone": "done", "started": "running", "failed": "failed"}


def _steps(c: dict[str, Any], names: dict[str, str]) -> list[dict[str, Any]]:
    return [{**c["steps"][key], "name": name, "state": STEP_STATES[c["steps"][key]["state"]]}
            for key, name in names.items() if key in c["steps"]]


def _job(job: str) -> str:
    """What a Job does, as a person says it. A close or an unfreeze can be tried again
    (`close-<id>-<n>`), and each try's steps need names of their own."""
    kind, _, rest = job.partition("-")
    attempt = rest.rpartition("-")[2] if kind in ("close", "unfreeze") else "1"
    return JOBS[kind] if attempt == "1" else f"{JOBS[kind]} ({attempt})"


def of_freeze(c: dict[str, Any]) -> dict[str, Any]:
    """A freeze or an admin window, from Freezes.view_one."""
    window = c["kind"] == "window"
    stages = [{**stage, "name": f"{_job(job)}: {stage['name']}"}
              for job, found in c["jobs"].items() for stage in found]
    state, step = FREEZE_STATES[c["state"]]
    step = step.format(until=c["until"])
    now = next((s for s in stages if s["state"] == "running"), None) if c["working"] else None
    if now is not None:
        step = now["name"] + (f" ({now['said']})" if now.get("said") else "")
    retry = RETRY.get(c["state"])
    return {"id": f"{c['kind']}:{c['id']}", "kind": c["kind"], "area": AREA, "permission": PERMISSION,
            "action": ACTIONS[c["kind"]], "title": f"{'Admin window' if window else 'Freeze'} of {c['what']}",
            "state": state, "step": step,
            "steps": _steps(c, BEFORE) + stages + _steps(c, AFTER), "by": c["by"], "reason": c["reason"],
            "since": c["at"], "expected_end": c["until"], "ended_at": c.get("ended_at"), "why": c.get("why", ""),
            "journal": "/freezes",
            "retry": {"action": retry[0], "href": f"/freezes/{c['id']}/{retry[1]}"} if retry else None}


def document(freezes: Any) -> dict[str, Any]:
    """Everything current, then what lately ended, newest first."""
    view = freezes.view() if freezes is not None else {"current": None, "ended": []}
    found = ([view["current"]] if view["current"] else []) + view["ended"]
    return {"format": FORMAT, "operations": [of_freeze(c) for c in found]}
