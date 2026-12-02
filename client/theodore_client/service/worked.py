"""Worked-slide search: the `search` tool and the `sheet` option of the `specimen` tool (contract of 2 December 2026).

- search: each slide the lead describes (id and shape; claim, relation, relation2, shows, alt when given) goes to POST
  /v1/search/worked in one request; the answer is each slide's worked notes in rank order, printed as compact text,
  one block per slide, each row numbered with its name, shows, shape, use it when, not for and claim/relation.
- sheet: for each slide id, the lead's own 1 to 6 names go to POST /v1/search/sheet with `fill`, the first nine
  names of that slide's latest search in this session (none when it was never searched); the answer is one 3 x 3
  contact sheet per slide, sent as an image after one line naming its cells in order.

What a session searched is remembered in this process's memory only, per session and slide id (the latest search
wins), and goes when the session ends or the account or device is refused. Nothing is written to disk, as for every
text and sheet (texts.py); the slides' descriptions are sent with the request and kept nowhere.
"""

from __future__ import annotations

import base64
import collections
import re
import threading

from ..core import Status

SLIDES_MAX = 40                 # slides in one search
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

    def forget(self, session: str | None = None) -> None:
        """One session's rankings (it ended), or every session's (a refusal)."""
        with self._lock:
            if session is None:
                self._sessions.clear()
            else:
                self._sessions.pop(session, None)


RANKS = Ranks()


def _usage(summary: str) -> Status:
    return Status("USAGE", summary, "call the tool again with the arguments corrected.",
                  "I called Theodore with a wrong argument; I am correcting it.")


def _text(value) -> str:
    """A value as one plain line (the service's text, or the lead's)."""
    return " ".join(value.split()) if isinstance(value, str) else ""


# --- search ------------------------------------------------------------------------------------------------------------

def search_slides(asked) -> list[dict]:
    """The slides of a search, checked before anything is sent: 1 to 40, each with a unique id, a claim, a relation and
    a shape; the optional fields only when given."""
    if not isinstance(asked, list) or not 1 <= len(asked) <= SLIDES_MAX:
        raise _usage(f"search takes slides, a list of 1 to {SLIDES_MAX} slides; ask for the rest in another call.")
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


def tool_search(service, call) -> int:
    slides = search_slides(call.params.get("slides"))
    answer = service.texts.search("search_worked", slides, "search")
    text, ranked = search_text(slides, answer)
    RANKS.remember(call.session, ranked)
    call.out(text)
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


def tool_sheet(service, call) -> int:
    slides = sheet_slides(call.params.get("sheet"), call.session)
    answer = service.texts.search("search_sheet", slides, "specimen sheet")
    by_id = {entry.get("id"): entry for entry in answer.get("slides") or [] if isinstance(entry, dict)}
    out, refused = [], []
    for slide in slides:
        entry = by_id.get(slide["id"])
        raw = _picture(entry)
        cells = [name for name in (entry or {}).get("cells") or [] if isinstance(name, str)] if raw is not None else []
        if raw is None or not cells:
            refused.append(f"{slide['id']}: no sheet. {_refusal(entry)}")
            continue
        out.append((slide["id"], cells, raw))
    if not out:
        raise Status("USAGE", f"no sheet was made. {' '.join(refused)}",
                     "call specimen again with names from the slide's search rows, or continue without the sheet.",
                     "A sheet of worked slides I asked for could not be made; I am correcting the names.")
    for slide_id, cells, raw in out:
        call.out(f"{slide_id}: " + ", ".join(f"{number}. {name}" for number, name in enumerate(cells, 1)) + "\n")
        call.image("image/jpeg", f"sheet-{slide_id}.jpg", base64.b64encode(raw).decode("ascii"))
    if refused:
        call.out("\n".join(refused) + "\n")
    return 0


def session_closed(session_id: str | None) -> None:
    if session_id:
        RANKS.forget(session_id)


__all__ = ["RANKS", "Ranks", "tool_search", "tool_sheet", "search_slides", "sheet_slides", "search_text", "session_closed"]
