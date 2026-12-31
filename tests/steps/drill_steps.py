"""Steps for drills (drills.feature), on test_runs.py's live world, asked as the console asks."""

from __future__ import annotations

import calendar as _calendar
import json as _json
import time as _time
from typing import Any

from fastapi.testclient import TestClient as _TestClient
from pytest_bdd import given, parsers, then, when

from convergence import drills as _drills
from convergence.approvals import JournalRefused as _JournalRefused
from convergence.approvals import Ledger as _Ledger
from convergence.journals import Journals as _Journals
from convergence.page import create_app as _create_app

from .fakes import journal as _journal
from .needs_steps import _asks
from .upgrade_steps import _checker
from .world import REPOSITORY as _REPOSITORY
from .world import SITE as _SITE

_STATE = "Sustenaut/release-state"
_NEED = "pg.database:postgres"
_AT = f"/console/services/{_REPOSITORY}"


def _moment(text: str) -> float:
    return float(_calendar.timegm(_time.strptime(text, "%Y-%m-%d %H:%M")))


def _file(live: Any) -> Any:
    clone = live.world.engine.clones.path(_STATE)
    clone.mkdir(parents=True, exist_ok=True)
    return clone / "drills.json"


def _make(live: Any) -> None:
    w = live.world
    _checker(live)
    live.upgrades.start()
    w.engine.more_facts.clear()  # a restarted engine is a new one
    live.drills = _drills.Drills(w.approvals, live.runs, w.engine, _Ledger(w.storage, head=_drills.HEAD, name="drill.json"), live.upgrades,
                                 log=w.lines.append,
                                 clock=lambda: live.upgrade_now)
    live.drills.start()
    live.drills.declared()
    w.client = _TestClient(_create_app(w.engine, _Journals(w.storage), w.approvals, w.callers, site=_SITE, key=b"k" * 32,
                                       clock=lambda: w.now, runs=live.runs, upgrades=live.upgrades, drills=live.drills))


def _began(live: Any, run: str) -> None:
    from .test_runs import _until  # noqa: PLC0415
    live.run = live.runs.runs[run]
    live.world.approvals.wait()
    _until(live, lambda: live.run.state == "running")


def _backup(live: Any) -> Any:
    answer = _asks(live, _AT)
    assert answer.status_code == 200, answer.text
    (unit,) = answer.json()["walked"]
    return unit["backup"]


@given(parsers.parse('release-state declares a drill of "{need}" for Sustenaut/notifier every {days:d} days, from {start} to {end}'))
def declares(live: Any, need: str, days: int, start: str, end: str) -> None:
    _file(live).write_text(_json.dumps({"version": 1, "drills": {_REPOSITORY: {
        "unit": "notifier", "need": need, "account": "upgrade-check", "every_days": days, "window": f"{start}-{end}",
        "deadline_minutes": 60}}}))


@given("release-state declares no drill")
def declares_none(live: Any) -> None:
    _file(live).unlink()


@given(parsers.parse("the drills.json has {fault}"))
def faulty(live: Any, fault: str) -> None:
    path = _file(live)
    data = _json.loads(path.read_text())
    if fault == "no JSON":
        path.write_text("{")
        return
    name, _, said = fault.partition(" ")
    if name == "version":
        data["version"] = _json.loads(said)
    else:
        data["drills"][_REPOSITORY][name] = _json.loads(said)
    path.write_text(_json.dumps(data))


@given(parsers.parse('the engine\'s drills, at "{moment}"'))
def drills_at(live: Any, moment: str) -> None:
    w = live.world
    w.runner.walk_prints(_REPOSITORY, _journal(states={"k8s.secret:a": "ready", _NEED: "ready"},
                                               grades={"k8s.secret:a": "auto", _NEED: "auto"}))
    w.engine.round()
    live.upgrade_now = _moment(moment)
    _make(live)


@given(parsers.parse('it is now "{moment}"'))
def now(live: Any, moment: str) -> None:
    live.upgrade_now = _moment(moment)


@given(parsers.parse('a drill that passed at "{moment}"'))
def passed_at(live: Any, moment: str) -> None:
    at = _time.strftime(_drills.ISO, _time.gmtime(_moment(moment)))
    live.drills.ledger.append({"schema": 1, "first": live.drills.first, "rows": [
        {"repository": _REPOSITORY, "unit": "notifier", "by": "", "declaration": "", "night": moment[:10],
         "started_at": at, "run": "gone", "state": "success", "facts": {}, "ended_at": at}]})
    _make(live)


@given("the drills' journal holds a started drill whose run is gone")
def started_gone(live: Any) -> None:
    live.drills.ledger.append({"schema": 1, "first": live.drills.first, "rows": [
        {"repository": _REPOSITORY, "unit": "notifier", "by": "", "declaration": "", "night": "2026-12-15",
         "started_at": "2026-12-15T01:05:00Z", "run": "gone", "state": "started"}]})


@given("the journal refuses the drills' rows")
def rows_refused(live: Any) -> None:
    def refuse(_: Any) -> None:
        raise _JournalRefused("storage said 503")
    live.drills.ledger.append = refuse


@when("the drills are looked at")
def looked_at(live: Any) -> None:
    live.drill_said = live.drills.tick()
    if live.drill_said in live.runs.runs:
        _began(live, live.drill_said)


@when("the person tries the backup")
def person_tries(live: Any) -> None:
    said = _asks(live, "/console/jobs/backup.drill/start", {"values": {"unit": f"{_REPOSITORY} notifier"}})
    if said.status_code == 200:
        live.shown = said.json()["run"]["id"]
        _began(live, live.shown.partition(":")[2])


@given("a person tries the backup while GitHub is asked")
def tries_meanwhile(live: Any) -> None:
    asked = live.heads.passed

    def passed(*about: Any) -> bool:
        if live.drills.running() is None:
            live.drills.begin(f"{_REPOSITORY} notifier", "someone@example.org")
        return asked(*about)
    live.heads.passed = passed


@when("the engine walks the service")
def walks(live: Any) -> None:
    live.world.engine.round()


@when(parsers.parse("the engine walks the service while {why}"))
def walks_while(live: Any, why: str) -> None:
    path, w = _file(live), live.world
    text, aside = path.read_text(), path.parent.with_name("aside")
    w.engine.buffer = w.storage
    if why == "the clone is gone":  # looked at before the round, which clones it again
        path.parent.rename(aside)
        assert live.drills.declared() == ([], "")
        aside.rename(path.parent)
        return
    path.unlink()
    if why == "drills.json is no JSON":
        path.write_text("{")
    elif why == "drills.json can't be opened":
        path.mkdir()
    w.engine.round()
    if path.is_dir():
        path.rmdir()
    path.write_text(text)


@given("the drills' state can't be told")
def cannot_tell(live: Any) -> None:
    def fails(_: Any) -> None:
        raise KeyError("first")
    live.world.engine.more_facts[:] = [fails]


@then("observability is told of the needs alone")
def needs_alone(live: Any) -> None:
    assert _told(live) == []
    assert live.world.storage.buffer


@when("the upgrade check passes")
def check_passes(live: Any) -> None:
    from .test_runs import walks_to_ready_saying  # noqa: PLC0415
    walks_to_ready_saying(live, _NEED, f"{_NEED}: ready: UPGRADE CHECK PASSED")
    _judged(live)
    live.upgrades.wait()


@when("that run's end is told once more")
def told_again(live: Any) -> None:
    live.drills.ended(live.run)
    live.drills.wait()


@when("the person asks it again")
def person_asks_again(live: Any) -> None:
    _asks(live, f"/console/jobs/runs/{live.shown}/again", {})


@when("the person tries it again")
def person_again(live: Any) -> None:
    said = _asks(live, f"/console/jobs/runs/{live.shown}/again", {})
    assert said.status_code == 200, said.text
    assert said.json()["run"]["id"] != live.shown
    live.shown = said.json()["run"]["id"]
    _began(live, live.shown.partition(":")[2])


def _judged(live: Any) -> None:
    from .test_runs import _ended  # noqa: PLC0415
    _ended(live)
    live.drills.wait()


@when(parsers.parse('the drill passes, saying "{said}"'))
def drill_passes(live: Any, said: str) -> None:
    from .test_runs import walks_to_ready_saying  # noqa: PLC0415
    walks_to_ready_saying(live, _NEED, f"{_NEED}: ready: DRILL PASSED; {said}")
    _judged(live)


@when(parsers.parse('the drill fails, saying "{said}"'))
def drill_fails(live: Any, said: str) -> None:
    from .upgrade_steps import fails_saying  # noqa: PLC0415
    fails_saying(live, _NEED, f"{_NEED}: drift: {said}")
    _judged(live)


@when(parsers.parse("the drill's run ends with exit {code:d}"))
def drill_exits(live: Any, code: int) -> None:
    from .test_runs import posts_exit  # noqa: PLC0415
    posts_exit(live, code)
    _judged(live)


@when("the drill passes before the engine writes it, and the drills start again")
def judged_at_start(live: Any) -> None:
    live.runs.ended_hooks.remove(live.drills.ended)
    drill_passes(live, "fact: slot a")
    _make(live)


@when("the drills start again")
def start_again(live: Any) -> None:
    _make(live)


@then(parsers.re(r'a drill of "(?P<need>[^"]+)" runs, asked by (?P<who>nobody|the person)'))
def drill_runs(live: Any, need: str, who: str) -> None:
    row = live.drills.running()
    assert row is not None, live.drills.rows
    run = live.runs.runs[row["run"]]
    assert run is live.run
    operation = run.operation
    assert (operation["kind"], operation["need"], operation["address"], operation["automatic"]) == \
        ("drill", need, "latest", True), operation
    ask = live.world.approvals.asks[run.id]
    by = "" if who == "nobody" else "someone@example.org"
    assert row["by"] == by, row
    assert (ask.approver, ask.requester.kind) == (by or "engine", "person" if by else "engine"), ask


@then(parsers.parse('no drill starts: "{said}"'))
def none_starts(live: Any, said: str) -> None:
    assert live.drill_said == said, live.drill_said


@then(parsers.parse('the backup\'s last try is "{state}", because "{why}"'))
@then(parsers.re(r'the backup\'s last try is "(?P<state>\w+)", because "(?P<why>)"'))
def last_try(live: Any, state: str, why: str) -> None:
    last = _backup(live)["last"]
    assert (last["state"], last["why"]) == (state, why), last


@then(parsers.re(r'the backup\'s last try says slot "(?P<slot>[^"]*)", backup "(?P<backup>[^"]*)", until "(?P<until>[^"]*)", '
                 r'(?P<seconds>\d+) seconds'))
def last_says(live: Any, slot: str, backup: str, until: str, seconds: str) -> None:
    found = _backup(live)
    last = found["last"]
    assert (last["slot"], last["backup"], last["until"], last["seconds"]) == (slot, backup, until, int(seconds)), last
    assert found["passed"] == last
    assert _asks(live, f"/console/jobs/runs/{last['run']}").json()["run"]["area"] == "health"


@then("the backup is not due")
def not_due(live: Any) -> None:
    found = _backup(live)
    assert (found["due"], found["every_days"], found["job"]["blocked"]) == (False, 30, ""), found


@then("the backup was never tried")
def never_tried(live: Any) -> None:
    found = _backup(live)
    assert (found["last"], found["passed"], found["due"]) == (None, None, True), found


@then("the backup is not declared")
def not_declared(live: Any) -> None:
    assert _backup(live) == {"every_days": 0, "due": False, "last": None, "passed": None, "job": None}


@then("the service has no backup")
def no_backup(live: Any) -> None:
    assert _backup(live) is None


@then(parsers.parse('the backup can\'t be tried now: "{why}"'))
def not_now(live: Any, why: str) -> None:
    assert _backup(live)["job"]["blocked"] == why


def _told(live: Any) -> list[dict[str, Any]]:
    """The rows of type pg.drill in the facts of a walk made now."""
    from convergence import facts  # noqa: PLC0415
    w = live.world
    w.engine.buffer = w.storage
    w.storage.buffer.clear()
    w.engine.round()
    return [r for data in w.storage.buffer.values() for r in facts.decode(data) if r["type"] == "pg.drill"]


@then(parsers.parse('observability is told the drill is "{state}"'))
def told(live: Any, state: str) -> None:
    (row,) = _told(live)
    assert (row["need"], row["name"], row["state"]) == ("drill:postgres", "postgres", state), row


@then("observability is told nothing of a drill")
def told_nothing(live: Any) -> None:
    assert _told(live) == []


@then(parsers.parse('the log says "{said}"'))
def log_says_it(live: Any, said: str) -> None:
    assert any(said in line for line in live.world.lines), live.world.lines
