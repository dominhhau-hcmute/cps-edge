"""FRESH-VETO respects the owner's testimony (Deviation X4): a model score never overrides the owner."""
from __future__ import annotations

import running_example as ex
from cpsedge.harness.rq1 import set_veto
from test_pep import Z, make, q, rid


class AlwaysUnsure:
    """A REFRESH-ROLL stand-in whose fresh sets are always {true, false}."""

    def roll_state(self, t):
        return "roll-0", {"true": 0.9, "false": 0.8}, {"true": 0.01, "false": 0.05}

    def evidence(self, p_hat, t, request_id, record_id):
        return [True, False]


def test_veto_withholds_then_testimony_lifts_it():
    pep, rs, _ = make(arm="FRESH-VETO")
    req = q("11:10", "11:20", t="11:25")                     # frozen {false}: FROZEN would release all 10
    set_veto(pep, AlwaysUnsure(), req, "atHome")
    r1 = pep.read(req)
    assert len(r1.records) == 0 and r1.pending                 # vetoed: release -> withhold
    rs.as_role("acquisition").refine([rid(Z, f"11:{m}") for m in range(10, 15)], "atHome", [False],
                                     "testimony", "owner")
    set_veto(pep, AlwaysUnsure(), req, "atHome")
    r2 = pep.resolve(req.request_id, ex.utc(Z, "11:40"), prompts=1)
    assert len(r2.records) == 5                                # the owner's word lifts the veto on 11:10-11:14
    assert {x.record_id for x in r2.records} == {rid(Z, f"11:{m}") for m in range(10, 15)}
