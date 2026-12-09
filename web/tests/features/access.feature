Feature: The access page
  /access drawn in jsdom from what the engine embeds: who is in which permission set as the
  access config gives them, the controllers, and the access converger's last check. It only
  shows: nothing on it can be pressed to change access.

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
