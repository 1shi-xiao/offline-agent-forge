$ErrorActionPreference = 'Stop'
# Load only Save-State from the source AST; never execute VM initialization.
$projectRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$parseErrors = $null
$tokens = $null
$tree = [System.Management.Automation.Language.Parser]::ParseFile((Join-Path $projectRoot 'lab/win7-vm.ps1'), [ref]$tokens, [ref]$parseErrors)
if ($parseErrors.Count) { throw 'VM script parse failed' }
$functionAst = $tree.Find({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Save-State' }, $true)
Invoke-Expression $functionAst.Extent.Text
$testRoot = Join-Path $projectRoot ('.superpowers/vm-state-' + [guid]::NewGuid().ToString('N'))
$StatePath = Join-Path $testRoot 'missing-results/state.json'
$State = [ordered]@{ stage = 'fixture'; calls = @() }
$Utf8 = New-Object System.Text.UTF8Encoding($false)
try {
    Save-State
    $readBack = Get-Content -LiteralPath $StatePath -Raw | ConvertFrom-Json
    if ($readBack.stage -ne 'fixture') { throw 'VM state not persisted' }
    Write-Output 'PASS: fresh result directory, no VM operations'
} finally {
    if (Test-Path -LiteralPath $StatePath) { Remove-Item -LiteralPath $StatePath }
    $parent = Split-Path -Parent $StatePath
    if (Test-Path -LiteralPath $parent) { [IO.Directory]::Delete($parent) }
    if (Test-Path -LiteralPath $testRoot) { [IO.Directory]::Delete($testRoot) }
}
