"""Simulated owner (spec 07 §7.3): answer kinds, testimony from true labels, flips, grants, delays, M11."""
from __future__ import annotations

import math
from collections import Counter
from datetime import datetime, timedelta, timezone

import pytest

import running_example as ex
from cpsedge.attacks import build_truth
from cpsedge.contracts import AskTicket
from cpsedge.enterprise_sim import EnterpriseSim
from cpsedge.owner_sim import OwnerSimCfg, SimulatedOwner, truth_from_owner_truth
from cpsedge.policy_store import PolicyStore, verify_grant
from cpsedge.timecore import Interval, format_utc, iter_records, to_local

UTC = timezone.utc
Z = "2026-11-03"
DOMAINS = {"atHome": [True, False], "onCall": [True, False], "dayType": ["work", "off"]}


def truth_fn(start="08:00", end="15:00", unlabelled=()):
    rows = []
    for t in iter_records(Interval(ex.utc(Z, start), ex.utc(Z, end))):
        s, home = ex.athome_set(to_local(t, ex.ZONE).minute)
        rows.append((t, None if hhmm(t) in unlabelled else home, s))
    sim = EnterpriseSim(20261106, {"an": ex.ZONE}, 2026, roster_overrides={"an": []})
    return truth_from_owner_truth(build_truth("an", ex.ZONE, rows, sim))


def hhmm(t):
    m = to_local(t, ex.ZONE).minute
    return f"{m // 60:02d}:{m % 60:02d}"


def ticket(tid="t-9d2e", items=(("10:45", "11:10", ["atHome"]),), owner="an", timeout_s=3600):
    return AskTicket.model_validate({
        "ticket_id": tid, "request_id": "q-7f1c", "owner": owner, "consumer": "binh",
        "policy_versions": ["an/v1#9c1e"], "evidence_snapshot": "snap-41b7",
        "issued_utc": format_utc(ex.utc(Z, "15:05") + timedelta(seconds=10)),
        "items": [{"segment": {"from": format_utc(ex.utc(Z, a)), "to": format_utc(ex.utc(Z, b))}, "ask": ask,
                   "text": "We could not tell whether you were at home."} for a, b, ask in items],
        "options": ["keep_hidden", "release_part", "testimony"], "timeout_s": timeout_s})


def owner(cfg=OwnerSimCfg(), seed=7, **kw):
    return SimulatedOwner("an", kw.pop("truth", None) or truth_fn(), DOMAINS, seed=seed, cfg=cfg, **kw)


ALWAYS_TESTIFY = OwnerSimCfg(p_answer=(1.0, 0.0, 0.0), delay_median_s=60)


# --------------------------------------------------------------------------
def test_q_a_testimony_matches_spec_c8_example():
    """At home 10:45-10:59, not at home 11:00-11:09 -> two runs, as in contract C8."""
    a = owner(ALWAYS_TESTIFY).answer(ticket())
    assert a.answer == "testimony"
    got = [(format_utc(x.from_), format_utc(x.to), x.attr, x.set_) for x in a.testimony]
    assert got == [("2026-11-03T03:45:00Z", "2026-11-03T04:00:00Z", "atHome", [True]),
                   ("2026-11-03T04:00:00Z", "2026-11-03T04:10:00Z", "atHome", [False])]
    assert a.answered_utc > ex.utc(Z, "15:05")


def test_answer_kind_rates():
    o = owner(OwnerSimCfg(delay_median_s=1))
    kinds = Counter(o.kind(f"t-{i}") for i in range(4000))
    assert abs(kinds["testimony"] / 4000 - 0.7) < 0.03
    assert abs(kinds["release_part"] / 4000 - 0.1) < 0.02
    assert abs(kinds["keep_hidden"] / 4000 - 0.2) < 0.025


def test_delay_lognormal_and_timeout():
    o = owner()
    ds = sorted(o.delay_s(f"t-{i}") for i in range(4000))
    assert abs(ds[2000] / 600 - 1) < 0.08                               # median 10 min
    late = sum(d > 3600 for d in ds) / len(ds)
    expect = 1 - 0.5 * (1 + math.erf(math.log(6) / math.sqrt(2)))       # P(Z > ln 6) ~ 0.037
    assert abs(late - expect) < 0.01
    tid = next(f"t-{i}" for i in range(4000) if o.delay_s(f"t-{i}") > 3600)
    assert o.answer(ticket(tid)) is None and o.log[-1]["timed_out"] is True


def test_eta_test_flips_runs():
    o = owner(OwnerSimCfg(p_answer=(1.0, 0.0, 0.0), eta_test=0.10, delay_median_s=60))
    flips = runs = 0
    for i in range(1500):
        a = o.answer(ticket(f"t-{i}"))
        runs += len(a.testimony)
        flips += o.log[-1]["flipped_runs"]
    assert abs(flips / runs - 0.10) < 0.02
    assert owner(ALWAYS_TESTIFY).answer(ticket("t-x")).testimony == owner(ALWAYS_TESTIFY).answer(ticket("t-x")).testimony


def test_attested_attributes_from_m4():
    a = owner(ALWAYS_TESTIFY).answer(ticket(items=(("10:00", "10:30", ["onCall", "dayType"]),)))
    assert [(x.attr, x.set_) for x in a.testimony] == [("onCall", [False]), ("dayType", ["work"])]


def test_unlabelled_minutes_are_skipped_or_kept_hidden():
    t = truth_fn(unlabelled={"10:50", "10:51"})
    a = owner(ALWAYS_TESTIFY, truth=t).answer(ticket())
    spans = [(hhmm(x.from_), hhmm(x.to)) for x in a.testimony]
    assert spans == [("10:45", "10:50"), ("10:52", "11:00"), ("11:00", "11:10")]
    none = truth_fn(unlabelled={f"10:{m:02d}" for m in range(45, 60)} | {f"11:{m:02d}" for m in range(10)})
    assert owner(ALWAYS_TESTIFY, truth=none).answer(ticket()).answer == "keep_hidden"


def test_release_part_grant_is_valid_in_m12():
    o = owner(OwnerSimCfg(p_answer=(0.0, 1.0, 0.0), delay_median_s=60))
    tk = ticket(items=(("10:00", "10:20", ["atHome"]), ("10:45", "11:10", ["atHome"])))
    a = o.answer(tk)
    g = a.grant
    assert a.answer == "release_part" and verify_grant(g, o.public_key_hex)
    assert (g.record_interval.from_, g.record_interval.to) == (ex.utc(Z, "10:45"), ex.utc(Z, "11:10"))   # longest item
    assert g.consumer == "binh" and g.expires_utc == a.answered_utc + timedelta(hours=24)
    ps = PolicyStore(":memory:", ex.SCHEMA, verify_cedar=False)
    o.register(ps, now=ex.utc(Z, "08:00"))
    assert ps.add_grant(g, now=a.answered_utc).accepted


def test_keep_hidden_and_wrong_owner():
    a = owner(OwnerSimCfg(p_answer=(0.0, 0.0, 1.0))).answer(ticket())
    assert a.answer == "keep_hidden" and a.testimony is None and a.grant is None
    with pytest.raises(ValueError):
        owner().answer(ticket(owner="binh"))


def test_bad_config():
    with pytest.raises(ValueError):
        OwnerSimCfg(p_answer=(0.5, 0.5, 0.5))
    with pytest.raises(ValueError):
        OwnerSimCfg(eta_test=1.5)


# --------------------------------------------------------------------------
def test_authoring_questions_m11():
    base = {"role": "supervisor", "dayType": "work", "minute": 600, "onCall": False, "atHome": False,
            "accessMinute": 600}
    o = owner()
    assert o.policy_answer("x1", base, ex.PHI1_IR) == "yes"
    assert o.policy_answer("x2", {**base, "atHome": True}, ex.PHI1_IR) == "no"
    noisy = owner(OwnerSimCfg(eta=0.2, delta=0.1))
    ans = Counter(noisy.policy_answer(f"x{i}", base, ex.PHI1_IR) for i in range(3000))
    assert abs(ans["unknown"] / 3000 - 0.1) < 0.02
    assert abs(ans["no"] / 3000 - 0.9 * 0.2) < 0.025
