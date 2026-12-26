"""The packages of the fleet and what waits to be released, for the console's Releases area.

    GET /console/releases    every package: its version, what waits, and the wave that would take it

A package is a public repository with a release.json on main (a wave releases no private one). What
waits is its change rows there, `CORPUS/publets/PACKAGE/unreleased/*.json`: each says what changed,
and a release takes them all. The texts come from repositories.py's looks; nothing is read here.

The forecast is pubfleet's own arithmetic, the wave workflow's: the graph of what each package needs
(`pubfleet.cycles`), and the next wave (`pubfleet.waves`) taken again and again, each time without
the packages of the one before. It is a forecast, since only a wave's plan runs `pubrel ready`, which
can find a package not ready, and a merge meanwhile adds to what waits. While any package can't be
read there is none: its needs could change every wave.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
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
AREA = "releases"  # the area of the jobs a package offers here


@dataclass(frozen=True)
class Package:
    """What one repository releases, as its main says."""
    name: str
    waits: list[dict[str, str]] = field(default_factory=list)  # category and change, oldest first
    needs: cycles.Repo | None = None
    problems: list[str] = field(default_factory=list)


class _Files:
    """Texts by path, as `pubfleet.cycles` asks GitHub for a repository's files."""

    def __init__(self, texts: Mapping[str, str]):
        self.texts = texts

    def dependency_file(self, _repository: str, path: str) -> Fact:
        return Fact(self.texts[path]) if path in self.texts else Fact(None, note=f"no {path}")


def read(slug: str, paths: set[str], text: Callable[[str], str]) -> Package | None:
    """The package of a repository whose main holds `paths`, each read with `text`; None when it
    releases none."""
    if RELEASE not in paths:
        return None
    try:
        release = json.loads(text(RELEASE))
        name, folder = str(release["name"]), f"{release['corpus']}/publets/{release['package']}/unreleased/"
    except (ValueError, KeyError, TypeError):
        return Package(slug.split("/")[1], problems=["release.json can't be used"])
    waits, problems = [], []
    for path in sorted(p for p in paths if re.fullmatch(rf"{re.escape(folder)}[^/]+\.json", p)):
        try:
            row = json.loads(text(path))
            waits.append({"category": str(row["category"]), "change": str(row["change"])})
        except (ValueError, KeyError, TypeError):
            problems.append(f"{path.rpartition('/')[2]} is no change row")
    needs = cycles.read(_Files({p: text(p) for p in cycles.FILES if p in paths}), slug)
    return Package(name, waits, needs, problems + [p.removeprefix(f"{slug}: ") for p in needs.problems])


def forecast(packages: Mapping[str, Package]) -> tuple[dict[str, int], dict[str, list[str]]]:
    """The wave that would take each package that waits (1 is the next one), and the packages that
    must go before it. One in a cycle with another that waits is in no wave."""
    graph = cycles.graph([p.needs for p in packages.values() if p.needs is not None])
    left = {slug: {"repository": slug} for slug, p in packages.items() if p.waits}
    after = {slug: sorted(packages[other].name for other in waves.below(graph, slug) if other in left and other != slug)
             for slug in left}
    taken: dict[str, int] = {}
    number = 1
    while wave := waves.next_wave(graph, left)[0]:
        for row in wave:
            taken[row["repository"]] = number
            del left[row["repository"]]
        number += 1
    return taken, after


def document(repositories: Any, jobs: Any, starts: list[str]) -> dict[str, Any]:
    """What the console shows, from the last looks (repositories.py) and the repositories' jobs
    (repojobs.py). `starts` are the ids of the jobs that release more than one."""
    seen = {slug: s for slug, s in repositories.seen.items() if s.package is not None}
    packages = {slug: s.package for slug, s in seen.items()}
    said = [f"{slug}: {line}." for slug, p in sorted(packages.items()) for line in p.problems]
    said += [f"{slug} could not be read ({why})." for slug, why in sorted(repositories.unread.items())]
    taken, after = ({}, {}) if said else forecast(packages)
    return {"format": FORMAT, "problem": " ".join(said), "jobs": starts, "packages": [
        {"name": p.name, "repository": slug, "version": seen[slug].versions[0] if seen[slug].versions else "",
         "waits": p.waits, "wave": taken.get(slug), "after": after.get(slug, []), "jobs": jobs.of(slug, AREA)}
        for slug, p in sorted(packages.items(), key=lambda found: found[1].name)]}


def add(app: FastAPI, sources: Any, headers: dict[str, str]) -> None:
    @app.get(PATH)
    def packages() -> JSONResponse:
        """page.py's gate has checked who asks."""
        jobs, fleet_runs = sources.repository_jobs, sources.fleet_runs
        starts = [f"fleet-run.{run['name']}" for run in (fleet_runs.view() if fleet_runs is not None else [])
                  if run["workflow"].endswith(f"/{WAVE}")]
        if jobs is None:
            return JSONResponse({"format": FORMAT, "problem": "", "jobs": starts, "packages": []}, headers=headers)
        return JSONResponse(document(jobs.repositories, jobs, starts), headers=headers)
