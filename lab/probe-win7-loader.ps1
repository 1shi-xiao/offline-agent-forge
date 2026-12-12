# Read-only loader capability evidence. Works with Win7 PowerShell 2.0.
$ErrorActionPreference = 'Stop'
Add-Type -Namespace HarnessProbe -Name Kernel -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("kernel32.dll", CharSet=System.Runtime.InteropServices.CharSet.Ansi)]
public static extern System.IntPtr GetModuleHandle(string name);
[System.Runtime.InteropServices.DllImport("kernel32.dll", CharSet=System.Runtime.InteropServices.CharSet.Ansi)]
public static extern System.IntPtr GetProcAddress(System.IntPtr module, string name);
'@
$module = [HarnessProbe.Kernel]::GetModuleHandle('kernel32.dll')
foreach ($name in @('AddDllDirectory','RemoveDllDirectory','SetDefaultDllDirectories','LoadLibraryExW')) {
    $present = [HarnessProbe.Kernel]::GetProcAddress($module, $name) -ne [IntPtr]::Zero
    Write-Output ($name + '=' + $present)
}
