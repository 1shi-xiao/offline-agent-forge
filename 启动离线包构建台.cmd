@echo off
setlocal
cd /d "%~dp0"
where pythonw.exe >nul 2>nul
if not errorlevel 1 (
  start "" pythonw.exe "%~dp0builder\server.py"
) else (
  python "%~dp0builder\server.py"
)
endlocal
