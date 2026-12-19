Feature: A release's cut Job has its objects signed with the approver's KMS key
  A verified release is cut by a Job of its own, which holds no key. Its pub posts each
  object to sign, with pubsign's request, to the engine with the release's own token. The
  engine signs only what it can name: the approver's key as KMS holds it, the purpose
  authored, the object the request's identifier names, the mu it recomputes, and an
  approval that is this one. Each signature is journaled before KMS is asked.

  Background:
    Given pubrules' release workflow runs at v0.60.0 on pubrules' main
    And the run 4321 of Sustenaut/pubrel in the environment "release-pubrel" was approved by "Schryer"
    And "Schryer" is an active member of package-release-squad
    And KMS holds the ML-DSA-87 key "release-pubrel-schryer"
    And the release run asked for a release of "pubrel"
    And the engine began cutting the release

  Scenario: The cut Job reads the approver's key version and its public key
    When the cut Job reads the release's key
    Then the answer is 200
    And the key is the approver's version 1, with the public key KMS holds

  Scenario: An object is signed with the approver's key, after it is journaled
    When the cut Job asks for a signature of a claim
    Then the answer is 200
    And the signature verifies over the claim with the approver's public key
    And the release journal's last event is signing the claim
    And KMS signed 1 mu

  Scenario: An object publet names by sha2-256, such as a domain generation, is signed too
    When the cut Job asks for a signature of a claim, named by its sha2-256 identifier
    Then the answer is 200
    And the signature verifies over the claim with the approver's public key
    And KMS signed 1 mu

  Scenario: The security claim that records this approval is signed, and its cut commit kept
    When the cut Job asks for a signature of a security claim recording this approval, cut at "e" * 40
    Then the answer is 200
    And the release's cut commit is "e" * 40

  Scenario Outline: A request that is not this release's to sign is refused, journaled, and KMS signs nothing
    When the cut Job asks for a signature of a claim, with <changed>
    Then the answer is <status>
    And the answer is the JSON:
      """
      {"refused": "<reason>"}
      """
    And KMS signed 0 mu
    And the release journal's last event refused a signature: "<reason>"

    Examples:
      | changed                                       | status | reason                 |
      | the purpose "endorse"                         | 403    | not-authored           |
      | another person's key                          | 403    | not-the-approvers-key  |
      | a public key KMS does not hold for it         | 403    | not-the-enrolled-key   |
      | a mu over other bytes                         | 400    | mu-differs             |
      | the identifier of other bytes                 | 400    | not-this-target        |
      | a field pubsign does not know                 | 400    | not-a-sign-request     |
      | version 2                                     | 400    | not-a-sign-request     |
      | the algorithm "ed25519"                       | 400    | not-a-sign-request     |
      | a mu that is not hexadecimal                  | 400    | bad-mu                 |
      | a public key of 32 bytes                      | 400    | bad-public-key         |
      | a target that is not base64                   | 400    | bad-target             |
      | an empty target                               | 413    | target-too-large       |
      | a target of over 1 MiB                        | 413    | target-too-large       |
      | a security claim recording another approver   | 403    | approval-differs       |
      | a security claim recording another plan       | 403    | approval-differs       |
      | a security claim recording no approval        | 403    | approval-missing       |
      | a security claim recording no approver        | 403    | approval-missing       |

  Scenario: A release signs at most 64 objects
    Given the cut Job has had 64 objects signed
    When the cut Job asks for a signature of a claim
    Then the answer is 429
    And the answer is the JSON:
      """
      {"refused": "too-many-signatures"}
      """

  Scenario Outline: Only the release's own Job, while it is cut, is answered
    When <who> asks the engine to sign a claim
    Then the answer is <status>
    And the answer is the JSON:
      """
      {"refused": "<reason>"}
      """
    And KMS signed 0 mu

    Examples:
      | who                                     | status | reason                 |
      | a caller with another token             | 403    | not-this-releases-job  |
      | a caller with no token                  | 401    | no-token               |
      | the cut Job of a release that ended     | 409    | not-cutting            |

  Scenario: A release that is not being cut gives no key
    Given the release has ended
    When the cut Job reads the release's key
    Then the answer is 409

  Scenario Outline: KMS saying no, or not answering, signs nothing
    Given KMS that <fails>
    When the cut Job asks for a signature of a claim
    Then the answer is <status>
    And the answer is the JSON:
      """
      {"refused": "<reason>"}
      """

    Examples:
      | fails                                 | status | reason           |
      | has no key for the approver           | 409    | no-release-key   |
      | refuses to sign                       | 502    | kms-refused      |
      | does not answer                       | 503    | kms-unavailable  |
      | gives a public key of the wrong size  | 502    | kms-refused      |

  Scenario: An object that is not a publet object's CBOR is not signed: it could hide a security claim
    When the cut Job asks for a signature of bytes that are not CBOR
    Then the answer is 400
    And the answer is the JSON:
      """
      {"refused": "not-a-publet-object"}
      """
    And KMS signed 0 mu

  Scenario: The engine names an object and its mu as pub does
    When the engine reads the request pub 0.6.0 prepared in tests/vectors/pub-sign-request.json
    Then the target's sha2-384 identifier is the request's message_id
    And the mu of the target's "authored" signing message is the request's mu

  Scenario: A refusal the journal does not take is still a refusal
    Given KMS that refuses to sign
    And the release journal refuses its next event but one
    When the cut Job asks for a signature of a claim
    Then the answer is 502

  Scenario: A journal that refuses the signature lets nothing be signed
    Given the release journal refuses
    When the cut Job asks for a signature of a claim
    Then the answer is 503
    And KMS signed 0 mu

  Scenario: An engine with no release signing answers 503
    Given the engine signs no releases
    When the cut Job asks for a signature of a claim
    Then the answer is 503
    And the answer is the JSON:
      """
      {"refused": "no-release-signing"}
      """

  Scenario: A release that is not verified is not cut
    Given the release has ended
    When the engine begins cutting the release
    Then the cut is refused: "not-verified"

  Scenario: A cut the journal refuses does not begin
    Given a second verified release
    And the release journal refuses
    When the engine begins cutting the second release
    Then the cut is refused: "journal-refused"
    And the second release is still "verified"

  Scenario: A request body that is not JSON, or too large, is refused
    When the cut Job posts text that is not JSON
    Then the answer is 400
    When the cut Job posts 3 MiB
    Then the answer is 413

  Scenario Outline: Only the CBOR a publet object is made of is read for approval rows
    When the engine reads the CBOR <hex>
    Then it reads <value>

    Examples:
      | hex                  | value                          |
      | a2616101616282f5f6   | {"a": 1, "b": [true, null]}    |
      | 20                   | -1                             |
      | f4                   | false                          |
      | 4201ff               | "bytes 01ff"                   |
      | 1903e8               | 1000                           |
      | c0                   | not CBOR: major type 6         |
      | fb3ff0000000000000   | not CBOR: major type 7         |
      | 0000                 | not CBOR: bytes after          |
      | 62ffff               | not CBOR: not UTF-8            |
      | 6261                 | not CBOR: past the end         |
      | a1f400               | not CBOR: a map key            |
      | a10100               | not CBOR: a map key            |
      | a2616101616102       | not CBOR: a map key twice      |
      | 18                   | not CBOR: a length             |
      | empty                | not CBOR: ends early           |
      | deep                 | not CBOR: nested too deep      |
