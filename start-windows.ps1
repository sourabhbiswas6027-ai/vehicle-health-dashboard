<#
.SYNOPSIS
    Starts the multi-brand Vehicle Health Dashboard on Windows.
.PARAMETER Lan
    Bind to 0.0.0.0 so an iPad on the same trusted Wi-Fi network can access the dashboard.
.PARAMETER Port
    Port to listen on (default: 8000).
#>
param(
    [switch]$Lan,
    [int]$Port = 8000
)

$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectDir

$VenvPython = Join-Path $ProjectDir ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    Write-Host "Virtual environment not found. Run setup first:" -ForegroundColor Yellow
    Write-Host "  py -m venv .venv"
    Write-Host "  .\.venv\Scripts\Activate.ps1"
    Write-Host "  pip install -r requirements.txt"
    exit 1
}

if ($Lan) {
    $BindHost = "0.0.0.0"
    Write-Host ""
    Write-Host "Starting dashboard in TRUSTED LAN mode on port $Port..." -ForegroundColor Cyan
    $IpAddresses = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" } |
        Select-Object -ExpandProperty IPAddress
    Write-Host "Laptop URL: http://127.0.0.1:$Port" -ForegroundColor Green
    if ($IpAddresses) {
        foreach ($ip in $IpAddresses) {
            Write-Host "iPad Safari URL (same trusted Wi-Fi): http://${ip}:$Port" -ForegroundColor Green
        }
    }
    Write-Host "Note: If iPad cannot connect, allow inbound TCP port $Port on your PRIVATE Windows Firewall profile." -ForegroundColor Yellow
    Write-Host ""
} else {
    $BindHost = "127.0.0.1"
    Write-Host ""
    Write-Host "Starting dashboard in LOCAL-ONLY mode..." -ForegroundColor Cyan
    Write-Host "Open in browser: http://127.0.0.1:$Port" -ForegroundColor Green
    Write-Host "Tip: Use '.\start-windows.ps1 -Lan' for iPad Safari access on trusted Wi-Fi." -ForegroundColor Gray
    Write-Host ""
}

& $VenvPython -m uvicorn backend.main:app --host $BindHost --port $Port
