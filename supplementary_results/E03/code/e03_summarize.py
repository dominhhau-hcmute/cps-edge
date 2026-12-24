"""E03: 2 x 2 x 2 binding factorial. Cells, effects with owner bootstrap, equality and reproduction checks.

    uv run python scripts/explore/e03_summarize.py

Reads results/explore/e03/{main,home,home_ref}/0.2.0/ (exposure.csv, raw/<owner>/final.jsonl) and the confirmatory RQ1
bundle. Writes results/explore/e03/E03_cells.csv, E03_effects.csv, E03_equal_checks.csv, E03_aa_reqx_diffs.csv,
E03_no_record_at_access.csv, E03_checks.csv. Exit code 0 only if every check passes (spec E03 §7).

Effects (spec §4), per (policy_set, workload, R, metric), owner o, levels v[evidence][bind_home][bind_other]:
  main_bind_home  = mean over (evidence, other) of v[., A, .] - v[., R, .]       (A - R)
  main_evidence   = mean over (home, other)     of v[ARG, ., .] - v[FRZ, ., .]
  main_bind_other = mean over (evidence, home)  of v[., ., A] - v[., ., R]
  interaction_home_x_evidence = mean over other of [(ARG,A) - (ARG,R)] - [(FRZ,A) - (FRZ,R)]
  interaction_3way = (I_he(other = A) - I_he(other = R)) / 4   -> corner identity holds (asserted per owner):
      corner_AA_ARG_minus_RR_FRZ = main_bind_home + main_evidence + main_bind_other + interaction_3way
  interaction_3way_spec_half = (I_he(A) - I_he(R)) / 2   (the literal "chia 2" of spec §4; reported, see QUESTIONS)
estimate = sum over owners; 95 % CI: owner bootstrap, 2,000 draws, numpy.random.default_rng(20261106).
"""
from __future__ import annotations

import argparse
import bisect
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path("results/explore/e03")
OLD = ["FROZEN", "ARGMAX-X", "REQ-X"]
BIND = [f"BIND-{e}-{h}{o}" for e in ("ARG", "FRZ") for h in "RA" for o in "RA"]
METRICS = ["exp", "outside_L"]
CELL_SUMS = ["exp", "outside_L", "wrong_releases", "requested", "n_H_req", "cache_hits"]
EQ_FIELDS = ["exp", "outside_L", "wrong_releases", "requested"]
PAIRS = [("BIND-ARG-RR", "ARGMAX-X"), ("BIND-FRZ-RR", "FROZEN"), ("BIND-ARG-AA", "REQ-X")]
SKIP_COLS = {"config_sha256", "evidence_method"}
KEYS = ["owner", "arm", "workload", "R"]
N_BOOT, SEED = 2000, 20261106
WORKLOADS = {"main": "data/workloads_confirm", "home": "data/workloads_confirm/home"}


def _csv(p: Path) -> pd.DataFrame:
    return pd.read_csv(p, keep_default_na=False, na_values=[], dtype=str)


def _num(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s.replace("", np.nan), errors="coerce")


def compare_rows(new: pd.DataFrame, ref: pd.DataFrame, keys: list[str], label: str) -> list[dict]:
    """File 00 §5.2: by column name and key, every key exactly once on each side."""
    out = []
    for side, df in (("new", new), ("ref", ref)):
        dup = int(df.duplicated(keys).sum())
        if dup:
            out.append({"check": f"{label}: duplicated keys ({side})", "ok": False, "detail": dup})
    m = new.merge(ref, on=keys, how="outer", suffixes=("_new", "_ref"), indicator=True)
    only = m[m["_merge"] != "both"]
    out.append({"check": f"{label}: keys on both sides", "ok": only.empty and len(new) > 0,
                "detail": f"{len(new)} new, {len(ref)} ref, {len(only)} unmatched"})
    cols = sorted((set(new.columns) & set(ref.columns)) - set(keys) - SKIP_COLS)
    both = m[m["_merge"] == "both"]
    bad = {c: int((both[f"{c}_new"] != both[f"{c}_ref"]).sum()) for c in cols}
    bad = {c: v for c, v in bad.items() if v}
    out.append({"check": f"{label}: equal values", "ok": not bad, "detail": bad or "all equal"})
    return out


def level(arm: str) -> tuple[str, str, str]:
    ev, lv = arm.split("-")[1:]
    return ev, lv[0], lv[1]


# ---------------------------------------------------------------------------------------------- finals
def read_finals(run: Path, owner: str, arms: set[str]) -> dict[str, dict[tuple, tuple]]:
    """arm -> {(request_id, k): returned ids}; k = occurrence of the request id within the arm (units run in the
    same order for every arm, so the k-th occurrence is the same request of the same unit)."""
    out: dict[str, dict[tuple, tuple]] = defaultdict(dict)
    seen: Counter = Counter()
    with (run / "raw" / owner / "final.jsonl").open(encoding="utf-8") as f:
        for line in f:
            d = json.loads(line)
            a = d["arm"]
            if a not in arms:
                continue
            k = seen[(a, d["request_id"])]
            seen[(a, d["request_id"])] += 1
            out[a][(d["request_id"], k)] = tuple(sorted(d["returned_record_ids"]))
    return out


def conflicted_ids(store: Path, ids: set[str]) -> set[str]:
    if not ids:
        return set()
    db = sqlite3.connect(f"file:{store}?mode=ro", uri=True)
    try:
        out = set()
        lst = sorted(ids)
        for i in range(0, len(lst), 900):
            chunk = lst[i:i + 900]
            q = f"SELECT DISTINCT record_id FROM conflicts WHERE record_id IN ({','.join('?' * len(chunk))})"
            out |= {r[0] for r in db.execute(q, chunk)}
        return out
    finally:
        db.close()


# ---------------------------------------------------------------------------------------------- no record at access
def no_record_at_access(ps: str, owners: list[str], store: Path) -> list[dict]:
    from cpsedge.timecore import parse_utc
    from cpsedge.workloads import read_jsonl

    base = Path(WORKLOADS[ps])
    units = [(w, "") for w in (["W1"] if ps == "main" else [])] + [("W3a", "")] + \
        [("W3b", str(r)) for r in (1, 5, 20, 100)] + [(w, "") for w in ("W3c", "W3d", "W3e")]
    db = sqlite3.connect(f"file:{store}?mode=ro", uri=True)
    acc: dict[tuple, list[int]] = defaultdict(lambda: [0, 0])
    try:
        for o in owners:
            ts_by_stream: dict[str, list[int]] = {}
            for w, R in units:
                p = base / "W3b" / f"R{R}" / f"{o}.jsonl" if w == "W3b" else base / w / f"{o}.jsonl"
                if not p.exists():
                    continue
                for q in read_jsonl(p):
                    if q.stream not in ts_by_stream:
                        ts_by_stream[q.stream] = sorted(r[0] for r in db.execute(
                            "SELECT t_utc FROM records WHERE owner=? AND stream=?", (o, q.stream)))
                    ts = ts_by_stream[q.stream]
                    t0 = int(parse_utc(q.t_access).timestamp()) // 60 * 60 if not isinstance(q.t_access, datetime) \
                        else int(q.t_access.timestamp()) // 60 * 60
                    i = bisect.bisect_left(ts, t0)
                    hit = i < len(ts) and ts[i] < t0 + 60
                    acc[(w, R)][0] += 1
                    acc[(w, R)][1] += int(not hit)
    finally:
        db.close()
    return [{"policy_set": ps, "workload": w, "R": R, "n_requests": n, "n_no_record_at_access": m,
             "share": m / n if n else None} for (w, R), (n, m) in acc.items()]


# ---------------------------------------------------------------------------------------------- effects
def owner_effects(v: dict) -> dict[str, np.ndarray]:
    """v[(ev, h, o)] -> per-owner arrays."""
    mh = np.mean([v[e, "A", o] - v[e, "R", o] for e in ("ARG", "FRZ") for o in "RA"], axis=0)
    me = np.mean([v["ARG", h, o] - v["FRZ", h, o] for h in "RA" for o in "RA"], axis=0)
    mo = np.mean([v[e, h, "A"] - v[e, h, "R"] for e in ("ARG", "FRZ") for h in "RA"], axis=0)
    ihe = {o: (v["ARG", "A", o] - v["ARG", "R", o]) - (v["FRZ", "A", o] - v["FRZ", "R", o]) for o in "RA"}
    corner = v["ARG", "A", "A"] - v["FRZ", "R", "R"]
    t3 = (ihe["A"] - ihe["R"]) / 4
    assert np.allclose(corner, mh + me + mo + t3), "corner identity failed"
    return {"main_bind_home": mh, "main_evidence": me, "main_bind_other": mo,
            "interaction_home_x_evidence": (ihe["A"] + ihe["R"]) / 2, "interaction_3way": t3,
            "interaction_3way_spec_half": (ihe["A"] - ihe["R"]) / 2, "corner_AA_ARG_minus_RR_FRZ": corner}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="e03_summarize")
    ap.add_argument("--root", default=str(ROOT))
    ap.add_argument("--ref-rq1", default="results/bundles/20261126T175219-v0.2.0-rq1-confirm")
    ap.add_argument("--records", default="store/records.sqlite")
    ap.add_argument("--sets", default="main,home")
    a = ap.parse_args(argv)
    root = Path(a.root)
    store = Path(a.records)
    checks: list[dict] = []
    cells, effects, eq_rows, diffs, norec = [], [], [], [], []
    boot_idx = None

    for ps in a.sets.split(","):
        run = root / ps / "0.2.0"
        ex = _csv(run / "exposure.csv")
        owners = sorted(ex["owner"].unique())
        checks.append({"check": f"{ps}: owners (info; compared with the reference below)", "ok": True,
                       "detail": len(owners)})
        arms_here = set(ex["arm"])
        miss_arms = sorted(set(OLD + BIND) - arms_here)
        checks.append({"check": f"{ps}: all 11 arms present", "ok": not miss_arms, "detail": miss_arms or "ok"})
        # completeness per (owner, workload, R)
        units = ex[["owner", "workload", "R"]].drop_duplicates()
        cnt = ex.groupby(["owner", "workload", "R"], dropna=False)["arm"].apply(lambda s: set(s)).reset_index()
        bad = cnt[cnt["arm"].apply(lambda s: not set(OLD + BIND) <= s)]
        checks.append({"check": f"{ps}: every (owner, workload, R) has the 11 arms", "ok": bad.empty,
                       "detail": f"{len(units)} units, {len(bad)} incomplete"})
        if bad.empty is False or miss_arms:
            continue
        # ---- reproduction of the old arms
        old = ex[ex["arm"].isin(OLD)]
        if ps == "main":
            ref = _csv(Path(a.ref_rq1) / "results" / "tables" / "exposure.csv")
            ref = ref[ref["arm"].isin(OLD)]
            checks += compare_rows(old, ref, KEYS, "main old arms vs confirmatory RQ1 bundle")
        else:
            refp = root / "home_ref" / "0.2.0" / "exposure.csv"
            if refp.exists():
                checks += compare_rows(old, _csv(refp), KEYS, f"{ps} old arms vs home_ref (before code change)")
            else:
                checks.append({"check": f"{ps}: home_ref present", "ok": False, "detail": str(refp)})
            for extra in (Path("results/rq1_home_confirm/0.2.0/exposure.csv"),):
                if extra.exists():
                    r2 = _csv(extra)
                    checks += compare_rows(old, r2[r2["arm"].isin(OLD)], KEYS,
                                           f"{ps} old arms vs {extra.parent.parent}")
        # ---- frozen atHome at record time: outside_L = 0
        for arm in ("BIND-FRZ-RR", "BIND-FRZ-RA"):
            o = int(_num(ex.loc[ex["arm"] == arm, "outside_L"]).sum())
            checks.append({"check": f"{ps}: {arm} outside_L = 0", "ok": o == 0, "detail": o})
        # ---- cells
        b = ex.copy()
        for c in CELL_SUMS:
            b[c] = _num(b[c]).fillna(0)
        g = b.groupby(["workload", "R", "arm"], sort=False)
        cl = g[CELL_SUMS].sum().reset_index()
        cl["owners"] = g["owner"].nunique().values
        cl.insert(0, "policy_set", ps)
        cl["evidence"] = cl["arm"].map(lambda x: level(x)[0] if x.startswith("BIND-") else "")
        cl["bind_home"] = cl["arm"].map(lambda x: level(x)[1] if x.startswith("BIND-") else "")
        cl["bind_other"] = cl["arm"].map(lambda x: level(x)[2] if x.startswith("BIND-") else "")
        cells.append(cl)
        # ---- effects
        if boot_idx is None:
            boot_idx = np.random.default_rng(SEED).integers(0, len(owners), size=(N_BOOT, len(owners)))
        for (w, R), u in b.groupby(["workload", "R"], sort=False):
            for metric in METRICS:
                piv = u.pivot(index="owner", columns="arm", values=metric).reindex(owners)
                if piv[BIND].isna().any().any():
                    checks.append({"check": f"{ps} {w} R{R}: pivot complete", "ok": False, "detail": metric})
                    continue
                v = {level(arm): piv[arm].to_numpy(float) for arm in BIND}
                eff = owner_effects(v)
                for name, e_o in eff.items():
                    sums = e_o[boot_idx].sum(axis=1)
                    effects.append({"policy_set": ps, "workload": w, "R": R, "metric": metric, "effect": name,
                                    "estimate": float(e_o.sum()), "ci_lo": float(np.percentile(sums, 2.5)),
                                    "ci_hi": float(np.percentile(sums, 97.5)), "method": "owner_bootstrap"})
                if ps == "home":
                    mo = float(np.abs(eff["main_bind_other"]).sum())
                    checks.append({"check": f"home {w} R{R} {metric}: main_bind_other = 0 (negative control)",
                                   "ok": mo == 0, "detail": mo})
        # ---- equality checks with old arms (counts and per-request returned ids)
        idx = {(r.owner, r.arm, r.workload, r.R): r for r in ex.itertuples(index=False)}
        need = {x for p in PAIRS for x in p}
        aa_ids_unexplained = 0
        for o in owners:
            fin = read_finals(run, o, need)
            for new, oldarm in PAIRS:
                fn, fo = fin.get(new, {}), fin.get(oldarm, {})
                differ = [k for k in fn.keys() | fo.keys() if fn.get(k) != fo.get(k)]
                for (_, _, w, R) in [k for k in idx if k[0] == o and k[1] == new]:
                    rn, ro = idx[(o, new, w, R)], idx[(o, oldarm, w, R)]
                    for f in EQ_FIELDS:
                        vn, vo = getattr(rn, f), getattr(ro, f)
                        eq_rows.append({"policy_set": ps, "pair": f"{new}~{oldarm}", "workload": w, "R": R,
                                        "owner": o, "field": f, "value_new": vn, "value_old": vo, "equal": vn == vo})
                # n_requests_differ: per owner (finals carry no unit; reported on a workload="*" row)
                eq_rows.append({"policy_set": ps, "pair": f"{new}~{oldarm}", "workload": "*", "R": "", "owner": o,
                                "field": "n_requests_differ", "value_new": len(differ), "value_old": 0,
                                "equal": len(differ) == 0})
                if new == "BIND-ARG-AA" and differ:
                    rec_diff = set()
                    per = []
                    for k in differ:
                        sd = set(fn.get(k, ())) ^ set(fo.get(k, ()))
                        rec_diff |= sd
                        per.append((k, sd))
                    conf = conflicted_ids(store, rec_diff)
                    for (rid, kk), sd in per:
                        ok = sd <= conf
                        aa_ids_unexplained += int(not ok)
                        diffs.append({"policy_set": ps, "owner": o, "request_id": rid, "occurrence": kk,
                                      "n_records_differ": len(sd), "n_conflicted": len(sd & conf),
                                      "only_in_new": len(set(fn.get((rid, kk), ())) - set(fo.get((rid, kk), ()))),
                                      "only_in_old": len(set(fo.get((rid, kk), ())) - set(fn.get((rid, kk), ()))),
                                      "explained_by_conflict": ok})
        for new, oldarm in PAIRS[:2]:
            sub = [r for r in eq_rows if r["policy_set"] == ps and r["pair"] == f"{new}~{oldarm}"]
            nbad = sum(not r["equal"] for r in sub)
            checks.append({"check": f"{ps}: {new} = {oldarm} (counts and returned ids)", "ok": nbad == 0,
                           "detail": f"{len(sub)} rows, {nbad} unequal"})
        checks.append({"check": f"{ps}: BIND-ARG-AA vs REQ-X differences all due to conflicted records",
                       "ok": aa_ids_unexplained == 0, "detail": aa_ids_unexplained})
        # ---- requests with no record at the access minute
        try:
            norec += no_record_at_access(ps, owners, store)
        except Exception as e:      # informative only; never blocks the checks
            norec.append({"policy_set": ps, "workload": "ERROR", "R": "", "n_requests": 0,
                          "n_no_record_at_access": 0, "share": f"{type(e).__name__}: {e}"})

    root.mkdir(parents=True, exist_ok=True)
    if cells:
        pd.concat(cells, ignore_index=True).to_csv(root / "E03_cells.csv", index=False, lineterminator="\n")
    pd.DataFrame(effects).to_csv(root / "E03_effects.csv", index=False, lineterminator="\n")
    pd.DataFrame(eq_rows).to_csv(root / "E03_equal_checks.csv", index=False, lineterminator="\n")
    pd.DataFrame(diffs, columns=["policy_set", "owner", "request_id", "occurrence", "n_records_differ", "n_conflicted",
                                 "only_in_new", "only_in_old", "explained_by_conflict"]).to_csv(
        root / "E03_aa_reqx_diffs.csv", index=False, lineterminator="\n")
    pd.DataFrame(norec).to_csv(root / "E03_no_record_at_access.csv", index=False, lineterminator="\n")
    ck = pd.DataFrame(checks)
    ck.to_csv(root / "E03_checks.csv", index=False, lineterminator="\n")

    pd.set_option("display.width", 220)
    ef = pd.DataFrame(effects)
    if not ef.empty:
        show = ef[(ef["metric"] == "exp") & (ef["workload"].isin(["W1", "W3a"]))]
        print(show.pivot_table(index=["policy_set", "workload"], columns="effect", values="estimate",
                               aggfunc="first").to_string())
    failed = ck[~ck["ok"].astype(bool)]
    print(f"\nchecks: {len(ck) - len(failed)} ok, {len(failed)} failed")
    for _, r in failed.iterrows():
        print("FAILED:", r["check"], "->", r["detail"])
    return 0 if failed.empty else 4


if __name__ == "__main__":
    sys.exit(main())
