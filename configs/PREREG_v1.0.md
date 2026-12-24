# CPS-Edge — Pre-registration v1.0

*Freeze the Evidence: … (IEEE TDSC submission). Draft 2026-11-21, to be frozen before any confirmatory run (spec 08 §M18.5).*

Items marked **** must be confirmed against the paper (Table 4, H1–H6 wording) before freezing.
After freezing: `configs/`, `placeholders.csv` and this file go into `configs/FROZEN.sha256`; every later change goes to §9 *Deviations*, with its date and reason.

---

## 1. Status

|                |                                                                                                                                                                                                                                                                                                                                                                                                         |
| -------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Phase          | B (pilot) done, GO decision in `results/pilot/decision.md`. This document opens phase C (confirmatory).                                                                                                                                                                                                                                                                                               |
| Code           | git commit recorded in the header of `configs/FROZEN.sha256` (written by `scripts/freeze.py`); `cpsedge` version 0.2.0                                                                                                                                                                                                                                                                            |
| Configs frozen | every file listed in `configs/FROZEN.sha256`: `configs/**/*.yaml` (incl. `rq1/confirm*.yaml`, `rq2/confirm.yaml`, `rq3/confirm.yaml`, `rq4/confirm.yaml`), `configs/confirm_owners.txt`, `configs/*.md`, `bench/templates/**`, `bench/sensitivity/**`, `schema/*.yaml`, `placeholders.csv` if present. Checked before every confirmatory run with `scripts/freeze.py --check` |
| Seeds          | `common.seed` (unchanged since the pilot); LLM seeds 0, 1, 2                                                                                                                                                                                                                                                                                                                                          |

## 2. Data and units

- **Dataset (RQ1–RQ5):** ExtraSensory only. Owners with `included == 1` in `results/data/owners.csv` (rule: `n_cal_protected ≥ 100`, written before the pilot; 15 of 60 excluded, reasons listed in the file).
- **Pilot separation:** the 10 pilot owners (`configs/pilot_owners.txt`) and their days are **not** in the confirmatory set.
- **Confirmatory set:**  **34 owners, 268 owner-days** , listed in `configs/confirm_owners.txt`. One further included owner (es_cda3bbf7) is excluded because it has no test minutes: its calibration part reaches the end of its 4 days (it also has no valid coordinates). Rule, fixed before any confirmatory result: an owner with 0 test minutes contributes no records and is excluded and reported. Five owners have short test parts (40–281 min); they are kept.
- **Unit of analysis:** the owner (RQ5: template and writer). Minutes of one owner are dependent: no per-minute Bernoulli tests, no "3/n" rule on minutes.
- **StudentLife:** only for the RQ6 scale test, never for RQ1–RQ5 claims.
- **Field data** (Android app, §7.4): feasibility evidence for RQ6 only. Not pooled with ExtraSensory results.

## 3. Hypotheses

|    | Hypothesis                                                                                            | Primary endpoint                                                           | Criterion (default; may change only before confirmatory data are seen)                                                                                                                                                                                                                                                                                                                             |
| -- | ----------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| H1 | Frozen evidence bounds exposure by the leak set L under every workload, including repeats             | releases outside L for FROZEN and FRESH-VETO; EXR_H; EXR_{P*} under W3     | outside_L = 0 for every (owner, workload); EXR_H ≤ ε_home + C/\|H\| Refuted if any release outside L for FROZEN or FRESH-VETO (bug or assumption failure), or REFRESH-ROLL exposure on the fixed cohort below 1.5× FROZEN at 6-hourly recalibration (paper Table 4) |
| H2 | ACI keeps protected-class coverage near 1 − ε per owner, where split conformal does not under shift | per-owner coverage of the protected class                                  | Refuted if median per-owner coverage of the protected class is below 0.97, or fewer than 75 % of owners are at 0.95 or above (paper Table 4) |
| H3 | At equal realised leak, frozen sets with the exact evaluator give higher return than the baselines    | return rate at matched leak (ε / τ curves)                               | Refuted if a tuned or geofence baseline returns more allowed records at equal or lower EXR_{P*} for most owners; paired permutation test by owner, Holm within RQ3 (paper Table 4) |
| H4 | Gap shaping limits inference from timing                                                              | AUC of the two attackers                                                   | Refuted if shaping gives no reduction of attacker AUC at any tested cost (paper Table 4) |
| H5 | LLM-assisted authoring with checks yields policies that match the writer's intent                     | RQ5 metrics per spec 08 (v0.2)                                             | Refuted if probes give no reduction of accepted over-permissive policies (paper Table 4) |
| H6 | The service meets latency and the device meets cost                                                   | p95 latency for 24 h intervals at the same budget; phone ms/min, MB, bytes | Refuted if server p95 for 24-hour requests at FROZEN (W2, 50 owners) exceeds 100 ms, or phone cost is prohibitive: median > 600 ms per minute of data (1 % of the 60 s period) or peak memory > 100 MB. Budget fixed before any RQ6 measurement (the pilot did not measure service latency); without a real-phone measurement the on-device claim is removed (spec 08 §M18.4) |

## 4. Fixed parameters (from the pilot, frozen)

**Evidence (M6).**

- Protected attribute `atHome`. ε_home: true 0.01, false 0.05.
- ACI with γ = 0.005 (D4).
- The roll state is the ACI state at the latest 6 h boundary, anchored at the first annotated minute (X4).
- Theorem 4(b) is replaced by the ACI long-run bound \|L\|/\|H\| ≤ ε + C/\|H\|, with C ≈ 200 for γ = 0.005 (D5).

**Other evidence sources.**

- GEOFENCE: acc 50 m as the main setting; sensitivity at 20/100/200 m.
- GEOFENCE-CP: Mondrian on distance.
- THR-TUNED: smallest τ on {0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 0.99} with calibration leak ≤ ε_true (X8).

**RQ1** (`configs/rq1/confirm.yaml`).

- Arms: REQ, REQ-X, ARGMAX, ARGMAX-X, STRICT, REFRESH-ROLL, REFRESH-RAND, THR-TUNED, GEOFENCE, GEOFENCE-CP, KLEENE, PARTIAL, BDD, FROZEN, FRESH-VETO.
- LLM arm: separate configs, one model per run (X9).
- Workloads: W1, W3a–e. Repeats R ∈ {1, 5, 20, 100}. Outages: W3c adversarial, otherwise none.
- `owner_answers: none`; gold templates G-01–G-06.
- FRESH-VETO respects testimony and attested evidence (decision B).
- Repeat variants are grouped by accessMinute cell (X2).

**RQ2** (`configs/rq2/confirm.yaml`, spec 08 §M18.4).

- Methods: marginal, mondrian, mondrian_geo, aci, rolling.
- Scenarios: chrono, early, xuser.
- ε_home ∈ {0.005, 0.01, 0.05}; attributes `atHome` and `inMeeting`.

**RQ3** (`configs/rq3/confirm.yaml`).

- Arms: FROZEN, THR-TUNED, GEOFENCE, GEOFENCE-CP, KLEENE, PARTIAL, BDD, FRESH-VETO.
- Workload W2; acquisition ALL, MIN, COST.
- η_test ∈ {0, 0.05, 0.10}; budgets B ∈ {∞, 5, 2} per day, with a daily digest; θ = 3600 s.
- Curves: ε_home ∈ {0.005, 0.01, 0.02, 0.05} for FROZEN and GEOFENCE-CP, and the τ grid above for THR-TUNED.

**RQ4.**

- g ∈ {0, 15, 30, 60}, ρ ∈ {0, 0.02, 0.05, 0.1}; workloads W2 and W3a; arm FROZEN.
- Attackers: `final_gap` and `transcript`.

**RQ5.** As spec 08 (v0.2): pipelines, models (local Ollama models, listed at freeze), k, p, strategy, η, δ, splits, `gold_removed`.

**RQ6.**

- Service mode; W2 load for 50/200/1000 owners.
- Interval lengths {15 m, 1 h, 24 h, 7 d}; rules {2, 8, 32}; arms FROZEN, FRESH-VETO, BDD.
- Phone: app v2 (D1, §7.4).

## 5. Analysis plan (spec 08 §M18.2, unchanged)

- **Per-owner estimates.** Report the distribution (median, quartiles, worst decile), with n owners, n owner-days and n protected minutes behind each number.
- **Confidence intervals.** Cluster bootstrap by owner (2,000 resamples) for owner means. Block bootstrap by owner-day for pooled rates.
- **Zero events** (e.g. no release outside L). Report n owners and n days, plus an exact one-sided bound on the share of owners with ≥ 1 event. No bootstrap on empty cells.
- **Coverage.** Kupiec and Christoffersen backtests per owner, Holm across owners, and the distribution of run lengths. These are diagnostics only.
- **Two exposure denominators.** EXR_H (bounded) and EXR_req (unbounded). Never write "EXR ≤ ε" for EXR_req.
- **Comparisons.** Paired permutation test by owner (primary), Holm within each RQ. Matched leak and matched return are read from the ε / τ curves.
- **LLM.** 3 seeds × 2 models; mean ± sd. Decisions come from the cache: the first stored answer per (model, seed, prompt) (X9).
- **Paper numbers.** Only via `cpsedge paper-numbers` (`numbers.tex` + provenance). Gate: `check_placeholders --mode submission`.

## 6. Mandatory checks (stop the run if violated)

- `THEOREM4_VIOLATION`: for FROZEN, FRESH-VETO, THR-TUNED, GEOFENCE and GEOFENCE-CP, exposure ⊆ the arm's own L in every (owner, workload).
- For FRESH-VETO, releases ⊆ FROZEN releases.
- Stress cells with false testimony are exempt and reported in `stress.csv` only.
- REFRESH arms: exposure ⊆ ∪_j L(κ_j).
- Contract checks as in `contract_checks.csv`. Every result must be traceable to a bundle (zip, MANIFEST, `config_sha256`).

## 7. Secondary and sensitivity analyses (not confirmatory claims)

1. **Policy-independent evidence error.** \|L\|/\|H_all\| for each evidence method (`evidence_L.csv`), an upper bound on exposure under any "deny at home" policy (X6-i).
2. **W3-home.** Template G-H0 (`bench/sensitivity/`) for every owner, W3a–e rebuilt, RQ1 rerun with all arms (X6-ii).
3. **R8.** A W3b variant with repeats spread over the whole trace (tests A3 across the trace). Reported next to W3b.
4. **Field pilot (Android).** App v0.3.0 (X7): the phone learns home, freezes GEOFENCE and GEOFENCE-CP sets for every fix and uploads them; coordinates leave the phone in clear only in work hours when clearly away from home, are sealed (owner-held keys, opened per minute with consent or 2-of-2 escrow) in work hours otherwise, and are never uploaded outside work hours. Decisions go through M10 + M13 on the uploaded sets, with a hand-written cross-check (0 mismatches required). Data from app v0.1.x/v0.2.x are test data and are not analysed. It supplies the RQ6 phone numbers (sealing cost per fix, bytes per record); without real-phone measurements the on-device claim is removed (spec 08 §M18.4).
5. **LLM arm** as a decision maker (RQ1 only, X9).

## 8. Decision rules after the confirmatory run

- A failed hypothesis is reported as failed. No arm, owner or day is dropped after seeing confirmatory data.
- If H6 has no real-phone measurement, the on-device claim is removed.
- Submit to TDSC only if the contribution is clear from the confirmatory results (phase D).

## 9. Deviations and decisions so far (pilot)

| Id  | Date       | Item                                                                                                                                                                                                                                                                                                                 |
| --- | ---------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| D4  | pilot      | ACI γ = 0.005 as the main calibration method                                                                                                                                                                                                                                                                        |
| D5  | pilot      | Exchangeability fails on real traces; Theorem 4(b) is replaced by the ACI long-run bound (C ≈ 200 at γ = 0.005)                                                                                                                                                                                                    |
| X1  | pilot      | [as in the current `configs/PREREG.md`]                                                                                                                                                                                                                                                                            |
| X2  | pilot      | FROZEN repeat variants are grouped by accessMinute cell (G-06 false alarm)                                                                                                                                                                                                                                           |
| X3  | pilot      | [items 1–4 as in the current `configs/PREREG.md`]                                                                                                                                                                                                                                                                 |
| X4  | pilot      | REFRESH-ROLL/RAND added; FRESH-VETO uses the roll state; the veto respects testimony and attested evidence (decision B; FRESH-VETO utility 0.784 → 0.967)                                                                                                                                                           |
| X5  | 2026-11-20 | GEOFENCE learned the wrong centre for es_78a91a4e (two near-equal night clusters ~165 km apart; coverage 0.017). Rule kept; counted as a GEOFENCE failure. GEOFENCE-CP covers 0.996                                                                                                                                  |
| X6  | 2026-11-20 | (i) \|L\|/\|H_all\| per evidence method; (ii) W3-home with G-H0. Pilot: W3a exposure = \|L\| for every frozen arm, none outside L (GEOFENCE 3860 = 33.7 %, FROZEN 120 = 1.05 %, GEOFENCE-CP 25 = 0.22 %)                                                                                                             |
| X7 | 2026-11-21, revised 2026-11-25 | Field test (secondary, §7.4). App v0.1.x uploaded raw GPS; its data are test data only (database deleted 2026-11-23). From app v0.3.0 the phone freezes, for every fix, two sets for atHome (GEOFENCE with a home model learned on the phone; GEOFENCE-CP calibrated online on the owner's earlier self-reports) and uploads: outside work hours, the sets only (no coordinates in any form); in work hours with set_geo = {false}, accuracy ≤ 100 m and d − acc > r + 100 m, the sets and the coordinates; otherwise, the sets, an AES-256-GCM ciphertext of the fix and a hiding SHA-256 commitment. Keys: day key = HKDF(master, day), minute key = HKDF(day key, minute); only the phone holds the master key (Android Keystore). A sealed minute is opened only (a) when the owner approves a logged request on the phone, which then sends the keys of exactly those minutes, or (b) by 2-of-2 escrow (DPO + independent party, RSA-OAEP shares). The server enforces the upload rule and verifies every opened fix against its commitment. Remaining deviation from D1: coordinates of fixes clearly away from home in work hours are uploaded in clear. Written consent; `store/field.sqlite` gitignored on the lab machine; Cloudflare tunnel (TLS); database, escrow shares and field bundles deleted after the study (deleting the master and the shares makes every ciphertext unreadable). The app warns when a self-report contradicts the current fix. |
| X8  | 2026-11-20 | THR-TUNED definition (§4). Pilot: \|L_threshold\| = 293 (2.56 %) vs 120; es_b09e373f test leak 19.6 %                                                                                                                                                                                                               |
| X9  | 2026-11-20 | LLM arm on Ollama. One model per run (VRAM). Minutes in the prompt are the first minute of their cell; attributes unused by the policy are left out. Parallel serving is not deterministic, so decisions come from the cache. Pilot W3a outside L: qwen2.5:32b 104 ± 66, gpt-oss:20b 734 ± 42, FROZEN 0            |
| X10 | 2026-11-21 | Field: a network-provider fix 986 m away (reported acc 228–406 m) made GEOFENCE release 3 at-home minutes. GEOFENCE-CP withheld them. The baseline rule is unchanged; from app v0.3.0, fixes with acc > 100 m get the set {true, false} for both GEOFENCE and GEOFENCE-CP on the phone and are sealed in work hours |
