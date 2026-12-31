"""What is running, or lately ended, in one shape whatever ran it, so the console can draw it
beside the button that started it, on its landing page and behind its bell. `GET /operations` gives
it to a signed-in person, and `GET /console/operations` to the console's server.

    {"format": "operations/1", "operations": [{
        "id": "window:20261223104500", "kind": "window", "area": "jobs", "about": ["Sustenaut/auth"],
        "action": "window.open", "title": "Admin window of auth", "permission": "maintenance-operate",
        "state": "running", "step": "Container started: its pod is Pending",
        "steps": [{"name": "Open: Job made", "state": "done", "at": "..."}, ...],
        "by": "...", "reason": "...", "since": "...", "expected_end": "...", "ended_at": null,
        "why": "", "journal": "/freezes",
        "note": "", "can": [{"do": "cancel", "title": "Cancel"}]}]}

`id` stays the same from one read to the next. `state` is one of STATES, and so is each step's
(a step not come to yet is "waiting"). `action` names what started it. `ended_at` is null while it goes, and for one that ended before the engine
kept that time. `about` names the repositories or packages it works on, and `note` says what
its standing means for others while it stands. `can` is what a person
may do with it now: each is a button, pressed at /console/jobs/runs/ID/DO (catalogue.py).
`journal` is where it is shown and acted on: a path of the engine, or a run's page on GitHub.
The kinds are freezes and admin windows (freezes.py), fleet runs (fleetruns.py), release waves
(waves.py), the jobs of repositories (repojobs.py), changes of their settings (settings_changes.py), and the engine's requests: checks, heals, gates and operations (requested.py). Each is
read from the journal it already keeps. Newest first.

A whole wave (whole_waves.py) is a wave too: every package that is due, tier after tier, on one approval.
Each of its `steps` has the number of its `tier`, and `stop` in its `can` lets no other tier begin.

A request has more: `can` may carry `send`, which the press sends back, and a `question` to ask
first (`{title, lines, confirm, type}`; a `type` that is not empty is typed to confirm). `plan` is
what a person decides on while it waits, and `decided` who did, how and when.

A wave is `waiting` until a squad member approves it, on its run's page on GitHub, or with the
`approve` it may carry (consents.py), whose press answers where to `go` on GitHub. The engine is
not told of a run that was cancelled there, so a wave that a later one followed, and one with no
news for its time (WAVE_WAITS, WAVE_ENDS), is `stopped`. A wave that a fleet run began is given
once, as the wave: with the person who pressed Run now, and stopped as soon as that run ended. Its
`begun_by` is that fleet run's `id` and `action`, null for any other wave, and `find` gives the wave
for that id too: whoever watched the fleet run start still finds it once its wave is planned.
"""

from __future__ import annotations

import calendar
import time
from dataclasses import dataclass
from typing import Any

from . import requested, settings_changes, switches
from .dispatches import OPEN, parts
from .fleetruns import ALL
from .repojobs import KIND as REPOSITORY_JOB

FORMAT = "operations/1"
STATES = ("asked", "waiting", "running", "done", "failed", "stopped")
AREA = "jobs"
PERMISSION = "maintenance-operate"

# freezes.py's states: the operation's, and what to say when no Job is under way.
FREEZE_STATES = {"freezing": ("running", "Freezing"), "frozen": ("running", "Frozen until {until}"),
                 "unfreezing": ("running", "Unfreezing"), "unfreeze-failed": ("failed", "Not unfrozen"),
                 "opening": ("running", "Opening"), "open": ("running", "Open until {until}"),
                 "closing": ("running", "Closing"), "close-failed": ("failed", "Not closed"),
                 "ended": ("done", "Ended"), "failed": ("failed", "Failed"),
                 "cancelled": ("stopped", "Cancelled")}
ENDS = {"open": "close", "close-failed": "close", "frozen": "unfreeze", "unfreeze-failed": "unfreeze"}
ACTIONS = {"window": "window.open", "freeze": "freeze.start"}
JOBS = {"window": "Open", "close": "Close", "freeze": "Freeze", "unfreeze": "Unfreeze"}
# A freeze's own steps, before its Jobs and after them; its Jobs' steps are their stages.
BEFORE = {"lock": "Hold access changes", "workflow": "Turn the deploy workflow off"}
AFTER = {"unworkflow": "Turn the deploy workflow on", "dispatch": "Deploy what waited"}
STEP_STATES = {"done": "done", "undone": "done", "started": "running", "failed": "failed"}

# A fleet run's row (fleetruns.py): the engine's own states, then GitHub's of the run it started.
START_STATES = {"dispatching": ("asked", "Asking GitHub to start it"), "dispatched": ("asked", "GitHub was asked to start it"),
                "queued": ("asked", "Queued on GitHub"), "requested": ("asked", "Queued on GitHub"),
                "pending": ("asked", "Queued on GitHub"), "waiting": ("waiting", "Waits for a person on GitHub"),
                "in_progress": ("running", "Running on GitHub"), "success": ("done", "Done"),
                "cancelled": ("stopped", "Cancelled on GitHub"), "skipped": ("stopped", "Skipped"),
                "not-started": ("failed", "Not started"), "lost": ("failed", "Lost")}
NOTES = {"open": "The admin tunnel is open. The engine closes it at its end.",
         "frozen": "Accounts, clients and permissions can't change. It does not end by itself: someone unfreezes it."}
START_WHY = {"time": "Its time came", "skip": "Its time came", "change": "A file it watches changed",
             "person": "Run now"}
STARTS = 30  # the latest starts given
AGAIN = 7 * 24 * 3600  # for so long a failed start, with none after it, is offered again

WAVE_WAITS = 24 * 3600  # for its approval: a restarted engine forgets an older wave too
WAVE_ENDS = 3 * 3600  # from its approval to its done job's word, which waits 45 minutes for the registries
# A release's states (releases.py), as a wave's package shows them.
PACKAGE_STATES = {"verifying": "running", "verified": "running", "cutting": "running", "merging": "running",
                  "released": "running", "failed": "failed", "refused": "failed"}
MERGED = "merged, its registry not confirmed yet"  # `released` is that merge; its CI then tags and publishes it
UNCONFIRMED = "not confirmed on its registry"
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


def cancellable(c: dict[str, Any]) -> bool:
    return c["state"] in ("opening", "freezing") and not c["cancelled"]


def _can(c: dict[str, Any]) -> list[dict[str, str]]:
    """What a person may do now with a freeze or an admin window. A switch that holds its freeze ends it."""
    if c.get("held"):
        return []
    end = ENDS.get(c["state"])
    if end:
        whole = "Close the admin window" if end == "close" else f"Unfreeze {c['what']}"
        return [{"do": end, "title": f"{end.capitalize()} again" if c["state"].endswith("-failed") else whole}]
    return [{"do": "cancel", "title": "Cancel"}] if cancellable(c) else []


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
    return {"id": f"{c['kind']}:{c['id']}", "kind": c["kind"], "area": AREA, "permission": PERMISSION,
            "about": [c["repository"]], "can": _can(c), "note": NOTES.get(c["state"], ""), "action": ACTIONS[c["kind"]], "title": f"{'Admin window' if window else 'Freeze'} of {c['what']}",
            "state": state, "step": step,
            "steps": _steps(c, BEFORE) + stages + _steps(c, AFTER), "by": c["by"], "reason": c["reason"],
            "since": c["at"], "expected_end": c["until"], "ended_at": c.get("ended_at"), "why": c.get("why", ""),
            "journal": "/freezes", **({"note": f"Switch {c['owner']} holds it, and ends it."} if c.get("held") else {})}


def start_id(row: dict[str, Any], kind: str = "fleet-run") -> str:
    return f"{kind}:{row['run']}-{row['at'].replace('-', '').replace(':', '')}"


def _of_dispatch(row: dict[str, Any], kind: str, latest: bool, now: float, again: str) -> dict[str, Any]:
    """What dispatches.py's row says, whatever asked for it. `latest` is false when a later one followed."""
    said = row["state"]
    state, step = START_STATES.get(said, ("failed", "Failed"))
    why = row.get("why", "") or (f"GitHub says: {said}" if said not in START_STATES else "")
    offered = state == "failed" and latest and now - calendar.timegm(time.strptime(row["at"], ISO)) < AGAIN
    return {"id": start_id(row, kind), "kind": kind, "about": [parts(row["workflow"])[0]],
            "can": [{"do": "again", "title": again}] if offered else [], "note": "", "state": state, "step": step,
            "steps": [], "since": row["at"], "expected_end": None,
            "ended_at": None if said in OPEN else row.get("ended_at") or row["at"], "why": why}


def of_start(row: dict[str, Any], latest: bool, now: float) -> dict[str, Any]:
    """One start of a fleet run, from FleetRuns.rows."""
    name = row["run"]
    chosen = "".join(f" of {value}" for value in row.get("values", {}).values() if value != ALL)  # rows from before had none
    return {**_of_dispatch(row, "fleet-run", latest, now, f"Run {name} again"), "area": AREA,
            "permission": PERMISSION, "action": f"fleet-run.{name}", "title": f"Fleet run {name}{chosen}",
            "by": "the schedule" if row["by"] == "schedule" else row["by"], "reason": START_WHY[row["kind"]],
            "journal": row["url"] or "/fleet-runs"}


def of_repository_job(row: dict[str, Any], latest: bool, now: float) -> dict[str, Any]:
    """One start of a repository's job, from RepositoryJobs.rows."""
    return {**_of_dispatch(row, REPOSITORY_JOB, latest, now, "Try it again"), "area": row["area"],
            "permission": row["permission"], "action": row["job"], "title": row["title"], "by": row["by"],
            "reason": "", "journal": row["url"] or f"https://github.com/{parts(row['workflow'])[0]}/actions"}


def _package(row: Any, release: Any) -> dict[str, Any]:
    """One package of a wave: what the engine did with it, then what the run found of it."""
    state, said = "waiting", ""
    if row.state == "dropped":
        state, said = "stopped", f"left out: {DROPPED.get(row.reason, row.reason)}"
    elif release is not None:  # an engine restarted since knows the wave, not its releases
        state = PACKAGE_STATES.get(release.state, "running")
        said = MERGED if release.state == "released" else release.reason or release.state
    if row.found and state != "failed":
        out = row.found["found"]
        state, said = ("done", "released") if out else ("stopped", UNCONFIRMED)
    return {"name": f"{row.package} {row.version}", "state": state, "at": "", "said": said}


def of_wave(wave: Any, releases: Any, latest: bool, now: float, start: dict[str, Any] | None = None) -> dict[str, Any]:
    """A release wave, from Waves.waves. `latest` is false for one that a later wave followed;
    `start` is the fleet run that began it, if one did."""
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
            "releasing" if any(p["state"] == "running" and p["said"] != MERGED for p in packages) else "waiting for the registries")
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
    if state in ("waiting", "running") and start is not None and start["state"] not in OPEN:
        state, step = "stopped", f"Its run on GitHub ended before the wave did: {start['state']}"
        ended = start.get("ended_at")
    if state not in ("waiting", "running"):  # nobody looks for it on its registry any more
        packages = [{**p, "state": "stopped", "said": UNCONFIRMED} if p["said"] == MERGED else p for p in packages]
    count = len(packages)
    began = None if start is None else {"id": start_id(start), "action": f"fleet-run.{start['run']}"}
    return {"id": f"wave:{wave.id}", "kind": "wave", "area": "releases", "permission": "release",
            "action": "wave.start", "begun_by": began, "title": f"Release wave of {count} package{'' if count == 1 else 's'}",
            "state": state, "step": step, "steps": packages, "reason": "",
            "by": wave.requester.actor if start is None else of_start(start, False, now)["by"],
            "about": [row.package for row in wave.rows], "can": [], "note": "",
            "since": time.strftime(ISO, time.gmtime(wave.at)), "expected_end": None,
            "ended_at": ended, "why": why, "journal": wave.run_url}


WHOLE_NOTE = ("To stop at once, cancel the run on GitHub. A package that was being released then may have its release "
              "merged and not published: publish that version again from its own page.")
WHOLE_STATES = {"starting": ("asked", "GitHub is starting it"), "waiting": ("waiting", "Waits for approval on GitHub"),
                "refused": ("failed", "Refused"), "ended": ("stopped", "Not released")}
OUTCOMES = {"waiting": "waiting", "releasing": "running", "released": "done", "failed": "failed"}


def _updated(listed: Any) -> str:
    """What the update before its tier moved in a package's repository, "" when none was taken."""
    did = listed.update
    if did.get("outcome") != "merged":
        return ""
    said = f"moved to new versions in #{did['pr']}: {', '.join(did['moved'])}"
    for key, what in (("outside", "with packages of others"), ("waived", "waived for now"), ("no_wheel", "released without a wheel")):
        said += f"; {what}: {', '.join(did[key])}" if did[key] else ""
    return said


def of_whole(whole: Any, wholes: Any) -> dict[str, Any]:
    """A whole wave (whole_waves.py): each package a step, with the number of its `tier`."""
    waves, over = wholes.waves, whole.state not in ("starting", "waiting", "approved")
    opened = {row.repository: (n, row) for n, id_ in enumerate(whole.tiers, 1) if (tier := waves.waves.get(id_)) for row in tier.rows}
    updating = None if over else wholes.updates.going(whole)
    steps = []
    for listed, outcome, why in wholes.outcomes(whole):
        number, row = opened.get(listed.repository, (max(listed.tier, len(whole.tiers) + (not over)), None))
        name = listed.package if row is None else f"{listed.package} {row.version}"
        if outcome == "releasing":
            step = _package(row, waves.releases.get(row.release) if row.release else None)
        else:
            state = "stopped" if over and outcome == "waiting" else OUTCOMES.get(outcome, "stopped")
            said = {"released": "released", "nothing": "it has nothing to release"}.get(outcome) or DROPPED.get(why, why)
            if outcome == "waiting" and (whole.why or whole.stopped):  # what it waited for then says nothing of now
                said = ""
            if state == "waiting" and updating is not None and listed.repository in updating["asked"]:
                state, said = "running", "moving to the versions this wave released"
            said = "; ".join(part for part in (said, _updated(listed)) if part)
            step = {"name": name, "state": state, "at": "", "said": said or ("not released: its turn didn't come" if state == "stopped" else "")}
        steps.append({**step, "name": name, "tier": number})
    steps.sort(key=lambda s: s["tier"])
    out, failed = [sum(s["state"] == state for s in steps) for state in ("done", "failed")]
    count, tiers = len(steps), max(s["tier"] for s in steps)
    can: list[dict[str, Any]] = []
    if whole.state == "approved":
        going = [s for s in steps if s["state"] == "running"]
        state, step = "running", f"Tier {len(whole.tiers)} of {tiers}: releasing" if going else f"Tier {min(len(whole.tiers) + 1, tiers)} of {tiers}: preparing"
        if updating is not None:
            step = f"Tier {len(whole.tiers) + 1} of {tiers}: moving its packages to the new versions"
        if whole.stopped:
            step += ", then it stops"
    elif whole.state == "done":
        state, step = "failed" if failed else "done", f"Ended: {out} of {count} released"
    else:
        state, step = WHOLE_STATES[whole.state]
    if not over and not whole.stopped:
        can = [{"do": "stop", "title": "Stop after this tier", "question": {
            "title": "Stop after this tier?", "confirm": "Stop after this tier", "type": "",
            "lines": ["The tier under way is released to its end. The packages after it stay due for the next wave."]}}
               if whole.state == "approved" else {"do": "stop", "title": "Don't release it"}]
    ended = None if not over else whole.changes[-1]["at"]
    return {"id": f"wave:{whole.id}", "kind": "wave", "area": "releases", "permission": "release", "action": "wave.start",
            "begun_by": None, "title": f"Release wave of {count} package{'' if count == 1 else 's'}", "state": state,
            "step": step, "steps": steps, "reason": "", "by": whole.by, "about": [r.package for r in whole.rows], "can": can,
            "note": WHOLE_NOTE if whole.state == "approved" else "", "since": time.strftime(ISO, time.gmtime(whole.at)),
            "expected_end": None, "ended_at": ended, "why": f"Stopped by {whole.stopped['by']}" if whole.stopped and over and not whole.why
            else whole.why, "journal": whole.run_url}


@dataclass(frozen=True)
class Sources:
    """What runs are read from; None for what this engine does not have."""
    freezes: Any = None
    waves: Any = None
    fleet_runs: Any = None
    approvals: Any = None
    upgrades: Any = None
    drills: Any = None  # drills.py
    repository_jobs: Any = None
    consents: Any = None
    settings: Any = None  # settings_changes.py
    standing: Any = None  # standing.py
    wholes: Any = None  # whole_waves.py
    switches: Any = None  # switches.py
    opened: Any = None  # what a restart of the engine would break now, as busy.py lists it


def document(of: Sources, now: float, groups: set[str]) -> dict[str, Any]:
    """Everything current and what lately ended, newest first, as a person in `groups` may see it."""
    freezes, waves, fleet_runs = of.freezes, of.waves, of.fleet_runs
    view = freezes.view() if freezes is not None else {"current": None, "ended": []}
    found = [of_freeze(c) for c in ([view["current"]] if view["current"] else []) + view["ended"]]
    starts: list[dict[str, Any]] = []
    if fleet_runs is not None:
        with fleet_runs.lock:
            starts = [dict(row) for row in fleet_runs.rows[-STARTS:]]
    # Kept oldest first. A tier of a whole wave is given with that one.
    planned = [w for w in list(waves.waves.values())[::-1] if not w.whole] if waves is not None else []
    began = {row["url"]: row for row in starts if row["url"]}
    for w in planned:
        row = of_wave(w, waves.releases, w is planned[0], now, began.get(w.run_url))
        if row["state"] == "waiting" and of.consents is not None:
            if taken := of.consents.taken(w):  # GitHub has it; the wave's own run has yet to say so
                row.update(state="running", step=taken)
            else:
                row["can"] = of.consents.offer(w)
        found.append(row)
    for w in list(of.wholes.wholes.values()) if of.wholes is not None else []:
        row = of_whole(w, of.wholes)
        if w.awaits and of.consents is not None:
            if taken := of.consents.taken(w):
                row.update(state="running", step=taken, can=[])
            elif w.state == "waiting":
                row["can"] = of.consents.offer(w) + row["can"]
        found.append(row)
    told = {w.run_url for w in planned}
    newest = {row["run"]: row for row in starts}
    found += [of_start(row, newest[row["run"]] is row, now) for row in starts if row["url"] not in told]
    if of.repository_jobs is not None:
        with of.repository_jobs.lock:
            asked = [dict(row) for row in of.repository_jobs.rows[-STARTS:]]
        last = {row["run"]: row for row in asked}
        found += [of_repository_job(row, last[row["run"]] is row, now) for row in asked]
    if of.settings is not None:
        found += [settings_changes.run_of(row) for row in of.settings.rows[-STARTS:]]
    if of.switches is not None:
        seen = of.switches.view()
        found += [switches.run_of(c) for c in ([seen["current"]] if seen["current"] else []) + seen["ended"]]
    if of.approvals is not None:
        found += requested.runs(of.approvals, groups, now)
    return {"format": FORMAT, "operations": sorted(found, key=lambda o: o["since"], reverse=True)}


def find(runs: list[dict[str, Any]], id_: str) -> dict[str, Any] | None:
    """The run with this id, or the wave that took the place of the fleet run with it."""
    return next((o for o in runs if id_ in (o["id"], (o.get("begun_by") or {}).get("id"))), None)
