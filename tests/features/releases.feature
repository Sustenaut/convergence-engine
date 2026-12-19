Feature: Releases a squad member approved in GitHub
  pubrules' release workflow waits, in its job with the environment release-<package>,
  until a member of package-release-squad approves the release in GitHub, then asks the
  engine with its run's OIDC token. The engine verifies the run, its one approval and the
  approver's squad membership, journals the release, and names the KMS key it will be
  signed with. It cuts nothing yet.

  Background:
    Given pubrules' release workflow runs at v0.60.0 on pubrules' main
    And the run 4321 of Sustenaut/pubrel in the environment "release-pubrel" was approved by "Schryer"
    And "Schryer" is an active member of package-release-squad

  Scenario: An approved release is verified and names its signing key
    When the release run asks for a release of "pubrel"
    Then the answer is 201
    And the release is "verified", approved by "Schryer", to be signed with "release-pubrel-schryer"
    And the release's note says it is released from a laptop for now
    And the approvals were read with an actions-read token for "pubrel" alone
    And the squad was read with a members-read token
    And the release journal holds "verifying", "verified"
    And the release journal records the approved sha, the run, its attempt and the plan

  Scenario: A fresh workflow_dispatch run of the release workflow is let in too
    Given the release run's token has the event workflow_dispatch
    When the release run asks for a release of "pubrel"
    Then the answer is 201
    And the release is "verified", approved by "Schryer", to be signed with "release-pubrel-schryer"

  Scenario: A repository's immutable subject claim is let in, with its own ids
    Given the release run's token has an immutable sub
    When the release run asks for a release of "pubrel"
    Then the answer is 201
    And the release is "verified", approved by "Schryer", to be signed with "release-pubrel-schryer"

  Scenario: The run that asked reads its release, and no other run does
    Given the release run asked for a release of "pubrel"
    When the release run reads its release
    Then the answer is 200
    And the release is "verified", approved by "Schryer", to be signed with "release-pubrel-schryer"
    When another run reads that release
    Then the answer is 403
    And the answer is the JSON:
      """
      {"refused": "not-your-release"}
      """

  Scenario: A release no one has asked for cannot be read
    When the release run reads the release "20261215T000000Z-00000000"
    Then the answer is 403

  Scenario: The same run asking again gets the same release
    Given the release run asked for a release of "pubrel"
    When the release run asks for a release of "pubrel"
    Then the answer is 201
    And there is 1 release, and the journal holds "verifying", "verified"

  Scenario Outline: A run that is not pubrules' release workflow for this environment is refused, and nothing is journaled
    Given the release run's token has <changed>
    When the release run asks for a release of "pubrel"
    Then the answer is <status>
    And the answer is the JSON:
      """
      {"refused": "<reason>"}
      """
    And the release journal holds nothing

    Examples:
      | changed                                  | status | reason                |
      | pubrules' audit workflow                 | 403    | not-pubrules-workflow |
      | the event pull_request                   | 403    | wrong-event           |
      | a ref off main                           | 403    | not-main              |
      | another environment                      | 403    | not-this-environment  |
      | no environment                           | 403    | not-this-environment  |
      | the sub of another environment           | 403    | not-this-environment  |
      | an immutable sub of another repository id | 403   | not-this-environment  |
      | an immutable sub of another environment  | 403    | not-this-environment  |
      | an immutable sub without its owner's id  | 403    | not-this-environment  |

  Scenario Outline: A body that is not a release is refused, and nothing is journaled
    When the release run posts <body>
    Then the answer is <status>
    And the answer is the JSON:
      """
      {"refused": "<reason>"}
      """
    And the release journal holds nothing

    Examples:
      | body                          | status | reason          |
      | a list                        | 400    | not-a-release   |
      | the package "Pub Rel"         | 400    | bad-package     |
      | a plan that is not a sha256   | 400    | bad-plan-sha256 |
      | text that is not JSON         | 400    | not-json        |
      | 20 KB                         | 413    | too-large       |

  Scenario Outline: A release its approvals do not bear out is refused and journaled
    Given <given>
    When the release run asks for a release of "pubrel"
    Then the answer is 201
    And the release is "refused", saying "<reason>"
    And the release journal holds "verifying", "refused"

    Examples:
      | given                                                        | reason            |
      | the release run's token is of attempt 2                      | start-a-fresh-run |
      | "Other" rejected the run in the environment "release-pubrel" | rejected          |
      | nobody approved the run                                      | not-one-approval  |
      | "Other" also approved the run in the environment "release-pubrel" | not-one-approval |
      | the approval names no login                                  | not-one-approval  |
      | "Schryer" is not a member of package-release-squad           | not-in-squad      |
      | "Schryer" is a pending member of package-release-squad       | not-in-squad      |

  Scenario: An approval in another environment of the run does not count
    Given "Other" approved the run in the environment "release-pubint"
    And "Other" rejected the run in the environment "release-pubint"
    When the release run asks for a release of "pubrel"
    Then the release is "verified", approved by "Schryer", to be signed with "release-pubrel-schryer"

  Scenario: An approver outside the squad is named in the journal all the same
    Given "Schryer" is not a member of package-release-squad
    When the release run asks for a release of "pubrel"
    Then the release journal's last event names the approver "Schryer"

  Scenario: A GitHub that does not answer refuses for now, and the run may ask again
    Given GitHub answers 502 to the run's approvals
    When the release run asks for a release of "pubrel"
    Then the answer is 503
    And the answer is the JSON:
      """
      {"refused": "github-unavailable"}
      """
    And the release journal holds "verifying", "unavailable"
    Given GitHub answers the run's approvals again
    When the release run asks for a release of "pubrel"
    Then the answer is 201
    And the release is "verified", approved by "Schryer", to be signed with "release-pubrel-schryer"

  Scenario Outline: A token GitHub will not mint refuses for now, and the run may ask again
    Given the <which> token cannot be minted
    When the release run asks for a release of "pubrel"
    Then the answer is 503
    And the answer is the JSON:
      """
      {"refused": "github-refused"}
      """
    And the release journal holds "verifying", "unavailable"
    Given the <which> token can be minted again
    When the release run asks for a release of "pubrel"
    Then the answer is 201
    And the release is "verified", approved by "Schryer", to be signed with "release-pubrel-schryer"

    Examples:
      | which     |
      | members   |
      | approvals |

  Scenario: A release the journal refuses is not taken
    Given the release journal refuses
    When the release run asks for a release of "pubrel"
    Then the answer is 503
    And the answer is the JSON:
      """
      {"refused": "journal-refused"}
      """
    And there are no releases

  Scenario: After a restart, a release is journaled after the earlier engine's last event
    Given an earlier engine journaled a "verified" release
    And the engine has restarted
    When the release run asks for a release of "pubrel"
    Then the answer is 201
    And the release journal holds "verified", "verifying", "verified"

  Scenario: A verification whose outcome the journal refuses still answers the run
    Given the release journal refuses after its first event
    When the release run asks for a release of "pubrel"
    Then the answer is 201
    And the release is "verified", approved by "Schryer", to be signed with "release-pubrel-schryer"
    And the engine's log says the release's outcome was not journaled

  Scenario: Only the newest releases are kept in memory
    Given the engine has verified 200 releases of other runs
    When the release run asks for a release of "pubrel"
    Then there are 200 releases

  Scenario Outline: An engine with no releases says so
    Given the engine verifies no releases
    When the release run <does>
    Then the answer is 503
    And the answer is the JSON:
      """
      {"refused": "no-releases"}
      """

    Examples:
      | does                                         |
      | asks for a release of "pubrel"               |
      | reads the release "20261215T000000Z-00000000" |
