# E04: gold stores, A4 workloads, outage runs + healthy controls, summary. Log: logs\e04_status.log
$ErrorActionPreference = "Continue"
Set-Location E:\CPS_local\cps-edge
New-Item -ItemType Directory -Force logs, store\explore, E:\CPS_local\TN-bo-sung\E04 | Out-Null
$st = "logs\e04_status.log"
"E04 start $(Get-Date -Format s) commit $(git rev-parse --short HEAD)" | Set-Content $st
foreach ($t in "G-A4-01","G-A4-02","G-A4-03") {
    $ps = "store/explore/policy_$t.sqlite"
    if (Test-Path $ps) { "STOP: $ps already exists (load-gold needs a new store)" | Add-Content $st; exit 1 }
    uv run cpsedge policy load-gold --store $ps --templates bench/explore_a4 --template $t --assignment data/workloads_confirm/assignment.csv *> "logs\e04_gold_$t.log"
    "gold $t exit $LASTEXITCODE" | Add-Content $st
    if ($LASTEXITCODE -ne 0) { "STOP: load-gold $t" | Add-Content $st; exit 1 }
    uv run python scripts/explore/e04_build_workloads.py --template $t *> "logs\e04_build_$t.log"
    $b = $LASTEXITCODE
    "build $t exit $b $(Get-Date -Format s)" | Add-Content $st
    (Get-Content "logs\e04_build_$t.log" | Select-String "^${t}:|outage check") | ForEach-Object { "  $_" } | Add-Content $st
    if ($b -ne 0) { "STOP: build $t (exit 3 = no A4 or no control block: report to Lam)" | Add-Content $st; exit 1 }
    uv run cpsedge run --config "configs/explore/e04/$t.yaml" --jobs 10 --purpose "E04 provider outage $t" *> "logs\e04_run_$t.log"
    "run $t exit $LASTEXITCODE $(Get-Date -Format s)" | Add-Content $st
    if ($LASTEXITCODE -ne 0) { "STOP: run $t" | Add-Content $st; exit 1 }
    uv run cpsedge run --config "configs/explore/e04/${t}_healthy.yaml" --jobs 10 --purpose "E04 healthy control $t" *> "logs\e04_healthy_$t.log"
    "healthy $t exit $LASTEXITCODE $(Get-Date -Format s)" | Add-Content $st
    if ($LASTEXITCODE -ne 0) { "STOP: healthy $t" | Add-Content $st; exit 1 }
}
uv run python scripts/explore/e04_summarize.py *> logs\e04_summary.log
"summarize exit $LASTEXITCODE $(Get-Date -Format s)" | Add-Content $st

$d = "E:\CPS_local\TN-bo-sung\E04"
Get-FileHash store\explore\policy_G-A4-0*.sqlite | Format-Table Hash, Path | Out-File "$d\policy_store_sha256.txt"
Get-ChildItem results\bundles -Directory | Where-Object { $_.Name -match "explore-e04" } | Select-Object -ExpandProperty Name | Set-Content "$d\bundles_E04.txt"
Copy-Item results\explore\e04\E04_*.csv $d -Force
New-Item -ItemType Directory -Force "$d\templates", "$d\counts", "$d\logs" | Out-Null
Copy-Item bench\explore_a4\*.yaml "$d\templates" -Force
foreach ($t in "G-A4-01","G-A4-02","G-A4-03") { Copy-Item "data\workloads_explore\a4\$t\counts.csv" "$d\counts\counts_$t.csv" -Force }
Copy-Item notes\explore\E04_PLAN_2026-12-19.md, notes\explore\QUESTIONS_FOR_LAM.md $d -Force
Copy-Item logs\e04_summary.log, $st "$d\logs" -Force
"DONE $(Get-Date -Format s)" | Add-Content $st
