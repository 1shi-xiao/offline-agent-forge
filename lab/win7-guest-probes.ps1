[CmdletBinding()]
param([string]$KitPath = '')
$ErrorActionPreference = 'Stop'
$Workspace = Split-Path -Parent $PSScriptRoot
$LabRoot = Join-Path $Workspace 'research\.local\vms\win7-20261014'
$VmName = 'inner-harness-win7-x64-20261014'
$VBox = 'C:\Program Files\Oracle\VirtualBox\VBoxManage.exe'
$env:VBOX_USER_HOME = Join-Path $LabRoot 'vbox-home'
$PasswordFile = Join-Path $LabRoot 'private\guest-password.txt'
$LogRoot = Join-Path $LabRoot ('evidence\probes-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
New-Item -ItemType Directory -Path $LogRoot -Force | Out-Null
$Utf8 = New-Object System.Text.UTF8Encoding($false)
$Run = [ordered]@{ schemaVersion = 1; vmName = $VmName; guestExecuted = $false; passed = $false; calls = @() }
function Save-Run {
    [IO.File]::WriteAllText((Join-Path $LogRoot 'run.json'), ($Run | ConvertTo-Json -Depth 10), $Utf8)
}
function Invoke-GuestVBox([string[]]$Arguments, [bool]$AllowFailure = $false) {
    $output = @(& $VBox @Arguments 2>&1 | ForEach-Object { $_.ToString() })
    $code = $LASTEXITCODE
    $log = Join-Path $LogRoot (([string]$Run.calls.Count) + '-' + $Arguments[2] + '.txt')
    [IO.File]::WriteAllText($log, ($output -join [Environment]::NewLine), $Utf8)
    $Run.calls += [ordered]@{ arguments = $Arguments; exitCode = $code; log = $log }
    Save-Run
    $output | Write-Host
    if ($code -ne 0 -and -not $AllowFailure) { throw "Guest command failed with $code; evidence $log" }
    return $code
}
try {
    if (-not (Test-Path -LiteralPath $PasswordFile)) { throw 'Guest credentials absent: installation has not created the test account.' }
    $authentication = @('--username=harnesslab',('--passwordfile=' + $PasswordFile))
    Invoke-GuestVBox (@('guestcontrol',$VmName,'run') + $authentication + @('--exe=C:\Windows\System32\cmd.exe','--timeout=30000','--wait-stdout','--wait-stderr','--','/c','ver')) | Out-Null
    $Run.guestExecuted = $true
    if (-not $KitPath) { $KitPath = Join-Path $Workspace 'research\.local\Win7 探测包 20261012' }
    if (-not (Test-Path -LiteralPath (Join-Path $KitPath 'kit-manifest.json'))) { throw 'Expected pre-existing probe-kit manifest not found.' }
    $staging = Join-Path $LabRoot 'probe-kit'
    if (-not (Test-Path -LiteralPath $staging)) {
        New-Item -ItemType Directory -Path $staging -Force | Out-Null
        Get-ChildItem -LiteralPath $KitPath -Force | Where-Object { $_.Name -ne 'results' } | ForEach-Object {
            Copy-Item -LiteralPath $_.FullName -Destination $staging -Recurse
        }
        New-Item -ItemType Directory -Path (Join-Path $staging 'results') -Force | Out-Null
    }
    Invoke-GuestVBox (@('guestcontrol',$VmName,'mkdir') + $authentication + @('--parents','C:\HarnessLab')) | Out-Null
    Invoke-GuestVBox (@('guestcontrol',$VmName,'copyto') + $authentication + @('--recursive','--target-directory=C:\HarnessLab',$staging)) | Out-Null
    $probeCode = Invoke-GuestVBox (@('guestcontrol',$VmName,'run') + $authentication + @('--exe=C:\Windows\System32\cmd.exe','--timeout=180000','--wait-stdout','--wait-stderr','--','/c','C:\HarnessLab\probe-kit\run-probes.cmd','--no-pause')) $true
    $Run.probeExitCode = $probeCode
    $destination = Join-Path $LogRoot 'guest-results'
    New-Item -ItemType Directory -Path $destination -Force | Out-Null
    Invoke-GuestVBox (@('guestcontrol',$VmName,'copyfrom') + $authentication + @('--recursive','C:\HarnessLab\probe-kit\results',$destination)) | Out-Null
    $Run.resultsDirectory = $destination
    $Run.passed = ($probeCode -eq 0)
    $Run.limitation = 'A zero probe-kit exit is a control result. Win7 identity and summary.json must be reviewed before qualification; no real model or Office viewer acceptance is implied.'
    Save-Run
    if (-not $Run.passed) { throw "Probe kit failed with exit code $probeCode; guest results were collected." }
} catch {
    $Run.error = $_.Exception.Message
    Save-Run
    throw
}
