"""M15 pep — the only read path; decision snapshots, cache, gap shaping (spec 06 §M15)."""
from cpsedge.pep.gap import GapShaping, spans_missing
from cpsedge.pep.pep import PEP, CacheEvent, RequestState, run_request
from cpsedge.pep.sink import JsonlSink, MemorySink
from cpsedge.pep.snapshot import DecisionSnapshot, build_snapshot, next_access_boundary

__all__ = ["PEP", "RequestState", "CacheEvent", "run_request", "GapShaping", "spans_missing", "MemorySink",
           "JsonlSink", "DecisionSnapshot", "build_snapshot", "next_access_boundary"]
