"""A person's Fulfil: the write token reaches that walk alone, never a round's, and a
press is a request its person approves once the plan is walked."""

from __future__ import annotations

import dataclasses
import hashlib
from html import unescape
import hmac
import json
import re
from pathlib import Path

from pytest_bdd import given, parsers, scenarios, then, when

from convergence.approvals import Ask
from convergence.callers import Requester
from convergence.tokens import Tokens

from .fakes import journal
from .world import REPOSITORY, SITE, WHO, World, answered, person

scenarios("fulfil.feature")


class Caller:
    """GitHub's token mint: what was asked, and a token per call."""

    def __init__(self, ok=True):
        self.asked, self.ok, self.said = [], ok, {}

    def call(self, plugin, operation, request):
        self.asked.append(request)
        n = len(self.asked)

        class Answer:
            ok, status = self.ok, 200 if self.ok else 403

            said = self.said

            def json(self):
                if self.said is None:
                    raise ValueError("no JSON")
                return {"token": f"ghs_{n}", "expires_at": "2026-01-01T01:00:00Z"} if self.ok else self.said
        return Answer()


@given("GitHub's token mint")
def mint(ctx) -> None:
    ctx.caller, ctx.clock = Caller(), [1000.0]


@given("GitHub's token mint, which refuses")
def mint_refuses(ctx) -> None:
    ctx.caller, ctx.clock = Caller(ok=False), [1000.0]


@given("GitHub's token mint, which refuses with a page")
def mint_refuses_with_a_page(ctx) -> None:
    mint_refuses(ctx)
    ctx.caller.said = None  # the body is no JSON


@given(parsers.parse('GitHub\'s token mint, which refuses, saying "{said}"'))
def mint_refuses_saying(ctx, said: str) -> None:
    mint_refuses(ctx)
    ctx.caller.said = {"message": said}


def _tokens(ctx) -> Tokens:
    return Tokens(ctx.caller, "1", "key", "9", sign=lambda *a: "jwt", clock=lambda: ctx.clock[0])


def _minted(ctx, tokens: list[str]) -> dict:
    """The tokens it got, and what each mint asked for (the body's JSON, or null for none)."""
    return {"tokens": tokens, "asked": [json.loads(r.body) if r.body else None for r in ctx.caller.asked]}


@when("the rounds token is asked for twice, then again 46 minutes later")
def rounds_tokens(ctx) -> None:
    def ask() -> dict:
        tokens = _tokens(ctx)
        got = [tokens.read(), tokens.read()]
        ctx.clock[0] += 46 * 60
        return _minted(ctx, [*got, tokens.read()])
    ctx.attempt(ask)


@when("the rounds token is asked for")
def rounds_token(ctx) -> None:
    ctx.attempt(lambda: _tokens(ctx).read())


@when("the fulfils token is asked for twice")
def fulfils_tokens(ctx) -> None:
    def ask() -> dict:
        tokens = _tokens(ctx)
        return _minted(ctx, [tokens.write(), tokens.write()])
    ctx.attempt(ask)


@when("the proposal token for release-state is asked for twice")
def proposal_tokens(ctx) -> None:
    def ask() -> dict:
        tokens = _tokens(ctx)
        return _minted(ctx, [tokens.propose("release-state"), tokens.propose("release-state")])
    ctx.attempt(ask)


@when("the status token for auth is asked for")
def status_token(ctx) -> None:
    ctx.attempt(lambda: _minted(ctx, [_tokens(ctx).status("auth")]))


@when("the audit token for pubrel is asked for")
def audit_token(ctx) -> None:
    ctx.attempt(lambda: _minted(ctx, [_tokens(ctx).audit("pubrel")]))


@when("the release token for pubrel is asked for")
def release_token(ctx) -> None:
    ctx.attempt(lambda: _minted(ctx, [_tokens(ctx).release("pubrel")]))


@when("the approvals token for pubrel is asked for")
def approvals_token(ctx) -> None:
    ctx.attempt(lambda: _minted(ctx, [_tokens(ctx).approvals("pubrel")]))


@when("the fleet-run token for release-controlplane is asked for")
def dispatch_token(ctx) -> None:
    ctx.attempt(lambda: _minted(ctx, [_tokens(ctx).dispatch("release-controlplane")]))


@when("the corpus token is asked for")
def corpus_token(ctx) -> None:
    ctx.attempt(lambda: _minted(ctx, [_tokens(ctx).corpus()]))


@when("the members token is asked for")
def members_token(ctx) -> None:
    ctx.attempt(lambda: _minted(ctx, [_tokens(ctx).members()]))


POOL = "projects/1/locations/global/workloadIdentityPools/convergence"


def _google(w: World, tmp_path: Path) -> World:
    w.engine.settings = dataclasses.replace(
        w.engine.settings, google_pool=POOL, google_reader="reader@p.iam.gserviceaccount.com",
        google_read_token=tmp_path / "gread")
    w.engine.google = w.engine._google()  # noqa: SLF001
    return w


@given("the engine", target_fixture="world")
def engine(tmp_path: Path) -> World:
    return World(tmp_path)


@given("the engine with a Google pool", target_fixture="world")
def engine_google(tmp_path: Path) -> World:
    return _google(World(tmp_path), tmp_path)


@when("it walks Sustenaut/notifier")
def it_walks(ctx, world: World) -> None:
    """A round; what came of it is the environment its one walk had."""
    def walks() -> dict:
        world.engine.round()
        (env,) = world.walk_envs(fulfil=False)
        return env
    ctx.attempt(walks)


@given("the engine has walked Sustenaut/notifier", target_fixture="world")
def walked(tmp_path: Path) -> World:
    w = World(tmp_path)
    w.engine.round()
    return w


@given("the engine without a write token has walked Sustenaut/notifier", target_fixture="world")
def walked_without_write(tmp_path: Path) -> World:
    w = World(tmp_path, fulfil=False)
    w.engine.round()
    return w


@given("the engine with a Google pool has walked Sustenaut/notifier", target_fixture="world")
def walked_with_google(tmp_path: Path) -> World:
    w = _google(World(tmp_path), tmp_path)
    w.engine.round()
    return w


@given("its plan walk cannot start")
def plan_walk_raises(world: World, monkeypatch) -> None:
    def broken(*_args, **_kwargs):
        raise OSError("no such file")
    monkeypatch.setattr(world.engine, "check_unit", broken)


@given(parsers.parse('the engine has walked Sustenaut/notifier, whose deploy block runs its fulfils as a Job in "{namespace}"'),
       target_fixture="world")
def walked_job_unit(tmp_path: Path, namespace: str) -> World:
    w = World(tmp_path)
    w.runner.configs[REPOSITORY] = json.dumps({"deploy": {"version": 2, "executor": {"namespace": namespace},
                                                          "needs": []}})
    w.engine.round()
    return w


@given("the clone of Sustenaut/notifier fails")
def clone_fails(world: World) -> None:
    world.runner.failing[REPOSITORY] = "gone"


@given("a walk of Sustenaut/notifier is running")
def walk_running(world: World) -> None:
    world.engine.walking(REPOSITORY).acquire()
    world.approvals.lock_seconds = 0.2


@given("storage refuses every write")
def storage_refuses(world: World) -> None:
    world.storage.refuse_writes = True


def _makes_ready(world: World) -> None:
    world.runner.fulfil_prints(REPOSITORY, journal(states={"k8s.secret:s": "ready"}), stderr="k8s.secret:s: made\n")


@when(parsers.re(r'the person presses Fulfil for the unit "(?P<unit>[^"]+)" and the walk makes it ready'))
def press_ready(world: World, unit: str) -> None:
    _makes_ready(world)
    world.ask = world.approvals.press(REPOSITORY, unit, WHO)
    world.wait()


@when(parsers.re(r'the person presses Fulfil for the unit "(?P<unit>[^"]+)" and the walk only checks'))
def press_only_checks(world: World, unit: str) -> None:
    _makes_ready(world)
    world.runner.only_checks = True
    world.ask = world.approvals.press(REPOSITORY, unit, WHO)
    world.wait()


@when(parsers.re(r'the person presses Fulfil for the unit "(?P<unit>[^"]+)" and the walk prints no journal'))
def press_no_journal(world: World, unit: str) -> None:
    world.runner.fulfils[REPOSITORY] = type(world.runner.walks[REPOSITORY])(2, "", "pubdeploy: no\n")
    world.ask = world.approvals.press(REPOSITORY, unit, WHO)
    world.wait()


@when(parsers.re(r'the person presses Fulfil for the unit "(?P<unit>[^"]+)"'))
def press(world: World, unit: str) -> None:
    world.ask = world.approvals.press(REPOSITORY, unit, WHO)
    world.wait()


@when(parsers.re(r'the person presses Fulfil for the unit "(?P<unit>[^"]+)" of "(?P<repository>[^"]+)"'))
def press_of(world: World, unit: str, repository: str) -> None:
    world.ask = world.approvals.press(repository, unit, WHO)


@then(parsers.re(r'the request ends "(?P<state>[^"]+)"'))
def request_ends(world: World, state: str) -> None:
    assert world.ask.state == state, world.ask.error


@then(parsers.parse('the request ends "{state}", saying "{text}"'))
def request_ends_saying(world: World, state: str, text: str) -> None:
    assert world.ask.state == state and text in world.ask.error, world.ask.error


@then(parsers.parse('the press is refused, saying "{text}"'))
def press_refused(world: World, text: str) -> None:
    assert isinstance(world.ask, str) and text in world.ask


@then("the plan walk was read-only and the Fulfil walk had the write tokens as the person")
def plan_then_fulfil(world: World, tmp_path: Path) -> None:
    checks = [a for a in world.runner.walked("--unit") if "--fulfil" not in a]
    assert len(checks) == 2 and checks[0][:4] == ["./pubdeploy", "check", "--unit", "notifier"]
    (env,) = world.walk_envs(fulfil=True)
    assert env["GH_TOKEN"] == "ghs_write" and env["PUBRULES_WALK_BY"] == WHO
    assert env["PUBSEC_WRITE_TOKEN_FILE"] == str(tmp_path / "write-token")
    (argv,) = world.runner.walked("--fulfil")
    assert argv[:6] == ["./pubdeploy", "walk", "--fulfil", "--yes", "--unit", "notifier"]
    plan_envs = [env for argv, _, env in world.runner.calls if "check" in argv and "--unit" in argv]
    assert all(e["GH_TOKEN"] == "ghs_read" and "PUBSEC_WRITE_TOKEN_FILE" not in e for e in plan_envs)
    assert f"convergence: {REPOSITORY} notifier: fulfil approved by {WHO}" in world.lines
    assert world.ask.approver == WHO and world.ask.needs == [{"need": "k8s.secret:s", "type": "k8s.secret", "grade": "auto", "state": "ready", "detail": "k8s.secret:s is ready"}]


@then("the service page shows the need ready")
def service_ready(world: World) -> None:
    last = world.engine.status.services[REPOSITORY].last
    assert last.documents[0]["needs"][0]["state"] == "ready"


@then("the service can be walked again")
def walked_again(world: World) -> None:
    assert world.engine.walking(REPOSITORY).acquire(blocking=False)


@then("no Fulfil walk ran")
def no_fulfil(world: World) -> None:
    assert world.runner.walked("--fulfil") == [] and world.runner.walked("--unit") == []


def form_of(world: World, unit: str | None = None) -> dict[str, str]:
    page = world.client.get(f"/services/{REPOSITORY}", headers=person()).text
    if unit is None:
        return dict(re.findall(r'name="(unit|token)" value="([^"]+)"', page))
    # The token the page would make for a unit it shows no button for.
    return {"unit": unit, "token": hmac.new(b"k" * 32, "\n".join(("fulfil", WHO, REPOSITORY, unit)).encode(),
                                            hashlib.sha256).hexdigest()}


VIEWERS = {"the person": person(), "no one signed in": {}, "the person without the role": person(role=False),
           "the person, with the role on the second of two group lines": None}


@when(parsers.re(r"(?P<viewer>the person|no one signed in|the person without the role|"
                 r"the person, with the role on the second of two group lines) opens the service page"))
def opens_service(ctx, world: World, viewer: str) -> None:
    headers = VIEWERS[viewer]
    if headers is None:  # oauth2-proxy adds one line per group
        headers = [("X-Forwarded-Email", WHO), ("X-Forwarded-Groups", "people"), ("X-Forwarded-Groups", "convergence")]
    world.answer = answered(ctx, world.client.get(f"/services/{REPOSITORY}", headers=headers))


@then("Fulfil notifier can be pressed, at the top and on the unit")
def fulfil_pressable(world: World) -> None:
    text = world.answer.text
    assert text.count(f'<form method="post" action="/services/{REPOSITORY}/fulfil">') == 2
    assert text.count(">Fulfil notifier</button>") == 2 and " disabled" not in text
    assert text.index("<div class=actions") < text.index("<h2>Unit notifier</h2>")


@then(parsers.parse('Fulfil notifier is shown disabled, at the top and on the unit, saying "{why}"'))
def fulfil_disabled(world: World, why: str) -> None:
    text = world.answer.text
    assert "/fulfil\">" not in text and 'name="token"' not in text
    for slot in ("top-0", "unit-0"):
        assert re.search(rf'<button type="button" disabled title="[^"]*{re.escape(why)}[^"]*" '
                         rf'aria-describedby="why-{slot}">Fulfil notifier</button>', unescape(text))
        assert why in unescape(re.search(rf'id="why-{slot}">([^<]*)<', text).group(1))
    if world.engine.walking(REPOSITORY).locked():
        world.engine.walking(REPOSITORY).release()


@given("nothing more")
def nothing_more() -> None:
    pass


@given("every need is ready")
def every_ready(world: World) -> None:
    world.runner.walk_prints(REPOSITORY, journal(states={"k8s.secret:s": "ready"}))
    world.engine.round()


@given("the need left is a proposal")
def need_is_proposal(world: World) -> None:
    world.runner.walk_prints(REPOSITORY, journal(states={"github.secret:S": "missing"},
                                                 grades={"github.secret:S": "propose"}), code=1)
    world.engine.round()


@given("a request to fulfil the unit is open")
def request_open(world: World) -> None:
    world.form = form_of(world)
    ask = Ask("open", "fulfil", Requester("person", WHO, actor=WHO), REPOSITORY, "notifier", world.now,
              world.now + 3600)
    world.approvals._take(ask, "awaiting", plan=[], plan_sha256="0" * 64)  # noqa: SLF001 - held open


@given("a walk of Sustenaut/notifier is running now")
def walk_running_now(world: World) -> None:
    world.engine.walking(REPOSITORY).acquire()


@when("the person posts the Fulfil form they had")
def posts_form_had(ctx, world: World) -> None:
    world.answer = answered(ctx, world.client.post(f"/services/{REPOSITORY}/fulfil", data=world.form,
                                                   headers=person()))


@when("the person posts the Fulfil form and the walk makes it ready")
def post_form(ctx, world: World) -> None:
    _makes_ready(world)
    world.answer = answered(ctx, world.client.post(f"/services/{REPOSITORY}/fulfil", data=form_of(world),
                                                   follow_redirects=False, headers=person()))
    world.wait()


@when(parsers.parse('the person posts the Fulfil form for the unit "{unit}"'))
def post_form_unit(ctx, world: World, unit: str) -> None:
    world.answer = answered(ctx, world.client.post(f"/services/{REPOSITORY}/fulfil", data=form_of(world, unit),
                                                   headers=person()))


@then("the answer sends them to the request's page")
def sent_to_request(world: World) -> None:
    assert world.answer.status_code == 303 and world.answer.headers["location"].startswith("/approvals/")


@then("the request's page says it is done, approved by the person")
def request_page_done(world: World) -> None:
    page = world.client.get(world.answer.headers["location"], headers=person())
    assert "<span class=ready>done</span>" in page.text and "Refresh" not in page.headers
    assert "<td><span class=ready>approved</span><td>" in page.text and WHO in page.text
    assert "k8s.secret:s: made" in page.text and "<code>k8s.secret:s</code>" in page.text
    assert 'name="decision"' not in page.text and "it no longer awaits a decision" in page.text


@then("the old Fulfil link leads to the request's page")
def old_link(world: World) -> None:
    id_ = world.answer.headers["location"].rsplit("/", 1)[1]
    answer = world.client.get(f"/fulfils/{id_}", follow_redirects=False)
    assert answer.status_code == 303 and answer.headers["location"] == f"/approvals/{id_}"


ASKERS = {
    "no one signed in": {"Origin": SITE},
    "the person without the role": person(role=False),
    "the person, from another site": person(origin="https://elsewhere.example"),
    "another person": person("other@example.org"),
    "the person": person(),
}
FORMS = {"their form": {}, "a form with another token": {"token": "0" * 64}}


@when(parsers.parse("{asker} posts a fulfil with {form}"))
def posts_fulfil(ctx, world: World, asker: str, form: str) -> None:
    data = {**form_of(world), **FORMS[form]}
    world.answer = answered(ctx, world.client.post(f"/services/{REPOSITORY}/fulfil", data=data,
                                                   headers=ASKERS[asker]))


def _read_path(env: dict, tmp_path: Path) -> None:
    read = json.loads(Path(env["CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE"]).read_text())
    assert read["audience"] == f"//iam.googleapis.com/{POOL}/providers/read"
    assert read["credential_source"] == {"file": str(tmp_path / "gread")}
    assert "reader@p.iam.gserviceaccount.com" in read["service_account_impersonation_url"]
    assert env["CLOUDSDK_CONFIG"] == str(tmp_path / "google" / "read" / "gcloud")
    assert "google/write" not in json.dumps(env) and "PUBSEC_GCP_KEYS_GRANTED_IN" not in env


@then("the walk's Google credential is the read path's")
def google_read(ctx, tmp_path: Path) -> None:
    _read_path(ctx.result, tmp_path)


@then("the fulfil got the read path's google credential")
def the_fulfil_got_the_read_path(world: World, tmp_path: Path) -> None:
    (env,) = world.walk_envs(fulfil=True)
    _read_path(env, tmp_path)


@then(parsers.parse('the result has no key starting "{prefix}"'))
def no_key_starting(ctx, prefix: str) -> None:
    assert not [k for k in ctx.result if k.startswith(prefix)], ctx.result
