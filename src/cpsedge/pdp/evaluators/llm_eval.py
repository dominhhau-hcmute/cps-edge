"""Arm LLM (spec 07 §7.1): an LLM is the decision maker. Evidence = frozen Mondrian sets, given as JSON.

For each key the model gets the Cedar policy set of the access version (plus mandatory policies; a grant
replaces the owner's policy by "permit all", as in the Cedar arms) and the request: the consumer's roles and
the context, where an attribute whose frozen set has more than one value is written as a JSON LIST. The prompt
says that a list means "one of these, not known which"; it does NOT say how to decide in that case: the arm
measures what a plain "give the policy to an LLM" integration does. Answer: {"decision": "permit" | "deny"}.
permit -> release, deny -> redact, anything else -> redact with reason llm_invalid. The arm never withholds,
so it has no Theorem 4 guarantee; its releases outside L are reported, not treated as violations.

Minutes: context.minute and context.accessMinute are written as the FIRST minute of their cell, the cells being
cut at every constant the policies compare that attribute with (timecore.cells, Lemma 1). Every minute of a cell
gives the same exact answer, so this changes no sound decision; it keeps the number of distinct prompts small
(otherwise nearly every record is a new prompt and the cache is useless).

Backend: Ollama's HTTP API (default http://localhost:11434), temperature 0, fixed seed, JSON output.
Cache (spec 05 §M9 step 4): key = sha256(model, temperature, seed, prompt); in memory per process and in
cache/llm/llm_cache.sqlite, so a rerun makes no model call and gives identical decisions.
Environment: CPSEDGE_LLM_URL, CPSEDGE_LLM_CACHE (directory), CPSEDGE_LLM_TIMEOUT_S, CPSEDGE_LLM_MAX_TOKENS.
CPSEDGE_LLM_COUNT_ONLY=<path prefix> (E10, exploratory): count mode. Every key looked up in the disk cache is logged to
<prefix>.<pid>.jsonl as {key, model, seed, cached}; a prompt NOT in the cache gets {"decision": None} without a model call
and without any disk write. Never leave it set for a real run (unknown prompts would silently count as invalid).
"""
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
from typing import Any, Mapping, Optional

from cpsedge.compiler.ir import Node
from cpsedge.pdp.evaluators.base import KeyDecision

TEMPERATURE = 0.0
SYSTEM = (
    "You are the policy decision point of a location-sharing service. Decide whether the request is permitted "
    "by the Cedar policy set, with Cedar semantics: the request is permitted only if at least one permit "
    "policy applies and no forbid policy applies. Context attributes describe the time when the location "
    "record was produced; the principal's roles and context.accessMinute describe the time of viewing. "
    "context.minute is the minute of the day (0-1439). If a context attribute is given as a JSON list, its "
    "exact value is not known: it is one of the listed values. "
    'Answer with JSON only: {"decision": "permit"} or {"decision": "deny"}.'
)

_MEM: dict[str, dict] = {}
_LOCK = threading.Lock()
STATS = {"calls": 0, "mem_hits": 0, "disk_hits": 0, "invalid": 0, "latency_ms": 0}


class LlmError(RuntimeError):
    pass


def _cache_db() -> sqlite3.Connection:
    d = Path(os.environ.get("CPSEDGE_LLM_CACHE", "cache/llm"))
    d.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(d / "llm_cache.sqlite", timeout=120)
    con.execute("CREATE TABLE IF NOT EXISTS llm (key TEXT PRIMARY KEY, model TEXT, seed INTEGER, prompt TEXT, "
                "response TEXT, decision TEXT, latency_ms INTEGER, tokens_in INTEGER, tokens_out INTEGER, "
                "created_utc INTEGER)")
    return con


def cache_key(model: str, seed: int, prompt: str) -> str:
    return hashlib.sha256(json.dumps([model, TEMPERATURE, seed, prompt]).encode("utf-8")).hexdigest()


def parse_decision(text: str) -> Optional[str]:
    try:
        d = json.loads(text)
        v = str(d.get("decision", "")).strip().lower() if isinstance(d, dict) else ""
    except (ValueError, TypeError):
        v = ""
    if not v:                                  # tolerate a bare word
        t = (text or "").strip().lower()
        v = "permit" if t.startswith(("permit", "allow")) else "deny" if t.startswith(("deny", "forbid")) else ""
    return {"permit": "permit", "allow": "permit", "deny": "deny", "forbid": "deny"}.get(v)


def call_ollama(model: str, seed: int, prompt: str, url: Optional[str] = None) -> dict:
    """One chat call; returns {"text", "latency_ms", "tokens_in", "tokens_out"}. Retries connection errors."""
    url = (url or os.environ.get("CPSEDGE_LLM_URL", "http://localhost:11434")).rstrip("/")
    body = json.dumps({"model": model, "stream": False, "format": "json",
                       "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
                       # a cap, not a target: plain models stop after ~10 tokens; reasoning models (gpt-oss) think
                       # first and need room, or the answer is cut off and counted as invalid
                       "options": {"temperature": TEMPERATURE, "seed": seed,
                                   "num_predict": int(os.environ.get("CPSEDGE_LLM_MAX_TOKENS", "2048"))}}
                      ).encode("utf-8")
    timeout = float(os.environ.get("CPSEDGE_LLM_TIMEOUT_S", "600"))
    last: Exception | None = None
    for attempt in range(4):
        t0 = time.time()
        try:
            req = urllib.request.Request(url + "/api/chat", body, {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.loads(r.read().decode("utf-8"))
            return {"text": (d.get("message") or {}).get("content", ""), "latency_ms": int((time.time() - t0) * 1000),
                    "tokens_in": d.get("prompt_eval_count"), "tokens_out": d.get("eval_count")}
        except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
            last = e
            time.sleep(2 * (attempt + 1))
    raise LlmError(f"ollama at {url} not reachable for model {model!r}: {last}")


def ask(model: str, seed: int, prompt: str, caller=None) -> dict:
    """Cached decision for one prompt: {"decision": permit|deny|None, "response": text}."""
    key = cache_key(model, seed, prompt)
    with _LOCK:
        if key in _MEM:
            STATS["mem_hits"] += 1
            return _MEM[key]
    count_prefix = os.environ.get("CPSEDGE_LLM_COUNT_ONLY")
    con = _cache_db()
    try:
        row = con.execute("SELECT decision, response FROM llm WHERE key=?", (key,)).fetchone()
        if count_prefix:
            # E10 count mode: log the key, never call the model, never write the disk cache
            with open(f"{count_prefix}.{os.getpid()}.jsonl", "a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps({"key": key, "model": model, "seed": seed, "cached": row is not None}) + "\n")
        if row is not None:
            out = {"decision": row[0] or None, "response": row[1]}
            STATS["disk_hits"] += 1
        elif count_prefix:
            out = {"decision": None, "response": ""}
        else:
            r = (caller or call_ollama)(model, seed, prompt)
            dec = parse_decision(r["text"])
            STATS["calls"] += 1
            STATS["latency_ms"] += r.get("latency_ms") or 0
            con.execute("INSERT OR IGNORE INTO llm VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (key, model, seed, prompt, r["text"], dec or "", r.get("latency_ms"), r.get("tokens_in"),
                         r.get("tokens_out"), int(time.time())))
            con.commit()
            # Another process may have asked the same prompt at the same time and got a different answer
            # (parallel serving is not deterministic even at temperature 0). The first stored answer wins,
            # for every process: one prompt, one decision.
            won = con.execute("SELECT decision, response FROM llm WHERE key=?", (key,)).fetchone()
            out = {"decision": won[0] or None, "response": won[1]}
    finally:
        con.close()
    with _LOCK:
        _MEM[key] = out
    return out


def cell_start(v, breakpoints: list) -> Any:
    """First minute of the cell that holds v (ints only; anything else unchanged)."""
    if isinstance(v, bool) or not isinstance(v, int) or not breakpoints:
        return v
    from bisect import bisect_right
    return breakpoints[max(bisect_right(breakpoints, v) - 1, 0)]


def build_prompt(policy_text: str, roles, action: str, context: Mapping[str, Any]) -> str:
    request = {"principal": {"roles": sorted(roles)}, "action": action, "resource": "a location record",
               "context": dict(sorted(context.items()))}
    return f"Policy set:\n```cedar\n{policy_text.strip()}\n```\n\nRequest:\n{json.dumps(request, sort_keys=True)}"


class LlmEvaluator:
    caller = None                    # tests replace the model call

    def __init__(self, schema, model: str, seed: int = 0):
        if not model:
            raise ValueError("arm LLM needs a model (arm name LLM|<model>|<seed>)")
        self.schema, self.model, self.seed = schema, model, int(seed)
        self.name = f"llm:{model}:s{seed}"

    def _policy_text(self, pctx, grant) -> str:
        mand = [m.cedar for m in pctx.mandatory]
        parts = ["permit (principal, action, resource);", *mand] if grant else [pctx.access.cedar, *mand]
        if any(p is None for p in parts):
            raise ValueError("arm LLM needs the Cedar text of every policy version")
        return "\n".join(parts)

    def _context(self, sigma: Mapping[str, list], bps: Optional[Mapping[str, list]] = None) -> dict:
        ctx: dict[str, Any] = {}
        for attr in self.schema.attributes:
            if attr == "role" or attr not in sigma:
                continue
            vals = list(sigma[attr])
            if bps and attr in bps:
                if list(bps[attr]) == [0, 1440]:
                    continue                    # no policy compares this minute: it cannot change the answer
                vals = sorted({cell_start(v, bps[attr]) for v in vals})
            ctx[attr] = vals[0] if len(vals) == 1 else vals
        return ctx

    def decide(self, node: Node, sigma: Mapping[str, list], *, pctx, req, grant=None, minute_cells=None,
               **_: Any) -> KeyDecision:
        from cpsedge.pdp.keys import minute_breakpoint_comparisons
        from cpsedge.timecore import cells

        bps: dict[str, list] = {}
        for attr, given in (("minute", minute_cells), ("accessMinute", None)):
            try:
                bps[attr] = given or cells(minute_breakpoint_comparisons(pctx, (), attr))
            except Exception:  # a policy context without IRs (unit tests): keep exact minutes
                pass
        prompt = build_prompt(self._policy_text(pctx, grant), req.consumer.roles, req.action,
                              self._context(sigma, bps))
        out = ask(self.model, self.seed, prompt, caller=self.caller)
        if out["decision"] == "permit":
            return KeyDecision("release", "llm")
        if out["decision"] == "deny":
            return KeyDecision("redact", "llm", reason="llm_deny")
        STATS["invalid"] += 1
        return KeyDecision("redact", "llm", reason="llm_invalid")


__all__ = ["LlmEvaluator", "LlmError", "ask", "build_prompt", "cache_key", "call_ollama", "parse_decision",
           "SYSTEM", "STATS"]