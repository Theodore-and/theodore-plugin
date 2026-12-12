#!/usr/bin/env python3
"""Write the front's static tool lists (front/assets/) from their sources, or check that they are in step.

  front/assets/mcp-tools.json    the plugin's tools: contract C1's C1-mcp-tools.json (the architect's), copied byte for byte
  front/assets/chat-tools.json   the chat's one tool (`mcp --for codex|claude-desktop`): the client's own
                                 mcp.desktop_tools(), so the relay shows exactly what the client's server shows
  front/assets/chat-instructions.json
                                 what the client's server tells a Claude app chat in `initialize` while the person's
                                 choice stands (mcp.chat_instructions): routing.CHAT_TEXT, and where routing.chosen()
                                 looks for the choice (its record in host-settings.json and the block's two markers),
                                 plus the Codex plugin's mcp.CODEX_INSTRUCTIONS
  front/assets/card.json         Theodore's icon, for every `initialize`, and what the server says about its card to an
                                 assistant that draws it: its tools and its resource (card.py); the card itself is read
                                 from the client
  plugins/theodore/skills/pptx/scripts/card-1.txt, card-2.txt
                                 the card as the first-start responder's answer to resources/read, after its id, in two
                                 halves: a host takes no plugin file of 256 KiB
  plugins/theodore/skills/pptx/scripts/first-start.txt
                                 what the launcher's first-start responder (first-start.sh, first-start.ps1.txt) answers
                                 to initialize and the first tools/list before Theodore is set up: the client's own
                                 server's answers on an empty home, byte for byte, with the request's id, the protocol
                                 version and the client's version left as @ID@, @PROTOCOL@ and @VERSION@ (C1, 8 Dec 2026)

The relay serves the tool lists until the service answers with its filled list (C1 "The relay's mapping", tools/list).

Usage: python3 tools/front_assets.py [--check]
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "front" / "assets"
FIRST_START = ROOT / "plugins" / "theodore" / "skills" / "pptx" / "scripts" / "first-start.txt"
CARD = (FIRST_START.with_name("card-1.txt"), FIRST_START.with_name("card-2.txt"))
C1_TOOLS = ROOT / "client" / "theodore_client" / "service" / "contracts" / "C1-mcp-tools.json"


def chat_tools() -> str:
    """mcp.desktop_tools(None) from a clean interpreter: the test-only overrides of its name and description unset."""
    env = {k: v for k, v in os.environ.items() if k not in ("THEODORE_CHAT_TOOL_NAME", "THEODORE_CHAT_TOOL_DESCRIPTION")}
    code = ("import json, sys; sys.path.insert(0, sys.argv[1]); from theodore_client import mcp; "
            "print(json.dumps({'tools': mcp.desktop_tools(None)}, indent=1, ensure_ascii=False))")
    out = subprocess.run([sys.executable, "-I", "-c", code, str(ROOT / "client")], env=env, capture_output=True, text=True,
                         encoding="utf-8", check=True)
    return out.stdout


def chat_instructions() -> str:
    """The initialize instructions for Codex and Claude chats, from a clean interpreter."""
    code = ("import json, sys; sys.path.insert(0, sys.argv[1]); from theodore_client import mcp, routing; "
            "print(json.dumps({'instructions': routing.CHAT_TEXT, 'record': routing.RECORD_KEY, 'assistant': 'claude', "
            "'begin': routing.BEGIN, 'end': routing.END, 'codex': mcp.CODEX_INSTRUCTIONS}, indent=1, ensure_ascii=False))")
    out = subprocess.run([sys.executable, "-I", "-c", code, str(ROOT / "client")], capture_output=True, text=True,
                         encoding="utf-8", check=True)
    return out.stdout


def card(whole: bool) -> str:
    """Theodore's card for the relay (its tools, its resource, its icon), or `whole` for the first-start responder."""
    code = ("import json, sys; sys.path.insert(0, sys.argv[1]); from theodore_client import card; "
            "compact = dict(ensure_ascii=False, separators=(',', ':')); "
            "print(json.dumps({'mime': card.MIME, 'extension': card.EXTENSION, 'env': card.ENV, 'folder': card.FOLDER.name, 'files': card.FILES, 'icons': card.icons(), 'tools': card.tools(), "
            "'resource': card.resource(), 'content': card.content('')}, indent=1, ensure_ascii=False) if len(sys.argv) < 3 else "
            "',\"result\":' + json.dumps({'contents': [card.content(card.page())]}, **compact) + '}')")
    out = subprocess.run([sys.executable, "-I", "-c", code, str(ROOT / "client"), *(["whole"] if whole else [])],
                         env={**os.environ, "PYTHONIOENCODING": "utf-8"}, capture_output=True, check=True)
    return out.stdout.decode("utf-8").replace("\r\n", "\n")


# The responder's data, one "<key> <value>" a line, each value one JSON-RPC answer on one line. Keys:
#   protocols      the protocol versions the server accepts (mcp.PROTOCOL_VERSIONS), the first its answer otherwise
#   init-code      initialize for Claude Code ("claude-code", no --for): routing.TEXT + OVER_OTHER_TOOLS
#   init-chat      initialize for the Claude app's chats and Cowork (chatbuild.is_claude_app, no --for): CHAT_TEXT + ...
#   init-plain     initialize for any other client without --for: no instructions
#   init-codex     initialize for `--for codex` (a client that is not the Claude app): CODEX_INSTRUCTIONS
#   tools-plugin   tools/list of the plugin's six tools (no --for, not the Claude app)
#   tools-chat     tools/list of the chat's one tool (--for codex, or the Claude app)
#   tools-card     the card's two tools, added to either list for an assistant that draws the card
#   card-wait, card-next, card-tell  what the assistant is told once the card is there, and what brings it
#   card-list      resources/list for that assistant
FIRST_START_CODE = r"""
import json, sys
sys.path.insert(0, sys.argv[1])
from theodore_client import card, mcp, routing, __version__
def answer(result, marks=0):
    text = json.dumps({"jsonrpc": "2.0", "id": "@@ID@@", "result": result}, ensure_ascii=False, separators=(",", ":"))
    assert text.count("@@ID@@") == 1 and "@ID@" not in text.replace("@@ID@@", "")
    assert text.count("@PROTOCOL@") == marks and text.count("@VERSION@") == marks
    return text.replace('"@@ID@@"', "@ID@", 1)
def init(instructions):
    result = {"protocolVersion": "@PROTOCOL@", "capabilities": {"tools": {"listChanged": True}},
              "serverInfo": {"name": "theodore", "version": "@VERSION@", "icons": card.icons()}}
    if instructions:
        result["instructions"] = instructions
    return answer(result, 1)
lines = ["# generated by tools/front_assets.py from the client (mcp.py, routing.py); do not edit",
         "protocols " + " ".join(mcp.PROTOCOL_VERSIONS),
         "init-code " + init(routing.TEXT + " " + routing.OVER_OTHER_TOOLS),
         "init-chat " + init(routing.CHAT_TEXT + " " + routing.OVER_OTHER_TOOLS),
         "init-plain " + init(None),
         "init-codex " + init(mcp.CODEX_INSTRUCTIONS),
         "tools-plugin " + answer({"tools": mcp._plugin_tools(None)}),
         "tools-chat " + answer({"tools": mcp.desktop_tools(None)}),
         "tools-card " + json.dumps(card.tools(), ensure_ascii=False, separators=(",", ":"))[1:-1],
         "card-wait " + card.WAIT, "card-next " + card.NEXT, "card-tell " + card.TELL,
         "card-list " + answer({"resources": [card.resource()]})]
for line in lines:
    assert "\n" not in line and "\r" not in line
sys.stdout.buffer.write(("\n".join(lines) + "\n").encode("utf-8"))  # bytes: a text stdout writes \r\n on Windows
"""


def first_start() -> str:
    """The responder's data from a clean interpreter (the test-only overrides of the chat tool's name and description
    unset), so it is exactly what the client's server says."""
    env = {k: v for k, v in os.environ.items() if k not in ("THEODORE_CHAT_TOOL_NAME", "THEODORE_CHAT_TOOL_DESCRIPTION")}
    out = subprocess.run([sys.executable, "-I", "-c", FIRST_START_CODE, str(ROOT / "client")], env=env, capture_output=True,
                         check=True)
    text = out.stdout.decode("utf-8")
    if "\r" in text:
        raise SystemExit("first-start data has a carriage return; it must be LF on every system")
    if "theodoreand.ai" in text:       # sync_launchers --env rewrites plugin texts; the client's own are not: no drift
        raise SystemExit("first-start data names a Theodore host; the staging stamp would make it differ from the client")
    return text


def main(argv: list[str]) -> int:
    check = "--check" in argv
    want = {"chat-tools.json": chat_tools(), "mcp-tools.json": C1_TOOLS.read_text(encoding="utf-8"),
            "chat-instructions.json": chat_instructions(), "card.json": card(whole=False), FIRST_START: first_start()}
    whole = card(whole=True)
    want |= {CARD[0]: whole[:len(whole) // 2], CARD[1]: whole[len(whole) // 2:]}
    stale = []
    for name, text in want.items():
        path = name if isinstance(name, Path) else ASSETS / name
        name = path.relative_to(ROOT).as_posix() if isinstance(name, Path) else name
        have = path.read_text(encoding="utf-8") if path.exists() else None
        if have != text:
            if check:
                stale.append(name)
            else:
                path.write_bytes(text.encode("utf-8"))      # LF and no BOM on every system
                print(f"wrote {path.relative_to(ROOT)}")
    if stale:
        print("front assets out of step: " + ", ".join(stale) + "; run python3 tools/front_assets.py", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
