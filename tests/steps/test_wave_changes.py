"""Steps for the check of a version update's merge (wave_changes.feature), against GitHub's answers as data."""

from __future__ import annotations

import base64
import copy
import json
from types import SimpleNamespace

import pytest
from pubfleet.cycles import Repo
from pytest_bdd import given, parsers, scenarios, then, when

from convergence.packages import Package, Releases
from convergence.wave_changes import VERSION_UPDATES, Unfit, checker, names_of

scenarios("wave_changes.feature")

LAST, HEAD, MERGE, TREE = "a" * 40, "b" * 40, "c" * 40, "d" * 40
TAGS = {"pubbase": "5" * 40, "pubrel": "6" * 40}
RELEASES = "https://github.com/Sustenaut/{}/releases/download"
WORDS = {"{line}": "\n", "{c1}": "1" * 40, "{c2}": "2" * 40, "{pubrel}": TAGS["pubrel"], "{pubbase-c}": TAGS["pubbase"],
         "{pubbase}": RELEASES.format("pubbase"), "{old}": "sha256=" + "e" * 64, "{new}": "sha256=" + "f" * 64,
         "{c64}": "c" * 64, "{d64}": "d" * 64}


class Update:
    """One merged pull request, as GitHub gives it: changed by the steps, then read by the check."""

    def __init__(self) -> None:
        self.repository = "Sustenaut/own"
        self.versions = {"Sustenaut/pubbase": "0.3.0", "Sustenaut/pubrel": "0.12.0"}
        self.head = HEAD
        self.files: list[dict] = []
        self.merge = {"parents": [{"sha": LAST}, {"sha": HEAD}], "committer": {"login": "web-flow"},
                      "commit": {"verification": {"verified": True}, "tree": {"sha": TREE}}}
        self.pull = {"merged": True, "merge_commit_sha": MERGE, "head": {"sha": HEAD}, "base": {"ref": "main"},
                     "merged_by": {"login": "sustenaut-nightly[bot]"}}
        self.compared = {"status": "ahead", "merge_base_commit": {"sha": LAST}, "files": self.files,
                         "commits": [{"sha": HEAD, "commit": {"tree": {"sha": TREE}}}]}
        self.contents: dict[str, object] = {}
        self.change = self.why = None

    def file(self, path: str, status: str = "modified", before: str | None = None, after: str | None = None) -> None:
        self.files.append({"filename": path, "status": status})
        for at, text in ((LAST, before), (HEAD, after)):
            if text is not None:
                self.contents[f"{path}?ref={at}"] = {"type": "file", "encoding": "base64",
                                                     "content": base64.b64encode(text.encode()).decode()}

    def get(self, path: str):
        tag = {"sha": "7" * 40, "type": "tag"}  # pubbase's tags are annotated
        api = f"/repos/{self.repository}"
        return {f"{api}/commits/{MERGE}": self.merge, f"{api}/pulls/7": self.pull, f"{api}/compare/{LAST}...{HEAD}": self.compared,
                "/repos/sustenaut/pubrel/git/ref/tags/v0.12.0": {"object": {"type": "commit", "sha": TAGS["pubrel"]}},
                "/repos/sustenaut/pubbase/git/ref/tags/v0.3.0": {"object": tag},
                f"/repos/sustenaut/pubbase/git/tags/{'7' * 40}": {"object": {"type": "commit", "sha": TAGS["pubbase"]}},
                **{f"{api}/contents/{key}": found for key, found in self.contents.items()}}.get(path)


def seen(name: str) -> SimpleNamespace:
    """A repository as repositories.py read it: what it releases, and what its files call it."""
    if name == "own":
        return SimpleNamespace(releases=None)  # a private one: nothing is known of its packages
    return SimpleNamespace(releases=Releases([Package(name)], needs=Repo(f"Sustenaut/{name}", names={
        "pubtestrules" if name == "pubtest" else name, f"repo:sustenaut/{name}"})))


NAMES = {f"Sustenaut/{n}": names_of(f"Sustenaut/{n}", seen(n)) for n in ("pubbase", "pubrel", "pubrules", "integrations", "pubtest", "own")}


@pytest.fixture
def u() -> Update:
    return Update()


# --- The merge -------------------------------------------------------------------------------


@given("an update that changes the requirements")
def requirements(u: Update) -> None:
    u.file("tests/requirements.txt", before="pubbase==0.2.0\n", after="pubbase==0.3.0\n")


def _many(u: Update) -> None:
    u.compared["files"] = u.files * 300


WRONG = {
    "the report names no commit": lambda u: setattr(u, "head", ""),
    "GitHub has no such commit": lambda u: setattr(u, "merge", None),
    "another commit was merged with it": lambda u: u.merge["parents"].append({"sha": "9" * 40}),
    "the merge isn't signed": lambda u: u.merge["commit"]["verification"].update(verified=False),
    "a person made the merge themselves": lambda u: u.merge["committer"].update(login="schryer"),
    "the pull request is another one": lambda u: u.pull.update(merge_commit_sha="9" * 40),
    "the pull request was for another branch": lambda u: u.pull["base"].update(ref="other"),
    "a person merged it": lambda u: u.pull["merged_by"].update(login="schryer"),
    "GitHub doesn't say who merged it": lambda u: u.pull.update(merged_by=None),
    "it was made on an older commit": lambda u: u.compared["merge_base_commit"].update(sha="9" * 40),
    "the merge holds something else": lambda u: u.merge["commit"]["tree"].update(sha="9" * 40),
    "it changed nothing": lambda u: u.files.clear(),
    "it changed 300 files": _many,
    "a file was renamed": lambda u: u.files[0].update(filename="old.txt", status="renamed"),
    "a file is over GitHub's size": lambda u: u.contents[f"tests/requirements.txt?ref={HEAD}"].update(encoding="none", content="")}


@given(parsers.re("(?P<what>" + "|".join(WRONG) + ")$"))
def wrong(u: Update, what: str) -> None:
    WRONG[what](u)


# --- Lines and files -------------------------------------------------------------------------


@given(parsers.re(r'an update of "(?P<file>[^"]+)" from "(?P<before>.+)" to "(?P<after>.+)"$'))
def of_lines(u: Update, file: str, before: str, after: str) -> None:
    for word, text in WORDS.items():
        before, after = before.replace(word, text), after.replace(word, text)
    u.file(file, before=f"{before}\n", after=f"{after}\n")


@given(parsers.re(r'an update where "(?P<file>[^"]+)" is (?P<how>new|changed|removed)$'))
def of_file(u: Update, file: str, how: str) -> None:
    u.file(file, {"new": "added", "changed": "modified", "removed": "removed"}[how])


@given(parsers.parse('the update is of "{repository}"'))
def of_repository(u: Update, repository: str) -> None:
    u.repository = repository


@given(parsers.parse('it has a new "{file}" too'))
def of_another(u: Update, file: str) -> None:
    u.file(file, "added")


@given(parsers.re("the wave released (?P<what>nothing else|pubrules too|integrations too)$"))
def released_too(u: Update, what: str) -> None:
    if what != "nothing else":
        u.versions[f"Sustenaut/{what.removesuffix(' too')}"] = "0.90.0"


# --- Locks -----------------------------------------------------------------------------------


def entry(name: str, version: str, *hashes: str, url: str = "", via: str = "own") -> str:
    pin = f"{name} @ {url}" if url else f"{name}=={version}"
    return "".join([f"{pin} \\\n", *(f"    --hash=sha256:{h * 64} \\\n" for h in hashes)])[:-3] + f"\n    # via {via}\n"


def lock(*entries: str, options: str = "", made: str = "") -> str:
    return "\n".join([f"# Generated by `pubrules lock`.{made}", "", *([options] if options else []), *entries])


def wheel(repository: str, name: str, version: str, owner: str = "Sustenaut") -> str:
    return f"https://github.com/{owner}/{repository}/releases/download/v{version}/{name}-{version}-py3-none-any.whl"


def cargo(version: str, source: str = "registry+https://github.com/rust-lang/crates.io-index") -> str:
    return f'version = 4\n\n[[package]]\nname = "pubbase"\nversion = "{version}"\nsource = "{source}"\nchecksum = "{"e" * 64}"\n'


BASE, PARSE, TEST = entry("pubbase", "0.2.0", "1"), entry("parse", "1.20.2", "2"), entry("pubtestrules", "0.9.1", "3")
NEW = entry("pubbase", "0.3.0", "4")
OLD = lock(BASE, PARSE, TEST)
LOCKS = {
    "pubbase moves, by name": lock(NEW, PARSE, TEST),
    "pubbase moves, by address": (lock(entry("pubbase", "", "1", url=wheel("pubbase", "pubbase", "0.2.0"))),
                                  lock(entry("pubbase", "", "4", url=wheel("pubbase", "pubbase", "0.3.0") + "#sha256=" + "4" * 64))),
    "pubbase and a package of others move": lock(NEW, entry("parse", "1.21.0", "5", "6"), TEST),
    "a package of others is new": lock(BASE, PARSE, TEST, entry("six", "1.17.0", "7")),
    "a package of others has more files": lock(BASE, entry("parse", "1.20.2", "2", "5"), TEST),
    "only what needs a package is said otherwise": lock(BASE, entry("parse", "1.20.2", "2", via="other"), TEST),
    "pubbase moves to another version": lock(entry("pubbase", "0.4.0", "4"), PARSE, TEST),
    "pubbase comes from somebody else": lock(entry("pubbase", "", "4", url=wheel("pubbase", "pubbase", "0.3.0", "mallory")), PARSE, TEST),
    "pubbase has another hash alone": (lock(NEW), lock(entry("pubbase", "0.3.0", "5"))),
    "pubtest moves too": lock(NEW, PARSE, entry("pubtestrules", "0.9.2", "5")),
    "a package of our owner moves too": (lock(entry("unknown", "", "1", url=wheel("unknown", "unknown", "0.1.0"))),
                                         lock(entry("unknown", "", "2", url=wheel("unknown", "unknown", "0.2.0")))),
    "a package of others comes from an address": lock(BASE, entry("parse", "", "2", url="https://example.org/parse.whl"), TEST),
    "an option changes": lock(BASE, PARSE, TEST, options="--extra-index-url https://example.org/"),
    "how it is made changes": lock(BASE, PARSE, TEST, made=" --index-url https://example.org/")}
CARGO = {"a crate of ours moves": (cargo("0.2.0"), cargo("0.3.0")),
         "a crate comes from somewhere new": (cargo("0.2.0"), cargo("0.3.0", "git+https://example.org/pubbase")),
         "Cargo's isn't one": (cargo("0.2.0"), "[[package]]\n")}


@given(parsers.re("an update of a lock where (?P<what>.+)$"))
def of_lock(u: Update, what: str) -> None:
    if what in CARGO:
        return u.file("Cargo.lock", before=CARGO[what][0], after=CARGO[what][1])
    texts = LOCKS[what]
    before, after = texts if isinstance(texts, tuple) else (OLD, texts)
    u.file("tests/requirements.lock", before=before, after=after)


# --- pubrules.json ---------------------------------------------------------------------------

TOOL = {"crate": "pubrel", "git": "https://github.com/Sustenaut/pubrel.git", "tag": "v0.11.0"}
OTHER = {"crate": "other", "git": "https://github.com/Sustenaut/other", "tag": "v0.11.0"}
CONFIG = {"kind": "library", "ci": {"release": {"pubrel": "0.11.0"}, "tools": [TOOL, OTHER]}, "wheel": {"pypi": True},
          "exceptions": [{"rule": "X-01", "reason": "old", "until": "2027-01-01"}], "go-live": {"a": 1}}
WAIVED = {"rule": "TEST-04", "reason": "new", "until": "2027-01-31"}


def config(edit, start: dict | None = None) -> tuple[str, str]:
    was = {**copy.deepcopy(CONFIG), **(start or {})}
    now = copy.deepcopy(was)
    edit(now)
    return json.dumps(was, indent=2), json.dumps(now, indent=2)


def _named_first(now: dict) -> None:
    now["ci"]["release"] = {"pubrel": "0.12.0"}


def _bitwarden(now: dict) -> None:
    del now["signing_keys"]
    now["bitwarden"] = {"version": 1, "signing_keys": []}


def _renamed(value: dict):
    def edit(now: dict) -> None:
        del now["go-live"]
        now["service-needs"] = value
    return edit


CONFIGS = {
    "pubrel moves": config(lambda c: c["ci"]["release"].update(pubrel="0.12.0")),
    "pubrel is named for the first time": config(_named_first, {"ci": {"release": True}}),
    "pubrel moves to another version": config(lambda c: c["ci"]["release"].update(pubrel="0.13.0")),
    "a tool moves": config(lambda c: c["ci"]["tools"][0].update(tag="v0.12.0")),
    "a tool that wasn't released moves": config(lambda c: c["ci"]["tools"][1].update(tag="v0.12.0")),
    "a tool comes from somewhere else": config(lambda c: c["ci"]["tools"][0].update(git="https://example.org/pubrel")),
    "a tool is new": config(lambda c: c["ci"]["tools"].append(TOOL)),
    "the release label is switched on": config(lambda c: c["ci"]["release"].update(label=True)),
    "it isn't JSON any more": (json.dumps(CONFIG), "{"),
    "a rule is waived": config(lambda c: c["exceptions"].append(WAIVED)),
    "an old waiver changes": config(lambda c: c["exceptions"][0].update(until="2028-01-01")),
    "go-live is called service-needs": config(_renamed(CONFIG["go-live"])),
    "service-needs says something else": config(_renamed({"a": 2})),
    "wheel is new": config(lambda c: c.update(wheel={"pypi": True}), {"wheel": None}),
    "wheel changes": config(lambda c: c.update(wheel=False)),
    "the old secrets blocks become bitwarden": config(_bitwarden, {"signing_keys": []}),
    "bitwarden changes by itself": config(lambda c: c.update(bitwarden={"version": 2}), {"bitwarden": {"version": 1}}),
    "its kind changes": config(lambda c: c.update(kind="service"))}


@given(parsers.re("an update of pubrules.json where (?P<what>.+)$"))
def of_config(u: Update, what: str) -> None:
    before, after = CONFIGS[what]
    if what == "wheel is new":
        before = json.dumps({k: v for k, v in json.loads(before).items() if k != "wheel"})
    u.file("pubrules.json", before=before, after=after)


# --- The check -------------------------------------------------------------------------------


@when("the engine checks it")
def checks(u: Update) -> None:
    try:
        u.change = checker(u, VERSION_UPDATES, u.versions, NAMES)().accepted(u.repository, LAST, u.head, MERGE, "7")
    except Unfit as e:
        u.why = str(e)


@then(parsers.re(r'it is taken, having moved (?:nothing|"(?P<moved>[^"]+)")(?:, and of others "(?P<outside>[^"]+)")?'
                 r'(?:, and waived "(?P<waived>[^"]+)")?$'))
def taken(u: Update, moved: str | None, outside: str | None, waived: str | None) -> None:
    assert u.why is None, u.why
    assert (u.change.moved, u.change.outside, u.change.waived) == tuple(x.split("; ") if x else [] for x in (moved, outside, waived))


@then(parsers.re(r'it is not taken: "(?P<why>.+)"$'))
def not_taken(u: Update, why: str) -> None:
    assert u.why == why, u.change
