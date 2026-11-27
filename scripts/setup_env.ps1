# $ErrorActionPreference = "Stop"   # 注释掉，避免版本检测循环意外中断
$Root = Split-Path -Parent $PSScriptRoot
$Venv = Join-Path $Root "venv"

Write-Host "============================================================"
Write-Host "Cloth-aware cropper: environment setup"
Write-Host "============================================================"

$Selected = $null
if (Get-Command py -ErrorAction SilentlyContinue) {
    foreach ($Version in @("3.12", "3.11", "3.13")) {
        & py "-$Version" -c "import sys; raise SystemExit(0 if (3,11) <= sys.version_info[:2] < (3,14) else 1)" 2>$null
        if ($LASTEXITCODE -eq 0) {
            $Selected = @{Exe="py"; Args=@("-$Version")}
            break
        }
    }
}
if (-not $Selected -and (Get-Command python -ErrorAction SilentlyContinue)) {
    & python -c "import sys; raise SystemExit(0 if (3,11) <= sys.version_info[:2] < (3,14) else 1)"
    if ($LASTEXITCODE -eq 0) { $Selected = @{Exe="python"; Args=@()} }
}
if (-not $Selected) {
    Write-Host "[ERROR] Python 3.11/3.12/3.13 not found." -ForegroundColor Red
    Write-Host "Install 64-bit Python, enable 'Add Python to PATH', then run again."
    exit 1
}

Write-Host "[OK] Python command: $($Selected.Exe) $($Selected.Args -join ' ')"
if (-not (Test-Path (Join-Path $Venv "Scripts\python.exe"))) {
    Write-Host "[1/3] Creating virtual environment..."
    & $Selected.Exe @($Selected.Args) -m venv $Venv
}
$Python = Join-Path $Venv "Scripts\python.exe"
Write-Host "[2/3] Installing/updating dependencies (using Tsinghua mirror)..."
& $Python -m pip install --upgrade pip setuptools wheel -i https://pypi.tuna.tsinghua.edu.cn/simple
& $Python -m pip install -r (Join-Path $Root "requirements.txt") -i https://pypi.tuna.tsinghua.edu.cn/simple
Write-Host "[3/3] Checking environment (models may still be missing)..."
& $Python (Join-Path $Root "scripts\env_check.py") --allow-missing-models
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Write-Host "[OK] Environment setup completed."