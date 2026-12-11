@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PYTHONUTF8=1"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" checkin.py %*
) else if exist ".audit-venv\Scripts\python.exe" (
  ".audit-venv\Scripts\python.exe" checkin.py %*
) else (
  python checkin.py %*
)
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" if not "%EXIT_CODE%"=="75" if not "%CHECKIN_NO_BROWSER%"=="1" pause
exit /b %EXIT_CODE%
