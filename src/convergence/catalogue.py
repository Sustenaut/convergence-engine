"""The jobs a person can start from the console, and their runs: one shape for every job, so that
the console draws a new one with no change of its own. For the person whose token the console's
server passes on; page.py's gate has checked it, and that they hold the role `convergence`.

    GET  /console/jobs                    every job, and what it asks
    POST /console/jobs/ID/start           {"values": {...}}: its run, and for a whole release wave where to
                                          `go` on GitHub to approve it
    POST /console/jobs/ID/question        {"values": {...}}: for a job with `asks_first`, its question
                                          and `seen`, which its start sends back
    GET  /console/jobs/runs               every run, as /operations gives them (operations.py)
    GET  /console/jobs/runs/ID            {"run": ...}: one run, with all there is about it
    POST /console/jobs/runs/ID/DO         one of the run's `can`, with what it says to `send`

    {"format": "jobs/1", "problem": "", "jobs": [{
        "id": "window.open", "title": "Open an admin window", "help": "...", "words": ["tunnel"],
        "area": "jobs", "permission": "maintenance-operate", "care": "danger", "cancel": "undoes",
        "when": "", "next": "", "blocked": "",
        "asks": [{"name": "minutes", "kind": "number", "label": "Minutes", "help": "...",
                  "min": 1, "max": 60, "start": 15}, ...],
        "question": {"title": "Open an admin window of {repository}?", "lines": ["..."], "note": "",
                     "confirm": "Open the window"}}]}

The list is closed: what is not on it can't be started, and a value that is not one a job asks for
is refused here, whatever the console showed. A choice's option may lower another field's `max`
(`{"value", "label", "max": {"minutes": 30}}`), and one with `of` (`{"repository": "Sustenaut/ui"}`)
stands only while that field has that value. `{name}` in a question stands for the value given,
as its option's label. A choice with `now` (`{"by": "repository", "values": {...}}`) opens with
what that other field's value has now, and a text that is `optional` may be left out. A question with no `title` is not asked: the job starts at once.

- `care`: "reads" changes nothing; "changes" asks first; "danger" stops something for others too.
- `cancel`: "undoes" ends what is under way, then undoes it; "none" can't be stopped from here.
- `permission` is what starting it takes. Each is the role `convergence` until permission sets
  hold them (Sustenaut/auth#75).

What the engine will not do is 409 with `refused`, in words a person can act on. With the runs
comes `holds`: what is open now, as /busy says it (busy.py), which the engine's own deploy waits for.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from . import callers, drills, fleetruns, operations, packages, repojobs, requested, runner_switch, services, settings_changes, switches, whole_waves
from .approvals import REASONS
from .dispatches import OPEN
from .freezes import Refused
from .runs import Refusal

FORMAT = "jobs/1"
PREFIX = "/console/jobs"
ASKED_BYTES = 16384
USUAL = 15  # minutes a freeze or a window is offered with
REASON = 200  # characters
WHY = "One line, kept in the journal beside your address, so that the team knows what is going on."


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


def _terms(declared: dict[str, Any], minutes: str) -> list[dict[str, Any]]:
    """What a freeze and a window ask: of what, for how long, and why."""
    most = max((d["max_minutes"] for d in declared.values()), default=1)
    return [{"name": "repository", "kind": "choice", "label": "Of", "help": "",
             "options": [{"value": repository, "label": d["what"], "max": {"minutes": d["max_minutes"]}}
                         for repository, d in sorted(declared.items())]},
            {"name": "minutes", "kind": "number", "label": "Minutes", "help": minutes, "min": 1, "max": most,
             "start": min(USUAL, most)},
            {"name": "reason", "kind": "text", "label": "Why", "help": WHY, "max": REASON}]


def _of_freezes(view: dict[str, Any]) -> list[dict[str, Any]]:
    current = operations.of_freeze(view["current"]) if view["current"] else None
    blocked = f"{current['title']} is on. End it first, or wait until it ends." if current else ""
    windows = {repository: d for repository, d in view["declared"].items() if d["tunnel"]}
    both = {"area": operations.AREA, "permission": operations.PERMISSION, "care": "danger", "cancel": "undoes",
            "when": "", "next": ""}
    return [
        {**both, "id": "window.open", "title": "Open an admin window",
         "help": "Opens the sign-in service's admin tunnel for a set time, so that you can work on it from a laptop. "
                 "Access changes go on meanwhile.",
         "words": ["tunnel", "keycloak", "auth", "close"],
         "blocked": blocked or ("" if windows else "No state repository declares an admin tunnel."),
         "asks": _terms(windows, "The engine closes the window after this long. You can close it sooner."),
         "question": {"title": "Open an admin window of {repository}?", "confirm": "Open the window", "note": "",
                      "lines": ["Its admin tunnel opens for {minutes} min, then the engine closes it.",
                                "The journal says why: {reason}"]}},
        {**both, "id": "freeze.start", "title": "Freeze account changes",
         "help": "Stops every change to accounts, clients and permissions while the sign-in service is updated. "
                 "People can still sign in.",
         "words": ["lock", "auth", "update", "thaw"],
         "blocked": blocked or ("" if view["declared"] else "No state repository declares a freeze."),
         "asks": _terms(view["declared"], "How long you think it takes. It is a reminder: the freeze stays until "
                                          "someone presses Unfreeze."),
         "question": {"title": "Freeze {repository}?", "confirm": "Freeze",
                      "lines": ["Access changes wait until it ends.",
                                "Its deploy workflow is off, and no run of it starts.",
                                "It does not end by itself. After {minutes} min, {repository} turns red until someone "
                                "presses Unfreeze."],
                      "note": "Start no deploy of it from a laptop meanwhile: that would open the admin tunnel "
                              "again."}}]


def _when(run: dict[str, Any]) -> str:
    days = ", ".join(d.capitalize() for d in run["days"]) or "Every day"
    said = [f"{days} at {', '.join(run['at'])} UTC"] if run["at"] else []
    said += [f"When {', '.join(run['changed'])} changes"] if run["changed"] else []
    return ". ".join(said) or "Only when someone runs it"


def _of_fleet_run(run: dict[str, Any], due: list[str], whole: Any = None) -> dict[str, Any]:
    """`due` are the packages that a run which asks for one may name: any that has something to release.
    Every one of them together is a whole wave's (whole_waves.py), where the engine has those."""
    name = run["name"]
    asks = [{"name": asked, "kind": "choice", "label": "Release",
             "help": "One package goes by itself, with the versions its own lock names." + (
                 "" if whole is not None else " Every package that is due goes in order: those that need another due one "
                                              "follow in a later wave."),
             "options": [*([] if whole is not None else [{"value": fleetruns.ALL, "label": "every package that is due", "max": {}}]),
                         *({"value": package, "label": package, "max": {}} for package in due)]}
            for asked, place in sorted(run["asks"].items()) if place == packages.DUE]
    going = any(row["state"] in OPEN for row in run["rows"])
    held = "A release wave is going. Press Stop after this tier on it first, if this can't wait." \
        if whole is not None and whole.holds(run["workflow"]) else ""
    held = held or ("Nothing is due" if any(not ask["options"] for ask in asks) else "")
    return {"id": f"fleet-run.{name}", "title": f"Run {name} now", "help": run["description"], "words": ["fleet run"],
            "area": operations.AREA, "permission": operations.PERMISSION, "care": "changes", "cancel": "none",
            "when": _when(run), "next": run["next"], "asks": asks,
            "blocked": f"A run of {name} is going: wait for it to end." if going else held,
            "question": {"title": f"Run {name} now?", "confirm": "Run it now", "note": "",
                         "lines": [*(f"It releases {{{ask['name']}}}, once a member of the release squad approves it."
                                     for ask in asks), "It starts the workflow on GitHub, as at its own time. Its next time stays as it "
                                   "is, and the journal says that you started it."]}}


def _of_needs(approvals: Any) -> list[dict[str, Any]]:
    """Check and heal: of any one unit of a service that was walked."""
    walked = [(s.repository, d["service"]["unit"]) for s in approvals.engine.status.services.values()
              for d in (s.last.documents if s.last else [])]
    asks = [{"name": "unit", "kind": "choice", "label": "Of", "help": "",
             "options": [{"value": services.value(repository, unit), "max": {},
                          "label": requested.unit_name(repository, unit)}
                         for repository, unit in sorted(walked)]}]
    none = "" if walked else "No service has been looked at yet. The first look comes soon after the engine starts."
    writes = "" if approvals.engine.fulfil_token is not None else REASONS["fulfils-nothing"].capitalize()
    both = {"area": "services", "cancel": "none", "when": "", "next": "", "asks": asks}
    return [
        {**both, "id": requested.CHECK, "title": "Check a service's needs", "permission": "needs-check",
         "help": "Looks at each thing the service needs, such as its secrets and its database, and says what is "
                 "missing or has drifted. It changes nothing.",
         "words": ["walk", "drift", "state", "health"], "care": "reads", "blocked": none,
         "question": {"title": "", "lines": [], "note": "", "confirm": "Check it"}},
        {**both, "id": requested.HEAL, "title": "Heal a service's needs", "permission": "needs-heal",
         "help": "Makes what is missing or has drifted. It first shows its plan, and nothing changes until "
                 "someone approves it.",
         "words": ["fulfil", "walk", "fix", "drift", "repair"], "care": "changes", "blocked": none or writes,
         "question": {"title": "", "lines": [], "note": "", "confirm": "Show the plan"}}]


def document(of: operations.Sources) -> dict[str, Any]:
    """Every job this engine can start now, and what is wrong with the files that declare them."""
    freezes, fleet_runs = of.freezes, of.fleet_runs
    jobs, wrong = [], []
    if freezes is not None:
        view = freezes.view()
        jobs += _of_freezes(view)
        wrong.append(view["problem"])
    if fleet_runs is not None:
        due = packages.due(of.repository_jobs.repositories) if of.repository_jobs is not None else []
        jobs += [_of_fleet_run(run, due, of.wholes) for run in fleet_runs.view()]  # reads the files: their problem is this look's
        wrong.append(fleet_runs.problem)
    if of.approvals is not None and of.approvals.runs is not None:
        jobs += _of_needs(of.approvals)
    if of.drills is not None:
        jobs.append(of.drills.job())
    if of.repository_jobs is not None:
        theirs, said = of.repository_jobs.view()
        jobs += theirs
        wrong.append(said)
    if of.settings is not None:
        jobs.append(of.settings.job())
        jobs += [job] if (job := of.settings.runner_job()) else []
    if of.wholes is not None:
        jobs.append(of.wholes.job())
    if of.switches is not None:
        jobs.append(of.switches.job())
        wrong.append(of.switches.problem)
    return {"format": FORMAT, "jobs": jobs, "problem": " ".join(w for w in wrong if w)}


def problem(asks: list[dict[str, Any]], values: Any) -> str:
    """Why `values` do not answer what a job asks, or ""."""
    if not isinstance(values, dict):
        return "The values are missing"
    unknown = sorted(set(values) - {a["name"] for a in asks})
    if unknown:
        return f"This job does not ask for {', '.join(unknown)}"
    most = {}
    for ask in asks:  # a choice may lower what a later field takes
        given = values.get(ask["name"])
        label = ask["label"]
        if ask["kind"] == "choice":
            fits = [o for o in ask["options"] if all(values.get(k) == v for k, v in o.get("of", {}).items())]
            option = next((o for o in fits if o["value"] == given), None)
            if option is None:
                return f"{label}: choose one of {', '.join(o['label'] for o in fits)}"
            most.update(option["max"])
        elif ask["kind"] == "number":
            top = min(ask["max"], most.get(ask["name"], ask["max"]))
            if type(given) is not int or not ask["min"] <= given <= top:
                return f"{label}: a whole number from {ask['min']} to {top}"
        elif ask.get("optional") and given in (None, ""):
            continue
        elif not isinstance(given, str) or not given.strip() or len(given) > ask["max"]:
            return f"{label}: write up to {ask['max']} characters"
    return ""


@dataclass(frozen=True)
class Asker:
    """How the page reads who asks: their address, what they hold, and their realm subject id."""
    address: Callable[[Request], str]
    groups: Callable[[Request], set[str]]
    subject: Callable[[Request], str]


async def sent(request: Request) -> dict[str, Any]:
    """What a press sends with it: often nothing."""
    return await asked(request) if await request.body() else {}


def add(app: FastAPI, sources: operations.Sources, who: Asker, headers: dict[str, str],
        holds: Callable[[], list[dict[str, str]]], clock: Callable[[], float]) -> None:
    """The catalogue's paths, added to the engine's own; `holds` gives /busy's open work."""
    freezes, fleet_runs, approvals = sources.freezes, sources.fleet_runs, sources.approvals

    def answer(body: dict[str, Any], status: int = 200) -> JSONResponse:
        return JSONResponse(body, status_code=status, headers=headers)

    def runs(request: Request) -> list[dict[str, Any]]:
        return operations.document(sources, clock(), who.groups(request))["operations"]

    def run_of(id_: str, request: Request) -> dict[str, Any] | None:
        """One run, with all there is about it; one of a kind that has no more is as in the list."""
        if approvals is not None and id_.partition(":")[0] in requested.KINDS.values():
            return requested.whole(approvals, id_, who.groups(request), clock())
        return operations.find(runs(request), id_)

    def begun(run: str, request: Request) -> JSONResponse:
        return answer({"run": run_of(run, request)})

    def fleet(name: str, values: dict[str, Any], by: str) -> str:
        """Run now of a fleet run, with values that `problem` let through: the id of its run."""
        refused = fleet_runs.run_now(name, by, values)
        if refused:
            raise Refused(refused)
        with fleet_runs.lock:
            return operations.start_id([row for row in fleet_runs.rows if row["run"] == name][-1])

    def offered(id_: str, values: Any) -> dict[str, Any] | None:
        """A job as it is offered at a start: one that names a package, once that is looked at again."""
        if id_.startswith("fleet-run.") and isinstance(values, dict) and sources.repository_jobs is not None:
            packages.look_again(sources.repository_jobs.repositories, [v for v in values.values() if isinstance(v, str)])
        return next((j for j in document(sources)["jobs"] if j["id"] == id_), None)

    def repository_job(id_: str, values: dict[str, Any], by: str, seen: Any) -> str:
        """One of a repository's jobs, by a person: the id of its run."""
        return operations.start_id(sources.repository_jobs.begin(id_, values, by, seen, sources.opened()), repojobs.KIND)

    def whole_wave(seen: Any, by: str, request: Request) -> JSONResponse:
        """A whole wave started by a person, and where GitHub asks them for its approval. Where that can't be
        asked from here, the wave waits, and its run's page on GitHub is where it is approved."""
        whole = sources.wholes.begin(seen, by)
        go = {}
        if sources.consents is not None and sources.consents.offer(whole):
            try:
                go = {"go": sources.consents.begin(whole.id, whole.sha256, by)}
            except Refused:  # the wave has started, and carries the button
                pass
        return answer({"run": run_of(f"wave:{whole.id}", request), **go})

    def look(job: str, repository: str, unit: str, by: str) -> str:
        """A check or a heal of a unit's needs, by a person: the id of its run."""
        why = requested.blocked(approvals, job, repository, unit)
        if why:
            raise Refused(why)
        try:
            return requested.run_id(approvals.person_run(
                by, repository, unit, "check" if job == requested.CHECK else "fulfil", {}))
        except callers.Refused as e:
            raise Refused("The journal refused it: nothing was started" if e.reason == "journal-refused"
                          else REASONS.get(e.reason, e.reason)) from None

    def tried(unit: str, by: str) -> str:
        """A drill of a unit's backup, by a person: the id of its run."""
        return requested.run_id(approvals.asks[sources.drills.begin(unit, by)])

    def press(run: dict[str, Any], do: str, body: dict[str, Any], request: Request) -> str:
        """One of a request's buttons: the id of the run to show now."""
        by, ask = who.address(request), approvals.asks[run["id"].partition(":")[2]]
        refused = ""
        if do in ("approve", "decline"):
            if body.get("plan") != ask.plan_sha256:
                raise Refused("The plan is not the one you were shown. Look at it again.")
            refused = approvals.decide(ask.id, by, do == "approve", subject=who.subject(request),
                                       group=ask.group if ask.group in who.groups(request) else "convergence")
        elif do == "stop":
            refused = approvals.runs.stop(approvals.runs.runs[ask.id], by)
        elif do == "break-off":
            name = str(body.get("need"))
            approvals.runs.cancel(approvals.runs.runs[ask.id], name, {"confirm": name}, by)
        elif ask.operation.get("kind") == drills.KIND:
            return tried(services.value(ask.repository, ask.unit), by)
        elif ask.operation:
            refused = sources.upgrades.again(ask.id) if sources.upgrades is not None else \
                "This engine runs no upgrade checks"
        else:
            return look(requested.HEAL if do == "heal" else run["action"], ask.repository, ask.unit, by)
        if refused:
            raise Refused(refused[0].upper() + refused[1:])
        return run["id"]

    @app.get(PREFIX)
    def listed() -> JSONResponse:
        return answer(document(sources))

    @app.get(f"{PREFIX}/runs")
    def ran(request: Request) -> JSONResponse:
        return answer({"format": operations.FORMAT, "operations": runs(request), "holds": holds()})

    @app.get(f"{PREFIX}/runs/{{id_}}")
    def one(id_: str, request: Request) -> JSONResponse:
        run = run_of(id_, request)
        return answer({"run": run}) if run else answer({"refused": f"There is no run {id_}"}, 404)

    @app.post(f"{PREFIX}/{{id_}}/question")
    def question(id_: str, body: dict[str, Any] = Depends(asked)) -> JSONResponse:
        job = offered(id_, None)
        if job is None or not job.get("asks_first"):
            return answer({"refused": f"There is no question to ask for {id_}"}, 404)
        try:
            if refused := job["blocked"] or problem(job["asks"], body.get("values")):
                raise Refused(refused)
            if id_.startswith(repojobs.PREFIX):
                return answer(sources.repository_jobs.question(id_, body["values"], sources.opened()))
            return answer(sources.wholes.question() if id_ == whole_waves.JOB else sources.settings.question(id_, body["values"]))
        except Refused as e:
            return answer({"refused": str(e)}, 409)

    @app.post(f"{PREFIX}/{{id_}}/start")
    def start(id_: str, request: Request, body: dict[str, Any] = Depends(asked)) -> JSONResponse:
        values = body.get("values")
        job = offered(id_, values)
        if job is None:
            return answer({"refused": f"There is no job {id_}"}, 404)
        refused = job["blocked"] or problem(job["asks"], values)
        if refused:
            return answer({"refused": refused}, 409)
        by = who.address(request)
        try:
            if id_ in requested.JOBS.values():
                return begun(look(id_, *values["unit"].split(" ", 1), by), request)
            if id_ == drills.JOB:
                return begun(tried(values["unit"], by), request)
            if id_.startswith("fleet-run."):
                return begun(fleet(id_.removeprefix("fleet-run."), values, by), request)
            if id_ in (settings_changes.JOB, runner_switch.JOB):
                return begun(sources.settings.begin(id_, values, body.get("seen"), by), request)
            if id_ == whole_waves.JOB:
                return whole_wave(body.get("seen"), by, request)
            if id_.startswith(repojobs.PREFIX):
                return begun(repository_job(id_, values, by, body.get("seen")), request)
            if id_ == switches.JOB:
                made = sources.switches.switch(values["repository"], values["reason"], by)
                return begun(f"{switches.KIND}:{made['id']}", request)
            ask = freezes.open_window if id_ == "window.open" else freezes.freeze
            made = ask(values["repository"], values["minutes"], values["reason"], by)
        except Refused as e:
            return answer({"refused": str(e)}, 409)
        return begun(f"{made['kind']}:{made['id']}", request)

    @app.post(f"{PREFIX}/runs/{{id_}}/{{do}}")
    def act(id_: str, do: str, request: Request, body: dict[str, Any] = Depends(sent)) -> JSONResponse:
        run = run_of(id_, request)
        if run is None:
            return answer({"refused": f"There is no run {id_}"}, 404)
        # A Cancel pressed as the window opens, or the freeze takes hold, undoes that too: cancel() knows.
        late = do == "cancel" and run["kind"] in ("window", "freeze")
        if not late and do not in [c["do"] for c in run["can"]]:
            return answer({"refused": f"{run['title']} can't be asked that now. It is: {run['step']}"}, 409)
        by, kind, ref = who.address(request), run["kind"], id_.split(":", 1)[1]
        try:
            if kind == "wave" and do == "stop":
                sources.wholes.stop(ref, by)
                return begun(id_, request)
            if kind == "wave":
                return answer({"run": run, "go": sources.consents.begin(run["id"].split(":", 1)[1], body.get("sha256"), by)})
            if kind in requested.KINDS.values():
                return begun(press(run, do, body, request), request)
            if kind == settings_changes.KIND:
                sources.settings.withdraw(ref, by)
                return begun(id_, request)
            if kind == switches.KIND:
                {"cancel": sources.switches.cancel, "declare": sources.switches.declare_again,
                 "end": sources.switches.end}[do](ref, by)
                return begun(id_, request)
            if kind == repojobs.KIND:
                with sources.repository_jobs.lock:
                    row = next(r for r in sources.repository_jobs.rows if operations.start_id(r, kind) == id_)
                return begun(repository_job(row["job"], row["values"], by, ""), request)
            if do == "again":
                with fleet_runs.lock:
                    values = next(r for r in fleet_runs.rows if operations.start_id(r) == id_).get("values", {})
                job = offered(run["action"], values)
                if job is not None and (refused := problem(job["asks"], values)):  # it may be due no more
                    return answer({"refused": refused}, 409)
                return begun(fleet(run["action"].removeprefix("fleet-run."), values, by), request)
            if do == "cancel":
                freezes.cancel(kind, ref, by)
            else:
                (freezes.close_window if do == "close" else freezes.unfreeze)(ref, by)
        except (Refused, Refusal) as e:
            return answer({"refused": str(e)}, 409)
        return begun(id_, request)
