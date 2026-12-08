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
