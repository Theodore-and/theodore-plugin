<#
No-model check that a Claude Code version accepts the plugin's server entry with "alwaysLoad": true (.mcp.json, 8 Dec
2026). The key is documented (code.claude.com/docs/en/mcp, "Exempt a server from deferral": "The alwaysLoad field is
available on all server types"; "alwaysLoad": false needs v2.1.287 or later; no version is given for true). A version
from before the key must ignore it, never refuse the entry. Measured here on 2.1.292 (macOS, 8 Dec): an entry with
alwaysLoad and an unknown key connects ("Connected"), and `claude plugin validate` passes.

For each Claude Code command given, with a config folder of its own (CLAUDE_CONFIG_DIR, nothing of the user's read)
and one fresh Theodore folder shared by all (THEODORE_HOME; the first connection starts Theodore's set-up there once):
  1. `<claude> --version`
  2. `<claude> --plugin-dir <plugin> mcp list`: the plugin's own server, as a plugin; pass: "plugin:theodore:theodore"
     on a line with "Connected"
  3. `<claude> mcp list` in a project whose .mcp.json holds the same entry (alwaysLoad true, the plugin's command by
     its full path): pass: "theodore" on a line with "Connected"; this one also covers a version without --plugin-dir
  4. `<claude> plugin validate <plugin>` where the version has it (logged, not judged)
A version passes when 2 or 3 passes and nothing it printed names alwaysLoad as a problem. Last line: RESULT: PASS|FAIL.

Usage (on a rig; older versions run through npx, which downloads them: never on the release Mac):
  powershell -NoProfile -ExecutionPolicy Bypass -File alwaysload-check.ps1 -PluginRoot <plugin folder>
      -Claude 'claude', 'npx -y @anthropic-ai/claude-code@2.1.98', 'npx -y @anthropic-ai/claude-code@2.1.273'
#>
param(
    [Parameter(Mandatory = $true)][string]$PluginRoot,
    [Parameter(Mandatory = $true)][string[]]$Claude,
    [string]$Log = (Join-Path $env:TEMP ("theodore-alwaysload-check-" + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.log'))
)
$ErrorActionPreference = 'Continue'
$utf8 = New-Object System.Text.UTF8Encoding($false)
$PluginRoot = (Resolve-Path -LiteralPath $PluginRoot).Path
$work = Join-Path $env:TEMP ("theodore-alwaysload-" + [Guid]::NewGuid().ToString('N').Substring(0, 8))
$theodoreHome = Join-Path $work 'theodore home'
$null = New-Item -ItemType Directory -Force -Path $theodoreHome
$failed = @()
function Say([string]$text) { Write-Host $text; [IO.File]::AppendAllText($Log, $text + "`r`n", $utf8) }
function Run([string]$command, [string]$folder, [string]$config) {
    $env:CLAUDE_CONFIG_DIR = $config
    $env:THEODORE_HOME = $theodoreHome
    Push-Location -LiteralPath $folder
    try { $out = (& cmd.exe /d /c ($command + ' 2>&1')) -join "`n" } finally { Pop-Location }
    return [string]$out
}
Say "alwaysLoad check: plugin $PluginRoot; log $Log"
$entry = @{ mcpServers = @{ theodore = @{ command = (Join-Path $PluginRoot 'scripts\theodore'); args = @('mcp', '--plugin-root', $PluginRoot); alwaysLoad = $true } } }
$i = 0
foreach ($cc in $Claude) {
    $i++
    $config = Join-Path $work "config-$i"
    $project = Join-Path $work "project-$i"
    $null = New-Item -ItemType Directory -Force -Path $config, $project
    [IO.File]::WriteAllText((Join-Path $config 'settings.json'), '{"enableAllProjectMcpServers": true}', $utf8)
    Say "=== $cc"
    Say ("version: " + (Run "$cc --version" $project $config).Trim())
    $asPlugin = Run "$cc --plugin-dir `"$PluginRoot`" mcp list" $project $config
    Say "--plugin-dir mcp list:`n$asPlugin"
    $pluginOk = $asPlugin -match '(?m)^plugin:theodore:theodore:.*Connected'
    [IO.File]::WriteAllText((Join-Path $project '.mcp.json'), ($entry | ConvertTo-Json -Depth 6), $utf8)
    $asProject = Run "$cc mcp list" $project $config
    Say "project .mcp.json mcp list:`n$asProject"
    $projectOk = $asProject -match '(?m)^theodore:.*Connected'
    $validate = Run "$cc plugin validate `"$PluginRoot`"" $project $config
    Say "plugin validate:`n$validate"
    $named = ($asPlugin + $asProject + $validate) -match '(?i)alwaysLoad'
    $ok = ($pluginOk -or $projectOk) -and -not $named
    Say ("{0} {1}: as a plugin {2}, in .mcp.json {3}, alwaysLoad named in a message {4}" -f $(if ($ok) { 'PASS' } else { 'FAIL' }), $cc, $pluginOk, $projectOk, $named)
    if (-not $ok) { $failed += $cc }
}
if ($failed.Count -eq 0) { Say 'RESULT: PASS'; exit 0 }
Say ("RESULT: FAIL (" + ($failed -join '; ') + ")")
exit 1
