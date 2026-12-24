# CPS-Edge — Pre-registration v1.0, Addendum RQ6 (service latency, enforcement S1–S13, device cost, H6)

*Drafted 2026-11-28, thresholds fixed 2026-12-01. Frozen with `scripts/freeze.py --addendum rq6` (writes
`configs/FROZEN_rq6.sha256`) **before the first confirmatory RQ6 run and before any participant installs the app**.
Nothing here changes RQ1–RQ5.*

## 1. Status

PREREG v1.0 leaves the H6 thresholds as **[CHECK]** and fixes RQ6 only as "service mode; W2 load for 50/200/1000
owners; intervals {15 m, 1 h, 24 h, 7 d}; rules {2, 8, 32}; arms FROZEN, FRESH-VETO, BDD; phone: app v2 (D1, §7.4)".
This addendum fixes the implementation, the measurements and the H6 decision rule. Recorded as row **A6** of
`configs/DEVIATIONS.md` (§8).

**What was seen before freezing (disclosed in the paper).** (i) Service smoke runs only (5 owners, 2 days, 10
requests per cell): S1–S13 13/13; p95 e2e for 24 h intervals 245–315 ms across arms. (ii) On the phone, one
"Đo M6 nhanh" burst on the researcher's own phone (Samsung SM-A256E, API 36): sets equal to the lab's, inference
median 280 µs, p95 483 µs per row, peak PSS 84 MB. No participant data and no full-day phone measurement existed.
The thresholds of §6 were therefore set **after** these smoke numbers and are taken from external references, not
fitted to them (§6).

## 2. Service mode (spec 01, spec 06 §M15)

- `src/cpsedge/service/`: the PEP (M15) behind tokens; FastAPI app whose routes are exactly `core.ROUTES`
  (OpenAPI = the route list of S2). Principals come only from the token (consumer / owner / admin). Records are
  reached only through `POST /v1/read` → PEP → PDP (M13) → record store opened with role `pdp`.
- Clock: the confirmatory runs use the request clock (`t_access` in the body) so every run replays exactly;
  production uses the wall clock.

## 3. Enforcement tests S1–S13 (spec 09 §9.3, key `rq6.sec.pass`)

Run on the paper's running example through the HTTP app (FastAPI TestClient): one row per case in `security.csv`
(id, title, passed, evidence). `rq6.sec.pass` = all 13 pass. Two sub-cases of S11 (`conflicted`, `accessMinute`
boundary) are covered by the module tests (`tests/test_pep.py`), not through the service; this is stated in the
evidence column.

## 4. Latency grid

- **World (copies of real owners, latency only; chosen 2026-11-28):** N owners, each a copy of one of the 34
  confirmatory ExtraSensory owners: clone k takes the real frozen ACI sets and scores of base owner k mod 34
  (`data/annotations/aci`), day by day at the same **local** minute of day, starting one base day later on every
  round over the bases (`clones.tsv` lists clone → base → shift). Base sampling gaps ≤ 10 min are filled with the
  previous set of that day (sensor dropouts); longer gaps stay gaps, so n_records per request follows the real
  record density and is logged. 8 days per owner; policy of n rules per owner (n − 1 permit windows on working
  days + "never at home"). No dataset has 1000 real owners with per-minute location and atHome labels, so the
  1000-owner load is necessarily made of copies; StudentLife (~48 students) is not used (**deviation** from spec 08
  §M18.4 "StudentLife for scale"; reason: it would also need copying to reach 1000, and the copies of the
  confirmatory owners keep the real distribution of {true} / {false} / {true, false} sets that drives latency).
- **Grid:** loads {50, 200, 1000} × intervals {15 m, 1 h, 24 h, 7 d} × rules {2, 8, 32} × arms {FROZEN, FRESH-VETO,
  BDD}; 200 requests per cell (+3 warm-up, discarded), drawn with seed 20261106; t_access = interval end + 5 min;
  consumer supervisor; sequential requests (no concurrency).
- **Per request (`latency.csv`):** e2e_ms (read + close as the consumer sees it), pdp_ms (M13 decide, inside the
  PDP), n_records, timeouts (solver), veto_ms (FRESH-VETO), smt_calls, distinct_keys, cache_hit.
- **Summary (`latency_summary.csv`):** p50 / p95 / p99 / max of e2e_ms, p50 / p95 of pdp_ms, timeouts per cell.

## 5. Device cost (phone)

- App v0.4.0 runs M6 on the phone with **ONNX Runtime Mobile**: the HistGradientBoosting model of one confirmatory
  owner (fit and calibrated exactly as in RQ1–RQ3: `hgb_select`, ACI γ 0.005, ε {0.01, 0.05}) is exported by
  `predsvc/onnx_export.py` (own TreeEnsembleClassifier writer, double input; skl2onnx is not used because its HGB
  converter fails on the installed scikit-learn); parity on the lab machine: max |p_ONNX − p_sklearn| ≤ 1e-5 and the ACI sets from ONNX scores equal the
  frozen sets (0 differences); on the phone: the set hash of every replay pass equals the lab's.
- **Owner of the phone model (fixed rule, applied before any cost number):** the first owner in the order of
  `configs/confirm_owners.txt` whose `hgb_select` model is HGB and whose export passes parity at the level of the
  sets. Result: **`es_0a986513`** (619 test rows, 205 features, max |Δp| 7.7e-8, 0 set differences). Skipped:
  `es_00eabed2` (selected model is logistic regression) and `es_098a72a5` (max |Δp| 8.6e-8 but 4 sets differ,
  because p lies on a quantile threshold: parity must be checked on the sets, not only on p).
- **Workload measured:** every GPS fix runs one M6 step (ONNX inference + ACI) on the next replayed ExtraSensory
  feature row, plus the v0.3 freezing and, for sealed fixes, AES-GCM sealing. **Limitation (stated in the paper):**
  the phone does not compute ExtraSensory features from its own sensors; field decisions keep the GPS freezing.
- `phone.csv` per device: ms_per_min_median / p95 / max, m6_ms, freeze_ms, seal_ms, peak_mb (PSS), ann_bytes_mean,
  upload_bytes_per_point, battery_pct_per_h, M6 parity, last burst. A device counts as measured with ≥ 1440 minutes.

## 6. H6 and decision rule (confirmatory)

**H6.** The service meets the latency budget and the device meets the cost budget.

- **Service:** primary cell FROZEN, interval 24 h, client HTTP. H6 (service) *holds* if the p95 of e2e_ms is
  ≤ **1000 ms** in **every** (load, rules) cell; otherwise it *fails*. FRESH-VETO and BDD are reported
  beside it (not part of the decision).
- **Device:** *holds* if, on every measured phone, ms_per_min_median ≤ **600 ms** and
  peak_mb ≤ **128 MB**, with M6 parity OK. **No measured phone → the "on-device" claim is removed**
  (spec 08 §M18.4), whatever the service result.
- **Sources of the thresholds.** 1000 ms: the 1 s limit for a response that keeps the user's flow of thought
  (Nielsen, *Usability Engineering*, 1993, ch. 5). 600 ms per minute: 1 % of the app's 60 s sampling period, i.e.
  the M6 + freezing + sealing work of one minute must take at most 1 % of that minute. 128 MB: peak PSS of the whole
  app, the smallest per-app heap class (`ActivityManager.getMemoryClass()`) on current Android phones.
- **Measured phones.** Every phone with ≥ 1440 minutes of perf rows counts, the researcher's own phones included;
  they are reported separately (device name prefix `PI-`) and the decision is also given on participants' phones
  only.
- `rq6.sec.pass` is reported with H6; a failed S-case is reported as failed (PREREG v1.0 §8).

## 7. Frozen files of this addendum (`configs/FROZEN_rq6.sha256`)

`configs/rq6/confirm.yaml`, this file, `src/cpsedge/service/*.py`, `src/cpsedge/harness/rq6.py`,
`src/cpsedge/field/phone.py`, `src/cpsedge/predsvc/onnx_export.py`, `M6Phone.kt` and `m6_meta.json` of the app (when
they are in the repository).

## 8. Row for `configs/DEVIATIONS.md`

```
| A6 | 2026-12-01 | Yes (H6) | RQ6 addendum frozen before the first confirmatory RQ6 run: configs/PREREG_RQ6_addendum.md and configs/FROZEN_rq6.sha256. Fixes the H6 thresholds left [CHECK] in PREREG v1.0 §3 (p95 e2e for 24 h intervals, FROZEN, every load x rules cell <= 1000 ms; phone median <= 600 ms/min and peak <= 128 MB with M6 parity). Copies of the 34 confirmatory owners' real frozen sets replace StudentLife for the 50/200/1000-owner loads. Phone M6 runs ONNX Runtime Mobile on replayed ExtraSensory feature rows of es_0a986513 (sensor features are not computed on the phone). Thresholds set after service smoke runs and one phone burst, from external references. |
```
