"""The packages of the fleet and what waits to be released, for the console's Releases area.

    GET /console/releases    every package: its version, what waits, and the wave that would take it

The repositories are the ones a wave reads: governed in state.json, public, with a release.json on
main; no other is named here. What waits is a package's change rows on main,
`CORPUS/publets/PACKAGE/unreleased/*.json`: each says what changed, and a release takes them all. As
pubrel has it, a package whose rows are all `internal` has nothing to release. The texts come from
repositories.py's looks; nothing is read here, and a repository that can't be read, or is not read
yet, is said.

A repository whose release.json lists several `packages` is released by hand: each has its own tags
(NAME-vX.Y.Z, or its `tag-prefix`), and no wave takes them.

The forecast is pubfleet's own arithmetic, the wave workflow's: the graph of what each package needs
(`pubfleet.cycles`), and the next wave (`pubfleet.waves`) taken again and again, each time without
the packages of the one before. It is a forecast, since only a wave's plan runs `pubrel ready`, which
can find a package not ready, and a merge meanwhile adds to what waits. While any package can't be
read there is none: its needs could change every wave.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from pubfleet import cycles, waves
from pubfleet.board.connectors.base import Fact

from .waves import WORKFLOW

FORMAT = "packages/1"
PATH = "/console/releases"
RELEASE = "release.json"
WAVE = WORKFLOW.rpartition("/")[2]  # the workflow a wave is a run of
BREAKING, NEW, FIX = SIZES = ("breaking", "new", "fix")  # how big a step a change is, biggest first
INTERNAL = "internal"  # the category of a change that nothing users run shows
DUE = "due"  # where a fleet run's `asks` takes the name of a package that is due (pubfleet.fleet_runs.PLACES)
AREA = "releases"  # the area of the jobs a package offers here


@dataclass(frozen=True)
class Package:
    """One package, as its repository's main says it."""
    name: str
    prefix: str = "v"  # its tags are this and the version
    waits: list[dict[str, str]] = field(default_factory=list)  # category and change, oldest first
    internal: list[dict[str, str]] = field(default_factory=list)  # the rows that never release alone


@dataclass(frozen=True)
class Releases:
    """What one repository releases."""
    packages: list[Package]
    alone: bool = True  # one package, which a wave can take; several are released by hand
    needs: cycles.Repo | None = None
    problems: list[str] = field(default_factory=list)
    unsound: bool = False  # a change row of its own can't be read, so a wave would refuse it


class _Files:
    """Texts by path, as `pubfleet.cycles` asks GitHub for a repository's files."""

    def __init__(self, texts: Mapping[str, str]):
        self.texts = texts

    def dependency_file(self, _repository: str, path: str) -> Fact:
        return Fact(self.texts[path]) if path in self.texts else Fact(None, note=f"no {path}")


def _rows(folder: str, paths: set[str], text: Callable[[str], str]) -> tuple[list[dict[str, str]], list[str]]:
    """The change rows in a folder, oldest first (their names begin with the time), and what is wrong."""
    rows, problems = [], []
    for path in sorted(p for p in paths if re.fullmatch(rf"{re.escape(folder)}[^/]+\.json", p)):
        try:
            row = json.loads(text(path))
            rows.append({"category": str(row["category"]), "change": str(row["change"])})
        except (ValueError, KeyError, TypeError):
            problems.append(f"{path.rpartition('/')[2]} is no change row")
    return rows, problems


def read(slug: str, paths: set[str], text: Callable[[str], str]) -> Releases | None:
    """What a repository releases whose main holds `paths`, each read with `text`; None when nothing."""
    if RELEASE not in paths:
        return None
    try:
        release = json.loads(text(RELEASE))
        listed = release.get("packages")
        entries = [release] if listed is None else listed
        found = [(str(e["name"]), str(e.get("tag-prefix") or ("v" if listed is None else f"{e['name']}-v")),
                  f"{release['corpus']}/publets/{e['package']}/unreleased/") for e in entries]
    except (ValueError, KeyError, TypeError, AttributeError):
        return Releases([Package(slug.split("/")[1])], problems=["release.json can't be used"])
    packages, problems = [], []
    for name, prefix, folder in found:
        rows, wrong = _rows(folder, paths, text)
        packages.append(Package(name, prefix, [r for r in rows if r["category"] != INTERNAL],
                                [r for r in rows if r["category"] == INTERNAL]))
        problems += wrong
    needs = cycles.read(_Files({p: text(p) for p in cycles.FILES if p in paths}), slug)
    return Releases(packages, listed is None, needs, problems + [p.removeprefix(f"{slug}: ") for p in needs.problems],
                    bool(problems))


def newest(tags: list[str], prefix: str) -> str:
    """The newest version among the tags of one package, "" when it has none."""
    found = [m[1] for tag in tags if (m := re.fullmatch(rf"{re.escape(prefix)}(\d+\.\d+\.\d+)", tag))]
    return max(found, key=lambda version: [int(n) for n in version.split(".")], default="")


def forecast(releases: Mapping[str, Releases]) -> tuple[dict[str, int], dict[str, list[str]]]:
    """The wave that would take the package of each repository that has one to release (1 is the next
    one), and the packages that must go before it. One in a cycle with another is in no wave."""
    graph = cycles.graph([r.needs for r in releases.values() if r.needs is not None])
    names = {slug: r.packages[0].name for slug, r in releases.items() if r.alone and r.packages[0].waits}
    left = {slug: {"repository": slug} for slug in names}
    after = {slug: sorted(names[other] for other in waves.below(graph, slug) if other in names and other != slug)
             for slug in names}
    taken: dict[str, int] = {}
    number = 1
    while wave := waves.next_wave(graph, left)[0]:
        for row in wave:
            taken[row["repository"]] = number
            del left[row["repository"]]
        number += 1
    return taken, after


def _looked(repositories: Any) -> tuple[dict[str, Any], dict[str, Releases], list[str]]:
    """What a wave reads as it was last seen, what each repository releases, and what is not known."""
    of_waves, unread, looks = repositories.waves, repositories.unread, repositories.seen
    seen = {slug: s for slug, s in looks.items() if slug in (of_waves or ()) and s.releases is not None}
    releases = {slug: s.releases for slug, s in seen.items()}
    said = [f"{slug}: {line}." for slug, r in sorted(releases.items()) for line in r.problems]
    said += [f"{slug} could not be read ({why})." for slug, why in sorted(unread.items())
             if slug in (of_waves or ()) or "/" not in slug]
    if of_waves is None:
        said.append("The repositories are not read yet.")
    elif missing := sorted(of_waves - looks.keys() - unread.keys()):  # just after a start
        said.append(f"{len(missing)} of {len(of_waves)} repositories are not read yet.")
    return seen, releases, said


def _goes(r: Releases, p: Package) -> bool:
    """Whether a wave could take this package by itself."""
    return r.alone and bool(p.waits) and not r.unsound


def due(repositories: Any) -> list[str]:
    """The packages that have something to release, by name. One goes by itself with the versions its own
    lock names, so what it needs, and what of others can't be read, doesn't hold it back."""
    return sorted(r.packages[0].name for r in _looked(repositories)[1].values() if _goes(r, r.packages[0]))


def size_of(waits: Iterable[Mapping[str, str]]) -> str:
    """How big a step these changes are together, by pubrel's categories (its version.rs)."""
    named = {row["category"] for row in waits}
    return BREAKING if named & {"changed", "removed"} else NEW if "added" in named else FIX


def due_now(repositories: Any) -> tuple[list[dict[str, Any]], str]:
    """Every package that a whole wave would take, in the order it goes (whole_waves.py), and why there
    is no saying now, if there isn't: one that can't be read could change every tier."""
    seen, releases, said = _looked(repositories)
    if said:
        return [], " ".join(said)
    taken, after = forecast(releases)
    if after and not taken:  # with nothing that can go first, an empty list would read as nothing due
        names = {slug: releases[slug].packages[0].name for slug in after}
        ring = sorted(name for slug, name in names.items()
                      if any(names[other] in after[slug] and name in after[other] for other in after if other != slug))
        return [], (f"{len(after)} packages are due, but none can go first: {', '.join(ring[:-1])} and {ring[-1]} "
                    "wait for each other.")
    rows = []
    for slug in sorted(taken, key=lambda slug: (taken[slug], slug)):
        package, look = releases[slug].packages[0], seen[slug]
        rows.append({"repository": slug, "package": package.name, "sha": look.commit, "size": size_of(package.waits),
                     "version": look.versions[0] if look.versions else "", "tier": taken[slug]})
    return rows, ""


def look_again(repositories: Any, names: Iterable[Any]) -> None:
    """Reads the repositories of these packages again: one may have been released since the last look."""
    repositories.look_again([slug for slug, seen in repositories.seen.items() if seen.releases is not None
                             and any(p.name in names for p in seen.releases.packages)])


def document(repositories: Any, jobs: Any, starts: dict[str, list[str]]) -> dict[str, Any]:
    """What the console shows, from the last looks (repositories.py) and the repositories' jobs
    (repojobs.py). `starts` are the jobs that release more than one, by id, each with its inputs that
    may name one package."""
    seen, releases, said = _looked(repositories)
    taken, after = ({}, {}) if said else forecast(releases)
    rows = []
    for slug, r in releases.items():
        for p in r.packages:
            versions = seen[slug].versions
            alone = [{"id": id_, "values": dict.fromkeys(names, p.name)} for id_, names in starts.items()
                     if names and _goes(r, p)]
            rows.append({
                "name": p.name, "repository": slug, "by_hand": not r.alone, "waits": p.waits, "internal": p.internal,
                "version": (versions[0] if versions else "") if r.alone else newest(seen[slug].tags, p.prefix),
                "wave": taken.get(slug), "after": after.get(slug, []),
                # The versions a job offers are the vX.Y.Z ones, so of several packages it is that one's.
                "jobs": alone + (jobs.of(slug, AREA) if p.prefix == "v" else []),
                "published": jobs.published(slug) if p.prefix == "v" else []})
    return {"format": FORMAT, "problem": " ".join(said), "jobs": list(starts),
            "packages": sorted(rows, key=lambda row: (row["name"], row["repository"]))}


def add(app: FastAPI, sources: Any, headers: dict[str, str]) -> None:
    @app.get(PATH)
    def packages() -> JSONResponse:
        """page.py's gate has checked who asks."""
        jobs, fleet_runs = sources.repository_jobs, sources.fleet_runs
        starts = {f"fleet-run.{run['name']}": [name for name, place in run["asks"].items() if place == DUE]
                  for run in (fleet_runs.view() if fleet_runs is not None else []) if run["workflow"].endswith(f"/{WAVE}")}
        whole = [sources.wholes.job()["id"]] if sources.wholes is not None else []
        if jobs is None:
            return JSONResponse({"format": FORMAT, "problem": "", "jobs": whole or list(starts), "packages": []}, headers=headers)
        found = document(jobs.repositories, jobs, starts)
        return JSONResponse({**found, "jobs": whole or found["jobs"]}, headers=headers)
