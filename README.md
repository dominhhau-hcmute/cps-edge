# CPS-Edge

Prototype, pre-registration and experiments for the paper **"Freeze the Evidence"** (IEEE TDSC submission).

CPS-Edge is an access-control layer for sensor records with a protected attribute (here: *is the owner at home?*).
Instead of deciding from a fresh prediction at every request, the device computes a **conformal prediction set**
for the attribute when the record is made (`{true}`, `{false}` or `{true, false}`) and **freezes** it with the
record. The policy decision point evaluates the owner's Cedar policy over that frozen set with three-valued logic
and releases a record only if the policy permits it for every value in the set. Repeated or adaptive requests
therefore cannot extract more than the records the predictor already got wrong (the leak set *L*).

[![License: MIT](https://img.shields.io/badge/code-MIT-blue.svg)](LICENSE)
[![Data: CC BY 4.0](https://img.shields.io/badge/data-CC%20BY%204.0-lightgrey.svg)](LICENSE-DATA.md)
[![DOI](https://img.shields.io/badge/results-10.5281%2Fzenodo.25522833-blue)](https://doi.org/10.5281/zenodo.25522833)

- Code: this repository (MIT).
- Experiment results (bundles of every confirmatory and supplementary run): Zenodo,
  [doi:10.5281/zenodo.25522833](https://doi.org/10.5281/zenodo.25522833).
- Pre-registration: [`configs/PREREG_v1.0.md`](configs/PREREG_v1.0.md), addenda for
  [RQ5](configs/PREREG_RQ5_addendum.md) and [RQ6](configs/PREREG_RQ6_addendum.md), and every later change in
  [`configs/DEVIATIONS.md`](configs/DEVIATIONS.md).

## Architecture

```mermaid
flowchart LR
    subgraph Device["Owner's device"]
        S[Sensor minute] --> M6["M6 predicate service<br/>ACI conformal set for atHome"]
        M6 --> F["Frozen record<br/>(data + set)"]
    end
    F --> RS[(M7 record store)]
    O[Owner statement] --> M9["M9 LLM authoring"] --> M11["M11 disambiguator<br/>questions + probes"] --> PS[(M12 policy store<br/>Cedar)]
    PS --> C["M10 compiler<br/>Cedar → IR / BDD / Z3"]
    Q[Consumer request] --> PEP["M15 PEP<br/>gap shaping"]
    PEP --> PDP["M13 PDP<br/>3-valued decision<br/>over frozen sets"]
    C --> PDP
    RS --> PDP
    PDP -->|release / withhold| PEP --> R[Response]
```

| Module | Package | Role |
|---|---|---|
| M3 | `cpsedge.datasets` | ExtraSensory adapter: features, ground truth, owner selection |
| M4 | `cpsedge.enterprise_sim` | HR calendar, roster, outages, consumers |
| M5, M19 | `cpsedge.workloads`, `cpsedge.attacks` | request workloads W1, W2, W4 and adversarial W3a–W3e |
| M6 | `cpsedge.predsvc` | models (HGB / logistic), conformal sets (marginal, Mondrian, ACI, rolling), geofence, threshold, ONNX export |
| M7 | `cpsedge.record_store` | frozen records |
| M9, M11 | `cpsedge.authoring`, `cpsedge.disambiguator` | LLM policy authoring and disambiguation (RQ5) |
| M10 | `cpsedge.compiler` | Cedar parsing, IR, Kleene logic, BDD, Z3 encoding |
| M12 | `cpsedge.policy_store` | versioned owner policies and mandatory rules |
| M13 | `cpsedge.pdp` | decision point: exact, BDD, Cedar and LLM evaluators, freshness veto |
| M15 | `cpsedge.pep`, `cpsedge.service` | enforcement point, gap shaping, FastAPI service (RQ6) |
| | `cpsedge.harness` | experiment runners for RQ1–RQ6 and result bundles |
| | `cpsedge.field` | server and export for the Android GPS field study |

## Repository layout

```
configs/        pre-registration, deviations, frozen hashes, experiment configs (rq1..rq6, explore/e01..e10)
src/cpsedge/    the prototype (modules above) and the `cpsedge` command line
bench/          gold policy templates (RQ1), sensitivity template, TempACP-Bench for RQ5 (bench/rq5)
schema/         attribute schema, label map, data sources
scripts/        freeze check, confirmatory preparation, supplementary experiments (scripts/explore)
tests/          unit and integration tests
notes/explore/  plans and results of the supplementary experiments E01–E10
m6_assets/      ONNX model and replay data used by the phone cost measurement (RQ6)
android/        on-device M6 code of the field app
```

## Research questions

| RQ | Question | Config | Hypothesis |
|---|---|---|---|
| RQ1 | Does frozen evidence bound exposure under every workload, including repeats and outages? | `configs/rq1/confirm*.yaml` | H1 |
| RQ2 | Does ACI keep per-owner coverage of the protected class under shift? | `configs/rq2/confirm.yaml` | H2 |
| RQ3 | At equal leak, do frozen sets with the exact evaluator return more allowed records than baselines? | `configs/rq3/confirm.yaml` | H3 |
| RQ4 | Does gap shaping limit inference from timing? | `configs/rq4/confirm.yaml` | H4 |
| RQ5 | Do probes reduce accepted over-permissive policies in LLM-assisted authoring? | `configs/rq5/confirm.yaml` | H5 |
| RQ6 | Does the service meet its latency budget and the phone its cost budget? | `configs/rq6/confirm.yaml` | H6 |

The exact criteria are in `configs/PREREG_v1.0.md` §3 and the addenda.

## Installation

Requirements: Python 3.11, [uv](https://docs.astral.sh/uv/). The LLM arm and RQ5 also need
[Ollama](https://ollama.com/) with `qwen2.5:32b` and `gpt-oss:20b`.

```bash
git clone https://github.com/dominhhau-hcmute/cps-edge.git
cd cps-edge
uv sync
uv run cpsedge --help
```

## Checks without the dataset

```bash
uv run pytest -q                          # unit tests
uv run python scripts/freeze.py --check   # compare configs with configs/FROZEN*.sha256
```

`freeze.py --check` reports the supplementary configs under `configs/explore/` as `NEW` and the files changed
for the supplementary experiments as `CHANGED`; the confirmatory runs used the frozen versions (see
`configs/DEVIATIONS.md` and `notes/explore/`).

## Reproducing the experiments

### 1. Data

Download the ExtraSensory dataset (per-user `features_labels` files and the absolute-location package) from
<http://extrasensory.ucsd.edu/> into `data/raw/extrasensory/` and `data/raw/extrasensory_absloc/`. The dataset
is not redistributed here.

### 2. Pipeline

Every step reads `configs/common.yaml` (seed, ε, ACI step γ = 0.005, protected attribute) unless told otherwise.

```bash
uv run cpsedge data prepare --dataset extrasensory \
    --raw data/raw/extrasensory --absloc data/raw/extrasensory_absloc   # features, truth, owners.csv
uv run cpsedge device calibrate --owners-file configs/confirm_owners.txt    # frozen ACI sets (M6)
uv run cpsedge device geofence --acc 50 --owners-file configs/confirm_owners.txt   # GEOFENCE baselines
uv run cpsedge device threshold --owners-file configs/confirm_owners.txt    # THR-TUNED baseline
uv run cpsedge enterprise simulate                                          # HR calendar, outages, consumers
uv run cpsedge workloads build --owners-file configs/confirm_owners.txt     # W1, W2, W4
uv run cpsedge attacks build --owners-file configs/confirm_owners.txt       # W3a–W3e
uv run cpsedge store load --owners-file configs/confirm_owners.txt --fresh  # record store
uv run cpsedge policy load-gold                                             # owners' gold policies
uv run cpsedge run --config configs/rq1/confirm.yaml --jobs 4               # RQ1
uv run python -m cpsedge.harness.rq2 --config configs/rq2/confirm.yaml --jobs 4   # RQ2
uv run cpsedge run --config configs/rq3/confirm.yaml --jobs 4               # RQ3
uv run python -m cpsedge.harness.rq4 --config configs/rq4/confirm.yaml --jobs 4   # RQ4
uv run python -m cpsedge.harness.rq5 --config configs/rq5/confirm.yaml      # RQ5
uv run python -m cpsedge.harness.rq6 --config configs/rq6/confirm.yaml      # RQ6
```

`cpsedge run` accepts RQ1 and RQ3 configs only; RQ2, RQ4, RQ5 and RQ6 have their own runner modules.

The exact sequence and arguments used for the confirmatory run are in `scripts/prep_confirm.ps1` and
`scripts/prep_confirm2.ps1`; every option is listed by `uv run cpsedge <command> --help`.
On Windows, set `$env:PYTHONIOENCODING="utf-8"` in PowerShell before running `cpsedge device ... --help`; the help
text contains Greek letters that a legacy code page cannot print.

### 3. Runs and result bundles

Each of these runners writes a bundle `results/bundles/<time>-v<version>-<name>/` with the tables in
`results/tables/*.csv`, the configuration and its SHA-256, the environment and `run_meta.json`. The bundles of
the paper are on Zenodo.

| Run | Config |
|---|---|
| RQ1 confirmatory, LLM arm | `configs/rq1/confirm.yaml`, `confirm_home.yaml`, `confirm_llm_qwen.yaml`, `confirm_llm_gptoss.yaml` |
| RQ3 confirmatory | `configs/rq3/confirm.yaml` with `cpsedge run` |
| RQ2, RQ4, RQ5, RQ6 confirmatory | `configs/rqN/confirm.yaml` with `python -m cpsedge.harness.rqN` (N = 2, 4, 5, 6) |
| Supplementary E01–E06, E08, E10 | `configs/explore/eXX/`, driven by `scripts/explore/run_eXX.ps1` |
| Supplementary E07 | analysis only, no config: `scripts/explore/e07_h3_support.py` on the RQ3 curves bundle |
| Supplementary E09 | configs generated by `scripts/explore/e01_configs.py --exp e09`, driven by `scripts/explore/run_e09.ps1` |

The `scripts/explore/run_e*.ps1` scripts use hard-coded paths (`E:\CPS_local\...`); change them to match your machine.

The plan and results of each supplementary experiment are in `notes/explore/EXX_PLAN_*.md` and
`notes/explore/RESULTS_EXX.md`.

## Field study (Android)

`android/` holds the on-device M6 code; the server and export are `cpsedge field serve` and
`cpsedge field export`. On the phone, home is learned locally (median of night fixes) and never uploaded; each GPS
fix is frozen into GEOFENCE and GEOFENCE-CP sets. Outside work hours only the sets are uploaded; in work hours a
fix clearly away from home is uploaded with its coordinates and every other fix is sealed (AES-GCM, keys held by
the phone). The upload rule is pre-registered as PREREG X7. Field data are not released.

## Licence and citation

Code: MIT (`LICENSE`). Data, benchmark and pre-registration: CC BY 4.0 (`LICENSE-DATA.md`).
If you use this work, please cite it as in `CITATION.cff`, and cite ExtraSensory:

> Y. Vaizman, K. Ellis, G. Lanckriet, "Recognizing Detailed Human Context in the Wild from Smartphones and
> Smartwatches," *IEEE Pervasive Computing*, 16(4), 2017.
