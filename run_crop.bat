@echo off
setlocal EnableExtensions DisableDelayedExpansion
cd /d "%~dp0"
title Cloth-aware batch crop

set "PROJECT_DIR=%~dp0"
set "PY=%PROJECT_DIR%venv\Scripts\python.exe"
if not exist "%PY%" set "PY=%PROJECT_DIR%.venv\Scripts\python.exe"
set "CROP_SCRIPT=%PROJECT_DIR%crop_batch.py"
set "CONFIG=%PROJECT_DIR%config.json"
set "INPUT_DIR=%PROJECT_DIR%input"
set "OUTPUT_DIR=%PROJECT_DIR%output"
set "U2NET_HOME=%PROJECT_DIR%models"

if not exist "%PY%" goto missing_python
if not exist "%CROP_SCRIPT%" goto missing_script
if not exist "%CONFIG%" goto missing_config
if not exist "%PROJECT_DIR%models\u2net_human_seg.onnx" goto missing_human_model
if not exist "%PROJECT_DIR%models\u2net_cloth_seg.onnx" goto missing_cloth_model

if not exist "%INPUT_DIR%" mkdir "%INPUT_DIR%"
if not exist "%OUTPUT_DIR%" mkdir "%OUTPUT_DIR%"

echo ============================================================
echo Cloth-aware batch crop
echo ============================================================
echo Project: %PROJECT_DIR%
echo Input  : %INPUT_DIR%
echo Output : %OUTPUT_DIR%
echo.

"%PY%" "%CROP_SCRIPT%" ^
  --input "%INPUT_DIR%" ^
  --output "%OUTPUT_DIR%" ^
  --config "%CONFIG%" ^
  --recursive ^
  --corner-overlay ask

set "RC=%ERRORLEVEL%"
echo.
if "%RC%"=="0" (
  echo [OK] Crop completed.
) else (
  echo [WARNING] Crop finished with exit code %RC%.
  echo Check output\crop_log.csv for details.
)
echo Output folder: %OUTPUT_DIR%
echo Failed originals folder is controlled by config.json.
if exist "%OUTPUT_DIR%" start "" "%OUTPUT_DIR%"
echo.
pause
exit /b %RC%

:missing_python
echo [ERROR] Python environment was not found.
echo Expected: %PROJECT_DIR%venv\Scripts\python.exe
echo Or      : %PROJECT_DIR%.venv\Scripts\python.exe
goto stop_error

:missing_script
echo [ERROR] crop_batch.py was not found:
echo %CROP_SCRIPT%
goto stop_error

:missing_config
echo [ERROR] config.json was not found:
echo %CONFIG%
goto stop_error

:missing_human_model
echo [ERROR] Human segmentation model was not found:
echo %PROJECT_DIR%models\u2net_human_seg.onnx
goto stop_error

:missing_cloth_model
echo [ERROR] Cloth segmentation model was not found:
echo %PROJECT_DIR%models\u2net_cloth_seg.onnx
goto stop_error

:stop_error
echo.
pause
exit /b 1
