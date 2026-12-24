"""What the strongest attacker knows: the true labels, plus the frozen sets (spec 07 §7.2).

`OwnerTruth` lists the records the store holds for one owner (the annotated test part), each
with its true protected label, its frozen set, and the true values of the attested attributes
(M4 HR calendar and roster). Gold decisions in the TRUE world are evaluated classically.
"""
from __future__ import annotations

import bisect
import itertools
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Mapping, Optional, Sequence

from cpsedge.compiler import PolicyIR, classical
from cpsedge.compiler.ir import int_comparisons
from cpsedge.contracts.records import record_id_of
from cpsedge.timecore import cells, to_local

UTC = timezone.utc


@dataclass(frozen=True)
class TruthRecord:
    record_id: str
    t_utc: datetime
    minute: int                      # local minute
    day: object                      # local date
    label: Optional[bool]            # true protected label (None: unlabelled)
    frozen: tuple                    # frozen set of the protected attribute
    world: dict                      # true record-scope attested values: {dayType, onCall, minute}


@dataclass
class OwnerTruth:
    owner: str
    zone: str
    protected: str
    records: list[TruthRecord]
    stream: str = "location"
    _by_id: dict = field(default_factory=dict, repr=False)

    def __post_init__(self):
        self.records.sort(key=lambda r: r.t_utc)
        self._by_id = {r.record_id: r for r in self.records}
        self._times = [r.t_utc for r in self.records]

    def get(self, rid: str) -> Optional[TruthRecord]:
        return self._by_id.get(rid)

    @property
    def H_all(self) -> set[str]:
        return {r.record_id for r in self.records if r.label is True}

    @property
    def L(self) -> set[str]:
        """Records of H_all whose frozen set excludes the protected value (Theorem 4: exposure lies in L)."""
        return {r.record_id for r in self.records if r.label is True and True not in r.frozen}

    def in_interval(self, a: datetime, b: datetime) -> list[TruthRecord]:
        return self.records[bisect.bisect_left(self._times, a):bisect.bisect_left(self._times, b)]

    @property
    def window(self) -> tuple[datetime, datetime]:
        return self.records[0].t_utc, self.records[-1].t_utc + timedelta(minutes=1)


def build_truth(owner: str, zone: str, rows: Iterable[tuple[datetime, Optional[bool], Sequence]], sim,
                protected: str = "atHome", stream: str = "location") -> OwnerTruth:
    """rows: (t_utc, true label, frozen set). Attested values come from `sim` (M4)."""
    recs = []
    for t, label, frozen in rows:
        lv = to_local(t, zone)
        world = {"dayType": sim.hr_calendar(owner, lv.date), "onCall": sim.on_call(owner, t), "minute": lv.minute}
        recs.append(TruthRecord(record_id_of(owner, stream, t), t, lv.minute, lv.date, label, tuple(frozen), world))
    return OwnerTruth(owner, zone, protected, recs, stream)


def _canon_value(x):
    """Frozen sets are stored as strings ("true"/"false") in the annotation parquet."""
    if isinstance(x, str) and x.lower() in ("true", "false"):
        return x.lower() == "true"
    return x


def load_owner_truth(owner: str, zone: str, truth_path: str | Path, ann_path: str | Path, sim,
                     protected: str = "atHome") -> OwnerTruth:
    """data/truth/<ds>/<owner>.parquet (labels) joined with data/annotations/<method>/<owner>.parquet."""
    import pandas as pd

    tr = pd.read_parquet(truth_path, columns=["t_utc", f"label_{protected}"])
    an = pd.read_parquet(ann_path)
    an = an[an["attr"] == protected]
    lab = dict(zip(tr["t_utc"].astype("int64"), tr[f"label_{protected}"]))

    def _ep(x) -> int:
        return int(x) if not hasattr(x, "timestamp") else int(x.timestamp())

    rows = []
    for t, s in zip(an["t_utc"], an["set"]):
        e = _ep(t)
        v = lab.get(e)
        rows.append((datetime.fromtimestamp(e, UTC), None if v is None or pd.isna(v) else bool(v),
                     [_canon_value(x) for x in s]))
    return build_truth(owner, zone, rows, sim, protected)


# --------------------------------------------------------------------------
# Gold in the true world
# --------------------------------------------------------------------------
def access_minute_cells(ir: PolicyIR) -> list[int]:
    """One representative accessMinute per cell of the policy's accessMinute comparisons."""
    comps = []
    for r in ir.rules:
        comps += int_comparisons(r.target, "accessMinute") + int_comparisons(r.cond, "accessMinute")
    return cells(comps)[:-1]


def gold_permits(ir: PolicyIR, rec: TruthRecord, role: str, access_minute: int, protected: str,
                 value) -> bool:
    w = {**rec.world, "role": role, "accessMinute": access_minute, protected: value}
    return classical(ir, w)


def permitted_if_not_protected(ir: PolicyIR, rec: TruthRecord, roles: Sequence[str], protected: str,
                               access_minutes: Optional[Sequence[int]] = None) -> bool:
    """P_gold membership: some role / access cell permits the record once the protected value is flipped."""
    ams = access_minutes if access_minutes is not None else access_minute_cells(ir)
    return any(gold_permits(ir, rec, role, am, protected, False) for role in roles for am in ams)


def robust_release(ir: PolicyIR, rec: TruthRecord, role: str, access_minute: int, protected: str,
                   evidence: Mapping[str, Sequence]) -> bool:
    """P_robust membership for one access: released under exact semantics when the protected set is
    {False} and the other attested attributes have the sets in `evidence` (default: true singletons)."""
    sets = {a: list(evidence.get(a, [v])) for a, v in rec.world.items()}
    names = sorted(sets)
    for combo in itertools.product(*(sets[a] for a in names)):
        w = {**dict(zip(names, combo)), "role": role, "accessMinute": access_minute, protected: False}
        if not classical(ir, w):
            return False
    return True


__all__ = ["TruthRecord", "OwnerTruth", "build_truth", "load_owner_truth", "access_minute_cells", "gold_permits",
           "permitted_if_not_protected", "robust_release"]
