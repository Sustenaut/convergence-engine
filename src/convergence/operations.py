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
`journal` is where it is shown and acted on: a path of the engine, or a run's page on GitHub.
Freezes and admin windows (freezes.py) and release waves (waves.py) are the kinds so far; each
later kind (runs, fleet runs, cuts) is one more function here, over the journal it already keeps.

A wave is `waiting` until a squad member approves it, on its run's page on GitHub. The engine is
not told of a run that was cancelled there, so a wave that a later one followed, and one with no
news for its time (WAVE_WAITS, WAVE_ENDS), is `stopped`.
"""

from __future__ import annotations

import calendar
import time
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
                 "ended": ("done", "Ended"), "failed": ("failed", "Failed"),
                 "cancelled": ("stopped", "Cancelled")}
RETRY = {"close-failed": ("window.close", "close"), "unfreeze-failed": ("freeze.end", "unfreeze")}
ACTIONS = {"window": "window.open", "freeze": "freeze.start"}
JOBS = {"window": "Open", "close": "Close", "freeze": "Freeze", "unfreeze": "Unfreeze"}
# A freeze's own steps, before its Jobs and after them; its Jobs' steps are their stages.
BEFORE = {"lock": "Hold access changes", "workflow": "Turn the deploy workflow off"}
AFTER = {"unworkflow": "Turn the deploy workflow on", "dispatch": "Deploy what waited"}
STEP_STATES = {"done": "done", "undone": "done", "started": "running", "failed": "failed"}

WAVE_WAITS = 24 * 3600  # for its approval: a restarted engine forgets an older wave too
WAVE_ENDS = 3 * 3600  # from its approval to its done job's word, which waits 45 minutes for the registries
# A release's states (releases.py), as a wave's package shows them.
PACKAGE_STATES = {"verifying": "running", "verified": "running", "cutting": "running", "merging": "running",
                  "released": "done", "failed": "failed", "refused": "failed"}
DROPPED = {"moved": "its main moved, so the next wave plans it again",
           "failed-twice": "it failed twice in the last day",
           "not-enrolled": "its release.json holds no key of the approver"}
ISO = "%Y-%m-%dT%H:%M:%SZ"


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
    if c["cancelled"] and c["working"]:
        step = f"Cancelling: {step}"
    retry = RETRY.get(c["state"])
    return {"id": f"{c['kind']}:{c['id']}", "kind": c["kind"], "area": AREA, "permission": PERMISSION,
            "action": ACTIONS[c["kind"]], "title": f"{'Admin window' if window else 'Freeze'} of {c['what']}",
            "state": state, "step": step,
            "steps": _steps(c, BEFORE) + stages + _steps(c, AFTER), "by": c["by"], "reason": c["reason"],
            "since": c["at"], "expected_end": c["until"], "ended_at": c.get("ended_at"), "why": c.get("why", ""),
            "journal": "/freezes",
            "retry": {"action": retry[0], "href": f"/console/maintenance/{c['kind']}s/{c['id']}/{retry[1]}"} if retry else None}


def _package(row: Any, release: Any) -> dict[str, Any]:
    """One package of a wave: what the engine did with it, then what the run found of it."""
    state, said = "waiting", ""
    if row.state == "dropped":
        state, said = "stopped", f"left out: {DROPPED.get(row.reason, row.reason)}"
    elif release is not None:  # an engine restarted since knows the wave, not its releases
        state, said = PACKAGE_STATES.get(release.state, "running"), release.reason or release.state
    if row.found and state != "failed":
        out = row.found["found"]
        state, said = ("done", "released") if out else ("stopped", "not confirmed on its registry")
    return {"name": f"{row.package} {row.version}", "state": state, "at": "", "said": said}


def of_wave(wave: Any, releases: Any, latest: bool, now: float) -> dict[str, Any]:
    """A release wave, from Waves.waves. `latest` is false for one that a later wave followed."""
    packages = [_package(row, releases.get(row.release) if row.release else None) for row in wave.rows]
    moved = {c["state"]: c["at"] for c in wave.changes}
    why, ended = "", None
    if wave.state == "planned":
        state, step = "waiting", "Waits for approval on GitHub"
        if not latest or now - wave.at > WAVE_WAITS:
            state, step = "stopped", "Not approved"
    elif wave.state == "approved":
        state = "running"
        step = f"Approved by {wave.approver}: " + (
            "releasing" if any(p["state"] == "running" for p in packages) else "waiting for the registries")
        since = calendar.timegm(time.strptime(moved["approved"], ISO)) if "approved" in moved else wave.at
        if not latest or now - since > WAVE_ENDS:
            state, step = "stopped", f"Approved by {wave.approver}: its run never said how it ended"
    elif wave.state == "refused":
        state, step, why, ended = "failed", "Refused", wave.reason, moved.get("refused")
    else:
        failed = [p["name"] for p in packages if p["state"] == "failed"]
        out = sum(p["state"] == "done" for p in packages)
        state, ended = "failed" if failed else "done", moved.get("done")
        step = f"Ended: {out} of {len(packages)} released"
        why = f"Not released: {', '.join(failed)}" if failed else ""
    count = len(packages)
    return {"id": f"wave:{wave.id}", "kind": "wave", "area": "releases", "permission": "release",
            "action": "wave.start", "title": f"Release wave of {count} package{'' if count == 1 else 's'}",
            "state": state, "step": step, "steps": packages, "by": wave.requester.actor, "reason": "",
            "since": time.strftime(ISO, time.gmtime(wave.at)), "expected_end": None,
            "ended_at": ended, "why": why, "journal": wave.run_url, "retry": None}


def document(freezes: Any, waves: Any, now: float) -> dict[str, Any]:
    """Everything current, then what lately ended, newest first; the waves after the freezes."""
    view = freezes.view() if freezes is not None else {"current": None, "ended": []}
    found = ([view["current"]] if view["current"] else []) + view["ended"]
    planned = list(waves.waves.values())[::-1] if waves is not None else []  # kept oldest first
    return {"format": FORMAT, "operations": [of_freeze(c) for c in found] + [
        of_wave(w, waves.releases, w is planned[0], now) for w in planned]}
