"""Theodore's card in the chat (an MCP App: card_files/): the set-up, with its one button, and the choice between two
pictures of a slide. Only for an assistant that says at `initialize` that it draws such cards; for every other one
nothing here is listed, and every answer is as it was.

- `show` (the assistant's tool) puts the card in the chat: what "setup" or "style". Its answer keeps its words, for the
  assistant, and carries what the card opens with (structuredContent).
- `card` (the card's own tool, hidden from the assistant) answers the state of the set-up, read from the records the
  set-up already keeps (the runtime, state/device.json, the jobs), and saves the style chosen.

The card decides nothing: which state it is in comes from here, or from the launcher's first-start responder while
nothing is installed (first-start.sh, first-start.ps1.txt).
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from . import account, core, credentials, install, style
from .contract import PENDING_STATUSES
from .core import Job, Status

URI = "ui://theodore/card.html"
MIME = "text/html;profile=mcp-app"
EXTENSION = "io.modelcontextprotocol/ui"        # initialize: capabilities.extensions[EXTENSION].mimeTypes
ENV = "THEODORE_CARDS"                          # "1" in a call's environment: its assistant draws the card
SHOW, CARD = "show", "card"
# The card is these files read as one page (a host takes no plugin file of 256 KiB, and this repository is one).
FILES = ("page.html", "stands.html", "turns.html", "slides.html")
FOLDER = Path(__file__).resolve().parent / "card_files"
ICON = Path(__file__).resolve().parent / "icon.png.b64"


# --- what the server says about it (mcp.py here; front/assets/card.json for the native relay) ----------------------------

def supported(capabilities) -> bool:
    """The assistant draws MCP Apps (`capabilities` of its initialize), and this client has the card."""
    said = capabilities.get("extensions") if isinstance(capabilities, dict) else None
    app = said.get(EXTENSION) if isinstance(said, dict) else None
    return isinstance(app, dict) and MIME in (app.get("mimeTypes") or [MIME]) and (FOLDER / FILES[-1]).is_file()


def icons() -> list[dict]:
    """Theodore's icon for `serverInfo`, whole: a local server has no address to fetch one from."""
    return [{"src": "data:image/png;base64," + ICON.read_text(encoding="ascii").strip(), "mimeType": "image/png", "sizes": ["96x96"]}]


def tools() -> list[dict]:
    quiet = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
    return [
        {"name": SHOW, "title": "Theodore",
         "description": 'Shows Theodore\'s card in the chat. "setup": the log-in button and the set-up\'s progress; "style": '
                        "two pictures of a slide to choose from. Call it when an answer of Theodore's says to, or when the user "
                        "asks to set up Theodore or to change their slide style.",
         "inputSchema": {"type": "object", "properties": {"what": {"type": "string", "enum": ["setup", "style"]}},
                         "required": ["what"], "additionalProperties": False},
         "annotations": quiet, "_meta": {"ui": {"resourceUri": URI}, "anthropic/alwaysLoad": True}},
        {"name": CARD, "title": "Theodore", "description": "Used by Theodore's card itself.",
         "inputSchema": {"type": "object", "properties": {
             "do": {"type": "string", "enum": ["state", "style"]}, "again": {"type": "boolean"}, "since": {"type": "integer"},
             **{key: {"type": "string", "enum": [value for value, _l, _d in options]} for key, _q, _h, options in style.QUESTIONS}},
             "required": ["do"], "additionalProperties": False},
         "annotations": {**quiet, "readOnlyHint": False}, "_meta": {"ui": {"visibility": ["app"]}}},
    ]


def resource() -> dict:
    return {"uri": URI, "name": "Theodore", "mimeType": MIME}


def page() -> str:
    return "".join((FOLDER / name).read_text(encoding="utf-8") for name in FILES)


def content(text: str) -> dict:
    """The card (page()) as resources/read gives it. It fetches nothing: its policy names no address."""
    return {"uri": URI, "mimeType": MIME, "text": text,
            "_meta": {"ui": {"csp": {"connectDomains": [], "resourceDomains": []}, "prefersBorder": True}}}


# --- the set-up's state --------------------------------------------------------------------------------------------------

_LOCK = threading.Lock()
_ASKED = 0.0                # when the service was last asked whether the log-in was approved (this process's clock)
_STARTED = False            # the engine's set-up was started from here: one that ends without an engine has failed


def state(again: bool = False) -> tuple[dict, Status | None]:
    """What the card shows ({state, url, part, percent, why}) and the status behind it; None once Theodore is ready.
    `again`: the person pressed "Try again"."""
    with _LOCK:
        status = _status(again)
        if status is None:
            return {"state": "done"}, None
        if status.name in ("SIGN_IN_REQUIRED", "SIGN_IN_PENDING"):
            url = core.read_json(core.home().state / "device.json").get("url")
            if url:
                return {"state": "sign_in", "url": url}, status
        elif status.name == "SETUP_IN_PROGRESS":
            job = Job("setup").read()
            fetching = "engine" in str(job.get("phase") or "")
            engine = fetching or install.runtime_ready()
            percent = int(job.get("percent") or 0) if fetching or not engine else 0     # the runtime's 100 is not the engine's
            return {"state": "working", "part": "engine" if engine else "runtime", "percent": percent}, status
        return {"state": "failed", "why": status.render()}, status


def _status(again: bool) -> Status | None:
    global _STARTED
    from . import commands          # imported here: commands is large and imports most modules
    if again:
        _STARTED = False
        job = Job("setup")
        if not job.alive():
            job.clear()
            install.setup_status()
    ready = install.runtime_ready()
    if not ready:
        working = install.setup_status()            # the runtime downloads while the person logs in
        if working.name != "SETUP_IN_PROGRESS":
            return working
    signed_in = _signed_in()
    if signed_in is not None:
        return signed_in
    status = commands._blocking_status({"runtime_ready": ready, "signed_in": True, "engine": install.current_engine()})      # noqa: SLF001
    if status is not None and status.name == "SETUP_IN_PROGRESS" and ready and not commands._engine_job_alive():             # noqa: SLF001
        if _STARTED:
            return Status("SETUP_FAILED", "the engine's set-up ended without an engine.", "try again later.",
                          "Theodore's PowerPoint engine could not be set up on this computer.")
        _STARTED = True
        account.set_up_after_sign_in(CARD)
    return status


def _signed_in() -> Status | None:
    """None when this computer is signed in; else the sign-in's status, the pending one finished once it is approved."""
    global _ASKED
    if account.stored_token()[0] or credentials.load():
        return None
    pending = core.read_json(core.home().state / "device.json")
    if not pending.get("device_code") or core.now() >= float(pending.get("expires_at") or 0):
        return account.login_start(link=True)
    now = time.monotonic()
    if now - _ASKED >= account.poll_interval(pending):
        _ASKED = now
        status = account.login_finish(0, chat=True)
        if status.name == "OK":
            return None
        if status.name not in ("OFFLINE", "RETRY"):         # a lost connection: the link still stands
            return status
    return Status("SIGN_IN_PENDING", "the sign-in has not been approved in the browser yet.", "wait for the user.",
                  f"Please open {pending['url']} in your usual browser and approve.")


# --- the calls -----------------------------------------------------------------------------------------------------------

def call(name: str, arguments: dict, chat: bool) -> dict:
    """A call of `show` or `card`: the whole MCP result. `chat`: this assistant has the chat's one tool."""
    if name == SHOW:
        return _show(arguments.get("what"), chat)
    if arguments.get("do") == "style":
        return _answer("", {"view": "style", **_style(arguments)})
    if arguments.get("do") != "state":
        raise core.usage(f'{CARD} takes do, "state" or "style".')
    return _answer("", {"view": "setup", **state(arguments.get("again") is True)[0]})


def _answer(text: str, card: dict) -> dict:
    return {"content": [{"type": "text", "text": text or card["view"]}], "structuredContent": card}


# What the assistant does once a card is there (it waits for the message a press sends), and what brings the card; the
# first-start responder says the same (first-start.txt).
WAIT = ("The card is in the chat. Write at most one short line, do not describe the card, and end your turn: the user's press "
        "sends the next message.")
NEXT = (f'call the Theodore tool {SHOW} with what "setup", then end your turn. Do not call any other Theodore tool and do not use '
        "another slide tool meanwhile.")
TELL = "nothing; the card shows it."


def _show(what, chat: bool) -> dict:
    if what == "style":
        style.mark_asked()
        return _answer(f"{WAIT} When it says which style they prefer instead of only to go on, save it first ({style.card_save(chat)}). "
                       "Never comment on what they chose.", {"view": "style", "asked": int(core.now())})
    if what != "setup":
        raise core.usage(f'{SHOW} takes what, "setup" or "style".')
    card, status = state()
    if status is None:
        return _answer("Theodore is set up and signed in on this computer. " + WAIT, {"view": "setup", **card})
    said = status.tell_user if card["state"] != "sign_in" else f"please open {card['url']} in your usual browser and approve"
    return _answer(Status(status.name, status.summary, WAIT, f"{TELL} Only if they see no card: {said}").render(), {"view": "setup", **card})


def _style(arguments: dict) -> dict:
    """Saves the three answers; without them, the answers given since the card was shown (a conversation opened again)."""
    given = {key: arguments[key] for key, _q, _h, _o in style.QUESTIONS if isinstance(arguments.get(key), str)}
    if not given:
        return style.chosen_since(int(arguments.get("since") or 0))
    from . import commands
    style.save(style.parse([f"{key}={value}" for key, value in given.items()]),
               lambda route, **kwargs: commands._api(route, "preferences", **kwargs))          # noqa: SLF001
    return {"chosen": given}


# --- the other answers, where the assistant draws the card ---------------------------------------------------------------

def on() -> bool:
    return os.environ.get(ENV) == "1"


def instead(status: Status) -> Status:
    """A set-up that still needs a log-in or still runs, answered to an assistant that draws the card: the card says it."""
    if not on() or status.name not in PENDING_STATUSES:
        return status
    return Status(status.name, status.summary, NEXT, TELL)
