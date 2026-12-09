"""Steps for proposing access changes: the engine's app with a GitHub stand-in behind its Caller."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from integrations.calls import Response
from pubtest.steps.http import carry_header, send
from pytest_bdd import given, parsers, scenarios, then, when

from convergence.approvals import Approvals, Ledger
from convergence.clones import Clones, Ran
from convergence.config import settings
from convergence.engine import Engine, Service
from convergence.journals import Journals
from convergence.page import create_app
from convergence.proposals import GitHub, Proposals, blob_sha
from convergence.walker import Walk

from .fakes import Storage, journal
from .world import client_of

scenarios("../features/access.feature")

SITE = "https://convergence.example"
STATE = "Sustenaut/release-state"
COMMIT = "c0ffee" + "0" * 34


def _config(*roles: tuple[str, str]) -> dict[str, Any]:
    return {"deploy": {"needs": [{"type": "auth.sign-in-client", "realm": "team", "domain": "sustenaut.eu",
                                  "roles": [{"name": n, "description": d, "set": n} for n, d in roles]}]}}


class GitHubStandIn:
    """release-state and the repositories' pubrules.json, as GitHub's API answers them."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.configs: dict[str, dict[str, Any]] = {}
        self.missing: set[str] = set()
        self.failing: set[str] = set()
        self.open: list[dict[str, Any]] = []
        self.closed = [{"number": 3, "head": {"ref": "access/leave-ffff0000"}},
                       {"number": 2, "head": {"ref": "nightly/bump"}}]
        self.asked: list[tuple[str, str, str]] = []
        self.trees: list[list[dict[str, Any]]] = []
        self.pulls: list[dict[str, Any]] = []
        self.deleted: list[str] = []
        self.github_blob = ""
        self.refuse: set[str] = set()
        self.same_tree = False

    def call(self, plugin: str, operation: str, request: Any, request_id: str | None = None) -> Response:
        url = urlsplit(request.url)
        path, query = url.path, url.query
        self.asked.append((request.method, path + (f"?{query}" if query else ""), request.headers["Authorization"]))
        body = json.loads(request.body) if request.body else None
        return self._answer(request.method, path, query, body)

    def _answer(self, method: str, path: str, query: str, body: Any) -> Response:
        def ok(value: Any, status: int = 200) -> Response:
            return Response(status, json.dumps(value).encode())
        at = f"/repos/{STATE}"
        if path.endswith("/contents/pubrules.json"):
            name = path.split("/")[3]
            if name in self.failing:
                return Response(500, b"{}")
            if name in self.missing or name not in self.configs:
                return Response(404, b"{}")
            return ok({"content": base64.b64encode(json.dumps(self.configs[name]).encode()).decode()})
        if path == at:
            return ok({"default_branch": "main"})
        if method == "GET" and path.startswith("/repos/Sustenaut/") and path.count("/") == 3:
            return Response(404, b"{}") if path.split("/")[3] in self.missing else ok({})
        if path == f"{at}/pulls" and method == "GET":
            which = "closed" if "state=closed" in query else "open"
            if which in self.refuse:
                return Response(403, b"{}")
            return ok(self.closed if which == "closed" else self.open)
        if method == "DELETE":
            if "delete" in self.refuse:
                return Response(403, b"{}")
            self.deleted.append(path.removeprefix(f"{at}/git/refs/heads/"))
            return Response(204, b"")
        if path == f"{at}/git/ref/heads/main":
            return ok({"object": {"sha": "base"}})
        if path == f"{at}/git/commits/base":
            return ok({"tree": {"sha": "tree0"}})
        if path == f"{at}/contents/state.json":
            return ok({"sha": self.github_blob or self.world.blob()})
        if path == f"{at}/git/trees":
            self.trees.append(body["tree"])
            return ok({"sha": "tree0" if self.same_tree else "tree1"}, 201)
        if path == f"{at}/git/commits":
            return ok({"sha": "commit1"}, 201)
        if path == f"{at}/git/refs":
            return ok({"ref": body["ref"]}, 201)
        if path == f"{at}/pulls":
            if "pulls" in self.refuse:
                return Response(422, b'{"message": "no"}')
            self.pulls.append(body)
            return ok({"html_url": f"https://github.com/{STATE}/pull/12", "number": 12}, 201)
        raise AssertionError(f"GitHub was not expected to be asked {method} {path}")


class World:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.engine = Engine(settings({"CONVERGENCE_WORK": str(tmp)}),
                             Clones(tmp, runner=lambda argv, cwd, env, timeout: Ran(0, COMMIT + "\n", "")),
                             lambda: "t", None, base_env={})
        self.storage = Storage()
        self.github = GitHubStandIn(self)
        self.minted: list[str] = []

        def propose_token(name: str) -> str:
            self.minted.append(name)
            return "ghs_propose"
        self.proposals: Proposals | None = Proposals(GitHub(self.github, lambda: "ghs_read", propose_token),
                                                     lambda: 1, new_id=lambda: "0a1b2c3d")
        self._client: TestClient | None = None
        document = journal(STATE, "", {"auth.access:team": "ready"})
        walk = Walk(STATE, "2026-12-09T13:00:00Z", 2.5, [document])
        self.engine.status.services[STATE] = Service(STATE, walk, "", walk.started_at)

    @property
    def clone(self) -> Path:
        return self.engine.clones.path(STATE)

    def blob(self) -> str:
        return blob_sha((self.clone / "state.json").read_bytes())

    @property
    def client(self) -> TestClient:
        if self._client is None:
            self._client = TestClient(create_app(self.engine, Journals(self.storage),
                                                 Approvals(self.engine, Ledger(self.storage), log=lambda line: None),
                                                 site=SITE, proposals=self.proposals))
        return self._client

    def committed(self) -> dict[str, Any]:
        (tree,) = self.github.trees
        return json.loads(next(t["content"] for t in tree if t["path"] == "state.json"))


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


@pytest.fixture
def http_client(world: World):
    return client_of(world)


@given(parsers.parse('release-state\'s access block names the controller "{controller}", {address} in "{held}" '
                     'and the set "{name}" described "{description}"'))
def access_block(world: World, controller: str, address: str, held: str, name: str, description: str) -> None:
    world.clone.mkdir(parents=True, exist_ok=True)
    state = {"owner": "Sustenaut", "repos": {"data": {"deploy": True}, "convergence-engine": {"deploy": True},
                                            "notes": "not a repository's entry"},
             "access": {"version": 1, "controllers": [controller],
                        "sets": {name: {"description": description, "permissions": [f"sustenaut.eu/{name}"]}},
                        "people": {address: {"sets": [held]}}}}
    (world.clone / "state.json").write_text(json.dumps(state, indent=2) + "\n")
    (world.clone / "pubrules.json").write_text(json.dumps({"deploy": {"needs": [
        {"type": "auth.access", "realm": "team", "client": "sustenaut.eu"}]}}))


@given("the repositories declare data, docs and access-proposer on sustenaut.eu")
def declared(world: World) -> None:
    world.github.configs = {"data": _config(("data", "Explore the datasets")),
                            "convergence-engine": _config(("docs", "Sign off docs"),
                                                          ("access-proposer", "Propose access changes"))}


@given("I am a controller")
def controller(pubtest_ctx) -> None:
    carry_header(pubtest_ctx, "X-Forwarded-Email", "owner@example.eu")
    carry_header(pubtest_ctx, "X-Forwarded-Groups", "controller,convergence,data,docs,access-proposer")


@given("I hold the permission access-proposer")
def proposer(pubtest_ctx) -> None:
    carry_header(pubtest_ctx, "X-Forwarded-Email", "anna@example.org")
    carry_header(pubtest_ctx, "X-Forwarded-Groups", "data,access-proposer")


@given("I am a team member with the role convergence")
def member(pubtest_ctx) -> None:
    carry_header(pubtest_ctx, "X-Forwarded-Email", "anna@example.org")
    carry_header(pubtest_ctx, "X-Forwarded-Groups", "convergence,data")


@given("I am a team member without the role convergence")
def outsider(pubtest_ctx) -> None:
    carry_header(pubtest_ctx, "X-Forwarded-Email", "anna@example.org")
    carry_header(pubtest_ctx, "X-Forwarded-Groups", "data")


@given(parsers.parse('GitHub\'s state.json differs from the clone'))
def github_moved(world: World) -> None:
    world.github.github_blob = "1" * 40


@given("GitHub refuses to open pull requests")
def refuses_pulls(world: World) -> None:
    world.github.refuse.add("pulls")


@given("GitHub refuses to delete branches")
def refuses_delete(world: World) -> None:
    world.github.refuse.add("delete")


@given("GitHub refuses to list closed pull requests")
def refuses_closed(world: World) -> None:
    world.github.refuse.add("closed")


@given("GitHub refuses to list open pull requests")
def refuses_open(world: World) -> None:
    world.github.refuse.add("open")


@given("GitHub finds the same tree")
def same_tree(world: World) -> None:
    world.github.same_tree = True


@given(parsers.parse("GitHub shows no {slug}"))
def no_repository(world: World, slug: str) -> None:
    world.github.missing.add(slug.split("/")[1])


@given(parsers.parse("GitHub fails to give {slug}'s pubrules.json"))
def failing_config(world: World, slug: str) -> None:
    world.github.failing.add(slug.split("'")[0].split("/")[1])


@given(parsers.parse("release-state's pubrules.json {how}"))
def pubrules_how(world: World, how: str) -> None:
    (world.clone / "pubrules.json").write_text("{" if how == "is not JSON" else json.dumps({"deploy": {"needs": []}}))


@given("no walk has shown the access converger")
def no_walk(world: World) -> None:
    world.engine.status.services.clear()


@given("the clone has no state.json")
def no_state(world: World) -> None:
    (world.clone / "state.json").unlink()


@given("the engine opens no pull requests")
def no_proposals(world: World) -> None:
    world.proposals = None


@given(parsers.parse("release-state has the open proposal #{number:d} putting {address} in {name}"))
def open_proposal(world: World, number: int, address: str, name: str) -> None:
    change = {"change": "join", "address": address, "set": name}
    world.github.open.append({"number": number, "html_url": f"https://github.com/{STATE}/pull/{number}",
                              "title": f"access: put {address} in {name}", "head": {"ref": f"access/join-{number}"},
                              "body": f"Proposed.\n<!-- access-change: {json.dumps(change)} -->\n"})


@given(parsers.parse('release-state has an open pull request #{number:d} from the branch "{branch}"'))
def other_pull(world: World, number: int, branch: str) -> None:
    world.github.open.append({"number": number, "head": {"ref": branch}, "body": None})


@given(parsers.parse("release-state has the open proposal #{number:d} whose body carries no change"))
def bare_proposal(world: World, number: int) -> None:
    world.github.open.append({"number": number, "head": {"ref": "access/join-x"},
                              "body": "<!-- access-change: {not json} -->"})


@when("I propose:")
def propose(pubtest_ctx, http_client, world: World, docstring: str) -> None:
    body = {**json.loads(docstring), "blob": world.blob()}
    send(pubtest_ctx, http_client, "POST", "/access/proposals", json.dumps(body).encode(), "application/json")


@when(parsers.parse('I propose, with the blob "{blob}":'))
def propose_with(pubtest_ctx, http_client, blob: str, docstring: str) -> None:
    body = {**json.loads(docstring), "blob": blob}
    send(pubtest_ctx, http_client, "POST", "/access/proposals", json.dumps(body).encode(), "application/json")


@when(parsers.parse('I GET "{path}" twice'))
def get_twice(pubtest_ctx, http_client, path: str) -> None:
    send(pubtest_ctx, http_client, "GET", path)
    send(pubtest_ctx, http_client, "GET", path)


def _data(pubtest_ctx) -> Any:
    return json.loads(pubtest_ctx.answer.text)


def _at(value: Any, key: str) -> Any:
    for part in key.split("."):
        value = value[int(part)] if isinstance(value, list) else value[part]
    return value


@then(parsers.parse('the data\'s "{key}" is "{wanted}"'))
def data_is(pubtest_ctx, key: str, wanted: str) -> None:
    found = _at(_data(pubtest_ctx), key)
    assert (json.dumps(found) if isinstance(found, list) else str(found)) == wanted, found


@then(parsers.parse('the data\'s "{key}" includes "{item}"'))
def data_includes(pubtest_ctx, key: str, item: str) -> None:
    assert item in _at(_data(pubtest_ctx), key)


@then(parsers.parse('the data\'s "{key}" has {count:d} items'))
def data_count(pubtest_ctx, key: str, count: int) -> None:
    assert len(_at(_data(pubtest_ctx), key)) == count


@then('the data\'s "blob" is the clone\'s state.json blob')
def data_blob(pubtest_ctx, world: World) -> None:
    assert _data(pubtest_ctx)["blob"] == world.blob()


@then(parsers.parse('the pull request is titled "{title}"'))
def titled(world: World, title: str) -> None:
    assert [p["title"] for p in world.github.pulls] == [title]


@then(parsers.parse('the pull request\'s body includes "{text}"'))
def body_includes(world: World, text: str) -> None:
    assert text in world.github.pulls[0]["body"], world.github.pulls[0]["body"]


@then(parsers.parse('the commit\'s state.json gives {address} the sets "{sets}"'))
def committed_sets(world: World, address: str, sets: str) -> None:
    assert world.committed()["access"]["people"][address]["sets"] == sets.split(", ")


@then(parsers.parse('the commit\'s state.json still names the controller "{controller}"'))
def committed_controller(world: World, controller: str) -> None:
    assert world.committed()["access"]["controllers"] == [controller]


@then("the proposal's token was minted for release-state alone")
def minted(world: World) -> None:
    assert world.minted == ["release-state"]
    writes = [a for a in world.github.asked if a[0] != "GET"]
    assert writes and all(auth == "Bearer ghs_propose" for _, _, auth in writes)


@then(parsers.parse("the branch of the closed proposal {branch} was deleted"))
def deleted(world: World, branch: str) -> None:
    assert world.github.deleted == [branch]


@then("no pull request was opened")
def none_opened(world: World) -> None:
    assert world.github.pulls == [] and world.minted == []


@then("GitHub was asked for open pull requests once")
def asked_once(world: World) -> None:
    assert sum(1 for m, p, _ in world.github.asked if m == "GET" and "state=open" in p) == 1


@then(parsers.parse('I GET "{path}" and am refused with "{text}"'))
def refused_page(pubtest_ctx, http_client, path: str, text: str) -> None:
    send(pubtest_ctx, http_client, "GET", path)
    assert pubtest_ctx.answer.status == 403 and text in pubtest_ctx.answer.text


@given(parsers.parse("the converger's last check found {address} switched off"))
def switched_off(world: World, address: str) -> None:
    (document,) = world.engine.status.services[STATE].last.documents
    document["needs"][0]["details"] = [f"{address} is in config for data, and their account is switched off or "
                                       "removed: off-limits, pending removal from config"]


@given(parsers.parse("release-state has the open proposal #{number:d} removing {address}"))
def open_removal(world: World, number: int, address: str) -> None:
    change = {"change": "remove", "address": address}
    world.github.open.append({"number": number, "html_url": f"https://github.com/{STATE}/pull/{number}",
                              "title": f"access: remove {address}", "head": {"ref": f"access/remove-{number}"},
                              "body": f"Proposed.\n<!-- access-change: {json.dumps(change)} -->\n"})


@then(parsers.parse("the commit's state.json names no {address}"))
def names_no(world: World, address: str) -> None:
    assert address not in world.committed()["access"]["people"]


@when(parsers.parse('I remove "{address}"'))
def remove(pubtest_ctx, http_client, address: str) -> None:
    body = {"address": address, "confirm": address}
    send(pubtest_ctx, http_client, "POST", "/access/removals", json.dumps(body).encode(), "application/json")
