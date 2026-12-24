"""Shared field types and the base class of every contract (spec 02)."""
from __future__ import annotations

import math
from datetime import datetime
from typing import Annotated, Any, Literal, Union

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    model_validator,
)

from cpsedge.timecore import Interval, format_utc, parse_utc


class Contract(BaseModel):
    """Base of every JSON contract.

    - Unknown keys are rejected (a public response can never smuggle a reason code).
    - Fields named after Python keywords use aliases (`from_` <-> "from", `set_` <-> "set");
      dumping uses the aliases by default so the JSON matches spec 02.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    def model_dump(self, **kw: Any) -> dict[str, Any]:  # noqa: D102
        kw.setdefault("by_alias", True)
        return super().model_dump(**kw)

    def model_dump_json(self, **kw: Any) -> str:  # noqa: D102
        kw.setdefault("by_alias", True)
        return super().model_dump_json(**kw)


# --------------------------------------------------------------------------
# Instants: aware UTC in Python, "YYYY-MM-DDTHH:MM:SSZ" in JSON
# --------------------------------------------------------------------------
UtcDateTime = Annotated[
    datetime,
    BeforeValidator(parse_utc),
    PlainSerializer(format_utc, return_type=str, when_used="json"),
]

# --------------------------------------------------------------------------
# Provenance and evidence sets
# --------------------------------------------------------------------------
Provenance = Literal["attested", "estimated", "testimony", "none"]
Outcome = Literal["release", "redact", "withhold"]

# Smart-mode union: JSON true stays bool, 1170 stays int, "work" stays str.
SetValue = Union[bool, int, str]


def _non_empty_unique(values: list[SetValue]) -> list[SetValue]:
    if not values:
        raise ValueError("evidence set must not be empty (missing data = full domain + provenance 'none')")
    seen: set[tuple[str, Any]] = set()
    for v in values:
        key = (type(v).__name__, v)
        if key in seen:
            raise ValueError(f"duplicate value in set: {v!r}")
        seen.add(key)
    return values


EvidenceSet = Annotated[list[SetValue], AfterValidator(_non_empty_unique)]


# --------------------------------------------------------------------------
# Conformal thresholds: q_hat may be +inf (k > n). JSON has no inf -> "inf".
# --------------------------------------------------------------------------
def _parse_qhat(v: Any) -> Any:
    if isinstance(v, str) and v.strip().lower() in ("inf", "+inf", "infinity", "+infinity"):
        return math.inf
    return v


def _dump_qhat(v: float) -> float | str:
    return "inf" if math.isinf(v) and v > 0 else v


QHat = Annotated[
    float,
    BeforeValidator(_parse_qhat),
    PlainSerializer(_dump_qhat, when_used="json"),
]

Epsilon = Annotated[float, Field(gt=0.0, lt=1.0)]


# --------------------------------------------------------------------------
# Half-open spans
# --------------------------------------------------------------------------
class Span(Contract):
    """{"from": ..., "to": ...}, half-open, from < to."""

    from_: UtcDateTime = Field(alias="from")
    to: UtcDateTime

    @model_validator(mode="after")
    def _ordered(self) -> "Span":
        if self.from_ >= self.to:
            raise ValueError("span needs from < to")
        return self

    def to_interval(self) -> Interval:
        return Interval(self.from_, self.to)


def _check_pairs(pairs: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    prev_end: datetime | None = None
    for a, b in pairs:
        if a >= b:
            raise ValueError("each [from, to) pair needs from < to")
        if prev_end is not None and a < prev_end:
            raise ValueError("pairs must be sorted and non-overlapping")
        prev_end = b
    return pairs


SpanPairs = Annotated[list[tuple[UtcDateTime, UtcDateTime]], AfterValidator(_check_pairs)]
