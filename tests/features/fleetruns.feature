Feature: Fleet runs, started by the engine at their times
  release-state's fleet-runs.json names the fleet-wide workflows the engine dispatches:
  at their times (UTC), within late_after_minutes after, or when a file they name
  changes. Each start is a journal row written before the dispatch, so a restart never
  dispatches twice; the run GitHub made is then found (event workflow_dispatch, the
  engine's App, created at or after the row) and followed to its end. One run in
  flight per workflow: a due time waits while one is, and is skipped once its
  lateness runs out. A person may Run now from the console.

  Background:
    Given release-state declares the fleet run "nightly" of "Sustenaut/release-controlplane/.github/workflows/fleet-nightly.yml" at "02:41", late after 60 minutes
    And the fleet runner, first looking at 2026-12-18T00:00:00Z

  Scenario: Nothing starts before the time
    When the fleet runner looks at 2026-12-18T02:40:00Z
    Then no workflow was dispatched

  Scenario: At its time the run is journaled, then dispatched, then followed to its end
    When the fleet runner looks at 2026-12-18T02:42:00Z
    Then "fleet-nightly.yml" was dispatched on "main" with the inputs "{}"
    And the journal was written before the dispatch
    And the last fleet row of "nightly" is "dispatched", for the time 2026-12-18T02:41:00Z, by "schedule"
    Given GitHub shows the engine's run 501 of "fleet-nightly.yml", created at 2026-12-18T02:42:03Z, "in_progress"
    When the fleet runner looks at 2026-12-18T02:43:00Z
    Then the last fleet row of "nightly" is "in_progress", its GitHub run 501
    Given GitHub's run 501 ended "success"
    When the fleet runner looks at 2026-12-18T05:00:00Z
    Then the last fleet row of "nightly" is "success", its GitHub run 501
    And "fleet-nightly.yml" was dispatched 1 time

  Scenario: A restart after the row was written dispatches nothing again
    When the fleet runner looks at 2026-12-18T02:42:00Z
    And the engine restarts
    And the fleet runner looks at 2026-12-18T02:43:00Z
    Then "fleet-nightly.yml" was dispatched 1 time

  Scenario: A run someone else started is not taken for the engine's
    Given GitHub shows a person's run 400 of "fleet-nightly.yml", created at 2026-12-18T02:42:01Z, "completed"
    When the fleet runner looks at 2026-12-18T02:42:00Z
    And the fleet runner looks at 2026-12-18T02:43:00Z
    Then the last fleet row of "nightly" is "dispatched", its GitHub run 0

  Scenario: A due time waits while the workflow has a run in flight, then starts
    Given GitHub shows a person's run 400 of "fleet-nightly.yml", created at 2026-12-18T02:30:00Z, "in_progress"
    When the fleet runner looks at 2026-12-18T02:42:00Z
    Then no workflow was dispatched
    And the fleet runner said "nightly: waits, GitHub shows a run of Sustenaut/release-controlplane/.github/workflows/fleet-nightly.yml queued or in progress"
    Given GitHub's run 400 ended "success"
    When the fleet runner looks at 2026-12-18T03:00:00Z
    Then "fleet-nightly.yml" was dispatched 1 time

  Scenario: A time whose lateness runs out with no start is skipped, and said
    Given GitHub shows a person's run 400 of "fleet-nightly.yml", created at 2026-12-18T02:30:00Z, "in_progress"
    When the fleet runner looks at 2026-12-18T02:42:00Z
    And the fleet runner looks at 2026-12-18T03:45:00Z
    Then no workflow was dispatched
    And the last fleet row of "nightly" is "skipped", for the time 2026-12-18T02:41:00Z, by "schedule"

  Scenario: A cancelled run leaves its time open, so it starts again
    When the fleet runner looks at 2026-12-18T02:42:00Z
    Given GitHub shows the engine's run 501 of "fleet-nightly.yml", created at 2026-12-18T02:42:03Z, "completed"
    And GitHub's run 501 ended "cancelled"
    When the fleet runner looks at 2026-12-18T02:43:00Z
    And the fleet runner looks at 2026-12-18T02:44:00Z
    Then "fleet-nightly.yml" was dispatched 2 times

  Scenario: A refused dispatch is journaled and tried again while the time is open
    Given GitHub refuses the next dispatch
    When the fleet runner looks at 2026-12-18T02:42:00Z
    Then the last fleet row of "nightly" is "not-started", for the time 2026-12-18T02:41:00Z, by "schedule"
    When the fleet runner looks at 2026-12-18T02:43:00Z
    Then "fleet-nightly.yml" was dispatched 1 time
    And the last fleet row of "nightly" is "dispatched", for the time 2026-12-18T02:41:00Z, by "schedule"

  Scenario: A time before the engine first looked is not skipped
    Given the fleet runner, first looking at 2026-12-18T05:00:00Z
    When the fleet runner looks at 2026-12-18T05:01:00Z
    Then no workflow was dispatched
    And no fleet row was written

  Scenario: A change to a named file starts the run, once per change
    Given release-state's fleet run "nightly" also starts when "floors.json" changes
    When the fleet runner looks at 2026-12-18T10:00:00Z
    Then no workflow was dispatched
    Given release-state's "floors.json" changes
    When the fleet runner looks at 2026-12-18T10:01:00Z
    And GitHub shows the engine's run 502 of "fleet-nightly.yml", created at 2026-12-18T10:01:02Z, "completed"
    And GitHub's run 502 ended "success"
    And the fleet runner looks at 2026-12-18T10:02:00Z
    And the fleet runner looks at 2026-12-18T10:03:00Z
    Then "fleet-nightly.yml" was dispatched 1 time
    And the last fleet row of "nightly" is "success", its GitHub run 502

  Scenario Outline: A file the engine can't start runs from starts nothing, and says why
    Given release-state's fleet-runs.json is <fault>
    When the fleet runner looks at 2026-12-18T02:42:00Z
    Then no workflow was dispatched
    And the log says "<said>"

    Examples:
      | fault                        | said                                              |
      | not JSON                     | Sustenaut/release-state/fleet-runs.json is not JSON |
      | of another owner's workflow  | is not sustenaut's                                |
      | of the version 2             | version must be 1                                 |

  # --- Run now ---------------------------------------------------------------------------

  Scenario: Run now dispatches the declared inputs, journaled with the person
    When "ops@example.com" at the console starts the job "fleet-run.nightly" at 2026-12-18T10:00:00Z
    Then "fleet-nightly.yml" was dispatched 1 time
    And the last fleet row of "nightly" is "dispatched", by "ops@example.com"

  Scenario: A run that only a person starts goes at their press and no other time
    Given release-state declares the fleet run "wave" of "Sustenaut/release-controlplane/.github/workflows/release-wave.yml", by hand
    When the fleet runner looks at 2026-12-18T01:00:00Z
    Then no workflow was dispatched
    And the last look of "wave" announces no time, late after 0 minutes, at release-state's commit
    When "ops@example.com" at the console lists the jobs
    Then the job "fleet-run.wave" runs "Only when someone runs it", next at "", blocked: ""
    When "ops@example.com" at the console starts the job "fleet-run.wave" at 2026-12-18T10:00:00Z
    Then "release-wave.yml" was dispatched 1 time
    And the last fleet row of "wave" is "dispatched", by "ops@example.com"

  Scenario: Run now is refused while the workflow has a run in flight
    Given GitHub shows a person's run 400 of "fleet-nightly.yml", created at 2026-12-18T09:30:00Z, "in_progress"
    When "ops@example.com" at the console starts the job "fleet-run.nightly" at 2026-12-18T10:00:00Z
    Then the press is refused, saying "queued or in progress"
    And no workflow was dispatched

  Scenario: An engine that starts no fleet runs has no such job
    When "ops@example.com" at the console of an engine that starts none starts the job "fleet-run.nightly"
    Then the press is refused with 404

  # --- What can go wrong ----------------------------------------------------------------

  Scenario: A state repository without the file declares no run, and says nothing
    Given release-state has no fleet-runs.json
    When the fleet runner looks at 2026-12-18T02:42:00Z
    Then no workflow was dispatched
    And the log says nothing

  Scenario: A run declared by two state repositories starts once, from the first, and is said
    Given "Sustenaut/release-state-2" also declares the fleet run "nightly" of "Sustenaut/release-controlplane/.github/workflows/fleet-nightly.yml" at "03:41", late after 60 minutes
    When the fleet runner looks at 2026-12-18T02:42:00Z
    Then "fleet-nightly.yml" was dispatched 1 time
    And the log says "Sustenaut/release-state-2/fleet-runs.json: run nightly is declared twice; the first one stands"

  Scenario: A journal that refuses a row stops the look, and says why
    Given the journal refuses rows
    When the fleet runner looks at 2026-12-18T02:42:00Z, and is refused
    Then no workflow was dispatched
    And the refusal says "the fleet-runs journal refused a row (StorageDown)"

  Scenario: GitHub that can't be read starts nothing, and is said
    Given GitHub can't be read
    When the fleet runner looks at 2026-12-18T02:42:00Z
    Then no workflow was dispatched
    And the fleet runner said "nightly: GitHub could not be read (RuntimeError)"

  Scenario: A started run is followed again once GitHub can be read
    When the fleet runner looks at 2026-12-18T02:42:00Z
    And GitHub can't be read
    And the fleet runner looks at 2026-12-18T02:43:00Z
    Then the fleet runner said "Sustenaut/release-controlplane/.github/workflows/fleet-nightly.yml: GitHub could not be read (RuntimeError)"
    And the last fleet row of "nightly" is "dispatched", its GitHub run 0

  Scenario: A dispatch whose run never shows is journaled lost, and its time is not started again
    When the fleet runner looks at 2026-12-18T02:42:00Z
    And the fleet runner looks at 2026-12-18T02:53:00Z
    Then the fleet runner said "nightly: lost"
    And the last fleet row of "nightly" is "lost", for the time 2026-12-18T02:41:00Z, by "schedule"
    And "fleet-nightly.yml" was dispatched 1 time

  Scenario: An engine stopped between the row and the dispatch finds the run if GitHub made it
    Given the engine stops during the next dispatch
    When the fleet runner looks at 2026-12-18T02:42:00Z
    And the engine restarts
    And GitHub shows the engine's run 501 of "fleet-nightly.yml", created at 2026-12-18T02:42:03Z, "in_progress"
    And the fleet runner looks at 2026-12-18T02:43:00Z
    Then the last fleet row of "nightly" is "in_progress", its GitHub run 501

  Scenario: An engine stopped between the row and the dispatch starts the time again if GitHub made no run
    Given the engine stops during the next dispatch
    When the fleet runner looks at 2026-12-18T02:42:00Z
    And the engine restarts
    And the fleet runner looks at 2026-12-18T02:53:00Z
    Then the fleet runner said "nightly: not-started"
    And "fleet-nightly.yml" was dispatched 1 time
    And the last fleet row of "nightly" is "dispatched", for the time 2026-12-18T02:41:00Z, by "schedule"

  Scenario Outline: The end of a run is seen <when>
    Given the fleet runner started "nightly", run 501 of "fleet-nightly.yml", at 2026-12-18T02:42:00Z
    And <before>
    And GitHub's run 501 ended "success"
    When <seconds> seconds pass in the fleet runner's loop
    Then the last fleet row of "nightly" is "<state>", its GitHub run 501

    Examples:
      | when                                     | before                                     | seconds | state       |
      | within seconds once it said it is ending | the run said it is at its last step        | 5       | success     |
      | at the next look, when it said nothing   | nothing is heard of the run                | 5       | in_progress |
      | at the next look, when it said nothing   | nothing is heard of the run                | 60      | success     |
      | at the next look, long after it said so  | the run said it is at its last step early  | 5       | in_progress |

  Scenario: A followed run GitHub no longer lists keeps its last state
    When the fleet runner looks at 2026-12-18T02:42:00Z
    And GitHub shows the engine's run 501 of "fleet-nightly.yml", created at 2026-12-18T02:42:03Z, "in_progress"
    And the fleet runner looks at 2026-12-18T02:43:00Z
    And GitHub no longer lists run 501
    And the fleet runner looks at 2026-12-18T02:44:00Z
    Then the last fleet row of "nightly" is "in_progress", its GitHub run 501

  Scenario: A time is tried at most three times
    Given GitHub refuses the next 3 dispatches
    When the fleet runner looks at 2026-12-18T02:42:00Z
    And the fleet runner looks at 2026-12-18T02:43:00Z
    And the fleet runner looks at 2026-12-18T02:44:00Z
    And the fleet runner looks at 2026-12-18T02:45:00Z
    Then no workflow was dispatched
    And "nightly" has 3 fleet rows

  Scenario: Through the engine's Caller, runs and the default branch are read with the rounds' token, a dispatch is sent with one minted for its repository
    When the fleet runs adapter reads "Sustenaut/release-controlplane" and dispatches "fleet-nightly.yml" on its default branch
    Then the Caller was asked, in order:
      | token        | method | path                                                                                  | operation |
      | read         | GET    | /repos/Sustenaut/release-controlplane                                                 |           |
      | read         | GET    | /repos/Sustenaut/release-controlplane/actions/workflows/fleet-nightly.yml/runs?per_page=30 |           |
      | dispatch:release-controlplane | POST | /repos/Sustenaut/release-controlplane/actions/workflows/fleet-nightly.yml/dispatches | dispatch  |
    And the adapter read the default branch "trunk" and run 77 by "sustenaut-convergence[bot]"

  # --- At the console, when it can't ---------------------------------------------------------

  Scenario: The console is told a run's days, the files it starts on, and what is wrong with a file
    Given release-state's fleet run "nightly" runs on "mon,thu"
    And release-state's fleet run "nightly" also starts when "floors.json" changes
    And "Sustenaut/release-state-2" also declares the fleet run "nightly" of "Sustenaut/release-controlplane/.github/workflows/fleet-nightly.yml" at "03:41", late after 60 minutes
    Given the clock says 2026-12-18T01:00:00Z
    When "ops@example.com" at the console lists the jobs
    Then the job "fleet-run.nightly" runs "Mon, Thu at 02:41 UTC. When floors.json changes", next at "2026-12-21T02:41:00Z", blocked: ""
    And what is wrong with the files is said: "declared twice"

  Scenario: Run now of a run nobody declared is refused
    When "ops@example.com" at the console starts the job "fleet-run.weekly" at 2026-12-18T10:00:00Z
    Then the press is refused with 404

  Scenario: Run now while the engine's own start is in flight is refused
    When the fleet runner looks at 2026-12-18T02:42:00Z
    And "ops@example.com" at the console starts the job "fleet-run.nightly" at 2026-12-18T02:45:00Z
    Then the press is refused, saying "A run of nightly is going"
    And "fleet-nightly.yml" was dispatched 1 time

  Scenario: A look announces each run's next time every 30 minutes, for observability
    When the fleet runner looks at 2026-12-18T00:01:00Z
    Then the fleet facts hold 1 looks of "nightly"
    And the last look of "nightly" announces 2026-12-18T02:41:00Z, late after 60 minutes, at release-state's commit
    When the fleet runner looks at 2026-12-18T00:30:00Z
    Then the fleet facts hold 1 looks of "nightly"
    When the fleet runner looks at 2026-12-18T00:31:00Z
    Then the fleet facts hold 2 looks of "nightly"

  Scenario: A new commit of the file is looked at at once
    When the fleet runner looks at 2026-12-18T00:01:00Z
    And release-state declares the fleet run "nightly" of "Sustenaut/release-controlplane/.github/workflows/fleet-nightly.yml" at "03:10", late after 90 minutes
    And the fleet runner looks at 2026-12-18T00:02:00Z
    Then the fleet facts hold 2 looks of "nightly"
    And the last look of "nightly" announces 2026-12-18T03:10:00Z, late after 90 minutes, at release-state's commit

  Scenario: Each change of a start's state is a fact, its newest state only in each look
    When the fleet runner looks at 2026-12-18T02:42:00Z
    Then the fleet facts hold 1 starts of "nightly"
    And the last start fact of "nightly" is "dispatched", a time start for 2026-12-18T02:41:00Z by "schedule", its GitHub run 0
    And the last start fact of "nightly" is late after 60 minutes
    Given GitHub shows the engine's run 501 of "fleet-nightly.yml", created at 2026-12-18T02:42:03Z, "in_progress"
    When the fleet runner looks at 2026-12-18T02:43:00Z
    And the fleet runner looks at 2026-12-18T02:44:00Z
    Then the fleet facts hold 2 starts of "nightly"
    And the last start fact of "nightly" is "in_progress", a time start for 2026-12-18T02:41:00Z by "schedule", its GitHub run 501

  Scenario: A restart says no start again
    When the fleet runner looks at 2026-12-18T02:42:00Z
    And the engine restarts
    And the fleet runner looks at 2026-12-18T02:43:00Z
    Then the fleet facts hold 1 starts of "nightly"

  Scenario: A skipped time is a fact, with why
    Given GitHub shows a person's run 400 of "fleet-nightly.yml", created at 2026-12-18T02:30:00Z, "in_progress"
    When the fleet runner looks at 2026-12-18T03:45:00Z
    Then the last start fact of "nightly" is "skipped", a skip start for 2026-12-18T02:41:00Z by "schedule", its GitHub run 0
    And the last start fact of "nightly" says why "no start within 60 minutes of 2026-12-18T02:41:00Z"

  Scenario: A token GitHub would not mint says what most likely caused it
    Given GitHub refuses the next dispatch, saying "github.app-token mint-in-app: HTTP 422"
    When the fleet runner looks at 2026-12-18T02:42:00Z
    Then the last fleet row of "nightly" says why "does the engine App's installation have Actions write and access to Sustenaut/release-controlplane?"
    And the last start fact of "nightly" is "not-started", a time start for 2026-12-18T02:41:00Z by "schedule", its GitHub run 0
    And the last start fact of "nightly" says why "HTTP 422"

  Scenario: A long refusal is cut so its hint still fits the fact's 300 characters
    Given GitHub refuses the next dispatch, saying "github.app-token mint-in-app: HTTP 422 and then a very long answer from GitHub, said again and again and again and again and again and again and again and again and again and again and again and again and again and again and again and again and again and again and again and again and again"
    When the fleet runner looks at 2026-12-18T02:42:00Z
    Then every fleet fact's why is at most 300 characters
    And the last start fact of "nightly" says why "access to Sustenaut/release-controlplane?)"

  Scenario: Run now is a person's start fact, with their email in the fact only
    When "ops@example.com" at the console starts the job "fleet-run.nightly" at 2026-12-18T10:00:00Z
    Then the last start fact of "nightly" is "dispatched", a person start for no time by "ops@example.com", its GitHub run 0

  Scenario: Facts storage refuses are said and dropped; the journal is the record
    Given storage refuses the fleet facts
    When the fleet runner looks at 2026-12-18T02:42:00Z
    Then the log says "convergence: fleet runs: no facts put (RuntimeError)"
    And the last fleet row of "nightly" is "dispatched", for the time 2026-12-18T02:41:00Z, by "schedule"
    And no fleet facts were put

  Scenario: Without a buffer, no facts are put
    Given the fleet runner has no buffer
    When the fleet runner looks at 2026-12-18T02:42:00Z
    Then "fleet-nightly.yml" was dispatched 1 time
    And no fleet facts were put

  # --- As jobs, with their runs --------------------------------------------------------------

  Scenario: A fleet run is a job, blocked while it goes, and each start is a run
    Given the clock says 2026-12-18T01:00:00Z
    When "ops@example.com" at the console lists the jobs
    Then the job "fleet-run.nightly" runs "Every day at 02:41 UTC", next at "2026-12-18T02:41:00Z", blocked: ""
    When "ops@example.com" at the console starts the job "fleet-run.nightly"
    Then the run given is "asked" at "GitHub was asked to start it", by "ops@example.com" because "Run now", and may be asked ""
    When "ops@example.com" at the console lists the jobs
    Then the job "fleet-run.nightly" runs "Every day at 02:41 UTC", next at "2026-12-18T02:41:00Z", blocked: "A run of nightly is going: wait for it to end."

  Scenario: A start that GitHub refused is failed, and may be started again
    Given the clock says 2026-12-18T01:00:00Z
    And GitHub refuses the next dispatch
    When "ops@example.com" at the console starts the job "fleet-run.nightly"
    Then the press is refused with 409
    When "ops@example.com" at the console lists the runs
    Then the newest run is "failed" at "Not started", and may be asked "Run nightly again"
    Given the clock says 2026-12-18T01:01:00Z
    When "ops@example.com" at the console asks "again" of the newest run
    Then the run given is "asked" at "GitHub was asked to start it", by "ops@example.com" because "Run now", and may be asked ""
    When "ops@example.com" at the console lists the runs
    Then 2 runs are listed, the older one with nothing to ask

  Scenario: A failed start of a run that nobody declares any more is not started again
    Given the clock says 2026-12-18T01:00:00Z
    And GitHub refuses the next dispatch
    When "ops@example.com" at the console starts the job "fleet-run.nightly"
    And "ops@example.com" at the console lists the runs
    Given release-state no longer declares the fleet run "nightly"
    When "ops@example.com" at the console asks "again" of the newest run
    Then the press is refused, saying "no run nightly is declared"

  Scenario: Two fleet runs of one workflow do not go at once
    Given release-state declares the fleet run "weekend" of "Sustenaut/release-controlplane/.github/workflows/fleet-nightly.yml", by hand
    When "ops@example.com" at the console starts the job "fleet-run.nightly" at 2026-12-18T10:00:00Z
    And "ops@example.com" at the console starts the job "fleet-run.weekend" at 2026-12-18T10:01:00Z
    Then the press is refused, saying "is in flight"
    And "fleet-nightly.yml" was dispatched 1 time

  Scenario Outline: What GitHub says of a run is said as a person says it: <github>
    Given release-state declares the fleet run "wave" of "Sustenaut/release-controlplane/.github/workflows/release-wave.yml", by hand
    When "ops@example.com" at the console starts the job "fleet-run.wave" at 2026-12-18T10:00:00Z
    Given GitHub shows the engine's run 501 of "release-wave.yml", created at 2026-12-18T10:00:03Z, "in_progress"
    And GitHub's run 501 ended "<github>"
    When the fleet runner looks at 2026-12-18T11:00:00Z
    And "ops@example.com" at the console lists the runs
    Then the run of "wave" ended "<state>" at "<step>", at 2026-12-18T11:00:00Z, because "<why>"

    Examples:
      | github    | state   | step                | why                    |
      | success   | done    | Done                |                        |
      | cancelled | stopped | Cancelled on GitHub |                        |
      | timed_out | failed  | Failed              | GitHub says: timed_out |
