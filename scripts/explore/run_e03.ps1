# E03: trial (2 owners, no bundle), main (G-01..G-06), home (G-H0), summarize. Log: logs\e03_status.log
$ErrorActionPreference = "Continue"
Set-Location E:\CPS_local\cps-edge
New-Item -ItemType Directory -Force logs, E:\CPS_local\TN-bo-sung\E03 | Out-Null
$st = "logs\e03_status.log"
"E03 start $(Get-Date -Format s) commit $(git rev-parse --short HEAD)" | Add-Content $st

uv run cpsedge run --config configs/explore/e03/main.yaml --jobs 10 --owners es_00eabed2,es_098a72a5 --no-bundle *> logs\e03_trial.log
"trial exit $LASTEXITCODE $(Get-Date -Format s)" | Add-Content $st
if ($LASTEXITCODE -ne 0) { "STOP: trial failed (see logs\e03_trial.log)" | Add-Content $st; exit 1 }

uv run cpsedge run --config configs/explore/e03/main.yaml --jobs 10 --purpose "E03 binding factorial" *> logs\e03_main.log
"main exit $LASTEXITCODE $(Get-Date -Format s)" | Add-Content $st

uv run cpsedge run --config configs/explore/e03/home.yaml --jobs 10 --purpose "E03 binding factorial, G-H0" *> logs\e03_home.log
"home exit $LASTEXITCODE $(Get-Date -Format s)" | Add-Content $st

uv run python scripts/explore/e03_summarize.py *> logs\e03_summary.log
"summarize exit $LASTEXITCODE $(Get-Date -Format s)" | Add-Content $st

Get-ChildItem results\bundles -Directory | Where-Object { $_.Name -match "explore-e03" } | Select-Object -ExpandProperty Name | Set-Content E:\CPS_local\TN-bo-sung\E03\bundles_E03.txt
Copy-Item results\explore\e03\E03_*.csv E:\CPS_local\TN-bo-sung\E03\ -Force
Copy-Item notes\explore\E03_PLAN_2026-12-19.md, notes\explore\QUESTIONS_FOR_LAM.md E:\CPS_local\TN-bo-sung\E03\ -Force
New-Item -ItemType Directory -Force E:\CPS_local\TN-bo-sung\E03\logs | Out-Null
Copy-Item logs\e03_summary.log, $st E:\CPS_local\TN-bo-sung\E03\logs\ -Force
"DONE $(Get-Date -Format s)" | Add-Content $st
