# win-jump act (design B.2): once the environment serves the candidate, one ordinary command as an assistant's first
# call of a new session (S1), then status every 5 s in that session until the jump has ended or the time is up.
# The chain it triggers: the due check starts update --check-job; client-update brings <Expect>; the next call by the
# new client re-checks at once; engine-update brings the channel's engine; plugin-update calls the stand-in claude.
#
#   act.ps1 -Expect <version> -Env staging [-TimeoutSec 150]
# Writes act-since.txt (unix ms: the windows that count start here) and state-after.json. The command's output (guidance
# text) is never printed or kept.
param([Parameter(Mandatory)][string]$Expect, [string]$Env = 'staging', [int]$TimeoutSec = 150)
. "$PSScriptRoot\lib.ps1"
. "$PSScriptRoot\state.ps1"
$o = Get-Origins $Env

Write-Phase 'wait for the candidate'
$until = (Get-Date).AddSeconds(180)
do {
    $served = try { (Invoke-RestMethod -TimeoutSec 20 "$($o.public)/marketplace.json").plugins[0].version } catch { $null }
    if ($served -eq $Expect) { break }
    Start-Sleep -Seconds 5
} while ((Get-Date) -lt $until)
if ($served -ne $Expect) { Fail "$($o.public) still serves plugin $served, not $Expect" }
End-Phase 'act-wait'

Write-Phase 'act'
$env:CLAUDE_CODE_SESSION_ID = 'S1'
$since = [datetimeoffset]::UtcNow.ToUnixTimeMilliseconds()
Set-Content -Path (Join-Path $script:Out 'act-since.txt') -Value $since
$null = Invoke-Theodore 120 guide pptx
Write-Host "guide pptx exit $LASTEXITCODE (output not kept)"
$deadline = (Get-Date).AddSeconds($TimeoutSec)
$polls = 0
do {
    Start-Sleep -Seconds 5
    $polls++
    $state = Get-JumpState
    $done = $state.client -eq $Expect -and $state.plugin_claude -eq $Expect -and $state.plugin_home -eq $Expect -and
            -not $state.update.pending -and $state.update.checked_client -eq $Expect
    Write-Host ("{0,3} s: client {1}, Theodore's plugin {2}, Claude Code's plugin {3}, engine {4}" -f ($polls * 5), $state.client, $state.plugin_home, $state.plugin_claude, $state.engine)
} while (-not $done -and (Get-Date) -lt $deadline)
$state | ConvertTo-Json -Depth 6 | Set-Content (Join-Path $script:Out 'state-after.json')
Add-Content -Path (Join-Path $script:Out 'timings.txt') -Value "jump`t$($polls * 5)"
End-Phase 'act'
if (-not $done) { Write-Host "::warning::the jump had not ended after $TimeoutSec s; assert names what is missing" }
