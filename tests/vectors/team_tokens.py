"""Writes team-tokens.json: one team-realm token of each kind, with what a service answers it.

    python tests/vectors/team_tokens.py

Every service that takes a person's token from the console checks itself against that file, so
Python and Node services answer alike. The key is made here and thrown away, so a run changes
every token: run it only to add a kind, and copy the file to the services that hold it.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

NOW = 1766491200  # what the clock says when the tokens are checked: 2025-12-23T12:00:00Z
ISSUER = "https://auth.sustenaut.eu/realms/team"
AUDIENCE = "https://service.example"
KID = "vector-key"
ANSWER = {"email": "someone@example.org", "subject": "sub-of-someone", "access": ["people", "convergence"]}
CLAIMS = {"iss": ISSUER, "aud": AUDIENCE, "azp": "console", "sub": ANSWER["subject"], "email": ANSWER["email"],
          "email_verified": True, "access": ANSWER["access"], "iat": NOW - 10, "exp": NOW + 290}


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def part(value: Any) -> str:
    return b64(json.dumps(value, separators=(",", ":")).encode())


def number(value: int) -> str:
    return b64(value.to_bytes((value.bit_length() + 7) // 8, "big"))


def main() -> None:
    key, other = (rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2))

    def token(claims: dict[str, Any], signer: Any = key, kid: str = KID) -> str:
        signed = f"{part({'alg': 'RS256', 'typ': 'JWT', 'kid': kid})}.{part(claims)}"
        return f"{signed}.{b64(signer.sign(signed.encode(), padding.PKCS1v15(), hashes.SHA256()))}"

    good = token(CLAIMS)
    head, _, signature = good.split(".")
    tampered = f"{head}.{part({**CLAIMS, 'access': ['people', 'convergence', 'controller']})}.{signature}"
    unsigned = f"{part({'alg': 'none', 'typ': 'JWT'})}.{part(CLAIMS)}."
    made: list[tuple[str, str, int, str]] = [
        ("valid", good, 200, ""),
        ("valid, one audience of several", token({**CLAIMS, "aud": ["https://other.example", AUDIENCE]}), 200, ""),
        ("another issuer's", token({**CLAIMS, "iss": "https://elsewhere.example"}), 401, "wrong-issuer"),
        ("for another audience", token({**CLAIMS, "aud": "https://other.example"}), 401, "wrong-audience"),
        ("for other audiences, not this one",
         token({**CLAIMS, "aud": ["https://other.example", f"{AUDIENCE}.other.example"]}), 401, "wrong-audience"),
        ("another client's", token({**CLAIMS, "azp": "convergence-cli"}), 401, "wrong-client"),
        ("expired", token({**CLAIMS, "iat": NOW - 900, "exp": NOW - 600}), 401, "expired"),
        ("not valid yet", token({**CLAIMS, "nbf": NOW + 600}), 401, "not-yet-valid"),
        ("tampered with", tampered, 401, "bad-signature"),
        ("signed by another key", token(CLAIMS, other), 401, "bad-signature"),
        ("of a key the realm does not publish", token(CLAIMS, other, "elsewhere"), 401, "unknown-key"),
        ("not signed", unsigned, 401, "not-a-token"),
        ("of an email not verified", token({**CLAIMS, "email_verified": False}), 403, "no-verified-email"),
    ]
    public = key.public_key().public_numbers()
    Path(__file__).with_name("team-tokens.json").write_text(json.dumps({
        "about": "Team-realm access tokens a service may be sent by the console, signed by a key made for this file "
                 "(team_tokens.py). At `now`, a service whose site is `audience` and which takes tokens of `client` "
                 "alone answers each token with `status`: 200 for `person`, else `refused`.",
        "now": NOW, "issuer": ISSUER, "audience": AUDIENCE, "client": "console", "person": ANSWER,
        "jwks": {"keys": [{"kty": "RSA", "kid": KID, "alg": "RS256", "use": "sig",
                           "n": number(public.n), "e": number(public.e)}]},
        "tokens": [{"name": name, "token": value, "status": status, "refused": refused}
                   for name, value, status, refused in made]}, indent=2) + "\n")


if __name__ == "__main__":
    main()
