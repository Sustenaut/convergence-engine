"""Live deploys: a released package goes live by itself once staging has run it healthily
(operating-plane/staging-live/step-5-live-deploy-job.md, approved with R1-R3 and AD1-AD7 in
reviews/staging-live-step-5.md).

A state repository declares which packages have a live service, in `live.json` beside state.json:

    {"version": 1,
     "live": {"Sustenaut/integrations": {"package": "pubint", "unit": "integrations",
                                         "workflow": "deploy-live.yml", "staging_workflow": "deploy.yml",
                                         "staging": "https://integrations-staging.sustenaut.eu/healthz",
                                         "staging_unit": "integrations-staging"}}}

`staging_unit` is optional: the unit k8s-deploy.yml records staging's deploys under.

Each minute the engine looks at every declaration (AD1: the look itself starts a leg, so a restart
between a release's merge and its tag loses nothing):

- **The release.** The newest tag `vX` whose commit has a successful `pypi` deployment (the tag
  exists and PyPI took the wheel). Live's version is the newest successful deployment in the
  environment `live` (AD6: `server` is k8s-deploy.yml's own). A newer release than live's, with
  no leg yet, opens one: `waiting-staging`, journaled. A newer leg ends an older one still waiting
  (`superseded`); a `live` deployment the leg did not make ends a waiting leg (`overtaken`, AD4:
  a person's hand deploy or rollback).
- **The gate.** What staging runs: where k8s-deploy.yml recorded staging's deploys (pubdeploy
  0.21.0 and later: GitHub deployments with task `deploy:<staging_unit>` and the `commit` in the
  payload), the newest record's commit, known only when that deploy ended `success` (a failed one
  may have left manifests applied: the gate waits); and staging held after a person went back (the
  last hold asked for that no later record ended) makes the gate wait too, since staging then runs
  an older version than its runs say. Before the first record, staging's newest deploy run
  (`staging_workflow` on the default branch) has finished green (a green run may have left the
  deploy to a newer one still running: then the gate waits). That commit is the tag's or a later
  one whose release code (release.json `code` at the tag) is unchanged since the tag, and the staging health route answers; for ten minutes from the first
  such answer (counted in memory: a restart starts the ten minutes again, so live only waits
  longer). An hour after the leg opened without that, the leg ends `skipped`, saying the gate's last
  reason (such as "staging is held at <commit>"; "staging" when it was counting), and the
  release stays released.
- **The deploy.** `dispatching` is journaled before the dispatch (the intent first), then
  `deploying`. The run is found by its name, `deploy-live <unit> <version>` (R3), created after
  the dispatch; none found ten minutes after it (AD3) means dispatch again, twice at most.
- **Its end (AD7),** read with the `live` deployments read again after the run. Green, and the
  newest successful deployment is this version: `live`; green with nothing deployed (the deploy is
  switched off): `skipped`. Red with no new `live` deployment for the version (it failed before
  deploying): `failed`, live unchanged. Red after deploying: the workflow rolls back itself (R1, one
  owner): its run `deploy-live <unit> <the version live ran before> (no rollback)`, looked for from
  the dispatch on (the workflow starts it before its own run ends), ends `rolled-back`, or `failed`
  when it fails or never starts within ten minutes. The engine never rolls back itself.
- **A version live had once opens no leg,** whatever that deployment's state: a person who went
  back from it meant to (GitHub's record decides, not the engine's day of memory).

**Restarts.** Every journal event holds every leg of the last day (head `convergence.live`); at
start the engine reads the newest back, and the next look picks each open leg up where it was,
asking GitHub before it acts: a `dispatching` leg whose run exists follows it instead of
dispatching again. /busy counts a leg that is dispatching, deploying or rolling back.
"""

from __future__ import annotations

import base64
import calendar
import json
import re
import threading
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from .approvals import JournalRefused

FILE = "live.json"
HEAD = "convergence.live"
SCHEMA = "live/1"
EVERY = 60.0  # how often the loop looks, in seconds
HEALTHY_FOR = 600.0  # staging healthy this long before live (design: ten minutes)
GATE_HOURS = 1.0  # R2: the gate's own deadline, from the leg's opening
NO_RUN = 600.0  # AD3: a dispatch with no run after this is dispatched again
ATTEMPTS = 2
COMPARE_FILES = 300  # the most files GitHub's comparison lists
KEEP_SECONDS = 86400.0
WAITING = ("waiting-staging",)
WORKING = ("dispatching", "deploying", "rolling-back")
OPEN = WAITING + WORKING
TAG = re.compile(r"v(\d+)\.(\d+)\.(\d+)")
FIELDS = ("package", "unit", "workflow", "staging_workflow", "staging")
OPTIONAL = ("staging_unit",)


def iso(moment: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(moment))


def epoch(text: str) -> float:
    return float(calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ")))


def declarations(text: str, where: str = FILE) -> list[dict[str, str]]:
    """Every declaration in the file, with its repository; a ValueError says what is wrong."""
    try:
        data = json.loads(text)
    except ValueError:
        raise ValueError(f"{where} is not JSON") from None
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("live"), dict):
        raise ValueError(f'{where} is not {{"version": 1, "live": {{...}}}}')
    found = []
    for repository, entry in sorted(data["live"].items()):
        if not isinstance(entry, dict) or not all(isinstance(entry.get(k), str) and entry[k] for k in FIELDS):
            raise ValueError(f"{where}: {repository} needs {', '.join(FIELDS)}")
        if not entry["staging"].startswith("https://"):
            raise ValueError(f"{where}: {repository}'s staging is not an https URL")
        if any(k in entry and not (isinstance(entry[k], str) and entry[k]) for k in OPTIONAL):
            raise ValueError(f"{where}: {repository}'s {', '.join(OPTIONAL)} is not a name")
        found.append({"repository": repository, **{k: entry[k] for k in FIELDS + OPTIONAL if k in entry}})
    return found


def run_name(unit: str, version: str) -> str:
    return f"deploy-live {unit} {version}"


class GitHub:
    """What a live leg asks of GitHub, through the engine's Caller (proposals.GitHub.call): reads with
    the rounds' token, a dispatch with one minted for the repository alone."""

    def __init__(self, github: Any, read_token: Callable[[], str], dispatch_token: Callable[[str], str]):
        self.github, self.read_token, self.dispatch_token = github, read_token, dispatch_token

    def get(self, path: str) -> Any:
        return self.github.call(self.read_token(), "GET", path)

    def tags(self, repository: str) -> list[tuple[str, str]]:
        return [(str(t["name"]), str(t["commit"]["sha"])) for t in self.get(f"/repos/{repository}/tags?per_page=30") or []]

    def deployments(self, repository: str, environment: str) -> list[dict[str, Any]]:
        """The environment's newest deployments, each with its latest status's state."""
        found = []
        for d in self.get(f"/repos/{repository}/deployments?environment={quote(environment)}&per_page=10") or []:
            statuses = self.get(f"/repos/{repository}/deployments/{int(d['id'])}/statuses?per_page=1") or []
            payload = d.get("payload") if isinstance(d.get("payload"), dict) else {}
            found.append({"sha": str(d.get("sha") or ""), "created_at": str(d.get("created_at") or ""),
                          "version": str(payload.get("version") or ""),
                          "state": str(statuses[0].get("state") or "") if statuses else ""})
        return found

    def recorded(self, repository: str, unit: str) -> dict[str, str] | None:
        """The unit's deploys as k8s-deploy.yml records them (environment `main`): None before its first record; else the
        commit the newest says it deployed, how that deploy ended (`in_progress` until it did), and the
        commit an open hold keeps the unit at ("" when none). As pubdeploy's deploy.rollout judges
        it: the last hold asked for (`asked`, else its own id), unless a record `ends` holds up to it;
        a deploy recorded after a hold ends nothing."""
        task = quote(f"deploy:{unit}", safe=":")
        records = [d for d in self.get(f"/repos/{repository}/deployments?environment=main&task={task}&per_page=100") or []
                   if isinstance(d.get("payload"), dict) and d["payload"].get("commit")]
        if not records:
            return None
        newest = max(records, key=lambda d: int(d["id"]))
        statuses = self.get(f"/repos/{repository}/deployments/{int(newest['id'])}/statuses?per_page=1") or []
        asked, held = max(((int(d["payload"].get("asked") or d["id"]), str(d["payload"]["commit"]))
                           for d in records if d["payload"].get("hold") is True), default=(0, ""))
        ended = max(int(d["payload"].get("ends") or 0) for d in records)
        return {"commit": str(newest["payload"]["commit"]),
                "state": str(statuses[0].get("state") or "in_progress") if statuses else "in_progress",
                "held": held if asked > ended else ""}

    def runs(self, repository: str, file: str) -> list[dict[str, Any]]:
        found = self.get(f"/repos/{repository}/actions/workflows/{quote(file)}/runs?per_page=30") or {}
        return [{"id": int(r["id"]), "name": str(r.get("display_title") or ""), "status": str(r.get("status") or ""),
                 "conclusion": str(r.get("conclusion") or ""), "created_at": str(r.get("created_at") or ""),
                 "head_sha": str(r.get("head_sha") or ""), "head_branch": str(r.get("head_branch") or ""),
                 "url": str(r.get("html_url") or "")}
                for r in found.get("workflow_runs") or []]

    def default_branch(self, repository: str) -> str:
        return str((self.get(f"/repos/{repository}") or {}).get("default_branch") or "main")

    def changed(self, repository: str, base: str, head: str) -> tuple[str, list[str]]:
        """The comparison's status (identical, ahead, behind, diverged) and the files it changes."""
        found = self.get(f"/repos/{repository}/compare/{quote(base)}...{quote(head)}") or {}
        return str(found.get("status") or ""), [str(f.get("filename") or "") for f in found.get("files") or []]

    def code(self, repository: str, ref: str) -> list[str]:
        """release.json's `code` at that ref: the paths a release ships."""
        found = self.get(f"/repos/{repository}/contents/release.json?ref={quote(ref)}") or {}
        data = json.loads(base64.b64decode(str(found.get("content") or "")).decode() or "{}")
        return [str(p) for p in data.get("code") or []]

    def dispatch(self, repository: str, file: str, ref: str, inputs: dict[str, str]) -> None:
        token = self.dispatch_token(repository.split("/", 1)[1])
        self.github.call(token, "POST", f"/repos/{repository}/actions/workflows/{quote(file)}/dispatches",
                         operation="dispatch", body={"ref": ref, "inputs": inputs})


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(x) for x in version.split("."))


class Live:
    def __init__(self, engine: Any, github: GitHub, healthy: Callable[[str], bool], ledger: Any, *,
                 read: Callable[..., tuple[list[Any], str, bool]] | None = None,
                 log: Callable[[str], None] = print, clock: Callable[[], float] = time.time):
        from .upgrades import read as read_files
        self.engine, self.github, self.healthy, self.ledger = engine, github, healthy, ledger
        self.read = read or read_files
        self.log, self.clock = log, clock
        self.legs: list[dict[str, Any]] = []
        self.first_healthy: dict[str, float] = {}  # leg id -> the first healthy answer since this pod started
        self.lock = threading.Lock()
        self.loaded = False  # the journal was read back: until then nothing is written, and each look tries again

    # --- The journal

    def start(self) -> None:
        """The legs of the last day, as the newest event left them."""
        try:
            document = self.ledger.load() or {}
        except Exception as e:  # noqa: BLE001 - the engine starts all the same; the next look tries again
            self.log(f"convergence: live: the journal could not be read back ({type(e).__name__}); "
                     "tried again at the next look")
            return
        self.loaded = True
        self.legs = [leg for leg in document.get("legs") or [] if isinstance(leg, dict)]
        if open_ := [leg["id"] for leg in self.legs if leg.get("state") in OPEN]:
            self.log(f"convergence: live: {len(open_)} open leg(s) brought back from the journal")

    def _move(self, leg: dict[str, Any], state: str, now: float, **fields: Any) -> bool:
        """The leg's new state, journaled first: False (and nothing changed) when the journal refused."""
        was = dict(leg)
        leg.update(fields, state=state)
        leg.setdefault("changes", []).append({"state": state, "at": iso(now)})
        since = now - KEEP_SECONDS
        kept = [x for x in self.legs if x.get("state") in OPEN or epoch(x["at"]) >= since]
        try:
            self.ledger.append({"schema": SCHEMA, "legs": kept})
        except JournalRefused as e:
            leg.clear()
            leg.update(was)
            self.log(f"convergence: live: {leg['id']}: {state} was not journaled ({e}); tried again next look")
            return False
        self.legs = kept
        if state not in OPEN:
            self.first_healthy.pop(leg["id"], None)
        reason = f" ({leg['reason']})" if leg.get("reason") and state not in OPEN else ""
        self.log(f"convergence: live: {leg['id']}: {state}{reason}")
        return True

    def busy(self) -> list[dict[str, Any]]:
        """The legs a restart would cut short: dispatching, deploying or rolling back."""
        return [leg for leg in list(self.legs) if leg.get("state") in WORKING]

    # --- Each look

    def loop(self, stop: threading.Event, every: float = EVERY) -> None:  # pragma: no cover - the pod's thread
        while not stop.wait(every):
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 - looked at again next time
                self.log(f"convergence: live: {type(e).__name__}: {e}")

    def tick(self) -> list[str]:
        """One look at every declaration: what each leg did."""
        if not self.loaded:
            self.start()
            if not self.loaded:
                return ["the journal could not be read back"]
        found, _, _ = self.read(self.engine, FILE, declarations, lambda said: self.log(f"convergence: live: {said}"))
        said = []
        with self.lock:
            for declaration in found:
                try:
                    said += self._look(declaration, self.clock())
                except Exception as e:  # noqa: BLE001 - said, and looked at again next look
                    self.log(f"convergence: live: {declaration['repository']}: GitHub could not be read "
                             f"({type(e).__name__})")
        return said

    def _look(self, d: dict[str, str], now: float) -> list[str]:
        repository = d["repository"]
        lives = self.github.deployments(repository, "live")
        said = []
        released = self._released(repository)
        if released is not None:
            said += self._open(d, released, lives, now)
        for leg in [x for x in self.legs if x["repository"] == repository and x.get("state") in OPEN]:
            said.append(f"{leg['id']}: {self._advance(d, leg, lives, now)}")
        return said

    def _released(self, repository: str) -> tuple[str, str] | None:
        """The newest release: its version and tag commit, a tag PyPI took (a successful `pypi` deployment)."""
        published = {x["sha"] for x in self.github.deployments(repository, "pypi") if x["state"] == "success"}
        tags = [(name[1:], sha) for name, sha in self.github.tags(repository) if TAG.fullmatch(name) and sha in published]
        return max(tags, key=lambda t: version_key(t[0]), default=None)

    def _open(self, d: dict[str, str], released: tuple[str, str], lives: list[dict[str, Any]], now: float) -> list[str]:
        version, sha = released
        live = next((x["version"] for x in lives if x["state"] == "success"), "")
        if live and version_key(version) <= version_key(live):
            return []
        if any(x["version"] == version for x in lives):  # AK1: live had it once (a person may have gone back)
            return []
        mine = [x for x in self.legs if x["repository"] == d["repository"]]
        if any(x["version"] == version for x in mine):
            return []
        said = []
        for older in [x for x in mine if x.get("state") in WAITING]:
            if self._move(older, "superseded", now, reason=f"{version} was released"):
                said.append(f"{older['id']}: superseded")
        leg = {"id": f"{d['unit']}-{version}", "repository": d["repository"], "unit": d["unit"],
               "version": version, "sha": sha, "was": live, "at": iso(now), "attempts": 0}
        self.legs.append(leg)
        if not self._move(leg, "waiting-staging", now):
            self.legs.remove(leg)
            return said
        return [*said, f"{leg['id']}: opened"]

    def _advance(self, d: dict[str, str], leg: dict[str, Any], lives: list[dict[str, Any]], now: float) -> str:
        state = leg["state"]
        if state == "waiting-staging":
            return self._gate(d, leg, lives, now)
        if state in ("dispatching", "deploying"):
            return self._follow(d, leg, now)
        return self._rollback(d, leg, now)

    # --- The gate

    def _gate(self, d: dict[str, str], leg: dict[str, Any], lives: list[dict[str, Any]], now: float) -> str:
        opened = epoch(leg["at"])
        if any(epoch(x["created_at"]) >= opened and x["version"] != leg["version"] for x in lives):
            self._move(leg, "overtaken", now, reason="live was deployed by hand")
            return "overtaken"
        if now - opened >= GATE_HOURS * 3600:
            self._move(leg, "skipped", now, reason=leg.get("staging") or "staging")
            return "skipped"
        why = self._staging(d, leg)
        if why:
            self.first_healthy.pop(leg["id"], None)
            leg["staging"] = why
            return f"waiting: {why}"
        first = self.first_healthy.setdefault(leg["id"], now)
        if now - first < HEALTHY_FOR:
            return f"staging healthy for {int(now - first)} s"
        return self._dispatch(d, leg, now)

    def _staging(self, d: dict[str, str], leg: dict[str, Any]) -> str:
        """Why staging does not pass the gate now; empty when it does."""
        repository = d["repository"]
        recorded = self.github.recorded(repository, d["staging_unit"]) if d.get("staging_unit") else None
        if recorded is not None:
            if recorded["held"]:
                return f"staging is held at {recorded['held'][:7]}"
            if recorded["state"] != "success":
                return f"what staging runs is unknown: its last deploy was {recorded['state']}"
            head = recorded["commit"]
        else:
            branch = self.github.default_branch(repository)
            on_main = [r for r in self.github.runs(repository, d["staging_workflow"]) if r["head_branch"] == branch]
            if not on_main:
                return "no staging deploy has finished"
            newest = max(on_main, key=lambda r: r["created_at"])
            if newest["status"] != "completed":  # AK4: an older green run may have left staging to this one
                return "a newer staging deploy is running"
            if newest["conclusion"] != "success":
                return f"staging's last deploy was {newest['conclusion']}"
            head = newest["head_sha"]
        status, files = self.github.changed(repository, leg["sha"], head)
        if len(files) >= COMPARE_FILES:  # GitHub lists 300 at most: a full list may hide release code
            return "staging runs release code changed since the tag"
        if status not in ("identical", "ahead"):
            return "staging is not on the release's commit or later"
        code = self.github.code(repository, leg["sha"])
        if any(f == p or (p.endswith("/") and f.startswith(p)) for f in files for p in code):
            return "staging runs release code changed since the tag"
        if not self.healthy(d["staging"]):
            return "staging's health route does not answer"
        return ""

    # --- The deploy

    def _dispatch(self, d: dict[str, str], leg: dict[str, Any], now: float) -> str:
        if leg["attempts"] >= ATTEMPTS:
            self._move(leg, "failed", now, reason="no run after two dispatches")
            return "failed"
        if not self._move(leg, "dispatching", now, dispatched=iso(now), attempts=leg["attempts"] + 1):
            return "not dispatched: the journal refused"
        repository = d["repository"]
        try:
            self.github.dispatch(repository, d["workflow"], self.github.default_branch(repository),
                                 {"version": leg["version"]})
        except Exception as e:  # noqa: BLE001 - the next look finds no run and, after NO_RUN, dispatches again
            self.log(f"convergence: live: {leg['id']}: the dispatch failed ({type(e).__name__})")
            return "dispatch failed"
        self._move(leg, "deploying", now)
        return "dispatched"

    def _run(self, d: dict[str, str], since: str, matches: Callable[[str], bool]) -> dict[str, Any] | None:
        after = epoch(since) - 60  # GitHub's clock and ours
        found = [r for r in self.github.runs(d["repository"], d["workflow"])
                 if matches(r["name"]) and epoch(r["created_at"]) >= after]
        return min(found, key=lambda r: r["created_at"], default=None)

    def _follow(self, d: dict[str, str], leg: dict[str, Any], now: float) -> str:
        name = run_name(leg["unit"], leg["version"])
        run = self._run(d, leg["dispatched"], lambda n: n == name)
        if run is None:
            if now - epoch(leg["dispatched"]) < NO_RUN:
                return "no run yet"
            return self._dispatch(d, leg, now)
        if leg.get("run") != run["id"]:
            self._move(leg, "deploying", now, run=run["id"], url=run["url"])
        if run["status"] != "completed":
            return "deploying"
        lives = self.github.deployments(d["repository"], "live")  # read again: the run ran after the first read
        if run["conclusion"] == "success":
            newest = next((x for x in lives if x["state"] == "success"), None)
            if newest is not None and newest["version"] == leg["version"]:
                self._move(leg, "live", now)
                return "live"
            self._move(leg, "skipped", now, reason="the run deployed nothing (is the deploy switched on?)")
            return "skipped"
        dispatched = epoch(leg["dispatched"])
        if not any(x["version"] == leg["version"] and epoch(x["created_at"]) >= dispatched - 60 for x in lives):
            self._move(leg, "failed", now, reason="the deploy failed before deploying; live is unchanged")
            return "failed"
        self._move(leg, "rolling-back", now, failed_at=iso(now))
        return "rolling back"

    def _rollback(self, d: dict[str, str], leg: dict[str, Any], now: float) -> str:
        # AK2: the workflow dispatches its rollback before its own run ends, so look from the dispatch,
        # for the version live ran before
        name = f"{run_name(leg['unit'], leg.get('was') or '')} (no rollback)"
        run = self._run(d, leg["dispatched"], lambda n: n == name)
        if run is None:
            if now - epoch(leg["failed_at"]) < NO_RUN:
                return "no rollback run yet"
            self._move(leg, "failed", now, reason="the deploy failed and no rollback ran")
            return "failed"
        if run["status"] != "completed":
            if leg.get("rollback_run") != run["id"]:
                self._move(leg, "rolling-back", now, rollback_run=run["id"], rollback_url=run["url"])
            return "rolling back"
        if run["conclusion"] == "success":
            self._move(leg, "rolled-back", now, rollback_run=run["id"], rollback_url=run["url"])
            return "rolled back"
        self._move(leg, "failed", now, rollback_run=run["id"], rollback_url=run["url"],
                   reason="the deploy failed and so did its rollback")
        return "failed"
