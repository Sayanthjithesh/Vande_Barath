@echo off
:: Vande Barath Train Reservation - Python Flask
:: Automated run script
cd /d "%~dp0"

echo ========================================
echo  Vande Barath Train Reservation
echo ========================================
echo.

:: Install dependencies
echo [1/3] Installing Python dependencies...
python -m pip install -r requirements.txt
if %errorlevel% neq 0 (
    echo ERROR: Failed to install dependencies.
    pause
    exit /b 1
)

:: Initialize database and seed data
echo [2/3] Initializing database...
python -c "
import app as app_module
import os
os.makedirs(app_module.app.instance_path, exist_ok=True)
app_module.init_db()
app_module.seed_data()
print('Database ready.')
"
if %errorlevel% neq 0 (
    echo ERROR: Failed to initialize database.
    pause
    exit /b 1
)

:: Run tests
echo [3/3] Running tests...
python -m pytest tests/ -q
if %errorlevel% neq 0 (
    echo ERROR: Tests failed; the application is not ready to launch.
    exit /b 1
)

echo.
echo ========================================
echo  Starting server at http://localhost:5000
echo ========================================
echo.
python app.py
