Feature: Put back and Resend invitation, as live runs
  On /access, a controller puts back a person a Remove person took out, within the 30 days
  before Keycloak deletes the account: a live run of the auth.access need alone carrying the
  operation access-restore, walked by the unit's Job (pubdeploy's executor runs `pubdeploy
  access-restore`), which switches the account on again, takes its stamp away and sends a new
  invitation, in no set. Once it is done, the engine proposes adding the person back with the
  sets their removal recorded. Resend invitation sends someone in config their invitation again,
  the same way (access-resend), and proposes nothing.

  Background:
    Given the access unit, walked by a Job in "auth", with the needs "k8s.secret:a" ready and "auth.access:team" ready after it
    And its access config names the controller "owner@example.eu", and "anna@example.org" and "carl@example.org" in "data"

  Scenario: A removal records the sets the person was in
    When the controller removes "anna@example.org", typing "anna@example.org"
    Then the run carries the operation access-remove of "anna@example.org" with the sets "data"

  Scenario: A controller puts back a removed person: a live run, then a pull request adding them back
    Given "anna@example.org" was removed, their removal's pull request merged
    When the controller puts back "anna@example.org", typing "anna@example.org"
    Then the answer is 201, naming the run
    And the run walks "auth.access:team" alone, a fulfil after nothing
    And the run carries the operation access-restore of "anna@example.org" with the sets "data"
    And the open proposals were read afresh
    When the run's executor walks "auth.access:team" to ready, and exits 0
    Then the run ends "done" with "auth.access:team" ready
    And the engine proposed adding "anna@example.org" back in "data" as the controller
    And the access page shows "anna@example.org" put back, with the pull request

  Scenario: A person put back is removed again the usual way
    Given "anna@example.org" was removed, their removal's pull request closed unmerged
    When the controller puts back "anna@example.org", typing "anna@example.org"
    And the run's executor walks "auth.access:team" to ready, and exits 0
    And the controller removes "anna@example.org", typing "anna@example.org"
    Then the answer is 201, naming the run

  Scenario: A person still in config is put back with no pull request: the next Fulfil puts them in their sets
    Given "anna@example.org" was removed, their removal's pull request closed unmerged
    When the controller puts back "anna@example.org", typing "anna@example.org"
    And the run's executor walks "auth.access:team" to ready, and exits 0
    Then nothing was proposed
    And the access page shows "anna@example.org" put back, with no pull request: "they are still in config"

  Scenario: A removal the record of what was applied still names says a Fulfil must follow its merge
    When the controller removes "anna@example.org", typing "anna@example.org"
    And the run's executor walks "auth.access:team" to ready saying "not amended: the last applied access could not be read", and exits 0
    Then the removal's pull request says "run a Fulfil of auth.access after this merges"

  Scenario: A person still in config whose removal was not taken out of the record cannot be put back
    Given "anna@example.org" was removed, the record of what was applied not amended, their removal's pull request closed unmerged
    When the controller puts back "anna@example.org", typing "anna@example.org"
    Then the answer is 409, saying "no Fulfil would put them back in their sets: propose their removal first"

  Scenario: Someone put back since the last check is removed again, though the check still shows them switched off
    Given "anna@example.org" was removed, their removal's pull request closed unmerged
    And the last check found anna@example.org switched off
    And "anna@example.org" was put back since
    When the controller removes "anna@example.org", typing "anna@example.org"
    Then the answer is 201, naming the run

  Scenario: Someone put back since the last check can have their invitation sent again
    Given "anna@example.org" was removed, their removal's pull request closed unmerged
    And the last check found anna@example.org switched off
    And "anna@example.org" was put back since
    When the controller resends "anna@example.org"'s invitation
    Then the answer is 201, naming the run

  Scenario: A removal that recorded no sets is put back with no pull request
    Given "anna@example.org" is in no set in config
    And "anna@example.org" was removed, their removal's pull request merged
    When the controller puts back "anna@example.org", typing "anna@example.org"
    And the run's executor walks "auth.access:team" to ready, and exits 0
    Then nothing was proposed
    And the access page shows "anna@example.org" put back, with no pull request: "no sets were recorded"

  Scenario: A clone that cannot be refreshed is said on the page
    Given "anna@example.org" was removed, their removal's pull request merged
    When the controller puts back "anna@example.org", typing "anna@example.org"
    And refreshing the clone fails
    And the run's executor walks "auth.access:team" to ready, and exits 0
    Then nothing was proposed
    And the access page shows "anna@example.org" put back, with no pull request: "the access config could not be read (OSError)"

  Scenario: A put back that does not end done proposes nothing
    Given "anna@example.org" was removed, their removal's pull request merged
    When the controller puts back "anna@example.org", typing "anna@example.org"
    And the run's executor posts the event "auth.access:team" from "waiting" to "checking"
    And the run's executor posts the event "auth.access:team" from "checking" to "found"
    And the run's executor posts the event "auth.access:team" from "found" to "fulfilling"
    And the run's executor posts the event "auth.access:team" from "fulfilling" to "failed"
    And the run's executor posts its exit 0
    Then the run ends "failed" with "auth.access:team" failed
    And nothing was proposed

  Scenario Outline: A put back that is wrong is refused, and nothing runs
    Given <given>
    When <who> puts back "<address>", typing "<typed>"
    Then the answer is <status>, saying "<said>"

    Examples:
      | given                                                              | who                                | address          | typed            | status | said                                           |
      | nothing more                                                       | the controller                     | anna@example.org | anna@example.org | 409    | has no done Remove person to undo              |
      | "anna@example.org" was removed, their removal's pull request merged | the controller                    | anna@example.org | anna@example.com | 400    | type the address, anna@example.org             |
      | nothing more                                                       | the controller                     | owner@example.eu | owner@example.eu | 409    | you cannot put yourself back                   |
      | a proposal for anna@example.org is pending as #7                   | the controller                     | anna@example.org | anna@example.org | 409    | has no done Remove person to undo              |
      | nothing more                                                       | a person with the role convergence | anna@example.org | anna@example.org | 403    | Put back is a controller's                     |

  Scenario: A put back while a proposal for the person is pending is refused
    Given "anna@example.org" was removed, their removal's pull request closed unmerged
    And a proposal for anna@example.org is pending as #7
    When the controller puts back "anna@example.org", typing "anna@example.org"
    Then the answer is 409, saying "a proposal for anna@example.org is pending (#7): merge or close it first"

  Scenario: A put back when the open proposals cannot be read is refused
    Given "anna@example.org" was removed, their removal's pull request merged
    And the open proposals cannot be read
    When the controller puts back "anna@example.org", typing "anna@example.org"
    Then the answer is 503, saying "the open proposals could not be read (GitHub 502)"

  Scenario: An account Keycloak has deleted cannot be put back
    Given "anna@example.org" was removed, their removal's pull request merged
    And 30 days pass
    When the controller puts back "anna@example.org", typing "anna@example.org"
    Then the answer is 409, saying "add them as a new person"

  Scenario: A put back that is not an object is refused
    When the controller posts the put back "[]"
    Then the answer is 400, saying "a put back is {address, confirm}"

  Scenario: Resend invitation: a live run, and no pull request
    When the controller resends "anna@example.org"'s invitation
    Then the answer is 201, naming the run
    And the run carries the operation access-resend of "anna@example.org"
    When the run's executor walks "auth.access:team" to ready, and exits 0
    Then the run ends "done" with "auth.access:team" ready
    And nothing was proposed
    And the access page shows "anna@example.org"'s invitation resent

  Scenario Outline: A resend that is wrong is refused
    Given <given>
    When the controller resends "<address>"'s invitation
    Then the answer is 409, saying "<said>"

    Examples:
      | given                                              | address          | said                                          |
      | nothing more                                       | dora@example.org | dora@example.org is not in the access config  |
      | the last check found anna@example.org switched off | anna@example.org | switched off: put them back first             |

  Scenario: A resend that is not an object is refused
    When the controller posts the resend "[]"
    Then the answer is 400, saying "a resend is {address}"
