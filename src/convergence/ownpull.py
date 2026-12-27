"""The pull requests on a state repository that the engine opens for a person and merges itself:
an access change's (changes.py) and a settings change's (settings_changes.py). The person saw the
exact change and confirmed it, so what is left to check is that this and nothing else is merged.

`step` looks at one once and takes it one step on: it brings the branch up to date when main has
moved, closes one that can't be merged, and merges, as a merge commit and at the head it read, once

- the checks main's rules require have passed, as GitHub's mergeable_state says, and none failed;
- each check in `must` was seen to have passed on that head, and no run of it to have failed, whatever GitHub says of its rules;
- it changes state.json alone, and `differs` finds nothing wrong between it and main's.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from typing import Any, NamedTuple
from urllib.parse import quote

from .proposals import FILE

BAD = ("failure", "cancelled", "timed_out", "action_required", "startup_failure", "stale")
Differs = Callable[[dict[str, Any], dict[str, Any]], str]  # state.json at the head and at main: what is wrong, or ""


class Went(NamedTuple):
    """`merged`, `closed` (by a person, or as asked) or `failed` (closed here, and why); "" while it goes on."""
    state: str = ""
    said: str = ""
    sha: str = ""  # the merge commit


class OwnPulls:
    def __init__(self, github: Any):
        self.github = github  # proposals.GitHub

    def _read(self, path: str) -> Any:
        return self.github.call(self.github.read_token(), "GET", path)

    def _write(self, repository: str) -> str:
        return self.github.propose_token(repository.split("/", 1)[1])

    def step(self, repository: str, pull: dict[str, Any], differs: Differs, *, cancel: bool = False,
             must: tuple[str, ...] = ()) -> Went:
        at = f"/repos/{repository}/pulls/{pull['number']}"
        found = self._read(at)
        if found is None:
            return Went("failed", "GitHub shows no such pull request")
        if found.get("merged"):
            return Went("merged", "", str(found.get("merge_commit_sha") or ""))
        if found.get("state") == "closed":
            return Went("closed")
        if cancel:
            self.close(repository, pull)
            return Went()  # the next look reads back what GitHub did
        head = str((found.get("head") or {}).get("sha") or "")
        runs = (self._read(f"/repos/{repository}/commits/{head}/check-runs?per_page=100") or {}).get("check_runs") or []
        # Two runs may have one name: any red one fails it.
        ended = {(r.get("name") or "?", r.get("conclusion")) for r in runs if r.get("status") == "completed"}
        required = self._required(repository)
        if failed := sorted({name for name, how in ended if how in BAD and name in required | set(must)}):
            return self._give_up(repository, pull, f"checks failed: {', '.join(failed)}; the pull request was closed")
        state = found.get("mergeable_state")
        if state == "behind":
            self.github.call(self._write(repository), "PUT", f"{at}/update-branch", operation="open-pr",
                             body={"expected_head_sha": head})
            return Went()
        if state == "dirty":
            return self._give_up(repository, pull, "the pull request conflicts with main; it was closed")
        if state not in ("clean", "unstable"):  # unstable: a check main's rules do not require is red
            return Went()  # required checks still running, or GitHub still computing
        if any((name, "success") not in ended for name in must):
            return Went()
        if problem := self._problem(repository, at, head, differs):
            return self._give_up(repository, pull, f"not merged: {problem}; the pull request was closed")
        merged = self.github.call(self._write(repository), "PUT", f"{at}/merge", operation="open-pr",
                                  body={"merge_method": "merge", "sha": head})
        return Went("merged", "", str(merged.get("sha") or "")) if merged and merged.get("merged") else Went()

    def _give_up(self, repository: str, pull: dict[str, Any], said: str) -> Went:
        self.close(repository, pull)
        return Went("failed", said)

    def _required(self, repository: str) -> set[str]:
        """The checks main's rules require: only these fail a change (SonarCloud, say, reports
        too, and its outage must not close a confirmed change). None known when GitHub will not
        say: then GitHub's mergeable_state alone holds the merge back."""
        rules = self._read(f"/repos/{repository}/rules/branches/main") or []
        return {c.get("context") for r in rules if r.get("type") == "required_status_checks"
                for c in (r.get("parameters") or {}).get("required_status_checks") or []}

    def _problem(self, repository: str, at: str, head: str, differs: Differs) -> str:
        names = sorted({str(f.get("filename")) for f in self._read(f"{at}/files?per_page=100") or []})
        if names != [FILE]:
            return f"it changes {', '.join(names) or 'nothing'}, not {FILE} alone"
        return differs(self.state(repository, head)[0], self.state(repository, "main")[0])

    def state(self, repository: str, ref: str) -> tuple[dict[str, Any], str]:
        """state.json at a commit or branch, read from GitHub, and its text."""
        found = self._read(f"/repos/{repository}/contents/{FILE}?ref={quote(ref)}")
        text = base64.b64decode((found or {}).get("content") or "e30=").decode("utf-8")
        return json.loads(text), text

    def close(self, repository: str, pull: dict[str, Any]) -> None:
        token = self._write(repository)
        self.github.call(token, "PATCH", f"/repos/{repository}/pulls/{pull['number']}", operation="open-pr",
                         body={"state": "closed"})
        self.github.call(token, "DELETE", f"/repos/{repository}/git/refs/heads/{quote(pull['branch'], safe='/')}",
                         operation="open-pr")
