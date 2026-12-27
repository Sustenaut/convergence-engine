#!/usr/bin/env python3
"""Proves, in SustenautTest, what GitHub does when a person approves a deployment through an App.

    python3 scripts/prove-approvals.py

The console is to let a person approve a release wave as themselves: GitHub asks them, the engine
gets a token for that one approval, and gives up the grant. GitHub's documentation leaves some of
this open, so this does the round for real, on a repository and an App made for it, and says what
GitHub did.

A person runs this, in their own terminal: it approves a deployment in their name, so no agent may
start it, nor answer GitHub's questions. It needs `gh`, signed in as an owner of SustenautTest.

It makes a public repository (a private one has no required reviewers on GitHub's free plan), a team
with the person in it, as release waves have, a team with nobody in it, and an App. The repository
and the teams are deleted at the end; GitHub lets only a person delete an App, so its page opens. What GitHub answered is written to a file with every
token, code and secret taken out. The App's secret and the tokens are never written or shown.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import pathlib
import queue
import secrets
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

ORG = "SustenautTest"
API = "https://api.github.com"
WEB = "https://github.com"
OURS, OTHERS = "release-wave", "someone-elses"  # the environments: the person's to approve, and not
SCOPES = {"repo", "workflow", "admin:org", "delete_repo"}
PATIENCE = 600  # seconds a person has for a step in the browser
ASKED = {"1": "account picker, then the authorise page", "2": "authorise page only",
         "3": "account picker only", "4": "nothing: it came straight back"}
WORKFLOW = f"""name: wave
on: workflow_dispatch
permissions: {{}}
jobs:
  ours:
    runs-on: ubuntu-latest
    environment: {OURS}
    steps: [{{ run: 'true' }}]
  others:
    runs-on: ubuntu-latest
    environment: {OTHERS}
    steps: [{{ run: 'true' }}]
"""


class Stop(Exception):
    """The walk can't go on, and why."""


class Record:
    """What GitHub answered, kept with every secret taken out."""

    def __init__(self) -> None:
        self.hidden: dict[str, str] = {}
        self.calls: list[dict[str, Any]] = []
        self.facts: list[str] = []

    def hide(self, value: str, name: str) -> str:
        if value:
            self.hidden[value] = f"<{name}>"
        return value

    def clean(self, value: Any) -> Any:
        text = json.dumps(value)
        for secret, name in self.hidden.items():
            text = text.replace(secret, name)
        return json.loads(text)

    def fact(self, text: str) -> None:
        self.facts.append(text)
        print(f"  -> {text}")


record = Record()


def gh(method: str, path: str, body: Any = None, missing: bool = False) -> Any:
    """GitHub's answer to the person's own `gh`; None for a 404 when `missing` is allowed."""
    ran = subprocess.run(["gh", "api", "-X", method, path, *(["--input", "-"] if body is not None else [])],
                         input=None if body is None else json.dumps(body), capture_output=True, text=True, check=False, timeout=60)
    if ran.returncode:
        if missing and "HTTP 404" in ran.stderr:
            return None
        raise Stop(f"{method} {path}: {ran.stderr.strip()}")
    return json.loads(ran.stdout) if ran.stdout.strip() else {}


def call(name: str, method: str, url: str, body: Any, auth: str = "") -> tuple[int, Any]:
    """One call as the App or with its token, recorded under `name`."""
    asked = urllib.request.Request(url, None if body is None else json.dumps(body).encode(), method=method, headers={
        "Accept": "application/vnd.github+json" if url.startswith(API) else "application/json",
        "Content-Type": "application/json", "User-Agent": "approval-proof", **({"Authorization": auth} if auth else {})})
    try:
        with urllib.request.urlopen(asked, timeout=30) as answer:
            status, text = answer.status, answer.read()
    except urllib.error.HTTPError as e:
        status, text = e.code, e.read()
    try:
        said = json.loads(text) if text else None
    except ValueError:
        said = text.decode(errors="replace")[:500]
    if isinstance(said, dict):
        for key in ("access_token", "refresh_token", "client_secret", "pem", "webhook_secret"):
            record.hide(str(said.get(key) or ""), key)
    kept = said
    if name.startswith("user") and isinstance(said, dict):  # the rest of a person's account isn't needed
        kept = {k: said.get(k) for k in ("login", "id", "type", "message") if k in said}
    if not name.startswith("app:"):
        record.calls.append({"name": name, "method": method, "url": url, "body": body, "status": status, "answer": kept})
    return status, said


class Listener:
    """The address on this computer that GitHub sends the browser back to."""

    def __init__(self) -> None:
        self.page = ""
        self.came: queue.Queue[dict[str, str]] = queue.Queue()
        listener = self

        class Handler(BaseHTTPRequestHandler):
            timeout = 10  # a browser opens connections it says nothing on

            def do_GET(self) -> None:
                url = urllib.parse.urlsplit(self.path)
                if url.path == "/back":
                    listener.came.put(dict(urllib.parse.parse_qsl(url.query)))
                    text = "<p>GitHub has answered. Go back to the terminal."
                elif url.path == "/":
                    text = listener.page
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(f"<!doctype html><title>Approval proof</title>{text}".encode())

            def log_message(self, *_: Any) -> None:
                """Nothing: the address holds the code."""

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.home = f"http://127.0.0.1:{self.server.server_port}"
        self.back = f"{self.home}/back"

    def wait(self, state: str) -> dict[str, str]:
        """What GitHub sends back for `state`; an answer to anything else is dropped."""
        end = time.monotonic() + PATIENCE
        while (left := end - time.monotonic()) > 0:
            try:
                came = self.came.get(timeout=left)
            except queue.Empty:
                break
            if secrets.compare_digest(came.get("state", ""), state):
                return came
        raise Stop("GitHub did not come back within ten minutes")


def show(url: str, what: str) -> None:
    print(f"\n{what}\n  If no browser opens, open this: {url}")
    webbrowser.open(url)


def until(what: str, look: Any, seconds: int = 120) -> Any:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        found = look()
        if found:
            return found
        time.sleep(3)
    raise Stop(f"{what}: not after {seconds} seconds")


# --- What the walk needs


def person() -> dict[str, Any]:
    """Who `gh` is signed in as, once its token may do what this needs."""
    ran = subprocess.run(["gh", "api", "-i", "user"], capture_output=True, text=True, check=False, timeout=60)
    if ran.returncode:
        raise Stop(f"gh is not signed in: {ran.stderr.strip()}")
    head, _, body = ran.stdout.replace("\r\n", "\n").partition("\n\n")
    line = next((x for x in head.splitlines() if x.lower().startswith("x-oauth-scopes:")), "")
    lacks = SCOPES - {s.strip() for s in line.partition(":")[2].split(",")}
    if lacks:
        raise Stop("gh may not do all of this yet. Close every Claude session on this computer first: with "
                   "these rights gh can delete repositories in all your organisations. Then run this, and start "
                   f"again:\n  gh auth refresh -h github.com -s {','.join(sorted(lacks))}\n"
                   f"Take them off again right after the walk:\n  gh auth refresh -h github.com -r {','.join(sorted(lacks))}")
    return json.loads(body)


def teams(name: str) -> dict[str, str]:
    """The team that approves each environment: one with the person in it, one with nobody."""
    return {OURS: f"{name}-squad", OTHERS: f"{name}-others"}


def repository(name: str, me: dict[str, Any]) -> tuple[dict[str, Any], dict[str, int]]:
    """A repository with one workflow and two environments, by name with their ids. Each environment
    is a team's to approve, as a wave's is: GitHub has to look the person up in it."""
    repo = gh("POST", f"/orgs/{ORG}/repos", {"name": name, "auto_init": True, "private": False,
                                             "description": "Made by prove-approvals.py; it deletes this again"})
    reviewers = {}
    for environment, team in teams(name).items():
        reviewers[environment] = gh("POST", f"/orgs/{ORG}/teams", {"name": team, "privacy": "closed"})["id"]
        membership = f"/orgs/{ORG}/teams/{team}/memberships/{me['login']}"
        if environment == OURS:
            gh("PUT", membership, {"role": "member"})
        else:
            gh("DELETE", membership, missing=True)  # GitHub puts who makes a team in it
        gh("PUT", f"/orgs/{ORG}/teams/{team}/repos/{ORG}/{name}", {"permission": "pull"})
    ids = {}
    for environment, team_id in reviewers.items():
        ids[environment] = gh("PUT", f"/repos/{ORG}/{name}/environments/{environment}",
                              {"reviewers": [{"type": "Team", "id": team_id}]})["id"]
    gh("PUT", f"/repos/{ORG}/{name}/contents/.github/workflows/wave.yml",
       {"message": "A run that waits for approval", "content": base64.b64encode(WORKFLOW.encode()).decode()})
    return repo, ids


def waiting(name: str) -> int:
    """A run whose two jobs both wait for a reviewer."""
    def started() -> bool:
        try:
            gh("POST", f"/repos/{ORG}/{name}/actions/workflows/wave.yml/dispatches", {"ref": "main"})
        except Stop:
            return False  # GitHub takes a moment to know a new workflow
        return True

    until("the workflow can be started", started)
    run = until("the run is listed", lambda: gh("GET", f"/repos/{ORG}/{name}/actions/runs")["workflow_runs"])[0]["id"]
    until("both jobs wait", lambda: len(gh("GET", f"/repos/{ORG}/{name}/actions/runs/{run}/pending_deployments")) == 2)
    return run


def app(name: str, listener: Listener) -> dict[str, Any]:
    """The App, made from a manifest, so that nothing has to be filled in by hand."""
    state = secrets.token_urlsafe(32)
    manifest = {"name": name, "url": f"{WEB}/{ORG}", "redirect_url": listener.back, "callback_urls": [listener.back],
                "public": False, "default_permissions": {"deployments": "write"}, "default_events": []}
    listener.page = (f'<form method="post" action="{WEB}/organizations/{ORG}/settings/apps/new?state={state}">'
                     f'<input type="hidden" name="manifest" value="{html.escape(json.dumps(manifest))}">'
                     "<button>Go to GitHub to create the test App</button></form>")
    show(listener.home, "1. Press the button on the page, then GitHub's green button.")
    code = listener.wait(state).get("code", "")
    status, made = call("app: made", "POST", f"{API}/app-manifests/{urllib.parse.quote(code)}/conversions", {})
    if status != 201:
        raise Stop(f"GitHub did not make the App ({status})")
    return {"slug": made["slug"], "id": made["client_id"], "secret": made["client_secret"]}


def installed(made: dict[str, Any], name: str) -> None:
    show(f"{WEB}/apps/{made['slug']}/installations/new",
         f'2. Choose "Only select repositories", then {name}, then Install.')
    found = until("the App is installed", lambda: [
        i for i in gh("GET", f"/orgs/{ORG}/installations?per_page=100")["installations"] if i["app_slug"] == made["slug"]],
        PATIENCE)[0]
    if found["repository_selection"] != "selected":
        raise Stop("the App was installed on every repository: remove it, and start again")
    record.fact(f"the App's permissions: {json.dumps(found['permissions'], sort_keys=True)}")


# --- The round


class Round:
    """The App's side of one person's approval."""

    shown = ""  # what the person said GitHub showed, the last time

    def __init__(self, made: dict[str, Any], repo: dict[str, Any], listener: Listener) -> None:
        self.app, self.repo, self.listener = made, repo, listener
        self.token = ""
        self.standing = False  # a consent was given and its grant is not known to be deleted

    def consent(self, step: str) -> tuple[str, str]:
        """The code and its verifier, once the person has been to GitHub and said what it showed."""
        state, verifier = secrets.token_urlsafe(32), record.hide(secrets.token_urlsafe(48), "verifier")
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        show(f"{WEB}/login/oauth/authorize?" + urllib.parse.urlencode({
            "client_id": self.app["id"], "redirect_uri": self.listener.back, "state": state, "prompt": "select_account",
            "code_challenge": challenge, "code_challenge_method": "S256"}), step)
        self.standing = True  # from here GitHub may hold one, also when it never comes back
        came = self.listener.wait(state)
        if "code" not in came:
            raise Stop(f"GitHub gave no code: {came.get('error_description') or came.get('error') or 'no reason given'}")
        print("What did GitHub show you this time?")
        for key, text in ASKED.items():
            print(f"  {key}. {text}")
        while (answer := input("Number: ").strip()) not in ASKED:
            pass
        self.shown = ASKED[answer]
        return record.hide(came["code"], "code"), verifier

    def exchange(self, code: str, verifier: str) -> None:
        status, said = call("token", "POST", f"{WEB}/login/oauth/access_token", {
            "client_id": self.app["id"], "client_secret": self.app["secret"], "code": code, "code_verifier": verifier,
            "redirect_uri": self.listener.back, "repository_id": str(self.repo["id"])})
        self.token = (said or {}).get("access_token", "") if isinstance(said, dict) else ""
        if not self.token:
            raise Stop(f"no token for the code ({status}): {record.clean(said)}")
        record.fact(f"the token ends after {said.get('expires_in', 'no')} seconds")

    def review(self, name: str, run: int, environment: int) -> tuple[int, Any]:
        return call(name, "POST", f"{API}/repos/{ORG}/{self.repo['name']}/actions/runs/{run}/pending_deployments",
                    {"environment_ids": [environment], "state": "approved", "comment": "Approved in the proof"},
                    f"Bearer {self.token}")

    def user(self, name: str) -> tuple[int, Any]:
        return call(name, "GET", f"{API}/user", None, f"Bearer {self.token}")

    def give_up(self) -> int:
        """The grant deleted, and with it every token."""
        basic = base64.b64encode(f"{self.app['id']}:{self.app['secret']}".encode()).decode()
        status, _ = call("grant deleted", "DELETE", f"{API}/applications/{self.app['id']}/grant",
                         {"access_token": self.token}, f"Basic {basic}")
        if status == 204:
            self.standing = False
            ended, _ = self.user("user, after")
            self.token = ""
            record.fact(f"grant deleted; its token then gets {ended}")
        return status


def walk(round_: Round, run: int, ids: dict[str, int], me: dict[str, Any]) -> None:
    name = round_.repo["name"]
    code, verifier = round_.consent("3. First round: this one approves. Look at what GitHub shows.")
    record.fact(f"first round, GitHub showed: {round_.shown}")
    round_.exchange(code, verifier)
    _, who = round_.user("user")
    record.fact(f"the token is {who.get('login')}'s ({who.get('type')}); gh is {me['login']}'s")
    status, said = round_.review("review", run, ids[OURS])
    record.fact(f"FACTS 2 and 4, the review with Deployments write, narrowed to one repository: {status}"
                + ("" if status == 200 else f" {record.clean(said)}"))
    listed = gh("GET", f"/repos/{ORG}/{name}/actions/runs/{run}/approvals")
    record.calls.append({"name": "approvals", "method": "GET", "status": 200, "answer": [
        {"state": a["state"], "comment": a["comment"], "user": {k: a["user"][k] for k in ("login", "id", "type")},
         "environments": [{k: e[k] for k in ("id", "name")} for e in a["environments"]]} for a in listed]})
    record.fact("FACT 1, GitHub's record names: "
                + (", ".join(f"{a['user']['login']} ({a['user']['type']})" for a in listed) or "nobody"))
    if round_.give_up() != 204:
        raise Stop("GitHub did not delete the grant")

    round_.consent("4. Second round, after the grant was deleted. This code is left unused on purpose.")
    record.fact(f"FACT 3, after the grant was deleted, GitHub showed: {round_.shown}")

    code, verifier = round_.consent("5. Third round, after a consent whose code was never used.")
    record.fact(f"FACT 5, after an unused code, GitHub showed: {round_.shown}")
    round_.exchange(code, verifier)

    code, verifier = round_.consent("6. Last round, while the grant still stands.")
    record.fact(f"FACT 6, with a grant standing, GitHub showed: {round_.shown}")
    round_.exchange(code, verifier)
    status, said = round_.review("review, not a reviewer", run, ids[OTHERS])
    record.fact(f"FACT 7, the review by someone who is no reviewer (but owns the organisation): {status} {record.clean(said)}")


def tidy(name: str, round_: Round | None, asked: bool, made: dict[str, Any] | None) -> None:
    """Everything this run made taken away, each thing whatever became of the others; what is left is said."""
    left = []
    if round_ and round_.standing:
        try:
            if round_.token:
                round_.give_up()
        except (Exception, KeyboardInterrupt) as e:  # noqa: BLE001 - what is left is said, and the rest goes on
            print(f"  the grant could not be deleted: {record.clean(str(e))}")
        if round_.standing:
            left.append(f"Your authorisation of the test App may still stand. Deleting the App ends it; or revoke it at "
                        f"{WEB}/settings/apps/authorizations")
    for path in (f"/repos/{ORG}/{name}", *(f"/orgs/{ORG}/teams/{team}" for team in teams(name).values())):
        try:
            gh("DELETE", path, missing=True)
        except (Exception, KeyboardInterrupt) as e:  # noqa: BLE001
            left.append(f"{WEB}{path.removeprefix('/repos')} was not deleted: {e}")
    apps = f"{WEB}/organizations/{ORG}/settings/apps"
    for line in left:
        print(f"LEFT BEHIND: {line}")
    if made:
        show(f"{apps}/{made['slug']}/advanced", f'Last: delete the App {name}, with "Delete GitHub App" on this page.')
    elif asked:
        show(apps, f"Last: if an App named {name} is listed on this page, open it and delete it under Advanced.")


def main() -> int:
    if os.environ.get("CLAUDECODE") or not sys.stdin.isatty():
        print("This approves a deployment as you: run it yourself, in your own terminal.")
        return 2
    name = f"approval-proof-{secrets.token_hex(3)}"  # new each time, so only what this run made is deleted
    made, round_, failed = None, None, ""
    started = asked = False
    try:
        me = person()
        print(f"Making {ORG}/{name}, with a run that waits for approval. This takes about a minute.")
        started = True
        repo, ids = repository(name, me)
        run = waiting(name)
        listener = Listener()
        asked = True
        made = app(name, listener)
        installed(made, name)
        round_ = Round(made, repo, listener)
        walk(round_, run, ids, me)
    except (Exception, KeyboardInterrupt) as e:  # noqa: BLE001 - whatever stops it, it tidies up and says what it learnt
        failed = record.clean(str(e) if isinstance(e, Stop) else f"{type(e).__name__}: {e}")
        print(f"\nStopped: {failed}")
    if started:
        tidy(name, round_, asked, made)
    if record.facts:
        print("\nWhat GitHub did (paste this into the thread):\n")
        for fact in record.facts:
            print(f"- {record.clean(fact)}")
        out = pathlib.Path.home() / f"{name}.json"
        out.write_text(json.dumps(record.clean({"facts": record.facts, "stopped": failed, "calls": record.calls}),
                                  indent=2) + "\n", encoding="utf-8")
        print(f"\nThe answers, without tokens or secrets: {out}")
    if started:
        print("\nNow take off gh the rights you added for this (leave out what it had before):\n"
              "  gh auth refresh -h github.com -r admin:org,delete_repo,workflow")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
