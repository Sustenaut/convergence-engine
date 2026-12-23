Feature: Access, asked for by the console
  The console shows the team's access inside its own window. Its server asks for what /access
  gives, under /console/access, with the signed-in person's token. As on /access, the whole team
  may look. The token never says "controller": one is who the access config names, while the
  realm still gives them every role.

  Background:
    Given release-state's access block names the controller "owner@example.eu", anna@example.org in "data" and the set "docs" described "Reviewers of docs"
    And the repositories declare data, docs and access-proposer on sustenaut.eu

  Scenario: Everyone on the team may look, as data
    Given the console asks for anna@example.org, holding no role
    When I GET "/console/access"
    Then the answer is 200
    And the data's "viewer.address" is "anna@example.org"
    And the data's "viewer.may_propose" is "False"
    When I GET "/console/access/people?name=anna"
    Then the data's "people.0.address" is "anna@example.org"
    When I GET "/console/access/anna[at]example[dot]org"
    Then the data's "sets.0" is "data"
    When I GET "/console/access/anna[at]example[dot]org/log"
    Then the answer is 200

  Scenario Outline: Who may propose, and who is a controller: <email>, holding <roles>
    Given the console asks for <email>, holding <roles>
    When I GET "/console/access"
    Then the data's "viewer.may_propose" is "<propose>"

    Examples:
      | email            | roles                        | propose |
      | Owner@example.eu | access-proposer, convergence | True    |
      | anna@example.org | access-proposer              | True    |
      | anna@example.org | convergence                  | False   |
      | owner@example.eu | convergence                  | False   |

  Scenario: A change confirmed at the console opens its pull request in the person's name
    Given the console asks for anna@example.org, holding access-proposer
    When I POST to "/console/access/changes" with the change:
      """
      {"change": "join", "address": "anna@example.org", "set": "docs"}
      """
    Then the answer is 201
    And the pull request's body includes "Proposed on the access page by anna@example.org"
    When I GET "/console/access/changes/ch1"
    Then the data's "by" is "anna@example.org"
    When I send "POST" to "/console/access/changes/ch1/cancel"
    Then the answer is 202

  Scenario: Someone who may not propose is refused, whatever the headers say
    Given the console asks for anna@example.org, holding data
    When I POST to "/console/access/changes" with the change:
      """
      {"change": "join", "address": "anna@example.org", "set": "docs"}
      """
    Then the answer is 403

  Scenario: Without a token there is nothing to see
    Given I am a controller
    When I GET "/console/access"
    Then the answer is 401

  Scenario: While no walk has shown the access config, it names no controller
    Given no walk has shown the access converger
    And the console asks for owner@example.eu, holding access-proposer, convergence
    When I GET "/console/access"
    Then the answer is 200
    And the data's "problem" is "no walk has shown an auth.access need yet: the page fills in after the next round"
