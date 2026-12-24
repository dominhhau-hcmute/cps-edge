"""Result bundles: one self-contained, never-overwritten folder (+ zip) per run.

Name:  results/bundles/<YYYYMMDDTHHMMSS local Vietnam time>-v<version>-<kind>/
Layout (same idea as the lab's EVICON result folders):

    README.txt          what was run, why, how to reproduce it exactly
    MANIFEST.sha256     sha256 of every file in the bundle (LF, sorted, relative paths)
    environment.json    Python, OS, package versions, uv.lock sha256, git commit / branch / dirty
    run_meta.json       command line, parameters, owners, seeds, config sha256, times, status
    skipped.txt         owners not evaluated and why
    configs/            copies of the configuration files used
    inputs/             copies of the input data (owners.csv, truth / features parquet, ...)
    results/            tables/ raw/ calibration/ annotations/ ... (what the run produced)
    logs/driver.log     everything printed during the run
and next to it  <same name>.zip  (parquet/zip/gz stored, the rest deflated).

Spec 08 §M18.1 (run_meta.json, config_sha256) and §M18.3 (provenance of every number).
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import platform
import shutil
import subprocess
import sys
import traceback
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional
from zoneinfo import ZoneInfo

BUNDLE_TZ = "Asia/Ho_Chi_Minh"
PACKAGES = ("numpy", "pandas", "pyarrow", "scikit-learn", "scipy", "z3-solver", "cedarpy", "pydantic", "dd",
            "hypothesis", "pytest")
STORED_SUFFIXES = (".parquet", ".zip", ".gz", ".zst", ".png", ".pdf")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _git(*args: str) -> Optional[str]:
    try:
        out = subprocess.run(["git", *args], capture_output=True, text=True, timeout=10, check=True)
        return out.stdout.strip()
    except Exception:  # noqa: BLE001 - git missing or not a repository
        return None


def environment_info(repo: Path = Path(".")) -> dict:
    from importlib import metadata

    pkgs = {}
    for p in PACKAGES:
        try:
            pkgs[p] = metadata.version(p)
        except metadata.PackageNotFoundError:
            pkgs[p] = None
    try:
        cps = metadata.version("cpsedge")
    except metadata.PackageNotFoundError:
        cps = None
    status = _git("status", "--porcelain")
    lock = repo / "uv.lock"
    return {
        "python": sys.version.split()[0],
        "implementation": platform.python_implementation(),
        "executable": sys.executable,
        "os": platform.platform(),
        "machine": platform.machine(),
        "cpsedge": cps,
        "packages": pkgs,
        "uv_lock_sha256": _sha256(lock) if lock.exists() else None,
        "git": {"commit": _git("rev-parse", "HEAD"), "branch": _git("rev-parse", "--abbrev-ref", "HEAD"),
                "dirty": bool(status) if status is not None else None,
                "dirty_files": status.splitlines() if status else []},
        "bundle_time_zone": BUNDLE_TZ,
    }


class _Tee(io.TextIOBase):
    def __init__(self, *streams):
        self.streams = streams

    def write(self, s):  # noqa: D102
        for st in self.streams:
            st.write(s)
            st.flush()
        return len(s)

    def flush(self):  # noqa: D102
        for st in self.streams:
            st.flush()


class RunBundle:
    """Context manager around one run.

        with RunBundle("m6calib-mondrian-pilot", "0.1.0", argv=sys.argv, purpose="...") as b:
            b.add_config("configs/common.yaml")
            b.add_input("results/data/owners.csv")
            ... run ...
            b.add_result("results/m6/coverage.csv", "tables")
            b.skip("es_x", "no_test_rows")
            b.meta.update({...})
    """

    def __init__(self, kind: str, version: str, root: Path | str = "results/bundles", argv: Optional[list] = None,
                 purpose: str = "", zip_bundle: bool = True, now: Optional[datetime] = None):
        self.start_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        self.start_local = self.start_utc.astimezone(ZoneInfo(BUNDLE_TZ))
        safe_kind = "".join(ch if ch.isalnum() or ch in "-_." else "-" for ch in kind)
        self.name = f"{self.start_local:%Y%m%dT%H%M%S}-v{version}-{safe_kind}"
        self.root = Path(root)
        self.dir = self.root / self.name
        if self.dir.exists():
            raise FileExistsError(f"bundle {self.dir} already exists")
        self.version = version
        self.kind = kind
        self.argv = list(argv or sys.argv)
        self.purpose = purpose
        self.zip_bundle = zip_bundle
        self.meta: dict = {}
        self.skipped: list[tuple[str, str]] = []
        self.status = "running"
        self.error: Optional[str] = None
        self.zip_path: Optional[Path] = None
        self._log = None
        self._old = None

    # -- life cycle ----------------------------------------------------------
    def __enter__(self) -> "RunBundle":
        for sub in ("configs", "inputs", "results", "logs"):
            (self.dir / sub).mkdir(parents=True, exist_ok=True)
        self._log = open(self.dir / "logs" / "driver.log", "w", encoding="utf-8", newline="\n")
        self._old = (sys.stdout, sys.stderr)
        sys.stdout = _Tee(self._old[0], self._log)
        sys.stderr = _Tee(self._old[1], self._log)
        print(f"bundle {self.name}")
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if exc is not None:
            self.status = "error"
            self.error = "".join(traceback.format_exception(exc_type, exc, tb))
            print(self.error, file=sys.stderr)
        else:
            self.status = "ok"
        sys.stdout, sys.stderr = self._old
        self._log.close()
        self.finish()
        return False  # never swallow the exception

    # -- content ---------------------------------------------------------------
    def _copy(self, src: Path | str, dest_sub: str, keep_rel: bool = True) -> Path:
        src = Path(src)
        if not src.exists():
            raise FileNotFoundError(src)
        rel = Path(os.path.relpath(src.resolve(), Path.cwd().resolve())) if keep_rel else Path(src.name)
        if rel.parts and rel.parts[0] == "..":
            rel = Path(src.name)
        dst = self.dir / dest_sub / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        return dst

    def add_config(self, path: Path | str) -> Optional[Path]:
        return self._copy(path, "configs") if Path(path).exists() else None

    def add_input(self, path: Path | str) -> Path:
        return self._copy(path, "inputs")

    def add_inputs(self, paths: Iterable[Path | str]) -> None:
        for p in paths:
            if Path(p).exists():
                self.add_input(p)

    def add_result(self, path: Path | str, sub: str = "") -> Path:
        dest = self.dir / "results" / sub / Path(path).name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, dest)
        return dest

    def skip(self, owner: str, reason: str) -> None:
        self.skipped.append((owner, reason))

    # -- closing files -------------------------------------------------------------
    def finish(self) -> None:
        end_utc = datetime.now(timezone.utc)
        tz = ZoneInfo(BUNDLE_TZ)
        (self.dir / "skipped.txt").write_text(
            "".join(f"{o}\t{r}\n" for o, r in self.skipped) or "(none)\n", encoding="utf-8", newline="\n")
        env = environment_info()
        self._json("environment.json", env)
        configs = sorted(p for p in (self.dir / "configs").rglob("*") if p.is_file())
        self._json("run_meta.json", {
            "bundle": self.name, "kind": self.kind, "version": self.version, "status": self.status,
            "command": " ".join(self.argv), "argv": self.argv, "purpose": self.purpose,
            "start_local": self.start_local.isoformat(timespec="seconds"),
            "end_local": end_utc.astimezone(tz).isoformat(timespec="seconds"),
            "start_utc": self.start_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "end_utc": end_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "duration_s": round((end_utc - self.start_utc).total_seconds(), 1),
            "config_sha256": {str(p.relative_to(self.dir / "configs")).replace(os.sep, "/"):
                              "sha256:" + hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
                              for p in configs},
            "skipped": [{"owner": o, "reason": r} for o, r in self.skipped],
            "error": self.error,
            **self.meta,
        })
        self._readme(env)
        self._manifest()
        if self.zip_bundle:
            self.zip_path = self._zip()

    def _json(self, name: str, obj: dict) -> None:
        (self.dir / name).write_text(json.dumps(obj, indent=2, ensure_ascii=False, default=str) + "\n",
                                     encoding="utf-8", newline="\n")

    def _readme(self, env: dict) -> None:
        git = env["git"]
        lines = [
            f"CPS-Edge result bundle  {self.name}",
            "=" * 72,
            f"Kind      : {self.kind}",
            f"Version   : v{self.version}  (git {git.get('commit') or 'n/a'}"
            f"{', UNCOMMITTED CHANGES' if git.get('dirty') else ''})",
            f"Started   : {self.start_local.isoformat(timespec='seconds')} (Asia/Ho_Chi_Minh)",
            f"Status    : {self.status}",
            f"Purpose   : {self.purpose or '-'}",
            "",
            "Command",
            f"  {' '.join(self.argv)}",
            "",
            "Reproduce",
            f"  git checkout {git.get('commit') or '<commit>'}",
            "  uv sync",
            "  copy inputs/ back to the repository root (same relative paths)",
            f"  {' '.join(self.argv)}",
            "",
            "Contents",
            "  run_meta.json     parameters, owners, config sha256, times, status",
            "  environment.json  Python, OS, packages, uv.lock sha256, git state",
            "  configs/          configuration files as used",
            "  inputs/           input data as used",
            "  results/          outputs of the run",
            "  logs/driver.log   everything printed during the run",
            "  skipped.txt       owners not evaluated and why",
            "  MANIFEST.sha256   check with: sha256sum -c MANIFEST.sha256",
        ]
        (self.dir / "README.txt").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")

    def _files(self) -> list[Path]:
        return sorted(p for p in self.dir.rglob("*") if p.is_file() and p.name != "MANIFEST.sha256")

    def _manifest(self) -> None:
        lines = [f"{_sha256(p)}  {p.relative_to(self.dir).as_posix()}" for p in self._files()]
        (self.dir / "MANIFEST.sha256").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")

    def _zip(self) -> Path:
        zp = self.root / f"{self.name}.zip"
        with zipfile.ZipFile(zp, "w") as z:
            for p in self._files() + [self.dir / "MANIFEST.sha256"]:
                arc = f"{self.name}/{p.relative_to(self.dir).as_posix()}"
                method = zipfile.ZIP_STORED if p.suffix in STORED_SUFFIXES else zipfile.ZIP_DEFLATED
                z.write(p, arc, compress_type=method)
        return zp


def verify_manifest(bundle_dir: Path) -> list[str]:
    """Files whose sha256 differs from MANIFEST.sha256 (empty list = intact)."""
    bad = []
    for line in (bundle_dir / "MANIFEST.sha256").read_text(encoding="utf-8").splitlines():
        digest, rel = line.split("  ", 1)
        p = bundle_dir / rel
        if not p.exists() or _sha256(p) != digest:
            bad.append(rel)
    return bad
