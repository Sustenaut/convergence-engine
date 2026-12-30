Feature: A released package goes live by itself once staging ran it healthily
  release-state's live.json names the packages with a live service. Each minute the engine looks:
  the newest release PyPI took that live does not run yet opens a leg, journaled. The leg waits
  until staging's last deploy is green on the release's commit (or a later one that leaves the
  release code alone) and its health route has answered for ten minutes, then dispatches
  deploy-live.yml with the version, journaling the intent first. It finds the run by its name and
  reads its end: live, failed before deploying, or rolled back by the workflow itself. A restart
  picks every leg up from the journal and asks GitHub before it acts again.

  Background:
    Given live.json declares pubint's live service in Sustenaut/integrations
    And live runs "0.29.3", released at "aaa111"
    And "0.29.4" is released at "bbb222" and PyPI took it
    And staging's last deploy is green on "bbb222", and its health route answers

  Scenario: A newer release opens a leg that waits on staging, and goes live ten minutes later
    When the live deployer looks
    Then the leg "integrations-0.29.4" is "waiting-staging" in the journal
    And nothing was dispatched
    When 9 minutes pass and the live deployer looks
    Then nothing was dispatched
    When 1 minute passes and the live deployer looks
    Then deploy-live.yml was dispatched with the version "0.29.4"
    And the journal said "dispatching" before "deploying"
    And the engine is busy with "live deploying"
    When the run "deploy-live integrations 0.29.4" is in progress
    And the live deployer looks
    Then the leg "integrations-0.29.4" is "deploying" in the journal, with its run
    When "0.29.4" was deployed to live
    And the run "deploy-live integrations 0.29.4" ends "success"
    And the live deployer looks
    Then the leg "integrations-0.29.4" is "live" in the journal
    And the engine is not busy
    When the live deployer looks
    Then the leg "integrations-0.29.4" is "live" in the journal
    And deploy-live.yml was dispatched 1 time

  Scenario: A release live already runs opens nothing
    Given live runs "0.29.4", released at "bbb222"
    When the live deployer looks
    Then no leg was opened

  Scenario: A version live had once opens no leg: a person went back from it
    Given live ran "0.29.4", and a person went back to "0.29.3"
    When the live deployer looks
    Then no leg was opened

  Scenario: A green run that deployed nothing skips the leg
    Given the leg was dispatched
    When the run "deploy-live integrations 0.29.4" ends "success"
    And the live deployer looks
    Then the leg "integrations-0.29.4" is "skipped" in the journal, saying "the run deployed nothing (is the deploy switched on?)"

  Scenario: A release PyPI did not take yet opens nothing
    Given "0.29.5" is tagged at "ccc333", but PyPI did not take it
    And live runs "0.29.4", released at "bbb222"
    When the live deployer looks
    Then no leg was opened

  Scenario Outline: Staging that does not pass the gate holds the leg: <why>
    Given <staging>
    When the live deployer looks
    And 11 minutes pass and the live deployer looks
    Then nothing was dispatched
    And the live deployer said "waiting: <why>"

    Examples:
      | staging                                                            | why                                                |
      | staging has not finished a deploy                                  | no staging deploy has finished                     |
      | staging's last deploy failed                                       | staging's last deploy was failure                  |
      | staging's last deploy is green on "aaa000", before the release     | staging is not on the release's commit or later    |
      | staging's last deploy is green on "ccc333", which changes "src/a.py" | staging runs release code changed since the tag  |
      | staging's health route does not answer                            | staging's health route does not answer             |
      | a newer staging deploy is still running                            | a newer staging deploy is running                  |
      | staging's last deploy is green on "ccc333", which changes 300 files | staging runs release code changed since the tag   |

  Scenario: Staging's deploy record, once there is one, says what staging runs, not its newest run
    Given staging's last deploy failed
    And staging's newest deploy record is "success" on "bbb222"
    When the live deployer looks
    And 10 minutes pass and the live deployer looks
    Then deploy-live.yml was dispatched with the version "0.29.4"

  Scenario Outline: A staging the records do not show running the release holds the leg: <why>
    Given <staging>
    When the live deployer looks
    And 11 minutes pass and the live deployer looks
    Then nothing was dispatched
    And the live deployer said "waiting: <why>"

    Examples:
      | staging                                                         | why                                                        |
      | staging's newest deploy record is "failure" on "bbb222"         | what staging runs is unknown: its last deploy was failure     |
      | staging's newest deploy record is "in_progress" on "bbb222"     | what staging runs is unknown: its last deploy was in_progress |
      | staging's newest deploy record has no status yet                | what staging runs is unknown: its last deploy was in_progress |
      | staging went back to "aaa111" and is held there                 | staging is held at aaa111                                     |

  Scenario: A merge recorded after a hold does not end it
    Given staging went back to "aaa111" and is held there
    And a merge of "bbb222" was recorded after the hold
    When the live deployer looks
    And 11 minutes pass and the live deployer looks
    Then nothing was dispatched
    And the live deployer said "waiting: staging is held at aaa111"

  Scenario: A deploy with end-hold frees staging, and the leg goes on
    Given staging went back to "aaa111" and is held there
    And a deploy with end-hold of "bbb222" ended the hold
    When the live deployer looks
    And 10 minutes pass and the live deployer looks
    Then deploy-live.yml was dispatched with the version "0.29.4"

  Scenario: Staging on a later commit that leaves the release code alone passes the gate
    Given staging's last deploy is green on "ccc333", which changes "README.md"
    When the live deployer looks
    And 10 minutes pass and the live deployer looks
    Then deploy-live.yml was dispatched with the version "0.29.4"

  Scenario Outline: A staging that never passes skips the leg after an hour, saying why; the release stays released
    Given <staging>
    When the live deployer looks
    And 60 minutes pass and the live deployer looks
    Then the leg "integrations-0.29.4" is "skipped" in the journal, saying "<why>"
    When the live deployer looks
    Then no other leg was opened

    Examples:
      | staging                                          | why                                    |
      | staging's health route does not answer           | staging's health route does not answer |
      | staging went back to "aaa111" and is held there  | staging is held at aaa111              |

  Scenario: A person's deploy of live ends a leg still waiting
    When the live deployer looks
    And a person deploys "0.29.2" to live
    And the live deployer looks
    Then the leg "integrations-0.29.4" is "overtaken" in the journal

  Scenario: A newer release ends the leg still waiting and opens its own
    When the live deployer looks
    And "0.29.5" is released at "ccc333" and PyPI took it
    And staging's last deploy is green on "ccc333", and its health route answers
    And the live deployer looks
    Then the leg "integrations-0.29.4" is "superseded" in the journal
    And the leg "integrations-0.29.5" is "waiting-staging" in the journal

  Scenario: A run that failed before deploying fails the leg; live is unchanged
    Given the leg was dispatched
    When the run "deploy-live integrations 0.29.4" ends "failure"
    And the live deployer looks
    Then the leg "integrations-0.29.4" is "failed" in the journal, saying "the deploy failed before deploying; live is unchanged"

  Scenario: A run that failed after deploying is rolled back by the workflow, not by the engine
    Given the leg was dispatched
    When "0.29.4" was deployed to live and failed
    And the run "deploy-live integrations 0.29.4" ends "failure"
    And the live deployer looks
    Then the leg "integrations-0.29.4" is "rolling-back" in the journal
    And deploy-live.yml was dispatched 1 time
    When the live deployer looks
    Then the leg "integrations-0.29.4" is "rolling-back" in the journal
    When the run "deploy-live integrations 0.29.3 (no rollback)" is in progress
    And the live deployer looks
    Then the leg "integrations-0.29.4" is "rolling-back" in the journal, with its rollback run
    When the run "deploy-live integrations 0.29.3 (no rollback)" ends "success"
    And the live deployer looks
    Then the leg "integrations-0.29.4" is "rolled-back" in the journal

  Scenario: A rollback the workflow started before the engine saw the failure is found
    Given the leg was dispatched
    When "0.29.4" was deployed to live and failed
    And the run "deploy-live integrations 0.29.3 (no rollback)" is in progress
    And 2 minutes pass and the run "deploy-live integrations 0.29.4" ends "failure"
    And the live deployer looks
    And the run "deploy-live integrations 0.29.3 (no rollback)" ends "success"
    And the live deployer looks
    Then the leg "integrations-0.29.4" is "rolled-back" in the journal

  Scenario: A rollback that fails fails the leg
    Given the leg was dispatched
    When "0.29.4" was deployed to live and failed
    And the run "deploy-live integrations 0.29.4" ends "failure"
    And the live deployer looks
    And the run "deploy-live integrations 0.29.3 (no rollback)" ends "failure"
    And the live deployer looks
    Then the leg "integrations-0.29.4" is "failed" in the journal, saying "the deploy failed and so did its rollback"

  Scenario: No rollback run within ten minutes fails the leg
    Given the leg was dispatched
    When "0.29.4" was deployed to live and failed
    And the run "deploy-live integrations 0.29.4" ends "failure"
    And the live deployer looks
    And 11 minutes pass and the live deployer looks
    Then the leg "integrations-0.29.4" is "failed" in the journal, saying "the deploy failed and no rollback ran"

  Scenario: A dispatch with no run after ten minutes is dispatched again, twice at most
    Given the leg was dispatched
    When 5 minutes pass and the live deployer looks
    Then deploy-live.yml was dispatched 1 time
    When 6 minutes pass and the live deployer looks
    Then deploy-live.yml was dispatched 2 times
    When 11 minutes pass and the live deployer looks
    Then the leg "integrations-0.29.4" is "failed" in the journal, saying "no run after two dispatches"

  Scenario: A dispatch GitHub refused is tried again once no run came
    Given GitHub refuses dispatches
    And the leg was dispatched
    Then the leg "integrations-0.29.4" is "dispatching" in the journal
    And the live deployer said "dispatch failed"
    When GitHub takes dispatches again
    And 11 minutes pass and the live deployer looks
    Then deploy-live.yml was dispatched 1 time
    And the leg "integrations-0.29.4" is "deploying" in the journal

  Scenario: A restart mid-dispatch follows the run it finds, and dispatches nothing again
    Given the leg was dispatched, but the engine restarted before it journaled "deploying"
    And the run "deploy-live integrations 0.29.4" is in progress
    When the engine starts again
    And the live deployer looks
    Then deploy-live.yml was dispatched 1 time
    And the leg "integrations-0.29.4" is "deploying" in the journal, with its run

  Scenario: A journal that refuses the intent dispatches nothing
    When the live deployer looks
    And the journal refuses the next write
    And 10 minutes pass and the live deployer looks
    Then nothing was dispatched
    And the live deployer said "not dispatched: the journal refused"
    And the leg "integrations-0.29.4" is "waiting-staging" in the journal

  Scenario: A journal that refuses a new leg opens none, and the next look opens it
    Given the journal refuses the next write
    When the live deployer looks
    Then no leg was opened
    When the live deployer looks
    Then the leg "integrations-0.29.4" is "waiting-staging" in the journal

  Scenario: An engine that cannot read the journal opens nothing until it can
    Given storage refuses reads
    When the engine starts again
    And the live deployer looks
    Then the engine said "the journal could not be read back"
    And no leg was opened
    When storage reads again
    And the live deployer looks
    Then the leg "integrations-0.29.4" is "waiting-staging" in the journal

  Scenario: A GitHub that cannot be read is said, and looked at again
    Given GitHub cannot be read
    When the live deployer looks
    Then the engine said "Sustenaut/integrations: GitHub could not be read"

  Scenario: Legs that ended over a day ago leave the journal
    When the live deployer looks
    And a person deploys "0.29.2" to live
    And the live deployer looks
    And "0.29.5" is released at "ccc333" and PyPI took it
    And 25 hours pass and the live deployer looks
    Then the journal holds no leg "integrations-0.29.4"

  Scenario Outline: A live.json that is wrong declares nothing: <why>
    Given live.json is <text>
    When the live deployer looks
    Then no leg was opened
    And the engine said "<why>"

    Examples:
      | text                                                                                     | why                                                   |
      | 'not json'                                                                               | live.json is not JSON                                 |
      | '{"version": 2, "live": {}}'                                                             | live.json is not {"version": 1, "live": {...}}       |
      | '{"version": 1, "live": {"Sustenaut/integrations": {"package": "pubint"}}}'               | Sustenaut/integrations needs package, unit, workflow |
      | '{"version": 1, "live": {"Sustenaut/integrations": {"package": "pubint", "unit": "integrations", "workflow": "deploy-live.yml", "staging_workflow": "deploy.yml", "staging": "http://x"}}}' | staging is not an https URL |
      | '{"version": 1, "live": {"Sustenaut/integrations": {"package": "pubint", "unit": "integrations", "workflow": "deploy-live.yml", "staging_workflow": "deploy.yml", "staging": "https://x", "staging_unit": 7}}}' | staging_unit is not a name |
