@echo off
chcp 65001 >nul
setlocal
pushd "%~dp0.." || exit /b 1
call ensure_env.cmd || goto failed
set "VCP_PY=.venv\Scripts\python.exe"
set "VCP_POOL=--nasdaq-tech"
set "VCP_FOLDER=outputs\VCP自动选股"
if /i "%~1"=="--spy" (
  set "VCP_POOL=--spy"
  set "VCP_FOLDER=outputs\VCP自动选股\SPY"
)
if /i "%~1"=="--check" goto check
if /i "%~2"=="--check" goto check
"%VCP_PY%" -X utf8 -m tradingagents.vcp %VCP_POOL%
if errorlevel 1 goto failed
start "" "%VCP_FOLDER%\筛选报告.html"
popd
exit /b 0
:check
"%VCP_PY%" -X utf8 -m tradingagents.vcp %VCP_POOL% --help
set "rc=%errorlevel%"
popd
exit /b %rc%
:failed
echo VCP scan failed. See the message above.
pause
popd
exit /b 1
