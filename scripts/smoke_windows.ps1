# HINATA Windows smoke test (no model required).
# Run from the repo root in PowerShell:
#   powershell -ExecutionPolicy Bypass -File .\scripts\smoke_windows.ps1

$ErrorActionPreference = "Stop"
$failed = 0

function Run-Check([string]$Name, [scriptblock]$Block) {
  Write-Host "`n==> $Name"
  try {
    & $Block
    Write-Host "[PASS] $Name"
  } catch {
    Write-Host "[FAIL] $Name"
    Write-Host $_
    $script:failed += 1
  }
}

Write-Host "HINATA Windows smoke test"
Write-Host "Python: $((python --version) 2>&1)"
Write-Host "Repo: $(Get-Location)"

Run-Check "CLI version" { python -m hinata --version }
Run-Check "Status (no model check)" { python -m hinata status --no-model-check | Out-Host }
Run-Check "Doctor" { python -m hinata doctor | Out-Host }
Run-Check "Hero demo (no model)" { python scripts/demo_hero_workflow.py | Select-Object -Last 20 | Out-Host }
Run-Check "Unit tests" { python scripts/run_tests.py | Select-Object -Last 10 | Out-Host }

Write-Host "`nResult: $failed check(s) failed"
if ($failed -gt 0) { exit 1 }
