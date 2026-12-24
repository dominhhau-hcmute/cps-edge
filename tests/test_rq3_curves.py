"""RQ3 curves: rebuilt sets reproduce M6, and the H3 comparison logic."""
from __future__ import annotations

import numpy as np
import pandas as pd

from cpsedge.harness import rq3_curves as C


def _aci_fixture(seed=0, n_cal=400, n_test=900):
    from cpsedge.predsvc.conformal import nonconformity
    from cpsedge.predsvc.online import online_sets

    rng = np.random.default_rng(seed)
    y_cal = rng.random(n_cal) < 0.6
    p_cal = np.clip(np.where(y_cal, rng.beta(5, 2, n_cal), rng.beta(2, 5, n_cal)), 1e-6, 1 - 1e-6)
    y_test = rng.random(n_test) < 0.6
    p_test = np.clip(np.where(y_test, rng.beta(5, 2, n_test), rng.beta(2, 5, n_test)), 1e-6, 1 - 1e-6)
    t = 1_795_000_000 + np.arange(n_test) * 60
    eps = {"true": 0.01, "false": 0.05}
    ref = online_sets("aci", p_test, t, list(y_test), p_cal, y_cal, np.zeros(n_cal, np.int64), eps,
                      gamma=0.005, label_delay_s=3600).sets
    s = nonconformity(p_cal, y_cal)
    cal = {"cal_scores": {"true": sorted(s[y_cal].tolist()), "false": sorted(s[~y_cal].tolist())},
           "online": {"gamma": 0.005, "label_delay_min": 60}}
    ann = pd.DataFrame({"t_utc": t, "p_hat": p_test, "true_value": ["true" if v else "false" for v in y_test]})
    return ann, cal, ref


def test_aci_rebuild_reproduces_m6_and_moves_with_eps():
    ann, cal, ref = _aci_fixture()
    sets, qj = C.sets_aci(ann, cal, {"true": 0.01, "false": 0.05})
    assert [sorted(s) for s in sets] == [sorted(s) for s in ref] and len(qj) == len(ann)
    loose, _ = C.sets_aci(ann, cal, {"true": 0.05, "false": 0.05})
    tight, _ = C.sets_aci(ann, cal, {"true": 0.005, "false": 0.05})
    single_false = lambda ss: sum(s == ["false"] for s in ss)  # noqa: E731
    assert single_false(loose) >= single_false(sets) >= single_false(tight)


def test_geo_sets():
    cal = {"cal_scores": {"true": list(np.linspace(0, 80, 200)), "false": list(-np.linspace(300, 5000, 100))}}
    sets, _ = C.sets_geo(np.array([10.0, 2000.0, np.nan, 150.0]), cal, {"true": 0.01, "false": 0.05})
    assert sets[0] == ["true"] and sets[1] == ["false"] and sorted(sets[2]) == ["false", "true"]


def _rows():
    r = []
    for o, (fu, fl) in {"a": ([0.80, 0.90, 0.95], [0.001, 0.005, 0.02]),
                        "b": ([0.70, 0.85, 0.92], [0.0, 0.01, 0.03]),
                        "c": ([0.60, 0.70, 0.75], [0.002, 0.004, 0.006])}.items():
        for e, u, x in zip((0.005, 0.01, 0.05), fu, fl):
            r.append({"point": f"curve_aci_e{e:g}", "arm": "FROZEN", "owner": o, "utility": u, "exrp": x,
                      "exrp_unconsented": x})
    base = {"a": (0.93, 0.02), "b": (0.80, 0.005), "c": (0.90, 0.001)}   # a: curve better; b: equal-ish; c: unmatched
    for o, (u, x) in base.items():
        r.append({"point": "THR-TUNED@main", "arm": "THR-TUNED", "owner": o, "utility": u, "exrp": x,
                  "exrp_unconsented": x})
    return pd.DataFrame(r)


def test_compare_matched_leak():
    df, s = C.compare(_rows(), "FROZEN", "_aci_", "THR-TUNED@main", "exrp", 0)
    d = df.set_index("owner")
    assert d.loc["a", "curve_utility_at_leak"] == 0.95 and not d.loc["a", "dominated"]
    assert d.loc["b", "curve_utility_at_leak"] == 0.70 and d.loc["b", "dominated"]
    assert not d.loc["c", "matched"] and d.loc["c", "dominated"]       # no FROZEN point at leak <= 0.001
    assert s["dominated_owners"] == 2 and s["refutes_H3"] is True and s["unmatched"] == 1


def test_sign_flip():
    assert C.sign_flip_p(np.array([0.1] * 12), 5000) < 0.01
    assert C.sign_flip_p(np.array([0.1, -0.1] * 6), 5000) > 0.5
    assert C.sign_flip_p(np.array([])) is None


def test_points_from_config():
    class Cfg:
        arms = ["FROZEN", "THR-TUNED", "GEOFENCE", "GEOFENCE-CP"]

        def method_of(self, a):
            return {"THR-TUNED": "threshold", "GEOFENCE": "geofence_a50", "GEOFENCE-CP": "mondrian_geo"}.get(a, "aci")
    pts = C.curve_points(Cfg(), {"eps_true": [0.005, 0.01], "eps_arms": ["FROZEN", "GEOFENCE-CP"], "tau": [0.5, 0.9],
                                 "tau_arms": ["THR-TUNED"]})
    names = [p.name for p in pts]
    assert names == ["curve_aci_e0.005", "curve_aci_e0.01", "curve_mgeo_e0.005", "curve_mgeo_e0.01",
                     "curve_thr_t0.5", "curve_thr_t0.9", "THR-TUNED@main", "GEOFENCE@main"]
    assert pts[2].source == "mondrian_geo" and pts[4].source == "threshold"
