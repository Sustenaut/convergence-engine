Feature: oauth2-proxy lets through exactly the engine's bearer routes

  oauth2-proxy (k8s/oauth2-proxy.yaml) signs people in before anything reaches the engine.
  A route the engine checks by a bearer token of its own (a workflow run's OIDC token, a
  release's or a run's token, or a person's own token on the console's /console/ paths) needs
  a `--skip-auth-route` line there too: without it the
  proxy answers 401 or a redirect, with no `refused` of the engine's, as the first wave did.
  A line with no such route lets a request past sign-in for nothing.

  Scenario: Every bearer route of the engine has its skip-auth line
    Given oauth2-proxy's skip-auth lines
    When the engine's routes are read, and those that read a bearer token
    Then every bearer route is let through by a skip-auth line of its method
    And every skip-auth line lets through a bearer route, or the health check
