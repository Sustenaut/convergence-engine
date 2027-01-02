Feature: The engine's deploy waits while a restart would break something
  A deploy replaces the engine's one pod, and what lives in its memory goes with it: on
  2026-12-25 a deploy dropped three wave releases that waited to merge. GET /busy says what is
  open, to anyone, and the deploy asks it once a minute before it replaces the pod.

  Scenario: An engine with nothing under way is not busy
    When I GET "/busy"
    Then the answer is 200
    And the answer is the JSON:
      """
      {"format": "busy/1", "busy": false, "open": []}
      """

  Scenario Outline: <what> <state> is <open>
    Given <what> that is "<state>"
    When I GET "/busy"
    Then the open work is "<open>"

    Examples: a release
      | what      | state     | open              |
      | a release | verifying | release verifying |
      | a release | verified  | release verified  |
      | a release | cutting   | release cutting   |
      | a release | merging   | release merging   |
      | a release | released  | nothing           |
      | a release | failed    | nothing           |

    Examples: a live run, or a request of its own
      | what      | state    | open         |
      | a run     | planning | run planning |
      | a run     | running  | run running  |
      | a run     | awaiting | nothing      |
      | a run     | done     | nothing      |
      | a request | planning | run planning |
      | a request | running  | run running  |
      | a request | awaiting | nothing      |
      | a gate    | approved | nothing      |

    Examples: a freeze or an admin window
      | what            | state           | open              |
      | a freeze        | freezing        | freeze freezing   |
      | a freeze        | unfreezing      | freeze unfreezing |
      | a freeze        | frozen          | nothing           |
      | an admin window | opening         | window opening    |
      | an admin window | closing         | window closing    |
      | an admin window | open            | nothing           |

    Examples: a live deploy
      | what          | state           | open                     |
      | a live deploy | waiting-staging | nothing                  |
      | a live deploy | dispatching     | live dispatching         |
      | a live deploy | deploying       | live deploying           |
      | a live deploy | rolling-back    | live rolling-back        |
      | a live deploy | live            | nothing                  |

  Scenario: A wave is open while one of its releases is
    Given an approved wave with a release "merging" and a release "released"
    When I GET "/busy"
    Then the open work is "wave approved, release merging"

  Scenario: A wave whose releases have all ended holds nothing
    Given an approved wave with a release "failed" and a release "released"
    When I GET "/busy"
    Then the open work is "nothing"

  Scenario: An engine that cuts no release is not held by one it verified
    Given an engine that cuts nothing, with a release that is "verified"
    When I GET "/busy"
    Then the open work is "nothing"

  Scenario: What anyone may read names no repository, package, person or reason
    Given an approved wave with a release "merging" and a release "cutting"
    And a run that is "running"
    And a freeze that is "freezing"
    When I GET "/busy"
    Then each open thing has only a kind, an id, a state and a time

  # --- the deploy's side: scripts/wait-until-quiet.sh ------------------------------------

  Scenario Outline: The deploy <does> when the engine answers <answers>
    Given an engine that answers <answers>
    When the deploy asks whether it may go on
    Then it <does>, having asked <times> times and saying "<said>"

    Examples:
      | answers                             | does     | times | said                                         |
      | quiet                               | goes on  | 1     | Nothing is open                              |
      | busy, busy, quiet                   | goes on  | 3     | Held, open: wave w1 (approved since T)       |
      | error, sign-in page, quiet          | goes on  | 3     | Nothing is open                              |
      | error, error, error                 | goes on  | 3     | did not say whether anything is open         |
      | sign-in page, garbage, other format | goes on  | 3     | did not say whether anything is open         |
      | error, error, busy, error, quiet    | goes on  | 5     | Held, open: wave w1 (approved since T)       |

  Scenario: The deploy gives up, with nothing deployed, when the work is still open at its limit
    Given an engine that answers busy
    And the deploy waits 0 minutes at most
    When the deploy asks whether it may go on
    Then it stops, having asked 1 times and saying "Not deployed: after 0 minutes the engine still has open: wave w1"

  Scenario: A deploy started with "anyway" asks nothing
    Given an engine that answers busy
    And the deploy was started with "anyway"
    When the deploy asks whether it may go on
    Then it goes on, having asked 0 times and saying "Deployed without asking"

  Scenario: The engine goes back to an earlier version while a deploy waits
    Given an engine that answers busy
    And the engine went back after the deploy had asked 2 times
    When the deploy asks whether it may go on
    Then it goes on, having asked 2 times and saying "not waiting any longer"

  Scenario: The deploy asks before the manifests are made, of the address the engine serves
    When I read the deploy workflow
    Then its render step starts with the wait, on the ingress's host
    And "anyway" is an input of a run by hand, off unless chosen
    And going back asks nothing, and the hold ends only when a run says so

  Scenario Outline: A run with <given> asks <what>
    When I read the deploy workflow
    Then a run with <given> asks <what>

    Examples: A patched image names a commit too, and is not worth breaking a wave for
      | given                 | what    |
      | none                  | first   |
      | anyway                | nothing |
      | commit                | nothing |
      | commit, digest        | nothing |
      | commit, digest, patch | first   |
