"""The GitHub App's installation tokens: one that may only read, for the rounds; one with
the write permissions the needs use, for a person's Fulfil alone; and one for an access
proposal, which may push a branch and open a pull request in one repository and nothing else;
one for a commit status on one repository (the nightly upgrade check's); one for a fleet run's
workflow_dispatch on one repository; one for an audit
report's commit on one repository; one for a release's tag on one repository (the release App's,
release_tokens.py); and, for a release's checks, one that reads a run's
approvals on one repository and one that reads team memberships.

GitHub mints an installation token limited to the permissions the request names, so
the rounds' token cannot write even though the App may: a walk run by a round could
never dispatch a workflow or set a secret, whatever it was asked. Each token is
reused until well before it expires; the write token is minted for each Fulfil.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from typing import Any

PLUGIN = "github.app-token"
API = "https://api.github.com"
# What a check reads: the repositories, their Actions runs, secrets' and variables' names,
# environments, deployments (auth.access reads its last apply from one), and pull requests (the
# access page lists release-state's open proposals). Never any write.
READ = {"contents": "read", "metadata": "read", "actions": "read", "secrets": "read",
        "actions_variables": "read", "environments": "read", "deployments": "read", "pull_requests": "read"}
# What a person's Fulfil may do (github-app.json's permissions before proposals): named, so the
# App's contents and pull-request write, there for proposals, never reach a walk.
WRITE = {"contents": "read", "metadata": "read", "actions": "write", "secrets": "write",
         "actions_variables": "write", "environments": "write", "deployments": "write"}
# What an access proposal does: one commit on a new branch, and its pull request. Minted for
# that proposal and that repository (release-state) alone, and not kept.
PROPOSE = {"contents": "write", "pull_requests": "write"}
# What the nightly upgrade check's commit status needs (upgrades.py): minted for one status on one
# repository, used by the engine's own call, never given to a Job, and not kept.
STATUS = {"statuses": "write"}
# What an audit commit needs (audits.py): one file written to a labelled pull request's branch.
# Minted for that commit and that repository alone, never given to a Job, and not kept.
AUDIT = {"contents": "write"}
# What a release's tag needs (release_tokens.py): minted with the release App's own key, for the
# release job of that repository alone, which is given it.
RELEASE = {"contents": "write"}
# What a release's checks read (releases.py): a run's approvals, on that one repository; and the
# release squad's membership, in the organization. Each minted for that release, never given to a
# Job, and not kept.
APPROVALS = {"actions": "read"}
# What a fleet run's start needs (fleetruns.py): one workflow_dispatch on one repository. Minted
# for that dispatch and that repository alone, never given to a Job, and not kept.
DISPATCH = {"actions": "write"}
MEMBERS = {"members": "read"}
CORPUS = {"contents": "read"}
CORPUS_REPOSITORY = "publet-corpus"  # the parent corpus a release Job builds against
REUSE_SECONDS = 45 * 60


def token_reason(error: Exception) -> str:
    """Why something the engine was to start could not, for the page it is said on: GitHub's own answer
    where it gave no token; of any other error only its kind, as its text may hold more than a page should."""
    if getattr(error, "plugin", "") != PLUGIN:
        return type(error).__name__
    detail = str(getattr(error, "detail", ""))
    said = f"GitHub gave the engine no token for it: {detail}"
    # A 401 is the App's key or the clock, and no answer, a 5xx or a 429 is GitHub's: neither is about permissions.
    if detail.startswith(("HTTP 403", "HTTP 422")):
        said += ". The App's permissions on GitHub may be fewer than github-app.json's"
    return said


def answer(response: Any) -> str:
    """GitHub's refusal of a token: the status, and its message where it gave one."""
    try:
        said = " ".join(str(response.json().get("message") or "").split()).rstrip(".")
    except (ValueError, AttributeError):
        said = ""
    return f"HTTP {response.status}" + (f", {said[:150]}" if said else "")


class Tokens:
    def __init__(self, caller: Any, app_id: str, private_key: str, installation_id: str,
                 sign: Callable[[str, str, int], str] | None = None, clock: Callable[[], float] = time.time):
        if sign is None:  # pragma: no cover - the pod's: cryptography signs the App's JWT
            from integrations.clients.github_app_token import signed_jwt as sign
        self.caller, self.app_id, self.key, self.installation = caller, app_id, private_key, installation_id
        self.sign, self.clock = sign, clock
        self._read: tuple[str, float] = ("", 0.0)
        self._lock = threading.Lock()

    def _mint(self, permissions: dict[str, str], repositories: list[str] | None = None) -> str:
        return self._minted(permissions, repositories)["token"]

    def _minted(self, permissions: dict[str, str], repositories: list[str] | None = None) -> dict[str, Any]:
        from integrations.calls import Refused, Request
        body = json.dumps({"permissions": permissions, **({"repositories": repositories} if repositories else {})}).encode()
        response = self.caller.call(PLUGIN, "mint-in-app", Request(
            "POST", f"{API}/app/installations/{self.installation}/access_tokens",
            {"Authorization": f"Bearer {self.sign(self.app_id, self.key, int(self.clock()))}",
             "Accept": "application/vnd.github+json", "Content-Type": "application/json"},
            body))
        if not response.ok:
            raise Refused(PLUGIN, "mint-in-app", answer(response))
        return response.json()

    def read(self) -> str:
        """The rounds' token: the read permissions alone, reused until well before it expires."""
        with self._lock:
            token, until = self._read
            if self.clock() < until:
                return token
            self._read = (self._mint(READ), self.clock() + REUSE_SECONDS)
            return self._read[0]

    def write(self) -> str:
        """A Fulfil's token: the write permissions its needs use (WRITE), minted for that Fulfil."""
        return self._mint(WRITE)

    def status(self, repository: str) -> str:
        """A commit status's token: statuses write on that repository (its name) alone."""
        return self._mint(STATUS, [repository])

    def propose(self, repository: str) -> str:
        """An access proposal's token: contents and pull requests, on that repository (its name)
        alone, minted for that proposal."""
        return self._mint(PROPOSE, [repository])

    def audit(self, repository: str) -> str:
        """An audit commit's token: contents write on that repository (its name) alone, minted
        for that commit."""
        return self._mint(AUDIT, [repository])

    def release(self, repository: str) -> dict[str, str]:
        """A release tag's token, and when it ends: contents write on that repository (its name) alone."""
        minted = self._minted(RELEASE, [repository])
        return {"token": minted["token"], "expires_at": minted["expires_at"]}

    def dispatch(self, repository: str) -> str:
        """A fleet run's token: actions write on that repository (its name) alone, minted for one
        workflow_dispatch."""
        return self._mint(DISPATCH, [repository])

    def approvals(self, repository: str) -> str:
        """A release's token for its run's approvals: actions read on that repository alone."""
        return self._mint(APPROVALS, [repository])

    def corpus(self) -> str:
        """A release cut Job's token for the parent corpus: contents read on publet-corpus alone."""
        return self._mint(CORPUS, [CORPUS_REPOSITORY])

    def members(self) -> str:
        """A release's token for the squad's membership: members read alone."""
        return self._mint(MEMBERS)
