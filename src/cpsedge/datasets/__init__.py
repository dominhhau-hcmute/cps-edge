"""M3 datasets — ExtraSensory (and later StudentLife) adapters (spec 03 §M3)."""
from cpsedge.datasets.anchor import AnchorPlan, anchor_days, compact_offsets, local_to_utc
from cpsedge.datasets.extrasensory import load_extrasensory, prepare_user
from cpsedge.datasets.split import SplitResult, temporal_split


def load_studentlife(root, user, target_zone):
    """StudentLife: system and scale tests only (derived labels). Comes after the pilot."""
    raise NotImplementedError("StudentLife adapter is scheduled after the pilot (spec 08 §M18.6)")


__all__ = ["AnchorPlan", "anchor_days", "compact_offsets", "local_to_utc", "load_extrasensory", "prepare_user",
           "temporal_split", "SplitResult", "load_studentlife"]
