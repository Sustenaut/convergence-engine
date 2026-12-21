Feature: A person's access page
  /access/SLUG drawn in jsdom: their sets (Access, the default tab), every change of their
  access (Log, read when it opens) and a controller's Remove person, Resend invitation and Put
  back (Danger zone). Save opens a dialog listing the change; confirming it is the approval,
  and the Log tab opens on the change, followed until it ends.

  Background:
    Given the team holds anna@example.org in data and bob@example.org in data and docs

  Scenario: Their sets; without edit rights Save says why
    When the person's page is drawn
    Then the breadcrumb reads "Convergence › Team access › bob@example.org"
    And the page shows "Reviewers of docs"
    And the page shows "docs-review"
    And there is no button "Add access"
    And the button "Save" is disabled, saying "Changing access needs the access-proposer permission."

  Scenario: Save is on only once there is a whole change
    Given I am a controller
    When the person's page is drawn
    Then the button "Save" is disabled, saying "Add or take away a set first, and choose a set in each new row."
    When I press "Add access"
    Then the button "Save" is disabled, saying "Add or take away a set first, and choose a set in each new row."
    When I choose "access-proposer" as "Set to add"
    Then the button "Save" is enabled

  Scenario: Confirming the dialog starts the change; the Log follows it to its end
    Given I am a controller
    And the engine then reports the change "fulfilling", then "applied"
    When the person's page is drawn
    And I press "Take away data"
    And I press "Add access"
    And I choose "access-proposer" as "Set to add"
    And I press "Save"
    Then the dialog lists "Put them in access-proposer" and "Take them out of data"
    And the engine was not asked to change anything
    When I confirm
    Then the engine was asked 'change {"kind":"person","subject":"bob@example.org","asked":[{"change":"join","address":"bob@example.org","set":"access-proposer"},{"change":"leave","address":"bob@example.org","set":"data"}],"blob":"b10b"}'
    And the tab "Log" is open
    And the URL is "/access/bob[at]example[dot]org?tab=log"
    And the log was read 1 times

  Scenario: A change in flight on the Log, with its pull request and run, until it is applied
    Given I am a controller
    And a change by "owner@example.eu" is in flight
    And the engine then reports the change "fulfilling", then "applied"
    When the person's page is drawn
    Then the button "Save" is disabled, saying "A change is in flight (owner@example.eu's): wait for it to end."

  Scenario: The Log shows commits, runs and what could not be read
    Given the person's log holds a commit, a run and a problem
    When the person's page is drawn
    And I open the tab "Log"
    Then the engine was asked "log bob[at]example[dot]org"
    And the page shows "data → data, docs"
    And the link "access: put bob@example.org in docs" goes to "https://github.com/o/r/commit/abc123"
    And the link "a Fulfil" goes to "/runs/f0"
    And the link "Remove person" goes to "/runs/r0"
    And the page shows "GitHub would not give the history (403)"

  Scenario: A controller's page says controllers are changed by hand
    Given I am a controller
    And the person is a controller
    When the person's page is drawn
    Then the page shows "Controllers are changed by hand, not from this page."
    And there is no button "Add access"

  Scenario: Without edit rights the Danger zone is disabled
    When the person's page is drawn
    Then the tab "Danger zone" is disabled, saying "Removing, putting back and inviting again is a controller's."

  Scenario: While auth is frozen, Save waits and the Danger zone offers nothing
    Given I am a controller
    And auth is frozen until "2026-12-21T13:45:00Z"
    When the person's page is drawn
    Then the page shows "auth is being updated: access changes are paused until 13:45 (your time)."
    And the button "Save" is disabled, saying "auth is being updated: access changes are paused until 13:45 (your time)."
    When I open the tab "Danger zone"
    Then there is no button "Send the invitation again"
    And there is no button "Remove bob@example.org"

  Scenario: A controller removes the person, typing their address
    Given I am a controller
    When the person's page is drawn
    And I open the tab "Danger zone"
    And I open "Remove bob@example.org", type "bob@example.org" and press "Remove now"
    Then the engine was asked "remove bob@example.org"
    And the page shows "Removing bob@example.org: follow its run"

  Scenario: A controller sends the invitation again
    Given I am a controller
    When the person's page is drawn
    And I open the tab "Danger zone"
    And I press "Send the invitation again"
    Then the engine was asked "resend bob@example.org"

  Scenario: Within 30 days of a removal, a controller puts the person back
    Given I am a controller
    And the person was removed, the account deleted on "2027-01-08" unless put back
    When the person's page is drawn
    And I open the tab "Danger zone"
    Then the page shows "Keycloak deletes the account on 2027-01-08 unless it is put back."
    And there is no button "Send the invitation again"
    When I open "Put bob@example.org back", type "bob@example.org" and press "Put back now"
    Then the engine was asked "restore bob@example.org"

  Scenario: Past the deletion day, Put back is not offered
    Given I am a controller
    And the person was removed, the account deleted on "2026-12-01" unless put back
    When the person's page is drawn
    And I open the tab "Danger zone"
    Then the page does not show "Put bob@example.org back"
