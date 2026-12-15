@echo off
setlocal

REM Create/update .venv and verify the Python dependencies.
REM Usage: setup_venv.bat

cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
    echo Python is not found in PATH. Install Python 3.10 or newer and retry.
    exit /b 1
)

python -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)"
if errorlevel 1 (
    echo Python 3.10 or newer is required.
    exit /b 1
)

if not exist .venv\Scripts\python.exe (
    echo Creating .venv...
    python -m venv .venv
    if errorlevel 1 (
        echo Failed to create .venv.
        exit /b 1
    )
)

echo Upgrading pip...
.venv\Scripts\python.exe -m pip install --upgrade pip
if errorlevel 1 (
    echo Failed to upgrade pip.
    exit /b 1
)

echo Installing/updating dependencies from requirements.txt...
.venv\Scripts\python.exe -m pip install -r requirements.txt --upgrade
if errorlevel 1 (
    echo Failed to install requirements.
    exit /b 1
)

echo.
echo Installed versions:
.venv\Scripts\python.exe -m pip show ytmusicapi pyinstaller pytest | findstr /B "Name Version"
echo.
echo Done. Start the app: .venv\Scripts\python.exe main.py
exit /b 0
