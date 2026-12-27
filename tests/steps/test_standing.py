"""How each repository stands (standing.py), as the console is told it at /console/repositories."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from pytest_bdd import given, parsers, scenarios, then, when

from convergence.page import create_app
from convergence.standing import Standing

scenarios("../features/standing.feature")

WORKFLOW = "Sustenaut/release-controlplane/.github/workflows/fleet-nightly.yml"
RUNS = "/repos/Sustenaut/release-controlplane/actions"


class GitHub:
    """The nightly's runs, newest first, their jobs, and the open pull requests."""

    def __init__(self) -> None:
        self.runs: list[dict[str, Any]] = []
        self.jobs: dict[int, list[dict[str, Any]]] = {}
        self.pulls: list[dict[str, Any]] = []
        self.asked: list[str] = []
        self.silent, self.more, self.incomplete = "", 0, False

    def get(self, path: str) -> Any:
        self.asked.append(path)
        if self.silent and path.startswith(self.silent):
            raise RuntimeError("GitHub said 502")
        url = urlsplit(path)
        query = parse_qs(url.query)
        if url.path == f"{RUNS}/workflows/fleet-nightly.yml/runs":
            return {"workflow_runs": self.runs}
        if url.path == "/search/issues":
            return {"items": self.pulls, "total_count": len(self.pulls) + self.more, "incomplete_results": self.incomplete}
        assert url.path.startswith(f"{RUNS}/runs/") and url.path.endswith("/jobs"), path
        page = int(query["page"][0])
        return {"jobs": self.jobs[int(url.path.split("/")[-2])][(page - 1) * 100:page * 100]}


class Board:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self.read, self.silent = 0, False

    def tenant(self, name: str) -> Any:
        assert name == "release-sustenaut"
        return self

    def get_head(self, name: str) -> tuple[bytes, str]:
        assert name == "board"
        self.read += 1
        if self.silent:
            raise RuntimeError("storage said 503")
        return json.dumps({"repos": self.rows}).encode(), "a" * 64


@pytest.fixture
def world() -> SimpleNamespace:
    world = SimpleNamespace(github=GitHub(), board=Board(), declared={}, now=1_000_000.0, entries={}, told=None)
    engine = SimpleNamespace(settings=SimpleNamespace(states=["Sustenaut/release-state"]))
    world.standing = Standing(engine, SimpleNamespace(declared=lambda: world.declared), world.github.get,
                              world.board.tenant, log=lambda line: None, clock=lambda: world.now)
    state = SimpleNamespace(state={"owner": "Sustenaut", "repos": world.entries})
    repositories = SimpleNamespace(engine=engine, seen={"Sustenaut/release-state": state}, unread={}, get=None)
    jobs = SimpleNamespace(repositories=repositories, of=lambda slug, area: [])
    passed_on = SimpleNamespace(at_console=lambda bearer: SimpleNamespace(name="ann@sustenaut.eu", groups=("convergence",)))
    world.client = TestClient(create_app(engine, None, SimpleNamespace(asks={}, runs=None), passed_on,
                                         repository_jobs=jobs, standing=world.standing))
    return world


def _told(world: SimpleNamespace) -> dict[str, Any]:
    return world.client.get("/console/repositories").json()


def _of(world: SimpleNamespace, name: str) -> dict[str, Any]:
    return next(r for r in _told(world)["repositories"] if r["repository"] == f"Sustenaut/{name}")


def _rows(datatable: list[list[str]]) -> list[dict[str, str]]:
    return [dict(zip(datatable[0], row, strict=True)) for row in datatable[1:]]


def _job(name: str, status: str = "completed", conclusion: str = "success") -> dict[str, Any]:
    return {"name": name, "status": status, "conclusion": conclusion or None, "html_url": f"https://github.com/job/{name[-5:-1]}"}


@given(parsers.parse('state.json names "{one}" and "{other}"'))
def named(world: SimpleNamespace, one: str, other: str) -> None:
    world.entries.update({one: {"govern": True}, other: {"govern": True}})


@given(parsers.parse('the nightly pushes the branches "{one}" and "{other}"'))
def branches(world: SimpleNamespace, one: str, other: str) -> None:
    world.declared = {"nightly": {"workflow": WORKFLOW, "branches": [one, other]},
                      "wave": {"workflow": WORKFLOW.replace("fleet-nightly", "release-wave")}}


@given("no fleet run names its branches")
def no_branches(world: SimpleNamespace) -> None:
    del world.declared["nightly"]


@given(parsers.parse('the board grades "{name}" overall "{overall}"'))
def graded(world: SimpleNamespace, name: str, overall: str, datatable: list[list[str]]) -> None:
    grades = {}
    for row in _rows(datatable):
        steps = [step.split(" ", 1) for step in row["steps"].split("; ") if step]
        grades[row["subject"]] = {"letter": row["letter"], "start": {"text": row["start"], "letter": "A"},
                                  "steps": [{"delta": int(delta), "text": text} for delta, text in steps]}
    world.board.rows.append({"repo": f"Sustenaut/{name}", "overall": overall, "grades": grades})


@given(parsers.re(r'(?:then )?the nightly\'s run (?P<run>\d+) is "(?P<status>\w+)", with these jobs'))
def nightly(world: SimpleNamespace, run: str, status: str, datatable: list[list[str]]) -> None:
    _run(world, int(run), "nightly (all)", status, datatable)


@given(parsers.parse('then the run {run:d}, titled "{title}", is "{status}", with these jobs'))
def other_pass(world: SimpleNamespace, run: int, title: str, status: str, datatable: list[list[str]]) -> None:
    _run(world, run, title, status, datatable)


def _run(world: SimpleNamespace, run: int, title: str, status: str, datatable: list[list[str]]) -> None:
    world.github.runs.insert(0, {"id": run, "run_attempt": 1, "status": status, "display_title": title})
    world.github.jobs[run] = [_job(r["job"], r["status"], r["conclusion"]) for r in _rows(datatable)]


@given(parsers.parse('the nightly\'s run {run:d} is "completed", with {others:d} other jobs before that of "{name}"'))
def long_nightly(world: SimpleNamespace, run: int, others: int, name: str) -> None:
    world.github.runs = [{"id": run, "run_attempt": 1, "status": "completed", "display_title": "nightly (all)"}]
    world.github.jobs[run] = [*(_job(f"plan {n}") for n in range(others)), _job(f"update (Sustenaut/{name})")]


@given("these pull requests are open")
def pulls(world: SimpleNamespace, datatable: list[list[str]]) -> None:
    world.github.pulls = [
        {"number": int(r["number"]), "title": r["title"], "html_url": f"https://github.com/pull/{r['number']}",
         "repository_url": f"https://api.github.example/repos/Sustenaut/{r['repository']}", "user": {"type": r["by"]}}
        for r in _rows(datatable)]


@given("GitHub says there are 101 pull requests")
def more(world: SimpleNamespace) -> None:
    world.github.more = 100


@given("GitHub says its search is incomplete")
def incomplete(world: SimpleNamespace) -> None:
    world.github.incomplete = True


@when("the console asks before the engine has looked")
def asks(world: SimpleNamespace) -> None:
    world.told = _told(world)


@when("the engine looks")
def looks(world: SimpleNamespace) -> None:
    world.standing.tick()


@when(parsers.re(r"the engine looks (?P<minutes>\d+) minutes? later"))
def looks_later(world: SimpleNamespace, minutes: str) -> None:
    world.now += int(minutes) * 60
    world.standing.tick()


@when(parsers.parse('the nightly\'s run {run:d} is run again, and does "{name}"'))
def again(world: SimpleNamespace, run: int, name: str) -> None:
    next(r for r in world.github.runs if r["id"] == run)["run_attempt"] = 2
    world.github.jobs[run] = [_job(f"update (Sustenaut/{name})")]


@when(parsers.re(r"(?P<source>the board|the nightly's runs|the search) can't be read"))
def silent(world: SimpleNamespace, source: str) -> None:
    world.board.silent = source == "the board"
    world.github.silent = {"the nightly's runs": RUNS, "the search": "/search"}.get(source, "")


@when("everything can be read")
def heard(world: SimpleNamespace) -> None:
    world.board.silent, world.github.silent = False, ""


@then(parsers.parse('the console is told these grades of "{name}", overall "{overall}"'))
def told_grades(world: SimpleNamespace, name: str, overall: str, datatable: list[list[str]]) -> None:
    found = _of(world, name)["grades"]
    assert found.pop("overall") == overall
    assert [{"subject": subject, "letter": g["letter"], "start": g["start"],
             "took": "; ".join(f"{t['off']} {t['text']}" for t in g["took"])} for subject, g in found.items()] == _rows(datatable)


@then(parsers.parse('"{name}" has no grades'))
def no_grades(world: SimpleNamespace, name: str) -> None:
    assert _of(world, name)["grades"] is None


@then(parsers.re(r"the board was read (?P<times>\d+) times?"))
def board_read(world: SimpleNamespace, times: str) -> None:
    assert world.board.read == int(times)


@then(parsers.re(r'the nightly of "(?P<name>\w+)" is "(?P<state>\w*)", at (?P<where>its|no) job'))
def job_state(world: SimpleNamespace, name: str, state: str, where: str) -> None:
    found = _of(world, name)["nightly"]
    assert (found["state"], found["url"]) == (state, f"https://github.com/job/{name}" if where == "its" else "")


@then(parsers.re(r"(?P<what>the jobs of a run|the nightly's runs) were read (?P<times>\d+) times?"))
def runs_read(world: SimpleNamespace, what: str, times: str) -> None:
    mark = "/jobs?" if what == "the jobs of a run" else "/runs?"
    assert sum(mark in path for path in world.github.asked) == int(times)


@then(parsers.re(r'the nightly has the pull requests "(?P<which>[^"]*)" open in "(?P<name>\w+)"'))
def open_pulls(world: SimpleNamespace, which: str, name: str) -> None:
    found = _of(world, name)["nightly"]["pulls"]
    assert ", ".join(f"{p['number']} {p['title']}" for p in found) == which
    assert all(p["url"] == f"https://github.com/pull/{p['number']}" for p in found)


@then(parsers.parse('GitHub was asked for "{what}"'))
def searched(world: SimpleNamespace, what: str) -> None:
    assert what in [parse_qs(urlsplit(path).query).get("q", [""])[0] for path in world.github.asked]


@then("GitHub was asked nothing")
def asked_nothing(world: SimpleNamespace) -> None:
    assert world.github.asked == []


@then(parsers.parse('"{name}" still has its grades, its failed job and its pull request'))
def still(world: SimpleNamespace, name: str) -> None:
    found = _of(world, name)
    assert found["grades"]["overall"] == "C"
    assert found["nightly"]["state"] == "failed" and len(found["nightly"]["pulls"]) == 1


@then("nothing is said to be wrong")
def nothing_wrong(world: SimpleNamespace) -> None:
    assert _told(world)["problem"] == ""


@then(parsers.re(r'it is said that "(?P<what>.*)"$'))
def said(world: SimpleNamespace, what: str) -> None:
    assert (world.told or _told(world))["problem"] == what
