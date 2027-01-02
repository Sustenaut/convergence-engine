Feature: A person's Fulfil
  The write token reaches that walk alone, never a round's. A press of the button is
  a request its person approves at once, once its plan is walked.

  Scenario: The rounds token may only read and is reused
    Given GitHub's token mint
    When the rounds token is asked for twice, then again 46 minutes later
    Then the result's "tokens" is "["ghs_1", "ghs_1", "ghs_2"]"
    And the result's "asked.0" is "{"permissions": {"contents": "read", "metadata": "read", "actions": "read", "secrets": "read", "actions_variables": "read", "environments": "read", "deployments": "read", "pull_requests": "read"}}"

  Scenario: A fulfils token has the needs' write permissions, never a proposal's, and is minted each time
    Given GitHub's token mint
    When the fulfils token is asked for twice
    Then the result's "tokens" is "["ghs_1", "ghs_2"]"
    And the result's "asked.0" is "{"permissions": {"contents": "read", "metadata": "read", "actions": "write", "secrets": "write", "actions_variables": "write", "environments": "write", "deployments": "write"}}"

  Scenario: An access proposal's token may push and open a pull request in one repository
    Given GitHub's token mint
    When the proposal token for release-state is asked for twice
    Then the result's "tokens" is "["ghs_1", "ghs_2"]"
    And the result's "asked.0" is "{"permissions": {"contents": "write", "pull_requests": "write"}, "repositories": ["release-state"]}"

  Scenario: A commit status's token may write statuses in one repository, and nothing else
    Given GitHub's token mint
    When the status token for auth is asked for
    Then the result's "tokens" is "["ghs_1"]"
    And the result's "asked.0" is "{"permissions": {"statuses": "write"}, "repositories": ["auth"]}"

  Scenario: An audit commit's token may write contents in one repository, and nothing else
    Given GitHub's token mint
    When the audit token for pubrel is asked for
    Then the result's "tokens" is "["ghs_1"]"
    And the result's "asked.0" is "{"permissions": {"contents": "write"}, "repositories": ["pubrel"]}"

  Scenario: A release tag's token may write contents in one repository, and nothing else
    Given GitHub's token mint
    When the release token for pubrel is asked for
    Then the result's "tokens" is "[{"token": "ghs_1", "expires_at": "2026-01-01T01:00:00Z"}]"
    And the result's "asked.0" is "{"permissions": {"contents": "write"}, "repositories": ["pubrel"]}"

  Scenario: A release's approvals token may read Actions in one repository, and nothing else
    Given GitHub's token mint
    When the approvals token for pubrel is asked for
    Then the result's "tokens" is "["ghs_1"]"
    And the result's "asked.0" is "{"permissions": {"actions": "read"}, "repositories": ["pubrel"]}"

  Scenario: A fleet run's token may write Actions in one repository, and nothing else
    Given GitHub's token mint
    When the fleet-run token for release-controlplane is asked for
    Then the result's "tokens" is "["ghs_1"]"
    And the result's "asked.0" is "{"permissions": {"actions": "write"}, "repositories": ["release-controlplane"]}"

  Scenario: A release's members token may read team memberships, and nothing else
    Given GitHub's token mint
    When the members token is asked for
    Then the result's "tokens" is "["ghs_1"]"
    And the result's "asked.0" is "{"permissions": {"members": "read"}}"

  Scenario: A release cut Job's corpus token may read publet-corpus, and nothing else
    Given GitHub's token mint
    When the corpus token is asked for
    Then the result's "tokens" is "["ghs_1"]"
    And the result's "asked.0" is "{"permissions": {"contents": "read"}, "repositories": ["publet-corpus"]}"

  Scenario: A refused mint raises
    Given GitHub's token mint, which refuses
    When the rounds token is asked for
    Then it is refused, saying "HTTP 403"

  Scenario: A refused mint that is no JSON says the status alone
    Given GitHub's token mint, which refuses with a page
    When the fulfils token is asked for twice
    Then it is refused, saying "HTTP 403"

  Scenario: A refused mint says what GitHub said
    Given GitHub's token mint, which refuses, saying "The permissions requested are not granted to this installation."
    When the fulfils token is asked for twice
    Then it is refused, saying "HTTP 403, The permissions requested are not granted to this installation"

  Scenario: A rounds walk holds no write token
    Given the engine
    And the secret "bws-write"
    When it walks Sustenaut/notifier
    Then the result's "GH_TOKEN" is "ghs_read"
    And the result does not include "PUBSEC_WRITE_TOKEN_FILE"
    And no secret appears in what it produced

  Scenario: A press walks the plan, then one unit with the write tokens as the person
    Given the engine has walked Sustenaut/notifier
    When the person presses Fulfil for the unit "notifier" and the walk makes it ready
    Then the request ends "done"
    And the plan walk was read-only and the Fulfil walk had the write tokens as the person
    And the service page shows the need ready

  Scenario: A fulfil whose walk only checked ends failed, saying nothing was changed
    Given the engine has walked Sustenaut/notifier
    When the person presses Fulfil for the unit "notifier" and the walk only checks
    Then the request ends "failed", saying "the walk did not fulfil"

  Scenario: A plan walk that cannot start says why
    Given the engine has walked Sustenaut/notifier
    And its plan walk cannot start
    When the person presses Fulfil for the unit "notifier"
    Then the request ends "failed", saying "the plan walk could not start"
    And the service can be walked again

  Scenario: A unit fulfilled as a Job is refused by an engine without live runs
    Given the engine has walked Sustenaut/notifier, whose deploy block runs its fulfils as a Job in "auth"
    When the person presses Fulfil for the unit "notifier"
    Then the press is refused, saying "this engine runs no live runs"

  Scenario: A fulfil that prints no journal says why
    Given the engine has walked Sustenaut/notifier
    When the person presses Fulfil for the unit "notifier" and the walk prints no journal
    Then the request ends "failed", saying "printed no journal"

  Scenario: A fulfil whose clone fails says why and frees the service
    Given the engine has walked Sustenaut/notifier
    And the clone of Sustenaut/notifier fails
    When the person presses Fulfil for the unit "notifier"
    Then the press is refused, saying "its deploy block could not be read"
    And the service can be walked again

  Scenario: A fulfil waits for a walk of that service, and ends if it keeps running
    Given the engine has walked Sustenaut/notifier
    And a walk of Sustenaut/notifier is running
    When the person presses Fulfil for the unit "notifier"
    Then the request ends "failed", saying "kept running"

  Scenario Outline: A fulfil of what is not there is refused
    Given the engine has walked Sustenaut/notifier
    When the person presses Fulfil for the unit "<unit>" of "<repository>"
    Then the press is refused, saying "<said>"

    Examples:
      | repository         | unit | said            |
      | Sustenaut/nothing  | x    | not been walked |
      | Sustenaut/notifier | x    | no such unit    |

  Scenario: An engine without a write token fulfils nothing
    Given the engine without a write token has walked Sustenaut/notifier
    When the person presses Fulfil for the unit "notifier" of "Sustenaut/notifier"
    Then the press is refused, saying "fulfils nothing"

  Scenario: The page offers a fulfil to the signed in person with the role, at the top and on the unit
    Given the engine has walked Sustenaut/notifier
    When the person opens the service page
    Then Fulfil notifier can be pressed, at the top and on the unit

  Scenario: The role counts in any of oauth2-proxy's group lines
    Given the engine has walked Sustenaut/notifier
    When the person, with the role on the second of two group lines opens the service page
    Then Fulfil notifier can be pressed, at the top and on the unit

  Scenario Outline: Fulfil is shown disabled, saying why, when it cannot be pressed
    Given the engine has walked Sustenaut/notifier
    And <situation>
    When <viewer> opens the service page
    Then Fulfil notifier is shown disabled, at the top and on the unit, saying "<why>"

    Examples:
      | situation                                   | viewer                      | why                                                  |
      | nothing more                                | no one signed in            | Sign in with the role convergence to fulfil          |
      | every need is ready                         | the person                  | Nothing to fulfil: every need is ready               |
      | the need left is a proposal                 | the person                  | Nothing the engine can fulfil                        |
      | a request to fulfil the unit is open        | the person                  | A request to fulfil this unit is already open        |
      | a walk of Sustenaut/notifier is running now | the person                  | A walk of this service is running                    |

  Scenario: A signed-in person without the role is turned away from the service page
    Given the engine has walked Sustenaut/notifier
    When the person without the role opens the service page
    Then the answer is 403
    And the answer includes "is open to every team member"

  Scenario: An engine without a write token shows Fulfil disabled
    Given the engine without a write token has walked Sustenaut/notifier
    When the person opens the service page
    Then Fulfil notifier is shown disabled, at the top and on the unit, saying "no installation token that may write"

  Scenario: A Fulfil posted while a request for the unit is open is refused, saying why
    Given the engine has walked Sustenaut/notifier
    And a request to fulfil the unit is open
    When the person posts the Fulfil form they had
    Then the answer is 409
    And the answer includes "already open"

  Scenario: A fulfil from the page runs and its request page says how it went
    Given the engine has walked Sustenaut/notifier
    When the person posts the Fulfil form and the walk makes it ready
    Then the answer sends them to the request's page
    And the request's page says it is done, approved by the person
    And the old Fulfil link leads to the request's page

  Scenario: A fulfil the engine refuses is said
    Given the engine has walked Sustenaut/notifier
    When the person posts the Fulfil form for the unit "x"
    Then the answer is 409
    And the answer includes "no such unit"

  Scenario: A press the journal refuses starts nothing
    Given the engine has walked Sustenaut/notifier
    And storage refuses every write
    When the person posts the Fulfil form and the walk makes it ready
    Then the answer is 409
    And the answer includes "the journal refused it"
    And no Fulfil walk ran

  Scenario: A round gets the read path's google credential
    Given the engine with a Google pool
    When it walks Sustenaut/notifier
    Then the walk's Google credential is the read path's
    And the result's "CLOUDSDK_CORE_DISABLE_USAGE_REPORTING" is "true"

  Scenario: A fulfil gets the same read path, since no walk makes a Google key
    Given the engine with a Google pool has walked Sustenaut/notifier
    When the person presses Fulfil for the unit "notifier" and the walk makes it ready
    Then the fulfil got the read path's google credential

  Scenario: Without a pool no walk gets a google credential
    Given the engine
    When it walks Sustenaut/notifier
    Then the result has no key starting "CLOUDSDK_"

  Scenario Outline: A fulfil without the person, the role, this site or their form is refused
    Given the engine has walked Sustenaut/notifier
    When <asker> posts a fulfil with <form>
    Then the answer is 403

    Examples:
      | asker                          | form                      |
      | no one signed in               | their form                |
      | the person without the role    | their form                |
      | the person, from another site  | their form                |
      | the person                     | a form with another token |
      | another person                 | their form                |
