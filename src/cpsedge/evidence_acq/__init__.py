"""M14 evidence_acq — machine evidence first, then one Ask ticket to the owner (spec 06 §M14)."""
from cpsedge.evidence_acq.acquire import STRATEGIES, AcqConfig, AcqResult, Acquirer

__all__ = ["Acquirer", "AcqConfig", "AcqResult", "STRATEGIES"]
