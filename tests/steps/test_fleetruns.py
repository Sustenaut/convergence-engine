"""Steps for fleet runs (fleetruns.feature): release-state's clone a real git repository, the
journal in memory, GitHub faked where fleetruns.py asks it, the clock the scenario's."""

from __future__ import annotations

import calendar
import json
import os
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pytest_bdd import given, parsers, scenarios, then, when

from convergence import fleetruns
from convergence.approvals import JournalRefused
from convergence.clones import run as run_command
from convergence.page import create_app

scenarios("fleetruns.feature")

STATE = "Sustenaut/release-state"
SITE = "https://convergence.example"
APP = "sustenaut-convergence"


def _at(text: str) -> float:
    return float(calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ")))


class Ledger:
    def __init__(self, events: list[str]) -> None:
        self.documents: list[dict[str, Any]] = []
        self.events = events
        self.refuse = False

    def load(self) -> dict[str, Any] | None:
        return json.loads(json.dumps(self.documents[-1])) if self.documents else None

    def append(self, document: dict[str, Any]) -> None:
        if self.refuse:
            raise JournalRefused("StorageDown")
        self.documents.append(json.loads(json.dumps(document)))
        self.events.append("journal")


class Buffer:
    """Storage's buffer of the tenant fleet-runs: what was put, or a refusal."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.refuse = False

    def put_buffer(self, place: str, data: bytes) -> dict[str, str]:
        if self.refuse:
            raise RuntimeError("storage said 503")
        self.files[place] = data
        return {"place": place}

    def facts(self) -> list[dict[str, Any]]:
        return [f for place in sorted(self.files) for f in fleetruns.decode(self.files[place])]


class Stopped(BaseException):
    """The engine's pod stopped mid-dispatch: no `except Exception` catches it."""


class GitHub:
    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.runs_: dict[int, dict[str, Any]] = {}
        self.dispatched: list[tuple[str, str, str, dict[str, str]]] = []
        self.refuse_next = 0
        self.refusal = "GitHub said 422"
        self.unreadable = False
        self.crash_next = False

    def default_branch(self, repository: str) -> str:
        return "main"

    def runs(self, repository: str, file: str) -> list[dict[str, Any]]:
        if self.unreadable:
            raise RuntimeError("GitHub said 502")
        return [dict(r) for r in self.runs_.values() if r["file"] == file]

    def dispatch(self, repository: str, file: str, ref: str, inputs: dict[str, str]) -> None:
        if self.crash_next:
            self.crash_next = False
            raise Stopped()
        if self.refuse_next:
            self.refuse_next -= 1
            raise RuntimeError(self.refusal)
        self.events.append("dispatch")
        self.dispatched.append((repository, file, ref, dict(inputs)))


class Clones:
    def __init__(self, root: Path) -> None:
        self.root, self.runner = root, run_command
        self.base_env = {"PATH": os.environ["PATH"], "HOME": str(root)}

    def path(self, repository: str) -> Path:
        return self.root / repository.split("/")[1]


def _git(clone: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=clone, check=True,
                   capture_output=True)


@pytest.fixture
def fleet(tmp_path: Path) -> SimpleNamespace:
    events: list[str] = []
    clones = Clones(tmp_path)
    clone = clones.path(STATE)
    clone.mkdir()
    _git(clone, "init", "-q", "-b", "main")
    world = SimpleNamespace(events=events, ledger=Ledger(events), github=GitHub(events), clone=clone, lines=[],
                            buffer=Buffer(), with_buffer=True,
                            engine=SimpleNamespace(settings=SimpleNamespace(states=[STATE]), clones=clones),
                            now=0.0, said=[], file={"version": 1, "runs": {}}, runner=None, response=None)
    return world


def _commit(fleet: SimpleNamespace) -> None:
    (fleet.clone / "fleet-runs.json").write_text(json.dumps(fleet.file))
    _git(fleet.clone, "add", "-A")
    _git(fleet.clone, "commit", "-q", "--allow-empty", "-m", "x")


def _runner(fleet: SimpleNamespace) -> fleetruns.FleetRuns:
    fleet.runner = fleetruns.FleetRuns(fleet.engine, fleet.github, fleet.ledger, app=APP, site=SITE,
                                       buffer=fleet.buffer if fleet.with_buffer else None,
                                       log=fleet.lines.append, clock=lambda: fleet.now)
    fleet.runner.start()
    return fleet.runner


@given(parsers.parse('release-state declares the fleet run "{name}" of "{workflow}", by hand'))
def declares_by_hand(fleet: SimpleNamespace, name: str, workflow: str) -> None:
    fleet.file["runs"][name] = {"workflow": workflow, "by_hand": True}
    _commit(fleet)


@given(parsers.parse('release-state declares the fleet run "{name}" of "{workflow}" at "{at}", late after {late:d} minutes'))
@when(parsers.parse('release-state declares the fleet run "{name}" of "{workflow}" at "{at}", late after {late:d} minutes'))
def declares(fleet: SimpleNamespace, name: str, workflow: str, at: str, late: int) -> None:
    fleet.file["runs"][name] = {"workflow": workflow, "at": [at], "late_after_minutes": late}
    _commit(fleet)


@given(parsers.parse('release-state\'s fleet run "{name}" also starts when "{path}" changes'))
def when_changed(fleet: SimpleNamespace, name: str, path: str) -> None:
    fleet.file["runs"][name]["when"] = {"changed": [path]}
    (fleet.clone / path).write_text("{}")
    _commit(fleet)


@given(parsers.parse('release-state\'s "{path}" changes'))
def file_changes(fleet: SimpleNamespace, path: str) -> None:
    (fleet.clone / path).write_text('{"floors": []}')
    _commit(fleet)


@given(parsers.parse("release-state's fleet-runs.json is {fault}"))
def file_fault(fleet: SimpleNamespace, fault: str) -> None:
    if fault == "not JSON":
        (fleet.clone / "fleet-runs.json").write_text("{")
        _git(fleet.clone, "commit", "-qam", "x")
        return
    if fault == "of another owner's workflow":
        fleet.file["runs"]["nightly"]["workflow"] = "schryer/x/.github/workflows/y.yml"
    else:
        fleet.file["version"] = 2
    _commit(fleet)


@given(parsers.parse("the fleet runner, first looking at {moment}"))
def first_look(fleet: SimpleNamespace, moment: str) -> None:
    fleet.ledger.documents.clear()
    fleet.now = _at(moment)
    _runner(fleet)


@given(parsers.parse('GitHub shows the engine\'s run {id_:d} of "{file}", created at {moment}, "{status}"'))
@when(parsers.parse('GitHub shows the engine\'s run {id_:d} of "{file}", created at {moment}, "{status}"'))
def engines_run(fleet: SimpleNamespace, id_: int, file: str, moment: str, status: str) -> None:
    fleet.github.runs_[id_] = {"id": id_, "file": file, "status": status, "conclusion": "", "created_at": moment,
                               "event": "workflow_dispatch", "actor": f"{APP}[bot]", "url": f"https://gh/runs/{id_}"}


@given(parsers.parse('GitHub shows a person\'s run {id_:d} of "{file}", created at {moment}, "{status}"'))
def persons_run(fleet: SimpleNamespace, id_: int, file: str, moment: str, status: str) -> None:
    engines_run(fleet, id_, file, moment, status)
    fleet.github.runs_[id_]["actor"] = "schryer"


@given(parsers.parse('GitHub\'s run {id_:d} ended "{conclusion}"'))
@when(parsers.parse('GitHub\'s run {id_:d} ended "{conclusion}"'))
def run_ended(fleet: SimpleNamespace, id_: int, conclusion: str) -> None:
    fleet.github.runs_[id_].update(status="completed", conclusion=conclusion)


@given("GitHub refuses the next dispatch")
def refuses(fleet: SimpleNamespace) -> None:
    fleet.github.refuse_next = 1


@given(parsers.parse('GitHub refuses the next dispatch, saying "{text}"'))
def refuses_saying(fleet: SimpleNamespace, text: str) -> None:
    fleet.github.refuse_next, fleet.github.refusal = 1, text


@given("storage refuses the fleet facts")
def buffer_refuses(fleet: SimpleNamespace) -> None:
    fleet.buffer.refuse = True


@given("the fleet runner has no buffer")
def no_buffer(fleet: SimpleNamespace) -> None:
    fleet.with_buffer = False
    _runner(fleet)


@given(parsers.parse("GitHub refuses the next {count:d} dispatches"))
def refuses_n(fleet: SimpleNamespace, count: int) -> None:
    fleet.github.refuse_next = count


@given("GitHub can't be read")
@when("GitHub can't be read")
def unreadable(fleet: SimpleNamespace) -> None:
    fleet.github.unreadable = True


@given("the engine stops during the next dispatch")
def stops(fleet: SimpleNamespace) -> None:
    fleet.github.crash_next = True


@when(parsers.parse("GitHub no longer lists run {id_:d}"))
def unlisted(fleet: SimpleNamespace, id_: int) -> None:
    del fleet.github.runs_[id_]


@given("the journal refuses rows")
def journal_refuses(fleet: SimpleNamespace) -> None:
    fleet.ledger.refuse = True


@given("release-state has no fleet-runs.json")
def no_file(fleet: SimpleNamespace) -> None:
    _git(fleet.clone, "rm", "-q", "fleet-runs.json")
    _git(fleet.clone, "commit", "-qm", "x")


@given(parsers.parse('"{state}" also declares the fleet run "{name}" of "{workflow}" at "{at}", late after {late:d} minutes'))
def also_declares(fleet: SimpleNamespace, state: str, name: str, workflow: str, at: str, late: int) -> None:
    clone = fleet.engine.clones.path(state)
    clone.mkdir()
    _git(clone, "init", "-q", "-b", "main")
    (clone / "fleet-runs.json").write_text(json.dumps(
        {"version": 1, "runs": {name: {"workflow": workflow, "at": [at], "late_after_minutes": late}}}))
    _git(clone, "add", "-A")
    _git(clone, "commit", "-qm", "x")
    fleet.engine.settings.states.append(state)


@given(parsers.parse('release-state\'s fleet run "{name}" runs on "{days}"'))
def on_days(fleet: SimpleNamespace, name: str, days: str) -> None:
    fleet.file["runs"][name]["days"] = days.split(",")
    _commit(fleet)


@when(parsers.parse("the fleet runner looks at {moment}"))
def looks(fleet: SimpleNamespace, moment: str) -> None:
    fleet.now = _at(moment)
    try:
        fleet.said += fleet.runner.tick()
    except Stopped:
        pass


@when(parsers.parse("the fleet runner looks at {moment}, and is refused"))
def looks_refused(fleet: SimpleNamespace, moment: str) -> None:
    fleet.now = _at(moment)
    with pytest.raises(JournalRefused) as refused:
        fleet.runner.tick()
    fleet.refusal = str(refused.value)


@when(parsers.parse('the fleet runs adapter reads "{repository}" and dispatches "{file}" on its default branch'))
def adapter(fleet: SimpleNamespace, repository: str, file: str) -> None:
    asked: list[list[str]] = []

    class Caller:
        def call(self, token: str, method: str, path: str, operation: str = "", body: Any = None) -> Any:
            asked.append([token, method, path, operation])
            if path.endswith("/runs?per_page=30"):
                return {"workflow_runs": [{"id": 77, "status": "completed", "conclusion": "success",
                                           "created_at": "2026-12-18T02:42:03Z", "event": "workflow_dispatch",
                                           "triggering_actor": {"login": f"{APP}[bot]"},
                                           "html_url": "https://gh/runs/77"}]}
            if method == "GET":
                return {"default_branch": "trunk"}
            return None

    github = fleetruns.GitHub(Caller(), lambda: "read", lambda repo: f"dispatch:{repo}")
    branch = github.default_branch(repository)
    runs = github.runs(repository, file)
    github.dispatch(repository, file, branch, {})
    fleet.adapter = SimpleNamespace(asked=asked, branch=branch, runs=runs)


@when("the engine restarts")
def restarts(fleet: SimpleNamespace) -> None:
    _runner(fleet)


def _client(fleet: SimpleNamespace, runner: Any = True, callers: Any = None) -> TestClient:
    return TestClient(create_app(fleet.engine, None, SimpleNamespace(asks={}), callers, site=SITE, key=b"k" * 32, clock=lambda: fleet.now,
                                 fleet_runs=fleet.runner if runner is True else runner))


@then("no workflow was dispatched")
def none_dispatched(fleet: SimpleNamespace) -> None:
    assert fleet.github.dispatched == []


@then(parsers.parse('"{file}" was dispatched on "{ref}" with the inputs "{inputs}"'))
def dispatched_with(fleet: SimpleNamespace, file: str, ref: str, inputs: str) -> None:
    assert fleet.github.dispatched == [("Sustenaut/release-controlplane", file, ref, json.loads(inputs))]


@then(parsers.parse('"{file}" was dispatched {count:d} time'))
@then(parsers.parse('"{file}" was dispatched {count:d} times'))
def dispatched_times(fleet: SimpleNamespace, file: str, count: int) -> None:
    assert [d[1] for d in fleet.github.dispatched] == [file] * count, fleet.ledger.documents[-1:]


@then("the journal was written before the dispatch")
def journal_first(fleet: SimpleNamespace) -> None:
    assert fleet.events.index("journal") < fleet.events.index("dispatch")


def _last(fleet: SimpleNamespace, name: str) -> dict[str, Any]:
    rows = [r for r in fleet.ledger.load()["rows"] if r["run"] == name]
    return rows[-1]


@then(parsers.parse('the last fleet row of "{name}" is "{state}", for the time {slot}, by "{by}"'))
def last_row(fleet: SimpleNamespace, name: str, state: str, slot: str, by: str) -> None:
    row = _last(fleet, name)
    assert (row["state"], row["slot"], row["by"]) == (state, slot, by), row


@then(parsers.parse('the last fleet row of "{name}" is "{state}", its GitHub run {id_:d}'))
def last_row_run(fleet: SimpleNamespace, name: str, state: str, id_: int) -> None:
    row = _last(fleet, name)
    assert (row["state"], row["github_run"]) == (state, id_), row


@then(parsers.parse('the last fleet row of "{name}" is "{state}", by "{by}"'))
def last_row_by(fleet: SimpleNamespace, name: str, state: str, by: str) -> None:
    row = _last(fleet, name)
    assert (row["state"], row["by"], row["kind"]) == (state, by, "person"), row


@then("no fleet row was written")
def no_rows(fleet: SimpleNamespace) -> None:
    assert not (fleet.ledger.load() or {}).get("rows")


@then(parsers.parse('the fleet runner said "{text}"'))
def said(fleet: SimpleNamespace, text: str) -> None:
    assert text in fleet.said, fleet.said


@then(parsers.parse('the log says "{text}"'))
def log_says(fleet: SimpleNamespace, text: str) -> None:
    assert any(text in line for line in fleet.lines), fleet.lines


@then(parsers.parse('the press is refused, saying "{text}"'))
def refused(fleet: SimpleNamespace, text: str) -> None:
    assert fleet.response.status_code == 409 and text in fleet.response.text


@then(parsers.parse("the press is refused with {status:d}"))
def refused_status(fleet: SimpleNamespace, status: int) -> None:
    assert fleet.response.status_code == status


@then("the log says nothing")
def log_silent(fleet: SimpleNamespace) -> None:
    assert fleet.lines == [] and fleet.runner.problem == ""


@then(parsers.parse('the refusal says "{text}"'))
def refusal_says(fleet: SimpleNamespace, text: str) -> None:
    assert fleet.refusal == text


@then(parsers.parse('"{name}" has {count:d} fleet rows'))
def row_count(fleet: SimpleNamespace, name: str, count: int) -> None:
    rows = [r for r in fleet.ledger.load()["rows"] if r["run"] == name]
    assert [r["state"] for r in rows] == ["not-started"] * count, rows


@then("the Caller was asked, in order:")
def caller_asked(fleet: SimpleNamespace, datatable: list[list[str]]) -> None:
    assert fleet.adapter.asked == [[c.strip() for c in row] for row in datatable[1:]]


@then(parsers.parse('the adapter read the default branch "{branch}" and run {id_:d} by "{actor}"'))
def adapter_read(fleet: SimpleNamespace, branch: str, id_: int, actor: str) -> None:
    assert fleet.adapter.branch == branch
    assert [(r["id"], r["actor"], r["url"]) for r in fleet.adapter.runs] == [(id_, actor, f"https://gh/runs/{id_}")]


def _facts(fleet: SimpleNamespace, kind: str, name: str) -> list[dict[str, Any]]:
    return [f for f in fleet.buffer.facts() if f["kind"] == kind and f["run"] == name]


def _iso(moment: Any) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ") if moment else ""


@then(parsers.parse('the fleet facts hold {count:d} looks of "{name}"'))
def looks_held(fleet: SimpleNamespace, count: int, name: str) -> None:
    assert len(_facts(fleet, "look", name)) == count, fleet.buffer.facts()


@then(parsers.parse('the last look of "{name}" announces {slot}, late after {late:d} minutes, at release-state\'s commit'))
def look_says(fleet: SimpleNamespace, name: str, slot: str, late: int) -> None:
    look = _facts(fleet, "look", name)[-1]
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=fleet.clone, capture_output=True, text=True,
                          check=True).stdout.strip()
    assert (_iso(look["slot"]) or "no time", look["late_after_minutes"], look["state_repository"], look["state_commit"]) == (
        slot, late, STATE, head), look
    assert look["workflow"] == fleet.file["runs"][name]["workflow"]
    assert look["start_kind"] == look["state"] == look["by"] == look["why"] == ""


@then(parsers.parse('the fleet facts hold {count:d} starts of "{name}"'))
def starts_held(fleet: SimpleNamespace, count: int, name: str) -> None:
    assert len(_facts(fleet, "start", name)) == count, fleet.buffer.facts()


@then(parsers.parse('the last start fact of "{name}" is "{state}", a {kind} start for {slot} by "{by}", its GitHub run {id_:d}'))
def start_says(fleet: SimpleNamespace, name: str, state: str, kind: str, slot: str, by: str, id_: int) -> None:
    fact = _facts(fleet, "start", name)[-1]
    assert (fact["state"], fact["start_kind"], _iso(fact["slot"]) or "no time", fact["by"], fact["github_run"]) == (
        state, kind, slot, by, id_), fact
    assert fact["state_repository"] == STATE and len(fact["state_commit"]) == 40, fact


@then(parsers.parse('the last start fact of "{name}" is late after {late:d} minutes'))
def start_late(fleet: SimpleNamespace, name: str, late: int) -> None:
    assert _facts(fleet, "start", name)[-1]["late_after_minutes"] == late


@then(parsers.parse('the last start fact of "{name}" says why "{text}"'))
def start_why(fleet: SimpleNamespace, name: str, text: str) -> None:
    assert text in _facts(fleet, "start", name)[-1]["why"]


@then(parsers.parse('the last fleet row of "{name}" says why "{text}"'))
def row_why(fleet: SimpleNamespace, name: str, text: str) -> None:
    assert text in _last(fleet, name)["why"]


@then(parsers.parse("every fleet fact's why is at most {count:d} characters"))
def why_cut(fleet: SimpleNamespace, count: int) -> None:
    whys = [f["why"] for f in fleet.buffer.facts()]
    assert whys and 0 < max(map(len, whys)) <= count


@then("no fleet facts were put")
def no_facts(fleet: SimpleNamespace) -> None:
    assert fleet.buffer.files == {}


# --- The console's Maintenance area

def _at_console(fleet: SimpleNamespace, email: str, method: str, path: str, runner: Any = True) -> None:
    passed_on = SimpleNamespace(at_console=lambda bearer: SimpleNamespace(name=email, groups=("convergence",)))
    fleet.response = _client(fleet, runner, passed_on).request(method, f"/console/maintenance/fleet-runs{path}")


@when(parsers.parse('"{email}" opens the fleet runs at the console at {moment}'))
def opens_at_console(fleet: SimpleNamespace, email: str, moment: str) -> None:
    fleet.now = _at(moment)
    _at_console(fleet, email, "GET", "")


@when(parsers.parse('"{email}" at the console presses Run {name} now at {moment}'))
def presses_at_console(fleet: SimpleNamespace, email: str, name: str, moment: str) -> None:
    fleet.now = _at(moment)
    _at_console(fleet, email, "POST", f"/{name}/run")


@when(parsers.parse('"{email}" at the console of an engine that starts none presses Run {name} now'))
def presses_none(fleet: SimpleNamespace, email: str, name: str) -> None:
    _at_console(fleet, email, "POST", f"/{name}/run", runner=None)


@then(parsers.parse('the console is shown "{name}" of "{file}", with no time and no next one'))
def console_by_hand(fleet: SimpleNamespace, name: str, file: str) -> None:
    run = next(r for r in fleet.response.json()["runs"] if r["name"] == name)
    assert run["workflow"].endswith(f"/{file}") and (run["at"], run["next"]) == ([], ""), run


@then(parsers.parse('the console is shown "{name}" on "{days}", when "{changed}" changes, and "{problem}"'))
def console_when(fleet: SimpleNamespace, name: str, days: str, changed: str, problem: str) -> None:
    seen = fleet.response.json()
    run = next(r for r in seen["runs"] if r["name"] == name)
    assert (", ".join(run["days"]), run["changed"]) == (days, [changed]), run
    assert problem in seen["problem"], seen["problem"]


@then(parsers.parse('the console is shown "{name}", next at {moment}, last "{state}" by "{by}"'))
def console_shown(fleet: SimpleNamespace, name: str, moment: str, state: str, by: str) -> None:
    assert fleet.response.status_code == 200
    seen = fleet.response.json()
    (run,) = seen["runs"]
    assert (seen["problem"], run["name"], run["next"]) == ("", name, moment)
    assert (run["rows"][0]["state"], run["rows"][0]["by"]) == (state, by)


# --- The console's jobs and their runs (catalogue.py)

def _jobs(fleet: SimpleNamespace, email: str, method: str, path: str = "") -> None:
    passed_on = SimpleNamespace(at_console=lambda bearer: SimpleNamespace(name=email, groups=("convergence",)))
    sent = {"json": {"values": {}}} if method == "POST" else {}
    fleet.response = _client(fleet, True, passed_on).request(method, f"/console/jobs{path}", **sent)


@given(parsers.parse("the clock says {moment}"))
def clock_says(fleet: SimpleNamespace, moment: str) -> None:
    fleet.now = _at(moment)


@when(parsers.parse('"{email}" at the console lists the {what}'))
def lists(fleet: SimpleNamespace, email: str, what: str) -> None:
    _jobs(fleet, email, "GET", "" if what == "jobs" else "/runs")


@when(parsers.parse('"{email}" at the console starts the job "{job}"'))
def starts_job(fleet: SimpleNamespace, email: str, job: str) -> None:
    _jobs(fleet, email, "POST", f"/{job}/start")


@when(parsers.parse('"{email}" at the console asks "{do}" of the newest run'))
def asks_newest(fleet: SimpleNamespace, email: str, do: str) -> None:
    _jobs(fleet, email, "POST", f"/runs/{fleet.response.json()['operations'][0]['id']}/{do}")


@then(parsers.re(r'the job "(?P<id_>[^"]*)" runs "(?P<when_>[^"]*)", next at "(?P<next_>[^"]*)", blocked: "(?P<blocked>[^"]*)"'))
def job_runs(fleet: SimpleNamespace, id_: str, when_: str, next_: str, blocked: str) -> None:
    job = next(j for j in fleet.response.json()["jobs"] if j["id"] == id_)
    assert (job["when"], job["next"], job["blocked"], job["asks"]) == (when_, next_, blocked, [])


@then(parsers.re(r'the run given is "(?P<state>[^"]*)" at "(?P<step>[^"]*)", by "(?P<by>[^"]*)" because "(?P<reason>[^"]*)", '
                 r'and may be asked "(?P<title>[^"]*)"'))
def run_given(fleet: SimpleNamespace, state: str, step: str, by: str, reason: str, title: str) -> None:
    run = fleet.response.json()["run"]
    assert (run["state"], run["step"], run["by"], run["reason"]) == (state, step, by, reason)
    assert ", ".join(c["title"] for c in run["can"]) == title


@then(parsers.parse('the newest run is "{state}" at "{step}", and may be asked "{title}"'))
def newest_run(fleet: SimpleNamespace, state: str, step: str, title: str) -> None:
    run = fleet.response.json()["operations"][0]
    assert (run["state"], run["step"], [c["title"] for c in run["can"]]) == (state, step, [title]), run


@then("2 runs are listed, the older one with nothing to ask")
def two_runs(fleet: SimpleNamespace) -> None:
    newest, older = fleet.response.json()["operations"]
    assert newest["since"] > older["since"] and older["can"] == [] and older["retry"] is None


@then(parsers.re(r'the run of "(?P<name>[^"]*)" ended "(?P<state>[^"]*)" at "(?P<step>[^"]*)", at (?P<ended>[^,]*), because "(?P<why>[^"]*)"'))
def run_of_ended(fleet: SimpleNamespace, name: str, state: str, step: str, ended: str, why: str) -> None:
    run = next(o for o in fleet.response.json()["operations"] if o["action"] == f"fleet-run.{name}")
    assert (run["state"], run["step"], run["ended_at"], run["why"], run["journal"]) == (
        state, step, ended, why, "https://gh/runs/501")
