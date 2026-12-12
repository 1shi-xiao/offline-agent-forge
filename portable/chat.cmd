@echo off
setlocal
cd /d "%~dp0"
if exist "%~dp0data\model-ca.pem" set "SSL_CERT_FILE=%~dp0data\model-ca.pem"
"runtime-python\python.exe" -I -B -X utf8 "app\app.py" chat %*
set "appExitCode=%errorlevel%"
pause
exit /b %appExitCode%
