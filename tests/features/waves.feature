Feature: The night's releases in waves, one approval per wave
  pubrules' release-wave workflow runs in release-controlplane. Its plan job posts the next
  wave, which the engine journals; a squad member approves the run's approve job in the
  environment release-wave, and the engine, reading each package's main and release.json
  itself, releases every package that has not moved and enrols the approver. The run's cut
  legs, jobs of the same run, take each release's cut once and cut it on their runners.
  The done job posts what it found of each tag and registry.

  Background:
    Given pubrules' release workflow runs at v0.60.0 on pubrules' main
    And release-controlplane's wave run 5555 runs pubrules' release-wave workflow
    And this engine cuts releases on runners
    And pubrel's main is at the planned commit, and its release.json enrols "Schryer"
    And pubfleet's main is at the planned commit, and its release.json enrols "Schryer"

  # --- the plan -------------------------------------------------------------------------

  Scenario: The plan job's wave is journaled, with the SHA-256 of its rows
    When the plan job posts the wave of pubrel and pubfleet
    Then the answer is 201
    And the wave is "planned", with the SHA-256 of its rows in pubrel's canonical form
    And the wave journal holds the wave "planned", with its run

  Scenario: The same run planning again is told its first wave
    Given the plan job posted the wave of pubrel and pubfleet
    When the plan job posts the wave of pubrel alone
    Then the answer is 201
    And the wave holds pubrel and pubfleet

  Scenario Outline: A wave from anything but the controlplane's wave run is refused
    Given the wave run's token has <changed>
    When the plan job posts the wave of pubrel and pubfleet
    Then the engine refuses with <status> "<reason>"

    Examples:
      | changed                     | status | reason                |
      | another repository          | 403    | not-the-controlplane  |
      | pubrules' release workflow  | 403    | not-pubrules-workflow |
      | the event push              | 403    | wrong-event           |
      | a ref off main              | 403    | not-main              |
      | attempt 2                   | 409    | start-a-fresh-run     |
      | the environment release-wave | 403   | not-the-plan-job      |
      | a sub in the default form   | 403    | not-the-plan-job      |

  Scenario Outline: A wave that is not one is refused
    When the plan job posts <body>
    Then the engine refuses with 400 "<reason>"

    Examples:
      | body                                   | reason                     |
      | no packages                            | not-a-wave                 |
      | a package of another owner             | not-a-wave                 |
      | a package with a short commit          | not-a-wave                 |
      | a package with another key             | not-a-wave                 |
      | two packages of one repository         | one-package-per-repository |
      | a list                                 | not-a-wave                 |

  Scenario: The wave's own run reads it
    Given the plan job posted the wave of pubrel and pubfleet
    When the wave run looks at the wave
    Then the answer is 200
    And the wave holds pubrel and pubfleet
    And the wave is "planned"

  Scenario: Another run may not read the wave
    Given the plan job posted the wave of pubrel and pubfleet
    When run 6666 looks at the wave
    Then the engine refuses with 403 "not-your-wave"

  Scenario: A repository whose releases failed twice in waves today is dropped from the next
    Given two releases of pubrel from waves failed today
    When the plan job posts the wave of pubrel and pubfleet
    Then the answer is 201
    And pubrel is "dropped", saying "failed-twice"
    And pubfleet is "planned"

  # --- the approval ---------------------------------------------------------------------

  Scenario: An approved wave releases each package, cut on the run's runners
    Given the plan job posted the wave of pubrel and pubfleet
    And the wave run's approve job was approved by "Schryer", an active member of package-release-squad
    When the approve job approves the wave's SHA-256
    Then the answer is 200
    And the wave is "approved" by "Schryer"
    And pubrel is "cutting", a release of Sustenaut/pubrel approved at its planned commit, in this run
    And pubfleet is "cutting", a release of Sustenaut/pubfleet approved at its planned commit, in this run
    And the wave journal holds the wave "approved", with its run

  Scenario Outline: The engine reads each package itself, and drops one it cannot release
    Given the plan job posted the wave of pubrel and pubfleet
    And the wave run's approve job was approved by "Schryer", an active member of package-release-squad
    And <trouble>
    When the approve job approves the wave's SHA-256
    Then the answer is 200
    And pubrel is "dropped", saying "<reason>"
    And pubfleet is "cutting", a release of Sustenaut/pubfleet approved at its planned commit, in this run

    Examples:
      | trouble                                            | reason           |
      | pubrel's main moved on since the plan               | moved            |
      | pubrel's release.json enrols only "someone"         | not-enrolled     |
      | pubrel's release.json names the package "pubsign"   | not-this-package |
      | pubrel's release.json is not JSON                   | not-this-package |

  Scenario Outline: The approval must be the wave's, from its run's approve job
    Given the plan job posted the wave of pubrel and pubfleet
    And the wave run's approve job was approved by "Schryer", an active member of package-release-squad
    And the approve job's token has <changed>
    When the approve job approves <sha>
    Then the engine refuses with <status> "<reason>"
    And no release was made

    Examples:
      | changed                          | sha                  | status | reason              |
      | nothing changed                  | another SHA-256      | 403    | not-the-planned-wave |
      | no environment                   | the wave's SHA-256   | 403    | not-this-environment |
      | a sub in the default form        | the wave's SHA-256   | 403    | not-this-environment |
      | the run 6666                     | the wave's SHA-256   | 403    | not-your-wave        |

  Scenario Outline: A wave approved by no one, or by someone outside the squad, is refused
    Given the plan job posted the wave of pubrel and pubfleet
    And <approval>
    When the approve job approves the wave's SHA-256
    Then the answer is 200
    And the wave is "refused", saying "<reason>"
    And no release was made

    Examples:
      | approval                                                                | reason           |
      | nobody approved the wave run                                            | not-one-approval |
      | the wave run's approve job was approved by "Mallory", not in package-release-squad | not-in-squad |
      | the wave run's approve job was rejected by "Schryer"                     | rejected         |

  Scenario: An approved wave approved again is told the wave
    Given the plan job posted the wave of pubrel and pubfleet
    And the wave run's approve job was approved by "Schryer", an active member of package-release-squad
    And the approve job approved the wave's SHA-256
    When the approve job approves the wave's SHA-256
    Then the answer is 200
    And the wave is "approved" by "Schryer"
    And two releases were made

  # --- the cut legs ---------------------------------------------------------------------

  Scenario: A cut leg of the run takes pubrel's cut once, naming the package and its repository
    Given the wave was approved by "Schryer"
    When a cut leg of the run looks at pubrel's release
    Then the answer is 200
    And the answer holds the cut of Sustenaut/pubrel at its planned commit, with the base corpus named
    And a cut leg of the run looks at pubrel's release again, and is told the release alone

  Scenario Outline: Only a job of the approving run with no environment takes the cut
    Given the wave was approved by "Schryer"
    When a cut leg of the run looks at pubrel's release with <changed>
    Then the answer holds no cut

    Examples:
      | changed                     |
      | the environment release-wave |
      | a sub in the default form   |
      | attempt 2                   |
      | another commit              |
      | another pubrules workflow    |

  # --- done -----------------------------------------------------------------------------

  Scenario: The done job's findings end the wave, journaled
    Given the wave was approved by "Schryer"
    When the done job posts that pubrel's tag v0.9.4 is on crates and pubfleet's is not yet on pypi
    Then the answer is 200
    And the wave is "done"
    And the repositories of pubfleet and pubrel were looked at again before it was
    And the wave journal holds pubrel found on crates and pubfleet not found on pypi

  Scenario: The done job says every place it looked for a release
    Given the wave was approved by "Schryer"
    When the done job posts that pubrel's tag v0.9.4 is on tag, github-release, crates
    Then the answer is 200
    And the wave is "done"

  Scenario Outline: Only the run's done job, after the approval, says what it found
    Given <before>
    When the done job posts <body>
    Then the engine refuses with <status> "<reason>"

    Examples:
      | before                                       | body                                      | status | reason             |
      | the plan job posted the wave of pubrel and pubfleet | that pubrel's tag v0.9.4 is on crates | 403    | not-the-done-job   |
      | the wave was approved by "Schryer"            | that a repository outside the wave is on crates | 400 | not-what-was-found |
      | the wave was approved by "Schryer"            | that pubrel is on a registry it does not know | 400 | not-what-was-found |
      | the wave was approved by "Schryer"            | that pubrel is on the same place twice    | 400    | not-what-was-found |
      | the wave was approved by "Schryer"            | that pubrel is on places out of order     | 400    | not-what-was-found |
      | the wave was approved by "Schryer"            | that pubrel is on a number                | 400    | not-what-was-found |
      | the wave was approved by "Schryer"            | from the approve job                      | 403    | not-the-done-job   |
      | the wave was approved by "Schryer"            | a list                                    | 400    | not-what-was-found |

  Scenario: The done job posting again is told the wave as it ended
    Given the wave was approved by "Schryer"
    And the done job posted that pubrel's tag v0.9.4 is on crates and pubfleet's is not yet on pypi
    When the done job posts that pubrel's tag v0.9.4 is on crates
    Then the answer is 200
    And the wave is "done"
    And the wave journal holds pubrel found on crates and pubfleet not found on pypi

  # --- shown to a person ------------------------------------------------------------------

  Scenario: A planned wave is shown waiting, with the run where it is approved
    Given the plan job posted the wave of pubrel and pubfleet
    When a person asks what runs
    Then the wave is shown "waiting" at "Waits for approval on GitHub", by "schryer", with its run on GitHub
    And its packages are shown:
      | package         | state   | said |
      | pubrel 0.9.4    | waiting |      |
      | pubfleet 0.13.1 | waiting |      |

  Scenario: An approved wave is shown releasing, with what became of each package
    Given pubrel's main moved on since the plan
    And the wave was approved by "Schryer"
    When a person asks what runs
    Then the wave is shown "running" at "Approved by Schryer: releasing"
    And its packages are shown:
      | package         | state   | said                                                     |
      | pubrel 0.9.4    | stopped | left out: its main moved, so the next wave plans it again |
      | pubfleet 0.13.1 | running | cutting                                                  |

  Scenario: A release that is merged is not called released before its registry has it
    Given the wave was approved by "Schryer"
    And both releases were merged
    When a person asks what runs
    Then the wave is shown "running" at "Approved by Schryer: waiting for the registries"
    And its packages are shown:
      | package         | state   | said                                   |
      | pubrel 0.9.4    | running | merged, its registry not confirmed yet |
      | pubfleet 0.13.1 | running | merged, its registry not confirmed yet |

  Scenario: While one release is merged and another is not, the wave is still releasing
    Given the wave was approved by "Schryer"
    And pubfleet's release was merged
    When a person asks what runs
    Then the wave is shown "running" at "Approved by Schryer: releasing"

  Scenario: A merged release whose run went quiet is not said to be on its way for ever
    Given the wave was approved by "Schryer"
    And both releases were merged
    And 4 hours passed
    When a person asks what runs
    Then the wave is shown "stopped" at "Approved by Schryer: its run never said how it ended"
    And its packages are shown:
      | package         | state   | said                          |
      | pubrel 0.9.4    | stopped | not confirmed on its registry |
      | pubfleet 0.13.1 | stopped | not confirmed on its registry |

  Scenario: A wave whose releases a restart forgot is shown waiting for the registries
    Given the wave was approved by "Schryer"
    And the engine restarted, its releases forgotten
    When a person asks what runs
    Then the wave is shown "running" at "Approved by Schryer: waiting for the registries"

  Scenario: An ended wave is shown with what its run found
    Given the wave was approved by "Schryer"
    And the done job posted that pubrel's tag v0.9.4 is on crates and pubfleet's is not yet on pypi
    When a person asks what runs
    Then the wave is shown "done" at "Ended: 1 of 2 released", ended now
    And its packages are shown:
      | package         | state   | said                          |
      | pubrel 0.9.4    | done    | released                      |
      | pubfleet 0.13.1 | stopped | not confirmed on its registry |

  Scenario: A wave with a failed release is shown failed, naming it
    Given the wave was approved by "Schryer"
    And pubfleet's release failed, saying "checks failed: functional"
    And the done job posted that pubrel's tag v0.9.4 is on crates and pubfleet's is not yet on pypi
    When a person asks what runs
    Then the wave is shown "failed" at "Ended: 1 of 2 released", ended now, because "Not released: pubfleet 0.13.1"
    And its packages are shown:
      | package         | state  | said                      |
      | pubrel 0.9.4    | done   | released                  |
      | pubfleet 0.13.1 | failed | checks failed: functional |

  Scenario: A refused wave is shown failed, saying why
    Given the plan job posted the wave of pubrel and pubfleet
    And the wave run's approve job was rejected by "Schryer"
    And the approve job approved the wave's SHA-256
    When a person asks what runs
    Then the wave is shown "failed" at "Refused", ended now, because "rejected"

  Scenario Outline: A wave whose run went quiet is shown stopped: <what>
    Given <before>
    And <then>
    When a person asks what runs
    Then the wave is shown "stopped" at "<step>"

    Examples:
      | what                     | before                                              | then                          | step                                                |
      | nobody approved it       | the plan job posted the wave of pubrel and pubfleet | 25 hours passed               | Not approved                                        |
      | a later wave followed it | the plan job posted the wave of pubrel and pubfleet | a later run planned a wave    | Not approved                                        |
      | its done job never came  | the wave was approved by "Schryer"                  | 4 hours passed                | Approved by Schryer: its run never said how it ended |

  # --- what goes wrong ------------------------------------------------------------------

  Scenario Outline: An engine that cuts in Jobs takes no wave
    Given this engine takes no waves
    When the wave run calls <route>
    Then the engine refuses with 503 "no-waves"

    Examples:
      | route              |
      | POST /waves        |
      | GET /waves/ID      |
      | POST /waves/ID/approve |
      | POST /waves/ID/done |

  Scenario Outline: A body that is not JSON, or too large, is refused
    When the plan job posts the raw body <raw>
    Then the engine refuses with <status> "<reason>"

    Examples:
      | raw                    | status | reason     |
      | text that is not JSON  | 400    | not-json   |
      | 20 KB                  | 413    | too-large  |

  Scenario: GitHub not answering the approval leaves the wave planned, to be approved again
    Given the plan job posted the wave of pubrel and pubfleet
    And the wave run's approve job was approved by "Schryer", an active member of package-release-squad
    And GitHub does not answer the run's approvals
    When the approve job approves the wave's SHA-256
    Then the engine refuses with 503 "github-unavailable"
    And the wave run's approvals answer again
    And the approve job approves the wave's SHA-256
    And the wave is "approved" by "Schryer"

  Scenario: The wave journal refusing the plan keeps nothing
    Given the wave journal refuses the wave "planned"
    When the plan job posts the wave of pubrel and pubfleet
    Then the engine refuses with 503 "journal-refused"
    And the engine holds no wave

  Scenario: The wave journal refusing the approval's end does not undo the releases
    Given the plan job posted the wave of pubrel and pubfleet
    And the wave run's approve job was approved by "Schryer", an active member of package-release-squad
    And the wave journal refuses the wave "approved"
    When the approve job approves the wave's SHA-256
    Then the answer is 200
    And the wave is "approved" by "Schryer"
    And the engine's log says the wave's outcome (approved) was not journaled

  Scenario: The release journal refusing one package's release is asked again, and no package is released twice
    Given the plan job posted the wave of pubrel and pubfleet
    And the wave run's approve job was approved by "Schryer", an active member of package-release-squad
    And the release journal refuses pubfleet's release once
    When the approve job approves the wave's SHA-256
    Then the engine refuses with 503 "journal-refused"
    And the approve job approves the wave's SHA-256
    And the wave is "approved" by "Schryer"
    And two releases were made

  Scenario: The engine keeps the newest waves
    When 51 wave runs each post a wave of pubrel
    Then the engine holds 50 waves, the first run's forgotten

  # --- restarts -------------------------------------------------------------------------

  Scenario: A wave planned before the engine restarted is approved after it
    Given the plan job posted the wave of pubrel and pubfleet
    And the wave journal holds an event that is not a wave
    And the engine restarted
    And the wave run's approve job was approved by "Schryer", an active member of package-release-squad
    When the approve job approves the wave's SHA-256
    Then the answer is 200
    And the wave is "approved" by "Schryer"
    And two releases were made

  Scenario: A wave approved before the engine restarted takes its done job after it
    Given the wave was approved by "Schryer"
    And the engine restarted
    When the done job posts that pubrel's tag v0.9.4 is on crates and pubfleet's is not yet on pypi
    Then the answer is 200
    And the wave is "done"

  Scenario: The journal's events are read side by side, and count in their order
    Given the wave was approved by "Schryer"
    And storage answers for a file only once a second one is asked for
    When the engine restarts
    Then the wave is "approved" by "Schryer"

  Scenario: A wave older than a day is not brought back
    Given the plan job posted the wave of pubrel and pubfleet
    And 25 hours passed
    And the engine restarted
    And the wave run's approve job was approved by "Schryer", an active member of package-release-squad
    When the approve job approves the wave's SHA-256
    Then the engine refuses with 403 "not-your-wave"

  Scenario: An engine that cannot read the wave journal back starts with no wave
    Given the plan job posted the wave of pubrel and pubfleet
    And the wave journal cannot be read back
    When the engine restarts
    Then the engine holds no wave
    And the engine's log says earlier waves are forgotten

  Scenario Outline: A wave that a fleet run began is shown once, by the person who pressed Run now: <run>
    Given the plan job posted the wave of pubrel and pubfleet
    And "ops@example.eu" pressed Run now for its run, which is "<run>"
    When a person asks what runs
    Then it is shown once, "<state>" at "<step>", by "ops@example.eu", ended: "<ended>"
    And the page of the fleet run that began it shows the wave

    Examples:
      | run         | state   | step                                                | ended                |
      | in_progress | waiting | Waits for approval on GitHub                        |                      |
      | cancelled   | stopped | Its run on GitHub ended before the wave did: cancelled | 2026-12-26T10:00:00Z |
