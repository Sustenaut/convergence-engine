"""The night's releases in waves (waves.py): release-controlplane's wave run posts, is approved
and cuts, as pubrules' release-wave workflow does it, against a faked GitHub."""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient
from pytest_bdd import given, parsers, scenarios, then, when

from convergence.approvals import Ledger
from convergence.callers import CONSOLE_CLIENT
from convergence.journals import Journals
from convergence.page import create_app
from convergence.runner_cuts import RunnerCuts, canonical
from convergence.waves import HEAD, SCHEMA, Waves
from convergence.workflows import GitHubReads, Workflows

from . import test_releases
from .test_releases import PUBRULES_SHA, ReleaseWorld
from .world import SITE, answered, person

globals().update({name: value for name, value in vars(test_releases).items() if name.startswith("pytestbdd_")})

scenarios("waves.feature")

CONTROLPLANE = "Sustenaut/release-controlplane"
OWNER_ID = "343693649"
SUB = f"repo:Sustenaut@{OWNER_ID}/release-controlplane@77"
RUN = f"/repos/{CONTROLPLANE}/actions/runs/5555"
SHAS = {"pubrel": "1" * 40, "pubfleet": "2" * 40}
PLANS = {"pubrel": "a" * 64, "pubfleet": "b" * 64}
VERSIONS = {"pubrel": "0.9.4", "pubfleet": "0.13.1"}
CORPUS_COMMIT = "c" * 40


def row(package: str, **changed) -> dict:
    return {"repository": f"Sustenaut/{package}", "package": package, "version": VERSIONS[package],
            "sha": SHAS[package], "plan_sha256": PLANS[package], **changed}


def release_json(name: str, *logins: str) -> dict:
    return {"content": base64.b64encode(json.dumps({"name": name, "keys": {
        login: ["pub:sha2-384:x"] for login in logins}}).encode()).decode()}


class WaveWorld:
    def __init__(self, rel: ReleaseWorld, tmp: Path) -> None:
        self.rel, self.gh = rel, rel.github
        reads = GitHubReads(self.gh, lambda: "ghs_read")
        self.cuts = RunnerCuts(rel.releases, None, reads, lambda name: f"ghs_write_{name}", lambda: "ghs_corpus",
                               lambda: "ghs_read", app="sustenaut-convergence", image="", engine_url=SITE,
                               clock=lambda: rel.base.now, log=rel.lines.append, work=tmp / "cuts")
        rel.releases.on_verified = self.cuts.start
        self.reads = reads
        self.boot()
        self.claims = {"repository": CONTROLPLANE, "repository_id": "77", "repository_owner_id": OWNER_ID,
                       "ref": "refs/heads/main", "sub": f"{SUB}:ref:refs/heads/main", "event_name": "repository_dispatch",
                       "sha": "e" * 40, "workflow_ref": f"{CONTROLPLANE}/.github/workflows/release-wave.yml@refs/heads/main",
                       "job_workflow_ref": "Sustenaut/pubrules/.github/workflows/release-wave.yml@refs/tags/v0.60.0",
                       "job_workflow_sha": PUBRULES_SHA, "run_attempt": "1", "run_id": "5555"}
        self.approve_claims = {"environment": "release-wave", "sub": f"{SUB}:environment:release-wave"}
        self.approvals: list[dict] = []
        self.wave_id, self.answer = "", None
        self.gh.answer("GET", "/repos/Sustenaut/publet-corpus/commits/main", 200, {"sha": CORPUS_COMMIT})
        self.gh.answer("GET", RUN, 200, {"id": 5555, "status": "in_progress", "run_attempt": 1, "head_sha": "e" * 40})

    def boot(self) -> None:
        """The engine's waves, started from the wave journal, as a (re)started engine has them."""
        rel, b = self.rel, self.rel.base
        self.waves = Waves(Workflows(self.reads), self.reads, rel.releases, lambda repository: f"ghs_actions_{repository}",
                           lambda: "ghs_members", lambda: "ghs_read", Ledger(b.storage, head=HEAD, name="wave.json"),
                           clock=lambda: b.now, log=rel.lines.append)
        self.waves.start()
        self.looked: list[tuple[list[str], str]] = []  # what was looked at as the wave ended, and its state then
        self.waves.on_done = lambda slugs: self.looked.append((slugs, self.wave()["state"]))
        self.fleet = SimpleNamespace(lock=threading.Lock(), rows=[])
        self.client = TestClient(create_app(b.engine, Journals(b.storage), b.approvals, b.callers, site=SITE,
                                            key=b"k" * 32, clock=lambda: b.now, releases=rel.releases,
                                            cuts=self.cuts, waves=self.waves, fleet_runs=self.fleet))

    def headers(self, **changed) -> dict:
        return {"Authorization": f"Bearer {self.rel.base.token(**{**self.claims, **changed})}",
                "Content-Type": "application/json"}

    def call(self, method: str, path: str, body=None, **changed):
        self.gh.answer("GET", f"{RUN}/approvals", 200, self.approvals)
        content = None if body is None else json.dumps(body)
        response = answered(self.rel.base.ctx, self.client.request(method, path, content=content,
                                                                   headers=self.headers(**changed)))
        self.answer = response
        return response

    def plan(self, body) -> None:
        response = self.call("POST", "/waves", body)
        if response.status_code == 201 and not self.wave_id:
            self.wave_id, self.planned_sha = response.json()["id"], response.json()["sha256"]

    def approve(self, sha: str = "", **changed):
        return self.call("POST", f"/waves/{self.wave_id}/approve",
                         {"sha256": sha or self.sha256()}, **{**self.approve_claims, **changed})

    def sha256(self) -> str:
        wave = self.waves.waves.get(self.wave_id)  # an engine that forgot the wave: the run's own copy
        return wave.sha256 if wave else self.planned_sha

    def wave(self) -> dict:
        return self.answer.json()

    def row(self, package: str) -> dict:
        return next(r for r in self.wave()["packages"] if r["package"] == package)

    def events(self) -> list[dict]:
        return self.rel.base.storage.events(HEAD)

    def release_of(self, package: str):
        return self.rel.releases.get(self.waves.waves[self.wave_id].rows[["pubrel", "pubfleet"].index(package)].release)


# --- Given ---------------------------------------------------------------------------------


@given("release-controlplane's wave run 5555 runs pubrules' release-wave workflow", target_fixture="ww")
def wave_world(rel: ReleaseWorld, tmp_path: Path) -> WaveWorld:
    return WaveWorld(rel, tmp_path)


@given("this engine cuts releases on runners")
def runner_cuts(ww: WaveWorld) -> None:
    assert ww.cuts is ww.rel.releases.on_verified.__self__


@given(parsers.parse('{package}\'s main is at the planned commit, and its release.json enrols "{login}"'))
def package_main(ww: WaveWorld, package: str, login: str) -> None:
    repo = f"Sustenaut/{package}"
    ww.gh.answer("GET", f"/repos/{repo}/commits/main", 200, {"sha": SHAS[package]})
    ww.gh.answer("GET", f"/repos/{repo}/contents/release.json?ref={SHAS[package]}", 200, release_json(package, login))


@given("pubrel's main moved on since the plan")
def moved(ww: WaveWorld) -> None:
    ww.gh.answer("GET", "/repos/Sustenaut/pubrel/commits/main", 200, {"sha": "3" * 40})


@given(parsers.parse('pubrel\'s release.json enrols only "{login}"'))
def enrols_only(ww: WaveWorld, login: str) -> None:
    ww.gh.answer("GET", f"/repos/Sustenaut/pubrel/contents/release.json?ref={SHAS['pubrel']}", 200,
                 release_json("pubrel", login))


@given(parsers.parse('pubrel\'s release.json names the package "{name}"'))
def names_other(ww: WaveWorld, name: str) -> None:
    ww.gh.answer("GET", f"/repos/Sustenaut/pubrel/contents/release.json?ref={SHAS['pubrel']}", 200,
                 release_json(name, "Schryer"))


@given("pubrel's release.json is not JSON")
def not_json(ww: WaveWorld) -> None:
    ww.gh.answer("GET", f"/repos/Sustenaut/pubrel/contents/release.json?ref={SHAS['pubrel']}", 200,
                 {"content": base64.b64encode(b"{nope").decode()})


TOKEN = {
    "another repository": {"repository": "Sustenaut/pubrel", "workflow_ref": "Sustenaut/pubrel/.github/workflows/x.yml@refs/heads/main"},
    "pubrules' release workflow": {"job_workflow_ref": "Sustenaut/pubrules/.github/workflows/release.yml@refs/tags/v0.60.0"},
    "the event push": {"event_name": "push"},
    "a ref off main": {"ref": "refs/heads/feature"},
    "attempt 2": {"run_attempt": "2"},
    "the environment release-wave": {"environment": "release-wave", "sub": f"{SUB}:environment:release-wave"},
    "a sub in the default form": {"sub": f"repo:{CONTROLPLANE}:ref:refs/heads/main"},
}


@given(parsers.parse("the wave run's token has {changed}"))
def token_has(ww: WaveWorld, changed: str) -> None:
    ww.claims.update(TOKEN[changed])


def _plan(ww: WaveWorld, packages: list[str]) -> None:
    ww.plan({"packages": [row(p) for p in packages]})


@given("the plan job posted the wave of pubrel and pubfleet")
def planned(ww: WaveWorld) -> None:
    _plan(ww, ["pubrel", "pubfleet"])
    assert ww.answer.status_code == 201


@given("two releases of pubrel from waves failed today")
def failed_twice(ww: WaveWorld) -> None:
    from convergence.callers import Requester
    for n in range(2):
        release = ww.rel.releases.open_wave(Requester("github", CONTROLPLANE, CONTROLPLANE, run_id=str(n)), f"w{n}",
                                            "Sustenaut/pubrel", "pubrel", PLANS["pubrel"], SHAS["pubrel"], "Schryer")
        ww.rel.releases.end(release, "failed", "its run ended without a bundle")


def _approved_by(ww: WaveWorld, login: str, state: str = "approved") -> None:
    ww.approvals[:] = [{"state": state, "comment": "", "environments": [{"name": "release-wave"}],
                        "user": {"login": login}}]


@given(parsers.parse('the wave run\'s approve job was approved by "{login}", an active member of package-release-squad'))
def approved_member(ww: WaveWorld, login: str) -> None:
    _approved_by(ww, login)
    ww.gh.answer("GET", f"/orgs/Sustenaut/teams/package-release-squad/memberships/{login}", 200, {"state": "active"})


@given(parsers.parse('the wave run\'s approve job was approved by "{login}", not in package-release-squad'))
def approved_outsider(ww: WaveWorld, login: str) -> None:
    _approved_by(ww, login)


@given(parsers.parse('the wave run\'s approve job was rejected by "{login}"'))
def rejected(ww: WaveWorld, login: str) -> None:
    _approved_by(ww, login, "rejected")


@given("nobody approved the wave run")
def nobody(ww: WaveWorld) -> None:
    ww.approvals.clear()


APPROVE_TOKEN = {"nothing changed": {}, "no environment": {"environment": None},
                 "a sub in the default form": {"sub": f"repo:{CONTROLPLANE}:environment:release-wave"},
                 "the run 6666": {"run_id": "6666"}}


@given(parsers.parse("the approve job's token has {changed}"))
def approve_token(ww: WaveWorld, changed: str) -> None:
    ww.approve_claims.update(APPROVE_TOKEN[changed])


@given("the approve job approved the wave's SHA-256")
def approved_once(ww: WaveWorld) -> None:
    assert ww.approve().status_code == 200


@given(parsers.parse('the wave was approved by "{login}"'))
def wave_approved(ww: WaveWorld, login: str) -> None:
    planned(ww)
    approved_member(ww, login)
    approved_once(ww)


# --- When ----------------------------------------------------------------------------------


@when("the plan job posts the wave of pubrel and pubfleet")
def posts_two(ww: WaveWorld) -> None:
    _plan(ww, ["pubrel", "pubfleet"])


@when("the plan job posts the wave of pubrel alone")
def posts_one(ww: WaveWorld) -> None:
    _plan(ww, ["pubrel"])


BODIES = {"no packages": {"packages": []},
          "a package of another owner": {"packages": [row("pubrel", repository="Other/pubrel")]},
          "a package with a short commit": {"packages": [row("pubrel", sha="abc")]},
          "a package with another key": {"packages": [{**row("pubrel"), "extra": "x"}]},
          "two packages of one repository": {"packages": [row("pubrel"), {**row("pubrel"), "package": "pubsign"}]},
          "a list": []}


@when(parsers.re(r"the plan job posts (?P<body>no packages|a package .+|two packages of one repository|a list)$"))
def posts_body(ww: WaveWorld, body: str) -> None:
    ww.plan(BODIES[body])


@when("the wave run looks at the wave")
def run_looks(ww: WaveWorld) -> None:
    ww.call("GET", f"/waves/{ww.wave_id}")


@when("run 6666 looks at the wave")
def other_run_looks(ww: WaveWorld) -> None:
    ww.call("GET", f"/waves/{ww.wave_id}", run_id="6666")


@when("the approve job approves the wave's SHA-256")
def approves(ww: WaveWorld) -> None:
    ww.approve()


@when(parsers.parse("the approve job approves {sha}"))
def approves_sha(ww: WaveWorld, sha: str) -> None:
    ww.approve("0" * 64 if sha == "another SHA-256" else "")


LEG = {"the environment release-wave": {"environment": "release-wave", "sub": f"{SUB}:environment:release-wave"},
       "a sub in the default form": {"sub": f"repo:{CONTROLPLANE}:ref:refs/heads/main"},
       "attempt 2": {"run_attempt": "2"}, "another commit": {"sha": "f" * 40},
       "another pubrules workflow": {"job_workflow_ref": "Sustenaut/pubrules/.github/workflows/release.yml@refs/tags/v0.60.0"}}


def _look(ww: WaveWorld, package: str, **changed):
    return ww.call("GET", f"/releases/{ww.release_of(package).id}", **changed)


@when("a cut leg of the run looks at pubrel's release")
def leg_looks(ww: WaveWorld) -> None:
    _look(ww, "pubrel")


@when(parsers.parse("a cut leg of the run looks at pubrel's release with {changed}"))
def leg_looks_changed(ww: WaveWorld, changed: str) -> None:
    _look(ww, "pubrel", **LEG[changed])


def _done(ww: WaveWorld, found: list[dict] | None, **changed):
    return ww.call("POST", f"/waves/{ww.wave_id}/done", [] if found is None else {"packages": found}, **changed)


@given("the done job posted that pubrel's tag v0.9.4 is on crates and pubfleet's is not yet on pypi")
@when("the done job posts that pubrel's tag v0.9.4 is on crates and pubfleet's is not yet on pypi")
def done_posts(ww: WaveWorld) -> None:
    _done(ww, [{"repository": "Sustenaut/pubrel", "tag": "v0.9.4", "registry": "crates", "found": True},
               {"repository": "Sustenaut/pubfleet", "tag": "v0.13.1", "registry": "pypi", "found": False}])


DONE = {"that pubrel's tag v0.9.4 is on crates": ([{"repository": "Sustenaut/pubrel", "tag": "v0.9.4",
                                                    "registry": "crates", "found": True}], {}),
        "that a repository outside the wave is on crates": ([{"repository": "Sustenaut/pubsign", "tag": "v1",
                                                              "registry": "crates", "found": True}], {}),
        "that pubrel is on a registry it does not know": ([{"repository": "Sustenaut/pubrel", "tag": "v0.9.4",
                                                            "registry": "npm", "found": True}], {}),
        "that pubrel's tag v0.9.4 is on tag, github-release, crates": (
            [{"repository": "Sustenaut/pubrel", "tag": "v0.9.4", "registry": "tag, github-release, crates",
              "found": True}], {}),
        "that pubrel is on the same place twice": ([{"repository": "Sustenaut/pubrel", "tag": "v0.9.4",
                                                     "registry": "tag, tag", "found": True}], {}),
        "that pubrel is on places out of order": ([{"repository": "Sustenaut/pubrel", "tag": "v0.9.4",
                                                    "registry": "crates, tag", "found": True}], {}),
        "that pubrel is on a number": ([{"repository": "Sustenaut/pubrel", "tag": "v0.9.4",
                                         "registry": 1, "found": True}], {}),
        "from the approve job": ([], {"environment": "release-wave", "sub": f"{SUB}:environment:release-wave"}),
        "a list": (None, {})}


@when(parsers.re(r"the done job posts (?P<body>that pubrel's tag v0\.9\.4 is on (?:crates|tag, github-release, crates)|that a repository .+|that pubrel is on .+|from the approve job|a list)$"))
def done_body(ww: WaveWorld, body: str) -> None:
    found, changed = DONE[body]
    _done(ww, found, **changed)


# --- Then ----------------------------------------------------------------------------------


@then(parsers.parse('the engine refuses with {status:d} "{reason}"'))
def refuses(ww: WaveWorld, status: int, reason: str) -> None:
    assert (ww.answer.status_code, ww.answer.json().get("refused")) == (status, reason), ww.answer.text


@then(parsers.parse('the wave is "{state}", with the SHA-256 of its rows in pubrel\'s canonical form'))
def wave_sha(ww: WaveWorld, state: str) -> None:
    rows = [row("pubrel"), row("pubfleet")]
    assert ww.wave()["state"] == state
    assert ww.wave()["sha256"] == hashlib.sha256(canonical(rows).encode()).hexdigest()
    assert ww.wave()["run"] == f"https://github.com/{CONTROLPLANE}/actions/runs/5555"


@then(parsers.parse('the wave journal holds the wave "{state}", with its run'))
def journal_holds(ww: WaveWorld, state: str) -> None:
    last = ww.events()[-1]
    assert (last["schema"], last["state"], last["id"]) == (SCHEMA, state, ww.wave_id)
    assert last["requester"]["run_id"] == "5555" and len(last["rows"]) == 2


@then("the wave holds pubrel and pubfleet")
def holds_both(ww: WaveWorld) -> None:
    assert [r["package"] for r in ww.wave()["packages"]] == ["pubrel", "pubfleet"]


@then(parsers.re(r'(?P<package>pubrel|pubfleet) is "(?P<state>[^"]+)", saying "(?P<reason>[^"]+)"$'))
def row_says(ww: WaveWorld, package: str, state: str, reason: str) -> None:
    found = ww.row(package)
    assert (found["state"], found.get("reason")) == (state, reason)


@then(parsers.re(r'(?P<package>pubrel|pubfleet) is "planned"$'))
def row_planned(ww: WaveWorld, package: str) -> None:
    assert ww.row(package)["state"] == "planned"


@then(parsers.parse('the wave is "{state}" by "{login}"'))
def wave_by(ww: WaveWorld, state: str, login: str) -> None:
    assert (ww.wave()["state"], ww.wave()["approver"]) == (state, login)


@then(parsers.parse('the wave is "{state}", saying "{reason}"'))
def wave_says(ww: WaveWorld, state: str, reason: str) -> None:
    assert (ww.wave()["state"], ww.wave().get("reason")) == (state, reason)


@then(parsers.parse('the wave is "{state}"'))
def wave_is(ww: WaveWorld, state: str) -> None:
    assert ww.wave()["state"] == state


@then(parsers.re(r'(?P<package>pubrel|pubfleet) is "(?P<state>[^"]+)", a release of (?P<repository>\S+) approved at its planned commit, in this run$'))
def row_released(ww: WaveWorld, package: str, state: str, repository: str) -> None:
    found = ww.row(package)
    assert found["state"] == state and found["release"]
    release = ww.rel.releases.get(found["release"])
    assert (release.target, release.approved_sha, release.package, release.approver, release.wave) == (
        repository, SHAS[package], package, "Schryer", ww.wave_id)
    assert release.plan_sha256 == PLANS[package]
    assert release.approval_url == f"https://github.com/{CONTROLPLANE}/actions/runs/5555"
    assert release.record()["repository"] == repository and release.record()["wave"] == ww.wave_id


@then("no release was made")
def no_release(ww: WaveWorld) -> None:
    assert not ww.rel.releases.releases


@then("two releases were made")
def two_releases(ww: WaveWorld) -> None:
    assert len(ww.rel.releases.releases) == 2


@then("the answer holds the cut of Sustenaut/pubrel at its planned commit, with the base corpus named")
def holds_cut(ww: WaveWorld) -> None:
    cut = ww.answer.json()["cut"]
    assert cut["approved_sha"] == SHAS["pubrel"] and cut["repository"] == "Sustenaut/pubrel"
    assert cut["package"] == "pubrel" and cut["corpus_repository"] == "Sustenaut/publet-corpus"
    assert cut["corpus_commit"] == CORPUS_COMMIT and cut["release_token"] and cut["corpus_token"] == "ghs_corpus"


@then("a cut leg of the run looks at pubrel's release again, and is told the release alone")
def told_alone(ww: WaveWorld) -> None:
    assert "cut" not in _look(ww, "pubrel").json()


@then("the answer holds no cut")
def no_cut(ww: WaveWorld) -> None:
    assert ww.answer.status_code == 200 and "cut" not in ww.answer.json()


@then("the wave journal holds pubrel found on crates and pubfleet not found on pypi")
def journal_found(ww: WaveWorld) -> None:
    last = ww.events()[-1]
    rows = {r["package"]: r["found"] for r in last["rows"]}
    assert last["state"] == "done"
    assert rows == {"pubrel": {"tag": "v0.9.4", "registry": "crates", "found": True},
                    "pubfleet": {"tag": "v0.13.1", "registry": "pypi", "found": False}}


# --- what goes wrong -----------------------------------------------------------------------


@given("this engine takes no waves")
def no_waves(ww: WaveWorld) -> None:
    b = ww.rel.base
    ww.client = TestClient(create_app(b.engine, Journals(b.storage), b.approvals, b.callers, site=SITE,
                                      key=b"k" * 32, clock=lambda: b.now, releases=ww.rel.releases, cuts=ww.cuts))


ROUTES = {"POST /waves": ("POST", "/waves"), "GET /waves/ID": ("GET", "/waves/x"),
          "POST /waves/ID/approve": ("POST", "/waves/x/approve"), "POST /waves/ID/done": ("POST", "/waves/x/done")}


@when(parsers.parse("the wave run calls {route}"))
def calls_route(ww: WaveWorld, route: str) -> None:
    method, path = ROUTES[route]
    ww.call(method, path, None if method == "GET" else {})


@when(parsers.parse("the plan job posts the raw body {raw}"))
def posts_raw(ww: WaveWorld, raw: str) -> None:
    data = {"text that is not JSON": b"nope", "20 KB": b"x" * 20000}[raw]
    ww.answer = answered(ww.rel.base.ctx, ww.client.post("/waves", content=data, headers=ww.headers()))


@given("GitHub does not answer the run's approvals")
def approvals_down(ww: WaveWorld, monkeypatch) -> None:
    ww.gh.unreachable_paths = {f"{RUN}/approvals"}
    original = ww.gh.call

    def unreachable(plugin, operation, request):
        if request.url.endswith(f"{RUN}/approvals") and ww.gh.unreachable_paths:
            raise OSError("connection refused")
        return original(plugin, operation, request)
    monkeypatch.setattr(ww.gh, "call", unreachable)


@then("the wave run's approvals answer again")
def approvals_up(ww: WaveWorld) -> None:
    ww.gh.unreachable_paths = set()
    assert ww.waves.waves[ww.wave_id].state == "planned" and not ww.rel.releases.releases


@then("the approve job approves the wave's SHA-256")
def approves_again(ww: WaveWorld) -> None:
    assert ww.approve().status_code == 200


class Refusing:
    """The wave journal, refusing the event that puts a wave in `state`."""

    def __init__(self, ledger, state: str) -> None:
        self.ledger, self.state = ledger, state

    def load(self):
        return self.ledger.load()

    def append(self, document) -> None:
        from convergence.approvals import JournalRefused
        if document.get("state") == self.state:
            raise JournalRefused("storage said 503")
        self.ledger.append(document)


@given(parsers.parse('the wave journal refuses the wave "{state}"'))
def wave_journal_refuses(ww: WaveWorld, state: str) -> None:
    ww.waves.ledger = Refusing(ww.waves.ledger, state)


@then("the engine holds no wave")
def holds_none(ww: WaveWorld) -> None:
    assert not ww.waves.waves


@then("the engine's log says the wave's outcome (approved) was not journaled")
def log_unjournaled(ww: WaveWorld) -> None:
    assert any("its outcome (approved) was not journaled" in line for line in ww.rel.lines)


@given("the release journal refuses pubfleet's release once")
def release_journal_refuses(ww: WaveWorld, monkeypatch) -> None:
    from convergence.callers import Refused
    real, refused = ww.rel.releases.open_wave, []

    def open_wave(run, wave, repository, *rest):
        if repository == "Sustenaut/pubfleet" and not refused:
            refused.append(repository)
            raise Refused(503, "journal-refused")
        return real(run, wave, repository, *rest)
    monkeypatch.setattr(ww.rel.releases, "open_wave", open_wave)


@when("51 wave runs each post a wave of pubrel")
def many_waves(ww: WaveWorld) -> None:
    for n in range(51):
        ww.call("POST", "/waves", {"packages": [row("pubrel")]}, run_id=str(10000 + n))
        assert ww.answer.status_code == 201


@then("the engine holds 50 waves, the first run's forgotten")
def holds_fifty(ww: WaveWorld) -> None:
    runs = [w.requester.run_id for w in ww.waves.waves.values()]
    assert len(runs) == 50 and "10000" not in runs and "10050" in runs


# --- restarts ------------------------------------------------------------------------------


@given("the engine restarted")
@when("the engine restarts")
def restart(ww: WaveWorld) -> None:
    ww.boot()


@given(parsers.parse("{hours:d} hours passed"))
def hours_passed(ww: WaveWorld, hours: int) -> None:
    ww.rel.base.now += hours * 3600


@given("the wave journal holds an event that is not a wave")
def foreign_event(ww: WaveWorld) -> None:
    ww.waves.ledger.append({"schema": SCHEMA, "id": "not-a-wave"})


@given("the wave journal cannot be read back")
def unreadable(ww: WaveWorld, monkeypatch) -> None:
    def refuse(name: str) -> list[dict]:
        raise RuntimeError("storage said 503")
    monkeypatch.setattr(ww.rel.base.storage, "head_log", refuse)


@given("storage answers for a file only once a second one is asked for")
def side_by_side(ww: WaveWorld, monkeypatch) -> None:
    asked, second, answer = [], threading.Event(), ww.rel.base.storage.get_file

    def get_file(id: str, name: str) -> bytes:  # noqa: A002
        asked.append(id)
        if len(asked) > 1:
            second.set()
        assert second.wait(5), "the next file is only asked for once this one is here"
        return answer(id, name)
    monkeypatch.setattr(ww.rel.base.storage, "get_file", get_file)


@then("the engine's log says earlier waves are forgotten")
def log_forgotten(ww: WaveWorld) -> None:
    assert any("earlier waves are forgotten" in line for line in ww.rel.lines)


# --- shown to a person (operations.py) -----------------------------------------------------


@given("the engine restarted, its releases forgotten")
def restarted_empty(ww: WaveWorld) -> None:
    ww.rel.releases.releases.clear()
    ww.boot()


@given(parsers.parse('pubfleet\'s release failed, saying "{why}"'))
def release_failed(ww: WaveWorld, why: str) -> None:
    ww.rel.releases.end(ww.release_of("pubfleet"), "failed", why)


@given("pubfleet's release was merged")
def release_merged(ww: WaveWorld) -> None:
    ww.rel.releases.end(ww.release_of("pubfleet"), "released", "")


@given("both releases were merged")
def releases_merged(ww: WaveWorld) -> None:
    for package in ("pubrel", "pubfleet"):
        ww.rel.releases.end(ww.release_of(package), "released", "")


@given("a later run planned a wave")
def later_wave(ww: WaveWorld) -> None:
    assert ww.call("POST", "/waves", {"packages": [row("pubrel")]}, run_id="6666").status_code == 201


@when("a person asks what runs", target_fixture="shown")
def asks_what_runs(ww: WaveWorld) -> dict:
    found = ww.client.get("/operations", headers=person()).json()["operations"]
    return next(o for o in found if o["id"] == f"wave:{ww.wave_id}")


@then(parsers.parse('the wave is shown "{state}" at "{step}"'))
def wave_shown(shown: dict, state: str, step: str) -> None:
    assert (shown["state"], shown["step"], shown["area"], shown["ended_at"]) == (state, step, "releases", None)


@then(parsers.parse('the wave is shown "{state}" at "{step}", by "{by}", with its run on GitHub'))
def wave_shown_run(shown: dict, state: str, step: str, by: str) -> None:
    wave_shown(shown, state, step)
    assert (shown["title"], shown["by"]) == ("Release wave of 2 packages", by)
    assert shown["journal"] == f"https://github.com/{CONTROLPLANE}/actions/runs/5555"


@then(parsers.parse('the wave is shown "{state}" at "{step}", ended now'))
def wave_shown_ended(ww: WaveWorld, shown: dict, state: str, step: str, why: str = "") -> None:
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ww.rel.base.now))
    assert (shown["state"], shown["step"], shown["ended_at"], shown["why"]) == (state, step, now, why)


@then(parsers.parse('the wave is shown "{state}" at "{step}", ended now, because "{why}"'))
def wave_shown_why(ww: WaveWorld, shown: dict, state: str, step: str, why: str) -> None:
    wave_shown_ended(ww, shown, state, step, why)


@then("its packages are shown:")
def packages_shown(shown: dict, datatable: list[list[str]]) -> None:
    assert [[s["name"], s["state"], s["said"]] for s in shown["steps"]] == datatable[1:]


@given(parsers.parse('"{email}" pressed Run now for its run, which is "{state}"'))
def pressed_run_now(ww: WaveWorld, email: str, state: str) -> None:
    ended = {} if state == "in_progress" else {"ended_at": "2026-12-26T10:00:00Z"}
    ww.fleet.rows.append({"run": "wave", "kind": "person", "by": email, "at": "2026-12-26T09:00:00Z", "state": state,
                          "workflow": f"{CONTROLPLANE}/.github/workflows/release-wave.yml",
                          "url": f"https://github.com/{CONTROLPLANE}/actions/runs/5555", **ended})


@then(parsers.re(r'it is shown once, "(?P<state>[^"]*)" at "(?P<step>[^"]*)", by "(?P<by>[^"]*)", ended: "(?P<ended>[^"]*)"'))
def wave_shown_begun(ww: WaveWorld, shown: dict, state: str, step: str, by: str, ended: str) -> None:
    assert (shown["state"], shown["step"], shown["by"], shown["ended_at"] or "") == (state, step, by, ended)
    assert len(ww.client.get("/operations", headers=person()).json()["operations"]) == 1


@then("the page of the fleet run that began it shows the wave")
def fleet_run_leads_to_wave(ww: WaveWorld, shown: dict) -> None:
    token = {"Authorization": f"Bearer {ww.rel.base.person_token(['convergence'], azp=CONSOLE_CLIENT)}"}
    asked = ww.client.get("/console/jobs/runs/fleet-run:wave-20261226T090000Z", headers=token)
    assert asked.status_code == 200, asked.text
    assert asked.json()["run"] == shown
    assert shown["begun_by"] == {"id": "fleet-run:wave-20261226T090000Z", "action": "fleet-run.wave"}


@then("the repositories of pubfleet and pubrel were looked at again before it was")
def looked_again(ww: WaveWorld) -> None:
    assert ww.looked == [(["Sustenaut/pubfleet", "Sustenaut/pubrel"], "approved")]
