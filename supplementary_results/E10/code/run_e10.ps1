# E10 step 4-5: the real runs (one model at a time), then the summary. Log: logs\e10_status.log
# Rerunnable: prompts already cached are not asked again.
$ErrorActionPreference = "Continue"
Set-Location E:\CPS_local\cps-edge
$st = "logs\e10_status.log"
"E10 run start $(Get-Date -Format s) commit $(git rev-parse --short HEAD)" | Add-Content $st
function Stop-E10($m) { "STOP: $m" | Add-Content $st; exit 1 }
if ($env:CPSEDGE_LLM_COUNT_ONLY -or $env:CPSEDGE_LLM_CACHE) { Stop-E10 "count-mode variables still set" }
if ($env:CPSEDGE_LLM_URL -and $env:CPSEDGE_LLM_URL -notmatch "localhost|127\.0\.0\.1") { Stop-E10 "CPSEDGE_LLM_URL = $env:CPSEDGE_LLM_URL" }
uv run cpsedge llm check --model qwen2.5:32b gpt-oss:20b *> logs\e10_llm_check.log
"llm check exit $LASTEXITCODE" | Add-Content $st
if (Select-String -Path logs\e10_llm_check.log -Pattern "ERROR" -Quiet) { Stop-E10 "llm check reported ERROR" }
foreach ($alias in "qwen", "gptoss") {
    $m = @{ qwen = "qwen"; gptoss = "gpt-oss" }[$alias]
    uv run cpsedge run --config "configs/rq1/confirm_llm_$alias.yaml" --jobs 4 --purpose "E10 LLM decider $m, PREREG 7.5" *> "logs\e10_run_$alias.log"
    $c = $LASTEXITCODE
    "run $alias exit $c $(Get-Date -Format s)" | Add-Content $st
    if ($c -ne 0) { Stop-E10 "run $alias (exit $c): rerun this script, cached prompts are not asked again" }
}
uv run python scripts/explore/e10_summarize.py *> logs\e10_summary.log
"e10_summarize exit $LASTEXITCODE" | Add-Content $st
$d = "E:\CPS_local\TN-bo-sung\E10"
Copy-Item results\explore\e10\E10_*.csv, results\explore\e10\E10_*.json, results\explore\e10\prompt_count_*.csv $d -Force
Get-ChildItem results\bundles -Directory | Where-Object { $_.Name -match "confirm-llm" } | Select-Object -ExpandProperty Name | Set-Content "$d\bundles_E10.txt"
Copy-Item notes\explore\E10_PLAN_2026-12-20.md $d -Force
New-Item -ItemType Directory -Force "$d\logs" | Out-Null
Copy-Item logs\e10_summary.log, logs\e10_llm_check.log, logs\e10_ollama_list.log, logs\e10_system_history.log, $st "$d\logs" -Force
"DONE $(Get-Date -Format s)" | Add-Content $st
