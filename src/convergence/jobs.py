"""The Job executor of live runs (step 4): each approved run walked by a Kubernetes Job in
the service's own namespace, not in the engine's process.

On approve the engine makes the Job `run-<id>` in the namespace of the run's unit (as
pubdeploy reads the repository's deploy block), and beside it a Secret holding only the
run's token, which the Job owns, so both go when the Job does. The Job runs as the
namespace's ServiceAccount `pubdeploy-executor`, with the namespace's own Secret
`pubdeploy-executor` (if it has one) as its environment: the credentials a fulfil needs are
the namespace's, never the engine's. Its image is a thin one (Python, uv, git, kubectl,
kustomize, gh, bws, terraform, psql): it checks the repository out at the commit of main
the engine records on the run, then runs that commit's own `./pubdeploy executor`, so the
service's pins of pubdeploy and its providers decide, as on a laptop. The executor reads
the run and posts its moves at the engine's site with the run's token (`GET
/runs/ID/executor`, `POST /runs/ID/events`).

The engine holds the service's walk lock while the Job walks, as the inline executor does,
and watches the Job: one that failed or is gone while the run has not ended (its executor
never posted its exit) ends the run, "executor lost". Stop and cancel reach the Job through
the run itself, which its executor reads every few seconds.
"""

from __future__ import annotations

import base64
import json
import subprocess
import threading
import time
from collections.abc import Callable
from typing import Any, Protocol

from .runs import Run, Runs

ACCOUNT = "pubdeploy-executor"  # the namespace's ServiceAccount, and its optional Secret of credentials
GRACE = 120  # what the Job may run past the engine's fulfil time
TTL = 86400  # how long a finished Job, and its token's Secret, are kept
WATCH = 10.0  # how often the Job is looked at
LABEL = "convergence.sustenaut.eu/run"
# A pod whose container waits for one of these will not start by itself: the run fails at once
# (both come after the kubelet's own retries).
NEVER_STARTS = ("ImagePullBackOff", "InvalidImageName")
# One that waits on its config may only have started before the run's token Secret, made just
# after the Job, landed: it fails once it still waits after CONFIG_WAIT seconds.
CONFIG_WAIT = 30.0
UNSCHEDULED = 300.0  # how long a pod may wait for a node before the run fails
UNMADE = 60.0  # how long a Job may go without a pod, its controller refusing to make one, before the run fails

# The Job's one command: the repository at the recorded commit, then its own ./pubdeploy
# executor. The run's GITHUB_TOKEN (a private repository needs one) reaches git as a header,
# never in a remote URL.
SCRIPT = """set -eu
mkdir -p "$HOME"
git init -q repo
cd repo
git remote add origin "https://github.com/$REPOSITORY.git"
set --
if [ -n "${GITHUB_TOKEN:-}" ]; then
  set -- -c "http.https://github.com/.extraheader=Authorization: Basic $(printf 'x-access-token:%s' "$GITHUB_TOKEN" | base64 -w0)"
fi
git "$@" fetch -q --depth 1 --no-tags origin "$COMMIT"
git checkout -q --detach FETCH_HEAD
exec ./pubdeploy executor --engine "$ENGINE" --run "$RUN"
"""


def job_name(run_id: str) -> str:
    """`run-<id>`, as a Kubernetes name takes it (lower case)."""
    return f"run-{run_id.lower()}"


def automatic(run: Run) -> bool:
    """Whether the engine started the run by itself (approvals.operate_automatic): no person approved it."""
    return bool(run.operation.get("automatic"))


def job_manifest(run: Run, namespace: str, engine_url: str, deadline_seconds: int,
                 walk_secrets: tuple[str, ...] = (), admin: bool = False) -> dict[str, Any]:
    """The run's Job. `walk_secrets`: the names of the secrets this repository's walks are given
    (CONVERGENCE_WALK_SECRETS), each read from the run's Secret under "walk.NAME".

    An automatic run's Job (one no person approved) is stripped: it runs as the account its
    declaration names, with that account's own token mounted, for the declaration's deadline, and
    gets none of the namespace's fulfil credentials (no Secret pubdeploy-executor), no walk secrets
    and no GitHub token, so it can do only what that account may."""
    stripped = automatic(run)
    if stripped:
        walk_secrets = ()
        deadline_seconds = int(run.operation.get("deadline_seconds") or deadline_seconds)
    name = job_name(run.id)
    labels = {"app.kubernetes.io/name": ACCOUNT, "app.kubernetes.io/managed-by": "convergence-engine",
              LABEL: name}
    env = [{"name": "REPOSITORY", "value": run.repository}, {"name": "COMMIT", "value": run.commit},
           {"name": "ENGINE", "value": engine_url}, {"name": "RUN", "value": run.id},
           {"name": "HOME", "value": "/work/home"},
           # On the plane, as the engine's own walks are: pubdeploy's in-cluster channel, as the
           # namespace's ServiceAccount, and a need that reaches its system in the cluster
           # (auth.access's cluster_admin) does so instead of asking for the admin channel.
           {"name": "PUBRULES_PLANE", "value": "1"}, {"name": "PUBRULES_WALK_BY", "value": run.approver or "engine"},
           {"name": "GIT_TERMINAL_PROMPT", "value": "0"},
           {"name": "PUBDEPLOY_RUN_TOKEN", "valueFrom": {"secretKeyRef": {"name": name, "key": "token"}}},
           # The installation token minted for this run, as an inline Fulfil gets one: it checks the
           # repository out and is the walk's GitHub token. Optional: an engine that may not write has none.
           *({"name": var, "valueFrom": {"secretKeyRef": {"name": name, "key": "github_token", "optional": True}}}
             for var in (() if stripped else ("GITHUB_TOKEN", "GH_TOKEN"))),
           *({"name": var, "valueFrom": {"secretKeyRef": {"name": name, "key": f"walk.{var}"}}}
             for var in walk_secrets)]
    # A person's approved Fulfil in a namespace whose admin API is closed by default: its pods are
    # admitted (freezes.py ADMIN). An automatic run's never are.
    pod_labels = {**labels, **({"sustenaut/role": "admin"} if admin and not stripped else {})}
    return _job(name, namespace, labels, pod_labels, str(run.operation["account"]) if stripped else ACCOUNT, stripped,
                deadline_seconds, {
                    "name": "executor", "image": run.image, "workingDir": "/work",
                    "command": ["sh", "-c", SCRIPT], "env": env,
                    **({} if stripped else {"envFrom": [{"secretRef": {"name": ACCOUNT, "optional": True}}]})})


def _job(name: str, namespace: str, labels: dict[str, str], pod_labels: dict[str, str], account: str,
         stripped: bool, deadline_seconds: int, container: dict[str, Any]) -> dict[str, Any]:
    """The one Job shape: no retry, the deadline and the grace, kept a day, non-root, every
    capability dropped. Stripped: the account's own token mounted (the account is the declared one)."""
    return {
        "apiVersion": "batch/v1", "kind": "Job",
        "metadata": {"name": name, "namespace": namespace, "labels": labels},
        "spec": {
            "backoffLimit": 0, "activeDeadlineSeconds": deadline_seconds + GRACE, "ttlSecondsAfterFinished": TTL,
            "template": {
                "metadata": {"labels": pod_labels},
                "spec": {
                    "serviceAccountName": account,
                    **({"automountServiceAccountToken": True} if stripped else {}),
                    "restartPolicy": "Never",
                    "securityContext": {"runAsNonRoot": True, "runAsUser": 1000, "runAsGroup": 1000,
                                        "fsGroup": 1000, "seccompProfile": {"type": "RuntimeDefault"}},
                    "containers": [{
                        **container,
                        "securityContext": {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}},
                        "resources": {"requests": {"cpu": "100m", "memory": "256Mi"}, "limits": {"memory": "1Gi"}},
                        "volumeMounts": [{"name": "work", "mountPath": "/work"}]}],
                    "volumes": [{"name": "work", "emptyDir": {}}]}}}}


def command_manifest(name: str, namespace: str, account: str, image: str, command: list[str],
                     env: list[dict[str, Any]], deadline_seconds: int, pod_labels: dict[str, str]) -> dict[str, Any]:
    """A stripped Job that runs one command of an image (freezes.py's freeze and unfreeze): the
    declared account with its own token, the env given (a declared secretKeyRef, never a whole
    Secret), no GitHub token, no namespace credentials; its pods carry `pod_labels` too."""
    labels = {"app.kubernetes.io/name": name.split("-", 1)[0], "app.kubernetes.io/managed-by": "convergence-engine",
              LABEL: name}
    return _job(name, namespace, labels, {**labels, **pod_labels}, account, True, deadline_seconds,
                {"name": "command", "image": image, "workingDir": "/work", "command": command,
                 "env": [{"name": "HOME", "value": "/work"}, *env]})


def token_manifest(run: Run, namespace: str, job_uid: str, github_token: str = "",
                   walk_secrets: dict[str, str] | None = None) -> dict[str, Any]:
    """The run's token, the GitHub installation token minted for it and the secrets this
    repository's walks are given, owned by its Job: gone with it. The GitHub token expires within
    the hour, before the Job's deadline plus its keeping."""
    name = job_name(run.id)
    data = {"token": run.token, **({"github_token": github_token} if github_token else {}),
            **{f"walk.{var}": value for var, value in (walk_secrets or {}).items()}}
    return {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
            "metadata": {"name": name, "namespace": namespace, "labels": {LABEL: name},
                         "ownerReferences": [{"apiVersion": "batch/v1", "kind": "Job", "name": name,
                                              "uid": job_uid}]},
            "data": {k: base64.b64encode(v.encode()).decode() for k, v in data.items()}}


def ended(job: dict[str, Any]) -> str:
    """Why a Job ended without its executor's exit reaching the engine, or "" while it may still."""
    for condition in (job.get("status") or {}).get("conditions") or []:
        if condition.get("status") == "True" and condition.get("type") == "Failed":
            return f"its Job failed ({condition.get('reason') or 'no reason given'})"
        if condition.get("status") == "True" and condition.get("type") == "Complete":
            return "its Job ended without the executor's exit"
    return ""


def pod_line(pods: list[dict[str, Any]]) -> str:
    """The Job's pod as the run page shows it: its phase, and why it waits, if it does."""
    if not pods:
        return "its Job has no pod yet"
    status = pods[-1].get("status") or {}
    why = [w.get("reason", "") for c in status.get("containerStatuses") or [] if (w := (c.get("state") or {}).get("waiting"))]
    why += [c.get("reason", "") for c in status.get("conditions") or []
            if c.get("type") == "PodScheduled" and c.get("status") == "False"]
    reasons = ", ".join(r for r in why if r)
    return f"its pod is {status.get('phase') or 'Pending'}" + (f" ({reasons})" if reasons else "")


def stuck(pods: list[dict[str, Any]], events: list[dict[str, Any]], waited: float,
          unscheduled: float = UNSCHEDULED, unmade: float = UNMADE, config_wait: float = CONFIG_WAIT) -> str:
    """Why the Job's pod will not start by itself, or "" while it may: an image it cannot pull, a
    config it still cannot read after `config_wait` seconds, a pod no node takes for `unscheduled` seconds, or no pod at all for
    `unmade` seconds while the Job's controller says it cannot make one (a missing ServiceAccount)."""
    for pod in pods:
        status = pod.get("status") or {}
        for container in status.get("containerStatuses") or []:
            waiting = (container.get("state") or {}).get("waiting") or {}
            reason = waiting.get("reason")
            if reason in NEVER_STARTS or (reason == "CreateContainerConfigError" and waited >= config_wait):
                return f"its pod cannot start: {waiting['reason']} ({str(waiting.get('message') or '')[:300]})"
        for condition in status.get("conditions") or []:
            if (condition.get("type") == "PodScheduled" and condition.get("status") == "False"
                    and condition.get("reason") == "Unschedulable" and waited >= unscheduled):
                return f"its pod was not scheduled in {int(waited)} s ({str(condition.get('message') or '')[:300]})"
    if not pods and waited >= unmade:
        refused = [e for e in events if e.get("reason") == "FailedCreate"]
        if refused:
            return f"its Job could not make its pod ({str(refused[-1].get('message') or '')[:300]})"
    return ""


class Kube(Protocol):
    def create(self, manifest: dict[str, Any]) -> dict[str, Any]:
        """The object made, as the API server answers it."""

    def job(self, namespace: str, name: str) -> dict[str, Any] | None:
        """The Job, or None once it is gone."""

    def pods(self, namespace: str, job: str) -> list[dict[str, Any]]:
        """The Job's pods."""

    def events(self, namespace: str, job: str) -> list[dict[str, Any]]:
        """The events about the Job itself, oldest first."""

    def logs(self, namespace: str, job: str) -> str:
        """The Job's output, its last lines."""

    def service(self, namespace: str, name: str) -> dict[str, Any] | None:
        """The Service, or None if there is none (freezes.py reads the admin tunnel's selector)."""


class Kubectl:  # pragma: no cover - the pod's: kubectl as the engine's ServiceAccount; the suite's is a fake
    def __init__(self, env: dict[str, str], timeout: float = 30.0):
        self.env, self.timeout = env, timeout

    def _kubectl(self, args: list[str], stdin: str = "") -> subprocess.CompletedProcess[str]:
        return subprocess.run(["kubectl", *args], input=stdin, env=self.env, capture_output=True, text=True,
                              timeout=self.timeout, check=False)

    def create(self, manifest: dict[str, Any]) -> dict[str, Any]:
        done = self._kubectl(["create", "-o", "json", "-f", "-"], json.dumps(manifest))
        if done.returncode != 0:
            raise RuntimeError(f"kubectl create {manifest['kind']}: {done.stderr.strip()[-300:]}")
        return json.loads(done.stdout)

    def job(self, namespace: str, name: str) -> dict[str, Any] | None:
        done = self._kubectl(["get", "job", name, "-n", namespace, "-o", "json", "--ignore-not-found"])
        if done.returncode != 0:
            raise RuntimeError(f"kubectl get job: {done.stderr.strip()[-300:]}")
        return json.loads(done.stdout) if done.stdout.strip() else None

    def pods(self, namespace: str, job: str) -> list[dict[str, Any]]:
        done = self._kubectl(["get", "pods", "-n", namespace, "-l", f"job-name={job}", "-o", "json"])
        if done.returncode != 0:
            raise RuntimeError(f"kubectl get pods: {done.stderr.strip()[-300:]}")
        return json.loads(done.stdout).get("items") or []

    def events(self, namespace: str, job: str) -> list[dict[str, Any]]:
        done = self._kubectl(["get", "events", "-n", namespace, "--sort-by=.lastTimestamp", "-o", "json",
                              "--field-selector", f"involvedObject.kind=Job,involvedObject.name={job}"])
        if done.returncode != 0:
            raise RuntimeError(f"kubectl get events: {done.stderr.strip()[-300:]}")
        return json.loads(done.stdout).get("items") or []

    def logs(self, namespace: str, job: str) -> str:
        """The Job's output, its last 200 lines (freezes.py reads its step and verdict lines)."""
        done = self._kubectl(["logs", f"job/{job}", "-n", namespace, "--tail=200"])
        if done.returncode != 0:
            raise RuntimeError(f"kubectl logs: {done.stderr.strip()[-300:]}")
        return done.stdout

    def service(self, namespace: str, name: str) -> dict[str, Any] | None:
        done = self._kubectl(["get", "service", name, "-n", namespace, "-o", "json", "--ignore-not-found"])
        if done.returncode != 0:
            raise RuntimeError(f"kubectl get service: {done.stderr.strip()[-300:]}")
        return json.loads(done.stdout) if done.stdout.strip() else None

    def workload(self, namespace: str, kind: str, name: str) -> dict[str, Any] | None:
        """A Deployment or StatefulSet (switches.py reads replicas and image), or None."""
        assert kind in ("deployment", "statefulset")
        done = self._kubectl(["get", kind, name, "-n", namespace, "-o", "json", "--ignore-not-found"])
        if done.returncode != 0:
            raise RuntimeError(f"kubectl get {kind}: {done.stderr.strip()[-300:]}")
        return json.loads(done.stdout) if done.stdout.strip() else None

    def selected(self, namespace: str, labels: dict[str, str]) -> list[dict[str, Any]]:
        """The pods with these labels, oldest first."""
        done = self._kubectl(["get", "pods", "-n", namespace, "-l", ",".join(f"{k}={v}" for k, v in labels.items()),
                              "--sort-by=.metadata.creationTimestamp", "-o", "json"])
        if done.returncode != 0:
            raise RuntimeError(f"kubectl get pods: {done.stderr.strip()[-300:]}")
        return json.loads(done.stdout).get("items") or []

    def pod_log(self, namespace: str, pod: str, container: str, since: str = "") -> str:
        """A pod's log (one container's, when named), its last 5000 lines, or only those of the last `since`
        ("15m"): read for counts and facts, never shown."""
        done = self._kubectl(["logs", pod, "-n", namespace, "--tail=5000", *(["-c", container] if container else []),
                              *([f"--since={since}"] if since else [])])
        if done.returncode != 0:
            raise RuntimeError(f"kubectl logs: {done.stderr.strip()[-300:]}")
        return done.stdout


class JobExecutor:
    def __init__(self, runs: Runs, kube: Kube, *, engine_url: str, deadline_seconds: int,
                 watch: float = WATCH, lock_seconds: float | None = None, misses: int = 3,
                 unscheduled: float = UNSCHEDULED, unmade: float = UNMADE, config_wait: float = CONFIG_WAIT, clock: Callable[[], float] = time.monotonic):
        self.runs, self.engine, self.kube = runs, runs.engine, kube
        self.unscheduled, self.unmade, self.config_wait, self.clock = unscheduled, unmade, config_wait, clock
        self.engine_url, self.deadline_seconds, self.watch, self.misses = engine_url, deadline_seconds, watch, misses
        self.lock_seconds = lock_seconds if lock_seconds is not None else runs.approvals.lock_seconds
        self.threads: list[threading.Thread] = []

    def start(self, run: Run) -> None:
        thread = threading.Thread(target=self._run, args=(run,), daemon=True, name=f"run {run.id} job")
        self.threads = [t for t in self.threads if t.is_alive()]
        self.threads.append(thread)
        thread.start()

    def wait(self, timeout: float = 10.0) -> None:
        """Every thread, ended (the suite's)."""
        while self.threads:
            self.threads.pop(0).join(timeout)

    def stop(self, run: Run, need: Any, cancel: bool = False) -> None:
        """Nothing to do here: the Job's executor reads Stop and each cancel from the run."""

    def _run(self, run: Run) -> None:
        lock = self.engine.walking(run.repository)
        if not lock.acquire(timeout=self.lock_seconds):
            with self.runs.lock:
                for need in run.needs.values():
                    if need.state == "waiting":
                        self.runs.transition(run, need.name, "blocked", "a walk of that service kept running")
            self.runs.ended_walking(run)
            return
        try:
            try:
                namespace = self._make(run)
            except Exception as e:  # noqa: BLE001 - said on the run: nothing walked
                self.runs.lost(run, f"its Job could not be made ({type(e).__name__}: {str(e)[:300]})")
                return
            self._follow(run, namespace)
        finally:
            lock.release()

    def _make(self, run: Run) -> str:
        namespace, run.commit = self.engine.job_place(run.repository, run.unit)
        if not run.image:
            raise ValueError("the engine names no executor image")
        # Minted before the Job, so a refusal makes nothing; an engine that may not write mints none,
        # and an automatic run's Job gets none (job_manifest).
        stripped = automatic(run)
        github_token = self.engine.fulfil_token() if self.engine.fulfil_token is not None and not stripped else ""
        # The secrets the engine gives this repository's walks (the view-only reader's, for the
        # check before a fulfil): only those, only this repository's, held as long as the run.
        given = {} if stripped else self.engine.walk_secrets(run.repository)
        freezes = getattr(self.engine, "freezes", None)
        admin = freezes is not None and namespace in freezes.admin_namespaces()
        job = self.kube.create(job_manifest(run, namespace, self.engine_url, self.deadline_seconds,
                                            tuple(sorted(given)), admin))
        self.kube.create(token_manifest(run, namespace, job["metadata"]["uid"], github_token, given))
        with self.runs.lock:
            self.runs._note(run, {"need": "", "from": run.state, "to": run.state, "by": "engine",  # noqa: SLF001
                                  "result": f"its Job {job_name(run.id)} walks commit {run.commit[:12]} "
                                            f"in {namespace}, image {run.image}"
                                            + (f", as {run.operation['account']}, no credentials of the namespace's"
                                               if stripped else "")})
        return namespace

    def _follow(self, run: Run, namespace: str) -> None:
        """Until the run ends: the Job looked at every `watch` seconds; failed or gone, the run's
        executor is lost. A Job the API server cannot be asked about `misses` times in a row is lost too.
        Its pod is looked at too: each change shows on the run, and a pod that will not start by
        itself (stuck()) loses the run with why, not at the Job's deadline."""
        missed, made, said = 0, self.clock(), ""
        while True:
            with self.runs.changed:
                if run.ended:
                    return
                self.runs.changed.wait(self.watch)
                if run.ended:
                    return
            try:
                job = self.kube.job(namespace, job_name(run.id))
            except Exception as e:  # noqa: BLE001 - asked again; lost after `misses`
                missed += 1
                if missed >= self.misses:
                    self.runs.lost(run, f"its Job could not be read ({type(e).__name__})")
                    return
                continue
            missed = 0
            why = "its Job is gone" if job is None else ended(job)
            if why:  # an exit posted just before the Job ended has ended the run: lost does nothing then
                self.runs.lost(run, why)
                return
            said = self._pod(run, namespace, made, said)
            if said.startswith("lost: "):
                self.runs.lost(run, said.removeprefix("lost: "))
                return

    def _pod(self, run: Run, namespace: str, made: float, said: str) -> str:
        """The Job's pod, said on the run when it changed; "lost: WHY" when it will not start."""
        try:
            pods = self.kube.pods(namespace, job_name(run.id))
            events = self.kube.events(namespace, job_name(run.id)) if not pods else []
        except Exception:  # noqa: BLE001 - only what the run page shows: the Job itself is still watched
            return said
        why = stuck(pods, events, self.clock() - made, self.unscheduled, self.unmade, self.config_wait)
        if why:
            return f"lost: {why}"
        line = pod_line(pods)
        if line != said:
            with self.runs.lock:
                self.runs._note(run, {"need": "", "from": run.state, "to": run.state, "by": "engine",  # noqa: SLF001
                                      "result": line})
        return line


class Chooser:
    """The engine's executor (inline or job), except for a unit whose block asks for a Job (an
    off-cluster block's executor.namespace): that unit's runs are always the Job executor's, so
    the secrets its fulfils read stay in its namespace and never reach the engine's process. An
    automatic run (upgrades.py) is always a Job's too, stripped (job_manifest)."""

    def __init__(self, runs: Runs, default: Any, job: JobExecutor, wants_job: Callable[[str, str], bool]):
        self.runs, self.default, self.job, self.wants_job = runs, default, job, wants_job
        self.by: dict[str, Any] = {}  # run id -> the executor it was given

    def start(self, run: Run) -> None:
        frozen = self.runs.engine.frozen(run.repository, run.unit)
        if frozen:  # freezes.py: nothing of a frozen unit runs, however it was asked or approved
            self.runs._finish(run, "failed", f"not started: {frozen}")  # noqa: SLF001
            return
        if automatic(run):  # the engine's own: always the stripped Job, never the engine's process
            self.by[run.id] = self.job
            self.job.start(run)
            return
        try:
            wants = self.wants_job(run.repository, run.unit)
        except ValueError as e:  # not known where it runs: refused, never moved to the engine's own process
            self.runs.lost(run, f"not started: {e}")
            return
        if run.operation and not wants:  # the engine's own executor would walk its need as a fulfil
            self.runs._finish(run, "failed", "not started: an operation runs only as the unit's Job")  # noqa: SLF001
            return
        chosen = self.job if wants else self.default
        self.by[run.id] = chosen
        chosen.start(run)

    def stop(self, run: Run, need: Any, cancel: bool = False) -> None:
        self.by.get(run.id, self.default).stop(run, need, cancel)

    def wait(self, timeout: float = 10.0) -> None:
        for executor in {id(e): e for e in (self.default, self.job)}.values():
            executor.wait(timeout)


def chooser(default: Callable[[Runs], Any], kube: Kube, **kwargs: Any) -> Callable[[Runs], Chooser]:
    """A Chooser over the engine's executor and a Job executor."""
    def make(runs: Runs) -> Chooser:
        job = JobExecutor(runs, kube, **kwargs)
        return Chooser(runs, job if default is None else default(runs), job, runs.engine.wants_job)
    return make
