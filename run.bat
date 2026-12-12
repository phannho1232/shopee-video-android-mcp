@echo off
setlocal
cd /d "%~dp0"

set "PYTHON_EXE=%~dp0.venv\Scripts\python.exe"
if not exist "%PYTHON_EXE%" (
    echo [LOI] Khong tim thay Python trong .venv: "%PYTHON_EXE%"
    pause
    exit /b 1
)

echo ============================================================
echo   Shopee Video Control Center - Khoi dong giao dien Web
echo   Dia chi truy cap: http://127.0.0.1:8000
echo   Nhan Ctrl+C de dung may chu.
echo ============================================================

start "" cmd /c "timeout /t 2 /nobreak >nul & start "" http://127.0.0.1:8000"
"%PYTHON_EXE%" -m app
endlocal
