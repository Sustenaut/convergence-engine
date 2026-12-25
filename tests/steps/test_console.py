"""Steps for the paths the console's server asks (console.feature): the person's token alone
says who asks, the shared token vectors, and the proxy's line for every such path."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from pytest_bdd import given, parsers, scenarios, then, when

from convergence.callers import CONSOLE_CLIENT, Callers, Refused, TeamRealm
from convergence.journals import Journals
from convergence.page import CONSOLE, create_app

from .world import SITE, World, answered, person

scenarios("console.feature")

ROOT = Path(__file__).resolve().parents[2]
VECTORS = ROOT / "tests" / "vectors" / "team-tokens.json"
# What a route calls to read a bearer token: a caller's, a run's executor's, or a release's.
READS_BEARER = {"requester_of", "executor_of", "cut_of"}


@pytest.fixture
def world(tmp_path: Path, ctx: Any) -> World:
    made = World(tmp_path)
    made.ctx = ctx
    return made


def _ask(world: World, path: str, token: str = "", **headers: str) -> Any:
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return world.client.get(path, headers=headers)


@given(parsers.re("an engine with (?P<what>no callers|callers but not the console)"))
def without_console(world: World, what: str) -> None:
    callers = None if what == "no callers" else Callers(world.callers.github, None, team=world.callers.team)
    world.client = TestClient(create_app(world.engine, Journals(world.storage), world.approvals, callers, site=SITE))


@when(parsers.parse('the console asks for {path} as a person in the group "{group}"'))
def console_asks(world: World, path: str, group: str) -> None:
    world.answer = answered(world.ctx, _ask(world, path, world.person_token(["people", group], azp=CONSOLE_CLIENT)))


@when(parsers.parse('the console asks twice for {path} as a person in the group "{group}"'))
def console_asks_twice(world: World, path: str, group: str) -> None:
    token = world.person_token([group], azp=CONSOLE_CLIENT)
    first = _ask(world, path, token)
    world.answer = answered(world.ctx, _ask(world, path, token, **{"If-None-Match": first.headers["etag"]}))


@when(parsers.parse("the console asks for {path} with {what}, and X-Forwarded headers naming a person with "
                    "the role convergence"))
def console_asks_with(world: World, path: str, what: str) -> None:
    token = {"no token": "",
             "a token of a person in no group": world.person_token(["people"], azp=CONSOLE_CLIENT),
             "a person's token from the CLI": world.person_token(["convergence"]),
             "a GitHub run's token": world.token()}[what]
    world.answer = answered(world.ctx, _ask(world, path, token, **person()))


@when("a person's token from the console asks for a gate")
def console_token_elsewhere(world: World) -> None:
    token = world.person_token(["convergence"], azp=CONSOLE_CLIENT)
    world.answer = answered(world.ctx, world.client.post("/requests", json={"kind": "gate", "plan": "x"},
                                                         headers={"Authorization": f"Bearer {token}"}))


@then("the team realm's keys were fetched 1 time")
def realm_keys_fetched_once(world: World) -> None:
    assert world.team_keys.fetched == 1


# --- The shared tokens


@when("the console's token check reads each token of tests/vectors/team-tokens.json")
def read_vectors(world: World) -> None:
    world.vectors = json.loads(VECTORS.read_text())
    v = world.vectors
    realm = TeamRealm(lambda: v["jwks"], v["audience"], issuer=v["issuer"], clock=lambda: v["now"],
                      client=v["client"])
    world.said = {}
    for each in v["tokens"]:
        try:
            found = realm.verify(each["token"])
            world.said[each["name"]] = (200, "", {"email": found.name, "subject": found.subject,
                                                  "access": list(found.groups)})
        except Refused as e:
            world.said[each["name"]] = (e.status, e.reason, None)


@then("each gets the answer written beside it")
def vectors_answered(world: World) -> None:
    person_ = world.vectors["person"]
    assert world.said == {t["name"]: (t["status"], t["refused"], person_ if t["status"] == 200 else None)
                          for t in world.vectors["tokens"]}


# --- The proxy's lines


@when("I compare the engine's routes with k8s/oauth2-proxy.yaml's skip-auth lines")
def read_routes(world: World) -> None:
    deployment = next(d for d in yaml.safe_load_all((ROOT / "k8s" / "oauth2-proxy.yaml").read_text())
                      if d["kind"] == "Deployment")
    args = deployment["spec"]["template"]["spec"]["containers"][0]["args"]
    world.lines_open = [a.split("=", 2)[1:] for a in args if a.startswith("--skip-auth-route=")]
    routes = [(method, re.sub(r"\{\w+\}", "a1-b2", r.path), r) for r in world.client.app.routes for method in r.methods]
    world.bearer = {(method, path) for method, path, r in routes
                    if path.startswith(CONSOLE) or READS_BEARER & set(r.endpoint.__code__.co_freevars)}


@then("each route that takes a bearer token has its line")
def routes_have_lines(world: World) -> None:
    assert ("GET", "/console/operations") in world.bearer and ("POST", "/requests") in world.bearer
    assert [r for r in sorted(world.bearer) if not any(m == r[0] and re.search(p, r[1]) for m, p in world.lines_open)] \
        == []


@then("each line but /healthz's and /busy's is for such a route")
def lines_have_routes(world: World) -> None:
    assert [p for m, p in world.lines_open if not any(m == r[0] and re.search(p, r[1]) for r in world.bearer)] \
        == ["^/healthz$", "^/busy$"]
