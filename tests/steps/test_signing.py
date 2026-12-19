"""A release's cut Job has its objects signed with the approver's KMS key (signing.py): a
stand-in KMS holds a real ML-DSA-87 key (Python's cryptography), and each signature is
checked with it over publet's signed message, not with the engine's own code."""

from __future__ import annotations

import base64
import hashlib
import json

from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA87PrivateKey
from integrations.calls import Refused as KmsSaidNo, Unavailable
from integrations.clients.google_kms import KeyNotFound
from pytest_bdd import given, parsers, scenarios, then, when

from convergence import cbor
from convergence.callers import Refused
from convergence.releases import Release
from convergence.signing import Signing, cid_of, mu_of, signed_message

from . import test_releases
from .test_releases import PLAN, REPO, ReleaseWorld
from .world import answered

# The release world's steps, shared: pytest-bdd keeps each step as a fixture of its module.
globals().update({name: value for name, value in vars(test_releases).items() if name.startswith("pytestbdd_")})

scenarios("signing.feature")

KEYS = "projects/sustenaut/locations/europe-north1/keyRings/release-keys/cryptoKeys"


class FakeKms:
    """KMS as google_kms.ReleaseSigner answers: real ML-DSA-87 keys, signing mu."""

    def __init__(self) -> None:
        self.keys: dict[str, MLDSA87PrivateKey] = {}
        self.signed: list[bytes] = []
        self.fails = ""

    def key_version(self, package: str, login: str) -> str:
        return f"{KEYS}/release-{package}-{login.lower()}/cryptoKeyVersions/1"

    def _key(self, package: str, login: str) -> MLDSA87PrivateKey:
        if self.fails == "has no key for the approver" or f"release-{package}-{login.lower()}" not in self.keys:
            raise KeyNotFound("no such key", 404, "NOT_FOUND")
        if self.fails == "does not answer":
            raise Unavailable("google.kms", "sign", "timed out")
        return self.keys[f"release-{package}-{login.lower()}"]

    def public_key(self, package: str, login: str) -> bytes:
        public = self._key(package, login).public_key().public_bytes_raw()
        return public[:32] if self.fails == "gives a public key of the wrong size" else public

    def sign_mu(self, package: str, login: str, mu: bytes) -> bytes:
        if self.fails == "refuses to sign":
            raise KmsSaidNo("google.kms", "sign", "PERMISSION_DENIED")
        signature = self._key(package, login).sign_mu(mu)
        self.signed.append(mu)
        return signature


# --- A little CBOR, as publet writes objects ---------------------------------

def _head(major: int, n: int) -> bytes:
    if n < 24:
        return bytes([major << 5 | n])
    for info, size in ((24, 1), (25, 2), (26, 4), (27, 8)):
        if n < 1 << (8 * size):
            return bytes([major << 5 | info]) + n.to_bytes(size, "big")
    raise ValueError(n)


def enc(value) -> bytes:
    if isinstance(value, str):
        raw = value.encode()
        return _head(3, len(raw)) + raw
    if isinstance(value, int):
        return _head(0, value)
    if isinstance(value, list):
        return _head(4, len(value)) + b"".join(enc(v) for v in value)
    return _head(5, len(value)) + b"".join(enc(k) + enc(v) for k, v in sorted(value.items()))


def claim(content: str = "pubrel 0.9.4 is released.") -> bytes:
    return enc({"pub": "1", "type": "claim.prose", "author": "pub:sha2-384:x", "created": "2026-12-16T00:00:00Z",
                "body": {"class": "archival", "content": content}})


def security_claim(rows: dict[str, str]) -> bytes:
    data = {"columns": [{"name": n} for n in ("kind", "name", "command", "tool", "result")],
            "rows": [["check", "audit", "cargo audit", "cargo-audit 0.22", "ok"],
                     *(["approval", name, "", "", value] for name, value in rows.items())]}
    return enc({"pub": "1", "type": "claim.prose", "author": "pub:sha2-384:x", "created": "2026-12-16T00:00:00Z",
                "body": {"class": "archival", "content": "pubrel 0.9.4 passed these checks.", "data": data}})


class SignWorld:
    def __init__(self, rel: ReleaseWorld) -> None:
        self.rel, self.kms = rel, FakeKms()
        self.signing = Signing(self.kms, rel.releases.note)
        self.token, self.refused = "", None
        self.serve(rel.releases, self.signing)

    def serve(self, releases, signing) -> None:
        from fastapi.testclient import TestClient

        from convergence.journals import Journals
        from convergence.page import create_app

        from .world import SITE
        b = self.rel.base
        self.rel.client = TestClient(create_app(b.engine, Journals(b.storage), b.approvals, b.callers, site=SITE,
                                                key=b"k" * 32, clock=lambda: b.now, releases=releases,
                                                signing=signing))

    @property
    def release(self) -> Release:
        return self.rel.releases.get(self.rel.last_id)

    def private(self) -> MLDSA87PrivateKey:
        return self.kms.keys["release-pubrel-schryer"]

    def approval(self, **changed) -> dict[str, str]:
        return {"approved_by": "Schryer", "approval": f"https://github.com/{REPO}/actions/runs/4321",
                "approved_plan": PLAN, "approved_sha": "f" * 40, "cut_sha": "e" * 40, **changed}

    def request(self, target: bytes, purpose: str = "authored") -> dict:
        public = self.private().public_key().public_bytes_raw()
        return {"version": 1, "message_id": cid_of(target), "purpose": purpose,
                "key_ref": self.kms.key_version("pubrel", "Schryer"), "algorithm": "mldsa87",
                "public_key": public.hex(), "mu": mu_of(public, signed_message(purpose, target)).hex(),
                "target": base64.b64encode(target).decode()}

    def post(self, body, token: str | None = None, raw: bytes | None = None):
        headers = {"Content-Type": "application/json"}
        token = self.token if token is None else token
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return answered(self.rel.base.ctx, self.rel.client.post(
            f"/releases/{self.rel.last_id}/sign", content=raw if raw is not None else json.dumps(body),
            headers=headers))


@given('KMS holds the ML-DSA-87 key "release-pubrel-schryer"', target_fixture="sw")
def kms_holds(rel: ReleaseWorld) -> SignWorld:
    world = SignWorld(rel)
    world.kms.keys["release-pubrel-schryer"] = MLDSA87PrivateKey.generate()
    return world


@given("the engine began cutting the release")
def began(sw: SignWorld) -> None:
    sw.token = sw.rel.releases.begin_cut(sw.release)


@when("the cut Job reads the release's key")
def reads_key(sw: SignWorld) -> None:
    answered(sw.rel.base.ctx, sw.rel.client.get(f"/releases/{sw.rel.last_id}/key",
                                                headers={"Authorization": f"Bearer {sw.token}"}))


@then("the key is the approver's version 1, with the public key KMS holds")
def key_is(sw: SignWorld) -> None:
    found = json.loads(sw.rel.base.ctx.answer.body)
    assert found == {"key_ref": f"{KEYS}/release-pubrel-schryer/cryptoKeyVersions/1",
                     "public_key": sw.private().public_key().public_bytes_raw().hex()}


@when("the cut Job asks for a signature of a claim")
def asks_claim(sw: SignWorld) -> None:
    sw.post(sw.request(claim()))


@when("the cut Job asks for a signature of a claim, named by its sha2-256 identifier")
def asks_claim_sha256(sw: SignWorld) -> None:
    body = sw.request(claim())
    body["message_id"] = cid_of(claim(), "sha2-256")
    sw.post(body)


@when("the cut Job asks for a signature of bytes that are not CBOR")
def asks_bytes(sw: SignWorld) -> None:
    sw.post(sw.request(b"\xff not cbor"))


@when("the engine reads the request pub 0.6.0 prepared in tests/vectors/pub-sign-request.json")
def reads_vector(sw: SignWorld) -> None:
    from pathlib import Path
    sw.vector = json.loads((Path(__file__).parent.parent / "vectors" / "pub-sign-request.json").read_text())


@then("the target's sha2-384 identifier is the request's message_id")
def vector_cid(sw: SignWorld) -> None:
    assert cid_of(base64.b64decode(sw.vector["target"])) == sw.vector["message_id"]


@then(parsers.parse('the mu of the target\'s "{purpose}" signing message is the request\'s mu'))
def vector_mu(sw: SignWorld, purpose: str) -> None:
    target = base64.b64decode(sw.vector["target"])
    assert mu_of(bytes.fromhex(sw.vector["public_key"]), signed_message(purpose, target)).hex() == sw.vector["mu"]


@given("the release journal refuses its next event but one")
def refuses_second(sw: SignWorld) -> None:
    taken = sw.signing.journal
    calls = []

    def journal(release, change) -> None:
        calls.append(change)
        if len(calls) == 2:
            raise Refused(503, "journal-refused")
        taken(release, change)
    sw.signing.journal = journal


@when(parsers.parse('the cut Job asks for a signature of a security claim recording this approval, cut at "e" * 40'))
def asks_security(sw: SignWorld) -> None:
    sw.post(sw.request(security_claim(sw.approval())))


def _changed(sw: SignWorld, changed: str) -> dict:
    other = MLDSA87PrivateKey.generate().public_key().public_bytes_raw()
    body = sw.request(claim())
    if changed == 'the purpose "endorse"':
        return sw.request(claim(), purpose="endorse")
    if changed == "another person's key":
        body["key_ref"] = sw.kms.key_version("pubrel", "someone")
    elif changed == "a public key KMS does not hold for it":
        body["public_key"] = other.hex()
        body["mu"] = mu_of(other, signed_message("authored", claim())).hex()
    elif changed == "a mu over other bytes":
        body["mu"] = mu_of(bytes.fromhex(body["public_key"]), signed_message("authored", b"other")).hex()
    elif changed == "the identifier of other bytes":
        body["message_id"] = cid_of(b"other")
    elif changed == "a field pubsign does not know":
        body["context"] = ""
    elif changed == "version 2":
        body["version"] = 2
    elif changed == 'the algorithm "ed25519"':
        body["algorithm"] = "ed25519"
    elif changed == "a mu that is not hexadecimal":
        body["mu"] = "zz" * 64
    elif changed == "a public key of 32 bytes":
        body["public_key"] = "00" * 32
    elif changed == "a target that is not base64":
        body["target"] = "not base64!"
    elif changed == "an empty target":
        body["target"] = ""
    elif changed == "a target of over 1 MiB":
        body["target"] = "A" * ((1 << 20) * 4 // 3 + 8)
    elif changed == "a security claim recording another approver":
        body = sw.request(security_claim(sw.approval(approved_by="someone")))
    elif changed == "a security claim recording another plan":
        body = sw.request(security_claim(sw.approval(approved_plan="0" * 64)))
    elif changed == "a security claim recording no approval":
        body = sw.request(security_claim({}))
    else:
        assert changed == "a security claim recording no approver", changed
        rows = sw.approval()
        del rows["approved_by"]
        body = sw.request(security_claim(rows))
    return body


@when(parsers.parse("the cut Job asks for a signature of a claim, with {changed}"))
def asks_changed(sw: SignWorld, changed: str) -> None:
    sw.post(_changed(sw, changed))


@then("the signature verifies over the claim with the approver's public key")
def verifies(sw: SignWorld) -> None:
    signature = bytes.fromhex(json.loads(sw.rel.base.ctx.answer.body)["signature"])
    sw.private().public_key().verify(signature, signed_message("authored", claim()))


@then("the release journal's last event is signing the claim")
def journal_signing(sw: SignWorld) -> None:
    last = sw.rel.events()[-1]
    assert last["changes"][-1]["signing"] == {"message_id": cid_of(claim()),
                                              "target_sha384": hashlib.sha384(claim()).hexdigest()}
    assert last["state"] == "cutting" and last["signatures"] == [last["changes"][-1]["signing"]]


@then(parsers.parse("KMS signed {count:d} mu"))
def kms_signed(sw: SignWorld, count: int) -> None:
    assert len(sw.kms.signed) == count


@then(parsers.parse('the release journal\'s last event refused a signature: "{reason}"'))
def journal_refused(sw: SignWorld, reason: str) -> None:
    assert sw.rel.events()[-1]["changes"][-1]["refused-signature"] == reason


@then(parsers.parse('the release\'s cut commit is "e" * 40'))
def cut_commit(sw: SignWorld) -> None:
    assert sw.release.cut_sha == "e" * 40 and sw.rel.events()[-1]["cut_sha"] == "e" * 40


@given(parsers.parse("the cut Job has had {count:d} objects signed"))
def had_signed(sw: SignWorld, count: int) -> None:
    sw.release.signatures.extend({"message_id": f"m{n}"} for n in range(count))


@when(parsers.parse("{who} asks the engine to sign a claim"))
def who_asks(sw: SignWorld, who: str) -> None:
    if who == "the cut Job of a release that ended":
        sw.release.state = "failed"
        sw.post(sw.request(claim()))
    elif who == "a caller with another token":
        sw.post(sw.request(claim()), token="another")
    else:
        assert who == "a caller with no token", who
        sw.post(sw.request(claim()), token="")


@given("the release has ended")
def ended(sw: SignWorld) -> None:
    sw.release.state = "failed"


@given(parsers.parse("KMS that {fails}"))
def kms_fails(sw: SignWorld, fails: str) -> None:
    sw.kms.fails = fails


@given("the engine signs no releases")
def no_signing(sw: SignWorld) -> None:
    sw.serve(sw.rel.releases, None)


@when("the engine begins cutting the release")
def begins(sw: SignWorld) -> None:
    try:
        sw.rel.releases.begin_cut(sw.release)
    except Refused as e:
        sw.refused = e


@given("a second verified release")
def second(sw: SignWorld) -> None:
    other = sw.release.requester
    sw.second = Release("second", other, "pubrel", PLAN, sw.rel.base.now, state="verified", approver="Schryer")
    sw.rel.releases.releases["second"] = sw.second


@when("the engine begins cutting the second release")
def begins_second(sw: SignWorld) -> None:
    try:
        sw.rel.releases.begin_cut(sw.second)
    except Refused as e:
        sw.refused = e


@then(parsers.parse('the cut is refused: "{reason}"'))
def cut_refused(sw: SignWorld, reason: str) -> None:
    assert sw.refused is not None and sw.refused.reason == reason


@then(parsers.parse('the second release is still "{state}"'))
def second_state(sw: SignWorld, state: str) -> None:
    assert sw.second.state == state and not sw.second.token_sha256


@when("the cut Job posts text that is not JSON")
def posts_text(sw: SignWorld) -> None:
    sw.post(None, raw=b"nope")


@when("the cut Job posts 3 MiB")
def posts_big(sw: SignWorld) -> None:
    sw.post(None, raw=b"x" * (3 << 20))


@when(parsers.parse("the engine reads the CBOR {hex_}"))
def reads_cbor(sw: SignWorld, hex_: str) -> None:
    named = {"deep": b"\x81" * 70 + b"\x00", "empty": b""}
    data = named[hex_] if hex_ in named else bytes.fromhex(hex_)
    try:
        sw.read = cbor.loads(data)
    except cbor.NotCbor as e:
        sw.read = f"not CBOR: {e}"


@then(parsers.parse("it reads {value}"))
def it_reads(sw: SignWorld, value: str) -> None:
    if value.startswith("not CBOR: "):
        assert isinstance(sw.read, str) and sw.read.startswith("not CBOR: ")
        assert value.removeprefix("not CBOR: ") in sw.read, sw.read
    elif value.startswith('"bytes '):
        assert sw.read == bytes.fromhex(value.strip('"').removeprefix("bytes "))
    else:
        assert sw.read == json.loads(value)
