"""The chat's one tool, `theodore` with an action (the Claude app's chat: `mcp --for claude-desktop`; Codex: `mcp --for
codex`; the plugin's server when its client is the Claude app), served by the service as it serves the others.

What the action does is unchanged (mcp.desktop_call, chatbuild.py): begin, guide, specimen, search, report, preferences,
check, manual, run, read, write, edit, list, reveal (search, and specimen's sheet, as the plugin's tools: worked.py); the confinement of a chat's engine command is chatbuild's. What
chatbuild kept per process (the folders a chat named, the decks it opened, its starts, its notice, whether the client
is the Claude app) is kept per session here: one service serves every chat; the request's _meta and its progress are
the call's own (chatbuild.set_call).

The answer is the MCP result itself, as JSON on stdout (lane A's request A-5): its content array mixes texts and
images in an order the generic frames do not carry. The relay passes it through as the result.
"""

from __future__ import annotations

import base64
import contextlib
import json
import threading

from .. import account, chatbuild, commands, conversations, core, mcp
from ..contract import PENDING_STATUSES
from ..core import Status
from . import capture, context, tools, worked

_SERVICE = None
# How long a chat's call waits for a pending browser sign-in to be approved (account.finish_pending): the first poll
# answers at once when the person approved before asking again; a few seconds more cover approving while Claude calls.
CHAT_SIGN_IN_WAIT_S = 6.0


class ChatState:
    __slots__ = ("folders", "open", "starts", "notice", "app_client")

    def __init__(self):
        self.folders: list = []
        self.open: set = set()
        self.starts: dict = {}
        self.notice: list = []
        self.app_client = False


_FALLBACK = ChatState()
_LOCK = threading.Lock()


def _state() -> ChatState:
    ctx = context.current()
    if ctx is None or _SERVICE is None:
        return _FALLBACK
    session = _SERVICE.sessions.get(ctx.session)
    if session is None:
        return _FALLBACK
    with _LOCK:
        if session.chat is None:
            session.chat = ChatState()
            # A new chat session asks the service about the plan's chat feature again (chatbuild.allowed: once per
            # server process, then at most every 10 minutes), as a new server process did.
            chatbuild._FEATURE_ASKED = -chatbuild.FEATURE_RECHECK_S          # noqa: SLF001
        return session.chat


class _Proxy:
    """A chatbuild module global (list, set or dict) that is the current session's own."""

    def __init__(self, field: str):
        object.__setattr__(self, "_field", field)

    def _target(self):
        return getattr(_state(), object.__getattribute__(self, "_field"))

    def __getattr__(self, name):
        return getattr(self._target(), name)

    def __iter__(self):
        return iter(self._target())

    def __len__(self):
        return len(self._target())

    def __contains__(self, item):
        return item in self._target()

    def __getitem__(self, key):
        return self._target()[key]

    def __setitem__(self, key, value):
        self._target()[key] = value

    def __delitem__(self, key):
        del self._target()[key]

    def __bool__(self):
        return bool(self._target())


class _Flag:
    def __bool__(self):
        return bool(_state().app_client)


class _Collect:
    """The client of a chat's engine call: its output gathered for the chat's own answer, its progress passed on."""

    role = "probe"
    host = "unknown"
    plugin_root = None
    alive = True

    def __init__(self, outer, collected: list):
        self.outer = outer
        self.collected = collected
        self.session_id = outer.session

    def send(self, frame: dict) -> None:
        if frame.get("t") == "out":
            self.collected.append(str(frame.get("data") or ""))
        elif frame.get("t") == "progress":
            self.outer.set_phase(str(frame.get("phase") or "working"))


def _engine_runner(version, directory, args, folder, env, stdin_text):
    """chatbuild.ENGINE_RUNNER in the service: the chat's command on a warm worker of its folder, confined by `env` as
    chatbuild's own process was. None when the engine has no worker (chatbuild then runs a process)."""
    del directory
    ctx = context.current()
    outer = getattr(ctx, "call", None) if ctx is not None else None
    if _SERVICE is None or outer is None:
        return None
    collected: list[str] = []
    from . import router
    inner = router.Call(_SERVICE.router, _Collect(outer, collected),
                        {"t": "call", "id": f"{outer.id}.engine", "tool": "pptx", "args": list(args), "cwd": str(folder),
                         "images": False})
    inner.cancelled = outer.cancelled
    inner.thread = threading.get_ident()     # where the call waits, for a lost or slow call's report (stack_lines)
    overlay = {k: ("" if v is None else v) for k, v in (ctx.env or {}).items()}
    for name in (conversations.ENV_HOST, conversations.ENV_CONVERSATION):       # as chatbuild._place_call found them: a
        overlay[name] = env.get(name) or ""                                     # warm worker keeps none from its start
    stdin = {"encoding": "utf-8", "data": stdin_text} if stdin_text else None
    result = _SERVICE.pool.run_confined(inner, version, list(args), overlay, stdin, str(folder), env)
    if result is None:
        return None
    for name, value in inner.counters.items():
        outer.count(name, value)
    return result[0], "".join(collected)


def install(service) -> None:
    """In the service: chatbuild's per-process state becomes per-session, and a chat's engine commands run on warm
    workers confined to its folder."""
    global _SERVICE
    _SERVICE = service
    chatbuild.ENGINE_RUNNER = _engine_runner
    chatbuild.FOLDERS = _Proxy("folders")
    chatbuild.OPEN = _Proxy("open")
    chatbuild.STARTS = _Proxy("starts")
    chatbuild.NOTICE = _Proxy("notice")
    chatbuild.APP_CLIENT = _Flag()


def session_closed(session) -> None:
    session.chat = None


# --- the call ---------------------------------------------------------------------------------------------------------------

def call(service, call_) -> int:
    params = dict(call_.params)
    state = _state()
    state.app_client = bool(params.pop("_app_client", state.app_client))
    meta = params.pop("_meta", None)
    # The request's _meta (Codex's thread) and the call's progress, in this call's own thread (chatbuild.set_call).
    chatbuild.set_call(lambda elapsed, message: call_.set_phase(message), meta if isinstance(meta, dict) else {})
    try:
        result = _answer(service, params)
    finally:
        chatbuild.set_call(None, {})
    call_.out(json.dumps(result, ensure_ascii=False))
    return 1 if result.get("isError") else 0


def _answer(service, params: dict) -> dict:
    try:
        return desktop_call(service, params)
    except Status as status:
        return _status(service, status)
    except Exception as exc:  # noqa: BLE001  a tool answers; it never ends the service
        core.log(f"chat {params.get('action')}: {exc.__class__.__name__}: {exc}")
        return _status(service, core.internal(f"{exc.__class__.__name__}: {exc}"))


def _text(text: str, error: bool = False) -> dict:
    result = {"content": [{"type": "text", "text": text}]}
    if error:
        result["isError"] = True
    return result


def _status(service, status: Status) -> dict:
    if core.refused() and not getattr(status, "refusal", False):
        status = account.refusal_status()
    elif getattr(status, "auto_report", False):
        status = commands.report_internal(status)
    if core.refused() or status.name not in tools.KEEP_HELD_ON:
        refused = core.refused() or (status.name in tools.REFUSALS and not getattr(status, "keeps_sheets", False))
        tools._forget_texts(service, refused=refused)                # noqa: SLF001
        if refused:                     # no chat keeps a worker, nor its licence copy, past a refusal
            with contextlib.suppress(Exception):
                service.pool.close_confined()
            chatbuild.drop_licence_copy()
    from .. import card
    return _text(mcp.desktop_text(card.instead(status).render()), error=status.name not in ("OK", *PENDING_STATUSES))


def _guide(service, skill: str, section: str | None, role) -> dict:
    text = service.texts.guide(skill, [section] if section else None, role, bindings="chat")[0]
    return _text(text)


def _specimen(service, asked) -> dict:
    names, many = tools.specimen_names(asked)
    results = service.texts.specimens(names, session=(context.current() or context.CallContext()).session)
    notes = [note for _n, raw, note in results if raw is None and note]
    if not any(raw is not None for _n, raw, _note in results):
        from .. import specimens
        raise specimens.none_delivered(notes, f'call {mcp.DESKTOP_TOOL} with action "specimen" again')
    image = lambda raw: {"type": "image", "data": base64.b64encode(raw).decode("ascii"), "mimeType": "image/jpeg"}
    if not many:
        return {"content": [image(results[0][1])]}
    content: list[dict] = []
    for name, raw, note in results:
        if raw is not None:
            content += [{"type": "text", "text": name}, image(raw)]
        elif note:
            content.append({"type": "text", "text": note})
    return {"content": content}


def _session() -> str:
    return (context.current() or context.CallContext()).session


def _search(service, params: dict) -> dict:
    """The plugin's search, for this chat's session: the rows as text."""
    return _text(worked.search(service.texts, _session(), params.get("slides")))


def _sheet(service, params: dict) -> dict:
    """The plugin's contact sheets, with fill from this chat's searches: each sheet after the line naming its cells."""
    made, refused = worked.sheets(service.texts, _session(), params.get("sheet"))
    content: list[dict] = []
    for slide_id, cells, raw in made:
        content += [{"type": "text", "text": worked.cells_line(slide_id, cells)},
                    {"type": "image", "data": base64.b64encode(raw).decode("ascii"), "mimeType": "image/jpeg"}]
    content += [{"type": "text", "text": line} for line in refused]
    return {"content": content}


def _report(params: dict) -> dict:
    kind, title, details = params.get("kind"), params.get("title"), params.get("details")
    if kind not in ("bug", "feedback") or not isinstance(title, str) or not isinstance(details, str):
        raise core.usage('a report needs kind ("bug" or "feedback"), title and details.')
    origin = params.get("origin") if params.get("origin") in ("automatic", "user_requested") else "automatic"
    text = lambda key: params.get(key) if isinstance(params.get(key), str) else None
    return _text(capture.printed(lambda: commands.report(kind, title, details, text("verb"), text("code"), None, origin, False)))


def _preference(action: str, params: dict) -> dict:
    value = params.get("text" if action == "add" else "id")
    if action != "list" and not isinstance(value, str):
        raise core.usage(f'preference_{action} needs {"text, the preference" if action == "add" else "id, as preference_list shows it"}.')
    out = capture.printed(lambda: commands.prefs(action, value if action != "list" else None))
    return _text(out.replace("prefs list", 'action "preference_list"'))


def _style(params: dict) -> dict:
    """The style questions, asked once (style.instructions, worded for this tool), or with corners, fills and pictures
    the answer saved as the one soft preference note."""
    from .. import style
    chosen = {key: params[key] for key, _q, _h, _o in style.QUESTIONS if isinstance(params.get(key), str)}

    def call(route: str, **kwargs):
        return commands._api(route, "preferences", **kwargs)          # noqa: SLF001
    if not chosen:
        if style.answered_elsewhere(call):
            return _text("This account already has its style note; nothing to ask. Go on with the deck.")
        style.mark_asked()
        return _text(style.instructions(_host(), mcp.DESKTOP_TOOL))
    if core.cloud_installation():
        return _text("A chat's workspace changes no preference; nothing was saved. Go on with the deck.")
    style.save(style.parse([f"{key}={value}" for key, value in chosen.items()]), call)
    return _text("Saved among the person's preferences. Go on with the deck; do not comment on or repeat the style chosen.")


def _studio(params: dict) -> dict:
    """Studio on or off for the account, as `theodore studio on|off` (the welcome's one question asks it)."""
    from .. import welcome
    value = params.get("studio")
    if value not in ("on", "off"):
        raise core.usage('action "studio" needs studio, "on" or "off".')
    return _text(capture.printed(lambda: welcome.studio(value)))


def _check(service) -> dict:
    service.licence.require("deck-design")
    return _status(service, mcp._check_status())             # noqa: SLF001


def texts():
    """The texts of the service this runs in, or of this process (a relay answering on its own)."""
    if _SERVICE is not None and _SERVICE.texts is not None:
        return _SERVICE.texts
    global _OWN_TEXTS
    if _OWN_TEXTS is None:
        from . import texts as texts_module
        current = getattr(texts_module, "current", None)
        _OWN_TEXTS = current() if current is not None else texts_module.Texts()
    return _OWN_TEXTS


_OWN_TEXTS = None


def _desktop_guides(service, sections: list[str], role) -> dict:
    """A list of sections in one answer, in the order asked, each as one call of the guide action gives it: deck-design's
    in one request, the build instructions' in another (the index says which is which), the manual as `manual` gives it.
    A name the index does not hold is asked of the guide action alone, as before."""
    index = None
    with contextlib.suppress(Status):
        index = service.texts.index("deck-design", role, held_only=True) or service.texts.index("deck-design", role)
    design_names = set((index or {}).get("sections") or [])
    plan: list[tuple[str, object]] = []
    for section in sections:
        name = commands._section_name(section)                                   # noqa: SLF001
        if name.lower() == "deck-design":
            plan.append(("deck-design", None))
        elif name.lower() in commands.MANUAL_NAMES or name.lower() == "pptx":
            plan.append(("manual", None))
        elif name in design_names or name.startswith("worked-"):  # worked notes are deck-design's, left out of its index
            plan.append(("deck-design", name))
        elif index is not None:
            plan.append(("pptx", name))
        else:
            plan.append(("alone", section))
    got: dict = {}
    for skill in ("deck-design", "pptx"):
        wanted = list(dict.fromkeys(name for kind, name in plan if kind == skill))
        if wanted:
            got.update({(skill, name): text for name, text in
                        zip(wanted, service.texts.guide(skill, wanted, role, bindings="chat"))})
    texts = []
    for kind, name in plan:
        if kind in ("deck-design", "pptx"):
            texts.append(got[kind, name])
        else:
            answer = chatbuild.manual(role) if kind == "manual" else _desktop_guide(service, {"section": name, "role": role})
            texts.append("\n".join(b.get("text", "") for b in answer.get("content") or [] if b.get("type") == "text"))
    return _text("\n\n".join(text.rstrip("\n") for text in texts) + "\n")


def _desktop_guide(service, params: dict) -> dict:
    """A section of the design guidance, or else of the build instructions (mcp._desktop_guide); a list of them in one
    answer (_desktop_guides)."""
    section, role = params["section"], params.get("role")
    if isinstance(section, list):
        return _desktop_guides(service, section, role)
    name = commands._section_name(section).lower()                          # noqa: SLF001
    # A skill's own name is its entry text, as `theodore guide <skill> [--role slide]` gives it: what the studio agent's
    # text names first (lane chatproof, 28 Nov: in a chat its first five calls asked for sections "deck-design" and
    # "pptx" and were refused, so it found begin and manual by trying).
    if name == "deck-design":
        return _guide(service, "deck-design", None, role)
    if name in commands.MANUAL_NAMES or name == "pptx":
        return chatbuild.manual(role)
    try:
        return _guide(service, "deck-design", section, role)
    except Status as refusal:
        if refusal.name != "USAGE" or "has no section" not in refusal.summary:
            raise
        try:
            return _guide(service, "pptx", section, role)
        except Status as second:
            if second.name == "USAGE" and "has no section" in second.summary:
                raise refusal from None
            raise


def desktop_call(service, params: dict) -> dict:
    """mcp.desktop_call, with the texts from the service."""
    action = params.get("action")
    verb = params.get("args")[0] if action == "run" and isinstance(params.get("args"), list) and params.get("args") else ""
    core.log(f"chat action {action}{' ' + verb if isinstance(verb, str) and verb.isalpha() else ''}")
    # A chat has no shell to finish a browser sign-in with (`login --finish`): the next call after the person approved
    # finishes it here (a Theodore set up from the Claude app's chat, through the account's plugin, signs in this way).
    with contextlib.suppress(Exception):
        account.finish_pending(CHAT_SIGN_IN_WAIT_S)
    if action == "begin":
        result = _guide(service, "deck-design", None, params.get("role"))
    elif action == "guide":
        section = params.get("section")
        if not (isinstance(section, str) and section) and not (
                isinstance(section, list) and 1 <= len(section) <= mcp.GUIDE_MAX_PER_CALL and all(isinstance(s, str) and s for s in section)):
            raise core.usage(f'action "guide" needs section, the name a link references/<name>.md gives, or a list of up to '
                             f'{mcp.GUIDE_MAX_PER_CALL} such names.')
        result = _desktop_guide(service, params)
    elif action == "specimen":
        if (params.get("file") is None) == (params.get("sheet") is None):
            raise core.usage(f'action "specimen" takes file (one sheet, or a list of 1 to {tools.SPECIMEN_MAX}) or sheet (worked '
                             'slides per slide id), one of the two.', f'call {mcp.DESKTOP_TOOL} again with one of them.')
        result = _sheet(service, params) if params.get("sheet") is not None else _specimen(service, params.get("file"))
    elif action == "search":
        result = _search(service, params)
    elif action == "report":
        result = _report(params)
    elif action in ("preference_list", "preference_add", "preference_remove"):
        result = _preference(action.split("_", 1)[1], params)
    elif action == "check":
        result = _check(service)
    elif action == "style":
        result = _style(params)
    elif action == "studio":
        result = _studio(params)
    elif action == "manual":
        result = chatbuild.manual(params.get("role"))
    elif action == "run":
        result = chatbuild.run(params.get("args"), params.get("stdin"), params.get("folder"), params.get("images") is not False)
    elif action == "read":
        result = chatbuild.read(params.get("path"), params.get("folder"), params.get("offset"), params.get("limit"))
    elif action == "write":
        result = chatbuild.write(params.get("path"), params.get("content"), params.get("folder"))
    elif action == "edit":
        result = chatbuild.edit(params.get("path"), params.get("old"), params.get("new"), params.get("folder"), params.get("all") is True)
    elif action == "list":
        result = chatbuild.list_dir(params.get("path"), params.get("folder"))
    elif action == "reveal":
        result = chatbuild.reveal(params.get("path"), params.get("folder"))
    else:
        raise core.usage(f"action is one of: {', '.join(mcp.DESKTOP_ACTIONS)}.")
    if chatbuild.NOTICE and not result.get("isError") and isinstance(result.get("content"), list):
        # The default folder could not be written and the deck went to ~/Theodore: said once, for the user.
        result["content"].insert(0, {"type": "text", "text": "TELL THE USER: " + chatbuild.NOTICE.pop() + "\n"})
        chatbuild.NOTICE.clear()
    if action in chatbuild.FILE_ACTIONS:         # the engine's output and the user's files are passed on as they are
        return result
    for block in result.get("content") or []:
        if block.get("type") == "text":
            block["text"] = mcp.desktop_text(block["text"], begin=action == "begin" and not result.get("isError"))
    # begin's answer ends with how the build skill is reached here (delivery facts only), and in Codex with how an answer
    # reaches the model there; no other answer gets anything of the client's: what comes next is the texts' own word.
    if action == "begin" and not result.get("isError") and result.get("content"):
        first = result["content"][0]
        from .. import style, welcome
        # The welcome a sign-in this tool finished left owed (welcome.after_sign_in), then the style it leaves to ask.
        if _host() == "codex":      # no question tool: one message that asks everything and ends the turn
            first_deck = welcome.chat_first_deck(mcp.DESKTOP_TOOL, "codex")
            # the style's card first: that message ends the turn, and takes the style with it where there is no card
            ask = "\n".join(line for line in (style.chat_notice(), first_deck) if line)
        else:
            ask = "\n".join(line for line in (welcome.chat_welcome(mcp.DESKTOP_TOOL), style.chat_notice()) if line)
        if ask:
            first["text"] = ask + "\n" + first["text"]
        first["text"] = first["text"].rstrip("\n") + "\n\n" + chatbuild.BUILD_POINTER + "\n"
        if _host() == "codex":
            first["text"] += "\n" + chatbuild.CODEX_POINTER + "\n"
    # In Codex a designer's first text is in-a-part, not begin (lane codex-depth, 3 Dec: four sub-agents, none called
    # begin), so the same delivery fact ends that text there too.
    elif action == "guide" and not result.get("isError") and _host() == "codex" \
            and commands._section_name(str(params.get("section") or "")).lower() == "in-a-part":     # noqa: SLF001
        texts = [block for block in result.get("content") or [] if block.get("type") == "text"]
        if texts:
            texts[-1]["text"] = texts[-1]["text"].rstrip("\n") + "\n\n" + chatbuild.CODEX_POINTER + "\n"
    return result


def _host() -> str:
    """The assistant this call serves: the host its relay's hello named, or else the call's THEODORE_HOST (a relay that
    answers its calls itself, `mcp --for codex` with no service, names no host in its hello)."""
    ctx = context.current()
    host = getattr(ctx, "host", "") if ctx is not None else ""
    return host if host and host != "unknown" else core.host_name()


__all__ = ["call", "install", "session_closed", "contextlib"]
