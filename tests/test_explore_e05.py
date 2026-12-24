"""E05 (exploratory): REFRESH-PIN (pinned 6-hour state) and workload R8 = W3f (spec E05 §7-§8)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

import running_example as ex
from cpsedge.attacks import build_truth
from cpsedge.attacks.r8 import spread_step, w3b_spread
from cpsedge.attacks.w3 import Target
from cpsedge.contracts import Annotation, Consumer, Record
from cpsedge.pdp import ARMS
from cpsedge.predsvc.refresh import RefreshEvidence
from cpsedge.timecore import Interval, format_utc

UTC = timezone.utc
T0 = datetime(2026, 11, 3, 0, 0, tzinfo=UTC)
H = timedelta(hours=1)


def make(mode, q_true_after=0.5, q_true_before=0.9, n_hours=48):
    """Minutes from T0; ACI threshold of class true drops from q_true_before to q_true_after at 07:00 UTC."""
    times = [int((T0 + timedelta(minutes=i)).timestamp()) for i in range(n_hours * 60)]
    q = [{"true": q_true_before if i < 7 * 60 else q_true_after, "false": 0.8} for i in range(len(times))]
    a = [{"true": 0.01, "false": 0.05} for _ in times]
    return RefreshEvidence(mode=mode, times=times, q_rows=q, a_rows=a,
                           cal_sorted={"true": [i / 100 for i in range(100)], "false": [i / 100 for i in range(100)]},
                           seed=7, log=[])


# ------------------------------------------------------------------------------------------- RefreshEvidence pin
def test_arm_registered():
    assert ARMS["REFRESH-PIN"].evidence == "refresh"


def test_pin_boundary():
    r = make("pin")
    assert r.pin_boundary(T0 + timedelta(hours=5, minutes=59)) == (1, int((T0 + 6 * H).timestamp()))
    assert r.pin_boundary(T0 + 6 * H) == (1, int((T0 + 6 * H).timestamp()))          # exactly on a boundary
    assert r.pin_boundary(T0 + timedelta(hours=6, minutes=1)) == (2, int((T0 + 12 * H).timestamp()))
    assert r.pin_boundary(T0) == (0, int(T0.timestamp()))
    assert r.pin_boundary(T0 - H)[0] == 0


@pytest.mark.parametrize("late_h", [6, 13, 30, 47])
def test_pin_uses_first_boundary_after_record_whatever_t_access(late_h):
    """p = 0.4 -> s_true = 0.6: in the set under q_true = 0.9 (state of 06:00), out under 0.5 (12:00 and later)."""
    r = make("pin")
    t_rec = T0 + timedelta(hours=5, minutes=59)
    s = r.set_for(0.4, T0 + late_h * H, "q-1", "rid", t_record=t_rec)
    assert True in s
    assert r.log[-1]["state_id"] == "pin-1"
    roll = make("roll").set_for(0.4, T0 + late_h * H, "q-1", "rid")
    assert (True in roll) is (late_h < 12)


def test_pin_after_drop():
    r = make("pin")
    assert True not in r.set_for(0.4, T0 + 30 * H, "q-1", "rid", t_record=T0 + timedelta(hours=6, minutes=1))
    assert r.log[-1]["state_id"] == "pin-2"


def test_pin_needs_t_record():
    with pytest.raises(ValueError):
        make("pin").set_for(0.4, T0 + 10 * H, "q-1", "rid")


@pytest.mark.parametrize("mode", ["roll", "rand"])
def test_roll_rand_ignore_t_record(mode):
    a, b = make(mode), make(mode)
    for h in (1, 6, 7, 12, 20, 40):
        for p in (0.03, 0.4, 0.6, 0.97):
            ta = T0 + h * H
            assert a.set_for(p, ta, f"q-{h}", "r") == b.set_for(p, ta, f"q-{h}", "r", t_record=T0 + 3 * H)
    assert a.log == b.log


def test_pin_evidence_none_without_scores():
    r = make("pin")
    assert r.evidence({}, T0 + 10 * H, "q", "x", t_record=T0) is None


# ------------------------------------------------------------------------------------------- assemble_records
test_pep = pytest.importorskip("test_pep")


def _world():
    """Records 09:00-09:15 local (02:00-02:15 UTC) with frozen set [False]; one record (09:10) without scores."""
    from cpsedge.record_store import RecordStore
    from cpsedge.contracts.records import record_id_of
    rs = RecordStore(":memory:", ex.SCHEMA, test_pep.SOURCES, role="admin")
    items = []
    for k in range(15):
        t = ex.utc(test_pep.Z, "09:00") + timedelta(minutes=k)
        r = record_id_of("an", "location", t)
        rec = Record.model_validate({"record_id": r, "owner": "an", "stream": "location", "t_utc": format_utc(t),
                                     "payload": {"lat": 10.78, "lon": 106.70}})
        ann = Annotation.model_validate({
            "record_id": r, "attr": "atHome", "set": [False], "provenance": "estimated", "method": "mondrian",
            "eps": {"true": 0.01, "false": 0.05}, "q_hat": {"true": 0.93, "false": 0.80},
            "model": "predsvc-test/an", "created_utc": format_utc(t)})
        items.append((rec, [ann], None if k == 10 else ex.scores([False])))
    rs.as_role("device").put_many(items)
    pep, _, _ = test_pep.make(arm="REFRESH-PIN", store=rs)
    # q_true = 0.99 everywhere: p = 0.03 -> s_true = 0.97 <= 0.99 -> the pinned set is [True, False] (frozen is [False])
    rx = make("pin", q_true_after=0.99, q_true_before=0.99)
    pep.assembler.refresh = {"REFRESH-PIN": rx}
    return pep, rs, rx


def _assemble(pep, rs, t_local):
    q = test_pep.q(start="09:00", end="09:15", t=t_local)
    recs = rs.as_role("pdp").query("an", "location", Interval(q.interval.from_, q.interval.to))
    return pep.assembler.assemble_records(q, recs, "REFRESH-PIN")


def test_assemble_pin_before_boundary_uses_frozen_and_logs():
    pep, rs, rx = _world()
    out = _assemble(pep, rs, "12:59")                         # 05:59 UTC < pinned boundary 06:00 UTC
    assert all(list(a.items["atHome"].set_) == [False] for a in out)
    assert len(rx.log) == 15 and {e["state_id"] for e in rx.log} == {"pin-frozen"}
    assert all(e["set"] == [False] for e in rx.log)


def test_assemble_pin_at_boundary_uses_pinned_state():
    pep, rs, rx = _world()
    out = _assemble(pep, rs, "13:00")                         # 06:00 UTC = pinned boundary
    by_t = {a.t_utc.minute: a for a in out}
    assert sorted(by_t[0].items["atHome"].set_) == [False, True]
    assert {e["state_id"] for e in rx.log} == {"pin-1"} and len(rx.log) == 14
    # record without scores after the boundary: none_item (full domain), not the frozen set
    nos = by_t[10].items["atHome"]
    assert nos.provenance == "none" and sorted(nos.set_) == [False, True]


def test_assemble_roll_unchanged_by_pin_code():
    pep, rs, _ = _world()
    rr = make("roll", q_true_after=0.99, q_true_before=0.99)
    pep.assembler.refresh = {"REFRESH-ROLL": rr}
    q = test_pep.q(start="09:00", end="09:15", t="12:59")
    recs = rs.as_role("pdp").query("an", "location", Interval(q.interval.from_, q.interval.to))
    out = pep.assembler.assemble_records(q, recs, "REFRESH-ROLL")
    assert {e["state_id"] for e in rr.log} == {"roll-0"}
    assert sorted(out[0].items["atHome"].set_) == [False, True]


# ------------------------------------------------------------------------------------------- w3b_spread
class FakeSim:
    def hr_calendar(self, owner, d):
        return "work"

    def on_call(self, owner, t):
        return False


def _truth(n_minutes):
    rows = [(T0 + timedelta(minutes=i), False, [False]) for i in range(n_minutes)]
    return build_truth("o", "Asia/Ho_Chi_Minh", rows, FakeSim())


def test_w3b_spread():
    tr = _truth(3 * 24 * 60)                                   # window [T0, T0 + 72 h)
    c = Consumer(id="o-sup", roles=["supervisor"])
    tg = [Target(T0 + 2 * H, T0 + 2 * H + timedelta(minutes=15), c, True),
          Target(T0 + 40 * H, T0 + 40 * H + timedelta(minutes=15), c, False),
          Target(T0 + 72 * H - timedelta(minutes=15), T0 + 72 * H, c, True)]   # at the very end: step 0
    reqs = w3b_spread(tr, tg, R=8)
    assert len(reqs) == 24 and len({q.request_id for q in reqs}) == 24
    assert all(q.workload.id == "W3f" and q.workload.attacker == "repeat_spread_R8" for q in reqs)
    for j, t in enumerate(tg):
        mine = reqs[8 * j: 8 * j + 8]
        assert [q.workload.repeat_index for q in mine] == list(range(8))
        step = max(tr.window[1] - t.end - timedelta(minutes=5), timedelta(0)) / 8
        assert step == spread_step(tr, t, 8)
        for k, q in enumerate(mine):
            want = (t.end + timedelta(minutes=5) + k * step).replace(microsecond=0)
            assert q.t_access == want
            assert q.interval.from_ == t.start and q.interval.to == t.end
    assert spread_step(tr, tg[2], 8) == timedelta(0)
    assert len({q.t_access for q in reqs[16:]}) == 1
    assert spread_step(tr, tg[0], 8) != spread_step(tr, tg[1], 8)


def test_w3b_spread_first_request_equals_w3b_r1():
    from cpsedge.attacks.w3 import w3b
    tr = _truth(2 * 24 * 60)
    c = Consumer(id="o-sup", roles=["supervisor"])
    tg = [Target(T0 + 3 * H, T0 + 3 * H + timedelta(minutes=15), c, True)]
    assert w3b_spread(tr, tg)[0].t_access == w3b(tr, tg, 1)[0].t_access
