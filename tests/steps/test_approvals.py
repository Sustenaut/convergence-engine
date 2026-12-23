"""Requests a person approves first: who may ask, the plan and its hash, the decisions,
the journal of every change, and the pages."""

from __future__ import annotations

import base64
import json
import re
import time
from html import unescape
from pathlib import Path

from fastapi.testclient import TestClient
from pytest_bdd import given, parsers, scenarios, then, when

from convergence.approvals import Approvals, Ask, Ledger
from convergence.callers import (
    GitHubOIDC,
    Requester,
    TeamRealm,
    jwks_from,
    team_jwks_from,
)
from convergence.clones import Ran
from convergence.journals import Journals
from convergence.page import create_app

from .fakes import Storage, journal
from .world import REPOSITORY, SA_TOKEN, SITE, WHO, World, answered, cluster_token, person

scenarios("approvals.feature")


def _states(found: str) -> dict[str, str]:
    return dict(re.findall(r'"([^"]+)" (\w+)', found))


@given(parsers.re(r"the engine has walked Sustenaut/notifier and found (?!.* graded )(?P<found>.+)"), target_fixture="world")
def walked(ctx, tmp_path: Path, found: str) -> World:
    w = World(tmp_path, needs=_states(found))
    w.ctx = ctx
    w.engine.round()
    w.held = False
    w.bearer = ""
    return w


# --- Asking


def _post(world: World, bearer: str, body, raw: bytes | None = None):
    headers = {"Authorization": f"Bearer {bearer}"} if bearer else {}
    world.answer = answered(world.ctx, world.client.post(
        "/requests", content=raw if raw is not None else json.dumps(body),
        headers={**headers, "Content-Type": "application/json"}))
    if world.answer.status_code == 201:
        world.ask = world.approvals.asks[world.answer.json()["id"]]
        world.bearer = bearer
    return world.answer


def _hold(world: World) -> None:
    """Hold the service's walk lock, so a request's plan walk waits for the scenario."""
    if not world.held:
        world.engine.walking(REPOSITORY).acquire()
        world.held = True


def _release(world: World) -> None:
    if world.held:
        world.engine.walking(REPOSITORY).release()
        world.held = False
    world.wait()


@when(parsers.re(r'a GitHub run asks for a gate with the plan "(?P<text>.*)"'))
def run_asks_gate(world: World, text: str) -> None:
    _post(world, world.token(), {"kind": "gate", "plan": text})


@given(parsers.re(r'a GitHub run asked for a gate with the plan "(?P<text>.*)"'))
def run_asked_gate(world: World, text: str) -> None:
    assert _post(world, world.token(), {"kind": "gate", "plan": text}).status_code == 201
    world.gate = world.ask


@when(parsers.re(r'a GitHub run asks for a fulfil of the unit "(?P<unit>[^"]+)"'))
def run_asks_fulfil(world: World, unit: str) -> None:
    _hold(world)
    assert _post(world, world.token(), {"kind": "fulfil", "unit": unit}).status_code == 201


@when(parsers.re(r'a GitHub run asks for a check of the unit "(?P<unit>[^"]+)"'))
def run_asks_check(world: World, unit: str) -> None:
    _hold(world)
    assert _post(world, world.token(), {"kind": "check", "unit": unit}).status_code == 201


@given("the engine without a write token has walked Sustenaut/notifier", target_fixture="world")
def walked_no_write(ctx, tmp_path: Path) -> World:
    w = World(tmp_path, fulfil=False)
    w.ctx = ctx
    w.engine.round()
    w.held, w.bearer = False, ""
    return w


@given(parsers.re(r'a GitHub run asked for a fulfil of the unit "(?P<unit>[^"]+)"'))
def run_asked_fulfil(world: World, unit: str) -> None:
    run_asks_fulfil(world, unit)
    world.fulfil = world.ask


@given("the request's plan has been walked")
@when("the request's plan has been walked")
def plan_walked(world: World) -> None:
    _release(world)


def _token_for(world: World, which: str) -> str:
    keys, now = world.keys, world.now
    if which == "a token signed by another key":
        return keys.mint(keys.claims(now), key=keys.other_key())
    if which == "a token of an unknown key":
        return keys.mint(keys.claims(now), kid="another-key")
    if which == "a token with another algorithm":
        head = base64.urlsafe_b64encode(b'{"alg":"HS256"}').rstrip(b"=").decode()
        body = base64.urlsafe_b64encode(json.dumps(keys.claims(now)).encode()).rstrip(b"=").decode()
        return f"{head}.{body}.c2ln"
    if which == "a token in two parts":
        return world.token().rsplit(".", 1)[0]
    changed = {"a token for another audience": {"aud": "https://elsewhere.example"},
               "a token of another owner": {"repository_owner": "Other", "repository": "Other/x"},
               "a token of another's repository": {"repository": "Other/x"},
               "a token from another branch": {"ref": "refs/heads/feature"},
               "an expired token": {"exp": int(now) - 3600},
               "a token of another issuer": {"iss": "https://elsewhere.example"},
               "a token not yet valid": {"nbf": int(now) + 3600}}
    if which in changed:
        return world.token(**changed[which])
    return {"a token that is not a JWT": "not-a-jwt", "no token": ""}[which]


@when(parsers.re(r"a GitHub run asks for a gate with (?P<which>(?:a|an|no) [^\"]+)"))
def run_asks_with(world: World, which: str) -> None:
    _post(world, _token_for(world, which), {"kind": "gate", "plan": "x"})


@then(parsers.re(r'the answer is (?P<status>\d+) and the request is "(?P<state>[^"]+)"'), converters={"status": int})
def answer_and_state(world: World, status: int, state: str) -> None:
    assert world.answer.status_code == status, world.answer.text
    assert world.answer.json()["state"] == state
    assert world.answer.headers["Cache-Control"] == "private, no-store"


@then("the request records the run's repository, sha, workflow and run")
def records_the_run(world: World) -> None:
    r = world.ask.requester
    assert (r.kind, r.repository, r.repository_id, r.sha, r.run_id, r.actor) == \
        ("github", REPOSITORY, "4242", "0123456789abcdef0123", "777", "schryer")
    assert r.workflow_ref.endswith("go-live.yml@refs/heads/main")
    assert world.ask.run_url == f"https://github.com/{REPOSITORY}/actions/runs/777"
    (event,) = world.storage.events()
    assert event["run_url"] == world.ask.run_url and event["sha"] == r.sha and event["repository"] == REPOSITORY


@then(parsers.re(r"the journal holds (?P<count>\d+) events?(?:, (?P<states>.*))?"), converters={"count": int})
def journal_holds(world: World, count: int, states: str | None) -> None:
    events = world.storage.events()
    assert len(events) == count
    if states:
        assert [e["state"] for e in events] == re.findall(r'"([^"]+)"', states)
    assert all(e["schema"] == "convergence-approval/1" for e in events)


@then("no request is stored and the journal holds 0 events")
def nothing_stored(world: World) -> None:
    assert world.approvals.asks == {} and world.storage.events() == []


@when("a GitHub run asks for a gate twice, then with a key GitHub has just published")
def keys_twice(world: World) -> None:
    for _ in range(2):
        assert _post(world, world.token(), {"kind": "gate", "plan": "x"}).status_code == 201
    from .world import Keys
    newer = Keys("newer-key")
    world.keys.jwks = {"keys": [*world.keys.jwks["keys"], *newer.jwks["keys"],
                                {"kty": "EC", "kid": "ignored"}]}
    world.now += 120
    assert _post(world, newer.mint(newer.claims(world.now)), {"kind": "gate", "plan": "x"}).status_code == 201


@then(parsers.parse("GitHub's keys were fetched {count:d} times"))
def keys_fetched(world: World, count: int) -> None:
    assert world.keys.fetched == count


@given("GitHub's keys cannot be fetched")
def keys_down(world: World) -> None:
    def down():
        raise OSError("no route")
    world.callers.github.keys.fetch = down


class KeysCaller:
    """The engine's Caller, as GitHub's keys come through it: what it was asked, and its answer."""

    def __init__(self, world: World, ok: bool, team: bool = False) -> None:
        self.world, self.ok, self.asked, self.team = world, ok, [], team

    def call(self, plugin, operation, request):
        self.asked.append(f"{plugin} {operation} {request.url}")
        caller = self

        class Answer:
            status = 200 if caller.ok else 503
            ok = caller.ok

            def json(self):
                return (caller.world.team_keys if caller.team else caller.world.keys).jwks
        return Answer()


@given("GitHub's keys come through the engine's caller")
def keys_caller(world: World) -> None:
    world.keys_caller = KeysCaller(world, True)


@given("GitHub's keys come through the engine's caller, which is refused")
def keys_caller_refused(world: World) -> None:
    world.keys_caller = KeysCaller(world, False)


@when(parsers.re(r'a GitHub run\'s token(?: of the issuer "(?P<issuer>[^"]+)")? is verified'))
def token_verified(ctx, world: World, issuer: str | None) -> None:
    oidc = GitHubOIDC(jwks_from(world.keys_caller), SITE, ("Sustenaut",), clock=lambda: world.now)
    token = world.token(iss=issuer) if issuer else world.token()
    ctx.attempt(lambda: oidc.verify(token))


@then(parsers.parse('the caller was asked once, for "{what}"'))
def caller_asked(world: World, what: str) -> None:
    assert world.keys_caller.asked == [what]


@then(parsers.parse('the refusal\'s "{key}" is "{wanted}"'))
def refusal_key(ctx, key: str, wanted: str) -> None:
    assert ctx.refused is not None, "it was not refused"
    assert str(getattr(ctx.refused.error, key)) == wanted, ctx.refused.error.__dict__


BODIES = {"a request of another kind": {"kind": "deploy"},
          "a gate without a plan": {"kind": "gate"},
          "a gate whose plan is over 8 KB": {"kind": "gate", "plan": "x" * 8193},
          "a fulfil of another repository": {"kind": "fulfil", "repository": "Sustenaut/other", "unit": "notifier"},
          "a fulfil of a unit not there": {"kind": "fulfil", "unit": "x"},
          "a check of another repository": {"kind": "check", "repository": "Sustenaut/other", "unit": "notifier"},
          "a gate whose group is not a name": {"kind": "gate", "plan": "x", "group": "docs reviewers"},
          "a gate for longer than a week": {"kind": "gate", "plan": "x", "hours": 169},
          "a gate whose hours are not a number": {"kind": "gate", "plan": "x", "hours": "168"},
          "a fulfil for a group": {"kind": "fulfil", "unit": "notifier", "group": "docs-reviewers"}}
RAW = {"a body that is not JSON": b"nope", "a body over 16 KB": json.dumps({"plan": "x" * 17000}).encode()}


@when(parsers.parse("a GitHub run posts {body}"))
def run_posts(world: World, body: str) -> None:
    _post(world, world.token(), BODIES.get(body), RAW.get(body))


ACCOUNTS = {"the ServiceAccount integrations:app": SA_TOKEN,
            "the ServiceAccount notifier:app": cluster_token("system:serviceaccount:notifier:app"),
            "a token the cluster does not know": cluster_token("system:serviceaccount:gone:app"),
            "a token of a user, not a ServiceAccount": cluster_token("someone"),
            "a token while the cluster is down": SA_TOKEN}


@when(parsers.re(r'the ServiceAccount integrations:app asks for a gate with the plan "(?P<text>.*)"'))
def account_asks_gate(world: World, text: str) -> None:
    _post(world, SA_TOKEN, {"kind": "gate", "plan": text})


@given(parsers.re(r'the ServiceAccount integrations:app asked for a gate with the plan "(?P<text>.*)"'))
def account_asked_gate(world: World, text: str) -> None:
    assert _post(world, SA_TOKEN, {"kind": "gate", "plan": text, "unit": "approvals"}).status_code == 201


@when(parsers.re(r"(?P<account>.+) asks for (?P<kind>a fulfil|a gate)"))
def account_asks(world: World, account: str, kind: str) -> None:
    world.cluster.down = account.endswith("is down")
    _post(world, ACCOUNTS[account], {"kind": "fulfil", "unit": "notifier"} if kind == "a fulfil"
          else {"kind": "gate", "plan": "x"})


@then("the cluster was asked to review the token for this site's audience")
def cluster_asked(world: World) -> None:
    assert world.cluster.asked[-1]["spec"] == {"token": SA_TOKEN, "audiences": [SITE]}
    assert world.ask.requester == Requester("kubernetes", "integrations:app")


@given("the engine has no TokenReview")
def no_cluster(world: World) -> None:
    world.callers.cluster = None


@given("the engine takes no callers")
def no_callers(world: World) -> None:
    world.client = TestClient(create_app(world.engine, Journals(world.storage), world.approvals, None, site=SITE))


# --- Polling


def _poll(world: World, bearer: str, id_: str | None = None) -> None:
    world.answer = answered(world.ctx, world.client.get(f"/requests/{id_ or world.ask.id}",
                                                        headers={"Authorization": f"Bearer {bearer}"}))


@then(parsers.re(r'the run\'s poll says "(?P<state>[^"]+)"(?: with (?P<found>.*))?'))
def run_poll(world: World, state: str, found: str | None) -> None:
    _poll(world, world.token())
    answer = world.answer.json()
    assert world.answer.status_code == 200 and answer["state"] == state
    assert answer["url"] == f"{SITE}/approvals/{world.ask.id}"
    if found:
        assert {n["need"]: n["state"] for n in answer["result"]["needs"]} == _states(found)


@when("another run of the repository polls it")
def other_run_polls(world: World) -> None:
    _poll(world, world.token(run_id="778"))


@when("the ServiceAccount integrations:app polls it")
def account_polls(world: World) -> None:
    _poll(world, SA_TOKEN)


@when("the run polls a request that is not there")
def poll_missing(world: World) -> None:
    _poll(world, world.token(), "not-there")


@then("nothing was walked for it")
def nothing_walked(world: World) -> None:
    assert world.runner.walked("--unit") == []


# --- Pages and decisions


def _page(world: World, headers: dict | None = None, id_: str | None = None):
    world.answer = answered(world.ctx, world.client.get(f"/approvals/{id_ or world.ask.id}",
                                                        headers=headers or person()))
    return world.answer


def _form(world: World) -> dict[str, str]:
    page = _page(world).text
    return dict(re.findall(r'name="(token|plan)" value="([^"]+)"', page))


def _decide(world: World, decision: str, headers: dict | None = None, form: dict | None = None,
            id_: str | None = None) -> None:
    data = {**(form if form is not None else _form(world)), "decision": decision}
    world.answer = answered(world.ctx, world.client.post(f"/approvals/{id_ or world.ask.id}", data=data,
                                                         headers=headers or person(), follow_redirects=False))
    world.wait()


@when("the person opens the request's page")
def open_page(world: World) -> None:
    _page(world)


@when("a person without the role opens the request's page")
def open_page_no_role(world: World) -> None:
    _page(world, person(role=False))


@then("the page shows the plan escaped and the buttons")
def plan_escaped(world: World) -> None:
    text = world.answer.text
    assert "<pre>&lt;b&gt;Deploy&lt;/b&gt; notifier</pre>" in text and "<b>Deploy" not in text
    assert "Approve</button>" in text and "Decline</button>" in text
    assert f"Plan sha256 <code>{world.ask.plan_sha256}</code>" in text


@then(parsers.parse('Approve and Decline are shown disabled, saying "{why}"'))
def decide_disabled(world: World, why: str) -> None:
    text = world.answer.text
    assert world.answer.status_code == 200 and 'name="decision"' not in text
    assert re.search(r'<button type="button" disabled title="[^"]*" aria-describedby="why-approve">Approve</button>', text)
    assert re.search(r'class=quiet disabled title="[^"]*" aria-describedby="why-approve">Decline</button>', text)
    assert why in unescape(re.search(r'id="why-approve">([^<]*)<', text).group(1))
    _release(world)


@when("the plan has been walked and the person declined it")
def walked_and_declined(world: World) -> None:
    _release(world)
    assert world.approvals.decide(world.ask.id, WHO, False) == ""
    _page(world)


@then("the page reloads itself")
def page_reloads(world: World) -> None:
    assert world.answer.headers["Refresh"] == "5"


@when("the person approves it")
def approves(world: World) -> None:
    _decide(world, "approve")


@when("the person approves it and the walk makes it ready")
def approves_ready(world: World) -> None:
    world.runner.fulfil_prints(REPOSITORY, journal(states={"k8s.secret:s": "ready"}), stderr="k8s.secret:s: made\n")
    _decide(world, "approve")


@when("the person approves it and the Fulfil walk fails")
def approves_fails(world: World) -> None:
    world.runner.fulfils[REPOSITORY] = Ran(2, "", "pubdeploy: no\n")
    _decide(world, "approve")


@when("the person approves it and the clone fails before the Fulfil")
def approves_clone_fails(world: World) -> None:
    world.runner.failing[REPOSITORY] = "gone"
    _decide(world, "approve")


@when("the person approves it while a walk of the service keeps running")
def approves_while_running(world: World) -> None:
    form = _form(world)
    world.approvals.lock_seconds = 0.2
    _hold(world)
    _decide(world, "approve", form=form)
    _release(world)


@when("the person declines it")
def declines(world: World) -> None:
    _decide(world, "decline")


@given("the person declined the fulfil")
def declined_fulfil(world: World) -> None:
    assert world.approvals.decide(world.fulfil.id, WHO, False) == ""


@when("the need drifts before the person approves it")
def drifts(world: World) -> None:
    world.runner.walk_prints(REPOSITORY, journal(states={"k8s.secret:s": "drift"}), code=1)
    _decide(world, "approve")


@then(parsers.re(r'the request is "(?P<state>[^"]+)" with a plan of (?P<found>.*)'))
def awaiting_with_plan(world: World, state: str, found: str) -> None:
    assert world.ask.state == state
    assert {n["need"]: n["state"] for n in world.ask.plan} == _states(found)
    (need,) = world.ask.plan
    assert need == {"need": "k8s.secret:s", "name": "s", "type": "k8s.secret", "state": "missing", "grade": "auto",
                    "change": "the fulfil makes it: k8s.secret:s is missing"}


@then(parsers.parse('the plan walk ran "check --unit notifier" as the run\'s repository'))
def plan_walk_ran(world: World) -> None:
    ((argv, _, env),) = [c for c in world.runner.calls if c[0][0] != "git" and "--unit" in c[0]]
    assert argv[:4] == ["./pubdeploy", "check", "--unit", "notifier"]
    assert env["PUBRULES_WALK_BY"] == REPOSITORY and env["GH_TOKEN"] == "ghs_read"


@then(parsers.re(r'the request ends "(?P<state>[^"]+)" with (?P<found>.*)'))
def ends_with(world: World, state: str, found: str) -> None:
    assert world.ask.state == state, world.ask.error
    assert {n["need"]: n["state"] for n in world.ask.needs} == _states(found)


@then(parsers.re(r'the request ends "(?P<state>[^"]+)", saying "(?P<text>[^"]+)"'))
def ends_saying(world: World, state: str, text: str) -> None:
    world.wait()
    assert world.ask.state == state and text in world.ask.error, (world.ask.state, world.ask.error)


@then(parsers.re(r'the request ends "(?P<state>[^"]+)"'))
def ends(world: World, state: str) -> None:
    assert world.ask.state == state, world.ask.error


@then('the request ends "done" without an approval')
def done_without_approval(world: World) -> None:
    assert world.ask.state == "done" and world.ask.plan == []
    assert [c["state"] for c in world.ask.changes] == ["planning", "done"]


@then(parsers.re(r'the request is "(?P<state>[^"]+)"'))
def request_is(world: World, state: str) -> None:
    assert world.ask.state == state


@then("the Fulfil walk ran with PUBRULES_WALK_BY the person")
def fulfil_as_person(world: World) -> None:
    (env,) = world.walk_envs(fulfil=True)
    assert env["PUBRULES_WALK_BY"] == WHO and env["GH_TOKEN"] == "ghs_write"
    checks = [env for argv, _, env in world.runner.calls if "check" in argv and "--unit" in argv]
    assert [e["PUBRULES_WALK_BY"] for e in checks] == [REPOSITORY, WHO]


@then("every event names the request, its plan's sha256, and no value")
def events_named(world: World) -> None:
    events = world.storage.events()
    assert {e["id"] for e in events} == {world.ask.id}
    assert all(e["plan_sha256"] == world.ask.plan_sha256 for e in events[1:])
    assert events[-1]["needs"] == [{"need": "k8s.secret:s", "type": "k8s.secret", "grade": "auto", "state": "ready", "detail": "k8s.secret:s is ready"}]
    assert [e["by"] for e in events] == [REPOSITORY, "engine", WHO, WHO, "engine"]
    text = json.dumps(events)
    for value in ("ghs_write", "ghs_read", "storage-token", "bws-write", world.bearer):
        assert value not in text
    hashes = [e["hash"] for e in reversed(world.storage.logs["convergence.approvals"])]
    assert [e["previous"] for e in events] == [None, *hashes[:-1]]


@then("no Fulfil walk ran")
def no_fulfil(world: World) -> None:
    assert world.runner.walked("--fulfil") == []


@then(parsers.parse('a second decision is refused, saying "{text}"'))
def second_decision(world: World, text: str) -> None:
    assert text in world.approvals.decide(world.ask.id, WHO, True)
    assert world.approvals.decide("nope", WHO, True) == "there is no such request"


@when("25 hours pass")
def hours_pass(world: World) -> None:
    world.now += 25 * 3600
    world.approvals.expire_due()


@then(parsers.parse('the journal\'s last event is "{state}" by "{by}"'))
def last_event(world: World, state: str, by: str) -> None:
    last = world.storage.events()[-1]
    assert (last["state"], last["by"]) == (state, by)


@given("storage refuses every write")
def refuses_every(world: World) -> None:
    world.storage.refuse_writes = True


@given("storage refuses the next write")
def refuses_next(world: World) -> None:
    world.storage.refuse_upload(1)


@given("storage refuses the next write after the approval")
def refuses_after_approval(world: World) -> None:
    world.storage.refuse_upload(2)


@then("the request is \"awaiting\", and the log says the expiry was refused")
def expiry_refused(world: World) -> None:
    assert world.ask.state == "awaiting"
    assert any("refused its expiry" in line for line in world.lines)


@when("the approvals are listed")
def approvals_listed(world: World) -> None:
    world.answer = answered(world.ctx, world.client.get("/approvals", headers=person()))


@then("the log says the journal refused its end")
def log_refused_end(world: World) -> None:
    assert any("the journal refused its end" in line for line in world.lines)


# --- Restarts


@given("the person approved the fulfil, and the engine stopped before running it")
def approved_not_run(world: World) -> None:
    world.approvals._move(world.fulfil, "approved", WHO, approver=WHO)  # noqa: SLF001 - no thread: the pod stopped


@given("a third request was planning when the engine stopped")
def third_planning(world: World) -> None:
    ask = Ask("third", "fulfil", Requester("person", WHO), REPOSITORY, "notifier", world.now, world.now + 3600)
    world.approvals._take(ask, "planning")  # noqa: SLF001 - no thread: the pod stopped
    world.third = ask


@when("a new pod starts the approvals from the head")
def new_pod(world: World) -> None:
    world.runner.fulfil_prints(REPOSITORY, journal(states={"k8s.secret:s": "ready"}))
    world.approvals = world.new_approvals()
    world.approvals.start()
    world.approvals.wait()


@then(parsers.parse('the gate is still "{state}" and can be approved'))
def gate_still(world: World, state: str) -> None:
    gate = world.approvals.asks[world.gate.id]
    assert gate.state == state and gate.text == "x" and gate.requester.run_id == "777"
    assert world.approvals.decide(gate.id, WHO, True) == ""


@then(parsers.parse('the approved fulfil runs, and the planning one ended "{state}"'))
def resumed(world: World, state: str) -> None:
    fulfil, third = world.approvals.asks[world.fulfil.id], world.approvals.asks["third"]
    assert fulfil.state == "done" and fulfil.needs == [{"need": "k8s.secret:s", "type": "k8s.secret", "grade": "auto", "state": "ready", "detail": "k8s.secret:s is ready"}]
    assert third.state == state and "restarted" in third.error


@given("a storage with no head")
def storage_no_head(world: World) -> None:
    world.other_storage = Storage()


@given(parsers.parse('a storage that refuses, saying "{said}"'))
def storage_refusing(world: World, said: str) -> None:
    world.other_storage = Storage()
    world.other_storage.refuse = said


@when("a new pod starts the approvals from that storage")
def pod_starts_from(ctx, world: World) -> None:
    def start() -> dict:
        approvals = Approvals(world.engine, Ledger(world.other_storage), log=world.lines.append)
        approvals.start()
        return approvals.asks
    ctx.attempt(start)


@when(parsers.parse('the person opens "{path}"'))
def opens(world: World, path: str) -> None:
    world.answer = answered(world.ctx, world.client.get(path, headers=person()))


@then(parsers.parse("the page lists {opened:d} open requests and {ended:d} ended"))
def lists(world: World, opened: int, ended: int) -> None:
    open_part, ended_part = world.answer.text.split("<h2>Ended</h2>")
    assert open_part.count('<a href="/approvals/') == opened
    assert ended_part.count('<a href="/approvals/') == ended
    assert "integrations:app (approvals) " not in open_part and "integrations:app (ServiceAccount)" in open_part
    assert "go-live.yml@refs/heads/main run by schryer" in open_part


@then(parsers.parse("the front page says {count:d} awaiting"))
def front_page(world: World, count: int) -> None:
    assert f'<a href="/approvals">Approvals</a>: {count} awaiting' in world.client.get("/").text


@when("the person opens the request's page while its plan is walked")
def open_while_planning(world: World) -> None:
    _page(world)


@then("the page reloads itself and links to the run")
def reloads(world: World) -> None:
    assert world.answer.headers["Refresh"] == "5"
    assert f'<a href="https://github.com/{REPOSITORY}/actions/runs/777">the run</a>' in world.answer.text
    assert "being walked read-only" in world.answer.text
    _release(world)


@then("a request that is not there is 404")
def not_there(world: World) -> None:
    assert _page(world, id_="nope").status_code == 404


ASKERS = {"no one signed in": {"Origin": SITE}, "the person without the role": person(role=False),
          "the person, from another site": person(origin="https://elsewhere.example"),
          "another person": person("other@example.org"), "the person": person()}


@when(parsers.re(r"(?P<asker>.+) posts (?P<decision>\w+) with (?P<form>.+)"))
def posts_decision(world: World, asker: str, decision: str, form: str) -> None:
    data = _form(world)
    if form == "a form for another plan":
        data["plan"] = "0" * 64
    _decide(world, decision, ASKERS[asker], data, "nope" if form.endswith("not there") else None)


@given("the walk of Sustenaut/notifier prints no journal")
def prints_no_journal(world: World) -> None:
    world.runner.walks[REPOSITORY] = Ran(2, "", "pubdeploy: no\n")


@given("the walk of Sustenaut/notifier prints another unit's journal")
def prints_other_unit(world: World) -> None:
    world.runner.walk_prints(REPOSITORY, journal(unit="other", states={"k8s.secret:s": "missing"}), code=1)


@then(parsers.parse('the request\'s page says "{text}"'))
def request_page_says(world: World, text: str) -> None:
    assert text in _page(world).text


@then(parsers.parse('the plan says "{need}" is "{change}"'))
def plan_says(world: World, need: str, change: str) -> None:
    assert {n["need"]: n["change"] for n in world.ask.plan}[need] == change


@then("the poll answer holds no email")
def poll_no_email(world: World) -> None:
    _poll(world, world.token())
    answer = world.answer.json()
    assert "approver" not in answer and WHO not in world.answer.text and "@" not in world.answer.text


@then("the approved gate has left the open requests, in the next journal event too")
def gate_left_open(world: World) -> None:
    gate = world.ask
    assert gate.ended and gate in world.approvals.listed()[1]
    assert _post(world, world.token(), {"kind": "gate", "plan": "next"}).status_code == 201
    last = world.storage.events()[-1]
    assert gate.id not in [a["id"] for a in last["open"]] and gate.id in [a["id"] for a in last["ended"]]
    assert [a["approver"] for a in last["ended"] if a["id"] == gate.id] == [WHO]


@then("the cluster was not asked")
def cluster_not_asked(world: World) -> None:
    assert world.cluster.asked == []


@given(parsers.parse('the person\'s Fulfil of the unit "{unit}" has its plan and awaits its own approval'))
def press_awaiting(world: World, unit: str) -> None:
    ask = Ask("pressed", "fulfil", Requester("person", WHO, actor=WHO), REPOSITORY, unit, world.now,
              world.now + 3600, approve_on_plan=WHO)
    world.approvals._take(ask, "awaiting", plan=[], plan_sha256="0" * 64)  # noqa: SLF001 - held at awaiting
    world.ask = ask




@when("the person approves it twice with the same form")
def approves_twice(world: World) -> None:
    form = _form(world)
    _decide(world, "approve", form=form)
    assert world.answer.status_code == 303
    _decide(world, "approve", form=form)


@then("the second answer sends them to the request's page")
def second_answer(world: World) -> None:
    assert world.answer.status_code == 303 and world.answer.headers["location"] == f"/approvals/{world.ask.id}"


@when("another person declines it, and then the person approves it with the form they had")
def other_declines_then(world: World) -> None:
    form = _form(world)
    other = person("other@example.org")
    _decide(world, "decline", headers=other, form=dict(re.findall(
        r'name="(token|plan)" value="([^"]+)"', _page(world, other).text)))
    assert world.answer.status_code == 303
    _decide(world, "approve", form=form)


@when("the person presses Fulfil and the journal refuses its approval")
def press_approval_refused(world: World) -> None:
    _hold(world)
    world.ask = world.approvals.press(REPOSITORY, "notifier", WHO)
    world.storage.refuse_upload(2)  # the plan's event counts, the approval's does not
    _release(world)


@then("the request awaits a decision with the buttons, and the log says why")
def awaits_with_buttons(world: World) -> None:
    assert world.ask.state == "awaiting" and "Approve</button>" in _page(world).text
    assert any("its press's approval did not count" in line for line in world.lines)


@given(parsers.re(r"the engine has walked Sustenaut/notifier and found (?P<found>.+ graded .+)"),
       target_fixture="world")
def walked_graded(ctx, tmp_path: Path, found: str) -> World:
    parts = re.findall(r'"([^"]+)" (\w+) graded (\w+)(?: detailing "([^"]+)")?(?: allowing its check (\d+) seconds)?',
                       found)
    w = World(tmp_path, needs={n: s for n, s, *_ in parts})
    w.ctx = ctx
    w.runner.walk_prints(REPOSITORY, journal(states={n: s for n, s, *_ in parts}, grades={n: g for n, _, g, *_ in parts},
                                             details={n: [d] for n, _, _, d, _ in parts if d},
                                             check_seconds={n: float(c) for n, *_, c in parts if c}), code=1)
    w.engine.round()
    w.held = False
    w.bearer = ""
    return w


@then("the request never awaited an approval")
def never_awaited(world: World) -> None:
    assert "awaiting" not in [c["state"] for c in world.ask.changes]


@then(parsers.parse('the journal\'s last event gives the reason and the needs {names}'))
def last_event_needs(world: World, names: str) -> None:
    last = world.storage.events()[-1]
    assert last["reason"] == world.ask.error
    assert [n["need"] for n in last["needs"]] == re.findall(r'"([^"]+)"', names)


@then(parsers.re(r'the run\'s poll says "(?P<state>[^"]+)", giving the (?P<what>reason|note) "(?P<text>[^"]+)"'))
def poll_with(world: World, state: str, what: str, text: str) -> None:
    _poll(world, world.token())
    result = world.answer.json()
    assert result["state"] == state
    assert text in result["result"]["error" if what == "reason" else "note"]


@then(parsers.parse('the request ends "{state}" with the note "{text}"'))
def ends_noted(world: World, state: str, text: str) -> None:
    assert world.ask.state == state and text in world.ask.note, (world.ask.state, world.ask.note)


@then(parsers.parse('the service page shows "{text}" beside the need'))
def service_page_shows(world: World, text: str) -> None:
    page = world.client.get(f"/services/{REPOSITORY}", headers=person()).text
    assert f"<br><span class=why>{text}</span>" in page


@then(parsers.parse('the service page shows no check time beside "{need}"'))
def no_check_time(world: World, need: str) -> None:
    page = world.answer.text
    row = page[page.index(f"<code>{need}</code>"):]
    row = row.split("<tr>", 1)[0].split("</table>", 1)[0]  # rows are not closed: the next one ends this
    assert "its check may take" not in row, row


@then(parsers.parse('the run\'s poll lists the plan\'s need "{need}" as "{state}"'))
def poll_plan(world: World, need: str, state: str) -> None:
    _poll(world, world.token())
    (entry,) = world.answer.json()["plan"]
    assert (entry["need"], entry["state"]) == (need, state) and entry["change"].startswith("the fulfil makes it")


@then(parsers.parse('the run\'s poll gives "{need}" as type "{kind}", grade "{grade}", state "{state}", found "{detail}"'))
def poll_gives_need(world: World, need: str, kind: str, grade: str, state: str, detail: str) -> None:
    _poll(world, world.token())
    found = {n["need"]: n for n in world.answer.json()["result"]["needs"]}
    assert found[need] == {"need": need, "type": kind, "grade": grade, "state": state, "detail": detail}


@given(parsers.parse('the walk now finds "{need}" {state} detailing "{detail}"'))
@when(parsers.parse('the walk now finds "{need}" {state} detailing "{detail}"'))
def walk_now_finds(world: World, need: str, state: str, detail: str) -> None:
    world.runner.walk_prints(REPOSITORY, journal(states={need: state}, details={need: [detail]}), code=1)


@when("the run polls it")
def run_polls(world: World) -> None:
    _poll(world, world.token())


@then("its poll answer says it expires 24 hours after it was asked")
def poll_expires(world: World) -> None:
    import time as clock  # noqa: PLC0415
    expected = clock.strftime("%Y-%m-%dT%H:%M:%SZ", clock.gmtime(world.ask.created_at + 24 * 3600))
    assert world.answer.json()["expires_at"] == expected


# --- Gates for a group


def _token_with_sub(sub: str) -> str:
    """An access token shaped as the proxy passes it; the engine reads only its `sub`."""
    payload = base64.urlsafe_b64encode(json.dumps({"sub": sub}).encode()).rstrip(b"=").decode()
    return f"e30.{payload}.signature"


def in_group(group: str, sub: str = "sub-of-someone") -> dict[str, str]:
    """A signed-in person with the role, in `group`, whose access token names `sub`."""
    return {**person(), "X-Forwarded-Groups": f"people,convergence,{group}",
            "X-Forwarded-Access-Token": _token_with_sub(sub)}


@when(parsers.re(r'a GitHub run asks for a gate for the group "(?P<group>[^"]+)" for (?P<hours>\d+) hours '
                 r'with the plan "(?P<text>.*)"'))
def run_asks_group_gate(world: World, group: str, hours: str, text: str) -> None:
    _post(world, world.token(), {"kind": "gate", "plan": text, "group": group, "hours": int(hours)})


@then(parsers.re(r"the request expires (?P<hours>\d+) hours after it was asked, and its poll says its group"))
def expires_after(world: World, hours: str) -> None:
    assert world.ask.expires_at - world.ask.created_at == int(hours) * 3600
    _poll(world, world.token())
    answer = world.answer.json()
    assert answer["group"] == world.ask.group
    assert answer["expires_at"] == time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(world.ask.expires_at))


@when("a person with the role but not in the group lists the approvals")
def lists_not_in_group(world: World) -> None:
    world.answer = answered(world.ctx, world.client.get("/approvals", headers=person()))


@then("the request is not listed")
def not_listed(world: World) -> None:
    assert world.answer.status_code == 200 and world.ask.id not in world.answer.text


@when("a person with the role but not in the group opens the request's page")
def opens_not_in_group(world: World) -> None:
    _page(world, person())


@when("a person with the role but not in the group decides it with a form made for them")
def decides_not_in_group(world: World) -> None:
    # The form a member's page would carry, as this person would make it: the engine still says no.
    form = {"token": _form_token(world, WHO), "plan": world.ask.plan_sha256}
    _decide(world, "approve", headers=person(), form=form)


def _form_token(world: World, actor: str) -> str:
    page = world.client.get(f"/approvals/{world.ask.id}", headers=in_group(world.ask.group)).text
    return re.search(r'name="token" value="([^"]+)"', page).group(1)


@when(parsers.re(r'a person in the group "(?P<group>[^"]+)" opens the request\'s page'))
def opens_in_group(world: World, group: str) -> None:
    _page(world, in_group(group))


@then(parsers.re(r'the page says the group "(?P<group>[^"]+)" and links "(?P<url>[^"]+)"'))
def page_links(world: World, group: str, url: str) -> None:
    text = world.answer.text
    assert world.answer.status_code == 200
    assert f"For the group <b>{group}</b> to decide." in text
    assert f'<a href="{url}" rel="noopener noreferrer">{url}</a>' in text


@when(parsers.re(r'the person in the group "(?P<group>[^"]+)" approves it'))
def approves_in_group(world: World, group: str) -> None:
    headers = in_group(group)
    page = world.client.get(f"/approvals/{world.ask.id}", headers=headers).text
    form = dict(re.findall(r'name="(token|plan)" value="([^"]+)"', page))
    _decide(world, "approve", headers=headers, form=form)


@then(parsers.re(r'the poll answer says it was decided by the subject "(?P<sub>[^"]*)" for the group "(?P<group>[^"]+)"'))
def poll_decided_by(world: World, sub: str, group: str) -> None:
    _poll(world, world.token())
    assert world.answer.json()["decided_by"] == {"subject": sub, "group": group}


@then(parsers.re(r'the journal\'s last event records it was decided by "(?P<email>[^"]+)", the subject "(?P<sub>[^"]*)", '
                 r'for the group "(?P<group>[^"]+)"'))
def journal_decided_by(world: World, email: str, sub: str, group: str) -> None:
    last = world.storage.events()[-1]
    record = next(a for a in last["open"] + last["ended"] if a["id"] == world.ask.id)
    assert record["decided_by"] == {"email": email, "subject": sub, "group": group}


@then(parsers.re(r'the page links "(?P<url>[^"]+)" only, and the rest is escaped'))
def links_only(world: World, url: str) -> None:
    text = world.answer.text
    assert re.findall(r'<a href="([^"]+)" rel="noopener noreferrer">', text) == [url]
    assert "&lt;b&gt;bold&lt;/b&gt;" in text and "<b>bold" not in text
    assert 'href="javascript' not in text and 'href="http://plain' not in text


@then(parsers.re(r'deciding it for the group "(?P<group>[^"]+)" is refused, saying "(?P<why>[^"]+)"'))
def decided_for_other_group(world: World, group: str, why: str) -> None:
    assert world.approvals.decide(world.ask.id, WHO, True, subject="s", group=group) == why


@when(parsers.re(r'the person in the group "(?P<group>[^"]+)" approves it with an access token that is not JSON'))
def approves_bad_token(world: World, group: str) -> None:
    headers = {**in_group(group), "X-Forwarded-Access-Token": "e30.bm90IGpzb24.signature"}  # "not json"
    page = world.client.get(f"/approvals/{world.ask.id}", headers=headers).text
    form = dict(re.findall(r'name="(token|plan)" value="([^"]+)"', page))
    _decide(world, "approve", headers=headers, form=form)


# --- A member of a gate's group, reading it with their own token


@when(parsers.re(r'a person in the group "(?P<group>[^"]+)" reads it with their own token'))
def member_reads(world: World, group: str) -> None:
    _poll(world, world.person_token(["people", group]))


@when(parsers.re(r'a person reads it with a token (?P<what>.+)'))
def person_reads_with(world: World, what: str) -> None:
    changed = {"in no group": {"access": ["people"]},
               "for another audience": {"aud": "storage.sustenaut.eu", "access": ["docs-reviewers"]},
               "whose email is not verified": {"email_verified": False, "access": ["docs-reviewers"]}}[what]
    _poll(world, world.person_token([], **changed))


@when(parsers.re(r'a person in the group "(?P<group>[^"]+)" asks for a gate with their own token'))
def member_asks(world: World, group: str) -> None:
    world.answer = answered(world.ctx, world.client.post(
        "/requests", json={"kind": "gate", "plan": "x", "group": group},
        headers={"Authorization": f"Bearer {world.person_token([group])}"}))


@then(parsers.re(r'the member is told the plan "(?P<text>.*)", and that it was "(?P<state>[^"]+)" by '
                 r'"(?P<email>[^"]+)", the subject "(?P<sub>[^"]*)", for the group "(?P<group>[^"]+)"'))
def member_told(world: World, text: str, state: str, email: str, sub: str, group: str) -> None:
    answer = world.answer.json()
    assert world.answer.status_code == 200, answer
    assert answer["state"] == state and answer["plan_text"] == text, answer
    assert answer["decided_by"] == {"email": email, "subject": sub, "group": group}, answer
    assert answer["decided_at"], answer
    assert answer["plan_sha256"] == world.ask.plan_sha256


@then(parsers.re(r'the member is told it awaits, with the plan "(?P<text>.*)" and no decision'))
def member_told_awaiting(world: World, text: str) -> None:
    answer = world.answer.json()
    assert world.answer.status_code == 200, answer
    assert (answer["state"], answer["plan_text"], answer["decided_by"], answer["decided_at"]) == \
        ("awaiting", text, {}, ""), answer


@given(parsers.re(r"the team realm's keys come through the engine's caller(?P<refused>, which is refused)?"))
def team_keys_caller(world: World, refused: str | None) -> None:
    world.keys_caller = KeysCaller(world, not refused, team=True)


@when(parsers.re(r"a person's token(?P<what> .+)? is verified"))
def person_token_verified(ctx, world: World, what: str | None) -> None:
    team = TeamRealm(team_jwks_from(world.keys_caller), SITE, clock=lambda: world.now)
    changed = {None: {}, " of the issuer \"https://elsewhere.example\"": {"iss": "https://elsewhere.example"},
               " that has expired": {"exp": int(world.now) - 3600},
               " from another client": {"azp": "storage-cli"},
               " from no client": {"azp": None},
               " not yet valid": {"nbf": int(world.now) + 3600},
               " with no subject": {"sub": ""},
               " whose access is not a list": {"access": "docs-reviewers"}}[what]
    token = world.person_token(["docs-reviewers"], **changed)
    ctx.attempt(lambda: team.verify(token))


@then("the person it names is in no group")
def in_no_group(ctx) -> None:
    assert ctx.result.kind == "person" and ctx.result.groups == (), ctx.result
