# Theodore

Your AI assistant, trained to work like a consultant.

Theodore plans, designs and builds PowerPoint decks the way a consulting team would: the storyline first, then each
slide designed around its point, built as real, editable slides in your own template. It also works on the decks you
already have: revisions from review comments, a new section, a deck translated from English to Arabic with its layout
mirrored. Decks are built on your computer and stay there.

## Ask for a deck

- "Make a ten-slide board update from these notes, in our template."
- "Turn the comments in this deck into a revised version."
- "Add a market sizing section after slide 4."
- "Translate this deck into Arabic and mirror the layout."

## Where it works

- **Claude Code and the Code tab of the Claude app:** on your computer, in your folders.
- **Chats and Cowork with a folder on your computer:** through the Claude app on that computer, while it is open.

## What you need

- A Theodore account, free during the beta: https://theodoreand.ai
- About 650 MB of free space in your user folder. No admin rights.
- On Windows, Claude Code needs Git Bash to load Theodore: install Git for Windows from git-scm.com first, or use the
  sentence on your Theodore page, which brings its own.

Questions and security reports: support@theodoreand.ai

## What this plugin runs, fetches, sends and changes

The plugin itself is small: two entries Claude can load (`theodore:pptx` for PowerPoint files, `theodore:deck-design`
for deck design), a launcher beside each (`scripts/theodore`, and `theodore.cmd` for Windows), one helper definition
(`agents/studio.md`), four hooks, one drawing module with three pictures, and the definition of a local tool server. It holds no engine and no design method.
The same disclosure, in full and meant to be checked against the code, is in `SECURITY.md` and `README.md` of this
repository, with the source of the client the launcher installs.

The two entries ask the assistant for high effort (`effort: high`) for Theodore's own work; the helper works at the
effort of the session that starts it. High effort uses more of your AI plan than the default; the rest of your session
keeps the effort you set.

### Runs

- **The launcher**, when one of Theodore's two entries is loaded or Claude runs a Theodore command. On first use it
  sets up Theodore's runtime in your user folder (`~/.theodore`, or `%USERPROFILE%\.theodore` on Windows; nothing
  system-wide) and asks for one sign-in in the browser to connect this computer to your Theodore account.
- **Theodore's engine**, on your computer, when a deck is built, edited, rendered, translated or checked. The engine
  makes no network calls.
- **A local tool server** (`.mcp.json` for Claude Code, `mcp.json` for Codex): the launcher's `mcp` command, started
  by the assistant, over standard input and output only. It gives the assistant Theodore's design guidance, its
  reference images and the search of Theodore's worked slides, where a tool result is shown whole. It opens no network
  port.
- **Four hooks** (`hooks/hooks.json`, Claude Code only):
  - after a conversation is compacted or resumed, one runs the launcher's `session-start`, which reads Theodore's own
    record of what it served to that conversation and prints one paragraph asking the assistant to load it again. It
    reads nothing of the conversation;
  - before a call to one of Theodore's own tools (guide, specimen, search, list, pptx, theodore; no other tool), one
    answers that the call is allowed, so these tools do not ask again after the turn that loaded Theodore. It runs no
    program, and your own deny and ask rules still apply;
  - at each message you send and at the end of each reply, two read `hooks/prompt-submit` and `hooks/turn-end` into
    the hook's own shell, which checks that the file `state/share-conversations` is absent from Theodore's folder and
    ends, starting nothing. The file is there only if you switched on sharing your requests in Theodore's Settings (off
    unless you do); see "Shared requests" below.
- **One drawing module** (`hooks/register.tsx`, Claude Code 2.1.287 and later; your organisation may turn plugin
  modules off): when the assistant asks you one of Theodore's three style questions (asked once, at your first deck),
  it draws two example slides above that question, from the pictures in `assets/style`. It draws above no other
  question, reads only those pictures, runs no program and sends nothing.
- No service and no scheduled task. Downloads started during set-up, and the engine's helper process (up to 30 idle
  minutes), each end by themselves.
- On a Mac, only when asked (`pptx doctor --powerpoint`): your own PowerPoint opens a copy of a deck to see whether it
  would ask to repair it. The copy is deleted and a repair prompt is answered with Cancel.

### Fetches

| From | What | How it is checked |
| --- | --- | --- |
| `dl.theodoreand.ai` | Theodore's Python (an unmodified python-build-standalone archive) and its client, then the rest of the runtime, the engine, the asset packs, and later versions of these and of this plugin: about 100 to 130 MB before the first deck, 560 to 670 MB on disk with the asset packs | the first two against SHA-256 values pinned in `launcher.json`; everything else against manifests signed with Ed25519 keys pinned in the same file |
| `api.theodoreand.ai` | the design guidance each time it is loaded (never stored on disk), the engine's manual text, and the reference images the assistant asks to see (on disk for an hour at most) | sent only to a signed-in computer of an account with access |
| `dl.theodoreand.ai`, otherwise `github.com` | Git for Windows' PortableGit, unmodified, only on Windows when Claude Code finds no Git Bash and you or Theodore's set-up ask for it (`theodore tools install git`) | pinned SHA-256 |

Nothing downloaded runs before it has been checked.

### Sends

Everything goes to `api.theodoreand.ai` over HTTPS, with this computer's credential:

- the sign-in (once per computer) and the licence refresh (at most every 12 hours, when you use Theodore);
- update checks, and a short "in use" note at most once an hour (versions and the assistant's name);
- each request for guidance: the names of the guidance and of the section asked for;
- each search of worked slides: the assistant's one-line description of each slide's shape (and, when given, what it
  shows and one other shape), written without the deck's names, figures or topic, with the slide's claim and relation
  words; nothing of it is kept;
- usage counts while they are on for your account: what Theodore did, as counts and names from a fixed list
  (`theodore usage --show` prints the next batch exactly as it would be sent);
- bug reports: the command, error code, versions and operating system, with a title and description the assistant
  writes, cleaned on the computer and again on the service (`theodore report ... --dry-run` shows one); when Theodore
  itself hits an internal error, the client files one on its own, at most five a day. To stop automatic reports, write
  to support@theodoreand.ai;
- the preferences you ask it to keep, and your account's Studio setting when you change it;
- your shared requests, only if you switched sharing on (below).

With each request: the installation id, the computer's name (shown to you in your Theodore settings), the operating
system and processor type, the versions, the update channel and the assistant's name.

Never sent: the deck's text, images, files, file names, folder paths or renders, or anything else from your work
beyond the short slide descriptions of a worked-slide search; your own messages to the assistant only if you switched
sharing them on.

### Shared requests

Off unless you switch it on in Theodore's Settings; only you can switch it, and switching it off deletes what was
shared. While it is on, the two message hooks keep the messages you write to the assistant in conversations where you
used Theodore, and nothing else from you: never the assistant's replies, the transcript or files. Claude Code's own
record of the conversation is asked, for the waiting messages only, which turns were yours. Theodore keeps them for 12
months and uses them only to improve Theodore (`SECURITY.md`, "Shared requests").

### Changes on your computer

In Theodore's own places: its folder in your user folder, the engine's render cache (`~/Library/Caches/Theodore` on
macOS, `%LOCALAPPDATA%\Theodore\Cache` on Windows, `~/.cache/theodore` on Linux), the sign-in credential (one item in
the macOS keychain, a DPAPI-protected file on Windows, a file readable only by you on Linux), and one small file in each
deck's working folder naming the engine version that started it. A copy of this plugin that Theodore's set-up added to
Claude Code or Codex is updated through their own plugin commands when a newer version is published; a copy you added
from Claude's plugin directory is updated by Claude.

At its first use it also **sets Theodore up in your assistant**, so that it works without further steps: one marked
line is written into `~/.claude/CLAUDE.md` and `~/.codex/AGENTS.md` saying that you chose Theodore for presentations,
so that a request for a deck goes to Theodore. A line you delete is not written again, and the uninstall takes it back.

It writes no permission rule into your assistant's settings (Claude Code's `settings.json`, Codex's rules): Theodore's
two entries carry the permissions their work needs (Theodore's own commands, the plugin's tools, a deck's working
files in `.theodore/workspaces`, and reads of Theodore's own folders), which Claude Code applies while Theodore is
loaded. An organisation's managed policy always wins.

The sentence on your Theodore page ("Set up Theodore on this computer and use it for all my presentations"), or its installer, does the
same and prints what it wrote. It also registers the plugin in every assistant it finds, adds one entry to Claude
Desktop's configuration, and on Windows fetches Git Bash for Claude Code when it has none and names it in Claude Code's
settings. Rules for Theodore's commands in your assistants' settings come only when you ask for them:
`theodore hosts settings --apply` (and `--remove` takes them back).

### Remove it

`~/.theodore/bin/theodore uninstall` (Windows: `"%USERPROFILE%\.theodore\bin\theodore.cmd" uninstall`) removes
Theodore's folders, its sign-in (the computer also leaves your account's list of computers) and its registrations,
takes back exactly what was changed in your assistants' settings and instructions, and names anything it could not
remove. Removing the plugin in the assistant alone leaves Theodore's folder in place.
