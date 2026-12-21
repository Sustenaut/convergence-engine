Feature: Confirming access changes
  On /access, a controller or a person holding the permission access-proposer confirms a
  change to release-state's access block: the engine checks it as the converger would, then
  opens a pull request with a token minted for that change alone, and takes it from there
  (changes.feature). Every team member may see the page; every other page stays for the role
  convergence.

  Background:
    Given release-state's access block names the controller "owner@example.eu", anna@example.org in "data" and the set "docs" described "Reviewers of docs"
    And the repositories declare data, docs and access-proposer on sustenaut.eu
    And requests come from "https://convergence.example"

  Scenario: A controller puts a person in a set, as a pull request naming them and what it grants
    Given I am a controller
    When I propose:
      """
      {"change": "join", "address": "anna@example.org", "set": "docs"}
      """
    Then the answer is 201
    And the answer includes "access/join-0a1b2c3d"
    And the pull request is titled "access: put anna@example.org in docs"
    And the pull request's body includes "Proposed on the access page by owner@example.eu"
    And the pull request's body includes "- put anna@example.org in the set docs"
    And the commit's state.json gives anna@example.org the sets "data, docs"
    And the commit's state.json still names the controller "owner@example.eu"
    And the proposal's token was minted for release-state alone
    And the branch of the closed proposal access/leave-ffff0000 was deleted

  Scenario: A person with access-proposer adds a new person
    Given I hold the permission access-proposer
    When I propose:
      """
      {"change": "add-person", "address": "Bob@Example.org", "sets": ["data"]}
      """
    Then the answer is 201
    And the pull request is titled "access: add bob@example.org in data"
    And the commit's state.json gives bob@example.org the sets "data"

  Scenario Outline: The other changes
    Given I am a controller
    When I propose:
      """
      <change>
      """
    Then the answer is 201
    And the pull request is titled "<title>"

    Examples:
      | change                                                                        | title                                  |
      | {"change": "leave", "address": "anna@example.org", "set": "data"}             | access: take anna@example.org out of data |
      | {"change": "describe", "set": "docs", "description": "Sign off the docs"}    | access: describe docs                  |
      | {"change": "describe", "set": "data", "description": "The datasets"}         | access: describe data                  |
      | {"change": "grant", "set": "docs", "permission": "sustenaut.eu/data"}        | access: put sustenaut.eu/data in docs  |
      | {"change": "grant", "set": "data", "permission": "sustenaut.eu/docs"}        | access: put sustenaut.eu/docs in data  |

  Scenario Outline: A change that is wrong is refused before GitHub hears of it
    Given I am a controller
    When I propose:
      """
      <change>
      """
    Then the answer is <status>
    And the answer includes "<said>"
    And no pull request was opened

    Examples:
      | change                                                                      | status | said                                                |
      | {"change": "join", "address": "anna@example.org", "set": "data"}            | 409    | anna@example.org is already in data                 |
      | {"change": "leave", "address": "anna@example.org", "set": "docs"}           | 409    | anna@example.org is not in docs                     |
      | {"change": "join", "address": "carl@example.org", "set": "data"}            | 409    | add them as a new person                            |
      | {"change": "add-person", "address": "anna@example.org", "sets": ["docs"]}   | 409    | anna@example.org is already in the access config    |
      | {"change": "add-person", "address": "owner@example.eu", "sets": ["docs"]}   | 409    | controllers are changed by hand                     |
      | {"change": "add-person", "address": "dora@example.org", "sets": []}         | 400    | a new person needs at least one set                 |
      | {"change": "join", "address": "anna@example.org"}                           | 400    | a set is needed                                     |
      | {"change": "describe", "set": "docs", "description": "Reviewers of docs"}   | 409    | docs already has that description                   |
      | {"change": "grant", "set": "data", "permission": "sustenaut.eu/data"}       | 409    | makes no difference                                 |
      | {"change": "grant", "set": "docs", "permission": "sustenaut.eu/docs"}       | 409    | docs already holds sustenaut.eu/docs                |
      | {"change": "controllers"}                                                   | 400    | a proposal is                                       |
      | {"change": "remove"}                                                        | 400    | a change is                                         |
      | {"change": "remove", "address": "anna@example.org"}                         | 400    | a change is                                         |
      | {"change": "join", "address": "anna@example.org", "set": "Not A Set"}       | 409    | the access config would not be sound                |
      | {"change": "join", "address": "anna@example.org", "set": "ghosts"}          | 409    | a set no permission reaches                         |
      | {"change": "grant", "set": "docs", "permission": "sustenaut.eu/nothing"}    | 409    | which no need declares                              |

  Scenario: A person's Save carries every change for them in one pull request
    Given I am a controller
    When I confirm:
      """
      {"kind": "person", "subject": "anna@example.org", "asked": [
        {"change": "join", "address": "anna@example.org", "set": "docs"},
        {"change": "leave", "address": "anna@example.org", "set": "data"}]}
      """
    Then the answer is 201
    And the answer includes "access/save-0a1b2c3d"
    And the pull request is titled "access: 2 changes for anna@example.org"
    And the commit's state.json gives anna@example.org the sets "docs"
    And the change in flight expects "put anna@example.org in the set docs" and "take anna@example.org out of the set data"

  Scenario Outline: A change the page may not ask for is refused
    Given I am a controller
    When I confirm:
      """
      <body>
      """
    Then the answer is 400
    And the answer includes "<said>"
    And no pull request was opened

    Examples:
      | body                                                                                                        | said                                   |
      | {"kind": "remove", "subject": "anna@example.org", "asked": [{"change": "remove", "address": "anna@example.org"}]} | a change is {kind: person\|invite\|set |
      | {"kind": "person", "subject": "anna@example.org", "asked": "join"}                                           | a change is                            |
      | {"kind": "person", "subject": "anna@example.org", "asked": []}                                               | nothing to change                      |
      | {"kind": "person", "subject": "anna@example.org", "asked": [{"change": "join", "address": "bob@example.org", "set": "docs"}]} | a person change is join or leave of anna@example.org alone |
      | {"kind": "set", "subject": "docs", "asked": [{"change": "join", "address": "anna@example.org", "set": "docs"}]} | a set change is describe or grant of docs alone |

  Scenario: A second change while one is in flight is refused, naming who holds it
    Given I am a controller
    And a change for anna@example.org is in flight
    When I confirm:
      """
      {"kind": "set", "subject": "docs", "asked": [{"change": "describe", "set": "docs", "description": "Sign off"}]}
      """
    Then the answer is 409
    And the answer includes "owner@example.eu's change is in flight since"
    And the answer includes "pull/12"

  Scenario: A change while auth is frozen is refused, saying until when
    Given I am a controller
    And a freeze holds the change lock until "2026-12-10T21:30:00Z"
    When I confirm:
      """
      {"kind": "set", "subject": "docs", "asked": [{"change": "describe", "set": "docs", "description": "Sign off"}]}
      """
    Then the answer is 409
    And the answer includes "auth is being updated: access changes are paused until 21:30 UTC"
    And the answer includes "\"frozen\""

  Scenario: The journal refusing a change closes its pull request again
    Given I am a controller
    And storage refuses the next write
    When I propose:
      """
      {"change": "join", "address": "anna@example.org", "set": "docs"}
      """
    Then the answer is 503
    And the answer includes "the pull request was closed"
    And the pull request #12 was closed and its branch deleted

  Scenario: An engine that removes nobody refuses Remove person
    Given I am a controller
    When I remove "anna@example.org"
    Then the answer is 403
    And the answer includes "This engine acts on nobody"

  Scenario: A page read before state.json changed is stale
    Given I am a controller
    When I propose, with the blob "0000000000000000000000000000000000000000":
      """
      {"change": "join", "address": "anna@example.org", "set": "docs"}
      """
    Then the answer is 409
    And the answer includes "stale"
    And no pull request was opened

  Scenario: GitHub's state.json moved on since the engine's clone
    Given I am a controller
    And GitHub's state.json differs from the clone
    When I propose:
      """
      {"change": "join", "address": "anna@example.org", "set": "docs"}
      """
    Then the answer is 409
    And the answer includes "stale: state.json changed on GitHub"

  Scenario: GitHub refuses the pull request
    Given I am a controller
    And GitHub refuses to open pull requests
    When I propose:
      """
      {"change": "join", "address": "anna@example.org", "set": "docs"}
      """
    Then the answer is 502
    And the answer includes "GitHub refused the proposal"

  Scenario: A proposal that changes nothing on GitHub says so
    Given I am a controller
    And GitHub finds the same tree
    When I propose:
      """
      {"change": "join", "address": "anna@example.org", "set": "docs"}
      """
    Then the answer is 409
    And the answer includes "nothing proposed: nothing to change"

  Scenario: What the needs declare cannot be read, so nothing is proposed
    Given I am a controller
    And GitHub shows no Sustenaut/data
    When I propose:
      """
      {"change": "join", "address": "anna@example.org", "set": "docs"}
      """
    Then the answer is 409
    And the answer includes "GitHub shows no Sustenaut/data"

  Scenario: While a freeze holds the lock, the team and person pages say until when
    Given I am a controller
    And a freeze holds the change lock until "2026-12-10T21:30:00Z"
    When I GET "/access"
    Then the answer includes "\"frozen\": {\"what\": \"auth\", \"until\": \"2026-12-10T21:30:00Z\""
    When I GET "/access/anna[at]example[dot]org"
    Then the answer includes "auth is being updated: access changes are paused until 21:30 UTC"

  Scenario: A repository's pubrules.json that GitHub will not give is said
    Given I am a controller
    And GitHub fails to give Sustenaut/data's pubrules.json
    When I GET "/access"
    Then the answer includes "what the needs declare could not be read"

  Scenario: Closed proposals whose branches cannot be listed or deleted are left for the next one
    Given I am a controller
    And GitHub refuses to delete branches
    When I propose:
      """
      {"change": "join", "address": "anna@example.org", "set": "docs"}
      """
    Then the answer is 201

  Scenario: Closed proposals that cannot be listed are left for the next one
    Given I am a controller
    And GitHub refuses to list closed pull requests
    When I propose:
      """
      {"change": "join", "address": "anna@example.org", "set": "docs"}
      """
    Then the answer is 201

  Scenario: A member without the right may look, not propose
    Given I am a team member with the role convergence
    When I propose:
      """
      {"change": "join", "address": "anna@example.org", "set": "docs"}
      """
    Then the answer is 403
    And the answer includes "Proposing needs the controller role or the permission access-proposer"

  Scenario: A proposal from another site is refused
    Given I am a controller
    And requests come from "https://elsewhere.example"
    When I propose:
      """
      {"change": "join", "address": "anna@example.org", "set": "docs"}
      """
    Then the answer is 403

  Scenario: Before any walk shows the access converger, nothing is proposed
    Given I am a controller
    And no walk has shown the access converger
    When I propose:
      """
      {"change": "join", "address": "anna@example.org", "set": "docs"}
      """
    Then the answer is 503

  Scenario: A state.json the engine cannot read proposes nothing
    Given I am a controller
    And the clone has no state.json
    When I POST to "/access/changes" with:
      """
      {"kind": "person", "subject": "anna@example.org", "asked": [{"change": "join", "address": "anna@example.org", "set": "docs"}], "blob": "x"}
      """
    Then the answer is 503

  Scenario: An engine that opens no pull requests takes no change
    Given I am a controller
    And the engine takes no changes
    When I propose:
      """
      {"change": "join", "address": "anna@example.org", "set": "docs"}
      """
    Then the answer is 503

  Scenario: An engine that takes no changes knows none
    Given the engine takes no changes
    When I GET "/access/changes/ch1"
    Then the answer is 404

  Scenario: A new pod with nothing journaled has nothing in flight
    When the engine starts again
    Then no change is in flight

  Scenario: The page's data: every set the converger holds, what each holds, and who may propose
    Given I am a controller
    And requests carry the header "Accept" set to "application/json"
    When I GET "/access"
    Then the answer is 200
    And the data's "sets" is "["access-proposer", "data", "docs"]"
    And the data's "holds.docs" is "["docs"]"
    And the data's "viewer.may_propose" is "True"
    And the data's "permissions" includes "sustenaut.eu/access-proposer"
    And the data's "blob" is the clone's state.json blob
    And the data's "commit" is "c0ffee0000000000000000000000000000000000"
    And the data's "holder" is "None"

  Scenario: A member without the right is told why
    Given I am a team member with the role convergence
    And requests carry the header "Accept" set to "application/json"
    When I GET "/access"
    Then the data's "viewer.why" is "Proposing needs the controller role or the permission access-proposer"

  Scenario: The page reads GitHub once a round
    Given I am a controller
    And requests carry the header "Accept" set to "application/json"
    When I GET "/access" twice
    Then GitHub was asked for Sustenaut/data's pubrules.json once

  Scenario: A team member without the role convergence sees /access and nothing else
    Given I am a team member without the role convergence
    When I GET "/access"
    Then the answer is 200
    And I GET "/" and am refused with "is open to every team member"

  Scenario: An engine without proposals says so
    Given the engine opens no pull requests
    And I am a controller
    And requests carry the header "Accept" set to "application/json"
    When I GET "/access"
    Then the data's "viewer.why" is "This engine opens no pull requests"

  Scenario: Someone not signed in is told to sign in
    Given requests carry the header "Accept" set to "application/json"
    When I GET "/access"
    Then the data's "viewer.why" is "Sign in to propose changes"

  Scenario Outline: Without the auth.access need's client, the columns are the block's own sets
    Given I am a controller
    And release-state's pubrules.json <how>
    And requests carry the header "Accept" set to "application/json"
    When I GET "/access"
    Then the data's "sets" is "["data", "docs"]"
    And the data's "permissions" is "[]"

    Examples:
      | how                         |
      | names no auth.access need   |
      | is not JSON                 |
