Feature: The repositories, and what is switched on for each
  The console's Repositories area reads each repository of state.json at /console/repositories, with
  its settings there, and the changes to one's settings from the history of the file.

  Background:
    Given state.json has these repositories
      | name          | project | on                         | variables |
      | release-state |         | protect govern             |           |
      | shop          | store   | board protect govern queue | B_URL A   |
      | tool          | tools   | board                      |           |
    And "tool" is private

  Scenario: Every repository, with its settings and only the names of its variables
    When the engine looks again
    And the console reads the repositories
    Then the repositories are
      | repository              | project | on                         | variables |
      | Sustenaut/release-state |         | protect govern             |           |
      | Sustenaut/shop          | store   | board protect govern queue | A B_URL   |
      | Sustenaut/tool          | tools   | board                      |           |
    And "Sustenaut/tool" is private
    And nothing is said to be wrong

  Scenario Outline: Who merges the nightly's update, as the nightly decides it
    Given "<name>" has the settings "<on>"
    And "<name>" is of the kind "<kind>", and <package>
    When the engine looks again
    And the console reads the repositories
    Then the update of "Sustenaut/<name>" is merged by "<who>"

    Examples:
      | name | on             | kind    | package            | who     |
      | shop | protect govern | python  | releases a package | package |
      | tool | govern         | python  | releases a package | package |
      | shop | govern         | service | releases a package | person  |
      | shop | govern         | deploy  | releases a package | person  |
      | shop | govern         | python  | releases nothing   | person  |
      | shop | govern         | none    | releases a package | package |
      | shop | govern         | broken  | releases a package | person  |
      | shop | govern queue   | broken  | releases a package | person  |
      | shop | govern queue   | service | releases nothing   | setting |
      | shop | queue          | python  | releases a package | nobody  |

  Scenario Outline: A person merges where merging applies Terraform, until the fleet's switch is on
    Given "shop" has the settings "govern queue"
    And "shop" applies Terraform when it is merged
    And the state file's automerge block is <block>
    When the engine looks again
    And the console reads the repositories
    Then the update of "Sustenaut/shop" is merged by "<who>"

    Examples:
      | block                | who     |
      | missing              | held    |
      | {"terraform": false} | held    |
      | {"terraform": true}  | setting |
      | "odd"                | held    |

  Scenario: Terraform is named first where pubrules.json is not JSON
    Given "shop" has the settings "govern"
    And "shop" is of the kind "broken", and releases a package
    And "shop" applies Terraform when it is merged
    When the engine looks again
    And the console reads the repositories
    Then the update of "Sustenaut/shop" is merged by "held"

  Scenario: What main is at, and the jobs that fit it
    Given "shop" publishes its wheel, and has released "0.1.0, 0.2.0"
    When the engine looks again
    And the console reads the repositories
    Then "Sustenaut/shop" is at version "0.2.0" and commit "cccccccc" "Start"
    And "Sustenaut/shop" has the jobs "repository.publish-wheel"

  Scenario: One that the engine can't see is listed with its settings
    Given "tool" can't be seen by the engine
    When the engine looks again
    And the console reads the repositories
    Then "Sustenaut/tool" is listed as not read
    And the update of "Sustenaut/tool" is merged by "nobody"

  Scenario: Who merges it is not known before the repository was read
    Given "shop" has the settings "govern"
    And "shop" can't be seen by the engine
    When the engine looks again
    And the console reads the repositories
    Then the update of "Sustenaut/shop" is merged by "unknown"

  Scenario Outline: A state.json that can't be read is said
    Given <what>
    When the engine looks again
    And the console reads the repositories
    And the console reads the changes of "Sustenaut/shop"
    Then it is said that "The state.json of Sustenaut/release-state could not be read, or is not read yet."

    Examples:
      | what                                    |
      | release-state's state.json is not JSON  |
      | GitHub does not answer for release-state |

  Scenario: The changes to one repository, with its settings before and after
    Given state.json changed like this, newest first
      | title            | name | settings                              |
      | Other things     | shop | {"project": "store", "queue": true}   |
      | Merge at night   | shop | {"project": "store", "queue": true}   |
      | Into the store   | shop | {"project": "store", "queue": false}  |
      | Add shop         | shop | {"queue": false}                      |
      | Start with tool  | tool | {}                                    |
    When the engine looks again
    And the console reads the changes of "Sustenaut/shop"
    Then the changes are
      | title          | before    | after       |
      | Merge at night | store     | store queue |
      | Into the store | -         | store       |
      | Add shop       | not there | -           |
    And GitHub was asked 6 times for them
    When the engine looks again
    And the console reads the changes of "Sustenaut/shop"
    Then GitHub was asked 0 times for them

  Scenario: A branch that lacks what main has, and its merge, change nothing
    Given state.json changed like this, newest first
      | title             | name | settings        | after                      |
      | Merge the branch  | shop | {"queue": true} | Merge at night, On a branch |
      | On a branch       | shop | {}              | Add shop                   |
      | Merge at night    | shop | {"queue": true} | Add shop                   |
      | Add shop          | shop | {}              |                            |
    When the engine looks again
    And the console reads the changes of "Sustenaut/shop"
    Then the changes are
      | title          | before    | after   |
      | Merge at night | -         | - queue |
      | Add shop       | not there | -       |

  Scenario: A commit without a sound state.json had nothing set
    Given state.json changed like this, newest first
      | title    | name | settings |
      | Put back | shop | {}       |
      | Mistake  | shop | broken   |
      | Removed  | shop | none     |
    When the engine looks again
    And the console reads the changes of "Sustenaut/shop"
    Then the changes are
      | title    | before    | after |
      | Put back | not there | -     |

  Scenario: The changes of a repository that no state.json names
    When the engine looks again
    And the console reads the changes of "Sustenaut/other"
    Then there are no changes
    And it is said that "No state repository names Sustenaut/other."

  Scenario: A history that can't be read is said, and read the next time
    Given state.json changed like this, newest first
      | title    | name | settings        |
      | At night | shop | {"queue": true} |
      | Add shop | shop | {}              |
    When the engine looks again
    And GitHub answers nothing
    And the console reads the changes of "Sustenaut/shop"
    Then it is said that "The history of state.json could not be read (RuntimeError)."

  Scenario: An engine that reads no repositories has none
    When a console of an engine without them reads the repositories and the changes
    Then there are no repositories and no changes
