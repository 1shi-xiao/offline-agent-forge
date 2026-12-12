@echo off
setlocal
rem Run elevated inside the dedicated guest. No download or automatic reboot.
"%SystemRoot%\System32\wusa.exe" "%~dp0Windows6.1-KB3063858-x64.msu" /quiet /norestart
set "loaderUpdateExit=%errorlevel%"
> "%~dp0loader-update-exit.txt" echo %loaderUpdateExit%
echo Loader update exit: %loaderUpdateExit%
exit /b %loaderUpdateExit%
