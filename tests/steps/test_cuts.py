"""A verified release cut by a Job of its own, and its pull request merged (cuts.py): the
cluster is a stand-in that keeps what it was asked to make, GitHub the suite's fake, and
the Job's calls are made here as its script makes them."""

from __future__ import annotations

import base64
import json

from pytest_bdd import given, parsers, scenarios, then, when

from convergence.cuts import Cuts
from convergence.workflows import GitHubReads

from . import test_releases, test_signing
from .test_releases import PLAN, REPO
from .test_signing import SignWorld, security_claim
from .world import SITE, answered

# The release and signing worlds' steps, shared: pytest-bdd keeps each step as a fixture of its module.
for module in (test_releases, test_signing):
    globals().update({name: value for name, value in vars(module).items() if name.startswith("pytestbdd_")})

scenarios("cuts.feature")

PUBLET = "corpus/publets/pkg.pubrel/publet.json"
PULLS = f"/repos/{REPO}/pulls"


class Kube:
    """The API server, as the engine makes a cut Job and its Secret and reads the Job back."""

    def __init__(self) -> None:
        self.made: list[dict] = []
        self.jobs: dict[tuple[str, str], dict] = {}
        self.refuse = ""

    def create(self, manifest: dict) -> dict:
        if self.refuse:
            raise RuntimeError(self.refuse)
        meta = manifest["metadata"]
        made = {**manifest, "metadata": {**meta, "uid": f"uid-{len(self.made) + 1}"}}
        self.made.append(manifest)
        if manifest["kind"] == "Job":
            self.jobs[(meta["namespace"], meta["name"])] = made
        return made

    def job(self, namespace: str, name: str) -> dict | None:
        return self.jobs.get((namespace, name))


class CutWorld:
    def __init__(self, sw: SignWorld, image: str) -> None:
        self.sw, self.rel, self.kube = sw, sw.rel, Kube()
        self.unmintable: set[str] = set()
        self.minted: list[str] = []
        self.lines = self.rel.lines

        def repo_token(name: str) -> str:
            if name in self.unmintable:
                raise RuntimeError("HTTP 422")
            self.minted.append(name)
            return f"ghs_write_{name}"

        def corpus_token() -> str:
            self.minted.append("publet-corpus")
            return "ghs_corpus"
        self.cuts = Cuts(self.rel.releases, self.kube, GitHubReads(self.rel.github, lambda: "ghs_read"), repo_token,
                         corpus_token, lambda: "ghs_read", app="sustenaut-convergence", image=image,
                         engine_url=SITE, clock=lambda: self.rel.base.now, log=self.lines.append)
        self.rel.releases.on_verified = self.cuts.start
        self.serve(self.cuts)

    def serve(self, cuts) -> None:
        from fastapi.testclient import TestClient

        from convergence.journals import Journals
        from convergence.page import create_app
        b = self.rel.base
        self.rel.client = TestClient(create_app(b.engine, Journals(b.storage), b.approvals, b.callers, site=SITE,
                                                key=b"k" * 32, clock=lambda: b.now, releases=self.rel.releases,
                                                signing=self.sw.signing, cuts=cuts))

    @property
    def release(self):
        return self.sw.release

    def secret(self, cut: int = 0) -> dict:
        secrets = [m for m in self.kube.made if m["kind"] == "Secret"]
        return secrets[cut - 1] if cut else secrets[-1]

    def take_token(self) -> None:
        self.sw.token = base64.b64decode(self.secret()["data"]["release_token"]).decode()

    def post(self, body=None, raw: bytes | None = None, token: str | None = None):
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {token or self.sw.token}"}
        return answered(self.rel.base.ctx, self.rel.client.post(
            f"/releases/{self.rel.last_id}/cut", content=raw if raw is not None else json.dumps(body),
            headers=headers))

    def opened(self, number: int, head: str, cut: str, approver: str = "Schryer", **pull) -> None:
        """A release pull request as pubrel prepare opens it, its package publet recording an approval."""
        self.pull = {"number": number, "state": "open", "merged": False, "user": {"login": "sustenaut-convergence[bot]"},
                     "head": {"ref": "release/v0.9.4", "sha": head, "repo": {"full_name": REPO}},
                     "base": {"ref": "main"}, "mergeable_state": "unknown", **pull}
        self.number, self.head = number, head
        self.files = [PUBLET, "Cargo.toml", "CHANGELOG.md"]
        rows = self.sw.approval(approved_by=approver, cut_sha=cut)
        self.publet = {"slug": "pkg.pubrel", "claims": {"security": {"data": {
            "columns": [{"name": n} for n in ("kind", "name", "command", "tool", "result")],
            "rows": [["check", "audit", "cargo audit", "cargo-audit 0.22", "ok"],
                     *(["approval", k, "", "", v] for k, v in rows.items())]}}}}
        self.answer()

    def answer(self, publet_text: str | None = None) -> None:
        gh = self.rel.github
        gh.answer("GET", f"{PULLS}/{self.number}", 200, self.pull)
        gh.answer("GET", f"{PULLS}/{self.number}/files?per_page=100", 200, [{"filename": f} for f in self.files])
        text = json.dumps(self.publet) if publet_text is None else publet_text
        gh.answer("GET", f"/repos/{REPO}/contents/corpus/publets/pkg.pubrel/publet.json?ref={self.head}", 200,
                  {"content": base64.b64encode(text.encode()).decode()})
        gh.answer("PATCH", f"{PULLS}/{self.number}", 200, {"state": "closed"})
        gh.answer("DELETE", f"/repos/{REPO}/git/refs/heads/release/v0.9.4", 204)

    def checks(self, conclusion: str, state: str | None = None) -> None:
        gh = self.rel.github
        gh.answer("GET", f"/repos/{REPO}/rules/branches/main", 200, [
            {"type": "pull_request"},
            {"type": "required_status_checks", "parameters": {"required_status_checks": [{"context": "ci / passed"}]}}])
        gh.answer("GET", f"/repos/{REPO}/commits/{self.head}/check-runs?per_page=100", 200, {"check_runs": [
            {"name": "ci / passed", "status": "completed", "conclusion": conclusion},
            {"name": "SonarCloud", "status": "completed", "conclusion": "failure"}]})
        if state:
            self.pull["mergeable_state"] = state
            self.answer()


def _sha(text: str) -> str:
    return text.strip('"')[0] * 40 if "* 40" in text else text.strip('"')


# --- Given ---------------------------------------------------------------------------------

@given(parsers.parse('this engine cuts releases with the image "{image}"'), target_fixture="cw")
def cuts_releases(sw: SignWorld, image: str) -> CutWorld:
    return CutWorld(sw, image)


@given(parsers.parse('the App may not mint a token for "{name}"'))
def unmintable(cw: CutWorld, name: str) -> None:
    cw.unmintable.add(name)


@given("the cluster refuses the Job")
def cluster_refuses(cw: CutWorld) -> None:
    cw.kube.refuse = "the cluster said no"


@given("the release is being cut")
def being_cut(cw: CutWorld) -> None:
    assert cw.rel.post({"package": "pubrel", "plan_sha256": PLAN}).status_code == 201
    assert cw.release.state == "cutting"
    cw.take_token()


@given(parsers.parse('the release is being cut and its security claim was signed, cut at {cut}'))
def cut_and_signed(cw: CutWorld, cut: str) -> None:
    being_cut(cw)
    assert cw.sw.post(cw.sw.request(security_claim(cw.sw.approval(cut_sha=_sha(cut))))).status_code == 200


@given(parsers.parse('the Job opened pull request {number:d} at {head}, recording this approval cut at {cut}'))
def job_opened(cw: CutWorld, number: int, head: str, cut: str) -> None:
    cw.opened(number, _sha(head), _sha(cut))


@given(parsers.parse("unlike the approved release, the pull request {changed}"))
def pull_changed(cw: CutWorld, changed: str) -> None:
    gh = cw.rel.github
    if changed == "is gone":
        gh.routes.pop(("GET", f"{PULLS}/17"))
        return
    if changed == "is closed":
        cw.pull["state"] = "closed"
    elif changed == "comes from a fork":
        cw.pull["head"]["repo"] = {"full_name": "someone/pubrel"}
    elif changed.startswith("goes into "):
        cw.pull["base"]["ref"] = changed.split('"')[1]
    elif changed.startswith("was opened by "):
        cw.pull["user"]["login"] = changed.split('"')[1]
    elif changed.startswith("has the head branch "):
        cw.pull["head"]["ref"] = changed.split('"')[1]
    elif changed.startswith("has moved its head to "):
        cw.pull["head"]["sha"] = _sha(changed.removeprefix("has moved its head to "))
    elif changed.startswith("also changes "):
        cw.files.append(changed.split('"')[1])
    elif changed.startswith("records the approval of "):
        cw.opened(17, cw.head, "e" * 40, approver=changed.split('"')[1])
        return
    elif changed.startswith("records the cut commit "):
        cw.opened(17, cw.head, _sha(changed.removeprefix("records the cut commit ")))
        return
    elif changed == "records no approval":
        cw.publet["claims"]["security"]["data"]["rows"] = [["check", "audit", "", "", "ok"]]
        cw.publet["claims"]["other"] = {"data": {"columns": ["a"], "rows": []}}
    elif changed == "holds a package publet with no security claim":
        cw.publet["claims"] = {"identity": {"content": "pubrel 0.9.4"}}
    elif changed == "holds a security table of other columns":
        cw.publet["claims"]["security"]["data"]["columns"] = ["kind", "name", "result"]
    else:
        assert changed == "holds a package publet that is not JSON", changed
        cw.answer("{not json")
        return
    cw.answer()


@given(parsers.parse("the Job posted pull request {number:d} at {head}"))
def posted(cw: CutWorld, number: int, head: str) -> None:
    assert cw.post({"pr": number, "head_sha": _sha(head)}).status_code == 200


@given("the engine serves no cuts")
def no_cuts(cw: CutWorld) -> None:
    cw.serve(None)


@given(parsers.parse("the release is merging pull request {number:d} at {head}"))
def merging(cw: CutWorld, number: int, head: str) -> None:
    cut_and_signed(cw, '"e" * 40')
    job_opened(cw, number, head, '"e" * 40')
    posted(cw, number, head)
    assert cw.release.state == "merging"
    cw.rel.github.calls.clear()


@given(parsers.parse('main requires "ci / passed", which {result}, and GitHub says the pull request is "{state}"'))
def main_requires_state(cw: CutWorld, result: str, state: str) -> None:
    cw.checks("success" if result == "passed" else "failure", state)
    cw.rel.github.answer("PUT", f"{PULLS}/{cw.number}/merge", 200, {"merged": True, "sha": "m" * 40})


@given(parsers.parse('main merges only through its merge queue, "ci / passed" passed, '
                      'and GitHub says the pull request is "{state}"'))
def merge_queue(cw: CutWorld, state: str) -> None:
    cw.pull["node_id"] = "PR_kwDO17"
    cw.checks("success", state)
    rules = cw.rel.github.routes[("GET", f"/repos/{REPO}/rules/branches/main")][1]
    rules.append({"type": "merge_queue", "parameters": {"merge_method": "MERGE"}})
    cw.rel.github.answer("POST", "/graphql", 200, {"data": {"enqueuePullRequest": {"mergeQueueEntry": {"id": "MQE_1"}}}})


@given("GitHub answers the queue request with errors")
def queue_errors(cw: CutWorld) -> None:
    cw.rel.github.answer("POST", "/graphql", 200, {"errors": [{"message": "Pull request is not mergeable"}]})


@given(parsers.parse("GitHub refuses the merge with {status:d}"))
def merge_refused(cw: CutWorld, status: int) -> None:
    cw.rel.github.answer("PUT", f"{PULLS}/{cw.number}/merge", status, {"message": "Changes must be made through the merge queue"})


@when("the merge queue merges the pull request")
def queue_merged(cw: CutWorld) -> None:
    merged_on_github(cw)


@given("the engine looks at its releases")
def given_looks(cw: CutWorld) -> None:
    looks(cw)


@given(parsers.parse('main requires "ci / passed", which {result}'))
def main_requires(cw: CutWorld, result: str) -> None:
    cw.checks("success" if result == "passed" else "failure", "clean")


@given(parsers.parse("the pull request's head moved to {head}"))
def head_moved(cw: CutWorld, head: str) -> None:
    cw.pull["head"]["sha"] = _sha(head)
    cw.answer()


@given("the pull request was closed on GitHub")
def closed_on_github(cw: CutWorld) -> None:
    cw.pull["state"] = "closed"
    cw.answer()


@given("the pull request was merged on GitHub")
def merged_on_github(cw: CutWorld) -> None:
    cw.pull.update(state="closed", merged=True, merge_commit_sha="m" * 40)
    cw.answer()


@given(parsers.parse("GitHub shows no pull request {number:d}"))
def no_pull(cw: CutWorld, number: int) -> None:
    cw.rel.github.routes.pop(("GET", f"{PULLS}/{number}"))


@given(parsers.parse("the cut Job {ended}"))
def job_ended(cw: CutWorld, ended: str) -> None:
    key = ("releases", cw.release.job)
    if ended == "is gone":
        del cw.kube.jobs[key]
        return
    condition = {"type": "Failed", "status": "True", "reason": "BackoffLimitExceeded"} if ended == "failed" \
        else {"type": "Complete", "status": "True"}
    cw.kube.jobs[key]["status"] = {"conditions": [{"type": "Suspended", "status": "False"}, condition]}


@given(parsers.parse("{hours:d} hours have passed"))
def hours_passed(cw: CutWorld, hours: int) -> None:
    cw.rel.base.now += hours * 3600


@when(parsers.parse("{seconds:d} seconds pass"))
def seconds_pass(cw: CutWorld, seconds: int) -> None:
    cw.rel.base.now += seconds


@when(parsers.parse('GitHub says the pull request is "{state}"'))
def github_says(cw: CutWorld, state: str) -> None:
    cw.pull["mergeable_state"] = state
    cw.answer()


@given("GitHub does not answer")
def unreachable(cw: CutWorld) -> None:
    cw.rel.github.unreachable = True


# --- When ----------------------------------------------------------------------------------

@when(parsers.parse('the release run asks for a release of "{package}"'))
def asks(cw: CutWorld, package: str) -> None:
    cw.rel.post({"package": package, "plan_sha256": PLAN})


@when(parsers.parse("the Job posts pull request {number:d} at {head}"))
def posts_pull(cw: CutWorld, number: int, head: str) -> None:
    cw.post({"pr": number, "head_sha": _sha(head)})


BODIES = {"a list": [], "pull request 0": {"pr": 0, "head_sha": "a" * 40},
          "pull request true": {"pr": True, "head_sha": "a" * 40},
          "a commit that is not a sha": {"pr": 17, "head_sha": "main"}}


@when(parsers.parse("the Job posts the body: {body}"))
def posts_body(cw: CutWorld, body: str) -> None:
    if body == "text that is not JSON":
        cw.post(raw=b"nope")
    elif body == "5 KB":
        cw.post(raw=b"x" * 5000)
    elif body == "with another token":
        cw.post({"pr": 17, "head_sha": "a" * 40}, token="not-the-token")
    elif body == "after its token expired":
        cw.rel.base.now += 4 * 3600
        cw.post({"pr": 17, "head_sha": "a" * 40})
    else:
        cw.post(BODIES[body])


@when("the engine looks at its releases")
def looks(cw: CutWorld) -> None:
    cw.cuts.tick()


@when(parsers.parse('the second Job opens pull request {number:d} at {head}, and GitHub says it too is "{state}"'))
def second_job(cw: CutWorld, number: int, head: str, state: str) -> None:
    cw.take_token()
    assert cw.sw.post(cw.sw.request(security_claim(cw.sw.approval(cut_sha="e" * 40)))).status_code == 200
    cw.opened(number, _sha(head), "e" * 40)
    assert cw.post({"pr": number, "head_sha": _sha(head)}).status_code == 200
    cw.checks("success", state)


# --- Then ----------------------------------------------------------------------------------

@then(parsers.parse('the release is "{state}"'))
def release_state(cw: CutWorld, state: str) -> None:
    assert cw.release.state == state, (cw.release.state, cw.release.reason)


@then(parsers.parse('the release is still "{state}"'))
def still(cw: CutWorld, state: str) -> None:
    release_state(cw, state)


@then(parsers.parse('the release is "{state}" with pull request {number:d}'))
def release_with_pull(cw: CutWorld, state: str, number: int) -> None:
    release_state(cw, state)
    assert json.loads(cw.rel.base.ctx.answer.body) == {"state": state, "pr": number}
    assert cw.rel.releases.get(cw.rel.last_id).answer()["pr"] == number


@then(parsers.parse('the release ends "{state}", saying "{reason}"'))
def ends_saying(cw: CutWorld, state: str, reason: str) -> None:
    assert (cw.release.state, cw.release.reason) == (state, reason)
    assert cw.release.token_sha256 == ""
    assert cw.rel.events()[-1]["state"] == state


@then(parsers.parse('the release ends "{state}"'))
def ends(cw: CutWorld, state: str) -> None:
    ends_saying(cw, state, "")


@then(parsers.parse('a Job "cut-<id>-{cut:d}" was made in namespace "{namespace}" as "{account}", with no token mounted'))
def job_made(cw: CutWorld, cut: int, namespace: str, account: str) -> None:
    name = f"cut-{cw.rel.last_id.lower()}-{cut}"
    job = cw.kube.jobs[(namespace, name)]
    pod = job["spec"]["template"]["spec"]
    assert pod["serviceAccountName"] == account and pod["automountServiceAccountToken"] is False
    assert cw.release.job == name
    (container,) = pod["containers"]
    assert "envFrom" not in container and not any("KMS" in e["name"] or "GOOGLE" in e["name"] for e in container["env"])


@then(parsers.parse('the Job runs the release image with the approval: "{login}", the run\'s page, the plan and the approved commit'))
def job_env(cw: CutWorld, login: str) -> None:
    (container,) = cw.kube.made[0]["spec"]["template"]["spec"]["containers"]
    env = {e["name"]: e.get("value") for e in container["env"]}
    assert container["image"] == "ghcr.io/sustenaut/release:1"
    assert (env["APPROVED_BY"], env["APPROVAL"], env["APPROVED_PLAN"], env["APPROVED_SHA"]) == \
        (login, f"https://github.com/{REPO}/actions/runs/4321", PLAN, "f" * 40)
    assert (env["PACKAGE"], env["REPOSITORY"], env["ENGINE"], env["RELEASE"]) == ("pubrel", REPO, SITE, cw.rel.last_id)
    assert container["command"] == ["release-cut"]


@then(parsers.parse('the Job\'s Secret is owned by the Job and holds the release token, a token for "{repo}" and one for "{corpus}"'))
def secret_holds(cw: CutWorld, repo: str, corpus: str) -> None:
    secret = cw.secret()
    (owner,) = secret["metadata"]["ownerReferences"]
    assert (owner["kind"], owner["name"], owner["uid"]) == ("Job", cw.release.job, "uid-1")
    data = {k: base64.b64decode(v).decode() for k, v in secret["data"].items()}
    assert data["github_token"] == f"ghs_write_{repo}" and data["corpus_token"] == "ghs_corpus"
    assert cw.rel.releases.by_token(cw.rel.last_id, data["release_token"]) is cw.release
    assert cw.minted == [repo, corpus]


@then(parsers.parse('pull request {number:d} was merged, by merge commit, at {head}, with a token for "{repo}"'))
def merged(cw: CutWorld, number: int, head: str, repo: str) -> None:
    (put,) = [c for c in cw.rel.github.writes() if c["method"] == "PUT"]
    assert put["path"] == f"{PULLS}/{number}/merge" and put["body"] == {"merge_method": "merge", "sha": _sha(head)}
    assert put["authorization"] == f"Bearer ghs_write_{repo}"


@then(parsers.parse('pull request {number:d} was put in the merge queue with a token for "{repo}"'))
def enqueued(cw: CutWorld, number: int, repo: str) -> None:
    (post,) = cw.rel.github.writes()
    assert post["method"] == "POST" and post["path"] == "/graphql"
    assert "enqueuePullRequest" in post["body"]["query"] and post["body"]["variables"] == {"id": "PR_kwDO17"}
    assert post["authorization"] == f"Bearer ghs_write_{repo}"
    assert {"enqueued": number} in [{k: v for k, v in c.items() if k != "at"} for c in cw.release.changes]


@when(parsers.parse("{hours:d} hours pass"))
def hours_pass(cw: CutWorld, hours: int) -> None:
    cw.rel.base.now += hours * 3600


@then("GitHub was asked to queue it once")
def queued_once(cw: CutWorld) -> None:
    assert [c["path"] for c in cw.rel.github.writes()] == ["/graphql"]


@then(parsers.parse("pull request {number:d} is now {closed}"))
def closed(cw: CutWorld, number: int, closed: str) -> None:
    writes = [(c["method"], c["path"]) for c in cw.rel.github.writes() if c["path"] != "/graphql"]
    if closed == "left alone":
        assert writes == []
        return
    assert closed == "closed and its branch deleted", closed
    assert writes[:2] == [("PATCH", f"{PULLS}/{number}"), ("DELETE", f"/repos/{REPO}/git/refs/heads/release/v0.9.4")]


@then(parsers.parse('the release journal\'s last event names the Job, after "verifying", "verified", "cutting"'))
def journal_job(cw: CutWorld) -> None:
    events = cw.rel.events()
    assert [e["state"] for e in events] == ["verifying", "verified", "cutting", "cutting"]
    assert events[-1]["changes"][-1]["job"] == cw.release.job and events[-1]["job"] == cw.release.job


@then("nothing was written to GitHub")
def nothing_written(cw: CutWorld) -> None:
    assert cw.rel.github.writes() == []


@then("the engine's log says it will look again")
def log_again(cw: CutWorld) -> None:
    assert any("looked at again next time" in line for line in cw.lines)
