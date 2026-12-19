@echo off
chcp 65001 >nul
setlocal
if /i "%~1"=="--check" (
    call "%~dp0启动VCP选股.cmd" --spy --check
) else (
    call "%~dp0启动VCP选股.cmd" --spy
)
exit /b %errorlevel%
