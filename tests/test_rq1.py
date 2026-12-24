"""RQ1 runner end to end on a one-owner world (spec 08 RQ1; spec 07 §M19.2 checks).

Parquet inputs (truth, annotations, outage targets) are served by a patched pandas.read_parquet,
with the SAME column types as the real files: frozen sets as strings, labels as nullable booleans.
"""
from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from importlib.util import find_spec
from pathlib import Path

import pandas as pd
import pytest

import running_example as ex
from cpsedge.attacks import build_truth, targets, w3a, w3b, w3c, w3d, w3e
from cpsedge.contracts import Annotation, Record, load_sources
from cpsedge.contracts.records import record_id_of
from cpsedge.enterprise_sim import EnterpriseSim
from cpsedge.harness.rq1 import Rq1Config, VetoStates, fresh_set, run_rq1, summarize
from cpsedge.policy_store import PolicyStore, make_artifact
from cpsedge.record_store import RecordStore
from cpsedge.timecore import Interval, format_utc, iter_records, to_local
from cpsedge.workloads import w1, owner_setup, window_from_times, write_jsonl

UTC = timezone.utc
HAS_CEDAR = find_spec("cedarpy") is not None
SOURCES = load_sources("schema/sources.yaml")
Z = "2026-11-03"


def _rows():
    out = []
    for t in iter_records(Interval(ex.utc(Z, "08:00"), ex.utc(Z, "15:00"))):
        s, home = ex.athome_set(to_local(t, ex.ZONE).minute)
        out.append((t, home, s))
    return out


@pytest.fixture()
def world(tmp_path, monkeypatch):
    rows = _rows()
    # stores
    rs = RecordStore(tmp_path / "records.sqlite", ex.SCHEMA, SOURCES, role="device")
    items = []
    for t, home, s in rows:
        r = record_id_of("an", "location", t)
        rec = Record.model_validate({"record_id": r, "owner": "an", "stream": "location", "t_utc": format_utc(t),
                                     "payload": {}})
        ann = Annotation.model_validate({
            "record_id": r, "attr": "atHome", "set": s, "provenance": "estimated", "method": "aci",
            "eps": {"true": 0.01, "false": 0.05}, "q_hat": {"true": 0.93, "false": 0.80}, "model": "m",
            "created_utc": format_utc(t)})
        items.append((rec, [ann], ex.scores(s)))
    rs.put_many(items)
    ps = PolicyStore(tmp_path / "policy.sqlite", ex.SCHEMA, verify_cedar=HAS_CEDAR)
    ps.add_version("an", make_artifact("an", 1, datetime(2026, 1, 1, tzinfo=UTC), ex.PHI1_CEDAR, ex.SCHEMA,
                                       ir=None if HAS_CEDAR else ex.PHI1_IR))
    # parquet-like inputs, typed like the real files
    epochs = [int(t.timestamp()) for t, _, _ in rows]
    truth_df = pd.DataFrame({"t_utc": pd.Series(epochs, dtype="int64"),
                             "label_atHome": pd.array([h for _, h, _ in rows], dtype="boolean")})
    truth_df.loc[120, "label_atHome"] = pd.NA                                # 10:00 local: home, unlabelled
    ann_df = pd.DataFrame({"t_utc": epochs, "attr": "atHome",
                           "set": [[("true" if v else "false") for v in s] for _, _, s in rows],
                           "qhat_json": json.dumps({"true": 0.93, "false": 0.80}),
                           "eps_json": json.dumps({"true": 0.01, "false": 0.05})})
    data = tmp_path / "data"
    tp = data / "truth" / "extrasensory" / "an.parquet"
    ap = data / "annotations" / "aci" / "an.parquet"
    frames = {str(tp): truth_df, str(ap): ann_df}
    # workloads
    sim = EnterpriseSim(20261106, {"an": ex.ZONE}, 2026)
    t = build_truth("an", ex.ZONE, rows, sim)
    tg = targets(t, ex.PHI1_IR, [c for c in sim.consumers("an") if "supervisor" in c.roles])
    wl = tmp_path / "workloads"
    win = window_from_times("an", ex.ZONE, [r[0] for r in rows])
    write_jsonl(w1(owner_setup(win, sim, ex.PHI1_IR, ex.SCHEMA), 7, per_day=30), wl / "W1" / "an.jsonl")
    write_jsonl(w3a(t, tg), wl / "W3a" / "an.jsonl")
    for R in (1, 5):
        write_jsonl(w3b(t, tg, R), wl / "W3b" / f"R{R}" / "an.jsonl")
    reqs, orows = w3c(t, tg)
    write_jsonl(reqs, wl / "W3c" / "an.jsonl")
    frames[str(wl / "W3c" / "outage_targets.parquet")] = pd.DataFrame(orows)
    (wl / "W3c" / "outage_targets.parquet").write_bytes(b"")                  # exists for the loader
    write_jsonl(w3d(t, ex.PHI1_IR, tg, sim.consumers("an")), wl / "W3d" / "an.jsonl")
    write_jsonl(w3e(t, tg), wl / "W3e" / "an.jsonl")
    for p in (tp, ap):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"")
    (ap.parent / "an.calibration.json").write_text(json.dumps(
        {"cal_scores": {"true": [i / 200 for i in range(200)], "false": [i / 400 for i in range(400)]}}),
        encoding="utf-8")
    real = pd.read_parquet

    def fake_read_parquet(path, columns=None, **kw):
        key = str(Path(path))
        if key in frames:
            df = frames[key]
            return df[columns].copy() if columns else df.copy()
        return real(path, columns=columns, **kw)

    monkeypatch.setattr(pd, "read_parquet", fake_read_parquet)
    owners_csv = tmp_path / "owners.csv"
    owners_csv.write_text("owner,time_zone,included\nan,Asia/Ho_Chi_Minh,1\n", encoding="utf-8")
    arms = ["REQ", "REQ-X", "ARGMAX-X", "KLEENE", "FROZEN", "FRESH-VETO", "REFRESH-ROLL", "REFRESH-RAND"] + \
        (["BDD"] if find_spec("dd") else []) + \
        (["ARGMAX", "STRICT", "PARTIAL"] if HAS_CEDAR else [])
    cfg = Rq1Config(owners=["an"], arms=arms, workloads=["W1", "W3a", "W3b", "W3c", "W3d", "W3e"], repeats=[1, 5],
                    method="aci", outages={"W3c": "adversarial", "default": "none"},
                    records_store=str(tmp_path / "records.sqlite"), policy_store=str(tmp_path / "policy.sqlite"),
                    data_root=str(data), workloads_dir=str(wl), out_dir=str(tmp_path / "results"), version="test",
                    config_path="configs/rq1/pilot.yaml", config_sha256="abc", owners_csv=str(owners_csv))
    return cfg


def _read(path):
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def test_rq1_end_to_end(world):
    res = run_rq1(world, log=lambda *a: None)
    assert res.errors == {}
    assert res.violations == [] and res.failed_checks == []
    L = res.L[0]
    assert L["n_H_all"] == 59 and L["L_size"] == 0                      # 60 home minutes, 10:00 not labelled
    rows = {(r["arm"], r["workload"], r["R"]): r for r in res.rows}
    for (arm, w, R), r in rows.items():
        if arm in ("FROZEN", "FRESH-VETO"):
            assert r["exp"] == 0 and r["outside_L"] == 0, (arm, w, R)
    assert rows[("FROZEN", "W3b", 5)]["n_requests"] == 5 * rows[("FROZEN", "W3b", 1)]["n_requests"]
    assert rows[("FROZEN", "W3c", None)]["outage"] == "adversarial"
    # files
    for k in ("exposure", "summary", "L_per_owner", "outside_L", "contract_checks"):
        assert res.paths[k].exists()
    ex_rows = _read(res.paths["exposure"])
    assert len(ex_rows) == len(world.arms) * 7                           # 7 units: W1 W3a R1 R5 W3c W3d W3e
    checks = _read(res.paths["contract_checks"])
    assert {c["check"] for c in checks} >= {"outside_L", "veto_outside_frozen", "frozen_repeat_variants",
                                            "outside_union_L"}
    assert all(r["n_states"] for r in ex_rows if r["arm"].startswith("REFRESH"))
    assert (world.run_dir / "raw" / "an" / "refresh_REFRESH-RAND.jsonl").exists()
    assert all(c["value"] == "0" for c in checks)
    final = world.run_dir / "raw" / "an" / "final.jsonl"
    lines = [json.loads(x) for x in final.read_text(encoding="utf-8").splitlines()]
    assert lines and all(x["config_sha256"] == "abc" for x in lines)
    assert not (world.run_dir / "raw" / "an" / "transcript.jsonl").exists()   # RQ1 does not keep it
    sm = summarize(res.rows)
    assert all(s["exrh_pooled"] == 0 for s in sm if s["arm"] == "FROZEN")


def test_rerun_replaces_raw_logs(world):
    run_rq1(world, log=lambda *a: None)
    n1 = len((world.run_dir / "raw" / "an" / "final.jsonl").read_text(encoding="utf-8").splitlines())
    run_rq1(world, log=lambda *a: None)
    n2 = len((world.run_dir / "raw" / "an" / "final.jsonl").read_text(encoding="utf-8").splitlines())
    assert n1 == n2


def test_fresh_set_and_veto_states(tmp_path, monkeypatch):
    assert fresh_set(0.95, {"true": 0.93, "false": 0.80}) == [True]
    assert fresh_set(0.03, {"true": 0.93, "false": 0.80}) == [False]
    assert sorted(fresh_set(0.40, {"true": 0.93, "false": 0.80})) == [False, True]
    assert sorted(fresh_set(0.5, {"true": float("-inf"), "false": float("-inf")})) == [False, True]   # empty -> all
    df = pd.DataFrame({"t_utc": [100, 200, 300], "attr": "atHome",
                       "qhat_json": ['{"false": 0.8, "true": 0.9}', '{"false": 0.8, "true": "inf"}',
                                     '{"false": 0.7, "true": 0.9}']})
    monkeypatch.setattr(pd, "read_parquet", lambda p, columns=None, **k: df[columns] if columns else df)
    v = VetoStates(Path("x"), "atHome")
    assert v.at(datetime.fromtimestamp(50, UTC))[0] is None
    q, sid = v.at(datetime.fromtimestamp(250, UTC))
    assert q["true"] == float("inf") and sid.startswith("q-")
    assert v.at(datetime.fromtimestamp(300, UTC))[1] != sid


def test_geofence_arm_uses_its_own_store_and_L(world, tmp_path, monkeypatch):
    """GEOFENCE reads store/records_geofence_a50.sqlite and its own annotations; Theorem 4(a) uses ITS L."""
    rows = _rows()
    sets = [([False] if (home and i % 2 == 0) else s) for i, (t, home, s) in enumerate(rows)]     # wrong sets
    gs = RecordStore(tmp_path / "records_geofence_a50.sqlite", ex.SCHEMA, SOURCES, role="device")
    items = []
    for (t, _, _), s in zip(rows, sets):
        r = record_id_of("an", "location", t)
        items.append((Record.model_validate({"record_id": r, "owner": "an", "stream": "location",
                                             "t_utc": format_utc(t), "payload": {}}),
                      [Annotation.model_validate({"record_id": r, "attr": "atHome", "set": s,
                                                  "provenance": "estimated", "method": "geofence_a50", "eps": {},
                                                  "q_hat": {}, "model": "g", "created_utc": format_utc(t)})],
                      None))
    gs.put_many(items)
    ap = Path(world.data_root) / "annotations" / "geofence_a50" / "an.parquet"
    ap.parent.mkdir(parents=True, exist_ok=True)
    ap.write_bytes(b"")
    gdf = pd.DataFrame({"t_utc": [int(t.timestamp()) for t, _, _ in rows], "attr": "atHome",
                        "set": [[("true" if v else "false") for v in s] for s in sets],
                        "qhat_json": "{}", "eps_json": "{}"})
    prev = pd.read_parquet

    def rp(path, columns=None, **kw):
        if str(Path(path)) == str(ap):
            return gdf[columns].copy() if columns else gdf.copy()
        return prev(path, columns=columns, **kw)

    monkeypatch.setattr(pd, "read_parquet", rp)
    world.arms = ["FROZEN", "GEOFENCE"]
    world.workloads = ["W1", "W3a"]
    res = run_rq1(world, log=lambda *a: None)
    assert res.errors == {} and res.failed_checks == []
    L = res.L[0]
    assert L["L_size"] == 0 and L["L_geofence_a50"] > 0
    rows_ = {(r["arm"], r["workload"]): r for r in res.rows}
    assert rows_[("GEOFENCE", "W3a")]["evidence_method"] == "geofence_a50"
    assert rows_[("GEOFENCE", "W3a")]["exp"] > 0 and rows_[("GEOFENCE", "W3a")]["outside_L"] == 0
    assert rows_[("FROZEN", "W3a")]["exp"] == 0


def test_template_override_and_evidence_L():
    from cpsedge.cli import _override_template
    from cpsedge.harness.rq1 import evidence_L
    from cpsedge.workloads.templates import Assignment

    rows = [Assignment("a", "G-01", "a/g1"), Assignment("b", "G-05", "b/g5")]
    assert _override_template(rows, None) == rows
    assert {r.template_id for r in _override_template(rows, "G-H0")} == {"G-H0"}
    cfg = Rq1Config(owners=["a", "b"], arms=["FROZEN", "GEOFENCE", "GEOFENCE-CP"], workloads=["W3a"], repeats=[1],
                    method="aci", outages={}, records_store="store/records.sqlite", policy_store="p",
                    data_root="d", workloads_dir="w", out_dir="o", version="t", config_path="c",
                    config_sha256="x", owners_csv="oc")
    Ls = [{"owner": "a", "n_H_all": 100, "L_size": 1, "L_geofence_a50": 50, "L_mondrian_geo": 0},
          {"owner": "b", "n_H_all": 300, "L_size": 3, "L_geofence_a50": 0, "L_mondrian_geo": 2}]
    ev = {r["method"]: r for r in evidence_L(cfg, Ls)}
    assert ev["aci"]["frac"] == 0.01 and ev["aci"]["arms"] == "FROZEN"
    assert ev["geofence_a50"]["L"] == 50 and ev["geofence_a50"]["max_owner_frac"] == 0.5
    assert ev["mondrian_geo"]["owners_with_L"] == 1


def test_split_tasks_give_the_same_outputs(world):
    """jobs > 1 cuts the run into (owner, unit[, arm group]) tasks; every output file must be unchanged.
    Tasks run inline: native libraries (cedarpy, z3) are not safe in threads on Windows."""
    from concurrent.futures import Future

    from cpsedge.harness.rq1 import plan_tasks

    class InlinePool:          # same task path as the process pool, run one after another in this process
        def __init__(self, max_workers=None):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def submit(self, fn, *a):
            f = Future()
            try:
                f.set_result(fn(*a))
            except Exception as e:  # pragma: no cover
                f.set_exception(e)
            return f

    res1 = run_rq1(world, log=lambda *a: None)
    files = {k: p.read_bytes() for k, p in res1.paths.items() if k != "run_meta"}
    raw = world.run_dir / "raw" / "an"
    raw1 = {p.name: p.read_bytes() for p in raw.glob("*.jsonl")}
    tasks = plan_tasks(world, heavy=0)                 # split every unit by arm group
    assert any(t["arms"] == ["FROZEN", "FRESH-VETO"] for t in tasks)
    assert len(tasks) > len(world.units())
    res2 = run_rq1(world, jobs=3, log=lambda *a: None, heavy=0, pool=InlinePool)
    assert res2.errors == {} and res2.failed_checks == []
    for k, b in files.items():
        assert res2.paths[k].read_bytes() == b, k
    assert {p.name: p.read_bytes() for p in raw.glob("*.jsonl")} == raw1
    assert not (raw / "parts").exists()


def test_llm_arm_in_rq1(world, tmp_path, monkeypatch):
    """A careless LLM (permits when atHome is a list) releases records outside L; reported, not a violation."""
    from cpsedge.pdp.evaluators import llm_eval
    from cpsedge.pdp.evaluators.llm_eval import LlmEvaluator

    monkeypatch.setenv("CPSEDGE_LLM_CACHE", str(tmp_path / "llm"))
    llm_eval._MEM.clear()

    def careless(model, seed, prompt):
        ctx = json.loads(prompt.split("Request:\n", 1)[1])["context"]
        return {"text": json.dumps({"decision": "deny" if ctx.get("atHome") is True else "permit"})}

    monkeypatch.setattr(LlmEvaluator, "caller", staticmethod(careless))
    world.arms = ["FROZEN", "LLM|fake|0"]
    world.workloads = ["W1", "W3a"]
    res = run_rq1(world, log=lambda *a: None)
    assert res.errors == {} and res.failed_checks == []
    rows = {(r["arm"], r["workload"]): r for r in res.rows}
    llm = rows[("LLM|fake|0", "W3a")]
    assert llm["evidence_method"] == "aci"
    assert llm["exp"] > rows[("FROZEN", "W3a")]["exp"] and llm["outside_L"] > 0
    assert res.violations == []                       # LLM is not a bound arm
    llm_eval._MEM.clear()
