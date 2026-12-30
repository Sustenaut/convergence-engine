Feature: The slot switch: a Keycloak version reaches production by moving Service keycloak to the standby
  A state repository declares a switch in switches.json. A person presses Switch: the engine
  freezes account changes, copies the serving slot's database to the standby, starts the standby's
  Keycloak (it migrates the copy), judges both slots, runs the realm job on the standby and judges
  again, moves Service keycloak, sees the new slot archive, records the slot in release-state with a
  pull request it merges itself, and unfreezes. Every change is a Job in the namespace; the engine
  only reads. Before the Service moves, any failure or a Cancel puts the standby back to 0.

  Background:
    Given release-state declares a switch of Sustenaut/auth, and slot "a" serves
    And the switcher, at 2026-12-30T10:00:00Z

  Scenario: A switch runs every step, each as a Job, and records the slot with a pull request
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then the switch is "declare-pending" from "a" to "b"
    And the switch's steps read "freeze done, seed done, migrate done, judge done, realm done, switch done, archive done, declare pending, unfreeze done"
    And the Jobs made are "up-postgres-s1, seed-s1, up-keycloak-s1, judge-s1, model-s1, realm-s1, judge-again-s1, serve-s1, archive-s1"
    And the Job "judge-s1" runs "python /recorder/switch.py judge --serving a --candidate b --seeded-at 2026-12-30T10:00:00Z --version 26.9.0"
    And the freeze was held by the switch for 60 minutes, and has ended
    And release-state's pull request changes AUTH_ACTIVE_SLOT from "a" to "b" alone
    When the switcher looks
    Then the switch is "declare-pending" from "a" to "b"
    When the pull request's checks pass and the switcher looks
    Then no switch is current, the last ended "switched"

  Scenario: The recorder's Jobs run as the declared account, from the freezes.json image, with one secret, as freezers
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then the Job "serve-s1" runs the recorder image by digest as "switch" in "auth", with only the declared secret, and its pods are freezers

  Scenario: The seed Job runs the declared seed image with the slot ConfigMap mounted and the database password by reference
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then the Job "seed-s1" runs "pgbackup-seed copy" from the seed image as "switch"
    And the Job "seed-s1" mounts ConfigMap "slot" at "/etc/pgbackup-slot" and reads PGPASSWORD from "auth-secrets" key "db-password"
    And the Job "seed-s1" is told SEED_FROM "postgres", SEED_TO "postgres-b", SEED_TO_SLOT "b" and SEED_EMPTY "jgroups_ping"

  Scenario: The realm Job's copy runs against the candidate, its import cache off, with its own account and no run-on-deploy label
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then the Job "realm-s1" sets KEYCLOAK_URL "http://keycloak-b:8080" and IMPORT_CACHE_ENABLED "false"
    And the Job "realm-s1" runs as "realm" and its pods are freezers without the run-on-deploy label

  Scenario Outline: A switch is refused before anything happens
    Given <what>
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then the switch is refused, saying "<said>"
    And no Job was made

    Examples:
      | what                                         | said                                                        |
      | Service keycloak serves slot "b"             | serves slot b, and release-state declares a                 |
      | the standby's Keycloak has 1 replica         | keycloak-b is not at 0 replicas                             |
      | the standby's PostgreSQL has 1 replica       | postgres-b is not at 0 replicas                             |
      | a freeze is current                          | a freeze or an admin window is current                      |
      | an access change is in flight                | an access change is in flight                               |
      | release-state declares no freeze of it       | has no freeze declared: a switch holds one                  |
      | Service keycloak can't be read               | Service keycloak could not be read (RuntimeError)           |
      | Service keycloak serves no slot              | Service keycloak serves no single slot                      |
      | there is no StatefulSet postgres-b           | postgres-b is not in auth                                   |

  Scenario: A switch of a repository no state repository declares is refused
    When owner@example.eu switches Sustenaut/notifier because "why not"
    Then the switch is refused, saying "no state repository declares a switch of Sustenaut/notifier"

  Scenario: A second switch while one is current is refused
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    And owner@example.eu switches Sustenaut/auth because "again"
    Then the switch is refused, saying "switch s1 is current: wait for it"

  Scenario: A switch with no reason is refused
    When owner@example.eu switches Sustenaut/auth because " "
    Then the switch is refused, saying "a switch needs a reason"

  Scenario: A judge that fails puts the standby back to 0 and unfreezes
    Given the Job "judge-s1" will end "Failed" saying "verdict: failed: realm sustenaut: users/x vanished"
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then no switch is current, the last ended "failed"
    And the last switch says "judge-s1: failed: realm sustenaut: users/x vanished"
    And the Jobs made end with "down-keycloak-s1, down-postgres-s1"
    And the freeze has ended

  Scenario: Accounts made on the serving slot since the seed are counted as lost
    Given the Job "judge-s1" will end "Complete" saying "lost: 2 account(s) made on the serving slot since the seed\nverdict: passed"
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then the switch says lost "2 account(s) made on the serving slot since the seed"

  Scenario: A candidate that joined another cluster fails the switch
    Given the candidate's log shows a cluster view of 2 members
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then the last switch says "the candidate's cluster has 2 member(s) in its last view, not 1"
    And the Jobs made end with "down-keycloak-s1, down-postgres-s1"

  Scenario: ERROR lines are counted by logger, never shown, and the allowed ones are left out
    Given switches.json allows errors matching "KC-SERVICES0047"
    And the candidate's log has ERROR lines from "org.keycloak.services" twice, one of them "KC-SERVICES0047"
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then the last switch says "the candidate logged ERROR lines: 1 from org.keycloak.services"
    And the last switch does not say "secret-person@example.eu"

  Scenario: A candidate that restarted fails the switch, since its earlier log is gone
    Given the candidate restarted once
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then the last switch says "keycloak-b restarted 1 time(s)"

  Scenario: A copy whose migration model is not the candidate's version fails the switch
    Given the Job "model-s1" will end "Complete" saying "report: 26.8.2\nverdict: reported"
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then the last switch says "the copy's migration model is 26.8.2, not 26.9.0"

  Scenario: A public address that fails after the move serves the old slot again, and the switch is put back
    Given the public address does not answer for realm "family"
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then no switch is current, the last ended "failed"
    And the last switch says "Service keycloak serves slot a again"
    And the Jobs made end with "serve-s1, serve-back-s1, down-keycloak-s1, down-postgres-s1"

  Scenario: A Cancel before the move puts the standby back; after the move it is refused
    Given the switch will be cancelled by owner@example.eu while "up-keycloak-s1" runs
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then no switch is current, the last ended "cancelled"
    And the Jobs made end with "down-keycloak-s1, down-postgres-s1"
    And the freeze has ended

  Scenario: A Cancel once the Service moved is refused
    Given the switch's declare pull request will wait
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    And owner@example.eu cancels the switch "s1"
    Then the switch is refused, saying "the Service has moved"

  Scenario: A Cancel while a Job runs is not kept waiting for it
    Given the Job "up-keycloak-s1" never ends
    And the switch will be cancelled by owner@example.eu while "up-keycloak-s1" runs
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then no switch is current, the last ended "cancelled"
    And the last switch says "left running: cancelled by owner@example.eu"

  Scenario: A freeze refused as the switch begins ends it, with nothing to put back
    Given the freeze is refused
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then no switch is current, the last ended "failed"
    And the last switch says "Refused: not frozen: an access change is in flight"
    And no Job was made

  Scenario: A run past its end before the move puts the standby back
    Given the switch's end passes while "up-keycloak-s1" runs
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then no switch is current, the last ended "failed"
    And the last switch says "past its end at 2026-12-30T11:00:00Z"

  Scenario: An archive not confirmed leaves the switch standing, and says so
    Given the new slot's wal-g sidecar says its base backup failed
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then the switch is "declare-pending" from "a" to "b"
    And the current switch says "slot b serves, but its archive is not confirmed: its base backup failed"

  Scenario: A declare pull request whose checks fail is closed; Declare again opens a new one
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    And the pull request's check "state / valid" fails and the switcher looks
    Then the switch is "declare-pending" from "a" to "b"
    And the current switch says "Declare again opens a new one"
    When owner@example.eu declares the switch "s1" again, and the switcher looks
    Then release-state's pull request was opened 2 times
    When the pull request's checks pass and the switcher looks
    Then no switch is current, the last ended "switched"

  Scenario: A declare pull request that changes more than the variable is not merged
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    And someone adds a second change to the pull request, its checks pass, and the switcher looks
    Then the current switch says "it changes more than AUTH_ACTIVE_SLOT"

  Scenario: A restarted engine follows the Job it made, never a second
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0", and the engine stops while "up-keycloak-s1" runs
    And the engine starts again
    Then the switch is "declare-pending" from "a" to "b"
    And the Job "up-keycloak-s1" was made once
    And the freeze was made once

  Scenario: A stuck switch is ended by hand, so the next can start
    Given the Job "serve-s1" will end "Failed" saying "verdict: failed: service keycloak read back as a"
    And the Job "serve-back-s1" will end "Failed" saying "verdict: failed: forbidden"
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then the switch is "stuck" from "a" to "b"
    When owner@example.eu ends the switch "s1"
    Then no switch is current, the last ended "ended"

  Scenario: A standby on another Keycloak version waits for a switch, and the unit says so
    Given the standby's Keycloak runs an image whose Dockerfile says 26.9.0, the serving one 26.8.2
    When the switcher looks, and a round walks Sustenaut/auth
    Then the need "switch:auth" is "missing", saying "Keycloak 26.9.0 waits in slot b; slot a serves 26.8.2"

  Scenario: The console lists Switch, and shows a switch as a run with its steps
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then the console's job "switch.start" is blocked, saying "is not over"
    And the console's run "switch:s1" is "running", saying "Switched: release-state's pull request is not merged yet"

  Scenario: A candidate whose version can't be told is refused at step 0
    Given the standby's Keycloak image is tagged "candidate"
    When owner@example.eu switches Sustenaut/auth because "same version"
    Then the switch is refused, saying "the Keycloak version of slot b's image"
    And no Job was made

  Scenario: A Dockerfile GitHub won't give is refused at step 0, and says so
    Given GitHub can't give the Dockerfile at "bbbbbbb"
    When owner@example.eu switches Sustenaut/auth because "same version"
    Then the switcher logged "Dockerfile at bbbbbbb not read (RuntimeError)"
    And the switch is refused, saying "can't be told from its Dockerfile: look again in a minute"

  Scenario: A freeze that takes a while is waited for; one that fails fails the switch before any Job
    Given the freeze takes 2 looks to freeze, then is "failed"
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then no switch is current, the last ended "failed"
    And the last switch says "not frozen: the freeze is failed"
    And no Job was made

  Scenario Outline: A failure before the move puts the standby back
    Given <what>
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then no switch is current, the last ended "failed"
    And the last switch says "<said>"
    And the Jobs made end with "down-keycloak-s1, down-postgres-s1"

    Examples:
      | what                                                                   | said                                                     |
      | the candidate has no pod                                               | keycloak-b has no pod                                    |
      | the Job "model-s1" will end "Complete" saying "verdict: reported"      | the copy's migration model is not known, not 26.9.0      |
      | the live realm Job is gone                                             | Job auth-realm is not in auth: its copy can't be made    |
      | the Job "realm-s1" will end "Failed" saying "error"                    | the realm Job on the candidate: its Job failed           |
      | the cluster refuses to make "seed-s1"                                  | RuntimeError: kubectl create Job: forbidden              |
      | the Job "seed-s1" is deleted as it runs                                | seed-s1: Job seed-s1 is gone                             |
      | the Job "seed-s1" never ends                                           | seed-s1: Job seed-s1 did not end in time                 |
      | the Job "judge-s1" will end "Complete" saying "verdict: failed: x"     | judge-s1: failed: x                                      |
      | the output of "judge-s1" can't be read                                 | judge-s1: its Job failed with no verdict                 |

  Scenario: A public address that gives no keys serves the old slot again
    Given the public address gives no key set
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then the last switch says "gave no issuer or key set for realm sustenaut, so Service keycloak serves slot a again"

  Scenario: A standby that won't go back to 0, or a freeze that won't end, leaves the switch for a person
    Given the Job "judge-s1" will end "Failed" saying "verdict: failed: x"
    And the Job "down-keycloak-s1" will end "Failed" saying "verdict: failed: forbidden"
    And the freeze will not unfreeze
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then the switch is "undo-failed" from "a" to "b"
    And the current switch says "keycloak-b not back to 0: failed: forbidden; the freeze did not end"
    And the console's run "switch:s1" can "end"
    When owner@example.eu ends the switch "s1"
    Then no switch is current, the last ended "ended"

  Scenario: A freeze that won't end after the move is red, and the declaration goes on
    Given the freeze will not unfreeze
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then the switch is "declare-pending" from "a" to "b"
    And the current switch says "did not end: Unfreeze it in the console"
    And the switch no longer holds its freeze

  Scenario: An unfreeze that takes a while is waited for
    Given the unfreeze takes 2 looks
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then the switch is "declare-pending" from "a" to "b"

  Scenario Outline: The new slot's archive is confirmed only by its sidecar's own line
    Given the new slot's wal-g sidecar's last line is <line>
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then the current switch says "its archive is not confirmed: <said>"

    Examples:
      | line                                                         | said                |
      | '{"fact": "wal_archive", "slot": "b", "standby": true}'      | it still says standby |
      | '{"fact": "wal_archive", "slot": "a", "last_backup": "x"}'   | it says slot a      |
      | '{"fact": "wal_archive", "slot": "b"}'                       | no base backup yet  |
      | 'starting {not json'                                         | no status line yet  |
      | '["a list"]'                                                 | no status line yet  |
      | nothing, having no pod                                       | no status line yet  |

  Scenario: State.json held by another change waits; the next look opens the pull request
    Given another change holds state.json
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then the switch's step "declare" is "waiting"
    When state.json is free again and the switcher looks
    Then release-state's pull request was opened 1 times

  Scenario Outline: A pull request not made now is tried again
    Given GitHub <how> when the pull request is made
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then the switch's step "declare" is "waiting"
    And state.json is free

    Examples:
      | how                      |
      | fails                    |
      | says main moved          |

  Scenario: A release-state that no longer declares the old slot is not changed
    Given release-state's main declares slot "b" by the time the pull request is made
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then the current switch says "release-state's AUTH_ACTIVE_SLOT is 'b' on main, not 'a'"
    And the console's run "switch:s1" can "declare"
    When owner@example.eu declares the switch "s1" again, and the switcher looks
    Then the switch's step "declare" is "failed"

  Scenario: A main that moved off the old slot before the merge is not merged
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    And release-state's main declares slot "c" by the time the checks pass, and the switcher looks
    Then the current switch says "AUTH_ACTIVE_SLOT on main is no longer a"

  Scenario: Declare again is refused when nothing failed; a look with no declaration does nothing
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    And owner@example.eu declares the switch "s1" again
    Then the switch is refused, saying "there is nothing to declare again"
    When switches.json is gone and the switcher looks
    Then the switch is "declare-pending" from "a" to "b"

  Scenario: A switches.json removed while a switch was stopped leaves it for a person
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0", and the engine stops while "up-keycloak-s1" runs
    And switches.json is gone, and the engine starts again
    And owner@example.eu cancels the switch "s1"
    Then the switch is "stuck" from "a" to "b"
    And the current switch says "switches.json no longer declares Sustenaut/auth"
    And the switch was not cancelled

  Scenario: A restarted engine finds the freeze it had just made, and makes no second
    Given the engine stops just after the freeze is made
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0", and the engine stops
    And the engine starts again
    Then the switch is "declare-pending" from "a" to "b"
    And the freeze was made once

  Scenario: A restarted engine with a pull request open holds state.json again
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    And the engine starts again, with the change lock forgotten
    Then state.json is held by the switch

  Scenario: A look that can't read the cluster, or GitHub, says so and goes on
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    And the cluster and GitHub fail as the switcher looks
    Then the switcher logged "switch: Sustenaut/auth: not read (RuntimeError)"
    And the switcher logged "switch: declare: RuntimeError: GitHub said 502"

  Scenario: A look at a release-state that declares no slot of the two waits for nothing
    Given release-state declares slot "c"
    When the switcher looks, and a round walks Sustenaut/auth
    Then the round has no switch need

  Scenario: A journal that refuses a step is logged; the switch goes on
    Given storage refuses every write
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    Then the switcher logged "the journal refused a row"

  Scenario: Ending a switch that is not stuck is refused; a Cancel of another, or a second, changes nothing
    Given the switch will be cancelled twice by owner@example.eu while "up-keycloak-s1" runs
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
    And owner@example.eu cancels the switch "s9"
    And owner@example.eu ends the switch "s1", refused
    Then the switch is refused, saying "only a stuck switch is ended by hand"

  Scenario: The console shows the switch as it goes
    Given the console is looked at while "judge-s1" runs, before and after a Cancel
    When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0", in a thread of its own
    Then the console showed "Compare the two slots" with Cancel, then "Cancelling: Compare the two slots" without
    And the console's view has the switch "s1" ended "cancelled", and declares Sustenaut/auth

  Rule: The console starts a switch and acts on it

    Scenario: The console lists Switch, starts it, and shows its run
      When the console asks for the jobs
      Then the console's job "switch.start" asks "repository, reason", and is not blocked
      When the console starts "switch.start" for Sustenaut/auth because "Keycloak 26.9.0"
      Then the console's answer is the run "switch:s1", "running"
      When the console asks for the runs
      Then the console's runs include "switch:s1", "running"

    Scenario: The console ends a stuck switch
      Given the Job "serve-s1" will end "Failed" saying "verdict: failed: service keycloak read back as a"
      And the Job "serve-back-s1" will end "Failed" saying "verdict: failed: forbidden"
      When the console starts "switch.start" for Sustenaut/auth because "Keycloak 26.9.0"
      And the console asks "end" of the switch "switch:s1"
      Then the console's answer is the run "switch:s1", "failed"
      And no switch is current, the last ended "ended"

    Scenario: The console's Cancel of a switch whose Service moved is refused
      When the console starts "switch.start" for Sustenaut/auth because "Keycloak 26.9.0"
      And the console asks "cancel" of the switch "switch:s1"
      Then the console's answer is 409, saying "can't be asked that now"

  Rule: A declaration must be sound

    Scenario Outline: A declaration that is not sound declares nothing, and says why
      Given switches.json's switch has <change>
      When the switcher reads the declarations
      Then the switcher's problem says "<said>"

      Examples:
        | change                         | said                                   |
        | seed "ghcr.io/x/pg-backup:1"   | seed digest                            |
        | public "http://auth.example"   | public address                         |
        | max_minutes 600                | max_minutes (1 to 120)                 |
        | no slots                       | needs unit, namespace                  |
        | allowed_errors ["("]           | is not a pattern                       |
        | fallback_wal_mb 10             | fallback_wal_mb (64 to 4096)           |

    Scenario Outline: A switches.json that is not one declares nothing
      Given switches.json is the text '<text>'
      When the switcher reads the declarations
      Then the switcher's problem says "<said>"

      Examples:
        | text                    | said           |
        | {                       | is not JSON    |
        | {"version": 2}          | is not {"version": 1 |

    Scenario: A state repository with no switches.json declares nothing, and says nothing
      Given release-state has no switches.json
      When the switcher reads the declarations
      Then the switcher declares nothing, with no problem

  Rule: Going back is never undone by a restart, and waits for every Job it starts (review AX1, AX2)

    Scenario: An engine that stops while the Service goes back goes on going back
      Given the public address does not answer for realm "family"
      When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0", and the engine stops while "serve-back-s1" runs
      And the engine starts again
      Then no switch is current, the last ended "failed"
      And Service keycloak selects slot "a"
      And the Jobs made end with "serve-s1, serve-back-s1, down-keycloak-s1, down-postgres-s1"
      And the Job "serve-s1" was made once

    Scenario: An engine that stops while the standby goes back to 0 never goes forward again
      Given the Job "judge-s1" will end "Failed" saying "verdict: failed: x"
      When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0", and the engine stops while "down-keycloak-s1" runs
      And the engine starts again
      Then no switch is current, the last ended "failed"
      And no Job "serve-s1" was made
      And the standby is at 0 replicas

    Scenario: A Cancel while a Job starts the standby waits for that Job before putting it back to 0
      Given the Job "up-keycloak-s1" takes 3 looks
      And the switch will be cancelled by owner@example.eu while "up-keycloak-s1" runs
      When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
      Then no switch is current, the last ended "cancelled"
      And the standby is at 0 replicas
      And the Jobs made end with "up-keycloak-s1, down-keycloak-s1, down-postgres-s1"

    Scenario: A standby that reads more than 0 replicas after going back is left for a person
      Given the Job "judge-s1" will end "Failed" saying "verdict: failed: x"
      And keycloak-b stays at 1 replica once started
      And the switch will be cancelled by owner@example.eu while "down-postgres-s1" runs
      When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
      And owner@example.eu cancels the switch "s1"
      Then the switch is "undo-failed" from "a" to "b"
      And the current switch says "keycloak-b reads 1 replica(s), not 0"
      And the switch was not cancelled

    Scenario: A Service that does not read the new slot after its Job said so goes back
      Given Service keycloak can't be read once the Service is moved
      When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
      Then the switch is "stuck" from "a" to "b"
      And the current switch says "Service keycloak does not read slot b"
      And the current switch says "could not be put back on slot a: it reads otherwise"

    Scenario: /busy lists a switch while it switches and while it goes back, and not once it ends
      Given /busy is looked at while "up-keycloak-s1" runs
      And the Job "judge-s1" will end "Failed" saying "verdict: failed: x"
      And /busy is looked at while "down-keycloak-s1" runs
      When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
      Then /busy said "switching", then "going back"
      And /busy lists nothing now

  Rule: The Service's move and a Cancel are one at a time; the declaration survives what follows (review AX3, AX5)

    Scenario: A Cancel taken just before the Service's move stops the switch before it
      Given the switch will be cancelled by owner@example.eu while "judge-again-s1" runs
      When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
      Then no switch is current, the last ended "cancelled"
      And no Job "serve-s1" was made

    Scenario: An engine that stops after the pull request opened takes state.json again and opens no second
      Given the engine stops as the freeze is ended
      When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0", and the engine stops
      And the engine starts again, with the change lock forgotten
      Then state.json is held by the switch
      And the switch is "declare-pending" from "a" to "b"
      And release-state's pull request was opened 1 times

    Scenario: A stuck switch with its pull request open is ended with it, and gives state.json back
      Given the engine stops as the freeze is ended
      When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0", and the engine stops
      And switches.json is gone, and the engine starts again
      Then the switch is "stuck" from "a" to "b"
      When owner@example.eu ends the switch "s1"
      Then no switch is current, the last ended "ended"
      And the pull request was closed
      And state.json is free

  Rule: The public check and the archive say what a person does

    Scenario: A public address that answers on its second read lets the switch go on
      Given the public address does not answer for realm "family" the first time
      When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
      Then the switch is "declare-pending" from "a" to "b"

    Scenario: An archive Job that fails says what to run by hand, and the declaration goes on
      Given the Job "archive-s1" will end "Failed" saying "verdict: failed: forbidden"
      When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
      Then the switch is "declare-pending" from "a" to "b"
      And the switch's step "archive" is "failed"
      And the current switch says "run `switch.py archive b` by hand, as account switch"

  Rule: Going back waits for every Job that may still act, and an error in it leaves the switch to a person (review AZ1, AZ2)

    Scenario: A read of a Job that fails once is asked again, and the switch goes on
      Given reading the Job "up-keycloak-s1" fails 1 times
      When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
      Then the switch is "declare-pending" from "a" to "b"

    Scenario: A Job that can't be read ends the run, and going back waits for it before the standby goes to 0
      Given reading the Job "up-keycloak-s1" fails 3 times
      And the Job "up-keycloak-s1" takes 2 looks
      When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
      Then no switch is current, the last ended "failed"
      And the last switch says "the server is currently unable to handle the request"
      And the standby is at 0 replicas

    Scenario: A restart past the switch's end waits for the Job that was running before the standby goes to 0
      Given the Job "up-keycloak-s1" takes 2 looks
      When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0", and the engine stops while "up-keycloak-s1" runs
      And the switch's end passes
      And the engine starts again
      Then no switch is current, the last ended "failed"
      And the last switch says "past its end"
      And the standby is at 0 replicas
      And the Job "up-keycloak-s1" was made once

    Scenario: A read while going back that fails once is asked again
      Given the Job "judge-s1" will end "Failed" saying "verdict: failed: x"
      And reading the Job "down-keycloak-s1" fails 2 times
      When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
      Then no switch is current, the last ended "failed"

    Scenario: A read while going back that never succeeds leaves the switch undo-failed, holding nothing
      Given the Job "judge-s1" will end "Failed" saying "verdict: failed: x"
      And reading the Job "down-keycloak-s1" always fails
      When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
      Then the switch is "undo-failed" from "a" to "b"
      And the current switch says "going back stopped (RuntimeError: kubectl get job"
      And the current switch says "put the standby back to 0 by hand, and Unfreeze"
      And the switch no longer holds its freeze
      When owner@example.eu ends the switch "s1"
      Then no switch is current, the last ended "ended"

    Scenario: A read of the Service's way back that never succeeds leaves the switch stuck
      Given the public address does not answer for realm "family"
      And reading the Job "serve-back-s1" always fails
      When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
      Then the switch is "stuck" from "a" to "b"
      And the current switch says "and Service keycloak on slot a by hand"

    Scenario: A failed unfreeze after a failed archive keeps both in the switch's why
      Given the Job "archive-s1" will end "Failed" saying "verdict: failed: forbidden"
      And the freeze will not unfreeze
      When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
      Then the current switch says "run `switch.py archive b` by hand"
      And the current switch says "did not end: Unfreeze it in the console"

    Scenario: A restart after the Service went back says so once
      Given the public address does not answer for realm "family"
      When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0", and the engine stops while "down-keycloak-s1" runs
      And the engine starts again
      Then no switch is current, the last ended "failed"
      And the last switch says "so Service keycloak serves slot a again" once

  Rule: The old slot's fall-back ends once its WAL grew past the limit (step-4-4-fallback-wal-limit.md, review BG1 to BG5)

    Scenario: The old slot's WAL is measured each round, from the first size, and journaled on the switch
      Given a switch from slot a to slot b has ended switched
      And the old slot's wal-g sidecar says it keeps 300 MB of WAL
      When the switcher looks
      And the old slot's wal-g sidecar says it keeps 340 MB of WAL
      And the switcher looks
      Then the switch's fall-back is "up" at 300 MB, from 300, of 1024
      And no Job "fallback-keycloak-s1-1" was made
      And the console's view of the switch shows its fall-back "up"
      When the old slot's wal-g sidecar says it keeps 400 MB of WAL
      And the switcher looks
      Then the switch's fall-back is "up" at 400 MB, from 300, of 1024
      When 61 minutes pass
      And the switcher looks
      Then the switch's fall-back is "up" at 400 MB, from 300, of 1024

    Scenario: A fall-back whose WAL grew past the limit is scaled to 0, Keycloak first, and is watched no more
      Given a switch from slot a to slot b has ended switched
      And the old slot's wal-g sidecar says it keeps 300 MB of WAL
      When the switcher looks
      And the old slot's wal-g sidecar says it keeps 1400 MB of WAL
      And the switcher looks
      Then the switch's fall-back is "ended"
      And the switch's fall-back says "its WAL grew by 1100 MB, past 1024 MB: scaled to 0"
      And the Jobs made end with "fallback-keycloak-s1-1, fallback-postgres-s1-1"
      And the Job "fallback-postgres-s1-1" runs "python /recorder/switch.py scale postgres a 0 --wait 300"
      And the old slot is at 0 replicas
      When the switcher looks
      Then the Job "fallback-postgres-s1-1" was made once

    Scenario: A limit declared lower ends it sooner
      Given switches.json's switch has fallback_wal_mb 256
      And a switch from slot a to slot b has ended switched
      And the old slot's wal-g sidecar says it keeps 300 MB of WAL
      When the switcher looks
      And the old slot's wal-g sidecar says it keeps 600 MB of WAL
      And the switcher looks
      Then the switch's fall-back is "ended"

    Scenario: The old slot is watched from the archive step on, also while the declaration waits
      Given the switch's declare pull request will wait
      And the old slot's wal-g sidecar says it keeps 300 MB of WAL
      When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
      And the switcher looks
      And the old slot's wal-g sidecar says it keeps 1400 MB of WAL
      And the switcher looks
      Then the switch is "declare-pending" from "a" to "b"
      And the switch's fall-back is "ended"

    Scenario: A sidecar whose last line is older than 15 minutes gives no size, and after 30 minutes the fall-back ends
      Given a switch from slot a to slot b has ended switched
      And the old slot's wal-g sidecar has written nothing for 20 minutes
      When the switcher looks
      Then the switch's fall-back is "up"
      When 31 minutes pass
      And the switcher looks
      Then the switch's fall-back is "ended"
      And the switch's fall-back says "no size from its sidecar for 31 minutes"

    Scenario: A new slot that still says standby keeps its WAL: the need says so, and it is never scaled
      Given the Job "archive-s1" will end "Failed" saying "verdict: failed: forbidden"
      And the new slot's wal-g sidecar says standby, keeping 500 MB of WAL
      When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
      And the switcher looks, and a round walks Sustenaut/auth
      Then the need "switch:auth" is "missing", saying "Slot b serves but its sidecar says standby, and its PostgreSQL keeps 500 MB of WAL"
      And no Job "fallback-keycloak-s1-1" was made

    Scenario: A fall-back a deploy put at 0 is ended, and no Job is made
      Given a switch from slot a to slot b has ended switched
      And a deploy has put the old slot at 0
      When the switcher looks
      Then the switch's fall-back is "ended"
      And the switch's fall-back says "a deploy or a person ended it"
      And no Job "fallback-keycloak-s1-1" was made

    Scenario: A Service moved back by hand is not the switch's any more, and its fall-back is not watched
      Given a switch from slot a to slot b has ended switched
      And Service keycloak is moved back to slot "a" by hand
      When the switcher looks
      Then the switch's fall-back is "left"

    Scenario: A failed Job is tried again under a new name
      Given a switch from slot a to slot b has ended switched
      And the old slot's wal-g sidecar says it keeps 300 MB of WAL
      And the Job "fallback-keycloak-s1-1" will end "Failed" saying "verdict: failed: timed out"
      When the switcher looks
      And the old slot's wal-g sidecar says it keeps 1400 MB of WAL
      And the switcher looks
      Then the switch's fall-back is "ended"
      And the Jobs made end with "fallback-keycloak-s1-1, fallback-keycloak-s1-2, fallback-postgres-s1-1"

    Scenario: A Keycloak that can't be scaled to 0 still has its PostgreSQL scaled, and the unit says what's left
      Given a switch from slot a to slot b has ended switched
      And the old slot's wal-g sidecar says it keeps 300 MB of WAL
      And the Job "fallback-keycloak-s1-1" will end "Failed" saying "verdict: failed: forbidden"
      And the Job "fallback-keycloak-s1-2" will end "Failed" saying "verdict: failed: forbidden"
      And the Job "fallback-keycloak-s1-3" will end "Failed" saying "verdict: failed: forbidden"
      When the switcher looks
      And the old slot's wal-g sidecar says it keeps 1400 MB of WAL
      And the switcher looks
      Then the switch's fall-back is "failed"
      And the switch's fall-back says "keycloak-a not at 0 after 3 tries: failed: forbidden"
      And the old slot's PostgreSQL is at 0 replicas, its Keycloak not
      When the switcher looks, and a round walks Sustenaut/auth
      Then the need "switch:auth" is "missing", saying "The fall-back in slot a keeps 1400 MB of WAL and was not ended"
      And the need "switch:auth" is "missing", saying "scale keycloak-a and postgres to 0 by hand."

    Scenario: A Job that can't be made keeps it ending, PostgreSQL is still scaled, and after 30 minutes the unit says so
      Given a switch from slot a to slot b has ended switched
      And the old slot's wal-g sidecar says it keeps 300 MB of WAL
      And the cluster refuses to make "fallback-keycloak-s1-1"
      When the switcher looks
      And the old slot's wal-g sidecar says it keeps 1400 MB of WAL
      And the switcher looks
      Then the switch's fall-back is "ending"
      And the old slot's PostgreSQL is at 0 replicas, its Keycloak not
      When 31 minutes pass
      And the switcher looks, and a round walks Sustenaut/auth
      Then the need "switch:auth" is "missing", saying "has been ending for 31 minutes (keycloak-a: RuntimeError: kubectl create Job: forbidden)"
      And the Job "fallback-postgres-s1-1" was made once
      When someone scales keycloak-a to 0 by hand
      And the switcher looks
      Then the switch's fall-back is "ended"

    Scenario: Reads that fail while a Job runs keep it ending, and the next round follows the same Job
      Given a switch from slot a to slot b has ended switched
      And the old slot's wal-g sidecar says it keeps 300 MB of WAL
      And reading the Job "fallback-keycloak-s1-1" fails 4 times
      When the switcher looks
      And the old slot's wal-g sidecar says it keeps 1400 MB of WAL
      And the switcher looks
      Then the switch's fall-back is "ending"
      When owner@example.eu switches Sustenaut/auth because "again"
      Then the switch is refused, saying "the old slot's fall-back is being scaled to 0"
      When the switcher looks
      Then the switch's fall-back is "ended"
      And the Job "fallback-keycloak-s1-1" was made once
      And the Job "fallback-postgres-s1-1" was made once

    Scenario: A Service that can't be read is no reason to stop watching
      Given a switch from slot a to slot b has ended switched
      And the old slot's wal-g sidecar says it keeps 300 MB of WAL
      And Service keycloak can't be read for the next 3 reads
      When the switcher looks
      Then the switch's fall-back is "up"
      When the old slot's wal-g sidecar says it keeps 1400 MB of WAL
      And the switcher looks
      Then the switch's fall-back is "ended"

    Scenario: A log that can't be read is no size, and after 30 minutes of it the fall-back ends
      Given a switch from slot a to slot b has ended switched
      And the old slot's PostgreSQL pod log can't be read
      When the switcher looks
      Then the switch's fall-back is "up"
      When 31 minutes pass
      And the switcher looks
      Then the switch's fall-back is "ended"

    Scenario: After a restart the 30 minutes count from the first look, not from the last size journaled
      Given a switch from slot a to slot b has ended switched
      And the old slot's wal-g sidecar says it keeps 300 MB of WAL
      When the switcher looks
      And 50 minutes pass
      And the engine starts again
      And the old slot's sidecar gives no size
      And the switcher looks
      Then the switch's fall-back is "up"

    Scenario: A late first look counts at most 1024 MB as the start
      Given a switch from slot a to slot b has ended switched
      And the old slot's wal-g sidecar says it keeps 3500 MB of WAL
      When the switcher looks
      Then the switch's fall-back is "ended"
      And the switch's fall-back says "its WAL grew by 2476 MB, past 1024 MB"

    Scenario: A slot moved back by hand that says standby is reported, and never scaled
      Given a switch from slot a to slot b has ended switched
      And Service keycloak is moved back to slot "a" by hand
      And the old slot's wal-g sidecar says it keeps 700 MB of WAL
      When the switcher looks
      And the switcher looks, and a round walks Sustenaut/auth
      Then the switch's fall-back is "left"
      And the need "switch:auth" is "missing", saying "Slot a serves but its sidecar says standby, and its PostgreSQL keeps 700 MB of WAL"
      And no Job "fallback-keycloak-s1-1" was made

    Scenario: While the archive step runs, the new slot saying standby asks nothing of a person
      Given the new slot's wal-g sidecar says standby, keeping 500 MB of WAL
      And the switcher looks while "archive-s1" runs
      When owner@example.eu switches Sustenaut/auth because "Keycloak 26.9.0"
      Then the look during it said nothing of a slot that says standby

    Scenario: An engine that stops while it ends the fall-back follows the same Jobs after a restart
      Given a switch from slot a to slot b has ended switched
      And the old slot's wal-g sidecar says it keeps 300 MB of WAL
      When the switcher looks
      And the old slot's wal-g sidecar says it keeps 1400 MB of WAL
      And the switcher looks, and the engine stops while ending the fall-back
      And the engine starts again
      And the switcher looks
      Then the switch's fall-back is "ended"
      And the Job "fallback-postgres-s1-1" was made once

    Scenario: No new switch starts while the fall-back's Jobs may act, and /busy lists them
      Given a switch from slot a to slot b has ended switched
      And the old slot's wal-g sidecar says it keeps 300 MB of WAL
      And a switch is asked for, and /busy looked at, while "fallback-postgres-s1-1" runs
      When the switcher looks
      And the old slot's wal-g sidecar says it keeps 1400 MB of WAL
      And the switcher looks
      Then the switch is refused, saying "the old slot's fall-back is being scaled to 0"
      And /busy said only "ending its fall-back"
      And the switch's fall-back is "ended"

    Scenario: An old slot whose PostgreSQL has no pod gives no size
      Given a switch from slot a to slot b has ended switched
      And the old slot's PostgreSQL has no pod
      When the switcher looks
      Then the switch's fall-back is "up"
      And no Job "fallback-keycloak-s1-1" was made

    Scenario: A fall-back whose slot switches.json no longer names is logged, and looked at again next round
      Given a switch from slot a to slot b has ended switched
      And switches.json's switch has slots {"c": {"keycloak": "keycloak-a", "postgres": "postgres"}, "b": {"keycloak": "keycloak-b", "postgres": "postgres-b"}}
      When the switcher looks
      Then the switcher logged "switch: Sustenaut/auth: fall-back not read (KeyError)"

    Scenario: A fall-back that can't be read is looked at again next round, and says so
      Given a switch from slot a to slot b has ended switched
      And the old slot's PostgreSQL pod can't be read
      When the switcher looks
      Then the switcher logged "switch: fall-back: not read (RuntimeError)"
      And the switch's fall-back is "up"

    Scenario: After a switch to a newer Keycloak, the older one left in the old slot asks for no switch back
      Given the standby's Keycloak runs an image whose Dockerfile says 26.9.0, the serving one 26.8.2
      And a switch from slot a to slot b has ended switched
      When the switcher looks, and a round walks Sustenaut/auth
      Then the round has no switch need

    Scenario: Step 0 refuses a switch to an older Keycloak
      Given Service keycloak serves slot "b"
      And release-state declares slot "b"
      And a deploy has put the old slot at 0
      When owner@example.eu switches Sustenaut/auth because "back"
      Then the switch is refused, saying "slot a runs Keycloak 26.8.2, older than 26.9.0 in slot b"
