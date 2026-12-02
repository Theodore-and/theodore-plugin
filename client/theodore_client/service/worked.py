"""Worked-slide search on every surface that serves the guidance (contract of 2 December 2026): the plugin's `search` tool
and `specimen`'s `sheet` option, the chat's one tool (`theodore`, actions "search" and "specimen" with sheet), and the
command line (`theodore search`, `theodore specimen --sheet`).

- search: each slide the lead describes (id and shape; claim, relation, relation2, shows, alt when given) goes to POST
  /v1/search/worked in one request; the answer is each slide's worked notes in rank order, printed as compact text,
  one block per slide, each row numbered with its name, shows, shape, use it when, not for and claim/relation.
- sheet: for each slide id, the lead's own 1 to 6 names go to POST /v1/search/sheet with `fill`, the first nine
  names of that slide's latest search in this session (none when it was never searched); the answer is one 3 x 3
  contact sheet per slide, sent as an image after one line naming its cells in order.

What a session searched is remembered in this process's memory only, per session and slide id (the latest search
wins), and goes when the session ends or the account or device is refused; a session is the host's (Claude Code's
session id, Codex's thread), so its tools and its shell share it. Nothing is written to disk, as for every text and
sheet (texts.py), except the command line's contact sheets, which are files as its specimen sheets are (private, gone
after 15 minutes or with the session); the slides' descriptions are sent with the request and kept nowhere.
"""

from __future__ import annotations

import base64
import collections
import hashlib
import json
import os
import re
import sys
import threading
from pathlib import Path

from ..core import Status

SLIDES_MAX = 20                 # slides in one search: the rows of 20 fit one tool answer (the service takes 40)
SHEET_SLIDES_MAX = 10           # contact sheets in one specimen call
NAMES_MAX = 6                   # the lead's own names on one sheet
FILL_MAX = 9                    # a sheet's cells: the lead's names, then the slide's ranking
ID = re.compile(r"[A-Za-z0-9._-]{1,32}")
# A worked note's name as the search rows give it (the deck-design section key); also taken as its picture's link
# (specimens/<name>.jpg) or its note's (references/<name>.md).
NAME = re.compile(r"worked-[A-Za-z0-9_-]{1,57}")
NAME_FORMS = (("specimens/", ".jpg"), ("references/", ".md"), ("", ".jpg"), ("", ".md"))
# A slide's fields and their longest text (the service's limits; it refuses any other field): only id and shape are required.
SLIDE_FIELDS = {"claim": 40, "relation": 40, "relation2": 40, "shape": 1000, "shows": 600, "alt": 1000}
REQUIRED = ("shape",)
SHEET_BYTES_MAX = 4 << 20       # one contact sheet, as a JPEG
SESSIONS_MAX = 64               # sessions remembered (least recently used first); a session's slides likewise
SLIDES_KEPT = 256
NAMES_KEPT = 64


class Ranks:
    """Per session, each slide id's ranked names from its latest search; memory only, bounded."""

    def __init__(self):
        self._lock = threading.Lock()
        self._sessions: collections.OrderedDict = collections.OrderedDict()
        self._texts: collections.OrderedDict = collections.OrderedDict()    # session -> (input digest, text): the shell's parts

    def remember(self, session: str, ranked: dict[str, list[str]]) -> None:
        with self._lock:
            slides = self._sessions.pop(session, None) or collections.OrderedDict()
            for slide, names in ranked.items():
                slides.pop(slide, None)
                slides[slide] = tuple(names[:NAMES_KEPT])
            while len(slides) > SLIDES_KEPT:
                slides.popitem(last=False)
            self._sessions[session] = slides
            while len(self._sessions) > SESSIONS_MAX:
                self._sessions.popitem(last=False)

    def fill(self, session: str, slide: str) -> list[str]:
        """The slide's best names in rank order, at most FILL_MAX; none when this session never searched it."""
        with self._lock:
            return list((self._sessions.get(session) or {}).get(slide, ())[:FILL_MAX])

    def hold_text(self, session: str, digest: str, text: str) -> None:
        """The command line's latest search text of a session, for its later parts (--part N) without a new request."""
        with self._lock:
            self._texts.pop(session, None)
            self._texts[session] = (digest, text)
            while len(self._texts) > SESSIONS_MAX:
                self._texts.popitem(last=False)

    def held_text(self, session: str, digest: str) -> str | None:
        with self._lock:
            held = self._texts.get(session)
            return held[1] if held is not None and held[0] == digest else None

    def forget(self, session: str | None = None) -> None:
        """One session's rankings (it ended), or every session's (a refusal)."""
        with self._lock:
            if session is None:
                self._sessions.clear()
                self._texts.clear()
            else:
                self._sessions.pop(session, None)
                self._texts.pop(session, None)


RANKS = Ranks()


def _usage(summary: str) -> Status:
    return Status("USAGE", summary, "ask again with the arguments corrected.",
                  "I called Theodore with a wrong argument; I am correcting it.")


def _text(value) -> str:
    """A value as one plain line (the service's text, or the lead's)."""
    return " ".join(value.split()) if isinstance(value, str) else ""


# --- search ------------------------------------------------------------------------------------------------------------

def search_slides(asked) -> list[dict]:
    """The slides of a search, checked before anything is sent: 1 to 20, each with a unique id and a shape; the other
    fields only when given, each within the service's limit."""
    if not isinstance(asked, list) or not 1 <= len(asked) <= SLIDES_MAX:
        raise _usage(f"search takes slides, a list of 1 to {SLIDES_MAX} slides; search the rest in another call.")
    slides, seen = [], set()
    for item in asked:
        if not isinstance(item, dict):
            raise _usage("each slide of search is an object: id and shape, and claim, relation, relation2, shows and alt when there are.")
        slide_id = item.get("id")
        if not isinstance(slide_id, str) or not ID.fullmatch(slide_id):
            raise _usage("a slide's id is 1 to 32 letters, digits, dots, dashes or underscores.")
        if slide_id in seen:
            raise _usage(f"the slide id {slide_id} is given twice; each slide of a search has its own id.")
        seen.add(slide_id)
        slide = {"id": slide_id}
        for field, most in SLIDE_FIELDS.items():
            value = item.get(field)
            if value is not None and not isinstance(value, str):
                raise _usage(f"slide {slide_id}: {field} is text.")
            value = (value or "").strip()
            if len(value) > most:
                raise _usage(f"slide {slide_id}: {field} is at most {most} characters; it has {len(value)}.")
            if value:
                slide[field] = value
            elif field in REQUIRED:
                raise _usage(f"slide {slide_id}: {field} is required (id and shape).")
        slides.append(slide)
    return slides


def _rows(entry) -> list[dict]:
    rows = entry.get("rows") if isinstance(entry, dict) else None
    return [row for row in rows if isinstance(row, dict) and NAME.fullmatch(str(row.get("name") or ""))] \
        if isinstance(rows, list) else []


def _items(value) -> str:
    """A card's list (use it when, not for) on one line: its items as written, without their closing full stops."""
    items = value if isinstance(value, list) else [value]
    return "; ".join(text.rstrip(".").rstrip() for text in (_text(item) for item in items) if text.rstrip("."))


def _row(number: int, row: dict) -> str:
    logic = ", ".join(part for part in (_text(row.get("claim")), _text(row.get("relation"))) if part)
    if _text(row.get("relation2")):
        logic += f" (+{_text(row.get('relation2'))})"
    lines = [f"{number}. {row['name']}"]
    for label, value in (("shows", _text(row.get("shows"))), ("shape", _text(row.get("shape"))),
                         ("use it when", _items(row.get("use_when"))), ("not for", _items(row.get("not_for"))),
                         ("claim/relation", logic)):
        if value:
            lines.append(f"   {label}: {value}")
    return "\n".join(lines)


NO_ROWS = "There are no worked slides to search yet: the design guidance in use has none with a search card.\n"


def search_text(slides: list[dict], answer: dict) -> tuple[str, dict[str, list[str]]]:
    """The answer as the lead reads it (one block per slide asked, in the order asked, its rows in rank order) and each
    slide's ranked names. No rows at all: the guidance has no worked slide with a complete card, said in one line."""
    by_id = {entry.get("id"): entry for entry in answer.get("slides") or [] if isinstance(entry, dict)}
    ranked = {slide["id"]: _rows(by_id.get(slide["id"])) for slide in slides}
    if not any(ranked.values()):
        return NO_ROWS, {slide_id: [] for slide_id in ranked}
    blocks = [f"slide {slide_id}\n" + ("\n".join(_row(number, row) for number, row in enumerate(rows, 1)) or "no worked slides")
              for slide_id, rows in ranked.items()]
    return "\n\n".join(blocks) + "\n", {slide_id: [row["name"] for row in rows] for slide_id, rows in ranked.items()}


def search(texts, session: str, asked) -> str:
    """One search, on any surface: the slides checked, one request, each slide's ranking remembered for the session; the
    rows as text."""
    slides = search_slides(asked)
    text, ranked = search_text(slides, texts.search("search_worked", slides, "search"))
    RANKS.remember(session, ranked)
    return text


def tool_search(service, call) -> int:
    call.out(search(service.texts, call.session, call.params.get("slides")))
    return 0


# --- sheet -------------------------------------------------------------------------------------------------------------

def _name(value):
    """A worked note's name, also from its picture's or note's link; None when it is not one."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    for folder, suffix in NAME_FORMS:
        if value.startswith(folder) and value.endswith(suffix) and NAME.fullmatch(value[len(folder):-len(suffix)]):
            return value[len(folder):-len(suffix)]
    return value if NAME.fullmatch(value) else None


def sheet_slides(asked, session: str) -> list[dict]:
    """The sheets asked for, checked before anything is sent: 1 to 10 slides, each a unique id and 1 to 6 worked names,
    with `fill` from the slide's latest search in this session."""
    if not isinstance(asked, list) or not 1 <= len(asked) <= SHEET_SLIDES_MAX:
        raise _usage(f"sheet is a list of 1 to {SHEET_SLIDES_MAX} slides, each {{id, names}}; ask for the rest in another call.")
    slides, seen = [], set()
    for item in asked:
        slide_id = item.get("id") if isinstance(item, dict) else None
        if not isinstance(slide_id, str) or not ID.fullmatch(slide_id):
            raise _usage("each slide of sheet is {id, names}: the id the search was given, and 1 to 6 worked slides' names.")
        if slide_id in seen:
            raise _usage(f"the slide id {slide_id} is given twice in sheet; one sheet per slide.")
        seen.add(slide_id)
        given = item.get("names")
        if isinstance(given, str):
            given = [given]
        if not isinstance(given, list) or not 1 <= len(given) <= NAMES_MAX:
            raise _usage(f"slide {slide_id}: names is a list of 1 to {NAMES_MAX} worked slides' names.")
        names = [_name(value) for value in given]
        if None in names:
            raise _usage(f"slide {slide_id}: a name is a worked slide's name as the search gives it (worked-...).")
        slides.append({"id": slide_id, "names": list(dict.fromkeys(names)), "fill": RANKS.fill(session, slide_id)})
    return slides


def _refusal(entry) -> str:
    """Why the service made no sheet for a slide: its message ({id, error: {code, message, names}}), as it gives it."""
    error = entry.get("error") if isinstance(entry, dict) else None
    if isinstance(error, dict):
        error = error.get("message") or error.get("code")
    text = _text(error) or _text(entry.get("message") if isinstance(entry, dict) else None) or "the service sent none for this slide"
    return text if text.endswith((".", "!", "?")) else text + "."


def _picture(entry) -> bytes | None:
    if not isinstance(entry, dict) or str(entry.get("media_type") or "").lower() != "image/jpeg":
        return None
    data = entry.get("data")
    if not isinstance(data, str) or len(data) > SHEET_BYTES_MAX * 4 // 3 + 4:
        return None
    try:
        raw = base64.b64decode(data, validate=True)
    except ValueError:
        return None
    return raw if raw[:2] == b"\xff\xd8" else None


def sheets(texts, session: str, asked) -> tuple[list[tuple[str, list[str], bytes]], list[str]]:
    """The contact sheets of one call, on any surface: (slide id, its cells in order, the JPEG) for each slide that has
    one, and a line for each slide the service refused. None at all is a USAGE status naming why."""
    slides = sheet_slides(asked, session)
    answer = texts.search("search_sheet", slides, "specimen sheet")
    by_id = {entry.get("id"): entry for entry in answer.get("slides") or [] if isinstance(entry, dict)}
    made, refused = [], []
    for slide in slides:
        entry = by_id.get(slide["id"])
        raw = _picture(entry)
        cells = [name for name in (entry or {}).get("cells") or [] if isinstance(name, str)] if raw is not None else []
        if raw is None or not cells:
            refused.append(f"{slide['id']}: no sheet. {_refusal(entry)}")
            continue
        made.append((slide["id"], cells, raw))
    if not made:
        raise Status("USAGE", f"no sheet was made. {' '.join(refused)}",
                     "ask for the sheet again with names from the slide's search rows, or continue without it.",
                     "A sheet of worked slides I asked for could not be made; I am correcting the names.")
    return made, refused


def cells_line(slide_id: str, cells: list[str]) -> str:
    """The line before a slide's contact sheet: its cells in order, as the sheet labels them."""
    return f"{slide_id}: " + ", ".join(f"{number}. {name}" for number, name in enumerate(cells, 1))


def tool_sheet(service, call) -> int:
    made, refused = sheets(service.texts, call.session, call.params.get("sheet"))
    for slide_id, cells, raw in made:
        call.out(cells_line(slide_id, cells) + "\n")
        call.image("image/jpeg", f"sheet-{slide_id}.jpg", base64.b64encode(raw).decode("ascii"))
    if refused:
        call.out("\n".join(refused) + "\n")
    return 0


# --- the command line ----------------------------------------------------------------------------------------------------

def shell_session() -> str:
    """The session a command belongs to: the host's (as the tools' relay names it, so a shell and the tools of one
    session share its rankings), else the caller's own as the service knows it, else one for every bare shell."""
    named = (os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CODEX_THREAD_ID") or "").strip()[:100]
    if named:
        return named
    from . import context
    ctx = context.current()
    return ctx.session if ctx is not None and ctx.session else "shell"


def read_input(source: str, key: str, command: str):
    """The JSON a command was given (a file, or `-` for standard input): a list, or an object holding it under `key`.
    Read here and never written anywhere."""
    from . import context
    ctx = context.current()
    try:
        if source == "-":
            stdin = getattr(getattr(ctx, "call", None), "stdin", None)
            if isinstance(stdin, dict):         # through the service: the caller's standard input came with the call
                data = stdin.get("data") or ""
                raw = base64.b64decode(data).decode("utf-8") if stdin.get("encoding") == "base64" else str(data)
            else:
                raw = sys.stdin.read()
        else:
            path = Path(source)
            if not path.is_absolute() and ctx is not None and ctx.cwd:
                path = Path(ctx.cwd) / path
            raw = path.read_text(encoding="utf-8")
        value = json.loads(raw)
    except (OSError, UnicodeDecodeError, ValueError):
        raise Status("USAGE", f"{command} reads JSON from a file, or from standard input with -; it could not read it there.",
                     f'give it {{"{key}": [...]}} (or the list alone) as UTF-8 JSON, in a file or on standard input.',
                     "I called Theodore with a wrong argument; I am correcting it.") from None
    return value.get(key) if isinstance(value, dict) else value


def input_digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def shell_search(source: str, part: int | None = None) -> int:
    """`theodore search <file>|-`: the worked-slide search for a shell (the `search` tool's own): the slides as JSON in a
    file or on standard input, their rows out as text, each slide's ranking kept in memory for the session's sheets
    (`specimen --sheet`). Where the host keeps a long output whole (Claude Code) it is printed whole; elsewhere, and
    whenever --part is given, it comes in parts that end where a row ends, and a later part of the same search is
    printed from memory, with no second request, while the service holds it."""
    from .. import commands, core
    from . import texts
    if part is not None and part < 1:
        raise core.usage("--part starts at 1.")
    asked = read_input(source, "slides", "search")
    session, digest = shell_session(), input_digest(asked)
    text = RANKS.held_text(session, digest) if part and part > 1 else None
    if text is None:
        text = search(texts.current(), session, asked)
        RANKS.hold_text(session, digest, text)
    if part is None and commands.whole_by_default():
        sys.stdout.write(text)
        return 0
    parts = text_parts(text, commands.GUIDE_PART_CHARS)
    number = part or 1
    if number > len(parts):
        raise core.usage(f"this search's rows come in {len(parts)} part{'s' if len(parts) > 1 else ''}; --part {number} is not one.")
    total = len(parts)
    if total == 1:
        sys.stdout.write(parts[0])
    else:
        if number < total:
            tail = (f"NOT COMPLETE: the next part is {core.quoted_launcher()} search {source} --part {number + 1}"
                    + (" with the same slides on standard input" if source == "-" else ""))
        else:
            tail = "the last part"
        sys.stdout.write(f"=== theodore search: part {number} of {total} of the rows ===\n{parts[number - 1]}"
                         f"=== end of part {number} of {total}; {tail} ===\n")
    sys.stdout.flush()
    return 0


def shell_sheets(source: str) -> int:
    """`specimen --sheet <file>|-`: contact sheets of worked slides for a shell, as its specimen sheets come: for each
    slide, the line naming its cells, then the path of its sheet, a file private to the user in this session's folder
    for sheets that goes when the session ends or after 15 minutes; a slide the service refused gets its own line."""
    from .. import core
    from . import texts
    asked = read_input(source, "sheet", "specimen --sheet")
    store = texts.current()
    store.sweep()
    session = os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CODEX_THREAD_ID") or None
    try:
        made, refused = sheets(store, shell_session(), asked)
        paths = [(slide_id, cells, store.contact_sheet_file(slide_id, raw, session=session)) for slide_id, cells, raw in made]
    except Status as status:
        if core.refused() or status.name in ("SIGN_IN_REQUIRED", "SIGN_IN_PENDING", "NO_ENTITLEMENT"):
            store.forget(refused=True)
            RANKS.forget()
        raise
    for slide_id, cells, path in paths:
        print(cells_line(slide_id, cells), flush=True)
        print(path.resolve().as_posix(), flush=True)
    for line in refused:
        print(line, flush=True)
    return 0


def text_parts(text: str, limit: int) -> list[str]:
    """The rows cut into parts of at most `limit` characters, each ending where a row or a slide's block ends."""
    if len(text) <= limit:
        return [text]
    parts, current = [], ""
    for piece in re.split(r"(?m)(?=^(?:slide \S+$|\d+\. worked-))", text):
        if current and len(current) + len(piece) > limit:
            parts.append(current)
            current = ""
        current += piece
    return parts + ([current] if current else [])


def session_closed(session_id: str | None) -> None:
    if session_id:
        RANKS.forget(session_id)


__all__ = ["RANKS", "Ranks", "search", "sheets", "cells_line", "tool_search", "tool_sheet", "search_slides", "sheet_slides",
           "search_text", "session_closed", "shell_session", "shell_search", "shell_sheets", "read_input", "input_digest",
           "text_parts"]
