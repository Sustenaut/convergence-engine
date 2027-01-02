"""Release tokens: what pubrel's release job pushes a tag with, minted for the one repository it releases.

    POST /release-tokens   Authorization: Bearer <a GitHub run's OIDC token>

A ruleset lets only the App "Sustenaut release" make a release tag. Its key used to be a
secret of every repository that releases, where a job of any branch could read it. The engine
holds the key instead, and gives pubrel's release job an installation token of that App for the
repository that asks: contents write, for an hour, when:

- the run is a job of pubrel's `.github/workflows/release.yml`, at a commit on pubrel's main.
  Callers pin it by its commit, so `job_workflow_ref` ends in the commit `job_workflow_sha`
  names, or in `refs/heads/main` for pubrel's own CI;
- it runs for a push to the repository's main. The `sub` is not looked at: it is another one
  for a job with an environment, and `ref` and `event_name` say the same of both;
- its environment, if it names one, is `release-app`: where pubdeploy, pubrules and pubrel keep
  the App's key for the day the engine is broken;
- GitHub mints the token. Where the App is installed is the list of repositories that release:
  any other is `not-a-release-repository`.

The job still decides what to tag, from the package's signed record (`pubrel tag`). It ends its
token when it is done.

Every ask that gets past the workflow check is journaled on storage's head
`convergence.release-tokens`: the run and the outcome (minting, then minted; or the refusal's
reason). `minting` is appended before the token is minted, so a token the journal refuses is
not minted. The token is never journaled or logged.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from .callers import Refused, Requester
from .workflows import SHA, GitHubReads

HEAD = "convergence.release-tokens"
SCHEMA = "convergence-release-token/1"
PUBREL = "Sustenaut/pubrel"
WORKFLOW = f"{PUBREL}/.github/workflows/release.yml"
ENVIRONMENTS = ("", "release-app")


class ReleaseTokens:
    """Mints the release App's token for the repository whose release job asks.

    `mint` is given the repository's name and answers GitHub's `token` and `expires_at`."""

    def __init__(self, github: GitHubReads, mint: Callable[[str], dict[str, str]], ledger: Any, app_slug: str,
                 clock: Callable[[], float] = time.time, log: Callable[[str], None] = print):
        self.github, self.mint, self.ledger, self.app_slug = github, mint, ledger, app_slug
        self.clock, self.log = clock, log

    def start(self) -> None:
        """Where the journal ends, so the first event after a restart follows it."""
        self.ledger.load()

    def give(self, requester: Requester) -> dict[str, str]:
        """The run's answer: the token, when it ends, and the App it acts as; a Refused says why not."""
        self._check(requester)
        record = {"run": requester.record()}
        self._journal({**record, "outcome": "minting"})
        try:
            minted = self._mint(requester.repository)
        except Refused as e:
            self._told({**record, "outcome": "refused", "reason": e.reason}, requester)
            raise
        self._told({**record, "outcome": "minted", "expires_at": minted["expires_at"]}, requester)
        return {"token": minted["token"], "expires_at": minted["expires_at"], "app_slug": self.app_slug}

    def _check(self, requester: Requester) -> None:
        if requester.kind != "github":
            raise Refused(403, "not-a-run")
        if requester.event_name != "push":
            raise Refused(403, "wrong-event")
        if not requester.on_main:
            raise Refused(403, "not-main")
        if requester.environment not in ENVIRONMENTS:
            raise Refused(403, "wrong-environment")
        # The App is installed in pubrel's organization alone, and its token names a repository without its owner.
        if requester.repository.split("/", 1)[0] != PUBREL.split("/", 1)[0]:
            raise Refused(403, "not-a-release-repository")
        workflow, _, ref = requester.job_workflow_ref.partition("@")
        sha = requester.job_workflow_sha
        if workflow != WORKFLOW or not SHA.fullmatch(sha) or ref not in (sha, "refs/heads/main"):
            raise Refused(403, "not-pubrel-workflow")
        compared = self.github.get(f"/repos/{PUBREL}/compare/main...{sha}")
        if not isinstance(compared, dict) or compared.get("status") not in ("behind", "identical"):
            raise Refused(403, "not-on-pubrel-main")

    def _mint(self, repository: str) -> dict[str, str]:
        try:
            return self.mint(repository.split("/", 1)[1])
        except FileNotFoundError:  # the Secret is not there: this path alone waits for it
            raise Refused(503, "no-release-key") from None
        except Exception as e:  # noqa: BLE001 - integrations' Refused, or the network: no token
            said = str(getattr(e, "detail", ""))
            # GitHub answers 422 for a repository the App is not installed on, and for a permission it lacks.
            if said.startswith("HTTP 422") and "permission" not in said.lower():
                raise Refused(403, "not-a-release-repository") from None
            raise Refused(503, "github-refused") from None

    def _journal(self, event: dict[str, Any]) -> None:
        from .approvals import JournalRefused
        try:
            self.ledger.append({"schema": SCHEMA, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.clock())),
                                **event})
        except JournalRefused:
            raise Refused(503, "journal-refused") from None

    def _told(self, event: dict[str, Any], requester: Requester) -> None:
        """The outcome, journaled and logged. The ask is in the journal already, so a journal that
        refuses this one takes nothing from the run's answer."""
        outcome = event.get("reason") or event["outcome"]
        self.log(f"convergence: release token for {requester.repository}: {outcome} ({requester.run_url})")
        try:
            self._journal(event)
        except Refused:
            self.log(f"convergence: release token for {requester.repository}: its outcome was not journaled")
