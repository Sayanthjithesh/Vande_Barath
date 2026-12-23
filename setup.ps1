#requires -Version 5.1
<#
.SYNOPSIS
    Installs and initializes the Vande Barath Train Reservation Flask app.
.DESCRIPTION
    Installs Python dependencies, prepares the SQLite database, and runs tests.
#>

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    Write-Host "ERROR: Python was not found. Install Python and ensure it is on PATH." -ForegroundColor Red
    exit 1
}

Write-Host "=== Vande Barath Train Reservation - Python Setup ===" -ForegroundColor Cyan

Write-Host "`n[1/3] Installing Python dependencies..." -ForegroundColor Yellow
python -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) {
    Write-Host "ERROR: Failed to install dependencies." -ForegroundColor Red
    exit 1
}

Write-Host "`n[2/3] Initializing the SQLite database..." -ForegroundColor Yellow
python -c "import os; import app as app_module; os.makedirs(app_module.app.instance_path, exist_ok=True); app_module.init_db(); app_module.seed_data(); print('Database ready.')"
if ($LASTEXITCODE -ne 0) {
    Write-Host "ERROR: Failed to initialize the database." -ForegroundColor Red
    exit 1
}

Write-Host "`n[3/3] Running tests..." -ForegroundColor Yellow
python -m pytest tests/ -q
if ($LASTEXITCODE -ne 0) {
    Write-Host "ERROR: Tests failed; the application is not ready to launch." -ForegroundColor Red
    exit 1
}

Write-Host "`nSetup complete. Start the app with .\run.ps1 or .\run.bat." -ForegroundColor Green
Write-Host "Then open http://localhost:5000" -ForegroundColor Cyan
