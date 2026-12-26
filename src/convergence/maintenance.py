"""The console's Maintenance area: freezes, admin windows (freezes.py) and fleet runs
(fleetruns.py), as JSON under /console/maintenance, for the person whose token the console's
server passes on. page.py's gate has checked it, and that they hold the role `convergence`.

    GET  /console/maintenance/freezes                   what may be frozen, what is current, what ended
    POST /console/maintenance/freezes                   {"repository", "minutes", "reason"}: a freeze
    POST /console/maintenance/windows                   the same: an admin window
    POST /console/maintenance/freezes/ID/unfreeze
    POST /console/maintenance/windows/ID/close
    POST /console/maintenance/freezes/ID/cancel         while it freezes; the same for a window that opens
    GET  /console/maintenance/fleet-runs                each declared run and its latest starts
    POST /console/maintenance/fleet-runs/NAME/run       Run now

A freeze or a window is given as /operations gives it (operations.py), so one drawing of its
steps does for both; `ref` is its id here, and `end` what ends it now ("close" or "unfreeze"),
or "" while nothing may; `cancel` is true while it opens or freezes and may still be cancelled. With
them comes `holds`: what is open now, as /busy says it (busy.py),
which the engine's own deploy waits for. A button's answer is the page's data after it. What the
engine will not do is 409 with `refused`, in words a person can act on.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from . import operations
from .freezes import Refused

PREFIX = "/console/maintenance"
ASKED_BYTES = 16384
ENDS = {"open": "close", "close-failed": "close", "frozen": "unfreeze", "unfreeze-failed": "unfreeze"}


async def asked(request: Request) -> dict[str, Any]:
    """The body, a JSON object."""
    raw = await request.body()
    if len(raw) > ASKED_BYTES:
        raise HTTPException(413, "That is too much text at once")
    try:
        body = json.loads(raw)
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise HTTPException(400, "The body is a JSON object")
    return body


def _one(c: dict[str, Any]) -> dict[str, Any]:
    return {**operations.of_freeze(c), "ref": c["id"], "repository": c["repository"], "what": c["what"],
            "end": ENDS.get(c["state"], ""),
            "cancel": c["state"] in ("opening", "freezing") and not c["cancelled"], "past": c["past"]}


def _freezes(freezes: Any, holds: Callable[[], list[dict[str, str]]]) -> dict[str, Any]:
    seen = freezes.view()
    return {"declared": [{"repository": repository, **{k: d[k] for k in ("what", "unit", "workflow", "max_minutes")},
                          "window": bool(d["tunnel"])} for repository, d in sorted(seen["declared"].items())],
            "current": _one(seen["current"]) if seen["current"] else None,
            "ended": [_one(c) for c in seen["ended"]], "problem": seen["problem"],
            "holds": holds()}


def _terms(body: dict[str, Any]) -> tuple[str, int, str]:
    """What a freeze or a window is asked with; a wrong kind is as good as nothing, and refused as that."""
    repository, minutes, reason = body.get("repository"), body.get("minutes"), body.get("reason")
    return (repository if isinstance(repository, str) else "", minutes if type(minutes) is int else 0,
            reason if isinstance(reason, str) else "")


def add(app: FastAPI, freezes: Any, fleet_runs: Any, address_of: Callable[[Request], str],
        headers: dict[str, str], holds: Callable[[], list[dict[str, str]]]) -> None:
    """The area's paths, added to the engine's own; `holds` gives /busy's open work."""

    def answer(body: dict[str, Any], status: int = 200) -> JSONResponse:
        return JSONResponse(body, status_code=status, headers=headers)

    def frozen(act: Callable[[], Any]) -> JSONResponse:
        if freezes is None:
            return answer({"refused": "This engine freezes nothing"}, 503)
        try:
            act()
        except Refused as e:
            return answer({"refused": str(e)}, 409)
        return answer(_freezes(freezes, holds))

    @app.get(f"{PREFIX}/freezes")
    def seen() -> JSONResponse:
        return frozen(lambda: None)

    @app.post(f"{PREFIX}/freezes")
    def freeze(request: Request, body: dict[str, Any] = Depends(asked)) -> JSONResponse:
        return frozen(lambda: freezes.freeze(*_terms(body), address_of(request)))

    @app.post(f"{PREFIX}/windows")
    def window(request: Request, body: dict[str, Any] = Depends(asked)) -> JSONResponse:
        return frozen(lambda: freezes.open_window(*_terms(body), address_of(request)))

    @app.post(f"{PREFIX}/freezes/{{id_}}/unfreeze")
    def unfreeze(id_: str, request: Request) -> JSONResponse:
        return frozen(lambda: freezes.unfreeze(id_, address_of(request)))

    @app.post(f"{PREFIX}/windows/{{id_}}/close")
    def close(id_: str, request: Request) -> JSONResponse:
        return frozen(lambda: freezes.close_window(id_, address_of(request)))

    @app.post(f"{PREFIX}/freezes/{{id_}}/cancel")
    def cancel_freeze(id_: str, request: Request) -> JSONResponse:
        return frozen(lambda: freezes.cancel("freeze", id_, address_of(request)))

    @app.post(f"{PREFIX}/windows/{{id_}}/cancel")
    def cancel_window(id_: str, request: Request) -> JSONResponse:
        return frozen(lambda: freezes.cancel("window", id_, address_of(request)))

    def runs(refused: str = "") -> JSONResponse:
        if fleet_runs is None:
            return answer({"refused": "This engine starts no fleet runs"}, 503)
        if refused:
            return answer({"refused": refused}, 409)
        found = fleet_runs.view()  # reads the files: their problem is this look's
        return answer({"runs": found, "problem": fleet_runs.problem})

    @app.get(f"{PREFIX}/fleet-runs")
    def fleet() -> JSONResponse:
        return runs()

    @app.post(f"{PREFIX}/fleet-runs/{{name}}/run")
    def run_now(name: str, request: Request) -> JSONResponse:
        return runs(fleet_runs.run_now(name, address_of(request)) if fleet_runs is not None else "")
