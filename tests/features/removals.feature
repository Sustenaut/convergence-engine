Feature: Remove person, as a live run
  On /access, a controller removes a person: their account is switched off now, by a live run
  of the auth.access need alone that carries the operation access-remove, walked by the unit's
  Job (pubdeploy's executor runs `pubdeploy access-remove` in place of the need's fulfil walk,
  as the controller). The press approves it once its plan is walked, and the operation is in
  the plan's key. Once the run is done, the engine takes the person out of config as an access
  change (changes.feature), saying when Keycloak deletes the account. A run that ends otherwise proposes nothing, and the
  page says the account is still active.

  Background:
    Given the access unit, walked by a Job in "auth", with the needs "k8s.secret:a" ready and "auth.access:team" ready after it
    And its access config names the controller "owner@example.eu", and "anna@example.org" and "carl@example.org" in "data"

  Scenario: A controller removes a person: one need, the operation in its key, a Job in auth, then a pull request
    When the controller removes "anna@example.org", typing "anna@example.org"
    Then the answer is 201, naming the run
    And the run walks "auth.access:team" alone, a fulfil after nothing
    And the run's plan says "access-remove: [someone]", and its key binds the operation
    And the run is running, approved by the controller
    And the run, read with its token, carries the operation access-remove of "anna@example.org" through "auth.access:team"
    And its Job walks in "auth", saying the controller approved it
    And the journal's results name no address
    When the run's executor posts the event "auth.access:team" from "waiting" to "checking"
    And the run's executor posts the event "auth.access:team" from "checking" to "found"
    And the run's executor posts the event "auth.access:team" from "found" to "fulfilling"
    And the run's executor posts the event "auth.access:team" from "fulfilling" to "checking"
    And the run's executor posts the event "auth.access:team" from "checking" to "ready"
    And the run's executor posts its exit 0
    Then the run ends "done" with "auth.access:team" ready
    And the engine proposed removing "anna@example.org" as the controller, saying Keycloak deletes the account 30 days later
    And the access page shows "anna@example.org" removed, with the day Keycloak deletes the account and the pull request
    And once config no longer names "anna@example.org", their page still shows the removal, for Put back

  Scenario: At the console, whose token never says controller, one the access config names removes a person too
    When the controller, at the console removes "anna@example.org", typing "anna@example.org"
    Then the answer is 201, naming the run
    And the run is running, approved by the controller

  Scenario: A removal done since the last check is not pressed again
    When the controller removes "anna@example.org", typing "anna@example.org"
    And the run's executor walks "auth.access:team" to ready, and exits 0
    And the controller removes "anna@example.org", typing "anna@example.org"
    Then the answer is 409, saying "propose their removal from config"

  Scenario: A run that does not end done proposes nothing, and the page says why
    When the controller removes "anna@example.org", typing "anna@example.org"
    And the run's executor posts the event "auth.access:team" from "waiting" to "checking"
    And the run's executor posts the event "auth.access:team" from "checking" to "found"
    And the run's executor posts the event "auth.access:team" from "found" to "fulfilling"
    And the run's executor posts the event "auth.access:team" from "fulfilling" to "failed"
    And the run's executor posts its exit 0
    Then the run ends "failed" with "auth.access:team" failed
    And nothing was proposed
    And the access page shows "anna@example.org"'s removal "failed", saying "not ready: auth.access:team failed"

  Scenario: While the run lasts, the page shows it, and a second press is refused
    When the controller removes "anna@example.org", typing "anna@example.org"
    And the controller removes "anna@example.org", typing "anna@example.org"
    Then the answer is 409, saying "already running"
    And the access page shows "anna@example.org"'s removal "running", saying ""

  Scenario: A run's modes do not switch
    When the controller removes "anna@example.org", typing "anna@example.org"
    Then switching "auth.access:team" to check is refused with 409, saying "no mode to switch"

  Scenario Outline: A change that is not started is said on the page
    Given proposing <fails>
    When the controller removes "anna@example.org", typing "anna@example.org"
    And the run's executor walks "auth.access:team" to ready, and exits 0
    Then the run ends "done" with "auth.access:team" ready
    And the access page shows the pull request of "anna@example.org"'s removal failed: "<said>"
    And the log says "not proposed"

    Examples:
      | fails                   | said                                         |
      | is refused              | GitHub refused the proposal (no)             |
      | fails on its own        | the change could not be started (RuntimeError) |

  Scenario Outline: A press that is wrong is refused, and nothing runs
    Given <given>
    When <who> removes "<address>", typing "<typed>"
    Then the answer is <status>, saying "<said>"
    And no run was made

    Examples:
      | given                                       | who                        | address           | typed             | status | said                                         |
      | nothing more                                | the controller             | anna@example.org  | anna@example.com  | 400    | type the address, anna@example.org           |
      | a freeze holds the change lock              | the controller             | anna@example.org  | anna@example.org  | 409    | auth is being updated: access changes are paused until 12:15 UTC |
      | nothing more                                | the controller             | owner@example.eu  | owner@example.eu  | 409    | you cannot remove yourself                   |
      | a second controller "boss@example.eu"       | the controller             | boss@example.eu   | boss@example.eu   | 409    | controllers are changed by hand              |
      | nothing more                                | the controller             | dora@example.org  | dora@example.org  | 409    | dora@example.org is not in the access config |
      | the last check found anna@example.org switched off | the controller      | anna@example.org  | anna@example.org  | 409    | propose their removal from config            |
      | the unit walks inline                       | the controller             | anna@example.org  | anna@example.org  | 409    | an operation runs only as the unit's Job     |
      | no walk has shown the access converger      | the controller             | anna@example.org  | anna@example.org  | 503    | no walk has shown an auth.access need yet    |
      | the clone has no state.json                 | the controller             | anna@example.org  | anna@example.org  | 503    | state.json could not be read                 |
      | the engine may not write                    | the controller             | anna@example.org  | anna@example.org  | 409    | this engine fulfils nothing                  |
      | the unit's deploy block is not JSON         | the controller             | anna@example.org  | anna@example.org  | 409    | its deploy block could not be read           |
      | storage refuses every write                 | the controller             | anna@example.org  | anna@example.org  | 409    | the journal refused it: nothing was started  |
      | nothing more                                | a person with the role convergence | anna@example.org | anna@example.org | 403 | Remove person is a controller's       |
      | nothing more                                | the controller, from another site | anna@example.org | anna@example.org | 403 | this site's own page               |

  Scenario: A removal that is not an object is refused
    When the controller posts the removal "[]"
    Then the answer is 400, saying "a removal is {address, confirm}"

  Scenario: The engine's own executor never runs an operation
    When the engine's executor is asked to walk an operation's run on a unit not fulfilled as a Job
    Then that run ends "failed", saying "an operation runs only as the unit's Job"

  Scenario: A plan walk that no longer shows the need fails the run, and nothing walks
    Given the unit's next walk no longer shows "auth.access:team"
    When the controller removes "anna@example.org", typing "anna@example.org"
    Then the run ends "failed"
    And the request ended "failed", saying "the unit has no need auth.access:team"
    And no Job was made for it

  Scenario: A unit whose last walk lacks the need is refused before anything runs
    When an operation names the need "auth.access:other" of the access unit
    Then it is refused, saying "has no need auth.access:other"

  Scenario: The run keeps its one need when the engine starts again
    When the controller removes "anna@example.org", typing "anna@example.org"
    And a new pod starts the runs from storage
    Then the run read back walks "auth.access:team" alone
