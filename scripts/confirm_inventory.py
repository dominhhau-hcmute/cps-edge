"""What already exists for the confirmatory owners (read-only; changes nothing).

    uv run python scripts/confirm_inventory.py [--owners configs/confirm_owners.txt]

Prints, per input of the RQ1/RQ3 confirmatory runs, how many of the owners have it, and whether
data/workloads/assignment.csv covers them (if not, `workloads build` must NOT simply be rerun on the confirm list:
it rewrites assignment.csv for that list only).
"""
from __future__ import annotations

import argparse
import csv
import sqlite3
from pathlib import Path


def owners(path: Path) -> list[str]:
    return [x.strip() for x in path.read_text(encoding="utf-8").splitlines() if x.strip() and not x.startswith("#")]


def store_owners(path: str, table: str) -> set[str]:
    if not Path(path).exists():
        return set()
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        return {r[0] for r in con.execute(f"SELECT DISTINCT owner FROM {table}")}
    except sqlite3.Error:
        return set()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--owners", default="configs/confirm_owners.txt")
    ap.add_argument("--pilot", default="configs/pilot_owners.txt")
    ap.add_argument("--workloads", default="data/workloads_confirm", help="data/workloads for the pilot")
    a = ap.parse_args()
    conf = owners(Path(a.owners))
    pilot = owners(Path(a.pilot)) if Path(a.pilot).exists() else []
    n = len(conf)
    print(f"{n} confirmatory owners ({a.owners}); {len(pilot)} pilot owners; overlap {len(set(conf) & set(pilot))}")

    def line(name, have):
        have = set(have) & set(conf)
        miss = [o for o in conf if o not in have]
        print(f"  {name:<44} {len(have):>3}/{n}" + (f"   missing e.g. {', '.join(m[:8] for m in miss[:3])}" if miss else ""))

    print("annotations (device calibrate / geofence / threshold):")
    for m in ("aci", "argmax", "threshold", "geofence_a50", "mondrian_geo"):
        line(f"data/annotations/{m}", [p.stem for p in Path("data/annotations", m).glob("*.parquet")])
    print("workloads:")
    for w in ("W1", "W2", "W4", "W3a", "W3b", "W3c", "W3d", "W3e"):
        line(f"{a.workloads}/{w}", [p.stem for p in Path(a.workloads, w).glob("*.jsonl")])
    for w in ("W3a", "W3b", "W3c", "W3d", "W3e"):
        line(f"{a.workloads}/home/{w}", [p.stem for p in Path(a.workloads, "home", w).glob("*.jsonl")])
    asg = Path(a.workloads, "assignment.csv")
    rows = list(csv.DictReader(asg.open(encoding="utf-8"))) if asg.exists() else []
    line(f"{a.workloads}/assignment.csv", [r["owner"] for r in rows])
    print(f"    assignment.csv has {len(rows)} owners in total "
          f"({len({r['owner'] for r in rows} & set(pilot))} pilot)")
    print("stores:")
    for s in ("store/records.sqlite", "store/records_threshold.sqlite", "store/records_geofence_a50.sqlite",
              "store/records_mondrian_geo.sqlite"):
        line(s, store_owners(s, "records"))
    for s in ("store/policy.sqlite", "store/policy_home.sqlite"):
        line(s, store_owners(s, "versions"))
    fz = Path("configs/FROZEN.sha256")
    print(f"freeze: {'configs/FROZEN.sha256 present' if fz.exists() else 'NOT frozen yet (scripts/freeze.py)'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
