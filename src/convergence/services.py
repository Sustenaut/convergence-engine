"""The services and what each needs, for the console's Services area: what the last walk of each
unit found, the walks before it, and which jobs a person can start on it (catalogue.py starts
them). For the person whose token the console's server passes on; page.py's gate has checked it.

    GET /console/services                          every service, its units counted by state
    GET /console/services/OWNER/NAME               one service, each unit with its needs and jobs
    GET /console/services/OWNER/NAME/walks?unit=U  the unit's earlier walks, newest first
    GET /console/services/OWNER/NAME/walks/HASH    what one of them found

A unit's `jobs` are {id, values, blocked}: what to start, with what, and why it can't be started
now. Its `backup` is when its database's backup was last tried (drills.py), or null for a unit with no
such database. A service's `runs` is what its units run and whether they are held at a version they went
back to (ran.py), or null where its deploys can't go back. Its `times`, in the list too, are how long
its `deploys` and its `returns` took (times.py): how many are counted, their median and the longest in
seconds, and how many failed; null where nothing says so. Names and states only, never a value.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from . import requested
from .approvals import fulfillable
from .ran import OPEN, Ran, Version, short

PREFIX = "/console/services"


def found_of(need: dict[str, Any]) -> list[str]:
    """What a walk found of a need besides its summary: at most ten names."""
    details = [str(d) for d in need.get("details") or [] if str(d).strip()]
    allowed = need.get("check_seconds")
    if isinstance(allowed, (int, float)) and not isinstance(allowed, bool):
        # A need whose check is expected to be slow says so in its deploy block; shown, so a long check is no surprise.
        details = [f"its check may take {allowed:g} s (check_seconds in the deploy block)", *details]
    return details[:10]


def value(repository: str, unit: str) -> str:
    """A unit, as a job's one choice names it."""
    return f"{repository} {unit}"


def _walk(document: dict[str, Any]) -> dict[str, Any]:
    walk, of = document["walk"], document["service"]
    return {"at": walk["started_at"], "by": walk["by"] or "", "from": walk["from"], "seconds": walk["seconds"],
            "commit": of["commit"], "pubdeploy": of["pubdeploy"]}


def _needs(document: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"id": n["id"], "type": n["type"], "state": n["state"], "heals": n["grade"] == "auto",
             "at": n.get("checked_at") or "", "found": n.get("summary") or "", "details": found_of(n),
             "fix": n.get("fix") or ""} for n in document["needs"]]


def _jobs(approvals: Any, repository: str, document: dict[str, Any]) -> list[dict[str, Any]]:
    unit = document["service"]["unit"]
    values = {"unit": value(repository, unit)}
    heal = requested.blocked(approvals, requested.HEAL, repository, unit)
    if not heal and not any(fulfillable(n) for n in document["needs"]):
        ready = all(n["state"] == "ready" for n in document["needs"])
        heal = "Every need was ready at the last look" if ready else "What is left is for a person to do"
    return [{"id": requested.CHECK, "values": values,
             "blocked": requested.blocked(approvals, requested.CHECK, repository, unit)},
            {"id": requested.HEAL, "values": values, "blocked": heal}]


def _runs(ran: Ran) -> dict[str, Any]:
    """What the units run, `known` only when their newest deploy ended well; else `last` is the last
    version known to work, and `state` tells one that still goes on (`running`) from one that `failed`. `held` is what they are held at, and `brings` what main has more."""
    def shown(version: Version | None) -> dict[str, str] | None:
        return {"commit": version.commit, "subject": version.subject, "at": version.at,
                "image": short(version.ran)} if version else None
    state = "" if ran.now is None else "running" if ran.state in OPEN else "done" if ran.known else "failed"
    last = ran.now if ran.known else ran.versions[0] if ran.versions else None
    return {"now": shown(ran.now), "state": state, "known": ran.known, "last": shown(last), "held": shown(ran.held), "brings": ran.brings}


def _counted(service: Any, ran: Ran | None) -> dict[str, Any]:
    """A service in the list: its units, and how many needs of each are in which state."""
    walked = {d["service"]["unit"]: d for d in (service.last.documents if service.last else [])}
    units = [{"unit": unit, "counts": walked[unit]["summary"] if unit in walked else {},
              "at": walked[unit]["walk"]["started_at"] if unit in walked else ""}
             for unit in [*walked, *(u for u in service.units if u not in walked)]]
    return {"repository": service.repository, "units": units, "failure": service.failure, "tried_at": service.tried_at,
            "times": {"deploys": ran.deployed.shown(), "returns": ran.returned.shown()} if ran else None}


def add(app: FastAPI, engine: Any, journals: Any, approvals: Any, service: Callable[[str, str], Any],
        headers: dict[str, str], drills: Any = None, repository_jobs: Any = None) -> None:
    """The services' paths, added to the engine's own; `service` finds one, or is a 404."""

    def answer(body: dict[str, Any]) -> JSONResponse:
        return JSONResponse(body, headers=headers)

    def ran_of(repository: str) -> Ran | None:
        """What was read of its deploys, None where they can't go back."""
        seen = repository_jobs.repositories.seen.get(repository) if repository_jobs is not None else None
        return seen.ran if seen is not None and seen.rolls is not None else None

    @app.get(PREFIX)
    def listed() -> JSONResponse:
        return answer({"services": [_counted(s, ran_of(s.repository)) for s in engine.status.services.values()],
                       "problem": engine.status.problem})

    @app.get(f"{PREFIX}/{{owner}}/{{name}}")
    def one(owner: str, name: str) -> JSONResponse:
        s = service(owner, name)
        ran = ran_of(s.repository)
        return answer({**_counted(s, ran), "runs": _runs(ran) if ran else None, "walked": [
            {"unit": d["service"]["unit"], "walk": _walk(d), "needs": _needs(d), "jobs": _jobs(approvals, s.repository, d),
             "backup": drills.of(s.repository, d["service"]["unit"], d["needs"]) if drills is not None else None}
            for d in (s.last.documents if s.last else [])]})

    @app.get(f"{PREFIX}/{{owner}}/{{name}}/walks")
    def walks(owner: str, name: str, request: Request) -> JSONResponse:
        s = service(owner, name)
        try:
            found = journals.history(s.repository, request.query_params.get("unit", ""))
        except Exception as e:  # noqa: BLE001 - storage refused, whatever its client calls that
            raise HTTPException(502, f"The earlier walks could not be read ({type(e).__name__})") from None
        return answer({"walks": [{"hash": w["hash"], "at": w["time"], "by": w["principal"]} for w in found]})

    @app.get(f"{PREFIX}/{{owner}}/{{name}}/walks/{{hash_}}")
    def walk(owner: str, name: str, hash_: str) -> JSONResponse:
        document = walked(journals, service(owner, name).repository, hash_)
        return answer({"unit": document["service"]["unit"], "walk": _walk(document), "needs": _needs(document)})


def walked(journals: Any, repository: str, hash_: str) -> dict[str, Any]:
    """One stored walk of that repository's; a 404 for any other's."""
    try:
        document = journals.journal(hash_)
    except Exception as e:  # noqa: BLE001 - not a hash, not stored, or storage refused
        missing = isinstance(e, ValueError) or type(e).__name__ == "NotFound"
        raise HTTPException(404 if missing else 502, "no such walk" if missing else "storage did not answer") from None
    if document.get("service", {}).get("repository") != repository:
        raise HTTPException(404, "no such walk")
    return document
