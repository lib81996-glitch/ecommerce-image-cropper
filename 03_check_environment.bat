@echo off
setlocal
cd /d "%~dp0"
set "PY=%~dp0venv\Scripts\python.exe"
if not exist "%PY%" (
  echo [ERROR] venv Python not found. Run 01_ first.
  pause
  exit /b 1
)
set "U2NET_HOME=%~dp0models"
"%PY%" "%~dp0scripts\env_check.py"
set "RC=%ERRORLEVEL%"
pause
exit /b %RC%
