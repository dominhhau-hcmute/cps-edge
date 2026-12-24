"""Field server: ingest is idempotent, validates, needs the token; stats carry no coordinates."""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from cpsedge.field import FieldDB, dashboard, make_handler

NOW = 1_795_000_000


def batch(n=10, t0=NOW - 3600, step=60, **kw):
    return {"device": "dev-1", "name": "SV A", "model": "Pixel 7", "sdk": 34, "app_version": "0.1",
            "schedule": "T2-T6 08:00-17:00",
            "points": [{"t": t0 + i * step, "lat": 10.77, "lon": 106.70, "acc": 12.0, "provider": "fused",
                        "battery": 90 - i, "charging": 0, "in_work": 1} for i in range(n)], **kw}


def test_ingest_is_idempotent_and_validates():
    db = FieldDB(":memory:")
    r = db.ingest(batch(), now=NOW)
    assert r["accepted"] == 10 and r["duplicate"] == 0
    r = db.ingest(batch(), now=NOW)                       # phone retried after a lost response
    assert r["accepted"] == 0 and r["duplicate"] == 10
    b = batch(2)
    b["points"].append({"t": NOW, "lat": 200, "lon": 0})
    b["points"].append({"lat": 1})
    b["labels"] = [{"t": NOW - 10, "at_home": True}]
    r = db.ingest(b, now=NOW)
    assert r["rejected"] == 2 and r["labels"] == 1
    with pytest.raises(ValueError):
        db.ingest({"points": []}, now=NOW)


def test_stats_and_dashboard_have_no_coordinates():
    db = FieldDB(":memory:")
    db.ingest(batch(61, t0=NOW - 7200), now=NOW)
    db.ingest({**batch(0), "points": [{"t": NOW - 7200 + 60 * 60 + 600, "lat": 10.77, "lon": 106.70}],
               "events": [{"t": NOW, "kind": "service_start"}]}, now=NOW)
    s = db.stats(now=NOW)[0]
    assert s["n_points"] == 62 and s["gaps_over_5min"] == 1 and s["median_interval_s"] == 60
    assert s["battery_drop_per_h"] == pytest.approx(60.0)
    assert s["events"] == {"service_start": 1}
    assert "lat" not in json.dumps(s) and "10.77" not in json.dumps(s)
    page = dashboard([s])
    assert "10.77" not in page and "SV A" in page


def test_http_needs_token():
    db = FieldDB(":memory:")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(db, "secret-token"))
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        assert json.loads(urllib.request.urlopen(base + "/v1/health").read())["ok"]
        body = json.dumps(batch(3, t0=1_700_000_000)).encode()
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(urllib.request.Request(base + "/v1/ingest", body, {"X-Token": "wrong"}))
        assert e.value.code == 401
        r = urllib.request.urlopen(urllib.request.Request(base + "/v1/ingest", body,
                                                          {"X-Token": "secret-token",
                                                           "Content-Type": "application/json"}))
        assert json.loads(r.read())["accepted"] == 3
        assert "SV A" in urllib.request.urlopen(base + "/?token=secret-token").read().decode()
    finally:
        srv.shutdown()
