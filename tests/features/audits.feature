Feature: Audit commits for labelled pull requests
  When a pull request carries the label release-<package>, pubrules' audit workflow
  prepares the package's quality audit report on its head and asks the engine to commit
  it, with its run's OIDC token. The engine commits that one file to the pull request's
  branch with its App, once it has checked the run is pubrules' own workflow at a release
  tag, that the token names this pull request, and that the pull request, its head and its
  label are as the report says. Every request past the workflow check is journaled.

  Background:
    Given pubrules' audit workflow runs at v0.60.0 on pubrules' main
    And the pull request Sustenaut/pubrel#7 is open with the head "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" and the label "release-pubrel"

  Scenario: A new report is committed to the pull request's branch
    When the audit run asks to commit "audit/pubrel-0.9.3.md" audited at the head
    Then the answer is 201
    And the audit commit is "committed"
    And the engine wrote "audit/pubrel-0.9.3.md" to the branch "feature/x" with a token for "pubrel" alone
    And the write named no blob
    And the audit journal holds "committing", "committed"

  Scenario: After a restart, an audit commit is journaled after the earlier engine's last event
    Given an earlier engine journaled a "committed" audit commit
    And the engine has restarted
    When the audit run asks to commit "audit/pubrel-0.9.3.md" audited at the head
    Then the answer is 201
    And the audit journal holds "committed", "committing", "committed"

  Scenario: A repository's immutable subject claim is let in, with its own ids
    Given the audit run's token has an immutable sub
    When the audit run asks to commit "audit/pubrel-0.9.3.md" audited at the head
    Then the answer is 201
    And the audit commit is "committed"

  Scenario: A report the branch already holds is not committed again
    Given the branch already holds that report
    When the audit run asks to commit "audit/pubrel-0.9.3.md" audited at the head
    Then the answer is 200
    And the audit commit is "unchanged"
    And the engine wrote nothing
    And the audit journal holds "unchanged"

  Scenario: An older report is replaced, naming the blob it replaces
    Given the branch holds an older report with the blob "b10b"
    When the audit run asks to commit "audit/pubrel-0.9.3.md" audited at the head
    Then the answer is 201
    And the write named the blob "b10b"

  Scenario: pubrules' tag may be an annotated one
    Given pubrules' tag v0.60.0 is annotated
    When the audit run asks to commit "audit/pubrel-0.9.3.md" audited at the head
    Then the answer is 201

  Scenario: A run of an annotated tag names the tag object, as GitHub's token does
    Given pubrules' tag v0.60.0 is annotated
    And the audit run's token names the tag object as its workflow sha
    When the audit run asks to commit "audit/pubrel-0.9.3.md" audited at the head
    Then the answer is 201

  Scenario: The run's workflow claims are recorded with the request
    When the audit run asks to commit "audit/pubrel-0.9.3.md" audited at the head
    Then the audit journal's run records "job_workflow_ref", "job_workflow_sha", "event_name", "sub" and "ref"

  Scenario Outline: A run that is not pubrules' own audit workflow is refused, and nothing is journaled
    Given the audit run's token has <changed>
    When the audit run asks to commit "audit/pubrel-0.9.3.md" audited at the head
    Then the answer is <status>
    And the answer is the JSON:
      """
      {"refused": "<reason>"}
      """
    And the engine wrote nothing
    And the audit journal holds nothing

    Examples:
      | changed                                  | status | reason                |
      | the workflow of another repository       | 403    | not-pubrules-workflow |
      | another of pubrules' workflows           | 403    | not-pubrules-workflow |
      | pubrules' workflow on a branch           | 403    | not-pubrules-workflow |
      | pubrules' workflow at a tag not a version | 403   | not-pubrules-workflow |
      | a workflow sha that is not a commit id   | 403    | not-pubrules-workflow |
      | a workflow sha the tag does not name     | 403    | tag-moved             |
      | the event push                           | 403    | wrong-event           |

  Scenario: A tag that is not on pubrules' main is refused
    Given pubrules' v0.60.0 is not on its main
    When the audit run asks to commit "audit/pubrel-0.9.3.md" audited at the head
    Then the answer is 403
    And the answer is the JSON:
      """
      {"refused": "not-on-pubrules-main"}
      """

  Scenario: An annotated tag that names no commit is refused
    Given pubrules' tag v0.60.0 is annotated, but its tag object is gone
    When the audit run asks to commit "audit/pubrel-0.9.3.md" audited at the head
    Then the answer is 403
    And the answer is the JSON:
      """
      {"refused": "tag-moved"}
      """

  Scenario: An annotated tag that points at something other than a commit is refused
    Given pubrules' tag v0.60.0 is annotated, but its tag object points at a tree
    And the audit run's token names the tag object as its workflow sha
    When the audit run asks to commit "audit/pubrel-0.9.3.md" audited at the head
    Then the answer is 403
    And the answer is the JSON:
      """
      {"refused": "tag-moved"}
      """

  Scenario: A tag pubrules does not have is refused
    Given pubrules has no tag v0.60.0
    When the audit run asks to commit "audit/pubrel-0.9.3.md" audited at the head
    Then the answer is 403
    And the answer is the JSON:
      """
      {"refused": "tag-moved"}
      """

  Scenario Outline: A request the pull request does not bear out is refused and journaled
    Given <given>
    When the audit run asks to commit "<path>" audited at <audited>
    Then the answer is <status>
    And the answer is the JSON:
      """
      {"refused": "<reason>"}
      """
    And the engine wrote nothing
    And the audit journal holds "refused"

    Examples:
      | given                                            | path                  | audited          | status | reason                   |
      | the request's content sha256 is another          | audit/pubrel-0.9.3.md | the head         | 400    | content-sha256-differs   |
      | nothing else                                     | src/main.rs           | the head         | 400    | bad-path                 |
      | nothing else                                     | audit/pubrel.md       | the head         | 400    | bad-path                 |
      | the audit run's token names another pull request | audit/pubrel-0.9.3.md | the head         | 403    | not-this-pr              |
      | the audit run's token's sub is another           | audit/pubrel-0.9.3.md | the head         | 403    | not-this-pr              |
      | the audit run's token's immutable sub is another | audit/pubrel-0.9.3.md | the head         | 403    | not-this-pr              |
      | nothing else                                     | audit/pubrel-0.9.3.md | an older commit  | 409    | report-of-another-commit |
      | nothing else                                     | audit/pubrel-0.9.3.md | no commit at all | 409    | report-of-another-commit |
      | nothing else                                     | audit/pubrel-0.9.3.md | no front matter  | 409    | report-of-another-commit |
      | the pull request is closed                       | audit/pubrel-0.9.3.md | the head         | 409    | pr-closed                |
      | the pull request comes from a fork               | audit/pubrel-0.9.3.md | the head         | 403    | pr-from-a-fork           |
      | the pull request's head has moved                | audit/pubrel-0.9.3.md | the head         | 409    | head-moved               |
      | the pull request has lost its label              | audit/pubrel-0.9.3.md | the head         | 409    | not-labelled             |
      | nothing else                                     | audit/pubint-0.27.6.md | the head        | 409    | not-labelled             |
      | the pull request does not exist                  | audit/pubrel-0.9.3.md | the head         | 404    | no-such-pr               |

  Scenario Outline: A body that is not an audit commit is refused and journaled
    When the audit run posts the body <body>
    Then the answer is <status>
    And the answer is the JSON:
      """
      {"refused": "<reason>"}
      """
    And the audit journal holds "refused"

    Examples:
      | body                         | status | reason              |
      | a list                       | 400    | not-an-audit-commit |
      | with the pull request "7"    | 400    | bad-pr              |
      | with the pull request 0      | 400    | bad-pr              |
      | with a short head sha        | 400    | bad-head-sha        |
      | without content              | 400    | no-content          |
      | with 300 KB of content       | 413    | too-large           |

  Scenario Outline: A body the engine cannot read is refused before anything else
    When the audit run posts <raw>
    Then the answer is <status>
    And the answer is the JSON:
      """
      {"refused": "<reason>"}
      """
    And the audit journal holds nothing

    Examples:
      | raw                 | status | reason     |
      | text that is not JSON | 400  | not-json   |
      | 600 KB              | 413    | too-large  |

  Scenario: A branch that moves while the report is committed is refused
    Given GitHub refuses the write as a conflict
    When the audit run asks to commit "audit/pubrel-0.9.3.md" audited at the head
    Then the answer is 409
    And the answer is the JSON:
      """
      {"refused": "branch-moved"}
      """
    And the audit journal holds "committing", "refused"

  Scenario: A write GitHub refuses otherwise is refused
    Given GitHub refuses the write
    When the audit run asks to commit "audit/pubrel-0.9.3.md" audited at the head
    Then the answer is 502
    And the answer is the JSON:
      """
      {"refused": "commit-refused"}
      """

  Scenario: A commit the journal refuses is not made
    Given the audit journal refuses
    When the audit run asks to commit "audit/pubrel-0.9.3.md" audited at the head
    Then the answer is 503
    And the answer is the JSON:
      """
      {"refused": "journal-refused"}
      """
    And the engine wrote nothing

  Scenario: A commit made whose outcome the journal then refuses is still the run's answer
    Given the audit journal refuses after its first event
    When the audit run asks to commit "audit/pubrel-0.9.3.md" audited at the head
    Then the answer is 201
    And the engine's log says the outcome was not journaled

  Scenario Outline: A GitHub that does not answer lets nothing in
    Given GitHub <fails>
    When the audit run asks to commit "audit/pubrel-0.9.3.md" audited at the head
    Then the answer is 503
    And the answer is the JSON:
      """
      {"refused": "github-unavailable"}
      """
    And the engine wrote nothing

    Examples:
      | fails                         |
      | cannot be reached             |
      | answers 502                   |
      | answers 429                   |
      | answers 422 to pubrules' tag  |

  Scenario: A token GitHub will not let read is told apart from a GitHub that does not answer
    Given GitHub answers 403 to pubrules' tag
    When the audit run asks to commit "audit/pubrel-0.9.3.md" audited at the head
    Then the answer is 503
    And the answer is the JSON:
      """
      {"refused": "github-refused"}
      """

  Scenario: A commit token GitHub will not mint writes nothing
    Given the audit token cannot be minted
    When the audit run asks to commit "audit/pubrel-0.9.3.md" audited at the head
    Then the answer is 503
    And the answer is the JSON:
      """
      {"refused": "github-refused"}
      """
    And the engine wrote nothing
    And the audit journal holds "refused"

  Scenario: A ServiceAccount may not ask for an audit commit
    When the ServiceAccount integrations:app asks to commit "audit/pubrel-0.9.3.md"
    Then the answer is 403
    And the answer is the JSON:
      """
      {"refused": "not-a-run"}
      """

  Scenario: An engine with no audit commits says so
    Given the engine commits no audit reports
    When the audit run asks to commit "audit/pubrel-0.9.3.md" audited at the head
    Then the answer is 503
    And the answer is the JSON:
      """
      {"refused": "no-audit-commits"}
      """

  Scenario Outline: The other kinds are still asked from main alone
    When a run of a pull request asks for a <kind>
    Then the answer is 403
    And the answer is the JSON:
      """
      {"refused": "not-main"}
      """

    Examples:
      | kind    |
      | gate    |
      | fulfil  |
      | check   |
