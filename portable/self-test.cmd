@echo off
setlocal
cd /d "%~dp0"
"runtime-python\python.exe" -I -B -X utf8 "backend\tests\run_tests.py"
if errorlevel 1 goto failed
"runtime-python\python.exe" -I -B -X utf8 "app\tests\test_app.py"
if errorlevel 1 goto failed
"runtime-python\python.exe" -I -B -X utf8 "app\tests\test_desktop.py"
if errorlevel 1 goto failed
"runtime-python\python.exe" -I -B -X utf8 "app\tests\test_workspace_settings.py"
if errorlevel 1 goto failed
"runtime-python\python.exe" -I -B -X utf8 "app\tests\test_context_settings.py"
if errorlevel 1 goto failed
"runtime-python\python.exe" -I -B -X utf8 "app\tests\test_office_overlay.py"
if errorlevel 1 goto failed
"runtime-python\python.exe" -I -B -X utf8 "app\tests\test_build.py"
if errorlevel 1 goto failed
echo Offline fixture tests passed. This does not test your real model.
pause
exit /b 0
:failed
echo Offline fixture tests failed. Keep this window output for diagnosis.
pause
exit /b 1
