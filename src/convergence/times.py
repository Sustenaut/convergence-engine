"""How long a service's deploys took, and its goings back, by the records its deploy workflow writes
(ran.py reads them), for the time a service has to be back (console-design/deploy-times.md).

One is one attempt of one run: from that attempt's start to the last success it recorded, whatever the
number of its units, so what a person waits for is all in it: the wait for a runner, for a quiet moment and
the build. That part is `waited`, up to where the first unit's rollout began. It is a going back when
it asked for a hold.

An attempt with a unit that failed counts beside, not in the time. Left out are one that never got
to the server or doesn't say when, one still going, one GitHub no longer has, a record from before pubdeploy named its run,
and a success from after the attempt had ended: someone ran only the failed jobs again, and the hours in
between are no deploy.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from statistics import median
from typing import NamedTuple

from pubdeploy.records import Deploy

from .dispatches import epoch

COUNTED = 10  # of each kind, the newest
OPEN = ("in_progress", "queued", "pending")  # the states a deploy can still leave


class Went(NamedTuple):
    """How one record's deploy went, by its statuses."""
    state: str
    began: str  # when its job had its turn, or "" when it never had
    ended: str  # when its last status was set


class Attempt(NamedTuple):
    started: str
    ended: str  # "" while it goes on


@dataclass(frozen=True)
class Took:
    at: str  # when it had ended
    seconds: int
    waited: int  # of those, until the first rollout began


@dataclass(frozen=True)
class Times:
    took: tuple[Took, ...] = ()  # newest first
    failed: int = 0  # how many failed among those looked at

    def shown(self) -> dict[str, object]:
        longest = max(self.took, key=lambda t: t.seconds, default=None)
        return {"count": len(self.took), "failed": self.failed,
                "median": round(median(t.seconds for t in self.took)) if self.took else None,
                "longest": {"at": longest.at, "seconds": longest.seconds, "waited": longest.waited} if longest else None}


def of(records: Iterable[tuple[Deploy, Went]], attempt: Callable[[int, int], Attempt | None]) -> tuple[Times, Times]:
    """The times of the ordinary deploys, and of the goings back, by all units' records. `attempt` asks
    GitHub for one of a run."""
    made: dict[tuple[int, int], list[tuple[Deploy, Went]]] = {}
    for deploy, went in sorted(records, key=lambda pair: pair[0].id, reverse=True):
        if deploy.run:
            made.setdefault((deploy.run, deploy.attempt), []).append((deploy, went))
    took: dict[bool, list[Took]] = {False: [], True: []}
    failed = {False: 0, True: 0}
    for which, each in made.items():
        back = any(deploy.asked for deploy, _ in each)
        reached = [went for _, went in each if went.state != "inactive"]  # inactive: it gave way, or was held again by a later record
        if len(took[back]) == COUNTED or not reached or any(went.state in OPEN for went in reached):
            continue
        if any(went.state != "success" for went in reached):
            failed[back] += 1
            continue
        ended = max(went.ended for went in reached)
        run = attempt(*which)
        if run is None or not all(went.began for went in reached) or (run.ended and ended > run.ended):
            continue
        began = min(went.began for went in reached)
        took[back].append(Took(ended, round(epoch(ended) - epoch(run.started)), round(epoch(began) - epoch(run.started))))
    return Times(tuple(took[False]), failed[False]), Times(tuple(took[True]), failed[True])
