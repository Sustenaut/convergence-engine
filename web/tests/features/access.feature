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
