"""The slot switch: a Keycloak version change reaches production by moving Service keycloak to the
standby slot, after the candidate has migrated a copy of the frozen database there and been judged
(two-slot deploy, step 4: keycloak-upgrade/step-4-switch-spec.md and step-4-4-build-plan.md).

A state repository declares it in `switches.json`, beside freezes.json, so turning it on is a
reviewed pull request:

    {"version": 1,
     "switches": {"Sustenaut/auth": {
        "unit": "auth", "namespace": "auth", "account": "switch",
        "seed": "ghcr.io/sustenaut/pg-backup@sha256:...",
        "database": {"name": "keycloak", "user": "keycloak", "secret": {"name": "auth-secrets", "key": "db-password"}},
        "seed_empty": ["jgroups_ping"], "model_query": "select ...",
        "slots": {"a": {"keycloak": "keycloak-a", "postgres": "postgres"},
                  "b": {"keycloak": "keycloak-b", "postgres": "postgres-b"}},
        "configmap": "slot", "variable": "AUTH_ACTIVE_SLOT", "realm_job": "auth-realm",
        "public": "https://auth.sustenaut.eu", "realms": ["sustenaut", "family", "team"],
        "allowed_errors": [], "max_minutes": 60, "fallback_wal_mb": 1024}}}

The recorder image, its secret and the deploy workflow are the repository's freezes.json entry's:
one digest, read from one place. A switch holds that repository's freeze for its whole run.

A person presses Switch (catalogue.py). Each step is journaled (head `convergence.switches`)
before the next starts, and a restarted engine resumes at the first step not done; a Job already
made is followed, never made twice. Every change in the namespace is a Job: the recorder's
`switch.py` as the declared account, the seed image's `pgbackup-seed`, and a copy of the live
realm Job with its own account. The engine itself only reads.

  0. refuse   a freeze or window current, a change in flight, a standby not at 0 replicas, or
              Service keycloak not serving the slot release-state declares: nothing happens.
  1. freeze   freezes.py's freeze, owned by this switch: its Unfreeze and Cancel refuse while the
              switch runs, and its end is now + max_minutes, past which the unit is red as usual.
  2. seed     the standby's PostgreSQL to 1, then pgbackup-seed copy from the serving slot (it
              refuses the serving slot, a connected database, a small disk; SEED_EMPTY restored
              empty). The seed's start is kept: accounts made since then are counted as lost.
  3. migrate  the standby's Keycloak to 1; the candidate migrates the copy as it starts.
  4. judge    switch.py judge (both slots recorded at once), pgbackup-seed report (the migration
              model is the candidate's version), and the candidate's own log: a cluster of one
              member, no ERROR line but those allowed (counted by logger, never shown whole), no
              restart.
  5. realm    the live realm Job copied onto the standby (import cache off, label freezer), then
              judge again: the realm job removed nothing.
  6. switch   switch.py serve: Service keycloak selects the standby. Then the public address's
              issuer and keys are read once; if that fails, the Service is put back.
  7. archive  switch.py archive: ConfigMap slot names the new slot; the run waits for its wal-g
              sidecar to say it archives and has a base backup. A failure here is red, not undone.
  8. declare  the engine opens and merges a release-state pull request that changes the declared
              variable alone. Until it merges, auth's deploys refuse: safe. It does not hold the freeze.
  9. unfreeze freezes.py's unfreeze; the new slot's realms are opened, the old slot keeps its flag.

Any failure before step 6, a Cancel, or a run past its end before step 6 puts the standby's
Keycloak and PostgreSQL back to 0 and unfreezes. From step 6 on the switch goes forward.

The fall-back. After a switch the old slot keeps running, frozen, until the next deploy puts it at
0. Its archive_command fails on purpose, so its PostgreSQL keeps every WAL segment it writes. Each
round reads the size from its wal-g sidecar's standby line and journals it on the switch, and once
it passes `fallback_wal_mb` the old slot's Keycloak and PostgreSQL are scaled to 0 by the recorder's
Jobs (keycloak-upgrade/step-4-4-fallback-wal-limit.md).
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from .approvals import JournalRefused
from .freezes import ENV, NAME, Refused, verdict
from .jobs import command_manifest
from .proposals import SETTINGS, blob_sha
from .settings_changes import VALID

FILE = "switches.json"
HEAD = "convergence.switches"
KEEP = 50
FOLLOW = 2.0
MB = 1024 * 1024
FRESH = "15m"  # only the sidecar's lines this recent count: a hung sidecar shows its last line for ever
FALLBACK_BLIND = 30 * 60  # without a size this long, the fall-back ends as if it were over its limit
FALLBACK_TRIES = 3  # each of the fall-back's two Jobs, each try under its own name
START_MOST_MB = 1024  # a first size counts as the start up to this; above it, the rest is growth (review)
NOTE_MB = 64  # a size is journaled when it moved this much, or once an hour
MISSES = 3  # a read of the cluster that fails this many times in a row, `follow` seconds apart, is an error
JOB_SECONDS = 1800  # a scale waits for a Keycloak's migration; a seed copies the database
SCRIPT = "/recorder/switch.py"
SEED = "pgbackup-seed"
LABELS = {"sustenaut/role": "freezer"}  # the frozen NetworkPolicy admits these (review R1)
SLOT_FILE = "/etc/pgbackup-slot"
SLOT_KEY = "sustenaut.eu/slot"
NEED = "switch"  # the need's type: its id is switch:<unit>
PUBLIC_TRIES = 3  # the public address read after the Service moved, PUBLIC_WAIT seconds apart
PUBLIC_WAIT = 5.0
ARCHIVE_SECONDS = 20 * 60  # the sidecar's line comes every 5 minutes; a base backup takes a while
FORWARD = ("switch", "archive", "declare", "unfreeze")  # once `switch` is done a switch goes on, never back
STEPS = ("freeze", "seed", "migrate", "judge", "realm", *FORWARD)
VERSION = re.compile(r"^ARG KEYCLOAK_VERSION=([0-9][\w.]*)\s*$", re.M)
ERROR = re.compile(r"\bERROR\s+\[([\w.$]+)\]")
VIEW = re.compile(r"ISPN000094: Received new cluster view for channel \S+: \[[^]]*\] \((\d+)\)")


class Failed(Exception):
    """A step that did not do what it must: said on the switch."""


@dataclass(frozen=True)
class Declaration:
    repository: str
    unit: str
    namespace: str
    account: str
    seed: str
    database: str
    database_user: str
    database_secret: tuple[str, str]
    seed_empty: tuple[str, ...]
    model_query: str
    slots: dict[str, dict[str, str]]
    configmap: str
    variable: str
    realm_job: str
    public: str
    realms: tuple[str, ...]
    allowed_errors: tuple[str, ...]
    max_minutes: int
    fallback_wal_mb: int = 1024  # the old slot's WAL past which its fall-back ends
    state: str = ""  # the state repository that declares it


def declarations(text: str, where: str = FILE) -> list[Declaration]:
    try:
        data = json.loads(text)
    except ValueError:
        raise ValueError(f"{where} is not JSON") from None
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("switches"), dict):
        raise ValueError(f'{where} is not {{"version": 1, "switches": {{...}}}}')
    found = []
    for repository, e in sorted(data["switches"].items()):
        try:
            db = e["database"]
            slots = {s: {"keycloak": str(v["keycloak"]), "postgres": str(v["postgres"])} for s, v in e["slots"].items()}
            d = Declaration(repository, str(e["unit"]), str(e["namespace"]), str(e["account"]), str(e["seed"]),
                            str(db["name"]), str(db["user"]), (str(db["secret"]["name"]), str(db["secret"]["key"])),
                            tuple(str(t) for t in e.get("seed_empty", [])), str(e["model_query"]), slots,
                            str(e["configmap"]), str(e["variable"]), str(e["realm_job"]), str(e["public"]).rstrip("/"),
                            tuple(str(r) for r in e["realms"]), tuple(str(p) for p in e.get("allowed_errors", [])),
                            int(e.get("max_minutes", 60)), int(e.get("fallback_wal_mb", 1024)))
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ValueError(f"{where}: {repository} needs unit, namespace, account, seed, database {{name, user, "
                             "secret {name, key}}, model_query, slots (two, each {keycloak, postgres}), configmap, "
                             "variable, realm_job, public and realms") from None
        names = [d.namespace, d.account, d.configmap, d.realm_job, d.database_secret[0],
                 *(n for s in slots.values() for n in s.values())]
        if (len(slots) != 2 or not all(NAME.fullmatch(n) for n in names) or "@sha256:" not in d.seed
                or not ENV.fullmatch(d.variable) or not re.fullmatch(r"\w+", d.database)
                or not all(re.fullmatch(r"\w+", t) for t in d.seed_empty) or not d.public.startswith("https://")
                or not 1 <= d.max_minutes <= 120 or not 64 <= d.fallback_wal_mb <= 4096):
            raise ValueError(f"{where}: {repository}'s names, seed digest (name@sha256:...), variable, public "
                             "address (https://), max_minutes (1 to 120) or fallback_wal_mb (64 to 4096) is not right")
        for pattern in d.allowed_errors:
            try:
                re.compile(pattern)
            except re.error:
                raise ValueError(f"{where}: {repository}'s allowed error {pattern!r} is not a pattern") from None
        found.append(d)
    return found


def forward(c: dict[str, Any]) -> bool:
    """Whether the Service's move is done: from then on a switch goes on, never back."""
    return c["steps"].get("switch", {}).get("state") == "done" or any(s in c["steps"] for s in FORWARD[1:])


def _iso(moment: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(moment))


def commit_of(image: str) -> str:
    """The commit an auth image is tagged with (images are retagged per commit), or ""."""
    tag = image.rsplit("@", 1)[0].rpartition(":")[2] if ":" in image.rsplit("/", 1)[-1] else ""
    return tag if re.fullmatch(r"[0-9a-f]{7,40}", tag) else ""


def errors(log: str, allowed: tuple[str, ...]) -> dict[str, int]:
    """ERROR lines not allowed, counted by logger: a whole line can hold a person's data."""
    counted: dict[str, int] = {}
    for line in log.splitlines():
        found = ERROR.search(line)
        if found and not any(re.search(p, line) for p in allowed):
            counted[found.group(1)] = counted.get(found.group(1), 0) + 1
    return counted


def cluster_size(log: str) -> int:
    """How many members the last cluster view had, 0 when none was logged."""
    views = VIEW.findall(log)
    return int(views[-1]) if views else 0


def archived(log: str, slot: str) -> str:
    """"" once the sidecar's last status line says this slot archives and has a base backup, else why not."""
    said = "no status line yet"
    for line in log.splitlines():
        try:
            fact = json.loads(line[line.index("{"):])
        except ValueError:
            continue
        if fact.get("fact") == "wal_base_backup" and fact.get("ok") is False:
            return "fail: its base backup failed"
        if fact.get("fact") == "wal_archive":
            if fact.get("standby"):
                said = "it still says standby"
            elif fact.get("slot") not in (None, slot):
                said = f"it says slot {fact.get('slot')}"
            elif not fact.get("last_backup"):
                said = "no base backup yet"
            else:
                said = ""
    return said


def newer(version: str, than: str) -> bool:
    """Whether a Keycloak version is newer than another, by their numbers ("26.10.0" > "26.9.1")."""
    def key(v: str) -> tuple[int, ...]:
        return tuple(int(n) for n in re.findall(r"\d+", v))
    return key(version) > key(than)


def wal_bytes(log: str) -> int | None:
    """The WAL a standby's PostgreSQL keeps, from its sidecar's last standby line; None without one."""
    found = None
    for line in log.splitlines():
        try:
            fact = json.loads(line[line.index("{"):])
        except ValueError:
            continue
        if fact.get("fact") == "wal_archive":  # the last such line says what the slot is now
            size = fact.get("pg_wal_bytes")
            found = size if fact.get("standby") and isinstance(size, int) else None
    return found


class Switches:
    def __init__(self, engine: Any, changes: Any, freezes: Any, kube: Any, pulls: Any, ledger: Any, *,
                 file: Callable[[str, str, str], str], public: Callable[[str], Any], site: str = "", log: Callable[[str], None] = print,
                 clock: Callable[[], float] = time.time, sleep: Callable[[float], None] = time.sleep,
                 new_id: Callable[[], str] | None = None, follow: float = FOLLOW, threads: bool = True):
        self.engine, self.changes, self.freezes, self.kube = engine, changes, freezes, kube
        self.file, self.pulls, self.ledger, self.public = file, pulls, ledger, public
        self.site, self.log, self.clock, self.sleep, self.follow = site, log, clock, sleep, follow
        self.new_id = new_id or (lambda: time.strftime("%Y%m%d%H%M%S", time.gmtime(self.clock())))
        self.use_threads = threads
        self.current: dict[str, Any] | None = None
        self.ended: list[dict[str, Any]] = []
        self.lock = threading.RLock()
        self.threads: list[threading.Thread] = []
        self.ending = ""  # the switch whose fall-back is being ended now, in a thread
        self.looked: dict[str, float] = {}  # switch id -> this engine's first look at its fall-back
        self.problem = ""
        self.versions: dict[str, str] = {}  # commit -> Keycloak version
        self.waiting: dict[str, dict[str, Any]] = {}  # repository -> what the need says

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
                found.update({d.repository: replace(d, state=repository) for d in declarations(text, f"{repository}/{FILE}")})
            except ValueError as e:
                problems.append(str(e))
        self.problem = "; ".join(problems)
        return found

    def declared_slot(self, d: Declaration) -> str:
        """The slot release-state's variable names, as its clone has it now."""
        whole = json.loads((self.engine.clones.path(d.state) / "state.json").read_text(encoding="utf-8"))
        name = d.repository.split("/", 1)[1]
        return str(((whole.get("repos") or {}).get(name) or {}).get("variables", {}).get(d.variable, ""))

    # --- The journal

    def _write(self) -> None:
        try:
            self.ledger.append({"schema": 1, "current": self.current, "ended": self.ended[-KEEP:]})
        except JournalRefused as e:
            self.log(f"convergence: switch: the journal refused a row ({e})")

    def _step(self, name: str, state: str, said: str = "", **kept: Any) -> None:
        with self.lock:
            assert self.current is not None
            self.current["steps"][name] = {"state": state, "at": _iso(self.clock()), **({"said": said} if said else {})}
            self.current.update(kept)
            self._write()

    def start(self) -> None:
        document = self.ledger.load() or {}
        self.current, self.ended = document.get("current"), list(document.get("ended") or [])
        if self.current is not None:
            self.log(f"convergence: switch {self.current['id']}: {self.current['state']}, resumed")
            if "pull" in self.current:  # its pull request is open: state.json is its still
                self.changes.put_back_file(_taken(self.current))
            if self.current["state"] == "switching":
                self._spawn(self._run)

    def _spawn(self, target: Callable[[], None]) -> None:
        if not self.use_threads:
            target()
            return
        thread = threading.Thread(target=target, daemon=True, name="switch")
        self.threads = [t for t in self.threads if t.is_alive()]
        self.threads.append(thread)
        thread.start()

    def wait(self, timeout: float = 10.0) -> None:
        while self.threads:
            self.threads.pop(0).join(timeout)

    # --- What the rest of the engine asks

    def running(self, switch_id: str) -> bool:
        """Whether that switch runs, and so holds its freeze (freezes.py refuses a person's Unfreeze and Cancel)."""
        with self.lock:
            c = self.current
            return c is not None and c["id"] == switch_id and c["state"] == "switching"

    def overlay(self, repository: str, document: dict[str, Any]) -> None:
        """A round's walk: a standby on another Keycloak version waits for a switch (yellow)."""
        waiting = self.waiting.get(repository)
        if not waiting or document.get("service", {}).get("unit") != waiting["unit"]:
            return
        document.setdefault("needs", []).append(
            {"id": f"{NEED}:{waiting['unit']}", "type": NEED, "name": waiting["unit"], "implied_by": None, "after": [], "grade": "person",
             "state": "missing", "fulfilled": False, "summary": waiting["summary"], "fix": "", "details": [],
             "seconds": 0.0, "checked_at": _iso(self.clock())})
        needs = document["needs"]
        counts = {s: sum(n.get("state") == s for n in needs) for s in ("ready", "missing", "drift", "blocked",
                                                                       "unknown", "skipped")}
        document["summary"] = {k: v for k, v in counts.items() if v or k != "skipped"}

    # --- A person

    def switch(self, repository: str, reason: str, by: str) -> dict[str, Any]:
        d = self.declared().get(repository)
        if d is None:
            raise Refused(f"no state repository declares a switch of {repository}")
        frozen = self.freezes.declared().get(repository)
        if frozen is None:
            raise Refused(f"{repository} has no freeze declared: a switch holds one")
        reason = " ".join(reason.split())[:200]
        if not reason:
            raise Refused("say why: a switch needs a reason")
        with self.lock:
            if self.current is not None:
                raise Refused(f"switch {self.current['id']} is current: wait for it")
            if self.ending or ((self.watched(repository) or {}).get("fallback") or {}).get("state") == "ending":
                # its Jobs may still scale a slot to 0, which a new switch would start (review BG3)
                raise Refused("the old slot's fall-back is being scaled to 0: wait for its Jobs to end")
            serving, standby, versions = self._refusals(d)
            now = self.clock()
            row = {"id": self.new_id(), "repository": repository, "unit": d.unit, "by": by, "reason": reason,
                   "at": _iso(now), "until_at": now + d.max_minutes * 60, "until": _iso(now + d.max_minutes * 60),
                   "state": "switching", "from": serving, "to": standby, "versions": versions,
                   "steps": {}, "jobs": {}, "lines": {}}
            self.current = row
            self._write()
        self.log(f"convergence: switch {row['id']} of {repository} by {by}: slot {serving} to {standby}")
        self._spawn(self._run)
        return self.view_one(row)

    def cancel(self, switch_id: str, by: str) -> None:
        with self.lock:
            c = self.current
            if c is None or c["id"] != switch_id:
                return
            if c.get("back"):
                return  # it goes back already
            if "switch" in c["steps"]:  # journaled under this lock, after the last look for a Cancel (review AX3)
                raise Refused("the Service has moved, or is being moved: a switch goes on from there, or goes back "
                              "by itself")
            if c["state"] != "switching":
                return
            if not c.get("cancelled_by"):
                c["cancelled_by"] = by
                self._write()
                self.log(f"convergence: switch {switch_id}: cancelled by {by}")

    def _refusals(self, d: Declaration) -> tuple[str, str, dict[str, str]]:
        """Step 0: the slot that serves, the standby, both Keycloak versions; Refused why not."""
        if self.freezes.current is not None:
            raise Refused("a freeze or an admin window is current: end it first")
        if getattr(self.changes, "current", None) is not None:
            raise Refused("an access change is in flight: wait for it")
        try:
            service = self.kube.service(d.namespace, "keycloak") or {}
        except Exception as e:  # noqa: BLE001 - said
            raise Refused(f"Service keycloak could not be read ({type(e).__name__})") from None
        serving = str(((service.get("spec") or {}).get("selector") or {}).get(SLOT_KEY, ""))
        if serving not in d.slots:
            raise Refused("Service keycloak serves no single slot")
        declared = self.declared_slot(d)
        if serving != declared:
            raise Refused(f"Service keycloak serves slot {serving}, and release-state declares {declared or 'none'}: "
                          "they must agree before a switch")
        standby = next(s for s in d.slots if s != serving)
        found = {}
        for slot in d.slots:
            for kind in ("keycloak", "postgres"):
                obj = self.kube.workload(d.namespace, "deployment" if kind == "keycloak" else "statefulset",
                                         d.slots[slot][kind])
                if obj is None:
                    raise Refused(f"{d.slots[slot][kind]} is not in {d.namespace}")
                found[(slot, kind)] = obj
        for kind in ("keycloak", "postgres"):
            if int((found[(standby, kind)].get("spec") or {}).get("replicas") or 0) != 0:
                raise Refused(f"the standby's {d.slots[standby][kind]} is not at 0 replicas: is a switch's fall-back "
                              "still up? A deploy ends it")
        versions = {slot: self.version_of(d.repository, self._image(found[(slot, "keycloak")])) for slot in d.slots}
        for slot, version in sorted(versions.items()):
            if not version:  # review AX4: without it, neither the judge nor the migration model checks a version
                raise Refused(f"the Keycloak version of slot {slot}'s image ({self._image(found[(slot, 'keycloak')])}) "
                              "can't be told from its Dockerfile: look again in a minute")
        if newer(versions[serving], versions[standby]):  # back to an older Keycloak: its database can't (review BG5)
            raise Refused(f"slot {standby} runs Keycloak {versions[standby]}, older than {versions[serving]} in slot "
                          f"{serving}: a switch goes to the same version or a newer one")
        return serving, standby, versions

    @staticmethod
    def _image(deployment: dict[str, Any]) -> str:
        containers = (((deployment.get("spec") or {}).get("template") or {}).get("spec") or {}).get("containers") or [{}]
        return str(containers[0].get("image") or "")

    def version_of(self, repository: str, image: str) -> str:
        """The Keycloak version an image was built with: ARG KEYCLOAK_VERSION in the Dockerfile at its
        commit, as auth.yml reads it; "" when that can't be told."""
        commit = commit_of(image)
        if not commit:
            return ""
        if commit not in self.versions:
            try:
                text = self.file(repository, "Dockerfile", commit)
            except Exception as e:  # noqa: BLE001 - not known this time
                self.log(f"convergence: switch: Dockerfile at {commit[:12]} not read ({type(e).__name__})")
                return ""
            found = VERSION.search(text or "")
            self.versions[commit] = found.group(1) if found else ""
        return self.versions[commit]

    # --- The run

    def _run(self) -> None:
        c = self.current
        assert c is not None
        d = self.declared().get(c["repository"])
        try:
            if d is None:
                raise Failed(f"{FILE} no longer declares {c['repository']}")
            if c.get("back"):  # a restart while it went back goes on going back (review AX1)
                self._undo(c, d)
                return
            for name in STEPS:
                if c["steps"].get(name, {}).get("state") == "done":
                    continue
                if name == "switch":
                    with self.lock:  # a Cancel taken before this is seen; none is taken after it (review AX3)
                        self._still(c)
                        self._step("switch", "started")
                elif name not in FORWARD:
                    self._still(c)
                getattr(self, f"_{name}")(c, d)
        except Failed as e:
            self._failed(c, d, str(e))
            return
        except Exception as e:  # noqa: BLE001 - said, and undone where it may be
            self._failed(c, d, f"{type(e).__name__}: {e}")
            return

    def _still(self, c: dict[str, Any]) -> None:
        if c.get("cancelled_by"):
            raise Failed(f"cancelled by {c['cancelled_by']}")
        if self.clock() > c["until_at"]:
            raise Failed(f"past its end at {c['until']}")

    def _failed(self, c: dict[str, Any], d: Declaration | None, why: str) -> None:
        """From the Service's move on, or with no declaration to undo by, a person puts it right
        (stuck); before it, the standby goes back to 0."""
        self.log(f"convergence: switch {c['id']}: {why}")
        with self.lock:
            c["why"] = why
            if d is None or forward(c):
                c["state"] = "stuck"
            else:
                c["back"] = why  # journaled before the first Job of going back (review AX1)
            self._write()
        if c["state"] != "stuck":
            try:
                self._undo(c, d)
            except Exception as e:  # noqa: BLE001 - left for a person, never held (review AZ2)
                self._undo_broke(c, d, f"{type(e).__name__}: {e}")

    def _undo(self, c: dict[str, Any], d: Declaration) -> None:
        """Before the Service's move was done: Service keycloak back on the old slot if it was being
        moved, every Job left running waited for, the standby back to 0 and read back so, then the
        freeze ended. Each of its Jobs is waited for to its end (review AX2)."""
        for name, state in list(c["jobs"].items()):
            if state in ("running", "left"):  # a Job that may still act: a late up-keycloak sets 1, a late serve
                # moves the Service; each is waited for before anything is put back (review AZ1)
                self._follow(c, d.namespace, name, "", complete_is_enough=True, leave=False)
        if "switch" in c["steps"] and "serve-back" not in c["steps"]:
            ok, said = self._recorder(c, d, f"serve-back-{c['id']}", ["serve", c["from"]], "serving", leave=False)
            if not ok or self._serves(d) != c["from"]:
                with self.lock:  # the Service may serve the candidate: a person sees to it
                    c["state"] = "stuck"
                    c["why"] += (f"; Service keycloak could not be put back on slot {c['from']}: "
                                 f"{'it reads otherwise' if ok else said}")
                    self._write()
                return
            with self.lock:
                c["why"] += f", so Service keycloak serves slot {c['from']} again"
            self._step("serve-back", "done", f"Service keycloak selects slot {c['from']} again")
        problems = []
        standby = c["to"]
        if any(s in c["steps"] for s in ("seed", "migrate")):
            for kind in ("keycloak", "postgres"):
                ok, said = self._recorder(c, d, f"down-{kind}-{c['id']}", ["scale", kind, standby, "0", "--wait", "300"],
                                          "scaled", leave=False)
                if not ok:
                    problems.append(f"{d.slots[standby][kind]} not back to 0: {said}")
            for kind, what in (("keycloak", "deployment"), ("postgres", "statefulset")):
                workload = self._read(lambda: self.kube.workload(d.namespace, what, d.slots[standby][kind]))
                replicas = int(((workload or {}).get("spec") or {}).get("replicas") or 0)
                if replicas and not any(d.slots[standby][kind] in p for p in problems):
                    problems.append(f"{d.slots[standby][kind]} reads {replicas} replica(s), not 0")
        self._step("undo", "failed" if problems else "done", "; ".join(problems))
        ended = self._end_freeze(c)
        with self.lock:
            if problems or not ended:
                c["state"] = "undo-failed"
                c["why"] += "; " + "; ".join(problems + ([] if ended else ["the freeze did not end"]))
                self._write()
                return
        self._end(c, "cancelled" if c.get("cancelled_by") else "failed")

    def _undo_broke(self, c: dict[str, Any], d: Declaration, why: str) -> None:
        """An error while going back: the switch is left for a person to put right and end, and holds
        nothing: `stuck` while the Service may serve the candidate, else `undo-failed` (review AZ2)."""
        self.log(f"convergence: switch {c['id']}: going back: {why}")
        with self.lock:
            moved = "switch" in c["steps"] and c["steps"].get("serve-back", {}).get("state") != "done"
            c["state"] = "stuck" if moved else "undo-failed"
            c["why"] += f"; going back stopped ({why}): put the standby back to 0"
            if moved:
                c["why"] += f" and Service keycloak on slot {c['from']}"
            c["why"] += " by hand, and Unfreeze"
            self._write()

    def _read(self, read: Callable[[], Any]) -> Any:
        """One read of the cluster, asked again after a failure; the last failure raised after MISSES."""
        for missed in range(1, MISSES + 1):
            try:
                return read()
            except Exception:  # noqa: BLE001 - asked again, then raised
                if missed == MISSES:
                    raise
                self.sleep(self.follow)

    def _serves(self, d: Declaration) -> str:
        """The slot Service keycloak selects now, or "" when it can't be read."""
        try:
            service = self._read(lambda: self.kube.service(d.namespace, "keycloak")) or {}
        except Exception:  # noqa: BLE001 - read as no slot
            return ""
        return str(((service.get("spec") or {}).get("selector") or {}).get(SLOT_KEY, ""))

    def _end(self, c: dict[str, Any], state: str) -> None:
        with self.lock:
            c.update(state=state, ended_at=_iso(self.clock()))
            self.ended.append(c)
            self.current = None
            self._write()
        self.log(f"convergence: switch {c['id']}: {state}")

    # --- The steps

    def _freeze(self, c: dict[str, Any], d: Declaration) -> None:
        mine = self.freezes.current
        if "freeze" not in c and mine is not None and mine.get("owner") == c["id"]:
            with self.lock:  # made just before an engine's restart
                c["freeze"] = mine["id"]
                self._write()
        if "freeze" not in c:
            self._step("freeze", "started")
            made = self.freezes.freeze(c["repository"], max(1, int((c["until_at"] - self.clock()) // 60)),
                                       f"switch {c['id']}: {c['reason']}", c["by"], owner=c["id"], most=d.max_minutes)
            with self.lock:
                c["freeze"] = made["id"]
                self._write()
        state = self._freeze_state(c)
        while state == "freezing":
            self.sleep(self.follow)
            state = self._freeze_state(c)
        if state != "frozen":
            raise Failed(f"not frozen: the freeze is {state}")
        self._step("freeze", "done", f"freeze {c['freeze']}")

    def _freeze_state(self, c: dict[str, Any]) -> str:
        f = self.freezes.current
        if f is not None and f["id"] == c.get("freeze"):
            return str(f["state"])
        ended = next((e for e in reversed(self.freezes.ended) if e["id"] == c.get("freeze")), None)
        return str(ended["state"]) if ended else "gone"

    def _end_freeze(self, c: dict[str, Any]) -> bool:
        if "freeze" not in c:
            return True
        state = self._freeze_state(c)
        if state in ("frozen", "unfreeze-failed"):
            self.freezes.unfreeze(c["freeze"], c["by"], owner=c["id"])
            state = self._freeze_state(c)
        while state in ("freezing", "unfreezing"):
            self.sleep(self.follow)
            state = self._freeze_state(c)
        return state not in ("frozen", "unfreeze-failed")

    def _seed(self, c: dict[str, Any], d: Declaration) -> None:
        self._step("seed", "started")
        standby, serving = c["to"], c["from"]
        self._must(c, d, f"up-postgres-{c['id']}", ["scale", "postgres", standby, "1", "--wait", "600"], "scaled")
        if "seeded_at" not in c:
            with self.lock:
                c["seeded_at"] = _iso(self.clock())
                self._write()
        said = self._must(c, d, f"seed-{c['id']}", ["copy"], "seeded", seed=True)
        self._step("seed", "done", said)

    def _migrate(self, c: dict[str, Any], d: Declaration) -> None:
        self._step("migrate", "started")
        said = self._must(c, d, f"up-keycloak-{c['id']}", ["scale", "keycloak", c["to"], "1", "--wait", "1500"],
                          "scaled")
        self._step("migrate", "done", said)

    def _judged(self, c: dict[str, Any], d: Declaration, name: str) -> str:
        args = ["judge", "--serving", c["from"], "--candidate", c["to"], "--seeded-at", c["seeded_at"]]
        version = c["versions"].get(c["to"], "")
        if version:
            args += ["--version", version]
        said = self._must(c, d, name, args, "passed")
        lost = next((line.split(": ", 1)[1] for line in c["lines"].get(name, []) if line.startswith("lost: ")), "")
        if lost:
            with self.lock:
                c["lost"] = lost
                self._write()
        return said

    def _judge(self, c: dict[str, Any], d: Declaration) -> None:
        self._step("judge", "started")
        self._judged(c, d, f"judge-{c['id']}")
        model = self._must(c, d, f"model-{c['id']}", ["report"], "reported", seed=True)
        found = next((line.split(": ", 1)[1] for line in c["lines"].get(f"model-{c['id']}", [])
                      if line.startswith("report: ")), "")
        wanted = c["versions"].get(c["to"], "")
        if wanted and found != wanted:
            raise Failed(f"the copy's migration model is {found or 'not known'}, not {wanted}")
        pods = self.kube.selected(d.namespace, {"app": "keycloak", SLOT_KEY: c["to"]})
        if not pods:
            raise Failed(f"{d.slots[c['to']]['keycloak']} has no pod")
        pod = pods[-1]
        restarts = sum(int(s.get("restartCount") or 0) for s in (pod.get("status") or {}).get("containerStatuses") or [])
        if restarts:
            raise Failed(f"{d.slots[c['to']]['keycloak']} restarted {restarts} time(s): its earlier log is gone")
        log = self.kube.pod_log(d.namespace, pod["metadata"]["name"], "keycloak")
        members = cluster_size(log)
        if members != 1:  # review AU1: a seeded copy must never join the serving slot's cluster
            raise Failed(f"the candidate's cluster has {members or 'no'} member(s) in its last view, not 1")
        bad = errors(log, d.allowed_errors)
        if bad:
            raise Failed("the candidate logged ERROR lines: " + ", ".join(f"{n} from {k}" for k, n in sorted(bad.items())))
        self._step("judge", "done", f"passed; migration model {found or model}; a cluster of one; no ERROR")

    def _realm(self, c: dict[str, Any], d: Declaration) -> None:
        self._step("realm", "started")
        name = f"realm-{c['id']}"
        if self.kube.job(d.namespace, name) is None:
            live = self.kube.job(d.namespace, d.realm_job)
            if live is None:
                raise Failed(f"Job {d.realm_job} is not in {d.namespace}: its copy can't be made")
            # In-cluster Service, as the live realm Job's own KEYCLOAK_URL (http://keycloak:8080): Keycloak
            # serves plain HTTP inside the namespace, and TLS ends at the ingress.
            url = f"http://{d.slots[c['to']]['keycloak']}:8080"  # NOSONAR python:S5332 - in-cluster, as above
            self.kube.create(realm_copy(live, name, url))
        ok, said = self._follow(c, d.namespace, name, "", complete_is_enough=True)
        if not ok:
            raise Failed(f"the realm Job on the candidate: {said}")
        self._judged(c, d, f"judge-again-{c['id']}")
        self._step("realm", "done", "the realm job removed nothing")

    def _switch(self, c: dict[str, Any], d: Declaration) -> None:
        """Journaled as started by _run. Done only once the Service reads the new slot and the public
        address answers; anything else goes back, Service first (_undo)."""
        ok, said = self._recorder(c, d, f"serve-{c['id']}", ["serve", c["to"]], "serving")
        wrong = "" if ok else f"the Service was not moved ({said})"
        if not wrong and self._serves(d) != c["to"]:
            wrong = f"Service keycloak does not read slot {c['to']}"
        wrong = wrong or self._public(d)
        if wrong:
            self._step("switch", "failed", wrong)
            raise Failed(wrong)
        self._step("switch", "done", f"Service keycloak selects slot {c['to']}")

    def _public(self, d: Declaration) -> str:
        """"" once each realm's issuer and keys answer at the public address, else what did not, after
        PUBLIC_TRIES reads: for a second or so the old slot may still answer, or the new one start slowly."""
        wrong = ""
        for _ in range(PUBLIC_TRIES):
            self.sleep(PUBLIC_WAIT)
            wrong = self._public_once(d)
            if not wrong:
                break
        return wrong

    def _public_once(self, d: Declaration) -> str:
        for realm in d.realms:
            try:
                issuer = (self.public(f"{d.public}/realms/{realm}/.well-known/openid-configuration") or {}).get("issuer")
                keys = (self.public(f"{d.public}/realms/{realm}/protocol/openid-connect/certs") or {}).get("keys")
            except Exception as e:  # noqa: BLE001 - said
                return f"{d.public} did not answer for realm {realm} ({type(e).__name__})"
            if not issuer or not isinstance(keys, list):
                return f"{d.public} gave no issuer or key set for realm {realm}"
        return ""

    def _archive(self, c: dict[str, Any], d: Declaration) -> None:
        self._step("archive", "started")
        ok, said = self._recorder(c, d, f"archive-{c['id']}", ["archive", c["to"]], "archiving")
        if not ok:  # red, not stuck: the switch stands, and declare and unfreeze go on
            why = (f"ConfigMap {d.configmap} was not moved to slot {c['to']} ({said}), so the new slot does not "
                   f"archive: run `switch.py archive {c['to']}` by hand, as account {d.account}")
            with self.lock:
                c["why"] = why
            self._step("archive", "failed", why)
            return
        end = self.clock() + ARCHIVE_SECONDS
        why = ""
        while self.clock() < end:
            pods = self.kube.selected(d.namespace, {"statefulset.kubernetes.io/pod-name": f"{d.slots[c['to']]['postgres']}-0"})
            log = self.kube.pod_log(d.namespace, pods[-1]["metadata"]["name"], "wal-g") if pods else ""
            why = archived(log, c["to"])
            if not why:
                self._step("archive", "done", f"slot {c['to']} archives and has a base backup")
                return
            if why.startswith("fail: "):
                break
            self.sleep(max(self.follow, 30.0))
        # Red, not undone: the switch stands, and the backup need names it. Declare and unfreeze go on.
        with self.lock:
            c["why"] = f"slot {c['to']} serves, but its archive is not confirmed: {why.removeprefix('fail: ')}"
        self._step("archive", "failed", why.removeprefix("fail: "))

    def _declare(self, c: dict[str, Any], d: Declaration) -> None:
        """The pull request that records the new slot, opened now if state.json is free; tick takes it
        on, and opens it if it could not be opened now. It doesn't hold the freeze (review AU4)."""
        if "pull" in c:  # opened before a restart: never proposed twice (review AX5)
            return
        self._step("declare", "started")
        self._open(c, d)

    def _open(self, c: dict[str, Any], d: Declaration) -> None:
        if not self.changes.take_file(_taken(c)):
            self._step("declare", "waiting", "state.json is being changed by someone else: tried again each minute")
            return
        try:
            state = d.state
            whole, text = self.pulls.state(state, "main")
            name = d.repository.split("/", 1)[1]
            variables = ((whole.get("repos") or {}).get(name) or {}).get("variables") or {}
            if variables.get(d.variable) != c["from"]:
                raise Failed(f"release-state's {d.variable} is {variables.get(d.variable)!r} on main, not {c['from']!r}")
            whole["repos"][name]["variables"] = {**variables, d.variable: c["to"]}
            made = self.pulls.github.propose(
                state, f"{SETTINGS}switch-{name}-{c['id']}",
                f"{name}: {d.variable} {c['from']} -> {c['to']} (switch {c['id']})",
                json.dumps(whole, indent=2, ensure_ascii=False) + "\n", _body(c, d, self.site),
                blob_sha(text.encode("utf-8")))
        except Failed as e:
            self.changes.leave_file()
            self._declare_failed(c, str(e))
            return
        except Exception as e:  # noqa: BLE001 - tried again next minute
            self.changes.leave_file()
            self._step("declare", "waiting", f"not opened ({type(e).__name__}): tried again each minute")
            return
        if made.get("status") != "opened":
            self.changes.leave_file()
            self._step("declare", "waiting", "main moved while it was made: tried again each minute")
            return
        with self.lock:
            c["pull"] = {"number": made["number"], "url": made["url"], "branch": made["branch"]}
            c["state_repository"] = state
        self._step("declare", "pending", f"pull request {made['url']}: merged once its checks pass")

    def _declare_failed(self, c: dict[str, Any], why: str) -> None:
        with self.lock:
            c.pop("pull", None)
            c["steps"]["declare"] = {"state": "failed", "at": _iso(self.clock()), "said": why}
            c["why"] = f"not recorded in release-state: {why}. Until it is, auth's deploys refuse; Declare again opens a new one"
            self._write()

    def _unfreeze(self, c: dict[str, Any], d: Declaration) -> None:
        self._step("unfreeze", "started")
        if self._end_freeze(c):
            self._step("unfreeze", "done")
        else:  # red, and the declaration goes on (review AX5): the switch no longer holds the freeze
            said = f"the freeze {c['freeze']} did not end: Unfreeze it in the console"
            with self.lock:  # after a failed archive's why, not over it
                c["why"] = f"{c['why']}; {said}" if c.get("why") else said
            self._step("unfreeze", "failed", said)
        with self.lock:  # the declare step's pull request is merged by tick, from now on
            c["state"] = "declare-pending"
            self._write()

    def declare_step(self) -> None:
        """Each tick: the declare pull request opened, or taken one step on, until merged."""
        with self.lock:
            c = self.current
            if c is None or c["state"] != "declare-pending" or c["steps"].get("declare", {}).get("state") == "failed":
                return
        d = self.declared().get(c["repository"])
        if d is None:
            return
        if "pull" not in c:
            self._open(c, d)
            return
        name = d.repository.split("/", 1)[1]

        def differs(head: dict[str, Any], main: dict[str, Any]) -> str:
            repo = (main.get("repos") or {}).get(name) or {}
            variables = repo.get("variables") or {}
            if variables.get(d.variable) != c["from"]:
                return f"{d.variable} on main is no longer {c['from']}"
            want = {**main, "repos": {**main["repos"], name: {**repo, "variables": {**variables, d.variable: c["to"]}}}}
            return "" if head == want else f"it changes more than {d.variable}"
        went = self.pulls.step(c["state_repository"], c["pull"], differs, must=(VALID,))
        if not went.state:
            return
        self.changes.leave_file()
        if went.state == "merged":
            self._step("declare", "done", f"merged as {went.sha[:12]}")
            self._end(c, "switched")
        else:
            self._declare_failed(c, went.said or "its pull request was closed")

    def declare_again(self, switch_id: str, by: str) -> None:
        with self.lock:
            c = self.current
            if (c is None or c["id"] != switch_id or c["state"] != "declare-pending"
                    or c["steps"].get("declare", {}).get("state") != "failed"):
                raise Refused("there is nothing to declare again")
            c["steps"]["declare"] = {"state": "waiting", "at": _iso(self.clock()), "said": f"asked again by {by}"}
            c["why"] = ""
            self._write()

    # --- Jobs

    def _must(self, c: dict[str, Any], d: Declaration, name: str, args: list[str], wanted: str,
              seed: bool = False) -> str:
        ok, said = (self._seed_job if seed else self._recorder)(c, d, name, args, wanted)
        if not ok:
            raise Failed(f"{name}: {said}")
        return said

    def _recorder(self, c: dict[str, Any], d: Declaration, name: str, args: list[str], wanted: str,
                  leave: bool = True) -> tuple[bool, str]:
        frozen = self.freezes.declared()[c["repository"]]
        secret_name, key, env = frozen.secret
        if self.kube.job(d.namespace, name) is None:
            self.kube.create(command_manifest(
                name, d.namespace, d.account, frozen.image, ["python", SCRIPT, *args],
                [{"name": env, "valueFrom": {"secretKeyRef": {"name": secret_name, "key": key}}}],
                JOB_SECONDS, LABELS))
        return self._follow(c, d.namespace, name, wanted, leave=leave)

    def _seed_job(self, c: dict[str, Any], d: Declaration, name: str, args: list[str], wanted: str) -> tuple[bool, str]:
        if self.kube.job(d.namespace, name) is None:
            env = [{"name": "SEED_FROM", "value": d.slots[c["from"]]["postgres"]},
                   {"name": "SEED_TO", "value": d.slots[c["to"]]["postgres"]},
                   {"name": "SEED_TO_SLOT", "value": c["to"]},
                   {"name": "PGBACKUP_ACTIVE_FILE", "value": f"{SLOT_FILE}/active"},
                   {"name": "SEED_DATABASE", "value": d.database}, {"name": "PGUSER", "value": d.database_user},
                   {"name": "PGPASSWORD", "valueFrom": {"secretKeyRef": {"name": d.database_secret[0],
                                                                         "key": d.database_secret[1]}}},
                   {"name": "SEED_EMPTY", "value": " ".join(d.seed_empty)},
                   {"name": "SEED_REPORT", "value": d.model_query}]
            manifest = command_manifest(name, d.namespace, d.account, d.seed, [SEED, *args], env, JOB_SECONDS, LABELS)
            spec = manifest["spec"]["template"]["spec"]
            spec["volumes"].append({"name": "slot", "configMap": {"name": d.configmap}})
            spec["containers"][0]["volumeMounts"].append({"name": "slot", "mountPath": SLOT_FILE, "readOnly": True})
            self.kube.create(manifest)
        return self._follow(c, d.namespace, name, wanted)

    def _follow(self, c: dict[str, Any], namespace: str, name: str, wanted: str,
                complete_is_enough: bool = False, leave: bool = True) -> tuple[bool, str]:
        """A Job to its end. With `leave`, a run cancelled or past its end before the Service's move
        leaves it at the next look (`left`): going back waits for it then."""
        deadline = self.clock() + JOB_SECONDS + 300
        with self.lock:
            c["jobs"][name] = "running"
            self._write()
        while True:
            job = self._read(lambda: self.kube.job(namespace, name))
            if job is None:
                return self._job_end(c, name, False, f"Job {name} is gone")
            conditions = {x.get("type") for x in (job.get("status") or {}).get("conditions") or []
                          if x.get("status") == "True"}
            if conditions & {"Complete", "Failed"}:
                break
            if self.clock() > deadline:
                return self._job_end(c, name, False, f"Job {name} did not end in time")
            if leave and "switch" not in c["steps"] and (c.get("cancelled_by") or self.clock() > c["until_at"]):
                with self.lock:
                    c["jobs"][name] = "left"
                    self._write()
                return False, "left running: " + (
                    f"cancelled by {c['cancelled_by']}" if c.get("cancelled_by") else f"past its end at {c['until']}")
            self.sleep(self.follow)
        try:
            output = self.kube.logs(namespace, name)
        except Exception as e:  # noqa: BLE001 - judged without its lines
            output = f"(no output: {type(e).__name__})"
        lines = [line for line in output.splitlines()
                 if line.startswith(("step: ", "verdict: ", "lost: ", "report: ", "changed: "))][-40:]
        with self.lock:
            c["lines"][name] = lines
        if complete_is_enough:
            return self._job_end(c, name, "Complete" in conditions, "" if "Complete" in conditions else "its Job failed")
        said = verdict(output)
        if "Failed" in conditions or said.split(" ", 1)[0] != wanted:
            return self._job_end(c, name, False, said or "its Job failed with no verdict")
        return self._job_end(c, name, True, said)

    def _job_end(self, c: dict[str, Any], name: str, ok: bool, said: str) -> tuple[bool, str]:
        with self.lock:
            c["jobs"][name] = "done" if ok else "failed"
            self._write()
        return ok, said

    # --- Each round

    def tick(self) -> None:
        """The need of each declared repository; a switch's declare pull request one step on."""
        waiting = {}
        for repository, d in self.declared().items():
            try:  # first, and whatever else can't be read (review BJ2)
                fallback = self.fallback(d)
            except Exception as e:  # noqa: BLE001 - looked at again next time
                self.log(f"convergence: switch: {repository}: fall-back not read ({type(e).__name__})")
                fallback = ""
            if fallback:
                waiting[repository] = {"unit": d.unit, "summary": f"{fallback[0].upper()}{fallback[1:]}."}
            try:
                serving = self.declared_slot(d)
                if serving not in d.slots:
                    continue
                standby = next(s for s in d.slots if s != serving)
                images = {s: self._image(self.kube.workload(d.namespace, "deployment", d.slots[s]["keycloak"]) or {})
                          for s in d.slots}
                versions = {s: self.version_of(repository, images[s]) for s in d.slots}
            except Exception as e:  # noqa: BLE001 - looked at again next time
                self.log(f"convergence: switch: {repository}: not read ({type(e).__name__})")
                continue
            if versions[standby] and versions[serving] and newer(versions[standby], versions[serving]):
                # Only a newer one: after a switch the old slot keeps the older version until it is rebuilt
                summary = (f"Keycloak {versions[standby]} waits in slot {standby}; slot {serving} serves "
                           f"{versions[serving]}. Switch it in the console's Jobs area ({self.site}).")
                waiting[repository] = {"unit": d.unit, "summary": f"{summary} {fallback[:1].upper()}{fallback[1:]}"
                                                                  f"{'.' if fallback else ''}".strip()}
        self.waiting = waiting
        try:
            self.declare_step()
        except Exception as e:  # noqa: BLE001 - looked at again next time
            self.log(f"convergence: switch: declare: {type(e).__name__}: {e}")

    def watched(self, repository: str) -> dict[str, Any] | None:
        """The switch whose old slot may be keeping WAL: the unit's current or last one, from its archive
        step on (ConfigMap slot moved, so the old slot stops archiving), whatever its state (review BG1)."""
        c = self.current
        if c is not None and c["repository"] == repository:
            return c if "archive" in c["steps"] else None
        row = next((r for r in reversed(self.ended) if r["repository"] == repository), None)
        return row if row is not None and "archive" in row["steps"] else None

    def fallback(self, d: Declaration) -> str:
        """The old slot after a switch: the WAL its PostgreSQL keeps, read from its sidecar and journaled,
        and the fall-back ended (both to 0) once it grew past the limit or gave no size for
        FALLBACK_BLIND. A read that fails is no size, never an end of the watch (review BJ1, BJ2).
        What a person must know, else ""."""
        with self.lock:
            row = self.watched(d.repository)
            if row is None:
                return ""
            now = self.clock()
            f = row.setdefault("fallback", {"state": "up", "since": _iso(now), "since_at": now, "most": d.fallback_wal_mb})
            looked = self.looked.setdefault(row["id"], now)  # blind time counts from this engine's first look
        if f["state"] == "ended":
            return ""
        old = d.slots[row["from"]]
        serving = self._serves(d)  # "" when it can't be read: then nothing is concluded from it
        said = []
        archiving = row["steps"].get("archive", {}).get("state") == "started"
        if serving and not (serving == row["to"] and archiving):  # the sidecar reads ConfigMap slot a minute late
            size = self._quietly(lambda: self._standby_bytes(d, serving))
            if size is not None:  # it serves and archives nothing: reported, never scaled
                said.append(f"slot {serving} serves but its sidecar says standby, and its PostgreSQL keeps "
                            f"{size // MB} MB of WAL: ConfigMap {d.configmap} must name it (`switch.py archive {serving}`)")
        if f["state"] == "left":
            return "; ".join(said)
        if serving and serving != row["to"]:
            self._fallback_is(row, "left", why=f"Service keycloak selects slot {serving}, not {row['to']}: not watched")
            return "; ".join(said)
        if f["state"] == "ending":
            with self.lock:
                if not self.ending:  # its Jobs are followed again, as after a restart (review BJ3)
                    self._start_ending(row, d)
            f = row["fallback"]
            minutes = int((now - f.get("ending_at", now)) // 60)
            if f["state"] == "ending" and minutes > FALLBACK_BLIND // 60:
                said.append(f"the fall-back in slot {row['from']} has been ending for {minutes} minutes "
                            f"({f.get('error') or f.get('why', '')}): scale {old['keycloak']} and {old['postgres']} "
                            "to 0 by hand")
            return "; ".join(said)
        replicas = self._quietly(lambda: [int((((self._read(lambda k=k, n=n: self.kube.workload(d.namespace, k, n)) or {})
                                                .get("spec") or {}).get("replicas") or 0))
                                          for k, n in (("deployment", old["keycloak"]), ("statefulset", old["postgres"]))])
        if replicas is not None and not any(replicas):
            self._fallback_is(row, "ended", why="at 0 replicas: a deploy or a person ended it")
            return "; ".join(said)
        size = self._quietly(lambda: self._standby_bytes(d, row["from"]))
        if size is not None:
            mb = size // MB
            # PostgreSQL may keep up to max_wal_size (1 GB) for itself, so the growth counts; a late first
            # look may already hold some growth, so the start is at most that much
            start = f.get("start_mb", min(mb, START_MOST_MB))
            if "start_mb" not in f or abs(mb - f.get("mb", mb)) >= NOTE_MB or now - f.get("noted_at", 0) >= 3600:
                self._fallback_is(row, f["state"], mb=mb, start_mb=start, sized_at=now, noted_at=now)
            else:
                with self.lock:
                    f["sized_at"] = now
            over = mb - start > d.fallback_wal_mb and f"its WAL grew by {mb - start} MB, past {d.fallback_wal_mb} MB"
        else:
            blind = now - max(f.get("sized_at", f["since_at"]), looked)
            over = blind > FALLBACK_BLIND and f"no size from its sidecar for {int(blind // 60)} minutes"
        f = row["fallback"]
        if f["state"] == "failed":
            said.append(f"the fall-back in slot {row['from']} keeps {f.get('mb', '?')} MB of WAL and was not ended "
                        f"({f.get('why', '')}): scale {old['keycloak']} and {old['postgres']} to 0 by hand")
        elif over:
            self._fallback_is(row, "ending", why=over, ending_at=now)
            self.log(f"convergence: switch {row['id']}: the fall-back in slot {row['from']}: {over}: ended")
            with self.lock:
                self._start_ending(row, d)
        return "; ".join(said)

    def _quietly(self, read: Callable[[], Any]) -> Any:
        """A read of the cluster, None when it fails (after _read's tries): said in the engine's log."""
        try:
            return read()
        except Exception as e:  # noqa: BLE001 - no answer is no size
            self.log(f"convergence: switch: fall-back: not read ({type(e).__name__})")
            return None

    def _standby_bytes(self, d: Declaration, slot: str) -> int | None:
        """The WAL a slot's PostgreSQL keeps when its sidecar says standby in the last FRESH (review BG2)."""
        name = d.slots[slot]["postgres"]
        pods = self._read(lambda: self.kube.selected(d.namespace, {"statefulset.kubernetes.io/pod-name": f"{name}-0"}))
        if not pods:
            return None
        return wal_bytes(self._read(lambda: self.kube.pod_log(d.namespace, pods[-1]["metadata"]["name"], "wal-g", FRESH)))

    def _start_ending(self, row: dict[str, Any], d: Declaration) -> None:
        self.ending = row["id"]
        self._spawn(lambda: self._end_fallback(row, d))

    def _fallback_is(self, row: dict[str, Any], state: str, **kept: Any) -> None:
        with self.lock:
            row["fallback"] = {**row.get("fallback", {}), **kept, "state": state, "at": _iso(self.clock())}
            self._write()

    def _end_fallback(self, row: dict[str, Any], d: Declaration) -> None:
        """The old slot's Keycloak, then its PostgreSQL, to 0, each tried FALLBACK_TRIES times under its own
        Job name and each Job followed to its end; PostgreSQL even when Keycloak failed, since that alone
        stops the growth (review BG4). An error (a read, a Job not made) leaves it `ending`, and the next
        round follows the same Jobs (review BJ3); one put at 0 by hand meanwhile is done."""
        problems, errors = [], []
        try:
            for kind, what in (("keycloak", "deployment"), ("postgres", "statefulset")):
                workload = d.slots[row["from"]][kind]
                try:
                    said, done = "", False
                    for attempt in range(1, FALLBACK_TRIES + 1):
                        name = f"fallback-{kind}-{row['id']}-{attempt}"
                        if attempt == 1 and self._read(lambda n=name: self.kube.job(d.namespace, n)) is None and not int(
                                (((self._read(lambda: self.kube.workload(d.namespace, what, workload)) or {})
                                  .get("spec") or {}).get("replicas") or 0)):
                            done = True  # at 0 already, and no Job of ours acts on it
                            break
                        done, said = self._recorder(row, d, name, ["scale", kind, row["from"], "0", "--wait", "300"],
                                                    "scaled", leave=False)
                        if done:
                            break
                    if not done:
                        problems.append(f"{workload} not at 0 after {FALLBACK_TRIES} tries: {said}")
                except Exception as e:  # noqa: BLE001 - tried again next round, the other workload still now
                    errors.append(f"{workload}: {type(e).__name__}: {e}")
        except BaseException:  # the engine stops: still `ending`, and a restart follows the same Jobs
            self.ending = ""
            raise
        if errors:
            self._fallback_is(row, "ending", error="; ".join(errors))
        elif problems:
            self._fallback_is(row, "failed", why="; ".join(problems), error="")
        else:
            self._fallback_is(row, "ended", why=f"{row['fallback'].get('why', '')}: scaled to 0", error="")
        self.ending = ""  # only once its state is written: a switch waits for it (review BG3)

    def loop(self, stop: threading.Event, every: float = 60.0) -> None:  # pragma: no cover - the pod's thread
        while not stop.wait(every):
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 - looked at again next time
                self.log(f"convergence: switch: {type(e).__name__}: {e}")

    # --- What the page shows

    def view_one(self, c: dict[str, Any]) -> dict[str, Any]:
        return {k: c[k] for k in ("id", "repository", "unit", "by", "reason", "at", "until", "ended_at", "state", "from",
                                   "to", "versions", "seeded_at", "lost", "why", "pull", "freeze", "fallback")
                if k in c} | {
            "kind": KIND, "steps": {k: dict(v) for k, v in c["steps"].items()}, "jobs": dict(c["jobs"]),
            "lines": {k: list(v) for k, v in c["lines"].items()}, "cancelled": bool(c.get("cancelled_by")),
            "forward": forward(c)}

    def view(self) -> dict[str, Any]:
        declared = self.declared()
        with self.lock:
            return {"declared": {r: {"unit": d.unit, "max_minutes": d.max_minutes, "slots": sorted(d.slots)}
                                 for r, d in declared.items()},
                    "waiting": dict(self.waiting),
                    "current": self.view_one(self.current) if self.current else None,
                    "ended": [self.view_one(c) for c in reversed(self.ended[-20:])], "problem": self.problem}

    def job(self) -> dict[str, Any]:
        """The job as the catalogue lists it."""
        view = self.view()
        declared, current = view["declared"], view["current"]
        blocked = ("" if declared else f"No state repository declares a switch ({FILE}).") or (
            f"Switch {current['id']} is not over: wait for it, or end it." if current else "")
        options = [{"value": r, "label": d["unit"], "max": {}} for r, d in sorted(declared.items())]
        return {"id": JOB, "title": "Switch Keycloak to the other slot", "area": "jobs", "permission": PERMISSION,
                "help": "Copies the frozen database to the standby slot, lets its Keycloak migrate the copy, compares "
                        "the two, and moves sign-in there. Before the move, any failure puts everything back.",
                "words": ["slot", "keycloak", "upgrade", "switch", "auth"], "care": "danger", "cancel": "undoes",
                "when": "", "next": "", "blocked": blocked,
                "asks": [{"name": "repository", "kind": "choice", "label": "Of", "help": "", "options": options},
                         {"name": "reason", "kind": "text", "label": "Why", "max": 200,
                          "help": "One line, kept in the journal and in release-state's pull request."}],
                "question": {"title": "Switch {repository} to the other slot?", "confirm": "Switch",
                             "lines": ["Account changes are frozen for the whole switch (an hour at most); sign-in "
                                       "goes on.",
                                       "Accounts made while it runs are lost by the switch: the page counts them.",
                                       "Until the Service moves you can cancel, and the standby goes back to 0. "
                                       "From then on it goes forward.",
                                       "The old slot stays as it is, the way back, until the next deploy or until its "
                                       "PostgreSQL has kept fallback_wal_mb more WAL (1024 MB: about an hour if it "
                                       "writes each minute); then it is scaled to 0."],
                             "note": "The journal says why: {reason}"}}

    def end(self, switch_id: str, by: str) -> None:
        """A person's word that what a stuck switch left is put right by hand: it ends, so the next can start."""
        with self.lock:
            c = self.current
            if c is None or c["id"] != switch_id or c["state"] not in ("stuck", "undo-failed"):
                raise Refused("only a stuck switch is ended by hand")
            c["ended_by"] = by
        if "pull" in c:  # its pull request goes too, and state.json is given back (review AX5)
            self.pulls.close(c["state_repository"], c["pull"])
            self.changes.leave_file()
        self._end(c, "ended")


KIND = "switch"
JOB = "switch.start"
PERMISSION = "maintenance-operate"
NAMES = {"freeze": "Freeze account changes", "seed": "Copy the database to the standby",
         "migrate": "Start the standby's Keycloak (it migrates the copy)", "judge": "Compare the two slots",
         "realm": "Run the realm job on the standby, compare again", "switch": "Move Service keycloak",
         "serve-back": "Move Service keycloak back", "archive": "See the new slot archive",
         "declare": "Record the slot in release-state", "unfreeze": "Unfreeze", "undo": "Put the standby back to 0"}
RUN = {"switching": ("running", "Switching"), "declare-pending": ("running", "Switched: release-state's pull request "
                                                                             "is not merged yet"),
       "stuck": ("failed", "Stuck: it can't go back from here; put right what it says, then end it"),
       "undo-failed": ("failed", "Not put back: put right what it says, then end it"),
       "switched": ("done", "Switched"), "failed": ("failed", "Failed, put back"), "cancelled": ("stopped", "Cancelled"),
       "ended": ("failed", "Ended by hand")}
STEP_STATES = {"done": "done", "undone": "done", "started": "running", "pending": "running", "waiting": "running",
               "failed": "failed"}


def run_of(c: dict[str, Any]) -> dict[str, Any]:
    """A switch as the console shows it among the runs (operations.py), from Switches.view_one."""
    state, step = RUN[c["state"]]
    steps = [{**v, "name": NAMES.get(k, k), "state": STEP_STATES.get(v["state"], "running")} for k, v in c["steps"].items()]
    if c["state"] == "switching":
        now = next((s for s in reversed(steps) if s["state"] == "running"), None)
        step = now["name"] if now else step
        step = f"Cancelling: {step}" if c["cancelled"] else step
    can = []
    if c["state"] == "switching" and not c["forward"] and not c["cancelled"]:
        can.append({"do": "cancel", "title": "Cancel"})
    if c["state"] == "declare-pending" and c["steps"].get("declare", {}).get("state") == "failed":
        can.append({"do": "declare", "title": "Declare again"})
    if c["state"] in ("stuck", "undo-failed"):
        can.append({"do": "end", "title": "It is put right: end it"})
    lost = f"Lost by the switch: {c['lost']}. " if c.get("lost") else ""
    versions = c.get("versions") or {}
    note = (f"Slot {c['from']} ({versions.get(c['from']) or '?'}) to slot {c['to']} ({versions.get(c['to']) or '?'}). "
            f"{lost}A deploy ends the way back to slot {c['from']}.")
    return {"id": f"{KIND}:{c['id']}", "kind": KIND, "area": "jobs", "permission": PERMISSION, "action": JOB,
            "about": [c["repository"]], "title": f"Switch of {c['unit']}", "state": state, "step": step,
            "steps": steps, "by": c["by"], "reason": c["reason"], "since": c["at"], "expected_end": c["until"],
            "ended_at": c.get("ended_at"), "why": c.get("why", ""), "note": note,
            "journal": (c.get("pull") or {}).get("url") or "/switches", "can": can}


def _taken(c: dict[str, Any]) -> str:
    return f"switch {c['id']} is recording the new slot in the same file: try again in a minute or two"


def _body(c: dict[str, Any], d: Declaration, site: str) -> str:
    reason = c["reason"].replace("`", "'")
    return (f"The slot switch `{c['id']}`, started in the console by `{c['by']}`, moved Service keycloak of "
            f"`{d.namespace}` from slot {c['from']} to slot {c['to']} ({site}).\n\nWhy: `{reason}`\n\n"
            f"This records it, so that the repository's deploys render the slot that serves; until it merges they "
            f"refuse. It changes `{d.variable}` alone, and the engine merges it once its checks pass.\n")

def realm_copy(live: dict[str, Any], name: str, url: str) -> dict[str, Any]:
    """The live realm Job, as a new Job against the candidate (review AU5): its own account and
    secrets, KEYCLOAK_URL the candidate's Service, the import cache off (config-cli skips an import
    whose checksum the seeded copy holds), labelled freezer (the frozen NetworkPolicy admits it), and
    without what Kubernetes added or the deploy's run-on-deploy label (sustenaut-deploy would delete it)."""
    spec = json.loads(json.dumps((live.get("spec") or {}).get("template") or {}))
    labels = {k: v for k, v in (spec.get("metadata") or {}).get("labels", {}).items()
              if k not in ("controller-uid", "batch.kubernetes.io/controller-uid", "job-name",
                           "batch.kubernetes.io/job-name", "sustenaut.eu/run-on-deploy")}
    spec["metadata"] = {"labels": {**labels, **LABELS}}
    for container in (spec.get("spec") or {}).get("containers") or []:
        env = [e for e in container.get("env") or [] if e.get("name") not in ("KEYCLOAK_URL", "IMPORT_CACHE_ENABLED")]
        container["env"] = [*env, {"name": "KEYCLOAK_URL", "value": url}, {"name": "IMPORT_CACHE_ENABLED", "value": "false"}]
    return {"apiVersion": "batch/v1", "kind": "Job",
            "metadata": {"name": name, "namespace": (live.get("metadata") or {}).get("namespace", ""),
                         "labels": {"app.kubernetes.io/managed-by": "convergence-engine"}},
            "spec": {"backoffLimit": 0, "activeDeadlineSeconds": JOB_SECONDS, "ttlSecondsAfterFinished": 86400,
                     "template": spec}}
