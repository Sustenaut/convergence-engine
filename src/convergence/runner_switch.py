"""Where the private repositories' CI runs, chosen in the console: one job, `ci.runner`.

It changes `private-runner` in the `ci` block of a state repository's state.json, by the same pull
request that merges itself as a repository's settings (settings_changes.py, which has the steps). The
choices are the block's own `runners`, so no other label can be sent. It is done once release-state's
apply workflow has ended well since: that is what sets the variable `CI_RUNS_ON` on GitHub, and the
jobs that start after it run there.
"""

from __future__ import annotations

from typing import Any

JOB = "ci.runner"
PART = "ci"  # the block, and what marks a row of the journal as a change of it
KEY = "private-runner"
TITLE = "Where private CI runs"
GITHUBS = ("ubuntu-", "windows-", "macos-")  # how the labels of GitHub's own runners start


def label(runner: str) -> str:
    """A runner's label, as a person knows it."""
    return f"GitHub's runners ({runner})" if runner.startswith(GITHUBS) else f"Our own runners ({runner})"


def block_of(state: Any) -> dict[str, Any] | None:
    """A state.json's block, where it has one that can be switched."""
    block = state.get(PART) if isinstance(state, dict) else None
    return block if isinstance(block, dict) and isinstance(block.get("runners"), list) and KEY in block else None


def job(blocks: dict[str, dict[str, Any]], area: str, permission: str, reason: int) -> dict[str, Any]:
    """The job as the catalogue lists it, of each state repository that has the block."""
    now = "; ".join(label(block[KEY]) for _, block in sorted(blocks.items()))
    return {"id": JOB, "title": "Choose where private CI runs", "area": area, "permission": permission,
            "help": f"Now: {now}. GitHub's runners use the plan's included minutes, and start nothing once those are "
                    "spent. Our own cost no minutes, but run a few jobs at a time.",
            "words": ["runner", "runners", "minutes", "actions", "billing", "github"], "care": "changes", "cancel": "none",
            "when": "", "next": "", "blocked": "",
            "asks": [
                {"name": "state", "kind": "choice", "label": "Of", "help": "",
                 "options": [{"value": state, "label": state.split("/")[0], "max": {}} for state in sorted(blocks)]},
                {"name": "runner", "kind": "choice", "label": "Run them on", "help": "",
                 "options": [{"value": runner, "label": label(runner), "max": {}, "of": {"state": state}}
                             for state, block in sorted(blocks.items()) for runner in block["runners"]]},
                {"name": "reason", "kind": "text", "label": "Why", "max": reason,
                 "help": "One line, kept in the journal and in the pull request."}],
            "question": {"title": "", "lines": [], "note": "", "confirm": "Show the change"}, "asks_first": True}


def notes(runner: str) -> list[str]:
    """What else a switch to this runner means."""
    return [*(["If the month's included minutes are spent, no private job starts there."] if runner.startswith(GITHUBS) else []),
            "Jobs that start after it is applied run there. One that failed to start needs a re-run."]
