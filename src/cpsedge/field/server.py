"""Field test server for the Android GPS app (phase C, early field test; PREREG X7).

App v0.3 (sealed evidence, see cpsedge.field.seal): per fix the phone sends its frozen sets and
  kind = "set"     outside work hours: sets only, no coordinates in any form (the server refuses coordinates here)
  kind = "clear"   in work hours, clearly away from home: sets + coordinates
  kind = "sealed"  in work hours, possibly at home: sets + AES-GCM ciphertext + hiding commitment (unreadable here)
Opening sealed minutes needs the owner's consent: a request (cpsedge.field.admin request) is shown on the phone at
its next upload; if the owner agrees the phone sends the minute keys of exactly that range, the server opens and
verifies them and logs the disclosure. Escrow (2-of-2, DPO + independent party) is the fallback.

Standard library only (http.server + sqlite3), so it runs with `uv run cpsedge field serve` and nothing to install.

Endpoints (every one except /v1/health needs the shared token: header X-Token, or ?token= for the browser):
  POST /v1/ingest        JSON batch from one phone: points (raw GPS, ON PURPOSE for this field test, see X7),
                         self-reported atHome labels, and the phone's simulated work-hours flag.
  GET  /v1/health        "ok"
  GET  /v1/devices       per-phone health stats as JSON (no coordinates)
  GET  /                 the same stats as an HTML page that refreshes every 60 s (no coordinates)

DEVIATION FROM D1: the paper's design keeps raw coordinates on the device. This field test uploads them so the
phone side can be checked and the geofence learned on the server with the same code as the pilot. The database
(store/field.sqlite) is gitignored, must not leave the lab machine, and is deleted after the test (X7).
"""
from __future__ import annotations

import html
import json
import sqlite3
import statistics
import threading
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlparse

SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
  device TEXT PRIMARY KEY, name TEXT, model TEXT, sdk INTEGER, app_version TEXT,
  schedule TEXT, first_seen INTEGER, last_seen INTEGER, n_posts INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS points (
  device TEXT NOT NULL, t_utc INTEGER NOT NULL, lat REAL, lon REAL, acc REAL,
  provider TEXT, battery INTEGER, charging INTEGER, in_work INTEGER, received INTEGER NOT NULL,
  d_home REAL, home_r REAL, home_src TEXT, masked INTEGER NOT NULL DEFAULT 0,
  kind TEXT, set_geo TEXT, set_cp TEXT, cp_qt REAL, cp_qf REAL, iv TEXT, ct TEXT, commit_h TEXT,
  PRIMARY KEY (device, t_utc));
CREATE TABLE IF NOT EXISTS labels (
  device TEXT NOT NULL, t_utc INTEGER NOT NULL, at_home INTEGER NOT NULL, received INTEGER NOT NULL,
  PRIMARY KEY (device, t_utc));
CREATE TABLE IF NOT EXISTS events (
  device TEXT NOT NULL, t_utc INTEGER NOT NULL, kind TEXT NOT NULL, detail TEXT, received INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS escrow (
  device TEXT NOT NULL, fp_dpo TEXT, share_dpo TEXT NOT NULL, fp_ind TEXT, share_ind TEXT, received INTEGER NOT NULL,
  PRIMARY KEY (device, share_dpo));
CREATE TABLE IF NOT EXISTS requests (
  id INTEGER PRIMARY KEY AUTOINCREMENT, device TEXT NOT NULL, t_from INTEGER NOT NULL, t_to INTEGER NOT NULL,
  reason TEXT NOT NULL, requester TEXT NOT NULL, created INTEGER NOT NULL, status TEXT NOT NULL,
  decided INTEGER, source TEXT, n_keys INTEGER, n_sealed INTEGER, n_opened INTEGER, n_bad INTEGER);
CREATE TABLE IF NOT EXISTS perf (
  device TEXT NOT NULL, t_utc INTEGER NOT NULL, kind TEXT, freeze_us INTEGER, seal_us INTEGER, m6_us INTEGER,
  m6_infer_us INTEGER, m6_set TEXT, ann_bytes INTEGER, java_kb INTEGER, native_kb INTEGER, pss_kb INTEGER,
  battery INTEGER, charging INTEGER, received INTEGER NOT NULL, PRIMARY KEY (device, t_utc));
CREATE TABLE IF NOT EXISTS disclosed (
  device TEXT NOT NULL, t_utc INTEGER NOT NULL, lat REAL, lon REAL, acc REAL, d_home REAL,
  request_id INTEGER NOT NULL, opened INTEGER NOT NULL, PRIMARY KEY (device, t_utc));
"""
V03_COLS = (("kind", "TEXT"), ("set_geo", "TEXT"), ("set_cp", "TEXT"), ("cp_qt", "REAL"), ("cp_qf", "REAL"),
            ("iv", "TEXT"), ("ct", "TEXT"), ("commit_h", "TEXT"))
PT_COLS = ("device", "t_utc", "lat", "lon", "acc", "provider", "battery", "charging", "in_work", "received",
           "d_home", "home_r", "home_src", "masked") + tuple(c for c, _ in V03_COLS)
PERF_COLS = ("kind", "freeze_us", "seal_us", "m6_us", "m6_infer_us", "m6_set", "ann_bytes", "java_kb", "native_kb",
             "pss_kb", "battery", "charging")
LONG_EVENTS = ("m6_load", "m6_pass", "m6_burst", "m6_error", "upload_bytes")   # JSON details, kept up to 2000 chars
MAX_DISCLOSE_MIN = 1440               # one request opens at most one day of minutes
MAX_BODY = 4 * 1024 * 1024
MAX_POINTS = 20000


class FieldDB:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(self.path, check_same_thread=False)
        self._con.executescript(SCHEMA)
        cols = {r[1] for r in self._con.execute("PRAGMA table_info(points)")}
        if "masked" not in cols:
            raise RuntimeError(f"{self.path} was made by the v0.1 server (no 'masked' column). Stop the server, "
                               "move or delete that file, and start again (app v0.2 needs the new table).")
        for c, typ in V03_COLS:                      # v0.2 database: add the v0.3 columns in place
            if c not in cols:
                self._con.execute(f"ALTER TABLE points ADD COLUMN {c} {typ}")
        self._con.commit()
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- ingest
    def ingest(self, body: dict, now: Optional[int] = None) -> dict:
        now = int(now if now is not None else time.time())
        dev = str(body.get("device") or "").strip()
        if not dev or len(dev) > 64:
            raise ValueError("device id missing or too long")
        pts = body.get("points") or []
        labs = body.get("labels") or []
        evs = body.get("events") or []
        if len(pts) > MAX_POINTS:
            raise ValueError(f"too many points in one batch ({len(pts)} > {MAX_POINTS})")
        rows, bad = [], 0
        for p in pts:
            try:
                rows.append(_point_row(dev, p, now))
            except (KeyError, TypeError, ValueError):
                bad += 1
        lrows = []
        for x in labs:
            try:
                lrows.append((dev, int(x["t"]), 1 if x["at_home"] else 0, now))
            except (KeyError, TypeError, ValueError):
                bad += 1
        erows = [(dev, int(e.get("t", now)), str(e.get("kind", ""))[:32],
                  str(e.get("detail", ""))[:2000 if str(e.get("kind", "")) in LONG_EVENTS else 500], now)
                 for e in evs if isinstance(e, dict)]
        prows = []
        for x in (body.get("perf") or [])[:MAX_POINTS]:          # RQ6 (app v0.4): cost of each fix, no coordinates
            try:
                prows.append((dev, int(x["t"]), *(None if x.get(k) is None else
                                                  (str(x[k])[:16] if k in ("kind", "m6_set") else int(x[k]))
                                                  for k in PERF_COLS), now))
            except (KeyError, TypeError, ValueError):
                bad += 1
        with self._lock, self._con:
            c = self._con.cursor()
            before = c.execute("SELECT COUNT(*) FROM points WHERE device=?", (dev,)).fetchone()[0]
            c.executemany(f"INSERT OR IGNORE INTO points ({','.join(PT_COLS)}) VALUES ({','.join('?' * len(PT_COLS))})",
                          rows)
            after = c.execute("SELECT COUNT(*) FROM points WHERE device=?", (dev,)).fetchone()[0]
            c.executemany("INSERT OR REPLACE INTO labels VALUES (?,?,?,?)", lrows)
            c.executemany("INSERT INTO events VALUES (?,?,?,?,?)", erows)
            c.executemany(f"INSERT OR IGNORE INTO perf (device, t_utc, {','.join(PERF_COLS)}, received) "
                          f"VALUES ({','.join('?' * (len(PERF_COLS) + 3))})", prows)
            for _, _, kind, detail, _ in erows:                # the owner undid a self-report after it was sent
                if kind == "label_undone" and detail.strip().isdigit():
                    c.execute("DELETE FROM labels WHERE device=? AND t_utc=?", (dev, int(detail)))
                if kind == "crypto_selftest":                  # phone and server must derive the same keys
                    from cpsedge.field.seal import selftest_check
                    ok, why = selftest_check(detail)
                    c.execute("INSERT INTO events VALUES (?,?,?,?,?)",
                              (dev, now, "crypto_selftest_" + ("ok" if ok else "FAIL"), why, now))
            esc = body.get("escrow")
            if isinstance(esc, dict) and all(isinstance(esc.get(k), str) for k in ("dpo", "ind", "fp_dpo", "fp_ind")):
                c.execute("INSERT OR IGNORE INTO escrow VALUES (?,?,?,?,?,?)",
                          (dev, esc["fp_dpo"][:32], esc["dpo"][:2048], esc["fp_ind"][:32], esc["ind"][:2048], now))
            c.execute("""INSERT INTO devices (device, name, model, sdk, app_version, schedule, first_seen, last_seen,
                         n_posts) VALUES (?,?,?,?,?,?,?,?,1)
                         ON CONFLICT(device) DO UPDATE SET name=excluded.name, model=excluded.model,
                         sdk=excluded.sdk, app_version=excluded.app_version, schedule=excluded.schedule,
                         last_seen=excluded.last_seen, n_posts=n_posts+1""",
                      (dev, str(body.get("name") or "")[:64], str(body.get("model") or "")[:64], _i(body.get("sdk")),
                       str(body.get("app_version") or "")[:16], str(body.get("schedule") or "")[:64], now, now))
        res = {"ok": True, "accepted": after - before, "duplicate": len(rows) - (after - before), "rejected": bad,
               "labels": len(lrows), "server_time": now}
        for rid in body.get("deny") or []:
            self.decide_request(dev, int(rid), "denied", now)
        opened = []
        for d in body.get("disclose") or []:
            try:
                keys = {int(k["t"]): bytes.fromhex(str(k["k"])) for k in d.get("keys") or []}
                opened.append(self.open_request(dev, int(d["id"]), keys, "owner", now))
            except (KeyError, TypeError, ValueError) as e:
                opened.append({"id": d.get("id") if isinstance(d, dict) else None, "error": str(e)})
        if opened:
            res["disclosed"] = opened
        res["requests"] = self.pending_requests(dev)
        return res

    # ---------------------------------------------------------------- consent requests and disclosure
    def add_request(self, device: str, t_from: int, t_to: int, reason: str, requester: str,
                    now: Optional[int] = None, escrow: bool = False) -> int:
        """A consent request (shown to the owner on the phone), or with escrow=True an escrow opening that is
        logged the same way but never shown to the phone (the two key holders decide, not the owner)."""
        now = int(now if now is not None else time.time())
        if t_to < t_from or (t_to // 60 - t_from // 60 + 1) > MAX_DISCLOSE_MIN:
            raise ValueError(f"range must be 1..{MAX_DISCLOSE_MIN} minutes")
        if not reason.strip() or not requester.strip():
            raise ValueError("reason and requester are required (they are shown to the owner and logged)")
        with self._lock, self._con:
            cur = self._con.execute("INSERT INTO requests (device, t_from, t_to, reason, requester, created, status) "
                                    "VALUES (?,?,?,?,?,?,?)", (device, t_from, t_to, reason[:300], requester[:64], now,
                                                               "escrow" if escrow else "pending"))
            return int(cur.lastrowid)

    def pending_requests(self, device: str) -> list[dict]:
        with self._lock:
            rows = self._con.execute("SELECT id, t_from, t_to, reason, requester, created FROM requests "
                                     "WHERE device=? AND status='pending' ORDER BY id", (device,)).fetchall()
        return [{"id": r[0], "from": r[1], "to": r[2], "reason": r[3], "requester": r[4], "created": r[5]}
                for r in rows]

    def requests(self, device: Optional[str] = None) -> list[dict]:
        q = "SELECT id, device, t_from, t_to, reason, requester, created, status, decided, source, n_keys, " \
            "n_sealed, n_opened, n_bad FROM requests"
        with self._lock:
            rows = self._con.execute(q + (" WHERE device=?" if device else "") + " ORDER BY id",
                                     (device,) if device else ()).fetchall()
        k = ("id", "device", "from", "to", "reason", "requester", "created", "status", "decided", "source",
             "n_keys", "n_sealed", "n_opened", "n_bad")
        return [dict(zip(k, r)) for r in rows]

    def decide_request(self, device: str, rid: int, status: str, now: int) -> None:
        with self._lock, self._con:
            self._con.execute("UPDATE requests SET status=?, decided=? WHERE id=? AND device=? AND status='pending'",
                              (status, now, rid, device))

    def open_request(self, device: str, rid: int, keys: dict, source: str,
                     now: Optional[int] = None) -> dict:
        """Open the sealed fixes of request rid with minute keys {minute index: key}. Keys outside the requested
        range are ignored; keys are not stored. Every opened fix is checked against its commitment."""
        from cpsedge.field.seal import open_minute

        now = int(now if now is not None else time.time())
        with self._lock:
            req = self._con.execute("SELECT t_from, t_to, status FROM requests WHERE id=? AND device=?",
                                    (rid, device)).fetchone()
            if req is None:
                raise ValueError(f"no request {rid} for this device")
            if req[2] != ("escrow" if source == "escrow" else "pending"):
                return {"id": rid, "status": req[2], "note": "not pending: ignored"}
            m0, m1 = req[0] // 60, req[1] // 60
            sealed = self._con.execute("SELECT t_utc, set_geo, set_cp, iv, ct, commit_h FROM points WHERE device=? "
                                       "AND kind='sealed' AND t_utc>=? AND t_utc<?", (device, m0 * 60, (m1 + 1) * 60)
                                       ).fetchall()
        use = {m: k for m, k in keys.items() if m0 <= m <= m1}
        opened, bad, rows = 0, 0, []
        for t, sg, sc, iv, ct, cm in sealed:
            k = use.get(t // 60)
            if not k:
                continue
            for kk in (k if isinstance(k, list) else [k]):        # escrow may hold several masters
                o = open_minute(kk, device, t // 60, sg, sc, iv, ct, cm)
                if o.ok:
                    break
            if o.ok:
                opened += 1
                rows.append((device, t, o.lat, o.lon, o.acc, o.d, rid, now))
            else:
                bad += 1
        with self._lock, self._con:
            self._con.executemany("INSERT OR REPLACE INTO disclosed VALUES (?,?,?,?,?,?,?,?)", rows)
            self._con.execute("UPDATE requests SET status='done', decided=?, source=?, n_keys=?, n_sealed=?, "
                              "n_opened=?, n_bad=? WHERE id=?", (now, source, len(use), len(sealed), opened, bad, rid))
            self._con.execute("INSERT INTO events VALUES (?,?,?,?,?)",
                              (device, now, "disclosure", f"request={rid} source={source} opened={opened} bad={bad}",
                               now))
        return {"id": rid, "status": "done", "sealed": len(sealed), "opened": opened, "bad": bad}

    def escrow_shares(self, device: str) -> list[tuple]:
        """Every share pair the phone sent (a new pair only if its master key had to be recreated), newest first."""
        with self._lock:
            return self._con.execute("SELECT fp_dpo, share_dpo, fp_ind, share_ind FROM escrow WHERE device=? "
                                     "ORDER BY received DESC", (device,)).fetchall()

    def disclosed(self, device: str) -> list[tuple]:
        with self._lock:
            return self._con.execute("SELECT t_utc, lat, lon, acc, d_home, request_id FROM disclosed WHERE device=? "
                                     "ORDER BY t_utc", (device,)).fetchall()

    def forget(self, device: str) -> dict:
        """Delete everything about one device (consent withdrawn / end of study). Ciphertexts go with it."""
        out = {}
        with self._lock, self._con:
            for t in ("points", "labels", "events", "escrow", "requests", "disclosed", "perf", "devices"):
                out[t] = self._con.execute(f"DELETE FROM {t} WHERE device=?", (device,)).rowcount
        return out

    # ---------------------------------------------------------------- health stats (no coordinates)
    def stats(self, now: Optional[int] = None, gap_s: int = 300) -> list[dict]:
        now = int(now if now is not None else time.time())
        out = []
        with self._lock:
            devs = self._con.execute("SELECT device, name, model, sdk, app_version, schedule, first_seen, last_seen, "
                                     "n_posts FROM devices ORDER BY name, device").fetchall()
            for d in devs:
                dev = d[0]
                ts = [r[0] for r in self._con.execute("SELECT t_utc FROM points WHERE device=? ORDER BY t_utc", (dev,))]
                last = self._con.execute("SELECT battery, charging, acc, provider, in_work FROM points WHERE device=? "
                                         "ORDER BY t_utc DESC LIMIT 1", (dev,)).fetchone()
                accs = [r[0] for r in self._con.execute(
                    "SELECT acc FROM points WHERE device=? AND acc IS NOT NULL AND t_utc>=?", (dev, now - 86400))]
                bat = self._con.execute("SELECT t_utc, battery, charging FROM points WHERE device=? AND battery IS NOT "
                                        "NULL AND t_utc>=? ORDER BY t_utc", (dev, now - 86400)).fetchall()
                nlab = self._con.execute("SELECT COUNT(*), SUM(at_home) FROM labels WHERE device=?", (dev,)).fetchone()
                nev = self._con.execute("SELECT kind, COUNT(*) FROM events WHERE device=? GROUP BY kind",
                                        (dev,)).fetchall()
                msk = self._con.execute("SELECT AVG(masked), SUM(lat IS NOT NULL) FROM points WHERE device=? AND t_utc>=?",
                                        (dev, now - 86400)).fetchone()
                kinds = dict(self._con.execute("SELECT kind, COUNT(*) FROM points WHERE device=? AND t_utc>=? AND "
                                               "kind IS NOT NULL GROUP BY kind", (dev, now - 86400)).fetchall())
                st = self._con.execute("SELECT kind FROM events WHERE device=? AND kind LIKE 'crypto_selftest_%' "
                                       "ORDER BY t_utc DESC LIMIT 1", (dev,)).fetchone()
                esc = self._con.execute("SELECT 1 FROM escrow WHERE device=?", (dev,)).fetchone()
                rq = dict(self._con.execute("SELECT status, COUNT(*) FROM requests WHERE device=? GROUP BY status",
                                            (dev,)).fetchall())
                hsrc = self._con.execute("SELECT home_src FROM points WHERE device=? ORDER BY t_utc DESC LIMIT 1",
                                         (dev,)).fetchone()
                pf = self._con.execute("SELECT freeze_us, seal_us, m6_us, pss_kb FROM perf WHERE device=? AND t_utc>=?",
                                       (dev, now - 86400)).fetchall()
                par = self._con.execute("SELECT detail FROM events WHERE device=? AND kind IN ('m6_pass','m6_burst') "
                                        "ORDER BY t_utc DESC LIMIT 1", (dev,)).fetchone()
                gaps = [b - a for a, b in zip(ts, ts[1:]) if b - a > gap_s]
                mins = {t // 60 for t in ts}                 # a minute can hold two fixes (30 s minimum interval)
                expected = (max(mins) - min(mins) + 1) if mins else 0
                out.append({
                    "device": dev, "name": d[1], "model": d[2], "sdk": d[3], "app_version": d[4], "schedule": d[5],
                    "first_seen": d[6], "last_post_s_ago": now - d[7], "n_posts": d[8],
                    "n_points": len(ts), "last_fix_s_ago": (now - ts[-1]) if ts else None,
                    "points_last_hour": sum(1 for t in ts if t >= now - 3600),
                    "coverage_per_min": (len(mins) / expected) if expected else None,
                    "median_interval_s": statistics.median([b - a for a, b in zip(ts, ts[1:])]) if len(ts) > 1 else None,
                    "gaps_over_5min": len(gaps), "longest_gap_min": (max(gaps) / 60) if gaps else 0.0,
                    "median_acc_m_24h": statistics.median(accs) if accs else None,
                    "battery": last[0] if last else None, "charging": bool(last[1]) if last and last[1] is not None
                    else None, "provider": last[3] if last else None, "in_work_now": last[4] if last else None,
                    "battery_drop_per_h": _drain(bat),
                    "labels": nlab[0], "labels_home": nlab[1] or 0, "events": dict(nev),
                    "masked_frac_24h": msk[0], "with_coords_24h": msk[1] or 0,
                    "home_src": (hsrc[0] if hsrc else None) or "–",
                    "kinds_24h": kinds, "crypto": (st[0].split("_")[-1] if st else None), "escrow": bool(esc),
                    "requests": rq,
                    "perf_24h": _perf_summary(pf, par[0] if par else None),
                })
        return out

    def export_points(self, device: str) -> list[tuple]:
        with self._lock:
            return self._con.execute("SELECT t_utc, lat, lon, acc, in_work, d_home, home_r, masked, home_src, kind, "
                                     "set_geo, set_cp FROM points WHERE device=? ORDER BY t_utc", (device,)).fetchall()

    def export_labels(self, device: str) -> list[tuple]:
        with self._lock:
            return self._con.execute("SELECT t_utc, at_home FROM labels WHERE device=? ORDER BY t_utc",
                                     (device,)).fetchall()

    def close(self):
        self._con.close()


def _perf_summary(rows, last_parity: Optional[str]) -> dict:
    """Dashboard cell of RQ6: medians over the last 24 h (ms per fix, M6 ms, seal ms), peak PSS, last parity."""
    if not rows:
        return {}
    tot = [((a or 0) + (b or 0) + (c or 0)) / 1000 for a, b, c, _ in rows]
    m6 = [c / 1000 for _, _, c, _ in rows if c is not None]
    sl = [b / 1000 for _, b, _, _ in rows if b is not None]
    pss = [d for *_, d in rows if d is not None]
    ok = None
    if last_parity:
        try:
            ok = bool(json.loads(last_parity).get("sets_ok"))
        except (ValueError, AttributeError):
            ok = None
    return {"n": len(rows), "ms_per_fix_median": statistics.median(tot),
            "m6_ms_median": statistics.median(m6) if m6 else None, "seal_ms_median": statistics.median(sl) if sl else None,
            "peak_mb": max(pss) / 1024 if pss else None, "m6_parity_ok": ok}


def _f(v):
    return None if v is None else float(v)


def _privacy_cell(s: dict) -> str:
    k = s.get("kinds_24h") or {}
    if not k:                                         # app v0.1 / v0.2
        return "ẩn " + ("–" if s.get("masked_frac_24h") is None else f"{s['masked_frac_24h']:.0%}")
    cr = {"ok": "mã hoá: tự kiểm OK", "FAIL": "<b>mã hoá: tự kiểm LỖI</b>", None: "mã hoá: chưa tự kiểm"}[s["crypto"]]
    rq = s.get("requests") or {}
    return (f"{k.get('clear', 0)} / {k.get('sealed', 0)} / {k.get('set', 0)}<br><small>{cr} · ký quỹ: "
            f"{'có' if s.get('escrow') else 'chưa'}"
            + (f" · yêu cầu mở: {rq.get('pending', 0)} chờ, {rq.get('done', 0)} đã mở" if rq else "") + "</small>")


def _point_row(dev: str, p: dict, now: int) -> tuple:
    """One stored point. v0.3 records carry a kind; the rules of the design are enforced here too, so a buggy or
    tampered app cannot put coordinates outside work hours or on a possibly-at-home minute into the database."""
    from cpsedge.field.seal import SETS, unb64

    t = int(p["t"])
    if t > now + 300:
        raise ValueError
    kind = p.get("kind")
    base = dict(t=t, acc=None, provider=str(p.get("provider") or ""), battery=_i(p.get("battery")),
                charging=_i(p.get("charging")), in_work=_i(p.get("in_work")),
                home_src=str(p.get("home_src") or "")[:16] or None)
    lat = lon = d_home = home_r = None
    masked = 0
    v3 = dict(kind=None, set_geo=None, set_cp=None, cp_qt=None, cp_qf=None, iv=None, ct=None, commit_h=None)
    if kind is not None:                                       # app v0.3
        kind = str(kind)
        sg, sc = str(p["set_geo"]), str(p["set_cp"])
        if kind not in ("clear", "sealed", "set") or sg not in SETS or sc not in SETS:
            raise ValueError
        has_xy = p.get("lat") is not None or p.get("lon") is not None
        has_ct = p.get("ct") is not None
        w = base["in_work"] == 1
        if kind == "set" and (w or has_xy or has_ct):
            raise ValueError                                   # sets only, and only outside work hours
        if kind == "clear":
            if not w or sg != "false" or has_ct:
                raise ValueError
            lat, lon = float(p["lat"]), float(p["lon"])
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError
            base["acc"] = _f(p.get("acc"))
        if kind == "sealed":
            if not w or has_xy:
                raise ValueError
            iv, ct, cm = str(p["iv"]), str(p["ct"]), str(p["commit"]).lower()
            if len(unb64(iv)) != 12 or not (16 < len(unb64(ct)) <= 1024) or len(cm) != 64:
                raise ValueError
            int(cm, 16)
            v3.update(iv=iv, ct=ct, commit_h=cm)
        v3.update(kind=kind, set_geo=sg, set_cp=sc, cp_qt=_f(p.get("cp_qt")), cp_qf=_f(p.get("cp_qf")))
    else:                                                      # app v0.1 / v0.2
        masked = 1 if p.get("masked", False) else 0
        if not masked:
            lat, lon = float(p["lat"]), float(p["lon"])
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError
        d_home, home_r = _f(p.get("d_home")), _f(p.get("home_r"))
        if d_home is not None and d_home < 0:
            raise ValueError
        base["acc"] = _f(p.get("acc"))
    return (dev, base["t"], lat, lon, base["acc"], base["provider"], base["battery"], base["charging"],
            base["in_work"], now, d_home, home_r, base["home_src"], masked,
            v3["kind"], v3["set_geo"], v3["set_cp"], v3["cp_qt"], v3["cp_qf"], v3["iv"], v3["ct"], v3["commit_h"])


def _i(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return int(v)
    return int(v)


def _drain(rows) -> Optional[float]:
    """Battery % lost per hour over discharging stretches of the last 24 h (None if not enough data)."""
    lost, hours = 0.0, 0.0
    for (t0, b0, c0), (t1, b1, c1) in zip(rows, rows[1:]):
        if c0 or c1 or t1 - t0 > 1800 or b1 > b0:
            continue
        lost += b0 - b1
        hours += (t1 - t0) / 3600
    return (lost / hours) if hours >= 1 else None


# -------------------------------------------------------------------- HTTP
def make_handler(db: FieldDB, token: str, zone: str = "Asia/Ho_Chi_Minh"):
    class H(BaseHTTPRequestHandler):
        server_version = "cpsedge-field/0.3"

        def log_message(self, fmt, *a):  # one short line per request
            print(f"{datetime.now().strftime('%H:%M:%S')} {self.address_string()} {fmt % a}", flush=True)

        def _auth(self, q) -> bool:
            got = self.headers.get("X-Token") or (q.get("token") or [""])[0]
            return bool(token) and got == token

        def _send(self, code: int, body: bytes, ctype: str = "application/json"):
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj):
            self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

        def do_GET(self):
            u = urlparse(self.path)
            q = parse_qs(u.query)
            if u.path == "/v1/health":
                return self._json(200, {"ok": True, "server_time": int(time.time())})
            if not self._auth(q):
                return self._json(401, {"ok": False, "error": "bad token"})
            if u.path == "/v1/devices":
                return self._json(200, db.stats())
            if u.path == "/":
                return self._send(200, dashboard(db.stats(), zone).encode("utf-8"), "text/html")
            return self._json(404, {"ok": False, "error": "not found"})

        def do_POST(self):
            u = urlparse(self.path)
            if u.path != "/v1/ingest":
                return self._json(404, {"ok": False, "error": "not found"})
            if not self._auth(parse_qs(u.query)):
                return self._json(401, {"ok": False, "error": "bad token"})
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0 or n > MAX_BODY:
                return self._json(413, {"ok": False, "error": "empty or too large"})
            try:
                body = json.loads(self.rfile.read(n).decode("utf-8"))
                return self._json(200, db.ingest(body))
            except (ValueError, json.JSONDecodeError) as e:
                return self._json(400, {"ok": False, "error": str(e)})

    return H


def _perf_cell(p: dict) -> str:
    if not p:
        return "<small>– (app &lt; v0.4)</small>"
    par = {True: "khớp", False: "LỆCH", None: "chưa có vòng"}[p.get("m6_parity_ok")]

    def ms(v):
        return "–" if v is None else (f"{v:.2f}" if v < 10 else f"{v:.0f}")
    return (f"{ms(p['ms_per_fix_median'])} ms/điểm<br><small>M6 {ms(p['m6_ms_median'])} ms · seal "
            f"{ms(p['seal_ms_median'])} ms · RAM đỉnh {ms(p['peak_mb'])} MB · M6 {par} · n={p['n']}</small>")


def dashboard(stats: list[dict], zone: str = "Asia/Ho_Chi_Minh") -> str:
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(zone)
    except Exception:
        tz = timezone(timedelta(hours=7))

    def ago(s):
        if s is None:
            return "–"
        return f"{s // 60} phút" if s < 3600 else f"{s / 3600:.1f} giờ"

    def num(v, fmt="{:.0f}"):
        return "–" if v is None else fmt.format(v)

    rows = []
    for s in stats:
        stale = s["last_fix_s_ago"] is None or s["last_fix_s_ago"] > 900
        cls = ' class="bad"' if stale else ""
        rows.append(
            f"<tr{cls}><td>{html.escape(s['name'] or '')}<br><small>{html.escape(s['device'][:8])} · "
            f"{html.escape(s['model'] or '')} · API {s['sdk'] or '–'} · v{html.escape(s['app_version'] or '')}</small></td>"
            f"<td>{ago(s['last_fix_s_ago'])}</td><td>{ago(s['last_post_s_ago'])}</td>"
            f"<td>{s['n_points']}</td><td>{s['points_last_hour']}</td>"
            f"<td>{num(s['coverage_per_min'], '{:.0%}')}</td><td>{num(s['median_interval_s'])} s</td>"
            f"<td>{s['gaps_over_5min']} / {num(s['longest_gap_min'], '{:.0f}')} phút</td>"
            f"<td>{num(s['median_acc_m_24h'])} m</td>"
            f"<td>{num(s['battery'])}%{' ⚡' if s['charging'] else ''}<br>"
            f"<small>{num(s['battery_drop_per_h'], '{:.1f}')} %/giờ</small></td>"
            f"<td>{'giờ làm' if s['in_work_now'] else 'ngoài giờ' if s['in_work_now'] is not None else '–'}"
            f"<br><small>{html.escape(s['schedule'] or '')}</small></td>"
            f"<td>{s['labels']} ({s['labels_home']} ở nhà)</td>"
            f"<td>{_privacy_cell(s)}<br><small>nhà: {html.escape(str(s['home_src']))}</small></td>"
            f"<td>{_perf_cell(s.get('perf_24h') or {})}</td>"
            f"<td><small>{html.escape(', '.join(f'{k} {v}' for k, v in sorted(s['events'].items())))}</small></td></tr>")
    now = datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S")
    return f"""<!DOCTYPE html><html lang="vi"><head><meta charset="utf-8"><meta http-equiv="refresh" content="60">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>CPS-Edge field test</title>
<style>body{{font:14px system-ui,sans-serif;margin:16px;color:#222}}table{{border-collapse:collapse;width:100%}}
th,td{{border-bottom:1px solid #ddd;padding:6px 8px;text-align:left;vertical-align:top}}th{{background:#f4f4f4}}
tr.bad td{{background:#fdecea}}small{{color:#666}}</style></head><body>
<h2>CPS-Edge · thử nghiệm thực địa</h2><p>{len(stats)} điện thoại · cập nhật {now} · trang tự làm mới mỗi 60 giây.
Hàng đỏ: không có điểm GPS mới trong 15 phút. Trang này không hiển thị tọa độ.</p>
<table><tr><th>Điện thoại</th><th>Điểm GPS cuối</th><th>Lần gửi cuối</th><th>Tổng điểm</th><th>Điểm / giờ qua</th>
<th>Phủ theo phút</th><th>Nhịp lấy điểm (trung vị)</th><th>Khoảng trống &gt;5 phút / dài nhất</th><th>Sai số GPS</th>
<th>Pin</th><th>Lịch làm giả lập</th><th>Nhãn tự báo</th><th>Bản ghi 24 giờ (rõ / mã / chỉ tập)</th>
<th>Chi phí trên máy (RQ6, 24 giờ)</th><th>Sự kiện</th></tr>{''.join(rows)}</table></body></html>"""


def serve(db_path: str, token: str, host: str = "0.0.0.0", port: int = 8000, zone: str = "Asia/Ho_Chi_Minh"):
    if not token or len(token) < 8:
        raise ValueError("use a token of at least 8 characters (--token)")
    db = FieldDB(db_path)
    httpd = ThreadingHTTPServer((host, port), make_handler(db, token, zone))
    print(f"field server on http://{host}:{port}  db={db_path}  (Ctrl+C to stop)", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        db.close()


__all__ = ["FieldDB", "make_handler", "dashboard", "serve"]
