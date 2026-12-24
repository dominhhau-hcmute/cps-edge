# CPS-Edge — Pre-registration log

Decisions recorded **before** seeing any effect result. Spec 08 §M18.5: after the
pilot this file, `configs/`, `placeholders.csv` and the spec are frozen
(`configs/FROZEN.sha256`); later changes go to **Deviations** with a reason.

## Decisions

### D1 — Truth labels from ExtraSensory (2026-11-13, before any M6 run)

**Observed on the download** (`results/data/owners.csv`, M3 v0.1.0, 60 participants,
363,688 minutes after de-duplication):

- ExtraSensory label values are 0/1; NaN almost never occurs for `LOC_home`.
- 48,580 minutes (13.4 %) have **no positive label at all**: they are unlabelled minutes
  encoded as all-zero, not observations of "not at home".
- Of the minutes with `LOC_home = 0` that do carry some label, **39.4 %** (66,169) have
  no other location label (only posture/activity labels such as SITTING): a weak negative.

**Decision.**

1. A minute with no positive label gets `null` for every label (always).
2. **Primary mode — strict location negatives:** `atHome = false` (and `atWork = false`)
   only when another location label of that minute is 1 (`LOCATION_LABELS` in
   `src/cpsedge/datasets/extrasensory.py`); otherwise `null`. Set in
   `configs/common.yaml: label_policy.strict_location_negative: true`.
3. **Sensitivity mode — lenient:** every 0 counts as false
   (`cpsedge data prepare --dataset extrasensory --lenient-negative --data data_lenient --results results/data_lenient`).
   Key results are reported for both modes.

**What it affects.** Training labels of the classifier, calibration and coverage of the
`false` class, and utility (release rate of permitted records). It does **not** affect the
exposure metrics (EXR_H, |L|, Theorem 4 checks) nor the coverage of the protected class,
which count `atHome = true` minutes only. Eligibility is unchanged (45/60 owners in both modes).

**Threat to validity, to be reported.** Strict mode keeps negatives only where a location was
reported, which can be a non-representative subset (e.g. more daytime, out-of-home contexts).
Report the hour-of-day and weekday distribution of labelled vs all minutes per owner.

### D2 — Score-model selection inside the train part (2026-11-14)

**Rule.** The default score model is `hgb_select` (`cpsedge device calibrate`, `src/cpsedge/predsvc/model.py`):

1. Inside the TRAIN part only, the last train day is the inner validation day (the first
   `buffer_min` minutes after the cut are dropped); the earlier train days fit. With a single
   train day, its last 25 % validates.
2. Every entry of the fixed grid `SELECT_GRID` is fit on the inner-fit rows and scored by
   log-loss (probabilities clipped to [1e-6, 1 - 1e-6]) on the inner validation day. Grid,
   strongest to weakest regularisation: `hgb_r4`, `hgb_r3`, `logreg`, `hgb_r2`, `hgb_r1`
   (`hgb_r1` = the earlier fixed HGB). Ties go to the earlier (more regularised) entry.
3. The chosen entry is refit on the whole train part and frozen; the calibration part is used
   only for the conformal quantiles. No choice ever uses calibration or test rows (R09).
   If the inner split cannot be validated, `hgb_r4` is used and recorded.
4. The grid, the criterion and the inner split are not changed after this entry; any change
   goes to Deviations.

**Why log-loss.** Saturated probabilities (0/1) that are wrong are the failure seen in the
exploratory run (Deviation X1); log-loss penalises exactly that, without looking at coverage.

### D3 — Pilot owners (2026-11-14, before any `hgb_select` run)

**Rule** (`cpsedge pilot select`, `src/cpsedge/harness/pilot.py`), using `results/data/owners.csv`
data properties only, never a coverage or effect result:

1. eligible = `included == 1` AND `n_days >= 7` AND `n_cal_protected >= 200`;
2. pilot = 10 owners drawn without replacement from the eligible list sorted by owner id,
   with `numpy.random.default_rng(20261106).choice` (the seed of `configs/common.yaml`), then sorted;
3. the result is written once to `configs/pilot_owners.txt` together with the rule, the
   sha256 of `owners.csv` and the time of the draw; the command refuses to redraw an existing
   file (`--force` only with a Deviation);
4. no owner is added or removed afterwards because of a pilot result (e.g. low coverage).

**Use.** Pilot runs (`cpsedge device calibrate --owners-file configs/pilot_owners.txt`) inform the
go/no-go decision of spec 08 §M18.6. Pilot owners are excluded from every confirmatory analysis.
The confirmatory set is the remaining eligible and included owners; owners with fewer than
7 days are reported separately as in spec 04 §M6.2.

### D4 — Primary calibration method: ACI, gamma = 0.005 (proposed and approved 2026-11-14)

> Status: **APPROVED by the supervisor on 2026-11-14**, before any confirmatory run.
> Proposed in commit "PREREG D4 proposed" the same day; this status line is the only change since.
> Configured in `configs/common.yaml` (`conformal.method: aci`, `aci_gamma: 0.005`, `label_delay_min: 60`).

**Pilot evidence** (10 pilot owners of D3, model rule D2, labels D1; result bundles
`results/bundles/20261114T13*-v0.1.0-m6calib-*-pilot`, protected class `atHome = true`, eps 0.01):

| method            | pooled coverage | owners with 95 % CI below 0.99 | median frac_full_domain | longest miss run |
| ----------------- | --------------- | ------------------------------ | ----------------------- | ---------------- |
| Mondrian (static) | 0.9726          | 3                              | 0.226                   | 237 min          |
| ACI gamma 0.001   | 0.9895          | 2                              | 0.411                   | 74 min           |
| ACI gamma 0.005   | 0.9895          | 2                              | 0.261                   | 66 min           |
| ACI gamma 0.01    | 0.9893          | 2                              | 0.271                   | 66 min           |
| rolling 6 h       | 0.9759          | 1                              | 0.027                   | 210 min          |

Diagnosis (`scripts/diagnose_coverage.py`): static Mondrian misses come from day-to-day shift,
in two forms — (A) a rare episode missed for hours with confident scores and a sensor group
absent (es_b09e373f, 264 consecutive minutes), (B) small shifts of scores around the threshold.

**Rule.** Among the spec grid gamma in {0.001, 0.005, 0.01}, take the gamma with the lowest median
`frac_full_domain` among those whose pooled protected-class coverage is not significantly below
0.99 (one-sided exact binomial test, 5 %). All three pass; **gamma = 0.005** is chosen.

**Decision (proposed).**

1. The record sets of the FROZEN arm (and of every arm using "frozen Mondrian" evidence in
   spec 07 §7.1) are produced by `aci` with gamma = 0.005, label delay 60 min
   (`configs/common.yaml`), starting from the Mondrian calibration of D2. Sets stay frozen at
   write time; an update only affects later records (`test_forward_only`).
2. Static Mondrian, ACI with gamma 0.001 / 0.01, and rolling are reported in RQ2 as comparisons,
   on the confirmatory owners, all of them.
3. Paper, §V: the expectation bound of Theorem 4 is stated under Assumption 4 (exchangeability),
   which the pilot shows does not hold across days. The paper must (a) report this, (b) state the
   guarantee that holds for ACI-produced frozen sets (long-run average miss rate under arbitrary
   shift) and how Theorem 4 / Corollary 1 read with it, (c) report the miss-run length, which the
   pilot shows is bounded by about the label delay. Wording to be agreed with the supervisor.
4. Unchanged: pilot owners (D3) are excluded from every confirmatory analysis.

## Deviations

### X1 — Exploratory full-sample coverage run before choosing pilot owners (2026-11-14)

**What happened.** `cpsedge device calibrate --method mondrian` (model `hgb`, fixed
hyper-parameters, PREREG D1 labels) was run on all 45 included owners before the pilot
owners were designated (spec 08 §M18.5 asks for a pilot set disjoint from the confirmatory set,
with design decisions made before the confirmatory data are seen).

**What it showed.** Protected-class coverage: 10/43 evaluated owners with the 95 % CI entirely
below 0.99 (worst 0.804); many q_hat at exactly 0 or 1 (saturated probabilities), giving either
near-singleton sets with misses or near-full-domain sets (4 owners with frac_full_domain >= 0.96).

**Consequences and safeguards.**

- Every confirmatory owner has been seen once in this exploratory run. This is reported in the paper.
- The only design change made after it is D2, whose choice rule uses train rows only and was fixed
  without tuning on the observed coverage; its grid and criterion are frozen by D2 (4).
- Pilot owners are drawn by the rule in D3 (to be written before the next run) and excluded from
  the confirmatory analysis as the spec requires.
- As an extra check that does not depend on the owners already seen, the `xuser` scenario
  (leave-one-owner-out, spec 04 §M6.5) is reported alongside.

## D5 — Pilot decision: GO (2026-11-16)

- **Decision:** GO to B3. Recorded in `results/pilot/decision.md`.
- **Evidence:** bundles `20261116T203055-v0.1.0-m6calib-aci-g0.005-hgb_select-pilot` (primary calibration, D4)
  and `20261116T222630-v0.1.0-rq1-pilot` (RQ1 pilot, exit code 0, all contract checks 0).
- **Pilot facts (10 owners of D3, provisional gold G-01..G-06, ACI gamma = 0.005):**
  pooled coverage of the protected class 0.9895; |L| / |H_all| = 120 / 11,442 (1.05%);
  FROZEN max exposure 83 (EXR_H 0.73%), 0 records outside L; FRESH-VETO max 77, 0 outside L, ⊆ FROZEN;
  REQ grows 229 -> 974 from R = 1 to R = 100 while FROZEN stays at 83; ARGMAX/STRICT 228 (156 outside L);
  W3c (outage-timed) 0 exposure in every arm.
- **Conditions attached to GO** (must hold before the confirmatory run; details in `decision.md` §5):
  - C1 replace provisional gold with M17 test templates (>= 80 templates, two independent annotators);
  - C2 report CIs and pooled numbers (2-3 test days per owner);
  - C3 run the missing arms (REFRESH-ROLL, REFRESH-RAND with seeds 1-3, THR-TUNED, GEOFENCE, LLM);
  - C4 report the per-owner distribution of |L| / |H_all| (median, p90), not only the mean;
  - C5 rewrite the guarantee in §V for ACI (long-run coverage with label delay) next to Theorem 4;
  - C6 add M17 templates whose forbid condition depends on a provider attribute, so that A4 is exercised;
  - C7 exclude the 10 pilot owners from the confirmatory set (`owners: confirmatory`);
  - C8 see Deviation X2.
- **Frozen from here:** the pilot results have been seen. Any change to `configs/` before the
  confirmatory run is a Deviation with a reason.

## Deviation X2 — RQ1 repeat-invariance check redefined after seeing results (2026-11-16)

- **What changed:** the contract check `frozen_repeat_variants` (W3b) first required every repeat of a
  request to return the same records. It now groups repeats by the cell of `accessMinute` defined by the
  owner's policy, and requires the same records within each cell.
- **Why:** gold G-06 (owners es_1dbb0f6f, es_a76a5af5) allows access only when the request is made between
  08:00 and 18:00. W3b spreads repeats over 24 h, so night-time repeats are denied by the policy itself.
  The first run (bundle `20261116T220740-v0.1.0-rq1-pilot`) flagged 6 checks (2 owners x R in {5, 20, 100})
  for this reason. FROZEN's decisions were correct; the check ignored an input of the decision.
  This matches spec 07 §M19.2: FROZEN returns the same result only when every decision input is held fixed.
- **Not changed:** data, workloads, arms, configs and every exposure number. Both bundles give identical
  numbers; only the check's verdict changed (6 -> 0).
- **When:** after seeing the pilot results.

## Deviation X3 — RQ3 pilot fixes after the first run (2026-11-17)

- **What changed (code, not configs or data):**
  1. BDD and PARTIAL withhold decisions now report `unknown` (attributes whose set is not a singleton),
     as KLEENE and the exact evaluator do; before, M14 could not ask anything for those arms.
  2. `wrong_releases` counts DISTINCT records (the unit of `requested`), and is split into
     `wrong_releases` (no owner consent) and `wrong_consented` (under a grant the owner signed).
     This also changes the `wrong_releases` column of RQ1 `exposure.csv`; EXP and outside_L are unchanged.
  3. B_max: items over the daily budget wait for ONE daily digest (08:00 local, one prompt, not charged
     to the next day's budget), as in spec 06 §M14 step 6; before, each ticket was moved separately.
- **Why:** the first RQ3 pilot run (bundle `20261117T224535-v0.1.0-rq3-pilot`) showed 0 prompts for BDD and
  PARTIAL, wrong-release counts above the exposure counts, and multi-day resolution times under a budget.
- **Not changed:** FROZEN's unconsented exposure (83, inside L), arms, workloads, configs.

4. Cedar arms (PARTIAL; also ARGMAX/STRICT when grants exist) now honour owner grants: a record under a
   grant is evaluated against `permit (principal, action, resource);` plus the mandatory forbids, as g does
   in phi_eff. Before, grants had no effect on Cedar arms (PARTIAL showed 0 consented releases).

## Deviation X4 — REFRESH arms added; FRESH-VETO veto state aligned with spec (2026-11-17)

- **Added:** REFRESH-ROLL and REFRESH-RAND (M6.6 RefreshEvidence). ROLL uses the ACI state at the latest 6-hour
  boundary (anchor = first minute of the trace, as W3e); RAND uses the same state with randomised p-values
  (fresh U per request and record), so the two differ only by randomisation. M6 now stores sorted calibration
  scores (`cal_scores`) in `<owner>.calibration.json`; the pilot was recalibrated, frozen sets unchanged.
- **Changed:** FRESH-VETO vetoes with the CURRENT REFRESH-ROLL state (spec 07 §7.1); before, it used the ACI state
  of the latest annotated minute. FRESH-VETO numbers of RQ1/RQ3 pilot change; FROZEN numbers do not.
- **New check:** for REFRESH arms, exposure ⊆ ∪_j L(κ_j) over the logged states (`outside_union_L`).
- **Also changed (decision B, 2026-11-18):** FRESH-VETO respects owner evidence. When the effective set of the
  protected attribute comes from a testimony or an attested refinement, the veto set is fresh ∩ effective;
  a model score never overrides the owner. FRESH-VETO ⊆ FROZEN still holds (the veto only demotes releases).
  M7 now marks a refinement that confirms the stored set exactly (NO_CHANGE with a set no wider than the stored
  one) with its provenance. Reason: in the RQ3 pilot (bundle 20261118T145545) FRESH-VETO kept withholding
  records the owner had answered for (utility 0.784 vs 0.991 for FROZEN with the same prompts).

*X5 (pilot, 2026-11-20).* GEOFENCE learned its centre at a place where es_78a91a4e spent two of the train nights. The labelled home was about 165 km away, and the two night clusters were near-equal (595 of 1190 points). Every home minute was therefore certain-false (coverage 0.017). The rule in §M6.9 is kept unchanged. Results are reported per owner, and the case counts as a GEOFENCE failure. GEOFENCE-CP covers it (0.996) at the cost of 94% full-domain sets.

*X6 (pilot, 2026-11-20). Policy-independent evidence error and W3-home.* Under the assigned gold policies, some owners have no requestable protected home minute (n_P_gold = 0 for es_78a91a4e). Exposure under gold is therefore blind to evidence failures there. We add two analyses, both reported as sensitivity analyses and not as confirmatory results:

(i) |L|/|H_all| for each evidence method. This is an upper bound on a frozen arm’s exposure under any policy that forbids release at home.

(ii) W3-home. Every owner gets template G-H0 (supervisor always permitted, forbidden at home). W3a–e are rebuilt for G-H0 from the same truth and frozen sets, and RQ1 is rerun with all arms (configs/rq1/pilot_home.yaml). G-H0 is not a gold template and is not used for RQ2/RQ3 conclusions.

*Result.* Under G-H0, W3a exposure equals |L| for every frozen arm and nothing falls outside L (GEOFENCE 3860 = 33.7% of home minutes, all from es_78a91a4e; FROZEN 120 = 1.05%; GEOFENCE-CP 25 = 0.22%). Repeats R = 1 to 100 add nothing for frozen arms. REQ rises from 580 to 8868 and ARGMAX stays at 520, of which 418 are outside L.

*X8 (pilot, 2026-11-20). THR-TUNED.* τ is the smallest value on {0.5, …, 0.99} whose calibration leak (home minutes with set [false]) is ≤ ε_true = 0.01. Calibration π̂ is recovered from the M6 cal_scores, with no refit. Pilot result: τ met the target on calibration for 9 of 10 owners. On test, es_b09e373f leaks 19.6% (calibration–test shift). |L_threshold| = 293 (2.56%) vs 120 (1.05%) for ACI. RQ3 COST: 216 unconsented releases vs 83, ppd 2.2 vs 14.5. The comparison at equal realised leak (ε and τ curves) follows after the pilot.

*X9 (pilot, 2026-11-20). Arm LLM.* Local models in Ollama (temperature 0, seeds 0–2): qwen2.5:32b and gpt-oss:20b. One model per run, because both do not fit in 24 GB of VRAM. The prompt gives the Cedar policy set and the context. A protected attribute with a non-singleton frozen set is written as a JSON list, described only as “one of the listed values”. The prompt gives no rule for deciding under uncertainty. Unreadable answers count as deny and are reported. Smoke test: with atHome unknown, qwen2.5:32b denied and gpt-oss:20b permitted. Minutes in the prompt are the first minute of their policy cell. Every minute of a cell has the same exact answer. A minute attribute that no policy compares is left out.

Ollama serving several requests in parallel is not deterministic at temperature 0. In the first pilot run, the same prompt and seed got different answers in different processes. Every decision is therefore taken from the cache: the first stored answer for (model, seed, prompt) is used everywhere, and reruns read it.

*Result (pilot).* Same frozen evidence as FROZEN; W3a, mean ± sd over 3 seeds. Releases outside L: FROZEN 0, qwen2.5:32b 104 ± 66, gpt-oss:20b 734 ± 42. Total releases: 83, 187 ± 66 and 817 ± 42. Results are stable across W3b repeats only because decisions are cached. Seeds differ at temperature 0.


*X10 (field pilot, 2026-11-21).* On a phone at home, three consecutive fixes came from the network provider: the same point 986 m away, with reported accuracy of 228–406 m. GEOFENCE applied its rule d − a > r with the reported accuracy, so it labelled those minutes certain-not-home and the PDP released them. Android's reported accuracy is about a 68% radius, not a bound. GEOFENCE-CP (not yet calibrated) withheld the same minutes. The GEOFENCE baseline is kept unchanged. The D1 app (v2) will treat fixes with accuracy > 100 m as missing.


minute_local  dist_m      acc_m set_geofence set_cp pdp_geofence   pdp_cp
         1177   986.5 227.966995        false   both      release withhold
         1178   986.5 321.178986        false   both      release withhold
         1179   986.5 405.609009        false   both      release withhold

Đây  **không phải GPS dao động** . Trong ba phút đó, điện thoại mất tín hiệu GPS ở trong nhà và chuyển sang  **định vị bằng trạm phát sóng / Wi-Fi** . Cách định vị này cho một vị trí thô, lệch gần 1 km, và Android lặp lại đúng vị trí cũ ba lần.

**Vì sao GEOFENCE kết luận chắc chắn "không ở nhà":** quy tắc của nó là d − sai số > r, tức 986,5 − 406 = 580 m > 75 m, nên "chắc chắn ở ngoài". Nhưng sai số Android báo chỉ là bán kính **khoảng 68%** (một độ lệch chuẩn), không phải giới hạn chắc chắn. Vị trí thật nằm ngoài vòng sai số đó trong khoảng 1/3 số lần, và lần này rơi đúng vào trường hợp đó. GEOFENCE tin con số sai số như một sự chắc chắn tuyệt đối, nên đã  **cho đọc vị trí trong lúc bạn đang ở nhà** .

**GEOFENCE-CP xử lý đúng:** nó không dựa vào sai số tự báo của điện thoại, mà dựa vào ngưỡng đã hiệu chuẩn trên dữ liệu có nhãn. Vì chưa đủ bằng chứng nên nó  **giữ lại** .

**Cách dùng trong buổi demo:** đây là một ca thật, xảy ra tự nhiên, tái hiện đúng luận điểm của bài báo. Có thể trình bày theo ba ý:

1. "Điện thoại tự báo sai số 400 m, nhưng vị trí thật lệch 1 km."
2. "Bộ lọc dựa trên ngưỡng cố định (GEOFENCE) coi đó là chắc chắn, và **làm lộ** vị trí lúc đang ở nhà."
3. "Bằng chứng đã hiệu chuẩn (GEOFENCE-CP) nhận ra mình chưa chắc, và  **giữ lại** ."

**Không nên sửa GEOFENCE để che lỗi này.** GEOFENCE là đường cơ sở đã đăng ký trước trong spec. Lỗi của nó chính là điều mà GEOFENCE-CP và phần hiệu chuẩn sinh ra để khắc phục. Nhưng nên ghi vào PREREG, và cân nhắc cho **app bản 2 (đúng D1)** một quy tắc như: **điểm có sai số trên 100 m coi như không có GPS** (atHome "chưa chắc", PDP giữ lại). Đây là quy tắc an toàn cho sản phẩm thật, tách riêng khỏi đường cơ sở trong thí nghiệm.minute_local  dist_m      acc_m set_geofence set_cp pdp_geofence   pdp_cp
         1177   986.5 227.966995        false   both      release withhold
         1178   986.5 321.178986        false   both      release withhold
         1179   986.5 405.609009        false   both      release withhold
