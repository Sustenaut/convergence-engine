"""Steps for services, checks, heals and requests at the console (console-needs.feature), on
test_runs.py's live world, asked as the console's server does: with the person's token alone."""

from __future__ import annotations

import json as _json
import re as _re
from types import SimpleNamespace as _SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient as _TestClient
from pytest_bdd import given, parsers, then, when

from convergence.callers import CONSOLE_CLIENT as _CONSOLE_CLIENT
from convergence.engine import Service as _Service
from convergence.journals import Journals as _Journals
from convergence.journals import head as _head
from convergence.page import create_app as _create_app

from .fakes import journal as _journal
from .world import REPOSITORY as _REPOSITORY
from .world import SITE as _SITE

_UNIT = f"{_REPOSITORY} notifier"
_AT = f"/console/services/{_REPOSITORY}"


def _asks(live: Any, path: str, body: dict | None = None) -> Any:
    w = live.world
    headers = {"Authorization": f"Bearer {w.person_token(live.roles, azp=_CONSOLE_CLIENT)}"}
    live.said = w.client.get(path, headers=headers) if body is None else w.client.post(path, json=body, headers=headers)
    return live.said


def _read(live: Any) -> dict[str, Any]:
    """The run the scenario is about, as its own page reads it now."""
    said = _asks(live, f"/console/jobs/runs/{live.shown}")
    assert said.status_code == 200, said.text
    return said.json()["run"]


def _took(live: Any) -> None:
    """What a press answered, and the run it leads to once its plan was looked at."""
    if live.said.status_code == 200:
        live.shown = live.said.json()["run"]["id"]
        live.world.approvals.wait()
        found = live.runs.runs.get(live.shown.partition(":")[2])
        if found is not None:
            live.run = found


def _serve(live: Any, **more: Any) -> None:
    w = live.world
    w.client = _TestClient(_create_app(w.engine, _Journals(w.storage), w.approvals, w.callers, site=_SITE, key=b"k" * 32,
                                       clock=lambda: w.now, runs=w.approvals.runs, **more))


def _names(quoted: str) -> list[str]:
    return [n for n in quoted.split(", ") if n]


@given(parsers.re(r'the console, for a person (with the role convergence|in "(?P<group>[^"]+)")'))
def at_console(live: Any, group: str | None) -> None:
    live.roles = ["convergence", *([group] if group else [])]


@given("a new engine has listed the services and walked none")
def listed_only(live: Any) -> None:
    live.world.engine.status.services = {_REPOSITORY: _Service(_REPOSITORY, units=["notifier"])}


@given(parsers.parse('the last walk found "{need}" {state} graded {grade}'))
def last_walk(live: Any, need: str, state: str, grade: str) -> None:
    w = live.world
    w.runner.walk_prints(_REPOSITORY, _journal(states={need: state}, grades={need: grade}), code=1)
    w.engine.round()


@given("storage holds an earlier walk of the unit")
def stored_walk(live: Any) -> None:
    storage = live.world.storage
    stored = storage.upload_file(_json.dumps(_journal(states={"k8s.secret:a": "drift"})).encode(), name="journal.json")
    storage.move_head(_head(_REPOSITORY, "notifier"), stored["id"])


@given("the journal holds a request of before each need's detail was kept")
def oldest_request(live: Any) -> None:
    """One as the engine journaled it on 2026-11-16, its first day with requests."""
    at = "2026-11-16T09:00:00Z"
    kept = {"id": "20261116T090000Z-0a1b2c3d", "kind": "fulfil", "repository": _REPOSITORY, "unit": "notifier",
            "requester": {"kind": "github", "name": _REPOSITORY, "repository": _REPOSITORY, "repository_id": "1",
                          "sha": "c0ffee", "workflow_ref": "w", "run_id": "7", "actor": "schryer"},
            "created_at": 1794819600.0, "expires_at": 1794906000.0, "state": "failed", "text": "",
            "plan": [{"need": "k8s.secret:a", "name": "a", "type": "k8s.secret", "state": "missing", "grade": "auto",
                      "change": "the fulfil makes it: a"}],
            "plan_sha256": "0" * 64, "changes": [{"state": "failed", "at": at, "by": "engine"}], "approver": "",
            "error": "", "said": [],
            "needs": [{"need": "k8s.secret:a", "state": "missing"}, {"need": "k8s.secret:b", "state": "ready"}]}
    live.world.approvals.ledger.load = lambda: {"ended": [kept], "open": []}


@when("the engine reads its journal back")
def reads_back(live: Any) -> None:
    live.world.approvals.start()


@given("storage answers nothing")
def storage_down(live: Any) -> None:
    def down(*_: Any, **__: Any) -> None:
        raise OSError("no route")
    live.world.storage.head_log = down


@given("the journal refuses every change")
@when("the journal refuses every change")
def journal_refuses(live: Any) -> None:
    live.world.storage.refuse_writes = True


@given(parsers.parse('the need "{need}" must finish once it is fulfilled'))
def must_finish(live: Any, need: str) -> None:
    live.needs[need].update(stop="continue", stop_warning="it migrates the database")
    live.compile()


@given("the engine may write nothing")
def writes_nothing(live: Any) -> None:
    live.world.engine.fulfil_token = None


@given("the engine was made without live runs")
def without_runs(live: Any) -> None:
    live.world.approvals.runs = None
    _serve(live)


@given("the engine runs upgrade checks")
def upgrades_run(live: Any) -> None:
    _serve(live, upgrades=_SimpleNamespace(again=lambda _: "that run is not an upgrade check"))


@when("the console reads the services")
def reads_services(live: Any) -> None:
    assert _asks(live, "/console/services").status_code == 200


@when("the console opens the service")
def opens_service(live: Any) -> None:
    assert _asks(live, _AT).status_code == 200
    (live.unit,) = live.said.json()["walked"]


@when(parsers.parse('the console asks for "{path}"'))
def asks_path(live: Any, path: str) -> None:
    _asks(live, path)


@when("the console reads the unit's earlier walks and opens the newest")
def opens_walk(live: Any) -> None:
    walks = _asks(live, f"{_AT}/walks?unit=notifier").json()["walks"]
    live.unit = _asks(live, f"{_AT}/walks/{walks[0]['hash']}").json()


@when(parsers.parse('the console starts "{job}" for the unit'))
def starts(live: Any, job: str) -> None:
    _asks(live, f"/console/jobs/{job}/start", {"values": {"unit": _UNIT}})
    _took(live)
    if live.said.status_code == 200 and job == "needs.check":
        ended(live)


@when(parsers.parse('the console asks the run to "{do}"'))
def asks_run(live: Any, do: str) -> None:
    (can,) = [c for c in _read(live)["can"] if c["do"] == do]
    _asks(live, f"/console/jobs/runs/{live.shown}/{do}", can["send"])
    _took(live)


@when("the console approves another plan")
def another_plan(live: Any) -> None:
    _asks(live, f"/console/jobs/runs/{live.shown}/approve", {"plan": "0" * 64})


@when("the run has ended")
def ended(live: Any) -> None:
    with live.runs.changed:
        assert live.runs.changed.wait_for(lambda: live.run.ended, timeout=10), live.run.state


@when("8 days pass")
def days_pass(live: Any) -> None:
    live.world.now += 8 * 24 * 3600


def _requests(live: Any, body: dict) -> None:
    w = live.world
    said = w.client.post("/requests", json=body, headers={"Authorization": f"Bearer {w.token()}"})
    assert said.status_code == 201, said.text
    live.asked = said.json()["id"]
    w.approvals.wait()


@when("a GitHub run asks for an inline check")
def inline_check(live: Any) -> None:
    _requests(live, {"kind": "check", "unit": "notifier"})


@when(parsers.parse('a GitHub run asks for a gate "{text}" for "{group}"'))
def group_gate(live: Any, text: str, group: str) -> None:
    _requests(live, {"kind": "gate", "plan": text, "group": group})


@when(parsers.parse('an upgrade check of "{need}" has failed'))
def upgrade_failed(live: Any, need: str) -> None:
    w = live.world
    live.spawn.outcomes[(need, True)] = ("missing",)
    taken = w.approvals.operate_automatic(_REPOSITORY, "notifier", {"kind": "upgrade-check", "need": need}, "c0ffee", 60)
    assert not isinstance(taken, str), taken
    w.approvals.wait()
    live.run, live.shown = live.runs.runs[taken.id], f"heal:{taken.id}"
    ended(live)


@then(parsers.parse('the service "{repository}" is listed with "{units}"'))
def is_listed(live: Any, repository: str, units: str) -> None:
    (found,) = live.said.json()["services"]
    said = [f"{u['unit']}: " + (", ".join(f"{n} {s}" for s, n in u["counts"].items() if n) or "not looked at yet")
            for u in found["units"]]
    assert (found["repository"], ", ".join(said)) == (repository, units)


@then(parsers.parse('its needs are "{needs}"'))
def its_needs(live: Any, needs: str) -> None:
    assert [f"{n['id']} {n['state']}" for n in live.unit["needs"]] == _names(needs)


@then(parsers.parse('its jobs are "{jobs}"'))
def its_jobs(live: Any, jobs: str) -> None:
    assert [(j["id"], j["blocked"]) for j in live.unit["jobs"]] == [(j, "") for j in _names(jobs)]


@then(parsers.parse('its job "{job}" can\'t be started: "{why}"'))
def its_job_waits(live: Any, job: str, why: str) -> None:
    (found,) = [j for j in live.unit["jobs"] if j["id"] == job]
    assert found["blocked"].startswith(why), found


@then(parsers.parse('the job "{job}" can\'t be started: "{why}"'))
def job_waits(live: Any, job: str, why: str) -> None:
    (found,) = [j for j in _asks(live, "/console/jobs").json()["jobs"] if j["id"] == job]
    assert found["blocked"].startswith(why), found["blocked"]


@then(parsers.parse('there is no job "{job}"'))
def no_job(live: Any, job: str) -> None:
    assert job not in [j["id"] for j in _asks(live, "/console/jobs").json()["jobs"]]


@then(parsers.parse("the console is answered {status:d}"))
def answered_with(live: Any, status: int) -> None:
    assert live.said.status_code == status, live.said.text


@then(parsers.parse('the console is refused: "{why}"'))
def refused(live: Any, why: str) -> None:
    assert live.said.status_code == 409 and live.said.json()["refused"].startswith(why), live.said.text


@then(parsers.re(r'the run is "(?P<title>[^"]+)", "(?P<state>\w+)": (?P<steps>"[^"]+"( or "[^"]+")*)$'))
def run_is(live: Any, title: str, state: str, steps: str) -> None:
    run = _read(live)
    assert (run["title"], run["state"]) == (title, state) and run["step"] in _re.findall(r'"([^"]+)"', steps), run


@then(parsers.parse('its steps are "{steps}"'))
def its_steps(live: Any, steps: str) -> None:
    assert [f"{s['name']} {s['state']}" for s in _read(live)["steps"]] == _names(steps)


@then(parsers.parse('its step "{name}" is "{state}", saying "{said}"'))
def its_step(live: Any, name: str, state: str, said: str) -> None:
    (step,) = [s for s in _read(live)["steps"] if s["name"] == name]
    assert step["state"] == state and step["said"].startswith(said), step


@then(parsers.re(r'it can be asked (nothing|"(?P<titles>[^"]+)")$'))
def can_be_asked(live: Any, titles: str | None) -> None:
    assert [c["title"] for c in _read(live)["can"]] == _names(titles or "")


@then(parsers.parse('its plan heals "{need}"'))
def plan_heals(live: Any, need: str) -> None:
    (one,) = _read(live)["plan"]["needs"]
    assert (one["need"], one["heals"], one["change"]) == (need, True, f"{need} is missing")


@then(parsers.parse('its plan says "{text}", for "{group}"'))
def plan_says(live: Any, text: str, group: str) -> None:
    plan = _read(live)["plan"]
    assert (plan["text"], plan["group"]) == (text, group)


@then("it was approved by the person")
def approved_by(live: Any) -> None:
    run = _read(live)
    assert (run["decided"]["as"], run["decided"]["by"]) == ("approved", "someone@example.org")


@then(parsers.parse('it says why: "{why}"'))
def says_why(live: Any, why: str) -> None:
    assert _read(live)["why"] == why


@then(parsers.parse('stopping it says "{line}"'))
def stopping_says(live: Any, line: str) -> None:
    (stop,) = [c for c in _read(live)["can"] if c["do"] == "stop"]
    assert line in stop["question"]["lines"], stop


@then(parsers.parse('the service shows "{needs}" without another round'))
def service_shows(live: Any, needs: str) -> None:
    opens_service(live)
    its_needs(live, needs)
    assert live.unit["walk"]["at"] == max(n["at"] for n in live.unit["needs"])


@then(parsers.parse('the newest run is by "{who}"'))
def newest_by(live: Any, who: str) -> None:
    newest = _asks(live, "/console/jobs/runs").json()["operations"][0]
    live.shown = newest["id"]
    assert newest["by"] == who


@then("there is no run in the list")
def no_run(live: Any) -> None:
    assert _asks(live, "/console/jobs/runs").json()["operations"] == []


@then("the console can't open the gate")
def gate_hidden(live: Any) -> None:
    assert _asks(live, f"/console/jobs/runs/gate:{live.asked}").status_code == 404


@then(parsers.parse('the journal keeps that "{group}" decided, and their id in the realm'))
def decided_as(live: Any, group: str) -> None:
    by = live.world.approvals.asks[live.asked].decided_by
    assert by == {"email": "someone@example.org", "subject": "sub-of-someone", "group": group}
