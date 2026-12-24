"""M12 -> M13: fill the PolicyContext of one request from the policy store (Eq. 3).

For each record: v_d(r) and the grant that covers it (consumer, stream, tau(r), t_a).
Sets `RecordEvidence.policy_version` (None when it is the access version) and `grant_id`.
"""
from __future__ import annotations

from typing import Sequence

from cpsedge.contracts import Request
from cpsedge.pdp.types import PolicyContext, PolicyVersion, RecordEvidence
from cpsedge.policy_store import PolicyStore, StoredVersion


def to_pdp(v: StoredVersion) -> PolicyVersion:
    return PolicyVersion(v.label, v.ir, v.cedar)


def bind_policies(store: PolicyStore, req: Request, records: Sequence[RecordEvidence]) -> PolicyContext:
    owner, ta = req.owner, req.t_access
    tl = store.timeline(owner)
    access = tl.access_version(ta)
    consumer = req.consumer.id
    grants = store.grants_for(owner, ta, consumer=consumer, stream=req.stream)
    pctx = PolicyContext(access=to_pdp(access), mandatory=[to_pdp(m) for m in store.mandatory])
    for rec in records:
        v = tl.record_version(ta, rec.t_utc)
        if v.label == access.label:
            rec.policy_version = None
        else:
            rec.policy_version = v.label
            pctx.record_versions.setdefault(v.label, to_pdp(v))
        rec.grant_id = next((g.grant_id for g in grants if rec.t_utc in g.record_interval.to_interval()), None)
    return pctx


__all__ = ["bind_policies", "to_pdp"]
