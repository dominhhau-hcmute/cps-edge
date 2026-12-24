"""Sealed evidence for the field app v0.3 (reference implementation; the Kotlin app mirrors it byte for byte).

What the phone uploads per minute (one record per GPS fix):
  * outside work hours ............ the frozen sets only (no coordinates, no ciphertext)
  * in work hours, clearly away ... sets + coordinates in clear   (set_geo == "false" and d - acc > r + 100 m)
  * in work hours, otherwise ...... sets + AES-256-GCM ciphertext of the fix + a hiding commitment

Keys (only the phone holds the master key; the server stores ciphertexts it cannot read):
  day key    K_d = HKDF-SHA256(ikm = master, salt = SALT, info = "day|<utc day index>")
  minute key K_m = HKDF-SHA256(ikm = K_d,   salt = SALT, info = "min|<device>|<utc minute index>")
When the owner agrees to open minutes [a, b], the phone sends only the minute keys of [a, b]; never K_d or master.

Ciphertext  ct = AES-256-GCM(K_m, iv 12 bytes, plaintext = JSON {lat, lon, acc, d, prov, n}, aad = AAD)
            AAD = "cpsedge/aad/v1|<device>|<minute>|<set_geo>|<set_cp>"   (binds the ciphertext to its minute and sets)
Commitment  c = SHA-256(nonce16 || "cpsedge/commit/v1|<device>|<minute>|<lat>|<lon>"), lat/lon as the exact strings
            ("%.7f") inside the plaintext; nonce16 = the 16-byte random "n" of the plaintext (hiding: coordinates
            have little entropy, a bare hash could be brute-forced). GCM is not key-committing, so the commitment is
            what makes an opened minute verifiable.

Escrow: master = share_dpo XOR share_ind (2-of-2). Each share is RSA-OAEP(SHA-256, MGF1-SHA-256) encrypted to
the public key of its holder (DPO / independent party) and uploaded once; the server cannot open either.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from dataclasses import dataclass
from typing import Optional

SALT = b"cpsedge/v0.3"
SETS = ("true", "false", "both")
SELFTEST_MASTER = bytes(range(1, 33))
SELFTEST_DEVICE = "selftest"
SELFTEST_MINUTE = 29_920_000           # 2026-11-19T08:40Z, any fixed value
SELFTEST_LAT, SELFTEST_LON = "10.8269000", "106.6509000"


def hkdf(ikm: bytes, info, length: int = 32, salt: bytes = SALT) -> bytes:
    """RFC 5869 HKDF-SHA256 (written out so the Kotlin port is a line-by-line copy). info: str (UTF-8) or bytes."""
    info = info.encode() if isinstance(info, str) else bytes(info)
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    out, t, i = b"", b"", 1
    while len(out) < length:
        t = hmac.new(prk, t + info + bytes([i]), hashlib.sha256).digest()
        out += t
        i += 1
    return out[:length]


def day_key(master: bytes, minute: int) -> bytes:
    return hkdf(master, f"day|{minute // 1440}")


def minute_key(master: bytes, device: str, minute: int) -> bytes:
    return minute_key_from_day(day_key(master, minute), device, minute)


def minute_key_from_day(kd: bytes, device: str, minute: int) -> bytes:
    return hkdf(kd, f"min|{device}|{minute}")


def aad(device: str, minute: int, set_geo: str, set_cp: str) -> bytes:
    return f"cpsedge/aad/v1|{device}|{minute}|{set_geo}|{set_cp}".encode()


def commitment(nonce: bytes, device: str, minute: int, lat: str, lon: str) -> str:
    return hashlib.sha256(nonce + f"cpsedge/commit/v1|{device}|{minute}|{lat}|{lon}".encode()).hexdigest()


def b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def unb64(s: str) -> bytes:
    return base64.b64decode(s)


def seal(master: bytes, device: str, minute: int, lat: float, lon: float, acc: Optional[float], d: Optional[float],
         set_geo: str, set_cp: str, prov: str = "", iv: Optional[bytes] = None, nonce: Optional[bytes] = None) -> dict:
    """What the phone does (used in tests and to document the format)."""
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    iv = iv or os.urandom(12)
    nonce = nonce or os.urandom(16)
    la, lo = f"{lat:.7f}", f"{lon:.7f}"
    pt = json.dumps({"lat": la, "lon": lo, "acc": acc, "d": d, "prov": prov, "n": nonce.hex()}).encode()
    ct = AESGCM(minute_key(master, device, minute)).encrypt(iv, pt, aad(device, minute, set_geo, set_cp))
    return {"iv": b64(iv), "ct": b64(ct), "commit": commitment(nonce, device, minute, la, lo)}


@dataclass
class Opened:
    ok: bool
    reason: str = ""
    lat: Optional[float] = None
    lon: Optional[float] = None
    acc: Optional[float] = None
    d: Optional[float] = None


def open_minute(key: bytes, device: str, minute: int, set_geo: str, set_cp: str, iv_b64: str, ct_b64: str,
                commit: str) -> Opened:
    """Server side, after the owner released key: decrypt, check the AAD (via GCM) and the commitment."""
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    if len(key) != 32:
        return Opened(False, "bad key length")
    try:
        pt = AESGCM(key).decrypt(unb64(iv_b64), unb64(ct_b64), aad(device, minute, set_geo, set_cp))
    except (InvalidTag, ValueError):
        return Opened(False, "decrypt failed (wrong key, or ciphertext/sets/minute altered)")
    try:
        o = json.loads(pt)
        la, lo, nonce = str(o["lat"]), str(o["lon"]), bytes.fromhex(o["n"])
    except (ValueError, KeyError, TypeError):
        return Opened(False, "bad plaintext")
    if len(nonce) != 16 or not hmac.compare_digest(commitment(nonce, device, minute, la, lo), commit):
        return Opened(False, "commitment mismatch")
    f = lambda x: None if x is None else float(x)  # noqa: E731
    return Opened(True, "", float(la), float(lo), f(o.get("acc")), f(o.get("d")))


# ---------------------------------------------------------------- self-test (phone and server must agree)
def selftest_check(detail: str) -> tuple[bool, str]:
    """detail from the phone: 'k=<minute key hex>;iv=<b64>;ct=<b64>;c=<commit hex>' for the fixed test vector."""
    try:
        kv = dict(p.split("=", 1) for p in detail.split(";") if "=" in p)
        want = minute_key(SELFTEST_MASTER, SELFTEST_DEVICE, SELFTEST_MINUTE)
        if kv.get("k", "").lower() != want.hex():
            return False, "HKDF differs"
        o = open_minute(want, SELFTEST_DEVICE, SELFTEST_MINUTE, "both", "true", kv["iv"], kv["ct"], kv["c"])
        if not o.ok:
            return False, o.reason
        if (f"{o.lat:.7f}", f"{o.lon:.7f}") != (SELFTEST_LAT, SELFTEST_LON):
            return False, "plaintext differs"
        return True, "ok"
    except Exception as e:  # noqa: BLE001 - any malformed detail is a failed self-test
        return False, f"malformed: {e}"


# ---------------------------------------------------------------- escrow (2-of-2)
def escrow_keygen(path_prefix: str) -> tuple[str, str]:
    """RSA-3072 key pair for one escrow holder. Writes <prefix>_private.pem (keep offline) and
    <prefix>_public.b64 (DER SubjectPublicKeyInfo, base64: goes into the app's escrow_keys.json)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    k = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    priv = k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                           serialization.NoEncryption())
    pub = b64(k.public_key().public_bytes(serialization.Encoding.DER,
                                           serialization.PublicFormat.SubjectPublicKeyInfo))
    with open(f"{path_prefix}_private.pem", "wb") as f:
        f.write(priv)
    with open(f"{path_prefix}_public.b64", "w") as f:
        f.write(pub + "\n")
    return f"{path_prefix}_private.pem", f"{path_prefix}_public.b64"


def fingerprint(pub_b64: str) -> str:
    return hashlib.sha256(unb64(pub_b64.strip())).hexdigest()[:16]


def _oaep():
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding

    return padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None)


def escrow_wrap(master: bytes, pub_dpo_b64: str, pub_ind_b64: str) -> dict:
    """What the phone does once per install (tests only)."""
    from cryptography.hazmat.primitives import serialization

    s1 = os.urandom(32)
    s2 = bytes(a ^ b for a, b in zip(master, s1))
    out = {}
    for tag, pub, s in (("dpo", pub_dpo_b64, s1), ("ind", pub_ind_b64, s2)):
        k = serialization.load_der_public_key(unb64(pub))
        out[tag] = b64(k.encrypt(s, _oaep()))
        out[f"fp_{tag}"] = fingerprint(pub)
    return out


def escrow_unwrap(share_dpo_b64: str, share_ind_b64: str, priv_dpo_pem: bytes, priv_ind_pem: bytes) -> bytes:
    """Both holders' private keys are needed; returns the master key."""
    from cryptography.hazmat.primitives import serialization

    s1 = serialization.load_pem_private_key(priv_dpo_pem, None).decrypt(unb64(share_dpo_b64), _oaep())
    s2 = serialization.load_pem_private_key(priv_ind_pem, None).decrypt(unb64(share_ind_b64), _oaep())
    return bytes(a ^ b for a, b in zip(s1, s2))
