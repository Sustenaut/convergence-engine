Feature: The engine's heartbeat metric
  With CALL_LOG_METRIC_SECONDS, the engine's storage sink writes a heartbeat to Cloud
  Monitoring, as sustenaut-heartbeat through Workload Identity, with no key. pubrules.json
  declares the variable with the default null (no heartbeat), deploy.yml renders it into the
  ConfigMap settings, unset as "", and the pod reads it from there. The credential and its
  variables are the engine process's alone: no walk is given them, and the walks' own Google
  token stays as it is.

  Scenario: Without CALL_LOG_METRIC_SECONDS there is no heartbeat, unset or empty
    When I read the default of CALL_LOG_METRIC_SECONDS and what the code does without it
    Then the result is:
      """
      {"declared": true, "default": null, "unset gives": null, "empty gives": null, "deploy.yml renders it": true}
      """

  Scenario: Without CALL_LOG_DEADLINE_SECONDS the call log keeps its two-minute cycle, unset or empty
    When I read the default of CALL_LOG_DEADLINE_SECONDS and what the code does without it
    Then the result is:
      """
      {"declared": true, "default": null, "unset gives": null, "empty gives": null, "deploy.yml renders it": true}
      """

  Scenario: The block is version 2, and declares and defaults those two, the executor's and release images and where releases are cut
    When I read pubrules.json's variables block
    Then the result is:
      """
      {"version": 2, "names": ["CALL_LOG_METRIC_SECONDS", "CALL_LOG_DEADLINE_SECONDS", "CONVERGENCE_IMAGE",
                               "CONVERGENCE_RELEASE_IMAGE", "CONVERGENCE_CUT"],
       "defaulted": ["CALL_LOG_DEADLINE_SECONDS", "CALL_LOG_METRIC_SECONDS", "CONVERGENCE_CUT", "CONVERGENCE_IMAGE",
                     "CONVERGENCE_RELEASE_IMAGE"],
       "deploy": "deploy.yml", "problems": []}
      """

  Scenario: The pod writes it as sustenaut-heartbeat, with its own projected token
    When I read the heartbeat's wiring in k8s/
    Then the result is:
      """
      {"a resource": true, "settings from": ["settings"], "credential file": "/etc/google-heartbeat/credential.json",
       "credential mounted at": ["/etc/google-heartbeat", true],
       "token mounted at": ["/var/run/secrets/google-heartbeat", true],
       "token file is the projected one": true, "audience is the credential's": true,
       "account is the need's": true, "pool is the need's": true, "ServiceAccount is the need's": true}
      """

  Scenario: The walks' Google token is as it was, and apart from the heartbeat's
    When I read the walks' Google token in k8s/engine.yaml
    Then the result is:
      """
      {"audience": "convergence-google-read", "path": "token",
       "pool": "projects/948171295184/locations/global/workloadIdentityPools/convergence",
       "account": "convergence-key-reader@sustenaut.iam.gserviceaccount.com",
       "mounted at": ["/var/run/secrets/google-read", true]}
      """

  Scenario: It beats as convergence_engine's engine, as the SLA names it
    When the engine's heartbeat is made with CALL_LOG_METRIC_SECONDS "60" and the pod's credential
    Then the result is:
      """
      {"projects": ["convergence_engine"], "sender": "engine", "instance": "engine",
       "every_seconds": 60.0, "google_project": "sustenaut"}
      """

  Scenario: A beat that cannot go is counted, and raises nothing
    When the engine's heartbeat beats with no answer from Google
    Then the result is:
      """
      {"beat": false, "sent": 0, "failures": 1}
      """

  Scenario: What git, kubectl and the walks start from holds nothing of the heartbeat's
    When the pod's environment holds the heartbeat's variables
    Then the result is:
      """
      {"base": ["HOME", "KUBERNETES_SERVICE_HOST", "KUBERNETES_SERVICE_PORT", "PATH"],
       "heartbeat's in a round's walk": [], "heartbeat's in a Fulfil's walk": [],
       "a Fulfil's walk has its own": true}
      """
