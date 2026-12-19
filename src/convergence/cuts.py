"""Cuts: a verified release (releases.py) cut by a Job of its own, and its pull request merged.

    POST /releases/ID/cut    Authorization: Bearer <the release's token>
                             {"pr": N, "head_sha": SHA}

A release a squad member approved ends `verified`. If this engine cuts releases (it has
a release image, CONVERGENCE_RELEASE_IMAGE, and signing), it then cuts it
(engine-release-cut.md, approved with R1-R3 in reviews/engine-release-cut.md):

1. **Tokens first.** A GitHub installation token for the package's repository alone
   (contents and pull requests write) and one for Sustenaut/publet-corpus (contents read),
   minted before anything is made: a refused mint makes nothing, and the release ends
   `failed`. Then the release's own token (releases.begin_cut), which the engine keeps
   only as a SHA-256, good for TOKEN_SECONDS and only while the release is `cutting`.
2. **The Job.** `cut-<id>` in namespace `releases`, as the ServiceAccount `release-cut`,
   which has no rights and no token mounted; its three tokens in a Secret the Job owns, so
   they go with it. It holds no key: its pub signs through PUB_SIGNER, a script that posts
   each request to POST /releases/ID/sign (signing.py). The Job runs the release image's
   script (release/cut.sh): it clones the repository's main (the cut commit) and
   publet-corpus, makes the repository's pinned pubrules (`make venv`), names as the
   workspace's author the one ML-DSA-87 key release.json enrols for the approver
   (`pubrel signer LOGIN`, which refuses none or several) with the KMS key version the
   engine gives (GET /releases/ID/key), runs `pubrel prepare --package P --approved-by LOGIN
   --approval URL --approved-plan SHA256 --approved-sha COMMIT`, which refuses a plan on
   the cut commit that differs from the one approved, then posts the pull request it opened
   to POST /releases/ID/cut. A Job that fails, or ends without that post, ends the release
   `failed`. Nothing is retried by itself.
3. **The pull request (R3).** /cut takes a pull request only if it is open, from this
   repository (no fork), into main, opened by the engine's App, its head branch
   `release/v...` at `head_sha`, it changes no `.github/` file, and the package publet it
   writes (`.../publets/<name>/publet.json`) records in its security table this approval:
   approved_by the approver, approval the run's page, approved_plan the plan,
   approved_sha the commit approved, and cut_sha the commit the Job signed from. Then the
   release is `merging`.
4. **Merging.** The engine merges it, squash, as the App, once the checks main's rules
   require pass, looking every WAITING seconds while they run and closing it (`failed`)
   if they have not passed when the release token ends (David's decision of 2026-12-09: release pull requests merge without a
   person). A required check that fails, a conflict, or a pull request closed on GitHub
   ends the release `failed`. If main moved and the pull request is behind, the engine
   does not update it: it closes it, deletes its branch and cuts once more from the new
   main under the same approval (prepare's `--approved-plan` is the re-check: a changed
   plan refuses). Main moving again ends the release `refused` (main-kept-moving): a fresh
   approval is needed. Merged, the release is `released`; CI tags it, as today.

The engine keeps releases in memory: an engine that restarts while a release is cut
forgets it, and its Job's calls are refused (not-this-releases-job), so the Job fails and
the release must be asked for again by a fresh run. The journal keeps what happened.
"""

from __future__ import annotations

import base64
import json
import re
import threading
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from .callers import Refused

NAMESPACE = "releases"
ACCOUNT = "release-cut"  # the namespace's ServiceAccount: no rights, no token mounted
CORPUS = "Sustenaut/publet-corpus"
DEADLINE = 2 * 3600  # how long a cut Job may run
TTL = 86400  # how long a finished Job, and its Secret, are kept
WATCH = 15.0  # how often cuts and merges are looked at
WAITING = 60.0  # how often a pull request whose checks still run is looked at
RECUTS = 1  # how often a release is cut again because main moved
LABEL = "convergence.sustenaut.eu/release"
BRANCH = re.compile(r"release/v[0-9][0-9A-Za-z.+-]*")
SHA = re.compile(r"[0-9a-f]{40}")
PUBLET = re.compile(r"(?:.+/)?publets/[^/]+/publet\.json")
SECURITY_COLUMNS = ["kind", "name", "command", "tool", "result"]
# A main whose ruleset merges only through its merge queue takes the pull request this way.
ENQUEUE = "mutation Enqueue($id: ID!) { enqueuePullRequest(input: {pullRequestId: $id}) { mergeQueueEntry { id } } }"
BAD = ("failure", "cancelled", "timed_out", "action_required", "startup_failure", "stale")

# The Job's one command: the release image's script (release/cut.sh), which clones, signs
# as the approver's enrolled key through the engine, runs `pubrel prepare` and reports the
# pull request. Its tokens reach git as a header, never in a remote URL.
COMMAND = ["release-cut"]


def job_name(release_id: str, cut: int) -> str:
    return f"cut-{release_id.lower()}-{cut}"


def job_manifest(release: Any, image: str, engine_url: str, cut: int) -> dict[str, Any]:
    """The release's cut Job: no rights, no key, its tokens from the Secret it owns."""
    name = job_name(release.id, cut)
    labels = {"app.kubernetes.io/name": ACCOUNT, "app.kubernetes.io/managed-by": "convergence-engine", LABEL: name}
    env = [{"name": "REPOSITORY", "value": release.requester.repository}, {"name": "CORPUS", "value": CORPUS},
           {"name": "PACKAGE", "value": release.package}, {"name": "RELEASE", "value": release.id},
           {"name": "ENGINE", "value": engine_url}, {"name": "APPROVED_BY", "value": release.approver},
           {"name": "APPROVAL", "value": release.approval_url}, {"name": "APPROVED_PLAN", "value": release.plan_sha256},
           {"name": "APPROVED_SHA", "value": release.requester.sha}, {"name": "HOME", "value": "/work/home"},
           {"name": "PATH", "value": "/work/bin:/usr/local/cargo/bin:/usr/local/bin:/usr/bin:/bin"},
           {"name": "GIT_TERMINAL_PROMPT", "value": "0"},
           *({"name": var, "valueFrom": {"secretKeyRef": {"name": name, "key": key}}}
             for var, key in (("RELEASE_TOKEN", "release_token"), ("GITHUB_TOKEN", "github_token"),
                              ("GH_TOKEN", "github_token"), ("CORPUS_TOKEN", "corpus_token")))]
    return {
        "apiVersion": "batch/v1", "kind": "Job",
        "metadata": {"name": name, "namespace": NAMESPACE, "labels": labels},
        "spec": {
            "backoffLimit": 0, "activeDeadlineSeconds": DEADLINE, "ttlSecondsAfterFinished": TTL,
            "template": {
                "metadata": {"labels": labels},
                "spec": {
                    "serviceAccountName": ACCOUNT, "automountServiceAccountToken": False,
                    "restartPolicy": "Never",
                    "securityContext": {"runAsNonRoot": True, "runAsUser": 1000, "runAsGroup": 1000,
                                        "fsGroup": 1000, "seccompProfile": {"type": "RuntimeDefault"}},
                    "containers": [{
                        "name": "cut", "image": image, "workingDir": "/work",
                        "command": COMMAND, "env": env,
                        "securityContext": {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}},
                        "resources": {"requests": {"cpu": "500m", "memory": "1Gi"}, "limits": {"memory": "4Gi"}},
                        "volumeMounts": [{"name": "work", "mountPath": "/work"}]}],
                    "volumes": [{"name": "work", "emptyDir": {}}]}}}}


def secret_manifest(release: Any, cut: int, job_uid: str, tokens: dict[str, str]) -> dict[str, Any]:
    """The Job's three tokens, owned by it: gone with it."""
    name = job_name(release.id, cut)
    return {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
            "metadata": {"name": name, "namespace": NAMESPACE, "labels": {LABEL: name},
                         "ownerReferences": [{"apiVersion": "batch/v1", "kind": "Job", "name": name, "uid": job_uid}]},
            "data": {k: base64.b64encode(v.encode()).decode() for k, v in tokens.items()}}


def approval_of(publet: Any) -> dict[str, str] | None:
    """The approval rows a package publet's security table records, by name; None if it has
    no security table."""
    claims = publet.get("claims") if isinstance(publet, dict) else None
    security = claims.get("security") if isinstance(claims, dict) else None
    data = security.get("data") if isinstance(security, dict) else None
    if not isinstance(data, dict):
        return None
    names = [c.get("name") if isinstance(c, dict) else c for c in data.get("columns") or []]
    if names != SECURITY_COLUMNS:
        return None
    return {str(r[1]): str(r[4]) for r in data.get("rows") or []
            if isinstance(r, list) and len(r) == 5 and r[0] == "approval"}


class Cuts:
    """Cuts verified releases with Jobs, and merges their pull requests."""

    def __init__(self, releases: Any, kube: Any, github: Any, repo_token: Callable[[str], str],
                 corpus_token: Callable[[], str], read_token: Callable[[], str], app: str, image: str,
                 engine_url: str, clock: Callable[[], float] = time.time, log: Callable[[str], None] = print):
        self.releases, self.kube, self.github = releases, kube, github
        self.repo_token, self.corpus_token, self.read_token = repo_token, corpus_token, read_token
        self.app, self.image, self.engine_url, self.clock, self.log = app, image, engine_url, clock, log
        self._lock = threading.RLock()  # a cut started and a look at it are never interleaved
        self._next: dict[str, float] = {}  # release id: when a waiting pull request is looked at again

    # --- starting a cut ---------------------------------------------------------------------

    def start(self, release: Any) -> None:
        """Cut a verified release (or one being merged, once more from the new main). Any
        refusal ends it `failed`, with its reason; nothing is retried by itself."""
        with self._lock:
            self._start(release)

    def _start(self, release: Any) -> None:
        again = release.state == "merging"
        try:
            name = release.requester.repository.split("/", 1)[1]
            tokens = {"github_token": self._mint(lambda: self.repo_token(name)),
                      "corpus_token": self._mint(self.corpus_token)}
            cut = release.cuts + 1
            tokens["release_token"] = self.releases.begin_cut(release, again=again)
            release.cuts, release.job = cut, job_name(release.id, cut)
            made = self.kube.create(job_manifest(release, self.image, self.engine_url, cut))
            self.kube.create(secret_manifest(release, cut, str((made.get("metadata") or {}).get("uid") or ""), tokens))
            self.releases.note(release, {"job": release.job, "namespace": NAMESPACE})
        except Refused as e:
            self.releases.end(release, "failed", e.reason)
        except Exception as e:  # noqa: BLE001 - the cluster refused the Job or its Secret
            self.releases.end(release, "failed", f"job-not-made: {str(e)[:200]}")

    @staticmethod
    def _mint(mint: Callable[[], str]) -> str:
        try:
            return mint()
        except Exception:  # noqa: BLE001 - the App may not mint it: a permission to grant
            raise Refused(503, "github-refused") from None

    # --- POST /releases/ID/cut --------------------------------------------------------------

    def cut(self, release: Any, body: Any) -> dict[str, Any]:
        """The pull request the Job opened, checked (R3); the release is then `merging`."""
        if release.state != "cutting":
            raise Refused(409, "not-cutting")
        if not isinstance(body, dict) or set(body) != {"pr", "head_sha"} or isinstance(body["pr"], bool) \
                or not isinstance(body["pr"], int) or body["pr"] <= 0 \
                or not isinstance(body["head_sha"], str) or not SHA.fullmatch(body["head_sha"]):
            raise Refused(400, "not-a-cut")
        try:
            self._check(release, body["pr"], body["head_sha"])
        except Refused as e:
            self.releases.note(release, {"cut-refused": e.reason, "pr": body["pr"]})
            self.releases.end(release, "failed", e.reason)
            raise
        release.pr, release.head_sha = body["pr"], body["head_sha"]
        self.releases.move(release, "merging")
        return {"state": release.state, "pr": release.pr}

    def _get(self, path: str) -> Any:
        return self.github.get(path, self.read_token())

    def _check(self, release: Any, number: int, head_sha: str) -> None:
        repository = release.requester.repository
        pull = self._get(f"/repos/{repository}/pulls/{number}")
        if not isinstance(pull, dict):
            raise Refused(409, "no-such-pr")
        head, base = pull.get("head") or {}, pull.get("base") or {}
        if pull.get("state") != "open" or pull.get("merged"):
            raise Refused(409, "pr-not-open")
        if (head.get("repo") or {}).get("full_name") != repository:
            raise Refused(403, "pr-from-a-fork")
        if base.get("ref") != "main":
            raise Refused(403, "pr-not-into-main")
        if (pull.get("user") or {}).get("login") != f"{self.app}[bot]":
            raise Refused(403, "pr-not-the-apps")
        if not BRANCH.fullmatch(str(head.get("ref") or "")):
            raise Refused(403, "not-a-release-branch")
        if head.get("sha") != head_sha:
            raise Refused(409, "pr-head-moved")
        files = self._get(f"/repos/{repository}/pulls/{number}/files?per_page=100") or []
        names = [str(f.get("filename") or "") for f in files if isinstance(f, dict)]
        if any(n.startswith(".github/") for n in names):
            raise Refused(403, "pr-changes-github")
        recorded = []
        for name in names:
            if PUBLET.fullmatch(name):
                found = self._get(f"/repos/{repository}/contents/{quote(name)}?ref={head_sha}")
                try:
                    publet = json.loads(base64.b64decode((found or {}).get("content") or ""))
                except ValueError:
                    raise Refused(409, "pr-publet-unreadable") from None
                rows = approval_of(publet)
                if rows:  # a security table that records no approval records none
                    recorded.append(rows)
        wanted = {"approved_by": release.approver, "approval": release.approval_url,
                  "approved_plan": release.plan_sha256, "approved_sha": release.requester.sha,
                  "cut_sha": release.cut_sha}
        if not recorded or not release.cut_sha:
            raise Refused(403, "pr-records-no-approval")
        if any({k: rows.get(k) for k in wanted} != wanted for rows in recorded):
            raise Refused(403, "pr-records-another-approval")

    # --- watching ---------------------------------------------------------------------------

    def tick(self) -> None:
        """One look at every release being cut or merged."""
        for release in list(self.releases.releases.values()):
            with self._lock:
                self._look(release)

    def _look(self, release: Any) -> None:
        if self.clock() < self._next.get(release.id, 0.0):
            return
        try:
            if release.state == "cutting":
                self._watch_job(release)
            elif release.state == "merging":
                self._watch_pr(release)
        except Refused as e:  # GitHub did not answer: the next tick
            self.log(f"convergence: release {release.id}: {e.reason}; looked at again next time")

    def loop(self, stop: threading.Event) -> None:  # pragma: no cover - the pod's thread; the suite ticks
        while not stop.wait(WATCH):
            self.tick()

    def _watch_job(self, release: Any) -> None:
        job = self.kube.job(NAMESPACE, release.job)
        if job is None:
            self.releases.end(release, "failed", "its Job is gone")
            return
        for condition in (job.get("status") or {}).get("conditions") or []:
            if condition.get("status") == "True" and condition.get("type") in ("Failed", "Complete"):
                if release.state == "cutting":  # /cut moves it on; a Job that ended without it failed
                    self.releases.end(release, "failed",
                                      f"its Job ended without a pull request ({condition.get('reason') or condition['type']})")
                return

    def _watch_pr(self, release: Any) -> None:
        repository = release.requester.repository
        pull = self._get(f"/repos/{repository}/pulls/{release.pr}")
        if not isinstance(pull, dict):
            self.releases.end(release, "failed", "GitHub shows no such pull request")
            return
        if pull.get("merged"):
            self.releases.note(release, {"merged": str(pull.get("merge_commit_sha") or "")})
            self.releases.end(release, "released", "")
            return
        if pull.get("state") == "closed":
            self.releases.end(release, "failed", "the pull request was closed on GitHub without merging")
            return
        head = str((pull.get("head") or {}).get("sha") or "")
        if head != release.head_sha:
            self._close(release)
            self.releases.end(release, "failed", "the pull request's head moved; it was closed")
            return
        runs = self._get(f"/repos/{repository}/commits/{head}/check-runs?per_page=100") or {}
        rules = self._get(f"/repos/{repository}/rules/branches/main") or []
        required = {c.get("context") for r in rules if isinstance(r, dict) and r.get("type") == "required_status_checks"
                    for c in (r.get("parameters") or {}).get("required_status_checks") or []}
        failed = sorted({r.get("name") or "?" for r in runs.get("check_runs") or []
                         if r.get("status") == "completed" and r.get("conclusion") in BAD and r.get("name") in required})
        if failed:
            self._close(release)
            self.releases.end(release, "failed", f"checks failed: {', '.join(failed)}; the pull request was closed")
            return
        state = pull.get("mergeable_state")
        if state == "behind":
            self._close(release)
            if release.cuts > RECUTS:
                self.releases.end(release, "refused", "main-kept-moving")
                return
            self.releases.note(release, {"recut": "main moved", "closed": release.pr})
            self.start(release)
            return
        if state == "dirty":
            self._close(release)
            self.releases.end(release, "failed", "the pull request conflicts with main; it was closed")
            return
        if state not in ("clean", "unstable"):  # required checks still running, or GitHub still computing
            if self.clock() >= release.token_until:  # a rule the App cannot meet must not hold it for ever
                self._close(release)
                self.releases.end(release, "failed", "the pull request's checks did not pass in time; it was closed")
                return
            self._next[release.id] = self.clock() + WAITING
            return
        if any(isinstance(r, dict) and r.get("type") == "merge_queue" for r in rules):
            self._enqueue(release, pull)
            return
        token = self._mint(lambda: self.repo_token(repository.split("/", 1)[1]))
        status, merged = self.github.call("PUT", f"/repos/{repository}/pulls/{release.pr}/merge", token,
                                          body={"merge_method": "squash", "sha": head}, operation="open-pr")
        if status < 300 and isinstance(merged, dict) and merged.get("merged"):
            self.releases.note(release, {"merged": str(merged.get("sha") or "")})
            self.releases.end(release, "released", "")
            return
        message = merged.get("message") if isinstance(merged, dict) else ""
        self._refused(release, f"GitHub refused the merge ({status}, {message})")

    def _enqueue(self, release: Any, pull: dict) -> None:
        """A main that merges only through its merge queue: the pull request goes into the queue, once, as
        the App; GitHub merges it when the queue's checks pass, and the next look sees it merged. One the
        queue drops is held to the release token's end, then closed, like any rule the App cannot meet."""
        if any("enqueued" in change for change in release.changes):  # journaled, so a restart keeps it
            if self.clock() >= release.token_until:
                self._close(release)
                self.releases.end(release, "failed", "the merge queue did not merge the pull request in time; "
                                  "it was closed")
                return
            self._next[release.id] = self.clock() + WAITING
            return
        repository = release.requester.repository
        token = self._mint(lambda: self.repo_token(repository.split("/", 1)[1]))
        status, answer = self.github.call("POST", "/graphql", token, body={
            "query": ENQUEUE, "variables": {"id": str(pull.get("node_id") or "")}}, operation="open-pr")
        errors = answer.get("errors") if isinstance(answer, dict) else None
        if status >= 300 or errors or not isinstance(answer, dict):
            self._refused(release, f"GitHub did not queue the pull request ({status}, {errors or answer})")
            return
        self.releases.note(release, {"enqueued": release.pr})
        self._next[release.id] = self.clock() + WAITING

    def _refused(self, release: Any, why: str) -> None:
        """GitHub would not merge or queue the pull request: logged, asked again a minute later, and at the
        release token's end the pull request is closed and the release fails, saying why."""
        if self.clock() >= release.token_until:
            self._close(release)
            self.releases.end(release, "failed", f"{why[:300]}; the pull request was closed")
            return
        self.log(f"convergence: release {release.id}: {why}; looked at again next time")
        self._next[release.id] = self.clock() + WAITING

    def _close(self, release: Any) -> None:
        repository = release.requester.repository
        token = self._mint(lambda: self.repo_token(repository.split("/", 1)[1]))
        pull = self._get(f"/repos/{repository}/pulls/{release.pr}") or {}
        self.github.call("PATCH", f"/repos/{repository}/pulls/{release.pr}", token, body={"state": "closed"},
                         operation="open-pr")
        branch = str((pull.get("head") or {}).get("ref") or "")
        if BRANCH.fullmatch(branch):
            self.github.call("DELETE", f"/repos/{repository}/git/refs/heads/{quote(branch, safe='/')}", token,
                             operation="open-pr")
