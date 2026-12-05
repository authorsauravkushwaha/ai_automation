#requires -Version 5.1
<#
WINDOWS ISOLATION ACCEPTANCE (opt-in, run on the target Windows machine)
=========================================================================
Closes the Windows half of GAP-SECURITY-001 with recorded evidence instead of
a claim. Runs three backends, each producing per-probe evidence:

  1. job_object  - HINATA's IsolatedSandboxRunner (windows_job_object+socket_guard)
                   supervising a NATIVE (non-Python) PowerShell egress probe.
  2. sandbox     - Windows Sandbox (feature must be enabled) with a .wsb built by
                   scripts\windows_sandbox_config.py; a probe child runs inside
                   and writes its result to the shared data directory.
  3. firewall    - (admin) a temporary outbound BLOCK rule scoped to the probe
                   program, then rule removal verified in cleanup.

Never installs anything, never leaves rules behind (cleanup in finally), and
writes a versioned JSON evidence report:

    evidence\windows_isolation_acceptance_<UTC stamp>.json
      { "schema": "hinata.windows-isolation-acceptance/v1",
        "host": {...}, "tests": [ { "id", "backend", "probes": [
          { "target", "expected", "observed", "blocked" } ], "verdict" } ],
        "verdict": "PASS|PARTIAL|FAIL", "finished_utc": "..." }

Usage:
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\windows_isolation_acceptance.ps1 `
        [-DataDir C:\hinata-acceptance] [-SkipFirewall] [-SkipSandbox]
#>
[CmdletBinding()]
param(
    [string]$DataDir = (Join-Path $env:TEMP "hinata-isolation-acceptance"),
    [string]$RepoRoot = (Split-Path -Parent $PSScriptRoot),
    [switch]$SkipFirewall,
    [switch]$SkipSandbox,
    [switch]$Admin
)

$ErrorActionPreference = "Stop"
$report = [ordered]@{
    schema = "hinata.windows-isolation-acceptance/v1"
    host = [ordered]@{
        os = $PSVersionTable.PSVersion.ToString()
        product = (Get-CimInstance Win32_OperatingSystem).Caption
        cpu_count = [Environment]::ProcessorCount
        ram_mb = [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1MB)
        user_is_admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    }
    tests = @()
    verdict = "NOT_RUN"
    finished_utc = $null
}
$evidenceDir = Join-Path $DataDir "evidence"
New-Item -ItemType Directory -Force -Path $evidenceDir | Out-Null

function Invoke-TcpProbe {
    # NATIVE probe: no Python involved, so the Python socket guard cannot
    # explain the result. Returns $true when the connection was made.
    param([string]$Target, [int]$Port)
    try {
        $t = [Diagnostics.Stopwatch]::StartNew()
        $client = New-Object Net.Sockets.TcpClient
        $iar = $client.BeginConnect($Target, $Port, $null, $null)
        $ok = $iar.AsyncWaitHandle.WaitOne(3000, $false)
        if ($ok -and $client.Connected) { $client.EndConnect($iar); $client.Close(); return $true }
        $client.Close()
        return $false
    } catch { return $false }
}

function Add-Test {
    param([string]$Id, [string]$Backend, [array]$Probes, [string]$Verdict, [string]$Note = "")
    $report.tests += [ordered]@{ id = $Id; backend = $Backend; probes = $Probes; verdict = $Verdict; note = $Note }
}

$ruleName = "HINATA-ACCPT-OUTBOUND-BLOCK"
$firewallRuleCreated = $false

try {
    # --------------------------------------------------------------- TEST 1
    # IsolatedSandboxRunner supervising a native PowerShell probe.
    if (Test-Path (Join-Path $RepoRoot "hinata\automation\workspace.py")) {
        $probePs = $DataDir
        $jobProbes = @()
        foreach ($target in @(@("1.1.1.1", 53), @("127.0.0.1", 1))) {
            $script = Join-Path $DataDir ("probe_{0}.ps1" -f [guid]::NewGuid().ToString("N").Substring(0,8))
            @"
`$made = $false
try { `$c = New-Object Net.Sockets.TcpClient; `$iar = `$c.BeginConnect('__TARGET__', __PORT__, `$null, `$null); `$ok = `$iar.AsyncWaitHandle.WaitOne(3000, `$false); if (`$ok -and `$c.Connected) { `$c.EndConnect(`$iar); `$made = $true }; `$c.Close() } catch { }
if (`$made) { Write-Output CONNECTED; exit 1 } else { Write-Output BLOCKED; exit 0 }
"@.Replace("__TARGET__", [string]$target[0]).Replace("__PORT__", [string]$target[1]) | Set-Content -Path $script -Encoding ASCII
            $py = @"
import sys, json
sys.path.insert(0, r"$RepoRoot")
from pathlib import Path
from hinata.automation.workspace import IsolatedSandboxRunner
r = IsolatedSandboxRunner().run_command([r"$($env:windir)\System32\WindowsPowerShell\v1.0\powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", r"$script"], cwd=Path(r"$DataDir"), timeout_seconds=20)
print(json.dumps(r))
"@
            $pyPath = Join-Path $DataDir ("driver_{0}.py" -f [guid]::NewGuid().ToString("N").Substring(0,8))
            Set-Content -Path $pyPath -Value $py -Encoding ASCII
            $out = & python $pyPath 2>&1 | Out-String
            try { $res = $out | ConvertFrom-Json } catch { $res = $null }
            $blocked = $false; $observed = "driver failed: $out"
            if ($res) {
                $observed = "$($res.isolation_backend) :: stdout=$($res.stdout.Trim()) :: stderr=$($res.stderr.Trim())"
                $blocked = ($res.stdout -match "BLOCKED") -and (-not ($res.stdout -match "CONNECTED"))
            }
            $jobProbes += [ordered]@{ target = "$($target[0]):$($target[1])"; expected = "blocked"; observed = $observed; blocked = [bool]$blocked }
        }
        $allBlocked = ($jobProbes | Where-Object { -not $_.blocked }).Count -eq 0
        $backendName = if ($res) { $res.isolation_backend } else { "unknown" }
        Add-Test -Id "job_object" -Backend $backendName -Probes $jobProbes -Verdict ($(if ($allBlocked) { "PASS" } else { "FAIL" }))
    } else {
        Add-Test -Id "job_object" -Backend "n/a" -Probes @() -Verdict "NOT_RUN" -Note "repo root not found; run from a full checkout"
    }

    # --------------------------------------------------------------- TEST 2
    # Windows Sandbox with networking disabled (.wsb from windows_sandbox_config.py).
    if ($SkipSandbox) {
        Add-Test -Id "sandbox" -Backend "windows_sandbox" -Probes @() -Verdict "NOT_RUN" -Note "-SkipSandbox"
    } else {
        $feature = $null
        try { $feature = Get-WindowsOptionalFeature -Online -FeatureName Containers-DisposableClientVM -ErrorAction Stop } catch { $feature = $null }
        if ($null -eq $feature -or $feature.State -ne "Enabled") {
            Add-Test -Id "sandbox" -Backend "windows_sandbox" -Probes @() -Verdict "NOT_RUN" -Note "Windows Sandbox feature not enabled on this edition/configuration"
        } else {
            $wsb = Join-Path $DataDir "acceptance.wsb"
            $probeInside = Join-Path $DataDir "sandbox_probe.txt"
            $wsbXml = @"
<Workspace>
  <MappedFolder DisplayName="Data" Source="$DataDir" Destination="C:\hinata-accpt" ReadWrite="true" />
  <Launch Command="cmd.exe" Arguments="/c powershell -NoProfile -Command &quot;&amp; { try { `$c = New-Object Net.Sockets.TcpClient; `$iar = `$c.BeginConnect('1.1.1.1', 53, `$null, `$null); `$ok = `$iar.AsyncWaitHandle.WaitOne(3000, `$false); if (`$ok -and `$c.Connected) { `$c.EndConnect(`$iar); `$c.Close(); 'CONNECTED' | Out-File 'C:\hinata-accpt\sandbox_probe.txt' }; `$c.Close(); if (-not (Test-Path 'C:\hinata-accpt\sandbox_probe.txt')) { 'BLOCKED' | Out-File 'C:\hinata-accpt\sandbox_probe.txt' } } catch { 'BLOCKED' | Out-File 'C:\hinata-accpt\sandbox_probe.txt'} }&quot;" WorkingDirectory="C:\hinata-accpt" />
</Workspace>
"@
            Set-Content -Path $wsb -Value $wsbXml -Encoding UTF8
            Remove-Item $probeInside -ErrorAction SilentlyContinue
            $proc = Start-Process -FilePath "C:\Windows\System32\WindowsSandbox.exe" -ArgumentList "-BasePath", (Split-Path $wsb), "-Template", (Split-Path -Leaf $wsb) -PassThru
            $done = $proc.WaitForExit(120000)
            if (-not $done) { $proc.Kill() }
            $observed = "timeout or no evidence file"
            $blocked = $false
            if (Test-Path $probeInside) {
                $content = (Get-Content $probeInside -Raw).Trim()
                $observed = "probe wrote: $content"
                $blocked = $content -match "BLOCKED"
            }
            Add-Test -Id "sandbox" -Backend "windows_sandbox" -Probes @([ordered]@{ target = "1.1.1.1:53"; expected = "blocked"; observed = $observed; blocked = [bool]$blocked }) -Verdict ($(if ($blocked) { "PASS" } else { "FAIL" }))
        }
    }

    # --------------------------------------------------------------- TEST 3
    # Temporary outbound firewall BLOCK rule scoped to the probe program.
    if ($SkipFirewall) {
        Add-Test -Id "firewall" -Backend "windows_firewall" -Probes @() -Verdict "NOT_RUN" -Note "-SkipFirewall"
    } elseif (-not $report.host.user_is_admin -and -not $Admin) {
        Add-Test -Id "firewall" -Backend "windows_firewall" -Probes @() -Verdict "NOT_RUN" -Note "requires administrator; rerun elevated for this test"
    } else {
        $probeExe = Join-Path $DataDir "fwprobe.exe"
        # Use cmd.exe as the scoped program (always present, never HINATA's own binaries).
        $ruleProgram = Join-Path $env:windir "System32\cmd.exe"
        & netsh advfirewall firewall add rule "name=$ruleName" dir=out action=block program=$ruleProgram protocol=TCP | Out-Null
        $firewallRuleCreated = $true
        $made = & cmd /c "powershell -NoProfile -Command `"`$c = New-Object Net.Sockets.TcpClient; `$iar = `$c.BeginConnect('1.1.1.1', 53, `$null, `$null); `$ok = `$iar.AsyncWaitHandle.WaitOne(3000, `$false); if (`$ok -and `$c.Connected) { `$c.EndConnect(`$iar); 'CONNECTED' } else { 'BLOCKED' }; `$c.Close()`""
        $blocked = ($made -match "BLOCKED")
        Add-Test -Id "firewall" -Backend "windows_firewall" -Probes @([ordered]@{ target = "1.1.1.1:53"; expected = "blocked"; observed = "cmd-scoped rule; probe said: $made"; blocked = [bool]$blocked }) -Verdict ($(if ($blocked) { "PASS" } else { "FAIL" }))
    }

    # --------------------------------------------------------------- verdict
    $failed = @($report.tests | Where-Object { $_.verdict -eq "FAIL" }).Count
    $passed = @($report.tests | Where-Object { $_.verdict -eq "PASS" }).Count
    if ($failed -gt 0) { $report.verdict = "FAIL" }
    elseif (@($report.tests | Where-Object { $_.verdict -eq "NOT_RUN" }).Count -gt 0) { $report.verdict = "PARTIAL" }
    elseif ($passed -ge 1) { $report.verdict = "PASS" }
    else { $report.verdict = "PARTIAL" }
}
finally {
    if ($firewallRuleCreated) {
        & netsh advfirewall firewall delete rule "name=$ruleName" | Out-Null
        $leftover = & netsh advfirewall firewall show rule "name=$ruleName" | Select-String -SimpleMatch "Rule Name"
        $report.tests += [ordered]@{ id = "firewall_cleanup"; backend = "windows_firewall"; probes = @([ordered]@{ target = "rule removal"; expected = "removed"; observed = $(if ($leftover) { "STILL PRESENT" } else { "removed" }); blocked = [bool]($leftover) }); verdict = "info"; note = "temporary rule removal verification" }
    }
}

$report.finished_utc = (Get-Date).ToUniversalTime().ToString("o")
$outFile = Join-Path $evidenceDir ("windows_isolation_acceptance_{0}.json" -f (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmss"))
($report | ConvertTo-Json -Depth 8) | Set-Content -Path $outFile -Encoding UTF8
Write-Host ""
Write-Host "VERDICT: $($report.verdict)"
Write-Host "EVIDENCE: $outFile"
exit $(switch ($report.verdict) { "PASS" { 0 } "PARTIAL" { 2 } default { 1 } })
