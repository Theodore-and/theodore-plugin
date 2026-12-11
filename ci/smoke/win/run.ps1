# Run one win-jump phase where the detector sees console windows: `here` (the runner's own session, proven on the
# hosted images 7 Dec 2026) or `session` (the signed-in user's interactive session, through a scheduled task with /IT:
# the fallback). A scheduled task starts with the user's stored environment, so the variables the phases read are
# handed over in a file under $WIN_JUMP_DIR, removed when the phase ends (never in the artifact).
#
#   run.ps1 -Mode here|session -Script <arrange.ps1|act.ps1|assert.ps1> -Arguments @(...)
param([ValidateSet('here', 'session', '')][string]$Mode = 'here', [Parameter(Mandatory)][string]$Script, [string[]]$Arguments = @())
. "$PSScriptRoot\lib.ps1"
if ($Mode -ne 'session') {
    & "$PSScriptRoot\$Script" @Arguments
    exit $LASTEXITCODE
}
$handover = Join-Path $script:Out 'session-env.ps1'
$names = 'SMOKE_CODE_TOKEN', 'WIN_JUMP_ENGINE_FROM', 'RUNNER_TEMP', 'GITHUB_OUTPUT', 'GITHUB_STEP_SUMMARY'
($names | Where-Object { Test-Path "Env:\$_" } | ForEach-Object { "`$env:$_ = '$((Get-Item "Env:\$_").Value -replace "'", "''")'" }) -join "`n" |
    Set-Content -Path $handover
$inner = Join-Path $script:Out 'session-phase.ps1'
$python = (Get-Command python).Source
Set-Content -Path $inner -Value @"
. '$handover'
`$env:Path = '$(Split-Path $python);' + `$env:Path
& '$PSScriptRoot\$Script' $(($Arguments | ForEach-Object { "'$($_ -replace "'", "''")'" }) -join ' ')
exit `$LASTEXITCODE
"@
try { $rc = Invoke-InteractiveSession -Script $inner -Arguments @() -TimeoutSec 900 -Name "win-jump-$([IO.Path]::GetFileNameWithoutExtension($Script))" }
finally { Remove-Item -Force -ErrorAction SilentlyContinue $handover, $inner }
exit $rc
