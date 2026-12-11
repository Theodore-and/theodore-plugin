# win-jump arrange (design B.2): the detector proven, then a computer standing at the `from` version, before staging
# serves the candidate.
#
#   arrange.ps1 -From <version|production> -Env staging [-ConsoleHost conhost|terminal|default]
#
#   1. tools, process auditing, watcher, positive control (Invoke-PositiveControl: exactly one window from the plain
#      child, none from its CREATE_NO_WINDOW twin, else the job fails "detector blind");
#   2. `from`: production means the version production serves now (public marketplace.json);
#   3. its install.cmd stamped for the environment: install/<v>/install.cmd from the download host when published there
#      (backend PR #533 keeps one per version), else built here from that version's commit (plugin-v<v> tag, or
#      from-versions.json for versions before the pipeline) with tools/sync_launchers.py --env;
#   4. a one-time code for the smoke account (SMOKE_CODE_TOKEN, POST /api/release/smoke-code, backend PR #531);
#   5. the stand-in claude.exe at %USERPROFILE%\.local\bin, which installs the `from` plugin when the installer
#      registers Theodore with Claude Code;
#   6. install.cmd --code through host.exe (no console, as an assistant runs it), session S0;
#   7. optional engine start state (WIN_JUMP_ENGINE_FROM: update --pin, then --unpin; open question 13);
#   8. the start state: client and Theodore's plugin copy at `from`, Claude Code's copy at `from` (state-before.json).
# Prints versions and paths only (public logs): never the code, a token or guidance text.
param([Parameter(Mandatory)][string]$From, [string]$Env = 'staging', [ValidateSet('conhost', 'terminal', 'default')][string]$ConsoleHost = 'conhost',
      [string]$Python = (Get-Command python).Source)
. "$PSScriptRoot\lib.ps1"
. "$PSScriptRoot\state.ps1"

Write-Phase 'arrange 1: detector'
Build-Tools
Enable-ProcessAudit
Show-Session
Set-ConsoleHost $ConsoleHost
Start-Watcher
$seen = Invoke-PositiveControl -Python $Python
if ($seen -ne 1) { Fail "detector blind: $seen console window(s) attributed to the positive control, 1 expected" }
End-Phase 'arrange-detector'

Write-Phase 'arrange 2: from version'
$o = Get-Origins $Env
if ($From -eq 'production') {
    $From = (Invoke-RestMethod -TimeoutSec 30 'https://theodoreand.ai/marketplace.json').plugins[0].version
    Write-Host "production serves plugin $From"
}
Set-Content -Path (Join-Path $script:Out 'from.txt') -Value $From
$installer = Join-Path $script:Out "install-$From.cmd"
try {
    Invoke-WebRequest -UseBasicParsing -TimeoutSec 60 -OutFile $installer "$($o.dl)/install/$From/install.cmd"
    Write-Host "install.cmd of $From from $($o.dl)/install/$From/"
} catch {
    $map = Get-Content -Raw "$PSScriptRoot\from-versions.json" | ConvertFrom-Json
    $commit = (& git rev-parse -q --verify "refs/tags/plugin-v$From^{commit}" 2>$null)
    if (-not $commit) { $commit = $map.$From }
    if (-not $commit) { Fail "no commit known for plugin $From (no plugin-v$From tag, not in from-versions.json)" }
    $wt = Join-Path $env:RUNNER_TEMP "from-$From"
    & git worktree add --detach $wt $commit 2>&1 | Out-Null
    if ($LASTEXITCODE) { Fail "cannot check out $commit for plugin $From" }
    & $Python "$wt\tools\sync_launchers.py" --env $Env --keys "$PSScriptRoot\..\..\release\keys\$Env.json" | Out-Null
    if ($LASTEXITCODE) { Fail "sync_launchers --env $Env failed at $commit" }
    Copy-Item "$wt\install\install.cmd" $installer
    Write-Host "install.cmd of $From built from $($commit.Substring(0, 12)) for $Env"
}
End-Phase 'arrange-from'

Write-Phase 'arrange 3: install the from version'
$code = New-SmokeCode $o
$env:THEODORE_STANDIN_FROM = $From
$env:THEODORE_STANDIN_DL = $o.dl
$env:CLAUDE_CODE_SESSION_ID = 'S0'
$null = New-Item -ItemType Directory -Force -Path $env:CLAUDE_CONFIG_DIR, "$env:USERPROFILE\.local\bin"
Copy-Item -Force "$script:Tools\claude.exe" "$env:USERPROFILE\.local\bin\claude.exe"
$log = Join-Path $env:RUNNER_TEMP 'install-from.log'          # the installer's words stay off the public log
& "$script:Tools\host.exe" 900 $installer --code $code *> $log
$rc = $LASTEXITCODE
Remove-Variable code
Write-Host "install.cmd exit $rc"
if ($rc -ne 0) { Get-Content $log | Select-String -Pattern '^(OK|RETRY|FAILED|ERROR|[A-Z_]+):' | Select-Object -Last 5 | Write-Host; Fail "the $From installer failed ($rc)" }
Remove-Item Env:\THEODORE_STANDIN_FROM
End-Phase 'arrange-install'

Write-Phase 'arrange 4: start state'
if ($env:WIN_JUMP_ENGINE_FROM) {
    Invoke-Theodore 120 update --pin $env:WIN_JUMP_ENGINE_FROM | Out-Null
    Invoke-Theodore 60 update --unpin | Out-Null
}
$state = Get-JumpState
$state | ConvertTo-Json -Depth 6 | Set-Content (Join-Path $script:Out 'state-before.json')
Write-Host "start: client $($state.client), Theodore's plugin $($state.plugin_home), Claude Code's plugin $($state.plugin_claude), engine $($state.engine)"
if ($state.client -ne $From) { Fail "start state: client $($state.client), expected $From" }
if ($state.plugin_claude -ne $From) { Fail "start state: Claude Code's plugin $($state.plugin_claude), expected $From" }
End-Phase 'arrange-state'
