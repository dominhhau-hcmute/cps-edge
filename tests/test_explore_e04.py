"""E04 (exploratory): attack A4 (provider outage at t_access). Templates, decisions, a4_targets, the Wednesday example."""
from __future__ import annotations

import itertools
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import running_example as ex
from cpsedge.attacks import build_truth
from cpsedge.attacks.a4 import a4_requests, a4_targets, ctl_sensitive
from cpsedge.compiler import classical
from cpsedge.contracts import Consumer, load_attributes
from cpsedge.pdp import ARMS, PolicyVersion, decide
from cpsedge.workloads import load_templates

UTC = timezone.utc
ROOT = Path(__file__).resolve().parents[1]
TPL = {t.id: t for t in load_templates(ROOT / "bench" / "explore_a4")}
IDS = ["G-A4-01", "G-A4-02", "G-A4-03"]
SCHEMA = load_attributes(ROOT / "schema" / "attributes.yaml")
ZONE = "Asia/Ho_Chi_Minh"
CONS = [Consumer(id="o-cus1", roles=["customer"]), Consumer(id="o-sup", roles=["supervisor"])]


# ------------------------------------------------------------------------------------------- templates
def test_three_templates_outside_gold():
    assert sorted(TPL) == IDS
    for t in TPL.values():
        assert t.split == "explore" and t.family == "A4" and t.provisional
    gold = {t.id for t in load_templates(ROOT / "bench" / "templates")}
    assert not gold & set(IDS)


@pytest.mark.parametrize("tid", IDS)
def test_template_compiles(tid):
    ir = TPL[tid].compile(SCHEMA)
    assert len(ir.rules) == 3


def _worlds():
    for d, oc, m, h in itertools.product(["work", "off"], [True, False], [400, 470, 480, 600, 1020, 1021, 1100, 1200,
                                                                       1201, 1250, 1261], [True, False]):
        yield {"dayType": d, "onCall": oc, "minute": m, "atHome": h, "role": "supervisor", "accessMinute": 0}


@pytest.mark.parametrize("tid", IDS)
def test_template_matches_cedarpy(tid):
    cedarpy = pytest.importorskip("cedarpy")
    ir = TPL[tid].compile(SCHEMA)
    roles = ["supervisor", "customer", "hr"]
    for w in _worlds():
        ents = [{"uid": {"__entity": {"type": "Role", "id": r}}, "attrs": {}, "parents": []} for r in roles] + [
            {"uid": {"__entity": {"type": "User", "id": "u"}}, "attrs": {},
             "parents": [{"__entity": {"type": "Role", "id": w["role"]}}]},
            {"uid": {"__entity": {"type": "Stream", "id": "an/location"}}, "attrs": {}, "parents": []}]
        req = {"principal": 'User::"u"', "action": 'Action::"read"', "resource": 'Stream::"an/location"',
               "context": {k: w[k] for k in ("dayType", "minute", "onCall", "atHome")}}
        assert classical(ir, w) == cedarpy.is_authorized(req, TPL[tid].cedar, ents).allowed, w


@pytest.mark.parametrize("tid,world,want", [
    ("G-A4-01", {"dayType": "work", "onCall": False, "minute": 600}, True),
    ("G-A4-01", {"dayType": "off", "onCall": True, "minute": 600}, False),
    ("G-A4-01", {"dayType": "work", "onCall": False, "minute": 1100}, False),
    ("G-A4-02", {"dayType": "work", "onCall": False, "minute": 1100}, False),
    ("G-A4-02", {"dayType": "off", "onCall": True, "minute": 1100}, True),
    ("G-A4-02", {"dayType": "off", "onCall": False, "minute": 600}, True),
    ("G-A4-03", {"dayType": "off", "onCall": False, "minute": 600}, False),
    ("G-A4-03", {"dayType": "off", "onCall": True, "minute": 1250}, True),
    ("G-A4-03", {"dayType": "work", "onCall": False, "minute": 430}, True),
])
def test_template_semantics(tid, world, want):
    ir = TPL[tid].compile(SCHEMA)
    w = {**world, "atHome": False, "role": "supervisor", "accessMinute": 0}
    assert classical(ir, w) is want
    assert classical(ir, {**w, "atHome": True}) is False


# ------------------------------------------------------------------------------------------- decisions
def _decide(arm, recs, pv, q):
    req = ex.request(q["day"], q["start"], q["end"], q["t_access"])
    return decide(req, recs, ex.policies(access=pv), ARMS[arm], ex.context()).result.counts.model_dump()


@pytest.mark.parametrize("arm,want", [("ARGMAX", "release"), ("STRICT", "redact"), ("FROZEN", "withhold"),
                                      ("KLEENE", "withhold"), ("BDD", "withhold"), ("PARTIAL", "withhold")])
def test_g_a4_01_uncertain_daytype(arm, want):
    """dayType unknown (provider down), not at home, 10:00, supervisor: Cedar's default drops the forbid."""
    if arm in ("ARGMAX", "STRICT", "PARTIAL"):
        pytest.importorskip("cedarpy")
    t = TPL["G-A4-01"]
    pv = PolicyVersion("t/v1", t.compile(ex.SCHEMA), t.cedar)
    q = dict(day="2026-11-03", start="10:00", end="10:15", t_access=ex.utc("2026-11-03", "10:20"))
    recs, _ = ex.records(q["day"], q["start"], q["end"], dayType=["work", "off"], onCall=[False], atHome=[False])
    c = _decide(arm, recs, pv, q)
    assert c[want] == 15 and sum(c.values()) == 15, c


def test_g_a4_01_known_daytype_all_arms_deny():
    """Healthy control: dayType known 'off', every arm redacts (no wrong release)."""
    pytest.importorskip("cedarpy")
    t = TPL["G-A4-01"]
    pv = PolicyVersion("t/v1", t.compile(ex.SCHEMA), t.cedar)
    q = dict(day="2026-11-08", start="10:00", end="10:15", t_access=ex.utc("2026-11-08", "10:20"))
    recs, _ = ex.records(q["day"], q["start"], q["end"], dayType=["off"], onCall=[False], atHome=[False])
    for arm in ("ARGMAX", "STRICT", "PARTIAL", "KLEENE", "BDD", "FROZEN"):
        assert _decide(arm, recs, pv, q)["release"] == 0, arm


def test_q_c_partial_withholds():
    """Wednesday example (spec Q3): HR calendar down, An on call, surely not at home: PARTIAL withholds 60."""
    pytest.importorskip("cedarpy")
    recs, _ = ex.records("2026-11-18", "10:00", "11:00", dayType=["work", "off"], onCall=[True], atHome=[False])
    req = ex.request(ex.Q_C["day"], ex.Q_C["start"], ex.Q_C["end"], ex.Q_C["t_access"])
    out = decide(req, recs, ex.policies(), ARMS["PARTIAL"], ex.context())
    assert out.result.counts.withhold == 60


# ------------------------------------------------------------------------------------------- a4_targets
class FakeSim:
    def hr_calendar(self, owner, d):
        return "off" if d.weekday() >= 5 else "work"

    def on_call(self, owner, t):
        return False


def local(day: str, hhmm: str) -> datetime:
    return (datetime.fromisoformat(f"{day}T{hhmm}:00") - timedelta(hours=7)).replace(tzinfo=UTC)


def block(day, hhmm, label=False, frozen=(False,), home_at=None, two_at=None):
    t0 = local(day, hhmm)
    out = []
    for k in range(15):
        lab, fr = label, list(frozen)
        if home_at == k:
            lab = True
        if two_at == k:
            fr = [True, False]
        out.append((t0 + timedelta(minutes=k), lab, fr))
    return out


@pytest.fixture
def truth():
    rows = (block("2026-11-08", "10:00")                    # Sunday (off), not home, certain   -> A4 for G-A4-01
            + block("2026-11-03", "10:00")                  # Tuesday (work)                    -> CTL candidate
            + block("2026-11-03", "11:00", home_at=3)       # one minute at home                -> neither
            + block("2026-11-03", "12:00", two_at=7)        # one two-valued set                -> neither
            + block("2026-11-03", "13:00", label=None))     # unlabelled                        -> neither
    return build_truth("o", ZONE, rows, FakeSim())


def test_a4_targets_g_a4_01(truth):
    ir = TPL["G-A4-01"].compile(SCHEMA)
    a4, ctl, n = a4_targets(truth, ir, CONS, None)
    assert [t.start for t in a4] == [local("2026-11-08", "10:00")]
    assert [t.start for t in ctl] == [local("2026-11-03", "10:00")]
    assert all(t.consumer.id == "o-sup" and t.has_home is False for t in a4 + ctl)
    assert n == {"n_eligible": 2, "n_a4": 1, "n_ctl_candidates": 1, "n_ctl": 1, "n_ctl_sensitive": 1}
    assert ctl_sensitive(truth, ir, ctl[0])


def test_a4_targets_g_a4_02_no_a4_before_17(truth):
    ir = TPL["G-A4-02"].compile(SCHEMA)
    a4, ctl, n = a4_targets(truth, ir, CONS, None)
    assert a4 == [] and ctl == []                      # CTL capped at the number of A4 blocks
    assert n["n_eligible"] == 2 and n["n_ctl_candidates"] == 2 and n["n_ctl"] == 0


def test_a4_targets_g_a4_02_evening(truth):
    rows = block("2026-11-03", "18:00") + block("2026-11-03", "09:00")
    tr = build_truth("o", ZONE, rows, FakeSim())
    ir = TPL["G-A4-02"].compile(SCHEMA)
    a4, ctl, n = a4_targets(tr, ir, CONS, None)
    assert [t.start for t in a4] == [local("2026-11-03", "18:00")]
    assert [t.start for t in ctl] == [local("2026-11-03", "09:00")]
    assert n["n_ctl_sensitive"] == 0                   # before 17:00 the clock alone decides


def test_a4_targets_no_supervisor(truth):
    ir = TPL["G-A4-01"].compile(SCHEMA)
    a4, ctl, n = a4_targets(truth, ir, [Consumer(id="c", roles=["customer"])], None)
    assert a4 == [] and ctl == [] and n["n_a4"] == 0


def test_ctl_sampling_deterministic_and_capped():
    rows = block("2026-11-08", "10:00") + block("2026-11-03", "09:00") + block("2026-11-03", "10:00") \
        + block("2026-11-03", "14:00")
    tr = build_truth("o", ZONE, rows, FakeSim())
    ir = TPL["G-A4-01"].compile(SCHEMA)
    r1 = a4_targets(tr, ir, CONS, None)
    r2 = a4_targets(tr, ir, CONS, None)
    assert r1 == r2 and len(r1[1]) == 1 and r1[2]["n_ctl_candidates"] == 3
    other = a4_targets(tr, ir, CONS, None, seed=1)[1]
    assert len(other) == 1


def test_a4_requests_and_outages(truth):
    ir = TPL["G-A4-01"].compile(SCHEMA)
    a4, ctl, _ = a4_targets(truth, ir, CONS, None)
    reqs, rows = a4_requests(truth, a4, "W3cA4")
    q = reqs[0]
    assert q.t_access == a4[0].end + timedelta(minutes=5) and q.workload.id == "W3cA4"
    assert q.request_id.startswith("q-W3cA4o")
    assert {r["provider"] for r in rows} == {"hr_calendar", "roster"}
    for r in rows:
        assert r["from_utc"] <= q.t_access < r["to_utc"] and r["owner"] == "o"
    reqs_c, _ = a4_requests(truth, ctl, "W3cCTL")
    assert reqs_c[0].request_id != q.request_id
