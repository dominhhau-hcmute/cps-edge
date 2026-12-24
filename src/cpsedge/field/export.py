"""Field test -> evidence -> decisions (PREREG X7). `cpsedge field export`.

Per phone, from store/field.sqlite:
 1. Minute grid in the phone's zone: the best fix of each minute (smallest reported accuracy); `in_work` is
    recomputed from the phone's simulated schedule ("T2-T6 08:00-17:00", "T2-T7 ...").
 2. Self-reports: a press at t labels the minutes within ±`label_window` min; the nearest press wins.
 3. Home: medoid / radius as in M6.9 (largest DBSCAN cluster of 00:00-05:00 points, r = max(50, p95)).
    Before the first night (no night points yet) it falls back to minutes labelled "at home", and says so.
 4. GEOFENCE sets with the phone's OWN accuracy per point (not the 50 m assumption of ExtraSensory):
    d + a <= r -> [true]; d - a > r -> [false]; otherwise both; no fix -> both.
    GEOFENCE-CP: Mondrian on d (true: s = d, false: s = -d); q̂ from the labelled minutes of the first
    `cal_frac` of the labelled time span, evaluated on the rest; too few labels -> q̂ = +inf (full domain).
 5. Decisions under the demo policy "supervisor may see my location during work hours, except when I am at
    home" with the exact 3-valued semantics: out of work hours -> redact; at home certain -> redact;
    not at home certain -> release; atHome unknown -> withhold.
 6. Outputs (no coordinates anywhere): <out>/<device>.minutes.csv (distance, sets, decisions, labels),
    summary.csv, summary.json and report.html (a day-by-day timeline per phone for the demo).

Night points used for learning are only 00:00-05:00; evaluation numbers are reported on all minutes and on
05:00-24:00 separately, so a reader can see what was not used for learning.
"""
from __future__ import annotations

import html
import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from cpsedge.predsvc.geofence import conformal_q, learn_geofence

NIGHT = (0, 300)


@dataclass(frozen=True)
class Sched:
    days: frozenset          # 0 = Monday
    start: int
    end: int

    def in_work(self, weekday: int, minute: int) -> bool:
        return weekday in self.days and self.start <= minute < self.end


def parse_schedule(s: str) -> Sched:
    """'T2-T6 08:00-17:00', 'T2-T7 ...', 'T2-CN ...' (Sat and Sun), 'T2-T6+CN ...' (Sun only).
    T2 = Monday ... T7 = Saturday, CN = Sunday."""
    m = re.search(r"T(\d)\s*-\s*(?:T(\d)|(CN))(\s*\+\s*CN)?\s+(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})", s or "")
    if not m:
        return Sched(frozenset(range(5)), 480, 1020)
    a = int(m.group(1)) - 2
    b = 6 if m.group(3) else int(m.group(2)) - 2
    days = set(range(a, b + 1)) | ({6} if m.group(4) else set())
    return Sched(frozenset(days), int(m.group(5)) * 60 + int(m.group(6)), int(m.group(7)) * 60 + int(m.group(8)))


def minute_grid(points: list[tuple], labels: list[tuple], schedule: str, zone: str,
                label_window: int = 10) -> pd.DataFrame:
    """points: (t_utc, lat, lon, acc, in_work[, d_home, home_r, masked, home_src]); labels: (t_utc, at_home).
    One row per minute, first..last fix. App v0.2 points carry the phone's distance to home (d_home) and may
    have no coordinates (masked: possibly at home)."""
    from zoneinfo import ZoneInfo

    if not points:
        return pd.DataFrame()
    cols = ["t", "lat", "lon", "acc", "in_work_app", "d_home", "home_r", "masked", "home_src", "kind", "set_geo",
            "set_cp"]
    p = pd.DataFrame([tuple(x) + (None,) * (len(cols) - len(x)) for x in points], columns=cols)
    for c in ("lat", "lon", "acc", "d_home", "home_r"):
        p[c] = pd.to_numeric(p[c], errors="coerce")
    p["present"] = True
    p["m"] = (p["t"] // 60) * 60
    p["acc_sort"] = p["acc"].fillna(1e9)
    best = p.sort_values(["m", "acc_sort"]).drop_duplicates("m")[
        ["m", "lat", "lon", "acc", "d_home", "home_r", "masked", "home_src", "present", "kind", "set_geo", "set_cp"]]
    grid = pd.DataFrame({"t_utc": np.arange(best["m"].min(), best["m"].max() + 60, 60, dtype=np.int64)})
    g = grid.merge(best.rename(columns={"m": "t_utc"}), on="t_utc", how="left")
    tz = ZoneInfo(zone)
    loc = [datetime.fromtimestamp(int(t), tz) for t in g["t_utc"]]
    g["date_local"] = [d.strftime("%Y-%m-%d") for d in loc]
    g["minute_local"] = [d.hour * 60 + d.minute for d in loc]
    sch = parse_schedule(schedule)
    g["in_work"] = [sch.in_work(d.weekday(), d.hour * 60 + d.minute) for d in loc]
    lab = np.full(len(g), np.nan)
    if labels:
        lt = np.array([int(t) // 60 * 60 for t, _ in labels], dtype=np.int64)
        lv = np.array([1.0 if h else 0.0 for _, h in labels])
        t = g["t_utc"].to_numpy()
        dist = np.abs(t[:, None] - lt[None, :])
        j = dist.argmin(axis=1)
        near = dist[np.arange(len(t)), j] <= label_window * 60
        lab[near] = lv[j[near]]
    g["label_home"] = lab
    return g


def learn_home(g: pd.DataFrame):
    """(geofence, source): night points first; before any night, minutes labelled at home."""
    ok = g["lat"].notna().to_numpy()
    night = ok & (g["minute_local"].to_numpy() >= NIGHT[0]) & (g["minute_local"].to_numpy() < NIGHT[1])
    if night.sum() >= 5:
        f = learn_geofence(g["lat"].to_numpy()[night], g["lon"].to_numpy()[night], g["minute_local"].to_numpy()[night])
        if f is not None:
            return f, "night"
    home = ok & (g["label_home"].to_numpy() == 1)
    if home.sum() >= 5:
        f = learn_geofence(g["lat"].to_numpy()[home], g["lon"].to_numpy()[home], np.full(int(home.sum()), 60))
        if f is not None:
            return f, "labels"
    return None, "none"


def sets_geofence(d: np.ndarray, acc: np.ndarray, r, acc_floor: float, max_acc: float = math.inf) -> list[str]:
    """r: one radius or one per minute (the phone's home model can change). acc > max_acc -> both (X10)."""
    rr = np.broadcast_to(np.asarray(r, dtype=float), np.shape(d))
    out = []
    for x, a, r in zip(d, acc, rr):
        if a == a and a > max_acc:
            out.append("both")
            continue
        a = max(float(a) if a == a else acc_floor, acc_floor)
        if not math.isfinite(x) or not math.isfinite(r):
            out.append("both")
        elif x + a <= r:
            out.append("true")
        elif x - a > r:
            out.append("false")
        else:
            out.append("both")
    return out


def sets_cp(d: np.ndarray, q_true: float, q_false: float) -> list[str]:
    out = []
    for x in d:
        if not math.isfinite(x):
            out.append("both")
            continue
        t, f = x <= q_true, -x <= q_false
        out.append("both" if t == f else "true" if t else "false")
    return out


def decide(in_work: bool, s: str) -> str:
    """Demo policy: permit supervisor during work hours; forbid at home. Exact 3-valued answer."""
    if not in_work:
        return "redact"
    return {"false": "release", "true": "redact"}.get(s, "withhold")


def export_device(device: str, name: str, schedule: str, points, labels, zone: str, eps=(0.01, 0.05),
                  label_window: int = 10, acc_floor: float = 5.0, cal_frac: float = 0.5, use_pdp: bool = True,
                  schema=None, attributes_path: str = "schema/attributes.yaml",
                  max_acc: float = 100.0) -> tuple[pd.DataFrame, dict]:
    g = minute_grid(points, labels, schedule, zone, label_window)
    summ: dict = {"device": device, "name": name, "schedule": schedule, "zone": zone}
    if g.empty:
        return g, {**summ, "status": "no points"}
    g["has_fix"] = g["present"].fillna(False).astype(bool)   # a location record exists (with or without coordinates)
    acc = g["acc"].to_numpy(dtype=float)
    v03 = g["kind"].notna().any()
    phone = g["d_home"].notna().any() or g["masked"].fillna(0).astype(bool).any()
    if v03:
        # app v0.3: the PHONE froze both sets when the fix arrived (GEOFENCE with its own home model, GEOFENCE-CP
        # calibrated online on the labels it had before that minute). The server only reads them.
        d = np.full(len(g), np.nan)
        srcs = g["home_src"].dropna()
        src = "phone-" + (str(srcs.iloc[-1]) if len(srcs) else "none")
        f, r_last = None, None
        g["set_geofence"] = g["set_geo"].where(g["has_fix"], "both").fillna("both")
    elif phone:
        # app v0.2 (D1 for home): the PHONE learned home and sent only its distance; the server never sees home
        d = g["d_home"].to_numpy(dtype=float)
        r = g["home_r"].to_numpy(dtype=float)
        srcs = g["home_src"].dropna()
        src = "phone-" + (str(srcs.iloc[-1]) if len(srcs) else "none")
        f = None
        r_last = float(pd.Series(r).dropna().iloc[-1]) if pd.Series(r).notna().any() else None
        g["set_geofence"] = sets_geofence(d, acc, r, acc_floor, max_acc)
    else:
        f, src = learn_home(g)
        d = f.distance(g["lat"].to_numpy(), g["lon"].to_numpy()) if f is not None else np.full(len(g), np.nan)
        r_last = f.r_m if f is not None else None
        g["set_geofence"] = sets_geofence(d, acc, f.r_m, acc_floor, max_acc) if f is not None else ["both"] * len(g)
    g["dist_m"] = np.round(d, 1)
    g["acc_m"] = g["acc"]
    # GEOFENCE-CP: calibrate on the first part of the labelled span, evaluate on the rest
    lab = g["label_home"].to_numpy()
    has = ~np.isnan(lab) & np.isfinite(d)
    cal = np.zeros(len(g), bool)
    if v03:                                   # online calibration on the phone: every labelled minute is evaluation
        qt = qf = math.inf
        g["set_cp"] = g["set_cp"].where(g["has_fix"], "both").fillna("both")
        g["part"] = np.where(~np.isnan(lab), "eval", "")
    else:
        if has.any():
            tl = g["t_utc"].to_numpy()[has]
            cut = tl.min() + cal_frac * (tl.max() - tl.min())
            cal = has & (g["t_utc"].to_numpy() <= cut)
        qt = conformal_q(d[cal & (lab == 1)], eps[0])
        qf = conformal_q(-d[cal & (lab == 0)], eps[1])
        g["set_cp"] = [("both" if (a == a and a > max_acc) else s) for s, a in zip(sets_cp(d, qt, qf), acc)]
        g["part"] = np.where(cal, "cal", np.where(has, "eval", ""))
    for m in ("geofence", "cp"):
        g[f"decision_{m}"] = [decide(w, s) for w, s in zip(g["in_work"], g[f"set_{m}"])]
    pdp_info = None
    if use_pdp:
        from cpsedge.field.pdp import add_pdp
        g, pdp_info = add_pdp(g, device[:8], schedule, zone, schema, attributes_path)

    def metrics(mask, m):
        s = g[f"set_{m}"].to_numpy()[mask]
        y = lab[mask]
        dec = g[f"decision_{m}"]
        if f"pdp_{m}" in g.columns:                      # the PDP's answer where there is a record
            dec = g[f"pdp_{m}"].where(g[f"pdp_{m}"].notna(), dec)
        dec = dec.to_numpy()[mask]
        home = y == 1
        hit = np.array([(yy == 1 and ss in ("true", "both")) or (yy == 0 and ss in ("false", "both"))
                        for yy, ss in zip(y, s)])
        return {f"{m}_coverage": float(hit.mean()) if len(hit) else None,
                f"{m}_L": int((home & (s == "false")).sum()),                       # labelled home, set [false]
                f"{m}_wrong_release": int((home & (dec == "release")).sum()),
                f"{m}_single": float(np.mean(s != "both")) if len(s) else None}

    labelled = ~np.isnan(lab)
    day = g["minute_local"].to_numpy() >= NIGHT[1]
    summ.update({
        "status": "ok", "minutes": len(g), "fix_coverage": float(g["has_fix"].mean()),
        "days": int(g["date_local"].nunique()), "home_from": src,
        "r_m": round(r_last, 1) if r_last is not None else None,
        "n_night": f.n_night if f is not None and src == "night" else 0,
        "masked_frac": (float(g.loc[g["has_fix"], "kind"].isin(["sealed", "set"]).mean()) if v03 else
                        float(g.loc[g["has_fix"], "masked"].fillna(0).astype(float).mean())) if g["has_fix"].any() else None,
        "kinds": {str(k): int(v) for k, v in g.loc[g["has_fix"], "kind"].value_counts().items()} if v03 else None,
        "max_acc_m": max_acc,
        "median_acc_m": round(float(np.nanmedian(g["acc"])), 1) if g["acc"].notna().any() else None,
        "labelled_minutes": int(labelled.sum()), "labelled_home": int((lab == 1).sum()),
        "cp_n_cal": {"true": int((cal & (lab == 1)).sum()), "false": int((cal & (lab == 0)).sum())},
        "cp_q": {"true": None if math.isinf(qt) else round(qt, 1), "false": None if math.isinf(qf) else round(qf, 1)},
        "in_work_minutes": int(g["in_work"].sum()),
        **{f"decisions_{m}": {k: int(v) for k, v in g[f"decision_{m}"].value_counts().items()} for m in ("geofence", "cp")},
        "pdp": pdp_info,
    })
    summ.update({f"all_{k}": v for k, v in {**metrics(labelled, "geofence"), **metrics(labelled & ~cal, "cp")}.items()})
    summ.update({f"day_{k}": v for k, v in {**metrics(labelled & day, "geofence"),
                                           **metrics(labelled & day & ~cal, "cp")}.items()})
    cols = ["t_utc", "date_local", "minute_local", "in_work", "has_fix", "dist_m", "acc_m", "label_home", "part",
            "set_geofence", "set_cp", "decision_geofence", "decision_cp"] + \
        [c for c in ("pdp_geofence", "pdp_cp") if c in g.columns]
    return g[cols], summ


# --------------------------------------------------------------------------------------------- report
def _cp_note(s: dict) -> str:
    if s.get("kinds"):
        return ("<p><small>GEOFENCE-CP (v0.3): điện thoại hiệu chuẩn trực tuyến, mỗi phút chỉ dùng các nhãn có trước "
                "phút đó, nên mọi phút có nhãn đều là phần đánh giá. Khi chưa đủ nhãn (≥ 99 phút ở nhà và ≥ 19 phút "
                "không ở nhà) tập gồm cả hai giá trị.</small></p>")
    return (f"<p><small>GEOFENCE-CP: q̂ từ {s['cp_n_cal']['true']} phút ở nhà và {s['cp_n_cal']['false']} phút không "
            f"ở nhà (nửa đầu các nhãn), đánh giá trên nửa sau; q̂ ở nhà = "
            f"{s['cp_q']['true'] if s['cp_q']['true'] is not None else '∞'} m, q̂ không ở nhà = "
            f"{s['cp_q']['false'] if s['cp_q']['false'] is not None else '∞'}. ∞ nghĩa là chưa đủ nhãn: cần ≥ 99 phút "
            "ở nhà và ≥ 19 phút không ở nhà trong phần hiệu chuẩn (ε = 0,01 / 0,05); khi đó tập luôn gồm cả hai giá "
            "trị.</small></p>")



COL = {"true": "#c0392b", "false": "#27ae60", "both": "#bdc3c7", "release": "#27ae60", "redact": "#7f8c8d",
       "withhold": "#f39c12"}


def _strip(vals, y, h, title) -> str:
    rects = []
    for i, v in vals:
        c = COL.get(v)
        if c:
            rects.append(f'<rect x="{60 + i * 0.6:.1f}" y="{y}" width="0.7" height="{h}" fill="{c}"/>')
    return f'<text x="0" y="{y + h - 2}" font-size="10">{title}</text>' + "".join(rects)


def day_svg(day: pd.DataFrame) -> str:
    m = day["minute_local"].to_numpy()
    parts = [_strip(zip(m, np.where(day["in_work"], "release", "")), 2, 8, "giờ làm"),
             _strip(zip(m, np.where(day["has_fix"], "both", "")), 14, 8, "có GPS"),
             _strip(zip(m, day["set_geofence"]), 26, 12, "GEOFENCE"),
             _strip(zip(m, day.get("pdp_geofence", day["decision_geofence"])), 42, 12, "PDP"),
             _strip(zip(m, day["set_cp"]), 58, 12, "GEO-CP"),
             _strip(zip(m, day.get("pdp_cp", day["decision_cp"])), 74, 12, "PDP")]
    for i, v in zip(m, day["label_home"]):
        if v == v:
            parts.append(f'<rect x="{60 + i * 0.6:.1f}" y="90" width="0.7" height="6" '
                         f'fill="{COL["true"] if v == 1 else COL["false"]}"/>')
    parts.append('<text x="0" y="96" font-size="10">nhãn</text>')
    for h in range(0, 25, 3):
        parts.append(f'<text x="{60 + h * 36}" y="110" font-size="9" text-anchor="middle">{h:02d}h</text>')
    return f'<svg viewBox="0 0 930 114" width="100%" xmlns="http://www.w3.org/2000/svg">{"".join(parts)}</svg>'


def report_html(results: list[tuple[pd.DataFrame, dict]], generated: str) -> str:
    def pct(v):
        return "–" if v is None else f"{v:.1%}"

    blocks = []
    for g, s in results:
        if s.get("status") != "ok":
            blocks.append(f"<h3>{html.escape(s.get('name') or s['device'][:8])}</h3><p>{s.get('status')}</p>")
            continue
        days = "".join(f"<h4>{d}</h4>{day_svg(x)}" for d, x in g.groupby("date_local"))
        pdp = s.get("pdp")
        if pdp:
            dg, dc = pdp["pdp_geofence"]["counts"], pdp["pdp_cp"]["counts"]
            mism = pdp["pdp_geofence"]["mismatch_vs_rule"] + pdp["pdp_cp"]["mismatch_vs_rule"]
            src = (f"Quyết định từ <b>PDP thật</b> (M10 biên dịch luật Cedar, M13 <code>decide</code>, arm FROZEN, "
                   f"bộ đánh giá exact): {pdp['pdp_geofence']['requests']} request của supervisor, mỗi block 15 phút, "
                   f"{pdp['pdp_geofence']['records']} bản ghi (phút có GPS). Kiểm tra chéo với quy tắc 3 giá trị viết tay: "
                   f"<b>{mism} phút lệch</b>.<pre>{html.escape(pdp['policy_cedar'])}</pre>")
        else:
            dg, dc = s["decisions_geofence"], s["decisions_cp"]
            src = "Quyết định từ quy tắc 3 giá trị viết tay (chưa qua PDP)."
        blocks.append(f"""<h3>{html.escape(s['name'] or s['device'][:8])} <small>({html.escape(s['schedule'])})</small></h3>
<p>{s['minutes']} phút, có GPS {pct(s['fix_coverage'])}, sai số trung vị {s['median_acc_m'] or '–'} m ·
vùng nhà học từ <b>{ {'night': 'điểm ban đêm', 'labels': 'nhãn ở nhà (chưa có đêm nào)', 'none': 'chưa học được',
 'phone-night': 'điểm ban đêm, TRÊN ĐIỆN THOẠI', 'phone-labels': 'nhãn ở nhà, TRÊN ĐIỆN THOẠI',
 'phone-none': 'chưa học được (trên điện thoại)'}.get(s['home_from'], s['home_from']) }</b>
{'(v0.3: tập do điện thoại đóng băng; phút rõ / mã / chỉ tập = ' + ' / '.join(str((s.get('kinds') or {}).get(k, 0)) for k in ('clear', 'sealed', 'set')) + ')' if s.get('kinds') else ''},
r = {s['r_m'] or '–'} m · {s['labelled_minutes']} phút có nhãn ({s['labelled_home']} ở nhà)
{'· tọa độ bị giữ lại trên máy ở ' + pct(s['masked_frac']) + ' số phút' if s.get('masked_frac') else ''}
· điểm có sai số &gt; {s['max_acc_m']:.0f} m coi là chưa chắc</p>
<p><small>{src}</small></p>
<table><tr><th></th><th>độ phủ (phút có nhãn)</th><th>L: ở nhà nhưng tập = [false]</th><th>lộ khi đang ở nhà</th>
<th>tập một giá trị</th><th>cho đọc / giữ lại / từ chối</th></tr>
<tr><td>GEOFENCE</td><td>{pct(s['all_geofence_coverage'])}</td><td>{s['all_geofence_L']}</td><td>{s['all_geofence_wrong_release']}</td>
<td>{pct(s['all_geofence_single'])}</td><td>{dg.get('release', 0)} / {dg.get('withhold', 0)} / {dg.get('redact', 0)}</td></tr>
<tr><td>GEOFENCE-CP</td><td>{pct(s['all_cp_coverage'])}</td><td>{s['all_cp_L']}</td><td>{s['all_cp_wrong_release']}</td>
<td>{pct(s['all_cp_single'])}</td><td>{dc.get('release', 0)} / {dc.get('withhold', 0)} / {dc.get('redact', 0)}</td></tr></table>
{_cp_note(s)}
{days}""")
    legend = " ".join(f'<span style="background:{c};padding:0 8px;margin-right:4px"></span>{k}'
                      for k, c in [("ở nhà [true]", COL["true"]), ("không ở nhà [false] / cho đọc", COL["false"]),
                                   ("chưa chắc", COL["both"]), ("giữ lại", COL["withhold"]), ("từ chối", COL["redact"])])
    return f"""<!DOCTYPE html><html lang="vi"><head><meta charset="utf-8"><title>CPS-Edge · dữ liệu thực địa</title>
<style>body{{font:14px system-ui,sans-serif;margin:20px;max-width:1000px;color:#222}}table{{border-collapse:collapse}}
th,td{{border-bottom:1px solid #ddd;padding:4px 8px;text-align:left}}h4{{margin:10px 0 0}}small{{color:#666}}</style></head>
<body><h2>CPS-Edge · bằng chứng atHome và quyết định trên điện thoại thật</h2>
<p>Luật demo: <i>supervisor được xem vị trí trong giờ làm (giả lập), trừ khi tôi ở nhà.</i> Bằng chứng atHome được đóng băng
theo từng phút; khi chưa chắc, bản ghi bị <b>giữ lại</b> thay vì cho đọc. Trang không chứa tọa độ. Tạo lúc {generated}.</p>
<p>{legend}</p>{''.join(blocks)}</body></html>"""


def export_all(db_path, out_dir, zone: str = "Asia/Ho_Chi_Minh", device: Optional[str] = None,
               label_window: int = 10, acc_floor: float = 5.0, cal_frac: float = 0.5, eps=(0.01, 0.05),
               use_pdp: bool = True, attributes_path: str = "schema/attributes.yaml", max_acc: float = 100.0) -> list[dict]:
    from cpsedge.field.server import FieldDB

    db = FieldDB(db_path)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    try:
        devs = db._con.execute("SELECT device, name, schedule FROM devices ORDER BY name").fetchall()
        results = []
        for dev, name, sched in devs:
            if device and not (dev == device or dev.startswith(device) or name == device):
                continue
            g, s = export_device(dev, name, sched, db.export_points(dev), db.export_labels(dev), zone, eps,
                                 label_window, acc_floor, cal_frac, use_pdp, attributes_path=attributes_path,
                                 max_acc=max_acc)
            if not g.empty:
                g.to_csv(out / f"{dev[:8]}.minutes.csv", index=False)
            results.append((g, s))
        from cpsedge.field.phone import write_phone_csv      # RQ6: app v0.4 cost rows (empty file before v0.4)
        write_phone_csv(db._con, out / "phone.csv")
    finally:
        db.close()
    summaries = [s for _, s in results]
    pd.json_normalize(summaries).to_csv(out / "summary.csv", index=False)
    (out / "summary.json").write_text(json.dumps(summaries, indent=2, ensure_ascii=False), encoding="utf-8")
    now = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")
    (out / "report.html").write_text(report_html(results, now), encoding="utf-8")
    return summaries


__all__ = ["parse_schedule", "minute_grid", "learn_home", "sets_geofence", "sets_cp", "decide", "export_device",
           "export_all", "report_html"]
