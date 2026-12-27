"""Changing what is switched on for a repository, from the console: one job, `repositories.settings`.

    POST /console/jobs/repositories.settings/question   {"values": {...}}: the exact change, and `seen`
    POST /console/jobs/repositories.settings/start      {"values": {...}, "seen": "..."}: its run

A person says which repository, its project, what is on or off, and why. The question names each
thing that would change, from the file as GitHub has it now, and `seen` stands for what the
repository's entry was: a start after someone else changed it is refused. That start is the
approval (David, 2026-12-27: "You see the exact change before you press Start"). Then the engine

1. takes state.json for itself (changes.py's lock: an access change edits the same file), or waits
   for it: `waiting`;
2. opens one pull request that changes those keys of that entry and nothing else: `opened`;
3. merges it once `state / valid` has passed on its head and the whole entry there is the one that was
   confirmed, with all else as on main (ownpull.py), and leaves the file;
4. is `done` then: whoever reads state.json next has it. Where main's protection was switched on, only
   once release-state's apply workflow has ended well since (`applying`): the rules are not on GitHub
   before that. An apply that ended red makes it `failed`, and a later one that ends well `done`.

`withdraw` closes the pull request, until it is merged: `cancelled`. So does LIMIT, and it ends one that
still waits; one whose pull request could not be opened is `failed` then, saying why.

`deploy` and `variables` are not changed here: the first gives the engine work in a cluster, the
second starts a deploy. "Put back" is this same job with what an earlier change changed filled in.

Every step is one event of the head HEAD before it counts, so a new pod goes on where this one was. One
exception: the pull request is opened before the row that names it. A pod that ends in between leaves
one that nobody follows, which can't merge by itself, and the next opens another.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time
from collections.abc import Callable
from typing import Any, NamedTuple

from .approvals import JournalRefused
from .dispatches import epoch, iso_of
from .freezes import Refused
from .ownpull import BAD, OwnPulls
from .proposals import FILE, SETTINGS, blob_sha

HEAD = "convergence.repository-changes"
JOB = "repositories.settings"
KIND = "settings"
AREA = "repositories"
PERMISSION = "repositories-change"
VALID = "state / valid"  # release-state's own check of the file
APPLY = "apply.yml"  # its workflow that puts the rules on GitHub
KEEP = 200  # rows kept in the journal's head document
EVERY = 10.0  # how often what is open is taken on, in seconds
LOOKS = {"applying": 30.0, "failed": 600.0}  # and, once merged, how often its apply is looked for
LIMIT = 30 * 60.0  # from its start until its pull request is open, and from then to its merge
APPLIES = 3600.0  # for an apply to end, before it is said that none did
LATE = 7 * 24 * 3600.0  # for so long a later apply still makes a failed one done
OPEN = ("waiting", "opened", "applying")
NONE, NEW = "-", "+"  # a project's choices that are no project's name
PROJECT = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
REASON = 200
# A merge applies Terraform where a workflow calls pubhost's: those are left to a person for now (David,
# 2026-12-27), so `queue` can't go on there. pubfleet's `merging` has this rule for the nightly too, and
# takes this line's place once this engine is built with its release.
TERRAFORM = re.compile(r"^[^#\n]*/pubhost/\.github/workflows/terraform\.yml@", re.M | re.I)
# What a person may switch, as the question names it, and what else it says when it goes on or off.
SWITCHES = {
    "board": ("Graded on the board", "The release board grades its quality, security and delivery.", "", ""),
    "protect": ("Main is protected", "Its rules on GitHub are kept to what its own configuration asks for.", "",
                "This removes no rule that is on GitHub now. It only stops keeping them."),
    "govern": ("Updated by the nightly", "It gets security fixes and newer tools by pull request.", "",
               "It gets no security fixes by itself any more, and its package is in no release wave."),
    "queue": ("Update merged by the nightly", "The nightly merges its update once it is green.",
              "Whatever merging does there then happens without anyone.", "")}


class Planned(NamedTuple):
    """One change, worked out from the file as GitHub has it."""
    state: str  # the state repository
    name: str
    text: str  # the file as read
    whole: dict[str, Any]
    before: dict[str, Any]
    after: dict[str, Any]
    lines: list[str]
    notes: list[str]


def mark(entry: dict[str, Any]) -> str:
    """What stands for an entry in `seen`."""
    return hashlib.sha256(json.dumps(entry, sort_keys=True).encode()).hexdigest()[:16]


def changed(entry: dict[str, Any], values: dict[str, Any]) -> dict[str, Any]:
    """The entry with what the person chose: only keys whose meaning differs are touched, and the
    others stay as they are written."""
    after = dict(entry)
    project = values["name"].strip() if values["project"] == NEW else "" if values["project"] == NONE else values["project"]
    if project != (entry.get("project") or ""):
        after.pop("project", None)
        if project:
            after = {"project": project, **after} if "project" not in entry else {**entry, "project": project}
    for key in SWITCHES:
        if (values[key] == "on") != (entry.get(key) is True):
            after[key] = values[key] == "on"
    return after


def differences(before: dict[str, Any], after: dict[str, Any]) -> tuple[list[str], list[str]]:
    """What changes, a line each, and what else that means."""
    lines, notes = [], []
    if (was := before.get("project") or "none") != (now := after.get("project") or "none"):
        lines.append(f"Project: {was} → {now}")
    for key, (title, _, on, off) in SWITCHES.items():
        now_on = after.get(key) is True
        if now_on != (before.get(key) is True):
            lines.append(f"{title}: {'off → on' if now_on else 'on → off'}")
            notes += [on if now_on else off]
    return lines, [note for note in notes if note]


class SettingsChanges:
    """The changes of settings: asked for, started, taken on step by step, and journaled."""

    def __init__(self, github: Any, repositories: Any, changes: Any, ledger: Any, *, log: Callable[[str], None] = print,
                 clock: Callable[[], float] = time.time, new_id: Callable[[], str] = lambda: secrets.token_hex(4)):
        self.github, self.repositories, self.changes, self.ledger = github, repositories, changes, ledger
        self.log, self.clock, self.new_id = log, clock, new_id
        self.pulls = OwnPulls(github)
        self.looked: dict[str, float] = {}  # when each merged one's apply was looked for last
        self.rows: list[dict[str, Any]] = []  # oldest first; a row is replaced, never changed in place
        self.lock = threading.Lock()  # the rows
        self.working = threading.Lock()  # one start or step at a time: it asks GitHub, and no page waits for it

    # --- The journal

    def start(self) -> None:
        self.rows = list((self.ledger.load() or {}).get("rows") or [])
        for row in self.rows:
            if row["state"] == "opened":
                self.changes.put_back_file(_taken(row))

    def _put(self, row: dict[str, Any], **moved: Any) -> dict[str, Any]:
        """The row as moved on, journaled before it counts."""
        if moved.get("state") not in (None, *OPEN):
            moved.setdefault("ended_at", iso_of(self.clock()))
        new = {**row, **moved}
        with self.lock:
            rows = [new if r["id"] == row["id"] else r for r in self.rows]
            rows = (rows if any(r["id"] == row["id"] for r in rows) else [*rows, new])[-KEEP:]
            self.ledger.append({"schema": 1, "rows": rows})
            self.rows = rows
        if "state" in moved:
            self.log(f"convergence: settings of {new['repository']}: {new['state']} {new['why']}".rstrip())
        return new

    # --- What the console offers

    def job(self) -> dict[str, Any]:
        """The job as the catalogue lists it. `now` is what each repository has: the form opens with it."""
        entries = self._entries()
        projects = sorted({e["project"] for e in entries.values() if e.get("project")})

        def now(of: Callable[[dict[str, Any]], str]) -> dict[str, Any]:
            return {"by": "repository", "values": {slug: of(e) for slug, e in entries.items()}}

        def options(*of: tuple[str, str]) -> list[dict[str, Any]]:
            return [{"value": value, "label": label, "max": {}} for value, label in of]
        asks = [
            {"name": "repository", "kind": "choice", "label": "Of", "help": "",
             "options": options(*((slug, slug.split("/")[1]) for slug in sorted(entries)))},
            {"name": "project", "kind": "choice", "label": "Project", "help": "What it is listed under.",
             "options": options((NONE, "None"), *((p, p) for p in projects), (NEW, "A new one, named below")),
             "now": now(lambda e: e.get("project") or NONE)},
            {"name": "name", "kind": "text", "label": "New project", "max": 40, "optional": True,
             "help": "Only for a new one: small letters, digits and dashes."},
            *({"name": key, "kind": "choice", "label": title, "help": help_, "options": options(("on", "On"), ("off", "Off")),
               "now": now(lambda e, key=key: "on" if e.get(key) is True else "off")}
              for key, (title, help_, *_) in SWITCHES.items()),
            {"name": "reason", "kind": "text", "label": "Why", "max": REASON,
             "help": "One line, kept in the journal and in the pull request."}]
        return {"id": JOB, "title": "Change a repository's settings", "area": AREA, "permission": PERMISSION,
                "help": "Moves it to a project, or switches on or off what the fleet does for it. The change is a pull "
                        "request that merges itself once its checks pass.",
                "words": ["project", "protect", "nightly", "govern", "queue", "board"], "care": "changes",
                "cancel": "none", "when": "", "next": "", "asks": asks,
                "blocked": "" if entries else f"The {FILE} could not be read, or is not read yet.",
                # The question depends on what is there now, so it is asked for with the values.
                "question": {"title": "", "lines": [], "note": "", "confirm": "Show the change"}, "asks_first": True}

    def _entries(self) -> dict[str, dict[str, Any]]:
        from .repository_settings import entries_of
        found: dict[str, dict[str, Any]] = {}
        for state in self.repositories.engine.settings.states:
            seen = self.repositories.seen.get(state)
            found |= {slug: e for slug, e in entries_of(seen.state if seen else None).items() if isinstance(e, dict)}
        return found

    # --- A person

    def _plan(self, values: dict[str, Any]) -> Planned:
        """The change these values make now. Refused says why there is none to make."""
        from pubfleet.state import shape
        slug = values["repository"]
        owner, name = slug.split("/")
        if (values["project"] == NEW) != bool(values.get("name", "").strip()):
            raise Refused("Choose “A new one” to name a new project, and give it a name")
        if values["project"] == NEW and not PROJECT.fullmatch(values["name"].strip()):
            raise Refused("A project's name is up to 40 small letters, digits and dashes")
        for state in self.repositories.engine.settings.states:
            try:
                whole, text = self.pulls.state(state, "main")
            except Exception as e:  # noqa: BLE001 - said, and the person tries again
                raise Refused(f"GitHub did not give {FILE} ({type(e).__name__}). Nothing was changed.") from None
            before = (whole.get("repos") or {}).get(name) if whole.get("owner") == owner else None
            if before is not None:
                break
        else:
            raise Refused(f"{name} is in no {FILE} any more")
        after = changed(before, values)
        lines, notes = differences(before, after)
        if not lines:
            raise Refused("That is how it is already: nothing would change")
        if wrong := shape({**whole, "repos": {**whole["repos"], name: after}}):
            raise Refused(f"The file would not be sound: {'; '.join(wrong)}")
        if after.get("protect") is True and before.get("protect") is not True:
            self._protectable(slug)
        if after.get("queue") is True and before.get("queue") is not True:
            self._queueable(slug)
        return Planned(state, name, text, whole, before, after, lines, notes)

    def _queueable(self, slug: str) -> None:
        seen = self.repositories.seen.get(slug)
        if seen is None:
            raise Refused(f"What a merge does in {slug.split('/')[1]} is not read yet: try again in a few minutes")
        if any(TERRAFORM.search(text) for text in seen.workflows):
            raise Refused("A merge there applies Terraform, which is left to a person for now")

    def _protectable(self, slug: str) -> None:
        from pubrules.api import protection_entry
        try:
            protection_entry(slug, self.github.config(*slug.split("/")), "its pubrules.json")
        except ValueError as e:
            raise Refused(f"Main can't be protected: {e}") from None
        except Exception as e:  # noqa: BLE001 - said, and the person tries again
            raise Refused(f"GitHub did not give its pubrules.json ({type(e).__name__}). Nothing was changed.") from None

    def question(self, values: dict[str, Any]) -> dict[str, Any]:
        """What a person is asked before the start, and what it was made from."""
        plan = self._plan(values)
        return {"seen": mark(plan.before), "question": {
            "title": f"Change the settings of {plan.name}?", "lines": plan.lines, "confirm": "Change it",
            "note": " ".join([*plan.notes, "It merges itself once its checks pass."])}}

    def begin(self, values: dict[str, Any], seen: Any, by: str) -> str:
        """Starts the change that was shown: the id of its run."""
        with self.working:
            plan = self._plan(values)
            if seen != mark(plan.before):
                raise Refused(f"The settings of {plan.name} are not the ones you were shown. Look at the change again.")
            with self.lock:
                if any(r["repository"] == values["repository"] and r["state"] in ("waiting", "opened") for r in self.rows):
                    raise Refused(f"A change of {plan.name}'s settings is under way: wait for it, or cancel it")
            row = {"id": self.new_id(), "repository": values["repository"], "in": plan.state, "before": plan.before,
                   "after": plan.after, "lines": plan.lines, "reason": " ".join(values["reason"].split()), "by": by,
                   "at": iso_of(self.clock()), "state": "waiting", "pull": {}, "merged": "", "merged_at": "", "why": "", "opened_at": "",
                   "cancel": "", "ended_at": None}
            try:
                row = self._put(row)
            except JournalRefused:
                raise Refused("The journal refused it: nothing was changed") from None
            self._try(row)
        return f"{KIND}:{row['id']}"

    def withdraw(self, id_: str, by: str) -> None:
        """A cancel asked for: the next step acts on it, and reads back what happened."""
        with self.working:
            row = next(r for r in self.rows if r["id"] == id_)
            if row["state"] not in ("waiting", "opened"):
                raise Refused("It is merged already. To undo it, put the earlier settings back.")
            try:
                row = self._put(row, cancel=by)
            except JournalRefused:
                raise Refused("The journal refused it: nothing was cancelled") from None
            self._try(row)

    # --- Each step

    def tick(self) -> None:
        """What is open, one step on, the oldest first."""
        now = self.clock()
        for row in list(self.rows):
            late = row["state"] == "failed" and row["merged"] and now - epoch(row["merged_at"]) < LATE
            if (row["state"] in OPEN or late) and now - self.looked.get(row["id"], 0.0) >= LOOKS.get(row["state"], 0.0):
                self.looked[row["id"]] = now
                with self.working:
                    self._try(next(r for r in self.rows if r["id"] == row["id"]))

    def _try(self, row: dict[str, Any]) -> None:
        try:
            {"waiting": self._waiting, "opened": self._opened}.get(row["state"], self._applying)(row)
        except Exception as e:  # noqa: BLE001 - GitHub or the journal failed this time: the next look tries again
            self.log(f"convergence: settings of {row['repository']}: {type(e).__name__}: {e}")

    def _waiting(self, row: dict[str, Any]) -> None:
        if row["cancel"]:
            self._put(row, state="cancelled", why="")
            return
        if self.clock() - epoch(row["at"]) > LIMIT:
            said = f"{int(LIMIT // 60)} minutes. Nothing was changed."
            self._put(row, **({"state": "failed", "why": f"{row['why']} It was tried for {said}"} if row["why"] else
                              {"state": "cancelled", "why": f"The file was not free for {said}"}))
            return
        with self.lock:
            first = next(r for r in self.rows if r["state"] in ("waiting", "opened"))
        if first["id"] != row["id"] or not self.changes.take_file(_taken(row)):
            return
        opened = None
        try:
            opened = self._open(row)
            self._put(row, **opened)
        except Exception as e:
            if opened and opened.get("pull"):
                self.pulls.close(row["in"], opened["pull"])  # nothing records it: it must not merge
            self.changes.leave_file()
            why = f"Its pull request could not be opened: {e}."
            if opened is None and why != row["why"]:
                self._put(row, why=why)
            raise
        if opened.get("state") != "opened":
            self.changes.leave_file()

    def _open(self, row: dict[str, Any]) -> dict[str, Any]:
        """The pull request opened, or why there is none: what the row becomes."""
        whole, text = self.pulls.state(row["in"], "main")
        name = row["repository"].split("/")[1]
        if (whole.get("repos") or {}).get(name) != row["before"]:
            return {"state": "failed", "why": "Someone else changed its settings first. Nothing was changed."}
        whole["repos"][name] = row["after"]
        branch = f"{SETTINGS}{name}-{self.new_id()}"
        made = self.github.propose(row["in"], branch, f"settings of {name}: {'; '.join(row['lines'])}"[:200],
                                   json.dumps(whole, indent=2, ensure_ascii=False) + "\n", _body(row),
                                   blob_sha(text.encode("utf-8")))
        if made.get("status") != "opened":
            return {}  # main moved in between: looked at again
        return {"state": "opened", "why": "", "opened_at": iso_of(self.clock()), "pull": {"number": made["number"], "url": made["url"], "branch": made["branch"]}}

    def _opened(self, row: dict[str, Any]) -> None:
        if not row["cancel"] and self.clock() - epoch(row["opened_at"]) > LIMIT:
            row = self._put(row, cancel="the engine", why=f"Not merged within {int(LIMIT // 60)} minutes.")
        name = row["repository"].split("/")[1]

        def differs(head: dict[str, Any], main: dict[str, Any]) -> str:
            if (main.get("repos") or {}).get(name) != row["before"]:
                return "someone else changed its settings on main"
            if head != {**main, "repos": {**main["repos"], name: row["after"]}}:
                return "it is not the change that was confirmed"
            return ""
        went = self.pulls.step(row["in"], row["pull"], differs, cancel=bool(row["cancel"]), must=(VALID,))
        if not went.state:
            return
        if went.state == "merged":
            rules = row["after"].get("protect") is True and row["before"].get("protect") is not True
            self._put(row, state="applying" if rules else "done", merged=went.sha, merged_at=iso_of(self.clock()),
                      why="It was merged before the cancel came." if row["cancel"] else "")
            self.repositories.look_again([row["in"]])
        elif went.state == "closed":
            self._put(row, state="cancelled",
                      why=row["why"] or ("" if row["cancel"] else "Its pull request was closed on GitHub."))
        else:
            self._put(row, state="failed", why=f"Nothing was changed: {went.said}.")
        self.changes.leave_file()

    def _applying(self, row: dict[str, Any]) -> None:
        """The newest apply that ended since the merge says how it went; one that was cancelled says nothing,
        since a newer one took its place."""
        found = self.github.call(self.github.read_token(), "GET",
                                 f"/repos/{row['in']}/actions/workflows/{APPLY}/runs?branch=main&per_page=30") or {}
        since = [r for r in found.get("workflow_runs") or [] if r["status"] == "completed" and r["conclusion"] != "cancelled"
                 and (r["head_sha"] == row["merged"] or r["created_at"] > row["merged_at"])]
        if any(r["conclusion"] == "success" for r in since):
            self._put(row, state="done", why="")
        elif row["state"] == "failed":
            return
        elif bad := next((r for r in since if r["conclusion"] in BAD), None):
            self._put(row, state="failed", why="Merged, but the apply ended red, so this rule may be missing on GitHub. It runs "
                                               f"again once a day. {bad['html_url']}")
        elif self.clock() - epoch(row["merged_at"]) > APPLIES:
            self._put(row, state="failed", why="Merged, but no apply has ended since, so this rule may be missing on GitHub. "
                                               "It runs once a day.")

    def loop(self, stop: threading.Event, every: float = EVERY) -> None:  # pragma: no cover - the pod's thread
        while not stop.wait(every):
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 - looked at again next time
                self.log(f"convergence: settings changes: {type(e).__name__}: {e}")


def _taken(row: dict[str, Any]) -> str:
    return (f"{row['by']} is changing the settings of {row['repository'].split('/')[1]}, in the same file: try again in a "
            "minute or two")


def _body(row: dict[str, Any]) -> str:
    """The pull request's words. The reason is a person's own text: as code it notifies nobody and closes no issue."""
    reason = row["reason"].replace("`", "'")
    lines = "\n".join(f"- {line}" for line in row["lines"])
    return (f"Changed in the console by `{row['by']}`, who was shown this and confirmed it:\n\n{lines}\n\nWhy: `{reason}`\n\n"
            "The engine merges it once its checks pass.\n")


# A row's state as a run's (operations.py), and its words.
RUN = {"waiting": ("asked", "Waits for another change of the same file"),
       "opened": ("running", "Its pull request is open: it merges once its checks pass"),
       "applying": ("running", "Merged: the rules are being put on GitHub"), "done": ("done", "Changed"),
       "failed": ("failed", "Failed"), "cancelled": ("stopped", "Cancelled")}


def run_of(row: dict[str, Any]) -> dict[str, Any]:
    """One change as the console shows it among the runs."""
    state, step = RUN[row["state"]]
    if row["state"] == "waiting" and row["why"]:
        step = "Its pull request is not open yet: it is tried again"
    if row["cancel"] and row["state"] in ("waiting", "opened"):
        step = "Cancelling: its pull request is being closed"
    may = row["state"] in ("waiting", "opened") and not row["cancel"]
    return {"id": f"{KIND}:{row['id']}", "kind": KIND, "area": AREA, "permission": PERMISSION, "action": JOB,
            "about": [row["repository"]], "title": f"Settings of {row['repository'].split('/')[1]}", "state": state,
            "step": step, "steps": [], "by": row["by"], "reason": row["reason"], "since": row["at"], "expected_end": None,
            "ended_at": row["ended_at"], "why": row["why"], "note": ". ".join(row["lines"]) + ".",
            "journal": row["pull"].get("url") or f"https://github.com/{row['in']}/pulls",
            "can": [{"do": "withdraw", "title": "Cancel this change"}] if may else []}
