# Windows launcher for PlayItNews — thin wrapper around launcher.py.
# Starts: main.py (Telegram bot) + webapp.py (dashboard) + optional cloudflared
#         tunnel + optional local telegram-bot-api server.
#
#   .\start.ps1                 # all of the above
#   .\start.ps1 --no-tunnel     # any launcher.py flag is passed through
# If PowerShell blocks the script:  Set-ExecutionPolicy -Scope CurrentUser RemoteSigned

$ErrorActionPreference = "Stop"
Set-Location -Path $PSScriptRoot

$VenvPy = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPy)) {
    Write-Error ".venv not found. Create it: py -3.12 -m venv .venv ; .\.venv\Scripts\pip install -r requirements.txt"
}

# Force UTF-8 in child Python processes so logs/cyrillic don't end up as mojibake.
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUTF8       = "1"

& $VenvPy -u launcher.py @args
exit $LASTEXITCODE
