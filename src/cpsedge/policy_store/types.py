"""Values M12 hands out (spec 05 §M12). Plain dataclasses: no dependency on the PDP."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Optional

from cpsedge.compiler import PolicyIR
from cpsedge.contracts import Grant

ChangeKind = Literal["initial", "narrowing", "expansion"]
GrantStatus = Literal["ACCEPTED", "REPLAY", "EXPIRED", "TOO_LONG", "BAD_SIGNATURE", "NO_KEY", "OWNER_MISMATCH"]


class PolicyStoreError(Exception):
    """A request the store refuses. `code` is a fixed word."""

    CODES = ("OWNER_MISMATCH", "BAD_SEQUENCE", "INTEGRITY", "NO_POLICY", "UNKNOWN_GRANT",
             "BAD_RETROACTIVE", "NOT_MANDATORY", "READ_ONLY")

    def __init__(self, code: str, detail: str):
        assert code in self.CODES, code
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class StoredVersion:
    """One immutable policy version (or one mandatory rule set)."""

    owner: str
    n: int                                  # 0 for mandatory rules
    label: str                              # "an/v1#9c1e" or "M/hr_never#4a1b"
    ir: PolicyIR
    cedar: str
    hash: str
    effective_from: Optional[datetime] = None
    retroactive_from: Optional[datetime] = None
    change: ChangeKind = "initial"

    @property
    def binds_records_from(self) -> Optional[datetime]:
        """First record time collected under this version (Eq. 3, v_d)."""
        return self.retroactive_from or self.effective_from


@dataclass(frozen=True)
class ChangeResult:
    kind: ChangeKind
    witness: Optional[dict[str, Any]] = None   # a situation new allows and old does not (expansion)
    version: Optional[str] = None              # label, once written
    retroactive_from: Optional[datetime] = None


@dataclass(frozen=True)
class Effective:
    """What Eq. (3) needs for one (owner, t_access, t_record)."""

    access: StoredVersion                       # phi_v(t_a)
    record: StoredVersion                       # phi_v_d(r)
    mandatory: tuple[StoredVersion, ...] = ()   # M = OR of their forbid guards (F if empty)
    grants: tuple[Grant, ...] = ()              # valid grants covering t_record at t_access


@dataclass(frozen=True)
class GrantResult:
    status: GrantStatus
    grant_id: str
    detail: str = ""

    @property
    def accepted(self) -> bool:
        return self.status == "ACCEPTED"


@dataclass
class VersionTimeline:
    """All versions of one owner, sorted by n: version selection without SQL per record."""

    owner: str
    versions: list[StoredVersion] = field(default_factory=list)

    def access_version(self, t_access: datetime) -> StoredVersion:
        live = [v for v in self.versions if v.effective_from <= t_access]
        if not live:
            raise PolicyStoreError("NO_POLICY", f"{self.owner!r} has no policy in force at {t_access.isoformat()}")
        return live[-1]

    def record_version(self, t_access: datetime, t_record: datetime) -> StoredVersion:
        """v_d(r) = v(tau(r)), unless a later version (known at t_access) was declared retroactive.

        Only versions already in force at t_access count. Records older than the first
        version are bound to the first version.
        """
        live = [v for v in self.versions if v.effective_from <= t_access]
        if not live:
            raise PolicyStoreError("NO_POLICY", f"{self.owner!r} has no policy in force at {t_access.isoformat()}")
        bound = [v for v in live if v.binds_records_from <= t_record]
        return max(bound, key=lambda v: v.n) if bound else live[0]


__all__ = ["ChangeKind", "GrantStatus", "PolicyStoreError", "StoredVersion", "ChangeResult", "Effective",
           "GrantResult", "VersionTimeline"]
