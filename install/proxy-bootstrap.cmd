:proxy_route
rem Emit only validated data: no PAC string is ever evaluated by cmd.
set "PX_URL=%~1"
set "PX_ROUTE="
set "PX_STATUS="
set "PX_ENDPOINT="
if defined HTTPS_PROXY if /i "%PX_URL:~0,8%"=="https://" goto :proxy_env
if defined HTTP_PROXY if /i "%PX_URL:~0,7%"=="http://" goto :proxy_env
if defined ALL_PROXY goto :proxy_env
set "PX_SCRIPT=@@WIN_HELPER@@"
set "PWSH=%SYS32%\WindowsPowerShell\v1.0\powershell.exe"
rem Keep the destination in the environment, never interpolate it into executable PowerShell.
for /f "delims=" %%P in ('""%PWSH%" -NoLogo -NoProfile -NonInteractive -Command "@@WIN_COMMAND@@" 2^>nul"') do call :proxy_route_line "%%P"
if "%PX_ROUTE%"==" DIRECT" set "PX_ROUTE="
if not defined PX_ROUTE if not defined PX_STATUS set "PX_STATUS=FAILED"
set "PX_SCRIPT="
exit /b 0

:proxy_env
set "PX_STATUS=ENV"
exit /b 0

:proxy_route_line
if "%~1"=="FAILED" set "PX_STATUS=FAILED"
if "%~1"=="DIRECT" (
  set "PX_STATUS=DIRECT"
  set "PX_ROUTE=%PX_ROUTE% DIRECT"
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
rem Retry only a CONNECT challenge, before the origin has seen this request.
"%SYS32%\findstr.exe" /i /r /c:"^HTTP/[^ ]* 407 " "%WORK%\headers.txt" >nul || exit /b 0
if not "%HTTP%"=="000" exit /b 0
set "PX_AUTH="
"%SYS32%\findstr.exe" /i /r /c:"^Proxy-Authenticate:.*Negotiate" "%WORK%\headers.txt" >nul && set "PX_AUTH=negotiate"
if not defined PX_AUTH "%SYS32%\findstr.exe" /i /r /c:"^Proxy-Authenticate:.*NTLM" "%WORK%\headers.txt" >nul && set "PX_AUTH=ntlm"
if not defined PX_AUTH exit /b 0
"%CURL%" -q -V | "%SYS32%\findstr.exe" /i /l "SSPI" >nul || goto :proxy_powershell
"%CURL%" -q --help all | "%SYS32%\findstr.exe" /l /c:"--proxy-%PX_AUTH%" >nul || goto :proxy_powershell
call :curl_once --retry 0 --proxy "%~1" --noproxy "" --proxy-%PX_AUTH% --proxy-user :
if "%CRC%"=="0" if not "%HTTP%"=="407" (
  set "PX_AUTH_ENDPOINT=%~1"
  set "PX_AUTH_METHOD=%PX_AUTH%"
)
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
rem Bound the fallback to a proxy that actually requested integrated authentication.
set "PX_SCRIPT=@@WIN_STAGE_TRANSFER@@"
"%PWSH%" -NoLogo -NoProfile -NonInteractive -Command "@@WIN_UNPACK@@" >"%WORK%\http.txt" 2>"%CURL_ERR%"
set "CRC=%ERRORLEVEL%"
set "PX_SCRIPT="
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
