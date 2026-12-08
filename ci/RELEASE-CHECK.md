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

## L1: host simulation (no model)

A scripted MCP client plays each host against the plugin folder (`--plugin`, default this checkout's
`plugins/theodore`). Each host gets a fresh user home (HOME, USERPROFILE, the app folders and the hosts' config folders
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

Controls (`--control`): a wrapper between the host and the server plants one fault at a time, and each must turn its
check red: initialize answered after the connect limit (every host), no instructions, the `theodore` tool missing, the
set-up answer marked as an error, a call dropped at the update; and the welcome already marked given. A control whose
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

The probes sign in with this machine's own Claude Code and Codex logins by default (`--claude-auth login`,
`--codex-auth login`; the owner's decision, 8 Dec 2026). The account stays a parameter: `api-key` (ANTHROPIC_API_KEY or
OPENAI_API_KEY) or a profile folder (`.credentials.json` for Claude, a CODEX_HOME with `auth.json` for Codex). The
cost is printed for every run whatever the account. Tokens go into the environment of the probe alone and are never
printed or saved; each probe's copy of a sign-in is removed with its home.

Every L2 run first runs the stop rule on the saved real transcripts in `ci/release-check-fixtures/` (the Code tab that
built an artifact, the claude.ai chat that loaded the artifact builder first, the Codex run that built without waiting
for the onboarding answers, and one probe that chose Theodore): each must come out as its file says.
`python3 ci/release_check.py classify <transcript.json>...` runs it on any transcript in that form.

## L3 (not here yet)

The same first-decision probe inside the real Claude app (Code tab, a claude.ai chat) on the Windows rig, with a profile
reset instead of a disk restore, stopped at the first decision with L2's stop rule.
