Feature: The Team tab and a person's page
  /access/people gives the Team tab one page of people, filtered by the name part of their
  address, their domain, and the sets they are in. /access/SLUG is one person's access, SLUG
  their address with @ as [at] and . as [dot]; /access/SLUG/log every change of it.

  Background:
    Given release-state's access block names the controller "owner@example.eu", anna@example.org in "data" and the set "docs" described "Reviewers of docs"
    And the access block also names bob@example.org in "data, docs" and carl@other.example in "docs"
    And the repositories declare data, docs and access-proposer on sustenaut.eu
    And requests carry the header "Accept" set to "application/json"
    And requests come from "https://convergence.example"

  Rule: The Team tab

    Scenario: Everyone, controllers first, with the filters' choices
      When I GET "/access/people"
      Then the answer is 200
      And the data's "total" is "4"
      And the data's "domains" is "["example.eu", "example.org", "other.example"]"
      And the data's "people.0.controller" is "True"
      And the data's "people.0.slug" is "owner[at]example[dot]eu"
      And the data's "people.1.slug" is "anna[at]example[dot]org"
      And the data's "people.3.controller" is "False"
      And the data's "holds.docs" is "["docs"]"

    Scenario Outline: Filtered by <by>
      When I GET "/access/people?<query>"
      Then the data's "total" is "<total>"

      Examples:
        | by                     | query                   | total |
        | the name part          | name=AN                 | 1     |
        | a part of the domain's | name=example            | 0     |
        | the domain             | domain=example.org      | 2     |
        | one set                | set=docs                | 2     |
        | every set given        | set=docs&set=data       | 1     |

    Scenario: 25 to a page
      Given the access block also names 30 people in "data"
      When I GET "/access/people?page=2"
      Then the data's "page" is "2"
      And the data's "pages" is "2"
      And the data's "people" has 9 items

    Scenario: A page past the last shows the last
      When I GET "/access/people?page=9"
      Then the data's "page" is "1"

    Scenario: Before any walk, the Team tab says why it is empty
      Given no walk has shown the access converger
      When I GET "/access/people"
      Then the answer is 503

  Rule: A person's page

    Scenario: A person's sets, and the ones they could join
      Given I am a controller
      When I GET "/access/bob[at]example[dot]org"
      Then the answer is 200
      And the data's "address" is "bob@example.org"
      And the data's "sets" is "["data", "docs"]"
      And the data's "available" is "["access-proposer"]"
      And the data's "viewer.may_propose" is "True"
      And the data's "holder" is "None"

    Scenario: The slug may come with its brackets escaped, in any case
      When I GET "/access/Bob%5Bat%5DExample%5Bdot%5Dorg"
      Then the data's "address" is "bob@example.org"

    Scenario: A controller's page says so
      When I GET "/access/owner[at]example[dot]eu"
      Then the data's "controller" is "True"

    Scenario Outline: Nobody by that address
      When I GET "/access/<segment>"
      Then the answer is 404

      Examples:
        | segment                     |
        | dora[at]example[dot]org     |
        | not-a-slug                  |

    Scenario: The page itself, for the bundle to draw
      Given requests carry the header "Accept" set to "text/html"
      When I GET "/access/anna[at]example[dot]org"
      Then the answer is 200
      And the answer includes "access-person"

    Scenario: The slug, both ways, as @sustenaut/ui makes it
      Given the slug vectors @sustenaut/ui ships
      When each vector is read through slug_of and email_of
      Then each address gives its slug, each form reads back, and no other entry names an address

  Rule: A person's Log

    Scenario: The commits that changed their entry, the changes confirmed here, and their runs
      Given state.json's history put anna@example.org in "data" at c1 and in "data, docs" at c2, with a Fulfil after c1
      And owner@example.eu confirmed putting anna@example.org in docs
      And anna@example.org had a Resend invitation run
      When I GET "/access/anna[at]example[dot]org/log"
      Then the answer is 200
      And the log's entries are "change, commit, run, commit"
      And the log's commit c1 was applied by the Fulfil req1

    Scenario: A commit a change merged is shown with the change alone
      Given state.json's history put anna@example.org in "data" at c1 and in "data, docs" at merge1, with a Fulfil after c1
      And owner@example.eu confirmed putting anna@example.org in docs
      And GitHub shows the pull request clean
      And the engine takes a step
      When I GET "/access/anna[at]example[dot]org/log"
      Then the log's entries are "change, commit"

    Scenario: A history GitHub will not give is said
      Given GitHub fails to give state.json's history
      When I GET "/access/anna[at]example[dot]org/log"
      Then the log's entries are "problem"

    Scenario: A controller's log, read twice, reads each commit's block once
      Given state.json's history put anna@example.org in "data" at c1 and in "data, docs" at c2, with a Fulfil after c1
      When I GET "/access/owner[at]example[dot]eu/log" twice
      Then the answer is 200
      And GitHub was asked for state.json at c2 once

    Scenario: Nobody's log
      When I GET "/access/dora[at]example[dot]org/log"
      Then the answer is 404
