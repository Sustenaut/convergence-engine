Feature: The code graph, asked for by the console
  The console's Network area draws the cublet explorer's code level: the graph file and the kinds
  file that cubletgraph's nightly job writes into the private cubletgraph-data. The engine reads
  them from its own clone, so the console holds no GitHub token. The code level names no instance,
  host or secret, so the whole team may look, as on /access.

  Scenario: Everyone on the team may look, and the files come as written, with their commit
    Given cubletgraph-data holds a graph file with 2 nodes at the commit "abc123"
    And the console asks for anna@example.org, holding no role
    When I GET "/console/network/code"
    Then the answer is 200
    And the data's "graph.layer" is "code"
    And the data's "graph.nodes.1.id" is "code:package/beta"
    And the data's "kinds.layer" is "code"
    And the data's "commit" is "abc123"

  Scenario: Asked again with the commit it has, the console is told nothing changed
    Given cubletgraph-data holds a graph file with 2 nodes at the commit "abc123"
    And the console asks for anna@example.org, holding no role
    When I GET "/console/network/code" twice, the second time with the commit it answered
    Then the answer is 304

  Scenario: Before the nightly job has written the files, the answer says so
    Given cubletgraph-data holds no graph files
    And the console asks for anna@example.org, holding no role
    When I GET "/console/network/code"
    Then the answer is 503
    And the data's "problem" is "Sustenaut/cubletgraph-data has no graph files yet: its nightly job has not written them"

  Scenario: A clone that fails says which repository, and nothing of the token
    Given cubletgraph-data can't be cloned
    And the console asks for anna@example.org, holding no role
    When I GET "/console/network/code"
    Then the answer is 503
    And the data's "problem" is "Sustenaut/cubletgraph-data could not be read"

  Scenario Outline: Graph files that aren't JSON objects are not passed on: <text>
    Given cubletgraph-data holds a graph file with 2 nodes at the commit "abc123"
    And its graph file says <text>
    And the console asks for anna@example.org, holding no role
    When I GET "/console/network/code"
    Then the answer is 503
    And the data's "problem" is "<problem>"

    Examples:
      | text      | problem                                                 |
      | not json  | Sustenaut/cubletgraph-data's graph files are not JSON   |
      | []        | Sustenaut/cubletgraph-data's graph files are not JSON objects |

  Scenario: The files are read once a minute, however many people ask
    Given cubletgraph-data holds a graph file with 2 nodes at the commit "abc123"
    And the console asks for anna@example.org, holding no role
    When I GET "/console/network/code" twice
    Then cubletgraph-data was cloned or fetched 1 time

  Scenario: Other paths under network stay behind the role convergence
    Given the console asks for anna@example.org, holding no role
    When I GET "/console/network/infra"
    Then the answer is 403

  Scenario: Without a token there is nothing to see
    Given I am a controller
    When I GET "/console/network/code"
    Then the answer is 401
