"""Build data/workloads/<W>/<owner>.jsonl and data/workloads/assignment.csv (spec 03 §M5)."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Mapping, Optional, Sequence

from cpsedge.contracts import Request
from cpsedge.enterprise_sim import EnterpriseSim
from cpsedge.timecore import to_local
from cpsedge.workloads.gen import GENERATORS, OwnerSetup, TraceWindow
from cpsedge.workloads.templates import (
    Assignment,
    Template,
    assign,
    eligible,
    permitted_roles,
    write_assignment,
)

UTC = timezone.utc


def window_from_times(owner: str, zone: str, times: Sequence[datetime], period_s: int = 60) -> TraceWindow:
    if not len(times):
        raise ValueError(f"{owner}: no records")
    ts = sorted(times)
    days = tuple(sorted({to_local(t, zone).date for t in ts}))
    return TraceWindow(owner, zone, ts[0], ts[-1] + timedelta(seconds=period_s), days)


def window_from_annotations(path: str | Path, owner: str, zone: str) -> TraceWindow:
    """The test part of the owner: the records M7 holds (data/annotations/<method>/<owner>.parquet)."""
    import pandas as pd

    t = pd.read_parquet(path, columns=["t_utc"])["t_utc"]
    if pd.api.types.is_integer_dtype(t):
        times = [datetime.fromtimestamp(int(x), UTC) for x in t.unique()]
    else:
        times = [x.to_pydatetime().astimezone(UTC) for x in pd.to_datetime(t.unique(), utc=True)]
    return window_from_times(owner, zone, times)


def owner_setup(window: TraceWindow, sim: EnterpriseSim, gold_ir, schema,
                policy_changes: Sequence[datetime] = ()) -> OwnerSetup:
    roles = permitted_roles(gold_ir, schema.full_domain("role"))
    consumers = tuple(c for c in sim.consumers(window.owner) if any(r in roles for r in c.roles))
    sup = next(c for c in sim.consumers(window.owner) if "supervisor" in c.roles)
    work = tuple(d for d in window.days if sim.hr_calendar(window.owner, d) == "work")
    return OwnerSetup(window, consumers, sup, work, tuple(policy_changes))


def write_jsonl(reqs: Sequence[Request], path: str | Path) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("w", encoding="utf-8", newline="\n") as f:
        for r in reqs:
            f.write(json.dumps(r.model_dump(mode="json", by_alias=True, exclude_none=True), sort_keys=True) + "\n")
    return p


def read_jsonl(path: str | Path) -> list[Request]:
    with Path(path).open(encoding="utf-8") as f:
        return [Request.model_validate_json(line) for line in f if line.strip()]


@dataclass
class BuildReport:
    assignment: list[Assignment]
    counts: dict[str, dict[str, int]]            # workload -> owner -> n
    paths: dict[str, Path]


def build(owners: Mapping[str, TraceWindow], sim: EnterpriseSim, templates: Sequence[Template], schema, *,
          seed: int, out_dir: str | Path = "data/workloads", workloads: Sequence[str] = ("W1", "W2", "W4"),
          dataset: str = "extrasensory", protected: str = "atHome", compiled: Optional[dict] = None,
          gen_kw: Optional[dict] = None) -> BuildReport:
    """Assignment, then each workload for each owner. `compiled`: {template_id: PolicyIR} (skip compiling)."""
    out = Path(out_dir)
    pool = eligible(templates, dataset, protected)
    rows = assign(list(owners), pool, seed)
    by_id = {t.id: t for t in templates}
    irs = dict(compiled or {})
    paths = {"assignment": write_assignment(rows, out / "assignment.csv")}
    counts: dict[str, dict[str, int]] = {w: {} for w in workloads}
    for r in rows:
        if r.template_id not in irs:
            irs[r.template_id] = by_id[r.template_id].compile(schema)
        setup = owner_setup(owners[r.owner], sim, irs[r.template_id], schema)
        for w in workloads:
            reqs = GENERATORS[w](setup, seed, **((gen_kw or {}).get(w, {})))
            paths[f"{w}/{r.owner}"] = write_jsonl(reqs, out / w / f"{r.owner}.jsonl")
            counts[w][r.owner] = len(reqs)
    return BuildReport(rows, counts, paths)


__all__ = ["window_from_times", "window_from_annotations", "owner_setup", "write_jsonl", "read_jsonl", "build",
           "BuildReport"]
