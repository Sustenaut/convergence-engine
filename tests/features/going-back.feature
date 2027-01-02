Feature: A service goes back to an earlier version, and is held there
  k8s-deploy.yml records each deploy at GitHub, and can deploy a commit that ran before from the image
  that is kept (pubdeploy's records.py). The engine reads the records at each look (ran.py) and offers
  what they allow. Going back holds the service there: merges are not deployed until someone deploys
  main again.

  Background:
    Given state.json names "shop", "tool" and "data"
    And "shop" deploys its unit "shop" by deploy.yml, at commit "eeeeeeee" "Sell more"
    And "tool" publishes its wheel, and has released "1.0.0"
    And "data" declares its own job "ingest", with the stages "load, merge"
    And "shop" can go back, and merged these, newest first
      | eeeeeeee | Sell more  |
      | dddddddd | Paint it   |
      | cccccccc | Open late  |
      | bbbbbbbb | Open early |
      | aaaaaaaa | Open       |

  Rule: What is offered is what ran well, and is another version than what runs

    Scenario: The versions that ran, newest first, without the one that runs
      Given "shop" was deployed like this, oldest first
        | commit   | digest | state   | says |
        | aaaaaaaa | a      | success |      |
        | bbbbbbbb | b      | failure |      |
        | cccccccc | c      | success |      |
        | eeeeeeee | e      | success |      |
      When the engine looks again
      And the console lists the jobs of repositories
      Then "repository.go-back" offers "ccccccc Open late, aaaaaaa Open" for "commit"
      And they are "repository.data.ingest, repository.deploy-again, repository.go-back, repository.publish-wheel"

    Scenario: A merge is called by its pull request, not by GitHub's own words
      Given "shop" can go back, and merged these, newest first
        | eeeeeeee | #12 Sell more |
        | cccccccc | #9 Open late  |
      And "shop" was deployed like this, oldest first
        | commit   | digest | state   | says |
        | cccccccc | c      | success |      |
        | eeeeeeee | e      | success |      |
      When the engine looks again
      And the console lists the jobs of repositories
      Then "repository.go-back" offers "ccccccc #9 Open late" for "commit"
      And "repository.deploy-again" offers "eeeeeee #12 Sell more" for "commit"

    Scenario: Nothing is recorded yet: there is no way back
      When the engine looks again
      And the console lists the jobs of repositories
      Then they are "repository.data.ingest, repository.deploy-again, repository.publish-wheel"

    Scenario: The same images and the same manifests are the same version
      Given "shop" was deployed like this, oldest first
        | commit   | digest | state   | says |
        | aaaaaaaa | a      | success |      |
        | bbbbbbbb | a      | success |      |
        | cccccccc | e      | success |      |
        | dddddddd | e      | success |      |
        | eeeeeeee | e      | success |      |
      And the manifests of "shop" changed at "cccccccc"
      When the engine looks again
      And the console lists the jobs of repositories
      Then "repository.go-back" offers "ccccccc Open late, bbbbbbb Open early" for "commit"

    Scenario: When the newest deploy failed, the last version known to work comes first
      Given "shop" was deployed like this, oldest first
        | commit   | digest | state   | says |
        | cccccccc | c      | success |      |
        | dddddddd | d      | success |      |
        | eeeeeeee | e      | failure |      |
      And "shop" has a unit that was walked
      When the engine looks again
      And the console lists the jobs of repositories
      Then "repository.go-back" offers "ddddddd Paint it, ccccccc Open late" for "commit"
      And the service "shop" says of what it runs '{"now": "eeeeeeee", "state": "failed", "known": false, "last": "dddddddd", "held": null, "brings": ""}'

    Scenario: No further back than the service says it can
      Given nobody takes "shop" back to before "cccccccc"
      And "shop" was deployed like this, oldest first
        | commit   | digest | state   | says |
        | bbbbbbbb | b      | success |      |
        | cccccccc | c      | success |      |
        | dddddddd | d      | success |      |
        | eeeeeeee | e      | success |      |
      When the engine looks again
      And the console lists the jobs of repositories
      Then "repository.go-back" offers "ddddddd Paint it, ccccccc Open late" for "commit"

    Scenario: Of two units, a version both ran
      Given "shop" deploys a second unit "till"
      And "shop" was deployed like this, oldest first
        | commit   | digest | state   | says | unit |
        | bbbbbbbb | b      | success |      | shop |
        | cccccccc | c      | success |      | shop |
        | cccccccc | c2     | success |      | till |
        | eeeeeeee | e      | success |      | shop |
        | eeeeeeee | e2     | success |      | till |
      When the engine looks again
      And the console lists the jobs of repositories
      Then "repository.go-back" offers "ccccccc Open late" for "commit"

    Scenario Outline: A unit that is switched <switched> counts <counts>
      Given "shop" deploys a second unit "till" while "DEPLOY_TILL" is on
      And "shop" was deployed like this, oldest first
        | commit   | digest | state   | says | unit |
        | bbbbbbbb | b      | success |      | shop |
        | cccccccc | c      | success |      | shop |
        | cccccccc | c2     | success |      | till |
        | dddddddd | d      | success |      | shop |
        | eeeeeeee | e      | success |      | shop |
      And the variable "DEPLOY_TILL" of "shop" is <value>
      When the engine looks again
      And the console lists the jobs of repositories
      Then "repository.go-back" offers "<offered>" for "commit"

      Examples:
        | switched | counts     | value | offered                                                 |
        | on       | as one     | "on"  | ccccccc Open late                                       |
        | off      | for nothing | "off" | ddddddd Paint it, ccccccc Open late, bbbbbbb Open early |
        | off      | when unset | ""    | ddddddd Paint it, ccccccc Open late, bbbbbbb Open early |

    Scenario Outline: Of two units, one still goes on and the other <state>
      Given "shop" deploys a second unit "till"
      And "shop" was deployed like this, oldest first
        | commit   | digest | state       | says | unit |
        | dddddddd | d      | success     |      | shop |
        | dddddddd | d2     | success     |      | till |
        | eeeeeeee | e      | in_progress |      | shop |
        | eeeeeeee | e2     | <state>     |      | till |
      When "shop" has a unit that was walked
      And the engine looks again
      Then the service "shop" says of what it runs '{"now": "eeeeeeee", "state": "running", "known": false, "last": "dddddddd", "held": null, "brings": ""}'

      Examples:
        | state   |
        | success |
        | failure |

    Scenario: Five at most
      Given "shop" merged 7 more
      And "shop" was deployed like this, oldest first
        | commit   | digest | state   | says |
        | 00000010 | 1      | success |      |
        | 00000020 | 2      | success |      |
        | 00000030 | 3      | success |      |
        | 00000040 | 4      | success |      |
        | 00000050 | 5      | success |      |
        | 00000060 | 6      | success |      |
        | 00000070 | 7      | success |      |
      When the engine looks again
      And the console lists the jobs of repositories
      Then "repository.go-back" offers "0000006 More, 0000005 More, 0000004 More, 0000003 More, 0000002 More" for "commit"

    Scenario: A deploy pushes nothing, so the records are read at every look
      Given "shop" was deployed like this, oldest first
        | commit   | digest | state       | says |
        | dddddddd | d      | success     |      |
        | eeeeeeee | e      | in_progress |      |
      And "shop" has a unit that was walked
      When the engine looks again
      And an hour passed since anyone pushed
      And the newest deploy of "shop" is now "success"
      And the engine looks again
      Then GitHub was asked 4 time
      And the service "shop" says of what it runs '{"now": "eeeeeeee", "state": "done", "known": true, "last": "eeeeeeee", "held": null, "brings": ""}'

    Scenario: A service whose deploys can't go back says nothing of it
      Given "tool" has a unit that was walked
      When the engine looks again
      Then the service "tool" says of what it runs 'null'

  Rule: A commit has more than one image once it was patched, and the one it ran last needs no naming

    Scenario: What runs was patched: the image before is a version to go back to
      Given the workflow of "shop" can be told an image
      And "shop" was deployed like this, oldest first
        | commit   | digest     | state   | says |
        | cccccccc | sha256:c   | success |      |
        | cccccccc | sha256:cc  | success |      |
        | eeeeeeee | sha256:e   | success |      |
        | eeeeeeee | sha256:ee  | success |      |
      And "shop" has a unit that was walked
      When the engine looks again
      And the console lists the jobs of repositories
      Then "repository.go-back" offers "eeeeeee Sell more (another image, e), ccccccc Open late, ccccccc Open late (another image, c)" for "commit"
      And the service "shop" says of what it runs '{"now": "eeeeeeee ee", "state": "done", "known": true, "last": "eeeeeeee ee", "held": null, "brings": ""}'
      When the console starts "repository.go-back" with "repository=Sustenaut/shop shop, commit=eeeeeeee@sha256:e"
      Then GitHub started "deploy.yml" of "Sustenaut/shop" on "main" with '{"commit": "eeeeeeee", "digest": "sha256:e"}'
      And the run is "Take shop back to eeeeeee (another image, e)", "asked": "GitHub was asked to start it"
      When "shop" was deployed like this, oldest first
        | commit   | digest   | state   | says            |
        | eeeeeeee | sha256:e | success | hold this image |
      And GitHub's run of it ended "success"
      Then the run is "Take shop back to eeeeeee (another image, e)", "done": "Done"
      And the service "shop" says of what it runs '{"now": "eeeeeeee e", "state": "done", "known": true, "last": "eeeeeeee e", "held": "eeeeeeee e", "brings": ""}'
      When the console lists the jobs of repositories
      Then "repository.go-back" offers "eeeeeee Sell more (another image, ee), ccccccc Open late, ccccccc Open late (another image, c)" for "commit"

    Scenario: The image a commit ran last is not named, so that it can still be patched
      Given the workflow of "shop" can be told an image
      And "shop" was deployed like this, oldest first
        | commit   | digest    | state   | says |
        | cccccccc | sha256:c  | success |      |
        | cccccccc | sha256:cc | success |      |
        | eeeeeeee | sha256:e  | success |      |
      And the engine has looked at the repositories
      When the console starts "repository.go-back" with "repository=Sustenaut/shop shop, commit=cccccccc"
      Then GitHub started "deploy.yml" of "Sustenaut/shop" on "main" with '{"commit": "cccccccc"}'

    Scenario: Another image than was asked for was deployed
      Given the workflow of "shop" can be told an image
      And "shop" was deployed like this, oldest first
        | commit   | digest    | state   | says |
        | eeeeeeee | sha256:e  | success |      |
        | eeeeeeee | sha256:ee | success |      |
      And the engine has looked at the repositories
      When the console starts "repository.go-back" with "repository=Sustenaut/shop shop, commit=eeeeeeee@sha256:e"
      And "shop" was deployed like this, oldest first
        | commit   | digest    | state   | says |
        | eeeeeeee | sha256:ee | success | hold |
      And GitHub's run of it ended "success"
      Then the run is "Take shop back to eeeeeee (another image, e)", "failed": "Failed"

    Scenario: A workflow that can't be told an image goes back by the commit alone
      Given "shop" was deployed like this, oldest first
        | commit   | digest    | state   | says |
        | cccccccc | sha256:c  | success |      |
        | cccccccc | sha256:cc | success |      |
        | eeeeeeee | sha256:e  | success |      |
        | eeeeeeee | sha256:ee | success |      |
      When the engine looks again
      And the console lists the jobs of repositories
      Then "repository.go-back" offers "ccccccc Open late" for "commit"

    Scenario: Of two units, only an image both ran
      Given the workflow of "shop" can be told an image
      And "shop" deploys a second unit "till"
      And "shop" was deployed like this, oldest first
        | commit   | digest | state   | says | unit |
        | eeeeeeee | e1     | success |      | shop |
        | eeeeeeee | e1     | success |      | till |
        | eeeeeeee | e2     | success |      | shop |
        | eeeeeeee | e2     | failure |      | till |
        | eeeeeeee | e3     | success |      | shop |
        | eeeeeeee | e3     | success |      | till |
      When the engine looks again
      And the console lists the jobs of repositories
      Then "repository.go-back" offers "eeeeeee Sell more (another image, e1)" for "commit"

    Scenario Outline: A patch took on <one>, and was put back on the other
      Given the workflow of "shop" can be told an image
      And "shop" deploys a second unit "till"
      And "shop" was deployed like this, oldest first
        | commit   | digest | state   | says | unit    |
        | eeeeeeee | e1     | success |      | <one>   |
        | eeeeeeee | e1     | success |      | <other> |
        | eeeeeeee | e2     | success |      | <one>   |
        | eeeeeeee | e2     | failure |      | <other> |
        | eeeeeeee | e1     | success |      | <other> |
      When the engine looks again
      And the console lists the jobs of repositories
      Then "repository.go-back" offers "eeeeeee Sell more (another image, e1)" for "commit"

      Examples:
        | one  | other |
        | shop | till  |
        | till | shop  |

    Scenario: It was patched while it is held: what it went back to is said without an image
      Given "shop" was deployed like this, oldest first
        | commit   | digest | state   | says |
        | cccccccc | c      | success | hold |
        | cccccccc | cc     | success |      |
      And "shop" has a unit that was walked
      When the engine looks again
      Then the service "shop" says of what it runs '{"now": "cccccccc cc", "state": "done", "known": true, "last": "cccccccc cc", "held": "cccccccc", "brings": "2 merges"}'

    Scenario: Many patched images don't hide the commits before
      Given the workflow of "shop" can be told an image
      And "shop" was deployed like this, oldest first
        | commit   | digest | state   | says |
        | cccccccc | c      | success |      |
        | eeeeeeee | e1     | success |      |
        | eeeeeeee | e2     | success |      |
        | eeeeeeee | e3     | success |      |
        | eeeeeeee | e4     | success |      |
        | eeeeeeee | e5     | success |      |
        | eeeeeeee | e6     | success |      |
        | eeeeeeee | e7     | success |      |
      When the engine looks again
      And the console lists the jobs of repositories
      Then "repository.go-back" offers "eeeeeee Sell more (another image, e6), eeeeeee Sell more (another image, e5), eeeeeee Sell more (another image, e4), eeeeeee Sell more (another image, e3), eeeeeee Sell more (another image, e2), ccccccc Open late" for "commit"

  Rule: While it is held, main is what is offered

    Background:
      Given "shop" was deployed like this, oldest first
        | commit   | digest | state   | says |
        | cccccccc | c      | success |      |
        | dddddddd | d      | success |      |
        | cccccccc | c      | success | hold |
      And the engine has looked at the repositories

    Scenario: Deploying main again says what it brings, and takes the place of deploying again
      Given "shop" has a unit that was walked
      When the console lists the jobs of repositories
      Then they are "repository.data.ingest, repository.deploy-main, repository.go-back, repository.publish-wheel"
      And "repository.deploy-main" asks "repository, commit"
      And "repository.deploy-main" offers "eeeeeee Sell more (brings 2 merges)" for "commit"
      And "repository.go-back" offers "ddddddd Paint it" for "commit"
      And the service "shop" says of what it runs '{"now": "cccccccc", "state": "done", "known": true, "last": "cccccccc", "held": "cccccccc", "brings": "2 merges"}'

    Scenario: More than GitHub lists at once
      Given "shop" merged 300 more
      When the engine looks again
      And the console lists the jobs of repositories
      Then "repository.deploy-main" offers "0000300 More (brings 302 commits)" for "commit"

    Scenario: It sends the end of the hold alone, and is done when a deploy that ends it is
      When the console starts "repository.deploy-main" with "repository=Sustenaut/shop shop, commit=eeeeeeee"
      Then GitHub started "deploy.yml" of "Sustenaut/shop" on "main" with '{"end_hold": "true"}'
      And the run is "Deploy shop at eeeeeee, and end the hold", "asked": "GitHub was asked to start it"
      When "shop" was deployed like this, oldest first
        | commit   | digest | state   | says   |
        | eeeeeeee | e      | success | ends 3 |
      And GitHub's run of it ended "success"
      Then the run is "Deploy shop at eeeeeee, and end the hold", "done": "Done"
      When the console lists the jobs of repositories
      Then they are "repository.data.ingest, repository.deploy-again, repository.go-back, repository.publish-wheel"

    Scenario: Someone else ended the hold since
      When "shop" was deployed like this, oldest first
        | commit   | digest | state   | says   |
        | eeeeeeee | e      | success | ends 3 |
      And the console starts "repository.deploy-main" with "repository=Sustenaut/shop shop, commit=eeeeeeee"
      Then it is refused: "Shop is not held any more"
      And GitHub started nothing

  Rule: Going back starts at once, and has worked when its deploy has

    Background:
      Given "shop" was deployed like this, oldest first
        | commit   | digest | state   | says |
        | cccccccc | c      | success |      |
        | dddddddd | d      | success |      |
        | eeeeeeee | e      | success |      |
      And the engine has looked at the repositories

    Scenario: It is done when a deploy that holds the version is
      When the console starts "repository.go-back" with "repository=Sustenaut/shop shop, commit=dddddddd"
      Then GitHub started "deploy.yml" of "Sustenaut/shop" on "main" with '{"commit": "dddddddd"}'
      And the run is "Take shop back to ddddddd", "asked": "GitHub was asked to start it"
      When "shop" was deployed like this, oldest first
        | commit   | digest | state       | says |
        | dddddddd | d      | in_progress | hold |
      And GitHub's run of it is "in_progress"
      Then the run is "Take shop back to ddddddd", "running": "Running on GitHub"
      When "shop" has a unit that was walked
      And the engine looks again
      Then the service "shop" says of what it runs '{"now": "dddddddd", "state": "running", "known": false, "last": "eeeeeeee", "held": "dddddddd", "brings": "1 merge"}'
      When GitHub's run of it ended "success"
      Then the run is "Take shop back to ddddddd", "running": "Running on GitHub"
      When the newest deploy of "shop" is now "success"
      And the engine follows its runs
      Then the run is "Take shop back to ddddddd", "done": "Done"

    Scenario Outline: The run <run>, and its deploy <what>
      When the console starts "repository.go-back" with "repository=Sustenaut/shop shop, commit=dddddddd"
      And "shop" was deployed like this, oldest first
        | commit   | digest | state   | says   |
        | <commit> | d      | <state> | <says> |
      And GitHub's run of it ended "<run>"
      Then the run is "Take shop back to ddddddd", "<ends>": "<step>"
      And the run says why: "<why>"

      Examples:
        | what              | run       | commit   | state   | says | ends   | step   | why                                                                                                  |
        | failed            | failure   | dddddddd | failure | hold | failed | Failed | GitHub says: failure                                                                                 |
        | worked all the same | failure | dddddddd | success | hold | done   | Done   |                                                                                                      |
        | was another's     | success   | cccccccc | success | hold | failed | Failed | The run ended, and no deploy of it is recorded: a newer going back, or a newer end of one, came first. |
        | never began       | failure   | eeeeeeee | success |      | failed | Failed | GitHub says: failure                                                                                 |

    Scenario: The run ended well, and its deploy never says how it went
      When the console starts "repository.go-back" with "repository=Sustenaut/shop shop, commit=dddddddd"
      And "shop" was deployed like this, oldest first
        | commit   | digest | state       | says |
        | dddddddd | d      | in_progress | hold |
      And GitHub's run of it ended "success"
      And 1 hours pass
      And the engine follows its runs
      Then the run is "Take shop back to ddddddd", "failed": "Failed"
      And the run says why: "The run ended, and its deploy never said how it went."

    Scenario: The records can't be read when the run ends
      When the console starts "repository.go-back" with "repository=Sustenaut/shop shop, commit=dddddddd"
      And GitHub answers nothing
      And GitHub's run of it ended "success"
      Then the run is "Take shop back to ddddddd", "asked": "GitHub was asked to start it"
      When 7 hours pass
      And the engine follows its runs
      Then the run is "Take shop back to ddddddd", "failed": "Failed"
      And the run says why: "The deploy records could not be read, so how it went is not known."

    Scenario: It starts beside a deploy that runs, but not beside itself
      When the console starts "repository.deploy-again" with "repository=Sustenaut/shop shop, commit=eeeeeeee"
      And the console starts "repository.go-back" with "repository=Sustenaut/shop shop, commit=dddddddd"
      Then the run is "Take shop back to ddddddd", "asked": "GitHub was asked to start it"
      When the console starts "repository.go-back" with "repository=Sustenaut/shop shop, commit=cccccccc"
      Then it is refused: "That was asked for a moment ago, and is still going"

    Scenario Outline: What was chosen no longer stands: <why>
      When "shop" was deployed like this, oldest first
        | commit   | digest | state   | says   |
        | dddddddd | d      | success | <says> |
      And the console starts "<job>" with "repository=Sustenaut/shop shop, commit=<commit>"
      Then it is refused: "<why>"
      And GitHub started nothing

      Examples:
        | says | job                     | commit   | why                                                              |
        | hold | repository.deploy-again | eeeeeeee | Shop is held at ddddddd: deploy main again instead               |
        |      | repository.go-back      | dddddddd | Shop can't go back to ddddddd now. Look at the versions again. |

  Rule: A walk tells observability whether the unit is held

    Background:
      Given "shop" was deployed like this, oldest first
        | commit   | digest | state   | says |
        | dddddddd | d      | success |      |
        | eeeeeeee | e      | success |      |
      And the engine has looked at the repositories

    Scenario: It isn't, then it is
      Then a walk of "shop" tells of "hold:deploy" "ready", named ""
      When "shop" was deployed like this, oldest first
        | commit   | digest | state   | says |
        | dddddddd | d      | success | hold |
      And the engine looks again
      Then a walk of "shop" tells of "hold:deploy" "drift", named "ddddddd"

    Scenario Outline: Nothing is told when <why>
      When <what>
      And the engine looks again
      Then a walk of "<name>" tells of nothing more

      Examples:
        | why                         | what                       | name |
        | the records can't be read   | GitHub answers nothing     | shop |
        | its deploys can't go back   | the engine looks again     | tool |
        | it is no repository of ours | the engine looks again     | else |

  Rule: It is asked for with what is there now

    Background:
      Given "convergence-engine" is a service of the state too
      And "convergence-engine" deploys its unit "convergence-engine" by deploy.yml, at commit "eeeeeeee" "Sell more"
      And "convergence-engine" can go back, and merged these, newest first
        | eeeeeeee | Sell more |
        | dddddddd | Paint it  |
      And "convergence-engine" was deployed like this, oldest first
        | commit   | digest | state   | says |
        | dddddddd | d      | success |      |
        | eeeeeeee | e      | success |      |
      And "shop" was deployed like this, oldest first
        | commit   | digest | state   | says |
        | dddddddd | d      | success |      |
        | eeeeeeee | e      | success |      |
      And the engine has looked at the repositories

    Scenario: Another service's question is what it declares, with the version in it
      Given the engine has open: wave w1
      When the console asks about "repository.go-back" with "repository=Sustenaut/shop shop, commit=dddddddd"
      Then it asks "Take shop back to ddddddd?"
      And it does not say "breaks"

    Scenario: The engine's own says what is open, since it does not wait
      Given the engine has open: wave w1, release r1, release r2, switch s1, live l1
      When the console asks about "repository.go-back" with "repository=Sustenaut/convergence-engine convergence-engine, commit=dddddddd"
      Then it asks "Take convergence-engine back to ddddddd?"
      And it says "This breaks what is open now: 1 wave, 2 releases, 1 switch, 1 live deploy."
      When the person says yes
      Then GitHub started "deploy.yml" of "Sustenaut/convergence-engine" on "main" with '{"commit": "dddddddd"}'

    Scenario: Nothing is open: it says nothing of it
      When the console asks about "repository.go-back" with "repository=Sustenaut/convergence-engine convergence-engine, commit=dddddddd"
      Then it asks "Take convergence-engine back to ddddddd?"
      And it does not say "breaks"

    Scenario: What opened since the question is said before anything starts
      Given the engine has open: wave w1
      When the console asks about "repository.go-back" with "repository=Sustenaut/convergence-engine convergence-engine, commit=dddddddd"
      And the engine has open: wave w1, release r1
      And the person says yes
      Then it is refused: "This would break what you were not shown, and is open now: 1 release. Start it anew to see it."
      And GitHub started nothing
