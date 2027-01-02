"""The jobs of repositories (repositories.py), as the catalogue offers them, and their starts.

The same job of many repositories is one job here, `repository.ID`, which asks of which one first;
what it asks next depends on that, so those options say `of` which repository they are. A job a
repository declares itself is `repository.NAME.ID`, and asks only its own questions.

Every value is one the engine offered, and what can have moved since is asked again at the start:

- a commit (`main`) must still be the one main is at, so nobody starts what they were not shown;
- a version must be one the repository has released;
- a version that ran before (`ran`) must still be one to go back to, by the deploys as recorded;
- the workflow must have no run going (dispatches.py), or GitHub would hold this one back. A job that
  says `beside` starts all the same, but not twice for the same units.

Going back holds the units at that version (ran.py). While they are held, deploying main again is
offered, which ends that; while they are not, deploying again is. How either ended is what the
deployment records say, since a run that gave way to a newer one ends well too.

A going back asks its question with what is there now (`asks_first`): the engine's own doesn't wait
for a quiet moment as its other deploys do, so it says what is open and would break. What opened
since is said before anything starts.

A job whose area or permission this engine does not know is not offered, and is said.

Each start is a row of the journal head HEAD, with who asked, and runs as dispatches.py says.
"""

from __future__ import annotations

import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from .dispatches import LOST, OPEN, Dispatches, epoch, iso_of
from .freezes import Refused
from .packages import AREA
from .repositories import Seen
from .ran import briefly, outcome
from .requested import unit_name
from .wave_updates import ENGINE

HEAD = "convergence.repository-jobs"
KEEP = 500  # rows kept in the journal's head document
EVERY = 30.0  # how often its open runs are followed, in seconds
PREFIX = "repository."
KIND = "repository-job"
# What starting each takes, by name: the role `convergence` holds them all today.
PERMISSIONS = {"releases-publish", "services-deploy", "repositories-run"}
AREAS = {"releases", "services", "repositories"}
OWN = "repositories-run"  # a job from a repository's own jobs block
UNREAD = 6 * 3600.0  # after so long without the deployment records a going back has failed
SUBJECT = 60  # characters of what a commit is called, in its option
Place = tuple[str, Seen, dict[str, Any]]  # a repository, what was seen of it, and one job of it
UNRECORDED = "The run ended, and no deploy of it is recorded: a newer going back, or a newer end of one, came first."
UNREADABLE = "The deploy records could not be read, so how it went is not known."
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
                if not _stands(seen, job):
                    continue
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
        for asked in _asked(first):
            options = [{**option, "max": {}, **({"of": {"repository": place}} if shared else {})}
                       for place, (_, seen, job) in places.items() for option in self._options(seen, job, asked["name"])]
            asks.append({"name": asked["name"], "kind": "choice", "label": asked["label"], "help": asked["help"],
                         "options": options})
        question = {key: [_of(line) for line in said] if key == "lines" else _of(said)
                    for key, said in first["question"].items()}
        names = [slug.split("/")[1] for slug, *_ in places.values()]
        return {"id": id_, "title": first["title"], "help": first["help"], "words": sorted({*first["words"], *names}),
                "area": first["area"], "permission": first["permission"], "care": first["care"], "cancel": "none",
                "when": "", "next": "", "blocked": "", "asks": asks,
                **({"asks_first": True, "question": {**question, "title": ""}} if _back(first) else {"question": question})}

    def _options(self, seen: Seen, job: dict[str, Any], name: str) -> list[dict[str, str]]:
        """What one input of a repository's job may be."""
        asked = next(i for i in job["inputs"] if i["name"] == name)
        if asked["values"] == "releases":
            return [{"value": version, "label": version} for version in seen.versions]
        if asked["values"] == "ran":
            return [{"value": version.value, "label": version.label(), "at": version.at} for version in seen.ran.versions]
        if asked["values"] == "main":
            subject = seen.subject if len(seen.subject) <= SUBJECT else f"{seen.subject[:SUBJECT - 1]}…"
            brings = f" (brings {seen.ran.brings})" if seen.ran.brings and _ends(job) else ""
            return [{"value": seen.commit, "label": f"{seen.commit[:7]} {subject}{brings}"}]
        return asked["options"]

    # --- A person

    def _place(self, id_: str, values: dict[str, Any]) -> Place:
        places = self._found()[0].get(id_) or {}
        place = values.get("repository") or next(iter(places), "")
        if place not in places:
            raise Refused("That job is not offered any more")
        return places[place]

    def question(self, id_: str, values: dict[str, Any], opened: list[dict[str, str]]) -> dict[str, Any]:
        """What a person is asked before going back. `opened` is what a restart of the engine breaks now
        (busy.py), and `seen` names what of it they are shown."""
        slug, _, job = self._place(id_, values)
        said = {key: [_filled(line, slug, job, values) for line in text] if key == "lines" else _filled(text, slug, job, values)
                for key, text in job["question"].items()}
        if slug != ENGINE:
            return {"question": said, "seen": ""}
        breaks = [f"The engine doesn't wait for a quiet moment. This breaks what is open now: {_counted(opened)}."] if opened else []
        return {"question": {**said, "lines": [*said["lines"], *breaks]}, "seen": " ".join(o["id"] for o in opened)}

    def begin(self, id_: str, values: dict[str, Any], by: str, seen_: Any = "",
              opened: list[dict[str, str]] | None = None) -> dict[str, Any]:
        """Starts the job with what the person chose: its row. Refused says why not.
        A start names a branch, so a merge in the moment after main was looked at is what is built,
        as that merge would have been anyway."""
        slug, seen, job = self._place(id_, values)
        if slug == ENGINE and _back(job) and (new := [o for o in opened or [] if o["id"] not in str(seen_ or "").split()]):
            raise Refused(f"This would break what you were not shown, and is open now: {_counted(new)}. Start it anew to see it.")
        with self.starting:
            try:
                why = self._stale(slug, seen, job, values) or (
                    self._asked_already(id_, values.get("repository")) if job.get("beside") else self.in_flight(f"{slug}/{job['workflow']}"))
            except Exception as e:  # noqa: BLE001 - nothing starts on what can't be looked at
                raise Refused(f"GitHub could not be read ({type(e).__name__}): nothing was started") from None
            if why:
                raise Refused(why[0].upper() + why[1:])
            now = self.clock()
            title = _filled(job["question"]["title"], slug, job, values).removesuffix("?")
            row = {"run": f"{job['id']}-{slug.split('/')[1]}", "job": id_, "title": title, "area": job["area"],
                   "permission": job["permission"], "workflow": f"{slug}/{job['workflow']}", "values": values,
                   "inputs": {asked["name"]: "true" if asked["values"] == "yes" else values[asked["name"]]
                              for asked in job["inputs"] if asked["values"] != "main"},
                   "by": by, "at": iso_of(now), "github_run": 0, "url": ""}
            for asked in job["inputs"]:
                if asked["values"] == "ran":  # its image is an input of its own, sent only where it was chosen
                    commit, _, image = values[asked["name"]].partition("@")
                    row["inputs"].update({asked["name"]: commit, **({"digest": image} if image else {})})
            if _ends(job) or _back(job):  # "" is the end of a hold, and a commit is what was gone back to
                row["proof"] = {"commit": next((values[asked["name"]] for asked in job["inputs"] if asked["values"] == "ran"), "")}
            self._dispatch(row, seen.branch)
            return row

    def _stale(self, slug: str, seen: Seen, job: dict[str, Any], values: dict[str, Any]) -> str:
        """Why what the person chose no longer stands, or ""."""
        name = slug.split("/")[1]
        if seen.rolls is not None and seen.rolls.workflow == job["workflow"]:
            seen = replace(seen, ran=self.repositories.look_at_deploys(slug))
            if not _stands(seen, job):
                held = seen.ran.held
                return (f"{_name(slug, job)} is held at {held.commit[:7]}: deploy main again instead" if held
                        else f"{_name(slug, job)} is not held any more" if _ends(job)
                        else f"{_name(slug, job)} has no version to go back to")
        for asked in _asked(job):
            given = values[asked["name"]]
            if asked["values"] == "releases" and not self.repositories.released(slug, given):
                return f"{name} has no release {given}"
            if asked["values"] == "ran" and given not in [version.value for version in seen.ran.versions]:
                return f"{_name(slug, job)} can't go back to {briefly(given)} now. Look at the versions again."
            if asked["values"] == "main":
                now, _ = self.repositories.head(slug, seen.branch)
                if now != given:
                    self.repositories.look(slug, seen.branch, seen.pushed, seen.private)  # so that the next answer shows it
                    return MOVED.format(name=name, now=now[:7], then=given[:7])
        return ""

    def tick(self) -> list[str]:
        """Follows what is open."""
        return self._follow(self.clock()) + self._judge(self.clock())

    def _judge(self, now: float) -> list[str]:
        """The rows whose run ended, and whose end the deployment records say."""
        said = []
        with self.lock:
            waiting = [row for row in self.rows if row["state"] in OPEN and row.get("proof", {}).get("run")]
        for row in waiting:
            proof, slug = row["proof"], "/".join(row["workflow"].split("/", 2)[:2])
            why = ""
            try:
                went = outcome(self.repositories.look_at_deploys(slug), proof["commit"], proof["since"])
            except Exception as e:  # noqa: BLE001 - looked at again next time
                said.append(f"{row['run']}: its deploy could not be read ({type(e).__name__})")
                if now - epoch(row["at"]) < UNREAD:
                    continue
                went, why = "failure", UNREADABLE
            if went in ("open", "none") and proof["run"] != "success":
                went = proof["run"]
            elif went == "open":
                if now - epoch(proof.setdefault("ended", iso_of(now))) < LOST:
                    continue
                went, why = "failure", "The run ended, and its deploy never said how it went."
            elif went == "none":
                went, why = "failure", UNRECORDED
            with self.lock:
                row.update(state=went, ended_at=iso_of(now), **({"why": why} if why else {}))
                self._write()
            said.append(f"{row['run']}: {went}")
        return said

    def _asked_already(self, id_: str, place: str | None) -> str:
        """Why the same job of the same units can't be started beside itself, or ""."""
        with self.lock:
            going = any(row["job"] == id_ and row["values"].get("repository") == place and row["state"] in OPEN for row in self.rows)
        return "that was asked for a moment ago, and is still going" if going else ""

    def loop(self, stop: threading.Event, every: float = EVERY) -> None:  # pragma: no cover - the pod's thread
        while not stop.wait(every):
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 - looked at again next time
                self.log(f"convergence: repository jobs: {type(e).__name__}: {e}")


def _asked(job: dict[str, Any]) -> list[dict[str, Any]]:
    """The inputs a person chooses: a `yes` is sent, never asked."""
    return [asked for asked in job["inputs"] if asked["values"] != "yes"]


def _back(job: dict[str, Any]) -> bool:
    """Whether the job goes back to a version that ran before."""
    return any(asked["values"] == "ran" for asked in job["inputs"])


def _ends(job: dict[str, Any]) -> bool:
    """Whether the job ends a hold."""
    return any(asked["values"] == "yes" for asked in job["inputs"])


def _stands(seen: Seen, job: dict[str, Any]) -> bool:
    """Whether a job of the workflow that can go back fits what its units run now."""
    if seen.rolls is None or seen.rolls.workflow != job["workflow"]:
        return True
    return bool(seen.ran.versions) if _back(job) else (seen.ran.held is not None) == _ends(job)


def _name(slug: str, job: dict[str, Any]) -> str:
    return unit_name(slug, job["about"])


def _went(state: str) -> str:
    """GitHub's word for a run, or a row's, in one of three."""
    return "done" if state == "success" else "running" if state in OPEN else "failed"


def _of(said: str) -> str:
    """A question's words: the part a job is `about` is in the name of what it is of."""
    return said.replace("{about}", "{repository}")


def _filled(said: str, slug: str, job: dict[str, Any], values: dict[str, Any]) -> str:
    """A question's words with what was chosen in them, a commit by its first 7 characters."""
    said = _of(said).replace("{repository}", _name(slug, job))
    for asked in _asked(job):
        given = values[asked["name"]]
        said = said.replace(f"{{{asked['name']}}}", given[:7] if asked["values"] == "main" else briefly(given) if asked["values"] == "ran" else given)
    return said


def _counted(opened: list[dict[str, str]]) -> str:
    """What is open, by kind: `1 wave, 2 releases`."""
    many = Counter({"live": "live deploy"}.get(o["kind"], o["kind"]) for o in opened)
    return ", ".join(f"{n} {kind}{'' if n == 1 else 's' if kind[-1] != 'h' else 'es'}" for kind, n in many.items())
