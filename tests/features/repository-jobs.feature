Feature: The jobs of repositories, at the console
  pub* packages declare which of a repository's workflows a person can start (pubrules' jobs.py).
  The engine reads each repository of state.json from GitHub, asks the packages it pins, and offers
  the answers as jobs like any other (repositories.py, repojobs.py). GitHub's answers are faked
  here; the packages are the ones installed.

  Background:
    Given state.json names "shop", "tool" and "data"
    And "shop" deploys its unit "shop" by deploy.yml, at commit "aaaaaaaa" "Sell more"
    And "tool" publishes its wheel, and has released "1.0.0, 1.1.0"
    And "data" declares its own job "ingest", with the stages "load, merge"
    And the engine has looked at the repositories

  Rule: What is offered is what each repository's main can start

    Scenario: Each package's jobs, and a repository's own
      When the console lists the jobs of repositories
      Then they are "repository.data.ingest, repository.deploy-again, repository.publish-wheel"
      And "repository.deploy-again" asks "repository, commit"
      And "repository.data.ingest" asks "stage"
      And nothing is said to be wrong

    Scenario: The same job of two repositories is one job, whose choices depend on which
      Given "other" is named too, publishes its wheel, and has released "3.0.0"
      When the engine looks again
      And the console lists the jobs of repositories
      Then "repository.publish-wheel" offers "other, tool" for "repository"
      And of "Sustenaut/tool" it offers "1.1.0, 1.0.0" for "version"
      And of "Sustenaut/other" it offers "3.0.0" for "version"

    Scenario Outline: A repository that <what> offers no publishing
      Given "tool" <what>
      When the engine looks again
      And the console lists the jobs of repositories
      Then they are "repository.data.ingest, repository.deploy-again"

      Examples:
        | what                                |
        | has released nothing                |
        | has only a draft and a tag of its own |
        | has no wheel workflow on main       |
        | is archived                         |
        | is in state.json no more            |
        | has no pubrules.json                |

    Scenario: A unit that runs releases is deployed at a released version
      Given "tool" deploys released versions to its unit "tool" by deploy-live.yml
      When the engine looks again
      And the console lists the jobs of repositories
      Then "repository.deploy-live" asks "repository, version"

    Scenario: A job whose permission the engine does not know is not offered, and is said
      Given a package declares a job of "tool" that takes the permission "world-end"
      When the console lists the jobs of repositories
      Then they are "repository.data.ingest, repository.deploy-again, repository.publish-wheel"
      And it is said that "this engine does not know world-end in releases"

  Rule: A repository is read again when it was pushed to, and one that can't be read is said

    Scenario: Nothing was pushed for an hour: one call for them all
      Given an hour passed since anyone pushed
      When the engine looks again
      Then GitHub was asked 1 time

    Scenario: A push that changed no workflow reads the commit, not the workflows again
      Given "shop" moves to commit "bbbbbbbb" "Sell even more"
      When the engine looks again
      And the console lists the jobs of repositories
      Then "repository.deploy-again" offers "bbbbbbb Sell even more" for "commit"
      And no workflow was read twice

    Scenario: A long first line is cut
      Given "shop" moves to commit "bbbbbbbb" "Sell even more than we ever sold before, to everyone who comes by the shop"
      When the engine looks again
      And the console lists the jobs of repositories
      Then "repository.deploy-again" offers "bbbbbbb Sell even more than we ever sold before, to everyone who co…" for "commit"

    Scenario: One that can't be read keeps what was read last
      Given GitHub refuses "shop"
      When the engine looks again
      And the console lists the jobs of repositories
      Then they are "repository.data.ingest, repository.deploy-again, repository.publish-wheel"
      And it is said that "Sustenaut/shop could not be read (RuntimeError)."

    Scenario: One that could not be read is looked at again, though nobody pushed since
      Given GitHub refuses "shop"
      When the engine looks again
      And an hour passed since anyone pushed
      And GitHub refuses nothing any more
      And the engine looks again
      And the console lists the jobs of repositories
      Then nothing is said to be wrong

    Scenario: GitHub does not answer at all, then does
      Given GitHub answers nothing
      When the engine looks again
      And the console lists the jobs of repositories
      Then it is said that "GitHub could not be read (RuntimeError)."
      Given GitHub answers again
      When the engine looks again
      And the console lists the jobs of repositories
      Then nothing is said to be wrong

    Scenario Outline: Settings that can't be used take that repository's jobs away, and are said
      Given the pubrules.json of "tool" is now '<settings>'
      When the engine looks again
      And the console lists the jobs of repositories
      Then they are "repository.data.ingest, repository.deploy-again"
      And it is said that "<says>"

      Examples:
        | settings                    | says                                                                      |
        | not JSON                    | Sustenaut/tool: pubrules.json is not JSON.                                |
        | {"deploy": {"version": 99}, "wheel": false} | Sustenaut/tool: the sustenaut.jobs hook pubdeploy failed (ValueError). |

    Scenario: More repositories than GitHub gives at once
      Given the App sees 120 more repositories
      When the engine looks again
      Then GitHub was asked for 2 pages of repositories

    Scenario Outline: A state repository <that> names none
      Given state.json <is>
      When the engine looks again
      And the console lists the jobs of repositories
      Then they are ""

      Examples:
        | that                   | is               |
        | that is not cloned yet | is not there yet |
        | without repositories   | holds {}         |

    Scenario: A look never changes what a request is reading
      Given a request is reading what was seen
      And "shop" is archived
      And GitHub refuses "tool"
      When the engine looks again
      Then the request still reads what it began with
      When the console lists the jobs of repositories
      Then they are "repository.data.ingest, repository.publish-wheel"

  Rule: A start takes only what was offered, and only while it still stands

    Scenario: A version is published again, and its run is followed to its end
      When the console starts "repository.publish-wheel" with "repository=Sustenaut/tool, version=1.0.0"
      Then the run is "Publish 1.0.0 of tool again", "asked": "GitHub was asked to start it"
      And GitHub started "wheel.yml" of "Sustenaut/tool" on "main" with '{"version": "1.0.0"}'
      And it is of the area "releases", and takes "releases-publish"
      When GitHub's run of it is "in_progress"
      Then the run is "Publish 1.0.0 of tool again", "running": "Running on GitHub"
      And its journal is GitHub's page of the run
      When GitHub's run of it ended "success"
      Then the run is "Publish 1.0.0 of tool again", "done": "Done"

    Scenario: A deploy names the commit, and sends no input
      When the console starts "repository.deploy-again" with "repository=Sustenaut/shop shop, commit=aaaaaaaa"
      Then the run is "Deploy shop at aaaaaaa", "asked": "GitHub was asked to start it"
      And GitHub started "deploy.yml" of "Sustenaut/shop" on "main" with '{}'

    Scenario: A repository's own job asks its own questions alone
      When the console starts "repository.data.ingest" with "stage=load"
      Then the run is "Run the ingest", "asked": "GitHub was asked to start it"
      And GitHub started "ingest.yml" of "Sustenaut/data" on "main" with '{"stage": "load"}'

    Scenario Outline: What was not offered is refused: <why>
      When the console starts "<job>" with "<values>"
      Then it is refused: "<why>"
      And GitHub started nothing

      Examples:
        | job                      | values                                         | why                                        |
        | repository.publish-wheel | repository=Sustenaut/tool, version=9.9.9       | Version: choose one of 1.1.0, 1.0.0        |
        | repository.publish-wheel | repository=Sustenaut/shop, version=1.0.0       | Of: choose one of tool                     |
        | repository.deploy-again  | repository=Sustenaut/shop shop, commit=bbbbbbbb | Commit: choose one of aaaaaaa Sell more   |
        | repository.data.ingest   | stage=everything                               | First stage: choose one of load, merge     |

    Scenario: Main moved since the commit was shown
      Given "shop" moves to commit "bbbbbbbb" "Sell even more"
      When the console starts "repository.deploy-again" with "repository=Sustenaut/shop shop, commit=aaaaaaaa"
      Then it is refused: "Shop's main is at bbbbbbb now, not at aaaaaaa. Look at what would be started, and ask again."
      And GitHub started nothing
      When the console lists the jobs of repositories
      Then "repository.deploy-again" offers "bbbbbbb Sell even more" for "commit"

    Scenario: The release is gone since
      Given "tool" has released nothing
      When the console starts "repository.publish-wheel" with "repository=Sustenaut/tool, version=1.0.0"
      Then it is refused: "Tool has no release 1.0.0"

    Scenario: A run of that workflow is going
      When the console starts "repository.publish-wheel" with "repository=Sustenaut/tool, version=1.0.0"
      And the console starts "repository.publish-wheel" with "repository=Sustenaut/tool, version=1.1.0"
      Then it is refused: "A run of Sustenaut/tool/.github/workflows/wheel.yml is in flight"

    Scenario: GitHub can't be read at the start
      Given GitHub answers nothing
      When the console starts "repository.publish-wheel" with "repository=Sustenaut/tool, version=1.0.0"
      Then it is refused: "GitHub could not be read (RuntimeError): nothing was started"

    Scenario: One GitHub would not start is failed, and can be tried again
      Given GitHub refuses the dispatch
      When the console starts "repository.publish-wheel" with "repository=Sustenaut/tool, version=1.0.0"
      Then the run is "Publish 1.0.0 of tool again", "failed": "Not started"
      When the console asks that run "again"
      Then the run is "Publish 1.0.0 of tool again", "asked": "GitHub was asked to start it"

    Scenario: One that can't be offered any more is not tried again
      Given GitHub refuses the dispatch
      When the console starts "repository.publish-wheel" with "repository=Sustenaut/tool, version=1.0.0"
      And "tool" is archived
      And the engine looks again
      And the console asks that run "again"
      Then it is refused: "That job is not offered any more"

    Scenario: A restarted engine still follows what it started
      When the console starts "repository.publish-wheel" with "repository=Sustenaut/tool, version=1.0.0"
      And the engine restarts
      And GitHub's run of it ended "failure"
      Then the run is "Publish 1.0.0 of tool again", "failed": "Failed"
      And the journal was written 3 times
      When the engine follows its runs
      Then the journal was written 3 times
