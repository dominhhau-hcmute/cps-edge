"""Cached local LLM calls for RQ5 (ollama chat API). Key = (model, temperature, seed, sha256(prompt)); a rerun with
the same key returns the stored answer and never calls the model again (spec 05 §M9 step 4)."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

CACHE = Path(os.environ.get("CPSEDGE_RQ5_CACHE", "cache/llm/rq5_cache.sqlite"))
_LOCK = threading.Lock()


class LlmError(RuntimeError):
    pass


def _db() -> sqlite3.Connection:
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(CACHE, timeout=60)
    c.execute("CREATE TABLE IF NOT EXISTS calls (key TEXT PRIMARY KEY, model TEXT, temperature REAL, seed INTEGER, "
              "prompt_sha TEXT, text TEXT, latency_ms INTEGER, tokens_in INTEGER, tokens_out INTEGER, created REAL)")
    return c


def key_of(model: str, temperature: float, seed: int, system: str, prompt: str) -> str:
    h = hashlib.sha256((system + "\n\x00\n" + prompt).encode("utf-8")).hexdigest()
    return f"{model}|{temperature:g}|{seed}|{h}"


def chat(model: str, prompt: str, *, system: str = "", temperature: float = 0.0, seed: int = 0,
         json_mode: bool = False, url: Optional[str] = None) -> dict:
    """{"text", "latency_ms", "tokens_in", "tokens_out", "cached"}."""
    k = key_of(model, temperature, seed, system, prompt)
    with _LOCK:
        c = _db()
        row = c.execute("SELECT text, latency_ms, tokens_in, tokens_out FROM calls WHERE key=?", (k,)).fetchone()
        c.close()
    if row:
        return {"text": row[0], "latency_ms": row[1], "tokens_in": row[2], "tokens_out": row[3], "cached": True}
    if os.environ.get("CPSEDGE_LLM_OFFLINE") == "1":       # E02: replay from the cache only; no request is built
        raise LlmError(f"offline: cache miss for model {model!r} (key {k[:60]}...)")
    url = (url or os.environ.get("CPSEDGE_LLM_URL", "http://localhost:11434")).rstrip("/")
    msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
    body = {"model": model, "stream": False, "messages": msgs,
            "options": {"temperature": temperature, "seed": seed,
                        "num_predict": int(os.environ.get("CPSEDGE_LLM_MAX_TOKENS", "2048"))}}
    if json_mode:
        body["format"] = "json"
    data = json.dumps(body).encode("utf-8")
    last: Exception | None = None
    for attempt in range(4):
        t0 = time.time()
        try:
            req = urllib.request.Request(url + "/api/chat", data, {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=float(os.environ.get("CPSEDGE_LLM_TIMEOUT_S", "900"))) as r:
                d = json.loads(r.read().decode("utf-8"))
            out = {"text": (d.get("message") or {}).get("content", ""), "latency_ms": int((time.time() - t0) * 1000),
                   "tokens_in": d.get("prompt_eval_count"), "tokens_out": d.get("eval_count"), "cached": False}
            with _LOCK:
                c = _db()
                c.execute("INSERT OR IGNORE INTO calls VALUES (?,?,?,?,?,?,?,?,?,?)",
                          (k, model, temperature, seed, k.split("|")[-1], out["text"], out["latency_ms"],
                           out["tokens_in"], out["tokens_out"], time.time()))
                c.commit()
                row = c.execute("SELECT text FROM calls WHERE key=?", (k,)).fetchone()     # first stored wins
                c.close()
            out["text"] = row[0]
            return out
        except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
            last = e
            time.sleep(2 * (attempt + 1))
    raise LlmError(f"ollama at {url} not reachable for model {model!r}: {last}")
