# convergence-engine

Walks every deploy service read-only every 30 minutes, shows each need's state on a
page per service at <https://convergence.sustenaut.eu>, and journals every walk.

It is the second host for `pubdeploy walk`, beside the laptop, with its own narrower
credentials. This is step 4a of the operating plane (the phase 4 spec): it reads and
changes nothing. Fulfilling from the page is step 4b, Google keys step 4c, and
requests a person approves on the page (for go-live workflows and other callers) the
step after.

## What it does

A new pod lists the services at once: the state repositories' services, and each
one's deploy units as its `pubrules.json` names them (the deploy block's
`namespace`, then each of its `units`), walking nothing, so the overview and Start a
run show them while the first round waits 5 minutes (`CONVERGENCE_FIRST_ROUND_SECONDS`),
not to judge the engine's own deploy mid-rollout. Each round reads the units again.

A round runs after that wait and then every 30 minutes, one service after another:

1. **The list.** It refreshes a shallow clone of each state repository
   (`CONVERGENCE_STATES`, by default `Sustenaut/release-state`) and takes every
   repository whose entry has the role `deploy`. The state says whether a repository
   is walked; its own `pubrules.json` deploy block says how.
2. **The clones.** Each owner's zones repository (`CONVERGENCE_ZONES`, by default
   Sustenaut's `shared-infra`) and each service are shallow clones of their default
   branch, side by side under `/work/clones/OWNER/`, refreshed before each walk.
   `/work` is the claim `engine-work`, so the clones, the launchers' wheels (fetched
   from GitHub, else storage's wheel mirror, each checked against its sha256) and
   uv's cache outlive a restart.
3. **The walk.** In the service's clone it runs the repository's own pubdeploy:

   ```sh
   ./pubdeploy check --json --journal https://storage.sustenaut.eu --zones ../shared-infra/pubrules.json
   ```

   through `./pubsec run --` when there is a Bitwarden read token, so the walk uses
   the pubdeploy, pubsec and need types that repository pins, never the engine's.
   `check` is a walk that cannot fulfil. kubectl runs as the pod's ServiceAccount
   (pubdeploy's `plane` channel, `PUBRULES_PLANE`), with the reads
   `k8s/admin/cluster-role.yaml` grants and, in the namespaces
   `k8s/admin/secret-readers.yaml` lists, Secrets' key names and lengths. That file
   is generated from the service list, with every service checked out beside this
   repository: `python -m convergence secret-readers ../release-state/state.json ..`;
   `k8s/admin/executor-accounts.yaml` (the Job executor's accounts) is made from it, in this
   repository's root, with `python -m convergence executor-accounts`.
4. **The journal.** pubdeploy writes each unit's deploy-journal/2 document to
   storage's private tenant `plane` and moves the unit's head
   (`<owner>.<repository>.<unit>`) to it, as from a laptop, with `from: plane` and
   `by: schedule`. The head's log is the walk history the page shows.
5. **The facts.** Each need's state in each walk is one row of an Avro file, put in
   storage's `need-states` buffer. The integrations ingest pod loads it into
   BigQuery, and observability's rule `need_drift` finds a need that was `ready` in
   one walk and is not in the next. The engine says what it found, never that
   something is wrong: the rule, its signal and the notifier's post are theirs.

A service whose clone or walk fails keeps its last good walk on its page, with the
failure beside it, and the round goes on.

## The pages

Behind oauth2-proxy and the team sign-in. `/access` (and the bundle and theme it loads) is
for every team member; every other page is for people with the role `convergence`, which
the engine checks (page.py's `gate`: a signed-in person without it gets 403 and a link to
`/access`). Who has which role is release-state's `access` block:

| Path | What |
|---|---|
| `/` | every service, each unit's counts, its last walk, and a failure if the latest try failed |
| `/services/OWNER/NAME` | each unit's needs: type, grade, state, when checked, what was found, and what makes it ready (the proposal or the person's step, or for an auto need the Fulfil button); and the unit's walks |
| `/services/OWNER/NAME/walks/HASH` | one journaled walk, from storage |
| `POST /services/OWNER/NAME/fulfil` | a person's Fulfil of one unit (the button): a request of theirs, which they approve once its plan is walked |
| `/access` | the team's access: each person in the access config (release-state's `access` block, from the engine's clone) against every set the access converger would hold (each declared permission's default set and the block's own, so a set nobody is in still has a column), the controllers, the access converger's last check, the open proposals (release-state's open pull requests from `access/` branches, read once a round), and state.json's commit and blob sha; JSON with `Accept: application/json`. Open to every signed-in team member |
| `POST /access/proposals` | a change as a pull request on release-state, for a controller or a holder of the permission `access-proposer` (the engine declares it, in a set of its own): `{change: join\|leave, address, set}`, `{change: add-person, address, sets}`, `{change: describe, set, description}`, `{change: grant, set, permission}` or `{change: remove, address}` (only for an account the converger's last check shows switched off; one open removal per address, so a second answers 200 with the first), with the `blob` the page read. The engine checks the changed block as the converger would (pubdeploy's `access.problems` and `access.desired`), refusing with the check's lines; then, with a token minted for that proposal (contents and pull requests write, release-state alone), one commit on `access/<change>-<id>` and its pull request naming the proposer and what it grants and takes. A page behind GitHub answers "stale". Controllers are never proposed: changed by hand. Each proposal deletes the branches of closed proposals. What the needs declare and the open proposals are read once a round (and again after a proposal), so a repository's changed `pubrules.json` shows at the next round |
| `POST /access/removals` | a controller's Remove person, `{address, confirm}` with the address typed again (never oneself, a controller, an address not in config, one with a removal running, or one already switched off): a live run on the unit that declares the auth.access need, of that need alone, carrying the operation `{kind: access-remove, need, address}` (in the plan's key, so the approval binds to the address), approved by the press once planned, and walked only by the unit's Job (in `auth`), whose pubdeploy executor runs `pubdeploy access-remove` as the controller in place of the fulfil walk. Once the run is done, the engine proposes `{change: remove}` (removals.py), its body saying when the account was switched off and the day Keycloak deletes it (30 days later) unless it is put back. A run that ends otherwise proposes nothing, and the page says the account is still active (switch it off in the Keycloak admin console). If the engine restarts before the pull request, the converger's check still reports the account in config, and the page offers to propose its removal again |
| `POST /runs/ID/again` | a person's ask (role `convergence`) to check an upgrade check's head again on the next round inside its window (upgrades.py); refused while it runs, and for a run that is not one |
| `POST /access/restorations` | a controller's Put back, `{address, confirm}`: only for an address whose latest is a done Remove person whose account Keycloak has not deleted yet (30 days), never oneself, and refused while any proposal for the address is pending; a live run like Remove person's, operation `access-restore` with the sets the removal recorded, which switches the account on again, unstamped, with a new invitation, in no set; once done, the engine proposes adding the person back in those sets (none when they are still in config, or none were recorded: the page says why) |
| `POST /access/resends` | a controller's Resend invitation, `{address}`: someone in config whose account is not switched off; a live run, operation `access-resend`, and no pull request |
| `/approvals` | the open requests a person may see (a gate for a group only to its members), oldest first, then the last 50 ended: kind, repository and unit (or the caller), who asked, age and state; the front page links here with the number awaiting |
| `/approvals/ID` | one request (404 to a person not in a gate's group): its plan, a gate's https links as links, and the plan's sha256, where it came from (with a link to the GitHub run), Approve and Decline while it awaits, each state change with who and when, and a Fulfil's output and end states; it reloads itself while it works |
| `POST /approvals/ID` | a person's Approve or Decline |
| `/fulfils/ID` | 4b's links: redirects to `/approvals/ID` |
| `GET /runs/ID` | a live run's page for a browser: drawn once with its public view as a JSON data block, then kept current by `/static/run.js`; without script it refreshes every 5 s. CSP `script-src 'self'; connect-src 'self'` |
| `GET /runs/new` | Start a run, for a signed-in person: repository, unit and mode, then each need's mode from the unit's compiled machine (`GET /runs/new/needs?repository=R&unit=U&mode=M`, JSON) |
| `GET /operations` | what runs or lately ended, in one shape (`operations/1`): each with a lasting id, its state, the step it is at, every step with its state and time, who started it, its expected end, what a person may do with it now, and the action that tries a failed one again. Newest first: freezes and admin windows, with each stage of their Jobs, the latest starts of the fleet runs, and release waves, with each package and the run on GitHub where a squad member approves them; for role `convergence`; 304 while nothing changed since the caller's `ETag` (`operations.py`) |
| `GET /static/run.js`, `/static/run.css` | the run page's bundle and styles (`web/`: React on @sustenaut/ui and the theme), built into the image; nothing loads from anywhere else |
| `GET /runs/ID?since=SEQ` | a live run (JSON, also for `Accept: application/json`): its state, machine, plan, plan key, each need's state, mode, grade, type, stop class and result, its journal after SEQ, and `poll_ms` (2000); public() throughout, and kept an hour once it has ended |
| `POST /runs` | a signed-in approver's live run, JSON `{repository, unit, mode: check\|fulfil, modes?}`: a request of theirs, which awaits approval as any (a check needs none) |
| `POST /runs/ID/approve` | approve it, JSON `{plan_key}`: the request's approval (the same rule), which freezes the modes |
| `POST /runs/ID/stop` | before approval, decline; while it walks, stop (each need as its class says); 204 once it has ended |
| `POST /runs/ID/needs/NAME/mode` | switch a need to check or fulfil, before approval only (409 after): the plan's key again |
| `POST /runs/ID/needs/NAME/cancel` | cancel a need that must finish (stop class continue) while it fulfils: JSON `{"confirm": "NAME"}`, its name typed |
| `/theme/…` | the vendored theme's files, as `theme.json` pins them |
| `/healthz` | open; 200 while rounds end in time |
| `/busy` | open; what a restart of the engine would break now, as JSON (`busy/1`): each release being cut or merged, its wave, each walk under way, a freeze's or admin window's Job, a slot switch that is switching or going back, by kind, id, state and time. What only waits for a person is not in it: a new pod reads that back. The engine's own deploy (`deploy.yml`, `scripts/wait-until-quiet.sh`) asks it once a minute just before the pod is replaced, waits while anything is open, and after 45 minutes fails without deploying. An engine that does not answer is deployed over. To deploy regardless, cancel the held run and start `deploy` by hand with `anyway` (`busy.py`) |

Open without the sign-in, for callers with a bearer token (oauth2-proxy's
`--skip-auth-route`; the engine reads no `X-Forwarded-*` header there):

| Path | What |
|---|---|
| `GET /runs/ID/executor` | the run as its remote executor (`pubdeploy executor`) reads it, with the run's own bearer token (403 otherwise): what `GET /runs/ID` answers, with `stopping` and `cancelled`, the needs a person cancelled by name |
| `POST /runs/ID/events` | a remote executor's event, `{seq, need, from, to, result?, at}`, with the run's own bearer token: `seq` is the need's own, one more than its last, and `from` its state (409 otherwise); idempotent on the need and its seq. Its last, `{"executor_exit": CODE, "result": "..."}`, ends the run as its needs are: one it left walking fails and one left waiting stops ("executor lost"); an exit after the run ended changes nothing |
| `POST /requests` | a caller's request, JSON: `{"kind": "fulfil", "unit": "U"}` (with `"mode": "live"` and maybe `"modes": {NEED: "check"\|"fulfil"}`, a live run), `{"kind": "check", "unit": "U"}` (read-only: the plan walk, then done with each need's state, asking no one) or `{"kind": "gate", "plan": "text"}` (with maybe `"group": "docs-reviewers"`, a team-realm group whose members alone see and decide it, and `"hours": 1..168`, its own expiry); 201 with the request, or 4xx/503 with `{"refused": "<reason>"}` and nothing stored |
| `/console/access` and below | what every `/access` path answers, as JSON, for the console's server with the signed-in person's token: open to the whole team, and a controller is who the access config names while the realm gives them `convergence` and `access-proposer` too (the token never says `controller`; this is the one permission read from a file and not from the token, until auth writes it into the console's tokens: Sustenaut/auth#75) |
| `GET /console/jobs`, `POST /console/jobs/ID/start` | the jobs a person can start from the console, each with what it asks, its question, how careful to be, what Cancel does and when it runs by itself (`jobs/1`), and its start with checked values: a value a job does not ask for is refused (`catalogue.py`) |
| `POST /console/jobs/ID/question` | for a job with `asks_first`, whose question depends on what is there now: the question for these values, naming each thing that would change, and `seen`, which its start sends back. A start after that changed is refused (`settings_changes.py`) |
| `GET /console/jobs/runs`, `GET /console/jobs/runs/ID`, `POST /console/jobs/runs/ID/DO` | their runs, as `/operations` gives them, with what `/busy` says is open; one with all there is about it; and what a run may be asked now, each named in its `can` with what to `send`: `cancel`, `close`, `unfreeze`, `again`, `withdraw`, a switch's `declare` and `end`, and for a check, a heal or a gate `approve`, `decline`, `stop`, `break-off` and `heal`. Approve sends the key of the plan that was shown, and another is refused. A gate for a group shows to its members alone (`requested.py`) |
| `GET /console/releases` | every package of the fleet (`packages/1`): its version, the changes that wait on main (`internal` ones apart, since they never release alone), the release wave that would take it and what goes before it, or that it is released by hand (one of several in its repository), the jobs that fit it, such as releasing it by itself (whatever it needs is due: it goes with the versions its lock names) or publishing a version again, and how publishing its newest version went (a run started by hand on GitHub's own page is not seen). Only governed, public repositories. A forecast from pubfleet's own graph: the wave's plan decides (`packages.py`) |
| `GET /console/releases/approval`, `POST /console/releases/approval` | a release wave approved in the console by a person as themselves (`consents.py`). A wave that waits carries `approve` in its `can`; its press answers where to `go` on GitHub, which asks the person to authorise the App "Sustenaut console approvals" and sends them back to the console. POST takes GitHub's `{"code", "state"}` from there, once and within five minutes: the engine trades the code for the person's token, gives their approval of `release-wave` in that run, deletes the grant, and answers what became of it (`wave-approval/1`) with GitHub's own record. An older press that comes back late is answered with what became of that press; GET gives a person the outcome of their latest one again, and `round` (the used-up state) says which press an outcome is of. Journaled on head `convergence.wave-approvals`: address, login, wave. Offered only with the App's settings, and while the release squad has one member, which is read again before the approval |
| `GET /console/repositories` | every repository of the state repositories' state.json (`repositories/1`): its settings there, as main has them (project, on the board, protected, governed, queued, deployed; of its variables only the names), who merges the nightly's update there, by pubfleet's own rule (`merged_by`: the nightly for its `setting` or since it only releases a `package`, a `person`, a person as it is `held` since a merge applies Terraform, `nobody` without one, or `unknown`), whether it is private, its version and last commit, and the jobs that fit it (`repository_settings.py`); how it stands (`standing.py`): the release board's `grades` with what each started from and what took letters off, null for one the board doesn't grade, and its `nightly`: the last nightly's job there (`running`, `failed`, `done`, or none) and the nightly's open pull requests |
| `GET /console/repositories/OWNER/NAME/changes` | the changes to one repository's settings among the latest 30 commits on state.json (`repository-changes/1`), newest first, each with the settings before and after; a commit counts only where the settings differ from every parent's, so branches merged side by side don't undo each other |
| `GET /console/services`, `GET /console/services/OWNER/NAME` | every service with its needs counted by state, and one with each unit's needs and the jobs that fit it: `needs.check` and `needs.heal` (a Fulfil), started as any job. What a check or a heal finds shows here at once, before the next round (`services.py`) |
| `GET /console/services/OWNER/NAME/walks?unit=U`, `GET /console/services/OWNER/NAME/walks/HASH` | a unit's earlier walks, and what one of them found |
| `/freezes`, `/fleet-runs` | moved: they lead to that area of the console (`CONVERGENCE_CONSOLE`) |
| `GET /console/operations` | what `GET /operations` answers, for the console's server with the signed-in person's token |
| `POST /audit-commits` | pubrules' audit workflow's run (its GitHub OIDC token: `.github/workflows/audit.yml` of Sustenaut/pubrules at a release tag on its main, for `pull_request`) asks the engine to commit a labelled pull request's quality audit report: `{"pr": N, "head_sha": SHA, "path": "audit/<package>-<version>.md", "content_sha256": HEX, "content": TEXT}`. Committed to the pull request's branch, that file alone, with a token minted for that repository with contents write, when the token names this pull request, the report says it audited `head_sha`, and the pull request is open, from the same repository, still at `head_sha` and labelled `release-<package>`; 201 `{"state": "committed", "commit": SHA}`, 200 `{"state": "unchanged"}` when the branch already holds those bytes, or 4xx/503 `{"refused": "<reason>"}`. Journaled on head `convergence.audit-commits` (`audits.py`, `workflows.py`) |
| `POST /release-tokens` | pubrel's release workflow's run (its GitHub OIDC token: `.github/workflows/release.yml` of Sustenaut/pubrel at a commit on its main, for a push to main, in no environment or `release-app`) asks for a token to make its repository's release tag with. No body. 201 `{"token", "expires_at", "app_slug"}`: an installation token of the App "Sustenaut release" for that repository alone, contents write, for an hour; or 4xx/503 `{"refused": "<reason>"}`: `not-a-release-repository` where the App is not installed, `no-release-key` while its Secret is missing. Journaled on head `convergence.release-tokens` before it is minted, the token never (`release_tokens.py`) |
| `POST /releases` | pubrules' release workflow's run (its GitHub OIDC token: `.github/workflows/release.yml` of Sustenaut/pubrules at a release tag on its main, for a push to main or a `workflow_dispatch` on main, in the environment `release-<package>`) asks for a release a squad member approved: `{"package": P, "plan_sha256": HEX}`. Verified when the run is its first attempt, GitHub's approvals of the run name exactly one approval for `release-<package>` and no rejection, and the approver is an active member of the owner's team `package-release-squad`; 201 with the release: `state` `verified` (or `refused` with its `reason`), the approver's login, the commit approved, the plan's SHA-256 and the KMS key it will be signed with, `release-<package>-<login>`. An engine with a release image (`CONVERGENCE_RELEASE_IMAGE`) then cuts it at once (`cuts.py`): `cutting`, `merging`, and `released`, `failed` or `refused`; one without says so and leaves it `verified`. 503 `github-unavailable` when GitHub did not answer, or `github-refused` when the App's token may not read what it needs (a permission to grant), and the run may ask again. Journaled on head `convergence.releases` (`releases.py`) |
| `GET /releases/ID` | the release, for the run that asked (the same repository and run id). Where the engine cuts on runners (`CONVERGENCE_CUT=runner`, `runner_cuts.py`), a verified release is `cutting` at once and makes no Job: the first look by the run's own attempt, in the environment `release-<package>`, also gets `cut`: the release's token, a token for Sustenaut/publet-corpus (contents read), the corpus commit to check out and the approved commit. The hand-off is journaled before it is answered, and given once; a release whose run does not take it in 15 minutes, or whose run ends without a bundle, ends `failed` |
| `POST /releases/ID/bundle` | for the release's approve job, with the release's token, where the engine cuts on runners: `{"plan": [...], "bundle": BASE64}`, the plan `pubrel ready` printed and the git bundle of the commit `pubrel prepare --no-pr` made, 8 MiB at most. Taken only while the run is still running, on the approved commit; the plan must be the one approved (its SHA-256 in pubrel's canonical form), and the bundle hold only the plan's release branch, one commit whose one parent is the approved commit, changing only a release's files (changelogs, version manifests, `corpus/`; no `.github/`, link or submodule). The engine then pushes the branch, opens the pull request as its App and takes it as `POST /releases/ID/cut` takes a Job's; from there it merges as for a Job. A main that moves after the cut ends the release `failed`: the run is gone. The corpus token is revoked once the bundle is taken or refused (`runner_cuts.py`) |
| `POST /waves` | pubrules' release-wave workflow's plan job in release-controlplane (its OIDC token: `.github/workflows/release-wave.yml` of Sustenaut/pubrules at a release tag on its main, on main, for a `repository_dispatch` or `workflow_dispatch`, attempt 1, no environment): `{"packages": [{"repository", "package", "version", "sha", "plan_sha256"}]}`, at most 32, one per repository, all of the controlplane's owner. 201 with the wave: its id, its SHA-256 (of the rows in pubrel's canonical form) and each row `planned`, or `dropped` with `failed-twice` for a repository whose wave releases failed twice in the last day. The same run asking again is told its first wave. Only where the engine cuts on runners (`CONVERGENCE_CUT=runner`); journaled on head `convergence.waves` (`waves.py`) |
| `GET /waves/ID` | the wave, for its run: each row's state (`planned`, `dropped` with its reason, or its release's state, id and pull request) |
| `POST /waves/ID/approve` | the wave run's approve job, in the environment `release-wave` (immutable `sub`): `{"sha256": HEX}`, the wave's. Once GitHub's approvals of the run name exactly one approval of `release-wave` by an active member of `package-release-squad`, the engine reads each package's main and release.json there itself: a package whose main moved is `dropped` (`moved`), one whose release.json is not that package's (`not-this-package`) or enrols no key for the approver (`not-enrolled`) too; every other one becomes a release approved by that approver at that commit, cut on the run's runners. No approval, a rejection or an approver outside the squad: the wave is `refused` with its reason. A release's cut is handed to a cut leg of the same run (same repository, workflow, commit, run and attempt, no environment, the controlplane's immutable `sub` for main), once |
| `POST /waves/ID/done` | the wave run's done job, after the approval: `{"packages": [{"repository", "tag", "registry", "found"}]}` (`registry` one of `pypi`, `crates`, `none`), what it found of each tag and registry by its own deadline, journaled as the wave's end, `done` |
| `GET /whole-waves/ID` | a whole wave, for the run that was started for it and no other (`whole_waves.py`): everything that was due when a person pressed Start in the console (the job `wave.start`), each with its repository, main's commit then and how big its changes are, what became of it, and whether another tier may be opened (`next`) and its number (`tier`). The list's SHA-256 is of `repository`, `package`, `sha` and `size` in pubrel's canonical form. Journaled on head `convergence.whole-waves` |
| `POST /whole-waves/ID/approve` | the approve job of that run (pubrules' `whole-wave.yml`, in the environment `release-wave`): `{"sha256": HEX}`. One squad member's approval at GitHub covers the list, for six hours; nothing approves a later tier. A wave that nobody approves within an hour of Start is cancelled |
| `POST /whole-waves/ID/tiers` | a tier's plan job (pubrules' `release-tier.yml`, at the same tag and commit, in the same run): `{"tier": N, "packages": [as for POST /waves], "out": [{"repository", "package", "outcome", "why"}], "held": [{"repository", "package", "why", "needs": [REPOSITORY]}]}` (`needs` may be left out), as `pubfleet waves --next --wave` finds them. Each package of the list goes once and only at its approved commit, or the one an update made of it (`now`); one whose version is a bigger step than its changes were is left out. A `why` is kept to its first 300 letters. The approver's place in the squad and their keys are read again. The tier is a wave of its own then (`opened`), whose cut legs and done job are as any wave's. Asked again with the same number, it answers the same tier. While a whole wave is open, neither the nightly nor a release of one package starts |
| `POST /whole-waves/ID/updates` | the last job of the run that updates packages between two tiers (pubfleet's `wave-update.yml` at a release tag, called by release-controlplane's, started by the engine for this wave and tier): `{"tier": N, "updates": [{"repository", "outcome", "why", "head", "merge", "pr", "no_wheel"}]}`, `outcome` one of `merged`, `nothing`, `red`, `late`. The engine checks each merge itself (`wave_changes.py`): GitHub's signature, its two parents, the App that merged it, and every changed file; what isn't known to be right leaves the package out. The next tier's job waits while the wave is `updating`, 90 minutes at most (`wave_updates.py`). Off unless `CONVERGENCE_WAVE_UPDATES` is `on`; then the wave's SHA-256 is of `{"packages", "processes"}`, and the question at Start says what is covered |
| `GET /releases/ID/key` | for the release's cut Job (its bearer is the release's own token, which the engine keeps only as a SHA-256): the approver's KMS key version `key_ref` and its ML-DSA-87 `public_key` (hex), while the release is `cutting` (`signing.py`) |
| `POST /releases/ID/sign` | for the release's cut Job: pubsign's SignRequest v1 plus `target`, the object's bytes in base64. Signed with the approver's key only when `key_ref` and `public_key` are the approver's as KMS holds them, `purpose` is `authored`, `message_id` is the object's sha2-384 CID, `mu` is the external mu the engine recomputes, an object with `approval` rows names this approval, and fewer than 64 were signed; 200 `{"signature": HEX}`. Each signature is journaled before KMS is asked, each refusal after (`signing.py`) |
| `POST /releases/ID/cut` | for the release's cut Job: `{"pr": N, "head_sha": SHA}`, the release pull request `pubrel prepare` opened. Taken only if it is open, from this repository, into main, opened by the engine's App, its head `release/v...` at `head_sha`, it changes no `.github/` file, and its package publet's security table records this approval and the cut commit signed from; then the release is `merging`, and the engine merges it (as a merge commit, as the App) once main's required checks pass. Main moving first closes it and cuts once more; a second move ends it `refused` (`main-kept-moving`). Anything else ends the release `failed`, with its reason (`cuts.py`) |
| `GET /requests/ID` | the request's state, its plan (each need's name, state and what the fulfil changes) and result (every need's name, type, grade, state and what the walk found, the error, or a note), for the identity that asked: the same run, or the same ServiceAccount; poll every 15 s. It names who decided only by their realm subject id and the group they satisfied (`decided_by`), never their email (a run's log may be public): the page and the journal do. A **member of a gate's group** may read that gate with their own team-realm access token (below): what its asker is told, and besides it the plan's text and who decided it (`decided_by` with their email, subject and group) and when (`decided_at`), as the page shows them; a tool of theirs copies that into what it signs (`pubdoc approve`) |

The pages are plain HTML with no script, `Cache-Control: private, no-store`, and every
string from a walk or a caller escaped. They wear Sustenaut's theme
([Sustenaut/theme](https://github.com/Sustenaut/theme)): its `fonts.css`, `tokens.css`,
`base.css` and fonts are vendored in `src/convergence/theme/`, `src/convergence/theme.json`
pins the tag and each file's sha256, and the engine serves them itself at `/theme/…`
(no CDN: the CSP allows only the site's own styles and fonts). A file that differs from
its pin is not served. To move to a new tag, copy the same files from it and update
`theme.json`.

**Buttons are always shown.** Each unit's Fulfil is at the top of its service page and
again on the unit; Approve and Decline are on every request page. One that cannot be used
now is disabled, and says why, on hover and beside it (for a screen reader too): not
signed in with the role `convergence`, nothing to fulfil (every need ready), nothing the
engine can fulfil (a person's step or a proposal left), a request for that unit already
open, a walk of the service running, an engine without a write token; or for a request,
its plan still being walked, the person's own Fulfil, or a state that no longer awaits a
decision.

**Requests.** A request is something a caller wants done that a person approves first
(`approvals.py`). A `fulfil` runs `./pubdeploy walk --fulfil --yes --unit U` once
approved; a `gate` ends at approved, and its caller goes on by itself. States only move
forward: `planning` (a fulfil's plan walk) → `awaiting` → `approved` | `declined` |
`expired` (after `CONVERGENCE_REQUEST_HOURS`, 24); a gate has ended once approved; a fulfil then `running` → `done` |
`failed`. A fulfil's plan is a read-only walk of the unit (`check --unit U`) on
arrival: each need that is not ready, by name, type, state and grade, and what its
fulfil changes, names only. The approval is bound to the plan's sha256: the unit is
walked read-only again just before the Fulfil, and if that plan differs the request
ends `failed`, "plan changed since approval". A unit with nothing to do is `done` at
once, with no approval, and so is one whose plan holds nothing the fulfil changes (no
auto need missing or drifted): it ends `failed`, "nothing the engine can fulfil; needs a
person: …" with each need and what was found (a need missing, drifted or blocked that
only a person mends), or `done` with that list as its note when the rest is only what the
engine cannot judge from where it walks (an admin channel's check, and the gate after it).
Nobody is asked to approve a plan the fulfil would change nothing of. A gate's plan is the caller's text, 8 KB at most.

Who may ask (`callers.py`), with `Authorization: Bearer`:

- a **GitHub Actions OIDC token** (`id-token: write`, audience
  `https://convergence.sustenaut.eu`), checked against GitHub's JWKS: its issuer, its
  audience, its expiry, a repository owner in `CONVERGENCE_REQUEST_OWNERS`
  (Sustenaut), and `ref` refs/heads/main. The run is recorded (repository,
  repository_id, sha, workflow_ref, run_id, actor), and a fulfil may only name the
  token's own repository's units;
- a **Kubernetes ServiceAccount's token** (audience the same), checked by the cluster's
  TokenReview, for the ServiceAccounts `CONVERGENCE_REQUESTERS` lists
  (`integrations:app`); gates only. Only a JWT whose issuer is the cluster's
  (`https://kubernetes.default.svc.cluster.local`) is sent to the TokenReview; any
  other token is refused without asking;
- a **person**: the Fulfil button is their request and their approval in one. A unit whose
  off-cluster block names `executor.namespace` is fulfilled by its Job there: the press makes
  a live run, approved by the press once its plan is walked. An off-cluster block's one unit is
  named `""`, and its walks name no `--unit`. A fulfil whose walk only checked (its journal's
  mode is not `fulfil`) ends failed: nothing was changed.

A person may also read, never ask, with a **team-realm access token** for this site
(issuer `https://auth.sustenaut.eu/realms/team`, audience the site, from the client `convergence-cli`
(its `azp`), checked against the realm's
JWKS through the integrations library's `auth.sign-in keys`): `GET /requests/ID` of a gate whose
group the token's `access` claim names, for a person with a verified email. Any other request with
such a token is refused (`people-read-gates`), and so is a gate of a group it does not name, or of
no group (`not-your-request`).

**The console** (console.sustenaut.eu) asks for the person signed in to it: its server passes on
their own team-realm token, from the client `console`, to the paths under `/console/`. That token
counts nowhere else, and no other client's counts there. The engine checks it on every request and
takes nothing from `X-Forwarded-*` or a cookie, so these paths have no form and no `Origin` check.
A refusal is JSON with `refused` (`wrong-client`, `expired`, …, or `needs-convergence` for a
person without the role, except on `/console/access`), which tells it from oauth2-proxy's own 401.
`tests/vectors/team-tokens.json` holds one token of each kind with the answer it gets; every
service that takes such a token checks itself against the same file.

**Approve and Decline** are for a person with the role `convergence` (oauth2-proxy's
`X-Forwarded-Email` and `X-Forwarded-Groups`, which only the proxy can set: the network
policy lets nothing else reach the engine). The form carries a token made from that
person, the request and its plan's hash, and must come from this site (`Origin`). A
fulfil's walk records the approver (`PUBRULES_WALK_BY`).

**The record.** Every state change appends one event (`convergence-approval/1`: id,
kind, state, at, by, repository, unit, sha, run url, plan sha256, the end states'
need names and states; never a value) to storage's tenant `plane`, head
`convergence.approvals`, before it counts. A request whose first event is refused is
not taken (503 `journal-refused`), and an approval the journal refuses does not happen.
Each event also holds the open requests and the last ended ones, so a new pod picks
them up from the head: a request that was planning or running ends `failed`, and an
approved fulfil runs.

**Live runs** (`runs.py`, `executor.py`). A fulfil or check asked with `"mode": "live"`
(inline, the unit in one walk, stays the default) is walked need by need. Its plan walk is
the request's; its machine is the service's own, `pubdeploy machine --unit U --mode M
[--modes NEED=MODE,...]` (XState v5 JSON: a parallel state `running`, one child per need,
each need's meta naming its mode, grade, type, stop class, after-edges and budget), kept
with the run so a later change of the deploy block never rewrites a run in flight. A
need moves through `waiting`, `checking`, then `ready`, or `found` (missing or drift),
which a fulfil need of grade auto leaves for `fulfilling` and a check again; `failed`,
`blocked`, `stopped` and `unknown` (the walk could not judge it) end it too. The executor walks each need by itself, `pubdeploy
walk --unit U --need NAME --budget-seconds S [--fulfil --yes]`, once every need it comes
after has ended (after one that failed, was blocked, stopped or left unknown, it is blocked), as many at
once as the machine's `parallel` (4) allows, one run of a service at a time; a walk past
its need's budget and 60 s more fails it. A need's modes switch until approval, which
freezes them, and the plan's key, which the approval binds to, counts them. Stop before
approval declines; while it walks, what has not started never starts, and a need walking
stops as its class says: `signal` (terminated), `shorten` (SIGUSR1: pubdeploy's walk ends
the step `unknown`, its journal kept) or `continue` (it finishes, noted; only its own cancel, its name typed, ends it). A run ends
`stopped` when a person stopped it, `failed` when a need failed or was blocked, else
`done` (noting each need left unknown), its request in the same state (`stopped` is new to a
caller), and each need's journal goes to the need-states facts. Each move is an event of
the run's journal, written with the run to storage's head `convergence.runs` (tenant
`plane`) before it counts; a new pod reads the runs back from it: one awaiting approval
waits on, one that was walking ended with its pod, so its needs not ended fail ("executor
lost") and nothing walks again. What a run shows is public() (no email, no link).

**The Job executor** (`jobs.py`, `CONVERGENCE_EXECUTOR=job`; the engine's own threads stay
the default). An approved run is walked by a Kubernetes Job, not by the engine: the engine
makes the Job `run-<id>` in the namespace of the run's unit (as pubdeploy reads the deploy
block), and beside it a Secret of the same name, which the Job owns, holding the run's token
and the GitHub installation token the engine mints for the run (as an inline Fulfil gets one,
expiring within the hour; the Job reads it as `GITHUB_TOKEN` and `GH_TOKEN`, so a private
repository checks out and the walk's GitHub calls are the App's) and the secrets
`CONVERGENCE_WALK_SECRETS` gives that repository's walks (under `walk.NAME`, read as `NAME`), so both go when the Job does (`ttlSecondsAfterFinished` a day; `backoffLimit` 0;
`activeDeadlineSeconds` the Fulfil time and 120 s more). The Job runs as the namespace's own
ServiceAccount `pubdeploy-executor`, with the namespace's own Secret `pubdeploy-executor`, if
there is one, as its environment (what the namespace's fulfils need; a Bitwarden token does
nothing in it): the engine hands over the run's id, its token, the GitHub token minted for it and that
repository's walk secrets, and nothing of its own. The Job walks on the plane (`PUBRULES_PLANE`), as
the engine's own walks do, so a need that reaches its system in the cluster (auth.access's
`cluster_admin`) does so. The ServiceAccount and its RBAC are `k8s/admin/executor-accounts.yaml`, made from
`secret-readers.yaml` (`python -m convergence executor-accounts`) and applied with it: in each deploy namespace but the engine's
own (its admission policy refuses the engine's writes there, so the engine is never walked by
a Job), the reads a walk's checks make and the writes its fulfils make, in that namespace
alone. The Secret of credentials is the namespace's to make. The Job reads no Bitwarden value, so its
`bitwarden.*` needs end unknown, and a need after one is as its own walk finds it: ready when it is
there, blocked when it is missing. In `CONVERGENCE_IMAGE` (the thin image `executor/Dockerfile` builds: Python, uv, git,
kubectl, kustomize, gh, bws, terraform, psql) it checks the repository out at the commit of
main the engine's clone was at, which the run records, and runs that commit's own
`./pubdeploy executor --engine SITE --run ID`, so the service's pins of pubdeploy and its
providers decide, as on a laptop. The engine holds the service's walk lock while the Job
walks and looks at the Job every 10 s: one that failed or is gone, or completed, before its
executor posted its exit ends the run ("executor lost: its Job ..."), as does a Job the API
server cannot be asked about three times running. It looks at the Job's pod too, and the
run shows each change ("its pod is Pending (ContainerCreating)"). A pod that will not start
by itself ends the run at once with why, not at the Job's deadline: a container waiting on
ImagePullBackOff or InvalidImageName, one still on CreateContainerConfigError after 30 s
(its token's Secret is made just after the Job), a pod no node takes for
5 minutes, or no pod for a minute while the Job's controller says it cannot make one (a
namespace without the `pubdeploy-executor` ServiceAccount). Stop and each cancel reach the Job through
the run, which its executor reads every 5 s. The engine never reads the Job's logs.

**Fulfil** (step 4b) runs in the service's clone and makes each auto need that is
missing or drifted. A service is never walked by two at once: a request's walks wait
for a round or another request to end, and a Fulfil may take
`CONVERGENCE_FULFIL_SECONDS` (1200). Its walk alone gets the installation token that
may write and the Bitwarden write token's file: every round mints a token limited to
read and runs `check`, so it cannot write. `k8s.namespace` stays an admin's step: the
deploy channel needs a kubeconfig on the node that only `sustenaut-app` writes.

## Credentials

Every credential is a file mounted in the pod, read when used, and handed to a walk's
subprocess in an environment built from nothing (PATH, HOME, the cluster's address,
`GH_TOKEN`, `PUBRULES_STORAGE_TOKEN`, `PUBRULES_WALK_BY`, and `BWS_ACCESS_TOKEN` when
there is one). No value is on a command line, in a remote URL or in a log.
Through `./pubsec run`, a walk's child process also gets every value the walked
repository's with-secrets.json project gives it, as deploy-check.yml's walk does on
Actions: only the read account's token can read them, and only that child holds them.

| What | Where | For |
|---|---|---|
| GitHub App "Sustenaut convergence" (`github-app.json`): contents write and pull requests write (access proposals alone: `tokens.py` mints those for one proposal on release-state; a round's and a Fulfil's tokens name their permissions, without them); members read (a release's squad check alone); metadata read; actions write (`deploy.rollout`, `service.health`: dispatching the deploy workflow), secrets write (`github.secret`, `github.deploy-settings`), variables write (`github.variable`, `github.gate`), environments write (`github.deploy-settings` in an environment), deployments write (`auth.access`: each apply recorded as a deployment in the environment `access`, which a round's check reads back) | Bitwarden `convergence-app-id`, `-app-key`, `-installation-id`; Secret `convergence-github-app` | the clones and `gh` in the walks: a round's token is minted with the read permissions alone, pull requests read among them for the access page's open proposals (`tokens.py`), a Fulfil's with the write permissions its needs use, a proposal's with contents and pull requests on release-state, an audit commit's with contents write on that one repository, a release's with actions read on its repository (the run's approvals) and with members read (the squad) |
| The ServiceAccount's projected token, audience storage.sustenaut.eu | `/var/run/secrets/storage/token` | principal `k8s:convergence/app`: reads and writes tenant `plane`, writes `need-states`, `fleet-runs` and `calls-convergence-engine` |
| GitHub App "Sustenaut console approvals", on release-controlplane alone: deployments write and metadata read, used only as the person who authorises it. It has no private key | its client id in `k8s/engine.yaml`; its client secret in Bitwarden `console-approvals-client-secret`; Secret `console-approvals` | a release wave approved in the console (`consents.py`) |
| GitHub App "Sustenaut release", installed on the repositories that release alone: contents write. The release tags' ruleset lets it make a tag, which the convergence App may not | its ids in `k8s/engine.yaml`; its key in Bitwarden `github-release-key`; Secret `release-app` (optional: without it `POST /release-tokens` alone answers 503) | the token a repository's release job tags with (`release_tokens.py`); the key is read for each, so a new one needs no restart |
| A read-only Bitwarden machine account's token (optional) | Bitwarden `convergence-bitwarden-read-token`; Secret `convergence-bitwarden` | `./pubsec run`, so the bitwarden.* needs are checked |
| The write machine account's token, read and write on Sustenaut (optional) | Secret `convergence-bitwarden-write`, put there by hand (no item in Sustenaut, which the read account sees) | a Fulfil's walk alone, as `PUBSEC_WRITE_TOKEN_FILE`: `bitwarden.generated` and the other needs that write to Bitwarden |
| A projected token for Google, audience `convergence-google-read` | `/var/run/secrets/google-read/token` | gcloud's credential, without a key (`google.py`): traded through shared-infra's Workload Identity pool `convergence` for `convergence-key-reader`, which views the project (accounts, keys, Workload Identity bindings); every walk, a Fulfil's too, gets it, since no walk makes a Google key |
| A projected token for Google, audience the `services` pool's provider | `/var/run/secrets/google-heartbeat/token` | the engine's heartbeat metric alone (`CALL_LOG_METRIC_CREDENTIAL_FILE`, `k8s/heartbeat-credential.yaml`): traded through shared-infra's Workload Identity pool `services` for `sustenaut-heartbeat`, which may only write metrics; no walk's environment has it |
| The ServiceAccount itself | in-cluster | kubectl's reads; for a Fulfil, `k8s/admin/write-role.yaml`'s writes (Secrets, a Deployment's restart, a Job from a CronJob, a one-off Job and the delete of a failed one for its rerun), refused in the system namespaces and its own by an admission policy; TokenReviews (`k8s/admin/token-review.yaml`), for the requests of listed ServiceAccounts |
| GitHub's OIDC keys (public, no credential) | `https://token.actions.githubusercontent.com/.well-known/jwks`, through the integrations library (`github.actions-oidc`) | checking a run's request; reused for an hour, fetched again for a key not seen yet |
| A caller's bearer token | the request's `Authorization` header | checked and dropped: never stored, logged or journaled |

The write token is in no Bitwarden item of Sustenaut: whatever reads that project (a round's
token, a deploy check, a laptop) could take it and change every value there. The walk checks that
the Secret has its key, and fills it from nothing, so after a rebuilt namespace, or a new token,
it is put there from a laptop, the value read without echo and on no command line:

```sh
(read -rsp "engine-write token: " T; export T; jq -n '{apiVersion: "v1", kind: "Secret", type: "Opaque",
  metadata: {name: "convergence-bitwarden-write", namespace: "convergence"},
  data: {"write-token": (env.T | @base64)}}' | ssh root@SERVER k3s kubectl apply -f -)
```

The engine's own calls (the token mint, storage) go to its call log through the
integrations library, into `calls_convergence_engine`. Its sender `engine` is in
release-state's SLA block (tier tight), and Cloud Monitoring's absence alert finds
the process silent from its heartbeat metric (below).

With `CALL_LOG_METRIC_SECONDS` set, the process also writes a heartbeat to Cloud Monitoring
that often (`integrations.heartbeat`: `custom.googleapis.com/sustenaut/heartbeat`, `project`
`convergence_engine`, `sender` and `instance` `engine`), from its own thread, and shared-infra
alerts when it goes missing. It says the process is alive, not that rounds end. A beat that
does not go is counted and logged, and stops nothing.

## Settings

| Variable | Default | What |
|---|---|---|
| `CONVERGENCE_STATES` | `Sustenaut/release-state` | the state repositories, comma-separated |
| `CONVERGENCE_ZONES` | `{"Sustenaut": "Sustenaut/shared-infra"}` | per owner, the repository whose pubrules.json keeps the hosting zones |
| `CONVERGENCE_EVERY_MINUTES` | `30` | how often a round starts |
| `CONVERGENCE_WALK_SECONDS` | `600` | how long one walk may take |
| `CONVERGENCE_STORAGE_URL` | `https://storage.sustenaut.eu` | storage |
| `CONVERGENCE_FULFIL_SECONDS` | `1200` | how long a Fulfil may take |
| `CONVERGENCE_SITE` | `https://convergence.sustenaut.eu` | the site: forms' `Origin`, and the audience of a caller's token |
| `CONVERGENCE_CONSOLE` | `https://console.sustenaut.eu` | the console, where a page that moved there leads |
| `CONVERGENCE_APPROVALS_CLIENT_ID` | none | the client id of the GitHub App a person approves a release wave through in the console (consents.py) |
| `CONVERGENCE_APPROVALS_SECRET_FILE` | `/var/run/secrets/console-approvals/client-secret` | that App's client secret; without both, the console offers no approval |
| `CONVERGENCE_RELEASE_APP_ID`, `CONVERGENCE_RELEASE_APP_INSTALLATION_ID` | none | the App whose tokens make release tags, and its installation (release_tokens.py); without both, none are given |
| `CONVERGENCE_RELEASE_APP_SLUG` | `sustenaut-release` | that App's name in an address, which a tag's tagger is made from |
| `CONVERGENCE_RELEASE_APP_KEY_FILE` | `/var/run/secrets/release-app/app-key` | that App's private key |
| `CONVERGENCE_REQUEST_HOURS` | `24` | how long a request awaits a decision before it expires (1 to 168) |
| `CONVERGENCE_REQUEST_OWNERS` | `Sustenaut` | the owners whose repositories' GitHub runs may ask, comma-separated |
| `CONVERGENCE_REQUESTERS` | none (`integrations:app` in `k8s/engine.yaml`) | the ServiceAccounts, `NAMESPACE:NAME`, that may ask for a gate |
| `CONVERGENCE_RUN_POLL_MS` | `2000` | how often a live run's page asks for its state |
| `CONVERGENCE_IMAGE` | none | the image a live run names as the one its needs were walked in; with the Job executor, the Job's image |
| `CONVERGENCE_EXECUTOR` | `inline` | who walks an approved live run: `inline`, the engine's own threads, or `job`, a Job in the service's namespace (needs `CONVERGENCE_IMAGE`). An off-cluster block that names `executor.namespace` (pubdeploy) always runs as a Job there, whatever this says |
| `CONVERGENCE_WALK_SECRETS` | none | `OWNER/NAME=VAR:FILE,...;...`: secrets one repository's reading walks alone are given, each read from a mounted file for each walk and given in VAR; never a fulfil's, never another repository's (release-state's `AUTH_ACCESS_READER_SECRET`, auth's view-only `access-reader`) |
| `CALL_LOG_METRIC_SECONDS` | none (pubrules.json's default `null`: no heartbeat) | how often the heartbeat metric is written, at least 10: this repository's variable, which `pubfleet variables` sets from the state's SLA block and `deploy.yml` renders into the ConfigMap `settings`; any other value stops the start |
| `CALL_LOG_DEADLINE_SECONDS` | none (pubrules.json's default `null`: a call log file every two minutes) | how long a call may wait before its file goes (the integrations library's `StorageSink`): set, a file goes only when there are calls, since the heartbeat metric says the process is alive. This repository's variable, from the state's SLA block (30 for tight), rendered into `settings` |
| `CALL_LOG_METRIC_CREDENTIAL_FILE` | as `k8s/engine.yaml` sets it | the credential the heartbeat is written with |
| `CONVERGENCE_*_FILE`, `CONVERGENCE_GITHUB_APP_DIR` | as `k8s/engine.yaml` mounts them | the credentials |

`python -m convergence services state.json` prints the services a state file lists.

## Going live

`scripts/go-live-convergence.sh` walks the steps before the engine's first walk of
itself, from David's laptop: the GitHub App, its installation, the read-only machine
account, then `./with-secrets ./pubdeploy walk --fulfil --server sustenaut` (the admin channel), which applies `k8s/admin/`,
fills the Secrets, registers the sign-in client and opens the gate. After that the
engine walks itself too.

The need `gcp.workload-identity` is that the engine's ServiceAccount may act as
`sustenaut-heartbeat`. Both the account and the grant are shared-infra's
(`infra/services-identity.tf`), so a missing one is proposed, not made.

The image installs its lock from GitHub's releases and PyPI, and when that fails,
from storage's mirrors of the same files (`scripts/mirrored-lock.py`), with the same
hashes.

Step 4b's own steps (the App's write permissions, the write token, the write role)
are `scripts/go-live-fulfil.sh`.

## Development

```sh
make venv
make functional   # the Gherkin suite, 100% line coverage
make check        # and pubrules sync --check
```

## Fleet runs

A state repository's `fleet-runs.json` (pubfleet's shape, checked by `pubfleet fleet-runs
--check` in its CI) names the fleet-wide workflows the engine starts: at their times (UTC),
within `late_after_minutes` after, or when a file it names changes on main; one that says `by_hand` starts only by Run now. fleetruns.py's
docstring has the rules: a journal row (head `convergence.fleet-runs`) is written before each
`workflow_dispatch`, the run GitHub made is then found (event `workflow_dispatch`, the
engine's App, created at or after the row) and followed to its end; one run in flight per
workflow, a due time waits and is skipped, and said, once its lateness runs out; a cancelled
run's time stays open. The dispatch token is minted per dispatch, `actions: write` on that one
repository. The console's Jobs area shows each run, its next time and its latest starts,
with a Run now for the role convergence (the declared inputs only; refused while one is in flight).

Each look also writes facts for observability's `fleet_run_silent` and `fleet_run_unstarted`
rules, into storage's `fleet-runs` buffer (loaded into BigQuery's `convergence.fleet_runs`): a
`look` per run every 30 minutes and at once when its file's commit changes, announcing its next
time, and a `start` each time a row's state changes. A row's `why` is cut to 300 characters in
its fact by the engine; `by`, a person's email on a Run now, is in the fact only and never in a
signal. A put storage refuses is logged and dropped; the journal is the record.

## Repositories' jobs

What a repository can be asked to do is declared by the package that does it, in its entry
point `sustenaut.jobs`: pubrules (publish a version again, and a repository's own `jobs` block)
and pubdeploy (deploy again, go back to an earlier version, deploy main again, deploy a released version). The engine reads each repository's
`pubrules.json` and workflows at main, through GitHub's API and never a checkout, and asks the
packages it is built with (`repositories.py`). It looks every five minutes: one call for all the
repositories of the installation, then only those pushed to since, or within the last hour. One
that can't be read keeps the jobs read last. Two things don't wait for the next look: the package a
person names when they start a release wave is read again first, so one released a minute ago is
refused with the reason and no run is started, and a wave that ends has its repositories read
again before it is said to be done.

`repojobs.py` offers them to the console beside the other jobs. The same job of several
repositories is one job, which asks which repository first. A job whose permission or area the
engine doesn't know is not offered, and the log says so. A start is checked again as it is
pressed: the job is still offered, the version still released, main still at the commit the
question named, and no run of that workflow going. Then a journal row (head
`convergence.repository-jobs`) is written before the `workflow_dispatch`, and the run is found
and followed as a fleet run's is (`dispatches.py`, which both use). Only runs started here are
in it: one that a release or a person on GitHub starts is not. They are not in `/busy` either,
since a new pod follows them on from the journal.

### Going back to an earlier version

pubdeploy's `k8s-deploy.yml` records each deploy at GitHub and keeps its image, and where a
service's own deploy.yml takes `commit` and `end_hold` it can deploy an earlier one again. `ran.py`
reads those records, at every look since a deploy pushes nothing, and offers up to five versions
that every unit ran well (a unit whose variable isn't `on` doesn't count), that differ from what runs in image or manifests, and that are not from
before the deploy block's `go_back`. When the newest deploy failed nobody knows what runs, and the
last version known to work is offered first.

One commit can have several images, because the nightly patches them. Going back to a commit takes
the image it ran last. Another image of it, such as the one before last night's patch, is offered as
a version of its own where the deploy workflow also takes `digest`, and the start names it only then:
k8s-deploy.yml never replaces an image a person named with a patched one.

Going back starts though a deploy is running, since that is when it is needed, and holds the service:
merges are not deployed. While it is held, "Deploy main again" takes the place of "Deploy a service
again" and says how many merges it brings. All of it is read again as a start is pressed. How either
one ended is what the records say and not the run, because a run that gave way to a newer one ends
well too. `GET /console/services/OWNER/NAME` says in `runs` what runs, and what it is held at.

How long the deploys and the goings back took is worked out from the same records (`times.py`), for the
half of a service's recovery time that is for restoring it: from the start of the run's attempt to its last
unit's success, and how much of that went by before the first rollout began. The newest ten of each count,
and `times` of a service has their median and the longest. A record says its run since pubdeploy 0.23.1.

Each walk tells observability whether the unit is held: `hold:deploy` of type `deploy.hold`, `drift` with
the version as its name while it is and `ready` while it isn't, nothing when the records couldn't be read.
Its rule `deploy_held` says it to people once a hold is a day old.

The engine's own deploy waits for a quiet moment; a hold ends that wait (`scripts/wait-until-quiet.sh`).
Going back doesn't wait: the question names what is open and would break, and what opened after it was
asked refuses the start. With an engine too broken to ask, run `deploy.yml` by hand on GitHub with
`commit`: that asks nothing. The engine goes back no further than the first version that can end a hold.

## Changing a repository's settings

`repositories.settings` (`settings_changes.py`) changes one repository's entry in a state
repository's state.json: its project, and whether it is on the board, protected, governed and
queued. The person is shown each thing that would change, from the file as GitHub has it, and
their start is the approval. The engine opens one pull request that changes those keys of that
entry alone, and merges it once `state / valid` was seen to pass on its head and the whole entry
there is still the confirmed one, with all else as on main; otherwise it closes it and says why. The access
changes merge the same way (`ownpull.py`) and edit the same file, so one of either is open at a
time: a settings change waits, an access change is refused with who holds the file.

It is done when it is merged. Where main's protection was switched on, it is done once
release-state's apply workflow has ended well since: until then the rules are not on GitHub. A
change that can't have the file within 30 minutes, or is not merged within 30 minutes of its pull
request, ends there, and a person can cancel it until it is merged. Each step is a journal row
(head `convergence.repository-changes`) before it counts, so a new pod goes on with it; only a
pull request opened just as a pod ends is left open, unfollowed, and never merges by itself. It is
not in `/busy`. `queue` can't be switched on where a merge applies Terraform: a person merges
there until the state file's `automerge` block says `"terraform": true` (pubfleet's `merges`, the
nightly's rule too). `deploy` and `variables` are not changed here.

`ci.runner` (`runner_switch.py`) goes the same way for where the private repositories' CI runs: it
changes `private-runner` in the file's `ci` block, to one of that block's own `runners`. It is done
once the apply of that merge has ended well, which is what sets `CI_RUNS_ON` on GitHub.

## The nightly upgrade check

A state repository declares it in `upgrade-checks.json` beside state.json (upgrades.py's docstring has
the shape): the repository, unit and need (`pg.database:postgres`), the candidate image's name, the
workflows that make the candidate (`candidates`) and prove the head (`proofs`), a UTC window, the Job's
ServiceAccount (`account`) and a deadline. Inside the window, once per head, each open pull request on
the repository's own branches whose candidate was made and whose proofs passed gets one run of the
need's operation `upgrade-check` with `<image>:candidate-<sha>`, one at a time across every
declaration, started by the engine with no person's approval (`approvals.operate_automatic`, allowed
only for a kind with a declaration of its own). Its Job is stripped: the declared account with its
token mounted, none of the namespace's `pubdeploy-executor` credentials, no walk secrets, no GitHub
token, the declaration's deadline; its pubdeploy runs `operate upgrade-check IMAGE --read-only`, which
refuses an operation the need type does not mark read. The head gets the commit status
`upgrade-on-backup` (pending, then success "passed", failure "failed", or error "could not run: see
run"; a token minted with statuses write on that repository alone), linked to the run page. Each
head's row, with the `fact:` lines the operation printed, is journaled in storage's head
`convergence.upgrade-checks`; an error is tried again the next night, and a person may ask any head
again from its run page. The Job gets no GitHub token, so a declared repository must be public; a status
GitHub refused is logged and recorded on the row (`status_not_set`).

## The slot switch

A state repository declares it in `switches.json` beside state.json (switches.py's docstring has the
shape): a unit with two slots, each a Keycloak Deployment and a PostgreSQL StatefulSet, Service
keycloak selecting the one that serves. A person with role `convergence` presses Switch in the console's
Jobs area (`switch.start`); the engine freezes the unit's account changes for the whole run (the freeze
names the switch, and its own Unfreeze and Cancel are refused while the switch runs), copies the
serving database to the standby (`pgbackup-seed copy`, the declared pg-backup image), starts the
standby's Keycloak so it migrates the copy, and judges: both slots recorded at once by the recorder's
`switch.py judge` (accounts made since the seed are counted as lost), the copy's migration model, and
the candidate's own log, read but never shown (a cluster of one member, ERROR lines counted by logger,
no restart). Then the live realm Job's copy runs on the standby and it is judged again, Service
keycloak moves (`switch.py serve`) and the public address's issuer and keys are read, ConfigMap slot
moves (`switch.py archive`) and the new slot's wal-g sidecar must report a base backup, a release-state
pull request changes the slot variable alone and is merged by the engine once `state / valid` passes,
and the freeze ends. Every change is a Job in the unit's namespace, as the declared account, its pods
labelled as freezers; the engine only reads. Step 0 refuses unless both slots' Keycloak versions can
be read from their Dockerfiles. Until Service keycloak reads the new slot and the public address
answers, a failure, a Cancel or the run's end goes back: Service keycloak to the old slot if it was
being moved, every Job that may still act waited for first, the standby to 0 replicas and read back
so, then the freeze ended. Going back is journaled before its first Job, so a restarted engine goes on
going back; an error in it leaves the switch `undo-failed` (or `stuck` while the Service may still
serve the new slot), holding nothing, and says what to put right by hand. A read of the cluster that
fails is asked again twice before it counts.
A Cancel is refused once the move has begun; it and the move's start take one lock. From the move on
it goes forward: a failed archive or unfreeze is red and says what to do by hand, the declaration goes
on, and what it cannot do leaves it stuck for a person, who ends it once it is put right (its pull
request closed). `/busy` lists a switch that is switching or going back. Each step is journaled in
storage's head `convergence.switches`, and a restarted engine resumes at the first step not done,
following any Job it had made, and holds state.json again if its pull request is open. A standby
whose image's Dockerfile names a newer Keycloak version gives the unit a `switch:<unit>` need,
missing, until the switch; step 0 refuses a standby older than the serving slot. After a switch the
old slot runs on, frozen, as the fall-back until the next deploy, and its PostgreSQL keeps all its
WAL. From the switch's archive step on, whatever its state, each round reads the size from the old
slot's wal-g sidecar (only lines of the last 15 minutes), journals it on the switch, and scales the
old Keycloak and then PostgreSQL to 0 with the recorder's Jobs once it grew by more than
`fallback_wal_mb` (default 1024, about an hour at the worst rate; a first size counts as the start up
to 1024 MB) or gave no size for 30 minutes since this engine's first look. A read that fails is no
size and never ends the watch; only a Service that names another slot does.
Each Job is tried three times under its own name, PostgreSQL even when Keycloak's failed; an error
keeps it ending and the next round follows the same Jobs (after 30 minutes the need says so); no
switch starts while they may act, and `/busy` lists them. One it can't end, or a new slot whose sidecar
still says standby, makes the need missing, saying what to do by hand.

## Live deploys

A state repository declares the packages that run a live service in `live.json` beside state.json
(live.py's docstring has the shape): the package, its live unit, the workflow that deploys a released
version (`deploy-live.yml`), the one that deploys main to staging, staging's health route, and
optionally `staging_unit`, the unit k8s-deploy.yml records staging's deploys under. Once a
minute the engine looks: the newest release PyPI took (a tag whose commit has a successful `pypi`
deployment) that the environment `live` does not run yet opens a leg. The leg waits until staging's
last deploy is green on the release's commit, or a later one that leaves release.json's `code` alone,
and its health route (through the `web.links` plugin) has answered for ten minutes. What staging runs
is its newest deploy record's commit where there are records (pubdeploy 0.21.0 and later), known only
when that deploy succeeded; while staging is held after a person went back, the leg waits. Then the engine
journals the intent and dispatches the workflow with the version, with a token minted for that
repository alone. It finds the run by its name (`deploy-live <unit> <version>`) and reads its end:
`live`; `failed` when it failed before deploying; or, when it failed after, the workflow's own
rollback run, which ends the leg `rolled-back` or `failed`. The engine never rolls back itself. After
an hour without a passing staging the leg ends `skipped`, with the gate's last reason; a person's own deploy of live ends a waiting
leg (`overtaken`), a newer release ends it too (`superseded`). Every leg of the last day is journaled
in storage's head `convergence.live`; a restart reads it back and asks GitHub before it acts, and
/busy holds the engine's own deploy while a leg dispatches, deploys or rolls back.

## Drills of the backups

A state repository declares one in `drills.json` beside state.json (drills.py's docstring has the
shape): the repository, unit and need (`pg.database:postgres`), `every_days`, a UTC window, the Job's
ServiceAccount and a deadline. A drill restores the newest backup beside the live database, checks it and
deletes it: the need's operation `drill` with `latest`, in the same stripped Job as the upgrade check's.
The engine starts one by itself inside the window when none passed in `every_days`, once a night; a person
starts one at any time with the console's job `backup.drill` (area Health), as themselves, and no state
repository's declaration means no job. Drills and upgrade checks restore into the same scratch namespace,
so one of them runs at a time, and a drill that is due goes first.

Each drill's row, with who asked and the facts pg-backup printed, is journaled in storage's head
`convergence.drills`. `/console/services/OWNER/NAME` gives it as `backup`, and each walk tells
observability one state more, `drill:postgres` of type `pg.drill`: `drift` from a drill that failed until
one passes, or when none passed in `every_days` and 10 days more. Declare a drill only once the service's
pinned pg-backup and pubdeploy both know the operation.
