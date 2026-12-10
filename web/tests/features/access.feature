Feature: The access page
  /access drawn in jsdom from what the engine embeds: who is in which permission set as the
  access config gives them, the controllers, and the access converger's last check. A person
  who may propose proposes changes as pull requests; a controller removes a person, by a run
  that switches their account off, then a pull request.

  Scenario: Each person's sets show as a row, with the converger's last check above
    Given the access config gives anna@example.org the sets "data, docs" and bob@example.org the set "data"
    And the converger's last check was "drift", saying "take bob@example.org out of the set data"
    When the access page is drawn
    Then the row "anna@example.org" reads "Member", "Member"
    And the row "bob@example.org" reads "Member", "—"
    And the page shows "take bob@example.org out of the set data"
    And the page shows the controller "owner@example.eu"
    And nothing on the page can be pressed

  Scenario: A problem is shown instead of the table
    Given the engine could not read the access config: "state.json has no access block"
    When the access page is drawn
    Then the page shows "state.json has no access block"
    And there is no table

  Scenario: A controller presses a cell to propose putting a person in a set
    Given the access config gives anna@example.org the sets "data, docs" and bob@example.org the set "data"
    And I may propose
    When the access page is drawn
    And I press "bob@example.org in docs"
    Then the engine was asked to propose '{"change":"join","address":"bob@example.org","set":"docs","blob":"b10b"}'
    And the page shows "Proposed as pull request #12: access: put bob@example.org in docs"
    And the row "bob@example.org" reads "Member", "Adding"

  Scenario: A refused proposal shows why, with the check's lines
    Given the access config gives anna@example.org the sets "data, docs" and bob@example.org the set "data"
    And I may propose
    And the engine refuses proposals, saying "the access converger could not apply the change" and "a set no permission reaches"
    When the access page is drawn
    And I press "anna@example.org in docs"
    Then the page shows "the access converger could not apply the change"
    And the page shows "a set no permission reaches"

  Scenario: Open proposals show on their cells and in a list
    Given the access config gives anna@example.org the sets "data, docs" and bob@example.org the set "data"
    And the open proposal #7 takes anna@example.org out of docs
    And the open proposal #8 adds carl@example.org in data
    When the access page is drawn
    Then the row "anna@example.org" reads "Member", "Removing"
    And the row "carl@example.org" reads "Adding", "—"
    And the page shows "#7 access: take anna@example.org out of docs"

  Scenario: A controller adds a person, describes a set and puts a permission in one
    Given the access config gives anna@example.org the sets "data, docs" and bob@example.org the set "data"
    And I may propose
    When the access page is drawn
    And I type "dora@example.org" as "Email address", tick "docs" and press "Propose adding them"
    And I type "Sign off docs" as "Description" and press "Propose the description"
    And I press "Propose the permission"
    Then the engine was asked to propose '{"change":"add-person","address":"dora@example.org","sets":["docs"],"blob":"b10b"}'
    And the engine was asked to propose '{"change":"describe","set":"data","description":"Sign off docs","blob":"b10b"}'
    And the engine was asked to propose '{"change":"grant","set":"data","permission":"sustenaut.eu/data","blob":"b10b"}'
    And the row "dora@example.org" reads "—", "Adding"

  Scenario: A person without the right sees why they cannot propose
    Given the access config gives anna@example.org the sets "data, docs" and bob@example.org the set "data"
    And I may not propose, because "Proposing needs the controller role or the permission access-proposer"
    When the access page is drawn
    Then the page shows "Proposing needs the controller role or the permission access-proposer."
    And nothing on the page can be pressed

  Scenario: A controller removes a person, typing their address
    Given the access config gives anna@example.org the sets "data, docs" and bob@example.org the set "data"
    And I may remove people
    When the access page is drawn
    And I choose "bob@example.org" as "Person", open "Remove bob@example.org", type "bob@example.org" and press "Remove now"
    Then the engine was asked to remove "bob@example.org"
    And the page shows "Removing bob@example.org: follow its run"
    And the page shows "the account is active until this ends"

  Scenario: Remove now stays disabled until the address is typed
    Given the access config gives anna@example.org the sets "data, docs" and bob@example.org the set "data"
    And I may remove people
    When the access page is drawn
    And I open "Remove anna@example.org" and type "anna@"
    Then "Remove now" cannot be pressed

  Scenario: A refused removal shows why
    Given the access config gives anna@example.org the sets "data, docs" and bob@example.org the set "data"
    And I may remove people
    And the engine refuses removals, saying "that is already running: wait for its run to end"
    When the access page is drawn
    And I open "Remove anna@example.org", type "anna@example.org" and press "Remove now"
    Then the page shows "that is already running: wait for its run to end"

  Scenario: A removal done shows when Keycloak deletes the account, and its pull request
    Given the access config gives anna@example.org the sets "data, docs" and bob@example.org the set "data"
    And bob@example.org's removal ended "done", switched off "2026-12-09T20:00:00Z", with pull request #12
    When the access page is drawn
    Then the page shows "Keycloak deletes the account on 2027-01-08 unless it is put back"
    And the page shows "#12 removes them from config"

  Scenario: A removal done whose pull request was not opened says why, and offers to propose again
    Given the access config gives anna@example.org the sets "data, docs" and bob@example.org the set "data"
    And I may propose
    And bob@example.org's removal ended "done", switched off "2026-12-09T20:00:00Z", its pull request refused: "GitHub refused the proposal (no)"
    And the converger's last check found bob@example.org switched off
    When the access page is drawn
    Then the page shows "No pull request: GitHub refused the proposal (no)."
    And the page shows "bob@example.org: removed in the realm, still in config."
    When I press "Propose removing bob@example.org from config"
    Then the engine was asked to propose '{"change":"remove","address":"bob@example.org","blob":"b10b"}'

  Scenario: After the engine restarts, a done removal shows its open pull request
    Given the access config gives anna@example.org the sets "data, docs" and bob@example.org the set "data"
    And bob@example.org's removal ended "done", switched off "2026-12-09T20:00:00Z", its pull request unknown
    And the open proposal #14 removes bob@example.org
    When the access page is drawn
    Then the page shows "#14 removes them from config"

  Scenario: A removal already proposed is said so
    Given the access config gives anna@example.org the sets "data, docs" and bob@example.org the set "data"
    And I may propose
    And the converger's last check found bob@example.org switched off
    And the engine answers that removal is already pull request #9
    When the access page is drawn
    And I press "Propose removing bob@example.org from config"
    Then the page shows "Already proposed as pull request #9"

  Scenario: A removal that did not finish is red, and says the account is still active
    Given the access config gives anna@example.org the sets "data, docs" and bob@example.org the set "data"
    And bob@example.org's removal ended "failed", saying "not ready: auth.access:team failed"
    When the access page is drawn
    Then the page shows "Removing bob@example.org did not finish (failed: not ready: auth.access:team failed"
    And the page shows "switch it off in the Keycloak admin console"

  Scenario: A removal running past a minute says so
    Given the access config gives anna@example.org the sets "data, docs" and bob@example.org the set "data"
    And bob@example.org's removal started 2 minutes ago and still runs
    When the access page is drawn
    Then the page shows "still running; the account is active until this ends"

  Scenario: A controller puts back a removed person, typing their address
    Given the access config gives anna@example.org the sets "data, docs" and bob@example.org the set "data"
    And I may remove people
    And bob@example.org's removal ended "done", switched off "2026-12-09T20:00:00Z", with pull request #12
    And bob@example.org's removal recorded the sets "data"
    When the access page is drawn
    And I open "Put bob@example.org back", type "bob@example.org" and press "Put back now"
    Then the engine was asked to put back "bob@example.org"
    And the page shows "Putting back bob@example.org: follow its run"
    And the page shows "the account stays switched off until this ends"

  Scenario: Put back says which sets the pull request puts them back in
    Given the access config gives anna@example.org the sets "data, docs" and bob@example.org the set "data"
    And I may remove people
    And bob@example.org's removal ended "done", switched off "2026-12-09T20:00:00Z", with pull request #12
    And bob@example.org's removal recorded the sets "data"
    When the access page is drawn
    And I open "Put bob@example.org back" and type "bob@"
    Then the page shows "adds them back to config in data"
    And "Put back now" cannot be pressed

  Scenario: An account Keycloak has deleted offers no Put back
    Given the access config gives anna@example.org the sets "data, docs" and bob@example.org the set "data"
    And I may remove people
    And bob@example.org's removal ended "done", switched off "2026-11-01T20:00:00Z", deleted on "2026-12-01"
    When the access page is drawn
    Then the page has no "Put bob@example.org back"

  Scenario: Someone who may not remove sees no Put back
    Given the access config gives anna@example.org the sets "data, docs" and bob@example.org the set "data"
    And bob@example.org's removal ended "done", switched off "2026-12-09T20:00:00Z", with pull request #12
    When the access page is drawn
    Then the page has no "Put bob@example.org back"

  Scenario: A put back done shows the pull request that adds them back
    Given the access config gives anna@example.org the sets "data, docs" and bob@example.org the set "data"
    And bob@example.org was put back, with pull request #15
    When the access page is drawn
    Then the page shows "bob@example.org: put back 2026-12-09T20:06:00Z"
    And the page shows "#15 adds them back to config"

  Scenario: A put back done with no pull request says why
    Given the access config gives anna@example.org the sets "data, docs" and bob@example.org the set "data"
    And bob@example.org was put back, its pull request refused: "they are still in config"
    When the access page is drawn
    Then the page shows "No pull request: they are still in config."

  Scenario: A put back that did not finish is red
    Given the access config gives anna@example.org the sets "data, docs" and bob@example.org the set "data"
    And putting bob@example.org back ended "failed", saying "not ready: auth.access:team failed"
    When the access page is drawn
    Then the page shows "Putting bob@example.org back did not finish (failed: not ready: auth.access:team failed"

  Scenario: A put back still running says the account is still off
    Given the access config gives anna@example.org the sets "data, docs" and bob@example.org the set "data"
    And putting bob@example.org back still runs
    When the access page is drawn
    Then the page shows "the account stays switched off until this ends"

  Scenario: A controller sends an invitation again
    Given the access config gives anna@example.org the sets "data, docs" and bob@example.org the set "data"
    And I may remove people
    When the access page is drawn
    And I choose "bob@example.org" as "Invited person" and press "Send the invitation again"
    Then the engine was asked to send "bob@example.org" the invitation again
    And the page shows "Sending the invitation again to bob@example.org: follow its run"

  Scenario: The last resend shows how it ended
    Given the access config gives anna@example.org the sets "data, docs" and bob@example.org the set "data"
    And I may remove people
    And anna@example.org's invitation was last sent again by a run that ended "done"
    When the access page is drawn
    Then the page shows "that ended done"

  Scenario: A resend still running says so
    Given the access config gives anna@example.org the sets "data, docs" and bob@example.org the set "data"
    And I may remove people
    And anna@example.org's invitation is being sent again
    When the access page is drawn
    Then the page shows "that is still running"

  Scenario: A refused resend shows why
    Given the access config gives anna@example.org the sets "data, docs" and bob@example.org the set "data"
    And I may remove people
    And the engine refuses removals, saying "anna@example.org's account is switched off: put them back first"
    When the access page is drawn
    And I choose "anna@example.org" as "Invited person" and press "Send the invitation again"
    Then the page shows "put them back first"
