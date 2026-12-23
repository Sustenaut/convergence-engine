"""oauth2-proxy's skip-auth lines against the engine's bearer routes (page.py), read from the source."""

from __future__ import annotations

import ast
import re
from pathlib import Path

from pytest_bdd import given, scenarios, then, when

scenarios("../features/proxy.feature")

ROOT = Path(__file__).resolve().parents[2]
BEARER = {"requester_of", "executor_of", "cut_of"}  # page.py's readers of a bearer token
LINE = re.compile(r"--skip-auth-route=(GET|POST)=(\S+)")
UNSIGNED = {("GET", "/healthz")}  # no token at all


def _routes() -> list[tuple[str, str, bool]]:
    """Each route of page.py: its method, its path with an id in each parameter, and whether it reads a bearer."""
    found = []
    for node in ast.walk(ast.parse((ROOT / "src/convergence/page.py").read_text(encoding="utf-8"))):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for d in node.decorator_list:
            if isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) \
                    and isinstance(d.func.value, ast.Name) and d.func.value.id == "app":
                calls = {c.func.id for c in ast.walk(node) if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)}
                path = re.sub(r"\{[^}]+\}", "20261223T150000Z-0a1b2c3d", d.args[0].value)
                found.append((d.func.attr.upper(), path, bool(calls & BEARER)))
    return found


@when("the engine's routes are read, and those that read a bearer token", target_fixture="routes")
def routes() -> list[tuple[str, str, bool]]:
    found = _routes()
    assert sum(bearer for _, _, bearer in found) >= 10, "page.py's bearer readers were renamed"
    return found


@given("oauth2-proxy's skip-auth lines", target_fixture="lines")
def lines() -> list[tuple[str, re.Pattern]]:
    text = (ROOT / "k8s/oauth2-proxy.yaml").read_text(encoding="utf-8")
    return [(method, re.compile(pattern)) for method, pattern in LINE.findall(text)]


@then("every bearer route is let through by a skip-auth line of its method")
def bearer_through(routes, lines) -> None:
    missing = [f"{m} {p}" for m, p, bearer in routes if bearer
               and not any(lm == m and rx.search(p) for lm, rx in lines)]
    assert not missing, f"no skip-auth line for {missing}"


@then("every skip-auth line lets through a bearer route, or the health check")
def lines_used(routes, lines) -> None:
    wanted = [(m, p) for m, p, bearer in routes if bearer or (m, p) in UNSIGNED]
    idle = [f"{lm} {rx.pattern}" for lm, rx in lines if not any(m == lm and rx.search(p) for m, p in wanted)]
    assert not idle, f"skip-auth lines with no bearer route: {idle}"
