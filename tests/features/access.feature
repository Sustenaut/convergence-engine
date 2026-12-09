Feature: Proposing access changes
  On /access, a controller or a person holding the permission access-proposer proposes a
  change to release-state's access block: the engine checks it as the converger would, then
  opens a pull request with a token minted for that proposal alone. Every team member may see
  the page; every other page stays for the role convergence.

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
      | {"change": "remove"}                                                        | 400    | a person is needed                                  |
      | {"change": "remove", "address": "anna@example.org"}                         | 409    | anna@example.org's account is not switched off      |
      | {"change": "join", "address": "anna@example.org", "set": "Not A Set"}       | 409    | the access config would not be sound                |
      | {"change": "join", "address": "anna@example.org", "set": "ghosts"}          | 409    | a set no permission reaches                         |
      | {"change": "grant", "set": "docs", "permission": "sustenaut.eu/nothing"}    | 409    | which no need declares                              |

  Scenario: A switched-off account is proposed out of config
    Given I am a controller
    And the converger's last check found anna@example.org switched off
    When I propose:
      """
      {"change": "remove", "address": "anna@example.org"}
      """
    Then the answer is 201
    And the pull request is titled "access: remove anna@example.org"
    And the pull request's body includes "- take anna@example.org out of the set data"
    And the commit's state.json names no anna@example.org

  Scenario: A removal already proposed is answered with its pull request, and nothing more is opened
    Given I am a controller
    And the converger's last check found anna@example.org switched off
    And release-state has the open proposal #9 removing anna@example.org
    When I propose:
      """
      {"change": "remove", "address": "anna@example.org"}
      """
    Then the answer is 200
    And the answer includes "pull/9"
    And no pull request was opened

  Scenario: A switched-off account config no longer names is not proposed out of it
    Given I am a controller
    And the converger's last check found bob@example.org switched off
    When I propose:
      """
      {"change": "remove", "address": "bob@example.org"}
      """
    Then the answer is 409
    And the answer includes "bob@example.org is not in the access config"

  Scenario: An engine that removes nobody refuses Remove person
    Given I am a controller
    When I remove "anna@example.org"
    Then the answer is 403
    And the answer includes "This engine removes nobody"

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
    When I POST to "/access/proposals" with:
      """
      {"change": "join", "address": "anna@example.org", "set": "docs", "blob": "x"}
      """
    Then the answer is 503

  Scenario: The page's data: every set the converger holds, the open proposals, and who may propose
    Given I am a controller
    And release-state has the open proposal #7 putting anna@example.org in docs
    And release-state has an open pull request #8 from the branch "nightly/bump"
    And release-state has the open proposal #9 whose body carries no change
    And requests carry the header "Accept" set to "application/json"
    When I GET "/access"
    Then the answer is 200
    And the data's "sets" is "["access-proposer", "data", "docs"]"
    And the data's "pending" has 2 items
    And the data's "pending.0.change.set" is "docs"
    And the data's "pending.1.change" is "None"
    And the data's "viewer.may_propose" is "True"
    And the data's "permissions" includes "sustenaut.eu/access-proposer"
    And the data's "blob" is the clone's state.json blob
    And the data's "commit" is "c0ffee0000000000000000000000000000000000"

  Scenario: Open proposals that cannot be read are said
    Given I am a team member with the role convergence
    And GitHub refuses to list open pull requests
    And requests carry the header "Accept" set to "application/json"
    When I GET "/access"
    Then the data's "pending_problem" includes "the open proposals could not be read"
    And the data's "viewer.why" is "Proposing needs the controller role or the permission access-proposer"

  Scenario: The page reads GitHub once a round
    Given I am a controller
    And requests carry the header "Accept" set to "application/json"
    When I GET "/access" twice
    Then GitHub was asked for open pull requests once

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
