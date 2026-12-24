"""E07 (exploratory): exact sign-flip p and Holm on the H3 support tables (spec E07 §5)."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import numpy as np
import pytest

SPEC = importlib.util.spec_from_file_location("e07", Path(__file__).resolve().parents[1] / "scripts" / "explore"
                                              / "e07_h3_support.py")
e07 = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(e07)


def test_three_ones():
    assert e07.sign_flip_exact([1, 1, 1]) == (0.25, "exact")


def test_plus_minus_one():
    assert e07.sign_flip_exact([1, -1]) == (1.0, "exact")


def test_zeros_do_not_change_p():
    assert e07.sign_flip_exact([1, 1, 1, 0, 0])[0] == pytest.approx(0.25)


def test_all_zero_is_one_and_empty_is_none():
    assert e07.sign_flip_exact([0, 0, 0]) == (1.0, "exact")
    assert e07.sign_flip_exact([]) == (None, "")


def test_close_to_monte_carlo():
    from cpsedge.harness.rq3_curves import sign_flip_p
    rng = np.random.default_rng(1)
    d = rng.normal(0.02, 0.05, size=12)
    assert abs(e07.sign_flip_exact(d)[0] - sign_flip_p(d, n=200_000, seed=3)) < 0.01


def test_monte_carlo_above_20():
    p, m = e07.sign_flip_exact(np.ones(25), mc_n=2000)
    assert m == "monte_carlo" and p == pytest.approx(1 / 2001 * (1 + 0), abs=2e-3)


def test_paper_like_values():
    # four positive equal differences -> 2/16 = 0.125; with one more -> 2/32
    assert e07.sign_flip_exact([0.1] * 4)[0] == pytest.approx(0.125)
    assert e07.sign_flip_exact([0.1] * 5)[0] == pytest.approx(0.0625)


def test_holm():
    from cpsedge.harness.rq2 import holm
    assert holm([0.375, 0.0625]) == [0.375, 0.125]
