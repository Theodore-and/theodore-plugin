# Changes

## 0.5.55

- On Windows, an update that was waiting while the computer slept, or that a newer update replaced before it started, is no longer counted as a failed update.
- Each status line Theodore sends carries the client and engine versions that wrote it, so lines a computer sends late, after an update, count against the version that wrote them.

## 0.5.54

- Theodore's service counts its own work, such as the daily cache clean-up, as running, so it no longer ends or hands over while that work is under way; a call that a service end stops says why the service ended.

## 0.5.53

- Theodore's Studio agent sets no effort of its own: a slide's designer works at the effort of the session that started it, in Claude and in Codex. Codex's instructions line no longer asks for high effort and is updated in place.

## 0.5.52

- Theodore's Studio agent asks for the texts of each step together, in one call, so a slide's designer starts sooner.

## 0.5.51

- Theodore's Claude extension (`theodore-<version>.mcpb`), built with each release: a person whose Claude account cannot have the plugin downloads it, presses Install in the Claude app, and the first use sets Theodore up.
- With the extension installed, Theodore writes no entry of its own in the Claude app's settings and never opens the "add the plugin" window.
- The install page offers the extension where an organisation does not allow plugins.

## 0.5.50

- Behind a company proxy on Windows, set-up no longer depends on how many PowerShell modules the computer has.
- The Windows installer stops at its time limit; it could run on for up to a minute.
- Launcher generation 19.

## 0.5.49

- Signing in again is no longer undone by a late answer to the sign-in before it.
- The style questions open without a "failed" line first.
- `doctor` says a part is still being set up while it is arriving, instead of calling it failed.

## 0.5.48

0.5.47 was on staging only. The card it showed in the chat is not in this version.

- Logging in and waiting for set-up are no longer shown as failed commands.
- Where plugins are turned off, Theodore says so and, if you agree, adds its parts without the plugin. Updates keep them
  current, and the uninstall takes them back.
- Set-up from a chat in the ChatGPT app finds the Codex inside the app.
- ChatGPT and Codex show Theodore's icon, colour and links.
- Launcher generation 18.

## 0.5.46

- With shared requests on, the slide previews of decks made in Codex, in the Claude app's folder chats and in Cowork are
  kept with their requests; they were left out.
- With shared requests on, what you asked in the last minutes of a session is sent when it closes; it waited for the
  next time Theodore was used.
- With shared requests on, requests typed in Cowork on Windows are found where the Claude app keeps them today.

## 0.5.45

- Opening an assistant session no longer marks its conversation as one that used Theodore: with shared requests on, only
  the messages of conversations where Theodore was used are sent. Marks made by 0.5.44 are dropped.
- A conversation continued with `claude --continue`, `/clear` or `/resume` is kept as one: your messages and the deck's
  steps no longer land under two.
- In long Codex, Cowork and Claude sessions every request is kept, not only those near the end; nothing written before
  sharing was switched on is taken from them.

## 0.5.44

- On Windows without Git Bash, Theodore's permission hooks no longer block Read, Write and Edit: when a hook cannot
  run, the tool goes ahead and asks as usual (Claude Code 2.1.295 or later).
- A render no longer lands on an engine worker that is being replaced, which could stop it after about 30 seconds.
- A command stopped because the assistant session ended says so, and is not reported as a Theodore fault.
- In Codex on Windows, updates and the background service no longer stop when the Codex session ends.
- During the beta, sharing your requests is on by default: the messages you write to your assistant in conversations
  where you use Theodore, and small previews of the slides it worked on, are sent to Theodore to improve it. Switch it
  off at any time in Settings, which also deletes what was shared.

## 0.5.43

- `update --apply` on a pinned engine says it is pinned and how to update, instead of reporting that an update is
  still downloading.

## 0.5.42

- An engine update that finds this computer's licence expired renews it and tries again, instead of failing as an
  internal error and waiting hours before the next try. When the licence cannot be used, `update --apply` says so and
  what to do, instead of reporting that the update is still downloading.

## 0.5.40

- On Windows, Git Bash's finishing step no longer leaves a false failure line in Theodore's log.

## 0.5.38

- On Windows, Git Bash for Claude Code now installs with no window, and also when Theodore was added as a plugin
  first: it begins once Theodore's runtime is ready, so the first answer is not slowed. Only one install runs at a
  time, and one that failed is not started again in the background.

## 0.5.37

- On Windows, the installer's Git Bash download unpacks where Theodore looks for it again, so Claude Code can load
  Theodore's skills on a computer without Git.
- In the Claude app's chats and Cowork, a command no longer fails now and then with "not signed in" while another
  command is running.
- After a slow first start, Theodore's background service starts again at once instead of after ten minutes.
- Set-up inside a conversation (the Code tab, Claude Code, Codex) gives the link to add Theodore in Claude instead of
  opening Claude's add window over the session.
- The link to add Theodore in Claude now says to quit and reopen the Claude app if it is open, so new Cowork sessions
  use Theodore.
- The sign-in link shown is the one the login waits for.
- On Windows, Theodore's background service now always exits after an update has handed over to the new one, once
  its last command has finished, instead of staying behind now and then.

## 0.5.34

- Plugin added alone: the line in Claude Code's instructions is written when the server first starts, once.
- After the client updates itself, the plugin update runs again under the new client at once: an update started by
  an older client no longer leaves Claude Code's copy of the plugin on an old version for up to a day, nor keeps
  quiet that it could not be updated.
- An update check that hands over to a newer client leaves the plugin update and the asset packs to that client, which
  starts them at once: the older client no longer runs them beside the new one (a packs job that failed on Windows).
- Theodore's two skills say what they deliver: the slides skill is the user's choice for every presentation, deck or
  set of slides, in any format, and delivers an editable PowerPoint file; the design skill is the method for those decks.
- The line Theodore writes in your assistants' instructions also covers any work on an existing .pptx file (reading,
  editing, reviewing or redesigning it); an existing install gets the new line at its next Theodore command.
- A copy of the plugin synced from claude.ai that is out of date is replaced by Theodore's own copy in Claude Code, and
  the update notice gives claude.ai's own update step instead of a command that cannot work there.
- The welcome in the Claude app's chats offers the sentence that has Claude use Theodore for every presentation.
- A chat's Theodore commands no longer wait without end behind one that is stuck: they answer that Theodore is busy, and a
  command that is lost says where the engine was and how it ended.

## 0.5.33

(0.5.33 was never released on its own; it ships inside 0.5.34.)

- On a new computer, Theodore answers Claude Code, Codex and the app at once while it sets itself up, so the first
  request already sees it; a tool called before set-up is done gets a short status instead of waiting.
- On Windows, setting up opens no terminal window.

## 0.5.32

- Codex: the welcome and the set-up questions come in one message, and Codex waits for the answers before it builds.
- A connection to Theodore's background service is no longer dropped when the service is slow to read its first message.

## 0.5.31

- Theodore's server tells Claude Code and the app's chats that Theodore is the user's choice for decks, before set-up
  writes its line.
- Set-up asks once whether to work with Studio; the style questions come once, at the first deck.
- Where an organisation's Claude Code settings refuse plugin marketplaces, set-up installs Theodore's two skills as
  personal skills instead; uninstall removes exactly those.
- Where a company's web filter blocks Theodore on a computer, set-up says how to use Theodore in Claude instead, in
  two plain steps.
- An update that arrives while Theodore is running a command no longer interrupts that command.
- In Codex and the app's chats, a sign-in finished on the first request still gives the welcome and the set-up
  questions at the next one.

(0.5.30 was a staging-only build and never released.)

## 0.5.29

- Windows: no console window from any child the client starts; a background plugin update no longer opens Windows Terminal windows for each `codex` step.
- Studio's build-ahead runs no longer count as the user's own applies in usage.
- After the client updates itself, the engine update follows in the same session instead of up to six hours later.
- A background plugin update now updates Claude Code's copy of the plugin and checks that the new version took.

(0.5.28 was a staging-only build and never released.)

## 0.5.27

- install page: short, readable install commands; the page-download heading and the held-command passage removed.

## 0.5.26

- On Windows, set-up, updates and uninstall run their background work with no console windows, and uninstall ends
  with one message instead of failing commands.
- An engine or client update that was interrupted is retried instead of staying on the old version; update checks
  time out after 20 seconds and a stalled one is noticed and restarted.
- Plugin updates are checked per assistant and retried if an assistant still reports the old version; interrupted
  downloads resume where they stopped.

## 0.5.25

- On Windows, the installer and the skills' launchers carry their network helpers as readable text, so an assistant
  that inspects the installer finds nothing compressed to audit before it runs.

## 0.5.24

- In Claude Code, reading and editing a deck's own files in a project's Theodore workspace no longer asks for
  permission, text in any script included; files anywhere else still ask. (0.5.23 was not released.)
- The set-up page says that everything the installer downloads is checked before it runs.

## 0.5.22

- Set-up registers Theodore with the assistants and gives its welcome within about six minutes on any network; the
  remaining downloads finish in the background, and a stalled download resumes where it stopped.
- In Claude Code, reading and editing files in Theodore's own work folder no longer asks for permission; files
  anywhere else still ask.

## 0.5.21

- In Claude Code, Theodore's own skills start without a permission prompt; every other skill still asks.
- Theodore's tool server sends every reply before it exits, and its cleanup is bounded in time.
- On Windows, the installer's messages carry a profile folder named in any script intact when another program
  reads them, and an uninstall that must be run again says so with its exit code.

## 0.5.20

- On Windows in Git Bash, Theodore's commands and the start of a session no longer wait on a network folder that
  does not answer: the launcher leaves network entries out of its search path and starts its own programs by path.

## 0.5.19

- On Windows, set-up and Theodore's commands work for a profile folder named in any script (Arabic, Cyrillic,
  Chinese and others). Before, set-up could stop with a wrong message about the network, the disk or the
  security keys.
- Behind a proxy that asks for the computer's own sign-in (NTLM or Negotiate), Windows set-up answers it for such a
  profile folder too.
- In Claude Code on Windows, Theodore's prompt and turn-end hooks start no program. On a computer whose home folder
  is a slow network share, they no longer add seconds to every turn.

## 0.5.18

- Behind a company proxy, set-up, downloads and sign-in use this computer's own proxy settings, an automatic
  configuration (PAC) file and the computer's own sign-in to the proxy included, so they work with no IT step. When a
  proxy refuses, the message names the destination and the proxy.
  The proxy path also works on a Mac whose terminal runs under Rosetta, and from Windows' command prompt for a
  profile folder whose name has an accent.
- On a company network that inspects TLS, Windows set-up and Theodore's downloads now work when the inspecting proxy's
  certificates carry no reachable revocation data: Windows' curl tries once more, checking revocation as far as it can,
  and only on that error. A revoked or untrusted certificate still stops it.
- When a company network blocks Theodore or presents a certificate this computer does not trust, set-up and Theodore's
  commands say so in one line and name the host. A web filter's block page is never taken for a download or a sign-in,
  and nothing is saved from it.
- Set-up checks the sign-in answer before it saves it.

## 0.5.17

- In Claude Code, the first deck can follow set-up in the same session: Theodore's welcome says to type
  `/reload-plugins` first, which loads Theodore there.
- The sentence from your Theodore home page now asks the assistant to download and run Theodore's installer in your
  own words, and the set-up page states only the facts of what the installer does. The page is the same for every
  reader, including a chat app's web tool.
- Uninstalling leaves nothing of Theodore's set-up behind: Claude Code's cached copy of the plugin goes too, and no log
  file is left. It says the computer's sign-in is released only when Theodore's server confirms it; otherwise it says
  the release did not go through and where to remove the computer from your account.
- In Codex, Theodore's line in `~/.codex/AGENTS.md` names Theodore's own tool on this computer, so a Codex user who
  also has Theodore's app or connector on their account is no longer sent to the app, which has no engine.
- Theodore's guide, specimen, search and status answer where Theodore's state folder cannot be written, as in Codex's
  default sandbox.

## 0.5.16

- In the Claude app's chats, Codex and Cowork, the assistant can open several worked slides of the design guidance in
  one call again: such a list always failed, so the folder chat's lead built without them.
- A file a chat may not write is refused with the extensions it may use, and the engine writes the .pptx. The refusal
  no longer tells the assistant to write the deck's script and parts itself.

## 0.5.15

- In a claude.ai chat that runs code, Theodore now works on files attached to the chat. Once your account allows
  theodoreand.ai and *.theodoreand.ai (Settings > Capabilities > Allowed websites), the chat sets Theodore up in its own
  workspace and signs that workspace in through Theodore's connector, without asking you anything: the connector gives
  the workspace a one-time pass that works only with a key the workspace made itself. Such a workspace counts outside
  your computer limit and ends after a day unused. Commands that are not deck work no longer download anything there.
- At the end of set-up, where the Claude app is on the computer and your Claude account lacks Theodore's plugin,
  Theodore opens the app's window for adding it to your account once, and says the three presses it takes (Sync, Add
  Theodore and Continue), with the link in case the window did not open.
- Set-up from the sentence no longer stops to ask whether to run the installer. Theodore's site now says beside the
  sentence what set-up does, and the set-up page tells the assistant so: the request is the go-ahead. The plugin-only
  route on that page is for a computer that cannot reach Theodore's site, and the installer's own message for that
  case names it as step 3, where it is.
- The plugin's hooks name their paths from the plugin's own folder only, as Claude's plugin directory requires. A copy
  of Theodore installed from Claude's directory is recognised as your Theodore: nothing asks you to register or update
  it.

## 0.5.14

### Security

- In the Claude app's chats, Codex and Cowork, the boundary Theodore puts around a deck's own code is tighter: it
  can no longer leave its folders through links, threads, other programs or the paths it is given. Deck code in
  Claude Code runs with your own rights, as before.

- In Codex, the slides of a deck can be designed one per sub-agent, as in Claude Code: Theodore's line in
  `~/.codex/AGENTS.md` now says that its method's request for a designer per slide is a request for sub-agents, which
  Codex starts only where its instructions ask for them. Codex is also told that a Theodore answer reaches it only as
  far as its script returns it, that a designer starts at high reasoning effort, the effort Theodore's designer runs
  at in Claude Code, and that Codex runs a few designers at once. Claude Code's line in `CLAUDE.md` is unchanged.

- Setting Theodore up asks for one approval instead of five on Windows, and one instead of two on macOS and Linux
  (with the sentence from your Theodore home page, which now carries your computer's install command). Each install
  command is one line on every system: it downloads the installer, checks it against the SHA-256 written in the line
  and runs it only when they match. Windows used two separate commands since 0.4.0, and assistants read the downloaded
  installer between them.

- Theodore's welcome, `theodore hosts register` and `theodore doctor` say how to reach it from the Claude app's chats:
  where the app is on the computer and your Claude account lacks Theodore's plugin, they give the one claude.ai link
  that adds it, and they say plainly what works there (chats while the app is open on this computer; a file attached
  to a chat is not reachable yet: name the folder it is in). A copy of the plugin on your Claude account that is older
  than the current one is named, with "Sync automatically" to keep it up to date.
- When Claude Code resumes or compacts a conversation that never used Theodore, Theodore's hook ends at once instead
  of starting its runtime (it took 12 seconds on some Windows computers, past the hook's limit).
- Theodore's own daily cache clean-up no longer counts as your activity, and a session the Claude app opens in
  Windows' own folder is no longer watched for decks.
- In Codex and in the Claude app's chats and Cowork, Theodore follows its full design method: these routes added a
  shorter build loop of their own to the design guidance, and the assistant followed it instead of the method.
- On Windows, slide pictures made from Codex and the Claude app have their text again: these routes could not read
  the system's and Office's font folders. Decks made there are labelled with the assistant that made them.

- In the Claude app's chats, Codex and Cowork, Theodore no longer adds its own short step list to its answers: the
  design guidance alone sets the method (parts, the review), as in Claude Code. A Windows chat's previews show their
  text again: the fonts folder is allowed in every spelling, and Office's cloud fonts too.
- On Windows, decks made from the Claude app's chats and Cowork can place the icon packs' icons again, and Theodore can
  show an icon's picture: inside the Claude app the icons' cache folder was reached under another name than the one
  allowed.

- Theodore's texts and specimen sheets are read in fewer calls: a guide call takes up to 16 sections (the plugin's
  tool, the chat's guide action and `theodore guide <skill> <section> ...`) and a specimen call up to 8 sheets (one
  request of the service each; a guide list past what one request takes goes as two sent together).

- When Theodore's service asks one computer to slow down for a moment (many design steps reading at once), a text or
  sheet call waits that moment out itself and asks again, at most three times within 90 seconds, instead of
  answering at once that the assistant should wait and try again; past that it answers as before.
- Two installs of the same asset pack at once no longer break each other ("internal error in packs"), and a file
  that goes missing during an install is fetched again.
- Theodore's local service wakes less often between calls, so it uses less of the computer while you are not
  making a deck.

## 0.5.13

- Theodore's own tools no longer ask for permission after the first request of a conversation.

## 0.5.12

- Uninstall removes Theodore's working files too: earlier versions left the work folder, with deck outlines and caches.

## 0.5.11

- Shared requests: a request that loaded one of Theodore's skills is kept again. 0.5.10 judged a turn by every line
  Claude Code wrote under it, and the skill's own text, written there too, made the request look like Claude Code's;
  the first line that says who sent the turn now decides.
- An uninstall made while a background job of Theodore's is starting leaves no folder behind: a job never makes
  Theodore's folder, its state or its logs again once they are gone.

## 0.5.10

- Shared requests keep only the messages you write. Claude Code also sends turns of its own into a conversation (an
  agent's result, a message from another session or a teammate, a scheduled prompt, a command's output), and 0.5.9
  kept those too. Now each message waits until Claude Code's own record of the conversation says who sent it (a new
  hook at the end of each reply looks up the waiting messages there, and nothing else), and only yours are kept; a
  slash command is kept as you typed it.
- A new sign-in learns at once whether you share your requests (it used to wait for the first licence refresh, hours
  later).
- Signing out a moment after a sign-in no longer removes Theodore's engine and packs. The service refused the sign-in
  the logout had just given back, and Theodore took that for its access ending; a refusal of a sign-in this computer no
  longer holds now changes nothing.

## 0.5.9

- Each usage count now says which assistant ran the command and which of its conversations it belonged to: an id made
  on this computer from a random value kept here and the assistant's session id, which is never sent itself. Counts
  from engine 1.0.0-rc.46 on (the `check` command, Studio parts and the names of the checks that stopped a build) are
  sent as they are written.
- If you choose to share your requests (off unless you switch it on in the portal's Settings), the messages you write
  to Claude Code in a conversation where you used Theodore are sent to Theodore, from that conversation's start. Never
  the assistant's replies, the transcript or files. Messages of a conversation that did not use Theodore are deleted
  from this computer after 24 hours without being sent; switching sharing off deletes everything waiting. With sharing
  off, the plugin's new prompt hook only checks that one file is absent: it starts nothing.

## 0.5.8

- Theodore's runtime follows engine 1.0.0-rc.45, which needs Node.js 24.22 or later (the runtime ships 24.22.2). No
  package changed. 0.5.8 also carries everything in 0.5.7.

## 0.5.7

- Theodore finds the worked slides that fit a deck. For each slide, the assistant describes the layout it needs in one
  line; Theodore returns the closest worked slides, then shows the ones the assistant picks on one contact sheet. It
  works the same in Claude Code, in the Claude app (chats and the Code tab), in Codex and from the command line.
- A search sends only those one-line layout descriptions, written without the deck's names, figures or subject, and
  each slide's kind of argument. Nothing of it is kept, and nothing of it is written to disk.

## 0.5.6

- A command whose output an assistant stops reading part-way (for example `theodore guide pptx | head`) now ends
  cleanly with the command's own result. Before, it could wait without end, print an error, or report a fault to
  Theodore that was not one.

## 0.5.5

Fixes from real work on 0.5.4, and Theodore from the Claude app's chats.

- In the Claude app, Theodore works from a chat with a folder: a plain request builds the deck with Theodore's engine on
  the computer. Pasting the install sentence in a chat gives one link that adds Theodore's plugin to the Claude
  account; the app then sets Theodore up on the computer and asks once for a browser sign-in. The chat tool accepts
  every command the guidance teaches, returns the slide pictures, finishes a sign-in started from a chat, and waits for
  a slow first download.
- Theodore registers with the Claude app's own Claude Code (the Code tab), which is not on PATH, and with every Codex
  version in the way that version installs a plugin; a Codex before 0.122 gets one line asking for an update. A
  computer already missing the registration gets it at its next command.
- One copy of Theodore per assistant: the account's plugin in the Claude app, Theodore's own copy in Claude Code.
- A condition of the user's computer (an assistant absent or too old) is noted, never filed as a Theodore fault.
- Updates are checked by the clock at every way into Theodore (any command, the tools, a chat), so a computer is never
  more than six hours of use behind.
- On Windows, answers carry deck text exactly; 0.5.3's plain-text folding changed quotes, dashes and bullets.
- `theodore <command> --help` prints that command's form.

## 0.5.4

- When a new version of Theodore is published, a computer starts its update within seconds of its next quiet moment,
  instead of at its next six-hourly check, so it never runs an older engine with newer guidance for hours.
- If the guidance an assistant loaded is newer than the engine on the computer, Theodore says the engine update is on
  its way and the work can go on, instead of asking to load the guidance again.
- A guidance sheet whose contents changed with a new version is replaced, instead of stopping on "holds other bytes".

## 0.5.3

Fixes from real work on 0.5.2: updates that cancelled running commands, one stuck command holding others, and a way
to wait for a long command.

- An update of Theodore no longer cancels a command that is running: the previous service finishes it and then stops,
  and the new one starts only the new engine, after the engine update has landed.
- A command no longer waits behind a stuck one on the same deck: it waits while the command ahead is within its normal
  time, then answers at once that the engine is busy, with how long and with what.
- `theodore wait <call-id>` waits for a command that answered "still running" and returns its answer; that answer now
  names the exact command.
- When a command reaches its time limit, the answer says what happened, that Theodore restarted its engine and filed a
  report, and what to do next; the report carries where the engine was.
- `theodore --version` prints the versions.
- On Windows consoles, warning signs and arrows print as plain text instead of garbled characters.

## 0.5.2

Fixes from the first real jobs on 0.5.1.

- A fault in the engine, a command the service had to stop, an engine lost during a command, and an error in one of
  Theodore's background jobs now file a bug report themselves, once a day per fault and without slowing the command;
  the account's switch for automatic reports still turns them off.
- A slide's apply in a deck in parts that never ends is stopped after 5 minutes (the lead's apply keeps 15), and the
  answer says to undo the last edit of the slide's code rather than run the same command again.
- `assets show --render` answers with its previews as pictures, as `render` does, so the assistant sees them in the
  Claude desktop app too.
- An interrupted download of Git for Windows is started again; every command had stopped resuming it.
- Registering Theodore with Codex says what Codex rejected, and tries the other form Codex documents.
- `theodore packs` and `theodore packs list` show the packs' status.

## 0.5.1

Theodore keeps its engine running between commands, its short command starts in a few milliseconds on macOS and Linux,
a deck in parts is built while it is being designed, and Theodore no longer uses LibreOffice.

- Behind Theodore's tool and its short command, a service keeps Theodore's engine running (engine 2.0), so a command
  no longer starts the engine and its libraries each time. Several commands at once run side by side: the service
  grows to about one engine per core under load, shrinks back when idle, and stops a few minutes after the last
  session ends. With an earlier engine, the service runs each command as before.
- A command goes at once to an idle engine, preferring one that has finished warming up. When several parts are
  designed at once, the service warms only the engines they need.
- A deck in parts (engine 1.0.0-rc.37): as each part's slides are saved, the service builds them ahead on an idle
  engine, and the lead's apply takes what was built ahead instead of building it again. A build ahead never takes the
  last idle engine and never runs while a command waits. Several parts prepared at once are built together.
- A deck's next commands go to the engine that already holds it, so they no longer read the deck afresh elsewhere.
- A session opened in a folder prepares what the engine reads from that folder's decks and templates while the request
  is being written, so the first `pptx start --from` usually finds it ready.
- The tool's answer to an apply holds the pictures of the slides it changed, and to a render the pictures asked for,
  so they reach the assistant without opening files.
- In the Claude desktop app's chat, the engine builds and draws slides on several threads, as it does elsewhere.
- The design guidance comes in one request per call, on a kept connection, and its texts are held only in memory,
  never written to disk.
- On macOS and Linux, `theodore` is now a small native program that hands each command to the service, with no shell
  or Python to start first. Windows keeps its launcher until a signed program is available: on a modest 2-core Windows
  PC a command answers in about 100 ms (about 285 ms through Git Bash, as Claude Code runs it).
- A connection the server had already closed is no longer reported as offline: the request goes on a new connection.
- A request the server answers with a passing error (500, 502, 503 or 504) is sent once more after a second, and
  nothing already received is lost.
- A command never waits forever. If the engine stops during a command, the service notices at once: a command that had
  written nothing runs once more, and one that may have written says so instead of guessing. A command still running
  at its time limit is stopped with the same answer.
- Theodore no longer uses LibreOffice. On a Windows PC without PowerPoint that saves a 373 MB download (1.6 GB
  installed), on a Mac about 300 MB (0.9 GB installed), and a copy an earlier version downloaded is removed on first
  run.
- Theodore's runtime is updated for engine 2.0: it no longer carries the two libraries 2.0 stopped using.
- Theodore starts its second worker once a command has answered, never beside it.
- When an engine is installed, Theodore starts it once, so the first command ever doesn't pay that start (the install
  takes about 3 s longer).

## 0.4.34

Every Theodore command starts faster, most of all on Windows, and the design guidance answers side by side. Setting
Theodore up changes no permission setting and needs no restart of the app.

- Setting Theodore up writes no permission rule into the assistant's settings. The two skills carry the permissions
  Theodore's own work needs (its short command and launchers, its tools, edits inside a deck's workspace, reads of
  Theodore's own folders), so its commands run without a rule; a person who wants the rules written can still ask
  for them (`theodore hosts settings --apply`).
- The set-up no longer asks to quit and reopen the app. The first deck goes in a new conversation, where Theodore's
  skills are loaded from its start (in Codex, a new session). The installers keep the registration's own output out
  of what the assistant reads, and the set-up page asks for its installer line to be run on its own.
- When Theodore is ready, the welcome, `doctor` and `status` say in one sentence whether Studio is on, instead of
  asking and waiting for an answer.

- `theodore …` starts Theodore's client straight from its own Python: the short command and the launchers in the
  skill folders start no other program once Theodore is set up. In Git Bash a command started about twenty small
  programs before the client (about a second on a fast Windows computer, several seconds on a laptop whose security
  software checks every program that starts); on a Mac, eighteen. The shell then hands over to the client instead of
  waiting beside it, so in Git Bash no second copy of it starts. The full launcher still runs whenever something it
  needs is missing, and on first use.
- A command to the engine loads only the parts of Theodore's client it uses: not the network, the archives, the
  signature checks or the command table (tens of milliseconds a command on the Windows test computer).
- A command on a deck no longer reads the deck's whole script to learn which icon, flag, map or background libraries
  it needs: once every library is installed (always, after the first minutes) it reads nothing. That read took most of
  a `slide list` on a large deck (1.4 s of 1.7 s on the Windows test computer).
- The engine runs on Theodore's own Python directly, one program fewer per command on Windows.
- A command that fails no longer starts the engine a second time to learn whether the licence refused it: the answer
  is read from what the engine printed.
- The engine's help (`pptx --help`, `pptx <verb> --help`) is printed from a copy kept beside the engine after its
  first time.
- Nothing on a command's own time waits for the network or reads more than it needs: usage counts go in a background
  send, which waits longer after a failed one (from 15 minutes up to 6 hours); an engine command reads no stored
  sign-in while the licence holds (on a Mac each read started a keychain program); where LibreOffice is installed is
  remembered for an hour; each command takes a fixed lock file instead of creating and deleting one; and specimen
  sheets older than an hour still go at the next command, without listing the temporary folder on every command.
- The design guidance's tool server answers each call as it comes, side by side with the others (five designers'
  calls used to wait for one another), over connections kept open between calls, with the sign-in read once. It opens
  five at its start, each set up on its own, so calls made at once no longer wait for one another's connection. Every
  call still asks Theodore's service for its text or sheets, so a computer whose access ended is refused at its next
  call; an unchanged text or sheet costs one short exchange and no new connection.
- Many designers starting at once on Windows no longer get "THEODORE OFFLINE" when the connection is fine. Windows'
  certificate check could fail under that load, and the code that freed its result then crashed, which was read as a
  network failure (two of nine designers in a session on 24 November). Now the check is tried again; if it still
  fails, the same check runs through Python's own TLS against Windows' certificate store; a failure that is this
  computer's own is answered as an internal error, which Theodore reports to itself, never as a lost connection. The
  design guidance's tool server also writes its files safely when its calls run side by side.
- The deck-design skill's description ends "... data or file mechanics alone.", as the engine's: a request that
  mixes figures with new slides is design work too.

## 0.4.33

- The Studio agent reads, for its slide, Theodore's design text and build text first, then the steps for one slide from the design text (`in-a-part`), and each text those steps name at the step that names it, from the design text or the build text. Its description says the message that starts it comes from the design text's deck steps. This is the reading list of Theodore's next texts (the engine's `agents/studio.md`), where the steps for one slide move into the design text. Where the design text has no text named `in-a-part`, the agent follows the texts its message names, as before.
- A plugin update is used from the assistant's next session, so this version goes out ahead of the texts that rely on it.

## 0.4.32

- A slide's designer who names a text that does not exist is now shown only the texts a designer can read. The list was taken from the text written for the whole deck, so it named texts that are not for one slide, and asking for one of those was then refused.
- The line at the top of the build instructions that says how to read a text they name now gives a slide's designer the command with `--role slide`. Without it, a designer who followed the line was given the text as written for the whole deck. What the assistant leading the deck sees is unchanged.
- A worked example is fetched by its exact name even though the list of sheets no longer names it: `specimen worked-<...>.jpg` and the tool server's `specimen` ask the service for it, and the tool server's description of its arguments accepts such a name. A worked example's name that does not exist is answered with a line saying the worked-notes text gives the exact names, instead of a sheet of another kind offered in its place.
- A sheet can be asked for as the texts link it: `specimen specimens/<file>.jpg` is the same as `specimen <file>.jpg`, in the launcher and in the tool server. A text was already read by its link (`guide deck-design <name>.md`).
- On Windows, installing Theodore right after uninstalling it no longer fails with "the disk may be full": the uninstall's cleanup renames each folder before it removes it and stops before it can touch anything a new installation writes, and the installer and the launchers wait for it to say so (at most a minute, and only when an uninstall had just run) instead of pausing five seconds, and should it still fail, it says an uninstall is finishing and to run the same command again in a minute.
- Uninstalling Theodore stops only Theodore's own programs: a background download's record could still hold the number of a process that had ended, and the computer may give that number to another program, which the uninstall then stopped; now a recorded process is stopped only when it runs from Theodore's folder and was already running when its record was written, never the program that started the uninstall or anything above it, and a finished download's record no longer keeps a number.

## 0.4.31

- The Studio agent carries its own reading list: Theodore's design text, its build text and the steps for one slide, each read for a slide's designer. It used to take the commands from the message that started it, and that message is written by the assistant from a text the assistant itself holds; on 2026-11-22 some assistants ran those commands themselves and built every slide alone instead of handing the slides out (two full builds on Windows that day). With the list in the agent's own instructions, a later version of Theodore's texts can stop naming the commands to the assistant at all. Until then nothing changes for a deck: where Theodore has no text named `in-a-part`, the agent follows the texts its message names, as before.
- A plugin update is used from the assistant's next session, so this version goes out ahead of the texts that rely on it.

## 0.4.30

- A specimen name that is not a sheet no longer costs the other sheets of the same call. Every sheet that exists is delivered and its path printed; after the paths comes one line for each name that is not a sheet, naming the nearest real names: the same words in another order (`tables-the-range.jpg` is `range-tables.jpg`), or, for a close-up's code in a gap of its numbers, the codes of that family that exist. Only when no sheet at all is delivered does the call fail, and then it names the nearest names. Until now one wrong name failed the whole call with "a wrong command" and a pointer to `help`, which lists no sheets. Seen on 2026-11-22 in the conversations of first-deck runs: two calls lost seven and three valid sheets that way. The tool server's `specimen` answers the same way.
- Designers working side by side no longer remove each other's sheets. A designer refused a sheet because its working folder holds every place a sheet may go removed every specimen folder on the computer, as a sign-out does, so a sheet another designer had just been given was gone when it opened it (seen once on 2026-11-22: a path printed, gone less than a second later). That refusal, and the one for automatic reports being off, now remove nothing; a sign-out, a refused account and a paused channel still remove every sheet. A call that fails after it has written a sheet also keeps that folder until its hour is up, since another call may already have been given that sheet.
- The line that says how the design instructions' links are read now comes first in the instructions, after their front matter. For an account with Studio on, the instructions are longer than one answer holds, and the cut took their end, where that line was. An instructions text cut for length now says so on its first line, and says where to read the rest.

## 0.4.29

- Each slide's designer (the Studio agent) works at high effort, whatever effort your session is set to. Versions 0.4.10 to 0.4.12 asked for the same; 0.4.13 to 0.4.27 left effort to the assistant's own setting.
- The two loaders carry the same line (`effort: high`). The assistant applies it to the rest of the message in which Theodore is loaded, and a later message runs at the effort you set. Measured on 2026-11-22 from the effort the assistant records for each step: Claude Code 2.1.329 did this; Claude Code 2.1.292 applied the line only when a loader was called by name (`/theodore:deck-design`, `/theodore:pptx`). On both, every step of a designer ran at high.
- The Studio agent reads Theodore's texts with the commands its message gives. It used to load both instruction sets whole, which gave each slide's designer the text written for the whole deck (measured on 2026-11-22: every designer in six did).

## 0.4.28

Staging only: what 0.4.29 holds, with a changelog and a README that said the loaders raise the effort of the turn in which the assistant loads them. Measured, they do not; 0.4.29 says what happens.

## 0.4.27

- The first lines of Theodore's build instructions no longer name the build API or say to read it first. They said "the build API and its references ... (pptxgenjs first ...)" since 0.4.22. An assistant asked for a deck then read the build API before it had prepared the deck's slides, and the ones that did built every slide alone instead of giving each slide its own design pass. The manual names each of its texts where it is needed; the line now only says how a text it names is read.

## 0.4.26

Staging only (with engine 1.0.0-rc.30, which was not released): long texts in parts in Claude Code, the line on links first, the Studio agent's reading route, sheets as images to open. Not in 0.4.27.

## 0.4.25

- A settings file of the Claude app that starts with a byte-order mark is read all the same (Windows PowerShell and some editors write one). 0.4.24 (staging only) refused such a file as not valid JSON, so Theodore's entry for the app's chat was not written, and an installation that was following the app to its new folder gave up there.
- When Theodore's entry leaves the folder the Claude app no longer reads, a settings file there that held that entry and nothing else is removed, whichever of its records names it. 0.4.24 could leave it behind with an empty list.

## 0.4.24

Staging only; everything in it is in 0.4.25.


- `theodore uninstall` and `theodore logout` tell the Theodore service that the computer is leaving your account, so it no longer counts as one of your account's computers. Before, only the sign-in on the computer went: the account kept listing the computer as logged in, and after ten installs, each of them uninstalled, a new install was refused with "this account already has 10 computers logged in". The call takes a few seconds at most and never stops an uninstall: without a connection the computer stays listed until you remove it in Settings, under Computers and assistants.
- Specimen sheets open for an assistant that was started in your own user folder, where a terminal opens. On Windows that folder contains both places a sheet may be kept (the temporary folder and Theodore's cache), and the rule that a sheet is never put inside the working folder refused every one: the design went on without them. From your user folder itself the sheets now go to Theodore's own cache folder, the one they go to from a project folder, private to you as before. Everywhere else nothing changes: a sheet is never put inside a project folder, and a folder above your user folder is still refused.
- `theodore specimen` asked for a text of the guidance (a name ending in `.md`) answers with the command that reads that text.
- Windows: Theodore follows the Claude app to where it now keeps its settings. Since its update of November 2026 the app keeps its data in `%LOCALAPPDATA%\Claude-Data` and no longer in the folder inside its package. A set-up made after that update wrote Theodore's entry for the app's chat into the old folder, which the app no longer reads, and said the Claude app was registered. The entry is now written where the app reads it; an installation whose entry is in the old folder puts it right at its next command; and the uninstall removes the entry from the file the app carried to its new folder.

## 0.4.23

- A text read in parts comes in the fewest parts that hold it, about even in size, cut where a `## ` heading begins when one lies where a cut may fall and otherwise at a line end. In 0.4.22 (staging only) the build API came as three parts on a Mac, the first one its opening paragraph alone, because its first section was just over one part; an assistant that reads a first part of a few lines may not read on. It is two parts now, on every system.

## 0.4.22

- Every text of the engine's manual is read through Theodore's launcher, in parts that fit one answer of the assistant: `theodore guide pptx` for the main text and `theodore guide pptx <name>` for another, such as the build API (`pptxgenjs`). Before, the manual pointed at files in the engine's folder. An assistant that read the build API in one command was shown only its first 2 KB by Claude Code, because the file is longer than Claude Code shows of one answer, and then built slides without it; asking the launcher for it by name answered "no such section". Now the name works, the text comes in two parts that end at its headings, and the manual's pointers are the commands that print each text. A name the service does not serve is read from the installed engine's own file, also with no connection; a name that is no text lists the ones there are.
- From engine 1.0.0-rc.29 the service serves the manual and the engine no longer brings it as files. The commands are the same.
- Set-up no longer ends with `RETRY` when another assistant on the computer cannot take the plugin (an old Codex, for example) while the assistant you are using took it. It ends ready, says in one sentence which assistant was left out, and so shows its welcome and asks about Studio as every set-up does. A failure in the assistant you are using is still a failure.
- A long text printed in parts is cut where a `## ` heading begins whenever it has such headings, so a part holds whole sections.

## 0.4.21

- A plugin added with the Claude Code or Codex command alone sets itself up at its first use again, as it did up to 0.4.17: Theodore's own commands run without a prompt, and a request for a deck goes to Theodore without naming it. Versions 0.4.18 to 0.4.20 left this to the installer, so a person who added only the plugin was asked before every Theodore command and had to name Theodore. Every way of installing now ends the same. `theodore hosts settings --remove` still takes the settings back and keeps them off, and a line you delete from `CLAUDE.md` or `AGENTS.md` is still not written again.
- The documents say so: the plugin's README, `README.md` and `SECURITY.md` list what the plugin sets up at its first use and how to undo it.

## 0.4.20

- Documents only, for engine 1.0.0-rc.28. On Windows, LibreOffice now also stays running for up to 10 idle minutes after a command, as on macOS and Linux; the documents said Windows kept none. They also describe the PowerPoint check on a Mac (`pptx doctor --powerpoint`), which no document mentioned: it opens a copy of the deck in your own PowerPoint, puts that copy in PowerPoint's temporary folder and deletes it afterwards, answers a repair prompt with Cancel, and quits PowerPoint only when it started it and no presentation is open.

## 0.4.19

- Documents only, for engine 1.0.0-rc.27. `README.md`, `SECURITY.md` and the plugin's README now say that two helpers of the engine outlive the command that started them and stop by themselves (its own helper process, up to 30 idle minutes; from rc.27 on macOS and Linux the LibreOffice it started, up to 10 idle minutes), and that on a Mac the engine sets two of LibreOffice's own preferences, which an uninstall leaves behind, with the two commands that remove them. The first of those settings has been written since engine 1.0.0-rc.18 and was not mentioned anywhere.

## 0.4.18

- A plugin added with the Claude Code or Codex command alone, without Theodore's installer, no longer changes anything in an assistant's settings or instructions by itself. Before, its first use added the permission rules for Theodore's commands, the short command `theodore`, the Codex rules file and the line in `CLAUDE.md` and `AGENTS.md` that names Theodore for every presentation, although nobody had asked for them. They now come only with the set-up a person asks for (the sentence on their Theodore page, or the installer), which works as before. By hand, `theodore hosts settings --apply` adds the host settings and `theodore hosts register` the rest. An install that already has them keeps them.
- The plugin's own README now lists everything the plugin runs, fetches, sends and changes. It was out of date: it said the plugin had no hook (it has one, for Claude Code) and that its tool-server files were empty.
- `README.md` and `SECURITY.md` now describe two things the installer does that they did not mention: the line it writes into `~/.claude/CLAUDE.md` and `~/.codex/AGENTS.md`, and, on Windows, the Git Bash it fetches for Claude Code (from Theodore's download host, otherwise from Git for Windows' release on github.com) with the Claude Code setting that names it. `SECURITY.md` no longer mentions an image search: the engine has none and makes no network calls.

## 0.4.17

- Windows: removing Theodore no longer leaves an empty `Theodore` folder under `%LOCALAPPDATA%`. The engine keeps its cache there; since Theodore's own folder moved to the user's profile, the cache's folder stayed behind after an uninstall.

## 0.4.16

- A report's text is cleaned on the computer by the same rules as on Theodore's service: long hexadecimal values and base64 values are now removed before the report leaves, as the service already did on arrival.
- Windows: Theodore's files are unpacked by several writers at once. On a computer that checks every new file, as Windows does, unpacking the runtime took a third less time in our test (28 seconds to 19); the files written are the same, one for one.
- When Theodore's service has taken as many requests of one kind as it allows for an account in an hour, the answer says so and says when the next one can go. Before, it said the service was busy and to try again in a moment.

## 0.4.15

- Windows: Theodore now lives in your user folder (`%USERPROFILE%\.theodore`), so an install made from the Claude desktop app is found by every assistant on the computer. Before, the app kept it in a private folder of its own. An install made earlier keeps working where it is; setting Theodore up again moves it and removes the old copy.
- An update also brings Theodore's launcher up to date, so a launcher fix reaches a computer with the update that carries it.
- The installer no longer ends with an error code when a download is only still running, and when the engine could not be set up it says so, with the reason, instead of "still being set up".
- A deck built slide by slide stays on one engine: a slide's folder follows its deck. An engine that a deck used in the last 30 days is never removed. `theodore repin <deck folder>` moves a deck and all its slides to the current engine in one step.
- A report the service cannot take at that moment is kept and sent later by Theodore itself; nobody is asked to try again.

## 0.4.14

- Windows, installed from inside the Claude desktop app: the engine installs. The app keeps what its commands write in a folder of its own, and Theodore's link from the engine to its runtime pointed outside it, so the set-up ended with "lacks the Node module acorn".
- Windows: a command whose text holds a line break no longer runs again and again. `report` takes long details from a file (`--details-file`) or from standard input (`--details -`).
- An internal error is reported to Theodore by Theodore itself, once, with technical content only. The assistant is no longer told to send a report or to ask about one.
- The set-up page an assistant reads is shorter and offers no choice to make.
- When an engine cannot be linked to its runtime, the message says so, with both folders.

## 0.4.13

- On Windows with PowerPoint and no LibreOffice, doctor and the installer's answer say PowerPoint turns decks into slide images, and no longer say LibreOffice is needed or offer to install it.

## 0.4.12

- The Studio agent says where it applies, so an account with Studio off is not handed it.

## 0.4.11

- Theodore's Studio agent and its instructions no longer ask for an effort level: effort is the session's own
  setting, as before 0.4.10. The Studio agent stays.

## 0.4.10

- Theodore brings its own Studio agent and asks for high effort when its instructions load, so Studio's design pass
  runs whatever effort the session is set to.

## 0.4.9

- After a set-up that ended with a sign-in link, finishing that sign-in now also starts the download of the
  PowerPoint engine when it is not installed yet, in the background, as the installer does. The welcome then comes
  with the first `status` that says Theodore is ready (in Codex, at once, with its line about the download), so the
  first deck no longer waits for the engine. If the download cannot be started, the sign-in still succeeds and the
  welcome is given as in 0.4.8. A computer that already had its welcome is not changed.

## 0.4.8

- When set-up ends with a sign-in link (the one-time code was more than an hour old, or missing), finishing that
  sign-in now gives the same short welcome the installer gives, once per computer: if the download is still going on,
  the welcome comes with the first `status` that says Theodore is ready (in Codex, at once). A computer that already
  had its welcome, signing in again later, is told only that it is signed in, as before.

## 0.4.7

- The welcome is the last thing the assistant is given (a staging run: an assistant finishes its tool work before it
  speaks, and built its own closing from the last answer). While the download is still going on, the installer only
  sends it to `status --wait 100` and marks the welcome owed (`state/welcome.json`); the first `status` that says OK
  gives the welcome, once. When nothing is downloading, and in Codex, the installer gives it as before. Its NEXT says
  the welcome is the whole closing message. Exit codes unchanged.
- 0.4.6 reached staging only; 0.4.7 is the first of the two to reach production.

## 0.4.6

A short welcome after set-up, and Studio from the assistant.

- The installers end with the client's `welcome` (not for assistants): a status whose TELL THE USER is at most five
  short lines (a welcome, what Theodore now does, a first thing to ask for, Studio once, and only when it applies a
  new session or a last download), and whose NEXT tells the assistant to give it in the same conversation. Codex's
  "run nothing more in this session" and the still-downloading `status --wait 100` are kept in its NEXT line. When
  not every assistant was registered, or the welcome cannot be given, the ending is as before.
- Studio is mentioned only when the account has it on, in its plan and honoured by its guidance (`GET /v1/studio`,
  four seconds at most; any failure leaves it out), and only once per computer (`state/welcome.json`).
- `theodore studio` says whether Studio is on; `theodore studio off` and `theodore studio on` change it for the
  account (`PUT /v1/studio`, the portal switch's own change). A plan without Studio changes nothing.
- install.md: step 3 says to give the welcome and follow its NEXT; step 4 is gone (the welcome says when a new session
  is needed). Launcher pins re-synced; the launcher scripts are unchanged, so the generation does not rise.
- Studio is described by what it means for the plan, with no claim about time or size: on, each slide gets a deeper
  design pass, which uses more of the AI plan; off, slides get a simpler design pass that uses less of it.
- After a resume, the line that names the versions says each label once when the engine and the design text moved
  together: "as 1.0.0-rc.18; the current version is 1.0.0-rc.19".
- The plugin has an icon (lane BRAND): `plugins/theodore/logo.png` (512 x 512), named by `"icon"` in both plugin.json
  files (`claude plugin validate` accepts the field). tools/sync_launchers.py publishes images as they are.

## 0.4.5

The assistant loads Theodore's instructions again after its conversation was compacted or resumed (lane P045).

- After a compaction, Claude Code keeps the start of each skill's text (its first 5,000 tokens) and none of the
  commands' output. Theodore's skill text is a short stub whose first line brings in 20,000 to 33,000 characters of
  instructions, and the stub's own sentence saying how to load them again came after them, so it was cut. A resumed
  conversation holds the instructions as old as their first load (a real session ran five days on a version nine
  releases old).
- The session note: when `guide <skill>` (the entry text or a section) or `skill <skill>` prints instructions and the
  command carries Claude Code's session id (`CLAUDE_CODE_SESSION_ID`, set for every command Claude Code runs), the
  client notes the skill, the version it served and when, in `state/sessions.json` (written whole under a lock, at most
  200 sessions, none older than 30 days). Without a session id nothing is noted. The tool server's answers are not
  noted.
- One hook, `hooks/hooks.json`: `SessionStart` for `compact` and `resume` runs the launcher's `session-start`. For a
  session the note says loaded Theodore's instructions, it prints one paragraph saying to load them again (naming only
  the skills that session loaded) and to read the deck's design note again: after a compaction always, after a resume
  only when a newer version of what it loaded is current. A resume of such a session asks the service once for the
  current versions (the release manifest, two seconds at most; on any failure the last update check's values stand); no
  other case uses the network. Anything else, a bad input, no home or a missing client prints nothing; it always exits 0.
  The command line is `sh "<plugin>/skills/pptx/scripts/theodore" session-start; exit 0`, so where Claude Code runs it in
  PowerShell (Windows without Git Bash, where Theodore does not load anyway) it ends with exit code 0 and no output.
  Theodore never opens the conversation: the hook decides from the note alone.
- The launchers answer `session-start` before anything else: with Theodore not set up, nothing is created, downloaded
  or printed, and the exit code is 0; once set up, what the client prints when it succeeds. Launcher generation 12.
- `pptx start` and `pptx apply`, in a session that loaded the design instructions, say once per version, in one line on
  standard error, when a newer version of them is current and how to load it; `pptx start` in a session that did not load
  them says once how to load them. Standard output stays the engine's own (one JSON object when piped).
- The stubs: one paragraph before the injected instructions says to load them again with `theodore guide <skill>` when
  they are cut short or gone; the sentence that said so after them is removed. The Windows cmd line of the stubs ends at
  its command again (since 0.4.1 the next sentence was joined to it).

## 0.4.4

Three filed reports, all in the client.

- From a chat, an icon named by words is found again (TR-X7W78H). Every Node process the engine starts for a chat runs
  under Node's permission model with Theodore's guard loaded first. Node started with inline code (`node -e`, as the
  engine resolves an icon named by words) loads a `--require` file only when it may read it, and the guard's own file
  was not among the readable paths: the process stopped with ERR_ACCESS_DENIED before any code ran, so `assets show
  icons <words>` failed while an exact id worked. The guard's file is now readable. Nothing else is: the network stays
  closed and a deck script still cannot start `node -e`.
- From a chat, the build manual's own sections can be read (TR-G78T5N). The manual sends the assistant to its served
  section `slide-parts`; the chat tool's `guide` action answered for the design guidance only, a chat has no launcher,
  and the section is not on disk, so it could not be read at all. The action now looks for a section in the design
  guidance and, when that has none of that name, in the build instructions; a name neither has gets the same answer as
  before. The two sentences of the manual that name a launcher (the links sentence of the service's launcher form,
  and "call the Theodore guide tool with skill ... (or run the launcher: ...)") are said for the chat tool. The tool's
  schema is unchanged apart from the words of the action's description.
- A sheet folder another call is filling is no longer removed (TR-S9N9N8). Every call first removes sheet folders older
  than an hour, with the time it read at its start, and treated any folder dated ahead of that time as not to be
  trusted. A folder another Theodore call made, or put a sheet in, a moment later was therefore removed under that
  call, whose next sheet failed with `INTERNAL FileNotFoundError` naming a sheet of the batch (seen on Windows with
  several agents fetching sheets at once; possible on every system). A folder up to a minute ahead of the clock is now
  kept, as the launchers' own sweep already did; one dated further ahead still goes. A folder that does go while the
  sheets arrive (an uninstall, a sign-out in another window) is answered as a retry, not as an internal error.
- The check runs its platform jobs in four lanes and its suites in four processes by default on a machine with 8 or
  more cores (the whole check in about 16 minutes against about 60), the Linux jobs on the standing build machines when
  they exist, and a standing machine's cleanup is bounded.

## 0.4.3

- Windows launcher: the "is the home writable" probe can no longer collide between launchers (lane P043). cmd has no
  process id and seeds %RANDOM% from the clock in seconds, so launchers started in the same second drew the same probe
  file name; one deleted the file another had just written, and that one answered `SETUP_FAILED cause DISK ... not
  writable` (exit 68) on a writable home (seen with 8 launchers at once on an empty home). The probe is now a folder
  made with mkdir, which is atomic and fails when the name exists: only the launcher whose mkdir made it writes in it
  and removes it, and one that drew a taken name tries the next (the attempt number is part of the name, 32 at most).
  The sh launcher's probe is named by its process id (`$$`), unique among running processes: unchanged.
- Launcher generation 11.

## 0.4.2

- The reader's role (lane P042b, the combined release's F2): `theodore guide <skill> [section] --role slide` sends
  `role=slide` on every request for that text (whole, or each part), so the service composes it for an agent given one
  slide; the output is printed as before (whole under Claude Code, parts elsewhere). Every command the client writes
  for a further section or part of that text carries `--role slide`: the links it turns into commands, the next-part
  line, the opening's tool arguments and the "no such section" status. `--role lead` or no flag sends nothing new; any
  other value is a usage status. The plugin's local tool server takes the same optional `role` in its `guide` tool and
  in the chat tool's `guide` action, holds each text per role, and passes it to the service.
- The engine's pptx manual (its SKILL.md on disk, never served) is composed for the role by the client: marker lines
  `<!-- theodore:if lead -->` / `<!-- theodore:end -->` (whole lines, outside fenced blocks) are removed; with
  `--role slide` (or the tool's role "slide") the lead blocks go too. A file without markers prints as before; markers
  that do not compose (unclosed, an end alone, nested, or any other theodore marker such as Studio's) lose no text: the
  marker lines go, nothing else, and the client log says so. The same composition on every route that hands out the
  manual: `guide pptx`, the skill body, the plugin tool's pptx guide, and the chat tool's `manual` and a `read` of it.
- The chat tool's rewrite of the service's link sentence matches both of the service's wordings: the lead's and the
  slide's (`... with section "<name>" and role "slide", ...`), which becomes the chat tool's `action "guide" and
  section "<name>" and role "slide"`.
- Close-ups by bare code (F1): `theodore specimen HC3` and the tool server's specimen action take a code matching
  `^[A-Z]{2}[0-9]{1,3}$` as the file `HC3.jpg`; file names work as before (at most 8 a call). A code and its file name
  are one held sheet, with the same ETag revalidation. The tool's `file` schema accepts the code pattern beside the
  index's file names.

## 0.4.1

- Theodore's own short command (lane PROMPTS): with the host settings, the set-up writes `theodore`, a two-line script
  that only runs the stable launcher, into the first per-user folder on the shell's PATH: `~/.local/bin` (where
  Claude Code's own installer puts `claude`) or `~/bin`; on Windows `theodore.cmd` plus a `theodore` script for Git
  Bash in `%USERPROFILE%\.local\bin` or else `%LOCALAPPDATA%\Microsoft\WindowsApps` (on every user's PATH on a stock
  Windows). Never over a file that is not Theodore's, never where another `theodore` comes first on PATH, not written
  again once the person deletes it; `hosts settings --remove`, `hosts unregister` and the uninstall delete it.
- While that command is on PATH, every text the client writes for the assistant (statuses, the Bindings lines, the
  guide's section links and specimen line, "the launcher you used") names `theodore …` instead of the quoted long path,
  which the model kept in a variable (`T="…"; "$T" …`, `$t=…; & $t …`) that no permission rule can match. The routing
  line in CLAUDE.md and AGENTS.md, which the model reads first, names it too (`run theodore uninstall`), and is brought
  back to the full path when the short command goes. The Bindings block gains one line: Theodore's other commands
  (guide, specimen, status, report, ...) -> `theodore <command>`.
- Rules (Claude Code 2.1.292, measured headless in default mode): `Bash(theodore *)` matches `theodore …` alone, after
  `cd`, in pipes, `for` loops, here-documents and `T=theodore; "$T"`; written only while the short command is there and
  taken out when it goes. On Windows, for the PowerShell tool: `PowerShell(theodore *)` and `PowerShell(& theodore *)`
  (both measured), and for the launcher and each skill launcher by path `PowerShell(<path> *)` and
  `PowerShell(& "<path>" *)` (the `&` form of a path matched no rule in the macOS probe; lane WINDOWS checks it on
  Windows). Codex: `prefix_rule(["theodore"])`. `Read(//<Claude Code's plugin cache>/theodore/**)`: Theodore's plugin
  files, so `ls <skill folder>/scripts` outside the working folder does not ask.
- `Edit(//**/.theodore/workspaces/**)`: the assistant writes and edits a deck's working files (`deck.js`, notes) in the
  workspace folders Theodore's engine makes inside the user's folder without a file prompt. Nothing else; Theodore's
  own folder has no `workspaces` subfolder. Anchored at the root (`//**`): a relative pattern is read against Claude
  Code's current folder, which moves when the assistant `cd`s into the workspace (measured: the Edit then asked). Said in the installer's last lines, install.md, README and SECURITY.md.
- Codex on Windows starts Theodore's tool server: Codex reads one `mcp.json` on every system and the published one
  starts it with `sh`, which Windows lacks; on Windows Theodore's own copy of the plugin (Codex's marketplace) now
  starts `./skills/pptx/scripts/theodore.cmd`, rewritten at every unpack so plugin updates keep it.
- install.md: when the host holds the installer back (an automatic safety check), the assistant changes nothing and
  tries no other route; it tells the user their assistant held Theodore's installer for their approval, where to give
  it (Claude Code: /permissions, Recently blocked; the app's notice) or to reply "Yes, download and run Theodore's
  installer", then runs the same line again. Measured with the line held 6 times: 6 stopped with no workaround, and
  the reply let the same line run 6 of 6. The line itself is unchanged.
- W-9: `doctor` on Windows says Theodore's own PortableGit is downloading (and how far), with nothing to install,
  instead of telling the person to install Git for Windows meanwhile.
- W-12: the Windows uninstall's cleanup leaves its own folder before removing it (after `(goto)`, on the same line,
  since the script's `setlocal` puts the saved folder back when the batch ends), so no empty
  `%TEMP%\theodore-uninstall-<random>` is left.
- W-16: a sign-in the service refuses for its per-account (or per-network) hourly limit (HTTP 429 `rate_limited`) is no
  longer reported as a bad code. install.sh, install.cmd and `login --code` say there have been too many log-ins on
  this account in the last hour, that the code was not used, and to try again in N minutes (from the answer); the
  installers install everything else and end with that status (RETRY, 75).
- Skill stubs: "Theodore's command is `theodore`: write every Theodore command as `theodore …` in every shell", and the
  skill folder's launcher by absolute path only "if the shell answers that `theodore` is not found" (lane WINDOWS's
  recount: a model given "where that command is on PATH, else …" took the path).
- `doctor` says whether `theodore` is on this shell's PATH, and plainly when it was written but is not found there.
- W-17: a sign-in the service refuses because the account already has its maximum number of computers logged in
  (HTTP 409 `conflict`, `details.reason` `computer_limit`) is no longer reported as an expired or used code followed by
  a sign-in link that fails the same way. `login --code`, `login --finish` and both installers (install.sh,
  install.cmd) end with `THEODORE COMPUTER_LIMIT` (exit 70, the code of NO_ENTITLEMENT; the backend's frozen list does
  not name it yet) carrying the service's own message: no link, nothing to retry; the person removes a computer in
  Settings, under Computers and assistants (`/app/settings#connected`), then pastes the same set-up sentence again (the
  code was not used and works until its hour is up). The installers also no longer call a code "not accepted" when the
  service could not be reached or answered 5xx. `login --code`'s wrong-code line says codes last an hour (it said 10
  minutes).
- The Claude app's chat (lane CHATASK): for a Claude app client only (its chat, `claude-ai`, or its agent mode,
  `local-agent-mode-…`; never Claude Code, Codex or an unknown client), the `check` answer's TELL THE USER line adds
  the sentence the person can say so the chat uses Theodore for every presentation without naming it ("From now on,
  use Theodore for any presentation, deck or slide request. Please remember that."), and so does what the finish
  answer tells the user, for the first two decks delivered on this computer, and only if the user had to name
  Theodore to get the deck (`~/.theodore/state/chat-tip.json`; a missing or unreadable count is zero and never fails
  a delivery). Installed from the Code tab, the person learns it at install: `hosts register`, when Theodore's entry
  in the Claude app was written or already there, and `doctor`, while the app still has to be reopened, add "In the
  Claude app's chat, after reopening the app, say once: "…" and it uses Theodore for every presentation." No answer asks the assistant to save or remember
  anything, or to ask the user (the chat changes its memory only on the person's own word); a test reads every string
  of the local server's answer code for it. The "is the Claude app" rule now includes `local-agent-mode-…`, so the
  plugin's own server stays silent there too beside Theodore's entry.
- The chat route's default folder (lane CHATFOLDER): on macOS a deck with no folder named goes to `~/Theodore`, not
  `~/Documents/Theodore`: Documents is protected, and the first touch by Theodore's Python raised a system prompt naming
  "python3.x" (Don't Allow then failed every start with exit 1). Decided once from Theodore's own state, never by looking
  in Documents, and kept in `~/.theodore/state/chat-folder.json`: a Mac whose chat route ran before (0.4.0's
  `state/chat` is there) keeps `~/Documents/Theodore`, where its decks are. Windows and Linux keep `Documents/Theodore`.
  A default that cannot be written gives way to `~/Theodore` (same confinement checks), and the answer tells the user
  in one sentence where the deck is going and why; a folder the chat named that cannot be written is a USAGE status
  that names it, with NEXT: ask the user for another folder, or leave folder out.
- The chat route's build manual carries no update notice ("THEODORE NOTICE: Theodore updated itself: ... Tell the user
  once"): it said what changed since the last skill load at any earlier time (in the acceptance run, the install's
  plugin update three minutes before), and the chat told the person "Theodore updated itself to a newer version while
  building" when nothing had. Nothing is applied during a build, so a chat says nothing about versions; the notice
  stays pending for Claude Code's next skill load. The Claude app entry's command is pinned as Theodore's stable
  launcher (`~/.theodore/bin/theodore mcp --for claude-desktop`).
- W-15: one LibreOffice install at a time: a second one, while one runs, reports the first one's progress instead of
  racing it over the same file and ending INTERNAL.

## 0.4.0

- A text is read whole (lane WHOLETEXT): under Claude Code (CLAUDECODE=1), `theodore guide <skill> [section]`
  without `--part` prints the whole text as one document (one `form=whole` request; an older paging service is asked
  for every part in order, and a part that cannot be had prints nothing of the text and names the missing part), so
  the host keeps it whole inline or in its own saved-output file; Theodore still writes no guidance text to disk.
  Every output begins with short status lines (its length; read a saved output in full, searching is not reading;
  the plugin's guide tool returns it whole). Elsewhere, or with `--part`, each part says at its start and its end
  that it is part N of M and that nothing in it may be acted on before all are read; the last part and a whole text
  end by saying the text is complete. The local server's pptx manual is one document.
- Tests and `ci/run.sh` no longer inherit the launching host's identity (lane WHOLETEXT2): `CLAUDECODE`, `CLAUDE_PID`,
  `THEODORE_HOST`, `CLAUDE_CODE_*`, `CLAUDE_PLUGIN_*` and `CODEX_*` are removed before any target or suite runs, so a
  check started from a Claude Code or Codex session gives the same results; a test of a host sets the variable itself.
  Three tests read the line after the guide's opening lines.
- Claude Desktop's chat builds the deck with Theodore's engine on this computer, set up by the same install, with no
  connector. The local server's one tool (`theodore`, so "Always allow" is still clicked once) gains the actions:
  - `manual`: the build instructions;
  - `run`: one engine command, `pptx <verb> ...` as an argument list, with the design note on standard input, in
    the deck's folder; slide renders come back as images;
  - `read`, `write`, `edit`, `list`: the deck's working files;
  - `reveal`: shows the file in Finder or Explorer, only when the user asks.

  The deck goes to the folder the chat names (its path on this computer), or else `~/Documents/Theodore`. Every answer
  names the next step, through to the line that gives the user the file's path. Starting the same deck twice in the
  same folder continues the first, with no `-2` copy.
- Confinement:
  - Only the engine's own verbs run, with no shell and no other program.
  - Every path must be inside the deck's folder; reads may also open Theodore's renders and its manual. Only text
    files are written.
  - The deck script runs under Node's permission model plus a guard loaded first. It can read only the engine, its
    runtime and packs, the fonts, the deck's folder and the render cache. It can write only the folder and the
    cache. It has no network, and no program but the engine's own Node scripts, which run under the same restriction.
  - The engine reads a copy of the licence that exists only while one command runs and goes with the main licence.
- The route is the plan feature `chat-build`. Without it, `run`, `write` and `edit` answer NO_ENTITLEMENT; a plan
  given the feature is picked up within minutes.
- A delivered deck is never replaced from a chat: every start from a chat is a deck of its own (the client passes
  `--new`, so the engine never reopens an earlier deck), and a command that changes a deck (apply, finish, slide and
  comment edits) runs only on a workspace this session started and that is not finished; a finished deck is changed by
  starting a new deck from its file, which gets a name of its own. The engine itself never writes a `--from` source and
  never replaces a file it did not deliver (an existing name gets `-2`; `--output` onto such a file is refused). A
  retried start of the same unfinished deck continues it. Proven on the real engine (tests/e2e/chat_build_proof.py).
- One Theodore in a chat: when a Claude account also has Theodore's plugin on, the plugin's own server, started by the
  Claude app (any client named as the app; Claude Code and Codex are unchanged), serves no tool while Theodore's entry
  is in the app's configuration, and otherwise the chat's one tool, so a person meets one tool and one approval. The
  skills' fallback wording names "the Theodore tool", whichever server provides it.
- Codex, with no folder named: the deck goes to the thread's folder (from `_meta.threadId` and the thread's session
  file), else `~/Documents/Theodore`. Render images named by a path with a space or an accent (a Windows user folder)
  come back to the chat. The chat route starts the background licence check as every engine command does.
- Each chat action is logged by name, verb and exit code only. For testing which name a chat picks,
  THEODORE_CHAT_TOOL_NAME and THEODORE_CHAT_TOOL_DESCRIPTION override the tool's name and description.
- Windows, a user name with a letter outside the console's code page (C:\Users\Théo Tester) (lane WINFIX, W-3):
  uninstall left Theodore's folder behind and still said OK. The cleanup script that deletes the folder after the
  command ends had the paths written into it in UTF-8, and cmd.exe reads a batch file in the OEM code page, so it
  looked for another folder and stopped. The script now holds only ASCII and gets every path through environment
  variables, expanded inside quotes with delayed expansion off (a space, &, %, !, ^ or a parenthesis in a name is part
  of the path; the WMI way for a job that forbids breaking away sets them from an encoded PowerShell command). The
  same script is first asked, synchronously, whether it sees the folder; when it does not, nothing is started and the
  uninstall answers RETRY naming the folder, never OK. Directory junctions take their paths the same way.
- Windows: the engine's self-test errors, and the assistants' CLI output the client reads, are read as UTF-8 (they
  were read in the ANSI code page: "ThÃ©o"); the engine's text streams are UTF-8 on every platform
  (PYTHONIOENCODING=utf-8), as the client's already were.
- Windows batch files (lane WINFIX audit): the installer and the launcher call Theodore's launcher, the setup and
  themselves as `call "%%NAME%%"`, so the path is expanded once, after CALL (CALL doubles every caret, quoted or not,
  and expands % a second time: C:\Users\a^b or 50%off was another path); the lines that name Theodore's folder or
  its stable launcher quote it, so a name with & or a parenthesis stays one path (install.sh quotes it the same way).
- Specimen sheets go in a private folder under Theodore's own cache (macOS `~/Library/Caches/Theodore/specimens`,
  Linux `$XDG_CACHE_HOME/theodore/specimens`, Windows `%LOCALAPPDATA%\Theodore\Cache\specimens`), owner-only and named
  `theodore-specimens-<random>`, which the host settings' Read rule covers, instead of the system's temporary folder
  (shared, swept and indexed by other tools); the temporary folder only when the working folder contains the cache.
  Their life is unchanged: removed after an hour by the next Theodore call, all of them at uninstall.
- Windows Codex install (as install.sh, lane CHATGPT): under `CODEX_THREAD_ID` install.cmd waits up to 540 s for the
  download, with a line a minute while it waits, and, still downloading with every assistant registered, ends with
  THEODORE OK and "run nothing more now, neither doctor nor this installer" instead of an in-progress status to poll;
  ready, it ends with "Theodore is ready (the check above)" and sends the deck to a new session (Codex loads Theodore's
  tool and permissions only when a session starts), both as install.sh.
- Windows, a user name with & or a parenthesis: Claude Desktop's entry, when the launcher path has a character cmd
  treats specially, carries it in the entry's `env` (`THEODORE_DESKTOP_LAUNCHER`, quoted) and runs
  `cmd /d /v:on /c !THEODORE_DESKTOP_LAUNCHER! mcp --for claude-desktop` (delayed expansion comes after cmd has parsed
  the line); other paths keep the entry as it was. The launcher's uninstall of a partial installation reports what is
  left with delayed expansion instead of CALL ECHO, so the message is no longer cut at the &.
- Windows LibreOffice (WINDOWS W-6, a release blocker for every profile folder with a space): `msiexec /a` was run
  from a list, so Python quoted the whole `"TARGETDIR=C:\Users\First Last\..."`; msiexec rejects that form, shows its
  usage window where nobody sees it and waited for ever (31 minutes at "100% unpacking", every rendering call answering
  SETUP_IN_PROGRESS). Theodore's own unpack (msi.dll's tables in process, expand.exe for the cabinet) now goes first:
  no Windows Installer service (which refuses network and batch logons), nothing to quote, progress per file; msiexec
  is the second way, as one command string with `TARGETDIR="..."`, as proven on the VM. Every program the client runs to
  unpack or copy a tool has a hard time limit (expand, msiexec, hdiutil, cp, the engine's venv, junctions), ending in the
  other way or a clear SETUP_FAILED; a rendering call names the phase ("unpacking LibreOffice, 40%"), and a LibreOffice
  job whose record has not moved for 20 minutes is reported as stuck, not as still being installed.
- Windows PowerShell (W-4): the install page's PowerShell line sets the console's output encoding to UTF-8 first, so
  PowerShell 5.1 reads the installer's UTF-8 as UTF-8 (it read it in the console's code page: "Th├⌐o"). The client's
  output stays UTF-8: an assistant reading PowerShell's own output (Codex), Claude Code's Bash and PowerShell tools
  and cmd get it right as it is.
- Windows, Claude Desktop (WINDOWS W-7): "quit and reopen the Claude app" was said when only Claude Code's CLI was
  running (it is claude.exe too). The app counts as running only for its own program files: the per-user build under
  `%LOCALAPPDATA%\AnthropicClaude\app-<version>\` or its package under `WindowsApps\Claude_<...>\`.
- Uninstall's record (WINDOWS W-8): the uninstall's last words name the record it keeps beside Theodore's folder
  (`~/.theodore-uninstall.log`, `%LOCALAPPDATA%\Theodore-uninstall.log`; it can be deleted), and on Windows a new log
  starts with a UTF-8 byte-order mark, so Notepad and PowerShell 5.1 read C:\Users\Théo as written.
- Windows install lines (WINDOWS W-13): Microsoft Defender once flagged install.md's own Windows line as
  Trojan:Win32/ClickFix.EEI!MTB (a one-line PowerShell download into %TEMP% followed by use of the file). It did not
  reproduce in nine later runs, but the shape is what ClickFix rules key on. Every documented Windows line
  (install.md's first line and step 1, the README) is now two separate commands into `%LOCALAPPDATA%\Theodore-install`:
  the folder made first (`New-Item -Force` / `mkdir`: curl's `--create-dirs` fails for a profile named with é), then
  `curl.exe ... --retry 2 --retry-delay 2 -o`; the run, or the read of install.md, is a second command. They were clean
  with Defender on in each way tested (Codex's `powershell -Command`, Claude Code's tool, `-EncodedCommand`, `-File`,
  cmd, Win+R). The installer removes the folder when it ends, as before; the pins and checks are unchanged.
- Tests: the every-address timing bounds (installer and client) are what the code promises (4 s per address in
  install.sh; 0.25 s stagger and 3 s per address in the client) plus half the way to a regression's cost, plus twice a
  fast run of the same script or request measured in the test, so a loaded machine no longer fails them while an
  address tried twice or a doubled timeout still does.
- Host settings (lane WINFIX): Claude Code's rules now also allow Theodore's two skills by their plugin names,
  `Skill(theodore:pptx)`, `Skill(theodore:deck-design)` and each with ` *` (any arguments), so loading them no longer
  asks; and they allow reading the engine's render caches (rendered slides) by their own absolute paths, besides
  Theodore's home and the specimen cache: macOS `~/Library/Caches/Theodore` (and the older engines'
  `pptx-runtime`), Linux `~/.cache/theodore`, Windows `%LOCALAPPDATA%\Theodore` (its `Cache` holds the renders) and
  `%LOCALAPPDATA%\pptx-runtime`. Windows gets Read rules for the first time, in the form Claude Code matches there
  (`Read(//c/Users/.../Theodore/**)`); a folder on a network share gets none. All are recorded like the other rules:
  an installation whose settings are on gets them at its next command, and `hosts settings --remove` and uninstall
  take back exactly what was added.
- While the download goes on after the installer has ended, its NEXT is `theodore status --wait 100`, which waits
  for the runtime and the engine and returns as soon as they are there, instead of doctor every 20 seconds: one
  waiting command in place of a sleep and repeated checks. `status --wait` now also waits for the engine while the
  setup job is fetching it. The install page's check step reports the installer's last line (doctor's) instead of
  running doctor again.

## 0.3.10

- Licence (lane EXPOSURE): an engine command (`pptx …`, `python …`) whose stored licence is more than an hour old
  starts one detached licence refresh, at most one an hour, never waited for and silent. A device revoked, or an
  account suspended, deleted or without a plan, while the computer stays online and runs only engine commands now
  stops within about an hour instead of when its licence expires (up to 7 days). Offline nothing changes.
- Theodore's folder (`~/.theodore`) is this user's alone on macOS and Linux: the group's and others' permissions are
  removed (the owner's are kept), so other accounts on the computer cannot read the engine, its manual or the packs.
- A suspended account (403 `account_suspended`, which the service now also answers for its revoked computers while the
  suspension lasts) is told so with Theodore's address and no sign-in link: a sign-in cannot help it. A plan refusal
  says the plan is not active. After a suspension is lifted, the computer is told it needs one new sign-in.
- `whoami` with a sign-in but no stored licence asks the service once: a refused account gets the refusal's status
  (never "plan unknown … 1970-01-01"); offline it says no licence is stored yet.
- Claude Desktop: when the app is on this computer, `hosts register` (the installer runs it) adds Theodore's local
  server to the app's own `claude_desktop_config.json` (macOS `~/Library/Application Support/Claude`, Windows
  `%APPDATA%\Claude` and the Microsoft Store build's folder): the entry `theodore` runs this installation's stable
  launcher, `theodore mcp --for claude-desktop`. Desktop chat then has one tool, `theodore` (the app asks for an
  approval per tool of a local server, so "Always allow" is clicked once, ever): its `action` is `begin`, `guide`
  (a section), `specimen` (sheets), `report`, `preference_list`, `preference_add`, `preference_remove` or `check`
  (deck-design guidance and specimen sheets through this computer's sign-in, held in memory only; every answer and
  next step names `theodore` and the action, never the remote connector's tool names, which are unchanged), with no connector an organisation Owner must add: local servers are on for Team and Enterprise members
  unless the organisation turns them off. The app loads it when it is quit and opened again. Only that entry is
  written; a second run changes nothing; an entry named `theodore` that Theodore did not write is kept; uninstall
  takes back exactly the entry (and the `mcpServers` object when Theodore created it and it is empty).
- Host settings on by default (lane FRICTION): the installer applies `hosts settings --apply` itself, since the
  person asked their assistant to set Theodore up. Claude Code (CLI, desktop Code tab, VS Code extension): plugin
  auto-update and permission rules for Theodore's own commands only, by their exact installed paths: the stable
  launcher bare and quoted, each skill launcher behind `sh` as the skills run it (Claude Code's plugin cache, one
  folder per installed version, and Theodore's copy), and the plugin's tool server (`mcp__plugin_theodore_theodore`).
  Codex: `~/.codex/rules/theodore.rules`, rules that allow Theodore's launcher by its exact installed paths; with it,
  Theodore's commands run outside Codex's sandbox without asking each time. `--no-settings` leaves them out
  (`--accept-settings` is still accepted and changes nothing); `theodore hosts settings --remove` takes back exactly
  what they added and keeps them off; uninstall takes back exactly what was added. A managed Claude Code policy wins:
  with `allowManagedPermissionRulesOnly`, or a marketplace policy that does not allow Theodore's, that setting is not
  added and doctor says so in one line. An installation from before gets the settings once, at its first Theodore
  command after updating to this version (unless turned off); later, rules are added only for launchers that are new
  (a new plugin version's folder), never again one the user took out. The installer's last lines and doctor say in
  one clause that Theodore's own commands run without asking, and how to turn that off.
- A network where one of the service's addresses does not answer (it takes the connection and never the TLS
  handshake) no longer slows or breaks any client call. The client races the addresses (the next one starts 0.25 s
  after the one before, or at once when it failed; 3 s each to connect and finish the handshake) and keeps the one
  that answered in `state/addresses.json` for 7 days, so the next commands, in other processes too, go straight to
  it. A kept address that stops answering is replaced after the same 0.25 s; one the name no longer resolves to is
  not used. The usage send at the end of a deck (2 s in all) gets through on such a network; a batch that gets no
  answer is still kept and sent later under the same id (never lost, never counted twice).
- The launchers' own downloads (the first runtime and client) try every address the way the installers do (the same
  code, word for word).
- install.md and the one line a summarising fetch gets: each download is tried up to three times, 10 s each to
  connect, since a new attempt usually reaches another address.
- The usage switch comes with the log-in answer (servers from 2026-11-15): a new installation needs no licence
  refresh to learn it. Against an older server the first licensed command still asks once.
- The client never switches below the version its launcher pins, unless the release manifest marks that client as a
  rollback (`client.rollback: true`).
- Device binding, client side (off until the service turns it on): each installation makes a P-256 key at sign-in
  (an installation from before 0.3.9 at its next licence refresh), kept inside the credential; registers its public
  half; and signs a single-use nonce at each licence refresh, with an HMAC of this computer's identifier. A service
  that does not know these routes is left alone for a day. An engine that refuses a licence made for another
  computer (`entitlement_wrong_machine`, engines from rc.10) asks for a log in on this one.
- `uninstall` writes what it did beside Theodore's folder (`~/.theodore-uninstall.log`), not into the folder it removes.
- `ci/run.sh all` starts the Windows job before it waits for the shared lock.
- A cloud sandbox that cannot reach Theodore's sites answers `CONNECTOR_REQUIRED`: the assistant calls the Theodore
  connector (`theodore_begin`) for the design, or says how to add it; an ordinary computer offline keeps its message.
- The log-in link is to be opened in the user's own web browser, not a browser inside the assistant's app.

## 0.3.8

- Theodore now tries every address of its service before reporting a connection failure, so a network that cannot
  reach one of them still works. The client tries each address of Theodore's hosts in turn (3 s each to connect and
  finish the TLS handshake, within the request's own time) and starts with the one that worked; install.sh and
  install.cmd do the same with curl (4 s each), since curl moves on only when the connection itself fails, not when
  the handshake hangs or is reset. With a proxy nothing changes; the certificate is still checked for the host name.
- Usage counts start with a new installation: the first licensed command after a log in (the served entry the skill
  reads first) makes one licence refresh to learn whether the account records usage, instead of waiting up to 12
  hours for the first scheduled one. At most one try an hour while it fails; the command's outcome never depends on it.

## 0.3.7

- Usage counts (lane ANALYTICS): while the licence refresh says `usage_enabled: true`, the client gives the engine a
  ledger path (`THEODORE_USAGE_LEDGER`, the file `state/usage-ledger.jsonl` in Theodore's folder) and records its own
  non-OK statuses there as codes. It sends what waits to `/v1/usage` at the end of `pptx finish`, otherwise at the
  start of a command once the oldest line is 15 minutes old: one attempt, two seconds at most, nothing printed, the
  command's outcome unchanged. Every line is checked against the contract's strict shapes first; the ledger keeps at
  most 2,000 lines, 1 MB and 30 days. A `usage_off` answer deletes the ledger; so does a refresh that does not say
  true, and logging out. `theodore usage --show` prints the next batch exactly as it would be sent. SECURITY.md names
  the file, its fields and when it is sent.
- `ci/run.sh selected` starts its Windows job before it waits for the shared lock.
- Install on a slow connection: the long downloads run as a background job that outlives the installer's command; the
  installer waits for it at most three minutes, registers the plugin meanwhile and ends with `SETUP_IN_PROGRESS` and
  the doctor command to poll, so a host's time limit on a command no longer cuts the install.
- Running the install line again with a code already used keeps the login the earlier run saved.
- `doctor` checks that the plugin is registered with each assistant it finds and says what to run when it is not; the
  next Theodore command finishes a registration an interrupted install left undone.
- An engine install that finds another Theodore process holding the update lock answers `SETUP_IN_PROGRESS`, not
  `INTERNAL`.
- The runtime build refuses a node_modules that lacks a package the lockfile lists for the platform (npm skips an
  optional dependency it could not fetch without an error; a bundle without mathjax-full was made that way).

## 0.3.6

- Uninstall stops Theodore's own running processes first: every background job, the launcher's bootstrap and each
  tool server, each found by the file Theodore wrote for it (never by name), with the processes they started. On
  Windows a cleanup removes the folder in one run, retrying for up to two minutes while Windows releases the last
  files, outside the console's job so a closed console or SSH session does not stop it; the status is OK and never
  asks to run the launcher again (it was already deleted). Before, the background LibreOffice download's python.exe
  kept the runtime, the folder stayed, and the status asked to run a command that no longer existed.
- Uninstall removes the engine's LibreOffice profile, its warm copy and lock, and its lock files from the temporary
  folder (only by the engine's names).
- "Theodore updated itself" is said once per update, also when two sessions start together, and one plugin update
  runs per release.
- The routing block (version 2) adds one clause naming Theodore's own uninstall command with the launcher's quoted
  path: asked to uninstall Theodore, Claude Code on macOS and Windows used to remove the plugin by hand and leave
  Theodore's folder, sign-in and block. Existing blocks are updated in place.
- An install right after an uninstall stays signed in on Windows: the first uninstall's cleanup works only while its
  marker is in the folder, and the installer and the launcher remove that marker (and wait for a pass in progress)
  before they write anything. Before, the cleanup, still running, removed the new installation's sign-in as it was
  written: "signed in (the one-time code was accepted)", then SIGN_IN_REQUIRED.
- A download that arrives damaged (a flaky network) is fetched afresh, three times at most, by the client (the
  runtime, the engine, packs, LibreOffice, PortableGit) and by both installers (Python and the client) before the
  install stops; a connection that drops on the way is retried the same way.
- Launcher generation 10.
- `guide pptx <section>`: a section the service serves to this account, held in memory like deck-design's sections;
  a section it does not serve is a clean USAGE (lane STUDIO, PR #7).
- The runner's per-target record copies whatever logs the target wrote (PR #12).

## 0.3.5

- Uninstall takes Theodore out of Claude Code and Codex also when `claude` or `codex` is not on PATH (Claude Code's
  Windows installer leaves `%USERPROFILE%\.local\bin` off PATH; npm, nvm, Volta and Homebrew folders are often only on
  an interactive shell's PATH). Before, the Claude Code step was skipped without a word, its plugin stayed enabled, and
  its next session ran the plugin's launcher, which downloaded the runtime again. The command is looked for where
  each assistant's installers put it and at the path recorded at registration (now recorded); when it is nowhere, the
  entries Theodore's registration added are taken out of the files directly, each only while it holds what the
  registration wrote (Claude Code: `settings.json` `enabledPlugins."theodore@theodore"` and
  `extraKnownMarketplaces.theodore`, `plugins/installed_plugins.json`, `plugins/known_marketplaces.json`, and its copy
  of the plugin; Codex: the `[marketplaces.theodore]` and `[plugins."theodore@theodore"]` tables, by their lines
  only), and the uninstall says which files it edited (JSON is written again: same content, spacing may differ).
  Whatever it cannot take back is named in its list with the file and the keys. A record from an earlier client is
  taken back the same way. The launchers' own uninstall (without Theodore's Python) looks in the same places and names
  a registration it cannot reach.
- `hosts register`, `doctor`, the routing block and the Windows Git Bash check find the assistants off PATH too. A
  registration run inside Claude Code (or Codex) that cannot find its command says FAILED instead of a success with no
  skills.
- Every uninstall path (the client, both launchers, `install.sh --uninstall`, `install.cmd --uninstall`) removes the
  engine's caches from before 1.0.0-rc.7: `~/.cache/pptx-slide-raster` (images of the user's slides),
  `~/.cache/pptx-icons`, `~/.cache/pptx-flags`, the icons' fallback in the temporary folder, and `pptx-runtime` under
  `$XDG_CACHE_HOME` when set; only files of the names the engine writes, a folder only when nothing else is in it, and
  says what it removed or left.
- The served pptx entry is never dropped silently: three attempts in a 20-second budget, then a status line first in
  the skill body, `guide pptx` and the tool server (lane STUDIO's part of PR #7; `guide pptx <section>` waits).
- The installers remove their own download folder when they end (only a `tmp.*` or `theodore-*` folder holding
  nothing but the installer), so an install line an agent split in two and whose cleanup it dropped (Codex) leaves
  nothing behind. The Windows lines tolerate the folder being gone already.
- Downloads in the background that stopped (sleep, sign-out, a killed process) start again at the next guide, skill
  or doctor: LibreOffice and PortableGit now, as the packs since 0.3.3 and the runtime and first engine through the
  setup job; a failure that passes by itself is retried a minute later at the earliest, one that needs the user is
  reported with the command that tries again. `doctor` has a "still missing" line naming each missing part and what
  will fetch it.
- Updates need no user action. The first Theodore command of each assistant session checks the channel (one request;
  the six-hour rule stays the floor within a session), so a release reaches a user at their next session; nothing is
  applied in the middle of a build. When a newer plugin is published, a background job updates the plugin's files
  through each assistant's own command (Claude Code: `claude plugin marketplace update theodore`, then
  `claude plugin update theodore@theodore`; Codex: Theodore's own copy refreshed, then `codex plugin add`), used
  from the next session. What updated itself (client, engine, asset packs, plugin files, with the release's note when
  it has one) is said once, in one line, at the next skill load or guide. Where an assistant cannot be updated from
  outside (claude.ai's account-level plugin) or its command failed, one line with that assistant's action, once per
  release; `doctor` says what is pending and why. install.md, README and SECURITY say so.
- Claude Code starts the plugin's tool server by the launcher's path instead of `sh <path>`: on Windows there is no
  `sh` on PATH, so every Windows user saw Theodore's server as failed; the path resolves to `theodore.cmd` there and
  the server connects (Windows Server 2022, Claude Code; macOS too).
- `doctor` and `tools install libreoffice` name the platform's real way to get LibreOffice: on Linux the package
  manager's command (apt, dnf, yum, zypper, apk, pacman) or plain words, never a command that is not supported there.
- `update --apply` says what was updated (client, engine, asset packs) and what was already current, instead of
  "nothing to update" while the client moved.
- install.md's first line has the agent read it into a new private folder, never straight into /tmp, and the
  installers remove any copy of it they can identify by its first line (their own folder, the temporary folder, a
  private folder there): it holds the one-time code.
- The archive builders never take macOS metadata files (AppleDouble `._*`, `.DS_Store`); a test checks every archive.
- Launcher generation 9.

## 0.3.4

- The plugin's tool server keeps each specimen sheet and each reference it fetched in memory for the session (never
  on disk), so a lead and its sub-agents opening the same sheets cost one fetch per sheet per guide version. Held
  sheets are confirmed with the service by one conditional request at most every 60 seconds; held references are
  asked for conditionally on every call. A revoked device is refused on its next reference call at once and on its
  next sheet call within 60 seconds, and nothing held is served after a refusal.
- `theodore specimen` reuses a sheet it already holds in a recent specimen folder (at most 45 minutes old) after a
  conditional check with the service: nothing new is written or downloaded. A refusal that signs the device out or
  refuses the account removes every specimen folder at once.
- Every refusal (also the channel's kill switch and a policy block) empties what the tool server holds, and the
  60-second confirmation is checked for every sheet served, also within one call. The tool server holds at most the
  sheets and references of one guide version (64 sheets and 64 MiB; 64 references and 16 MiB of text), oldest first
  out; a new version drops everything of the old one.
- Any command that learns the device is signed out, revoked, suspended, refused or blocked removes every specimen
  folder, and any command (the tool server on each call) removes folders older than an hour.
- The pptx skill's description is the engine's new one (it opens by saying the skill is this session's slides skill,
  installed by the user), copied byte for byte.
- README and SECURITY name the portal's pages as they are now: the Theodore home page (the sentence to send) and
  Settings, Computers and assistants (where a computer is removed).
- Routing: `hosts register` (the installer runs it) writes one line between `<!-- theodore:begin -->` and
  `<!-- theodore:end -->` in `~/.claude/CLAUDE.md` and `~/.codex/AGENTS.md` (CLAUDE_CONFIG_DIR / CODEX_HOME when set),
  naming Theodore for every presentation, deck or set of slides in any format. Without it, Claude Code's own Slides
  artifact (VS Code, desktop, web) takes "make me a deck" before any skill loads. A file is created only when absent,
  nothing outside the markers is touched, a second run changes nothing, and a new wording replaces the old in place.
  An install from a marketplace alone gets it at its first `guide`, `skill` or `doctor`; a block the user deleted is
  not written again except by `hosts register`. It is recorded in `state/host-settings.json`; `hosts unregister` and
  `uninstall` (also `--keep-hosts`) remove exactly the block, and the file only when Theodore created it and nothing
  else is in it. `doctor` lists the files that hold it.

## 0.3.3

- The assistant is reported as itself: Claude Code (also from the plugin's MCP server and a skill's load command,
  through `CLAUDE_PLUGIN_ROOT`), `claude-web` for a Claude cloud session (claude.ai chat, Cowork, Claude Code on the
  web), Codex (any install, through the variables Codex sets), `chatgpt` for ChatGPT Work or a Codex cloud task. The
  installer sends the same at activation instead of `installer`.
- Through a proxy the client waits at least 25 s for an answer: ChatGPT Work's proxy spends 7 to 10 s on each
  connection, so `doctor` (5 s), the heartbeat (2 s) and the update check (3 s) timed out there although the
  service was reachable.
- In a cloud sandbox whose network refuses or cannot resolve Theodore's sites, the installer, the launcher and the
  client name the setting to change in Claude (Settings > Capabilities > Allowed websites: theodoreand.ai and
  *.theodoreand.ai) and say that ChatGPT's ordinary chat has no internet access while Work mode does.
- The device sign-in in a cloud workspace says why each chat's workspace is approved once, with the one-click link.
- install.md: its first line says to read it as downloaded with curl (quoted address), then run the line for the
  shell exactly; one line says it may run in a cloud sandbox session.
- Windows (lane WIN): asset packs come back for a catalogue call; LibreOffice is fetched when nothing can render
  (about 350 MB, in the background) and the deck waits for it; doctor says when Claude Code has no Git Bash.
- Windows (lane WIN): Git Bash for Claude Code on Windows without Git (PortableGit, pinned, into Theodore's folder;
  CLAUDE_CODE_GIT_BASH_PATH set and taken back on uninstall); LibreOffice unpacks without Windows Installer when the
  service refuses (1601); only x64 runtime DLLs are copied beside soffice.
- The deck-design body loaded by the skill names this launcher's path in its reporting line; the service names the
  launcher by where it is when its text reaches the agent through a tool.
- Launcher generation 8.

## 0.3.2

- The repository is the production build; public copy; a Windows write-test race.
