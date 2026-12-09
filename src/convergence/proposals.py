"""Propose on the access page: a change to release-state's `access` block becomes a pull
request, which David merges and the access converger's Fulfil then applies.

Who may propose: a controller, or a person holding the permission `access-proposer` (the
engine's own sign-in client declares it, in a set of its own that nobody is in until the org
puts someone there). Both come from the access claim oauth2-proxy passes (X-Forwarded-Groups):
a controller's claim holds every role and the word controller.

A proposal is one change, checked before anything reaches GitHub: the block as changed must be
sound (pubdeploy's access.problems) and applicable to what the needs declare (access.desired),
as release-state's own check would find. Then, with an installation token minted for that
proposal alone (contents and pull requests, release-state only), one commit on a new branch
`access/<change>-<id>` and its pull request, which names the proposer and what the change
grants and takes. `expect` holds state.json's blob sha as the page read it, so a page that is
behind answers "stale" and changes nothing. Controllers are never proposed: changed by hand.
A removal (`remove`, the person's entry deleted) is proposed only for an account the
converger's last check shows switched off: by the engine once a Remove person run is done
(removals.py), or by a person when that pull request was never opened or was closed.

The pending proposals are release-state's open pull requests from `access/` branches: each
carries its change in its body, so the page can mark the cells it touches. They and what the
needs declare are read once a round (the engine's rounds), and again after a proposal.
"""

from __future__ import annotations

import copy
import json
import re
import secrets
import threading
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

PROPOSER = "access-proposer"
CONTROLLER = "controller"
PREFIX = "access/"
PLUGIN = "github.edit-pr"
API = "https://api.github.com"
FILE = "state.json"
MARK = re.compile(r"<!-- access-change: (\{.*?\}) -->")
KINDS = ("join", "leave", "add-person", "describe", "grant", "remove")
# How many of release-state's open pull requests are read: one page.
PAGE = 100


class Refusal(Exception):
    """Why a proposal was not made: said to the person, with the check's lines if any."""

    def __init__(self, said: str, lines: list[str] | None = None, status: int = 409):
        super().__init__(said)
        self.said, self.lines, self.status = said, lines or [], status


def may_propose(groups: set[str]) -> bool:
    return CONTROLLER in groups or PROPOSER in groups


def blob_sha(data: bytes) -> str:
    """git's name for a file's content: what GitHub's contents API calls its sha."""
    import hashlib
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def _text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise Refusal(f"a {name} is needed", status=400)
    return value.strip()


def change_of(body: Any) -> dict[str, Any]:
    """The change a proposal asks for, in the one shape each kind has; refused when it has another."""
    if not isinstance(body, dict) or body.get("change") not in KINDS:
        raise Refusal(f"a proposal is {{change: {'|'.join(KINDS)}, ...}}", status=400)
    kind = body["change"]
    if kind == "remove":
        return {"change": kind, "address": _text(body.get("address"), "person").lower()}
    if kind in ("join", "leave"):
        return {"change": kind, "address": _text(body.get("address"), "person").lower(), "set": _text(body.get("set"), "set")}
    if kind == "add-person":
        sets = body.get("sets")
        if not isinstance(sets, list) or not sets or not all(isinstance(s, str) and s.strip() for s in sets):
            raise Refusal("a new person needs at least one set", status=400)
        return {"change": kind, "address": _text(body.get("address"), "person").lower(),
                "sets": sorted({s.strip() for s in sets})}
    if kind == "describe":
        return {"change": kind, "set": _text(body.get("set"), "set"),
                "description": _text(body.get("description"), "description")}
    return {"change": kind, "set": _text(body.get("set"), "set"), "permission": _text(body.get("permission"), "permission")}


def apply(block: dict[str, Any], change: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """The block with the change made, and the pull request's title; refused when it changes nothing
    or touches a controller."""
    block = copy.deepcopy(block)
    controllers = {c for c in block.get("controllers") or [] if isinstance(c, str)}
    people = block.setdefault("people", {})
    sets = block.setdefault("sets", {})
    kind = change["change"]
    if change.get("address") in controllers:
        raise Refusal(f"{change['address']} is a controller: a controller is in no set, and controllers are "
                      "changed by hand")
    if kind == "remove":
        address = change["address"]
        if address not in people:
            raise Refusal(f"{address} is not in the access config")
        del people[address]
        return block, f"access: remove {address}"
    if kind in ("join", "leave"):
        address, name = change["address"], change["set"]
        if address not in people:
            raise Refusal(f"{address} is not in the access config: add them as a new person")
        held = list(people[address].get("sets") or [])
        if kind == "join":
            if name in held:
                raise Refusal(f"{address} is already in {name}")
            people[address]["sets"] = sorted([*held, name])
            return block, f"access: put {address} in {name}"
        if name not in held:
            raise Refusal(f"{address} is not in {name}")
        people[address]["sets"] = [s for s in held if s != name]
        return block, f"access: take {address} out of {name}"
    if kind == "add-person":
        address = change["address"]
        if address in people:
            raise Refusal(f"{address} is already in the access config")
        people[address] = {"sets": change["sets"]}
        block["people"] = dict(sorted(people.items()))
        return block, f"access: add {address} in {', '.join(change['sets'])}"
    name = change["set"]
    entry = sets.setdefault(name, {})
    if kind == "describe":
        if entry.get("description") == change["description"]:
            raise Refusal(f"{name} already has that description")
        entry["description"] = change["description"]
        block["sets"] = dict(sorted(sets.items()))
        return block, f"access: describe {name}"
    if change["permission"] in (entry.get("permissions") or []):
        raise Refusal(f"{name} already holds {change['permission']}")
    entry["permissions"] = sorted([*(entry.get("permissions") or []), change["permission"]])
    block["sets"] = dict(sorted(sets.items()))
    return block, f"access: put {change['permission']} in {name}"


def plan_lines(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    """What the change grants and takes, as the converger would see it: sets' permissions and
    members, and descriptions."""
    from pubdeploy.access import granted
    (perms_before, members_before), (perms_after, members_after) = granted(before), granted(after)
    lines = [f"put {p} in the set {s}" for s, p in sorted(perms_after - perms_before)]
    lines += [f"take {p} out of the set {s}" for s, p in sorted(perms_before - perms_after)]
    lines += [f"put {m} in the set {s}" for s, m in sorted(members_after - members_before)]
    lines += [f"take {m} out of the set {s}" for s, m in sorted(members_before - members_after)]
    for name, entry in sorted((after.get("sets") or {}).items()):
        was = ((before.get("sets") or {}).get(name) or {}).get("description")
        if was is not None and was != entry.get("description"):
            lines.append(f"describe the set {name}: {entry.get('description')}")
    return lines


def body_of(change: dict[str, Any], actor: str, lines: list[str], note: str = "") -> str:
    said = "\n".join(f"- {line}" for line in lines) or "- nothing the realm would notice"
    return (f"Proposed on the access page by {actor}.\n\n{note + chr(10) * 2 if note else ''}"
            "What the access converger would apply once this merges "
            f"and the access converger is fulfilled:\n\n{said}\n\n"
            f"<!-- access-change: {json.dumps(change, sort_keys=True)} -->\n")


def pending_of(pulls: Any) -> list[dict[str, Any]]:
    """The open access proposals among a repository's open pull requests: each with its number,
    link, title and the change it carries."""
    out = []
    for pull in pulls if isinstance(pulls, list) else []:
        head = ((pull or {}).get("head") or {}).get("ref") or ""
        if not head.startswith(PREFIX):
            continue
        found = MARK.search(pull.get("body") or "")
        try:
            change = json.loads(found.group(1)) if found else None
        except ValueError:
            change = None
        out.append({"number": pull.get("number"), "url": pull.get("html_url") or "", "title": pull.get("title") or "",
                    "change": change if isinstance(change, dict) else None})
    return sorted(out, key=lambda p: p["number"] or 0)


class GitHub:
    """release-state's GitHub, through the engine's Caller (integrations' github.edit-pr)."""

    def __init__(self, caller: Any, read_token: Callable[[], str], propose_token: Callable[[str], str]):
        self.caller, self.read_token, self.propose_token = caller, read_token, propose_token

    def call(self, token: str, method: str, path: str, operation: str = "read") -> Any:
        """A GET or DELETE (the proposal's own writes are OneCommitProposer's): its JSON, None for a
        GET GitHub answers 404 or an empty answer."""
        from integrations.calls import Refused, Request
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                   "X-GitHub-Api-Version": "2022-11-28"}
        response = self.caller.call(PLUGIN, operation, Request(method, f"{API}{path}", headers))
        if response.status == 404 and method == "GET":
            return None
        if not response.ok:
            raise Refused(PLUGIN, operation, f"{method} {path.split('?')[0]}: HTTP {response.status}")
        return response.json() if response.body.strip() else None

    def config(self, owner: str, name: str) -> dict[str, Any] | None:
        """A repository's pubrules.json at its default branch; {} when it has none, None when
        GitHub shows no such repository."""
        import base64
        found = self.call(self.read_token(), "GET", f"/repos/{quote(owner)}/{quote(name)}/contents/pubrules.json")
        if found is None:
            return {} if self.call(self.read_token(), "GET", f"/repos/{quote(owner)}/{quote(name)}") is not None else None
        return json.loads(base64.b64decode(found.get("content") or ""))

    def open_pulls(self, repository: str) -> Any:
        return self.call(self.read_token(), "GET", f"/repos/{repository}/pulls?state=open&per_page={PAGE}")

    def propose(self, repository: str, branch: str, title: str, text: str, body: str, blob: str) -> dict[str, Any]:
        from integrations.clients.github_edit_pr import (
            OneCommitProposer,
        )
        token = self.propose_token(repository.split("/", 1)[1])
        opened = OneCommitProposer(self.caller, lambda: token).propose(
            repo=repository, branch=branch, title=title, changes={FILE: text}, body=body, expect={FILE: blob})
        self.tidy(repository, token)
        return opened

    def tidy(self, repository: str, token: str) -> None:
        """Delete the branches of closed access proposals (a merged one's GitHub may have deleted):
        one page of the latest closed pull requests, each failure left for the next proposal."""
        from integrations.calls import IntegrationError
        try:
            closed = self.call(token, "GET", f"/repos/{repository}/pulls?state=closed&per_page=30", operation="open-pr")
        except IntegrationError:
            return
        for pull in closed or []:
            ref = ((pull or {}).get("head") or {}).get("ref") or ""
            if ref.startswith(PREFIX):
                try:
                    self.call(token, "DELETE", f"/repos/{repository}/git/refs/heads/{quote(ref, safe='/')}",
                              operation="open-pr")
                except IntegrationError:
                    continue


class Proposals:
    """The access page's proposals and pending pull requests, read once a round."""

    def __init__(self, github: GitHub, round_of: Callable[[], Any], new_id: Callable[[], str] = lambda: secrets.token_hex(4)):
        self.github, self.round_of, self.new_id = github, round_of, new_id
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[Any, Any]] = {}

    def _once_a_round(self, key: str, read: Callable[[], Any]) -> Any:
        mark = self.round_of()
        with self._lock:
            held = self._cache.get(key)
            if held is not None and held[0] == mark:
                return held[1]
        value = read()
        with self._lock:
            self._cache[key] = (mark, value)
        return value

    def forget(self) -> None:
        with self._lock:
            self._cache.clear()

    def pending(self, repository: str) -> tuple[list[dict[str, Any]], str]:
        """The open proposals, and why they could not be read ("" when they could)."""
        from integrations.calls import IntegrationError
        try:
            return self._once_a_round(f"pending {repository}", lambda: pending_of(self.github.open_pulls(repository))), ""
        except IntegrationError as e:
            return [], f"the open proposals could not be read ({e.detail})"

    def declared(self, state: dict[str, Any], realm: str, client: str) -> tuple[dict[str, Any] | None, list[str]]:
        """The roles every listed repository's needs declare on the realm's client, or None and why."""
        from integrations.calls import IntegrationError
        from pubdeploy.access import declared
        owner = str(state.get("owner") or "")
        names = sorted(n for n, entry in (state.get("repos") or {}).items() if isinstance(entry, dict))

        def read() -> dict[str, Any]:
            configs = {}
            for name in names:
                found = self.github.config(owner, name)
                if found is None:
                    raise LookupError(f"GitHub shows no {owner}/{name}")
                configs[name] = found
            return configs
        try:
            configs = self._once_a_round(f"configs {owner} {' '.join(names)}", read)
        except (IntegrationError, LookupError, ValueError) as e:
            said = e.detail if isinstance(e, IntegrationError) else str(e)
            return None, [f"what the needs declare could not be read: {said}"]
        roles, clashes = declared(configs, realm, client)
        return roles, clashes

    def propose(self, repository: str, state_text: str, blob: str, change: dict[str, Any], actor: str,
                realm: str, client: str, note: str = "") -> dict[str, Any]:
        """Open the pull request the change makes; its number, link and branch. Refused with why.
        A removal already open for the address is answered with that pull request (`already`):
        the engine's own after its run, and a person's press after it, make one between them.
        `note` is a paragraph the body carries before what the converger would apply."""
        from integrations.calls import IntegrationError
        from pubdeploy.access import desired, problems
        if change["change"] == "remove":
            self.forget()
            pending, _ = self.pending(repository)
            for pull in pending:
                if pull["change"] == change:
                    return {"number": pull["number"], "url": pull["url"], "branch": "", "title": pull["title"],
                            "already": True}
        if blob != blob_sha(state_text.encode("utf-8")):
            raise Refusal("stale: state.json changed since this page was read; reload")
        state = json.loads(state_text)
        block = state.get("access") or {}
        changed, title = apply(block, change)
        found = problems(changed)
        if found:
            raise Refusal("the access config would not be sound", found)
        roles, failed = self.declared(state, realm, client)
        if roles is None or failed:
            raise Refusal("the change could not be checked against what the needs declare", failed)
        want_before, _, _ = desired(roles, block, client)
        want_after, stops, _ = desired(roles, changed, client)
        if stops:
            raise Refusal("the access converger could not apply the change", stops)
        if want_after == want_before and change["change"] != "remove":  # a removal tidies config regardless
            raise Refusal("the change makes no difference to what the access converger applies")
        text = json.dumps({**state, "access": changed}, indent=2, ensure_ascii=False) + "\n"
        branch = f"{PREFIX}{change['change']}-{self.new_id()}"
        try:
            opened = self.github.propose(repository, branch, title, text,
                                         body_of(change, actor, plan_lines(want_before, want_after), note), blob)
        except IntegrationError as e:
            raise Refusal(f"GitHub refused the proposal ({e.detail})", status=502) from e
        if opened.get("status") == "stale":
            raise Refusal("stale: state.json changed on GitHub since this page was read; reload")
        if opened.get("status") != "opened":
            raise Refusal(f"nothing proposed: {opened.get('status')}")
        self.forget()
        return {"number": opened["number"], "url": opened["url"], "branch": opened["branch"], "title": title}
