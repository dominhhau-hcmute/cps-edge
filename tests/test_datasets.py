"""Tests for M3 datasets (spec 03 §M3, 09 §9.2 row M3) on synthetic ExtraSensory-shaped files.

Done-when: anchoring keeps weekday and local minute for 100% of rows; labels are
never imputed; duplicate timestamps keep the first row and are logged; re-running
gives identical output.
"""
from __future__ import annotations

import hashlib
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from cpsedge.datasets import anchor_days, compact_offsets, local_to_utc, temporal_split
from cpsedge.datasets.extrasensory import prepare_user
from cpsedge.timecore import to_local

LA = ZoneInfo("America/Los_Angeles")
UTC = timezone.utc
USER = "0A986513-7828-4D53-AA1F-E02D6DF9561B"
LABELS = {"atHome": "label:LOC_home", "atWork": "label:LOC_main_workplace",
          "inCar": "label:IN_A_CAR", "inMeeting": "label:IN_A_MEETING"}


def la_ts(day: str, hhmm: str) -> int:
    d = datetime.fromisoformat(f"{day}T{hhmm}:00").replace(tzinfo=LA)
    return int(d.astimezone(UTC).timestamp())


def make_es(root: Path, user: str, ts: list[int], home=None, seed=0) -> Path:
    rng = np.random.default_rng(seed)
    n = len(ts)
    df = pd.DataFrame({"timestamp": ts})
    df["raw_acc:magnitude_stats:mean"] = rng.random(n)
    df["raw_acc:magnitude_stats:std"] = rng.random(n)
    df["location:num_valid_updates"] = rng.random(n)
    df.loc[::3, "location:num_valid_updates"] = np.nan          # group 'location' missing on every third row
    df["label:LOC_home"] = home if home is not None else rng.choice([1.0, 0.0, np.nan], n)
    df["label:LOC_main_workplace"] = 0.0
    df["label:IN_A_CAR"] = np.nan
    df["label:IN_A_MEETING"] = 0.0
    df["label_source"] = 2
    root.mkdir(parents=True, exist_ok=True)
    p = root / f"{user}.features_labels.csv.gz"
    df.to_csv(p, index=False)
    return p


def minutes(day: str, start: str, n: int, step: int = 1) -> list[int]:
    t0 = la_ts(day, start)
    return [t0 + 60 * step * i for i in range(n)]


# --------------------------------------------------------------------------
# Anchoring
# --------------------------------------------------------------------------
def test_anchor_keeps_weekday_and_lands_in_november():
    days = [date(2015, 8, 19) + timedelta(i) for i in range(7)]      # Wednesday .. Tuesday
    plan = anchor_days(days, 2026)
    assert plan.covered is None and plan.compacted_gaps == 0
    for d in days:
        assert plan.mapping[d].weekday() == d.weekday()
        assert (plan.mapping[d] - d).days % 7 == 0
    assert date(2026, 11, 1) <= plan.first_anchor < date(2026, 11, 8)


def test_anchor_compacts_long_gaps_keeping_weekday_and_order():
    """Real case: ~8 data days spread over ~4 months must still fit in 2026."""
    days = [date(2015, 11, 9), date(2015, 11, 10), date(2015, 12, 20), date(2016, 1, 25),
            date(2016, 2, 14), date(2016, 3, 8), date(2016, 3, 9), date(2016, 3, 10)]
    plan = anchor_days(days, 2026)
    mapped = [plan.mapping[d] for d in days]
    assert all(m.year == 2026 for m in mapped)
    assert mapped == sorted(mapped) and len(set(mapped)) == len(mapped)
    assert all(m.weekday() == d.weekday() for d, m in zip(days, mapped))
    assert plan.compacted_gaps == 4
    assert (mapped[1] - mapped[0]).days == 1 and (mapped[-1] - mapped[-2]).days == 1   # short gaps kept


def test_compact_offsets_rules():
    d0 = date(2015, 9, 7)
    offs, n = compact_offsets([d0, d0 + timedelta(3), d0 + timedelta(10), d0 + timedelta(31), d0 + timedelta(52)])
    assert offs == [0, 3, 10, 17, 24] and n == 2    # 7-day gap kept; 21-day gaps (same weekday) -> 7


def test_anchor_maps_a_data_day_onto_the_dst_day():
    days = {date(2015, 9, 7), date(2015, 9, 13), date(2015, 9, 16)}      # Monday, Sunday, Wednesday
    plan = anchor_days(days, 2026, cover=date(2026, 3, 29))
    assert plan.covered and plan.mapping[date(2015, 9, 13)] == date(2026, 3, 29)


def test_anchor_without_matching_weekday_centres_on_cover():
    days = {date(2015, 9, 7), date(2015, 9, 8)}                           # Monday, Tuesday only
    plan = anchor_days(days, 2026, cover=date(2026, 10, 25))
    assert plan.covered is False
    assert all(m.weekday() == d.weekday() and m.year == 2026 for d, m in plan.mapping.items())


def test_anchor_late_trace_moves_back_to_fit_the_year():
    days = [date(2015, 8, 3) + timedelta(i) for i in range(0, 70, 5)]
    plan = anchor_days(days, 2026)
    assert max(plan.mapping.values()) <= date(2026, 12, 31)


def test_local_to_utc_dst_gap_and_fold():
    assert local_to_utc(date(2026, 3, 29), 150, "Europe/Rome") is None      # 02:30 does not exist
    a = local_to_utc(date(2026, 10, 25), 150, "Europe/Rome", fold=0)
    b = local_to_utc(date(2026, 10, 25), 150, "Europe/Rome", fold=1)
    assert (b - a) == timedelta(hours=1)
    assert local_to_utc(date(2026, 11, 3), 630, "Asia/Ho_Chi_Minh").isoformat() == "2026-11-03T03:30:00+00:00"


# --------------------------------------------------------------------------
# prepare_user
# --------------------------------------------------------------------------
def test_weekday_and_minute_kept_for_every_row(tmp_path):
    ts = minutes("2015-08-19", "08:00", 400, step=7) + minutes("2015-08-23", "23:30", 90)
    make_es(tmp_path, USER, ts)
    truth, feats, _, rep, _ = prepare_user(tmp_path, USER, "Asia/Ho_Chi_Minh", labels=LABELS)
    assert len(truth) == len(ts) and rep.dropped_duplicate == 0
    src = sorted(ts)
    for s, (_, row) in zip(src, truth.iterrows()):
        la = datetime.fromtimestamp(s, UTC).astimezone(LA)
        assert row.weekday == la.isoweekday()
        assert row.minute_local == la.hour * 60 + la.minute
        v = to_local(datetime.fromtimestamp(int(row.t_utc), UTC), "Asia/Ho_Chi_Minh")
        assert (v.date.isoformat(), v.minute, v.weekday) == (row.date_local, row.minute_local, row.weekday)
    assert truth["t_utc"].is_monotonic_increasing
    assert truth["date_local"].str.startswith("2026-11").all()


def test_labels_never_imputed(tmp_path):
    home = [1.0, 0.0, np.nan, np.nan, 1.0]
    make_es(tmp_path, USER, minutes("2015-08-19", "10:00", 5), home=home)
    p = tmp_path / f"{USER}.features_labels.csv.gz"
    df = pd.read_csv(p)
    df["label:LOC_main_workplace"] = 1.0                    # every row has some positive label
    df.to_csv(p, index=False)
    truth, _, _, _, _ = prepare_user(tmp_path, USER, "Asia/Ho_Chi_Minh", labels=LABELS)
    assert truth["label_atHome"].tolist()[:2] == [True, False]
    assert truth["label_atHome"].isna().tolist() == [False, False, True, True, False]
    assert truth["label_inCar"].isna().all()
    assert (truth["label_source"] == "self_report").all()


def test_rows_without_any_positive_label_become_null(tmp_path):
    """ExtraSensory encodes an unlabelled minute as all-zero labels: no information -> null."""
    make_es(tmp_path, USER, minutes("2015-08-19", "10:00", 3), home=[1.0, 0.0, 0.0])
    p = tmp_path / f"{USER}.features_labels.csv.gz"
    df = pd.read_csv(p)
    df.loc[1, "label:LOC_main_workplace"] = 1.0           # row 1: at work, not home -> real negative
    df.to_csv(p, index=False)                              # row 2: every label 0 -> unlabelled
    truth, _, _, rep, _ = prepare_user(tmp_path, USER, "Asia/Ho_Chi_Minh", labels=LABELS)
    assert truth["label_atHome"].tolist()[:2] == [True, False]
    assert pd.isna(truth["label_atHome"].iloc[2]) and pd.isna(truth["label_atWork"].iloc[2])
    assert rep.rows_without_any_label == 1


def test_strict_location_negative(tmp_path):
    """home=0 with another location label stays False; home=0 with only a posture label -> null when strict."""
    make_es(tmp_path, USER, minutes("2015-08-19", "10:00", 3), home=[1.0, 0.0, 0.0])
    p = tmp_path / f"{USER}.features_labels.csv.gz"
    df = pd.read_csv(p)
    df["label:SITTING"] = [0.0, 0.0, 1.0]
    df.loc[1, "label:LOC_main_workplace"] = 1.0
    df = df[[c for c in df.columns if c != "label_source"] + ["label_source"]]
    df.to_csv(p, index=False)
    lenient, _, _, rep, _ = prepare_user(tmp_path, USER, "Asia/Ho_Chi_Minh", labels=LABELS)
    strict, _, _, _, _ = prepare_user(tmp_path, USER, "Asia/Ho_Chi_Minh", labels=LABELS, strict_location_negative=True)
    assert lenient["label_atHome"].tolist() == [True, False, False]
    assert strict["label_atHome"].tolist()[:2] == [True, False] and pd.isna(strict["label_atHome"].iloc[2])
    assert rep.negatives_without_location == 1


def test_duplicate_timestamp_keeps_first_and_logs(tmp_path):
    ts = minutes("2015-08-19", "10:00", 4)
    make_es(tmp_path, USER, ts + [ts[1]], home=[1.0, 0.0, 1.0, 0.0, 1.0])
    p = tmp_path / f"{USER}.features_labels.csv.gz"
    df = pd.read_csv(p)
    df["label:LOC_main_workplace"] = 1 - df["label:LOC_home"]
    df.to_csv(p, index=False)
    truth, _, _, rep, _ = prepare_user(tmp_path, USER, "Asia/Ho_Chi_Minh", labels=LABELS)
    assert len(truth) == 4 and rep.dropped_duplicate == 1
    assert rep.events[0]["event"] == "duplicate_t_utc"
    assert truth["label_atHome"].tolist() == [True, False, True, False]   # stable sort: first kept


def test_feature_masks(tmp_path):
    make_es(tmp_path, USER, minutes("2015-08-19", "10:00", 6))
    _, feats, _, _, names = prepare_user(tmp_path, USER, "Asia/Ho_Chi_Minh", labels=LABELS)
    assert names["masks"] == {"mask_0": "raw_acc", "mask_1": "location"}
    assert feats["mask_1"].tolist() == [True, False, False, True, False, False]
    assert not feats["mask_0"].any()
    assert feats["f_0"].dtype == np.float32


def test_dst_owner_spring_gap_rows_dropped(tmp_path):
    """Source rows at 02:00-02:59 local mapped onto Rome's 2026-03-29 do not exist and are dropped."""
    ts = minutes("2015-09-13", "00:00", 6 * 60) + minutes("2015-09-07", "12:00", 10) + minutes("2015-09-16", "12:00", 10)
    make_es(tmp_path, USER, ts)
    truth, _, _, rep, _ = prepare_user(tmp_path, USER, "Europe/Rome", labels=LABELS, cover=date(2026, 3, 29))
    assert rep.dst_covered is True
    on_day = truth[truth.date_local == "2026-03-29"]   # the source Sunday 2015-09-13 lands on the DST day
    assert len(on_day) == 6 * 60 - 60
    assert not on_day.minute_local.between(120, 179).any()
    assert rep.dropped_dst_gap == 60


def test_dst_owner_fall_back_day_has_data(tmp_path):
    ts = minutes("2015-09-13", "00:00", 4 * 60) + minutes("2015-09-08", "12:00", 10)
    make_es(tmp_path, USER, ts)
    truth, _, _, rep, _ = prepare_user(tmp_path, USER, "Europe/Rome", labels=LABELS, cover=date(2026, 10, 25))
    on_day = truth[truth.date_local == "2026-10-25"]
    assert rep.dst_covered is True and len(on_day) == 4 * 60
    assert rep.dropped_dst_gap == 0


def test_missing_label_column_is_an_error(tmp_path):
    make_es(tmp_path, USER, minutes("2015-08-19", "10:00", 3))
    with pytest.raises(ValueError):
        prepare_user(tmp_path, USER, "Asia/Ho_Chi_Minh", labels={"atHome": "label:NOT_THERE"})


def test_coords_rekeyed_to_anchored_time(tmp_path):
    ts = minutes("2015-08-19", "10:00", 4)
    make_es(tmp_path, USER, ts)
    absdir = tmp_path / "abs"
    absdir.mkdir()
    pd.DataFrame({"timestamp": ts, "latitude": [32.88, np.nan, 32.89, 32.90],
                  "longitude": [-117.23, np.nan, -117.24, -117.25]}).to_csv(
        absdir / f"{USER}.absolute_locations.csv.gz", index=False)
    truth, _, coords, _, _ = prepare_user(tmp_path, USER, "Asia/Ho_Chi_Minh", labels=LABELS, absloc_root=absdir)
    assert coords["t_utc"].tolist() == truth["t_utc"].tolist()
    assert coords["lat"].notna().sum() == 3


# --------------------------------------------------------------------------
# Temporal split (shared with M6)
# --------------------------------------------------------------------------
def _grid(days: int, per_day: int = 120):
    t0 = int(datetime(2026, 11, 2, 1, 0, tzinfo=UTC).timestamp())
    t = np.array([t0 + d * 86400 + 60 * i for d in range(days) for i in range(per_day)], dtype=np.int64)
    dl = np.array([f"2026-11-{2 + d:02d}" for d in range(days) for _ in range(per_day)])
    return t, dl


@pytest.mark.parametrize("days,expected", [(4, (2, 1, 1)), (8, (4, 2, 2)), (13, (6, 3, 4))])
def test_split_day_boundaries(days, expected):
    t, dl = _grid(days)
    sp = temporal_split(t, dl, np.ones(len(t), bool))
    assert not sp.fallback
    assert tuple(len(sp.days[k]) for k in ("train", "cal", "test")) == expected
    # chronological, no day in two parts
    assert max(sp.days["train"]) < min(sp.days["cal"]) <= max(sp.days["cal"]) < min(sp.days["test"])


def test_split_buffer_removes_first_30_minutes_after_each_cut():
    t, dl = _grid(8)
    sp = temporal_split(t, dl, np.ones(len(t), bool), buffer_min=30)
    for cut in sp.cuts_utc:
        win = (t >= cut) & (t < cut + 1800)
        assert (sp.part[win] == "buffer").all() and win.sum() == 30
    assert set(sp.part) == {"train", "cal", "test", "buffer"}


def test_split_fallback_under_four_days():
    t, dl = _grid(3)
    sp = temporal_split(t, dl, np.ones(len(t), bool))
    assert sp.fallback
    order = {"train": 0, "cal": 1, "test": 2}
    seq = [order[p] for p in sp.part if p != "buffer"]
    assert seq == sorted(seq)


# --------------------------------------------------------------------------
# End to end: prepare_extrasensory writes parquet + owners.csv, deterministically
# --------------------------------------------------------------------------
def _common():
    from cpsedge.contracts import CommonConfig
    return CommonConfig.model_validate({
        "version": "0.1.0", "seed": 20261106, "year": 2026,
        "owners": {"datasets": ["extrasensory"], "n_min_protected_calibration": 100},
        "time_zone_default": "Asia/Ho_Chi_Minh", "dst_test_owners": {"count": 1, "time_zone": "Europe/Rome"},
        "enterprise": {}, "outages": {}, "llm": {}, "protected_attribute": "atHome",
        "conformal": {"split": {"parts": [0.5, 0.25, 0.25], "day_boundaries_if_days_ge": 4, "buffer_min": 30}},
    })


def test_prepare_end_to_end_and_deterministic(tmp_path):
    pytest.importorskip("pyarrow")
    from cpsedge.datasets.prepare import PrepareConfig, prepare_extrasensory

    raw = tmp_path / "raw"
    users = [USER, "1DBB0F6F-1F81-4A50-9DF4-CD62ACFA4842", "2C32C23E-E30C-498A-8DD2-0EFB9150A02E"]
    for i, u in enumerate(users):
        ts = [t for d in range(8) for t in minutes(f"2015-08-{17 + d:02d}", "06:00", 180)]
        home = np.where(np.arange(len(ts)) % 2 == 0, 1.0, 0.0) if i < 2 else np.zeros(len(ts))
        make_es(raw, u, ts, home=home, seed=i)

    def run(out):
        cfg = PrepareConfig(raw, None, out / "data", out / "results", _common(), LABELS)
        return prepare_extrasensory(cfg)

    owners = run(tmp_path / "a")
    assert list(owners.owner) == ["es_0a986513", "es_1dbb0f6f", "es_2c32c23e"]
    assert (owners.time_zone == "Europe/Rome").sum() == 1
    assert owners.set_index("owner").loc["es_2c32c23e", "reason"] == "no_protected_label"
    assert owners.loc[owners.owner != "es_2c32c23e", "included"].tolist() == [1, 1]

    import pyarrow.parquet as pq
    from cpsedge.contracts.parquet_schemas import check_table, truth_schema
    tbl = pq.read_table(tmp_path / "a/data/truth/extrasensory/es_0a986513.parquet")
    check_table(tbl, truth_schema(tuple(LABELS)))

    run(tmp_path / "b")
    for rel in ["data/truth/extrasensory/es_0a986513.parquet", "data/features/extrasensory/es_1dbb0f6f.parquet",
                "results/owners.csv"]:
        ha = hashlib.sha256((tmp_path / "a" / rel).read_bytes()).hexdigest()
        hb = hashlib.sha256((tmp_path / "b" / rel).read_bytes()).hexdigest()
        assert ha == hb, rel


def test_label_map_file(tmp_path):
    from cpsedge.datasets.prepare import load_label_map
    repo = Path(__file__).resolve().parents[1]
    assert load_label_map(repo / "schema/label_map.yaml") == LABELS
