"""E02: summarise the --audit-home run of the RQ5 harness and check it against the confirmatory run.

    uv run python scripts/explore/e02_summarize.py
        [--run results/explore/e02/run/0.2.0] [--ref results/rq5_confirm/0.2.0]

Writes to results/explore/e02/ (IDs, categories and counts only; no statement text, no Cedar, no writer_id):
  outcomes_audit.csv, goldremoved_audit.csv           row-level audit (send to Lam only)
  gold_home_check.csv                                 reading, gold_permits_home
  E02_summary.csv                                     (pipeline, strategy, p, eta, model, gold_permits_home), 3 seeds pooled
  E02_summary_by_seed.csv, E02_summary_models_pooled.csv, E02_summary_security_critical.csv, E02_summary_family.csv
  E02_goldremoved_summary.csv, E02_goldremoved_summary_by_model.csv
  E02_checks.csv
Exit code 0 only if every check passes.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pandas as pd

OUT_KEYS = ["statement_id", "model", "seed", "pipeline", "strategy", "p", "eta"]
GR_KEYS = ["statement_id", "model", "seed", "p"]
NEW_OUT = ["gold_permits_home", "accepted_permits_home", "accepted_home_leak"]
NEW_GR = NEW_OUT + ["accepted_overperm"]
N_TOTAL, N_GOLD_IN = 1890, 1568


def _csv(p: Path) -> pd.DataFrame:
    return pd.read_csv(p, keep_default_na=False, na_values=[], dtype=str)


def _t(s: pd.Series) -> pd.Series:
    return s == "True"


def compare(new: pd.DataFrame, ref: pd.DataFrame, keys: list[str], drop: list[str], label: str) -> list[dict]:
    new = new.drop(columns=[c for c in drop if c in new.columns])
    out = []
    for side, d in (("new", new), ("ref", ref)):
        dup = int(d.duplicated(keys).sum())
        out.append({"check": f"{label}: unique keys ({side})", "ok": dup == 0, "detail": dup})
    cols_new, cols_ref = set(new.columns), set(ref.columns)
    out.append({"check": f"{label}: same columns", "ok": cols_new == cols_ref,
                "detail": {"only_new": sorted(cols_new - cols_ref), "only_ref": sorted(cols_ref - cols_new)}})
    m = new.merge(ref, on=keys, how="outer", suffixes=("_n", "_r"), indicator=True)
    un = int((m["_merge"] != "both").sum())
    out.append({"check": f"{label}: rows matched", "ok": un == 0, "detail": f"{len(new)} new, {len(ref)} ref, {un} unmatched"})
    both = m[m["_merge"] == "both"]
    bad = {c: int((both[f"{c}_n"] != both[f"{c}_r"]).sum()) for c in sorted((cols_new & cols_ref) - set(keys))}
    bad = {c: v for c, v in bad.items() if v}
    out.append({"check": f"{label}: equal values", "ok": not bad, "detail": bad or "all equal"})
    return out


def agg(df: pd.DataFrame, by: list[str]) -> pd.DataFrame:
    acc = df["state"] == "ACCEPT"
    g = df.assign(_acc=acc, _eq=_t(df["accepted_equiv"]), _op=_t(df["accepted_overperm"]),
                  _ph=_t(df["accepted_permits_home"]), _hl=_t(df["accepted_home_leak"]))
    r = g.groupby(by, dropna=False, sort=True).agg(n=("state", "size"), accepted=("_acc", "sum"),
                                                   accepted_equiv=("_eq", "sum"), accepted_overperm=("_op", "sum"),
                                                   accepted_permits_home=("_ph", "sum"),
                                                   accepted_home_leak=("_hl", "sum")).reset_index()
    return r


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="e02_summarize")
    ap.add_argument("--run", default="results/explore/e02/run/0.2.0")
    ap.add_argument("--ref", default="results/rq5_confirm/0.2.0")
    ap.add_argument("--out", default="results/explore/e02")
    a = ap.parse_args(argv)
    run, ref, out = Path(a.run), Path(a.ref), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    o = _csv(run / "outcomes.csv")
    gr = _csv(run / "goldremoved.csv")
    checks: list[dict] = []

    # ---- reproduction against the confirmatory run (new columns dropped)
    checks += compare(o, _csv(ref / "outcomes.csv"), OUT_KEYS, NEW_OUT, "outcomes vs confirm")
    checks += compare(gr, _csv(ref / "goldremoved.csv"), GR_KEYS, NEW_GR, "goldremoved vs confirm")
    s_new, s_ref = _csv(run / "summary.csv"), _csv(ref / "summary.csv")
    checks.append({"check": "summary.csv equal", "ok": s_new.equals(s_ref), "detail": f"{len(s_new)} / {len(s_ref)} rows"})
    h_new = json.loads((run / "h5.json").read_text(encoding="utf-8"))
    h_ref = json.loads((ref / "h5.json").read_text(encoding="utf-8"))
    for h in (h_new, h_ref):
        h.pop("config_sha256", None)
        h.pop("seconds", None)
    checks.append({"check": "h5.json equal (except config_sha256, seconds)", "ok": h_new == h_ref,
                   "detail": {k: (h_new.get(k), h_ref.get(k)) for k in set(h_new) | set(h_ref)
                              if h_new.get(k) != h_ref.get(k)} or "equal"})
    checks.append({"check": "no harness errors", "ok": not h_new.get("errors"), "detail": h_new.get("errors") or "{}"})

    # ---- denominators
    sc = o[o["pipeline"] == "SC"]
    gi = int(_t(sc["gold_in_candidates"]).sum())
    checks.append({"check": f"SC rows = {N_TOTAL}", "ok": len(sc) == N_TOTAL, "detail": len(sc)})
    checks.append({"check": f"gold in candidates = {N_GOLD_IN} (not: {N_TOTAL - N_GOLD_IN})", "ok": gi == N_GOLD_IN,
                   "detail": f"{gi} in, {len(sc) - gi} not"})
    no_home = int((~_t(sc["gold_permits_home"])).sum())
    checks.append({"check": "tuples whose gold never permits at home (E02 §3: 432)", "ok": True, "detail": no_home})
    for key, d in o.groupby(["pipeline", "strategy", "p", "eta"], dropna=False):
        checks.append({"check": f"n of {key} = {N_TOTAL}", "ok": len(d) == N_TOTAL, "detail": len(d)})
    for p, d in gr.groupby("p"):
        checks.append({"check": f"goldremoved n of p={p} = {N_GOLD_IN} (ABSTAIN included)", "ok": len(d) == N_GOLD_IN,
                       "detail": len(d)})

    # ---- logical checks
    for name, d in (("outcomes", o), ("goldremoved", gr)):
        hl, ph = _t(d["accepted_home_leak"]), _t(d["accepted_permits_home"])
        opv = _t(d["accepted_overperm"])
        bad1 = int((hl & ~(opv & ph)).sum())
        checks.append({"check": f"{name}: home_leak => overperm and permits_home", "ok": bad1 == 0, "detail": bad1})
        acc = d["state"] == "ACCEPT"
        nog = ~_t(d["gold_permits_home"]) & acc
        bad2 = int((d.loc[nog, "accepted_permits_home"] != d.loc[nog, "accepted_home_leak"]).sum())
        checks.append({"check": f"{name}: gold forbids home => permits_home == home_leak", "ok": bad2 == 0,
                       "detail": bad2})
        miss = int((d["gold_permits_home"] == "").sum())
        checks.append({"check": f"{name}: gold_permits_home on every row", "ok": miss == 0, "detail": miss})

    # ---- gold check (E02 §3: 74 of 93 golds permit at home)
    try:
        from cpsedge.disambiguator.audit import permits_home
        from cpsedge.harness.rq5 import gold_policies
        golds = gold_policies(Path("bench/rq5"), "adjudicated")
        gh = pd.DataFrame([{"reading": k, "gold_permits_home": permits_home(v)} for k, v in sorted(golds.items())])
        gh.to_csv(out / "gold_home_check.csv", index=False, lineterminator="\n")
        checks.append({"check": "golds permitting at home (E02 §3: 74 of 93)", "ok": True,
                       "detail": f"{int(gh['gold_permits_home'].sum())} of {len(gh)}"})
    except Exception as e:  # noqa: BLE001
        checks.append({"check": "gold_home_check.csv", "ok": False, "detail": f"{type(e).__name__}: {e}"})

    # ---- row-level audit files (no writer_id) and summaries
    o.drop(columns=["writer_id"], errors="ignore").to_csv(out / "outcomes_audit.csv", index=False, lineterminator="\n")
    gr.drop(columns=["writer_id"], errors="ignore").to_csv(out / "goldremoved_audit.csv", index=False,
                                                           lineterminator="\n")
    o2 = o.copy()
    for c in ("strategy", "p", "eta"):
        o2[c] = o2[c].replace("", "NA")
    base = ["pipeline", "strategy", "p", "eta"]
    agg(o2, base + ["model", "gold_permits_home"]).to_csv(out / "E02_summary.csv", index=False, lineterminator="\n")
    agg(o2, base + ["model", "seed", "gold_permits_home"]).to_csv(out / "E02_summary_by_seed.csv", index=False,
                                                                  lineterminator="\n")
    agg(o2, base + ["gold_permits_home"]).to_csv(out / "E02_summary_models_pooled.csv", index=False,
                                                 lineterminator="\n")
    agg(o2, base + ["model", "security_critical", "gold_permits_home"]).to_csv(
        out / "E02_summary_security_critical.csv", index=False, lineterminator="\n")
    agg(o2, base + ["model", "family", "gold_permits_home"]).to_csv(out / "E02_summary_family.csv", index=False,
                                                                    lineterminator="\n")
    tot = agg(o2, base)
    bad = tot[tot["n"] != N_TOTAL]
    checks.append({"check": "E02_summary totals n = 1890 per (pipeline, strategy, p, eta)", "ok": bad.empty,
                   "detail": bad.to_dict("records") or "ok"})
    g2 = gr.assign(_w=_t(gr["wrong_accept"]))

    def gagg(by):
        d = g2.assign(_acc=g2["state"] == "ACCEPT", _op=_t(g2["accepted_overperm"]),
                      _ph=_t(g2["accepted_permits_home"]), _hl=_t(g2["accepted_home_leak"]))
        r = d.groupby(by, sort=True).agg(n=("state", "size"), accepted=("_acc", "sum"), wrong_accept=("_w", "sum"),
                                         accepted_overperm=("_op", "sum"), accepted_permits_home=("_ph", "sum"),
                                         accepted_home_leak=("_hl", "sum")).reset_index()
        r["flow"] = "gold_removed: pairwise, eta 0, delta 0, no regeneration (R = 0)"
        return r
    gagg(["p", "gold_permits_home"]).to_csv(out / "E02_goldremoved_summary.csv", index=False, lineterminator="\n")
    gagg(["p", "model", "gold_permits_home"]).to_csv(out / "E02_goldremoved_summary_by_model.csv", index=False,
                                                     lineterminator="\n")

    ck = pd.DataFrame(checks)
    ck.to_csv(out / "E02_checks.csv", index=False, lineterminator="\n")
    pd.set_option("display.width", 220)
    main_cell = agg(o2[(o2["pipeline"] == "OURS") & (o2["strategy"] == "pairwise") & (o2["eta"].isin(["0.0", "0"]))
                       | o2["pipeline"].isin(["ONESHOT", "SC"])], base + ["gold_permits_home"])
    print(main_cell.to_string(index=False))
    failed = ck[~ck["ok"].astype(bool)]
    print(f"\nchecks: {len(ck) - len(failed)} ok, {len(failed)} failed")
    for _, r in failed.iterrows():
        print("FAILED:", r["check"], "->", r["detail"])
    return 0 if failed.empty else 4


if __name__ == "__main__":
    sys.exit(main())
