"""App v0.4 (RQ6): perf rows and M6 events through the server into phone.csv; old apps keep working."""
from __future__ import annotations

import csv
import json

from cpsedge.field.phone import COLUMNS, phone_rows, write_phone_csv
from cpsedge.field.server import FieldDB, dashboard

T0 = 1_764_300_000


def _body(i0: int, n: int, with_perf: bool = True) -> dict:
    pts, perf = [], []
    for i in range(i0, i0 + n):
        t = T0 + 60 * i
        pts.append({"t": t, "kind": "set", "set_geo": "both", "set_cp": "both", "home_src": "night", "in_work": 0,
                    "battery": 90 - i // 60, "charging": 0})
        perf.append({"t": t, "kind": "sealed" if i % 4 == 0 else "set", "freeze_us": 300, "m6_us": 1500 + i,
                     "m6_infer_us": 1200, "m6_set": "B", "ann_bytes": 210, "java_kb": 9000, "native_kb": 30000,
                     "battery": 90 - i // 60, "charging": 0, **({"seal_us": 800} if i % 4 == 0 else {}),
                     **({"pss_kb": 80_000 + i} if i % 15 == 0 else {})})
    evs = [{"t": T0, "kind": "m6_load", "detail": json.dumps({"ms": 350, "pss_kb": 70000, "model_sha_ok": True})},
           {"t": T0 + 60, "kind": "upload_bytes", "detail": json.dumps({"body_bytes": 50_000, "points": n})},
           {"t": T0 + 120, "kind": "m6_pass", "detail": json.dumps({"sets_ok": True, "max_dp": 2e-7, "pss_kb": 91000})},
           {"t": T0 + 180, "kind": "m6_burst", "detail": json.dumps(
               {"sets_ok": True, "max_dp": 1e-7, "infer_us_median": 900, "infer_us_p95": 1400,
                "session_load_ms": 120, "peak_pss_kb": 120_000})}]
    b = {"device": "dev-v04-aaaa", "name": "demo", "model": "Samsung SM-A546E", "sdk": 34, "app_version": "0.4.0",
         "points": pts, "labels": [], "events": evs}
    if with_perf:
        b["perf"] = perf
    return b


def test_perf_ingest_dashboard_and_phone_csv(tmp_path):
    db = FieldDB(":memory:")
    r = db.ingest(_body(0, 180), now=T0 + 3 * 3600)
    assert r["accepted"] == 180 and r["rejected"] == 0
    assert db._con.execute("SELECT COUNT(*) FROM perf").fetchone()[0] == 180
    db.ingest(_body(0, 180), now=T0 + 3 * 3600)                       # resend: no duplicate perf rows
    assert db._con.execute("SELECT COUNT(*) FROM perf").fetchone()[0] == 180
    st = db.stats(now=T0 + 3 * 3600)[0]
    assert st["perf_24h"]["n"] == 180 and st["perf_24h"]["m6_parity_ok"] is True
    assert "ms/điểm" in dashboard([st])
    rows = write_phone_csv(db._con, tmp_path / "phone.csv")
    (r0,) = rows
    assert r0["minutes"] == 180 and r0["os"] == "Android API 34"
    assert 1.5 < r0["ms_per_min_median"] < 3.0                        # 0.3 + 1.5..1.68 (+0.8 when sealed)
    assert r0["seal_share"] == 0.25 and r0["seal_ms_median"] == 0.8
    assert r0["peak_mb"] == 120_000 / 1024                            # the burst peak is the largest
    assert r0["ann_bytes_mean"] == 210 and r0["upload_bytes_per_point"] == 50_000 / 180
    assert r0["battery_pct_per_h"] is not None and r0["m6_parity_ok"] is True and r0["burst_parity_ok"] is True
    got = list(csv.DictReader(open(tmp_path / "phone.csv", encoding="utf-8")))
    assert list(got[0].keys()) == COLUMNS
    assert "lat" not in json.dumps(got)                               # no coordinates anywhere in phone.csv
    assert r0["researcher"] is False and "demo" not in json.dumps(got)  # the typed name never reaches phone.csv


def test_v03_app_without_perf_still_works():
    db = FieldDB(":memory:")
    b = _body(0, 10, with_perf=False)
    b["app_version"] = "0.3.1"
    b["events"] = []
    assert db.ingest(b, now=T0 + 3600)["accepted"] == 10
    assert phone_rows(db._con) == []
    st = db.stats(now=T0 + 3600)[0]
    assert st["perf_24h"] == {} and "app &lt; v0.4" in dashboard([st])


def test_bad_perf_row_is_rejected_not_fatal():
    db = FieldDB(":memory:")
    b = _body(0, 3)
    b["perf"][1]["m6_us"] = "abc"
    r = db.ingest(b, now=T0 + 600)
    assert r["accepted"] == 3 and r["rejected"] == 1
    assert db._con.execute("SELECT COUNT(*) FROM perf").fetchone()[0] == 2
