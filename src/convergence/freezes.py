"""The admin freeze: while a unit is being updated, nothing changes its accounts, clients or
permissions, and sign-in keeps working (two-slot deploy, step 2; step-2-engine-plan.md).

A state repository declares it in `freezes.json`, beside state.json, so turning it on is a
reviewed pull request:

    {"version": 1,
     "freezes": {"Sustenaut/auth": {
        "unit": "auth", "namespace": "auth", "account": "freeze",
        "image": "ghcr.io/sustenaut/sustenaut-auth-recorder@sha256:...",
        "secret": {"name": "auth-secrets", "key": "config-client-secret", "env": "ADMIN_SECRET"},
        "workflow": "auth.yml", "what": "auth",
        "skip_needs": ["k8s.manifests:k8s/admin/keycloak-cluster.yaml",
                       "Sustenaut/release-state auth.access:team"],
        "max_minutes": 30}}}

A person with the role convergence freezes it for some minutes (at most max_minutes). In order,
each step journaled (head `convergence.freezes`) before the next starts:

  1. lock     the team-wide change lock (changes.py) is held by the freeze: no access change
              starts and removals wait in line. Refused while a change is in flight.
  2. workflow the repository's deploy workflow is disabled (a merge to main deploys nothing),
              read back, and main's commit recorded.
  3. job      Job `freeze-<id>` runs `python /recorder/freeze.py freeze --until T` from the
              declared image (by digest), as the declared account, with the one declared
              secretKeyRef: jobs.command_manifest, stripped. Its pods carry sustenaut/role=freezer.
              It passes when the Job completes and its last `verdict:` line says "frozen".

If the freeze fails once its Job was made (freeze.py's own failure, a deadline, a Job gone,
output never read), the unfreeze Job runs from the same digest, since freeze.py may have
stopped part way; once it passes, the workflow is enabled again, the lock released, and the
freeze ends "failed". If it does not, the freeze stays current as "unfreeze-failed".

Unfreeze (a person's button) runs Job `unfreeze-<id>-<n>` from the same image digest, enables the
workflow again (read back), dispatches it on main if main moved while it was off, and releases
the lock. A failed unfreeze leaves the freeze current with Unfreeze again; each step is safe to
run again. The engine never unfreezes by itself.

While frozen: no run of the declared unit starts (Chooser.start) and none is fulfilled
(Engine.can_fulfil "frozen"); a round's walk shows each of skip_needs as "skipped", neither
drift nor unknown, so the freeze pages no one. A plain need id is the declared unit's; "REPO
NEED" names another repository's need (the access converger's auth.access lives in the state
repository's walk, and reads Keycloak's admin API, which the freeze closes). Past its end, and whenever
the workflow is found disabled with no freeze current, the unit gets a drift need
`freeze:workflow`, so it goes red and the alert goes out the usual way. With no freeze or
window current, the workflow read as enabled (and a declared tunnel as closed), the same need
reads "ready": an alert ends only when a walk says so. What could not be read adds nothing.

Admin closed by default (admin-closed-by-default-design.md): a declaration with "admin": true
names the namespace whose admin API admits only pods labelled sustenaut/role=admin; the engine's
Fulfil Jobs there carry that label (jobs.Chooser). With "tunnel": "<Service>", the admin tunnel
is closed by default, and a person opens it for an admin window of at most max_minutes:

  1. job      Job `window-<id>` runs `freeze.py window open` (same image, account, secret).
  2. open     until its end; then the engine closes it itself (closing is the safe direction),
              or a person presses Close first: Job `close-<id>-<n>` runs `freeze.py window close`.

A window and a freeze are never current together. A window holds no change lock and freezes
nothing: access changes and runs go on. A window that cannot be closed stays current as
"close-failed" with Close again, and turns the unit red; so does the tunnel found open with no
window current. A failed open is closed again before it ends "failed".

Cancel, while one of them is being opened or frozen, is a person changing their mind. The engine may
not delete a Job there, and a Job left alone could open the tunnel after it was closed. So a Job not
made yet is never made, one under way is let end, and then what it did is undone the usual way: the
close Job, or the whole unfreeze. It ends "cancelled". A cancel that comes just after the window
opened or the freeze took hold ends it all the same.

Each Job is followed closely enough to watch: its stages (STAGES) are kept on the freeze under
`jobs`, with what its pod says while it waits and freeze.py's newest step line while it runs.
They are written to the journal with the next step, not one row each: a restarted engine reads
the Job again. operations.py and the freezes page show them.

At start, the journal's current freeze holds the lock again and resumes at its first step not
done (a Job already made is followed, never made twice).
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from .approvals import JournalRefused
from .changes import Busy, frozen_said
from .jobs import command_manifest, pod_line, stuck

FILE = "freezes.json"
HEAD = "convergence.freezes"
KEEP = 200  # ended freezes kept in the head document
EVERY = 60.0  # how often the loop looks, in seconds
ADMIN = {"sustenaut/role": "admin"}  # the pods the closed admin API admits
CLOSED_KEY = "sustenaut/admin-tunnel"  # a tunnel Service whose selector carries it selects no pod (freeze.py)
FOLLOW = 2.0  # how often a Job is looked at: a person watches it
STAGES = ("Job made", "Container started", "Script run", "Verdict read")  # a Job's, in order
WORKING = ("freezing", "unfreezing", "opening", "closing")  # the states a Job is made and followed in
JOB_SECONDS = 600  # a freeze or unfreeze Job's deadline
SCRIPT = "/recorder/freeze.py"
LABELS = {"sustenaut/role": "freezer"}
VERDICT = re.compile(r"^verdict: (.*)$", re.M)
STEP = re.compile(r"^(?:step|undo|step failed): .*$", re.M)
NAME = re.compile(r"[a-z0-9]([-a-z0-9]*[a-z0-9])?")
ENV = re.compile(r"[A-Z_][A-Z0-9_]*")
NEED = "freeze:workflow"


class Refused(Exception):
    """A person's freeze or unfreeze not taken, and why."""


@dataclass(frozen=True)
class Declaration:
    repository: str
    unit: str
    namespace: str
    account: str
    image: str
    secret: tuple[str, str, str]  # Secret name, key, the env variable it becomes
    workflow: str
    what: str
    skip_needs: tuple[str, ...]
    max_minutes: int
    admin: bool = False  # the namespace's admin API admits only pods labelled ADMIN
    tunnel: str = ""  # the admin tunnel's Service, closed by default; windows open it


def declarations(text: str, where: str = FILE) -> list[Declaration]:
    """Every declaration in the file; a ValueError says what is wrong with it."""
    try:
        data = json.loads(text)
    except ValueError:
        raise ValueError(f"{where} is not JSON") from None
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("freezes"), dict):
        raise ValueError(f'{where} is not {{"version": 1, "freezes": {{...}}}}')
    found = []
    for repository, e in sorted(data["freezes"].items()):
        fields = ("unit", "namespace", "account", "image", "workflow")
        secret = e.get("secret") if isinstance(e, dict) else None
        if (not isinstance(e, dict) or not all(isinstance(e.get(k), str) and e[k] for k in fields)
                or not isinstance(secret, dict) or not all(isinstance(secret.get(k), str) and secret[k]
                                                           for k in ("name", "key", "env"))
                or not isinstance(e.get("max_minutes"), int) or not 1 <= e["max_minutes"] <= 30
                or not isinstance(e.get("skip_needs", []), list)
                or not all(isinstance(n, str) for n in e.get("skip_needs", []))):
            raise ValueError(f"{where}: {repository} needs {', '.join(fields)}, secret {{name, key, env}}, "
                             "max_minutes (1 to 30) and skip_needs (a list of need ids)")
        if not isinstance(e.get("admin", False), bool) or not (e.get("tunnel", "") == ""
                                                                or NAME.fullmatch(str(e.get("tunnel")))):
            raise ValueError(f"{where}: {repository}'s admin is not true or false, or its tunnel not a Service name")
        if "@sha256:" not in e["image"]:
            raise ValueError(f"{where}: {repository}'s image is not pinned by digest (name@sha256:...)")
        if not (NAME.fullmatch(e["namespace"]) and NAME.fullmatch(e["account"]) and ENV.fullmatch(secret["env"])
                and re.fullmatch(r"[\w.-]+\.ya?ml", e["workflow"])):
            raise ValueError(f"{where}: {repository}'s namespace, account, secret env or workflow is not a name")
        found.append(Declaration(repository, e["unit"], e["namespace"], e["account"], e["image"],
                                 (secret["name"], secret["key"], secret["env"]), e["workflow"],
                                 str(e.get("what") or e["unit"]), tuple(e.get("skip_needs", [])), e["max_minutes"],
                                 e.get("admin", False), str(e.get("tunnel", ""))))
    return found


def verdict(output: str) -> str:
    """freeze.py's last `verdict:` line, or ""."""
    found = VERDICT.findall(output)
    return found[-1].strip() if found else ""


def steps(output: str) -> list[str]:
    """freeze.py's step lines, kept whole for the freeze's page (no secret, no person's data)."""
    return STEP.findall(output)[-20:]


def _iso(moment: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(moment))


class GitHub:
    """What the freeze asks of GitHub, through the engine's Caller (proposals.GitHub.call): the
    workflow off, on and its state with a dispatch token (actions: write on that repository
    alone), main's commit with the rounds' token."""

    def __init__(self, github: Any, read_token: Callable[[], str], dispatch_token: Callable[[str], str]):
        self.github, self.read_token, self.dispatch_token = github, read_token, dispatch_token

    def _token(self, repository: str) -> str:
        return self.dispatch_token(repository.split("/", 1)[1])

    def switch(self, repository: str, workflow: str, on: bool) -> None:
        self.github.call(self._token(repository), "PUT",
                         f"/repos/{repository}/actions/workflows/{quote(workflow)}/{'enable' if on else 'disable'}",
                         operation="dispatch")

    def state(self, repository: str, workflow: str) -> str:
        """"active", "disabled_manually", or what else GitHub says."""
        found = self.github.call(self.read_token(), "GET", f"/repos/{repository}/actions/workflows/{quote(workflow)}")
        return str((found or {}).get("state") or "unknown")

    def main(self, repository: str) -> str:
        found = self.github.call(self.read_token(), "GET", f"/repos/{repository}/commits/main")
        return str((found or {}).get("sha") or "")

    def dispatch(self, repository: str, workflow: str) -> None:
        self.github.call(self._token(repository), "POST",
                         f"/repos/{repository}/actions/workflows/{quote(workflow)}/dispatches",
                         operation="dispatch", body={"ref": "main"})


class Freezes:
    def __init__(self, engine: Any, changes: Any, kube: Any, github: Any, ledger: Any, *, site: str = "",
                 log: Callable[[str], None] = print, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep, new_id: Callable[[], str] | None = None,
                 follow: float = FOLLOW, threads: bool = True):
        self.engine, self.changes, self.kube, self.github, self.ledger = engine, changes, kube, github, ledger
        self.site, self.log, self.clock, self.sleep, self.follow = site, log, clock, sleep, follow
        self.new_id = new_id or (lambda: time.strftime("%Y%m%d%H%M%S", time.gmtime(self.clock())))
        self.use_threads = threads
        self.current: dict[str, Any] | None = None
        self.ended: list[dict[str, Any]] = []
        self.sound: set[str] = set()  # the repositories whose workflow and tunnel the last look read, both right
        self.stray: dict[str, str] = {}  # repository -> the workflow found disabled with no freeze current
        self.tunnels: dict[str, str] = {}  # repository -> the unit whose tunnel is open with no window current
        self.lock = threading.RLock()
        self.threads: list[threading.Thread] = []
        self.problem = ""
        self.running: Callable[[str], bool] = lambda _switch_id: False  # switches.Switches.running, set by main

    # --- The declarations

    def declared(self) -> dict[str, Declaration]:
        found: dict[str, Declaration] = {}
        problems = []
        for repository in self.engine.settings.states:
            try:
                text = (self.engine.clones.path(repository) / FILE).read_text(encoding="utf-8")
            except OSError:
                continue
            try:
                found.update({d.repository: d for d in declarations(text, f"{repository}/{FILE}")})
            except ValueError as e:
                problems.append(str(e))
        self.problem = "; ".join(problems)
        return found

    # --- What the rest of the engine asks

    def frozen(self, repository: str, unit: str) -> str:
        """Why nothing of that unit may run now, or "": a current freeze of it, in any state."""
        with self.lock:
            c = self.current
            if c is None or c.get("kind") == "window" or c["repository"] != repository or c["unit"] != unit:
                return ""
            return f"{frozen_said(c)} (freeze {c['id']}, {self.site}/freezes)"

    def admin_namespaces(self) -> set[str]:
        """The namespaces whose admin API admits only pods labelled ADMIN: Fulfil Jobs there carry it."""
        return {d.namespace for d in self.declared().values() if d.admin}

    def overlay(self, repository: str, document: dict[str, Any]) -> None:
        """A round's walk of a frozen unit, before it is published: each of skip_needs is
        "skipped" (neither drift nor unknown); past the freeze's end, or with the workflow left
        disabled and no freeze, a drift need says so, so the unit goes red; read and right, with
        nothing current, the need is ready, which is what ends that alert."""
        unit = document.get("service", {}).get("unit")
        with self.lock:
            c = dict(self.current) if self.current else None
            stray = self.stray.get(repository, "")
            tunnel = self.tunnels.get(repository, "")
            sound = self.current is None and repository in self.sound
        declared = self.declared().get(repository) if sound else None
        needs = document.setdefault("needs", [])
        red = ""
        window = c is not None and c.get("kind") == "window"
        if window:
            if c["repository"] == repository and c["unit"] == unit and c["state"] == "close-failed":
                red = f"the admin window {c['id']} could not be closed: close it at {self.site}/freezes"
            c = None
        if c is not None:
            own = c["repository"] == repository and c["unit"] == unit
            for need in needs:
                if (own and need.get("id") in c["skip_needs"]) or f"{repository} {need.get('id')}" in c["skip_needs"]:
                    need.update(state="skipped", summary=f"skipped: {frozen_said(c)}", details=[], fix="")
        if c is not None and c["repository"] == repository and c["unit"] == unit:
            if c["state"] == "frozen" and self.clock() > c["until_at"]:
                red = f"the freeze {c['id']} passed its end at {c['until']}: unfreeze it at {self.site}/freezes"
        elif stray and stray == unit:
            red = f"the deploy workflow is disabled and no freeze holds it: enable it, or freeze at {self.site}/freezes"
        elif tunnel and tunnel == unit and not red:
            red = f"the admin tunnel is open and no admin window holds it: open one at {self.site}/freezes, or close it"
        ready = declared is not None and declared.unit == unit
        if red or ready:
            needs.append({"id": NEED, "type": "freeze", "name": "workflow", "implied_by": None, "after": [],
                          "grade": "person", "state": "drift" if red else "ready", "fulfilled": False,
                          "summary": red or "the deploy workflow is on and nothing is frozen", "fix": "",
                          "details": [], "seconds": 0.0, "checked_at": _iso(self.clock())})
        counts = {s: sum(n.get("state") == s for n in needs) for s in ("ready", "missing", "drift", "blocked",
                                                                       "unknown", "skipped")}
        document["summary"] = {k: v for k, v in counts.items() if v or k != "skipped"}

    # --- The journal

    def _write(self) -> None:
        try:
            self.ledger.append({"schema": 1, "current": self.current, "ended": self.ended[-KEEP:]})
        except JournalRefused as e:
            self.log(f"convergence: freeze: the journal refused a row ({e})")

    def _step(self, name: str, state: str, said: str = "") -> None:
        with self.lock:
            assert self.current is not None
            self.current["steps"][name] = {"state": state, "at": _iso(self.clock()), **({"said": said} if said else {})}
            self._write()

    def start(self) -> None:
        """The journal: a current freeze holds the lock again and resumes at its first step not done."""
        document = self.ledger.load() or {}
        self.current, self.ended = document.get("current"), list(document.get("ended") or [])
        if self.current is None:
            return
        if self.current.get("kind") == "window":
            self.log(f"convergence: admin window {self.current['id']}: {self.current['state']}, resumed")
            if self.current["state"] == "opening":
                self._spawn(self._open)
            elif self.current["state"] == "closing":
                self._spawn(self._close)
            return
        self.changes.hold = {k: self.current[k] for k in ("id", "what", "until", "by")}
        self.log(f"convergence: freeze {self.current['id']}: {self.current['state']}, resumed")
        if self.current["state"] == "freezing":
            self._spawn(self._freeze)
        elif self.current["state"] == "unfreezing":
            self._spawn(self._unfreeze)

    def _spawn(self, target: Callable[[], None]) -> None:
        if not self.use_threads:
            target()
            return
        thread = threading.Thread(target=target, daemon=True, name="freeze")
        self.threads = [t for t in self.threads if t.is_alive()]
        self.threads.append(thread)
        thread.start()

    def wait(self, timeout: float = 10.0) -> None:
        while self.threads:
            self.threads.pop(0).join(timeout)

    # --- A person

    def freeze(self, repository: str, minutes: int, reason: str, by: str, owner: str = "",
               most: int = 0) -> dict[str, Any]:
        """`owner`: the switch (switches.py) that holds this freeze for its run, with its own `most`
        minutes; while it runs, a person's Unfreeze and Cancel of the freeze are refused."""
        declaration = self.declared().get(repository)
        if declaration is None:
            raise Refused(f"no state repository declares a freeze of {repository}")
        most = most if owner and most else declaration.max_minutes
        if not 1 <= minutes <= most:
            raise Refused(f"a freeze of {repository} lasts 1 to {most} minutes")
        reason = " ".join(reason.split())[:200]
        if not reason:
            raise Refused("say why: a freeze needs a reason")
        now = self.clock()
        with self.lock:
            if self.current is not None:
                raise Refused(self._busy(self.current))
            until_at = now + minutes * 60
            row = {"id": self.new_id(), "repository": repository, "unit": declaration.unit, "what": declaration.what,
                   "namespace": declaration.namespace, "account": declaration.account, "image": declaration.image,
                   "secret": list(declaration.secret), "workflow": declaration.workflow,
                   "skip_needs": list(declaration.skip_needs), "by": by, "reason": reason,
                   "at": _iso(now), "until": _iso(until_at), "until_at": until_at, "state": "freezing",
                   "steps": {}, "unfreezes": 0, **({"owner": owner} if owner else {})}
            try:
                self.changes.take_hold({k: row[k] for k in ("id", "what", "until", "by")})
            except Busy as e:
                raise Refused(f"not frozen: {e}") from None
            self.current = row
            self._step("lock", "done")
        self.log(f"convergence: freeze {row['id']} of {repository} by {by} until {row['until']}")
        self._spawn(self._freeze)
        return self.view_one(row)

    def unfreeze(self, freeze_id: str, by: str, owner: str = "") -> dict[str, Any]:
        with self.lock:
            c = self.current
            if c is None or c["id"] != freeze_id or c.get("kind") == "window":
                raise Refused("that freeze is not current")
            self._not_owned(c, owner)
            if c["state"] not in ("frozen", "unfreeze-failed"):
                raise Refused(f"it is {c['state']}: wait for it")
            c.update(state="unfreezing", unfrozen_by=by, unfreezes=c["unfreezes"] + 1)
            for name in ("unjob", "unworkflow", "dispatch", "release"):
                c["steps"].pop(name, None)
            self._write()
        self._spawn(self._unfreeze)
        return self.view_one(c)

    def _not_owned(self, c: dict[str, Any], owner: str) -> None:
        """Refused while the switch that holds this freeze runs: it ends the freeze itself, and
        undoes what it did first. A switch that no longer runs leaves it to people."""
        if c.get("owner") and owner != c["owner"] and self.running(c["owner"]):
            raise Refused(f"switch {c['owner']} holds this freeze: cancel the switch, or wait for it")

    def open_window(self, repository: str, minutes: int, reason: str, by: str) -> dict[str, Any]:
        """A person's admin window: the declared tunnel open for some minutes, then closed by the engine."""
        declaration = self.declared().get(repository)
        if declaration is None or not declaration.tunnel:
            raise Refused(f"no state repository declares an admin tunnel of {repository}")
        if not 1 <= minutes <= declaration.max_minutes:
            raise Refused(f"an admin window of {repository} lasts 1 to {declaration.max_minutes} minutes")
        reason = " ".join(reason.split())[:200]
        if not reason:
            raise Refused("say why: an admin window needs a reason")
        now = self.clock()
        with self.lock:
            if self.current is not None:
                raise Refused(self._busy(self.current))
            until_at = now + minutes * 60
            self.current = row = {
                "kind": "window", "id": self.new_id(), "repository": repository, "unit": declaration.unit,
                "what": declaration.what, "namespace": declaration.namespace, "account": declaration.account,
                "image": declaration.image, "secret": list(declaration.secret), "by": by, "reason": reason,
                "at": _iso(now), "until": _iso(until_at), "until_at": until_at, "state": "opening",
                "steps": {}, "closes": 0}
            self._write()
        self.log(f"convergence: admin window {row['id']} of {repository} by {by} until {row['until']}")
        self._spawn(self._open)
        return self.view_one(row)

    def close_window(self, window_id: str, by: str) -> dict[str, Any]:
        with self.lock:
            c = self.current
            if c is None or c["id"] != window_id or c.get("kind") != "window":
                raise Refused("that admin window is not current")
            if c["state"] not in ("open", "close-failed"):
                raise Refused(f"it is {c['state']}: wait for it")
            self._closing(c, by)
        self._spawn(self._close)
        return self.view_one(c)

    def cancel(self, kind: str, id_: str, by: str) -> None:
        """A person's change of mind while it opens or freezes. The thread that follows its Job sees
        it, and undoes what was done; pressed twice, or as it ends anyway, it changes nothing."""
        with self.lock:
            c = self.current
            if c is None or c["id"] != id_ or c.get("kind", "freeze") != kind:
                return  # it has ended
            self._not_owned(c, "")
            if c["state"].endswith("-failed"):
                raise Refused(f"it is {c['state']}: end it again instead")
            if c.get("cancelled_by") or c["state"] in ("closing", "unfreezing"):
                return
            c["cancelled_by"] = by
            self._write()
            self.log(f"convergence: {kind} {id_}: cancelled by {by}")
            if c["state"] == "open":
                self.close_window(id_, by)
            elif c["state"] == "frozen":
                self.unfreeze(id_, by)

    def _closing(self, c: dict[str, Any], by: str) -> None:
        c.update(state="closing", closed_by=by, closes=c["closes"] + 1)
        c["steps"].pop("close", None)
        self._write()

    def _open(self) -> None:
        c = self.current
        assert c is not None
        if "job" not in c["steps"]:
            self._step("job", "started")
        try:
            ok, said = self._job(f"window-{c['id']}", ["window", "open"], "open")
        except Exception as e:  # noqa: BLE001 - closed again, below
            ok, said = False, f"{type(e).__name__}: {e}"
        self._step("job", "done" if ok else "failed", said)
        with self.lock:
            cancelled = c.get("cancelled_by")
            opened = ok and not cancelled
            if opened:
                c["state"] = "open"
                self._write()
            else:  # the tunnel may be open, or part way: closed again before the window ends
                if not cancelled:
                    c["why"] = f"not opened: {said}"
                self._closing(c, cancelled or "engine")
        if opened:
            self.log(f"convergence: admin window {c['id']}: open until {c['until']}")
            return
        self._close(end="failed")

    def _close(self, end: str = "ended") -> None:
        c = self.current
        assert c is not None
        try:
            ok, said = self._job(f"close-{c['id']}-{c['closes']}", ["window", "close"], "closed")
        except Exception as e:  # noqa: BLE001 - the window stays current, with Close again
            ok, said = False, f"{type(e).__name__}: {e}"
        self._step("close", "done" if ok else "failed", said)
        if not ok:
            with self.lock:
                c.update(state="close-failed", why=f"{c.get('why', '') + '; ' if c.get('why') else ''}not closed: {said}")
                self._write()
            self.log(f"convergence: admin window {c['id']}: not closed: {said}")
            return
        with self.lock:
            c.update(state="cancelled" if c.get("cancelled_by") else end, ended_at=_iso(self.clock()))
            self.ended.append(c)
            self.current = None
            self._write()
        self.log(f"convergence: admin window {c['id']}: {c['state']}")

    @staticmethod
    def _busy(c: dict[str, Any]) -> str:
        if c.get("kind") == "window":
            return f"admin window {c['id']} is current: close it first"
        return f"freeze {c['id']} is current: unfreeze it first"

    # --- The steps

    def _freeze(self) -> None:
        c = self.current
        assert c is not None
        try:
            if c["steps"].get("workflow", {}).get("state") != "done":
                c["main_at_freeze"] = self.github.main(c["repository"])
                self.github.switch(c["repository"], c["workflow"], on=False)
                state = self.github.state(c["repository"], c["workflow"])
                if state != "disabled_manually":
                    raise RuntimeError(f"{c['workflow']} reads {state} after disable")
                self._step("workflow", "done", f"disabled at main {c['main_at_freeze'][:12]}")
            if "job" not in c["steps"]:
                self._step("job", "started")
            ok, said = self._job(f"freeze-{c['id']}", ["freeze", "--until", c["until"]], "frozen")
            self._step("job", "done" if ok else "failed", said)
            if not ok and not c.get("cancelled_by"):
                raise RuntimeError(f"the freeze Job: {said}")
        except Exception as e:  # noqa: BLE001 - said on the freeze, and undone
            why = f"{type(e).__name__}: {e}"
            self.log(f"convergence: freeze {c['id']}: {why}")
            if "job" in c["steps"] and not self._undo(c, why):
                return
            self._back(c, why)
            return
        with self.lock:
            cancelled = c.get("cancelled_by")
            if cancelled:
                c.update(state="unfreezing", unfrozen_by=cancelled, unfreezes=c["unfreezes"] + 1)
            else:
                c["state"] = "frozen"
            self._write()
        if cancelled:
            self._unfreeze()
            return
        self.log(f"convergence: freeze {c['id']}: frozen until {c['until']}")

    def _undo(self, c: dict[str, Any], why: str) -> bool:
        """A freeze that failed once its Job was made: freeze.py may have stopped part way (a
        deadline, a Job gone, output never read), so its unfreeze runs from the same digest, which
        is safe after a freeze that did nothing. False when it did not pass: the freeze stays
        current as "unfreeze-failed", the lock held and the workflow off, with Unfreeze again."""
        c["unfreezes"] += 1
        ok, said = self._job(f"unfreeze-{c['id']}-{c['unfreezes']}", ["unfreeze"], "unfrozen")
        self._step("unjob", "done" if ok else "failed", said)
        if ok:
            return True
        with self.lock:
            c.update(state="unfreeze-failed", why=f"{why}; then the unfreeze Job: {said}")
            self._write()
        self.log(f"convergence: freeze {c['id']}: not undone: the unfreeze Job: {said}")
        return False

    def _back(self, c: dict[str, Any], why: str) -> None:
        """A freeze that failed: freeze.py undid its own steps; the workflow back on, the lock released."""
        if c["steps"].get("workflow", {}).get("state") == "done":
            try:
                self.github.switch(c["repository"], c["workflow"], on=True)
                self._step("workflow", "undone", self.github.state(c["repository"], c["workflow"]))
            except Exception as e:  # noqa: BLE001 - left for the drift need and a person
                self._step("workflow", "failed", f"not enabled again: {type(e).__name__}")
        self._end(c, "failed", why)

    def _unfreeze(self) -> None:
        c = self.current
        assert c is not None
        try:
            if c["steps"].get("unjob", {}).get("state") != "done":
                ok, said = self._job(f"unfreeze-{c['id']}-{c['unfreezes']}", ["unfreeze"], "unfrozen")
                self._step("unjob", "done" if ok else "failed", said)
                if not ok:
                    raise RuntimeError(f"the unfreeze Job: {said}")
            if c["steps"].get("unworkflow", {}).get("state") != "done":
                self.github.switch(c["repository"], c["workflow"], on=True)
                state = self.github.state(c["repository"], c["workflow"])
                if state != "active":
                    raise RuntimeError(f"{c['workflow']} reads {state} after enable")
                self._step("unworkflow", "done", "enabled")
            if c["steps"].get("dispatch", {}).get("state") != "done":
                main = self.github.main(c["repository"])
                if main and main != c.get("main_at_freeze"):
                    self.github.dispatch(c["repository"], c["workflow"])
                    self._step("dispatch", "done", f"main moved to {main[:12]}: {c['workflow']} dispatched")
                else:
                    self._step("dispatch", "done", "main did not move")
        except Exception as e:  # noqa: BLE001 - the freeze stays current, with Unfreeze again
            self.log(f"convergence: unfreeze {c['id']}: {type(e).__name__}: {e}")
            with self.lock:
                c.update(state="unfreeze-failed", why=f"{type(e).__name__}: {e}")
                self._write()
            return
        self._end(c, "ended", "")

    def _end(self, c: dict[str, Any], state: str, why: str) -> None:
        with self.lock:
            c.update(state="cancelled" if c.get("cancelled_by") else state, ended_at=_iso(self.clock()),
                     **({"why": why} if why else {}))
            self.ended.append(c)
            self.current = None
            self._write()
            self.changes.release_hold()
        self.log(f"convergence: freeze {c['id']}: {c['state']}")

    def _job(self, name: str, args: list[str], wanted: str) -> tuple[bool, str]:
        """The Job made (unless a restart finds it made), followed to its end: whether its last
        verdict is the one wanted, and what it said."""
        c = self.current
        assert c is not None
        self._stage(c, name, 0, "running")
        try:
            ok, said = self._followed(c, name, args, wanted)
        except Exception as e:
            self._stopped(c, name, f"{type(e).__name__}: {e}")
            raise
        if ok:
            self._stage(c, name, 3, "done", said)
        else:
            self._stopped(c, name, said)
        return ok, said

    def _stage(self, c: dict[str, Any], name: str, number: int, state: str, said: str = "") -> None:
        """One stage of a Job, as it is now, with every stage before it done; its time is when it
        came to that state."""
        now = _iso(self.clock())
        with self.lock:
            stages = c.setdefault("jobs", {}).setdefault(name, [{"name": s, "state": "waiting"} for s in STAGES])
            if any(later["state"] != "waiting" for later in stages[number + 1:]):
                return  # a pod read late: a Job goes one way
            for before in stages[:number]:
                if before["state"] != "done":
                    before.pop("said", None)
                    before.update(state="done", at=before.get("at", now))
            stage = stages[number]
            if stage["state"] != state:
                stage.update(state=state, at=now)
            stage.pop("said", None)
            if said:
                stage["said"] = said

    def _stopped(self, c: dict[str, Any], name: str, said: str) -> None:
        """The Job ended without the verdict wanted: its first stage not done is where."""
        with self.lock:
            number = next(i for i, s in enumerate(c["jobs"][name]) if s["state"] != "done")
        self._stage(c, name, number, "failed", said)

    def _look(self, c: dict[str, Any], name: str, made: float, said: set[str]) -> None:
        """How far the Job's pod is. What cannot be read changes nothing: the Job itself decides.
        `said` holds why it was not read, logged once for the Job rather than at every look."""
        try:
            pods = self.kube.pods(c["namespace"], name)
            containers = [x.get("state") or {} for p in pods[-1:]
                          for x in (p.get("status") or {}).get("containerStatuses") or []]
            if not any("running" in x or "terminated" in x for x in containers):
                events = [] if pods else self.kube.events(c["namespace"], name)
                self._stage(c, name, 1, "running", stuck(pods, events, self.clock() - made) or pod_line(pods))
                return
            self._stage(c, name, 2, "running")
            lines = steps(self.kube.logs(c["namespace"], name))
            self._stage(c, name, 2, "running", lines[-1] if lines else "")
        except Exception as e:  # noqa: BLE001 - looked at again in a moment
            why = type(e).__name__
            if why not in said:
                said.add(why)
                self.log(f"convergence: freeze: Job {name}'s pod not read ({why})")

    def _followed(self, c: dict[str, Any], name: str, args: list[str], wanted: str) -> tuple[bool, str]:
        if self.kube.job(c["namespace"], name) is None:
            if c.get("cancelled_by") and c["state"] in ("opening", "freezing"):
                return False, "cancelled before its Job was made"
            secret_name, key, env = c["secret"]
            self.kube.create(command_manifest(
                name, c["namespace"], c["account"], c["image"], ["python", SCRIPT, *args],
                [{"name": env, "valueFrom": {"secretKeyRef": {"name": secret_name, "key": key}}}],
                JOB_SECONDS, LABELS))
        made = self.clock()
        self._stage(c, name, 1, "running")
        deadline = made + JOB_SECONDS + 120
        said: set[str] = set()
        while True:
            job = self.kube.job(c["namespace"], name)
            if job is None:
                return False, f"Job {name} is gone"
            self._look(c, name, made, said)
            conditions = {x.get("type"): x for x in (job.get("status") or {}).get("conditions") or []
                          if x.get("status") == "True"}
            done = "Complete" in conditions
            failed = f"its Job failed ({conditions['Failed'].get('reason') or 'no reason given'})" \
                if "Failed" in conditions else ""
            if done or failed:
                break
            if self.clock() > deadline:
                return False, f"Job {name} did not end in time"
            self.sleep(self.follow)
        try:
            output = self.kube.logs(c["namespace"], name)
        except Exception as e:  # noqa: BLE001 - judged without its lines
            output = f"(no output: {type(e).__name__})"
        said = verdict(output)
        if done or said:
            self._stage(c, name, 3, "running")
        c.setdefault("lines", {})[name] = steps(output) + ([f"verdict: {said}"] if said else [])
        # freeze.py says "frozen until <end>" and "unfrozen": the verdict's first word decides.
        if failed or said.split(" ", 1)[0] != wanted:
            return False, said or failed or "no verdict"
        return True, said

    # --- Each round

    def tick(self) -> None:
        """An open admin window past its end is closed; the workflows of declarations with no freeze
        current: one found disabled is a drift need; so is a declared tunnel found open with no window."""
        with self.lock:
            c = self.current
            due = (c is not None and c.get("kind") == "window" and c["state"] == "open"
                   and self.clock() > c["until_at"])
            if due:
                assert c is not None
                self._closing(c, "engine")
        if due:
            self._spawn(self._close)
        declared = self.declared()
        read = self._tunnels(declared)
        stray, sound = {}, set()
        for repository, d in declared.items():
            with self.lock:
                if (self.current is not None and self.current.get("kind") != "window"
                        and self.current["repository"] == repository):
                    continue
            try:
                state = self.github.state(repository, d.workflow)
                if state == "disabled_manually":
                    stray[repository] = d.unit
                elif state == "active" and repository in read:
                    sound.add(repository)
            except Exception as e:  # noqa: BLE001 - looked at again next time
                self.log(f"convergence: freeze: {repository}: {d.workflow} not read ({type(e).__name__})")
        with self.lock:
            self.stray, self.sound = stray, sound

    def _tunnels(self, declared: dict[str, Declaration]) -> set[str]:
        """Each declared tunnel, read: open with no window or freeze of it current is drift. The
        repositories with none declared, or theirs read and closed."""
        found, closed = {}, set()
        for repository, d in declared.items():
            if not d.tunnel:
                closed.add(repository)
                continue
            with self.lock:
                if self.current is not None and self.current["repository"] == repository:
                    continue
            try:
                service = self.kube.service(d.namespace, d.tunnel)
            except Exception as e:  # noqa: BLE001 - looked at again next time
                self.log(f"convergence: admin window: {repository}: Service {d.tunnel} not read ({type(e).__name__})")
                continue
            selector = ((service or {}).get("spec") or {}).get("selector") or {}
            if service is not None and CLOSED_KEY not in selector:
                found[repository] = d.unit
            elif service is not None:
                closed.add(repository)
        with self.lock:
            self.tunnels = found
        return closed

    def loop(self, stop: threading.Event, every: float = EVERY) -> None:  # pragma: no cover - the pod's thread
        while not stop.wait(every):
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 - looked at again next time
                self.log(f"convergence: freeze: {type(e).__name__}: {e}")

    # --- What the page shows

    def view_one(self, c: dict[str, Any]) -> dict[str, Any]:
        return {k: c[k] for k in ("id", "repository", "unit", "what", "by", "reason", "at", "until", "ended_at", "state",
                                   "steps", "image") if k in c} | {"kind": c.get("kind", "freeze"),
            "lines": dict(c.get("lines", {})), "jobs": {j: [dict(s) for s in stages] for j, stages in c.get("jobs", {}).items()},
            "working": c.get("state") in WORKING, "cancelled": bool(c.get("cancelled_by")),
            **({"why": c["why"]} if c.get("why") else {}),
            **({"owner": c["owner"], "held": self.running(c["owner"])} if c.get("owner") else {}),
            "past": c.get("state") == "frozen" and self.clock() > c.get("until_at", 0)}

    def view(self) -> dict[str, Any]:
        declared = self.declared()
        with self.lock:
            return {"declared": {r: {"unit": d.unit, "what": d.what, "max_minutes": d.max_minutes,
                                     "workflow": d.workflow, "skip_needs": list(d.skip_needs),
                                     "admin": d.admin, "tunnel": d.tunnel}
                                 for r, d in declared.items()},
                    "current": self.view_one(self.current) if self.current else None,
                    "ended": [self.view_one(c) for c in reversed(self.ended[-20:])],
                    "problem": self.problem}
