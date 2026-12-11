"""A person's Log on /access: every change of their access, newest first.

- the changes confirmed on the page that named them (changes.py), each with its pull request,
  its Fulfil's run and where it is;
- the commits on release-state's state.json that changed their entry in the access block (one
  page of the latest, proposals.Proposals.touched), each with the first Fulfil of the access
  unit that started after it, which applied it; a commit a change merged is shown with that
  change, not twice;
- their Remove person, Put back and Resend invitation runs (removals.py).
"""

from __future__ import annotations

import calendar
import time
from typing import Any

KINDS = {"access-remove": "Remove person", "access-restore": "Put back", "access-resend": "Resend invitation"}


def _epoch(text: str) -> float:
    """A commit's time (GitHub's ISO 8601); 0 when it has none."""
    return float(calendar.timegm(time.strptime(text[:19], "%Y-%m-%dT%H:%M:%S"))) if text else 0.0


def _iso(moment: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(moment))


def log(address: str, repository: str, changes: Any, proposals: Any, approvals: Any, runs: Any) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    merged: set[str] = set()
    if changes is not None:
        for change in changes.touching(address):
            merged.add(change.get("merged") or "")
            entries.append({**change, "type": "change", "at": change["started_at"]})
    fulfils = []
    if approvals is not None:
        open_, ended = approvals.listed()
        fulfils = sorted((a for a in [*open_, *ended] if a.kind == "fulfil" and a.repository == repository
                          and not a.operation), key=lambda a: a.created_at)
    problem = ""
    if proposals is not None and repository:
        commits, problem = proposals.touched(repository, address)
        for commit in commits:
            if commit["sha"] in merged:
                continue
            after = _epoch(commit["at"])
            first = next((a for a in fulfils if a.created_at >= after), None)
            entries.append({"type": "commit", **commit,
                            "fulfil": ({"id": first.id, "state": first.state,
                                        "url": f"/runs/{first.id}" if first.mode == "live" else f"/approvals/{first.id}"}
                                       if first else None)})
    if runs is not None:
        for run in runs.runs.values():
            if run.operation.get("address") != address or run.operation.get("kind") not in KINDS:
                continue
            entries.append({"type": "run", "at": _iso(run.created_at), "title": KINDS[run.operation["kind"]],
                            "state": run.state, "ended": run.ended, "run": f"/runs/{run.id}", "by": run.approver})
    entries.sort(key=lambda e: e["at"], reverse=True)
    if problem:
        entries.append({"type": "problem", "at": "", "said": problem})
    return entries
