"""Freeze the confirmatory design (spec 08 §M18.5, PREREG v1.0 §1).

    uv run python scripts/freeze.py --bump 0.2.0      # once: set the version in configs/common.yaml and pyproject.toml
    uv run python scripts/freeze.py                   # write configs/FROZEN.sha256
    uv run python scripts/freeze.py --check           # before every confirmatory run: exit 1 if anything changed

Hashes are taken on LF-normalised bytes (same rule as the bundle MANIFEST), so a Windows CRLF checkout and a
Linux checkout give the same file. The git commit is written in the header of FROZEN.sha256 (not in the PREREG,
which is itself hashed). After writing: commit FROZEN.sha256; every later change to a frozen file is a Deviation.
"""
from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

OUT = Path("configs/FROZEN.sha256")
# Append-only log of changes made AFTER the freeze (spec 08 §M18.5). Not hashed, otherwise recording a deviation
# would itself break the check.
DEVIATIONS = Path("configs/DEVIATIONS.md")
# what PREREG v1.0 §1 freezes; globs relative to the repo root
PATTERNS = ["configs/**/*.yaml", "configs/*.txt", "configs/*.md",
            "bench/templates/**/*", "bench/sensitivity/**/*", "schema/*.yaml"]
OPTIONAL = ["placeholders.csv", "paper/placeholders.csv", "paper/results/placeholders.csv", "PREREG_v1.0.md"]
# Addenda (PREREG v1.0 §1, DEVIATIONS.md): parts of the design frozen later, each in its own
# configs/FROZEN_<name>.sha256. Files of an addendum are left out of the main check; before the addendum is
# frozen they are reported as PENDING (not an error), after that they are checked like the main design.
ADDENDA = {
    "rq5": ["configs/rq5/**/*", "configs/PREREG_RQ5_addendum.md",
            "bench/rq5/statements.jsonl", "bench/rq5/splits.json", "bench/rq5/gold.json", "bench/rq5/gold/*.cedar",
            "bench/rq5/annotation/kappa.json", "bench/rq5/templates/*.yaml", "bench/rq5/probes/*.jsonl",
            "src/cpsedge/bench/rq5_templates.py", "src/cpsedge/authoring/m9.py",
            "src/cpsedge/disambiguator/m11.py", "src/cpsedge/harness/rq5.py",
            # the participant pages and what they were built from (their instructions are part of the design)
            "bench/rq5/annotate.html", "bench/rq5/writers/write.html", "bench/rq5/writers/assignment.json",
            "bench/rq5/paraphrases/filter.html", "bench/rq5/paraphrases/raw.jsonl",
            "bench/rq5/paraphrases/auto_rejected.jsonl", "bench/rq5/paraphrases/filter_kappa.json",
            "src/cpsedge/bench/rq5_annotate.py", "src/cpsedge/bench/rq5_writers.py",
            # added 2026-12-16, before freezing: writer check (K1/K2), adjudication, consent, paraphrase model
            "bench/rq5/writers/*", "bench/rq5/paraphrases/*", "bench/rq5/annotation/*",
            "bench/rq5/consent*.json", "scripts/rq5_adjudicate.py"],
    "rq6": ["configs/rq6/**/*", "configs/PREREG_RQ6_addendum.md", "src/cpsedge/service/*.py",
            "src/cpsedge/harness/rq6.py", "src/cpsedge/field/phone.py", "src/cpsedge/predsvc/onnx_export.py",
            "android/app/src/main/java/vn/cpsedge/field/M6Phone*.kt", "android/app/src/main/assets/m6/m6_meta*.json"],
}
REQUIRED = ["configs/common.yaml", "configs/confirm_owners.txt", "configs/rq1/confirm.yaml",
            "configs/rq2/confirm.yaml", "configs/rq3/confirm.yaml", "configs/rq4/confirm.yaml"]


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def frozen_files() -> list[Path]:
    out: set[Path] = set()
    for pat in PATTERNS:
        out.update(p for p in Path(".").glob(pat) if p.is_file())
    out.update(Path(p) for p in OPTIONAL if Path(p).is_file())
    out = {p for p in out if p not in (OUT, DEVIATIONS) and "__pycache__" not in p.parts
           and p.suffix not in (".pyc", ".bak")}
    return sorted(out, key=lambda p: p.as_posix())


def addendum_path(name: str) -> Path:
    return Path("configs") / f"FROZEN_{name}.sha256"


def addendum_files(name: str) -> list[Path]:
    out = set()
    for pat in ADDENDA[name]:
        out.update(p for p in Path(".").glob(pat) if p.is_file() and "__pycache__" not in p.parts)
    return sorted(out, key=lambda p: p.as_posix())


def all_addendum_files() -> set:
    return {p.as_posix() for n in ADDENDA for p in addendum_files(n)}


def read_hashes(path: Path) -> dict:
    want = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            h, p = line.split("  ", 1)
            want[p] = h
    return want


def write_addendum(name: str) -> int:
    out = addendum_path(name)
    if out.exists():
        print(f"{out} exists: an addendum is frozen once. Record a change as a new deviation instead.")
        return 1
    files = addendum_files(name)
    need = [p for p in ADDENDA[name] if "*" not in p and not Path(p).is_file()]
    if need:
        print("missing addendum files:", *need, sep="\n  ")
        return 1
    head = [f"# CPS-Edge frozen addendum '{name}' (see configs/DEVIATIONS.md). Do not edit by hand: scripts/freeze.py",
            f"# version {version()}  commit {git('rev-parse', 'HEAD') or '-'}  code {code_sha()}  "
            f"frozen_at {datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}",
            f"# {len(files)} files, sha256 of LF-normalised bytes"]
    out.write_text("\n".join(head + [f"{sha(p)}  {p.as_posix()}" for p in files]) + "\n",
                   encoding="utf-8", newline="\n")
    print(f"wrote {out}: {len(files)} files")
    return 0


def git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


def code_sha() -> str:
    """Fingerprint of the code tree (same as environment.json 'code' of every bundle), for runs without git."""
    try:
        sys.path.insert(0, "src")
        from cpsedge.harness.bundle import code_fingerprint
        return code_fingerprint()["sha256"][:16]
    except Exception:  # noqa: BLE001
        return "?"


def version() -> str:
    m = re.search(r"^version:\s*([0-9.]+)", Path("configs/common.yaml").read_text(encoding="utf-8"), re.M)
    return m.group(1) if m else "?"


def bump(v: str) -> None:
    for path, pat, new in (("configs/common.yaml", r"^version:\s*[0-9.]+", f"version: {v}"),
                           ("pyproject.toml", r'^version\s*=\s*"[0-9.]+"', f'version = "{v}"')):
        p = Path(path)
        if not p.exists():
            print(f"skip {path} (not found)")
            continue
        s = p.read_text(encoding="utf-8")
        s2, n = re.subn(pat, new, s, count=1, flags=re.M)
        p.write_text(s2, encoding="utf-8", newline="")
        print(f"{path}: {'set to ' + v if n else 'NO version line found'}")
    init = Path("src/cpsedge/__init__.py")
    if init.exists() and "__version__" in init.read_text(encoding="utf-8"):
        s = re.sub(r'__version__\s*=\s*"[0-9.]+"', f'__version__ = "{v}"', init.read_text(encoding="utf-8"))
        init.write_text(s, encoding="utf-8", newline="")
        print(f"{init}: set to {v}")


def write() -> int:
    missing = [p for p in REQUIRED if not Path(p).is_file()]
    if missing:
        print("missing required files:", *missing, sep="\n  ")
        return 1
    if git("rev-parse", "HEAD") and git("status", "--porcelain", "--", "configs", "bench", "schema"):
        print("WARNING: uncommitted changes under configs/, bench/ or schema/. Commit first, then freeze, "
              "so the commit in the header contains exactly these files.")
    files = frozen_files()
    head = ["# CPS-Edge frozen confirmatory design (PREREG v1.0). Do not edit by hand: scripts/freeze.py",
            f"# version {version()}  commit {git('rev-parse', 'HEAD') or '-'}  code {code_sha()}  "
            f"frozen_at {datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}",
            f"# {len(files)} files, sha256 of LF-normalised bytes"]
    body = [f"{sha(p)}  {p.as_posix()}" for p in files]
    OUT.write_text("\n".join(head + body) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {OUT}: {len(files)} files, version {version()}")
    if not any(p.name.startswith("placeholders") for p in files):
        print("note: no placeholders.csv found (looked in: " + ", ".join(OPTIONAL[:3]) + ")")
    if version() == "0.1.0":
        print("WARNING: version is still 0.1.0; run with --bump 0.2.0 first")
    return 0


def check() -> int:
    if not OUT.exists():
        print(f"{OUT} not found: the design is not frozen yet")
        return 1
    want = read_hashes(OUT)
    extra = all_addendum_files()
    have = {p.as_posix(): sha(p) for p in frozen_files()}
    changed = [p for p in want if p in have and have[p] != want[p]]
    gone = [p for p in want if p not in have]
    new = [p for p in have if p not in want and p not in extra]
    bad = bool(changed or gone or new)
    for tag, xs in (("CHANGED", changed), ("MISSING", gone), ("NEW", new)):
        for p in xs:
            print(f"{tag:8} {p}")
    for name in ADDENDA:
        ap = addendum_path(name)
        files = {p.as_posix(): sha(p) for p in addendum_files(name)}
        if not ap.exists():
            print(f"PENDING  addendum '{name}': {len(files)} files not frozen yet (scripts/freeze.py --addendum {name})")
            continue
        aw = read_hashes(ap)
        for tag, xs in (("CHANGED", [p for p in aw if p in files and files[p] != aw[p]]),
                        ("MISSING", [p for p in aw if p not in files]),
                        ("NEW", [p for p in files if p not in aw])):
            for p in xs:
                print(f"{tag:8} {p}  (addendum {name})")
                bad = True
        if not bad:
            print(f"OK: addendum '{name}', {len(aw)} files unchanged")
    if bad:
        print("Frozen design differs: record each change as a Deviation in the PREREG before running.")
        return 1
    print(f"OK: {len(want)} frozen files unchanged")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="compare the repo with configs/FROZEN.sha256")
    ap.add_argument("--bump", metavar="VERSION", help="set the version in common.yaml / pyproject.toml and stop")
    ap.add_argument("--addendum", choices=sorted(ADDENDA), help="freeze one addendum (configs/FROZEN_<name>.sha256)")
    ap.add_argument("--list", choices=sorted(ADDENDA), help="print the files an addendum would freeze, write nothing")
    a = ap.parse_args()
    if not Path("configs").is_dir():
        print("run from the repo root")
        return 2
    if a.list:
        files = addendum_files(a.list)
        for p in files:
            print(p.as_posix())
        need = [p for p in ADDENDA[a.list] if "*" not in p and not Path(p).is_file()]
        print(f"{len(files)} files" + (f"; MISSING: {', '.join(need)}" if need else ""))
        return 0
    if a.bump:
        bump(a.bump)
        return 0
    if a.addendum:
        return write_addendum(a.addendum)
    if a.check:
        return check()
    if OUT.exists():
        print(f"{OUT} exists: the main design is frozen once. Use --check, or --addendum for a later part.")
        return 1
    return write()


if __name__ == "__main__":
    sys.exit(main())
