"""App v0.2: home learned on the phone, points near home sent without coordinates, label undo, coarse fixes."""
from __future__ import annotations

import sqlite3

import numpy as np
import pytest

from cpsedge.field import FieldDB, dashboard
from cpsedge.field.export import export_device, sets_geofence

NOW = 1_795_000_000
T0 = 1_795_194_000            # 2026-11-21 00:00 +07


def test_masked_points_are_stored_without_coordinates():
    db = FieldDB(":memory:")
    b = {"device": "d2", "name": "SV", "app_version": "0.2.0", "schedule": "T2-T6 08:00-17:00", "points": [
        {"t": NOW - 120, "masked": True, "d_home": 12.5, "home_r": 60, "home_src": "night", "acc": 10, "in_work": 0},
        {"t": NOW - 60, "masked": True, "home_src": "none", "acc": 10, "in_work": 1},          # home not learned
        {"t": NOW, "masked": False, "lat": 10.73, "lon": 106.72, "d_home": 5200, "home_r": 60,
         "home_src": "night", "acc": 8, "in_work": 1},
        {"t": NOW - 30, "masked": False, "acc": 8},                                            # no coords -> bad
        {"t": NOW - 20, "masked": True, "d_home": -3},                                         # bad distance
    ]}
    r = db.ingest(b, now=NOW)
    assert r["accepted"] == 3 and r["rejected"] == 2
    rows = db.export_points("d2")
    assert [x[1] is None for x in rows] == [True, True, False]
    assert [x[7] for x in rows] == [1, 1, 0] and rows[0][5] == 12.5
    st = db.stats(now=NOW)[0]
    assert abs(st["masked_frac_24h"] - 2 / 3) < 1e-9 and st["with_coords_24h"] == 1
    assert "10.73" not in dashboard(db.stats(now=NOW))


def test_label_undone_after_upload_deletes_the_label():
    db = FieldDB(":memory:")
    db.ingest({"device": "d3", "points": [{"t": NOW, "masked": True}], "labels": [{"t": NOW - 5, "at_home": True}]},
              now=NOW)
    assert len(db.export_labels("d3")) == 1
    db.ingest({"device": "d3", "events": [{"t": NOW + 1, "kind": "label_undone", "detail": str(NOW - 5)}]},
              now=NOW + 2)
    assert db.export_labels("d3") == []


def test_v01_database_is_refused(tmp_path):
    p = tmp_path / "old.sqlite"
    c = sqlite3.connect(p)
    c.execute("CREATE TABLE points (device TEXT, t_utc INTEGER, lat REAL NOT NULL, lon REAL NOT NULL, acc REAL, "
              "provider TEXT, battery INTEGER, charging INTEGER, in_work INTEGER, received INTEGER, "
              "PRIMARY KEY(device, t_utc))")
    c.commit()
    c.close()
    with pytest.raises(RuntimeError, match="v0.1"):
        FieldDB(str(p))


def phone_points(days=2):
    """Phone-side distances: at home 0-30 m (masked), at work 5 km (coordinates sent)."""
    rng = np.random.default_rng(1)
    pts, labs = [], []
    for i in range(days * 1440):
        t, m = T0 + 60 * i, i % 1440
        home = m < 8 * 60 or m >= 18 * 60
        if home:
            pts.append((t + 5, None, None, 12.0, 0, float(rng.uniform(0, 30)), 60.0, 1, "night"))
        else:
            pts.append((t + 5, 10.73, 106.72, 12.0, 1, 5200.0, 60.0, 0, "night"))
        if m in (7 * 60, 10 * 60, 20 * 60):
            labs.append((t, home))
    return pts, labs


def test_export_uses_the_phone_home_and_never_releases_at_home():
    pts, labs = phone_points()
    g, s = export_device("d2", "SV", "T2-T7 08:00-17:00", pts, labs, "Asia/Ho_Chi_Minh", use_pdp=False)
    assert s["home_from"] == "phone-night" and s["r_m"] == 60.0
    assert 0.5 < s["masked_frac"] < 0.7
    assert g["has_fix"].all()                              # masked minutes are still records
    home = g[g["dist_m"] < 60]
    assert (home["set_geofence"] == "true").all() and (home["decision_geofence"] != "release").all()
    away = g[(g["dist_m"] > 1000) & g["in_work"]]
    assert len(away) > 0 and (away["decision_geofence"] == "release").all()
    assert s["all_geofence_wrong_release"] == 0


def test_coarse_fix_is_unsure():
    assert sets_geofence(np.array([5000.0, 5000.0]), np.array([20.0, 300.0]), 60, 5, max_acc=100) == \
        ["false", "both"]
    assert sets_geofence(np.array([10.0, 5000.0]), np.array([12.0, 12.0]), np.array([60.0, np.nan]), 5) == \
        ["true", "both"]
