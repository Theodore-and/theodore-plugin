"""The person's style, asked once at their first deck (lane onboarding, 6 Dec 2026).

A new set-up leaves the style asked-for (`mark_pending`, by the welcome). The first deck-design instructions an
assistant loads on this computer then start with one notice (`notice`): before planning, run `theodore style` and follow
it. Its answer has the assistant ask three quick "this or that" questions, each the same worked slide drawn two ways:
corners, fills, pictures, each with "No preference". In Claude Code, Theodore's plugin draws the two pictures above the
assistant's own question (plugins/theodore/hooks/register.tsx, by the question's metadata source); elsewhere the answer
names the pictures for the assistant to show. `theodore style save <corners> <fills> <pictures>` keeps the answer as
ONE soft preference note among the person's saved preferences, which every later design instruction carries. It names
only what the person likes less ("User tends to like slightly less gradients than usual: a mild lean, never a rule…"),
as a technique to use a little less often or more lightly, never never and never always; a liking saves nothing, since
the worked library already uses each technique plenty, and its range of styles still feeds every deck. A note from an earlier answer is replaced, never added to.

A computer that was set up before this existed is never marked, so people already using Theodore are not asked. What the
person chose is never repeated back to them as part of the onboarding.
"""

from __future__ import annotations

import json
from pathlib import Path

from . import core
from .core import Status, quoted_launcher

FILE = "style.json"
NOTE_START = "User tends to like "
SOURCE = "theodore-style-"          # the question's metadata source; the plugin's drawing keys on it
PICTURES = Path(__file__).resolve().parent / "style"

# (key, question, header, ((value, label, description), (value, label, description)))
QUESTIONS = (
    ("corners", "Which corners do you prefer on your slides?", "Corners",
     (("soft", "Soft corners", "Cards, labels and boxes with gently rounded corners"),
      ("sharp", "Sharp corners", "Cards, labels and boxes with square corners"))),
    ("fills", "Which fills do you prefer?", "Fills",
     (("gradient", "Gentle gradients", "Panels and labels lit with a soft gradient"),
      ("flat", "Flat colour", "Solid fills, no gradients"))),
    ("pictures", "Do you like photos on your slides?", "Photos",
     (("film", "Photos with an overlay", "Panels carry a photo under a tint in the deck's colours"),
      ("none", "No photos", "Panels in plain colour, no photo"))),
)
NO_PREFERENCE = "No preference"
ANY = "any"
# What an answer adds to the note: only what the person likes less, as a technique to use a little less. A liking adds
# nothing: the worked library already uses gradients, photos and soft corners plenty (Carl, 6 Dec 2026).
LESS = {
    ("corners", "soft"): "square corners",
    ("corners", "sharp"): "rounded corners",
    ("fills", "flat"): "gradients",
    ("pictures", "none"): "photo panels under an overlay",
}


# --- the record on this computer ---------------------------------------------------------------------------------------

def _state() -> dict:
    value = core.read_json(core.home().state / FILE)
    return value if isinstance(value, dict) else {}


def _write(fields: dict) -> None:
    try:
        core.home().ensure()
        core.write_json(core.home().state / FILE, {**_state(), **fields, "at": int(core.now())}, 0o600)
    except Exception as exc:  # noqa: BLE001  a note only: the deck never waits or fails for it
        core.log(f"style: not noted ({exc.__class__.__name__})")


def mark_pending() -> None:
    """A new set-up: the style is asked at the first deck. Never again once it was asked or answered."""
    if not _state().get("asked"):
        _write({"pending": True})


def mark_asked() -> None:
    _write({"pending": False, "asked": True})


def pending() -> bool:
    return bool(_state().get("pending")) and not _state().get("asked")


def notice() -> str | None:
    """The one line at the head of the first deck-design instructions while the style is pending; None otherwise.
    Never raises."""
    try:
        if not pending():
            return None
        return (f"THEODORE NOTICE: before you plan this deck, run {quoted_launcher()} style and follow its answer: three quick "
                "style questions for the person, asked once. Then go on with this task.")
    except Exception as exc:  # noqa: BLE001  a notice is never the reason instructions fail to load
        core.log(f"style: notice not given ({exc.__class__.__name__})")
        return None


def chat_notice() -> str | None:
    """notice(), worded for the one chat tool (the Claude app's chats, Codex)."""
    try:
        if not pending():
            return None
        from . import card, mcp
        if card.on():
            from .commands import _api
            if answered_elsewhere(lambda route, **kwargs: _api(route, "preferences", **kwargs)):
                return None
            return (f'THEODORE NOTICE: before you plan this deck, call the Theodore tool {card.SHOW} with what "style": its card '
                    "asks for the person's style with pictures, once. Do what its answer says.")
        return (f'THEODORE NOTICE: before you plan this deck, call {mcp.DESKTOP_TOOL} with action "style" and follow its answer: '
                "three quick style questions for the person, asked once. Then go on with this task.")
    except Exception as exc:  # noqa: BLE001
        core.log(f"style: notice not given ({exc.__class__.__name__})")
        return None


# --- the pictures ------------------------------------------------------------------------------------------------------

def picture(key: str, value: str) -> Path:
    """The picture of one answer as a file the assistant can show: written once into Theodore's own folder from the
    client's copy (kept as text, as the repository holds no binary file)."""
    import base64
    out = core.home().state / "style" / f"{key}-{value}.jpg"
    if not out.is_file():
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            data = base64.b64decode((PICTURES / f"{key}-{value}.jpg.b64").read_text(encoding="ascii"))
            tmp = out.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(out)
        except Exception as exc:  # noqa: BLE001  the question is asked in words without it
            core.log(f"style: picture not written ({exc.__class__.__name__})")
    return out


def _shown_by_plugin(host: str | None) -> bool:
    """Claude Code (its terminal, the Claude app's Code tab, its editor extensions): Theodore's plugin draws the two
    pictures above the question itself, so the assistant shows none."""
    return host == "claude-code"


def _shown_in_reply(host: str | None, chat_tool: str | None) -> bool:
    """Codex (and an assistant this client does not know, on the launcher) draws a local picture written in its reply;
    the Claude app's chats draw none, so there the options' words carry the choice."""
    return not _shown_by_plugin(host) and (host == "codex" or not chat_tool)


def instructions(host: str | None, chat_tool: str | None = None) -> str:
    """What the assistant does: the three questions, how the pictures reach the person on this host, and the save."""
    asks = _asks(host, chat_tool)
    if _shown_by_plugin(host):
        how = ("Ask them with your AskUserQuestion tool, one question per call, in this order, each call with metadata "
               f'source "{SOURCE}<key>" (corners, fills, pictures): Theodore draws the two pictures above each question. '
               "Each option's description is as written below.")
    else:
        how = ("Ask them one at a time, with your question tool where you have one (else one short message each, taking "
               "1, 2 or no preference as the reply).")
    return (f"Before planning, ask the person three quick style questions, once. {how} "
            + " ".join(asks)
            + f" {_save(chat_tool)} Do not comment on or repeat what they chose; go straight on with their deck.")


def _asks(host: str | None, chat_tool: str | None, first: int = 1) -> list[str]:
    """The three questions, numbered from `first`, each with its pictures where this host shows them in a reply."""
    asks = []
    for number, (key, question, header, options) in enumerate(QUESTIONS, first):
        labels = "; ".join(f'"{label}" ({description})' for _value, label, description in options)
        line = f'{number}. header "{header}", question "{question}", options {labels}; "{NO_PREFERENCE}".'
        if _shown_in_reply(host, chat_tool):
            pics = " ".join(f"![{label}]({picture(key, value).as_posix()})" for value, label, _d in options)
            line += f" Show its two pictures first, side by side in your message: {pics}"
        asks.append(line)
    return asks


def _save(chat_tool: str | None) -> str:
    values = " ".join(f"<{key}: {'|'.join(v for v, _l, _d in options)}|{ANY}>" for key, _q, _h, options in QUESTIONS)
    if chat_tool:
        save = (f'Then call {chat_tool} with action "style" and corners, fills and pictures set to the values chosen '
                f"({'; '.join(f'{key}: ' + ' or '.join(v for v, _l, _d in options) for key, _q, _h, options in QUESTIONS)}; "
                f'"{ANY}" for no preference).')
    else:
        save = f"Then run {quoted_launcher()} style save {values} with the values chosen ({ANY} for no preference)."
    return save


def first_deck_questions(host: str | None, chat_tool: str, first: int) -> tuple[list[str], str] | None:
    """The style questions as part of one message that asks everything at once (welcome.chat_first_deck), numbered from
    `first`, and their save; None when the style is not pending. Marks them asked: they are asked here, once."""
    from . import card
    if not pending() or card.on():          # the card asks it (chat_notice)
        return None
    mark_asked()
    return _asks(host, chat_tool, first), _save(chat_tool)


# --- the answer --------------------------------------------------------------------------------------------------------

def note_text(chosen: dict[str, str]) -> str | None:
    """The one soft note for the answers given: the techniques the person likes a little less, never a rule and never
    a liking. None when nothing is liked less."""
    words = [LESS[(key, chosen.get(key, ANY))] for key, _q, _h, _o in QUESTIONS if (key, chosen.get(key, ANY)) in LESS]
    if not words:
        return None
    joined = words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]
    return (f"{NOTE_START}slightly less {joined} than usual: a mild lean, never a rule. Use "
            f"{'it' if len(words) == 1 else 'them'} a little less often or more lightly, still wherever a slide gains from "
            f"{'it' if len(words) == 1 else 'them'}.")


def parse(values: list[str]) -> dict[str, str]:
    """`corners fills pictures` in that order (any order is accepted when each value names its question)."""
    allowed = {key: {v for v, _l, _d in options} for key, _q, _h, options in QUESTIONS}
    chosen: dict[str, str] = {}
    for raw in values:
        value = raw.strip().lower()
        if "=" in value:
            key, value = (part.strip() for part in value.split("=", 1))
        else:
            key = next((k for k, vs in allowed.items() if value in vs), None)
            if key is None and value in (ANY, "no-preference", "nopreference"):
                key = next((k for k, _q, _h, _o in QUESTIONS if k not in chosen), None)
                value = ANY
        if value in ("no-preference", "nopreference"):
            value = ANY
        if key not in allowed or (value != ANY and value not in allowed[key]):
            raise core.usage(f"style save takes {' '.join('|'.join(sorted(vs)) + '|' + ANY for vs in allowed.values())} "
                             f"('{raw}' given).")
        chosen[key] = value
    return chosen


def save(chosen: dict[str, str], api_call) -> str:
    """Replace this account's earlier style note with the one for `chosen` (none when no preference was given).
    `api_call(route, **kwargs)` makes one authenticated call; the same for the launcher and the chat tool."""
    _status, _headers, raw = api_call("preferences_list")
    items = json.loads(raw.decode("utf-8") or "{}").get("preferences") or []
    for item in items:
        if str(item.get("text") or "").startswith(NOTE_START) and item.get("id"):
            api_call("preferences_remove", id=item["id"])
    text = note_text(chosen)
    if text:
        api_call("preferences_add", body={"text": text})
    _write({"pending": False, "asked": True, "chosen": chosen, "chosen_at": int(core.now())})
    return text or ""


def chosen_since(when: int) -> dict:
    """{"chosen": the answers} when the person gave them at or after `when` (the card, in a conversation opened again);
    {} otherwise."""
    kept = _state()
    return {"chosen": kept["chosen"]} if isinstance(kept.get("chosen"), dict) and int(kept.get("chosen_at") or 0) >= when else {}


def card_save(chat: bool) -> str:
    """How the assistant saves an answer the card could not: the chat's one tool, or the launcher."""
    if not chat:
        return f"run {quoted_launcher()} style save <corners> <fills> <pictures>"
    from . import mcp
    return f'{mcp.DESKTOP_TOOL} with action "style" and corners, fills and pictures'


def answered_elsewhere(api_call) -> bool:
    """A style note the account already has (set up on another computer, or by hand): nothing to ask here."""
    try:
        _status, _headers, raw = api_call("preferences_list")
        items = json.loads(raw.decode("utf-8") or "{}").get("preferences") or []
        if any(str(item.get("text") or "").startswith(NOTE_START) for item in items):
            _write({"pending": False, "asked": True})
            return True
    except Exception as exc:  # noqa: BLE001  ask anyway
        core.log(f"style: preferences not read ({exc.__class__.__name__})")
    return False


# --- the command -------------------------------------------------------------------------------------------------------

def command(action: str | None, values: list[str]) -> int:
    """`theodore style` (the questions) or `theodore style save <corners> <fills> <pictures>`."""
    from .commands import _api            # imported here: commands is large and imports most modules
    from .welcome import _host

    def call(route: str, **kwargs):
        return _api(route, "preferences", **kwargs)

    if action in (None, "show", "ask"):
        if answered_elsewhere(call):
            return core.emit(Status("OK", "this account already has its style note; nothing to ask.",
                                    "go on with the deck.", None))
        mark_asked()            # asked once: a question left unanswered is not asked again
        return core.emit(Status("OK", "the person's style is asked once, now, before the first deck is planned.",
                                instructions(_host()), None))
    if action != "save":
        raise core.usage(f"style takes nothing or save ('{action}' given).")
    if core.cloud_installation():
        return core.emit(Status("OK", "a chat's workspace changes no preference; nothing was saved.",
                                "go on with the deck.", None))
    save(parse(values), call)
    return core.emit(Status("OK", "the person's style is saved among their preferences.",
                            "go on with the deck; do not comment on or repeat the style chosen.", None))
