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
echo   Shopee Video Android - MCP Server (Streamable HTTP)
echo   MCP Endpoint: http://127.0.0.1:8766/mcp
echo   Dong bo Web UI (neu dang chay): http://127.0.0.1:8000
echo   Nhan Ctrl+C de dung may chu MCP.
echo ============================================================

"%PYTHON_EXE%" -m app.mcp_server --transport streamable-http --host 127.0.0.1 --port 8766
endlocal
