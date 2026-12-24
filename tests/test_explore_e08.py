"""E08 (exploratory): RQ4 on fixed 15-minute targets (block_samples, paired_boot_auc). Spec E08 §7."""
from __future__ import annotations

import inspect
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from cpsedge.attacks import build_truth
from cpsedge.compiler.ir import PolicyIR, Rule
from cpsedge.harness import rq4
from cpsedge.harness.rq4_blocks import KEY, block_samples, blocks_of, paired_boot_auc

UTC = timezone.utc
ZONE = "Asia/Ho_Chi_Minh"
T = lambda h, m: datetime(2026, 11, 3, h, m, tzinfo=UTC)  # noqa: E731
IR = PolicyIR((Rule("p", "permit", {"op": "in_role", "role": "supervisor"}, {"op": "const", "val": True}, action="read"),
               Rule("h", "forbid", {"op": "const", "val": True}, {"op": "bool", "attr": "atHome"}, action="read")))


class FakeSim:
    def hr_calendar(self, owner, d):
        return "work"

    def on_call(self, owner, t):
        return False


@pytest.fixture(scope="module")
def truth():
    rows = []
    for k in range(180):                                     # 01:00 - 04:00 UTC
        t = T(1, 0) + timedelta(minutes=k)
        lab = True if t == T(2, 40) else (None if T(2, 50) <= t < T(3, 0) else False)
        rows.append((t, lab, [False]))
    rows += [(T(5, 0) + timedelta(minutes=k), None, [False]) for k in range(15)]   # unlabelled only
    return build_truth("o", ZONE, rows, FakeSim())


def req(a, b, rid="q-1"):
    return SimpleNamespace(request_id=rid, interval=SimpleNamespace(from_=a, to=b), t_access=b + timedelta(minutes=5),
                           consumer=SimpleNamespace(roles=["supervisor"]))


def run(truth, q, spans, first=None):
    fin = SimpleNamespace(unavailable=spans)
    tr = [{"pending": False, "unavailable": spans if first is None else first}]
    return block_samples("o", "W2", 0, 0.0, q, fin, tr, truth, IR, "atHome", ZONE)


def test_owner_task_default_is_spans():
    assert inspect.signature(rq4.owner_task).parameters["samples"].default == "spans"


def test_aligned_hour_one_span(truth):
    out = run(truth, req(T(2, 0), T(3, 0)), [(T(2, 20), T(2, 30))])
    assert [r["block_start"] for r in out] == [T(2, m).isoformat() for m in (0, 15, 30, 45)]
    assert [round(r["masked_frac"], 6) for r in out] == [0, round(10 / 15, 6), 0, 0]
    assert [r["longest_span_min"] for r in out] == [0, 10, 0, 0]
    assert [r["dist_span_min"] for r in out] == [20, 5, 0, 15]
    assert [r["label"] for r in out] == [0, 0, 1, 0]
    assert [r["n_unlabelled"] for r in out] == [0, 0, 0, 10]
    assert all(r["n_spans"] == 1 and r["block_min"] == 15 for r in out)
    assert all(r["first_masked_frac"] == r["masked_frac"] and r["added_after_first"] == 0 for r in out)


def test_offset_request_five_blocks(truth):
    out = run(truth, req(T(2, 5), T(3, 5)), [])
    assert len(out) == 5
    assert [r["block_min"] for r in out] == [10, 15, 15, 15, 5]
    assert out[0]["block_start"] == T(2, 5).isoformat() and out[-1]["block_start"] == T(3, 0).isoformat()
    assert all(r["masked_frac"] == 0 and r["dist_span_min"] == -1 and r["n_spans"] == 0 for r in out)


def test_fully_masked_block(truth):
    out = run(truth, req(T(2, 0), T(3, 0)), [(T(2, 0), T(2, 15))])
    assert out[0]["masked_frac"] == 1.0 and out[0]["longest_span_min"] == 15


def test_span_clipped_to_request(truth):
    out = run(truth, req(T(2, 0), T(2, 30)), [(T(1, 50), T(2, 10))])
    assert out[0]["masked_frac"] == pytest.approx(10 / 15) and out[0]["longest_span_min"] == 10


def test_unlabelled_only_block_is_skipped(truth):
    assert run(truth, req(T(5, 0), T(5, 15)), []) == []


def test_w2_five_minute_block(truth):
    out = run(truth, req(T(2, 35), T(2, 40)), [(T(2, 35), T(2, 40))])
    assert len(out) == 1 and out[0]["block_min"] == 5 and out[0]["masked_frac"] == 1.0 and out[0]["label"] == 0


def test_first_mask_recorded(truth):
    out = run(truth, req(T(2, 0), T(2, 15)), [], first=[(T(2, 0), T(2, 5))])
    assert out[0]["first_masked_frac"] == pytest.approx(5 / 15)


def test_blocks_of_grid():
    assert blocks_of(T(2, 7), T(2, 52)) == [(T(2, 7), T(2, 15)), (T(2, 15), T(2, 30)), (T(2, 30), T(2, 45)),
                                           (T(2, 45), T(2, 52))]


# ------------------------------------------------------------------------------------------- paired bootstrap
def table(n_owners=6, per=40, seed=0, noise=0.0):
    rng = np.random.default_rng(seed)
    rows = []
    for o in range(n_owners):
        for k in range(per):
            y = int(rng.random() < 0.3)
            rows.append({"owner": f"o{o}", "workload": "W2", "request_id": f"q-{o}-{k}", "block_start": f"b{k}",
                         "label": y, "score": y * 0.6 + rng.random() * 0.8 + noise * rng.random()})
    return pd.DataFrame(rows)


def test_identical_tables_delta_zero():
    a = table()
    d, lo, hi, n = paired_boot_auc(a, a.copy(), 200, 1)
    assert d == 0 and lo == 0 and hi == 0 and n == 200


def test_row_order_does_not_matter():
    a, b = table(seed=1), table(seed=1, noise=0.5)
    r1 = paired_boot_auc(a, b, 200, 3)
    r2 = paired_boot_auc(a.sample(frac=1, random_state=5), b.sample(frac=1, random_state=9), 200, 3)
    assert r1 == pytest.approx(r2)


def test_duplicate_or_missing_keys_raise():
    a = table()
    with pytest.raises(ValueError):
        paired_boot_auc(pd.concat([a, a.iloc[:1]]), pd.concat([a, a.iloc[:1]]), 10, 0)
    with pytest.raises(ValueError):
        paired_boot_auc(a, a.iloc[1:], 10, 0)
    b = a.copy()
    b.loc[0, "label"] = 1 - b.loc[0, "label"]
    with pytest.raises(ValueError):
        paired_boot_auc(a, b, 10, 0)


def test_key_columns():
    assert KEY == ["owner", "workload", "request_id", "block_start"]
