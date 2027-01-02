"""The cublet explorer's code level, for the console's Network area: the graph file and the kinds
file cubletgraph's nightly job writes into the private cubletgraph-data repository, in pgraph's
format 1.

The engine reads them from its own clone of that repository's default branch, with the token it
reads every repository with, so the console holds no GitHub token. The whole team may look, as on
/access: the code level names no instance, no host and no secret. The infrastructure levels, which
do, come later and only with the role convergence.

The answer is kept for a minute, so a page opened by many people costs one fetch.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from typing import Any

from .clones import CloneFailed, Clones

REPOSITORY = "cubletgraph-data"
FILES = {"graph": "graph/code.graph.json", "kinds": "graph/code.kinds.json"}
KEEP_SECONDS = 60


class Code:
    """The code level, read from the clone at most once a `KEEP_SECONDS`."""

    def __init__(self, clones: Clones, token: Callable[[], str], owner: str,
                 clock: Callable[[], float] = time.time) -> None:
        self.clones, self.token, self.clock = clones, token, clock
        self.slug = f"{owner}/{REPOSITORY}"
        self._kept: tuple[dict[str, Any], float] | None = None
        self._lock = threading.Lock()

    def read(self) -> dict[str, Any]:
        """`{"graph", "kinds", "commit"}`, or `{"problem"}` saying why there is none."""
        with self._lock:
            if self._kept and self.clock() < self._kept[1]:
                return self._kept[0]
            seen = self._read()
            self._kept = (seen, self.clock() + KEEP_SECONDS)
            return seen

    def _read(self) -> dict[str, Any]:
        try:
            with self.clones.held(self.slug):
                clone = self.clones.refresh(self.slug, self.token())
                ran = self.clones.runner(["git", "rev-parse", "HEAD"], clone, self.clones.base_env, 30)
                texts = {k: (clone / path).read_text(encoding="utf-8") for k, path in FILES.items()}
        except CloneFailed:
            return {"problem": f"{self.slug} could not be read"}
        except FileNotFoundError:
            return {"problem": f"{self.slug} has no graph files yet: its nightly job has not written them"}
        try:
            files = {k: json.loads(t) for k, t in texts.items()}
        except ValueError:
            return {"problem": f"{self.slug}'s graph files are not JSON"}
        if not all(isinstance(f, dict) for f in files.values()):
            return {"problem": f"{self.slug}'s graph files are not JSON objects"}
        return {**files, "commit": ran.stdout.strip() if ran.code == 0 else ""}
