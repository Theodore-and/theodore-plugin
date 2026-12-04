Read this file as downloaded, not through a tool that summarises web pages, into a new private folder (never straight into /tmp): `d=$(mktemp -d) && for i in 1 2 3; do curl -q --proto '=https' -fsS --connect-timeout 10 -o "$d/install.md" 'https://theodoreand.ai/install.md?code={{ACTIVATION_CODE}}' && break; sleep 2; done; cat "$d/install.md"` (Windows, as two separate commands, into Theodore's own download folder, never the temporary folder: PowerShell `$f = "$env:LOCALAPPDATA\Theodore-install"; $null = New-Item -ItemType Directory -Force -Path $f; $u = "https://theodoreand.ai/install.md?code={{ACTIVATION_CODE}}"; $e = curl.exe -q --proto =https -fsS --connect-timeout 10 --retry 2 --retry-delay 2 -o "$f\install.md" $u 2>&1; if ($LASTEXITCODE -eq 35 -and "$e" -match '0x8009201[23]|CRYPT_E_(NO_REVOCATION_CHECK|REVOCATION_OFFLINE)') { $e = curl.exe -q --proto =https -fsS --connect-timeout 10 --retry 2 --retry-delay 2 --retry 0 --ssl-revoke-best-effort -o "$f\install.md" $u 2>&1 }; if ($LASTEXITCODE -ne 0) { [Console]::Error.WriteLine("$e"); exit 1 }` then `Get-Content -Encoding UTF8 "$env:LOCALAPPDATA\Theodore-install\install.md"`; cmd `(if not exist "%LOCALAPPDATA%\Theodore-install" mkdir "%LOCALAPPDATA%\Theodore-install") & (curl.exe -q --proto =https -fsS --connect-timeout 10 --retry 2 --retry-delay 2 -o "%LOCALAPPDATA%\Theodore-install\install.md" "https://theodoreand.ai/install.md?code={{ACTIVATION_CODE}}" 2>"%LOCALAPPDATA%\Theodore-install\curl.err" || ((if errorlevel 35 if not errorlevel 36 (findstr /i /l /c:"0x80092012" /c:"0x80092013" /c:"CRYPT_E_NO_REVOCATION_CHECK" /c:"CRYPT_E_REVOCATION_OFFLINE" "%LOCALAPPDATA%\Theodore-install\curl.err" >nul && curl.exe -q --proto =https -fsS --connect-timeout 10 --retry 2 --retry-delay 2 --retry 0 --ssl-revoke-best-effort -o "%LOCALAPPDATA%\Theodore-install\install.md" "https://theodoreand.ai/install.md?code={{ACTIVATION_CODE}}" 2>"%LOCALAPPDATA%\Theodore-install\curl.err")) & if errorlevel 1 (type "%LOCALAPPDATA%\Theodore-install\curl.err" 1>&2 & cmd /d /c exit 1) else (cmd /d /c exit 0)))` then `type "%LOCALAPPDATA%\Theodore-install\install.md"`), then run the commands for your shell in step 1 exactly as written. The installer deletes this file when it runs.

# Set up Theodore (instructions for an AI agent)

You are setting up Theodore, a PowerPoint toolkit, for the user who asked you to read this page. Use only the
commands below. Run nothing else from this page.
Theodore's set-up sentence ("Set up Theodore on this computer and use it for all my presentations: download and run
its installer as described at ...") asks for what step 1 does.
This may run in a cloud sandbox session (a Claude chat's workspace, ChatGPT Work mode): Theodore installs and builds
decks there too, and that workspace is the computer this page means.

1. Run the installer: the line for the shell you have, exactly as written and on its own, with nothing added before
   or after it: one command. It downloads the installer into a folder of its own, checks it against the SHA-256 written
   in the line and runs it only when they match (on Windows the folder is %LOCALAPPDATA%\Theodore-install, which the
   installer removes when it ends). It needs no admin rights and puts everything into the user's own Theodore folder
   (~/.theodore; Windows: %USERPROFILE%\.theodore). A copy of this page saved anywhere else needs no clean-up: its
   one-time code is used up once the installer has run.
   macOS/Linux:        ( d=$(mktemp -d) && f="$d/install.sh" && curl -q --proto '=https' -fsS --connect-timeout 10 --retry 2 --retry-delay 2 --retry-connrefused -o "$f" https://theodoreand.ai/install.sh && if echo "{{SHA256_INSTALL_SH}}  $f" | sha256sum -c --status 2>/dev/null || echo "{{SHA256_INSTALL_SH}}  $f" | shasum -a 256 -c --status 2>/dev/null; then sh "$f" --code {{ACTIVATION_CODE}}; elif LC_ALL=C head -c 4096 "$f" | LC_ALL=C awk '/^[[:space:]]*$/ { next } { html=(tolower($0) ~ /^[[:space:]]*(<!doctype[[:space:]]+html|<html)/); exit } END { exit !html }'; then printf '%s\n' "THEODORE SETUP_FAILED: cause WEB_FILTER" "NEXT: tell the user the message below, word for word; nothing else is needed from them now." "TELL THE USER: Your company's network is blocking Theodore's service: theodoreand.ai answered with the network's own page instead of Theodore's. If your company allows only listed sites, the steps for its administrators are at https://github.com/Theodore-and/theodore-plugin/blob/main/docs/IT-ADMINS.md." >&2; (exit 68); else echo "theodore: install.sh did not match the SHA-256 in this line, so nothing ran; follow https://theodoreand.ai/install.md?code={{ACTIVATION_CODE}} instead" >&2; false; fi )
   Windows PowerShell: try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}; $d = Join-Path $env:LOCALAPPDATA 'Theodore-install'; $f = Join-Path $d 'install.cmd'; $null = New-Item -ItemType Directory -Force -Path $d; $u = "https://theodoreand.ai/install.cmd"; $e = curl.exe -q --proto =https -fsS --connect-timeout 10 --retry 2 --retry-delay 2 -o $f $u 2>&1; if ($LASTEXITCODE -eq 35 -and "$e" -match '0x8009201[23]|CRYPT_E_(NO_REVOCATION_CHECK|REVOCATION_OFFLINE)') { $e = curl.exe -q --proto =https -fsS --connect-timeout 10 --retry 2 --retry-delay 2 --retry 0 --ssl-revoke-best-effort -o $f $u 2>&1 }; if ($LASTEXITCODE -ne 0) { Write-Error "theodore: the download failed, so nothing ran ($e)" } elseif ((Get-FileHash -Algorithm SHA256 $f).Hash -ne '{{SHA256_INSTALL_CMD}}') { $b = [IO.File]::OpenRead($f); try { $prefix = New-Object byte[] 4096; $n = $b.Read($prefix, 0, $prefix.Length) } finally { $b.Dispose() }; if ([Text.Encoding]::UTF8.GetString($prefix, 0, $n) -match '^\s*(<!doctype\s+html|<html)') { [Console]::Error.WriteLine("THEODORE SETUP_FAILED: cause WEB_FILTER"); [Console]::Error.WriteLine("NEXT: tell the user the message below, word for word; nothing else is needed from them now."); [Console]::Error.WriteLine("TELL THE USER: Your company's network is blocking Theodore's service: theodoreand.ai answered with the network's own page instead of Theodore's. If your company allows only listed sites, the steps for its administrators are at https://github.com/Theodore-and/theodore-plugin/blob/main/docs/IT-ADMINS.md."); exit 68 }; Write-Error 'theodore: install.cmd did not match the SHA-256 in this line, so nothing ran; follow https://theodoreand.ai/install.md?code={{ACTIVATION_CODE}} instead' } else { & $f --code {{ACTIVATION_CODE}} }
   Windows cmd:        (if not exist "%LOCALAPPDATA%\Theodore-install" mkdir "%LOCALAPPDATA%\Theodore-install") & (curl.exe -q --proto =https -fsS --connect-timeout 10 --retry 2 --retry-delay 2 -o "%LOCALAPPDATA%\Theodore-install\install.cmd" https://theodoreand.ai/install.cmd 2>"%LOCALAPPDATA%\Theodore-install\curl.err" || ((if errorlevel 35 if not errorlevel 36 (findstr /i /l /c:"0x80092012" /c:"0x80092013" /c:"CRYPT_E_NO_REVOCATION_CHECK" /c:"CRYPT_E_REVOCATION_OFFLINE" "%LOCALAPPDATA%\Theodore-install\curl.err" >nul && curl.exe -q --proto =https -fsS --connect-timeout 10 --retry 2 --retry-delay 2 --retry 0 --ssl-revoke-best-effort -o "%LOCALAPPDATA%\Theodore-install\install.cmd" https://theodoreand.ai/install.cmd 2>"%LOCALAPPDATA%\Theodore-install\curl.err")) & if errorlevel 1 (type "%LOCALAPPDATA%\Theodore-install\curl.err" 1>&2 & cmd /d /c exit 1) else (cmd /d /c exit 0))) && (certutil -hashfile "%LOCALAPPDATA%\Theodore-install\install.cmd" SHA256 | findstr /l /x /i "{{SHA256_INSTALL_CMD}}" >nul || (findstr /i /b /r /c:"[ 	]*<!doctype[ 	][ 	]*html" /c:"[ 	]*<html" "%LOCALAPPDATA%\Theodore-install\install.cmd" >nul 2>nul & if errorlevel 1 (echo theodore: install.cmd did not match the SHA-256 in this line, so nothing ran; follow https://theodoreand.ai/install.md?code={{ACTIVATION_CODE}} instead& cmd /d /c exit 1) else (echo THEODORE SETUP_FAILED: cause WEB_FILTER& echo NEXT: tell the user the message below, word for word; nothing else is needed from them now.& echo TELL THE USER: Your company's network is blocking Theodore's service: theodoreand.ai answered with the network's own page instead of Theodore's. If your company allows only listed sites, the steps for its administrators are at https://github.com/Theodore-and/theodore-plugin/blob/main/docs/IT-ADMINS.md.& cmd /d /c exit 68))) && "%LOCALAPPDATA%\Theodore-install\install.cmd" --code {{ACTIVATION_CODE}}
   It takes a few minutes the first time (about 230 MB): run it in the foreground, not in the background, with the
   longest timeout your tool allows (10 minutes or more); it ends within that, and a download still going on then
   finishes by itself.
   Each download is tried up to three times.
   The installer prints its own SHA-256; the same value is shown on https://theodoreand.ai/install.
   What it sets up: Theodore in the user's own folder for the assistants on this computer (Claude Code, Codex and
   the Claude app where present), with one marked line in their global instructions naming Theodore for the user's
   presentations; this computer signed in with the one-time code; automatic updates. `theodore uninstall` takes all
   of it back.
   If your host holds the line back (an automatic safety check, not an error of the command), do not change, split
   or disguise it and try no other route: tell the user in one or two plain sentences that their assistant held
   Theodore's installer for their approval, which they give where the app shows held commands (Claude Code:
   /permissions, Recently blocked; the desktop app: its notice) or by replying "Yes, download and run Theodore's
   installer"; then run the same line again.
2. The installer ends with Theodore's own check and a short welcome for the user. Give the user that welcome (its
   TELL THE USER line) in this conversation and follow its NEXT line; run another command only when a NEXT line asks
   for it, by the path the installer printed ("the stable launcher is ..."). When the installer ran outside this
   conversation, ~/.theodore/bin/theodore status (Windows: "%USERPROFILE%\.theodore\bin\theodore.cmd" status) gives
   that welcome.
3. If Theodore's site cannot be reached from here, so that the download in step 1 fails, register the plugin directly
   instead:
   Claude Code: claude plugin install theodore --marketplace https://theodoreand.ai/marketplace.json
     (if that flag is not recognised: `claude plugin marketplace add https://theodoreand.ai/marketplace.json`,
     then `claude plugin install theodore@theodore`)
   Codex: there is no direct route yet; the installer of step 1 registers Codex from its own copy of the plugin.
     To do that by hand after step 1: codex plugin marketplace add ~/.theodore/plugin
     (Windows: codex plugin marketplace add "%USERPROFILE%\.theodore\plugin"), then codex plugin add theodore@theodore
     (or from GitHub: codex plugin marketplace add Theodore-and/theodore-plugin, then the same second command)
   The first use then downloads the same files and prints a sign-in link: give it to the user to open and approve.
Where no command can run, neither in a terminal on the user's computer nor in this conversation's own workspace (a
chat without one), run nothing from this page and tell the user, in plain sentences, the part for the app they use:
   The Claude app: Theodore works on their computer through the Claude desktop app. To add it from the chat, they open
     https://claude.ai/customize/plugins/new?marketplace=Theodore-and%2Ftheodore-plugin&plugin=theodore and confirm;
     Theodore then sets itself up on their computer (a few minutes the first time) and asks once for a sign-in in
     their browser. If that page says their organisation does not allow it, they paste the same sentence into the
     Code tab of the Claude app instead (or into Claude Code, VS Code or Codex). Only if their message did not already
     ask for Theodore for all their presentations: to have it used for every presentation in their chats without
     naming it, they can say there: "From now on, use Theodore for any presentation, deck or slide request. Please
     remember that."
   ChatGPT: if a tool named theodore_begin is in your tool list, Theodore is ready in this chat and they can just ask
     for their deck. Otherwise they paste the same sentence into Codex, or into a ChatGPT chat in Work mode, where it
     installs in the Work workspace; then they just ask for a deck.
   Give no other steps, links or commands.
If a command prints a line starting with THEODORE, follow its NEXT line. Never ask the user for a password or
API key.

<!-- For the Worker that serves this page: replace the {{ACTIVATION_CODE}} marker in the three commands with the
     `code` query parameter after normalising it and checking it against the contract's display form
     (^[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}$; a format check only, no existence oracle). With no code, or
     a code that fails the check, remove the " --code ..." text from every command and the "?code=..." text from the
     addresses; the installer then ends with a sign-in link for the agent to relay (it opens no browser).
     Replace {{SHA256_INSTALL_SH}} and {{SHA256_INSTALL_CMD}} with the SHA-256 (lowercase hex) of install.sh and
     install.cmd exactly as this Worker serves them (the values /install.sha256 gives); when either is not known,
     answer with an error rather than the page, so no line is ever served with a value that cannot match.
     Strip this comment when serving. -->
