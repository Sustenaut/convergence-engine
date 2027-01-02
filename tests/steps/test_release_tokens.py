"""Release tokens: pubrel's release job asks the engine for the release App's token, against a
faked GitHub."""

from __future__ import annotations

import json
import re
from pathlib import Path

from fastapi.testclient import TestClient
from integrations.calls import Refused as NoToken
from pytest_bdd import given, parsers, scenarios, then, when

from convergence.approvals import Ledger
from convergence.callers import Callers, GitHubOIDC, TokenReview
from convergence.journals import Journals
from convergence.page import create_app
from convergence.release_tokens import HEAD, SCHEMA, ReleaseTokens
from convergence.workflows import GitHubReads

from .github_fake import FakeGitHub
from .world import SA_TOKEN, SITE, World, answered

scenarios("release_tokens.feature")

PUBREL_SHA = "c" * 40
REPO = "Sustenaut/pubbase"
WORKFLOW = "Sustenaut/pubrel/.github/workflows/release.yml"
COMPARE = f"/repos/Sustenaut/pubrel/compare/main...{PUBREL_SHA}"


class ReleaseWorld:
    def __init__(self, base: World) -> None:
        self.base, self.github, self.lines = base, FakeGitHub(), []
        self.fails: Exception | None = None
        self.claims = {"repository": REPO, "repository_id": "99", "ref": "refs/heads/main",
                       "sub": f"repo:{REPO}:ref:refs/heads/main", "event_name": "push",
                       "job_workflow_ref": f"{WORKFLOW}@{PUBREL_SHA}", "job_workflow_sha": PUBREL_SHA,
                       "run_attempt": "1", "run_id": "4321"}
        # A second owner's runs may ask the engine too, which a setting allows.
        self.callers = Callers(GitHubOIDC(base.keys.fetch, SITE, ("Sustenaut", "other"), clock=lambda: base.now),
                               TokenReview(base.cluster.post, SITE, ("integrations:app",)))
        self.restart()

    def mint(self, repository: str) -> dict[str, str]:
        if self.fails:
            raise self.fails
        self.github.minted.append(repository)
        return {"token": "ghs_release", "expires_at": "2027-01-02T11:00:00Z"}

    def restart(self) -> None:
        tokens = ReleaseTokens(GitHubReads(self.github, lambda: "ghs_read"), self.mint,
                               Ledger(self.base.storage, head=HEAD, name="release-token.json"), "sustenaut-release",
                               clock=lambda: self.base.now, log=self.lines.append)
        tokens.start()
        self.serve(tokens)

    def serve(self, tokens: ReleaseTokens | None) -> None:
        b = self.base
        self.client = TestClient(create_app(b.engine, Journals(b.storage), b.approvals, self.callers, site=SITE,
                                            key=b"k" * 32, clock=lambda: b.now, release_tokens=tokens))

    def post(self, bearer: str | None = None):
        return answered(self.base.ctx, self.client.post("/release-tokens", headers={
            "Authorization": f"Bearer {bearer or self.base.token(**self.claims)}"}))

    def events(self) -> list[dict]:
        return self.base.storage.events(HEAD)


@given("pubrel's release workflow runs for a push to main of Sustenaut/pubbase", target_fixture="release")
def release_world(ctx, tmp_path: Path) -> ReleaseWorld:
    base = World(tmp_path)
    base.ctx = ctx
    world = ReleaseWorld(base)
    world.github.answer("GET", COMPARE, 200, {"status": "behind"})
    return world


CHANGED = {
    "the workflow from pubrel's main": {"job_workflow_ref": f"{WORKFLOW}@refs/heads/main"},
    "the environment release-app": {"environment": "release-app", "sub": f"repo:{REPO}:environment:release-app"},
    "the event pull_request": {"event_name": "pull_request"},
    "the event workflow_dispatch": {"event_name": "workflow_dispatch"},
    "another branch": {"ref": "refs/heads/feature"},
    "a tag": {"ref": "refs/tags/v1.0.0"},
    "another environment": {"environment": "staging"},
    "another owner's repository": {"repository": "other/pubbase", "repository_owner": "other"},
    "a workflow of its own": {"job_workflow_ref": f"{REPO}/.github/workflows/release.yml@{PUBREL_SHA}"},
    "another of pubrel's workflows": {"job_workflow_ref": f"Sustenaut/pubrel/.github/workflows/ci.yml@{PUBREL_SHA}"},
    "pubrel's workflow at a tag": {"job_workflow_ref": f"{WORKFLOW}@refs/tags/v0.13.0"},
    "pubrel's workflow at another commit's name": {"job_workflow_ref": f"{WORKFLOW}@{'d' * 40}"},
    "a workflow sha that is not a commit id": {"job_workflow_ref": f"{WORKFLOW}@main", "job_workflow_sha": "main"},
}


@given(parsers.re(r"the release job's token has (?P<changed>.+)"))
def token_has(release: ReleaseWorld, changed: str) -> None:
    release.claims.update(CHANGED[changed])


@given(parsers.parse("GitHub says pubrel's commit is {compared}"))
def commit_is(release: ReleaseWorld, compared: str) -> None:
    if compared == "unknown":
        del release.github.routes[("GET", COMPARE)]
    else:
        release.github.answer("GET", COMPARE, 200, {"status": compared})


@given(parsers.parse('GitHub will not mint the token, saying "{said}"'))
def will_not_mint(release: ReleaseWorld, said: str) -> None:
    release.fails = NoToken("github.app-token", "mint-in-app", said)


@given("the engine has no release key")
def no_key(release: ReleaseWorld) -> None:
    release.fails = FileNotFoundError("/var/run/secrets/release-app/app-key")


@given("GitHub cannot be reached")
def unreachable(release: ReleaseWorld) -> None:
    release.github.unreachable = True


@given("the release token journal refuses")
def journal_refuses(release: ReleaseWorld) -> None:
    release.base.storage.refuse_writes = True


@given("the release token journal refuses after its first event")
def journal_refuses_later(release: ReleaseWorld) -> None:
    release.base.storage.refuse_upload(2)


@given("the engine gives no release tokens")
def gives_none(release: ReleaseWorld) -> None:
    release.serve(None)


@given("the release job has asked for a token, and the engine has restarted")
def asked_then_restarted(release: ReleaseWorld) -> None:
    assert release.post().status_code == 201
    release.restart()


@when("the release job asks for a token")
def asks(release: ReleaseWorld) -> None:
    release.post()


@when("the ServiceAccount integrations:app asks for a release token")
def account_asks(release: ReleaseWorld) -> None:
    release.post(bearer=SA_TOKEN)


@then(parsers.parse('the engine minted a token for "{repository}" alone'))
def minted_for(release: ReleaseWorld, repository: str) -> None:
    assert release.github.minted == [repository]


@then("the engine minted nothing")
def minted_nothing(release: ReleaseWorld) -> None:
    assert release.github.minted == []


@then(parsers.re(r"the release token journal holds (?P<outcomes>\".*)"))
def journal_holds(release: ReleaseWorld, outcomes: str) -> None:
    events = release.events()
    assert [e["outcome"] for e in events] == re.findall(r'"([^"]+)"', outcomes)
    assert all(e["schema"] == SCHEMA for e in events)
    assert [e["previous"] is None for e in events] == [True] + [False] * (len(events) - 1)


@then("the release token journal holds nothing")
def journal_empty(release: ReleaseWorld) -> None:
    assert release.events() == []


@then("the journal's events name the run")
def journal_names_run(release: ReleaseWorld) -> None:
    for event in release.events():
        assert (event["run"]["repository"], event["run"]["run_id"]) == (REPO, "4321")


@then("neither the journal nor the log holds the token")
def token_nowhere(release: ReleaseWorld) -> None:
    assert release.lines and "ghs_" not in json.dumps(release.events()) + "\n".join(release.lines)


@then("the engine's log says the release token's outcome was not journaled")
def log_says(release: ReleaseWorld) -> None:
    assert any("its outcome was not journaled" in line for line in release.lines)
