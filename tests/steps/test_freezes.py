"""Steps for the admin freeze (freezes.feature): freezes.py against a faked cluster, GitHub and
change lock, with release-state's freezes.json in a clone."""

from __future__ import annotations

import calendar
import json
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from convergence.approvals import Ledger
from convergence.changes import Busy
from convergence.engine import Engine, Service
from convergence.freezes import HEAD, Freezes, Refused
from convergence.jobs import Chooser
from convergence.walker import Walk

from .fakes import Storage, journal

scenarios("freezes.feature")

STATE = "Sustenaut/release-state"
AUTH = "Sustenaut/auth"
IMAGE = "ghcr.io/sustenaut/sustenaut-auth-recorder@sha256:" + "b" * 64


def _at(iso: str) -> float:
    return float(calendar.timegm(time.strptime(iso, "%Y-%m-%dT%H:%M:%SZ")))


class Stopped(BaseException):
    """The engine's pod stopped mid-freeze."""


class Kube:
    """Jobs as the API server keeps them; each ends when a step says so."""

    def __init__(self) -> None:
        self.made: list[dict[str, Any]] = []
        self.ends: dict[str, tuple[str, str]] = {}  # name -> (condition, output)
        self.stop_after_create = False
        self.refuse_logs = False
        self.refuse_create = False
        self.refuse_services = False
        self.services: dict[tuple[str, str], dict[str, Any]] = {}
        self.pod: dict[str, Any] | None = None  # the running Job's pod, by its status
        self.refuse_pods = False
        self.looked = 0  # how often the Job's pods were asked for
        self.said: list[dict[str, Any]] = []  # events about the Job
        self.printing = ""  # what a Job not ended has printed

    def create(self, manifest: dict[str, Any]) -> dict[str, Any]:
        if self.refuse_create:
            raise RuntimeError(f"kubectl create {manifest['kind']}: forbidden")
        self.made.append(manifest)
        return manifest

    def job(self, namespace: str, name: str) -> dict[str, Any] | None:
        if not any(m["metadata"]["name"] == name for m in self.made):
            return None
        if self.stop_after_create:
            raise Stopped  # the engine's pod stopped: no `except Exception` catches it
        end = self.ends.get(name)
        return {"status": {"conditions": [{"type": end[0], "status": "True", "reason": "BackoffLimitExceeded",
                                           "message": "failed"}] if end else []}}

    def logs(self, namespace: str, job: str) -> str:
        if self.refuse_logs:
            raise RuntimeError("kubectl logs: forbidden")
        return "step: realms done\n" + self.ends[job][1] + "\n" if job in self.ends else self.printing

    def pods(self, namespace: str, job: str) -> list[dict[str, Any]]:
        self.looked += 1
        if self.refuse_pods:
            raise RuntimeError("kubectl get pods: forbidden")
        return [{"status": self.pod}] if self.pod else []

    def events(self, namespace: str, job: str) -> list[dict[str, Any]]:
        return self.said

    def service(self, namespace: str, name: str) -> dict[str, Any] | None:
        if self.refuse_services:
            raise RuntimeError("kubectl get service: forbidden")
        return self.services.get((namespace, name))


class GitHub:
    def __init__(self) -> None:
        self.asked: list[str] = []
        self.states: dict[str, str] = {}
        self.main_sha = "abc123"
        self.ignore: set[str] = set()
        self.refuse: set[str] = set()
        self.down = False

    def switch(self, repository: str, workflow: str, on: bool) -> None:
        verb = "enable" if on else "disable"
        if verb in self.refuse:
            raise RuntimeError("GitHub said 403")
        self.asked.append(f"{verb} {workflow}")
        if verb not in self.ignore:
            self.states[workflow] = "active" if on else "disabled_manually"

    def state(self, repository: str, workflow: str) -> str:
        if self.down:
            raise RuntimeError("GitHub said 502")
        return self.states.get(workflow, "active")

    def main(self, repository: str) -> str:
        return self.main_sha

    def dispatch(self, repository: str, workflow: str) -> None:
        self.asked.append(f"dispatch {workflow}")


class Lock:
    """The change lock as freezes.py uses it (changes.Changes: take_hold, release_hold, hold)."""

    def __init__(self) -> None:
        self.hold: dict[str, Any] | None = None
        self.current: Any = None

    def take_hold(self, hold: dict[str, Any]) -> None:
        if self.current is not None:
            raise Busy(self.current)
        self.hold = dict(hold)

    def release_hold(self) -> None:
        self.hold = None


class World:
    def __init__(self, tmp: Path) -> None:
        self.tmp, self.storage, self.kube, self.github = tmp, Storage(), Kube(), GitHub()
        self.lock, self.now, self.lines, self.refused = Lock(), 0.0, [], ""
        self.engine = SimpleNamespace(settings=SimpleNamespace(states=(STATE,)),
                                      clones=SimpleNamespace(path=lambda repository: tmp / repository))
        self.freezes = self.made()
        self.releases = SimpleNamespace(releases={}, on_verified=lambda release: None)

    def made(self) -> Freezes:
        return Freezes(self.engine, self.lock, self.kube, self.github, Ledger(self.storage, head=HEAD,
                       name="freeze.json"), site="https://convergence.example", log=self.lines.append,
                       clock=lambda: self.now, sleep=lambda s: time.sleep(0.002), new_id=lambda: "f1")

    def declare(self, **changed: Any) -> None:
        entry = {"unit": "auth", "namespace": "auth", "account": "freeze", "image": IMAGE,
                 "secret": {"name": "auth-secrets", "key": "config-client-secret", "env": "ADMIN_SECRET"},
                 "workflow": "auth.yml", "what": "auth", "max_minutes": 30,
                 "skip_needs": ["auth.access:team", "Sustenaut/release-state auth.access:team"],
                 **changed}
        clone = self.tmp / STATE
        clone.mkdir(parents=True, exist_ok=True)
        (clone / "freezes.json").write_text(json.dumps({"version": 1, "freezes": {AUTH: entry}}))

    def job(self, name: str) -> dict[str, Any]:
        return next(m for m in self.kube.made if m["metadata"]["name"] == name)


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


@given(parsers.parse("release-state declares a freeze of Sustenaut/auth for up to {n:d} minutes"))
def declared(world: World, n: int) -> None:
    world.declare(max_minutes=n)


@given(parsers.parse('release-state declares a freeze of Sustenaut/auth by the tag "{image}"'))
def declared_by_tag(world: World, image: str) -> None:
    world.declare(image=image)


@given(parsers.parse("the freezer, at {iso}"))
@given(parsers.parse("it is {iso}"))
def at(world: World, iso: str) -> None:
    world.now = _at(iso)


@given("an access change is in flight")
def change_in_flight(world: World) -> None:
    world.lock.current = SimpleNamespace(by="owner@example.eu", at=world.now)


@given("Sustenaut/auth is frozen")
def frozen(world: World) -> None:
    world.kube.ends["freeze-f1"] = ("Complete", "verdict: frozen until 2026-12-21T12:15:00Z")
    world.freezes.use_threads = False
    world.freezes.freeze(AUTH, 15, "switch", "owner@example.eu")
    world.freezes.use_threads = True
    assert world.freezes.current["state"] == "frozen", world.freezes.current


@given(parsers.parse('main moves to "{sha}"'))
def main_moves(world: World, sha: str) -> None:
    world.github.main_sha = sha


@given("GitHub shows auth.yml disabled")
def workflow_disabled(world: World) -> None:
    world.github.states["auth.yml"] = "disabled_manually"


@when(parsers.parse('{by} freezes {repository} for {minutes:d} minutes because "{reason}"'))
def freeze(world: World, by: str, repository: str, minutes: int, reason: str) -> None:
    try:
        world.freezes.freeze(repository, minutes, reason, by)
    except Refused as e:
        world.refused = str(e)


@when(parsers.parse("{by} freezes Sustenaut/auth for {minutes:d} minutes, and the engine stops while its Job runs"))
def freeze_then_stop(world: World, by: str, minutes: int) -> None:
    world.kube.stop_after_create = True
    world.freezes.use_threads = False
    with pytest.raises(Stopped):
        world.freezes.freeze(AUTH, minutes, "switch", by)


@when(parsers.parse('the engine starts again, and the Job "{name}" ends "{condition}" saying "{said}"'))
def restart(world: World, name: str, condition: str, said: str) -> None:
    world.kube.stop_after_create = False
    world.kube.ends[name] = (condition, said)
    world.lock = Lock()
    world.freezes = world.made()
    world.freezes.start()
    world.freezes.wait()


@when(parsers.parse('{by} unfreezes "{freeze_id}"'))
def unfreeze(world: World, by: str, freeze_id: str) -> None:
    try:
        world.freezes.unfreeze(freeze_id, by)
    except Refused as e:
        world.refused = str(e)


@given(parsers.parse('the Job "{name}" will end "{condition}" saying "{said}"'))
@when(parsers.parse('the Job "{name}" will end "{condition}" saying "{said}"'))
def job_will_end(world: World, name: str, condition: str, said: str) -> None:
    world.kube.ends[name] = (condition, said)


@given(parsers.parse('the Job "{name}" ends "{condition}" saying "{said}"'))
@when(parsers.parse('the Job "{name}" ends "{condition}" saying "{said}"'))
@then(parsers.parse('the Job "{name}" ends "{condition}" saying "{said}"'))
def job_ends(world: World, name: str, condition: str, said: str) -> None:
    world.kube.ends[name] = (condition, said)
    world.freezes.wait()


@when("the freezer looks")
def looks(world: World) -> None:
    world.freezes.tick()


@when(parsers.parse('a round walks {repository} with "{a}" {sa} and "{b}" {sb}'))
def round_walks(world: World, repository: str, a: str, sa: str, b: str, sb: str) -> None:
    class Rounds:
        _record = Engine._record

    rounds = Rounds()
    rounds.freezes, rounds.log, rounds.published = world.freezes, world.lines.append, []
    rounds._publish = rounds.published.append
    document = journal(repository, "auth" if repository == AUTH else "access", {a: sa, b: sb})
    rounds._record(Service(repository), Walk(repository, "2026-12-21T12:00:00Z", 1.0, [document]))
    world.document = rounds.published[-1]


@then(parsers.parse('the freeze is "{state}" until "{until}"'))
def freeze_is(world: World, state: str, until: str) -> None:
    world.freezes.wait()
    current = world.freezes.current
    assert current is not None and (current["state"], current["until"]) == (state, until), (current, world.lines)


@then(parsers.parse('no freeze is current, the last ended "{state}"'))
def none_current(world: World, state: str) -> None:
    world.freezes.wait()
    assert world.freezes.current is None
    assert world.freezes.ended[-1]["state"] == state, world.freezes.ended[-1]


@then(parsers.parse('the change lock is held by freeze "{freeze_id}"'))
def lock_held(world: World, freeze_id: str) -> None:
    assert world.lock.hold is not None and world.lock.hold["id"] == freeze_id
    assert world.lock.hold["until"] == world.freezes.current["until"]


@then("the change lock is free")
def lock_free(world: World) -> None:
    assert world.lock.hold is None


@then(parsers.parse('GitHub was asked "{asked}"'))
def asked(world: World, asked: str) -> None:
    assert ", ".join(world.github.asked) == asked, world.github.asked


@then("GitHub was asked nothing")
def asked_nothing(world: World) -> None:
    assert world.github.asked == []


@then(parsers.parse('the Job "{name}" runs "{command}" as "{account}" in "{namespace}"'))
def job_runs(world: World, name: str, command: str, account: str, namespace: str) -> None:
    job = world.job(name)
    pod = job["spec"]["template"]["spec"]
    assert job["metadata"]["namespace"] == namespace
    assert pod["serviceAccountName"] == account
    (container,) = pod["containers"]
    assert " ".join(container["command"]) == command


@then("the Job \"freeze-f1\" runs the declared image by digest, with only the declared secret, and its pods are freezers")
def job_stripped(world: World) -> None:
    job = world.job("freeze-f1")
    pod = job["spec"]["template"]
    (container,) = pod["spec"]["containers"]
    assert container["image"] == IMAGE
    assert "envFrom" not in container
    secrets = [e for e in container["env"] if "valueFrom" in e]
    assert secrets == [{"name": "ADMIN_SECRET", "valueFrom": {"secretKeyRef": {"name": "auth-secrets",
                                                                                "key": "config-client-secret"}}}]
    assert not any("GITHUB" in e["name"] for e in container["env"])
    assert pod["metadata"]["labels"]["sustenaut/role"] == "freezer"
    assert pod["spec"].get("automountServiceAccountToken") is True


@then(parsers.parse('the freeze journal\'s current steps read "{steps}"'))
def journal_steps(world: World, steps: str) -> None:
    current = world.storage.events(HEAD)[-1]["current"]
    assert ", ".join(sorted(f"{k} {v['state']}" for k, v in current["steps"].items())) == steps, current["steps"]


@then(parsers.parse('the freeze is refused, saying "{text}"'))
def refused(world: World, text: str) -> None:
    assert text in world.refused, world.refused
    assert world.freezes.current is None and world.lock.hold is None


@when("the freezer reads the declarations")
def reads(world: World) -> None:
    world.declared = world.freezes.declared()


@then(parsers.parse('the freezer\'s problem says "{text}"'))
def problem(world: World, text: str) -> None:
    assert world.declared == {}
    assert text in world.freezes.problem, world.freezes.problem


@then(parsers.parse('the Job "{name}" was made once'))
def made_once(world: World, name: str) -> None:
    assert [m["metadata"]["name"] for m in world.kube.made].count(name) == 1


def _chooser(world: World) -> tuple[Chooser, list[tuple[str, str]], list[str]]:
    class Rounds:
        frozen = Engine.frozen

    engine = Rounds()
    engine.freezes = world.freezes
    finished: list[tuple[str, str]] = []
    started: list[str] = []
    runs = SimpleNamespace(engine=engine, _finish=lambda run, state, why: finished.append((state, why)))
    job = SimpleNamespace(start=lambda run: started.append(run.id))
    return Chooser(runs, job, job, lambda repository, unit: True), finished, started


@when(parsers.parse('runs of {first}\'s unit "{u1}" and {second}\'s unit "{u2}" start'))
def runs_start(world: World, first: str, u1: str, second: str, u2: str) -> None:
    world.started = {}
    for repository, unit in ((first, u1), (second, u2)):
        chooser, finished, started = _chooser(world)
        chooser.start(SimpleNamespace(id="r1", repository=repository, unit=unit, operation={}))
        world.started[unit] = (finished, started)


@then(parsers.parse('the run of "{unit}" is refused, saying "{text}"'))
def run_refused(world: World, unit: str, text: str) -> None:
    finished, started = world.started[unit]
    assert started == [] and finished and finished[0][0] == "failed" and text in finished[0][1], finished


@then(parsers.parse('the run of "{unit}" is not refused'))
def run_not_refused(world: World, unit: str) -> None:
    finished, started = world.started[unit]
    assert started == ["r1"] and finished == []


@then(parsers.parse('the need "{need}" is "{state}"'))
def need_is(world: World, need: str, state: str) -> None:
    found = {n["id"]: n["state"] for n in world.document["needs"]}
    assert found.get(need) == state, found


@then(parsers.parse('the round\'s summary is "{said}"'))
def summary(world: World, said: str) -> None:
    counts = world.document["summary"]
    assert ", ".join(f"{v} {k}" for k, v in counts.items() if v) == said, counts


# --- Declarations, refusals and failures

@given(parsers.parse("release-state's freezes.json reads '{text}'"))
def file_reads(world: World, text: str) -> None:
    (world.tmp / STATE / "freezes.json").write_text(text)


@given(parsers.parse('release-state declares a freeze of Sustenaut/auth in the namespace "{namespace}"'))
def declared_namespace(world: World, namespace: str) -> None:
    world.declare(namespace=namespace)


@given("release-state has no freezes.json")
def no_file(world: World) -> None:
    (world.tmp / STATE / "freezes.json").unlink()


@then("the freezer declares nothing, with no problem")
def declares_nothing(world: World) -> None:
    assert world.declared == {} and world.freezes.problem == ""


@then(parsers.parse('the freeze is still refused, saying "{text}"'))
def still_refused(world: World, text: str) -> None:
    assert text in world.refused, world.refused


@then(parsers.parse('the unfreeze is refused, saying "{text}"'))
def unfreeze_refused(world: World, text: str) -> None:
    assert text in world.refused, world.refused
    world.refused = ""


@given(parsers.parse("GitHub ignores {verb}ing auth.yml"))
def ignores(world: World, verb: str) -> None:
    world.github.ignore.add(verb + "e")


@given(parsers.parse("GitHub refuses {verb}ing auth.yml"))
@when(parsers.parse("GitHub refuses {verb}ing auth.yml"))
def refuses(world: World, verb: str) -> None:
    world.github.refuse.add(verb + "e")


@given("GitHub does not answer")
def github_down(world: World) -> None:
    world.github.down = True


@then(parsers.parse('the last freeze says "{text}"'))
def last_says(world: World, text: str) -> None:
    assert text in world.freezes.ended[-1].get("why", ""), world.freezes.ended[-1]


@then(parsers.parse('the current freeze says "{text}"'))
def current_says(world: World, text: str) -> None:
    world.freezes.wait()
    assert text in world.freezes.current.get("why", ""), world.freezes.current


@then(parsers.parse('the last freeze\'s step "{step}" is "{state}"'))
def last_step(world: World, step: str, state: str) -> None:
    assert world.freezes.ended[-1]["steps"][step]["state"] == state, world.freezes.ended[-1]["steps"]


@then("no Job was made")
def no_job(world: World) -> None:
    assert world.kube.made == []


@when(parsers.parse('the Job "{name}" is deleted'))
def deleted(world: World, name: str) -> None:
    world.kube.made = [m for m in world.kube.made if m["metadata"]["name"] != name]
    world.freezes.wait()


@when(parsers.parse("{n:d} minutes pass while its Job runs"))
def minutes_pass(world: World, n: int) -> None:
    world.now += n * 60
    world.freezes.wait()


@given("the cluster refuses the Jobs' logs")
def logs_refused(world: World) -> None:
    world.kube.refuse_logs = True


@given("the cluster answers the Jobs' logs")
def logs_answered(world: World) -> None:
    world.kube.refuse_logs = False


@given("storage refuses every write")
def refuse_writes(world: World) -> None:
    world.storage.refuse_writes = True


@then(parsers.parse('the freezer logged "{text}"'))
def logged(world: World, text: str) -> None:
    assert any(text in line for line in world.lines), world.lines


@when("the engine starts again")
def starts_again(world: World) -> None:
    world.lock = Lock()
    world.freezes = world.made()
    world.freezes.start()


@when(parsers.parse('{by} unfreezes "{freeze_id}", and the engine stops while its Job runs'))
def unfreeze_then_stop(world: World, by: str, freeze_id: str) -> None:
    world.kube.stop_after_create = True
    world.freezes.use_threads = False
    with pytest.raises(Stopped):
        world.freezes.unfreeze(freeze_id, by)


@then("the freezer found no workflow left disabled")
def no_stray(world: World) -> None:
    assert world.freezes.stray == {}


@given("the freeze has ended")
def freeze_ended(world: World) -> None:
    world.freezes.current = None


@when(parsers.parse('the engine is asked whether Sustenaut/auth\'s unit "{unit}" can be fulfilled'))
def asked_fulfil(world: World, unit: str) -> None:
    class Rounds:
        can_fulfil, frozen = Engine.can_fulfil, Engine.frozen

    rounds = Rounds()
    walk = Walk(AUTH, "2026-12-21T12:00:00Z", 1.0, [journal(AUTH, unit)])
    rounds.status = SimpleNamespace(services={AUTH: Service(AUTH, walk)})
    rounds.fulfil_token, rounds.freezes = (lambda: "t"), world.freezes
    world.fulfil = rounds.can_fulfil(AUTH, unit)


@then(parsers.parse('the engine says it cannot: "{reason}"'))
def cannot_fulfil(world: World, reason: str) -> None:
    assert world.fulfil == reason


@when("the freeze's GitHub turns auth.yml off, reads it, reads main, turns it on and dispatches it")
def github_calls(world: World) -> None:
    from convergence.freezes import GitHub as FreezeGitHub

    class Caller:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str, str]] = []

        def call(self, token: str, method: str, path: str, operation: str = "read", body: Any = None) -> Any:
            self.calls.append((f"{method} {path}", token, operation))
            return {"state": "active", "sha": "abc"}

    world.caller = Caller()
    github = FreezeGitHub(world.caller, lambda: "read", lambda name: f"dispatch:{name}")
    github.switch(AUTH, "auth.yml", on=False)
    assert github.state(AUTH, "auth.yml") == "active" and github.main(AUTH) == "abc"
    github.switch(AUTH, "auth.yml", on=True)
    github.dispatch(AUTH, "auth.yml")


@then(parsers.parse('GitHub was called "{call}" with "{token}" as "{operation}"'))
def called(world: World, call: str, token: str, operation: str) -> None:
    assert (call, token, operation) in world.caller.calls, world.caller.calls


# --- The freezes page

SITE = "https://convergence.example"
KEY = b"freezes-test-key"


def console_of(email: str) -> Any:
    """The callers of an engine whose console passes on this person's token, already checked (console.feature's)."""
    return SimpleNamespace(at_console=lambda bearer: SimpleNamespace(name=email, groups=("convergence",)))


def _client(world: World, freezes: Any) -> Any:
    from fastapi.testclient import TestClient

    from convergence.approvals import Approvals
    from convergence.clones import Clones
    from convergence.config import settings
    from convergence.journals import Journals
    from convergence.page import create_app
    engine = Engine(settings({"CONVERGENCE_WORK": str(world.tmp)}), Clones(world.tmp), lambda: "t", None,
                    base_env={})
    return TestClient(create_app(engine, Journals(world.storage), Approvals(engine, Ledger(world.storage),
                                 log=lambda line: None), console_of("owner@example.eu"), site=SITE,
                                 key=KEY, freezes=freezes, releases=world.releases), follow_redirects=False)


def _token(*parts: str) -> str:
    import hashlib
    import hmac
    return hmac.new(KEY, "\n".join(parts).encode(), hashlib.sha256).hexdigest()


def _headers(world: World) -> dict[str, str]:
    return {"x-forwarded-email": "owner@example.eu", "x-forwarded-groups": "convergence", "origin": SITE} \
        if getattr(world, "signed_in", False) else {}


@given("I am signed in with the role convergence")
def signed_in(world: World) -> None:
    world.signed_in = True


@given("an engine without freezes, and I am signed in with the role convergence")
def no_freezes(world: World) -> None:
    world.signed_in, world.no_freezes = True, True


def _client_of(world: World) -> Any:
    if not hasattr(world, "client"):
        world.client = _client(world, None if getattr(world, "no_freezes", False) else world.freezes)
    return world.client


@when("I open /freezes")
def open_page(world: World) -> None:
    world.answer = _client_of(world).get("/freezes", headers=_headers(world))


@when("I open /freezes as JSON")
def open_json(world: World) -> None:
    world.answer = _client_of(world).get("/freezes", headers={**_headers(world), "accept": "application/json"})


@then(parsers.parse('the page offers "{label}"'))
def offers(world: World, label: str) -> None:
    assert f"<button>{label}</button>" in world.answer.text, world.answer.text


@then(parsers.parse('the page says "{text}"'))
def page_says(world: World, text: str) -> None:
    assert text in world.answer.text, world.answer.text


@when(parsers.parse('I press Freeze with {minutes:d} minutes because "{reason}"'))
def press_freeze(world: World, minutes: int, reason: str) -> None:
    world.answer = _client_of(world).post("/freezes", headers=_headers(world), data={
        "repository": AUTH, "minutes": str(minutes), "reason": reason,
        "token": _token("freeze", "owner@example.eu", AUTH)})


@when(parsers.parse('I press Unfreeze of "{freeze_id}"'))
def press_unfreeze(world: World, freeze_id: str) -> None:
    world.answer = _client_of(world).post(f"/freezes/{freeze_id}/unfreeze", headers=_headers(world),
                                          data={"token": _token("unfreeze", "owner@example.eu", freeze_id)})


@when(parsers.parse("I post {form} to {path}"))
def post_form(world: World, form: str, path: str) -> None:
    from urllib.parse import parse_qsl
    data = dict(parse_qsl(form, keep_blank_values=True))
    if data.get("token") == "good":
        kind = {"/freezes": "freeze", "/freezes/windows": "window"}.get(path) or path.rsplit("/", 1)[1]
        data["token"] = _token(kind, "owner@example.eu", data.get("repository") or path.split("/")[2])
    world.answer = _client_of(world).post(path, headers=_headers(world), data=data)


@then(parsers.parse("the answer is {status:d}"))
def answer_is(world: World, status: int) -> None:
    assert world.answer.status_code == status, (world.answer.status_code, world.answer.text)


@then(parsers.parse('the answer says "{text}"'))
def answer_says(world: World, text: str) -> None:
    assert text in world.answer.text, world.answer.text


@then(parsers.parse('the JSON\'s current freeze is none, and the ended one is "{state}"'))
def json_view(world: World, state: str) -> None:
    view = world.answer.json()
    assert view["current"] is None and view["ended"][0]["state"] == state, view
    assert view["declared"][AUTH]["max_minutes"] == 30


@then(parsers.parse('the page has a clock to "{until}", runs /static/freezes.js, and refreshes every {seconds:d} s '
                    'without script'))
def page_follows(world: World, until: str, seconds: int) -> None:
    text = world.answer.text
    assert f'<p id="freeze-clock" data-until="{until}" data-every="{seconds}"></p>' in text, text
    assert text.endswith('<script src="/static/freezes.js"></script></html>'), text
    assert f'<noscript><meta http-equiv="refresh" content="{seconds}"></noscript>' in text, text


@then("the page's policy lets it run its own script and read this site")
def page_policy(world: World) -> None:
    policy = world.answer.headers["content-security-policy"]
    assert "script-src 'self'" in policy and "connect-src 'self'" in policy, policy


@then("the page has no clock and runs no script")
def page_still(world: World) -> None:
    text = world.answer.text
    assert "freeze-clock" not in text and "<script" not in text and "refresh" not in text, text
    assert "script-src" not in world.answer.headers["content-security-policy"]


# --- Admin windows

@given(parsers.parse('release-state declares an admin tunnel "{tunnel}" of Sustenaut/auth'))
def declared_tunnel(world: World, tunnel: str) -> None:
    world.declare(admin=True, tunnel=tunnel)


@given(parsers.parse('release-state declares an admin tunnel "{tunnel}" of Sustenaut/auth, with admin "{admin}"'))
def declared_bad_admin(world: World, tunnel: str, admin: str) -> None:
    world.declare(admin=admin, tunnel=tunnel)


@when(parsers.parse('{by} opens an admin window of {repository} for {minutes:d} minutes because "{reason}"'))
def open_window(world: World, by: str, repository: str, minutes: int, reason: str) -> None:
    try:
        world.freezes.open_window(repository, minutes, reason, by)
    except Refused as e:
        world.refused = str(e)


@when(parsers.parse("{by} opens an admin window of Sustenaut/auth for {minutes:d} minutes, and the engine stops "
                    "while its Job runs"))
def open_then_stop(world: World, by: str, minutes: int) -> None:
    world.kube.stop_after_create = True
    world.freezes.use_threads = False
    with pytest.raises(Stopped):
        world.freezes.open_window(AUTH, minutes, "fix a client", by)


@when(parsers.parse('{by} closes the admin window "{window_id}", and the engine stops while its Job runs'))
def close_then_stop(world: World, by: str, window_id: str) -> None:
    world.kube.stop_after_create = True
    world.freezes.use_threads = False
    with pytest.raises(Stopped):
        world.freezes.close_window(window_id, by)


@when(parsers.parse('{by} closes the admin window "{window_id}"'))
def close_window(world: World, by: str, window_id: str) -> None:
    try:
        world.freezes.close_window(window_id, by)
    except Refused as e:
        world.refused = str(e)
    world.freezes.wait()


@given("the cluster refuses to make Jobs")
def refuse_create(world: World) -> None:
    world.kube.refuse_create = True


@given("the cluster refuses to read Services")
def refuse_services(world: World) -> None:
    world.kube.refuse_services = True


@given(parsers.parse('the Service "{name}" in "{namespace}" selects {selector}'))
def service_selects(world: World, name: str, namespace: str, selector: str) -> None:
    world.kube.services[(namespace, name)] = {"spec": {"selector": json.loads(selector)}}


@given(parsers.parse('the Service "{name}" in "{namespace}" is missing'))
def service_missing(world: World, name: str, namespace: str) -> None:
    world.kube.services.pop((namespace, name), None)


def _fulfil_job(world: World, namespace: str, automatic: bool) -> dict[str, Any]:
    from convergence.jobs import JobExecutor

    class Made(Exception):
        pass

    class Kube:
        def create(self, manifest: dict[str, Any]) -> dict[str, Any]:
            raise Made(manifest)

    engine = SimpleNamespace(freezes=world.freezes, walking=lambda repository: None,
                             job_place=lambda repository, unit: (namespace, "abc"), fulfil_token=None,
                             walk_secrets=lambda repository: {})
    runs = SimpleNamespace(engine=engine, approvals=SimpleNamespace(lock_seconds=1.0))
    run = SimpleNamespace(id="r1", repository=AUTH, unit="auth", operation={"automatic": automatic,
                                                                            "account": "auth-check"},
                          approver="" if automatic else "owner@example.eu", commit="",
                          image="ghcr.io/sustenaut/convergence-executor:1")
    executor = JobExecutor(runs, Kube(), engine_url=SITE, deadline_seconds=600)
    with pytest.raises(Made) as made:
        executor._make(run)
    return made.value.args[0]


@when("the executor makes the Jobs of a person's Fulfil and an automatic run in \"auth\", and a person's Fulfil "
      "in \"notifier\"")
def executor_makes(world: World) -> None:
    world.fulfils = {("person", "auth"): _fulfil_job(world, "auth", False),
                     ("automatic", "auth"): _fulfil_job(world, "auth", True),
                     ("person", "notifier"): _fulfil_job(world, "notifier", False)}


def _pod_labels(world: World, who: str, namespace: str) -> dict[str, str]:
    return world.fulfils[(who, namespace)]["spec"]["template"]["metadata"]["labels"]


@then(parsers.parse('the person\'s Fulfil Job in "{namespace}" carries the admin label'))
def fulfil_admitted(world: World, namespace: str) -> None:
    labels = _pod_labels(world, "person", namespace)
    assert labels.get("sustenaut/role") == "admin", labels
    assert "sustenaut/role" not in world.fulfils[("person", namespace)]["metadata"]["labels"]


@then(parsers.parse('the automatic run\'s Job in "{namespace}" does not'))
def automatic_not_admitted(world: World, namespace: str) -> None:
    assert "sustenaut/role" not in _pod_labels(world, "automatic", namespace)


@then(parsers.parse('the person\'s Fulfil Job in "{namespace}" does not'))
def other_not_admitted(world: World, namespace: str) -> None:
    assert "sustenaut/role" not in _pod_labels(world, "person", namespace)


@when(parsers.parse('I press Open an admin window with {minutes:d} minutes because "{reason}"'))
def press_open(world: World, minutes: int, reason: str) -> None:
    world.answer = _client_of(world).post("/freezes/windows", headers=_headers(world), data={
        "repository": AUTH, "minutes": str(minutes), "reason": reason,
        "token": _token("window", "owner@example.eu", AUTH)})
    world.freezes.wait()


@when(parsers.parse('I press Close of "{window_id}"'))
def press_close(world: World, window_id: str) -> None:
    world.answer = _client_of(world).post(f"/freezes/{window_id}/close", headers=_headers(world),
                                          data={"token": _token("close", "owner@example.eu", window_id)})
    world.freezes.wait()


# --- A Job watched as it goes, and /operations

PODS = {"is waiting for its image": {"phase": "Pending", "containerStatuses": [
            {"state": {"waiting": {"reason": "ContainerCreating"}}}]},
        "cannot pull its image": {"phase": "Pending", "containerStatuses": [
            {"state": {"waiting": {"reason": "ImagePullBackOff", "message": "not found"}}}]},
        "runs": {"phase": "Running", "containerStatuses": [{"state": {"running": {}}}]}}


@given(parsers.parse("the Job's pod {how}"))
@when(parsers.parse("the Job's pod {how}"))
def pod_is(world: World, how: str) -> None:
    world.kube.pod = PODS[how]


@when(parsers.parse('the Job has printed "{line}"'))
def printed(world: World, line: str) -> None:
    world.kube.printing = line + "\n"


@given("the cluster refuses to read pods")
def refuse_pods(world: World) -> None:
    world.kube.refuse_pods = True


@then(parsers.parse('the log says once, however often it looked, that the pod of "{job}" was not read'))
def said_once(world: World, job: str) -> None:
    _soon(lambda: world.kube.looked > 2, True)
    assert len([line for line in world.lines if f"Job {job}'s pod not read" in line]) == 1, world.lines


@given(parsers.parse('the Job\'s controller says "{message}"'))
def controller_says(world: World, message: str) -> None:
    world.kube.said = [{"reason": "FailedCreate", "message": message}]


def _operations(world: World) -> list[dict[str, Any]]:
    return _client_of(world).get("/operations", headers=_headers(world)).json()["operations"]


def _soon(read: Any, wanted: Any) -> None:
    """The Job is followed in the engine's own thread: what it saw shows within a moment."""
    end = time.monotonic() + 5
    while (found := read()) != wanted:
        assert time.monotonic() < end, found
        time.sleep(0.005)


@then(parsers.parse('the operation is "{state}" at "{step}"'))
def operation_at(world: World, state: str, step: str) -> None:
    _soon(lambda: [_operations(world)[0][k] for k in ("state", "step")], [state, step])


@then("no two of the operation's steps have the same name")
def operation_step_names(world: World) -> None:
    names = [s["name"] for s in _operations(world)[0]["steps"]]
    assert len(names) == len(set(names)), names


@then(parsers.parse('the operation\'s steps are "{said}"'))
def operation_steps(world: World, said: str) -> None:
    world.freezes.wait(0.05)
    assert ", ".join(f"{s['name']} {s['state']}" for s in _operations(world)[0]["steps"]) == said


@then(parsers.parse('the operation\'s "{field}" is {value}'))
def operation_field(world: World, field: str, value: str) -> None:
    assert _operations(world)[0][field] == json.loads(value), _operations(world)[0]


@then(parsers.parse('the operation\'s step "{name}" says "{said}"'))
def operation_step_says(world: World, name: str, said: str) -> None:
    found = {s["name"]: s.get("said", "") for s in _operations(world)[0]["steps"]}
    assert said in found[name], found


@when("I read /operations")
def read_operations(world: World) -> None:
    world.answer = _client_of(world).get("/operations", headers=_headers(world))


@then("it lists no operation")
def no_operation(world: World) -> None:
    assert world.answer.json() == {"format": "operations/1", "operations": []}


@then("asked again with its ETag, the engine says nothing changed; once it did, it answers whole")
def etag(world: World) -> None:
    client, headers = _client_of(world), _headers(world)
    first = client.get("/operations", headers=headers)
    assert first.json()["format"] == "operations/1"
    again = client.get("/operations", headers={**headers, "if-none-match": first.headers["etag"]})
    assert (again.status_code, again.content) == (304, b"")
    world.kube.ends["close-f1-1"] = ("Complete", "verdict: closed")
    world.freezes.close_window("f1", "owner@example.eu")
    world.freezes.wait()
    changed = client.get("/operations", headers={**headers, "if-none-match": first.headers["etag"]})
    assert changed.status_code == 200 and changed.json()["operations"][0]["state"] == "done"


# --- The console's Maintenance area

def _at_console(world: World, method: str, path: str, **sent: Any) -> None:
    world.answer = _client_of(world).request(method, f"/console/maintenance/{path}", **sent)


@when("the console asks for the freezes")
def console_asks(world: World) -> None:
    world.freezes.wait()
    _at_console(world, "GET", "freezes")


@when(parsers.re(r'the console (?P<what>freezes|opens an admin window) for (?P<minutes>\d+) minutes because "(?P<reason>.*)"'))
def console_starts(world: World, what: str, minutes: str, reason: str) -> None:
    _at_console(world, "POST", "freezes" if what == "freezes" else "windows",
                json={"repository": AUTH, "minutes": int(minutes), "reason": reason})
    world.freezes.wait()


@when(parsers.re(r'the console sends (?P<verb>close|unfreeze) of the (?P<kind>window|freeze) "(?P<id_>.*)"'))
def console_ends(world: World, verb: str, kind: str, id_: str) -> None:
    _at_console(world, "POST", f"{kind}s/{id_}/{verb}", json={})
    world.freezes.wait()


@when(parsers.re(r'the console (?P<what>freezes|opens an admin window), and its Job "(?P<name>.*)" is running'))
def console_starts_slowly(world: World, what: str, name: str) -> None:
    _at_console(world, "POST", "freezes" if what == "freezes" else "windows",
                json={"repository": AUTH, "minutes": 15 if what == "freezes" else 10, "reason": "fix a client"})
    _until(lambda: any(m["metadata"]["name"] == name for m in world.kube.made))


def _until(true: Callable[[], bool]) -> None:
    for _ in range(2000):
        if true():
            return
        time.sleep(0.002)
    raise AssertionError("it did not happen within 4 seconds")


@when(parsers.re(r'the console sends cancel of the (?P<kind>window|freeze) "(?P<id_>[^"]*)"'))
def console_cancels(world: World, kind: str, id_: str) -> None:
    _at_console(world, "POST", f"{kind}s/{id_}/cancel", json={})


@when(parsers.parse('the console sends cancel of the freeze "{id_}", once it is frozen'))
def console_cancels_frozen(world: World, id_: str) -> None:
    _until(lambda: world.freezes.current["state"] == "frozen")
    console_cancels(world, "freeze", id_)


@when("the engine stops before it makes the window's Job, and the window is cancelled")
def stop_before_create(world: World) -> None:
    def stopped(namespace: str, name: str) -> None:
        raise Stopped

    world.freezes.use_threads = False
    world.kube.job = stopped
    with pytest.raises(Stopped):
        world.freezes.open_window(AUTH, 10, "fix a client", "owner@example.eu")
    del world.kube.job
    world.freezes.cancel("window", "f1", "owner@example.eu")


@then(parsers.parse('the Job "{name}" is not made'))
def not_made(world: World, name: str) -> None:
    assert name not in [m["metadata"]["name"] for m in world.kube.made]


@then("the window was never open")
def never_open(world: World) -> None:
    assert not [line for line in world.lines if "open until" in line], world.lines


@then("the workflow is on")
def workflow_on(world: World) -> None:
    assert world.github.states["auth.yml"] == "active"


@then(parsers.parse('at the console "{title}" is "{state}", its step begins "{step}", and it can\'t be cancelled again'))
def console_cancelling(world: World, title: str, state: str, step: str) -> None:
    c = world.answer.json()["current"]
    assert (c["title"], c["state"], c["cancel"], c["end"]) == (title, state, False, ""), c
    assert c["step"].startswith(step), c


@then(parsers.parse('nothing is current at the console, and "{title}" was cancelled'))
def console_cancelled(world: World, title: str) -> None:
    seen = world.answer.json()
    assert seen["current"] is None
    assert [(c["title"], c["state"], c["step"], c["cancel"]) for c in seen["ended"]] == [(title, "stopped", "Cancelled", False)]


@when(parsers.parse("the console posts {asked} to {path}"))
def console_posts(world: World, asked: str, path: str) -> None:
    _at_console(world, "POST", path, content="x" * 20000 if asked == "far too much text" else asked)


@then(parsers.parse('the console may freeze "{what}" for up to {most:d} minutes, or open its admin window'))
def console_declared(world: World, what: str, most: int) -> None:
    (one,) = world.answer.json()["declared"]
    assert (one["repository"], one["what"], one["max_minutes"], one["window"]) == (AUTH, what, most, True)


@given(parsers.parse('a release "{id_}" is being cut'))
def being_cut(world: World, id_: str) -> None:
    world.releases.releases[id_] = SimpleNamespace(id=id_, state="cutting", wave="", at=0.0)


@then("nothing holds a deploy at the console")
def console_free(world: World) -> None:
    assert world.answer.json()["holds"] == []


@then(parsers.parse('at the console a deploy is held by the release "{id_}", "{state}"'))
def console_held(world: World, id_: str, state: str) -> None:
    assert world.answer.json()["holds"] == [
        {"kind": "release", "id": id_, "state": state, "since": "1970-01-01T00:00:00Z"}]


@then("nothing is current at the console")
def console_idle(world: World) -> None:
    assert world.answer.json()["current"] is None


@then(parsers.parse('nothing is current at the console, and "{title}" ended'))
def console_ended(world: World, title: str) -> None:
    seen = world.answer.json()
    assert seen["current"] is None and [(c["title"], c["state"], c["end"]) for c in seen["ended"]] == [(title, "done", "")]


@then(parsers.parse('at the console "{title}" is "{state}" at "{step}", and "{end}" ends it'))
def console_current(world: World, title: str, state: str, step: str, end: str) -> None:
    c = world.answer.json()["current"]
    assert (c["title"], c["state"], c["step"], c["end"], c["ref"]) == (title, state, step, end, "f1")


@then(parsers.parse('at the console it is by "{by}" because "{reason}", and its steps end with "{step}"'))
def console_whose(world: World, by: str, reason: str, step: str) -> None:
    c = world.answer.json()["current"]
    assert (c["by"], c["reason"], c["steps"][-1]["name"]) == (by, reason, step)
