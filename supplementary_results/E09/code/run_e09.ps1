# E09: build the two tags (trial on 2 owners first), 4 configs, RQ1/RQ3 runs, summaries. Log: logs\e09_status.log
$ErrorActionPreference = "Continue"
Set-Location E:\CPS_local\cps-edge
New-Item -ItemType Directory -Force logs, E:\CPS_local\TN-bo-sung\E09 | Out-Null
$st = "logs\e09_status.log"
"E09 start $(Get-Date -Format s) commit $(git rev-parse --short HEAD)" | Set-Content $st
function Stop-E09($m) { "STOP: $m" | Add-Content $st; exit 1 }
function Hash-E01 {
    $f = @(Get-ChildItem data\annotations -Directory -Filter "e01_*" | Get-ChildItem -File) + @(Get-ChildItem store\explore -File -Filter "records_e01_*.sqlite")
    $f | Sort-Object FullName | Get-FileHash | ForEach-Object { "$($_.Hash) $($_.Path)" }
}
Hash-E01 | Set-Content logs\e09_e01_hash_before.txt

uv run python scripts/explore/e01_build.py --tags e09_best_online,e09_best_post --owners es_00eabed2,es_098a72a5 --no-bundle *> logs\e09_build_trial.log
"build trial exit $LASTEXITCODE" | Add-Content $st
if ($LASTEXITCODE -ne 0) { Stop-E09 "build trial" }
uv run python scripts/explore/e01_build.py --tags e09_best_online,e09_best_post --owners-file configs/confirm_owners.txt *> logs\e09_build.log
"build exit $LASTEXITCODE $(Get-Date -Format s)" | Add-Content $st
if ($LASTEXITCODE -ne 0) { Stop-E09 "build" }
uv run python scripts/explore/e01_configs.py --exp e09 *> logs\e09_configs.log
$cfgs = Get-ChildItem configs\explore\e09\*.yaml
"configs: $($cfgs.Count)" | Add-Content $st
if ($cfgs.Count -ne 4) { Stop-E09 "need 4 configs" }
foreach ($c in $cfgs) {
    uv run cpsedge run --config "configs/explore/e09/$($c.Name)" --jobs 10 --purpose "E09 best guess in set" *> "logs\e09_run_$($c.BaseName).log"
    "run $($c.Name) exit $LASTEXITCODE $(Get-Date -Format s)" | Add-Content $st
    if ($LASTEXITCODE -ne 0) { Stop-E09 "run $($c.Name)" }
}
uv run python scripts/explore/e01_summarize.py --exp e09 *> logs\e09_summary_base.log
"e01_summarize --exp e09 exit $LASTEXITCODE" | Add-Content $st
uv run python scripts/explore/e09_summarize.py *> logs\e09_summary.log
"e09_summarize exit $LASTEXITCODE" | Add-Content $st
Hash-E01 | Set-Content logs\e09_e01_hash_after.txt
$same = ((Get-Content logs\e09_e01_hash_before.txt) -join "`n") -eq ((Get-Content logs\e09_e01_hash_after.txt) -join "`n")
"E01 annotations and stores unchanged: $same" | Add-Content $st

$d = "E:\CPS_local\TN-bo-sung\E09"
Copy-Item results\explore\e09\E09_*.csv, results\explore\e09\evidence.csv $d -Force
if (Test-Path results\explore\e09\reproduction_notes.txt) { Copy-Item results\explore\e09\reproduction_notes.txt $d -Force }
Get-ChildItem results\bundles -Directory | Where-Object { $_.Name -match "e09" } | Select-Object -ExpandProperty Name | Set-Content "$d\bundles_E09.txt"
Copy-Item notes\explore\E09_PLAN_2026-12-20.md $d -Force
New-Item -ItemType Directory -Force "$d\logs" | Out-Null
Copy-Item logs\e09_summary_base.log, logs\e09_summary.log, $st "$d\logs" -Force
"DONE $(Get-Date -Format s)" | Add-Content $st
