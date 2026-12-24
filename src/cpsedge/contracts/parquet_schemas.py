"""pyarrow schemas of the Parquet tables (spec 02 §2.2).

Imported lazily (not from cpsedge.contracts) so B0 does not need pyarrow.
Times are int64 epoch seconds UTC; `null` labels mean "no label", never imputed.
"""
from __future__ import annotations

import pyarrow as pa

LABELS_EXTRASENSORY = ("atHome", "atWork", "inCar", "inMeeting")
LABELS_STUDENTLIFE = ("in_class", "on_campus")


def truth_schema(labels: tuple[str, ...] = LABELS_EXTRASENSORY) -> pa.Schema:
    """data/truth/<ds>/<user>.parquet"""
    return pa.schema(
        [
            pa.field("t_utc", pa.int64(), nullable=False),
            pa.field("date_local", pa.string(), nullable=False),
            pa.field("weekday", pa.int8(), nullable=False),
            pa.field("minute_local", pa.int16(), nullable=False),
            *[pa.field(f"label_{name}", pa.bool_(), nullable=True) for name in labels],
            pa.field("label_source", pa.string(), nullable=False),  # self_report | derived
        ]
    )


def features_schema(n_features: int, n_mask_groups: int) -> pa.Schema:
    """data/features/<ds>/<user>.parquet"""
    return pa.schema(
        [pa.field("t_utc", pa.int64(), nullable=False)]
        + [pa.field(f"f_{i}", pa.float32(), nullable=True) for i in range(n_features)]
        + [pa.field(f"mask_{j}", pa.bool_(), nullable=False) for j in range(n_mask_groups)]
    )


HR_CALENDAR = pa.schema(
    [
        pa.field("owner", pa.string(), nullable=False),
        pa.field("date_local", pa.string(), nullable=False),
        pa.field("dayType", pa.string(), nullable=False),
    ]
)

ROSTER = pa.schema(
    [
        pa.field("owner", pa.string(), nullable=False),
        pa.field("from_utc", pa.int64(), nullable=False),
        pa.field("to_utc", pa.int64(), nullable=False),
    ]
)

OUTAGES = pa.schema(
    [
        pa.field("provider", pa.string(), nullable=False),
        pa.field("mode", pa.string(), nullable=False),  # none | mcar | burst | adversarial
        pa.field("from_utc", pa.int64(), nullable=False),
        pa.field("to_utc", pa.int64(), nullable=False),
    ]
)

CONSUMERS = pa.schema(
    [
        pa.field("consumer", pa.string(), nullable=False),
        pa.field("roles", pa.list_(pa.string()), nullable=False),
        pa.field("owner", pa.string(), nullable=False),
    ]
)

ANNOTATIONS = pa.schema(
    [
        pa.field("record_id", pa.string(), nullable=False),
        pa.field("t_utc", pa.int64(), nullable=False),
        pa.field("attr", pa.string(), nullable=False),
        pa.field("set", pa.list_(pa.string()), nullable=False),
        pa.field("method", pa.string(), nullable=False),
        pa.field("eps_json", pa.string(), nullable=False),
        pa.field("qhat_json", pa.string(), nullable=False),
        pa.field("model_version", pa.string(), nullable=False),
        pa.field("p_hat", pa.float32(), nullable=True),
        pa.field("true_value", pa.string(), nullable=True),  # analysis only; the PDP never reads it
    ]
)

FIXED_SCHEMAS = {
    "hr_calendar": HR_CALENDAR,
    "roster": ROSTER,
    "outages": OUTAGES,
    "consumers": CONSUMERS,
    "annotations": ANNOTATIONS,
}


def check_table(table: pa.Table, schema: pa.Schema) -> None:
    """Raise ValueError if column names, order or types differ from the schema."""
    got = [(f.name, f.type) for f in table.schema]
    want = [(f.name, f.type) for f in schema]
    if got != want:
        raise ValueError(f"table schema mismatch:\n  got  {got}\n  want {want}")
    for f in schema:
        if not f.nullable and table.column(f.name).null_count:
            raise ValueError(f"column {f.name!r} must not contain nulls")
