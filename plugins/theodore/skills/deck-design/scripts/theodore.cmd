@echo off
setlocal EnableExtensions DisableDelayedExpansion
rem The hot path (0.5.1): Theodore's Python and client at once; step 0 below says what it is and what it leaves out.
set "HOME_DIR=%USERPROFILE%\.theodore"
if not exist "%USERPROFILE%\.theodore\bin\launcher.json" if exist "%LOCALAPPDATA%\Theodore\bin\launcher.json" set "HOME_DIR=%LOCALAPPDATA%\Theodore"
if defined THEODORE_HOME set "HOME_DIR=%THEODORE_HOME%"
if "%HOME_DIR%"=="\.theodore" goto :hot_miss
if /i "%~1"=="session-start" goto :hot_miss
if /i "%~1"=="uninstall" goto :hot_miss
if "%~1"=="__bootstrap" goto :hot_miss
if not exist "%HOME_DIR%\bin\theodore.cmd" goto :hot_miss
set "RT="
set "CV="
if exist "%HOME_DIR%\runtime\current.txt" set /p RT=<"%HOME_DIR%\runtime\current.txt"
if exist "%HOME_DIR%\client\current.txt" set /p CV=<"%HOME_DIR%\client\current.txt"
if not defined RT goto :hot_miss
if not defined CV goto :hot_miss
set "PY=%HOME_DIR%\runtime\%RT%\python\python.exe"
if not exist "%PY%" goto :hot_miss
if not exist "%HOME_DIR%\client\%CV%\theodore_client\hot.py" goto :hot_miss
if /i not "%~dp0"=="%HOME_DIR%\bin\" if not defined THEODORE_SKILL_DIR for %%I in ("%~dp0..") do set "THEODORE_SKILL_DIR=%%~fI"
set "THEODORE_HOME=%HOME_DIR%"
set "THEODORE_LAUNCHER=%HOME_DIR%\bin\theodore.cmd"
"%PY%" -I -S "%HOME_DIR%\client\%CV%\__main__.py" %* & if not errorlevel 0 (echo THEODORE BLOCKED_BY_POLICY: Theodore's Python could not be started: a security policy on this computer may block programs in the user folder.& echo NEXT: do not retry. Tell the user; their IT team can allow programs in Theodore's folder, or they can use Theodore through its connector.& echo TELL THE USER: This computer's security policy blocked Theodore's runtime. Your IT team can allow it, or you can use Theodore through its connector.& exit /b 73) else if errorlevel 131 (echo THEODORE BLOCKED_BY_POLICY: Theodore's Python could not be started: a security policy on this computer may block programs in the user folder.& echo NEXT: do not retry. Tell the user; their IT team can allow programs in Theodore's folder, or they can use Theodore through its connector.& echo TELL THE USER: This computer's security policy blocked Theodore's runtime. Your IT team can allow it, or you can use Theodore through its connector.& exit /b 73) else call exit /b %%ERRORLEVEL%%
call exit /b %%ERRORLEVEL%%
:hot_miss
rem Theodore launcher (Windows batch). The same file sits in every Theodore skill folder and in <home>\bin.
rem
rem What it does, in order:
rem   1. finds Theodore's folder (THEODORE_HOME, default %USERPROFILE%\.theodore; see the rule below);
rem   2. hands over to <home>\bin\theodore.cmd when that copy is newer, and keeps that copy current otherwise;
rem   3. when Theodore's Python and client are there, runs the client with the same arguments;
rem   4. otherwise downloads them in the background (stage 1: one Python archive and the client, each checked
rem      against a sha256 pinned in launcher.json beside this file) and reports progress.
rem
rem Everything it prints for the assistant is three lines: THEODORE <STATUS>: ... / NEXT: ... / TELL THE USER: ...
rem Exit codes: 0-63 are the engine's; 64-78 are statuses (68 setup failed, 69 unsupported platform, 74 connector
rem required, 78 internal). Setup in progress is no failure and exits 0, or 67 for a caller that sets
rem THEODORE_STATUS_CODES. It uses only tools that ship with Windows 10 1803 and later:
rem curl.exe, tar.exe, certutil, findstr; PowerShell's Invoke-WebRequest and BITS are download fallbacks.
rem The native proxy helpers run as in-memory PowerShell command text.
setlocal EnableExtensions DisableDelayedExpansion
rem The inbox tools by full path: a Git or MSYS tar.exe or curl.exe earlier on PATH behaves differently (GNU tar
rem reads C:\... as a remote host name).
set "IT_URL=https://theodoreand.ai/install/network"
set "FILTER_FALLBACK=You can still use it in Claude: 1. On your phone, open theodoreand.ai/connect and tap Connect Theodore to Claude. 2. Then, on this computer, open claude.ai and ask for your deck."
set "FILTER_NEXT=tell the user the message below, word for word, as two numbered steps; do not send them to an install page or ask them to contact IT. Only if they ask how their IT could allow Theodore on this computer, the steps are at %IT_URL%."
set "REVOKE_SUPPORTED="
set "SYS32=%SystemRoot%\System32"

set "SELF_DIR=%~dp0"
if "%SELF_DIR:~-1%"=="\" set "SELF_DIR=%SELF_DIR:~0,-1%"
set "SELF=%SELF_DIR%\theodore.cmd"
rem Theodore's folder, one rule wherever it is found (both launchers, install.cmd, the short command and the client, each
rem with literally the same logic): THEODORE_HOME when set; else %USERPROFILE%\.theodore when it holds an installation
rem (bin\launcher.json); else %LOCALAPPDATA%\Theodore when that holds one (made by client 0.4.14 or earlier: it keeps
rem working, and updating, where it is); else %USERPROFILE%\.theodore (a new installation). Inside an MSIX-packaged app
rem (the Claude desktop app) Windows redirects %LOCALAPPDATA% into the app's own folder, unseen by every other program,
rem but not %USERPROFILE%\.theodore: an installation made there is the same folder for everyone.
set "HOME_DIR=%USERPROFILE%\.theodore"
if not exist "%USERPROFILE%\.theodore\bin\launcher.json" if exist "%LOCALAPPDATA%\Theodore\bin\launcher.json" set "HOME_DIR=%LOCALAPPDATA%\Theodore"
if defined THEODORE_HOME set "HOME_DIR=%THEODORE_HOME%"
rem `session-start` is the plugin's hook after Claude Code compacts or resumes a conversation (hooks\hooks.json runs
rem the sh launcher; a call made here does the same): the client when Theodore is set up, else nothing at all.
if /i "%~1"=="session-start" goto :session_start
if "%HOME_DIR%"=="\.theodore" goto :no_home
set "STABLE=%HOME_DIR%\bin\theodore.cmd"
set "CONF=%SELF_DIR%\launcher.json"
set "B=%HOME_DIR%\state\bootstrap"
rem --- 0. the hot path: once Theodore is set up, the client starts with no other program ----------------------------
rem cmd's own reads of the folder's records, where the steps below start findstr and cmd several times. None of them is
rem needed then: the release keys were checked when Theodore was installed, the client checks the folder's service
rem itself, and an update brings <home>\bin up to the newest launcher. Anything missing: the full launcher below.
rem Since 0.5.1 it is this file's first lines, for a client that has its own hot path (theodore_client\hot.py, 0.5.1
rem and later): no call and no goto before the client (cmd looks for a label through the whole file, and reads the file
rem again for every line: 78 ms over cmd's own 19 on a 4-core test machine, 25 Nov 2026), and the client by its main
rem file with -S (Python then loads neither site nor runpy; the client loads site itself when it needs the rest).
rem The lines here are 0.4.34's, and start a client from before 0.5.1 (after an update of the plugin and before the
rem client's, or a client set back): by its folder, which every client understands.
if /i "%~1"=="uninstall" goto :not_hot
if "%~1"=="__bootstrap" goto :not_hot
call :check_ready
if not defined READY goto :not_hot
if not exist "%STABLE%" goto :not_hot
set "LAUNCHER=%STABLE%"
if /i not "%SELF%"=="%STABLE%" if not defined THEODORE_SKILL_DIR for %%I in ("%SELF_DIR%\..") do set "THEODORE_SKILL_DIR=%%~fI"
goto :run_client
:not_hot
if not exist "%CONF%" goto :no_conf
rem A plugin built without its release keys (the placeholder: kid manifest-unset, an all-zero key) trusts any
rem download: it runs nothing but uninstall. The client refuses such keys too, exactly.
if /i "%~1"=="uninstall" goto :keys_ok
("%SYS32%\findstr.exe" /r /c:"\"manifest_key_[0-9]*_kid\"" <"%CONF%") 2>nul | "%SYS32%\findstr.exe" /v /c:"manifest-unset" >nul 2>&1 || goto :no_keys
("%SYS32%\findstr.exe" /r /c:"\"manifest_key_[0-9]*_x\"" <"%CONF%") 2>nul | "%SYS32%\findstr.exe" /v /c:"AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" >nul 2>&1 || goto :no_keys
:keys_ok

rem --- 1b. a Theodore folder belongs to one service: the one it was set up for (state\environment, one line) ------
rem The detached job (__bootstrap) gets its folder as an argument and was checked by the call that started it.
set "FOREIGN="
call :jget api_base "%CONF%"
set "MY_API=%JV%"
if "%~1"=="__bootstrap" goto :env_ok
if not defined MY_API goto :env_ok
if "%MY_API:~-1%"=="/" set "MY_API=%MY_API:~0,-1%"
call :read_env
rem A new folder is claimed here, before step 2 copies anything into bin\: a racing launcher of another service then
rem finds the record, never a stable copy written by a launcher that has not claimed the folder.
if not defined FOREIGN if not exist "%HOME_DIR%\state\environment" if not exist "%HOME_DIR%\bin\launcher.json" mkdir "%HOME_DIR%\state" 2>nul
if not defined FOREIGN call :claim_env
if not defined FOREIGN call :read_env
rem Uninstalling is the documented way out, so it is allowed; nothing else runs against another service's folder.
if defined FOREIGN if /i not "%~1"=="uninstall" goto :foreign_home
:env_ok

rem --- 2. one stable copy in <home>\bin: newer wins ---------------------------------------------------------------
call :jget launcher_generation "%CONF%"
set /a MY_GEN=JV
if /i "%SELF%"=="%STABLE%" goto :copied
if defined FOREIGN goto :copied
set /a ST_GEN=-1
if not exist "%STABLE%" goto :st_done
if not exist "%HOME_DIR%\bin\launcher.json" goto :st_done
call :jget launcher_generation "%HOME_DIR%\bin\launcher.json"
set /a ST_GEN=JV
:st_done
if not defined THEODORE_SKILL_DIR for %%I in ("%SELF_DIR%\..") do set "THEODORE_SKILL_DIR=%%~fI"
if %ST_GEN% GTR %MY_GEN% goto :handover
if %ST_GEN% LSS %MY_GEN% call :self_copy
:copied
set "LAUNCHER=%SELF%"
if exist "%STABLE%" set "LAUNCHER=%STABLE%"

if "%~1"=="__bootstrap" goto :bootstrap_entry

rem --- 3. ready: run the client --------------------------------------------------------------------------------------
call :check_ready
if defined READY goto :run_client

rem --- not installed yet -------------------------------------------------------------------------------------------
if /i "%~1"=="uninstall" goto :uninstall_bare
rem An uninstall's cleanup may still be running in this folder: its marker goes first, which stops it, then the
rem cleanup's answer is awaited before anything is written (see :stop_cleanup and install.cmd).
if exist "%HOME_DIR%\.theodore-uninstalling" call :stop_cleanup
if /i "%~1"=="mcp" goto :mcp_not_ready
rem Expired specimen folders go before the bootstrap starts, so also when it fails (the client sweeps once it runs).
call :sweep_specimens
set "ARCH="
if /i "%PROCESSOR_ARCHITECTURE%"=="AMD64" set "ARCH=x64"
if /i "%PROCESSOR_ARCHITEW6432%"=="AMD64" set "ARCH=x64"
rem Windows on ARM runs the x64 build through the system's emulation (a native build is planned).
if /i "%PROCESSOR_ARCHITECTURE%"=="ARM64" set "ARCH=x64"
if /i "%PROCESSOR_ARCHITEW6432%"=="ARM64" set "ARCH=x64"
if not defined ARCH goto :unsupported
if not exist "%SYS32%\tar.exe" goto :unsupported
if not exist "%SYS32%\certutil.exe" goto :unsupported

call :job_alive
if errorlevel 1 if exist "%B%\failed" goto :failed_status
call :job_alive
if not errorlevel 1 goto :progress_status

if not exist "%B%" mkdir "%B%" 2>nul
call :write_test
if errorlevel 1 goto :not_writable
rem The folder is this service's from here on, or another's: then refuse.
call :claim_env
call :read_env
if defined FOREIGN goto :foreign_home

if not defined THEODORE_EPHEMERAL goto :start_job
rem A hosted chat workspace (ephemeral): one probe with no file of its own, since every launcher of this home may be
rem running it at once; a refusal there is the chat route (CONNECTOR_REQUIRED), whatever its form.
call :jget stage1_client_url "%CONF%"
call :routed_head "%JV%" >nul 2>&1
if errorlevel 1 goto :connector_required

:start_job
if not exist "%HOME_DIR%\logs" mkdir "%HOME_DIR%\logs" 2>nul
rem The job must not inherit this command's output: a caller that reads to the end of our output (every assistant
rem does) would otherwise wait for the whole download. "start /b" passes every inheritable handle on, and so does any
rem CreateProcess .NET makes (UseShellExecute false, CreateNoWindow included); ShellExecute passes none. And it must
rem open no window: a console program started by ShellExecute, even Hidden, is shown by Windows Terminal where it is the
rem default terminal (rig, 8 Dec). So the job is conhost.exe --headless (no window, no console of its own to hand to a
rem terminal) running cmd, started by ShellExecute (.NET's, not the Start-Process cmdlet: a module's cmdlet in a new
rem profile first scans every installed module, 25 s on GitHub's hosted Windows). cmd reads the command from
rem THEODORE_JOB_RUN, so no path passes through conhost's or cmd's quoting. Where PowerShell is missing or blocked,
rem WMI creates the same conhost (it inherits nothing either, and not our environment, so the home goes as an
rem argument, by its short name). Where neither works, setup runs in the foreground of this call, said in one line
rem first: never "start /b", whose job would inherit our output and hold the caller until the download ends.
rem THEODORE_TEST_STARTER=wmic skips PowerShell and =none skips both, for the tests.
set "THEODORE_JOB_LAUNCHER=%LAUNCHER%"
set "PWSH=%SYS32%\WindowsPowerShell\v1.0\powershell.exe"
if /i "%THEODORE_TEST_STARTER%"=="wmic" goto :start_wmic
if /i "%THEODORE_TEST_STARTER%"=="none" goto :start_foreground
if not exist "%PWSH%" goto :start_wmic
if not exist "%SYS32%\conhost.exe" goto :start_foreground
"%PWSH%" -NoProfile -NonInteractive -Command "$d = [Environment]::SystemDirectory; [Environment]::SetEnvironmentVariable('THEODORE_JOB_RUN', [string][char]34 + $env:THEODORE_JOB_LAUNCHER + [string][char]34 + ' __bootstrap'); $s = [Diagnostics.ProcessStartInfo]::new([IO.Path]::Combine($d, 'conhost.exe'), ('--headless ' + [IO.Path]::Combine($d, 'cmd.exe') + ' /d /c %%THEODORE_JOB_RUN%%')); $s.UseShellExecute = $true; $null = [Diagnostics.Process]::Start($s)" <nul >nul 2>&1
if not errorlevel 1 goto :started
:start_wmic
set "WMIC=%SYS32%\wbem\WMIC.exe"
if not exist "%WMIC%" goto :start_foreground
if not exist "%SYS32%\conhost.exe" goto :start_foreground
set "SHORT_L="
set "SHORT_H="
for %%I in ("%LAUNCHER%") do set "SHORT_L=%%~sI"
for %%I in ("%HOME_DIR%") do set "SHORT_H=%%~sI"
if not "%SHORT_L: =%"=="%SHORT_L%" goto :start_foreground
if not "%SHORT_H: =%"=="%SHORT_H%" goto :start_foreground
"%WMIC%" process call create "conhost.exe --headless cmd.exe /d /c %SHORT_L% __bootstrap %SHORT_H%" 2>nul | "%SYS32%\findstr.exe" /c:"ReturnValue = 0" >nul 2>&1 || goto :start_foreground
rem Proof that the job really started (it holds job.lock open); otherwise the plain start below.
set /a WMI_WAIT=0
:wmic_wait
call :job_alive
if not errorlevel 1 goto :started
if %WMI_WAIT% GEQ 5 goto :start_foreground
"%SYS32%\ping.exe" -n 2 127.0.0.1 >nul 2>&1
set /a WMI_WAIT+=1
goto :wmic_wait
:start_foreground
echo theodore: no background job can be started on this computer (PowerShell and WMI are unavailable), so Theodore sets itself up in this call; it takes a few minutes and ends with a status.
call "%%LAUNCHER%%" __bootstrap <nul >nul 2>&1
:started
set /a WAITED=0
set /a LIMIT=20
if defined THEODORE_BOOTSTRAP_WAIT set /a LIMIT=THEODORE_BOOTSTRAP_WAIT
:wait_loop
if %WAITED% GEQ %LIMIT% goto :wait_done
"%SYS32%\ping.exe" -n 2 127.0.0.1 >nul 2>&1
set /a WAITED+=1
call :check_ready
if defined READY goto :run_client
if not exist "%B%\failed" goto :wait_loop
call :job_alive
if errorlevel 1 goto :failed_status
goto :wait_loop
:wait_done
call :check_ready
if defined READY goto :run_client
goto :progress_status

rem The MCP server answers at once (8 Dec 2026): first-start.ps1.txt beside this file, run as in-memory PowerShell text,
rem answers initialize and tools/list from static data (first-start.txt), starts the set-up behind its first answer, and
rem hands the session to the client once a tool is called and the runtime's first part is there: THEODORE_MCP_ADOPT
rem names the messages it read, and the client reads on from the same input (PowerShell reads it one byte at a time).
rem Before, the set-up ran first and a new computer's first answer came after 34 to 49 s, past Claude Code's 30.
rem Without it (its files missing, no PowerShell, a constrained language mode or a policy that stops it, a folder with
rem a host record, THEODORE_FIRST_START=0, or a case it leaves to the client) the path below serves as before.
:mcp_not_ready
if "%THEODORE_FIRST_START%"=="0" goto :mcp_legacy
if not exist "%SELF_DIR%\first-start.ps1.txt" goto :mcp_legacy
if not exist "%SELF_DIR%\first-start.txt" goto :mcp_legacy
if exist "%HOME_DIR%\state\host-settings.json" goto :mcp_legacy
set "PWSH=%SYS32%\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%PWSH%" goto :mcp_legacy
if not exist "%HOME_DIR%\state" mkdir "%HOME_DIR%\state" 2>nul
set "THEODORE_FS_DIR=%SELF_DIR%"
set "THEODORE_FS_HOME=%HOME_DIR%"
set "THEODORE_FS_LAUNCHER=%SELF%"
set "THEODORE_FS_ADOPT=%HOME_DIR%\state\mcp-adopt-%RANDOM%%RANDOM%.txt"
del /f /q "%THEODORE_FS_ADOPT%" "%THEODORE_FS_ADOPT%.read" >nul 2>&1
set "THEODORE_FS_FOR="
call :fs_for %*
"%PWSH%" -NoLogo -NoProfile -NonInteractive -InputFormat None -Command "$ErrorActionPreference='Stop'; if ($ExecutionContext.SessionState.LanguageMode -ne 'FullLanguage') { exit 11 }; . ([ScriptBlock]::Create([IO.File]::ReadAllText([IO.Path]::Combine($env:THEODORE_FS_DIR, 'first-start.ps1.txt'))))"
set "FS_RC=%ERRORLEVEL%"
rem The responder makes <adopt file>.read before it reads its first byte. Once it has read, the path below would wait
rem for an initialize the host already sent (a session that looks connected but is dead): it is taken only with the
rem hand-over file, and a responder that stopped without one (killed, or failed) ends the session instead.
set "FS_READ="
if exist "%THEODORE_FS_ADOPT%.read" set "FS_READ=1"
del /f /q "%THEODORE_FS_ADOPT%.read" >nul 2>&1
if "%FS_RC%"=="0" exit /b 0
if not exist "%THEODORE_FS_ADOPT%" goto :mcp_no_adopt
if "%FS_RC%"=="10" goto :mcp_adopt
if not "%FS_RC%"=="12" goto :mcp_no_adopt
set "THEODORE_MCP_ADOPT=%THEODORE_FS_ADOPT%"
goto :mcp_legacy
:mcp_no_adopt
del /f /q "%THEODORE_FS_ADOPT%" >nul 2>&1
if defined FS_READ exit /b 1
goto :mcp_legacy
:mcp_adopt
set "THEODORE_MCP_ADOPT=%THEODORE_FS_ADOPT%"
call :check_ready
if defined READY goto :run_client
del /f /q "%THEODORE_FS_ADOPT%" >nul 2>&1
exit /b 1
rem The path before the responder: the MCP server's standard output carries only the protocol: setup reports to
rem standard error, then the server starts once the client is there.
rem Claude Code (it names itself in CLAUDE_CODE_ENTRYPOINT) gives a server about 30 s: the runtime's first part gets 20 s.
rem The Claude app starts a Claude account's plugin server for its chats and Cowork without that variable and gives it
rem 120 s (its 7.37095.0 code), and there nothing else sets Theodore up: the first part gets 80 s there.
:mcp_legacy
if defined CLAUDE_CODE_ENTRYPOINT goto :mcp_setup_code
if not defined THEODORE_BOOTSTRAP_WAIT set "THEODORE_BOOTSTRAP_WAIT=80"
call "%%SELF%%" setup --wait 1 1>&2
goto :mcp_setup_done
:mcp_setup_code
call "%%SELF%%" setup --wait 20 1>&2
:mcp_setup_done
call :check_ready
if defined READY goto :run_client
if defined THEODORE_MCP_ADOPT del /f /q "%THEODORE_MCP_ADOPT%" >nul 2>&1
exit /b 1

:run_client
set "THEODORE_HOME=%HOME_DIR%"
set "THEODORE_LAUNCHER=%LAUNCHER%"
rem One line, because this file may be replaced while the client runs. An error level of 131 or more, or below 0, is
rem not the client's (its codes end at 130) but Windows refusing to start the interpreter: a policy such as AppLocker.
rem cmd ends a command line at its first line feed: an argument of several lines then leaves a quote open, which takes
rem the rest of the run line, its exit included, into the client's last argument (the client sees that text and answers
rem USAGE). So the very next line ends the batch: nothing after the client runs it again or reaches another label.
"%PY%" -I "%HOME_DIR%\client\%CV%" %* & if not errorlevel 0 (echo THEODORE BLOCKED_BY_POLICY: Theodore's Python could not be started: a security policy on this computer may block programs in the user folder.& echo NEXT: do not retry. Tell the user; their IT team can allow programs in Theodore's folder, or they can use Theodore through its connector.& echo TELL THE USER: This computer's security policy blocked Theodore's runtime. Your IT team can allow it, or you can use Theodore through its connector.& exit /b 73) else if errorlevel 131 (echo THEODORE BLOCKED_BY_POLICY: Theodore's Python could not be started: a security policy on this computer may block programs in the user folder.& echo NEXT: do not retry. Tell the user; their IT team can allow programs in Theodore's folder, or they can use Theodore through its connector.& echo TELL THE USER: This computer's security policy blocked Theodore's runtime. Your IT team can allow it, or you can use Theodore through its connector.& exit /b 73) else call exit /b %%ERRORLEVEL%%
call exit /b %%ERRORLEVEL%%

:handover
"%STABLE%" %*

rem =====================================================================================================================
rem Subroutines
rem =====================================================================================================================

:fs_for
rem THEODORE_FS_FOR: the word after the first --for, as the client reads its arguments (none when --for is the last).
if "%~1"=="" exit /b 0
if "%~1"=="--for" goto :fs_for_found
shift
goto :fs_for
:fs_for_found
set "THEODORE_FS_FOR=%~2"
exit /b 0

:jget
rem %1 key, %2 file. launcher.json is flat on purpose: one "key": value per line. Result in JV.
set "JV="
for /f "usebackq tokens=1,* delims=:" %%A in (`^(%SYS32%\findstr.exe /c:"\"%~1\"" ^<"%~2"^) 2^>nul`) do if not defined JV set "JV=%%B"
if not defined JV exit /b 0
set "JV=%JV:"=%"
if "%JV:~-1%"=="," set "JV=%JV:~0,-1%"
if "%JV:~0,1%"==" " set "JV=%JV:~1%"
exit /b 0

:remove_specimens
rem All of them (uninstall). Result in SPLEFT.
set "SPLEFT="
call :ps_specimens all
if defined LOCALAPPDATA rmdir "%LOCALAPPDATA%\Theodore\Cache\specimens" >nul 2>&1
if defined LOCALAPPDATA rmdir "%LOCALAPPDATA%\Theodore\Cache" >nul 2>&1
exit /b 0

:ps_specimens
rem %1 all or expired. Specimen folders: every one the client made is a line "<created epoch> <path>" in
rem state\specimens.txt (after a first line "#v2" the paths are encoded: %%25, %%0D, %%0A for "%%", CR and LF; a record
rem without it is read as it is). Batch cannot decode that (a "%%" in a value is expanded again by CALL, and a
rem substitution cannot search for "%%"), so PowerShell reads the record, as the client does, and removes the folders it
rem names and those in today's roots: only real folders named theodore-specimens-*, never through a junction or link.
rem What could not be removed is added to SPLEFT. Without PowerShell: plain paths only, and a record holding an encoded
rem path is kept and named (Theodore's runtime, or PowerShell, removes it).
rem The leftover list goes through FOR /F, so escape non-ASCII until the status is printed.
set "PSOUT=%TEMP%\theodore-specimens-left-%RANDOM%%RANDOM%.txt"
set "PWSH=%SYS32%\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%PWSH%" goto :ps_specimens_none
set "THEODORE_SWEEP_HOME=%HOME_DIR%"
set "THEODORE_SWEEP_MODE=%~1"
set "THEODORE_SWEEP_OUT=%PSOUT%"
"%PWSH%" -NoProfile -NonInteractive -Command "$now=[DateTimeOffset]::UtcNow.ToUnixTimeSeconds(); $all=($env:THEODORE_SWEEP_MODE -eq 'all'); $d=@(); $r=Join-Path $env:THEODORE_SWEEP_HOME 'state\specimens.txt'; if(Test-Path -LiteralPath $r){$lines=@(Get-Content -LiteralPath $r -Encoding UTF8); $enc=($lines.Count -gt 0 -and $lines[0] -eq '#v2'); foreach($l in $lines){if($l -eq '#v2'){continue}; $p=$l.Split(' ',2); $t=0; if($p.Count -eq 2 -and [long]::TryParse($p[0],[ref]$t)){$x=$p[1]; if($enc){$x=[regex]::Replace($x,'%%(25|0[AaDd])',{param($m) [string][char][Convert]::ToInt32($m.Groups[1].Value,16)})}; if($all -or ($now-$t) -gt 3600 -or ($t-$now) -gt 60){$d+=$x}}}}; $roots=@($env:TEMP); if($env:LOCALAPPDATA){$roots+=Join-Path $env:LOCALAPPDATA 'Theodore\Cache\specimens'}; foreach($root in $roots){if($root -and (Test-Path -LiteralPath $root)){Get-ChildItem -LiteralPath $root -Directory -Filter 'theodore-specimens-*' -ErrorAction SilentlyContinue | Where-Object {$all -or $_.LastWriteTime -lt (Get-Date).AddHours(-1)} | ForEach-Object {$d+=$_.FullName}}}; $left=@(); foreach($x in $d){$i=Get-Item -LiteralPath $x -Force -ErrorAction SilentlyContinue; if($i -and $i.PSIsContainer -and $i.Name -like 'theodore-specimens-?*' -and -not ($i.Attributes -band [IO.FileAttributes]::ReparsePoint)){Remove-Item -LiteralPath $x -Recurse -Force -ErrorAction SilentlyContinue; if(Test-Path -LiteralPath $x){$left+=$x}}}; $escaped=$left | ForEach-Object { [regex]::Replace($_,'[^\x20-\x7E]',{param($m) '|{0:X4}|' -f [int][char]$m.Value[0]}) }; Set-Content -LiteralPath $env:THEODORE_SWEEP_OUT -Value $escaped -Encoding Ascii" <nul >nul 2>&1
set "THEODORE_SWEEP_HOME="
set "THEODORE_SWEEP_MODE="
set "THEODORE_SWEEP_OUT="
if exist "%PSOUT%" for /f "usebackq delims=" %%L in ("%PSOUT%") do (set "ONE=%%L" & call :specimen_left)
if exist "%PSOUT%" del /q "%PSOUT%" >nul 2>&1
exit /b 0
:ps_specimens_none
if /i not "%~1"=="all" exit /b 0
if exist "%HOME_DIR%\state\specimens.txt" for /f "usebackq tokens=1,*" %%A in ("%HOME_DIR%\state\specimens.txt") do (set "ONE=%%B" & call :remove_one)
if defined TEMP for /d %%D in ("%TEMP%\theodore-specimens-*") do (set "ONE=%%~fD" & call :remove_one)
if defined LOCALAPPDATA for /d %%D in ("%LOCALAPPDATA%\Theodore\Cache\specimens\theodore-specimens-*") do (set "ONE=%%~fD" & call :remove_one)
if exist "%HOME_DIR%\state\specimens.txt" "%SYS32%\findstr.exe" /c:"%%25" /c:"%%0A" /c:"%%0D" <"%HOME_DIR%\state\specimens.txt" >nul 2>&1 && set "SPLEFT=%SPLEFT%; specimen folders recorded under an encoded path in %HOME_DIR%\state\specimens.txt (removing them needs PowerShell or Theodore's runtime)"
exit /b 0
:specimen_left
set "SPLEFT=%SPLEFT%; the specimen folder %ONE%"
exit /b 0
:remove_one
rem ONE: a path from the record or a root (read through a variable: CALL would expand a "%%" in it again).
for %%N in ("%ONE%") do set "SPN=%%~nxN"
if not "%SPN:~0,19%"=="theodore-specimens-" exit /b 0
if "%SPN%"=="theodore-specimens-" exit /b 0
if not exist "%ONE%\" exit /b 0
for %%N in ("%ONE%") do set "SPA=%%~aN"
if not "%SPA:l=%"=="%SPA%" exit /b 0
rmdir /s /q "%ONE%" >nul 2>&1
if exist "%ONE%\" set "SPLEFT=%SPLEFT%; the specimen folder %ONE%"
exit /b 0

if "%SPN%"=="theodore-specimens-" exit /b 0
if not exist "%~1\" exit /b 0
set "SPA=%~a1"
if not "%SPA:l=%"=="%SPA%" exit /b 0
rmdir /s /q "%~1" >nul 2>&1
if exist "%~1\" set "SPLEFT=%SPLEFT%; the specimen folder %~1"
exit /b 0

:read_env
rem The service this folder belongs to (state\environment; a folder from before the record: its stable copy says).
rem Sets HOME_API, and FOREIGN when it is not this launcher's.
set "HOME_API="
set "FOREIGN="
if exist "%HOME_DIR%\state\environment" for /f "usebackq delims=" %%L in ("%HOME_DIR%\state\environment") do if not defined HOME_API set "HOME_API=%%L"
if exist "%HOME_DIR%\state\environment" goto :read_env_compare
if not exist "%HOME_DIR%\bin\launcher.json" exit /b 0
call :jget api_base "%HOME_DIR%\bin\launcher.json"
set "HOME_API=%JV%"
:read_env_compare
if not defined HOME_API exit /b 0
if "%HOME_API:~-1%"=="/" set "HOME_API=%HOME_API:~0,-1%"
if /i not "%HOME_API%"=="%MY_API%" set "FOREIGN=1"
exit /b 0

:write_test
rem Whether the home is writable, in a probe folder of this launcher's own. Batch has no process id, and %RANDOM% is
rem seeded from the clock in seconds, so launchers started in the same second draw the same numbers in the same order.
rem mkdir is atomic and fails when the name exists: the launcher whose mkdir made a name owns it and is the only one
rem that writes in it or removes it; another that drew the same name takes the next one (the attempt is part of the
rem name). Errorlevel 1 only when no name could be made, or the file in it could not be written.
set /a WTN=0
:write_test_next
set /a WTN+=1
if %WTN% GTR 32 exit /b 1
set "WT=%B%\.write-test.%RANDOM%%RANDOM%.%WTN%"
mkdir "%WT%" 2>nul || goto :write_test_next
( >"%WT%\probe" echo x ) 2>nul
set "WTOK=1"
if not exist "%WT%\probe" set "WTOK="
rmdir /s /q "%WT%" >nul 2>&1
if defined WTOK exit /b 0
exit /b 1

:claim_env
rem One exclusive step: the record is written whole beside its place and renamed into it; a rename never replaces an
rem existing file, so of two builds racing on an empty folder one wins and the other reads its record and refuses.
if not defined MY_API exit /b 0
if exist "%HOME_DIR%\state\environment" exit /b 0
if exist "%HOME_DIR%\bin\launcher.json" exit /b 0
if not exist "%HOME_DIR%\state" exit /b 0
set "ENVTMP=%HOME_DIR%\state\.environment.%RANDOM%%RANDOM%"
(>"%ENVTMP%" echo %MY_API%) 2>nul
if exist "%ENVTMP%" ren "%ENVTMP%" environment >nul 2>&1
if exist "%ENVTMP%" del /q "%ENVTMP%" >nul 2>&1
exit /b 0

:sweep_specimens
rem The expired ones (recorded more than an hour ago or dated ahead, or untouched for an hour), before the bootstrap.
rem With no record and no such folder there is nothing to sweep, and no PowerShell starts (on a new computer its first
rem cmdlets scan every installed module: 25 s on GitHub's hosted Windows, 8 Dec).
set "SPLEFT="
if not exist "%HOME_DIR%\state\specimens.txt" if not exist "%TEMP%\theodore-specimens-*" if not exist "%LOCALAPPDATA%\Theodore\Cache\specimens\theodore-specimens-*" exit /b 0
call :ps_specimens expired
exit /b 0

:del_state_file
rem In state\, the records still needed by a later uninstall stay: settings to take back, specimen folders to remove.
if /i "%~nx1"=="host-settings.json" if defined SETTINGS_LEFT exit /b 0
if /i "%~nx1"=="specimens.txt" if defined SPLEFT exit /b 0
del /f /q "%~1" >nul 2>&1
exit /b 0

:self_copy
if not exist "%HOME_DIR%\bin" mkdir "%HOME_DIR%\bin" 2>nul
if not exist "%HOME_DIR%\bin" exit /b 0
for %%F in (theodore theodore.cmd launcher.json) do if exist "%SELF_DIR%\%%F" copy /y "%SELF_DIR%\%%F" "%HOME_DIR%\bin\%%F" >nul 2>&1
exit /b 0

:session_start
rem No status, no download, no set-up, exit 0: only what the client prints.
call :check_ready
if not defined READY exit /b 0
set "THEODORE_HOME=%HOME_DIR%"
"%PY%" -I "%HOME_DIR%\client\%CV%" session-start 2>nul
exit /b 0

:check_ready
set "READY="
set "RT="
set "CV="
if not exist "%HOME_DIR%\runtime\current.txt" exit /b 0
if not exist "%HOME_DIR%\client\current.txt" exit /b 0
set /p RT=<"%HOME_DIR%\runtime\current.txt"
set /p CV=<"%HOME_DIR%\client\current.txt"
if not defined RT exit /b 0
if not defined CV exit /b 0
set "PY=%HOME_DIR%\runtime\%RT%\python\python.exe"
if not exist "%PY%" exit /b 0
if not exist "%HOME_DIR%\client\%CV%\__main__.py" exit /b 0
set "READY=1"
exit /b 0

:job_alive
rem Errorlevel 0 when a bootstrap job is running: the job keeps job.lock open, so a second writer is refused.
if not exist "%B%\job.lock" exit /b 1
2>nul ( >>"%B%\job.lock" (call ) ) && exit /b 1
exit /b 0

:sha256
rem %1 file. Result in HASH (lower or upper case, no spaces).
set "HASH="
for /f "skip=1 tokens=* delims=" %%H in ('%SYS32%\certutil.exe -hashfile "%~1" SHA256 2^>nul') do if not defined HASH set "HASH=%%H"
if defined HASH set "HASH=%HASH: =%"
exit /b 0

rem --- proxy bootstrap: generated by tools/sync_launchers.py ---
:proxy_route
rem Emit only validated data: no PAC string is ever evaluated by cmd.
set "PX_URL=%~1"
set "PX_ROUTE="
set "PX_STATUS="
set "PX_ENDPOINT="
set "PWSH=%SYS32%\WindowsPowerShell\v1.0\powershell.exe"
if defined HTTPS_PROXY if /i "%PX_URL:~0,8%"=="https://" goto :proxy_env
if defined HTTP_PROXY if /i "%PX_URL:~0,7%"=="http://" goto :proxy_env
if defined ALL_PROXY goto :proxy_env
call :proxy_policy
if "%PX_POLICY%"=="1" goto :proxy_resolve
set "PX_STATUS=DIRECT"
exit /b 0

:proxy_wpad_retry
rem The normal curl path already ran. Discover WPAD only for a route failure or a proxy challenge.
if "%HTTP%"=="407" goto :proxy_wpad_resolve
if not "%HTTP%"=="000" exit /b 0
if "%CRC%"=="0" exit /b 0
("%SYS32%\findstr.exe" /i /r /c:"^HTTP/[^ ]* 407 " <"%WORK%\headers.txt") >nul 2>&1 && goto :proxy_wpad_resolve
if defined CH_APPC if not "%CH_APPC%"=="0.000000" exit /b 0
for %%C in (5 6 7 28 56) do if "%CRC%"=="%%C" goto :proxy_wpad_resolve
exit /b 0

:proxy_wpad_resolve
call :proxy_resolve
if defined PX_ROUTE goto :proxy_carry
exit /b 0

:proxy_resolve
rem Resolve the Windows route when a proxy is configured or a failed direct download calls for WPAD.
set "PX_STATUS="
set "PX_HELPER=proxy-resolve"
call :proxy_script_runner
rem The destination stays in the environment; the only command-line path here is inbox PowerShell in System32.
for /f "delims=" %%P in ('%PWSH% -NoLogo -NoProfile -NonInteractive -Command "%PX_RUNNER%" 2^>nul') do call :proxy_route_line "%%P"
if "%PX_ROUTE%"==" DIRECT" set "PX_ROUTE="
if not defined PX_ROUTE if not defined PX_STATUS set "PX_STATUS=FAILED"
set "PX_HELPER="
set "PX_RUNNER="
exit /b 0

:proxy_script_runner
rem PowerShell reads the marked lines from SELF by its Unicode path and sets only that text as PX_CODE, which the child
rem inherits (not through ProcessStartInfo.EnvironmentVariables: Windows PowerShell 5.1 throws on an environment holding
rem two names that differ only in case, e.g. Path and PATH from an MSYS or Cygwin parent).
rem A fixed command dot-sources the helper in memory, including on Windows with execution policies for script files.
set "PX_RUNNER=$ErrorActionPreference='Stop'; $lines=[IO.File]::ReadAllLines($env:SELF); $name=$env:PX_HELPER+'.ps1';"
set "PX_RUNNER=%PX_RUNNER% $first=[Array]::IndexOf($lines,('rem --- begin '+$name+' ---')); $last=[Array]::IndexOf($lines,('rem --- end '+$name+' ---')); if($first -lt 0 -or $last -le ($first+1)){throw 'Missing proxy helper'};"
set "PX_RUNNER=%PX_RUNNER% $ms=if($env:PX_HELPER -eq 'proxy-resolve'){8500}else{[int]$env:PX_LIMIT*1000+1000}; $q=[char]34;"
set "PX_RUNNER=%PX_RUNNER% $i=[Diagnostics.ProcessStartInfo]::new($env:PWSH,('-NoLogo -NoProfile -NonInteractive -Command '+$q+'. ([ScriptBlock]::Create($env:PX_CODE))'+$q)); $i.UseShellExecute=$false; $i.CreateNoWindow=$true; $i.RedirectStandardOutput=$true;"
set "PX_RUNNER=%PX_RUNNER% $env:PX_CODE=[string]::Join([string][char]10,[string[]]$lines[($first+1)..($last-1)])+[char]10;"
set "PX_RUNNER=%PX_RUNNER% $p=[Diagnostics.Process]::Start($i); $out=$p.StandardOutput.ReadToEndAsync(); $rc=28; try { if($p.WaitForExit($ms)){ $rc=$p.ExitCode; [Console]::Write($out.Result) } else { $p.Kill(); $p.WaitForExit() } } finally { $p.Dispose() }; exit $rc"
exit /b 0

:proxy_policy
set "PX_POLICY="
set "PX_DETECT="
set "PX_KEY=HKCU\Software\Microsoft\Windows\CurrentVersion\Internet Settings"
for /f "tokens=1,2,*" %%P in ('""%SYS32%\reg.exe" query "%PX_KEY%" 2>nul"') do (
  if /i "%%P"=="ProxyEnable" if /i "%%Q"=="REG_DWORD" if not "%%R"=="0x0" set "PX_POLICY=1"
  if /i "%%P"=="AutoDetect" if /i "%%Q"=="REG_DWORD" if not "%%R"=="0x0" set "PX_DETECT=1"
  if /i "%%P"=="AutoConfigURL" if /i "%%Q"=="REG_SZ" if not "%%R"=="" set "PX_POLICY=1"
)
if defined PX_POLICY exit /b 0
rem WinINET normally stores the auto-detect bit in DefaultConnectionSettings.
for /f "tokens=2,3" %%P in ('""%SYS32%\reg.exe" query "%PX_KEY%\Connections" /v DefaultConnectionSettings 2>nul"') do if /i "%%P"=="REG_BINARY" call :proxy_flags %%Q
if defined PX_POLICY exit /b 0
rem The WinHTTP dump uses command names even on localized versions of Windows. Never run the output.
"%SYS32%\netsh.exe" winhttp dump 2>nul | "%SYS32%\findstr.exe" /i /r /c:"^[ ]*set proxy " /c:"^[ ]*set advproxy " >nul && set "PX_POLICY=1"
if not defined PX_POLICY if defined PX_DETECT set "PX_POLICY=WPAD"
exit /b 0

:proxy_flags
set "PX_FLAGS=%~1"
if "%PX_FLAGS:~17,1%"=="" exit /b 0
set /a "PX_MANUAL=0x%PX_FLAGS:~16,2% & 6, PX_AUTO=0x%PX_FLAGS:~16,2% & 8" >nul 2>&1
if not "%PX_MANUAL%"=="0" set "PX_POLICY=1"
if not "%PX_AUTO%"=="0" set "PX_DETECT=1"
exit /b 0

:proxy_env
set "PX_STATUS=ENV"
exit /b 0

:proxy_route_line
if "%~1"=="FAILED" set "PX_STATUS=FAILED"
if "%~1"=="DIRECT" (
  set "PX_STATUS=DIRECT"
  if not "%PX_POLICY%"=="WPAD" set "PX_ROUTE=%PX_ROUTE% DIRECT"
)
if "%~1"=="ENV" set "PX_STATUS=ENV"
for /f "tokens=1 delims=:" %%S in ("%~1") do if /i "%%S"=="http" set "PX_ROUTE=%PX_ROUTE% %~1"
for /f "tokens=1 delims=:" %%S in ("%~1") do if /i "%%S"=="https" set "PX_ROUTE=%PX_ROUTE% %~1"
exit /b 0

:proxy_carry
set "PX_DONE="
set "HTTP=000"
set "CRC=5"
for %%P in (%PX_ROUTE%) do if not defined PX_DONE call :proxy_try "%%P"
exit /b 0

:proxy_try
if "%~1"=="DIRECT" goto :proxy_try_direct
set "PX_ENDPOINT=%~1"
if "%PX_AUTH_ENDPOINT%"=="%~1" if defined PX_AUTH_METHOD goto :proxy_try_authenticated
call :curl_once --retry 0 --proxy "%~1" --noproxy ""
if "%CRC%"=="5" exit /b 0
if "%CRC%"=="7" exit /b 0
set "PX_DONE=1"
goto :proxy_challenge

:proxy_env_transfer
call :curl_once --retry %CH_RETRY%

:proxy_challenge
rem Retry only a CONNECT challenge, before the origin has seen this request.
if not "%HTTP%"=="000" exit /b 0
("%SYS32%\findstr.exe" /i /r /c:"^HTTP/[^ ]* 407 " <"%WORK%\headers.txt") >nul || exit /b 0
set "PX_AUTH="
("%SYS32%\findstr.exe" /i /r /c:"^Proxy-Authenticate:.*Negotiate" <"%WORK%\headers.txt") >nul && set "PX_AUTH=negotiate"
if not defined PX_AUTH "%SYS32%\findstr.exe" /i /r /c:"^Proxy-Authenticate:.*NTLM" <"%WORK%\headers.txt" >nul && set "PX_AUTH=ntlm"
if not defined PX_AUTH exit /b 0
"%CURL%" -q -V | "%SYS32%\findstr.exe" /i /l "SSPI" >nul || goto :proxy_powershell
"%CURL%" -q --help all | "%SYS32%\findstr.exe" /l /c:"--proxy-%PX_AUTH%" >nul || goto :proxy_powershell
if "%PX_STATUS%"=="ENV" goto :proxy_env_authenticated
call :curl_once --retry 0 --proxy "%~1" --noproxy "" --proxy-%PX_AUTH% -U :
if "%CRC%"=="0" if not "%HTTP%"=="407" (
  set "PX_AUTH_ENDPOINT=%~1"
  set "PX_AUTH_METHOD=%PX_AUTH%"
)
exit /b 0

:proxy_env_authenticated
rem Let curl keep using the effective environment endpoint and its bypass rules.
call :curl_once --retry 0 --proxy-%PX_AUTH% -U :
exit /b 0

:proxy_try_direct
set "PX_ENDPOINT="
call :curl_once --retry 0
if "%CRC%"=="5" exit /b 0
if "%CRC%"=="7" exit /b 0
set "PX_DONE=1"
exit /b 0

:proxy_try_authenticated
call :curl_once --retry 0 --proxy "%~1" --noproxy "" --proxy-%PX_AUTH_METHOD% --proxy-user :
if "%CRC%"=="5" exit /b 0
if "%CRC%"=="7" exit /b 0
set "PX_DONE=1"
exit /b 0

:proxy_powershell
rem Retry with Windows credentials after a proxy challenges the download and curl lacks the requested SSPI method.
set "PX_HELPER=proxy-stage"
call :proxy_script_runner
"%PWSH%" -NoLogo -NoProfile -NonInteractive -Command "%PX_RUNNER%" >"%WORK%\http.txt" 2>"%CURL_ERR%"
set "CRC=%ERRORLEVEL%"
set "PX_HELPER="
set "PX_RUNNER="
set "HTTP=000"
for /f "usebackq tokens=1" %%P in ("%WORK%\http.txt") do set "HTTP=%%P"
exit /b 0

:proxy_message
if "%PX_STATUS%"=="FAILED" (
  set "NEXT=tell the user the message below, word for word; nothing else is needed from them now."
  set "MESSAGE=This computer's proxy configuration could not be loaded. Theodore could not connect to %FETCH_HOST%."
)
if not defined PX_ENDPOINT exit /b 0
set "NEXT=tell the user the message below, word for word; nothing else is needed from them now."
set "MESSAGE=Theodore could not reach %FETCH_HOST% through %PX_ENDPOINT%."
if "%CAUSE%"=="WEB_FILTER" set "MESSAGE=The proxy %PX_ENDPOINT% refused the connection to %FETCH_HOST% or returned a block page. Theodore stopped the request."
if "%CAUSE%"=="PROXY_AUTH" set "MESSAGE=The proxy %PX_ENDPOINT% did not accept this account for %FETCH_HOST% (HTTP 407). Theodore could not complete the request."
if "%CAUSE%"=="TLS_INTERCEPT" set "MESSAGE=This computer could not verify the certificate for %FETCH_HOST% through %PX_ENDPOINT%. Theodore stopped the request."
exit /b 0
rem --- end proxy bootstrap ---

:routed_head
setlocal
set "CURL=%SYS32%\curl.exe"
set "CH_URL=%~1"
call :proxy_route "%CH_URL%"
if "%PX_STATUS%"=="FAILED" exit /b 5
if not defined PX_ROUTE (
  "%CURL%" -q -sS -I --connect-timeout 5 -m 10 -o nul "%CH_URL%"
  exit /b
)
set "WORK=%TEMP%\Theodore-probe-%RANDOM%%RANDOM%"
mkdir "%WORK%" 2>nul || exit /b 23
set "CURL_ARGS=-q -sS -I --connect-timeout 5 -m 10 -o nul"
set "CURL_ERR=%WORK%\curl.err"
set "PX_LIMIT=10"
set "PX_HEAD=1"
call :proxy_carry
rmdir /s /q "%WORK%"
exit /b %CRC%

:curl_host
rem %1 tries, %2 url. CURL_ARGS: curl's options (the URL, -w and the address are added here); CURL_BODY: a body sent on
rem stdin, if any; CURL_ERR: where curl's messages go. Sets HTTP (000 when nothing answered) and CRC (curl's exit status).
rem Theodore's hosts resolve to several addresses, and from some networks one of them does not answer, or completes the
rem TCP connection but never the TLS handshake (or resets it), while another works. curl moves to the next address only
rem when the TCP connection fails: after a handshake that hangs or is reset it gives up (exit 28 or 35), and --retry
rem starts again from the same first address. So, without a proxy, each address is tried in turn (curl --resolve: the
rem name, its SNI and its certificate check stay the host's), 4 s each to connect and finish the handshake; the address
rem that worked is tried first for the rest of this run; when every address only ran out of time (a slow link), the first
rem is tried once more with the caller's own connect timeout. With a proxy (which chooses the address itself), for a loopback
rem test server, or when nslookup lists no address for the name, curl runs as before.
set "REVOKE_TRIED="
set "REVOCATION_ERROR="
set "REVOCATION_UNAVAILABLE="
set "CH_TRIES=%~1"
set "CH_URL=%~2"
call :proxy_route "%CH_URL%"
if "%PX_STATUS%"=="FAILED" (
  set "CRC=5"
  set "HTTP=000"
  exit /b 0
)
if defined PX_ROUTE goto :proxy_carry
if not "%PX_STATUS%"=="DIRECT" goto :curl_direct
if not "%PX_POLICY%"=="WPAD" goto :curl_direct
call :curl_direct
goto :proxy_wpad_retry

:curl_direct
set "CH_HOST="
set "CH_PORT="
set "CH_ADDRS="
set "CH_FIRST="
if /i not "%CH_URL:~0,8%"=="https://" goto :curl_plain
if defined HTTPS_PROXY goto :curl_plain
if defined ALL_PROXY goto :curl_plain
for /f "tokens=1 delims=/" %%H in ("%CH_URL:~8%") do set "CH_HP=%%H"
for /f "tokens=1,2 delims=:" %%H in ("%CH_HP%") do set "CH_HOST=%%H" & set "CH_PORT=%%I"
if not defined CH_PORT set "CH_PORT=443"
if not defined CH_HOST goto :curl_plain
echo %CH_HOST%| "%SYS32%\findstr.exe" /r /x /i "[a-z0-9.-]*" >nul || goto :curl_plain
call :host_addresses "%CH_HOST%"
if not defined CH_ADDRS goto :curl_plain
set "CH_GOOD="
for %%M in (%CH_MEMO%) do for /f "tokens=1,2 delims=#" %%P in ("%%M") do if /i "%%P"=="%CH_HOST%" set "CH_GOOD=%%Q"
set "CH_LIST=%CH_GOOD%"
for %%A in (%CH_ADDRS%) do if /i not "%%A"=="%CH_GOOD%" call set "CH_LIST=%%CH_LIST%% %%A"
set "CH_ROUND=1"
:curl_round
set "CH_DONE="
set "CH_SLOW=1"
for %%A in (%CH_LIST%) do if not defined CH_DONE call :curl_address %%A
if defined REVOCATION_ERROR exit /b 0
if %CH_ROUND% geq %CH_TRIES% goto :curl_slow
rem what --retry retries: 408, 429, 5xx, and no answer at all
set "CH_AGAIN="
if "%HTTP%"=="408" set "CH_AGAIN=1"
if "%HTTP%"=="429" set "CH_AGAIN=1"
if "%HTTP:~0,1%"=="5" set "CH_AGAIN=1"
if "%HTTP%"=="000" for %%C in (7 18 28 35 52 55 56) do if "%CRC%"=="%%C" set "CH_AGAIN=1"
if not defined CH_AGAIN goto :curl_slow
set /a CH_WAIT=CH_ROUND+1
ping -n %CH_WAIT% 127.0.0.1 >nul
set /a CH_ROUND+=1
goto :curl_round
:curl_slow
rem every address only ran out of its 4 s: a slow link (not a dead address), given the caller's own time once
if not defined CH_SLOW exit /b 0
for %%A in (%CH_LIST%) do if not defined CH_FIRST set "CH_FIRST=%%A"
set "CH_R=%CH_FIRST%"
if not "%CH_FIRST::=%"=="%CH_FIRST%" set "CH_R=[%CH_FIRST%]"
call :curl_once --retry 0 --resolve "%CH_HOST%:%CH_PORT%:%CH_R%"
if "%CRC%"=="0" set "CH_MEMO=%CH_MEMO% %CH_HOST%#%CH_FIRST%"
set "CH_FIRST="
exit /b 0
:curl_plain
set /a CH_RETRY=CH_TRIES-1
if "%PX_STATUS%"=="ENV" goto :proxy_env_transfer
call :curl_once --retry %CH_RETRY%
exit /b 0

:curl_address
rem %1 one address. CH_DONE once it answered (and it is remembered); not when it did not connect or finish the handshake.
set "CH_A=%~1"
set "CH_R=%~1"
if not "%CH_A::=%"=="%CH_A%" set "CH_R=[%~1]"
call :curl_once --retry 0 --connect-timeout 4 --resolve "%CH_HOST%:%CH_PORT%:%CH_R%"
if defined REVOCATION_ERROR set "CH_DONE=1"
if defined REVOCATION_ERROR exit /b 0
if not "%CRC%"=="28" set "CH_SLOW="
if not "%CRC%"=="0" if "%HTTP%"=="000" if "%CH_APPC%"=="0.000000" for %%C in (7 28 35 52 55 56) do if "%CRC%"=="%%C" exit /b 0
set "CH_SLOW="
set "CH_DONE=1"
set "CH_MEMO=%CH_MEMO% %CH_HOST%#%CH_A%"
exit /b 0

:curl_once
call :curl_transfer %*
if not "%CRC%"=="35" exit /b 0
call :revocation_error
if not defined REVOCATION_ERROR exit /b 0
if defined REVOKE_TRIED exit /b 0
if not defined REVOKE_SUPPORTED call :revoke_support
if not "%REVOKE_SUPPORTED%"=="1" set "REVOCATION_UNAVAILABLE=revocation"
if defined REVOCATION_UNAVAILABLE exit /b 0
set "REVOKE_TRIED=1"
set "REVOCATION_ERROR="
call :curl_transfer %* --retry 0 --ssl-revoke-best-effort
if "%CRC%"=="35" call :revocation_error
exit /b 0

:revoke_support
set "REVOKE_SUPPORTED=0"
"%CURL%" -q --help all | "%SYS32%\findstr.exe" /l /c:"--ssl-revoke-best-effort" >nul && set "REVOKE_SUPPORTED=1"
exit /b 0

:revocation_error
("%SYS32%\findstr.exe" /i /l /c:"CRYPT_E_NO_REVOCATION_CHECK" /c:"0x80092012" <"%CURL_ERR%") >nul 2>&1 && set "REVOCATION_ERROR=certificate revocation could not be checked (CRYPT_E_NO_REVOCATION_CHECK)"
("%SYS32%\findstr.exe" /i /l /c:"CRYPT_E_REVOCATION_OFFLINE" /c:"0x80092013" <"%CURL_ERR%") >nul 2>&1 && set "REVOCATION_ERROR=the certificate revocation server was offline (CRYPT_E_REVOCATION_OFFLINE)"
exit /b 0

:curl_transfer
set "HTTP=000"
set "CH_APPC="
type nul >"%WORK%\headers.txt"
if defined CURL_BODY goto :curl_transfer_body
"%CURL%" %CURL_ARGS% %* -D "%WORK%\headers.txt" -w "%%{http_code} %%{time_appconnect}\n%%{content_type}\n%%{redirect_url}\n" "%CH_URL%" >"%WORK%\http.txt" 2>"%CURL_ERR%"
set "CRC=%ERRORLEVEL%"
goto :curl_transfer_read
:curl_transfer_body
echo %CURL_BODY%| "%CURL%" %CURL_ARGS% %* --data-binary @- -D "%WORK%\headers.txt" -w "%%{http_code} %%{time_appconnect}\n%%{content_type}\n%%{redirect_url}\n" "%CH_URL%" >"%WORK%\http.txt" 2>"%CURL_ERR%"
set "CRC=%ERRORLEVEL%"
:curl_transfer_read
for /f "usebackq tokens=1,2" %%P in ("%WORK%\http.txt") do if not defined CH_APPC (set "HTTP=%%P" & set "CH_APPC=%%Q")
exit /b 0

:host_addresses
rem %1 host: CH_ADDRS = its addresses, IPv4 first, from the inbox nslookup; empty when it lists none. nslookup's labels
rem are in the system's language, so the answer is found by the name itself: the addresses after the line that names it.
set "CH_V4="
set "CH_V6="
set "CH_IN="
for /f "tokens=1,2" %%P in ('%SYS32%\nslookup.exe %~1 2^>nul') do call :address_line "%~1" "%%P" "%%Q"
set "CH_ADDRS=%CH_V4% %CH_V6%"
if "%CH_ADDRS%"==" " set "CH_ADDRS="
exit /b 0
:address_line
rem %1 host, %2 and %3 the line's first two words
if /i "%~3"=="%~1" set "CH_IN=1" & exit /b 0
if /i "%~3"=="%~1." set "CH_IN=1" & exit /b 0
if not defined CH_IN exit /b 0
call :address_word "%~2"
call :address_word "%~3"
exit /b 0
:address_word
if "%~1"=="" exit /b 0
echo %~1| "%SYS32%\findstr.exe" /r /x "[0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*" >nul && set "CH_V4=%CH_V4% %~1" && exit /b 0
echo %~1| "%SYS32%\findstr.exe" /r /x /i "[0-9a-f:]*:[0-9a-f:]*" >nul && set "CH_V6=%CH_V6% %~1"
exit /b 0

:response_cause
rem Set CAUSE from curl's last response and the downloaded file. Raw response text stays in the work folder.
set "CAUSE=NETWORK"
set "FETCH_HOST="
for /f "tokens=2 delims=/" %%H in ("%CH_URL%") do for /f "tokens=1 delims=:" %%D in ("%%H") do set "FETCH_HOST=%%D"
call :edge_response
if "%HTTP%"=="407" goto :response_proxy
("%SYS32%\findstr.exe" /i /r /c:"CONNECT.*[^0-9:]407[^0-9]" /c:"CONNECT.*[^0-9:]407$" /c:"HTTP code 407 from proxy after CONNECT" <"%CURL_ERR%") >nul 2>&1 && goto :response_proxy
if defined REVOCATION_ERROR set "CAUSE=TLS_INTERCEPT"
if defined REVOCATION_ERROR set "DETAIL=%REVOCATION_ERROR% for %FETCH_HOST%"
if defined REVOCATION_ERROR exit /b 0
for %%C in (51 60 83 90 91) do if "%CRC%"=="%%C" set "CAUSE=TLS_INTERCEPT"
if not "%CRC%"=="0" "%SYS32%\findstr.exe" /i /l /c:"SEC_E_UNTRUSTED_ROOT" /c:"CERT_E_UNTRUSTEDROOT" /c:"unable to get local issuer certificate" /c:"self signed certificate in certificate chain" <"%CURL_ERR%" >nul 2>&1 && set "CAUSE=TLS_INTERCEPT"
if "%CRC%"=="23" set "CAUSE=DISK"
if defined EDGE_RESPONSE exit /b 0
if "%~2"=="activation" if "%HTTP%"=="403" exit /b 0
if "%HTTP:~0,1%"=="3" call :check_redirect
if "%CAUSE%"=="WEB_FILTER" exit /b 0
("%SYS32%\findstr.exe" /i /b /l /c:"text/html" <"%WORK%\http.txt") >nul 2>&1 && goto :response_filter
call :html_prefix "%~1"
if not errorlevel 1 goto :response_filter
exit /b 0
:response_proxy
set "CAUSE=PROXY_AUTH"
exit /b 0
:edge_response
rem Consider only the final response, after any CONNECT, informational response or retry.
set "EDGE_RESPONSE="
set "LAST_RESPONSE=0"
for /f "tokens=1 delims=:" %%N in ('^(%SYS32%\findstr.exe /i /l /b /n /c:"HTTP/" ^<"%WORK%\headers.txt"^) 2^>nul') do set "LAST_RESPONSE=%%N"
for /f "tokens=1 delims=:" %%N in ('^(%SYS32%\findstr.exe /i /l /b /n /c:"CF-RAY:" ^<"%WORK%\headers.txt"^) 2^>nul') do if %%N GTR %LAST_RESPONSE% set "EDGE_RESPONSE=1"
exit /b 0
:check_redirect
rem Curl resolved a relative Location to an absolute URL. Filter the metadata without expanding the URL in cmd.
("%SYS32%\findstr.exe" /i /b /r /c:"https*://" <"%WORK%\http.txt") | "%SYS32%\findstr.exe" /i /b /v /r /c:"https*://%FETCH_HOST:.=\.%/" /c:"https*://%FETCH_HOST:.=\.%:[0-9][0-9]*/" /c:"https*://theodoreand\.ai/" /c:"https*://[a-z0-9.-]*\.theodoreand\.ai/" >nul
if not errorlevel 1 goto :response_filter
exit /b 0
:response_filter
set "CAUSE=WEB_FILTER"
set "DETAIL=unexpected response or redirect from %FETCH_HOST%"
exit /b 0

:html_prefix
rem Copy only the first nonblank line in the bounded prefix. Match the doctype with delayed expansion disabled.
setlocal DisableDelayedExpansion
if not exist "%~1" (endlocal & exit /b 1)
<"%~1" >"%~1.prefix" call :copy_html_prefix
("%SYS32%\findstr.exe" /i /b /r /c:"<!doctype[ 	][ 	]*html" /c:"<html" <"%~1.prefix") >nul 2>&1
set "HTML_RC=%ERRORLEVEL%"
del /q "%~1.prefix" >nul 2>&1
endlocal & exit /b %HTML_RC%

:copy_html_prefix
setlocal EnableDelayedExpansion
for /l %%N in (1,1,8) do (
  set "LINE="
  set /p "LINE="
  if defined LINE call :trim_html_prefix
  if defined LINE goto :write_html_prefix
)
endlocal & exit /b 1
:write_html_prefix
echo(!LINE!
endlocal & exit /b 0
:trim_html_prefix
if "!LINE:~0,1!"==" " goto :strip_html_space
if "!LINE:~0,1!"=="	" goto :strip_html_space
exit /b 0
:strip_html_space
set "LINE=!LINE:~1!"
goto :trim_html_prefix

:fetch
rem %1 url, %2 destination. Errorlevel 0 on success; otherwise CAUSE and DETAIL are set. Every route speaks HTTPS only
rem (plain HTTP only to a loopback test server), follows no redirect and gives up on a stalled transfer.
set "CAUSE=NETWORK"
set "DETAIL=no download tool worked"
set "HTTP=000"
set "PROTO==https"
set "FURL=%~1"
if /i "%FURL:~0,17%"=="http://127.0.0.1:" set "PROTO==https,http"
if not exist "%SYS32%\curl.exe" goto :fetch_powershell
rem Every address of Theodore's hosts is tried (:curl_host, the installer's own code: install\install.cmd).
set "CURL=%SYS32%\curl.exe"
set "WORK=%B%"
set "CURL_BODY="
set "CURL_ARGS=-q -sS --proto %PROTO% --connect-timeout 20 --speed-limit 1024 --speed-time 60 -m 1800 -o "%~2""
set "CURL_ERR=%B%\fetch.err"
set "PX_OUT=%~2"
set "PX_LIMIT=1800"
type nul >"%B%\fetch.err"
call :curl_host 3 "%~1"
set "RC=%CRC%"
set "DETAIL=curl exit %RC%, HTTP %HTTP%"
if defined PX_ENDPOINT set "DETAIL=%DETAIL%, via %PX_ENDPOINT%"
call :response_cause "%~2"
if "%CAUSE%"=="WEB_FILTER" goto :fetch_delete
if "%CAUSE%"=="NETWORK" if not defined EDGE_RESPONSE if not defined THEODORE_EPHEMERAL "%SYS32%\findstr.exe" /i /r /c:"CONNECT.*[^0-9:]403" /c:"HTTP code 403 from proxy after CONNECT" <"%CURL_ERR%" >nul 2>&1 && goto :fetch_filter
if "%CAUSE%"=="TLS_INTERCEPT" goto :fetch_delete
if "%CAUSE%"=="DISK" goto :fetch_delete
if "%RC%"=="0" if "%HTTP%"=="200" exit /b 0
if "%HTTP:~0,1%"=="3" goto :fetch_redirect
rem A TLS failure is named before any route ends here (a DIRECT route skipped it: rig proof, 5 Dec 2026).
if "%RC%"=="35" set "CAUSE=TLS_INTERCEPT"
if defined PX_ENDPOINT goto :fetch_delete
if "%PX_STATUS%"=="FAILED" goto :fetch_delete
if "%PX_STATUS%"=="ENV" goto :fetch_delete
if "%PX_STATUS%"=="DIRECT" goto :fetch_delete
if "%CAUSE%"=="PROXY_AUTH" goto :fetch_delete
del /q "%~2" >nul 2>&1
:fetch_powershell
rem Second try: Windows' own HTTP stack with the signed-in user's proxy credentials. -ProxyUseDefaultCredentials needs
rem -Proxy, so the system proxy for this URL is named, unless the URL bypasses it. No redirect (MaximumRedirection 0).
set "PWSH=%SYS32%\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%PWSH%" goto :fetch_bits
"%PWSH%" -NoProfile -NonInteractive -Command "$ProgressPreference='SilentlyContinue'; try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; $u = [Uri]$env:THEODORE_FETCH_URL; $p = [Net.WebRequest]::GetSystemWebProxy(); $a = @{ UseBasicParsing = $true; TimeoutSec = 120; MaximumRedirection = 0; Uri = $u; OutFile = $env:THEODORE_FETCH_OUT }; if (-not $p.IsBypassed($u)) { $a.Proxy = $p.GetProxy($u); $a.ProxyUseDefaultCredentials = $true }; Invoke-WebRequest @a; exit 0 } catch { $r = $_.Exception.Response; if ($r) { if ($null -ne $r.Headers['CF-RAY']) { exit 1 }; $location = $r.Headers['Location']; if ($r.ContentType -match '^text/html(?:;|$)' -and [int]$r.StatusCode -ne 407) { exit 68 }; if ($location -and [int]$r.StatusCode -ge 300 -and [int]$r.StatusCode -lt 400) { $target = [Uri]::new($u, $location); if ($target.Host -ne $u.Host -and $target.Host -notmatch '(^|\.)theodoreand\.ai$') { exit 68 } } }; exit 1 }" >nul 2>&1
set "PS_RC=%ERRORLEVEL%"
if "%PS_RC%"=="68" goto :fetch_filter
if "%PS_RC%"=="0" if exist "%~2" exit /b 0
del /q "%~2" >nul 2>&1
rem PowerShell failed too. Only a proxy that wants a sign-in is worth BITS (its own proxy handling); for anything
rem else BITS would add a minute of retries to a failure that is already known.
if not "%CAUSE%"=="PROXY_AUTH" exit /b 1
:fetch_bits
rem The Background Intelligent Transfer Service. BITS retries a transient error for days, so the job gets 30 seconds
rem without progress and 2 minutes in all, then is cancelled. Redirects are refused (BG_HTTP_REDIRECT_POLICY_DISALLOW).
if not exist "%SYS32%\bitsadmin.exe" exit /b 1
set "BJ=theodore-setup-%RANDOM%%RANDOM%"
"%SYS32%\bitsadmin.exe" /create /download %BJ% >nul 2>&1 || exit /b 1
"%SYS32%\bitsadmin.exe" /addfile %BJ% "%~1" "%~2" >nul 2>&1
"%SYS32%\bitsadmin.exe" /setsecurityflags %BJ% 0x0200 >nul 2>&1
"%SYS32%\bitsadmin.exe" /setnoprogresstimeout %BJ% 30 >nul 2>&1
"%SYS32%\bitsadmin.exe" /setpriority %BJ% FOREGROUND >nul 2>&1
"%SYS32%\bitsadmin.exe" /resume %BJ% >nul 2>&1
set /a BITS_LEFT=120
:bits_wait
set "BSTATE="
for /f "delims=" %%S in ('%SYS32%\bitsadmin.exe /rawreturn /getstate %BJ% 2^>nul') do set "BSTATE=%%S"
if /i "%BSTATE%"=="TRANSFERRED" goto :bits_done
if /i "%BSTATE%"=="ERROR" goto :bits_cancel
if /i "%BSTATE%"=="CANCELLED" goto :bits_cancel
if not defined BSTATE goto :bits_cancel
set /a BITS_LEFT-=1
if %BITS_LEFT% LEQ 0 goto :bits_cancel
"%SYS32%\ping.exe" -n 2 127.0.0.1 >nul 2>&1
goto :bits_wait
:bits_done
"%SYS32%\bitsadmin.exe" /complete %BJ% >nul 2>&1
if exist "%~2" goto :fetch_check_body
exit /b 1
:bits_cancel
"%SYS32%\bitsadmin.exe" /cancel %BJ% >nul 2>&1
exit /b 1
:fetch_check_body
call :html_prefix "%~2"
if errorlevel 1 exit /b 0
:fetch_filter
for /f "tokens=2 delims=/" %%H in ("%FURL%") do for /f "tokens=1 delims=:" %%D in ("%%H") do set "FETCH_HOST=%%D"
call :response_filter
goto :fetch_delete
:fetch_redirect
set "DETAIL=the server answered with a redirect, which is not followed (HTTP %HTTP%)"
:fetch_delete
del /q "%~2" >nul 2>&1
exit /b 1

:fail
rem Write the cause, detail and (for a network diagnosis) the host and revocation marker.
>"%B%\failed" echo %~1
>>"%B%\failed" echo %DETAIL%
if defined PX_ENDPOINT goto :fail_proxy
if "%PX_STATUS%"=="FAILED" goto :fail_proxy
if "%~1"=="PROXY_AUTH" >>"%B%\failed" echo %FETCH_HOST%
if "%~1"=="WEB_FILTER" >>"%B%\failed" echo %FETCH_HOST%
if "%~1"=="TLS_INTERCEPT" >>"%B%\failed" echo %FETCH_HOST% %REVOCATION_UNAVAILABLE%
goto :fail_finish
:fail_proxy
if defined PX_ENDPOINT >>"%B%\failed" echo %FETCH_HOST% PROXY %PX_ENDPOINT%
if "%PX_STATUS%"=="FAILED" >>"%B%\failed" echo %FETCH_HOST% FAILED
:fail_finish
del /q "%B%\phase" "%B%\fetch.err" "%B%\http.txt" "%B%\headers.txt" >nul 2>&1
exit /b 1

:stop_cleanup
rem The marker goes, then this waits for .theodore-cleanup-safe: the cleanup writes it only where nothing it does can
rem touch what an installation writes, and looks for the marker before each such step, so from then on it stops before
rem touching anything (the same as install.cmd). At most a minute, then on in any case; CLEANUP_BUSY then lets a
rem failure to write say what it most likely is (the job started by PowerShell or in the foreground inherits it).
set /a CLEANUP_WAITED=0
del /f /q "%HOME_DIR%\.theodore-uninstalling" >nul 2>&1
:stop_cleanup_wait
if exist "%HOME_DIR%\.theodore-cleanup-safe" goto :stop_cleanup_done
if %CLEANUP_WAITED% GEQ 60 set "CLEANUP_BUSY=1"
if %CLEANUP_WAITED% GEQ 60 goto :stop_cleanup_done
"%SYS32%\ping.exe" -n 2 127.0.0.1 >nul 2>&1
set /a CLEANUP_WAITED+=1
goto :stop_cleanup_wait
:stop_cleanup_done
del /f /q "%HOME_DIR%\.theodore-cleanup-safe" >nul 2>&1
exit /b 0

:bootstrap_entry
rem Started by WMI the job has the user's default environment, not the caller's: the home comes as an argument.
if not "%~2"=="" set "HOME_DIR=%~f2"
if not "%~2"=="" set "B=%~f2\state\bootstrap"
if not "%~2"=="" if exist "%~f2\bin\theodore.cmd" set "LAUNCHER=%~f2\bin\theodore.cmd"
if not exist "%B%" mkdir "%B%" 2>nul
if not exist "%B%" exit /b 1
if not exist "%HOME_DIR%\logs" mkdir "%HOME_DIR%\logs" 2>nul
rem The job writes its own log: it is started with no output of its caller's.
call :bootstrap_main >>"%HOME_DIR%\logs\bootstrap.log" 2>&1
exit /b %ERRORLEVEL%
:bootstrap_main
set "ARCH=x64"
call :bootstrap_job 9>"%B%\job.lock"
if errorlevel 1 exit /b 1
del /q "%B%\job.lock" >nul 2>&1
rem Stage 2 (the rest of the runtime, checked against the signed manifest) is the client's job.
call :check_ready
if not defined READY exit /b 1
set "THEODORE_HOME=%HOME_DIR%"
set "THEODORE_LAUNCHER=%LAUNCHER%"
"%PY%" -I "%HOME_DIR%\client\%CV%" setup --job & call exit /b %%ERRORLEVEL%%

:bootstrap_job
for %%D in (staging runtime client logs) do if not exist "%HOME_DIR%\%%D" mkdir "%HOME_DIR%\%%D" 2>nul
if defined MY_API if not exist "%HOME_DIR%\state\environment" (>"%HOME_DIR%\state\environment" echo %MY_API%)
del /q "%B%\failed" >nul 2>&1
call :jget stage1_python_win32_%ARCH%_url "%CONF%"
set "PY_URL=%JV%"
call :jget stage1_python_win32_%ARCH%_sha256 "%CONF%"
set "PY_SHA=%JV%"
call :jget stage1_runtime_id "%CONF%"
set "S_RT=%JV%"
call :jget stage1_client_version "%CONF%"
set "S_CV=%JV%"
call :jget stage1_client_url "%CONF%"
set "C_URL=%JV%"
call :jget stage1_client_sha256 "%CONF%"
set "C_SHA=%JV%"
set "DETAIL=launcher.json has no stage-1 entry for win32-%ARCH%"
if not defined PY_URL goto :job_internal
if not defined PY_SHA goto :job_internal
if not defined S_RT goto :job_internal
if not defined S_CV goto :job_internal
if not defined C_URL goto :job_internal
if not defined C_SHA goto :job_internal
set "RT_DIR=%HOME_DIR%\runtime\%S_RT%"
set "PY_TAR=%HOME_DIR%\staging\stage1-python.tar.gz"
set "C_TAR=%HOME_DIR%\staging\stage1-client.tar"
if exist "%RT_DIR%\python\python.exe" goto :job_client
>"%B%\phase" echo download
set "THEODORE_FETCH_URL=%PY_URL%"
set "THEODORE_FETCH_OUT=%PY_TAR%"
set "WHAT=the Python runtime"
call :fetch "%PY_URL%" "%PY_TAR%"
if errorlevel 1 goto :job_fail_cause
>"%B%\phase" echo verify
call :sha256 "%PY_TAR%"
set "DETAIL=the Python runtime did not match its pinned checksum"
if /i not "%HASH%"=="%PY_SHA%" del /q "%PY_TAR%" >nul 2>&1
if /i not "%HASH%"=="%PY_SHA%" goto :job_hash
>"%B%\phase" echo unpack
if exist "%RT_DIR%.stage1" rmdir /s /q "%RT_DIR%.stage1" >nul 2>&1
mkdir "%RT_DIR%.stage1" 2>nul
if not exist "%RT_DIR%\.parts" mkdir "%RT_DIR%\.parts" 2>nul
set "DETAIL=the Python runtime could not be unpacked into the runtime folder"
"%SYS32%\tar.exe" -xzf "%PY_TAR%" -C "%RT_DIR%.stage1" 2>>"%B%\fetch.err"
if errorlevel 1 goto :job_disk
if exist "%RT_DIR%\python" rmdir /s /q "%RT_DIR%\python" >nul 2>&1
move /y "%RT_DIR%.stage1\python" "%RT_DIR%\python" >nul 2>&1
if not exist "%RT_DIR%\python\python.exe" goto :job_disk
>"%RT_DIR%\.parts\python" echo %PY_SHA%
rmdir /s /q "%RT_DIR%.stage1" >nul 2>&1
del /q "%PY_TAR%" >nul 2>&1
:job_client
if exist "%HOME_DIR%\client\%S_CV%\__main__.py" goto :job_pointers
>"%B%\phase" echo client
set "THEODORE_FETCH_URL=%C_URL%"
set "THEODORE_FETCH_OUT=%C_TAR%"
set "WHAT=the Theodore client"
call :fetch "%C_URL%" "%C_TAR%"
if errorlevel 1 goto :job_fail_cause
call :sha256 "%C_TAR%"
set "DETAIL=the Theodore client did not match its pinned checksum"
if /i not "%HASH%"=="%C_SHA%" del /q "%C_TAR%" >nul 2>&1
if /i not "%HASH%"=="%C_SHA%" goto :job_hash
if exist "%HOME_DIR%\client\%S_CV%.partial" rmdir /s /q "%HOME_DIR%\client\%S_CV%.partial" >nul 2>&1
mkdir "%HOME_DIR%\client\%S_CV%.partial" 2>nul
set "DETAIL=the Theodore client could not be unpacked into the client folder"
"%SYS32%\tar.exe" -xf "%C_TAR%" -C "%HOME_DIR%\client\%S_CV%.partial" 2>>"%B%\fetch.err"
if errorlevel 1 goto :job_disk
if exist "%HOME_DIR%\client\%S_CV%" rmdir /s /q "%HOME_DIR%\client\%S_CV%" >nul 2>&1
move /y "%HOME_DIR%\client\%S_CV%.partial\%S_CV%" "%HOME_DIR%\client\%S_CV%" >nul 2>&1
if not exist "%HOME_DIR%\client\%S_CV%\__main__.py" goto :job_disk
rmdir /s /q "%HOME_DIR%\client\%S_CV%.partial" >nul 2>&1
del /q "%C_TAR%" >nul 2>&1
:job_pointers
if not exist "%HOME_DIR%\runtime\current.txt" >"%HOME_DIR%\runtime\current.txt" echo %S_RT%
if not exist "%HOME_DIR%\client\current.txt" >"%HOME_DIR%\client\current.txt" echo %S_CV%
del /q "%B%\phase" "%B%\fetch.err" "%B%\http.txt" "%B%\headers.txt" >nul 2>&1
exit /b 0
:job_internal
call :fail INTERNAL
exit /b 1
:job_fail_cause
rem In a .cmd file SET resets ERRORLEVEL, so the cause is decided by labels, never by a second errorlevel test.
set "DETAIL=%WHAT% could not be downloaded, %DETAIL%"
call :fail %CAUSE%
exit /b 1
:job_hash
call :fail HASH_MISMATCH
exit /b 1
:job_disk
if defined CLEANUP_BUSY call :fail UNINSTALLING
if not defined CLEANUP_BUSY call :fail DISK
exit /b 1

rem =====================================================================================================================
rem Statuses (three lines each, then the exit code)
rem =====================================================================================================================

:no_home
echo THEODORE INTERNAL: neither THEODORE_HOME nor USERPROFILE is set.
echo NEXT: set THEODORE_HOME to a folder the user can write to and run the same command again.
echo TELL THE USER: Theodore could not find your user folder.
exit /b 78

:no_keys
echo THEODORE INTERNAL: this copy of the Theodore plugin carries no release signing key (launcher.json has only the placeholder key), so it cannot trust any download.
echo NEXT: do not retry. Tell the user to install Theodore from https://theodoreand.ai/install; this copy is an unstamped development build.
echo TELL THE USER: This copy of Theodore was built without its security keys and cannot be used. Please install it again from theodoreand.ai/install.
exit /b 78

:foreign_home
set "THEODORE_PATH_LINE=THEODORE USAGE: this Theodore folder ("%%HOME_DIR%%") belongs to the Theodore service at %%HOME_API%%, but this launcher is stamped for %%MY_API%%; a folder is never shared between two services."
call :print_path_line
set "THEODORE_PATH_LINE=NEXT: do not retry. Tell the user: to use this build, set THEODORE_HOME to a separate folder for it and run the same command again, or first remove the other installation with: "%%HOME_DIR%%\bin\theodore.cmd" uninstall"
call :print_path_line
set "THEODORE_PATH_LINE=TELL THE USER: Theodore found an installation for another Theodore service (%%HOME_API%%) in "%%HOME_DIR%%". To use this one, give it its own folder (THEODORE_HOME) or uninstall the other first."
call :print_path_line
exit /b 64

:no_conf
echo THEODORE INTERNAL: launcher.json is missing beside the launcher.
echo NEXT: reinstall the Theodore plugin, then run the same command again.
echo TELL THE USER: Theodore's plugin files are incomplete; it needs to be reinstalled.
exit /b 78

:unsupported
echo THEODORE UNSUPPORTED_PLATFORM: Theodore's engine has no build for this Windows (%PROCESSOR_ARCHITECTURE%); it needs 64-bit Windows 10 version 1803 or later.
echo NEXT: do not retry. Use the deck-design skill with the host's own slide tools, or the Theodore connector if one is connected.
echo TELL THE USER: Theodore's PowerPoint engine does not run on this kind of computer yet (it supports macOS, Windows x64 and Linux x64 or arm64 with glibc).
exit /b 69

:not_writable
if defined CLEANUP_BUSY goto :cleanup_busy
setlocal EnableDelayedExpansion
set "THEODORE_PATH_LINE=THEODORE SETUP_FAILED: cause DISK: %%HOME_DIR%% is not writable."
call :print_path_line
set "THEODORE_PATH_LINE=NEXT: make %%HOME_DIR%% writable (or set THEODORE_HOME to a writable folder), then run the same command again."
call :print_path_line
echo TELL THE USER: Theodore could not create its folder. It may be protected.
exit /b 68

:connector_required
echo THEODORE CONNECTOR_REQUIRED: this environment cannot reach Theodore's download host and does not keep files between sessions.
echo NEXT: call the Theodore connector's guide tool instead (skill deck-design). If no Theodore connector is available, say so; do not retry this command here.
echo TELL THE USER: In this environment Theodore works through its connector. You can connect it at Customize ^> Plugins ^> Theodore ^> Connectors.
exit /b 74

:progress_status
set "PHASE=starting"
if exist "%B%\phase" set /p PHASE=<"%B%\phase"
call :jget stage1_python_win32_%ARCH%_size "%CONF%"
set /a TOTAL_K=JV/1024
set /a HAVE_K=0
for %%S in ("%HOME_DIR%\staging\stage1-python.tar.gz") do if exist "%%~S" set /a HAVE_K=%%~zS/1024
set /a PCT=0
if %TOTAL_K% GTR 0 set /a PCT=HAVE_K*100/TOTAL_K
if %PCT% GTR 99 set /a PCT=99
if /i "%PHASE%"=="verify" set /a PCT=99
if /i "%PHASE%"=="unpack" set /a PCT=99
if /i "%PHASE%"=="client" set /a PCT=99
echo THEODORE SETUP_IN_PROGRESS: Theodore is downloading its runtime (first use on this computer, about 100 to 130 MB in all before the first deck); the first part is at %PCT%%% (%PHASE%).
echo NEXT: run the same command again in 20 seconds. Do not use another slide tool meanwhile.
echo TELL THE USER: Theodore is setting itself up for the first time. This takes a few minutes; I will continue when it is ready.
if defined THEODORE_STATUS_CODES exit /b 67
exit /b 0

:failed_status
set "F_CAUSE="
set "F_DETAIL="
set "F_HOST="
set "F_REVOCATION="
set "PX_ENDPOINT="
set "PX_STATUS="
set /p F_CAUSE=<"%B%\failed"
for /f "usebackq skip=1 delims=" %%L in ("%B%\failed") do if not defined F_DETAIL set "F_DETAIL=%%L"
for /f "usebackq skip=2 tokens=1,2,3" %%H in ("%B%\failed") do (
  set "F_HOST=%%H"
  set "F_REVOCATION=%%I"
  if "%%I"=="FAILED" set "PX_STATUS=FAILED"
  if "%%I"=="PROXY" set "PX_ENDPOINT=%%J"
)
del /q "%B%\failed" >nul 2>&1
if defined PX_ENDPOINT goto :failed_known_proxy
if "%PX_STATUS%"=="FAILED" goto :failed_known_proxy
if /i "%F_CAUSE%"=="NETWORK" goto :failed_network
if /i "%F_CAUSE%"=="WEB_FILTER" goto :failed_filter
if /i "%F_CAUSE%"=="TLS_INTERCEPT" goto :failed_tls
if /i "%F_CAUSE%"=="PROXY_AUTH" goto :failed_proxy
if /i "%F_CAUSE%"=="DISK" goto :failed_disk
if /i "%F_CAUSE%"=="UNINSTALLING" goto :cleanup_busy
if /i "%F_CAUSE%"=="HASH_MISMATCH" goto :failed_hash
echo THEODORE INTERNAL: setup failed: %F_DETAIL%
echo NEXT: reinstall the Theodore plugin, then run the same command again.
echo TELL THE USER: Theodore's setup hit an internal error.
exit /b 78
:failed_network
echo THEODORE SETUP_FAILED: cause NETWORK: %F_DETAIL%.
echo NEXT: check the internet connection, then run the same command again.
echo TELL THE USER: Theodore could not download its files. Please check the internet connection.
exit /b 68
:failed_filter
if not defined F_HOST call :failed_host
echo THEODORE SETUP_FAILED: cause WEB_FILTER: %F_DETAIL%.
echo NEXT: %FILTER_NEXT%
echo TELL THE USER: Your company's network blocks Theodore on this computer. %FILTER_FALLBACK%
exit /b 68
:failed_tls
if not defined F_HOST call :failed_host
echo THEODORE SETUP_FAILED: cause TLS_INTERCEPT: %F_DETAIL%.
echo NEXT: tell the user the message below, word for word; nothing else is needed from them now.
if "%F_REVOCATION%"=="revocation" goto :failed_revocation
echo TELL THE USER: Your company's network inspects secure connections to %F_HOST% with a certificate this computer does not trust, so Theodore stopped rather than connect insecurely. The steps for your company's administrators are at %IT_URL%.
exit /b 68
:failed_revocation
echo TELL THE USER: This computer cannot check the revocation of the certificate your company's network uses for %F_HOST%, so Theodore stopped rather than connect insecurely. The steps for your company's administrators are at %IT_URL%.
exit /b 68
:failed_host
call :jget stage1_client_url "%CONF%"
for /f "tokens=2 delims=/" %%H in ("%JV%") do for /f "tokens=1 delims=:" %%D in ("%%H") do set "F_HOST=%%D"
exit /b 0
:failed_proxy
if not defined F_HOST call :failed_host
echo THEODORE SETUP_FAILED: cause PROXY_AUTH: %F_DETAIL%.
echo NEXT: tell the user the message below, word for word; nothing else is needed from them now.
echo TELL THE USER: The network proxy did not accept this account for %F_HOST% (HTTP 407).
exit /b 68
:failed_known_proxy
set "FETCH_HOST=%F_HOST%"
set "CAUSE=%F_CAUSE%"
call :proxy_message
if /i "%F_CAUSE%"=="WEB_FILTER" set "MESSAGE=%MESSAGE% %FILTER_FALLBACK%"
if /i "%F_CAUSE%"=="WEB_FILTER" set "NEXT=%FILTER_NEXT%"
echo THEODORE SETUP_FAILED: cause %F_CAUSE%: %F_DETAIL%.
echo NEXT: %NEXT%
echo TELL THE USER: %MESSAGE%
exit /b 68
:cleanup_busy
rem The uninstall's cleanup did not answer within a minute of this command stopping it: what could not be written is
rem most likely still being removed, not a full or protected disk.
setlocal EnableDelayedExpansion
set "THEODORE_PATH_LINE=THEODORE RETRY: an uninstall that ran just before is still removing Theodore's previous files in %%HOME_DIR%%, so Theodore could not set itself up there yet."
call :print_path_line
echo NEXT: run the same command again in a minute.
echo TELL THE USER: Theodore is still finishing the removal of its previous installation; I will try again in a minute.
exit /b 75
:failed_disk
echo THEODORE SETUP_FAILED: cause DISK: %F_DETAIL%.
echo NEXT: free disk space or make Theodore's folder writable, then run the same command again.
echo TELL THE USER: Theodore could not write its files. The disk may be full or the folder protected.
exit /b 68
:failed_hash
echo THEODORE SETUP_FAILED: cause HASH_MISMATCH: %F_DETAIL%.
echo NEXT: run the same command again. If it fails twice, stop and tell the user to write to support@theodoreand.ai.
echo TELL THE USER: A Theodore download arrived damaged. I am trying again.
exit /b 68

:unreg
rem %1 a name for the message, then the command. A failure other than "there was nothing to remove" is residue.
set "UNAME=%~1"
shift
call %1 %2 %3 %4 %5 >"%UOUT%" 2>&1 && exit /b 0
("%SYS32%\findstr.exe" /i /c:"not found" /c:"not installed" /c:"no such" /c:"does not exist" /c:"unknown plugin" /c:"unknown marketplace" /c:"not registered" <"%UOUT%") >nul 2>&1 && exit /b 0
set "LEFT=%LEFT%; the %UNAME% registration"
exit /b 0

:codex_unreg
rem As the client does (commands._unregister_hosts), by what this Codex's own help offers: before 0.131 Codex has no
rem `plugin remove`, so its plugin table and copy are taken out of its files (the table only as Codex's install wrote
rem it), and its marketplace goes by `plugin marketplace remove` where Codex has that (0.122 on). Before 0.122 Codex
rem answers `codex plugin ...` with its top help (it takes the word for a prompt): nothing of Theodore's is there. A help
rem that cannot be read (no "Usage: codex") keeps the commands.
set "CHELP=%TEMP%\theodore-codex-help-%RANDOM%%RANDOM%.txt"
call "%%CODEX_CMD%%" plugin --help <nul >"%CHELP%" 2>&1
set "CX_HELP="
set "CX_REMOVE="
set "CX_MARKET="
("%SYS32%\findstr.exe" /i /r /c:"^ *usage: *codex" <"%CHELP%") >nul 2>&1 && set "CX_HELP=1"
("%SYS32%\findstr.exe" /r /c:"^  *remove " <"%CHELP%") >nul 2>&1 && set "CX_REMOVE=1"
("%SYS32%\findstr.exe" /i /r /c:"^ *usage: *codex.*plugin" <"%CHELP%") >nul 2>&1 && ("%SYS32%\findstr.exe" /r /c:"^  *marketplace " <"%CHELP%") >nul 2>&1 && set "CX_MARKET=1"
del /q "%CHELP%" >nul 2>&1
if not defined CX_HELP goto :codex_unreg_commands
if defined CX_REMOVE goto :codex_unreg_commands
if not defined KEEP_CODEX_PLUGIN call :codex_files
if defined CX_MARKET if not defined KEEP_CODEX_MARKET call :unreg codex "%CODEX_CMD%" plugin marketplace remove theodore
goto :codex_unreg_done
:codex_unreg_commands
if not defined KEEP_CODEX_PLUGIN call :unreg codex "%CODEX_CMD%" plugin remove theodore@theodore
if not defined KEEP_CODEX_MARKET call :unreg codex "%CODEX_CMD%" plugin marketplace remove theodore
:codex_unreg_done
rem What Codex keeps after it and that holds nothing: its plugin cache folders for Theodore (rmdir takes only empty ones).
set "CX_DIR=%CODEX_HOME%"
if not defined CX_DIR set "CX_DIR=%USERPROFILE%\.codex"
rmdir "%CX_DIR%\plugins\cache\theodore\theodore" >nul 2>&1
rmdir "%CX_DIR%\plugins\cache\theodore" >nul 2>&1
exit /b 0

:codex_files
rem Codex's plugin table as its install wrote it ([plugins."theodore@theodore"], enabled = true; anything else in it and
rem the table is named as left) and Codex's copy of the plugin. The rest of config.toml is written back byte for byte.
set "CX_DIR=%CODEX_HOME%"
if not defined CX_DIR set "CX_DIR=%USERPROFILE%\.codex"
if exist "%CX_DIR%\plugins\cache\theodore" rmdir /s /q "%CX_DIR%\plugins\cache\theodore" >nul 2>&1
if not exist "%CX_DIR%\config.toml" exit /b 0
set "PWSH=%SYS32%\WindowsPowerShell\v1.0\powershell.exe"
if not exist "%PWSH%" goto :codex_files_left
"%PWSH%" -NoProfile -NonInteractive -Command "$f = Join-Path $env:CX_DIR 'config.toml'; $h = '[plugins.' + [char]34 + 'theodore@theodore' + [char]34 + ']'; $lines = [IO.File]::ReadAllText($f) -split '(?<=\n)'; $i = -1; for ($k = 0; $k -lt $lines.Count; $k++) { if ($lines[$k].Trim() -eq $h) { $i = $k; break } }; if ($i -lt 0) { exit 0 }; $j = $i + 1; while ($j -lt $lines.Count -and -not $lines[$j].TrimStart().StartsWith('[')) { $j++ }; $body = ''; if ($j -gt $i + 1) { $body = (@($lines[($i + 1)..($j - 1)] | Where-Object { $_.Trim() }) | ForEach-Object { $_.Trim() -replace ' ', '' }) -join ';' }; if ($body -ne 'enabled=true') { exit 3 }; $kept = @(); if ($i -gt 0) { $kept += $lines[0..($i - 1)] }; if ($j -lt $lines.Count) { $kept += $lines[$j..($lines.Count - 1)] }; [IO.File]::WriteAllText($f, ($kept -join ''), (New-Object Text.UTF8Encoding($false))); exit 0" <nul >nul 2>&1
if errorlevel 1 goto :codex_files_left
exit /b 0
:codex_files_left
set "LEFT=%LEFT%; the plugins.theodore@theodore table in %CX_DIR%\config.toml (not as Theodore's registration wrote it, so it was left as it is)"
exit /b 0

:host_cmd
rem %1 claude or codex: its command on PATH, else the path recorded at registration, else where its installer puts it.
rem Result in HC.
set "HC="
for /f "delims=" %%P in ('%SYS32%\where.exe %1 2^>nul') do if not defined HC set "HC=%%P"
if defined HC exit /b 0
set "JV="
if exist "%REC%" call :jget %1_path "%REC%"
if defined JV set "JV=%JV:\\=\%"
if defined JV if exist "%JV%" set "HC=%JV%"
if defined HC exit /b 0
for %%C in ("%USERPROFILE%\.local\bin\%1.exe" "%APPDATA%\npm\%1.cmd" "%LOCALAPPDATA%\Microsoft\WinGet\Links\%1.exe") do if not defined HC if exist "%%~C" set "HC=%%~C"
exit /b 0

:uninstall_bare
rem Theodore's Python is not there: do what the client's uninstall does, as far as batch can, and say exactly what is
rem left. The DPAPI credential is a file in state\, which goes with the folders.
set "LEFT="
set "UOUT=%TEMP%\theodore-uninstall-%RANDOM%%RANDOM%.txt"
rem A registration or marketplace that was there before Theodore's own (the record says so) is not Theodore's to remove.
set "REC=%HOME_DIR%\state\host-settings.json"
set "KEEP_CLAUDE_PLUGIN="
set "KEEP_CODEX_PLUGIN="
set "KEEP_CLAUDE_MARKET="
set "KEEP_CODEX_MARKET="
set "NOTES="
if exist "%REC%" "%SYS32%\findstr.exe" /c:"\"claude_registered\": false" <"%REC%" >nul 2>&1 && set "KEEP_CLAUDE_PLUGIN=1"
if exist "%REC%" "%SYS32%\findstr.exe" /c:"\"codex_registered\": false" <"%REC%" >nul 2>&1 && set "KEEP_CODEX_PLUGIN=1"
if exist "%REC%" "%SYS32%\findstr.exe" /c:"\"claude_added_marketplace\": false" <"%REC%" >nul 2>&1 && set "KEEP_CLAUDE_MARKET=1"
if exist "%REC%" "%SYS32%\findstr.exe" /c:"\"codex_added_marketplace\": false" <"%REC%" >nul 2>&1 && set "KEEP_CODEX_MARKET=1"
if defined KEEP_CLAUDE_PLUGIN set "NOTES=%NOTES%; the Claude Code plugin registration was there before Theodore's installer and was kept"
if defined KEEP_CODEX_PLUGIN set "NOTES=%NOTES%; the Codex plugin registration was there before Theodore's installer and was kept"
rem Claude Code's Windows installer puts claude.exe in %USERPROFILE%\.local\bin without adding it to PATH.
call :host_cmd claude
set "CLAUDE_CMD=%HC%"
call :host_cmd codex
set "CODEX_CMD=%HC%"
if not defined KEEP_CLAUDE_PLUGIN if defined CLAUDE_CMD call :unreg claude-code "%CLAUDE_CMD%" plugin uninstall theodore@theodore
if not defined KEEP_CLAUDE_MARKET if defined CLAUDE_CMD call :unreg claude-code "%CLAUDE_CMD%" plugin marketplace remove theodore
if defined CODEX_CMD call :codex_unreg
del /q "%UOUT%" >nul 2>&1
rem Settings Theodore changed cannot be taken back exactly without its Python: the record of what was there is kept.
set "SETTINGS_LEFT="
set "SETTINGS_CHANGED="
rem A registration Theodore made whose assistant command is nowhere: named, and its record kept.
set "UNFOUND_CLAUDE="
set "UNFOUND_CODEX="
if not defined CLAUDE_CMD if exist "%REC%" "%SYS32%\findstr.exe" /c:"\"claude_registered\": true" /c:"\"claude_added_marketplace\": true" <"%REC%" >nul 2>&1 && set "UNFOUND_CLAUDE=1"
if not defined CODEX_CMD if exist "%REC%" "%SYS32%\findstr.exe" /c:"\"codex_registered\": true" /c:"\"codex_added_marketplace\": true" <"%REC%" >nul 2>&1 && set "UNFOUND_CODEX=1"
set "CC_DIR=%CLAUDE_CONFIG_DIR%"
if not defined CC_DIR set "CC_DIR=%USERPROFILE%\.claude"
set "CX_DIR=%CODEX_HOME%"
if not defined CX_DIR set "CX_DIR=%USERPROFILE%\.codex"
if defined UNFOUND_CLAUDE set "LEFT=%LEFT%; Theodore's registration in Claude Code, whose claude command was not found: the enabledPlugins theodore@theodore and extraKnownMarketplaces theodore entries in %CC_DIR%\settings.json; in Claude Code, /plugin uninstall theodore@theodore removes them"
if defined UNFOUND_CODEX set "LEFT=%LEFT%; Theodore's registration in Codex, whose codex command was not found: the marketplaces.theodore and plugins.theodore@theodore tables in %CX_DIR%\config.toml; codex plugin remove theodore@theodore removes them"
if defined UNFOUND_CLAUDE set "SETTINGS_LEFT=1"
if defined UNFOUND_CODEX set "SETTINGS_LEFT=1"
if exist "%REC%" "%SYS32%\findstr.exe" /c:"\"rules\":" /c:"\"marketplace\":" /c:"\"created_marketplace\":" /c:"\"set_auto_update\":" /c:"\"created_keys\":" /c:"\"git_bash\":" /c:"\"instructions\":" <"%REC%" >nul 2>&1 && set "SETTINGS_CHANGED=1"
if defined SETTINGS_CHANGED set "SETTINGS_LEFT=1"
if defined SETTINGS_CHANGED set "LEFT=%LEFT%; Theodore's changes to the Claude Code settings.json and its marked lines in CLAUDE.md or AGENTS.md (theodore:begin to theodore:end), which need Theodore's runtime to take back exactly: what it added and the values before are kept in %REC%. To take them back, install Theodore again and run its uninstall, or edit that settings file by that record"
set "PARTS_LEFT="
if exist "%REC%" "%SYS32%\findstr.exe" /c:"\"without_plugin\":" /c:"\"claude_skills\":" /c:"\"agents_skills\":" <"%REC%" >nul 2>&1 && set "PARTS_LEFT=1"
if defined PARTS_LEFT set "SETTINGS_LEFT=1"
if defined PARTS_LEFT set "LEFT=%LEFT%; what Theodore added to Claude Code or Codex beside its plugin, its two skills, its Studio agent and its tool server, as named in %REC%: install Theodore again and run its uninstall to take it back"
call :remove_specimens
if defined SPLEFT set "LEFT=%LEFT%%SPLEFT%"
set "OWNED_DIRS=client runtime engines packs tools state logs staging plugin plugin.partial work bin"
if defined SETTINGS_LEFT set "OWNED_DIRS=client runtime engines packs tools logs staging plugin plugin.partial work bin"
if defined SPLEFT set "OWNED_DIRS=client runtime engines packs tools logs staging plugin plugin.partial work bin"
if not "%OWNED_DIRS%"=="%OWNED_DIRS: state =%" goto :bare_state_done
for /d %%D in ("%HOME_DIR%\state\*") do rmdir /s /q "%%~fD" >nul 2>&1
for %%F in ("%HOME_DIR%\state\*") do call :del_state_file "%%~fF"
:bare_state_done
if exist "%LOCALAPPDATA%\pptx-runtime" rmdir /s /q "%LOCALAPPDATA%\pptx-runtime" >nul 2>&1
if exist "%LOCALAPPDATA%\pptx-runtime" set "LEFT=%LEFT%; the render cache %LOCALAPPDATA%\pptx-runtime"
if defined XDG_CACHE_HOME if exist "%XDG_CACHE_HOME%\pptx-runtime" rmdir /s /q "%XDG_CACHE_HOME%\pptx-runtime" >nul 2>&1
if defined XDG_CACHE_HOME if exist "%XDG_CACHE_HOME%\pptx-runtime" set "LEFT=%LEFT%; the render cache %XDG_CACHE_HOME%\pptx-runtime"
if exist "%LOCALAPPDATA%\Theodore\Cache" rmdir /s /q "%LOCALAPPDATA%\Theodore\Cache" >nul 2>&1
if exist "%LOCALAPPDATA%\Theodore\Cache" set "LEFT=%LEFT%; the render cache %LOCALAPPDATA%\Theodore\Cache"
call :old_engine_caches
if defined OCLEFT set "LEFT=%LEFT%%OCLEFT%"
set "OCMSG="
if defined OCDONE set "OCMSG=; the engine's former caches were removed: %OCDONE:~2%"
rem Only Theodore's own subfolders: the folder may hold things that are not Theodore's. The final deletion,
rem report and exit are one command so cmd reads them all before this file can be removed.
rem Theodore's own programs still running from inside the folder (a background download, the tool server) are stopped
rem first, found by where their program file is; then every folder but bin is removed, retried for ten seconds while
rem Windows releases the last files (a scanner may hold a file it has just seen). Never this command or anything above
rem it (0.4.32): the assistant's own shell can be the Git Bash in Theodore's folder; the walk goes up from PowerShell.
set "HOME_SCAN=%HOME_DIR%\"
if exist "%SYS32%\WindowsPowerShell\v1.0\powershell.exe" "%SYS32%\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -Command "$all = @(Get-CimInstance Win32_Process); $up = @{}; foreach ($p in $all) { $up[[int]$p.ProcessId] = [int]$p.ParentProcessId }; $keep = @{}; $at = $PID; while ($at -and -not $keep.ContainsKey($at)) { $keep[$at] = 1; $at = $up[$at] }; $all | Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($env:HOME_SCAN, [StringComparison]::OrdinalIgnoreCase) -and -not $keep.ContainsKey([int]$_.ProcessId) } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" <nul >nul 2>&1
set "BTRY=0"
:bare_retry
for %%D in (%OWNED_DIRS%) do if /i not "%%D"=="bin" if exist "%HOME_DIR%\%%D" rmdir /s /q "%HOME_DIR%\%%D" >nul 2>&1
set "BLEFT="
for %%D in (%OWNED_DIRS%) do if /i not "%%D"=="bin" if exist "%HOME_DIR%\%%D" set "BLEFT=1"
if not defined BLEFT goto :bare_retry_done
if %BTRY% geq 10 goto :bare_retry_done
set /a BTRY+=1
ping -n 2 127.0.0.1 >nul
goto :bare_retry
:bare_retry_done
rem Delayed expansion for the last command: a value is read after cmd has parsed the line, so a path with & ( ) ^ or %
rem stays text (CALL ECHO parsed it again: C:\Users\Tom & Jerry ended the message at the &).
rem The explicit exit must be last: cmd /c can return 0 when exit /b skips later commands in a block.
call :prepare_path_output
setlocal EnableDelayedExpansion
set "BL="
(for %%D in (%OWNED_DIRS%) do rmdir /s /q "!HOME_DIR!\%%D" >nul 2>&1) & rmdir "!HOME_DIR!" >nul 2>&1 & (for %%D in (%OWNED_DIRS%) do if exist "!HOME_DIR!\%%D" set "BL=1") & (if defined BL set "LEFT=!LEFT!; Theodore's folders in !HOME_DIR!") & (
    if defined LEFT (
        set "BARE_RC=75"
        set "LEFT_DETAIL=!LEFT:~2!"
        set "THEODORE_PATH_LINE=THEODORE RETRY: Theodore was not fully installed and some of it could not be removed: %%LEFT_DETAIL%%."
        %THEODORE_PATH_WRITER% <nul 2>nul || echo !THEODORE_PATH_LINE!
        echo NEXT: tell the user what is left; each item above is a folder that can be deleted by hand.
        set "THEODORE_PATH_LINE=TELL THE USER: Theodore is mostly removed, but these pieces could not be: %%LEFT_DETAIL%%. Your decks were not touched."
        %THEODORE_PATH_WRITER% <nul 2>nul || echo !THEODORE_PATH_LINE!
    ) else (
        set "BARE_RC=0"
        if defined OCMSG (
            set "THEODORE_PATH_LINE=THEODORE OK: Theodore was not fully installed; its folders, its registrations and its render cache were removed%%OCMSG%%."
            %THEODORE_PATH_WRITER% <nul 2>nul || echo !THEODORE_PATH_LINE!
        ) else (
            echo THEODORE OK: Theodore was not fully installed; its folders, its registrations and its render cache were removed.
        )
        echo NEXT: nothing to do.
        echo TELL THE USER: Theodore is uninstalled.
    )
    exit /b !BARE_RC!
)

:old_engine_caches
rem The engine's caches before 1.0.0-rc.7 (the client's _remove_old_engine_caches): %USERPROFILE%\.cache\pptx-slide-raster
rem (images of the user's slides), pptx-icons and pptx-flags beside it, and %TEMP%\pptx-icons. Only files of the names
rem the engine writes go (names listed by dir and filtered by findstr, never echoed); a folder goes once nothing else is
rem in it. Results in OCLEFT (what stays) and OCDONE (the folders removed).
set "OCLEFT="
set "OCDONE="
if not defined USERPROFILE exit /b 0
set "OCR=%USERPROFILE%\.cache\pptx-slide-raster"
if exist "%OCR%\" for /f "delims=" %%S in ('dir /b /ad "%OCR%" 2^>nul ^| "%SYS32%\findstr.exe" /r /i /x "[0-9a-f]*"') do call :old_raster_dir "%OCR%\%%S"
call :old_cache_dir "%OCR%"
call :old_icon_files "%USERPROFILE%\.cache\pptx-icons"
call :old_icon_files "%USERPROFILE%\.cache\pptx-flags"
if defined TEMP call :old_icon_files "%TEMP%\pptx-icons"
exit /b 0

:old_raster_dir
for /f "delims=" %%N in ('dir /b /a-d "%~1" 2^>nul ^| "%SYS32%\findstr.exe" /r /i /x "slide-[0-9]*-[0-9]*\.jpg"') do del /f /q "%~1\%%N" >nul 2>&1
rmdir "%~1" >nul 2>&1
exit /b 0

:old_icon_files
if not exist "%~1\" exit /b 0
for /f "delims=" %%N in ('dir /b /a-d "%~1" 2^>nul ^| "%SYS32%\findstr.exe" /r /i /x "[0-9a-f]*\.png [0-9a-f]*\.uri"') do del /f /q "%~1\%%N" >nul 2>&1
call :old_cache_dir "%~1"
exit /b 0

:old_cache_dir
if not exist "%~1\" exit /b 0
rmdir "%~1" >nul 2>&1
if exist "%~1\" set "OCLEFT=%OCLEFT%; the folder %~1, a cache of the engine before 1.0.0-rc.7: its files of the engine's were removed, and what else it holds is not Theodore's and was left"
if not exist "%~1\" set "OCDONE=%OCDONE%, %~1"
exit /b 0

:print_path_line
rem With PowerShell unavailable, the ASCII template still survives redirection.
setlocal EnableDelayedExpansion
call :prepare_path_output
%THEODORE_PATH_WRITER% <nul 2>nul || echo !THEODORE_PATH_LINE!
exit /b 0

:prepare_path_output
@rem Generated by tools/sync_launchers.py
set THEODORE_PATH_WRITER="%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -Command "$ErrorActionPreference='Stop'; $line=[Environment]::ExpandEnvironmentVariables($env:THEODORE_PATH_LINE); $line=[regex]::Replace($line,'\|([0-9A-F]{4})\|',{param($m) [string][char][Convert]::ToInt32($m.Groups[1].Value,16)}); if ([Console]::IsOutputRedirected) { $bytes=[Text.Encoding]::UTF8.GetBytes($line+[Environment]::NewLine); [Console]::OpenStandardOutput().Write($bytes,0,$bytes.Length) } else { [Console]::WriteLine($line) }"
exit /b 0
rem --- attached PowerShell: generated by tools/sync_launchers.py ---
rem --- begin proxy-resolve.ps1 ---
# One JSON line per resolution when hosted by Python in WSL. Bootstrap callers can call Resolve-TheodoreProxy directly.
$ErrorActionPreference = 'Stop'
# The built-in module by its path: for the first cmdlet it does not know, PowerShell otherwise looks through every module
# on the computer when its module cache is empty, past the 8.5 s the installer gives this (hosted Windows, 13 Dec 2026).
Import-Module ($PSHOME + '\Modules\Microsoft.PowerShell.Utility\Microsoft.PowerShell.Utility.psd1') -ErrorAction SilentlyContinue
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Networking.Connectivity.NetworkInformation,Windows.Networking.Connectivity,ContentType=WindowsRuntime]
$type = [Windows.Networking.Connectivity.ProxyConfiguration,Windows.Networking.Connectivity,ContentType=WindowsRuntime]
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
} | Select-Object -First 1
$asTask = $asTask.MakeGenericMethod($type)
Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class TheodoreWinHttp {
    [StructLayout(LayoutKind.Sequential)] struct User {
        public int Detect;
        public IntPtr Pac, Proxy, Bypass;
    }
    [StructLayout(LayoutKind.Sequential)] struct Info {
        public int Type;
        public IntPtr Proxy, Bypass;
    }
    [StructLayout(LayoutKind.Sequential, CharSet=CharSet.Unicode)] public struct Auto {
        public int Flags, Detect;
        public IntPtr Pac, Reserved;
        public int Reserved2, Login;
    }
    [DllImport("winhttp", SetLastError=true)] static extern bool WinHttpGetIEProxyConfigForCurrentUser(out User config);
    [DllImport("winhttp", SetLastError=true)] static extern bool WinHttpGetDefaultProxyConfiguration(out Info config);
    [DllImport("winhttp", CharSet=CharSet.Unicode, SetLastError=true)]
    static extern IntPtr WinHttpOpen(string agent, int access, string proxy, string bypass, int flags);
    [DllImport("winhttp", CharSet=CharSet.Unicode, SetLastError=true)]
    static extern bool WinHttpGetProxyForUrl(IntPtr session, string url, ref Auto auto, out Info info);
    [DllImport("winhttp")] static extern bool WinHttpCloseHandle(IntPtr handle);
    [DllImport("winhttp")] static extern bool WinHttpSetTimeouts(IntPtr handle, int resolve, int connect, int send, int receive);
    [DllImport("kernel32")] static extern IntPtr GlobalFree(IntPtr ptr);
    static string Take(IntPtr ptr) {
        try { return Marshal.PtrToStringUni(ptr); }
        finally { if (ptr != IntPtr.Zero) GlobalFree(ptr); }
    }
    public static string[] Settings(bool user) {
        if (user) {
            User u;
            if (WinHttpGetIEProxyConfigForCurrentUser(out u))
                return new string[]{u.Detect.ToString(), Take(u.Pac), Take(u.Proxy), Take(u.Bypass)};
        } else {
            Info m;
            if (WinHttpGetDefaultProxyConfiguration(out m))
                return new string[]{null, null, Take(m.Proxy), Take(m.Bypass)};
        }
        return new string[4];
    }
    public static Auto AutoOptions(IntPtr pac) {
        return new Auto {Flags = pac == IntPtr.Zero ? 1 : 2, Detect = pac == IntPtr.Zero ? 3 : 0, Pac = pac};
    }
    public static string[] AutoRoute(string url, string pac, int ms) {
        IntPtr session = WinHttpOpen("Theodore", 1, null, null, 0);
        if (session == IntPtr.Zero) return new string[]{"failed", null};
        IntPtr pacUrl = IntPtr.Zero;
        try {
            if (!String.IsNullOrEmpty(pac)) pacUrl = Marshal.StringToHGlobalUni(pac);
            WinHttpSetTimeouts(session, ms, ms, ms, ms);
            Auto options = AutoOptions(pacUrl);
            Info info;
            if (!WinHttpGetProxyForUrl(session, url, ref options, out info))
                return new string[]{Marshal.GetLastWin32Error().ToString(), null};
            string proxies = Take(info.Proxy);
            Take(info.Bypass);
            return new string[]{"ok", proxies};
        } finally {
            if (pacUrl != IntPtr.Zero) Marshal.FreeHGlobal(pacUrl);
            WinHttpCloseHandle(session);
        }
    }
}
'@

function Convert-TheodoreProxy([string]$value) {
    if (!$value.Contains('://')) { $value = 'http://' + $value }
    $p = [Uri]$value
    if ($p.Scheme -notin @('http','https','socks4','socks4a','socks5','socks5h') -or
        $p.UserInfo -or $p.Query -or $p.Fragment -or $p.AbsolutePath -notin @('','/') -or
        $p.Host -notmatch '^[A-Za-z0-9.\[\]:_-]+$') { throw 'Invalid proxy endpoint' }
    $port = $p.Port
    if ($port -lt 1) { throw 'Missing proxy port' }
    return "$($p.Scheme)://$($p.Host):$port"
}

function Get-TheodoreStatic($servers, $bypass, [Uri]$u) {
    foreach ($entry in ($bypass -split '[;\s]+')) {
        if (($entry -eq '<local>' -and !$u.Host.Contains('.')) -or
            ($entry -and ($u.Host -like $entry -or $u.Authority -like $entry))) { return $null }
    }
    foreach ($entry in ($servers -split '[;\s]+')) {
        if (!$entry) { continue }
        if ($entry -notmatch '=') { return Convert-TheodoreProxy $entry }
        $scheme, $server = $entry -split '=', 2
        if ($scheme -eq $u.Scheme) { return Convert-TheodoreProxy $server }
    }
    return $null
}

function Resolve-TheodoreProxy([Uri]$u, [string]$overridePac, [int]$ms) {
    $config = [TheodoreWinHttp]::Settings($true)
    $pac = $config[1]
    if ($overridePac) { $pac = $overridePac }
    $failed = @{failed=$true; pac=$pac}
    try {
        # WPAD-only uses WinHTTP directly, including the no-script result.
        if (!$overridePac -and ($pac -or $config[2] -or $config[0] -ne '1')) {
            $operation = [Windows.Networking.Connectivity.NetworkInformation]::GetProxyConfigurationAsync($u)
            $task = $asTask.Invoke($null, @($operation))
            if (!$task.Wait($ms)) { $operation.Cancel(); return $failed }
            $result = $task.Result
            $routes = @($result.ProxyUris | ForEach-Object { Convert-TheodoreProxy $_.AbsoluteUri })
            if ($routes.Count) {
                if ($result.CanConnectDirectly) { $routes += $null }
                return @{routes=$routes; static=(!$pac -and $config[0] -ne '1')}
            }
            if ($config[2] -and !$pac -and $result.CanConnectDirectly) { return @{routes=@($null); static=$true} }
            if (!$result.CanConnectDirectly -and !$pac -and $config[0] -ne '1') { return $failed }
        }
        if ($pac -or $config[0] -eq '1') {
            # Distinguish an explicit PAC failure from a successful PAC DIRECT or WPAD with no script.
            $native = [TheodoreWinHttp]::AutoRoute($u.AbsoluteUri, $pac, $ms)
            if ($native[0] -eq 'ok') {
                $routes = @()
                foreach ($entry in ($native[1] -split '[;\s]+')) {
                    if ($entry -eq 'DIRECT') { $routes += $null }
                    elseif ($entry) { $routes += Convert-TheodoreProxy $entry }
                }
                if (!$routes.Count) { $routes = @($null) }
                return @{routes=$routes; pac=$pac}
            }
            if ($pac -or $native[0] -ne '12180') { return $failed }
        }
        # WPAD with no discovered script has no per-URL policy. Refresh it on network change or expiry.
        $machine = [TheodoreWinHttp]::Settings($false)
        return @{routes=@((Get-TheodoreStatic $machine[2] $machine[3] $u)); static=$true}
    } catch { return $failed }
}

function Get-TheodoreEnvProxy([Uri]$u) {
    $value = [Environment]::GetEnvironmentVariable($u.Scheme + '_proxy')
    if (!$value) { $value = $env:ALL_PROXY }
    if (!$value) { throw 'No environment proxy' }
    if (!$value.Contains('://')) { $value = 'http://' + $value }
    $endpoint = [Uri]$value
    if ($endpoint.Scheme -notin @('http','https') -or !$endpoint.Host -or $endpoint.Query -or $endpoint.Fragment -or
        $endpoint.AbsolutePath -notin @('','/')) { throw 'Invalid environment proxy' }
    return $endpoint.GetComponents([UriComponents]::SchemeAndServer, [UriFormat]::UriEscaped)
}

function Get-TheodoreRoute([Uri]$u, [int]$ms) {
    # curl carries the applicable caller environment, including its own NO_PROXY rules.
    $schemeProxy = [Environment]::GetEnvironmentVariable($u.Scheme + '_proxy')
    if ($schemeProxy -or $env:ALL_PROXY) { return @{routes=@('ENV')} }
    foreach ($item in ($env:NO_PROXY -split '[,\s]+')) {
        $name = $item.TrimStart('.')
        if ($name -and ($name -eq '*' -or $u.Host -eq $name -or $u.Host.EndsWith('.' + $name))) {
            return @{routes=@($null)}
        }
    }
    Resolve-TheodoreProxy $u '' $ms
}

$r = Get-TheodoreRoute ([Uri]$env:PX_URL) 6500
if ($r.failed) { 'FAILED' } else {
    foreach ($selected in $r.routes) { if ($selected) { $selected } else { 'DIRECT' } }
}
rem --- end proxy-resolve.ps1 ---
rem --- begin proxy-stage.ps1 ---
function Get-TheodoreEnvProxy([Uri]$u) {
    $value = [Environment]::GetEnvironmentVariable($u.Scheme + '_proxy')
    if (!$value) { $value = $env:ALL_PROXY }
    if (!$value) { throw 'No environment proxy' }
    if (!$value.Contains('://')) { $value = 'http://' + $value }
    $endpoint = [Uri]$value
    if ($endpoint.Scheme -notin @('http','https') -or !$endpoint.Host -or $endpoint.Query -or $endpoint.Fragment -or
        $endpoint.AbsolutePath -notin @('','/')) { throw 'Invalid environment proxy' }
    return $endpoint.GetComponents([UriComponents]::SchemeAndServer, [UriFormat]::UriEscaped)
}

# Used after the anonymous CONNECT challenged and inbox curl lacks the advertised SSPI method.
$ProgressPreference = 'SilentlyContinue'
$ErrorActionPreference = 'Stop'
# By its path, so that PowerShell does not look through every module on the computer (see proxy-windows.ps1.txt).
Import-Module ($PSHOME + '\Modules\Microsoft.PowerShell.Utility\Microsoft.PowerShell.Utility.psd1') -ErrorAction SilentlyContinue
try {
    $u = [Uri]$env:CH_URL
    $p = if ($env:PX_STATUS -eq 'ENV') { Get-TheodoreEnvProxy $u } else { [Uri]$env:PX_ENDPOINT }
    $options = @{
        Uri = $u; Proxy = $p; ProxyUseDefaultCredentials = $true
        UseBasicParsing = $true; MaximumRedirection = 0; TimeoutSec = [int]$env:PX_LIMIT
        OutFile = $env:PX_OUT; PassThru = $true
    }
    if ($env:CURL_BODY) {
        $options.Method = 'POST'
        $options.Body = [Text.Encoding]::UTF8.GetBytes($env:CURL_BODY)
        $options.ContentType = 'application/json'
    } elseif ($env:PX_HEAD) {
        $options.Method = 'HEAD'
        $options.Remove('OutFile')
    }
    try { $r = Invoke-WebRequest @options }
    catch {
        $r = $_.Exception.Response
        if (!$r) { throw }
        if (!$env:PX_HEAD) {
            $out = [IO.File]::Create($env:PX_OUT)
            try { $r.GetResponseStream().CopyTo($out) } finally { $out.Dispose() }
        }
    }
    $status = [int]$r.StatusCode
    $lines = @("HTTP/1.1 $status")
    foreach ($key in $r.Headers.Keys) { $lines += "${key}: $($r.Headers[$key])" }
    [IO.File]::WriteAllLines(($env:WORK + '\headers.txt'), $lines)
    [Console]::WriteLine("$status 0")
    exit 0
} catch {
    [Console]::Error.WriteLine('The selected proxy could not carry the request.')
    exit 7
}
rem --- end proxy-stage.ps1 ---
