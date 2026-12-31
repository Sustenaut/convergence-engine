"""What a restart of the engine would break now: `GET /busy`, open to anyone. The engine's own
deploy asks it before it rolls the pod, and waits while anything is open
(scripts/wait-until-quiet.sh, from .github/workflows/deploy.yml).

    {"format": "busy/1", "busy": true, "open": [
        {"kind": "wave", "id": "20261225T005000Z-1a2b3c4d", "state": "approved", "since": "..."}]}

Open is what lives in this pod's memory or threads, so that a restart loses or fails it:

- a **release** being verified, cut or merged (releases.py keeps them in memory alone);
- a **wave** approved, while one of its releases is open;
- a **run**: a request, or its live run, whose walk is under way (a restart ends it failed);
- an **approval** in the console whose code from GitHub is with the engine: cut off there, the
  person's grant would stand (consents.py);
- a **freeze** or an admin window whose Job is under way. A restart follows the Job again, but
  nobody should have to rely on that while auth is half closed;
- a **live deploy** being dispatched, deployed or rolled back (live.py). A restart follows it
  again from its journal and GitHub, but a deploy of the engine mid-dispatch is not worth it.

What waits for a person or for time (a live deploy waiting on staging, a wave planned, a request
awaiting approval, auth frozen or its window open) is not open here: a new pod reads it back
from its journal, and it may wait for hours.

Anyone may read it, so it holds kinds, ids, states and times: never a repository, a package, a
person or a reason.
"""

from __future__ import annotations

import time
from typing import Any

from .freezes import WORKING

FORMAT = "busy/1"
RELEASE_STATES = ("verifying", "verified", "cutting", "merging")
RUN_STATES = ("planning", "approved", "running")


def _iso(moment: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(moment))


def _row(kind: str, id_: str, state: str, since: str) -> dict[str, str]:
    return {"kind": kind, "id": id_, "state": state, "since": since}


def view(approvals: Any, runs: Any = None, releases: Any = None, waves: Any = None,
         freezes: Any = None, consents: Any = None, live: Any = None, switches: Any = None) -> dict[str, Any]:
    """What is open now, waves first. Each flow's rows are copied before they are read, and no
    flow's lock is taken: a deploy's question never waits for a walk or for GitHub."""
    cutting = [r for r in list(releases.releases.values()) if r.state in RELEASE_STATES
               # an engine that cuts nothing ends a release `verified`
               and (r.state != "verified" or releases.on_verified is not None)] if releases is not None else []
    of_waves = {r.wave for r in cutting}
    found = [_row("wave", w.id, w.state, _iso(w.at)) for w in list(waves.waves.values())
             if w.id in of_waves] if waves is not None else []
    found += [_row("release", r.id, r.state, _iso(r.at)) for r in cutting]
    current_runs = list(runs.runs.values()) if runs is not None else []
    found += [_row("run", r.id, r.state, _iso(r.created_at)) for r in current_runs if r.state in RUN_STATES]
    known = {r.id for r in current_runs}  # a live request's run stands for it
    found += [_row("run", a.id, a.state, _iso(a.created_at)) for a in list(approvals.asks.values())
              if a.id not in known and a.state in RUN_STATES and not a.ended]
    if consents is not None:
        found += [_row("approval", wave, "approving", _iso(at)) for wave, at in list(consents.finishing.values())]
    current = freezes.current if freezes is not None else None
    if current is not None and current["state"] in WORKING:
        found.append(_row(current.get("kind", "freeze"), current["id"], current["state"], current["at"]))
    switch = switches.current if switches is not None else None
    if switch is not None and switch["state"] == "switching":  # going forward or going back: its Jobs act
        found.append(_row("switch", switch["id"], "going back" if switch.get("back") else "switching", switch["at"]))
    if switches is not None and switches.ending:  # its Jobs scale the old slot to 0
        found.append(_row("switch", switches.ending, "ending its fall-back", _iso(time.time())))
    if live is not None:
        found += [_row("live", leg["id"], leg["state"], leg["at"]) for leg in live.busy()]
    return {"format": FORMAT, "busy": bool(found), "open": found}
