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


def _path(node: ast.expr, names: dict[str, str]) -> str:
    """A route's path: a string, or an f-string of page.py's own string constants."""
    if isinstance(node, ast.Constant):
        return str(node.value)
    assert isinstance(node, ast.JoinedStr), ast.unparse(node)
    return "".join(str(v.value) if isinstance(v, ast.Constant) else names[v.value.id]  # type: ignore[attr-defined]
                   for v in node.values)


def _routes() -> list[tuple[str, str, bool]]:
    """Each route of page.py: its method, its path with an id in each parameter, and whether it
    reads a bearer: by a reader of its own, or under the console's prefix, whose gate reads it."""
    tree = ast.parse((ROOT / "src/convergence/page.py").read_text(encoding="utf-8"))
    names = {t.id: n.value.value for n in tree.body if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant)
             and isinstance(n.value.value, str) for t in n.targets if isinstance(t, ast.Name)}
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for d in node.decorator_list:
            if isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) \
                    and isinstance(d.func.value, ast.Name) and d.func.value.id == "app":
                calls = {c.func.id for c in ast.walk(node) if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)}
                path = re.sub(r"\{[^}]+\}", "20261223T150000Z-0a1b2c3d", _path(d.args[0], names))
                found.append((d.func.attr.upper(), path, bool(calls & BEARER) or path.startswith(names["CONSOLE"])))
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
