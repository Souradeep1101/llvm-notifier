$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

if (-not (Test-Path ".env")) {
    Write-Host "No .env file found. Copy .env.example to .env and fill in your email settings first." -ForegroundColor Yellow
    exit 1
}

python notifier.py --watch
