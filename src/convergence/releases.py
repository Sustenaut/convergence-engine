"""Releases: a package release a squad member approved in GitHub, which the engine verifies.

    POST /releases       Authorization: Bearer <a GitHub run's OIDC token>
                         {"package": P, "plan_sha256": HEX}
    GET /releases/ID     the release, for the run that asked

When a pull request labelled `release-<package>` merges, pubrules' release workflow checks
the release (`pubrel ready`) and waits, in its job with `environment: release-<package>`,
until a member of the team `package-release-squad` approves it in GitHub
(label-release-design.md). That job then asks the engine. The engine verifies, fail
closed:

- **The run.** A job of pubrules' `.github/workflows/release.yml` at a release tag on its
  main (workflows.py), run for a push to main or a `workflow_dispatch` on main, whose
  token's `environment` is `release-<package>` and `sub` is
  `repo:OWNER/NAME:environment:release-<package>`.
- **The attempt.** `run_attempt` is 1. GitHub's list of a run's approvals names no attempt
  and no time, so a re-run's approval cannot be told from its first attempt's: a release
  is asked again by a fresh run (a `workflow_dispatch` of the release workflow on the same
  commit), never a re-run.
- **The approver.** GitHub's approvals of the run (`GET .../actions/runs/ID/approvals`,
  with a token minted for that repository with actions read alone): the entries that
  name `release-<package>` hold no rejection and exactly one approval, whose user is the
  approver.
- **The squad.** The approver is an active member of the team `package-release-squad`
  of the repository's owner now (a token minted with members read alone).

A verified release names its approver, the commit approved (the run's `sha`), the plan's
SHA-256 (from the body: what `pubrel ready` printed, which `pubrel prepare
--approved-plan` checks again on main, so it can only narrow what is cut), and the KMS
key the release will be signed with, `release-<package>-<login>`. This engine cuts
nothing yet: a verified release ends `verified`, and says so; the cut Job and its
signatures come next (engine-release-kind.md, PR C). A refused one ends `refused`, with
its reason. A second request of the same run answers the first, except after GitHub did
not answer (`unavailable`, a 503): the run may ask again.

Every release that gets past the run check is journaled on storage's head
`convergence.releases`, before it counts: one the journal refuses is not taken. An answer
names the approver by their GitHub login (public on the run's page) and never anyone's
email.
"""

from __future__ import annotations

import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from .callers import MAIN, Refused, Requester
from .workflows import GitHubReads, Workflows, minted

HEAD = "convergence.releases"
SCHEMA = "convergence-release/1"
WORKFLOW = ".github/workflows/release.yml"
EVENTS = ("push", "workflow_dispatch")
SQUAD = "package-release-squad"
PACKAGE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
HEX64 = re.compile(r"[0-9a-f]{64}")
LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?")
KEY_RING = "release-keys"
KEEP = 200  # the releases kept in memory, newest last
VERIFIED = "this engine verifies releases and cuts none yet: release it from a laptop with `pubrel prepare`"


def key_name(package: str, login: str) -> str:
    """The KMS key a release of `package` approved by `login` is signed with (shared-infra's
    infra/release-keys.json makes it)."""
    return f"release-{package}-{login.lower()}"


@dataclass
class Release:
    """One release asked for, and what the engine found."""
    id: str
    requester: Requester
    package: str
    plan_sha256: str
    at: float
    state: str = "verifying"
    approver: str = ""
    reason: str = ""
    changes: list[dict[str, Any]] = field(default_factory=list)
    token_sha256: str = ""  # the cut Job's token, as its SHA-256 (signing.py)
    signatures: list[dict[str, str]] = field(default_factory=list)
    cut_sha: str = ""

    @property
    def approval_url(self) -> str:
        """The run's page, where its approval shows: what `pubrel prepare --approval` records."""
        return f"https://github.com/{self.requester.repository}/actions/runs/{self.requester.run_id}"

    @property
    def key(self) -> str:
        return key_name(self.package, self.approver) if self.approver else ""

    def record(self) -> dict[str, Any]:
        return {"id": self.id, "requester": self.requester.record(), "repository": self.requester.repository,
                "package": self.package, "plan_sha256": self.plan_sha256, "approved_sha": self.requester.sha,
                "run_id": self.requester.run_id, "run_attempt": self.requester.run_attempt, "state": self.state,
                "approver": self.approver, "key_ring": KEY_RING, "key": self.key, "reason": self.reason,
                "approval": self.approval_url, "signatures": self.signatures, "cut_sha": self.cut_sha,
                "changes": self.changes}

    def answer(self) -> dict[str, Any]:
        """What the run is told: the release, its approver's login, and why it ended."""
        return {"id": self.id, "state": self.state, "repository": self.requester.repository,
                "package": self.package, "plan_sha256": self.plan_sha256, "approved_sha": self.requester.sha,
                "approver": self.approver, "key": self.key,
                **({"reason": self.reason} if self.reason else {}),
                **({"note": VERIFIED} if self.state == "verified" else {})}


class Releases:
    """Verifies the releases pubrules' release workflow asks for."""

    def __init__(self, workflows: Workflows, github: GitHubReads, actions_token: Callable[[str], str],
                 members_token: Callable[[], str], ledger: Any, clock: Callable[[], float] = time.time,
                 log: Callable[[str], None] = print):
        self.workflows, self.github, self.ledger = workflows, github, ledger
        self.actions_token, self.members_token = actions_token, members_token
        self.clock, self.log = clock, log
        self.releases: dict[str, Release] = {}
        self._lock = threading.Lock()

    def ask(self, requester: Requester, body: Any) -> Release:
        """A release verified, or refused; a Refused before the run counts stores nothing."""
        self.workflows.check(requester, WORKFLOW, EVENTS)
        if not isinstance(body, dict):
            raise Refused(400, "not-a-release")
        package, plan = body.get("package"), body.get("plan_sha256")
        if not isinstance(package, str) or not PACKAGE.fullmatch(package):
            raise Refused(400, "bad-package")
        if not isinstance(plan, str) or not HEX64.fullmatch(plan):
            raise Refused(400, "bad-plan-sha256")
        environment = f"release-{package}"
        if requester.ref != MAIN:
            raise Refused(403, "not-main")
        if requester.environment != environment \
                or requester.sub != f"repo:{requester.repository}:environment:{environment}":
            raise Refused(403, "not-this-environment")
        with self._lock:
            for earlier in self.releases.values():
                if earlier.requester.same(requester) and earlier.package == package:
                    return earlier
            release = Release(f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(self.clock()))}-{secrets.token_hex(4)}",
                              requester, package, plan, self.clock())
            self._move(release, "verifying")
            self.releases[release.id] = release
            while len(self.releases) > KEEP:
                self.releases.pop(next(iter(self.releases)))
        try:
            release.approver = self._verify(release)
        except Refused as e:
            release.reason = e.reason
            if e.status == 503:  # GitHub did not answer: the run may ask again
                with self._lock:
                    self.releases.pop(release.id, None)
                self._settle(release, "unavailable")
                raise
            self._settle(release, "refused")
            return release
        self._settle(release, "verified")
        return release

    def get(self, id_: str) -> Release | None:
        return self.releases.get(id_)

    def begin_cut(self, release: Release) -> str:
        """A verified release, now being cut: the token its Job signs and reports with, which
        the engine keeps only as a SHA-256. A Refused if it is not verified or not journaled."""
        from .signing import token_hash
        with self._lock:
            if release.state != "verified":
                raise Refused(409, "not-verified")
            token = secrets.token_urlsafe(32)
            try:
                self._move(release, "cutting")
            except Refused:
                release.state = "verified"
                release.changes.pop()
                raise
            release.token_sha256 = token_hash(token)
        return token

    def by_token(self, id_: str, token: str) -> Release:
        """The release whose cut Job holds `token`; anyone else is refused alike."""
        import hmac

        from .signing import token_hash
        found = self.releases.get(id_)
        if found is None or not found.token_sha256 or not hmac.compare_digest(found.token_sha256, token_hash(token)):
            raise Refused(403, "not-this-releases-job")
        return found

    def note(self, release: Release, change: dict[str, Any]) -> None:
        """A change journaled on the release before it counts; a journal that refuses is a 503."""
        with self._lock:
            release.changes.append({**change, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.clock()))})
            try:
                self._journal(release)
            except Refused:
                release.changes.pop()
                raise

    def _verify(self, release: Release) -> str:
        """The approver's login, once every check holds; a Refused says which did not."""
        run = release.requester
        if run.run_attempt != "1":
            raise Refused(409, "start-a-fresh-run")
        environment = f"release-{release.package}"
        listed = self.github.get(f"/repos/{run.repository}/actions/runs/{quote(run.run_id)}/approvals",
                                 minted(self.actions_token, run.repository.split("/", 1)[1]))
        entries = [e for e in listed or [] if isinstance(e, dict)
                   and any(isinstance(env, dict) and env.get("name") == environment for env in e.get("environments") or [])]
        if any(e.get("state") == "rejected" for e in entries):
            raise Refused(403, "rejected")
        approved = [e for e in entries if e.get("state") == "approved"]
        if len(approved) != 1:
            raise Refused(409, "not-one-approval")
        login = str((approved[0].get("user") or {}).get("login", ""))
        if not LOGIN.fullmatch(login):
            raise Refused(409, "not-one-approval")
        owner = run.repository.split("/", 1)[0]
        membership = self.github.get(f"/orgs/{quote(owner)}/teams/{SQUAD}/memberships/{quote(login)}",
                                     minted(self.members_token))
        if not isinstance(membership, dict) or membership.get("state") != "active":
            release.approver = login  # journaled as who approved, refused all the same
            raise Refused(403, "not-in-squad")
        return login

    def _settle(self, release: Release, state: str) -> None:
        try:
            self._move(release, state)
        except Refused:  # the outcome stands; the log keeps it
            self.log(f"convergence: release {release.id}: its outcome ({state}) was not journaled")
            release.state = state
        self.log(f"convergence: release {release.id} ({release.requester.repository} {release.package}): "
                 f"{state}{f' ({release.reason})' if release.reason else ''}")

    def _move(self, release: Release, state: str) -> None:
        release.state = state
        release.changes.append({"state": state, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.clock()))})
        self._journal(release)

    def _journal(self, release: Release) -> None:
        from .approvals import JournalRefused
        try:
            self.ledger.append({"schema": SCHEMA, **release.record()})
        except JournalRefused:
            raise Refused(503, "journal-refused") from None
