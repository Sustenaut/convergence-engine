Feature: Release tokens for pubrel's release job
  A release tag may be made by the App "Sustenaut release" alone. The engine holds its key,
  so that no repository does, and gives pubrel's release job a token of that App for the one
  repository that asks, once its run's OIDC token says it is pubrel's own workflow, at a
  commit on pubrel's main, run for a push to the repository's main. Where the App is installed
  is the list of repositories that release. Every ask past the workflow check is journaled
  before the token is minted, and the token itself never is.

  Background:
    Given pubrel's release workflow runs for a push to main of Sustenaut/pubbase

  Scenario: A release job gets a token for its own repository
    When the release job asks for a token
    Then the answer is 201
    And the answer is the JSON:
      """
      {"token": "ghs_release", "expires_at": "2027-01-02T11:00:00Z", "app_slug": "sustenaut-release"}
      """
    And the engine minted a token for "pubbase" alone
    And the release token journal holds "minting", "minted"
    And the journal's events name the run
    And neither the journal nor the log holds the token

  Scenario Outline: A job that has its workflow from elsewhere on pubrel's main gets one too
    Given the release job's token has <changed>
    When the release job asks for a token
    Then the answer is 201

    Examples:
      | changed                            |
      | the workflow from pubrel's main    |
      | the environment release-app        |

  Scenario Outline: Any other run gets nothing
    Given the release job's token has <changed>
    When the release job asks for a token
    Then the answer is 403
    And the answer is the JSON:
      """
      {"refused": "<reason>"}
      """
    And the engine minted nothing
    And the release token journal holds nothing

    Examples:
      | changed                                        | reason                   |
      | the event pull_request                         | wrong-event              |
      | the event workflow_dispatch                    | wrong-event              |
      | another branch                                 | not-main                 |
      | a tag                                          | not-main                 |
      | another environment                            | wrong-environment        |
      | another owner's repository                     | not-a-release-repository |
      | a workflow of its own                          | not-pubrel-workflow      |
      | another of pubrel's workflows                  | not-pubrel-workflow      |
      | pubrel's workflow at a tag                     | not-pubrel-workflow      |
      | pubrel's workflow at another commit's name     | not-pubrel-workflow      |
      | a workflow sha that is not a commit id         | not-pubrel-workflow      |

  Scenario Outline: A commit that is not on pubrel's main gets nothing
    Given GitHub says pubrel's commit is <compared>
    When the release job asks for a token
    Then the answer is 403
    And the answer is the JSON:
      """
      {"refused": "not-on-pubrel-main"}
      """
    And the engine minted nothing

    Examples:
      | compared |
      | ahead    |
      | diverged |
      | unknown  |

  Scenario: A repository the App is not installed on is told so
    Given GitHub will not mint the token, saying "HTTP 422, There is at least one repository that does not exist or is not accessible to the parent installation"
    When the release job asks for a token
    Then the answer is 403
    And the answer is the JSON:
      """
      {"refused": "not-a-release-repository"}
      """
    And the release token journal holds "minting", "refused"

  Scenario Outline: A mint that fails otherwise may be asked for again
    Given GitHub will not mint the token, saying "<said>"
    When the release job asks for a token
    Then the answer is 503
    And the answer is the JSON:
      """
      {"refused": "github-refused"}
      """
    And the release token journal holds "minting", "refused"

    Examples:
      | said                                                                       |
      | HTTP 401, A JSON web token could not be decoded                            |
      | HTTP 422, The permissions requested are not granted to this installation   |
      | HTTP 502                                                                   |

  Scenario: An engine without the App's key says so, for this alone
    Given the engine has no release key
    When the release job asks for a token
    Then the answer is 503
    And the answer is the JSON:
      """
      {"refused": "no-release-key"}
      """

  Scenario: A GitHub that does not answer lets nothing in
    Given GitHub cannot be reached
    When the release job asks for a token
    Then the answer is 503
    And the answer is the JSON:
      """
      {"refused": "github-unavailable"}
      """
    And the engine minted nothing

  Scenario: A token the journal refuses is not minted
    Given the release token journal refuses
    When the release job asks for a token
    Then the answer is 503
    And the answer is the JSON:
      """
      {"refused": "journal-refused"}
      """
    And the engine minted nothing

  Scenario: A token minted whose outcome the journal then refuses is still the run's answer
    Given the release token journal refuses after its first event
    When the release job asks for a token
    Then the answer is 201
    And the engine's log says the release token's outcome was not journaled

  Scenario: A ServiceAccount may not ask for a release token
    When the ServiceAccount integrations:app asks for a release token
    Then the answer is 403
    And the answer is the JSON:
      """
      {"refused": "not-a-run"}
      """

  Scenario: An engine that gives no release tokens says so
    Given the engine gives no release tokens
    When the release job asks for a token
    Then the answer is 503
    And the answer is the JSON:
      """
      {"refused": "no-release-tokens"}
      """

  Scenario: The journal goes on after a restart
    Given the release job has asked for a token, and the engine has restarted
    When the release job asks for a token
    Then the answer is 201
    And the release token journal holds "minting", "minted", "minting", "minted"
