"""Audit commits: a release's quality audit report, committed to its labelled pull request.

    POST /audit-commits   Authorization: Bearer <a GitHub run's OIDC token>
    {"pr": N, "head_sha": SHA, "path": "audit/<package>-<version>.md",
     "content_sha256": HEX, "content": TEXT}

When a pull request carries the label `release-<package>`, pubrules' audit workflow runs
`pubrules audit prepare` on its head and asks the engine to commit the report there
(ci-audits/design.md, step 2). It cannot push it itself: a push with the job's
GITHUB_TOKEN starts no CI, so the checks main's ruleset requires would never run on it.
The engine commits it with its App, as one commit that touches that file alone, when:

- the run is a job of pubrules' `.github/workflows/audit.yml` at a release tag on its main,
  run for `pull_request` (workflows.py);
- its token names this pull request: `sub` is `repo:OWNER/NAME:pull_request`, `ref` is
  `refs/pull/N/merge` and `repository` is the pull request's;
- the body is sound: `content_sha256` is the sha256 of `content`, `path` is
  `audit/<package>-<version>.md`, and the content is at most 256 KB;
- the report says it audited `head_sha` (its front matter's `commit:`), so an older head's
  report never lands on a newer head when a push races the job;
- the pull request is open, from a branch of the same repository, still has `head_sha` as
  its head, and still carries `release-<package>`.

It is idempotent: when the file on the branch already holds these bytes, nothing is
committed. The engine's own push starts the audit workflow again (`synchronize`), whose
report then equals the committed one, so it asks for nothing. The commit is made through
the contents API with the file's current blob sha (none for a new file), with an
installation token minted for this one repository with contents write alone; a branch
that moved meanwhile answers 409 and nothing is committed.

Every request that gets past the workflow check is journaled on storage's head
`convergence.audit-commits`: the run, the pull request, the path, the content's sha256 and
the outcome (committing, then committed; unchanged; or the refusal's reason). The
`committing` event is appended before the commit is made, so a commit the journal refuses
is not made.
"""

from __future__ import annotations

import base64
import hashlib
import re
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from .callers import Refused, Requester
from .workflows import SHA, GitHubReads, Workflows, minted

HEAD = "convergence.audit-commits"
SCHEMA = "convergence-audit-commit/1"
WORKFLOW = ".github/workflows/audit.yml"
EVENTS = ("pull_request",)
MAX_BYTES = 256 * 1024
BODY_BYTES = MAX_BYTES * 2  # the JSON body: the report, escaped, and the rest
PATH = re.compile(r"audit/(?P<package>[a-z0-9][a-z0-9-]*)-(?P<version>\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?)\.md")
LABEL = "release-"
FRONT = re.compile(r"\A---\n(?P<front>.*?)\n---\n", re.S)


def audited_commit(content: str) -> str:
    """The commit a report says it audited: its front matter's `commit:`, or ''."""
    front = FRONT.match(content)
    if not front:
        return ""
    for line in front.group("front").splitlines():
        name, _, value = line.partition(":")
        if name.strip() == "commit":
            return value.strip()
    return ""


class AuditCommits:
    """Commits a labelled pull request's audit report, as its audit workflow's run asks."""

    def __init__(self, workflows: Workflows, github: GitHubReads, token: Callable[[str], str], ledger: Any,
                 clock: Callable[[], float] = time.time, log: Callable[[str], None] = print):
        self.workflows, self.github, self.token, self.ledger = workflows, github, token, ledger
        self.clock, self.log = clock, log

    def start(self) -> None:
        """Where the journal ends, so the first event after a restart follows it."""
        self.ledger.load()

    def commit(self, requester: Requester, body: Any) -> dict[str, Any]:
        """The outcome, as the run's answer: {"state": "committed", "commit": SHA} or
        {"state": "unchanged"}; a Refused says why not, and is journaled once the run counts."""
        self.workflows.check(requester, WORKFLOW, EVENTS)
        record: dict[str, Any] = {"run": requester.record()}
        try:
            asked = self._asked(requester, body, record)
            outcome = self._commit(requester, asked, lambda: self._journal({**record, "outcome": "committing"}))
        except Refused as e:
            if e.reason != "journal-refused":
                self._journal({**record, "outcome": "refused", "reason": e.reason})
            raise
        try:
            self._journal({**record, "outcome": outcome["state"], **({"commit": outcome["commit"]}
                                                                    if "commit" in outcome else {})})
        except Refused:  # the commit is made: the run's answer says so, and the log keeps it
            self.log(f"convergence: audit commit {requester.repository}#{record['pr']}: its outcome was not journaled")
        self.log(f"convergence: audit commit {requester.repository}#{record['pr']} {record['path']}: {outcome['state']}")
        return outcome

    def _journal(self, event: dict[str, Any]) -> None:
        from .approvals import JournalRefused
        try:
            self.ledger.append({"schema": SCHEMA, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.clock())),
                                **event})
        except JournalRefused:
            raise Refused(503, "journal-refused") from None

    def _asked(self, requester: Requester, body: Any, record: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(body, dict):
            raise Refused(400, "not-an-audit-commit")
        pr, head, path, content, digest = (body.get(k) for k in ("pr", "head_sha", "path", "content",
                                                                  "content_sha256"))
        if not isinstance(pr, int) or isinstance(pr, bool) or pr < 1:
            raise Refused(400, "bad-pr")
        record["pr"] = pr
        if not isinstance(head, str) or not SHA.fullmatch(head):
            raise Refused(400, "bad-head-sha")
        record["head_sha"] = head
        match = PATH.fullmatch(path) if isinstance(path, str) else None
        if not match:
            raise Refused(400, "bad-path")
        record["path"] = path
        if not isinstance(content, str) or not isinstance(digest, str):
            raise Refused(400, "no-content")
        data = content.encode("utf-8")
        if len(data) > MAX_BYTES:
            raise Refused(413, "too-large")
        if hashlib.sha256(data).hexdigest() != digest:
            raise Refused(400, "content-sha256-differs")
        record["content_sha256"] = digest
        if not requester.sub_is("pull_request") \
                or requester.ref != f"refs/pull/{pr}/merge":
            raise Refused(403, "not-this-pr")
        if audited_commit(content) != head:
            raise Refused(409, "report-of-another-commit")
        return {"pr": pr, "head": head, "path": path, "package": match.group("package"), "data": data,
                "version": match.group("version")}

    def _commit(self, requester: Requester, asked: dict[str, Any], before: Callable[[], None]) -> dict[str, Any]:
        repository = requester.repository
        pull = self.github.get(f"/repos/{repository}/pulls/{asked['pr']}")
        if not isinstance(pull, dict):
            raise Refused(404, "no-such-pr")
        head = pull.get("head") or {}
        if pull.get("state") != "open":
            raise Refused(409, "pr-closed")
        if (head.get("repo") or {}).get("full_name") != repository:
            raise Refused(403, "pr-from-a-fork")
        if head.get("sha") != asked["head"]:
            raise Refused(409, "head-moved")
        labels = {str(label.get("name", "")) for label in pull.get("labels") or [] if isinstance(label, dict)}
        if f"{LABEL}{asked['package']}" not in labels:
            raise Refused(409, "not-labelled")
        branch = str(head.get("ref", ""))
        token = minted(self.token, repository.split("/", 1)[1])
        where = f"/repos/{repository}/contents/{quote(asked['path'])}"
        current = self.github.get(f"{where}?ref={quote(branch, safe='')}", token)
        blob = None
        if isinstance(current, dict):
            blob = current.get("sha")
            held = base64.b64decode(str(current.get("content", "")))
            if held == asked["data"]:
                return {"state": "unchanged"}
        put = {"message": f"audit: {asked['package']} {asked['version']} report of {asked['head'][:12]}\n\n"
                          f"Committed by the convergence engine for {requester.run_url or requester.name}.",
               "content": base64.b64encode(asked["data"]).decode(), "branch": branch,
               **({"sha": blob} if blob else {})}
        before()  # journaled before it is made: a commit the journal refuses is not made
        status, made = self.github.call("PUT", where, token, put, operation="open-pr")
        if status == 409:
            raise Refused(409, "branch-moved")
        if status not in (200, 201) or not isinstance(made, dict):
            raise Refused(502, "commit-refused")
        return {"state": "committed", "commit": str((made.get("commit") or {}).get("sha", ""))}
