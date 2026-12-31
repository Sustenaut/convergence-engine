Feature: Changing what is switched on for a repository, from the console
  One job changes a repository's entry in state.json by a pull request that merges itself. The person
  is shown the exact change, and their start is the approval of that change and no other.

  Background:
    Given release-state's state.json has these repositories
      | name | project | on                   |
      | shop | store   | board protect govern |
      | tool |         | board                |

  Rule: The person sees the exact change first

    Scenario: The form opens with what each repository has now
      When the console lists the jobs
      Then "Change a repository's settings" opens with "store, on, on, on, off" for "shop"
      And "Change a repository's settings" opens with "-, on, off, off, off" for "tool"

    Scenario Outline: Each thing that changes is named, and what else it means
      When a person asks to change "<name>": <values>
      Then they are shown "<lines>"
      And they are told "<note>"

      Examples:
        | name | values                       | lines                                                                   | note                                 |
        | tool | project=store                | Project: none → store                                                   | It merges itself once its checks pass |
        | shop | project=-                    | Project: store → none                                                   | It merges itself once its checks pass |
        | shop | project=+ name=sites         | Project: store → sites                                                  | It merges itself once its checks pass |
        | shop | queue=on                     | Update merged by the nightly: off → on                                  | then happens without anyone          |
        | shop | govern=off                   | Updated by the nightly: on → off                                        | no security fixes by itself          |
        | shop | protect=off board=off        | Graded on the board: on → off, Main is protected: on → off              | removes no rule that is on GitHub    |

    Scenario Outline: What can't be asked is refused, and says why
      Given <given>
      When a person asks to change "<name>": <values>
      Then it is refused: "<why>"

      Examples:
        | given                                     | name | values              | why                                          |
        | nothing else                              | shop | board=on            | nothing would change                         |
        | nothing else                              | shop | project=+           | give it a name                               |
        | nothing else                              | shop | name=sites          | Choose “A new one”                           |
        | nothing else                              | shop | project=+ name=A!   | small letters, digits and dashes             |
        | nothing else                              | shop | project=other       | Project: choose one of                       |
        | GitHub gives no files                     | shop | board=off           | GitHub did not give state.json               |
        | "shop" was taken off the file since       | shop | board=off           | shop is in no state.json any more            |
        | the file has a key that pubfleet refuses  | shop | board=off           | The file would not be sound: odd             |
        | "tool" has no protect block               | tool | protect=on          | Main can't be protected:                     |
        | merging "shop" applies Terraform          | shop | queue=on            | applies Terraform, which is left to a person |
        | merging "shop" applies Terraform, and it has no pubrules.json | shop | queue=on | applies Terraform, which is left to a person |
        | the engine has not read "shop"            | shop | queue=on            | What a merge does in shop is not read yet    |
        | GitHub gives no pubrules.json             | tool | protect=on          | GitHub did not give its pubrules.json        |

    Scenario: Before the file is read, the job says so
      Given the engine has not read the file
      When the console lists the jobs
      Then "Change a repository's settings" is blocked: "could not be read"
      When a person asks to change "shop": board=off
      Then it is refused: "could not be read"

    Scenario: Only this job has a question to ask for
      When a person asks for the question of "window.open"
      Then there is none

  Rule: The start opens one pull request with that change alone

    Scenario: The pull request
      When a person changes "shop": queue=on project=-
      Then the pull request changes only "shop", to '{"board": true, "protect": true, "govern": true, "queue": true, "deploy": true, "variables": {"A": "1"}}'
      And its title is "settings of shop: Project: store → none; Update merged by the nightly: off → on"
      And its reason notifies nobody
      And the run is "running": "Its pull request is open: it merges once its checks pass"
      And the run says who asked and why

    Scenario: A start after someone else changed it is refused
      Given a person was shown the change of "shop": queue=on
      And someone else changed "shop" on GitHub
      When they start it
      Then it is refused: "are not the ones you were shown"
      And no pull request was opened

    Scenario: One change of a repository at a time
      Given a person changed "shop": queue=on
      When a person asks and starts to change "shop": board=off
      Then it is refused: "A change of the settings of shop is under way"

    Scenario: A start the journal refuses opens nothing
      Given the journal refuses every row
      When a person asks and starts to change "shop": queue=on
      Then it is refused: "The journal refused it: nothing was changed"
      And no pull request was opened

    Scenario: A pull request the journal can't keep is closed, and opened again later
      Given the journal refuses the 2nd row
      When a person changes "shop": queue=on
      Then the pull request is closed
      And the run is "asked": "Waits for another change of the same file"
      When the engine takes a step
      Then the run is "running": "Its pull request is open: it merges once its checks pass"

    Scenario: Main that moves as it is opened is looked at again
      Given main moves while the pull request is opened
      When a person changes "shop": queue=on
      Then the run is "asked": "Waits for another change of the same file"
      When the engine takes a step
      Then the run is "running": "Its pull request is open: it merges once its checks pass"

  Rule: It merges itself, and only what was confirmed

    Background:
      Given a person changed "shop": queue=on

    Scenario: Once its checks passed
      When the engine takes a step
      Then the run is "running": "Its pull request is open: it merges once its checks pass"
      Given the check "state / valid" ended "success" and GitHub shows it clean
      When the engine takes a step
      Then the run is "done": "Changed"
      And state.json is read again at once
      And an access change may start

    Scenario: Clean is not enough while the file's own check was not seen
      Given the check "integrations / scan" ended "success" and GitHub shows it clean
      When the engine takes a step
      Then the run is "running": "Its pull request is open: it merges once its checks pass"
      And nothing was merged

    Scenario Outline: What is not the confirmed change is closed, not merged
      Given the check "state / valid" ended "success" and GitHub shows it clean
      And <given>
      When the engine takes a step
      Then the run is "failed": "Failed"
      And it says "<why>"
      And nothing was merged
      And the pull request is closed

      Examples:
        | given                                         | why                                          |
        | someone pushed another setting to it          | it is not the change that was confirmed      |
        | someone else changed "shop" on GitHub         | someone else changed the settings of shop on main    |

    Scenario: A red check
      Given the check "state / valid" ended "failure" and GitHub shows it blocked
      When the engine takes a step
      Then the run is "failed": "Failed"
      And it says "Nothing was changed: checks failed: state / valid"

    Scenario Outline: Of two runs of the check, a red one counts
      Given the check "state / valid" ended "<first>" and GitHub shows it clean
      And the check "state / valid" ended "<second>" too
      When the engine takes a step
      Then the run is "failed": "Failed"
      And nothing was merged

      Examples:
        | first   | second  |
        | failure | success |
        | success | failure |

    Scenario: A step GitHub does not answer is taken again
      Given GitHub gives no files
      When the engine takes a step
      Then the run is "running": "Its pull request is open: it merges once its checks pass"

    Scenario: Someone closes it on GitHub
      Given the pull request was closed on GitHub
      When the engine takes a step
      Then the run is "stopped": "Cancelled"
      And it says "Its pull request was closed on GitHub."

    Scenario: A new engine goes on with it, and still holds the file
      When the engine starts anew
      Then an access change is refused: "is changing the settings of shop"
      Given the check "state / valid" ended "success" and GitHub shows it clean
      When the engine takes a step
      Then the run is "done": "Changed"

    Scenario: A new engine holds the file, though a removal waits in line for it
      Given a removal waits in line for the file
      When the engine starts anew
      And the access changes take a step
      Then an access change is refused: "is changing the settings of shop"
      And the removal still waits

  Rule: Cancel

    Scenario: Until it is merged
      Given a person changed "shop": queue=on
      When the person cancels it
      Then the run is "running": "Cancelling: its pull request is being closed"
      When the engine takes a step
      Then the run is "stopped": "Cancelled"
      And the pull request is closed
      And an access change may start

    Scenario: One that was merged before the cancel came
      Given a person changed "shop": queue=on
      And someone merged it on GitHub
      When the person cancels it
      Then the run is "done": "Changed"
      And it says "It was merged before the cancel came."
      When the person cancels it
      Then it is refused: "can't be asked that now"

    Scenario: One merged as the button was pressed
      Given a person changed "shop": queue=on
      And someone merged it on GitHub
      When the engine takes a step
      Then a cancel that comes late is refused: "It is merged already"

    Scenario: One that waits
      Given an access change is under way
      And a person changed "shop": queue=on
      When the person cancels it
      Then the run is "stopped": "Cancelled"
      And no pull request was opened

    Scenario: A cancel the journal refuses
      Given a person changed "shop": queue=on
      And the journal refuses every row
      When the person cancels it
      Then it is refused: "The journal refused it: nothing was cancelled"

    Scenario: One that takes too long is cancelled by the engine
      Given a person changed "shop": queue=on
      And 31 minutes pass
      When the engine takes a step
      And the engine takes a step
      Then the run is "stopped": "Cancelled"
      And it says "Not merged within 30 minutes."

  Rule: One change of the file at a time

    Scenario: It waits for an access change
      Given an access change is under way
      When a person changes "shop": queue=on
      Then the run is "asked": "Waits for another change of the same file"
      Given the access change has ended
      When the engine takes a step
      Then the run is "running": "Its pull request is open: it merges once its checks pass"
      And an access change is refused: "is changing the settings of shop"

    Scenario: A start does not wait for an access change's walk
      Given an access change is being walked
      When a person changes "shop": queue=on
      Then the run is "asked": "Waits for another change of the same file"

    Scenario: The file is not free for too long
      Given an access change is under way
      And a person changed "shop": queue=on
      And 31 minutes pass
      And the access change has ended
      When the engine takes a step
      Then the run is "stopped": "Cancelled"
      And it says "The file was not free for 30 minutes. Nothing was changed."
      And no pull request was opened

    Scenario: The limit of a pull request counts from when it was opened
      Given an access change is under way
      And a person changed "shop": queue=on
      And 29 minutes pass
      And the access change has ended
      And the engine takes a step
      And 29 minutes pass
      When the engine takes a step
      Then the run is "running": "Its pull request is open: it merges once its checks pass"

    Scenario: A pull request that can't be opened
      Given GitHub opens no pull request
      When a person changes "shop": queue=on
      Then the run is "asked": "Its pull request is not open yet: it is tried again"
      And it says "Its pull request could not be opened: GitHub said 403."
      And an access change may start
      When the engine takes a step
      Then the journal has 2 rows
      Given 31 minutes pass
      When the engine takes a step
      Then the run is "failed": "Failed"
      And it says "GitHub said 403. It was tried for 30 minutes. Nothing was changed."

    Scenario: A second repository's change waits for the first
      Given a person changed "shop": queue=on
      When a person changes "tool": project=store
      Then the run is "asked": "Waits for another change of the same file"
      Given the first one is merged
      When the engine takes a step
      Then the run is "running": "Its pull request is open: it merges once its checks pass"

    Scenario: What it waited for changed the same settings
      Given an access change is under way
      And a person changed "shop": queue=on
      And someone else changed "shop" on GitHub
      And the access change has ended
      When the engine takes a step
      Then the run is "failed": "Failed"
      And it says "Someone else changed the settings of shop first. Nothing was changed."
      And an access change may start

  Rule: Protection is done once it is on GitHub

    Background:
      Given a person changed "tool": protect=on
      And the check "state / valid" ended "success" and GitHub shows it clean
      And the engine takes a step

    Scenario Outline: The apply since the merge says how it went
      Then the run is "running": "Merged: the rules are being put on GitHub"
      And an access change may start
      Given an apply <when> the merge ended "<how>"
      And 1 minutes pass
      When the engine takes a step
      Then the run is "<state>": "<step>"

      Examples:
        | when   | how       | state   | step                                      |
        | after  | success   | done    | Changed                                   |
        | after  | failure   | failed  | Failed                                    |
        | after  | cancelled | running | Merged: the rules are being put on GitHub |
        | before | success   | running | Merged: the rules are being put on GitHub |

    Scenario: A red one is made good by a later one
      Given an apply after the merge ended "failure"
      And 1 minutes pass
      When the engine takes a step
      Then it says "Merged, but the apply ended red, so this rule may be missing on GitHub."
      Given 11 minutes pass
      When the engine takes a step
      Then the run is "failed": "Failed"
      Given an apply after the merge ended "success"
      And 11 minutes pass
      When the engine takes a step
      Then the run is "done": "Changed"

    Scenario: None at all
      Given 61 minutes pass
      When the engine takes a step
      Then it says "Merged, but no apply has ended since"

  Rule: Where private CI runs is chosen the same way

    Background:
      Given state.json runs private CI on "ubuntu-latest", of "sustenaut-ci, ubuntu-latest"

    Scenario: The job says where it runs now, and offers the file's own runners
      When the console lists the jobs
      Then "Choose where private CI runs" says "Now: GitHub's runners (ubuntu-latest)."
      And it offers "sustenaut-ci, ubuntu-latest"

    Scenario: No job without the block
      Given state.json does not say where private CI runs
      When the console lists the jobs
      Then "Choose where private CI runs" is not offered

    Scenario Outline: The person sees the exact change
      Given state.json runs private CI on "<now>", of "sustenaut-ci, ubuntu-latest"
      When a person asks to run private CI on "<runner>"
      Then they are shown "<lines>"
      And they are told "<note>"

      Examples:
        | now           | runner        | lines                                                                                         | note                                |
        | ubuntu-latest | sustenaut-ci  | Where private CI runs: GitHub's runners (ubuntu-latest) → Our own runners (sustenaut-ci)      | One that failed to start needs a re-run |
        | sustenaut-ci  | ubuntu-latest | Where private CI runs: Our own runners (sustenaut-ci) → GitHub's runners (ubuntu-latest)      | no private job starts there         |

    Scenario Outline: What can't be asked is refused
      Given <given>
      When a person asks to run private CI on "<runner>"
      Then it is refused: "<why>"

      Examples:
        | given                                | runner        | why                                      |
        | nothing else                         | ubuntu-latest | nothing would change                     |
        | nothing else                         | macos-latest  | Run them on: choose one of               |
        | "sustenaut-ci" was taken off since   | sustenaut-ci  | does not offer sustenaut-ci any more     |

    Scenario: A start after someone else switched it is refused
      Given a person was shown private CI on "sustenaut-ci"
      And someone else changed where private CI runs
      When they start it
      Then it is refused: "Where private CI runs is not what you were shown"

    Scenario: One pull request that changes that alone, done once it is applied
      Given a person switched private CI to "sustenaut-ci"
      Then the pull request changes only where private CI runs, to "sustenaut-ci"
      And its title is "Where private CI runs: GitHub's runners (ubuntu-latest) → Our own runners (sustenaut-ci)"
      Given the check "state / valid" ended "success" and GitHub shows it clean
      When the engine takes a step
      Then the run is "running": "Merged: it is being set on GitHub"
      Given a daily apply after the merge ended "success"
      And 1 minutes pass
      When the engine takes a step
      Then the run is "running": "Merged: it is being set on GitHub"
      Given an apply after the merge ended "success"
      And 1 minutes pass
      When the engine takes a step
      Then the run is "done": "Changed"

    Scenario: An apply that ends red says what to do
      Given a person switched private CI to "sustenaut-ci"
      And the check "state / valid" ended "success" and GitHub shows it clean
      And the engine takes a step
      And an apply after the merge ended "failure"
      And 1 minutes pass
      When the engine takes a step
      Then the run is "failed": "Failed"
      And it says "so jobs may still start where they did. Re-run it on GitHub."

    Scenario: What else was pushed to it is not merged
      Given a person switched private CI to "sustenaut-ci"
      And someone pushed another setting to it
      And the check "state / valid" ended "success" and GitHub shows it clean
      When the engine takes a step
      Then the run is "failed": "Failed"
      And it says "it is not the change that was confirmed"
      And nothing was merged

    Scenario: A repository's settings wait for it
      Given a person switched private CI to "sustenaut-ci"
      When a person changes "shop": queue=on
      Then the run is "asked": "Waits for another change of the same file"
