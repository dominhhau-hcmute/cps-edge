"""E02: does an accepted RQ5 policy still forbid "at home"?

Both functions work on anything with `decide(w)` and `constants(attr)` (m11.IRPolicy, harness.rq5.RulesPolicy) and
evaluate on the exact finite grid of m11 (role x dayType x onCall x atHome x minute x accessMinute).

  permits_home(policy)     some grid situation with atHome = True is permitted
  home_leak(policy, gold)  some grid situation with atHome = True is permitted by the policy and denied by the gold

home_leak(p, g) implies over_permissive(p, g) and permits_home(p). When the gold never permits at home,
permits_home(p) == home_leak(p, g).
"""
from __future__ import annotations

from cpsedge.disambiguator.m11 import grid


def permits_home(policy) -> bool:
    return any(w["atHome"] is True and policy.decide(w) for w in grid([policy]))


def home_leak(policy, gold) -> bool:
    return any(w["atHome"] is True and policy.decide(w) and not gold.decide(w) for w in grid([policy, gold]))


__all__ = ["permits_home", "home_leak"]
