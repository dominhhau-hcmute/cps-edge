$ErrorActionPreference = "Stop"
$O = "configs/confirm_owners.txt"
$W = "data/workloads_confirm"
$A = "$W/assignment.csv"
function step($name, [scriptblock]$cmd) { Write-Host "=== $name $(Get-Date -Format HH:mm:ss)"; & $cmd; if ($LASTEXITCODE) { throw "$name failed ($LASTEXITCODE)" } }
step "workloads"       { uv run cpsedge workloads build --owners-file $O --out $W }
step "gold policies"   { uv run cpsedge policy load-gold --assignment $A }
step "attacks"         { uv run cpsedge attacks build --owners-file $O --assignment $A --out $W }
step "home policies"   { uv run cpsedge policy load-gold --assignment $A --template G-H0 --templates bench/sensitivity --store store/policy_home.sqlite }
step "home attacks"    { uv run cpsedge attacks build --owners-file $O --assignment $A --template G-H0 --templates bench/sensitivity --out $W/home }
step "inventory"       { uv run python scripts/confirm_inventory.py }
Write-Host "=== DONE $(Get-Date -Format HH:mm:ss)"
