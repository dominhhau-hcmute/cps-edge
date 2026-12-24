"""RQ6 phone measurements -> phone.csv (spec 08 §M18.4: device, os, ms_per_min_median, peak_mb, ann_bytes_mean).

Source: the `perf` rows and the m6_* / upload_bytes events that app v0.4 uploads (no coordinates). One row per
device. Written by `field export` next to summary.csv, and usable alone:

    uv run python -m cpsedge.field.phone --db store/field.sqlite --out results/rq6/phone.csv

Columns
  device, researcher, model, os, app_version, first_utc, last_utc, days, minutes   what was measured, how long
                                                      (researcher: the name typed in the app starts with "PI-";
                                                      the name itself is never written here)
  ms_per_min_median, ms_per_min_p95, ms_per_min_max   per minute: freeze + seal + M6 (ONNX + ACI), summed over
                                                      the fixes of that minute (a minute can hold two fixes)
  m6_ms_median, m6_ms_p95, m6_infer_ms_median         M6 step / ONNX Runtime session.run only
  freeze_ms_median, seal_ms_median, seal_share        sealing only happens for "sealed" fixes (share of fixes)
  peak_mb                                             max PSS seen (perf samples every 15 min, m6_load, m6_burst)
  ann_bytes_mean                                      size of the C2 annotation M6 emits per minute (JSON, UTF-8)
  upload_bytes_per_point                              request bytes / points over all uploads
  battery_pct_per_h                                   battery lost per hour while not charging (all days)
  m6_passes, m6_parity_ok, m6_max_dp                  every finished replay pass: set hash equal to the lab's
  burst_infer_us_median, burst_infer_us_p95, burst_load_ms, burst_peak_mb, burst_parity_ok   last "Đo M6 nhanh"
"""
from __future__ import annotations

import csv
import json
import sqlite3
import statistics
from pathlib import Path
from typing import Optional

COLUMNS = ["device", "researcher", "model", "os", "app_version", "first_utc", "last_utc", "days", "minutes",
           "ms_per_min_median", "ms_per_min_p95", "ms_per_min_max", "m6_ms_median", "m6_ms_p95", "m6_infer_ms_median",
           "freeze_ms_median", "seal_ms_median", "seal_share", "peak_mb", "ann_bytes_mean", "upload_bytes_per_point",
           "battery_pct_per_h", "m6_passes", "m6_parity_ok", "m6_max_dp", "burst_infer_us_median",
           "burst_infer_us_p95", "burst_load_ms", "burst_peak_mb", "burst_parity_ok"]


def _q(xs: list, q: float) -> Optional[float]:
    if not xs:
        return None
    s = sorted(xs)
    return float(s[min(len(s) - 1, int(q * len(s)))])


def _med(xs: list) -> Optional[float]:
    return float(statistics.median(xs)) if xs else None


def _events(con, dev: str, kind: str) -> list[dict]:
    out = []
    for (d,) in con.execute("SELECT detail FROM events WHERE device=? AND kind=? ORDER BY t_utc", (dev, kind)):
        try:
            out.append(json.loads(d))
        except (TypeError, ValueError):
            pass
    return out


def _drain(rows) -> Optional[float]:
    lost, hours = 0.0, 0.0
    for (t0, b0, c0), (t1, b1, c1) in zip(rows, rows[1:]):
        if b0 is None or b1 is None or c0 or c1 or t1 - t0 > 1800 or b1 > b0:
            continue
        lost += b0 - b1
        hours += (t1 - t0) / 3600
    return (lost / hours) if hours >= 1 else None


def is_researcher(name: Optional[str]) -> bool:
    """Phones of the research team are named "PI-..." in the app (addendum A6 §6); reported apart."""
    return bool(name) and name.strip().upper().startswith("PI-")


def phone_rows(con: sqlite3.Connection) -> list[dict]:
    out = []
    for dev, name, model, sdk, ver in con.execute(
            "SELECT device, name, model, sdk, app_version FROM devices ORDER BY device"):
        pr = con.execute("SELECT t_utc, kind, freeze_us, seal_us, m6_us, m6_infer_us, ann_bytes, pss_kb, battery, "
                         "charging FROM perf WHERE device=? ORDER BY t_utc", (dev,)).fetchall()
        if not pr:
            continue
        per_min: dict = {}
        for t, _, fr, se, m6, *_ in pr:
            per_min[t // 60] = per_min.get(t // 60, 0.0) + ((fr or 0) + (se or 0) + (m6 or 0)) / 1000
        mins = list(per_min.values())
        m6 = [r[4] / 1000 for r in pr if r[4] is not None]
        inf = [r[5] / 1000 for r in pr if r[5] is not None]
        fr = [r[2] / 1000 for r in pr if r[2] is not None]
        se = [r[3] / 1000 for r in pr if r[3] is not None]
        ann = [r[6] for r in pr if r[6] is not None]
        loads, passes, bursts = _events(con, dev, "m6_load"), _events(con, dev, "m6_pass"), _events(con, dev, "m6_burst")
        ups = _events(con, dev, "upload_bytes")
        pss = [r[7] for r in pr if r[7] is not None] + [e.get("pss_kb") for e in loads + passes if e.get("pss_kb")] \
            + [e.get("peak_pss_kb") for e in bursts if e.get("peak_pss_kb")]
        npts = sum(int(u.get("points", 0)) for u in ups)
        b = bursts[-1] if bursts else {}
        out.append({
            "device": dev[:8], "researcher": is_researcher(name), "model": model, "os": f"Android API {sdk}" if sdk else None, "app_version": ver,
            "first_utc": pr[0][0], "last_utc": pr[-1][0], "days": round((pr[-1][0] - pr[0][0]) / 86400, 2),
            "minutes": len(mins),
            "ms_per_min_median": _med(mins), "ms_per_min_p95": _q(mins, 0.95), "ms_per_min_max": max(mins),
            "m6_ms_median": _med(m6), "m6_ms_p95": _q(m6, 0.95), "m6_infer_ms_median": _med(inf),
            "freeze_ms_median": _med(fr), "seal_ms_median": _med(se), "seal_share": len(se) / len(pr),
            "peak_mb": (max(pss) / 1024) if pss else None,
            "ann_bytes_mean": (sum(ann) / len(ann)) if ann else None,
            "upload_bytes_per_point": (sum(int(u.get("body_bytes", 0)) for u in ups if int(u.get("points", 0)) > 0)
                                       / npts) if npts else None,
            "battery_pct_per_h": _drain([(r[0], r[8], r[9]) for r in pr]),
            "m6_passes": len(passes), "m6_parity_ok": (all(p.get("sets_ok") for p in passes) if passes else None),
            "m6_max_dp": max((p.get("max_dp", 0.0) for p in passes + bursts), default=None),
            "burst_infer_us_median": b.get("infer_us_median"), "burst_infer_us_p95": b.get("infer_us_p95"),
            "burst_load_ms": b.get("session_load_ms"),
            "burst_peak_mb": (b["peak_pss_kb"] / 1024) if b.get("peak_pss_kb") else None,
            "burst_parity_ok": b.get("sets_ok"),
        })
    return out


def write_phone_csv(con: sqlite3.Connection, path: Path) -> list[dict]:
    rows = phone_rows(con)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k) for k in COLUMNS})
    return rows


def main(argv=None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default="store/field.sqlite")
    ap.add_argument("--out", default="results/rq6/phone.csv")
    a = ap.parse_args(argv)
    con = sqlite3.connect(a.db)
    try:
        rows = write_phone_csv(con, Path(a.out))
    finally:
        con.close()
    for r in rows:
        print(f"{r['device']} {r['model']} {r['os']}: {r['minutes']} min over {r['days']} d, "
              f"{r['ms_per_min_median']:.2f} ms/min (p95 {r['ms_per_min_p95']:.2f}), peak {r['peak_mb']} MB, "
              f"ann {r['ann_bytes_mean']} B, M6 parity {r['m6_parity_ok']}")
    print(f"wrote {a.out}: {len(rows)} device(s)")
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
