Feature: Drills: the newest backup restored beside the live database, checked and deleted
  A state repository declares it in drills.json. The engine starts one by itself inside the
  declaration's window when none passed in its days, once a night; a person starts one at any
  time. Its Job is stripped as an upgrade check's is, also for a person. A drill and an upgrade
  check use the same scratch namespace, so one of them runs at a time, and a drill that is due
  goes first.

  Background:
    Given the Job executor, and the live needs "k8s.secret:a" ready, "pg.database:postgres" ready after "k8s.secret:a"
    And the console, for a person in "needs-heal"
    And release-state declares a drill of "pg.database:postgres" for Sustenaut/notifier every 30 days, from 01:00 to 02:30
    And the engine's drills, at "2026-12-15 01:10"

  Scenario: A drill that is due starts by itself, and what it found is kept
    When the drills are looked at
    Then a drill of "pg.database:postgres" runs, asked by nobody
    And its Job runs as "upgrade-check" with its own token mounted, for 3600 seconds and the grace
    And its Job gets no credentials of the namespace's, no walk secret and no GitHub token
    When the drill passes, saying "fact: slot a; fact: backup_time 2026-12-15T00:00:00Z; fact: until 2026-12-15T01:05:00Z; fact: seconds 154"
    Then the backup's last try is "success", because ""
    And the backup's last try says slot "a", backup "2026-12-15T00:00:00Z", until "2026-12-15T01:05:00Z", 154 seconds
    And the backup is not due
    And observability is told the drill is "ready"
    When the drills are looked at
    Then no drill starts: "no drill is due now"

  Scenario Outline: When the next one is due: <why>
    Given a drill that passed at "2026-12-15 02:20"
    And it is now "<now>"
    When the drills are looked at
    Then <outcome>

    Examples:
      | why                                      | now              | outcome                                               |
      | the night before                         | 2027-01-13 01:10 | no drill starts: "no drill is due now"                |
      | the same night, though earlier in it     | 2027-01-14 01:10 | a drill of "pg.database:postgres" runs, asked by nobody |
      | due, but outside the window              | 2027-01-14 12:00 | no drill starts: "no drill is due now"                |

  Scenario: A drill that failed is said to people, and tried again the next night, not before
    When the drills are looked at
    And the drill fails, saying "DRILL FAILED: a segment is missing; fact: slot a"
    Then the backup's last try is "failure", because "a segment is missing"
    And observability is told the drill is "drift"
    When the drills are looked at
    Then no drill starts: "no drill is due now"
    Given it is now "2026-12-16 01:10"
    When the drills are looked at
    Then a drill of "pg.database:postgres" runs, asked by nobody
    When the drill passes, saying "fact: slot a; fact: seconds 150"
    Then observability is told the drill is "ready"
    And the backup's last try says slot "a", backup "", until "", 150 seconds

  Scenario: A drill that could not run is no failure of the backup
    When the drills are looked at
    And the drill's run ends with exit 1
    Then the backup's last try is "error", because "executor lost: it exited (1) before this need ended"
    And observability is told the drill is "ready"

  Scenario Outline: Too long without one that passed: <now>
    Given it is now "<now>"
    When the engine walks the service
    Then observability is told the drill is "<state>"

    Examples:
      | now              | state |
      | 2027-01-23 01:00 | ready |
      | 2027-01-24 01:20 | drift |

  Scenario: The days since a declaration was first read survive a restart
    Given it is now "2027-01-24 01:20"
    When the drills start again
    Then observability is told the drill is "drift"

  Scenario Outline: One look that could not read the declarations doesn't begin the days anew: <why>
    Given it is now "2027-01-24 01:20"
    When the engine walks the service while <why>
    Then observability is told the drill is "drift"

    Examples:
      | why                         |
      | drills.json is no JSON      |
      | the clone is gone           |
      | drills.json can't be opened |

  Scenario: A declaration taken out and put back begins its days anew
    Given it is now "2027-01-24 01:20"
    When the engine walks the service while drills.json is taken out
    Then observability is told the drill is "ready"

  Scenario: A drill whose state can't be told leaves the walk's own needs told
    Given the drills' state can't be told
    When the engine walks the service
    Then observability is told of the needs alone
    And the log says "no state besides its needs (KeyError)"

  Scenario: A person tries the backup at once, as themselves, with the same stripped Job
    Given it is now "2026-12-15 12:00"
    When the person tries the backup
    Then a drill of "pg.database:postgres" runs, asked by the person
    And its Job runs as "upgrade-check" with its own token mounted, for 3600 seconds and the grace
    And its Job gets no credentials of the namespace's, no walk secret and no GitHub token
    And the backup can't be tried now: "A drill of notifier is running"
    When the person tries the backup
    Then the console is refused: "A drill of notifier is running, and only one restore runs at a time."
    When the drill fails, saying "DRILL FAILED: a segment is missing"
    And the person tries it again
    Then a drill of "pg.database:postgres" runs, asked by the person

  Scenario: A person's drill does not use up the night's own try
    When the person tries the backup
    And the drill's run ends with exit 1
    And the drills are looked at
    Then a drill of "pg.database:postgres" runs, asked by nobody

  Scenario: A press that could not start says why, and is not kept as a try
    Given the unit notifier is frozen
    When the person tries the backup
    Then the console is refused: "That unit is frozen while it is being updated"
    And the backup was never tried

  Scenario: A drill that could not start by itself is kept, and not tried again that night
    Given the unit notifier is frozen
    When the drills are looked at
    Then no drill starts: "no drill could be started"
    And the backup's last try is "error", because "that unit is frozen while it is being updated. See Jobs in the console"

  Scenario: An upgrade check waits for a drill that is due, and for one that runs
    Given release-state declares an upgrade check of "pg.database:postgres" for Sustenaut/notifier, from 01:00 to 04:00
    And the pull request 7 at "abc123" made its candidate and passed its proofs
    When the upgrade checker looks
    Then it started nothing, saying "a drill is due first"
    When the drills are looked at
    And the upgrade checker looks
    Then it started nothing, saying "a drill is running"
    When the drill passes, saying "fact: slot a"
    And the upgrade checker looks
    Then it started a run of "upgrade-check" of "ghcr.io/x/notifier:candidate-abc123" through "pg.database:postgres"
    When the person tries the backup
    Then the console is refused: "An upgrade check of notifier is running"

  Scenario: A drill waits for a running upgrade check
    Given a drill that passed at "2026-12-15 01:05"
    And release-state declares an upgrade check of "pg.database:postgres" for Sustenaut/notifier, from 01:00 to 04:00
    And the pull request 7 at "abc123" made its candidate and passed its proofs
    When the upgrade checker looks
    Given it is now "2027-01-20 01:10"
    When the drills are looked at
    Then no drill starts: "an upgrade check of notifier is running"
    When the upgrade check passes
    And the drills are looked at
    Then a drill of "pg.database:postgres" runs, asked by nobody

  Scenario: A drill somebody starts while the upgrade check asks GitHub goes first
    Given a drill that passed at "2026-12-15 01:05"
    And release-state declares an upgrade check of "pg.database:postgres" for Sustenaut/notifier, from 01:00 to 04:00
    And the pull request 7 at "abc123" made its candidate and passed its proofs
    And a person tries the backup while GitHub is asked
    When the upgrade checker looks
    Then it started nothing, saying "a drill is running"

  Scenario: A drill whose run is gone after a restart is closed
    Given the drills' journal holds a started drill whose run is gone
    When the drills start again
    Then the backup's last try is "error", because "its run is gone: the engine restarted"

  Scenario: A drill whose run ended while the engine was down is judged at the start
    When the drills are looked at
    And the drill passes before the engine writes it, and the drills start again
    Then the backup's last try is "success", because ""
    When that run's end is told once more
    Then the backup's last try is "success", because ""

  Scenario: One tried again after its declaration was taken out is refused
    When the person tries the backup
    And the drill fails, saying "DRILL FAILED: a segment is missing"
    Given release-state declares no drill
    When the person asks it again
    Then the console is refused: "No state repository declares a drill of that"

  Scenario: Nothing declared: Health says so, and nothing is started or told
    Given release-state declares no drill
    When the drills are looked at
    Then no drill starts: "no drill is due now"
    And the backup is not declared
    And the job "backup.drill" can't be started: "No state repository declares a drill."
    And observability is told nothing of a drill

  Scenario: A service without such a database has no backup to show
    Given the last walk found "k8s.secret:a" ready graded auto
    When the console opens the service
    Then the service has no backup

  Scenario: Storage refusing the row leaves the drill running, and the log says it
    Given the journal refuses the drills' rows
    When the drills are looked at
    Then a drill of "pg.database:postgres" runs, asked by nobody
    And the log says "drill: the journal refused a row"

  Scenario Outline: A drills.json that is wrong declares nothing, and the log says why: <fault>
    Given the drills.json has <fault>
    When the drills are looked at
    Then no drill starts: "no drill is due now"
    And the log says "<said>"

    Examples:
      | fault                    | said                                    |
      | no JSON                  | drills.json is not JSON                 |
      | version 2                | drills.json is not {"version": 1        |
      | every_days 0             | every_days (1 to 90)                    |
      | every_days true          | every_days (1 to 90)                    |
      | deadline_minutes 361     | deadline_minutes (10 to 360)            |
      | account ""               | needs unit, need, account               |
      | more "x"                 | and nothing else                        |
      | window "1:00-2:00"       | window is not HH:MM-HH:MM               |
