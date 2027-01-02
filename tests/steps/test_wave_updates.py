"""Steps for the updates between a whole wave's tiers (wave_updates.feature), on test_whole_waves' world."""

from __future__ import annotations

import base64
import hashlib
import json
from types import SimpleNamespace

from pubrules import whole_wave
from pytest_bdd import given, parsers, scenarios, then, when

from convergence.runner_cuts import canonical
from convergence.wave_changes import PROCESSES
from convergence.wave_updates import UNDER_WAY
from convergence.whole_waves import HEAD

from . import test_whole_waves
from .test_waves import CONTROLPLANE, WaveWorld, release_json
from .test_whole_waves import TIER, Whole, approve, approved_run, commit, row, start
from .world import SITE

globals().update({name: value for name, value in vars(test_whole_waves).items() if name.startswith("pytestbdd_")})

scenarios("wave_updates.feature")

FLOW = f"/repos/{CONTROLPLANE}/actions/workflows/wave-update.yml"
START, SHOWN = f"{FLOW}/dispatches", f"{FLOW}/runs?event=workflow_dispatch&per_page=30"
RUN = f"/repos/{CONTROLPLANE}/actions/runs/8888"
CALLS = "Sustenaut/pubfleet/.github/workflows/wave-update.yml@refs/tags/v0.19.0"
FLEET_SHA, UPDATED, MERGE, TREE = "4" * 40, "b" * 40, "d" * 40, "f" * 40


class Updated(Whole):
    processes = PROCESSES
    middle = "Sustenaut/middle"  # the repository of the package middle

    def __init__(self, ww: WaveWorld) -> None:
        super().__init__(ww)
        gh = self.gh
        gh.answer("POST", START, 200, {"workflow_run_id": 8888})
        gh.answer("GET", SHOWN, 200, {"workflow_runs": []})
        gh.answer("GET", RUN, 200, {"id": 8888, "status": "in_progress"})
        gh.answer("POST", f"{RUN}/cancel", 202)
        gh.answer("GET", "/repos/Sustenaut/pubfleet/git/ref/tags/v0.19.0", 200, {"object": {"type": "commit", "sha": FLEET_SHA}})
        gh.answer("GET", f"/repos/Sustenaut/pubfleet/compare/main...{FLEET_SHA}", 200, {"status": "behind"})
        self.merged_by("sustenaut-nightly[bot]")

    def merged_by(self, login: str) -> None:
        """The update of middle, merged by GitHub for `login`: one lock changed."""
        api = f"/repos/{self.middle}"
        self.gh.answer("GET", f"{api}/commits/{MERGE}", 200, {
            "parents": [{"sha": commit("middle")}, {"sha": UPDATED}], "committer": {"login": "web-flow"},
            "commit": {"verification": {"verified": True}, "tree": {"sha": TREE}}})
        self.gh.answer("GET", f"{api}/pulls/7", 200, {"merged": True, "merge_commit_sha": MERGE, "head": {"sha": UPDATED},
                                                      "base": {"ref": "main"}, "merged_by": {"login": login}})
        self.changed("tests/requirements.lock", "base==1.0.0\nparse==1.20.2\n", "base==1.0.1\nparse==1.21.0\n")

    def changed(self, path: str, was: str, now: str) -> None:
        """What the update of middle changes: this one file."""
        api, last = f"/repos/{self.middle}", commit("middle")
        self.gh.answer("GET", f"{api}/compare/{last}...{UPDATED}", 200, {
            "status": "ahead", "merge_base_commit": {"sha": last}, "files": [{"filename": path, "status": "modified"}],
            "commits": [{"sha": UPDATED, "commit": {"tree": {"sha": TREE}}}]})
        for at, text in ((last, was), (UPDATED, now)):
            self.gh.answer("GET", f"{api}/contents/{path}?ref={at}", 200, {
                "type": "file", "encoding": "base64", "content": base64.b64encode(text.encode()).decode()})

    def called(self, path: str) -> list[dict]:
        return [c for c in self.gh.calls if c["method"] == "POST" and c["path"] == path]

    def report(self, body, wave: str = "", **changed) -> None:
        self.answer = self.client.post(f"/whole-waves/{wave or self.id}/updates", json=body, headers=self.ww.headers(**{
            "event_name": "workflow_dispatch", "run_id": "8888", "job_workflow_ref": CALLS, "job_workflow_sha": FLEET_SHA,
            "workflow_ref": f"{CONTROLPLANE}/.github/workflows/wave-update.yml@refs/heads/main", **changed}))

    @property
    def update(self) -> dict:
        return self.whole.updates[-1]

    @property
    def middle_row(self):
        return next(r for r in self.whole.rows if r.package == "middle")


def said(outcome: str, **changed) -> dict:
    merged = outcome == "merged"
    return {"repository": "Sustenaut/middle", "outcome": outcome, "why": "CI failed" if outcome == "red" else "",
            "head": UPDATED if merged else "", "merge": MERGE if merged else "", "pr": "7" if merged else "",
            "moved": ["what the run says"], "outside": [], "waived": [], "no_wheel": ["Sustenaut/base 1.0.1"], **changed}


def answer(*updates: dict, tier: int = 2) -> dict:
    return {"tier": tier, "updates": list(updates)}


# --- Given and When ------------------------------------------------------------------------


@given("the engine takes whole waves, with version updates between the tiers", target_fixture="w")
def takes_updates(ww: WaveWorld) -> Updated:
    return Updated(ww)


def tier_one(w: Updated, needs: list[str] | None, base: bool = True, done: bool = True) -> None:
    start(w)
    approved_run(w, "schryer")
    approve(w)
    held = {"repository": w.middle, "package": "middle", "why": "needs base", **({} if needs is None else {"needs": needs})}
    w.post(1, {"packages": [row("apart"), row("base")], "held": [held]})
    assert w.answer.status_code == 200, w.answer.text
    if not base:
        test_whole_waves.base_failed(w)
    if done:
        w.done(True)


@given("tier 1 is out, and middle waited for base")
def out_base(w: Updated) -> None:
    tier_one(w, ["Sustenaut/base"])


@given("tier 1 is posted but not done, and middle waited for base")
def posted_base(w: Updated) -> None:
    tier_one(w, ["Sustenaut/base"], done=False)


@when("tier 1 is done")
def is_done(w: Updated) -> None:
    w.done(True)


@given("tier 1 is out, and middle waited for nothing it names")
def out_unnamed(w: Updated) -> None:
    tier_one(w, None)


@given("tier 1 is out but for base, and middle waited for base")
def out_but_base(w: Updated) -> None:
    tier_one(w, ["Sustenaut/base"], base=False)


def _called(w: Updated, slug: str) -> None:
    """The package middle, kept in the repository `slug`."""
    w.middle = slug
    w.repositories.seen = {slug if at == "Sustenaut/middle" else at: found for at, found in w.repositories.seen.items()}
    w.gh.answer("GET", f"/repos/{slug}/contents/release.json?ref={commit('middle')}", 200, release_json("middle", "schryer"))
    tier_one(w, ["Sustenaut/base"])


@given("tier 1 is out, and middle is the engine and waited for base")
def out_engine(w: Updated) -> None:
    _called(w, "Sustenaut/convergence-engine")


@given(parsers.re("tier 1 is out, and middle is the integrations, (?P<runs>one unplugged|one queued to be unplugged|none unplugged|with no runs to see)$"))
def out_integrations(w: Updated, runs: str) -> None:
    unplugs = {"one unplugged": "in_progress", "one queued to be unplugged": "queued"}.get(runs)
    for status in UNDER_WAY if runs != "with no runs to see" else ():
        name = "unplug-staging" if status == unplugs else "ci"
        w.gh.answer("GET", f"/repos/Sustenaut/integrations/actions/runs?status={status}&per_page=100", 200,
                    {"workflow_runs": [{"path": f".github/workflows/{name}.yml"}]})
    _called(w, "Sustenaut/integrations")


@given(parsers.parse("tier {number:d} began"))
@when(parsers.parse("tier {number:d} begins"))
def begins(w: Updated, number: int) -> None:
    w.run("GET", job_workflow_ref=TIER)


@given("I pressed Stop")
@when("I press Stop")
def stopped(w: Updated) -> None:
    w.me("POST", f"jobs/runs/wave:{w.id}/stop")


@when(parsers.parse("the plan of tier 1 holds middle for {needs}"))
def held_for(w: Updated, needs: str) -> None:
    w.post(1, {"packages": [row("apart"), row("base")], "held": [
        {"repository": "Sustenaut/middle", "package": "middle", "why": "needs base", "needs": json.loads(needs)}]})


@when("the plan of tier 2 has middle at the merge")
def posts_merge(w: Updated) -> None:
    w.gh.answer("GET", "/repos/Sustenaut/middle/commits/main", 200, {"sha": MERGE})
    w.gh.answer("GET", f"/repos/Sustenaut/middle/contents/release.json?ref={MERGE}", 200, release_json("middle", "schryer"))
    w.post(2, {"packages": [row("middle", sha=MERGE)]})


FROM = {"another run": {"run_id": "9999"}, "the wave's own run": {"run_id": "5555"}, "a branch": {"ref": "refs/heads/other"},
        "another workflow of the controlplane": {"workflow_ref": f"{CONTROLPLANE}/.github/workflows/other.yml@refs/heads/main"},
        "an environment": {"environment": "release-wave"},
        "another workflow of pubfleet": {"job_workflow_ref": CALLS.replace("wave-update", "nightly")},
        "its second attempt": {"run_attempt": "2"}}


@given(parsers.re("the update said middle is (?P<what>.+)$"))
@when(parsers.re("the update says middle is (?P<what>.+)$"))
def says(w: Updated, what: str) -> None:
    if ", from " in what:
        return w.report(answer(said("merged")), **FROM[what.split(", from ")[1]])
    if what == "merged, but by a person":
        w.merged_by("schryer")
    if what == "merged, but with a file of an odd shape":
        w.changed("pubrules.json", '{"ci": {"tools": ["a"]}}', '{"ci": {"tools": ["b"]}}')
    if what == "merged, and is given up while GitHub is asked":
        def give_up() -> None:
            w.update.update(state="given-up")
        w.gh.then[("GET", f"/repos/Sustenaut/middle/commits/{MERGE}")] = give_up
    w.report(answer(*([] if what == "nowhere in its answer" else [said(what.partition(",")[0])])))


BODIES = {"a word": "merged", "of another tier": answer(said("nothing"), tier=3),
          "with an outcome of its own": answer(said("released")), "about middle twice": answer(said("nothing"), said("red")),
          "about a package not updated": answer(said("nothing", repository="Sustenaut/apart"))}


@when(parsers.re("the update's answer is (?P<what>" + "|".join(BODIES) + ")$"))
def answers(w: Updated, what: str) -> None:
    w.report(BODIES[what])


@when("an answer is posted to that engine")
@when("an answer about another wave is posted")
def answers_nobody(w: Updated) -> None:
    w.report(answer(said("nothing")), wave="another")


@given("the update may take its time")
def own_time(w: Updated) -> None:
    """As the world has it."""


@given("GitHub's answer to the update's start is lost")
def start_lost(w: Updated) -> None:
    w.gh.silent.add(START)


@given("GitHub refuses the update's start")
def start_refused(w: Updated) -> None:
    w.gh.answer("POST", START, 422, {"message": "no"})


@given("GitHub doesn't show the merge")
def merge_silent(w: Updated) -> None:
    w.gh.silent.add(f"/repos/Sustenaut/middle/commits/{MERGE}")


@given("GitHub doesn't cancel the update")
def cancel_silent(w: Updated) -> None:
    w.gh.silent.add(f"{RUN}/cancel")


@given("GitHub shows the update's run")
@when("GitHub shows the update's run")
def shows_update(w: Updated) -> None:
    named = {"display_title": f"Version updates {w.id}, tier 2", "actor": {"login": "engine[bot]"}}
    w.gh.answer("GET", SHOWN, 200, {"workflow_runs": [{"id": 8888, **named}, {"id": 7, **named, "actor": {"login": "mallory"}}]})


@given("GitHub doesn't show the runs of updates")
def shows_none(w: Updated) -> None:
    w.gh.silent.add(SHOWN)


@when("the wave's own run ends")
def wave_ends(w: Updated) -> None:
    w.gh.answer("GET", f"/repos/{CONTROLPLANE}/actions/runs/5555", 200, {"id": 5555, "status": "completed", "conclusion": "failure"})


@when('the update\'s run ends as "cancelled"')
def update_ends(w: Updated) -> None:
    w.gh.answer("GET", RUN, 200, {"id": 8888, "status": "completed", "conclusion": "cancelled"})


@when("the update's run is gone")
def update_gone(w: Updated) -> None:
    w.gh.answer("GET", RUN, 404, {"message": "Not Found"})


# --- Then ----------------------------------------------------------------------------------


@then(parsers.re('it says "(?P<line>.+)"$'))
def question_says(w: Updated, line: str) -> None:
    assert line in w.answer.json()["question"]["lines"]


@then("its SHA-256 is of the list and the processes together")
def sha_of_both(w: Updated) -> None:
    found = w.answer.json()
    rows = [{k: p[k] for k in ("repository", "package", "sha", "size")} for p in found["packages"]]
    assert found["processes"] == PROCESSES
    assert found["sha256"] == hashlib.sha256(canonical({"packages": rows, "processes": PROCESSES}).encode()).hexdigest()


@then("pubrules shows the list, with every file an update may touch")
def shown_by_pubrules(w: Updated) -> None:
    http = SimpleNamespace(clock=lambda: 0.0, sleep=lambda _: None, token=lambda _: "a token", send=lambda *_: (200, w.answer.content))
    found = w.answer.json()
    code, _, said = whole_wave.listing(http, SITE, found["id"], found["sha256"], 0)
    assert code == 0, said
    for process in PROCESSES:
        for paths in (v for v in process.values() if isinstance(v, list)):
            assert all(f"`{path}`" in said for path in paths)
    assert ".github/workflows/third-party.yml" in said


@then(parsers.re("the run is told to (?P<what>wait|go on)$"))
def told(w: Updated, what: str) -> None:
    found = w.answer.json()
    assert w.answer.status_code == 200 and found["next"] is True, w.answer.text
    assert found["updating"] is (what == "wait")


@then("GitHub was asked once to update middle from its approved commit, base being at 1.0.1")
def asked_once(w: Updated) -> None:
    [call] = w.called(START)
    inputs = call["body"]["inputs"]
    assert call["body"]["ref"] == "main" and set(inputs) == {"wave", "tier", "updates", "versions"}
    assert (inputs["wave"], inputs["tier"]) == (w.id, "2")
    assert json.loads(inputs["updates"]) == [{"repository": "Sustenaut/middle", "sha": commit("middle")}]
    assert json.loads(inputs["versions"])["Sustenaut/base"] == "1.0.1"


@then("the journal held the update before that")
def journaled_first(w: Updated) -> None:
    events = [e for e in w.ww.rel.base.storage.events(HEAD) if e.get("updates")]
    assert {e["updates"][-1]["run"] for e in events} == {"", "8888"}


@then("no update was started")
def none_started(w: Updated) -> None:
    assert w.called(START) == []


@then("the update's answer is taken")
def answer_taken(w: Updated) -> None:
    assert w.answer.status_code == 200, w.answer.text


@then(parsers.re("middle is at (?P<where>the merge|its approved commit)$"))
def middle_at(w: Updated, where: str) -> None:
    assert w.middle_row.at == (MERGE if where == "the merge" else commit("middle"))
    told_now = next(p for p in w.run("GET").json()["packages"] if p["package"] == "middle")
    assert (told_now["now"], told_now["sha"]) == (w.middle_row.at, commit("middle"))


@then(parsers.parse('middle is "{outcome}" in the wave, since "{why}"'))
def middle_is(w: Updated, outcome: str, why: str) -> None:
    assert (w.middle_row.outcome, w.middle_row.why) == (outcome, why)


@then("the tier releases middle, at the merge")
def releases_merge(w: Updated) -> None:
    assert w.answer.status_code == 200, w.answer.text
    [going] = w.tier["packages"]
    assert w.ww.rel.releases.get(going["release"]).approved_sha == MERGE


@then("the update is still under way")
def under_way(w: Updated) -> None:
    assert w.update["state"] == "going"


@then(parsers.parse('the update was given up: "{why}"'))
def given_up(w: Updated, why: str) -> None:
    assert (w.update["state"], w.update["why"]) == ("given-up", why)
    assert (w.middle_row.update["outcome"], w.middle_row.at) == ("late", commit("middle"))


@then("GitHub was asked to cancel the update")
def cancel_asked(w: Updated) -> None:
    assert len(w.called(f"{RUN}/cancel")) == 1
