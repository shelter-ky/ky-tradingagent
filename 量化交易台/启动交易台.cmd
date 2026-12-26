@echo off
setlocal
cd /d "%~dp0" || exit /b 1
call ..\ensure_env.cmd || goto failed
if /i "%~1"=="--check" (
    "..\.venv\Scripts\python.exe" -X utf8 serve.py --check
    if errorlevel 1 exit /b 1
    exit /b 0
)
"..\.venv\Scripts\python.exe" -X utf8 serve.py
if not errorlevel 1 exit /b 0
:failed
echo Check the message above. Python 3.11 or newer is required.
pause
exit /b 1
