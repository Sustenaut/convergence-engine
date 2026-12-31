"""A round: every service walked once, one after another, then the next round
`every_seconds` after this one started.

Before each round the state repositories are refreshed (the service list may have
changed), then each owner's zones repository, then each service's clone before its
walk. A service whose clone or walk fails keeps its last good walk on its page, with
the failure beside it; the round goes on to the next. One round at a time: a round
asked for while one runs is not started.

A Fulfil is one approved request's walk of one unit with --fulfil (approvals.py):
never while the same service is being walked (by a round or another request), with
the installation token that may write and the Bitwarden write token's file, which no
round ever gets. The journal says who approved it (PUBRULES_WALK_BY, their email).

A new pod has walked nothing, and its first round waits (a deploy of the engine is
usually still finishing). Until a round walks a service, the service shows the newest
walk storage holds of each of its units (journals.py), so its pages, and /access, are
not empty after every deploy of the engine.
"""

from __future__ import annotations

import dataclasses
import json
import threading
import time
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from pubdeploy import machine as need_machine
from pubdeploy import units as deploy_units

from . import facts, state, walker
from .clones import CloneFailed, Clones
from .config import Settings
from .journals import Journals
from .walker import Credentials, Walk, walk


class Buffer(Protocol):
    def put_buffer(self, place: str, data: bytes) -> dict: ...


@dataclass
class Service:
    repository: str
    last: Walk | None = None  # the last walk that printed journals
    failure: str = ""  # why the latest try did not, if it did not
    tried_at: str = ""
    units: list[str] = field(default_factory=list)  # its deploy block's units, read before any walk


@dataclass
class Status:
    services: dict[str, Service] = field(default_factory=dict)
    round_started: float | None = None
    round_ended: float | None = None
    problem: str = ""  # a round that could not start: no token, no state


def prepare(work: Path) -> None:
    """The work directory's parts, on a fresh claim too: HOME, the caches and the clones."""
    for part in ("home", "cache", "clones"):
        (work / part).mkdir(parents=True, exist_ok=True)


def read_secret(path: Path) -> str:
    return path.read_text(encoding="utf-8").strip()


class Engine:
    def __init__(self, settings: Settings, clones: Clones, github_token: Callable[[], str], buffer: Buffer | None,
                 *, base_env: Mapping[str, str], walker: Callable[..., Walk] = walk,
                 log: Callable[[str], None] = print, clock: Callable[[], float] = time.time,
                 fulfil_token: Callable[[], str] | None = None, journals: Journals | None = None):
        self.settings, self.clones, self.github_token, self.buffer = settings, clones, github_token, buffer
        self.base_env, self.walker, self.log, self.clock = dict(base_env), walker, log, clock
        # The installation token that may write: a Fulfil's alone. Rounds read with github_token.
        self.fulfil_token = fulfil_token
        self.journals = journals  # the walks storage holds, shown until a round walks a service
        self.more_facts: list[Callable[[dict[str, Any]], list[dict[str, Any]]]] = []  # what a walk sends to observability besides its needs: drills.py's states, and repositories.py's holds
        self.freezes: Any = None  # freezes.py, set by main: a frozen unit is neither fulfilled nor run
        self.switches: Any = None  # switches.py, set by main: its need when a standby's Keycloak waits
        self.status = Status()
        self.started = clock()
        self._running = threading.Lock()
        self._walking: dict[str, threading.Lock] = {}  # one walk of a service at a time
        self._locks = threading.Lock()
        self.google = self._google()

    def _google(self) -> dict[str, tuple[tuple[str, str], ...]]:
        """The read path's gcloud environment (google.py), which every walk gets: no walk
        makes a Google key, so a Fulfil has no path of its own."""
        s = self.settings
        if not (s.google_pool and s.google_reader):
            return {}
        from .google import Path_, prepare as google_prepare
        made = google_prepare(s.work, [Path_("read", f"{s.google_pool}/providers/read", s.google_reader,
                                             s.google_read_token)])
        return {k: tuple(sorted(v.items())) for k, v in made.items()}

    def walking(self, repository: str) -> threading.Lock:
        with self._locks:
            return self._walking.setdefault(repository, threading.Lock())

    def credentials(self) -> Credentials:
        bitwarden = self.settings.bitwarden_token
        return Credentials(github_token=self.github_token(), storage_token=read_secret(self.settings.storage_token),
                           bitwarden_token=read_secret(bitwarden) if bitwarden and bitwarden.is_file() else "",
                           google=self.google.get("read", ()))

    def services(self, token: str) -> list[str]:
        found: list[str] = []
        for repository in self.settings.states:
            found += [s for s in state.read(self.clones.refresh(repository, token)) if s not in found]
        return found

    def round(self, by: str = "schedule") -> bool:
        """Walk every service once; False when a round was already running."""
        if not self._running.acquire(blocking=False):
            return False
        try:
            self.status.round_started = self.clock()
            self._round(by)
            self.status.round_ended = self.clock()
            return True
        finally:
            self._running.release()

    def listing(self) -> bool:
        """The services and their deploy units, read from the state repositories and each
        service's pubrules.json, walking nothing: what a new pod shows until its first round.
        False, said in the problem, when they could not be read, or a round was running (which
        lists them itself): it holds the round's lock, so the two never write the list at once."""
        if not self._running.acquire(blocking=False):
            return False
        try:
            return self._listing()
        finally:
            self._running.release()

    def _listing(self) -> bool:
        try:
            credentials = self.credentials()
            listed = self.services(credentials.github_token)
        except Exception as e:  # noqa: BLE001 - the first round says it again, and tries again
            self.status.problem = f"not listed yet: {type(e).__name__}"
            self.log(f"convergence: the services could not be listed at start ({type(e).__name__})")
            return False
        for repository in listed:
            service = self.status.services.setdefault(repository, Service(repository))
            try:
                service.units = state.units(self.clones.refresh(repository, credentials.github_token))
            except CloneFailed as e:
                self.log(f"convergence: {e}")
            self._stored(service)
        return True

    def _stored(self, service: Service) -> None:
        """The newest walk storage holds of each of the service's units, as its last walk:
        all of them or none, each this service's and this unit's. Best effort: the first round
        walks it anyway."""
        if self.journals is None or not service.units:
            return
        documents = []
        try:
            for unit in service.units:
                walks = self.journals.history(service.repository, unit, limit=1)
                document = self.journals.journal(walks[0]["hash"]) if walks else {}
                said = document.get("service") or {}
                if document.get("schema") != walker.SCHEMA or said.get("repository") != service.repository \
                        or said.get("unit") != unit:
                    return
                documents.append(document)
        except Exception as e:  # noqa: BLE001 - any refusal: the first round walks it
            self.log(f"convergence: {service.repository}: no stored walk read at start ({type(e).__name__})")
            return
        started = min(str((d.get("walk") or {}).get("started_at") or "") for d in documents)
        service.last = Walk(service.repository, started, documents=documents)

    def _round(self, by: str) -> None:
        try:
            credentials = self.credentials()
            listed = self.services(credentials.github_token)
        except (OSError, ValueError, CloneFailed) as e:
            self.status.problem = f"no round: {e}" if not isinstance(e, OSError) else \
                f"no round: a credential file could not be read ({type(e).__name__})"
            self.log(f"convergence: {self.status.problem}")
            return
        except Exception as e:  # noqa: BLE001 - the token's mint refused: said, and tried next round
            self.status.problem = f"no round: no GitHub token ({type(e).__name__})"
            self.log(f"convergence: {self.status.problem}")
            return
        self.status.problem = ""
        self.status.services = {r: self.status.services.get(r) or Service(r) for r in listed}
        zones = self._zones(listed, credentials.github_token)
        for repository in listed:
            self._one(self.status.services[repository], zones.get(repository.split("/")[0]), credentials, by)

    def _zones(self, listed: list[str], token: str) -> dict[str, str]:
        """Per owner, the name of its zones repository's clone beside the services'."""
        out = {}
        for owner in sorted({r.split("/")[0] for r in listed}):
            repository = self.settings.zones.get(owner)
            if repository is None or repository.split("/")[0] != owner:
                continue
            try:
                self.clones.refresh(repository, token)
                out[owner] = repository.split("/")[1]
            except CloneFailed as e:
                self.log(f"convergence: no zones for {owner}: {e}")
        return out

    def _one(self, service: Service, zones: str | None, credentials: Credentials, by: str) -> None:
        try:
            clone = self.clones.refresh(service.repository, credentials.github_token)
        except CloneFailed as e:
            service.failure, service.tried_at = str(e), time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.clock()))
            self.log(f"convergence: {service.failure}")
            return
        service.units = state.units(clone)
        # Read again for each walk: the kubelet renews the projected token, and a round is long.
        credentials = dataclasses.replace(credentials, storage_token=read_secret(self.settings.storage_token))
        with self.walking(service.repository):
            result = self.walker(service.repository, clone, zones, self.settings.storage_url, credentials, by=by,
                                 base=self.base_env, cache=self.settings.work / "cache",
                                 timeout=self.settings.walk_seconds, extra=self.walk_secrets(service.repository))
        self._record(service, result)

    def _record(self, service: Service, result: Walk) -> None:
        service.tried_at = result.started_at
        if not result.ok:
            service.failure = result.error
            self.log(f"convergence: {service.repository}: {result.error}")
            return
        service.last, service.failure = result, ""
        for document in result.documents:
            if self.freezes is not None:  # a frozen unit's skip_needs read "skipped", never drift (freezes.py)
                self.freezes.overlay(service.repository, document)
            if getattr(self, "switches", None) is not None:  # a standby on another Keycloak version waits for a switch (switches.py)
                self.switches.overlay(service.repository, document)
            counts = document.get("summary", {})
            said = ", ".join(f"{counts[s]} {s}" for s in ("ready", "missing", "drift", "blocked", "unknown", "skipped")
                             if counts.get(s))
            self.log(f"convergence: {service.repository} {document['service']['unit']}: {said or 'no needs'}")
            self._publish(document)

    def can_fulfil(self, repository: str, unit: str) -> str:
        """Why that unit cannot be fulfilled, as a reason's name (approvals.REASONS), or ""."""
        service = self.status.services.get(repository)
        if service is None or service.last is None:
            return "not-walked"
        if unit not in {d["service"]["unit"] for d in service.last.documents}:
            return "no-such-unit"
        if self.fulfil_token is None:
            return "fulfils-nothing"
        if self.frozen(repository, unit):
            return "frozen"
        return ""

    def frozen(self, repository: str, unit: str) -> str:
        """Why nothing of that unit may run now (freezes.py: it is being updated), or ""."""
        return self.freezes.frozen(repository, unit) if self.freezes is not None else ""

    def _zones_of(self, repository: str) -> str | None:
        owner = repository.split("/")[0]
        zones = self.settings.zones.get(owner)
        return zones.split("/")[1] if zones and zones.split("/")[0] == owner and \
            self.clones.path(zones).is_dir() else None

    def check_unit(self, repository: str, unit: str, by: str) -> Walk:
        """One unit's read-only walk, with a round's credentials: a request's plan. The
        caller holds the service's walk lock."""
        credentials = self.credentials()
        clone = self.clones.refresh(repository, credentials.github_token)
        return self.walker(repository, clone, self._zones_of(repository), self.settings.storage_url, credentials,
                           by=by, base=self.base_env, cache=self.settings.work / "cache",
                           timeout=self.settings.walk_seconds, unit=unit)

    def fulfil_walk(self, repository: str, unit: str, actor: str) -> Walk:
        """An approved Fulfil's walk of one unit, as the person who approved it, with the
        write tokens no round gets. The caller holds the service's walk lock."""
        write = self.settings.bitwarden_write_token
        credentials = dataclasses.replace(
            self.credentials(), github_token=self.fulfil_token(),
            write_token_file=str(write) if write and write.is_file() else "")
        clone = self.clones.refresh(repository, credentials.github_token)
        self.log(f"convergence: {repository} {unit}: fulfil approved by {actor}")
        result = self.walker(repository, clone, self._zones_of(repository), self.settings.storage_url, credentials,
                             by=actor, base=self.base_env, cache=self.settings.work / "cache",
                             timeout=self.settings.fulfil_seconds, fulfil_unit=unit)
        service = self.status.services.get(repository)
        if result.ok and service is not None and service.last is not None:
            # The fulfilled unit's journal replaces that unit's; the others keep theirs.
            done = {d["service"]["unit"]: d for d in result.documents}
            self._record(service, dataclasses.replace(service.last, documents=[
                done.get(d["service"]["unit"], d) for d in service.last.documents]))
        self.log(f"convergence: {repository} {unit}: fulfil by {actor} ended"
                 f"{': ' + result.error if result.error else ''}")
        return result

    def saw(self, document: dict[str, Any]) -> None:
        """A request's own look at one unit: what the pages show of it is now this."""
        of = document["service"]
        service = self.status.services.get(of["repository"])
        if service is not None and service.last is not None:
            service.last = dataclasses.replace(service.last, documents=[
                document if d["service"]["unit"] == of["unit"] else d for d in service.last.documents])

    def healed(self, repository: str, unit: str, ready: dict[str, tuple[str, str]], commit: str) -> None:
        """The needs a live run left ready, each with when and what it said: shown so from now on,
        not only after the next round, and the unit as looked at when the last of them was."""
        service = self.status.services.get(repository)
        shown = service.last.documents if service is not None and service.last is not None else []
        for d in [d for d in shown if d["service"]["unit"] == unit]:
            needs = [{**n, "state": "ready", "checked_at": ready[n["id"]][0], "summary": ready[n["id"]][1],
                      "details": []} if n["id"] in ready else n for n in d["needs"]]
            walk = {**d["walk"], "started_at": max((at for at, _ in ready.values()), default=d["walk"]["started_at"])}
            of = {**d["service"], "commit": commit or d["service"]["commit"]}
            self.saw({**d, "walk": walk, "service": of, "needs": needs,
                      "summary": dict(Counter(n["state"] for n in needs))})

    def machine(self, repository: str, unit: str, mode: str, modes: Mapping[str, str], by: str) -> dict | str:
        """The unit's need machine, as the service's own pubdeploy compiles it (`pubdeploy machine`):
        XState v5 JSON, or why there is none. Read-only, with a round's credentials."""
        credentials = self.credentials()
        clone = self.clones.refresh(repository, credentials.github_token)
        argv = ["./pubdeploy", "machine", *walker.unit_args(unit), "--mode", mode]
        if modes:
            argv += ["--modes", ",".join(f"{k}={v}" for k, v in sorted(modes.items()))]
        ran = self.clones.runner(argv, clone, walker.environment(self.base_env, credentials, by,
                                                                 self.settings.work / "cache"),
                                 self.settings.walk_seconds)
        try:
            machine = json.loads(ran.stdout) if ran.code == 0 else None
        except ValueError:
            machine = None
        if not isinstance(machine, dict) or "running" not in (machine.get("states") or {}):
            said = (ran.stderr.strip().splitlines() or [f"exit {ran.code}"])[-1][:300]
            if "invalid choice: 'machine'" in ran.stderr:  # a pubdeploy before 0.5.1, which has no machine
                return ("this service's pubdeploy compiles no machine: live runs need pubdeploy 0.5.1 or later "
                        "in its pubrules.json deploy.providers (then pubrules sync)")
            return f"pubdeploy machine gave no machine ({said})"
        if bad := need_machine.validate(machine):  # what the engine's pubdeploy runs, it must read
            return f"pubdeploy machine gave a machine this engine does not run ({'; '.join(bad)[:300]})"
        return machine

    def walk_secrets(self, repository: str) -> dict[str, str]:
        """The secrets this repository's reading walks are given (CONVERGENCE_WALK_SECRETS), each
        read from its file now; one that can't be read is left out, and the walk says what it lacks."""
        out = {}
        for name, path in self.settings.walk_secrets.get(repository.lower(), ()):
            try:
                out[name] = read_secret(Path(path))
            except OSError:
                continue
        return out

    def block_of(self, repository: str) -> dict[str, Any]:
        """The repository's deploy block, from the engine's clone refreshed now."""
        with self.clones.held(repository):
            clone = self.clones.refresh(repository, self.github_token())
            text = (clone / walker.CONFIG).read_text(encoding="utf-8")
        return json.loads(text)["deploy"]

    def wants_job(self, repository: str, unit: str) -> bool:
        """Whether the unit's fulfils run as a Job whatever the engine's executor: an off-cluster
        block that names its executor's namespace (pubdeploy's executor.namespace). A ValueError
        when the block can't be read: the run is refused, never moved to another executor."""
        try:
            block = self.block_of(repository)
        except (OSError, ValueError, KeyError, TypeError, CloneFailed) as e:
            raise ValueError(f"its deploy block could not be read ({type(e).__name__}), so where it runs is unknown") from None
        return "namespace" not in block and bool((block.get("executor") or {}).get("namespace"))

    def job_place(self, repository: str, unit: str) -> tuple[str, str]:
        """Where a live run's Job walks the unit, and what: the unit's namespace, as pubdeploy reads
        the repository's deploy block, and the commit of main the engine's clone is at now, which
        the Job checks out. A ValueError says why there is none."""
        try:
            with self.clones.held(repository):  # the block and the commit are of one refresh
                clone = self.clones.refresh(repository, self.github_token())
                ran = self.clones.runner(["git", "rev-parse", "HEAD"], clone, self.clones.base_env, 30)
                text = (clone / walker.CONFIG).read_text(encoding="utf-8")
            block = json.loads(text)["deploy"]
            if "namespace" not in block:  # off the cluster: where its executor block says
                namespace = block["executor"]["namespace"]
            else:
                namespace = deploy_units.unit_block(block, unit)["namespace"]
        except (OSError, ValueError, KeyError, TypeError):
            raise ValueError(f"{walker.CONFIG} gives the unit {unit} no namespace") from None
        commit = ran.stdout.strip()
        if ran.code != 0 or len(commit) != 40:
            raise ValueError("the clone's commit could not be read")
        return namespace, commit

    def need_command(self, repository: str, unit: str, need: str, fulfil: bool, budget: float,
                     by: str) -> tuple[list[str], Path, dict[str, str]]:
        """One need's walk, as a live run's executor runs it: `pubdeploy walk --need NAME`, with
        --fulfil and the write credentials only when it fulfils. The argv, where, and the
        environment built from nothing, as every walk's."""
        credentials = self.credentials()
        if fulfil:
            write = self.settings.bitwarden_write_token
            credentials = dataclasses.replace(
                credentials, github_token=self.fulfil_token(),
                write_token_file=str(write) if write and write.is_file() else "")
        clone = self.clones.refresh(repository, credentials.github_token)
        command = ["./pubdeploy", "walk", *walker.unit_args(unit), "--need", need, "--budget-seconds", f"{budget:g}",
                   *(["--fulfil", "--yes"] if fulfil else []), "--json", "--journal", self.settings.storage_url]
        zones = self._zones_of(repository)
        if zones:
            command += ["--zones", f"../{zones}/{walker.CONFIG}"]
        if credentials.bitwarden_token and (clone / "pubsec").is_file():
            command = ["./pubsec", "run", "--", *command]
        return command, clone, walker.environment(self.base_env, credentials, by, self.settings.work / "cache",
                                                  None if fulfil else self.walk_secrets(repository))

    def _publish(self, document: dict[str, Any]) -> None:
        if self.buffer is None:
            return
        service = document["service"]
        try:
            document = {**document, "needs": [*document["needs"], *(row for more in self.more_facts for row in self._more(more, document))]}
            data = facts.encode(facts.rows([document]))
            self.buffer.put_buffer(facts.place(service["repository"], service["unit"],
                                               document["walk"]["started_at"], data), data)
        except Exception as e:  # noqa: BLE001 - facts are best effort; the journal is the record
            self.log(f"convergence: {service['repository']} {service['unit']}: no facts put ({type(e).__name__})")

    def _more(self, more: Callable[[dict[str, Any]], list[dict[str, Any]]], document: dict[str, Any]) -> list[dict[str, Any]]:
        try:
            return more(document)
        except Exception as e:  # noqa: BLE001 - the walk's own needs are told without it
            self.log(f"convergence: {document['service']['repository']}: no state besides its needs ({type(e).__name__})")
            return []

    def healthy(self) -> bool:
        """A round has ended within a round's wait and the longest round this many
        services can take (each walk its whole budget), or the engine is that new."""
        walks = max(1, len(self.status.services))
        allowed = (2 * self.settings.every_seconds + walks * self.settings.walk_seconds
                   + self.settings.first_round_seconds)
        last = self.status.round_ended if self.status.round_ended is not None else self.started
        return self.clock() - last <= allowed

    def loop(self, stop: threading.Event) -> None:  # pragma: no cover - the pod's thread; round() is tested
        # A new pod is usually a deploy of the engine, whose run is still finishing: walked
        # at once, its own deploy.rollout and service.health would be judged mid-deploy.
        self.listing()  # the services and their units at once; the walks wait
        stop.wait(self.settings.first_round_seconds)
        while not stop.is_set():
            began = self.clock()
            self.round()
            stop.wait(max(0.0, self.settings.every_seconds - (self.clock() - began)))
