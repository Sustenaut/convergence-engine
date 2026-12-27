"""The jobs of repositories (repositories.py), as the catalogue offers them, and their starts.

The same job of many repositories is one job here, `repository.ID`, which asks of which one first;
what it asks next depends on that, so those options say `of` which repository they are. A job a
repository declares itself is `repository.NAME.ID`, and asks only its own questions.

Every value is one the engine offered, and what can have moved since is asked again at the start:

- a commit (`main`) must still be the one main is at, so nobody starts what they were not shown;
- a version must be one the repository has released;
- the workflow must have no run going (dispatches.py), or GitHub would hold this one back.

A job whose area or permission this engine does not know is not offered, and is said.

Each start is a row of the journal head HEAD, with who asked, and runs as dispatches.py says.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from .dispatches import OPEN, Dispatches, iso_of
from .freezes import Refused
from .packages import AREA
from .repositories import Seen
from .requested import unit_name

HEAD = "convergence.repository-jobs"
KEEP = 500  # rows kept in the journal's head document
EVERY = 30.0  # how often its open runs are followed, in seconds
PREFIX = "repository."
KIND = "repository-job"
# What starting each takes, by name: the role `convergence` holds them all today.
PERMISSIONS = {"releases-publish", "services-deploy", "repositories-run"}
AREAS = {"releases", "services", "repositories"}
OWN = "repositories-run"  # a job from a repository's own jobs block
SUBJECT = 60  # characters of a commit's first line in its option
Place = tuple[str, Seen, dict[str, Any]]  # a repository, what was seen of it, and one job of it
MOVED = "{name}'s main is at {now} now, not at {then}. Look at what would be started, and ask again."


class RepositoryJobs(Dispatches):
    says = "repository jobs"

    def __init__(self, repositories: Any, github: Any, ledger: Any, *, app: str,
                 log: Callable[[str], None] = print, clock: Callable[[], float] = time.time):
        super().__init__(github, ledger, app=app, log=log, clock=clock)
        self.repositories = repositories
        self.starting = threading.Lock()  # one start at a time, so two presses never both find nothing going

    def start(self) -> None:
        self.rows = list((self.ledger.load() or {}).get("rows") or [])

    def _write(self) -> None:
        self.ledger.append({"schema": 1, "rows": self.rows[-KEEP:]})

    # --- What there is

    def _found(self) -> tuple[dict[str, dict[str, Place]], list[str]]:
        """Each job by its id here, then by the place it is of: the repository, what was seen of it, and the job there."""
        found: dict[str, dict[str, Place]] = {}
        unknown = set()
        for slug, seen in sorted(self.repositories.seen.items()):
            for job in seen.jobs:
                if job["permission"] not in PERMISSIONS or job["area"] not in AREAS:
                    unknown.add(f"The job {job['id']} is not offered: this engine does not know "
                                f"{job['permission']} in {job['area']}.")
                    continue
                if not seen.versions and any(asked["values"] == "releases" for asked in job["inputs"]):
                    continue  # nothing is released yet
                own = f"{slug.split('/')[1]}." if job["permission"] == OWN else ""
                found.setdefault(f"{PREFIX}{own}{job['id']}", {})[f"{slug} {job['about']}".strip()] = (slug, seen, job)
        return found, sorted(unknown)

    def view(self) -> tuple[list[dict[str, Any]], str]:
        """The catalogue's jobs, and what is wrong with what declares them."""
        found, unknown = self._found()
        jobs = [self._job(id_, places) for id_, places in sorted(found.items())]
        return jobs, " ".join(said for said in (*unknown, self.repositories.problem()) if said)

    def of(self, slug: str, area: str) -> list[dict[str, Any]]:
        """The jobs of one repository in one area: each by its id, and the values that name it."""
        return [{"id": id_, "values": {"repository": place}} for id_, places in sorted(self._found()[0].items())
                for place, (of, _, job) in places.items() if of == slug and job["area"] == area]

    def published(self, slug: str) -> list[dict[str, str]]:
        """How publishing the newest release of one repository went, by workflow: `running`, `done` or
        `failed`. One run that succeeded is enough, the release's own or one a person started here;
        else the newest of them says it. One started by hand on GitHub's own page is not seen."""
        out = []
        for id_, places in sorted(self._found()[0].items()):
            for place, (of, seen, job) in places.items():
                if of != slug or job["area"] != AREA or not any(asked["values"] == "releases" for asked in job["inputs"]):
                    continue
                version = seen.versions[0]
                runs = [row for row in reversed(self.rows) if row["job"] == id_ and row["values"].get("repository") == place
                        and row["values"].get("version") == version and row["state"] not in ("not-started", "lost")]
                runs += [seen.published[job["id"]]] if job["id"] in seen.published else []
                if runs:
                    run = max(runs, key=lambda run: (run["state"] == "success", run["at"]))
                    out.append({"job": id_, "workflow": job["workflow"].rpartition("/")[2], "version": version,
                                "state": _went(run["state"]), "url": run["url"], "at": run["at"]})
        return out

    def _job(self, id_: str, places: dict[str, Place]) -> dict[str, Any]:
        first = next(iter(places.values()))[2]
        shared = first["permission"] != OWN
        asks = [{"name": "repository", "kind": "choice", "label": "Of", "help": "",
                 "options": [{"value": place, "label": _name(slug, job), "max": {}}
                             for place, (slug, _, job) in places.items()]}] if shared else []
        for asked in first["inputs"]:
            options = [{**option, "max": {}, **({"of": {"repository": place}} if shared else {})}
                       for place, (_, seen, job) in places.items() for option in self._options(seen, job, asked["name"])]
            asks.append({"name": asked["name"], "kind": "choice", "label": asked["label"], "help": asked["help"],
                         "options": options})
        question = {key: [_of(line) for line in said] if key == "lines" else _of(said)
                    for key, said in first["question"].items()}
        names = [slug.split("/")[1] for slug, *_ in places.values()]
        return {"id": id_, "title": first["title"], "help": first["help"], "words": sorted({*first["words"], *names}),
                "area": first["area"], "permission": first["permission"], "care": first["care"], "cancel": "none",
                "when": "", "next": "", "blocked": "", "asks": asks, "question": question}

    def _options(self, seen: Seen, job: dict[str, Any], name: str) -> list[dict[str, str]]:
        """What one input of a repository's job may be."""
        asked = next(i for i in job["inputs"] if i["name"] == name)
        if asked["values"] == "releases":
            return [{"value": version, "label": version} for version in seen.versions]
        if asked["values"] == "main":
            subject = seen.subject if len(seen.subject) <= SUBJECT else f"{seen.subject[:SUBJECT - 1]}…"
            return [{"value": seen.commit, "label": f"{seen.commit[:7]} {subject}"}]
        return asked["options"]

    # --- A person

    def begin(self, id_: str, values: dict[str, Any], by: str) -> dict[str, Any]:
        """Starts the job with what the person chose: its row. Refused says why not.
        A start names a branch, so a merge in the moment after main was looked at is what is built,
        as that merge would have been anyway."""
        places = self._found()[0].get(id_) or {}
        place = values.get("repository") or next(iter(places), "")
        if place not in places:
            raise Refused("That job is not offered any more")
        slug, seen, job = places[place]
        with self.starting:
            try:
                why = self._stale(slug, seen, job, values) or self.in_flight(f"{slug}/{job['workflow']}")
            except Exception as e:  # noqa: BLE001 - nothing starts on what can't be looked at
                raise Refused(f"GitHub could not be read ({type(e).__name__}): nothing was started") from None
            if why:
                raise Refused(why[0].upper() + why[1:])
            now = self.clock()
            shown = {asked["name"]: values[asked["name"]][:7] if asked["values"] == "main" else values[asked["name"]]
                     for asked in job["inputs"]}
            title = _of(job["question"]["title"]).replace("{repository}", _name(slug, job)).removesuffix("?")
            for name, said in shown.items():
                title = title.replace(f"{{{name}}}", said)
            row = {"run": f"{job['id']}-{slug.split('/')[1]}", "job": id_, "title": title, "area": job["area"],
                   "permission": job["permission"], "workflow": f"{slug}/{job['workflow']}", "values": values,
                   "inputs": {asked["name"]: values[asked["name"]] for asked in job["inputs"] if asked["values"] != "main"},
                   "by": by, "at": iso_of(now), "github_run": 0, "url": ""}
            self._dispatch(row, seen.branch)
            return row

    def _stale(self, slug: str, seen: Seen, job: dict[str, Any], values: dict[str, Any]) -> str:
        """Why what the person chose no longer stands, or ""."""
        name = slug.split("/")[1]
        for asked in job["inputs"]:
            given = values[asked["name"]]
            if asked["values"] == "releases" and not self.repositories.released(slug, given):
                return f"{name} has no release {given}"
            if asked["values"] == "main":
                now, _ = self.repositories.head(slug, seen.branch)
                if now != given:
                    self.repositories.look(slug, seen.branch, seen.pushed, seen.private)  # so that the next answer shows it
                    return MOVED.format(name=name, now=now[:7], then=given[:7])
        return ""

    def tick(self) -> list[str]:
        """Follows what is open."""
        return self._follow(self.clock())

    def loop(self, stop: threading.Event, every: float = EVERY) -> None:  # pragma: no cover - the pod's thread
        while not stop.wait(every):
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 - looked at again next time
                self.log(f"convergence: repository jobs: {type(e).__name__}: {e}")


def _name(slug: str, job: dict[str, Any]) -> str:
    return unit_name(slug, job["about"])


def _went(state: str) -> str:
    """GitHub's word for a run, or a row's, in one of three."""
    return "done" if state == "success" else "running" if state in OPEN else "failed"


def _of(said: str) -> str:
    """A question's words: the part a job is `about` is in the name of what it is of."""
    return said.replace("{about}", "{repository}")
