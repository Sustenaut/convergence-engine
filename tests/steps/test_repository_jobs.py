"""Steps for the jobs of repositories (repository-jobs.feature), their packages (packages.feature) and
their settings (repository-settings.feature):
GitHub's REST answers and the dispatches faked, the journal in memory, the pub* packages' own hooks
asked."""

from __future__ import annotations

import base64
import hashlib
import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pubrules import wheel
from pytest_bdd import given, parsers, scenarios, then, when

from convergence.dispatches import epoch
from convergence.fleetruns import FleetRuns
from convergence.page import create_app
from convergence.repojobs import RepositoryJobs
from convergence.repositories import Repositories

scenarios("repository-jobs.feature", "packages.feature", "repository-settings.feature", "going-back.feature", "deploy-times.feature")

APP = "sustenaut-convergence"
OWNER = "Sustenaut"
NOW = "2026-12-26T21:00:00Z"
WHO = "person@example.org"
DEPLOYS = ("on: {{ workflow_dispatch: {{ inputs: {inputs} }} }}\njobs:\n  deploy:\n"
           "    uses: Sustenaut/pubdeploy/.github/workflows/{workflow}@" + "0" * 40 + " # v1.0.0\n"
           "    with:\n      deploys: k8s {unit}\n")
STAGES = "on: {{ workflow_dispatch: {{ inputs: {{ stage: {{ type: choice, options: [{stages}] }} }} }} }}\njobs: {{}}\n"


class GitHub:
    """GitHub's REST API as repositories.py asks it, and the dispatches as dispatches.py does."""

    def __init__(self) -> None:
        self.repositories: dict[str, SimpleNamespace] = {}
        self.asked: list[str] = []
        self.silent, self.refused, self.no_dispatch = False, "", False
        self.dispatched: list[tuple[str, str, str, dict[str, str]]] = []
        self.runs_: list[dict[str, Any]] = []
        # Each commit on state.json, newest first: its title, the file, and which of them its parents are.
        self.history: list[tuple[str, str, list[int]]] = []

    def add(self, name: str, config: str, workflows: dict[str, str], releases: list[str]) -> None:
        self.repositories[f"{OWNER}/{name}"] = SimpleNamespace(
            config=config, workflows=workflows, history=[], records=[], attempts={}, trees={}, variables={}, files={}, tags=[], published=[], truncated=False, archived=False, private=False, pushed=NOW, commit="c" * 8, subject="Start",
            releases=[{"tag_name": f"v{v}", "draft": False, "prerelease": False} for v in releases])

    def files(self, slug: str) -> dict[str, str]:
        found = self.repositories[slug]
        files = {f".github/workflows/{name}": text for name, text in found.workflows.items()}
        return files | ({"pubrules.json": found.config} if found.config else {}) | {"README.md": "# It"} | found.files

    def get(self, path: str) -> Any:
        self.asked.append(path)
        if self.silent or (self.refused and path.startswith(f"/repos/{self.refused}/")):
            raise RuntimeError("GitHub said 502")
        if path.startswith("/installation/repositories"):
            page = int(path.rpartition("=")[2])
            some = [{"full_name": slug, "default_branch": "main", "pushed_at": r.pushed, "archived": r.archived,
                     "private": r.private}
                    for slug, r in self.repositories.items()]
            return {"repositories": some[(page - 1) * 100:page * 100]}
        _, _, owner, name, rest = path.split("/", 4)
        slug = f"{owner}/{name}"
        found = self.repositories[slug]
        blobs = {hashlib.sha1(text.encode()).hexdigest(): text for text in self.files(slug).values()}
        if rest.startswith("actions/variables/"):
            value = found.variables.get(rest.rpartition("/")[2])
            return {"value": value} if value else None
        if (answer := _of_deploys(found, rest)) is not None or "/attempts/" in rest:
            return answer
        if rest == "commits/main":
            return {"sha": found.commit, "commit": {"message": _message(found.subject)}}
        if rest.startswith("git/trees/"):
            return {"truncated": found.truncated, "tree": [{"path": ".github", "type": "tree", "sha": "t"},
                             *({"path": p, "type": "blob", "sha": hashlib.sha1(text.encode()).hexdigest()}
                               for p, text in self.files(slug).items())]}
        if rest.startswith("git/blobs/"):
            return {"content": base64.b64encode(blobs[rest.rpartition("/")[2]].encode()).decode()}
        if rest.startswith("releases/tags/"):
            return next((r for r in found.releases if r["tag_name"] == rest.rpartition("/")[2]), None)
        if rest.startswith("tags?per_page=100&page="):
            page = int(rest.rpartition("=")[2])
            return [{"name": tag} for tag in found.tags[(page - 1) * 100:page * 100]]
        if rest.startswith("actions/workflows/wheel.yml/runs?event=release&branch="):
            return {"workflow_runs": [run for run in found.published if f"&branch={run['head_branch']}&" in rest][:1]}
        if rest.startswith("commits?path=state.json&"):
            return [{"sha": f"s{n}", "html_url": f"https://github.com/{slug}/commit/s{n}",
                     "parents": [{"sha": f"s{p}"} for p in parents],
                     "commit": {"message": f"{title}\n\nWhy.", "committer": {"date": NOW}}}
                    for n, (title, _, parents) in enumerate(self.history)]
        if rest.startswith("contents/state.json?ref=s"):
            text = self.history[int(rest.rpartition("=s")[2])][1]
            return {"content": base64.b64encode(text.encode()).decode()} if text else None
        assert rest == "releases?per_page=30", path
        return found.releases[::-1]

    def runs(self, repository: str, file: str) -> list[dict[str, Any]]:
        return self.runs_

    def default_branch(self, repository: str) -> str:
        return "main"

    def dispatch(self, repository: str, file: str, ref: str, inputs: dict[str, str]) -> None:
        if self.no_dispatch:
            self.no_dispatch = False
            raise RuntimeError("GitHub said 422")
        self.dispatched.append((repository, file, ref, inputs))


def _message(subject: str) -> str:
    """A commit's message; one called "#48 Title" is GitHub's own of a merge."""
    number, _, title = subject.partition(" ")
    return f"Merge pull request {number} from {OWNER}/a-branch\n\n{title}" if number.startswith("#") else f"{subject}\n\nWhy."


def _of_deploys(found: SimpleNamespace, rest: str) -> Any:
    """GitHub's answers about what was deployed: `history` is main's commits and their first lines, newest
    first, each a merge of the one before; `records` the deployments with their state."""
    path, _, query = rest.partition("?")
    shas = [sha for sha, _ in found.history]
    if path == "deployments":
        return [r for r in found.records
                if query.startswith(f"environment=main&task={r['task'].replace(':', '%3A')}&")][:int(query.rpartition("=")[2])]
    if path.startswith("deployments/"):
        record = next(r for r in found.records if str(r["id"]) == path.split("/")[1])
        began, ended = record.get("times") or (record["created_at"],) * 2
        return [*([{"id": 1, "state": "in_progress", "created_at": began}] if began else []),
                *([{"id": 2, "state": record["state"], "created_at": ended}] if record["state"] != "in_progress" else [])]
    if path.startswith("actions/runs/") and "/attempts/" in path:
        return found.attempts.get(path.removeprefix("actions/runs/").replace("/attempts/", "."))
    if path.startswith("commits/") and path.rpartition("/")[2] in shas:
        return {"sha": path.rpartition("/")[2], "commit": {"message": _message(dict(found.history)[path.rpartition("/")[2]])}}
    if path == "contents":
        return [{"name": "k8s", "sha": found.trees.get(query.removeprefix("ref="), "t0")}]
    if path.startswith("compare/"):
        old, new = path.removeprefix("compare/").split("...")
        ahead = shas.index(old) - shas.index(new)
        listed = [{"sha": sha, "parents": [{"sha": shas[n + 1]}]} for n, sha in enumerate(shas[:shas.index(old)])][:250]
        return {"status": "ahead" if ahead > 0 else "behind" if ahead < 0 else "identical", "ahead_by": ahead, "commits": listed}
    return None


class Ledger:
    def __init__(self) -> None:
        self.documents: list[str] = []

    def load(self) -> dict[str, Any] | None:
        return json.loads(self.documents[-1]) if self.documents else None

    def append(self, document: dict[str, Any]) -> None:
        self.documents.append(json.dumps(document))


@pytest.fixture
def world(tmp_path: Path) -> SimpleNamespace:
    engine = SimpleNamespace(settings=SimpleNamespace(states=[f"{OWNER}/release-state"]),
                             clones=SimpleNamespace(path=lambda slug: tmp_path))
    world = SimpleNamespace(github=GitHub(), ledger=Ledger(), engine=engine, state=tmp_path / "state.json",
                            named={}, lines=[], now=epoch(NOW), jobs={}, problem="", response=None, run="", fleet_runs=None, starts=[], of=())
    world.repositories = Repositories(engine, world.github.get, log=world.lines.append, clock=lambda: world.now)
    _start(world)
    return world


def _start(world: SimpleNamespace) -> None:
    world.runner = RepositoryJobs(world.repositories, world.github, world.ledger, app=APP, log=world.lines.append,
                                  clock=lambda: world.now)
    world.runner.start()


def _name(world: SimpleNamespace, name: str, *, govern: bool = False) -> None:
    world.named[name] = {"govern": govern}
    world.state.write_text(json.dumps({"owner": OWNER, "repos": world.named}))


def _of(world: SimpleNamespace, name: str) -> SimpleNamespace:
    """The repository, as someone just pushed to it."""
    found = world.github.repositories[f"{OWNER}/{name}"]
    found.pushed, found.commit = "2026-12-26T21:01:00Z", "d" * 8
    return found


def _asks(world: SimpleNamespace, method: str, path: str, **sent: Any) -> Any:
    passed_on = SimpleNamespace(at_console=lambda bearer: SimpleNamespace(name=WHO, groups=("convergence",)))
    if world.of != (world.runner, world.fleet_runs):
        world.of = (world.runner, world.fleet_runs)
        world.client = TestClient(create_app(world.engine, None, SimpleNamespace(asks={}, runs=None), passed_on,
                                             clock=lambda: world.now, repository_jobs=world.runner,
                                             fleet_runs=world.fleet_runs))
    world.response = world.client.request(method, path if path.startswith("/console") else f"/console/jobs{path}", **sent)
    return world.response.json()


# --- What there is


@given('state.json names "shop", "tool" and "data"')
def named(world: SimpleNamespace) -> None:
    for name in ("shop", "tool", "data"):
        _name(world, name)


@given(parsers.parse('"{name}" deploys its unit "{unit}" by deploy.yml, at commit "{commit}" "{subject}"'))
def deploys(world: SimpleNamespace, name: str, unit: str, commit: str, subject: str) -> None:
    world.github.add(name, json.dumps({"deploy": {"version": 2, "namespace": unit}}),
                     {"deploy.yml": DEPLOYS.format(inputs="{}", workflow="k8s-deploy.yml", unit=unit)}, [])
    moves(world, name, commit, subject)
    world.github.repositories[f"{OWNER}/{name}"].pushed = NOW


@given(parsers.parse('"{name}" publishes its wheel, and has released "{versions}"'))
def publishes(world: SimpleNamespace, name: str, versions: str) -> None:
    world.github.add(name, json.dumps({"kind": "python"}), {"wheel.yml": wheel.render({"pypi": True}, [])},
                     versions.split(", "))


@given(parsers.parse('"{name}" is named too, publishes its wheel, and has released "{versions}"'))
def another(world: SimpleNamespace, name: str, versions: str) -> None:
    _name(world, name)
    publishes(world, name, versions)


@given(parsers.parse('"{name}" declares its own job "{job}", with the stages "{stages}"'))
def declares(world: SimpleNamespace, name: str, job: str, stages: str) -> None:
    world.github.add(name, json.dumps({"jobs": {job: {
        "workflow": f".github/workflows/{job}.yml", "title": f"Run the {job}", "help": "Fetches what is new.",
        "care": "changes", "inputs": {"stage": {"values": "options", "label": "First stage"}}}}}),
        {f"{job}.yml": STAGES.format(stages=stages)}, [])


@given(parsers.parse('"{name}" deploys released versions to its unit "{unit}" by deploy-live.yml'))
def deploys_live(world: SimpleNamespace, name: str, unit: str) -> None:
    found = _of(world, name)
    found.config = json.dumps({"deploy": {"version": 2, "namespace": unit, "from": "release"}})
    found.workflows["deploy-live.yml"] = DEPLOYS.format(
        inputs="{ version: { type: string, required: true } }", workflow="k8s-deploy-release.yml", unit=unit)


@given(parsers.parse('"{name}" has released nothing'))
def none_released(world: SimpleNamespace, name: str) -> None:
    _of(world, name).releases = []


@given(parsers.parse('"{name}" has only a draft and a tag of its own'))
def draft(world: SimpleNamespace, name: str) -> None:
    _of(world, name).releases = [{"tag_name": "v2.0.0", "draft": True}, {"tag_name": "nightly", "draft": False}]


@given(parsers.parse('"{name}" has no wheel workflow on main'))
def no_workflow(world: SimpleNamespace, name: str) -> None:
    _of(world, name).workflows = {}


@given(parsers.parse('"{name}" is archived'))
@when(parsers.parse('"{name}" is archived'))
def archived(world: SimpleNamespace, name: str) -> None:
    _of(world, name).archived = True


@given(parsers.parse('"{name}" is in state.json no more'))
def unnamed(world: SimpleNamespace, name: str) -> None:
    del world.named[name]
    _name(world, "shop")


@given(parsers.parse('"{name}" has no pubrules.json'))
def no_config(world: SimpleNamespace, name: str) -> None:
    _of(world, name).config = ""


@given(parsers.parse("the pubrules.json of \"{name}\" is now '{settings}'"))
def settings(world: SimpleNamespace, name: str, settings: str) -> None:
    found = _of(world, name)
    found.config = settings
    found.workflows = {} if settings.startswith("{") else found.workflows


@given("state.json is not there yet")
def no_state(world: SimpleNamespace) -> None:
    world.state.unlink()


@given("state.json holds {}")
def empty_state(world: SimpleNamespace) -> None:
    world.state.write_text("{}")


@given("a request is reading what was seen")
def reading(world: SimpleNamespace) -> None:
    seen, unread = world.repositories.seen, world.repositories.unread
    world.reading = [(seen, dict(seen)), (unread, dict(unread))]


@then("the request still reads what it began with")
def still_reads(world: SimpleNamespace) -> None:
    for now, began in world.reading:
        assert now == began


@given(parsers.parse('a package declares a job of "{name}" that takes the permission "{permission}"'))
def unknown_permission(world: SimpleNamespace, name: str, permission: str) -> None:
    seen = world.repositories.seen[f"{OWNER}/{name}"]
    seen.jobs.append({**seen.jobs[0], "id": "end-world", "permission": permission})


@given(parsers.parse('"{name}" moves to commit "{commit}" "{subject}"'))
def moves(world: SimpleNamespace, name: str, commit: str, subject: str) -> None:
    found = _of(world, name)
    found.commit, found.subject = commit, subject


@given("an hour passed since anyone pushed")
@when("an hour passed since anyone pushed")
def hour(world: SimpleNamespace) -> None:
    world.now += 3700
    world.github.asked.clear()


@given(parsers.parse('GitHub refuses "{name}"'))
def refuses(world: SimpleNamespace, name: str) -> None:
    world.github.refused = f"{OWNER}/{name}"


@when("GitHub refuses nothing any more")
def refuses_none(world: SimpleNamespace) -> None:
    world.github.refused = ""


@given("GitHub answers nothing")
@when("GitHub answers nothing")
def silent(world: SimpleNamespace) -> None:
    world.github.silent = True


@given("GitHub answers again")
def answers(world: SimpleNamespace) -> None:
    world.github.silent = False


@given("GitHub refuses the dispatch")
def no_dispatch(world: SimpleNamespace) -> None:
    world.github.no_dispatch = True


@given(parsers.parse("the App sees {count:d} more repositories"))
def many(world: SimpleNamespace, count: int) -> None:
    for n in range(count):
        world.github.add(f"more-{n}", "", {}, [])
    world.github.asked.clear()


@given("the engine has looked at the repositories")
@when("the engine looks again")
def looks(world: SimpleNamespace) -> None:
    world.repositories.tick()


@when("the console lists the jobs of repositories")
def lists(world: SimpleNamespace) -> None:
    read = _asks(world, "GET", "")
    world.jobs, world.problem = {job["id"]: job for job in read["jobs"]}, read["problem"]


@then(parsers.parse('they are "{names}"'))
@then(parsers.re(r'they are "(?P<names>)"'))
def they_are(world: SimpleNamespace, names: str) -> None:
    assert ", ".join(world.jobs) == names


@then(parsers.parse('"{job}" asks "{names}"'))
def asks(world: SimpleNamespace, job: str, names: str) -> None:
    assert ", ".join(ask["name"] for ask in world.jobs[job]["asks"]) == names


def _offered(job: dict[str, Any], field: str, of: str | None = None) -> str:
    options = next(ask["options"] for ask in job["asks"] if ask["name"] == field)
    return ", ".join(o["label"] for o in options if of is None or o["of"] == {"repository": of})


@then(parsers.parse('"{job}" offers "{labels}" for "{field}"'))
def offers(world: SimpleNamespace, job: str, labels: str, field: str) -> None:
    world.job = world.jobs[job]
    assert _offered(world.job, field) == labels


@then(parsers.parse('of "{repository}" it offers "{labels}" for "{field}"'))
def offers_of(world: SimpleNamespace, repository: str, labels: str, field: str) -> None:
    assert _offered(world.job, field, repository) == labels


@then("nothing is said to be wrong")
def nothing_wrong(world: SimpleNamespace) -> None:
    assert world.problem == ""


@then(parsers.parse('it is said that "{words}"'))
def said(world: SimpleNamespace, words: str) -> None:
    assert words in world.problem


@then(parsers.parse("GitHub was asked {count:d} time"))
def asked_times(world: SimpleNamespace, count: int) -> None:
    assert len(world.github.asked) == count, world.github.asked


@then(parsers.parse("GitHub was asked for {count:d} pages of repositories"))
def pages(world: SimpleNamespace, count: int) -> None:
    assert sum(path.startswith("/installation/") for path in world.github.asked) == count


@then("no workflow was read twice")
def read_once(world: SimpleNamespace) -> None:
    assert max(Counter(path for path in world.github.asked if "/git/blobs/" in path).values()) == 1


# --- A start, and its run


@when(parsers.parse('the console starts "{job}" with "{values}"'))
def starts(world: SimpleNamespace, job: str, values: str) -> None:
    given_values = dict(pair.split("=", 1) for pair in values.split(", "))
    _begun(world, _asks(world, "POST", f"/{job}/start", json={"values": given_values}))


def _begun(world: SimpleNamespace, answer: dict[str, Any]) -> None:
    if world.response.status_code == 200:
        world.run = answer["run"]["id"]


@when(parsers.parse('the console asks that run "{do}"'))
def asks_run(world: SimpleNamespace, do: str) -> None:
    world.now += 60
    _begun(world, _asks(world, "POST", f"/runs/{world.run}/{do}"))


@when("the engine restarts")
def restarts(world: SimpleNamespace) -> None:
    _start(world)


@when("the engine follows its runs")
def follows(world: SimpleNamespace) -> None:
    world.now += 30
    world.runner.tick()


@when(parsers.re(r'GitHub\'s run of it (?P<how>is|ended) "(?P<state>[^"]*)"'))
def github_run(world: SimpleNamespace, how: str, state: str) -> None:
    ended = how == "ended"
    world.github.runs_ = [{"id": 7, "status": "completed" if ended else state, "conclusion": state if ended else "",
                           "created_at": NOW, "event": "workflow_dispatch", "actor": f"{APP}[bot]",
                           "url": "https://github.com/Sustenaut/tool/actions/runs/7"}]
    follows(world)


@then(parsers.parse('the run is "{title}", "{state}": "{step}"'))
def run_is(world: SimpleNamespace, title: str, state: str, step: str) -> None:
    run = _asks(world, "GET", f"/runs/{world.run}")["run"]
    assert (run["title"], run["state"], run["step"]) == (title, state, step), run
    assert run["by"] == WHO


@then(parsers.parse('it is of the area "{area}", and takes "{permission}"'))
def run_of_area(world: SimpleNamespace, area: str, permission: str) -> None:
    run = _asks(world, "GET", f"/runs/{world.run}")["run"]
    assert (run["area"], run["permission"]) == (area, permission)


@then("its journal is GitHub's page of the run")
def run_journal(world: SimpleNamespace) -> None:
    assert _asks(world, "GET", f"/runs/{world.run}")["run"]["journal"].endswith("/actions/runs/7")


@then(parsers.parse('GitHub started "{file}" of "{repository}" on "{ref}" with \'{inputs}\''))
def started(world: SimpleNamespace, file: str, repository: str, ref: str, inputs: str) -> None:
    assert world.github.dispatched == [(repository, file, ref, json.loads(inputs))]


@then("GitHub started nothing")
def started_nothing(world: SimpleNamespace) -> None:
    assert world.github.dispatched == []


@then(parsers.parse('it is refused: "{why}"'))
def refused(world: SimpleNamespace, why: str) -> None:
    assert world.response.status_code == 409 and world.response.json()["refused"] == why, world.response.text


@then(parsers.parse("the journal was written {count:d} times"))
def written(world: SimpleNamespace, count: int) -> None:
    assert len(world.ledger.documents) == count


# --- Going back


BACK = "{ commit: { type: string, default: '' }, end_hold: { type: boolean, default: false } }"


@given(parsers.parse('"{name}" can go back, and merged these, newest first'))
def can_go_back(world: SimpleNamespace, name: str, datatable: list[list[str]]) -> None:
    found = _of(world, name)
    text = DEPLOYS.format(inputs=BACK, workflow="k8s-deploy.yml", unit=name)
    found.workflows["deploy.yml"] = f"{text}      commit: ${{{{ inputs.commit }}}}\n      end-hold: ${{{{ inputs.end_hold || false }}}}\n"
    found.history = [(commit, subject) for commit, subject in datatable]
    found.commit, found.subject = found.history[0]


@given(parsers.parse('the workflow of "{name}" can be told an image'))
def takes_an_image(world: SimpleNamespace, name: str) -> None:
    found = _of(world, name)
    found.workflows["deploy.yml"] = found.workflows["deploy.yml"].replace("{ commit:", "{ digest: { type: string, default: '' }, commit:", 1)


@given(parsers.parse('"{name}" deploys a second unit "{unit}"'))
def second_unit(world: SimpleNamespace, name: str, unit: str) -> None:
    found = _of(world, name)
    found.workflows["deploy.yml"] = found.workflows["deploy.yml"].replace(f"deploys: k8s {name}", f"deploys: |\n        k8s {name}\n        k8s {unit}")


@given(parsers.parse('"{name}" deploys a second unit "{unit}" while "{variable}" is on'))
def switched_unit(world: SimpleNamespace, name: str, unit: str, variable: str) -> None:
    second_unit(world, name, f"{unit} {variable}")


@given(parsers.re(r'the variable "(?P<variable>[A-Z_]+)" of "(?P<name>[^"]+)" is "(?P<value>[^"]*)"'))
def variable_is(world: SimpleNamespace, variable: str, name: str, value: str) -> None:
    _of(world, name).variables[variable] = value


@given(parsers.parse('"{name}" is a service of the state too'))
def named_too(world: SimpleNamespace, name: str) -> None:
    _name(world, name)


def _told(world: SimpleNamespace, name: str) -> list[dict[str, Any]]:
    return world.repositories.holds({"service": {"repository": f"{OWNER}/{name}", "unit": name}})


@then(parsers.re(r'a walk of "(?P<name>[^"]+)" tells of "(?P<need>[^"]+)" "(?P<state>[^"]+)", named "(?P<called>[^"]*)"'))
def tells(world: SimpleNamespace, name: str, need: str, state: str, called: str) -> None:
    assert _told(world, name) == [{"id": need, "type": "deploy.hold", "name": called, "grade": "manual", "state": state}]


@then(parsers.parse('a walk of "{name}" tells of nothing more'))
def tells_nothing(world: SimpleNamespace, name: str) -> None:
    assert _told(world, name) == []


@given(parsers.parse("the engine has open: {what}"))
@when(parsers.parse("the engine has open: {what}"))
def engine_has_open(world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, what: str) -> None:
    opened = [dict(zip(("kind", "id"), one.split())) for one in what.split(", ")]
    monkeypatch.setattr("convergence.page.busy.view", lambda *flows: {"open": opened})


@when(parsers.parse('the console asks about "{job}" with "{values}"'))
def asks_about(world: SimpleNamespace, job: str, values: str) -> None:
    given_values = dict(pair.split("=", 1) for pair in values.split(", "))
    answer = _asks(world, "POST", f"/{job}/question", json={"values": given_values})
    assert "question" in answer, answer
    world.asked = (job, {"values": given_values, "seen": answer["seen"]}, answer["question"])


@when("the person says yes")
def says_yes(world: SimpleNamespace) -> None:
    job, sent, _ = world.asked
    _begun(world, _asks(world, "POST", f"/{job}/start", json=sent))


@then(parsers.parse('it asks "{title}"'))
def it_asks(world: SimpleNamespace, title: str) -> None:
    assert world.asked[2]["title"] == title


@then(parsers.parse('it says "{words}"'))
def it_says(world: SimpleNamespace, words: str) -> None:
    assert words in " ".join(world.asked[2]["lines"])


@then(parsers.parse('it does not say "{words}"'))
def says_not(world: SimpleNamespace, words: str) -> None:
    assert words not in " ".join(world.asked[2]["lines"])


@given(parsers.parse('"{name}" merged {count:d} more'))
def merged_more(world: SimpleNamespace, name: str, count: int) -> None:
    found = _of(world, name)
    found.history = [(f"{n:07d}0", "More") for n in range(count, 0, -1)] + found.history
    found.commit, found.subject = found.history[0]


@given(parsers.parse('nobody takes "{name}" back to before "{commit}"'))
def no_further(world: SimpleNamespace, name: str, commit: str) -> None:
    found = _of(world, name)
    found.config = json.dumps({"deploy": {"version": 2, "namespace": name, "go_back": {"after": commit, "why": "Its data moved."}}})


@given(parsers.parse('the manifests of "{name}" changed at "{commit}"'))
def manifests(world: SimpleNamespace, name: str, commit: str) -> None:
    world.github.repositories[f"{OWNER}/{name}"].trees[commit] = f"t-{commit}"


@given(parsers.parse('"{name}" was deployed like this, oldest first'))
@when(parsers.parse('"{name}" was deployed like this, oldest first'))
def was_deployed(world: SimpleNamespace, name: str, datatable: list[list[str]]) -> None:
    records = world.github.repositories[f"{OWNER}/{name}"].records
    for commit, digest, state, says, *unit in datatable[1:]:
        said = {"hold": {"hold": True}, "hold this image": {"hold": True, "chosen": True}, "": {}}.get(says) if not says.startswith("ends") else {"ends": int(says.removeprefix("ends "))}
        number = len(records) + 1
        records.insert(0, {"id": number, "task": f"deploy:{unit[0] if unit else name}", "state": state,
                           "created_at": f"2026-12-26T21:{number:02d}:00Z", "payload": {"commit": commit, "digest": digest, **said}})


def _at(text: str) -> str:
    return f"2026-12-26T{text}:00Z" if text else ""


@given(parsers.parse('GitHub has these attempts of the runs of "{name}"'))
@when(parsers.parse('GitHub has these attempts of the runs of "{name}"'))
def attempts(world: SimpleNamespace, name: str, datatable: list[list[str]]) -> None:
    for which, started, ended in datatable[1:]:
        world.github.repositories[f"{OWNER}/{name}"].attempts[which] = {
            "run_started_at": _at(started), "updated_at": _at(ended or started), "status": "completed" if ended else "in_progress"}


@given(parsers.parse('these attempts deployed "{name}", oldest first'))
def attempts_deployed(world: SimpleNamespace, name: str, datatable: list[list[str]]) -> None:
    """One row a record: `by` is RUN.ATTEMPT, `began` when its job had its turn, `ended` its last status."""
    records = world.github.repositories[f"{OWNER}/{name}"].records
    for by, unit, says, began, ended, state in datatable[1:]:
        run, _, attempt = by.partition(".")
        made = {"run": int(run), "attempt": int(attempt)} if by else {}
        records.insert(0, {"id": len(records) + 1, "task": f"deploy:{unit}", "state": state, "created_at": _at(began or ended),
                           "times": (_at(began), _at(ended)), "payload": {"commit": "eeeeeeee", "digest": "e", **made, **({"hold": True} if says else {})}})


@given(parsers.parse('{count:d} more attempts deployed "{name}", a minute each'))
def many(world: SimpleNamespace, count: int, name: str) -> None:
    for n in range(count):
        began, ended = (f"{22 + m // 60}:{m % 60:02d}" for m in (n, n + 1))
        attempts_deployed(world, name, [[], [f"{100 + n}.1", name, "", began, ended, "success"]])
        attempts(world, name, [[], [f"{100 + n}.1", began, ended]])


@then(parsers.parse('the {kind} of "{name}" took "{said}"'))
def took(world: SimpleNamespace, kind: str, name: str, said: str) -> None:
    [listed] = _asks(world, "GET", "/console/services")["services"]
    of = _asks(world, "GET", f"/console/services/{OWNER}/{name}")["times"]
    assert listed["times"] == of
    shown = of[kind]
    longest = shown["longest"]
    words = [f"{shown['count']} counted", f"{shown['failed']} failed"]
    if longest:
        words += [f"median {shown['median'] / 60:g}", f"longest {longest['seconds'] / 60:g} at {longest['at'][11:16]}, {longest['waited'] / 60:g} of it waited"]
    assert "; ".join(words) == said


@then(parsers.parse('"{name}" has no times'))
def no_times(world: SimpleNamespace, name: str) -> None:
    assert _asks(world, "GET", f"/console/services/{OWNER}/{name}")["times"] is None


@when(parsers.parse('the newest deploy of "{name}" is now "{state}"'))
def deploy_is(world: SimpleNamespace, name: str, state: str) -> None:
    world.github.repositories[f"{OWNER}/{name}"].records[0]["state"] = state


@given(parsers.parse('"{name}" has a unit that was walked'))
@when(parsers.parse('"{name}" has a unit that was walked'))
def walked(world: SimpleNamespace, name: str) -> None:
    world.engine.status = SimpleNamespace(services={f"{OWNER}/{name}": SimpleNamespace(
        repository=f"{OWNER}/{name}", last=None, units=[name], failure="", tried_at="")}, problem="")


@then(parsers.parse("the service \"{name}\" says of what it runs '{said}'"))
def runs_what(world: SimpleNamespace, name: str, said: str) -> None:
    runs = _asks(world, "GET", f"/console/services/{OWNER}/{name}")["runs"]
    shown = runs and {key: value["commit"] + (f" {value['image']}" if value["image"] else "") if isinstance(value, dict) else value for key, value in runs.items()}
    assert shown == json.loads(said)


@then(parsers.re(r'the run says why: "(?P<why>[^"]*)"'))
def says_why(world: SimpleNamespace, why: str) -> None:
    assert _asks(world, "GET", f"/runs/{world.run}")["run"]["why"] == why


@when(parsers.parse("{hours:d} hours pass"))
def hours_pass(world: SimpleNamespace, hours: int) -> None:
    world.now += hours * 3600


# --- The packages


def _needing(name: str, needs: list[str]) -> str:
    return f'[project]\nname = "{name}"\ndependencies = {json.dumps(needs)}\n'


@given("these repositories release a package")
def releasing(world: SimpleNamespace, datatable: list[list[str]]) -> None:
    for repository, package, released, needs in datatable[1:]:
        _name(world, repository, govern=True)
        world.github.add(repository, "{}", {}, [released] if released else [])
        world.github.repositories[f"{OWNER}/{repository}"].files = {
            "release.json": json.dumps({"name": package, "package": f"pkg.{package}", "corpus": "corpus"}),
            "pyproject.toml": _needing(package, [needs] if needs else [])}


@given(parsers.parse('"{name}" needs "{other}" too'))
def needs_too(world: SimpleNamespace, name: str, other: str) -> None:
    _of(world, name).files["pyproject.toml"] = _needing(name, [other])


@given(parsers.parse('"{name}" has the change "{category}: {change}"'))
def changed(world: SimpleNamespace, name: str, category: str, change: str) -> None:
    files = _of(world, name).files
    files[f"corpus/publets/pkg.{name}/unreleased/{len(files)}.json"] = json.dumps(
        {"category": category, "change": change})


@given(parsers.parse('"{name}" is private'))
def private(world: SimpleNamespace, name: str) -> None:
    _of(world, name).private = True


@given(parsers.parse('"{name}" has no release.json'))
def no_release(world: SimpleNamespace, name: str) -> None:
    del _of(world, name).files["release.json"]


@given(parsers.parse('"{name}" has a {file} of "{text}"'))
def holds(world: SimpleNamespace, name: str, file: str, text: str) -> None:
    path = f"corpus/publets/pkg.{name}/unreleased/1.json" if file == "change row" else file
    _of(world, name).files[path] = text


@given(parsers.parse('"{name}" is not governed'))
def not_governed(world: SimpleNamespace, name: str) -> None:
    _name(world, name)


@given(parsers.parse('GitHub leaves files out of the tree of "{name}"'))
def truncated(world: SimpleNamespace, name: str) -> None:
    _of(world, name).truncated = True


@given(parsers.parse('"{name}" releases "{root}" by v, and "{crate}", with {count:d} other tags'))
def several(world: SimpleNamespace, name: str, root: str, crate: str, count: int) -> None:
    found = _of(world, name)
    found.files["release.json"] = json.dumps({"corpus": "corpus", "packages": [
        {"name": root, "package": f"pkg.{root}", "tag-prefix": "v"}, {"name": crate, "package": f"pkg.{crate}"}]})
    found.tags = [f"other-v0.0.{n}" for n in range(count)] + [f"{crate}-v0.9.0", f"{crate}-v0.10.0", "v1.2.0"]


@given(parsers.parse('in "{repository}", "{name}" has the change "{category}: {change}"'))
def changed_in(world: SimpleNamespace, repository: str, name: str, category: str, change: str) -> None:
    _of(world, repository).files[f"corpus/publets/pkg.{name}/unreleased/1.json"] = json.dumps(
        {"category": category, "change": change})


@given(parsers.parse('"{name}" can publish its wheel'))
def can_publish(world: SimpleNamespace, name: str) -> None:
    found = _of(world, name)
    found.config, found.workflows = json.dumps({"kind": "python"}), {"wheel.yml": wheel.render({"pypi": True}, [])}


@given(parsers.parse('the release {version} of "{name}" started its publishing, now "{state}"'))
@when(parsers.parse('the release {version} of "{name}" started its publishing, now "{state}"'))
def publishing(world: SimpleNamespace, version: str, name: str, state: str) -> None:
    ended = state not in ("queued", "in_progress")
    world.github.repositories[f"{OWNER}/{name}"].published = [
        {"head_branch": f"v{version}", "status": "completed" if ended else state, "conclusion": state if ended else None,
         "html_url": f"https://github.com/{OWNER}/{name}/actions/runs/5", "created_at": NOW, "run_started_at": NOW}]


@then(parsers.parse('publishing "{name}" is "{state}", at version "{version}", by run {number:d}'))
def published(world: SimpleNamespace, name: str, state: str, version: str, number: int) -> None:
    [run] = world.packages[name]["published"]
    assert (run["state"], run["version"], run["workflow"]) == (state, version, "wheel.yml")
    assert run["url"].endswith(f"/actions/runs/{number}")


@then(parsers.parse('nothing is known of publishing "{name}"'))
def not_published(world: SimpleNamespace, name: str) -> None:
    assert world.packages[name]["published"] == []


@when(parsers.parse('the engine restarts and has read only "{name}"'))
@when("the engine restarts and has read nothing")
def restarted(world: SimpleNamespace, name: str = "") -> None:
    """As a request finds it during the first look."""
    whole = world.repositories
    world.repositories = Repositories(world.engine, world.github.get, log=world.lines.append, clock=lambda: world.now)
    if name:
        slug = f"{OWNER}/{name}"
        world.repositories.waves = whole.waves
        world.repositories.look(slug, "main", _of(world, name).pushed, False)
    _start(world)


@when(parsers.parse('a wave of "{name}" and an unknown repository ends'))
def wave_ends(world: SimpleNamespace, name: str) -> None:
    world.repositories.look_again([f"{OWNER}/{name}", f"{OWNER}/unknown"])


@when("the console reads the packages")
def reads(world: SimpleNamespace) -> None:
    read = _asks(world, "GET", "/console/releases")
    world.packages, world.problem = {p["name"]: p for p in read["packages"]}, read["problem"]
    world.starts = read["jobs"]


@when("a console of an engine without them reads the packages")
def reads_none(world: SimpleNamespace) -> None:
    world.runner = None
    reads(world)


@then(parsers.re(r'the packages are "(?P<names>[^"]*)"'))
def packages_are(world: SimpleNamespace, names: str) -> None:
    assert ", ".join(world.packages) == names


@then(parsers.parse('"{name}" is at "{version}" and "{new}" has no version yet'))
def at_version(world: SimpleNamespace, name: str, version: str, new: str) -> None:
    assert (world.packages[name]["version"], world.packages[new]["version"]) == (version, "")


@then("nothing waits in any wave")
def nothing_waits(world: SimpleNamespace) -> None:
    assert [(p["waits"], p["wave"], p["after"]) for p in world.packages.values()] == [([], None, [])] * 3


@then(parsers.parse('"{name}" waits with "{changes}"'))
def waits_with(world: SimpleNamespace, name: str, changes: str) -> None:
    assert ", ".join(f"{w['category']}: {w['change']}" for w in world.packages[name]["waits"]) == changes


@then(parsers.re(r'"(?P<name>[^"]+)" has the internal changes "(?P<changes>[^"]*)"'))
def internal(world: SimpleNamespace, name: str, changes: str) -> None:
    assert ", ".join(w["change"] for w in world.packages[name]["internal"]) == changes


@then(parsers.parse('"{name}" is at "{version}", and is released by hand'))
def by_hand(world: SimpleNamespace, name: str, version: str) -> None:
    assert (world.packages[name]["version"], world.packages[name]["by_hand"]) == (version, True)


@then(parsers.re(r'"(?P<name>[^"]+)" is in wave (?P<wave>\d+), after "(?P<after>[^"]*)"'))
def in_wave(world: SimpleNamespace, name: str, wave: str, after: str) -> None:
    assert (world.packages[name]["wave"], ", ".join(world.packages[name]["after"])) == (int(wave), after)


@then(parsers.parse('"{name}" is in no wave'))
def in_no_wave(world: SimpleNamespace, name: str) -> None:
    assert world.packages[name]["wave"] is None


@then(parsers.parse('"{name}" offers "{job}" of "{place}"'))
def offers_job(world: SimpleNamespace, name: str, job: str, place: str) -> None:
    assert world.packages[name]["jobs"] == [{"id": job, "values": {"repository": place}}]


@then(parsers.parse('"{name}" offers no job'))
def offers_none(world: SimpleNamespace, name: str) -> None:
    assert world.packages[name]["jobs"] == []


@given(parsers.parse('the fleet runs are "{one}" by {its} and "{other}" by {others}'))
def fleet_runs(world: SimpleNamespace, one: str, its: str, other: str, others: str) -> None:
    runs = [{"name": name, "asks": {}, "workflow": f"{OWNER}/controlplane/.github/workflows/{file}"}
            for name, file in ((one, its), (other, others))]
    world.fleet_runs = SimpleNamespace(view=lambda: runs)


@then(parsers.parse('the jobs that release more than one are "{names}"'))
def starts_are(world: SimpleNamespace, names: str) -> None:
    assert ", ".join(world.starts) == names


@given("a wave may be asked for one package that is due")
def asks_one(world: SimpleNamespace) -> None:
    world.engine.clones.base_env = {}
    world.engine.clones.runner = lambda *_: SimpleNamespace(code=0, stdout="0" * 40)
    (world.state.parent / "fleet-runs.json").write_text(json.dumps({"version": 1, "runs": {"wave": {
        "workflow": f"{OWNER}/controlplane/.github/workflows/release-wave.yml", "by_hand": True,
        "asks": {"package": "due"}}}}))
    world.fleet_runs = FleetRuns(world.engine, world.github, Ledger(), app=APP, log=world.lines.append,
                                 clock=lambda: world.now)


@then(parsers.parse('"{name}" can be released by itself, by "{job}"'))
def alone(world: SimpleNamespace, name: str, job: str) -> None:
    assert {"id": job, "values": {"package": name}} in world.packages[name]["jobs"]


@then(parsers.parse('"{name}" can\'t be released by itself'))
def not_alone(world: SimpleNamespace, name: str) -> None:
    assert world.packages[name]["jobs"] == []


@when(parsers.parse('GitHub refuses that start of "{job}" with "{values}"'))
def start_refused(world: SimpleNamespace, job: str, values: str) -> None:
    world.github.no_dispatch = True
    starts(world, job, values)
    assert world.response.status_code == 409
    world.run = _asks(world, "GET", "/runs")["operations"][0]["id"]


@then(parsers.parse('the newest run is "{title}"'))
def newest(world: SimpleNamespace, title: str) -> None:
    assert _asks(world, "GET", "/runs")["operations"][0]["title"] == title


@when(parsers.parse('"{name}" has nothing more to release'))
def released(world: SimpleNamespace, name: str) -> None:
    found = _of(world, name)
    found.commit = "e" * 8
    found.files = {path: text for path, text in found.files.items() if "/unreleased/" not in path}


# --- Their settings


def _state(world: SimpleNamespace) -> str:
    return json.dumps({"owner": OWNER, "repos": world.named})


@given("state.json has these repositories")
def with_settings(world: SimpleNamespace, datatable: list[list[str]]) -> None:
    for name, project, on, variables in datatable[1:]:
        world.named[name] = {**dict.fromkeys(("board", "protect", "govern"), False), **dict.fromkeys(on.split(), True),
                             **({"project": project} if project else {}),
                             **({"variables": dict.fromkeys(variables.split(), "a value")} if variables else {})}
        world.github.add(name, "{}", {}, [])
    world.state.write_text(_state(world))
    world.github.repositories[f"{OWNER}/release-state"].files["state.json"] = _state(world)


@given(parsers.parse('"{name}" has the settings "{on}"'))
def has_settings(world: SimpleNamespace, name: str, on: str) -> None:
    world.named[name] = {**dict.fromkeys(("board", "protect", "govern"), False), **dict.fromkeys(on.split(), True)}
    world.state.write_text(_state(world))
    world.github.repositories[f"{OWNER}/release-state"].files["state.json"] = _state(world)


@given(parsers.re(r'"(?P<name>\w+)" is of the kind "(?P<kind>\w+)", and releases (?P<what>a package|nothing)'))
def of_kind(world: SimpleNamespace, name: str, kind: str, what: str) -> None:
    found = _of(world, name)
    found.config = {"none": "", "broken": "{", "deploy": json.dumps({"deploy": {}})}.get(kind, json.dumps({"kind": kind}))
    if what == "a package":
        found.files["release.json"] = json.dumps({"name": name, "package": f"pkg.{name}", "corpus": "corpus"})


@given(parsers.parse('"{name}" applies Terraform when it is merged'))
def applies_terraform(world: SimpleNamespace, name: str) -> None:
    _of(world, name).workflows["apply.yml"] = "jobs:\n  apply:\n    uses: Sustenaut/pubhost/.github/workflows/terraform.yml@v1\n"


@given(parsers.parse("the state file's automerge block is {block}"))
def automerge(world: SimpleNamespace, block: str) -> None:
    if block != "missing":
        text = json.dumps({**json.loads(_state(world)), "automerge": json.loads(block)})
        world.state.write_text(text)
        _of(world, "release-state").files["state.json"] = text


@given(parsers.parse('"{name}" can\'t be seen by the engine'))
def unseen(world: SimpleNamespace, name: str) -> None:
    del world.github.repositories[f"{OWNER}/{name}"]


@given("release-state's state.json is not JSON")
def broken_state(world: SimpleNamespace) -> None:
    _of(world, "release-state").files["state.json"] = "{"


@given(parsers.parse("GitHub does not answer for release-state"))
def state_silent(world: SimpleNamespace) -> None:
    world.github.refused = f"{OWNER}/release-state"


@given("state.json changed like this, newest first")
def changes(world: SimpleNamespace, datatable: list[list[str]]) -> None:
    for n, (title, name, settings, *of) in enumerate(datatable[1:]):
        titles = [row[0] for row in datatable[1:]]
        parents = [titles.index(it) for it in of[0].split(", ")] if of and of[0] else [n + 1] if not of and titles[n + 1:] else []
        text = {"none": "", "broken": "{"}.get(settings) if settings in ("none", "broken") else json.dumps(
            {"owner": OWNER, "repos": {name: json.loads(settings)}})
        world.github.history.append((title, text, parents))


@when("the console reads the repositories")
def reads_repositories(world: SimpleNamespace) -> None:
    read = _asks(world, "GET", "/console/repositories")
    world.rows, world.problem = {r["repository"]: r for r in read["repositories"]}, read["problem"]


@when(parsers.parse('the console reads the changes of "{slug}"'))
def reads_changes(world: SimpleNamespace, slug: str) -> None:
    world.asked = len(world.github.asked)
    read = _asks(world, "GET", f"/console/repositories/{slug}/changes")
    world.changes, world.problem = read["changes"], read["problem"]
    world.asked = len(world.github.asked) - world.asked


@when("a console of an engine without them reads the repositories and the changes")
def reads_no_repositories(world: SimpleNamespace) -> None:
    world.runner = None
    reads_repositories(world)
    reads_changes(world, f"{OWNER}/shop")


@then("the repositories are")
def repositories_are(world: SimpleNamespace, datatable: list[list[str]]) -> None:
    rows = [[slug, r["settings"]["project"], " ".join(k for k, on in r["settings"].items() if on is True),
             " ".join(r["settings"]["variables"])] for slug, r in world.rows.items()]
    assert rows == datatable[1:]


@then("there are no repositories and no changes")
def no_repositories(world: SimpleNamespace) -> None:
    assert (world.rows, world.changes) == ({}, [])


@then(parsers.parse('"{slug}" is at version "{version}" and commit "{commit}" "{subject}"'))
def is_at(world: SimpleNamespace, slug: str, version: str, commit: str, subject: str) -> None:
    row = world.rows[slug]
    assert (row["version"], row["commit"], row["subject"], row["read"]) == (version, commit, subject, True)


@then(parsers.parse('"{slug}" is private'))
def is_private(world: SimpleNamespace, slug: str) -> None:
    assert world.rows[slug]["private"] is True


@then(parsers.parse('the update of "{slug}" is merged by "{who}"'))
def merged_by(world: SimpleNamespace, slug: str, who: str) -> None:
    assert world.rows[slug]["merged_by"] == who


@then(parsers.parse('"{slug}" is listed as not read'))
def not_read(world: SimpleNamespace, slug: str) -> None:
    row = world.rows[slug]
    assert (row["read"], row["commit"], row["jobs"]) == (False, "", [])


@then(parsers.parse('"{slug}" has the jobs "{jobs}"'))
def has_jobs(world: SimpleNamespace, slug: str, jobs: str) -> None:
    assert ", ".join(job["id"] for job in world.rows[slug]["jobs"]) == jobs


@then("the changes are")
def changes_are(world: SimpleNamespace, datatable: list[list[str]]) -> None:
    def shown(settings: dict[str, Any] | None) -> str:
        return "not there" if settings is None else " ".join(
            [settings["project"] or "-", *(k for k, on in settings.items() if on is True)])
    assert [[c["title"], shown(c["before"]), shown(c["after"])] for c in world.changes] == datatable[1:]
    assert all(c["url"].endswith(f"/commit/{c['sha']}") and c["at"] == NOW for c in world.changes)


@then("there are no changes")
def no_changes(world: SimpleNamespace) -> None:
    assert world.changes == []


@then(parsers.parse("GitHub was asked {count:d} times for them"))
def asked_for_them(world: SimpleNamespace, count: int) -> None:
    assert world.asked == count
