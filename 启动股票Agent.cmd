@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
call ensure_env.cmd || goto failed
if /i "%~1"=="--check" (
    ".venv\Scripts\python.exe" -m cli.main --help
    if errorlevel 1 exit /b 1
    exit /b 0
)
".venv\Scripts\python.exe" -m cli.main --ticker TQQQ
if errorlevel 1 goto failed
exit /b 0
:failed
echo Check the message above. Python 3.11 or newer is required.
pause
exit /b 1
