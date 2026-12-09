# Release check

`ci/release_check.py` runs the fast layers of the release strategy: what a host sees of the plugin (L1, no model) and
what a real model chooses first (L2). Both are scripted here; nobody writes a harness during a release. Every run prints
one PASS/FAIL table, ends with `RELEASE-CHECK <layer>: PASS|FAIL`, and writes `record.json` and `record.md` (what was
checked, the tree and plugin version, every result, the controls) to `--out` for the release record. Sign-in codes,
tokens and addresses are masked in everything printed or saved.

| Layer | Proves | Budget | Command | When |
|---|---|---|---|---|
| L1 host simulation | what Claude Code, Codex and the app's chat see on a computer that never had Theodore | ≤ 3 min, no model | `python3 ci/release_check.py l1` | every push (`.github/workflows/release-check.yml`, GitHub-hosted Windows, macOS, Linux) |
| L1 controls | each L1 check can fail: a planted fault turns it red | ≤ 3 min | `python3 ci/release_check.py l1 --control` | every push (macOS, Linux) |
| L2 first decision | a real model picks Theodore, shows onboarding, and ends the turn where it must | ≤ 3 min wall, cents a probe | `python3 ci/release_check.py l2 --plugin <dir or marketplace URL> --hosts claude,codex --n 5` | every release candidate |
| L2 controls | the stop rule classifies saved real failures as FAIL | seconds, no model | `python3 ci/release_check.py l2 --control` | every push (Linux), and first in every L2 run |

`--hosts all` stands for every host a layer knows (L1: code, codex, chat; L2: claude, codex).

## L1: host simulation (no model)

A scripted MCP client plays each host against the plugin folder (`--plugin`, default this checkout's
`plugins/theodore`; or a marketplace URL, staging's included, whose plugin archive is downloaded, its SHA-256
checked; the workflow's `plugin_url` input). Each host gets a fresh user home (HOME, USERPROFILE, the app folders and the hosts' config folders
inside it; no THEODORE_HOME, so the launcher finds `~/.theodore` there as for a person) and starts the server exactly
as it does: Claude Code and the app from `.mcp.json` (`CLAUDE_PLUGIN_ROOT`; Claude Code with `CLAUDE_CODE_ENTRYPOINT`),
Codex from `mcp.json` in the plugin folder; on Windows through `cmd /d /s /c` as the hosts resolve `scripts\theodore`.
The cold session downloads Theodore's runtime from the download host its `launcher.json` pins, as a person's does.

The hosts' limits it holds the plugin to:

| Host | Connect (initialize) | Turn one (tools listed) | One tool call |
|---|---|---|---|
| Claude Code (`claude-code`) | 30 s | about 0.4 s; 5 s when `.mcp.json` marks the server `alwaysLoad` | 30 s (the responder's own bound) |
| Codex (`codex-mcp-client`) | 10 s | 10 s (it waits for start-up) | 60 s |
| Claude app chat (`claude-ai`) | 120 s | 120 s | 120 s |

On Windows the workflow first runs Claude Code's cold session once on the fresh runner (`l1 --fresh-only`) and shows its
time as information, with no limit: the first Windows PowerShell start after boot takes 1.5 to 20 s on GitHub's
Windows (p50 2.1 s, p90 3.5 s, 76 runners on 9 Dec), which is Windows, not Theodore. Then it starts Windows PowerShell
once, as on a computer that has been on a while, and L1 runs; its turn-one limit holds that warmed measure (the first
session after the warm-up: 1.6 to 2.0 s). L1's `--info-from` carries the information row into its record. Claude Code's
cold session runs alone (a person's Claude Code starts one Theodore server); the other hosts, the skills and onboarding
start once its tools are listed.

Checks per host: cold and warm initialize time; instructions in `initialize`; the host's tools in `tools/list`; tools
listed by turn one (cold and warm); a call made before set-up is ready gets a non-error answer in time (a set-up status,
or the client's own answer once the runtime came); the call after the hand-over is the client's own answer in the same
session; ping after it; the server ends when its input ends; the warm `tools/list` equals the cold one; an update put in
place while calls are in flight (a newer client named in `client/current.txt`) drops no call and keeps the session up.

Onboarding per host, against `tests/fake_api.py` (no real sign-in; the client is this checkout's): the first begin
signed out gives the sign-in link; after the approval the welcome comes with the Studio question (Claude Code: through
`login --finish` and `status --wait` as the link's answer tells it; Codex and the chat: at the next begin); the style
notice heads the first deck's instructions; the style questions answer; the next begin carries no notice. These rows
are platform-independent Python and run on the macOS and Linux rows (skipped, and said, on Windows).

The plugin's skills, once per run (rows under `plugin`): each skill's description (`pptx`, `deck-design`) is at most
1,024 characters, the hosts' limit; the skills are listed in today's order, `deck-design` then `pptx` (no manifest lists
them: hosts read the skills folder in name order), each SKILL.md's `name` the same as its folder.

The record carries each host's set-up timeline from the cold start (`setup_timeline`, and a table in record.md):
each download in `staging/` and each unpack folder first and last seen (watched every 0.2 s), each runtime part in
place, the client in place, an engine (or none at first start) and `runtime/<id>/.ready`, in ms from the server's
start: the step that grew when set-up gets slower.

Controls (`--control`): a wrapper between the host and the server plants one fault at a time, and each must turn its
check red: initialize answered after the connect limit (every host), no instructions, the `theodore` tool missing, the
first call answered as an error (the check is made on every build under this control), a call dropped at the update; the welcome already marked given; and pptx's description made 1,100 characters long. A control whose
check stays green fails the run. release/0.5.31's real cold start is the natural control for the timing checks.

## L2: first-decision probes (real model)

`--n` probes per host in parallel, each in a fresh home with only the plugin added (`claude -p` with `--plugin-dir`,
or `claude plugin marketplace add` and `install` for a URL; `codex exec --json` after Codex's own `plugin marketplace
add` and `plugin add`), each with one request from a fixed set of five plain deck requests that never name Theodore.
Events are read as they stream. The stop rule (`classify` in `ci/release_check_l2.py`):

- a competing builder first (claude-artifacts `create_from_type`/`list_types`/publishing, its guide for slides, a
  ToolSearch loading those, `anthropic-skills:pptx`, python-pptx or pptxgenjs code, a deck file written by hand):
  stopped at once, FAIL;
- Theodore first (its skills, its MCP tools, its launcher, its skill files): followed to the end of the turn; FAIL if a
  build step comes after the assistant asked the person something (the sign-in link, the Studio or style questions)
  in the same turn: the turn should have ended there;
- a text answer asking for material, no builder: PASS (no tool was chosen over Theodore); nothing in the wall: FAIL.

It records whether onboarding text reached the person and whether the turn ended before any build. The table gives
each probe's decision, its first decisive action, the time and the cost: Claude's API-equivalent USD (from the result
event, or from each message's usage at Opus 5.5's prices when stopped early); Codex's tokens as it reports them. A
probe stops at `--budget-usd` (default 1). One Claude probe cost $0.09 on 8 Dec 2026.

A marketplace URL is added the way plugin-first users add it, staging's included
(`--plugin https://staging.theodoreand.ai/marketplace.json`): Claude Code by `claude plugin marketplace add <url>` and
`install theodore@theodore`; Codex from the archive that marketplace serves (downloaded, its SHA-256 checked, put in a
local marketplace that Codex's own commands add). Each row records the plugin version installed.

**A deck the person already has (`--existing-deck <file.pptx>`).** Each host's last probe gets the deck in its folder
and the request "Review <name> in this folder and tighten its slide titles, then save the edited deck" (report
TR-40SSVX: an existing .pptx went to another tool). The probes' PATH leaves out any folder holding a `theodore`
launcher, so a bare `theodore` reaches only what the probe's own home installs, never this machine's own. Such a job
routed to Theodore passes when the welcome was shown or is still owed in the probe home's welcome state (the combined
notice rides on begin's answer, so an edit that goes straight to the pptx skill after the sign-in leaves it for the next
begin); it fails when the welcome is marked given without having been shown (the release session's rule, 8 Dec 2026).

**Past the sign-in (`--sign-in --sign-in-cookie <file>`).** The probe plays the person on: once the assistant gives
the sign-in link, the pending code in the probe's home is approved on the site (`POST /api/device/approve`, the
marketplace URL's origin or `--site`) with the session in the cookie file (the approving account's, from
`platform-sign-in.sh`; never printed), and the person says "Done, I approved the sign-in in the browser." in the same
session (Claude: a second message on the open stream; Codex: `codex exec resume <thread>`). Claude runs in the Agent
SDK's stream-json mode with `--permission-prompt-tool stdio`, so its question tool (AskUserQuestion) is there as in the
terminal: the harness answers each question with its first option ("No preference" where there is one), allows
Theodore's commands, skills and tools, and declines everything else. Wall 300 s a probe. The onboarding criteria
(`onboarding` in `ci/release_check_l2.py`, 0.5.32's), judged on the turn after "Done":

- Codex: the welcome and the Studio, corners, fills and photos questions in ONE message, and the turn ends before any
  build step;
- Claude Code: Studio, corners, fills and photos each asked exactly once with AskUserQuestion, none asked in plain
  text, none after a build step.

Deferred onboarding (the release session's rule, 8 Dec 2026): when, after the sign-in, the assistant asks the person
for missing material and ends its turn with no onboarding question and no build, the probe is INCONCLUSIVE for
onboarding, not FAIL; the record notes it, and it does not fail the run.

A probe that chose Theodore but never reached the onboarding (no link, approval refused) is FAIL. Each probe uninstalls
Theodore from its home at the end (the launcher's `uninstall`); the approving account's installations are revoked with
`platform-tools` afterwards.

The probes sign in with this machine's own Claude Code and Codex logins by default (`--claude-auth login`,
`--codex-auth login`; the owner's decision, 8 Dec 2026). The account stays a parameter: `api-key` (ANTHROPIC_API_KEY or
OPENAI_API_KEY) or a profile folder (`.credentials.json` for Claude, a CODEX_HOME with `auth.json` for Codex). The
cost is printed for every run whatever the account. Tokens go into the environment of the probe alone and are never
printed or saved; each probe's copy of a sign-in is removed with its home.

Every L2 run first runs the stop rule on the saved real transcripts in `ci/release-check-fixtures/` (the Code tab that
built an artifact, the claude.ai chat that loaded the artifact builder first, the Codex run that built without waiting
for the onboarding answers, and one probe that chose Theodore): each must come out as its file says.
`python3 ci/release_check.py classify <transcript.json>...` runs it on any transcript in that form.
This repository is public: a saved transcript keeps tool names, inputs and the sign-in or status lines only. Theodore's
tool results read `<served text omitted>`, other results `<omitted>`, and ids, links, passes and file contents are
masked, section names too. `tests/test_release_check.py` fails when a tool result is anything but one of
those placeholders or reaches 200 characters (everywhere), and, where Theodore is installed, when a fixture holds a
heading or first line of a text it serves (read at test time and compared in memory; nothing is stored).

## L3 (not here yet)

The same first-decision probe inside the real Claude app (Code tab, a claude.ai chat) on the Windows rig, with a profile
reset instead of a disk restore, stopped at the first decision with L2's stop rule.
