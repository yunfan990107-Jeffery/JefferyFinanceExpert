[CmdletBinding()]
param([ValidateSet('daily','bootstrap')][string]$Mode = 'daily')

$ErrorActionPreference = 'Stop'
$paperRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$paperPython = Join-Path $paperRoot '.venv\Scripts\python.exe'
$paperLog = Join-Path $paperRoot 'logs\paper-holdings.log'
New-Item -ItemType Directory -Path (Split-Path -Parent $paperLog) -Force | Out-Null
Push-Location -LiteralPath $paperRoot
try {
    $env:PYTHONIOENCODING = 'utf-8'
    & $paperPython -B -u -m core.paper_trading.job $Mode >> $paperLog
    exit $LASTEXITCODE
} finally { Pop-Location }
