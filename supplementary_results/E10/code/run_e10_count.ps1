# E10 steps 1-3: preflight, cache backup, prompt count for both models (no model call), estimate.
# Log: logs\e10_status.log. Stops before any model call; the real run is run_e10.ps1 (after the estimate is reported).
$ErrorActionPreference = "Continue"
Set-Location E:\CPS_local\cps-edge
New-Item -ItemType Directory -Force logs, cache\llm\count, results\explore\e10, E:\CPS_local\TN-bo-sung\E10 | Out-Null
$st = "logs\e10_status.log"
"E10 count start $(Get-Date -Format s) commit $(git rev-parse --short HEAD)" | Set-Content $st
function Stop-E10($m) { "STOP: $m" | Add-Content $st; exit 1 }

# preflight
foreach ($d in "results\rq1_llm_qwen_confirm", "results\rq1_llm_gptoss_confirm") {
    if (Test-Path $d) { Stop-E10 "$d exists: ask Lam before overwriting" }
}
if ($env:CPSEDGE_LLM_URL -and $env:CPSEDGE_LLM_URL -notmatch "localhost|127\.0\.0\.1") { Stop-E10 "CPSEDGE_LLM_URL = $env:CPSEDGE_LLM_URL" }
if (Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'cpsedge' -and $_.ProcessId -ne $PID }) { Stop-E10 "a cpsedge process is running" }
if (-not (Test-Path cache\llm\llm_cache.sqlite)) { Stop-E10 "cache\llm\llm_cache.sqlite missing" }

# 1. backup
$bk = "cache\llm\llm_cache_backup_20261220.sqlite"
Copy-Item cache\llm\llm_cache.sqlite $bk -Force
$h1 = (Get-FileHash cache\llm\llm_cache.sqlite).Hash; $h2 = (Get-FileHash $bk).Hash
"cache backup $bk sha256 $h1 equal: $($h1 -eq $h2)" | Add-Content $st
if ($h1 -ne $h2) { Stop-E10 "backup differs" }

# provenance for RESULTS_E10.md
git log --format="%h %ad %s" --date=short -L '/^SYSTEM = (/,/^)/:src/cpsedge/pdp/evaluators/llm_eval.py' *> logs\e10_system_history.log
"ollama: $(ollama --version 2>&1)" | Add-Content $st
ollama list *> logs\e10_ollama_list.log

# 2. count (copy of the cache, own output dir, env vars removed afterwards)
Copy-Item cache\llm\llm_cache.sqlite cache\llm\count\llm_cache.sqlite -Force
foreach ($alias in "qwen", "gptoss") {
    Remove-Item "results\explore\e10\keys_$alias.*.jsonl" -ErrorAction SilentlyContinue
    try {
        $env:CPSEDGE_LLM_CACHE = "cache/llm/count"
        $env:CPSEDGE_LLM_COUNT_ONLY = "results/explore/e10/keys_$alias"
        uv run cpsedge run --config "configs/explore/e10/count_$alias.yaml" --jobs 10 --no-bundle *> "logs\e10_count_$alias.log"
        $c = $LASTEXITCODE
    } finally {
        Remove-Item Env:CPSEDGE_LLM_CACHE, Env:CPSEDGE_LLM_COUNT_ONLY -ErrorAction SilentlyContinue
    }
    "count $alias exit $c $(Get-Date -Format s)" | Add-Content $st
    if ($c -ne 0) { Stop-E10 "count $alias" }
}
# 3. counts + estimate
uv run python scripts/explore/e10_count.py *> logs\e10_count.log
"e10_count exit $LASTEXITCODE" | Add-Content $st
$h3 = (Get-FileHash cache\llm\llm_cache.sqlite).Hash
"real cache unchanged by the count: $($h1 -eq $h3)" | Add-Content $st
Copy-Item results\explore\e10\prompt_count_*.csv, results\explore\e10\E10_estimate.json E:\CPS_local\TN-bo-sung\E10\ -Force
"COUNT DONE $(Get-Date -Format s): report the estimate before running run_e10.ps1" | Add-Content $st
