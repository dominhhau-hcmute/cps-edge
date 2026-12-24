"""C4 Request, C5 ReleaseResult, C10 PEPResponse, C11 FinalReturn (spec 02 §2.3)."""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import Field, model_validator

from cpsedge.contracts._types import Contract, Outcome, Span, SpanPairs, UtcDateTime


# --------------------------------------------------------------------------
# C4 Request (PEP -> PDP)
# --------------------------------------------------------------------------
class Consumer(Contract):
    id: str = Field(min_length=1)
    roles: list[str] = Field(min_length=1)


class WorkloadMeta(Contract):
    """Analysis only. The PDP must never read it (test_pdp_ignores_workload_meta)."""

    id: str
    attacker: Optional[str] = None
    repeat_index: int = Field(default=0, ge=0)


class Request(Contract):
    request_id: str = Field(pattern=r"^q-[0-9A-Za-z]+$")
    consumer: Consumer
    action: Literal["read"]
    owner: str = Field(min_length=1)
    stream: str = Field(min_length=1)
    interval: Span
    t_access: UtcDateTime
    workload: Optional[WorkloadMeta] = None

    def without_workload(self) -> "Request":
        """Copy with the analysis-only field removed (what the PDP may see)."""
        return self.model_copy(update={"workload": None})


# --------------------------------------------------------------------------
# C5 ReleaseResult (PDP -> PEP; also the raw log line of each request)
# --------------------------------------------------------------------------
class PolicyVersions(Contract):
    access: str
    record: list[str] = Field(min_length=1)


class Segment(Contract):
    from_: UtcDateTime = Field(alias="from")
    to: UtcDateTime
    n: int = Field(ge=1)
    outcome: Outcome
    via: str
    reason: Optional[str] = None
    unknown: Optional[list[str]] = None
    deciding_sets: Optional[list[list[str]]] = None

    @model_validator(mode="after")
    def _ordered(self) -> "Segment":
        if self.from_ >= self.to:
            raise ValueError("segment needs from < to")
        return self


class Counts(Contract):
    release: int = Field(ge=0)
    redact: int = Field(ge=0)
    withhold: int = Field(ge=0)

    @property
    def total(self) -> int:
        return self.release + self.redact + self.withhold


class DecisionStats(Contract):
    records: int = Field(ge=0)
    distinct_keys: int = Field(ge=0)
    smt_calls: int = Field(ge=0)
    prefilter_decided: int = Field(ge=0)
    latency_us: Optional[int] = Field(default=None, ge=0)  # only filled when really measured (RQ6)
    solver_timeouts: Optional[int] = Field(default=None, ge=0)
    vetoes: Optional[int] = Field(default=None, ge=0)


class ReleaseResult(Contract):
    request_id: str
    arm: str
    policy_versions: PolicyVersions
    evidence_snapshot: str
    valid_until: UtcDateTime
    segments: list[Segment]
    counts: Counts
    stats: DecisionStats

    @model_validator(mode="after")
    def _consistent(self) -> "ReleaseResult":
        prev_end = None
        sums = {"release": 0, "redact": 0, "withhold": 0}
        for s in self.segments:
            if prev_end is not None and s.from_ < prev_end:
                raise ValueError("segments must be sorted and non-overlapping")
            prev_end = s.to
            sums[s.outcome] += s.n
        if sums != self.counts.model_dump():
            raise ValueError(f"segment sizes {sums} do not match counts {self.counts.model_dump()}")
        if self.counts.total != self.stats.records:
            raise ValueError("counts must add up to stats.records")
        return self


# --------------------------------------------------------------------------
# C10 PEPResponse (public). No reason codes: extra keys are rejected.
# --------------------------------------------------------------------------
class PublicRecord(Contract):
    record_id: str
    t_utc: UtcDateTime
    payload: dict[str, Any]


class PEPResponse(Contract):
    request_id: str
    records: list[PublicRecord]
    unavailable: SpanPairs
    pending: bool


# --------------------------------------------------------------------------
# C11 FinalReturn (raw log line when the request closes)
# --------------------------------------------------------------------------
class FinalReturn(Contract):
    request_id: str
    arm: str
    owner: str
    consumer: str
    workload: Optional[str] = None
    repeat_index: int = Field(default=0, ge=0)
    returned_record_ids: list[str]
    returned_count: int = Field(ge=0)
    unavailable: SpanPairs
    prompts: int = Field(ge=0)
    machine_resolved_segments: int = Field(ge=0)
    resolution_s: Optional[float] = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _count_matches(self) -> "FinalReturn":
        if len(set(self.returned_record_ids)) != len(self.returned_record_ids):
            raise ValueError("returned_record_ids must be distinct")
        if self.returned_count != len(self.returned_record_ids):
            raise ValueError("returned_count must equal len(returned_record_ids)")
        return self
