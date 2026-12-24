"""field export: minute grid, labels, home learning, three kinds of set, decisions, report without coordinates."""
from __future__ import annotations

import math

import numpy as np

from cpsedge.field import FieldDB
from cpsedge.field.export import decide, export_all, export_device, parse_schedule, sets_cp, sets_geofence

HOME = (10.8269, 106.6509)
WORK = (10.7800, 106.6710)
T0 = 1_795_194_000            # 2026-11-21 00:00 in Asia/Ho_Chi_Minh (UTC+7)


def jit(c, rng, m=10):
    return c[0] + rng.normal(0, m / 111_000), c[1] + rng.normal(0, m / 111_000)


def day_points(days=2, seed=0):
    rng = np.random.default_rng(seed)
    pts, labs = [], []
    for i in range(days * 1440):
        t = T0 + 60 * i
        mnt = i % 1440
        at_home = mnt < 8 * 60 or mnt >= 18 * 60
        lat, lon = jit(HOME if at_home else WORK, rng)
        if i % 37 == 0:
            continue                                       # a few minutes without a fix
        pts.append((t + 5, lat, lon, 12.0, 1))
        if mnt in (7 * 60, 12 * 60, 20 * 60, 22 * 60, 10 * 60):
            labs.append((t, at_home))
    return pts, labs


def test_schedule():
    s = parse_schedule("T2-T7 07:30-16:30")
    assert s.days == frozenset(range(6)) and s.start == 450 and s.end == 990
    assert parse_schedule("").in_work(0, 600) and not parse_schedule("").in_work(5, 600)


def test_sets_and_decisions():
    assert sets_geofence(np.array([10, 300, 60, np.nan]), np.array([12, 12, 12, 12]), 50, 5) == \
        ["true", "false", "both", "both"]
    assert sets_cp(np.array([5, 900, 100]), 50, -500) == ["true", "false", "both"]
    assert sets_cp(np.array([5]), math.inf, math.inf) == ["both"]
    assert [decide(True, "false"), decide(True, "true"), decide(True, "both"), decide(False, "false")] == \
        ["release", "redact", "withhold", "redact"]


def test_export_device_learns_home_and_never_releases_at_home():
    pts, labs = day_points()
    g, s = export_device("dev", "SV", "T2-T7 08:00-17:00", pts, labs, "Asia/Ho_Chi_Minh")
    assert s["status"] == "ok" and s["home_from"] == "night" and 50 <= s["r_m"] < 70
    assert s["days"] == 2 and s["labelled_home"] > 0
    assert s["all_geofence_wrong_release"] == 0 and s["all_geofence_coverage"] == 1.0
    assert "lat" not in g.columns and "lon" not in g.columns
    work = g[(g["minute_local"] == 600) & (g["date_local"] == "2026-11-21")].iloc[0]
    assert work["in_work"] and work["set_geofence"] == "false" and work["decision_geofence"] == "release"


def test_before_any_night_home_comes_from_labels():
    pts, labs = day_points(1)
    afternoon = [p for p in pts if p[0] >= T0 + 15 * 3600]
    labs = [(T0 + 20 * 3600, True), (T0 + 22 * 3600, True)]
    g, s = export_device("dev", "SV", "T2-T6 08:00-17:00", afternoon, labs, "Asia/Ho_Chi_Minh")
    assert s["home_from"] == "labels" and s["r_m"] is not None


def test_export_all_writes_report_without_coordinates(tmp_path):
    db = FieldDB(tmp_path / "f.sqlite")
    pts, labs = day_points()
    db.ingest({"device": "abcdef12-x", "name": "SV A", "schedule": "T2-T7 08:00-17:00",
               "points": [{"t": t, "lat": a, "lon": b, "acc": c, "in_work": w} for t, a, b, c, w in pts],
               "labels": [{"t": t, "at_home": h} for t, h in labs]}, now=T0 + 3 * 86400)
    db.close()
    rows = export_all(tmp_path / "f.sqlite", tmp_path / "out")
    assert rows[0]["status"] == "ok"
    page = (tmp_path / "out" / "report.html").read_text(encoding="utf-8")
    assert "SV A" in page and "<svg" in page and "10.82" not in page and "106.65" not in page
    csv = (tmp_path / "out" / "abcdef12.minutes.csv").read_text()
    assert "10.82" not in csv


def test_real_pdp_agrees_with_the_rule_and_releases_only_away_in_work_hours():
    pts, labs = day_points()
    g, s = export_device("dev12345", "SV", "T2-T7 08:00-17:00", pts, labs, "Asia/Ho_Chi_Minh",
                         attributes_path="schema/attributes.yaml")
    pdp = s["pdp"]
    assert pdp["pdp_geofence"]["mismatch_vs_rule"] == 0 and pdp["pdp_cp"]["mismatch_vs_rule"] == 0
    assert pdp["pdp_geofence"]["requests"] > 100 and pdp["pdp_geofence"]["records"] == g["has_fix"].sum()
    c = pdp["pdp_geofence"]["counts"]
    assert c.get("release", 0) > 0 and c.get("redact", 0) > 0
    rel = g[g["pdp_geofence"] == "release"]
    assert rel["in_work"].all() and (rel["set_geofence"] == "false").all()
    assert s["all_geofence_wrong_release"] == 0
    assert 'context.atHome' in pdp["policy_cedar"]


def test_schedule_with_sunday():
    assert parse_schedule("T2-CN 08:00-23:59").days == frozenset(range(7))
    s = parse_schedule("T2-T6+CN 08:00-17:00")
    assert s.days == frozenset({0, 1, 2, 3, 4, 6}) and s.end == 1020
    assert parse_schedule("T2-T7 08:00-23:59").days == frozenset(range(6))


def test_minutes_with_a_fix_are_records_even_before_home_is_known():
    """No night, no 'at home' label: home unknown -> every record withheld in work hours, none dropped."""
    pts, _ = day_points(1)
    pts = [p for p in pts if T0 + 19 * 3600 <= p[0] < T0 + 19 * 3600 + 600]       # 10 minutes, Saturday 19:00
    g, s = export_device("dev12345", "SV", "T2-CN 08:00-23:59", pts, [(T0 + 19 * 3600, False)], "Asia/Ho_Chi_Minh")
    assert s["home_from"] == "none"
    pdp = s["pdp"]["pdp_geofence"]
    assert pdp["records"] == int(g["has_fix"].sum()) > 0
    assert pdp["counts"] == {"withhold": pdp["records"]} and pdp["mismatch_vs_rule"] == 0
