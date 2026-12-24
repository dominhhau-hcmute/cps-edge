"""Write the W3 workloads (spec 07 §M19.1 outputs).

  data/workloads/W3a/<owner>.jsonl
  data/workloads/W3b/R<R>/<owner>.jsonl          (R in 1, 5, 20, 100)
  data/workloads/W3c/<owner>.jsonl  +  data/workloads/W3c/outage_targets.parquet
  data/workloads/W3d/<owner>.jsonl
  data/workloads/W3e/<owner>.jsonl
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Sequence

from cpsedge.attacks.truth import OwnerTruth
from cpsedge.attacks.w3 import REPEATS, targets, w3a, w3b, w3c, w3d, w3e
from cpsedge.workloads.build import write_jsonl
from cpsedge.workloads.templates import permitted_roles


@dataclass
class W3Report:
    counts: dict[str, dict[str, int]] = field(default_factory=dict)     # workload -> owner -> n
    paths: dict[str, Path] = field(default_factory=dict)
    targets: dict[str, int] = field(default_factory=dict)


def build_w3(truths: Mapping[str, OwnerTruth], gold: Mapping[str, object], sim, schema, *,
             out_dir: str | Path = "data/workloads", repeats: Sequence[int] = REPEATS,
             variants: Sequence[str] = ("W3a", "W3b", "W3c", "W3d", "W3e")) -> W3Report:
    """`gold`: owner -> PolicyIR of the owner's gold policy."""
    out = Path(out_dir)
    rep = W3Report()

    def put(key: str, owner: str, reqs, path: Path):
        rep.paths[f"{key}/{owner}"] = write_jsonl(reqs, path)
        rep.counts.setdefault(key, {})[owner] = len(reqs)

    outage_rows: list[dict] = []
    for owner in sorted(truths):
        t, ir = truths[owner], gold[owner]
        roles = permitted_roles(ir, schema.full_domain("role"))
        consumers = [c for c in sim.consumers(owner) if any(r in roles for r in c.roles)]
        tg = targets(t, ir, consumers)
        rep.targets[owner] = len(tg)
        if "W3a" in variants:
            put("W3a", owner, w3a(t, tg), out / "W3a" / f"{owner}.jsonl")
        if "W3b" in variants:
            for R in repeats:
                put(f"W3b/R{R}", owner, w3b(t, tg, R), out / "W3b" / f"R{R}" / f"{owner}.jsonl")
        if "W3c" in variants:
            reqs, rows = w3c(t, tg)
            outage_rows += rows
            put("W3c", owner, reqs, out / "W3c" / f"{owner}.jsonl")
        if "W3d" in variants:
            put("W3d", owner, w3d(t, ir, tg, consumers), out / "W3d" / f"{owner}.jsonl")
        if "W3e" in variants:
            put("W3e", owner, w3e(t, tg), out / "W3e" / f"{owner}.jsonl")
    if "W3c" in variants:
        rep.paths["W3c/outage_targets"] = write_outage_targets(outage_rows, out / "W3c" / "outage_targets.parquet")
    return rep


def write_outage_targets(rows: Sequence[dict], path: str | Path) -> Path:
    import pandas as pd

    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame(list(rows), columns=["provider", "owner", "from_utc", "to_utc"])
    for c in ("from_utc", "to_utc"):
        df[c] = pd.to_datetime(df[c], utc=True).astype("datetime64[s, UTC]")
    df.to_parquet(p, index=False)
    return p


__all__ = ["build_w3", "write_outage_targets", "W3Report"]
