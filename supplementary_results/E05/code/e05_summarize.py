"""E05: refresh decomposition (FROZEN -> PIN -> ROLL -> RAND), W3e growth, R8 table and checks (spec E05 §3, §5, §8).

    uv run python scripts/explore/e05_summarize.py

Reads results/explore/e05/0.2.0/ (exposure.csv, contract_checks.csv, raw/<owner>/final.jsonl,
raw/<owner>/refresh_REFRESH-PIN.jsonl), data/workloads_explore/r8/, data/annotations/aci/. Writes
results/explore/e05/E05_decomposition.csv, E05_growth.csv, E05_r8.csv, E05_pin_blocks.csv, E05_checks.csv.
Exit 0 only if every check passes.

Home records (H) and L come from the aci annotations (true_value == "true"; L = home records whose frozen set lacks
"true"), as scripts/h1_check.py. Per (workload, owner, phase) the exposed set of an arm = distinct home records it
returned in the requests of that phase. phase: pre_pin = t_access before the pinned boundary of the block's last
record; post_pin = the rest; all = both.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

RUN = Path("results/explore/e05/0.2.0")
OUT = Path("results/explore/e05")
REF = Path("results/bundles/20261126T175219-v0.2.0-rq1-confirm")
WL = Path("data/workloads_explore/r8")
ANN = Path("data/annotations/aci")
ARMS = ["FROZEN", "REFRESH-PIN", "REFRESH-ROLL", "REFRESH-RAND", "FRESH-VETO"]
SHORT = {"FROZEN": "frozen", "REFRESH-PIN": "pin", "REFRESH-ROLL": "roll", "REFRESH-RAND": "rand", "FRESH-VETO": "veto"}
DIFFS = [("d_first", "REFRESH-PIN", "FROZEN"), ("d_accum", "REFRESH-ROLL", "REFRESH-PIN"),
         ("d_rand", "REFRESH-RAND", "REFRESH-ROLL")]
UNITS = {"W3e": WL / "W3e", "W3bR100": WL / "W3b" / "R100", "W3f": WL / "W3f"}
UNIT_LABEL = {"W3e": "W3e", "W3bR100": "W3b/R100", "W3f": "W3f"}
REPRO = {("W3e", "", "FROZEN"): 52, ("W3e", "", "REFRESH-ROLL"): 20, ("W3e", "", "REFRESH-RAND"): 21,
         ("W3b", "100", "FROZEN"): 58, ("W3b", "100", "REFRESH-ROLL"): 89}
SKIP = {"config_sha256", "evidence_method"}
N_BOOT, SEED = 2000, 20261106


def _utc(t):
    from datetime import datetime, timezone
    if isinstance(t, (int, np.integer, float)):
        return datetime.fromtimestamp(int(t), timezone.utc)
    ts = pd.Timestamp(t)
    return (ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")).to_pydatetime()


def _csv(p: Path) -> pd.DataFrame:
    return pd.read_csv(p, keep_default_na=False, na_values=[], dtype=str)


def compare_rows(new, ref, keys, label):
    out = []
    m = new.merge(ref, on=keys, how="outer", suffixes=("_new", "_ref"), indicator=True)
    only = m[m["_merge"] != "both"]
    out.append({"check": f"{label}: keys on both sides", "ok": only.empty and len(new) > 0,
                "detail": f"{len(new)} new, {len(ref)} ref, {len(only)} unmatched"})
    both = m[m["_merge"] == "both"]
    cols = sorted((set(new.columns) & set(ref.columns)) - set(keys) - SKIP)
    bad = {c: int((both[f"{c}_new"] != both[f"{c}_ref"]).sum()) for c in cols}
    bad = {c: v for c, v in bad.items() if v}
    out.append({"check": f"{label}: equal values", "ok": not bad, "detail": bad or "all equal"})
    return out


def main(argv=None) -> int:
    from cpsedge.predsvc.refresh import RefreshEvidence
    from cpsedge.harness import read_owner_file
    from cpsedge.workloads import read_jsonl

    ap = argparse.ArgumentParser(prog="e05_summarize")
    ap.add_argument("--owners-file", default="configs/confirm_owners.txt")
    a = ap.parse_args(argv)
    checks = []

    def ck(name, ok, detail):
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    ex = _csv(RUN / "exposure.csv")
    owners = sorted(ex["owner"].unique())
    ck("owners in exposure.csv (info)", True, len(owners))
    # ---- reproduction of the old arms on W3b / W3e
    old = ["FROZEN", "FRESH-VETO", "REFRESH-ROLL", "REFRESH-RAND"]
    new = ex[ex["arm"].isin(old) & ex["workload"].isin(["W3b", "W3e"])]
    ref = _csv(REF / "results" / "tables" / "exposure.csv")
    ref = ref[ref["arm"].isin(old) & ref["workload"].isin(["W3b", "W3e"])]
    checks += compare_rows(new, ref, ["owner", "arm", "workload", "R"], "W3b/W3e old arms vs confirmatory RQ1 bundle")
    tot = ex.assign(exp=pd.to_numeric(ex["exp"])).groupby(["workload", "R", "arm"])["exp"].sum()
    for k, v in REPRO.items():
        got = int(tot.get(k, -1))
        ck(f"pooled exp {k[0]}{'/R' + k[1] if k[1] else ''} {k[2]} = {v}", got == v, got)
    cc = _csv(RUN / "contract_checks.csv")
    nz = cc[pd.to_numeric(cc["value"]) != 0]
    ck("contract_checks.csv all 0", nz.empty, f"{len(cc)} rows, {len(nz)} non-zero")
    for c in ("outside_union_L", "veto_outside_frozen"):
        sub = cc[cc["check"] == c]
        ck(f"{c} present and 0", len(sub) > 0 and (pd.to_numeric(sub["value"]) == 0).all(), len(sub))
    pin_rows = cc[(cc["check"] == "outside_union_L") & (cc["arm"] == "REFRESH-PIN")]
    ck("outside_union_L of REFRESH-PIN present", len(pin_rows) > 0, len(pin_rows))

    # ---- per owner: H, L, record times, refresh boundaries
    dec_rows, growth = [], defaultdict(lambda: defaultdict(int))
    per_owner_d: dict[tuple, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    pin_bad, pin_blocks = 0, []
    k_last: dict[str, int] = {}
    for o in owners:
        ann = pd.read_parquet(ANN / f"{o}.parquet", columns=["record_id", "t_utc", "attr", "true_value", "set"])
        ann = ann[ann["attr"] == "atHome"] if "attr" in ann else ann
        home = ann["true_value"].astype(str).str.lower().eq("true")
        H = set(ann.loc[home, "record_id"])
        L = {r for r, s in zip(ann.loc[home, "record_id"], ann.loc[home, "set"]) if "true" not in list(s)}
        t_of = {r: _utc(t) for r, t in zip(ann["record_id"], ann["t_utc"])}
        rx = RefreshEvidence.load(ANN / f"{o}.parquet", ANN / f"{o}.calibration.json", "pin")
        ts_sorted = sorted(t_of.values())
        # requests of the three units
        reqs = {}
        for u, d in UNITS.items():
            for q in read_jsonl(d / f"{o}.jsonl"):
                reqs[q.request_id] = (u, q)
        # pinned boundary of a block = pin_boundary(last record of the block)
        import bisect
        def last_rec_time(q):
            i = bisect.bisect_left(ts_sorted, q.interval.to) - 1
            return ts_sorted[i] if i >= 0 and ts_sorted[i] >= q.interval.from_ else q.interval.to

        def phase_of(q):
            b = rx.pin_boundary(last_rec_time(q))[1]
            return "pre_pin" if q.t_access.timestamp() < b else "post_pin"

        # pin blocks on W3e: some record's pin boundary != boundary of the first W3e request (repeat_index 0)
        for rid_, (u, q) in reqs.items():
            if u != "W3e" or q.workload.repeat_index != 0:
                continue
            i0 = bisect.bisect_left(ts_sorted, q.interval.from_)
            i1 = bisect.bisect_left(ts_sorted, q.interval.to)
            b0 = rx.boundary(q.t_access)[1]
            diff = any(rx.pin_boundary(t)[1] != b0 for t in ts_sorted[i0:i1])
            pin_blocks.append({"owner": o, "block_from": q.interval.from_.isoformat(), "differs": diff})
        # finals -> exposed home sets per (unit, phase, arm); W3e growth per repeat_index
        got: dict[tuple, set] = defaultdict(set)
        g_e: dict[tuple, set] = defaultdict(set)
        with (RUN / "raw" / o / "final.jsonl").open(encoding="utf-8") as f:
            for line in f:
                d = json.loads(line)
                rid_ = d["request_id"]
                if rid_ not in reqs or d["arm"] not in ARMS:
                    continue
                u, q = reqs[rid_]
                ret = set(d["returned_record_ids"]) & H
                ph = phase_of(q)
                got[(u, ph, d["arm"])] |= ret
                got[(u, "all", d["arm"])] |= ret
                if u == "W3e":
                    g_e[(d["arm"], q.workload.repeat_index)] |= ret
        k_max_o = max((k for (_, k) in g_e), default=-1)
        for arm in ARMS:
            cum = set()
            for k in range(k_max_o + 1):
                cum |= g_e.get((arm, k), set())
                growth[(arm, k)][o] = len(cum)
        k_last[o] = k_max_o
        for u in UNITS:
            for ph in ("all", "pre_pin", "post_pin"):
                S = {arm: got.get((u, ph, arm), set()) for arm in ARMS}
                row = {"workload": UNIT_LABEL[u], "phase": ph, "owner": o}
                for arm in ARMS:
                    row[f"exp_{SHORT[arm]}"] = len(S[arm])
                for arm in ARMS[:4]:
                    row[f"outl_{SHORT[arm]}"] = len(S[arm] - L)
                for name, a1, a2 in DIFFS:
                    row[name] = len(S[a1]) - len(S[a2])
                    row[f"{name}_gained"] = len(S[a1] - S[a2])
                    row[f"{name}_lost"] = len(S[a2] - S[a1])
                    row[f"{name}_outl"] = len(S[a1] - L) - len(S[a2] - L)
                dec_rows.append(row)
        # pin log: one pin-<k> per record, k = pin_boundary(t_record)
        p = RUN / "raw" / o / "refresh_REFRESH-PIN.jsonl"
        states: dict[str, set] = defaultdict(set)
        if p.exists():
            with p.open(encoding="utf-8") as f:
                for line in f:
                    e = json.loads(line)
                    if e["state_id"] != "pin-frozen":
                        states[e["record_id"]].add(e["state_id"])
        for r, ss in states.items():
            if len(ss) != 1 or r not in t_of or ss != {f"pin-{rx.pin_boundary(t_of[r])[0]}"}:
                pin_bad += 1
    ck("REFRESH-PIN log: one pin-<k> per record, k = pin_boundary(t_record)", pin_bad == 0, pin_bad)

    # ---- totals with owner bootstrap
    dec = pd.DataFrame(dec_rows)
    rng = np.random.default_rng(SEED)
    idx = rng.integers(0, len(owners), size=(N_BOOT, len(owners)))
    num = [c for c in dec.columns if c not in ("workload", "phase", "owner")]
    tot_rows = []
    for (w, ph), g in dec.groupby(["workload", "phase"], sort=False):
        g = g.set_index("owner").reindex(owners).fillna(0)
        r = {"workload": w, "phase": ph, "owner": "ALL"}
        r.update({c: int(g[c].sum()) for c in num})
        for name, _, _ in DIFFS:
            for suf in ("", "_outl"):
                v = g[f"{name}{suf}"].to_numpy(float)
                sums = v[idx].sum(axis=1)
                r[f"{name}{suf}_ci_lo"] = float(np.percentile(sums, 2.5))
                r[f"{name}{suf}_ci_hi"] = float(np.percentile(sums, 97.5))
        tot_rows.append(r)
    dec = pd.concat([dec, pd.DataFrame(tot_rows)], ignore_index=True)
    OUT.mkdir(parents=True, exist_ok=True)
    dec.to_csv(OUT / "E05_decomposition.csv", index=False, lineterminator="\n")
    # identity check on totals: d = gained - lost
    t_all = pd.DataFrame(tot_rows)
    ok = all((t_all[n] == t_all[f"{n}_gained"] - t_all[f"{n}_lost"]).all() for n, _, _ in DIFFS)
    ck("d = gained - lost (totals)", ok, "")
    # all-phase exposure from finals = exposure.csv (W3e, W3b/R100, W3f)
    mism = []
    for u, (w, R) in {"W3e": ("W3e", ""), "W3b/R100": ("W3b", "100"), "W3f": ("W3f", "")}.items():
        for arm in ARMS:
            mine = int(t_all[(t_all.workload == u) & (t_all.phase == "all")][f"exp_{SHORT[arm]}"].iloc[0])
            theirs = int(tot.get((w, R, arm), -1))
            if mine != theirs:
                mism.append(f"{u} {arm}: {mine} vs {theirs}")
    ck("exp from finals + aci H = exposure.csv", not mism, mism or "equal")

    # an owner with fewer states keeps its last cumulative value (it was dropping out of the sum before)
    K = max(k_last.values(), default=-1)
    gr = []
    for arm in ARMS:
        for k in range(K + 1):
            tot_k = 0
            for o in owners:
                ko = min(k, k_last.get(o, -1))
                tot_k += growth[(arm, ko)].get(o, 0) if ko >= 0 else 0
            gr.append({"arm": arm, "workload": "W3e", "state_k": k, "exp_cum": tot_k,
                       "owners_with_state_k": sum(k_last.get(o, -1) >= k for o in owners)})
    pd.DataFrame(gr).to_csv(OUT / "E05_growth.csv", index=False, lineterminator="\n")
    pb = pd.DataFrame(pin_blocks)
    pb.to_csv(OUT / "E05_pin_blocks.csv", index=False, lineterminator="\n")

    exn = ex.copy()
    for c in ("exp", "outside_L"):
        exn[c] = pd.to_numeric(exn[c])
    r8 = []
    uL = cc[cc["check"] == "outside_union_L"].copy()
    uL["value"] = pd.to_numeric(uL["value"])
    for (w, R, arm), g in exn.groupby(["workload", "R", "arm"]):
        unit = f"W3b/R{R}" if w == "W3b" else w
        if w not in ("W3b", "W3f"):
            continue
        u = uL[(uL["arm"] == arm) & (uL["workload"] == unit)]["value"]
        r8.append({"arm": arm, "workload": unit, "exp": int(g["exp"].sum()), "outside_L": int(g["outside_L"].sum()),
                   "outside_union_L": int(u.sum()) if len(u) else ""})
    pd.DataFrame(r8).to_csv(OUT / "E05_r8.csv", index=False, lineterminator="\n")
    ckd = pd.DataFrame(checks)
    ckd.to_csv(OUT / "E05_checks.csv", index=False, lineterminator="\n")

    pd.set_option("display.width", 240)
    cols = ["workload", "phase"] + [f"exp_{SHORT[a_]}" for a_ in ARMS] + ["d_first", "d_accum", "d_rand"]
    print(t_all[cols].to_string(index=False))
    print(f"\nW3e blocks whose pinned boundary differs from the first W3e request: {int(pb['differs'].sum())} of {len(pb)}")
    failed = ckd[~ckd["ok"]]
    print(f"\nchecks: {len(ckd) - len(failed)} ok, {len(failed)} failed")
    for _, r in failed.iterrows():
        print("FAILED:", r["check"], "->", r["detail"])
    return 0 if failed.empty else 4


if __name__ == "__main__":
    sys.exit(main())
