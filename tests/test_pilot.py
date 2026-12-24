"""PREREG D3: pilot selection from owners.csv data properties only."""
from __future__ import annotations

import pandas as pd
import pytest

from cpsedge.harness import PilotRule, eligible_owners, read_owner_file, select_pilot, write_pilot_file


def owners_df():
    rows = []
    for i in range(30):
        rows.append({"owner": f"es_{i:08x}", "included": int(i % 7 != 0), "n_days": 4 + i % 10,
                     "n_cal_protected": 100 + 37 * i})
    return pd.DataFrame(rows)


def test_eligibility_uses_only_data_properties():
    o = owners_df()
    pool = eligible_owners(o, PilotRule())
    sub = o.set_index("owner").loc[pool]
    assert (sub.included == 1).all() and (sub.n_days >= 7).all() and (sub.n_cal_protected >= 200).all()


def test_selection_is_deterministic_and_sorted():
    o = owners_df()
    a = select_pilot(o, PilotRule(n=5))
    b = select_pilot(o.sample(frac=1, random_state=3), PilotRule(n=5))     # row order does not matter
    assert a == b == sorted(a) and len(set(a)) == 5
    assert select_pilot(o, PilotRule(n=5, seed=1)) != a


def test_too_few_eligible():
    with pytest.raises(ValueError):
        select_pilot(owners_df(), PilotRule(n=50))


def test_file_is_frozen(tmp_path):
    csv = tmp_path / "owners.csv"
    owners_df().to_csv(csv, index=False)
    out = tmp_path / "pilot.txt"
    chosen = write_pilot_file(out, csv, PilotRule(n=4))
    assert read_owner_file(out) == chosen
    assert "sha256" in out.read_text(encoding="utf-8")
    with pytest.raises(FileExistsError):
        write_pilot_file(out, csv, PilotRule(n=4))
    assert write_pilot_file(out, csv, PilotRule(n=4), force=True) == chosen
