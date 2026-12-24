"""Update PREREG v1.0 for field app v0.3.0 (X7, X10, §7.4) and the freeze rows of §1.

Use it only BEFORE the freeze. After the freeze, changes go to configs/DEVIATIONS.md instead.

    uv run python scripts/prereg_x7.py configs/PREREG_v1.0.md          # show what would change
    uv run python scripts/prereg_x7.py configs/PREREG_v1.0.md --write  # apply (keeps a .bak copy)

Only whole lines are replaced, found by their start ("| X7 |", "4. **Field pilot", ...); the rest of the file,
including your own edits from the review, is left as is. Run it BEFORE scripts/freeze.py.
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

NEW = {
    "| Code |":
        "| Code | git commit recorded in the header of `configs/FROZEN.sha256` (written by `scripts/freeze.py`); "
        "`cpsedge` version 0.2.0 |",
    "| Configs frozen |":
        "| Configs frozen | every file listed in `configs/FROZEN.sha256`: `configs/**/*.yaml` (incl. "
        "`rq1/confirm*.yaml`, `rq2/confirm.yaml`, `rq3/confirm.yaml`, `rq4/confirm.yaml`), "
        "`configs/confirm_owners.txt`, `configs/*.md`, `bench/templates/**`, `bench/sensitivity/**`, "
        "`schema/*.yaml`, `placeholders.csv` if present. Checked before every confirmatory run with "
        "`scripts/freeze.py --check` |",
    "4. **Field pilot (Android).**":
        '4. **Field pilot (Android).** App v0.3.0 (X7): the phone learns home, freezes GEOFENCE and GEOFENCE-CP sets for every fix and uploads them; coordinates leave the phone in clear only in work hours when clearly away from home, are sealed (owner-held keys, opened per minute with consent or 2-of-2 escrow) in work hours otherwise, and are never uploaded outside work hours. Decisions go through M10 + M13 on the uploaded sets, with a hand-written cross-check (0 mismatches required). Data from app v0.1.x/v0.2.x are test data and are not analysed. It supplies the RQ6 phone numbers (sealing cost per fix, bytes per record); without real-phone measurements the on-device claim is removed (spec 08 §M18.4).',
    "| X7 |":
        "| X7 | 2026-11-21, revised 2026-11-25 | Field test (secondary, §7.4). App v0.1.x uploaded raw GPS; its data are test data only (database deleted 2026-11-23). From app v0.3.0 the phone freezes, for every fix, two sets for atHome (GEOFENCE with a home model learned on the phone; GEOFENCE-CP calibrated online on the owner's earlier self-reports) and uploads: outside work hours, the sets only (no coordinates in any form); in work hours with set_geo = {false}, accuracy ≤ 100 m and d − acc > r + 100 m, the sets and the coordinates; otherwise, the sets, an AES-256-GCM ciphertext of the fix and a hiding SHA-256 commitment. Keys: day key = HKDF(master, day), minute key = HKDF(day key, minute); only the phone holds the master key (Android Keystore). A sealed minute is opened only (a) when the owner approves a logged request on the phone, which then sends the keys of exactly those minutes, or (b) by 2-of-2 escrow (DPO + independent party, RSA-OAEP shares). The server enforces the upload rule and verifies every opened fix against its commitment. Remaining deviation from D1: coordinates of fixes clearly away from home in work hours are uploaded in clear. Written consent; `store/field.sqlite` gitignored on the lab machine; Cloudflare tunnel (TLS); database, escrow shares and field bundles deleted after the study (deleting the master and the shares makes every ciphertext unreadable). The app warns when a self-report contradicts the current fix. |",
    "| X10 |":
        '| X10 | 2026-11-21 | Field: a network-provider fix 986 m away (reported acc 228–406 m) made GEOFENCE release 3 at-home minutes. GEOFENCE-CP withheld them. The baseline rule is unchanged; from app v0.3.0, fixes with acc > 100 m get the set {true, false} for both GEOFENCE and GEOFENCE-CP on the phone and are sealed in work hours |',
}
TITLE_OLD, TITLE_NEW = "(DRAFT for review)", ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()
    p = Path(a.path)
    lines = p.read_text(encoding="utf-8").splitlines()
    found = set()
    for i, line in enumerate(lines):
        for start, new in NEW.items():
            if line.startswith(start) and start not in found:
                found.add(start)
                if line != new:
                    print(f"--- line {i + 1}\n- {line}\n+ {new}\n")
                    lines[i] = new
        if i == 0 and TITLE_OLD in line:
            lines[i] = line.replace(" " + TITLE_OLD, TITLE_NEW).replace(TITLE_OLD, TITLE_NEW)
            print(f"--- line 1 (title)\n+ {lines[i]}\n")
    for start in NEW:
        if start not in found:
            print(f"NOT FOUND (add by hand): line starting with {start!r}:\n  {NEW[start]}\n")
    if a.write:
        shutil.copyfile(p, p.with_suffix(p.suffix + ".bak"))
        p.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
        print(f"written {p} (backup {p.name}.bak)")
    else:
        print("dry run: add --write to apply")
    return 0


if __name__ == "__main__":
    sys.exit(main())
