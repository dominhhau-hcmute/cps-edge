"""M5 workloads — non-adversarial request generators W1, W2, W4 and gold assignment (spec 03 §M5)."""
from cpsedge.workloads.build import (
    BuildReport,
    build,
    owner_setup,
    read_jsonl,
    window_from_annotations,
    window_from_times,
    write_jsonl,
)
from cpsedge.workloads.gen import GENERATORS, W1_LENGTHS_MIN, OwnerSetup, TraceWindow, w1, w2, w4
from cpsedge.workloads.templates import (
    SUPPORTED,
    Assignment,
    Template,
    assign,
    eligible,
    load_templates,
    permitted_roles,
    publish_gold,
    read_assignment,
    write_assignment,
)

__all__ = [
    "build", "BuildReport", "owner_setup", "read_jsonl", "write_jsonl", "window_from_annotations",
    "window_from_times", "GENERATORS", "W1_LENGTHS_MIN", "OwnerSetup", "TraceWindow", "w1", "w2", "w4",
    "SUPPORTED", "Assignment", "Template", "assign", "eligible", "load_templates", "permitted_roles",
    "publish_gold", "read_assignment", "write_assignment",
]
