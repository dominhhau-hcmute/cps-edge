"""RQ4: gap samples, attacker metrics and the H4 rule."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

import numpy as np
import pandas as pd

from cpsedge.harness import rq4

UTC = timezone.utc
T0 = datetime(2026, 11, 2, 1, 0, tzinfo=UTC)          # 08:00 +07, Monday


def test_auc_and_fpr():
    y = np.array([0, 0, 1, 1])
    assert rq4.auc(y, np.array([0.1, 0.2, 0.8, 0.9])) == 1.0
    assert rq4.auc(y, np.array([0.5] * 4)) == 0.5
    assert rq4.auc(np.array([1, 1]), np.array([0.1, 0.2])) is None
    y = np.array([0] * 100 + [1] * 10)
    s = np.concatenate([np.linspace(0, 0.5, 100), np.linspace(0.6, 1, 10)])
    prec, rec = rq4.at_fpr(y, s, 0.05)
    assert rec == 1.0 and abs(prec - 10 / 15) < 1e-9          # 5 negatives (FPR 0.05) are let in


def test_configs_skip_rho_without_blocks():
    cfg = NS(g_min=[0, 15], rho=[0, 0.1])
    assert rq4.Rq4Config.configs(cfg) == [(0, 0), (15, 0), (15, 0.1)]


class _Truth:
    def __init__(self, home_minutes):
        self.recs = [NS(record_id=f"r{i}", t_utc=T0 + timedelta(minutes=i), label=(i in home_minutes))
                     for i in range(240)]

    def in_interval(self, a, b):
        return [r for r in self.recs if a <= r.t_utc < b]


def test_span_samples(monkeypatch):
    import cpsedge.attacks.truth as tr

    # permitted hours: the first 3 hours of the interval only
    monkeypatch.setattr(tr, "gold_permits", lambda ir, r, role, am, prot, v: r.t_utc < T0 + timedelta(hours=3))
    req = NS(request_id="q-1", interval=NS(from_=T0, to=T0 + timedelta(hours=4)), t_access=T0 + timedelta(hours=4),
             consumer=NS(roles=["supervisor"]))
    spans = [(T0 + timedelta(minutes=30), T0 + timedelta(minutes=60)),       # holds home minutes
             (T0 + timedelta(minutes=100), T0 + timedelta(minutes=110)),     # no home minute
             (T0 + timedelta(minutes=200), T0 + timedelta(minutes=230))]     # outside permitted hours: dropped
    final = NS(unavailable=spans)
    trans = [{"pending": True, "unavailable": [[spans[0][0].isoformat(), spans[0][1].isoformat()]], "added": 0},
             {"pending": False, "unavailable": [], "added": 3}]
    out = rq4.span_samples("o", "W2", 15, 0.0, req, final, trans, _Truth(set(range(40, 50))), None, "atHome",
                           "Asia/Ho_Chi_Minh")
    assert [s["label"] for s in out] == [1, 0]
    a, b = out
    assert a["start_min"] == 8 * 60 + 30 and a["length_min"] == 30 and a["weekday"] == 1
    assert a["prev_len"] == -1 and a["next_dist"] == 40 and b["prev_dist"] == 40
    assert a["first_overlap"] == 1.0 and b["first_overlap"] == 0.0 and a["added_after_first"] == 3
    assert a["n_spans"] == 3 and a["first_pending"] == 1


def _samples(rng, owners=10, n=60, signal=1.0):
    rows = []
    for o in range(owners):
        for _ in range(n):
            y = int(rng.random() < 0.3)
            rows.append({"owner": f"o{o}", "label": y, **{f: rng.normal(0, 1) for f in rq4.TRANSCRIPT_FEATS}})
            rows[-1]["length_min"] += signal * y * 2
    return pd.DataFrame(rows)


def test_oof_and_bootstrap():
    rng = np.random.default_rng(0)
    df = _samples(rng)
    s = rq4.oof_scores(df, rq4.FINAL_FEATS, 5, 0)
    a = rq4.auc(df["label"].to_numpy(), s)
    lo, hi = rq4.boot_auc(df, s, 200, 0)
    assert a > 0.8 and lo < a < hi
    flat = _samples(rng, signal=0.0)
    s0 = rq4.oof_scores(flat, rq4.FINAL_FEATS, 5, 0)
    assert abs(rq4.auc(flat["label"].to_numpy(), s0) - 0.5) < 0.1


def test_h4_rule():
    base = {"workload": "all", "attacker": "transcript", "g": 0, "rho": 0.0, "auc": 0.80, "auc_lo": 0.75,
            "auc_hi": 0.85, "retloss": 0.0}
    t = pd.DataFrame([base, {**base, "g": 30, "auc": 0.62, "auc_lo": 0.55, "auc_hi": 0.70, "retloss": 0.08},
                      {**base, "g": 15, "auc": 0.79, "auc_lo": 0.72, "auc_hi": 0.86, "retloss": 0.03}])
    v = rq4.h4(t)
    assert v["refuted"] is False and v["by_attacker"]["transcript"]["above_chance_unshaped"]
    assert [c["g"] for c in v["by_attacker"]["transcript"]["configs_reducing"]] == [30]
    t2 = t[t["g"] != 30]
    assert rq4.h4(t2)["refuted"] is True
