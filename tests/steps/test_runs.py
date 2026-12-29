"""Steps for live runs: the engine, its requests and pages as world.py makes them, with
`pubdeploy machine` faked by the runner and each need's walk by a fake process."""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from integrations.calls import Refused, Unavailable
from pubdeploy import machine as need_machine
from pytest_bdd import given, parsers, scenarios, then, when

from convergence.approvals import Ledger
from convergence.callers import CONSOLE_CLIENT
from convergence.clones import Ran
from convergence.executor import Executor, Popen
from convergence.jobs import chooser, job_name
from convergence.journals import Journals
from convergence.page import create_app
from convergence.runs import HEAD, Runs

from .fakes import Storage, journal
from .needs_steps import *  # noqa: F403 - console-needs.feature's steps, on this module's live world
from .upgrade_steps import *  # noqa: F403 - upgrades.feature's steps, on this module's live world
from .drill_steps import *  # noqa: F403 - drills.feature's steps, on this module's live world
from .world import REPOSITORY, SITE, WHO, World, answered, person

scenarios("runs.feature")
scenarios("console-needs.feature")
scenarios("runpage.feature")
scenarios("jobs.feature")
scenarios("removals.feature")
scenarios("putback.feature")
scenarios("upgrades.feature")
scenarios("drills.feature")

WARNING = "it migrates the database"


class Proc:
    """A need's walk: what it prints once it ends, and how it ends."""

    def __init__(self, spawn: Spawn, need: str, fulfil: bool, outcome):
        self.spawn, self.need, self.fulfil, self.outcome = spawn, need, fulfil, outcome
        self.terminated = False
        self.budgeted = False

    def printed(self, state: str, detail: str = "", need: str | None = None):
        document = journal(states={need or self.need: state})
        if detail:
            document["needs"][0]["details"] = [detail]
        return 0, json.dumps(document), ""

    def poll(self, timeout: float):
        if self.terminated:
            return -15, "", "terminated"
        if self.budgeted:  # pubdeploy's walk on SIGUSR1: the step ends unknown, its journal kept
            return self.printed("unknown", "its budget ended at the stop")
        kind, *rest = self.outcome
        if kind == "gate":
            return self.printed("ready") if self.spawn.gates[self.need].wait(timeout) else None
        if kind == "barrier":
            try:
                self.spawn.barrier.wait(5)
            except threading.BrokenBarrierError:
                return 1, "", "alone"
            return self.printed("ready")
        if kind == "hang":  # it never ends by itself: only its deadline or a stop ends it
            self.spawn.never.wait(timeout)
            return None
        if kind == "garbage":
            return 2, "", "pubdeploy: no\n"
        if kind == "other":
            return self.printed("ready", need="k8s.secret:other")
        return self.printed(kind, *rest)

    def terminate(self) -> None:
        self.terminated = True

    def budget(self) -> None:
        self.budgeted = True


class Spawn:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.outcomes: dict[tuple[str, bool], tuple] = {}
        self.states: dict[str, str] = {}
        self.gates: dict[str, threading.Event] = {}
        self.barrier = threading.Barrier(2)
        self.never = threading.Event()

    def __call__(self, argv: list[str], cwd: Path, env: dict[str, str]) -> Proc:
        self.calls.append(argv)
        need, fulfil = argv[argv.index("--need") + 1], "--fulfil" in argv
        assert "--budget-seconds" in argv
        default = (self.states.get(need, "ready"),) if not fulfil else ("ready",)
        return Proc(self, need, fulfil, self.outcomes.get((need, fulfil), default))


def machine(needs: dict[str, dict]) -> dict:
    """The unit's machine, as pubdeploy compiles it: a region per need, keyed as pubdeploy keys it."""
    plan = [{"id": name, **{k: v for k, v in meta.items() if k != "mode"}} for name, meta in needs.items()]
    return need_machine.compile(plan, modes={name: meta["mode"] for name, meta in needs.items()})


class Live:
    def __init__(self, world: World) -> None:
        self.world, self.spawn = world, Spawn()
        # The service's deploy block, which the engine reads when a run starts (where it runs).
        world.runner.configs.setdefault(REPOSITORY, json.dumps({"deploy": {"namespace": "notifier"}}))
        self.needs: dict[str, dict] = {}
        self.run = None
        self.answer = None
        self.first_key = ""

    def runs_for(self, storage: Storage) -> Runs:
        w = self.world
        kube = getattr(self, "kube", None)
        if kube is not None:  # the engine's executor is the Job executor
            return Runs(w.approvals, Ledger(storage, head=HEAD, name="run.json"),
                        chooser(None, kube, engine_url=SITE, deadline_seconds=1200, watch=0.01, lock_seconds=0.3,
                                unscheduled=0.2, unmade=0.2, config_wait=0.2),
                        image="ghcr.io/sustenaut/convergence-executor:1", poll_ms=2000, log=w.lines.append,
                        clock=lambda: w.now)
        # Inline, as production runs: a unit whose block asks for a Job still gets one, in spare_kube.
        self.spare_kube = Kube()
        return Runs(w.approvals, Ledger(storage, head=HEAD, name="run.json"),
                    chooser(lambda runs: Executor(runs, spawn=self.spawn, lock_seconds=0.3, slice_=0.01),
                            self.spare_kube, engine_url=SITE, deadline_seconds=1200, watch=0.01, lock_seconds=0.3),
                    image="registry.example/engine:1", poll_ms=2000, log=w.lines.append,
                    clock=lambda: w.now)

    def compile(self) -> None:
        self.world.runner.machines[REPOSITORY] = Ran(0, json.dumps(machine(self.needs)), "")


@pytest.fixture
def live(ctx, tmp_path) -> Live:
    found = Live(World(tmp_path))
    found.ctx = ctx
    return found


def _bind(live: Live, runs: Runs | None) -> None:
    w = live.world
    live.runs = runs
    w.client = TestClient(create_app(w.engine, Journals(w.storage), w.approvals, w.callers, site=SITE,
                                     key=b"k" * 32, clock=lambda: w.now, runs=runs))


@given(parsers.parse("the live needs {found}"))
def live_needs(live: Live, found: str) -> None:
    w = live.world
    parts = re.findall(r'"([^"]+)" (\w+)(?: graded (\w+))?(?: stop (\w+))?(?: after "([^"]+)")?', found)
    states = {n: s for n, s, *_ in parts}
    w.runner.walk_prints(REPOSITORY, journal(states=states, grades={n: g for n, _, g, _, _ in parts if g}), code=1)
    w.engine.round()
    for name, state, grade, stop, after in parts:
        live.needs[name] = {"mode": "fulfil", "grade": grade or "auto", "type": name.split(":")[0],
                            "stop": stop or "signal", "after": [after] if after else [], "seconds": 30,
                            **({"stop_warning": WARNING} if stop == "continue" else {})}
        live.spawn.states[name] = {"missing": "missing", "drift": "drift"}.get(state, state)
    live.compile()
    _bind(live, live.runs_for(w.storage))


@given("each need's fulfil waits until the other's has started")
def barrier(live: Live) -> None:
    for name in live.needs:
        live.spawn.outcomes[(name, True)] = ("barrier",)


@given(parsers.parse('the fulfil of "{need}" waits until it is let go'))
def gated(live: Live, need: str) -> None:
    live.spawn.gates[need] = threading.Event()
    live.spawn.outcomes[(need, True)] = ("gate",)


@given("every fulfil waits until it is let go")
def all_gated(live: Live) -> None:
    for name in live.needs:
        gated(live, name)


@given(parsers.parse('the fulfil of "{need}" leaves it missing'))
def leaves_missing(live: Live, need: str) -> None:
    live.spawn.outcomes[(need, True)] = ("missing",)


@given(parsers.parse('the check of "{need}" finds it ready, saying "{detail}"'))
def ready_saying(live: Live, need: str, detail: str) -> None:
    live.spawn.outcomes[(need, False)] = ("ready", detail)


@given(parsers.parse('the check of "{need}" prints no journal'))
def no_journal(live: Live, need: str) -> None:
    live.spawn.outcomes[(need, False)] = ("garbage",)


@given(parsers.parse('the check of "{need}" names another need'))
def other_need(live: Live, need: str) -> None:
    live.spawn.outcomes[(need, False)] = ("other",)


@given(parsers.re(r'the check of "(?P<need>[^"]+)" finds it (?P<state>unknown|ready|blocked)$'))
def finds(live: Live, need: str, state: str) -> None:
    live.spawn.outcomes[(need, False)] = (state,)


@given(parsers.parse('the fulfil of "{need}" runs past its budget'))
def past_budget(live: Live, need: str) -> None:
    live.needs[need]["seconds"] = 0.05
    live.compile()
    live.spawn.outcomes[(need, True)] = ("hang",)
    live.runs.executor.default.grace = 0.0


@given(parsers.parse('the walk of "{need}" cannot be made'))
def cannot_make(live: Live, need: str, monkeypatch) -> None:
    def broken(*a, **k):
        raise RuntimeError("no clone")
    monkeypatch.setattr(live.world.engine, "need_command", broken)


def _no_token(live: Live, monkeypatch, error: Exception) -> None:
    def mint() -> str:
        raise error
    monkeypatch.setattr(live.world.engine, "fulfil_token", mint)


@given(parsers.parse('GitHub refuses a token to fulfil "{need}", saying "{said}"'))
def token_refused(live: Live, need: str, said: str, monkeypatch) -> None:
    _no_token(live, monkeypatch, Refused("github.app-token", "mint-in-app", said))


@given(parsers.parse('GitHub does not answer for a token to fulfil "{need}"'))
def token_unanswered(live: Live, need: str, monkeypatch) -> None:
    _no_token(live, monkeypatch, Unavailable("github.app-token", "mint-in-app", "timed out"))


@when("a walk of Sustenaut/notifier starts and keeps running")
def walk_starts(live: Live) -> None:
    live.world.engine.walking(REPOSITORY).acquire()


@given("a walk of Sustenaut/notifier keeps running")
def walk_running(live: Live) -> None:
    live.world.engine.walking(REPOSITORY).acquire()
    live.world.approvals.lock_seconds = 0.2


@given("pubdeploy compiles no machine")
def no_machine(live: Live) -> None:
    live.world.runner.machines.pop(REPOSITORY)


@given("storage refuses every write once the run awaits approval")
def refuse_later(live: Live) -> None:
    storage = live.world.storage
    upload = storage.upload_file

    def refusing(data: bytes, *, name: str) -> dict:
        if name == "run.json" and b'"to": "awaiting"' in data:
            storage.refuse_writes = True
        return upload(data, name=name)
    storage.upload_file = refusing


# --- Asking

def _ask(live: Live, body: dict, token: str | None = None):
    w = live.world
    live.answer = answered(live.ctx, w.client.post("/requests", json=body,
                                                   headers={"Authorization": f"Bearer {token or w.token()}"}))
    if live.answer.status_code == 201 and live.runs is not None:
        live.run = live.runs.runs[live.answer.json()["id"]]
    return live.answer


@when(parsers.re(r"a GitHub run asks for a live (?P<kind>fulfil|check)(?P<modes>, \"[^\"]+\" to check)?$"))
def asks_live(live: Live, kind: str, modes: str | None) -> None:
    body = {"kind": kind, "unit": "notifier", "mode": "live"}
    if modes:
        body["modes"] = {re.search(r'"([^"]+)"', modes)[1]: "check"}
    assert _ask(live, body).status_code == 201, live.answer.text
    live.world.approvals.wait()
    live.first_key = live.run.plan_key


@when("a GitHub run asks for a live fulfil, which is still planning")
def asks_planning(live: Live) -> None:
    lock = live.world.engine.walking(REPOSITORY)
    lock.acquire()
    live.world.approvals.lock_seconds = 5
    assert _ask(live, {"kind": "fulfil", "unit": "notifier", "mode": "live"}).status_code == 201
    live.release = lock


@when("the person approves the run")
def approves(live: Live) -> None:
    live.world.approvals.wait()
    answer = live.world.client.post(f"/runs/{live.run.id}/approve", json={"plan_key": live.run.plan_key},
                                    headers=person())
    assert answer.status_code == 200, answer.text


@when("the person presses Fulfil for the unit")
def presses(live: Live) -> None:
    live.pressed = live.world.approvals.press(REPOSITORY, "notifier", WHO)
    live.world.approvals.wait()
    if not isinstance(live.pressed, str):
        live.run = live.runs.runs[live.pressed.id]


@then("the request's page links its run page")
def links_run_page(live: Live) -> None:
    answer = live.world.client.get(f"/approvals/{live.pressed.id}", headers=person())
    assert answer.status_code == 200, answer.text
    assert f'<a href="/runs/{live.pressed.id}">the run page</a>' in answer.text, answer.text


@then(parsers.parse('the press is refused, saying "{text}"'))
def press_refused(live: Live, text: str) -> None:
    assert isinstance(live.pressed, str) and text in live.pressed, live.pressed


@when("the person stops the run")
def stops(live: Live) -> None:
    answer = live.world.client.post(f"/runs/{live.run.id}/stop", headers=person())
    assert answer.status_code == 200, answer.text


def _until(live: Live, done) -> None:
    """Wait, on the runs' own condition (every move notifies it), until `done` holds."""
    with live.runs.changed:
        assert live.runs.changed.wait_for(done, timeout=10), {n: x.state for n, x in live.run.needs.items()}


@when(parsers.parse("the needs {names} are fulfilling"))
def are_fulfilling(live: Live, names: str) -> None:
    wanted = re.findall(r'"([^"]+)"', names)

    def walking() -> bool:  # fulfilling, and its fulfil's walk begun (spawned under the runs' lock)
        begun = {c[c.index("--need") + 1] for c in live.spawn.calls if "--fulfil" in c}
        return all(live.run.needs[n].state == "fulfilling" and n in begun for n in wanted)
    _until(live, walking)


@when(parsers.parse('the fulfil of "{need}" is let go'))
def let_go(live: Live, need: str) -> None:
    live.spawn.gates[need].set()


@when(parsers.parse('the person cancels "{need}" typing "{typed}"'))
def cancels(live: Live, need: str, typed: str) -> None:
    answer = live.world.client.post(f"/runs/{live.run.id}/needs/{need}/cancel", json={"confirm": typed},
                                    headers=person())
    assert answer.status_code == 200, answer.text
    _settle(live, need)


@when(parsers.parse('the person switches "{need}" to "{mode}"'))
def switches(live: Live, need: str, mode: str) -> None:
    answer = live.world.client.post(f"/runs/{live.run.id}/needs/{need}/mode", json={"mode": mode}, headers=person())
    assert answer.status_code == 200, answer.text


def _event(live: Live, body, token: str | None = "run"):
    headers = {"Authorization": f"Bearer {live.run.token if token == 'run' else token}"} if token else {}
    return live.world.client.post(f"/runs/{live.run.id}/events", json=body, headers=headers)


@when(parsers.parse('the run\'s executor posts the event "{need}" from "{frm}" to "{to}"'))
def posts_event(live: Live, need: str, frm: str, to: str) -> None:
    live.event_body = {"seq": live.run.needs[need].seq + 1, "need": need, "from": frm, "to": to, "at": "now"}
    live.answers = [_event(live, live.event_body)]


@when("the run's executor posts the same event again")
def posts_again(live: Live) -> None:
    live.answers.append(_event(live, live.event_body))


@when("a second GitHub run asks for a live fulfil that awaits approval")
def second_run(live: Live) -> None:
    live.walking = live.run
    w = live.world
    body = {"kind": "fulfil", "unit": "notifier", "mode": "live"}
    answer = w.client.post("/requests", json=body, headers={"Authorization": f"Bearer {w.token(run_id='778')}"})
    assert answer.status_code == 201, answer.text
    live.awaiting = live.runs.runs[answer.json()["id"]]
    w.approvals.wait()
    assert live.awaiting.state == "awaiting"


@when(parsers.parse('storage\'s record of the run says "{need}" went from "{frm}" to "{to}"'))
def record_rewritten(live: Live, need: str, frm: str, to: str) -> None:
    document = live.runs.ledger.load()
    for record in [*document["ended"], *document["open"]]:
        if record["id"] == live.run.id:
            kept = [e for e in record["journal"] if e.get("need") != need]
            record["journal"] = [*kept, {"seq": len(kept) + 1, "need": need, "need_seq": 1, "from": frm, "to": to,
                                         "at": kept[-1]["at"], "by": "executor"}]
    live.runs.ledger.append(document)


@then(parsers.parse('"{need}" failed by its machine\'s event "{event}", not ok, saying "{said}"'))
def failed_not_ok(live: Live, need: str, event: str, said: str) -> None:
    (last,) = [e for e in live.run.journal if e.get("need") == need and e["to"] == "failed"]
    assert last["from"] == "fulfilling" and last["event"] == event and last["ok"] is False, last
    assert said in last["result"], last


@then(parsers.parse('the new pod\'s request ended "{state}", saying "{said}"'))
def new_pod_request(live: Live, state: str, said: str) -> None:
    ask = live.world.approvals.asks[live.run.id]
    assert ask.state == state and said in ask.error, (ask.state, ask.error)


@then(parsers.parse('approving its request now is refused, the request being "{state}"'))
def approve_request_now(live: Live, state: str) -> None:
    refused = live.world.approvals.decide(live.run.id, WHO, True)  # its run is not in this pod's runs
    assert f"that request is {state}" in refused, refused


@then(parsers.parse("approving the run now answers {status:d}"))
def approve_now(live: Live, status: int) -> None:
    _bind(live, live.runs)  # the new pod's page
    answer = live.world.client.post(f"/runs/{live.run.id}/approve", json={"plan_key": live.run.plan_key},
                                    headers=person())
    assert answer.status_code == status, answer.text


@then("the new pod leaves the run out, and its log says so")
def left_out(live: Live) -> None:
    assert live.run.id not in live.runs.runs
    assert any(live.run.id in line and "left out" in line for line in live.world.lines), live.world.lines


@when("a new pod starts the runs from storage")
def new_pod(live: Live) -> None:
    w = live.world
    w.approvals = w.new_approvals()
    live.old = live.runs
    live.runs = live.runs_for(w.storage)
    w.approvals.start()
    live.runs.start()


@when("the person starts a live fulfil of the unit on the page")
def page_start(live: Live) -> None:
    live.answer = answered(live.ctx, live.world.client.post(
        "/runs", json={"repository": REPOSITORY, "unit": "notifier", "mode": "fulfil"}, headers=person()))
    live.world.approvals.wait()
    live.run = live.runs.runs[live.answer.json()["id"]]


@when("the person approves it with its plan key")
def approves_key(live: Live) -> None:
    assert live.world.client.post(f"/runs/{live.run.id}/approve", json={"plan_key": live.run.plan_key},
                                  headers=person()).status_code == 200


@when(parsers.re(r"(?P<asker>a GitHub run|the person) asks (?P<how>for a fulfil in mode .*|for a fulfil with modes .*|"
                 r"for an inline fulfil with modes|for a live fulfil of an engine with no runs|to start a run .*|"
                 r"for the run .*)"))
def asks_wrong(live: Live, asker: str, how: str) -> None:
    w = live.world
    if how == "for a fulfil in mode \"fast\"":
        _ask(live, {"kind": "fulfil", "unit": "notifier", "mode": "fast"})
    elif how == "for a fulfil with modes \"nope\"":
        _ask(live, {"kind": "fulfil", "unit": "notifier", "mode": "live", "modes": "nope"})
    elif how == "for an inline fulfil with modes":
        _ask(live, {"kind": "fulfil", "unit": "notifier", "modes": {"k8s.secret:a": "check"}})
    elif how == "for a live fulfil of an engine with no runs":
        w.approvals.runs = None
        _bind(live, None)
        _ask(live, {"kind": "fulfil", "unit": "notifier", "mode": "live"})
    elif how == "to start a run of mode \"fast\"":
        live.answer = answered(live.ctx, w.client.post("/runs", json={"mode": "fast"}, headers=person()))
    elif how == "to start a run with a body that is not JSON":
        live.answer = answered(live.ctx, w.client.post("/runs", content=b"{", headers=person()))
    elif how == "to start a run of a unit not there":
        live.answer = answered(live.ctx, w.client.post(
            "/runs", json={"repository": REPOSITORY, "unit": "x", "mode": "fulfil"}, headers=person()))
    elif how == "to start a run on an engine with no runs":
        _bind(live, None)
        live.answer = answered(live.ctx, w.client.post("/runs", json={"mode": "fulfil"}, headers=person()))
    else:
        live.answer = answered(live.ctx, w.client.get("/runs/nope", headers=person()))


@when("25 hours pass")
def hours_pass(live: Live) -> None:
    live.world.now += 25 * 3600
    live.world.client.get("/approvals", headers=person())


# --- What came of it

def _settle(live: Live, need: str | None = None) -> None:
    _until(live, lambda: live.run.needs[need].ended if need else live.run.ended)


def _ended(live: Live) -> None:
    live.world.approvals.wait()
    _settle(live)
    live.runs.executor.wait()


@then(parsers.re(r'the run ends "(?P<state>\w+)"(?: with (?P<found>.*))?$'))
def run_ends(live: Live, state: str, found: str | None) -> None:
    _ended(live)
    assert live.run.state == state, (live.run.state, {n: (x.state, x.result) for n, x in live.run.needs.items()})
    for name, need_state in re.findall(r'"([^"]+)" (\w+)', found or ""):
        assert live.run.needs[name].state == need_state, (name, live.run.needs[name])


@then(parsers.parse('the run ends "{state}", and nothing was fulfilled'))
def ends_unfulfilled(live: Live, state: str) -> None:
    run_ends(live, state, None)
    assert not [c for c in live.spawn.calls if "--fulfil" in c]


@then("nothing was fulfilled")
def nothing_fulfilled(live: Live) -> None:
    assert not [c for c in live.spawn.calls if "--fulfil" in c]


@then(parsers.re(r'the request ended "(?P<state>\w+)"(?:, saying "(?P<said>[^"]*)")?$'))
def request_ended(live: Live, state: str, said: str | None) -> None:
    _ended(live)
    ask = live.world.approvals.asks[live.run.request_id]
    assert ask.state == state, (ask.state, ask.error, ask.note)
    if said:
        assert said in ask.error + ask.note, (ask.error, ask.note)


@then(parsers.parse('the run is "{state}", with the machine pubdeploy compiled for "{mode}" and the needs {names} waiting'))
def run_is(live: Live, state: str, mode: str, names: str) -> None:
    run = live.run
    assert run.state == state and run.machine["states"]["running"]["type"] == "parallel"
    (call,) = [argv for argv, _, _ in live.world.runner.calls if argv[:2] == ["./pubdeploy", "machine"]]
    assert call == ["./pubdeploy", "machine", "--unit", "notifier", "--mode", mode]
    assert {n: x.state for n, x in run.needs.items()} == {n: "waiting" for n in re.findall(r'"([^"]+)"', names)}
    view = live.world.client.get(f"/runs/{run.id}", headers={**person(), "Accept": "application/json"}).json()
    assert view["request_id"] == run.id and view["image"] == "registry.example/engine:1"
    assert view["github_run_url"].endswith("/actions/runs/777") and view["plan_key"] == run.plan_key


@then("the request's answer links the run")
def links_run(live: Live) -> None:
    answer = live.world.client.get(f"/requests/{live.run.id}",
                                   headers={"Authorization": f"Bearer {live.world.token()}"}).json()
    assert answer["mode"] == "live" and answer["run"] == f"{SITE}/runs/{live.run.id}"


@then("the run's journal is in storage's head convergence.runs")
def in_storage(live: Live) -> None:
    events = live.world.storage.events(HEAD)
    assert [e["event"]["to"] for e in events] == ["planning", "awaiting"]
    assert all("token" not in json.dumps(e) for e in events) and live.run.token not in json.dumps(events)


@then("each need was walked to check, then to fulfil as the person")
def walked_twice(live: Live) -> None:
    for name in live.needs:
        mine = [c for c in live.spawn.calls if c[c.index("--need") + 1] == name]
        assert ["--fulfil" in c for c in mine] == [False, True], mine


@then(parsers.parse('"{need}" is "{state}" and "{other}" is "{other_state}"'))
def two_states(live: Live, need: str, state: str, other: str, other_state: str) -> None:
    are_fulfilling(live, f'"{need}"') if state == "fulfilling" else None
    assert live.run.needs[need].state == state and live.run.needs[other].state == other_state


@then(parsers.parse('"{later}" started after "{earlier}" was ready'))
def started_after(live: Live, later: str, earlier: str) -> None:
    seqs = {(e["need"], e["to"]): e["seq"] for e in live.run.journal}
    assert seqs[(later, "checking")] > seqs[(earlier, "ready")]


@then(parsers.parse('"{need}" is "{state}", saying "{said}"'))
def is_saying(live: Live, need: str, state: str, said: str) -> None:
    _settle(live, need)
    assert live.run.needs[need].state == state and said in live.run.needs[need].result


@then(parsers.parse('"{need}" is still "{state}", and the journal says "{said}"'))
def still(live: Live, need: str, state: str, said: str) -> None:
    assert live.run.needs[need].state == state
    journal_says(live, said)


@then(parsers.parse('the journal says "{said}"'))
def journal_says(live: Live, said: str) -> None:
    assert any(said in (e.get("result") or "") for e in live.run.journal), live.run.journal


@then(parsers.parse('cancelling "{need}" typing "{typed}" is refused with {status:d}'))
def cancel_refused(live: Live, need: str, typed: str, status: int) -> None:
    answer = live.world.client.post(f"/runs/{live.run.id}/needs/{need}/cancel", json={"confirm": typed},
                                    headers=person())
    assert answer.status_code == status, answer.text


@then("the run's plan key changed, and the request's binds to it")
def key_changed(live: Live) -> None:
    assert live.run.plan_key != live.first_key
    assert live.world.approvals.asks[live.run.request_id].plan_sha256 == live.run.plan_key


@then(parsers.parse('switching "{need}" to "{mode}" is refused with {status:d}'))
def switch_refused(live: Live, need: str, mode: str, status: int) -> None:
    answer = live.world.client.post(f"/runs/{live.run.id}/needs/{need}/mode", json={"mode": mode}, headers=person())
    assert answer.status_code == status, answer.text


@then(parsers.parse('"{need}" was never fulfilled'))
def never_fulfilled(live: Live, need: str) -> None:
    assert not [c for c in live.spawn.calls if "--fulfil" in c and need in c]


@then("both answers are the same event, and the journal holds it once")
def same_event(live: Live) -> None:
    first, second = (a.json() for a in live.answers)
    assert all(a.status_code == 200 for a in live.answers) and first == second
    assert [e["seq"] for e in live.run.journal].count(first["seq"]) == 1


@then(parsers.parse('an event from "{frm}" to "{to}" now is refused with {status:d}'))
def event_refused(live: Live, frm: str, to: str, status: int) -> None:
    body = {"seq": live.run.needs["k8s.secret:a"].seq + 1, "need": "k8s.secret:a", "from": frm, "to": to, "at": "now"}
    assert _event(live, body).status_code == status


@then(parsers.parse("an event out of its need's order is refused with {status:d}"))
def event_out_of_order(live: Live, status: int) -> None:
    need = live.run.needs["k8s.secret:a"]
    body = {"seq": need.seq + 2, "need": need.name, "from": need.state, "to": "ready", "at": "now"}
    assert _event(live, body).status_code == status


@then("the event carries the need's own sequence number")
def need_seq(live: Live) -> None:
    event = live.answers[0].json()
    assert event["need_seq"] == 1 and event["seq"] > 1


@then(parsers.parse("an event without the run's token is refused with {status:d}"))
def event_no_token(live: Live, status: int) -> None:
    assert _event(live, live.event_body, token=None).status_code == status
    assert _event(live, live.event_body, token="another").status_code == status


@then(parsers.parse("an event that names no need is refused with {status:d}"))
def event_no_need(live: Live, status: int) -> None:
    assert _event(live, {"seq": 1}).status_code == status
    assert live.world.client.post(f"/runs/{live.run.id}/events", content=b"{",
                                  headers={"Authorization": f"Bearer {live.run.token}"}).status_code == 400


@then(parsers.parse('the walking run ended "{state}" with "{need}" failed, saying "{said}"'))
def walking_ended(live: Live, state: str, need: str, said: str) -> None:
    run = live.runs.runs[live.walking.id]
    assert run.state == state and run.needs[need].state == "failed" and said in run.needs[need].result
    assert live.world.approvals.asks[run.id].state == "failed"
    live.spawn.gates[need].set()
    live.old.executor.wait()


@then("the run awaiting approval still awaits it in the new pod")
def still_awaiting(live: Live) -> None:
    run = live.runs.runs[live.awaiting.id]
    assert run.state == "awaiting" and {n.state for n in run.needs.values()} == {"waiting"}
    assert run.machine == live.awaiting.machine and run.plan_key == live.awaiting.plan_key


@then(parsers.parse('the run\'s page answer shows "{shown}" and holds no email or link'))
def page_public(live: Live, shown: str) -> None:
    text = live.world.client.get(f"/runs/{live.run.id}", headers=person()).text
    assert shown in text and "@" not in text and "https://example.org" not in text


@then(parsers.parse("the run's answer may be kept an hour, and asks for a poll every {ms:d} ms"))
def kept(live: Live, ms: int) -> None:
    answer = live.world.client.get(f"/runs/{live.run.id}?since=2", headers=person())
    assert answer.headers["Cache-Control"] == "private, max-age=3600" and answer.json()["poll_ms"] == ms
    assert all(e["seq"] > 2 for e in answer.json()["journal"])


@then(parsers.parse("a stop of the ended run answers {status:d}"))
def stop_ended(live: Live, status: int) -> None:
    assert live.world.client.post(f"/runs/{live.run.id}/stop", headers=person()).status_code == status
    assert live.runs.stop(live.run, WHO) == "ended"


@then(parsers.parse('"{need}" says "{said}"'))
def need_says(live: Live, need: str, said: str) -> None:
    assert said in live.run.needs[need].result, live.run.needs[need].result


@then("the answer is 201, a run \"awaiting\" asked by the person")
def started_by_person(live: Live) -> None:
    assert live.answer.status_code == 201 and live.answer.headers["location"] == f"/runs/{live.run.id}"
    assert live.run.state == "awaiting" and live.world.approvals.asks[live.run.id].requester.name == WHO


@then(parsers.parse("approving it with another plan key is refused with {status:d}"))
def wrong_key(live: Live, status: int) -> None:
    assert live.world.client.post(f"/runs/{live.run.id}/approve", json={"plan_key": "0"},
                                  headers=person()).status_code == status


@then(parsers.parse("approving it again is refused with {status:d}"))
def approve_again(live: Live, status: int) -> None:
    assert live.world.client.post(f"/runs/{live.run.id}/approve", json={"plan_key": live.run.plan_key},
                                  headers=person()).status_code == status


@then(parsers.parse("stopping it is refused with {status:d}"))
def stop_planning(live: Live, status: int) -> None:
    assert live.world.client.post(f"/runs/{live.run.id}/stop", headers=person()).status_code == status
    live.release.release()
    live.world.approvals.wait()


@then(parsers.parse('the run is "{state}", and the log says the journal refused an event'))
def refused_event(live: Live, state: str) -> None:
    assert live.run.state == state
    assert any("the journal refused event" in line for line in live.world.lines)


@then(parsers.parse('the journal says "{said}", by the person'))
def journal_says_by(live: Live, said: str) -> None:
    assert any(said in (e.get("result") or "") and e["by"] == WHO for e in live.run.journal), live.run.journal
    view = live.world.client.get(f"/runs/{live.run.id}", headers=person()).text
    assert WHO not in view


@given("the service's pubdeploy has no machine command")
def machine_too_old(live: Live) -> None:
    live.world.runner.machines[REPOSITORY] = Ran(
        2, "", "pubdeploy: error: argument command: invalid choice: 'machine' (choose from 'walk', 'check')\n")


@given("pubdeploy compiles a machine it does not run")
def machine_unrunnable(live: Live) -> None:
    bad = machine(live.needs)
    for region in bad["states"]["running"]["states"].values():
        region["meta"]["mode"] = "sometimes"
    live.world.runner.machines[REPOSITORY] = Ran(0, json.dumps(bad), "")


@given("pubdeploy compiles a machine that is not JSON")
def machine_garbage(live: Live) -> None:
    live.world.runner.machines[REPOSITORY] = Ran(0, "<html>", "")


@given("pubdeploy machine cannot run")
def machine_raises(live: Live, monkeypatch) -> None:
    def broken(*a, **k):
        raise OSError("no clone")
    monkeypatch.setattr(live.world.engine, "machine", broken)


def _refuse_move(live: Live, monkeypatch, state: str) -> None:
    from convergence.approvals import JournalRefused  # noqa: PLC0415
    approvals = live.world.approvals
    move = approvals._move  # noqa: SLF001

    def refusing(ask, to, by, **changed):
        if to == state:
            raise JournalRefused("RuntimeError")
        return move(ask, to, by, **changed)
    monkeypatch.setattr(approvals, "_move", refusing)


@given("the journal refuses the request's awaiting")
def refuse_awaiting(live: Live, monkeypatch) -> None:
    _refuse_move(live, monkeypatch, "awaiting")


@given("the journal refuses the request's start")
def refuse_start(live: Live, monkeypatch) -> None:
    _refuse_move(live, monkeypatch, "running")


@given("the engine has a Bitwarden read token")
def bitwarden(live: Live, tmp_path) -> None:
    import dataclasses  # noqa: PLC0415
    (tmp_path / "bws").write_text("bws-read")
    engine = live.world.engine
    engine.settings = dataclasses.replace(engine.settings, bitwarden_token=tmp_path / "bws")


@then("each walk ran through ./pubsec run")
def through_pubsec(live: Live) -> None:
    assert live.spawn.calls and all(c[:3] == ["./pubsec", "run", "--"] for c in live.spawn.calls)


@then("stopping a need that is not walking does nothing")
def stop_idle(live: Live) -> None:
    need = live.run.needs["k8s.secret:a"]
    live.runs.executor.stop(live.run, need)
    assert need.state == "waiting"


@then(parsers.parse("a stop the request refuses answers {status:d}"))
def stop_refused(live: Live, status: int, monkeypatch) -> None:
    monkeypatch.setattr(live.world.approvals, "decide", lambda *a: "that request is not awaiting a decision")
    assert live.world.client.post(f"/runs/{live.run.id}/stop", headers=person()).status_code == status


@then("a new pod reads the ended run back as it was, each need fulfilled")
def read_back(live: Live) -> None:
    w = live.world
    w.approvals = w.new_approvals()
    again = live.runs_for(w.storage)
    w.approvals.start()
    again.start()
    run = again.runs[live.run.id]
    assert run.state == "done" and {n: (x.state, x.fulfilled, x.seq) for n, x in run.needs.items()} == \
        {n: (x.state, True, x.seq) for n, x in live.run.needs.items()}


@then(parsers.parse('a walk asked of "{need}" once the run is stopping never starts'))
def never_starts(live: Live, need: str) -> None:
    calls = len(live.spawn.calls)
    walked = live.runs.executor.default._walk(live.run, live.run.needs[need], False)  # noqa: SLF001 - the race, made certain
    assert walked == ("stopped", "stopped before its walk began") and len(live.spawn.calls) == calls


# A real nested launch: uvx, the exec `pubsec run` does, uvx again, then the walk's
# Python, as ./pubsec run -- ./pubdeploy runs one. uvx runs its tool as a child and
# passes SIGUSR1 on, so a shorten reaches pubdeploy's handler without a process group.
PROBE = """import os, signal, sys, time
signal.signal(signal.SIGUSR1, lambda *_: (print("SIGUSR1 handled", flush=True), sys.exit(0)))
open("ready", "w").close()
time.sleep(30)
print("no SIGUSR1", flush=True)
"""


def _probe_wheel(where: Path) -> Path:
    """A wheel with nothing in it but its name, which uvx installs offline."""
    import base64
    import hashlib
    import zipfile
    name, wheel = "sigprobe-0.0.0", where / "sigprobe-0.0.0-py3-none-any.whl"
    files = {"sigprobe/__init__.py": "", f"{name}.dist-info/METADATA": "Metadata-Version: 2.1\nName: sigprobe\nVersion: 0.0.0\n",
             f"{name}.dist-info/WHEEL": "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n"}
    record = []
    with zipfile.ZipFile(wheel, "w") as z:
        for path, text in files.items():
            z.writestr(path, text)
            digest = base64.urlsafe_b64encode(hashlib.sha256(text.encode()).digest()).rstrip(b"=").decode()
            record.append(f"{path},sha256={digest},{len(text)}")
        z.writestr(f"{name}.dist-info/RECORD", "\n".join([*record, f"{name}.dist-info/RECORD,,"]) + "\n")
    return wheel


@given("a walk launched as ./pubsec run -- ./pubdeploy launches one: uvx, an exec, uvx again, then python")
def nested_walk(live: Live, tmp_path: Path) -> None:
    path = os.pathsep.join([str(Path(sys.executable).parent), os.environ.get("PATH", "")])
    if shutil.which("uvx", path=path) is None:  # tests/requirements.txt installs it with the suite
        pytest.skip("uvx is not on this machine")
    wheel = _probe_wheel(tmp_path)
    (tmp_path / "probe.py").write_text(PROBE)
    (tmp_path / "pubdeploy").write_text(f'#!/usr/bin/env bash\nexec uvx --from {wheel} python probe.py "$@"\n')
    (tmp_path / "pubsec").write_text(
        f"#!/usr/bin/env bash\nexec uvx --from {wheel} python -c "
        "'import os, sys; c = sys.argv[sys.argv.index(\"--\") + 1:]; os.execvp(c[0], c)' \"$@\"\n")
    for launcher in ("pubdeploy", "pubsec"):
        (tmp_path / launcher).chmod(0o755)
    env = {**os.environ, "PATH": path, "UV_CACHE_DIR": str(tmp_path / "cache"), "UV_OFFLINE": "1"}
    live.walk_dir = tmp_path
    live.proc = Popen(["./pubsec", "run", "--", "./pubdeploy", "walk", "--need", "k8s.secret:a"], tmp_path, env)


@when("the executor's walk process is told its budget has ended")
def budget_ends(live: Live) -> None:
    deadline = time.monotonic() + 60
    while not (live.walk_dir / "ready").exists():
        assert time.monotonic() < deadline and live.proc.process.poll() is None, "the walk never started"
        time.sleep(0.05)
    live.proc.budget()
    live.ended = live.proc.poll(30)


@then("the walk's own SIGUSR1 handler ran")
def handler_ran(live: Live) -> None:
    assert live.ended is not None, "the walk kept running"
    code, out, err = live.ended
    assert "SIGUSR1 handled" in out and code == 0, (code, out, err)


# --- The run's page (runpage.feature) -----------------------------------------------------------


@when("a person opens the run's page")
def opens_page(live: Live) -> None:
    live.world.approvals.wait()
    live.answer = live.world.client.get(f"/runs/{live.run.id}", headers={**person(), "Accept": "text/html"})


@then("the page is HTML that refreshes every 5 s for a reader without script")
def html_refresh(live: Live) -> None:
    assert live.answer.status_code == 200 and live.answer.headers["content-type"].startswith("text/html")
    assert '<noscript><meta http-equiv="refresh" content="5"></noscript>' in live.answer.text


@then(parsers.parse('the page shows the run\'s state "{state}" and the need "{need}"'))
def page_shows(live: Live, state: str, need: str) -> None:
    body = live.answer.text.split('<div id="page">', 1)[1]
    assert f"<b>{state}</b>" in body and need in body


def _data_block(text: str) -> dict:
    found = re.search(r'<script type="application/json" id="page-data">(.*?)</script>', text, re.S)
    assert found, text[:400]
    return json.loads(found.group(1))


@then("the page's data block holds the run's public view, its plan_key among it")
def data_block(live: Live) -> None:
    data = _data_block(live.answer.text)
    assert data["kind"] == "run" and data["may_act"] is True
    assert data["run"]["id"] == live.run.id and data["run"]["plan_key"] == live.run.plan_key
    assert "@" not in json.dumps(data) and "token" not in data["run"]


@then("the page loads /static/run.js and /static/run.css")
def loads_bundle(live: Live) -> None:
    assert '<script src="/static/run.js"></script>' in live.answer.text
    assert '<link rel="stylesheet" href="/static/run.css">' in live.answer.text


@then("the page's own style sits in a layer below the bundle's utilities, before /static/run.css")
def layered_style(live: Live) -> None:
    text = live.answer.text
    assert "<style>" not in text
    assert text.index('href="/static/page.css"') < text.index('href="/static/run.css"')
    css = live.world.client.get("/static/page.css", headers=person())
    assert css.status_code == 200 and css.headers["content-type"] == "text/css; charset=utf-8"
    assert css.text.startswith("@layer theme, base, page, components, utilities;@layer page{body{") and "button{" in css.text


@then(parsers.parse('its Content-Security-Policy is exactly "{csp}"'))
def csp_exact(live: Live, csp: str) -> None:
    assert live.answer.headers["Content-Security-Policy"] == csp


@then(parsers.parse('the engine\'s other pages keep their Content-Security-Policy "{csp}"'))
def csp_others(live: Live, csp: str) -> None:
    assert live.world.client.get("/", headers=person()).headers["Content-Security-Policy"] == csp


@when(parsers.parse('a person asks for "{path}"'))
def asks_for(live: Live, path: str) -> None:
    _bind(live, live.runs_for(live.world.storage)) if not hasattr(live.world, "client") else None
    live.answer = live.world.client.get(path, headers=person())


@then(parsers.parse('it answers {status:d} as "{kind}", not to be sniffed'))
def answers_as(live: Live, status: int, kind: str) -> None:
    assert live.answer.status_code == status and live.answer.headers["content-type"] == kind
    assert live.answer.headers["X-Content-Type-Options"] == "nosniff" and live.answer.content


@then(parsers.parse("it answers {status:d}"))
def answers_status(live: Live, status: int) -> None:
    assert live.answer.status_code == status, live.answer.text


@when(parsers.parse("the bundle polls the run after event {seq:d}"))
def polls_after(live: Live, seq: int) -> None:
    live.world.approvals.wait()
    live.answer = live.world.client.get(f"/runs/{live.run.id}?since={seq}", headers=person())
    live.since = seq


@then(parsers.parse("the answer is JSON with only the events after {seq:d}"))
def json_after(live: Live, seq: int) -> None:
    body = live.answer.json()
    assert body["journal"] and all(e["seq"] > seq for e in body["journal"])
    assert len(body["journal"]) == len(live.run.journal) - seq


@when("the bundle asks for the run with Accept: application/json")
def asks_json(live: Live) -> None:
    live.answer = live.world.client.get(f"/runs/{live.run.id}", headers={**person(), "Accept": "application/json"})


@then("the answer is JSON with every event")
def json_all(live: Live) -> None:
    assert [e["seq"] for e in live.answer.json()["journal"]] == [e["seq"] for e in live.run.journal]


@when(parsers.parse('a person opens "{path}"'))
def opens_path(live: Live, path: str) -> None:
    live.answer = live.world.client.get(path, headers={**person(), "Accept": "text/html"})


@when(parsers.parse('someone not signed in opens "{path}"'))
def stranger_opens(live: Live, path: str) -> None:
    live.answer = live.world.client.get(path, headers={"Accept": "text/html"})


@then(parsers.parse('the page\'s data block lists the unit "{unit}" of the service'))
def lists_unit(live: Live, unit: str) -> None:
    data = _data_block(live.answer.text)
    assert data["kind"] == "new" and unit in data["services"][REPOSITORY], data


@when(parsers.re(r'the bundle asks for the needs of the unit "(?P<unit>[^"]+)" in mode "(?P<mode>\w+)"'
                 r"(?P<stranger>, for someone not signed in)?$"))
def asks_needs(live: Live, unit: str, mode: str, stranger: str | None) -> None:
    live.answer = live.world.client.get(f"/runs/new/needs?repository={REPOSITORY}&unit={unit}&mode={mode}",
                                        headers={} if stranger else person())


@given("the engine walks as it always does")
def as_always(live: Live) -> None:
    """Nothing changed: the scenario's other steps say what it asks."""


@given("the engine has no live runs")
def no_live_runs(live: Live) -> None:
    _bind(live, None)


@then(parsers.parse('the needs read "{listed}"'))
def needs_read(live: Live, listed: str) -> None:
    assert live.answer.status_code == 200, live.answer.text
    got = ", ".join(f"{n['name']} {n['mode']}" for n in live.answer.json()["needs"])
    assert got == listed


def _read_as_executor(live: Live, token: str):
    return live.world.client.get(f"/runs/{live.run.id}/executor", headers={"Authorization": f"Bearer {token}"})


@then("the run read with its token answers its needs as JSON")
def read_with_token(live: Live) -> None:
    answer = _read_as_executor(live, live.run.token)
    assert answer.status_code == 200 and answer.headers["content-type"].startswith("application/json")
    data = answer.json()
    assert set(data["needs"]) == set(live.run.needs) and data["cancelled"] == []
    assert live.run.token not in answer.text


@then(parsers.parse("the run read with another token is refused with {status:d}"))
def read_other_token(live: Live, status: int) -> None:
    answer = _read_as_executor(live, "another")
    assert answer.status_code == status and answer.json() == {"refused": "not-this-runs-executor"}


@then(parsers.parse('the run, read with its token, lists "{need}" as cancelled'))
def lists_cancelled(live: Live, need: str) -> None:
    assert _read_as_executor(live, live.run.token).json()["cancelled"] == [need]


@when(parsers.parse("the run's executor posts its exit {code:d}"))
def posts_exit(live: Live, code: int) -> None:
    answer = _event(live, {"executor_exit": code, "result": "lost"})
    assert answer.status_code == 200, answer.text


@then(parsers.parse('the journal says "{said}", by the executor'))
def journal_says_executor(live: Live, said: str) -> None:
    assert any(said in (e.get("result") or "") and e["by"] == "executor" for e in live.run.journal), live.run.journal


@then("the run's executor posting its exit again changes nothing")
def exit_again(live: Live) -> None:
    states = {n: x.state for n, x in live.run.needs.items()}
    assert _event(live, {"executor_exit": 0}).status_code == 200
    for gate in live.spawn.gates.values():
        gate.set()  # the engine's own executor, still walking: it finds the run ended
    live.runs.executor.wait()
    assert live.run.state == "failed" and {n: x.state for n, x in live.run.needs.items()} == states
    assert [e["to"] for e in live.run.journal].count("failed") == 2  # a's move, and the run's end, once


def _poll_by(live: Live, who: str) -> list[dict]:
    live.world.approvals.wait()
    answer = live.world.client.get(f"/runs/{live.run.id}?since=0", headers=person(who))
    return answer.json()["journal"]


@then(parsers.parse('the run\'s poll, for the person who approved it, says the approval was by "{by}"'))
def approved_by_viewer(live: Live, by: str) -> None:
    journal = _poll_by(live, WHO)
    assert any(e["to"] == "approved" and e["by"] == by for e in journal), journal


@then(parsers.parse('the run\'s poll, for another person, says the approval was by "{by}"'))
def approved_by_other(live: Live, by: str) -> None:
    journal = _poll_by(live, "other@example.org")
    assert any(e["to"] == "approved" and e["by"] == by for e in journal), journal


@then('no poll names an email or "[someone]" as who acted')
def no_email_actor(live: Live) -> None:
    for who in (WHO, "other@example.org"):
        for e in _poll_by(live, who):
            assert "@" not in e["by"] and "[someone]" not in e["by"], e


# --- The Job executor (jobs.feature)

GOLDEN = Path(__file__).parent.parent / "golden" / "job.json"


class Kube:
    """The API server, as the Job executor asks it: what it was asked to make, and the Jobs."""

    def __init__(self) -> None:
        self.made: list[dict] = []
        self.jobs: dict[tuple[str, str], dict] = {}
        self.refuse = ""
        self.unreadable = 0
        self.changed = threading.Condition()
        self.pod: dict | None = None  # the Job's one pod, as `kubectl get pods` shows it
        self.said: list[dict] = []  # the events about the Job
        self.pods_unreadable = False

    def create(self, manifest: dict) -> dict:
        if self.refuse:
            raise RuntimeError(self.refuse)
        meta = manifest["metadata"]
        made = {**manifest, "metadata": {**meta, "uid": f"uid-{len(self.made) + 1}"}}
        with self.changed:
            self.made.append(manifest)
            if manifest["kind"] == "Job":
                self.jobs[(meta["namespace"], meta["name"])] = made
            self.changed.notify_all()
        return made

    def job(self, namespace: str, name: str) -> dict | None:
        if self.unreadable:
            self.unreadable -= 1
            raise RuntimeError("the API server did not answer")
        return self.jobs.get((namespace, name))

    def pods(self, namespace: str, job: str) -> list[dict]:
        if self.pods_unreadable:
            raise RuntimeError("pods is forbidden")
        return [self.pod] if self.pod is not None and (namespace, job) in self.jobs else []

    def events(self, namespace: str, job: str) -> list[dict]:
        return list(self.said)

    def of(self, kind: str) -> list[dict]:
        return [m for m in self.made if m["kind"] == kind]


def _made(live: Live) -> dict:
    """The run's Job, once the executor has made it (and its Secret, made just after)."""
    with live.kube.changed:
        assert live.kube.changed.wait_for(lambda: len(live.kube.made) >= 2, timeout=10), live.kube.made
    return live.kube.of("Job")[0]


def _deploy_block(live: Live, block: dict) -> None:
    live.world.runner.configs[REPOSITORY] = json.dumps({"deploy": block})


@given(parsers.parse("the Job executor, and the live needs {found}"))
def job_executor(live: Live, found: str) -> None:
    live.kube = Kube()
    _deploy_block(live, {"namespace": "notifier"})
    live_needs(live, found)


@given(parsers.parse('the engine gives this repository\'s walks "{var}" from a file holding "{value}"'))
def walks_given(live: Live, var: str, value: str) -> None:
    import dataclasses  # noqa: PLC0415
    path = Path(live.world.env["CONVERGENCE_WORK"]) / f"walk-secret-{var}"
    path.write_text(value + "\n")
    engine = live.world.engine
    engine.settings = dataclasses.replace(engine.settings,
                                          walk_secrets={REPOSITORY.lower(): ((var, str(path)),)})


@then(parsers.parse('the run\'s Secret holds "{value}" for "{var}", which the Job reads as {var2}'))
def secret_holds_walk(live: Live, value: str, var: str, var2: str) -> None:
    job = _made(live)
    secret, = live.kube.of("Secret")
    assert base64.b64decode(secret["data"][f"walk.{var}"]).decode() == value
    env = {e["name"]: e for e in job["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env[var2]["valueFrom"]["secretKeyRef"] == {"name": job_name(live.run.id), "key": f"walk.{var}"}
    assert value not in json.dumps(job)


@given("the cluster refuses to make it")
def cluster_refuses(live: Live) -> None:
    live.kube.refuse = "jobs.batch is forbidden"


@given("the service's deploy block names no such unit")
def no_such_unit(live: Live) -> None:
    _deploy_block(live, {"namespace": "other"})


@given("the clone's commit cannot be read")
def no_commit(live: Live) -> None:
    live.world.runner.commits[REPOSITORY] = ""


@given("the engine names no executor image")
def no_image(live: Live) -> None:
    live.runs.image = ""


@when("a second GitHub run asks for a live check")
def asks_second(live: Live) -> None:
    live.first = live.run
    asks_live(live, "check", None)


@when(parsers.parse("its Job {ends}"))
def job_ends(live: Live, ends: str) -> None:
    job = _made(live)
    key = (job["metadata"]["namespace"], job["metadata"]["name"])
    conditions = {"completes": {"type": "Complete", "status": "True"},
                  "fails, as DeadlineExceeded": {"type": "Failed", "status": "True", "reason": "DeadlineExceeded"},
                  "fails, saying no reason": {"type": "Failed", "status": "True"}}
    if ends in conditions:
        stored = live.kube.jobs[key]
        live.kube.jobs[key] = {**stored, "status": {"conditions": [{"type": "Suspended", "status": "False"},
                                                                    conditions[ends]]}}
    elif ends == "is gone":
        del live.kube.jobs[key]
    elif ends == "cannot be read once":
        live.kube.unreadable = 1
    else:
        assert ends == "cannot be read, again and again", ends
        live.kube.unreadable = 99


@when(parsers.parse('its pod waits, as "{reason}"'))
def pod_waits(live: Live, reason: str) -> None:
    _made(live)
    live.kube.pod = {"status": {"phase": "Pending", "containerStatuses": [
        {"state": {"waiting": {"reason": reason, "message": f"the pod says {reason}"}}}]}}


@when("no node takes its pod")
def pod_unscheduled(live: Live) -> None:
    _made(live)
    live.kube.pod = {"status": {"phase": "Pending", "conditions": [
        {"type": "PodScheduled", "status": "False", "reason": "Unschedulable", "message": "0/1 nodes are available"}]}}


@when(parsers.parse("the Job's controller cannot make its pod, saying \"{said}\""))
def pod_unmade(live: Live, said: str) -> None:
    _made(live)
    live.kube.said = [{"reason": "SuccessfulCreate", "message": "earlier"}, {"reason": "FailedCreate", "message": said}]


@when("its pod runs")
def pod_runs(live: Live) -> None:
    _made(live)
    live.kube.pod = {"status": {"phase": "Running", "containerStatuses": [{"state": {"running": {}}}]}}


@when("its pods cannot be read")
def pods_unreadable(live: Live) -> None:
    _made(live)
    live.kube.pods_unreadable = True


@then("the engine made the Job, as tests/golden/job.json has it for the run")
def job_golden(live: Live) -> None:
    job = _made(live)
    text = json.dumps(job, indent=2, sort_keys=True).replace(live.run.id.lower(), "<id>").replace(live.run.id, "<id>")
    if os.environ.get("UPDATE_GOLDEN"):
        GOLDEN.write_text(text + "\n")
    assert text + "\n" == GOLDEN.read_text(), text
    assert job["metadata"]["name"] == job_name(live.run.id)


@then(parsers.parse('it made the Secret "run-<id>" in "{namespace}", owned by the Job, holding the run\'s token '
                    'and the GitHub token minted for the run'))
def token_secret(live: Live, namespace: str) -> None:
    _made(live)
    secret, = live.kube.of("Secret")
    name = job_name(live.run.id)
    assert secret["metadata"]["name"] == name and secret["metadata"]["namespace"] == namespace
    assert secret["metadata"]["ownerReferences"] == [{"apiVersion": "batch/v1", "kind": "Job", "name": name,
                                                      "uid": "uid-1"}]
    assert {k: base64.b64decode(v).decode() for k, v in secret["data"].items()} == {
        "token": live.run.token, "github_token": "ghs_write"}


@then("the Job reads that GitHub token from its Secret as GITHUB_TOKEN and GH_TOKEN, naming no credential itself")
def job_reads_github_token(live: Live) -> None:
    job = _made(live)
    env = {e["name"]: e for e in job["spec"]["template"]["spec"]["containers"][0]["env"]}
    for var in ("GITHUB_TOKEN", "GH_TOKEN"):
        assert env[var]["valueFrom"]["secretKeyRef"] == {"name": job_name(live.run.id), "key": "github_token",
                                                          "optional": True}
    made = json.dumps(job)
    for credential in ("ghs_read", "ghs_write", "bws-write", "storage-token"):
        assert credential not in made, credential


@then("the Job walks on the plane, as the engine's own walks do, saying who approved the run")
def job_on_plane(live: Live) -> None:
    job = _made(live)
    env = {e["name"]: e.get("value") for e in job["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert env["PUBRULES_PLANE"] == "1" and env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["PUBRULES_WALK_BY"] == (live.run.approver or "engine") and env["PUBRULES_WALK_BY"]


@then("the Secret holds no credential of the engine's own")
def no_engine_credential(live: Live) -> None:
    secret, = live.kube.of("Secret")
    held = " ".join(base64.b64decode(v).decode() for v in secret["data"].values())
    for credential in ("ghs_read", "bws-write", "storage-token"):
        assert credential not in held, credential


@then(parsers.parse('the run records the commit "{commit}" and the image "{image}"'))
def records_commit(live: Live, commit: str, image: str) -> None:
    _made(live)
    assert live.run.commit == commit and live.run.image == image
    assert live.run.record()["commit"] == commit


@then(parsers.parse('the journal notes "{said}"'))
def journal_notes(live: Live, said: str) -> None:
    said = said.replace("<id>", live.run.id.lower())
    with live.runs.changed:
        assert live.runs.changed.wait_for(lambda: any(said in (e.get("result") or "") for e in live.run.journal),
                                          timeout=10), live.run.journal


@then("nothing was walked by the engine itself")
def engine_walked_nothing(live: Live) -> None:
    assert live.spawn.calls == []


@then("the service's walk lock is free again")
def lock_free(live: Live) -> None:
    live.runs.executor.wait()
    lock = live.world.engine.walking(REPOSITORY)
    assert lock.acquire(blocking=False)
    lock.release()


@then("the first run's token is refused on the second run's executor read and events, with 403")
def token_scope(live: Live) -> None:
    other = {"Authorization": f"Bearer {live.first.token}"}
    client = live.world.client
    assert client.get(f"/runs/{live.run.id}/executor", headers=other).status_code == 403
    event = {"seq": 1, "need": "k8s.secret:a", "from": "waiting", "to": "checking"}
    assert client.post(f"/runs/{live.run.id}/events", json=event, headers=other).status_code == 403
    assert live.run.needs["k8s.secret:a"].state == "waiting"
    own = {"Authorization": f"Bearer {live.first.token}"}
    assert client.get(f"/runs/{live.first.id}/executor", headers=own).status_code == 200


@then("the run, read with its token, says it is stopping")
def reads_stopping(live: Live) -> None:
    assert _read_as_executor(live, live.run.token).json()["stopping"] is True


@then("the Job is still there")
def job_still_there(live: Live) -> None:
    job = _made(live)
    assert (job["metadata"]["namespace"], job["metadata"]["name"]) in live.kube.jobs
    assert not live.run.ended


@then("no Job was made")
def no_job(live: Live) -> None:
    live.runs.executor.wait()
    assert live.kube.made == []


@then("a Job that ends now changes nothing on the ended run")
def lost_late(live: Live) -> None:
    before = (live.run.state, [e["seq"] for e in live.run.journal])
    live.runs.lost(live.run, "its Job is gone")
    assert (live.run.state, [e["seq"] for e in live.run.journal]) == before


@given(parsers.parse("the inline engine, an off-cluster block whose executor namespace is \"{namespace}\", and the live needs {found}"))
def off_cluster_job(live: Live, namespace: str, found: str) -> None:
    _deploy_block(live, {"executor": {"namespace": namespace}, "needs": []})
    live_needs(live, found)


@then(parsers.parse('the engine made the Job "run-<id>" in "{namespace}", though it walks inline'))
def job_made_inline(live: Live, namespace: str) -> None:
    kube = live.spare_kube
    with kube.changed:
        assert kube.changed.wait_for(lambda: len(kube.made) >= 2, timeout=10), kube.made
    job = kube.of("Job")[0]
    assert job["metadata"]["namespace"] == namespace and job["metadata"]["name"] == job_name(live.run.id), job


@then("no Job was made")
def no_job(live: Live) -> None:
    assert getattr(live, "spare_kube", None) is None or live.spare_kube.made == [], live.spare_kube.made


@given(parsers.parse('the inline engine, a deploy block that is not JSON, and the live needs {found}'))
def unreadable_block(live: Live, found: str) -> None:
    live.world.runner.configs[REPOSITORY] = "not json"
    live_needs(live, found)


# --- Remove person (removals.feature)

CONTROLLER = "owner@example.eu"


class Proposed:
    """Access changes, as removals.py asks them (changes.Changes): what it was asked, or how it fails."""

    def __init__(self) -> None:
        self.asked: list[dict] = []
        self.fails = ""
        self.pulls: list[dict] = []
        self.problem = ""
        self.forgotten = 0
        self.hold: dict | None = None

    def queue(self, kind, subject, asked, by, note=""):
        if self.fails == "is refused":
            return "GitHub refused the proposal (no)"
        if self.fails == "fails on its own":
            raise RuntimeError("no")
        (change,) = asked
        self.asked.append({"kind": kind, "subject": subject, "change": change, "actor": by, "note": note})
        return ""

    def frozen(self):
        """A freeze's hold on the lock, as /access shows it (changes.Changes.frozen)."""
        return self.hold

    def holder(self):
        """The change in flight: one for the address of the pending pull, if any."""
        for pull in self.pulls:
            change = pull["change"]
            return {"subject": change["address"], "asked": [change], "pull": {"url": pull["url"]}}
        return None


def _removal_bind(live: Live) -> None:
    from convergence.removals import Removals  # noqa: PLC0415
    w = live.world
    live.proposed = getattr(live, "proposed", None) or Proposed()
    live.removals = Removals(w.approvals, live.runs, None, w.engine, site=SITE, log=w.lines.append,
                             clock=lambda: w.now, changes=live.proposed)
    w.client = TestClient(create_app(w.engine, Journals(w.storage), w.approvals, w.callers, site=SITE,
                                     key=b"k" * 32, clock=lambda: w.now, runs=live.runs, removals=live.removals,
                                     changes=live.proposed))


def _state(live: Live, block: dict) -> None:
    clone = live.world.engine.clones.path(REPOSITORY)
    (clone / "state.json").write_text(json.dumps({"owner": "Sustenaut", "repos": {}, "access": block}, indent=2))


@given(parsers.parse('the access unit, walked by a Job in "{namespace}", with the needs "{first}" ready and '
                     '"{need}" ready after it'))
def access_unit(live: Live, namespace: str, first: str, need: str) -> None:
    live.kube = Kube()
    _deploy_block(live, {"executor": {"namespace": namespace}, "needs": [
        {"type": "auth.access", "realm": "team", "client": "sustenaut.eu"}]})
    live_needs(live, f'"{first}" ready, "{need}" ready after "{first}"')
    _removal_bind(live)


@given(parsers.parse('its access config names the controller "{controller}", and "{a}" and "{b}" in "{held}"'))
def access_config(live: Live, controller: str, a: str, b: str, held: str) -> None:
    live.block = {"version": 1, "controllers": [controller], "sets": {},
                  "people": {a: {"sets": [held]}, b: {"sets": [held]}}}
    _state(live, live.block)


@given("a freeze holds the change lock")
def freeze_holds_lock(live: Live) -> None:
    said = "auth is being updated: access changes are paused until 12:15 UTC"
    live.proposed.hold = {"what": "auth", "until": "2026-12-21T12:15:00Z", "said": said}


@given("nothing more")
def nothing_more() -> None:
    pass


@given(parsers.parse('a second controller "{address}"'))
def second_controller(live: Live, address: str) -> None:
    live.block["controllers"].append(address)
    _state(live, live.block)


@given(parsers.parse("the last check found {address} switched off"))
def found_switched_off(live: Live, address: str) -> None:
    w = live.world
    states = {n: "ready" for n in live.needs}
    document = journal(states=states)
    document["needs"][-1]["details"] = [f"{address} is in config for data, and their account is switched off or "
                                        "removed: off-limits, pending removal from config"]
    w.runner.walk_prints(REPOSITORY, document, code=0)
    w.engine.round()


@given("the unit walks inline")
def walks_inline(live: Live) -> None:
    w = live.world
    _deploy_block(live, {"namespace": "notifier"})
    w.engine.round()


@given("the unit's next walk no longer shows \"auth.access:team\"")
def next_walk_lacks(live: Live) -> None:
    live.world.runner.walk_prints(REPOSITORY, journal(states={"k8s.secret:a": "ready"}), code=0)


@given(parsers.parse("proposing {fails}"))
def proposing_fails(live: Live, fails: str) -> None:
    live.proposed.fails = fails


def _controller(origin: str = SITE) -> dict[str, str]:
    return {"X-Forwarded-Email": CONTROLLER, "X-Forwarded-Groups": "controller,convergence,data", "Origin": origin}


@when(parsers.re(r'(?P<who>the controller|the controller, from another site|the controller, at the console|a person with the role convergence) '
                 r'removes "(?P<address>[^"]+)", typing "(?P<typed>[^"]+)"'))
def removes(live: Live, who: str, address: str, typed: str) -> None:
    token = live.world.person_token(["access-proposer", "convergence", "data"], email=CONTROLLER, azp=CONSOLE_CLIENT)
    headers = {"the controller": _controller(), "the controller, at the console": {"Authorization": f"Bearer {token}"},
               "the controller, from another site": _controller("https://evil.example"),
               "a person with the role convergence": person()}[who]
    live.answer = live.world.client.post("/console/access/removals" if "console" in who else "/access/removals",
                                         json={"address": address, "confirm": typed}, headers=headers)
    live.world.approvals.wait()
    if live.answer.status_code == 201:
        live.run = live.runs.runs[live.answer.json()["id"]]


@when(parsers.parse('the controller posts the removal "{body}"'))
def posts_removal(live: Live, body: str) -> None:
    live.answer = live.world.client.post("/access/removals", content=body,
                                         headers={**_controller(), "Content-Type": "application/json"})


@when(parsers.parse('the run\'s executor walks "{need}" to ready, and exits 0'))
def walks_to_ready(live: Live, need: str) -> None:
    for frm, to in (("waiting", "checking"), ("checking", "found"), ("found", "fulfilling"),
                    ("fulfilling", "checking"), ("checking", "ready")):
        posts_event(live, need, frm, to)
        assert live.answers[-1].status_code == 200, live.answers[-1].text
    posts_exit(live, 0)


@when(parsers.parse('the run\'s executor walks "{need}" to ready saying "{said}", and exits 0'))
def walks_to_ready_saying(live: Live, need: str, said: str) -> None:
    for frm, to in (("waiting", "checking"), ("checking", "found"), ("found", "fulfilling"),
                    ("fulfilling", "checking"), ("checking", "ready")):
        live.event_body = {"seq": live.run.needs[need].seq + 1, "need": need, "from": frm, "to": to, "at": "now",
                           **({"result": said} if to == "ready" else {})}
        live.answers = [_event(live, live.event_body)]
        assert live.answers[-1].status_code == 200, live.answers[-1].text
    posts_exit(live, 0)


@then(parsers.parse('the removal\'s pull request says "{said}"'))
def removal_note_says(live: Live, said: str) -> None:
    live.removals.wait()
    (asked,) = live.proposed.asked
    assert said in asked["note"], asked["note"]


@given(parsers.parse('"{address}" was removed, the record of what was applied not amended, their removal\'s pull '
                     'request closed unmerged'))
def removed_unamended(live: Live, address: str) -> None:
    removes(live, "the controller", address, address)
    walks_to_ready_saying(live, "auth.access:team", "not amended: the last applied access could not be read")
    live.removals.wait()
    live.removed = live.run
    live.proposed.asked.clear()


@given(parsers.parse('"{address}" was put back since'))
@when(parsers.parse('"{address}" was put back since'))
def put_back_since(live: Live, address: str) -> None:
    live.world.now += 60
    puts_back(live, "the controller", address, address)
    assert live.answer.status_code == 201, live.answer.text
    walks_to_ready(live, "auth.access:team")
    live.removals.wait()


@when("the engine's executor is asked to walk an operation's run on a unit not fulfilled as a Job")
def chooser_refuses(live: Live) -> None:
    from convergence.approvals import Ask, Requester  # noqa: PLC0415
    w = live.world
    _deploy_block(live, {"namespace": "notifier"})
    w.engine.round()
    ask = Ask("op-1", "fulfil", Requester("person", CONTROLLER, actor=CONTROLLER), REPOSITORY, "notifier", w.now,
              w.now + 60, mode="live", operation={"kind": "access-remove", "need": "auth.access:team", "address": "x"})
    w.approvals.asks[ask.id] = ask
    live.run = live.runs.create(ask)
    live.runs.executor.start(live.run)


@when(parsers.parse('an operation names the need "{need}" of the access unit'))
def operate_other(live: Live, need: str) -> None:
    live.pressed = live.world.approvals.operate(REPOSITORY, "notifier", {"kind": "access-remove", "need": need,
                                                                        "address": "anna@example.org"}, CONTROLLER)


@then(parsers.parse('it is refused, saying "{said}"'))
def operate_refused(live: Live, said: str) -> None:
    assert isinstance(live.pressed, str) and said in live.pressed, live.pressed


@then(parsers.parse('that run ends "{state}", saying "{said}"'))
def that_run_ends(live: Live, state: str, said: str) -> None:
    assert live.run.state == state, live.run.state
    assert any(said in (e.get("result") or "") for e in live.run.journal), live.run.journal


@then("the answer is 201, naming the run")
def answer_names_run(live: Live) -> None:
    assert live.answer.status_code == 201, live.answer.text
    assert live.answer.json()["run"] == f"/runs/{live.run.id}"


@then(parsers.parse('the answer is {status:d}, saying "{said}"'))
def answer_saying(live: Live, status: int, said: str) -> None:
    assert live.answer.status_code == status, live.answer.text
    assert said in live.answer.text, live.answer.text


@then("no run was made")
def no_run(live: Live) -> None:
    assert live.runs.runs == {}, live.runs.runs


@then(parsers.parse('the run walks "{need}" alone, a fulfil after nothing'))
def walks_alone(live: Live, need: str) -> None:
    _until(live, lambda: live.run.state == "running")
    assert list(live.run.needs) == [need] and live.run.needs[need].mode == "fulfil" and live.run.needs[need].after == []


@then(parsers.parse('the run\'s plan says "{said}", and its key binds the operation'))
def plan_binds(live: Live, said: str) -> None:
    from convergence.runs import run_key  # noqa: PLC0415
    record = live.run.record()
    assert [p["change"] for p in record["plan"]] == [said], record["plan"]
    assert live.run.plan_key == live.world.approvals.asks[live.run.id].plan_sha256
    assert live.run.plan_key != run_key(live.run.plan, live.run.needs)
    other = {**live.run.operation, "address": "carl@example.org"}
    assert live.run.plan_key != run_key(live.run.plan, live.run.needs, other)


@then("the run is running, approved by the controller")
def running_by_controller(live: Live) -> None:
    assert live.run.state == "running" and live.run.approver == CONTROLLER, (live.run.state, live.run.approver)


@then(parsers.parse('the run, read with its token, carries the operation {kind} of "{address}" through "{need}"'))
def carries_operation(live: Live, kind: str, address: str, need: str) -> None:
    view = _read_as_executor(live, live.run.token).json()
    assert {k: v for k, v in view["operation"].items() if k != "sets"} == {"kind": kind, "need": need,
                                                                          "address": address}, view.get("operation")
    assert list(view["needs"]) == [need]


@then(parsers.parse('its Job walks in "{namespace}", saying the controller approved it'))
def job_in(live: Live, namespace: str) -> None:
    job = _made(live)
    env = {e["name"]: e.get("value") for e in job["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert job["metadata"]["namespace"] == namespace and env["PUBRULES_WALK_BY"] == CONTROLLER, (job["metadata"], env)


@then("the journal's results name no address")
def journal_no_address(live: Live) -> None:
    assert "@" not in json.dumps([e.get("result", "") for e in live.run.journal]), live.run.journal


@then(parsers.parse('the engine proposed removing "{address}" as the controller, saying Keycloak deletes the account '
                    '30 days later'))
def proposed_removal(live: Live, address: str) -> None:
    live.removals.wait()
    (asked,) = live.proposed.asked
    day = time.strftime("%Y-%m-%d", time.gmtime(int(live.world.now) + 30 * 86400))
    assert asked["change"] == {"change": "remove", "address": address} and asked["actor"] == CONTROLLER, asked
    assert (asked["kind"], asked["subject"]) == ("remove", address), asked
    assert f"Keycloak deletes the account 30 days later, on {day}, unless it is put back" in asked["note"], asked
    assert f"{SITE}/runs/{live.run.id}" in asked["note"], asked
    assert asked["note"].endswith("They were in: data."), asked


@then("nothing was proposed")
def nothing_proposed(live: Live) -> None:
    live.removals.wait()
    assert live.proposed.asked == [], live.proposed.asked


def _access(live: Live) -> dict:
    live.removals.wait()
    answer = live.world.client.get("/access", headers={**_controller(), "Accept": "application/json"})
    assert answer.status_code == 200, answer.text
    return answer.json()


@then(parsers.parse('the access page shows "{address}" removed, with the day Keycloak deletes the account and the '
                    'pull request'))
def page_removed(live: Live, address: str) -> None:
    seen = _access(live)
    entry = seen["removals"][address]
    day = time.strftime("%Y-%m-%d", time.gmtime(int(live.world.now) + 30 * 86400))
    assert entry["state"] == "done" and entry["deleted_on"] == day and entry["run"] == f"/runs/{live.run.id}", entry
    assert entry["pull"] == {"queued": True}, entry
    assert seen["viewer"]["may_remove"] is True


@then(parsers.parse('once config no longer names "{address}", their page still shows the removal, for Put back'))
def page_after_config(live: Live, address: str) -> None:
    from convergence import access
    seen = _access(live)
    seen["people"] = [p for p in seen.get("people") or [] if p["address"] != address]
    found = access.person(seen, address)
    assert found is not None and found["sets"] == [] and found["removal"]["state"] == "done", found
    seen["removals"] = {}
    assert access.person(seen, address) is None


@then(parsers.re(r'the access page shows "(?P<address>[^"]+)"\'s removal "(?P<state>\w+)", saying "(?P<said>[^"]*)"$'))
def page_removal_state(live: Live, address: str, state: str, said: str) -> None:
    entry = _access(live)["removals"][address]
    assert entry["state"] == state and entry["why"] == said, entry


@then(parsers.parse('the access page shows the pull request of "{address}"\'s removal failed: "{said}"'))
def page_pull_failed(live: Live, address: str, said: str) -> None:
    entry = _access(live)["removals"][address]
    assert entry["pull"] == {"error": said}, entry


@then(parsers.parse('the log says "{said}"'))
def log_says(live: Live, said: str) -> None:
    assert any(said in line for line in live.world.lines), live.world.lines


@then(parsers.parse('switching "{need}" to check is refused with {status:d}, saying "{said}"'))
def switch_refused(live: Live, need: str, status: int, said: str) -> None:
    answer = live.world.client.post(f"/runs/{live.run.id}/needs/{need}/mode", json={"mode": "check"},
                                    headers=_controller())
    assert answer.status_code == status and said in answer.text, answer.text


@then("no Job was made for it")
def no_job_for_it(live: Live) -> None:
    assert live.kube.made == [], live.kube.made


@then(parsers.parse('the run read back walks "{need}" alone'))
def read_back_alone(live: Live, need: str) -> None:
    assert list(live.runs.runs[live.run.id].needs) == [need]


@given("no walk has shown the access converger")
def no_converger(live: Live) -> None:
    live.world.engine.status.services.clear()


@given("the clone has no state.json")
def clone_no_state(live: Live) -> None:
    (live.world.engine.clones.path(REPOSITORY) / "state.json").unlink()


@given("the engine may not write")
def may_not_write(live: Live) -> None:
    live.world.engine.fulfil_token = None


@given("the unit's deploy block is not JSON")
def block_not_json(live: Live) -> None:
    live.world.runner.configs[REPOSITORY] = "not json"
    live.world.engine.round()


@given("storage refuses every write")
def storage_refuses(live: Live) -> None:
    live.world.storage.refuse_writes = True


# --- Put back and Resend invitation (putback.feature)


@given(parsers.parse('"{address}" was removed, their removal\'s pull request merged'))
def removed_and_merged(live: Live, address: str) -> None:
    removes(live, "the controller", address, address)
    assert live.answer.status_code == 201, live.answer.text
    walks_to_ready(live, "auth.access:team")
    live.removals.wait()
    live.removed = live.run
    live.proposed.asked.clear()
    del live.block["people"][address]
    _state(live, live.block)


@given(parsers.parse('"{address}" was removed, their removal\'s pull request closed unmerged'))
def removed_not_merged(live: Live, address: str) -> None:
    removes(live, "the controller", address, address)
    walks_to_ready(live, "auth.access:team")
    live.removals.wait()
    live.removed = live.run
    live.proposed.asked.clear()


@given(parsers.parse('"{address}" is in no set in config'))
def in_no_set(live: Live, address: str) -> None:
    live.block["people"][address] = {"sets": []}
    _state(live, live.block)


@given(parsers.parse("a change for {address} is in flight as #{number:d}"))
def change_in_flight(live: Live, address: str, number: int) -> None:
    live.proposed.pulls = [{"number": number, "url": f"https://github.com/Sustenaut/release-state/pull/{number}",
                            "change": {"change": "join", "address": address, "set": "data"}}]


@given(parsers.parse("{days:d} days pass"))
def days_pass(live: Live, days: int) -> None:
    live.world.now += days * 86400


@given("refreshing the clone fails")
@when("refreshing the clone fails")
def refresh_fails(live: Live) -> None:
    def fail(*_: object) -> None:
        raise OSError("no")
    live.world.engine.clones.refresh = fail


@when(parsers.re(r'(?P<who>the controller|a person with the role convergence) puts back "(?P<address>[^"]+)", '
                 r'typing "(?P<typed>[^"]+)"'))
def puts_back(live: Live, who: str, address: str, typed: str) -> None:
    headers = {"the controller": _controller(), "a person with the role convergence": person()}[who]
    live.answer = live.world.client.post("/access/restorations", json={"address": address, "confirm": typed},
                                         headers=headers)
    live.world.approvals.wait()
    if live.answer.status_code == 201:
        live.run = live.runs.runs[live.answer.json()["id"]]


@when(parsers.parse('the controller resends "{address}"\'s invitation'))
def resends(live: Live, address: str) -> None:
    live.answer = live.world.client.post("/access/resends", json={"address": address}, headers=_controller())
    live.world.approvals.wait()
    if live.answer.status_code == 201:
        live.run = live.runs.runs[live.answer.json()["id"]]


@when(parsers.parse('the controller posts the resend "{body}"'))
def posts_resend(live: Live, body: str) -> None:
    live.answer = live.world.client.post("/access/resends", content=body,
                                         headers={**_controller(), "Content-Type": "application/json"})


@when(parsers.parse('the controller posts the put back "{body}"'))
def posts_put_back(live: Live, body: str) -> None:
    live.answer = live.world.client.post("/access/restorations", content=body,
                                         headers={**_controller(), "Content-Type": "application/json"})


@then(parsers.parse('the run carries the operation {kind} of "{address}" with the sets "{sets}"'))
def carries_with_sets(live: Live, kind: str, address: str, sets: str) -> None:
    view = _read_as_executor(live, live.run.token).json()
    assert view["operation"] == {"kind": kind, "need": "auth.access:team", "address": address,
                                 "sets": [x for x in sets.split(",") if x]}, view["operation"]


@then(parsers.parse('the run carries the operation {kind} of "{address}"'))
def carries_plain(live: Live, kind: str, address: str) -> None:
    view = _read_as_executor(live, live.run.token).json()
    assert view["operation"] == {"kind": kind, "need": "auth.access:team", "address": address}, view["operation"]


@then(parsers.parse('the engine proposed adding "{address}" back in "{sets}" as the controller'))
def proposed_back(live: Live, address: str, sets: str) -> None:
    live.removals.wait()
    (asked,) = live.proposed.asked
    assert asked["change"] == {"change": "add-person", "address": address, "sets": sets.split(",")}, asked
    assert asked["actor"] == CONTROLLER, asked
    assert asked["note"].startswith("Put back switched the account on again"), asked
    assert f"{SITE}/runs/{live.run.id}" in asked["note"], asked


@then(parsers.parse('the access page shows "{address}" put back, with the pull request'))
def page_put_back(live: Live, address: str) -> None:
    entry = _access(live)["removals"][address]
    assert entry["kind"] == "restore" and entry["state"] == "done" and entry["put_back_at"], entry
    assert entry["pull"] == {"queued": True}, entry


@then(parsers.parse('the access page shows "{address}" put back, with no pull request: "{said}"'))
def page_put_back_no_pull(live: Live, address: str, said: str) -> None:
    entry = _access(live)["removals"][address]
    assert entry["kind"] == "restore" and entry["state"] == "done", entry
    assert said in entry["pull"]["error"], entry


@then(parsers.parse('the access page shows "{address}"\'s invitation resent'))
def page_resent(live: Live, address: str) -> None:
    seen = _access(live)
    assert seen["resends"][address]["kind"] == "resend" and seen["resends"][address]["state"] == "done", seen
    assert address not in seen["removals"], seen["removals"]

