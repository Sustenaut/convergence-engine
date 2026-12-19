"""Signatures for a release being cut, made by Cloud KMS with the approver's key.

    GET /releases/ID/key     Authorization: Bearer <the release's token>
    POST /releases/ID/sign   Authorization: Bearer <the release's token>
                             pubsign's SignRequest v1, and "target": the object, base64

A verified release (releases.py) is cut by a Job of its own (engine-release-cut.md). The
Job holds no key: its pub signs through `PUB_SIGNER`, a program that posts each request
here with the release's token, which the engine made for that release alone and keeps only
as a SHA-256. The engine signs only what it can name (review of engine-release-cut.md, R1):

- the release is being cut (`cutting`), and the token is its token;
- the request is pubsign's v1 for `mldsa87`, with no field it does not know;
- `key_ref` is the approver's key version, `release-<package>-<login>`, and `public_key`
  is the public key Cloud KMS holds for it, read once per release (R2: a key object a
  package's corpus enrolled for someone else names another public key);
- `purpose` is `authored`, the only purpose `pub build` and `pub publish` sign with;
- `message_id` is the sha2-384 CID of `target`, and `mu` is FIPS 204's external mu of
  the signed message, recomputed here: SHAKE256(SHAKE256(pk, 64) || 0 || 0 ||
  "pub/v1/sig\\0authored\\0" || target, 64). So a signature over mu is a signature over
  that object and nothing else;
- pubrel's security claim (a table with columns kind, name, command, tool, result) records
  this approval in its rows of kind `approval`: approved_by is the approver, approved_plan
  the plan, approved_sha the commit approved and approval the run's page; one without them
  is refused (`approval-missing`), so a prepare run without `--approved-by` signs no
  release; its cut_sha is kept;
- the object is a publet object's CBOR, which the engine reads (cbor.py): one it cannot
  read could hide a security claim from the check above;
- at most 64 signatures per release, of objects of at most 1 MiB.

Each signature is journaled on the release before KMS is asked, with the object's CID and
the SHA-384 of its bytes; a journal that refuses signs nothing. Each refusal is journaled
too, with its reason.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import re
from collections.abc import Callable
from typing import Any, Protocol

from . import cbor
from .callers import Refused

PURPOSE = "authored"
MAX_SIGNATURES = 64
TARGET_BYTES = 1 << 20
PUBLIC_KEY_BYTES = 2592
MU_BYTES = 64
FIELDS = {"version", "message_id", "purpose", "key_ref", "algorithm", "public_key", "mu", "target"}
APPROVAL_ROWS = ("approved_by", "approval", "approved_plan", "approved_sha")
SECURITY_COLUMNS = ("kind", "name", "command", "tool", "result")
HEX = re.compile(r"[0-9a-f]+")


class Kms(Protocol):
    """What the engine asks Cloud KMS (the integrations library's google_kms.ReleaseSigner)."""

    def key_version(self, package: str, login: str) -> str: ...

    def public_key(self, package: str, login: str) -> bytes: ...

    def sign_mu(self, package: str, login: str, mu: bytes) -> bytes: ...


def cid_of(data: bytes, hash_name: str = "sha2-384") -> str:
    """publet's identifier of `data`: `pub:sha2-384:` (or, for the objects publet still
    names by it, such as domains, generations and legacy keys, `pub:sha2-256:`) and the
    digest in lower-case base32, unpadded."""
    digest = base64.b32encode(HASHES[hash_name](data).digest()).decode().rstrip("=").lower()
    return f"pub:{hash_name}:{digest}"


HASHES = {"sha2-384": hashlib.sha384, "sha2-256": hashlib.sha256}


def names(message_id: Any, data: bytes) -> bool:
    """Whether `message_id` is publet's identifier of `data`, under either hash publet names
    objects by: both digest exactly these bytes."""
    return isinstance(message_id, str) and any(message_id == cid_of(data, h) for h in HASHES)


def signed_message(purpose: str, target: bytes) -> bytes:
    """What a publet `sig` object signs (publet-core's signing_message)."""
    return b"pub/v1/sig\x00" + purpose.encode() + b"\x00" + target


def mu_of(public_key: bytes, message: bytes) -> bytes:
    """FIPS 204's external mu of `message` under `public_key`, with the empty context."""
    tr = hashlib.shake_256(public_key).digest(64)
    return hashlib.shake_256(tr + b"\x00\x00" + message).digest(MU_BYTES)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def approval_rows(target: bytes) -> dict[str, str] | None:
    """The rows of kind `approval` an object's pubrel security table records, by name; None
    if it holds no such table. A Refused if it is not a publet object's CBOR. pubrel's security table is
    known by its columns, `kind, name, command, tool, result`, whether or not it records an
    approval: one that records none answers {} (review of #78, required 2)."""
    try:
        value = cbor.loads(target)
    except cbor.NotCbor:
        raise Refused(400, "not-a-publet-object") from None
    rows: dict[str, str] | None = None

    def named(column: Any) -> Any:
        return column.get("name") if isinstance(column, dict) else column

    def walk(node: Any) -> None:
        nonlocal rows
        if isinstance(node, dict):
            columns = node.get("columns")
            if isinstance(columns, list) and [named(c) for c in columns] == list(SECURITY_COLUMNS):
                rows = {} if rows is None else rows
                for row in node.get("rows") or []:
                    if isinstance(row, list) and len(row) == 5 and all(isinstance(x, str) for x in row) \
                            and row[0] == "approval":
                        rows[row[1]] = row[4]
            for item in node.values():
                walk(item)
        elif isinstance(node, list):
            for item in node:
                walk(item)
    walk(value)
    return rows


def _hex(body: dict, name: str, length: int) -> bytes:
    value = body.get(name)
    if not isinstance(value, str) or len(value) != 2 * length or not HEX.fullmatch(value):
        raise Refused(400, f"bad-{name.replace('_', '-')}")
    return bytes.fromhex(value)


class Signing:
    """Signs the objects of releases being cut, with each release's approver's KMS key."""

    def __init__(self, kms: Kms, journal: Callable[[Any, dict[str, Any]], None]):
        self.kms, self.journal = kms, journal
        self.public: dict[str, bytes] = {}  # release id -> the KMS public key, read once

    def key(self, release: Any) -> dict[str, str]:
        """What the Job needs to sign as the approver: the key version and its public key."""
        return {"key_ref": self.kms.key_version(release.package, release.approver),
                "public_key": self._public(release).hex()}

    def sign(self, release: Any, body: Any) -> dict[str, str]:
        """The signature, hexadecimal; a Refused says why not, and is journaled."""
        try:
            return self._sign(release, body)
        except Refused as e:
            if e.reason not in ("journal-refused", "not-cutting"):
                try:
                    self.journal(release, {"refused-signature": e.reason})
                except Refused:
                    pass
            raise

    def _sign(self, release: Any, body: Any) -> dict[str, str]:
        if release.state != "cutting":
            raise Refused(409, "not-cutting")
        if not isinstance(body, dict) or set(body) != FIELDS:
            raise Refused(400, "not-a-sign-request")
        if body["version"] != 1 or isinstance(body["version"], bool) or body["algorithm"] != "mldsa87":
            raise Refused(400, "not-a-sign-request")
        if body["purpose"] != PURPOSE:
            raise Refused(403, "not-authored")
        if body["key_ref"] != self.kms.key_version(release.package, release.approver):
            raise Refused(403, "not-the-approvers-key")
        public = _hex(body, "public_key", PUBLIC_KEY_BYTES)
        mu = _hex(body, "mu", MU_BYTES)
        if not isinstance(body["target"], str) or len(body["target"]) > TARGET_BYTES * 4 // 3 + 4:
            raise Refused(413, "target-too-large")
        try:
            target = base64.b64decode(body["target"], validate=True)
        except (binascii.Error, ValueError):
            raise Refused(400, "bad-target") from None
        if not target or len(target) > TARGET_BYTES:
            raise Refused(413, "target-too-large")
        if not names(body["message_id"], target):
            raise Refused(400, "not-this-target")
        if not hmac.compare_digest(public, self._public(release)):
            raise Refused(403, "not-the-enrolled-key")
        if not hmac.compare_digest(mu, mu_of(public, signed_message(PURPOSE, target))):
            raise Refused(400, "mu-differs")
        rows = approval_rows(target)
        if rows is not None:
            if not all(name in rows for name in APPROVAL_ROWS):
                raise Refused(403, "approval-missing")
            wanted = {"approved_by": release.approver, "approval": release.approval_url,
                      "approved_plan": release.plan_sha256, "approved_sha": release.requester.sha}
            if any(rows.get(name) != wanted[name] for name in APPROVAL_ROWS):
                raise Refused(403, "approval-differs")
        if len(release.signatures) >= MAX_SIGNATURES:
            raise Refused(429, "too-many-signatures")
        signed = {"message_id": body["message_id"], "target_sha384": hashlib.sha384(target).hexdigest(),
                  **({"cut_sha": rows.get("cut_sha", "")} if rows is not None else {})}
        before = release.cut_sha
        release.signatures.append(signed)
        if rows is not None:
            release.cut_sha = rows.get("cut_sha", "")
        try:
            self.journal(release, {"signing": signed})  # before KMS: a journal that refuses signs nothing
        except Refused:
            release.signatures.pop()
            release.cut_sha = before
            raise
        signature = self._kms(lambda: self.kms.sign_mu(release.package, release.approver, mu))
        return {"signature": signature.hex()}

    def _public(self, release: Any) -> bytes:
        if release.id not in self.public:
            public = self._kms(lambda: self.kms.public_key(release.package, release.approver))
            if len(public) != PUBLIC_KEY_BYTES:
                raise Refused(502, "kms-refused")
            self.public[release.id] = public
        return self.public[release.id]

    @staticmethod
    def _kms(call: Callable[[], bytes]) -> bytes:
        """KMS's answer; its refusals as the engine's: no key (409), refused (502), down (503)."""
        from integrations.calls import Refused as KmsSaidNo
        from integrations.clients.google_kms import KeyNotFound
        try:
            return call()
        except KeyNotFound:
            raise Refused(409, "no-release-key") from None
        except KmsSaidNo:
            raise Refused(502, "kms-refused") from None
        except Exception:  # noqa: BLE001 - KMS did not answer: nothing is signed
            raise Refused(503, "kms-unavailable") from None
