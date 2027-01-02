"""The engine's settings, from its environment (k8s/engine.yaml sets them).

Every credential is a file a Secret or a projected token mounts, read when it is
used: never an environment variable of the engine, so a walk's subprocess gets
only what the engine hands it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+")
NAMESPACED = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?:[a-z0-9]([a-z0-9.-]*[a-z0-9])?")


@dataclass(frozen=True)
class Settings:
    # The state repositories, OWNER/NAME each: their state.json lists the services.
    states: tuple[str, ...]
    # Per owner, the repository whose pubrules.json keeps that owner's hosting zones.
    zones: dict[str, str]
    storage_url: str
    # The projected service-account token, audience storage.sustenaut.eu.
    storage_token: Path
    # The GitHub App's three values, one file each: app-id, app-key, installation-id.
    github_app: Path
    # A read-only Bitwarden machine account's access token, when there is one: the
    # walk then runs through ./pubsec run and the bitwarden.* needs are checked.
    bitwarden_token: Path | None
    work: Path
    every_seconds: int
    # How long one service's walk may take.
    walk_seconds: int
    # How long a new pod waits before its first round: its own deploy finishing.
    first_round_seconds: int = 300
    # The Bitwarden write token's file, which only a Fulfil's walk is given.
    bitwarden_write_token: Path | None = None
    # How long a Fulfil may take.
    fulfil_seconds: int = 1200
    # The Workload Identity pool for Google (projects/N/locations/global/workloadIdentityPools/P),
    # its accounts and the pod's two projected tokens; no pool, no Google credential.
    google_pool: str = ""
    google_reader: str = ""
    google_read_token: Path | None = None
    # Requests (approvals.py): the site, which is a caller's token's audience too, how long one
    # awaits a decision, the owners whose GitHub runs may ask, and the ServiceAccounts
    # (NAMESPACE:NAME) that may ask for a gate.
    site: str = "https://convergence.sustenaut.eu"
    # The console, where a page that moved there leads.
    console: str = "https://console.sustenaut.eu"
    request_hours: int = 24
    request_owners: tuple[str, ...] = ("Sustenaut",)
    requesters: tuple[str, ...] = ()
    # The GitHub App a person approves a release wave through (consents.py): its client id, and the
    # file of its client secret. Without both, the console offers no approval.
    approvals_client_id: str = ""
    approvals_secret: Path = Path("/var/run/secrets/console-approvals/client-secret")
    # The App "Sustenaut release", whose tokens make release tags (release_tokens.py): its id and its
    # installation's, its name in an address, and the file of its key. Without the ids nothing is given.
    release_app_id: str = ""
    release_app_installation: str = ""
    release_app_slug: str = "sustenaut-release"
    release_app_key: Path = Path("/var/run/secrets/release-app/app-key")
    # Live runs (runs.py): how often the run page polls, and the image the executor walks in.
    run_poll_ms: int = 2000
    image: str = ""
    # Who walks an approved run: "inline", the engine's own threads, or "job", a Job in the
    # service's namespace (jobs.py), which needs the image.
    executor: str = "inline"
    # Per repository (lower-case OWNER/NAME), the secrets its reading walks are given, and no
    # other repository's: each a file a Secret mounts, read for each walk, and the variable it is
    # given in. CONVERGENCE_WALK_SECRETS: OWNER/NAME=VAR:FILE,VAR:FILE;OWNER/NAME=VAR:FILE.
    walk_secrets: dict[str, tuple[tuple[str, str], ...]] = field(default_factory=dict)


def _slug(value: str, what: str) -> str:
    if not SLUG.fullmatch(value):
        raise ValueError(f"{what} is OWNER/NAME, not {value!r}")
    return value


def settings(env: Mapping[str, str]) -> Settings:
    """The settings, each checked; a ValueError says which is wrong."""
    states = tuple(_slug(s.strip(), "CONVERGENCE_STATES") for s in
                   env.get("CONVERGENCE_STATES", "Sustenaut/release-state").split(",") if s.strip())
    if not states:
        raise ValueError("CONVERGENCE_STATES names no state repository")
    try:
        zones = json.loads(env.get("CONVERGENCE_ZONES", '{"Sustenaut": "Sustenaut/shared-infra"}'))
    except ValueError:
        raise ValueError("CONVERGENCE_ZONES is a JSON object, owner to OWNER/NAME") from None
    if not isinstance(zones, dict) or not all(isinstance(v, str) for v in zones.values()):
        raise ValueError("CONVERGENCE_ZONES is a JSON object, owner to OWNER/NAME")
    zones = {str(k): _slug(v, "CONVERGENCE_ZONES") for k, v in zones.items()}
    every = int(env.get("CONVERGENCE_EVERY_MINUTES", "30"))
    if every < 5:
        raise ValueError("CONVERGENCE_EVERY_MINUTES is at least 5")
    bitwarden = env.get("CONVERGENCE_BITWARDEN_TOKEN_FILE", "")
    hours = int(env.get("CONVERGENCE_REQUEST_HOURS", "24"))
    if not 1 <= hours <= 24 * 7:
        raise ValueError("CONVERGENCE_REQUEST_HOURS is 1 to 168")
    requesters = tuple(r.strip() for r in env.get("CONVERGENCE_REQUESTERS", "").split(",") if r.strip())
    if not all(NAMESPACED.fullmatch(r) for r in requesters):
        raise ValueError("CONVERGENCE_REQUESTERS is NAMESPACE:NAME, comma-separated")
    executor = env.get("CONVERGENCE_EXECUTOR", "inline")
    if executor not in ("inline", "job"):
        raise ValueError("CONVERGENCE_EXECUTOR is inline or job")
    if executor == "job" and not env.get("CONVERGENCE_IMAGE"):
        raise ValueError("CONVERGENCE_EXECUTOR job needs CONVERGENCE_IMAGE, the executor's image")
    owners = tuple(o.strip() for o in env.get("CONVERGENCE_REQUEST_OWNERS", "Sustenaut").split(",") if o.strip())
    walk_secrets = walk_secrets_of(env.get("CONVERGENCE_WALK_SECRETS", ""))
    return Settings(
        states=states, zones=zones,
        storage_url=env.get("CONVERGENCE_STORAGE_URL", "https://storage.sustenaut.eu").rstrip("/"),
        storage_token=Path(env.get("CONVERGENCE_STORAGE_TOKEN_FILE", "/var/run/secrets/storage/token")),
        github_app=Path(env.get("CONVERGENCE_GITHUB_APP_DIR", "/var/run/secrets/github-app")),
        bitwarden_token=Path(bitwarden) if bitwarden else None,
        work=Path(env.get("CONVERGENCE_WORK", "/work")),
        every_seconds=every * 60,
        walk_seconds=int(env.get("CONVERGENCE_WALK_SECONDS", "600")),
        first_round_seconds=int(env.get("CONVERGENCE_FIRST_ROUND_SECONDS", "300")),
        bitwarden_write_token=Path(write) if (write := env.get("CONVERGENCE_BITWARDEN_WRITE_TOKEN_FILE", "")) else None,
        fulfil_seconds=int(env.get("CONVERGENCE_FULFIL_SECONDS", "1200")),
        google_pool=env.get("CONVERGENCE_GOOGLE_POOL", ""),
        google_reader=env.get("CONVERGENCE_GOOGLE_READER", ""),
        google_read_token=Path(env.get("CONVERGENCE_GOOGLE_READ_TOKEN_FILE", "/var/run/secrets/google-read/token")),
        site=env.get("CONVERGENCE_SITE", "https://convergence.sustenaut.eu").rstrip("/"),
        console=env.get("CONVERGENCE_CONSOLE", "https://console.sustenaut.eu").rstrip("/"),
        request_hours=hours, request_owners=owners, requesters=requesters,
        run_poll_ms=int(env.get("CONVERGENCE_RUN_POLL_MS", "2000")), image=env.get("CONVERGENCE_IMAGE", ""),
        executor=executor, walk_secrets=walk_secrets,
        approvals_client_id=env.get("CONVERGENCE_APPROVALS_CLIENT_ID", ""),
        approvals_secret=Path(env.get("CONVERGENCE_APPROVALS_SECRET_FILE", Settings.approvals_secret)),
        release_app_id=env.get("CONVERGENCE_RELEASE_APP_ID", ""),
        release_app_installation=env.get("CONVERGENCE_RELEASE_APP_INSTALLATION_ID", ""),
        release_app_slug=env.get("CONVERGENCE_RELEASE_APP_SLUG", Settings.release_app_slug),
        release_app_key=Path(env.get("CONVERGENCE_RELEASE_APP_KEY_FILE", Settings.release_app_key)))


VARIABLE = re.compile(r"[A-Z][A-Z0-9_]*")
REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


def walk_secrets_of(text: str) -> dict[str, tuple[tuple[str, str], ...]]:
    """CONVERGENCE_WALK_SECRETS: OWNER/NAME=VAR:FILE,VAR:FILE;OWNER/NAME=VAR:FILE, each FILE an
    absolute path. A ValueError says what is wrong."""
    out: dict[str, tuple[tuple[str, str], ...]] = {}
    for part in (p.strip() for p in text.split(";") if p.strip()):
        repository, _, rest = part.partition("=")
        pairs = tuple(tuple(x.strip() for x in item.split(":", 1)) for item in rest.split(",") if item.strip())
        if (not REPOSITORY.fullmatch(repository.strip()) or not pairs
                or not all(len(pair) == 2 and VARIABLE.fullmatch(pair[0]) and pair[1].startswith("/") for pair in pairs)):
            raise ValueError("CONVERGENCE_WALK_SECRETS is OWNER/NAME=VAR:FILE,VAR:FILE;OWNER/NAME=VAR:FILE")
        out[repository.strip().lower()] = pairs  # type: ignore[assignment]
    return out
