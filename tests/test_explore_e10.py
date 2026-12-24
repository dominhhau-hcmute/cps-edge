"""E10 (exploratory): count mode of llm_eval.ask (CPSEDGE_LLM_COUNT_ONLY)."""
from __future__ import annotations

import json
import os
import sqlite3

import pytest

from cpsedge.pdp.evaluators import llm_eval
from cpsedge.pdp.evaluators.llm_eval import ask, cache_key


@pytest.fixture(autouse=True)
def fresh_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("CPSEDGE_LLM_CACHE", str(tmp_path / "llm"))
    monkeypatch.delenv("CPSEDGE_LLM_COUNT_ONLY", raising=False)
    llm_eval._MEM.clear()
    yield
    llm_eval._MEM.clear()


def caller_log(calls):
    def call(model, seed, prompt):
        calls.append(prompt)
        return {"text": '{"decision": "permit"}', "latency_ms": 5, "tokens_in": 10, "tokens_out": 3}
    return call


def rows(tmp_path):
    con = sqlite3.connect(tmp_path / "llm" / "llm_cache.sqlite")
    try:
        return con.execute("SELECT key, decision FROM llm").fetchall()
    finally:
        con.close()


def lines(prefix):
    d = os.path.dirname(prefix)
    out = []
    for f in sorted(os.listdir(d)):
        if f.startswith(os.path.basename(prefix) + ".") and f.endswith(".jsonl"):
            with open(os.path.join(d, f), encoding="utf-8") as h:
                out += [json.loads(x) for x in h]
    return out


def test_unset_behaves_as_before(tmp_path):
    calls = []
    assert ask("m", 0, "p1", caller=caller_log(calls))["decision"] == "permit"
    assert calls == ["p1"] and len(rows(tmp_path)) == 1


def test_uncached_prompt_logged_not_called_not_written(tmp_path, monkeypatch):
    prefix = str(tmp_path / "keys")
    monkeypatch.setenv("CPSEDGE_LLM_COUNT_ONLY", prefix)
    calls = []
    out = ask("m", 1, "new prompt", caller=caller_log(calls))
    assert out == {"decision": None, "response": ""}
    assert calls == []
    assert rows(tmp_path) == []
    assert lines(prefix) == [{"key": cache_key("m", 1, "new prompt"), "model": "m", "seed": 1, "cached": False}]
    assert os.path.exists(f"{prefix}.{os.getpid()}.jsonl")


def test_cached_prompt_logged_and_answered(tmp_path, monkeypatch):
    calls = []
    ask("m", 0, "old", caller=caller_log(calls))                   # stored normally
    llm_eval._MEM.clear()
    prefix = str(tmp_path / "keys")
    monkeypatch.setenv("CPSEDGE_LLM_COUNT_ONLY", prefix)
    out = ask("m", 0, "old", caller=caller_log(calls))
    assert out["decision"] == "permit" and calls == ["old"]          # no new call
    assert lines(prefix) == [{"key": cache_key("m", 0, "old"), "model": "m", "seed": 0, "cached": True}]
    assert len(rows(tmp_path)) == 1


def test_count_then_real_run_in_a_fresh_process_calls_the_model(tmp_path, monkeypatch):
    prefix = str(tmp_path / "keys")
    monkeypatch.setenv("CPSEDGE_LLM_COUNT_ONLY", prefix)
    ask("m", 2, "q", caller=caller_log([]))
    monkeypatch.delenv("CPSEDGE_LLM_COUNT_ONLY")
    llm_eval._MEM.clear()                                           # a new process has an empty _MEM
    calls = []
    assert ask("m", 2, "q", caller=caller_log(calls))["decision"] == "permit"
    assert calls == ["q"] and len(rows(tmp_path)) == 1


def test_mem_hit_is_not_logged_twice(tmp_path, monkeypatch):
    prefix = str(tmp_path / "keys")
    monkeypatch.setenv("CPSEDGE_LLM_COUNT_ONLY", prefix)
    ask("m", 0, "x", caller=caller_log([]))
    ask("m", 0, "x", caller=caller_log([]))
    assert len(lines(prefix)) == 1
