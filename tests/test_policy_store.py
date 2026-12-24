"""M12 policy_store (spec 05 §M12, spec 09 §9.1 rows "Phiên bản" and "Luật bắt buộc").

Versions v1 (phi1), v2 = v1 + "not 12:00-13:00", v3 = v2 + "days off 09:00-12:00".
With cedarpy installed the artifacts are compiled from Cedar text (and the store checks
that the IR is the compilation); without it the hand-built IR of running_example is used.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from importlib.util import find_spec

import pytest

import running_example as ex
from cpsedge.compiler import PolicyIR, Rule, classical
from cpsedge.pdp import ARMS, decide
from cpsedge.pdp.binding import bind_policies
from cpsedge.policy_store import (
    PolicyStore,
    PolicyStoreError,
    load_mandatory,
    make_artifact,
    mandatory_rule,
    new_device_key,
    sign_grant,
)
from cpsedge.timecore import format_utc

UTC = timezone.utc
HAS_CEDAR = find_spec("cedarpy") is not None
needs_z3 = pytest.mark.skipif(find_spec("z3") is None, reason="z3-solver not installed")

T_V1 = datetime(2026, 11, 1, tzinfo=UTC)
T_V2 = datetime(2026, 11, 10, tzinfo=UTC)
T_V3 = datetime(2026, 11, 12, tzinfo=UTC)

LUNCH_CEDAR = ('forbid (principal, action == Action::"read", resource)\n'
               'when { context.minute >= 720 && context.minute < 780 };\n')
OFF_MORNING_CEDAR = ('permit (principal in Role::"supervisor", action == Action::"read", resource)\n'
                     'when { context.dayType == "off" && context.minute >= 540 && context.minute < 720 };\n')
V2_CEDAR = ex.PHI1_CEDAR.rstrip() + "\n\n" + LUNCH_CEDAR
V3_CEDAR = V2_CEDAR + "\n" + OFF_MORNING_CEDAR

OFF_MORNING = Rule("policy3", "permit", {"op": "in_role", "role": "supervisor"},
                   {"op": "and", "args": [{"op": "eq", "attr": "dayType", "val": "off"},
                                          {"op": "cmp", "attr": "minute", "rel": ">=", "val": 540},
                                          {"op": "cmp", "attr": "minute", "rel": "<", "val": 720}]},
                   action="read")
V2_IR = ex.V2.ir
V3_IR = PolicyIR(V2_IR.rules + (OFF_MORNING,))


def art(n: int, t: datetime, owner: str = "an"):
    cedar, ir = {1: (ex.PHI1_CEDAR, ex.PHI1_IR), 2: (V2_CEDAR, V2_IR), 3: (V3_CEDAR, V3_IR)}[n]
    return make_artifact(owner, n, t, cedar, ex.SCHEMA, ir=None if HAS_CEDAR else ir, nl=f"v{n}")


def new_store(tmp_path=None, mandatory=(), **kw) -> PolicyStore:
    path = ":memory:" if tmp_path is None else tmp_path / "policy.sqlite"
    return PolicyStore(path, ex.SCHEMA, mandatory=mandatory, verify_cedar=HAS_CEDAR, **kw)


def three_versions(store: PolicyStore, retro=None):
    out = [store.add_version("an", art(1, T_V1))]
    out.append(store.add_version("an", art(2, T_V2)))
    out.append(store.add_version("an", art(3, T_V3), retroactive_from=retro))
    return out


# --------------------------------------------------------------------------
# Change classification (Proposition 2)
# --------------------------------------------------------------------------
def test_first_version_is_initial():
    s = new_store()
    r = s.add_version("an", art(1, T_V1))
    assert r.kind == "initial" and r.witness is None
    assert r.version.startswith("an/v1#") and len(r.version) == len("an/v1#") + 4
    assert s.artifact("an/v1").change.kind == "initial"


@needs_z3
def test_v2_is_narrowing_v3_is_expansion_with_witness():
    s = new_store()
    _, r2, r3 = three_versions(s)
    assert r2.kind == "narrowing" and r2.witness is None
    assert r3.kind == "expansion"
    w = r3.witness
    # spec: {dayType: off, minute: 716, onCall: false, atHome: false}; any minute in [540, 720) is a witness
    assert w["dayType"] == "off" and w["onCall"] is False and w["atHome"] is False
    assert 540 <= w["minute"] < 720 and w["role"] == "supervisor"
    assert classical(V3_IR, w) and not classical(V2_IR, w)
    stored = s.artifact(r3.version)
    assert stored.change.kind == "expansion" and stored.change.witness == w
    assert stored.change.retroactive_from is None   # default answer: No


@needs_z3
def test_identical_policy_counts_as_narrowing():
    s = new_store()
    s.add_version("an", art(1, T_V1))
    again = make_artifact("an", 2, T_V2, ex.PHI1_CEDAR, ex.SCHEMA, ir=None if HAS_CEDAR else ex.PHI1_IR)
    assert s.add_version("an", again).kind == "narrowing"


@needs_z3
def test_classify_does_not_write():
    s = new_store()
    s.add_version("an", art(1, T_V1))
    assert s.classify("an", art(2, T_V2)).kind == "narrowing"
    assert [v.n for v in s.versions("an")] == [1]


# --------------------------------------------------------------------------
# Version selection at every boundary (Definition 3, Eq. 3)
# --------------------------------------------------------------------------
@needs_z3
@pytest.mark.parametrize("t_access,t_record,acc,rec", [
    (T_V2 - timedelta(minutes=1), T_V2 - timedelta(minutes=2), 1, 1),   # access just before the change
    (T_V2, T_V2 - timedelta(minutes=1), 2, 1),                          # access at the change, older record
    (T_V2, T_V2, 2, 2),                                                 # record exactly at effective_from
    (T_V3 - timedelta(minutes=1), T_V3 - timedelta(minutes=5), 2, 2),   # v3 not yet in force
    (T_V3, T_V3 - timedelta(minutes=1), 3, 2),
    (T_V3 + timedelta(days=1), T_V3 + timedelta(hours=1), 3, 3),
    (T_V3, T_V1 - timedelta(days=3), 3, 1),                             # record before v1 -> bound to v1
])
def test_version_selection_boundaries(t_access, t_record, acc, rec):
    s = new_store()
    three_versions(s)
    e = s.effective("an", t_access, t_record)
    assert (e.access.n, e.record.n) == (acc, rec)
    assert e.mandatory == () and e.grants == ()


def test_no_policy_before_first_version():
    s = new_store()
    s.add_version("an", art(1, T_V1))
    with pytest.raises(PolicyStoreError) as ei:
        s.effective("an", T_V1 - timedelta(seconds=1), T_V1 - timedelta(hours=1))
    assert ei.value.code == "NO_POLICY"
    with pytest.raises(PolicyStoreError):
        s.effective("binh", T_V2, T_V2)


# Spec example: Saturday 2026-11-07 10:00 local, accessed 2026-11-13 -> (phi3, phi1), redacted.
SAT = dict(day="2026-11-07", start="10:00", end="11:00", t_access=ex.utc("2026-11-13", "10:00"))


def sat_records():
    recs, _ = ex.records(SAT["day"], SAT["start"], SAT["end"], dayType=["off"], onCall=[False], atHome=[False])
    return recs


@needs_z3
def test_spec_example_expansion_not_retroactive_redacts_saturday():
    s = new_store()
    three_versions(s)
    e = s.effective("an", SAT["t_access"], ex.utc("2026-11-07", "10:00"))
    assert (e.access.n, e.record.n) == (3, 1)
    recs = sat_records()
    req = ex.request(SAT["day"], SAT["start"], SAT["end"], SAT["t_access"])
    pctx = bind_policies(s, req, recs)
    assert pctx.access.version == e.access.label
    assert {r.policy_version for r in recs} == {e.record.label}
    out = decide(req, recs, pctx, ARMS["FROZEN"], ex.context())
    assert out.result.counts.model_dump() == {"release": 0, "redact": 60, "withhold": 0}
    assert out.result.policy_versions.record == [e.record.label]


@needs_z3
def test_spec_example_owner_says_yes_releases_saturday():
    s = new_store()
    three_versions(s, retro=T_V1)
    e = s.effective("an", SAT["t_access"], ex.utc("2026-11-07", "10:00"))
    assert (e.access.n, e.record.n) == (3, 3)
    recs = sat_records()
    req = ex.request(SAT["day"], SAT["start"], SAT["end"], SAT["t_access"])
    out = decide(req, recs, bind_policies(s, req, recs), ARMS["FROZEN"], ex.context())
    assert out.result.counts.model_dump() == {"release": 60, "redact": 0, "withhold": 0}
    assert all(r.policy_version is None for r in recs)


@needs_z3
def test_narrowing_applies_to_old_records():
    """v2 (no 12:00-13:00) also hides a Tuesday record collected under v1."""
    s = new_store()
    s.add_version("an", art(1, T_V1))
    s.add_version("an", art(2, T_V2))
    recs, _ = ex.records("2026-11-03", "12:00", "13:00", atHome=[False])
    req = ex.request("2026-11-03", "12:00", "13:00", ex.utc("2026-11-11", "09:00"))
    out = decide(req, recs, bind_policies(s, req, recs), ARMS["FROZEN"], ex.context())
    assert out.result.counts.model_dump() == {"release": 0, "redact": 60, "withhold": 0}
    req_before = ex.request("2026-11-03", "12:00", "13:00", ex.utc("2026-11-04", "09:00"))
    recs2, _ = ex.records("2026-11-03", "12:00", "13:00", atHome=[False])
    out2 = decide(req_before, recs2, bind_policies(s, req_before, recs2), ARMS["FROZEN"], ex.context())
    assert out2.result.counts.release == 60


# --------------------------------------------------------------------------
# Refused versions
# --------------------------------------------------------------------------
def test_sequence_and_owner_checks():
    s = new_store()
    with pytest.raises(PolicyStoreError) as ei:
        s.add_version("an", art(2, T_V2))
    assert ei.value.code == "BAD_SEQUENCE"
    with pytest.raises(PolicyStoreError) as ei:
        s.add_version("binh", art(1, T_V1))
    assert ei.value.code == "OWNER_MISMATCH"
    s.add_version("an", art(1, T_V1))
    with pytest.raises(PolicyStoreError) as ei:
        s.add_version("an", art(2, T_V1))          # same effective_from
    assert ei.value.code == "BAD_SEQUENCE"
    assert [v.n for v in s.versions("an")] == [1]


def test_integrity_hash_mismatch():
    s = new_store()
    a = art(1, T_V1)
    bad = a.model_copy(update={"hash": "sha256:" + "0" * 64})
    with pytest.raises(PolicyStoreError) as ei:
        s.add_version("an", bad)
    assert ei.value.code == "INTEGRITY"


@pytest.mark.skipif(not HAS_CEDAR, reason="cedarpy not installed")
def test_integrity_ir_must_be_compilation_of_cedar():
    s = new_store()
    a = make_artifact("an", 1, T_V1, ex.PHI1_CEDAR, ex.SCHEMA, ir=V2_IR)   # IR of v2 with the text of v1
    with pytest.raises(PolicyStoreError) as ei:
        s.add_version("an", a)
    assert ei.value.code == "INTEGRITY"


@needs_z3
def test_retroactive_only_for_expansion_and_before_effective_from():
    s = new_store()
    s.add_version("an", art(1, T_V1))
    with pytest.raises(PolicyStoreError) as ei:
        s.add_version("an", art(2, T_V2), retroactive_from=T_V1)
    assert ei.value.code == "BAD_RETROACTIVE"
    s.add_version("an", art(2, T_V2))
    with pytest.raises(PolicyStoreError) as ei:
        s.add_version("an", art(3, T_V3), retroactive_from=T_V3)
    assert ei.value.code == "BAD_RETROACTIVE"


def test_append_only_triggers(tmp_path):
    s = new_store(tmp_path)
    s.add_version("an", art(1, T_V1))
    for sql in ("UPDATE versions SET cedar = 'x'", "DELETE FROM versions"):
        with pytest.raises(sqlite3.DatabaseError):
            with s.db:
                s.db.execute(sql)
    assert len(s.versions("an")) == 1


def test_reopen_keeps_versions(tmp_path):
    s = new_store(tmp_path)
    r = s.add_version("an", art(1, T_V1))
    s.close()
    s2 = new_store(tmp_path)
    v = s2.latest("an")
    assert v.label == r.version and v.hash == art(1, T_V1).hash
    assert s2.owners() == ["an"]


# --------------------------------------------------------------------------
# Mandatory rules: M = OR of M_j (v0.3, fixes C02)
# --------------------------------------------------------------------------
def m_hr():
    return mandatory_rule("hr_never", ex.M1.cedar, ex.SCHEMA, ir=None if HAS_CEDAR else ex.M1.ir)


def m_night():
    return mandatory_rule("night", ex.M2.cedar, ex.SCHEMA, ir=None if HAS_CEDAR else ex.M2.ir)


def test_mandatory_must_be_forbid_only():
    with pytest.raises(PolicyStoreError) as ei:
        mandatory_rule("bad", ex.PHI1_CEDAR, ex.SCHEMA, ir=None if HAS_CEDAR else ex.PHI1_IR)
    assert ei.value.code == "NOT_MANDATORY"


def test_load_mandatory_yaml(tmp_path):
    assert load_mandatory(tmp_path / "missing.yaml", ex.SCHEMA) == []
    (tmp_path / "empty.yaml").write_text("mandatory: []\n", encoding="utf-8")
    assert load_mandatory(tmp_path / "empty.yaml", ex.SCHEMA) == []
    if HAS_CEDAR:
        (tmp_path / "m.yaml").write_text(
            "mandatory:\n"
            "  - id: hr_never\n"
            "    cedar: 'forbid (principal in Role::\"hr\", action == Action::\"read\", resource);'\n",
            encoding="utf-8")
        ms = load_mandatory(tmp_path / "m.yaml", ex.SCHEMA)
        assert [m.label.split("#")[0] for m in ms] == ["M/hr_never"]


def grant_for(sk, consumer, day, start, end, gid="g-51a0", nonce="b6f1", hours=2.0, now=None):
    now = now or ex.utc(day, end)
    return sign_grant({
        "grant_id": gid, "owner": "an", "consumer": consumer, "stream": "location",
        "record_interval": {"from": format_utc(ex.utc(day, start)), "to": format_utc(ex.utc(day, end))},
        "expires_utc": format_utc(now + timedelta(hours=hours)), "nonce": nonce}, sk)


Q10 = dict(day="2026-11-03", start="10:00", end="10:30")


@pytest.mark.parametrize("consumer,role,mandatory,with_grant,expected", [
    ("binh", "supervisor", [], False, "redact"),                 # no rule; An's own forbid (at home)
    ("hr1", "hr", ["hr"], False, "redact"),                       # one rule fires
    ("hr1", "hr", ["hr", "night"], False, "redact"),              # two rules, one fires
    ("binh", "supervisor", ["hr", "night"], True, "release"),     # rules do not fire; grant beats An's policy
    ("hr1", "hr", ["hr", "night"], True, "redact"),               # a grant never beats M
])
def test_mandatory_disjunction_through_the_store(consumer, role, mandatory, with_grant, expected):
    ms = {"hr": m_hr, "night": m_night}
    s = new_store(mandatory=[ms[m]() for m in mandatory])
    s.add_version("an", art(1, T_V1))
    sk, pk = new_device_key()
    s.register_device_key("an", "phone-1", pk, now=T_V1)
    t_access = ex.utc(Q10["day"], "11:00")
    if with_grant:
        g = grant_for(sk, consumer, **Q10, now=t_access - timedelta(minutes=5))
        assert s.add_grant(g, now=t_access - timedelta(minutes=5)).accepted
    recs, _ = ex.records(Q10["day"], Q10["start"], Q10["end"], atHome=[True])
    req = ex.request(Q10["day"], Q10["start"], Q10["end"], t_access, consumer=consumer, role=role)
    pctx = bind_policies(s, req, recs)
    assert all((r.grant_id is not None) == with_grant for r in recs)
    out = decide(req, recs, pctx, ARMS["FROZEN"], ex.context())
    assert {r.outcome for r in out.records} == {expected}


def test_both_mandatory_rules_fire_at_night():
    s = new_store(mandatory=[m_hr(), m_night()])
    s.add_version("an", art(1, T_V1))
    recs, _ = ex.records("2026-11-03", "01:00", "02:00", atHome=[False])
    req = ex.request("2026-11-03", "01:00", "02:00", ex.utc("2026-11-03", "03:00"), consumer="hr1", role="hr")
    out = decide(req, recs, bind_policies(s, req, recs), ARMS["FROZEN"], ex.context())
    assert out.result.counts.redact == 60


# --------------------------------------------------------------------------
# Grants: signature, replay (S3), expiry (S4), lifetime, revocation
# --------------------------------------------------------------------------
NOW = ex.utc("2026-11-03", "15:10")


@pytest.fixture()
def gstore():
    s = new_store()
    s.add_version("an", art(1, T_V1))
    sk, pk = new_device_key()
    s.register_device_key("an", "phone-1", pk, now=T_V1)
    return s, sk


def test_grant_accepted_and_scoped(gstore):
    s, sk = gstore
    g = grant_for(sk, "binh", "2026-11-03", "10:45", "11:10", now=NOW)
    assert s.add_grant(g, now=NOW).status == "ACCEPTED"
    inside, outside = ex.utc("2026-11-03", "10:50"), ex.utc("2026-11-03", "11:10")
    assert [x.grant_id for x in s.grants_for("an", NOW, consumer="binh", stream="location", t_record=inside)] == ["g-51a0"]
    assert s.grants_for("an", NOW, consumer="binh", t_record=outside) == []          # half-open interval
    assert s.grants_for("an", NOW, consumer="cuong", t_record=inside) == []          # other consumer
    assert s.grants_for("an", NOW, stream="heart", t_record=inside) == []            # other stream
    assert s.grants_for("an", NOW - timedelta(seconds=1)) == []                      # not yet accepted
    assert s.grants_for("an", g.expires_utc) == []                                   # expired at expires_utc
    e = s.effective("an", NOW, inside, consumer="binh", stream="location")
    assert [x.grant_id for x in e.grants] == ["g-51a0"]


def test_grant_replay_rejected(gstore):
    s, sk = gstore
    g = grant_for(sk, "binh", "2026-11-03", "10:45", "11:10", now=NOW)
    assert s.add_grant(g, now=NOW).accepted
    assert s.add_grant(g, now=NOW + timedelta(minutes=1)).status == "REPLAY"
    same_nonce = grant_for(sk, "binh", "2026-11-03", "10:45", "11:10", gid="g-other", now=NOW)
    assert s.add_grant(same_nonce, now=NOW).status == "REPLAY"
    assert [r["status"] for r in s.rejections()] == ["REPLAY", "REPLAY"]


def test_grant_expired_and_too_long(gstore):
    s, sk = gstore
    late = grant_for(sk, "binh", "2026-11-03", "10:45", "11:10", gid="g-1", nonce="n1", hours=1, now=NOW)
    assert s.add_grant(late, now=NOW + timedelta(hours=1)).status == "EXPIRED"        # expires == now
    longg = grant_for(sk, "binh", "2026-11-03", "10:45", "11:10", gid="g-2", nonce="n2", hours=24.01, now=NOW)
    assert s.add_grant(longg, now=NOW).status == "TOO_LONG"
    ok = grant_for(sk, "binh", "2026-11-03", "10:45", "11:10", gid="g-3", nonce="n3", hours=24, now=NOW)
    assert s.add_grant(ok, now=NOW).accepted                                           # exactly the maximum


def test_grant_bad_signature_and_tampering(gstore):
    s, sk = gstore
    other, _ = new_device_key()
    g = grant_for(other, "binh", "2026-11-03", "10:45", "11:10", now=NOW)
    assert s.add_grant(g, now=NOW).status == "BAD_SIGNATURE"
    good = grant_for(sk, "binh", "2026-11-03", "10:45", "11:10", gid="g-t", nonce="nt", now=NOW)
    tampered = good.model_copy(update={"consumer": "cuong"})
    assert s.add_grant(tampered, now=NOW).status == "BAD_SIGNATURE"
    garbage = good.model_copy(update={"sig": "ed25519:zz"})
    assert s.add_grant(garbage, now=NOW).status == "BAD_SIGNATURE"
    assert s.add_grant(good, now=NOW).accepted                                         # nonce not burnt


def test_grant_without_key_or_wrong_owner(gstore):
    s, sk = gstore
    g = sign_grant({"grant_id": "g-x", "owner": "binh", "consumer": "an", "stream": "location",
                    "record_interval": {"from": "2026-11-03T03:45:00Z", "to": "2026-11-03T04:10:00Z"},
                    "expires_utc": format_utc(NOW + timedelta(hours=1)), "nonce": "nx"}, sk)
    assert s.add_grant(g, now=NOW).status == "NO_KEY"
    g2 = grant_for(sk, "binh", "2026-11-03", "10:45", "11:10", now=NOW)
    assert s.add_grant(g2, now=NOW, owner="binh").status == "OWNER_MISMATCH"


def test_revocation_is_a_tombstone(gstore):
    s, sk = gstore
    g = grant_for(sk, "binh", "2026-11-03", "10:45", "11:10", now=NOW)
    s.add_grant(g, now=NOW)
    t_rev = NOW + timedelta(minutes=30)
    assert s.revoke("g-51a0", now=t_rev) is True
    assert s.revoke("g-51a0", now=t_rev) is False
    assert [x.grant_id for x in s.grants_for("an", t_rev - timedelta(seconds=1))] == ["g-51a0"]
    assert s.grants_for("an", t_rev) == []
    with pytest.raises(PolicyStoreError) as ei:
        s.revoke("g-none")
    assert ei.value.code == "UNKNOWN_GRANT"
    with pytest.raises(sqlite3.DatabaseError):
        with s.db:
            s.db.execute("DELETE FROM revocations")
