"""The pages: plain HTML from the server, no script, nothing loaded from elsewhere.

They sit behind oauth2-proxy and the team sign-in (k8s/oauth2-proxy.yaml). Every
signed-in team member may open /access (and the bundle and theme it loads); every other
page is for people holding the role `convergence`, which the engine checks (`gate` below).
They show what the walks found and change nothing, but for the buttons named here.

    /                                         every service, its units' counts
    /services/OWNER/NAME                      each unit's needs, and its walks
    /services/OWNER/NAME/walks/HASH           one walk's journal, from storage
    POST /services/OWNER/NAME/fulfil          a person's Fulfil of one unit: a request they approve
    /access                                   who is in which permission set (config), and what the
                                              access converger's last check found
    /access/people                            one page of the Team tab: filtered by name, domain and sets
    /access/SLUG                              one person's access (SLUG: their address, @ as [at], . as [dot])
    /access/SLUG/log                          every change of that person's access, newest first
    POST /access/changes                      a controller's or access-proposer's confirmed change: a pull
                                              request, merged, then the Fulfil (changes.py), one at a time
    GET /access/changes/ID                    where a change is
    POST /access/changes/ID/cancel            a cancel asked for: acted on, and read back, by its next step
    POST /access/removals                     a controller's Remove person: a live run, then a pull request
    POST /access/restorations                 a controller's Put back: a live run, then a pull request
    POST /access/resends                      a controller's Resend invitation: a live run
    /approvals                                the open requests, then the last ended ones
    /approvals/ID                             one request: its plan, source, changes and output
    POST /approvals/ID                        a person's Approve or Decline
    POST /runs/ID/again                       an upgrade check's head checked again, next night (upgrades.py)
    /fleet-runs                               the fleet-wide runs fleet-runs.json declares: times, next, last
    POST /fleet-runs/NAME/run                 a person's Run now of one of them (fleetruns.py)
    POST /requests                            a caller's request (a bearer token, no sign-in)
    GET /requests/ID                          its state, for the caller that asked
    POST /audit-commits                       an audit report committed to its labelled PR (audits.py)
    POST /releases                            a release a squad member approved, verified (releases.py)
    GET /releases/ID                          its state, for the run that asked
    GET /releases/ID/key                      the approver's KMS key, for the release's cut Job (signing.py)
    POST /releases/ID/sign                    one object signed with it, for that Job
    POST /releases/ID/cut                     the pull request that Job opened, checked and then merged (cuts.py)
    POST /releases/ID/bundle                  the commit a release's approve job cut on its runner (runner_cuts.py)
    /console/operations                       what runs or lately ended (operations.py), for the console
    /console/access and below                 every /access path above, as JSON, for the console's Access
    /console/maintenance/                     freezes, admin windows and fleet runs (maintenance.py), for its Maintenance
    /healthz                                  open: has a round ended lately
    /busy                                     open: what a restart would break now (busy.py), for the engine's deploy

A person's Fulfil, Approve and Decline are the things a page does. The person is
oauth2-proxy's X-Forwarded-Email, which only the proxy can set (admin/network-policy.yaml
lets nothing else reach the engine), holding the role `convergence`
(X-Forwarded-Groups). Their realm subject id is the `sub` of the access token the proxy
passes (X-Forwarded-Access-Token), recorded with each decision. A gate that names a group
is shown, and decided, only for its members. The form carries a token made from that person and what the
button is for (the service and the unit, or the request and its plan's hash), and the
request must come from this site's own page (Origin), so another site cannot make a
signed-in browser press a button.

/console/ is for the console's server (console.sustenaut.eu), which passes on the signed-in
person's own access token, given to its client `console` for this site. The token's access claim
must hold the role `convergence`, but for /console/access, open to the whole team as /access is;
no cookie counts there, so there is no form or Origin to check. That token never says `controller`
(auth's AccessClaimMapper): there, a controller is who the access config names as one, while the
realm still gives them every role this engine asks for.

/console/, /requests, POST /audit-commits, /releases (a cut Job's /key, /sign and /cut too), and
a run's executor's paths (GET /runs/ID/executor, POST /runs/ID/events), are the places the proxy
lets through without the sign-in (k8s/oauth2-proxy.yaml): they read no X-Forwarded-* header, only
a bearer token (callers.py's, or the run's own).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from collections.abc import Callable
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from . import busy, maintenance, operations
from .approvals import Approvals, Ask
from .callers import Callers, Refused, Requester
from .engine import Engine, Service
from .journals import Journals

STATES = ("ready", "missing", "drift", "blocked", "unknown", "skipped")  # skipped: a frozen unit's (freezes.py)
# The look is Sustenaut/theme's (vendored in theme/, theme.json pins its tag and hashes):
# its tokens, fonts and element defaults, and these few rules made from its tokens.
STYLE = ("body{margin:0;padding:2rem 1rem}main{margin:0 auto;max-width:76rem}"
         "h1,h2,h3{font-family:var(--font-display);line-height:1.25}h2{margin-top:2.5rem}"
         "table{border-collapse:collapse;width:100%;margin-bottom:1.5rem;background:var(--color-surface);"
         "border-radius:var(--radius-panel);overflow:hidden}th,td{padding:.4rem .6rem;"
         "border-bottom:1px solid var(--color-rule);text-align:left;vertical-align:top}"
         "th{color:var(--color-muted);font-weight:600}"
         ".ready{color:var(--color-primary)}.missing,.drift,.blocked{font-weight:600;color:var(--color-bad)}"
         ".unknown{color:var(--color-warn)}"
         ".actions{display:flex;flex-wrap:wrap;gap:.75rem;align-items:center;margin:1rem 0;padding:.75rem 1rem;"
         "background:var(--color-surface);border:1px solid var(--color-rule);border-radius:var(--radius-panel)}"
         ".actions form{display:inline}"
         "button{font:inherit;font-weight:600;min-height:44px;padding:.5rem 1rem;border-radius:var(--radius-control);"
         "border:1px solid var(--color-primary);background:var(--color-primary);color:var(--color-on-primary);"
         "cursor:pointer}button.quiet{background:transparent;color:var(--color-ink);border-color:var(--color-rule-strong)}"
         "button:disabled{background:var(--color-sunken);color:var(--color-muted);border-color:var(--color-rule);"
         "cursor:not-allowed}.why{color:var(--color-muted);font-size:.9em}"
         ".callout{padding:.75rem 1rem;border-radius:var(--radius-control);background:var(--color-warn-soft)}"
         "pre{background:var(--color-sunken);padding:.75rem;border-radius:var(--radius-control);overflow:auto}")
# On a run page, STYLE is for the view a reader without script sees. Unlayered it would beat every
# Tailwind utility the bundle draws with (tabs drawn as buttons, a stray scrollbar on the tab row),
# so it sits in a layer of its own, after Tailwind's base (preflight) and before its components and
# utilities: declared first, this order is the one the page keeps. Served as /static/page.css,
# linked before run.css.
LAYERED_STYLE = f"@layer theme, base, page, components, utilities;@layer page{{{STYLE}}}"
THEME = ("fonts.css", "tokens.css", "base.css")
HEADERS = {"Cache-Control": "private, no-store",
           "Content-Security-Policy": "default-src 'none'; style-src 'self' 'unsafe-inline'; font-src 'self'"}
# The run pages run the bundle (/static/run.js), which polls this site: script and connect from here only.
RUN_HEADERS = {**HEADERS, "Content-Security-Policy": HEADERS["Content-Security-Policy"]
               + "; script-src 'self'; connect-src 'self'"}
# The run page's bundle and styles (web/, built into static/ when the image is built): React on
# @sustenaut/ui. A page without them still works: it shows the run as it is and refreshes.
STATIC_DIR = Path(__file__).parent / "static"
STATIC_TYPES = {"run.js": "text/javascript; charset=utf-8", "run.css": "text/css; charset=utf-8",
                "page.css": "text/css; charset=utf-8", "freezes.js": "text/javascript; charset=utf-8"}
REFRESH_S = 5
# While a freeze is current, /freezes reads itself again this often (web/src/freezes.ts; a reader
# without script gets a refresh) and counts down to the freeze's end each second.
FREEZE_REFRESH_S = 20
# While one of its Jobs runs, a person is watching it: the page keeps up with the Job's stages.
FREEZE_WORKING_S = 2
AUTO = ("The engine fulfils this once a person approves its plan (the unit's Fulfil button). From a laptop: "
        "<code>./with-secrets ./pubdeploy walk --fulfil --unit {unit}</code>")
ROLE = "convergence"
CONSOLE = "/console/"  # what the console's server asks, with the signed-in person's token
# What every signed-in team member may open: the access page, its proposals, and what it loads.
OPEN = re.compile(r"^/(access(/.*)?|static/[^/]+|theme/.+|healthz|busy)$")
CONSOLE_OPEN = re.compile(r"^/console/access(/.*)?$")  # the access page's data, for the console
BODY_BYTES = 16384


def _page(title: str, body: str, status: int = 200, script: str = "", refresh: int = 0) -> HTMLResponse:
    """A page drawn here; `script` (a /static/ name) runs after it, `refresh` seconds reloads it without script."""
    return HTMLResponse(f'<!doctype html><html lang="en"><meta charset="utf-8">'
                        f'<meta name="viewport" content="width=device-width,initial-scale=1">'
                        + (f'<noscript><meta http-equiv="refresh" content="{refresh}"></noscript>' if refresh else "")
                        + f"<title>{escape(title)}</title>"
                        + "".join(f'<link rel="stylesheet" href="/theme/{name}">' for name in THEME)
                        + f"<style>{STYLE}</style><main><h1>{escape(title)}</h1>{body}</main>"
                        + (f'<script src="/static/{script}"></script>' if script else "") + "</html>",
                        status_code=status, headers=RUN_HEADERS if script else HEADERS)


def _data(value: Any) -> str:
    """JSON for a data block: no "</" a browser would read as the block's end."""
    return json.dumps(value).replace("</", "<\\/")


def _run_page(title: str, body: str, data: dict[str, Any], status: int = 200) -> HTMLResponse:
    """A run page: the theme and the run page's styles, the data the bundle starts from, the page as it
    is now for a reader without script (which refreshes every few seconds), and the bundle."""
    return HTMLResponse(f'<!doctype html><html lang="en"><meta charset="utf-8">'
                        f'<meta name="viewport" content="width=device-width,initial-scale=1">'
                        f'<noscript><meta http-equiv="refresh" content="{REFRESH_S}"></noscript>'
                        f"<title>{escape(title)}</title>"
                        + "".join(f'<link rel="stylesheet" href="/theme/{name}">' for name in THEME)
                        + '<link rel="stylesheet" href="/static/page.css">'
                        '<link rel="stylesheet" href="/static/run.css">'
                        f'<script type="application/json" id="page-data">{_data(data)}</script>'
                        f'<main><div id="page"><h1>{escape(title)}</h1>{body}</div></main>'
                        '<script src="/static/run.js"></script></html>',
                        status_code=status, headers=RUN_HEADERS)


def _run_body(view: dict[str, Any]) -> str:
    """The run as a reader without script sees it: its state, its needs and its journal."""
    head = (f"<p>Unit <b>{escape(view['unit'])}</b> · {escape(view['mode'])} · "
            f"<b>{escape(view['state'])}</b>"
            + (f' · <a href="{escape(view["github_run_url"])}">GitHub run</a>' if view.get("github_run_url") else "")
            + f" · <code>{escape(view['id'])}</code></p>")
    needs = [[escape(name), escape(n["grade"]), escape(n["mode"]), f"<span class={escape(n['state'])}>"
              f"{escape(n['state'])}</span>", escape(n["result"]), escape(n["stop"])]
             for name, n in view["needs"].items()]
    journal = "".join(f"<li><code>{escape(e['at'][11:19])} · {escape(e.get('need') or 'run')} · "
                      f"{escape(e.get('from') or '')} → {escape(e.get('to') or '')}"
                      f"{' · ' + escape(e['by']) if e.get('by') else ''}</code>" for e in view["journal"])
    return (head + _table(["Need", "Grade", "Mode", "State", "Last result", "On Stop"], needs, "No needs yet.")
            + f"<h2>Journal</h2><ol>{journal}</ol>"
            + f"<p class=why>Without script this page refreshes every {REFRESH_S} s; approving and stopping "
              "need script.</p>")


def _table(head: list[str], rows: list[list[str]], empty: str) -> str:
    if not rows:
        return f"<p>{escape(empty)}</p>"
    th = "".join(f"<th>{escape(h)}" for h in head)
    return f"<table><tr>{th}</tr>" + "".join("<tr>" + "".join(f"<td>{c}" for c in row) for row in rows) + "</table>"


def _state(state: str) -> str:
    return f"<span class={escape(state) if state in STATES else 'unknown'}>{escape(state)}</span>"


REQUEST_CLASSES = {"done": "ready", "approved": "ready", "declined": "missing", "expired": "missing",
                   "failed": "missing"}


def _request_state(state: str) -> str:
    return f"<span class={REQUEST_CLASSES.get(state, 'unknown')}>{escape(state)}</span>"


def _counts(summary: dict[str, int]) -> str:
    return ", ".join(f"{summary[s]} {_state(s)}" for s in STATES if summary.get(s)) or "no needs"


def _todo(need: dict[str, Any], unit: str) -> str:
    """What gets this need to ready: nothing, the engine's fulfil, the proposal, or a person's step."""
    if need["state"] == "ready":
        return ""
    fix = escape(need.get("fix") or "")
    if need["grade"] == "auto" and need["state"] in ("missing", "drift"):
        return AUTO.format(unit=escape(unit)) + (f"<br>{fix}" if fix else "")
    return fix


def _found(need: dict[str, Any]) -> str:
    """What the walk found: its summary, then each detail it named (names, never a value)."""
    details = [escape(str(d)) for d in need.get("details") or [] if str(d).strip()]
    allowed = need.get("check_seconds")
    if isinstance(allowed, (int, float)) and not isinstance(allowed, bool):
        # A need whose check is expected to be slow says so in its deploy block; shown, so a long check is no surprise.
        details = [f"its check may take {allowed:g} s (check_seconds in the deploy block)", *details]
    return escape(need.get("summary") or "") + "".join(f"<br><span class=why>{d}</span>" for d in details[:10])


def _needs(document: dict[str, Any]) -> str:
    unit = document["service"]["unit"]
    rows = [[f"<code>{escape(n['id'])}</code>", escape(n["type"]), escape(n["grade"]), _state(n["state"]),
             escape(n.get("checked_at") or ""), _found(n), _todo(n, unit)]
            for n in document["needs"]]
    walk = document["walk"]
    said = (f"<p>Walked {escape(walk['started_at'])} from {escape(walk['from'])} by {escape(walk['by'] or 'unknown')}, "
            f"{walk['seconds']:.1f} s, at <code>{escape(document['service']['commit'][:12])}</code> with pubdeploy "
            f"{escape(document['service']['pubdeploy'])}: {_counts(document['summary'])}.</p>")
    return said + _table(["Need", "Type", "Grade", "State", "Checked", "Found", "To make it ready"], rows,
                         "This unit declares no needs.")


def _access_body(seen: dict[str, Any]) -> str:
    """The access page for a reader without script: the converger's last check, then each
    person's sets, then the controllers."""
    check = seen.get("check") or {}
    out = ""
    if check:
        found = check.get("lines", [])
        lines = "".join(f"<br><span class=why>{escape(line)}</span>" for line in found[:50])
        lines += f"<br><span class=why>and {len(found) - 50} more</span>" if len(found) > 50 else ""
        out += (f"<p>The access converger's last check ({escape(check.get('checked_at', ''))}): "
                f"{_state(check.get('state', 'unknown'))} {escape(check.get('summary', ''))}{lines}</p>")
    if seen.get("problem"):
        return out + f"<p class=missing>{escape(seen['problem'])}</p>"
    out += _table(["Person", "Sets"], [[escape(p["address"]), escape(", ".join(p["sets"]) or "none")]
                                       for p in seen.get("people", [])], "The access config names nobody.")
    controllers = ", ".join(seen.get("controllers", []))
    return out + f"<p>Controllers (changed by hand): {escape(controllers or 'none')}.</p>"


def _service_link(repository: str) -> str:
    return f'<a href="/services/{escape(repository)}">{escape(repository)}</a>'


def _fulfillable(document: dict[str, Any]) -> bool:
    return any(n["grade"] == "auto" and n["state"] in ("missing", "drift") for n in document["needs"])


def _freeze_steps(freeze: dict[str, Any]) -> str:
    """A freeze's steps, and the step and verdict lines its Jobs printed."""
    rows = [[escape(name), escape(step["state"]), escape(step["at"]), escape(step.get("said", ""))]
            for name, step in freeze["steps"].items()]
    jobs, lines = freeze["jobs"], freeze["lines"]
    said = "".join(f"<h3>Job {escape(job)}</h3>"
                   + (_table(["Stage", "State", "At", "Said"],
                             [[escape(s["name"]), escape(s["state"]), escape(s.get("at", "")), escape(s.get("said", ""))]
                              for s in jobs[job]], "") if job in jobs else "")
                   + (f"<pre>{escape(chr(10).join(lines[job]))}</pre>" if job in lines else "")
                   for job in dict.fromkeys([*jobs, *lines]))
    return _table(["Step", "State", "At", "Said"], rows, "No step yet.") + said


def _freeze_every(freeze: dict[str, Any]) -> int:
    """How often the page reads a current freeze again, in seconds."""
    return FREEZE_WORKING_S if freeze["working"] else FREEZE_REFRESH_S


def _freeze_clock(freeze: dict[str, Any]) -> str:
    return f'<p id="freeze-clock" data-until="{escape(freeze["until"])}" data-every="{_freeze_every(freeze)}"></p>'


def _unusable(label: str, why: str, slot: str) -> str:
    """A button that cannot be used now: shown disabled, and why, on hover and to a screen reader."""
    return (f'<button type="button" disabled title="{escape(why)}" aria-describedby="why-{escape(slot)}">'
            f'{escape(label)}</button> <span class=why id="why-{escape(slot)}">{escape(why)}</span>')


THEME_DIR = Path(__file__).parent / "theme"
THEME_TYPES = {"css": "text/css; charset=utf-8", "woff2": "font/woff2", "txt": "text/plain; charset=utf-8"}


def _theme() -> dict[str, bytes]:
    """The vendored theme's files, each checked against theme.json's sha256: one that differs is not served."""
    listed = json.loads((THEME_DIR.parent / "theme.json").read_text(encoding="utf-8"))["files"]
    pinned = {f["path"]: f["sha256"] for f in listed}
    files = {name: (THEME_DIR / name).read_bytes() for name in pinned}
    return {name: data for name, data in files.items() if hashlib.sha256(data).hexdigest() == pinned[name]}


def _age(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 3600} h {seconds % 3600 // 60} min" if seconds >= 3600 else f"{seconds // 60} min"


def _source(ask: Ask) -> str:
    """The repository and unit a request is about, or the caller that asked."""
    if ask.repository:
        return escape(ask.repository) + (f", unit {escape(ask.unit)}" if ask.unit else "")
    return escape(ask.requester.name) + (f" ({escape(ask.unit)})" if ask.unit else "")


def _requester(ask: Ask) -> str:
    r = ask.requester
    if r.kind == "github":
        return f"{escape(r.workflow_ref or r.repository)} run by {escape(r.actor or 'unknown')}"
    return escape(r.name) + (" (ServiceAccount)" if r.kind == "kubernetes" else "")


WEB_LINK = re.compile(r"https://[^\s<>\"']+[^\s<>\"'.,;:!?)\]]")


def linked(text: str) -> str:
    """`text` escaped, each https link in it a link (a gate's plan names its drafts by them)."""
    out, at = [], 0
    for found in WEB_LINK.finditer(text):
        out += [escape(text[at:found.start()]),
                f'<a href="{escape(found.group())}" rel="noopener noreferrer">{escape(found.group())}</a>']
        at = found.end()
    return "".join(out) + escape(text[at:])


def _plan_table(ask: Ask) -> str:
    if ask.kind == "gate":
        group = f"<p>For the group <b>{escape(ask.group)}</b> to decide.</p>" if ask.group else ""
        return f"<h2>Plan</h2>{group}<pre>{linked(ask.text)}</pre>"
    if ask.plan is None:
        return "<h2>Plan</h2><p>The unit is being walked read-only for its plan.</p>"
    rows = [[f"<code>{escape(n['need'])}</code>", escape(n["type"]), escape(n["grade"]), _state(n["state"]),
             escape(n["change"])] for n in ask.plan]
    return "<h2>Plan</h2>" + _table(["Need", "Type", "Grade", "State", "What the fulfil changes"], rows,
                                    "Nothing to do: every need is ready.")


def create_app(engine: Engine, journals: Journals, approvals: Approvals, callers: Callers | None = None,
               site: str = "https://convergence.sustenaut.eu", key: bytes | None = None,
               clock=time.time, runs: Any = None, proposals: Any = None, removals: Any = None,
               changes: Any = None, upgrades: Any = None, audits: Any = None, releases: Any = None,
               signing: Any = None, cuts: Any = None, fleet_runs: Any = None, freezes: Any = None,
               waves: Any = None) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def gate(request: Request, call_next):
        """A signed-in person without the role convergence sees /access and what it loads, and
        nothing else. The paths the proxy lets through unsigned carry no X-Forwarded-Email, and
        read only a bearer token; every other path the proxy reaches only signed in.

        Everything under /console/ is the console's server asking for the person whose token it
        passes on: that token alone says who they are, whatever X-Forwarded-* says."""
        if request.scope["path"].startswith(CONSOLE):
            try:
                if callers is None:
                    raise Refused(503, "no-callers")
                who = await run_in_threadpool(callers.at_console, request.headers.get("authorization", ""))
                if ROLE not in who.groups and not CONSOLE_OPEN.match(request.scope["path"]):
                    raise Refused(403, "needs-convergence")
                request.state.asker = who
            except Refused as e:
                return refusal(e)
            return await call_next(request)
        signed_in = request.headers.get("x-forwarded-email", "").strip()
        if signed_in and ROLE not in groups_of(request) and not OPEN.match(request.url.path):
            return _page("Not for you yet", "<p>This page is for people with the role convergence. "
                                            '<a href="/access">Team access</a> is open to every team member.</p>', 403)
        return await call_next(request)
    key = key or secrets.token_bytes(32)  # a new pod's forms are made afresh

    def token(*parts: str) -> str:
        return hmac.new(key, "\n".join(parts).encode(), hashlib.sha256).hexdigest()

    def asker(request: Request) -> Requester | None:
        """The person whose token the console passed on (the gate checked it); None on every other path."""
        return getattr(request.state, "asker", None)

    def address_of(request: Request) -> str:
        """Who is asking, by address: the console's asker, else oauth2-proxy's X-Forwarded-Email."""
        who = asker(request)
        return who.name if who else request.headers.get("x-forwarded-email", "").strip()

    def groups_of(request: Request) -> set[str]:
        """What the person holds: at the console, their token's roles, and `controller` for one the
        access config names. Elsewhere oauth2-proxy's X-Forwarded-Groups, one line per group, each
        maybe a list."""
        if (who := asker(request)) is not None:
            from . import access, proposals  # noqa: PLC0415
            held = set(who.groups)
            named = access.controllers(engine.status.services, engine.clones.path)
            return held | {proposals.CONTROLLER} if {ROLE, proposals.PROPOSER} <= held and who.name.lower() in named \
                else held
        return {g.strip() for line in request.headers.getlist("x-forwarded-groups") for g in line.split(",")
                if g.strip()}

    def subject_of(request: Request) -> str:
        """The signed-in person's realm subject id: the `sub` of the access token oauth2-proxy
        passes, which only the proxy can set (the proxy checked its signature), or ""."""
        parts = request.headers.get("x-forwarded-access-token", "").split(".")
        if len(parts) != 3:
            return ""
        try:
            claims = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
        except ValueError:
            return ""
        sub = claims.get("sub") if isinstance(claims, dict) else None
        return sub if isinstance(sub, str) and len(sub) <= 128 else ""

    def person(request: Request) -> str:
        """The signed-in person holding the role, or ""."""
        actor = address_of(request)
        return actor if actor and ROLE in groups_of(request) else ""

    def why_not_fulfil(actor: str, repository: str, document: dict[str, Any]) -> str:
        """Why the unit's Fulfil cannot be pressed now, or ""."""
        unit = document["service"]["unit"]
        if not actor:
            return "Sign in with the role convergence to fulfil"
        if engine.fulfil_token is None:
            return "This engine has no installation token that may write: it fulfils nothing"
        if all(n["state"] == "ready" for n in document["needs"]):
            return "Nothing to fulfil: every need is ready"
        if not _fulfillable(document):
            return "Nothing the engine can fulfil: what is left is a person's step or a proposal"
        if any(a.kind == "fulfil" and a.repository == repository and a.unit == unit and not a.ended
               for a in approvals.asks.values()):
            return "A request to fulfil this unit is already open: see Approvals"
        if engine.walking(repository).locked():
            return "A walk of this service is running: reload when it ends"
        return ""

    def own_page(request: Request) -> None:
        """A button's request comes from this site's own page. The console sends no cookie another
        site could borrow, only the person's token, so there is nothing to check there."""
        if asker(request) is None and request.headers.get("origin", "") != site:
            raise HTTPException(403, "a button's form comes from this site's own page")

    def actor_of(request: Request) -> str:
        actor = person(request)
        if not actor:
            raise HTTPException(403, "no signed-in person with the role convergence")
        if request.headers.get("origin", "") != site:
            raise HTTPException(403, "a button's form comes from this site's own page")
        return actor

    async def form_of(request: Request) -> dict[str, str]:
        return {k: v[0] for k, v in parse_qs((await request.body()).decode("utf-8", "replace")).items()}

    def button(request: Request, repository: str, document: dict[str, Any], slot: str) -> str:
        """The unit's Fulfil, always shown: pressed, its plan is walked and you approve it."""
        actor, unit = person(request), document["service"]["unit"]
        label = f"Fulfil {unit}"
        why = why_not_fulfil(actor, repository, document)
        if why:
            return _unusable(label, why, slot)
        return (f'<form method="post" action="/services/{escape(repository)}/fulfil">'
                f'<input type="hidden" name="unit" value="{escape(unit)}">'
                f'<input type="hidden" name="token" value="{token("fulfil", actor, repository, unit)}">'
                f'<button title="Walk the plan, then approve it as {escape(actor)}">{escape(label)}</button></form>'
                f" <span class=why>as {escape(actor)}: the plan is walked first, and you approve it</span>")

    def service(owner: str, name: str) -> Service:
        found = engine.status.services.get(f"{owner}/{name}")
        if found is None:
            raise HTTPException(404, "no such service")
        return found

    theme = _theme()

    @app.get("/theme/{path:path}")
    def themed(path: str) -> Response:
        """The theme's files, as theme.json pins them; nothing else is served from here."""
        if path not in theme:
            raise HTTPException(404, "no such file")
        return Response(theme[path], media_type=THEME_TYPES[path.rsplit(".", 1)[-1]],
                        headers={"Cache-Control": "private, max-age=86400"})

    static = {name: (STATIC_DIR / name).read_bytes() for name in STATIC_TYPES if (STATIC_DIR / name).is_file()}
    static["page.css"] = LAYERED_STYLE.encode()

    @app.get("/static/{name}")
    def static_file(name: str) -> Response:
        """The run page's bundle and styles, built into static/ with the image; nothing else."""
        if name not in static:
            raise HTTPException(404, "no such file")
        return Response(static[name], media_type=STATIC_TYPES[name],
                        headers={"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"})

    @app.get("/healthz")
    def healthz() -> JSONResponse:
        ok = engine.healthy()
        return JSONResponse({"ok": ok}, status_code=200 if ok else 503)

    def open_now() -> dict[str, Any]:
        return busy.view(approvals, runs, releases, waves, freezes)

    @app.get("/busy")
    def what_is_open() -> JSONResponse:
        return JSONResponse(open_now(), headers={"Cache-Control": "no-store"})

    @app.get("/")
    def index() -> HTMLResponse:
        status = engine.status
        rows = []
        for s in status.services.values():
            units = "<br>".join(f"{escape(d['service']['unit'])}: {_counts(d['summary'])}"
                                for d in (s.last.documents if s.last else []))
            rows.append([_service_link(s.repository), units or "not walked yet",
                         escape(s.last.started_at if s.last else ""), escape(s.failure)])
        problem = f"<p class=missing>{escape(status.problem)}</p>" if status.problem else ""
        problem += f'<p><a href="/approvals">Approvals</a>: {approvals.awaiting()} awaiting a decision.</p>'
        problem += '<p><a href="/access">Team access</a>: who is in which permission set.</p>'
        return _page("Convergence", problem + _table(["Service", "Units", "Last walk", "Latest try failed"], rows,
                                                     "No service has the role deploy yet, or no round has run."))

    def access_viewer(request: Request) -> dict[str, Any]:
        """Who is looking at /access, and whether they may propose: a controller or access-proposer."""
        from .proposals import may_propose  # noqa: PLC0415
        address = address_of(request)
        may = bool(address) and proposals is not None and may_propose(groups_of(request))
        why = "" if may else ("Sign in to propose changes" if not address else
                              "This engine opens no pull requests" if proposals is None else
                              "Proposing needs the controller role or the permission access-proposer")
        from .removals import may_remove  # noqa: PLC0415
        remove = bool(address) and removals is not None and may_remove(groups_of(request))
        return {"address": address, "may_propose": may, "why": why, "may_remove": remove}

    def head_of(repository: str) -> str:
        ran = engine.clones.runner(["git", "rev-parse", "HEAD"], engine.clones.path(repository),
                                   engine.clones.base_env, 30)
        return ran.stdout.strip() if ran.code == 0 else ""

    @app.get("/access")
    @app.get("/console/access")
    def access_page(request: Request) -> Response:
        """The team's access: JSON (Accept: application/json), else the page (the bundle draws it)."""
        from . import access  # noqa: PLC0415
        seen = access.view(engine.status.services, engine.clones.path, head_of, proposals, access_viewer(request),
                           removals)
        seen["holder"] = changes.holder() if changes is not None else None
        seen["frozen"] = changes.frozen() if changes is not None else None
        if as_data(request):
            return JSONResponse(seen, headers=HEADERS)
        return _run_page("Team access", _access_body(seen), {"kind": "access", "access": seen})

    def as_data(request: Request) -> bool:
        return asker(request) is not None or "application/json" in request.headers.get("accept", "")

    def access_seen(request: Request) -> dict[str, Any]:
        from . import access  # noqa: PLC0415
        return access.view(engine.status.services, engine.clones.path, head_of, proposals, access_viewer(request),
                           removals)

    @app.get("/access/people")
    @app.get("/console/access/people")
    def access_people(request: Request, name: str = "", domain: str = "", page: int = 1) -> JSONResponse:
        """One page of the Team tab: `set` may come more than once (people in every one)."""
        from . import access  # noqa: PLC0415
        seen = access_seen(request)
        if "problem" in seen:
            return JSONResponse({"refused": seen["problem"]}, status_code=503, headers=HEADERS)
        return JSONResponse(access.listing(seen, name, domain, request.query_params.getlist("set"), page),
                            headers=HEADERS)

    @app.post("/access/changes")
    @app.post("/console/access/changes")
    async def start_change(request: Request) -> JSONResponse:
        """A confirmed change: its pull request opened, then merged and applied (changes.py)."""
        from .changes import PAGE_KINDS, Busy  # noqa: PLC0415
        from .proposals import Refusal  # noqa: PLC0415
        viewer = access_viewer(request)
        if not viewer["may_propose"]:
            raise HTTPException(403, viewer["why"])
        if changes is None:
            raise HTTPException(503, "This engine opens no pull requests")
        own_page(request)
        body = await json_of(request)
        asked = body.get("asked") if isinstance(body, dict) else None
        if not isinstance(asked, list) or not all(isinstance(a, dict) for a in asked) or \
                body.get("kind") not in PAGE_KINDS:
            return JSONResponse({"refused": f"a change is {{kind: {'|'.join(PAGE_KINDS)}, subject, asked: [...], "
                                            "blob}"}, status_code=400, headers=HEADERS)
        try:
            change = changes.start(str(body.get("kind") or ""), str(body.get("subject") or "").strip().lower(),
                                   asked, viewer["address"], str(body.get("blob") or ""))
        except Busy as e:
            return JSONResponse({"refused": str(e), "held": e.held.shown() if e.held else None,
                                 **({"frozen": e.frozen} if e.frozen else {})}, status_code=409, headers=HEADERS)
        except Refusal as e:
            return JSONResponse({"refused": e.said, "lines": e.lines}, status_code=e.status, headers=HEADERS)
        return JSONResponse(change.shown(), status_code=201, headers=HEADERS)

    @app.get("/access/changes/{id_}")
    @app.get("/console/access/changes/{id_}")
    def change_state(id_: str) -> JSONResponse:
        """Where a change is: the page's Log asks every few seconds while it is in flight."""
        if changes is None:
            raise HTTPException(404)
        changes.tick()
        found = changes.get(id_)
        if found is None:
            raise HTTPException(404, "no such change")
        return JSONResponse(found.shown(), headers=HEADERS)

    @app.post("/access/changes/{id_}/cancel")
    @app.post("/console/access/changes/{id_}/cancel")
    def cancel_change(id_: str, request: Request) -> JSONResponse:
        """Request cancel: a controller's, or the person's who confirmed it."""
        from .proposals import Refusal  # noqa: PLC0415
        viewer = access_viewer(request)
        found = changes.get(id_) if changes is not None else None
        if found is None:
            raise HTTPException(404, "no such change")
        if not viewer["may_remove"] and viewer["address"] != found.by:
            raise HTTPException(403, "Cancelling is a controller's, or the person's who confirmed it")
        own_page(request)
        try:
            asked = changes.ask_cancel(id_, viewer["address"])
        except Refusal as e:
            return JSONResponse({"refused": e.said}, status_code=e.status, headers=HEADERS)
        return JSONResponse(asked.shown(), status_code=202, headers=HEADERS)

    @app.get("/access/{segment}/log")
    @app.get("/console/access/{segment}/log")
    def person_log(segment: str, request: Request) -> JSONResponse:
        """Every change of a person's access, newest first: the changes confirmed here, the commits
        that changed their entry in config, and their Remove person, Put back and Resend runs."""
        from . import access, history  # noqa: PLC0415
        address = access.email_of(segment)
        seen = access_seen(request)
        if address is None or access.person(seen, address) is None:
            raise HTTPException(404, "config names nobody by that address")
        return JSONResponse({"entries": history.log(address, seen.get("repository", ""), changes, proposals,
                                                    approvals, runs)}, headers=HEADERS)

    @app.get("/access/{segment}")
    @app.get("/console/access/{segment}")
    def person_page(segment: str, request: Request) -> Response:
        """One person's access: JSON (Accept: application/json), else the page (the bundle draws it)."""
        from . import access  # noqa: PLC0415
        address = access.email_of(segment)
        seen = access_seen(request)
        found = access.person(seen, address) if address else None
        if found is None:
            raise HTTPException(404, "config names nobody by that address")
        found["holder"] = changes.holder() if changes is not None else None
        found["frozen"] = changes.frozen() if changes is not None else None
        if as_data(request):
            return JSONResponse(found, headers=HEADERS)
        body = _table(["Set", "Holds"], [[escape(name), escape(", ".join(found["holds"].get(name, [])) or "—")]
                                         for name in found["sets"]], "They are in no set.")
        return _run_page(address, body, {"kind": "access-person", "person": found})

    async def person_action(request: Request, name: str, act: Callable[[Any, str], Any]) -> JSONResponse:
        """A controller's action on one person (removals.py), as a live run: its page, or why not."""
        from .removals import Refusal  # noqa: PLC0415
        viewer = access_viewer(request)
        if not viewer["may_remove"]:
            raise HTTPException(403, f"{name} is a controller's" if removals is not None
                                else "This engine acts on nobody")
        own_page(request)
        frozen = changes.frozen() if changes is not None else None
        if frozen:  # its live run would be refused at the start (freezes.py): say why here instead
            return JSONResponse({"refused": frozen["said"], "frozen": frozen}, status_code=409, headers=HEADERS)
        body = await json_of(request)
        try:
            taken = act(body, viewer["address"])
        except Refusal as e:
            return JSONResponse({"refused": e.said}, status_code=e.status, headers=HEADERS)
        return JSONResponse({"id": taken.id, "run": f"/runs/{taken.id}"}, status_code=201, headers=HEADERS)

    @app.post("/access/removals")
    @app.post("/console/access/removals")
    async def remove_person(request: Request) -> JSONResponse:
        """A controller's Remove person: the account switched off now, by a live run; its removal
        from config proposed once the run is done (removals.py)."""
        return await person_action(request, "Remove person", lambda b, a: removals.remove(b, a))

    @app.post("/access/restorations")
    @app.post("/console/access/restorations")
    async def put_back(request: Request) -> JSONResponse:
        """A controller's Put back: a removed account switched on again by a live run; adding the
        person back to config proposed once the run is done (removals.py)."""
        return await person_action(request, "Put back", lambda b, a: removals.restore(b, a))

    @app.post("/access/resends")
    @app.post("/console/access/resends")
    async def resend_invitation(request: Request) -> JSONResponse:
        """A controller's Resend invitation, by a live run (removals.py)."""
        return await person_action(request, "Resend invitation", lambda b, a: removals.resend(b, a))

    @app.get("/services/{owner}/{name}")
    def page(owner: str, name: str, request: Request) -> HTMLResponse:
        s = service(owner, name)
        body = f"<p class=missing>The latest try, {escape(s.tried_at)}, failed: {escape(s.failure)}</p>" \
            if s.failure else ""
        documents = s.last.documents if s.last else []
        if documents:
            body += '<div class=actions aria-label="Fulfil">' + "<br>".join(
                button(request, s.repository, d, f"top-{i}") for i, d in enumerate(documents)) + "</div>"
        for i, document in enumerate(documents):
            unit = document["service"]["unit"]
            body += (f"<h2>Unit {escape(unit)}</h2><div class=actions>{button(request, s.repository, document, f'unit-{i}')}"
                     f"</div>" + _needs(document))
            try:
                walks = journals.history(s.repository, unit)
                rows = [[f'<a href="/services/{escape(s.repository)}/walks/{escape(w["hash"])}">{escape(w["time"])}</a>',
                         escape(w["principal"])] for w in walks]
                body += "<h3>Walks</h3>" + _table(["When", "Written by"], rows, "No walk is journaled yet.")
            except Exception as e:  # noqa: BLE001 - the history is optional; the page says why it is missing
                body += f"<p>The walk history could not be read ({escape(type(e).__name__)}).</p>"
        if not body:
            body = "<p>Not walked yet.</p>"
        return _page(s.repository, body)

    @app.get("/services/{owner}/{name}/walks/{hash_}")
    def journal(owner: str, name: str, hash_: str) -> HTMLResponse:
        s = service(owner, name)
        try:
            document = journals.journal(hash_)
        except Exception as e:  # noqa: BLE001 - not a hash, not stored, or storage refused
            missing = isinstance(e, ValueError) or type(e).__name__ == "NotFound"
            raise HTTPException(404 if missing else 502, "no such walk" if missing else "storage did not answer") \
                from None
        if document.get("service", {}).get("repository") != s.repository:
            raise HTTPException(404, "no such walk")
        return _page(f"{s.repository}, unit {document['service']['unit']}", _needs(document))

    @app.post("/services/{owner}/{name}/fulfil")
    async def fulfil(owner: str, name: str, request: Request):
        s = service(owner, name)
        actor = actor_of(request)
        form = await form_of(request)
        unit = form.get("unit", "")
        if not hmac.compare_digest(form.get("token", ""), token("fulfil", actor, s.repository, unit)):
            raise HTTPException(403, "the form has expired, or is someone else's: open the page again")
        document = next((d for d in (s.last.documents if s.last else []) if d["service"]["unit"] == unit), None)
        why = why_not_fulfil(actor, s.repository, document) if document else ""
        started = why or approvals.press(s.repository, unit, actor)
        if isinstance(started, str):
            return _page(f"{s.repository}, unit {unit}", f"<p class=missing>Not started: {escape(started)}</p>",
                         status=409)
        return RedirectResponse(f"/approvals/{started.id}", status_code=303)

    @app.get("/fulfils/{id_}")
    def fulfilled(id_: str) -> RedirectResponse:  # 4b's links: a Fulfil is a request now
        return RedirectResponse(f"/approvals/{id_}", status_code=303)

    @app.get("/approvals")
    def listed(request: Request) -> HTMLResponse:
        now = clock()
        groups = groups_of(request)
        opened, ended = ([a for a in asks if a.visible_to(groups)] for asks in approvals.listed())

        def rows(asks: list[Ask]) -> list[list[str]]:
            return [[f'<a href="/approvals/{escape(a.id)}">{escape(a.kind)}</a>', _source(a), _requester(a),
                     _age(now - a.created_at), _request_state(a.state)] for a in asks]
        head = ["Kind", "Repository and unit, or caller", "Asked by", "Age", "State"]
        return _page("Approvals", "<h2>Open</h2>" + _table(head, rows(opened), "No request is open.")
                     + "<h2>Ended</h2>" + _table(head, rows(ended), "No request has ended yet."))

    @app.get("/approvals/{id_}")
    def approval(id_: str, request: Request) -> HTMLResponse:
        ask = approvals.get(id_)
        if ask is None or not ask.visible_to(groups_of(request)):
            raise HTTPException(404, "no such request")
        run = f' (<a href="{escape(ask.run_url)}">the run</a>)' if ask.run_url else ""
        live = f'<p>Its needs walk on <a href="/runs/{escape(ask.id)}">the run page</a>.</p>' if ask.mode == "live" else ""
        sha = f" at <code>{escape(ask.requester.sha[:12])}</code>" if ask.requester.sha else ""
        body = (f"<p>{escape(ask.kind)} of {_source(ask)}, asked by {_requester(ask)}{sha}{run}. "
                f"State: {_request_state(ask.state)}.</p>{live}")
        if ask.plan_sha256:
            body += f"<p>Plan sha256 <code>{escape(ask.plan_sha256)}</code></p>"
        body += _plan_table(ask)
        actor = person(request)
        pressed = ask.state == "awaiting" and ask.approve_on_plan
        why = ("" if ask.state == "awaiting" and actor and not pressed else
               f"This is {ask.approve_on_plan}'s Fulfil: it is approved by them now its plan is walked" if pressed else
               "Sign in with the role convergence to decide" if ask.state == "awaiting" else
               "The plan is being walked: it can be decided once it is shown" if ask.state == "planning" else
               f"This request is {ask.state}: it no longer awaits a decision")
        if why:  # a person's own Fulfil is approved by them as soon as its plan is stored, never by a button
            body += ('<div class=actions><span role=group aria-label="Decide">'
                     + _unusable("Approve", why, "approve") + "</span> <button type=button class=quiet disabled "
                     f'title="{escape(why)}" aria-describedby="why-approve">Decline</button></div>')
        else:
            hidden = (f'<input type="hidden" name="token" value="{token("decide", actor, ask.id, ask.plan_sha256)}">'
                      f'<input type="hidden" name="plan" value="{escape(ask.plan_sha256)}">')
            body += (f'<div class=actions><form method="post" action="/approvals/{escape(ask.id)}">{hidden}'
                     f'<button name="decision" value="approve">Approve</button> '
                     f'<button name="decision" value="decline" class=quiet>Decline</button></form>'
                     f" <span class=why>as {escape(actor)}</span></div>")
        if ask.error:
            body += f"<p class=missing>It did not finish: {escape(ask.error)}</p>"
        if ask.note:
            body += f"<p class=why>{escape(ask.note)}</p>"
        body += "<h2>Changes</h2>" + _table(["State", "When", "By"], [
            [_request_state(c["state"]), escape(c["at"]), escape(c["by"])] for c in ask.changes], "None yet.")
        if ask.kind == "fulfil" and (ask.said or ask.needs):
            body += f"<h2>The Fulfil</h2><pre>{escape(chr(10).join(ask.said))}</pre>"
            body += "".join(_needs(d) for d in ask.documents) or _table(
                ["Need", "State"], [[f"<code>{escape(n['need'])}</code>", _state(n["state"])] for n in ask.needs],
                "No need.")
        page = _page(f"Request {ask.id}", body + '<p><a href="/approvals">Back to the approvals</a></p>')
        if ask.state in ("planning", "running") or pressed or (ask.state == "approved" and ask.kind == "fulfil"):
            page.headers["Refresh"] = "5"  # no script: the browser reloads it
        return page

    @app.post("/approvals/{id_}")
    async def decide(id_: str, request: Request):
        actor = actor_of(request)
        ask = approvals.get(id_)
        if ask is None or not ask.visible_to(groups_of(request)):
            raise HTTPException(404, "no such request")
        form = await form_of(request)
        if form.get("plan", "") != ask.plan_sha256 or not hmac.compare_digest(
                form.get("token", ""), token("decide", actor, ask.id, ask.plan_sha256)):
            raise HTTPException(403, "the form has expired, is someone else's, or shows another plan: open it again")
        if form.get("decision") not in ("approve", "decline"):
            raise HTTPException(400, "approve or decline")
        wanted = "approved" if form["decision"] == "approve" else "declined"
        refused = approvals.decide(ask.id, actor, wanted == "approved", subject=subject_of(request),
                                   group=ask.group or ROLE)
        if refused and any(c["state"] == wanted and c["by"] == actor for c in ask.changes):
            refused = ""  # their own decision already counted (a second press, or their Fulfil's own)
        if refused:
            return _page(f"Request {ask.id}", f"<p class=missing>Not done: {escape(refused)}</p>", status=409)
        return RedirectResponse(f"/approvals/{ask.id}", status_code=303)

    def requester_of(request: Request):
        if callers is None:
            raise Refused(503, "no-callers")
        return callers.verify(request.headers.get("authorization", ""))

    def refusal(e: Refused) -> JSONResponse:
        return JSONResponse({"refused": e.reason}, status_code=e.status, headers=HEADERS)

    # --- Live runs (runs.py): JSON for the run page's poll and buttons, and a remote executor

    def executor_of(run: Any, request: Request) -> bool:
        """Whether the request is the run's executor: its bearer is the run's token."""
        scheme, _, given = request.headers.get("authorization", "").partition(" ")
        return scheme.lower() == "bearer" and bool(run.token) and hmac.compare_digest(given.strip(), run.token)

    def run_of(id_: str) -> Any:
        found = runs.get(id_) if runs is not None else None
        if found is None:
            raise HTTPException(404, "no such run")
        return found

    async def json_of(request: Request) -> Any:
        try:
            return json.loads(await request.body() or b"{}")
        except ValueError:
            raise HTTPException(400, "the body is JSON") from None

    def answered(call: Any, ok: int = 200) -> JSONResponse:
        from .runs import Refusal  # noqa: PLC0415
        try:
            out = call()
        except Refusal as e:
            return JSONResponse({"refused": e.why}, status_code=e.status, headers=HEADERS)
        return JSONResponse(out, status_code=ok, headers=HEADERS)

    def units() -> dict[str, list[str]]:
        """Each service's units, as its pubrules.json names them (read at start and each round),
        else as its last walk found them: what Start a run offers."""
        return {s.repository: s.units or [d["service"]["unit"] for d in (s.last.documents if s.last else [])]
                for s in engine.status.services.values()}

    @app.get("/runs/new")
    def new_run(request: Request) -> HTMLResponse:
        """Start a run: for a signed-in person, the form (the bundle draws it); for anyone else, why not."""
        if runs is None:
            raise HTTPException(503, "this engine has no live runs")
        if not person(request):
            return _page("Start a run", "<p>Sign in with the role convergence to start a run.</p>", 403)
        body = ("<noscript><p>Starting a run needs script: the form reads each unit's machine.</p></noscript>"
                + _table(["Service", "Units"], [[escape(r), escape(", ".join(u))] for r, u in units().items()],
                         "No service has the role deploy yet."))
        return _run_page("Start a run", body, {"kind": "new", "services": units()})

    @app.get("/runs/new/needs")
    def new_run_needs(request: Request, repository: str, unit: str, mode: str = "fulfil") -> JSONResponse:
        """The needs of a unit's compiled machine, each with the mode it would run in: Start a run's list."""
        actor = person(request)
        if not actor:
            raise HTTPException(403, "no signed-in person with the role convergence")
        if repository not in units() or unit not in units()[repository] or mode not in ("check", "fulfil"):
            raise HTTPException(404, "no such unit")
        machine = engine.machine(repository, unit, mode, {}, actor)
        if isinstance(machine, str):
            return JSONResponse({"refused": machine}, status_code=409, headers=HEADERS)
        regions = ((machine.get("states") or {}).get("running") or {}).get("states") or {}
        needs = [{"name": str((r.get("meta") or {}).get("need") or key), "grade": str((r.get("meta") or {}).get("grade")),
                  "mode": "check" if mode == "check" else str((r.get("meta") or {}).get("mode") or "fulfil")}
                 for key, r in regions.items()]
        return JSONResponse({"needs": needs}, headers=HEADERS)

    @app.get("/runs/{id_}")
    def run_state(id_: str, request: Request, since: int | None = None) -> Response:
        """The run: JSON for a poll (`since`, or Accept: application/json), else its page."""
        run = run_of(id_)
        view = runs.view(run, since or 0, person(request))
        if since is not None or "application/json" in request.headers.get("accept", ""):
            headers = {**HEADERS, "Cache-Control": "private, max-age=3600"} if run.ended else HEADERS
            return JSONResponse(view, headers=headers)
        title = f"{run.repository} · {run.unit}"
        return _run_page(title, _run_body(view), {"kind": "run", "run": view, "may_act": bool(person(request))})

    @app.post("/runs")
    async def start_run(request: Request) -> JSONResponse:
        actor = actor_of(request)
        body = await json_of(request)
        if runs is None:
            raise HTTPException(503, "this engine has no live runs")
        if not isinstance(body, dict) or body.get("mode") not in ("check", "fulfil"):
            raise HTTPException(400, "a run is {repository, unit, mode: check|fulfil, modes?}")
        try:
            taken = approvals.person_run(actor, str(body.get("repository") or ""), str(body.get("unit") or ""),
                                         body["mode"], body.get("modes") or {})
        except Refused as e:
            return refusal(e)
        return JSONResponse(runs.view(runs.runs[taken.id], viewer=actor), status_code=201,
                            headers={**HEADERS, "Location": f"/runs/{taken.id}"})

    @app.post("/runs/{id_}/approve")
    async def approve_run(id_: str, request: Request) -> JSONResponse:
        actor, run = actor_of(request), run_of(id_)
        body = await json_of(request)
        if not isinstance(body, dict) or body.get("plan_key") != run.plan_key:
            return JSONResponse({"refused": "the plan changed: look again"}, status_code=409, headers=HEADERS)
        refused = approvals.decide(run.request_id, actor, True)
        if refused:
            return JSONResponse({"refused": refused}, status_code=409, headers=HEADERS)
        return JSONResponse(runs.view(run, viewer=actor), headers=HEADERS)

    @app.post("/runs/{id_}/stop")
    def stop_run(id_: str, request: Request):
        actor, run = actor_of(request), run_of(id_)
        if run.ended:
            return Response(status_code=204, headers=HEADERS)
        return answered(lambda: (runs.stop(run, actor), runs.view(run, viewer=actor))[1])

    @app.post("/runs/{id_}/again")
    def check_again(id_: str, request: Request) -> JSONResponse:
        """A person's ask to check an upgrade check's head again, on the next round inside its
        window (upgrades.py)."""
        actor_of(request)
        run_of(id_)
        refused = upgrades.again(id_) if upgrades is not None else "this engine runs no upgrade checks"
        if refused:
            return JSONResponse({"refused": refused}, status_code=409, headers=HEADERS)
        return JSONResponse({"again": "on the next round inside its window"}, status_code=202, headers=HEADERS)

    @app.get("/fleet-runs")
    def fleet_runs_page(request: Request) -> HTMLResponse:
        """Each declared fleet run: its workflow, times, the next one, its latest starts, and Run now."""
        if fleet_runs is None:
            return _page("Fleet runs", "<p>This engine starts no fleet runs.</p>", 503)
        actor = person(request)
        body = ""
        runs = fleet_runs.view()  # reads the files: their problem is this look's, not the last tick's
        if fleet_runs.problem:
            body += f"<p class=missing>{escape(fleet_runs.problem)}</p>"
        for run in runs:
            when = ", ".join(run["at"]) + " UTC" if run["at"] else "no time"
            if run["days"]:
                when += f" on {', '.join(run['days'])}"
            if run["changed"]:
                when += f"; when {', '.join(run['changed'])} changes"
            inputs = ", ".join(f"{k}={v}" for k, v in sorted(run["inputs"].items())) or "none"
            label = f"Run {run['name']} now"
            why = "" if actor else "Sign in with the role convergence to start a run"
            pressed = _unusable(label, why, f"fleet-{run['name']}") if why else (
                f'<form method="post" action="/fleet-runs/{escape(run["name"])}/run">'
                f'<input type="hidden" name="token" value="{token("fleet-run", actor, run["name"])}">'
                f"<button>{escape(label)}</button></form>")
            rows = [[escape(r["at"]), escape(r["kind"] + (f" {r['slot']}" if r.get("slot") else "")), escape(r["by"]),
                     (f'<a href="{escape(r["url"])}">{escape(r["state"])}</a>' if r.get("url") else escape(r["state"]))
                     + (f" <span class=why>{escape(r['why'])}</span>" if r.get("why") else "")]
                    for r in run["rows"]]
            body += (f"<h2 id=\"{escape(run['name'])}\">{escape(run['name'])}</h2>"
                     + (f"<p>{escape(run['description'])}</p>" if run["description"] else "")
                     + f"<p><code>{escape(run['workflow'])}</code>, inputs {escape(inputs)}. {escape(when)}"
                     + (f", late after {run['late_after_minutes']} minutes" if run["late_after_minutes"] else "")
                     + f". Next: {escape(run['next'] or 'none')}.</p>"
                     + pressed + _table(["Asked", "Why", "By", "State"], rows, "Not started yet."))
        return _page("Fleet runs", body or "<p>No state repository declares a fleet run.</p>")

    @app.post("/fleet-runs/{name}/run")
    async def fleet_run_now(name: str, request: Request):
        """A person's Run now: the declared workflow and inputs, dispatched unless one is in flight."""
        actor = actor_of(request)
        form = await form_of(request)
        if not hmac.compare_digest(form.get("token", ""), token("fleet-run", actor, name)):
            raise HTTPException(403, "the form has expired, or is someone else's: open the page again")
        refused = fleet_runs.run_now(name, actor) if fleet_runs is not None else "this engine starts no fleet runs"
        if refused:
            return _page("Fleet runs", f"<p class=missing>Not started: {escape(refused)}</p>", status=409)
        return RedirectResponse(f"/fleet-runs#{quote(name)}", status_code=303)

    @app.get("/freezes")
    def freezes_page(request: Request) -> Response:
        """The admin freeze (freezes.py): the current one, its steps and Job lines, Freeze and
        Unfreeze; JSON for Accept: application/json."""
        if freezes is None:
            return _page("Freezes", "<p>This engine freezes nothing.</p>", 503)
        actor, view = person(request), freezes.view()
        if "application/json" in request.headers.get("accept", ""):
            return JSONResponse(view, headers=HEADERS)
        body = f"<p class=missing>{escape(view['problem'])}</p>" if view["problem"] else ""
        current = view["current"]
        window = bool(current) and current.get("kind") == "window"
        if window:
            body += (f"<h2>{escape(current['what'])} admin window: {escape(current['state'])}</h2>"
                     f"<p>By {escape(current['by'])} at {escape(current['at'])}, until {escape(current['until'])}, "
                     f"when the engine closes it: {escape(current['reason'])}</p>"
                     + _freeze_clock(current) + _freeze_steps(current))
            if current.get("why"):
                body += f"<p class=missing>{escape(current['why'])}</p>"
            if current["state"] in ("open", "close-failed"):
                label = "Close again" if current["state"] == "close-failed" else "Close the admin window"
                body += (_unusable(label, "Sign in with the role convergence to close it", "close") if not actor else
                         f'<form method="post" action="/freezes/{escape(current["id"])}/close">'
                         f'<input type="hidden" name="token" value="{token("close", actor, current["id"])}">'
                         f"<button>{escape(label)}</button></form>")
        elif current:
            body += (f"<h2>{escape(current['what'])} is frozen: {escape(current['state'])}</h2>"
                     f"<p>By {escape(current['by'])} at {escape(current['at'])}, until {escape(current['until'])}: "
                     f"{escape(current['reason'])}</p>"
                     + _freeze_clock(current) + _freeze_steps(current))
            if current.get("why"):
                body += f"<p class=missing>{escape(current['why'])}</p>"
            if current.get("past"):
                body += f"<p class=missing>Past its end at {escape(current['until'])}: unfreeze it.</p>"
            if current["state"] in ("frozen", "unfreeze-failed"):
                label = "Unfreeze again" if current["state"] == "unfreeze-failed" else f"Unfreeze {current['what']}"
                body += (_unusable(label, "Sign in with the role convergence to unfreeze", "unfreeze") if not actor else
                         f'<form method="post" action="/freezes/{escape(current["id"])}/unfreeze">'
                         f'<input type="hidden" name="token" value="{token("unfreeze", actor, current["id"])}">'
                         f"<button>{escape(label)}</button></form>")
        for repository, d in sorted(view["declared"].items()):
            body += (f"<h2>{escape(repository)}</h2><p>Freezing closes {escape(d['what'])} to changes of accounts, "
                     f"clients and permissions (sign-in keeps working) for up to {d['max_minutes']} minutes: access "
                     f"changes wait, {escape(d['workflow'])} is off, and no run of unit {escape(d['unit'])} starts. "
                     "A laptop deploy walk of the unit reopens the admin tunnel: walk nothing while frozen. The "
                     "time estimate is a reminder: the freeze never ends by itself, and past it "
                     f"{escape(d['what'])} turns red until someone presses Unfreeze.</p>")
            if current:
                continue
            if d.get("tunnel"):
                body += (f"<p>Its admin tunnel is closed by default. An admin window opens it for up to "
                         f"{d['max_minutes']} minutes, for work from a laptop; the engine closes it at the end. "
                         "Access changes go on meanwhile.</p>")
                body += (_unusable("Open an admin window", "Sign in with the role convergence to open one",
                                   f"window-{repository}") if not actor else
                         f'<form method="post" action="/freezes/windows"><input type="hidden" name="repository" '
                         f'value="{escape(repository)}"><input type="hidden" name="token" '
                         f'value="{token("window", actor, repository)}"><label>Minutes <input name="minutes" '
                         f'type="number" min="1" max="{d["max_minutes"]}" value="{min(15, d["max_minutes"])}" '
                         'required></label> <label>Why <input name="reason" maxlength="200" required></label> '
                         "<button>Open an admin window</button></form>")
            if not actor:
                body += _unusable(f"Freeze {d['what']}", "Sign in with the role convergence to freeze", repository)
                continue
            body += (f'<form method="post" action="/freezes"><input type="hidden" name="repository" '
                     f'value="{escape(repository)}"><input type="hidden" name="token" '
                     f'value="{token("freeze", actor, repository)}"><label>Time estimate (minutes) <input name="minutes" '
                     f'type="number" min="1" max="{d["max_minutes"]}" value="{min(15, d["max_minutes"])}" required>'
                     '</label> <label>Why <input name="reason" maxlength="200" required></label> '
                     f"<button>Freeze {escape(d['what'])}</button></form>")
        rows = [[escape(c["id"]), escape(c["what"] + (" admin window" if c.get("kind") == "window" else "")),
                 escape(c["by"]), escape(c["at"]), escape(c["state"])
                 + (f" <span class=why>{escape(c['why'])}</span>" if c.get("why") else "")] for c in view["ended"]]
        body += "<h2>Ended</h2>" + _table(["Freeze", "Of", "By", "At", "State"], rows, "None yet.")
        if current:  # it moves on its own: the page follows it (web/src/freezes.ts)
            return _page("Freezes", body, script="freezes.js", refresh=_freeze_every(current))
        return _page("Freezes", body or "<p>No state repository declares a freeze.</p>")

    @app.get("/operations")
    @app.get(f"{CONSOLE}operations")
    def running(request: Request) -> Response:
        """What runs or lately ended (operations.py), for the console: JSON, and 304 with no body
        while nothing changed since the ETag the caller has."""
        body = json.dumps(operations.document(freezes, waves, clock()), sort_keys=True).encode()
        tag = f'"{hashlib.sha256(body).hexdigest()[:32]}"'
        if tag in [t.strip() for t in request.headers.get("if-none-match", "").split(",")]:
            return Response(status_code=304, headers={**HEADERS, "ETag": tag})
        return Response(body, media_type="application/json", headers={**HEADERS, "ETag": tag})

    maintenance.add(app, freezes, fleet_runs, address_of, HEADERS, lambda: open_now()["open"])

    @app.post("/freezes")
    async def freeze_now(request: Request):
        actor = actor_of(request)
        if freezes is None:
            raise HTTPException(503, "this engine freezes nothing")
        form = await form_of(request)
        repository = form.get("repository", "")
        if not hmac.compare_digest(form.get("token", ""), token("freeze", actor, repository)):
            raise HTTPException(403, "the form has expired, or is someone else's: open the page again")
        try:
            minutes = int(form.get("minutes", ""))
        except ValueError:
            minutes = 0
        from .freezes import Refused as NotFrozen  # noqa: PLC0415
        try:
            freezes.freeze(repository, minutes, form.get("reason", ""), actor)
        except NotFrozen as e:
            return _page("Freezes", f"<p class=missing>Not frozen: {escape(str(e))}</p>", status=409)
        return RedirectResponse("/freezes", status_code=303)

    @app.post("/freezes/windows")
    async def window_now(request: Request):
        actor = actor_of(request)
        if freezes is None:
            raise HTTPException(503, "this engine freezes nothing")
        form = await form_of(request)
        repository = form.get("repository", "")
        if not hmac.compare_digest(form.get("token", ""), token("window", actor, repository)):
            raise HTTPException(403, "the form has expired, or is someone else's: open the page again")
        try:
            minutes = int(form.get("minutes", ""))
        except ValueError:
            minutes = 0
        from .freezes import Refused as NotOpened  # noqa: PLC0415
        try:
            freezes.open_window(repository, minutes, form.get("reason", ""), actor)
        except NotOpened as e:
            return _page("Freezes", f"<p class=missing>Not opened: {escape(str(e))}</p>", status=409)
        return RedirectResponse("/freezes", status_code=303)

    @app.post("/freezes/{id_}/close")
    async def close_now(id_: str, request: Request):
        actor = actor_of(request)
        if freezes is None:
            raise HTTPException(503, "this engine freezes nothing")
        form = await form_of(request)
        if not hmac.compare_digest(form.get("token", ""), token("close", actor, id_)):
            raise HTTPException(403, "the form has expired, or is someone else's: open the page again")
        from .freezes import Refused as NotClosed  # noqa: PLC0415
        try:
            freezes.close_window(id_, actor)
        except NotClosed as e:
            return _page("Freezes", f"<p class=missing>Not closed: {escape(str(e))}</p>", status=409)
        return RedirectResponse("/freezes", status_code=303)

    @app.post("/freezes/{id_}/unfreeze")
    async def unfreeze_now(id_: str, request: Request):
        actor = actor_of(request)
        if freezes is None:
            raise HTTPException(503, "this engine freezes nothing")
        form = await form_of(request)
        if not hmac.compare_digest(form.get("token", ""), token("unfreeze", actor, id_)):
            raise HTTPException(403, "the form has expired, or is someone else's: open the page again")
        from .freezes import Refused as NotFrozen  # noqa: PLC0415
        try:
            freezes.unfreeze(id_, actor)
        except NotFrozen as e:
            return _page("Freezes", f"<p class=missing>Not unfrozen: {escape(str(e))}</p>", status=409)
        return RedirectResponse("/freezes", status_code=303)

    @app.post("/runs/{id_}/needs/{name}/cancel")
    async def cancel_need(id_: str, name: str, request: Request) -> JSONResponse:
        actor, run = actor_of(request), run_of(id_)
        body = await json_of(request)
        return answered(lambda: (runs.cancel(run, name, body, actor), runs.view(run, viewer=actor))[1])

    @app.post("/runs/{id_}/needs/{name}/mode")
    async def need_mode(id_: str, name: str, request: Request) -> JSONResponse:
        actor, run = actor_of(request), run_of(id_)
        body = await json_of(request)
        mode = body.get("mode") if isinstance(body, dict) else None
        return answered(lambda: {"plan_key": runs.set_mode(run, name, mode, actor)})

    @app.get("/runs/{id_}/executor")
    def run_for_executor(id_: str, request: Request) -> JSONResponse:
        """The run, as its remote executor reads it: the run's own bearer token, and no sign-in
        (oauth2-proxy lets this path through, as it does the events), so no X-Forwarded-* is read."""
        run = run_of(id_)
        if not executor_of(run, request):
            return JSONResponse({"refused": "not-this-runs-executor"}, status_code=403, headers=HEADERS)
        return JSONResponse(runs.view(run), headers=HEADERS)

    @app.post("/runs/{id_}/events")
    async def run_event(id_: str, request: Request) -> JSONResponse:
        run = run_of(id_)
        if not executor_of(run, request):
            return JSONResponse({"refused": "not-this-runs-executor"}, status_code=403, headers=HEADERS)
        body = await json_of(request)
        return answered(lambda: runs.event(run, body))

    @app.post("/requests")
    async def ask(request: Request) -> JSONResponse:
        try:
            requester = requester_of(request)
            raw = await request.body()
            if len(raw) > BODY_BYTES:
                raise Refused(413, "too-large")
            try:
                body = json.loads(raw)
            except ValueError:
                raise Refused(400, "not-json") from None
            taken = approvals.ask(requester, body)
        except Refused as e:
            return refusal(e)
        return JSONResponse(approvals.answer(taken, site), status_code=201,
                            headers={**HEADERS, "Location": f"/requests/{taken.id}"})

    @app.post("/audit-commits")
    async def audit_commit(request: Request) -> JSONResponse:
        """A labelled pull request's audit report, committed for pubrules' audit workflow
        (audits.py): its run's bearer token, and no sign-in."""
        from .audits import BODY_BYTES as AUDIT_BYTES
        try:
            if audits is None:
                raise Refused(503, "no-audit-commits")
            requester = requester_of(request)
            raw = await request.body()
            if len(raw) > AUDIT_BYTES:
                raise Refused(413, "too-large")
            try:
                body = json.loads(raw)
            except ValueError:
                raise Refused(400, "not-json") from None
            outcome = audits.commit(requester, body)
        except Refused as e:
            return refusal(e)
        return JSONResponse(outcome, status_code=201 if outcome["state"] == "committed" else 200, headers=HEADERS)

    @app.post("/releases")
    async def release(request: Request) -> JSONResponse:
        """A release a squad member approved, for pubrules' release workflow (releases.py): its
        run's bearer token, and no sign-in."""
        try:
            if releases is None:
                raise Refused(503, "no-releases")
            requester = requester_of(request)
            raw = await request.body()
            if len(raw) > BODY_BYTES:
                raise Refused(413, "too-large")
            try:
                body = json.loads(raw)
            except ValueError:
                raise Refused(400, "not-json") from None
            taken = releases.ask(requester, body)
        except Refused as e:
            return refusal(e)
        return JSONResponse(taken.answer(), status_code=201, headers={**HEADERS, "Location": f"/releases/{taken.id}"})

    def cut_of(id_: str, request: Request) -> Any:
        """The release whose cut Job sent the request: its bearer is that release's token."""
        if releases is None or signing is None:
            raise Refused(503, "no-release-signing")
        scheme, _, given = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not given.strip():
            raise Refused(401, "no-token")
        return releases.by_token(id_, given.strip())

    @app.get("/releases/{id_}/key")
    def release_key(id_: str, request: Request) -> JSONResponse:
        """The approver's key version and its public key, for the release's cut Job (signing.py)."""
        try:
            found = cut_of(id_, request)
            if found.state != "cutting":
                raise Refused(409, "not-cutting")
            answer = signing.key(found)
        except Refused as e:
            return refusal(e)
        return JSONResponse(answer, headers=HEADERS)

    @app.post("/releases/{id_}/sign")
    async def release_sign(id_: str, request: Request) -> JSONResponse:
        """One object signed with the approver's key, for the release's cut Job (signing.py)."""
        from .signing import TARGET_BYTES
        try:
            found = cut_of(id_, request)
            raw = await request.body()
            if len(raw) > TARGET_BYTES * 2:
                raise Refused(413, "too-large")
            try:
                body = json.loads(raw)
            except ValueError:
                raise Refused(400, "not-json") from None
            answer = signing.sign(found, body)
        except Refused as e:
            return refusal(e)
        return JSONResponse(answer, headers=HEADERS)

    @app.post("/releases/{id_}/cut")
    async def release_cut(id_: str, request: Request) -> JSONResponse:
        """The pull request the release's cut Job opened: checked, then merged (cuts.py)."""
        try:
            found = cut_of(id_, request)
            if cuts is None:
                raise Refused(503, "no-release-cuts")
            raw = await request.body()
            if len(raw) > 4096:
                raise Refused(413, "too-large")
            try:
                body = json.loads(raw)
            except ValueError:
                raise Refused(400, "not-json") from None
            answer = cuts.cut(found, body)
        except Refused as e:
            return refusal(e)
        return JSONResponse(answer, headers=HEADERS)

    @app.post("/releases/{id_}/bundle")
    async def release_bundle(id_: str, request: Request) -> JSONResponse:
        """The commit the release's approve job cut on its runner: checked, pushed, opened and
        then merged (runner_cuts.py)."""
        from .runner_cuts import BUNDLE_BYTES
        try:
            found = cut_of(id_, request)
            if not hasattr(cuts, "bundle"):
                raise Refused(503, "no-runner-cuts")
            raw = await request.body()
            if len(raw) > BUNDLE_BYTES * 4 // 3 + 65536:
                raise Refused(413, "too-large")
            try:
                body = json.loads(raw)
            except ValueError:
                raise Refused(400, "not-json") from None
            answer = cuts.bundle(found, body)
        except Refused as e:
            return refusal(e)
        return JSONResponse(answer, headers=HEADERS)

    @app.get("/releases/{id_}")
    def release_poll(id_: str, request: Request) -> JSONResponse:
        """The release, for the run that asked (the same run id and repository) and no one else;
        where the run cuts it, the cut's tokens once, to the attempt that asked (runner_cuts.py)."""
        try:
            if releases is None:
                raise Refused(503, "no-releases")
            requester = requester_of(request)
            found = releases.get(id_)
            if found is None or not found.requester.same(requester):
                raise Refused(403, "not-your-release")
            cut = cuts.hand_off(found, requester) if hasattr(cuts, "hand_off") else None
        except Refused as e:
            return refusal(e)
        return JSONResponse({**found.answer(), **({"cut": cut} if cut else {})}, headers=HEADERS)

    async def wave_body(request: Request) -> Any:
        raw = await request.body()
        if len(raw) > BODY_BYTES:
            raise Refused(413, "too-large")
        try:
            return json.loads(raw)
        except ValueError:
            raise Refused(400, "not-json") from None

    @app.post("/waves")
    async def wave_plan(request: Request) -> JSONResponse:
        """The next wave, from pubrules' release-wave workflow's plan job (waves.py)."""
        try:
            if waves is None:
                raise Refused(503, "no-waves")
            taken = waves.plan(requester_of(request), await wave_body(request))
        except Refused as e:
            return refusal(e)
        return JSONResponse(waves.answer(taken), status_code=201, headers={**HEADERS, "Location": f"/waves/{taken.id}"})

    @app.get("/waves/{id_}")
    def wave_poll(id_: str, request: Request) -> JSONResponse:
        """The wave, for its run and no one else."""
        try:
            if waves is None:
                raise Refused(503, "no-waves")
            found = waves.get(id_, requester_of(request))
        except Refused as e:
            return refusal(e)
        return JSONResponse(waves.answer(found), headers=HEADERS)

    @app.post("/waves/{id_}/approve")
    async def wave_approve(id_: str, request: Request) -> JSONResponse:
        """The wave's approve job, once a squad member approved it (waves.py R1, R2)."""
        try:
            if waves is None:
                raise Refused(503, "no-waves")
            requester = requester_of(request)
            found = waves.approve(id_, requester, await wave_body(request))
        except Refused as e:
            return refusal(e)
        return JSONResponse(waves.answer(found), headers=HEADERS)

    @app.post("/waves/{id_}/done")
    async def wave_done(id_: str, request: Request) -> JSONResponse:
        """What the wave's done job found of each tag and registry (waves.py R6)."""
        try:
            if waves is None:
                raise Refused(503, "no-waves")
            requester = requester_of(request)
            found = waves.done(id_, requester, await wave_body(request))
        except Refused as e:
            return refusal(e)
        return JSONResponse(waves.answer(found), headers=HEADERS)

    @app.get("/requests/{id_}")
    def poll(id_: str, request: Request) -> JSONResponse:
        try:
            requester = requester_of(request)
            ask = approvals.get(id_)
            if ask is not None and ask.kind == "gate" and requester.reads(ask.group):
                return JSONResponse(approvals.member_answer(ask, site), headers=HEADERS)
            if ask is None or not ask.requester.same(requester):
                raise Refused(403, "not-your-request")
        except Refused as e:
            return refusal(e)
        return JSONResponse(approvals.answer(ask, site), headers=HEADERS)

    return app
