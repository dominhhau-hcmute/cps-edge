"""M19 attacks — adversarial workloads W3a-W3e and exposure metrics (spec 07 §M19.1-M19.2).

The gap-inference attacker A5 (M19.3, RQ4) comes later.
"""
from cpsedge.attacks.build import W3Report, build_w3, write_outage_targets
from cpsedge.attacks.exposure import (
    BOUND_ARMS,
    ExposureRow,
    Theorem4Violation,
    check_theorem4,
    check_veto_subset,
    exposure,
    growth,
)
from cpsedge.attacks.truth import (
    OwnerTruth,
    TruthRecord,
    build_truth,
    load_owner_truth,
    permitted_if_not_protected,
    robust_release,
)
from cpsedge.attacks.w3 import REPEATS, Target, targets, w3a, w3b, w3c, w3d, w3e

__all__ = [
    "build_w3", "write_outage_targets", "W3Report", "ExposureRow", "exposure", "check_theorem4",
    "check_veto_subset", "growth", "Theorem4Violation", "BOUND_ARMS", "OwnerTruth", "TruthRecord", "build_truth",
    "load_owner_truth", "permitted_if_not_protected", "robust_release", "REPEATS", "Target", "targets",
    "w3a", "w3b", "w3c", "w3d", "w3e",
]
