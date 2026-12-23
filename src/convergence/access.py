"""The access page's view (/access): the org's access config next to what the access
converger's last check found.

The config is the `access` block of the state.json in the repository whose deploy block
declares the auth.access need (release-state), read from the engine's own clone of it. What
the realm holds comes from that need's last check, in the repository's last walk: its state,
summary and lines (each a difference the converger would apply, or one it only reports).
Nothing here reads the realm or changes anything: the page shows, the converger decides.

The page's columns are the sets the converger would hold: each declared permission's default
set and the block's own (pubdeploy's access.desired), so a set nobody is in yet still has one.
With them come state.json's commit and blob sha (a proposal names the blob it was read at),
the open proposals (proposals.py), and whether the person looking may propose.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .proposals import blob_sha

NEED_TYPE = "auth.access"
FILE = "state.json"
BLOCK = "access"
# The converger's check reports an account switched off (stamped) that config still names in
# this line, one per set (pubdeploy's access plan): the removals to propose.
OFF = re.compile(r"^(\S+) is in config for .*, and their account is switched off or removed")


PAGE_SIZE = 25


def slug_of(email: str) -> str:
    """A person's address as one path segment: lowercase, "@" as "[at]" and "." as "[dot]"
    (@sustenaut/ui's slugOf; both are tested against the same vectors)."""
    return email.strip().lower().replace("@", "[at]").replace(".", "[dot]")


def email_of(segment: str) -> str | None:
    """The address a path segment names, or None: "[" and "]" literally or as %5B and %5D, in any case."""
    from urllib.parse import unquote
    try:
        text = unquote(segment, errors="strict")
    except UnicodeDecodeError:
        return None
    email = text.strip().lower().replace("[at]", "@").replace("[dot]", ".")
    if re.search(r"[\[\]\s/]", email):
        return None
    parts = email.split("@")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        return None
    return email


def listing(seen: dict[str, Any], name: str = "", domain: str = "", sets: list[str] | None = None,
            page: int = 1) -> dict[str, Any]:
    """One page of the Team tab: the people (controllers too, first) whose address's name part holds
    `name`, whose domain is `domain`, and who are in every set of `sets`, 25 to a page; with the
    domains and sets the filters offer."""
    controllers = set(seen.get("controllers") or [])
    off = set(seen.get("switched_off") or [])
    rows = [{"address": r["address"], "sets": r["sets"], "controller": False} for r in seen.get("people") or []]
    rows += [{"address": c, "sets": [], "controller": True} for c in controllers]
    rows.sort(key=lambda r: (not r["controller"], r["address"]))  # controllers first: they can do everything
    domains = sorted({r["address"].rsplit("@", 1)[-1] for r in rows})
    wanted = set(sets or [])
    name, domain = name.strip().lower(), domain.strip().lower()
    found = [r for r in rows
             if name in r["address"].rsplit("@", 1)[0]
             and (not domain or r["address"].rsplit("@", 1)[-1] == domain)
             and wanted <= set(r["sets"])]
    pages = max(1, -(-len(found) // PAGE_SIZE))
    page = min(max(1, page), pages)
    shown = found[(page - 1) * PAGE_SIZE:page * PAGE_SIZE]
    return {"people": [{**r, "slug": slug_of(r["address"]), "switched_off": r["address"] in off} for r in shown],
            "total": len(found), "page": page, "pages": pages, "domains": domains,
            "sets": seen.get("sets") or [], "described": seen.get("described") or {},
            "holds": seen.get("holds") or {}}


def person(seen: dict[str, Any], address: str) -> dict[str, Any] | None:
    """A person's page: their sets, the sets they could join, whether they are a controller or
    switched off, and their latest Remove person, Put back and Resend invitation; None when
    config names nobody by that address and nobody removed them (a removed person keeps a page, for
    Put back, once their removal from config has merged)."""
    controllers = set(seen.get("controllers") or [])
    rows = {r["address"]: r["sets"] for r in seen.get("people") or []}
    removals = seen.get("removals") or {}
    if address not in rows and address not in controllers and address not in removals:
        return None
    held = rows.get(address, [])
    return {"address": address, "slug": slug_of(address), "controller": address in controllers,
            "sets": held, "available": [s for s in seen.get("sets") or [] if s not in held],
            "described": seen.get("described") or {}, "holds": seen.get("holds") or {},
            "switched_off": address in set(seen.get("switched_off") or []),
            "removal": removals.get(address), "resend": (seen.get("resends") or {}).get(address),
            "viewer": seen.get("viewer") or {}, "blob": seen.get("blob", ""), "repository": seen.get("repository", "")}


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


def controllers(services: dict[str, Any], clone: Callable[[str], Path]) -> set[str]:
    """The controllers the access config names; nobody while no walk has shown it, or it can't be read.
    Read without holding the clone, so that a page never waits for a git fetch: in the moment the
    config itself changes, that one answer may know no controller, which only refuses."""
    found = converger(services)
    block = config(clone(found[0]))[0] if found else None
    return {str(c).lower() for c in (block or {}).get("controllers") or []}


def unit_of(services: dict[str, Any]) -> tuple[str, str, str] | None:
    """The repository, unit and need id of the auth.access need, as the last walk shows it."""
    for repository, service in sorted(services.items()):
        last = getattr(service, "last", None)
        for document in getattr(last, "documents", None) or []:
            for need in document.get("needs") or []:
                if need.get("type") == NEED_TYPE:
                    return repository, str(document["service"]["unit"]), str(need["id"])
    return None


def switched_off(need: dict[str, Any]) -> set[str]:
    """The addresses config names whose accounts the converger's last check found switched off."""
    return {m.group(1) for d in need.get("details") or [] if (m := OFF.match(str(d)))}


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


def target(clone: Path) -> tuple[str, str]:
    """The realm and client the auth.access need in the clone's pubrules.json names."""
    from pubdeploy.access import needs_of
    try:
        config = json.loads((clone / "pubrules.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "", ""
    for need in needs_of(config):
        if need.get("type") == NEED_TYPE:
            return str(need.get("realm") or ""), str(need.get("client") or "")
    return "", ""


def view(services: dict[str, Any], clone_of: Any, head_of: Any = None, proposals: Any = None,
         viewer: dict[str, Any] | None = None, removals: Any = None) -> dict[str, Any]:
    """What the page draws: the people and their sets as config gives them, the controllers,
    the sets the converger would hold, and the converger's last check. `clone_of(repository)`
    is the engine's clone of a repository (a Path); `head_of(repository)` its commit;
    `proposals` (proposals.Proposals) reads what the needs declare and the open proposals;
    `viewer` is who is looking and whether they may propose or remove; `removals`
    (removals.Removals) each address's latest Remove person or Put back, and Resend invitation."""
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
        return {"repository": repository, "problem": why, "check": check, "viewer": viewer or {}}
    people = block.get("people") if isinstance(block.get("people"), dict) else {}
    overrides = block.get("sets") if isinstance(block.get("sets"), dict) else {}
    controllers = sorted(str(c) for c in block.get("controllers") or [] if isinstance(c, str))
    rows = []
    for address in sorted(people):
        entry = people[address] if isinstance(people[address], dict) else {}
        rows.append({"address": address, "sets": sorted(str(s) for s in entry.get("sets") or [] if isinstance(s, str))})
    sets = {s for row in rows for s in row["sets"]} | set(overrides)
    described = {name: str(o.get("description") or "") for name, o in overrides.items() if isinstance(o, dict)}
    out: dict[str, Any] = {"repository": repository, "controllers": controllers, "viewer": viewer or {},
                           "check": check, "switched_off": sorted(switched_off(need) & set(people)),
                           "removals": removals.of() if removals is not None else {},
                           "resends": removals.resends() if removals is not None else {}}
    clone = clone_of(repository)
    out["blob"] = blob_sha((clone / FILE).read_bytes())
    out["commit"] = head_of(repository) if head_of else ""
    if proposals is not None:
        from pubdeploy.access import desired
        realm, client = target(clone)
        state = json.loads((clone / FILE).read_text(encoding="utf-8"))
        roles, failed = proposals.declared(state, realm, client)
        if roles is not None:
            want, _, _ = desired(roles, block, client)
            sets |= set(want["sets"])
            described = {name: entry["description"] for name, entry in want["sets"].items()} | \
                {k: v for k, v in described.items() if v}
            out["holds"] = {name: sorted(entry["permissions"]) for name, entry in want["sets"].items()}
            out["permissions"] = sorted(f"{client}/{name}" for name in roles)
        out["declared_problem"] = "; ".join(failed)
    out.update(people=rows, sets=sorted(sets), described=described)
    return out
