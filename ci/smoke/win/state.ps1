# win-jump's view of one installation (dot-sourced after lib.ps1): the environment every Theodore call runs with, the
# calls themselves (always through host.exe: no console, piped stdio, as under an assistant), and the state read from
# the installation's own files.

function Get-Origins([string]$Env) {
    switch ($Env) {
        'production' { @{ public = 'https://theodoreand.ai'; api = 'https://api.theodoreand.ai'; dl = 'https://dl.theodoreand.ai' } }
        'staging' { @{ public = 'https://staging.theodoreand.ai'; api = 'https://staging-api.theodoreand.ai'; dl = 'https://staging-dl.theodoreand.ai' } }
        default { Fail "unknown environment $Env" }
    }
}

# The installation under test, the same in every step of the job (a step's environment does not reach the next).
$env:THEODORE_HOME = Join-Path $script:Out 'home'
$env:CLAUDE_CONFIG_DIR = Join-Path $script:Out 'claude'
$env:THEODORE_STANDIN_LOG = Join-Path $script:Out 'standin-claude.jsonl'

# A one-time activation code for the environment's smoke account (backend PR #531). Never printed; masked in the log.
function New-SmokeCode($o) {
    if (-not $env:SMOKE_CODE_TOKEN) { Fail 'no SMOKE_CODE_TOKEN in this job (environment staging-smoke)' }
    $answer = Invoke-RestMethod -Method Post -TimeoutSec 30 -Uri "$($o.public)/api/release/smoke-code" -ContentType 'application/json' `
        -Headers @{ Authorization = "Bearer $env:SMOKE_CODE_TOKEN" } -Body '{"role":"smoke"}'
    $code = [string]$answer.code
    if (-not $code) { Fail 'the smoke-code route answered no code' }
    Write-Host "::add-mask::$code"
    $code
}

# theodore.cmd <args> in session $env:CLAUDE_CODE_SESSION_ID, through host.exe; returns its stdout, sets $LASTEXITCODE.
function Invoke-Theodore([int]$TimeoutSec, [Parameter(ValueFromRemainingArguments)][string[]]$Arguments) {
    $launcher = Join-Path $env:THEODORE_HOME 'bin\theodore.cmd'
    if (-not (Test-Path $launcher)) { Fail "no launcher at $launcher" }
    & "$script:Tools\host.exe" $TimeoutSec $launcher @Arguments 2>$null
}

function Read-JsonFile([string]$Path) { if (Test-Path $Path) { Get-Content -Raw $Path | ConvertFrom-Json } else { $null } }

function Get-JumpState {
    $h = $env:THEODORE_HOME
    $status = $null
    $raw = Invoke-Theodore 120 status --json
    try { $status = ($raw | Out-String) | ConvertFrom-Json } catch { }
    $installed = Read-JsonFile (Join-Path $env:CLAUDE_CONFIG_DIR 'plugins\installed_plugins.json')
    $claudeRows = if ($installed -and $installed.plugins) { $installed.plugins.'theodore@theodore' } else { $null }
    $update = Read-JsonFile (Join-Path $h 'state\update.json')
    [ordered]@{
        client = $(if (Test-Path "$h\client\current.txt") { (Get-Content "$h\client\current.txt" -Raw).Trim() } else { $null })
        client_status = $status.client_version
        plugin_home = (Read-JsonFile "$h\plugin\plugins\theodore\.claude-plugin\plugin.json").version
        plugin_status = $status.plugin_version
        plugin_claude = $(if ($claudeRows) { @($claudeRows)[0].version } else { $null })
        engine = $status.engine
        engine_previous = $status.engine_previous
        engine_pinned = $status.engine_pinned
        signed_in = $status.signed_in
        update = $(if ($update) { [ordered]@{ checked_session = $update.checked_session; checked_client = $update.checked_client
            pending = $update.pending; failures = $update.failures; plugin_update = $update.plugin_update } } else { $null })
    }
}
