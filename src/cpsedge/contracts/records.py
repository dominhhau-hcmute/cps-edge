"""C1 Record, C2 Annotation, C3 EvidenceItem (spec 02 §2.3)."""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import Field, model_validator

from cpsedge.contracts._types import (
    Contract,
    Epsilon,
    EvidenceSet,
    Provenance,
    QHat,
    UtcDateTime,
)
from cpsedge.timecore import format_utc


def record_id_of(owner: str, stream: str, t_utc) -> str:
    """README convention: "{owner}/{stream}/{t_utc}"."""
    return f"{owner}/{stream}/{format_utc(t_utc)}"


class Record(Contract):
    """C1. Created on the device, stored by M7. Authorization never reads `payload`."""

    record_id: str
    owner: str = Field(min_length=1)
    stream: str = Field(min_length=1)
    t_utc: UtcDateTime
    payload: dict[str, Any]

    @model_validator(mode="after")
    def _id_matches(self) -> "Record":
        expected = record_id_of(self.owner, self.stream, self.t_utc)
        if self.record_id != expected:
            raise ValueError(f"record_id must be {expected!r}, got {self.record_id!r}")
        return self


class Refinement(Contract):
    """One accepted refinement of a frozen set (only via M7.refine)."""

    set_: EvidenceSet = Field(alias="set")
    provenance: Provenance
    source: str
    ts: UtcDateTime


class Annotation(Contract):
    """C2. Frozen evidence for one record-scope estimated attribute.

    The effective set is `set` intersected with every refinement's set.
    `p_hat` (v0.3.1) holds the score of every class, so the PDP can recompute a
    set under a new calibration state for the veto without the phone.
    """

    record_id: str
    attr: str
    set_: EvidenceSet = Field(alias="set")
    provenance: Provenance
    method: str
    eps: dict[str, Epsilon]
    q_hat: dict[str, QHat]
    model: str
    created_utc: UtcDateTime
    refinements: list[Refinement] = Field(default_factory=list)
    conflicted: bool = False
    p_hat: Optional[dict[str, float]] = None

    def effective_set(self) -> list:
        """Original set intersected with every refinement (order of the original kept).

        Returns [] when the intersection is empty: such a record must be `conflicted`.
        """
        current = list(self.set_)
        for r in self.refinements:
            allowed = {(type(v).__name__, v) for v in r.set_}
            current = [v for v in current if (type(v).__name__, v) in allowed]
        return current


class EvidenceItem(Contract):
    """C3. One attribute of sigma_{q,r}, assembled by M8.

    `attr`/`scope` may be omitted when the item sits in a dict keyed by attribute
    (the M8 example in spec 05).
    """

    attr: Optional[str] = None
    scope: Optional[Literal["record", "access"]] = None
    set_: EvidenceSet = Field(alias="set")
    provenance: Provenance
    source: Optional[str] = None
    status: Optional[Literal["ok", "timeout", "unavailable"]] = None
    fetched_utc: Optional[UtcDateTime] = None
    ttl_s: Optional[int] = Field(default=None, ge=0)

    def is_singleton(self) -> bool:
        return len(self.set_) == 1
