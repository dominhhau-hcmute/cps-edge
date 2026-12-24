"""M16 audit: hash-chained log and signed owner receipts (spec 06 §M16, contract C9).

- Entry n holds prev = hash of entry n-1 (None for seq 0) and
  hash = "sha256:" + sha256(canonical JSON of the entry without `hash`).
  The owner is part of the hashed content (stored next to the C9 fields).
- For every entry that concerns an owner, the PEP's key signs a receipt
  {owner, seq, entry_hash, chain_head} (Ed25519, "ed25519:" + hex) that goes to the owner's app.
  chain_head is the hash of the newest entry when the receipt is issued.
- verify(receipts) recomputes the chain and checks every receipt against it. Editing, deleting or
  reordering an entry AFTER a receipt covering it was issued is detected (S8).
- Limits (stated in the paper): entries after the last receipt any owner holds, and a custodian that
  never issues receipts, cannot be checked.
- The SQLite tables are append-only (UPDATE / DELETE abort). A malicious custodian can still drop the
  triggers and rewrite the file: that is exactly what the receipts are for.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional, Sequence

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from cpsedge.contracts import AuditEntry, Receipt

EVENTS = ("release_result", "resolution", "grant", "policy_change")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS entries (
  seq        INTEGER PRIMARY KEY,
  owner      TEXT NOT NULL,
  entry_json TEXT NOT NULL,
  hash       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS issued (
  owner        TEXT NOT NULL,
  seq          INTEGER NOT NULL,
  receipt_json TEXT NOT NULL,
  PRIMARY KEY (owner, seq)
);
"""


def _triggers() -> str:
    return "\n".join(f"CREATE TRIGGER IF NOT EXISTS {t}_no_{op.lower()} BEFORE {op} ON {t} "
                     f"BEGIN SELECT RAISE(ABORT, 'append-only: {op} on {t}'); END;"
                     for t in ("entries", "issued") for op in ("UPDATE", "DELETE"))


def canonical(d: dict) -> bytes:
    return json.dumps(d, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def entry_hash(entry: dict, owner: str) -> str:
    """sha256 over the entry without `hash`, plus the owner."""
    body = {k: v for k, v in entry.items() if k != "hash"}
    return "sha256:" + hashlib.sha256(canonical({"owner": owner, "entry": body})).hexdigest()


def receipt_message(r: Receipt | dict) -> bytes:
    d = r.model_dump(mode="json") if isinstance(r, Receipt) else dict(r)
    d.pop("sig", None)
    return canonical(d)


def public_hex(sk: Ed25519PrivateKey) -> str:
    return sk.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()


def verify_receipt_sig(r: Receipt, public_key_hex: str) -> bool:
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex)).verify(
            bytes.fromhex(r.sig.split(":", 1)[1]), receipt_message(r))
        return True
    except (InvalidSignature, ValueError):
        return False


def _normal(e: AuditEntry) -> dict:
    """The hashed form of an entry: JSON, None fields dropped except prev, no hash."""
    d = e.model_dump(mode="json", exclude_none=True)
    d["prev"] = e.prev
    d.pop("hash", None)
    return d


# --------------------------------------------------------------------------
class OwnerWallet:
    """Receipts kept by the owners' apps (simulation). Not under the custodian's control."""

    def __init__(self):
        self.receipts: dict[str, list[Receipt]] = {}

    def push(self, r: Receipt) -> None:
        self.receipts.setdefault(r.owner, []).append(r)

    def of(self, owner: str) -> list[Receipt]:
        return list(self.receipts.get(owner, []))

    def all(self) -> list[Receipt]:
        return [r for v in self.receipts.values() for r in v]


@dataclass
class Problem:
    kind: str          # chain_gap | bad_prev | bad_hash | missing_entry | receipt_mismatch | head_mismatch | bad_signature | owner_mismatch
    seq: Optional[int]
    detail: str


@dataclass
class VerifyReport:
    ok: bool
    n_entries: int
    n_receipts: int
    n_receipts_valid: int
    last_receipted_seq: Optional[int]
    unreceipted_tail: int                       # entries after the newest receipt: cannot be checked
    problems: list[Problem] = field(default_factory=list)

    def kinds(self) -> set[str]:
        return {p.kind for p in self.problems}


class AuditLog:
    def __init__(self, path: str | Path, signing_key: Ed25519PrivateKey, wallet: Optional[OwnerWallet] = None):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.sk = signing_key
        self.public_key_hex = public_hex(signing_key)
        self.wallet = wallet
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.executescript(SCHEMA_SQL + _triggers())

    def close(self) -> None:
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ------------------------------------------------------------------ write
    def head(self) -> tuple[int, Optional[str]]:
        """(next seq, hash of the newest entry)."""
        row = self.db.execute("SELECT seq, hash FROM entries ORDER BY seq DESC LIMIT 1").fetchone()
        return (0, None) if row is None else (row[0] + 1, row[1])

    def append(self, event: str, owner: str, *, request_id: Optional[str] = None,
               policy_versions: Optional[Sequence[str]] = None, counts: Optional[dict] = None,
               receipt: bool = True) -> tuple[AuditEntry, Optional[Receipt]]:
        if event not in EVENTS:
            raise ValueError(f"unknown audit event {event!r}")
        seq, prev = self.head()
        body = {"seq": seq, "prev": prev, "event": event, "request_id": request_id,
                "policy_versions": list(policy_versions) if policy_versions is not None else None,
                "counts": dict(counts) if counts is not None else None}
        body = {k: v for k, v in body.items() if v is not None or k == "prev"}
        norm = _normal(AuditEntry.model_validate({**body, "hash": "sha256:0"}))
        h = entry_hash(norm, owner)
        entry = AuditEntry.model_validate({**body, "hash": h})
        with self.db:
            self.db.execute("INSERT INTO entries VALUES (?,?,?,?)",
                            (seq, owner, json.dumps(entry.model_dump(mode="json", exclude_none=True), sort_keys=True), h))
        r = self.issue_receipt(owner, seq) if receipt else None
        return entry, r

    def issue_receipt(self, owner: str, seq: int) -> Receipt:
        row = self.db.execute("SELECT owner, hash FROM entries WHERE seq = ?", (seq,)).fetchone()
        if row is None or row[0] != owner:
            raise ValueError(f"no entry {seq} of {owner!r}")
        _, head = self.head()
        unsigned = {"owner": owner, "seq": seq, "entry_hash": row[1], "chain_head": head}
        sig = self.sk.sign(canonical(unsigned)).hex()
        r = Receipt.model_validate({**unsigned, "sig": "ed25519:" + sig})
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO issued VALUES (?,?,?)", (owner, seq, r.model_dump_json()))
        if self.wallet is not None:
            self.wallet.push(r)
        return r

    # ------------------------------------------------------------------ read
    def entries(self) -> list[tuple[str, AuditEntry]]:
        return [(o, AuditEntry.model_validate_json(j))
                for o, j in self.db.execute("SELECT owner, entry_json FROM entries ORDER BY seq")]

    # ------------------------------------------------------------------ verify
    def verify(self, receipts: Iterable[Receipt], public_key_hex: Optional[str] = None) -> VerifyReport:
        return verify_chain(self.entries(), receipts, public_key_hex or self.public_key_hex)


def verify_chain(entries: Sequence[tuple[str, AuditEntry]], receipts: Iterable[Receipt],
                 public_key_hex: str) -> VerifyReport:
    """Recompute the chain, then check each receipt (owners' copies) against it."""
    problems: list[Problem] = []
    by_seq: dict[int, tuple[str, AuditEntry]] = {}
    hashes: dict[int, str] = {}
    prev_hash: Optional[str] = None
    expected = 0
    for owner, e in entries:
        if e.seq != expected:
            problems.append(Problem("chain_gap", e.seq, f"expected seq {expected}"))
        if e.prev != prev_hash:
            problems.append(Problem("bad_prev", e.seq, "prev is not the hash of the previous entry"))
        h = entry_hash(_normal(e), owner)
        if h != e.hash:
            problems.append(Problem("bad_hash", e.seq, "content does not match its hash"))
        by_seq[e.seq] = (owner, e)
        hashes[e.seq] = e.hash
        prev_hash = e.hash
        expected = e.seq + 1
    rs = list(receipts)
    valid = 0
    last = None
    for r in rs:
        if not verify_receipt_sig(r, public_key_hex):
            problems.append(Problem("bad_signature", r.seq, f"receipt of {r.owner} is not signed by the PEP key"))
            continue
        valid += 1
        last = r.seq if last is None else max(last, r.seq)
        if r.seq not in by_seq:
            problems.append(Problem("missing_entry", r.seq, f"receipt of {r.owner} names an entry that is gone"))
            continue
        owner, e = by_seq[r.seq]
        if owner != r.owner:
            problems.append(Problem("owner_mismatch", r.seq, f"entry belongs to {owner}, receipt to {r.owner}"))
        if e.hash != r.entry_hash:
            problems.append(Problem("receipt_mismatch", r.seq, "entry differs from the one the owner was given"))
        head_seq = next((s for s, h in hashes.items() if h == r.chain_head), None)
        if head_seq is None or head_seq < r.seq:
            problems.append(Problem("head_mismatch", r.seq, "chain head at receipt time is not in the log"))
    n = len(entries)
    tail = n - (last + 1) if last is not None else n
    return VerifyReport(ok=not problems, n_entries=n, n_receipts=len(rs), n_receipts_valid=valid,
                        last_receipted_seq=last, unreceipted_tail=max(tail, 0), problems=problems)


__all__ = ["AuditLog", "OwnerWallet", "VerifyReport", "Problem", "verify_chain", "entry_hash", "canonical",
           "receipt_message", "verify_receipt_sig", "public_hex", "EVENTS"]
