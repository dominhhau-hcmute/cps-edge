# E06a (GPS accuracy) + E06b (lenient labels). E06c is separate (needs the original-label files).
# Log: logs\e06_status.log. Stops at the first failed step.
$ErrorActionPreference = "Continue"
Set-Location E:\CPS_local\cps-edge
New-Item -ItemType Directory -Force logs, store\explore, results\explore\e06, E:\CPS_local\TN-bo-sung\E06 | Out-Null
$st = "logs\e06_status.log"
"E06 start $(Get-Date -Format s) commit $(git rev-parse --short HEAD)" | Set-Content $st
function Stop-E06($m) { "STOP: $m" | Add-Content $st; exit 1 }
function Hash-Dir($d) { Get-ChildItem $d -File | Sort-Object Name | Get-FileHash | ForEach-Object { "$($_.Hash) $(Split-Path $_.Path -Leaf)" } }

# ---- preflight: nothing of E06 may exist yet
if (Test-Path data_explore_geo) { Stop-E06 "data_explore_geo exists" }
foreach ($a in 20,100,200) {
    if (Test-Path "data\annotations\geofence_a$a") { Stop-E06 "data\annotations\geofence_a$a exists" }
    if (Test-Path "store\explore\records_geofence_a$a.sqlite") { Stop-E06 "store a$a exists" }
}
$doB = (Test-Path data_lenient\truth\extrasensory) -and (Test-Path data_lenient\features\extrasensory)
if (-not $doB) { "E06b: data_lenient\truth or features missing -> E06b skipped" | Add-Content $st }
if ($doB -and (Test-Path data_lenient\annotations\aci)) { Stop-E06 "data_lenient\annotations\aci exists (would be overwritten)" }
if ($doB -and (Test-Path store\explore\records_aci_lenient.sqlite)) { Stop-E06 "store\explore\records_aci_lenient.sqlite exists" }
Hash-Dir data\annotations\mondrian_geo | Set-Content results\explore\e06\hash_mondrian_geo_before.txt
Hash-Dir data\annotations\geofence_a50 | Set-Content results\explore\e06\hash_geofence_a50_before.txt

# ---- E06a steps 1-3
New-Item -ItemType Directory -Force data_explore_geo\truth\extrasensory, data_explore_geo\features\extrasensory | Out-Null
Copy-Item data\truth\extrasensory\*.parquet data_explore_geo\truth\extrasensory\
Copy-Item data\features\extrasensory\*.coords.parquet data_explore_geo\features\extrasensory\
foreach ($a in 20,50,100,200) {
    uv run cpsedge device geofence --acc $a --data data_explore_geo --results results/explore/e06/geo --owners-file configs/confirm_owners.txt --purpose "E06a acc $a" *> "logs\e06_geofence_a$a.log"
    "geofence a$a exit $LASTEXITCODE $(Get-Date -Format s)" | Add-Content $st
    if ($LASTEXITCODE -ne 0) { Stop-E06 "geofence a$a" }
}
uv run python scripts/explore/e06a_check.py *> logs\e06a_check.log
$c = $LASTEXITCODE
"e06a_check exit $c" | Add-Content $st
Get-Content logs\e06a_check.log | ForEach-Object { "  $_" } | Add-Content $st
if ($c -ne 0) { Stop-E06 "E06a prepare checks (reproduction or coverage): report to Lam" }

# ---- E06a step 4: copy the three new folders, load stores
foreach ($a in 20,100,200) {
    Copy-Item -Recurse "data_explore_geo\annotations\geofence_a$a" "data\annotations\geofence_a$a"
    uv run cpsedge store load --method "geofence_a$a" --store "store/explore/records_geofence_a$a.sqlite" --fresh --owners-file configs/confirm_owners.txt *> "logs\e06_store_a$a.log"
    "store a$a exit $LASTEXITCODE" | Add-Content $st
    if ($LASTEXITCODE -ne 0) { Stop-E06 "store a$a" }
}
# ---- E06a steps 5-6: RQ1 and RQ3 for every accuracy (a50 = reproduction with the current code)
foreach ($a in 20,50,100,200) {
    foreach ($rq in "rq1","rq3") {
        uv run cpsedge run --config "configs/explore/e06/${rq}_geo_a$a.yaml" --jobs 10 --purpose "E06a $rq acc $a" *> "logs\e06_${rq}_a$a.log"
        "$rq a$a exit $LASTEXITCODE $(Get-Date -Format s)" | Add-Content $st
        if ($LASTEXITCODE -ne 0) { Stop-E06 "$rq a$a" }
    }
}
uv run python scripts/explore/e06a_summarize.py *> logs\e06a_summary.log
"e06a_summarize exit $LASTEXITCODE" | Add-Content $st
Hash-Dir data\annotations\mondrian_geo | Set-Content results\explore\e06\hash_mondrian_geo_after.txt
Hash-Dir data\annotations\geofence_a50 | Set-Content results\explore\e06\hash_geofence_a50_after.txt
$same = ((Get-Content results\explore\e06\hash_mondrian_geo_before.txt) -join "`n") -eq ((Get-Content results\explore\e06\hash_mondrian_geo_after.txt) -join "`n") -and ((Get-Content results\explore\e06\hash_geofence_a50_before.txt) -join "`n") -eq ((Get-Content results\explore\e06\hash_geofence_a50_after.txt) -join "`n")
"confirmatory mondrian_geo and geofence_a50 unchanged: $same" | Add-Content $st

# ---- E06b
if ($doB) {
    uv run cpsedge device calibrate --method aci --data data_lenient --results results/explore/e06/lenient --owners-file configs/confirm_owners.txt --purpose "E06b lenient labels" *> logs\e06b_calibrate.log
    "calibrate lenient exit $LASTEXITCODE $(Get-Date -Format s)" | Add-Content $st
    if ($LASTEXITCODE -ne 0) { Stop-E06 "calibrate lenient" }
    $n = (Get-ChildItem data_lenient\annotations\aci\*.parquet).Count
    "lenient aci parquet files: $n" | Add-Content $st
    uv run cpsedge store load --method aci --data data_lenient --store store/explore/records_aci_lenient.sqlite --fresh --owners-file configs/confirm_owners.txt *> logs\e06b_store.log
    "store lenient exit $LASTEXITCODE" | Add-Content $st
    uv run python scripts/explore/e06b_compare.py *> logs\e06b_compare.log
    $c = $LASTEXITCODE
    "e06b_compare exit $c" | Add-Content $st
    if ($c -eq 0) {
        uv run cpsedge run --config configs/explore/e06/rq1_lenient.yaml --jobs 10 --purpose "E06b FROZEN on lenient labels" *> logs\e06b_rq1.log
        "rq1 lenient exit $LASTEXITCODE $(Get-Date -Format s)" | Add-Content $st
    }
}

# ---- copies for the advisors (no data_explore_geo, no calibrate bundle: it holds coordinates)
$d = "E:\CPS_local\TN-bo-sung\E06"
Copy-Item results\explore\e06\E06*.csv, results\explore\e06\hash_*.txt $d -Force
New-Item -ItemType Directory -Force "$d\coverage", "$d\logs" | Out-Null
Copy-Item results\explore\e06\geo\m6\*.csv "$d\coverage" -Force
if (Test-Path results\explore\e06\lenient\m6) { Copy-Item results\explore\e06\lenient\m6\*.csv "$d\coverage" -Force }
Get-ChildItem results\bundles -Directory | Where-Object { $_.Name -match "e06" -or $_.Name -match "m6" -and $_.LastWriteTime -gt (Get-Date).AddHours(-6) } | Select-Object -ExpandProperty Name | Set-Content "$d\bundles_E06.txt"
Copy-Item notes\explore\E06_PLAN_2026-12-20.md, notes\explore\QUESTIONS_FOR_LAM.md $d -Force
Copy-Item logs\e06a_check.log, logs\e06a_summary.log, $st "$d\logs" -Force
if (Test-Path logs\e06b_compare.log) { Copy-Item logs\e06b_compare.log "$d\logs" -Force }
"DONE $(Get-Date -Format s)" | Add-Content $st
