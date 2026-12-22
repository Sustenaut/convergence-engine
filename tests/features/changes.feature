Feature: A confirmed access change, from pull request to Fulfil
  A change confirmed on /access opens one pull request on release-state. The engine then takes
  it a step at a time: it waits for the required checks, brings the branch up to date, merges
  it once it has read back that only the access block changes, walks the access unit, and runs
  the Fulfil approved by the confirmation when the plan is what was confirmed. One change is in
  flight at a time. A cancel is a request: the next step acts on it and reads back the outcome.

  Background:
    Given release-state's access block names the controller "owner@example.eu", anna@example.org in "data" and the set "docs" described "Reviewers of docs"
    And the repositories declare data, docs and access-proposer on sustenaut.eu
    And requests come from "https://convergence.example"
    And owner@example.eu confirmed putting anna@example.org in docs

  Rule: Merged once the checks pass, then applied

    Scenario: Checks still running: the change waits
      When the engine takes a step
      Then the change is "opened"
      And GitHub merged nothing

    Scenario: Clean, it merges, walks, and applies, approved by the confirmation
      Given GitHub shows the pull request clean
      When the engine takes a step
      Then GitHub merged #12 by merge commit at "head1"
      And the change is "merged"
      Given the walk after the merge plans "put anna@example.org in the set docs (added in config)"
      When the engine takes a step
      Then the change is "fulfilling"
      And the Fulfil was asked for by owner@example.eu, approved
      Given the Fulfil is "done"
      When the engine takes a step
      Then the change is "applied"
      And no change is in flight
      And the change's history reads "opened, merged, fulfilling, applied"

    Scenario: A check main's rules do not require may fail: the change still merges
      Given the check "SonarCloud Code Analysis" ended "failure"
      And GitHub shows the pull request unstable
      When the engine takes a step
      Then GitHub merged #12 by merge commit at "head1"
      And the change is "merged"

    Scenario: When GitHub will not give main's rules, no check fails the change; GitHub holds the merge
      Given GitHub will not give main's rules
      And the check "state / valid" ended "failure"
      When the engine takes a step
      Then the change is "opened"
      And GitHub merged nothing

    Scenario: Behind main, the branch is brought up to date first
      Given GitHub shows the pull request behind
      When the engine takes a step
      Then GitHub was asked to update #12's branch from "head1"
      And the change is "opened"

    Scenario Outline: The pull request is closed, and the change fails, when <why>
      Given <given>
      When the engine takes a step
      Then the change is "failed"
      And the change says "<said>"
      And the pull request #12 was closed and its branch deleted

      Examples:
        | why                                         | given                                                   | said                                              |
        | a check fails                               | the check "state / valid" ended "failure"               | checks failed: state / valid                      |
        | it conflicts                                | GitHub shows the pull request dirty                     | conflicts with main                               |
        | it changes another file                     | the pull request is clean and changes "state.json, README.md" | it changes README.md, state.json, not state.json alone |
        | its access block is not the one confirmed   | the pull request is clean with another access block     | its access block is not the one confirmed         |
        | it changes state.json outside access        | the pull request is clean and changes the owner         | it changes state.json outside the access block    |

    Scenario: A merge GitHub does not make is tried again
      Given GitHub shows the pull request clean
      And GitHub will not merge it now
      When the engine takes a step
      Then the change is "opened"

    Scenario: A pull request merged on GitHub by someone is taken as merged
      Given the pull request was merged on GitHub
      When the engine takes a step
      Then the change is "merged"

    Scenario Outline: The pull request is <how> on GitHub
      Given the pull request is <how> on GitHub
      When the engine takes a step
      Then the change is "failed"
      And the change says "<said>"

      Examples:
        | how    | said                                                 |
        | closed | the pull request was closed on GitHub without merging |
        | gone   | GitHub shows no such pull request                     |

    Scenario: GitHub failing is tried again at the next step
      Given GitHub fails to show the pull request
      When the engine takes a step
      Then the change is "opened"
      And the engine logged "HTTP 500"

  Rule: The Fulfil runs on its own only when the plan is what was confirmed

    Background:
      Given the change is merged

    Scenario: A plan that differs awaits a person's approval
      Given the walk after the merge plans "put anna@example.org in the set docs (added in config)" and "take bob@example.org out of the set data (not in config)"
      When the engine takes a step
      Then the change is "needs-approval"
      And the change says "the converger's plan is not what was confirmed"
      And the Fulfil was asked for by owner@example.eu, awaiting a decision
      And no change is in flight

    Scenario: Main's access block moved on since the merge
      Given main's access block has moved on
      And the walk after the merge plans "put anna@example.org in the set docs (added in config)"
      When the engine takes a step
      Then the change is "needs-approval"
      And the change says "main's access block has moved on since the merge"

    Scenario: Nothing left to apply
      Given the walk after the merge plans nothing
      When the engine takes a step
      Then the change is "applied"
      And the change says "there is nothing to fulfil"

    Scenario: A Fulfil that cannot be asked for fails the change
      Given the walk after the merge plans "put anna@example.org in the set docs (added in config)"
      And the Fulfil cannot be asked for: "that service has not been walked yet"
      When the engine takes a step
      Then the change is "failed"
      And the change says "the Fulfil could not be asked for: that service has not been walked yet"

    Scenario: A walk that fails, or a round that holds the walk, is tried again
      Given the walk after the merge fails
      When the engine takes a step
      Then the change is "merged"
      Given the walk after the merge plans "put anna@example.org in the set docs (added in config)"
      And a round is walking release-state
      When the engine takes a step
      Then the change is "merged"

    Scenario Outline: The Fulfil ends <state>
      Given the walk after the merge plans "put anna@example.org in the set docs (added in config)"
      When the engine takes a step
      Given the Fulfil is "<state>"
      When the engine takes a step
      Then the change is "<step>"
      And the change says "<said>"

      Examples:
        | state  | step      | said                                    |
        | failed | failed    | the Fulfil failed: it broke             |
        | stopped | cancelled | the Fulfil was stopped                 |

    Scenario: A Fulfil still running is waited for
      Given the walk after the merge plans "put anna@example.org in the set docs (added in config)"
      When the engine takes a step
      Given the Fulfil is "running"
      When the engine takes a step
      Then the change is "fulfilling"

    Scenario: A Fulfil whose approval did not count awaits a person
      Given the walk after the merge plans "put anna@example.org in the set docs (added in config)"
      When the engine takes a step
      Given the Fulfil awaits a decision
      When the engine takes a step
      Then the change is "needs-approval"

    Scenario: A Fulfil request that is gone fails the change
      Given the walk after the merge plans "put anna@example.org in the set docs (added in config)"
      When the engine takes a step
      Given the Fulfil request is gone
      When the engine takes a step
      Then the change is "failed"
      And the change says "its Fulfil request is gone"

  Rule: Cancel is asked for, acted on, and read back

    Scenario: An open pull request is closed, then read back as cancelled
      When owner@example.eu asks to cancel the change
      And the engine takes a step
      Then the pull request #12 was closed and its branch deleted
      And the change is "opened"
      When the engine takes a step
      Then the change is "cancelled"
      And the change says "cancelled: the pull request is closed and not merged"
      And no change is in flight

    Scenario: A pull request GitHub merged before the cancel arrived is not cancelled
      Given the pull request was merged on GitHub
      When owner@example.eu asks to cancel the change
      And the engine takes a step
      Then the change is "not-cancelled"
      And the change says "not cancelled: already merged"

    Scenario: A merged change starts no Fulfil once cancelled
      Given the change is merged
      When owner@example.eu asks to cancel the change
      And the engine takes a step
      Then the change is "not-cancelled"
      And no Fulfil was asked for

    Scenario: A running Fulfil gets the run's Stop, and the change ends as the run did
      Given the change is merged
      And the walk after the merge plans "put anna@example.org in the set docs (added in config)"
      When the engine takes a step
      And owner@example.eu asks to cancel the change
      And the engine takes a step
      Then the run req1 was stopped by owner@example.eu
      Given the Fulfil is "done"
      When the engine takes a step
      Then the change is "applied"
      And the change says "the Fulfil finished before the stop"

    Scenario: A Stop the run refuses is logged, and the change ends as the run does
      Given the change is merged
      And the walk after the merge plans "put anna@example.org in the set docs (added in config)"
      And the run refuses to stop
      When the engine takes a step
      And owner@example.eu asks to cancel the change
      And the engine takes a step
      Then the engine logged "stop refused"

    Scenario: A change in flight longer than 30 minutes is cancelled by the engine
      Given 31 minutes have passed
      When the engine takes a step
      Then the pull request #12 was closed and its branch deleted
      When the engine takes a step
      Then the change is "cancelled"
      And the change's cancel was asked by "engine"

    Scenario: Asking to cancel twice records it once
      When owner@example.eu asks to cancel the change
      And owner@example.eu asks to cancel the change
      Then the change's history reads "opened, cancel-asked"

  Rule: On the page

    Scenario: The Log asks where the change is, which takes it a step
      Given GitHub shows the pull request clean
      When I GET "/access/changes/ch1"
      Then the answer is 200
      And the data's "step" is "merged"
      And the data's "pull.number" is "12"

    Scenario: An unknown change is not found
      When I GET "/access/changes/nope"
      Then the answer is 404

    Scenario: The person who confirmed may ask to cancel
      Given I am a controller
      When I POST to "/access/changes/ch1/cancel" with:
        """
        {}
        """
      Then the answer is 202
      And the data's "cancel.by" is "owner@example.eu"

    Scenario Outline: Asking to cancel is refused <when>
      Given <who>
      And requests come from "<site>"
      When I POST to "/access/changes/<id>/cancel" with:
        """
        {}
        """
      Then the answer is <status>

      Examples:
        | when                                  | who                                   | site                         | id   | status |
        | for someone else's change             | I hold the permission access-proposer | https://convergence.example  | ch1  | 403    |
        | from another site                     | I am a controller                     | https://elsewhere.example    | ch1  | 403    |
        | for a change nobody made              | I am a controller                     | https://convergence.example  | nope | 404    |

    Scenario: Asking to cancel a change that has ended is refused
      Given I am a controller
      And the pull request is closed on GitHub
      And the engine takes a step
      When I POST to "/access/changes/ch1/cancel" with:
        """
        {}
        """
      Then the answer is 409
      And the answer includes "that change is not in flight"

    Scenario: The journal refusing a cancel changes nothing
      Given I am a controller
      And storage refuses the next write
      When I POST to "/access/changes/ch1/cancel" with:
        """
        {}
        """
      Then the answer is 503
      And the change's history reads "opened"

  Rule: Journaled, and in line

    Scenario: A new pod picks the change in flight up where it was
      Given GitHub shows the pull request clean
      And the engine takes a step
      When the engine starts again
      Then the change in flight is "ch1", "merged"

    Scenario: A step the journal refuses is tried again
      Given GitHub shows the pull request clean
      And storage refuses the next write
      When the engine takes a step
      Then the change is "opened"
      And the engine logged "the journal refused a step"

    Scenario: An ended step the journal refuses keeps the change in flight
      Given the pull request is closed on GitHub
      And storage refuses the next write
      When the engine takes a step
      Then the change in flight is "ch1", "opened"

    Scenario: A removal's change waits in line for the change in flight
      When the engine queues the removal of anna@example.org
      Then the change in flight is "ch1", "opened"
      Given the pull request is closed on GitHub
      When the engine takes a step
      Then the change in flight is "ch1", "opened" for "anna@example.org" removed

    Scenario: A new pod keeps the line
      When the engine queues the removal of anna@example.org
      And the engine starts again
      Given the pull request is closed on GitHub
      When the engine takes a step
      Then the change in flight is "ch1", "opened" for "anna@example.org" removed

    Scenario: A Put back expects no new account: its run switched the account on
      Given the pull request is closed on GitHub
      And the engine takes a step
      When the engine queues putting back dora@example.org in docs
      Then the change in flight expects only "put dora@example.org in the set docs"

    Scenario: A queued change that cannot be proposed is logged
      Given the pull request is closed on GitHub
      When the engine queues the removal of carl@example.org
      And the engine takes a step
      Then the engine logged "not proposed: carl@example.org is not in the access config"
      And no change is in flight

    Scenario: A place in line the journal refuses is kept in this pod, and logged
      Given storage refuses the next write
      When the engine queues the removal of anna@example.org
      Then the engine logged "waiting, not journaled"
      And the change in flight is "ch1", "opened"

    Scenario: A change taken out of line that cannot be proposed, with the journal refusing, is logged
      Given the pull request is closed on GitHub
      And the engine queues the removal of carl@example.org
      And storage refuses the write after next
      When the engine takes a step
      Then the engine logged "the journal still lists it"
      And no change is in flight

    Scenario: A start with nothing in flight takes the next in line
      Given the pull request is closed on GitHub
      And the engine takes a step
      When the engine takes a step
      Then no change is in flight

  Rule: A freeze holds the lock (freezes.py): no change starts, removals wait, no timeout

    Scenario: A freeze waits for no one: refused while a change is in flight
      When a freeze asks for the change lock
      Then the freeze is refused, saying "owner@example.eu's change is in flight"

    Scenario: A removal queued while frozen waits, and starts once the freeze ends
      Given the pull request is closed on GitHub
      And the engine takes a step
      And a freeze holds the change lock until "2026-12-10T21:30:00Z"
      When the engine queues the removal of anna@example.org
      And the engine takes a step
      Then no change is in flight
      When the freeze releases the change lock
      Then the change in flight is "ch1", "opened" for "anna@example.org" removed

    Scenario: A freeze's hold is no change: 30 minutes do not end it
      Given the pull request is closed on GitHub
      And the engine takes a step
      And a freeze holds the change lock until "2026-12-10T21:30:00Z"
      And 31 minutes have passed
      When the engine takes a step
      Then a freeze still holds the change lock
      And no change is in flight
