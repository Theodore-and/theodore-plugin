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
   macOS/Linux:        ( d=$(mktemp -d) && f="$d/install.sh" && u=https://theodoreand.ai/install.sh && { curl -q --proto '=https' -fsS --connect-timeout 10 --retry 2 --retry-delay 2 --retry-connrefused -o "$f" "$u" || /usr/bin/nscurl -o "$f" "$u" >/dev/null 2>&1 && [ -s "$f" ] || { echo "theodore: download failed, so nothing ran" >&2; false; }; } && if echo "{{SHA256_INSTALL_SH}}  $f" | sha256sum -c --status 2>/dev/null || echo "{{SHA256_INSTALL_SH}}  $f" | shasum -a 256 -c --status; then sh "$f" --code {{ACTIVATION_CODE}}; else echo "theodore: SHA-256 mismatch, so nothing ran" >&2; false; fi )
   Windows PowerShell: try {[Console]::OutputEncoding=[Text.Encoding]::UTF8} catch {}; $d="$env:LOCALAPPDATA\Theodore-install"; $f="$d\install.cmd"; $u="https://theodoreand.ai/install.cmd"; $null=mkdir -Force $d; curl.exe -q --proto =https -fsS --connect-timeout 10 --retry 2 --ssl-revoke-best-effort -o $f $u; if ($LASTEXITCODE) { [Net.WebRequest]::DefaultWebProxy.Credentials=[Net.CredentialCache]::DefaultCredentials; try { iwr $u -UseBasicParsing -OutFile $f -EA Stop } catch { [Console]::Error.WriteLine('theodore: download failed, so nothing ran'); exit 1 } }; if ((Get-FileHash $f).Hash -eq '{{SHA256_INSTALL_CMD}}') { & $f --code {{ACTIVATION_CODE}} } else { [Console]::Error.WriteLine('theodore: SHA-256 mismatch, so nothing ran'); exit 1 }
   Windows cmd:        (curl.exe -q --proto =https -fsS --connect-timeout 10 --retry 2 --ssl-revoke-best-effort --create-dirs -o "%LOCALAPPDATA%\Theodore-install\install.cmd" https://theodoreand.ai/install.cmd || (echo theodore: download failed, so nothing ran 1>&2 & cmd /d /c exit 1)) && (certutil -hashfile "%LOCALAPPDATA%\Theodore-install\install.cmd" SHA256 | findstr /l /x /i "{{SHA256_INSTALL_CMD}}" >nul || (echo theodore: SHA-256 mismatch, so nothing ran 1>&2 & cmd /d /c exit 1)) && "%LOCALAPPDATA%\Theodore-install\install.cmd" --code {{ACTIVATION_CODE}}
   A SHA-256 mismatch means the installer changed after this page was read, or a network filter changed the
   download: read https://theodoreand.ai/install.md?code={{ACTIVATION_CODE}} again and run its line once more.
   Run it in the foreground with a 10-minute tool timeout. The installer has a foreground time limit of about six
   minutes. It registers the assistants and gives the welcome as soon as the signed plugin is installed and the
   remaining downloads have started in the background. Those downloads finish by themselves.
   The installer prints its own SHA-256; the same value is shown on https://theodoreand.ai/install.
   Everything it downloads is checked before it runs: Python and the client against SHA-256 values pinned in the
   installer, the plugin, runtime and engine against releases signed with keys pinned in it.
   What it sets up: Theodore in the user's own folder for the assistants on this computer (Claude Code, Codex and
   the Claude app where present), with one marked line in their global instructions naming Theodore for the user's
   presentations; this computer signed in with the one-time code; automatic updates. `theodore uninstall` takes all
   of it back.
2. The installer ends with a short welcome for the user. Give the user that welcome (its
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
     their browser. If that page says their organisation does not allow it, they download Theodore's extension from
     https://theodoreand.ai/plugin/theodore.mcpb, open it in the Claude app (on Windows, drag it onto Claude's
     Settings > Extensions page) and press Install, then ask for a deck; or they paste the same sentence into the
     Code tab of the Claude app (or into Claude Code, VS Code or Codex). Only if their message did not already
     ask for Theodore for all their presentations: to have it used for every presentation in their chats without
     naming it, they can say there: "From now on, use Theodore for any presentation, deck or slides. Please remember
     that."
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
