"""What the engine's pod runs: `uvicorn convergence.main:app`, which starts the rounds.

Its own calls (GitHub's token mint, storage) go through the integrations library's
Caller to its call log: storage's `calls-convergence-engine` buffer, loaded into
BigQuery's `calls_convergence_engine`, as every sender's are. The walks' own calls
are the walked repository's pubdeploy's.

With CALL_LOG_METRIC_SECONDS, the sink also writes the engine's heartbeat metric to Cloud
Monitoring (integrations.heartbeat), from a thread of its own.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Mapping
from typing import Any

from .walker import PASSED

REPO = "Sustenaut/convergence-engine"
DATASET = "calls_convergence_engine"
# Its reports name it "engine", as release-state's SLA block and so observability's
# OBSERVABILITY_SENDERS name it (convergence_engine/engine), and as its calls do (the Caller's app).
SENDER = "engine"


def base_env(environ: Mapping[str, str]) -> dict[str, str]:
    """What of the pod's environment git, kubectl and the walks start from: never the rest,
    such as the heartbeat metric's CALL_LOG_METRIC_* variables."""
    return {k: environ[k] for k in PASSED if k in environ}


def build():  # pragma: no cover - the pod's wiring, with real files and the network
    from integrations.calls import Caller, Network
    from integrations.clients.storage import Storage
    from integrations.storage_sink import StorageSink

    from . import facts, journals
    from .approvals import Approvals, Ledger
    from .callers import (
        CONSOLE_CLIENT,
        Callers,
        GitHubOIDC,
        TeamRealm,
        TokenReview,
        jwks_from,
        review_post,
        team_jwks_from,
    )
    from .clones import Clones
    from .config import settings
    from .engine import Engine, prepare, read_secret
    from .page import create_app
    from .tokens import Tokens

    s = settings(os.environ)
    prepare(s.work)
    transport = Network()
    sink = StorageSink({REPO: DATASET}, transport=transport, token=lambda: read_secret(s.storage_token),
                       base_url=s.storage_url, sender=SENDER)
    caller = Caller(REPO, "engine", transport=transport, sink=sink)
    tokens = Tokens(caller, read_secret(s.github_app / "app-id"), read_secret(s.github_app / "app-key"),
                    read_secret(s.github_app / "installation-id"))
    plane = Storage(caller, journals.TENANT, base_url=s.storage_url, token_file=s.storage_token,
                    user_agent="convergence-engine")
    base = base_env(os.environ)
    walks = journals.Journals(plane)
    engine = Engine(s, Clones(s.work, base_env=base), tokens.read, plane.for_tenant(facts.TENANT), base_env=base,
                    fulfil_token=tokens.write, journals=walks)
    # Fail closed: a head storage will not read stops the start, so no request is lost.
    approvals = Approvals(engine, Ledger(plane), hours=s.request_hours)
    from .executor import Executor
    from .jobs import Kubectl, chooser
    from .runs import HEAD as RUNS, Runs
    # Inline or job as configured; a unit whose block asks for a Job always gets one.
    executor = chooser(Executor if s.executor == "inline" else None, Kubectl(base), engine_url=s.site,
                       deadline_seconds=s.fulfil_seconds)
    runs = Runs(approvals, Ledger(plane, head=RUNS, name="run.json"), executor, image=s.image,
                poll_ms=s.run_poll_ms)
    approvals.start()
    runs.start()
    account = "/var/run/secrets/kubernetes.io/serviceaccount"
    cluster = TokenReview(review_post(os.environ["KUBERNETES_SERVICE_HOST"], os.environ["KUBERNETES_SERVICE_PORT"],
                                      f"{account}/token", f"{account}/ca.crt"), s.site, s.requesters) \
        if s.requesters and "KUBERNETES_SERVICE_HOST" in os.environ else None
    team = TeamRealm(team_jwks_from(caller), s.site)
    callers = Callers(GitHubOIDC(jwks_from(caller), s.site, s.request_owners), cluster,
                      team=team, console=team.of(CONSOLE_CLIENT))
    stop = threading.Event()
    threading.Thread(target=approvals.loop, args=(stop,), daemon=True, name="expiry").start()
    from .proposals import GitHub, Proposals
    # The access page's proposals: read with the rounds' token, proposed with one minted for each.
    proposals = Proposals(GitHub(caller, tokens.read, tokens.propose), lambda: engine.status.round_ended)
    from .changes import HEAD as CHANGES, Changes
    # Confirmed access changes: one at a time, from pull request to Fulfil.
    changes = Changes(approvals, runs, proposals, engine, Ledger(plane, head=CHANGES, name="access-change.json"))
    changes.start_up()
    from .freezes import HEAD as FREEZES, Freezes, GitHub as FreezeGitHub
    # The admin freeze: a unit closed to changes while it is updated, where a state repository declares one.
    # Loaded before the first round, so a restarted engine never reads a frozen unit's skipped needs as drift.
    freezes = Freezes(engine, changes, Kubectl(base), FreezeGitHub(GitHub(caller, tokens.read, tokens.propose),
                                                                   tokens.read, tokens.dispatch),
                      Ledger(plane, head=FREEZES, name="freeze.json"), site=s.site)
    engine.freezes = freezes
    freezes.start()
    threading.Thread(target=freezes.loop, args=(stop,), daemon=True, name="freezes").start()
    threading.Thread(target=engine.loop, args=(stop,), daemon=True, name="rounds").start()
    from .removals import Removals
    # Remove person: a live run switches the account off, then an access change takes it out of config.
    removals = Removals(approvals, runs, proposals, engine, site=s.site, changes=changes)
    from .upgrades import HEAD as UPGRADES, GitHub as UpgradeGitHub, Upgrades
    # The nightly upgrade check: started by the engine itself where a state repository declares one.
    upgrades = Upgrades(approvals, runs, engine, UpgradeGitHub(GitHub(caller, tokens.read, tokens.propose), tokens.read,
                                                               tokens.status),
                        Ledger(plane, head=UPGRADES, name="upgrade-check.json"), site=s.site)
    from .drills import HEAD as DRILLS, Drills
    # Drills of the backups: once in a while by itself, or when a person asks; never beside an upgrade check.
    drills = Drills(approvals, runs, engine, Ledger(plane, head=DRILLS, name="drill.json"), upgrades)
    upgrades.start()
    drills.start()
    threading.Thread(target=upgrades.loop, args=(stop,), daemon=True, name="upgrade checks").start()
    threading.Thread(target=drills.loop, args=(stop,), daemon=True, name="drills").start()
    from .dispatches import GitHub as DispatchGitHub
    from .fleetruns import HEAD as FLEET_RUNS, TENANT as FLEET_FACTS, FleetRuns
    # Fleet runs: the fleet-wide workflows a state repository's fleet-runs.json asks to start on time.
    dispatching = DispatchGitHub(GitHub(caller, tokens.read, tokens.propose), tokens.read, tokens.dispatch)
    fleet_runs = FleetRuns(engine, dispatching,
                           Ledger(plane, head=FLEET_RUNS, name="fleet-run.json"),
                           app=os.environ.get("CONVERGENCE_APP_SLUG", "sustenaut-convergence"), site=s.site,
                           buffer=plane.for_tenant(FLEET_FACTS))
    fleet_runs.start()
    threading.Thread(target=fleet_runs.loop, args=(stop,), daemon=True, name="fleet runs").start()
    from .repojobs import HEAD as REPOSITORY_JOBS, RepositoryJobs
    from .repositories import Repositories
    # The jobs pub* packages declare for each repository: read from GitHub, started as fleet runs are.
    repositories = Repositories(engine, lambda path: dispatching.github.call(tokens.read(), "GET", path))
    engine.more_facts.append(repositories.holds)
    threading.Thread(target=repositories.loop, args=(stop,), daemon=True, name="repositories").start()
    repository_jobs = RepositoryJobs(repositories, dispatching,
                                     Ledger(plane, head=REPOSITORY_JOBS, name="repository-job.json"),
                                     app=os.environ.get("CONVERGENCE_APP_SLUG", "sustenaut-convergence"))
    repository_jobs.start()
    threading.Thread(target=repository_jobs.loop, args=(stop,), daemon=True, name="repository jobs").start()
    from .standing import Standing
    # How each repository stands: the release board's grades, and what the last nightly did there.
    standing = Standing(engine, fleet_runs, repositories.get, plane.for_tenant)
    threading.Thread(target=standing.loop, args=(stop,), daemon=True, name="standing").start()
    from .settings_changes import HEAD as SETTINGS, SettingsChanges
    # What is switched on for a repository, changed in the console: a pull request that merges itself.
    setting = SettingsChanges(proposals.github, repositories, changes,
                              Ledger(plane, head=SETTINGS, name="repository-change.json"))
    setting.start()  # it holds the file again before the first access change in line can take it
    threading.Thread(target=changes.loop, args=(stop,), daemon=True, name="access changes").start()
    threading.Thread(target=setting.loop, args=(stop,), daemon=True, name="settings changes").start()
    from .audits import HEAD as AUDITS, AuditCommits
    from .workflows import GitHubReads, Workflows
    # Audit commits: a labelled pull request's report, for pubrules' audit workflow's run.
    reads = GitHubReads(caller, tokens.read)
    audits = AuditCommits(Workflows(reads), reads, tokens.audit, Ledger(plane, head=AUDITS, name="audit-commit.json"))
    audits.start()
    release_tokens = None
    if s.release_app_id and s.release_app_installation:
        from .release_tokens import HEAD as RELEASE_TOKENS, ReleaseTokens

        def release_token(repository: str) -> dict[str, str]:
            """The release App's token. Its key is read for each, so a new one needs no restart."""
            return Tokens(caller, s.release_app_id, read_secret(s.release_app_key),
                          s.release_app_installation).release(repository)
        release_tokens = ReleaseTokens(reads, release_token, Ledger(plane, head=RELEASE_TOKENS, name="release-token.json"),
                                       s.release_app_slug)
        release_tokens.start()
    from .releases import HEAD as RELEASES, Releases
    # Releases: a squad member's approval in GitHub, verified (the cut comes with its Job).
    releases = Releases(Workflows(reads), reads, tokens.approvals, tokens.members,
                        Ledger(plane, head=RELEASES, name="release.json"))
    releases.start()
    signing = None
    if os.environ.get("CONVERGENCE_RELEASE_CREDENTIAL_FILE"):
        import json

        from integrations.clients.google_kms import ReleaseSigner

        from .signing import Signing
        # A cut Job's signatures, with the approver's KMS key: only this process holds the credential.
        with open(os.environ["CONVERGENCE_RELEASE_CREDENTIAL_FILE"], encoding="utf-8") as f:
            signing = Signing(ReleaseSigner(caller, json.load(f)), releases.note)
    cuts = waves = wholes = consents = None
    if signing is not None and os.environ.get("CONVERGENCE_CUT") == "runner":
        from .runner_cuts import RunnerCuts
        # Verified releases cut on their approve job's runner; the engine signs, checks, pushes and merges.
        cuts = RunnerCuts(releases, None, reads, tokens.propose, tokens.corpus, tokens.read,
                          app=os.environ.get("CONVERGENCE_APP_SLUG", "sustenaut-convergence"), image="",
                          engine_url=s.site, work=s.work / "cuts", base_env=base)
        releases.on_verified = cuts.start
        threading.Thread(target=cuts.loop, args=(stop,), daemon=True, name="release cuts").start()
        from .waves import HEAD as WAVES, Waves
        # The night's releases in waves, one approval each (pubrules' release-wave workflow); runner cuts only.
        waves = Waves(Workflows(reads), reads, releases, tokens.approvals, tokens.members, tokens.read,
                      Ledger(plane, head=WAVES, name="wave.json"))

        def wave_done(slugs: list[str]) -> None:
            repositories.look_again(slugs)  # their versions are new
            fleet_runs.ending()  # that job was the run's last, and the next wave waits for the run's end

        waves.on_done, waves.end_cut = wave_done, cuts.give_up
        waves.start()
        from .wave_changes import PROCESSES
        from .whole_waves import HEAD as WHOLE_WAVES, WholeWaves
        # Everything that is due, tier after tier, on one approval (pubrules' whole-wave workflow).
        wholes = WholeWaves(waves, repositories, fleet_runs, Ledger(plane, head=WHOLE_WAVES, name="whole-wave.json"),
                            tokens.dispatch, app=os.environ.get("CONVERGENCE_APP_SLUG", "sustenaut-convergence"),
                            # On in k8s/engine.yaml: it needs pubrules 0.84.0's tiers and the controlplane's wave-update.yml.
                            processes=PROCESSES if os.environ.get("CONVERGENCE_WAVE_UPDATES") == "on" else [])
        wholes.start()
        fleet_runs.holds = wholes.holds
        threading.Thread(target=wholes.loop, args=(stop,), daemon=True, name="whole waves").start()
        if s.approvals_client_id and s.approvals_secret.is_file():
            from .consents import HEAD as CONSENTS, Consents
            # A wave approved in the console: the App that acts for the person.
            consents = Consents(waves, Ledger(plane, head=CONSENTS, name="wave-approval.json"), s.approvals_client_id,
                                lambda: read_secret(s.approvals_secret), s.console, wholes=wholes)
            consents.start()
    elif signing is not None and os.environ.get("CONVERGENCE_RELEASE_IMAGE"):
        from .cuts import Cuts
        # Verified releases cut by a Job in namespace `releases`, their pull requests merged by the App.
        cuts = Cuts(releases, Kubectl(base), reads, tokens.propose, tokens.corpus, tokens.read,
                    app=os.environ.get("CONVERGENCE_APP_SLUG", "sustenaut-convergence"),
                    image=os.environ["CONVERGENCE_RELEASE_IMAGE"], engine_url=s.site)
        releases.on_verified = cuts.start
        threading.Thread(target=cuts.loop, args=(stop,), daemon=True, name="release cuts").start()
    from integrations.clients.links import Links
    from .live import HEAD as LIVE, GitHub as LiveGitHub, Live
    # Released packages go live by themselves once staging ran them healthily (live.json).
    links = Links(caller)
    live = Live(engine, LiveGitHub(GitHub(caller, tokens.read, tokens.propose), tokens.read, tokens.dispatch),
                lambda url: links.resolve(url).ok, Ledger(plane, head=LIVE, name="live-deploy.json"))
    live.start()
    threading.Thread(target=live.loop, args=(stop,), daemon=True, name="live deploys").start()
    from integrations.calls import Request

    from .ownpull import OwnPulls
    from .switches import HEAD as SWITCHES, Switches

    def file_of(github: Any) -> Any:
        """A repository's file at a commit, read with the rounds' token (the switch reads auth's Dockerfile)."""
        import base64
        from urllib.parse import quote

        def read(repository: str, path: str, ref: str) -> str:
            found = github.call(github.read_token(), "GET", f"/repos/{repository}/contents/{quote(path)}?ref={quote(ref)}")
            return base64.b64decode((found or {}).get("content") or "").decode("utf-8")
        return read

    def public(url: str) -> object:
        """A public address's JSON, read as anyone would (web.links): the switch's look after the Service moved."""
        answer = caller.call("web.links", "resolve", Request("GET", url, {}, repeatable=True))
        if not answer.ok:
            raise RuntimeError(f"HTTP {answer.status}")
        return answer.json()
    # The slot switch (switches.json): the standby seeded, migrated, judged, and made to serve.
    switches = Switches(engine, changes, freezes, Kubectl(base), OwnPulls(proposals.github),
                        Ledger(plane, head=SWITCHES, name="switch.json"), file=file_of(proposals.github), public=public,
                        site=s.site)
    freezes.running = switches.running
    engine.switches = switches
    switches.start()
    threading.Thread(target=switches.loop, args=(stop,), daemon=True, name="switches").start()
    return create_app(engine, walks, approvals, callers, site=s.site, console=s.console, runs=runs,
                      proposals=proposals, removals=removals, changes=changes, upgrades=upgrades, audits=audits,
                      releases=releases, signing=signing, cuts=cuts, fleet_runs=fleet_runs,
                      freezes=freezes, waves=waves, repository_jobs=repository_jobs, consents=consents,
                      settings=setting, standing=standing, drills=drills, live=live, wholes=wholes,
                      switches=switches, release_tokens=release_tokens)


app = build() if os.environ.get("CONVERGENCE_SERVE") else None
