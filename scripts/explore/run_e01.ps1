$ErrorActionPreference = "Continue"
Set-Location E:\CPS_local\cps-edge
$env:PYTHONUTF8 = "1"; $env:PYTHONUNBUFFERED = "1"
$st = "logs\e01_status.txt"
"start $(Get-Date -Format s)" | Set-Content $st
function Fail($m) { "FAILED: $m  $(Get-Date -Format s)" | Add-Content $st; exit 1 }

if (Test-Path results\explore\e01) { Remove-Item results\explore\e01 -Recurse -Force }
uv run python scripts/explore/e01_build.py --tags all+A --owners-file configs/confirm_owners.txt --qhat-tol 1e-8 *> logs\e01_build.log
if ($LASTEXITCODE) { Fail "build exit $LASTEXITCODE (logs\e01_build.log)" }
"build ok  $(Get-Date -Format s)" | Add-Content $st

uv run python scripts/explore/e01_configs.py --with-a *> logs\e01_configs.log
$cfgs = Get-ChildItem configs\explore\e01\*.yaml | Sort-Object { $_.Name -notmatch "delay60_goff" }, Name
if ($cfgs.Count -ne 30) { Fail "need 30 configs, found $($cfgs.Count)" }

$i = 0
foreach ($c in $cfgs) {
    $i++
    uv run cpsedge run --config "configs/explore/e01/$($c.Name)" --jobs 10 --purpose "E01 label schedules" *> "logs\e01_$($c.BaseName).log"
    if ($LASTEXITCODE) { Fail "$($c.Name) exit $LASTEXITCODE (logs\e01_$($c.BaseName).log)" }
    "$i/30 ok  $($c.Name)  $(Get-Date -Format s)" | Add-Content $st
}

uv run python scripts/explore/e01_summarize.py --ref-rq1 results/bundles/20261126T175219-v0.2.0-rq1-confirm --ref-rq3 results/bundles/20261126T182250-v0.2.0-rq3-confirm *> logs\e01_summary.log
"summarize exit $LASTEXITCODE  $(Get-Date -Format s)" | Add-Content $st

New-Item -ItemType Directory -Force E:\CPS_local\TN-bo-sung\E01 | Out-Null
Copy-Item results\explore\e01\E01_summary.csv, results\explore\e01\E01_owners.csv, results\explore\e01\E01_checks.csv, results\explore\e01\evidence.csv, results\explore\e01\reproduction_notes.txt, notes\explore\E01_PLAN_2026-12-19.md, notes\explore\QUESTIONS_FOR_LAM.md, logs\e01_summary.log E:\CPS_local\TN-bo-sung\E01\ -ErrorAction SilentlyContinue
"DONE  $(Get-Date -Format s)" | Add-Content $st
