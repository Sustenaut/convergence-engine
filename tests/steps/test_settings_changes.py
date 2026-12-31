"""Steps for settings-changes.feature: release-state as GitHub's API shows it, one pull request at a time."""

from __future__ import annotations

import base64
import copy
import json
import threading
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pytest_bdd import given, parsers, scenarios, then, when

from convergence.approvals import JournalRefused
from convergence.changes import Changes, FileTaken
from convergence.dispatches import epoch, iso_of
from convergence.page import create_app
from convergence.repositories import Repositories, Seen
from convergence.settings_changes import SettingsChanges

scenarios("../features/settings-changes.feature")

STATE = "Sustenaut/release-state"
WHO = "person@example.org"
NOW = "2026-12-27T10:00:00Z"
WHY = "Because @someone fixes #1 `now`"
JOB = "repositories.settings"


class GitHub:
    """proposals.GitHub, as ownpull.py and settings_changes.py ask it."""

    def __init__(self) -> None:
        self.main: dict[str, Any] = {}
        self.head: dict[str, Any] = {}
        self.pull: dict[str, Any] = {}
        self.proposed: list[dict[str, Any]] = []
        self.checks: list[dict[str, Any]] = []
        self.applies: list[dict[str, Any]] = []
        self.configs: dict[str, Any] = {}
        self.silent = self.moves = self.no_config = self.closed = False
        self.merged = 0

    def read_token(self) -> str:
        return "read"

    def propose_token(self, name: str) -> str:
        return "write"

    def config(self, owner: str, name: str) -> Any:
        if self.no_config:
            raise RuntimeError("GitHub said 502")
        return self.configs.get(name, {})

    def propose(self, repository: str, branch: str, title: str, text: str, body: str, blob: str) -> dict[str, Any]:
        if self.closed:
            raise RuntimeError("GitHub said 403")
        if self.moves:
            self.moves = False
            return {"status": "stale"}
        self.head = json.loads(text)
        number = len(self.proposed) + 1
        self.pull = {"number": number, "state": "open", "merged": False, "mergeable_state": "blocked", "head": {"sha": "h"}}
        self.checks = []
        self.proposed.append({"title": title, "body": body, "text": text, "base": copy.deepcopy(self.main)})
        return {"status": "opened", "number": number, "url": f"https://github.com/{STATE}/pull/{number}", "branch": branch}

    def merge(self) -> None:
        self.pull.update(merged=True, state="closed", merge_commit_sha="m")
        self.main = copy.deepcopy(self.head)

    def call(self, token: str, method: str, path: str, operation: str = "read", body: Any = None) -> Any:
        rest = path.removeprefix(f"/repos/{STATE}/")
        if rest.startswith("contents/state.json?ref="):
            if self.silent:
                raise RuntimeError("GitHub said 502")
            held = self.main if rest.endswith("=main") else self.head
            return {"content": base64.b64encode(json.dumps(held).encode()).decode()}
        if rest.startswith("pulls/") and rest.endswith("/files?per_page=100"):
            return [{"filename": "state.json"}]
        if rest.endswith("/merge"):
            assert body == {"merge_method": "merge", "sha": "h"} and token == "write"
            self.merge()
            self.merged += 1
            return {"merged": True, "sha": "m"}
        if rest.startswith("pulls/") and method == "PATCH":
            self.pull["state"] = "closed"
            return self.pull
        if rest.startswith("pulls/"):
            if self.silent:
                raise RuntimeError("GitHub said 502")
            return self.pull
        if rest.startswith("commits/h/check-runs"):
            return {"check_runs": self.checks}
        if rest.startswith("actions/workflows/apply.yml/runs"):
            return {"workflow_runs": self.applies}
        assert rest == "rules/branches/main" or method == "DELETE", path
        return None  # the rules can't be read here: the engine goes by the check it names itself


class Ledger:
    def __init__(self) -> None:
        self.documents: list[str] = []
        self.refuses: set[int] | None = set()  # which writes, counted from the first; None for all
        self.count = 0

    def load(self) -> dict[str, Any] | None:
        return json.loads(self.documents[-1]) if self.documents else None

    def append(self, document: dict[str, Any]) -> None:
        self.count += 1
        if self.refuses is None or self.count in self.refuses:
            raise JournalRefused("Refused")
        self.documents.append(json.dumps(document))


@pytest.fixture
def world() -> SimpleNamespace:
    github = GitHub()
    looked: list[str] = []
    world = SimpleNamespace(github=github, ledger=Ledger(), looked=looked, now=epoch(NOW), run="", answer={}, status=0, shown={}, waiting=[])
    world.repositories = SimpleNamespace(engine=SimpleNamespace(settings=SimpleNamespace(states=[STATE])), seen={},
                                         look_again=looked.extend)
    _start(world)
    return world


def _start(world: SimpleNamespace) -> None:
    world.changes = Changes(None, None, SimpleNamespace(github=world.github), None, Ledger(), log=lambda line: None)
    world.changes.waiting = list(world.waiting)
    world.settings = SettingsChanges(world.github, world.repositories, world.changes, world.ledger, log=lambda line: None,
                                     clock=lambda: world.now)
    world.settings.start()
    passed_on = SimpleNamespace(at_console=lambda bearer: SimpleNamespace(name=WHO, groups=("convergence",)))
    world.client = TestClient(create_app(world.repositories.engine, None, SimpleNamespace(asks={}, runs=None), passed_on,
                                         clock=lambda: world.now, settings=world.settings))


def _ask(world: SimpleNamespace, method: str, path: str, **sent: Any) -> dict[str, Any]:
    response = world.client.request(method, f"/console/jobs{path}", **sent)
    world.answer, world.status = response.json(), response.status_code
    return world.answer


def _values(world: SimpleNamespace, name: str, given_: str) -> dict[str, str]:
    """What the form sends: what is there now, with what the person changed."""
    entry = (world.repositories.seen[STATE].state if STATE in world.repositories.seen else world.github.main)["repos"][name]
    now = {key: "on" if entry.get(key) else "off" for key in ("board", "protect", "govern", "queue")}
    return {"repository": f"Sustenaut/{name}", "project": entry.get("project") or "-", "name": "", **now, "reason": WHY,
            **dict(pair.split("=") for pair in given_.split())}


def _show(world: SimpleNamespace, name: str, given_: str) -> None:
    values = _values(world, name, given_)
    world.shown = {"values": values, "seen": _ask(world, "POST", f"/{JOB}/question", json={"values": values}).get("seen")}
    world.job = JOB


def _begin(world: SimpleNamespace) -> None:
    found = _ask(world, "POST", f"/{world.job}/start", json=world.shown)
    if world.status == 200:
        world.run = found["run"]["id"]


@given("release-state's state.json has these repositories")
def state(world: SimpleNamespace, datatable: list[list[str]]) -> None:
    repos = {name: {**({"project": project} if project else {}), "board": "board" in on, "protect": "protect" in on,
                    "govern": "govern" in on} for name, project, on in datatable[1:]}
    repos["shop"].update(deploy=True, variables={"A": "1"})
    world.github.main = {"owner": "Sustenaut", "repos": repos}
    world.github.configs = {"tool": {"protect": {"checks": ["ci / passed"], "tags": False}}}
    world.repositories.seen = {STATE: Seen(branch="main", pushed=NOW, commit="c", subject="s", state=copy.deepcopy(world.github.main)),
                               **{f"Sustenaut/{name}": Seen(branch="main", pushed=NOW, commit="c", subject="s") for name in repos}}


@given("nothing else")
def nothing_else() -> None:
    pass


@given("GitHub gives no files")
def silent(world: SimpleNamespace) -> None:
    world.github.silent = True


@given("GitHub gives no pubrules.json")
def no_config(world: SimpleNamespace) -> None:
    world.github.no_config = True


@given('"tool" has no protect block')
def no_block(world: SimpleNamespace) -> None:
    world.github.configs = {}


@given('"shop" was taken off the file since')
def taken_off(world: SimpleNamespace) -> None:
    del world.github.main["repos"]["shop"]


@given("the file has a key that pubfleet refuses")
def odd(world: SimpleNamespace) -> None:
    world.github.main["odd"] = 1


@given('merging "shop" applies Terraform')
def terraform(world: SimpleNamespace) -> None:
    text = "jobs:\n  apply:\n    uses: Sustenaut/pubhost/.github/workflows/terraform.yml@v1\n"
    world.repositories.seen["Sustenaut/shop"].workflows.append(text)


@given('merging "shop" applies Terraform, and it has no pubrules.json')
def terraform_alone(world: SimpleNamespace) -> None:
    """As the engine's own look reads such a repository."""
    text = "jobs:\n  apply:\n    uses: Sustenaut/pubhost/.github/workflows/terraform.yml@v1\n"
    path = "/repos/Sustenaut/shop"
    got = {f"{path}/commits/main": {"sha": "c", "commit": {"message": "s"}},
           f"{path}/git/trees/c?recursive=1": {"tree": [{"path": ".github/workflows/x.yml", "sha": "b", "type": "blob"}]},
           f"{path}/git/blobs/b": {"content": base64.b64encode(text.encode()).decode()}}
    real = Repositories(world.repositories.engine, got.__getitem__)
    real.look("Sustenaut/shop", "main", NOW, private=True)
    world.repositories.seen["Sustenaut/shop"] = real.seen["Sustenaut/shop"]


@given("GitHub opens no pull request")
def opens_none(world: SimpleNamespace) -> None:
    world.github.closed = True


@given("a removal waits in line for the file")
def removal_waits(world: SimpleNamespace) -> None:
    world.waiting = [("remove", "a@example.org", [{"change": "remove", "address": "a@example.org"}], WHO, "")]


@when("the access changes take a step")
def access_step(world: SimpleNamespace) -> None:
    world.changes.tick()


@then("the removal still waits")
def still_waits(world: SimpleNamespace) -> None:
    assert world.changes.waiting == world.waiting


@given("an access change is being walked")
def being_walked(world: SimpleNamespace) -> None:
    # The holder lives on: once a thread ends, its identity may go to the next one started, and an
    # RLock lets in whoever has its owner's identity.
    taken = threading.Event()

    def hold() -> None:
        with world.changes.lock:
            taken.set()
            threading.Event().wait()

    threading.Thread(target=hold, daemon=True).start()
    assert taken.wait(5)


@then(parsers.parse("the journal has {count:d} rows"))
def journal_has(world: SimpleNamespace, count: int) -> None:
    assert len(world.ledger.documents) == count


@given('the engine has not read "shop"')
def shop_not_read(world: SimpleNamespace) -> None:
    del world.repositories.seen["Sustenaut/shop"]


@given("the engine has not read the file")
def not_read(world: SimpleNamespace) -> None:
    world.repositories.seen = {}


@given("main moves while the pull request is opened")
def moves(world: SimpleNamespace) -> None:
    world.github.moves = True


@given("the journal refuses every row")
def refuses(world: SimpleNamespace) -> None:
    world.ledger.refuses = None


@given("the journal refuses the 2nd row")
def refuses_second(world: SimpleNamespace) -> None:
    world.ledger.refuses = {2}


@given('someone else changed "shop" on GitHub')
def someone_else(world: SimpleNamespace) -> None:
    world.github.main["repos"]["shop"]["deploy"] = False


@given("someone pushed another setting to it")
def pushed(world: SimpleNamespace) -> None:
    world.github.head["repos"]["shop"]["variables"] = {"A": "2"}


@given(parsers.parse('the check "{name}" ended "{how}" and GitHub shows it {state}'))
def check(world: SimpleNamespace, name: str, how: str, state: str) -> None:
    world.github.checks = [{"name": name, "status": "completed", "conclusion": how}]
    world.github.pull["mergeable_state"] = state


@given(parsers.parse('the check "{name}" ended "{how}" too'))
def check_too(world: SimpleNamespace, name: str, how: str) -> None:
    world.github.checks.append({"name": name, "status": "completed", "conclusion": how})


@given("the pull request was closed on GitHub")
def closed(world: SimpleNamespace) -> None:
    world.github.pull["state"] = "closed"


@given("someone merged it on GitHub")
def merged(world: SimpleNamespace) -> None:
    world.github.merge()


@given("the first one is merged")
def first_merged(world: SimpleNamespace) -> None:
    world.github.merge()
    world.settings.tick()
    assert world.settings.rows[0]["state"] == "done"


@given("an access change is under way")
def access_change(world: SimpleNamespace) -> None:
    world.changes.current = SimpleNamespace(by=WHO, at=world.now)


@given("the access change has ended")
def access_ended(world: SimpleNamespace) -> None:
    world.changes.current = None


@given(parsers.parse("{minutes:d} minutes pass"))
def later(world: SimpleNamespace, minutes: int) -> None:
    world.now += minutes * 60


@given(parsers.parse('an apply {when_} the merge ended "{how}"'))
def apply(world: SimpleNamespace, when_: str, how: str) -> None:
    at = iso_of(world.now + (5 if when_ == "after" else -500))
    world.github.applies.insert(0, {"status": "completed", "conclusion": how, "head_sha": "x", "created_at": at, "event": "push",
                                    "html_url": "https://github.com/run/1"})


@given(parsers.parse('a daily apply after the merge ended "{how}"'))
def daily(world: SimpleNamespace, how: str) -> None:
    apply(world, "after", how)
    world.github.applies[0]["event"] = "schedule"


# --- Where private CI runs (runner_switch.py)

RUNNER = "ci.runner"


@given(parsers.parse('state.json runs private CI on "{now}", of "{runners}"'))
def private_ci(world: SimpleNamespace, now: str, runners: str) -> None:
    world.github.main["ci"] = {"version": 1, "private-runner": now, "runners": runners.split(", "),
                               "billing": "https://github.com/organizations/Sustenaut/settings/billing", "included-compute-usd": 18}
    world.repositories.seen[STATE].state["ci"] = copy.deepcopy(world.github.main["ci"])


@given("state.json does not say where private CI runs")
def no_private_ci(world: SimpleNamespace) -> None:
    del world.repositories.seen[STATE].state["ci"]


@given('"sustenaut-ci" was taken off since')
def runner_taken_off(world: SimpleNamespace) -> None:
    world.github.main["ci"]["runners"] = ["ubuntu-latest"]


@given("someone else changed where private CI runs")
def someone_else_switched(world: SimpleNamespace) -> None:
    world.github.main["ci"]["runners"].append("other")


@when(parsers.parse('a person asks to run private CI on "{runner}"'))
@given(parsers.parse('a person was shown private CI on "{runner}"'))
def asks_runner(world: SimpleNamespace, runner: str) -> None:
    values = {"state": STATE, "runner": runner, "reason": WHY}
    world.shown = {"values": values, "seen": _ask(world, "POST", f"/{RUNNER}/question", json={"values": values}).get("seen")}
    world.job = RUNNER


@given(parsers.parse('a person switched private CI to "{runner}"'))
def switched(world: SimpleNamespace, runner: str) -> None:
    asks_runner(world, runner)
    assert world.status == 200, world.answer
    _begin(world)


@then(parsers.parse('"{title}" says "{words}"'))
def job_says(world: SimpleNamespace, title: str, words: str) -> None:
    world.offered = next(j for j in world.answer["jobs"] if j["title"] == title)
    assert words in world.offered["help"]


@then(parsers.parse('it offers "{runners}"'))
def offers(world: SimpleNamespace, runners: str) -> None:
    ask = next(a for a in world.offered["asks"] if a["name"] == "runner")
    assert [o["value"] for o in ask["options"]] == runners.split(", ")


@then(parsers.parse('"{title}" is not offered'))
def not_offered(world: SimpleNamespace, title: str) -> None:
    assert title not in [j["title"] for j in world.answer["jobs"]]


@then(parsers.parse('the pull request changes only where private CI runs, to "{runner}"'))
def only_runner(world: SimpleNamespace, runner: str) -> None:
    made = world.github.proposed[-1]
    want = copy.deepcopy(made["base"])
    want["ci"]["private-runner"] = runner
    assert json.loads(made["text"]) == want and list(json.loads(made["text"])) == list(want)


@when("the console lists the jobs")
def lists(world: SimpleNamespace) -> None:
    _ask(world, "GET", "")


@when(parsers.parse('a person asks to change "{name}": {values}'))
@given(parsers.parse('a person was shown the change of "{name}": {values}'))
def asks(world: SimpleNamespace, name: str, values: str) -> None:
    _show(world, name, values)


@when(parsers.parse('a person asks and starts to change "{name}": {values}'))
@when(parsers.parse('a person changes "{name}": {values}'))
@given(parsers.parse('a person changed "{name}": {values}'))
def changes(world: SimpleNamespace, name: str, values: str) -> None:
    _show(world, name, values)
    assert world.status == 200, world.answer
    _begin(world)


@when("they start it")
def starts(world: SimpleNamespace) -> None:
    _begin(world)


@when(parsers.parse('a person asks for the question of "{job}"'))
def question_of(world: SimpleNamespace, job: str) -> None:
    _ask(world, "POST", f"/{job}/question", json={"values": {}})


@when("the engine takes a step")
@given("the engine takes a step")
def step(world: SimpleNamespace) -> None:
    world.settings.tick()


@when("the engine starts anew")
def anew(world: SimpleNamespace) -> None:
    _start(world)


@when("the person cancels it")
def cancels(world: SimpleNamespace) -> None:
    _ask(world, "POST", f"/runs/{world.run}/withdraw")


@then(parsers.parse('"{title}" opens with "{values}" for "{name}"'))
def opens_with(world: SimpleNamespace, title: str, values: str, name: str) -> None:
    job = next(j for j in world.answer["jobs"] if j["title"] == title)
    assert ", ".join(a["now"]["values"][f"Sustenaut/{name}"] for a in job["asks"] if "now" in a) == values


@then(parsers.parse('"{title}" is blocked: "{why}"'))
def blocked(world: SimpleNamespace, title: str, why: str) -> None:
    assert why in next(j for j in world.answer["jobs"] if j["title"] == title)["blocked"]


@then(parsers.parse('they are shown "{lines}"'))
def shown(world: SimpleNamespace, lines: str) -> None:
    assert ", ".join(world.answer["question"]["lines"]) == lines


@then(parsers.parse('they are told "{note}"'))
def told(world: SimpleNamespace, note: str) -> None:
    assert note in world.answer["question"]["note"]


@then(parsers.parse('it is refused: "{why}"'))
def refused(world: SimpleNamespace, why: str) -> None:
    assert world.status == 409 and why in world.answer["refused"], world.answer


@then("there is none")
def none(world: SimpleNamespace) -> None:
    assert world.status == 404


@then(parsers.parse('a cancel that comes late is refused: "{why}"'))
def late(world: SimpleNamespace, why: str) -> None:
    with pytest.raises(Exception, match=why):
        world.settings.withdraw(world.run.split(":")[1], WHO)


@then(parsers.parse("the pull request changes only \"{name}\", to '{entry}'"))
def only(world: SimpleNamespace, name: str, entry: str) -> None:
    made = world.github.proposed[-1]
    want = copy.deepcopy(made["base"])
    want["repos"][name] = json.loads(entry)
    assert json.loads(made["text"]) == want
    assert list(json.loads(made["text"])["repos"]) == list(want["repos"])


@then(parsers.parse('its title is "{title}"'))
def title_is(world: SimpleNamespace, title: str) -> None:
    assert world.github.proposed[-1]["title"] == title


@then("its reason notifies nobody")
def quiet(world: SimpleNamespace) -> None:
    assert "Why: `Because @someone fixes #1 'now'`\n" in world.github.proposed[-1]["body"]


@then("no pull request was opened")
def none_opened(world: SimpleNamespace) -> None:
    assert not world.github.proposed


@then("nothing was merged")
def none_merged(world: SimpleNamespace) -> None:
    assert not world.github.merged


@then("the pull request is closed")
def is_closed(world: SimpleNamespace) -> None:
    assert world.github.pull["state"] == "closed" and not world.github.pull["merged"]


def _run(world: SimpleNamespace) -> dict[str, Any]:
    return _ask(world, "GET", f"/runs/{world.run}")["run"]


@then(parsers.parse('the run is "{state}": "{step_}"'))
def run_is(world: SimpleNamespace, state: str, step_: str) -> None:
    run = _run(world)
    assert (run["state"], run["step"]) == (state, step_), run


@then(parsers.parse('it says "{why}"'))
def says(world: SimpleNamespace, why: str) -> None:
    assert why in _run(world)["why"]


@then("the run says who asked and why")
def who(world: SimpleNamespace) -> None:
    run = _run(world)
    assert (run["by"], run["reason"], run["about"], run["journal"]) == \
        (WHO, WHY, ["Sustenaut/shop"], f"https://github.com/{STATE}/pull/1")


@then("state.json is read again at once")
def read_again(world: SimpleNamespace) -> None:
    assert world.looked == [STATE]


@then("an access change may start")
def may_start(world: SimpleNamespace) -> None:
    assert world.changes.file == ""


@then(parsers.parse('an access change is refused: "{why}"'))
def access_refused(world: SimpleNamespace, why: str) -> None:
    with pytest.raises(FileTaken, match=why):
        world.changes.start("invite", "a@example.org", [{"change": "add-person", "address": "a@example.org", "sets": ["x"]}], WHO)
