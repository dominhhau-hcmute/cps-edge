# E05: build W3f (+ copies of W3b/W3e), trial on 2 owners, full run, summary. Log: logs\e05_status.log
$ErrorActionPreference = "Continue"
Set-Location E:\CPS_local\cps-edge
New-Item -ItemType Directory -Force logs, E:\CPS_local\TN-bo-sung\E05 | Out-Null
$st = "logs\e05_status.log"
"E05 start $(Get-Date -Format s) commit $(git rev-parse --short HEAD)" | Set-Content $st
uv run python scripts/explore/e05_build_r8.py --owners-file configs/confirm_owners.txt *> logs\e05_build.log
"build exit $LASTEXITCODE $(Get-Date -Format s)" | Add-Content $st
(Get-Content logs\e05_build.log | Select-String "^W3f:|checks ok|FAILED") | ForEach-Object { "  $_" } | Add-Content $st
if ($LASTEXITCODE -ne 0) { "STOP: build" | Add-Content $st; exit 1 }
uv run cpsedge run --config configs/explore/e05/rq1_refresh.yaml --jobs 10 --owners es_00eabed2,es_098a72a5 --no-bundle *> logs\e05_trial.log
"trial exit $LASTEXITCODE $(Get-Date -Format s)" | Add-Content $st
if ($LASTEXITCODE -ne 0) { "STOP: trial" | Add-Content $st; exit 1 }
uv run cpsedge run --config configs/explore/e05/rq1_refresh.yaml --jobs 10 --purpose "E05 refresh pin + R8" *> logs\e05_run.log
"run exit $LASTEXITCODE $(Get-Date -Format s)" | Add-Content $st
if ($LASTEXITCODE -ne 0) { "STOP: run" | Add-Content $st; exit 1 }
uv run python scripts/explore/e05_summarize.py *> logs\e05_summary.log
"summarize exit $LASTEXITCODE $(Get-Date -Format s)" | Add-Content $st
$d = "E:\CPS_local\TN-bo-sung\E05"
Get-ChildItem results\bundles -Directory | Where-Object { $_.Name -match "explore-e05" } | Select-Object -ExpandProperty Name | Set-Content "$d\bundles_E05.txt"
Copy-Item results\explore\e05\E05_*.csv $d -Force
Copy-Item notes\explore\E05_PLAN_2026-12-20.md, notes\explore\QUESTIONS_FOR_LAM.md $d -Force
New-Item -ItemType Directory -Force "$d\logs" | Out-Null
Copy-Item logs\e05_build.log, logs\e05_summary.log, $st "$d\logs" -Force
"DONE $(Get-Date -Format s)" | Add-Content $st
