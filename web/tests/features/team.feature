Feature: The Team access page
  /access drawn in jsdom from what the engine embeds. The Team tab (the default) shows who is in
  which permission set as dots, one page of 25 at a time, filtered by the engine; the filters and
  the tab live in the URL's query. Controllers have every set without being in it: their rows show
  rings, not dots. The State tab shows the converger's last check and the change in flight, linked
  to the commit, the walk and the runs. The Danger zone (marked with the warning icon) is a
  controller's or an access-proposer's: invite a person, make a set or edit a set, one tab each,
  Invite first; its confirm dialog is the approval.

  Background:
    Given the team holds anna@example.org in data and bob@example.org in data and docs

  Scenario: The Team tab, with a breadcrumb, each person a row of dots linking to their page
    When the Team access page is drawn
    Then the breadcrumb reads "Convergence › Team access"
    And the tab "Team" is open
    And the engine was asked "people "
    And the row "bob@example.org" links to "/access/bob[at]example[dot]org" and has dots in "data, docs"
    And the row "owner@example.eu" links to "/access/owner[at]example[dot]eu" and has dots in ""
    And the row "owner@example.eu" has rings in "access-proposer, data, docs"
    And the row "bob@example.org" has rings in ""
    And the page shows "controller"
    And the page shows "3 people"

  Scenario: The filters are one row a test can select, every control the shared height
    When the Team access page is drawn
    Then the filter row "team-filters" is the search "Filter people"
    And the filter row's name field, domain list and Sets button are each the shared control height

  Scenario: Filters ask the engine again and are kept in the URL
    When the Team access page is drawn
    And I type "bo" as "Name"
    And I choose "example.org" as "Domain"
    And I tick "docs"
    Then the engine was asked "people name=bo&domain=example.org&set=docs"
    And the URL is "/access?name=bo&domain=example.org&set=docs"

  Scenario: The URL's query is where the page starts, and Next moves to the next page
    Given the URL's query is "domain=example.org"
    When the Team access page is drawn
    Then the engine was asked "people domain=example.org"
    When I press "Next"
    Then the URL is "/access?domain=example.org&page=2"

  Scenario: Without edit rights the Danger zone is disabled, saying why
    When the Team access page is drawn
    Then the tab "Danger zone" is disabled, saying "Changing access needs the access-proposer permission"

  Scenario: The State tab shows the converger's last check
    When the Team access page is drawn
    And I open the tab "State"
    Then the page shows "the realm team holds the access config"
    And the page shows "No change is in flight"
    And the URL is "/access?tab=state"

  Scenario: The State tab links the commit, the walk that checked it and each removal's run
    Given bob@example.org was removed by the run "/runs/r0"
    When the Team access page is drawn
    And I open the tab "State"
    Then the link "c0ffee000000" goes to "https://github.com/Sustenaut/release-state/commit/c0ffee0000000000000000000000000000000000"
    And the link "Runs of Sustenaut/release-state" goes to "/services/Sustenaut/release-state"
    And the link "removed (done)" goes to "/runs/r0"

  Scenario: The Danger zone tab carries the warning icon and opens on Invite, saying what each tab does
    Given I am a controller
    When the Team access page is drawn
    Then the tab "Danger zone" shows the warning icon
    When I open the tab "Danger zone"
    Then the tab "Invite a person" is open
    And the page shows "Give someone an account and put them in sets."
    And the help for "Email address" says "Where the invitation goes, and the name they sign in with. Kept in lower case."
    When I open the tab "New set"
    Then the URL is "/access?tab=danger&action=new-set"
    And the page shows "Make a permission set"
    And the help for "Name" says "Short, lower case, with dashes, like docs-reviewers. It cannot be renamed later."
    When I open the tab "Team"
    Then the URL is "/access"

  Scenario: A link to a Danger zone tab, opened without edit rights, shows Team and drops it from the URL
    Given the URL's query is "tab=danger&action=new-set&name=bo"
    When the Team access page is drawn
    Then the tab "Team" is open
    And the URL is "/access?name=bo"

  Scenario: A link to a Danger zone tab opens it
    Given I am a controller
    And the URL's query is "tab=danger&action=edit-set"
    When the Team access page is drawn
    Then the tab "Edit a set" is open
    And the page shows "Everyone in the set gets the new permission."

  Scenario: A problem is shown in place of the tabs
    Given the engine could not read the access config: "state.json has no access block"
    When the Team access page is drawn
    Then the page shows "state.json has no access block"

  Scenario: A controller invites a person: the dialog's confirmation starts the change, then State follows it
    Given I am a controller
    And the engine then reports the change "merged", then "applied"
    When the Team access page is drawn
    And I open the tab "Danger zone"
    And I type "Dora@Example.org" as "Email address"
    And I tick "docs"
    And I press "Invite"
    Then the page shows "dora@example.org gets an account and an invitation, in docs."
    And the engine was not asked to change anything
    When I confirm
    Then the engine was asked 'change {"kind":"invite","subject":"dora@example.org","asked":[{"change":"add-person","address":"dora@example.org","sets":["docs"]}],"blob":"b10b"}'
    And the tab "State" is open
    And the page shows "Applied"
    And the spinner is gone

  Scenario: A controller makes a set
    Given I am a controller
    When the Team access page is drawn
    And I open the tab "Danger zone"
    And I open the tab "New set"
    And I type "ops" as "Name"
    And I type "Runs things" as "What it is for"
    And I choose "sustenaut.eu/data-write" as "Its first permission"
    And I press "Make the set"
    And I confirm
    Then the engine was asked 'change {"kind":"set","subject":"ops","asked":[{"change":"describe","set":"ops","description":"Runs things"},{"change":"grant","set":"ops","permission":"sustenaut.eu/data-write"}],"blob":"b10b"}'

  Scenario: A controller edits a set: only the permissions it lacks are offered
    Given I am a controller
    When the Team access page is drawn
    And I open the tab "Danger zone"
    And I open the tab "Edit a set"
    Then the URL is "/access?tab=danger&action=edit-set"
    When I choose "docs" as "Set"
    And I choose "sustenaut.eu/data-write" as "Add a permission"
    And I press "Change the set"
    Then the page shows "It holds sustenaut.eu/data-write too."
    When I confirm
    Then the engine was asked 'change {"kind":"set","subject":"docs","asked":[{"change":"grant","set":"docs","permission":"sustenaut.eu/data-write"}],"blob":"b10b"}'

  Scenario: A change refused is shown as the engine said it
    Given I am a controller
    And the engine refuses changes, saying "a change is in flight" and "owner@example.eu's, since 20:59"
    When the Team access page is drawn
    And I open the tab "Danger zone"
    And I open the tab "New set"
    And I type "ops" as "Name"
    And I type "Runs things" as "What it is for"
    And I press "Make the set"
    And I confirm
    Then the page shows "a change is in flight"
    And the page shows "owner@example.eu's, since 20:59"

  Scenario: While auth is frozen, the page says until when and the Danger zone waits
    Given I am a controller
    And auth is frozen until "2026-12-21T13:45:00Z"
    When the Team access page is drawn
    Then the page shows "auth is being updated: access changes are paused until 13:45 (your time)."
    When I open the tab "Danger zone"
    Then the button "Invite" is disabled

  Scenario: While a change is in flight, the Danger zone waits and State offers Request cancel
    Given I am a controller
    And a change by "anna@example.org" is in flight
    When the Team access page is drawn
    And I open the tab "Danger zone"
    Then the page shows "A change is in flight (anna@example.org's): wait for it to end."
    And the button "Invite" is disabled
    When I open the tab "New set"
    Then the button "Make the set" is disabled
    When I open the tab "State"
    Then a spinner shows the change in flight
    When I press "Request cancel"
    Then the engine was asked "cancel c1"
