"""The first words after set-up, and the Studio setting (lanes ONBOARD and L3).

`welcome` is the installers' last status: a short welcome the assistant gives in the same conversation, after one
question it asks with its own question tool, unless it already asked it while the installer ran: Studio is on by
default, keep it on? (Carl, 6 Dec 2026; a plan without Studio gets a sentence instead). The welcome says the asset
packs' state (ready, or finishing by themselves with about how much is left), so nobody has to ask (the set-up of
24 November 2026: three questions in thirteen minutes), and never names the person's style: a computer's first welcome
leaves the style to be asked once at the first deck (style.mark_pending). An installer run by a person, not by an assistant, ends with plain words for that
person and leaves the welcome owed: the first `status` or `doctor` that says OK, or the first instructions an assistant
loads (`guide`, a skill), gives it once (`owed`, `owed_notice`). `studio [on|off]` reads or changes the account's
Studio setting, the same one the portal's Settings switch changes (GET/PUT /v1/studio, this installation's own account
only).

What a user is told says what Studio means for them, never how it works.
"""

from __future__ import annotations

import json
import os

from . import api, core
from .core import Status, quoted_launcher

FILE = "welcome.json"
STUDIO_ON_MEANS = "each slide gets a deeper design pass, which uses more of your AI plan"
STUDIO_OFF_MEANS = "slides get a simpler design pass that uses less of your AI plan"


# --- Studio ------------------------------------------------------------------------------------------------------------

def _answer(raw: bytes) -> dict:
    value = json.loads(raw.decode("utf-8") or "{}")
    return value if isinstance(value, dict) else {}


def studio(action: str | None) -> int:
    from .commands import _api          # imported here: commands is large and imports most modules
    if action not in (None, "on", "off"):
        raise core.usage(f"studio takes on, off or nothing ('{action}' given).")
    _status, _headers, raw = _api("studio_get", "Studio")
    state = _answer(raw)
    if not state.get("included"):
        return core.emit(Status("OK", "the account's plan does not include Studio; it is off and cannot be turned on here.",
                                "nothing to do.", "Studio is not part of your Theodore plan, so it is off."))
    if action is None:
        on = bool(state.get("studio_enabled"))
        return core.emit(Status("OK", f"Studio is {'on' if on else 'off'} for this account.",
                                f"nothing to do; {quoted_launcher()} studio {'off' if on else 'on'} changes it only if the user asks.",
                                f"Studio is on: {STUDIO_ON_MEANS}." if on else f"Studio is off: {STUDIO_OFF_MEANS}."))
    want = action == "on"
    if bool(state.get("studio_enabled")) != want and core.cloud_installation():
        # A chat's workspace reads Studio's setting and changes it not (the service refuses it: 403 forbidden, which
        # would delete its licence).
        return core.emit(Status("OK", f"Studio is {'off' if want else 'on'} for this account; it is not switched from a chat's "
                                      "workspace, so nothing changed.",
                                f"tell the user they can switch Studio {action} in their Theodore settings at {core.site_name('/app/settings')}, "
                                "or ask for it in Theodore on their computer.",
                                f"Studio can't be switched from this chat. You can switch it {action} in your Theodore settings at "
                                f"{core.site_name('/app/settings')}."))
    if bool(state.get("studio_enabled")) != want:
        _status, _headers, raw = _api("studio_set", "Studio", body={"studio_enabled": want})
        state = _answer(raw)
    if want:
        return core.emit(Status("OK", "Studio is on for this account, from its next deck.", "nothing to do.",
                                f"Studio is on again for your account: from your next deck, {STUDIO_ON_MEANS}."))
    return core.emit(Status("OK", "Studio is off for this account, from its next deck.", "nothing to do.",
                            f"Studio is off for your account: from your next deck, {STUDIO_OFF_MEANS}. "
                            "Say if you want it on again."))


# How long the welcome waits for the account's Studio setting. The set-up of 24 November 2026 ran on a laptop where a
# Studio command took about 19 s in all (the launcher and the client's start; the read itself is short): 8 s for the
# read alone, once, at the end of an installer that has run for minutes.
STUDIO_READ_S = 8.0


def studio_state(timeout: float = STUDIO_READ_S) -> str | None:
    """The account's Studio setting as the welcome says it: "on", "off", "not_included" (the plan has no Studio), or
    None when it could not be read (not signed in, offline, slow, refused, or a guidance that does not honour it). Never
    raises: the welcome never waits longer or fails for it."""
    try:
        from . import credentials
        cred = credentials.load()
        if not cred:
            return None
        _status, _headers, raw = api.call("studio_get", bearer=cred["installation_secret"], timeout=timeout,
                                          exact_timeout=True, learn_refusals=False)
        state = _answer(raw)
    except Exception as exc:  # noqa: BLE001  a sentence of the welcome, not the welcome
        core.log(f"welcome: Studio not read ({exc.__class__.__name__})")
        return None
    if not state.get("included"):
        return "not_included"
    if not state.get("available"):
        return None
    return "on" if state.get("studio_enabled") else "off"


def studio_sentence(state: str | None) -> str | None:
    if state == "on":
        return f"Studio is on: {STUDIO_ON_MEANS}."
    if state == "off":
        return f"Studio is off: {STUDIO_OFF_MEANS}."
    if state == "not_included":
        return "Studio, a deeper design pass for each slide, is not part of your Theodore plan."
    return None


def studio_question(state: str) -> str:
    """The one Studio question of the set-up, as the assistant asks it (header "Studio"; two options; no preference
    needed: Studio has a default)."""
    if state == "on":
        return (f'header "Studio", question "Studio is on by default. Keep it on?", options "Keep it on" ({STUDIO_ON_MEANS}) '
                f'and "Turn it off" ({STUDIO_OFF_MEANS})')
    return (f'header "Studio", question "Studio is off for your account. Turn it on?", options "Turn it on" '
            f'({STUDIO_ON_MEANS}) and "Keep it off" ({STUDIO_OFF_MEANS})')


PACKS = "Its icon, flag, map and background libraries"


def packs_sentence() -> str | None:
    """The asset packs' state in one sentence: ready, finishing by themselves (about how much is left), or not all
    there yet. None when the channel publishes no pack."""
    from . import install
    from .contract import PACK_ORDER
    from .core import Job
    try:
        published = install.published_packs()
        if published == []:
            return None
        names = [p for p in PACK_ORDER if published is None or p in published]
        state = install.packs_state()
        waiting = [p for p in names if (state.get(p) or {}).get("status") != "ready"]
        if not waiting:
            return f"{PACKS} are ready."
        if Job("packs").alive():
            left = _megabytes_left(waiting, state)
            return (f"{PACKS} are finishing their download by themselves" + (f" (about {left} MB left)" if left else "")
                    + "; a deck can start meanwhile.")
        return f"{PACKS} are not all downloaded yet; the next deck fetches the rest by itself."
    except Exception as exc:  # noqa: BLE001  a sentence of the welcome, not the welcome
        core.log(f"welcome: packs not read ({exc.__class__.__name__})")
        return None


def _megabytes_left(waiting: list[str], state: dict) -> int | None:
    from . import install
    sizes = install.published_pack_sizes()
    total = 0.0
    for pack in waiting:
        size = sizes.get(pack)
        if not size:
            return None
        done = max(0, min(100, int((state.get(pack) or {}).get("percent") or 0)))
        total += size * (100 - done) / 100
    return max(1, round(total / 1_000_000))


# --- the welcome -------------------------------------------------------------------------------------------------------

def _remembered() -> dict:
    value = core.read_json(core.home().state / FILE)
    return value if isinstance(value, dict) else {}


def _remember(fields: dict) -> None:
    try:
        core.home().ensure()
        core.write_json(core.home().state / FILE, {**_remembered(), **fields, "at": int(core.now())}, 0o600)
    except Exception as exc:  # noqa: BLE001  a note only
        core.log(f"welcome: not noted ({exc.__class__.__name__})")


def _host() -> str | None:
    """The assistant running this command: "codex" or "claude-code" by the variables each sets for its commands."""
    if os.environ.get("CODEX_THREAD_ID"):
        return "codex"
    if os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CLAUDECODE") or os.environ.get("CLAUDE_CODE_ENTRYPOINT"):
        return "claude-code"
    named = os.environ.get("THEODORE_HOST")         # a call through the plugin's tools: the host its relay named
    return named if named in ("claude-code", "codex") else None


def _new_session_needed(host: str | None, first_deck: bool = True) -> bool:
    """Codex loads plugins, tools and rules only when a session starts: its first deck goes to a new session (doctor,
    which also runs in conversations that have Theodore, says so too). Claude Code: _reload_needed."""
    return host == "codex"


def _reload_needed(host: str | None) -> bool:
    """Claude Code loads a plugin's skills, agents and hooks, its skills' allowed-tools, and the instructions line, when
    a conversation starts, so the conversation that installed Theodore has none of them. There the first deck ran
    through Theodore's launcher with general-purpose agents instead of Studio's designers, and in default mode every
    command asked (212 allow-once prompts for two slides; lane L3, 25 November 2026), so until 0.5.17 the welcome sent
    the first deck to a new session, and a person who asked for it in the same session was refused (mac-rehearse, 4 Dec
    2026). Claude Code's /reload-plugins, a command the person types, loads a plugin added during a conversation into it
    (code.claude.com/docs/en/plugins/install: "plugins it installs load the next time you start Claude Code, or when you
    run /reload-plugins in a session that's already open"; the Claude app's Code tab included, without plugin MCP
    servers, which Theodore's skills do without). Measured on Claude Code 2.1.292 (4 Dec): a plugin installed by the
    command line during a conversation was not there until /reload-plugins, then its skill and its agent ran in that
    conversation. The welcome names it, so the first deck is made where the person already is."""
    return host == "claude-code"


def _downloading() -> bool:
    """A download of the runtime, the engine or Git still going on (the packs have their own sentence)."""
    from .core import Job
    return any(Job(name).alive() for name in ("setup", "git"))


CLOSING = ("This welcome is your whole closing message: say nothing about permissions, settings or uninstalling unless "
           "the user asks.")
WELCOME = ("Welcome to Theodore: it is set up and signed in on this computer, and from now on I build your presentations "
           "with it, as PowerPoint files.")
TO_START = "To start, share a document or your notes, say who the deck is for, and attach your template if you have one."
RELOAD = "To use it in this session, type /reload-plugins first: it loads Theodore here."


def _in_code_tab() -> bool:
    """Claude Code run by the Claude app's Code tab (its entrypoint), not a terminal or an editor."""
    return os.environ.get("CLAUDE_CODE_ENTRYPOINT") == "claude-desktop"


def new_session_line() -> str:
    """Where the first deck is asked for. In the Claude app, "a new session" reads as any new conversation, and its chats
    have none of what the set-up gave the Code tab (lane chat-reach, 3 Dec 2026): the Code tab is named."""
    if _in_code_tab():
        return "Start a new session in the Code tab, then ask for your first deck."
    return "Start a new session, then ask for your first deck."


def _welcome_status(name: str, summary: str, engine_downloading: bool, download_done: bool = False) -> Status:
    """The welcome as a status. `download_done`: given by the first `status` that says OK after the installer left it
    owed, so no line says a download is still going on. Where the Claude app is on this computer, its last sentence says
    what its chats and Projects need (desktop.chats_sentence)."""
    from . import desktop
    host = _host()
    # Without its plugin (a company turned plugins off), what the person agreed to add loads when a session starts.
    from . import host_commands, without_plugin
    record = host_commands._host_record()
    refused = host in (record.get(without_plugin.REFUSED_KEY) or [])
    apart = refused or bool(without_plugin.added(record, host or ""))
    new_session = apart or _new_session_needed(host)
    reload_ = not apart and _reload_needed(host)
    studio_ = studio_state()
    launcher = quoted_launcher()
    card = desktop.LISTING_LINK is not None and _in_code_tab() and not desktop.account_plugin_present()
    # Inside an assistant's conversation nothing is opened: the Code tab is the Claude app itself, and opening its add
    # window took a person mid-job out of their session into Chat > Plugins (rig 3, 0.5.34 staging, 8 Dec 2026). The
    # welcome gives the link as a line; only a person who ran the installer in a terminal gets the window (below).
    chats = desktop.chats_sentence(opened=False, card=card)

    # Studio on or off is the person's own answer to one question (STUDIO_QUESTION), not a sentence of the welcome.
    said_studio = studio_sentence(studio_) if studio_ not in ("on", "off") else None
    lines = [WELCOME] + [line for line in (said_studio, packs_sentence()) if line] + [TO_START]
    last = []
    if not download_done and (engine_downloading or _downloading()):
        last.append("A last download finishes by itself in the next few minutes.")
    if new_session:
        last.append(new_session_line())
    if reload_:
        last.append(RELOAD)
    if last:
        lines.append(" ".join(last))
    if chats:
        lines.append(chats)

    first_set_up = not _remembered().get("given")
    give = ("give the user this welcome now, in this conversation, in at most five short lines, as written or in your "
            "own words without adding to it")
    if desktop.add_window_link() in (chats or ""):
        give += "; give the link in it exactly as written"
    if card:
        give += ("; then, if SearchPlugins and SuggestPluginInstall are among your tools, call SearchPlugins with the "
                 "keyword Theodore and show Theodore's card with SuggestPluginInstall")
    give += "; ask nothing else"
    if studio_ in ("on", "off"):
        give = (f"unless you already asked it in this conversation, first ask the user one question with your question tool "
                f"where you have one (else one short message): {studio_question(studio_)}; if they choose "
                f"{'to turn it off' if studio_ == 'on' else 'to turn it on'}, run {launcher} studio "
                f"{'off' if studio_ == 'on' else 'on'}. Then " + give)
    if refused:
        give = f"first {without_plugin.question([host])}. Then " + give
    studio_next = ""
    after = (". Apart from that, run no Theodore command in this session: Codex loads Theodore's tool and permissions "
             "only when a session starts, so here each Theodore command would ask for approval; if they ask for a deck "
             "here, ask them to start a new session first") if host == "codex" else (
        ". If they ask for a deck in this conversation before Theodore's skills are listed in it, ask them to type "
        "/reload-plugins first, then make the deck here with Theodore's skills: Claude Code loads a plugin added during a "
        "conversation when the person types that command (where their Claude Code does not know it, a new session does "
        "the same)") if reload_ else ""
    if first_set_up:
        from . import style
        style.mark_pending()        # a computer's first welcome: the style is asked once, at its first deck
    _remember({"owed": False, "given": True})
    return Status(name, summary, give + studio_next + after + ". " + CLOSING, " ".join(lines))


def _for_a_person(engine_downloading: bool) -> int:
    """The installer's ending when a person ran it in a terminal, not an assistant: plain words, no status block. The
    welcome stays owed, so the assistant the person goes back to gives it (status, doctor, or its first instructions)."""
    first = ("Theodore is installed on this computer and finishes a download by itself in the next few minutes."
             if engine_downloading or _downloading() else "Theodore is set up and signed in on this computer.")
    from . import desktop
    said = [first] + [line for line in (studio_sentence(studio_state()), packs_sentence()) if line]
    said.append("Go back to your assistant (Claude or Codex) and ask for your presentation there.")
    opened = desktop.open_add_window(None, False)
    chats = desktop.chats_sentence(opened=opened)
    if chats:
        said.append(chats)
    _remember({"owed": True})
    print("\n".join(said), flush=True)
    return 0


def welcome(engine_downloading: bool = False) -> int:
    """Give the installers' welcome while detached downloads continue. A person running it gets plain words."""
    host = _host()
    if host is None:
        return _for_a_person(engine_downloading)
    return core.emit(_welcome_status("OK", "Theodore is set up and signed in" + (
        "; the rest of its runtime and its engine finish downloading by themselves in the background."
        if engine_downloading else "."), engine_downloading))


def _owe() -> Status:
    """The welcome left owed while the runtime or engine downloads: the first `status` that says OK gives it.
    `login --finish` ends with it after a sign-in that worked."""
    _remember({"owed": True})
    return Status("SETUP_IN_PROGRESS",
                  "Theodore is installed and signed in; the rest of its runtime and its engine are still "
                  "downloading in the background, which goes on by itself.",
                  f"run {quoted_launcher()} status --wait 100 (it returns as soon as the download is done), again "
                  "while it says SETUP_IN_PROGRESS; when it says OK, its answer holds a short welcome for the "
                  "user. Meanwhile, tell the user only the line below.",
                  "Theodore is installed and is finishing a download in the background; this takes a few minutes.")


def after_sign_in(signed: Status, chat: bool = False) -> Status:
    """`login --finish`'s answer. A set-up whose one-time code was old or missing ends with a sign-in link instead of
    the welcome: on a computer that never had it, the sign-in that link completes gives it, by the installer's rules.
    A computer that had its welcome gets `signed` unchanged. No engine and no set-up job (it ended before this sign-in):
    the job is started here, as the installer does after activation, and never waited for."""
    if _remembered().get("given"):
        return signed
    from . import account
    engine_downloading = account.set_up_after_sign_in("welcome")
    if chat:
        # A chat tool finished this sign-in inside another action (account.finish_pending) and answers with that
        # action: a welcome made here was dropped, and with it the first-welcome marks. Codex, 7 Dec 2026 (staging
        # 0.5.30, plugin added alone): the first begin answered sign-in required, the next one built the deck, and the
        # person was never welcomed nor asked Studio or the style. Owed, the chat's next begin gives it (chat_welcome).
        _remember({"owed": True})
        return signed
    if engine_downloading and _host() != "codex":
        return _owe()
    return _welcome_status("OK", signed.summary, engine_downloading)


def owed(summary: str) -> Status | None:
    """The welcome, once, for the first `status` that says OK after the installer left it owed; else None."""
    if not _remembered().get("owed"):
        return None
    return _welcome_status("OK", summary + " Set-up is finished.", engine_downloading=False, download_done=True)


def chat_welcome(tool: str) -> str | None:
    """The welcome owed to a chat's one tool (a sign-in that tool finished, or an installer run by a person), as one
    notice at the head of its next begin, once, also while a download goes on (a chat has no `status --wait` to give it
    later). Its Studio question is answered with the tool's own action, as a chat has no shell; a first welcome leaves
    the style asked once, as the installer's does, and the same begin then asks it (style.chat_notice). Never raises."""
    try:
        if not _remembered().get("owed"):
            return None
        state = studio_state()
        said = " ".join(line for line in (WELCOME, None if state in ("on", "off") else studio_sentence(state),
                                          packs_sentence()) if line)
        from . import chatbuild
        if chatbuild.APP_CLIENT:        # the Claude app's chats: the sentence the person can say, once, with the welcome
            said += " " + chatbuild.USE_THEODORE_TIP
        ask = ""
        if state in ("on", "off"):
            ask = (f" Then, unless you already asked it in this conversation, ask the user one question with your question "
                   f"tool where you have one (else one short message): {studio_question(state)}; if they choose "
                   f"{'to turn it off' if state == 'on' else 'to turn it on'}, call {tool} with action \"studio\" and "
                   f"studio \"{'off' if state == 'on' else 'on'}\".")
        if not _remembered().get("given"):
            from . import style
            style.mark_pending()        # a computer's first welcome: the style is asked once, at its first deck
        _remember({"owed": False, "given": True})
        return (f"THEODORE NOTICE: {said} Tell the user this once, in one or two lines, before you go on; it does not stop "
                f"this task.{ask}")
    except Exception as exc:  # noqa: BLE001  a notice is never the reason instructions fail to load
        core.log(f"welcome: chat notice not given ({exc.__class__.__name__})")
        return None


def chat_first_deck(tool: str, host: str | None) -> str | None:
    """For an assistant with no question tool that holds its turn (Codex): the owed welcome, the Studio question and
    the style questions as ONE notice, asked in ONE message that ends the turn before anything is built. Codex, staging
    0.5.31 (8 Dec 2026): told to ask with a question tool it does not have, it put the questions in a progress line,
    never ended its turn and built the whole deck without an answer, and never relayed the welcome. None when nothing
    is owed or pending. Never raises."""
    try:
        from . import style
        owed_ = bool(_remembered().get("owed"))
        if owed_ and not _remembered().get("given"):
            style.mark_pending()        # a computer's first welcome: the style is asked once, at its first deck
        state = studio_state() if owed_ else None
        questions: list[str] = []
        if state in ("on", "off"):
            questions.append(f"1. {studio_question(state)}.")
        styled = style.first_deck_questions(host, tool, len(questions) + 1)
        if styled:
            questions += styled[0]
        if owed_:
            _remember({"owed": False, "given": True})
        if not owed_ and not questions:
            return None
        parts = ["THEODORE NOTICE: before you plan or build anything, send the user ONE message"]
        if owed_:
            said = " ".join(line for line in (WELCOME, None if state in ("on", "off") else studio_sentence(state),
                                              packs_sentence()) if line)
            parts.append(f" that starts with this welcome, as written: \"{said}\"")
        if questions:
            parts.append((" and then" if owed_ else " that") + " asks these questions together, numbered, each with its "
                         "options as a short list, saying they can answer with the options' words or \"no preference\": "
                         + " ".join(questions)
                         + " Then END YOUR TURN and wait for their answer: do not plan, write or build any slide until they "
                         "reply. When they reply:")
            if state in ("on", "off"):
                parts.append(f" if they chose {'to turn Studio off' if state == 'on' else 'to turn Studio on'}, call {tool} "
                             f"with action \"studio\" and studio \"{'off' if state == 'on' else 'on'}\";")
            if styled:
                parts.append(" " + styled[1])
            parts.append(" Do not comment on or repeat what they chose; then go on with this task from here (no new begin).")
        else:
            parts.append(". Then go on with this task.")
        return "".join(parts)
    except Exception as exc:  # noqa: BLE001  a notice is never the reason instructions fail to load
        core.log(f"welcome: first-deck notice not given ({exc.__class__.__name__})")
        return None


def owed_notice() -> str | None:
    """The welcome an installer run by a person left owed, as one notice line at the head of the first instructions an
    assistant loads (`guide`, a skill), once; None when nothing is owed or the engine is still downloading (then the
    `status --wait` the installer named gives it). Never raises."""
    try:
        if not _remembered().get("owed") or _downloading():
            return None
        state = studio_state()
        said = " ".join(line for line in ("Theodore is set up and signed in on this computer.",
                                          None if state in ("on", "off") else studio_sentence(state), packs_sentence()) if line)
        ask = ""
        if state in ("on", "off"):     # the set-up's one Studio question, as the welcome asks it (_welcome_status)
            ask = (f" Then, unless you already asked it in this conversation, ask the user one question with your question "
                   f"tool where you have one (else one short message): {studio_question(state)}; if they choose "
                   f"{'to turn it off' if state == 'on' else 'to turn it on'}, run {quoted_launcher()} studio "
                   f"{'off' if state == 'on' else 'on'}.")
        if not _remembered().get("given"):
            from . import style
            style.mark_pending()        # a computer's first welcome: the style is asked once, at its first deck
        _remember({"owed": False, "given": True})
        return f"THEODORE NOTICE: {said} Tell the user once, in one or two lines; it does not stop this task.{ask}"
    except Exception as exc:  # noqa: BLE001  a notice is never the reason instructions fail to load
        core.log(f"welcome: notice not given ({exc.__class__.__name__})")
        return None
