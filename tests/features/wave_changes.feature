Feature: What a version update may change, between two tiers of a release wave
  The wave takes one kind of commit that came after its approval: a version update's. The engine reads
  that commit itself at GitHub, and whatever isn't known to be right leaves the package out. The wave
  here released pubbase 0.3.0, pubrel 0.12.0 and, only where it says so, pubrules and integrations.

  Rule: The merge is the process's own, of one commit, on top of the last one the wave took

    Scenario: A right merge is taken, and it is said what moved
      Given an update that changes the requirements
      When the engine checks it
      Then it is taken, having moved "pubbase 0.2.0 -> 0.3.0"

    Scenario Outline: It isn't taken when <what>
      Given an update that changes the requirements
      But <what>
      When the engine checks it
      Then it is not taken: "<why>"

      Examples:
        | what                                        | why                                              |
        | the report names no commit                  | the report names no merge                        |
        | GitHub has no such commit                   | something else was merged with it                |
        | another commit was merged with it           | something else was merged with it                |
        | the merge isn't signed                      | GitHub did not make the merge                    |
        | a person made the merge themselves          | GitHub did not make the merge                    |
        | the pull request is another one             | #7 is not the pull request of that merge         |
        | the pull request was for another branch     | #7 is not the pull request of that merge         |
        | a person merged it                          | schryer merged it                                |
        | GitHub doesn't say who merged it            | nobody GitHub names merged it                    |
        | it was made on an older commit              | it was not made on top of the last accepted commit |
        | the merge holds something else              | the merge holds something else than the commit   |
        | it changed nothing                          | GitHub doesn't show all it changed               |
        | it changed 300 files                        | GitHub doesn't show all it changed               |
        | a file was renamed                          | old.txt was renamed, which no update does        |
        | a file is over GitHub's size                | tests/requirements.txt can't be read             |

  Rule: In a line that pins something only its version, commit and hash may move, to what the wave released

    Scenario Outline: A pin that moves <how> is <answer>
      Given an update of "<file>" from "<before>" to "<after>"
      When the engine checks it
      Then it is <answer>

      Examples: Taken
        | how                       | file                       | before                                                          | after                                                                    | answer                                       |
        | by name                   | tests/requirements.txt     | pubbase==0.2.0                                                  | pubbase==0.3.0                                                           | taken, having moved "pubbase 0.2.0 -> 0.3.0" |
        | in its lower bound        | pyproject.toml             | "pubbase>=0.2.0,<0.5",                                          | "pubbase>=0.3.0,<0.5",                                                   | taken, having moved "pubbase 0.2.0 -> 0.3.0" |
        | by address                | requirements.in            | pubbase @ {pubbase}/v0.2.0/pubbase-0.2.0-py3-none-any.whl#{old} | pubbase @ {pubbase}/v0.3.0/pubbase-0.3.0-py3-none-any.whl#{new}          | taken, having moved "pubbase 0.2.0 -> 0.3.0" |
        | and gains its hash        | requirements.in            | pubbase @ {pubbase}/v0.2.0/pubbase-0.2.0-py3-none-any.whl       | pubbase @ {pubbase}/v0.3.0/pubbase-0.3.0-py3-none-any.whl#{new}          | taken, having moved "pubbase 0.2.0 -> 0.3.0" |
        | by its release's commit   | .github/workflows/own.yml  | uses: Sustenaut/pubrel/.github/workflows/r.yml@{c1} # v0.11.0   | uses: Sustenaut/pubrel/.github/workflows/r.yml@{pubrel} # v0.12.0        | taken, having moved "pubrel 0.11.0 -> 0.12.0" |
        | by that commit twice | .github/workflows/own.yml | uses: Sustenaut/pubrel/.github/workflows/r.yml@{c1} # v0.11.0{line}uses: Sustenaut/pubrel/.github/workflows/r.yml@{c1} # v0.11.0 | uses: Sustenaut/pubrel/.github/workflows/r.yml@{pubrel} # v0.12.0{line}uses: Sustenaut/pubrel/.github/workflows/r.yml@{pubrel} # v0.12.0 | taken, having moved "pubrel 0.11.0 -> 0.12.0" |
        | by an annotated tag       | main.tf                    | source = "github.com/Sustenaut/pubbase//m?ref={c1}" # v0.2.0    | source = "github.com/Sustenaut/pubbase//m?ref={pubbase-c}" # v0.3.0      | taken, having moved "pubbase 0.2.0 -> 0.3.0" |
        | as a setting              | .github/workflows/own.yml  | pubrel-version: v0.11.0                                         | pubrel-version: v0.12.0                                                  | taken, having moved "pubrel 0.11.0 -> 0.12.0" |
        | with its neighbour | pyproject.toml | ["pubbase>=0.2.0", "pubrel>=0.11.0"] | ["pubbase>=0.3.0", "pubrel>=0.12.0"] | taken, having moved "pubbase 0.2.0 -> 0.3.0; pubrel 0.11.0 -> 0.12.0" |
        | in a launcher | pubsec | fetch {pubbase}/v0.2.0/pubbase-0.2.0-py3-none-any.whl {c64} | fetch {pubbase}/v0.3.0/pubbase-0.3.0-py3-none-any.whl {d64} | taken, having moved "pubbase 0.2.0 -> 0.3.0" |

      Examples: Not taken
        | how                          | file                      | before                                                        | after                                                           | answer |
        | to another version           | tests/requirements.txt    | pubbase==0.2.0                                                | pubbase==0.4.0                                                  | not taken: "tests/requirements.txt moves pubbase to 0.4.0, and this wave released 0.3.0" |
        | with no release of its own   | tests/requirements.txt    | pubtest==0.2.0                                                | pubtest==0.3.0                                                  | not taken: "tests/requirements.txt moves 0.3.0, which is no pin of what this wave released" |
        | together with other words    | tests/requirements.txt    | pubbase==0.2.0                                                | pubbase[all]==0.3.0                                             | not taken: "tests/requirements.txt changed in more than its versions" |
        | with a line more             | tests/requirements.txt    | pubbase==0.2.0                                                | pubbase==0.3.0{line}other==1.0.0                                | not taken: "tests/requirements.txt has other lines" |
        | to a commit that isn't one   | .github/workflows/own.yml | uses: Sustenaut/pubrel/.github/workflows/r.yml@{c1} # v0.11.0 | uses: Sustenaut/pubrel/.github/workflows/r.yml@{c2} # v0.12.0   | not taken: ".github/workflows/own.yml pins the commit 222222222222, which is no release of this wave" |
        | in its hash alone            | requirements.in           | pubbase @ {pubbase}/v0.3.0/pubbase-0.3.0-py3-none-any.whl#{old} | pubbase @ {pubbase}/v0.3.0/pubbase-0.3.0-py3-none-any.whl#{new} | not taken: "requirements.in has another hash for the same version" |
        | beside one of ours that isn't out | pyproject.toml | ["pubtestrules>=0.2.0", "pubbase>=0.3.0"] | ["pubtestrules>=0.3.0", "pubbase>=0.3.0"] | not taken: "pyproject.toml moves 0.3.0, which is no pin of what this wave released" |
        | of others, beside ours | pyproject.toml | ["PyYAML>=6.0.0", "pubbase>=0.3.0"] | ["PyYAML>=0.3.0", "pubbase>=0.3.0"] | not taken: "pyproject.toml moves 0.3.0, which is no pin of what this wave released" |
        | to the version of its neighbour | pyproject.toml | ["pubbase>=0.2.0", "pubrel>=0.11.0"] | ["pubbase>=0.12.0", "pubrel>=0.3.0"] | not taken: "pyproject.toml moves pubbase to 0.12.0, and this wave released 0.3.0" |
        | of others, with ours in a comment | tests/requirements.txt | zizmor==1.2.0  # for pubbase | zizmor==0.3.0  # for pubbase | not taken: "tests/requirements.txt moves 0.3.0, which is no pin of what this wave released" |
        | in a comment | tests/requirements.txt | zizmor==1.2.0  # pubbase==0.2.0 | zizmor==1.2.0  # pubbase==0.3.0 | not taken: "tests/requirements.txt moves 0.3.0, which is no pin of what this wave released" |
        | of a longer name | tests/requirements.txt | pubbase-extra==0.2.0 | pubbase-extra==0.3.0 | not taken: "tests/requirements.txt moves 0.3.0, which is no pin of what this wave released" |
        | of an image | .github/workflows/own.yml | image: ghcr.io/sustenaut/pubrel:v0.11.0@sha256:{c64} | image: ghcr.io/sustenaut/pubrel:v0.12.0@sha256:{d64} | not taken: ".github/workflows/own.yml moves v0.12.0, which is no pin of what this wave released" |
        | of an image beside ours | main.tf | ["quay.io/o/p@sha256:{c64}", "pubrel>=0.11.0"] | ["quay.io/o/p@sha256:{d64}", "pubrel>=0.12.0"] | not taken: "main.tf moves dddddddddddd, which is no pin of what this wave released" |
        | to the commit of another release | .github/workflows/own.yml | uses: Sustenaut/pubrel/.github/workflows/r.yml@{c1} # v0.11.0 (pubbase) | uses: Sustenaut/pubrel/.github/workflows/r.yml@{pubbase-c} # v0.12.0 (pubbase) | not taken: ".github/workflows/own.yml pins the commit 555555555555, which is no release of this wave" |

  Rule: In a lock our packages are at the versions released, and the others that moved are named

    Scenario Outline: A lock where <what> is <answer>
      Given an update of a lock where <what>
      When the engine checks it
      Then it is <answer>

      Examples:
        | what                                          | answer                                                                     |
        | pubbase moves, by name                        | taken, having moved "pubbase 0.2.0 -> 0.3.0"                               |
        | pubbase moves, by address                     | taken, having moved "pubbase 0.2.0 -> 0.3.0"                               |
        | pubbase and a package of others move          | taken, having moved "pubbase 0.2.0 -> 0.3.0", and of others "parse 1.20.2 -> 1.21.0" |
        | a package of others is new                    | taken, having moved nothing, and of others "six none -> 1.17.0"            |
        | a package of others has more files            | taken, having moved nothing, and of others "parse 1.20.2, with other files" |
        | only what needs a package is said otherwise   | taken, having moved nothing                                                |
        | pubbase moves to another version              | not taken: "tests/requirements.lock moves pubbase to 0.4.0, and this wave released 0.3.0" |
        | pubbase comes from somebody else              | not taken: "tests/requirements.lock takes pubbase from somewhere else"        |
        | pubbase has another hash alone                | not taken: "tests/requirements.lock has another hash for the same pubbase" |
        | pubtest moves too                             | not taken: "tests/requirements.lock moves pubtestrules, which this wave did not release" |
        | a package of our owner moves too              | not taken: "tests/requirements.lock moves unknown, which this wave did not release" |
        | a package of others comes from an address     | not taken: "tests/requirements.lock takes parse from an address"           |
        | an option changes                             | not taken: "tests/requirements.lock changed in more than its packages"     |
        | how it is made changes                        | not taken: "tests/requirements.lock changed in more than its packages"     |
        | a crate of ours moves                         | taken, having moved "pubbase 0.2.0 -> 0.3.0"                               |
        | a crate comes from somewhere new              | not taken: "Cargo.lock takes a package from somewhere new"                 |
        | Cargo's isn't one                             | not taken: "Cargo.lock can't be read"                                      |

  Rule: Only the files an update has a use for are touched

    Scenario Outline: <file>, <how>, is <answer> <when>
      Given an update where "<file>" is <how>
      And the wave released <when>
      When the engine checks it
      Then it is <answer>

      Examples:
        | file                                | how      | when             | answer                                                              |
        | corpus/publets/x/unreleased/1.json  | new      | nothing else     | taken, having moved nothing                                         |
        | corpus/publets/x/unreleased/1.json  | changed  | nothing else     | not taken: "corpus/publets/x/unreleased/1.json was there already"   |
        | src/x/cublets.json                  | changed  | nothing else     | taken, having moved nothing                                         |
        | supply-chain/imports.lock           | changed  | nothing else     | taken, having moved nothing                                         |
        | supply-chain/config.toml            | changed  | pubrules too     | not taken: "supply-chain/config.toml is nothing an update may touch" |
        | supply-chain/audits.toml            | changed  | pubrules too     | not taken: "supply-chain/audits.toml is nothing an update may touch" |
        | src/x/code.py                       | changed  | pubrules too     | not taken: "src/x/code.py is nothing an update may touch"           |
        | src/x/new.py                        | new      | pubrules too     | not taken: "src/x/new.py is new"                                    |
        | src/x/code.py                       | removed  | pubrules too     | not taken: "src/x/code.py was removed, which no update does"        |
        | integrations.json                   | changed  | nothing else     | not taken: "integrations.json is nothing an update may touch"       |
        | integrations.json                   | changed  | integrations too | taken, having moved nothing                                         |
        | integrations.json                   | changed  | pubrules too     | taken, having moved nothing                                         |
        | AGENTS.md                           | changed  | nothing else     | not taken: "AGENTS.md is nothing an update may touch"               |
        | AGENTS.md                           | changed  | pubrules too     | taken, having moved nothing                                         |
        | .github/workflows/crates.yml        | new      | pubrules too     | taken, having moved nothing                                         |
        | .github/workflows/third-party.yml   | new      | pubrules too     | taken, having moved nothing                                         |
        | .github/workflows/third-party.yml   | new      | nothing else     | not taken: ".github/workflows/third-party.yml is new"               |

    Scenario Outline: In <repository>, pubrules' report on third-party updates as <file>, <how>, is <answer>
      Given an update where "<file>" is <how>
      And the update is of "<repository>"
      And the wave released pubrules too
      When the engine checks it
      Then it is <answer>

      Examples:
        | repository         | file                                   | how     | answer                                                              |
        | Sustenaut/own      | .github/workflows/third-party.yml      | new     | taken, having moved nothing                                         |
        | Sustenaut/own      | .github/workflows/third-party.yml      | changed | taken, having moved nothing                                         |
        | Sustenaut/own      | .github/workflows/outside-packages.yml | new     | not taken: ".github/workflows/outside-packages.yml is new"          |
        | Sustenaut/pubfleet | .github/workflows/outside-packages.yml | new     | taken, having moved nothing                                         |
        | Sustenaut/pubfleet | .github/workflows/outside-packages.yml | changed | taken, having moved nothing                                         |
        | Sustenaut/pubfleet | .github/workflows/third-party.yml      | new     | not taken: ".github/workflows/third-party.yml is new"               |

    Scenario: In pubfleet the lines of the workflow the others call are read
      Given an update of ".github/workflows/third-party.yml" from "run: one" to "run: two"
      And the update is of "Sustenaut/pubfleet"
      And the wave released pubrules too
      When the engine checks it
      Then it is not taken: ".github/workflows/third-party.yml changed in more than its versions"

    Scenario Outline: A new change row <where> is <answer>
      Given an update where "corpus/publets/x/unreleased/1.json" is new
      And it has a new "<file>" too
      When the engine checks it
      Then it is <answer>

      Examples:
        | where                     | file                               | answer                                                              |
        | for each of two packages  | corpus/publets/y/unreleased/1.json | taken, having moved nothing                                         |
        | more for the same package | corpus/publets/x/unreleased/2.json | not taken: "corpus/publets/x/unreleased got more than one new row" |

  Rule: pubrules.json, the tests' requirements and .gitignore change only as pubrules changes them

    Scenario Outline: pubrules.json where <what> is <answer>
      Given an update of pubrules.json where <what>
      And the wave released <when>
      When the engine checks it
      Then it is <answer>

      Examples:
        | what                                      | when         | answer                                                         |
        | pubrel moves                              | nothing else | taken, having moved "pubrel 0.11.0 -> 0.12.0"                  |
        | pubrel is named for the first time        | nothing else | taken, having moved "pubrel none -> 0.12.0"                    |
        | pubrel moves to another version           | nothing else | not taken: "pubrules.json moves pubrel to 0.13.0, which this wave did not release" |
        | a tool moves                              | nothing else | taken, having moved "pubrel 0.11.0 -> 0.12.0"                  |
        | a tool that wasn't released moves         | nothing else | not taken: "pubrules.json moves other to 0.12.0, which this wave did not release" |
        | a tool comes from somewhere else          | nothing else | not taken: "pubrules.json changed a tool"                      |
        | a tool is new                             | nothing else | not taken: "pubrules.json changed in its ci block"             |
        | the release label is switched on          | pubrules too | not taken: "pubrules.json changed in its ci block"             |
        | it isn't JSON any more                    | nothing else | not taken: "pubrules.json can't be read"                       |
        | a rule is waived                          | nothing else | not taken: "pubrules.json changed in exceptions"               |
        | a rule is waived                          | pubrules too | taken, having moved nothing, and waived "TEST-04 until 2027-01-31" |
        | an old waiver changes                     | pubrules too | not taken: "pubrules.json changed in exceptions"               |
        | go-live is called service-needs           | pubrules too | taken, having moved nothing                                    |
        | service-needs says something else         | pubrules too | not taken: "pubrules.json changed in go-live"                  |
        | wheel is new                              | pubrules too | taken, having moved nothing                                    |
        | wheel changes                             | pubrules too | not taken: "pubrules.json changed in wheel"                    |
        | the old secrets blocks become bitwarden   | pubrules too | taken, having moved nothing                                    |
        | bitwarden changes by itself               | pubrules too | not taken: "pubrules.json changed in bitwarden"                |
        | its kind changes                          | pubrules too | not taken: "pubrules.json changed in kind"                     |

    Scenario Outline: With pubrules, <file> where <what> is <answer>
      Given an update of "<file>" from "<before>" to "<after>"
      And the wave released pubrules too
      When the engine checks it
      Then it is <answer>

      Examples:
        | file                   | what                          | before                          | after                                           | answer                       |
        | tests/requirements.txt | sync's own pins move          | pubtestrules==0.9.0{line}x==1.0 | pubtestrules==0.9.1{line}pubdep==0.4.1{line}x==1.0 | taken, having moved nothing |
        | tests/requirements.txt | another line is new           | x==1.0                          | x==1.0{line}y==1.0                              | not taken: "tests/requirements.txt has other lines" |
        | .gitignore             | a line is new                 | a{line}b                        | a{line}new{line}b                               | taken, having moved nothing  |
        | .gitignore             | a line is gone                | a{line}b                        | a{line}new                                      | not taken: ".gitignore lost a line" |
        | tests/requirements.txt | a pin of sync's is from elsewhere | pubtestrules==0.9.0 | pubtestrules @ https://evil.example/x.whl | not taken: "tests/requirements.txt has other lines" |
