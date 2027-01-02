Feature: Everything that is due, tier after tier, on one approval
  A person starts the wave in the console. The engine makes the list of what is due from each main as it
  is then, journals it, and starts release-controlplane's whole-wave run. GitHub's one approval of that
  run, by a member of the release squad, covers the list. The run's tiers then release it, one after the
  other: each package once, at the commit that was approved, and nothing that isn't on the list.

  Background:
    Given pubrules' release workflow runs at v0.60.0 on pubrules' main
    And release-controlplane's wave run 5555 runs pubrules' release-wave workflow
    And base, middle, which needs base, and apart are due, and enrol "schryer"
    And "schryer" is the only member of the release squad
    And the engine takes whole waves

  Rule: The start says what goes, and starts exactly that

    Scenario: The question names every package, tier by tier, the biggest changes first
      When I ask what the wave would release
      Then the question is "Release 3 packages, signed with your key?"
      And tier 1 is "apart (breaking), base (fix)"
      And tier 2 is "middle (new)"
      And of middle it shows "added: Carts, fixed: One bug less"

    Scenario: The console offers everything as one wave, and one package alone
      When I look at the console's jobs
      Then the console offers one package of "apart, base, middle" alone

    Scenario: The start journals the list, then starts the run with its id and SHA-256
      When I start the wave
      Then the wave is "waiting": "Waits for approval on GitHub"
      And GitHub was asked once to start whole-wave.yml on main, with the wave's id and SHA-256
      And the journal held the wave before that

    Scenario Outline: It doesn't start when <what>
      Given I was asked about the wave
      And <what>
      When I press Start
      Then the start is refused with "<why>"
      And no run was started

      Examples:
        | what                              | why                                                              |
        | another package became due        | What is due is not what you were shown. Look at it again.        |
        | main of apart moved               | What is due is not what you were shown. Look at it again.        |
        | nothing is due any more           | Nothing is due                                                   |
        | a repository can't be read        | Sustenaut/apart could not be read (HTTPError).                   |
        | the nightly is running            | The nightly is running. Wait for it to end.                      |
        | someone started the nightly on GitHub | GitHub shows a run of the nightly. Wait for it to end.       |
        | GitHub doesn't show its runs      | GitHub could not be read: nothing was started                    |
        | the wave's journal refuses a row  | The journal refused it: nothing was started                      |

    Scenario Outline: GitHub's no to the start ends the wave
      Given <what>
      When I start the wave
      Then the start is refused with "<why>"
      And no wave is open

      Examples:
        | what                                | why                                                          |
        | GitHub answers the start with 422   | GitHub did not start it: GitHub answered 422                 |
        | the App may not start workflows     | GitHub did not start it: the engine's App may not start it   |

    Scenario: While one is open no other starts, nor the nightly, nor a release of one package
      Given I started the wave
      When I start the wave
      Then the start is refused with "A release wave is going"
      And the nightly can't start, and neither can a release of one package
      But another fleet run can
      When I look at the console's jobs
      Then the console offers one package of "apart, base, middle" alone, but not now: "A release wave is going. Press Stop after this tier on it first, if this can't wait."

    Scenario: A start whose answer was lost finds its run by the wave's name
      Given GitHub's answer to the start is lost
      And I started the wave
      Then the wave is "asked": "GitHub is starting it"
      When GitHub shows its run, and later another with the same name
      And the engine looks
      Then the wave is "waiting": "Waits for approval on GitHub"
      And the run of the wave is 5555

    Scenario: A start that GitHub never ran ends after ten minutes
      Given GitHub's answer to the start is lost
      And I started the wave
      When 11 minutes pass
      And the engine looks
      Then the wave is "stopped": "Not released", since "no run of it was found on GitHub"

    Scenario: A start GitHub ran but didn't tell of is found when its run asks
      Given GitHub's answer to the start is lost
      And I started the wave
      When GitHub shows its run, and later another with the same name
      And the run looks at the list
      Then it is the list that was journaled
      And the run of the wave is 5555

    Scenario: There is no question while a repository can't be read
      Given a repository can't be read
      When I ask for the question
      Then the start is refused with "Sustenaut/apart could not be read (HTTPError)."

    Scenario: There is no question once a fresh look finds nothing due
      Given all of it was released a moment ago
      When I ask for the question
      Then the start is refused with "Nothing is due"

    Scenario: With packages that wait for each other, it says so, not that nothing is due
      Given base needs middle too, and apart needs base
      When I ask for the question
      Then the start is refused with "3 packages are due, but none can go first: base and middle wait for each other."

    Scenario: Of two starts at the same moment, one is taken
      Given I started the wave
      When a second start with the same list comes in at the same moment
      Then that is refused with "A release wave is going"

    Scenario: The twenty newest waves are kept
      Given 20 waves went before
      When I start the wave
      Then 20 waves are known, and the oldest is not

    Scenario: A wave in the journal that can't be read is passed over
      Given the journal holds a wave with no rows
      When the engine starts again
      Then no wave is open

  Rule: One approval, by the person who starts it

    Scenario: The start leads to GitHub, and the approval is given once the run waits for it
      Given the engine has the approvals App for whole waves
      And GitHub waits for the approval only at the third look
      When I start the wave
      Then I am sent to GitHub
      When GitHub sends me back to the wave
      Then my approval of it is "approved"
      And GitHub was given one approval, for the environment release-wave of run 5555
      And the wave is "running": "Approved by schryer: GitHub is starting the release"

    Scenario: An approval that GitHub isn't ready for has its own button on the wave
      Given the engine has the approvals App for whole waves
      And GitHub never waits for the approval
      When I start the wave
      And GitHub sends me back to the wave
      Then my approval of it is "refused"
      And the wave can be asked to "approve, stop"

    Scenario: A start whose approval can't be begun leaves the button on the wave
      Given the engine has the approvals App for whole waves
      And GitHub doesn't show the controlplane
      When I start the wave
      Then I am not sent to GitHub
      And the wave can be asked to "approve, stop"

    Scenario: The approve job may ask again when GitHub doesn't say who is in the squad
      Given I started the wave
      And "schryer" approved the run
      And GitHub doesn't say who is in the squad
      When the approve job approves the list
      Then the engine refuses the run with 503 "github-unavailable"
      When that is over
      And the approve job approves the list
      Then the run is told the wave is "approved", and to go on

    Scenario: A run that ends before its approval ends the wave
      Given I started the wave
      When the run ends on GitHub as "cancelled"
      And the engine looks
      Then the wave is "stopped": "Not released", since "its run on GitHub ended before it was approved: cancelled"
      When the engine looks
      Then no wave is open

    Scenario: What happened stands when the journal doesn't take it
      Given I started the wave
      And the wave's journal refuses a row
      When the run ends on GitHub as "cancelled"
      And the engine looks
      Then no wave is open

    Scenario: The approve job brings the approval, for the whole list
      Given I started the wave
      And "schryer" approved the run
      When the approve job approves the list
      Then the run is told the wave is "approved", and to go on
      And the journal says "schryer" approved it
      And no release was made of it yet

    Scenario Outline: An approve job that isn't this wave's is refused
      Given I started the wave
      And "schryer" approved the run
      When the approve job approves the list with <changed>
      Then the engine refuses the run with <status> "<reason>"

      Examples:
        | changed                       | status | reason                |
        | the run 6666                  | 403    | not-your-wave         |
        | another SHA-256               | 403    | not-the-planned-wave  |
        | no environment                | 403    | not-this-environment  |
        | attempt 2                     | 409    | start-a-fresh-run     |
        | the one-tier workflow         | 403    | not-pubrules-workflow |

    Scenario: A wave that nobody in the squad approved is refused
      Given I started the wave
      When the approve job approves the list
      Then the run is told the wave is "refused", and to stop

    Scenario: A wave that nobody approves within an hour ends, and its run is cancelled
      Given I started the wave
      When 61 minutes pass
      And the engine looks
      Then the wave is "stopped": "Not released", since "nobody approved it within an hour"
      And its run was cancelled on GitHub
      And "schryer" approved the run
      When the approve job approves the list
      Then the run is told the wave is "ended", and to stop

    Scenario: An approval at the last minute is not cancelled
      Given I started the wave
      And "schryer" approved the run
      When 61 minutes pass
      And the engine looks
      Then the wave is "waiting": "Waits for approval on GitHub"

    Scenario: An approval that no job brought in another hour is given up
      Given I started the wave
      And "schryer" approved the run
      When 121 minutes pass
      And the engine looks
      Then the wave is "stopped": "Not released", since "nobody approved it within an hour"

  Rule: The tiers release the list, and only that

    Background:
      Given I started the wave
      And "schryer" approved the run
      And the approve job approved the list

    Scenario: Tier after tier, each package once, on the one approval
      When tier 1 posts apart and base, with middle held
      Then the tier releases apart and base for "schryer", at their approved commits
      And the wave is "running": "Tier 1 of 2: releasing"
      When a cut leg beside the plan job of tier 1 looks at the release of base
      Then it is given the cut
      When tier 1 found all of it out
      And tier 2 posts middle
      Then the tier releases middle for "schryer", at their approved commits
      When tier 2 found all of it out
      And tier 3 posts nothing
      Then the run is told the wave is "done", and to stop
      And the wave is "done": "Ended: 3 of 3 released"
      And GitHub's approval was given once

    Scenario: A tier that asks again gets the same tier
      Given tier 1 posted apart and base, with middle held
      When tier 1 posts apart and base, with middle held
      Then 2 releases were made

    Scenario: A tier whose releases GitHub interrupted goes on where it was
      Given GitHub doesn't say where main of base is
      When tier 1 posts apart and base, with middle held
      Then the engine refuses the run with 503 "github-unavailable"
      When GitHub answers again
      And tier 1 posts apart and base, with middle held
      Then the tier releases apart and base for "schryer", at their approved commits
      And 2 releases were made

    Scenario Outline: A plan with a package out may be posted again when <what>
      Given <what>
      When tier 1 posts apart, with base out as "moved"
      Then the engine refuses the run with 503 "<reason>"
      And 0 releases were made
      When that is over
      And tier 1 posts apart, with base out as "moved"
      Then the tier releases apart for "schryer", at their approved commits
      And 1 release was made

      Examples:
        | what                                   | reason             |
        | GitHub doesn't say who is in the squad  | github-unavailable |
        | the wave's journal refuses a row       | journal-refused    |

    Scenario: A long reason is cut short, and stops nobody
      When tier 1 posts apart, with base out for 5000 letters of reasons
      Then the tier releases apart for "schryer", at their approved commits
      And the reason kept for base has 300 letters

    Scenario: A cut that died is over once its tier's done job has spoken
      Given tier 1 posted apart and base, with middle held
      And the cut of base is under way
      When tier 1 ends without a word of what it found
      Then the release of base is "failed", since "its cut ended without a bundle"

    Scenario: One that is merging still when its tier ends counts as failed
      Given tier 1 posted apart and base, with middle held
      And the pull request of base is open
      When tier 1 ends without a word of what it found
      Then the run is told base is "failed" and middle is "waiting"

    Scenario: One that failed twice today is not tried a third time
      Given the release of base failed twice today
      When tier 1 posts apart and base, with middle held
      Then the tier releases apart for "schryer", at their approved commits
      And the run is told base is "left-out" and middle is "waiting"

    Scenario: The first version of a package is no bigger step
      Given base had no version when the wave started
      When tier 1 posts base as version 1.0.0
      Then base is "waiting" in the wave

    Scenario: A tier the engine has forgotten is followed by none
      Given tier 1 posted apart and base, with middle held
      And the engine lost what it knew of that tier
      When tier 1 posts apart and base, with middle held
      Then nothing is opened
      And the run is told the wave is "approved", and to stop

    Scenario Outline: A tier that isn't of the approved run and list is refused
      When tier 1 posts <posted>
      Then the engine refuses the run with <status> "<reason>"
      And 0 releases were made

      Examples:
        | posted                                    | status | reason                         |
        | base from the run 6666                    | 403    | not-your-wave                  |
        | base from the approve job's own workflow  | 403    | not-pubrules-workflow          |
        | base from another tag of the workflow     | 403    | not-a-tier-of-the-approved-run |
        | base from an environment                  | 403    | not-a-tier-of-the-approved-run |
        | base at another commit                    | 403    | not-the-approved-commit        |
        | a package that isn't on the list          | 403    | not-on-the-list                |
        | base twice                                | 400    | not-a-tier                     |
        | a word instead of packages                | 400    | not-a-tier                     |
        | base out for no reason                    | 400    | not-a-tier                     |
        | base as tier 2                            | 409    | not-the-next-tier              |
        | base as tier 9                            | 400    | not-a-tier                     |
        | base without a plan SHA-256               | 400    | not-a-tier                     |
        | base out for a reason of its own          | 400    | not-a-tier                     |

    Scenario: A package is tried once
      Given tier 1 posted apart and base, with middle held
      And the release of base failed
      And tier 1 found the rest of it out
      Then the run is told base is "failed" and middle is "waiting"
      When tier 2 posts base
      Then the engine refuses the run with 403 "not-waiting-its-turn"

    Scenario: One that wasn't found on its registry counts as failed
      Given tier 1 posted apart and base, with middle held
      When tier 1 ends without a word of what it found
      Then the run is told base is "failed" and middle is "waiting"
      When tier 2 posts nothing, with middle held
      Then the wave is "failed": "Ended: 0 of 3 released"

    Scenario: One whose main moved at the last moment is left out
      Given main of base moved since
      When tier 1 posts apart and base, with middle held
      Then the tier releases apart for "schryer", at their approved commits
      And the run is told base is "moved" and middle is "waiting"

    Scenario: What a tier's plan says is out stays out
      When tier 1 posts apart, with base out as "moved"
      Then the run is told base is "moved" and middle is "waiting"

    Scenario Outline: A version that is a bigger step than was approved is left out
      When tier 1 posts <package> as version <version>
      Then <package> is "<outcome>" in the wave

      Examples:
        | package | version | outcome  |
        | base    | 1.0.1   | waiting  |
        | base    | 1.1.0   | left-out |
        | base    | 2.0.0   | left-out |
        | base    | odd     | left-out |
        | apart   | 0.3.0   | waiting  |
        | apart   | 1.0.0   | left-out |

    Scenario: An approver who left the squad releases nothing more
      Given "schryer" left the release squad
      When tier 1 posts apart and base, with middle held
      Then the run is told the wave is "ended", and to stop
      And 0 releases were made

    Scenario: A person who left a package's keys doesn't release it
      Given the release.json of base has no key of "schryer" any more
      When tier 1 posts apart and base, with middle held
      Then the tier releases apart for "schryer", at their approved commits
      And the run is told base is "left-out" and middle is "waiting"

    Scenario: Six hours after the approval no other tier starts
      Given 361 minutes passed
      When tier 1 posts apart and base, with middle held
      Then the run is told the wave is "approved", and to stop
      And 0 releases were made

    Scenario: A restarted engine goes on with the wave
      Given tier 1 posted apart and base, with middle held
      And tier 1 found all of it out
      And the engine started again
      When tier 2 posts middle
      Then the tier releases middle for "schryer", at their approved commits

    Scenario: A run that ends early ends the wave with what it did
      Given tier 1 posted apart and base, with middle held
      And tier 1 found all of it out
      When the run ends on GitHub as "failure"
      And the engine looks
      Then the wave is "done": "Ended: 2 of 3 released", since "its run on GitHub ended: failure"
      And middle is shown "stopped", saying "not released: its turn didn't come"

    Scenario: The journal's no to a tier releases nothing
      Given the wave's journal refuses a row
      When tier 1 posts apart and base, with middle held
      Then the engine refuses the run with 503 "journal-refused"
      And 0 releases were made

  Rule: A person can stop it

    Scenario: Before the approval, it ends at once
      Given I started the wave
      When I press Stop on the wave
      Then the wave is "stopped": "Not released", since "stopped by someone@example.org before it was approved"
      And its run was cancelled on GitHub

    Scenario: Before GitHub showed its run, there is nothing to cancel
      Given GitHub's answer to the start is lost
      And I started the wave
      When I press Stop on the wave
      Then the wave is "stopped": "Not released", since "stopped by someone@example.org before it was approved"
      And nothing was cancelled on GitHub

    Scenario: A run that can't be cancelled releases nothing either
      Given I started the wave
      And "schryer" approved the run
      And GitHub doesn't cancel the run
      When I press Stop on the wave
      And the approve job approves the list
      Then the run is told the wave is "ended", and to stop

    Scenario: A Stop that isn't journaled doesn't count
      Given I started the wave
      And the wave's journal refuses a row
      When I try to stop the wave
      Then the stop is refused with "The journal refused it: it goes on"
      And the wave can be asked to "stop"

    Scenario: A second Stop at the same moment changes nothing
      Given I started the wave
      When I press Stop on the wave
      And a second Stop comes in at the same moment
      Then that is refused with "This wave can't be stopped now"

    Scenario: After it, the tier under way is the last
      Given I started the wave
      And "schryer" approved the run
      And the approve job approved the list
      And tier 1 posted apart and base, with middle held
      When I press Stop on the wave
      Then the wave is "running": "Tier 1 of 2: releasing, then it stops"
      And the run is told the wave is "approved", and to stop
      And the wave can be asked to ""
      Given the engine started again
      And tier 1 found all of it out
      When tier 2 posts middle
      Then the run is told the wave is "approved", and to stop
      And 2 releases were made
      When the run ends on GitHub as "success"
      And the engine looks
      Then the wave is "done": "Ended: 2 of 3 released", since "Stopped by someone@example.org"

  Rule: Only the wave's own run reads the list

    Scenario: The run reads it before the approval, to show what is approved
      Given I started the wave
      When the run looks at the list
      Then it is the list that was journaled

    Scenario: No other run does
      Given I started the wave
      When run 6666 looks at the list
      Then the engine refuses the run with 403 "not-your-wave"

    Scenario Outline: An engine without them says so
      Given the engine takes no whole waves
      When <what>
      Then the engine refuses the run with 503 "no-waves"

      Examples:
        | what                                 |
        | the run looks at the list            |
        | an approval is posted to that engine |
        | a tier is posted to that engine      |
