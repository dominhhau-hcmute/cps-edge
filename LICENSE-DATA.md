# Data licence

Code in this repository is under the MIT licence (`LICENSE`).

Everything that is data rather than code is under
[Creative Commons Attribution 4.0 International (CC BY 4.0)](https://creativecommons.org/licenses/by/4.0/):

- the pre-registration and its addenda (`configs/PREREG*.md`, `configs/DEVIATIONS.md`, `configs/FROZEN*.sha256`);
- the TempACP-Bench files in `bench/rq5/` (templates, probes, gold policies, statements, paraphrases,
  annotations, filter verdicts, consent record);
- the notes and result summaries in `notes/`.

**Participant material (`bench/rq5/`).** Statements, annotations and filter verdicts were written by student
volunteers who agreed, in the participation notice `rq5-consent-v1`, to publication under their participant code
(`bench/rq5/consent.json`). The files contain codes only (A, B, K1, K2, W01–W12). Do not try to identify the
participants.

**Derived ExtraSensory features (exception to CC BY 4.0).** `m6_assets/` and `android/app/src/main/assets/m6/`
contain the on-device M6 model (`m6.onnx`), its calibration scores (`m6_meta.json`) and a replay file
(`m6_replay.bin`: 619 rows x 205 features with `atHome` labels and timestamps) derived from one ExtraSensory user
(`es_0a986513`). These derived features remain © Vaizman et al. (2017) and are included only so that the RQ6
on-device parity check can be reproduced. They are used under the ExtraSensory dataset's terms; the CC BY 4.0
licence above does not apply to them. If you use them, cite the original paper:

> Y. Vaizman, K. Ellis, G. Lanckriet. "Recognizing Detailed Human Context in the Wild from Smartphones and
> Smartwatches." *IEEE Pervasive Computing* 16(4):62–74, 2017.

**Not included.** The ExtraSensory dataset itself (raw sensor data and labels) is not redistributed here; download
it from <http://extrasensory.ucsd.edu/> and cite the original paper. Data of the GPS field study (Android app) are
not released: participants consented to their use in the study only.