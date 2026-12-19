@echo off
chcp 65001 >nul
setlocal
pushd "%~dp0.." || exit /b 1
call ensure_env.cmd || goto failed
set "FLAGS="
if /i "%~1"=="--check" set "FLAGS=--help"
".venv\Scripts\python.exe" -X utf8 -m tradingagents.vcp.live %FLAGS%
if errorlevel 1 goto failed
popd
exit /b 0
:failed
pause
popd
exit /b 1
