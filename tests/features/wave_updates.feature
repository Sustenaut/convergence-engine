Feature: Version updates between the tiers of a release wave
  When a tier is out, the packages that waited for it move to the versions just released, before their own
  turn. The engine starts one run for that in release-controlplane, waits for its answer, and checks each
  merge itself (wave_changes.feature). The person's approval at Start covers these updates by name, and no
  other change that is merged meanwhile.

  Background:
    Given pubrules' release workflow runs at v0.60.0 on pubrules' main
    And release-controlplane's wave run 5555 runs pubrules' release-wave workflow
    And base, middle, which needs base, and apart are due, and enrol "schryer"
    And "schryer" is the only member of the release squad
    And the engine takes whole waves, with version updates between the tiers

  Rule: What may be updated is asked, and approved with the list

    Scenario: The question says that updates are covered
      When I ask what the wave would release
      Then it says "Version updates between the tiers are covered too: one moves a package that waits to the versions this wave has just released, once its checks pass."
      And it says "Each is released as its main is now. Anything else that is merged into one before its turn takes it out of this wave."

    Scenario: The SHA-256 that is approved is of the list and the processes
      Given I started the wave
      When the run looks at the list
      Then its SHA-256 is of the list and the processes together

    Scenario: pubrules shows whoever approves the list everything an update may touch
      Given I started the wave
      When the run looks at the list
      Then pubrules shows the list, with every file an update may touch

  Rule: One run updates everything that waited for what is out

    Scenario: It is started when the next tier begins, and the tier waits for it
      Given tier 1 is out, and middle waited for base
      When tier 2 begins
      Then the run is told to wait
      And GitHub was asked once to update middle from its approved commit, base being at 1.0.1
      And the journal held the update before that
      And the wave is "running": "Tier 2 of 2: moving its packages to the new versions"
      And middle is shown "running", saying "moving to the versions this wave released"
      When tier 2 begins
      Then GitHub was asked once to update middle from its approved commit, base being at 1.0.1

    Scenario: No tier is opened meanwhile
      Given tier 1 is out, and middle waited for base
      And tier 2 began
      When tier 2 posts middle
      Then the engine refuses the run with 409 "an-update-is-under-way"

    Scenario Outline: None is started when <what>
      Given <given>
      When tier 2 begins
      Then the run is told to go on
      And no update was started
      When tier 2 begins
      Then no update was started

      Examples:
        | what                                    | given                                                        |
        | pubfleet doesn't say what it waited for | tier 1 is out, and middle waited for nothing it names        |
        | what it waited for isn't out            | tier 1 is out but for base, and middle waited for base       |
        | it is the engine's own repository       | tier 1 is out, and middle is the engine and waited for base  |
        | an experiment unplugs an integration    | tier 1 is out, and middle is the integrations, one unplugged |
        | an experiment is about to               | tier 1 is out, and middle is the integrations, one queued to be unplugged |
        | GitHub doesn't show the integrations' runs | tier 1 is out, and middle is the integrations, with no runs to see |

    Scenario: The integrations are updated while no experiment runs there
      Given tier 1 is out, and middle is the integrations, none unplugged
      When tier 2 begins
      Then the run is told to wait

    Scenario: Nothing is decided while the tier before isn't done
      Given tier 1 is posted but not done, and middle waited for base
      When tier 2 begins
      Then no update was started
      When tier 1 is done
      And tier 2 begins
      Then the run is told to wait

    Scenario: The first tier has nothing to update
      Given I started the wave
      And "schryer" approved the run
      And the approve job approved the list
      When tier 1 begins
      Then the run is told to go on
      And no update was started

    Scenario: A stopped wave updates nothing
      Given tier 1 is out, and middle waited for base
      And I pressed Stop
      When tier 2 begins
      Then no update was started

    Scenario: One the journal refuses isn't started, and is asked for again
      Given tier 1 is out, and middle waited for base
      And the wave's journal refuses a row
      When tier 2 begins
      Then the engine refuses the run with 503 "journal-refused"
      And no update was started

    Scenario Outline: A list of what is needed that <what> is refused
      Given I started the wave
      And "schryer" approved the run
      And the approve job approved the list
      When the plan of tier 1 holds middle for <needs>
      Then the engine refuses the run with 400 "not-a-tier"

      Examples:
        | what                | needs         |
        | is no list          | "a word"      |
        | names no repository | ["base"]      |

  Rule: Its answer is checked, and says what goes in the next tier

    Scenario: A right merge is the commit that is released
      Given tier 1 is out, and middle waited for base
      And tier 2 began
      When the update says middle is merged
      And tier 2 begins
      Then the run is told to go on
      And middle is at the merge
      And middle is shown "waiting", saying "moved to new versions in #7: base 1.0.0 -> 1.0.1; with packages of others: parse 1.20.2 -> 1.21.0; released without a wheel: Sustenaut/base 1.0.1"
      When the plan of tier 2 has middle at the merge
      Then the tier releases middle, at the merge

    Scenario: After an update the approved commit isn't released any more
      Given tier 1 is out, and middle waited for base
      And tier 2 began
      And the update said middle is merged
      When tier 2 posts middle
      Then the engine refuses the run with 403 "not-the-approved-commit"

    Scenario Outline: When the update says middle is <outcome>, it is <became>
      Given tier 1 is out, and middle waited for base
      And tier 2 began
      When the update says middle is <outcome>
      Then the update's answer is taken
      And middle is "<became>" in the wave, since "<why>"

      Examples:
        | outcome                    | became   | why                                                             |
        | nothing                    | waiting  | needs base                                                      |
        | late                       | waiting  | needs base                                                      |
        | red                        | left-out | its checks fail with the new versions: CI failed                |
        | merged, but by a person    | left-out | its version update is not taken: schryer merged it              |
        | merged, but with a file of an odd shape | left-out | its version update is not taken: a changed file can't be understood |
        | nowhere in its answer      | waiting  | needs base                                                      |

    Scenario: The same answer twice changes nothing
      Given tier 1 is out, and middle waited for base
      And tier 2 began
      And the update said middle is merged
      When the update says middle is red
      Then the update's answer is taken
      And middle is at the merge

    Scenario: Of two answers at once one counts
      Given tier 1 is out, and middle waited for base
      And tier 2 began
      When the update says middle is merged, and is given up while GitHub is asked
      Then the update's answer is taken
      And middle is "waiting" in the wave, since "needs base"

    Scenario Outline: It is asked again when <what>
      Given tier 1 is out, and middle waited for base
      And tier 2 began
      And <what>
      When the update says middle is merged
      Then the engine refuses the run with 503 "<reason>"
      And middle is at its approved commit
      And the update is still under way

      Examples:
        | what                             | reason             |
        | GitHub doesn't show the merge    | github-unavailable |
        | the wave's journal refuses a row | journal-refused    |

    Scenario Outline: An answer from <who> is refused
      Given tier 1 is out, and middle waited for base
      And tier 2 began
      When the update says middle is merged, from <who>
      Then the engine refuses the run with <status> "<reason>"

      Examples:
        | who                          | status | reason                |
        | another run                  | 403    | not-your-update       |
        | the wave's own run           | 403    | not-your-update       |
        | a branch                     | 403    | not-your-update       |
        | another workflow of the controlplane | 403 | not-your-update   |
        | an environment               | 403    | not-your-update       |
        | another workflow of pubfleet | 403    | not-pubrules-workflow |
        | its second attempt           | 409    | start-a-fresh-run     |

    Scenario Outline: An answer <what> is refused
      Given tier 1 is out, and middle waited for base
      And tier 2 began
      When the update's answer is <what>
      Then the engine refuses the run with <status> "<reason>"

      Examples:
        | what                        | status | reason        |
        | a word                      | 400    | not-an-update |
        | of another tier             | 400    | not-an-update |
        | with an outcome of its own  | 400    | not-an-update |
        | about middle twice          | 400    | not-an-update |
        | about a package not updated | 403    | not-asked-for |

    Scenario: An engine without whole waves takes no answer
      Given the engine takes no whole waves
      When an answer is posted to that engine
      Then the engine refuses the run with 503 "no-waves"

    Scenario: An answer about a wave nobody knows is refused
      When an answer about another wave is posted
      Then the engine refuses the run with 403 "not-your-update"

  Rule: An update that doesn't answer holds the wave for a while only

    Scenario: A restarted engine finds the run again and takes its answer
      Given tier 1 is out, and middle waited for base
      And GitHub's answer to the update's start is lost
      And tier 2 began
      And the engine started again
      And GitHub shows the update's run
      When the update says middle is merged
      Then the update's answer is taken
      And middle is at the merge

    Scenario Outline: It is given up when <what>, and the package goes on as it is
      Given tier 1 is out, and middle waited for base
      And <start>
      And tier 2 began
      When <what>
      And the engine looks
      Then middle is "waiting" in the wave, since "needs base"
      And the update was given up: "<why>"
      When tier 2 begins
      Then the run is told to go on

      Examples:
        | what                                    | start                                             | why                                                |
        | the update's run ends as "cancelled"    | the update may take its time                      | its run on GitHub ended without an answer: cancelled |
        | the update's run is gone                | the update may take its time                      | its run on GitHub ended without an answer: gone     |
        | 91 minutes pass                         | the update may take its time                      | it took too long                                    |
        | 11 minutes pass                         | GitHub's answer to the update's start is lost     | no run of it was found on GitHub                    |
        | 1 minutes pass                          | GitHub refuses the update's start                 | GitHub answered 422                                 |

    Scenario: One that took too long is cancelled, whether or not GitHub does it
      Given tier 1 is out, and middle waited for base
      And tier 2 began
      And GitHub doesn't cancel the update
      When 91 minutes pass
      And the engine looks
      Then the update was given up: "it took too long"
      And GitHub was asked to cancel the update

    Scenario Outline: One of a wave that <what> is cancelled
      Given tier 1 is out, and middle waited for base
      And tier 2 began
      When <event>
      And the engine looks
      Then the update was given up: "<why>"
      And GitHub was asked to cancel the update

      Examples:
        | what       | event                        | why                                     |
        | is stopped | I press Stop                 | the wave takes no more: it was stopped  |
        | has ended  | the wave's own run ends      | the wave takes no more: its run ended   |

    Scenario: An ended wave's update is cancelled once GitHub shows its run
      Given tier 1 is out, and middle waited for base
      And GitHub's answer to the update's start is lost
      And tier 2 began
      When the wave's own run ends
      And the engine looks
      Then the update is still under way
      When GitHub shows the update's run
      And the engine looks
      Then the update was given up: "the wave takes no more: its run ended"
      And GitHub was asked to cancel the update

    Scenario: Stop holds though GitHub doesn't show the update's run
      Given tier 1 is out, and middle waited for base
      And GitHub's answer to the update's start is lost
      And tier 2 began
      And GitHub doesn't show the runs of updates
      When I press Stop
      Then the update is still under way

    Scenario: It is followed while it runs
      Given tier 1 is out, and middle waited for base
      And tier 2 began
      When 10 minutes pass
      And the engine looks
      Then the update is still under way

    Scenario: A run GitHub doesn't show yet is waited for
      Given tier 1 is out, and middle waited for base
      And GitHub's answer to the update's start is lost
      And tier 2 began
      When 1 minutes pass
      And the engine looks
      Then the update is still under way

    Scenario: What is given up is so even when the journal refuses it
      Given tier 1 is out, and middle waited for base
      And tier 2 began
      And the wave's journal refuses a row
      When the update's run is gone
      And the engine looks
      Then the update was given up: "its run on GitHub ended without an answer: gone"
