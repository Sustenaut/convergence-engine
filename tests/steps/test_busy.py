"""Steps for GET /busy (busy.py) and the deploy's wait on it (scripts/wait-until-quiet.sh),
the script run as the deploy runs it, against a local server."""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from pytest_bdd import given, parsers, scenarios, then, when

from convergence.approvals import Approvals, Ask, Ledger
from convergence.callers import Requester
from convergence.clones import Clones
from convergence.config import settings
from convergence.engine import Engine
from convergence.journals import Journals
from convergence.live import Live
from convergence.page import create_app
from convergence.releases import Release
from convergence.runs import Run
from convergence.waves import Wave

from .fakes import Storage
from .world import client_of

scenarios("busy.feature")

ROOT = Path(__file__).resolve().parents[2]
NOW = 1_000_000.0
WHO = Requester("person", "someone@example.org", "")


class World:
    def __init__(self, tmp: Path) -> None:
        engine, storage = Engine(settings({"CONVERGENCE_WORK": str(tmp)}), Clones(tmp), lambda: "t", None, base_env={}), Storage()
        self.approvals = Approvals(engine, Ledger(storage), log=lambda line: None)
        self.runs = SimpleNamespace(runs={})
        self.releases = SimpleNamespace(releases={}, on_verified=lambda release: None)
        self.waves = SimpleNamespace(waves={})
        self.freezes = SimpleNamespace(current=None)
        self.live = Live(engine, None, lambda url: True, None)
        self.client = TestClient(create_app(engine, Journals(storage), self.approvals, runs=self.runs,
                                            releases=self.releases, waves=self.waves, freezes=self.freezes,
                                            live=self.live))

    def release(self, state: str, wave: str = "") -> None:
        id_ = f"r{len(self.releases.releases)}"
        self.releases.releases[id_] = Release(id_, WHO, "pubrel", "a" * 64, NOW, state=state, wave=wave,
                                              repository="Sustenaut/pubrel", approver="Schryer")

    def ask(self, state: str, kind: str = "fulfil") -> Ask:
        ask = Ask("a1", kind, WHO, "Sustenaut/notifier", "notifier", NOW, NOW + 60, state=state)
        self.approvals.asks[ask.id] = ask
        return ask


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


@pytest.fixture
def http_client(world: World):
    return client_of(world)


@given(parsers.parse('a release that is "{state}"'))
def a_release(world: World, state: str) -> None:
    world.release(state)


@given(parsers.parse('an engine that cuts nothing, with a release that is "{state}"'))
def cuts_nothing(world: World, state: str) -> None:
    world.releases.on_verified = None
    world.release(state)


@given(parsers.parse('an approved wave with a release "{one}" and a release "{other}"'))
def a_wave(world: World, one: str, other: str) -> None:
    world.waves.waves["w1"] = Wave("w1", WHO, [], "b" * 64, NOW, state="approved", approver="Schryer")
    for state in (one, other):
        world.release(state, "w1")


@given(parsers.parse('a run that is "{state}"'))
def a_run(world: World, state: str) -> None:
    """A live run, and the request it was made with, which is not counted beside it."""
    ask = world.ask(state)
    world.runs.runs[ask.id] = Run(ask.id, ask.id, ask.repository, ask.unit, "fulfil", NOW, NOW + 60, state=state)


@given(parsers.parse('a request that is "{state}"'))
def a_request(world: World, state: str) -> None:
    world.ask(state)


@given(parsers.parse('a gate that is "{state}"'))
def a_gate(world: World, state: str) -> None:
    world.ask(state, "gate")


@given(parsers.parse('a live deploy that is "{state}"'))
def a_live_deploy(world: World, state: str) -> None:
    world.live.legs.append({"id": "integrations-0.29.4", "repository": "Sustenaut/integrations", "version": "0.29.4",
                            "state": state, "at": "2026-12-29T20:00:00Z"})


@given(parsers.re(r'(a|an) (?P<kind>freeze|admin window) that is "(?P<state>[^"]+)"'))
def a_freeze(world: World, kind: str, state: str) -> None:
    world.freezes.current = {"id": "20261225T090000Z", "state": state, "at": "2026-12-25T09:00:00Z",
                             "repository": "Sustenaut/auth", "by": "someone@example.org", "reason": "an update",
                             **({"kind": "window"} if kind == "admin window" else {})}


def _open(ctx: Any) -> list[dict[str, str]]:
    said = json.loads(ctx.answer.body)
    assert said["busy"] == bool(said["open"])
    return said["open"]


@then(parsers.parse('the open work is "{found}"'))
def open_work(ctx: Any, found: str) -> None:
    assert (", ".join(f"{o['kind']} {o['state']}" for o in _open(ctx)) or "nothing") == found


@then("each open thing has only a kind, an id, a state and a time")
def nothing_private(ctx: Any) -> None:
    found = _open(ctx)
    assert [o["kind"] for o in found] == ["wave", "release", "release", "run", "freeze"]
    assert all(set(o) == {"kind", "id", "state", "since"} for o in found)
    assert all(word not in json.dumps(found) for word in ("Sustenaut", "pubrel", "Schryer", "someone", "an update"))


# --- The deploy's side

BUSY = {"format": "busy/1", "busy": True, "open": [{"kind": "wave", "id": "w1", "state": "approved", "since": "T"}]}
ANSWERS = {"quiet": (200, json.dumps({"format": "busy/1", "busy": False, "open": []})), "busy": (200, json.dumps(BUSY)),
           "error": (502, "Bad Gateway"), "sign-in page": (200, "<!doctype html><title>Sign in</title>"),
           "garbage": (200, '{"format": "busy/1"'), "other format": (200, json.dumps({**BUSY, "format": "busy/2"}))}


class Site:
    """The engine's address, answering each look in turn (the last again and again)."""

    def __init__(self, answers: list[str]) -> None:
        self.asked, self.env = [], {"INTERVAL": "0", "RETRY": "0"}
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                status, body = ANSWERS[answers[min(len(site.asked), len(answers) - 1)]]
                site.asked.append(self.path)
                self.send_response(status)
                self.end_headers()
                self.wfile.write(body.encode())

            def log_message(self, *args: Any) -> None:
                """Nothing on the tests' output."""

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def sites():
    made: list[Site] = []
    yield made
    for site in made:
        site.server.shutdown()
        site.server.server_close()


@given(parsers.re(r"an engine that answers (?P<answers>.+)"), target_fixture="site")
def answering(sites: list[Site], answers: str) -> Site:
    sites.append(Site(answers.split(", ")))
    return sites[-1]


@given(parsers.parse("the deploy waits {minutes:d} minutes at most"))
def at_most(site: Site, minutes: int) -> None:
    site.env["WAIT"] = str(minutes)


@given(parsers.parse("the engine went back after the deploy had asked {times:d} times"))
def went_back(site: Site, tmp_path: Path, times: int) -> None:
    """k8s-deploy.yml's own program in HELD: `stops` ends 0 once a hold keeps this deploy back."""
    held = tmp_path / "held"
    held.write_text(f'#!/bin/sh\n[ "$1" = stops ] || exit 2\necho >> "$0.asked"\n[ "$(wc -l < "$0.asked")" -gt {times} ]\n')
    held.chmod(0o755)
    site.env["HELD"] = str(held)


@given('the deploy was started with "anyway"')
def anyway(site: Site) -> None:
    site.env["DEPLOY_ANYWAY"] = "true"


@when("the deploy asks whether it may go on", target_fixture="ran")
def asks(site: Site, ctx: Any) -> subprocess.CompletedProcess[str]:
    ctx.acting()
    return subprocess.run([ROOT / "scripts" / "wait-until-quiet.sh", f"http://127.0.0.1:{site.server.server_port}"],
                          env={"PATH": os.environ["PATH"], "NO_PROXY": "127.0.0.1", **site.env},
                          capture_output=True, text=True, timeout=30, check=False)


@then(parsers.re(r'it (?P<does>goes on|stops), having asked (?P<times>\d+) times and saying "(?P<said>.+)"'))
def went(site: Site, ran: subprocess.CompletedProcess[str], does: str, times: str, said: str) -> None:
    assert ran.returncode == (0 if does == "goes on" else 1), ran.stdout + ran.stderr
    assert site.asked == ["/busy"] * int(times)
    assert said in ran.stdout


@when("I read the deploy workflow", target_fixture="workflow")
def read_workflow(ctx: Any) -> dict[Any, Any]:
    ctx.acting()
    return yaml.safe_load((ROOT / ".github" / "workflows" / "deploy.yml").read_text())


@then("its render step starts with the wait, on the ingress's host")
def render_waits(workflow: dict[Any, Any]) -> None:
    host = yaml.safe_load((ROOT / "k8s" / "ingress.yaml").read_text())["spec"]["rules"][0]["host"]
    assert workflow["jobs"]["deploy"]["with"]["render"].splitlines()[0] == \
        f"DEPLOY_ANYWAY='${{{{ inputs.anyway || (inputs.commit != '' && !inputs.patch) }}}}' ../scripts/wait-until-quiet.sh https://{host}"


@then('"anyway" is an input of a run by hand, off unless chosen')
def anyway_input(workflow: dict[Any, Any]) -> None:
    given_ = workflow[True]["workflow_dispatch"]["inputs"]["anyway"]  # YAML 1.1 reads the key `on` as true
    assert (given_["type"], given_["default"]) == ("boolean", False)


@then(parsers.re(r'a run with (?P<given>.+) asks (?P<what>nothing|first)'))
def asks_first(workflow: dict[Any, Any], given: str, what: str) -> None:
    """Works GitHub's expression out with the inputs that are given, the others at what they start as."""
    inputs = {name: each["default"] for name, each in workflow[True]["workflow_dispatch"]["inputs"].items()}
    inputs |= {name: name not in ("commit", "digest") or "a" * 40 for name in given.split(", ") if name != "none"}
    found = re.search(r"DEPLOY_ANYWAY='\$\{\{ (.+?) \}\}'", workflow["jobs"]["deploy"]["with"]["render"])
    assert found
    said = re.sub(r"!(?!=)", " not ", found[1].replace("&&", " and ").replace("||", " or "))
    assert eval(said, {"inputs": SimpleNamespace(**inputs)}) is (what == "nothing")  # noqa: S307 - the repository's own text


@then("going back asks nothing, and the hold ends only when a run says so")
def going_back(workflow: dict[Any, Any]) -> None:
    given_, passed = workflow[True]["workflow_dispatch"]["inputs"], workflow["jobs"]["deploy"]["with"]
    assert "inputs.commit != ''" in passed["render"].splitlines()[0]
    assert (given_["end_hold"]["type"], given_["end_hold"]["default"]) == ("boolean", False)
    assert (passed["commit"], passed["end-hold"]) == ("${{ inputs.commit || '' }}", "${{ inputs.end_hold || false }}")
