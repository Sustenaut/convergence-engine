Feature: The nightly upgrade check, started by the engine itself
  A state repository declares it in upgrade-checks.json. Inside the declaration's window, each
  open pull request's head on the repository's own branches whose candidate image was made and
  whose proofs passed gets one run of its need's operation upgrade-check, one at a time, started
  by the engine with no person's approval. Its Job is stripped: the declared account, no
  credentials of the namespace's, no GitHub token, the declaration's deadline; pubdeploy runs
  operate --read-only. The head gets the commit status upgrade-on-backup: pending, then passed,
  failed or could not run, linked to the run page. Each head's row is journaled with its facts.

  Background:
    Given the Job executor, and the live needs "k8s.secret:a" ready, "pg.database:postgres" ready after "k8s.secret:a"
    And release-state declares an upgrade check of "pg.database:postgres" for Sustenaut/notifier, from 01:00 to 04:00
    And the upgrade checker, at 02:00 UTC

  Scenario: A head with its candidate and green proofs is checked, as the engine's stripped Job
    Given the pull request 7 at "abc123" made its candidate and passed its proofs
    When the upgrade checker looks
    Then it started a run of "upgrade-check" of "ghcr.io/x/notifier:candidate-abc123" through "pg.database:postgres"
    And the run is running, approved by the engine, its operation automatic
    And its Job runs as "upgrade-check" with its own token mounted, for 10800 seconds and the grace
    And its Job gets no credentials of the namespace's, no walk secret and no GitHub token
    And the journal says the Job runs as "upgrade-check", no credentials of the namespace's
    And "abc123" got the status "pending", saying "running", linked to the run page
    And the upgrade journal's last row is "started" for pull request 7 at "abc123", naming release-state's commit
    When the run's executor walks "pg.database:postgres" to ready saying "pg.database:postgres: ready: UPGRADE CHECK PASSED; fact: backup base_2; fact: backup_time 2026-11-06T07:01:00Z", and exits 0
    And the upgrade check's end is judged
    Then "abc123" got the status "success", saying "passed", linked to the run page
    And the upgrade journal's last row is "success", with the fact "backup" "base_2" and "backup_time" "2026-11-06T07:01:00Z"
    When the upgrade checker looks
    Then it started nothing, saying "no head to check"

  Scenario: A check that finds the candidate wrong fails the head
    Given the pull request 7 at "abc123" made its candidate and passed its proofs
    When the upgrade checker looks
    And the run's executor fails "pg.database:postgres" saying "pg.database:postgres: drift: UPGRADE CHECK FAILED; fact: live ghcr.io/x/notifier:1", and exits 0
    And the upgrade check's end is judged
    Then "abc123" got the status "failure", saying "failed", linked to the run page
    And the upgrade journal's last row is "failure", with the fact "live" "ghcr.io/x/notifier:1" and "live" "ghcr.io/x/notifier:1"

  Scenario: A check of a frozen unit is not started: an error row, tried again the next night
    Given the pull request 7 at "abc123" made its candidate and passed its proofs
    And the unit notifier is frozen
    When the upgrade checker looks
    Then the upgrade journal's last row is "error", saying "frozen"
    And no status was set

  Scenario: A check that could not run is an error, tried again the next night and not before
    Given the pull request 7 at "abc123" made its candidate and passed its proofs
    When the upgrade checker looks
    And the run's executor posts its exit 1
    And the upgrade check's end is judged
    Then "abc123" got the status "error", saying "could not run: see run", linked to the run page
    When the upgrade checker looks
    Then it started nothing, saying "no head to check"
    When the next night comes, at 01:30 UTC
    And the upgrade checker looks
    Then it started a run of "upgrade-check" of "ghcr.io/x/notifier:candidate-abc123" through "pg.database:postgres"

  Scenario: One check at a time: a second head waits while the first runs
    Given the pull request 7 at "abc123" made its candidate and passed its proofs
    And the pull request 8 at "def456" made its candidate and passed its proofs
    When the upgrade checker looks
    And the upgrade checker looks
    Then it started nothing, saying "a check is running"

  Scenario Outline: A head is not checked: <why>
    Given <given>
    When the upgrade checker looks
    Then it started nothing, saying "<said>"
    And no run was made

    Examples:
      | why                         | given                                                                    | said                            |
      | outside the window          | the upgrade checker, at 12:00 UTC                                        | no declaration's window is open |
      | no candidate                | the pull request 7 at "abc123" passed its proofs, with no candidate      | no head to check                |
      | proofs not green            | the pull request 7 at "abc123" made its candidate, its proofs red        | no head to check                |
      | a fork's head               | a fork's pull request 7 at "abc123" made its candidate and passed its proofs | no head to check            |
      | GitHub cannot be read       | GitHub cannot be read                                                    | no head to check                |
      | no declaration              | release-state declares no upgrade check                                  | no declaration's window is open |

  Scenario Outline: A declaration that is wrong is said in the log, and nothing starts: <fault>
    Given the pull request 7 at "abc123" made its candidate and passed its proofs
    And release-state's upgrade check declaration has <fault>
    When the upgrade checker looks
    Then it started nothing, saying "no declaration's window is open"
    And the log says "<said>"

    Examples:
      | fault                    | said                                          |
      | text that is not JSON    | upgrade-checks.json is not JSON               |
      | the version 2            | is not {"version": 1, "checks": {...}}        |
      | no deadline              | needs unit, need, image, candidates           |
      | the window "1:00-4:00"   | window is not HH:MM-HH:MM                     |

  Scenario: A row the journal refuses is said in the log; the check still runs
    Given the pull request 7 at "abc123" made its candidate and passed its proofs
    And storage refuses every write once the check starts
    When the upgrade checker looks
    Then the log says "the journal refused a row"

  Scenario: The engine's own run with no row of its own changes no row
    When the engine is asked to start "upgrade-check" through "pg.database:postgres"
    And that run's executor walks "pg.database:postgres" to ready, and exits 0
    And the upgrade check's end is judged
    Then no status was set

  Scenario: A declaration the engine refuses to start leaves an error row, and no status
    Given the pull request 7 at "abc123" made its candidate and passed its proofs
    And release-state declares an upgrade check of "pg.database:other" for Sustenaut/notifier, from 01:00 to 04:00
    When the upgrade checker looks
    Then it started nothing, saying "no head to check"
    And the upgrade journal's last row is "error", saying "the unit notifier has no need pg.database:other"
    And no status was set
    And the log says "not started"

  Scenario: A status GitHub refuses is said in the log; the row keeps the outcome
    Given the pull request 7 at "abc123" made its candidate and passed its proofs
    And GitHub refuses every status
    When the upgrade checker looks
    Then the upgrade journal's last row is "started" for pull request 7 at "abc123", naming release-state's commit
    And the log says "status pending not set"
    And the upgrade journal's last row says the status "pending" was not set

  Scenario: After a restart, a check whose run ended or is gone is closed as an error
    Given the pull request 7 at "abc123" made its candidate and passed its proofs
    When the upgrade checker looks
    And the engine restarts
    Then "abc123" got the status "error", saying "could not run: see run", linked to the run page
    And the upgrade journal's last row is "error", saying "failed"

  Scenario: After a restart, a row whose run is no longer kept is closed as an error
    Given the upgrade journal holds a started row for "abc123" whose run is gone
    When the upgrade checker starts
    Then "abc123" got the status "error", saying "could not run: see run", linked to the site
    And the upgrade journal's last row is "error", saying "its run is gone: the engine restarted"

  Scenario: A person asks a head to be checked again, and it is, on the next look
    Given the pull request 7 at "abc123" made its candidate and passed its proofs
    When the upgrade checker looks
    And a person asks the run to be checked again
    Then the answer is 409, saying "still running"
    When the run's executor walks "pg.database:postgres" to ready, and exits 0
    And the upgrade check's end is judged
    And a person asks the run to be checked again
    Then the answer is 202, saying "next round inside its window"
    When the upgrade checker looks
    Then it started a run of "upgrade-check" of "ghcr.io/x/notifier:candidate-abc123" through "pg.database:postgres"

  Scenario: Only an upgrade check's run is checked again
    Given the upgrade checker is not this engine's
    And the pull request 7 at "abc123" made its candidate and passed its proofs
    When a GitHub run asks for a live fulfil
    And a person asks the run to be checked again
    Then the answer is 409, saying "runs no upgrade checks"

  Scenario: A run that is not an upgrade check is not checked again
    When a GitHub run asks for a live fulfil
    And a person asks the run to be checked again
    Then the answer is 409, saying "not an upgrade check"

  Scenario Outline: The engine starts by itself only a declared upgrade check: <why>
    When the engine is asked to start <asked>
    Then it is refused, saying "<said>"

    Examples:
      | why                         | asked                                                 | said                                                |
      | a person's operation        | "access-remove" through "pg.database:postgres"        | starts no access-remove by itself without a declaration |
      | no declaration's commit     | "upgrade-check" through "pg.database:postgres", undeclared | starts no upgrade-check by itself without a declaration |
      | a unit never walked         | "upgrade-check" through "pg.database:postgres" in "other" | has no such unit                                  |
      | a journal that refuses      | "upgrade-check" through "pg.database:postgres", the journal refusing | the journal refused it                  |

  Scenario: The engine's own upgrade check needs live runs
    Given an engine without live runs
    When the engine is asked to start "upgrade-check" through "pg.database:postgres"
    Then it is refused, saying "no live runs"

  Scenario: A window may pass midnight
    Given release-state declares an upgrade check of "pg.database:postgres" for Sustenaut/notifier, from 23:00 to 02:00
    When the window is looked at, at 23:30, 01:00, 02:00 and 12:00 UTC
    Then the window was open, open, shut and shut

  Scenario: GitHub's side: open pull requests and workflow runs, through the Caller
    Given GitHub answers for Sustenaut/notifier: pull request 7 at "abc123" from itself, 8 at "def456" from a fork
    And on "abc123" the workflow "notifier-candidate" ran twice, the latest passing, and "notifier-proofs" failed
    When GitHub is read for Sustenaut/notifier's heads and their workflows
    Then GitHub's heads of Sustenaut/notifier are 7 at "abc123"
    And on "abc123" "notifier-candidate" passed, "notifier-proofs" did not, and "other" never ran

  Scenario: GitHub's side: the status, through the Caller, with a token of its own
    Given GitHub answers for Sustenaut/notifier: pull request 7 at "abc123" from itself, 8 at "def456" from a fork
    When the status "success" is set on "abc123"
    Then GitHub was asked "POST /repos/Sustenaut/notifier/statuses/abc123" as "status", with a token for "notifier"
    And the status said "passed", in the context "upgrade-on-backup", linked to "https://convergence.example/runs/r1"
