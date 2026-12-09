@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
if exist "data\browsers" (
  set "PLAYWRIGHT_BROWSERS_PATH=%CD%\data\browsers"
) else if exist ".audit-browsers" (
  set "PLAYWRIGHT_BROWSERS_PATH=%CD%\.audit-browsers"
)
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" checkin.py %*
) else if exist ".audit-venv\Scripts\python.exe" (
  ".audit-venv\Scripts\python.exe" checkin.py %*
) else (
  python checkin.py %*
)
if not "%CHECKIN_NO_BROWSER%"=="1" pause
