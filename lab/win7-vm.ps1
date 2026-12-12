[CmdletBinding()]
param(
    [ValidateSet('Create','Install','Status','Start','Stop','AdditionsIso','WaitForIso')][string]$Action = 'Status',
    [string]$IsoPath = 'D:\BaiduNetdiskDownload\win7_x64.iso',
    [int]$ImageIndex = 0,
    [switch]$InstallAdditions,
    [ValidateRange(1,60)][int]$WaitMinutes = 30
)
$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'vm-path-guard.ps1')
$Workspace = Split-Path -Parent $PSScriptRoot
$LabRoot = Join-Path $Workspace 'research\.local\vms\win7-20261014'
$VmName = 'inner-harness-win7-x64-20261014'
$VBox = 'C:\Program Files\Oracle\VirtualBox\VBoxManage.exe'
$StatePath = Join-Path $Workspace 'research\results\win7-vm-20261014.json'
$Utf8 = New-Object System.Text.UTF8Encoding($false)
foreach ($relative in @('vbox-home','evidence','auxiliary','machines','private')) {
    New-Item -ItemType Directory -Path (Join-Path $LabRoot $relative) -Force | Out-Null
}
$env:VBOX_USER_HOME = Join-Path $LabRoot 'vbox-home'
$State = [ordered]@{
    schemaVersion = 1; vmName = $VmName; evidenceKind = 'actual-virtualbox-attempt'
    root = $LabRoot; isolatedVBoxUserHome = $env:VBOX_USER_HOME
    network = 'disabled'; guestTestsPassed = $false; calls = @()
}
if (Test-Path -LiteralPath $StatePath) {
    $loaded = Get-Content -LiteralPath $StatePath -Raw | ConvertFrom-Json
    foreach ($property in $loaded.PSObject.Properties) { $State[$property.Name] = $property.Value }
    $State.calls = @($State.calls)
}
function Save-State {
    [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($StatePath)) | Out-Null
    $State.updatedAt = (Get-Date).ToString('o')
    [IO.File]::WriteAllText($StatePath, ($State | ConvertTo-Json -Depth 12), $Utf8)
}
function Invoke-VBox([string[]]$Arguments) {
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
    $output = @(& $VBox @Arguments 2>&1 | ForEach-Object {
        # VBox unattended prints generated passwords even with password-file arguments.
        $_.ToString() -replace '(?i)^(\s*(?:password|user-password|admin-password)\s*=\s*).*$', '$1[redacted]'
    })
    $code = $LASTEXITCODE
    $log = Join-Path $LabRoot ("evidence\$stamp-$($Arguments[0]).txt")
    [IO.File]::WriteAllText($log, ($output -join [Environment]::NewLine), $Utf8)
    $State.calls += [ordered]@{ at = (Get-Date).ToString('o'); arguments = $Arguments; exitCode = $code; log = $log }
    Save-State
    if ($Arguments[0] -eq 'showvminfo') {
        $output | Where-Object { $_ -match '^(VMState|memory|cpus|nic1|GuestAdditionsRunLevel|GuestOSType)=' } | Write-Host
    } else { $output | Write-Host }
    if ($code -ne 0) { throw "VBoxManage $($Arguments[0]) failed with exit code $code. Evidence: $log" }
    return $output
}
function Require-LabVm {
    $registered = @(Invoke-VBox @('list','vms'))
    if (-not ($registered | Where-Object { $_ -like ('"' + $VmName + '" *') })) {
        throw 'Dedicated VM not registered. Run -Action Create first.'
    }
    $info = @(Invoke-VBox @('showvminfo',$VmName,'--machinereadable'))
    $cfg = $info | Where-Object { $_ -like 'CfgFile=*' }
    if (-not $cfg -or -not (Test-LabVmConfigPath -ConfigLine $cfg -LabRoot $LabRoot)) {
        throw 'Refusing action: VM config is outside the dedicated lab root.'
    }
    return $info
}
try {
    if ($Action -eq 'WaitForIso') {
        if ([IO.Path]::GetExtension($IsoPath) -ne '.iso') { throw 'Only a completed .iso path can be awaited.' }
        $deadline = (Get-Date).AddMinutes($WaitMinutes)
        $State.stage = 'waiting-for-completed-iso'
        $State.isoWaitStartedAt = (Get-Date).ToString('o')
        $State.isoWaitDeadline = $deadline.ToString('o')
        Save-State
        while ((Get-Date) -lt $deadline) {
            if (Test-Path -LiteralPath $IsoPath -PathType Leaf) {
                $file = Get-Item -LiteralPath $IsoPath
                if ($file.Length -gt 0) {
                    $State.stage = 'completed-iso-available'
                    $State.completedIsoAvailableAt = (Get-Date).ToString('o')
                    $State.isoWaitFinishedAt = (Get-Date).ToString('o')
                    Save-State
                    Write-Host ("ISO_READY: " + $file.FullName)
                    return
                }
            }
            $partial = @(Get-ChildItem -LiteralPath (Split-Path -Parent $IsoPath) -Filter ((Split-Path -Leaf $IsoPath) + '*') -File)
            $State.isoWaitObservation = @($partial | ForEach-Object { [ordered]@{ name = $_.Name; length = $_.Length; modifiedAt = $_.LastWriteTime.ToString('o') } })
            Save-State
            Write-Host ((Get-Date).ToString('o') + ' completed ISO absent; retry in 30 seconds')
            Start-Sleep -Seconds 30
        }
        $State.stage = 'blocked-iso-not-complete'
        $State.isoWaitFinishedAt = (Get-Date).ToString('o')
        Save-State
        throw 'Wait deadline reached. Downloading files were not used as installation media.'
    } elseif ($Action -eq 'Create') {
        $registered = @(Invoke-VBox @('list','vms'))
        if ($registered | Where-Object { $_ -like ('"' + $VmName + '" *') }) {
            $existingInfo = @(Require-LabVm)
            if ($State.vmConfigured -eq $true -or $State.stage -eq 'vm-created-no-iso' -or $State.stage -eq 'unattended-started') {
                Write-Host 'Dedicated VM already configured; no configuration changes made.'
                Save-State
                return
            }
            if (-not ($existingInfo -contains 'VMState="poweroff"')) { throw 'Refusing to configure an existing VM that is not powered off.' }
        } else {
            Invoke-VBox @('createvm','--name',$VmName,'--ostype','Windows7_64','--basefolder',(Join-Path $LabRoot 'machines'),'--register') | Out-Null
            $State.stage = 'vm-registered-configuration-pending'
            Save-State
        }
            Invoke-VBox @('modifyvm',$VmName,'--memory','4096','--cpus','2','--firmware','bios','--chipset','piix3','--ioapic','on','--pae','on','--vram','32','--graphicscontroller','vboxvga','--boot1','dvd','--boot2','disk','--boot3','none','--boot4','none','--nic1','none','--usb','off','--usbehci','off','--usbxhci','off','--audio-enabled','off') | Out-Null
            $disk = Join-Path $LabRoot 'machines\win7-system.vdi'
            if (-not (Test-Path -LiteralPath $disk)) {
                Invoke-VBox @('createmedium','disk','--filename',$disk,'--size','49152','--format','VDI','--variant','Standard') | Out-Null
            }
            $storageInfo = @(Require-LabVm)
            if (-not ($storageInfo -contains 'storagecontrollername0="IDE"')) {
                Invoke-VBox @('storagectl',$VmName,'--name','IDE','--add','ide','--controller','PIIX4','--bootable','on') | Out-Null
            }
            Invoke-VBox @('storageattach',$VmName,'--storagectl','IDE','--port','0','--device','0','--type','hdd','--medium',$disk) | Out-Null
            $State.stage = 'vm-created-no-iso'
            $State.vmConfigured = $true
            $State.diskPath = $disk
            $State.diskCapacityMiB = 49152
            $State.diskVariant = 'Standard-dynamic'
    } elseif ($Action -eq 'Install') {
        if ([IO.Path]::GetExtension($IsoPath) -ne '.iso') { throw 'Only a completed .iso is accepted; downloading suffixes are refused.' }
        $installInfo = @(Require-LabVm)
        if (-not ($installInfo -contains 'VMState="poweroff"')) { throw 'Power off the dedicated VM before installing.' }
        if (-not (Test-Path -LiteralPath $IsoPath -PathType Leaf)) {
            $State.stage = 'blocked-iso-not-complete'
            throw "Completed ISO not present: $IsoPath"
        }
        $iso = Get-Item -LiteralPath $IsoPath
        if ($iso.Length -eq 0) { throw 'Empty ISO refused.' }
        $State.iso = [ordered]@{ path = $iso.FullName; length = $iso.Length; sha256 = (Get-FileHash -LiteralPath $iso.FullName -Algorithm SHA256).Hash }
        Save-State
        $detection = @(Invoke-VBox @('unattended','detect',('--iso=' + $iso.FullName),'--machine-readable'))
        $State.iso.detection = $detection
        $detectedIndex = $detection | Where-Object { $_ -match '^imageIndex=' } | Select-Object -First 1
        if ($ImageIndex -le 0 -and $detectedIndex -match '^imageIndex="?(\d+)') { $ImageIndex = [int]$Matches[1] }
        if ($ImageIndex -le 0) {
            $State.stage = 'blocked-image-index-needs-inspection'
            throw 'No image index detected. Inspect the detection output and provide -ImageIndex using actual media evidence.'
        }
        $State.iso.selectedImageIndex = $ImageIndex
        $passwordFile = Join-Path $LabRoot 'private\guest-password.txt'
        if (-not (Test-Path -LiteralPath $passwordFile)) {
            $bytes = New-Object byte[] 24
            $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
            try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
            [IO.File]::WriteAllText($passwordFile, ('W7!' + [Convert]::ToBase64String($bytes) + 'a9'), $Utf8)
        }
        $State.credentials = [ordered]@{ user = 'harnesslab'; passwordFile = $passwordFile; storedInIgnoredDirectory = $true }
        $additionsOption = '--no-install-additions'
        if ($InstallAdditions) { $additionsOption = '--install-additions' }
        $args = @('unattended','install',$VmName,('--iso=' + $iso.FullName),'--user=harnesslab',('--user-password-file=' + $passwordFile),('--admin-password-file=' + $passwordFile),'--full-user-name=Harness Lab','--hostname=win7-harness.lab',('--image-index=' + $ImageIndex),'--locale=zh_CN','--country=CN',('--auxiliary-base-path=' + (Join-Path $LabRoot 'auxiliary\Unattended-')),$additionsOption,'--start-vm=none')
        Invoke-VBox $args | Out-Null
        # Verify isolation after the installer reconfigures storage and boot media.
        $beforeStart = @(Require-LabVm)
        if (@($beforeStart | Where-Object { $_ -match '^nic\d+=' -and $_ -notmatch '="none"$' }).Count -gt 0) {
            $State.stage = 'blocked-unattended-network-isolation'
            throw 'Unattended configuration enabled a network adapter; refusing to start the VM.'
        }
        Invoke-VBox @('startvm',$VmName,'--type','headless') | Out-Null
        $State.stage = 'unattended-started'
        $State.guestAdditionsRequested = [bool]$InstallAdditions
    } elseif ($Action -eq 'Start') {
        Require-LabVm | Out-Null
        Invoke-VBox @('startvm',$VmName,'--type','headless') | Out-Null
        $State.stage = 'started'
    } elseif ($Action -eq 'Stop') {
        $stopInfo = @(Require-LabVm)
        if ($stopInfo -contains 'VMState="running"') {
            Invoke-VBox @('controlvm',$VmName,'poweroff') | Out-Null
        }
        $State.vmState = 'VMState="poweroff"'
        $State.stage = 'powered-off'
    } elseif ($Action -eq 'AdditionsIso') {
        Require-LabVm | Out-Null
        Invoke-VBox @('storageattach',$VmName,'--storagectl','IDE','--port','1','--device','0','--type','dvddrive','--medium','C:\Program Files\Oracle\VirtualBox\VBoxGuestAdditions.iso') | Out-Null
    } else {
        $info = @(Require-LabVm)
        $State.vmState = $info | Where-Object { $_ -like 'VMState=*' }
        if ($info -contains 'VMState="running"') {
            $png = Join-Path $LabRoot ('evidence\screen-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.png')
            Invoke-VBox @('controlvm',$VmName,'screenshotpng',$png) | Out-Null
            $State.latestScreenshot = $png
            Invoke-VBox @('guestproperty','enumerate',$VmName) | Out-Null
        }
    }
    Save-State
} catch {
    $State.lastError = $_.Exception.Message
    $State.lastErrorAt = (Get-Date).ToString('o')
    Save-State
    throw
}
