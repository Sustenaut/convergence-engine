Feature: A verified release is cut on its approve job's runner, and the engine checks, pushes and merges it
  When this engine cuts releases on runners, a release a squad member approved makes no Job:
  the approve job that asked takes the cut's tokens once, by its next look at the release,
  cuts the release on its own runner (the engine signs, as for a Job) and posts the commit
  it made as a git bundle, with the plan. The engine takes the bundle only if it is the
  approved plan's release branch, one commit on the approved one that changes only what a
  release changes; it then pushes it, opens the pull request as its App and merges it as
  it merges a Job's.

  Background:
    Given pubrules' release workflow runs at v0.60.0 on pubrules' main
    And the run 4321 of Sustenaut/pubrel in the environment "release-pubrel" was approved by "Schryer"
    And "Schryer" is an active member of package-release-squad
    And KMS holds the ML-DSA-87 key "release-pubrel-schryer"
    And this engine cuts releases on runners, and pubrel's main is at a commit of its own

  Scenario: A verified release makes no Job and waits for its run
    When the release run asks for the release of the plan
    Then the answer is 201
    And the release is "cutting"
    And no Job was made and nothing was minted
    And the release journal notes the cut is on run 4321

  Scenario: The run takes the cut's tokens once, journaled before it is told
    Given the release run asked for the release of the plan
    When the run looks at the release
    Then the answer is 200
    And the answer holds the release token, a token for publet-corpus, the corpus commit and the approved commit
    And the release journal notes the hand-off to run 4321, attempt 1, at the corpus commit
    And the run looks at the release again, and is told the release alone

  Scenario Outline: Only the attempt and the environment that asked take the cut's tokens
    Given the release run asked for the release of the plan
    When the run looks at the release with <changed>
    Then the answer is 200
    And the answer holds no cut
    And the run looks at the release, and takes the cut

    Examples:
      | changed               |
      | its second attempt    |
      | another environment   |
      | the sub of another environment |

  Scenario: A hand-off GitHub cannot name the corpus commit for is not given, and its corpus token is revoked
    Given the release run asked for the release of the plan
    And GitHub names no corpus commit
    When the run looks at the release
    Then the answer is 503
    And the corpus token was revoked
    And the run looks at the release, and takes the cut

  Scenario: A corpus token that cannot be revoked ends by itself within the hour
    Given the release run asked for the release of the plan
    And GitHub names no corpus commit
    And GitHub does not let the corpus token be revoked
    When the run looks at the release
    Then the answer is 503
    And the engine's log says the corpus token ends within the hour

  Scenario: A release whose run does not take its cut in time fails
    Given the release run asked for the release of the plan
    And 16 minutes have passed
    When the engine looks at its releases
    Then the release ends "failed", saying "its run did not take its cut in time"
    And the run looks at the release, and is told the release alone

  Scenario: A release waits while its run takes its time, and fails once its run ends without a bundle
    Given the run took the cut
    And GitHub says run 4321 is "in_progress"
    When the engine looks at its releases
    Then the release is still "cutting"
    And GitHub says run 4321 is "completed"
    And 61 seconds pass, and the engine looks at its releases
    And the release ends "failed", saying "its run ended without a bundle"
    And the corpus token was revoked

  Scenario: A release taken by its run waits for nothing more
    Given the release run asked for the release of the plan
    When the engine looks at its releases
    Then the release is still "cutting"

  Scenario: The run's bundle is checked, pushed, opened by the App and taken; the release is merging
    Given the run took the cut and signed the security claim, cut at the approved commit
    And the run cut "release/v0.9.4", changing "Cargo.toml", "CHANGELOG.md" and the package publet
    When the run posts its bundle with the plan
    Then the answer is 200
    And the release is "merging" with pull request 17
    And pubrel's origin has "release/v0.9.4" at the commit the run made
    And pull request 17 was opened by the App from "release/v0.9.4" into main, titled "pubrel v0.9.4"
    And the corpus token was revoked

  Scenario Outline: A bundle that is not the approved release is refused, and the release fails
    Given the run took the cut and signed the security claim, cut at the approved commit
    And the run cut "release/v0.9.4", changing "Cargo.toml", "CHANGELOG.md" and the package publet
    And <trouble>
    When the run posts its bundle with the plan
    Then the answer is <status>
    And the answer is the JSON:
      """
      {"refused": "<reason>"}
      """
    And the release ends "failed", saying "<reason>"
    And the corpus token was revoked

    Examples:
      | trouble                                                  | status | reason                             |
      | the run posts another plan                               | 403    | not-the-approved-plan              |
      | the run posts a plan with a package with no tag          | 403    | not-the-approved-plan              |
      | the run posts a plan whose tag is "pubrel-0.9.4"         | 403    | not-a-release-branch               |
      | the run posts a bundle that is not base64                | 400    | not-a-bundle                       |
      | the run posts an empty bundle                            | 413    | bundle-too-large                   |
      | the run posts a bundle that is not a git bundle          | 400    | not-a-bundle                       |
      | the run posts a list                                     | 400    | not-a-bundle                       |
      | GitHub says run 4321 is "completed"                      | 403    | not-from-the-run                   |
      | GitHub says run 4321 ran another commit                  | 403    | not-from-the-run                   |
      | the run cut "release/v0.9.5" instead                     | 403    | not-the-release-branch             |
      | the run cut two commits                                  | 403    | not-one-commit-on-the-cut-one      |
      | the run cut from a commit main never had                 | 403    | not-on-the-cut-commit              |
      | the run's commit also changes ".github/workflows/ci.yml" | 403    | changes-more-than-a-release        |
      | the run's commit also changes "src/lib.rs"               | 403    | changes-more-than-a-release        |
      | the run's commit makes "corpus/link" a link              | 403    | changes-more-than-a-release        |
      | pubrel's origin cannot be reached                        | 503    | github-unavailable                 |
      | pubrel's origin already has another "release/v0.9.4"     | 409    | push-refused                       |
      | GitHub does not open the pull request                    | 409    | pr-not-opened                      |

  Scenario: Main moved on after the approval: the run cuts from main as it is, and the bundle is taken
    Given main moved on after the approval
    And the run took the cut and signed the security claim, cut at main
    And the run cut "release/v0.9.4", changing "Cargo.toml", "CHANGELOG.md" and the package publet
    When the run posts its bundle with the plan
    Then the answer is 200
    And the release is "merging" with pull request 17

  Scenario: A commit main holds but never pointed at is not main's, and its bundle is refused
    Given main moved on after the approval
    And main never pointed at that commit: no push run on main has it
    And the run took the cut and signed the security claim, cut at main
    And the run cut "release/v0.9.4", changing "Cargo.toml", "CHANGELOG.md" and the package publet
    When the run posts its bundle with the plan
    Then the answer is 403
    And the release ends "failed", saying "not-cut-from-main"

  Scenario Outline: A bundle cut from a commit that is not main's is refused
    Given the run took the cut and signed the security claim, cut at <cut>
    And the run cut "release/v0.9.4", changing "Cargo.toml", "CHANGELOG.md" and the package publet
    When the run posts its bundle with the plan
    Then the answer is 403
    And the release ends "failed", saying "not-cut-from-main"

    Examples:
      | cut                                  |
      | "e" * 40, which main never had       |
      | "main", which is not a commit        |

  Scenario: A pull request that records another approval is closed, and the release fails
    Given the run took the cut and signed the security claim, cut at the approved commit
    And the run cut "release/v0.9.4", changing "Cargo.toml", "CHANGELOG.md" and the package publet
    And the package publet records the approval of "someone"
    When the run posts its bundle with the plan
    Then the answer is 403
    And the release ends "failed", saying "pr-records-another-approval"
    And pull request 17 was closed and its branch deleted

  Scenario Outline: A bundle is taken only while the release waits for one
    Given <when>
    When the run posts its bundle with the plan
    Then the answer is 409
    And the answer is the JSON:
      """
      {"refused": "not-cutting"}
      """

    Examples:
      | when                                                   |
      | someone took the release token before its run did      |
      | the release is merging the run's pull request 17       |

  Scenario Outline: The bundle route takes JSON of a bounded size, from an engine that cuts on runners
    Given the run took the cut
    And <engine>
    When the run posts the body: <body>
    Then the answer is <status>
    And the answer is the JSON:
      """
      {"refused": "<reason>"}
      """

    Examples:
      | engine                                | body                  | status | reason          |
      | the engine cuts on runners            | text that is not JSON | 400    | not-json        |
      | the engine cuts on runners            | 12 MB                 | 413    | too-large       |
      | the engine cuts releases with Jobs    | a list                | 503    | no-runner-cuts  |

  Scenario: A release whose main moved after its cut is not cut again: the run is gone
    Given the release is merging the run's pull request 17
    And main's checks passed, and GitHub says the pull request is "behind"
    When the engine looks at its releases
    Then the release ends "failed", saying "main moved after the cut; label a new pull request to ask again"
    And pull request 17 was closed and its branch deleted

  Scenario: A release the journal will not move to cutting fails before any run takes it
    Given the release journal refuses its third event
    When the release run asks for the release of the plan
    Then the release ends "failed", saying "journal-refused"

  Scenario: A release the journal will not note as cut on a runner fails
    Given the release journal refuses its fourth event
    When the release run asks for the release of the plan
    Then the release ends "failed", saying "journal-refused"

  Scenario Outline: The release branch is pubrel's, shortened as pubrel shortens it
    When the engine names the release branch of <count> tags of <length> characters
    Then the branch is <branch>

    Examples:
      | count | length | branch                                   |
      | 1     | 6      | "release/v0.9.4"                         |
      | 2     | 6      | "release/v0.9.4+v0.9.4"                  |
      | 30    | 20     | the first tag, "+29-more-" and a hash    |
      | 2     | 250    | "release/2-more-" and a hash             |

  Scenario Outline: A release commit may change only a release's files
    When the engine asks whether a release commit may change "<path>"
    Then a release commit <may> change it

    Examples:
      | may     | path                               |
      | may     | CHANGELOG.md                       |
      | may     | crates/core/CHANGELOG.md           |
      | may     | crates/core/Cargo.toml             |
      | may     | corpus/objects/ab/cdef             |
      | may     | Cargo.lock                         |
      | may not | crates/core/Cargo.lock.bak         |
      | may not | src/lib.rs                         |
      | may not | corpusx/a                          |
