# Questions for Lâm (collected while running E01–E10; answer once at the end)

Every item below was run in all its variants (or as the spec currently says) so that no answer requires a rerun.
The reporting rule written in each plan file was fixed before the 34-owner numbers were seen.

## E01
1. **Guard mode.** B (spec pseudo-code: every minute while G ≥ 60 gets the full set) is reported as primary, A (only
   `["false"]` widened) as sensitivity; both were run (tags `*_g60` and `*_g60a`). Trial (2 owners): the modes differ in
   783 minutes of es_098a72a5 (rand10 / withheld / none), 260 minutes (eod). Keep B as primary?
2. **Reproduction tolerance.** `e01_delay60_goff`: sets and `eps_json` identical row by row; `qhat_json` differs by at
   most 4.9e-9 because calibration.json stores the calibration scores rounded to 8 digits. The run used
   `--qhat-tol 1e-8`. Accept?
3. **Another variant?** With about 26 % unlabelled minutes, the guard switches on for good early under rand10, withheld
   and none (trial: about 96 % of es_098a72a5's test minutes forced). The spec asks whether a further variant is needed
   (for example a guard that does not count unlabelled minutes, or that expires pending records). Not run.

## E03
1. **Three-way interaction scale.** Spec §4 defines `interaction_3way` = (I_he(A) − I_he(R)) / 2 and asks for the assert
   corner = 3 main effects + interaction_3way. With main effects as averaged differences and `interaction_home_x_evidence`
   as the averaged difference of differences, the identity holds only with "/ 4" (the standard 2^3 effect). The run
   reports `interaction_3way` with "/ 4" (assert holds) and `interaction_3way_spec_half` with "/ 2". Which one goes into
   the paper?
2. **`n_requests_differ` per owner.** C11 lines have no unit, so the per-request comparison is per owner over all units
   (matched by request id and occurrence). The count fields are per (owner, workload, R). Enough?

## E05
1. **Reading of d_first / d_accum / d_rand.** (A) net differences with the pre_pin / post_pin split reported beside them,
   or (B) interpret d_first, d_accum only on post_pin and report pre_pin as its own line. The run writes every phase, so
   both can be written without rerunning. The draft uses (A).
2. **R8.** Run with the spec's choice: 8 repeats at t.end + 5 min + k·step, step = (rest of the trace)/8 (last request at
   7/8 of the rest). If PREREG's "R8" meant something else, W3f has to be rebuilt and rerun (about 30 minutes).
