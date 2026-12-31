"""The updates between the tiers of a whole wave ("One approval for a whole wave", build step 3).

    POST /whole-waves/ID/updates   {"tier": 2, "updates": [{"repository", "outcome", "why", "head", "merge", "pr", ...}]}

When a tier is out, the next one's `look` job asks for the wave (whole_waves.py). The engine then picks
the packages that waited for what this wave released (`needs`, which the tier's plan says of each) and
starts one run of release-controlplane's `wave-update.yml` for them, journaled first. The run's name
says the wave and the tier, so a restart finds it again. Until it has answered the wave is `updating`,
its `look` job waits, and no tier is opened.

The answer is one of four for each package:

- merged: wave_changes.py checks the merge at GitHub. Right, it is the commit the wave takes of that
  package now, though not the one that was approved; anything else leaves the package out.
- nothing: it goes on as it is.
- red: with the new versions its checks fail, so it is left out.
- late: nobody knows, so it goes on as it is. The cut refuses it if its main moved after all.

A run that says nothing within UPDATE_SECONDS, or ends without a word, is given up for good, and all
of its packages are late. A package is updated once at most. These are never: the repositories that
run the wave, and the integrations while an experiment there unplugs one.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote

from .callers import MAIN, Refused, Requester
from .dispatches import epoch, iso_of
from .wave_changes import INTEGRATIONS, Unfit, checker
from .waves import CONTROLPLANE, REPOSITORY
from .workflows import Workflows, minted

EVENTS = ("workflow_dispatch",)
UPDATE_SECONDS = 90 * 60.0  # from the start of a run to its answer; pubfleet's jobs end before that
OUTCOMES = ("merged", "nothing", "red", "late")
ENGINE = "Sustenaut/convergence-engine"  # a merge there restarts what holds the wave
UNDER_WAY = ("in_progress", "queued", "waiting", "requested", "pending")  # what GitHub calls a run that isn't over
UNPLUG = "unplug"  # in the name of the workflow that unplugs an integration for an experiment
TEXTS = ("repository", "outcome", "why", "head", "merge", "pr")
WHY = 300


def name_of(whole_id: str, tier: int) -> str:
    return f"Version updates {whole_id}, tier {tier}"


class Updates:
    """The updates of `wholes`' waves (WholeWaves)."""

    def __init__(self, wholes: Any):
        self.wholes = wholes

    @property
    def github(self) -> Any:
        return self.wholes.waves.github

    @staticmethod
    def going(whole: Any) -> dict[str, Any] | None:
        """The update under way, if there is one."""
        return next((u for u in whole.updates if u["state"] == "going"), None)

    # --- The start ---------------------------------------------------------------------------------

    def begin(self, whole: Any) -> None:
        """The update before the next tier started, unless there is nothing to update or it was decided
        already: a tier's `look` job asks more than once. While the tier before isn't done nothing is
        decided: its own jobs may ask too. Called with the lock held."""
        tier = len(whole.tiers) + 1
        if not whole.processes or tier == 1 or self.wholes.over(whole) or any(u["tier"] == tier for u in whole.updates):
            return
        last = self.wholes.waves.waves.get(whole.tiers[-1])
        if last is not None and last.state != "done":
            return
        versions = self.wholes.released(whole)
        due = [r for r, outcome, _ in self.wholes.outcomes(whole) if outcome == "waiting" and r.needs and not r.update
               and set(r.needs) <= versions.keys() and r.repository not in (ENGINE, CONTROLPLANE)]
        due = [r for r in due if r.repository.partition("/")[2] != INTEGRATIONS or not self._unplugged(r.repository)]
        process = whole.processes[0]
        update = {"tier": tier, "process": process["name"], "state": "going" if due else "none", "run": "",
                  "at": iso_of(self.wholes.clock()), "why": "", "versions": versions, "asked": [r.repository for r in due]}
        whole.updates.append(update)
        if not due:
            return  # the tier's own record has it
        try:
            self.wholes.journal(whole)
        except Refused:
            whole.updates.pop()
            raise
        inputs = {"wave": whole.id, "tier": str(tier), "versions": json.dumps(versions, sort_keys=True),
                  "updates": json.dumps([{"repository": r.repository, "sha": r.at} for r in due])}
        update["run"], why = self.wholes.dispatch(whole.repository, _file(process), inputs)
        if why:
            self._give_up(whole, update, why)
        elif update["run"]:
            self._keep(whole)

    def _unplugged(self, repository: str) -> bool:
        """Whether an experiment runs there that a merge would disturb, or nobody can tell."""
        try:
            return any(UNPLUG in str(run["path"]) for status in UNDER_WAY for run in
                       (self.github.get(f"/repos/{repository}/actions/runs?status={status}&per_page=100") or {})["workflow_runs"])
        except (Refused, KeyError, TypeError):
            return True

    # --- Each look ---------------------------------------------------------------------------------

    def look(self, whole: Any, over: str = "") -> None:
        """The update under way followed: its run found, its time watched, and its run's end taken as no
        answer. Of a wave that is over it is stopped, since nobody checks what it merges any more."""
        update = self.going(whole)
        if update is None:
            return
        passed = self.wholes.clock() - epoch(update["at"])
        over = over or self.wholes.over(whole)
        if not update["run"] and not self._find(whole, update):
            if passed > self.wholes.lost:
                self._give_up(whole, update, "no run of it was found on GitHub")
            return
        if over or passed > UPDATE_SECONDS:
            self._give_up(whole, update, f"the wave takes no more: {over}" if over else "it took too long")
            self._cancel(whole, update)
            return
        run = self.github.get(f"/repos/{whole.repository}/actions/runs/{quote(update['run'])}")
        if not isinstance(run, dict) or run.get("status") == "completed":
            self._give_up(whole, update, f"its run on GitHub ended without an answer: {(run or {}).get('conclusion') or 'gone'}")

    def _find(self, whole: Any, update: dict[str, Any]) -> bool:
        process = next(p for p in whole.processes if p["name"] == update["process"])
        update["run"] = self.wholes.named(whole.repository, _file(process), name_of(whole.id, update["tier"]))
        if update["run"]:
            self._keep(whole)
        return bool(update["run"])

    def _give_up(self, whole: Any, update: dict[str, Any], why: str) -> None:
        update["state"], update["why"] = "given-up", why
        for row in whole.rows:
            if row.repository in update["asked"]:
                row.update = {"tier": update["tier"], "outcome": "late", "why": why}
        self._keep(whole)

    def _cancel(self, whole: Any, update: dict[str, Any]) -> None:
        """Its run stopped, so that it closes the pull requests it left open."""
        try:
            self.github.call("POST", f"/repos/{whole.repository}/actions/runs/{quote(update['run'])}/cancel",
                             minted(self.wholes.dispatch_token, whole.repository.split("/", 1)[1]), None, "dispatch")
        except Refused:
            self.wholes.log(f"convergence: whole wave {whole.id}: the run of its update could not be cancelled")

    def _keep(self, whole: Any) -> None:
        """What happened, kept whether or not the journal takes it."""
        try:
            self.wholes.journal(whole)
        except Refused:
            self.wholes.log(f"convergence: whole wave {whole.id}: its update was not journaled")

    # --- The answer --------------------------------------------------------------------------------

    def report(self, id_: str, requester: Requester, body: Any) -> None:
        """What the run did of each package, taken once. An answer nobody waits for any more changes nothing."""
        whole = self.wholes.wholes.get(id_)
        update, process = self._of_run(whole, requester)
        said = _said(body, update)
        with self.wholes.lock:
            if update["state"] != "going" or self.wholes.over(whole):
                return
            rows = [r for r in whole.rows if r.repository in update["asked"]]
        check = checker(self.github, process, update["versions"], whole.names)
        became = []  # GitHub is asked without the lock; one that doesn't answer is a 503, and the run asks again
        for row in rows:
            one = said.get(row.repository, {"outcome": "late", "why": "its run said nothing of it"})
            kept = {"tier": update["tier"], "outcome": one["outcome"], "why": one["why"][:WHY]}
            if one["outcome"] == "merged":
                try:
                    change = check().accepted(row.repository, row.at, one["head"], one["merge"], one["pr"])
                    kept |= {"pr": one["pr"], "moved": change.moved, "outside": change.outside, "waived": change.waived,
                             "no_wheel": one["no_wheel"]}
                except Refused:
                    raise
                except Exception as e:  # noqa: BLE001 - a file of a shape nobody thought of costs this package its place alone
                    if not isinstance(e, Unfit):
                        self.wholes.log(f"convergence: whole wave {whole.id}: {row.repository}: {type(e).__name__}: {e}")
                    kept |= {"outcome": "refused", "pr": one["pr"],
                             "why": str(e)[:WHY] if isinstance(e, Unfit) else "a changed file can't be understood"}
            became.append((row, kept, one.get("merge", "")))
        with self.wholes.lock:
            if update["state"] != "going":
                return
            before = [(r, r.now, r.outcome, r.why) for r in rows]
            for row, kept, merge in became:
                row.update = kept
                if kept["outcome"] == "merged":
                    row.now, row.why = merge, ""  # what it waited for is out
                elif kept["outcome"] in ("red", "refused"):
                    row.outcome = "left-out"
                    row.why = (f"its checks fail with the new versions: {kept['why']}" if kept["outcome"] == "red"
                               else f"its version update is not taken: {kept['why']}")[:WHY]
            update["state"] = "done"
            try:
                self.wholes.journal(whole)
            except Refused:
                update["state"] = "going"
                for row, now, outcome, why in before:
                    row.now, row.outcome, row.why, row.update = now, outcome, why, {}
                raise

    def _of_run(self, whole: Any, requester: Requester) -> tuple[dict[str, Any], dict[str, Any]]:
        """The update this job is of, with its process as it was approved: the run the engine started, on
        its first attempt, in the workflows the process names."""
        with self.wholes.lock:
            if whole is not None and (update := self.going(whole)) is not None and not update["run"]:
                self._find(whole, update)
        update = next((u for u in whole.updates if u["run"] and u["run"] == requester.run_id), None) if whole is not None else None
        if whole is None or update is None or requester.repository != whole.repository or requester.ref != MAIN:
            raise Refused(403, "not-your-update")
        process = next(p for p in whole.processes if p["name"] == update["process"])
        repository, _, path = process["calls"].partition("/.github/")
        Workflows(self.github, repository).check(requester, f".github/{path}", EVENTS)
        if requester.workflow_ref != f"{process['workflow']}@{MAIN}" or requester.environment:
            raise Refused(403, "not-your-update")
        if requester.run_attempt != "1":
            raise Refused(409, "start-a-fresh-run")
        return update, process


def _file(process: dict[str, Any]) -> str:
    return str(process["workflow"]).rpartition("/")[2]


def _said(body: Any, update: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """The answer by repository, once it is one for this update."""
    bad = Refused(400, "not-an-update")
    if not isinstance(body, dict) or body.get("tier") != update["tier"] or not isinstance(body.get("updates"), list):
        raise bad
    said: dict[str, dict[str, Any]] = {}
    for one in body["updates"]:
        if not isinstance(one, dict) or not all(isinstance(one.get(k), str) for k in TEXTS) or one["outcome"] not in OUTCOMES \
                or not REPOSITORY.fullmatch(one["repository"]) or one["repository"] in said:
            raise bad
        if one["repository"] not in update["asked"]:
            raise Refused(403, "not-asked-for")
        no_wheel = one.get("no_wheel")
        said[one["repository"]] = {**{k: one[k] for k in TEXTS}, "no_wheel": [str(n)[:200] for n in no_wheel[:20]]
                                   if isinstance(no_wheel, list) else []}
    return said
