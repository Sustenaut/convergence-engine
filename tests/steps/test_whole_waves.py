"""Steps for a whole wave on one approval (whole_waves.feature): the console's person, release-controlplane's
run and the engine's looks, against a faked GitHub."""

from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from pytest_bdd import given, parsers, scenarios, then, when

from convergence import packages, whole_waves
from convergence.approvals import JournalRefused, Ledger
from convergence.callers import CONSOLE_CLIENT
from convergence.consents import HEAD as CONSENTS, Consents
from convergence.dispatches import Dispatches
from convergence.freezes import Refused as Said
from convergence.journals import Journals
from convergence.page import create_app
from convergence.whole_waves import HEAD, NIGHTLY, SCHEMA, WAVE_WORKFLOW, WholeWaves

from . import test_waves
from .test_waves import CONTROLPLANE, RUN, SUB, WaveWorld, release_json
from .world import SITE

# The Background's steps alone: test_waves' others say "the wave" of one tier.
globals().update({name: value for name, value in vars(test_waves).items() if name.startswith("pytestbdd_")
                  and ("release workflow runs" in name or "release-controlplane's wave run" in name)})

scenarios("whole_waves.feature")

ME = "someone@example.org"
NAMES = ("base", "middle", "apart")
VERSIONS = {"base": "1.0.0", "middle": "0.4.0", "apart": "0.2.0", "late": ""}
NEXT = {"base": "1.0.1", "middle": "0.4.1", "apart": "0.3.0"}
WAITS = {"base": ["fixed: Less"], "middle": ["fixed: One bug less", "added: Carts"], "apart": ["fixed: a", "removed: b"],
         "late": ["added: Late"]}
NEEDS = {"middle": "base"}
FLOW = "/repos/Sustenaut/release-controlplane/actions/workflows/whole-wave.yml"
START = f"{FLOW}/dispatches"
SHOWN = f"{FLOW}/runs?event=workflow_dispatch&per_page=30"
PENDING = f"{RUN}/pending_deployments"
TIER = "Sustenaut/pubrules/.github/workflows/release-tier.yml@refs/tags/v0.60.0"
WHOLE = "Sustenaut/pubrules/.github/workflows/whole-wave.yml@refs/tags/v0.60.0"
MEMBER = "/orgs/Sustenaut/teams/package-release-squad/memberships/schryer"


def commit(name: str) -> str:
    return hashlib.sha1(name.encode()).hexdigest()


def seen_of(name: str, needed: dict[str, str] = NEEDS) -> SimpleNamespace:
    """A repository as repositories.py has it after a look."""
    rows = {f"corpus/publets/pkg/unreleased/{n}.json": json.dumps(dict(zip(("category", "change"), w.split(": "), strict=True)))
            for n, w in enumerate(WAITS[name])}
    needs = f'dependencies = ["{needed[name]}>=0.1"]\n' if name in needed else ""
    files = {"release.json": json.dumps({"name": name, "package": "pkg", "corpus": "corpus"}),
             "pyproject.toml": f'[project]\nname = "{name}"\n{needs}', **rows}
    return SimpleNamespace(releases=packages.read(f"Sustenaut/{name}", set(files), files.__getitem__), commit=commit(name),
                           versions=[VERSIONS[name]] if VERSIONS[name] else [], tags=[])


class Repositories:
    def __init__(self) -> None:
        self.seen, self.unread, self.fresh = {f"Sustenaut/{n}": seen_of(n) for n in NAMES}, {}, {}
        self.get = lambda path: None

    @property
    def waves(self) -> frozenset[str]:
        return frozenset(self.seen)

    def look_again(self, slugs) -> None:
        self.seen = {**self.seen, **self.fresh}


class Fleet(Dispatches):
    """The fleet runs, as far as a wave asks them."""

    def __init__(self) -> None:
        self.shown: dict[str, str] = {}
        super().__init__(SimpleNamespace(runs=self.runs), None, app="x", log=print, clock=lambda: 0)
        self.problem = ""

    def view(self) -> list[dict]:
        return [{"name": "release-wave", "workflow": f"{CONTROLPLANE}/{WAVE_WORKFLOW}", "asks": {"package": "due"}, "rows": [],
                 "at": [], "days": [], "changed": [], "next": "", "description": ""}]

    def runs(self, repository: str, file: str) -> list[dict]:
        if self.shown.get(file) == "silent":
            raise OSError("no answer")
        return [{"status": self.shown[file]}] if file in self.shown else []


class Whole:
    processes: list[dict] = []

    def __init__(self, ww: WaveWorld) -> None:
        self.ww, self.gh = ww, ww.gh
        self.repositories, self.fleet = Repositories(), Fleet()
        self.answer = self.seen = self.id = self.tier = None
        self.consents, self.go = None, {}
        self.may_start = True
        self.gh.answer("GET", f"/repos/{CONTROLPLANE}", 200, {"id": 77})
        self.gh.answer("POST", START, 200, {"workflow_run_id": 5555})
        self.gh.answer("GET", SHOWN, 200, {"workflow_runs": []})
        self.gh.answer("POST", f"{RUN}/cancel", 202)
        self.approvals([])
        for name in NAMES:
            self.main(name, commit(name))
            self.gh.answer("GET", f"/repos/Sustenaut/{name}/contents/release.json?ref={commit(name)}", 200,
                           release_json(name, "schryer"))
        self.boot()

    def main(self, name: str, at: str) -> None:
        self.gh.answer("GET", f"/repos/Sustenaut/{name}/commits/main", 200, {"sha": at})

    def approvals(self, entries: list[dict]) -> None:
        self.ww.approvals = entries
        self.gh.answer("GET", f"{RUN}/approvals", 200, entries)

    def token(self, _repository: str) -> str:
        if not self.may_start:
            raise OSError("422")
        return "ghs_dispatch"

    def boot(self, app: bool = False, wholes: bool = True) -> None:
        """The engine started, with what its journals hold."""
        b = self.ww.rel.base
        self.ww.boot()
        self.ww.waves.on_done, self.ww.waves.end_cut = lambda slugs: None, self.ww.cuts.give_up
        self.wholes = WholeWaves(self.ww.waves, self.repositories, self.fleet, Ledger(b.storage, head=HEAD, name="whole.json"),
                                 self.token, app="engine", clock=lambda: b.now, log=self.ww.rel.lines.append,
                                 processes=self.processes)
        self.wholes.start()

        def sleep(seconds: float) -> None:
            b.now += seconds
        if app:
            self.consents = Consents(self.ww.waves, Ledger(b.storage, head=CONSENTS, name="approval.json"), "Iv1.app",
                                     lambda: "secret", "https://console.example", clock=lambda: b.now,
                                     log=self.ww.rel.lines.append, wholes=self.wholes, sleep=sleep)
            self.consents.start()
        self.client = TestClient(create_app(
            b.engine, Journals(b.storage), b.approvals, b.callers, site=SITE, key=b"k" * 32, clock=lambda: b.now,
            releases=self.ww.rel.releases, cuts=self.ww.cuts, waves=self.ww.waves, consents=self.consents,
            wholes=self.wholes if wholes else None, fleet_runs=self.fleet, repository_jobs=SimpleNamespace(
                repositories=self.repositories, view=lambda: ([], ""), lock=self.fleet.lock, rows=[], of=lambda *_: [],
                published=lambda _: [])))

    def me(self, method: str, path: str, body=None):
        token = self.ww.rel.base.person_token(["convergence"], azp=CONSOLE_CLIENT, email=ME)
        self.answer = self.client.request(method, f"/console/{path}", headers={"Authorization": f"Bearer {token}"}, json=body)
        return self.answer

    def ask(self) -> None:
        self.me("POST", "jobs/wave.start/question", {"values": {}})
        assert self.answer.status_code == 200, self.answer.text
        self.seen = self.answer.json()["seen"]

    def press(self) -> None:
        self.me("POST", "jobs/wave.start/start", {"values": {}, "seen": self.seen})
        if self.answer.status_code == 200:
            self.id = self.answer.json()["run"]["id"].partition(":")[2]

    def run(self, method: str, rest: str = "", body=None, **changed):
        """The controlplane's run asks the engine, with a job's token."""
        claims = {"event_name": "workflow_dispatch", "job_workflow_ref": WHOLE,
                  "workflow_ref": f"{CONTROLPLANE}/.github/workflows/whole-wave.yml@refs/heads/main", **changed}
        self.answer = self.client.request(method, f"/whole-waves/{self.id}{rest}", headers=self.ww.headers(**claims), json=body)
        return self.answer

    def approve(self, sha: str = "", **changed) -> None:
        self.run("POST", "/approve", {"sha256": sha or self.whole.sha256},
                 **{"environment": "release-wave", "sub": f"{SUB}:environment:release-wave", **changed})

    def post(self, number: int, body: dict, **changed) -> None:
        self.run("POST", "/tiers", {"tier": number, "packages": [], "out": [], "held": [], **body},
                 **{"job_workflow_ref": TIER, **changed})
        self.tier = self.answer.json().get("opened") or self.tier

    @property
    def whole(self):
        return self.wholes.wholes[self.id]

    def shown(self) -> dict:
        return self.me("GET", f"jobs/runs/wave:{self.id}").json()["run"]

    def done(self, found: bool) -> None:
        """The done job of the tier under way: what it found of each release that did not fail."""
        rows = [{"repository": r["repository"], "tag": f"v{r['version']}", "registry": "pypi", "found": found}
                for r in self.tier["packages"] if r.get("release") and self.ww.rel.releases.get(r["release"]).state != "failed"]
        answer = self.client.post(f"/waves/{self.tier['id']}/done", json={"packages": rows}, headers=self.ww.headers(
            event_name="workflow_dispatch", job_workflow_ref=TIER,
            workflow_ref=f"{CONTROLPLANE}/.github/workflows/whole-wave.yml@refs/heads/main"))
        assert answer.status_code == 200, answer.text


def row(name: str, **changed) -> dict:
    return {"repository": f"Sustenaut/{name}", "package": name, "version": NEXT.get(name, "0.1.0"), "sha": commit(name),
            "plan_sha256": "a" * 64, **changed}


def out(name: str, outcome: str) -> dict:
    return {"repository": f"Sustenaut/{name}", "package": name, "outcome": outcome, "why": f"it is {outcome}"}


HELD = {"held": [{"repository": "Sustenaut/middle", "package": "middle", "why": "needs base"}]}


# --- Given and When ------------------------------------------------------------------------


@given(parsers.parse('base, middle, which needs base, and apart are due, and enrol "{login}"'))
def due(login: str) -> None:
    """As Whole sets them up."""


@given(parsers.parse('"{login}" is the only member of the release squad'))
def squad(ww: WaveWorld, login: str) -> None:
    ww.gh.answer("GET", "/orgs/Sustenaut/teams/package-release-squad/members?per_page=2", 200, [{"login": login}])
    ww.gh.answer("GET", MEMBER, 200, {"state": "active"})


@given("the engine takes whole waves", target_fixture="w")
def takes(ww: WaveWorld) -> Whole:
    return Whole(ww)


@given("the engine takes no whole waves")
def takes_none(w: Whole) -> None:
    w.id = "none"
    w.boot(wholes=False)


@when("the engine starts again")
@given("the engine started again")
def again(w: Whole) -> None:
    w.boot()


@given("I was asked about the wave")
@when("I ask what the wave would release")
def asked(w: Whole) -> None:
    w.ask()


@when("I look at the console's jobs")
def look_at_jobs(w: Whole) -> None:
    w.me("GET", "jobs")


@when("I press Start")
def press(w: Whole) -> None:
    w.press()


@given("I started the wave")
@when("I start the wave")
def start(w: Whole) -> None:
    if w.wholes.open is None:
        w.ask()
    w.press()


def _late(w: Whole) -> None:
    w.repositories.fresh["Sustenaut/late"] = seen_of("late")


def _moved(w: Whole) -> None:
    w.repositories.fresh["Sustenaut/apart"] = SimpleNamespace(**{**vars(seen_of("apart")), "commit": "9" * 40})


def _none(w: Whole) -> None:
    w.repositories.seen = {}


def _unread(w: Whole) -> None:
    w.repositories.unread = {"Sustenaut/apart": "HTTPError"}


def _nightly(w: Whole) -> None:
    w.fleet.rows.append({"workflow": f"{CONTROLPLANE}/{NIGHTLY}", "state": "in_progress"})


def _refuses(w: Whole) -> None:
    def refuse(document):
        raise JournalRefused("storage said no")
    w.wholes.ledger.append = refuse


def _circle(w: Whole) -> None:
    needed = {**NEEDS, "base": "middle", "apart": "base"}
    w.repositories.seen = {f"Sustenaut/{n}": seen_of(n, needed) for n in NAMES}


TROUBLE = {"base needs middle too, and apart needs base": _circle, "another package became due": _late,
           "main of apart moved": _moved, "nothing is due any more": _none,
           "a repository can't be read": _unread, "the nightly is running": _nightly,
           "someone started the nightly on GitHub": lambda w: w.fleet.shown.update({"fleet-nightly.yml": "queued"}),
           "GitHub doesn't show its runs": lambda w: w.fleet.shown.update({"fleet-nightly.yml": "silent"}),
           "the wave's journal refuses a row": _refuses,
           "GitHub doesn't say who is in the squad": lambda w: w.gh.silent.add(MEMBER),
           "GitHub doesn't show the controlplane": lambda w: w.gh.silent.add(f"/repos/{CONTROLPLANE}"),
           "all of it was released a moment ago": lambda w: setattr(w.repositories, "look_again", lambda _: _none(w)),
           "GitHub doesn't cancel the run": lambda w: w.gh.silent.add(f"{RUN}/cancel"),
           "GitHub answers the start with 422": lambda w: w.gh.answer("POST", START, 422, {"message": "no"}),
           "the App may not start workflows": lambda w: setattr(w, "may_start", False),
           "GitHub's answer to the start is lost": lambda w: w.gh.silent.add(START)}


@given(parsers.re("(?P<what>" + "|".join(TROUBLE) + ")$"))
def trouble(w: Whole, what: str) -> None:
    TROUBLE[what](w)


@when("GitHub shows its run, and later another with the same name")
def shows(w: Whole) -> None:
    named = {"display_title": f"Release wave {w.id}", "actor": {"login": "engine[bot]"}}
    w.gh.answer("GET", SHOWN, 200, {"workflow_runs": [{"id": 7777, **named}, {"id": 5555, **named},
                                                      {"id": 11, "display_title": "Release wave of someone else"},
                                                      {"id": 12, **named, "actor": {"login": "mallory"}}]})


@when("the engine looks")
def looks(w: Whole) -> None:
    w.wholes.look()


@given(parsers.parse("{minutes:d} minutes passed"))
@when(parsers.parse("{minutes:d} minutes pass"))
def passes(w: Whole, minutes: int) -> None:
    w.ww.rel.base.now += minutes * 60


@given("the engine has the approvals App for whole waves")
def has_app(w: Whole) -> None:
    w.boot(app=True)
    w.gh.answer("POST", "/login/oauth/access_token", 200, {"access_token": "ghu_me"})
    w.gh.answer("GET", "/user", 200, {"login": "schryer"})
    w.gh.answer("DELETE", "/applications/Iv1.app/grant", 204)
    w.gh.answer("GET", PENDING, 200, [])


@given("GitHub never waits for the approval")
def never_waits(w: Whole) -> None:
    """As it is until something says otherwise."""


@given("GitHub waits for the approval only at the third look")
def waits_later(w: Whole) -> None:
    looked = []

    def look() -> None:
        looked.append(1)
        if len(looked) == 2:
            w.gh.answer("GET", PENDING, 200, [{"environment": {"id": 72, "name": "release-wave"}}])
    w.gh.then[("GET", PENDING)] = look
    w.gh.answer("POST", PENDING, 200, [])
    w.gh.then[("POST", PENDING)] = lambda: approved_run(w, "schryer")


@when("GitHub sends me back to the wave")
def back(w: Whole) -> None:
    state = parse_qs(urlsplit(w.answer.json()["go"]).query)["state"][0]
    w.me("POST", "releases/approval", {"code": "c", "state": state})


@given(parsers.parse('"{login}" approved the run'))
@then(parsers.parse('"{login}" approved the run'))
def approved_run(w: Whole, login: str) -> None:
    w.approvals([{"state": "approved", "comment": "", "user": {"login": login}, "environments": [{"name": "release-wave"}]}])


@given("the approve job approved the list")
@when("the approve job approves the list")
def approve(w: Whole) -> None:
    w.approve()


CHANGED = {"the run 6666": {"run_id": "6666"}, "another SHA-256": {"sha": "0" * 64},
           "no environment": {"environment": None}, "attempt 2": {"run_attempt": "2"},
           "the one-tier workflow": {"job_workflow_ref": WHOLE.replace("whole-wave", "release-wave")}}


@when(parsers.parse("the approve job approves the list with {changed}"))
def approve_changed(w: Whole, changed: str) -> None:
    w.approve(**CHANGED[changed])


@given("tier 1 posted apart and base, with middle held")
@when("tier 1 posts apart and base, with middle held")
def first(w: Whole) -> None:
    w.post(1, {"packages": [row("apart"), row("base")], **HELD})


ELSEWHERE = {"environment": "release-wave", "sub": f"{SUB}:environment:release-wave"}
POSTS = {
    "nothing": ({}, {}), "nothing, with middle held": (HELD, {}), "middle": ({"packages": [row("middle")]}, {}),
    "base": ({"packages": [row("base")]}, {}),
    'apart, with base out as "moved"': ({"packages": [row("apart")], "out": [out("base", "moved")], **HELD}, {}),
    "apart, with base out for 5000 letters of reasons": (
        {"packages": [row("apart")], "out": [{**out("base", "moved"), "why": "x" * 5000}], **HELD}, {}),
    "base from the run 6666": ({"packages": [row("base")]}, {"run_id": "6666"}),
    "base from the approve job's own workflow": ({"packages": [row("base")]}, {"job_workflow_ref": WHOLE}),
    "base from another tag of the workflow": ({"packages": [row("base")]}, {"job_workflow_ref": TIER.replace("0.60.0", "0.61.0")}),
    "base from an environment": ({"packages": [row("base")]}, ELSEWHERE),
    "base at another commit": ({"packages": [row("base", sha="9" * 40)]}, {}),
    "a package that isn't on the list": ({"packages": [row("late")]}, {}),
    "a word instead of packages": ({"packages": "base"}, {}),
    "base out for no reason": ({"out": [{k: v for k, v in out("base", "moved").items() if k != "why"}]}, {}),
    "base twice": ({"packages": [row("base")], "out": [out("base", "moved")]}, {}),
    "base as tier 2": ({"packages": [row("base")], "tier": 2}, {}),
    "base as tier 9": ({"packages": [row("base")], "tier": 9}, {}),
    "base without a plan SHA-256": ({"packages": [row("base", plan_sha256="")]}, {}),
    "base out for a reason of its own": ({"out": [out("base", "released")]}, {})}


@when(parsers.parse("tier {number:d} posts {what}"))
def posts(w: Whole, number: int, what: str) -> None:
    if what == "apart and base, with middle held":
        return first(w)
    if " as version " in what:
        name, version = what.split(" as version ")
        return w.post(number, {"packages": [row(name, version=version)]})
    body, changed = POSTS[what]
    if "0.61.0" in changed.get("job_workflow_ref", ""):  # that tag is pubrules' own too
        for path in ("git/ref/tags/v0.60.0",):
            key = ("GET", f"/repos/Sustenaut/pubrules/{path}")
            w.gh.routes[("GET", key[1].replace("0.60.0", "0.61.0"))] = w.gh.routes[key]
    w.post(number, body, **changed)


@given(parsers.re(r"tier \d found (?:all|the rest) of it out$"))
@when(parsers.re(r"tier \d found (?:all|the rest) of it out$"))
def found_all(w: Whole) -> None:
    w.done(True)


@when("tier 1 ends without a word of what it found")
def found_none(w: Whole) -> None:
    w.done(False)


@given("the release of base failed")
def base_failed(w: Whole) -> None:
    release = next(r["release"] for r in w.tier["packages"] if r["package"] == "base")
    w.ww.rel.releases.end(w.ww.rel.releases.get(release), "failed", "its run ended without a bundle")


@given("GitHub doesn't say where main of base is")
def base_silent(w: Whole) -> None:
    w.gh.silent.add("/repos/Sustenaut/base/commits/main")


@when("I ask for the question")
def asks_question(w: Whole) -> None:
    w.me("POST", "jobs/wave.start/question", {"values": {}})


def _said(w: Whole, what) -> None:
    """What the engine answers a request that got past the console's own look at the wave."""
    with pytest.raises(Said) as refused:
        what()
    w.said = str(refused.value)


@when("a second start with the same list comes in at the same moment")
def second_start(w: Whole) -> None:
    _said(w, lambda: w.wholes.begin(w.seen, ME))


@when("a second Stop comes in at the same moment")
def second_stop(w: Whole) -> None:
    _said(w, lambda: w.wholes.stop(w.id, ME))


@then(parsers.parse('that is refused with "{why}"'))
def that_refused(w: Whole, why: str) -> None:
    assert w.said == why


@then(parsers.parse('the stop is refused with "{why}"'))
def stop_refused(w: Whole, why: str) -> None:
    assert (w.answer.status_code, w.answer.json().get("refused")) == (409, why), w.answer.text


@given("20 waves went before")
def went_before(w: Whole) -> None:
    w.wholes.wholes.update({
        f"old-{n}": whole_waves.Whole(f"old-{n}", ME, [whole_waves.Listed("Sustenaut/base", "base", commit("base"), "fix", "1.0.0", 1)], "", 0,
                                       state="done", changes=[{"state": "done", "at": "2026-01-01T00:00:00Z"}]) for n in range(20)})


@then("20 waves are known, and the oldest is not")
def twenty_known(w: Whole) -> None:
    assert len(w.wholes.wholes) == 20 and "old-0" not in w.wholes.wholes and w.id in w.wholes.wholes


@given("the journal holds a wave with no rows")
def odd_event(w: Whole) -> None:
    w.wholes.ledger.append({"schema": SCHEMA, "id": "odd", "state": "approved", "approve": None})


@then("I am not sent to GitHub")
def not_sent(w: Whole) -> None:
    assert w.answer.status_code == 200 and "go" not in w.answer.json(), w.answer.text


@then("nothing was cancelled on GitHub")
def none_cancelled(w: Whole) -> None:
    assert not [c for c in w.gh.calls if c["path"].endswith("/cancel")]


@given("the pull request of base is open")
def base_merging(w: Whole) -> None:
    w.ww.rel.releases.get(next(r["release"] for r in w.tier["packages"] if r["package"] == "base")).state = "merging"


@given("the release of base failed twice today")
def base_failed_twice(w: Whole) -> None:
    w.ww.waves._failed_twice = lambda: {"Sustenaut/base"}


@given("base had no version when the wave started")
def base_new(w: Whole) -> None:
    next(r for r in w.whole.rows if r.package == "base").version = ""


@when("an approval is posted to that engine")
def approval_posted(w: Whole) -> None:
    w.approve("0" * 64)


@when("a tier is posted to that engine")
def tier_posted(w: Whole) -> None:
    w.post(1, {})


@when("that is over")
def over_again(w: Whole) -> None:
    w.gh.silent.clear()
    w.wholes.ledger.__dict__.pop("append", None)


@given("the cut of base is under way")
def base_cutting(w: Whole) -> None:
    w.ww.rel.releases.get(next(r["release"] for r in w.tier["packages"] if r["package"] == "base")).state = "cutting"


@given("the engine lost what it knew of that tier")
def tier_lost(w: Whole) -> None:
    w.ww.waves.waves.clear()


@then(parsers.parse('the release of base is "{state}", since "{reason}"'))
def base_ended(w: Whole, state: str, reason: str) -> None:
    release = w.ww.rel.releases.get(next(r["release"] for r in w.tier["packages"] if r["package"] == "base"))
    assert (release.state, release.reason) == (state, reason)


@then("nothing is opened")
def none_opened(w: Whole) -> None:
    assert w.answer.status_code == 200 and w.answer.json()["opened"] is None, w.answer.text


@then(parsers.parse("the reason kept for base has {count:d} letters"))
def reason_kept(w: Whole, count: int) -> None:
    assert len(next(r.why for r in w.whole.rows if r.package == "base")) == count


@when("GitHub answers again")
def answers(w: Whole) -> None:
    w.gh.silent.clear()


@given("main of base moved since")
def base_moved(w: Whole) -> None:
    w.main("base", "9" * 40)


@given(parsers.parse('"{login}" left the release squad'))
def left(w: Whole, login: str) -> None:
    w.gh.answer("GET", MEMBER, 404)


@given(parsers.parse('the release.json of base has no key of "{login}" any more'))
def no_key(w: Whole, login: str) -> None:
    w.gh.answer("GET", f"/repos/Sustenaut/base/contents/release.json?ref={commit('base')}", 200, release_json("base", "someone"))


@when(parsers.parse('the run ends on GitHub as "{conclusion}"'))
def run_ends(w: Whole, conclusion: str) -> None:
    w.gh.answer("GET", RUN, 200, {"id": 5555, "status": "completed", "conclusion": conclusion})


@when("I press Stop on the wave")
def stop(w: Whole) -> None:
    assert w.me("POST", f"jobs/runs/wave:{w.id}/stop").status_code == 200, w.answer.text


@when("I try to stop the wave")
def try_stop(w: Whole) -> None:
    w.me("POST", f"jobs/runs/wave:{w.id}/stop")


@when("the run looks at the list")
def run_looks(w: Whole) -> None:
    w.run("GET")


@when("run 6666 looks at the list")
def other_looks(w: Whole) -> None:
    w.run("GET", run_id="6666")


@when("a cut leg beside the plan job of tier 1 looks at the release of base")
def leg(w: Whole) -> None:
    release = next(r["release"] for r in w.tier["packages"] if r["package"] == "base")
    w.answer = w.client.get(f"/releases/{release}", headers=w.ww.headers(
        event_name="workflow_dispatch", job_workflow_ref=TIER,
        workflow_ref=f"{CONTROLPLANE}/.github/workflows/whole-wave.yml@refs/heads/main"))


# --- Then ----------------------------------------------------------------------------------


@then(parsers.parse('the question is "{title}"'))
def question_is(w: Whole, title: str) -> None:
    assert w.answer.json()["question"]["title"] == title


@then(parsers.parse('tier {number:d} is "{names}"'))
def tier_is(w: Whole, number: int, names: str) -> None:
    tier = w.answer.json()["question"]["tiers"][number - 1]
    assert ", ".join(f"{p['name']} ({p['size']})" for p in tier) == names


@then(parsers.parse('of middle it shows "{changes}"'))
def shows_changes(w: Whole, changes: str) -> None:
    [middle] = w.answer.json()["question"]["tiers"][1]
    assert ", ".join(f"{c['category']}: {c['change']}" for c in middle["changes"]) == changes


@then(parsers.re(r'the wave is "(?P<state>\w+)": "(?P<step>[^"]+)"(?:, since "(?P<why>[^"]+)")?$'))
def wave_shown(w: Whole, state: str, step: str, why: str | None) -> None:
    run = w.shown()
    assert (run["state"], run["step"]) == (state, step), run
    assert why is None or run["why"] == why, run


@then("GitHub was asked once to start whole-wave.yml on main, with the wave's id and SHA-256")
def started(w: Whole) -> None:
    [call] = [c for c in w.gh.calls if c["path"] == START]
    assert call["body"] == {"ref": "main", "inputs": {"wave": w.id, "sha256": w.whole.sha256}, "return_run_details": True}
    assert call["authorization"] == "Bearer ghs_dispatch"


@then("the journal held the wave before that")
def journaled(w: Whole) -> None:
    first, *_ = w.ww.rel.base.storage.events(HEAD)
    assert (first["id"], first["state"], first["run_id"], len(first["rows"])) == (w.id, "starting", "", 3)


@then(parsers.parse('the start is refused with "{why}"'))
def start_refused(w: Whole, why: str) -> None:
    said = w.answer.json().get("refused", "").replace(f"a run of {CONTROLPLANE}/{NIGHTLY} queued or in progress", "a run of the nightly")
    assert (w.answer.status_code, said) == (409, why)


@then("no run was started")
def none_started(w: Whole) -> None:
    assert not [c for c in w.gh.calls if c["path"] == START]


@then("no wave is open")
def none_open(w: Whole) -> None:
    assert w.wholes.open is None


@then("the nightly can't start, and neither can a release of one package")
def held_runs(w: Whole) -> None:
    assert all(w.wholes.holds(f"{CONTROLPLANE}/{path}") for path in (NIGHTLY, WAVE_WORKFLOW))


@then(parsers.re(r'the console offers one package of "(?P<names>[^"]*)" alone(?:, but not now: "(?P<why>[^"]*)")?$'))
def one_alone(w: Whole, names: str, why: str | None) -> None:
    jobs = {j["id"]: j for j in w.answer.json()["jobs"]}
    alone = jobs["fleet-run.release-wave"]
    assert (", ".join(o["value"] for o in alone["asks"][0]["options"]), alone["blocked"]) == (names, why or "")
    assert bool(jobs["wave.start"]["blocked"]) == bool(why)
    assert w.me("GET", "releases").json()["jobs"] == ["wave.start"]


@then("another fleet run can")
def other_run(w: Whole) -> None:
    assert w.wholes.holds(f"{CONTROLPLANE}/.github/workflows/security.yml") == ""


@then(parsers.parse("the run of the wave is {run}"))
def run_is(w: Whole, run: str) -> None:
    assert w.whole.run_id == run


@then("I am sent to GitHub")
def sent(w: Whole) -> None:
    assert w.answer.json()["go"].startswith("https://github.com/login/oauth/authorize?")


@then(parsers.parse('my approval of it is "{state}"'))
def my_approval(w: Whole, state: str) -> None:
    assert w.answer.json()["last"]["state"] == state, w.answer.text


@then("GitHub was given one approval, for the environment release-wave of run 5555")
def one_given(w: Whole) -> None:
    [call] = [c for c in w.gh.calls if (c["method"], c["path"]) == ("POST", PENDING)]
    assert (call["body"]["environment_ids"], call["authorization"]) == ([72], "Bearer ghu_me")


@then("GitHub's approval was given once")
def read_only(w: Whole) -> None:
    assert not [c for c in w.gh.writes() if c["path"] == PENDING], "the engine approves nothing itself"


@then(parsers.re(r'the wave can be asked to "(?P<what>[^"]*)"$'))
def can(w: Whole, what: str) -> None:
    assert ", ".join(c["do"] for c in w.shown()["can"]) == what


@then(parsers.re(r'the run is told the wave is "(?P<state>\w+)", and to (?P<on>go on|stop)$'))
def told(w: Whole, state: str, on: str) -> None:
    w.run("GET")
    found = w.answer.json()
    assert (found["state"], found["next"], found["tier"]) == (state, on == "go on", len(w.whole.tiers) + 1), found


@then(parsers.parse('the journal says "{login}" approved it'))
def journal_says(w: Whole, login: str) -> None:
    last = w.ww.rel.base.storage.events(HEAD)[-1]
    assert (last["state"], last["approver"], last["approve"]["run_id"]) == ("approved", login, "5555")


@then("no release was made of it yet")
def no_release(w: Whole) -> None:
    assert not w.ww.rel.releases.releases


@then(parsers.re(r"(?P<count>\d+) releases? (?:were|was) made$"), converters={"count": int})
def made(w: Whole, count: int) -> None:
    assert len(w.ww.rel.releases.releases) == count


@then(parsers.parse('the engine refuses the run with {status:d} "{reason}"'))
def run_refused(w: Whole, status: int, reason: str) -> None:
    assert (w.answer.status_code, w.answer.json().get("refused")) == (status, reason), w.answer.text


@then("its run was cancelled on GitHub")
def cancelled(w: Whole) -> None:
    assert len([c for c in w.gh.calls if c["path"] == f"{RUN}/cancel"]) == 1


@then(parsers.parse('the tier releases {names} for "{login}", at their approved commits'))
def releases_them(w: Whole, names: str, login: str) -> None:
    assert w.answer.status_code == 200, w.answer.text
    going = {r["package"]: w.ww.rel.releases.get(r["release"]) for r in w.tier["packages"] if r.get("release")}
    assert sorted(going) == sorted(names.split(" and "))
    assert {(r.approver, r.requester.run_id) for r in going.values()} == {(login, "5555")}
    assert all(r.approved_sha == commit(name) for name, r in going.items())


@then("it is given the cut")
def given_cut(w: Whole) -> None:
    assert w.answer.json()["cut"]["repository"] == "Sustenaut/base", w.answer.text


@then(parsers.parse('the run is told base is "{base}" and middle is "{middle}"'))
def told_of(w: Whole, base: str, middle: str) -> None:
    w.run("GET")
    found = {p["package"]: p["outcome"] for p in w.answer.json()["packages"]}
    assert (found["base"], found["middle"]) == (base, middle), w.answer.text


@then(parsers.parse('{package} is "{outcome}" in the wave'))
def outcome_is(w: Whole, package: str, outcome: str) -> None:
    assert w.answer.status_code == 200, w.answer.text
    assert next(r.outcome for r in w.whole.rows if r.package == package) == outcome


@then(parsers.parse('middle is shown "{state}", saying "{said}"'))
def shown_as(w: Whole, state: str, said: str) -> None:
    step = next(s for s in w.shown()["steps"] if s["name"].startswith("middle"))
    assert (step["state"], step["said"]) == (state, said)


@then("it is the list that was journaled")
def the_list(w: Whole) -> None:
    from convergence.runner_cuts import canonical
    found = w.answer.json()
    rows = [{k: p[k] for k in ("repository", "package", "sha", "size")} for p in found["packages"]]
    assert found["sha256"] == hashlib.sha256(canonical(rows).encode()).hexdigest()
    assert [(p["package"], p["tier"]) for p in found["packages"]] == [("apart", 1), ("base", 1), ("middle", 2)]
