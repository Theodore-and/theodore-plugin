# win-jump assert (design B.3). Every failed assertion is named; the job fails when any is.
#
#   assert.ps1 -Expect <version> -Env staging
#
#   1. client: <Expect> is current (client\current.txt, status), its folder is there;
#   2. engine, same session: update.json checked_session S1 and checked_client <Expect>, nothing pending, no failure;
#      the engine moved when the arrange pinned an older one (WIN_JUMP_ENGINE_FROM);
#   3. Claude Code's copy: installed_plugins.json names theodore@theodore <Expect>; its cache folder holds exactly the
#      candidate archive's files (from the environment's download host); the stand-in saw `plugin marketplace update
#      theodore` before `plugin update theodore@theodore`, both from processes of client <Expect>; no retry left for
#      claude-code; Theodore's own copy is <Expect>;
#   4. zero console windows from the new code during act: a window whose lineage holds a process of client <Expect>,
#      of the plugin's <Expect> folders or of the engine fails the job; one from the `from` code is reported only (old
#      code cannot be changed); every stand-in call from act had no visible console; the positive control counted 1;
#   5. clean end: doctor exits OK.
# Then the artifact's files are scrubbed (no code, token or address) and copied to $WIN_JUMP_DIR\artifact.
param([Parameter(Mandatory)][string]$Expect, [string]$Env = 'staging')
. "$PSScriptRoot\lib.ps1"
. "$PSScriptRoot\state.ps1"
$o = Get-Origins $Env
$problems = [System.Collections.Generic.List[string]]::new()
function Check([bool]$ok, [string]$what) { if ($ok) { Write-Host "ok   $what" } else { Write-Host "FAIL $what"; $problems.Add($what) } }
$h = $env:THEODORE_HOME
$state = Read-JsonFile (Join-Path $script:Out 'state-after.json')
$before = Read-JsonFile (Join-Path $script:Out 'state-before.json')
$since = [long](Get-Content (Join-Path $script:Out 'act-since.txt'))

Write-Phase 'assert'
# 1. client
Check ($state.client -eq $Expect) "1. client\current.txt is $Expect (got $($state.client))"
Check ($state.client_status -eq $Expect) "1. status reports client $Expect (got $($state.client_status))"
Check (Test-Path "$h\client\$Expect") "1. client\$Expect is there"

# 2. engine, same session
$u = $state.update
Check ($u.checked_session -eq 'S1') "2. the update check ran in the act session S1 (got $($u.checked_session))"
Check ($u.checked_client -eq $Expect) "2. the last check was made by client $Expect (got $($u.checked_client))"
Check (-not $u.pending) "2. nothing pending in update.json"
Check (-not $u.failures -or @($u.failures).Count -eq 0) "2. no update failure recorded"
if ($env:WIN_JUMP_ENGINE_FROM) { Check ($state.engine -and $state.engine -ne $env:WIN_JUMP_ENGINE_FROM) "2. the engine moved off $env:WIN_JUMP_ENGINE_FROM (now $($state.engine))" }

# 3. Claude Code's copy
Check ($state.plugin_claude -eq $Expect) "3. installed_plugins.json names theodore@theodore $Expect (got $($state.plugin_claude))"
Check ($state.plugin_home -eq $Expect) "3. Theodore's own plugin copy is $Expect (got $($state.plugin_home))"
$cache = Join-Path $env:CLAUDE_CONFIG_DIR "plugins\cache\theodore\theodore\$Expect"
$zip = Join-Path $env:RUNNER_TEMP "theodore-$Expect.zip"
try {
    Invoke-WebRequest -UseBasicParsing -TimeoutSec 120 -OutFile $zip "$($o.dl)/plugin/theodore-$Expect.zip"
    $ref = Join-Path $env:RUNNER_TEMP "ref-$Expect"; Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $ref
    Expand-Archive -Path $zip -DestinationPath $ref
    $hash = { param($root) Get-ChildItem -Recurse -File $root | ForEach-Object { "$($_.FullName.Substring($root.Length)) $((Get-FileHash -Algorithm SHA256 $_.FullName).Hash)" } | Sort-Object }
    $diff = Compare-Object @(& $hash $ref) @(& $hash $cache)
    Check (-not $diff) "3. Claude Code's cache folder $Expect holds exactly the candidate archive's files ($(@($diff).Count) differences)"
} catch { Check $false "3. the candidate archive could not be read from $($o.dl): $($_.Exception.Message)" }
$tree = Get-ProcessTree
$calls = @(Get-Content $env:THEODORE_STANDIN_LOG -ErrorAction SilentlyContinue | ForEach-Object { $_ | ConvertFrom-Json } | Where-Object { [long]$_.t -ge $since })
function Test-FromNew($procId, [long]$t) {
    $at = ([datetimeoffset]::FromUnixTimeMilliseconds($t)).UtcDateTime.AddSeconds(1).ToString('o')
    $lineage = @(Get-Lineage $tree ([long]$procId) $at)
    [bool]@($lineage | Where-Object { "$($_.image) $($_.cmd)" -like "*\client\$Expect\*" }).Count
}
$market = @($calls | Where-Object { ($_.argv -join ' ') -eq 'plugin marketplace update theodore' })
$update = @($calls | Where-Object { ($_.argv -join ' ') -eq 'plugin update theodore@theodore' })
Check ($market.Count -ge 1 -and $update.Count -ge 1 -and [long]$market[0].t -le [long]$update[0].t) "3. plugin marketplace update theodore, then plugin update theodore@theodore ($($market.Count), $($update.Count) calls)"
Check (@($market + $update | Where-Object { -not (Test-FromNew $_.pid ([long]$_.t)) }).Count -eq 0) "3. both from processes of client $Expect"
$retry = $u.plugin_update.retry
Check (-not $retry -or -not $retry.'claude-code') "3. no retry left for claude-code in update.json"

# 4. windows
$windows = @(Get-Attributed -Since $since)
$newCode = @(); $oldCode = @(); $other = @()
foreach ($w in $windows) {
    $text = ($w.lineage | ForEach-Object { "$($_.image) $($_.cmd)" }) -join ' | '
    $where = "$($w.window.class) pid $($w.window.pid): $(($w.lineage | ForEach-Object { Split-Path -Leaf $_.image }) -join ' < ')"
    if ($text -like "*\client\$Expect\*" -or $text -like "*\cache\theodore\theodore\$Expect\*" -or ($state.engine -and $text -like "*\engines\$($state.engine)\*")) { $newCode += $where }
    elseif ($text -like "*$h*") { $oldCode += $where }
    else { $other += $where }
}
$newCode | ForEach-Object { Write-Host "  new-code window: $_" }
$oldCode | ForEach-Object { Write-Host "  from-code window (reported, not failed): $_" }
$other | ForEach-Object { Write-Host "  other window: $_" }
Check ($newCode.Count -eq 0) "4. no console window from the new code during act ($($newCode.Count))"
Check ($other.Count -eq 0) "4. no console window that could not be attributed to Theodore's code during act ($($other.Count))"
$visible = @($calls | Where-Object { $_.console_visible })
Check ($visible.Count -eq 0) "4. every stand-in call during act ran without a visible console ($($visible.Count) did not)"
$control = Read-JsonFile (Join-Path $script:Out 'control-result.json')
Check ($control.attributed -eq 1) "4. the positive control counted exactly 1 window (got $($control.attributed))"

# 5. clean end
$null = Invoke-Theodore 120 doctor --json
Check ($LASTEXITCODE -eq 0) "5. doctor exits OK (got $LASTEXITCODE)"
End-Phase 'assert'

Save-Artifact
if ($problems.Count) { Fail "$($problems.Count) assertion(s) failed: $($problems -join '; ')" }
Set-Content -Path (Join-Path $script:Out 'verdict.txt') -Value "PASS $Expect"
Write-Host "win-jump: PASS ($Expect)"
