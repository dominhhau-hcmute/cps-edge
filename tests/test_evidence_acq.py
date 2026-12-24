"""M14 evidence_acq (spec 06 §M14): q_A (owner testimony), q_B (roster retry, no ticket), every answer
branch, timeout, STALE_TICKET, conflicting testimony, daily budget, strategies."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from importlib.util import find_spec

import pytest

import running_example as ex
from cpsedge.attacks import build_truth
from cpsedge.compiler import PolicyIR, Rule
from cpsedge.context import ContextAssembler
from cpsedge.contracts import Answer, load_sources
from cpsedge.enterprise_sim import EnterpriseSim, OutageInterval, OutageModel
from cpsedge.evidence_acq import AcqConfig, Acquirer
from cpsedge.owner_sim import OwnerSimCfg, SimulatedOwner, truth_from_owner_truth
from cpsedge.pep import PEP
from cpsedge.policy_store import PolicyStore, make_artifact
from cpsedge.record_store import RecordStore
from cpsedge.timecore import Interval, format_utc, iter_records, to_local
from test_pep import fill, q, rid

UTC = timezone.utc
HAS_CEDAR = find_spec("cedarpy") is not None
SOURCES = load_sources("schema/sources.yaml")
Z = "2026-11-03"
SAT = "2026-11-07"
DOMAINS = {"atHome": [True, False], "onCall": [True, False], "dayType": ["work", "off"]}
ROSTER = [Interval(ex.utc(SAT, "18:00"), ex.utc(SAT, "22:00"))]


def v1():
    return make_artifact("an", 1, datetime(2026, 11, 1, tzinfo=UTC), ex.PHI1_CEDAR, ex.SCHEMA,
                         ir=None if HAS_CEDAR else ex.PHI1_IR)


def world(days=((Z, "08:00", "15:00", None),), outages=None, roster=ROSTER, owner_cfg=OwnerSimCfg(),
          acq=AcqConfig(), seed=7):
    rs = RecordStore(":memory:", ex.SCHEMA, SOURCES, role="admin")
    rows = []
    for day, a, b, athome in days:
        fill(rs, day, a, b, athome=athome)
        for t in iter_records(Interval(ex.utc(day, a), ex.utc(day, b))):
            s, home = ex.athome_set(to_local(t, ex.ZONE).minute)
            if athome is not None:
                s, home = list(athome), athome == [True]
            rows.append((t, home, s))
    ps = PolicyStore(":memory:", ex.SCHEMA, verify_cedar=False)
    ps.add_version("an", v1())
    ent = EnterpriseSim(20261106, {"an": ex.ZONE}, 2026, outages=outages or OutageModel.none(),
                        roster_overrides={"an": roster})
    pep = PEP(rs.as_role("pdp"), ContextAssembler(ent, ex.SCHEMA, SOURCES), ps, ex.SCHEMA)
    truth = truth_from_owner_truth(build_truth("an", ex.ZONE, rows, ent.with_outages(OutageModel.none())))
    owner = SimulatedOwner("an", truth, DOMAINS, seed=seed, cfg=owner_cfg)
    owner.register(ps, now=datetime(2026, 11, 1, tzinfo=UTC))
    a = Acquirer(pep, {"an": owner}, rs.as_role("acquisition"), ps, SOURCES, acq)
    return pep, a, rs, ps, owner


TESTIFY = OwnerSimCfg(p_answer=(1.0, 0.0, 0.0), delay_median_s=600, delay_sigma=0.01)
GRANT = OwnerSimCfg(p_answer=(0.0, 1.0, 0.0), delay_median_s=600, delay_sigma=0.01)
HIDE = OwnerSimCfg(p_answer=(0.0, 0.0, 1.0), delay_median_s=600, delay_sigma=0.01)


# --------------------------------------------------------------------------
# q_A: {atHome} has only the owner as source -> one ticket -> testimony -> 15 redact, 10 release
# --------------------------------------------------------------------------
def test_q_a_ticket_and_testimony():
    pep, a, _, _, _ = world(owner_cfg=TESTIFY)
    pep.read(q())
    res = a.handle("q-7f1c")
    assert res.prompts == 1 and res.machine_polls == 0 and len(res.tickets) == 1
    tk = res.tickets[0]
    assert [i.ask for i in tk.items] == [["atHome"]] * len(tk.items)
    assert tk.items[0].segment.from_ == ex.utc(Z, "10:45") and tk.items[-1].segment.to == ex.utc(Z, "11:10")
    assert tk.policy_versions[0].startswith("an/v1#") and tk.evidence_snapshot.startswith("snap-")
    fr = pep.close("q-7f1c", res.t_end)
    assert fr.returned_count == 300 and fr.prompts == 1
    rows = res.rows
    assert all(r["resolved_by"] == "owner_testimony" and r["machine_tried"] == [] for r in rows)
    assert sum(r["outcome_after"]["release"] for r in rows) == 10
    assert sum(r["outcome_after"]["redact"] for r in rows) == 15
    assert all(abs(r["t_resolved_s"] - 610) < 5 for r in rows)                    # 10 s issue + ~600 s delay


# --------------------------------------------------------------------------
# q_B: roster down at t_access, back one minute later -> machine retry resolves, no ticket
# --------------------------------------------------------------------------
Q_B = dict(day=SAT, start="19:00", end="20:00")


def _qb(acq=AcqConfig(), owner_cfg=TESTIFY, outage_end="20:06", roster=ROSTER):
    down = OutageModel.from_intervals([OutageInterval("roster", ex.utc(SAT, "20:00"), ex.utc(SAT, outage_end),
                                                      status="timeout")])
    pep, a, rs, ps, o = world(days=((SAT, "19:00", "20:00", [False]),), outages=down, owner_cfg=owner_cfg,
                              acq=acq, roster=roster)
    pep.read(q("19:00", "20:00", t="20:05", day=SAT))
    return pep, a


def test_q_b_machine_retry_no_ticket():
    pep, a = _qb()
    assert len(pep.requests["q-7f1c"].pending) == 60
    res = a.handle("q-7f1c")
    assert res.prompts == 0 and res.machine_polls == 1 and res.tickets == []
    assert all(r["resolved_by"] == "machine" and r["machine_tried"] == ["roster"] for r in res.rows)
    assert pep.close("q-7f1c", res.t_end).returned_count == 60
    assert pep.close("q-7f1c", res.t_end).machine_resolved_segments >= 1


def test_q_b_long_outage_falls_back_to_owner():
    pep, a = _qb(outage_end="21:00")
    res = a.handle("q-7f1c")
    assert res.machine_polls == 2 and res.prompts == 1                            # retries 2, then the owner
    assert res.tickets[0].items[0].ask == ["onCall"]
    assert pep.close("q-7f1c", res.t_end).returned_count == 60                    # owner: on call (roster truth)


def test_strategy_min_skips_machine_all_asks_every_unknown():
    pep, a = _qb(acq=AcqConfig(strategy="MIN"))
    res = a.handle("q-7f1c")
    assert res.machine_polls == 0 and res.prompts == 1 and res.tickets[0].items[0].ask == ["onCall"]
    pep2, a2 = _qb(acq=AcqConfig(strategy="ALL"))
    res2 = a2.handle("q-7f1c")
    assert res2.machine_polls == 0 and res2.tickets[0].items[0].ask == ["onCall"]


# --------------------------------------------------------------------------
# Other answer branches
# --------------------------------------------------------------------------
def test_keep_hidden_and_timeout():
    pep, a, _, _, _ = world(owner_cfg=HIDE)
    pep.read(q())
    res = a.handle("q-7f1c")
    assert {r["resolved_by"] for r in res.rows} == {"keep_hidden"}
    assert pep.close("q-7f1c", res.t_end).returned_count == 290
    pep2, a2, _, _, _ = world(owner_cfg=TESTIFY, acq=AcqConfig(theta_s=60))      # delay 600 s > theta
    pep2.read(q())
    res2 = a2.handle("q-7f1c")
    assert res2.answers == [None] and {r["resolved_by"] for r in res2.rows} == {"timeout"}
    assert res2.t_end == res2.tickets[0].issued_utc + timedelta(seconds=60)
    assert pep2.close("q-7f1c", res2.t_end).returned_count == 290


def test_release_part_grant_beats_own_policy():
    pep, a, _, ps, _ = world(owner_cfg=GRANT)
    pep.read(q())
    res = a.handle("q-7f1c")
    assert {r["resolved_by"] for r in res.rows} == {"owner_grant"}
    assert ps.grants_for("an", res.t_end, consumer="binh")
    assert pep.close("q-7f1c", res.t_end).returned_count == 315                  # all 25, home minutes included


@pytest.mark.skipif(find_spec("z3") is None, reason="z3 needed to add a second policy version")
def test_stale_ticket_reasks():
    pep, a, _, ps, _ = world(owner_cfg=GRANT)
    pep.read(q())
    lunch = Rule("policy2", "forbid", {"op": "const", "val": True},
                 {"op": "and", "args": [{"op": "cmp", "attr": "minute", "rel": ">=", "val": 720},
                                        {"op": "cmp", "attr": "minute", "rel": "<", "val": 780}]}, action="read")
    v2 = make_artifact("an", 2, ex.utc(Z, "15:10"), "// v2", ex.SCHEMA, ir=PolicyIR(ex.PHI1_IR.rules + (lunch,)))
    ps.add_version("an", v2)                                         # after the ticket (15:05:10), before the answer
    res = a.handle("q-7f1c")
    assert res.stale == 1 and len(res.tickets) == 2 and res.prompts == 2
    assert res.tickets[1].policy_versions[0].startswith("an/v2#")
    assert any(e.get("event") == "STALE_TICKET" for e in a.log)
    assert {r["resolved_by"] for r in res.rows} == {"owner_grant"}


def test_conflicting_testimony_marks_conflicted():
    pep, a, rs, _, _ = world()
    ans = Answer.model_validate({"ticket_id": "t-x", "answer": "testimony", "answered_utc": "2026-11-03T08:20:00Z",
                                 "testimony": [{"attr": "atHome", "from": format_utc(ex.utc(Z, "10:00")),
                                                "to": format_utc(ex.utc(Z, "10:05")), "set": [False]}]})
    a._testimony(q(), ans)                                           # frozen {true}, owner says {false}
    st = {s.record_id: s for s in rs.as_role("pdp").query("an", "location",
                                                            Interval(ex.utc(Z, "10:00"), ex.utc(Z, "10:05")))}
    assert all(s.conflicted for s in st.values()) and len(st) == 5


def test_eta_test_wrong_testimony_passes_the_subset_check():
    """Assumption 1 violated: frozen {T, F}, false testimony {false} for home minutes -> wrongly released."""
    pep, a, _, _, _ = world(owner_cfg=OwnerSimCfg(p_answer=(1.0, 0.0, 0.0), eta_test=1.0, delay_median_s=600,
                                                 delay_sigma=0.01))
    pep.read(q())
    res = a.handle("q-7f1c")
    fr = pep.close("q-7f1c", res.t_end)
    home_released = {rid(Z, f"10:{m:02d}") for m in range(45, 60)} & set(fr.returned_record_ids)
    assert len(home_released) == 15                                   # every home minute of 10:45-10:59


def test_daily_budget_defers_to_next_digest():
    pep, a, _, _, _ = world(owner_cfg=TESTIFY, acq=AcqConfig(budget_per_day=1))
    pep.read(q(rid_="q-1"))
    pep.read(q(rid_="q-2", t="15:06"))
    r1, r2 = a.handle("q-1"), a.handle("q-2")
    assert to_local(r1.tickets[0].issued_utc, ex.ZONE).date.isoformat() == Z
    t2 = r2.tickets[0].issued_utc
    assert to_local(t2, ex.ZONE).date.isoformat() == "2026-11-04" and to_local(t2, ex.ZONE).minute == 480


def test_acquisition_jsonl(tmp_path):
    pep, a, _, _, _ = world(owner_cfg=TESTIFY)
    pep.read(q())
    a.handle("q-7f1c")
    p = a.write_jsonl(tmp_path / "raw" / "acquisition.jsonl")
    import json

    rows = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()]
    assert rows and {"request_id", "segment", "deciding_set", "machine_tried", "resolved_by", "prompt_id",
                     "t_resolved_s", "outcome_after"} <= set(rows[0])


def test_bad_strategy():
    with pytest.raises(ValueError):
        AcqConfig(strategy="RANDOM")
