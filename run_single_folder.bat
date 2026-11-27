@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul

REM Put this BAT and check_single_folder.py in the project root,
REM next to crop_batch.py, config.json and the venv folder.
REM You can drag one source folder onto this BAT, or double-click to select it.

set "PROJECT_DIR=%~dp0"
if "%PROJECT_DIR:~-1%"=="\" set "PROJECT_DIR=%PROJECT_DIR:~0,-1%"
set "PYTHON=%PROJECT_DIR%\venv\Scripts\python.exe"
set "CROP_SCRIPT=%PROJECT_DIR%\crop_batch.py"
set "CHECK_SCRIPT=%PROJECT_DIR%\check_single_folder.py"
set "OUTPUT_ROOT=%PROJECT_DIR%\single_output"

cd /d "%PROJECT_DIR%"

echo ============================================================
echo Single-folder cloth-aware crop launcher
echo ============================================================

if not exist "%PYTHON%" (
    echo [ERROR] Virtual environment Python was not found:
    echo %PYTHON%
    echo Run 01_install_all.bat first.
    pause
    exit /b 1
)

if not exist "%CROP_SCRIPT%" (
    echo [ERROR] crop_batch.py was not found:
    echo %CROP_SCRIPT%
    pause
    exit /b 1
)

if not exist "%CHECK_SCRIPT%" (
    echo [ERROR] check_single_folder.py was not found:
    echo %CHECK_SCRIPT%
    pause
    exit /b 1
)

set "SOURCE_DIR=%~1"
if defined SOURCE_DIR goto validate_source

for /f "usebackq delims=" %%I in (`powershell.exe -NoProfile -STA -ExecutionPolicy Bypass -Command "Add-Type -AssemblyName System.Windows.Forms; $d=New-Object System.Windows.Forms.FolderBrowserDialog; $d.Description='Select ONE source folder to crop'; $d.ShowNewFolderButton=$false; if($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK){[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; Write-Output $d.SelectedPath}"`) do set "SOURCE_DIR=%%I"

if not defined SOURCE_DIR (
    echo [INFO] No folder was selected.
    pause
    exit /b 0
)

:validate_source
if not exist "%SOURCE_DIR%\" (
    echo [ERROR] The selected path is not a folder:
    echo %SOURCE_DIR%
    pause
    exit /b 1
)

for %%I in ("%SOURCE_DIR%") do set "FOLDER_NAME=%%~nxI"
if not defined FOLDER_NAME set "FOLDER_NAME=single_job"

if not exist "%OUTPUT_ROOT%" mkdir "%OUTPUT_ROOT%"
set "OUTPUT_DIR=%OUTPUT_ROOT%\%FOLDER_NAME%"
set "REPORT_PATH=%OUTPUT_ROOT%\%FOLDER_NAME%_preflight.txt"

echo.
echo Source : %SOURCE_DIR%
echo Output : %OUTPUT_DIR%
echo.
echo IMPORTANT: For missing-image reruns, keep only one type in the selected folder,
echo for example only kz images. This prevents kz/qs files with the same
echo sequence number from overwriting each other.
echo.

"%PYTHON%" "%CHECK_SCRIPT%" "%SOURCE_DIR%" "%REPORT_PATH%"
set "CHECK_CODE=%ERRORLEVEL%"
if not "%CHECK_CODE%"=="0" (
    echo.
    echo [STOP] Preflight check did not pass. Open this report:
    echo %REPORT_PATH%
    pause
    exit /b %CHECK_CODE%
)

if exist "%OUTPUT_DIR%\" (
    echo.
    choice /C YN /N /M "Existing output found. Delete it before rerun? [Y/N]: "
    if errorlevel 2 goto run_crop
    rmdir /s /q "%OUTPUT_DIR%"
)

:run_crop
if not exist "%OUTPUT_DIR%" mkdir "%OUTPUT_DIR%"

echo.
echo Starting crop...
echo.

"%PYTHON%" "%CROP_SCRIPT%" ^
  --input "%SOURCE_DIR%" ^
  --output "%OUTPUT_DIR%" ^
  --config "%PROJECT_DIR%\config.json" ^
  --recursive ^
  --corner-overlay ask

set "RUN_CODE=%ERRORLEVEL%"
echo.
if "%RUN_CODE%"=="0" (
    echo [OK] Single-folder crop completed.
) else (
    echo [WARNING] Crop finished with exit code %RUN_CODE%.
    echo Check crop_log.csv for failed items.
)
echo Output folder:
echo %OUTPUT_DIR%
start "" "%OUTPUT_DIR%"
pause
exit /b %RUN_CODE%
