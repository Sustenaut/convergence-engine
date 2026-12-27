"""GitHub's REST API, faked, as the engine's Caller reaches it (workflows.GitHubReads)."""

from __future__ import annotations

import json
from collections.abc import Callable
from urllib.parse import urlsplit

from integrations.calls import Response, Unavailable

from convergence.workflows import API


class FakeGitHub:
    """GitHub's REST API as the engine's Caller reaches it: an answer per method and path,
    and every call kept."""

    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], tuple[int, object]] = {}
        self.calls: list[dict] = []
        self.unreachable = False
        self.minted: list[str] = []
        self.silent: set[str] = set()  # paths GitHub does not answer
        self.fails: dict[str, int] = {}  # paths GitHub answers with a failure, which the Caller raises
        self.then: dict[tuple[str, str], Callable[[], None]] = {}  # what a call changes, once it is answered

    def answer(self, method: str, path: str, status: int, found: object = None) -> None:
        self.routes[(method, path)] = (status, found)

    def call(self, plugin, operation, request):
        if self.unreachable:
            raise OSError("connection refused")
        parts = urlsplit(request.url)
        path = parts.path + (f"?{parts.query}" if parts.query else "")
        assert request.url.startswith((API, "https://github.com/login/oauth/"))
        self.calls.append({"plugin": plugin, "operation": operation, "method": request.method, "path": path,
                           "authorization": request.headers.get("Authorization", ""),
                           "body": json.loads(request.body) if request.body else None})
        if path in self.silent:
            raise OSError(f"no answer to {request.headers} {request.body}")
        if path in self.fails:
            failed = Response(self.fails[path], b"<html>")
            raise Unavailable(plugin, operation, f"HTTP {failed.status}", failed)
        status, found = self.routes.get((request.method, path), (404, {"message": "Not Found"}))
        if status < 400:
            self.then.get((request.method, path), lambda: None)()

        class Answer:
            body = b"" if found is None else found if isinstance(found, bytes) else json.dumps(found).encode()
            ok = status < 400

            def json(self):
                return json.loads(self.body)
        answer = Answer()
        answer.status = status
        return answer

    def writes(self) -> list[dict]:
        return [c for c in self.calls if c["method"] != "GET"]
