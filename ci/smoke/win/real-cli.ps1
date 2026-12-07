# One call of Claude Code's real CLI (design B, open question 7): the stand-in does the attribution, and this step
# checks that the real `claude` accepts the candidate plugin as Theodore's own copy holds it. Signed out is enough
# for plugin commands (proven on hosted Windows 7 Dec 2026, win-jump-control.yml). A separate CLAUDE_CONFIG_DIR, so
# the stand-in's files are not touched; through host.exe, so its children start as an assistant's would.
#
#   real-cli.ps1 -Expect <version>
param([Parameter(Mandatory)][string]$Expect)
. "$PSScriptRoot\lib.ps1"
. "$PSScriptRoot\state.ps1"
$t = Get-Date
$plugin = Join-Path $env:THEODORE_HOME 'plugin'
& npm install -g --no-fund --no-audit @anthropic-ai/claude-code 2>&1 | Select-Object -Last 1 | Write-Host
$claude = (Get-Command claude.cmd -ErrorAction SilentlyContinue).Source
if (-not $claude) { Fail 'no claude.cmd after npm install -g @anthropic-ai/claude-code' }
$env:CLAUDE_CONFIG_DIR = Join-Path $script:Out 'claude-real'
$null = New-Item -ItemType Directory -Force $env:CLAUDE_CONFIG_DIR
Write-Host "claude $((& "$script:Tools\host.exe" 60 $claude --version) -join ' ')"
foreach ($argv in @(@('plugin', 'marketplace', 'add', $plugin), @('plugin', 'install', 'theodore@theodore'))) {
    $null = & "$script:Tools\host.exe" 120 $claude @argv
    if ($LASTEXITCODE) { Fail "real claude $($argv[0..2] -join ' '): exit $LASTEXITCODE" }
}
$rows = (& "$script:Tools\host.exe" 60 $claude plugin list --json | Out-String) | ConvertFrom-Json
$ours = @($rows | Where-Object { $_.id -eq 'theodore@theodore' })
if (-not $ours -or $ours[0].version -ne $Expect) { Fail "the real claude lists theodore@theodore $($ours[0].version), expected $Expect" }
Add-Content -Path (Join-Path $script:Out 'timings.txt') -Value "real-cli`t$([int]((Get-Date) - $t).TotalSeconds)"
Write-Host "real claude: theodore@theodore $Expect installed from Theodore's own copy"
