@echo off
setlocal
cd /d "%~dp0"
echo [1/3] Setup Python environment...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\setup_env.ps1"
if errorlevel 1 goto :fail
set "PY=%~dp0venv\Scripts\python.exe"
set "U2NET_HOME=%~dp0models"
echo [2/3] Download official models...
"%PY%" "%~dp0scripts\download_models.py"
if errorlevel 1 goto :fail
echo [3/3] Final environment check...
"%PY%" "%~dp0scripts\env_check.py"
if errorlevel 1 goto :fail
echo.
echo [OK] Installation completed. You can run run_crop.bat now.
pause
exit /b 0
:fail
echo.
echo [ERROR] Installation failed. Read the messages above.
pause
exit /b 1
