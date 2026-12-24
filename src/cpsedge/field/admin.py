"""Admin tool for sealed field data (app v0.3). Run from the repo root on the lab machine:

  uv run python -m cpsedge.field.admin request   --device hau --from "2026-11-26 10:45" --to "2026-11-26 10:59" \\
                                                --reason "kiem tra lich trinh" --requester "NCS Hau"
  uv run python -m cpsedge.field.admin requests  [--device hau]
  uv run python -m cpsedge.field.admin disclosed --device hau            # opened fixes -> data/field_private/*.csv
  uv run python -m cpsedge.field.admin escrow-keygen --out keys/dpo      # once per key holder, on THEIR machine
  uv run python -m cpsedge.field.admin escrow-keys --dpo keys/dpo_public.b64 --ind keys/ind_public.b64 \\
                                                --out <android project>/app/src/main/assets/escrow_keys.json
  uv run python -m cpsedge.field.admin escrow-open --device hau --from ... --to ... --reason ... --requester ... \\
                                                --dpo-key dpo_private.pem --ind-key ind_private.pem
  uv run python -m cpsedge.field.admin forget    --device hau --yes      # delete everything of one phone

Times are local (--zone, default Asia/Ho_Chi_Minh), "YYYY-MM-DD HH:MM", both ends included.
A request is shown on the phone at its next upload (<= 5 min); the owner agrees or refuses there.
Opened coordinates are written only under data/field_private/ (gitignored) and never printed.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import datetime
from pathlib import Path


def _t(s: str, zone: str) -> int:
    from zoneinfo import ZoneInfo

    return int(datetime.strptime(s.strip(), "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo(zone)).timestamp())


def _fmt(t, zone: str) -> str:
    from zoneinfo import ZoneInfo

    return "–" if t is None else datetime.fromtimestamp(int(t), ZoneInfo(zone)).strftime("%Y-%m-%d %H:%M")


def _device(db, key: str) -> str:
    rows = db._con.execute("SELECT device, name FROM devices").fetchall()
    hit = [d for d, n in rows if d == key or d.startswith(key) or n == key]
    if len(hit) != 1:
        raise SystemExit(f"device '{key}': {len(hit)} matches ({', '.join(f'{d[:8]}={n}' for d, n in rows)})")
    return hit[0]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="cpsedge.field.admin", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default="store/field.sqlite")
    ap.add_argument("--zone", default="Asia/Ho_Chi_Minh")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("request", "escrow-open"):
        p = sub.add_parser(name)
        p.add_argument("--device", required=True)
        p.add_argument("--from", dest="t_from", required=True)
        p.add_argument("--to", dest="t_to", required=True)
        p.add_argument("--reason", required=True)
        p.add_argument("--requester", required=True)
        if name == "escrow-open":
            p.add_argument("--dpo-key", required=True)
            p.add_argument("--ind-key", required=True)
    p = sub.add_parser("requests")
    p.add_argument("--device")
    p = sub.add_parser("disclosed")
    p.add_argument("--device", required=True)
    p.add_argument("--out", default="data/field_private")
    p = sub.add_parser("escrow-keygen")
    p.add_argument("--out", required=True, help="path prefix, e.g. keys/dpo")
    p = sub.add_parser("escrow-keys")
    p.add_argument("--dpo", required=True)
    p.add_argument("--ind", required=True)
    p.add_argument("--out", required=True)
    p = sub.add_parser("forget")
    p.add_argument("--device", required=True)
    p.add_argument("--yes", action="store_true")
    a = ap.parse_args(argv)

    from cpsedge.field import seal

    if a.cmd == "escrow-keygen":
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        priv, pub = seal.escrow_keygen(a.out)
        print(f"private key: {priv}  (keep offline, only its holder)\npublic key:  {pub}  "
              f"fingerprint {seal.fingerprint(Path(pub).read_text())}")
        return 0
    if a.cmd == "escrow-keys":
        dpo, ind = Path(a.dpo).read_text().strip(), Path(a.ind).read_text().strip()
        out = {"dpo": dpo, "ind": ind, "fp_dpo": seal.fingerprint(dpo), "fp_ind": seal.fingerprint(ind)}
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(json.dumps(out, indent=1) + "\n")
        print(f"wrote {a.out}: fp_dpo {out['fp_dpo']}, fp_ind {out['fp_ind']} (rebuild the APK)")
        return 0

    from cpsedge.field.server import FieldDB

    db = FieldDB(a.db)
    try:
        if a.cmd == "request":
            dev = _device(db, a.device)
            rid = db.add_request(dev, _t(a.t_from, a.zone), _t(a.t_to, a.zone) + 59, a.reason, a.requester)
            print(f"request {rid} for {dev[:8]}: {a.t_from} .. {a.t_to}. Shown on the phone at its next upload.")
        elif a.cmd == "requests":
            dev = _device(db, a.device) if a.device else None
            for r in db.requests(dev):
                print(f"#{r['id']:<4} {r['device'][:8]} {_fmt(r['from'], a.zone)} .. {_fmt(r['to'], a.zone)[11:]}  "
                      f"{r['status']:<8} {r['source'] or '':<6} opened {r['n_opened'] or 0}/{r['n_sealed'] or 0}"
                      f"{' BAD ' + str(r['n_bad']) if r['n_bad'] else ''}  by {r['requester']}: {r['reason']}")
        elif a.cmd == "disclosed":
            dev = _device(db, a.device)
            rows = db.disclosed(dev)
            Path(a.out).mkdir(parents=True, exist_ok=True)
            f = Path(a.out) / f"{dev[:8]}.disclosed.csv"
            with open(f, "w", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(["t_utc", "time_local", "lat", "lon", "acc", "d_home", "request_id"])
                for t, la, lo, acc, d, rid in rows:
                    w.writerow([t, _fmt(t, a.zone), la, lo, acc, d, rid])
            print(f"{len(rows)} opened fixes -> {f} (gitignored folder; do not share)")
        elif a.cmd == "escrow-open":
            dev = _device(db, a.device)
            shares = db.escrow_shares(dev)
            if not shares:
                raise SystemExit("no escrow shares from this phone (escrow_keys.json missing in the APK?)")
            t0, t1 = _t(a.t_from, a.zone), _t(a.t_to, a.zone) + 59
            rid = db.add_request(dev, t0, t1, a.reason, a.requester, escrow=True)
            keys: dict = {m: [] for m in range(t0 // 60, t1 // 60 + 1)}
            for sh in shares:                    # usually one pair; older pairs only if the master was recreated
                master = seal.escrow_unwrap(sh[1], sh[3], Path(a.dpo_key).read_bytes(), Path(a.ind_key).read_bytes())
                for m in keys:
                    keys[m].append(seal.minute_key(master, dev, m))
                del master
            r = db.open_request(dev, rid, keys, "escrow")
            del keys
            print(f"escrow request {rid}: opened {r['opened']} of {r['sealed']} sealed fixes, bad {r['bad']}")
        elif a.cmd == "forget":
            dev = _device(db, a.device)
            if not a.yes:
                raise SystemExit(f"this deletes every row of {dev[:8]}; add --yes")
            print(db.forget(dev))
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
