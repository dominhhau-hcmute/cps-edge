$ErrorActionPreference = "Stop"
$O = "configs/confirm_owners.txt"
$W = "data/workloads_confirm"
$A = "$W/assignment.csv"
function step($name, [scriptblock]$cmd) { Write-Host "=== $name $(Get-Date -Format HH:mm:ss)"; & $cmd; if ($LASTEXITCODE) { throw "$name failed ($LASTEXITCODE)" } }
step "calibrate aci"   { uv run cpsedge device calibrate --method aci --owners-file $O --purpose "confirm RQ1-RQ3" }
step "geofence"        { uv run cpsedge device geofence --acc 50 --owners-file $O }
step "threshold"       { uv run cpsedge device threshold --owners-file $O }
step "store aci"       { uv run cpsedge store load --owners-file $O }
step "store threshold" { uv run cpsedge store load --method threshold    --store store/records_threshold.sqlite    --owners-file $O }
step "store geofence"  { uv run cpsedge store load --method geofence_a50 --store store/records_geofence_a50.sqlite --owners-file $O }
step "store mondrian"  { uv run cpsedge store load --method mondrian_geo --store store/records_mondrian_geo.sqlite --owners-file $O }
step "workloads"       { uv run cpsedge workloads build --owners-file $O --out $W }
step "gold policies"   { uv run cpsedge policy load-gold --assignment $A }
step "attacks"         { uv run cpsedge attacks build --owners-file $O --assignment $A --out $W }
step "home policies"   { uv run cpsedge policy load-gold --assignment $A --template G-H0 --templates bench/sensitivity --store store/policy_home.sqlite }
step "home attacks"    { uv run cpsedge attacks build --owners-file $O --assignment $A --template G-H0 --templates bench/sensitivity --out $W/home }
step "inventory"       { uv run python scripts/confirm_inventory.py }
Write-Host "=== DONE $(Get-Date -Format HH:mm:ss)"
