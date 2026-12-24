"""RQ6 latency grid (spec 08 §M18.4): W2-style reads through the service, for
loads (owners in the store) x interval lengths x rules per policy x arms -> latency.csv (+ summary).

Per request: e2e_ms (service call: read + close, as the consumer sees it), pdp_ms (M13 decide, measured inside the
PDP: stats.latency_us), n_records, timeouts (solver timeouts), veto_ms (FRESH-VETO: time spent recomputing fresh
sets), cache_hit. Requests are drawn deterministically (seed) over owners and end times; t_access = end + 5 min.
"""
from __future__ import annotations

import random
import statistics
import time
from datetime import timedelta
from pathlib import Path
from typing import Optional

INTERVALS = {"15m": 15, "1h": 60, "24h": 1440, "7d": 7 * 1440}


def _q(xs, q):
    if not xs:
        return None
    s = sorted(xs)
    return s[min(len(s) - 1, int(q * len(s)))]


def run_cell(world, arm: str, interval: str, n: int, seed: int, client: str = "core", warmup: int = 3) -> list[dict]:
    from cpsedge.service.core import ServiceCore
    from cpsedge.timecore import format_utc

    core = ServiceCore(world, arm=arm, clock="request")
    core.add_token("tok", "consumer", "binh", ["supervisor"])
    call = core.handle
    if client == "http":
        from fastapi.testclient import TestClient

        from cpsedge.service.app import make_app
        tc = TestClient(make_app(core))

        def call(method, path, token, body=None):
            r = tc.request(method, path, headers={"Authorization": f"Bearer {token}"}, json=body)
            return r.status_code, r.json()
    mins = INTERVALS[interval]
    total = world.days * 1440
    if mins > total:
        return []
    rng = random.Random(f"{seed}/{arm}/{interval}/{world.n_rules}/{len(world.owners)}")
    rows = []
    for i in range(-warmup, n):
        owner = rng.choice(world.owners)
        end = rng.randrange(mins, total + 1)
        t1 = world.start + timedelta(minutes=end)
        t0 = t1 - timedelta(minutes=mins)
        ta = t1 + timedelta(minutes=5)
        v0 = len(core.veto_ms)
        s0 = time.perf_counter()
        st, r = call("POST", "/v1/read", "tok", {"owner": owner, "from": format_utc(t0), "to": format_utc(t1),
                                                 "t_access": format_utc(ta)})
        if st != 200:
            raise RuntimeError(f"read failed {st} {r}")
        call("POST", f"/v1/requests/{r['request_id']}/close", "tok", {"now": format_utc(ta)})
        e2e = (time.perf_counter() - s0) * 1000
        if i < 0:
            continue                                     # warm-up (imports, first SQLite pages)
        stats = core.last_stats()
        rows.append({"load": len(world.owners), "arm": arm, "n_rules": world.n_rules, "interval": interval, "i": i,
                     "owner": owner, "n_records": stats.get("records"), "e2e_ms": round(e2e, 3),
                     "pdp_ms": (stats["latency_us"] / 1000) if stats.get("latency_us") is not None else None,
                     "timeouts": stats.get("solver_timeouts") or 0,
                     "veto_ms": round(sum(core.veto_ms[v0:]), 3) if arm == "FRESH-VETO" else None,
                     "smt_calls": stats.get("smt_calls"), "distinct_keys": stats.get("distinct_keys"),
                     "cache_hit": core.pep.cache_log[-1].hit if core.pep.cache_log else None, "client": client})
    return rows


def summarize(rows: list[dict]) -> list[dict]:
    groups: dict = {}
    for r in rows:
        groups.setdefault((r["load"], r["arm"], r["n_rules"], r["interval"], r["client"]), []).append(r)
    out = []
    for (load, arm, nr, iv, cl), rs in sorted(groups.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2],
                                                                             INTERVALS[kv[0][3]], kv[0][4])):
        e = [r["e2e_ms"] for r in rs]
        p = [r["pdp_ms"] for r in rs if r["pdp_ms"] is not None]
        v = [r["veto_ms"] for r in rs if r["veto_ms"] is not None]
        out.append({"load": load, "arm": arm, "n_rules": nr, "interval": iv, "client": cl, "n": len(rs),
                    "records_median": statistics.median([r["n_records"] or 0 for r in rs]),
                    "e2e_p50_ms": _q(e, .5), "e2e_p95_ms": _q(e, .95), "e2e_p99_ms": _q(e, .99), "e2e_max_ms": max(e),
                    "pdp_p50_ms": _q(p, .5), "pdp_p95_ms": _q(p, .95), "timeouts": sum(r["timeouts"] for r in rs),
                    "veto_p95_ms": _q(v, .95) if v else None})
    return out


def run_grid(root: Path, loads, intervals, rules, arms, n: int, seed: int, days: int = 8, client: str = "core",
             log=print, schema=None, sources=None, source: Optional[dict] = None) -> list[dict]:
    """source: None -> synthetic_world; {"kind": "extrasensory_clone", owners_file, annotations_dir, owners_csv,
    gap_fill_min} -> clone_world (the confirmatory choice)."""
    from cpsedge.service.world import clone_world, synthetic_world

    rows = []
    for load in loads:
        for nr in rules:
            t0 = time.time()
            if source and source.get("kind") == "extrasensory_clone":
                w = clone_world(Path(root), load, days, nr, owners_file=source["owners_file"],
                                annotations_dir=source["annotations_dir"], owners_csv=source["owners_csv"],
                                gap_fill_min=int(source.get("gap_fill_min", 10)), seed=seed, schema=schema,
                                sources=sources)
            else:
                w = synthetic_world(Path(root), load, days, nr, seed=seed, schema=schema, sources=sources)
            log(f"world n={load} d={days} rules={nr} ready in {time.time() - t0:.0f} s")
            for arm in arms:
                for iv in intervals:
                    t1 = time.time()
                    rs = run_cell(w, arm, iv, n, seed, client)
                    rows += rs
                    if rs:
                        e = [r["e2e_ms"] for r in rs]
                        log(f"  {arm:10} {iv:>4} rules {nr:>2}: p50 {_q(e, .5):8.2f} ms  p95 {_q(e, .95):8.2f} ms "
                            f"({len(rs)} req, {time.time() - t1:.0f} s)")
            w.records.close() if hasattr(w.records, "close") else None
    return rows


__all__ = ["INTERVALS", "run_cell", "run_grid", "summarize"]
_ = Optional
