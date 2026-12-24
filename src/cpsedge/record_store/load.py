"""`cpsedge store load`: frozen annotations of M6 -> store/records.sqlite (spec 04 §M7, CLI table).

For every owner: one record per annotated test minute (C1, synthetic payload -- authorization
never reads it, and the real coordinates are device-only data D1), and its frozen C2 for the
protected attribute, with the stored class scores for the veto. `true_value` is NOT loaded:
the PDP never sees labels.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Optional

from cpsedge.contracts import Annotation, Record
from cpsedge.record_store.store import RecordStore
from cpsedge.timecore import format_utc, parse_utc

SYNTHETIC_PAYLOAD = {"payload": "synthetic"}


def _read(path: Path):
    import pyarrow.parquet as pq
    return pq.read_table(path).to_pandas()


def _t(sec: int) -> str:
    import pandas as pd
    return format_utc(parse_utc(pd.Timestamp(int(sec), unit="s", tz="UTC").to_pydatetime()))


def load_owner(store: RecordStore, ann_path: Path, owner: str, eps: dict, stream: str = "location") -> int:
    df = _read(ann_path)
    items = []
    for row in df.itertuples(index=False):
        t = _t(row.t_utc)
        rid = f"{owner}/{stream}/{t}"
        if rid != row.record_id:
            raise ValueError(f"{ann_path}: record_id {row.record_id} does not match {rid}")
        q = json.loads(row.qhat_json)
        ann = Annotation.model_validate({
            "record_id": rid, "attr": row.attr, "set": list(row.set), "provenance": "estimated",
            "method": row.method, "eps": json.loads(row.eps_json) if row.method.startswith(("geofence_", "threshold")) else eps, "q_hat": {k: (v if v != "-inf" else float("-inf")) for k, v in q.items()},
            "model": row.model_version, "created_utc": t,
        })
        rec = Record.model_validate({"record_id": rid, "owner": owner, "stream": stream, "t_utc": t,
                                     "payload": SYNTHETIC_PAYLOAD})
        p = float(row.p_hat)
        items.append((rec, [ann], {row.attr: {"true": round(p, 6), "false": round(1 - p, 6)}}
                      if math.isfinite(p) else None))      # geofence methods have no class probability
    return store.put_many(items) if items else 0


def load_all(store: RecordStore, ann_dir: Path, owners: list[str], eps: dict,
             skip_existing: bool = True) -> dict[str, int]:
    done: dict[str, int] = {}
    for owner in owners:
        path = ann_dir / f"{owner}.parquet"
        if not path.exists():
            done[owner] = -1
            continue
        if skip_existing and store.has_owner(owner):
            done[owner] = 0
            continue
        done[owner] = load_owner(store, path, owner, eps)
    return done


def owners_in(ann_dir: Path, only: Optional[list[str]] = None) -> list[str]:
    found = sorted(p.stem for p in ann_dir.glob("*.parquet"))
    return [o for o in found if not only or o in only]
