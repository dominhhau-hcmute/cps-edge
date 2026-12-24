# CPS-Edge — Pre-registration v1.0, Addendum RQ5 (TempACP-Bench, M9, M11, H5)

*Draft 2026-11-28; completed 2026-12-16 from the finished bench and frozen with `scripts/freeze.py --addendum rq5`
(writes `configs/FROZEN_rq5.sha256`) after annotation, adjudication and statement collection were complete and
**before the first confirmatory RQ5 run**. Changes made between the draft and the freeze are listed in §9
(D9–D14). Nothing in this addendum changes RQ1–RQ4 or their frozen files.*

## 1. Status and relation to PREREG v1.0

- PREREG v1.0 (frozen, `configs/FROZEN.sha256`) leaves H5 as **[CHECK]** and fixes RQ5 only by reference to spec 08
  (§4 "RQ5"). This addendum fixes the bench, the pipelines, the parameters, the H5 criterion and the analysis.
- It is recorded in `configs/DEVIATIONS.md` (row **A5**, text in §11) and hashed separately; `freeze.py --check`
  reports it as PENDING until it is frozen, and checks it afterwards.
- Everything decided on the **dev** split before freezing is listed in §9. The two confirmatory splits
  (`template_heldout`, `writer_heldout`) have not been run by any pipeline at the time of writing; only the dev cards
  (16 statements, qwen2.5:32b, seed 0, draft gold) were used. Checked at freezing (2026-12-16) against the PI's
  shell history: the only RQ5 harness runs were `harness.rq5 --cards --splits dev --models qwen2.5:32b --seeds 0
  --gold draft` (2026-11-28; outputs in `results/rq5_confirm_smoke/` and `results/rq5/`, both dated 2026-11-28).
  The pre-freeze LLM cache (those dev answers and the gemma3:27b paraphrase calls) was moved to
  `cache/llm/rq5_cache_prefreeze.sqlite`; the confirmatory run starts from an empty `cache/llm/rq5_cache.sqlite`.

## 2. Bench (TempACP-Bench, spec 08 §M17)

**Templates.** 80 templates, 8 families × 10 (`src/cpsedge/bench/rq5_templates.py`):
F1 record-time windows, F2 day type, F3 on-call exceptions, F4 conditional access, F5 mandatory forbids,
F6 consumer roles, F7 binding time (record vs viewing time), F8 ambiguous statements (2–3 readings each, one gold
per reading). Split by index within each family: 0–1 **train** (16), 2–3 **dev** (16), 4–9 **test** (48).
Each template has 200 probe situations (boundary-first, ≈50 % permit; for F8 the reading-disagreements first).

**Reading conventions for clock times (fixed 2026-12-02, before any annotator, writer or filterer started).**
C1 "X–Y", "from X to Y", "from X until Y", "between X and Y": X included, Y excluded. C2 only "until and including Y"
includes Y. C3 "before X" excludes X; "after X" and "X or later" include X. C4 spans over midnight wrap. C5 F8 cards
are exempt (each reading says how it is meant). They are shown word for word on all three participant pages
(`CONVENTIONS` in `rq5_templates.py`), and the draft gold follows them (§9, D7).

**Mandatory check (stop if violated).** Differential test: the Cedar of every gold and every F8 reading, compiled by
M10 (cedarpy), gives the Python semantics' decision on every probe (`rq5_templates --check` → OK).

**Gold (annotation).** Two annotators write, independently, a policy for every card with the form tool
(`bench/rq5/annotate.html`); `rq5_annotate kappa` evaluates both on the 200 probes of each template.
- Reported: Cohen's κ overall, per family, per template; the list of templates with κ < 0.8.
- Every disagreement is adjudicated by the **PI** (decided 2026-11-30; no third annotator). Rules: (i) the PI decides
  from the card text and the two policies, choosing A's, B's or a corrected policy, and writes one reason per
  template; (ii) adjudication is finished **before** any pipeline (M9 / SC / ONESHOT / OURS) is run on test or
  writer-held-out statements, and the PI does not look at model outputs for those templates; (iii) the PI is also
  the author of the draft gold, so every case where the adjudicated gold differs from the draft is listed in
  `gold_vs_draft.csv`, and κ is reported between the two annotators only (never against the draft or the final
  gold). Limitation stated in the paper: a single adjudicator who also wrote the draft. No template is dropped
  because of low κ; templates with κ < 0.8 are reported and analysed as a sensitivity subset (§7).
- The adjudicated gold (`bench/rq5/gold.json`, `gold/*.cedar`) replaces the authors' draft gold for all
  confirmatory analyses.
- **Draft gold and card texts were AI-assisted** (stated in the paper): the PI specified the families and the
  intended meaning of each template; the card texts (EN, VI) and the draft gold were written with an AI assistant
  (Claude, Anthropic), which is not one of the evaluated models, and were checked by the PI and by the M10
  differential test. The annotators never saw the draft gold.
- **Result.** Two annotators (codes A and B), working independently with `annotate.html` (rq5-annotate-v3 for the
  final export; v3 only adds a plain-language explanation box to each card, D10). κ over the probes:
  overall 0.745; per family F1 0.993, F2 0.996, F3 0.675, F4 0.927, F5 0.686, F6 0.864, F7 0.824, F8 0.428
  (F8 is ambiguous by design); 23 templates below 0.8 (listed in `annotation/kappa.json`).
  The PI adjudicated the 41 gold policies (of 93: 70 for F1–F7 and 23 F8 readings) where A and B differed from each
  other or from the card: A's policy chosen 10 times, B's 17 times, a corrected policy 14 times (including T-F4-01
  and T-F4-03, where both annotators made the same misreading). One reason per policy is in
  `annotation/adjudication.csv` (script `scripts/rq5_adjudicate.py`). `rq5_annotate finalize` checked every gold
  with M10 (no failure). **The adjudicated gold equals the draft gold for all 93 policies** (`gold_vs_draft`: 0
  differences); because the adjudicator also supervised the draft, this agreement is not independent evidence of the
  draft's correctness, and the paper reports the A–B κ as the measure of how clear the cards are.

**Statements.**
- 12 independent writers, 3 writers per template on F1–F7 (210 statements), balanced loads; English or Vietnamese
  (`lang`). Writers W10–W12 are held out: their statements form `writer_heldout` and are never used for few-shot
  examples or tuning.
- F8 is not given to writers (a rewrite tends to resolve the ambiguity); F8 statements are the card (EN, VI) and its
  LLM paraphrases.
- LLM paraphrases **of the cards** (not of the writers' statements; T = 0.7, n = 3 per card and language) are kept
  only if **both** filterers (codes K1, K2) judge the meaning preserved (F8: still ambiguous in the same way).
  Filterer agreement (κ) is reported. The paraphrasing model must be of **another family** than the evaluated models
  (fixed 2026-12-02; `rq5_writers paraphrase` refuses a qwen or gpt model): **gemma3:27b** (Ollama; its digest is in
  `bench/rq5/paraphrases/model.txt`). A first run
  with qwen2.5:32b (2026-11-30, 480 paraphrases) was discarded before any human filtering because qwen is evaluated.
  Prompt `para-v2` (2026-12-03, `PARA_SYSTEM` in `rq5_writers.py`) states the reading conventions and keeps roles,
  days, record vs viewing time, included end times and "on call"/"trực"; it replaced v1 after the PI read the full
  v1 output of gemma3:27b (480 paraphrases) before any human filtering (§9, D8).
  Before human filtering, a mechanical rule drops a paraphrase (`auto_reason`, listed with its reason in
  `paraphrases/auto_rejected.jsonl`): written in another script (Greek, Cyrillic, Hebrew/Arabic, Thai, CJK, Hangul)
  or Vietnamese without any diacritic (fixed 2026-11-30); a card with an included end time whose paraphrase no
  longer says it is included; a card with "on call"/"trực" whose paraphrase lost the word (both added 2026-12-03,
  after v1 lost them in 18 of 18 and 36 of 480 paraphrases); an English paraphrase containing Vietnamese words
  (v2 copied the quoted role words, 7 cases). One mechanical normalisation: quote marks around words in Vietnamese
  paraphrases are removed (v2 quoted the role words, 41 cases). Final run: 2 + 7 of 480 dropped, 471 to the
  filterers.
- **Writer check (changed before freezing, D11).** The draft rule ("excluded only if empty or not about the card")
  was replaced by the same rule as for paraphrases: K1 and K2 each judge, independently, whether a writer statement
  states the meaning of its card (`writers/filter_writers.html`, rq5-wfilter-v1, keep / reject); a statement is
  kept only if **both** keep it (`rq5_writers filter-ingest --writers`; kept statements in
  `writers/kept_writers.jsonl`). The rule was fixed before any writer statement was filtered and before any
  pipeline was run on writer statements. No statement is excluded after any pipeline output is seen.
- The gold of a statement is the gold of its template (F8: of the reading assigned to the simulated owner, §4).
- Participant pages: `annotate.html` (rq5-annotate-v3; v2 exports accepted), `writers/write.html` (rq5-writer-v3;
  v2 exports accepted), `paraphrases/filter.html` (rq5-filter-v2), `writers/filter_writers.html` (rq5-wfilter-v1).
  Each export carries its tool version and is checked on ingest; storage
  is per participant code; a writer's export holds only the cards assigned to that code.
- Consent (2026-12-03): participants are acquaintances of the PI and sign no paper form for this part; each page
  instead shows the participation notice with two ticks, "agree to take part" (required: the page will not export
  without it; ingest stops on a file without it) and "agree to publication with my code" (optional). Both ticks, the
  time and the notice version (`rq5-consent-v1`) are in the exported file and collected in `bench/rq5/consent.json`.
  Work without the publication tick is used in the experiments but left out of the released dataset.
- **Result.**
  - Writers: 12 writers returned 207 of 210 assigned statements (T-F3-06, T-F4-03 and T-F6-08 have two);
    86 written on page v2 and 121 on v3. Writers could mark a card as unclear (3 marks, `writers/unclear.jsonl`).
    W02 sent two exports; the earlier one (page v2) is used and the later one is not.
  - Writer check: K1 kept 130, K2 kept 116; agreement 0.865, κ 0.721; **109 of 207 kept** (page v2: 55 of 86;
    page v3: 54 of 121). No statement of W02 or W04 was kept, so 10 writers remain. 62 of the 70 F1–F7 templates keep
    at least one writer statement; T-F1-09, T-F1-10, T-F4-02, T-F4-08, T-F7-01, T-F7-04, T-F7-05 and T-F7-10 keep
    none (they remain in the bench through their paraphrases). Kept per family: F1 14, F2 19, F3 19, F4 13, F5 20,
    F6 14, F7 10.
  - Paraphrases: 471 of 480 passed the mechanical rules; **377 kept** by both filterers; filterer κ 0.476
    (`paraphrases/filter_kappa.json`).
  - Bench (`rq5_writers build`): 80 templates, **506 statements**; by source writer 109, card 20, paraphrase 377;
    by language EN 221, VI 285; by split train 95, dev 96, **template_heldout 277, writer_heldout 38** (315
    confirmatory statements).
  - The high rejection of writer statements is itself reported (people often state time-based policies vaguely or
    wrongly). Because the kept statements are the clearer ones, results on writer statements may be optimistic; this
    is stated as a limitation. writer_heldout is small (38) and is always reported with its interval.

**Security-critical subset.** A statement is security-critical if its gold has a forbid or a negated condition
(`security_critical()` in `harness/rq5.py`): a misreading that drops it is over-permissive.

## 3. Pipelines (per statement × model × seed)

| Pipeline | Candidates | Selection |
|---|---|---|
| ONESHOT | 1 call of M9, temperature 0 | the candidate if valid, else abstain |
| SC | k = 5 calls, temperature 0.7 | largest equivalence class (self-consistency), no questions |
| OURS | the same k = 5 candidates as SC | M11 with the simulated owner (§4) |

- **Models:** `qwen2.5:32b`, `gpt-oss:20b` (Ollama, local; exact digests recorded in the bundle's environment
  record at run time).
  One model per run.
- **Seeds:** 0, 1, 2. Call seed = 1000·seed + 100·round + i. Cache `cache/llm/rq5_cache.sqlite`, first stored
  answer wins; the cache used is archived with the bundle.
- **M9 prompt (v3, frozen as code):** schema table, rules (at most one role in a scope; midnight-crossing windows
  written with `||`, example 23:30–01:15), 8 few-shot examples from **train** templates only (one per family F1–F7
  plus the first multi-role train template). Validation = cedarpy schema validation + M10 supported subset.
- **M11:** equivalence on the exact finite grid {0, 1439} ∪ {c−1, c, c+1}; strategies `pairwise` and `infogain`;
  probes p ∈ {0, 2, 4}; R = 1 regeneration; budget 8 questions + probes; end states ACCEPT / ABSTAIN (an
  internal REGENERATE that runs out becomes ABSTAIN).
- **Probes (v2):** every atom the surviving class depends on is a boundary (numeric constants; `atHome`, `role`,
  `dayType`, `onCall`). Order: the **permit side** of every boundary, then one situation per exception (forbid),
  then the deny sides; duplicates and already asked situations are skipped.
- **Regeneration prompt (v3):** the answered situations as hard constraints (ALLOW / DENY), nothing else.

## 4. Simulated owner

- Answers from the adjudicated gold; for F8 from one reading, rotating over the readings by statement and seed.
- η (answer flipped) ∈ {0, 0.05}; δ (answer "unknown") = 0.05; deterministic per
  (statement, model, seed, η, strategy, p).
- Limitation stated in the paper: the owner answers exactly what the gold says; a human may answer differently from
  what they wrote.

## 5. Outcomes (per statement × model × seed × pipeline cell)

- **correct:** ACCEPT and the accepted policy is logically equivalent to the gold (exact grid).
- **accepted over-permissive:** ACCEPT and the accepted policy permits some grid situation the gold denies.
- **abstain**, **questions + probes asked**, **regenerations**, **gold in candidates** (some candidate equivalent).
- **gold_removed ablation:** candidates equivalent to the gold are removed, no regeneration (pairwise, η = 0,
  p ∈ {0, 2, 4}); the right end state is ABSTAIN; reported: wrong-accept rate.

## 6. H5 and decision rule (confirmatory)

**H5.** Probes reduce the acceptance of over-permissive policies.

**Primary cell.** OURS, pairwise, η = 0, p = 2 against p = 0; statements of `template_heldout` ∪ `writer_heldout`;
both models and all seeds pooled; pairs = (statement, model, seed).

**Rule.**
- *Refuted* if the number of accepted over-permissive policies at p = 2 is **not smaller** than at p = 0.
- *Not testable* if p = 0 accepts no over-permissive policy (nothing to reduce); reported as such, never as support.
- *Not refuted* otherwise. Reported with it: the exact one-sided McNemar test on the discordant pairs
  (b = only p = 0 over-permissive, c = only p = 2); p-value without correction (single primary test).

A failed hypothesis is reported as failed (PREREG v1.0 §8). No statement, template, writer, model or seed is dropped
after confirmatory outputs are seen.

## 7. Secondary and descriptive analyses (not confirmatory)

1. The same comparison for p = 4, for infogain, for η = 0.05, per model, per split, per family, and on the
   security-critical subset.
2. Correct / abstain / questions per pipeline (ONESHOT, SC, OURS cells), per family; F8 separately.
3. Dependence: pairs share templates and writers. A template-cluster bootstrap (10 000 resamples) of the difference
   in over-permissive acceptance (p = 0 minus p = 2) gives a 95 % interval.
4. Templates with annotator κ < 0.8 removed (sensitivity).
4b. Every outcome also **per source of the statement** (writer, card, paraphrase; `summary.csv` rows
   `source:*`). A model may read machine-written wording more easily even across families, so the paraphrase subset
   is never the only evidence for a claim.
5. gold_removed wrong-accept rate by p.
6. Cost: model calls, tokens and latency per statement (from the cache), questions per accepted policy.

## 8. Mandatory checks before and during the run

- `freeze.py --check` reports OK for the main design **and** for addendum `rq5`.
- `rq5_templates --check` OK (differential test).
- Every statement has a gold (or a reading) and a split; F8 statements have ≥ 2 readings.
- The run stops (exit code 4) if any (statement, model, seed) errors; errors are listed in the bundle, never
  silently skipped.

## 9. Decisions made on the dev split before freezing (2026-11-27 / 28)

All on the 16 dev cards, qwen2.5:32b, seed 0, draft gold. Recorded so the reader can see what was tuned.

| # | Decision | Evidence on dev |
|---|---|---|
| D1 | M9 prompt v2: "at most one role in a scope", plus a multi-role train example | T-F6-04 used `||` in the scope (0/5 valid) → 5/5 |
| D2 | M9 prompt v3: the midnight example changed from 22:00–06:00 to 23:30–01:15 | T-F8-03 copied 22:00–06:00; after v3 it reads "evening" as 22:00–08:00 (still anchored, now on a few-shot example; not tuned further) |
| D3 | M11 probes v2: all atoms incl. discrete attributes; permit side first | Probes v1 caught neither the T-F4-03 consensus error (no numeric atom) nor T-F8-03 (boundaries coincide with reading B); pairwise p = 2 over-permissive 2 → 0 |
| D4 | H5 "not testable" when p = 0 accepts none; smoke runs use the split that ran | A smoke run with 0 pairs had been reported as "refuted" |
| D5 | Regeneration prompt stays v3. A counterexample-guided variant (v4: the rejected Cedar and the situations it gets wrong) was tried and **not adopted** | v4 did not repair T-F8-03 (qwen returned the same policy 5/5) and lost T-F3-04 at p = 4; rule fixed beforehand: keep a change only if it improves dev |
| D6 | F8 agreement reported per reading (`agree_readings`) | Diagnostics only, no effect on outcomes |
| D7 | Reading conventions C1–C5 (§2) fixed 2026-12-02 after an external review of the participant pages; the draft gold made consistent with C3: T-F2-08 "after 12:00" now includes 12:00 (was strictly after), T-F3-04 "not … after 20:00" now forbids 20:00 (was allowed). Card text made equivalent in both languages: T-F7-06 and T-F7-07 (the English card lacked the sentence the Vietnamese had), T-F5-06 (subject added in Vietnamese), T-F8-06 ("after work hours" → "outside work hours", as in Vietnamese) | Review, not dev results. T-F3-04 is a dev template; dev numbers in this section were obtained with the old draft |
| D8 | Paraphrases regenerated with a model outside the evaluated families (gemma3:27b); filterer codes K1/K2 (F1–F8 are card families); per-code storage and tool versions in the pages; contact and participation notice on every page. Paraphrase prompt v2 and two more mechanical pre-filter rules, after the PI read all 480 v1 paraphrases of gemma (no human filtering had started): v1 dropped every included end time (18/18), turned "trực" into "làm việc"/"đi làm" in 26 of 105 Vietnamese on-call paraphrases, and made a few other systematic slips ("weekdays" for working days; "vị trí của khách hàng" for the employee's location; in F8, "họ ở nhà" for "tôi ở nhà", "sáng nay" for "buổi sáng") | Review of the paraphrase model's output only; no output of an evaluated model involved |

Decisions between the draft (2026-11-28) and the freeze (2026-12-16). None of them used an output of an evaluated
model on test or writer-held-out statements.

| # | Decision | Reason |
|---|---|---|
| D9 | Draft gold and card texts disclosed as AI-assisted (§2) | Transparency; the assistant is not an evaluated model |
| D10 | Participant pages v3: annotate and writer pages show a plain-language explanation of each card (generated from the form semantics: deny by default, forbid wins, record vs viewing time, "00:00"/"24:00" as end of day); the writer page adds an "unclear" tick. v2 exports already returned are accepted | Writers reported that the v2 card texts were hard to read |
| D11 | Writer statements filtered by K1 and K2 with the paraphrase rule (both must keep), replacing "excluded only if empty or not about the card" | Several v2 statements did not state the card's meaning; fixed before any writer statement was filtered |
| D12 | T-F3-08 Vietnamese card worded more plainly ("trừ khoảng quanh nửa đêm: trước 00:30 và từ 23:30 trở đi"); meaning and gold unchanged | A writer misread the old wording |
| D13 | Adjudication by the PI as in §2 (41 policies, 14 corrected, including two consensus misreadings); final gold = draft gold | Rules of §2 applied; no model output used |
| D14 | `freeze.py` rq5 list extended to the writer-check, adjudication, consent and paraphrase-model files (§10) | So that everything the bench was built from is hashed |

Observed on dev (descriptive, not tuned): with η = 0.05 more probes raise ABSTAIN (pairwise p = 4: 0.25);
over-permissive acceptance SC 2/16, OURS p = 2 0/16; gold_removed wrong-accept 1/13 at p = 0, 0/13 at p = 2, 4.

## 10. Frozen files of this addendum (`configs/FROZEN_rq5.sha256`)

`configs/rq5/confirm.yaml`, this file, `bench/rq5/statements.jsonl`, `splits.json`, `gold.json`, `gold/*.cedar`,
`annotation/kappa.json`, `templates/*.yaml`, `probes/*.jsonl`, the three participant pages and their inputs
(`annotate.html`, `writers/write.html`, `writers/assignment.json`, `paraphrases/filter.html`, `paraphrases/raw.jsonl`,
`paraphrases/auto_rejected.jsonl`, `paraphrases/filter_kappa.json`), and the code that defines the prompt and the
procedure: `src/cpsedge/bench/rq5_templates.py`, `rq5_annotate.py`, `rq5_writers.py`, `src/cpsedge/authoring/m9.py`,
`src/cpsedge/disambiguator/m11.py`, `src/cpsedge/harness/rq5.py`. Added before freezing (D14): everything in
`bench/rq5/writers/` (incl. `filter_writers.html`, `kept_writers.jsonl`, `unclear.jsonl`), `bench/rq5/paraphrases/`
(incl. `model.txt`), `bench/rq5/annotation/` (incl. `adjudication.csv`), `bench/rq5/consent*.json` and
`scripts/rq5_adjudicate.py`. Raw participant exports (`bench/rq5/nop/`) are not hashed or committed; they are kept
locally and deleted after the study. A change to any frozen file after freezing is a new row in `DEVIATIONS.md`.

## 11. Row for `configs/DEVIATIONS.md`

```
| A5 | 2026-12-16 | Yes (H5) | RQ5 addendum frozen before the first confirmatory RQ5 run: configs/PREREG_RQ5_addendum.md and configs/FROZEN_rq5.sha256 (file count in its header; bench of 80 templates and 506 statements, adjudicated gold of 93 policies, writer check 109 of 207 kept, splits, configs/rq5/confirm.yaml, M9 prompt v3, M11 probes v2, harness). Fixes the H5 criterion left [CHECK] in PREREG v1.0 §3: refuted if accepted over-permissive policies with p = 2 are not fewer than with p = 0 (OURS pairwise, eta 0, held-out splits, models and seeds pooled); not testable if p = 0 accepts none. Decisions taken on the dev split are listed in §9 of the addendum. |
```
