@echo off
setlocal
cd /d "%~dp0" || exit /b 1
call ..\ensure_env.cmd || goto failed
if /i "%~1"=="--check" (
    "..\.venv\Scripts\python.exe" -X utf8 -c "import minute_monitor; from cli.main import app; print('Minute monitor OK')"
    if errorlevel 1 exit /b 1
    exit /b 0
)
"..\.venv\Scripts\python.exe" -X utf8 minute_monitor.py
if not errorlevel 1 exit /b 0
:failed
pause
exit /b 1
