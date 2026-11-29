# Install or update the per-user 18:30 paper job. No browser/Codex dependency.
[CmdletBinding()]
param([switch]$StartNow)

$ErrorActionPreference = 'Stop'
$paperRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$paperPython = Join-Path $paperRoot '.venv\Scripts\python.exe'
$paperRunner = Join-Path $PSScriptRoot 'run_paper_holdings.ps1'
if (-not (Test-Path -LiteralPath $paperPython -PathType Leaf)) { throw 'Project Python environment missing.' }
if ((Get-TimeZone).Id -ne 'China Standard Time') { throw 'Expected Windows China Standard Time (UTC+08:00).' }

Push-Location -LiteralPath $paperRoot
try {
    & $paperPython -B -m core.paper_trading.job initialize
    if ($LASTEXITCODE -ne 0) { throw 'Paper account initialization failed.' }
} finally { Pop-Location }

$paperTask = 'JefferyFinanceExpert-PaperHoldings'
$paperPowerShell = (Get-Command powershell.exe).Source
$paperAction = New-ScheduledTaskAction -Execute $paperPowerShell `
    -Argument ('-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "{0}"' -f $paperRunner) `
    -WorkingDirectory $paperRoot
$paperTrigger = New-ScheduledTaskTrigger -Daily -At ([datetime]::Today.AddHours(18).AddMinutes(30))
$paperSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
    -RestartCount 4 -RestartInterval (New-TimeSpan -Minutes 30) `
    -ExecutionTimeLimit (New-TimeSpan -Hours 3) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$paperUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$paperPrincipal = New-ScheduledTaskPrincipal -UserId $paperUser -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $paperTask -Action $paperAction -Trigger $paperTrigger `
    -Settings $paperSettings -Principal $paperPrincipal -Description 'D23 virtual account; no live orders or LLM.' -Force | Out-Null
if ($StartNow) { Start-ScheduledTask -TaskName $paperTask }
Get-ScheduledTask -TaskName $paperTask | Select-Object TaskName,State
Get-ScheduledTaskInfo -TaskName $paperTask | Select-Object LastRunTime,NextRunTime,LastTaskResult
