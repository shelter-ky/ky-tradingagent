@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" (
    python -m venv .venv
    if errorlevel 1 exit /b 1
)
if not exist ".venv\ky-v004-ready" (
    "%PY%" -m pip install -e .
    if errorlevel 1 exit /b 1
    "%PY%" -c "import tradingagents, pandas, requests, openpyxl, matplotlib, cryptography; from zoneinfo import ZoneInfo; ZoneInfo('America/New_York'); assert tradingagents.__version__ == '0.0.4'"
    if errorlevel 1 exit /b 1
    type nul > ".venv\ky-v004-ready"
)
exit /b 0
