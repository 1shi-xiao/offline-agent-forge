[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string]$CandidateDirectory,
    [string]$TestsEntry = 'run-tests.cmd',
    [string]$DemoEntry = 'run-demo-word.cmd',
    [string]$ResultsDirectory = 'research\.local\independent-backend-word-demo'
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'vm-path-guard.ps1')
$Workspace = Split-Path -Parent $PSScriptRoot
$LabRoot = Join-Path $Workspace 'research\.local\vms\win7-20261014'
$VmName = 'inner-harness-win7-x64-20261014'
$VBox = 'C:\Program Files\Oracle\VirtualBox\VBoxManage.exe'
$env:VBOX_USER_HOME = Join-Path $LabRoot 'vbox-home'
$PasswordFile = Join-Path $LabRoot 'private\guest-password.txt'
$Stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
$LogRoot = Join-Path $LabRoot ('evidence\backend-' + $Stamp)
$StageName = 'backend-candidate-' + $Stamp
$StageRoot = Join-Path $LabRoot ('payloads\' + $StageName)
$GuestRoot = 'C:\HarnessLab\' + $StageName
$Utf8 = New-Object System.Text.UTF8Encoding($false)
New-Item -ItemType Directory -Path $LogRoot -Force | Out-Null
$Run = [ordered]@{
    schemaVersion = 1; evidenceKind = 'actual-guest-backend-attempt'; vmName = $VmName
    candidateDirectory = $CandidateDirectory; guestRoot = $GuestRoot
    guestExecuted = $false; guestCommandsSucceeded = $false; win7Qualified = $false
    realModelVerified = $false; officeViewerVerified = $false; calls = @()
}
function Save-Run {
    $Run.updatedAt = (Get-Date).ToString('o')
    [IO.File]::WriteAllText((Join-Path $LogRoot 'run.json'), ($Run | ConvertTo-Json -Depth 12), $Utf8)
}
function Invoke-LabVBox([string[]]$Arguments) {
    $output = @(& $VBox @Arguments 2>&1 | ForEach-Object { $_.ToString() })
    $code = $LASTEXITCODE
    $operation = $Arguments[0]
    if ($operation -eq 'guestcontrol') { $operation = $Arguments[2] }
    $log = Join-Path $LogRoot (([string]$Run.calls.Count) + '-' + $operation + '.txt')
    [IO.File]::WriteAllText($log, ($output -join [Environment]::NewLine), $Utf8)
    $Run.calls += [ordered]@{ at = (Get-Date).ToString('o'); arguments = $Arguments; exitCode = $code; log = $log }
    Save-Run
    return [pscustomobject]@{ ExitCode = $code; Output = $output; Log = $log }
}
function Require-Success($Result) {
    $Result.Output | Write-Host
    if ($Result.ExitCode -ne 0) { throw "VBox operation failed with $($Result.ExitCode); evidence $($Result.Log)" }
}
function Validate-Relative([string]$Value) {
    if (-not $Value -or [IO.Path]::IsPathRooted($Value) -or $Value -match '(^|[\\/])\.\.([\\/]|$)|[:"&|<>]') {
        throw "Expected a safe candidate-relative path: $Value"
    }
}
try {
    # No guest connection or payload copying occurs without installed credentials.
    if (-not (Test-Path -LiteralPath $PasswordFile -PathType Leaf)) {
        throw 'Guest credentials absent: installation has not created the test account.'
    }
    foreach ($relative in @($TestsEntry,$DemoEntry,$ResultsDirectory)) { Validate-Relative $relative }
    if (-not (Test-Path -LiteralPath $CandidateDirectory -PathType Container)) { throw 'An extracted candidate directory is required.' }
    $CandidateDirectory = (Resolve-Path -LiteralPath $CandidateDirectory).Path
    $Run.candidateDirectory = $CandidateDirectory
    foreach ($entry in @($TestsEntry,$DemoEntry)) {
        if (-not (Test-Path -LiteralPath (Join-Path $CandidateDirectory $entry) -PathType Leaf)) { throw "Candidate entry absent: $entry" }
    }
    $previousResults = Join-Path $CandidateDirectory $ResultsDirectory
    if ((Test-Path -LiteralPath $previousResults -PathType Container) -and @(Get-ChildItem -LiteralPath $previousResults -Force).Count -gt 0) {
        throw 'Refusing candidate with existing result files: fresh guest evidence requires a clean payload.'
    }
    $manifest = Join-Path $CandidateDirectory 'independent-backend-manifest.json'
    if (Test-Path -LiteralPath $manifest -PathType Leaf) {
        $Run.sourceManifestSha256 = (Get-FileHash -LiteralPath $manifest -Algorithm SHA256).Hash
    }
    $info = Invoke-LabVBox @('showvminfo',$VmName,'--machinereadable')
    Require-Success $info
    $config = $info.Output | Where-Object { $_ -like 'CfgFile=*' }
    if (-not $config -or -not (Test-LabVmConfigPath -ConfigLine $config -LabRoot $LabRoot)) {
        throw 'Refusing guest operations: VM configuration is outside the dedicated lab root.'
    }
    if (-not ($info.Output -contains 'VMState="running"')) { throw 'Dedicated VM is not running.' }
    if (@($info.Output | Where-Object { $_ -match '^nic\d+=' -and $_ -notmatch '="none"$' }).Count -gt 0) {
        throw 'Refusing guest operations: a VM network adapter is enabled.'
    }
    $additions = $info.Output | Where-Object { $_ -like 'GuestAdditionsRunLevel=*' } | Select-Object -First 1
    $additionsMatch = [regex]::Match([string]$additions,'^GuestAdditionsRunLevel=(\d+)$')
    if (-not $additionsMatch.Success -or [int]$additionsMatch.Groups[1].Value -lt 2) {
        throw 'Guest Additions service is not ready; no backend guest execution attempted.'
    }
    $Run.guestAdditionsRunLevel = [int]$additionsMatch.Groups[1].Value
    $auth = @('--username=harnesslab',('--passwordfile=' + $PasswordFile))
    $identity = Invoke-LabVBox (@('guestcontrol',$VmName,'run') + $auth + @('--exe=C:\Windows\System32\cmd.exe','--timeout=30000','--wait-stdout','--wait-stderr','--','/c','ver'))
    Require-Success $identity
    $Run.guestExecuted = $true
    $Run.guestIdentityVersionLog = $identity.Log
    $os = Invoke-LabVBox (@('guestcontrol',$VmName,'run') + $auth + @('--exe=C:\Windows\System32\wbem\wmic.exe','--timeout=30000','--wait-stdout','--wait-stderr','--','os','get','Caption,Version,BuildNumber,OSArchitecture,CSDVersion','/value'))
    Require-Success $os
    $Run.guestIdentityWmiLog = $os.Log
    $patches = Invoke-LabVBox (@('guestcontrol',$VmName,'run') + $auth + @('--exe=C:\Windows\System32\wbem\wmic.exe','--timeout=30000','--wait-stdout','--wait-stderr','--','qfe','get','HotFixID,InstalledOn','/value'))
    $Run.guestPatchInventoryLog = $patches.Log
    $Run.guestPatchInventoryExitCode = $patches.ExitCode
    $patches.Output | Write-Host
    New-Item -ItemType Directory -Path $StageRoot -Force | Out-Null
    Get-ChildItem -LiteralPath $CandidateDirectory -Force | Where-Object {
        $_.Name -notin @('results','.git','.env','__pycache__')
    } | ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $StageRoot -Recurse }
    New-Item -ItemType Directory -Path (Join-Path $StageRoot $ResultsDirectory) -Force | Out-Null
    $inventory = @(Get-ChildItem -LiteralPath $StageRoot -File -Recurse | ForEach-Object {
        [ordered]@{ path = $_.FullName.Substring($StageRoot.Length + 1); bytes = $_.Length; sha256 = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash }
    })
    [IO.File]::WriteAllText((Join-Path $LogRoot 'staged-files.json'), ($inventory | ConvertTo-Json -Depth 5), $Utf8)
    # guestcontrol copies a source directory's CONTENTS into the specified target.
    Require-Success (Invoke-LabVBox (@('guestcontrol',$VmName,'mkdir') + $auth + @('--parents',$GuestRoot)))
    Require-Success (Invoke-LabVBox (@('guestcontrol',$VmName,'copyto') + $auth + @('--recursive',('--target-directory=' + $GuestRoot),$StageRoot)))
    $commands = @()
    foreach ($entry in @($TestsEntry,$DemoEntry)) {
        $result = Invoke-LabVBox (@('guestcontrol',$VmName,'run') + $auth + @('--exe=C:\Windows\System32\cmd.exe',('--cwd=' + $GuestRoot),'--timeout=300000','--wait-stdout','--wait-stderr','--','/c',($GuestRoot + '\' + $entry)))
        $result.Output | Write-Host
        $commands += [ordered]@{ entry = $entry; exitCode = $result.ExitCode; log = $result.Log }
    }
    $Run.commands = $commands
    $destination = Join-Path $LogRoot 'guest-results'
    New-Item -ItemType Directory -Path $destination -Force | Out-Null
    $copy = Invoke-LabVBox (@('guestcontrol',$VmName,'copyfrom') + $auth + @('--recursive',($GuestRoot + '\' + $ResultsDirectory),$destination))
    $Run.resultsDirectory = $destination
    $Run.resultCopyExitCode = $copy.ExitCode
    $Run.guestCommandsSucceeded = (@($commands | Where-Object { $_.exitCode -ne 0 }).Count -eq 0 -and $copy.ExitCode -eq 0)
    $Run.limitation = 'Guest command exit codes are execution evidence only. Inspect WMI OS identity and copied results before Win7 qualification. No real model or Office viewer acceptance is implied.'
    Save-Run
    if (-not $Run.guestCommandsSucceeded) { throw 'At least one guest command or result copy failed; inspect the preserved logs and results.' }
} catch {
    $Run.error = $_.Exception.Message
    Save-Run
    throw
}
