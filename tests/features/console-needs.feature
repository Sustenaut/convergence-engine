Feature: Services, checks, heals and requests at the console
  The console's Services area reads what each service needs at /console/services, and starts a check
  or a heal of a unit's needs as any other job (catalogue.py). A heal, a caller's gate and an
  operation are runs like the rest, and one that waits for a person carries the plan they decide on.

  Background:
    Given the live needs "k8s.secret:a" missing, "k8s.secret:b" ready
    And the console, for a person with the role convergence

  Rule: What each service needs

    Scenario: Every service, its needs counted by state
      When the console reads the services
      Then the service "Sustenaut/notifier" is listed with "notifier: 1 ready, 1 missing"

    Scenario: A service whose units are known before their first walk
      Given a new engine has listed the services and walked none
      When the console reads the services
      Then the service "Sustenaut/notifier" is listed with "notifier: not looked at yet"
      And the job "needs.check" can't be started: "No service has been looked at yet"

    Scenario: One service, need by need, with the jobs that fit
      When the console opens the service
      Then its needs are "k8s.secret:a missing, k8s.secret:b ready"
      And its jobs are "needs.check, needs.heal"

    Scenario Outline: A heal waits while there is nothing for it: <why>
      Given the last walk found "k8s.secret:a" <state> graded <grade>
      When the console opens the service
      Then its job "needs.heal" can't be started: "<why>"

      Examples:
        | state   | grade  | why                                    |
        | ready   | auto   | Every need was ready at the last look  |
        | missing | manual | What is left is for a person to do     |

    Scenario: No such service
      When the console asks for "/console/services/Sustenaut/nothing"
      Then the console is answered 404

    Scenario: The walks before the last one, and what one of them found
      Given storage holds an earlier walk of the unit
      When the console reads the unit's earlier walks and opens the newest
      Then its needs are "k8s.secret:a drift"

    Scenario Outline: A walk that can't be shown: <which>
      When the console asks for "/console/services/Sustenaut/notifier/walks/<hash>"
      Then the console is answered 404

      Examples:
        | which             | hash                                                             |
        | not a hash        | nothing                                                          |
        | none stored by it | bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb |

    Scenario: Storage that does not answer
      Given storage answers nothing
      When the console asks for "/console/services/Sustenaut/notifier/walks?unit=notifier"
      Then the console is answered 502

  Rule: Checking and healing

    Scenario: A check starts at once, says what it found, and offers the heal
      When the console starts "needs.check" for the unit
      Then the run is "Check notifier", "done": "1 of 2 needs are not ready"
      And its steps are "k8s.secret:a failed, k8s.secret:b done"
      And it can be asked "Heal what it found"
      When the console asks the run to "heal"
      Then the run is "Heal notifier", "waiting": "Waits for approval"

    Scenario: A heal shows its plan, and changes nothing until it is approved
      Given every fulfil waits until it is let go
      When the console starts "needs.heal" for the unit
      Then the run is "Heal notifier", "waiting": "Waits for approval"
      And its plan heals "k8s.secret:a"
      And it can be asked "Approve, Decline"
      When the console asks the run to "approve"
      And the needs "k8s.secret:a" are fulfilling
      Then the run is "Heal notifier", "running": "0 of 2 needs looked at" or "1 of 2 needs looked at"
      And it can be asked "Stop"
      When the fulfil of "k8s.secret:a" is let go
      And the run has ended
      Then the run is "Heal notifier", "done": "Every need is ready"
      And it was approved by the person
      And the service shows "k8s.secret:a ready, k8s.secret:b ready" without another round

    Scenario: A plan that is not the one shown is not approved
      When the console starts "needs.heal" for the unit
      And the console approves another plan
      Then the console is refused: "The plan is not the one you were shown"

    Scenario: Declined, nothing is healed
      When the console starts "needs.heal" for the unit
      And the console asks the run to "decline"
      Then the run is "Heal notifier", "stopped": "Declined"
      And it can be asked nothing

    Scenario: One heal of a unit at a time
      When the console starts "needs.heal" for the unit
      And the console opens the service
      Then its job "needs.heal" can't be started: "A heal of notifier is going"
      When the console starts "needs.heal" for the unit
      Then the console is refused: "A heal of notifier is going"

    Scenario: A decision that came too late says so
      When the console starts "needs.heal" for the unit
      And the journal refuses every change
      And the console asks the run to "approve"
      Then the console is refused: "The journal refused it: nothing changed"

    Scenario: A start the journal refuses starts nothing
      Given the journal refuses every change
      When the console starts "needs.check" for the unit
      Then the console is refused: "The journal refused it: nothing was started"

    Scenario: Stopped, a heal that must finish goes on, and can be broken off by name
      Given the need "k8s.secret:a" must finish once it is fulfilled
      And every fulfil waits until it is let go
      When the console starts "needs.heal" for the unit
      And the console asks the run to "approve"
      And the needs "k8s.secret:a" are fulfilling
      Then stopping it says "k8s.secret:a keeps running: it migrates the database."
      When the console asks the run to "stop"
      Then the run is "Heal notifier", "running": "Stopping: what must finish still runs"
      And it can be asked "Break off k8s.secret:a"
      When the console asks the run to "break-off"
      And the run has ended
      Then the run is "Heal notifier", "stopped": "Stopped"
      And it can be asked "Heal it again"

    Scenario: A unit that is frozen is neither checked nor healed
      Given the unit notifier is frozen
      When the console starts "needs.check" for the unit
      Then the console is refused: "That unit is frozen while it is being updated"

    Scenario: A failed heal says which need, and is tried again
      Given the fulfil of "k8s.secret:a" leaves it missing
      When the console starts "needs.heal" for the unit
      And the console asks the run to "approve"
      And the run has ended
      Then the run is "Heal notifier", "failed": "Failed"
      And it says why: "not ready: k8s.secret:a failed"
      When the console asks the run to "again"
      Then the run is "Heal notifier", "waiting": "Waits for approval"

    Scenario: What ended over a week ago is offered no more
      When the console starts "needs.check" for the unit
      And 8 days pass
      Then it can be asked nothing

    Scenario: A need the walk can't judge is said as that
      Given the check of "k8s.secret:a" finds it unknown
      When the console starts "needs.check" for the unit
      Then its step "k8s.secret:a" is "stopped", saying "unknown"

    Scenario: An engine that may write nothing checks and never heals
      Given the engine may write nothing
      When the console starts "needs.check" for the unit
      Then the run is "Check notifier", "done": "1 of 2 needs are not ready"
      And the job "needs.heal" can't be started: "This engine fulfils nothing"

    Scenario: An engine with no live runs offers neither
      Given the engine was made without live runs
      When the console opens the service
      Then its job "needs.check" can't be started: "This engine has no live runs"
      And there is no job "needs.check"

  Rule: What others ask

    Scenario: A GitHub run's heal is approved in the console, and asked again only by itself
      When a GitHub run asks for a live fulfil
      Then the newest run is by "schryer (GitHub run of Sustenaut/notifier)"
      And it can be asked "Approve, Decline"
      When the console asks the run to "decline"
      Then it can be asked nothing

    Scenario: An inline one shows each need at its end
      When a GitHub run asks for an inline check
      Then the newest run is by "schryer (GitHub run of Sustenaut/notifier)"
      And its steps are "k8s.secret:a failed, k8s.secret:b done"

    Scenario: A request kept since the engine's first days is listed with the rest
      Given the journal holds a request of before each need's detail was kept
      When the engine reads its journal back
      Then the newest run is by "schryer (GitHub run of Sustenaut/notifier)"
      And the run is "Heal notifier", "failed": "Failed"
      And its step "k8s.secret:a" is "failed", saying "missing"

    Scenario: A gate for a group shows to its members alone, who decide it
      When a GitHub run asks for a gate "Sign the terms" for "docs-reviewers"
      Then there is no run in the list
      And the console can't open the gate
      Given the console, for a person in "docs-reviewers"
      Then the newest run is by "schryer (GitHub run of Sustenaut/notifier)"
      And its plan says "Sign the terms", for "docs-reviewers"
      When the console asks the run to "approve"
      Then the run is "Decision for notifier", "done": "Approved by someone@example.org"
      And the journal keeps that "docs-reviewers" decided, and their id in the realm

    Scenario: The engine's own upgrade check that failed is asked for again
      When an upgrade check of "k8s.secret:b" has failed
      Then the run is "Check an upgrade: notifier", "failed": "Failed"
      And it can be asked "Check it again"
      When the console asks the run to "again"
      Then the console is refused: "This engine runs no upgrade checks"
      Given the engine runs upgrade checks
      When the console asks the run to "again"
      Then the console is refused: "That run is not an upgrade check"
