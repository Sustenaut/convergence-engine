"""A verified release cut on its approve job's runner (runner_cuts.py): pubrel's origin is a
bare repository on disk, git is real, GitHub the suite's fake, and the run's calls are made
here as pubrules' release workflow makes them."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
from pathlib import Path

from pytest_bdd import given, parsers, scenarios, then, when

from convergence.cuts import Cuts
from convergence.runner_cuts import RELEASE_FILES, RunnerCuts, canonical, release_branch, released_path
from convergence.workflows import GitHubReads

from . import test_cuts, test_releases, test_signing
from .test_releases import REPO
from .test_signing import SignWorld, security_claim
from .world import SITE, answered

# The release, signing and cut worlds' steps, shared (cuts.feature's read the release's state and end).
for module in (test_releases, test_signing, test_cuts):
    globals().update({name: value for name, value in vars(module).items() if name.startswith("pytestbdd_")})

scenarios("runner_cuts.feature")

PULLS = f"/repos/{REPO}/pulls"
PUBLET = "corpus/publets/pkg.pubrel/publet.json"
RUN = f"/repos/{REPO}/actions/runs/4321"
CORPUS_COMMIT = "c" * 40
GIT = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
       "GIT_COMMITTER_EMAIL": "t@example.com", "GIT_CONFIG_NOSYSTEM": "1", "HOME": "/nonexistent"}


def plan(tag: str = "v0.9.4") -> list[dict]:
    return [{"name": "pubrel", "package": "pubrel", "from": "0.9.3", "to": "0.9.4", "tag": tag, "summary": "",
             "rows": [], "checks": [{"name": "audit", "run": "cargo audit"}]}]


def sha_of(plan_: list) -> str:
    return hashlib.sha256(canonical(plan_).encode()).hexdigest()


def git(cwd: Path, *argv: str) -> str:
    return subprocess.run(["git", *argv], cwd=cwd, env={**os.environ, **GIT}, check=True, capture_output=True,
                          text=True).stdout.strip()


class RunnerWorld:
    def __init__(self, sw: SignWorld, tmp: Path) -> None:
        self.sw, self.rel, self.lines = sw, sw.rel, sw.rel.lines
        self.minted: list[str] = []
        self.origin, self.work = tmp / "origin.git", tmp / "work"
        self.origin.mkdir()
        git(self.origin, "init", "--quiet", "--bare", "--initial-branch=main")
        git(tmp, "clone", "--quiet", str(self.origin), "work")
        (self.work / "Cargo.toml").write_text('[package]\nname = "pubrel"\nversion = "0.9.3"\n')
        (self.work / "CHANGELOG.md").write_text("# Changes\n")
        git(self.work, "add", ".")
        git(self.work, "commit", "--quiet", "-m", "main")
        git(self.work, "push", "--quiet", "origin", "HEAD:main")
        self.approved = git(self.work, "rev-parse", "HEAD")
        self.rel.claims["sha"] = self.approved
        self.plan, self.bundle_text, self.head, self.base = plan(), "", "", ""
        self.publet_rows = self.sw.approval(approved_sha=self.approved, cut_sha=self.approved,
                                            approved_plan=sha_of(self.plan))

        def repo_token(name: str) -> str:
            self.minted.append(name)
            return f"ghs_write_{name}"

        def corpus_token() -> str:
            self.minted.append("publet-corpus")
            return "ghs_corpus"
        self.remote = str(self.origin)
        self.cuts = RunnerCuts(self.rel.releases, None, GitHubReads(self.rel.github, lambda: "ghs_read"), repo_token,
                               corpus_token, lambda: "ghs_read", app="sustenaut-convergence", image="",
                               engine_url=SITE, clock=lambda: self.rel.base.now, log=self.lines.append,
                               work=tmp / "cuts", remote=lambda repository: self.remote)
        self.rel.releases.on_verified = self.cuts.start
        gh = self.rel.github
        gh.answer("GET", f"/repos/Sustenaut/publet-corpus/commits/main", 200, {"sha": CORPUS_COMMIT})
        gh.answer("DELETE", "/installation/token", 204)
        self.run_says("in_progress")
        self.serve(self.cuts)

    def run_says(self, status: str, **changed) -> None:
        self.rel.github.answer("GET", RUN, 200, {"id": 4321, "status": status, "run_attempt": 1,
                                                 "head_sha": self.approved, **changed})

    def serve(self, cuts) -> None:
        test_cuts.CutWorld.serve(self, cuts)

    @property
    def release(self):
        return self.sw.release

    def ask(self) -> None:
        self.rel.post({"package": "pubrel", "plan_sha256": sha_of(self.plan)})

    def look(self, **changed):
        return answered(self.rel.base.ctx, self.rel.client.get(f"/releases/{self.rel.last_id}",
                                                               headers=self.rel.headers(**changed)))

    def take(self) -> dict:
        cut = self.look().json()["cut"]
        self.sw.token = cut["release_token"]
        return cut

    def cut(self, branch: str, files: dict[str, str], commits: int = 1, base: str = "", links: tuple = ()) -> None:
        """The run's cut: commits on the cut commit (the approved one, or `base`), bundled as pubrel's branch."""
        base = base or self.base
        git(self.work, "checkout", "--quiet", "-B", branch, base or self.approved)
        for n in range(commits):
            for path, text in files.items():
                (self.work / path).parent.mkdir(parents=True, exist_ok=True)
                (self.work / path).write_text(text + str(n))
            for link in links:
                (self.work / link).parent.mkdir(parents=True, exist_ok=True)
                os.symlink("../Cargo.toml", self.work / link)
            git(self.work, "add", "-A")
            git(self.work, "commit", "--quiet", "-m", "pubrel v0.9.4")
        self.head = git(self.work, "rev-parse", "HEAD")
        git(self.work, "bundle", "create", "--quiet", "../cut.bundle", branch, f"^{base or self.approved}")
        self.bundle_text = base64.b64encode((self.work.parent / "cut.bundle").read_bytes()).decode()
        self.answer_pull(branch)

    def answer_pull(self, branch: str = "release/v0.9.4") -> None:
        gh = self.rel.github
        pull = {"number": 17, "state": "open", "merged": False, "user": {"login": "sustenaut-convergence[bot]"},
                "head": {"ref": branch, "sha": self.head, "repo": {"full_name": REPO}}, "base": {"ref": "main"},
                "mergeable_state": "unknown", "node_id": "PR_17"}
        self.pull = pull
        gh.answer("POST", PULLS, 201, {"number": 17})
        gh.answer("GET", f"{PULLS}/17", 200, pull)
        gh.answer("GET", f"{PULLS}/17/files?per_page=100", 200, [{"filename": f} for f in (PUBLET, "Cargo.toml")])
        publet = {"slug": "pkg.pubrel", "claims": {"security": {"data": {
            "columns": [{"name": n} for n in ("kind", "name", "command", "tool", "result")],
            "rows": [["approval", k, "", "", v] for k, v in self.publet_rows.items()]}}}}
        gh.answer("GET", f"/repos/{REPO}/contents/{PUBLET}?ref={self.head}", 200,
                  {"content": base64.b64encode(json.dumps(publet).encode()).decode()})
        gh.answer("PATCH", f"{PULLS}/17", 200, {"state": "closed"})
        gh.answer("DELETE", f"/repos/{REPO}/git/refs/heads/{branch}", 204)

    def post(self, body=None, raw: bytes | None = None):
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self.sw.token}"}
        return answered(self.rel.base.ctx, self.rel.client.post(
            f"/releases/{self.rel.last_id}/bundle", content=raw if raw is not None else json.dumps(body),
            headers=headers))

    def revoked(self) -> list[dict]:
        return [c for c in self.rel.github.calls if (c["method"], c["path"]) == ("DELETE", "/installation/token")]


# --- Given ---------------------------------------------------------------------------------

@given("this engine cuts releases on runners, and pubrel's main is at a commit of its own", target_fixture="cw")
def runner_world(sw: SignWorld, tmp_path: Path) -> RunnerWorld:
    return RunnerWorld(sw, tmp_path)


@given("the release run asked for the release of the plan")
def asked(cw: RunnerWorld) -> None:
    cw.ask()
    assert cw.release.state == "cutting"


@given("the run took the cut")
def took(cw: RunnerWorld) -> None:
    asked(cw)
    cw.take()


@given("the run took the cut and signed the security claim, cut at the approved commit")
def took_and_signed(cw: RunnerWorld) -> None:
    took(cw)
    assert cw.sw.post(cw.sw.request(security_claim(cw.publet_rows))).status_code == 200


@given("main moved on after the approval")
def main_moved(cw: RunnerWorld) -> None:
    git(cw.work, "checkout", "--quiet", "main")
    (cw.work / "README.md").write_text("later\n")
    git(cw.work, "add", ".")
    git(cw.work, "commit", "--quiet", "-m", "later")
    git(cw.work, "push", "--quiet", "origin", "HEAD:main")
    cw.main = git(cw.work, "rev-parse", "HEAD")
    gh = cw.rel.github
    gh.answer("GET", f"/repos/{REPO}/compare/{cw.approved}...{cw.main}", 200, {"status": "ahead"})
    gh.answer("GET", f"/repos/{REPO}/compare/{cw.main}...main", 200, {"status": "identical"})
    gh.answer("GET", f"/repos/{REPO}/actions/runs?branch=main&event=push&head_sha={cw.main}&per_page=1", 200,
              {"workflow_runs": [{"head_sha": cw.main, "head_branch": "main", "event": "push"}]})


@given("main never pointed at that commit: no push run on main has it")
def never_pointed(cw: RunnerWorld) -> None:
    cw.rel.github.answer("GET", f"/repos/{REPO}/actions/runs?branch=main&event=push&head_sha={cw.main}&per_page=1",
                         200, {"workflow_runs": [{"head_sha": cw.main, "head_branch": "feature", "event": "push"}]})


@given("the run took the cut and signed the security claim, cut at main")
def took_and_signed_main(cw: RunnerWorld) -> None:
    took(cw)
    cw.publet_rows = {**cw.publet_rows, "cut_sha": cw.main}
    assert cw.sw.post(cw.sw.request(security_claim(cw.publet_rows))).status_code == 200
    cw.base = cw.main


@given(parsers.re(r'the run took the cut and signed the security claim, cut at (?P<cut>"e" \* 40|"main"), .*'))
def took_and_signed_elsewhere(cw: RunnerWorld, cut: str) -> None:
    took(cw)
    rows = {**cw.publet_rows, "cut_sha": "e" * 40 if "*" in cut else "main"}
    cw.rel.github.answer("GET", f"/repos/{REPO}/compare/{cw.approved}...{'e' * 40}", 404, {})
    assert cw.sw.post(cw.sw.request(security_claim(rows))).status_code == 200


@given("someone took the release token before its run did")
def token_leaked(cw: RunnerWorld) -> None:
    asked(cw)
    cw.sw.token = cw.cuts._tokens[cw.rel.last_id]


@given("GitHub names no corpus commit")
def no_corpus_commit(cw: RunnerWorld) -> None:
    cw.rel.github.answer("GET", "/repos/Sustenaut/publet-corpus/commits/main", 200, {"sha": "main"})


@given("GitHub does not let the corpus token be revoked")
def not_revoked(cw: RunnerWorld) -> None:
    cw.rel.github.answer("DELETE", "/installation/token", 503, {})


@given(parsers.parse("{minutes:d} minutes have passed"))
def minutes_passed(cw: RunnerWorld, minutes: int) -> None:
    cw.rel.base.now += minutes * 60


@given(parsers.parse('GitHub says run 4321 is "{status}"'))
@then(parsers.parse('GitHub says run 4321 is "{status}"'))
def run_status(cw: RunnerWorld, status: str) -> None:
    cw.run_says(status)


@then(parsers.parse("{seconds:d} seconds pass, and the engine looks at its releases"))
def pass_and_look(cw: RunnerWorld, seconds: int) -> None:
    cw.rel.base.now += seconds
    cw.cuts.tick()


@given(parsers.parse('the run cut "{branch}", changing "Cargo.toml", "CHANGELOG.md" and the package publet'))
def run_cut(cw: RunnerWorld, branch: str) -> None:
    cw.files = {"Cargo.toml": '[package]\nname = "pubrel"\nversion = "0.9.4"\n', "CHANGELOG.md": "# Changes\n0.9.4",
                PUBLET: "{}"}
    cw.cut(branch, cw.files)


@given(parsers.re(r"(?P<trouble>the run posts .*|the run cut .* instead|the run cut two commits"
                  r"|the run cut from a commit main never had|the run's commit .*|pubrel's origin .*"
                  r"|GitHub does not open the pull request|GitHub says run 4321 ran another commit"
                  r"|the engine cuts on runners|the engine cuts releases with Jobs)"))
def trouble(cw: RunnerWorld, trouble: str) -> None:
    if trouble == "the run posts another plan":
        cw.plan = plan() + [{"tag": "v1"}]
    elif trouble == "the run posts a plan with a package with no tag":
        cw.plan, cw.release.plan_sha256 = [{"name": "pubrel"}], sha_of([{"name": "pubrel"}])
    elif trouble.startswith("the run posts a plan whose tag is "):
        cw.plan = plan(trouble.split('"')[1])
        cw.release.plan_sha256 = sha_of(cw.plan)
    elif trouble == "the run posts a bundle that is not base64":
        cw.bundle_text = "not base64!"
    elif trouble == "the run posts an empty bundle":
        cw.bundle_text = ""
    elif trouble == "the run posts a bundle that is not a git bundle":
        cw.bundle_text = base64.b64encode(b"not a bundle").decode()
    elif trouble == "the run posts a list":
        cw.bundle_text = None
    elif trouble.startswith("the run cut ") and trouble.endswith(" instead"):
        cw.cut(trouble.split('"')[1], cw.files)
    elif trouble == "the run cut two commits":
        cw.cut("release/v0.9.4", cw.files, commits=2)
    elif trouble == "the run cut from a commit main never had":
        git(cw.work, "checkout", "--quiet", "--orphan", "elsewhere")
        git(cw.work, "rm", "-rfq", ".")
        git(cw.work, "commit", "--quiet", "--allow-empty", "-m", "elsewhere")
        cw.cut("release/v0.9.4", cw.files, base=git(cw.work, "rev-parse", "HEAD"))
    elif trouble.startswith("the run's commit also changes "):
        cw.cut("release/v0.9.4", {**cw.files, trouble.split('"')[1]: "x"})
    elif trouble.startswith("the run's commit makes "):
        cw.cut("release/v0.9.4", cw.files, links=(trouble.split('"')[1],))
    elif trouble == "pubrel's origin cannot be reached":
        cw.remote = str(cw.work.parent / "nowhere.git")
    elif trouble == "pubrel's origin already has another \"release/v0.9.4\"":
        other = git(cw.work, "commit-tree", "-p", cw.approved, "-m", "other", f"{cw.approved}^{{tree}}")
        git(cw.work, "push", "--quiet", "origin", f"{other}:refs/heads/release/v0.9.4")
    elif trouble == "GitHub says run 4321 ran another commit":
        cw.run_says("in_progress", head_sha="d" * 40)
    elif trouble == "GitHub does not open the pull request":
        cw.rel.github.answer("POST", PULLS, 422, {"message": "Validation Failed"})
    elif trouble == "the engine cuts on runners":
        pass
    elif trouble == "the engine cuts releases with Jobs":
        cw.serve(Cuts(cw.rel.releases, None, cw.cuts.github, cw.cuts.repo_token, cw.cuts.corpus_token,
                      cw.cuts.read_token, app="a", image="i", engine_url=SITE))
    else:
        raise AssertionError(f"no such trouble: {trouble}")


@given(parsers.parse('the package publet records the approval of "{login}"'))
def another_approval(cw: RunnerWorld, login: str) -> None:
    cw.publet_rows = {**cw.publet_rows, "approved_by": login}
    cw.answer_pull()


@given(parsers.parse("the release is merging the run's pull request {number:d}"))
def merging(cw: RunnerWorld, number: int) -> None:
    took_and_signed(cw)
    run_cut(cw, "release/v0.9.4")
    assert cw.post({"plan": cw.plan, "bundle": cw.bundle_text}).status_code == 200
    assert cw.release.pr == number
    cw.rel.github.calls.clear()


@given(parsers.parse('main\'s checks passed, and GitHub says the pull request is "{state}"'))
def checks_passed(cw: RunnerWorld, state: str) -> None:
    gh = cw.rel.github
    gh.answer("GET", f"/repos/{REPO}/rules/branches/main", 200, [])
    gh.answer("GET", f"/repos/{REPO}/commits/{cw.head}/check-runs?per_page=100", 200, {"check_runs": []})
    cw.pull["mergeable_state"] = state


@given(parsers.parse("the release journal refuses its {nth} event"))
def journal_refuses_nth(cw: RunnerWorld, nth: str) -> None:
    cw.rel.base.storage.refuse_upload({"third": 3, "fourth": 4}[nth])


# --- When ----------------------------------------------------------------------------------

@when("the release run asks for the release of the plan")
def asks(cw: RunnerWorld) -> None:
    cw.ask()


@when("the run looks at the release")
def looks_at(cw: RunnerWorld) -> None:
    cw.look()


CHANGED = {"its second attempt": {"run_attempt": "2"}, "another environment": {"environment": "release-pubint"},
           "the sub of another environment": {"sub": f"repo:{REPO}:environment:release-pubint"}}


@when(parsers.parse("the run looks at the release with {changed}"))
def looks_changed(cw: RunnerWorld, changed: str) -> None:
    cw.look(**CHANGED[changed])


@when("the run posts its bundle with the plan")
def posts_bundle(cw: RunnerWorld) -> None:
    if cw.bundle_text is None:
        cw.post([])
    else:
        cw.post({"plan": cw.plan, "bundle": cw.bundle_text})


@when(parsers.parse("the run posts the body: {body}"))
def posts_body(cw: RunnerWorld, body: str) -> None:
    if body == "text that is not JSON":
        cw.post(raw=b"nope")
    elif body == "12 MB":
        cw.post(raw=b"x" * (12 * 1024 * 1024))
    else:
        cw.post([])


# --- Then ----------------------------------------------------------------------------------

@then("no Job was made and nothing was minted")
def no_job(cw: RunnerWorld) -> None:
    assert cw.minted == [] and cw.release.job == "run-4321"


@then(parsers.parse("the release journal notes the cut is on run {run}"))
def journal_cut(cw: RunnerWorld, run: str) -> None:
    assert cw.rel.events()[-1]["changes"][-1]["cut"] == "runner"
    assert cw.rel.events()[-1]["changes"][-1]["run"] == run


@then("the answer holds the release token, a token for publet-corpus, the corpus commit and the approved commit")
def holds_cut(cw: RunnerWorld) -> None:
    cut = json.loads(cw.rel.base.ctx.answer.body)["cut"]
    assert cw.rel.releases.by_token(cw.rel.last_id, cut["release_token"]) is cw.release
    assert (cut["corpus_token"], cut["corpus_commit"], cut["approved_sha"]) == ("ghs_corpus", CORPUS_COMMIT,
                                                                                cw.approved)
    assert cw.minted == ["publet-corpus"]


@then(parsers.parse("the release journal notes the hand-off to run {run}, attempt {attempt}, at the corpus commit"))
def journal_handed(cw: RunnerWorld, run: str, attempt: str) -> None:
    assert cw.rel.events()[-1]["changes"][-1]["handed"] == {"run_id": run, "run_attempt": attempt,
                                                           "corpus_commit": CORPUS_COMMIT}


@then("the run looks at the release again, and is told the release alone")
@then("the run looks at the release, and is told the release alone")
def told_alone(cw: RunnerWorld) -> None:
    answer = cw.look().json()
    assert "cut" not in answer and answer["id"] == cw.rel.last_id


@then("the answer holds no cut")
def no_cut(cw: RunnerWorld) -> None:
    assert "cut" not in json.loads(cw.rel.base.ctx.answer.body)


@then("the run looks at the release, and takes the cut")
def takes_cut(cw: RunnerWorld) -> None:
    cw.rel.github.answer("GET", "/repos/Sustenaut/publet-corpus/commits/main", 200, {"sha": CORPUS_COMMIT})
    assert cw.take()["corpus_commit"] == CORPUS_COMMIT


@then(parsers.parse("pull request {number:d} was closed and its branch deleted"))
def was_closed(cw: RunnerWorld, number: int) -> None:
    writes = [(c["method"], c["path"]) for c in cw.rel.github.writes()]
    assert ("PATCH", f"{PULLS}/{number}") in writes
    assert ("DELETE", f"/repos/{REPO}/git/refs/heads/release/v0.9.4") in writes


@then("the corpus token was revoked")
def corpus_revoked(cw: RunnerWorld) -> None:
    (call,) = cw.revoked()
    assert call["authorization"] == "Bearer ghs_corpus"


@then("the engine's log says the corpus token ends within the hour")
def log_revoke(cw: RunnerWorld) -> None:
    assert any("ends within the hour" in line for line in cw.lines)


@then(parsers.parse('pubrel\'s origin has "{branch}" at the commit the run made'))
def origin_has(cw: RunnerWorld, branch: str) -> None:
    assert git(cw.origin, "rev-parse", f"refs/heads/{branch}") == cw.head


@then(parsers.parse('pull request {number:d} was opened by the App from "{branch}" into main, titled "{title}"'))
def opened(cw: RunnerWorld, number: int, branch: str, title: str) -> None:
    (post,) = [c for c in cw.rel.github.writes() if (c["method"], c["path"]) == ("POST", PULLS)]
    assert (post["body"]["head"], post["body"]["base"], post["body"]["title"]) == (branch, "main", title)
    assert post["authorization"] == "Bearer ghs_write_pubrel" and post["operation"] == "open-pr"
    assert cw.release.pr == number and cw.release.head_sha == cw.head


@when(parsers.parse("the engine names the release branch of {count:d} tags of {length:d} characters"),
      target_fixture="named")
def names_branch(count: int, length: int) -> tuple[list[str], str]:
    tags = [("v0.9.4" + "x" * length)[:length] for _ in range(count)]
    return tags, release_branch(tags)


@then(parsers.parse("the branch is {branch}"))
def branch_of(named: tuple[list[str], str], branch: str) -> None:
    tags, made = named
    if branch.startswith('"release/') and "and a hash" not in branch:
        assert made == branch.strip('"')
    elif branch.startswith("the first tag"):
        assert made.startswith(f"release/{tags[0]}+29-more-") and len(made.rsplit("-", 1)[1]) == 12
    else:
        assert made.startswith("release/2-more-") and len(made.rsplit("-", 1)[1]) == 12


@when(parsers.parse('the engine asks whether a release commit may change "{path}"'), target_fixture="asked_path")
def asks_path(path: str) -> str:
    return path


@then(parsers.parse("a release commit {may} change it"))
def may_change(asked_path: str, may: str) -> None:
    assert released_path(asked_path) is (may == "may"), (asked_path, RELEASE_FILES)
