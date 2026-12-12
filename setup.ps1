<#
.SYNOPSIS
  One-click Windows setup for Shopee Video Android MCP & Control Center.
  1) Creates Python .venv and installs requirements.txt
  2) Downloads official Google Android Platform-Tools (adb.exe) into tools\platform-tools
  3) Downloads official scrcpy (60 FPS screen mirror) into tools\scrcpy
#>
[CmdletBinding()]
param(
    [switch]$SkipScrcpy,
    [switch]$SkipTests
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectRoot

Write-Host "========================================================================" -ForegroundColor Cyan
Write-Host "  Shopee Video Android MCP — Automated Windows Setup" -ForegroundColor Cyan
Write-Host "========================================================================" -ForegroundColor Cyan

# 1. Check Python 3.11+
$pyCmd = Get-Command python -ErrorAction SilentlyContinue
if (-not $pyCmd) {
    throw "Python 3.11+ khong tim thay trong PATH. Hay cai Python tu https://www.python.org/downloads/ (tich Add Python to PATH)."
}
Write-Host "[1/4] Python: $(& python --version)" -ForegroundColor Green

# 2. Create .venv & install requirements
$venvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    Write-Host "[2/4] Dang tao Python virtual environment (.venv)..." -ForegroundColor Yellow
    & python -m venv .venv
}
Write-Host "[2/4] Dang cai dat thu vien tu requirements.txt..." -ForegroundColor Yellow
& $venvPython -m pip install --upgrade pip -q
& $venvPython -m pip install -r requirements.txt

# 3. Download official Google Android Platform-Tools (adb.exe)
$adbExe = Join-Path $ProjectRoot "tools\platform-tools\adb.exe"
if (-not (Test-Path $adbExe)) {
    Write-Host "[3/4] Dang tai Google Android Platform-Tools (adb.exe)..." -ForegroundColor Yellow
    New-Item -ItemType Directory -Force -Path (Join-Path $ProjectRoot "tools") | Out-Null
    $adbZip = Join-Path $env:TEMP "platform-tools-latest-windows.zip"
    Invoke-WebRequest -UseBasicParsing -Uri "https://dl.google.com/android/repository/platform-tools-latest-windows.zip" -OutFile $adbZip
    Expand-Archive -Path $adbZip -DestinationPath (Join-Path $ProjectRoot "tools") -Force
    Remove-Item -Force $adbZip -ErrorAction SilentlyContinue
}
if (Test-Path $adbExe) {
    Write-Host "[3/4] ADB san sang: $adbExe" -ForegroundColor Green
} else {
    throw "Khong cai dat duoc adb.exe tai $adbExe"
}

# 4. Download official scrcpy (optional, recommended for 60 FPS screen view)
$scrcpyExe = Join-Path $ProjectRoot "tools\scrcpy\scrcpy.exe"
if (-not $SkipScrcpy -and -not (Test-Path $scrcpyExe)) {
    Write-Host "[4/4] Dang tai scrcpy (xem man hinh dien thoai 60 FPS)..." -ForegroundColor Yellow
    try {
        $release = Invoke-RestMethod -Uri "https://api.github.com/repos/Genymobile/scrcpy/releases/latest" -Headers @{ "User-Agent" = "shopee-video-android-mcp-setup" }
        $asset = $release.assets | Where-Object { $_.name -match "win64.*\.zip$" } | Select-Object -First 1
        if ($asset) {
            $scZip = Join-Path $env:TEMP $asset.name
            Invoke-WebRequest -UseBasicParsing -Uri $asset.browser_download_url -OutFile $scZip
            $extractDir = Join-Path $env:TEMP "scrcpy_extract_$(Get-Random)"
            Expand-Archive -Path $scZip -DestinationPath $extractDir -Force
            $inner = Get-ChildItem -Directory $extractDir | Select-Object -First 1
            $targetScrcpy = Join-Path $ProjectRoot "tools\scrcpy"
            New-Item -ItemType Directory -Force -Path $targetScrcpy | Out-Null
            if ($inner) {
                Copy-Item -Path (Join-Path $inner.FullName "*") -Destination $targetScrcpy -Recurse -Force
            } else {
                Copy-Item -Path (Join-Path $extractDir "*") -Destination $targetScrcpy -Recurse -Force
            }
            Remove-Item -Recurse -Force $extractDir, $scZip -ErrorAction SilentlyContinue
            Write-Host "[4/4] scrcpy san sang: $scrcpyExe" -ForegroundColor Green
        }
    } catch {
        Write-Warning "Bo qua tai scrcpy (khong bat buoc): $($_.Exception.Message)"
    }
} elseif (Test-Path $scrcpyExe) {
    Write-Host "[4/4] scrcpy da san sang: $scrcpyExe" -ForegroundColor Green
}

if (-not $SkipTests) {
    Write-Host ""
    Write-Host "Dang chay kiem thu he thong..." -ForegroundColor Yellow
    & $venvPython -m unittest discover -s tests -q
    if ($LASTEXITCODE -ne 0) {
        throw "Bo kiem thu co loi (exit code $LASTEXITCODE)."
    }
}

Write-Host ""
Write-Host "========================================================================" -ForegroundColor Green
Write-Host "  CAI DAT HOAN TAT!" -ForegroundColor Green
Write-Host "  - Mo Web UI          : nhap dup run.bat (http://127.0.0.1:8000)" -ForegroundColor Green
Write-Host "  - Mo MCP HTTP local  : nhap dup run_mcp_http.bat" -ForegroundColor Green
Write-Host "  - Mo MCP Tunnel HTTPS: nhap dup run_mcp_tunnel.bat" -ForegroundColor Green
Write-Host "========================================================================" -ForegroundColor Green
