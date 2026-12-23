#requires -Version 5.1
<#
.SYNOPSIS
    Automated setup and run for the Vande Barath Train Reservation (Flask).
.DESCRIPTION
    Installs Python dependencies, initializes the SQLite database,
    runs the test suite, and starts the Flask development server.
#>

$ErrorActionPreference = "Stop"
$PROJECT_ROOT = $PSScriptRoot
Set-Location $PROJECT_ROOT

if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    Write-Host "ERROR: Python was not found. Install Python and ensure it is on PATH." -ForegroundColor Red
    exit 1
}

Write-Host "========================================" -ForegroundColor Cyan
Write-Host "  Vande Barath Train Reservation (Flask)" -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor Cyan
Write-Host ""

# 1. Install dependencies
Write-Host "[1/3] Installing Python dependencies..." -ForegroundColor Yellow
python -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) {
    Write-Host "ERROR: Failed to install dependencies." -ForegroundColor Red
    exit 1
}

# 2. Initialize database
Write-Host "[2/3] Initializing database..." -ForegroundColor Yellow
python -c "
import os
import app as app_module
os.makedirs(app_module.app.instance_path, exist_ok=True)
app_module.init_db()
app_module.seed_data()
print('Database ready.')
"
if ($LASTEXITCODE -ne 0) {
    Write-Host "ERROR: Failed to initialize database." -ForegroundColor Red
    exit 1
}

# 3. Run tests
Write-Host "[3/3] Running tests..." -ForegroundColor Yellow
python -m pytest tests/ -q
if ($LASTEXITCODE -ne 0) {
    Write-Host "ERROR: Tests failed; the application is not ready to launch." -ForegroundColor Red
    exit 1
}

Write-Host ""
Write-Host "========================================" -ForegroundColor Cyan
Write-Host "  Server starting at http://localhost:5000" -ForegroundColor Cyan
Write-Host "========================================" -ForegroundColor Cyan
Write-Host ""

python app.py
