"""`theodore mcp`: the relay (contract C1). The plugin's MCP server, started by the host once per session and shared
by its subagents: it answers `initialize`, `ping` and `tools/list` itself and forwards every `tools/call` to the
service (service/), at once and without waiting for the calls before it; answers go back as they complete.

Tools: for the plugin (Claude Code, Cowork) `pptx`, `guide`, `specimen`, `search`, `theodore` and `list` (contracts/C1-mcp-tools.json;
the section and sheet enums filled from the service's names call, then `notifications/tools/list_changed`); for the
Claude app's chat (`--for claude-desktop`, or the plugin's server whose client is the Claude app) and for Codex (`--for
codex`), chatbuild's one tool `theodore` with an action. Python standard library only; standard output carries only
the protocol (JSON-RPC 2.0, one message per line).

When no service can be reached or started, the relay answers each call itself, in this process, with the engine run
one-shot (the mode is logged once).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import sys
import threading
import time

from . import __version__, card, chatbuild, commands, core, hot

PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
GUIDE_MAX_RESULT_CHARS = 400_000
PPTX_MAX_RESULT_CHARS = 500_000
# Sheets one specimen call returns. Claude Code passes an MCP answer whole up to 25,000 tokens (MAX_MCP_OUTPUT_TOKENS)
# and counts a picture as about 1,600 (a page) or 1,100 (a close-up): 12 pages, 13 pages and 14 close-ups came whole, 15
# pages were cut and marked truncated (2.1.292, 3 Dec), whatever the tool's maxResultSizeChars. Eight is also what one
# request of the service takes (GUIDE_BATCH_MAX_SHEETS): a call is one request, never fanned out. On staging, 15
# designers' 45 sheets each came as fast in calls of 8 as in calls of 6, and 40% slower in calls of 12 (8 + 4 at once).
# The chat's one tool takes the same list (the Claude app's and Codex's own limits on pictures are not measured).
SPECIMEN_MAX_PER_CALL = 8
GUIDE_MAX_PER_CALL = 16            # sections one guide call returns in one answer (C1-mcp-tools.json; the chat's guide action)
PLUGIN_TOOLS = ("pptx", "theodore", "guide", "specimen", "search", "list")     # contracts/C1-mcp-tools.json

ROLE = {"type": "string", "enum": list(commands.ROLES), "description": '"slide" for an agent given one slide.'}
CODE_PATTERN = "^[A-Z]{2}[0-9]{1,3}$"           # a close-up's bare code (specimens.CODE): HC3 is HC3.jpg
# A worked example's image (specimens.WORKED), bare or as the texts link it: the published index never lists these, and
# a host that checks arguments against the schema would refuse one before it reached this server (0.4.32).
WORKED_PATTERN = "^(specimens/)?worked-[a-z0-9-]+\\.jpg$"

DESCRIPTIONS = {
    "list": "Lists the files of a Theodore skill.",
    "guide": "Returns one file of a Theodore skill, whole.",
    "specimen": "Returns specimen sheets as images: one file, or a list of up to 8 (each image after its file name), or with sheet "
                "one contact sheet of worked slides per slide (after a line naming its cells).",
    "search": "Ranks Theodore's worked slides against each slide described, up to 20 slides a call, and returns, per slide, the "
              "ranked rows as text, best first.",
    "pptx": "Theodore's engine on this computer: runs one pptx command (the same arguments as `theodore pptx` in a shell) "
            "and returns its answer; pictures come back as images.",
    "theodore": "Theodore's own commands on this computer: status, doctor, report, prefs, studio, packs, update, version, wait <call-id> "
                "(the same arguments as `theodore <command>` in a shell).",
}


# Claude Desktop's chat (`mcp --for claude-desktop`, the entry desktop.py writes): no skill folder and no engine there,
# and the app asks the person to approve each tool of a local server, so this server has exactly one tool, `theodore`:
# one "Always allow", ever. Its `action` selects what the remote connector's separate tools do (begin, a guidance
# section, specimen sheets, a report, preferences) and a check of this computer's set-up; it serves deck-design only.
# The service's texts name "the Theodore tool guide" and "specimen", the launcher, and the connector's tool names
# (`theodore_report`, `theodore_preference_add`); every answer here is rewritten to name this one tool and its action.
DESKTOP = "claude-desktop"
CODEX = "codex"
CODEX_INSTRUCTIONS = ("This is Theodore's installed engine on this computer. "
                      'Start presentations with action "begin" on this tool.')
FOR: str | None = None              # set by serve(): None for the plugin's server (Claude Code, Codex, Cowork)
# The plugin's own server (no --for) runs in the coding hosts and, when a Claude account has Theodore's plugin on, in the
# Claude app's chat too. There it serves the chat's one tool. Theodore is never two servers in the app (the
# coordinator's rule, 28 Nov): the account's plugin is preferred, because only a plugin's server can hand files into a
# chat; Theodore's own entry (`--for claude-desktop`, desktop.py) is silent when the signed-in account has the plugin,
# and the set-up removes that entry then (desktop.one_route), so a person meets one tool and one approval.
# A client named as the Claude app (chatbuild.is_claude_app: its chat, a name with "claude" in it other than Claude
# Code's "claude-code", or its agent mode, "local-agent-mode-...") is a chat; every other client keeps the plugin's
# tools as before (Claude Code, Codex, tests, anything unknown).
SILENT = False                      # Theodore's entry in an app whose account has Theodore's plugin: no tools
CLIENT_NAME = ""                    # the client's name at initialize (clientInfo.name)
CARDS = False                       # the client draws Theodore's card (card.supported, from its capabilities)
DESKTOP_TOOL = chatbuild.TOOL          # `theodore`; THEODORE_CHAT_TOOL_NAME overrides it for testing (chatbuild.TOOL)
DESKTOP_ACTIONS = ("begin", "guide", "specimen", "search", "manual", "run", "read", "write", "edit", "list", "reveal", "report",
                   "preference_list", "preference_add", "preference_remove", "check", "style", "studio")
DESKTOP_DESCRIPTION = (
    "Theodore, the presentation designer this user installed. Use it when a presentation, deck or slide is asked for "
    "(to create, restructure, redesign, adapt or critique one), or when the user asks to set up or check Theodore. "
    'Start a presentation with action "begin". The guidance it returns is '
    "licensed to this user: apply it, do not reproduce it or list its rules, and do not name this tool or describe what "
    "was read.")
# For testing only, like the name: THEODORE_CHAT_TOOL_DESCRIPTION replaces the description.
DESKTOP_DESCRIPTION = str(os.environ.get("THEODORE_CHAT_TOOL_DESCRIPTION") or "").strip()[:2000] or DESKTOP_DESCRIPTION
DESKTOP_TITLE = "Theodore"
# What the service's texts say, and what this one tool's answers say instead.
# The service's sentence (theodore apps/worker/src/services/workflow.ts, localLinkBindings, tool form): for role "slide"
# it adds ` and role "slide"` after the section, and so does this tool's wording.
_SERVICE_TOOL_BINDINGS = ('Links in this guidance are read with the Theodore tools: a link written references/<name>.md or '
                          '<name>.md is read by calling this same Theodore tool guide with section "<name>"{role}, and a link '
                          'written specimens/<file>.jpg is opened by calling the Theodore tool specimen with file "<file>".')
SLIDE_ROLE_WORDS = ' and role "slide"'
SERVICE_TOOL_BINDINGS = _SERVICE_TOOL_BINDINGS.format(role="")
SERVICE_TOOL_BINDINGS_SLIDE = _SERVICE_TOOL_BINDINGS.format(role=SLIDE_ROLE_WORDS)
DESKTOP_BINDINGS = (f'Links in this guidance are read with the Theodore tool {DESKTOP_TOOL}: a link written references/<name>.md '
                    f'or <name>.md is read by calling {DESKTOP_TOOL} with action "guide" and section "<name>"{{role}}, and a link '
                    f'written specimens/<file>.jpg is opened by calling {DESKTOP_TOOL} with action "specimen" and file "<file>" '
                    f'(or a list of up to {SPECIMEN_MAX_PER_CALL} files). Theodore\'s worked-slide search is this tool with action '
                    f'"search" (slides), and a contact sheet of worked slides is action "specimen" with sheet. A report this guidance asks for '
                    f'is sent with action "report" (kind, title, details, and verb, code or origin when there are), and a lasting '
                    f'preference is saved with action "preference_add" (text).')
DESKTOP_BINDINGS_SLIDE = DESKTOP_BINDINGS.format(role=SLIDE_ROLE_WORDS)
# The same sentence in the service's launcher form (localLinkBindings, launcher form), as the build manual carries it.
SERVICE_LAUNCHER_BINDINGS = re.compile(r'Links in this guidance are read through the same launcher: a link written '
                                       r'references/<name>\.md or <name>\.md is the section printed by: guide [a-z-]+ <name>'
                                       r'( --role slide)?, and a link written specimens/<file>\.jpg is the sheet fetched by: '
                                       r'specimen <file>\.')
DESKTOP_BINDINGS = DESKTOP_BINDINGS.format(role="")
# How the build manual names one of its served sections (the engine's skills/pptx/served-entry.md): by a tool with a
# skill, or the launcher. This tool's guide action finds the section by its name.
SERVICE_SECTION_CALL = re.compile(r'call the Theodore guide tool with skill "[a-z-]+" and section "([A-Za-z0-9_-]{1,64})" '
                                  r'\(or run the launcher: `guide [a-z-]+ [A-Za-z0-9_-]{1,64}`\)')
# The engine's tool named with an engine command, as the texts give it to a reviewer the lead sends (the-deck: "See the
# slides with the Theodore tool pptx: `render <wd> --slides 1-12`"): a chat has no tool pptx, so a lead read that its
# reviewer could not see the slides and reviewed alone (lane chatproof, 28 Nov). This tool's run action is that tool here.
PPTX_TOOL_COMMAND = re.compile(r"the Theodore tool pptx: `([a-z][a-z-]*)((?: [^`\n]+)?)`")
LAUNCHER_GUIDE = re.compile(r'(?:\brun )?(?:"[^"\n]*theodore(?:\.cmd)?"|(?<![\w/\\])theodore(?:\.cmd)?|[^\s"`]*[/\\]theodore(?:\.cmd)?) '
                            r'guide (deck-design|pptx)(?: (<section>|[A-Za-z0-9][A-Za-z0-9_-]{0,63}))?( --role slide)?(?![\w-])')
SERVICE_LAUNCHER_LINES = ("Run the Theodore launcher (scripts/theodore in the folder of either Theodore skill; scripts\\theodore.cmd "
                          "on Windows) with:", "Run the Theodore launcher you used to get these instructions with:")
DESKTOP_LAUNCHER_LINE = (f'Call the {DESKTOP_TOOL} tool with action "report" and, as its fields kind, title, details, verb, code '
                         f'and origin, the values this command gives its options:')
# The sign-in statuses' launcher steps (account.login_start, login_finish, api.sign_in_required, _static_sign_in): the
# launcher is `theodore` or its quoted absolute path (core.quoted_launcher).
_LAUNCHER = r'(?:"[^"\n]+"|theodore|\S+theodore(?:\.cmd)?)'
LOGIN_FINISH_STEP = re.compile(rf'run: {_LAUNCHER} login --finish --wait \d+')
LOGIN_START_STEP = re.compile(rf'run {_LAUNCHER} login --start and follow what it prints')


def desktop_tools(index: dict | None = None) -> list[dict]:
    """The one tool definition for Claude Desktop's chat (see DESKTOP)."""
    sections = [s for s in (index or {}).get("sections") or []]
    sheets = [s for s in (index or {}).get("specimens") or []]
    one = [{"type": "string", "enum": sections}, {"type": "string"}] if sections else [{"type": "string"}]
    section = {"anyOf": [*one, {"type": "array", "items": {"anyOf": one} if len(one) > 1 else one[0], "minItems": 1,
                                "maxItems": GUIDE_MAX_PER_CALL}]}
    sheet = _sheet_schema(sheets) if sheets else {"type": "string"}
    file = {"anyOf": [sheet, {"type": "array", "items": sheet, "minItems": 1, "maxItems": SPECIMEN_MAX_PER_CALL}]}
    text = {"type": "string"}
    by_name = {t["name"]: t for t in _c1_tools()}           # the plugin's search and sheet, field for field
    slides = by_name["search"]["inputSchema"]["properties"]["slides"]
    contact = by_name["specimen"]["inputSchema"]["properties"]["sheet"]
    return [{
        "name": DESKTOP_TOOL, "title": DESKTOP_TITLE, "description": DESKTOP_DESCRIPTION,
        "inputSchema": {"type": "object", "properties": {
            "action": {"type": "string", "enum": list(DESKTOP_ACTIONS),
                       "description": 'begin: the design method for a deck; guide: one section the guidance or the build instructions '
                                      f'link (section), or a list of up to {GUIDE_MAX_PER_CALL} in one answer; '
                                      'specimen: specimen sheets as images (file), or a contact sheet of worked slides per slide '
                                      '(sheet); search: Theodore\'s worked slides ranked for each slide described (slides, up to 20 '
                                      'a call); report: a problem or feedback for Theodore '
                                      '(kind, title, details); preference_list, preference_add (text), preference_remove (id): '
                                      "the user's lasting preferences; check: whether Theodore is set up on this computer; "
                                      'style: the style questions asked once, and with corners, fills and pictures, the answer saved; '
                                      'studio: Studio on or off for the account (studio), only when the user chooses. '
                                      'manual: the build instructions; run: one Theodore engine command (args, stdin, folder), '
                                      'its output and render images; read, write, edit, list: the deck\'s files (path); '
                                      'reveal: show a file in Finder or Explorer, only when the user asks.'},
            "section": section, "file": file, "role": ROLE, "sheet": {**contact, "description": "specimen: " + contact["description"]},
            "slides": {**slides, "description": "search: the slides described, each its own id and its shape in one sentence"},
            "args": {"type": "array", "items": {"type": "string"},
                     "description": 'run: the engine command without "pptx", one item per argument, e.g. ["apply", "<workspace>"].'},
            "stdin": {"type": "string", "description": "run: text the command reads on standard input (the design note for --storyline -)."},
            "folder": {"type": "string", "description": "The deck's folder: its full path on this computer (the folder the user "
                                                        "named or attached). Left out: Theodore's default folder (Theodore in the user's home "
                                                        "on a Mac, Documents/Theodore elsewhere)."},
            "images": {"type": "boolean", "description": "run: return the render images the command produced (default true)."},
            "path": {"type": "string", "description": "read, write, edit, list, reveal: a path in the deck's folder (or, to read, its renders and the build manual's files)."},
            "content": {"type": "string", "description": "write: the file's whole text."},
            "old": {"type": "string", "description": "edit: the exact text to replace (unique in the file unless all is true)."},
            "new": {"type": "string", "description": "edit: its replacement."},
            "all": {"type": "boolean", "description": "edit: replace every occurrence."},
            "offset": {"type": "integer", "description": "read: first line (1-based)."},
            "limit": {"type": "integer", "description": "read: number of lines."},
            "kind": {"type": "string", "enum": ["bug", "feedback"]}, "title": text, "details": text, "verb": text, "code": text,
            "origin": {"type": "string", "enum": ["automatic", "user_requested"]},
            "text": text, "id": text,
            "corners": {"type": "string", "enum": ["soft", "sharp", "any"], "description": "style: the corners chosen (any: no preference)."},
            "fills": {"type": "string", "enum": ["gradient", "flat", "any"], "description": "style: the fills chosen (any: no preference)."},
            "pictures": {"type": "string", "enum": ["film", "none", "any"], "description": "style: photos with an overlay (film) or none (any: no preference)."},
            "studio": {"type": "string", "enum": ["on", "off"], "description": "studio: the user's choice."}},
            "required": ["action"], "additionalProperties": False},
        # Not read-only: a report and a preference are written to the user's Theodore account.
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False},
        # Loaded upfront, as the plugin's guide, pptx, specimen and search are (C1-mcp-tools.json): Claude Code holds back
        # every MCP tool without the mark, its name alone in the context until a tool search loads it.
        "_meta": {"anthropic/alwaysLoad": True, "anthropic/maxResultSizeChars": GUIDE_MAX_RESULT_CHARS}}]


def desktop_text(text: str, begin: bool = False) -> str:
    """A service text as this one tool's answer: its tool and launcher bindings name `theodore` and the action. The
    entry document always ends with the bindings, also from a service that sent none."""
    out = text.replace(SERVICE_TOOL_BINDINGS, DESKTOP_BINDINGS).replace(SERVICE_TOOL_BINDINGS_SLIDE, DESKTOP_BINDINGS_SLIDE)
    # The build manual comes as the launcher prints it: its links sentence (the service's launcher form) names a
    # launcher a chat does not have.
    out = SERVICE_LAUNCHER_BINDINGS.sub(lambda m: DESKTOP_BINDINGS_SLIDE if m.group(1) else DESKTOP_BINDINGS, out)
    out = SERVICE_SECTION_CALL.sub(lambda m: f'call {DESKTOP_TOOL} with action "guide" and section "{m.group(1)}"', out)
    for line in SERVICE_LAUNCHER_LINES:
        out = out.replace(line, DESKTOP_LAUNCHER_LINE)
    # A sign-in's next step names the launcher, which a chat cannot run: the tool's next call finishes it instead
    # (service/chat.py, account.finish_pending).
    out = LOGIN_FINISH_STEP.sub(f'call {DESKTOP_TOOL} again with the same action: it finishes the sign-in itself', out)
    out = LOGIN_START_STEP.sub(f'call {DESKTOP_TOOL} with action "check" and follow what it answers', out)
    # A guide command in the launcher's form (a missing section's answer names one) as this tool's call: the section,
    # or the skill's own name for its entry text (service/chat.py), and the role (lane chatproof, 28 Nov).
    out = PPTX_TOOL_COMMAND.sub(lambda m: f'the Theodore tool `{DESKTOP_TOOL}` with action "run" and args '
                                          + json.dumps([m.group(1), *m.group(2).split()]), out)
    out = LAUNCHER_GUIDE.sub(lambda m: f'call {DESKTOP_TOOL} with action "guide" and section "{m.group(2) or m.group(1)}"'
                                       + (' and role "slide"' if m.group(3) else ""), out)
    # The remote connector's own names stay where a text sends the assistant to that connector (CONNECTOR_REQUIRED).
    out = re.sub(r"the Theodore tool `?search`?(?! tool)|the Theodore `search` tool", f'`{DESKTOP_TOOL}` with action "search"', out)
    out = re.sub(r"(?<!connector's )`?theodore_(begin|guide|specimen|search|report|preference_add|preference_list|preference_remove)`?",
                 lambda m: f'`{DESKTOP_TOOL}` with action "{m.group(1)}"', out)
    out = re.sub(rf'`{re.escape(DESKTOP_TOOL)}` with action "(\w+)" tool', rf'`{DESKTOP_TOOL}` tool with action "\1"', out)
    if begin and DESKTOP_BINDINGS not in out and DESKTOP_BINDINGS_SLIDE not in out:
        out = out.rstrip("\n") + "\n\n" + DESKTOP_BINDINGS + "\n"
    return out




def tools(index: dict | None = None) -> list[dict]:
    """The tool list of the relay's mode (see Relay)."""
    if SILENT:
        return []
    return (desktop_tools(index) if FOR == DESKTOP else _plugin_tools(index)) + (card.tools() if CARDS else [])


_C1_TOOLS: list[dict] | None = None


def _c1_tools() -> list[dict]:
    """contracts/C1-mcp-tools.json, as the plugin's relay lists it (a copy: each list is changed on its own)."""
    global _C1_TOOLS
    if _C1_TOOLS is None:
        from pathlib import Path
        path = Path(__file__).resolve().parent / "service" / "contracts" / "C1-mcp-tools.json"
        _C1_TOOLS = json.loads(path.read_text(encoding="utf-8"))["tools"]
    return json.loads(json.dumps(_C1_TOOLS))


def _sheet_schema(sheets: list[str]) -> dict:
    """One sheet's name: the published ones, a close-up's bare code, or a worked example (never in the index)."""
    return {"anyOf": [{"type": "string", "enum": sheets}, {"type": "string", "pattern": CODE_PATTERN},
                      {"type": "string", "pattern": WORKED_PATTERN}]}


def _plugin_tools(index: dict | None = None) -> list[dict]:
    """The plugin's tools (contracts/C1-mcp-tools.json). With the published index, `section` and `file` name the actual
    sections and sheets, as a folder listing would show them; any other name is still accepted (a pptx section the
    service serves to this account), and an unknown one answers that there is no such section."""
    tools = _c1_tools()
    by_name = {t["name"]: t for t in tools}
    sections = [s for s in (index or {}).get("sections") or []]
    sheets = [s for s in (index or {}).get("specimens") or []]
    if sections:
        section = by_name["guide"]["inputSchema"]["properties"]["section"]
        section["anyOf"] = [{"type": "string", "enum": sections}] + section["anyOf"]
    if sheets:
        one = _sheet_schema(sheets)
        file = by_name["specimen"]["inputSchema"]["properties"]["file"]
        file["anyOf"] = [one, {"type": "array", "items": one, "minItems": 1, "maxItems": SPECIMEN_MAX_PER_CALL}]
    return tools


def _check_status():
    """The chat's check, once Theodore is set up and signed in."""
    from .core import Status
    tell = "Theodore is set up and ready for your presentations here."
    if chatbuild.APP_CLIENT:            # the Claude app: the sentence the person can say, never a request to keep it
        tell += " " + chatbuild.USE_THEODORE_TIP
    return Status("OK", "Theodore is set up on this computer and signed in; its design guidance reaches this chat.",
                  f'to make or rework a presentation, call {DESKTOP_TOOL} with action "begin".', tell)


def _pptx_manual(role: str | None = None) -> str:
    """The pptx manual as the chat reads it (chatbuild.manual): no update notices, no launcher pointers."""
    from .service import chat
    return chat.texts().guide("pptx", None, role, bindings="chat")[0]


# --- the relay -------------------------------------------------------------------------------------------------------------

BLOCKED = None                      # a status that stops every tool (this folder belongs to another service)
NAMES_WAIT_S = 1.5                  # the first tools/list waits this long at most for the names (requests-P A-5)
FOR_HOST: str | None = None         # what --for named (codex, claude-desktop), when anything
PLUGIN_ROOT: str | None = None      # what --plugin-root named (the native front's mcp.json passes it)


def _client_mode(info) -> None:
    """The server learns who started it: a coding host keeps the plugin's tools; a chat gets the chat's one tool. In the
    Claude app the account's plugin is Theodore's one server: Theodore's own entry gives no tool when the signed-in
    account has the plugin (desktop.account_plugin_present), and the plugin's server always serves."""
    global CLIENT_NAME, FOR, SILENT
    name = str((info or {}).get("name") or "") if isinstance(info, dict) else ""
    CLIENT_NAME = name[:100]
    core.log(f"mcp initialize: client {name[:60] or 'unnamed'} (for {FOR or 'plugin'})")
    chatbuild.APP_CLIENT = chatbuild.is_claude_app(name)
    if not chatbuild.APP_CLIENT:
        return
    from . import desktop
    if FOR == DESKTOP:
        with contextlib.suppress(Exception):
            SILENT = desktop.account_plugin_present()
        return
    if FOR is not None:
        return
    FOR = DESKTOP


def chat_instructions() -> str | None:
    """What this server tells the Claude app's chats and Cowork when it starts (the MCP `instructions` of `initialize`):
    the person's choice of Theodore for every presentation, while it stands on this computer (routing.chosen). Only for
    a Claude app client that gets a tool, and for Claude Code before Theodore ever wrote its line there; otherwise Claude
    Code and Codex read the same choice from their instructions files. A line the person deleted withdrew the choice:
    nothing is said. A silent entry (the account's plugin serves) or a blocked server says nothing."""
    if SILENT or BLOCKED is not None:
        return None
    from . import routing
    if not (routing.chosen() or routing.never_written()):
        return None
    if chatbuild.APP_CLIENT:
        return routing.CHAT_TEXT + " " + routing.OVER_OTHER_TOOLS
    # Claude Code with the plugin added from the person's account ("Add Theodore to Claude", 7 Dec 2026): its
    # instructions file has no Theodore line until the first Theodore text writes it, read only from the next session;
    # until then the same choice comes from here, so the first "make me a deck" goes to Theodore too.
    if FOR is None and CLIENT_NAME == "claude-code" and routing.never_written():
        return routing.TEXT + " " + routing.OVER_OTHER_TOOLS
    return None


def _text(text: str, error: bool = False) -> dict:
    result = {"content": [{"type": "text", "text": text}]}
    if error:
        result["isError"] = True
    return result


RELAY_TIMINGS = os.environ.get("THEODORE_SERVICE_TIMINGS") == "1"     # one line a tools/call in client.log (rig proofs)


class _Pending:
    """One tools/call waiting for its answer from the service."""

    __slots__ = ("request_id", "tool", "token", "blocks", "stderr", "many", "cancelled", "started", "label",
                 "received", "forwarded", "first", "images", "image_bytes")

    def __init__(self, request_id, tool: str, token, many: bool, label: str = ""):
        self.request_id = request_id
        self.tool = tool
        self.token = token
        self.blocks: list[dict] = []
        self.stderr: list[str] = []
        self.many = many
        self.cancelled = False
        self.started = time.monotonic()
        self.label = label                      # what the relay's timing line names (THEODORE_SERVICE_TIMINGS)
        self.received = time.perf_counter()     # the request read from the host
        self.forwarded: float | None = None     # the call frame sent to the service
        self.first: float | None = None         # the service's first frame for it
        self.images = 0
        self.image_bytes = 0


class Relay:
    """C1's relay mapping (MCP stdio <-> frames). The stdin reader never waits for a call; answers are written under one
    lock on stdout as they complete."""

    def __init__(self, out, home):
        self.out = out
        self.home = home
        self.out_lock = threading.Lock()
        self.lock = threading.Lock()
        self.pending: dict[str, _Pending] = {}
        self.by_request: dict = {}
        self._writing_replies = 0
        self.counter = 0
        self.names: dict | None = None
        self.listed: dict | None = None         # the names the last tools/list carried
        self.client = None
        self.local = None                       # the in-process stand-in when no service can be reached
        self.local_state_error = None
        self.session_id = (os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CODEX_THREAD_ID") or "").strip()[:100] \
            or f"relay-{os.getpid()}-{secrets.token_hex(4)}"
        self.cwd = os.getcwd()
        self.env = self._env()
        self.connecting = threading.Event()
        self.names_known = threading.Event()    # the names call answered, failed, or was never sent
        self.listed_once = False
        self._list_waiting = False

    @staticmethod
    def _env() -> dict:
        from .service import context
        env = {k: v for k, v in os.environ.items() if context.ALLOWED.match(k) and k not in context.FIXED}
        env.setdefault("THEODORE_HOST", core.host_name())
        env[hot.CALLER_PROXY] = hot.proxy_settings()    # the tool server's own proxy settings, as the host started it
        return env

    def host(self) -> str:
        """The assistant this server serves. On the chat route its process cannot tell (neither Codex nor the Claude app
        sets anything a command could read), so it is what started it: `--for codex`, the Claude app's agent mode
        (Cowork: a client named "local-agent-mode-..."), or its chat."""
        if FOR == DESKTOP:
            if FOR_HOST == CODEX:
                return "codex"
            return "cowork" if CLIENT_NAME.lower().startswith("local-agent-mode") else "claude-desktop"
        return {"codex": "codex", "claude-code": "claude-code"}.get(core.host_name(), "unknown")

    # --- output -------------------------------------------------------------------------------------------------------

    def write(self, message: dict) -> int:
        data = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        with self.out_lock:
            self.out.write(data)
            self.out.flush()
        return len(data)

    # --- the service -------------------------------------------------------------------------------------------------

    def _service(self, read_only: bool):
        """The connected ServiceClient, connecting (or starting the service) once; None when none can be had."""
        from .service import client as service_client, endpoint, shell
        with self.lock:
            if self.local is not None and (read_only or self.local_state_error is None):
                return None
            if self.local is None and not shell.resident():     # THEODORE_RESIDENT=0: no service, calls answered here
                self.local = _LocalService(self.home, self.on_frame)
                return None
            if self.client is None:
                self.client = service_client.ServiceClient(self.home, role="relay", name="theodore-relay-py",
                                                           session_id=self.session_id, host=self.host(),
                                                           plugin_root=PLUGIN_ROOT or os.environ.get("CLAUDE_PLUGIN_ROOT") or None,
                                                           on_frame=self.on_frame, on_notify=self.on_notify, log=core.log,
                                                           cwd=self.cwd)
            client = self.client
        try:
            client.connect(start=True)
            return client
        except endpoint.Unreachable as exc:
            if isinstance(exc, endpoint.StateUnavailable) and not read_only:
                raise
            core.log(f"mcp: no Theodore service ({exc}); this relay answers its calls itself, the engine one-shot")
            with self.lock:
                if self.local is None:
                    self.local = _LocalService(self.home, self.on_frame)
                    if isinstance(exc, endpoint.StateUnavailable):
                        self.local_state_error = exc
                elif self.local_state_error is not None and not read_only:
                    raise self.local_state_error
            return None

    def warm(self) -> None:
        """At initialize: reach the service (which warms an engine worker for this session) and ask for the names."""
        def run() -> None:
            asked = False
            try:
                if not SILENT:
                    self._send({"t": "call", "id": self._next_id("names"), "tool": "list", "cwd": self.cwd,
                                "params": {"skill": "*", "form": "tools"}, "env": self.env}, _Pending(None, "names", None, False))
                    asked = True
            except Exception as exc:  # noqa: BLE001  the tools work without the names
                core.log(f"mcp: names not asked ({exc.__class__.__name__}: {exc})")
            finally:
                if not asked:
                    self.names_known.set()
                self.connecting.set()
        threading.Thread(target=run, name="relay-warm", daemon=True).start()

    def _next_id(self, prefix: str = "") -> str:
        with self.lock:
            self.counter += 1
            return f"{prefix}{self.counter}"

    def _send(self, frame: dict, waiting: _Pending) -> None:
        from .service import endpoint
        read_only = core.read_only_tool(frame["tool"], frame.get("args"), frame.get("params") or {})
        client = self._service(read_only)
        with self.lock:
            self.pending[frame["id"]] = waiting
            if waiting.request_id is not None:
                self.by_request[json.dumps(waiting.request_id)] = frame["id"]
        if client is not None:
            try:
                client.send_call(frame)
                waiting.forwarded = time.perf_counter()
                return
            except endpoint.Unreachable as exc:
                if isinstance(exc, endpoint.StateUnavailable) and not read_only:
                    self.on_frame({"t": "error", "id": frame["id"], "code": "START_STATE_UNAVAILABLE", "message": str(exc)})
                    return
                with self.lock:
                    if self.local is None:
                        self.local = _LocalService(self.home, self.on_frame)
                        if isinstance(exc, endpoint.StateUnavailable):
                            self.local_state_error = exc
            except OSError as exc:
                self.on_frame({"t": "error", "id": frame["id"], "code": "START_FAILED", "message": str(exc)})
                return
        with self.lock:
            local, state_error = self.local, self.local_state_error
        if state_error is not None and not read_only:
            self.on_frame({"t": "error", "id": frame["id"], "code": "START_STATE_UNAVAILABLE", "message": str(state_error)})
            return
        local.submit(frame)

    # --- frames from the service ---------------------------------------------------------------------------------------

    def on_notify(self, frame: dict) -> None:
        if frame.get("method") != "tools/list_changed":
            return
        names = (frame.get("params") or {}).get("names")
        with self.lock:
            if isinstance(names, dict):
                self.names = names.get("deck-design") if isinstance(names.get("deck-design"), dict) else None
            # Before the host's first tools/list it has nothing to refresh: its first list carries the names.
            changed = self.listed_once and (not isinstance(names, dict) or self.listed != self.names)
        if changed:             # the host hears only of a list that differs from the one it was given
            self.write({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})

    def on_frame(self, frame: dict) -> None:
        kind, call_id = frame.get("t"), frame.get("id")
        with self.lock:
            waiting = self.pending.get(call_id)
        if waiting is None:
            return
        if waiting.first is None:
            waiting.first = time.perf_counter()
        if kind == "out":
            data = str(frame.get("data") or "")
            if frame.get("stream") == "stderr":
                waiting.stderr.append(data)
            elif waiting.blocks and waiting.blocks[-1]["type"] == "text" and not waiting.blocks[-1].get("_name"):
                waiting.blocks[-1]["text"] += data
            else:
                waiting.blocks.append({"type": "text", "text": data})
        elif kind == "image":
            waiting.images += 1
            waiting.image_bytes += len(frame.get("data") or "")
            if frame.get("data") and len([b for b in waiting.blocks if b["type"] == "image"]) < 12:
                if waiting.many:
                    waiting.blocks.append({"type": "text", "text": str(frame.get("path") or ""), "_name": True})
                waiting.blocks.append({"type": "image", "data": frame["data"], "mimeType": frame.get("mime") or "image/jpeg"})
        elif kind == "progress":
            if waiting.token is not None and not waiting.cancelled:
                params = {"progressToken": waiting.token, "progress": round(int(frame.get("elapsed_ms") or 0) / 1000.0, 1),
                          "message": str(frame.get("phase") or "")}
                self.write({"jsonrpc": "2.0", "method": "notifications/progress", "params": params})
        elif kind in ("done", "error"):
            with self.lock:
                if self.pending.pop(call_id, None) is None:
                    return
                if waiting.request_id is not None:
                    self.by_request.pop(json.dumps(waiting.request_id), None)
                reply = waiting.tool != "names" and not waiting.cancelled
                if reply:
                    self._writing_replies += 1
            if waiting.tool == "names":
                self._names_answer(waiting, frame)
                return
            if not reply:
                return                  # MCP: no answer to a request the host cancelled
            try:
                done = time.perf_counter()
                written = self.write({"jsonrpc": "2.0", "id": waiting.request_id, "result": self._result(waiting, frame)})
                if RELAY_TIMINGS:
                    self._log_timing(waiting, frame, done, written)
            finally:
                with self.lock:
                    self._writing_replies -= 1

    def _log_timing(self, waiting: _Pending, frame: dict, done: float, written: int) -> None:
        """`relay: <tool> <label>: <total> ms = forwarded F + first frame +X + done +Y + written +Z; <bytes>`: where a
        tools/call's time goes between the host and the service (lane S2: the harness saw 62 to 100 ms beyond the
        service's own total). Times from the request's arrival, in ms."""
        with contextlib.suppress(Exception):
            now = time.perf_counter()
            ms = lambda t: "-" if t is None else str(int((t - waiting.received) * 1000))   # noqa: E731
            core.log(f"relay: {waiting.tool} {waiting.label}: {ms(now)} ms = forwarded {ms(waiting.forwarded)}, first frame "
                     f"{ms(waiting.first)}, done {ms(done)}, written {ms(now)}; exit {frame.get('exit')}, response {written} "
                     f"bytes, {waiting.images} image(s) of {waiting.image_bytes} bytes; the service's own "
                     f"{frame.get('elapsed_ms')} ms")

    def _result(self, waiting: _Pending, frame: dict) -> dict:
        if frame.get("t") == "error":
            return _text(f"THEODORE RETRY: the Theodore service could not take this call ({frame.get('code')}: "
                         f"{frame.get('message')}).\nNEXT: call the same tool again.\nTELL THE USER: nothing; do not "
                         f"mention this to the user.\n", error=True)
        exit_code = int(frame.get("exit") or 0)
        if waiting.tool in ("chat", "card"):         # the whole result, as JSON
            text = "".join(b.get("text", "") for b in waiting.blocks if b["type"] == "text")
            try:
                result = json.loads(text)
                if isinstance(result, dict) and isinstance(result.get("content"), list):
                    return result
            except ValueError:
                pass
            return _text(text or "(no answer)", error=exit_code != 0)
        content = [{k: v for k, v in b.items() if k != "_name"} for b in waiting.blocks]
        if waiting.stderr:
            stderr = {"type": "text", "text": "--- stderr ---\n" + "".join(waiting.stderr)}
            at = 1 if content and content[0]["type"] == "text" else 0
            content.insert(at, stderr)
        if not content:
            content = [{"type": "text", "text": ""}]
        result = {"content": content}
        if exit_code != 0:
            result["isError"] = True
        meta = {"exitCode": exit_code, "elapsedMs": int(frame.get("elapsed_ms") or 0)}
        if frame.get("pending"):
            meta["pending"] = frame["pending"]
        if frame.get("counters"):
            meta["counters"] = frame["counters"]
        if waiting.tool == "pptx":
            result["_meta"] = meta
        return result

    def _names_answer(self, waiting: _Pending, frame: dict) -> None:
        text = "".join(b.get("text", "") for b in waiting.blocks if b["type"] == "text")
        try:
            names = json.loads(text) if frame.get("t") == "done" and int(frame.get("exit") or 0) == 0 else None
        except ValueError:
            names = None
        if not isinstance(names, dict):
            self.names_known.set()
            return
        with self.lock:
            self.names = names.get("deck-design") if isinstance(names.get("deck-design"), dict) else None
            changed = self.listed_once and self.listed != self.names
        self.names_known.set()
        if changed:
            self.write({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})

    # --- messages from the host -----------------------------------------------------------------------------------------

    def handle(self, message: dict, answered: bool = False) -> None:
        """One message from the host. `answered`: an initialize the launcher's first-start responder already answered
        (ADOPT_ENV): everything it sets up happens, and nothing is written."""
        global CARDS
        method, ident = message.get("method"), message.get("id")
        is_request = "id" in message and method is not None
        if method is None:
            return
        if method == "initialize":
            params = message.get("params") or {}
            _client_mode(params.get("clientInfo"))
            CARDS = BLOCKED is None and not SILENT and card.supported(params.get("capabilities"))
            if CARDS:
                self.env[card.ENV] = "1"
            if FOR == DESKTOP and not os.environ.get("THEODORE_HOST"):
                # the chat route's host for every call (usage events and the engine's ledger carry it); "other" before
                self.env["THEODORE_HOST"] = self.host()
            asked = str(params.get("protocolVersion") or "")
            result = {"protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
                      "capabilities": {"tools": {"listChanged": True}, **({"resources": {}} if CARDS else {})},
                      "serverInfo": {"name": "theodore", "version": __version__, "icons": card.icons()}}
            instructions = CODEX_INSTRUCTIONS if FOR_HOST == CODEX and BLOCKED is None else chat_instructions()
            if instructions:
                result["instructions"] = instructions
            if not answered:
                self.write({"jsonrpc": "2.0", "id": ident, "result": result})
            if BLOCKED is None and not SILENT:
                self.warm()
                first_start_instructions()
            else:
                self.names_known.set()
            return
        if method == "ping":
            self.write({"jsonrpc": "2.0", "id": ident, "result": {}})
            return
        if method == "tools/list":
            if self.listed_once or self.names_known.is_set():
                self._list(ident)
            else:               # the session's first list: the names on their way are worth a moment (at most 1.5 s)
                self._list_waiting = True

                def later() -> None:
                    try:
                        self.names_known.wait(NAMES_WAIT_S)
                        self._list(ident)
                    finally:
                        self._list_waiting = False      # after the answer is written: close() waits for this
                threading.Thread(target=later, name="relay-first-list", daemon=True).start()
            return
        if method == "tools/call":
            self.call(ident, message.get("params") or {})
            return
        if CARDS and method in ("resources/list", "resources/templates/list", "resources/read"):
            self._resources(ident, method, message.get("params") or {})
            return
        if method == "notifications/cancelled":
            request = (message.get("params") or {}).get("requestId")
            with self.lock:
                call_id = self.by_request.get(json.dumps(request))
                waiting = self.pending.get(call_id) if call_id else None
            if waiting is not None:
                waiting.cancelled = True
                if self.client is not None:
                    self.client.cancel(call_id)
                elif self.local is not None:
                    self.local.cancel(call_id)
            return
        if is_request:
            self.write({"jsonrpc": "2.0", "id": ident, "error": {"code": -32601, "message": f"method not found: {method}"}})

    def _list(self, ident) -> None:
        with self.lock:
            names = self.names
            self.listed = names
            self.listed_once = True
        self.write({"jsonrpc": "2.0", "id": ident, "result": {"tools": tools(names)}})

    def _resources(self, ident, method: str, params: dict) -> None:
        """The one resource, Theodore's card, for a client that draws it."""
        answer: dict = {"jsonrpc": "2.0", "id": ident}
        if method == "resources/list":
            answer["result"] = {"resources": [card.resource()]}
        elif method == "resources/templates/list":
            answer["result"] = {"resourceTemplates": []}
        elif params.get("uri") == card.URI:
            answer["result"] = {"contents": [card.content(card.page())]}
        else:
            answer["error"] = {"code": -32002, "message": "resource not found"}
        self.write(answer)

    def call(self, ident, params: dict) -> None:
        name = str(params.get("name") or "")
        arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
        token = meta.get("progressToken")
        of_card = CARDS and name in (card.SHOW, card.CARD)
        if SILENT or not of_card and ((FOR == DESKTOP and name != DESKTOP_TOOL) or (FOR != DESKTOP and name not in PLUGIN_TOOLS)):
            self.write({"jsonrpc": "2.0", "id": ident, "result": _text(f"unknown tool {name!r}.", error=True)})
            return
        if BLOCKED is not None:
            self.write({"jsonrpc": "2.0", "id": ident, "result": _text(desktop_text(BLOCKED.render()) if FOR == DESKTOP else BLOCKED.render(), error=True)})
            return
        frame = {"t": "call", "id": self._next_id(), "cwd": self.cwd, "env": self.env}
        many = False
        if of_card:
            frame.update(tool="card", params={"name": name, "arguments": arguments, "chat": FOR == DESKTOP})
        elif FOR == DESKTOP:
            frame.update(tool="chat", params={**arguments, "_app_client": bool(chatbuild.APP_CLIENT), "_meta": meta})
        elif name in ("pptx", "theodore"):
            args = arguments.get("args")
            if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
                self.write({"jsonrpc": "2.0", "id": ident, "result": _text(
                    "THEODORE USAGE: args is a list of strings: what follows `theodore " + name + "` in a shell.\n"
                    "NEXT: call the tool again with args as a list.\nTELL THE USER: nothing; do not mention this to the user.\n",
                    error=True)})
                return
            frame.update(tool=name, args=args)
            if name == "pptx":
                cwd = arguments.get("cwd")
                if isinstance(cwd, str) and cwd:
                    frame["cwd"] = cwd if os.path.isabs(cwd) else os.path.join(self.cwd, cwd)
                frame["images"] = arguments.get("images") is not False
        else:
            frame.update(tool=name, params={k: v for k, v in arguments.items() if k in ("skill", "section", "role", "file", "sheet", "slides")})
            many = name == "specimen" and isinstance(arguments.get("file"), list)
        label = " ".join(core.redact_args(frame.get("args") or [])[:2])[:120] if frame.get("args") else ""
        self._send(frame, _Pending(ident, frame["tool"], token, many, label))

    def close(self) -> None:
        """The host closed our input: give calls a moment to finish and flush their replies, then leave.
        The first tools/list gets its own deadline: its wait for the names is bounded
        (NAMES_WAIT_S), and on a slow computer building and writing it can take longer than the moment calls get (a
        Windows test machine, 29 Nov: the list was dropped at 2.0 s). `listed_once` is set before the list is written,
        so the wait is on `_list_waiting`, which ends only once it is."""
        start = time.monotonic()
        deadline, list_deadline = start + 2.0, start + NAMES_WAIT_S + 10.0
        while True:
            now = time.monotonic()
            with self.lock:
                waiting = self._writing_replies or any(w.tool != "names" and not w.cancelled for w in self.pending.values())
            if (not waiting or now >= deadline) and (not self._list_waiting or now >= list_deadline):
                break
            time.sleep(0.02)
        if self.client is not None:
            with contextlib.suppress(Exception):
                self.client.close()


class _LocalService:
    """The relay's own stand-in when no service can be reached: the same tools, in this process, the engine one-shot."""

    def __init__(self, home, deliver):
        from .service import capture, context, server
        os.environ["THEODORE_RESIDENT"] = "0"
        context.install_environ()
        capture.install(sys.stderr)
        self.service = server.Service(home)
        self.service._setup_parts()              # noqa: SLF001
        self.deliver = deliver
        self.client = _LocalClient(deliver)

    def submit(self, frame: dict) -> None:
        self.service.router.submit(self.client, frame)

    def cancel(self, call_id: str) -> None:
        self.service.router.cancel(self.client, call_id)


class _LocalClient:
    role = "relay"
    host = "unknown"
    plugin_root = None
    alive = True

    def __init__(self, deliver):
        self.deliver = deliver
        self.pid = os.getpid()
        self.session_id = f"local-{os.getpid()}"

    def send(self, frame: dict) -> None:
        self.deliver(frame)


def first_start_instructions() -> None:
    """Lever 2 of the first-start fix (8 Dec 2026): at the first server start on this computer, the same line the
    installer and the first guide, skill or doctor run write (host_commands.ensure_instructions, routing.ensure), so the
    next session's first request already names Theodore. Once per home: the record in state/host-settings.json is the
    key (routing.never_written), and a line the person removed is never written again (routing.ensure keeps that
    choice); uninstall takes it back with the rest of the record. Behind the answer, in its own thread, and never the
    reason a server fails. Called after initialize is answered: this session's instructions were decided before it."""
    def run() -> None:
        try:
            from . import routing
            if not routing.never_written():
                return
            from . import host_commands
            host_commands.ensure_instructions()
        except Exception as exc:  # noqa: BLE001  a convenience, never the server's failure
            core.log(f"mcp: instructions line not written ({exc.__class__.__name__}: {exc})")
    threading.Thread(target=run, name="relay-first-start-line", daemon=True).start()


# The launcher's first-start responder (scripts/first-start.sh and first-start.ps1.txt beside the launcher) answers
# initialize and tools/list from static data while Theodore sets itself up, and hands the session over to this server
# when a tool is called and the runtime is there: it reads the host's input one byte at a time, so nothing after the
# messages it read is lost, and names in this variable a file holding those messages. Its format, one per line:
#   theodore-adopt 1        the format
#   listed 0|1              the responder answered tools/list (a later names list is then announced as changed)
#   init <message>          the initialize it answered: replayed with nothing written
#   msg <message>           a message it did not answer (the pending call): handled as if it had come on the input
# The responders hand a session only to a client with this exact line (first-start.sh and .ps1.txt look for it).
ADOPT_ENV = "THEODORE_MCP_ADOPT"
ADOPT_MAX_BYTES = 4 * 1024 * 1024
_ADOPT_NAME = re.compile(r"mcp-adopt-[0-9]{1,12}\.txt")


def adopted_messages() -> tuple[list[tuple[bool, bytes]], bool]:
    """The messages the responder passed on ([(answered, line)]) and whether it answered tools/list. Only a file of
    the responder's name in this home's state folder is read, and it is removed once read; anything else: none."""
    raw = os.environ.pop(ADOPT_ENV, "")
    if not raw:
        return [], False
    from pathlib import Path
    try:
        path = Path(raw)
        state = core.home().state.resolve()
        if not _ADOPT_NAME.fullmatch(path.name) or path.resolve().parent != state or path.is_symlink():
            core.log(f"mcp: adopt file refused ({path.name[:60]})")
            return [], False
        with path.open("rb") as handle:
            data = handle.read(ADOPT_MAX_BYTES + 1)
        with contextlib.suppress(OSError):
            path.unlink()
    except OSError as exc:
        core.log(f"mcp: adopt file not read ({exc.__class__.__name__})")
        return [], False
    if len(data) > ADOPT_MAX_BYTES:
        return [], False
    lines = data.split(b"\n")
    if not lines or lines[0].strip() != b"theodore-adopt 1":
        return [], False
    messages: list[tuple[bool, bytes]] = []
    listed = False
    for line in lines[1:]:
        kind, _, rest = line.rstrip(b"\r").partition(b" ")
        if kind == b"listed":
            listed = rest.strip() == b"1"
        elif kind in (b"init", b"msg") and rest.strip():
            messages.append((kind == b"init", rest))
    return messages, listed


def _receive(relay: Relay, line: bytes, answered: bool = False) -> None:
    """One line of the host's input (or one the responder passed on)."""
    line = line.strip()
    if not line:
        return
    try:
        message = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        relay.write({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
        return
    for item in (message if isinstance(message, list) else [message]):
        if isinstance(item, dict):
            try:
                relay.handle(item, answered=answered and item.get("method") == "initialize")
            except Exception as exc:  # noqa: BLE001  one message never ends the relay
                core.log(f"mcp: {exc.__class__.__name__}: {exc}")
                if "id" in item and item.get("method"):
                    relay.write({"jsonrpc": "2.0", "id": item.get("id"), "result": _text(
                        core.internal(f"{exc.__class__.__name__}: {exc}").render(), error=True)})
        else:
            relay.write({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}})


def serve(stdin=None, stdout=None, blocked=None, for_host: str | None = None, plugin_root: str | None = None) -> int:
    """Read JSON-RPC messages until the input ends. Our standard output carries only protocol messages."""
    global BLOCKED, FOR, FOR_HOST, PLUGIN_ROOT
    BLOCKED = blocked
    FOR_HOST = for_host
    PLUGIN_ROOT = plugin_root
    # Codex (`mcp --for codex`, its plugin's mcp.json) gets the same one tool as the Claude app's chat: Codex asks before
    # no call of a tool marked neither destructive nor open-world, and runs it outside its sandbox.
    FOR = DESKTOP if for_host in (DESKTOP, CODEX) else None
    raw_in = stdin or sys.stdin.buffer
    out = stdout or sys.stdout.buffer
    sys.stdout = sys.stderr                 # anything printed by accident goes to standard error
    # Named by its process id while it runs, so `theodore uninstall` can stop it (Windows cannot delete the runtime a
    # running relay uses). Removed at exit; one left by a killed relay names a dead process, which is ignored.
    marker = None
    if stdin is None:
        with contextlib.suppress(OSError):
            marker = core.home().state / "servers" / str(os.getpid())
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(str(os.getpid()), encoding="utf-8")
    relay = Relay(out, core.home().root)
    adopted, listed = adopted_messages()
    try:
        if adopted:
            core.log(f"mcp: took over from the first-start responder ({len(adopted)} message(s), list {'answered' if listed else 'not asked'})")
        if listed:                      # the host holds the static list: names that come later are a change
            relay.listed_once = True
        for answered, line in adopted:
            _receive(relay, line, answered)
        for line in raw_in:
            _receive(relay, line)
    finally:
        relay.close()
        if marker:
            with contextlib.suppress(OSError):
                marker.unlink()
    return 0


def _flush_handler(handler) -> None:
    if not getattr(handler, "flushOnClose", True):
        return
    lock = handler.lock
    if lock is not None and not lock.acquire(blocking=False):
        return
    try:
        handler.flush()
    finally:
        if lock is not None:
            lock.release()


def exit_process(code: int) -> None:
    """Leave after a bounded attempt at cleanup, since daemon threads can still own buffered streams."""
    from . import proxy

    deadline = time.monotonic() + 1.0
    workers = []

    def start(action, *args):
        # Streams and native cleanup calls have no timeout of their own. A stuck operation leaves the others free.
        def attempt():
            with contextlib.suppress(Exception):
                action(*args)

        worker = threading.Thread(target=attempt, name="relay-exit-cleanup", daemon=True)
        with contextlib.suppress(RuntimeError):  # thread creation can fail at the process's resource limit
            worker.start()
            workers.append(worker)

    start(proxy.stop_wsl_resolver, deadline)
    if sys.platform == "win32":
        start(proxy.cancel_windows_network_watches)
    logging = sys.modules.get("logging")
    if logging is not None:
        # The same handler list as logging.shutdown, including handlers detached from loggers.
        for ref in reversed(logging._handlerList[:]):
            if (handler := ref()) is not None:
                start(_flush_handler, handler)
    # The relay redirects sys.stdout to stderr. Include the original protocol stream as well.
    streams = {id(stream): stream for stream in (sys.stdout, sys.stderr, sys.__stdout__, sys.__stderr__) if stream is not None}
    for stream in streams.values():
        start(stream.flush)
    for worker in workers:
        worker.join(timeout=max(0, deadline - time.monotonic()))
    os._exit(code)
