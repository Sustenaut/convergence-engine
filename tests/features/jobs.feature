Feature: Live runs walked by a Job in the service's namespace
  With the Job executor, an approved run is walked by a Kubernetes Job, not by the engine:
  the engine makes the Job run-<id> in the namespace of the run's unit, and beside it a
  Secret, which the Job owns, holding the run's token and the GitHub installation token
  minted for the run, as an inline Fulfil gets one: it checks a private repository out. The Job runs as the namespace's
  own ServiceAccount, with the namespace's own credentials, checks the repository out at
  the commit of main the engine records on the run, and runs that commit's ./pubdeploy
  executor, which reads the run and posts its moves with the run's token. The engine holds
  the service's walk lock meanwhile, and watches the Job: one that failed or is gone before
  its executor posted its exit ends the run, executor lost.

  Scenario: An approved run makes its Job, exactly as written down, and its token's Secret
    Given the Job executor, and the live needs "k8s.secret:a" missing, "k8s.secret:b" missing after "k8s.secret:a"
    When a GitHub run asks for a live fulfil
    And the person approves the run
    Then the engine made the Job, as tests/golden/job.json has it for the run
    And it made the Secret "run-<id>" in "notifier", owned by the Job, holding the run's token and the GitHub token minted for the run
    And the Job reads that GitHub token from its Secret as GITHUB_TOKEN and GH_TOKEN, naming no credential itself
    And the Secret holds no credential of the engine's own
    And the Job walks on the plane, as the engine's own walks do, saying who approved the run
    And the run records the commit "cccccccccccccccccccccccccccccccccccccccc" and the image "ghcr.io/sustenaut/convergence-executor:1"
    And the journal notes "its Job run-<id> walks commit cccccccccccc in notifier"
    And nothing was walked by the engine itself

  Scenario: The secrets the engine gives a repository's walks reach its Job through the run's Secret alone
    Given the Job executor, and the live needs "k8s.secret:a" missing
    And the engine gives this repository's walks "READER_SECRET" from a file holding "reader-value"
    When a GitHub run asks for a live fulfil
    And the person approves the run
    Then the run's Secret holds "reader-value" for "READER_SECRET", which the Job reads as READER_SECRET

  Scenario: The Job's executor walks the run with its token, and the run ends as it reports
    Given the Job executor, and the live needs "k8s.secret:a" missing
    When a GitHub run asks for a live check
    And the run's executor posts the event "k8s.secret:a" from "waiting" to "checking"
    And the run's executor posts the event "k8s.secret:a" from "checking" to "ready"
    And the run's executor posts its exit 0
    And its Job completes
    Then the run ends "done" with "k8s.secret:a" ready
    And the service's walk lock is free again
    And a Job that ends now changes nothing on the ended run

  Scenario: A run's token reads and moves its own run only
    Given the Job executor, and the live needs "k8s.secret:a" missing
    When a GitHub run asks for a live check
    And the run's executor posts its exit 0
    And a second GitHub run asks for a live check
    Then the first run's token is refused on the second run's executor read and events, with 403

  Scenario: Stop reaches the Job through the run, which its executor reads
    Given the Job executor, and the live needs "k8s.secret:a" missing
    When a GitHub run asks for a live check
    And the run's executor posts the event "k8s.secret:a" from "waiting" to "checking"
    And the person stops the run
    Then the run, read with its token, says it is stopping
    And the Job is still there
    When the run's executor posts the event "k8s.secret:a" from "checking" to "stopped"
    And the run's executor posts its exit 0
    Then the run ends "stopped" with "k8s.secret:a" stopped

  Scenario Outline: A Job that ends before its executor's exit ends the run, executor lost
    Given the Job executor, and the live needs "k8s.secret:a" missing, "k8s.secret:b" missing after "k8s.secret:a"
    When a GitHub run asks for a live check
    And the run's executor posts the event "k8s.secret:a" from "waiting" to "checking"
    And its Job <ends>
    Then the run ends "failed" with "k8s.secret:a" failed, "k8s.secret:b" stopped
    And "k8s.secret:a" is "failed", saying "executor lost: <why>"
    And the service's walk lock is free again

    Examples:
      | ends                         | why                                         |
      | fails, as DeadlineExceeded   | its Job failed (DeadlineExceeded)           |
      | fails, saying no reason      | its Job failed (no reason given)            |
      | completes                    | its Job ended without the executor's exit   |
      | is gone                      | its Job is gone                             |
      | cannot be read, again and again | its Job could not be read (RuntimeError) |

  Scenario Outline: A pod that will not start by itself ends the run with why, not at the Job's deadline
    Given the Job executor, and the live needs "k8s.secret:a" missing
    When a GitHub run asks for a live check
    And <stuck>
    Then the run ends "failed" with "k8s.secret:a" stopped
    And the journal notes "executor lost: <why>"
    And the service's walk lock is free again

    Examples:
      | stuck | why |
      | its pod waits, as "ImagePullBackOff"                                        | its pod cannot start: ImagePullBackOff (the pod says ImagePullBackOff)    |
      | its pod waits, as "CreateContainerConfigError"                              | its pod cannot start: CreateContainerConfigError                          |
      | its pod waits, as "InvalidImageName"                                        | its pod cannot start: InvalidImageName                                    |
      | no node takes its pod                                                       | its pod was not scheduled in 0 s (0/1 nodes are available)                |
      | the Job's controller cannot make its pod, saying "serviceaccount pubdeploy-executor not found" | its Job could not make its pod (serviceaccount pubdeploy-executor not found) |

  Scenario: A pod that waits on its config only for a moment walks on
    Given the Job executor, and the live needs "k8s.secret:a" missing
    When a GitHub run asks for a live check
    And its pod waits, as "CreateContainerConfigError"
    And its pod runs
    And the run's executor posts the event "k8s.secret:a" from "waiting" to "checking"
    And the run's executor posts the event "k8s.secret:a" from "checking" to "ready"
    And the run's executor posts its exit 0
    Then the run ends "done" with "k8s.secret:a" ready

  Scenario: The run shows where its Job's pod is
    Given the Job executor, and the live needs "k8s.secret:a" missing
    When a GitHub run asks for a live check
    Then the journal notes "its Job has no pod yet"
    When its pod waits, as "ContainerCreating"
    Then the journal notes "its pod is Pending (ContainerCreating)"
    When its pod runs
    Then the journal notes "its pod is Running"
    When the run's executor posts the event "k8s.secret:a" from "waiting" to "checking"
    And the run's executor posts the event "k8s.secret:a" from "checking" to "ready"
    And the run's executor posts its exit 0
    Then the run ends "done" with "k8s.secret:a" ready

  Scenario: Pods the engine cannot read leave the run to its Job
    Given the Job executor, and the live needs "k8s.secret:a" missing
    When a GitHub run asks for a live check
    And its pods cannot be read
    And the run's executor posts the event "k8s.secret:a" from "waiting" to "checking"
    And the run's executor posts the event "k8s.secret:a" from "checking" to "ready"
    And the run's executor posts its exit 0
    Then the run ends "done" with "k8s.secret:a" ready

  Scenario: A Job the API server could not be asked about once is asked again
    Given the Job executor, and the live needs "k8s.secret:a" missing
    When a GitHub run asks for a live check
    And its Job cannot be read once
    And the run's executor posts the event "k8s.secret:a" from "waiting" to "checking"
    And the run's executor posts the event "k8s.secret:a" from "checking" to "ready"
    And the run's executor posts its exit 0
    Then the run ends "done" with "k8s.secret:a" ready

  Scenario Outline: A Job that cannot be made ends the run, and nothing walks
    Given the Job executor, and the live needs "k8s.secret:a" missing
    And <cause>
    When a GitHub run asks for a live check
    Then the run ends "failed" with "k8s.secret:a" stopped
    And "k8s.secret:a" is "stopped", saying "executor lost: its Job could not be made (<why>"
    And the service's walk lock is free again

    Examples:
      | cause                                         | why                                                    |
      | the cluster refuses to make it                | RuntimeError: jobs.batch is forbidden                  |
      | the service's deploy block names no such unit | ValueError: pubrules.json gives the unit notifier no namespace |
      | the clone's commit cannot be read             | ValueError: the clone's commit could not be read       |
      | the engine names no executor image            | ValueError: the engine names no executor image         |

  Scenario: A run whose service is being walked waits, then its needs are blocked, and no Job is made
    Given the Job executor, and the live needs "k8s.secret:a" missing
    When a GitHub run asks for a live fulfil
    And a walk of Sustenaut/notifier starts and keeps running
    And the person approves the run
    Then the run ends "failed" with "k8s.secret:a" blocked
    And no Job was made

  Scenario: An off-cluster unit that names its executor's namespace runs as a Job there, though the engine walks inline
    Given the inline engine, an off-cluster block whose executor namespace is "auth", and the live needs "auth.access:team" missing
    When a GitHub run asks for a live fulfil
    And the person approves the run
    Then the engine made the Job "run-<id>" in "auth", though it walks inline
    And nothing was walked by the engine itself

  Scenario: A person's Fulfil of such a unit is a live run their press approves, and it runs as the Job
    Given the inline engine, an off-cluster block whose executor namespace is "auth", and the live needs "auth.access:team" missing
    When the person presses Fulfil for the unit
    Then the engine made the Job "run-<id>" in "auth", though it walks inline
    And nothing was walked by the engine itself
    And the request's page links its run page

  Scenario: A Fulfil press of a unit whose deploy block can't be read starts nothing
    Given the inline engine, a deploy block that is not JSON, and the live needs "auth.access:team" missing
    When the person presses Fulfil for the unit
    Then the press is refused, saying "its deploy block could not be read"
    And no Job was made

  Scenario: A unit whose deploy block can't be read when the run starts is refused, not walked by the engine
    Given the inline engine, a deploy block that is not JSON, and the live needs "auth.access:team" missing
    When a GitHub run asks for a live fulfil
    And the person approves the run
    Then the run ends "failed" with "auth.access:team" stopped
    And nothing was walked by the engine itself
    And no Job was made
