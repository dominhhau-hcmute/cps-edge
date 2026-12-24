"""RQ3 runner end to end on a one-owner world (W2, simulated owner, M14), parquet inputs typed like the real files."""
from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from importlib.util import find_spec
from pathlib import Path

import pandas as pd
import pytest

import running_example as ex
from cpsedge.contracts import Annotation, Record, load_sources
from cpsedge.contracts.records import record_id_of
from cpsedge.enterprise_sim import EnterpriseSim
from cpsedge.harness.rq3 import Rq3Config, run_rq3, summarize
from cpsedge.policy_store import PolicyStore, make_artifact
from cpsedge.record_store import RecordStore
from cpsedge.timecore import Interval, format_utc, iter_records, to_local
from cpsedge.workloads import owner_setup, w2, window_from_times, write_jsonl

UTC = timezone.utc
HAS_CEDAR = find_spec("cedarpy") is not None
SOURCES = load_sources("schema/sources.yaml")
Z = "2026-11-03"


@pytest.fixture()
def cfg(tmp_path, monkeypatch):
    rows = []
    for t in iter_records(Interval(ex.utc(Z, "08:00"), ex.utc(Z, "15:00"))):
        s, home = ex.athome_set(to_local(t, ex.ZONE).minute)
        rows.append((t, home, s))
    rs = RecordStore(tmp_path / "records.sqlite", ex.SCHEMA, SOURCES, role="device")
    items = []
    for t, _, s in rows:
        r = record_id_of("an", "location", t)
        rec = Record.model_validate({"record_id": r, "owner": "an", "stream": "location", "t_utc": format_utc(t),
                                     "payload": {}})
        ann = Annotation.model_validate({
            "record_id": r, "attr": "atHome", "set": s, "provenance": "estimated", "method": "aci",
            "eps": {"true": 0.01, "false": 0.05}, "q_hat": {"true": 0.93, "false": 0.80}, "model": "m",
            "created_utc": format_utc(t)})
        items.append((rec, [ann], ex.scores(s)))
    rs.put_many(items)
    rs.close()
    ps = PolicyStore(tmp_path / "policy.sqlite", ex.SCHEMA, verify_cedar=HAS_CEDAR)
    ps.add_version("an", make_artifact("an", 1, datetime(2026, 1, 1, tzinfo=UTC), ex.PHI1_CEDAR, ex.SCHEMA,
                                       ir=None if HAS_CEDAR else ex.PHI1_IR))
    ps.close()
    epochs = [int(t.timestamp()) for t, _, _ in rows]
    frames = {}
    data = tmp_path / "data"
    tp = data / "truth" / "extrasensory" / "an.parquet"
    ap = data / "annotations" / "aci" / "an.parquet"
    frames[str(tp)] = pd.DataFrame({"t_utc": pd.Series(epochs, dtype="int64"),
                                    "label_atHome": pd.array([h for _, h, _ in rows], dtype="boolean")})
    frames[str(ap)] = pd.DataFrame({"t_utc": epochs, "attr": "atHome",
                                    "set": [[("true" if v else "false") for v in s] for _, _, s in rows],
                                    "qhat_json": json.dumps({"true": 0.93, "false": 0.80}),
                           "eps_json": json.dumps({"true": 0.01, "false": 0.05})})
    for p in (tp, ap):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"")
    (ap.parent / "an.calibration.json").write_text(json.dumps(
        {"cal_scores": {"true": [i / 200 for i in range(200)], "false": [i / 400 for i in range(400)]}}),
        encoding="utf-8")
    real = pd.read_parquet
    monkeypatch.setattr(pd, "read_parquet", lambda path, columns=None, **kw:
                        (frames[str(Path(path))][columns].copy() if columns else frames[str(Path(path))].copy())
                        if str(Path(path)) in frames else real(path, columns=columns, **kw))
    sim = EnterpriseSim(20261106, {"an": ex.ZONE}, 2026)
    win = window_from_times("an", ex.ZONE, [r[0] for r in rows])
    wl = tmp_path / "workloads"
    write_jsonl(w2(owner_setup(win, sim, ex.PHI1_IR, ex.SCHEMA), 1), wl / "W2" / "an.jsonl")
    owners_csv = tmp_path / "owners.csv"
    owners_csv.write_text("owner,time_zone,included\nan,Asia/Ho_Chi_Minh,1\n", encoding="utf-8")
    arms = ["FROZEN", "KLEENE", "FRESH-VETO"] + (["BDD"] if find_spec("dd") else []) + \
        (["PARTIAL"] if HAS_CEDAR else [])
    return Rq3Config(owners=["an"], arms=arms, acq=["ALL", "MIN", "COST"], budgets=[2], eta_tests=[0.10],
                     outages="burst", owner={"p_answer": [0.7, 0.1, 0.2], "delay_median_s": 600, "delay_sigma": 1.0},
                     theta_s=3600, method="aci", records_store=str(tmp_path / "records.sqlite"),
                     policy_store=str(tmp_path / "policy.sqlite"), data_root=str(data), workloads_dir=str(wl),
                     out_dir=str(tmp_path / "results"), version="test", config_path="configs/rq3/pilot.yaml",
                     config_sha256="abc", owners_csv=str(owners_csv))


def _cell(rows, arm, acq, budget=None, eta=0.0):
    return next(r for r in rows if (r["arm"], r["acq"], r["budget"], r["eta_test"]) == (arm, acq, budget, eta))


def test_rq3_end_to_end(cfg):
    res = run_rq3(cfg, log=lambda *a: None)
    assert res.errors == {} and res.failed_checks == []
    assert len(res.rows) == len(cfg.arms) * 3 + 2
    base = _cell(res.rows, "FROZEN", "COST")
    assert base["n_requests"] > 50 and base["prompts"] > 0 and 0 < base["utility"] <= 1
    assert base["withhold_rate"] > 0 and base["mrf"] is not None
    assert base["outside_L_unconsented"] == 0
    # the source files are untouched: every cell starts from the same stores
    assert _cell(res.rows, "FROZEN", "ALL")["requested"] == base["requested"]
    # budget 2 per owner-day: some tickets wait for the next digest -> slower resolution
    b2 = _cell(res.rows, "FROZEN", "COST", 2)
    assert b2["ttr_s_median"] >= base["ttr_s_median"]
    # stress: wrong testimony cannot lower the wrong releases
    st = _cell(res.rows, "FROZEN", "COST", None, 0.10)
    assert st["wrong_releases"] >= base["wrong_releases"]
    for k in ("tradeoff", "utility", "burden", "stress", "summary", "contract_checks"):
        assert res.paths[k].exists()
    with open(res.paths["stress"], encoding="utf-8") as f:
        assert {r["eta_test"] for r in csv.DictReader(f)} == {"0.0", "0.1"}
    acq = (cfg.run_dir / "raw" / "an" / "acquisition.jsonl").read_text(encoding="utf-8").splitlines()
    assert acq and all("cell" in json.loads(x) for x in acq)
    sm = summarize(res.rows)
    assert any(s["arm"] == "FROZEN" and s["acq"] == "COST" for s in sm)


def test_rq3_replay_identical(cfg):
    a = run_rq3(cfg, log=lambda *a: None).rows
    b = run_rq3(cfg, log=lambda *a: None).rows
    assert a == b
