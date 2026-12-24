# E02: replay the confirmatory RQ5 run from a COPY of the LLM cache, offline, with --audit-home.
# Run from E:\CPS_local\cps-edge. Log: logs\e02_status.log
$ErrorActionPreference = "Continue"
Set-Location E:\CPS_local\cps-edge
New-Item -ItemType Directory -Force logs, cache\explore, results\explore\e02, E:\CPS_local\TN-bo-sung\E02 | Out-Null
$st = "logs\e02_status.log"
"start $(Get-Date -Format s)" | Set-Content $st

# 1. cache copy (the original cache is never opened by this run)
Copy-Item cache\llm\rq5_cache.sqlite cache\explore\rq5_cache_e02.sqlite -Force
$h0 = (Get-FileHash cache\llm\rq5_cache.sqlite).Hash
"cache original sha256 $h0" | Add-Content $st

$env:CPSEDGE_RQ5_CACHE = "cache/explore/rq5_cache_e02.sqlite"
$env:CPSEDGE_LLM_OFFLINE = "1"
$env:CPSEDGE_LLM_URL = "http://127.0.0.1:9"

# 2. replay
uv run python -m cpsedge.harness.rq5 --config configs/explore/e02/rq5_audit.yaml --no-bundle --audit-home *> logs\e02_run.log
"run exit $LASTEXITCODE $(Get-Date -Format s)" | Add-Content $st

# 3. summarize + checks
uv run python scripts/explore/e02_summarize.py *> logs\e02_summary.log
"summarize exit $LASTEXITCODE $(Get-Date -Format s)" | Add-Content $st

$h1 = (Get-FileHash cache\llm\rq5_cache.sqlite).Hash
"cache original unchanged: $($h0 -eq $h1)" | Add-Content $st

# 4. copies for the advisors (no run/ folder: it holds dialogs and candidates)
Copy-Item results\explore\e02\*.csv E:\CPS_local\TN-bo-sung\E02\ -Force
Copy-Item notes\explore\E02_PLAN_2026-12-19.md, notes\explore\QUESTIONS_FOR_LAM.md E:\CPS_local\TN-bo-sung\E02\ -Force
New-Item -ItemType Directory -Force E:\CPS_local\TN-bo-sung\E02\logs | Out-Null
Copy-Item logs\e02_summary.log, $st E:\CPS_local\TN-bo-sung\E02\logs\ -Force
"DONE $(Get-Date -Format s)" | Add-Content $st