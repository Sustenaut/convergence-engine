"""Steps for a wave approved in the console (consents.feature), against a faked GitHub whose answers
are those of the walk in SustenautTest."""

from __future__ import annotations

import base64
import hashlib
import json
import threading
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from pytest_bdd import given, parsers, scenarios, then, when

from convergence.approvals import JournalRefused, Ledger
from convergence.callers import CONSOLE_CLIENT
from convergence.consents import GRANTS, HEAD, Consents
from convergence.journals import Journals
from convergence.page import create_app

from . import test_waves
from .test_waves import CONTROLPLANE, RUN, WaveWorld
from .world import SITE

globals().update({name: value for name, value in vars(test_waves).items() if name.startswith("pytestbdd_")})

scenarios("consents.feature")

CONSOLE = "https://console.example"
ME, OTHER = "someone@example.org", "other@example.org"
CLIENT, SECRET, CODE, TOKEN = "Iv1.app", "the-apps-secret", "the-code", "ghu_the-persons-token"
TRADE = "/login/oauth/access_token"
GRANT = f"/applications/{CLIENT}/grant"
PENDING = f"{RUN}/pending_deployments"
MEMBERS = "/orgs/Sustenaut/teams/package-release-squad/members?per_page=2"


@pytest.fixture
def me(ww: WaveWorld) -> SimpleNamespace:
    return SimpleNamespace(consents=None, client=None, answer=None, sha=ww.sha256(), go={}, newer={}, secret=lambda: SECRET, busy=[],
                           said=[], verifiers=[])


def boot(ww: WaveWorld, me: SimpleNamespace, consents: Consents | None) -> None:
    b = ww.rel.base
    me.consents = consents
    me.client = TestClient(create_app(b.engine, Journals(b.storage), b.approvals, b.callers, site=SITE, key=b"k" * 32,
                                      clock=lambda: b.now, releases=ww.rel.releases, cuts=ww.cuts, waves=ww.waves,
                                      consents=consents), raise_server_exceptions=False)


def ask(ww: WaveWorld, me: SimpleNamespace, method: str, path: str, body=None, who: str = ME):
    token = ww.rel.base.person_token(["convergence"], azp=CONSOLE_CLIENT, email=who)
    me.answer = me.client.request(method, path, headers={"Authorization": f"Bearer {token}"}, json=body)
    me.said.append(me.answer.text)
    return me.answer


def mine(ww: WaveWorld) -> list[dict]:
    """The calls to GitHub made in the person's name."""
    return [c for c in ww.gh.calls if TOKEN in c["authorization"]]


# --- Given ---------------------------------------------------------------------------------


@given(parsers.parse('"{login}" is the only member of the release squad'))
def squad(ww: WaveWorld, login: str) -> None:
    ww.gh.answer("GET", MEMBERS, 200, [{"login": login}])
    ww.gh.answer("GET", f"/orgs/Sustenaut/teams/package-release-squad/memberships/{login}", 200, {"state": "active"})


@given("GitHub waits for an approval of the wave")
def waits(ww: WaveWorld) -> None:
    ww.gh.answer("GET", PENDING, 200, [{"environment": {"id": 71, "name": "elsewhere"}},
                                       {"environment": {"id": 72, "name": "release-wave"}}])
    ww.gh.answer("POST", PENDING, 200, [{"environment": "release-wave"}])
    ww.gh.answer("GET", f"{RUN}/approvals", 200, [])
    ww.gh.then[("POST", PENDING)] = lambda: ww.gh.answer("GET", f"{RUN}/approvals", 200, [
        {"state": "approved", "comment": "Approved in the console", "user": {"login": "schryer", "type": "User"},
         "environments": [{"id": 72, "name": "release-wave"}]},
        {"state": "approved", "comment": "", "user": {"login": "else"}, "environments": [{"id": 71, "name": "elsewhere"}]}])


@given(parsers.parse('GitHub takes the code of "{login}"'))
def takes_code(ww: WaveWorld, login: str) -> None:
    ww.gh.answer("POST", TRADE, 200, {"access_token": TOKEN, "expires_in": 28800, "refresh_token": "ghr_x"})
    ww.gh.answer("GET", "/user", 200, {"login": login, "id": 1, "type": "User"})
    ww.gh.answer("DELETE", GRANT, 204)


@given("the engine has the approvals App")
def has_app(ww: WaveWorld, me: SimpleNamespace) -> None:
    b = ww.rel.base
    ledger = Ledger(b.storage, head=HEAD, name="wave-approval.json")
    consents = Consents(ww.waves, ledger, CLIENT, lambda: me.secret(), CONSOLE, clock=lambda: b.now, log=ww.rel.lines.append)
    consents.start()
    boot(ww, me, consents)


@given("the engine has no approvals App")
def no_app(ww: WaveWorld, me: SimpleNamespace) -> None:
    boot(ww, me, None)


@given("the release squad has two members")
def two_members(ww: WaveWorld) -> None:
    ww.gh.answer("GET", MEMBERS, 200, [{"login": "schryer"}, {"login": "second"}])


@given("the release squad can't be read")
def no_squad(ww: WaveWorld) -> None:
    ww.gh.silent.add(MEMBERS)


@given("a day passed since the wave's plan")
def day_passed(ww: WaveWorld) -> None:
    ww.rel.base.now += 24 * 3600 + 1


@given("I was shown another wave")
def another_wave(me: SimpleNamespace) -> None:
    me.sha = "0" * 64


@given("GitHub waits for no approval")
def waits_not(ww: WaveWorld) -> None:
    ww.gh.answer("GET", PENDING, 200, [])


@given("GitHub can't be read")
def pending_unread(ww: WaveWorld) -> None:
    ww.gh.silent.add(PENDING)


@given("the wave ends as I press")
def ends_as_pressed(ww: WaveWorld, me: SimpleNamespace) -> None:
    offer = me.consents.offer

    def then_ends(wave):
        found = offer(wave)
        wave.state = "refused"
        return found
    me.consents.offer = then_ends


@given("I pressed Approve on the wave")
@given("I pressed Approve again")
@when("I press Approve on the wave")
def press(ww: WaveWorld, me: SimpleNamespace) -> None:
    answer = ask(ww, me, "POST", f"/console/jobs/runs/wave:{ww.wave_id}/approve", {"sha256": me.sha})
    me.said.pop()  # it holds the state and the challenge, as it must
    if answer.status_code == 200 and not me.go:  # the first press's address stands for GitHub's answer
        me.go = {k: v[0] for k, v in parse_qs(urlsplit(answer.json()["go"]).query).items()}
        me.verifiers = [r.verifier for r in me.consents.rounds.values()]
    elif answer.status_code == 200:
        me.newer = {k: v[0] for k, v in parse_qs(urlsplit(answer.json()["go"]).query).items()}


@given("six minutes passed")
def six_minutes(ww: WaveWorld) -> None:
    ww.rel.base.now += 360


@given("31 minutes passed")
def half_an_hour(ww: WaveWorld) -> None:
    ww.rel.base.now += 31 * 60


@given("the wave was refused meanwhile")
def refused_meanwhile(ww: WaveWorld) -> None:
    ww.waves.waves[ww.wave_id].state = "refused"


@given("GitHub does not say who I am")
def no_user(ww: WaveWorld) -> None:
    ww.gh.silent.add("/user")


@given(parsers.parse('GitHub says I am "{login}"'))
def is_other(ww: WaveWorld, login: str) -> None:
    ww.gh.answer("GET", "/user", 200, {"login": login})


@given("the squad can't be read any more")
def squad_gone(ww: WaveWorld) -> None:
    ww.gh.silent.add("/orgs/Sustenaut/teams/package-release-squad/memberships/schryer")


def _refuses(me: SimpleNamespace, after: int) -> None:
    append, rows = me.consents.ledger.append, []

    def refuse(document):
        rows.append(document)
        if len(rows) > after:
            raise JournalRefused("storage said no")
        append(document)
    me.consents.ledger.append = refuse


@given("the approvals journal refuses a row")
def journal_refuses(me: SimpleNamespace) -> None:
    _refuses(me, 0)


@given("the journal refuses the outcome")
def journal_refuses_outcome(me: SimpleNamespace) -> None:
    _refuses(me, 1)


@given("GitHub refuses the approval")
def review_refused(ww: WaveWorld) -> None:
    ww.gh.answer("POST", PENDING, 422, {"message": "Validation Failed",
                                        "errors": "No pending deployment requests to approve or reject"})


@given("GitHub's answer to the approval is lost")
def review_lost(ww: WaveWorld) -> None:
    ww.gh.then[("POST", PENDING)]()
    ww.gh.silent.add(PENDING)


@given("GitHub does not answer the approval")
def review_silent(ww: WaveWorld) -> None:
    ww.gh.silent.add(PENDING)


@given("GitHub fails at the approval")
def review_failed(ww: WaveWorld) -> None:
    ww.gh.fails[PENDING] = 502


@given("GitHub's record can't be read")
def record_unread(ww: WaveWorld) -> None:
    ww.gh.silent.add(f"{RUN}/approvals")


@given("the record of GitHub can't be understood")
def record_odd(ww: WaveWorld) -> None:
    ww.gh.then[("POST", PENDING)] = lambda: ww.gh.answer("GET", f"{RUN}/approvals", 200, ["odd"])


@given("GitHub's record is late")
def record_late(ww: WaveWorld) -> None:
    ww.gh.then.clear()


@given("GitHub does not delete the grant")
def grant_stays(ww: WaveWorld) -> None:
    ww.gh.answer("DELETE", GRANT, 500, {"message": "no"})


@given(parsers.parse('GitHub gives no token: "{answer}"'))
def no_token(ww: WaveWorld, answer: str) -> None:
    if answer == "no answer":
        ww.gh.silent.add(TRADE)
    elif answer == "a page that is no JSON":
        ww.gh.answer("POST", TRADE, 404, b"<html>")
    elif answer == "a failure":
        ww.gh.fails[TRADE] = 503
    else:
        ww.gh.answer("POST", TRADE, 200, {"error": answer, "error_description": f"{CODE} {SECRET}"})


@given("the App's secret can't be read")
def no_secret(me: SimpleNamespace) -> None:
    def gone() -> str:
        raise OSError("no such file")
    me.secret = gone


# --- When ----------------------------------------------------------------------------------


@when("I look at the wave in the console")
def look(ww: WaveWorld, me: SimpleNamespace) -> None:
    ask(ww, me, "GET", f"/console/jobs/runs/wave:{ww.wave_id}")


@given("GitHub sent me back")
@when("GitHub sends me back")
def back(ww: WaveWorld, me: SimpleNamespace) -> None:
    ask(ww, me, "POST", "/console/releases/approval", {"code": CODE, "state": me.go["state"]})


@when("GitHub sends me back, and I look at the wave meanwhile")
def back_looking(ww: WaveWorld, me: SimpleNamespace) -> None:
    def meanwhile() -> None:
        look(ww, me)
        me.seen = me.answer
    ww.gh.then[("GET", "/user")] = meanwhile
    back(ww, me)


@when("GitHub sends me back, and I look at my approval while the grant is being deleted")
def back_deleting(ww: WaveWorld, me: SimpleNamespace) -> None:
    def meanwhile() -> None:
        ask(ww, me, "GET", "/console/releases/approval")
        me.seen = me.answer
    ww.gh.then[("DELETE", GRANT)] = meanwhile
    back(ww, me)


@then(parsers.parse('my approval was "{state}" then, with nothing said of my grant'))
def was_under_way(me: SimpleNamespace, state: str) -> None:
    found = me.seen.json()["last"]
    assert (found["state"], found["standing"], found["record"]) == (state, False, []), found


@when("GitHub sends me back, and the engine is asked meanwhile if it is busy")
def back_busy(ww: WaveWorld, me: SimpleNamespace) -> None:
    ww.gh.then[("GET", "/user")] = lambda: me.busy.append(me.client.get("/busy").json())
    back(ww, me)
    me.busy.append(me.client.get("/busy").json())


@given("GitHub sent me back from the newer press")
def back_newer(ww: WaveWorld, me: SimpleNamespace) -> None:
    ask(ww, me, "POST", "/console/releases/approval", {"code": CODE, "state": me.newer["state"]})
    assert last(me)["state"] == "approved"


@when("GitHub sends me back from the newer press, and meanwhile from the older one")
def back_both(ww: WaveWorld, me: SimpleNamespace) -> None:
    found = []
    older = threading.Thread(target=lambda: found.append(me.consents.finish(CODE, me.go["state"], ME)))

    def meanwhile() -> None:
        ww.gh.then.pop(("GET", "/user"))
        older.start()
        older.join(0.2)
        assert older.is_alive()  # it waits for its turn
        me.busy.append(me.client.get("/busy").json())
    ww.gh.then[("GET", "/user")] = meanwhile
    back_newer(ww, me)
    older.join(10)
    me.busy.append(me.client.get("/busy").json())
    me.older = found[0]


@when(parsers.parse("GitHub's answer comes back {how}"))
def back_wrong(ww: WaveWorld, me: SimpleNamespace, how: str) -> None:
    body = {"code": CODE, "state": me.go.get("state")}
    body.update({"with a state never given": {"state": "nobodys"}, "without a code": {"code": None}}.get(how, {}))
    ask(ww, me, "POST", "/console/releases/approval", body, who=OTHER if how == "from another person" else ME)


# --- Then ----------------------------------------------------------------------------------


@then(parsers.parse('it can be approved, after "{title}"'))
def offered(ww: WaveWorld, me: SimpleNamespace, title: str) -> None:
    can = me.answer.json()["run"]["can"]
    assert [c["do"] for c in can] == ["approve"] and can[0]["send"] == {"sha256": me.sha}
    assert can[0]["question"]["title"] == title and can[0]["question"]["confirm"] == "Continue to GitHub"


@then("it can't be approved there")
def not_offered(me: SimpleNamespace) -> None:
    assert me.answer.status_code == 200 and me.answer.json()["run"]["can"] == []


@then("it could not be approved then")
def not_offered_then(me: SimpleNamespace) -> None:
    run = me.seen.json()["run"]
    assert (run["state"], run["can"]) == ("waiting", [])


@then(parsers.parse('it is "{state}", at "{step}"'))
def stands_at(me: SimpleNamespace, state: str, step: str) -> None:
    run = me.answer.json()["run"]
    assert (run["state"], run["step"]) == (state, step)


@then("I am sent to GitHub to authorise the App, with a choice of account")
def sent(me: SimpleNamespace) -> None:
    assert me.answer.json()["go"].startswith("https://github.com/login/oauth/authorize?")
    assert me.go["client_id"] == CLIENT and me.go["prompt"] == "select_account"


@then("GitHub is given a challenge and sends me back to the console")
def challenged(me: SimpleNamespace) -> None:
    made = base64.urlsafe_b64encode(hashlib.sha256(me.verifiers[0].encode()).digest()).rstrip(b"=").decode()
    assert (me.go["code_challenge"], me.go["code_challenge_method"]) == (made, "S256")
    assert me.go["redirect_uri"] == f"{CONSOLE}/releases/approved"
    assert me.verifiers[0] not in me.answer.text and me.verifiers[0] not in repr(me.consents.rounds)


@then("nothing was asked of GitHub in my name")
def nothing_asked(ww: WaveWorld) -> None:
    assert mine(ww) == []


@then(parsers.parse('the press is refused with "{why}"'))
def press_refused(me: SimpleNamespace, why: str) -> None:
    assert (me.answer.status_code, me.answer.json()) == (409, {"refused": why})
    assert me.consents.rounds == {}


@then(parsers.parse('the return is refused with "{why}"'))
def return_refused(me: SimpleNamespace, why: str) -> None:
    assert me.answer.status_code == 409 and me.answer.json()["refused"].startswith(why)
    assert GRANTS in me.answer.text or "There is no approval" not in why


def last(me: SimpleNamespace) -> dict:
    assert me.answer.status_code == 200, me.answer.text
    return me.answer.json()["last"]


@then(parsers.parse('the wave\'s approval is "{state}", by "{login}"'))
def approved(ww: WaveWorld, me: SimpleNamespace, state: str, login: str) -> None:
    found = last(me)
    assert (found["wave"], found["state"], found["login"], found["said"]) == (ww.wave_id, state, login, "")
    assert found["url"] == f"https://github.com/{CONTROLPLANE}/actions/runs/5555"
    assert found["record"] == [{"login": login, "state": "approved", "comment": "Approved in the console"}]


@then(parsers.re(r'the wave\'s approval is "(?P<state>\w+)", with "(?P<why>.*)"'))
def ended(me: SimpleNamespace, state: str, why: str) -> None:
    found = last(me)
    assert found["state"] == state and found["said"].startswith(why) and bool(found["said"]) == bool(why), found


@then("GitHub got my approval of release-wave in run 5555, and nothing else in my name")
def got_approval(ww: WaveWorld, me: SimpleNamespace) -> None:
    assert [(c["method"], c["path"]) for c in mine(ww)] == [("GET", "/user"), ("POST", PENDING)]
    assert mine(ww)[1]["body"] == {"environment_ids": [72], "state": "approved", "comment": "Approved in the console"}
    trade = next(c["body"] for c in ww.gh.calls if c["path"] == TRADE)
    assert trade == {"client_id": CLIENT, "client_secret": SECRET, "code": CODE, "code_verifier": me.verifiers[0],
                     "redirect_uri": f"{CONSOLE}/releases/approved", "repository_id": "77"}


@then(parsers.parse('the log says "{said}"'))
def logged(ww: WaveWorld, said: str) -> None:
    assert [line for line in ww.rel.lines if line.endswith(said)]


@then("GitHub got no approval")
def got_none(ww: WaveWorld) -> None:
    assert [c for c in ww.gh.calls if (c["method"], c["path"]) == ("POST", PENDING)] == []


@then("GitHub got no code")
def got_no_code(ww: WaveWorld) -> None:
    assert [c for c in ww.gh.calls if c["path"] == TRADE] == []


@then("my grant was deleted, and is said to be gone")
def grant_gone(ww: WaveWorld, me: SimpleNamespace) -> None:
    basic = base64.b64encode(f"{CLIENT}:{SECRET}".encode()).decode()
    assert [(c["authorization"], c["body"]) for c in ww.gh.calls if c["path"] == GRANT] == \
        [(f"Basic {basic}", {"access_token": TOKEN})]
    assert last(me)["standing"] is False


@then(parsers.parse("my grant is said to be {how}"))
def grant_said(ww: WaveWorld, me: SimpleNamespace, how: str) -> None:
    ask(ww, me, "GET", "/console/releases/approval")
    assert last(me)["standing"] is (how == "standing")


@then(parsers.parse('the journal holds my address and "{login}", first "{first}" and then "{then_}"'))
def journaled(ww: WaveWorld, login: str, first: str, then_: str) -> None:
    rows = ww.rel.base.storage.events(HEAD)
    assert [(r["by"], r["login"], r["state"], r["wave"]) for r in rows] == \
        [(ME, login, first, ww.wave_id), (ME, login, then_, ww.wave_id)]


@then("no token, code or secret is in the log, the journal or an answer")
def nothing_leaked(ww: WaveWorld, me: SimpleNamespace) -> None:
    ask(ww, me, "GET", "/console/releases/approval")
    look(ww, me)
    kept = "\n".join([*ww.rel.lines, json.dumps(ww.rel.base.storage.events(HEAD)), *me.said, repr(me.consents.rounds),
                      repr(me.consents.outcomes)])
    assert "approval in the console" in kept
    assert me.verifiers and [s for s in (TOKEN, "ghr_x", CODE, SECRET, *me.verifiers) if s in kept] == []
    ask(ww, me, "GET", "/console/releases/approval")


@then("I find the same when I ask again")
def same_again(ww: WaveWorld, me: SimpleNamespace) -> None:
    before = me.answer.json()
    assert ask(ww, me, "GET", "/console/releases/approval").json() == before and before["last"]
    assert ask(ww, me, "GET", "/console/releases/approval", who=OTHER).json()["last"] is None


@then("it was busy with an approval, and is not any more")
def was_busy(ww: WaveWorld, me: SimpleNamespace) -> None:
    during, after = me.busy
    assert [(o["kind"], o["id"], o["state"]) for o in during["open"]] == [("approval", ww.wave_id, "approving")]
    assert after["busy"] is False


@then(parsers.parse('the older press ended after the newer one, as "{state}"'))
def older_ended(ww: WaveWorld, me: SimpleNamespace, state: str) -> None:
    assert (me.older.state, me.older.round) == (state, me.go["state"])
    asked = [c["path"] for c in ww.gh.calls if c["path"] in (TRADE, PENDING, GRANT) and c["method"] != "GET"]
    assert asked == [TRADE, PENDING, GRANT, TRADE, GRANT]


@then("it was busy with both approvals, and is not any more")
def was_busy_twice(ww: WaveWorld, me: SimpleNamespace) -> None:
    during, after = me.busy
    assert [(o["kind"], o["id"]) for o in during["open"]] == [("approval", ww.wave_id)] * 2
    assert after["busy"] is False


@then(parsers.parse('my last approval is the newer press, "{state}" and {how}'))
def newer_stands(ww: WaveWorld, me: SimpleNamespace, state: str, how: str) -> None:
    ask(ww, me, "GET", "/console/releases/approval")
    found = last(me)
    assert (found["round"], found["state"], found["standing"]) == (me.newer["state"], state, how == "standing")


@then(parsers.parse('the engine fails, and the wave\'s approval is "{state}"'))
def fails(ww: WaveWorld, me: SimpleNamespace, state: str) -> None:
    assert me.answer.status_code == 500
    ask(ww, me, "GET", "/console/releases/approval")
    assert last(me)["state"] == state and me.consents.finishing == {}


@then("I have no approval to look at")
def none_to_look_at(ww: WaveWorld, me: SimpleNamespace) -> None:
    assert ask(ww, me, "GET", "/console/releases/approval").json()["last"] is None
