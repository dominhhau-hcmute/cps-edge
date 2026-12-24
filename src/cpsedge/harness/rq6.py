"""RQ6 harness (spec 08 §M18.4): service security S1-S13, latency grid, phone cost, H6.

    uv run python -m cpsedge.harness.rq6 --config configs/rq6/confirm.yaml                 # confirmatory, bundle
    uv run python -m cpsedge.harness.rq6 --smoke                                          # tiny grid, no bundle
    uv run python -m cpsedge.harness.rq6 --only security|latency|phone

Outputs (out_dir/<version>/): security.csv, latency.csv, latency_summary.csv, phone.csv, h6.json.
"""
from __future__ import annotations

import csv
import json
import sqlite3
import sys
import time
from importlib.util import find_spec
from pathlib import Path

import yaml


def write_csv(path: Path, rows: list[dict], cols=None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    cols = cols or (list(dict.fromkeys(k for r in rows for k in r)) if rows else ["empty"])
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)


def _true(v) -> bool:
    """phone.csv read back as text has "True"/"False"; rows built in memory have bools."""
    return v is True or (isinstance(v, str) and v.strip().lower() == "true")


def _num(v) -> float:
    try:
        return float(v) if v not in (None, "") else 1e9
    except (TypeError, ValueError):
        return 1e9


def h6(cfg: dict, security: list[dict], summary: list[dict], phone: list[dict]) -> dict:
    hc = cfg.get("h6", {})
    pr = hc.get("primary", {"arm": "FROZEN", "interval": "24h"})
    cells = [s for s in summary if s["arm"] == pr["arm"] and s["interval"] == pr["interval"]]
    thr = hc.get("p95_ms_24h")
    worst = max((s["e2e_p95_ms"] for s in cells), default=None)
    service = ("no threshold ([CHECK] p95_ms_24h)" if thr is None else "not measured" if worst is None
               else "holds" if worst <= float(thr) else "fails")
    min_minutes = int(cfg.get("phone", {}).get("min_minutes", 1440))
    measured = [p for p in phone if (p.get("minutes") or 0) >= min_minutes]
    pm, pk = hc.get("phone_ms_per_min"), hc.get("phone_peak_mb")

    def verdict(ps: list[dict]) -> str:
        if not ps:
            return "no real-phone measurement: remove the on-device claim (spec 08 §M18.4)"
        if pm is None or pk is None:
            return "no threshold ([CHECK] phone_ms_per_min / phone_peak_mb)"
        ok = all(_num(p.get("ms_per_min_median")) <= float(pm) and _num(p.get("peak_mb")) <= float(pk)
                 and _true(p.get("m6_parity_ok")) for p in ps)
        return "holds" if ok else "fails"

    participants = [p for p in measured if not _true(p.get("researcher"))]
    device = verdict(measured)
    device_participants = verdict(participants)
    return {"primary": pr, "p95_ms_24h": thr, "worst_cell_p95_ms": worst,
            "cells": [{k: s[k] for k in ("load", "n_rules", "e2e_p95_ms", "pdp_p95_ms", "timeouts", "n")}
                      for s in cells],
            "service": service, "device": device, "phones_measured": len(measured),
            "device_participants_only": device_participants, "participant_phones_measured": len(participants),
            "security_pass": all(r["passed"] for r in security) if security else None,
            "security_failed": [r["id"] for r in security if not r["passed"]]}


def phone_from_db(path: str) -> list[dict]:
    from cpsedge.field.phone import phone_rows

    if not Path(path).exists():
        return []
    con = sqlite3.connect(path)
    try:
        return phone_rows(con)
    except sqlite3.OperationalError:          # server older than v0.4: no perf table
        return []
    finally:
        con.close()


def run(cfg: dict, out: Path, only=None, log=print) -> dict:
    client = cfg.get("client", "http")
    if client == "http" and find_spec("fastapi") is None:
        log("FastAPI not installed: client 'core' (uv add fastapi httpx for the HTTP path)")
        client = "core"
    out.mkdir(parents=True, exist_ok=True)
    paths, security, summary, phone = [], [], [], []
    if cfg.get("security", True) and only in (None, "security"):
        from cpsedge.service.security import run_all
        t0 = time.time()
        security = run_all(client)
        write_csv(out / "security.csv", security)
        paths.append(out / "security.csv")
        for r in security:
            log(f"{r['id']:4} {'PASS' if r['passed'] else 'FAIL'}  {r['evidence'][:160]}")
        log(f"security: {sum(r['passed'] for r in security)}/{len(security)} passed in {time.time() - t0:.0f} s")
    if "latency" in cfg and only in (None, "latency"):
        from cpsedge.service.latency import run_grid, summarize
        lc = cfg["latency"]
        rows = run_grid(Path(lc["world_dir"]), lc["loads"], lc["intervals"], lc["rules"], lc["arms"],
                        int(lc["requests_per_cell"]), int(lc["seed"]), int(lc.get("days", 8)), client, log,
                        source=lc.get("source"))
        summary = summarize(rows)
        write_csv(out / "latency.csv", rows)
        write_csv(out / "latency_summary.csv", summary)
        paths += [out / "latency.csv", out / "latency_summary.csv"]
    if "phone" in cfg and only in (None, "phone"):
        phone = phone_from_db(cfg["phone"]["field_db"])
        from cpsedge.field.phone import COLUMNS
        write_csv(out / "phone.csv", [{k: p.get(k) for k in COLUMNS} for p in phone], COLUMNS)
        paths.append(out / "phone.csv")
    verdict = h6(cfg, security, summary, phone)
    (out / "h6.json").write_text(json.dumps(verdict, indent=1, default=str) + "\n", encoding="utf-8")
    paths.append(out / "h6.json")
    log("H6: " + json.dumps({k: verdict[k] for k in ("service", "device", "worst_cell_p95_ms", "security_pass")}))
    return {"paths": paths, "h6": verdict}


SMOKE = {"rq": "rq6", "stage": "smoke", "client": "http", "security": True,
         "latency": {"world_dir": "store/rq6_worlds_smoke", "loads": [5], "days": 2, "intervals": ["15m", "1h", "24h"],
                     "rules": [2, 8], "arms": ["FROZEN", "FRESH-VETO", "BDD"], "requests_per_cell": 10, "seed": 1},
         "phone": {"field_db": "store/field.sqlite", "min_minutes": 1440},
         "h6": {"primary": {"arm": "FROZEN", "interval": "24h"}, "p95_ms_24h": None}, "out_dir": "results/rq6_smoke"}


def main(argv=None) -> int:
    import argparse

    from cpsedge.contracts import config_sha256, load_common

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default="configs/rq6/confirm.yaml")
    ap.add_argument("--smoke", action="store_true")
    ap.add_argument("--only", choices=["security", "latency", "phone"])
    ap.add_argument("--no-bundle", action="store_true")
    a = ap.parse_args(argv)
    version = load_common("configs/common.yaml").version
    if a.smoke:
        run(SMOKE, Path(SMOKE["out_dir"]) / version, a.only)
        return 0
    cfg = yaml.safe_load(Path(a.config).read_text(encoding="utf-8"))
    if cfg.get("rq") != "rq6":
        print(f"{a.config}: rq must be rq6")
        return 2
    out = Path(cfg["out_dir"]) / version
    if a.no_bundle or a.only:
        run(cfg, out, a.only)
        return 0
    from cpsedge.harness import RunBundle

    with RunBundle(f"rq6-{cfg.get('stage', 'confirm')}", version,
                   argv=["python", "-m", "cpsedge.harness.rq6", *sys.argv[1:]], purpose="") as b:
        for c in (a.config, "configs/common.yaml", "configs/PREREG_v1.0.md", "configs/FROZEN.sha256",
                  "configs/DEVIATIONS.md"):
            if Path(c).exists():
                b.add_config(c)
        res = run(cfg, out)
        for p in res["paths"]:
            b.add_result(p, "tables")
        b.meta.update({"stage": f"rq6.{cfg.get('stage')}", "config_sha256": config_sha256(a.config),
                       "h6": res["h6"]})
    print(f"\nbundle -> {b.dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
