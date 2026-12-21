"""Steps for the nightly upgrade check (upgrades.feature), on test_runs.py's live world: the Job
executor, release-state's clone, and GitHub faked where upgrades.py asks it."""

from __future__ import annotations

import calendar as _calendar
import json as _json
import time as _time
from typing import Any

from fastapi.testclient import TestClient as _TestClient
from pytest_bdd import given, parsers, then, when

from convergence import upgrades as _upgrades
from convergence.approvals import Ledger as _Ledger
from convergence.jobs import GRACE as _GRACE, job_name as _job_name
from convergence.journals import Journals as _Journals
from convergence.page import create_app as _create_app

from .world import REPOSITORY as _REPOSITORY, SITE as _SITE, person as _person



_STATE = "Sustenaut/release-state"
_IMAGE = "ghcr.io/x/notifier"


def _at(hhmm: str, day: str = "2026-12-15") -> float:
    return float(_calendar.timegm(_time.strptime(f"{day}T{hhmm}:00Z", "%Y-%m-%dT%H:%M:%SZ")))


class _Heads:
    """GitHub, as upgrades.py asks it: open heads, which workflows passed on each, statuses set."""

    def __init__(self) -> None:
        self.pulls: list[tuple[int, str]] = []
        self.green: dict[str, set[str]] = {}
        self.statuses: list[tuple[str, str, str, str]] = []
        self.down = False
        self.refuse_status = False

    def heads(self, repository: str) -> list[tuple[int, str]]:
        if self.down:
            raise RuntimeError("GitHub said 502")
        return list(self.pulls)

    def passed(self, repository: str, sha: str, workflow: str) -> bool:
        return workflow in self.green.get(sha, set())

    def status(self, repository: str, sha: str, state: str, url: str) -> None:
        if self.refuse_status:
            raise RuntimeError("GitHub said 403")
        self.statuses.append((repository, sha, state, url))


def _declare(live: Any, need: str, window: str) -> None:
    clone = live.world.engine.clones.path(_STATE)
    clone.mkdir(parents=True, exist_ok=True)
    (clone / "upgrade-checks.json").write_text(_json.dumps({"version": 1, "checks": {_REPOSITORY: {
        "unit": "notifier", "need": need, "image": _IMAGE, "candidates": "notifier-candidate",
        "proofs": "notifier-proofs", "window": window, "account": "upgrade-check", "deadline_minutes": 180}}}))


def _checker(live: Any) -> _upgrades.Upgrades:
    w = live.world
    live.heads = getattr(live, "heads", None) or _Heads()
    live.upgrades = _upgrades.Upgrades(w.approvals, live.runs, w.engine, live.heads,
                             _Ledger(w.storage, head=_upgrades.HEAD, name="upgrade-check.json"), site=_SITE, log=w.lines.append,
                             clock=lambda: live.upgrade_now)
    w.client = _TestClient(_create_app(w.engine, _Journals(w.storage), w.approvals, w.callers, site=_SITE, key=b"k" * 32,
                                     clock=lambda: w.now, runs=live.runs, upgrades=live.upgrades))
    return live.upgrades


@given(parsers.parse('release-state declares an upgrade check of "{need}" for Sustenaut/notifier, from {start} to {end}'))
def declares(live: Any, need: str, start: str, end: str) -> None:
    _declare(live, need, f"{start}-{end}")
    live.window = f"{start}-{end}"


@given("release-state declares no upgrade check")
def declares_none(live: Any) -> None:
    (live.world.engine.clones.path(_STATE) / "upgrade-checks.json").unlink()


@given(parsers.parse("release-state's upgrade-checks.json is \"{text}\""))
def declares_wrong(live: Any, text: str) -> None:
    (live.world.engine.clones.path(_STATE) / "upgrade-checks.json").write_text(text.replace('\\"', '"'))


@given(parsers.parse("release-state's upgrade check declaration has {fault}"))
def declaration_fault(live: Any, fault: str) -> None:
    path = live.world.engine.clones.path(_STATE) / "upgrade-checks.json"
    data = _json.loads(path.read_text())
    entry = data["checks"][_REPOSITORY]
    if fault == "text that is not JSON":
        path.write_text("{")
        return
    if fault == "the version 2":
        data["version"] = 2
    elif fault == "no deadline":
        del entry["deadline_minutes"]
    else:
        entry["window"] = fault.split('"')[1]
    path.write_text(_json.dumps(data))


@given("storage refuses every write once the check starts")
def refuses_rows(live: Any) -> None:
    live.world.storage.refuse_writes = True


@given(parsers.parse("the upgrade checker, at {hhmm} UTC"))
def checker_at(live: Any, hhmm: str) -> None:
    live.upgrade_now = _at(hhmm)
    _checker(live)
    live.upgrades.start()


@given("the upgrade checker is not this engine's")
def not_this_engines(live: Any) -> None:
    from .test_runs import _bind  # noqa: PLC0415
    _bind(live, live.runs)


@given(parsers.parse('the pull request {number:d} at "{sha}" made its candidate and passed its proofs'))
def head_green(live: Any, number: int, sha: str) -> None:
    live.heads.pulls.append((number, sha))
    live.heads.green[sha] = {"notifier-candidate", "notifier-proofs"}


@given(parsers.parse('a fork\'s pull request {number:d} at "{sha}" made its candidate and passed its proofs'))
def fork_head(live: Any, number: int, sha: str) -> None:
    live.heads.green[sha] = {"notifier-candidate", "notifier-proofs"}  # GitHub.heads leaves a fork's out


@given(parsers.parse('the pull request {number:d} at "{sha}" passed its proofs, with no candidate'))
def no_candidate(live: Any, number: int, sha: str) -> None:
    live.heads.pulls.append((number, sha))
    live.heads.green[sha] = {"notifier-proofs"}


@given(parsers.parse('the pull request {number:d} at "{sha}" made its candidate, its proofs red'))
def proofs_red(live: Any, number: int, sha: str) -> None:
    live.heads.pulls.append((number, sha))
    live.heads.green[sha] = {"notifier-candidate"}


@given("GitHub cannot be read")
def github_down(live: Any) -> None:
    live.heads.down = True
    live.heads.pulls.append((7, "abc123"))


@given("GitHub refuses every status")
def refuses_status(live: Any) -> None:
    live.heads.refuse_status = True


@given(parsers.parse('the upgrade journal holds a started row for "{sha}" whose run is gone'))
def started_row(live: Any, sha: str) -> None:
    _Ledger(live.world.storage, head=_upgrades.HEAD, name="upgrade-check.json").append({"schema": 1, "rows": [
        {"repository": _REPOSITORY, "pr": 7, "head": sha, "image": f"{_IMAGE}:candidate-{sha}", "declaration": "",
         "night": "2026-12-14", "started_at": "2026-12-15T02:00:00Z", "run": "", "state": "started"}]})
    live.heads.statuses.clear()


@given("an engine without live runs")
def without_runs(live: Any) -> None:
    live.world.approvals.runs = None


@given("the unit notifier is frozen")
def unit_frozen(live: Any) -> None:
    from types import SimpleNamespace  # noqa: PLC0415
    said = "notifier is being updated: access changes are paused until 12:15 UTC"
    live.world.engine.freezes = SimpleNamespace(frozen=lambda repository, unit: said if unit == "notifier" else "")


@when("the upgrade checker looks")
def looks(live: Any) -> None:
    live.said = live.upgrades.tick()
    if live.said and live.said in live.runs.runs:
        live.run = live.runs.runs[live.said]
        from .test_runs import _until  # noqa: PLC0415
        live.world.approvals.wait()
        _until(live, lambda: live.run.state == "running")


@when("the upgrade checker starts")
def checker_starts(live: Any) -> None:
    live.upgrades = _checker(live)
    live.upgrades.start()


@when(parsers.parse("the next night comes, at {hhmm} UTC"))
def next_night(live: Any, hhmm: str) -> None:
    live.upgrade_now = _at(hhmm, "2026-12-16")


@when("the upgrade check's end is judged")
def judged(live: Any) -> None:
    from .test_runs import _ended  # noqa: PLC0415
    _ended(live)
    live.upgrades.wait()


@when(parsers.parse('the run\'s executor fails "{need}" saying "{said}", and exits 0'))
def fails_saying(live: Any, need: str, said: str) -> None:
    from .test_runs import _event, posts_exit  # noqa: PLC0415
    for frm, to in (("waiting", "checking"), ("checking", "found"), ("found", "fulfilling"), ("fulfilling", "failed")):
        body = {"seq": live.run.needs[need].seq + 1, "need": need, "from": frm, "to": to, "at": "now",
                **({"result": said, "ok": False} if to == "failed" else {})}
        assert _event(live, body).status_code == 200
    posts_exit(live, 0)


@when(parsers.parse('that run\'s executor walks "{need}" to ready, and exits 0'))
def that_run_walks(live: Any, need: str) -> None:
    from .test_runs import _until, walks_to_ready  # noqa: PLC0415
    live.run = live.runs.runs[live.pressed.id]
    live.world.approvals.wait()
    _until(live, lambda: live.run.state == "running")
    walks_to_ready(live, need)


@when("the engine restarts")
def restarts(live: Any) -> None:
    from .test_runs import new_pod  # noqa: PLC0415
    new_pod(live)
    live.run = live.runs.runs[live.run.id]
    live.heads.statuses.clear()
    checker_starts(live)


@when("a person asks the run to be checked again")
def asks_again(live: Any) -> None:
    live.answer = live.world.client.post(f"/runs/{live.run.id}/again", headers=_person())


@when(parsers.re(r'the engine is asked to start "(?P<kind>[^"]+)" through "(?P<need>[^"]+)"(?P<rest>.*)$'))
def asked_to_start(live: Any, kind: str, need: str, rest: str) -> None:
    unit = rest.split('"')[1] if ' in "' in rest else "notifier"
    if "refusing" in rest:
        live.world.storage.refuse_writes = True
    live.pressed = live.world.approvals.operate_automatic(
        _REPOSITORY, unit, {"kind": kind, "need": need, "address": "x", "account": "upgrade-check"},
        "" if "undeclared" in rest else f"{_STATE}@{'c' * 40}", 600)


@then(parsers.parse('it started a run of "{kind}" of "{image}" through "{need}"'))
def started(live: Any, kind: str, image: str, need: str) -> None:
    assert live.said in live.runs.runs, live.said
    run = live.runs.runs[live.said]
    assert (run.operation["kind"], run.operation["address"], run.operation["need"]) == (kind, image, need), run.operation


@then(parsers.parse('it started nothing, saying "{said}"'))
def started_nothing(live: Any, said: str) -> None:
    assert live.said == said, live.said


@then("the run is running, approved by the engine, its operation automatic")
def by_engine(live: Any) -> None:
    run = live.run
    assert run.state == "running" and run.approver == "engine", (run.state, run.approver)
    assert run.operation["automatic"] is True and run.operation["deadline_seconds"] == 10800, run.operation
    ask = live.world.approvals.asks[run.id]
    assert ask.requester.kind == "engine" and ask.requester.sha == f"{_STATE}@{'c' * 40}", ask.requester


@then(parsers.parse('its Job runs as "{account}" with its own token mounted, for {seconds:d} seconds and the grace'))
def job_account(live: Any, account: str, seconds: int) -> None:
    from .test_runs import _made  # noqa: PLC0415
    job = _made(live)
    pod = job["spec"]["template"]["spec"]
    assert pod["serviceAccountName"] == account and pod["automountServiceAccountToken"] is True, pod
    assert job["spec"]["activeDeadlineSeconds"] == seconds + _GRACE, job["spec"]


@then("its Job gets no credentials of the namespace's, no walk secret and no GitHub token")
def job_stripped(live: Any) -> None:
    from .test_runs import _made  # noqa: PLC0415
    container = _made(live)["spec"]["template"]["spec"]["containers"][0]
    names = {e["name"] for e in container["env"]}
    assert "envFrom" not in container, container
    assert not names & {"GITHUB_TOKEN", "GH_TOKEN"} and not any(n.startswith("walk.") for n in names), names
    secret, = live.kube.of("Secret")
    assert set(secret["data"]) == {"token"}, secret["data"]


@then(parsers.parse('the journal says the Job runs as "{account}", no credentials of the namespace\'s'))
def journal_account(live: Any, account: str) -> None:
    said = [e.get("result") or "" for e in live.run.journal]
    assert any(f"its Job {_job_name(live.run.id)}" in s and f"as {account}, no credentials" in s for s in said), said


@then(parsers.parse('"{sha}" got the status "{state}", saying "{said}", linked to the {where}'))
def got_status(live: Any, sha: str, state: str, said: str, where: str) -> None:
    from convergence.upgrades import SAYS  # noqa: PLC0415
    url = _SITE if where == "site" else f"{_SITE}/runs/{live.run.id}"
    assert (_REPOSITORY, sha, state, url) == live.heads.statuses[-1], live.heads.statuses
    assert SAYS[state] == said


@then("no status was set")
def no_status(live: Any) -> None:
    assert live.heads.statuses == [], live.heads.statuses


def _last_row(live: Any) -> dict:
    document = _json.loads(live.world.storage.get_head(_upgrades.HEAD)[0])
    return document["rows"][-1]


@then(parsers.parse('the upgrade journal\'s last row is "{state}" for pull request {number:d} at "{sha}", naming '
                    'release-state\'s commit'))
def row_started(live: Any, state: str, number: int, sha: str) -> None:
    row = _last_row(live)
    assert (row["state"], row["pr"], row["head"], row["run"]) == (state, number, sha, live.run.id), row
    assert row["declaration"] == f"{_STATE}@{'c' * 40}" and row["image"] == f"{_IMAGE}:candidate-{sha}", row


@then(parsers.parse('the upgrade journal\'s last row is "{state}", with the fact "{k1}" "{v1}" and "{k2}" "{v2}"'))
def row_facts(live: Any, state: str, k1: str, v1: str, k2: str, v2: str) -> None:
    row = _last_row(live)
    assert row["state"] == state and row["facts"][k1] == v1 and row["facts"][k2] == v2, row


@then(parsers.parse('the upgrade journal\'s last row is "{state}", saying "{said}"'))
def row_saying(live: Any, state: str, said: str) -> None:
    row = _last_row(live)
    assert row["state"] == state and said in row["why"], row


@when(parsers.parse("the window is looked at, at {a}, {b}, {c} and {d} UTC"))
def window(live: Any, a: str, b: str, c: str, d: str) -> None:
    clone = live.world.engine.clones.path(_STATE)
    declaration, = _upgrades.declarations((clone / "upgrade-checks.json").read_text())
    live.open = ["open" if declaration.open_at(_at(t)) else "shut" for t in (a, b, c, d)]


@then(parsers.parse('the upgrade journal\'s last row says the status "{state}" was not set'))
def row_status_not_set(live: Any, state: str) -> None:
    row = _last_row(live)
    assert row["status_not_set"].startswith(f"{state} ("), row


@then(parsers.parse("the window was {a}, {b}, {c} and {d}"))
def window_is(live: Any, a: str, b: str, c: str, d: str) -> None:
    assert live.open == [a, b, c, d], live.open


class _Calls:
    """GitHub's API through the Caller, as proposals.GitHub.call makes each request."""

    def __init__(self) -> None:
        self.pulls: list[dict] = []
        self.runs: dict[str, list[dict]] = {}
        self.asked: list[tuple[str, str, str, str, Any]] = []

    def call(self, token: str, method: str, path: str, operation: str = "read", body: Any = None) -> Any:
        self.asked.append((method, path, operation, token, body))
        if path.startswith(f"/repos/{_REPOSITORY}/pulls"):
            return self.pulls
        if "/actions/runs?head_sha=" in path:
            return {"workflow_runs": self.runs.get(path.split("head_sha=")[1].split("&")[0], [])}
        return None


@given(parsers.parse('GitHub answers for Sustenaut/notifier: pull request {a:d} at "{sa}" from itself, {b:d} at '
                     '"{sb}" from a fork'))
def github_answers(live: Any, a: int, sa: str, b: int, sb: str) -> None:
    live.calls = _Calls()
    live.calls.pulls = [{"number": a, "head": {"sha": sa, "repo": {"full_name": _REPOSITORY}}},
                        {"number": b, "head": {"sha": sb, "repo": {"full_name": "someone/notifier"}}},
                        {"number": 9, "head": {"sha": "gone", "repo": None}}]
    live.github = _upgrades.GitHub(live.calls, lambda: "ghs_read", lambda name: f"ghs_status_{name}")


@given(parsers.parse('on "{sha}" the workflow "{good}" ran twice, the latest passing, and "{bad}" failed'))
def workflow_runs(live: Any, sha: str, good: str, bad: str) -> None:
    path = ".github/workflows/{}.yml"
    live.calls.runs[sha] = [
        {"path": path.format(good), "conclusion": "failure", "created_at": "2026-12-14T01:00:00Z"},
        {"path": path.format(good), "conclusion": "success", "created_at": "2026-12-14T02:00:00Z"},
        {"path": path.format(bad), "conclusion": "failure", "created_at": "2026-12-14T02:00:00Z"}]


@when("GitHub is read for Sustenaut/notifier's heads and their workflows")
def github_read(live: Any) -> None:
    live.read = {"heads": live.github.heads(_REPOSITORY),
                 "passed": {w: live.github.passed(_REPOSITORY, "abc123", w)
                            for w in ("notifier-candidate", "notifier-proofs", "other")}}


@then(parsers.parse('GitHub\'s heads of Sustenaut/notifier are {number:d} at "{sha}"'))
def github_heads(live: Any, number: int, sha: str) -> None:
    assert live.read["heads"] == [(number, sha)]


@then(parsers.parse('on "{sha}" "{good}" passed, "{bad}" did not, and "{never}" never ran'))
def github_passed(live: Any, sha: str, good: str, bad: str, never: str) -> None:
    assert live.read["passed"] == {good: True, bad: False, never: False}


@when(parsers.parse('the status "{state}" is set on "{sha}"'))
def set_status(live: Any, state: str, sha: str) -> None:
    live.github.status(_REPOSITORY, sha, state, f"{_SITE}/runs/r1")


@then(parsers.parse('GitHub was asked "{method} {path}" as "{operation}", with a token for "{name}"'))
def github_asked(live: Any, method: str, path: str, operation: str, name: str) -> None:
    asked = live.calls.asked[-1]
    assert asked[:4] == (method, path, operation, f"ghs_status_{name}"), asked


@then(parsers.parse('the status said "{said}", in the context "{context}", linked to "{url}"'))
def status_said(live: Any, said: str, context: str, url: str) -> None:
    assert live.calls.asked[-1][4] == {"state": "success", "context": context, "description": said, "target_url": url}


# The steps alone (pytest-bdd's fixtures for them), so test_runs.py's star import brings nothing else.
__all__ = [n for n in list(globals()) if n.startswith("pytestbdd_")]  # noqa: PLE0605
