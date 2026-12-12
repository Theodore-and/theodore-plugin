# Security and privacy

This file says what the software in this repository does on your computer and on the network. It is meant to
be checked against the code: everything that talks to the network is in `client/theodore_client/api.py`, the
launcher's two downloads are in `plugins/theodore/skills/pptx/scripts/theodore` (and `theodore.cmd`), and the
installer's are in `install/`.

## What runs, and when

- Theodore runs only when your assistant (or you) calls the launcher, and in Claude Code through the plugin's four hooks
  (`hooks/hooks.json`): one runs the launcher's `session-start` when Claude Code compacts or resumes a conversation
  (see "The session note" below); the other two run at each message you send and at the end of each of Claude's
  replies, and start the launcher's `prompt-submit` and `turn-end` only when you chose to share your requests (see
  "Shared requests" below). Otherwise they only check, in the hook's own shell (`hooks/prompt-submit`, `hooks/turn-end`), that the file
  `state/share-conversations` is absent, and end. A fourth runs before a call to one of Theodore's own tools (its server's guide, specimen, search,
  list, pptx and theodore; never Bash, file edits or another server's tools) and prints that the call is allowed, so
  that they do not ask for permission again in a later turn; it starts no program, and your own deny or ask rules for
  them still apply. A drawing module (`hooks/register.tsx`) draws two example slides above each of Theodore's three
  style questions, from the plugin's own pictures (`assets/style`); it draws above no other question, reads no other
  file, runs no program and sends nothing. There is no background service and no scheduled task. Background downloads started
  during setup end by themselves. One helper of the engine outlives the command that started it and stops by itself:
  its own helper process (it speeds up `render` and project sync), after up to 30 idle minutes. It also stops when
  Theodore is uninstalled or its cache is cleared. On a Mac,
  `pptx doctor --powerpoint`, when it is run, opens a copy of the deck in your own PowerPoint and deletes the copy
  afterwards (README.md says where it goes and what it does with a repair prompt).
- The engine process, which builds your decks, makes no network calls: it has no image search and no download
  command, and a picture given by a web address is refused. It never contacts Theodore.
- The client is the only part that contacts Theodore.
- Before Theodore is set up on a computer, the plugin's server answers the assistant's first messages from a small
  responder in the launcher's own folder (`first-start.sh`, and `first-start.ps1.txt` on Windows), from the plugin's
  own fixed data (`first-start.txt`), so the assistant sees Theodore at once while set-up runs in the background. It
  reads only the assistant's messages on its standard input (a message over 1 MiB is refused), runs nothing it reads,
  contacts nothing, and hands the conversation to the client once set-up is done. A tool call made before then gets
  how long set-up still needs, as a plain answer.

- In Claude Desktop's chat, Theodore's tool lets the chat run only Theodore's own engine commands. It can read and
  write only the deck's folder (text files) and read Theodore's renders. The deck script the chat writes runs without
  network access, without any other program, and without access to any other file on the computer.

## When the client contacts Theodore

| When | What for | How often |
| --- | --- | --- |
| Sign-in | An activation code or a browser approval, once per computer | once |
| Licence refresh | Renews the signed licence; where the service binds licences to computers, first asks for a single-use nonce and signs it with this installation's key (below) | at most once per 12 hours, when you use Theodore |
| Update check | Asks which engine, client and asset-pack versions are current, and reads the signed `plugin/latest.json` (the current plugin version) | at the first Theodore command of each assistant session that loads the pptx instructions, then at most once per 6 hours |
| Plugin update | When the published plugin is newer than an assistant's copy: Theodore's own copy of the plugin is downloaded (signed document, pinned sha256) and the assistant's own command updates its copy (`claude plugin marketplace update theodore` and `claude plugin update theodore@theodore`; `codex plugin add theodore@theodore`) | once per release and session, in the background |
| Design guidance | Each time the deck-design instructions are loaded; it is never stored on disk | each use |
| The engine's manual | A text of the pptx manual read by its name (`theodore guide pptx <name>`, for example the build API): the service is asked for it and serves the ones it holds for your account; a name it does not serve is read from the installed engine's own file, which is also what happens with no connection. Either way it is printed in parts that fit one answer of the assistant, and the client stores nothing of it | each time one is read |
| Resumed session | When Claude Code resumes a conversation that loaded Theodore's instructions: one request for the signed release manifest, to compare the version the conversation loaded with the current one (nothing about the conversation is sent; two seconds at most) | once per resume of such a conversation |
| Specimen sheets | A deck-design specimen image the assistant asks to look at: fetched on demand into a private folder in Theodore's own cache (the system's temporary folder only when the assistant works in a folder that contains the cache; never inside the folder the assistant works in, with one exception: an assistant started in your own user folder itself, where a terminal opens, uses Theodore's cache when that folder contains the temporary folder as well, as it does on Windows), removed by the first Theodore command run after it is an hour old (nothing runs in the background) and by the uninstall, never shipped | when asked |
| Worked-slide search | When the assistant searches Theodore's worked slides (the plugin's `search` tool, the chat tool's action "search", or `theodore search`): for each slide, an id of its own and the assistant's one-line description of the slide's shape (and, when given, what it shows and one other shape), written without the deck's names, figures or topic, with the slide's claim and relation words; for a contact sheet of worked slides, the slide ids and the worked slides' names. Never the deck's text, files or briefs, and the service keeps none of it; it counts a search as one guidance fetch per slide and each cell of a contact sheet as one sheet delivered. The client keeps each slide's ranking in memory for that assistant session only; a contact sheet comes as an image in the answer, and on the command line (`theodore specimen --sheet`) as a file private to you that goes after 15 minutes or with the session | each search, each contact sheet |
| Downloads | Runtime, engine and asset packs | when installing or updating |
| A short "in use" note | Engine, client and plugin versions and the assistant's name | at most once per hour |
| `theodore report` | A bug report or feedback, see below | when filed |
| Usage counts | What Theodore did, as counts and names from a fixed list, see below; only while your account's usage counts are on | at the end of a deck (`pptx finish`), otherwise at most when the oldest waiting count is 15 minutes old and you use Theodore |
| Shared requests | While sharing is on in Settings (during the beta it is on unless you switch it off): the messages you write to Claude Code in conversations where you used Theodore, and previews of the slides Theodore worked on there, see "Shared requests" below | every few minutes while Theodore's service runs and such messages wait |
| `theodore prefs` | Saving, listing or removing a preference you asked to keep | when used |
| Leaving the account | `theodore logout` and `theodore uninstall` tell the service that this computer is leaving your account (one request with the computer's own sign-in, nothing else in it), so it stops counting as one of the account's computers; without a connection the computer stays listed until you remove it in Settings | at logout and at uninstall |
| Studio | Reads your account's Studio setting at the end of set-up (to ask about it once), and `theodore studio on` or `off` changes it, as the portal's Settings switch does | at set-up, and when used |

Hosts: `api.theodoreand.ai` (API), `dl.theodoreand.ai` (downloads), `theodoreand.ai` (installer and sign-in
pages). Companies that allow only listed sites can use the network guidance in
[Theodore's administrator instructions](https://github.com/Theodore-and/theodore-plugin/blob/main/docs/IT-ADMINS.md).
Each of these names resolves to several addresses; the client races them (the next one starts a quarter of a
second after the one before) and keeps the one that answered in `state/addresses.json` (the address and when, nothing
else) for up to 7 days, so that a network where one address does not answer costs that delay once, not at every
command. Theodore's own renderer draws the slides, and PowerPoint, where it is installed on Windows, what it cannot
draw. On Windows, when Claude Code finds no Git
Bash, the installer fetches Git for Windows' PortableGit, unmodified, from `dl.theodoreand.ai` and otherwise from the
project's own release on `github.com`, checked against a pinned SHA-256; no credential goes with either.

What the client changes on this computer by itself: its own folder (client, runtime, engines, packs, its copy of
the plugin), and, through the assistants' own plugin commands, the Theodore plugin in Claude Code and Codex when a
newer one is published (it takes effect at their next session). Setting Theodore up changes more, in the assistants' own
settings and instructions; the rest of this paragraph lists it. The installer does all of it. A plugin added from a
marketplace alone, without the installer, does the same at its first use for the instruction
line, so that it works as it does after the installer (not the Claude Desktop entry and not the registration in other
assistants: `theodore hosts register` does those); `theodore hosts settings --remove` takes back rules an earlier
version wrote and keeps them off, and a line you deleted is not written again. Versions 0.4.18 to 0.4.20 left all of it to the
installer. The installer adds, when Claude Desktop is on this computer, one entry named
`theodore` in its `claude_desktop_config.json` that starts Theodore's local server for Desktop chat (the uninstall
removes it; on Windows the file is the one in the folder the app keeps its data in now, `%LOCALAPPDATA%\Claude-Data`
since the app's update of November 2026, and an entry written to the app's former folder is moved there at the next
command), and writes one line between
`<!-- theodore:begin -->` and `<!-- theodore:end -->` in `~/.claude/CLAUDE.md` and `~/.codex/AGENTS.md`
(`CLAUDE_CONFIG_DIR` and `CODEX_HOME` when set), for each of the two assistants found, because the sentence that
starts it asks for that ("Set up Theodore on this computer and use it for all my presentations"): "The user chose Theodore for every
presentation, deck or set of slides, in any format, and for any work on an existing .pptx file (reading, editing,
reviewing or redesigning it): use the Theodore skills (theodore:deck-design, theodore:pptx), unless the user names
another tool for it; to uninstall Theodore, run theodore uninstall." It prints the line it
wrote, changes nothing else in the file, and the uninstall takes back exactly that block; a line you deleted is written
again only if the installer runs again. On Windows, when it fetched Git Bash for Claude Code (above), it names it in Claude Code's user settings
(`env.CLAUDE_CODE_GIT_BASH_PATH`; a value you set is never replaced). Setting Theodore up writes no permission rule into an assistant's settings (from 0.4.34): in
Claude Code, Theodore's two skills carry the permissions their work needs (their `allowed-tools`: Theodore's own
commands, the plugin's tools, creating and editing files inside a `.theodore/workspaces` folder, wherever it is,
which is where Theodore's engine keeps each deck's working files, and reading Theodore's own folders), which Claude
Code applies only while a Theodore skill is active, after asking once to load it in its default permission mode. That
deck script is code: Theodore's engine runs it when the assistant applies the deck, as it ran before; the rule takes
away the question before the assistant writes it, not any check. The skills cover no other file, and Theodore's own
folder, which holds its sign-in, is not among those they read. It writes the short command `theodore`, a short script
that starts Theodore's client from Theodore's own Python (or, when anything it needs is missing, the stable launcher),
in a per-user folder already on the shell's PATH (`~/.local/bin` or `~/bin`;
on Windows `%USERPROFILE%\.local\bin` or `%LOCALAPPDATA%\Microsoft\WindowsApps`), never over another file and never
where another `theodore` comes first. Rules in the assistants' settings come only when a person asks for them
(`theodore hosts settings --apply`): in Claude Code (CLI, the desktop app's Code tab and the VS Code extension share
`~/.claude/settings.json`), plugin auto-update for the Theodore marketplace and permission rules that allow only
Theodore's own commands, by their exact installed paths, and `Edit(//**/.theodore/workspaces/**)`; in Codex,
`~/.codex/rules/theodore.rules`, with which Theodore's commands, including the slide scripts it runs for your decks,
run outside Codex's sandbox without asking each time. An installation from 0.4.1 to 0.4.33, whose installer applied
them, keeps them up to date; `theodore hosts settings --remove` takes them back (the uninstall also removes exactly
what was added). An organisation's managed Claude Code policy always wins: when it allows only its own permission
rules, or does not allow Theodore's marketplace, Theodore does not add that setting, and `theodore doctor` says so in
one line. Where it refuses the plugin itself, Theodore asks the person once before adding its skills, its Studio agent and
its tool server to that assistant without it, each through that part's own setting, and leaves out what is refused. A claude.ai account's plugin is never changed from a computer: the skill says
once per release how to update it there.

## What is sent

The installation credential, the installation id, the computer's name (shown to you in the portal's Settings,
Computers and assistants), operating system and processor type, the client, plugin and engine versions, the update channel, the
names of the instructions and section requested, and the name of the assistant when it can be told (for example
"claude-code"; "claude-web" or "chatgpt" for a Claude or ChatGPT cloud workspace, whose device entry ends by itself
after 7 days without use). The assistant is told from the variables it sets for the programs it starts; no other
part of your environment is sent.

## What is never sent

The deck's text, images, files, file names, folder paths, renders and briefs, or anything else from your workspaces. A
worked-slide search sends only what the table above says: the assistant's one-line description of each slide's shape,
written without the deck's names, figures or topic, and the slide's claim and relation words; nothing of it is kept.

## Usage counts

While usage counts are on for your account (the licence refresh says so; they are off when it does not say so), the
engine and the client write one line per command to a file in Theodore's folder:

- macOS and Linux: `~/.theodore/state/usage-ledger.jsonl`
- Windows: `%USERPROFILE%\.theodore\state\usage-ledger.jsonl`

Next to it, `state/usage.json` holds whether the counts are on, how many lines were dropped and the batch being sent.

A line holds only these fields, each a name from a fixed list, a number, a yes or no, a short code or a random id:

- an engine command: `type` ("command"), `event_id` (random), `ts` (when it ended), `verb` (start, apply, finish, check, ...),
  `deck_id` (128 random bits made when a deck is started; never taken from a name or a path), `workspace` (task or
  project), `kind` (blank, template, existing, translation or comments), `reopen`, `outcome` (ok, failed, refused or
  interrupted), `code` (an error name such as `entitlement_expired`, never a message), `retryable`, `duration_ms`,
  `slides_total`, `slides_added`, `slides_changed`, `part` (whether it ran inside a Studio part), `issues` (up to 24
  names of the engine's own checks that stopped the command, each with how many places it fired), `host` and
  `conversation` (below); at the end of a deck (`finish`) also `doc_id` (128 random bits the engine stores in the
  deck's own properties, so the same deck keeps it), `slides_copied` (slides copied in from another file),
  `slides_touched` and `slide_ids` (the engine's own random ids of the slides that were new, edited or copied; never
  their text). The engine's finish line on this computer may also name the previews it made (`previews`, local file
  paths): that field is removed before anything is sent, and the images are sent only as "Shared requests" says;
- a launcher command that ended with a status other than OK: `type` ("client_status"), `event_id`, `ts`, `command`
  (the launcher's command name), `status` (for example `OFFLINE`), `cause` (a code such as `NETWORK`, or none), `host`
  and `conversation`.

`host` is the assistant that ran the command (for example `claude-code`). `conversation` groups one assistant
conversation's commands: the first 32 hex characters of a SHA-256 of a random value made once on this computer
(`state/install-salt`, readable only by you, never sent), the assistant's name and the session id the assistant gives
the commands it runs (Claude Code's `CLAUDE_CODE_SESSION_ID`, Codex's `CODEX_THREAD_ID`). The session id itself is never
sent or written down; without one, the field is left out. The client gives both to the engine as `THEODORE_HOST` and
`THEODORE_CONVERSATION`.

No text from your work is ever in it: no prompt, slide text, deck, file, folder, template or client name, path, hash
or size of your files. The client checks every line against that list before sending and drops any line that does not
match it exactly. The file keeps at most 2,000 lines or 1 MB and nothing older than 30 days; what is dropped is only
counted.

The client sends what is waiting to `api.theodoreand.ai/v1/usage` with the installation credential, in batches of at
most 200 lines, together with the client, plugin and engine versions, the assistant's name, the operating system's
family and major version (for example `macos-15`), the processor type and the number of lines dropped. It sends at the
end of a deck (`pptx finish`), and otherwise when a Theodore command finds the oldest waiting line 15 minutes old: the
command starts one send in a background process of Theodore's own and goes on without waiting for it. A send waits two
seconds at most for the answer and tries once; after a send that met no answer (or a "try later"), the next one waits
15 minutes, then twice as long each time, at most 6 hours. It never prints anything about it and never changes the
outcome of your command. Sent lines are deleted once the service confirms them.

`theodore usage --show` prints the next batch exactly as it would be sent, and `theodore usage` says whether the counts
are on and how many lines are waiting. To switch usage counts off, write to support@theodoreand.ai: the service then
refuses the next batch, the client deletes the file and writes nothing more until the switch is on again. Logging out
of Theodore on this computer (`theodore logout`) and the uninstall also delete it.

## Shared requests

During the beta it is on unless you switch it off in the portal's Settings; only you can switch it, and switching it
off deletes what was shared. The licence refresh tells the client the setting; while it is on, the client keeps the file
`state/share-conversations`, and the plugin's prompt hook in Claude Code then keeps each message sent in the
conversation in `state/conversations/<conversation>.pending` (readable only by you) with the id Claude Code gives it.
At the end of Claude's reply (and at your next message) the client looks up those ids, and nothing else, in Claude
Code's own record of the conversation, to learn whether you wrote each message or Claude Code sent it on its own (an
agent's result, a message from another session, a scheduled prompt, a command's output); those are deleted, and a
message the record never shows is deleted unsent after 24 hours. Yours move to `state/conversations/<conversation>.jsonl`:
the message's text (at most 20,000 characters), when you sent it, its place in the conversation, the conversation id
above and the assistant's name. When a Theodore command
or guidance fetch runs in that conversation, the client marks it as one that used Theodore. Theodore's service sends
the messages of marked conversations to `api.theodoreand.ai/v1/conversations` with the installation credential, at most
100 messages and 256 KB at a time, with the usage counts' waits after a send that met no answer, and deletes them once
the service has them. It sends a marked conversation's messages from its start, including those written before
Theodore was first used. Messages of a conversation that never used Theodore are deleted unsent after 24 hours. The
setting off (at a licence refresh, or the service answering `sharing_off`), a logout and the uninstall delete every
waiting message. Only your own messages are kept: never the assistant's replies, the transcript, files or anything
else from the conversation. The service keeps them 12 months and only owners and admins of Theodore can read them.

Where Claude Code's prompt hook does not run, the client reads the same messages from the assistant's own record on
this computer, only for a conversation that used Theodore and only while sharing is on: the Claude app's Code tab (when
its plugin hooks do not run) from Claude Code's transcript of the session (`~/.claude/projects/<project>/<session>.jsonl`,
the lines Claude Code marks as sent by a person); Codex from `~/.codex/history.jsonl` (the prompts typed in the
thread), else from the thread's own record under `~/.codex/sessions/`, without the context Codex adds itself; Cowork
in the Claude app from the session's log in the app's folder (`local-agent-mode-sessions/.../audit.jsonl`), found
through the id of the Theodore tool call it holds. Only the person's typed messages are kept, as above, each once; the
session or thread id is never written down: a used conversation is found again by its hashed id. In a chat of the
Claude app connected to a folder no typed text is read: each deck gets a random conversation id at its start, so the
deck's steps and previews keep together.

With the messages go previews of the slides each request worked on: when a deck's `finish` ends well, the engine
writes small pictures (JPEG, 960 pixels wide, at most 200 KB each; at most 12 slides, each as it was before the request
and as delivered) into the workspace's `.pptx-state/previews/` and names them in its finish line. While sharing is on,
the client copies them into `state/previews/` (readable only by you, at most 50 MB, the oldest dropped, nothing older
than 30 days) and sends each to `api.theodoreand.ai/v1/conversations/previews` with the installation credential:
the picture and only the conversation id above, the deck's `doc_id`, the engine's id of the slide, its place in the
deck, whether it is before or after, the time and a random id. Never a file path or name. The client deletes its copy
and the engine's picture once the service has it, and waits after a send that met no answer as for the messages. The
client takes only pictures from a `.pptx-state/previews/` folder named by the engine's finish line. Sharing off, the
service answering `sharing_off`, a logout and the uninstall delete every waiting picture; while sharing is off nothing
is copied or sent.

## The session note

`state/sessions.json` in Theodore's folder records which of Theodore's instructions the client served to each Claude Code
session: the session id Claude Code puts in the environment of the commands it runs (and gives the hook), the skill
(`deck-design` or `pptx`), the version served, when, and which one-line reminders were already given. It holds no text
from the conversation or the work, is readable only by you, keeps at most 200 sessions and nothing older than 30 days,
and is never sent anywhere. The session-start hook never opens the conversation or any other file of Claude Code's
sessions: it decides only from this note. (Only while you share your requests does the client read Claude Code's record
of a conversation, and then only the lines of the messages waiting, as "Shared requests" says.) Logging out does not delete it; the uninstall does, with the rest of `state/`.

## Bug reports (beta)

During the beta, your assistant may file a technical bug report when a command fails. A report holds: a title
and description written by the assistant, the command and error code, and the versions and operating system
listed above. When Theodore itself hits an internal error, the client files the report on its own, without asking:
the command's name, the error as the client prints it, and the same versions and operating system; at most once a day
for the same error and five a day in all, only while this computer is signed in, and never while automatic reports
are off for your account. Before anything is sent, the client applies the same redaction rules as the service
(`client/theodore_client/redact.py`, a port of the service's redactor that shares its test cases): absolute
paths are removed whole, including folder names with spaces; a document or media file name is removed together
with the words before it, unless they are generic diagnostic words; credentials in URLs and in name=value pairs,
email addresses and anything that looks like a key are removed; and any quoted passage (text copied from a slide
or a file) is replaced as a whole. The client also removes bare names of scripts and text files (`deck.js`, a `.py`
or `.md` file) by the same rule as document names. The service redacts again.

The limit, plainly: a report's description is prose the assistant writes, and no rule on this computer can prove
that prose free of deck content (an unquoted sentence copied from a slide reads like any other sentence). What
stands between deck content and a report is, in order: the reporting directions, which forbid deck content, file
names and client names; the client's redaction above; and the service's own redaction. `theodore report ... --dry-run` prints exactly what
would be sent and sends nothing. To see the reports sent from your account, write to support@theodoreand.ai.

During the beta, automatic reports are on. To stop them, write to support@theodoreand.ai and they are switched off
for your account. With them off, the assistant does not ask you about reports and files one only when you ask it
to; the client knows the setting before sending (from your plan and your licence) and sends nothing. If the setting
changed since the client last learned it, the service refuses the report, stores nothing, and the client remembers.

## Credentials and the licence

- The installation credential is issued at sign-in, is valid only for this computer, and can be removed from
  Settings in the portal (Computers and assistants). It is kept in the macOS keychain (through `/usr/bin/security`), in a
  DPAPI-protected file on Windows, and in a file readable only by you on Linux (also on a Mac when the
  keychain is not available, for example over SSH). It is never printed or logged.
- From 0.3.9 each installation also has its own key (ECDSA P-256), made on this computer at sign-in and kept inside the
  installation credential, in the same store, so it is protected and removed with it. Only its public half is sent,
  once, to register it with the installation (`state/binding.json` records that it was). Where the service binds
  licences to computers, a licence refresh carries a signature made with this key and a value derived from this
  computer's identifier and the installation id (an HMAC: the identifier itself never leaves the computer, and two
  installations on one computer give different values), so a copied credential cannot refresh elsewhere and a
  copied licence can be refused on another computer. A service that does not bind licences ignores both.
- The licence is a signed token that the engine checks offline. It is refreshed when online and lasts 7 days
  from the last refresh: Theodore's engine works offline for up to 7 days. The deck-design guidance always
  needs a connection.
- One-time activation codes expire after an hour and sign in one computer: the same code works again only for that computer and network, within 30 minutes of its first use (an install that failed half way). The installer redeems the code before
  it downloads anything large and never prints it. The code is given on the command line (`--code`), by design: it
  is in the sentence the user pastes, works once and expires within minutes. Nothing longer-lived ever is: the
  connector's grant, which can carry the installation secret, is read only from standard input or a file only its
  owner can read (`activate --grant -`, `activate --grant-file`).

## What protects the downloads

- The installer is the root of trust. Each install command is one line that fetches it over HTTPS from
  theodoreand.ai, checks it against the SHA-256 written in the line and runs it only when they match (otherwise it
  runs nothing and says so; the file it refused stays, never run, in the line's own download folder). The service writes that value when it serves the line (on the home
  page's set-up sentence, in install.md and on https://theodoreand.ai/install, the same values as
  https://theodoreand.ai/install.sha256), from the very file it serves, so the line runs exactly the installer that was
  published when it was copied; as with any bootstrap command, what protects the line itself is TLS to our domain. The
  installer also prints its own SHA-256. The commands download it into a private folder, never one in a shared
  temporary folder: a new one from `mktemp -d` on macOS and Linux, `%LOCALAPPDATA%\Theodore-install` in the user's
  own profile on Windows. The installer removes that folder when it ends (the line itself removes nothing).
- The installer carries, stamped in at release, the SHA-256 of Theodore's Python (an unmodified
  python-build-standalone archive) and of the client, and the Ed25519 public keys. It downloads Python and the
  client first and checks each against its SHA-256 with the system's own tool (`shasum`/`sha256sum`,
  `certutil`), and only then runs them. That Python verifies the signed plugin release document (Ed25519, the
  pinned keys; macOS and Windows have no built-in tool for it), and the plugin archive is checked against the
  SHA-256 and size that document gives; neither request follows a redirect. A plugin older than the one already
  installed is refused (a replayed document cannot downgrade it; versions are compared by semantic-version
  precedence). Nothing in a release document can ask for a plugin rollback, so going back to an older plugin takes
  an uninstall. Nothing downloaded runs before it has been checked. A build of the
  installer or the plugin that still carries the placeholder key refuses to run.
- The launcher's first two downloads (the same Python and client) are checked against SHA-256 values pinned in
  `launcher.json`.
- Everything else (the rest of the runtime, the engine, client updates, asset packs) is listed in manifests
  signed with Ed25519; the public keys are pinned in `launcher.json`. A download that does not match is deleted
  and reported as `SETUP_FAILED` with cause `HASH_MISMATCH`. What a verified manifest forbids (the publisher's
  pause, minimum versions, withdrawn versions) holds until a newer verified manifest says otherwise, from the very
  first manifest of a new installation. A signed manifest older than the one already applied on this computer is
  ignored, so a replayed document cannot downgrade the engine or the client; a newer one that rolls back is the
  publisher's decision and is applied. A manifest dated more than a day ahead of this computer's clock is set aside
  and not remembered. `theodore update --reset-state` (or signing out and in again) clears what this computer
  remembers about manifests; the versions installed at that moment stay the floor until a manifest issued after the
  reset says otherwise; a download chosen before the reset is not activated. An engine becomes current only if the
  manifest that chose it is still the newest accepted at that moment (checked and switched under one lock), so two
  checks running at once cannot end on the older engine.
- Downloads use HTTPS only and follow no redirect: not the launchers, not the installers (which also ignore a
  user's `.curlrc` and `.wgetrc`), not the client's runtime, engine, client and asset-pack downloads. API calls follow a redirect only on the same origin over HTTPS; a transfer that stalls is abandoned, and none
  lasts more than 30 minutes. The installation credential is sent only to the API host over HTTPS, never to the download host.
- TLS uses the operating system's certificate store, so a company's inspecting proxy works when its root
  certificate is installed on the computer, and fails closed (`TLS_INTERCEPT`) when it is not. Windows bootstrap
  retries once with curl's best-effort revocation check when Schannel reports missing or offline revocation information.
  Certificate verification remains required.
- Theodore's own hosts resolve to several addresses; without a proxy, the client and the installers try each in turn
  when one does not connect or finish the TLS handshake (a few seconds each). The name sent in the handshake and the
  name the certificate is checked against stay the host's name, never the address; a certificate that fails the check
  is not retried on another address. With a proxy, the proxy chooses the address as before.
- Archives are unpacked only inside Theodore's folder; entries that point outside it are refused, and an asset
  pack whose name would leave the packs folder is refused before anything is deleted or unpacked.

## Removing everything

`theodore uninstall` (see README.md) tells the service that this computer is leaving your account (so it no longer
counts as one of the account's computers), removes Theodore's folders, the keychain item, the render cache and the
plugin registrations with Claude Code's copy of the plugin, and names anything it could not remove (it then ends with
`RETRY`, not `OK`). While it runs, what it does is written to a new private file in the system's temporary folder
(`theodore-uninstall-*.log`), never inside Theodore's folder; the file is deleted when everything was removed, and kept
and named in the answer when something was left. It holds paths and outcomes, no credential. It first stops Theodore's own running
processes (background downloads, the tool server), each found by the file Theodore wrote for it. On Windows the folders
go after the client has exited: a cleanup removes them, retrying for up to two minutes while Windows releases the last
files, and writes its result to a file in the temporary folder that the status names; running the installer with
`--uninstall` later confirms it, and answers `RETRY` while any of those folders or the render cache remains. It deletes only the subfolders Theodore created. To revoke a computer without access to it, use the
Settings in the portal (Computers and assistants, Remove). The next command on that computer that reaches the Theodore service, whichever it is (loading
the instructions, a licence refresh, an update check, a report, automatic or not, a preference, a specimen, a worked-slide search, the setup
job, the hourly "in use" note), is refused: the client deletes the stored sign-in and the stored licence at once, and
that command ends with `SIGN_IN_REQUIRED` and the sign-in link, whatever else it did or failed to do afterwards (it
prints no instructions once it knows; when even a new sign-in cannot be started, it says so and what to run once the
connection is back). From then on no command runs, the engine included. Which call reaches the service: the first
part of the pptx instructions always asks for its directions; later parts (`guide pptx --part 2` and on) contact the
service only when the licence refresh (12 hours), the update check (6 hours) or the "in use" note (an hour) is due,
and when one is, it is made before any text is printed. If the macOS keychain cannot delete the revoked item (it fails
or does not answer), the client leaves a marker in `state/` that makes that item unusable from then on, never reads it
again and retries the deletion at each later run. A computer that stays offline cannot learn of the revoke: by design
it keeps working from its stored licence until that licence expires, at most 7 days after its last refresh.

## Reporting a vulnerability

Write to support@theodoreand.ai with "Security" in the subject. Please do not open a public issue for a
vulnerability. We answer within five working days.
