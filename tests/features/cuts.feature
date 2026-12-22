Feature: A verified release is cut by a Job of its own, and its pull request merged by the engine
  When this engine cuts releases, a release a squad member approved is cut at once: the
  engine mints the Job's GitHub tokens, makes the release's own token, and starts a Job in
  namespace `releases` that holds no key and no rights. The Job's pub has its objects
  signed by the engine, then pubrel prepare opens the release pull request, which the Job
  posts back. The engine takes it only if it is the release that was approved, and merges
  it once main's required checks pass. If main moves first, the engine cuts once more from
  the new main; if it moves again, a fresh approval is needed.

  Background:
    Given pubrules' release workflow runs at v0.60.0 on pubrules' main
    And the run 4321 of Sustenaut/pubrel in the environment "release-pubrel" was approved by "Schryer"
    And "Schryer" is an active member of package-release-squad
    And KMS holds the ML-DSA-87 key "release-pubrel-schryer"
    And this engine cuts releases with the image "ghcr.io/sustenaut/release:1"

  Scenario: A verified release is cut by a Job that holds no key and no rights, its tokens in a Secret it owns
    When the release run asks for a release of "pubrel"
    Then the answer is 201
    And the release is "cutting"
    And a Job "cut-<id>-1" was made in namespace "releases" as "release-cut", with no token mounted
    And the Job runs the release image with the approval: "Schryer", the run's page, the plan and the approved commit
    And the Job's Secret is owned by the Job and holds the release token, a token for "pubrel" and one for "publet-corpus"
    And the release journal's last event names the Job, after "verifying", "verified", "cutting"

  Scenario Outline: A cut that cannot start makes nothing it does not need, and fails the release
    Given <trouble>
    When the release run asks for a release of "pubrel"
    Then the answer is 201
    And the release ends "failed", saying "<reason>"

    Examples:
      | trouble                                      | reason          |
      | the App may not mint a token for "pubrel"    | github-refused  |
      | the cluster refuses the Job                  | job-not-made: the cluster said no |

  Scenario: The pull request the Job opened, recording this approval, is taken and the release is merging
    Given the release is being cut and its security claim was signed, cut at "e" * 40
    And the Job opened pull request 17 at "a" * 40, recording this approval cut at "e" * 40
    When the Job posts pull request 17 at "a" * 40
    Then the answer is 200
    And the release is "merging" with pull request 17

  Scenario Outline: A pull request that is not the approved release is refused, and the release fails
    Given the release is being cut and its security claim was signed, cut at "e" * 40
    And the Job opened pull request 17 at "a" * 40, recording this approval cut at "e" * 40
    And unlike the approved release, the pull request <changed>
    When the Job posts pull request 17 at "a" * 40
    Then the answer is <status>
    And the answer is the JSON:
      """
      {"refused": "<reason>"}
      """
    And the release ends "failed", saying "<reason>"

    Examples:
      | changed                                         | status | reason                      |
      | is gone                                         | 409    | no-such-pr                  |
      | is closed                                       | 409    | pr-not-open                 |
      | comes from a fork                               | 403    | pr-from-a-fork              |
      | goes into "develop"                             | 403    | pr-not-into-main            |
      | was opened by "someone"                         | 403    | pr-not-the-apps             |
      | has the head branch "feature/x"                 | 403    | not-a-release-branch        |
      | has moved its head to "b" * 40                  | 409    | pr-head-moved               |
      | also changes ".github/workflows/ci.yml"         | 403    | pr-changes-github           |
      | records the approval of "someone"               | 403    | pr-records-another-approval |
      | records the cut commit "d" * 40                 | 403    | pr-records-another-approval |
      | records no approval                             | 403    | pr-records-no-approval      |
      | holds a package publet that is not JSON         | 409    | pr-publet-unreadable        |
      | holds a package publet with no security claim   | 403    | pr-records-no-approval      |
      | holds a security table of other columns         | 403    | pr-records-no-approval      |

  Scenario: A pull request is taken only from a release whose security claim was signed
    Given the release is being cut
    And the Job opened pull request 17 at "a" * 40, recording this approval cut at "e" * 40
    When the Job posts pull request 17 at "a" * 40
    Then the answer is 403
    And the release ends "failed", saying "pr-records-no-approval"

  Scenario Outline: Only a pull request number and a commit are taken, from the release's own Job while it is cut
    Given the release is being cut
    When the Job posts the body: <body>
    Then the answer is <status>

    Examples:
      | body                         | status |
      | a list                       | 400    |
      | pull request 0               | 400    |
      | pull request true            | 400    |
      | a commit that is not a sha   | 400    |
      | text that is not JSON        | 400    |
      | 5 KB                         | 413    |
      | with another token           | 403    |
      | after its token expired      | 403    |

  Scenario: A pull request the journal does not take leaves the release being cut
    Given the release is being cut and its security claim was signed, cut at "e" * 40
    And the Job opened pull request 17 at "a" * 40, recording this approval cut at "e" * 40
    And the release journal refuses
    When the Job posts pull request 17 at "a" * 40
    Then the answer is 503
    And the release is still "cutting"

  Scenario: A release no longer being cut takes no pull request
    Given the release is being cut and its security claim was signed, cut at "e" * 40
    And the Job opened pull request 17 at "a" * 40, recording this approval cut at "e" * 40
    And the Job posted pull request 17 at "a" * 40
    When the Job posts pull request 17 at "a" * 40
    Then the answer is 409

  Scenario: An engine that cuts no releases takes no pull request
    Given the release is being cut
    And the engine serves no cuts
    When the Job posts pull request 17 at "a" * 40
    Then the answer is 503

  Scenario: Once main's required checks pass, the engine merges the release pull request, by merge commit, as the App
    Given the release is merging pull request 17 at "a" * 40
    And main requires "ci / passed", which passed, and GitHub says the pull request is "clean"
    When the engine looks at its releases
    Then pull request 17 was merged, by merge commit, at "a" * 40, with a token for "pubrel"
    And the release ends "released"

  Scenario Outline: A release pull request that cannot merge ends the release failed, closed and its branch deleted
    Given the release is merging pull request 17 at "a" * 40
    And <trouble>
    When the engine looks at its releases
    Then the release ends "failed", saying "<reason>"
    And pull request 17 is now <closed>

    Examples:
      | trouble                                                                   | reason                                                   | closed                    |
      | main requires "ci / passed", which failed                                 | checks failed: ci / passed; the pull request was closed  | closed and its branch deleted |
      | main requires "ci / passed", which passed, and GitHub says the pull request is "dirty" | the pull request conflicts with main; it was closed | closed and its branch deleted |
      | the pull request's head moved to "b" * 40                                 | the pull request's head moved; it was closed             | closed and its branch deleted |
      | the pull request was closed on GitHub                                     | the pull request was closed on GitHub without merging    | left alone                |
      | GitHub shows no pull request 17                                           | GitHub shows no such pull request                        | left alone                |

  Scenario: A main that merges only through its merge queue gets the release pull request queued, once, as the App
    Given the release is merging pull request 17 at "a" * 40
    And main merges only through its merge queue, "ci / passed" passed, and GitHub says the pull request is "clean"
    When the engine looks at its releases
    Then pull request 17 was put in the merge queue with a token for "pubrel"
    And the release is still "merging"
    When 61 seconds pass
    And the engine looks at its releases
    Then pull request 17 was put in the merge queue with a token for "pubrel"
    When the merge queue merges the pull request
    And 61 seconds pass
    And the engine looks at its releases
    Then the release ends "released"

  Scenario: A queue request GitHub refuses is logged and asked again a minute later, and fails the release at the token's end
    Given the release is merging pull request 17 at "a" * 40
    And main merges only through its merge queue, "ci / passed" passed, and GitHub says the pull request is "clean"
    And GitHub answers the queue request with errors
    When the engine looks at its releases
    Then the release is still "merging"
    And the engine's log says it will look again
    When the engine looks at its releases
    Then GitHub was asked to queue it once
    When 4 hours pass
    And the engine looks at its releases
    Then the release ends "failed", saying "GitHub did not queue the pull request (200, [{'message': 'Pull request is not mergeable'}]); the pull request was closed"
    And pull request 17 is now closed and its branch deleted

  Scenario: A queued pull request the queue does not merge before the release token ends is closed, and the release fails
    Given the release is merging pull request 17 at "a" * 40
    And main merges only through its merge queue, "ci / passed" passed, and GitHub says the pull request is "clean"
    And the engine looks at its releases
    And 4 hours have passed
    When the engine looks at its releases
    Then the release ends "failed", saying "the merge queue did not merge the pull request in time; it was closed"

  Scenario: A merge GitHub refuses is logged, and fails the release at the token's end
    Given the release is merging pull request 17 at "a" * 40
    And main requires "ci / passed", which passed, and GitHub says the pull request is "clean"
    And GitHub refuses the merge with 405
    When the engine looks at its releases
    Then the release is still "merging"
    And the engine's log says it will look again
    When 4 hours pass
    And the engine looks at its releases
    Then the release ends "failed", saying "GitHub refused the merge (405, Changes must be made through the merge queue); the pull request was closed"

  Scenario: A pull request merged on GitHub ends the release released
    Given the release is merging pull request 17 at "a" * 40
    And the pull request was merged on GitHub
    When the engine looks at its releases
    Then the release ends "released"

  Scenario: Checks still running, or a check main does not require failing, leave the pull request waiting
    Given the release is merging pull request 17 at "a" * 40
    And main requires "ci / passed", which passed, and GitHub says the pull request is "blocked"
    When the engine looks at its releases
    Then the release is still "merging"
    And nothing was written to GitHub

  Scenario: A pull request whose checks do not pass before the release token ends is closed, and the release fails
    Given the release is merging pull request 17 at "a" * 40
    And main requires "ci / passed", which passed, and GitHub says the pull request is "blocked"
    And 4 hours have passed
    When the engine looks at its releases
    Then the release ends "failed", saying "the pull request's checks did not pass in time; it was closed"
    And pull request 17 is now closed and its branch deleted

  Scenario: A pull request still waiting is looked at again a minute later, not at every look
    Given the release is merging pull request 17 at "a" * 40
    And main requires "ci / passed", which passed, and GitHub says the pull request is "blocked"
    When the engine looks at its releases
    And GitHub says the pull request is "clean"
    And the engine looks at its releases
    Then the release is still "merging"
    When 61 seconds pass
    And the engine looks at its releases
    Then the release ends "released"

  Scenario: If main moved, the release is cut once more from the new main, and a second move needs a fresh approval
    Given the release is merging pull request 17 at "a" * 40
    And main requires "ci / passed", which passed, and GitHub says the pull request is "behind"
    When the engine looks at its releases
    Then pull request 17 is now closed and its branch deleted
    And the release is "cutting"
    And a Job "cut-<id>-2" was made in namespace "releases" as "release-cut", with no token mounted
    When the second Job opens pull request 18 at "c" * 40, and GitHub says it too is "behind"
    And the engine looks at its releases
    Then the release ends "refused", saying "main-kept-moving"

  Scenario Outline: A cut Job that ends without posting its pull request fails the release
    Given the release is being cut
    And the cut Job <ended>
    When the engine looks at its releases
    Then the release ends "failed", saying "<reason>"

    Examples:
      | ended       | reason                                              |
      | failed      | its Job ended without a pull request (BackoffLimitExceeded) |
      | completed   | its Job ended without a pull request (Complete)     |
      | is gone     | its Job is gone                                     |

  Scenario: A cut Job still running is left to run, and GitHub not answering waits for the next look
    Given the release is being cut
    When the engine looks at its releases
    Then the release is still "cutting"
    Given the release is merging pull request 17 at "a" * 40
    And GitHub does not answer
    When the engine looks at its releases
    Then the release is still "merging"
    And the engine's log says it will look again
