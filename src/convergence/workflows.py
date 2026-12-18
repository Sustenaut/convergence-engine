"""Runs of pubrules' own workflows: the one check the kinds that act for a release share.

A label-release request (`release`) and an audit commit (`audit-commit`) may come only
from a job of a workflow pubrules wrote, at one of its release tags: a job a repository
wrote in its own ci.yml could claim the same environment or event, so the repository's
OIDC claims alone prove nothing (label-release-design.md, review change 1). A GitHub
run's token (callers.GitHubOIDC) counts here when:

- `job_workflow_ref` is `Sustenaut/pubrules/<path>@refs/tags/v<version>`, the reusable
  workflow the kind names;
- that tag names the commit `job_workflow_sha` holds, so the run used the tag as it is now;
- that commit is on pubrules' main (GitHub's compare answers `behind` or `identical`), so
  a tag pushed on another branch is not a release of pubrules;
- `event_name` is one of the kind's events.

Each refusal is a `Refused` with its reason's name. pubrules is read with the rounds' read
token; a GitHub that does not answer lets nothing in.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from .callers import Refused, Requester

PUBRULES = "Sustenaut/pubrules"
PLUGIN = "github.edit-pr"
API = "https://api.github.com"
TAG = re.compile(r"v\d+\.\d+\.\d+")
SHA = re.compile(r"[0-9a-f]{40}")


class GitHubReads:
    """GitHub's REST API read with a token, through the integrations library's Caller."""

    def __init__(self, caller: Any, token: Callable[[], str]):
        self.caller, self.token = caller, token

    def call(self, method: str, path: str, token: str | None = None, body: Any = None,
             operation: str = "read") -> tuple[int, Any]:
        """One call: GitHub's status and its JSON (None when empty). Any failure to reach
        GitHub is a 503 "github-unavailable"."""
        from integrations.calls import Request
        headers = {"Authorization": f"Bearer {token or self.token()}", "Accept": "application/vnd.github+json",
                   "X-GitHub-Api-Version": "2022-11-28"}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        try:
            response = self.caller.call(PLUGIN, operation, Request(method, f"{API}{path}", headers, data))
            found = response.json() if response.body.strip() else None
        except Exception:  # noqa: BLE001 - GitHub, or the token's mint, did not answer: nothing is let in
            raise Refused(503, "github-unavailable") from None
        if response.status >= 500 or response.status == 429:
            raise Refused(503, "github-unavailable")
        return response.status, found

    def get(self, path: str, token: str | None = None) -> Any:
        """A GET's JSON, None when GitHub answers 404; a 401 or 403 is "github-refused" (the
        token may not read it), any other failure "github-unavailable"."""
        status, found = self.call("GET", path, token)
        if status == 404:
            return None
        if status in (401, 403):  # the App's token may not read it: a permission to grant, found in the journal
            raise Refused(503, "github-refused")
        if status >= 400:
            raise Refused(503, "github-unavailable")
        return found


def minted(mint: Callable[..., str], *args: str) -> str:
    """An installation token from `mint`; one GitHub will not mint (the App lacks the
    permission, or the mint did not answer) is "github-refused", so nothing is let in and
    the caller may ask again once it is granted."""
    try:
        return mint(*args)
    except Exception:  # noqa: BLE001 - integrations' Refused, or the network: no token, nothing done
        raise Refused(503, "github-refused") from None


class Workflows:
    """Checks that a GitHub run is a job of pubrules' own workflow at a release tag."""

    def __init__(self, github: GitHubReads, pubrules: str = PUBRULES):
        self.github, self.pubrules = github, pubrules

    def check(self, requester: Requester, path: str, events: tuple[str, ...]) -> None:
        """Refuses unless the run is `path` of pubrules, at a release tag on its main, run for
        one of `events`."""
        if requester.kind != "github":
            raise Refused(403, "not-a-run")
        if requester.event_name not in events:
            raise Refused(403, "wrong-event")
        workflow, _, ref = requester.job_workflow_ref.partition("@")
        tag = ref.removeprefix("refs/tags/")
        if workflow != f"{self.pubrules}/{path}" or not ref.startswith("refs/tags/") or not TAG.fullmatch(tag):
            raise Refused(403, "not-pubrules-workflow")
        sha = requester.job_workflow_sha
        if not SHA.fullmatch(sha):
            raise Refused(403, "not-pubrules-workflow")
        names, commit = self._tagged(tag)
        if not commit or sha not in names:
            raise Refused(403, "tag-moved")
        compared = self.github.get(f"/repos/{self.pubrules}/compare/main...{commit}")
        if not isinstance(compared, dict) or compared.get("status") not in ("behind", "identical"):
            raise Refused(403, "not-on-pubrules-main")

    def _tagged(self, tag: str) -> tuple[set[str], str]:
        """What pubrules' tag names now: the ids a run's `job_workflow_sha` may give for it, and
        the commit. For an annotated tag GitHub's runner resolves the workflow to the tag object,
        and the token's `job_workflow_sha` names that object, so both it and the commit it
        points at stand for the tag; the commit is what is compared with main. `({}, "")` if the
        tag names no commit."""
        found = self.github.get(f"/repos/{self.pubrules}/git/ref/tags/{quote(tag)}")
        target = found.get("object") if isinstance(found, dict) else None
        if not isinstance(target, dict):
            return set(), ""
        names = set()
        if target.get("type") == "tag":
            names.add(str(target.get("sha", "")))
            annotated = self.github.get(f"/repos/{self.pubrules}/git/tags/{quote(str(target.get('sha', '')))}")
            target = annotated.get("object") if isinstance(annotated, dict) else None
            if not isinstance(target, dict):
                return set(), ""
        if target.get("type") != "commit" or not SHA.fullmatch(str(target.get("sha", ""))):
            return set(), ""
        commit = str(target["sha"])
        return names | {commit}, commit
