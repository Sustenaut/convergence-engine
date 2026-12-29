"""Runner cuts: a verified release cut on its own approve job's GitHub runner, the engine
signing, checking and pushing (CONVERGENCE_CUT=runner).

    GET /releases/ID         Authorization: Bearer <the run's OIDC token>
                             (once, to the approve job that asked): the cut's tokens
    POST /releases/ID/bundle Authorization: Bearer <the release's token>
                             {"plan": [...], "bundle": BASE64}

The Job path (cuts.py) cuts a release in a Job on the engine's own node, four at a time
at most. This path runs the same steps on the approve job's GitHub runner, which waited
for the approval anyway (all-releases-waves.md, "C", approved with R1-R4 in
reviews/all-releases-waves.md):

1. **The hand-off (R1).** A verified release is `cutting` at once, with its release token
   kept in memory. The first GET /releases/ID from the run that asked, with the same
   run_attempt and the release's environment, gets it, with a token for
   Sustenaut/publet-corpus (contents read) and the corpus commit to check out. The
   hand-off is journaled before it is answered; any other ask, and any later one, gets the
   release alone. One not taken in HANDOFF seconds ends the release `failed`.
2. **The cut, on the runner.** The job checks out the approved commit, signs through
   POST /releases/ID/sign (signing.py, as the Job does), runs `pubrel prepare --no-pr`, and
   posts the commit it made as a git bundle, with the plan `pubrel ready` printed.
3. **The bundle (R2, R3).** Taken only while the release is `cutting` and handed off,
   only from the run (GitHub says the run is still running), BUNDLE_BYTES at most. The plan
   must be the one approved (its SHA-256, in pubrel's canonical form), and the commit the
   approval it signed names as cut from must be main's: the approved commit, or one main
   pointed at after it, which GitHub shows after the approved commit, held by main and with
   a push run on main (`pubrel prepare` cuts from origin/main, and refuses a changed plan, as
   in a Job). The bundle must hold one branch, the plan's release branch, whose one
   commit's one parent is that cut commit; it may change only the files a release changes (RELEASE_FILES: the changelog,
   the version manifests and the corpus), no `.github/` file, no link and no submodule.
   The engine then pushes the branch and opens the pull request as its App, and takes it
   as /cut takes the Job's (cuts.py, R3 there: the package publet records this approval,
   and the cut commit). From there it merges as cuts.py does. A bundle refused
   ends the release `failed`.
4. **The corpus token** is revoked once the bundle is taken or refused, or the release ends.

What the engine does not check itself, the release pull request's required checks do: the
changelog's and publet's prose against the signed record is pubrel's `release / release`
check, a required status check on main in every repository that releases this way (pubrel,
pubrules, pubfleet), and cuts.py merges only once main's required checks pass. A repository
without that required check must not be cut on a runner.

A release whose main moved after it was cut is not cut again here: the run is gone. It
ends `failed`, and a new labelled pull request asks again.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from .callers import Refused
from .clones import Ran, git_env, run
from .cuts import BRANCH, CORPUS, SHA, WAITING, Cuts

HANDOFF = 15 * 60  # how long a verified release waits for its run to take its cut
BUNDLE_BYTES = 8 * 1024 * 1024  # the largest bundle taken
MAX_REF = 255
GIT_TIMEOUT = 300
# The files a release commit may change: pubrel prepare's changelog, version manifests and
# corpus records; the same lists as pubrules' release-only CI skip (ci.py RELEASE_ONLY), with
# the changelog. `*` stays within a directory; a leading `**/` is any directory, or none.
RELEASE_FILES = ("CHANGELOG.md", "**/CHANGELOG.md", "corpus/**", "pyproject.toml", "Cargo.toml",
                 "**/Cargo.toml", "Cargo.lock", "package.json", "package-lock.json")
LINK, SUBMODULE = "120000", "160000"


def released_path(path: str) -> bool:
    """Whether a release commit may change `path` (RELEASE_FILES)."""
    return any(_matches(pattern, path) for pattern in RELEASE_FILES)


def _matches(pattern: str, path: str) -> bool:
    expression = re.escape(pattern).replace(r"\*\*/", "(?:.*/)?").replace(r"/\*\*", "/.*").replace(r"\*", "[^/]*")
    return re.fullmatch(expression, path) is not None


def canonical(plan: Any) -> str:
    """pubrel's canonical form of a plan (ready.rs): compact JSON, every object's keys sorted."""
    return json.dumps(plan, separators=(",", ":"), sort_keys=True, ensure_ascii=False)


def release_branch(tags: list[str]) -> str:
    """The branch pubrel cuts `tags` on (unfinished.rs release_branch)."""
    full = "release/" + "+".join(tags)
    if len("refs/heads/") + len(full) <= MAX_REF:
        return full
    digest = hashlib.sha256(full.encode()).hexdigest()[:12]
    short = f"release/{tags[0]}+{len(tags) - 1}-more-{digest}"
    if len("refs/heads/") + len(short) <= MAX_REF:
        return short
    return f"release/{len(tags)}-more-{digest}"


class RunnerCuts(Cuts):
    """Cuts verified releases on their approve job's runner, then merges their pull requests."""

    def __init__(self, *args: Any, work: Path, runner: Callable[..., Ran] = run,
                 remote: Callable[[str], str] = lambda repository: f"https://github.com/{repository}.git",
                 base_env: Mapping[str, str] | None = None, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.work, self.runner, self.remote, self.base_env = work, runner, remote, dict(base_env or {})
        self._tokens: dict[str, str] = {}  # release id: its release token, until its run takes it
        self._since: dict[str, float] = {}  # release id: when it began waiting for its run
        self._corpus: dict[str, str] = {}  # release id: the corpus token handed off, until revoked

    # --- starting a cut: nothing is made, the token waits for the run ------------------------

    def _start(self, release: Any) -> None:
        if release.state == "merging":  # main moved (its pull request is closed): the run that cut it is gone
            self.releases.end(release, "failed", "main moved after the cut; the next wave plans it again"
                              if release.wave else "main moved after the cut; label a new pull request to ask again")
            return
        try:
            token = self.releases.begin_cut(release)
            release.cuts, release.job = 1, f"run-{release.requester.run_id}"
            self.releases.note(release, {"cut": "runner", "run": release.requester.run_id})
        except Refused as e:
            self.releases.end(release, "failed", e.reason)
            return
        self._tokens[release.id], self._since[release.id] = token, self.clock()

    # --- GET /releases/ID: the hand-off, once (R1) ---------------------------------------------

    def hand_off(self, release: Any, requester: Any) -> dict[str, str] | None:
        """The cut's tokens, for the run that asked, once; None for any other ask."""
        with self._lock:
            if release.state != "cutting" or release.id not in self._tokens:
                return None
            if release.wave:  # a wave's cut leg: a job of the run whose approve job approved it (waves.py R1)
                from .waves import is_leg
                if not is_leg(release.requester, requester):
                    return None
            else:
                environment = f"release-{release.package}"
                if requester.run_attempt != release.requester.run_attempt or requester.environment != environment \
                        or not requester.sub_is(f"environment:{environment}"):
                    return None
            corpus = self._mint(self.corpus_token)
            try:
                head = self._get(f"/repos/{CORPUS}/commits/main")
                commit = str((head or {}).get("sha") or "")
                if not SHA.fullmatch(commit):
                    raise Refused(503, "github-unavailable")
                self.releases.note(release, {"handed": {"run_id": requester.run_id,
                                                        "run_attempt": requester.run_attempt,
                                                        "corpus_commit": commit}})
            except Refused:
                self._revoke_token(corpus)
                raise
            self._corpus[release.id] = corpus
            self._since.pop(release.id, None)
            return {"release_token": self._tokens.pop(release.id), "corpus_token": corpus, "corpus_commit": commit,
                    "corpus_repository": CORPUS, "approved_sha": release.approved_sha,
                    **({"repository": release.target, "package": release.package} if release.wave else {})}

    # --- watching: a run that never takes its cut, or ends without a bundle -------------------

    def _watch_job(self, release: Any) -> None:
        if release.id in self._tokens:
            if self.clock() >= self._since[release.id] + HANDOFF:
                self._tokens.pop(release.id)
                self._end(release, "failed", "its run did not take its cut in time")
            return
        run_ = self._get(f"/repos/{release.requester.repository}/actions/runs/{release.requester.run_id}")
        if not isinstance(run_, dict) or run_.get("status") == "completed":
            self._end(release, "failed", "its run ended without a bundle")
            return
        self._next[release.id] = self.clock() + WAITING

    # --- POST /releases/ID/bundle (R2, R3) ------------------------------------------------------

    def bundle(self, release: Any, body: Any) -> dict[str, Any]:
        """The run's cut: checked, pushed, opened as a pull request and taken; the release is
        then `merging`. A bundle refused ends it `failed`."""
        with self._lock:
            if release.state != "cutting" or release.id in self._tokens:
                raise Refused(409, "not-cutting")
            try:
                branch, head, subject = self._take(release, body)
                number = self._open(release, branch, head, subject)
                release.pr = number
                try:
                    self._check(release, number, head)
                except Refused:
                    self._close(release)
                    raise
            except Refused as e:
                self.releases.note(release, {"bundle-refused": e.reason})
                self._end(release, "failed", e.reason)
                raise
            self._revoke(release)
            release.head_sha = head
            self.releases.move(release, "merging")
            return {"state": release.state, "pr": release.pr}

    def _take(self, release: Any, body: Any) -> tuple[str, str, str]:
        if not isinstance(body, dict) or set(body) != {"plan", "bundle"} or not isinstance(body["plan"], list) \
                or not isinstance(body["bundle"], str):
            raise Refused(400, "not-a-bundle")
        if hashlib.sha256(canonical(body["plan"]).encode()).hexdigest() != release.plan_sha256:
            raise Refused(403, "not-the-approved-plan")
        self._on_main(release)
        tags = [p.get("tag") for p in body["plan"] if isinstance(p, dict)]
        if not tags or len(tags) != len(body["plan"]) or not all(isinstance(t, str) and t for t in tags):
            raise Refused(403, "not-the-approved-plan")
        try:
            data = base64.b64decode(body["bundle"], validate=True)
        except (binascii.Error, ValueError):
            raise Refused(400, "not-a-bundle") from None
        if not data or len(data) > BUNDLE_BYTES:
            raise Refused(413, "bundle-too-large")
        run_ = self._get(f"/repos/{release.requester.repository}/actions/runs/{release.requester.run_id}")
        if not isinstance(run_, dict) or run_.get("status") == "completed" \
                or str(run_.get("run_attempt")) != release.requester.run_attempt \
                or run_.get("head_sha") != release.requester.sha:
            raise Refused(403, "not-from-the-run")
        branch = release_branch(tags)
        if not BRANCH.fullmatch(branch):  # pubrel's tags, as cuts.py takes a release branch
            raise Refused(403, "not-a-release-branch")
        return self._verify(release, data, branch)

    def _on_main(self, release: Any) -> None:
        """The commit the signed approval was cut from is main's, at or after the approved one."""
        cut, approved, repository = release.cut_sha, release.approved_sha, release.target
        if not SHA.fullmatch(cut):
            raise Refused(403, "not-cut-from-main")
        if cut == approved:
            return
        after = self._get(f"/repos/{repository}/compare/{approved}...{cut}") or {}
        held = self._get(f"/repos/{repository}/compare/{cut}...main") or {}
        if after.get("status") != "ahead" or held.get("status") not in ("ahead", "identical"):
            raise Refused(403, "not-cut-from-main")
        # An ancestor of main is not always a commit main pointed at (a queue that merges with a
        # merge commit keeps a pull request's own commits): only one main pointed at has a push run.
        runs = self._get(f"/repos/{repository}/actions/runs?branch=main&event=push&head_sha={cut}&per_page=1") or {}
        if not any(isinstance(r, dict) and r.get("head_sha") == cut and r.get("head_branch") == "main"
                   and r.get("event") == "push" for r in runs.get("workflow_runs") or []):
            raise Refused(403, "not-cut-from-main")

    def _git(self, cwd: Path, *argv: str, token: str = "") -> Ran:
        env = git_env(token, self.base_env) if token else {**self.base_env, "GIT_TERMINAL_PROMPT": "0"}
        return self.runner(["git", *argv], cwd, env, GIT_TIMEOUT)

    def _verify(self, release: Any, data: bytes, branch: str) -> tuple[str, str, str]:
        """The bundle's branch, its commit and that commit's subject, once it holds one commit
        on the cut one (main's, _on_main) changing only a release's files."""
        approved, repository = release.cut_sha, release.target
        self.work.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=self.work) as tmp:
            root = Path(tmp)
            (root / "cut.bundle").write_bytes(data)
            git = root / "git"
            git.mkdir()
            self._git(git, "init", "--quiet", "--bare")
            heads = self._git(git, "bundle", "list-heads", "../cut.bundle")
            if heads.code != 0:
                raise Refused(400, "not-a-bundle")
            if [line.split(" ", 1)[1] if " " in line else line for line in heads.stdout.splitlines()] \
                    != [f"refs/heads/{branch}"]:
                raise Refused(403, "not-the-release-branch")
            fetched = self._git(git, "fetch", "--quiet", "--no-tags", "--depth=1", self.remote(repository), approved,
                                token=self._read())
            if fetched.code != 0:
                raise Refused(503, "github-unavailable")
            if self._git(git, "fetch", "--quiet", "--no-tags", "../cut.bundle",
                         f"refs/heads/{branch}:refs/heads/cut").code != 0:
                raise Refused(403, "not-on-the-cut-commit")
            commits = self._git(git, "rev-list", "--parents", f"{approved}..cut").stdout.split()
            if len(commits) != 2 or commits[1] != approved:
                raise Refused(403, "not-one-commit-on-the-cut-one")
            head = commits[0]
            changed = self._git(git, "diff-tree", "-r", "-z", "--no-commit-id", "--no-renames", approved, head).stdout
            fields = changed.split("\0")
            for meta, path in zip(fields[0::2], fields[1::2], strict=False):
                modes = meta.lstrip(":").split(" ")[:2]
                if path.startswith(".github/") or not released_path(path):
                    raise Refused(403, "changes-more-than-a-release")
                if LINK in modes or SUBMODULE in modes:
                    raise Refused(403, "changes-more-than-a-release")
            subject = self._git(git, "log", "-1", "--format=%s", head).stdout.strip()[:200]
            token = self._mint(lambda: self.repo_token(repository.split("/", 1)[1]))
            pushed = self._git(git, "push", "--quiet", self.remote(repository), f"{head}:refs/heads/{branch}",
                               token=token)
            if pushed.code != 0:
                raise Refused(409, "push-refused")
        return branch, head, subject or branch

    def _read(self) -> str:
        return self._mint(self.read_token)

    def _open(self, release: Any, branch: str, head: str, subject: str) -> int:
        repository = release.target
        token = self._mint(lambda: self.repo_token(repository.split("/", 1)[1]))
        status, pull = self.github.call("POST", f"/repos/{repository}/pulls", token, body={
            "title": subject, "head": branch, "base": "main",
            "body": f"Cut on the approve job's runner ({release.approval_url}) and pushed by the engine."},
            operation="open-pr")
        number = pull.get("number") if isinstance(pull, dict) else None
        if status >= 300 or not isinstance(number, int) or isinstance(number, bool):
            raise Refused(409, "pr-not-opened")
        return number

    # --- the corpus token, revoked -------------------------------------------------------------

    def give_up(self, release: Any, reason: str) -> None:
        """A release whose leg is over ends `failed`, unless its bundle came after all."""
        with self._lock:
            if release.state == "cutting":
                self._tokens.pop(release.id, None)
                self._end(release, "failed", reason)

    def _end(self, release: Any, state: str, reason: str) -> None:
        self._revoke(release)
        self.releases.end(release, state, reason)

    def _revoke(self, release: Any) -> None:
        corpus = self._corpus.pop(release.id, "")
        if corpus:
            self._revoke_token(corpus)

    def _revoke_token(self, token: str) -> None:
        try:
            self.github.call("DELETE", "/installation/token", token)
        except Refused:  # it ends within the hour by itself
            self.log("convergence: a corpus token could not be revoked; it ends within the hour")
