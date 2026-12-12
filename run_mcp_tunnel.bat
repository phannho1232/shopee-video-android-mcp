@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONPATH=%~dp0
echo ========================================================================
echo   Shopee Video Android MCP — Remote HTTPS Tunnel (Cloudflare / localhost.run + Token)
echo   Dung cho AI Agent chay tren VPS/Linux tu xa (OpenClaw, Cloud Agent, n8n...)
echo ========================================================================
echo.
"%~dp0.venv\Scripts\python.exe" -m app.mcp_tunnel --port 8767
pause
