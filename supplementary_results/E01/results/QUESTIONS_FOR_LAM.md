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
