@echo off
setlocal

REM Clean previous build
rmdir /s /q build dist 2>nul

REM Build from spec (excludes .gitkeep via Tree, no UPX, version info)
if exist .venv\Scripts\python.exe (
    .venv\Scripts\python.exe -m PyInstaller --clean --noconfirm Riptheca.spec
) else (
    python -m PyInstaller --clean --noconfirm Riptheca.spec
)

if errorlevel 1 (
    echo BUILD FAILED
    exit /b 1
)

REM Optional code signing (uncomment when cert.pfx is available)
REM if exist cert.pfx signtool sign /f cert.pfx /p %CERT_PASSWORD% /tr http://timestamp.digicert.com /td sha256 /fd sha256 dist\Riptheca.exe

echo BUILD OK: dist\Riptheca.exe
