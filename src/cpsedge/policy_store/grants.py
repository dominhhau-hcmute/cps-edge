"""Ed25519 signatures for grants C7 (spec 05 §M12 step 3).

Signed message: canonical JSON (sorted keys, no spaces, UTF-8) of the grant WITHOUT `sig`.
Signature text: "ed25519:" + hex. Keys: raw 32-byte public keys, stored as hex.

`new_device_key` and `sign_grant` stand in for the owner's phone (simulated owners, tests).
"""
from __future__ import annotations

import json
from typing import Any, Mapping

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from cpsedge.contracts import Grant

SIG_PREFIX = "ed25519:"


def grant_message(g: Grant | Mapping[str, Any]) -> bytes:
    d = g.model_dump(mode="json") if isinstance(g, Grant) else Grant.model_validate(
        {**g, "sig": SIG_PREFIX + "00"}).model_dump(mode="json")
    d.pop("sig", None)
    return json.dumps(d, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def new_device_key() -> tuple[Ed25519PrivateKey, str]:
    """(private key, public key hex) for a simulated device."""
    sk = Ed25519PrivateKey.generate()
    return sk, public_hex(sk)


def public_hex(sk: Ed25519PrivateKey) -> str:
    return sk.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()


def sign_grant(fields: Mapping[str, Any], sk: Ed25519PrivateKey) -> Grant:
    """Grant from its fields (everything except `sig`), signed with `sk`."""
    sig = sk.sign(grant_message(fields)).hex()
    return Grant.model_validate({**fields, "sig": SIG_PREFIX + sig})


def verify_grant(g: Grant, public_key_hex: str) -> bool:
    if not g.sig.startswith(SIG_PREFIX):
        return False
    try:
        pk = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex))
        pk.verify(bytes.fromhex(g.sig[len(SIG_PREFIX):]), grant_message(g))
        return True
    except (InvalidSignature, ValueError):
        return False


__all__ = ["grant_message", "new_device_key", "public_hex", "sign_grant", "verify_grant", "SIG_PREFIX"]
