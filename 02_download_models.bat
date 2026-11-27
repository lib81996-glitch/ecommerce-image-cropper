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
"%PY%" "%~dp0scripts\download_models.py"
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" echo [ERROR] Model download failed.
pause
exit /b %RC%
