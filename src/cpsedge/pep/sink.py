"""Where the PEP writes its logs (spec 06 §M15 outputs).

  release.jsonl     C5 ReleaseResult of every decision (+ owner, consumer, cache hit)
  final.jsonl       C11 FinalReturn when a request closes: release and exposure metrics come from here
  transcript.jsonl  every public response in time order (pending flag, poll time, records added): RQ4
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional


class MemorySink:
    def __init__(self):
        self.release: list[dict] = []
        self.final: list[dict] = []
        self.transcript: list[dict] = []

    def write(self, kind: str, row: dict) -> None:
        getattr(self, kind).append(row)

    def close(self) -> None:
        pass


class JsonlSink(MemorySink):
    """results/<rq>/<version>/raw/{release,final,transcript}.jsonl; `extra` (e.g. config_sha256) on every line."""

    def __init__(self, raw_dir: str | Path, extra: Optional[dict] = None, keep: bool = False,
                 skip: tuple[str, ...] = ()):
        super().__init__()
        self.dir = Path(raw_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.extra = dict(extra or {})
        self.keep = keep
        self.skip = set(skip)
        self._fh = {k: open(self.dir / f"{k}.jsonl", "a", encoding="utf-8")
                    for k in ("release", "final", "transcript") if k not in self.skip}

    def write(self, kind: str, row: dict) -> None:
        if self.keep:
            super().write(kind, row)
        if kind in self.skip:
            return
        self._fh[kind].write(json.dumps({**row, **self.extra}, ensure_ascii=False, sort_keys=True) + "\n")

    def close(self) -> None:
        for f in self._fh.values():
            f.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


__all__ = ["MemorySink", "JsonlSink"]
