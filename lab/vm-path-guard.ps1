function Test-LabVmConfigPath {
    param([string]$ConfigLine, [string]$LabRoot)
    try {
        if (-not $ConfigLine.StartsWith('CfgFile=', [StringComparison]::Ordinal)) { return $false }
        $path = $ConfigLine.Substring(8) | ConvertFrom-Json -ErrorAction Stop
        if ($path -isnot [string] -or -not [IO.Path]::IsPathRooted($path)) { return $false }
        $config = [IO.Path]::GetFullPath($path)
        $prefix = [IO.Path]::GetFullPath($LabRoot).TrimEnd([char[]]'\/') + [IO.Path]::DirectorySeparatorChar
        return $config.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)
    } catch {
        return $false
    }
}
