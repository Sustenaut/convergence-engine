"""Releases a squad member approved in GitHub: pubrules' release workflow's run asks the engine,
which verifies it against a faked GitHub."""

from __future__ import annotations

import json
import re
from pathlib import Path

from fastapi.testclient import TestClient
from pytest_bdd import given, parsers, scenarios, then, when

from convergence.approvals import Ledger
from convergence.callers import Requester
from convergence.journals import Journals
from convergence.page import create_app
from convergence.releases import HEAD, SCHEMA, Release, Releases
from convergence.workflows import GitHubReads, Workflows

from .github_fake import FakeGitHub
from .world import SITE, World, answered

scenarios("releases.feature")

PUBRULES_SHA = "c" * 40
REPO = "Sustenaut/pubrel"
PLAN = "9" * 64
APPROVALS = f"/repos/{REPO}/actions/runs/4321/approvals"


def membership(login: str) -> str:
    return f"/orgs/Sustenaut/teams/package-release-squad/memberships/{login}"


class ReleaseWorld:
    def __init__(self, base: World) -> None:
        self.base, self.github, self.lines = base, FakeGitHub(), []
        reads = GitHubReads(self.github, lambda: "ghs_read")
        self.tokens: list[str] = []

        self.unmintable: set[str] = set()

        def actions(repository: str) -> str:
            if "approvals" in self.unmintable:
                raise RuntimeError("HTTP 422")
            self.tokens.append(f"actions:{repository}")
            return f"ghs_actions_{repository}"

        def members() -> str:
            if "members" in self.unmintable:
                raise RuntimeError("HTTP 422")
            self.tokens.append("members")
            return "ghs_members"
        self.releases = Releases(Workflows(reads), reads, actions, members,
                                 Ledger(base.storage, head=HEAD, name="release.json"),
                                 clock=lambda: base.now, log=self.lines.append)
        self.serve(self.releases)
        self.claims = {"repository": REPO, "repository_id": "99", "ref": "refs/heads/main",
                       "sub": f"repo:{REPO}:environment:release-pubrel", "event_name": "push",
                       "environment": "release-pubrel", "sha": "f" * 40,
                       "job_workflow_ref": "Sustenaut/pubrules/.github/workflows/release.yml@refs/tags/v0.60.0",
                       "job_workflow_sha": PUBRULES_SHA, "run_attempt": "1", "run_id": "4321"}
        self.approvals: list[dict] = []
        self.approvals_status = 200
        self.last_id = ""

    def serve(self, releases) -> None:
        b = self.base
        self.client = TestClient(create_app(b.engine, Journals(b.storage), b.approvals, b.callers, site=SITE,
                                            key=b"k" * 32, clock=lambda: b.now, releases=releases))

    def headers(self, **changed) -> dict:
        return {"Authorization": f"Bearer {self.base.token(**{**self.claims, **changed})}",
                "Content-Type": "application/json"}

    def post(self, body=None, raw: bytes | None = None):
        self.github.answer("GET", APPROVALS, self.approvals_status,
                           self.approvals if self.approvals_status == 200 else None)
        response = answered(self.base.ctx, self.client.post(
            "/releases", content=raw if raw is not None else json.dumps(body), headers=self.headers()))
        if response.status_code == 201:
            self.last_id = response.json()["id"]
        return response

    def events(self) -> list[dict]:
        return self.base.storage.events(HEAD)


@given("pubrules' release workflow runs at v0.60.0 on pubrules' main", target_fixture="rel")
def release_world(ctx, tmp_path: Path) -> ReleaseWorld:
    base = World(tmp_path)
    base.ctx = ctx
    world = ReleaseWorld(base)
    world.github.answer("GET", "/repos/Sustenaut/pubrules/git/ref/tags/v0.60.0", 200,
                        {"object": {"type": "commit", "sha": PUBRULES_SHA}})
    world.github.answer("GET", f"/repos/Sustenaut/pubrules/compare/main...{PUBRULES_SHA}", 200,
                        {"status": "identical"})
    return world


def _entry(login: str | None, state: str, environment: str) -> dict:
    return {"state": state, "comment": "", "environments": [{"name": environment}, "x"],
            "user": {"login": login} if login else {}}


@given(parsers.re(r'the run 4321 of Sustenaut/pubrel in the environment "(?P<env>[^"]+)" was approved by "(?P<login>[^"]+)"'))
def approved_by(rel: ReleaseWorld, env: str, login: str) -> None:
    rel.approvals.append(_entry(login, "approved", env))


@given(parsers.re(r'"(?P<login>[^"]+)" (?P<state>approved|rejected|also approved) the run in the environment "(?P<env>[^"]+)"'))
def other_entry(rel: ReleaseWorld, login: str, state: str, env: str) -> None:
    rel.approvals.append(_entry(login, state.removeprefix("also "), env))


@given("nobody approved the run")
def nobody(rel: ReleaseWorld) -> None:
    rel.approvals.clear()


@given("the approval names no login")
def no_login(rel: ReleaseWorld) -> None:
    rel.approvals[:] = [_entry(None, "approved", "release-pubrel"), "not an entry"]


@given(parsers.re(r'"(?P<login>[^"]+)" is an active member of package-release-squad'))
def active_member(rel: ReleaseWorld, login: str) -> None:
    rel.github.answer("GET", membership(login), 200, {"state": "active", "role": "member"})


@given(parsers.re(r'"(?P<login>[^"]+)" is not a member of package-release-squad'))
def not_member(rel: ReleaseWorld, login: str) -> None:
    del rel.github.routes[("GET", membership(login))]


@given(parsers.re(r'"(?P<login>[^"]+)" is a pending member of package-release-squad'))
def pending_member(rel: ReleaseWorld, login: str) -> None:
    rel.github.answer("GET", membership(login), 200, {"state": "pending"})


CHANGED = {
    "the event workflow_dispatch": {"event_name": "workflow_dispatch"},
    "pubrules' audit workflow": {"job_workflow_ref": "Sustenaut/pubrules/.github/workflows/audit.yml@refs/tags/v0.60.0"},
    "the event pull_request": {"event_name": "pull_request"},
    "a ref off main": {"ref": "refs/heads/feature"},
    "another environment": {"environment": "release-pubint"},
    "no environment": {"environment": None},
    "the sub of another environment": {"sub": f"repo:{REPO}:environment:release-pubint"},
    "an immutable sub": {"repository_owner_id": "343693649",
                         "sub": "repo:Sustenaut@343693649/pubrel@99:environment:release-pubrel"},
    "an immutable sub of another repository id": {
        "repository_owner_id": "343693649",
        "sub": "repo:Sustenaut@343693649/pubrel@100:environment:release-pubrel"},
    "an immutable sub of another environment": {
        "repository_owner_id": "343693649",
        "sub": "repo:Sustenaut@343693649/pubrel@99:environment:release-pubint"},
    "an immutable sub without its owner's id": {
        "sub": "repo:Sustenaut@343693649/pubrel@99:environment:release-pubrel"},
}


@given(parsers.re(r"the release run's token has (?P<changed>.+)"))
def token_has(rel: ReleaseWorld, changed: str) -> None:
    rel.claims.update(CHANGED[changed])


@given("the release run's token is of attempt 2")
def attempt_two(rel: ReleaseWorld) -> None:
    rel.claims["run_attempt"] = "2"


@when(parsers.parse('the release run asks for a release of "{package}"'))
def asks(rel: ReleaseWorld, package: str) -> None:
    rel.post({"package": package, "plan_sha256": PLAN})


@given(parsers.parse('the release run asked for a release of "{package}"'))
def asked(rel: ReleaseWorld, package: str) -> None:
    assert rel.post({"package": package, "plan_sha256": PLAN}).status_code == 201


BODIES = {"a list": [], 'the package "Pub Rel"': {"package": "Pub Rel", "plan_sha256": PLAN},
          "a plan that is not a sha256": {"package": "pubrel", "plan_sha256": "abc"}}
RAW = {"text that is not JSON": b"nope", "20 KB": b"x" * 20000}


@when(parsers.parse("the release run posts {body}"))
def posts(rel: ReleaseWorld, body: str) -> None:
    rel.post(BODIES.get(body), RAW.get(body))


@then(parsers.parse('the release is "{state}", approved by "{login}", to be signed with "{key}"'))
def release_is(rel: ReleaseWorld, state: str, login: str, key: str) -> None:
    found = json.loads(rel.base.ctx.answer.body)
    assert (found["state"], found["approver"], found["key"]) == (state, login, key)
    assert found["package"] == "pubrel" and found["plan_sha256"] == PLAN and found["approved_sha"] == "f" * 40
    assert "@" not in json.dumps(found)


@then(parsers.parse('the release is "{state}", saying "{reason}"'))
def release_refused(rel: ReleaseWorld, state: str, reason: str) -> None:
    found = json.loads(rel.base.ctx.answer.body)
    assert (found["state"], found["reason"]) == (state, reason)
    assert "note" not in found


@then("the release's note says it is released from a laptop for now")
def note(rel: ReleaseWorld) -> None:
    assert "pubrel prepare" in json.loads(rel.base.ctx.answer.body)["note"]


@then(parsers.parse('the approvals were read with an actions-read token for "{repo}" alone'))
def approvals_token(rel: ReleaseWorld, repo: str) -> None:
    (read,) = [c for c in rel.github.calls if c["path"] == APPROVALS]
    assert read["authorization"] == f"Bearer ghs_actions_{repo}" and f"actions:{repo}" in rel.tokens


@then("the squad was read with a members-read token")
def members_token(rel: ReleaseWorld) -> None:
    (read,) = [c for c in rel.github.calls if c["path"] == membership("Schryer")]
    assert read["authorization"] == "Bearer ghs_members"


@then(parsers.re(r"the release journal holds (?P<states>\".*)"))
def journal_holds(rel: ReleaseWorld, states: str) -> None:
    events = rel.events()
    assert [e["state"] for e in events] == re.findall(r'"([^"]+)"', states)
    assert all(e["schema"] == "convergence-release/1" for e in events)


@then("the release journal holds nothing")
def journal_empty(rel: ReleaseWorld) -> None:
    assert rel.events() == []


@then("the release journal records the approved sha, the run, its attempt and the plan")
def journal_records(rel: ReleaseWorld) -> None:
    last = rel.events()[-1]
    assert (last["approved_sha"], last["run_id"], last["run_attempt"], last["plan_sha256"]) == ("f" * 40, "4321", "1", PLAN)
    assert last["key_ring"] == "release-keys" and last["key"] == "release-pubrel-schryer"
    assert last["requester"]["job_workflow_sha"] == PUBRULES_SHA


@then(parsers.parse('the release journal\'s last event names the approver "{login}"'))
def journal_approver(rel: ReleaseWorld, login: str) -> None:
    assert rel.events()[-1]["approver"] == login


@when("the release run reads its release")
def reads_own(rel: ReleaseWorld) -> None:
    answered(rel.base.ctx, rel.client.get(f"/releases/{rel.last_id}", headers=rel.headers()))


@when("another run reads that release")
def reads_other(rel: ReleaseWorld) -> None:
    answered(rel.base.ctx, rel.client.get(f"/releases/{rel.last_id}", headers=rel.headers(run_id="999")))


@when(parsers.parse('the release run reads the release "{id_}"'))
def reads_id(rel: ReleaseWorld, id_: str) -> None:
    answered(rel.base.ctx, rel.client.get(f"/releases/{id_}", headers=rel.headers()))


@then(parsers.parse('there is 1 release, and the journal holds {states}'))
def one_release(rel: ReleaseWorld, states: str) -> None:
    assert len(rel.releases.releases) == 1
    journal_holds(rel, states)


@then("there are no releases")
def no_releases(rel: ReleaseWorld) -> None:
    assert rel.releases.releases == {}


@then(parsers.parse("there are {count:d} releases"))
def count_releases(rel: ReleaseWorld, count: int) -> None:
    assert len(rel.releases.releases) == count


@given("GitHub answers 502 to the run's approvals")
def approvals_down(rel: ReleaseWorld) -> None:
    rel.approvals_status = 502


@given("GitHub answers the run's approvals again")
def approvals_back(rel: ReleaseWorld) -> None:
    rel.approvals_status = 200


@given("the release journal refuses")
def journal_refuses(rel: ReleaseWorld) -> None:
    rel.base.storage.refuse_writes = True


@given("the release journal refuses after its first event")
def journal_refuses_later(rel: ReleaseWorld) -> None:
    rel.base.storage.refuse_upload(2)


@then("the engine's log says the release's outcome was not journaled")
def log_says(rel: ReleaseWorld) -> None:
    assert any("was not journaled" in line for line in rel.lines)


@given(parsers.parse('an earlier engine journaled a "{state}" release'))
def earlier_engine(rel: ReleaseWorld, state: str) -> None:
    earlier = Ledger(rel.base.storage, head=HEAD, name="release.json")
    earlier.load()
    earlier.append({"schema": SCHEMA, "id": "earlier", "state": state})


@given("the engine has restarted")
def restarted(rel: ReleaseWorld) -> None:
    old = rel.releases
    rel.releases = Releases(old.workflows, old.github, old.actions_token, old.members_token,
                            Ledger(rel.base.storage, head=HEAD, name="release.json"), clock=old.clock, log=old.log)
    rel.releases.start()
    rel.serve(rel.releases)


@given("the engine has verified 200 releases of other runs")
def many(rel: ReleaseWorld) -> None:
    for n in range(200):
        other = Requester("github", REPO, repository=REPO, repository_id="99", run_id=str(10_000 + n))
        rel.releases.releases[f"r{n}"] = Release(f"r{n}", other, "pubrel", PLAN, rel.base.now, state="verified")


@given("the engine verifies no releases")
def no_engine_releases(rel: ReleaseWorld) -> None:
    rel.serve(None)


@given(parsers.parse("the {which} token cannot be minted"))
def unmintable(rel: ReleaseWorld, which: str) -> None:
    rel.unmintable.add(which)


@given(parsers.parse("the {which} token can be minted again"))
def mintable(rel: ReleaseWorld, which: str) -> None:
    rel.unmintable.discard(which)
