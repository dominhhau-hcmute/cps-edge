# E08: span-harness reproduction check, trial (2 owners), full block run. Log: logs\e08_status.log
$ErrorActionPreference = "Continue"
Set-Location E:\CPS_local\cps-edge
New-Item -ItemType Directory -Force logs, E:\CPS_local\TN-bo-sung\E08 | Out-Null
$st = "logs\e08_status.log"
"E08 start $(Get-Date -Format s) commit $(git rev-parse --short HEAD)" | Set-Content $st
if (Test-Path results\explore\e08\spans_check\0.2.0\gap_attack.csv) { "spans run skipped (already done)" | Add-Content $st } else {
uv run python -m cpsedge.harness.rq4 --config configs/explore/e08/rq4_spans_check.yaml --jobs 10 --no-bundle *> logs\e08_spans.log
"spans run exit $LASTEXITCODE $(Get-Date -Format s)" | Add-Content $st }
uv run python scripts/explore/e08_check_spans.py *> logs\e08_spans_check.log
$c = $LASTEXITCODE
"spans check exit $c" | Add-Content $st
Get-Content logs\e08_spans_check.log | ForEach-Object { "  $_" } | Add-Content $st
if ($c -ne 0) { "STOP: the span harness no longer reproduces RQ4 confirm" | Add-Content $st; exit 1 }
uv run python -m cpsedge.harness.rq4_blocks --config configs/explore/e08/rq4_blocks.yaml --jobs 10 --owners es_00eabed2,es_098a72a5 --no-bundle *> logs\e08_trial.log
$c = $LASTEXITCODE
"trial exit $c $(Get-Date -Format s) (2 owners: code check only, AUCs not read)" | Add-Content $st
if ($c -ne 0) { "STOP: trial failed (see logs\e08_trial.log)" | Add-Content $st; exit 1 }
uv run python -m cpsedge.harness.rq4_blocks --config configs/explore/e08/rq4_blocks.yaml --jobs 10 --purpose "E08 fixed targets" *> logs\e08_run.log
"run exit $LASTEXITCODE $(Get-Date -Format s)" | Add-Content $st
$d = "E:\CPS_local\TN-bo-sung\E08"
Copy-Item results\explore\e08\0.2.0\E08_*.csv $d -Force
Get-ChildItem results\bundles -Directory | Where-Object { $_.Name -match "rq4blocks-explore-e08" } | Select-Object -ExpandProperty Name | Set-Content "$d\bundles_E08.txt"
Copy-Item notes\explore\E08_PLAN_2026-12-20.md $d -Force
New-Item -ItemType Directory -Force "$d\logs" | Out-Null
Copy-Item logs\e08_spans_check.log, logs\e08_run.log, $st "$d\logs" -Force
"DONE $(Get-Date -Format s)" | Add-Content $st
