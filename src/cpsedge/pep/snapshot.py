"""DecisionSnapshot (spec 06 §M15 step 2, R03).

Every input that can change a decision goes into the snapshot hash:
  policy versions (owner + mandatory), evidence_version and `conflicted` of every record,
  the calibration state (veto arms), consumer identity and roles, the grants in force,
  the values of attested sources, the cell of `accessMinute`, the arm.
`valid_until` is the EARLIEST of: TTL of every fetched value (role from the IdP included),
expiry of every grant in use, the next `accessMinute` boundary compared by a policy, and a cap.
A cached decision is reused only if the current snapshot has the same hash and is still valid.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Optional

from cpsedge.contracts import Request
from cpsedge.pdp.keys import canon, minute_breakpoint_comparisons
from cpsedge.pdp.types import ArmConfig
from cpsedge.timecore import cell_of, cells, format_utc, to_local


@dataclass
class DecisionSnapshot:
    hash: str
    valid_until: datetime
    parts: dict[str, Any] = field(default_factory=dict)
    expiries: dict[str, datetime] = field(default_factory=dict)

    @property
    def id(self) -> str:
        return f"snap-{self.hash[:12]}"


def _sha(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def _floor_minute(t: datetime) -> datetime:
    return t.replace(second=0, microsecond=0)


def next_access_boundary(t_access: datetime, zone: str, breakpoints: list[int]) -> Optional[datetime]:
    """First instant after t_access where `accessMinute` enters another cell (None: no comparison)."""
    if breakpoints == [0, 1440]:
        return None
    cur = to_local(t_access, zone).minute
    nxt = next(b for b in breakpoints if b > cur)
    return _floor_minute(t_access) + timedelta(minutes=nxt - cur)


def build_snapshot(req: Request, g, policies, arm: ArmConfig, *, k_extra=(), calibration_state_id: Optional[str] = None,
                   cap_s: int = 3600) -> DecisionSnapshot:
    """`g`: pdp.gather.Gathered for `req`; `policies`: the PolicyStore."""
    pctx = g.pctx
    bp = cells(minute_breakpoint_comparisons(pctx, k_extra, attr="accessMinute"))
    access = {}
    for a, it in sorted(g.access.items()):
        if a == "accessMinute":
            access[a] = ["cell", cell_of(it.set_[0], bp) if len(it.set_) == 1 else "unknown"]
        else:
            access[a] = [list(canon(it.set_)), it.provenance]
    grant_ids = sorted({r.grant_id for r in g.records if r.grant_id})
    parts: dict[str, Any] = {
        "arm": arm.name,
        "consumer": req.consumer.id, "roles": sorted(req.consumer.roles),
        "owner": req.owner, "stream": req.stream,
        "interval": [format_utc(req.interval.from_), format_utc(req.interval.to)],
        "policies": [pctx.access.version, sorted(pctx.record_versions), [m.version for m in pctx.mandatory]],
        "evidence": _sha([(s.record_id, s.evidence_version, s.conflicted, s.suppressed) for s in g.stored]),
        "context": _sha([(a.record_id, a.conflicted,
                          sorted((k, list(canon(v.set_)), v.provenance) for k, v in a.items.items()))
                         for a in g.assembled]),
        "access": access,
        "grants": grant_ids,
        "calibration": calibration_state_id if arm.veto else None,
        "t_minute": (format_utc(_floor_minute(req.t_access))
                     if arm.mode == "request_time" or arm.bind_access else None),
    }
    exp: dict[str, datetime] = {"cap": req.t_access + timedelta(seconds=cap_s)}
    items = list(g.access.values()) + [it for a in g.assembled for it in a.items.values()]
    for it in items:
        if it.fetched_utc is not None and it.ttl_s is not None:
            t = it.fetched_utc + timedelta(seconds=it.ttl_s)
            key = f"ttl:{it.attr}"
            exp[key] = min(exp.get(key, t), t)
    if grant_ids:
        for gr in policies.grants_for(req.owner, req.t_access, consumer=req.consumer.id, stream=req.stream):
            if gr.grant_id in grant_ids:
                exp[f"grant:{gr.grant_id}"] = gr.expires_utc
    if arm.mode == "request_time" or arm.bind_access:
        exp["t_minute"] = _floor_minute(req.t_access) + timedelta(minutes=1)
    b = next_access_boundary(req.t_access, g.zone, bp)
    if b is not None:
        exp["accessMinute"] = b
    return DecisionSnapshot(_sha(parts), min(exp.values()), parts, exp)


__all__ = ["DecisionSnapshot", "build_snapshot", "next_access_boundary"]
