"""RQ6 service mode: tokens and routes, S1-S13 (spec 09 §9.3), latency driver, H6 verdict."""
from __future__ import annotations

from importlib.util import find_spec

import pytest

from cpsedge.harness import rq6
from cpsedge.service import latency, security
from cpsedge.service.world import rules_policy


def test_auth_and_routes():
    env = security.make_env()
    c = env.core
    assert c.handle("POST", "/v1/read", None, {})[0] == 401
    assert c.handle("POST", "/v1/read", "nope", {})[0] == 401
    assert c.handle("POST", "/v1/read", "tok-an", {})[0] == 403            # an owner token cannot read
    assert c.handle("GET", "/v1/nowhere", "tok-binh")[0] == 404
    assert c.handle("POST", "/v1/read", "tok-binh", {"owner": "an"})[0] == 422
    st, r = security._read(env)
    assert st == 200 and r["pending"] is True and len(r["records"]) == 290
    assert c.handle("POST", f"/v1/requests/{r['request_id']}/poll", "tok-chi", {})[0] == 404   # not chi's request
    st, f = c.handle("POST", f"/v1/requests/{r['request_id']}/close", "tok-binh", {"now": security.iso(security.DAY, "15:06")})
    assert st == 200 and f["pending"] is False


def test_consumer_identity_comes_from_the_token():
    env = security.make_env()
    st, r = env.call("POST", "/v1/read", "tok-chi", {"owner": "an", "from": security.iso(security.DAY, "09:00"),
                                                     "to": security.iso(security.DAY, "10:00"),
                                                     "t_access": security.iso(security.DAY, "15:05"),
                                                     "consumer": {"id": "binh", "roles": ["supervisor"]}})
    assert st == 200 and r["records"] == []                                # chi is a customer: phi1 gives nothing


def test_s1_to_s13_pass():
    rows = security.run_all("core")
    bad = {r["id"]: r["evidence"] for r in rows if not r["passed"]}
    assert [r["id"] for r in rows] == [f"S{i}" for i in range(1, 14)]
    assert not bad, bad


@pytest.mark.skipif(find_spec("fastapi") is None or find_spec("httpx") is None, reason="FastAPI not installed")
def test_s1_to_s13_over_http():
    rows = security.run_all("http")
    assert all(r["passed"] for r in rows), {r["id"]: r["evidence"] for r in rows if not r["passed"]}


def test_rules_policy_counts():
    for n in (2, 8, 32):
        cedar, ir = rules_policy("x", n)
        assert len(ir.rules) == n and cedar.count("permit (") == n - 1 and cedar.count("forbid (") == 1


def test_latency_cell_and_h6(tmp_path):
    from cpsedge.service.world import synthetic_world
    w = synthetic_world(tmp_path, 2, 2, 8, seed=1)
    rows = latency.run_cell(w, "FROZEN", "1h", 4, 1, warmup=1)
    assert len(rows) == 4 and all(r["n_records"] == 60 and r["e2e_ms"] > 0 and r["pdp_ms"] is not None for r in rows)
    assert latency.run_cell(w, "FROZEN", "7d", 2, 1) == []                # does not fit in 2 days
    s = latency.summarize(rows)
    s24 = [dict(s[0], interval="24h")]
    cfg = {"h6": {"primary": {"arm": "FROZEN", "interval": "24h"}, "p95_ms_24h": 10_000}, "phone": {"min_minutes": 10}}
    v = rq6.h6(cfg, [{"id": "S1", "passed": True}], s24, [])
    assert v["service"] == "holds" and v["device"].startswith("no real-phone") and v["security_pass"] is True
    cfg["h6"]["p95_ms_24h"] = 0.0001
    assert rq6.h6(cfg, [], s24, [])["service"] == "fails"
    cfg["h6"].update(p95_ms_24h=None, phone_ms_per_min=5, phone_peak_mb=300)
    ph = [{"minutes": 20, "ms_per_min_median": 3.0, "peak_mb": 150, "m6_parity_ok": True}]
    v = rq6.h6(cfg, [], s24, ph)
    assert v["service"].startswith("no threshold") and v["device"] == "holds"
    ph[0]["m6_parity_ok"] = False
    assert rq6.h6(cfg, [], s24, ph)["device"] == "fails"
    # researcher phones ("PI-") count for "device" but are left out of "device_participants_only"
    ph = [{"minutes": 20, "ms_per_min_median": 3.0, "peak_mb": 150, "m6_parity_ok": True, "researcher": True},
          {"minutes": 20, "ms_per_min_median": "9.0", "peak_mb": "150", "m6_parity_ok": "True", "researcher": "False"}]
    v = rq6.h6(cfg, [], s24, ph)
    assert v["device"] == "fails" and v["device_participants_only"] == "fails" and v["participant_phones_measured"] == 1
    ph[1]["ms_per_min_median"] = "4.0"
    assert rq6.h6(cfg, [], s24, ph)["device_participants_only"] == "holds"
    assert rq6.h6(cfg, [], s24, ph[:1])["device_participants_only"].startswith("no real-phone")


def test_clone_world_copies_real_sets(tmp_path):
    import numpy as np
    import pandas as pd
    from cpsedge.service.world import clone_world

    t0 = int(pd.Timestamp("2026-10-01 00:00", tz="America/Los_Angeles").timestamp())
    def ann(seed):
        rng = np.random.default_rng(seed)
        t = t0 + np.arange(2 * 1440) * 60
        keep = rng.random(len(t)) > 0.2                                     # sampling gaps
        keep[600:700] = False                                               # one long gap (100 min): kept
        sets = [["true"] if (m % 1440) < 420 else ["false"] if (m % 1440) < 1100 else ["false", "true"]
                for m in range(len(t))]
        return pd.DataFrame({"t_utc": t[keep], "set": [s for s, k in zip(sets, keep) if k],
                             "p_hat": np.float32(0.7)})
    frames = {"es_a": ann(1), "es_b": ann(2)}
    (tmp_path / "owners.txt").write_text("# confirm\nes_a\nes_b\n")
    pd.DataFrame({"owner": ["es_a", "es_b"], "time_zone": ["America/Los_Angeles"] * 2, "included": [1, 1]}
                 ).to_csv(tmp_path / "owners.csv", index=False)
    w = clone_world(tmp_path / "w", 3, 2, 2, owners_file=str(tmp_path / "owners.txt"), annotations_dir=str(tmp_path),
                    owners_csv=str(tmp_path / "owners.csv"), read=lambda p: frames[p.stem])
    assert w.owners == ["clone0000", "clone0001", "clone0002"]
    from cpsedge.timecore import Interval
    from datetime import timedelta
    recs = w.records.as_role("pdp").query("clone0000", "location", Interval(w.start, w.start + timedelta(days=1)))
    mins = {int((r.t_utc - w.start).total_seconds() // 60) for r in recs}
    assert 1300 < len(recs) < 1440                                          # short gaps filled, the long one kept
    assert not any(600 < m < 690 for m in mins)
    by_min = {int((r.t_utc - w.start).total_seconds() // 60): r.record_id for r in recs}
    eff = {m: w.records.effective_set(by_min[m], "atHome") for m in (60, 800, 1200) if m in by_min}
    assert eff and all(v == ({60: [True], 800: [False], 1200: [False, True]}[m]) or sorted(v) == sorted(
        {60: [True], 800: [False], 1200: [False, True]}[m]) for m, v in eff.items())   # same LOCAL minute as the base
    rows = latency.run_cell(w, "FROZEN", "1h", 3, 1, warmup=0)
    assert len(rows) == 3
    man = (tmp_path / "w" / "records_es_n3_d2_g10.clones.tsv").read_text().splitlines()
    assert man[1:] == ["clone0000\tes_a\t0", "clone0001\tes_b\t0", "clone0002\tes_a\t1"]


def test_core_callable_from_another_thread():
    import threading
    env = security.make_env()
    out = {}
    th = threading.Thread(target=lambda: out.update(r=security._read(env)))
    th.start(); th.join()
    st, r = out["r"]
    assert st == 200 and len(r["records"]) == 290
