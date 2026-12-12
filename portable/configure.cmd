@echo off
setlocal
cd /d "%~dp0"
"runtime-python\python.exe" -I -B -X utf8 "app\app.py" setup %*
set "appExitCode=%errorlevel%"
pause
exit /b %appExitCode%
