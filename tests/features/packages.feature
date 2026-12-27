Feature: The packages, and what waits to be released
  The console's Releases area reads each package of the fleet at /console/releases: its version, the
  changes that wait on main, and the release wave that would take it, by pubfleet's own arithmetic.

  Background:
    Given these repositories release a package
      | repository | package | released | needs |
      | base       | base    | 1.0.0    |       |
      | tool       | tool    | 0.2.0    | base  |
      | shop       | shop    |          | tool  |
    And the engine has looked at the repositories

  Scenario: Nothing waits
    When the console reads the packages
    Then "base" is at "1.0.0" and "shop" has no version yet
    And nothing waits in any wave
    And nothing is said to be wrong

  Scenario: What waits is each change on main, and a wave takes what nothing due is below
    Given "base" has the change "fixed: One bug less"
    And "base" has the change "added: One thing more"
    And "shop" has the change "added: Carts"
    When the engine looks again
    And the console reads the packages
    Then "base" waits with "fixed: One bug less, added: One thing more"
    And "base" is in wave 1, after ""
    And "shop" is in wave 2, after "base"
    And "tool" is in no wave

  Scenario: Packages that need each other are in no wave
    Given "base" needs "tool" too
    And "base" has the change "added: One"
    And "tool" has the change "added: Two"
    And "shop" has the change "added: Three"
    When the engine looks again
    And the console reads the packages
    Then "base" is in no wave
    And "shop" is in no wave

  Scenario: Internal changes alone are nothing to release, and are shown apart
    Given "base" has the change "internal: Moved to newer tools"
    And "tool" has the change "internal: Moved too"
    And "tool" has the change "fixed: One bug less"
    When the engine looks again
    And the console reads the packages
    Then "base" has the internal changes "Moved to newer tools"
    And "base" is in no wave
    And "tool" waits with "fixed: One bug less"
    And "tool" has the internal changes "Moved too"
    And "tool" is in wave 1, after ""

  Scenario: The packages of one repository are released by hand, each with its own tags
    Given "base" releases "cli" by v, and "core", with 99 other tags
    And "base" can publish its wheel
    And in "base", "core" has the change "added: Four"
    And "tool" has the change "added: Two"
    When the engine looks again
    And the console reads the packages
    Then the packages are "cli, core, shop, tool"
    And "cli" is at "1.2.0", and is released by hand
    And "core" is at "0.10.0", and is released by hand
    And "core" waits with "added: Four"
    And "core" is in no wave
    And "tool" is in wave 1, after ""
    And "cli" offers "repository.publish-wheel" of "Sustenaut/base"
    And "core" offers no job

  Scenario: A repository no wave reads is not named, whatever is wrong with it
    Given "tool" is private
    And "base" is not governed
    And "shop" has the change "added: Carts"
    And the engine has looked at the repositories
    And GitHub leaves files out of the tree of "tool"
    And "base" has a release.json of "[]"
    When the engine looks again
    And the console reads the packages
    Then the packages are "shop"
    And nothing is said to be wrong
    And "shop" is in wave 1, after ""

  Scenario: A private repository releases no package, and one without release.json has none
    Given "tool" is private
    And "base" has no release.json
    When the engine looks again
    And the console reads the packages
    Then the packages are "shop"

  Scenario Outline: What can't be read leaves no forecast, and is said
    Given "base" has the change "added: One"
    And <what>
    When the engine looks again
    And the console reads the packages
    Then it is said that "<says>"
    And "base" is in no wave

    Examples:
      | what                                   | says                                                    |
      | "tool" has a release.json of "[]"      | Sustenaut/tool: release.json can't be used.             |
      | "tool" has a change row of "{}"        | Sustenaut/tool: 1.json is no change row.                |
      | "tool" has a pyproject.toml of "["     | Sustenaut/tool: pyproject.toml could not be parsed      |
      | GitHub leaves files out of the tree of "tool" | Sustenaut/tool could not be read (RuntimeError). |
      | GitHub refuses "tool"                  | Sustenaut/tool could not be read (RuntimeError).        |

  Scenario: A repository not read yet leaves no forecast
    Given "base" has the change "added: One"
    And "shop" has the change "added: Carts"
    When the engine restarts and has read only "shop"
    And the console reads the packages
    Then the packages are "shop"
    And it is said that "2 of 3 repositories are not read yet."
    And "shop" is in no wave

  Scenario: Nor is anything said to be released before GitHub's first list
    When the engine restarts and has read nothing
    And the console reads the packages
    Then the packages are ""
    And it is said that "The repositories are not read yet."

  Scenario: A package offers the jobs of its releases
    Given "tool" can publish its wheel
    When the engine looks again
    And the console reads the packages
    Then "tool" offers "repository.publish-wheel" of "Sustenaut/tool"
    And "base" offers no job

  Scenario Outline: A release's own publishing is shown, whoever started nothing
    Given "tool" can publish its wheel
    And the release 0.2.0 of "tool" started its publishing, now "<github>"
    When the engine looks again
    And the console reads the packages
    Then publishing "tool" is "<state>", at version "0.2.0", by run 5
    And nothing is known of publishing "base"

    Examples:
      | github      | state   |
      | queued      | running |
      | in_progress | running |
      | success     | done    |
      | failure     | failed  |
      | cancelled   | failed  |

  Scenario: Publishing that no run is known of
    Given "tool" can publish its wheel
    And the release 0.1.0 of "tool" started its publishing, now "failure"
    When the engine looks again
    And the console reads the packages
    Then nothing is known of publishing "tool"

  Scenario: One that failed is done once it was published again from here
    Given "tool" can publish its wheel
    And the release 0.2.0 of "tool" started its publishing, now "failure"
    When the engine looks again
    And the console starts "repository.publish-wheel" with "repository=Sustenaut/tool, version=0.2.0"
    And GitHub's run of it is "in_progress"
    And the console reads the packages
    Then publishing "tool" is "running", at version "0.2.0", by run 7
    When GitHub's run of it ended "success"
    And the console reads the packages
    Then publishing "tool" is "done", at version "0.2.0", by run 7

  Scenario: One that failed is looked at until it was run again on GitHub, however late
    Given "tool" can publish its wheel
    And the release 0.2.0 of "tool" started its publishing, now "failure"
    When the engine looks again
    And an hour passed since anyone pushed
    And the release 0.2.0 of "tool" started its publishing, now "success"
    And the engine looks again
    And the console reads the packages
    Then publishing "tool" is "done", at version "0.2.0", by run 5
    When an hour passed since anyone pushed
    And the engine looks again
    Then GitHub was asked 1 time

  Scenario: An engine that reads no repositories has no packages
    When a console of an engine without them reads the packages
    Then the packages are ""

  Scenario: The next wave is started here too
    Given the fleet runs are "nightly" by fleet-nightly.yml and "wave" by release-wave.yml
    When the console reads the packages
    Then the jobs that release more than one are "fleet-run.wave"

  Scenario: One package is released by itself, in whatever wave it would go
    Given a wave may be asked for one package that is due
    And "base" has the change "added: One"
    And "shop" has the change "added: Carts"
    When the engine looks again
    And the console reads the packages
    Then "base" can be released by itself, by "fleet-run.wave"
    And "shop" is in wave 2, after "base"
    And "shop" can be released by itself, by "fleet-run.wave"
    And "tool" can't be released by itself
    When the console lists the jobs of repositories
    Then "fleet-run.wave" offers "every package that is due, base, shop" for "package"
    When the console starts "fleet-run.wave" with "package=base"
    Then GitHub started "release-wave.yml" of "Sustenaut/controlplane" on "main" with '{"package": "base"}'
    And the newest run is "Fleet run wave of base"

  Scenario: One package is released by itself while another can't be read
    Given a wave may be asked for one package that is due
    And "base" has the change "added: One"
    And GitHub refuses "tool"
    When the engine looks again
    And the console reads the packages
    Then "base" is in no wave
    And "base" can be released by itself, by "fleet-run.wave"

  Scenario: One package is not offered while a change row of its own can't be read
    Given a wave may be asked for one package that is due
    And "base" has a change row of "{}"
    And "base" has the change "added: One"
    When the engine looks again
    And the console reads the packages
    Then "base" can't be released by itself

  Scenario: A wave of every package names none
    Given a wave may be asked for one package that is due
    When the console starts "fleet-run.wave" with "package=*"
    Then GitHub started "release-wave.yml" of "Sustenaut/controlplane" on "main" with '{}'
    And the newest run is "Fleet run wave"

  Scenario: A package that is not due when Start is pressed is refused
    Given a wave may be asked for one package that is due
    When the console starts "fleet-run.wave" with "package=shop"
    Then it is refused: "Release: choose one of every package that is due"
    And GitHub started nothing

  Scenario: A package that was released since the last look is refused, and no longer offered
    Given a wave may be asked for one package that is due
    And "base" has the change "added: One"
    When the engine looks again
    And "base" has nothing more to release
    And the console starts "fleet-run.wave" with "package=base"
    Then it is refused: "Release: choose one of every package that is due"
    And GitHub started nothing
    When the console reads the packages
    Then nothing waits in any wave

  Scenario: The packages of a wave are looked at as it ends
    Given "base" has the change "added: One"
    When the engine looks again
    And "base" has nothing more to release
    And a wave of "base" and an unknown repository ends
    And the console reads the packages
    Then nothing waits in any wave

  Scenario: A start that failed is tried again for the same package, while it is due
    Given a wave may be asked for one package that is due
    And "base" has the change "added: One"
    When the engine looks again
    And GitHub refuses that start of "fleet-run.wave" with "package=base"
    And the console asks that run "again"
    Then GitHub started "release-wave.yml" of "Sustenaut/controlplane" on "main" with '{"package": "base"}'

  Scenario: Nor is it tried again for a package that was released meanwhile
    Given a wave may be asked for one package that is due
    And "base" has the change "added: One"
    When the engine looks again
    And GitHub refuses that start of "fleet-run.wave" with "package=base"
    And "base" has nothing more to release
    And the engine looks again
    And the console asks that run "again"
    Then it is refused: "Release: choose one of every package that is due"
    And GitHub started nothing
