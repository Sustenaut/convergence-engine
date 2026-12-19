"""Audit commits: pubrules' audit workflow's run asks the engine to commit a labelled pull
request's quality audit report, against a faked GitHub."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from pathlib import Path

from fastapi.testclient import TestClient
from pytest_bdd import given, parsers, scenarios, then, when

from convergence.approvals import Ledger
from convergence.audits import HEAD, SCHEMA, AuditCommits
from convergence.journals import Journals
from convergence.page import create_app
from convergence.workflows import GitHubReads, Workflows

from .github_fake import FakeGitHub
from .world import SA_TOKEN, SITE, World, answered

scenarios("audits.feature")

PUBRULES_SHA = "c" * 40
TAG_OBJECT = "7" * 40
HEAD_SHA = "a" * 40
OLDER = "b" * 40
REPO = "Sustenaut/pubrel"
BRANCH = "feature/x"
CONTENTS = f"/repos/{REPO}/contents/audit/pubrel-0.9.3.md"


def report(commit: str | None, extra: str = "") -> str:
    front = f"commit: {commit}\n" if commit else ""
    return f"---\npackage: pubrel\nversion: 0.9.3\n{front}---\n\n# Quality audit: pubrel 0.9.3\n{extra}"


class AuditWorld:
    def __init__(self, base: World) -> None:
        self.base, self.github = base, FakeGitHub()
        self.lines: list[str] = []
        reads = GitHubReads(self.github, lambda: "ghs_read")

        self.unmintable = False

        def token(repository: str) -> str:
            if self.unmintable:
                raise RuntimeError("HTTP 422")
            self.github.minted.append(repository)
            return f"ghs_audit_{repository}"
        self.audits = AuditCommits(Workflows(reads), reads, token, Ledger(base.storage, head=HEAD,
                                                                          name="audit-commit.json"),
                                   clock=lambda: base.now, log=self.lines.append)
        self.serve(self.audits)
        self.claims = {"repository": REPO, "repository_id": "99", "ref": "refs/pull/7/merge",
                       "sub": f"repo:{REPO}:pull_request", "event_name": "pull_request",
                       "job_workflow_ref": "Sustenaut/pubrules/.github/workflows/audit.yml@refs/tags/v0.60.0",
                       "job_workflow_sha": PUBRULES_SHA, "run_attempt": "1", "run_id": "4321"}
        self.content_sha: str | None = None
        self.pull = {"state": "open", "labels": [{"name": "release-pubrel"}, {"name": "enhancement"}],
                     "head": {"sha": HEAD_SHA, "ref": BRANCH, "repo": {"full_name": REPO}}}

    def serve(self, audits) -> None:
        b = self.base
        self.client = TestClient(create_app(b.engine, Journals(b.storage), b.approvals, b.callers, site=SITE,
                                            key=b"k" * 32, clock=lambda: b.now, audits=audits))

    def token(self) -> str:
        return self.base.token(**self.claims)

    def post(self, body=None, raw: bytes | None = None, bearer: str | None = None):
        self.github.answer("GET", f"/repos/{REPO}/pulls/7", 200, self.pull)
        response = self.client.post("/audit-commits", content=raw if raw is not None else json.dumps(body),
                                    headers={"Authorization": f"Bearer {bearer or self.token()}",
                                             "Content-Type": "application/json"})
        return answered(self.base.ctx, response)

    def events(self) -> list[dict]:
        return self.base.storage.events(HEAD)


@given("pubrules' audit workflow runs at v0.60.0 on pubrules' main", target_fixture="audit")
def audit_world(ctx, tmp_path: Path) -> AuditWorld:
    base = World(tmp_path)
    base.ctx = ctx
    world = AuditWorld(base)
    world.github.answer("GET", "/repos/Sustenaut/pubrules/git/ref/tags/v0.60.0", 200,
                        {"object": {"type": "commit", "sha": PUBRULES_SHA}})
    world.github.answer("GET", f"/repos/Sustenaut/pubrules/compare/main...{PUBRULES_SHA}", 200,
                        {"status": "behind"})
    world.github.answer("PUT", CONTENTS, 201, {"commit": {"sha": "d" * 40}})
    return world


@given(parsers.parse('the pull request {repo}#{number:d} is open with the head "{head}" and the label "{label}"'))
def pull_open(audit: AuditWorld, repo: str, number: int, head: str, label: str) -> None:
    assert (repo, number, head, label) == (REPO, 7, HEAD_SHA, "release-pubrel")


def _ask(audit: AuditWorld, path: str, audited: str) -> None:
    commit = {"the head": HEAD_SHA, "an older commit": OLDER, "no commit at all": None,
              "no front matter": None}[audited]
    content = "# A report\n" if audited == "no front matter" else report(commit)
    body = {"pr": 7, "head_sha": HEAD_SHA, "path": path, "content": content,
            "content_sha256": audit.content_sha or hashlib.sha256(content.encode()).hexdigest()}
    audit.post(body)


@when(parsers.re(r'the audit run asks to commit "(?P<path>[^"]+)" audited at (?P<audited>the head|an older commit|no commit at all|no front matter)'))
def asks(audit: AuditWorld, path: str, audited: str) -> None:
    _ask(audit, path, audited)


@then(parsers.parse('the engine wrote "{path}" to the branch "{branch}" with a token for "{repo}" alone'))
def wrote(audit: AuditWorld, path: str, branch: str, repo: str) -> None:
    (write,) = audit.github.writes()
    assert write["method"] == "PUT" and write["path"] == f"/repos/{REPO}/contents/{path}"
    assert write["operation"] == "open-pr" and write["plugin"] == "github.edit-pr"
    assert write["body"]["branch"] == branch
    assert base64.b64decode(write["body"]["content"]).decode() == report(HEAD_SHA)
    assert write["authorization"] == f"Bearer ghs_audit_{repo}" and audit.github.minted == [repo]
    assert "Committed by the convergence engine for https://github.com/Sustenaut/pubrel/actions/runs/4321" \
        in write["body"]["message"]


@then("the write named no blob")
def no_blob(audit: AuditWorld) -> None:
    assert "sha" not in audit.github.writes()[0]["body"]


@then(parsers.parse('the write named the blob "{blob}"'))
def named_blob(audit: AuditWorld, blob: str) -> None:
    assert audit.github.writes()[0]["body"]["sha"] == blob


@then("the engine wrote nothing")
def wrote_nothing(audit: AuditWorld) -> None:
    assert audit.github.writes() == []


@then(parsers.re(r"the audit journal holds (?P<outcomes>\".*)"))
def journal_holds(audit: AuditWorld, outcomes: str) -> None:
    events = audit.events()
    assert [e["outcome"] for e in events] == re.findall(r'"([^"]+)"', outcomes)
    assert all(e["schema"] == "convergence-audit-commit/1" for e in events)


@then("the audit journal holds nothing")
def journal_empty(audit: AuditWorld) -> None:
    assert audit.events() == []


@then(parsers.re(r"the audit journal's run records (?P<names>.+)"))
def journal_run(audit: AuditWorld, names: str) -> None:
    run = audit.events()[-1]["run"]
    for name in re.findall(r'"([^"]+)"', names):
        assert run[name] == audit.claims[name]


@given("the branch already holds that report")
def holds_report(audit: AuditWorld) -> None:
    audit.github.answer("GET", f"{CONTENTS}?ref=feature%2Fx", 200,
                        {"sha": "same", "content": base64.b64encode(report(HEAD_SHA).encode()).decode()})


@given(parsers.parse('the branch holds an older report with the blob "{blob}"'))
def holds_older(audit: AuditWorld, blob: str) -> None:
    audit.github.answer("GET", f"{CONTENTS}?ref=feature%2Fx", 200,
                        {"sha": blob, "content": base64.b64encode(report(OLDER).encode()).decode()})


@given("pubrules' tag v0.60.0 is annotated")
def annotated(audit: AuditWorld) -> None:
    audit.github.answer("GET", "/repos/Sustenaut/pubrules/git/ref/tags/v0.60.0", 200,
                        {"object": {"type": "tag", "sha": TAG_OBJECT}})
    audit.github.answer("GET", f"/repos/Sustenaut/pubrules/git/tags/{TAG_OBJECT}", 200,
                        {"object": {"type": "commit", "sha": PUBRULES_SHA}})


@given("the audit run's token names the tag object as its workflow sha")
def names_tag_object(audit: AuditWorld) -> None:
    audit.claims["job_workflow_sha"] = TAG_OBJECT


@given("pubrules' tag v0.60.0 is annotated, but its tag object is gone")
def annotated_gone(audit: AuditWorld) -> None:
    audit.github.answer("GET", "/repos/Sustenaut/pubrules/git/ref/tags/v0.60.0", 200,
                        {"object": {"type": "tag", "sha": TAG_OBJECT}})



@given("pubrules' tag v0.60.0 is annotated, but its tag object points at a tree")
def annotated_tree(audit: AuditWorld) -> None:
    audit.github.answer("GET", "/repos/Sustenaut/pubrules/git/ref/tags/v0.60.0", 200,
                        {"object": {"type": "tag", "sha": TAG_OBJECT}})
    audit.github.answer("GET", f"/repos/Sustenaut/pubrules/git/tags/{TAG_OBJECT}", 200,
                        {"object": {"type": "tree", "sha": PUBRULES_SHA}})

CHANGED = {
    "the workflow of another repository": {"job_workflow_ref": "Sustenaut/pubrel/.github/workflows/audit.yml@refs/tags/v0.60.0"},
    "another of pubrules' workflows": {"job_workflow_ref": "Sustenaut/pubrules/.github/workflows/release.yml@refs/tags/v0.60.0"},
    "pubrules' workflow on a branch": {"job_workflow_ref": "Sustenaut/pubrules/.github/workflows/audit.yml@refs/heads/main"},
    "pubrules' workflow at a tag not a version": {"job_workflow_ref": "Sustenaut/pubrules/.github/workflows/audit.yml@refs/tags/latest"},
    "a workflow sha that is not a commit id": {"job_workflow_sha": "main"},
    "a workflow sha the tag does not name": {"job_workflow_sha": "e" * 40},
    "the event push": {"event_name": "push"},
    "names another pull request": {"ref": "refs/pull/8/merge"},
    "'s sub is another": {"sub": f"repo:{REPO}:environment:release-pubrel"},
    "an immutable sub": {"repository_owner_id": "343693649",
                         "sub": "repo:Sustenaut@343693649/pubrel@99:pull_request"},
    "'s immutable sub is another": {"repository_owner_id": "343693649",
                                    "sub": "repo:Sustenaut@343693649/pubrel@100:pull_request"},
}


@given(parsers.re(r"the audit run's token has (?P<changed>.+)"))
def token_has(audit: AuditWorld, changed: str) -> None:
    audit.claims.update(CHANGED[changed])


@given(parsers.re(r"the audit run's token(?P<changed> names another pull request|'s sub is another|'s immutable sub is another)"))
def token_names(audit: AuditWorld, changed: str) -> None:
    audit.claims.update(CHANGED[changed.strip()])


@given("pubrules' v0.60.0 is not on its main")
def not_on_main(audit: AuditWorld) -> None:
    audit.github.answer("GET", f"/repos/Sustenaut/pubrules/compare/main...{PUBRULES_SHA}", 200, {"status": "diverged"})


@given("pubrules has no tag v0.60.0")
def no_tag(audit: AuditWorld) -> None:
    del audit.github.routes[("GET", "/repos/Sustenaut/pubrules/git/ref/tags/v0.60.0")]


@given("the request's content sha256 is another")
def other_sha(audit: AuditWorld) -> None:
    audit.content_sha = "0" * 64


@given("nothing else")
def nothing_else() -> None:
    pass


@given("the pull request is closed")
def pr_closed(audit: AuditWorld) -> None:
    audit.pull["state"] = "closed"


@given("the pull request comes from a fork")
def pr_fork(audit: AuditWorld) -> None:
    audit.pull["head"]["repo"] = {"full_name": "someone/pubrel"}


@given("the pull request's head has moved")
def head_moved(audit: AuditWorld) -> None:
    audit.pull["head"]["sha"] = OLDER


@given("the pull request has lost its label")
def lost_label(audit: AuditWorld) -> None:
    audit.pull["labels"] = [{"name": "enhancement"}, "not a label"]


@given("the pull request does not exist")
def no_pr(audit: AuditWorld) -> None:
    audit.pull = None


BODIES = {
    "a list": [],
    'with the pull request "7"': {"pr": "7"},
    "with the pull request 0": {"pr": 0},
    "with a short head sha": {"pr": 7, "head_sha": "abc"},
    "without content": {"pr": 7, "head_sha": HEAD_SHA, "path": "audit/pubrel-0.9.3.md"},
    "with 300 KB of content": {"pr": 7, "head_sha": HEAD_SHA, "path": "audit/pubrel-0.9.3.md",
                               "content": "x" * 300_000, "content_sha256": "0" * 64},
}


@when(parsers.parse("the audit run posts the body {body}"))
def posts_body(audit: AuditWorld, body: str) -> None:
    audit.post(BODIES[body])


@when(parsers.re(r"the audit run posts (?P<raw>text that is not JSON|600 KB)"))
def posts_raw(audit: AuditWorld, raw: str) -> None:
    audit.post(raw=b"nope" if raw == "text that is not JSON" else b"x" * 600_000)


@given("GitHub refuses the write as a conflict")
def write_conflict(audit: AuditWorld) -> None:
    audit.github.answer("PUT", CONTENTS, 409, {"message": "sha does not match"})


@given("GitHub refuses the write")
def write_refused(audit: AuditWorld) -> None:
    audit.github.answer("PUT", CONTENTS, 422, {"message": "Invalid request"})


@given("the audit journal refuses")
def journal_refuses(audit: AuditWorld) -> None:
    audit.base.storage.refuse_writes = True


@given("the audit journal refuses after its first event")
def journal_refuses_later(audit: AuditWorld) -> None:
    audit.base.storage.refuse_upload(2)


@then("the engine's log says the outcome was not journaled")
def log_says(audit: AuditWorld) -> None:
    assert any("its outcome was not journaled" in line for line in audit.lines)


@given(parsers.re(r"GitHub (?P<fails>cannot be reached|answers 502|answers 429|answers (?P<code>4\d\d) to pubrules' tag)"))
def github_fails(audit: AuditWorld, fails: str, code: str | None) -> None:
    if fails == "cannot be reached":
        audit.github.unreachable = True
    elif code:
        audit.github.answer("GET", "/repos/Sustenaut/pubrules/git/ref/tags/v0.60.0", int(code), {"message": "no"})
    else:
        audit.github.answer("GET", "/repos/Sustenaut/pubrules/git/ref/tags/v0.60.0", int(fails[-3:]), None)


@when(parsers.parse('the ServiceAccount integrations:app asks to commit "{path}"'))
def account_asks(audit: AuditWorld, path: str) -> None:
    audit.post({"pr": 7, "path": path}, bearer=SA_TOKEN)


@given(parsers.parse('an earlier engine journaled a "{outcome}" audit commit'))
def earlier_engine(audit: AuditWorld, outcome: str) -> None:
    earlier = Ledger(audit.base.storage, head=HEAD, name="audit-commit.json")
    earlier.load()
    earlier.append({"schema": SCHEMA, "outcome": outcome})


@given("the engine has restarted")
def restarted(audit: AuditWorld) -> None:
    old = audit.audits
    audit.audits = AuditCommits(old.workflows, old.github, old.token,
                                Ledger(audit.base.storage, head=HEAD, name="audit-commit.json"),
                                clock=old.clock, log=old.log)
    audit.audits.start()
    audit.serve(audit.audits)


@given("the engine commits no audit reports")
def no_audits(audit: AuditWorld) -> None:
    audit.serve(None)


@when(parsers.parse("a run of a pull request asks for a {kind}"))
def pr_run_asks(audit: AuditWorld, kind: str) -> None:
    body = {"gate": {"kind": "gate", "plan": "x"}, "fulfil": {"kind": "fulfil", "unit": "notifier"},
            "check": {"kind": "check", "unit": "notifier"}}[kind]
    token = audit.base.token(ref="refs/pull/7/merge")
    answered(audit.base.ctx, audit.client.post("/requests", content=json.dumps(body),
                                               headers={"Authorization": f"Bearer {token}",
                                                        "Content-Type": "application/json"}))


@then(parsers.parse('the audit commit is "{state}"'))
def commit_state(audit: AuditWorld, state: str) -> None:
    found = json.loads(audit.base.ctx.answer.body)
    assert found["state"] == state
    if state == "committed":
        assert found["commit"] == "d" * 40


@given("the audit token cannot be minted")
def audit_unmintable(audit: AuditWorld) -> None:
    audit.unmintable = True
