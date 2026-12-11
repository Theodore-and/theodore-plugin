# The positive control alone (design B.2, arrange 1): build the tools when missing, process-creation auditing, the
# window watcher, then a console child started without CREATE_NO_WINDOW from a windowless pythonw.exe. Exactly one
# console window must be attributed to it, and none to its CREATE_NO_WINDOW twin, or the job fails "detector blind".
#
#   control.ps1 -Python <python.exe> [-Mode here|session] [-ConsoleHost conhost|terminal|default]
#
# here     in this process's own session (the runner's)
# session  in the signed-in user's interactive session, through a scheduled task with /IT (the fallback); the watcher
#          and the control then both run there
# -ConsoleHost: which host new consoles get (default: leave the image's setting; Windows Server 2025 images hand
# consoles to Windows Terminal, as Windows 11 does).
# Writes control-result.json and mode.txt under $env:WIN_JUMP_DIR; exit 0 when the detector sees, 1 when blind.
param([Parameter(Mandatory)][string]$Python, [ValidateSet('here', 'session')][string]$Mode = 'here',
      [ValidateSet('conhost', 'terminal', 'default')][string]$ConsoleHost = 'default', [switch]$Inner)
. "$PSScriptRoot\lib.ps1"

if ($Mode -eq 'session' -and -not $Inner) {
    if (-not (Test-Path "$script:Tools\watch.exe")) { Build-Tools }
    Enable-ProcessAudit
    $rc = Invoke-InteractiveSession -Script "$PSScriptRoot\control.ps1" -Arguments @('-Python', "`"$Python`"", '-Mode', 'session', '-ConsoleHost', $ConsoleHost, '-Inner') -TimeoutSec 120 -Name 'win-jump-control'
    Write-Host "interactive-session control exit: $rc"
    exit $rc
}

if (-not (Test-Path "$script:Tools\watch.exe")) { Build-Tools }
if (-not $Inner) { Enable-ProcessAudit } elseif (-not (Test-Path (Join-Path $script:Out 'audit-from.txt'))) { Enable-ProcessAudit }
Show-Session
Set-ConsoleHost $ConsoleHost
Start-Watcher
$seen = Invoke-PositiveControl -Python $Python
Set-Content -Path (Join-Path $script:Out 'mode.txt') -Value "$Mode $ConsoleHost"
if ($seen -ne 1) {
    Write-Host "::warning::detector blind in mode '$Mode': $seen window(s) attributed to the control (1 expected)"
    exit 1
}
Write-Host "detector sees console windows in mode '$Mode'"
exit 0
