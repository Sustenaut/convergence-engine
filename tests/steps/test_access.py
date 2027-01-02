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
from convergence.callers import CONSOLE_CLIENT, TEAM_ISSUER, Callers, GitHubOIDC, TeamRealm
from convergence.changes import HEAD as CHANGES
from convergence.changes import Busy, Change, Changes
from convergence.clones import Clones, Ran
from convergence.config import settings
from convergence.engine import Engine, Service
from convergence.journals import Journals
from convergence.page import create_app
from convergence.proposals import GitHub, Proposals, blob_sha
from convergence.walker import Walk

from .fakes import Storage, journal
from .world import Keys, client_of

scenarios("../features/access.feature", "../features/console-access.feature", "../features/console-network.feature", "../features/changes.feature", "../features/people.feature")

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
        # The pull request a change opened, as GitHub shows it later; its checks; what it changes.
        self.pull: dict[str, Any] = {"number": 12, "state": "open", "merged": False, "mergeable_state": "blocked",
                                     "head": {"sha": "head1"}}
        self.checks: list[dict[str, Any]] = []
        self.files = [{"filename": "state.json"}]
        self.writes: list[tuple[str, str, Any]] = []
        self.head_state: dict[str, Any] | None = None  # state.json at the pull request's head
        self.commits: list[dict[str, Any]] = []  # state.json's latest commits, newest first
        self.blocks: dict[str, dict[str, Any]] = {}  # the access block at each commit
        self.merges = True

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
        if path == f"{at}/pulls/12" and method == "GET":
            if "pull" in self.refuse:
                return Response(500, b"{}")
            return Response(404, b"{}") if "gone" in self.refuse else ok(self.pull)
        if path == f"{at}/pulls/12" and method == "PATCH":
            self.writes.append((method, path, body))
            if "close" not in self.refuse:
                self.pull["state"] = "closed"
            return ok(self.pull)
        if path == f"{at}/rules/branches/main":
            if "rules" in self.refuse:
                return Response(404, b"{}")
            return ok([{"type": "pull_request", "parameters": {}},
                       {"type": "required_status_checks", "parameters": {"required_status_checks": [
                           {"context": "state / valid"}, {"context": "integrations / scan"}]}}])
        if path == f"{at}/commits/head1/check-runs":
            return ok({"check_runs": self.checks})
        if path == f"{at}/pulls/12/files":
            return ok(self.files)
        if path == f"{at}/pulls/12/update-branch":
            self.writes.append((method, path, body))
            return ok({"message": "Updating"}, 202)
        if path == f"{at}/pulls/12/merge":
            self.writes.append((method, path, body))
            if not self.merges:
                return ok({"merged": False, "message": "not now"})
            self.pull.update(merged=True, state="closed", merge_commit_sha="merge1")
            (self.world.clone / "state.json").write_text(json.dumps(self.world.committed(), indent=2) + "\n")
            return ok({"merged": True, "sha": "merge1"})
        if path == f"{at}/commits" and method == "GET":
            return Response(500, b"{}") if "commits" in self.refuse else ok(self.commits)
        ref = query.split("ref=")[1].split("&")[0] if "ref=" in query else ""
        if path == f"{at}/contents/state.json" and (ref in ("head1", "main") or ref in self.blocks):
            if ref == "head1":
                state = self.head_state if self.head_state is not None else self.world.committed()
            elif ref == "main":
                state = json.loads((self.world.clone / "state.json").read_text())
            else:
                state = {"access": self.blocks[ref]}
            return ok({"content": base64.b64encode(json.dumps(state).encode()).decode()})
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


class Ask:
    """A Fulfil request as changes.py reads it."""

    def __init__(self, id_: str, approve: str) -> None:
        self.id, self.approve_on_plan = id_, approve
        self.state, self.error, self.kind, self.mode, self.operation = "planning", "", "fulfil", "live", {}
        self.repository, self.created_at = STATE, 0.0

    @property
    def ended(self) -> bool:
        return self.state in ("done", "failed", "declined", "expired", "stopped")


class Asks:
    """approvals.Approvals and runs.Runs, as far as changes.py uses them."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, bool]] = []
        self.refuse = ""
        self.made: dict[str, Ask] = {}
        self.stopped: list[str] = []
        self.runs: dict[str, Any] = {}
        self.stop_refuses = False

    def press(self, repository: str, unit: str, actor: str, approve: bool = True) -> Ask | str:
        if self.refuse:
            return self.refuse
        self.asked.append((actor, approve))
        ask = Ask(f"req{len(self.made) + 1}", actor if approve else "")
        self.made[ask.id] = ask
        return ask

    def get(self, id_: str) -> Ask | None:
        return self.made.get(id_)

    def stop(self, run: Ask, actor: str) -> str:
        if self.stop_refuses:
            raise RuntimeError("the plan is being walked")
        self.stopped.append(f"{run.id} {actor}")
        return ""

    def listed(self) -> tuple[list[Ask], list[Ask]]:
        return [a for a in self.made.values() if not a.ended], [a for a in self.made.values() if a.ended]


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
        self.keys = Keys("team-key")
        self.callers = Callers(GitHubOIDC(self.keys.fetch, SITE, ()), None,
                               console=TeamRealm(self.keys.fetch, SITE, clock=lambda: self.now, client=CONSOLE_CLIENT))
        self.now = 1_796_936_400.0  # 2026-12-10T21:00Z
        self.asks = Asks()
        self.logged: list[str] = []
        self.takes_changes = True
        self._changes: Changes | None = None
        self.plan: list[str] | None = None  # the auth.access need's details on the walk after a merge
        self.walk_error = ""
        self.approvals = Approvals(self.engine, Ledger(self.storage), log=lambda line: None)
        document = journal(STATE, "", {"auth.access:team": "ready"})
        walk = Walk(STATE, "2026-12-09T13:00:00Z", 2.5, [document])
        self.engine.status.services[STATE] = Service(STATE, walk, "", walk.started_at)

    @property
    def clone(self) -> Path:
        return self.engine.clones.path(STATE)

    def blob(self) -> str:
        return blob_sha((self.clone / "state.json").read_bytes())

    @property
    def changes(self) -> Changes | None:
        if self._changes is None and self.proposals is not None and self.takes_changes:
            self._changes = Changes(self.asks, self.asks, self.proposals, self.engine,
                                    Ledger(self.storage, head=CHANGES, name="access-change.json"),
                                    log=self.logged.append, clock=lambda: self.now, new_id=lambda: "ch1")
            self.engine.check_unit = self.check_unit
        return self._changes

    def check_unit(self, repository: str, unit: str, by: str) -> Walk:
        if self.walk_error:
            return Walk(repository, "2026-12-10T21:00:00Z", 1.0, [], error=self.walk_error)
        document = journal(STATE, "", {"auth.access:team": "missing" if self.plan else "ready"},
                           details={"auth.access:team": self.plan or []})
        return Walk(repository, "2026-12-10T21:00:00Z", 1.0, [document])

    @property
    def client(self) -> TestClient:
        if self._client is None:
            self._client = TestClient(create_app(self.engine, Journals(self.storage), self.approvals,
                                                 callers=self.callers, site=SITE, proposals=self.proposals, changes=self.changes,
                                                 runs=self.asks))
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


@given(parsers.parse("the console asks for {email}, holding {roles}"))
def through_console(world: World, pubtest_ctx, email: str, roles: str) -> None:
    """Their token alone counts: the headers, which the proxy would not send there, name a controller."""
    controller(pubtest_ctx)
    held = [] if roles == "no role" else roles.split(", ")
    token = world.keys.mint({"iss": TEAM_ISSUER, "aud": SITE, "exp": int(world.now) + 300, "iat": int(world.now),
                             "azp": CONSOLE_CLIENT, "sub": "sub-of-someone", "email": email, "email_verified": True,
                             "access": held})
    carry_header(pubtest_ctx, "Authorization", f"Bearer {token}")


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


KIND = {"join": "person", "leave": "person", "add-person": "invite", "describe": "set", "grant": "set",
        "remove": "remove"}


def _confirm(pubtest_ctx, http_client, body: dict[str, Any]) -> None:
    send(pubtest_ctx, http_client, "POST", "/access/changes", json.dumps(body).encode(), "application/json")


def _one(change: dict[str, Any], blob: str) -> dict[str, Any]:
    """One change as the page confirms it: its kind, its subject, and the blob the page read."""
    subject = str(change.get("address") or change.get("set") or "").lower()
    return {"kind": KIND.get(str(change.get("change")), "person"), "subject": subject, "asked": [change], "blob": blob}


@when("I propose:")
def propose(pubtest_ctx, http_client, world: World, docstring: str) -> None:
    _confirm(pubtest_ctx, http_client, _one(json.loads(docstring), world.blob()))


@when(parsers.parse('I POST to "{path}" with the change:'))
def post_change(pubtest_ctx, http_client, world: World, path: str, docstring: str) -> None:
    body = _one(json.loads(docstring), world.blob())
    send(pubtest_ctx, http_client, "POST", path, json.dumps(body).encode(), "application/json")


@when(parsers.parse('I propose, with the blob "{blob}":'))
def propose_with(pubtest_ctx, http_client, blob: str, docstring: str) -> None:
    _confirm(pubtest_ctx, http_client, _one(json.loads(docstring), blob))


@when("I confirm:")
def confirm(pubtest_ctx, http_client, world: World, docstring: str) -> None:
    _confirm(pubtest_ctx, http_client, {**json.loads(docstring), "blob": world.blob()})


@given("the engine takes no changes")
def no_changes(world: World) -> None:
    world.takes_changes = False


@given(parsers.parse("a change for {address} is in flight"))
def in_flight(world: World, address: str) -> None:
    world.changes.current = Change("ch0", "person", address, [{"change": "join", "address": address, "set": "docs"}],
                                   ["put anna@example.org in the set docs"], "owner@example.eu", world.now,
                                   pull={"number": 12, "url": f"https://github.com/{STATE}/pull/12",
                                         "branch": "access/join-0a1b2c3d"})


@given("storage refuses the next write")
def refuse_next(world: World) -> None:
    world.storage.refuse_upload()


@given("storage refuses the write after next")
def refuse_after_next(world: World) -> None:
    world.storage.refuse_upload(2)


@then(parsers.parse('the change in flight expects "{first}" and "{second}"'))
def expects(world: World, first: str, second: str) -> None:
    assert world.changes.current.lines == sorted([first, second]), world.changes.current.lines


@then(parsers.parse("the pull request #{number:d} was closed and its branch deleted"))
def closed(world: World, number: int) -> None:
    assert ("PATCH", f"/repos/{STATE}/pulls/{number}", {"state": "closed"}) in world.github.writes
    assert "access/join-0a1b2c3d" in world.github.deleted


@then(parsers.parse("GitHub was asked for {slug}'s pubrules.json once"))
def asked_config_once(world: World, slug: str) -> None:
    assert sum(1 for m, p, _ in world.github.asked if p == f"/repos/{slug}/contents/pubrules.json") == 1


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


@then(parsers.parse('I GET "{path}" and am refused with "{text}"'))
def refused_page(pubtest_ctx, http_client, path: str, text: str) -> None:
    send(pubtest_ctx, http_client, "GET", path)
    assert pubtest_ctx.answer.status == 403 and text in pubtest_ctx.answer.text


@given(parsers.parse("the converger's last check found {address} switched off"))
def switched_off(world: World, address: str) -> None:
    (document,) = world.engine.status.services[STATE].last.documents
    document["needs"][0]["details"] = [f"{address} is in config for data, and their account is switched off or "
                                       "removed: off-limits, pending removal from config"]


@then(parsers.parse("the commit's state.json names no {address}"))
def names_no(world: World, address: str) -> None:
    assert address not in world.committed()["access"]["people"]


@when(parsers.parse('I remove "{address}"'))
def remove(pubtest_ctx, http_client, address: str) -> None:
    body = {"address": address, "confirm": address}
    send(pubtest_ctx, http_client, "POST", "/access/removals", json.dumps(body).encode(), "application/json")


# --- A confirmed change, step by step (changes.feature)

@given(parsers.parse("{by} confirmed putting {address} in {name}"))
def confirmed(world: World, by: str, address: str, name: str) -> None:
    world.changes.start("person", address, [{"change": "join", "address": address, "set": name}], by, world.blob())


@given("the engine takes a step")
@when("the engine takes a step")
def step(world: World) -> None:
    world.changes.tick()


@given(parsers.parse("GitHub shows the pull request {state}"))
def mergeable(world: World, state: str) -> None:
    world.github.pull["mergeable_state"] = state


@given(parsers.parse('the check "{name}" ended "{conclusion}"'))
def check_ended(world: World, name: str, conclusion: str) -> None:
    world.github.checks = [{"name": "integrations / scan", "status": "in_progress", "conclusion": None},
                           {"name": name, "status": "completed", "conclusion": conclusion}]


@given("GitHub will not give main's rules")
def no_rules(world: World) -> None:
    world.github.refuse.add("rules")


@when(parsers.parse("the engine queues putting back {address} in {name}"))
def queue_put_back(world: World, address: str, name: str) -> None:
    assert world.changes.queue("put-back", address, [{"change": "add-person", "address": address, "sets": [name]}],
                               "owner@example.eu", note="Put back.") == ""


@then(parsers.parse('the change in flight expects only "{line}"'))
def expects(world: World, line: str) -> None:
    assert world.changes.current is not None and world.changes.current.lines == [line], \
        world.changes.current and world.changes.current.lines


@given(parsers.parse('the pull request is clean and changes "{files}"'))
def other_files(world: World, files: str) -> None:
    world.github.pull["mergeable_state"] = "clean"
    world.github.files = [{"filename": f} for f in files.split(", ")]


@given("the pull request is clean with another access block")
def other_block(world: World) -> None:
    world.github.pull["mergeable_state"] = "clean"
    state = world.committed()
    state["access"]["people"]["anna@example.org"]["sets"] = ["data", "docs", "access-proposer"]
    world.github.head_state = state


@given("the pull request is clean and changes the owner")
def other_owner(world: World) -> None:
    world.github.pull["mergeable_state"] = "clean"
    world.github.head_state = {**world.committed(), "owner": "Someone"}


@given("GitHub will not merge it now")
def no_merge(world: World) -> None:
    world.github.merges = False


@given("the pull request was merged on GitHub")
def merged_elsewhere(world: World) -> None:
    world.github.pull.update(merged=True, state="closed", merge_commit_sha="merge9")


@given(parsers.parse("the pull request is {how} on GitHub"))
def pull_how(world: World, how: str) -> None:
    if how == "closed":
        world.github.pull["state"] = "closed"
    else:
        world.github.refuse.add("gone")


@given("GitHub fails to show the pull request")
def pull_fails(world: World) -> None:
    world.github.refuse.add("pull")


@given("the change is merged")
def change_merged(world: World) -> None:
    merged_elsewhere(world)
    world.changes.tick()
    assert world.changes.current.step == "merged"
    (world.clone / "state.json").write_text(json.dumps(world.committed(), indent=2) + "\n")


@given(parsers.parse('the walk after the merge plans "{first}" and "{second}"'))
def plans_two(world: World, first: str, second: str) -> None:
    world.plan = [first, second, "the set ghosts is in Keycloak and no permission reaches it in config"]


@given(parsers.re(r'the walk after the merge plans "(?P<line>[^"]*)"$'))
def plans(world: World, line: str) -> None:
    world.plan = [line]


@given("the walk after the merge plans nothing")
def plans_nothing(world: World) -> None:
    world.plan = []


@given("the walk after the merge fails")
def walk_fails(world: World) -> None:
    world.walk_error = "pubdeploy failed"


@given("main's access block has moved on")
def moved_on(world: World) -> None:
    state = json.loads((world.clone / "state.json").read_text())
    state["access"]["people"]["zed@example.org"] = {"sets": ["data"]}
    (world.clone / "state.json").write_text(json.dumps(state, indent=2) + "\n")


@given(parsers.parse('the Fulfil cannot be asked for: "{why}"'))
def press_refused(world: World, why: str) -> None:
    world.walk_error = ""
    world.asks.refuse = why


@given("a round is walking release-state")
def round_walking(world: World) -> None:
    world.walk_error = ""
    assert world.engine.walking(STATE).acquire(blocking=False)


@given(parsers.parse('the Fulfil is "{state}"'))
def fulfil_is(world: World, state: str) -> None:
    ask = world.asks.made["req1"]
    ask.state = state
    ask.error = "it broke" if state == "failed" else ""


@given("the Fulfil awaits a decision")
def fulfil_awaits(world: World) -> None:
    ask = world.asks.made["req1"]
    ask.state, ask.approve_on_plan = "awaiting", ""


@given("the Fulfil request is gone")
def fulfil_gone(world: World) -> None:
    world.asks.made.clear()


@given("the run refuses to stop")
def stop_refuses(world: World) -> None:
    world.asks.stop_refuses = True


@given(parsers.parse("{minutes:d} minutes have passed"))
def passed(world: World, minutes: int) -> None:
    world.now += minutes * 60


@when(parsers.parse("{by} asks to cancel the change"))
def ask_cancel(world: World, by: str) -> None:
    world.changes.ask_cancel("ch1", by)


@when("the engine starts again")
def restart(world: World) -> None:
    again = Changes(world.asks, world.asks, world.proposals, world.engine,
                    Ledger(world.storage, head=CHANGES, name="access-change.json"), new_id=lambda: "ch1")
    again.start_up()
    world._changes = again


@given(parsers.parse("the engine queues the removal of {address}"))
@when(parsers.parse("the engine queues the removal of {address}"))
def queue_removal(world: World, address: str) -> None:
    assert world.changes.queue("remove", address, [{"change": "remove", "address": address}], "owner@example.eu",
                               note="Removed.") == ""


def _latest(world: World) -> Change:
    return world.changes.current or world.changes.done[-1]


@then(parsers.parse('the change is "{step}"'))
def change_is(world: World, step: str) -> None:
    assert _latest(world).step == step, (_latest(world).step, _latest(world).said, world.logged)


@then(parsers.parse('the change says "{text}"'))
def change_says(world: World, text: str) -> None:
    assert text in _latest(world).said, _latest(world).said


@then(parsers.parse('the change\'s history reads "{steps}"'))
def history_reads(world: World, steps: str) -> None:
    assert ", ".join(h["step"] for h in _latest(world).history) == steps


@then(parsers.parse('the change\'s cancel was asked by "{by}"'))
def cancel_by(world: World, by: str) -> None:
    assert _latest(world).cancel["by"] == by


@then("no change is in flight")
def nothing_in_flight(world: World) -> None:
    assert world.changes.current is None


@then(parsers.parse('the change in flight is "{id_}", "{step}"'))
def in_flight_is(world: World, id_: str, step: str) -> None:
    assert (world.changes.current.id, world.changes.current.step) == (id_, step)


@then(parsers.parse('the change in flight is "{id_}", "{step}" for "{address}" removed'))
def in_flight_removal(world: World, id_: str, step: str, address: str) -> None:
    current = world.changes.current
    assert (current.id, current.step, current.kind, current.subject) == (id_, step, "remove", address)
    assert "Removed." in world.github.pulls[-1]["body"]


@then("GitHub merged nothing")
def merged_nothing(world: World) -> None:
    assert not [w for w in world.github.writes if w[1].endswith("/merge")]


@then(parsers.parse('GitHub merged #{number:d} by merge commit at "{sha}"'))
def merged_by_commit(world: World, number: int, sha: str) -> None:
    assert ("PUT", f"/repos/{STATE}/pulls/{number}/merge", {"merge_method": "merge", "sha": sha}) in world.github.writes


@then(parsers.parse('GitHub was asked to update #{number:d}\'s branch from "{sha}"'))
def updated(world: World, number: int, sha: str) -> None:
    assert ("PUT", f"/repos/{STATE}/pulls/{number}/update-branch", {"expected_head_sha": sha}) in world.github.writes


@then(parsers.parse("the Fulfil was asked for by {by}, approved"))
def asked_approved(world: World, by: str) -> None:
    assert world.asks.asked == [(by, True)]


@then(parsers.parse("the Fulfil was asked for by {by}, awaiting a decision"))
def asked_awaiting(world: World, by: str) -> None:
    assert world.asks.asked == [(by, False)]


@then("no Fulfil was asked for")
def no_fulfil(world: World) -> None:
    assert world.asks.asked == []


@then(parsers.parse("the run {id_} was stopped by {by}"))
def run_stopped(world: World, id_: str, by: str) -> None:
    assert world.asks.stopped == [f"{id_} {by}"]


@then(parsers.parse('the engine logged "{text}"'))
def logged(world: World, text: str) -> None:
    assert any(text in line for line in world.logged), world.logged


# --- The Team tab, a person's page and their Log (people.feature)

@given(parsers.parse('the access block also names {first} in "{held}" and {second} in "{other}"'))
def also_names(world: World, first: str, held: str, second: str, other: str) -> None:
    state = json.loads((world.clone / "state.json").read_text())
    state["access"]["people"][first] = {"sets": held.split(", ")}
    state["access"]["people"][second] = {"sets": other.split(", ")}
    (world.clone / "state.json").write_text(json.dumps(state, indent=2) + "\n")


@given(parsers.parse('the access block also names {count:d} people in "{held}"'))
def also_many(world: World, count: int, held: str) -> None:
    state = json.loads((world.clone / "state.json").read_text())
    for n in range(count):
        state["access"]["people"][f"p{n:02d}@example.org"] = {"sets": [held]}
    (world.clone / "state.json").write_text(json.dumps(state, indent=2) + "\n")


@given("the slug vectors @sustenaut/ui ships", target_fixture="vectors")
def slug_vectors() -> dict:
    return json.loads((Path(__file__).parent.parent / "slug-vectors.json").read_text())


@when("each vector is read through slug_of and email_of", target_fixture="read")
def slug_read(vectors: dict) -> dict:
    from convergence.access import email_of, slug_of
    forms = [f for p in vectors["pairs"] for f in [p["slug"], *p["also"]]] + vectors["none"]
    return {"slugs": {p["email"]: slug_of(p["email"]) for p in vectors["pairs"]},
            "emails": {f: email_of(f) for f in forms}}


@then("each address gives its slug, each form reads back, and no other entry names an address")
def slug_holds(vectors: dict, read: dict) -> None:
    for pair in vectors["pairs"]:
        assert read["slugs"][pair["email"]] == pair["slug"]
        for form in [pair["slug"], *pair["also"]]:
            assert read["emails"][form] == pair["email"], form
    for form in vectors["none"]:
        assert read["emails"][form] is None, form


@given(parsers.parse('state.json\'s history put {address} in "{first}" at {one} and in "{second}" at {two}, '
                     'with a Fulfil after {after}'))
def history(world: World, address: str, first: str, one: str, second: str, two: str, after: str) -> None:
    def block(sets: str) -> dict[str, Any]:
        return {"controllers": ["owner@example.eu"], "people": {address: {"sets": sets.split(", ")}}}
    world.github.blocks = {two: block(second), one: block(first), "c0": {"people": {}}, "c00": {"people": {}}}
    world.github.commits = [
        {"sha": two, "html_url": f"https://github.com/{STATE}/commit/{two}",
         "commit": {"message": "access: put them in docs\n\nmore", "committer": {"date": "2026-12-10T20:00:00Z"}}},
        {"sha": "c00", "commit": {}},  # touched state.json, not them: the two blocks name nobody
        {"sha": one, "html_url": f"https://github.com/{STATE}/commit/{one}",
         "commit": {"message": "", "committer": {"date": "2026-12-01T10:00:00Z"}}},
        {"sha": "c0", "commit": {}},
        {"sha": "c-1", "commit": {}}]
    world.github.blocks["c-1"] = {"people": {}}
    world.github.blocks["c00"] = world.github.blocks[one]
    from convergence.approvals import Ask as Request
    from convergence.callers import Requester
    for id_, at in (("req0", 1_796_000_000.0), ("req1", 1_796_125_000.0)):  # before c1, and after it
        world.approvals.asks[id_] = Request(id_, "fulfil", Requester("person", "owner@example.eu",
                                                                     actor="owner@example.eu"),
                                            STATE, "", at, at + 3600, state="done", mode="live",
                                            changes=[{"state": "done", "at": "2026-12-01T12:00:00Z", "by": "engine"}])


@given(parsers.parse("{address} had a Resend invitation run"))
def resend_run(world: World, address: str) -> None:
    from types import SimpleNamespace
    world.asks.runs["r1"] = SimpleNamespace(id="r1", operation={"kind": "access-resend", "address": address},
                                            created_at=1_796_900_000.0, state="done", ended=True,
                                            approver="owner@example.eu")
    world.asks.runs["r2"] = SimpleNamespace(id="r2", operation={"kind": "access-resend", "address": "bob@example.org"},
                                            created_at=1_796_900_000.0, state="done", ended=True, approver="x")


@given("GitHub fails to give state.json's history")
def history_fails(world: World) -> None:
    world.github.refuse.add("commits")


@then(parsers.parse("GitHub was asked for state.json at {sha} once"))
def asked_block_once(world: World, sha: str) -> None:
    assert sum(1 for _, p, _ in world.github.asked if p.endswith(f"/contents/state.json?ref={sha}")) == 1


@then(parsers.parse('the log\'s entries are "{types}"'))
def log_entries(pubtest_ctx, types: str) -> None:
    assert ", ".join(e["type"] for e in _data(pubtest_ctx)["entries"]) == types, _data(pubtest_ctx)


@then(parsers.parse("the log's commit {sha} was applied by the Fulfil {id_}"))
def log_fulfil(pubtest_ctx, sha: str, id_: str) -> None:
    (commit,) = [e for e in _data(pubtest_ctx)["entries"] if e["type"] == "commit" and e["sha"] == sha]
    assert commit["fulfil"]["id"] == id_ and commit["fulfil"]["url"] == f"/runs/{id_}"


# --- A freeze's hold on the lock (freezes.py)

@given(parsers.parse('a freeze holds the change lock until "{until}"'))
def freeze_holds(world: World, until: str) -> None:
    world.changes.take_hold({"id": "f1", "what": "auth", "until": until, "by": "owner@example.eu"})


@when("a freeze asks for the change lock")
def freeze_asks(world: World) -> None:
    try:
        world.changes.take_hold({"id": "f1", "what": "auth", "until": "2026-12-10T21:30:00Z", "by": "owner@example.eu"})
        world.freeze_refused = ""
    except Busy as e:
        world.freeze_refused = str(e)


@then(parsers.parse('the freeze is refused, saying "{text}"'))
def freeze_refused(world: World, text: str) -> None:
    assert text in world.freeze_refused, world.freeze_refused
    assert world.changes.hold is None


@when("the freeze releases the change lock")
def freeze_releases(world: World) -> None:
    world.changes.release_hold()


@then("a freeze still holds the change lock")
def freeze_still_holds(world: World) -> None:
    assert world.changes.hold is not None and world.changes.hold["id"] == "f1"


NETWORK = "Sustenaut/cubletgraph-data"


def _network_clone(world: World) -> Path:
    return world.engine.clones.path(NETWORK)


@given(parsers.parse('cubletgraph-data holds a graph file with 2 nodes at the commit "{commit}"'))
def network_files(world: World, commit: str) -> None:
    graph = {"format": 1, "layer": "code", "nodes": [
        {"id": "code:package/alpha", "kind": "package", "label": "alpha"},
        {"id": "code:package/beta", "kind": "package", "label": "beta"}], "links": []}
    kinds = {"format": 1, "layer": "code", "hosts": ["github.com"], "kinds": {}}
    folder = _network_clone(world) / "graph"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "code.graph.json").write_text(json.dumps(graph))
    (folder / "code.kinds.json").write_text(json.dumps(kinds))
    calls: list[list[str]] = []
    world.network_calls = calls

    def runner(argv: list[str], cwd: Path, env: Any, timeout: float) -> Ran:
        calls.append(argv)
        return Ran(0, commit + "\n" if argv[:2] == ["git", "rev-parse"] else "", "")
    world.engine.clones.runner = runner


@given(parsers.parse("its graph file says {text}"))
def network_file_says(world: World, text: str) -> None:
    (_network_clone(world) / "graph" / "code.graph.json").write_text(text)


@given("cubletgraph-data holds no graph files")
def network_empty(world: World) -> None:
    _network_clone(world).mkdir(parents=True, exist_ok=True)


@given("cubletgraph-data can't be cloned")
def network_refused(world: World) -> None:
    world.engine.clones.runner = lambda argv, cwd, env, timeout: (
        Ran(128, "", "fatal: repository not found\n") if argv[1] in ("clone", "fetch") else Ran(0, "", ""))


@when(parsers.parse('I GET "{path}" twice, the second time with the commit it answered'))
def get_twice_with_tag(pubtest_ctx, http_client, path: str) -> None:
    send(pubtest_ctx, http_client, "GET", path)
    carry_header(pubtest_ctx, "If-None-Match", pubtest_ctx.answer.headers["etag"])
    send(pubtest_ctx, http_client, "GET", path)


@then(parsers.parse("cubletgraph-data was cloned or fetched {times:d} time"))
def network_fetched(world: World, times: int) -> None:
    assert sum(1 for argv in world.network_calls if argv[1] in ("clone", "fetch")) == times
