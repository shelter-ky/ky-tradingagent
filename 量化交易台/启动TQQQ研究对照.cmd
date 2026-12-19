@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0.." || exit /b 1
call ensure_env.cmd || goto failed
if /i "%~1"=="--check" (
    ".venv\Scripts\python.exe" -X utf8 -c "import runpy,sys; sys.path.insert(0,'work'); runpy.run_path('work/tqqq_risk_forward.py'); print('Forward study OK')"
    if errorlevel 1 exit /b 1
    exit /b 0
)
".venv\Scripts\python.exe" -X utf8 work\tqqq_risk_forward.py
if not errorlevel 1 exit /b 0
:failed
pause
exit /b 1
