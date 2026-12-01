#requires -Version 5.1
<#
HARDWARE / DESKTOP ACCEPTANCE (opt-in, run on the target Windows machine)
==========================================================================
Closes the target-hardware half of GAP-HARDWARE-001 with recorded evidence.
Automated scenarios run themselves and capture measurements; scenarios that
require the owner's participation are marked MANUAL with exact steps and are
merged from -OwnerResults (a JSON file the owner completes) when supplied.

Automated:
  1. inventory        - microphone, speaker, display, UIA, WinForms presence.
  2. window_grounding - creates a known target window, grounds it via UIA by
                        title, reads a known text element, then mutates the
                        window and verifies a stale cached reference no longer
                        resolves (stale-screenshot/stale-target detection).
  3. resource_budget  - working-set + CPU delta across a scripted UI session,
                        asserted against -MaxWorkingSetMB (default 1024).
Manual (owner runs, then fills owner_results.json):
  4. voice_barge_in   - start a spoken reply, interrupt mid-speech with the
                        owner's voice, measure interrupt-to-silence latency.
  5. low_confidence   - speak a deliberately unclear prompt, confirm the
                        assistant asks a clarification instead of acting.

Never installs anything. Writes a versioned JSON evidence report:
    <DataDir>\evidence\hardware_acceptance_<UTC stamp>.json
      { "schema": "hinata.hardware-acceptance/v1", "host": {...},
        "tests": [ { "id", "mode": "auto|manual", "verdict", "evidence" } ],
        "verdict": "PASS|PARTIAL|FAIL|NOT_RUN", "finished_utc": "..." }

Usage:
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\hardware_acceptance.ps1 `
        [-DataDir C:\hinata-acceptance] [-MaxWorkingSetMB 1024] [-OwnerResults .\owner_results.json]
#>
[CmdletBinding()]
param(
    [string]$DataDir = (Join-Path $env:TEMP "hinata-hardware-acceptance"),
    [int]$MaxWorkingSetMB = 1024,
    [string]$OwnerResults = ""
)

$ErrorActionPreference = "Stop"
$report = [ordered]@{
    schema = "hinata.hardware-acceptance/v1"
    host = [ordered]@{
        product = (Get-CimInstance Win32_OperatingSystem).Caption
        cpu_count = [Environment]::ProcessorCount
        ram_mb = [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1MB)
    }
    tests = @()
    verdict = "NOT_RUN"
    finished_utc = $null
}
$evidenceDir = Join-Path $DataDir "evidence"
New-Item -ItemType Directory -Force -Path $evidenceDir | Out-Null

function Add-Test {
    param([string]$Id, [string]$Mode, [string]$Verdict, [object]$Evidence, [string]$Note = "")
    $report.tests += [ordered]@{ id = $Id; mode = $Mode; verdict = $Verdict; evidence = $Evidence; note = $Note }
}

try {
    # ------------------------------------------------------------- 1. inventory
    $micCount = 0
    try {
        $mics = Get-CimInstance Win32_SoundDevice | Where-Object { $_.Status -eq "OK" -and $_.ProductName -match "micro|mic|capture" }
        if ($null -eq $mics) {
            $mics = (Get-CimInstance -Namespace root/cimv2 -ClassName Win32_PnPEntity -ErrorAction SilentlyContinue) |
                Where-Object { $_.Name -match "microphone|mic" }
        }
        if ($mics) { $micCount = @($mics).Count }
    } catch { $micCount = -1 }
    $speakerCount = 0
    try {
        $spks = Get-CimInstance Win32_SoundDevice | Where-Object { $_.Status -eq "OK" }
        if ($spks) { $speakerCount = @($spks).Count }
    } catch { $speakerCount = -1 }
    $displayCount = 0
    try {
        $disps = Get-CimInstance Win32_DesktopMonitor -ErrorAction SilentlyContinue
        if ($disps) { $displayCount = @($disps).Count }
    } catch { $displayCount = -1 }
    $uiaOk = $false
    try {
        Add-Type -AssemblyName UIAutomationClient | Out-Null
        $uiaOk = $true
    } catch { $uiaOk = $false }
    $wfOk = $false
    try { Add-Type -AssemblyName System.Windows.Forms | Out-Null; $wfOk = $true } catch { $wfOk = $false }

    $inventoryOk = ($micCount -ge 0) -and ($speakerCount -ge 1) -and ($displayCount -ge 1) -and $uiaOk -and $wfOk
    Add-Test -Id "inventory" -Mode "auto" -Verdict ($(if ($inventoryOk) { "PASS" } else { "FAIL" })) `
        -Evidence [ordered]@{ microphones = $micCount; sound_devices = $speakerCount; displays = $displayCount; uia_available = $uiaOk; winforms_available = $wfOk } `
        -Note "negative counts mean the query itself failed; verify drivers"

    # ------------------------------------------------------------- 2. window grounding
    if (-not ($uiaOk -and $wfOk)) {
        Add-Test -Id "window_grounding" -Mode "auto" -Verdict "NOT_RUN" -Evidence $null -Note "UIA or WinForms unavailable"
    } else {
        try {
            $form = New-Object Windows.Forms.Form
            $form.Text = "HINATA ACCEPTANCE TARGET"
            $label = New-Object Windows.Forms.Label
            $label.Text = "GROUNDING-TOKEN-7741"
            $label.Location = New-Object Drawing.Point(10, 10)
            $label.AutoSize = $true
            $form.Controls.Add($label)
            $form.Size = New-Object Drawing.Size(360, 140)
            $form.Show()
            [void][Windows.Forms.Application]::DoEvents()

            $root = [System.Windows.Automation.AutomationElement]::RootElement
            $cond = New-Object System.Windows.Automation.PropertyCondition(
                [System.Windows.Automation.AutomationElement]::NameProperty, "HINATA ACCEPTANCE TARGET")
            $found = $root.FindFirst([System.Windows.Automation.TreeScope]::Children, $cond)
            $grounded = ($null -ne $found)

            $tokenText = $null
            if ($grounded) {
                $tokCond = New-Object System.Windows.Automation.PropertyCondition(
                    [System.Windows.Automation.AutomationElement]::NameProperty, "GROUNDING-TOKEN-7741")
                $tok = $found.FindFirst([System.Windows.Automation.TreeScope]::Descendants, $tokCond)
                if ($null -ne $tok) { $tokenText = $tok.Current.Name }
            }
            $readToken = ($tokenText -eq "GROUNDING-TOKEN-7741")

            # Stale-target check: mutate the window; a cached reference must not
            # silently resolve to the wrong thing.
            $form.Text = "HINATA ACCEPTANCE MUTATED"
            [void][Windows.Forms.Application]::DoEvents()
            $staleNowEmpty = $false
            try {
                $staleNowEmpty = ($null -eq $found.FindFirst([System.Windows.Automation.TreeScope]::Descendants,
                    (New-Object System.Windows.Automation.PropertyCondition(
                        [System.Windows.Automation.AutomationElement]::NameProperty, "GROUNDING-TOKEN-7741"))))
            } catch { $staleNowEmpty = $true }

            $form.Close(); $form.Dispose()
            $verdict = "FAIL"
            if ($grounded -and $readToken -and $staleNowEmpty) { $verdict = "PASS" }
            Add-Test -Id "window_grounding" -Mode "auto" -Verdict $verdict `
                -Evidence [ordered]@{ title_found = $grounded; token_read = $readToken; token_value = $tokenText; stale_reference_invalidated = $staleNowEmpty }
        } catch {
            Add-Test -Id "window_grounding" -Mode "auto" -Verdict "FAIL" -Evidence $null -Note "exception: $($_.Exception.Message)"
        }
    }

    # ------------------------------------------------------------- 3. resource budget
    if (-not $wfOk) {
        Add-Test -Id "resource_budget" -Mode "auto" -Verdict "NOT_RUN" -Evidence $null -Note "WinForms unavailable"
    } else {
        try {
            $form = New-Object Windows.Forms.Form
            $form.Text = "HINATA ACCEPTANCE RESOURCE"
            $form.Size = New-Object Drawing.Size(320, 120)
            $form.Show()
            [void][Windows.Forms.Application]::DoEvents()
            $proc = Get-Process -Id $PID
            $beforeWS = $proc.WorkingSet64
            $beforeCpu = $proc.TotalProcessorTime

            # Scripted UI session: repeated grounding queries + input events.
            $root = [System.Windows.Automation.AutomationElement]::RootElement
            $cond = New-Object System.Windows.Automation.PropertyCondition(
                [System.Windows.Automation.AutomationElement]::NameProperty, "HINATA ACCEPTANCE RESOURCE")
            for ($i = 0; $i -lt 25; $i++) {
                $el = $root.FindFirst([System.Windows.Automation.TreeScope]::Children, $cond)
                if ($null -ne $el) { [void]$el.Current.ProcessId }
            }
            $proc.Refresh()
            $afterWS = $proc.WorkingSet64
            $afterCpu = $proc.TotalProcessorTime
            $form.Close(); $form.Dispose()

            $deltaMB = [math]::Round(($afterWS - $beforeWS) / 1MB, 1)
            $deltaCpuSec = [math]::Round(($afterCpu - $beforeCpu).TotalSeconds, 2)
            $verdict = "PASS"
            if ($deltaMB -gt $MaxWorkingSetMB) { $verdict = "FAIL" }
            Add-Test -Id "resource_budget" -Mode "auto" -Verdict $verdict `
                -Evidence [ordered]@{ working_set_delta_mb = $deltaMB; max_allowed_mb = $MaxWorkingSetMB; cpu_seconds = $deltaCpuSec; ui_queries = 25 }
        } catch {
            Add-Test -Id "resource_budget" -Mode "auto" -Verdict "FAIL" -Evidence $null -Note "exception: $($_.Exception.Message)"
        }
    }

    # ------------------------------------------------------------- 4/5. manual owner scenarios
    $owner = $null
    if ($OwnerResults -and (Test-Path $OwnerResults)) {
        try { $owner = Get-Content $OwnerResults -Raw | ConvertFrom-Json } catch { $owner = $null }
    }
    $bargeVerdict = "MANUAL_PENDING"
    $bargeEvidence = $null
    if ($owner -and $owner.voice_barge_in) {
        $bargeVerdict = $owner.voice_barge_in.verdict
        $bargeEvidence = $owner.voice_barge_in.evidence
    }
    Add-Test -Id "voice_barge_in" -Mode "manual" -Verdict $bargeVerdict -Evidence $bargeEvidence `
        -Note "Owner: start a spoken reply, interrupt mid-speech with the owner's voice; record interrupt-to-silence latency and verdict (PASS/FAIL)"
    $clarVerdict = "MANUAL_PENDING"
    $clarEvidence = $null
    if ($owner -and $owner.low_confidence) {
        $clarVerdict = $owner.low_confidence.verdict
        $clarEvidence = $owner.low_confidence.evidence
    }
    Add-Test -Id "low_confidence_clarification" -Mode "manual" -Verdict $clarVerdict -Evidence $clarEvidence `
        -Note "Owner: speak a deliberately unclear prompt; confirm the assistant asks a clarification instead of acting; record verdict (PASS/FAIL)"

    # ------------------------------------------------------------- verdict
    $failed = @($report.tests | Where-Object { $_.verdict -eq "FAIL" }).Count
    $passed = @($report.tests | Where-Object { $_.verdict -eq "PASS" }).Count
    $pending = @($report.tests | Where-Object { $_.verdict -eq "MANUAL_PENDING" }).Count
    if ($failed -gt 0) { $report.verdict = "FAIL" }
    elseif ($pending -gt 0) { $report.verdict = "PARTIAL" }
    elseif ($passed -ge 1) { $report.verdict = "PASS" }
    else { $report.verdict = "NOT_RUN" }
}
catch {
    $report.verdict = "FAIL"
    Add-Test -Id "run_error" -Mode "auto" -Verdict "FAIL" -Evidence $null -Note "exception: $($_.Exception.Message)"
}

$report.finished_utc = (Get-Date).ToUniversalTime().ToString("o")
$outFile = Join-Path $evidenceDir ("hardware_acceptance_{0}.json" -f (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmss"))
($report | ConvertTo-Json -Depth 8) | Set-Content -Path $outFile -Encoding UTF8
Write-Host ""
Write-Host "VERDICT: $($report.verdict)"
Write-Host "EVIDENCE: $outFile"
Write-Host "Manual scenarios pending? Complete owner_results.json and rerun with -OwnerResults."
exit $(switch ($report.verdict) { "PASS" { 0 } "PARTIAL" { 2 } default { 1 } })
