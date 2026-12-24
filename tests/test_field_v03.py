"""App v0.3: sealed evidence. Keys, commitment, ingest rules, consent requests, escrow, export."""
from __future__ import annotations

import os

import pytest

from cpsedge.field import FieldDB
from cpsedge.field import seal as S
from cpsedge.field.export import export_device

NOW = 1_795_400_000
DEV = "dev-v03"
MASTER = os.urandom(32)


def rec(t, kind, sg="both", sc="both", in_work=1, lat=None, lon=None, **kw):
    r = {"t": t, "kind": kind, "set_geo": sg, "set_cp": sc, "in_work": in_work, "home_src": "night", **kw}
    if lat is not None:
        r.update(lat=lat, lon=lon, acc=8.0)
    if kind == "sealed":
        r.update(S.seal(MASTER, DEV, t // 60, 10.8269, 106.6509, 9.0, 12.5, sg, sc))
    return r


def test_hkdf_matches_rfc5869_case1():
    okm = S.hkdf(bytes.fromhex("0b" * 22), bytes.fromhex("f0f1f2f3f4f5f6f7f8f9"), 42,
                 bytes.fromhex("000102030405060708090a0b0c"))
    assert okm.hex() == ("3cb25f25faacd57a90434f64d0362f2a2d2d0a90cf1a5a4c5db02d56ecc4c5bf"
                         "34007208d5b887185865")


def test_minute_keys_are_independent_and_day_scoped():
    m = 29_920_000
    k1, k2 = S.minute_key(MASTER, DEV, m), S.minute_key(MASTER, DEV, m + 1)
    assert k1 != k2 and k1 == S.minute_key_from_day(S.day_key(MASTER, m), DEV, m)
    assert S.day_key(MASTER, m) != S.day_key(MASTER, m + 1440)
    assert S.minute_key(MASTER, "other", m) != k1


def test_seal_open_and_tamper():
    m = 29_920_000
    s = S.seal(MASTER, DEV, m, 10.8269, 106.6509, 9.0, 12.5, "both", "true")
    k = S.minute_key(MASTER, DEV, m)
    o = S.open_minute(k, DEV, m, "both", "true", s["iv"], s["ct"], s["commit"])
    assert o.ok and abs(o.lat - 10.8269) < 1e-9 and o.d == 12.5
    assert not S.open_minute(S.minute_key(MASTER, DEV, m + 1), DEV, m, "both", "true", s["iv"], s["ct"],
                             s["commit"]).ok                                     # wrong minute key
    assert not S.open_minute(k, DEV, m, "false", "true", s["iv"], s["ct"], s["commit"]).ok   # sets altered (AAD)
    assert S.open_minute(k, DEV, m, "both", "true", s["iv"], s["ct"], "0" * 64).reason == "commitment mismatch"


def test_commitment_is_hiding():
    m = 29_920_000
    a = S.seal(MASTER, DEV, m, 10.8269, 106.6509, 9.0, 0, "both", "both")
    b = S.seal(MASTER, DEV, m, 10.8269, 106.6509, 9.0, 0, "both", "both")
    assert a["commit"] != b["commit"]                 # same place, fresh nonce: nothing to brute-force


def test_selftest_vector():
    s = S.seal(S.SELFTEST_MASTER, S.SELFTEST_DEVICE, S.SELFTEST_MINUTE, float(S.SELFTEST_LAT), float(S.SELFTEST_LON),
               5.0, 0.0, "both", "true")
    k = S.minute_key(S.SELFTEST_MASTER, S.SELFTEST_DEVICE, S.SELFTEST_MINUTE).hex()
    assert S.selftest_check(f"k={k};iv={s['iv']};ct={s['ct']};c={s['commit']}") == (True, "ok")
    assert not S.selftest_check(f"k={'00' * 32};iv={s['iv']};ct={s['ct']};c={s['commit']}")[0]
    assert not S.selftest_check("garbage")[0]


def test_ingest_enforces_the_rules():
    db = FieldDB(":memory:")
    good = [rec(NOW - 300, "set", in_work=0), rec(NOW - 240, "clear", "false", "false", lat=10.73, lon=106.72),
            rec(NOW - 180, "sealed", "both", "true")]
    bad = [rec(NOW - 120, "set", in_work=0, lat=10.7, lon=106.7),            # coordinates outside work hours
           rec(NOW - 110, "set", in_work=1),                                   # "set" only outside work hours
           rec(NOW - 100, "clear", "both", "both", lat=10.7, lon=106.7),       # clear needs set_geo == false
           rec(NOW - 90, "clear", "false", "false", in_work=0, lat=10.7, lon=106.7),
           {**rec(NOW - 80, "sealed"), "lat": 10.7, "lon": 106.7},             # sealed must not carry coordinates
           {**rec(NOW - 70, "sealed"), "commit": "xyz"},
           {**rec(NOW - 60, "sealed"), "in_work": 0},
           rec(NOW - 50, "set", "maybe", "both", in_work=0)]
    r = db.ingest({"device": DEV, "app_version": "0.3.0", "points": good + bad}, now=NOW)
    assert r["accepted"] == 3 and r["rejected"] == len(bad) and r["requests"] == []
    rows = db.export_points(DEV)
    assert [x[9] for x in rows] == ["set", "clear", "sealed"]
    assert rows[0][1] is None and rows[2][1] is None and rows[1][1] == 10.73


def test_selftest_event_and_dashboard():
    from cpsedge.field import dashboard

    db = FieldDB(":memory:")
    s = S.seal(S.SELFTEST_MASTER, S.SELFTEST_DEVICE, S.SELFTEST_MINUTE, float(S.SELFTEST_LAT), float(S.SELFTEST_LON),
               5.0, 0.0, "both", "true")
    k = S.minute_key(S.SELFTEST_MASTER, S.SELFTEST_DEVICE, S.SELFTEST_MINUTE).hex()
    db.ingest({"device": DEV, "points": [rec(NOW - 60, "set", in_work=0)],
               "events": [{"t": NOW, "kind": "crypto_selftest", "detail": f"k={k};iv={s['iv']};ct={s['ct']};c={s['commit']}"}]},
              now=NOW)
    st = db.stats(now=NOW)[0]
    assert st["crypto"] == "ok" and st["kinds_24h"] == {"set": 1}
    assert "tự kiểm OK" in dashboard([st])


def test_consent_request_opens_only_the_requested_minutes():
    db = FieldDB(":memory:")
    t0 = (NOW // 60) * 60 - 3600
    pts = [rec(t0 + 60 * i, "sealed", "both", "true") for i in range(30)]
    db.ingest({"device": DEV, "points": pts}, now=NOW)
    with pytest.raises(ValueError):
        db.add_request(DEV, t0, t0 + 2 * 86400, "too long", "NCS")
    rid = db.add_request(DEV, t0 + 600, t0 + 600 + 14 * 60 + 59, "kiem tra", "NCS", now=NOW)
    r = db.ingest({"device": DEV, "points": []}, now=NOW + 1)
    assert [q["id"] for q in r["requests"]] == [rid]
    # the phone sends keys for its range, plus one key outside it (must be ignored)
    keys = [{"t": m, "k": S.minute_key(MASTER, DEV, m).hex()} for m in range((t0 + 600) // 60, (t0 + 600) // 60 + 15)]
    keys.append({"t": t0 // 60, "k": S.minute_key(MASTER, DEV, t0 // 60).hex()})
    r = db.ingest({"device": DEV, "disclose": [{"id": rid, "keys": keys}]}, now=NOW + 2)
    assert r["disclosed"][0] == {"id": rid, "status": "done", "sealed": 15, "opened": 15, "bad": 0}
    assert r["requests"] == []
    got = db.disclosed(DEV)
    assert len(got) == 15 and got[0][0] == t0 + 600 and abs(got[0][1] - 10.8269) < 1e-9
    # replaying keys after the request is done changes nothing
    r = db.ingest({"device": DEV, "disclose": [{"id": rid, "keys": keys}]}, now=NOW + 3)
    assert r["disclosed"][0]["note"].startswith("not pending") and len(db.disclosed(DEV)) == 15


def test_refused_request_and_wrong_keys():
    db = FieldDB(":memory:")
    t0 = (NOW // 60) * 60 - 600
    db.ingest({"device": DEV, "points": [rec(t0 + 60 * i, "sealed") for i in range(5)]}, now=NOW)
    r1 = db.add_request(DEV, t0, t0 + 299, "a", "NCS", now=NOW)
    r2 = db.add_request(DEV, t0, t0 + 299, "b", "NCS", now=NOW)
    db.ingest({"device": DEV, "deny": [r1]}, now=NOW + 1)
    bad = [{"t": m, "k": os.urandom(32).hex()} for m in range(t0 // 60, t0 // 60 + 5)]
    r = db.ingest({"device": DEV, "disclose": [{"id": r2, "keys": bad}]}, now=NOW + 2)
    assert r["disclosed"][0]["opened"] == 0 and r["disclosed"][0]["bad"] == 5
    st = {q["id"]: q["status"] for q in db.requests(DEV)}
    assert st == {r1: "denied", r2: "done"} and db.disclosed(DEV) == []


def test_escrow_two_of_two(tmp_path):
    pd_, pub_d = S.escrow_keygen(str(tmp_path / "dpo"))
    pi_, pub_i = S.escrow_keygen(str(tmp_path / "ind"))
    esc = S.escrow_wrap(MASTER, open(pub_d).read(), open(pub_i).read())
    db = FieldDB(str(tmp_path / "f.sqlite"))
    t0 = (NOW // 60) * 60 - 600
    db.ingest({"device": DEV, "name": "hau", "points": [rec(t0 + 60 * i, "sealed") for i in range(5)],
               "escrow": esc}, now=NOW)
    db.close()
    from cpsedge.field.admin import main
    from datetime import datetime
    from zoneinfo import ZoneInfo
    f = lambda t: datetime.fromtimestamp(t, ZoneInfo("Asia/Ho_Chi_Minh")).strftime("%Y-%m-%d %H:%M")  # noqa: E731
    assert main(["--db", str(tmp_path / "f.sqlite"), "escrow-open", "--device", "hau", "--from", f(t0),
                 "--to", f(t0 + 120), "--reason", "mat may", "--requester", "DPO+DL", "--dpo-key", pd_,
                 "--ind-key", pi_]) == 0
    db = FieldDB(str(tmp_path / "f.sqlite"))
    assert len(db.disclosed(DEV)) == 3 and db.requests(DEV)[0]["source"] == "escrow"
    assert db.pending_requests(DEV) == []                 # escrow openings are never shown to the phone
    with pytest.raises(ValueError):                       # one share alone is useless
        S.escrow_unwrap(esc["dpo"], esc["ind"], open(pd_, "rb").read(), open(pd_, "rb").read())
    assert db.forget(DEV)["points"] == 5 and db.export_points(DEV) == []


@pytest.mark.parametrize("pdp", [False, True])
def test_export_reads_the_phone_sets(pdp):
    if pdp:
        pytest.importorskip("z3")
    t0 = 1_795_194_000                              # 2026-11-21 00:00 +07 (Saturday)
    pts, labs = [], []
    for i in range(2 * 1440):
        t, mnt = t0 + 60 * i, i % 1440
        home = mnt < 8 * 60 or mnt >= 18 * 60
        work = 8 * 60 <= mnt < 17 * 60
        if not work:
            pts.append((t + 5, None, None, None, 0, None, None, 0, "night", "set", "true" if home else "false", "both"))
        elif home:
            pts.append((t + 5, None, None, None, 1, None, None, 0, "night", "sealed", "true", "true"))
        else:
            pts.append((t + 5, 10.73, 106.72, 8.0, 1, None, None, 0, "night", "clear", "false", "false"))
        if mnt in (7 * 60, 10 * 60, 20 * 60):
            labs.append((t, home))
    g, s = export_device(DEV, "SV", "T2-T7 08:00-17:00", pts, labs, "Asia/Ho_Chi_Minh", use_pdp=pdp)
    assert s["home_from"] == "phone-night" and s["kinds"]["set"] > 0 and s["kinds"]["clear"] > 0
    assert s["all_geofence_wrong_release"] == 0 and s["all_cp_wrong_release"] == 0
    away = g[(g["set_geofence"] == "false") & g["in_work"]]
    assert len(away) and (away["decision_geofence"] == "release").all()
    assert g["dist_m"].isna().all()                  # the server never learns distances in v0.3
    if pdp:
        assert s["pdp"]["pdp_geofence"]["mismatch_vs_rule"] == 0 == s["pdp"]["pdp_cp"]["mismatch_vs_rule"]
        assert s["pdp"]["pdp_geofence"]["counts"].get("release", 0) > 0
