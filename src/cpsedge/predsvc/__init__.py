"""M6 predsvc — on-device predicate service: conformal prediction sets (spec 04 §M6).

Step 1 (this version): temporal split, HGB score model, Mondrian / marginal / arg-max
calibration, frozen C2 annotations of the test part, coverage report.
Next: threshold (THR-TUNED), aci / rolling (forward only), geofence (M6.9),
RefreshEvidence (M6.6), calibration monitor (M6.10), ONNX export (RQ6).
"""
from cpsedge.predsvc.conformal import (
    CLASSES,
    Calibration,
    calibrate,
    conformal_rank,
    nonconformity,
    predict_set,
    predict_sets,
    quantile_threshold,
)
from cpsedge.predsvc.model import SELECT_GRID, ScoreModel, fit_model, inner_split, log_loss, select_and_fit
from cpsedge.predsvc.service import OwnerResult, binomial_ci, run_owner

__all__ = [
    "CLASSES", "Calibration", "calibrate", "conformal_rank", "nonconformity", "predict_set", "predict_sets",
    "quantile_threshold", "ScoreModel", "fit_model", "SELECT_GRID", "inner_split", "log_loss", "select_and_fit", "OwnerResult", "run_owner", "binomial_ci",
]
