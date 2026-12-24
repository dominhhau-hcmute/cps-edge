"""Diagnose a geofence owner without printing coordinates (D1): distances in metres only.

uv run python scripts/geo_diag.py es_78a91a4e
"""
from __future__ import annotations

import sys

import numpy as np
import pandas as pd

from cpsedge.contracts import load_common
from cpsedge.datasets.split import temporal_split
from cpsedge.predsvc.geofence import haversine_m, learn_geofence


def diag(owner: str, truth: pd.DataFrame, coords: pd.DataFrame, split_cfg: dict, attr: str = "atHome") -> None:
    coords = truth[["t_utc"]].merge(coords, on="t_utc", how="left")
    y = truth[f"label_{attr}"].astype("boolean")
    lab = y.notna().to_numpy()
    sp = temporal_split(truth["t_utc"].to_numpy(), truth["date_local"].to_numpy(), lab,
                        tuple(split_cfg.get("parts", (0.5, 0.25, 0.25))),
                        int(split_cfg.get("day_boundaries_if_days_ge", 4)), int(split_cfg.get("buffer_min", 30)))
    lat, lon = coords["lat"].to_numpy(float), coords["lon"].to_numpy(float)
    minute, date = truth["minute_local"].to_numpy(), truth["date_local"].to_numpy()
    tr = sp.mask("train")
    g = learn_geofence(lat[tr], lon[tr], minute[tr])
    if g is None:
        print("no geofence learned")
        return
    print(f"geofence: r = {g.r_m:.0f} m, night points {g.n_night}, largest cluster {g.n_cluster}")
    d = g.distance(lat, lon)
    yy = y.to_numpy(dtype=object)
    home = np.array([v is True for v in yy])
    print("\nper day: part, n home-labelled with a fix, median distance of home-labelled points to the centre (m),"
          " median distance of night points (m)")
    for day in sorted(set(date)):
        m = date == day
        part = next((k for k in ("train", "cal", "test") if (sp.mask(k) & m).any()), "-")
        h = m & home & np.isfinite(d)
        n = m & (minute < 300) & np.isfinite(d)
        print(f"  {day} {part:5s} {int(h.sum()):5d} {np.median(d[h]) if h.any() else float('nan'):10.0f}"
              f" {np.median(d[n]) if n.any() else float('nan'):10.0f}")
    for k in ("train", "cal", "test"):
        h = sp.mask(k) & home & np.isfinite(d)
        if h.any():
            # where the HOME-labelled points of this part sit, relative to the learned centre (no coordinates)
            hl, ho = lat[h], lon[h]
            ci = int(np.argmin(np.abs(hl - np.median(hl)) + np.abs(ho - np.median(ho))))
            print(f"{k}: home-labelled {int(h.sum())}, their central point is "
                  f"{float(haversine_m(g.lat, g.lon, hl[ci], ho[ci])):.0f} m from the geofence centre; "
                  f"inside r: {float(np.mean(d[h] <= g.r_m)):.3f}")


if __name__ == "__main__":
    owner = sys.argv[1]
    common = load_common("configs/common.yaml")
    truth = pd.read_parquet(f"data/truth/extrasensory/{owner}.parquet")
    coords = pd.read_parquet(f"data/features/extrasensory/{owner}.coords.parquet")
    diag(owner, truth, coords, common.conformal.get("split", {}))
