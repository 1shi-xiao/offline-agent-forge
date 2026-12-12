$ErrorActionPreference = 'Stop'
. (Join-Path (Split-Path -Parent $PSScriptRoot) 'vm-path-guard.ps1')
$root = 'D:\lab\win7-20261014'
$cases = @(
    @('D:\lab\win7-20261014\machines\machine.vbox', $true),
    @('d:\LAB\WIN7-20261014\machines\machine.vbox', $true),
    @('D:\lab\win7-20261014-sibling\machine.vbox', $false),
    @('D:\lab\win7-20261014\..\other\machine.vbox', $false),
    @('D:\unrelated\machine.vbox', $false),
    @($root, $false),
    @('machines\machine.vbox', $false)
)
foreach ($case in $cases) {
    $line = 'CfgFile=' + ($case[0] | ConvertTo-Json -Compress)
    $actual = Test-LabVmConfigPath -ConfigLine $line -LabRoot $root
    if ($actual -ne $case[1]) { throw "Incorrect path guard result: $($case[0])" }
}
if (Test-LabVmConfigPath -ConfigLine 'CfgFile="broken' -LabRoot $root) { throw 'Malformed path accepted' }
Write-Output 'VM config boundary: 8 checks passed'
