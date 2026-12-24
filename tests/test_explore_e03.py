"""E03 (exploratory): 2 x 2 x 2 binding factorial, arms BIND-<ARG|FRZ>-<atHome><others> (spec E03 §6-§7).

World: the running example (phi1: permit supervisor on work days 08:00-17:00 or off days on call; forbid at home),
q_A = Tuesday 2026-11-03 09:00-15:00 read at 15:05; frozen atHome sets of spec 09 §9.1.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

import running_example as ex
from cpsedge.pdp import ARMS, decide
from cpsedge.pdp.types import ArmConfig

BIND = [f"BIND-{e}-{h}{o}" for e in ("ARG", "FRZ") for h in "RA" for o in "RA"]
OTHERS = ("dayType", "onCall", "minute")
AT_NOT_HOME = {"dayType": ["work"], "onCall": [False], "atHome": [False]}
P_NOT_HOME = {"atHome": {"true": 0.03, "false": 0.97}}


def run(arm, recs=None, ctx=None, q=ex.Q_A, t_access=None):
    if recs is None:
        recs, _ = ex.records(q["day"], q["start"], q["end"])
    req = ex.request(q["day"], q["start"], q["end"], t_access or q["t_access"])
    return decide(req, recs, ex.policies(), ARMS[arm], ctx or ex.context())


def per_record(out):
    return [(r.record_id, r.outcome) for r in out.records]


def counts(out):
    return out.result.counts.model_dump()


# --------------------------------------------------------------------------- arms
def test_old_arms_unchanged():
    for name, a in ARMS.items():
        if not name.startswith("BIND-"):
            assert a.bind_access == (), name


def test_eight_bind_arms():
    assert sorted(n for n in ARMS if n.startswith("BIND-")) == sorted(BIND)
    for n in BIND:
        a = ARMS[n]
        ev, lv = n.split("-")[1:]
        assert a.evaluator == "exact" and a.mode == "record_time" and not a.veto
        assert a.evidence == {"ARG": "argmax", "FRZ": "frozen"}[ev]
        want = (("atHome",) if lv[0] == "A" else ()) + (OTHERS if lv[1] == "A" else ())
        assert a.bind_access == want


# --------------------------------------------------------------------------- equalities with old arms
@pytest.mark.parametrize("new,old", [("BIND-ARG-RR", "ARGMAX-X"), ("BIND-FRZ-RR", "FROZEN")])
@pytest.mark.parametrize("ctx_kw", [{}, {"at_access": AT_NOT_HOME, "at_access_p_hat": P_NOT_HOME}])
def test_rr_equals_old_arm(new, old, ctx_kw):
    a, b = run(new, ctx=ex.context(**ctx_kw)), run(old, ctx=ex.context(**ctx_kw))
    assert counts(a) == counts(b)
    assert per_record(a) == per_record(b)
    assert [s.model_dump() for s in a.result.segments] == [s.model_dump() for s in b.result.segments]


@pytest.mark.parametrize("at,p_hat,t", [
    (AT_NOT_HOME, P_NOT_HOME, "15:05"),                                                    # release all
    ({"dayType": ["work"], "onCall": [False], "atHome": [True]}, {"atHome": {"true": .95, "false": .05}}, "15:05"),
    ({"dayType": ["work"], "onCall": [False], "atHome": [True, False]}, {"atHome": {"true": .4, "false": .6}}, "15:05"),
    ({"dayType": ["off"], "onCall": [False], "atHome": [False]}, P_NOT_HOME, "15:05"),
    (AT_NOT_HOME, P_NOT_HOME, "17:30"),                                                    # outside 08:00-17:00
    ({"dayType": ["work", "off"], "onCall": [True, False], "atHome": [True, False]}, {}, "15:05"),  # full domain
])
def test_arg_aa_equals_req_x(at, p_hat, t):
    ctx = ex.context(at_access=at, at_access_p_hat=p_hat)
    ta = ex.utc("2026-11-03", t)
    a, b = run("BIND-ARG-AA", ctx=ctx, t_access=ta), run("REQ-X", ctx=ctx, t_access=ta)
    assert [o for _, o in per_record(a)] == [o for _, o in per_record(b)]
    assert counts(a) == counts(b)


# --------------------------------------------------------------------------- what each level reads
def test_athome_read_at_access_vs_record():
    """10:00-10:44 is at home at record time ([True]); at access (15:05) the owner is not at home."""
    recs, truth = ex.records("2026-11-03", "09:00", "15:00")
    home_ids = {rid for rid, v in truth.items() if v}
    ctx = ex.context(at_access=AT_NOT_HOME, at_access_p_hat=P_NOT_HOME)
    for ev in ("ARG", "FRZ"):
        r_out = run(f"BIND-{ev}-RR", recs=recs, ctx=ctx)
        a_out = run(f"BIND-{ev}-AR", recs=recs, ctx=ctx)
        # record time: FRZ leaks nothing; ARG leaks the 15 minutes 10:45-10:59 (arg-max picks "false")
        assert len(home_ids & set(r_out.ids("release"))) == {"FRZ": 0, "ARG": 15}[ev]
        assert home_ids <= set(a_out.ids("release"))          # atHome at access: every minute is released
        assert counts(a_out) == {"release": 360, "redact": 0, "withhold": 0}
    # the other way round: home at access, not at record time
    ctx_home = ex.context(at_access={"dayType": ["work"], "onCall": [False], "atHome": [True]},
                          at_access_p_hat={"atHome": {"true": .95, "false": .05}})
    for ev in ("ARG", "FRZ"):
        assert counts(run(f"BIND-{ev}-AR", recs=recs, ctx=ctx_home))["release"] == 0
        assert counts(run(f"BIND-{ev}-RR", recs=recs, ctx=ctx_home)) == counts(run(f"BIND-{ev}-RR", recs=recs))


def test_others_read_at_access_vs_record():
    """Records are on a work day; at access the day is 'off' and not on call (permit fails)."""
    recs, _ = ex.records("2026-11-03", "09:00", "15:00")
    ctx = ex.context(at_access={"dayType": ["off"], "onCall": [False], "atHome": [False]}, at_access_p_hat=P_NOT_HOME)
    for ev in ("ARG", "FRZ"):
        assert counts(run(f"BIND-{ev}-RA", recs=recs, ctx=ctx))["release"] == 0
        assert counts(run(f"BIND-{ev}-RR", recs=recs, ctx=ctx)) == counts(run(f"BIND-{ev}-RR", recs=recs))
        assert counts(run(f"BIND-{ev}-AA", recs=recs, ctx=ctx))["release"] == 0


def test_minute_read_at_access():
    """Records 09:00-15:00 are inside 08:00-17:00; read at 17:30 the access minute is outside."""
    recs, _ = ex.records("2026-11-03", "09:00", "15:00")
    ctx = ex.context(at_access=AT_NOT_HOME, at_access_p_hat=P_NOT_HOME)
    late = ex.utc("2026-11-03", "17:30")
    assert counts(run("BIND-FRZ-RA", recs=recs, ctx=ctx, t_access=late))["release"] == 0
    assert counts(run("BIND-FRZ-RR", recs=recs, ctx=ctx, t_access=late)) == counts(run("BIND-FRZ-RR", recs=recs))


def test_frozen_athome_at_record_never_leaks():
    """BIND-FRZ-RR / -RA: a minute whose frozen set contains True is never released, whatever the others."""
    recs, truth = ex.records("2026-11-03", "09:00", "15:00")
    maybe_home = {r.record_id for r in recs if True in r.sigma["atHome"]}
    for at in (AT_NOT_HOME, {"dayType": ["off"], "onCall": [True], "atHome": [False]}):
        for t in ("15:05", "17:30", "09:30"):
            ctx = ex.context(at_access=at, at_access_p_hat=P_NOT_HOME)
            for arm in ("BIND-FRZ-RR", "BIND-FRZ-RA"):
                out = run(arm, recs=recs, ctx=ctx, t_access=ex.utc("2026-11-03", t))
                assert not maybe_home & set(out.ids("release")), (arm, at, t)


def test_missing_at_access_key_raises():
    with pytest.raises(ValueError, match="at_access lacks"):
        run("BIND-FRZ-AR", ctx=ex.context(at_access={"dayType": ["work"], "onCall": [False]}))


def test_conflicted_record_still_redacted():
    recs, _ = ex.records("2026-11-03", "09:00", "15:00")
    recs[0].conflicted = True
    ctx = ex.context(at_access=AT_NOT_HOME, at_access_p_hat=P_NOT_HOME)
    out = run("BIND-ARG-AA", recs=recs, ctx=ctx)
    assert out.records[0].outcome == "redact" and out.records[0].via == "conflict"
    assert counts(out)["release"] == 359


# --------------------------------------------------------------------------- PEP and snapshot
pep_mod = pytest.importorskip("test_pep")       # world of tests/test_pep.py (record store, policy store, assembler)


def test_pep_does_not_override_given_at_access():
    pep, _, _ = pep_mod.make(arm="BIND-ARG-AA", decide_kw={"at_access": AT_NOT_HOME, "at_access_p_hat": P_NOT_HOME})

    def boom(req):
        raise AssertionError("_at_access must not be called when decide_kw has at_access")

    pep._at_access = boom
    pep.read(pep_mod.q(t="15:05"))
    assert pep.sink.release[0]["counts"]["release"] == 360


@pytest.mark.parametrize("arm,calls", [("FROZEN", False), ("BIND-FRZ-RR", False), ("BIND-FRZ-AR", True),
                                       ("BIND-ARG-RA", True), ("REQ-X", True)])
def test_pep_fetches_at_access_only_when_needed(arm, calls):
    pep, _, _ = pep_mod.make(arm=arm)
    seen = []
    orig = pep._at_access

    def spy(req):
        seen.append(req.request_id)
        return orig(req)

    pep._at_access = spy
    pep.read(pep_mod.q(t="15:05"))
    assert bool(seen) is calls


@pytest.mark.parametrize("arm,differ", [("FROZEN", False), ("BIND-FRZ-RR", False), ("BIND-ARG-RR", False),
                                        ("BIND-FRZ-AR", True), ("BIND-FRZ-RA", True), ("BIND-FRZ-AA", True),
                                        ("BIND-ARG-AR", True), ("BIND-ARG-RA", True), ("BIND-ARG-AA", True),
                                        ("REQ-X", True)])
def test_snapshot_hash_depends_on_access_minute(arm, differ):
    """phi1 compares no accessMinute, so for FROZEN two access minutes give the same snapshot."""
    pep, _, _ = pep_mod.make(arm=arm)
    r1, r2 = pep_mod.q(t="15:05", rid_="q-a"), pep_mod.q(t="15:06", rid_="q-b")
    s1, s2 = pep._snapshot(r1, pep._gather(r1)), pep._snapshot(r2, pep._gather(r2))
    assert (s1.hash != s2.hash) is differ
    if differ:
        assert s1.valid_until <= ex.utc("2026-11-03", "15:06")


def test_cache_not_reused_across_access_minutes_for_bind_arms():
    pep, _, _ = pep_mod.make(arm="BIND-FRZ-AA")
    pep.read(pep_mod.q(t="15:05"))
    pep.read(pep_mod.q(t=ex.utc("2026-11-03", "15:05") + timedelta(seconds=30), rid_="q-2"))
    pep.read(pep_mod.q(t="15:06", rid_="q-3"))
    assert [e.reason for e in pep.cache_log] == ["miss:new", "hit", "miss:snapshot"]


def test_arm_config_default_is_empty_tuple():
    assert ArmConfig("X").bind_access == ()
