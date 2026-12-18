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

    def load(self) -> dict[str, Any] | None:
        return json.loads(json.dumps(self.documents[-1])) if self.documents else None

    def append(self, document: dict[str, Any]) -> None:
        self.documents.append(json.loads(json.dumps(document)))
        self.events.append("journal")


class GitHub:
    def __init__(self, events: list[str]) -> None:
        self.events = events
        self.runs_: dict[int, dict[str, Any]] = {}
        self.dispatched: list[tuple[str, str, str, dict[str, str]]] = []
        self.refuse_next = False

    def default_branch(self, repository: str) -> str:
        return "main"

    def runs(self, repository: str, file: str) -> list[dict[str, Any]]:
        return [dict(r) for r in self.runs_.values() if r["file"] == file]

    def dispatch(self, repository: str, file: str, ref: str, inputs: dict[str, str]) -> None:
        if self.refuse_next:
            self.refuse_next = False
            raise RuntimeError("GitHub said 422")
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
                            engine=SimpleNamespace(settings=SimpleNamespace(states=[STATE]), clones=clones),
                            now=0.0, said=[], file={"version": 1, "runs": {}}, runner=None, response=None)
    return world


def _commit(fleet: SimpleNamespace) -> None:
    (fleet.clone / "fleet-runs.json").write_text(json.dumps(fleet.file))
    _git(fleet.clone, "add", "-A")
    _git(fleet.clone, "commit", "-q", "--allow-empty", "-m", "x")


def _runner(fleet: SimpleNamespace) -> fleetruns.FleetRuns:
    fleet.runner = fleetruns.FleetRuns(fleet.engine, fleet.github, fleet.ledger, app=APP, site=SITE,
                                       log=fleet.lines.append, clock=lambda: fleet.now)
    fleet.runner.start()
    return fleet.runner


@given(parsers.parse('release-state declares the fleet run "{name}" of "{workflow}" at "{at}", late after {late:d} minutes'))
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
    fleet.github.refuse_next = True


@when(parsers.parse("the fleet runner looks at {moment}"))
def looks(fleet: SimpleNamespace, moment: str) -> None:
    fleet.now = _at(moment)
    fleet.said += fleet.runner.tick()


@when("the engine restarts")
def restarts(fleet: SimpleNamespace) -> None:
    _runner(fleet)


def _client(fleet: SimpleNamespace) -> TestClient:
    return TestClient(create_app(fleet.engine, None, None, None, site=SITE, key=b"k" * 32, clock=lambda: fleet.now,
                                 fleet_runs=fleet.runner))


def _headers(email: str, origin: str = SITE) -> dict[str, str]:
    return {"x-forwarded-email": email, "x-forwarded-groups": "convergence", "origin": origin}


@when(parsers.parse('"{email}" opens the fleet runs page at {moment}'))
def opens(fleet: SimpleNamespace, email: str, moment: str) -> None:
    fleet.now = _at(moment)
    fleet.response = _client(fleet).get("/fleet-runs", headers=_headers(email))


@when(parsers.parse('"{email}" presses Run {name} now at {moment}'))
def presses(fleet: SimpleNamespace, email: str, name: str, moment: str, origin: str = SITE) -> None:
    import hashlib
    import hmac
    fleet.now = _at(moment)
    token = hmac.new(b"k" * 32, "\n".join(["fleet-run", email, name]).encode(), hashlib.sha256).hexdigest()
    fleet.response = _client(fleet).post(f"/fleet-runs/{name}/run", data={"token": token},
                                         headers=_headers(email, origin), follow_redirects=False)


@when(parsers.parse('"{email}" presses Run {name} now at {moment}, from another site'))
def presses_elsewhere(fleet: SimpleNamespace, email: str, name: str, moment: str) -> None:
    presses(fleet, email, name, moment, origin="https://elsewhere.example")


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


@then(parsers.parse('the page shows "{one}" and "{two}"'))
def page_shows(fleet: SimpleNamespace, one: str, two: str) -> None:
    assert fleet.response.status_code == 200 and one in fleet.response.text and two in fleet.response.text


@then(parsers.parse('it has a "{label}" button'))
def has_button(fleet: SimpleNamespace, label: str) -> None:
    assert f"<button>{label}</button>" in fleet.response.text


@then(parsers.parse('the press is refused, saying "{text}"'))
def refused(fleet: SimpleNamespace, text: str) -> None:
    assert fleet.response.status_code == 409 and text in fleet.response.text


@then(parsers.parse("the press is refused with {status:d}"))
def refused_status(fleet: SimpleNamespace, status: int) -> None:
    assert fleet.response.status_code == status
