"""M15 PEP: the only read path (spec 06 §M15), in-process mode.

    pep = PEP(records_pdp, assembler, policies, schema, arm="FROZEN")
    r1 = pep.read(req)                 # C10: released records, unavailable spans, pending flag
    r2 = pep.poll(req.request_id, t)   # withheld records re-evaluated under the CURRENT snapshot
    f  = pep.close(req.request_id, t)  # C11 FinalReturn: what was really returned

Withheld records stay pending until they are resolved (a later poll releases or redacts them)
or the request closes (expired hold). Records already returned are never taken back.
Redacted records are final. Release and exposure metrics are computed from C11 only.
The consumer is the one in `req` (in-process mode trusts the harness; service mode adds tokens).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Optional

from cpsedge.contracts import FinalReturn, PEPResponse, Request
from cpsedge.pdp import ARMS, decide  # noqa: F401
from cpsedge.pdp.types import arm_config
from cpsedge.pdp.gather import Gathered, gather
from cpsedge.pdp.types import ArmConfig, PdpOutput
from cpsedge.pep.gap import GapShaping, spans_missing
from cpsedge.pep.sink import MemorySink
from cpsedge.pep.snapshot import DecisionSnapshot, build_snapshot
from cpsedge.timecore import format_utc


@dataclass
class _Cached:
    snapshot: DecisionSnapshot
    outcomes: dict[str, str]          # record_id -> outcome
    result: object                    # ReleaseResult


@dataclass
class RequestState:
    req: Request
    payload: dict[str, tuple[datetime, dict]] = field(default_factory=dict)   # record_id -> (t, payload)
    released: set[str] = field(default_factory=set)
    pending: set[str] = field(default_factory=set)
    redacted: set[str] = field(default_factory=set)
    returned: list[str] = field(default_factory=list)                         # in return order
    machine_resolved_segments: int = 0
    last_resolution: Optional[datetime] = None
    prompts: int = 0
    expired: set[str] = field(default_factory=set)                            # holds that ran out at close
    segments: list = field(default_factory=list)                              # latest withhold segments (C5)
    policy_versions: list = field(default_factory=list)                       # access + record labels (C5)
    evidence_snapshot: Optional[str] = None
    closed: bool = False
    cache_hit: bool = False
    final_written: bool = False


@dataclass
class CacheEvent:
    request_id: str
    hit: bool
    reason: str                        # "hit" | "miss:new" | "miss:snapshot" | "miss:expired"
    snapshot: str


class PEP:
    def __init__(self, records_pdp, assembler, policies, schema, *, arm: str | ArmConfig = "FROZEN",
                 gap: GapShaping = GapShaping(), sink=None, decide_kw: Optional[dict] = None,
                 calibration_state_id: Optional[str] = None, cache: bool = True, cap_s: int = 3600,
                 period_s: int = 60, audit=None):
        self.store = records_pdp
        self.assembler = assembler
        self.policies = policies
        self.schema = schema
        self.arm = arm_config(arm) if isinstance(arm, str) else arm
        self.gap = gap
        self.sink = sink if sink is not None else MemorySink()
        self.decide_kw = dict(decide_kw or {})
        self.calibration_state_id = calibration_state_id
        self.use_cache = cache
        self.cap_s = cap_s
        self.period_s = period_s
        self._cache: dict[tuple, _Cached] = {}
        self.cache_log: list[CacheEvent] = []
        self.requests: dict[str, RequestState] = {}
        self.audit = audit                  # M16 AuditLog: one entry + one owner receipt per event

    # ------------------------------------------------------------------ helpers
    def _gather(self, req: Request) -> Gathered:
        return gather(req, self.store, self.assembler, self.policies, self.arm.name)

    def _decide(self, req: Request, g: Gathered, recs=None) -> PdpOutput:
        kw = dict(self.decide_kw)
        if (self.arm.mode == "request_time" or self.arm.bind_access) and "at_access" not in kw:
            kw["at_access"], kw["at_access_p_hat"] = self._at_access(req)
        ctx = g.context(self.schema, period_s=self.period_s, **kw)
        return decide(req, g.records if recs is None else recs, g.pctx, self.arm, ctx)

    def _at_access(self, req: Request) -> tuple[dict, dict]:
        """REQ arms: record-scope evidence of the record at t_access (full domain if none)."""
        from datetime import timedelta

        from cpsedge.timecore import Interval

        t0 = req.t_access.replace(second=0, microsecond=0)
        stored = self.store.query(req.owner, req.stream, Interval(t0, t0 + timedelta(seconds=self.period_s)))
        if stored:
            a = self.assembler.assemble_records(req, stored, self.arm.name)
            if a:
                return a[0].sigma(), dict(a[0].p_hat)
        sigma = {}
        for attr, spec in self.schema.attributes.items():
            if spec.scope == "record" and attr != "minute":
                sigma[attr] = self.assembler.full(attr)
        return sigma, {}

    def _snapshot(self, req: Request, g: Gathered) -> DecisionSnapshot:
        k = self.decide_kw.get("k")
        return build_snapshot(req, g, self.policies, self.arm, k_extra=k.extra if k is not None else (),
                              calibration_state_id=self.calibration_state_id, cap_s=self.cap_s)

    @staticmethod
    def _ckey(req: Request) -> tuple:
        return (req.consumer.id, req.owner, req.stream, req.interval.from_, req.interval.to)

    # ------------------------------------------------------------------ read
    def read(self, req: Request) -> PEPResponse:
        if req.request_id in self.requests:
            raise ValueError(f"request {req.request_id!r} already read")
        g = self._gather(req)
        snap = self._snapshot(req, g)
        ck = self._ckey(req)
        hit = None
        if self.use_cache and ck in self._cache:
            c = self._cache[ck]
            if c.snapshot.hash != snap.hash:
                reason = "miss:snapshot"
            elif req.t_access >= c.snapshot.valid_until:
                reason = "miss:expired"
            else:
                hit, reason = c, "hit"
        else:
            reason = "miss:new"
        if hit is not None:
            outcomes = dict(hit.outcomes)
            result = hit.result.model_copy(update={"request_id": req.request_id})
        else:
            out = self._decide(req, g)
            outcomes = {r.record_id: r.outcome for r in out.records}
            result = out.result.model_copy(update={"evidence_snapshot": snap.id, "valid_until": snap.valid_until})
            if self.use_cache:
                self._cache[ck] = _Cached(snap, outcomes, result)
        self.cache_log.append(CacheEvent(req.request_id, hit is not None, reason, snap.id))

        st = RequestState(req, cache_hit=hit is not None)
        for s in g.stored:
            if not s.suppressed:
                st.payload[s.record_id] = (s.t_utc, s.record.payload)
        for rid, o in outcomes.items():
            {"release": st.released, "withhold": st.pending, "redact": st.redacted}[o].add(rid)
        st.segments = [x for x in result.segments if x.outcome == "withhold"]
        st.policy_versions = list(dict.fromkeys([result.policy_versions.access, *result.policy_versions.record]))
        st.evidence_snapshot = result.evidence_snapshot
        self.requests[req.request_id] = st
        self.sink.write("release", {**result.model_dump(mode="json", by_alias=True), "owner": req.owner,
                                    "consumer": req.consumer.id, "cache_hit": hit is not None})
        if self.audit is not None:
            pv = result.policy_versions
            self.audit.append("release_result", req.owner, request_id=req.request_id,
                              policy_versions=list(dict.fromkeys([pv.access, *pv.record])),
                              counts=result.counts.model_dump())
        return self._respond(st, req.t_access, "read")

    # ------------------------------------------------------------------ poll / close
    def poll(self, request_id: str, now: datetime, _by_owner: bool = False) -> PEPResponse:
        """Re-evaluate the pending records under the snapshot current at `now`."""
        st = self._state(request_id)
        if st.pending and not st.closed:
            req_now = st.req.model_copy(update={"t_access": now})
            g = self._gather(req_now)
            subset = [r for r in g.records if r.record_id in st.pending]
            if subset:
                out = self._decide(req_now, g, subset)
                changed = False
                n_rel = n_red = 0
                for r in out.records:
                    if r.outcome == "release":
                        st.pending.discard(r.record_id)
                        st.released.add(r.record_id)
                        changed = True
                        n_rel += 1
                    elif r.outcome == "redact":
                        st.pending.discard(r.record_id)
                        st.redacted.add(r.record_id)
                        changed = True
                        n_red += 1
                if not _by_owner:
                    st.machine_resolved_segments += sum(1 for s in out.result.segments if s.outcome != "withhold")
                st.segments = [x for x in out.result.segments if x.outcome == "withhold"]
                st.policy_versions = list(dict.fromkeys([out.result.policy_versions.access,
                                                         *out.result.policy_versions.record]))
                if changed:
                    st.last_resolution = now
                    if self.audit is not None:
                        pv = out.result.policy_versions
                        self.audit.append("resolution", st.req.owner, request_id=st.req.request_id,
                                          policy_versions=list(dict.fromkeys([pv.access, *pv.record])),
                                          counts={"release": n_rel, "redact": n_red, "withhold": len(st.pending)})
        return self._respond(st, now, "poll")

    def resolve(self, request_id: str, now: datetime, prompts: int = 0) -> PEPResponse:
        """After M14 refined the store (testimony, grant): same as poll, counting the prompts."""
        st = self._state(request_id)
        st.prompts += prompts
        return self.poll(request_id, now, _by_owner=True)

    def close(self, request_id: str, now: datetime) -> FinalReturn:
        """Close the request: pending records expire (never returned). Writes C11."""
        st = self._state(request_id)
        if not st.closed:
            st.expired |= st.pending            # expired holds look exactly like any other gap (S9)
            st.pending.clear()
            st.closed = True
            self._respond(st, now, "close")
        req = st.req
        fr = FinalReturn.model_validate({
            "request_id": req.request_id, "arm": self.arm.name, "owner": req.owner, "consumer": req.consumer.id,
            "workload": req.workload.id if req.workload else None,
            "repeat_index": req.workload.repeat_index if req.workload else 0,
            "returned_record_ids": list(st.returned), "returned_count": len(st.returned),
            "unavailable": self._unavailable(st), "prompts": st.prompts,
            "machine_resolved_segments": st.machine_resolved_segments,
            "resolution_s": (st.last_resolution - req.t_access).total_seconds() if st.last_resolution else None,
        })
        if not st.final_written:
            self.sink.write("final", fr.model_dump(mode="json", by_alias=True))
            st.final_written = True
        return fr

    def response(self, request_id: str) -> PEPResponse:
        """The current public response, without re-evaluating (what a client that stopped polling holds)."""
        st = self._state(request_id)
        return self._public(st)

    # ------------------------------------------------------------------ responses
    def _state(self, request_id: str) -> RequestState:
        try:
            return self.requests[request_id]
        except KeyError:
            raise KeyError(f"unknown request {request_id!r}") from None

    def _unavailable(self, st: RequestState) -> list[tuple[str, str]]:
        times = [st.payload[r][0] for r in st.returned]
        return [(format_utc(a), format_utc(b)) for a, b in
                spans_missing(st.req.interval.to_interval(), times, self.period_s)]

    def _public(self, st: RequestState) -> PEPResponse:
        recs = sorted(st.returned, key=lambda r: st.payload[r][0])
        return PEPResponse.model_validate({
            "request_id": st.req.request_id,
            "records": [{"record_id": r, "t_utc": format_utc(st.payload[r][0]), "payload": st.payload[r][1]}
                        for r in recs],
            "unavailable": self._unavailable(st),
            "pending": bool(st.pending) and not st.closed,
        })

    def _respond(self, st: RequestState, now: datetime, event: str) -> PEPResponse:
        iv = st.req.interval.to_interval()
        by_t = {st.payload[r][0]: r for r in st.released if r in st.payload}
        allowed = self.gap.allowed(iv, st.req.owner, by_t.keys(), self.period_s)
        new = sorted((by_t[t] for t in allowed if by_t[t] not in set(st.returned)), key=lambda r: st.payload[r][0])
        st.returned.extend(new)
        resp = self._public(st)
        self.sink.write("transcript", {"request_id": st.req.request_id, "owner": st.req.owner,
                                       "consumer": st.req.consumer.id, "arm": self.arm.name, "event": event,
                                       "t": format_utc(now), "added": len(new), "returned": len(st.returned),
                                       "pending": resp.pending,
                                       "unavailable": [[format_utc(a), format_utc(b)] for a, b in resp.unavailable]})
        return resp


def run_request(pep: PEP, req: Request, *, close_at: Optional[datetime] = None,
                before_close: Optional[Callable[[PEP, Request], None]] = None) -> FinalReturn:
    """Read, optionally act (M14 / owner simulation), close. The common path of RQ1-RQ4."""
    pep.read(req)
    if before_close is not None:
        before_close(pep, req)
    return pep.close(req.request_id, close_at or req.t_access)


__all__ = ["PEP", "RequestState", "CacheEvent", "run_request"]
