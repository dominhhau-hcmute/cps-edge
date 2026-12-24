"""Score model per (owner, attribute), fit on the TRAIN part only (spec 04 §M6.2 step 2, R09).

Default HistGradientBoostingClassifier (native NaN handling); fallback LogisticRegression
with median imputation. Hyper-parameters are fixed in code -- nothing is tuned on the
calibration or test parts. After `fit`, the score function is frozen.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Optional

import numpy as np

ModelKind = Literal["hgb", "logreg", "hgb_select"]

HGB_PARAMS = dict(max_iter=200, learning_rate=0.1, max_leaf_nodes=31, min_samples_leaf=20,
                  l2_regularization=0.0, early_stopping=False)

# Candidate grid for `hgb_select`, fixed before any selection run (PREREG D2).
# Ordered from strongest to weakest regularisation: ties go to the earlier entry.
SELECT_GRID: tuple[dict, ...] = (
    {"name": "hgb_r4", "kind": "hgb", "params": dict(max_iter=50, learning_rate=0.05, max_leaf_nodes=7,
                                                      min_samples_leaf=200, l2_regularization=10.0)},
    {"name": "hgb_r3", "kind": "hgb", "params": dict(max_iter=100, learning_rate=0.05, max_leaf_nodes=15,
                                                      min_samples_leaf=100, l2_regularization=1.0)},
    {"name": "logreg", "kind": "logreg", "params": {}},
    {"name": "hgb_r2", "kind": "hgb", "params": dict(max_iter=200, learning_rate=0.05, max_leaf_nodes=15,
                                                      min_samples_leaf=50, l2_regularization=1.0)},
    {"name": "hgb_r1", "kind": "hgb", "params": dict(HGB_PARAMS)},
)
LOGLOSS_CLIP = 1e-6


def sanitize(X: np.ndarray) -> np.ndarray:
    """+-inf -> NaN (the trees and the imputer treat NaN as missing)."""
    X = np.asarray(X, dtype=np.float32)
    return np.where(np.isfinite(X), X, np.nan)


def informative_columns(X: np.ndarray) -> np.ndarray:
    """Columns with at least two distinct non-NaN values in the TRAIN part.

    All-NaN or constant columns carry no information and make the HGB binner fail.
    The selection is frozen with the model (decided on train only, R09).
    """
    keep = []
    for j in range(X.shape[1]):
        col = X[:, j]
        vals = col[~np.isnan(col)]
        if vals.size and np.unique(vals[: 100000]).size >= 2:
            keep.append(j)
    return np.array(keep, dtype=int)


@dataclass
class ScoreModel:
    kind: str
    version: str
    est: object
    constant: Optional[float] = None   # set when train has one class only
    columns: Optional[np.ndarray] = None   # feature columns used (frozen at fit)
    n_input_columns: int = 0
    selection: Optional[dict] = None       # hgb_select: grid scores and the inner split

    def p_true(self, X: np.ndarray) -> np.ndarray:
        if len(X) == 0:
            return np.empty(0, dtype=float)
        if self.constant is not None:
            return np.full(len(X), self.constant, dtype=float)
        X = sanitize(X)
        if X.shape[1] != self.n_input_columns:
            raise ValueError(f"model was fit on {self.n_input_columns} columns, got {X.shape[1]}")
        proba = self.est.predict_proba(X[:, self.columns])
        classes = list(self.est.classes_)
        return proba[:, classes.index(True)].astype(float)


def fit_model(X: np.ndarray, y: np.ndarray, kind: ModelKind = "hgb", seed: int = 0,
              version: str = "predsvc-0.1.0", params: Optional[dict] = None) -> ScoreModel:
    y = np.asarray(y, dtype=bool)
    X = sanitize(X)
    if len(y) == 0:
        raise ValueError("no labelled training rows")
    if y.all() or (~y).all():
        # one class only: no discrimination possible; constant score, recorded as such
        return ScoreModel("constant", f"{version}/constant", None, constant=float(y.mean()),
                          n_input_columns=X.shape[1])
    cols = informative_columns(X)
    if cols.size == 0:
        return ScoreModel("constant", f"{version}/constant", None, constant=float(y.mean()),
                          columns=cols, n_input_columns=X.shape[1])
    if kind == "hgb":
        from sklearn.ensemble import HistGradientBoostingClassifier
        p = dict(HGB_PARAMS)
        p.update(params or {})
        p["early_stopping"] = False
        est = HistGradientBoostingClassifier(random_state=seed, **p)
    elif kind == "logreg":
        from sklearn.impute import SimpleImputer
        from sklearn.linear_model import LogisticRegression
        from sklearn.pipeline import make_pipeline
        from sklearn.preprocessing import StandardScaler
        est = make_pipeline(SimpleImputer(strategy="median", keep_empty_features=True), StandardScaler(),
                            LogisticRegression(max_iter=2000, random_state=seed))
    else:
        raise ValueError(f"unknown model kind {kind!r}")
    est.fit(X[:, cols], y)
    return ScoreModel(kind, f"{version}/{kind}", est, columns=cols, n_input_columns=X.shape[1])


def log_loss(p_true: np.ndarray, y: np.ndarray) -> float:
    p = np.clip(np.asarray(p_true, dtype=float), LOGLOSS_CLIP, 1 - LOGLOSS_CLIP)
    y = np.asarray(y, dtype=bool)
    return float(-np.mean(np.where(y, np.log(p), np.log(1 - p))))


def inner_split(t_utc: np.ndarray, date_local: np.ndarray, buffer_min: int = 30) -> tuple[np.ndarray, np.ndarray, str]:
    """Inside the TRAIN part: the last train day validates, the earlier days fit.

    With a single train day, the last 25 % of its time validates. The first `buffer_min`
    minutes after the cut belong to neither side. Returns (fit_mask, val_mask, description).
    """
    t = np.asarray(t_utc, dtype=np.int64)
    d = np.asarray(date_local).astype(str)
    days = sorted(set(d.tolist()))
    if len(days) >= 2:
        cut = int(t[d == days[-1]].min())
        how = f"last train day {days[-1]}"
    else:
        cut = int(np.quantile(t, 0.75, method="lower"))
        how = "last 25% of the only train day"
    fit = t < cut
    val = t >= cut + buffer_min * 60
    return fit, val, how


def select_and_fit(X: np.ndarray, y: np.ndarray, t_utc: np.ndarray, date_local: np.ndarray,
                   seed: int = 0, version: str = "predsvc-0.1.0", buffer_min: int = 30,
                   grid: tuple[dict, ...] = SELECT_GRID) -> ScoreModel:
    """`hgb_select`: pick the grid entry with the lowest log-loss on the inner validation day,
    then refit it on the whole train part. Uses train rows only (R09)."""
    y = np.asarray(y, dtype=bool)
    fit_m, val_m, how = inner_split(t_utc, date_local, buffer_min)
    scores = []
    usable = fit_m.sum() > 0 and val_m.sum() > 0 and y[fit_m].any() and (~y[fit_m]).any()
    if usable:
        for g in grid:
            m = fit_model(X[fit_m], y[fit_m], g["kind"], seed, version, g["params"])
            scores.append({"name": g["name"], "logloss": round(log_loss(m.p_true(X[val_m]), y[val_m]), 6)})
        best = min(range(len(grid)), key=lambda i: (scores[i]["logloss"], i))
    else:
        best = 0  # cannot validate: take the most regularised entry, recorded as such
    chosen = grid[best]
    model = fit_model(X, y, chosen["kind"], seed, version, chosen["params"])
    model.version = f"{version}/select-{chosen['name']}" if model.kind != "constant" else model.version
    model.selection = {
        "chosen": chosen["name"], "inner_split": how, "validated": bool(usable),
        "n_fit": int(fit_m.sum()), "n_val": int(val_m.sum()),
        "val_positive_rate": round(float(y[val_m].mean()), 6) if val_m.any() else None,
        "grid": scores,
    }
    return model
