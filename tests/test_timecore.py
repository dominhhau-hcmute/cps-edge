"""Tests for M1 timecore (spec 03 §M1, 09 §9.2 row M1)."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from cpsedge.timecore import (
    Interval,
    TimecoreError,
    cell_of,
    cells,
    compare,
    format_utc,
    iter_records,
    parse_utc,
    to_local,
)

HCM = "Asia/Ho_Chi_Minh"
ROME = "Europe/Rome"
UTC = timezone.utc
RELS = ["<", "<=", ">", ">=", "==", "!="]


# --------------------------------------------------------------------------
# Spec examples (03 §M1 "Ví dụ")
# --------------------------------------------------------------------------
def test_spec_example_to_local():
    assert to_local("2026-11-03T03:30:00Z", HCM).as_dict() == {
        "date": "2026-11-03", "weekday": 2, "minute": 630, "fold": 0,
    }


def test_spec_example_cells_three():
    assert cells([(">=", 480), ("<=", 1020)]) == [0, 480, 1021, 1440]


def test_spec_example_cells_lunch_break():
    bp = cells([(">=", 480), ("<=", 1020), ("<", 720), (">=", 780)])
    assert bp == [0, 480, 720, 780, 1021, 1440]
    assert len(bp) - 1 == 5


def test_running_example_interval_q_a():
    """q_A: 09:00-15:00 local Tuesday = [02:00Z, 08:00Z) -> 360 records."""
    q = Interval.of("2026-11-03T02:00:00Z", "2026-11-03T08:00:00Z")
    recs = list(iter_records(q))
    assert len(recs) == 360
    assert to_local(recs[0], HCM).minute == 9 * 60
    assert to_local(recs[-1], HCM).minute == 15 * 60 - 1
    assert to_local(recs[0], HCM).weekday == 2


def test_running_example_q_a_cells():
    """phi1 on q_A: 3 cells overall, all 360 records fall into the middle cell."""
    bp = cells([(">=", 480), ("<=", 1020)])
    q = Interval.of("2026-11-03T02:00:00Z", "2026-11-03T08:00:00Z")
    ks = {cell_of(to_local(t, HCM).minute, bp) for t in iter_records(q)}
    assert ks == {1}


# --------------------------------------------------------------------------
# DST edge cases (03 §M1 "Ca biên")
# --------------------------------------------------------------------------
def test_rome_fall_back_fold():
    a = to_local("2026-10-25T00:30:00Z", ROME)  # 02:30 CEST
    b = to_local("2026-10-25T01:30:00Z", ROME)  # 02:30 CET
    assert (a.minute, a.fold) == (150, 0)
    assert (b.minute, b.fold) == (150, 1)
    assert a.date == b.date == date(2026, 10, 25)


def test_rome_spring_forward_gap():
    """Local minutes 120-179 do not exist on 2026-03-29 in Rome."""
    day = Interval.of("2026-03-28T22:00:00Z", "2026-03-29T22:00:00Z")
    minutes = [to_local(t, ROME).minute for t in iter_records(day)
               if to_local(t, ROME).date == date(2026, 3, 29)]
    assert not set(range(120, 180)) & set(minutes)
    assert len(minutes) == 1440 - 60  # 23-hour day


def test_rome_fall_back_day_has_25_hours():
    day = Interval.of("2026-10-24T22:00:00Z", "2026-10-25T23:00:00Z")
    n = sum(1 for t in iter_records(day) if to_local(t, ROME).date == date(2026, 10, 25))
    assert n == 1440 + 60


# --------------------------------------------------------------------------
# Half-open intervals and parsing
# --------------------------------------------------------------------------
def test_interval_is_half_open():
    i = Interval.of("2026-11-03T02:00:00Z", "2026-11-03T02:03:00Z")
    assert "2026-11-03T02:00:00Z" in i
    assert "2026-11-03T02:02:59Z" in i
    assert "2026-11-03T02:03:00Z" not in i
    assert [format_utc(t) for t in iter_records(i)] == [
        "2026-11-03T02:00:00Z", "2026-11-03T02:01:00Z", "2026-11-03T02:02:00Z",
    ]


@pytest.mark.parametrize("start,end", [
    ("2026-11-03T02:00:00Z", "2026-11-03T02:00:00Z"),
    ("2026-11-03T03:00:00Z", "2026-11-03T02:00:00Z"),
])
def test_interval_rejects_empty_or_reversed(start, end):
    with pytest.raises(TimecoreError):
        Interval.of(start, end)


def test_interval_json_roundtrip():
    obj = {"from": "2026-11-03T02:00:00Z", "to": "2026-11-03T08:00:00Z"}
    assert Interval.from_json(obj).to_json() == obj


def test_naive_datetime_rejected():
    with pytest.raises(TimecoreError):
        to_local(datetime(2026, 11, 3, 3, 30), HCM)
    with pytest.raises(TimecoreError):
        parse_utc("2026-11-03T03:30:00")


def test_offset_string_normalised_to_utc():
    assert format_utc(parse_utc("2026-11-03T10:30:00+07:00")) == "2026-11-03T03:30:00Z"


def test_unknown_zone_rejected():
    with pytest.raises(TimecoreError):
        to_local("2026-11-03T03:30:00Z", "Mars/Olympus_Mons")


def test_iter_records_rejects_bad_period():
    i = Interval.of("2026-11-03T02:00:00Z", "2026-11-03T02:03:00Z")
    with pytest.raises(TimecoreError):
        list(iter_records(i, period_s=0))


# --------------------------------------------------------------------------
# cells / cell_of
# --------------------------------------------------------------------------
def test_cells_point_rules():
    assert cells([("<=", 100)]) == [0, 101, 1440]
    assert cells([(">", 100)]) == [0, 101, 1440]
    assert cells([("<", 100)]) == [0, 100, 1440]
    assert cells([(">=", 100)]) == [0, 100, 1440]
    assert cells([("==", 100)]) == [0, 100, 101, 1440]
    assert cells([("!=", 100)]) == [0, 100, 101, 1440]


def test_cells_dedup_and_bounds():
    assert cells([]) == [0, 1440]
    assert cells([(">=", 480), (">=", 480), ("<", 480)]) == [0, 480, 1440]
    assert cells([("<=", 1439), (">=", 0), ("==", 1439)]) == [0, 1439, 1440]
    assert cells([("<", -5), (">", 5000)]) == [0, 1440]


@pytest.mark.parametrize("bad", [[("~", 5)], [("<", 5.5)], [("<", True)]])
def test_cells_rejects_bad_input(bad):
    with pytest.raises(TimecoreError):
        cells(bad)


def test_cell_of_boundaries():
    bp = [0, 480, 1021, 1440]
    assert cell_of(0, bp) == 0
    assert cell_of(479, bp) == 0
    assert cell_of(480, bp) == 1
    assert cell_of(1020, bp) == 1
    assert cell_of(1021, bp) == 2
    assert cell_of(1439, bp) == 2
    with pytest.raises(TimecoreError):
        cell_of(1440, bp)
    with pytest.raises(TimecoreError):
        cell_of(5, [480, 1440])


comparison = st.tuples(st.sampled_from(RELS), st.integers(min_value=-2, max_value=1442))


@settings(max_examples=300, deadline=None)
@given(st.lists(comparison, min_size=0, max_size=8))
def test_lemma1_predicates_constant_per_cell(comps):
    """Exhaustive over 0..1439: every listed predicate is constant inside each cell."""
    bp = cells(comps)
    for k in range(len(bp) - 1):
        lo, hi = bp[k], bp[k + 1]
        for rel, c in comps:
            first = compare(lo, rel, c)
            assert all(compare(m, rel, c) == first for m in range(lo, hi)), (rel, c, lo, hi)
        assert all(cell_of(m, bp) == k for m in range(lo, hi))


# --------------------------------------------------------------------------
# Property: every UTC minute of 2026 maps to a valid local view
# --------------------------------------------------------------------------
YEAR_START = datetime(2026, 1, 1, tzinfo=UTC)
MINUTES_2026 = 365 * 1440


@settings(max_examples=2000, deadline=None)
@given(st.integers(min_value=0, max_value=MINUTES_2026 - 1),
       st.sampled_from([HCM, ROME, "America/Los_Angeles"]))
def test_every_utc_minute_of_2026_maps(offset, zone):
    t = YEAR_START + timedelta(minutes=offset)
    v = to_local(t, zone)
    assert 0 <= v.minute < 1440
    assert 1 <= v.weekday <= 7
    assert v.fold in (0, 1)
    assert v.weekday == v.date.isoweekday()


def test_hcm_has_no_fold_all_year():
    t, end = YEAR_START, YEAR_START + timedelta(days=365)
    while t < end:
        assert to_local(t, HCM).fold == 0
        t += timedelta(hours=1)