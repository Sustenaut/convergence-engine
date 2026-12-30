"""Steps for the slot switch (switches.feature): switches.py against a faked cluster, freeze,
change lock and release-state pull requests, with switches.json and state.json in a clone."""

from __future__ import annotations

import calendar
import json
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

from convergence import switches as switch_module
from convergence.approvals import Ledger
from convergence.engine import Engine, Service
from convergence import busy
from convergence.freezes import Refused
from convergence.switches import MB
from convergence.ownpull import Went
from convergence.switches import HEAD, Switches
from convergence.walker import Walk

from .fakes import Storage

scenarios("switches.feature")

STATE = "Sustenaut/release-state"
AUTH = "Sustenaut/auth"
RECORDER = "ghcr.io/sustenaut/sustenaut-auth-recorder@sha256:" + "b" * 64
SEED = "ghcr.io/sustenaut/pg-backup@sha256:" + "c" * 64
IMAGES = {"a": "ghcr.io/sustenaut/sustenaut-auth:aaaaaaa", "b": "ghcr.io/sustenaut/sustenaut-auth:bbbbbbb"}
VERSIONS = {"aaaaaaa": "26.8.2", "bbbbbbb": "26.9.0"}
VIEW = ("2026-12-30 10:05:00,000 INFO  [org.infinispan.CLUSTER] (main) ISPN000094: Received new cluster view for "
        "channel ISPN: [keycloak-b-1|0] ({n}) [keycloak-b-1]")


def _at(iso: str) -> float:
    return float(calendar.timegm(time.strptime(iso, "%Y-%m-%dT%H:%M:%SZ")))


class Stopped(BaseException):
    """The engine's pod stopped mid-switch."""


class Kube:
    """The namespace as the switch reads it; each Job ends at once, as its kind does unless told otherwise."""

    def __init__(self) -> None:
        self.made: list[dict[str, Any]] = []
        self.ends: dict[str, tuple[str, str]] = {}
        self.selects = "a"
        self.replicas = {("deployment", "keycloak-b"): 0, ("statefulset", "postgres-b"): 0}
        self.images = dict(IMAGES)
        self.restarts = 0
        self.keycloak_log = VIEW.format(n=1)
        self.walg_log = ('{"fact": "wal_archive", "slot": "b", "standby": true, "pg_wal_bytes": 1}\n'
                         '{"fact": "wal_archive", "slot": "b", "last_backup": "2026-12-30T10:10:00Z", "failed_count": 9}')
        self.hooks: dict[str, Callable[[], None]] = {}
        self.refuse_pod_log = self.old_walg_stale = False
        self.service_misses = 0
        self.old_walg_log = ""  # slot a's sidecar: the fall-back once b serves
        self.slow: dict[str, int] = {}  # Job name -> looks for which it still runs
        self.fail_reads: dict[str, int] = {}  # Job name -> reads of it that fail first
        self.pinned: set[str] = set()  # workloads a scale does not move
        self.refuse_service_after_move = False
        self.refuse_service = self.refuse_workload = self.no_pod = self.no_postgres_pod = False
        self.missing: set[str] = set()
        self.refuse_create: set[str] = set()
        self.deleted: set[str] = set()
        self.unreadable: set[str] = set()
        self.realm = {"metadata": {"name": "auth-realm", "namespace": "auth"}, "spec": {"template": {
            "metadata": {"labels": {"app": "auth-realm", "sustenaut.eu/run-on-deploy": "true", "controller-uid": "x",
                                    "job-name": "auth-realm"}},
            "spec": {"serviceAccountName": "realm", "containers": [{"name": "config", "image": "adorsys",
                     "env": [{"name": "KEYCLOAK_URL", "value": "http://keycloak:8080"},
                             {"name": "KEYCLOAK_AVAILABILITYCHECK_ENABLED", "value": "true"}]}]}}},
            "status": {"succeeded": 1}}

    def create(self, manifest: dict[str, Any]) -> dict[str, Any]:
        if manifest["metadata"]["name"] in self.refuse_create:
            raise RuntimeError("kubectl create Job: forbidden")
        self.made.append(manifest)
        return manifest

    def output(self, name: str) -> tuple[str, str]:
        if name in self.ends:
            return self.ends[name]
        kind = name.rsplit("-", 1)[0]
        said = {"up-postgres": "verdict: scaled postgres-b to 1", "up-keycloak": "verdict: scaled keycloak-b to 1",
                "down-postgres": "verdict: scaled postgres-b to 0", "down-keycloak": "verdict: scaled keycloak-b to 0",
                "seed": "step: copy\nverdict: seeded keycloak on postgres-b from postgres (12 MB)",
                "judge": "verdict: passed", "judge-again": "verdict: passed", "model": "report: 26.9.0\nverdict: reported",
                "realm": "done", "serve": "verdict: serving b", "serve-back": "verdict: serving a",
                "archive": "verdict: archiving b", "fallback-keycloak-s1": "verdict: scaled keycloak-a to 0",
                "fallback-postgres-s1": "verdict: scaled postgres to 0"}[kind]
        return "Complete", said

    def job(self, namespace: str, name: str) -> dict[str, Any] | None:
        if name == "auth-realm":
            return self.realm
        if not any(m["metadata"]["name"] == name for m in self.made) or name in self.deleted:
            return None
        if name in self.hooks:
            self.hooks.pop(name)()
        if self.fail_reads.get(name):
            self.fail_reads[name] -= 1
            raise RuntimeError("kubectl get job: the server is currently unable to handle the request")
        if self.slow.get(name):
            self.slow[name] -= 1
            return {"status": {}}
        condition, said = self.output(name)
        if condition == "Complete":  # what the recorder's Jobs do, as the cluster then reads
            for line in said.replace("\\n", "\n").splitlines():
                if line.startswith("verdict: serving "):
                    self.selects = line.split()[-1]
                elif line.startswith("verdict: scaled "):
                    _, _, workload, _, count = line.split()
                    if workload in self.pinned and count == "0":
                        continue
                    self.replicas[("deployment" if workload.startswith("keycloak") else "statefulset", workload)] = int(count)
        return {"status": {"conditions": [{"type": condition, "status": "True"}]}}

    def logs(self, namespace: str, job: str) -> str:
        if job in self.unreadable:
            raise RuntimeError("kubectl logs: forbidden")
        return self.output(job)[1].replace("\\n", "\n") + "\n"

    def service(self, namespace: str, name: str) -> dict[str, Any] | None:
        if self.service_misses:
            self.service_misses -= 1
            raise RuntimeError("kubectl get service: the server is currently unable to handle the request")
        if self.refuse_service or (self.refuse_service_after_move and any(
                m["metadata"]["name"].startswith("serve-") for m in self.made)):
            raise RuntimeError("kubectl get service: forbidden")
        return {"spec": {"selector": {"app": "keycloak", "sustenaut.eu/slot": self.selects}}}

    def workload(self, namespace: str, kind: str, name: str) -> dict[str, Any] | None:
        if self.refuse_workload:
            raise RuntimeError("kubectl get deployment: forbidden")
        if name in self.missing:
            return None
        slot = "b" if name.endswith("-b") else "a"
        return {"spec": {"replicas": self.replicas.get((kind, name), 1),
                         "template": {"spec": {"containers": [{"name": "keycloak", "image": self.images[slot]}]}}}}

    def selected(self, namespace: str, labels: dict[str, str]) -> list[dict[str, Any]]:
        if "app" in labels:
            return [] if self.no_pod else [{"metadata": {"name": "keycloak-b-1"},
                     "status": {"containerStatuses": [{"name": "keycloak", "restartCount": self.restarts}]}}]
        return [] if self.no_postgres_pod else [{"metadata": {"name": labels["statefulset.kubernetes.io/pod-name"]}}]

    def pod_log(self, namespace: str, pod: str, container: str, since: str = "") -> str:
        if pod == "postgres-0" and self.old_walg_stale:
            assert since == "15m"
            return ""  # its last line is older than that
        if self.refuse_pod_log:
            raise RuntimeError("kubectl logs: forbidden")
        if container == "keycloak":
            return self.keycloak_log
        return self.old_walg_log if pod == "postgres-0" else self.walg_log


class Freezes:
    """freezes.Freezes as a switch uses it: a freeze takes `freezing` looks to freeze, an unfreeze `unfreezing`."""

    def __init__(self) -> None:
        self.cur: dict[str, Any] | None = None
        self.ended: list[dict[str, Any]] = []
        self.made: list[dict[str, Any]] = []
        self.freezing = self.unfreezing = 0
        self.result, self.unfrozen = "frozen", "ended"
        self.stop_after_freeze = self.none = self.refuse = self.stop_at_unfreeze = False

    @property
    def current(self) -> dict[str, Any] | None:
        c = self.cur
        if c is not None and c["state"] == "freezing":
            if self.freezing:
                self.freezing -= 1
            else:
                c["state"] = self.result
        if c is not None and c["state"] == "unfreezing":
            if self.unfreezing:
                self.unfreezing -= 1
            else:
                c["state"] = self.unfrozen
        if c is not None and c["state"] in ("ended", "failed"):
            self.ended.append(c)
            self.cur = None
        return self.cur

    @current.setter
    def current(self, c: dict[str, Any] | None) -> None:
        self.cur = c

    def declared(self) -> dict[str, Any]:
        if self.none:
            return {}
        return {AUTH: SimpleNamespace(image=RECORDER, secret=("auth-secrets", "config-client-secret", "ADMIN_SECRET"))}

    def freeze(self, repository: str, minutes: int, reason: str, by: str, owner: str = "", most: int = 0) -> dict[str, Any]:
        if self.refuse:
            raise Refused("not frozen: an access change is in flight")
        assert self.cur is None
        self.cur = {"id": "f1", "state": "freezing", "minutes": minutes, "most": most, "owner": owner}
        self.made.append(self.cur)
        if self.stop_after_freeze:
            self.stop_after_freeze = False
            raise Stopped
        return self.cur

    def unfreeze(self, freeze_id: str, by: str, owner: str = "") -> None:
        assert self.cur is not None and owner == self.cur["owner"]
        self.cur["state"] = "unfreezing"
        if self.stop_at_unfreeze:
            self.stop_at_unfreeze = False
            raise Stopped


class Changes:
    def __init__(self) -> None:
        self.current: Any = None
        self.file = ""

    def take_file(self, said: str) -> bool:
        if self.file:
            return False
        self.file = said
        return True

    def put_back_file(self, said: str) -> None:
        self.file = said

    def leave_file(self) -> None:
        self.file = ""


class Pulls:
    """OwnPulls with release-state on GitHub: a proposal is kept, and its checks say what they are told."""

    def __init__(self, main: dict[str, Any]) -> None:
        self.main = main
        self.opened: list[dict[str, Any]] = []
        self.closed: list[int] = []
        self.checks = "wait"
        self.extra = False
        self.making = ""  # how GitHub answers when a pull request is made: "", "fails", "says main moved"
        self.then_main: dict[str, Any] | None = None  # main as it is by the time it is made
        self.github = SimpleNamespace(propose=self.propose)

    def state(self, repository: str, ref: str) -> tuple[dict[str, Any], str]:
        if self.then_main is not None:
            self.main = self.then_main
        return json.loads(json.dumps(self.main)), json.dumps(self.main)

    def propose(self, repository: str, branch: str, title: str, text: str, body: str, blob: str) -> dict[str, Any]:
        if self.making == "fails":
            raise RuntimeError("GitHub said 502")
        if self.making == "says main moved":
            return {"status": "conflict"}
        n = len(self.opened) + 1
        self.opened.append({"branch": branch, "title": title, "head": json.loads(text), "body": body})
        return {"status": "opened", "number": n, "url": f"https://github.com/{repository}/pull/{n}", "branch": branch}

    def close(self, repository: str, pull: dict[str, Any]) -> None:
        self.closed.append(pull["number"])

    def step(self, repository: str, pull: dict[str, Any], differs: Any, *, cancel: bool = False,
             must: tuple[str, ...] = ()) -> Went:
        assert must == ("state / valid",)
        if self.checks == "down":
            raise RuntimeError("GitHub said 502")
        if self.checks == "wait":
            return Went()
        if self.checks == "fail":
            self.checks = "wait"
            return Went("failed", "checks failed: state / valid; the pull request was closed")
        head = self.opened[-1]["head"]
        if self.extra:
            head = {**head, "repos": {**head["repos"], "notifier": {"variables": {"X": "1"}}}}
        if problem := differs(head, self.main):
            return Went("failed", f"not merged: {problem}; the pull request was closed")
        return Went("merged", "", "f" * 40)


class World:
    def __init__(self, tmp: Path) -> None:
        self.tmp, self.storage, self.kube, self.freezes, self.changes = tmp, Storage(), Kube(), Freezes(), Changes()
        self.now, self.lines, self.refused, self.unreachable = 0.0, [], "", set()
        self.once: set[str] = set()
        self.busy: list[str] = []
        self.unreadable: set[str] = set()
        self.no_keys = False
        self.shown: list[dict[str, Any]] = []
        self.engine = SimpleNamespace(settings=SimpleNamespace(states=(STATE,)),
                                      clones=SimpleNamespace(path=lambda repository: tmp / repository))
        self.state = {"repos": {"auth": {"variables": {"AUTH_ACTIVE_SLOT": "a", "OTHER": "x"}},
                                "notifier": {"variables": {}}}}
        self.pulls = Pulls(self.state)
        self.entry: dict[str, Any] = {}
        self.switches = self.made()

    def public(self, url: str) -> dict[str, Any]:
        if any(f"/realms/{realm}/" in url for realm in self.once):
            self.once.clear()
            raise RuntimeError("HTTP 502")
        if any(f"/realms/{realm}/" in url for realm in self.unreachable):
            raise RuntimeError("HTTP 502")
        if "well-known" in url:
            return {"issuer": url.split("/.well-known")[0]}
        return {} if self.no_keys else {"keys": [{"kid": "k1"}]}

    def file(self, repository: str, path: str, ref: str) -> str:
        assert (repository, path) == (AUTH, "Dockerfile")
        if ref in self.unreadable:
            raise RuntimeError("GitHub said 404")
        return f"FROM quay.io/keycloak/keycloak\nARG KEYCLOAK_VERSION={VERSIONS[ref]}\n"

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def made(self) -> Switches:
        return Switches(self.engine, self.changes, self.freezes, self.kube, self.pulls,
                        Ledger(self.storage, head=HEAD, name="switch.json"), file=self.file, public=self.public,
                        site="https://convergence.example", log=self.lines.append, clock=lambda: self.now,
                        sleep=self.sleep, new_id=lambda: "s1", threads=False)

    def declare(self, **changed: Any) -> None:
        self.entry = {
            "unit": "auth", "namespace": "auth", "account": "switch", "seed": SEED,
            "database": {"name": "keycloak", "user": "keycloak", "secret": {"name": "auth-secrets", "key": "db-password"}},
            "seed_empty": ["jgroups_ping"], "model_query": "select version from migration_model",
            "slots": {"a": {"keycloak": "keycloak-a", "postgres": "postgres"},
                      "b": {"keycloak": "keycloak-b", "postgres": "postgres-b"}},
            "configmap": "slot", "variable": "AUTH_ACTIVE_SLOT", "realm_job": "auth-realm",
            "public": "https://auth.example", "realms": ["sustenaut", "family", "team"], "max_minutes": 60, **changed}
        self.write()

    def write(self) -> None:
        clone = self.tmp / STATE
        clone.mkdir(parents=True, exist_ok=True)
        (clone / "switches.json").write_text(json.dumps({"version": 1, "switches": {AUTH: self.entry}}))
        (clone / "state.json").write_text(json.dumps(self.state))

    def job(self, name: str) -> dict[str, Any]:
        return next(m for m in self.kube.made if m["metadata"]["name"] == name)

    def last(self) -> dict[str, Any]:
        return self.switches.ended[-1] if self.switches.current is None else self.switches.current


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def _env(manifest: dict[str, Any]) -> dict[str, Any]:
    container = manifest["spec"]["template"]["spec"]["containers"][0]
    return {e["name"]: e.get("value", e.get("valueFrom")) for e in container.get("env") or []}


# --- Given

@given("release-state declares a switch of Sustenaut/auth, and slot \"a\" serves")
def declared(world: World) -> None:
    world.declare()


@given(parsers.parse("the switcher, at {iso}"))
def at(world: World, iso: str) -> None:
    world.now = _at(iso)


@given(parsers.parse('Service keycloak serves slot "{slot}"'))
def serves(world: World, slot: str) -> None:
    world.kube.selects = slot


@given("the standby's Keycloak has 1 replica")
def keycloak_up(world: World) -> None:
    world.kube.replicas[("deployment", "keycloak-b")] = 1


@given("the standby's PostgreSQL has 1 replica")
def postgres_up(world: World) -> None:
    world.kube.replicas[("statefulset", "postgres-b")] = 1


@given("a freeze is current")
def freeze_current(world: World) -> None:
    world.freezes.current = {"id": "f0", "state": "frozen", "owner": ""}


@given("an access change is in flight")
def change_in_flight(world: World) -> None:
    world.changes.current = object()


@given(parsers.parse('the Job "{name}" will end "{condition}" saying "{said}"'))
def job_will_end(world: World, name: str, condition: str, said: str) -> None:
    world.kube.ends[name] = (condition, said)


@given(parsers.parse("the candidate's log shows a cluster view of {n:d} members"))
def cluster_of(world: World, n: int) -> None:
    world.kube.keycloak_log = VIEW.format(n=1) + "\n" + VIEW.format(n=n)


@given(parsers.parse('switches.json allows errors matching "{pattern}"'))
def allows(world: World, pattern: str) -> None:
    world.declare(allowed_errors=[pattern])


@given(parsers.parse('the candidate\'s log has ERROR lines from "{logger}" twice, one of them "{code}"'))
def error_lines(world: World, logger: str, code: str) -> None:
    world.kube.keycloak_log += (f"\n2026-12-30 10:06:00,000 ERROR [{logger}] (executor-1) {code}: something\n"
                                f"2026-12-30 10:06:01,000 ERROR [{logger}] (executor-2) KC-SERVICES0099: "
                                "user secret-person@example.eu failed")


@given("the candidate restarted once")
def restarted(world: World) -> None:
    world.kube.restarts = 1


@given(parsers.parse('the public address does not answer for realm "{realm}"'))
def unreachable(world: World, realm: str) -> None:
    world.unreachable.add(realm)


@given(parsers.parse('the switch will be cancelled by {by} while "{name}" runs'))
def cancel_while(world: World, by: str, name: str) -> None:
    world.kube.hooks[name] = lambda: world.switches.cancel("s1", by)


@given(parsers.parse('the switch\'s end passes while "{name}" runs'))
def end_passes(world: World, name: str) -> None:
    def later() -> None:
        world.now += 61 * 60
    world.kube.hooks[name] = later


@given("the switch's declare pull request will wait")
def pull_waits(world: World) -> None:
    world.pulls.checks = "wait"


@given("the new slot's wal-g sidecar says its base backup failed")
def base_backup_failed(world: World) -> None:
    world.kube.walg_log = '{"fact": "wal_base_backup", "ok": false}'


@given(parsers.parse("the standby's Keycloak runs an image whose Dockerfile says {new}, the serving one {old}"))
def versions(world: World, new: str, old: str) -> None:
    assert (VERSIONS["bbbbbbb"], VERSIONS["aaaaaaa"]) == (new, old)


@given(parsers.parse('switches.json\'s switch has {change}'))
def unsound(world: World, change: str) -> None:
    if change == "no slots":
        world.declare()
        del world.entry["slots"]
        world.write()
        return
    key, _, value = change.partition(" ")
    world.declare(**{key: json.loads(value)})


# --- When

@when(parsers.parse('{by} switches {repository} because "{reason}"'))
def switch(world: World, by: str, repository: str, reason: str) -> None:
    try:
        world.switches.switch(repository, reason, by)
    except Refused as e:
        world.refused = str(e)


@when(parsers.parse('{by} switches Sustenaut/auth because "{reason}", and the engine stops while "{name}" runs'))
def switch_then_stop(world: World, by: str, reason: str, name: str) -> None:
    def stop() -> None:
        raise Stopped
    world.kube.hooks[name] = stop
    with pytest.raises(Stopped):
        world.switches.switch(AUTH, reason, by)


@when("the engine starts again")
def restart(world: World) -> None:
    world.switches = world.made()
    world.switches.start()


@when(parsers.parse('{by} cancels the switch "{switch_id}"'))
def cancel(world: World, by: str, switch_id: str) -> None:
    try:
        world.switches.cancel(switch_id, by)
    except Refused as e:
        world.refused = str(e)


@when(parsers.parse('{by} ends the switch "{switch_id}"'))
def end(world: World, by: str, switch_id: str) -> None:
    world.switches.end(switch_id, by)


@when("the pull request's checks pass and the switcher looks")
def checks_pass(world: World) -> None:
    world.pulls.checks = "pass"
    world.switches.tick()


@when(parsers.parse('the pull request\'s check "{name}" fails and the switcher looks'))
def check_fails(world: World, name: str) -> None:
    world.pulls.checks = "fail"
    world.switches.tick()


@when(parsers.parse('{by} declares the switch "{switch_id}" again, and the switcher looks'))
def declare_again(world: World, by: str, switch_id: str) -> None:
    world.switches.declare_again(switch_id, by)
    world.switches.tick()


@when("someone adds a second change to the pull request, its checks pass, and the switcher looks")
def extra_change(world: World) -> None:
    world.pulls.extra = True
    world.pulls.checks = "pass"
    world.switches.tick()


@when("the switcher reads the declarations")
def reads(world: World) -> None:
    world.switches.declared()


@when("the switcher looks, and a round walks Sustenaut/auth")
def round_walks(world: World) -> None:
    world.switches.tick()

    class Rounds:
        _record = Engine._record

    rounds = Rounds()
    rounds.freezes, rounds.switches, rounds.log, rounds.published = None, world.switches, world.lines.append, []
    rounds._publish = rounds.published.append
    rounds._record(Service(AUTH), Walk(AUTH, "2026-12-30T10:00:00Z", 1.0,
                                       [{"service": {"unit": "auth"}, "needs": [], "summary": {}}]))
    world.document = rounds.published[-1]


# --- Then

@then(parsers.parse('the switch is "{state}" from "{source}" to "{target}"'))
def switch_is(world: World, state: str, source: str, target: str) -> None:
    c = world.switches.current
    assert c is not None and (c["state"], c["from"], c["to"]) == (state, source, target), c


@then(parsers.parse('the switch\'s steps read "{steps}"'))
def steps_read(world: World, steps: str) -> None:
    c = world.last()
    assert ", ".join(f"{k} {v['state']}" for k, v in c["steps"].items()) == steps, c["steps"]


@then(parsers.parse('the Jobs made are "{names}"'))
def jobs_made(world: World, names: str) -> None:
    assert ", ".join(m["metadata"]["name"] for m in world.kube.made) == names


@then(parsers.parse('the Jobs made end with "{names}"'))
def jobs_end_with(world: World, names: str) -> None:
    made = ", ".join(m["metadata"]["name"] for m in world.kube.made)
    assert made.endswith(names), made


@then(parsers.parse('the Job "{name}" runs "{command}"'))
def job_runs(world: World, name: str, command: str) -> None:
    container = world.job(name)["spec"]["template"]["spec"]["containers"][0]
    assert " ".join(container["command"]) == command, container["command"]


@then("the freeze was held by the switch for 60 minutes, and has ended")
def freeze_held(world: World) -> None:
    assert world.freezes.current is None
    f = world.freezes.ended[-1]
    assert (f["owner"], f["minutes"], f["most"]) == ("s1", 60, 60), f


@then("the freeze has ended")
def freeze_ended(world: World) -> None:
    assert world.freezes.current is None and world.freezes.ended


@then(parsers.parse('release-state\'s pull request changes AUTH_ACTIVE_SLOT from "{old}" to "{new}" alone'))
def pull_changes(world: World, old: str, new: str) -> None:
    opened = world.pulls.opened[-1]
    head = opened["head"]
    assert head["repos"]["auth"]["variables"] == {"AUTH_ACTIVE_SLOT": new, "OTHER": "x"}
    assert {k: v for k, v in head["repos"].items() if k != "auth"} == {k: v for k, v in world.state["repos"].items()
                                                                         if k != "auth"}
    assert opened["branch"].startswith("settings/switch-auth-s1") and old in opened["title"]
    assert world.changes.file  # it holds state.json until merged


@then(parsers.parse('no switch is current, the last ended "{state}"'))
def none_current(world: World, state: str) -> None:
    assert world.switches.current is None, world.switches.current
    assert world.switches.ended[-1]["state"] == state, world.switches.ended[-1]
    assert not world.changes.file


@then("the switch no longer holds its freeze")
def not_held(world: World) -> None:
    assert not world.switches.running("s1")


@then(parsers.parse('the switch is refused, saying "{text}"'))
def refused(world: World, text: str) -> None:
    assert text in world.refused, world.refused


@then("no Job was made")
def no_job(world: World) -> None:
    assert not world.kube.made


@then(parsers.parse('the last switch says "{text}"'))
@then(parsers.parse('the current switch says "{text}"'))
def says(world: World, text: str) -> None:
    assert text in world.last().get("why", ""), world.last().get("why")


@then(parsers.parse('the last switch does not say "{text}"'))
def does_not_say(world: World, text: str) -> None:
    assert text not in json.dumps(world.last()) and text not in json.dumps(world.storage.__dict__, default=str)


@then(parsers.parse('the switch says lost "{text}"'))
def lost(world: World, text: str) -> None:
    assert world.last()["lost"] == text


@then(parsers.parse('the Job "{name}" runs the recorder image by digest as "{account}" in "{namespace}", with only the '
                    'declared secret, and its pods are freezers'))
def recorder_job(world: World, name: str, account: str, namespace: str) -> None:
    m = world.job(name)
    spec = m["spec"]["template"]["spec"]
    assert m["metadata"]["namespace"] == namespace and spec["serviceAccountName"] == account
    assert spec["containers"][0]["image"] == RECORDER
    assert spec["containers"][0]["command"] == ["python", "/recorder/switch.py", "serve", "b"]
    assert _env(m)["ADMIN_SECRET"] == {"secretKeyRef": {"name": "auth-secrets", "key": "config-client-secret"}}
    assert [e for e in _env(m).values() if isinstance(e, dict)] == [_env(m)["ADMIN_SECRET"]]
    assert m["spec"]["template"]["metadata"]["labels"]["sustenaut/role"] == "freezer"


@then(parsers.parse('the Job "{name}" runs "{command}" from the seed image as "{account}"'))
def seed_runs(world: World, name: str, command: str, account: str) -> None:
    spec = world.job(name)["spec"]["template"]["spec"]
    assert spec["containers"][0]["image"] == SEED and spec["serviceAccountName"] == account
    assert " ".join(spec["containers"][0]["command"]) == command


@then(parsers.parse('the Job "{name}" mounts ConfigMap "{configmap}" at "{path}" and reads PGPASSWORD from "{secret}" '
                    'key "{key}"'))
def seed_mounts(world: World, name: str, configmap: str, path: str, secret: str, key: str) -> None:
    m = world.job(name)
    spec = m["spec"]["template"]["spec"]
    assert {"name": "slot", "configMap": {"name": configmap}} in spec["volumes"]
    assert {"name": "slot", "mountPath": path, "readOnly": True} in spec["containers"][0]["volumeMounts"]
    assert _env(m)["PGPASSWORD"] == {"secretKeyRef": {"name": secret, "key": key}}
    assert _env(m)["PGBACKUP_ACTIVE_FILE"] == f"{path}/active"


@then(parsers.parse('the Job "{name}" is told SEED_FROM "{source}", SEED_TO "{target}", SEED_TO_SLOT "{slot}" and '
                    'SEED_EMPTY "{empty}"'))
def seed_told(world: World, name: str, source: str, target: str, slot: str, empty: str) -> None:
    env = _env(world.job(name))
    assert (env["SEED_FROM"], env["SEED_TO"], env["SEED_TO_SLOT"], env["SEED_EMPTY"]) == (source, target, slot, empty)


@then(parsers.parse('the Job "{name}" sets KEYCLOAK_URL "{url}" and IMPORT_CACHE_ENABLED "{cache}"'))
def realm_env(world: World, name: str, url: str, cache: str) -> None:
    env = _env(world.job(name))
    assert (env["KEYCLOAK_URL"], env["IMPORT_CACHE_ENABLED"]) == (url, cache)
    assert env["KEYCLOAK_AVAILABILITYCHECK_ENABLED"] == "true"


@then(parsers.parse('the Job "{name}" runs as "{account}" and its pods are freezers without the run-on-deploy label'))
def realm_account(world: World, name: str, account: str) -> None:
    template = world.job(name)["spec"]["template"]
    labels = template["metadata"]["labels"]
    assert template["spec"]["serviceAccountName"] == account
    assert labels == {"app": "auth-realm", "sustenaut/role": "freezer"}, labels


@then(parsers.parse('release-state\'s pull request was opened {n:d} times'))
def opened_times(world: World, n: int) -> None:
    assert len(world.pulls.opened) == n


@then(parsers.parse('the Job "{name}" was made once'))
def made_once(world: World, name: str) -> None:
    assert [m["metadata"]["name"] for m in world.kube.made].count(name) == 1


@then("the freeze was made once")
def freeze_once(world: World) -> None:
    assert len(world.freezes.made) == 1


@then(parsers.parse('the need "{need}" is "{state}", saying "{text}"'))
def need_is(world: World, need: str, state: str, text: str) -> None:
    found = next(n for n in world.document["needs"] if n["id"] == need)
    assert found["state"] == state and text in found["summary"], found
    assert world.document["summary"]["missing"] == 1


@then(parsers.parse('the console\'s job "{job}" is blocked, saying "{text}"'))
def job_blocked(world: World, job: str, text: str) -> None:
    offered = world.switches.job()
    assert offered["id"] == job and text in offered["blocked"], offered["blocked"]


@then(parsers.parse('the console\'s run "{run}" is "{state}", saying "{text}"'))
def run_is(world: World, run: str, state: str, text: str) -> None:
    row = switch_module.run_of(world.switches.view_one(world.switches.current))
    assert (row["id"], row["state"], row["step"]) == (run, state, text), row
    assert "A deploy ends the way back to slot a" in row["note"]


@then(parsers.parse('the switcher\'s problem says "{text}"'))
def problem(world: World, text: str) -> None:
    assert text in world.switches.problem, world.switches.problem
    assert not world.switches.declared()


# --- The edges

@given("release-state declares no freeze of it")
def no_freeze(world: World) -> None:
    world.freezes.none = True


@given("Service keycloak can't be read")
def service_unreadable(world: World) -> None:
    world.kube.refuse_service = True


@given("Service keycloak serves no slot")
def no_slot(world: World) -> None:
    world.kube.selects = ""


@given(parsers.parse("there is no StatefulSet {name}"))
def no_statefulset(world: World, name: str) -> None:
    world.kube.missing.add(name)


@given(parsers.parse('the standby\'s Keycloak image is tagged "{tag}"'))
def tagged(world: World, tag: str) -> None:
    world.kube.images["b"] = f"ghcr.io/sustenaut/sustenaut-auth:{tag}"


@given(parsers.parse('GitHub can\'t give the Dockerfile at "{commit}"'))
def dockerfile_unreadable(world: World, commit: str) -> None:
    world.unreadable.add(commit)


@given(parsers.parse('the freeze takes {n:d} looks to freeze, then is "{state}"'))
def slow_freeze(world: World, n: int, state: str) -> None:
    world.freezes.freezing, world.freezes.result = n, state


@given("the freeze will not unfreeze")
def stays_frozen(world: World) -> None:
    world.freezes.unfrozen = "unfreeze-failed"


@given(parsers.parse("the unfreeze takes {n:d} looks"))
def slow_unfreeze(world: World, n: int) -> None:
    world.freezes.unfreezing = n


@given("the candidate has no pod")
def no_pod(world: World) -> None:
    world.kube.no_pod = True


@given("the live realm Job is gone")
def realm_gone(world: World) -> None:
    world.kube.realm = None


@given(parsers.parse('the cluster refuses to make "{name}"'))
def refuses_create(world: World, name: str) -> None:
    world.kube.refuse_create.add(name)


@given(parsers.parse('the Job "{name}" is deleted as it runs'))
def deleted(world: World, name: str) -> None:
    world.kube.deleted.add(name)


@given(parsers.parse('the Job "{name}" never ends'))
def never_ends(world: World, name: str) -> None:
    world.kube.ends[name] = ("Running", "")


@given(parsers.parse('the output of "{name}" can\'t be read'))
def output_unreadable(world: World, name: str) -> None:
    world.kube.unreadable.add(name)


@given("the public address gives no key set")
def no_keys(world: World) -> None:
    world.no_keys = True


@given(parsers.parse("the new slot's wal-g sidecar's last line is {line}"))
def walg_line(world: World, line: str) -> None:
    if line == "nothing, having no pod":
        world.kube.no_postgres_pod = True
    else:
        world.kube.walg_log = line.strip("'")


@given("another change holds state.json")
def file_held(world: World) -> None:
    world.changes.file = "someone's settings change"


@given(parsers.parse("GitHub {how} when the pull request is made"))
def making(world: World, how: str) -> None:
    world.pulls.making = how


@given(parsers.parse('release-state\'s main declares slot "{slot}" by the time the pull request is made'))
def main_moved_early(world: World, slot: str) -> None:
    world.pulls.then_main = {"repos": {"auth": {"variables": {"AUTH_ACTIVE_SLOT": slot}}}}


@given("the engine stops just after the freeze is made")
def stop_after_freeze(world: World) -> None:
    world.freezes.stop_after_freeze = True


@given(parsers.parse('release-state declares slot "{slot}"'))
def declares_slot(world: World, slot: str) -> None:
    world.state["repos"]["auth"]["variables"]["AUTH_ACTIVE_SLOT"] = slot
    world.write()


@given("storage refuses every write")
def storage_refuses(world: World) -> None:
    world.storage.refuse_writes = True


@given(parsers.parse('the switch will be cancelled twice by {by} while "{name}" runs'))
def cancel_twice(world: World, by: str, name: str) -> None:
    def twice() -> None:
        world.switches.cancel("s1", by)
        world.switches.cancel("s1", by)
    world.kube.hooks[name] = twice


@given(parsers.parse('the console is looked at while "{name}" runs, before and after a Cancel'))
def console_looks(world: World, name: str) -> None:
    def look() -> None:
        assert world.switches.running("s1") and not world.switches.running("s9")
        world.shown.append(switch_module.run_of(world.switches.view_one(world.switches.current)))
        world.switches.cancel("s1", "owner@example.eu")
        world.shown.append(switch_module.run_of(world.switches.view_one(world.switches.current)))
    world.kube.hooks[name] = look


@given(parsers.parse("switches.json is the text '{text}'"))
def switches_text(world: World, text: str) -> None:
    world.declare()
    (world.tmp / STATE / "switches.json").write_text(text)


@given("release-state has no switches.json")
def no_switches(world: World) -> None:
    (world.tmp / STATE / "switches.json").unlink()


@when(parsers.parse('{by} switches Sustenaut/auth because "{reason}", and the engine stops'))
def switch_stops(world: World, by: str, reason: str) -> None:
    with pytest.raises(Stopped):
        world.switches.switch(AUTH, reason, by)


@when(parsers.parse('{by} switches Sustenaut/auth because "{reason}", in a thread of its own'))
def switch_thread(world: World, by: str, reason: str) -> None:
    world.switches.use_threads = True
    world.switches.switch(AUTH, reason, by)
    world.switches.wait()


@when("state.json is free again and the switcher looks")
def file_free(world: World) -> None:
    world.changes.file = ""
    world.switches.tick()


@when(parsers.parse('release-state\'s main declares slot "{slot}" by the time the checks pass, and the switcher looks'))
def main_moved_late(world: World, slot: str) -> None:
    world.pulls.main = {"repos": {"auth": {"variables": {"AUTH_ACTIVE_SLOT": slot}}}}
    world.pulls.checks = "pass"
    world.switches.tick()


@when(parsers.parse('{by} declares the switch "{switch_id}" again'))
def declare_again_refused(world: World, by: str, switch_id: str) -> None:
    try:
        world.switches.declare_again(switch_id, by)
    except Refused as e:
        world.refused = str(e)


@when("switches.json is gone and the switcher looks")
def gone_looks(world: World) -> None:
    (world.tmp / STATE / "switches.json").unlink()
    world.switches.tick()


@when("switches.json is gone, and the engine starts again")
def gone_restart(world: World) -> None:
    (world.tmp / STATE / "switches.json").unlink()
    restart(world)


@when("the engine starts again, with the change lock forgotten")
def restart_forgetting(world: World) -> None:
    world.changes = Changes()
    restart(world)


@when("the cluster and GitHub fail as the switcher looks")
def all_fail(world: World) -> None:
    world.kube.refuse_workload = True
    world.pulls.checks = "down"
    world.switches.tick()


@when(parsers.parse('{by} ends the switch "{switch_id}", refused'))
def end_refused(world: World, by: str, switch_id: str) -> None:
    try:
        world.switches.end(switch_id, by)
    except Refused as e:
        world.refused = str(e)


@then(parsers.parse('the switcher logged "{text}"'))
def logged(world: World, text: str) -> None:
    assert any(text in line for line in world.lines), world.lines


@then(parsers.parse('the console\'s run "{run}" can "{do}"'))
def run_can(world: World, run: str, do: str) -> None:
    row = switch_module.run_of(world.switches.view_one(world.switches.current))
    assert row["id"] == run and do in [c["do"] for c in row["can"]], row["can"]


@then(parsers.parse('the switch\'s step "{step}" is "{state}"'))
def step_is(world: World, step: str, state: str) -> None:
    assert world.last()["steps"][step]["state"] == state, world.last()["steps"]


@then("state.json is free")
def file_free_then(world: World) -> None:
    assert not world.changes.file


@then("state.json is held by the switch")
def file_held_then(world: World) -> None:
    assert "switch s1" in world.changes.file


@then("the round has no switch need")
def no_need(world: World) -> None:
    assert world.document["needs"] == []


@then(parsers.parse('the console showed "{first}" with Cancel, then "{second}" without'))
def console_showed(world: World, first: str, second: str) -> None:
    before, after = world.shown
    assert before["step"] == first and before["can"] == [{"do": "cancel", "title": "Cancel"}], before
    assert after["step"] == second and after["can"] == [], after


@then(parsers.parse('the console\'s view has the switch "{switch_id}" ended "{state}", and declares Sustenaut/auth'))
def console_view(world: World, switch_id: str, state: str) -> None:
    view = world.switches.view()
    assert view["current"] is None and view["ended"][0]["id"] == switch_id and view["ended"][0]["state"] == state
    assert view["declared"][AUTH]["slots"] == ["a", "b"]
    assert switch_module.run_of(view["ended"][0])["state"] == "stopped"


@then("the switcher declares nothing, with no problem")
def declares_nothing(world: World) -> None:
    assert world.switches.declared() == {} and world.switches.problem == ""


@given("the freeze is refused")
def freeze_refused(world: World) -> None:
    world.freezes.refuse = True


@when("the switcher looks")
def looks(world: World) -> None:
    world.switches.tick()


# --- The console

def _jobs(world: World, method: str, path: str = "", **sent: Any) -> Any:
    if not hasattr(world, "client"):
        from fastapi.testclient import TestClient

        from convergence.approvals import Approvals
        from convergence.clones import Clones
        from convergence.config import settings

        from convergence.journals import Journals
        from convergence.page import create_app
        engine = Engine(settings({"CONVERGENCE_WORK": str(world.tmp)}), Clones(world.tmp), lambda: "t", None,
                        base_env={})
        console = SimpleNamespace(at_console=lambda bearer: SimpleNamespace(name="owner@example.eu",
                                                                            groups=("convergence",)))
        world.client = TestClient(create_app(engine, Journals(world.storage), Approvals(engine, Ledger(world.storage),
                                                                                       log=lambda line: None),
                                             console, site="https://convergence.example",
                                             console="https://console.example", key=b"switches-test-key",
                                             switches=world.switches), follow_redirects=False)
    return world.client.request(method, f"/console/jobs{path}", **sent)


@when("the console asks for the jobs")
def asks_jobs(world: World) -> None:
    world.answer = _jobs(world, "GET")


@when("the console asks for the runs")
def asks_runs(world: World) -> None:
    world.answer = _jobs(world, "GET", "/runs")


@when(parsers.parse('the console starts "{job}" for {repository} because "{reason}"'))
def console_starts(world: World, job: str, repository: str, reason: str) -> None:
    world.answer = _jobs(world, "POST", f"/{job}/start", json={"values": {"repository": repository, "reason": reason}})


@when(parsers.parse('the console asks "{do}" of the switch "{id_}"'))
def console_asks(world: World, do: str, id_: str) -> None:
    world.answer = _jobs(world, "POST", f"/runs/{id_}/{do}", json={})


@then(parsers.parse('the console\'s job "{job}" asks "{names}", and is not blocked'))
def console_job(world: World, job: str, names: str) -> None:
    offered = next(j for j in world.answer.json()["jobs"] if j["id"] == job)
    assert ", ".join(a["name"] for a in offered["asks"]) == names and offered["blocked"] == "", offered


@then(parsers.parse('the console\'s answer is the run "{id_}", "{state}"'))
def console_answer(world: World, id_: str, state: str) -> None:
    assert world.answer.status_code == 200, world.answer.text
    run = world.answer.json()["run"]
    assert (run["id"], run["state"]) == (id_, state), run


@then(parsers.parse('the console\'s runs include "{id_}", "{state}"'))
def console_runs(world: World, id_: str, state: str) -> None:
    runs = world.answer.json()["runs"] if "runs" in world.answer.json() else world.answer.json()["operations"]
    assert any((r["id"], r["state"]) == (id_, state) for r in runs), runs


@then(parsers.parse("the console's answer is {status:d}, saying \"{text}\""))
def console_refused(world: World, status: int, text: str) -> None:
    assert world.answer.status_code == status and text in world.answer.text, world.answer.text


# --- Going back, a Cancel against the move, the declaration (review AX1 to AX5)

@given(parsers.parse('the Job "{name}" takes {n:d} looks'))
def slow_job(world: World, name: str, n: int) -> None:
    world.kube.slow[name] = n


@given(parsers.parse("{workload} stays at 1 replica once started"))
def pinned(world: World, workload: str) -> None:
    world.kube.pinned.add(workload)


@given("Service keycloak can't be read once the Service is moved")
def service_unreadable_after(world: World) -> None:
    world.kube.refuse_service_after_move = True


@given(parsers.parse('/busy is looked at while "{name}" runs'))
def busy_looks(world: World, name: str) -> None:
    def look() -> None:
        world.busy += [r["state"] for r in busy.view(SimpleNamespace(asks={}), switches=world.switches)["open"]]
    world.kube.hooks[name] = look


@given("the engine stops as the freeze is ended")
def stop_at_unfreeze(world: World) -> None:
    world.freezes.stop_at_unfreeze = True


@given(parsers.parse('the public address does not answer for realm "{realm}" the first time'))
def public_once(world: World, realm: str) -> None:
    world.once.add(realm)


@then(parsers.parse('Service keycloak selects slot "{slot}"'))
def selects(world: World, slot: str) -> None:
    assert world.kube.selects == slot


@then(parsers.parse('no Job "{name}" was made'))
def not_made(world: World, name: str) -> None:
    assert all(m["metadata"]["name"] != name for m in world.kube.made)


@then("the standby is at 0 replicas")
def standby_zero(world: World) -> None:
    assert world.kube.replicas[("deployment", "keycloak-b")] == 0, world.kube.replicas
    assert world.kube.replicas[("statefulset", "postgres-b")] == 0, world.kube.replicas


@then(parsers.parse('/busy said "{first}", then "{second}"'))
def busy_said(world: World, first: str, second: str) -> None:
    assert world.busy == [first, second], world.busy


@then("/busy lists nothing now")
def busy_now(world: World) -> None:
    assert busy.view(SimpleNamespace(asks={}), switches=world.switches) == {"format": busy.FORMAT, "busy": False,
                                                                         "open": []}


@then("the pull request was closed")
def pull_closed(world: World) -> None:
    assert world.pulls.closed == [1]


@then("the switch was not cancelled")
def not_cancelled(world: World) -> None:
    assert not world.last().get("cancelled_by") and not world.refused


@given(parsers.parse('reading the Job "{name}" fails {n:d} times'))
def fail_reads(world: World, name: str, n: int) -> None:
    world.kube.fail_reads[name] = n


@given(parsers.parse('reading the Job "{name}" always fails'))
def fail_always(world: World, name: str) -> None:
    world.kube.fail_reads[name] = 10**6


@when("the switch's end passes")
def end_passes(world: World) -> None:
    world.now += 2 * 3600


@then(parsers.parse('the last switch says "{text}" once'))
def says_once(world: World, text: str) -> None:
    assert world.last().get("why", "").count(text) == 1, world.last().get("why")


# --- The fall-back's WAL

def _switched(world: World) -> None:
    world.switches.switch(AUTH, "Keycloak 26.9.0", "owner@example.eu")
    world.pulls.checks = "pass"
    world.switches.tick()
    assert world.switches.current is None and world.switches.ended[-1]["state"] == "switched"
    world.state["repos"]["auth"]["variables"]["AUTH_ACTIVE_SLOT"] = "b"  # as the merged pull request leaves it
    world.write()


def _row(world: World) -> dict[str, Any]:
    return world.switches.current if world.switches.current is not None else world.switches.ended[-1]


@given("a switch from slot a to slot b has ended switched")
def switched(world: World) -> None:
    _switched(world)


@given(parsers.parse("the old slot's wal-g sidecar says it keeps {mb:d} MB of WAL"))
@when(parsers.parse("the old slot's wal-g sidecar says it keeps {mb:d} MB of WAL"))
def old_wal(world: World, mb: int) -> None:
    world.kube.old_walg_log = (f'{{"fact": "wal_archive", "slot": "a", "standby": true, "pg_wal_bytes": {mb * MB}}}\n'
                               'not a line\n')


@given("the old slot's wal-g sidecar has written nothing for 20 minutes")
def old_stale(world: World) -> None:
    world.kube.old_walg_log = '{"fact": "wal_archive", "slot": "a", "standby": true, "pg_wal_bytes": 1}'
    world.kube.old_walg_stale = True


@given(parsers.parse("the new slot's wal-g sidecar says standby, keeping {mb:d} MB of WAL"))
def new_standby(world: World, mb: int) -> None:
    world.kube.walg_log += f'\n{{"fact": "wal_archive", "slot": "b", "standby": true, "pg_wal_bytes": {mb * MB}}}'


@given("a deploy has put the old slot at 0")
def deployed(world: World) -> None:
    world.kube.replicas[("deployment", "keycloak-a")] = world.kube.replicas[("statefulset", "postgres")] = 0


@given(parsers.parse('Service keycloak is moved back to slot "{slot}" by hand'))
def moved_back(world: World, slot: str) -> None:
    world.kube.selects = slot


@given("the old slot's PostgreSQL pod can't be read")
def old_pod_unread(world: World) -> None:
    world.kube.refuse_pod_log = True


@given(parsers.parse('a switch is asked for, and /busy looked at, while "{name}" runs'))
def switch_while(world: World, name: str) -> None:
    def ask() -> None:
        try:
            world.switches.switch(AUTH, "again", "owner@example.eu")
        except Refused as e:
            world.refused = str(e)
        world.busy += [r["state"] for r in busy.view(SimpleNamespace(asks={}), switches=world.switches)["open"]]
    world.kube.hooks[name] = ask


@when(parsers.parse("{minutes:d} minutes pass"))
def minutes_pass(world: World, minutes: int) -> None:
    world.now += minutes * 60


@when("the switcher looks, and the engine stops while ending the fall-back")
def look_stop(world: World) -> None:
    def stop() -> None:
        raise Stopped
    world.kube.hooks["fallback-postgres-s1-1"] = stop
    with pytest.raises(Stopped):
        world.switches.tick()


@then(parsers.parse('the switch\'s fall-back is "{state}"'))
def fallback_is(world: World, state: str) -> None:
    assert _row(world).get("fallback", {}).get("state") == state, _row(world).get("fallback")


@then(parsers.parse('the switch\'s fall-back is "{state}" at {mb:d} MB, from {start:d}, of {most:d}'))
def fallback_at(world: World, state: str, mb: int, start: int, most: int) -> None:
    f = _row(world)["fallback"]
    assert (f["state"], f["mb"], f["start_mb"], f["most"]) == (state, mb, start, most), f


@then(parsers.parse('the switch\'s fall-back says "{text}"'))
def fallback_says(world: World, text: str) -> None:
    assert text in _row(world)["fallback"].get("why", ""), _row(world)["fallback"]


@then("the old slot is at 0 replicas")
def old_zero(world: World) -> None:
    assert world.kube.replicas[("deployment", "keycloak-a")] == 0 == world.kube.replicas[("statefulset", "postgres")]


@then("the old slot's PostgreSQL is at 0 replicas, its Keycloak not")
def old_pg_zero(world: World) -> None:
    assert world.kube.replicas[("statefulset", "postgres")] == 0, world.kube.replicas
    assert world.kube.replicas.get(("deployment", "keycloak-a"), 1) == 1, world.kube.replicas


@then(parsers.parse('the console\'s view of the switch shows its fall-back "{state}"'))
def view_fallback(world: World, state: str) -> None:
    assert world.switches.view_one(_row(world))["fallback"]["state"] == state


@then(parsers.parse('/busy said only "{text}"'))
def busy_one(world: World, text: str) -> None:
    assert world.busy == [text], world.busy


@given("the old slot's PostgreSQL has no pod")
def old_no_pod(world: World) -> None:
    world.kube.no_postgres_pod = True


@given(parsers.parse("Service keycloak can't be read for the next {n:d} reads"))
def service_misses(world: World, n: int) -> None:
    world.kube.service_misses = n


@given("the old slot's PostgreSQL pod log can't be read")
@when("the old slot's PostgreSQL pod log can't be read")
def old_log_unread(world: World) -> None:
    world.kube.refuse_pod_log = True


@when("the old slot's PostgreSQL pod log can be read again")
def old_log_read(world: World) -> None:
    world.kube.refuse_pod_log = False


@when("someone scales keycloak-a to 0 by hand")
def keycloak_a_zero(world: World) -> None:
    world.kube.replicas[("deployment", "keycloak-a")] = 0


@when("the old slot's sidecar gives no size")
def old_no_size(world: World) -> None:
    world.kube.old_walg_log = '{"fact": "wal_archive", "slot": "a", "standby": true, "pg_wal_bytes": null}'


@given(parsers.parse('the switcher looks while "{name}" runs'))
def look_while(world: World, name: str) -> None:
    def look() -> None:
        world.switches.tick()
        world.shown.append(dict(world.switches.waiting))
    world.kube.hooks[name] = look


@then("the look during it said nothing of a slot that says standby")
def said_nothing(world: World) -> None:
    assert len(world.shown) == 1 and all("says standby" not in w["summary"] for w in world.shown[0].values()), world.shown
