"""Steps for live deploys (live.feature, live.py): GitHub faked at the engine's call, so live.py's
GitHub reads and its dispatch are the ones the pod makes; the journal on storage's fake."""

from __future__ import annotations

import base64
import calendar
import json
import time
from typing import Any

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from convergence import live as live_module
from convergence.approvals import Ledger
from convergence.live import HEAD, Live

from .fakes import Storage

scenarios("live.feature")

REPOSITORY = "Sustenaut/integrations"
NOW = float(calendar.timegm(time.strptime("2026-12-29T20:00:00Z", "%Y-%m-%dT%H:%M:%SZ")))
DECLARED = json.dumps({"version": 1, "live": {REPOSITORY: {
    "package": "pubint", "unit": "integrations", "workflow": "deploy-live.yml", "staging_workflow": "deploy.yml",
    "staging": "https://integrations-staging.sustenaut.eu/healthz", "staging_unit": "integrations-staging"}}})


def iso(moment: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(moment))


class FakeGitHub:
    """GitHub's REST answers for one repository, as proposals.GitHub.call returns them."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.tags: list[tuple[str, str]] = []
        self.deployments: list[dict[str, Any]] = []
        self.runs: dict[str, list[dict[str, Any]]] = {"deploy.yml": [], "deploy-live.yml": []}
        self.changes: dict[str, list[str]] = {}  # a commit after the release: the files it changes since
        self.before: set[str] = set()  # commits before the release
        self.dispatched: list[dict[str, Any]] = []
        self.refuse_dispatch = False
        self.down = False

    def deploy(self, environment: str, version: str, sha: str, state: str, at: float) -> None:
        self.deployments.insert(0, {"id": len(self.deployments) + 1, "environment": environment, "sha": sha,
                                    "created_at": iso(at), "payload": {"version": version} if version else "",
                                    "state": state})

    def record(self, commit: str, state: str, **payload: Any) -> int:
        """A deploy of staging as k8s-deploy.yml records it (environment main, task deploy:<unit>)."""
        id_ = len(self.deployments) + 1
        self.deployments.insert(0, {"id": id_, "environment": "main", "task": "deploy:integrations-staging",
                                    "sha": commit, "created_at": iso(self.world.now),
                                    "payload": {"unit": "integrations-staging", "commit": commit, **payload},
                                    "state": state})
        return id_

    def run(self, file: str, name: str, status: str, conclusion: str, at: float, sha: str = "") -> None:
        runs = self.runs[file]
        for r in runs:
            if r["display_title"] == name:
                r.update(status=status, conclusion=conclusion)
                return
        runs.insert(0, {"id": 100 + sum(len(x) for x in self.runs.values()), "display_title": name, "status": status,
                        "conclusion": conclusion, "created_at": iso(at), "head_sha": sha, "head_branch": "main",
                        "html_url": f"https://github.com/{REPOSITORY}/actions/runs/{len(runs) + 100}"})

    def call(self, token: str, method: str, path: str, operation: str = "read", body: Any = None) -> Any:
        if self.down:
            raise RuntimeError("GitHub said 502")
        base = f"/repos/{REPOSITORY}"
        if method == "POST":
            if self.refuse_dispatch:
                raise RuntimeError("GitHub said 422")
            assert path == f"{base}/actions/workflows/deploy-live.yml/dispatches" and operation == "dispatch"
            self.dispatched.append({**body, "token": token, "at": self.world.now})
            return None
        if path == base:
            return {"default_branch": "main"}
        if path == f"{base}/tags?per_page=30":
            return [{"name": n, "commit": {"sha": s}} for n, s in self.tags]
        if path.startswith(f"{base}/deployments?environment=main&task="):
            task = path.split("task=", 1)[1].split("&")[0]
            return [{k: d[k] for k in ("id", "sha", "created_at", "payload")} for d in self.deployments
                    if d["environment"] == "main" and d.get("task") == task]
        if path.startswith(f"{base}/deployments?environment="):
            environment = path.split("=", 1)[1].split("&")[0]
            return [{k: d[k] for k in ("id", "sha", "created_at", "payload")} for d in self.deployments
                    if d["environment"] == environment]
        if path.startswith(f"{base}/deployments/") and path.endswith("/statuses?per_page=1"):
            id_ = int(path.split("/")[-2])
            state = next(d["state"] for d in self.deployments if d["id"] == id_)
            return [{"state": state}] if state else []
        if path.startswith(f"{base}/actions/workflows/"):
            return {"workflow_runs": self.runs[path.split("/")[-2]]}
        if path.startswith(f"{base}/compare/"):
            head = path.split("...")[1]
            if head in self.before:
                return {"status": "behind", "files": []}
            changed = self.changes.get(head)
            return {"status": "ahead" if changed is not None else "identical",
                    "files": [{"filename": f} for f in changed or []]}
        if path.startswith(f"{base}/contents/release.json?ref="):
            code = {"code": ["src/", "pyproject.toml", "Dockerfile", "k8s/"]}
            return {"content": base64.b64encode(json.dumps(code).encode()).decode()}
        raise AssertionError(f"unexpected {method} {path}")


class World:
    def __init__(self) -> None:
        self.now = NOW
        self.text = DECLARED
        self.github = FakeGitHub(self)
        self.storage = Storage()
        self.healthy = True
        self.logged: list[str] = []
        self.said: list[str] = []
        self.live = self.make()

    def make(self) -> Live:
        github = live_module.GitHub(self.github, lambda: "read-token", lambda name: f"dispatch-token-{name}")

        def read(engine: Any, file: str, parse: Any, says: Any) -> tuple[list[Any], str, bool]:
            assert file == "live.json"
            try:
                return parse(self.text, file), "", True
            except ValueError as e:
                says(str(e))
                return [], "", False

        return Live(None, github, lambda url: self.healthy, Ledger(self.storage, head=HEAD, name="live-deploy.json"),
                    read=read, log=self.logged.append, clock=lambda: self.now)

    def look(self) -> None:
        self.said += self.live.tick()

    def journal(self) -> dict[str, dict[str, Any]]:
        events = self.storage.events(HEAD)
        return {leg["id"]: leg for leg in (events[-1]["legs"] if events else [])}

    def states(self) -> list[str]:
        return [change["state"] for e in self.storage.events(HEAD) for leg in e["legs"]
                if leg["id"] == "integrations-0.29.4" for change in leg["changes"][-1:]]


@pytest.fixture
def world() -> World:
    return World()


# --- Given ---------------------------------------------------------------------------------------

@given("live.json declares pubint's live service in Sustenaut/integrations")
def declared(world: World) -> None:
    world.text = DECLARED


@given(parsers.parse('live.json is {text}'))
def live_json(world: World, text: str) -> None:
    world.text = text.strip("'")


@given(parsers.parse('live runs "{version}", released at "{sha}"'))
def live_runs(world: World, version: str, sha: str) -> None:
    world.github.tags.append((f"v{version}", sha))
    world.github.deploy("pypi", "", sha, "success", NOW - 7200)
    world.github.deploy("live", version, sha, "success", NOW - 3600)


@given(parsers.parse('"{version}" is released at "{sha}" and PyPI took it'))
@when(parsers.parse('"{version}" is released at "{sha}" and PyPI took it'))
def released(world: World, version: str, sha: str) -> None:
    world.github.tags.insert(0, (f"v{version}", sha))
    world.github.deploy("pypi", "", sha, "success", world.now - 60)


@given(parsers.parse('live ran "{version}", and a person went back to "{earlier}"'))
def went_back(world: World, version: str, earlier: str) -> None:
    world.github.deploy("live", version, "bbb222", "success", NOW - 1800)
    world.github.deploy("live", earlier, "aaa111", "success", NOW - 600)


@given("a newer staging deploy is still running")
def staging_running(world: World) -> None:
    world.github.run("deploy.yml", "deploy ccc333", "in_progress", "", world.now - 30, "ccc333")


@given(parsers.parse('staging\'s last deploy is green on "{sha}", which changes {n:d} files'))
def staging_many(world: World, sha: str, n: int) -> None:
    world.github.changes[sha] = [f"docs/{i}.md" for i in range(n)]
    world.github.run("deploy.yml", f"deploy {sha}", "completed", "success", world.now - 60, sha)


@given(parsers.parse('"{version}" is tagged at "{sha}", but PyPI did not take it'))
def tagged_only(world: World, version: str, sha: str) -> None:
    world.github.tags.insert(0, (f"v{version}", sha))
    world.github.deploy("pypi", "", sha, "failure", world.now - 60)


@given(parsers.parse('staging\'s last deploy is green on "{sha}", and its health route answers'))
@when(parsers.parse('staging\'s last deploy is green on "{sha}", and its health route answers'))
def staging_green(world: World, sha: str) -> None:
    world.github.run("deploy.yml", f"deploy {sha}", "completed", "success", world.now - 120, sha)
    world.healthy = True


@given("staging has not finished a deploy")
def staging_none(world: World) -> None:
    world.github.runs["deploy.yml"] = []


@given("staging's last deploy failed")
def staging_failed(world: World) -> None:
    world.github.run("deploy.yml", "deploy ddd444", "completed", "failure", world.now - 60, "ddd444")


@given(parsers.parse('staging\'s last deploy is green on "{sha}", before the release'))
def staging_before(world: World, sha: str) -> None:
    world.github.before.add(sha)
    world.github.run("deploy.yml", f"deploy {sha}", "completed", "success", world.now - 60, sha)


@given(parsers.parse('staging\'s last deploy is green on "{sha}", which changes "{path}"'))
def staging_later(world: World, sha: str, path: str) -> None:
    world.github.changes[sha] = [path]
    world.github.run("deploy.yml", f"deploy {sha}", "completed", "success", world.now - 60, sha)


@given("staging's health route does not answer")
def staging_down(world: World) -> None:
    world.healthy = False


@given(parsers.parse('staging\'s newest deploy record is "{state}" on "{sha}"'))
def staging_record(world: World, state: str, sha: str) -> None:
    world.github.record(sha, state)


@given("staging's newest deploy record has no status yet")
def staging_record_new(world: World) -> None:
    world.github.record("bbb222", "")


@given(parsers.parse('staging went back to "{sha}" and is held there'))
def staging_held(world: World, sha: str) -> None:
    world.github.record(sha, "success", hold=True, asked=world.github.record("bbb222", "success"))


@given(parsers.parse('a merge of "{sha}" was recorded after the hold'))
def merge_after_hold(world: World, sha: str) -> None:
    world.github.record(sha, "success")


@given(parsers.parse('a deploy with end-hold of "{sha}" ended the hold'))
def end_hold(world: World, sha: str) -> None:
    ends = max(d["id"] for d in world.github.deployments)
    world.github.record(sha, "success", ends=ends)


@given("the leg was dispatched")
def dispatched(world: World) -> None:
    world.look()
    world.now += 600
    world.look()


@given(parsers.parse('the leg was dispatched, but the engine restarted before it journaled "deploying"'))
def dispatched_then_restart(world: World) -> None:
    dispatched(world)
    world.storage.logs[HEAD].pop(0)  # the event `deploying` never reached storage


@given("GitHub refuses dispatches")
def refuse_dispatch(world: World) -> None:
    world.github.refuse_dispatch = True


@given("the journal refuses the next write")
@when("the journal refuses the next write")
def journal_refuses(world: World) -> None:
    world.storage.refuse_upload()


@given("storage refuses reads")
def storage_refuses(world: World) -> None:
    world.storage.refuse = "storage said 503"


@given("GitHub cannot be read")
def github_down(world: World) -> None:
    world.github.down = True


# --- When ----------------------------------------------------------------------------------------

@when("the live deployer looks")
@given("the live deployer looks")
def looks(world: World) -> None:
    world.look()


@when(parsers.re(r"(?P<n>\d+) (?P<unit>minute|minutes|hours) pass(?:es)? and the live deployer looks"))
def later(world: World, n: str, unit: str) -> None:
    world.now += int(n) * (3600 if unit == "hours" else 60)
    world.look()


@when(parsers.parse('the run "{name}" is in progress'))
@given(parsers.parse('the run "{name}" is in progress'))
def in_progress(world: World, name: str) -> None:
    world.github.run("deploy-live.yml", name, "in_progress", "", world.now)


@when(parsers.parse('the run "{name}" ends "{conclusion}"'))
def run_ends(world: World, name: str, conclusion: str) -> None:
    world.github.run("deploy-live.yml", name, "completed", conclusion, world.now)


@when(parsers.parse('"{version}" was deployed to live'))
def deployed(world: World, version: str) -> None:
    world.github.deploy("live", version, "bbb222", "success", world.now)


@when(parsers.parse('"{version}" was deployed to live and failed'))
def deployed_failed(world: World, version: str) -> None:
    world.github.deploy("live", version, "bbb222", "failure", world.now)


@when(parsers.parse('a person deploys "{version}" to live'))
def hand_deploy(world: World, version: str) -> None:
    world.now += 60
    world.github.deploy("live", version, "zzz999", "in_progress", world.now)


@when(parsers.parse('{n:d} minutes pass and the run "{name}" ends "{conclusion}"'))
def later_run_ends(world: World, n: int, name: str, conclusion: str) -> None:
    world.now += n * 60
    run_ends(world, name, conclusion)


@when("storage reads again")
def storage_reads(world: World) -> None:
    world.storage.refuse = ""


@when("GitHub takes dispatches again")
def take_dispatch(world: World) -> None:
    world.github.refuse_dispatch = False


@when("the engine starts again")
def restart(world: World) -> None:
    world.live = world.make()
    world.live.start()


# --- Then ----------------------------------------------------------------------------------------

@then(parsers.re(r'the leg "(?P<id_>[^"]+)" is "(?P<state>[^"]+)" in the journal(?P<rest>.*)'))
def leg_is(world: World, id_: str, state: str, rest: str) -> None:
    leg = world.journal()[id_]
    assert leg["state"] == state, leg
    if rest == ", with its run":
        assert leg["run"] and leg["url"].startswith("https://github.com/")
    elif rest == ", with its rollback run":
        assert leg["rollback_run"] and leg["rollback_url"]
    elif rest.startswith(", saying "):
        assert leg["reason"] == rest.removeprefix(', saying "').rstrip('"'), leg
    else:
        assert rest == ""


@then("nothing was dispatched")
def nothing_dispatched(world: World) -> None:
    assert world.github.dispatched == []


@then(parsers.parse('deploy-live.yml was dispatched with the version "{version}"'))
def dispatched_with(world: World, version: str) -> None:
    assert [d["inputs"] for d in world.github.dispatched] == [{"version": version}]
    assert world.github.dispatched[0]["ref"] == "main"
    assert world.github.dispatched[0]["token"] == "dispatch-token-integrations"


@then(parsers.re(r"deploy-live.yml was dispatched (?P<n>\d+) times?"))
def dispatched_n(world: World, n: str) -> None:
    assert len(world.github.dispatched) == int(n)


@then(parsers.parse('the journal said "{one}" before "{other}"'))
def said_before(world: World, one: str, other: str) -> None:
    states = world.states()
    assert states.index(one) < states.index(other), states


@then(parsers.parse('the engine is busy with "{kind} {state}"'))
def busy_with(world: World, kind: str, state: str) -> None:
    assert [leg["state"] for leg in world.live.busy()] == [state]


@then("the engine is not busy")
def not_busy(world: World) -> None:
    assert world.live.busy() == []


@then("no leg was opened")
def no_leg(world: World) -> None:
    assert world.journal() == {}


@then("no other leg was opened")
def no_other_leg(world: World) -> None:
    assert list(world.journal()) == ["integrations-0.29.4"]


@then(parsers.parse('the live deployer said "{text}"'))
def deployer_said(world: World, text: str) -> None:
    assert any(line.endswith(text) for line in world.said), world.said


@then(parsers.parse('the engine said "{text}"'))
def engine_said(world: World, text: str) -> None:
    assert any(text in line for line in world.logged), world.logged


@then(parsers.parse('the journal holds no leg "{id_}"'))
def journal_lacks(world: World, id_: str) -> None:
    assert id_ not in world.journal()
    assert "integrations-0.29.5" in world.journal()

