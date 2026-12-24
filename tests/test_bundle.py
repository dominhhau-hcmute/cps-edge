"""Result bundles: naming, contents, manifest, zip, log capture, error status."""
from __future__ import annotations

import json
import zipfile
from datetime import datetime, timezone

import pytest

from cpsedge.harness import RunBundle, verify_manifest


def test_bundle_name_uses_vietnam_time(tmp_path):
    now = datetime(2026, 11, 14, 6, 22, 5, tzinfo=timezone.utc)          # 13:22:05 in Ho Chi Minh
    with RunBundle("m6calib-mondrian-pilot", "0.1.0", root=tmp_path, now=now) as b:
        pass
    assert b.name == "20261114T132205-v0.1.0-m6calib-mondrian-pilot"
    meta = json.loads((b.dir / "run_meta.json").read_text(encoding="utf-8"))
    assert meta["start_local"].endswith("+07:00") and meta["status"] == "ok"


def test_bundle_contents_manifest_and_zip(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "configs").mkdir()
    (tmp_path / "configs" / "common.yaml").write_text("seed: 1\n", encoding="utf-8")
    (tmp_path / "data" / "truth").mkdir(parents=True)
    (tmp_path / "data" / "truth" / "es_a.parquet").write_bytes(b"PAR1fake")
    (tmp_path / "out.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    with RunBundle("kind", "0.1.0", root=tmp_path / "bundles", argv=["cpsedge", "x"], purpose="test") as b:
        b.add_config("configs/common.yaml")
        b.add_input("data/truth/es_a.parquet")
        print("hello from the run")
        b.add_result("out.csv", "tables")
        b.skip("es_b", "no_test_rows")
        b.meta["owners"] = ["es_a", "es_b"]
    d = b.dir
    for rel in ("README.txt", "MANIFEST.sha256", "environment.json", "run_meta.json", "skipped.txt",
                "configs/configs/common.yaml", "inputs/data/truth/es_a.parquet", "results/tables/out.csv",
                "logs/driver.log"):
        assert (d / rel).exists(), rel
    assert "hello from the run" in (d / "logs" / "driver.log").read_text(encoding="utf-8")
    assert "es_b\tno_test_rows" in (d / "skipped.txt").read_text(encoding="utf-8")
    meta = json.loads((d / "run_meta.json").read_text(encoding="utf-8"))
    assert meta["owners"] == ["es_a", "es_b"] and meta["purpose"] == "test"
    assert any(k.endswith("common.yaml") for k in meta["config_sha256"])
    assert verify_manifest(d) == []
    with zipfile.ZipFile(b.zip_path) as z:
        names = z.namelist()
        assert f"{b.name}/MANIFEST.sha256" in names and f"{b.name}/inputs/data/truth/es_a.parquet" in names
        assert z.getinfo(f"{b.name}/inputs/data/truth/es_a.parquet").compress_type == zipfile.ZIP_STORED
    (d / "results" / "tables" / "out.csv").write_text("tampered\n", encoding="utf-8")
    assert verify_manifest(d) == ["results/tables/out.csv"]


def test_bundle_records_errors_and_never_overwrites(tmp_path):
    now = datetime(2026, 11, 14, 6, 0, 0, tzinfo=timezone.utc)
    with pytest.raises(RuntimeError):
        with RunBundle("k", "0.1.0", root=tmp_path, now=now) as b:
            raise RuntimeError("boom")
    meta = json.loads((b.dir / "run_meta.json").read_text(encoding="utf-8"))
    assert meta["status"] == "error" and "boom" in meta["error"]
    with pytest.raises(FileExistsError):
        RunBundle("k", "0.1.0", root=tmp_path, now=now)
