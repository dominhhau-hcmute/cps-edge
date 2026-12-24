"""M16 audit (spec 06 §M16; S8: editing, deleting or reordering an entry after a receipt is detected)."""
from __future__ import annotations

import json
import sqlite3

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import running_example as ex
from cpsedge.audit import AuditLog, OwnerWallet, entry_hash, verify_chain
from cpsedge.contracts import AuditEntry, Receipt

C = {"release": 290, "redact": 45, "withhold": 25}


def log(tmp_path=None, wallet=None):
    path = ":memory:" if tmp_path is None else tmp_path / "audit.sqlite"
    return AuditLog(path, Ed25519PrivateKey.generate(), wallet)


def fill(a: AuditLog):
    a.append("policy_change", "an", policy_versions=["an/v1#9c1e"])
    a.append("release_result", "an", request_id="q-7f1c", policy_versions=["an/v1#9c1e"], counts=C)
    a.append("release_result", "binh", request_id="q-b1", policy_versions=["binh/v1#0001"],
             counts={"release": 10, "redact": 0, "withhold": 0})
    a.append("resolution", "an", request_id="q-7f1c", policy_versions=["an/v1#9c1e"],
             counts={"release": 10, "redact": 15, "withhold": 0})


def tamper(a: AuditLog, sql: str, args=()):
    """What a malicious custodian can do: drop the triggers, then rewrite."""
    for t in ("entries", "issued"):
        for op in ("update", "delete"):
            a.db.execute(f"DROP TRIGGER IF EXISTS {t}_no_{op}")
    a.db.execute(sql, args)
    a.db.commit()


def rehash_all(a: AuditLog):
    """A careful custodian: rebuild every prev/hash so the chain is internally consistent again."""
    rows = a.db.execute("SELECT seq, owner, entry_json FROM entries ORDER BY seq").fetchall()
    tamper(a, "DELETE FROM entries")
    prev = None
    for i, (_, owner, j) in enumerate(rows):
        d = json.loads(j)
        d["seq"], d["prev"] = i, prev
        d.pop("hash", None)
        e = AuditEntry.model_validate({**d, "hash": "sha256:0"})
        norm = e.model_dump(mode="json", exclude_none=True)
        norm["prev"] = prev
        norm.pop("hash")
        h = entry_hash(norm, owner)
        a.db.execute("INSERT INTO entries VALUES (?,?,?,?)", (i, owner, json.dumps({**norm, "hash": h}), h))
        prev = h
    a.db.commit()


# --------------------------------------------------------------------------
def test_chain_and_receipts_verify():
    w = OwnerWallet()
    a = log(wallet=w)
    fill(a)
    ents = a.entries()
    assert [e.seq for _, e in ents] == [0, 1, 2, 3]
    assert ents[0][1].prev is None and all(ents[i][1].prev == ents[i - 1][1].hash for i in range(1, 4))
    assert ents[1][1].counts.model_dump() == C
    assert len(w.of("an")) == 3 and len(w.of("binh")) == 1
    r = w.of("an")[1]
    assert r.seq == 1 and r.entry_hash == ents[1][1].hash and r.chain_head == ents[1][1].hash
    rep = a.verify(w.all())
    assert rep.ok and rep.n_receipts_valid == 4 and rep.unreceipted_tail == 0


def test_append_only_by_default():
    a = log()
    fill(a)
    for sql in ("UPDATE entries SET hash = 'x'", "DELETE FROM entries"):
        with pytest.raises(sqlite3.DatabaseError):
            with a.db:
                a.db.execute(sql)


def test_s8_edit_without_rehash():
    w = OwnerWallet()
    a = log(wallet=w)
    fill(a)
    row = a.db.execute("SELECT entry_json FROM entries WHERE seq = 1").fetchone()[0]
    d = json.loads(row)
    d["counts"]["release"] = 300
    tamper(a, "UPDATE entries SET entry_json = ? WHERE seq = 1", (json.dumps(d),))
    rep = a.verify(w.all())
    assert not rep.ok and "bad_hash" in rep.kinds()


def test_s8_edit_with_full_rehash_caught_by_receipts():
    w = OwnerWallet()
    a = log(wallet=w)
    fill(a)
    row = a.db.execute("SELECT entry_json FROM entries WHERE seq = 1").fetchone()[0]
    d = json.loads(row)
    d["counts"] = {"release": 360, "redact": 0, "withhold": 0}
    tamper(a, "UPDATE entries SET entry_json = ? WHERE seq = 1", (json.dumps(d),))
    rehash_all(a)
    assert verify_chain(a.entries(), [], a.public_key_hex).ok        # chain alone looks fine ...
    rep = a.verify(w.all())
    assert not rep.ok and "receipt_mismatch" in rep.kinds()           # ... the owner's receipt does not


def test_s8_delete_middle_entry():
    w = OwnerWallet()
    a = log(wallet=w)
    fill(a)
    tamper(a, "DELETE FROM entries WHERE seq = 2")
    rep = a.verify(w.all())
    assert {"chain_gap", "bad_prev", "missing_entry"} <= rep.kinds()
    rehash_all(a)                                                      # renumber and rehash: still caught
    assert not a.verify(w.all()).ok


def test_s8_reorder_entries():
    w = OwnerWallet()
    a = log(wallet=w)
    fill(a)
    r1 = a.db.execute("SELECT owner, entry_json FROM entries WHERE seq = 1").fetchone()
    r2 = a.db.execute("SELECT owner, entry_json FROM entries WHERE seq = 2").fetchone()
    tamper(a, "UPDATE entries SET owner = ?, entry_json = ? WHERE seq = 1", r2)
    a.db.execute("UPDATE entries SET owner = ?, entry_json = ? WHERE seq = 2", r1)
    a.db.commit()
    rehash_all(a)
    rep = a.verify(w.all())
    assert not rep.ok and rep.kinds() & {"receipt_mismatch", "owner_mismatch"}


def test_s8_truncate_tail_with_receipt():
    w = OwnerWallet()
    a = log(wallet=w)
    fill(a)
    tamper(a, "DELETE FROM entries WHERE seq = 3")
    rep = a.verify(w.all())
    assert not rep.ok and "missing_entry" in rep.kinds()


def test_limits_unreceipted_tail_and_forged_receipt():
    w = OwnerWallet()
    a = log(wallet=w)
    fill(a)
    a.append("grant", "an", request_id="q-7f1c", receipt=False)       # never receipted
    tamper(a, "DELETE FROM entries WHERE seq = 4")                      # removed: cannot be detected
    rep = a.verify(w.all())
    assert rep.ok and rep.unreceipted_tail == 0
    a.append("grant", "an", receipt=False)
    rep2 = a.verify(w.all())
    assert rep2.ok and rep2.unreceipted_tail == 1                       # reported, not checkable
    forged = Receipt.model_validate({**w.of("an")[0].model_dump(), "sig": "ed25519:" + "00" * 64})
    rep3 = a.verify(w.all() + [forged])
    assert "bad_signature" in rep3.kinds()
    other = Ed25519PrivateKey.generate()
    assert not a.verify(w.all(), public_key_hex=other.public_key().public_bytes_raw().hex()).ok


def test_reopen_continues_chain(tmp_path):
    w = OwnerWallet()
    sk = Ed25519PrivateKey.generate()
    a = AuditLog(tmp_path / "audit.sqlite", sk, w)
    fill(a)
    a.close()
    b = AuditLog(tmp_path / "audit.sqlite", sk, w)
    e, r = b.append("release_result", "an", request_id="q-2", counts=C)
    assert e.seq == 4 and e.prev == b.entries()[3][1].hash
    assert b.verify(w.all()).ok


def test_unknown_event_refused():
    with pytest.raises(ValueError):
        log().append("delete_everything", "an")


# --------------------------------------------------------------------------
# Through the PEP: q_A gives entry {290, 45, 25}, the resolution gives +10 (spec 06 §M16 example)
# --------------------------------------------------------------------------
def test_pep_writes_release_and_resolution():
    from test_pep import Z, make, q, rid

    w = OwnerWallet()
    a = log(wallet=w)
    pep, rs, _ = make(audit=a)
    pep.read(q())
    acq = rs.as_role("acquisition")
    acq.refine([rid(Z, f"10:{m:02d}") for m in range(45, 60)], "atHome", [True], "testimony", "owner")
    acq.refine([rid(Z, f"11:{m:02d}") for m in range(0, 10)], "atHome", [False], "testimony", "owner")
    pep.resolve("q-7f1c", ex.utc(Z, "15:21"), prompts=1)
    ents = a.entries()
    assert [e.event for _, e in ents] == ["release_result", "resolution"]
    assert ents[0][1].counts.model_dump() == C and ents[0][1].request_id == "q-7f1c"
    assert ents[1][1].counts.model_dump() == {"release": 10, "redact": 15, "withhold": 0}
    assert len(w.of("an")) == 2 and a.verify(w.of("an")).ok
