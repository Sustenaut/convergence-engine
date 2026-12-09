"""The access page's view (/access): the org's access config next to what the access
converger's last check found.

The config is the `access` block of the state.json in the repository whose deploy block
declares the auth.access need (release-state), read from the engine's own clone of it. What
the realm holds comes from that need's last check, in the repository's last walk: its state,
summary and lines (each a difference the converger would apply, or one it only reports).
Nothing here reads the realm or changes anything: the page shows, the converger decides.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

NEED_TYPE = "auth.access"
FILE = "state.json"
BLOCK = "access"


def converger(services: dict[str, Any]) -> tuple[str, dict[str, Any], dict[str, Any]] | None:
    """The repository that declares the auth.access need, the need as its last walk found it,
    and that walk's facts (when and from where); None when no walk has shown one."""
    for repository, service in sorted(services.items()):
        last = getattr(service, "last", None)
        for document in getattr(last, "documents", None) or []:
            for need in document.get("needs") or []:
                if need.get("type") == NEED_TYPE:
                    return repository, need, document.get("walk") or {}
    return None


def config(clone: Path) -> tuple[dict[str, Any] | None, str]:
    """The access block of the clone's state.json, or None and why not."""
    try:
        state = json.loads((clone / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return None, f"{FILE} could not be read ({type(e).__name__})"
    block = state.get(BLOCK) if isinstance(state, dict) else None
    if not isinstance(block, dict):
        return None, f"{FILE} has no {BLOCK} block"
    return block, ""


def view(services: dict[str, Any], clone_of: Any) -> dict[str, Any]:
    """What the page draws: the people and their sets as config gives them, the controllers,
    the sets config changes, and the converger's last check. `clone_of(repository)` is the
    engine's clone of a repository (a Path)."""
    found = converger(services)
    if found is None:
        return {"problem": "no walk has shown an auth.access need yet: the page fills in after the next round"}
    repository, need, walk = found
    block, why = config(clone_of(repository))
    check = {"state": str(need.get("state") or "unknown"), "summary": str(need.get("summary") or ""),
             "lines": [str(d) for d in need.get("details") or [] if str(d).strip()],
             "checked_at": str(need.get("checked_at") or walk.get("started_at") or ""),
             "fix": str(need.get("fix") or "")}
    if block is None:
        return {"repository": repository, "problem": why, "check": check}
    people = block.get("people") if isinstance(block.get("people"), dict) else {}
    overrides = block.get("sets") if isinstance(block.get("sets"), dict) else {}
    controllers = sorted(str(c) for c in block.get("controllers") or [] if isinstance(c, str))
    rows = []
    for address in sorted(people):
        entry = people[address] if isinstance(people[address], dict) else {}
        rows.append({"address": address, "sets": sorted(str(s) for s in entry.get("sets") or [] if isinstance(s, str))})
    sets = sorted({s for row in rows for s in row["sets"]} | set(overrides))
    described = {name: str(o.get("description") or "") for name, o in overrides.items() if isinstance(o, dict)}
    return {"repository": repository, "controllers": controllers, "people": rows, "sets": sets,
            "described": described, "check": check}
