Feature: The console asks for the person signed in to it
  The console (console.sustenaut.eu) shows what the engine does without a sign-in of its own
  there: its server passes on the person's team-realm token to the paths under /console/, which
  oauth2-proxy lets through unsigned. On those paths the token alone says who asks.

  Scenario: A person with the role convergence sees at the console what runs
    When the console asks for /console/operations as a person in the group "convergence"
    Then the answer is 200
    And the answer is the JSON:
      """
      {"format": "operations/1", "operations": []}
      """

  Scenario: The console asks again and nothing has changed
    When the console asks twice for /console/operations as a person in the group "convergence"
    Then the answer is 304

  Scenario Outline: A request without a token that counts is refused, whatever the proxy's headers say: <what>
    When the console asks for <path> with <what>, and X-Forwarded headers naming a person with the role convergence
    Then the answer is <status>
    And the answer is the JSON:
      """
      {"refused": "<refused>"}
      """

    Examples:
      | path                | what                                          | status | refused           |
      | /console/operations | no token                                      | 401    | no-token          |
      | /console/operations | a token of a person in no group               | 403    | needs-convergence |
      | /console/operations | a person's token from the CLI                 | 401    | wrong-client      |
      | /console/operations | a GitHub run's token                          | 401    | unknown-key       |
      | /console/elsewhere  | no token                                      | 401    | no-token          |

  Scenario: The console's token counts nowhere else
    When a person's token from the console asks for a gate
    Then the answer is 401
    And the answer is the JSON:
      """
      {"refused": "wrong-client"}
      """

  Scenario Outline: An engine that knows no console refuses it: <engine>
    Given an engine with <engine>
    When the console asks for /console/operations as a person in the group "convergence"
    Then the answer is 503
    And the answer is the JSON:
      """
      {"refused": "no-callers"}
      """

    Examples:
      | engine                     |
      | no callers                 |
      | callers but not the console |

  Scenario: The realm's keys are fetched once for the console's tokens and the CLI's
    When a person's token from the console asks for a gate
    And the console asks for /console/operations as a person in the group "convergence"
    Then the answer is 200
    And the team realm's keys were fetched 1 time

  Scenario: Every shared token gets the answer its file says
    When the console's token check reads each token of tests/vectors/team-tokens.json
    Then each gets the answer written beside it

  Scenario: Every path that takes a bearer token is let through by the proxy, and no other is
    # Without its skip-auth line, oauth2-proxy answers a bearer route 401 or a redirect, with
    # no `refused` of the engine's: the first release wave's POST /waves did (engine#118).
    When I compare the engine's routes with k8s/oauth2-proxy.yaml's skip-auth lines
    Then each route that takes a bearer token has its line
    And each line but /healthz's and /busy's is for such a route
