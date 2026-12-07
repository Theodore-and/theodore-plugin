# win-jump's shared functions (design B): build the tools, process-creation auditing, the window watcher, the positive
# control, the process tree from Security event 4688, and the attribution of each console window to the process that
# made it. Dot-sourced by arrange.ps1, act.ps1, assert.ps1 and control.ps1. Every file goes under $env:WIN_JUMP_DIR
# (default $env:RUNNER_TEMP\win-jump), which the job uploads as its artifact. Prints versions, counts and paths only.
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
if (-not $env:WIN_JUMP_DIR) { $env:WIN_JUMP_DIR = Join-Path ($(if ($env:RUNNER_TEMP) { $env:RUNNER_TEMP } else { $env:TEMP })) 'win-jump' }
$script:Out = $env:WIN_JUMP_DIR
$script:Tools = Join-Path $script:Out 'tools'
$null = New-Item -ItemType Directory -Force -Path $script:Out, $script:Tools

function Write-Phase([string]$name) { Write-Host "::group::$name"; $script:PhaseStart = Get-Date }
function End-Phase([string]$name) {
    $s = [int]((Get-Date) - $script:PhaseStart).TotalSeconds
    Write-Host "::endgroup::"; Write-Host "phase $name took $s s"
    Add-Content -Path (Join-Path $script:Out 'timings.txt') -Value "$name`t$s"
}
function Fail([string]$why) { Write-Host "::error::win-jump: $why"; Set-Content -Path (Join-Path $script:Out 'verdict.txt') -Value "FAIL $why"; exit 1 }

# The inbox C# compiler of .NET Framework 4 (every Windows image has it): about 5 s for the three tools.
function Build-Tools {
    $csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
    if (-not (Test-Path $csc)) { Fail "no inbox csc.exe at $csc" }
    $src = $PSScriptRoot
    & $csc /nologo /optimize /target:winexe "/out:$script:Tools\watch.exe" "$src\watch.cs" | Write-Host
    if ($LASTEXITCODE) { Fail 'watch.cs did not compile' }
    & $csc /nologo /optimize /target:exe "/out:$script:Tools\host.exe" "$src\host.cs" | Write-Host
    if ($LASTEXITCODE) { Fail 'host.cs did not compile' }
    & $csc /nologo /optimize /target:exe /r:System.Web.Extensions.dll /r:System.Management.dll /r:System.IO.Compression.dll `
        /r:System.IO.Compression.FileSystem.dll "/out:$script:Tools\claude.exe" "$src\claude.cs" | Write-Host
    if ($LASTEXITCODE) { Fail 'claude.cs did not compile' }
}

# Security event 4688 for every process created from here on, with its command line (the runner is an administrator).
function Enable-ProcessAudit {
    & auditpol.exe /set /subcategory:"{0CCE922B-69AE-11D9-BED3-505054503030}" /success:enable | Out-Null   # Process Creation
    if ($LASTEXITCODE) { Fail 'auditpol could not enable Process Creation auditing' }
    $key = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System\Audit'
    $null = New-Item -Force -Path $key
    Set-ItemProperty -Path $key -Name ProcessCreationIncludeCmdLine_Enabled -Value 1 -Type DWord
    $script:AuditFrom = Get-Date
    Set-Content -Path (Join-Path $script:Out 'audit-from.txt') -Value $script:AuditFrom.ToUniversalTime().ToString('o')
}

function Start-Watcher {
    $ready = Join-Path $script:Out 'watch.ready'
    Remove-Item -Force -ErrorAction SilentlyContinue $ready, "$ready.err"
    $p = Start-Process -PassThru -FilePath "$script:Tools\watch.exe" -ArgumentList @("`"$script:Out\windows.jsonl`"", "`"$ready`"")
    for ($i = 0; $i -lt 100 -and -not (Test-Path $ready); $i++) { Start-Sleep -Milliseconds 100 }
    if (Test-Path "$ready.err") { Fail "watcher: $(Get-Content -Raw "$ready.err")" }
    if (-not (Test-Path $ready)) { Fail 'the watcher did not start within 10 s' }
    Set-Content -Path (Join-Path $script:Out 'watch.pid') -Value $p.Id
    Write-Host "watcher pid $($p.Id): $(Get-Content -Raw $ready)"
}

function Read-Windows {
    $file = Join-Path $script:Out 'windows.jsonl'
    if (-not (Test-Path $file)) { return @() }
    @(Get-Content $file | Where-Object { $_ } | ForEach-Object { $_ | ConvertFrom-Json })
}

# Every process created since auditing began: pid, parent pid, image, command line, time (Security 4688).
function Get-ProcessTree {
    $from = [datetime]::Parse((Get-Content (Join-Path $script:Out 'audit-from.txt')), $null, 'RoundtripKind').ToLocalTime().AddSeconds(-2)
    $events = @(Get-WinEvent -ErrorAction SilentlyContinue -FilterHashtable @{ LogName = 'Security'; Id = 4688; StartTime = $from })
    $rows = foreach ($e in $events) {
        $x = [xml]$e.ToXml(); $d = @{}
        foreach ($n in $x.Event.EventData.Data) { $d[$n.Name] = $n.'#text' }
        # an activation code on a command line (install.cmd --code) never reaches the artifact
        $cmd = [regex]::Replace([string]$d.CommandLine, '(--code[= ]+)\S+', '$1<code>')
        [pscustomobject]@{ pid = [Convert]::ToInt64($d.NewProcessId, 16); ppid = [Convert]::ToInt64($d.ProcessId, 16)
            image = $d.NewProcessName; parent = $d.ParentProcessName; cmd = $cmd; t = $e.TimeCreated.ToUniversalTime().ToString('o') }
    }
    @($rows | Sort-Object t)
}

# The ancestry of a pid at a moment (pids are reused: the newest creation of each pid before that moment), nearest first.
function Get-Lineage($tree, [long]$procId, [string]$at) {
    $chain = @(); $seen = @{}
    while ($procId -and -not $seen[$procId]) {
        $seen[$procId] = $true
        $row = $tree | Where-Object { $_.pid -eq $procId -and (-not $at -or $_.t -le $at) } | Select-Object -Last 1
        if (-not $row) { break }
        $chain += $row; $procId = $row.ppid
    }
    $chain
}

# Each console window a person would see, with its lineage, walked up the 4688 tree from the window's pid:
#   conhost (Windows Server 2022, or Windows 11 with "Windows Console Host"): a ConsoleWindowClass shown; its pid is the
#     console's client once conhost has named it (the show event), else conhost, whose creator in 4688 is the client;
#   Windows Terminal as the default terminal (Windows Server 2025 images, Windows 11's default): a
#     CASCADIA_HOSTING_WINDOW_CLASS shown by WindowsTerminal.exe, then within a second the tab's PseudoConsoleWindow,
#     whose pid is the client. The PseudoConsoleWindow alone (a ConPTY with no Terminal window) is not seen by anyone.
# 4688 rows reach the Security log a moment after the process starts: a window whose pid has no row yet is read again
# for up to 8 s. -Since (unix ms) keeps the windows shown from then on.
function Get-Attributed([long]$Since = 0) {
    $all = @(Read-Windows | Where-Object { $_.event -eq 'show' -and [long]$_.t -ge $Since })
    $terminal = @($all | Where-Object { $_.class -eq 'CASCADIA_HOSTING_WINDOW_CLASS' })
    $seen = @($all | Where-Object {
        $_.class -eq 'ConsoleWindowClass' -or ($_.class -eq 'PseudoConsoleWindow' -and (Test-TerminalBefore $terminal ([long]$_.t)))
    } | Group-Object hwnd | ForEach-Object { $_.Group[0] })
    $tree = Get-ProcessTree
    for ($i = 0; $i -lt 8 -and @($seen | Where-Object { $p = [long]$_.pid; -not ($tree | Where-Object { $_.pid -eq $p }) }).Count; $i++) {
        Start-Sleep -Seconds 1; $tree = Get-ProcessTree
    }
    $tree | ConvertTo-Json -Depth 3 | Set-Content (Join-Path $script:Out 'process-tree.json')
    foreach ($w in $seen) {
        $at = ([datetimeoffset]::FromUnixTimeMilliseconds([long]$w.t)).UtcDateTime.AddSeconds(1).ToString('o')
        [pscustomobject]@{ window = $w; lineage = @(Get-Lineage $tree ([long]$w.pid) $at) }
    }
}

function Test-TerminalBefore($terminal, [long]$t) {
    @($terminal | Where-Object { [long]$_.t -le $t -and [long]$_.t -ge ($t - 1500) }).Count -gt 0
}

# Which console host a new console gets (HKCU\Console\%%Startup, the setting Windows 11 shows as "Default terminal
# application"). conhost gives the plainest attribution; terminal is Windows 11's default; default leaves it as is.
function Set-ConsoleHost([ValidateSet('conhost', 'terminal', 'default')][string]$Kind) {
    $key = 'HKCU:\Console\%%Startup'
    if ($Kind -eq 'default') { return }
    $ids = @{ conhost = @('{B23D10C0-E52E-411E-9D5B-C09FDF709C7D}', '{B23D10C0-E52E-411E-9D5B-C09FDF709C7D}')
              terminal = @('{2EACA947-7F5F-4CFA-BA87-8F7FBEEFBE69}', '{E12CFF52-A866-4C77-9A90-F570A7AA2C6B}') }
    $null = New-Item -Force -Path $key -ErrorAction SilentlyContinue
    Set-ItemProperty -Path $key -Name DelegationConsole -Value $ids[$Kind][0]
    Set-ItemProperty -Path $key -Name DelegationTerminal -Value $ids[$Kind][1]
    Write-Host "console host: $Kind"
}

# The positive control (design B.2, arrange 1): from a windowless pythonw.exe, a console child started WITHOUT
# CREATE_NO_WINDOW. Exactly one console window attributed to it must be seen, or the detector is blind.
function Invoke-PositiveControl([string]$Python) {
    $pyw = Join-Path (Split-Path $Python) 'pythonw.exe'
    if (-not (Test-Path $pyw)) { Fail "no pythonw.exe beside $Python" }
    $marker = Join-Path $script:Out 'control.json'
    Remove-Item -Force -ErrorAction SilentlyContinue $marker
    # cmd /c exit lives for a few milliseconds: the window flashes, which is the case the event hook exists for.
    # The second child, with CREATE_NO_WINDOW, is the negative control: it must show nothing.
    $code = "import json,os,subprocess,sys; p=subprocess.Popen(['cmd','/c','exit']); p.wait(); " +
            "q=subprocess.Popen(['cmd','/c','exit'], creationflags=subprocess.CREATE_NO_WINDOW); q.wait(); " +
            "json.dump({'pythonw': os.getpid(), 'child': p.pid, 'hidden_child': q.pid}, open(sys.argv[1], 'w'))"
    $before = (Read-Windows).Count
    $since = [datetimeoffset]::UtcNow.ToUnixTimeMilliseconds()
    Start-Process -Wait -FilePath $pyw -ArgumentList @('-c', "`"$code`"", "`"$marker`"")
    Start-Sleep -Milliseconds 700           # the hook's last events reach the watcher's queue
    if (-not (Test-Path $marker)) { Fail 'the control did not run' }
    $control = Get-Content -Raw $marker | ConvertFrom-Json
    $attributed = @(Get-Attributed -Since $since)
    $hits = @($attributed | Where-Object { [long]$_.window.pid -eq [long]$control.child -or $_.lineage.pid -contains [long]$control.child })
    $hidden = @($attributed | Where-Object { [long]$_.window.pid -eq [long]$control.hidden_child -or $_.lineage.pid -contains [long]$control.hidden_child })
    $all = (Read-Windows).Count - $before
    Write-Host "positive control: pythonw $($control.pythonw); window events since $all; windows of the plain child $($hits.Count), of the CREATE_NO_WINDOW child $($hidden.Count)"
    @{ pythonw = $control.pythonw; child = $control.child; hidden_child = $control.hidden_child; events = $all
       attributed = $hits.Count; attributed_hidden = $hidden.Count
       lineage = @($hits | ForEach-Object { ,@($_.lineage | ForEach-Object { Split-Path -Leaf $_.image }) }) } | ConvertTo-Json -Depth 5 |
        Set-Content (Join-Path $script:Out 'control-result.json')
    if ($hidden.Count) { Fail "the detector attributed $($hidden.Count) window(s) to a CREATE_NO_WINDOW child: attribution is wrong" }
    return $hits.Count
}

# The fallback when the runner's own session shows no console windows (design B, open question 6): the same script in
# the signed-in user's interactive session, through a scheduled task with /IT. Waits for it and returns its exit code;
# its output is in <name>.log.
function Invoke-InteractiveSession([string]$Script, [string[]]$Arguments, [int]$TimeoutSec = 300, [string]$Name = 'win-jump-session') {
    $log = Join-Path $script:Out "$Name.log"; $rc = Join-Path $script:Out "$Name.rc"
    Remove-Item -Force -ErrorAction SilentlyContinue $log, $rc
    $runner = Join-Path $script:Out "$Name.cmd"
    $line = "powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$Script`" $($Arguments -join ' ') > `"$log`" 2>&1"
    Set-Content -Encoding ascii -Path $runner -Value "@echo off`r`nset WIN_JUMP_DIR=$script:Out`r`n$line`r`necho %ERRORLEVEL% > `"$rc`""
    & schtasks.exe /create /f /tn $Name /tr "`"$runner`"" /sc once /st 23:59 /ru "$env:USERDOMAIN\$env:USERNAME" /it | Write-Host
    if ($LASTEXITCODE) { return 90 }
    & schtasks.exe /run /tn $Name | Write-Host
    if ($LASTEXITCODE) { return 91 }
    $until = (Get-Date).AddSeconds($TimeoutSec)
    while (-not (Test-Path $rc) -and (Get-Date) -lt $until) { Start-Sleep -Seconds 1 }
    & schtasks.exe /query /tn $Name /v /fo list | Select-String -Pattern 'Status|Last Result|Logon Mode' | Write-Host
    & schtasks.exe /delete /f /tn $Name | Out-Null
    if (Test-Path $log) { Get-Content $log | Write-Host }
    if (-not (Test-Path $rc)) { return 92 }
    return [int](Get-Content $rc).Trim()
}

# What session this job runs in, and whether a user is signed in interactively (for the record and the fallback).
function Show-Session {
    $me = Get-Process -Id $PID
    Write-Host "this shell: session $($me.SessionId), user $env:USERDOMAIN\$env:USERNAME"
    & query.exe session 2>&1 | Write-Host
    $explorer = @(Get-Process explorer -ErrorAction SilentlyContinue | ForEach-Object { $_.SessionId })
    Write-Host "explorer.exe in session(s): $($explorer -join ', ')"
    $runnerProc = Get-Process -Name Runner.Worker, Runner.Listener -ErrorAction SilentlyContinue | Select-Object Name, Id, SessionId
    $runnerProc | Format-Table | Out-String | Write-Host
    (Get-CimInstance Win32_OperatingSystem | Select-Object Caption, Version, BuildNumber | Format-List | Out-String).Trim() | Write-Host
}

# The job's artifact: these files only (never the home or Claude folders: they hold credentials), scrubbed of codes
# and addresses. The workflow uploads $WIN_JUMP_DIR\artifact, whatever the job's outcome.
function Save-Artifact {
    $art = Join-Path $script:Out 'artifact'; $null = New-Item -ItemType Directory -Force $art
    foreach ($f in 'state-before.json', 'state-after.json', 'standin-claude.jsonl', 'windows.jsonl', 'process-tree.json',
                   'control-result.json', 'timings.txt', 'from.txt', 'verdict.txt', 'mode.txt') {
        $p = Join-Path $script:Out $f
        if (Test-Path $p) {
            $t = Get-Content -Raw $p
            $t = [regex]::Replace($t, '(--code[= ]+)\S+', '$1<code>')
            $t = [regex]::Replace($t, '[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}', '<address>')
            Set-Content -Path (Join-Path $art $f) -Value $t
        }
    }
}
