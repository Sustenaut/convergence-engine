"""A release wave approved in the console, by a person as themselves.

GitHub holds a wave's approve job until a member of the release squad approves it. The person can
do that here too, through a GitHub App that acts for them for one approval ("Sustenaut console
approvals"; Deployments write on the controlplane alone):

1. They press Approve on the wave (operations.py offers it, catalogue.py takes the press). `begin`
   keeps a round, bound to them, the wave's SHA-256, its run and its environment, and answers
   GitHub's address, where GitHub asks them to authorise the App. It asks each time.
2. GitHub sends their browser back to the console, whose page posts what GitHub said:
   POST /console/releases/approval {"code", "state"}. `finish` takes the round, once, and trades the
   code for the person's token. With it GitHub is asked who they are and given their approval.
3. The person's grant is deleted, with every token of it, whatever came before.

A whole wave (whole_waves.py) is approved the same way, by the press that starts it. Its run is only
then starting, so whether GitHub waits for an approval is asked when the person is back, for up to
WAITS seconds; an approval that was not given then has its own button on the wave.

Then nothing is different from an approval on GitHub's own page: the run goes on, and waves.py reads
the approver from GitHub. This never tells it who approved.

The token is a variable of one request. It, the code, the round's verifier and the App's secret are
in no row, log line, answer or error. A round is in memory alone: after a restart the person presses
again. One that ran out or was pressed anew keeps its verifier for an hour, only so that a code that
comes late is still traded and its grant deleted: a grant left standing would be one nobody ended.

A person's rounds are finished one after the other, and what came of an older press answers that
press alone: it never stands in for the outcome of a newer one.

GET /console/releases/approval gives a person the outcome of their latest press, so an answer that
was lost on its way is still seen. GitHub's own record says whether they approved: it is read again after the
review, also when the review's answer never came.

Nothing is offered while the App's id or secret is missing, or while the squad has more than one
member: two people could then finish each other's rounds, and nothing here knows a person's login
(pubdeploy#146). Approving on GitHub is always the way round.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import quote, urlencode

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse

from .approvals import JournalRefused
from .callers import Refused as Unread
from .freezes import Refused
from .waves import ENVIRONMENT, SQUAD, Wave
from .whole_waves import Whole
from .workflows import API, PLUGIN, minted

HEAD = "convergence.wave-approvals"
SCHEMA = "convergence-wave-approval/1"
FORMAT = "wave-approval/1"
PATH = "/console/releases/approval"
GITHUB = "https://github.com"
GRANTS = f"{GITHUB}/settings/apps/authorizations"
OPEN_SECONDS = 300.0  # from the press to GitHub's return
START_SECONDS = 1800.0  # an approved wave whose approve job has not run for so long may be stuck
KEPT_SECONDS = 3600.0  # a round that ran out, for a code that still comes
SQUAD_SECONDS = 300.0  # how long the squad's members are taken as read
WAITS = 60.0  # from a person's return to GitHub waiting for the approval of a run that just started
LOOKS = 2.0  # between two looks at that
COMMENT = "Approved in the console"
CODE = 200  # the most characters of a code or a state
# GitHub's names for why it gives no token, and what each says to the person. Any other word of its
# answer is dropped: it could hold what was sent.
NO_TOKEN = {
    "incorrect_client_credentials": "GitHub did not accept the App's client secret, so the engine holds a wrong one.",
    "redirect_uri_mismatch": "The console's address is not the callback address in the App's settings.",
    "bad_verification_code": "GitHub said that its code was wrong or had run out.",
    "unverified_user_email": "Your primary email address at GitHub is not verified.",
}


@dataclass(frozen=True)
class Round:
    """One press: what GitHub's return is held against."""
    by: str
    wave: str
    sha256: str
    repository: str
    repository_id: str
    run: str  # "" while the engine doesn't know it yet
    url: str
    environment: int  # 0 while GitHub is not known to wait
    at: float
    turn: int  # presses in their order: a later one has more
    verifier: str = field(repr=False)


@dataclass
class Outcome:
    """How a round went, as the console shows it. `round` is the state GitHub sent back, which is
    used up by then: by it the page knows whether this is what came of its own code."""
    round: str
    turn: int
    wave: str
    url: str
    at: float
    state: str = "approving"  # approving, approved, refused, unknown
    said: str = ""
    login: str = ""
    standing: bool = True  # the person's grant may still stand: until its deletion was answered
    record: list[dict[str, str]] = field(default_factory=list)  # GitHub's own, of the wave's environment
    over: bool = False  # nothing of it is still to be done, the grant's deletion included

    def shown(self) -> dict[str, Any]:
        """As it ended. Until then it is under way, whatever is known already: a page that looks amid it
        looks again, and is never told of a grant that stands while it is being deleted."""
        shown = {"round": self.round, "wave": self.wave, "url": self.url, "at": self.at}
        if not self.over:
            return {**shown, "state": "approving", "said": "", "login": "", "standing": False, "record": []}
        return {**shown, "state": self.state, "said": self.said, "login": self.login, "standing": self.standing,
                "record": self.record}


class Consents:
    def __init__(self, waves: Any, ledger: Any, client_id: str, secret: Callable[[], str], console: str,
                 clock: Callable[[], float] = time.time, log: Callable[[str], None] = print,
                 wholes: Any = None, sleep: Callable[[float], None] = time.sleep):
        self.waves, self.ledger, self.client_id, self.secret = waves, ledger, client_id, secret
        self.back = f"{console}/releases/return"
        self.clock, self.log, self.wholes, self.sleep = clock, log, wholes, sleep
        self.rounds: dict[str, Round] = {}  # by state
        self.current: dict[str, str] = {}  # each person's own state, that of their last press
        self.outcomes: dict[str, Outcome] = {}  # each person's, of their latest press that came back
        self.finishing: dict[str, tuple[str, float]] = {}  # by state: the wave whose code is with the engine now, for busy.py
        self._turns: dict[str, threading.Lock] = {}  # each person's rounds are finished one at a time
        self._presses = 0
        self._squad: tuple[int, float] = (0, 0.0)
        self._lock = threading.Lock()

    def start(self) -> None:
        """Where the journal ends, so the first row after a restart follows it."""
        self.ledger.load()

    # --- What GitHub is asked

    def _ask(self, method: str, url: str, authorization: str, body: Any = None, operation: str = "read") -> tuple[int, Any]:
        """GitHub's status and JSON; status 0 when it did not answer, no JSON when it can't be read.
        An error's own words are dropped: they could hold what was sent."""
        from integrations.calls import Request as Call, Unavailable
        headers = {"Accept": "application/vnd.github+json" if url.startswith(API) else "application/json",
                   "Content-Type": "application/json", **({"Authorization": authorization} if authorization else {})}
        try:
            response = self.waves.github.caller.call(PLUGIN, operation, Call(
                method, url, headers, None if body is None else json.dumps(body).encode()))
        except Unavailable as e:  # also a 429 or 5xx, which is an answer
            return int(e.response.status or 0) if e.response is not None else 0, None
        except Exception:  # noqa: BLE001 - no answer
            return 0, None
        try:
            return int(response.status), response.json() if response.body.strip() else None
        except ValueError:
            return int(response.status), None

    def _wave(self, id_: str) -> Wave | Whole | None:
        return self.waves.waves.get(id_) or (self.wholes.wholes.get(id_) if self.wholes is not None else None)

    def _run(self, repository: str, run: str, rest: str) -> Any:
        """The wave's run on GitHub, read by the engine itself."""
        return self.waves.github.get(f"/repos/{repository}/actions/runs/{quote(run)}/{rest}",
                                     minted(self.waves.actions_token, repository.split("/", 1)[1]))

    def _waiting(self, wave: Wave | Whole) -> int:
        """The environment whose approval GitHub waits for in the wave's run, or 0."""
        waiting = self._run(wave.repository, wave.run_id, "pending_deployments") or [] if wave.run_id else []
        return next((int(e["environment"]["id"]) for e in waiting if e["environment"]["name"] == ENVIRONMENT), 0)

    def _alone(self, wave: Wave | Whole, now: bool = False) -> bool:
        """Whether the release squad has one member, as last read, or as it is `now`."""
        with self._lock:
            count, until = self._squad
            if now or self.clock() >= until:
                owner = wave.repository.split("/", 1)[0]
                try:
                    count = len(self.waves.github.get(f"/orgs/{quote(owner)}/teams/{SQUAD}/members?per_page=2",
                                                      minted(self.waves.members_token)) or [])
                except Unread:
                    count = 0
                self._squad = (count, self.clock() + SQUAD_SECONDS)
            return count == 1

    # --- The press

    def taken(self, wave: Wave | Whole) -> str:
        """How a wave stands that was approved here and GitHub took it, or "". The wave itself says so only
        once its approve job runs, which can take minutes."""
        with self._lock:
            found = next((o for o in self.outcomes.values() if o.wave == wave.id and o.state == "approved"), None)
        if found is None:
            return ""
        late = self.clock() - found.at > START_SECONDS
        return f"Approved by {found.login}: " + (
            "GitHub has not started the release yet, its run may say why" if late else "GitHub is starting the release")

    def offer(self, wave: Wave | Whole) -> list[dict[str, Any]]:
        """What a person may do with a wave that waits: approve it here, once they have said so. Nothing
        while an approval of it is with the engine."""
        with self._lock:
            finishing = any(id_ == wave.id for id_, _ in self.finishing.values())
        if finishing or not self._alone(wave):
            return []
        packages = [f"{r.package} {r.version}" for r in wave.rows if r.state == "planned"] if isinstance(wave, Wave) \
            else [r.package for r in wave.rows]
        return [{"do": "approve", "title": "Approve this wave", "send": {"sha256": wave.sha256}, "question": {
            "title": f"Release {_and(packages)}, signed with your key?", "confirm": "Continue to GitHub", "type": "",
            "lines": ["GitHub asks you to authorise Sustenaut console approvals, and brings you back here.",
                      "It is asked for this one approval, and given up right after."]}}]

    def begin(self, id_: str, sha256: Any, by: str) -> str:
        """The address where GitHub asks the person: the start of their round."""
        wave = self._wave(id_)
        if wave is None or not wave.awaits:
            raise Refused("This wave waits for no approval")
        if sha256 != wave.sha256:
            raise Refused("The wave is not the one you were shown. Look at it again.")
        try:
            environment = 0 if isinstance(wave, Whole) else self._waiting(wave)
            repository_id = str(self.waves.github.get(f"/repos/{wave.repository}")["id"]) if isinstance(wave, Whole) \
                else wave.requester.repository_id
        except (Unread, TypeError, KeyError):
            raise Refused("GitHub could not be read: nothing was started") from None
        if not environment and isinstance(wave, Wave):
            raise Refused("GitHub is not waiting for an approval of this wave now. Try again in a minute.")
        state, verifier, now = secrets.token_urlsafe(32), secrets.token_urlsafe(48), self.clock()
        with self._lock:
            self.rounds = {s: r for s, r in self.rounds.items() if now - r.at < KEPT_SECONDS}
            self._presses += 1
            self.rounds[state] = Round(by, id_, wave.sha256, wave.repository, repository_id, wave.run_id,
                                       wave.run_url, environment, now, self._presses, verifier)
            self.current[by] = state
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        return f"{GITHUB}/login/oauth/authorize?" + urlencode({
            "client_id": self.client_id, "redirect_uri": self.back, "state": state, "prompt": "select_account",
            "code_challenge": challenge, "code_challenge_method": "S256"})

    # --- The return

    def finish(self, code: Any, state: Any, by: str) -> Outcome:
        """What came of the person's round, now that GitHub sent them back with `code`."""
        if not all(isinstance(v, str) and 0 < len(v) <= CODE for v in (code, state)):
            raise Refused("GitHub's answer is not complete")
        with self._lock:
            round_ = self.rounds.get(state)
            if round_ is None or round_.by != by:  # another person's stays theirs
                raise Refused("There is no approval of yours that waits for this answer. It may be finished already, "
                              f"or the engine started again. If GitHub just asked you, end the authorisation at {GRANTS}.")
            del self.rounds[state]
            self.finishing[state] = (round_.wave, self.clock())
            turn = self._turns.setdefault(by, threading.Lock())
        # The deletion ends every token of the person's grant, so it never comes amid another round.
        try:
            with turn:
                return self._in_turn(round_, code, state)
        finally:
            with self._lock:
                del self.finishing[state]

    def _in_turn(self, round_: Round, code: str, state: str) -> Outcome:
        with self._lock:
            late = "A newer press of yours took the place of this one." if self.current.get(round_.by) != state else \
                "More than five minutes passed since you pressed Approve." \
                if self.clock() - round_.at > OPEN_SECONDS else ""
            outcome = Outcome(state, round_.turn, round_.wave, round_.url, self.clock())
            newer = self.outcomes.get(round_.by)
            if newer is None or newer.turn < round_.turn:
                newer = self.outcomes[round_.by] = outcome
        try:
            self._finish(round_, code, late, outcome)
        finally:
            if outcome.state == "approving":  # a fault here, not GitHub's word
                outcome.state, outcome.said = "unknown", "Something went wrong here. Look at the run on GitHub."
            newer.standing = outcome.standing  # one grant, whichever press it came from
            outcome.over = True
        self.log(f"convergence: wave {round_.wave}: approval in the console: {outcome.state}, run {outcome.url.rpartition('/')[2]}")
        return outcome

    def _finish(self, round_: Round, code: str, late: str, outcome: Outcome) -> None:
        secret = self.secret()
        status, traded = self._ask("POST", f"{GITHUB}/login/oauth/access_token", "", {
            "client_id": self.client_id, "client_secret": secret, "code": code, "code_verifier": round_.verifier,
            "redirect_uri": self.back, "repository_id": round_.repository_id}, "dispatch")
        token = traded.get("access_token") if isinstance(traded, dict) else None
        if not isinstance(token, str) or not token:
            outcome.state = "refused"
            named = str(traded.get("error")) if isinstance(traded, dict) else ""
            why = NO_TOKEN.get(named, "GitHub did not answer." if status == 0 else
                               f"GitHub gave no token for its code ({status}), for a reason that is not known here.")
            outcome.said = f"{why} Nothing was approved."
            self.log(f"convergence: wave {round_.wave}: no token for the code: {named if named in NO_TOKEN else status}")
            return
        try:
            self._approve(round_, token, late, outcome)
        except (Refused, Unread, JournalRefused) as e:
            outcome.state = "refused"
            outcome.said = f"{e if isinstance(e, Refused) else 'GitHub or the journal could not be used.'} This press approved nothing."
        finally:
            basic = base64.b64encode(f"{self.client_id}:{secret}".encode()).decode()
            status, _ = self._ask("DELETE", f"{API}/applications/{quote(self.client_id)}/grant", f"Basic {basic}",
                                  {"access_token": token}, "dispatch")
            outcome.standing = status != 204

    def _approve(self, round_: Round, token: str, late: str, outcome: Outcome) -> None:
        """The person's approval given to GitHub, when all that was true at the press still is."""
        if late:
            raise Refused(late)
        wave = self._wave(round_.wave)
        if wave is None or not wave.awaits or wave.sha256 != round_.sha256:
            raise Refused("The wave changed since you pressed Approve.")
        _, who = self._ask("GET", f"{API}/user", f"Bearer {token}")
        login = str(who.get("login") or "") if isinstance(who, dict) else ""
        if not login:
            raise Refused("GitHub did not say who you are.")
        outcome.login = login
        if not self.waves.in_squad(wave.repository, login):
            raise Refused(f"{login} is not in {SQUAD}, whose members approve waves.")
        if strangers := self.waves.not_enrolled(wave, login):
            raise Refused(f"{_and(strangers)} would be left out: no key of {login} is in its release.json.")
        if not self._alone(wave, now=True):
            raise Refused(f"{SQUAD} has more than one member now, or could not be read. Approve on GitHub.")
        if not round_.environment:
            round_ = self._waits(round_, wave)
            outcome.url = round_.url
        self._journal(round_, outcome)  # before the review: what was asked in their name is never unsaid
        status, _ = self._ask("POST", f"{API}/repos/{round_.repository}/actions/runs/{quote(round_.run)}/pending_deployments",
                              f"Bearer {token}", {"environment_ids": [round_.environment], "state": "approved",
                                                  "comment": COMMENT}, "dispatch")
        self._read_back(round_, status, outcome)
        try:
            self._journal(round_, outcome)
        except JournalRefused:  # the row before it stands, and GitHub's record says the rest
            self.log(f"convergence: wave {round_.wave}: its approval's outcome is not in the journal")

    def _waits(self, round_: Round, wave: Wave | Whole) -> Round:
        """The round, once GitHub waits for the approval of the run it is about, which has just started."""
        until = self.clock() + WAITS
        while True:
            if environment := self._waiting(wave):
                return replace(round_, run=wave.run_id, url=wave.run_url, environment=environment)
            if self.clock() >= until or not wave.awaits:
                raise Refused("GitHub is not waiting for an approval of this wave yet. Press Approve on it in a minute.")
            self.sleep(LOOKS)

    def _read_back(self, round_: Round, status: int, outcome: Outcome) -> None:
        """GitHub's own record of the run, which says whether the approval is there."""
        try:
            entries = [e for e in self._run(round_.repository, round_.run, "approvals") or []
                       if any(env.get("name") == ENVIRONMENT for env in e.get("environments") or [])]
        except Unread:
            outcome.state = "approved" if status == 200 else "unknown"
            outcome.said = "GitHub's record could not be read. Look at the run on GitHub."
            return
        outcome.record = [{"login": str((e.get("user") or {}).get("login") or ""), "state": str(e.get("state") or ""),
                           "comment": str(e.get("comment") or "")} for e in entries]
        if any(r["login"] == outcome.login and r["state"] == "approved" for r in outcome.record):
            outcome.state = "approved"
        elif status == 200:  # it was taken, and its record is late
            outcome.state, outcome.said = "approved", "GitHub took the approval and does not list it yet."
        elif status == 0 or status >= 500:  # it may have been taken all the same
            outcome.state, outcome.said = "unknown", "GitHub did not answer. Look at the run on GitHub."
        else:
            outcome.state, outcome.said = "refused", f"GitHub did not take the approval ({status}). Nothing was approved."

    def _journal(self, round_: Round, outcome: Outcome) -> None:
        """The pair of address and login with what was done in that name."""
        self.ledger.append({"schema": SCHEMA, "at": self.clock(), "wave": round_.wave, "sha256": round_.sha256,
                            "run": round_.url, "by": round_.by, "login": outcome.login, "state": outcome.state})


def _and(names: list[str]) -> str:
    return " and ".join(filter(None, [", ".join(names[:-1]), names[-1]]))


def add(app: FastAPI, consents: Consents | None, address: Callable[[Request], str], body: Callable[..., Any],
        headers: dict[str, str]) -> None:
    """The return's two paths. page.py's gate has checked who asks."""

    def answer(outcome: Outcome | None) -> JSONResponse:
        return JSONResponse({"format": FORMAT, "last": outcome.shown() if outcome else None}, headers=headers)

    @app.get(PATH)
    def last(request: Request) -> JSONResponse:
        return answer(consents.outcomes.get(address(request)) if consents is not None else None)

    @app.post(PATH)
    def returned(request: Request, said: dict[str, Any] = Depends(body)) -> JSONResponse:
        if consents is None:
            return JSONResponse({"refused": "This engine takes no approvals"}, status_code=409, headers=headers)
        by = address(request)
        try:
            outcome = consents.finish(said.get("code"), said.get("state"), by)
        except Refused as e:
            return JSONResponse({"refused": str(e)}, status_code=409, headers=headers)
        return answer(outcome)
