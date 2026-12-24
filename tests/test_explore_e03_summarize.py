"""E03 summarize script on a synthetic run (no harness, no z3)."""
from __future__ import annotations

import importlib.util
import json
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

SPEC = importlib.util.spec_from_file_location("e03_summarize", Path("scripts/explore/e03_summarize.py"))
e03 = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(e03)

OWNERS = [f"es_{i:02d}" for i in range(34)]
UNITS = [("W1", ""), ("W3a", ""), ("W3b", "1"), ("W3b", "5")]
COLS = ["owner", "arm", "workload", "R", "exp", "outside_L", "wrong_releases", "requested", "n_H_req", "cache_hits",
        "version", "config_sha256", "evidence_method"]


def _value(arm, owner, w):
    """exp for BIND arms from a known model: base + 5*home(A) + 3*evidence(ARG) + 0*other + 2*(home A & ARG)."""
    i = OWNERS.index(owner)
    if arm in ("FROZEN", "BIND-FRZ-RR", "BIND-FRZ-RA"):
        return i % 3
    if arm == "ARGMAX-X":
        return i % 3 + 3
    if arm == "REQ-X":
        return i % 3 + 3 + 5 + 2
    ev, h, o = e03.level(arm)
    return i % 3 + 5 * (h == "A") + 3 * (ev == "ARG") + 2 * (h == "A" and ev == "ARG")


def make_run(tmp: Path, ps: str, aa_diff_conflicted: bool = True, break_rr: bool = False):
    run = tmp / "e03" / ps / "0.2.0"
    rows = []
    units = UNITS if ps == "main" else UNITS[1:]
    for o in OWNERS:
        (run / "raw" / o).mkdir(parents=True, exist_ok=True)
        lines = []
        for w, R in units:
            for arm in e03.OLD + e03.BIND:
                v = _value(arm, o, w)
                rows.append({"owner": o, "arm": arm, "workload": w, "R": R, "exp": str(v),
                             "outside_L": "0", "wrong_releases": str(v), "requested": "10", "n_H_req": "4",
                             "cache_hits": "0", "version": "0.2.0", "config_sha256": ps, "evidence_method": "aci"})
                for j in range(2):
                    ret = [f"{o}/r{j}"]
                    if arm == "BIND-ARG-AA" and o == OWNERS[0] and j == 0 and w == "W1":
                        ret = ret + ["CONF-1" if aa_diff_conflicted else "PLAIN-1"]
                    if break_rr and arm == "BIND-FRZ-RR" and o == OWNERS[1] and j == 1:
                        ret = []
                    lines.append(json.dumps({"arm": arm, "request_id": f"{w}{R}-{j}", "returned_record_ids": ret}))
        (run / "raw" / o / "final.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    df = pd.DataFrame(rows, columns=COLS)
    df.to_csv(run / "exposure.csv", index=False)
    return df


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.chdir(Path.cwd())
    main = make_run(tmp_path, "main")
    home = make_run(tmp_path, "home")
    ref = tmp_path / "bundle" / "results" / "tables"
    ref.mkdir(parents=True)
    r = main[main["arm"].isin(e03.OLD)].copy()
    r["config_sha256"] = "other"
    r.to_csv(ref / "exposure.csv", index=False)
    hr = tmp_path / "e03" / "home_ref" / "0.2.0"
    hr.mkdir(parents=True)
    home[home["arm"].isin(e03.OLD)].to_csv(hr / "exposure.csv", index=False)
    db = tmp_path / "records.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE records (record_id TEXT, owner TEXT, stream TEXT, t_utc INTEGER)")
    con.execute("CREATE TABLE conflicts (record_id TEXT)")
    con.execute("INSERT INTO conflicts VALUES ('CONF-1')")
    con.commit()
    con.close()
    return tmp_path


def args(t: Path):
    return ["--root", str(t / "e03"), "--ref-rq1", str(t / "bundle"), "--records", str(t / "records.sqlite")]


def test_all_checks_pass_and_effects(world):
    assert e03.main(args(world)) == 0
    ef = pd.read_csv(world / "e03" / "E03_effects.csv", keep_default_na=False)
    w1 = ef[(ef.policy_set == "main") & (ef.workload == "W1") & (ef.metric == "exp")].set_index("effect")["estimate"]
    n = len(OWNERS)
    assert w1["main_bind_home"] == pytest.approx(n * 6)          # 5 + 2/2
    assert w1["main_evidence"] == pytest.approx(n * 4)           # 3 + 2/2
    assert w1["main_bind_other"] == pytest.approx(0)
    assert w1["interaction_home_x_evidence"] == pytest.approx(n * 2)
    assert w1["interaction_3way"] == pytest.approx(0)
    assert w1["corner_AA_ARG_minus_RR_FRZ"] == pytest.approx(n * 10)
    ck = pd.read_csv(world / "e03" / "E03_checks.csv")
    assert ck["ok"].all()
    d = pd.read_csv(world / "e03" / "E03_aa_reqx_diffs.csv")
    assert len(d) == 1 and d["explained_by_conflict"].all()      # main W1, owner 0 (home has no W1)


def test_unexplained_aa_difference_fails(world):
    make_run(world, "main", aa_diff_conflicted=False)
    assert e03.main(args(world)) == 4


def test_rr_returned_ids_difference_fails(world):
    make_run(world, "home", break_rr=True)
    assert e03.main(args(world)) == 4
    eq = pd.read_csv(world / "e03" / "E03_equal_checks.csv", keep_default_na=False)
    bad = eq[(eq.field == "n_requests_differ") & (eq.equal.astype(str) == "False") & (eq.pair == "BIND-FRZ-RR~FROZEN")]
    assert list(bad.owner) == [OWNERS[1]] and list(bad.policy_set) == ["home"]


def test_missing_arm_fails(world):
    p = world / "e03" / "main" / "0.2.0" / "exposure.csv"
    df = pd.read_csv(p, keep_default_na=False, dtype=str)
    df[~((df.arm == "BIND-ARG-RA") & (df.owner == OWNERS[3]) & (df.workload == "W3a"))].to_csv(p, index=False)
    assert e03.main(args(world)) == 4


def test_corner_identity_random():
    rng = np.random.default_rng(3)
    v = {e03.level(a): rng.normal(size=34) for a in e03.BIND}
    eff = e03.owner_effects(v)            # asserts the identity inside
    assert np.allclose(eff["interaction_3way_spec_half"], 2 * eff["interaction_3way"])
