# E03 step 7: G-H0 reference run with the frozen code (before any BIND-* change). Log: logs\e03_status.log
$ErrorActionPreference = "Continue"
Set-Location E:\CPS_local\cps-edge
New-Item -ItemType Directory -Force logs, E:\CPS_local\TN-bo-sung\E03 | Out-Null
$st = "logs\e03_status.log"
"home_ref start $(Get-Date -Format s) commit $(git rev-parse --short HEAD)" | Set-Content $st
uv run cpsedge run --config configs/explore/e03/home_ref.yaml --jobs 10 --purpose "E03 home_ref (before code change)" *> logs\e03_home_ref.log
"home_ref exit $LASTEXITCODE $(Get-Date -Format s)" | Add-Content $st
"DONE $(Get-Date -Format s)" | Add-Content $st
