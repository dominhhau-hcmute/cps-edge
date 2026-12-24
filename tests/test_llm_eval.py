"""Arm LLM: prompt, parsing, two-level cache, and an RQ1 run with a fake model (no Ollama needed)."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
import running_example as ex

from cpsedge.pdp.evaluators import llm_eval
from cpsedge.pdp.evaluators.llm_eval import (
    LlmEvaluator,
    ask,
    build_prompt,
    parse_decision,
)
from cpsedge.pdp.types import arm_config


@pytest.fixture(autouse=True)
def fresh_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("CPSEDGE_LLM_CACHE", str(tmp_path / "llm"))
    llm_eval._MEM.clear()
    yield
    llm_eval._MEM.clear()
    LlmEvaluator.caller = None


def fake_model(calls):
    """Permits unless atHome may be true (a careful model)."""
    def call(model, seed, prompt):
        calls.append(prompt)
        req = json.loads(prompt.split("Request:\n", 1)[1])
        home = req["context"].get("atHome")
        maybe_home = home is True or (isinstance(home, list) and True in home)
        return {"text": json.dumps({"decision": "deny" if maybe_home else "permit"}), "latency_ms": 5,
                "tokens_in": 100, "tokens_out": 5}
    return call


def test_arm_names():
    a = arm_config("LLM|qwen2.5:32b|2")
    assert a.evaluator == "llm" and a.llm_model == "qwen2.5:32b" and a.llm_seed == 2
    assert arm_config("FROZEN").evaluator == "exact"
    with pytest.raises(KeyError):
        arm_config("NOPE")


def test_parse():
    assert parse_decision('{"decision": "permit"}') == "permit"
    assert parse_decision('{"decision": "Deny"}') == "deny"
    assert parse_decision("allow") == "permit"
    assert parse_decision('{"answer": 1}') is None and parse_decision("") is None


def test_prompt_lists_uncertain_values_and_cache_replays(tmp_path):
    p = build_prompt("permit (principal, action, resource);", ["supervisor"], "read",
                     {"atHome": [True, False], "dayType": "work"})
    assert '"atHome": [true, false]' in p and "```cedar" in p
    calls = []
    a = ask("m", 0, p, caller=fake_model(calls))
    b = ask("m", 0, p, caller=fake_model(calls))
    assert a == b and len(calls) == 1                       # memory hit
    llm_eval._MEM.clear()
    c = ask("m", 0, p, caller=fake_model(calls))
    assert c == a and len(calls) == 1                       # disk hit, no second model call
    ask("m", 1, p, caller=fake_model(calls))
    assert len(calls) == 2                                  # another seed is another key


def test_evaluator_decisions():
    calls = []
    LlmEvaluator.caller = staticmethod(fake_model(calls))
    ev = LlmEvaluator(ex.SCHEMA, "m", 0)
    pctx = SimpleNamespace(access=SimpleNamespace(cedar=ex.PHI1_CEDAR), mandatory=[])
    req = SimpleNamespace(consumer=SimpleNamespace(roles=["supervisor"]), action="read")
    assert ev.decide(None, {"atHome": [False], "role": ["supervisor"]}, pctx=pctx, req=req).outcome == "release"
    kd = ev.decide(None, {"atHome": [True, False], "role": ["supervisor"]}, pctx=pctx, req=req)
    assert kd.outcome == "redact" and kd.reason == "llm_deny"
    LlmEvaluator.caller = staticmethod(lambda m, s, p: {"text": "no idea"})
    llm_eval._MEM.clear()
    kd = ev.decide(None, {"atHome": [False], "role": ["supervisor"]}, pctx=pctx, req=req)
    assert kd.outcome == "release"                          # same prompt as before: answered from the disk cache
    kd = ev.decide(None, {"atHome": [False], "dayType": ["off"], "role": ["supervisor"]}, pctx=pctx, req=req)
    assert kd.outcome == "redact" and kd.reason == "llm_invalid"   # new prompt, unreadable answer -> redact
    assert llm_eval.STATS["invalid"] >= 1


def test_minutes_in_one_cell_share_a_prompt():
    calls = []
    LlmEvaluator.caller = staticmethod(fake_model(calls))
    ev = LlmEvaluator(ex.SCHEMA, "m", 0)
    pctx = SimpleNamespace(access=SimpleNamespace(cedar=ex.PHI1_CEDAR), mandatory=[])
    req = SimpleNamespace(consumer=SimpleNamespace(roles=["supervisor"]), action="read")
    bp = [0, 480, 1021, 1440]
    for m in (600, 601, 900, 1020):                        # all in [480, 1021)
        ev.decide(None, {"atHome": [False], "minute": [m]}, pctx=pctx, req=req, minute_cells=bp)
    assert len(calls) == 1 and '"minute": 480' in calls[0]
    ev.decide(None, {"atHome": [False], "minute": [1100]}, pctx=pctx, req=req, minute_cells=bp)
    assert len(calls) == 2 and '"minute": 1021' in calls[1]


def test_unused_minute_attribute_is_left_out():
    calls = []
    LlmEvaluator.caller = staticmethod(fake_model(calls))
    ev = LlmEvaluator(ex.SCHEMA, "m", 0)
    ctx = ev._context({"atHome": [False], "minute": [700]}, {"minute": [0, 1440]})
    assert "minute" not in ctx and ctx["atHome"] is False


def test_first_stored_answer_wins_across_processes():
    """Two processes miss the cache together; the model answers them differently; both must use one answer."""
    p = build_prompt("permit (principal, action, resource);", ["supervisor"], "read", {"atHome": [True, False]})
    key = llm_eval.cache_key("m", 0, p)

    def racing(model, seed, prompt):
        con = llm_eval._cache_db()                     # the other process stores "deny" first
        con.execute("INSERT OR IGNORE INTO llm VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (key, model, seed, prompt, '{"decision": "deny"}', "deny", 1, 1, 1, 0))
        con.commit()
        con.close()
        return {"text": '{"decision": "permit"}'}      # this process got "permit"

    assert ask("m", 0, p, caller=racing)["decision"] == "deny"