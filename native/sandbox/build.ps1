param([string]$Compiler = 'D:\VSCode\mingw64\bin\gcc.exe')
$ErrorActionPreference = 'Stop'
$target = Join-Path $PSScriptRoot 'inner-harness-sandbox.exe'
& $Compiler -std=c11 -O2 -Wall -Wextra -Werror -static -municode -mcrtdll=msvcrt-os '-D_WIN32_WINNT=0x0601' '-Wl,--major-subsystem-version,6,--minor-subsystem-version,1' -o $target (Join-Path $PSScriptRoot 'runner.c') -ladvapi32
if ($LASTEXITCODE -ne 0) { throw 'Native sandbox build failed' }
Get-FileHash -LiteralPath $target -Algorithm SHA256
