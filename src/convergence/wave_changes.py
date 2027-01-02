"""What may change a package of a whole wave between its tiers, and the check of each such change
("One approval for a whole wave", build step 3).

PROCESSES are the automated processes whose merges a wave takes, though they came after its approval.
Each names the workflow that does it and the one that workflow calls, the GitHub App that merges for
it, and what it may touch. Start copies them into the wave, where they are part of what is approved
(whole_waves.py). Another process is a reviewed change here.

There is one: the version updates. When a tier is out, a package that waited for it moves to the
versions this wave released, before its own turn (pubfleet's wave-update.yml, `pubrules wave-pins`).

`accepted` is the whole check of one reported merge. The run's word counts for nothing: everything is
read from GitHub, and whatever isn't known to be right is Unfit, which leaves the package out.

- GitHub made and signed the merge, its parents are the last accepted commit and the reported one, and
  it holds what the reported one holds.
- The process's own App merged it. Where GitHub names nobody, that is a no.
- The reported commit is on top of the last accepted one, and GitHub shows every file it changed.
- Each file is one the process may touch, and none was deleted or renamed.
- In a line that pins something, only versions, commits and SHA-256s differ, and each is that of the
  release it belongs to: of the requirement, the address or the `uses:` it stands in (PINS).
- In a lock, a package of ours that moved is at exactly the version this wave released, and no other of
  ours moved. Each package of others that moved is named, for a person to see.
"""

from __future__ import annotations

import base64
import json
import re
import tomllib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from pubfleet.cycles import normal

from .waves import CONTROLPLANE
from .workflows import SHA

PUBRULES = "pubrules"
INTEGRATIONS = "integrations"
PUBREL = "pubrel"
CUT_OFF = 300  # files: GitHub's comparison shows no more
# What is not a sentence here is a list of paths: pubrules' whole-wave run shows each to whoever approves, and
# refuses the wave's list when a field is anything else.
VERSION_UPDATES: dict[str, Any] = {
    "name": "version updates",
    "does": "moves a package that waits to the versions this wave has just released",
    "workflow": f"{CONTROLPLANE}/.github/workflows/wave-update.yml",
    "calls": "Sustenaut/pubfleet/.github/workflows/wave-update.yml",
    "app": "sustenaut-nightly",
    "pins": ["**/*requirements*.txt", "**/*requirements*.in", "**/pyproject.toml", ".github/workflows/*.yml",
             ".github/workflows/*.yaml", "**/*.tf", "pubsec", "pubdeploy", "pubrules.json"],
    "locks": ["**/*.lock"],
    "generated": ["**/cublets.json", "supply-chain/imports.lock", "**/SUPPLY-CHAIN.md"],
    "added": ["**/publets/*/unreleased/*.json"],
    "with-integrations": ["integrations.json"],
    # What `pubrules sync` writes, when the wave released pubrules: `sync --check` judges these in CI.
    "with-pubrules": ["integrations.json", "pubrules", "pubsec", "pubdeploy", "with-secrets", "AGENTS.md", "pubrules.mk",
                      "pubrules-python.mk", "pubrules-ruff.toml", "rust-toolchain.toml", "tests/install-lock",
                      "tests/requirements-pubrules.txt", ".github/dependabot.yml", ".github/dependency-review-licenses.txt",
                      ".github/workflows/ci.yml", ".github/workflows/wheel.yml", ".github/workflows/crates.yml",
                      ".github/workflows/service-needs.yml", ".github/workflows/make-public.yml"],
    # The workflow that calls pubfleet's report on third-party updates, which sync owns too. In pubfleet,
    # third-party.yml is what the others call: sync has no say in it, so its lines are read as any other's.
    "report-with-pubrules": [".github/workflows/third-party.yml"],
    "report-with-pubrules-in-pubfleet": [".github/workflows/outside-packages.yml"],
    # Files sync reads, so `sync --check` doesn't judge them: only what it changes there itself.
    "a-little-with-pubrules": ["pubrules.json", "tests/requirements.txt", ".gitignore"],
}
PROCESSES = [VERSION_UPDATES]

TOKEN = re.compile(r"(?<![0-9A-Za-z])(?:[0-9a-f]{64}|[0-9a-f]{40})(?![0-9A-Za-z])|(?<![\w.])v?\d++\.\d++\.\d++(?![\w+]|\.\w)")
RELEASED_AT = re.compile(r"https://github\.com/(?P<slug>[^/\s]+/[^/\s]+)/releases/download/v(?P<version>\d+\.\d+\.\d+)/[\w.+-]+\.whl"
                         r"(?:#sha256=[0-9a-f]{64})?")
# What pins a release in a line. Only what is in `pins` may move, and the rest says of what it is.
COMMENT = re.compile(r"(?:^|\s)#")
V = r"v?\d++\.\d++\.\d++"
REQUIREMENT = re.compile(r"(?<![\w./@-])(?P<name>[A-Za-z0-9][\w.-]*+)(?:\[[\w, -]*+\])? ?"
                         r"(?P<pins>[=<>~!]=? ?[\w.*]++(?:, ?[=<>~!]=? ?[\w.*]++)*+)")
WHEEL = re.compile(r"https://github\.com/(?P<slug>[\w.-]+/[\w.-]+)/releases/download/(?P<pins>" + V + r"/[\w.+-]+\.whl(?:(?:#sha256=| )[0-9a-f]{64})?)")
REF = re.compile(r"""(?<![\w./:-])(?:(?:git::)?(?:https://)?github\.com/)?(?P<slug>[\w.-]++/[\w.-]++)(?:/[\w./-]++)?(?:@|\?ref=)"""
                 r"""(?P<pins>[0-9a-f]{40}(?:["']?\s+#\s*""" + V + r")?|" + V + ")")
SETTING = re.compile(r"""["']?pubrel-version["']?\s*:\s*["']?(?P<pins>""" + V + ")")
PINS = (REQUIREMENT, WHEEL, REF, SETTING)
AT_HASH = re.compile(r"(?<=\.whl)#sha256=[0-9a-f]{64}")
ENTRY = re.compile(r"(?P<name>[A-Za-z0-9][\w.-]*)(?:\[[^\]]*\])?\s*(?:==\s*(?P<version>[^\s;\\]+)|@\s*(?P<url>\S+))"
                   r"(?P<marker>\s*;[^\\]*)?\s*\\?")
HASH = re.compile(r"\s+--hash=sha256:(?P<hash>[0-9a-f]{64})\s*\\?")
SYNCED_PIN = re.compile(r"(?:pubtestrules|pubdep)(?:\[[\w, -]*\])? ?(?:==\d+\.\d+\.\d+|@ https://github\.com/Sustenaut/(?:pubtest|pubdep)"
                        r"/releases/download/v\d+\.\d+\.\d+/[\w.-]+\.whl(?:#sha256=[0-9a-f]{64})?)")
OLD_KEYS = {"signing_keys", "github_app", "secrets", "org_secrets"}  # sync moves them into `bitwarden`


class Unfit(Exception):
    """Why the wave doesn't take a change."""


@dataclass(frozen=True)
class Released:
    """What the wave released of one repository."""
    version: str
    names: frozenset[str]  # what it is called: the repository, and its packages on the registries


@dataclass
class Change:
    """What an accepted commit moved, as its files say."""
    moved: list[str] = field(default_factory=list)
    outside: list[str] = field(default_factory=list)
    waived: list[str] = field(default_factory=list)

    def say(self, where: list[str], line: str) -> None:
        if line not in where:
            where.append(line)


def matches(path: str, globs: Iterable[str]) -> bool:
    """Whether a path is one of these: `**/` is any folders or none, `*` stays within one name."""
    return any(re.fullmatch("".join({"**/": "(?:.*/)?", "*": "[^/]*"}.get(p, re.escape(p)) for p in re.split(r"(\*\*/|\*)", g)), path)
               for g in globs)


class Check:
    """One reported merge, against what the wave released and what `process` may touch."""

    def __init__(self, github: Any, process: Mapping[str, Any], released: Mapping[str, Released], ours: Iterable[str]):
        self.github, self.process, self.released = github, process, released
        self.owner = CONTROLPLANE.split("/", 1)[0].lower()
        self.ours = frozenset(ours)
        self.by_name = {name: r for r in released.values() for name in r.names}
        self.by_slug = {slug.lower(): r for slug, r in released.items()}
        self.slug_of = {name: slug for slug, r in self.by_slug.items() for name in r.names}
        self.rows: set[str] = set()  # the folders that got a new change row
        self.change = Change()
        self._commits: dict[str, str] = {}

    def accepted(self, repository: str, last: str, head: str, merge: str, number: str) -> Change:
        """What the merge moved; Unfit when it isn't exactly what this process may do."""
        if not SHA.fullmatch(head) or not SHA.fullmatch(merge) or not re.fullmatch(r"[1-9]\d{0,8}", number):
            raise Unfit("the report names no merge")
        api = f"/repos/{repository}"
        made = self.github.get(f"{api}/commits/{merge}") or {}
        commit = made.get("commit") or {}
        if [p.get("sha") for p in made.get("parents") or []] != [last, head]:
            raise Unfit("something else was merged with it")
        if (commit.get("verification") or {}).get("verified") is not True or (made.get("committer") or {}).get("login") != "web-flow":
            raise Unfit("GitHub did not make the merge")
        pull = self.github.get(f"{api}/pulls/{number}") or {}
        base = pull.get("base") or {}
        if pull.get("merged") is not True or pull.get("merge_commit_sha") != merge or (pull.get("head") or {}).get("sha") != head \
                or base.get("ref") != "main":
            raise Unfit(f"#{number} is not the pull request of that merge")
        by = str((pull.get("merged_by") or {}).get("login") or "")
        if by != f"{self.process['app']}[bot]":
            raise Unfit(f"{by or 'nobody GitHub names'} merged it")
        compared = self.github.get(f"{api}/compare/{last}...{head}") or {}
        commits, files = compared.get("commits") or [], compared.get("files") or []
        if compared.get("status") != "ahead" or (compared.get("merge_base_commit") or {}).get("sha") != last or not commits:
            raise Unfit("it was not made on top of the last accepted commit")
        if not files or len(files) >= CUT_OFF:
            raise Unfit("GitHub doesn't show all it changed")
        tree = ((commits[-1].get("commit") or {}).get("tree") or {}).get("sha")
        if commits[-1].get("sha") != head or not tree or (commit.get("tree") or {}).get("sha") != tree:
            raise Unfit("the merge holds something else than the commit")
        for each in files:
            self._file(repository, last, head, str(each.get("filename") or ""), str(each.get("status") or ""))
        return self.change

    def _has(self, name: str) -> bool:
        """Whether the wave released this repository of ours."""
        return f"{self.owner}/{name}" in self.by_slug

    def _file(self, repository: str, last: str, head: str, path: str, status: str) -> None:
        may = self.process
        if status not in ("added", "modified"):
            raise Unfit(f"{path} was {status or 'changed'}, which no update does")
        if matches(path, may["added"]):
            if status != "added":
                raise Unfit(f"{path} was there already")
            folder = path.rpartition("/")[0]
            if folder in self.rows:
                raise Unfit(f"{folder} got more than one new row")
            self.rows.add(folder)
            return
        report = may["report-with-pubrules" + ("-in-pubfleet" if repository.lower() == "sustenaut/pubfleet" else "")]
        if self._has(PUBRULES) and (matches(path, may["with-pubrules"]) or path in report) or \
                self._has(INTEGRATIONS) and matches(path, may["with-integrations"]):
            return
        if status == "added":
            raise Unfit(f"{path} is new")
        if matches(path, may["generated"]):
            return

        def both() -> tuple[str, str]:
            return self._text(repository, path, last), self._text(repository, path, head)
        if path == "pubrules.json":
            return self._config(*both())
        if self._has(PUBRULES) and matches(path, may["a-little-with-pubrules"]):
            before, after = both()
            if path == ".gitignore":
                rest = iter(after.splitlines())
                if not all(line in rest for line in before.splitlines()):
                    raise Unfit(f"{path} lost a line")
                return
            return self._pins(path, *(_unsynced(text) for text in (before, after)))
        if matches(path, may["locks"]):
            return self._lock(path, *both())
        if matches(path, may["pins"]):
            return self._pins(path, *(text.splitlines() for text in both()))
        raise Unfit(f"{path} is nothing an update may touch")

    def _text(self, repository: str, path: str, at: str) -> str:
        found = self.github.get(f"/repos/{repository}/contents/{quote(path)}?ref={at}")
        try:
            if found["type"] != "file" or found["encoding"] != "base64":  # one over 1 MB has no content here
                raise ValueError
            return base64.b64decode(found["content"]).decode("utf-8")
        except (KeyError, TypeError, ValueError):
            raise Unfit(f"{path} can't be read") from None

    # --- Lines that pin something --------------------------------------------------------------

    def _pins(self, path: str, before: list[str], after: list[str]) -> None:
        if len(before) != len(after):
            raise Unfit(f"{path} has other lines")
        for was, now in zip(before, after, strict=True):
            if was != now:
                self._line(path, was, now)

    def _line(self, path: str, was: str, now: str) -> None:
        """One changed line: the same but for versions, commits and hashes, each of them in a pin (PINS) of
        what this wave released, and exactly that release's. A wheel's address may gain its SHA-256."""
        if AT_HASH.search(now) and not AT_HASH.search(was):
            now = AT_HASH.sub("", now)
        if TOKEN.sub("*", was) != TOKEN.sub("*", now):
            raise Unfit(f"{path} changed in more than its versions")
        after = list(TOKEN.finditer(now))
        moved = [(a, t) for a, t in zip(TOKEN.findall(was), after, strict=True) if a != t[0]]
        for a, t in moved:
            pin = next(((m, slug) for m, slug in self._pinned(now) if m.start("pins") <= t.start() < m.end("pins")), None)
            if pin is None:
                raise Unfit(f"{path} moves {t[0][:12]}, which is no pin of what this wave released")
            m, slug = pin
            version = self.by_slug[slug].version
            if len(t[0]) == 40:
                if t[0] != self._commit(slug, version):
                    raise Unfit(f"{path} pins the commit {t[0][:12]}, which is no release of this wave")
            elif len(t[0]) == 64:  # the installer, or the launcher, checks the wheel at that address against it
                if m.re is not WHEEL or all(len(o[0]) == 64 for _, o in moved if m.start() <= o.start() < m.end()):
                    raise Unfit(f"{path} has another hash for the same version")
            elif t[0].removeprefix("v") != version:
                raise Unfit(f"{path} moves {slug.rpartition('/')[2]} to {t[0].removeprefix('v')}, and this wave released {version}")
            else:
                self.change.say(self.change.moved, f"{slug.rpartition('/')[2]} {a.removeprefix('v')} -> {version}")

    def _pinned(self, line: str) -> list[tuple[re.Match[str], str]]:
        """The pins in a line of what the wave released, each with its repository; none begins in a comment."""
        comment = COMMENT.search(line)
        end = comment.start() if comment else len(line)
        found = []
        for pattern in PINS:
            for m in pattern.finditer(line):
                said = m.groupdict()
                slug = said["slug"].lower().removesuffix(".git") if "slug" in said else self.slug_of.get(normal(said["name"])) \
                    if "name" in said else f"{self.owner}/{PUBREL}"
                if m.start() < end and slug in self.by_slug:
                    found.append((m, slug))
        return found

    def _commit(self, slug: str, version: str) -> str:
        """The commit a release's tag names."""
        if slug not in self._commits:
            found = (self.github.get(f"/repos/{slug}/git/ref/tags/v{version}") or {}).get("object") or {}
            if found.get("type") == "tag":
                found = (self.github.get(f"/repos/{slug}/git/tags/{found.get('sha')}") or {}).get("object") or {}
            self._commits[slug] = str(found.get("sha") or "")
        return self._commits[slug]

    # --- pubrules.json ---------------------------------------------------------------------------

    def _config(self, before: str, after: str) -> None:
        """Key by key: a tool's tag and pubrel's version, and with pubrules what its sync renames or adds."""
        try:
            was, now = json.loads(before), json.loads(after)
            was_ci, now_ci = was.pop("ci", {}), now.pop("ci", {})
            # `"release": true` says no more than an empty block.
            was_release, now_release = ({} if (block := ci.pop("release", True)) is True else dict(block) for ci in (was_ci, now_ci))
            was_tools, now_tools = was_ci.pop("tools", []), now_ci.pop("tools", [])
            was_pubrel, now_pubrel = was_release.pop("pubrel", ""), now_release.pop("pubrel", "")
        except (AttributeError, TypeError, ValueError):
            raise Unfit("pubrules.json can't be read") from None
        if (was_ci, was_release, len(was_tools)) != (now_ci, now_release, len(now_tools)):
            raise Unfit("pubrules.json changed in its ci block")
        if was_pubrel != now_pubrel:
            self._to("pubrules.json", f"{self.owner}/{PUBREL}", str(was_pubrel), str(now_pubrel))
        for a, b in zip(was_tools, now_tools, strict=True):
            if a != b:
                if {**a, "tag": ""} != {**b, "tag": ""} or not str(b["tag"]).startswith("v"):
                    raise Unfit("pubrules.json changed a tool")
                slug = str(b.get("git", "")).removeprefix("https://github.com/").removesuffix(".git").lower()
                self._to("pubrules.json", slug, str(a["tag"])[1:], str(b["tag"])[1:])
        for key in sorted(was.keys() | now.keys()):
            if was.get(key) != now.get(key) and not (self._has(PUBRULES) and self._synced(key, was, now)):
                raise Unfit(f"pubrules.json changed in {key}")

    def _to(self, path: str, slug: str, was: str, now: str) -> None:
        if slug not in self.by_slug or self.by_slug[slug].version != now:
            raise Unfit(f"{path} moves {slug.rpartition('/')[2]} to {now or 'nothing'}, which this wave did not release")
        self.change.say(self.change.moved, f"{slug.rpartition('/')[2]} {was or 'none'} -> {now}")

    def _synced(self, key: str, was: dict[str, Any], now: dict[str, Any]) -> bool:
        """Whether a block changed as pubrules' sync changes it, moving from an older pubrules."""
        if key == "service-needs":
            return key not in was and now[key] == was.get("go-live")
        if key == "go-live":
            return key not in now and was[key] == now.get("service-needs")
        if key == "wheel":
            return key not in was
        if key in OLD_KEYS:
            return key not in now and "bitwarden" in now
        if key == "bitwarden":
            return key in now and (key not in was or bool(OLD_KEYS & was.keys() - now.keys()))
        if key == "exceptions":
            old, new = was.get(key) or [], now.get(key) or []
            if new[:len(old)] != old:
                return False
            for each in new[len(old):]:
                self.change.say(self.change.waived, f"{each.get('rule')} until {each.get('until')}")
            return True
        return False

    # --- Locks -------------------------------------------------------------------------------------

    def _lock(self, path: str, before: str, after: str) -> None:
        if path.rpartition("/")[2] == "Cargo.lock":
            (was, was_rest), (now, now_rest) = (_cargo(path, text) for text in (before, after))
            known = {source for entries in was.values() for _, source, _ in entries}
            if any(source not in known for entries in now.values() for _, source, _ in entries):
                raise Unfit(f"{path} takes a package from somewhere new")
        else:
            (was, was_rest), (now, now_rest) = (_python(text) for text in (before, after))
        if was_rest != now_rest:
            raise Unfit(f"{path} changed in more than its packages")
        for name in sorted(was.keys() | now.keys()):
            old, new = was.get(name, set()), now.get(name, set())
            if old != new:
                self._moved(path, name, old, new)

    def _moved(self, path: str, name: str, old: set[Entry], new: set[Entry]) -> None:
        def at(entries: set[Entry]) -> str:
            return ", ".join(sorted({(RELEASED_AT.fullmatch(v) or {"version": v})["version"] for v, _, _ in entries})) or "none"
        found = [RELEASED_AT.fullmatch(v) for v, _, _ in new if "://" in v]
        slugs = {m["slug"].lower() for m in found if m}
        all_slugs = slugs | {m["slug"].lower() for v, _, _ in old if (m := RELEASED_AT.fullmatch(v))}
        mine = self.by_name.get(name) or next((self.by_slug[s] for s in sorted(all_slugs) if s in self.by_slug), None)
        if mine is not None:
            if any(self.by_slug.get(slug) is not mine for slug in slugs) or not all(found):
                raise Unfit(f"{path} takes {name} from somewhere else")
            if new and at(new) != mine.version:
                raise Unfit(f"{path} moves {name} to {at(new)}, and this wave released {mine.version}")
            if at(old) == at(new):
                raise Unfit(f"{path} has another hash for the same {name}")
            self.change.say(self.change.moved, f"{name} {at(old)} -> {at(new)}")
        elif name in self.ours or any(slug.split("/", 1)[0] == self.owner for slug in all_slugs):
            raise Unfit(f"{path} moves {name}, which this wave did not release")
        elif found:
            raise Unfit(f"{path} takes {name} from an address")
        else:
            self.change.say(self.change.outside, f"{name} {at(old)} -> {at(new)}" if at(old) != at(new)
                            else f"{name} {at(new)}, with other files")


Entry = tuple[str, str, str]  # its version or address, where it comes from (or its marker), and its hashes


def _unsynced(text: str) -> list[str]:
    """tests/requirements.txt without what sync writes there: its pins of pubtest and pubdep, and comments."""
    return [line for line in text.splitlines() if not SYNCED_PIN.fullmatch(line) and not line.startswith("#")]


def _python(text: str) -> tuple[dict[str, set[Entry]], list[str]]:
    """A hash-locked requirements file: each package, and every line that is none. The comments under a
    package say what needs it; the file's own first lines say how it is made, so they stay."""
    found: dict[str, set[Entry]] = {}
    rest: list[str] = []
    entry: tuple[str, str, str] | None = None
    hashes: list[str] = []

    def end() -> None:
        if entry is not None:
            found.setdefault(entry[0], set()).add((entry[1], entry[2], " ".join(sorted(hashes))))
    for line in text.splitlines():
        if not line.strip() or re.match(r"\s+#", line):
            continue
        if entry is not None and (m := HASH.fullmatch(line)):
            hashes.append(m["hash"])
            continue
        end()
        entry, hashes = None, []
        if m := ENTRY.fullmatch(line):
            entry = (normal(m["name"]), m["version"] or m["url"], (m["marker"] or "").strip())
        else:
            rest.append(line)
    end()
    return found, rest


def _cargo(path: str, text: str) -> tuple[dict[str, set[Entry]], list[str]]:
    """Cargo.lock: each package, and what else it says."""
    try:
        data = tomllib.loads(text)
        found: dict[str, set[Entry]] = {}
        for each in data.pop("package", []):
            found.setdefault(normal(each["name"]), set()).add((str(each["version"]), str(each.get("source", "")), str(each.get("checksum", ""))))
    except (AttributeError, KeyError, TypeError, ValueError):
        raise Unfit(f"{path} can't be read") from None
    return found, [json.dumps(data, sort_keys=True)]


def names_of(slug: str, seen: Any) -> list[str]:
    """What one repository's packages are called, by its files as repositories.py last read them."""
    releases = getattr(seen, "releases", None)
    said = {normal(p.name) for p in releases.packages} if releases is not None else set()
    if releases is not None and releases.needs is not None:
        said |= {name for name in releases.needs.names if not name.startswith("repo:")}
    return sorted(said | {normal(slug.rpartition("/")[2])})


def checker(github: Any, process: Mapping[str, Any], versions: Mapping[str, str],
            names: Mapping[str, Iterable[str]]) -> Callable[[], Check]:
    """Makes a Check for each package of one update: `versions` is what the wave released, and `names`
    what the packages of each repository of ours are called, both by repository."""
    released = {slug: Released(version, frozenset(names.get(slug, ()))) for slug, version in versions.items()}
    ours = {name for some in names.values() for name in some}
    return lambda: Check(github, process, released, ours)
