Feature: How long a service's deploys and its goings back took
  A service has to be back within its recovery time, and half of that is for restoring it. Each deployment
  record names the run and the attempt that made it, so the engine can tell what a person waited for: from the
  attempt's start to its last unit's success, the wait for a runner and the build in it (times.py).

  Background:
    Given state.json names "shop", "tool" and "data"
    And "shop" deploys its unit "shop" by deploy.yml, at commit "eeeeeeee" "Sell more"
    And "tool" publishes its wheel, and has released "1.0.0"
    And "shop" can go back, and merged these, newest first
      | eeeeeeee | Sell more |
    And "shop" has a unit that was walked
    And GitHub has these attempts of the runs of "shop"
      | run  | started | ended |
      | 11.1 | 20:00   | 20:05 |
      | 12.1 | 20:10   | 20:22 |
      | 13.1 | 20:30   | 20:33 |

  Rule: An attempt is one deploy, from its start to its last success

    Scenario: Deploys and goings back are told apart, and the wait is said beside
      Given these attempts deployed "shop", oldest first
        | by   | unit | says | began | ended | state   |
        | 11.1 | shop |      | 20:02 | 20:03 | success |
        | 12.1 | shop |      | 20:19 | 20:21 | success |
        | 13.1 | shop | hold | 20:31 | 20:32 | success |
      When the engine looks again
      Then the deploys of "shop" took "2 counted; 0 failed; median 7; longest 11 at 20:21, 9 of it waited"
      And the returns of "shop" took "1 counted; 0 failed; median 2; longest 2 at 20:32, 1 of it waited"

    Scenario: A going back that was held again counts once
      Given these attempts deployed "shop", oldest first
        | by   | unit | says | began | ended | state    |
        | 12.1 | shop | hold |       | 20:14 | inactive |
        | 12.1 | shop | hold | 20:14 | 20:16 | success  |
      When the engine looks again
      Then the returns of "shop" took "1 counted; 0 failed; median 6; longest 6 at 20:16, 4 of it waited"
      And the deploys of "shop" took "0 counted; 0 failed"

    Scenario Outline: What counts in no time: <why>
      Given these attempts deployed "shop", oldest first
        | by   | unit | says | began   | ended   | state   |
        | <by> | shop |      | <began> | <ended> | <state> |
      When the engine looks again
      Then the deploys of "shop" took "0 counted; <failed> failed"

      Examples:
        | why                                    | by   | began | ended | state       | failed |
        | it failed, and is counted beside       | 11.1 | 20:02 | 20:03 | failure     | 1      |
        | it goes on                             | 11.1 | 20:02 | 20:02 | in_progress | 0      |
        | it gave way                            | 11.1 |       | 20:03 | inactive    | 0      |
        | GitHub no longer has the run           | 99.1 | 20:02 | 20:03 | success     | 0      |
        | its record is older than that          |      | 20:02 | 20:03 | success     | 0      |
        | it doesn't say when it began           | 11.1 |       | 20:03 | success     | 0      |
        | only its failed jobs ran again, later  | 11.1 | 21:02 | 21:03 | success     | 0      |

    Scenario: The newest ten count
      Given these attempts deployed "shop", oldest first
        | by   | unit | says | began | ended | state   |
        | 12.1 | shop |      | 20:19 | 20:21 | success |
      And 10 more attempts deployed "shop", a minute each
      When the engine looks again
      Then the deploys of "shop" took "10 counted; 0 failed; median 1; longest 1 at 22:10, 0 of it waited"

    Scenario Outline: A going back counts though <n> deploys came after it, <how>
      Given these attempts deployed "shop", oldest first
        | by   | unit | says | began | ended | state   |
        | 13.1 | shop | hold | 20:31 | 20:32 | success |
      And <n> more attempts deployed "shop", a minute each
      When the engine looks again
      Then the returns of "shop" took "<took>"

      Examples:
        | n   | how                    | took                                                              |
        | 40  | and is still in reach  | 1 counted; 0 failed; median 2; longest 2 at 20:32, 1 of it waited |
        | 100 | until it is out of it  | 0 counted; 0 failed                                               |

    Scenario: A deploy that failed ends well once its failed jobs run again
      Given these attempts deployed "shop", oldest first
        | by   | unit | says | began | ended | state   |
        | 12.1 | shop | hold | 20:12 | 20:13 | failure |
      When the engine looks again
      Then the returns of "shop" took "0 counted; 1 failed"
      When the newest deploy of "shop" is now "success"
      And the engine looks again
      Then the returns of "shop" took "1 counted; 0 failed; median 3; longest 3 at 20:13, 2 of it waited"

    Scenario: The run still has a job to do after the deploy: its start is known, and it is read again
      Given GitHub has these attempts of the runs of "shop"
        | run  | started | ended |
        | 14.1 | 20:40   |       |
      And these attempts deployed "shop", oldest first
        | by   | unit | says | began | ended | state   |
        | 14.1 | shop |      | 20:41 | 20:42 | success |
      When the engine looks again
      Then the deploys of "shop" took "1 counted; 0 failed; median 2; longest 2 at 20:42, 1 of it waited"
      When GitHub has these attempts of the runs of "shop"
        | run  | started | ended |
        | 14.1 | 20:40   | 20:41 |
      And the engine looks again
      Then the deploys of "shop" took "0 counted; 0 failed"

  Rule: A service with several units is as slow as its last one

    Background:
      Given "shop" deploys a second unit "shop-two"

    Scenario Outline: Both units are of one deploy: <why>
      Given these attempts deployed "shop", oldest first
        | by   | unit     | says | began | ended | state   |
        | 12.1 | shop     |      | 20:12 | 20:13 | success |
        | 12.1 | shop-two |      | 20:14 | 20:18 | <state> |
      When the engine looks again
      Then the deploys of "shop" took "<took>"

      Examples:
        | why              | state   | took                                                         |
        | both went well   | success | 1 counted; 0 failed; median 8; longest 8 at 20:18, 2 of it waited |
        | one of them fell | failure | 0 counted; 1 failed                                          |

  Rule: A service whose deploys say nothing of it has no times

    Scenario: It can't go back
      Given "tool" has a unit that was walked
      When the engine looks again
      Then "tool" has no times
