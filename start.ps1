$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

$PythonExe = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $PythonExe)) {
    Write-Error "Khong tim thay Python trong .venv: $PythonExe"
    exit 1
}

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  Shopee Video Control Center - Khoi dong giao dien Web" -ForegroundColor Cyan
Write-Host "  Dia chi truy cap: http://127.0.0.1:8000" -ForegroundColor Green
Write-Host "  Nhan Ctrl+C de dung may chu." -ForegroundColor Yellow
Write-Host "============================================================" -ForegroundColor Cyan

Start-Job -ScriptBlock {
    Start-Sleep -Seconds 2
    Start-Process "http://127.0.0.1:8000"
} | Out-Null

& $PythonExe -m app
