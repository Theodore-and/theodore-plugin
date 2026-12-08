<#
Proof A of the first-start fix (8 Dec 2026): no model, no sign-in, VM time only. It starts Theodore's MCP server as the
host does, on a fresh Theodore folder, and times what a host sees in the first session:

  A1  initialize answered (pass: under 2,000 ms; on 0.5.31 and before it is 34 to 49 s, so -InitTimeout bounds the wait)
  A2  tools/list answered at once (its tool names and a sha256 of its result are logged)
  A3  a tool called before the runtime is there: within 30 s, a set-up status that is not an error (or the client's
      own answer, when the runtime came during the wait)
  A4  once the runtime's first part is there, the same tool: the client's own answer (not a set-up status)
  A5  ping after the hand-over: the client reads on from the same input
  A6  the input closed: the server ends
  A7  a second, warm session: its tools/list result equals A2's, byte for byte, and its initialize equals A1's
      but for the instructions (after the first start wrote the CLAUDE.md line, Claude Code reads it from there)

Every line goes to the log (and the console); the last line is "RESULT: PASS" or "RESULT: FAIL (<checks>)". Exit 0 on
PASS. The home's logs\first-start.log and the end of client.log are copied into the log.

Usage (Windows PowerShell 5.1, on the rig, from any folder):
  powershell -NoProfile -ExecutionPolicy Bypass -File first-start-probe.ps1 -PluginRoot <plugin folder>
      [-Variant code|codex|chat|all] [-Runs 5] [-Log <file>] [-HomeBase <folder>] [-ReadyTimeout 900]
      [-InitTimeout 120] [-PowerShellStarts 10]

  -PluginRoot      the plugin's folder: the one holding scripts\theodore and .mcp.json, e.g. after
                   `claude plugin install theodore@theodore`: %USERPROFILE%\.claude\plugins\cache\theodore\theodore\<version>
  -Variant         code: as Claude Code and the Code tab start it (scripts\theodore mcp --plugin-root <root>, which Windows
                   resolves to theodore.cmd; CLAUDE_CODE_ENTRYPOINT set; client "claude-code");
                   codex: theodore.cmd mcp --for codex (client "codex-mcp-client");
                   chat: the Claude app's chats and Cowork (no CLAUDE_CODE_ENTRYPOINT; client "claude-ai"); all: the three.
  -Runs            fresh-home runs per variant (each downloads Theodore's runtime again: about 100 to 130 MB).
  -HomeBase        where each run's fresh Theodore folder is made (THEODORE_HOME=<HomeBase>\run-<variant>-<n>);
                   default a new folder in %TEMP%. The real %USERPROFILE%\.theodore is never touched.
  -PowerShellStarts  first, time this many cold starts of `powershell -NoProfile` (the plan's p95 question).
The baseline (0.5.31) is the same command against that plugin's folder: A1 then shows its real time, up to -InitTimeout.
#>
param(
    [Parameter(Mandatory = $true)][string]$PluginRoot,
    [ValidateSet('code', 'codex', 'chat', 'all')][string]$Variant = 'all',
    [int]$Runs = 1,
    [string]$Log = '',
    [string]$HomeBase = '',
    [int]$ReadyTimeout = 900,
    [int]$InitTimeout = 120,
    [int]$PowerShellStarts = 0
)
$ErrorActionPreference = 'Stop'
$utf8 = New-Object System.Text.UTF8Encoding($false)
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
if (-not $Log) { $Log = Join-Path $env:TEMP "theodore-first-start-probe-$stamp.log" }
if (-not $HomeBase) { $HomeBase = Join-Path $env:TEMP "theodore-first-start-probe-$stamp" }
$null = New-Item -ItemType Directory -Force -Path $HomeBase
$PluginRoot = (Resolve-Path -LiteralPath $PluginRoot).Path
$launcher = Join-Path $PluginRoot 'scripts\theodore.cmd'
if (-not (Test-Path -LiteralPath $launcher)) { throw "no scripts\theodore.cmd in $PluginRoot" }
$failed = New-Object System.Collections.Generic.List[string]

function Say([string]$text) {
    $line = (Get-Date).ToString('HH:mm:ss.fff') + ' ' + $text
    Write-Host $line
    [IO.File]::AppendAllText($Log, $line + "`r`n", $utf8)
}
function Check([string]$name, [bool]$ok, [string]$detail) {
    Say ("{0} {1}: {2}" -f $(if ($ok) { 'PASS' } else { 'FAIL' }), $name, $detail)
    if (-not $ok) { $failed.Add($name) }
}
function Get-Sha([string]$text) {
    $sha = [Security.Cryptography.SHA256]::Create()
    try { return ([BitConverter]::ToString($sha.ComputeHash($utf8.GetBytes($text))) -replace '-', '').Substring(0, 16).ToLowerInvariant() }
    finally { $sha.Dispose() }
}

Say "first-start probe: plugin $PluginRoot, variant $Variant, runs $Runs, log $Log"
try { Say ("plugin version: " + ((Get-Content -Raw -LiteralPath (Join-Path $PluginRoot '.claude-plugin\plugin.json') | ConvertFrom-Json).version)) } catch { }
Say ("Windows " + [Environment]::OSVersion.Version + ", PowerShell " + $PSVersionTable.PSVersion + ", language mode " + $ExecutionContext.SessionState.LanguageMode)

if ($PowerShellStarts -gt 0) {
    $times = @()
    $ps = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    for ($i = 0; $i -lt $PowerShellStarts; $i++) {
        $watch = [Diagnostics.Stopwatch]::StartNew()
        & $ps -NoLogo -NoProfile -NonInteractive -InputFormat None -Command 'exit 0' | Out-Null
        $times += $watch.ElapsedMilliseconds
    }
    $sorted = $times | Sort-Object
    $p95 = $sorted[[Math]::Min($sorted.Count - 1, [Math]::Ceiling(0.95 * $sorted.Count) - 1)]
    Say ("powershell -NoProfile starts (ms): " + ($times -join ', ') + "; first $($times[0]), p95 $p95")
}

# One server process, as the host starts it: its input and output are pipes, no console window, the host's variables.
function Start-Server([string]$kind, [string]$home_) {
    $info = New-Object System.Diagnostics.ProcessStartInfo
    $info.FileName = Join-Path $env:SystemRoot 'System32\cmd.exe'
    # The plugin's command as .mcp.json names it, without its extension: cmd finds theodore.exe, else theodore.cmd, by
    # PATHEXT, as the host does. Codex's entry (mcp.json) is the same command with --for codex.
    $target = Join-Path $PluginRoot 'scripts\theodore'
    $args_ = if ($kind -eq 'codex') { 'mcp --for codex' } else { 'mcp --plugin-root "' + $PluginRoot + '"' }
    $info.Arguments = '/d /s /c ""' + $target + '" ' + $args_ + '"'
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardInput = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $info.StandardOutputEncoding = $utf8
    $info.WorkingDirectory = $home_
    $env:THEODORE_HOME = $home_
    $env:CLAUDE_PLUGIN_ROOT = $PluginRoot
    if ($kind -eq 'code') { $env:CLAUDE_CODE_ENTRYPOINT = 'cli' } else { Remove-Item Env:CLAUDE_CODE_ENTRYPOINT -ErrorAction SilentlyContinue }
    $server = @{ Process = [Diagnostics.Process]::Start($info); Watch = [Diagnostics.Stopwatch]::StartNew(); Task = $null; Held = @{} }
    $server.Err = $server.Process.StandardError.ReadToEndAsync()
    return $server
}
function Send($server, [string]$json) {
    $bytes = $utf8.GetBytes($json + "`n")
    $server.Process.StandardInput.BaseStream.Write($bytes, 0, $bytes.Length)
    $server.Process.StandardInput.BaseStream.Flush()
}
# The answer to id (its raw line and the ms since the server started), or $null after timeoutMs.
function Read-Answer($server, $id, [int]$timeoutMs) {
    $deadline = $server.Watch.ElapsedMilliseconds + $timeoutMs
    while (-not $server.Held.ContainsKey([string]$id)) {
        if ($null -eq $server.Task) { $server.Task = $server.Process.StandardOutput.ReadLineAsync() }
        $left = $deadline - $server.Watch.ElapsedMilliseconds
        if ($left -le 0 -or -not $server.Task.Wait([int]$left)) { return $null }
        $line = $server.Task.Result
        $server.Task = $null
        if ($null -eq $line) { return $null }
        $at = $server.Watch.ElapsedMilliseconds
        try { $message = $line | ConvertFrom-Json } catch { Say "  (not JSON on standard output: $($line.Substring(0, [Math]::Min(200, $line.Length))))"; continue }
        if ($null -ne $message.PSObject.Properties['id']) { $server.Held[[string]$message.id] = @{ Line = $line; Ms = $at; Message = $message } }
        else { Say "  notification: $($line.Substring(0, [Math]::Min(200, $line.Length)))" }
    }
    $answer = $server.Held[[string]$id]
    $server.Held.Remove([string]$id)
    return $answer
}
function Result-Text($answer) { # the result as the server wrote it: what follows "result": in its line
    $at = $answer.Line.IndexOf('"result":')
    if ($at -lt 0) { return $answer.Line }
    return $answer.Line.Substring($at + 9, $answer.Line.Length - $at - 10)
}
function Test-Ready([string]$home_) {
    try {
        $rt = (Get-Content -Raw -LiteralPath (Join-Path $home_ 'runtime\current.txt')).Trim()
        $cv = (Get-Content -Raw -LiteralPath (Join-Path $home_ 'client\current.txt')).Trim()
        return (Test-Path -LiteralPath (Join-Path $home_ "runtime\$rt\python\python.exe")) -and (Test-Path -LiteralPath (Join-Path $home_ "client\$cv\__main__.py"))
    } catch { return $false }
}
function Stop-Server($server) {
    try { $server.Process.StandardInput.Close() } catch { }
    $ended = $server.Process.WaitForExit(30000)
    if (-not $ended) { try { $server.Process.Kill() } catch { } }
    $err = ''
    try { if ($server.Err.Wait(5000)) { $err = $server.Err.Result } } catch { }
    return @{ Ended = $ended; Code = $(if ($ended) { $server.Process.ExitCode } else { -1 }); Err = $err }
}

$clients = @{ code = 'claude-code'; codex = 'codex-mcp-client'; chat = 'claude-ai' }
$kinds = if ($Variant -eq 'all') { @('code', 'codex', 'chat') } else { @($Variant) }
foreach ($kind in $kinds) {
    for ($run = 1; $run -le $Runs; $run++) {
        $name = "$kind run $run"
        $home_ = Join-Path $HomeBase "run-$kind-$run"
        $null = New-Item -ItemType Directory -Force -Path $home_
        Say "=== $name (THEODORE_HOME $home_)"
        $call = if ($kind -eq 'code') { '{"name":"theodore","arguments":{"args":["version"]}}' } else { '{"name":"theodore","arguments":{"action":"check"}}' }
        $server = Start-Server $kind $home_
        Send $server ('{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"' + $clients[$kind] + '","version":"probe"}}}')
        $init = Read-Answer $server 1 ($InitTimeout * 1000)
        if ($null -eq $init) { Check "$name A1 initialize" $false "no answer in $InitTimeout s"; $end = Stop-Server $server; Say "  stderr: $($end.Err)"; continue }
        $instructions = ''
        if ($null -ne $init.Message.result.PSObject.Properties['instructions']) { $instructions = [string]$init.Message.result.instructions }
        Check "$name A1 initialize" ($init.Ms -lt 2000) ("{0} ms; instructions {1} chars: {2}" -f $init.Ms, $instructions.Length, $instructions.Substring(0, [Math]::Min(80, $instructions.Length)))
        Send $server '{"jsonrpc":"2.0","method":"notifications/initialized"}'
        $sent = $server.Watch.ElapsedMilliseconds
        Send $server '{"jsonrpc":"2.0","id":2,"method":"tools/list"}'
        $list = Read-Answer $server 2 30000
        $listText = if ($list) { Result-Text $list } else { '' }
        Check "$name A2 tools/list" ($null -ne $list) $(if ($list) { "{0} ms after it was sent; tools {1}; sha256 {2}" -f ($list.Ms - $sent), (($list.Message.result.tools | ForEach-Object { $_.name }) -join ','), (Get-Sha $listText) } else { 'no answer in 30 s' })
        if (-not (Test-Ready $home_)) {
            $sent = $server.Watch.ElapsedMilliseconds
            Send $server ('{"jsonrpc":"2.0","id":3,"method":"tools/call","params":' + $call + '}')
            $early = Read-Answer $server 3 60000
            if ($early) {
                # The responder's answer (a set-up status) is never an error; once the runtime came during the wait the answer
                # is the client's own (signed out: its sign-in status), taken as it is.
                $isError = ($null -ne $early.Message.result.PSObject.Properties['isError']) -and $early.Message.result.isError
                $text = [string]$early.Message.result.content[0].text
                $status = $text.StartsWith('THEODORE SETUP_')
                $by = if ($status) { "the set-up's status" } else { "the client's own answer" }
                Check "$name A3 call before ready" ((-not ($status -and $isError)) -and ($early.Ms - $sent) -le 30000) ("{0} ms, {1}; isError {2}; {3}" -f ($early.Ms - $sent), $by, $isError, ($text -split "`n")[0])
            } else { Check "$name A3 call before ready" $false 'no answer in 60 s' }
        } else { Say "  A3 skipped: the runtime was there before the first call" }
        $deadline = [DateTime]::Now.AddSeconds($ReadyTimeout)
        while (-not (Test-Ready $home_) -and [DateTime]::Now -lt $deadline) { Start-Sleep -Milliseconds 500 }
        Say ("  runtime's first part there after {0} ms" -f $server.Watch.ElapsedMilliseconds)
        $sent = $server.Watch.ElapsedMilliseconds
        Send $server ('{"jsonrpc":"2.0","id":4,"method":"tools/call","params":' + $call + '}')
        $late = Read-Answer $server 4 120000
        if ($late) {
            $text = [string]$late.Message.result.content[0].text
            Check "$name A4 call after ready" (-not $text.StartsWith('THEODORE SETUP_')) ("{0} ms; {1}" -f ($late.Ms - $sent), ($text -split "`n")[0])
        } else { Check "$name A4 call after ready" $false 'no answer in 120 s' }
        Send $server '{"jsonrpc":"2.0","id":5,"method":"ping"}'
        Check "$name A5 ping after the hand-over" ($null -ne (Read-Answer $server 5 30000)) ''
        $end = Stop-Server $server
        Check "$name A6 ends with its input" $end.Ended ("exit {0}" -f $end.Code)
        if ($end.Err) { Say ("  stderr: " + $end.Err.Substring(0, [Math]::Min(1500, $end.Err.Length))) }
        # A7: the next session, warm
        $warm = Start-Server $kind $home_
        Send $warm ('{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"' + $clients[$kind] + '","version":"probe"}}}')
        $winit = Read-Answer $warm 1 60000
        Send $warm '{"jsonrpc":"2.0","method":"notifications/initialized"}'
        Send $warm '{"jsonrpc":"2.0","id":2,"method":"tools/list"}'
        $wlist = Read-Answer $warm 2 30000
        $null = Stop-Server $warm
        if ($winit -and $wlist -and $list) {
            $wtext = Result-Text $wlist
            Check "$name A7 warm tools/list equals the first" ($wtext -ceq $listText) ("warm sha256 {0}, first {1}" -f (Get-Sha $wtext), (Get-Sha $listText))
            $a = $init.Message.result; $b = $winit.Message.result
            $same = ($a.protocolVersion -eq $b.protocolVersion) -and ($a.serverInfo.version -eq $b.serverInfo.version) -and (($a.capabilities | ConvertTo-Json -Compress) -eq ($b.capabilities | ConvertTo-Json -Compress))
            Check "$name A7 warm initialize equals the first but for instructions" $same ("warm initialize in {0} ms; version {1}" -f $winit.Ms, $b.serverInfo.version)
        } else { Check "$name A7 warm session" $false 'no answer' }
        foreach ($file in 'first-start.log', 'client.log') {
            $path = Join-Path $home_ "logs\$file"
            if (Test-Path -LiteralPath $path) {
                $lines = @(Get-Content -LiteralPath $path -Encoding UTF8)
                Say "  --- $file (last 40 lines)"
                foreach ($l in ($lines | Select-Object -Last 40)) { Say "  | $l" }
            }
        }
    }
}
if ($failed.Count -eq 0) { Say 'RESULT: PASS'; exit 0 }
Say ("RESULT: FAIL (" + ($failed -join '; ') + ")")
exit 1
