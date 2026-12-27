Feature: How each repository stands
  The console's Repositories area shows the release board's grades of each repository, and what the
  last nightly did there.

  Background:
    Given state.json names "shop" and "tool"
    And the nightly pushes the branches "nightly" and "security"

  Scenario: The board's grades, with what took letters off
    Given the board grades "shop" overall "C"
      | subject  | letter | start                          | steps                                     |
      | quality  | B      | Start at SonarQube's quality A | 0 No new issues; -1 Coverage is 71%       |
      | security | A      | Start at A                     |                                           |
      | delivery | C      | Start at A                     | -2 The last deploy failed; 0 No open bugs |
    When the engine looks
    Then the console is told these grades of "shop", overall "C"
      | subject  | letter | start                          | took                     |
      | quality  | B      | Start at SonarQube's quality A | 1 Coverage is 71%        |
      | security | A      | Start at A                     |                          |
      | delivery | C      | Start at A                     | 2 The last deploy failed |
    And "tool" has no grades
    And nothing is said to be wrong

  Scenario: What was never read is said
    When the console asks before the engine has looked
    Then it is said that "The board's grades: not read yet. The nightly's last run: not read yet. The nightly's pull requests: not read yet."

  Scenario: Everything is read every five minutes, and the nightly each minute while it runs
    When the engine looks
    And the engine looks 4 minutes later
    Then the board was read 1 time
    And the nightly's runs were read 1 time
    When the engine looks 1 minute later
    Then the board was read 2 times
    And the nightly's runs were read 2 times
    Given the nightly's run 7 is "in_progress", with these jobs
      | job                     | status | conclusion |
      | update (Sustenaut/shop) | queued |            |
    When the engine looks 5 minutes later
    And the engine looks 1 minute later
    Then the board was read 3 times
    And the nightly's runs were read 4 times

  Scenario Outline: What the nightly's job did in a repository
    Given the nightly's run 7 is "<run>", with these jobs
      | job                                  | status   | conclusion   |
      | sustenaut / plan                     | completed | success      |
      | sustenaut / update (Sustenaut/shop)  | <status> | <conclusion> |
    When the engine looks
    Then the nightly of "shop" is "<state>", at its job
    And the nightly of "tool" is "", at no job

    Examples:
      | run         | status      | conclusion | state   |
      | in_progress | queued      |            | running |
      | in_progress | in_progress |            | running |
      | in_progress | completed   | success    | done    |
      | completed   | completed   | success    | done    |
      | completed   | completed   | failure    | failed  |
      | completed   | completed   | cancelled  | failed  |

  Scenario Outline: A pass that is no full nightly hides nothing, whatever its jobs
    Given the nightly's run 7 is "completed", with these jobs
      | job                     | status    | conclusion |
      | update (Sustenaut/shop) | completed | failure    |
    And then the run 8, titled "<title>", is "completed", with these jobs
      | job                     | status    | conclusion |
      | update (Sustenaut/shop) | completed | success    |
    When the engine looks
    Then the nightly of "shop" is "<state>", at its job

    Examples:
      | title                | state  |
      | nightly (security)   | failed |
      | nightly (advisories) | failed |
      | nightly (updates)    | done   |

  Scenario: What ended is read once, until it is run again
    Given the nightly's run 7 is "completed", with these jobs
      | job                     | status    | conclusion |
      | update (Sustenaut/shop) | completed | failure    |
    When the engine looks
    And the engine looks 5 minutes later
    Then the nightly of "shop" is "failed", at its job
    And the jobs of a run were read 1 time
    When the nightly's run 7 is run again, and does "shop"
    And the engine looks 5 minutes later
    Then the nightly of "shop" is "done", at its job

  Scenario Outline: A nightly that has reached no repository leaves the one before shown
    Given the nightly's run 7 is "completed", with these jobs
      | job                     | status    | conclusion |
      | update (Sustenaut/shop) | completed | failure    |
    And then the nightly's run 8 is "<run>", with these jobs
      | job  | status    | conclusion |
      | plan | completed | failure    |
    When the engine looks
    Then the nightly of "shop" is "failed", at its job
    And it is said that "<said>"

    Examples:
      | run         | said                                                                                                         |
      | in_progress |                                                                                                              |
      | completed   | The nightly's last run ended before it reached any repository, so what is shown is from the one before.      |

  Scenario: A nightly of more than a hundred jobs
    Given the nightly's run 7 is "completed", with 120 other jobs before that of "shop"
    When the engine looks
    Then the nightly of "shop" is "done", at its job

  Scenario: The nightly's open pull requests
    Given these pull requests are open
      | repository | number | title         | by   |
      | shop       | 12     | Update pubtest | Bot  |
      | shop       | 13     | Security fixes | Bot  |
      | tool       | 4      | Mine           | User |
    When the engine looks
    Then the nightly has the pull requests "12 Update pubtest, 13 Security fixes" open in "shop"
    And the nightly has the pull requests "" open in "tool"
    And GitHub was asked for "is:pr is:open org:Sustenaut head:nightly head:security"

  Scenario Outline: More pull requests than GitHub gave
    Given these pull requests are open
      | repository | number | title | by  |
      | shop       | 12     | It    | Bot |
    And GitHub <gives>
    When the engine looks
    Then the nightly has the pull requests "12 It" open in "shop"
    And it is said that "The nightly's pull requests are more than GitHub gave, so some are missing here."

    Examples:
      | gives                               |
      | says there are 101 pull requests    |
      | says its search is incomplete       |

  Scenario: Without a nightly that names its branches, nothing is asked of GitHub
    Given no fleet run names its branches
    When the engine looks
    Then GitHub was asked nothing
    And nothing is said to be wrong

  Scenario Outline: What was read last stands while a source can't be read
    Given the board grades "shop" overall "C"
      | subject  | letter | start      | steps |
      | quality  | A      | Start at A |       |
      | security | A      | Start at A |       |
      | delivery | C      | Start at A |       |
    And the nightly's run 7 is "completed", with these jobs
      | job                     | status    | conclusion |
      | update (Sustenaut/shop) | completed | failure    |
    And these pull requests are open
      | repository | number | title | by  |
      | shop       | 12     | It    | Bot |
    When the engine looks
    And <source> can't be read
    And the engine looks 5 minutes later
    Then "shop" still has its grades, its failed job and its pull request
    And it is said that "<said> could not be read (RuntimeError)."
    When everything can be read
    And the engine looks 1 minute later
    Then nothing is said to be wrong

    Examples:
      | source             | said                        |
      | the board          | The board's grades          |
      | the nightly's runs | The nightly's last run      |
      | the search         | The nightly's pull requests |
