Feature: The admin freeze: a unit closed to changes while it is updated
  A state repository declares a freeze in freezes.json. A person with the role convergence
  freezes the unit for some minutes: the engine holds the team-wide change lock, disables the
  unit's deploy workflow and reads it back, then runs freeze.py in a stripped Job from the
  declared image, by digest. Unfreeze runs the same image, enables the workflow, dispatches it
  if main moved, and releases the lock. While frozen, no run of the unit starts and a round
  shows the declared needs as skipped. The engine never unfreezes by itself.

  Background:
    Given release-state declares a freeze of Sustenaut/auth for up to 30 minutes
    And the freezer, at 2026-12-21T12:00:00Z

  Scenario: A freeze holds the lock, turns the workflow off, and runs the stripped Job
    When owner@example.eu freezes Sustenaut/auth for 15 minutes because "Keycloak 26.9 switch"
    And the Job "freeze-f1" ends "Complete" saying "verdict: frozen until 2026-12-21T12:15:00Z"
    Then the freeze is "frozen" until "2026-12-21T12:15:00Z"
    And the change lock is held by freeze "f1"
    And GitHub was asked "disable auth.yml"
    And the Job "freeze-f1" runs "python /recorder/freeze.py freeze --until 2026-12-21T12:15:00Z" as "freeze" in "auth"
    And the Job "freeze-f1" runs the declared image by digest, with only the declared secret, and its pods are freezers
    And the freeze journal's current steps read "job done, lock done, workflow done"

  Scenario: A freeze Job that fails is unfrozen, then the workflow goes back on and the lock is released
    Given the Job "unfreeze-f1-1" will end "Complete" saying "verdict: unfrozen"
    When owner@example.eu freezes Sustenaut/auth for 15 minutes because "switch"
    And the Job "freeze-f1" ends "Failed" saying "verdict: nothing done: keycloak said 401"
    Then no freeze is current, the last ended "failed"
    And the Job "unfreeze-f1-1" runs "python /recorder/freeze.py unfreeze" as "freeze" in "auth"
    And GitHub was asked "disable auth.yml, enable auth.yml"
    And the change lock is free

  Scenario: A freeze Job that completes without saying frozen is unfrozen
    Given the Job "unfreeze-f1-1" will end "Complete" saying "verdict: unfrozen"
    When owner@example.eu freezes Sustenaut/auth for 15 minutes because "switch"
    And the Job "freeze-f1" ends "Complete" saying "verdict: not frozen"
    Then no freeze is current, the last ended "failed"
    And the change lock is free

  Scenario: A freeze waits for no change in flight
    Given an access change is in flight
    When owner@example.eu freezes Sustenaut/auth for 15 minutes because "switch"
    Then the freeze is refused, saying "change is in flight"
    And GitHub was asked nothing

  Scenario Outline: A freeze outside its declaration is refused
    When owner@example.eu freezes <repository> for <minutes> minutes because "<reason>"
    Then the freeze is refused, saying "<said>"

    Examples:
      | repository         | minutes | reason | said                                         |
      | Sustenaut/auth     | 31      | switch | lasts 1 to 30 minutes                        |
      | Sustenaut/notifier | 5       | switch | no state repository declares a freeze of     |

  Scenario: A freeze with no reason is refused
    When owner@example.eu freezes Sustenaut/auth for 5 minutes because " "
    Then the freeze is refused, saying "a freeze needs a reason"

  Scenario: A declaration whose image is not pinned by digest declares nothing
    Given release-state declares a freeze of Sustenaut/auth by the tag "ghcr.io/x/recorder:main"
    When the freezer reads the declarations
    Then the freezer's problem says "not pinned by digest"

  Scenario: Unfreeze runs the same image, turns the workflow on, dispatches it when main moved
    Given Sustenaut/auth is frozen
    And main moves to "def456"
    When owner@example.eu unfreezes "f1"
    And the Job "unfreeze-f1-1" ends "Complete" saying "verdict: unfrozen"
    Then no freeze is current, the last ended "ended"
    And the Job "unfreeze-f1-1" runs "python /recorder/freeze.py unfreeze" as "freeze" in "auth"
    And GitHub was asked "disable auth.yml, enable auth.yml, dispatch auth.yml"
    And the change lock is free

  Scenario: Unfreeze with main where it was dispatches nothing
    Given Sustenaut/auth is frozen
    When owner@example.eu unfreezes "f1"
    And the Job "unfreeze-f1-1" ends "Complete" saying "verdict: unfrozen"
    Then GitHub was asked "disable auth.yml, enable auth.yml"

  Scenario: A failed unfreeze keeps the freeze and the lock; Unfreeze again runs a new Job
    Given Sustenaut/auth is frozen
    When owner@example.eu unfreezes "f1"
    And the Job "unfreeze-f1-1" ends "Failed" saying "verdict: still frozen in part: run unfreeze again"
    Then the freeze is "unfreeze-failed" until "2026-12-21T12:15:00Z"
    And the change lock is held by freeze "f1"
    When owner@example.eu unfreezes "f1"
    And the Job "unfreeze-f1-2" ends "Complete" saying "verdict: unfrozen"
    Then no freeze is current, the last ended "ended"

  Scenario: A restarted engine holds the lock again and follows the Job it made, never a second
    When owner@example.eu freezes Sustenaut/auth for 15 minutes, and the engine stops while its Job runs
    And the engine starts again, and the Job "freeze-f1" ends "Complete" saying "verdict: frozen until 2026-12-21T12:15:00Z"
    Then the freeze is "frozen" until "2026-12-21T12:15:00Z"
    And the change lock is held by freeze "f1"
    And the Job "freeze-f1" was made once

  Scenario: While frozen, no run or Fulfil of the unit starts, and other units are untouched
    Given Sustenaut/auth is frozen
    When runs of Sustenaut/auth's unit "auth" and Sustenaut/notifier's unit "notifier" start
    Then the run of "auth" is refused, saying "auth is being updated: access changes are paused until 12:15 UTC"
    And the run of "notifier" is not refused

  Scenario: A round of the frozen unit shows the declared needs skipped, neither drift nor unknown
    Given Sustenaut/auth is frozen
    When a round walks Sustenaut/auth with "auth.access:team" unknown and "k8s.secret:a" ready
    Then the need "auth.access:team" is "skipped"
    And the round's summary is "1 ready, 1 skipped"

  Scenario: A need of another repository named in skip_needs is skipped in that repository's round
    Given Sustenaut/auth is frozen
    When a round walks Sustenaut/release-state with "auth.access:team" unknown and "k8s.secret:a" ready
    Then the need "auth.access:team" is "skipped"
    And the round's summary is "1 ready, 1 skipped"

  Scenario: Past its end, the frozen unit goes red, so the alert goes out
    Given Sustenaut/auth is frozen
    And it is 2026-12-21T12:16:00Z
    When a round walks Sustenaut/auth with "auth.access:team" unknown and "k8s.secret:a" ready
    Then the need "freeze:workflow" is "drift"

  Scenario: A workflow found disabled with no freeze current turns the unit red
    Given GitHub shows auth.yml disabled
    When the freezer looks
    And a round walks Sustenaut/auth with "auth.access:team" ready and "k8s.secret:a" ready
    Then the need "freeze:workflow" is "drift"

  Rule: Declarations, refusals and failures

    Scenario Outline: A declaration that is not sound declares nothing, and says why
      Given release-state's freezes.json reads '<text>'
      When the freezer reads the declarations
      Then the freezer's problem says "<said>"

      Examples:
        | text                                                     | said                         |
        | not json                                                 | is not JSON                  |
        | {"version": 2, "freezes": {}}                            | is not {"version": 1         |
        | {"version": 1, "freezes": {"Sustenaut/auth": {"unit": "auth"}}} | needs unit, namespace |

    Scenario: A declaration whose names are not names declares nothing
      Given release-state declares a freeze of Sustenaut/auth in the namespace "Auth NS"
      When the freezer reads the declarations
      Then the freezer's problem says "is not a name"

    Scenario: A state repository with no freezes.json declares nothing, and says nothing
      Given release-state has no freezes.json
      When the freezer reads the declarations
      Then the freezer declares nothing, with no problem

    Scenario: A second freeze while one is current is refused
      Given Sustenaut/auth is frozen
      When owner@example.eu freezes Sustenaut/auth for 5 minutes because "again"
      Then the freeze is still refused, saying "freeze f1 is current: unfreeze it first"

    Scenario: Unfreeze of a freeze not current, or one still freezing, is refused
      When owner@example.eu unfreezes "f9"
      Then the unfreeze is refused, saying "that freeze is not current"
      When owner@example.eu freezes Sustenaut/auth for 15 minutes because "switch"
      And owner@example.eu unfreezes "f1"
      Then the unfreeze is refused, saying "it is freezing: wait for it"
      And the Job "freeze-f1" ends "Complete" saying "verdict: frozen until 2026-12-21T12:15:00Z"

    Scenario: A workflow that does not read disabled fails the freeze before any Job
      Given GitHub ignores disabling auth.yml
      When owner@example.eu freezes Sustenaut/auth for 15 minutes because "switch"
      Then no freeze is current, the last ended "failed"
      And the last freeze says "auth.yml reads active after disable"
      And no Job was made

    Scenario: A failed freeze whose workflow cannot be turned back on says so
      Given the Job "unfreeze-f1-1" will end "Complete" saying "verdict: unfrozen"
      When owner@example.eu freezes Sustenaut/auth for 15 minutes because "switch"
      And GitHub refuses enabling auth.yml
      And the Job "freeze-f1" ends "Failed" saying "verdict: nothing done"
      Then no freeze is current, the last ended "failed"
      And the last freeze's step "workflow" is "failed"
      And the change lock is free

    Scenario: A workflow that does not read active keeps the freeze, with Unfreeze again
      Given Sustenaut/auth is frozen
      And GitHub ignores enabling auth.yml
      When owner@example.eu unfreezes "f1"
      And the Job "unfreeze-f1-1" ends "Complete" saying "verdict: unfrozen"
      Then the freeze is "unfreeze-failed" until "2026-12-21T12:15:00Z"
      And the current freeze says "auth.yml reads disabled_manually after enable"

    Scenario: A Job that is gone fails the freeze, after its unfreeze
      Given the Job "unfreeze-f1-1" will end "Complete" saying "verdict: unfrozen"
      When owner@example.eu freezes Sustenaut/auth for 15 minutes because "switch"
      And the Job "freeze-f1" is deleted
      Then no freeze is current, the last ended "failed"
      And the last freeze says "Job freeze-f1 is gone"

    Scenario: A Job that never ends fails the freeze past its deadline, after its unfreeze
      Given the Job "unfreeze-f1-1" will end "Complete" saying "verdict: unfrozen"
      When owner@example.eu freezes Sustenaut/auth for 15 minutes because "switch"
      And 13 minutes pass while its Job runs
      Then no freeze is current, the last ended "failed"
      And the last freeze says "Job freeze-f1 did not end in time"

    Scenario: A Job whose output cannot be read may have frozen: the freeze stays, lock held, workflow off, until an unfreeze passes
      Given the cluster refuses the Jobs' logs
      And the Job "unfreeze-f1-1" will end "Complete" saying "verdict: unfrozen"
      When owner@example.eu freezes Sustenaut/auth for 15 minutes because "switch"
      And the Job "freeze-f1" ends "Complete" saying "verdict: frozen until 2026-12-21T12:15:00Z"
      Then the freeze is "unfreeze-failed" until "2026-12-21T12:15:00Z"
      And the current freeze says "no verdict"
      And the change lock is held by freeze "f1"
      And GitHub was asked "disable auth.yml"
      Given the cluster answers the Jobs' logs
      When owner@example.eu unfreezes "f1"
      And the Job "unfreeze-f1-2" ends "Complete" saying "verdict: unfrozen"
      Then no freeze is current, the last ended "ended"
      And GitHub was asked "disable auth.yml, enable auth.yml"

    Scenario: A journal that refuses a step is logged; the freeze goes on
      Given storage refuses every write
      When owner@example.eu freezes Sustenaut/auth for 15 minutes because "switch"
      And the Job "freeze-f1" ends "Complete" saying "verdict: frozen until 2026-12-21T12:15:00Z"
      Then the freeze is "frozen" until "2026-12-21T12:15:00Z"
      And the freezer logged "the journal refused a row"

    Scenario: A restarted engine with no freeze current holds nothing
      When the engine starts again
      Then the change lock is free

    Scenario: A restarted engine resumes an unfreeze at the Job it made
      Given Sustenaut/auth is frozen
      When owner@example.eu unfreezes "f1", and the engine stops while its Job runs
      And the engine starts again, and the Job "unfreeze-f1-1" ends "Complete" saying "verdict: unfrozen"
      Then no freeze is current, the last ended "ended"
      And the Job "unfreeze-f1-1" was made once

    Scenario: The freezer looks only at workflows no freeze holds, and says when GitHub does not answer
      Given Sustenaut/auth is frozen
      When the freezer looks
      Then the freezer found no workflow left disabled
      Given the freeze has ended
      And GitHub does not answer
      When the freezer looks
      Then the freezer logged "auth.yml not read (RuntimeError)"

    Scenario: A frozen unit cannot be fulfilled
      Given Sustenaut/auth is frozen
      When the engine is asked whether Sustenaut/auth's unit "auth" can be fulfilled
      Then the engine says it cannot: "frozen"

    Scenario: The freeze's GitHub calls: the workflow with a token for that repository, main with the rounds'
      When the freeze's GitHub turns auth.yml off, reads it, reads main, turns it on and dispatches it
      Then GitHub was called "PUT /repos/Sustenaut/auth/actions/workflows/auth.yml/disable" with "dispatch:auth" as "dispatch"
      And GitHub was called "GET /repos/Sustenaut/auth/actions/workflows/auth.yml" with "read" as "read"
      And GitHub was called "GET /repos/Sustenaut/auth/commits/main" with "read" as "read"
      And GitHub was called "PUT /repos/Sustenaut/auth/actions/workflows/auth.yml/enable" with "dispatch:auth" as "dispatch"
      And GitHub was called "POST /repos/Sustenaut/auth/actions/workflows/auth.yml/dispatches" with "dispatch:auth" as "dispatch"

  Rule: Admin closed by default, and admin windows

    Scenario: A window opens the tunnel without the lock, and the engine closes it at its end
      Given release-state declares an admin tunnel "keycloak-admin" of Sustenaut/auth
      And the Job "window-f1" will end "Complete" saying "verdict: open"
      And the Job "close-f1-1" will end "Complete" saying "verdict: closed"
      When owner@example.eu opens an admin window of Sustenaut/auth for 10 minutes because "fix a client"
      Then the freeze is "open" until "2026-12-21T12:10:00Z"
      And the change lock is free
      And GitHub was asked nothing
      And the Job "window-f1" runs "python /recorder/freeze.py window open" as "freeze" in "auth"
      When runs of Sustenaut/auth's unit "auth" and Sustenaut/notifier's unit "notifier" start
      Then the run of "auth" is not refused
      When 9 minutes pass while its Job runs
      And the freezer looks
      Then the freeze is "open" until "2026-12-21T12:10:00Z"
      When 2 minutes pass while its Job runs
      And the freezer looks
      Then no freeze is current, the last ended "ended"
      And the Job "close-f1-1" runs "python /recorder/freeze.py window close" as "freeze" in "auth"

    Scenario: Close ends a window early; one that cannot be closed turns the unit red until Close again
      Given release-state declares an admin tunnel "keycloak-admin" of Sustenaut/auth
      And the Job "window-f1" will end "Complete" saying "verdict: open"
      And the Job "close-f1-1" will end "Failed" saying "verdict: not closed: the API server said 403"
      When owner@example.eu opens an admin window of Sustenaut/auth for 10 minutes because "fix a client"
      And owner@example.eu closes the admin window "f1"
      Then the freeze is "close-failed" until "2026-12-21T12:10:00Z"
      And the current freeze says "not closed: not closed: the API server said 403"
      When a round walks Sustenaut/auth with "k8s.manifests:k8s/keycloak.yaml" ready and "auth.access:team" ready
      Then the need "freeze:workflow" is "drift"
      And the round's summary is "2 ready, 1 drift"
      Given the Job "close-f1-2" will end "Complete" saying "verdict: closed"
      When owner@example.eu closes the admin window "f1"
      Then no freeze is current, the last ended "ended"

    Scenario: A window that does not open is closed again, and ends failed
      Given release-state declares an admin tunnel "keycloak-admin" of Sustenaut/auth
      And the Job "window-f1" will end "Failed" saying "verdict: not opened: the API server said 403"
      And the Job "close-f1-1" will end "Complete" saying "verdict: closed"
      When owner@example.eu opens an admin window of Sustenaut/auth for 10 minutes because "fix a client"
      Then no freeze is current, the last ended "failed"
      And the last freeze says "not opened: not opened: the API server said 403"

    Scenario: A window whose Jobs cannot be made stays current, saying why
      Given release-state declares an admin tunnel "keycloak-admin" of Sustenaut/auth
      And the cluster refuses to make Jobs
      When owner@example.eu opens an admin window of Sustenaut/auth for 10 minutes because "fix a client"
      Then the freeze is "close-failed" until "2026-12-21T12:10:00Z"
      And the current freeze says "not opened: RuntimeError: kubectl create Job: forbidden; not closed: RuntimeError"

    Scenario: A window and a freeze are never current together
      Given release-state declares an admin tunnel "keycloak-admin" of Sustenaut/auth
      And the Job "window-f1" will end "Complete" saying "verdict: open"
      When owner@example.eu opens an admin window of Sustenaut/auth for 10 minutes because "fix a client"
      And owner@example.eu freezes Sustenaut/auth for 15 minutes because "switch"
      Then the freeze is still refused, saying "admin window f1 is current: close it first"
      When owner@example.eu unfreezes "f1"
      Then the unfreeze is refused, saying "that freeze is not current"
      When owner@example.eu opens an admin window of Sustenaut/auth for 10 minutes because "again"
      Then the unfreeze is refused, saying "admin window f1 is current: close it first"

    Scenario: A frozen unit gets no window
      Given release-state declares an admin tunnel "keycloak-admin" of Sustenaut/auth
      And Sustenaut/auth is frozen
      When owner@example.eu opens an admin window of Sustenaut/auth for 10 minutes because "fix a client"
      Then the unfreeze is refused, saying "freeze f1 is current: unfreeze it first"
      When owner@example.eu closes the admin window "f1"
      Then the unfreeze is refused, saying "that admin window is not current"

    Scenario Outline: A window outside its declaration is refused
      Given release-state declares an admin tunnel "keycloak-admin" of Sustenaut/auth
      When owner@example.eu opens an admin window of <repository> for <minutes> minutes because "<reason>"
      Then the freeze is refused, saying "<said>"

      Examples:
        | repository         | minutes | reason | said                                          |
        | Sustenaut/auth     | 31      | fix    | lasts 1 to 30 minutes                         |
        | Sustenaut/notifier | 5       | fix    | no state repository declares an admin tunnel  |

    Scenario: A window with no reason is refused
      Given release-state declares an admin tunnel "keycloak-admin" of Sustenaut/auth
      When owner@example.eu opens an admin window of Sustenaut/auth for 5 minutes because " "
      Then the freeze is refused, saying "an admin window needs a reason"

    Scenario: A declaration without a tunnel opens no window
      When owner@example.eu opens an admin window of Sustenaut/auth for 5 minutes because "fix"
      Then the freeze is refused, saying "no state repository declares an admin tunnel of Sustenaut/auth"

    Scenario: A window is closed only once open
      Given release-state declares an admin tunnel "keycloak-admin" of Sustenaut/auth
      When owner@example.eu opens an admin window of Sustenaut/auth for 10 minutes, and the engine stops while its Job runs
      And owner@example.eu closes the admin window "f1"
      Then the unfreeze is refused, saying "it is opening: wait for it"

    Scenario: A restarted engine follows the window's Job it made, without making it again
      Given release-state declares an admin tunnel "keycloak-admin" of Sustenaut/auth
      When owner@example.eu opens an admin window of Sustenaut/auth for 10 minutes, and the engine stops while its Job runs
      And the engine starts again, and the Job "window-f1" ends "Complete" saying "verdict: open"
      Then the freeze is "open" until "2026-12-21T12:10:00Z"
      And the Job "window-f1" was made once
      And the change lock is free

    Scenario: A restarted engine resumes closing a window, and leaves an open one to its end
      Given release-state declares an admin tunnel "keycloak-admin" of Sustenaut/auth
      And the Job "window-f1" will end "Complete" saying "verdict: open"
      When owner@example.eu opens an admin window of Sustenaut/auth for 10 minutes because "fix a client"
      And the engine starts again
      Then the freeze is "open" until "2026-12-21T12:10:00Z"
      When owner@example.eu closes the admin window "f1", and the engine stops while its Job runs
      And the engine starts again, and the Job "close-f1-1" ends "Complete" saying "verdict: closed"
      Then no freeze is current, the last ended "ended"
      And the Job "close-f1-1" was made once

    Scenario Outline: A declared tunnel found open with no window turns the unit red
      Given release-state declares an admin tunnel "keycloak-admin" of Sustenaut/auth
      And the Service "keycloak-admin" in "auth" <service>
      When the freezer looks
      And a round walks Sustenaut/auth with "k8s.manifests:k8s/keycloak.yaml" ready and "auth.access:team" ready
      Then the round's summary is "<summary>"

      Examples:
        | service                                               | summary          |
        | selects {"app": "keycloak"}                           | 2 ready, 1 drift |
        | selects {"app": "keycloak", "sustenaut/admin-tunnel": "closed"} | 2 ready |
        | is missing                                            | 2 ready          |

    Scenario: A tunnel the freezer cannot read is looked at again next time
      Given release-state declares an admin tunnel "keycloak-admin" of Sustenaut/auth
      And the cluster refuses to read Services
      When the freezer looks
      Then the freezer logged "Service keycloak-admin not read (RuntimeError)"

    Scenario: A window holds the tunnel open: the freezer does not read it
      Given release-state declares an admin tunnel "keycloak-admin" of Sustenaut/auth
      And the Job "window-f1" will end "Complete" saying "verdict: open"
      And the Service "keycloak-admin" in "auth" selects {"app": "keycloak"}
      When owner@example.eu opens an admin window of Sustenaut/auth for 10 minutes because "fix a client"
      And the freezer looks
      And a round walks Sustenaut/auth with "k8s.manifests:k8s/keycloak.yaml" ready and "auth.access:team" ready
      Then the round's summary is "2 ready"

    Scenario: A declaration whose admin is not true or false declares nothing
      Given release-state declares an admin tunnel "keycloak-admin" of Sustenaut/auth, with admin "yes"
      When the freezer reads the declarations
      Then the freezer's problem says "admin is not true or false, or its tunnel not a Service name"

    Scenario: A person's Fulfil Job in an admin namespace is admitted; an automatic run's is not
      Given release-state declares an admin tunnel "keycloak-admin" of Sustenaut/auth
      When the executor makes the Jobs of a person's Fulfil and an automatic run in "auth", and a person's Fulfil in "notifier"
      Then the person's Fulfil Job in "auth" carries the admin label
      And the automatic run's Job in "auth" does not
      And the person's Fulfil Job in "notifier" does not

  Rule: The freezes page

    Scenario: Signed in, I freeze from the page, see its steps, and unfreeze
      Given I am signed in with the role convergence
      When I open /freezes
      Then the page offers "Freeze auth"
      And the page says "A laptop deploy walk of the unit reopens the admin tunnel"
      And the page says "the freeze never ends by itself, and past it auth turns red until someone presses Unfreeze"
      And the page says "Time estimate (minutes)"
      When I press Freeze with 15 minutes because "switch"
      Then the answer is 303
      Given the Job "freeze-f1" ends "Complete" saying "verdict: frozen until 2026-12-21T12:15:00Z"
      When I open /freezes
      Then the page offers "Unfreeze auth"
      And the page says "step: realms done"
      When I press Unfreeze of "f1"
      Then the answer is 303
      Given the Job "unfreeze-f1-1" ends "Complete" saying "verdict: unfrozen"
      When I open /freezes as JSON
      Then the JSON's current freeze is none, and the ended one is "ended"

    Scenario: Not signed in, the page shows Freeze and Unfreeze unusable
      When I open /freezes
      Then the page says "Sign in with the role convergence to freeze"
      Given Sustenaut/auth is frozen
      When I open /freezes
      Then the page says "Sign in with the role convergence to unfreeze"
      Given it is 2026-12-21T12:16:00Z
      When I open /freezes
      Then the page says "Past its end at 2026-12-21T12:15:00Z: unfreeze it."

    Scenario: While a freeze is current the page follows it, and counts down to its end
      Given Sustenaut/auth is frozen
      When I open /freezes
      Then the page has a clock to "2026-12-21T12:15:00Z", runs /static/freezes.js, and refreshes every 20 s without script
      And the page's policy lets it run its own script and read this site
      Given the Job "unfreeze-f1-1" will end "Complete" saying "verdict: unfrozen"
      When owner@example.eu unfreezes "f1"
      And I open /freezes
      Then the page has no clock and runs no script

    Scenario: A failed unfreeze shows why and Unfreeze again; the ended list keeps why
      Given the cluster refuses the Jobs' logs
      And the Job "unfreeze-f1-1" will end "Complete" saying "verdict: unfrozen"
      And I am signed in with the role convergence
      When I press Freeze with 15 minutes because "switch"
      And the Job "freeze-f1" ends "Complete" saying "verdict: frozen until 2026-12-21T12:15:00Z"
      And I open /freezes
      Then the page offers "Unfreeze again"
      And the page says "no verdict"
      Given the cluster answers the Jobs' logs
      When owner@example.eu unfreezes "f1"
      And the Job "unfreeze-f1-2" ends "Complete" saying "verdict: unfrozen"
      And I open /freezes
      Then the page says "then the unfreeze Job: no verdict"

    Scenario Outline: The page's forms refuse what they cannot take
      Given I am signed in with the role convergence
      When I post <form> to <path>
      Then the answer is <status>
      And the answer says "<said>"

      Examples:
        | form                                                     | path                  | status | said                                  |
        | repository=Sustenaut/auth&minutes=5&reason=x&token=bad  | /freezes              | 403    | the form has expired                  |
        | repository=Sustenaut/auth&minutes=x&reason=x&token=good | /freezes              | 409    | lasts 1 to 30 minutes                 |
        | token=bad                                                | /freezes/f1/unfreeze  | 403    | the form has expired                  |
        | token=good                                               | /freezes/f1/unfreeze  | 409    | that freeze is not current            |

    Scenario: An engine that freezes nothing says so
      Given an engine without freezes, and I am signed in with the role convergence
      When I open /freezes
      Then the answer is 503
      When I post repository=Sustenaut/auth&minutes=5&reason=x&token=good to /freezes
      Then the answer is 503
      When I post token=good to /freezes/f1/unfreeze
      Then the answer is 503

    Scenario: Signed in, I open an admin window from the page, see it, and close it
      Given release-state declares an admin tunnel "keycloak-admin" of Sustenaut/auth
      And the Job "window-f1" will end "Complete" saying "verdict: open"
      And I am signed in with the role convergence
      When I open /freezes
      Then the page offers "Open an admin window"
      And the page says "Its admin tunnel is closed by default"
      When I press Open an admin window with 10 minutes because "fix a client"
      Then the answer is 303
      When I open /freezes
      Then the page says "auth admin window: open"
      And the page offers "Close the admin window"
      And the page has a clock to "2026-12-21T12:10:00Z", runs /static/freezes.js, and refreshes every 20 s without script
      Given the Job "close-f1-1" will end "Failed" saying "verdict: not closed: 403"
      When I press Close of "f1"
      Then the answer is 303
      When I open /freezes
      Then the page offers "Close again"
      And the page says "not closed: not closed: 403"
      Given the Job "close-f1-2" will end "Complete" saying "verdict: closed"
      When I press Close of "f1"
      And I open /freezes
      Then the page says "auth admin window"
      And the page offers "Open an admin window"

    Scenario: Not signed in, the page shows Open and Close unusable
      Given release-state declares an admin tunnel "keycloak-admin" of Sustenaut/auth
      When I open /freezes
      Then the page says "Sign in with the role convergence to open one"
      Given the Job "window-f1" will end "Complete" saying "verdict: open"
      When owner@example.eu opens an admin window of Sustenaut/auth for 10 minutes because "fix a client"
      And I open /freezes
      Then the page says "Sign in with the role convergence to close it"

    Scenario Outline: The window forms refuse what they cannot take
      Given release-state declares an admin tunnel "keycloak-admin" of Sustenaut/auth
      And I am signed in with the role convergence
      When I post <form> to <path>
      Then the answer is <status>
      And the answer says "<said>"

      Examples:
        | form                                                     | path                  | status | said                              |
        | repository=Sustenaut/auth&minutes=5&reason=x&token=bad  | /freezes/windows      | 403    | the form has expired              |
        | repository=Sustenaut/auth&minutes=x&reason=x&token=good | /freezes/windows      | 409    | Not opened: an admin window of    |
        | token=bad                                                | /freezes/f1/close     | 403    | the form has expired              |
        | token=good                                               | /freezes/f1/close     | 409    | Not closed: that admin window     |

    Scenario: An engine that freezes nothing opens and closes no window
      Given an engine without freezes, and I am signed in with the role convergence
      When I post repository=Sustenaut/auth&minutes=5&reason=x&token=good to /freezes/windows
      Then the answer is 503
      When I post token=good to /freezes/f1/close
      Then the answer is 503

  Rule: A Job is watched as it goes, on the page and in /operations

    Scenario: Opening a window shows each stage of its Job, from the pod waiting to the verdict
      Given release-state declares an admin tunnel "keycloak-admin" of Sustenaut/auth
      And I am signed in with the role convergence
      When owner@example.eu opens an admin window of Sustenaut/auth for 10 minutes because "fix a client"
      Then the operation is "running" at "Open: Container started (its Job has no pod yet)"
      When the Job's pod is waiting for its image
      Then the operation is "running" at "Open: Container started (its pod is Pending (ContainerCreating))"
      When the Job's pod runs
      Then the operation is "running" at "Open: Script run"
      When the Job has printed "step: selector removed"
      Then the operation is "running" at "Open: Script run (step: selector removed)"
      When I open /freezes
      Then the page has a clock to "2026-12-21T12:10:00Z", runs /static/freezes.js, and refreshes every 2 s without script
      And the page says "step: selector removed"
      When the Job "window-f1" ends "Complete" saying "verdict: open"
      Then the operation is "running" at "Open until 2026-12-21T12:10:00Z"
      And the operation's steps are "Open: Job made done, Open: Container started done, Open: Script run done, Open: Verdict read done"
      And the operation's "id" is "window:f1"
      And the operation's "action" is "window.open"
      And the operation's "by" is "owner@example.eu"
      And the operation's "retry" is null
      And asked again with its ETag, the engine says nothing changed; once it did, it answers whole

    Scenario: A pod that cannot start says why while the Job waits
      Given release-state declares an admin tunnel "keycloak-admin" of Sustenaut/auth
      And I am signed in with the role convergence
      And the Job's pod cannot pull its image
      When owner@example.eu opens an admin window of Sustenaut/auth for 10 minutes because "fix a client"
      Then the operation is "running" at "Open: Container started (its pod cannot start: ImagePullBackOff (not found))"
      Given the Job "close-f1-1" will end "Failed" saying "verdict: not closed: the API server said 403"
      When the Job "window-f1" ends "Failed" saying "no such image"
      Then the operation is "failed" at "Not closed"
      And the operation's step "Open: Container started" says "its Job failed (BackoffLimitExceeded)"
      And the operation's step "Close: Verdict read" says "not closed: the API server said 403"
      And the operation's "retry" is {"action": "window.close", "href": "/freezes/f1/close"}
      Given the Job "close-f1-2" will end "Complete" saying "verdict: closed"
      When I press Close of "f1"
      Then the operation is "done" at "Ended"
      And the operation's step "Close (2): Verdict read" says "closed"
      And no two of the operation's steps have the same name

    Scenario: Jobs that cannot be made say so at their first stage
      Given release-state declares an admin tunnel "keycloak-admin" of Sustenaut/auth
      And I am signed in with the role convergence
      And the cluster refuses to make Jobs
      When owner@example.eu opens an admin window of Sustenaut/auth for 10 minutes because "fix a client"
      Then the operation is "failed" at "Not closed"
      And the operation's step "Open: Job made" says "kubectl create Job: forbidden"

    Scenario: Pods the engine may not read hide the stages between, and stop nothing
      Given release-state declares an admin tunnel "keycloak-admin" of Sustenaut/auth
      And I am signed in with the role convergence
      And the cluster refuses to read pods
      When owner@example.eu opens an admin window of Sustenaut/auth for 10 minutes because "fix a client"
      Then the operation is "running" at "Open: Container started"
      And the log says once, however often it looked, that the pod of "window-f1" was not read
      When the Job "window-f1" ends "Complete" saying "verdict: open"
      Then the operation is "running" at "Open until 2026-12-21T12:10:00Z"

    Scenario: A pod listed late takes no stage back
      Given release-state declares an admin tunnel "keycloak-admin" of Sustenaut/auth
      And I am signed in with the role convergence
      And the Job's pod runs
      When owner@example.eu opens an admin window of Sustenaut/auth for 10 minutes because "fix a client"
      Then the operation is "running" at "Open: Script run"
      When the Job's pod is waiting for its image
      And the Job "window-f1" ends "Complete" saying "verdict: open"
      Then the operation is "running" at "Open until 2026-12-21T12:10:00Z"

    Scenario: A freeze's own steps stand around its Jobs' stages
      Given Sustenaut/auth is frozen
      And I am signed in with the role convergence
      Then the operation is "running" at "Frozen until 2026-12-21T12:15:00Z"
      And the operation's steps are "Hold access changes done, Turn the deploy workflow off done, Freeze: Job made done, Freeze: Container started done, Freeze: Script run done, Freeze: Verdict read done"
      And the operation's "action" is "freeze.start"
      Given the Job "unfreeze-f1-1" will end "Complete" saying "verdict: unfrozen"
      When owner@example.eu unfreezes "f1"
      Then the operation is "done" at "Ended"

    Scenario: An engine that freezes nothing runs nothing
      Given an engine without freezes, and I am signed in with the role convergence
      When I read /operations
      Then it lists no operation

  Rule: What is being opened or frozen may be cancelled, and is undone

    Background:
      Given release-state declares an admin tunnel "keycloak-admin" of Sustenaut/auth

    Scenario: A window cancelled while its Job runs is closed again, once that Job has ended
      When the console opens an admin window, and its Job "window-f1" is running
      And the console sends cancel of the window "f1"
      Then the answer is 200
      And at the console "Admin window of auth" is "running", its step begins "Cancelling: Open: ", and it can't be cancelled again
      And the Job "close-f1-1" is not made
      When the console sends cancel of the window "f1"
      Then the answer is 200
      Given the Job "close-f1-1" will end "Complete" saying "verdict: closed"
      And the Job "window-f1" will end "Complete" saying "verdict: open"
      Then no freeze is current, the last ended "cancelled"
      And the window was never open
      When the console sends cancel of the window "f1"
      Then the answer is 200
      And nothing is current at the console, and "Admin window of auth" was cancelled

    Scenario: A window cancelled just after it opened is closed
      Given the Job "window-f1" will end "Complete" saying "verdict: open"
      And the Job "close-f1-1" will end "Complete" saying "verdict: closed"
      When the console opens an admin window for 10 minutes because "fix a client"
      And the console sends cancel of the window "f1"
      Then no freeze is current, the last ended "cancelled"

    Scenario: A window cancelled before its Job was made never makes it
      When the engine stops before it makes the window's Job, and the window is cancelled
      And the Job "close-f1-1" will end "Complete" saying "verdict: closed"
      And the engine starts again
      Then no freeze is current, the last ended "cancelled"
      And the Job "window-f1" is not made

    Scenario: A cancelled window that cannot be closed stays, with Close again
      Given the Job "close-f1-1" will end "Failed" saying "verdict: not closed: the API server said 403"
      When the console opens an admin window, and its Job "window-f1" is running
      And the console sends cancel of the window "f1"
      Given the Job "window-f1" will end "Complete" saying "verdict: open"
      Then the freeze is "close-failed" until "2026-12-21T12:10:00Z"
      When the console sends cancel of the window "f1"
      Then the answer is 409
      And the answer says "it is close-failed: end it again instead"
      Given the Job "close-f1-2" will end "Complete" saying "verdict: closed"
      When the console sends close of the window "f1"
      Then no freeze is current, the last ended "cancelled"

    Scenario Outline: A freeze cancelled <when> is unfrozen, its workflow on and the lock released
      Given the Job "unfreeze-f1-1" will end "Complete" saying "verdict: unfrozen"
      When the console freezes, and its Job "freeze-f1" is running
      And <first>
      And <second>
      Then no freeze is current, the last ended "cancelled"
      And the change lock is free
      And the workflow is on
      And the Job "freeze-f1" was made once

      Examples:
        | when                | first                                                                                   | second                                                                                  |
        | while its Job runs  | the console sends cancel of the freeze "f1"                                             | the Job "freeze-f1" will end "Complete" saying "verdict: frozen until 2026-12-21T12:15:00Z" |
        | once it took hold   | the Job "freeze-f1" will end "Complete" saying "verdict: frozen until 2026-12-21T12:15:00Z" | the console sends cancel of the freeze "f1", once it is frozen                          |
        | as its Job fails    | the console sends cancel of the freeze "f1"                                             | the Job "freeze-f1" will end "Failed" saying "verdict: not frozen"                      |

  Rule: The console's Maintenance area does what the page does

    Scenario: At the console, I open an admin window, watch it, and close it
      Given release-state declares an admin tunnel "keycloak-admin" of Sustenaut/auth
      And the Job "window-f1" will end "Complete" saying "verdict: open"
      When the console asks for the freezes
      Then the console may freeze "auth" for up to 30 minutes, or open its admin window
      And nothing is current at the console
      When the console opens an admin window for 10 minutes because "fix a client"
      Then the answer is 200
      When the console asks for the freezes
      Then at the console "Admin window of auth" is "running" at "Open until 2026-12-21T12:10:00Z", and "close" ends it
      And at the console it is by "owner@example.eu" because "fix a client", and its steps end with "Open: Verdict read"
      Given the Job "close-f1-1" will end "Complete" saying "verdict: closed"
      When the console sends close of the window "f1"
      Then the answer is 200
      When the console asks for the freezes
      Then nothing is current at the console, and "Admin window of auth" ended

    Scenario: At the console, I freeze and unfreeze
      Given the Job "freeze-f1" will end "Complete" saying "verdict: frozen until 2026-12-21T12:15:00Z"
      When the console freezes for 15 minutes because "switch"
      And the console asks for the freezes
      Then at the console "Freeze of auth" is "running" at "Frozen until 2026-12-21T12:15:00Z", and "unfreeze" ends it
      Given the Job "unfreeze-f1-1" will end "Complete" saying "verdict: unfrozen"
      When the console sends unfreeze of the freeze "f1"
      And the console asks for the freezes
      Then nothing is current at the console, and "Freeze of auth" ended

    Scenario: The console is told what the engine's own deploy waits for
      When the console asks for the freezes
      Then nothing holds a deploy at the console
      Given a release "r1" is being cut
      When the console asks for the freezes
      Then at the console a deploy is held by the release "r1", "cutting"

    Scenario Outline: What the engine will not do, it says why: <asked>
      When the console posts <asked> to <path>
      Then the answer is <status>
      And the answer says "<said>"

      Examples:
        | asked                                                          | path                | status | said                                             |
        | {"repository": "Sustenaut/auth", "minutes": 31, "reason": "x"}  | freezes             | 409    | a freeze of Sustenaut/auth lasts 1 to 30 minutes |
        | {"repository": "Sustenaut/auth", "minutes": "5", "reason": "x"} | freezes             | 409    | a freeze of Sustenaut/auth lasts 1 to 30 minutes |
        | {"repository": "Sustenaut/auth", "minutes": 5}                  | freezes             | 409    | say why                                          |
        | {"minutes": 5, "reason": "x"}                                  | windows             | 409    | no state repository declares an admin tunnel     |
        | []                                                             | windows             | 400    | The body is a JSON object                        |
        | not JSON                                                       | freezes             | 400    | The body is a JSON object                        |
        | far too much text                                              | freezes             | 413    | too much text                                    |
        | {}                                                             | freezes/f1/unfreeze | 409    | that freeze is not current                       |
        | {}                                                             | windows/f1/close    | 409    | that admin window is not current                 |
        | {}                                                             | windows/f1/cancel   | 409    | that admin window is not current                 |
        | {}                                                             | freezes/f1/cancel   | 409    | that freeze is not current                       |

    Scenario: An engine that freezes nothing says so to the console
      Given an engine without freezes, and I am signed in with the role convergence
      When the console asks for the freezes
      Then the answer is 503
      And the answer says "This engine freezes nothing"
