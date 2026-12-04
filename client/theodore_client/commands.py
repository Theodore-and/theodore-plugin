"""The commands an assistant runs: guide, report, prefs, status, doctor, setup, packs, tools, update, hosts, uninstall."""

from __future__ import annotations

import base64
import contextlib
import contextvars
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path

from . import __version__, account, api, core, credentials, desktop, faults, front, install, outbox, routing, sessions, specimens
from .contract import (GUIDE_PART_CHARS, HEADER_GUIDE_PARTS, HEADER_GUIDE_VERSION, PACK_ORDER, PLUGIN_LATEST_SCHEMA, PREFERENCE_MAX_CHARS,
                       REPORT_MAX_BYTES, REPORT_MESSAGE_MAX, REPORT_TITLE_MAX, SKILLS)
from .core import Job, Status, quoted_launcher


def _bearer() -> str:
    cred = credentials.load()
    if not cred:
        raise account.login_start()
    return cred["installation_secret"]


def _api(route: str, what: str, *, passing: tuple[str, ...] = (), keep=None, **kwargs):
    """One authenticated call; every refusal becomes its status, except the error codes in `passing`, and the errors
    for which `keep(error)` is true (a network failure among them), which the caller answers itself."""
    try:
        return api.call(route, bearer=_bearer(), **kwargs)
    except api.NetworkError as error:
        if keep is not None and keep(error):
            raise
        raise api.offline(error, what) from None
    except api.ApiError as error:
        if error.code in passing or (keep is not None and keep(error)):
            raise
        if error.code in ("installation_revoked", "unauthenticated"):
            credentials.delete()
            account.delete_token()
            raise account.login_start("this device was signed out; it needs to sign in again.") from None
        if error.http_status in (401, 403) and error.code != "auto_reports_disabled":
            account.delete_token()
        raise api.status_from(error, what) from None


# --- guide -----------------------------------------------------------------------------------------------------------------

def split_parts(text: str, limit: int = GUIDE_PART_CHARS) -> list[str]:
    """Cut a document into the fewest parts of at most `limit` characters that hold it; the parts joined give the text
    back. The parts are about even, and a part ends where a `## ` heading begins when one lies where a cut may fall,
    otherwise at a line end. Never a short first part before a long section: a reader that acts on one part of a text
    has only that part, so every part carries its share (a text of 43,000 characters is two parts, not an opening
    paragraph and two more)."""
    if len(text) <= limit:
        return [text]
    headings = [match.start() for match in re.finditer(r"(?m)^## ", text) if match.start() > 0]
    parts, at = [], 0
    while len(text) - at > limit:
        remaining = len(text) - at
        needed = -(-remaining // limit)                     # the fewest parts the rest still takes
        low = at + max(1, remaining - (needed - 1) * limit)  # cut no earlier, or the rest needs one part more
        high = at + limit
        target = at + remaining / needed
        fits = [start for start in headings if low <= start <= high]
        if fits:
            cut = min(fits, key=lambda start: abs(start - target))
        else:
            line_end = text.rfind("\n", at, high) + 1
            cut = line_end if line_end >= low else high      # one line longer than a part: cut it hard
        parts.append(text[at:cut])
        at = cut
    parts.append(text[at:])
    return parts


# A text is read whole (WHOLETEXT, 2026-11-15): an agent that held one part of a text paged in three, and acted on it,
# had half the route to the sheets. Where the host keeps a long output whole, the command prints the whole text as one
# document: Claude Code (CLAUDECODE=1 in the commands it runs) shows it inline when it fits and otherwise saves the
# whole output to a file of its own and shows the path with a short preview. Theodore itself writes no guidance text to
# disk. Elsewhere, and whenever --part is given, the text comes in parts, and every part says at its start and at its
# end which part of how many it is and that none of it may be acted on before all are read.
GUIDE_TOOL = "mcp__plugin_theodore_theodore__guide"      # the plugin's guide tool, as Claude Code names it


def whole_by_default() -> bool:
    """The host keeps a long command output whole (Claude Code), so a guide without --part prints the whole text."""
    return bool(os.environ.get("CLAUDECODE"))


def _tool_arguments(skill: str, section: str | None, role: str | None = None) -> str:
    return f'skill "{skill}"' + (f', section "{section}"' if section else "") + (f', role "{role}"' if role else "")


def _opening(skill: str, name: str, body: str, part: int, total: int, command: str, section: str | None,
             role: str | None = None) -> list[str]:
    """The first lines of the output, before any text: within the short preview a host shows of a long output."""
    if total == 1:
        first = (f"THIS IS THE WHOLE TEXT: {len(body)} characters, {body.count(chr(10))} lines, from here to the line "
                 f'that starts "=== END theodore {skill} {name}".')
    else:
        first = (f"THIS IS PART {part} OF {total} OF ONE TEXT ({len(body)} characters). Nothing in it may be acted on "
                 f"before all {total} parts are read.")
    lines = [first,
            "If the shell shows only a preview or the path of a saved output, read that file in full, from the first "
            "line to the last, before designing anything: searching it is not reading it.",
            f"Where the Theodore tool {GUIDE_TOOL} is available, it returns this text whole in one step and is the "
            f"better way to read it ({_tool_arguments(skill, section, role)})."]
    if total > 1:               # after the lines a preview must show: the command can be long
        lines.append(f"The parts: {command} --part N, for N from 1 to {total}"
                     + (f"; the next one is --part {part + 1}." if part < total else "."))
    return lines


def _end_line(skill: str, name: str, body: str, part: int, total: int, next_command: str) -> str:
    digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
    label = f"{name} part {part}/{total}" if total > 1 else name
    if total == 1:
        tail = ". THE TEXT IS COMPLETE."
    elif part < total:
        tail = (f". NOT COMPLETE: this is part {part} of {total} of one text; nothing in it may be acted on before the "
                f"remaining parts are read. NEXT PART: {next_command}")
    else:
        tail = f". This is the last part: the text is complete once parts 1 to {total - 1} are read as well."
    return f"=== END theodore {skill} {label} ({len(body)} chars, sha256 {digest}){tail} ==="


def _document(skill: str, version: str, plan: str, name: str, body: str, part: int, total: int,
              header_lines: list[str], command: str, section: str | None, opening: bool = True,
              notices: bool = True, role: str | None = None) -> str:
    """One document: the whole text (total 1) or one part of it. `command` prints this text (without --part);
    `section` is how the guide tool names it; `opening` is False when the text is a tool's result; `role` is the
    reader's role when it is not the default (lead)."""
    if core.refused():          # a revoked device or a suspended account gets no instructions, whichever call learned it
        raise api.sign_in_required()
    out = [f"=== THEODORE {skill} {version} ({plan}), part {part}/{total} ==="]
    if opening:
        out += _opening(skill, name, body, part, total, command, section, role)
    if part == 1 and notices:
        out += [line for line in (install.take_announcement(), install.plugin_notice(daily=True)) if line]
    out += header_lines
    out.append(f"--- {name} ---")
    return ("\n".join(out) + "\n" + (body if body.endswith("\n") else body + "\n")
            + _end_line(skill, name, body, part, total, f"{command} --part {part + 1}") + "\n")


def _print_document(skill: str, version: str, plan: str, name: str, body: str, part: int, total: int,
                    header_lines: list[str], command: str, section: str | None, opening: bool = True,
                    notices: bool = True, role: str | None = None) -> None:
    """_document, printed; a command's own output (opening lines) is noted for this session."""
    sys.stdout.write(_document(skill, version, plan, name, body, part, total, header_lines, command, section, opening,
                               notices, role))
    sys.stdout.flush()
    if opening and section != "license":    # a command's output (the tool server's answers have no opening): noted for this session
        sessions.record_loaded(skill, version if skill != "pptx" or section is None else None)


# A reader's role (lane P042b, the combined release's F2): `lead`, the default, is the agent that received the request, a
# reviewer or a single agent; `slide` is an agent given one slide, for which the service composes the text without the
# parts meant for the lead. `lead` sends nothing; `slide` sends role=slide on every request for the text, and every
# command the client writes for a further section or part of it carries `--role slide`.
ROLES = ("lead", "slide")


def _role(role: str | None) -> str | None:
    """The role to send: None for the default."""
    if role is None or role == "lead":
        return None
    if role not in ROLES:
        raise core.usage(f"unknown role '{''.join(ch for ch in role if ch.isprintable())[:40]}'. The roles are: {', '.join(ROLES)}.")
    return role


# The engine's pptx manual is a file on disk, never served, so the client composes its role blocks (the combined
# release's F2): `<!-- theodore:if lead -->` ... `<!-- theodore:end -->`, whole lines outside fenced blocks. For the lead
# (the default) the marker lines go and the blocks stay; for `slide` the blocks go too. A file whose markers do not
# compose (an end with no block, a block left open, a block inside a block, or any other theodore marker such as
# Studio's, which never occurs on disk) loses no text: only its marker lines go, and the log says so.
ROLE_OPEN = "<!-- theodore:if lead -->"
ROLE_CLOSE = "<!-- theodore:end -->"
_MARKER = re.compile(r"<!--\s*theodore:.*-->")
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})")


def compose_manual(text: str, role: str | None, what: str = "pptx SKILL.md") -> str:
    lines = text.splitlines(keepends=True)
    kept: list[str] = []
    plain: list[str] = []           # the text with marker lines removed and nothing dropped
    fence, inside, broken = "", False, ""
    for number, line in enumerate(lines, 1):
        bare = line.strip()
        opened = _FENCE.match(line)
        if fence:
            if opened and opened.group(1)[0] == fence[0] and len(opened.group(1)) >= len(fence) and not line.strip(" \r\n`~"):
                fence = ""
        elif opened:
            fence = opened.group(1)
        elif _MARKER.fullmatch(bare):
            if bare == ROLE_OPEN and not inside:
                inside = True
            elif bare == ROLE_CLOSE and inside:
                inside = False
            elif not broken:
                broken = f"line {number}: {bare[:60]}"
            continue
        plain.append(line)
        if not (inside and role == "slide"):
            kept.append(line)
    if inside and not broken:
        broken = "a lead block is not closed"
    if len(plain) == len(lines):
        return text                 # no markers: as it is
    if broken:
        core.log(f"{what}: its role markers do not compose ({broken}); printed with the marker lines removed, nothing dropped.")
        return "".join(plain)
    return "".join(kept)


# The engine's manual. Up to engine 1.0.0-rc.28 it came with the engine as plain files (skills/pptx/SKILL.md,
# pptxgenjs.md, references/), which an assistant read from disk: a file over the host's output limit reached it as a
# short preview, and anyone could open the folder. From rc.29 the service serves it as sections of pptx, as it serves
# slide-parts: the main text as the section `manual`, each other file under its own name.
# Whichever engine is selected, an assistant reaches every text of the manual the same way: `guide pptx` for the main
# text and `guide pptx <name>` for another, in parts that fit one answer of any host. A name the service does not serve
# is read from the selected engine's own files (an engine up to rc.28, and a deck pinned to one).
MANUAL_SECTION = "manual"
_NOT_A_SECTION = frozenset({MANUAL_SECTION, "skill", "served-entry", "vendor_manifest"})   # the main text (`guide pptx`), and files that are no text to read
# A pointer to a text of the manual, as a link or a code span: `references/<name>.md` and `../<name>.md` whatever the
# name, and by its bare name the build API, its references and the main text. A deck's own files (design.md,
# template.md, <part>/design.md) are named without those folders and are left alone.
_PPTX_TEXT = r"(?:(?:\.\./|references/)([A-Za-z0-9_-]{1,64})|(SKILL|pptxgenjs[a-z-]*))\.md"
_PPTX_LINK = re.compile(r"\]\(" + _PPTX_TEXT + r"\)")
_PPTX_SPAN = re.compile("`" + _PPTX_TEXT + "`")
MANUAL_NAMES = frozenset({MANUAL_SECTION, "skill"})       # the main text asked for by a name: the same as `guide pptx`


def _pptx_disk_folders() -> tuple[str, list[Path]]:
    """(the selected engine's version, the folders its manual's files are in); no folders when no engine is selected."""
    version = install.selected_engine()
    if not version:
        return "", []
    base = install.engine_dir(version) / "skills" / "pptx"
    return version, [base, base / "references"]


def _pptx_disk_section(name: str) -> tuple[str, str] | None:
    """(the text, the engine's version) of a text of the manual that the selected engine brought as a file."""
    if name.lower() in _NOT_A_SECTION:
        return None
    version, folders = _pptx_disk_folders()
    for folder in folders:
        try:
            return (folder / f"{name}.md").read_text(encoding="utf-8"), version
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            raise core.internal(f"engine {version} has a {name}.md that cannot be read.") from None
    return None


def _pptx_disk_names() -> list[str]:
    """The texts of the manual the selected engine brought as files, by the name `guide pptx <name>` takes."""
    names: list[str] = []
    for folder in _pptx_disk_folders()[1]:
        try:
            found = sorted(path.stem for path in folder.glob("*.md"))
        except OSError:
            found = []
        names += [name for name in found if name == name.lower() and name not in _NOT_A_SECTION and name not in names]
    return names


def _pptx_pointers(text: str, role: str | None = None, bindings: str = "launcher") -> str:
    """In a served pptx text, every pointer to a file of the manual becomes the command that prints that section; for
    a reader with the plugin's tools (`bindings` "tool"), the guide tool's call in the header's own words, so no link
    sends such a reader to a shell (lane J's J2 wording): a link's target and a code span's whole text, with
    ` and role "slide"` for a designer."""
    if bindings == "tool":
        reader = ' and role "slide"' if role == "slide" else ""

        def words(match: re.Match) -> str:
            name = match.group(1) or match.group(2)
            return f'the Theodore tool guide with skill "pptx" and section "{MANUAL_SECTION if name == "SKILL" else name}"{reader}'
        text = _PPTX_LINK.sub(lambda m: f"]({words(m)})", text)
        return _PPTX_SPAN.sub(words, text)
    launcher = quoted_launcher()

    def command(match: re.Match) -> str:
        name = match.group(1) or match.group(2)
        return f"{launcher} guide pptx {MANUAL_SECTION if name == 'SKILL' else name}{_role_option(role)}"
    text = _PPTX_LINK.sub(lambda m: f"](run: {command(m)})", text)
    return _PPTX_SPAN.sub(lambda m: f"`{command(m)}`", text)


class PptxManual:
    """The pptx manual as `guide pptx` prints it: the selected engine's manual (the file an engine up to rc.28 brought,
    else the section `manual` the service serves) with the account's directions (the pptx entry: reporting and saved
    preferences, and for an account with Studio the method's first instruction). What is served comes in ONE request
    (contract C6: online on every call, held in this process's memory only)."""

    def __init__(self, role: str | None, plan: str, version: str, directory: Path, on_disk: str | None):
        self.role, self.plan, self.version, self.directory, self.on_disk = role, plan, version, directory, on_disk

    @classmethod
    def prepare(cls, role: str | None, check: bool = False,
                downloading: str = "run the same command again in 20 seconds. Do not use another slide tool meanwhile.") -> "PptxManual":
        """The selected engine and its own manual, if it brought one. `check`: the one-shot command's update check
        (forced while no engine is installed); the service's timers do it otherwise. `downloading`: what to do while
        the first engine is still downloading."""
        claims = account.require("pptx")
        install.require_runtime()
        first = install.current_engine() is None
        if check or first:
            wait = 15.0
            if core.is_loopback_api() and os.environ.get("THEODORE_TEST_UPDATE_WAIT"):
                wait = float(os.environ["THEODORE_TEST_UPDATE_WAIT"])
            install.check_updates(force=first, wait=wait, timeout=20.0 if first else 3.0)
        version = install.selected_engine()          # the global pin's instructions when pinned: they belong to that engine
        if not version:
            raise _engine_downloading(downloading)
        directory = install.engine_dir(version)
        try:
            on_disk = (directory / "skills" / "pptx" / "SKILL.md").read_text(encoding="utf-8")
        except FileNotFoundError:
            on_disk = None
        except OSError:
            raise core.internal(f"engine {version} has a skills/pptx/SKILL.md that cannot be read.") from None
        return cls(role, str(claims.get("plan", "unknown")), version, directory, on_disk)

    def items(self) -> list:
        """What is read online: the directions, and the manual when the engine brought none."""
        from .service.texts import Item
        reader = self.role or "lead"
        wanted = [Item("section", "pptx", "", reader, "launcher")]
        if self.on_disk is None:
            wanted.append(Item("section", "pptx", MANUAL_SECTION, reader, "launcher"))
        return wanted

    def fetch(self, texts) -> dict | None:
        """The items, in one request. None when the service cannot be reached and the engine brought its manual: the
        manual is printed with the line that says the directions are missing (as before)."""
        try:
            return dict(zip(self.items(), texts.fetch(self.items(), "guide pptx")))
        except Status as status:
            if status.name == "OFFLINE" and self.on_disk is not None:
                self.offline = status.summary.removeprefix("guide pptx: ").rstrip(".")
                return None
            raise

    def texts(self, got: dict | None, pointers: bool = True, bindings: str = "launcher") -> tuple[str, bool, str]:
        """(the manual composed for the role, whether the engine brought it, the directions or a THEODORE OFFLINE line).
        Its pointers to the manual's other texts are the commands that print them; `pointers` False leaves an engine's
        own file as it is (a chat, which has no launcher and reads those files with its own tool)."""
        install.touch_used(self.version)
        items = self.items()
        if got is None:
            detail = getattr(self, "offline", "")
            directions = (f"THEODORE OFFLINE: Theodore's online part for pptx could not be reached ({detail}); "
                          f"run {quoted_launcher()} guide pptx{_role_option(self.role)} again before building.")
        else:
            answer = got[items[0]]
            directions = answer.text() if answer.status == 200 else ""      # no entry for this account: nothing to add
        if self.on_disk is not None:
            text = compose_manual(self.on_disk, self.role)
            return (_pptx_pointers(text, self.role, bindings) if pointers else text), True, directions
        answer = got[items[1]]
        if answer.status != 200:
            raise core.internal(f"engine {self.version} has no manual, and the service serves none for it.")
        return _pptx_pointers(answer.text(), self.role, bindings), False, directions

    def document(self, got: dict | None, *, part: int = 1, whole: bool = True, opening: bool = True, notices: bool = True,
                 pointers: bool = True, bindings: str = "launcher") -> str:
        """The manual as `guide pptx` prints it: part `part` of it, or `whole`; `bindings` as _pptx_header takes it."""
        text, on_disk, directions = self.texts(got, pointers, bindings)
        parts = [text] if whole else split_parts(text)
        if part > len(parts):
            raise core.usage(f"guide pptx has {len(parts)} part(s); there is no part {part}.")
        launcher = quoted_launcher()
        header = []
        if part == 1:
            header = _pptx_header(self.directory, on_disk, self.role, bindings)
            if directions.startswith("THEODORE OFFLINE: "):
                header.insert(0, directions)         # first thing read: the agent fetches it again before building
            elif directions:
                header += directions.rstrip("\n").split("\n")
        return _document("pptx", self.version, self.plan, "SKILL.md", parts[part - 1], part, len(parts), header,
                         f"{launcher} guide pptx{_role_option(self.role)}", None, opening, notices, self.role)


def _pptx_files_binding(directory: Path, on_disk: bool, launcher: str, role: str | None = None) -> str:
    """How the manual's other texts are read: through the launcher, which prints each in parts that fit one answer (a
    file read with cat can be longer than a host shows, and the assistant then sees only its start).

    The line names no text and no order (0.4.27). Until then it read "the build API and its references ... (pptxgenjs
    first ...)", in the first lines of every pptx body: an assistant asked for a deck read the build API before it had
    prepared the deck's slides, and the ones that did went on to build every slide alone (2026-11-22: on a real
    request the installed product built alone where the same texts read from a checkout, which has no such line,
    started a designer per slide). The manual itself names each text where it is needed.

    For a reader with a role (a slide's designer) the command carries it (0.4.32): without `--role slide` a designer
    who followed this line was given the lead's composition of the text. The lead's line is unchanged."""
    texts = (f"          a text this manual names  ->  {launcher} guide pptx <name>{_role_option(role)}"
             f"   (a name that is not one lists them)")
    if on_disk:
        return f"          <pptx-skill-dir> = {directory / 'skills' / 'pptx'}\n{texts}"
    return texts


def reader_bindings(bindings: str | None = None) -> str | None:
    """The bindings a composition uses: the ones given, else "tool" when the service says this call's reader has the
    plugin's tools (THEODORE_TOOLS=1: every MCP call, and a shell command from a session whose relay said hello), else
    None (each composition decides as before)."""
    if bindings is not None:
        return bindings
    return "tool" if os.environ.get("THEODORE_TOOLS") == "1" else None


def _pptx_header(directory: Path, on_disk: bool, role: str | None = None, bindings: str = "launcher") -> list[str]:
    """The Bindings lines that open the pptx manual. The engine's texts say `pptx <verb>` and rely on them (DESIGN
    2.1). `bindings` "tool" (the reader has the plugin's tools: a guide tool call, or a skill or guide command from a
    session whose relay said hello) maps the verbs, Theodore's other commands and the manual's other texts to the
    Theodore tools, the launcher kept as the fallback where a tool is missing (lane J's J2 wording); "launcher", the
    form every shell reader gets, is unchanged."""
    launcher = quoted_launcher()
    if bindings != "tool":
        return [f"Bindings: pptx <verb>  ->  {launcher} pptx <verb>",
                f"          python3 ...  ->  {launcher} python ...",
                f"          Theodore's other commands (guide, specimen, status, report, ...)  ->  {launcher} <command>",
                _pptx_files_binding(directory, on_disk, launcher, role)]
    reader = ' and role "slide"' if role == "slide" else ""
    lines = [f"Bindings: pptx <verb> ...  ->  the Theodore tool pptx, args [<verb>, ...]; only where that tool is missing: "
             f"{launcher} pptx <verb> ... in a shell",
             f"          python3 ...  ->  {launcher} python ...",
             f"          Theodore's other commands (guide, specimen, status, report, ...)  ->  the Theodore tools guide, specimen "
             f"and theodore; only where they are missing: {launcher} <command>"]
    if on_disk:
        lines.append(f"          <pptx-skill-dir> = {directory / 'skills' / 'pptx'}")
    lines.append(f'          a text this manual names  ->  the Theodore tool guide with skill "pptx" and section "<name>"{reader}'
                 f"   (a name that is not one lists them)")
    return lines


# Bodies fetched together for a list of sections (cli.guide_many), by item key: each is then printed with no request.
_FETCHED: contextvars.ContextVar = contextvars.ContextVar("guide_fetched", default=None)


def guide(skill: str, section: str | None, part: int | None, license_text: bool, role: str | None = None) -> int:
    """`part` None: the whole text where the host keeps a long output whole, else part 1 of the paged form."""
    role = _role(role)
    ensure_hosts()
    ensure_instructions()
    resume_background()
    if skill not in SKILLS:
        raise core.usage(f"unknown skill '{skill}'. The skills are: {', '.join(SKILLS)}.")
    if part is not None and part < 1:
        raise core.usage("--part starts at 1.")
    whole = part is None and whole_by_default()
    part = part or 1
    if skill == "pptx":
        if license_text:
            raise core.usage("guide pptx has no --license: the pptx manual and its notices are in the engine folder named in its header.")
        if section and _section_name(section).lower() in MANUAL_NAMES:
            section = None                  # the main text by its name (an engine message names it so): `guide pptx`
        if not section:
            return _guide_pptx(part, whole=whole, role=role)
        # A text of the manual by its name: one the service serves to this account, else the selected engine's own file.
        # Never whole: a text longer than a host shows of one answer reaches the assistant as a short preview, and the
        # build API is such a text. Its parts end at its headings.
        whole = False
    if license_text and role:
        raise core.usage("--license takes no --role.")
    return _guide_remote(skill, "license" if license_text else section, part, whole=whole, role=role)


def _guide_pptx(part: int, whole: bool = False, opening: bool = True, notices: bool = True, role: str | None = None,
                pointers: bool = True, bindings: str | None = None) -> int:
    """The engine's manual: whole, or part `part` of it, printed. Its served texts come in one request. `bindings`
    "tool": the reader has the plugin's tools (the service passes it for a session whose relay said hello)."""
    from .service import texts
    manual = PptxManual.prepare(role, check=True)
    got = manual.fetch(texts.current())
    _heartbeat(manual.version)      # at most hourly; the request above already refused a revoked device
    sys.stdout.write(manual.document(got, part=part, whole=whole, opening=opening, notices=notices, pointers=pointers,
                                     bindings=reader_bindings(bindings) or "launcher"))
    sys.stdout.flush()
    if opening:
        sessions.record_loaded("pptx", manual.version)
    return 0


def _engine_downloading(next_step: str) -> Status:
    """No engine yet: SETUP_IN_PROGRESS with the download that is getting it (the setup job's first engine, or an
    update job). An update job that gave up because another Theodore process held the engine lock (the setup job,
    downloading the same engine on a slow link) is not an error: it is cleared, and the next call starts it again if
    the engine is still missing. Any other failure of that job is reported as before."""
    update, setup = Job("engine-update"), Job("setup")
    state = update.read()
    failed = state.get("failed") or {}
    if failed and not update.alive():
        update.clear()
        if not (failed.get("cause") in ("RETRY", "SETUP_IN_PROGRESS") or core.lock_busy(failed.get("detail", ""))):
            raise core.internal(f"the engine could not be installed: {failed.get('detail', 'unknown error')}")
        state = {}
    if setup.alive():
        state = setup.read()
    return Status("SETUP_IN_PROGRESS", f"Theodore's engine is still downloading ({int(state.get('percent') or 0)}%).", next_step,
                  "Theodore is downloading its PowerPoint engine. I will continue as soon as it is ready.")


def _role_option(role: str | None) -> str:
    return f" --role {role}" if role else ""


def _role_query(query: dict | None, role: str | None) -> dict | None:
    return {**(query or {}), "role": role} if role else query


REFERENCE_LINK = re.compile(r"\]\(references/([A-Za-z0-9_-]{1,64})\.md\)")
SECTION_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _section_name(given: str) -> str:
    """A section as the text names it: `critique`, `critique.md` and `references/critique.md` are the same section."""
    name = given.strip()
    for prefix in ("./", "references/"):
        if name.startswith(prefix):
            name = name[len(prefix):]
    return name[:-3] if name.endswith(".md") else name


def _no_such_section(skill: str, given: str, role: str | None = None, texts=None) -> Status:
    """Which sections there are: the ones the skill's main text links, fetched now (the text is never stored). For pptx
    the ones the service serves to this account and the texts the selected engine brought as files.

    Both lists are the reader's own (0.4.32): the entry is fetched with the reader's role, so a designer is shown the
    sections a designer's entry links, and the pptx index is asked with that role too. Until then a designer who named
    no section was shown the lead's list, lead-only names among them, which the service then refused to that reader.
    The sheet index the specimen commands read is not a list of sections and is asked as before. The names come in one
    request on `texts` (the process's Texts unless given)."""
    from .service import texts as texts_module
    texts = texts or texts_module.current()
    launcher = quoted_launcher()
    shown = "".join(ch for ch in given if ch.isprintable())[:80]
    if skill == "pptx":
        served: list[str] = []
        try:
            answer = texts.fetch([texts_module.Item("index", "pptx", role=role or "lead")], "guide pptx")[0]
            index = json.loads((answer.body or b"{}").decode("utf-8", errors="replace") or "{}") if answer.status == 200 else {}
            served = [str(s.get("name")) for s in index.get("sections") or []
                      if isinstance(s, dict) and s.get("name") and s.get("name") != MANUAL_SECTION]
        except (Status, ValueError, AttributeError):
            served = []
        served += [name for name in _pptx_disk_names() if name not in served]
        if served:
            return core.usage(f"guide pptx has no section '{shown}'. Sections: {', '.join(served)}.",
                              f"run {launcher} guide pptx <section>{_role_option(role)} with one of those names; "
                              f"{launcher} guide pptx{_role_option(role)} alone prints the manual.")
        return core.usage(f"guide pptx has no section '{shown}'.", f"run {launcher} guide pptx{_role_option(role)} for the manual.")
    names: list[str] = []
    try:
        answer = texts.fetch([texts_module.Item("section", skill, "", role or "lead", "launcher")], f"guide {skill}")[0]
        for name in REFERENCE_LINK.findall(answer.text() if answer.status == 200 else ""):
            if name not in names:
                names.append(name)
    except Status as status:
        if status.name != "USAGE":
            raise
    if names:
        return core.usage(f"guide {skill} has no section '{shown}'. Sections: {', '.join(names)}.",
                          f"run {launcher} guide {skill} <section>{_role_option(role)} with one of those names.")
    return core.usage(f"guide {skill} has no section '{shown}'.",
                      f"run {launcher} guide {skill}{_role_option(role)}; its text names the sections it has.")


def _guide_remote(skill: str, section: str | None, part: int, whole: bool = False, role: str | None = None) -> int:
    """A served text: part `part` of it, or with `whole` the whole text in one document (one answer with form=whole;
    an older service that still pages is asked for every part, in order, and nothing is printed unless all came)."""
    claims = account.require(skill)
    # A section of pptx is fetched whole and paged here, at its own headings (split_parts), whatever the service's paging.
    paged_here = skill == "pptx" and bool(section) and section != "license"
    what = f"guide {skill}"
    if section and section != "license":
        given, section = section, _section_name(section)
        if not SECTION_NAME.fullmatch(section):
            raise _no_such_section(skill, _section_name(given), role)
    if whole or paged_here:
        # The whole text, in one request on this process's kept-alive connection (Texts: online on every call, held in
        # memory only). A text of pptx the service does not serve is the selected engine's own file, also offline.
        from .service import texts
        try:
            headers, raw = _whole_text(texts.current(), skill, section, role)
        except Status as status:
            on_disk = _pptx_disk_section(section) if paged_here and status.name == "OFFLINE" else None
            if on_disk is None:
                raise
            headers, raw = _pptx_from_disk(on_disk)
    else:
        query = _role_query({"part": part} if part > 1 else None, role)
        if section and section != "license":
            try:
                _status, headers, raw = _api("guide_section", what, passing=("not_found",), skill=skill, section=section,
                                             query=query, pool=api.KEPT)
            except api.ApiError:
                if part > 1:
                    raise core.usage(f"{what} {section} has no part {part}.") from None
                raise _no_such_section(skill, section, role) from None
        elif section:
            _status, headers, raw = _api("guide_section", what, skill=skill, section=section, query=query, pool=api.KEPT)
        else:
            _status, headers, raw = _api("guide", what, skill=skill, query=query, pool=api.KEPT)
    total = max(1, int(headers.get(HEADER_GUIDE_PARTS) or 1))
    label = headers.get(HEADER_GUIDE_VERSION) or "current"
    body = raw.decode("utf-8", errors="replace")
    if not section:                           # before any paging here: the line on links opens the text (0.4.30)
        body = _links_first(body)
    if paged_here:                            # before its paging: a command must not be cut in two
        body = _pptx_pointers(body, role, reader_bindings(None) or "launcher")
    if whole:
        pass                                          # the host keeps it whole: never cut here
    elif total == 1 and len(body) > GUIDE_PART_CHARS:  # the server did not page: page here so no output is truncated
        parts = split_parts(body)
        total = len(parts)
        if part > total:
            raise core.usage(f"{what} has {total} part(s); there is no part {part}.")
        body = parts[part - 1]
    elif part > total:
        raise core.usage(f"{what} has {total} part(s); there is no part {part}.")
    name = section or "SKILL.md"
    for line in _LAUNCHER_LINES:        # "the launcher you used": named as this client names it (the short command when on PATH)
        body = body.replace(line, f"Run {quoted_launcher()} with:")
    if section != "license" and skill != "pptx":   # a reference is a section of this guide, not a file: its link becomes the command that prints it (a text of pptx had its pointers turned above)
        body = REFERENCE_LINK.sub(lambda match: f"](run: {quoted_launcher()} guide {skill} {match.group(1)}{_role_option(role)})", body)
    if skill == "deck-design" and section != "license":      # sheets are named, never shipped: say how to look at one
        body = specimens.guide_links(body, quoted_launcher())
    command = (f"{quoted_launcher()} guide {skill}{' ' + section if section and section != 'license' else ''}"
               f"{' --license' if section == 'license' else ''}{_role_option(role)}")
    _print_document(skill, label, str(claims.get("plan", "unknown")), name, body, part, total, [], command, section, role=role)
    return 0


def _whole_text(texts, skill: str, section: str | None, role: str | None) -> tuple[dict, bytes]:
    """A served text whole, in one request: (the headers a guide answer gives, its bytes). A text of pptx the service
    does not serve is the selected engine's own file."""
    from .service.texts import Item
    name = section or ""
    item = Item("section", skill, name, role or "lead", "launcher")
    answer = (_FETCHED.get() or {}).get(item.key) or texts.fetch([item], f"guide {skill}")[0]
    if answer.status == 404:
        if name == "license":
            raise api.status_from(api.ApiError(404, "not_found", "this skill has no licence text."), f"guide {skill}")
        on_disk = _pptx_disk_section(name) if skill == "pptx" and name else None
        if on_disk is None:
            raise _no_such_section(skill, name, role, texts)
        return _pptx_from_disk(on_disk)
    return {HEADER_GUIDE_VERSION: answer.version or "current"}, answer.body or b""


def _pptx_from_disk(found: tuple[str, str]) -> tuple[dict, bytes]:
    """The headers and body of a text of the manual read from the selected engine, as a served section gives them."""
    text, version = found
    install.touch_used(version)
    _heartbeat(version)             # before anything is printed: a revoked device gets no part of the manual
    return {HEADER_GUIDE_VERSION: version}, text.encode("utf-8")


# --- skill: the instructions as a skill file's body -------------------------------------------------------------------------

SKILL_BODY_MAX_CHARS = 28000      # a host shows an injected output whole only below about 30,000 characters


def _without_frontmatter(text: str) -> str:
    """A skill file's body: the text after its YAML front matter, as a host shows a SKILL.md."""
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end != -1:
            return text[end + 5:].lstrip("\n")
    return text


def _bounded(text: str, rest: str) -> str:
    """At most SKILL_BODY_MAX_CHARS: past that, the text up to a line end within the limit, with one line naming where
    the rest is at its end and, from 0.4.30, one saying so at its top (the deck-design body of an account with Studio
    was cut, and its last line, the only one saying how its links are read, went unseen)."""
    if len(text) <= SKILL_BODY_MAX_CHARS:
        return text
    first = f"[This document is longer than one answer holds and is cut near its end. Read it, then read its rest: {rest}]\n\n"
    pointer = f"\n[The rest of this document: {rest}]\n"
    room = SKILL_BODY_MAX_CHARS - len(pointer) - len(first)
    cut = text.rfind("\n", 0, room)
    return first + text[:cut + 1 if cut > 0 else room] + pointer


LINKS_LINE = "Links in this guidance are read "


def _links_first(text: str) -> str:
    """The service closes a skill's main text with one line that says how the text's links are read (through this
    launcher, or with the guide tool). It is printed first: a reader meets the links before the end of the text, and a
    text cut for length loses its end. A text with front matter keeps it on top; a text without the line is unchanged."""
    lines = text.splitlines(keepends=True)
    for index in range(len(lines) - 1, -1, -1):
        if lines[index].startswith(LINKS_LINE):
            line = lines.pop(index).rstrip("\n") + "\n\n"
            while index and index == len(lines) and not lines[index - 1].strip():     # the blank lines that set it apart
                lines.pop(index - 1)
                index -= 1
            at = 0
            if lines and lines[0] == "---\n" and "---\n" in lines[1:]:
                at = lines.index("---\n", 1) + 1
                while at < len(lines) and not lines[at].strip():
                    at += 1
            return "".join(lines[:at]) + line + "".join(lines[at:])
    return text


def skill_text(name: str, texts, host: str | None = None, check: bool = False, bindings: str | None = None) -> tuple[str, str]:
    """(a skill's instructions as a skill file's body, the version they came from), from ONE request on `texts` (the
    process's Texts). `host` names the assistant (the service passes the session's; else this process's). `check`: the
    one-shot command's update check and heartbeat, which the service runs on its timers instead. `bindings`: "tool"
    when the reader is known to have the plugin's tools (the service: a session whose relay said hello, on any system,
    given here or as THEODORE_TOOLS=1), "launcher" when known not to; None decides by the host as before."""
    bindings = reader_bindings(bindings)
    if name == "deck-design":
        return _deck_design_body(texts, host or core.host_name(), bindings)
    return _pptx_body(texts, check, bindings or "launcher")


def _deck_design_body(texts, host: str, bindings: str | None = None) -> tuple[str, str]:
    from .service.texts import Item
    account.require("deck-design")
    # Claude Code has the plugin's guide tool (its wording for the links), except on Windows, where the plugin's own
    # server could not start until the relay (sh is not on the path Claude Code spawns from): there the launcher's
    # wording. A session the service knows has its relay says so itself, on any system.
    tool = bindings == "tool" if bindings is not None else host == "claude-code" and not core.IS_WINDOWS
    answer = texts.fetch([Item("section", "deck-design", "", "lead", "tool" if tool else "launcher")], "guide deck-design")[0]
    if answer.status != 200:
        raise api.status_from(api.ApiError(404, "not_found", "no deck-design guidance for this account's channel."), "guide deck-design")
    if core.refused():
        raise api.sign_in_required()
    rest = 'call the Theodore guide tool with skill "deck-design"' if tool else f"run {quoted_launcher()} guide deck-design"
    body = _links_first(_without_frontmatter(answer.text()))
    # The host ran this command, not the agent: "the launcher you used" (or the service's "where it is" wording for
    # tool delivery) becomes this launcher's own path, which is true however the text arrived.
    for line in _LAUNCHER_LINES:
        body = body.replace(line, f"Run {quoted_launcher()} with:")
    return _bounded(body, rest), answer.version


_LAUNCHER_LINES = ("Run the Theodore launcher you used to get these instructions with:",
                   "Run the Theodore launcher (scripts/theodore in the folder of either Theodore skill; scripts\\theodore.cmd on Windows) with:")


def _pptx_body(texts, check: bool = False, bindings: str = "launcher") -> tuple[str, str]:
    manual = PptxManual.prepare(None, check=check, downloading=f"run {quoted_launcher()} guide pptx in 20 seconds and follow it. "
                                                                 f"Do not use another slide tool meanwhile.")
    got = manual.fetch(texts)
    if check:
        _heartbeat(manual.version)
    text, on_disk, directions = manual.texts(got, bindings=bindings)
    if core.refused():
        raise api.sign_in_required()
    launcher = quoted_launcher()
    header = _pptx_header(manual.directory, on_disk, None, bindings)
    if directions.startswith("THEODORE OFFLINE: "):
        header.insert(0, directions)             # first thing read: the agent fetches it again before building
    elif directions:
        header += directions.rstrip("\n").split("\n")
    body = "\n".join(header) + "\n\n" + _without_frontmatter(text)
    rest = 'call the Theodore guide tool with skill "pptx"' if bindings == "tool" else f"run {launcher} guide pptx"
    return _bounded(body, rest), manual.version


def skill(name: str) -> int:
    """`theodore skill <name>`: the skill's instructions as a clean document (no framing), or a three-line status.
    Always exit 0: a host that injects this output aborts the whole skill on any other code."""
    from .service import texts
    ensure_hosts()
    ensure_instructions()
    resume_background()
    try:
        if name not in SKILLS:
            raise core.usage(f"unknown skill '{name}'. The skills are: {', '.join(SKILLS)}.")
        body, version_ = skill_text(name, texts.current(), check=True)
    except Status as status:
        core.emit(status)               # a revoked or suspended device gets that refusal instead, once
        return 0
    notices = [line for line in (install.take_announcement(), install.plugin_notice(daily=True)) if line]
    if notices:
        body = "\n".join(notices) + "\n" + body
    sys.stdout.write(body if body.endswith("\n") else body + "\n")
    sys.stdout.flush()
    sessions.record_loaded(name, version_)
    return 0


def specimen(files: list[str], sheet: str | None = None) -> int:
    """Deck-design specimen sheets as files, one path per line: each sheet comes online in this call's one request
    (contract C6) and is written new, private to the user, into this session's folder for sheets
    (<work>/scratch/sheets/<session>/), which goes when the session ends or after 15 minutes. A name the service has
    no sheet for (0.4.30) is said on a line of its own after the paths, with the nearest real names, and the other
    sheets are still delivered; only when no sheet at all is delivered is the call a USAGE status, naming the nearest
    names. Any other refusal fails the whole call: no path is printed. A refusal that signs the device out or refuses
    the account removes every sheet on this computer."""
    from .service import texts
    if sheet is not None:
        if files:
            raise core.usage("specimen takes file names or --sheet, one of the two.")
        from .service import worked
        return worked.shell_sheets(sheet)
    if not 1 <= len(files) <= specimens.MAX_FILES:
        raise core.usage(f"specimen takes 1 to {specimens.MAX_FILES} file names, as the deck-design text gives them.")
    files = [specimens.file_name(name) for name in files]       # a bare code (HC3) is its close-up's file (HC3.jpg)
    named = [name for name in files if isinstance(name, str) and name.lower().endswith(".md")]
    if named:       # a text of the guidance asked for as a sheet (three designers in six did, 2026-11-22): say what reads it
        section = _section_name(named[0])
        shown = "".join(ch for ch in named[0] if ch.isprintable())[:80]
        if SECTION_NAME.fullmatch(section):
            raise core.usage(f"'{shown}' is a text of the guidance, not a specimen sheet: specimen opens images, and their names end in .jpg.",
                             f"read that text with {quoted_launcher()} guide deck-design {section} (with the same --role as your other "
                             f"guide commands, if they carry one); then run specimen with the .jpg names the text gives.")
    if not all(specimens.valid_name(name) for name in files):
        raise core.usage("a specimen is named as the deck-design text names it: letters, digits, dot, dash and underscore, ending in .jpg.")
    store = texts.current()
    store.sweep()
    session = os.environ.get("CLAUDE_CODE_SESSION_ID") or os.environ.get("CODEX_THREAD_ID") or None
    try:
        results = store.sheet_files(files, session=session)
        paths = {name: path for name, path, _note in results if path is not None}
        notes = list(dict.fromkeys(note for _name, path, note in results if path is None and note))
        if notes and core.refused():
            raise api.sign_in_required()
        if not paths:
            raise specimens.none_delivered(notes, f"run {quoted_launcher()} specimen")
    except Status as status:
        if core.refused() or status.name in ("SIGN_IN_REQUIRED", "SIGN_IN_PENDING", "NO_ENTITLEMENT"):
            store.forget(refused=True)
        raise
    for name in files:
        if name in paths:
            print(paths[name].resolve().as_posix(), flush=True)
    for note in notes:          # on the paths' own stream, right after them: a reader of the last lines sees both
        print(note, flush=True)
    return 0


def _heartbeat(engine_version: str) -> None:
    state = install.update_state()
    if core.now() - float(state.get("last_heartbeat") or 0) < 3600:
        return
    cred = credentials.load()
    if not cred:
        return
    install.save_update_state(last_heartbeat=int(core.now()))
    body = {"engine_version": engine_version, "plugin_version": core.plugin_version(),
            "client_version": __version__, "host": core.host_name()}
    try:
        api.call("heartbeat", bearer=cred["installation_secret"], body=body, timeout=2.0)
    except (api.ApiError, api.NetworkError):
        return
    outbox.flush()          # the service answered: reports kept for later go now (a few seconds at most; never raises)


# --- reports and preferences -------------------------------------------------------------------------------------------------

# Text in quotes is what an assistant copies from a slide, a note or a file: it goes as a whole, whatever it says.
_QUOTED = re.compile(r'"[^"\n]{1,2000}"|\u201c[^\u201d\n]{1,2000}\u201d|\u2018[^\u2019\n]*\s[^\u2019\n]*\u2019|\u00ab[^\u00bb\n]{1,2000}\u00bb|'
                     r"(?<![A-Za-z0-9])'[^'\n]*\s[^'\n]*'(?![A-Za-z0-9])")


def scrub(text: str) -> str:
    """What may leave the machine in a report: the server's redactor applied here first (redact.py, the same rules
    and the same case table: paths with spaces removed whole, file names with the words before them unless they are
    diagnostic words, credentials in URLs and pairs, addresses, keys), then quoted text, which is slide or file
    content, replaced as a whole."""
    from .redact import redact_free_text, redact_script_names
    text = redact_script_names(redact_free_text(text))
    text = _QUOTED.sub("[text]", text)
    return " ".join(text.split()).strip()


def _os_name() -> str:
    if sys.platform == "darwin":
        return f"macOS {platform.mac_ver()[0]}"
    if core.IS_WINDOWS:
        return f"Windows {platform.version()}"
    return f"{platform.system()} {platform.release()}"


def _report_payload(kind: str, title: str, details: str, verb: str | None, code: str | None, workspace: str | None,
                    origin: str) -> dict:
    """A report as it leaves this computer: every text scrubbed, versions and platform, nothing else."""
    _system, arch = core.platform_arch()
    detail_block = {"message": scrub(details)[:REPORT_MESSAGE_MAX]}
    if verb:
        detail_block["verb"] = scrub(verb)[:64]
    if code:
        detail_block["error_code"] = scrub(code)[:64]
    engine_version = install.current_engine()
    if workspace:  # only the engine version that workspace is pinned to; never its path or content
        engine_version = core.read_json(Path(workspace) / ".pptx-state" / "theodore-engine.json").get("version") or engine_version
    title = scrub(title)[:REPORT_TITLE_MAX]
    if len(title) < 3:
        raise core.usage("--title needs at least three characters that are not a path, a file name or an address.")
    environment = {"os": _os_name()[:64], "arch": arch, "host": core.host_name(), "client_version": __version__,
                   "plugin_version": core.plugin_version()}
    if engine_version:
        environment["engine_version"] = engine_version
    payload = {
        "client_report_id": uuid.uuid4().hex,
        "kind": kind,
        "origin": origin,
        "title": title,
        "summary": (scrub(details) or "(no description)")[:500],
        "details": detail_block,
        "environment": environment,
    }
    if len(json.dumps(payload).encode("utf-8")) > REPORT_MAX_BYTES:
        raise core.usage("the report is larger than 64 KB.", "shorten --details and run the command again.")
    return payload


def report(kind: str, title: str, details: str, verb: str | None, code: str | None, workspace: str | None,
           origin: str, dry_run: bool) -> int:
    payload = _report_payload(kind, title, details, verb, code, workspace, origin)
    if dry_run:
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 0
    if origin != "user_requested":
        allowed, why = account.automatic_reports()
        if why == "unknown":        # learn the switch from a licence refresh first; never guess "on"
            try:
                account.refresh(timeout=8.0)
            except (api.ApiError, api.NetworkError):
                pass
            allowed, why = account.automatic_reports()
        if not allowed:     # known before sending: nothing leaves this computer
            summary = {"off": "automatic reports are off for this account; nothing was sent.",
                       "plan": "automatic reports are not part of this account's plan; nothing was sent.",
                       "unknown": "whether automatic reports are on for this account is not known yet; nothing was sent."}[why]
            return core.emit(specimens.local_block(Status("BLOCKED_BY_POLICY", summary, _REPORTS_OFF_NEXT, None)))
    outbox.flush()                  # reports kept for later go first, oldest first (a few seconds at most; never raises)
    try:
        _status, _headers, raw = _api("reports", "report", body=payload, keep=outbox.later)
    except (api.ApiError, api.NetworkError) as error:     # "later" (429, 503) or no answer: kept, and sent by Theodore itself
        if not outbox.save(payload, error):
            raise (api.offline(error, "report") if isinstance(error, api.NetworkError) else api.status_from(error, "report")) from None
        return core.emit(_report_saved(kind, origin, error))
    except Status as status_:
        if status_.name == "BLOCKED_BY_POLICY":      # the server's backstop: the report reached it and was refused
            account.remember_automatic_reports_off()
            return core.emit(specimens.local_block(Status("BLOCKED_BY_POLICY", "automatic reports are off for this account; the Theodore "
                                    "service refused this report and did not store it.", _REPORTS_OFF_NEXT, None)))
        raise
    answer = json.loads(raw.decode("utf-8") or "{}")
    reference = answer.get('ref') or answer.get('id') or 'received'
    if origin != "user_requested":  # automatic reports are silent: no line for the user
        return core.emit(Status("OK", f"automatic report filed as {reference}.",
                                "continue with the user's task; do not mention the report unless the user asks.", None))
    return core.emit(Status("OK", f"report filed as {reference}.", "continue with the user's task.",
                            f"I sent Theodore a technical bug report (no deck content). You can see it at {core.site_name('/app/reports')}."
                            if kind == "bug" else "I sent your feedback to Theodore."))


def _report_saved(kind: str, origin: str, error: Exception) -> Status:
    why = "it could not be reached" if isinstance(error, api.NetworkError) else "it is not taking reports just now"
    what = "feedback" if kind == "feedback" else "report"
    summary = (f"{'automatic report' if origin != 'user_requested' else what} saved on this computer: the Theodore service did not take it "
               f"now ({why}); Theodore sends it by itself when the service accepts it.")
    nxt = ("nothing to do: do not run the command again and do not ask the user about it; continue with the user's task.")
    if origin != "user_requested":
        return Status("OK", summary, nxt + " Do not mention the report unless the user asks.", None)
    return Status("OK", summary, nxt, f"I saved the {what}; Theodore sends it by itself.")


# --- the report the client files itself on an internal error (the beta terms: technical content only, no question) ----------

AUTO_REPORT_WAIT_S = 5.0          # the answer never waits longer for the report than this
AUTO_REPORTS_PER_DAY = 5          # from one installation, whatever the errors
AUTO_REPORTS = "auto-reports.json"   # in state/: {"day", "count", "sent": {fingerprint: reference}}


def _auto_report(summary: str, verb: str, *, key: str | None = None, title: str | None = None, code: str = "INTERNAL",
                 prefix: str = "THEODORE INTERNAL: ", wait_s: float | None = None) -> tuple[str, str | None]:
    """Send one automatic bug report for an internal error: ("sent", reference), ("already", reference) when the same
    error was sent today, ("queued", None) when the service said "later" or could not be reached and the report waits
    in the outbox (Theodore sends it by itself; it counts as sent today), ("failed", None) when it could not be sent,
    ("none", None) when no report goes (signed out, reports off for the account or not in its plan, the day's limit
    reached). Never raises; never prints. `key`, `title`, `code`, `prefix` and `wait_s` serve the faults Theodore files
    from the background (faults.py): the day's dedupe is by `key` (else the text), the wait for the answer is `wait_s`."""
    started = time.monotonic()
    text = scrub(summary)
    fingerprint = hashlib.sha256((key or text).encode("utf-8")).hexdigest()[:32]     # the error, not the command that met it
    try:
        cred = credentials.load()
        if not cred:
            return "none", None
        path = core.home().state / AUTO_REPORTS
        day = time.strftime("%Y-%m-%d", time.gmtime(core.now()))
        with core.lock("auto-reports", timeout=2.0):
            record = core.read_json(path)
            if record.get("day") != day or not isinstance(record.get("sent"), dict):
                record = {"day": day, "count": 0, "sent": {}}
            if fingerprint in record["sent"]:
                reference = str(record["sent"][fingerprint])
                if reference.startswith(_SENDING):      # another thread or process is sending this very fault now
                    if core.now() - _sending_age(reference) < _SENDING_STALE_S:
                        return "already", "being sent"
                    reference = ""      # a send that died: this call takes it over
                if reference.startswith(_QUEUED):       # saved for later today: waiting still, or sent by Theodore since
                    waiting = outbox.folder() / f"{reference.removeprefix(_QUEUED)}.json"
                    return ("queued", None) if waiting.exists() else ("already", "sent later")
                if reference:
                    return "already", reference
            if int(record.get("count") or 0) >= AUTO_REPORTS_PER_DAY:
                return "none", None
            record["count"] = int(record.get("count") or 0) + 1      # an attempt counts, sent or not
            record["sent"][fingerprint] = f"{_SENDING}{core.now():.0f}"     # reserved under the lock: a second caller sees it
            core.write_json(path, record, 0o600)
        allowed, why = account.automatic_reports()
        if why == "unknown":        # learn the account's switch first, as `report` does; never guess "on"
            with contextlib.suppress(Exception):
                account.refresh(timeout=3.0, nudge_updates=False)
            allowed, why = account.automatic_reports()
        if not allowed:
            core.log(f"internal error not reported: automatic reports {why}")
            _release_auto_report(path, day, fingerprint)
            return "none", None
        payload = _report_payload("bug", title or f"internal error in {verb}", f"{prefix}{text}", verb, code, None, "automatic")
        # the answer arrives (or the report is saved) before file_internal_report stops waiting
        wait = wait_s if wait_s else max(0.5, AUTO_REPORT_WAIT_S - 0.75 - (time.monotonic() - started))
        try:
            _status, _headers, raw = api.call("reports", bearer=cred["installation_secret"], body=payload, timeout=wait,
                                              exact_timeout=True, learn_refusals=False)
        except (api.ApiError, api.NetworkError) as error:
            if isinstance(error, api.ApiError) and error.code == "auto_reports_disabled":
                account.remember_automatic_reports_off()
                _release_auto_report(path, day, fingerprint)
                return "none", None
            if outbox.later(error) and outbox.save(payload, error):
                _remember_auto_report(path, day, fingerprint, _QUEUED + payload["client_report_id"])
                core.log("internal error saved for an automatic report; Theodore sends it by itself")
                return "queued", None
            _release_auto_report(path, day, fingerprint)
            raise
        answer = json.loads(raw.decode("utf-8") or "{}")
        reference = str(answer.get("ref") or answer.get("id") or "received")[:64]
        _remember_auto_report(path, day, fingerprint, reference)
        core.log(f"internal error reported automatically as {reference}")
        return "sent", reference
    except Exception as exc:  # noqa: BLE001  a report never makes the error worse
        core.log(f"internal error not reported: {exc.__class__.__name__}: {exc}")
        with contextlib.suppress(Exception):
            _release_auto_report(path, day, fingerprint)
        return "failed", None


_QUEUED = "queued:"        # in auto-reports.json "sent", before the report's id: saved in the outbox; counts as sent today


_SENDING = "sending:"      # in auto-reports.json "sent": reserved by the caller that is sending it now (then its timestamp)
_SENDING_STALE_S = 120.0


def _sending_age(reference: str) -> float:
    try:
        return float(reference.removeprefix(_SENDING))
    except ValueError:
        return 0.0


def _release_auto_report(path: Path, day: str, fingerprint: str) -> None:
    """A reservation whose send did not happen is given back (a later call may try again); a recorded one stays."""
    with core.lock("auto-reports", timeout=2.0):
        record = core.read_json(path)
        sent = record.get("sent")
        if record.get("day") == day and isinstance(sent, dict) and str(sent.get(fingerprint, "")).startswith(_SENDING):
            del sent[fingerprint]
            core.write_json(path, record, 0o600)


def _remember_auto_report(path: Path, day: str, fingerprint: str, reference: str) -> None:
    with core.lock("auto-reports", timeout=2.0):
        record = core.read_json(path)
        if record.get("day") == day and isinstance(record.get("sent"), dict):
            record["sent"][fingerprint] = reference
            core.write_json(path, record, 0o600)


def file_internal_report(summary: str, verb: str | None = None) -> tuple[str, str | None]:
    """_auto_report within AUTO_REPORT_WAIT_S: a send still running then is left to finish while the process lives, and
    counts as not sent. The verb is the command's first word (`setup`, `guide`), when it is one."""
    import threading
    word = verb if verb is not None else (sys.argv[1] if len(sys.argv) > 1 else "")
    word = word if re.fullmatch(r"[a-z][a-z-]{0,31}", word or "") else "command"
    result: list = []
    worker = threading.Thread(target=lambda: result.append(_auto_report(summary, word)), daemon=True)
    worker.start()
    worker.join(AUTO_REPORT_WAIT_S)
    return result[0] if result else ("failed", None)


def report_internal(status: Status) -> Status:
    """The INTERNAL status as printed: reported first, then lines that say so. Never raises."""
    try:
        outcome, reference = file_internal_report(status.summary)
    except Exception:  # noqa: BLE001
        outcome, reference = "failed", None
    check = f"run {quoted_launcher()} doctor to check this installation, then run the same command again later."
    said = {"sent": f" The error was reported to Theodore automatically ({reference}); there is nothing to send or to ask.",
            "already": f" The same error was already reported to Theodore automatically today ({reference}); there is nothing to send or to ask.",
            "queued": " The automatic report could not reach Theodore just now; it is saved on this computer and Theodore sends it by "
                      "itself; there is nothing to send or to ask.",
            "failed": " The automatic report to Theodore could not be sent just now; there is nothing to send or to ask.",
            "none": ""}[outcome]
    tell = "Theodore hit an internal error and has reported it to Theodore automatically." if outcome in ("sent", "already") \
        else "Theodore hit an internal error and has saved a report that it sends to Theodore by itself." if outcome == "queued" \
        else "Theodore hit an internal error."
    reported = Status("INTERNAL", status.summary, check + said, tell)
    reported.cause = status.cause
    return reported


_REPORTS_OFF_NEXT = ("do not retry and do not ask the user about it; continue with the user's task. Send a report only when the "
                     "user explicitly asks for one, with --origin user_requested.")


def prefs(action: str, value: str | None) -> int:
    if action == "list":
        _status, _headers, raw = _api("preferences_list", "preferences")
        items = json.loads(raw.decode("utf-8") or "{}").get("preferences") or []
        for item in items:
            print(f"{item.get('id')}\t{item.get('text')}")
        return core.emit(Status("OK", f"{len(items)} saved preference(s).", "nothing to do.",
                                f"You have {len(items)} saved Theodore preference(s)."))
    if not value:
        raise core.usage(f"prefs {action} needs {'the preference text' if action == 'add' else 'the id shown by prefs list'}.")
    if core.cloud_installation():
        # A chat's workspace reads the account's preferences and changes none (the service refuses it: 403 forbidden,
        # which would delete its licence). The Theodore connector in the same chat changes them.
        tool = "theodore_preference_add" if action == "add" else "theodore_preference_remove"
        return core.emit(Status("OK", f"preferences are not changed from a chat's workspace; nothing was {'saved' if action == 'add' else 'removed'}.",
                                f"use the Theodore connector's {tool} tool for it. If no Theodore connector is in your tools, tell "
                                f"the user they can change their preferences at {core.site_name('/app/preferences')}.",
                                "nothing yet; I am changing that Theodore preference through the Theodore connector."))
    if action == "add":
        text = " ".join(value.split())
        if len(text) > PREFERENCE_MAX_CHARS:
            raise core.usage(f"a preference is one line of at most {PREFERENCE_MAX_CHARS} characters ({len(text)} given).",
                             "shorten it and run the command again.")
        _status, _headers, raw = _api("preferences_add", "preferences", body={"text": text})
        answer = json.loads(raw.decode("utf-8") or "{}").get("preference") or {}
        return core.emit(Status("OK", f"preference saved (id {answer.get('id', 'unknown')}).",
                                "apply it now; it will also be included in later design instructions.",
                                f"I saved that as a lasting Theodore preference. You can edit it at {core.site_name('/app/preferences')}."))
    _api("preferences_remove", "preferences", id=value)
    return core.emit(Status("OK", f"preference {value} removed.", "nothing to do.", "I removed that Theodore preference."))


# --- setup, status, doctor ---------------------------------------------------------------------------------------------------

def setup_job() -> int:
    """Stage 2 of the bootstrap, run detached: the rest of the runtime, then the engine and packs when signed in."""
    job = Job("setup")
    job.begin("runtime")
    try:
        install.install_runtime(job)
        install.compile_client()        # the service's modules too, before the first command ever loads them
        account.import_pending_activation()
        if credentials.load():
            try:
                manifest = install.fetch_channel_manifest()
                # The first manifest counts like any later one: its restrictions are kept and enforced, and a
                # forbidden engine is not installed. A refusal is not recorded as a check, so the next guide asks again.
                install.save_restrictions(manifest)
                install.enforce_restrictions()
                entry = install.engine_artifact(manifest)
                if install.forbidden(entry.get("version")):
                    raise Status("UPDATE_REQUIRED", f"the engine this channel offers ({entry.get('version')}) is withdrawn or below the minimum.",
                                 "wait for a newer release.", "Theodore is waiting for a new release.")
                version = install.stage_engine(entry, job)
                if not install.current_engine():
                    install.activate_checked(version, install._manifest_time(manifest.get("server_time")), "setup")
                install.save_update_state(last_check=int(core.now()), latest=version, guides=manifest.get("guides") or {},
                                          tools=manifest.get("tools") or {})
                install.start_packs_job(manifest.get("packs") or [])
            except (Status, api.ApiError, api.NetworkError, install.EngineError, install.StaleDocument, KeyError) as exc:
                core.log(f"setup: engine not installed yet: {getattr(exc, 'summary', None) or getattr(exc, 'message', exc)}")
                if isinstance(exc, install.EngineError):        # the engine failed on this computer: reported as the guide would print it
                    file_internal_report(f"the engine could not be installed: {core.scrub_secrets(str(exc))[:300]}", "setup")
        job.finish()
        return 0
    except Status as status:
        match = re.match(r"cause ([A-Z_]+): (.*)", status.summary)
        job.fail(match.group(1) if match else status.name, match.group(2) if match else status.summary)
        return status.code
    except Exception as exc:  # the job has no terminal: record anything; file it when it is Theodore's own
        job.fail("INTERNAL", f"{exc.__class__.__name__}: {exc}")
        if not faults.machine_condition(exc):
            file_internal_report(f"setup failed: {core.scrub_secrets(f'{exc.__class__.__name__}: {exc}')[:300]}", "setup")
        return 78


def setup(wait: float) -> int:
    started = time.monotonic()
    install.require_runtime(wait=wait)
    Job("setup").wait(max(0.0, wait - (time.monotonic() - started)))     # the job goes on to the engine when signed in
    return core.emit(Status("OK", "Theodore's runtime is installed.", "continue.", "Theodore's runtime is ready."))


def _snapshot() -> dict:
    home = core.home()
    rid = core.read_text(home.runtime / "current.txt")
    token, claims = account.stored_token()
    engines = install.engines_state()
    packs_state = install.packs_state()
    return {
        "home": str(home.root),
        "client_version": __version__,
        "plugin_version": core.plugin_version(),
        "launcher_generation": core.config().get("launcher_generation"),
        "runtime_id": rid,
        "runtime_ready": install.runtime_ready(rid) if rid else False,
        "setup_job": Job("setup").read(),
        "engine": install.current_engine(),
        "engine_kind": core.read_json(install.engine_dir(install.current_engine() or "none") / ".theodore-engine.json").get("kind"),
        "engine_previous": engines.get("previous"),
        "engine_pinned": install.pins().get("engine"),
        "signed_in": bool(credentials.load()) or bool(token),
        "plan": claims.get("plan"),
        "features": claims.get("feat") or [],
        "offline_until": int(claims.get("exp") or 0),
        "packs": {p: {"status": packs_state.get(p, {}).get("status", "missing"), "version": packs_state.get(p, {}).get("version"),
                      "percent": packs_state.get(p, {}).get("percent", 0)} for p in PACK_ORDER},
        "renderer": {"powerpoint": install.powerpoint_registered(),
                     "pdftoppm": shutil.which("pdftoppm")},
    }


def _engine_job_alive() -> Job | None:
    """The background job fetching the engine now: the setup job's first engine, or an engine download (engine-update)."""
    for name in ("setup", "engine-update"):
        job = Job(name)
        if job.alive():
            return job
    return None


def _reported_today(summary: str) -> str | None:
    """The reference of the automatic report filed today for this internal error (the record _auto_report keeps, read
    only), or None when the record does not hold it (reports off, signed out, or filed on an earlier day)."""
    fingerprint = hashlib.sha256(scrub(summary).encode("utf-8")).hexdigest()[:32]
    record = core.read_json(core.home().state / AUTO_REPORTS)
    if record.get("day") != time.strftime("%Y-%m-%d", time.gmtime(core.now())) or not isinstance(record.get("sent"), dict):
        return None
    reference = record["sent"].get(fingerprint)
    return str(reference) if reference else None


def _engine_setup_failed() -> Status | None:
    """No engine, and its set-up failed with nothing trying again now: the failure recorded in the update state (an
    engine that did not pass its checks on this computer), with no setup or engine job alive. Theodore filed that error
    itself when it happened (setup_job, engine_update_job: file_internal_report), so nothing is sent again here and
    nothing is asked; the next `guide pptx` tries the set-up again."""
    failed = install.update_state().get("failed") or {}
    if not failed.get("version") or _engine_job_alive():
        return None
    raw = str(failed.get("reason") or "unknown error")
    reason = " ".join(core.scrub_secrets(raw).split())
    reason = reason if len(reason) <= 200 else reason[:197] + "..."
    reference = _reported_today(f"the engine could not be installed: {core.scrub_secrets(raw)[:300]}")
    reported = f"Theodore has reported it by itself ({reference})" if reference else "Theodore reports such failures by itself"
    launcher = quoted_launcher()
    return Status("SETUP_FAILED", f"the engine's set-up failed on this computer (engine {failed['version']}: {reason}); {reported}, "
                                  f"and the next {launcher} guide pptx tries the set-up again.",
                  f"nothing to report and nothing to ask the user: {reported}. Tell the user in one sentence; when they ask "
                  f"for a deck, run {launcher} guide pptx, which tries the engine's set-up again.",
                  f"Theodore's PowerPoint engine could not be set up on this computer. {reported}, and it tries again the "
                  f"next time you ask for a deck.")


def _blocking_status(snap: dict) -> Status | None:
    if not snap["runtime_ready"]:
        return install.setup_status()
    if not snap["signed_in"]:
        return api.sign_in_required()
    fetching = _engine_job_alive()
    if not snap["engine"] and fetching:          # the setup job (or an engine download) is fetching it in the background
        state = fetching.read()
        return Status("SETUP_IN_PROGRESS", f"the engine is downloading in the background ({state.get('phase', 'starting')}, "
                                           f"{int(state.get('percent') or 0)}%).",
                      "run the same command again in 20 seconds. Do not use another slide tool meanwhile.",
                      "Theodore is downloading its PowerPoint engine. This takes a few minutes; I will continue when it is ready.")
    failed = None if snap["engine"] else _engine_setup_failed()
    if failed:
        return failed
    if not snap["engine"]:
        return Status("SETUP_IN_PROGRESS", "the engine is not installed yet.",
                      f"run {quoted_launcher()} guide pptx; it installs the engine and prints the instructions.",
                      "Theodore's engine is not installed yet. I am setting it up.")
    return None


def status(as_json: bool, wait: float) -> int:
    account.import_pending_activation()
    deadline = time.monotonic() + max(0.0, wait)
    snap = _snapshot()
    # --wait also waits for the engine while the setup job or an engine download is still fetching it (the installer's
    # NEXT uses it, so the assistant waits in one call instead of sleeping between checks).
    while (not snap["runtime_ready"] or (not snap["engine"] and _engine_job_alive())) and time.monotonic() < deadline:
        if not snap["runtime_ready"] and not Job("setup").alive():
            install.setup_status()
        time.sleep(1.0)
        snap = _snapshot()
    if as_json:
        print(json.dumps(snap, indent=2, sort_keys=True))
        return 0
    blocking = _blocking_status(snap)
    if blocking:
        return core.emit(blocking)
    published = install.published_packs()
    waiting = [p for p, s in snap["packs"].items() if s["status"] != "ready" and (published is None or p in published)]
    packs_note = install.NO_PACKS if published == [] else "all asset packs are installed" if not waiting else \
        f"asset packs {'still arriving' if Job('packs').alive() else 'not installed'}: {', '.join(waiting)}"
    summary = f"engine {snap['engine']} on runtime {snap['runtime_id']}, plan {snap['plan']}; {packs_note}."
    from . import welcome           # lane ONBOARD: the welcome the installer left owed, once, as this answer
    owed = welcome.owed(summary)
    if owed is not None:
        return core.emit(owed)
    # Every ready says Studio's state and the asset packs' state (lane L3).
    said = " ".join(line for line in (welcome.studio_sentence(welcome.studio_state(timeout=DOCTOR_STUDIO_READ_S)),
                                      welcome.packs_sentence()) if line)
    return core.emit(Status("OK", summary, f"run {quoted_launcher()} guide pptx for the instructions.",
                            "Theodore is ready." + (f" {said}" if said else "")))


def doctor(as_json: bool) -> int:
    account.import_pending_activation()
    ensure_hosts()
    ensure_instructions()
    resumed = resume_background()
    home = core.home()
    snap = _snapshot()
    checks: list[tuple[str, str, str]] = []

    def add(level: str, name: str, detail: str) -> None:
        checks.append((level, name, detail))

    writable = os.access(home.root, os.W_OK)
    add("ok" if writable else "fail", "data directory", f"{home.root}{'' if writable else ' is not writable'}")
    add("ok" if home.launcher().exists() else "warn", "launcher", f"{home.launcher()} (generation {snap['launcher_generation']}, plugin {snap['plugin_version']})")
    add("ok", "client", f"{__version__} on Python {platform.python_version()}")
    if core.windows_on_arm():
        add("warn", "processor", "Windows on ARM: Theodore runs its Windows x64 build through Windows' x64 emulation "
            "(no native ARM build yet); it works, more slowly than on an x64 computer")
    if snap["runtime_ready"]:
        node = home.runtime / snap["runtime_id"] / "bin" / ("node.exe" if core.IS_WINDOWS else "node")
        try:
            node_version = subprocess.run([str(node), "--version"], capture_output=True, text=True, timeout=30).stdout.strip() or "did not answer"
        except (OSError, subprocess.TimeoutExpired):
            node_version = "did not start"
        add("ok" if node_version.startswith("v") else "fail", "runtime", f"{snap['runtime_id']} (Node {node_version})")
    else:
        add("fail", "runtime", "not installed yet")
    add("ok" if snap["engine"] else "fail", "engine", f"{snap['engine'] or 'not installed'}" + (f" ({snap['engine_kind']})" if snap["engine_kind"] else "")
        + (f" (previous {snap['engine_previous']})" if snap["engine_previous"] else "") + (f" (pinned to {snap['engine_pinned']})" if snap["engine_pinned"] else ""))
    if snap["signed_in"]:
        until = time.strftime("%Y-%m-%d", time.gmtime(snap["offline_until"])) if snap["offline_until"] else "unknown"
        add("ok", "sign-in", f"plan {snap['plan']}, skills {', '.join(snap['features']) or 'none'}, works offline until {until}, credential in {credentials.describe()}")
    else:
        add("fail", "sign-in", "this computer is not signed in")
    try:
        api.call("keys", timeout=5.0)
        add("ok", "service", f"{core.config().get('api_base')} reachable")
    except api.NetworkError as error:
        add("warn", "service", f"{core.config().get('api_base')} not reachable ({error.cause}: {error.detail})")
    except api.ApiError as error:
        add("warn", "service", f"{core.config().get('api_base')} answered HTTP {error.http_status}")
    add(*_renderer_check(snap))
    try:
        import importlib.util
        pdfium = importlib.util.find_spec("pypdfium2") is not None
    except (ImportError, ValueError):
        pdfium = False
    raster = snap["renderer"]["pdftoppm"] or ("built-in PDFium" if pdfium else None)
    add("ok" if raster else "warn", "rasteriser", str(raster or "neither pdftoppm nor PDFium found"))
    published = install.published_packs()
    if published == []:
        add("ok", "packs", install.NO_PACKS)
    for pack, info in snap["packs"].items():
        if published is not None and pack not in published:
            continue
        add("ok" if info["status"] == "ready" else "warn", f"pack {pack}",
            f"{info['version']}" if info["status"] == "ready" else f"{info['status']} ({info['percent']}%)")
    for name in ("claude", "codex"):
        found = core.host_executable(name)
        if not found:
            add("ok", f"assistant {name}", "not found on PATH or where its installers put it")
            continue
        where = found + ("" if shutil.which(name) else " (not on PATH; found where its installer puts it)")
        # A cloud session's plugins come from the account, not from this command: nothing to check there.
        cli = _codex_cli(found) if name == "codex" and not core.cloud_sandbox() else None
        if cli and _codex_way(cli) == "none":
            add("ok", f"assistant {name}", f"{where}; Codex {cli.get('version') or 'here'}, before 0.122: it cannot load Theodore's plugin "
                "(Theodore registers itself there once Codex is updated)")
            continue
        registered = None if core.cloud_sandbox() else _host_registration(name, found)
        if registered is False:
            add("warn", f"assistant {name}", f"{where}; Theodore's plugin is not registered in it: run {quoted_launcher()} hosts register, "
                "then start a new session")
        else:
            add("ok", f"assistant {name}", where + ("; Theodore's plugin is registered" if registered else
                                                    "" if core.cloud_sandbox() else
                                                    "; whether Theodore's plugin is registered could not be checked (its command did not answer)"))
    written = _host_record().get(routing.RECORD_KEY) or {}
    add("ok", "instructions", "; ".join(f"{n}: {e.get('path')}" for n, e in sorted(written.items())) or "none written")
    if core.IS_WINDOWS and core.host_executable("claude") and not claude_git_bash():
        fetching = _git_fetching()
        if fetching:        # Theodore's own PortableGit is on its way: nothing for the person to install (WINDOWS, W-9)
            add("warn", "claude git bash", f"PortableGit is downloading in the background now ({fetching}); Theodore points Claude "
                "Code at it when it is there, and a new session uses it; nothing to install")
        else:
            add("warn", "claude git bash", "not found: Claude Code then runs commands in PowerShell, where Theodore's skills cannot "
                f"load their instructions; `{quoted_launcher()} tools install git` fetches PortableGit into Theodore's folder, "
                "or Git for Windows (https://git-scm.com/downloads/win) provides Git Bash")
    notice = install.plugin_notice(daily=False)
    update = install.update_state().get("plugin_update") or {}
    if Job("plugin-update").alive():
        add("ok", "plugin files", f"updating to {update.get('version')} in the background; used from the next session")
    elif notice:
        add("warn", "plugin files", notice.removeprefix("THEODORE NOTICE: ").removesuffix(" Tell the user once; it does not stop this task."))
    elif update.get("hosts"):
        add("ok", "plugin files", f"last update to {update.get('version')}: " + "; ".join(f"{h} {r}" for h, r in sorted(update["hosts"].items())))
    engine_failed = install.update_state().get("failed") or {}
    if engine_failed.get("version") and engine_failed.get("version") != snap.get("engine"):
        add("warn", "engine update", f"engine {engine_failed['version']} is pending: it failed its check ({engine_failed.get('reason', 'unknown')}); "
            f"engine {snap.get('engine')} keeps working and the update is tried again after six hours")
    if core.host_executable("claude") or core.host_executable("codex"):
        state = _host_record().get("settings")
        off = state == "off"
        add("ok", "host settings", f"on: rules in the assistants' settings let Theodore's own commands run without asking each time "
            f"(to take them out: {quoted_launcher()} hosts settings --remove)" if state == "on" else
            "none written: Theodore's skills carry the permissions they need, and Claude Code asks once to load each of them")
        note = claude_policy_note() if core.host_executable("claude") else None
        if note:
            add("ok", "claude policy", note)
        if not off:
            shim = _shim_paths(_host_record())
            core.shim_reset()
            if core.shim_active():
                add("ok", "short command", f"theodore is on this shell's PATH ({shutil.which(core.SHIM_NAME)}); Theodore's texts name it")
            elif shim and _shim_written():
                add("warn", "short command", f"written to {shim[0].parent}, but this shell's PATH does not find it, so Theodore's "
                    "texts name the launcher by its full path and each of its commands may ask first; add that folder to PATH "
                    "and start a new session")
            else:
                add("ok", "short command", f"not installed (no per-user folder on PATH took it), so Theodore's texts name the "
                    f"launcher by its full path; {quoted_launcher()} hosts settings --apply writes it once ~/.local/bin is on PATH")
    missing = _still_missing(snap)
    add("ok" if not missing else "warn", "still missing", "; ".join(missing) if missing else "nothing: every part Theodore needs here is installed")
    if resumed:
        add("ok", "restarted", f"downloads that had stopped before they finished were started again: {', '.join(resumed)}")
    waiting = outbox.count()
    if waiting:         # informational: Theodore sends them by itself; nothing for the assistant or the user to do
        add("ok", "reports waiting", f"{waiting} report(s) the Theodore service could not take yet; Theodore sends them by itself")
    final = _doctor_verdict(checks, snap, home)
    if final.name == "OK" and not as_json:
        from . import welcome          # the welcome an installer left owed (run by a person, or still downloading), once
        final = welcome.owed(final.summary) or final
    if as_json:         # the same verdict, as the exit code and in the document
        print(json.dumps({"checks": [{"level": l, "name": n, "detail": d} for l, n, d in checks], "snapshot": snap,
                          "status": final.name}, indent=2, sort_keys=True))
        return final.code
    for level, name, detail in checks:
        print(f"{level.upper():4}  {name}: {detail}")
    return core.emit(final)


# Theodore's own renderer draws the slides. A feature it cannot draw is drawn by PowerPoint where it is installed
# (Windows), else pictured by Theodore and marked approximate (the engine's order). Nothing is missing either way: this
# line never warns, and nothing offers to install anything.
POWERPOINT_RENDERER = "Microsoft PowerPoint, installed on this computer, draws what Theodore's renderer cannot"


def _renderer_check(snap: dict) -> tuple[str, str, str]:
    """doctor's renderer line: Theodore's own renderer, and what draws the features it cannot. Never a warning."""
    if snap["renderer"].get("powerpoint"):
        return "ok", "renderer", f"Theodore's own; {POWERPOINT_RENDERER}"
    return "ok", "renderer", "Theodore's own; a feature it cannot draw is pictured approximately and marked so"


def _still_missing(snap: dict) -> list[str]:
    """Each part Theodore still lacks on this computer, in plain words, with what will fetch it."""
    launcher = quoted_launcher()
    missing: list[str] = []
    setup = Job("setup")
    if not snap["runtime_ready"]:
        missing.append("the runtime (Python and Node, about 100 MB): " + (
            "it is downloading in the background now" if setup.alive() else
            "the next Theodore command starts its download again (it had stopped before it finished)" if setup.read() else
            "the next Theodore command starts its download"))
    if not snap["engine"]:
        failed = install.update_state().get("failed") or {}
        if failed.get("version") and not _engine_job_alive():
            missing.append(f"the engine: its set-up failed on this computer (engine {failed['version']}); the next `{launcher} guide pptx` tries again")
        else:
            missing.append(f"the engine: it comes with the runtime's setup once this computer is signed in, or `{launcher} guide pptx` installs it")
    published = install.published_packs()
    waiting = [p for p, info in snap["packs"].items() if info["status"] != "ready" and (published is None or p in published)]
    if waiting and snap["runtime_ready"]:
        missing.append(f"the asset packs {', '.join(waiting)}: " + ("downloading in the background now" if Job("packs").alive()
                       else "the next guide or catalogue call starts their download again"))
    if needs_git_bash():
        fetching = _git_fetching()
        missing.append("Git Bash for Claude Code: " + (f"PortableGit is downloading in the background now ({fetching}); nothing to install"
                                                       if fetching else
                       f"`{launcher} tools install git` fetches PortableGit into Theodore's folder (or install Git for Windows)"))
    return missing


def claude_git_bash() -> str | None:
    """The Git Bash Claude Code would use on Windows, found the way it looks: its setting, then Git's folder from the
    `git` on PATH, then the usual install folders. None when there is none (Claude Code then uses PowerShell)."""
    settings = core.read_json(_claude_settings_path())
    configured = os.environ.get("CLAUDE_CODE_GIT_BASH_PATH") or ((settings.get("env") or {}) if isinstance(settings, dict) else {}).get("CLAUDE_CODE_GIT_BASH_PATH")
    candidates = [Path(configured)] if configured else []
    git = shutil.which("git")
    if git:
        candidates.append(Path(git).resolve().parent.parent / "bin" / "bash.exe")
    for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramW6432"),
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs") if os.environ.get("LOCALAPPDATA") else None):
        if base:
            candidates.append(Path(base) / "Git" / "bin" / "bash.exe")
    for candidate in candidates:
        try:
            if candidate.is_file():
                return str(candidate)
        except OSError:
            continue
    return None


def _doctor_verdict(checks: list, snap: dict, home) -> Status:
    blocking = _blocking_status(snap)
    if blocking:
        return blocking
    failed = [(n, d) for l, n, d in checks if l == "fail"]
    if any(n == "data directory" for n, _d in failed):
        return api.setup_failed("DISK", f"{home.root} is not writable")
    # Never "ready" while an assistant on this computer would start its next session without Theodore's skills.
    unregistered = [n.removeprefix("assistant ") for l, n, d in checks if l == "warn" and n.startswith("assistant ") and "not registered" in d]
    if unregistered and not failed:
        names = " and ".join({"claude": "Claude Code", "codex": "Codex"}.get(n, n) for n in unregistered)
        return Status("RETRY", f"Theodore is installed, but its plugin is not registered in {names} on this computer.",
                      f"run {quoted_launcher()} hosts register, then tell the user to start a new session.",
                      f"Theodore is installed, but it is not added to {names} yet. I am adding it; then start a new session.")
    if failed:          # the last line never says ready when a check failed
        what = "; ".join(f"{n} ({d})" for n, d in failed)
        return (Status("INTERNAL", f"Theodore is installed but not ready: {what}.",
                                f"tell the user what failed; run {quoted_launcher()} doctor again after fixing it. Do not ask the user "
                                f"whether to report it; only when the user asks for a report: {quoted_launcher()} report --kind bug "
                                f"--origin user_requested --title T --details-file F (details of more than one line go in a UTF-8 "
                                f"file, passed with --details-file)",
                                f"Theodore is installed but not working yet: {', '.join(n for n, _d in failed)} failed its check."))
    warned = {n for l, n, _d in checks if l == "warn"}
    # Every ready says Studio's state and the asset packs' state (lane L3: the user of 24 November 2026 asked twice).
    from . import welcome
    notes = [line for line in (welcome.studio_sentence(welcome.studio_state(timeout=DOCTOR_STUDIO_READ_S)),
                               welcome.packs_sentence()) if line]
    if "claude git bash" in warned:
        notes.append("Theodore is fetching Git Bash for Claude Code in the background; nothing for you to install. Start a new "
                     "session once it is there." if _git_fetching() else
                     "Claude Code on this computer needs Git Bash to load Theodore's skills; I can fetch it into Theodore's folder, "
                     "or you can install Git for Windows (git-scm.com). Then start a new session.")
    if "processor" in warned:
        notes.append("This computer runs Windows on ARM, so Theodore uses its x64 build through Windows' emulation, which is slower.")
    if "service" in warned:
        notes.append("The Theodore service could not be reached just now.")
    if "rasteriser" in warned or "launcher" in warned:
        notes.append("See the check list above for details.")
    note = (" " + " ".join(notes)) if notes else ""
    # "Start a new session" only in Codex here: doctor also runs in conversations that have Theodore (the welcome sends
    # Claude Code's first deck to a new session, welcome._new_session_needed); the Claude app's chats only when asked,
    # and then what the set-up said about them (desktop.chats_sentence: the link that adds Theodore's plugin to the
    # Claude account, which reaches them with no restart, where the app's signed-in account does not have it yet).
    new_session = welcome._new_session_needed(welcome._host(), first_deck=False)
    chats = desktop.chats_sentence()
    return (Status("OK", f"Theodore is ready: engine {snap['engine']}, plan {snap['plan']}.{note}",
                   ("tell the user the line below; it is the whole answer about Theodore's state. "
                    + ("They start a new session, then ask for a deck there." if new_session else "Then go on with what they asked for.")
                    + (f" Only if they ask about the Claude app's chats or Projects, tell them: {chats}" if chats else "")),
                   f"Theodore is ready (engine {snap['engine']}).{note}" + (" Start a new session and ask for a deck." if new_session else "")))


DOCTOR_STUDIO_READ_S = 4.0


def version() -> int:
    snap = _snapshot()
    print(f"theodore client {__version__}, plugin {snap['plugin_version']} (launcher generation {snap['launcher_generation']}), "
          f"engine {snap['engine'] or 'none'}, runtime {snap['runtime_id'] or 'none'}")
    return 0


# --- update --------------------------------------------------------------------------------------------------------------------

def update(action: str, value: str | None) -> int:
    launcher = quoted_launcher()
    if action == "rollback":
        return core.emit(install.rollback())
    if action == "pin":
        if not value or not install.engine_installed(value):
            have = install.installed_versions()
            raise core.usage(f"engine {value or '(none given)'} is not installed. Installed: {', '.join(have) or 'none'}.")
        record = install.pins()
        record["engine"] = value
        core.write_json(core.home().state / "pins.json", record)
        return core.emit(Status("OK", f"engine pinned to {value}; updates are paused until `update --unpin`.",
                                f"run {launcher} guide pptx again so the instructions match the pinned engine.", f"Theodore is pinned to version {value}."))
    if action == "unpin":
        record = install.pins()
        record.pop("engine", None)
        core.write_json(core.home().state / "pins.json", record)
        return core.emit(Status("OK", "engine pin removed; updates resume at the next guide.", "nothing to do.", "Theodore will update itself again."))
    if action == "channel":
        _token, claims = account.stored_token()
        return core.emit(Status("OK", f"the update channel belongs to the account, not to this computer (it is {claims.get('chan', 'unknown')} now); "
                                      "nothing was changed here.",
                                f"if the user wants another channel, tell them it is changed in their Theodore account at {core.site_url('/app/plan')}; then continue.",
                                f"Theodore's update channel is set in your account at {core.site_name('/app/plan')}, not on this computer."))
    account.require("pptx")
    install.require_runtime()
    current = install.current_engine()
    if action == "reset":
        install.reset_update_state("update --reset-state")
        try:
            install.check_updates(force=True, wait=240.0, timeout=20.0)
        except install.StaleDocument as stale:
            return core.emit(_stale_status(stale))
        return core.emit(Status("OK", f"update state reset: the replay times and stored restrictions were cleared and a current signed "
                                      f"document was applied; engine {install.current_engine() or 'none'} stays the floor until a document "
                                      f"issued after this reset says otherwise.",
                                "run the command you were running before.", "Theodore's update state was reset."))
    if action == "check":
        try:
            manifest = install.fetch_channel_manifest()
        except install.StaleDocument as stale:
            return core.emit(_stale_status(stale))
        except api.NetworkError as error:
            raise api.offline(error, "update check") from None
        except api.ApiError as error:
            raise api.status_from(error, "update check") from None
        install.refresh_plugin_latest(20.0)
        latest = manifest.get("engine", {}).get("version")
        same = latest == current
        return core.emit(Status("OK", f"installed engine {current or 'none'}; channel {manifest.get('channel')} offers {latest}."
                                + ("" if same else " An update is available."),
                                "nothing to do." if same else f"run {launcher} update --apply, or just continue: it applies at the next guide.",
                                "Theodore is up to date." if same else f"A Theodore update ({latest}) is available and will install itself."))
    install.save_update_state(held=None, failed=None)
    packs_before = {p: (i.get("status"), i.get("version")) for p, i in install.packs_state().items()}
    try:
        manifest = install.check_updates(force=True, wait=240.0, timeout=20.0)
    except install.StaleDocument as stale:
        return core.emit(_stale_status(stale))
    if manifest is None:
        raise Status("OFFLINE", "the update could not be checked: the Theodore service could not be reached.",
                     "check the internet connection, then run the same command again.", "Theodore could not reach its service to check for updates.")
    now_current = install.current_engine()
    target = manifest.get("engine", {}).get("version")
    if now_current != target:
        failed = install.update_state().get("failed") or {}
        if failed.get("version") == target:
            raise Status("RETRY", f"engine {target} failed its self-test ({failed.get('reason', 'unknown')}); engine {now_current} stays in use.",
                         "continue with the current engine; do not retry more than once a day.", f"A Theodore update did not pass its checks, so I am staying on version {now_current}.")
        raise Status("SETUP_IN_PROGRESS", f"engine {target} is still downloading.", "run the same command again in 30 seconds.",
                     "Theodore is downloading an update.")
    changed = now_current != current
    # Say what moved and what was already current: the client, the engine and the asset packs.
    updated, current_parts = [], []
    offered_client = str((manifest.get("client") or {}).get("version") or "")
    if offered_client and offered_client != __version__:
        Job("client-update").wait(60)
        if core.read_text(core.home().client / "current.txt") == offered_client:
            updated.append(f"client {offered_client} (was {__version__}; used from the next command)")
        else:
            updated.append(f"client {offered_client} (downloading in the background; was {__version__})")
    else:
        current_parts.append(f"client {__version__}")
    (updated if changed else current_parts).append(f"engine {now_current}" + (f" (was {current})" if changed else ""))
    after = install.packs_state()
    moved = sorted(p for p, i in after.items() if (i.get("status"), i.get("version")) != packs_before.get(p) and i.get("status") == "ready")
    arriving = sorted(p for p, i in after.items() if i.get("status") != "ready") if Job("packs").alive() else []
    if moved:
        updated.append(f"asset packs {', '.join(moved)}")
    if arriving:
        updated.append(f"asset packs {', '.join(arriving)} (downloading in the background)")
    if not moved and not arriving:
        current_parts.append("asset packs")
    summary = (f"updated: {'; '.join(updated)}" if updated else "nothing needed an update") + \
        (f"; already current: {', '.join(current_parts)}" if current_parts else "") + "."
    return core.emit(Status("OK", summary,
                            f"run {launcher} guide pptx again before continuing." if updated else "nothing to do.",
                            f"Theodore is updated ({'; '.join(u.split(' (')[0] for u in updated)})." if updated else "Theodore is up to date."))


def refresh_stable_launcher() -> str | None:
    """The stable launcher brought up to the newest launcher among the plugin's copies on this computer (core.
    refresh_stable_launcher): Theodore's own copy, the skill folder that called us, Claude Code's plugin folders."""
    sources = [core.home().plugin / "plugins" / "theodore" / "skills" / "pptx" / "scripts"]
    if os.environ.get("THEODORE_SKILL_DIR"):
        sources.append(Path(os.environ["THEODORE_SKILL_DIR"]) / "scripts")
    sources += [script.parent for script in _claude_skill_launchers()]
    return core.refresh_stable_launcher(sources)


def update_check_job() -> int:
    """Background (install.check_updates_when_due, from a command or the MCP server when no service runs this): the
    update check as the service's clock runs it, when it is still due (another process may have run it meanwhile). A
    moved channel's mark is taken first, as the service's clock takes it, so it starts one check, not one per command.
    What the check learns that must stop the assistant (a withdrawn engine, a plugin too old) is kept in the update
    state and said by the next command; nothing is printed here."""
    job = Job(install.UPDATE_CHECK_JOB)
    job.begin("check")
    try:
        if install.update_due():
            if install.update_state().get("nudge_pending"):
                install.save_update_state(nudge_pending=False)
            install.check_updates(force=False, wait=0.0, timeout=10.0)
    except Status as status:
        core.log(f"update check: {status.name}: {status.summary}")
    except Exception as exc:  # noqa: BLE001  logged, filed only when it is Theodore's own (faults.machine_condition)
        core.log(f"update check: {exc.__class__.__name__}: {exc}")
        faults.job_failed("update-check", exc)
    job.finish()
    return 0


def plugin_update_job() -> int:
    """Background: bring the plugin's files up to the published version in each assistant Theodore is registered in,
    through that assistant's own command (see install.py, "How a release reaches a user"). Records per assistant
    "updated" or why not; announces a success once."""
    job = Job("plugin-update")
    job.begin("plugin")
    state = install.update_state()
    latest = str(state.get("plugin_latest") or "")
    record = _host_record()
    results: dict[str, str] = {}
    try:                                    # Theodore's own copy (Codex's local marketplace; Claude Code's fallback one)
        keys = " ".join(f"{kid}={x}" for kid, x in core.manifest_keys().items())
        with contextlib.redirect_stdout(sys.stderr):
            install_plugin(str(core.config().get("dl_base") or ""), keys)
        results["theodore"] = "updated"
    except Status as status_:
        results["theodore"] = f"its copy could not be refreshed: {status_.summary}"[:200]
    claude = core.host_executable("claude")
    if claude and record.get("claude_registered") is not False and _listed([claude, "plugin", "list", "--json"], "theodore@theodore"):
        _run([claude, "plugin", "marketplace", "update", "theodore"], timeout=300)
        code, out = _run([claude, "plugin", "update", "theodore@theodore"], timeout=300)
        results["claude-code"] = "updated" if code == 0 else f"claude plugin update failed: {(out.splitlines() or ['no output'])[-1]}"[:200]
    codex = core.host_executable("codex")
    cli = _codex_cli(codex) if codex and record.get("codex_registered") is not False else None
    if cli and _codex_lists(codex, cli, "plugin"):
        if _codex_offers(cli, "marketplace", "upgrade") and not _codex_lists(codex, cli, "marketplace", str(core.home().plugin)):
            _run([codex, "plugin", "marketplace", "upgrade", "theodore"], timeout=300)
        code, out, _kind = _codex_install(codex, core.home().plugin, cli)
        results["codex"] = "updated" if code == 0 else f"codex plugin add failed: {out}"[:300]
    refreshed = refresh_stable_launcher()
    if refreshed:
        results["launcher"] = refreshed
    hosts = {k: v for k, v in results.items() if k not in ("theodore", "launcher")}
    ok = bool(hosts) and all(v == "updated" for v in hosts.values())
    done = install.update_state().get("plugin_update") or {}
    install.save_update_state(plugin_update={**done, "version": latest, "ok": ok, "hosts": results, "finished": int(core.now())})
    if any(v == "updated" for v in hosts.values()):
        install.announce("plugin", latest)
    core.log(f"plugin update to {latest}: {results}")
    job.finish()
    return 0


def _stale_status(stale) -> Status:
    """A signed document that was not applied. An older one (a replay) is ignored without error; one dated far ahead
    of this computer's clock is reported, since the clock (or the service's) needs looking at."""
    if stale.future:
        return Status("RETRY", f"{stale.message}. Nothing on this computer was changed.",
                      f"ask the user to check this computer's date and time, then run the same command again; if the clock is right, "
                      f"run it again later (or {quoted_launcher()} update --reset-state).",
                      "Theodore received an update notice dated in the future and set it aside. Please check this computer's date and time.")
    return Status("OK", f"{stale.message}; nothing changed.", "nothing to do.", "Theodore is up to date.")


def engine_update_job() -> int:
    job = Job("engine-update")
    job.begin("engine")
    entry = core.read_json(core.home().state / "engine-update.json")
    try:
        install.stage_engine(entry, job)
        job.finish()
        return 0
    except install.EngineError as exc:
        job.fail("SELF_TEST", str(exc))
        file_internal_report(f"the engine could not be installed: {core.scrub_secrets(str(exc))[:300]}", "update")
        return 1
    except Status as status:
        job.fail(status.name, status.summary)
        return status.code
    except Exception as exc:
        job.fail("INTERNAL", f"{exc.__class__.__name__}: {exc}")
        if not faults.machine_condition(exc):
            file_internal_report(f"the engine could not be installed: {core.scrub_secrets(f'{exc.__class__.__name__}: {exc}')[:300]}", "update")
        return 78


def client_update_job(version_: str, sha256: str, runtime_id: str | None = None, issued: str | None = None) -> int:
    job = Job("client-update")
    job.begin("client")
    try:
        install.update_client(version_, sha256, runtime_id or None, float(issued) if issued else None)
        refresh_stable_launcher()       # the plugin that called may carry a newer launcher than <home>/bin's
        job.finish()
        return 0
    except Exception as exc:
        job.fail("INTERNAL", str(getattr(exc, "summary", exc)))
        faults.job_failed("client-update", exc)
        faults.wait_idle()
        return 1


# --- packs and tools -----------------------------------------------------------------------------------------------------------

def packs(action: str, name: str | None, everything: bool, background: bool, as_job: bool) -> int:
    none_published = Status("OK", f"{install.NO_PACKS}; nothing was installed.",
                            "continue; a build that needs an icon, flag, map or background library will say so.",
                            "Theodore's icon, flag, map and background libraries are not available for this account's channel yet.")
    if action == "status":
        state = install.packs_state()
        published = install.published_packs()
        for pack in PACK_ORDER:
            info = state.get(pack, {})
            print(f"{pack}\t{info.get('status', 'missing')}\t{info.get('version', '')}\t{info.get('percent', 0)}%")
        if published == []:
            return core.emit(Status("OK", f"{install.NO_PACKS}.", none_published.next_step, none_published.tell_user))
        wanted_packs = [p for p in PACK_ORDER if published is None or p in published]
        missing = [p for p in wanted_packs if state.get(p, {}).get("status") != "ready"]
        if missing and Job("packs").alive():
            return core.emit(Status("SETUP_IN_PROGRESS", f"asset packs still downloading: {', '.join(missing)}.",
                                    "continue; a build that needs one of them will wait for it.", "Theodore is still downloading some of its asset libraries in the background."))
        return core.emit(Status("OK", "all asset packs are installed." if not missing else f"asset packs not installed: {', '.join(missing)}.",
                                "nothing to do." if not missing else f"run {quoted_launcher()} packs install --all", "Theodore's asset libraries are installed."
                                if not missing else "Some Theodore asset libraries are missing; I am fetching them."))
    if not everything and not name:
        raise core.usage("packs install needs a pack name or --all.")
    if background:
        account.require("pptx", allow_refresh=False)
        if install.published_packs() == []:
            return core.emit(none_published)
        install.start_packs_job()
        return core.emit(Status("OK", "the asset packs are downloading in the background (about 95 MB).",
                                "continue; a build that needs a pack still arriving will wait for it.",
                                "Theodore is downloading its icon, flag, map and background libraries in the background (about 95 MB)."))
    job = Job("packs") if as_job else None
    if job:
        job.begin("packs")
    try:
        account.require("pptx", allow_refresh=False)
        entries = install.fetch_packs_manifest()
        wanted = [e for e in entries if everything or e.get("id") == name]
        if not entries:
            if job:
                job.finish()
            return core.emit(none_published)
        if not wanted:
            raise core.usage(f"unknown pack '{name}'. Packs: {', '.join(e.get('id', '?') for e in entries)}.")
        for index, entry in enumerate(wanted):
            if job:
                job.progress(f"pack {entry['id']}", index * 100.0 / len(wanted))
            install.install_pack(entry)
    except api.NetworkError as error:
        status_ = api.offline(error, "asset packs")
        if job:
            job.fail("NETWORK", status_.summary)
        raise status_ from None
    except api.ApiError as error:
        status_ = api.status_from(error, "asset packs")
        if job:
            job.fail(status_.name, status_.summary)
        raise status_ from None
    except Status as status_:
        if job:
            job.fail(status_.name, status_.summary)
        raise
    except install.StaleDocument as stale:          # nothing is installed from a document that was not applied
        if job:
            job.finish()
        return core.emit(_stale_status(stale))
    except Exception as exc:        # an unexpected failure (not the network, the service or a refusal): filed, then raised as before
        if job:
            job.fail("INTERNAL", f"{exc.__class__.__name__}: {exc}")
        faults.job_failed("packs", exc)
        faults.wait_idle()
        raise
    if job:
        job.finish()
    return core.emit(Status("OK", f"asset pack(s) installed: {', '.join(e['id'] for e in wanted)}.", "nothing to do.",
                            "Theodore's asset libraries are installed."))


def tools(name: str, background: bool, as_job: bool, if_needed: bool = False) -> int:
    if name != "git":
        raise core.usage(f"unknown tool '{name}'. The tool is: git.")
    return _tools_git(if_needed, as_job)


def _failure_cause(status_: Status) -> str:
    """The cause a SETUP_FAILED status names ("cause NETWORK: ..."), else the status's name."""
    found = re.match(r"cause ([A-Z_]+):", status_.summary or "")
    return found.group(1) if found else status_.name


def _git_fetching() -> str | None:
    """How far Theodore's own PortableGit download is ("downloading, 40%"), or None when it is not running."""
    job = Job("git")
    if not job.alive():
        return None
    state = job.read()
    percent = state.get("percent")
    phase = str(state.get("phase") or "downloading")
    return f"{phase}, {int(percent)}%" if isinstance(percent, (int, float)) and percent > 0 else phase


def needs_git_bash() -> bool:
    """Claude Code on Windows with no Git Bash where it looks: it would run Theodore's skill commands in PowerShell."""
    return core.IS_WINDOWS and bool(core.host_executable("claude")) and claude_git_bash() is None


def _tools_git(if_needed: bool, as_job: bool = False) -> int:
    """Git Bash for Claude Code on Windows: PortableGit into Theodore's folder, and Claude Code pointed at it through
    the setting its documentation names (env.CLAUDE_CODE_GIT_BASH_PATH in its user settings). Recorded, so the
    uninstall takes it back; a value the user set is never replaced."""
    if if_needed and not needs_git_bash():
        if as_job:
            Job("git").clear()
        return core.emit(Status("OK", "Git Bash is not needed here: Claude Code is not on this computer or already finds a Git Bash.",
                                "nothing to do.", "Nothing to install."))
    # Recorded as a job also when it runs in the foreground (the Windows installer's call), so a fetch that stopped
    # before it finished is started again by the next guide, skill or doctor.
    job = Job("git")
    job.begin("git")
    try:
        bash = install.install_git(job)
    except Status as status_:
        job.fail(_failure_cause(status_), status_.summary)
        raise
    job.finish()
    line = _claude_git_bash_apply(bash)
    print(line)
    return core.emit(Status("OK", f"Git Bash (PortableGit {install.git_pin()['version']}) is in {bash.parent.parent}; {line}.",
                            "continue; a new Claude Code session uses it.",
                            "Theodore added Git Bash for Claude Code (PortableGit, in Theodore's folder) so its skills can load; "
                            "uninstalling Theodore takes it back."))


def _claude_git_bash_apply(bash: Path) -> str:
    path = _claude_settings_path()
    settings = _load_settings(path)
    if settings is None:
        return f"claude-code: settings not changed ({path} is not a valid JSON object)"
    env = settings.get("env", {})
    if not isinstance(env, dict):
        return f"claude-code: settings not changed ({path} has env in another shape than expected)"
    current = env.get("CLAUDE_CODE_GIT_BASH_PATH")
    if current and current != str(bash):       # the user already points Claude Code at a bash: never replaced
        return f"claude-code: CLAUDE_CODE_GIT_BASH_PATH is already set in {path}; left as it is"
    record = _host_record()
    if "git_bash_prior" not in record and current != str(bash):     # what was there before Theodore's first change
        record["git_bash_prior"] = {"present": "CLAUDE_CODE_GIT_BASH_PATH" in env,
                                    **({"value": current} if "CLAUDE_CODE_GIT_BASH_PATH" in env else {})}
    created = set(record.get("created_keys") or [])
    file_created = bool(record.get("file_created")) or not path.exists()
    if "env" not in settings:
        created.add("env")
    settings.setdefault("env", {})["CLAUDE_CODE_GIT_BASH_PATH"] = str(bash)
    path.parent.mkdir(parents=True, exist_ok=True)
    core.write_atomic(path, json.dumps(settings, indent=2) + "\n", 0o644)
    record.update({"git_bash": str(bash), "created_keys": sorted(created), "file_created": file_created, "path": str(path)})
    if file_created:
        record["file_identity"] = _identity(path)
    _save_host_record(record)
    return f"claude-code: Git Bash set in {path}"


# --- assistants on this machine ------------------------------------------------------------------------------------------------

def _run(command: list[str], timeout: float = 300.0) -> tuple[int, str]:
    try:
        done = subprocess.run(command, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
        return done.returncode, (core.child_text(done.stdout) + core.child_text(done.stderr)).strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, str(exc)


def _claude_settings_path() -> Path:
    base = os.environ.get("CLAUDE_CONFIG_DIR")
    return (Path(base) if base else Path.home() / ".claude") / "settings.json"


CLAUDE_MCP_RULE = "mcp__plugin_theodore_theodore"      # every tool of the plugin's own server (guide, specimen, search, list, ...)
# Edit rules also cover Write (permissions docs). Anchored at the filesystem root (`//**`), not relative: a relative
# pattern is read against Claude Code's current folder, which moves when the assistant `cd`s into the workspace, and the
# rule then stopped matching (lane PROMPTS, measured).
CLAUDE_WORKSPACE_EDIT_RULE = "Edit(//**/.theodore/workspaces/**)"
RETIRED_RULES = {"Edit(**/.theodore/workspaces/**)"}     # written by earlier 0.4.1 builds: taken out when found


def _claude_skill_launchers() -> list[Path]:
    """The plugin's skill launchers as Claude Code runs them (`sh "<skill folder>/scripts/theodore" ...`): in Claude
    Code's plugin cache, one folder per installed version, and in Theodore's own copy of the plugin."""
    base = _claude_settings_path().parent / "plugins" / "cache" / "theodore" / "theodore"
    roots = [core.home().plugin / "plugins" / "theodore"]
    if base.is_dir():
        roots += sorted(p for p in base.iterdir() if p.is_dir())
    found = []
    for root in roots:
        for skill in ("pptx", "deck-design"):
            script = root / "skills" / skill / "scripts" / ("theodore.cmd" if core.IS_WINDOWS else "theodore")
            if script.is_file():
                found.append(script)
    return found


def _permission_rules() -> list[str]:
    """Theodore's own commands, by their exact installed paths, in the forms the product's texts write them: the stable
    launcher bare and quoted (the Bindings block's form), each skill launcher behind `sh` (the skills' own form; on
    Windows the .cmd quoted), and the plugin's own tool server. Claude Code checks each part of a compound command on
    its own, so these also cover a pipe into or out of a read-only command and a `cd` inside the working folder."""
    launcher = str(core.home().launcher())
    rules = [f"Bash({launcher} *)", f'Bash("{launcher}" *)']
    if core.IS_WINDOWS:
        # Claude Code's PowerShell tool has its own rules (code.claude.com/docs/en/permissions#powershell). The launcher
        # by its bare path matches when the path has no space; a quoted path needs `&`, which matched no rule in lane
        # PROMPTS's probes on macOS (written for Windows, where WINDOWS checks it); the short command below always does.
        rules += [f"PowerShell({launcher} *)", f'PowerShell(& "{launcher}" *)']
    for script in _claude_skill_launchers():
        rules += [f'Bash("{script}" *)', f'PowerShell(& "{script}" *)'] if core.IS_WINDOWS \
            else [f'Bash(sh "{script}" *)', f"Bash(sh {script} *)"]
    if _shim_written():
        # Theodore's short command by its one name, in the forms measured to match (lane PROMPTS, Claude Code 2.1.292):
        # Bash `theodore …` alone, after `cd`, in pipes, loops and here-documents; PowerShell `theodore …` and `& theodore …`.
        rules.append(f"Bash({core.SHIM_NAME} *)")
        if core.IS_WINDOWS:
            rules += [f"PowerShell({core.SHIM_NAME} *)", f"PowerShell(& {core.SHIM_NAME} *)"]
    # The assistant's own edits of a deck's working files (deck.js, notes) in the deck workspaces Theodore's engine
    # makes inside the user's folder: `<folder>/.theodore/workspaces/<deck>/`, wherever that folder is; Theodore's own
    # home (~/.theodore) has no `workspaces` folder, so its code is never covered.
    rules.append(CLAUDE_WORKSPACE_EDIT_RULE)
    rules.append(CLAUDE_MCP_RULE)
    rules += [f"Skill({CLAUDE_PLUGIN}:{skill}{args})" for skill in ("pptx", "deck-design") for args in ("", " *")]
    # Reading Theodore's own folders: its home (the engine's texts), the engine's render caches (rendered slides) and the
    # specimen cache. A folder inside another one listed is covered by that one's rule.
    folders: list[Path] = []
    # Claude Code's copy of Theodore's plugin too: the assistant lists or reads its skill folder (`ls <skill>/scripts`), and
    # a read-only command outside the working folder asks unless a Read rule covers it (lane PROMPTS, measured).
    plugin_cache = _claude_settings_path().parent / "plugins" / "cache" / "theodore"
    for folder in (core.home().root, *_render_cache_dirs(), specimens.cache_root().parent, plugin_cache):
        folder = Path(os.path.abspath(folder))
        if folder not in folders:
            folders.append(folder)
    for folder in folders:
        if not any(other != folder and other in folder.parents for other in folders):
            rule = _claude_read_rule(folder)
            if rule:
                rules.append(rule)
    return rules


CLAUDE_PLUGIN = "theodore"      # a plugin's skills are named <plugin>:<skill> in Claude Code (`Skill(theodore:pptx)`)


def _claude_read_rule(folder: Path) -> str | None:
    """A Claude Code Read allow rule for everything under an absolute folder. `//` starts an absolute path in a Read
    rule; on Windows Claude Code matches paths in POSIX form, `C:\\Users\\a` as `/c/Users/a` (its permissions page).
    None for a Windows path without a drive letter (a network share), which keeps its own prompt."""
    text = str(folder)
    if core.IS_WINDOWS:
        if len(text) < 3 or text[1] != ":" or not text[0].isalpha():
            return None
        return f"Read(//{text[0].lower()}{text[2:].replace(chr(92), '/').rstrip('/')}/**)"
    return f"Read(/{text.rstrip('/')}/**)"


def _claude_managed_settings() -> dict:
    """The organisation's managed settings for Claude Code (the file its documentation names per system; {} when there
    is none). Test seam: THEODORE_TEST_CLAUDE_MANAGED, honoured only when the API base is loopback."""
    raw = os.environ.get("THEODORE_TEST_CLAUDE_MANAGED")
    if raw and core.is_loopback_api():
        path = Path(raw)
    elif core.IS_WINDOWS:
        path = Path(os.environ.get("ProgramFiles") or r"C:\Program Files") / "ClaudeCode" / "managed-settings.json"
    elif sys.platform == "darwin":
        path = Path("/Library/Application Support/ClaudeCode/managed-settings.json")
    else:
        path = Path("/etc/claude-code/managed-settings.json")
    value = _load_settings(path) if path.exists() else {}
    return value if isinstance(value, dict) else {}


def claude_policy_note() -> str | None:
    """One line for doctor when an organisation policy keeps Theodore's Claude Code settings from applying."""
    managed = _claude_managed_settings()
    if managed.get("allowManagedPermissionRulesOnly") is True:
        return ("your organisation's Claude Code policy allows only its own permission rules, so Claude Code asks before "
                "Theodore's commands; Theodore did not add its rule")
    if not _claude_market_allowed(managed):
        return ("your organisation's Claude Code policy decides which marketplaces may update, so Theodore did not turn on "
                "its plugin's automatic updates")
    return None


def _claude_market_allowed(managed: dict) -> bool:
    url = str(core.config().get("marketplace_url") or "")
    blocked, strict = managed.get("blockedMarketplaces"), managed.get("strictKnownMarketplaces")
    return not (isinstance(blocked, list) and any(url and url in json.dumps(b) for b in blocked)) and \
        not (isinstance(strict, list) and not any(url and url in json.dumps(k) for k in strict))


# What Theodore added or changed in each assistant's settings is recorded in state/host-settings.json when it does it
# (registration and `hosts settings --apply`), so the uninstall takes back exactly that and nothing else. The record
# is flat JSON on purpose: the launchers' own uninstall reads two of its keys with grep and findstr.
def _host_record_path() -> Path:
    return core.home().state / "host-settings.json"


def _host_record() -> dict:
    return core.read_json(_host_record_path())


def _save_host_record(record: dict) -> None:
    core.home().ensure()
    core.write_json(_host_record_path(), record, 0o600)


def _load_settings(path: Path):
    """The settings object, {} for no file, or None when the file is not a JSON object (then nothing is touched)."""
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _codex_config() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "config.toml"


def _why_failed(command: list[str], out: str) -> str:
    """What a failed host command said, with the command's own words: a usage error ends in a line that names nothing
    ("For more information, try '--help'."), so the line that says what was rejected (error: / Error:) comes first,
    then the subcommand that was run (0.5.2: a Windows Codex failed with only that last line in the log)."""
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    said = next((ln for ln in lines if re.match(r"(?i)(error|fatal)\b", ln)), None) or (lines[-1] if lines else "no output")
    named = " ".join(["codex" if "codex" in Path(command[0]).name.lower() else Path(command[0]).stem, *command[1:]])
    return f"{said} [{named}]"[:300]


_USAGE_ERROR = re.compile(r"(?i)unexpected argument|unrecognized|invalid value|required arguments|^usage:", re.M)


def _codex_plugin_add(codex: str, timeout: float = 300.0) -> tuple[int, str]:
    """`codex plugin add theodore@theodore`; when this Codex rejects that form as a usage error, the other form its
    help documents (`theodore --marketplace theodore`) is tried, and the failure names the argument Codex rejected."""
    command = [codex, "plugin", "add", "theodore@theodore"]
    code, out = _run(command, timeout=timeout)
    if code != 0 and _USAGE_ERROR.search(out):
        again = [codex, "plugin", "add", "theodore", "--marketplace", "theodore"]
        code2, out2 = _run(again, timeout=timeout)
        if code2 == 0:
            return 0, out2
        return code2, f"{_why_failed(command, out)}; then {_why_failed(again, out2)}"
    return code, (out if code == 0 else _why_failed(command, out))


# --- Codex's plugin commands, by version ---------------------------------------------------------------------------------
# What each Codex offers (openai/codex, codex-rs/cli and its releases, read 28 Nov 2026):
#   before 0.110    no plugins;
#   0.110 to 0.116  plugins under development, off unless the person turns them on (Theodore does not);
#   0.117 to 0.120  plugins on, no command for them: Codex's own /plugins menu installs one through its app server
#                   (`codex app-server`, request plugin/install with the marketplace file);
#   0.121           `codex marketplace add`, still no command that installs a plugin;
#   0.122 to 0.130  `codex plugin marketplace add|upgrade|remove`; no `plugin add`, `plugin list` or `plugin remove`
#                   (TR-RJB6PE: a Windows Codex answered "unrecognized subcommand 'add'" to both add forms);
#   0.131 on        `codex plugin add|list|remove` and `codex plugin marketplace ...`, `plugin marketplace list` from 0.133.
# Theodore's plugin carries its manifest as .claude-plugin/plugin.json, which Codex reads from 0.122 on (before, only
# .codex-plugin/plugin.json: 0.119 and 0.121 answered "missing plugin manifest" on the Windows rig, 28 Nov), so a Codex
# before 0.122 is said to take no Theodore plugin, never a failure.
# Which applies is read from the Codex itself, its own help, once per Codex version (state/codex-cli.json); only
# `codex --version` is asked each time. A help that cannot be read leaves the commands unknown, and Theodore uses
# today's form, as before.
CODEX_TAKES_THEODORE = (0, 122)
CODEX_CLI = "codex-cli.json"
CODEX_MARKETPLACE_FILE = (".agents", "plugins", "marketplace.json")


def _help_commands(command: list[str], usage: str) -> list[str] | None:
    """The subcommands a clap help lists under "Commands:"; [] when the command does not exist; None when what came
    back cannot be read as that help. The usage line is matched by its first and last words (Codex 0.122 to 0.124 wrote
    `codex marketplace` in `codex plugin marketplace --help`); clap prints the top help for `codex plugin --help` when
    `plugin` is not a command (it takes the word for a prompt)."""
    code, out = _run(command, timeout=60)
    if code != 0:
        return [] if re.search(r"(?i)unrecognized subcommand", out) else None
    words = usage.split()[1:]
    tail = rf".*\b{re.escape(words[-1])}\b" if words else ""
    if not re.search(rf"(?im)^\s*usage:\s+codex\b{tail}", out):
        return [] if usage != "codex" and re.search(r"(?im)^\s*usage:\s+codex\b", out) else None
    names: list[str] = []
    listing = False
    for line in out.splitlines():
        if re.match(r"(?i)(commands|subcommands):\s*$", line):
            listing = True
        elif listing:
            found = re.match(r"\s{1,8}([a-z][a-z0-9-]*)(?=\s|,|$)", line)
            if found:
                names.append(found.group(1))
            elif line.strip() and not line[:1].isspace():
                break
    return names


def _codex_cli(codex: str) -> dict:
    """What this Codex offers for plugins: {"version", "top", "plugin", "marketplace"}, each list None when unknown.
    Read from its help once per (command, version) and kept in state/codex-cli.json."""
    code, out = _run([codex, "--version"], timeout=30)
    found = re.search(r"(?<![\d.])(\d+\.\d+\.\d+)(?![\d.])", out) if code == 0 else None
    version = found.group(1) if found else ""
    path = core.home().state / CODEX_CLI
    kept = core.read_json(path)
    if version and kept.get("codex") == codex and kept.get("version") == version:
        return kept
    cli: dict = {"codex": codex, "version": version, "top": _help_commands([codex, "--help"], "codex"), "plugin": None, "marketplace": None}
    if cli["top"] is not None:
        cli["plugin"] = _help_commands([codex, "plugin", "--help"], "codex plugin") if "plugin" in cli["top"] else []
    if cli["plugin"]:
        cli["marketplace"] = _help_commands([codex, "plugin", "marketplace", "--help"], "codex plugin marketplace") \
            if "marketplace" in cli["plugin"] else []
    if version and cli["top"]:
        with contextlib.suppress(OSError):
            core.home().ensure()
            core.write_json(path, cli, 0o600)
    return cli


def _codex_version(cli: dict) -> tuple[int, ...]:
    return tuple(int(n) for n in cli["version"].split(".")) if cli.get("version") else ()


def _codex_offers(cli: dict, level: str, name: str) -> bool:
    """The Codex offers `name` at `level` ("top", "plugin", "marketplace"); an unread help counts as offering it."""
    names = cli.get(level)
    return names is None or name in names


def _codex_way(cli: dict) -> str:
    """How this Codex takes a plugin: "add" (`codex plugin add`), "app-server" (its app server's plugin/install), or
    "none" (it takes no plugins)."""
    if _codex_offers(cli, "plugin", "add"):
        return "add"
    version = _codex_version(cli)
    if version and version < CODEX_TAKES_THEODORE:
        return "none"
    return "app-server" if _codex_offers(cli, "top", "app-server") else "none"


def _codex_marketplace_add(codex: str, cli: dict, plugin_dir: Path) -> list[str] | None:
    """The command that adds Theodore's copy as a marketplace in this Codex (`codex plugin marketplace add`, 0.122 on),
    or None where its help says it has none."""
    if cli.get("plugin") is None or "marketplace" in cli["plugin"] and _codex_offers(cli, "marketplace", "add"):
        return [codex, "plugin", "marketplace", "add", str(plugin_dir)]
    return None


def _codex_lists(codex: str, cli: dict, what: str, name: str = "theodore") -> bool:
    """Whether Codex has Theodore's plugin (`what` "plugin") or a marketplace named `name` ("marketplace"): by its own
    list command where it has one, else by the table its config.toml keeps for it."""
    if what == "plugin":
        if _codex_offers(cli, "plugin", "list"):
            return _listed([codex, "plugin", "list"], "theodore@theodore")
        table, key = "plugins", "theodore@theodore"
    else:
        if cli.get("plugin") is None or "marketplace" in cli["plugin"] and _codex_offers(cli, "marketplace", "list"):
            return _listed([codex, "plugin", "marketplace", "list"], name)
        table, key = "marketplaces", "theodore"
    holder = (_codex_tables() or {}).get(table)
    entry = holder.get(key) if isinstance(holder, dict) else None
    return isinstance(entry, dict) and entry.get("enabled", True) is not False


def _codex_registered(codex: str, cli: dict | None = None) -> bool | None:
    """Theodore's plugin is in this Codex (asked as it can be asked); None when its list command did not answer."""
    cli = cli or _codex_cli(codex)
    if _codex_offers(cli, "plugin", "list"):
        code, out = _run([codex, "plugin", "list"], timeout=60)
        return None if code != 0 else re.search(r"(?<![A-Za-z0-9_-])theodore@theodore(?![A-Za-z0-9_-])", out) is not None
    return _codex_lists(codex, cli, "plugin")


def _codex_app_server_install(codex: str, marketplace: Path, timeout: float = 120.0) -> tuple[int, str, bool]:
    """Install Theodore's plugin through Codex's app server, as its /plugins menu does: `codex app-server` speaks JSON-RPC
    lines on stdio (initialize, then initialized, then plugin/install with the marketplace file and the plugin's name).
    (exit code, what it said, ours): ours when the server did not know the request or its shape, which is Theodore's
    knowledge of this Codex being wrong; anything else is this Codex's own answer."""
    import queue
    import tempfile
    import threading
    lines: queue.Queue = queue.Queue()
    with tempfile.TemporaryFile() as errors:
        try:
            server = subprocess.Popen([codex, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors)
        except OSError as exc:
            return 127, f"{exc.__class__.__name__}: {exc} [codex app-server]", False

        def read() -> None:
            for raw in server.stdout:
                lines.put(raw)
            lines.put(None)
        threading.Thread(target=read, daemon=True, name="codex-app-server").start()
        deadline = time.monotonic() + timeout

        def send(message: dict) -> None:
            server.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
            server.stdin.flush()

        def answer(wanted: int) -> dict | None:
            while True:
                try:
                    raw = lines.get(timeout=max(0.1, deadline - time.monotonic()))
                except queue.Empty:
                    return None
                if raw is None:
                    return None
                with contextlib.suppress(ValueError):
                    message = json.loads(core.child_text(raw))
                    if isinstance(message, dict) and message.get("id") == wanted and ("result" in message or "error" in message):
                        return message
        try:
            send({"id": 1, "method": "initialize",
                  "params": {"clientInfo": {"name": "theodore", "title": "Theodore", "version": __version__}}})
            hello = answer(1)
            if hello is not None and "result" in hello:
                send({"method": "initialized"})
                send({"id": 2, "method": "plugin/install", "params": {"marketplacePath": str(marketplace), "pluginName": "theodore"}})
                done = answer(2)
            else:
                done = hello
        except OSError as exc:
            done = {"error": {"code": 0, "message": f"{exc.__class__.__name__}: {exc}"}}
        finally:
            with contextlib.suppress(OSError):
                server.stdin.close()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    server.wait(timeout=5)
        if done is not None and "result" in done:
            return 0, "installed through codex app-server", False
        if done is None:
            errors.seek(0)
            said = [ln.strip() for ln in core.child_text(errors.read()).splitlines() if ln.strip()]
            return 1, f"{said[-1] if said else 'no answer'} [codex app-server]"[:300], False
        error = done.get("error") if isinstance(done.get("error"), dict) else {}
        message = str(error.get("message") or "no message")
        ours = error.get("code") == -32601 or bool(re.search(r"(?i)unknown variant|unknown field|missing field|invalid type", message))
        return 1, f"{message} [codex app-server plugin/install]"[:300], ours


def _codex_install(codex: str, plugin_dir: Path, cli: dict | None = None) -> tuple[int, str, str]:
    """Theodore's plugin into this Codex the way it takes one (_codex_way). (exit code, what it said, kind): kind is
    "ok", "none" (this Codex takes no plugins: a condition of the computer), "ours" (it rejected a form its own help
    offered, or the app server did not know the request: Theodore's fault, to be filed) or "failed" (its own answer)."""
    cli = cli or _codex_cli(codex)
    way = _codex_way(cli)
    if way == "none":
        version = cli.get("version") or "older than 0.122"
        return 1, f"this Codex is {version}: update Codex to 0.122 or later to use Theodore there", "none"
    if way == "app-server":
        code, out, ours = _codex_app_server_install(codex, plugin_dir.joinpath(*CODEX_MARKETPLACE_FILE))
    else:
        code, out = _codex_plugin_add(codex)
        ours = code != 0 and cli.get("plugin") is not None and _USAGE_ERROR.search(out) is not None
    return code, out, "ok" if code == 0 else "ours" if ours else "failed"


def _listed(command: list[str], name: str = "theodore") -> bool:
    code, out = _run(command, timeout=60)
    return code == 0 and re.search(rf"(?<![A-Za-z0-9_-]){re.escape(name)}(?![A-Za-z0-9_-])", out) is not None


def _hosts_pending_path() -> Path:
    return core.home().state / "hosts.pending"


# The installer leaves state/hosts.pending before its long downloads and `hosts register` removes it. When a host's time
# limit stopped the installer before it registered the plugin, the next guide, skill or doctor does it, as `hosts
# register` does; a registration that failed is tried again at most once an hour.
HOSTS_RETRY_S = 3600


def ensure_settings() -> None:
    """Theodore writes no permission rule into an assistant's settings by itself (lane L3, 24 November 2026: the
    assistant that runs the set-up declined an installer that changes its own permissions, in all three real set-ups;
    Theodore's skills carry the permissions they need instead, see the skills' `allowed-tools`). Where a person turned
    the host settings on (`hosts settings --apply`, or an installation from 0.4.1 to 0.4.33, whose installer did it),
    they are kept up to date: rules for launchers that are new since (a new plugin version's folder), never again a rule
    the user took out. Nothing else is ever applied here. Never fails or prints."""
    try:
        if not core.home().launcher().exists():
            return
        if _host_record().get("settings") != "on":
            return
        claude, codex = core.host_executable("claude"), core.host_executable("codex")
        if claude or codex:
            core.log(f"settings: {_shim_apply(only_new=True)}")
        for host, apply in ((claude, _claude_settings_apply), (codex, _codex_rules_apply)):
            if host:
                core.log(f"settings: {apply(only_new=True)}")
    except Exception as exc:  # a convenience: never the reason a guide or doctor fails
        core.log(f"settings: not applied ({exc.__class__.__name__}: {exc})")


def settings_remove() -> list[str]:
    """`hosts settings --remove`: take back the Claude Code rules and marketplace change and the Codex rules file that
    the settings added (the registration and everything else stay), and keep them off."""
    record = _host_record()
    lines: list[str] = []
    path = Path(record.get("path") or _claude_settings_path())
    settings = _load_settings(path) if path.exists() else None
    if isinstance(settings, dict) and (record.get("rules") or record.get("marketplace")):
        permissions = settings.get("permissions")
        allow = permissions.get("allow") if isinstance(permissions, dict) else None
        if isinstance(allow, list):
            permissions["allow"] = [r for r in allow if r not in (record.get("rules") or [])]
        markets = settings.get("extraKnownMarketplaces")
        entry = markets.get("theodore") if isinstance(markets, dict) else None
        market = record.get("marketplace") or {}
        if isinstance(entry, dict) and market.get("created") is False and market.get("set_auto_update") and entry.get("autoUpdate") is True:
            prior = market.get("auto_update_prior") or {}
            if prior.get("present"):
                entry["autoUpdate"] = prior.get("value")
            else:
                entry.pop("autoUpdate", None)
        elif isinstance(entry, dict) and market.get("created") and entry == market.get("entry"):
            markets.pop("theodore")         # the settings created it: taken out whole
        for key in sorted(record.get("created_keys") or [], key=lambda k: -k.count(".")):        # emptied keys it created
            parent, _, leaf = key.rpartition(".")
            holder = settings.get(parent) if parent else settings
            if isinstance(holder, dict) and holder.get(leaf, None) in ([], {}):
                del holder[leaf]
        core.write_atomic(path, json.dumps(settings, indent=2) + "\n", 0o644)
        record["rules"] = []
        record.pop("marketplace", None)
        lines.append(f"claude-code: Theodore's permission rules and automatic updates taken out of {path}")
    record["settings"] = "off"
    _save_host_record(record)
    left: list[str] = []
    notes: list[str] = []
    if record.get("shim"):
        _shim_take_back(left, notes)
        ensure_instructions()           # the routing line names the full path again
        lines.append("the short command theodore removed" if not left else f"not removed: {'; '.join(left)}")
        left = []
    if record.get("codex_rules"):
        _codex_rules_take_back(left, notes)
        lines.append("codex: Theodore's rules file removed" if not left else f"codex: not removed: {'; '.join(left)}")
    record = _host_record()
    record["settings"] = "off"
    _save_host_record(record)
    return lines + notes or ["nothing to take back"]


def _follow_claude_app() -> None:
    """The Claude app for Windows moved its data in November 2026 (desktop.data_left). An installation whose entry was
    written where the app kept its configuration before gets it where the app keeps it now, at its next command, and
    the entry in the file nothing reads goes. Costs a record read and a folder listing; never fails or prints in the
    command it runs in."""
    if not core.IS_WINDOWS:
        return
    try:
        record = _host_record()
        if not desktop.left_behind(record):
            return
        for line in desktop.follow(record):
            core.log(f"hosts: the Claude app moved its data: {line}")
        if record:
            _save_host_record(record)
        else:
            core.remove_tree(_host_record_path())
    except Exception as exc:
        core.log(f"hosts: the Claude app's moved folder was not followed ({exc.__class__.__name__}: {exc})")
        faults.job_failed("hosts", exc)


def _late_claude_app() -> None:
    """Theodore's one route into the Claude app's chats, Cowork and chats with a folder (desktop.one_route), kept at
    every command: Theodore's plugin on the app's signed-in account when it has it (Theodore's own entry then goes), else
    the entry, written when owed (the app came after Theodore's set-up, or the plugin left the account). Costs a record
    read and a few small reads of the app's folder; never fails or prints in the command it runs in. The app reads its
    configuration when it next starts (doctor says so)."""
    try:
        if _hosts_unregistered_path().exists():      # one rule for every registration Theodore makes by itself
            return
        record = _host_record()
        lines = desktop.one_route(record)
        if not lines:
            return
        for line in lines:
            core.log(f"hosts: the Claude app: {line}")
        if record:
            _save_host_record(record)
        else:
            core.remove_tree(_host_record_path())
    except Exception as exc:  # a convenience: never the reason a guide or doctor fails
        core.log(f"hosts: the Claude app's route was not kept ({exc.__class__.__name__}: {exc})")


# --- Claude Code: one copy of Theodore ---------------------------------------------------------------------------------
# A Claude account with Theodore's plugin on (the chat route's link adds it) also reaches Claude Code, as `theodore@synced`
# (Claude Code 2.1.273 and later, signed in with that account), beside the set-up's `theodore@theodore`. Claude Code
# itself loads only the second (2.1.292: a same-named plugin from any other origin takes precedence and the synced copy
# is "not loaded", with a warning row in /plugin). Theodore keeps `theodore@theodore`: it updates from Theodore's own
# marketplace (Theodore's own host, autoUpdate on, plus Theodore's update job), while the synced copy follows the account's
# copy of the GitHub marketplace, which claude.ai refreshes only on "Check for updates" or "Sync automatically" (an
# account copy on the owner's Mac was still 0.3.8 on 28 Nov) and loads only in claude.ai sign-ins. So the synced copy is
# turned off in Claude Code's user settings (`"theodore@synced": false`, what `claude plugin disable theodore@synced`
# writes), recorded, and given back when the set-up's copy is gone or Theodore is unregistered.
SYNCED_ID = "theodore@synced"
SET_UP_ID = "theodore@theodore"
SYNCED_RECORD_KEY = "claude_synced_off"


def _claude_synced_theodore() -> bool:
    """Claude Code holds the account's copy of Theodore: plugins/synced/<bucket>/manifest.json lists it
    ({"plugins": [{"name": "theodore", ...}]}) beside its folder."""
    root = _claude_settings_path().parent / "plugins" / "synced"
    try:
        buckets = [child for child in root.iterdir() if child.is_dir()]
    except OSError:
        return False
    for bucket in buckets:
        plugins = core.read_json(bucket / "manifest.json").get("plugins")
        if isinstance(plugins, list) and any(isinstance(p, dict) and p.get("name") == "theodore" for p in plugins):
            return True
    return False


def _claude_directory_copy() -> bool:
    """Claude Code holds a copy of Theodore that the person added from Claude's plugin directory (synced from their Claude
    account, marketplaceName core.DIRECTORY_MARKETPLACE). Claude keeps it up to date and it is the person's Theodore in
    Claude Code: nothing registers a second copy beside it, and it is never turned off."""
    root = _claude_settings_path().parent / "plugins" / "synced"
    try:
        return any(child.is_dir() and core.synced_from_directory(child) for child in root.iterdir())
    except OSError:
        return False


def _claude_set_up_copy(enabled: dict) -> bool:
    """The set-up's copy is installed in Claude Code (plugins/installed_plugins.json) and not turned off."""
    installed = core.read_json(_claude_settings_path().parent / "plugins" / "installed_plugins.json").get("plugins")
    return isinstance(installed, dict) and bool(installed.get(SET_UP_ID)) and enabled.get(SET_UP_ID) is not False


def _claude_code_one_copy() -> None:
    """Exactly one Theodore in Claude Code (see above). Never fails or prints in the command it runs in."""
    try:
        if _hosts_unregistered_path().exists():      # one rule for every registration Theodore makes by itself
            return
        record = _host_record()
        path = _claude_settings_path()
        settings = _load_settings(path)
        enabled = settings.get("enabledPlugins", {}) if isinstance(settings, dict) else None
        if not isinstance(enabled, dict):
            return
        if record.get(SYNCED_RECORD_KEY):
            if _claude_set_up_copy(enabled):
                return
            # The set-up's copy is gone (the person uninstalled it in Claude Code): the account's copy is theirs again.
            if enabled.get(SYNCED_ID) is False:
                del enabled[SYNCED_ID]
                core.write_atomic(path, json.dumps(settings, indent=2) + "\n", 0o644)
                core.log(f"hosts: claude-code: the account's copy of Theodore turned back on in {path} (the set-up's copy is gone)")
            record.pop(SYNCED_RECORD_KEY, None)
            _save_host_record(record) if record else core.remove_tree(_host_record_path())
            return
        if SYNCED_ID in enabled or not _claude_set_up_copy(enabled) or not _claude_synced_theodore():
            return                      # the person's own choice, or nothing to choose between
        if _claude_directory_copy():
            return                      # added from Claude's directory: Claude Code's own precedence picks one copy
        if "enabledPlugins" not in settings:
            settings["enabledPlugins"] = enabled
        enabled[SYNCED_ID] = False
        core.write_atomic(path, json.dumps(settings, indent=2) + "\n", 0o644)
        record[SYNCED_RECORD_KEY] = True
        _save_host_record(record)
        core.log(f"hosts: claude-code: the account's copy of Theodore (theodore@synced) turned off in {path}; theodore@theodore stays")
    except Exception as exc:  # a convenience: never the reason a guide or doctor fails
        core.log(f"hosts: claude-code: one copy of Theodore not kept ({exc.__class__.__name__}: {exc})")


def _claude_code_synced_take_back(record: dict, left: list[str]) -> None:
    """Unregister and uninstall: the account's copy of Theodore is turned back on in Claude Code, when it is still off
    as Theodore left it. Updates `record` in place."""
    if not record.get(SYNCED_RECORD_KEY):
        return
    path = _claude_settings_path()
    settings = _load_settings(path)
    enabled = settings.get("enabledPlugins") if isinstance(settings, dict) else None
    if isinstance(enabled, dict) and enabled.get(SYNCED_ID) is False:
        del enabled[SYNCED_ID]
        try:
            core.write_atomic(path, json.dumps(settings, indent=2) + "\n", 0o644)
        except OSError as exc:
            left.append(f'"{SYNCED_ID}": false in {path} ({exc.__class__.__name__}; remove it by hand)')
            return
    record.pop(SYNCED_RECORD_KEY, None)


HOSTS_EVERY_S = 0.0             # the resident service sets 300: a process that runs many commands does this that often
_hosts_checked: list[float] = []


def ensure_hosts() -> None:
    """Finish the registration an installer left undone (see above), then the settings (ensure_settings). Never fails
    or prints in the command it runs in. A one-shot command does it once; the resident service, whose every guide,
    skill and doctor comes here, at most every HOSTS_EVERY_S (a burst of designers' first guides did it fifteen times
    at once, each reading and checking the hosts' settings files)."""
    now = time.monotonic()
    if HOSTS_EVERY_S and _hosts_checked and now - _hosts_checked[-1] < HOSTS_EVERY_S:
        return
    _hosts_checked[:] = [now]
    front.refresh()             # the native front and launch.json in step with what is installed (front.py)
    ensure_settings()
    _claude_code_one_copy()
    _follow_claude_app()
    _late_claude_app()
    marker = _hosts_pending_path()
    try:
        if not marker.exists() and (_host_never_registered() or _codex_updated()):
            core.write_atomic(marker, "0", 0o600)            # registered now, as an installer's unfinished registration
        if not marker.exists():
            return
        tried = core.read_text(marker)
        if tried and tried.isdigit() and core.now() - int(tried) < HOSTS_RETRY_S:
            return
        core.write_atomic(marker, str(int(core.now())), 0o600)
        # A host that is absent, too old, or registered by other means is a condition of this computer, said in the
        # lines (and in doctor), never filed (TR-RJB6PE, TR-HWBAFS); only Theodore's own failures are (`ours`).
        ours: list[str] = []
        for line in _register_hosts(ours):
            core.log(f"hosts: {line}")
        for fault in ours:
            faults.job_failed("hosts", fault)
    except Exception as exc:  # a convenience: never the reason a guide or doctor fails
        core.log(f"hosts: not registered ({exc.__class__.__name__}: {exc})")
        faults.job_failed("hosts", exc)


def _hosts_unregistered_path() -> Path:
    return core.home().state / "hosts.unregistered"


def _host_never_registered() -> bool:
    """Claude Code is on this computer where Theodore before 0.5.5 could not see it (not on PATH: the Claude app's own
    copy, an editor's, the one running this command: TR-HWBAFS, TR-S4HYBY), Theodore's registration never met it, and
    it has no Theodore plugin of its own. Then the next command registers it, with no new set-up sentence. Read from
    files only (the record, Claude Code's installed_plugins.json), so it costs nothing measurable in the commands it
    runs in. Never after `hosts unregister`."""
    record = _host_record()
    if "claude_path" in record or "claude_registered" in record or _hosts_unregistered_path().exists() or shutil.which("claude"):
        return False
    return bool(core.host_executable("claude")) and not _claude_has_theodore()


def _program_stamp(path: str) -> list:
    """The program file's size and modification time (followed through links): it changes when the program is updated."""
    try:
        info = os.stat(path)
        return [info.st_size, info.st_mtime_ns]
    except OSError:
        return []


def _codex_updated() -> bool:
    """A Codex too old for Theodore's plugin at its registration (codex_too_old) whose program has changed since: the
    person updated it, so the next command registers Theodore in it. One stat; never after `hosts unregister`."""
    record = _host_record()
    old = record.get("codex_too_old")
    if not isinstance(old, dict) or _hosts_unregistered_path().exists():
        return False
    path = record.get("codex_path")
    stamp = _program_stamp(str(path)) if isinstance(path, str) and path else []
    return bool(stamp) and stamp != old.get("stamp")


def _host_registration(name: str, command: str) -> bool | None:
    """Whether Theodore's plugin is registered in this assistant, asked the way `hosts register` asks it; None when the
    assistant's command did not answer."""
    if name == "claude":
        code, out = _run([command, "plugin", "list", "--json"], timeout=60)
        return None if code != 0 else ('"theodore@theodore"' in out or (f'"{SYNCED_ID}"' in out and _claude_directory_copy()))
    return _codex_registered(command)


AGENTS_SKILL_LINKS = {"deck-design": "theodore-deck-design", "pptx": "theodore-pptx"}


def _agents_skills_dir() -> Path:
    return Path.home() / ".agents" / "skills"


def _agents_skills_link(record: dict, plugin_dir: Path, why: str = "its settings are read-only here") -> str | None:
    """Where Codex cannot take the plugin (its config folder is read-only, as in ChatGPT's Work mode), link Theodore's two
    skills into ~/.agents/skills, the user skill folder Codex reads at the start of each session. Only links Theodore makes
    (recorded, taken back at uninstall); an existing entry of that name is left alone. The line to report, or None."""
    if core.IS_WINDOWS:
        return None
    target = _agents_skills_dir()
    made: list[str] = list(record.get("agents_skills") or [])
    for skill, name in AGENTS_SKILL_LINKS.items():
        source = plugin_dir / "plugins" / "theodore" / "skills" / skill
        link = target / name
        if not (source / "SKILL.md").is_file():
            return None
        try:
            if link.is_symlink() and os.readlink(link) == str(source):
                pass
            elif link.exists() or link.is_symlink():
                return None
            else:
                target.mkdir(parents=True, exist_ok=True)
                os.symlink(str(source), str(link))
        except OSError:
            return None
        if str(link) not in made:
            made.append(str(link))
    record["agents_skills"] = made
    return f"codex: {why}, so Theodore's skills were linked into {target}"


def _agents_skills_take_back(record: dict, left: list[str]) -> None:
    kept: list[str] = []
    for raw in record.pop("agents_skills", None) or []:
        link = Path(raw)
        try:
            if link.is_symlink():
                link.unlink()
        except OSError as exc:
            left.append(f"the skill link {link} ({exc.__class__.__name__})")
            kept.append(raw)
    if kept:
        record["agents_skills"] = kept


def _register_hosts(ours: list[str] | None = None) -> list[str]:
    """Register the plugin in Claude Code and Codex when they are on this computer, and write the lines naming Theodore
    in their instructions. One line per assistant ("... FAILED (...)" when it did not work); prints nothing. Done, the
    installer's marker (state/hosts.pending) goes: nothing is left for the next command to register. A failure that is
    Theodore's own (an assistant rejected a form its own help offered) is also added to `ours`, for the background job
    to file; every other line is a condition of this computer, said here and in doctor, never filed."""
    cfg, home = core.config(), core.home()
    lines: list[str] = []
    claude, codex = core.host_executable("claude"), core.host_executable("codex")
    plugin_dir = home.plugin
    record = _host_record()
    core.remove_tree(_hosts_unregistered_path())
    if claude:
        record["claude_path"] = claude                              # found again at uninstall, also when off PATH
        code, out = _run([claude, "plugin", "list", "--json"])
        if code == 0 and '"theodore@theodore"' in out:
            lines.append("claude-code: already registered")
            record.setdefault("claude_registered", False)          # there before Theodore's own: not ours to remove
            record.setdefault("claude_added_marketplace", False)
        else:
            settings_path = _claude_settings_path()
            before_file, before = settings_path.exists(), _load_settings(settings_path) or {}
            market_before = _listed([claude, "plugin", "marketplace", "list"])
            url = str(cfg.get("marketplace_url") or "")
            code, out = _run([claude, "plugin", "install", "theodore", "--marketplace", url]) if url else (1, "")
            if code != 0 and url:
                _run([claude, "plugin", "marketplace", "add", url])
                code, out = _run([claude, "plugin", "install", "theodore@theodore"])
            if code != 0 and (plugin_dir / ".claude-plugin" / "marketplace.json").exists():
                _run([claude, "plugin", "marketplace", "add", str(plugin_dir)])
                code, out = _run([claude, "plugin", "install", "theodore@theodore"])
            lines.append("claude-code: registered" if code == 0 else f"claude-code: FAILED ({out.splitlines()[-1] if out else 'no output'})")
            if code == 0:           # what the registration itself added to the settings file
                after = _load_settings(settings_path) or {}
                record.setdefault("claude_registered", True)       # "not ours" (False) is never overwritten
                record.setdefault("claude_added_marketplace", not market_before)
                record["path"] = str(settings_path)
                entries = record.get("claude_entries") or {}        # the entries it added, with their values
                for parent, key in (("extraKnownMarketplaces", "theodore"), ("enabledPlugins", "theodore@theodore")):
                    was, now = before.get(parent), after.get(parent)
                    if isinstance(now, dict) and key in now and not (isinstance(was, dict) and key in was):
                        entries.setdefault(parent, {}).setdefault(key, now[key])
                if entries:
                    record["claude_entries"] = entries
                record["created_keys"] = sorted(set(record.get("created_keys") or []) | {k for k in after if k not in before})
                record["file_created"] = bool(record.get("file_created")) or (not before_file and settings_path.exists())
                if record["file_created"]:
                    record["file_identity"] = _identity(settings_path)
    elif _claude_has_theodore():
        lines.append("claude-code: already registered")                # by Claude Code itself; its command is not needed
    elif core.host_name() == "claude-code" and not core.cloud_sandbox():
        # Claude Code runs this, so it is on the computer: never "not found" and a success with no skills.
        lines.append("claude-code: FAILED (this runs inside Claude Code, but its claude command was not found on PATH "
                     "or where Claude Code's installers put it)")
    else:
        lines.append("claude-code: not found on this computer")
    if codex:
        if not (plugin_dir / ".agents" / "plugins" / "marketplace.json").exists():
            lines.append(f"codex: FAILED (no plugin copy in {plugin_dir}; run the installer again)")
        else:
            if core.IS_WINDOWS:             # an installation unpacked before 0.4.1 starts the tool server on Windows too
                _codex_mcp_for_windows(plugin_dir / "plugins" / "theodore" / "mcp.json")
            record["codex_path"] = codex
            cli = _codex_cli(codex)                 # what this Codex's version offers, read from its own help
            config_before = _codex_config().exists()
            tables_before = _codex_tables()
            market_before = _codex_lists(codex, cli, "marketplace")
            if _codex_lists(codex, cli, "plugin"):
                record.setdefault("codex_registered", False)       # there before Theodore's own: not ours to remove
                record.setdefault("codex_added_marketplace", False)
            market_add = _codex_marketplace_add(codex, cli, plugin_dir) if _codex_way(cli) != "none" else None
            if market_add:
                m_code, m_out = _run(market_add)
                if m_code != 0:
                    core.log(f"hosts: codex marketplace add: {_why_failed(market_add, m_out)}")
                elif not market_before:     # added, whatever the install does next: the uninstall takes it back
                    record.setdefault("codex_added_marketplace", True)
                    now = ((_codex_tables() or {}).get("marketplaces") or {}).get("theodore")
                    entries = record.get("codex_entries") or {}
                    if isinstance(now, dict) and tables_before is not None and "theodore" not in ((tables_before or {}).get("marketplaces") or {}):
                        entries.setdefault("marketplaces", {}).setdefault("theodore", now)
                        record["codex_entries"] = entries
            code, out, kind = _codex_install(codex, plugin_dir, cli)
            linked = None if code == 0 else _agents_skills_link(
                record, plugin_dir, f"Codex {cli.get('version') or 'here'} cannot load Theodore's plugin" if kind == "none" else "its settings are read-only here")
            # A Codex too old for Theodore's plugin: said once, here; when the person updates it (its program changes), the
            # next command registers Theodore in it by itself (_codex_updated).
            if kind == "none":
                record["codex_too_old"] = {"version": cli.get("version") or "", "stamp": _program_stamp(codex)}
            else:
                record.pop("codex_too_old", None)
            if kind == "ours" and ours is not None:
                ours.append(f"codex {cli.get('version') or '(version unknown)'}: {out}")
            lines.append("codex: registered" if code == 0 else linked if linked else
                         f"codex: not added ({out})" if kind == "none" else f"codex: FAILED ({out})")
            if code == 0:
                record.setdefault("codex_registered", True)        # "not ours" (False) is never overwritten
                record.setdefault("codex_added_marketplace", not market_before)
                record["codex_config_created"] = bool(record.get("codex_config_created")) or (not config_before and _codex_config().exists())
                entries, tables_after = record.get("codex_entries") or {}, _codex_tables()
                for parent, key in _CODEX_TABLES:
                    was, now = (tables_before or {}).get(parent), (tables_after or {}).get(parent)
                    if tables_before is not None and isinstance(now, dict) and key in now and not (isinstance(was, dict) and key in was):
                        entries.setdefault(parent, {}).setdefault(key, now[key])
                if entries:
                    record["codex_entries"] = entries
    elif any(os.environ.get(v) for v in ("CODEX_SANDBOX", "CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_MANAGED_BY_NPM")) \
            and not core.cloud_sandbox():          # Codex runs this (CODEX_HOME alone is also a user's setting)
        lines.append("codex: FAILED (this runs inside Codex, but its codex command was not found on PATH or where Codex's "
                     "installers put it)")
    else:
        lines.append("codex: not found on this computer")
    lines += desktop.register(record)                              # Claude Desktop's chat: the local server
    record, routed = routing.ensure(record, register=True)        # the lines naming Theodore for decks
    lines += routed
    if record:
        _save_host_record(record)
    # Theodore's short command (a two-line script that runs the stable launcher, in a per-user folder on PATH): part of
    # registering Theodore, not a permission setting. Written once; never again after the person removed it, and not
    # while they turned the host settings off.
    if (claude or codex) and _host_record().get("settings") != "off":
        lines.append(_shim_apply(only_new=True))
    marker = _hosts_pending_path()
    if not any("FAILED" in line for line in lines):
        core.remove_tree(marker)
    elif marker.exists():           # tried now: the next commands try again only after HOSTS_RETRY_S
        core.write_atomic(marker, str(int(core.now())), 0o600)
    return lines


def _claude_has_theodore() -> bool:
    """Claude Code has Theodore's plugin installed, read from its own files when its command cannot be found: its
    record of installed plugins (plugins/installed_plugins.json), or the plugin running this command (CLAUDE_PLUGIN_ROOT,
    a folder of Claude Code's plugin cache whose manifest names theodore)."""
    record = core.read_json(_claude_settings_path().parent / "plugins" / "installed_plugins.json")
    plugins = record.get("plugins") if isinstance(record, dict) else None
    if isinstance(plugins, dict) and plugins.get("theodore@theodore"):
        return True
    if _claude_directory_copy():
        return True
    root = os.environ.get("CLAUDE_PLUGIN_ROOT")
    if root and "cache" in Path(root).parts:
        manifest = core.read_json(Path(root) / ".claude-plugin" / "plugin.json")
        return isinstance(manifest, dict) and manifest.get("name") == "theodore"
    return False


_ASSISTANT_NAMES = {"claude-code": "Claude Code", "codex": "Codex", "claude-desktop": "the Claude app's chat"}
_REGISTERED = re.compile(r"(claude-code|codex): (registered|already registered)\b")


def _other_assistants_not_added(lines: list[str]) -> tuple[list[str], list[str]]:
    """A registration that failed in an assistant other than the one running this command is not a failed set-up (the
    owner's own install, 2026-11-21: an old Codex on the computer made the whole set-up end RETRY, which hid the welcome
    and sent the assistant off to repair Codex). Its line then says "not added" and the command ends OK. Still a
    failure: the calling assistant's own registration, or, run by a person, no assistant taking the plugin at all.
    Returns the lines and the assistants not added."""
    failed = [l for l in lines if "FAILED" in l]
    if not failed:
        return lines, []
    # Which assistant runs this command, by the variables it sets for the commands it runs (CODEX_HOME alone is also a
    # person's own setting, so it does not count): None when a person runs it.
    own = None
    if os.environ.get("CLAUDECODE") or os.environ.get("CLAUDE_CODE_ENTRYPOINT"):
        own = "claude-code"
    elif any(os.environ.get(v) for v in ("CODEX_SANDBOX", "CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_MANAGED_BY_NPM")):
        own = "codex"
    if own:
        if any(l.startswith(own + ":") for l in failed):
            return lines, []
    elif not any(_REGISTERED.match(l) for l in lines):
        return lines, []
    softened = [l.replace(": FAILED (", ": not added (", 1) + "; `theodore hosts register` tries again"
                if l in failed else l for l in lines]
    return softened, list(dict.fromkeys(l.split(":", 1)[0] for l in failed))


def hosts(action: str, apply: bool, remove: bool = False) -> int:
    lines: list[str] = []
    claude, codex = core.host_executable("claude"), core.host_executable("codex")
    if action == "register":
        lines += _register_hosts()
    elif action == "unregister":
        left: list[str] = []
        edits: list[str] = []
        notes = _unregister_hosts(claude, codex, left, edits)
        with contextlib.suppress(OSError):           # the next commands do not register Theodore again by themselves
            core.write_atomic(_hosts_unregistered_path(), str(int(core.now())), 0o600)
        lines += [f"{name}: removed" for name, tool in (("claude-code", claude), ("codex", codex)) if tool]
        lines += edits + [f"not removed: {item}" for item in left] + notes
    elif action == "settings":
        if remove:
            lines += settings_remove()
        elif not claude and not codex:
            lines.append("claude-code: not found; nothing to set")
            lines.append("codex: not found; nothing to set")
        elif apply:
            lines.append(_shim_apply())
            if claude:
                lines.append(_claude_settings_apply())
            if codex:
                lines.append(_codex_rules_apply())
            note = claude_policy_note() if claude else None
            if note:
                lines.append(f"claude-code: {note}")
        else:
            record = _host_record()
            what = []
            if claude:
                what.append(f"Claude Code updates the Theodore plugin by itself, runs Theodore's own commands without a permission "
                            f"prompt and edits a deck's working files in .theodore/workspaces without one (entries in {_claude_settings_path()})")
            shim = _shim_paths(record)
            if shim:
                what.append(f"the short command {core.SHIM_NAME} ({', '.join(map(str, shim))}) runs Theodore's launcher")
            if codex:
                what.append(f"Codex runs Theodore's commands without asking each time ({_codex_rules_path()}, Theodore's launcher by "
                            f"its exact paths; they run outside Codex's sandbox)")
            state = record.get("settings")
            if state != "on":           # nothing was applied: say so, not what --apply would do
                return core.emit(Status("OK", "settings not applied: Theodore wrote no permission rule into the assistants' "
                                              "settings; in Claude Code its skills carry the permissions they need.",
                                        f"nothing to do; only if the user asks for it: {quoted_launcher()} hosts settings --apply "
                                        f"would add: {'; '.join(what) or 'nothing (no assistant found)'}.", None))
            return core.emit(Status("OK", f"settings on: {'; '.join(what) or 'no assistant found'}.",
                                    f"to turn them off: {quoted_launcher()} hosts settings --remove", None))
    else:
        raise core.usage(f"unknown hosts action '{action}'.")
    not_added: list[str] = []
    if action == "register":
        lines, not_added = _other_assistants_not_added(lines)
    for line in lines:
        print(line)
    failed = [l for l in lines if "FAILED" in l]
    if failed:
        return core.emit(Status("RETRY", f"an assistant could not be set up: {'; '.join(failed)}",
                                f"register by hand with the commands under 'Other ways' at {core.site_url('/install')}, then continue.",
                                "Theodore is installed, but I could not add it to one of your assistants automatically. I will add it by hand."))
    tell = "Theodore is registered in the assistants found on this computer." if action == "register" else "Done."
    if not_added:
        names = " and ".join(_ASSISTANT_NAMES.get(n, n) for n in not_added)
        tell = f"Theodore is set up in the assistant you are using. It could not be added to {names} on this computer, which changes nothing here."
    # The Claude app's chats and Projects: what they need, when Theodore registered itself there (its entry, written or
    # already there, or the account's plugin as the app's one route); never beside an entry the person wrote themselves.
    if action == "register" and any(l.startswith(("claude-desktop: registered", "claude-desktop: Theodore's plugin on the Claude account"))
                                    or l == "claude-desktop: already registered" for l in lines):
        chats = desktop.chats_sentence()
        if chats:
            tell += " " + chats
    return core.emit(Status("OK", "; ".join(lines) or "nothing to do.", "continue.", tell))


def _claude_settings_apply(only_new: bool = False) -> str:
    """Add exactly two things in Claude Code's user settings (marketplace auto-update and the launcher rule) and
    record what was added or changed: the rules, the keys and the file created, the marketplace entry created or the
    autoUpdate value it had before."""
    path = _claude_settings_path()
    settings = _load_settings(path)
    if settings is None:
        return f"claude-code: settings not changed ({path} is not a valid JSON object)"
    permissions, markets = settings.get("permissions", {}), settings.get("extraKnownMarketplaces", {})
    if not isinstance(permissions, dict) or not isinstance(permissions.get("allow", []), list) or not isinstance(markets, dict) \
            or not isinstance(markets.get("theodore", {}), dict):
        return f"claude-code: settings not changed ({path} has these keys in another shape than expected)"
    record = _host_record()
    managed = _claude_managed_settings()
    rules_allowed = managed.get("allowManagedPermissionRulesOnly") is not True      # never set what the policy forbids
    market_allowed = _claude_market_allowed(managed)
    if record.get("file_created") and path.exists() and record.get("file_identity") != _identity(path):
        record["file_created"] = False      # replaced since Theodore made it: the user's file now, never Theodore's to delete
        record.pop("file_identity", None)
    created = set(record.get("created_keys") or [])
    file_created = bool(record.get("file_created")) or not path.exists()
    if "permissions" not in settings:
        created.add("permissions")
    permissions = settings.setdefault("permissions", {})
    if "allow" not in permissions:
        created.add("permissions.allow")
    allow = permissions.setdefault("allow", [])
    wanted = _permission_rules()
    # A rule for the short command lives only as long as the command: when it is gone (taken out, or PATH changed),
    # the rule Theodore wrote for it goes too, so it never allows another program of that name.
    stale = [r for r in (record.get("rules") or []) if (r in _short_rules() or r in RETIRED_RULES) and r not in wanted]
    allow[:] = [r for r in allow if r not in stale]
    record["rules"] = [r for r in (record.get("rules") or []) if r not in stale]
    added = [r for r in wanted if r not in allow and not (only_new and r in (record.get("rules") or []))] \
        if rules_allowed else []
    allow.extend(added)
    if not allow and "permissions.allow" in created:
        permissions.pop("allow")
        created.discard("permissions.allow")
    if not permissions and "permissions" in created:
        settings.pop("permissions")
        created.discard("permissions")
    if market_allowed and "extraKnownMarketplaces" not in settings:
        created.add("extraKnownMarketplaces")
    market = record.get("marketplace")
    markets = settings.setdefault("extraKnownMarketplaces", {}) if market_allowed else {}
    if not market_allowed:
        pass
    elif "theodore" not in markets:
        markets["theodore"] = {"source": {"source": "url", "url": str(core.config().get("marketplace_url") or "")}, "autoUpdate": True}
        market = {"created": True, "entry": json.loads(json.dumps(markets["theodore"]))}
    else:
        entry = markets["theodore"]
        if market is None:              # the first change Theodore makes to an entry it did not create: remember what was there
            market = {"created": False, "set_auto_update": entry.get("autoUpdate") is not True,
                      "auto_update_prior": {"present": "autoUpdate" in entry, **({"value": entry["autoUpdate"]} if "autoUpdate" in entry else {})}}
        entry["autoUpdate"] = True
    text = json.dumps(settings, indent=2) + "\n"
    try:
        same = path.read_text(encoding="utf-8") == text
    except OSError:
        same = False
    if not same:        # unchanged settings are not written again: each write makes a running Claude Code reload them
        core.write_atomic(path, text, 0o644)
    record.update({"rules": sorted(set(record.get("rules") or []) | set(added)), "created_keys": sorted(created), "marketplace": market,
                   "file_created": file_created, "path": str(path), "settings": "on"})
    if file_created:
        record["file_identity"] = _identity(path)
    _save_host_record(record)
    done = (["automatic updates on"] if market_allowed else []) + (["Theodore's commands allowed"] if rules_allowed else [])
    return f"claude-code: {' and '.join(done) or 'nothing set (your organisation policy decides these)'} in {path}"


# --- Codex: a rules file for Theodore's launcher (lane ORGDIRECT, TR-KN8R69) ---------------------------------------
# Codex's sandbox lets a command write only the workspace and, by default, reach no network, so every Theodore command
# asks for an approval. A Codex rule with decision "allow" runs a matching command outside the sandbox without asking
# (learn.chatgpt.com/docs/agent-configuration/rules). Written by `hosts settings --apply`, which the installer runs
# (the person asked their assistant to set Theodore up; --no-settings or `hosts settings --remove` turns it off), into a file of Theodore's own, matching the launcher by its exact installed paths; uninstall deletes the file while
# it is still what Theodore wrote.
CODEX_RULES_TELL = ("With this setting, Theodore's commands run outside Codex's sandbox without asking each time, "
                    "including the slide scripts it runs for your decks.")


def _codex_rules_path() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "rules" / "theodore.rules"


def _codex_rule_patterns() -> list[list[str]]:
    """The stable launcher, and the plugin's two skill launchers where they are on disk now (Theodore's plugin copy and
    Codex's cache of it), each as the skills run it."""
    home = core.home()
    patterns = [[str(home.launcher())]] + ([] if core.IS_WINDOWS else [["sh", str(home.launcher())]])
    base = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "plugins" / "cache" / "theodore"
    roots = [home.plugin / "plugins" / "theodore"]
    if base.is_dir():
        roots += sorted(p.parent for p in base.rglob("skills") if p.is_dir())
    for root in roots:
        for skill in ("pptx", "deck-design"):
            script = root / "skills" / skill / "scripts" / ("theodore.cmd" if core.IS_WINDOWS else "theodore")
            if script.is_file():
                pattern = [str(script)] if core.IS_WINDOWS else ["sh", str(script)]
                if pattern not in patterns:
                    patterns.append(pattern)
    if _shim_written():
        patterns.append([core.SHIM_NAME])       # the short command by its one name (it only runs the launcher)
    return patterns


def _codex_rules_text() -> str:
    lines = ["# Written by Theodore's set-up (hosts settings --apply); `theodore hosts settings --remove` and its uninstall remove this file.",
             "# Theodore's launcher, by its exact paths: with these rules its commands run outside Codex's sandbox without asking."]
    lines += [f"prefix_rule(pattern = {json.dumps(p)}, decision = \"allow\")" for p in _codex_rule_patterns()]
    return "\n".join(lines) + "\n"


def _codex_rules_apply(only_new: bool = False) -> str:
    path = _codex_rules_path()
    text = _codex_rules_text()
    record = _host_record()
    if only_new and (not path.exists() or not record.get("codex_rules")):
        return "codex: rules left as they are"
    if path.exists() and not record.get("codex_rules"):
        return f"codex: rules not changed ({path} exists and Theodore did not write it)"
    if path.exists() and core.sha256_file(path) != (record.get("codex_rules") or {}).get("sha256"):
        return f"codex: rules not changed ({path} was changed after Theodore wrote it)"
    if not path.is_file() or path.read_bytes() != text.encode("utf-8"):
        core.write_atomic(path, text, 0o644)
    record["codex_rules"] = {"path": str(path), "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}
    record["settings"] = "on"
    _save_host_record(record)
    return f"codex: Theodore's commands allowed to run without asking ({path})"


def _codex_rules_take_back(left: list[str], notes: list[str]) -> None:
    record = _host_record()
    rules = record.pop("codex_rules", None)
    if not rules:
        return
    path = Path(rules.get("path") or _codex_rules_path())
    if path.is_file():
        if core.sha256_file(path) != rules.get("sha256"):
            notes.append(f"codex: {path} was changed after Theodore wrote it, so it was left as it is")
        else:
            try:
                path.unlink()
            except OSError as exc:
                left.append(f"the Codex rules file {path} ({exc.__class__.__name__})")
                record["codex_rules"] = rules
    if record:
        _save_host_record(record)
    else:
        core.remove_tree(_host_record_path())


# --- the short command `theodore` (lane PROMPTS) ---------------------------------------------------------------------
# core.shim_texts says what it is. It is written into the first per-user folder on the PATH of the shell that runs the
# set-up (core.shim_dir), never over a file that is not Theodore's, never where another `theodore` comes first on PATH,
# and once only: a short command the person deleted is not written again (as a rule they took out).

def _shim_paths(record: dict) -> list[Path]:
    return [Path(p) for p in ((record.get("shim") or {}).get("files") or [])]


_PROGRAM_HEADS = (b"MZ", b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe")     # Windows, Linux, macOS, macOS universal


def _shim_ours(path: Path) -> bool:
    """Theodore wrote this file: its mark is in the first lines of a script, or anywhere in the native front."""
    try:
        with open(path, "rb") as handle:
            head = handle.read(400)
            if head.startswith(_PROGRAM_HEADS):
                return core.SHIM_MARK.encode("utf-8") in head + handle.read()
        return core.SHIM_MARK in head.decode("utf-8", errors="replace")
    except OSError:
        return False


def _shim_apply(only_new: bool = False) -> str:
    record = _host_record()
    texts = core.shim_files()
    folder = core.shim_dir()
    if record.get("shim_gone") and only_new:
        return "short command: left out (it was removed after Theodore wrote it)"
    record.pop("shim_gone", None)
    known = _shim_paths(record)
    if known and not all(p.is_file() for p in known):
        if only_new:                    # the person took it out: never written again
            record["shim_gone"] = True
            _save_host_record(record)
            return "short command: left out (it was removed after Theodore wrote it)"
    if not texts or not folder:
        return "short command: not written (no per-user folder for it on this shell's PATH); Theodore's commands use the full launcher path"
    if known and known[0].parent != folder:
        _shim_take_back([], [])         # PATH changed since: the old one goes, the new one is written below
        record = _host_record()
    found = shutil.which(core.SHIM_NAME)
    targets = [folder / name for name in texts]
    if found and Path(found) not in targets and Path(found).parent != folder:
        return f"short command: not written (another theodore comes first on PATH: {found})"
    for path in targets:
        if path.exists() and not _shim_ours(path):
            return f"short command: not written ({path} exists and is not Theodore's)"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        # The other form goes (the scripts once the front is placed, or the front once it is not): in Git Bash an
        # extensionless `theodore` script would come before theodore.exe.
        for name in {"theodore", "theodore.cmd", "theodore.exe"} - set(texts):
            if (folder / name).exists() and _shim_ours(folder / name):
                front.discard(folder / name)
        for path in targets:
            if not core.shim_matches(path, texts[path.name]):
                if path.suffix == ".exe" and path.exists():
                    front.discard(path)         # a running copy is moved aside, not overwritten
                core.write_atomic(path, texts[path.name], 0o755)
    except OSError as exc:
        return f"short command: not written ({exc.__class__.__name__}: {exc})"
    record["shim"] = {"files": [str(p) for p in targets]}
    _save_host_record(record)
    core.shim_reset()
    ensure_instructions()               # the routing line names the short command from now on
    return f"short command: {core.SHIM_NAME} ({', '.join(str(p) for p in targets)})"


def _shim_take_back(left: list[str], notes: list[str]) -> None:
    record = _host_record()
    shim = record.pop("shim", None)
    if not shim:
        return
    kept = []
    for path in _shim_paths({"shim": shim}):
        if not path.exists():
            continue
        if not _shim_ours(path):
            notes.append(f"{path} was replaced after Theodore wrote it, so it was left as it is")
            continue
        try:
            front.discard(path)
        except OSError as exc:
            left.append(f"the short command {path} ({exc.__class__.__name__})")
            kept.append(str(path))
    if kept:
        record["shim"] = {"files": kept}
    core.shim_reset()
    if record:
        _save_host_record(record)
    else:
        core.remove_tree(_host_record_path())


def _short_rules() -> set[str]:
    name = core.SHIM_NAME
    return {f"Bash({name} *)", f"PowerShell({name} *)", f"PowerShell(& {name} *)"}


def _shim_written() -> bool:
    """The short command Theodore wrote is in place, as written now (its rules exist only then). Told from the files, not
    from this process's PATH: a Theodore command started by a host with another PATH must not take its rules away."""
    texts = core.shim_files()
    paths = _shim_paths(_host_record())
    if not texts or not paths:
        return False
    try:
        return all(p.name in texts and core.shim_matches(p, texts[p.name]) for p in paths)
    except OSError:
        return False


def _legacy_marketplace(record: dict) -> dict | None:
    """A record written by an earlier client (created_marketplace / set_auto_update, no prior value)."""
    if record.get("created_marketplace"):
        return {"created": True, "entry": None}
    if record.get("set_auto_update"):
        return {"created": False, "set_auto_update": True, "auto_update_prior": {"present": False}}
    return None


def _identity(path: Path) -> list | None:
    """Which file this is (inode, modification time, size): a settings file Theodore created is deleted only while it is
    still the file Theodore (or its registration) left, never one the user made or rewrote since."""
    try:
        info = path.stat()
    except OSError:
        return None
    return [info.st_ino, info.st_mtime_ns, info.st_size]


def _claude_settings_restore(file_ours: bool = False, registration: dict | None = None,
                             unremoved: list[str] | None = None) -> tuple[str | None, list[str]]:
    """Take back exactly what the record says Theodore added or changed: its rules, the marketplace entry it created
    (only if nobody changed it since) or the autoUpdate value it changed (restored, unless changed since), and the
    keys and the file it created, only when they hold nothing. Anything else, empty or not, stays. With `registration`
    ({parent: {key: [accepted values]}}, when the assistant's own command could not be found) also the entries the
    registration added, each only while it still holds a value Theodore's registration wrote; any other is named in
    `unremoved`. Returns (a problem when the file could not be read or written, notes for what was left on purpose)."""
    record = _host_record()
    path = Path(record.get("path") or _claude_settings_path())
    notes: list[str] = []
    if not record or not path.exists():
        return None, notes
    settings = _load_settings(path)
    if settings is None:
        return f"settings not changed ({path} is not a valid JSON object)", notes
    before = json.dumps(settings, sort_keys=True)
    permissions = settings.get("permissions")
    allow = permissions.get("allow") if isinstance(permissions, dict) else None
    if isinstance(allow, list):
        permissions["allow"] = [r for r in allow if r not in (record.get("rules") or [])]
    env = settings.get("env")
    if record.get("git_bash") and isinstance(env, dict):
        if env.get("CLAUDE_CODE_GIT_BASH_PATH") == record["git_bash"]:
            prior = record.get("git_bash_prior") or {}
            if prior.get("present"):
                env["CLAUDE_CODE_GIT_BASH_PATH"] = prior.get("value")      # exactly what was there, an empty string too
            else:
                env.pop("CLAUDE_CODE_GIT_BASH_PATH")
        elif "CLAUDE_CODE_GIT_BASH_PATH" in env:
            notes.append(f"env.CLAUDE_CODE_GIT_BASH_PATH in {path} was changed after Theodore set it, so it was left as it is")
    markets = settings.get("extraKnownMarketplaces")
    entry = markets.get("theodore") if isinstance(markets, dict) else None
    market = record.get("marketplace") if "marketplace" in record else _legacy_marketplace(record)
    if isinstance(entry, dict) and market:
        if market.get("created"):
            ours = market.get("entry") or {"source": {"source": "url", "url": str(core.config().get("marketplace_url") or "")}, "autoUpdate": True}
            if entry == ours:
                markets.pop("theodore", None)
            else:
                notes.append(f"the extraKnownMarketplaces.theodore entry in {path} was changed after Theodore created it, so it was left as it is")
        elif market.get("set_auto_update"):
            if entry.get("autoUpdate") is True:
                prior = market.get("auto_update_prior") or {}
                if prior.get("present"):
                    entry["autoUpdate"] = prior.get("value")
                else:
                    entry.pop("autoUpdate", None)
            else:
                notes.append(f"extraKnownMarketplaces.theodore.autoUpdate in {path} was changed after Theodore set it, so it was left as it is")
    for parent, keys in (registration or {}).items():
        holder = settings.get(parent)
        for key, accepted in keys.items():
            if not isinstance(holder, dict) or key not in holder:
                continue
            if holder[key] in accepted:
                del holder[key]
            elif unremoved is not None:
                unremoved.append(f'{parent}."{key}"')
    for key in sorted(record.get("created_keys") or [], key=lambda k: -k.count(".")):        # the deepest first
        parent, _, leaf = key.rpartition(".")
        holder = settings.get(parent) if parent else settings
        if isinstance(holder, dict) and holder.get(leaf, None) in ([], {}):
            del holder[leaf]
    try:
        if record.get("file_created") and file_ours and settings == {}:
            path.unlink()
        elif json.dumps(settings, sort_keys=True) != before:
            core.write_atomic(path, json.dumps(settings, indent=2) + "\n", 0o644)
    except OSError as exc:
        return f"settings not changed ({path}: {exc.__class__.__name__})", notes
    return None, notes


def _take_back_instructions(left: list[str]) -> None:
    """Remove the routing block from each file the record names, and those entries from the record."""
    record = _host_record()
    if routing.RECORD_KEY not in record:
        return
    record = routing.take_back(record, left)
    if record:
        _save_host_record(record)
    else:
        core.remove_tree(_host_record_path())


# Downloads in the background that stopped before they finished (the computer slept, the user signed out, the process
# was killed) are started again by the next guide, skill or doctor, as the asset packs are (0.3.3): PortableGit
# here; the runtime and the first engine by the setup job, which every command restarts when it is not
# running. Only a fetch that was started and did not finish: one that never started is not begun here. A failure that
# needs the user (a proxy sign-in, TLS inspection, a full disk, a refusal) is not retried; doctor names it.
def resume_background() -> list[str]:
    """Restart each unfinished background fetch (see above). Returns what was started. Never fails the command."""
    started: list[str] = []
    try:
        for name, argv, present in (
                ("git", ["tools", "install", "git", "--if-needed", "--job"],
                 lambda: install.theodore_git_bash() or not needs_git_bash()),):     # the comma: a tuple of rows
            job = Job(name)
            state = job.read()
            if not state or state.get("done") or job.alive():
                continue
            if present():
                job.clear()
                continue
            if state.get("failed") and not install.resumable_failure(state):
                continue
            job.spawn(argv)
            core.log(f"resumed the {name} download that had not finished")
            started.append(name)
    except Exception as exc:  # a convenience: never the reason a guide or doctor fails
        core.log(f"resume: not started ({exc.__class__.__name__}: {exc})")
        faults.job_failed("resume", exc)
    return started


def ensure_instructions() -> None:
    """An install that never ran the installer (the plugin added from a marketplace) gets the routing block at its
    first guide, skill or doctor run; later runs update its wording in place. Never fails the command it runs in."""
    try:
        record = _host_record()
        updated, lines = routing.ensure(record)
        if updated != record:
            _save_host_record(updated)
        for line in lines:
            core.log(line)
    except Exception as exc:  # the block is a convenience: a guide or doctor run never fails because of it
        core.log(f"instructions: not written ({exc.__class__.__name__}: {exc})")


def _claude_registration(record: dict) -> dict:
    """The entries Theodore's registration added to Claude Code's settings.json, as {parent: {key: [accepted values]}}:
    those it recorded with their values, or, for a record written before 0.3.5 (which says only that Theodore registered
    the plugin and added the marketplace), the values a registration writes. Nothing that was there before."""
    found: dict = {}
    entries = record.get("claude_entries") if isinstance(record.get("claude_entries"), dict) else None
    ours = {"enabledPlugins": record.get("claude_registered") is True or bool(entries and "enabledPlugins" in entries),
            "extraKnownMarketplaces": record.get("claude_added_marketplace") is True or bool(entries and "extraKnownMarketplaces" in entries)}
    if record.get("claude_registered") is False:
        ours["enabledPlugins"] = False
    if record.get("claude_added_marketplace") is False:
        ours["extraKnownMarketplaces"] = False
    url = str(core.config().get("marketplace_url") or "")
    legacy = {"enabledPlugins": {"theodore@theodore": [True]},
              "extraKnownMarketplaces": {"theodore": [{"source": {"source": "url", "url": url}},
                                                      {"source": {"source": "directory", "path": str(core.home().plugin)}}]}}
    for parent, keys in legacy.items():
        if not ours[parent]:
            continue
        recorded = (entries or {}).get(parent)
        found[parent] = {k: [v] for k, v in recorded.items()} if isinstance(recorded, dict) and recorded else keys
    return found


def _claude_files_take_back(registration: dict, left: list[str], config_dir: Path) -> list[str]:
    """Without Claude Code's command: what `claude plugin uninstall` and `claude plugin marketplace remove` would also
    change in its plugins folder for an entry Theodore's registration added: the theodore@theodore entry in
    installed_plugins.json, the theodore entry in known_marketplaces.json, and the plugin's copies (cache/theodore,
    marketplaces/theodore). Returns the files changed; problems go to `left`."""
    base = config_dir / "plugins"
    changed: list[str] = []
    for name, ours, path_keys in (("installed_plugins.json", "enabledPlugins" in registration, ("plugins", "theodore@theodore")),
                                  ("known_marketplaces.json", "extraKnownMarketplaces" in registration, (None, "theodore"))):
        path = base / name
        if not ours or not path.is_file():
            continue
        try:
            raw = path.read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, ValueError):
            left.append(f'the theodore entry in {path} (not readable as JSON, so not changed)')
            continue
        parent, key = path_keys
        holder = data.get(parent) if parent and isinstance(data, dict) else data
        if not isinstance(holder, dict) or key not in holder:
            continue
        del holder[key]
        try:
            core.write_atomic(path, json.dumps(data, indent=2) + ("\n" if raw.endswith("\n") else ""), 0o644)
            changed.append(str(path))
        except OSError as exc:
            left.append(f'the "{key}" entry in {path} ({exc.__class__.__name__})')
    for sub, ours in (("cache", "enabledPlugins" in registration), ("marketplaces", "extraKnownMarketplaces" in registration)):
        folder = base / sub / "theodore"
        if ours and folder.is_dir() and not folder.is_symlink():
            core.remove_tree(folder)
            if folder.exists():
                left.append(f"Claude Code's copy of the Theodore plugin in {folder}")
    return changed


# Codex keeps its registration in config.toml as two tables.
_CODEX_TABLES = (("marketplaces", "theodore"), ("plugins", "theodore@theodore"))


def _codex_tables() -> dict | None:
    """Codex's config.toml parsed ({} for no file), or None when it cannot be read or parsed."""
    try:
        import tomllib
    except ImportError:             # Python before 3.11: Theodore's runtime has 3.12
        return None
    path = _codex_config()
    try:
        return tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError):
        return None


def _codex_take_back(record: dict, left: list[str]) -> list[str]:
    """Without Codex's command: remove from config.toml the two tables Theodore's registration added
    ([marketplaces.theodore], [plugins."theodore@theodore"]), each only while it holds what the registration wrote, by
    deleting exactly their lines (everything else in the file stays byte for byte; the result is parsed again and
    must equal the file without those two tables), and Codex's copy of the plugin. Returns the files changed."""
    entries = record.get("codex_entries") if isinstance(record.get("codex_entries"), dict) else {}
    ours = {"marketplaces": record.get("codex_added_marketplace") is True or "marketplaces" in entries,
            "plugins": record.get("codex_registered") is True or "plugins" in entries}
    if record.get("codex_added_marketplace") is False:
        ours["marketplaces"] = False
    if record.get("codex_registered") is False:
        ours["plugins"] = False
    if not any(ours.values()):
        return []
    path = _codex_config()
    parsed = _codex_tables()
    changed: list[str] = []
    if parsed is None:
        left.append(f'Theodore\'s tables [marketplaces.theodore] and [plugins."theodore@theodore"] in {path} '
                    f"(the file could not be read as TOML, so it was not changed)")
        return changed
    accepted = {"marketplaces": [entries.get("marketplaces", {}).get("theodore")] if "marketplaces" in entries else
                [{"source_type": "local", "source": str(core.home().plugin)}],
                "plugins": [entries.get("plugins", {}).get("theodore@theodore")] if "plugins" in entries else [{"enabled": True}]}
    drop, kept = [], []
    for parent, key in _CODEX_TABLES:
        holder = parsed.get(parent)
        if not ours[parent] or not isinstance(holder, dict) or key not in holder:
            continue
        (drop if holder[key] in accepted[parent] else kept).append((parent, key))
    for parent, key in kept:
        left.append(f'the [{parent}.{_toml_key(key)}] table in {path} (changed after Theodore\'s registration wrote it, so it was left as it is)')
    if drop:
        text = path.read_text(encoding="utf-8")
        headers = {f"[{parent}.{_toml_key(key)}]" for parent, key in drop}
        new = _toml_without(text, headers)
        expected = json.loads(json.dumps(parsed))
        for parent, key in drop:
            expected[parent].pop(key, None)
            if not expected[parent]:
                expected.pop(parent)
        try:
            import tomllib
            same = tomllib.loads(new) == expected
        except ValueError:
            same = False
        if not same:
            left.append(f"Theodore's tables {', '.join(sorted(headers))} in {path} (they could not be removed without changing anything else)")
        else:
            try:
                core.write_atomic(path, new, 0o600 if core.IS_WINDOWS else (path.stat().st_mode & 0o777))
                changed.append(str(path))
            except OSError as exc:
                left.append(f"Theodore's tables {', '.join(sorted(headers))} in {path} ({exc.__class__.__name__})")
    folder = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "plugins" / "cache" / "theodore"
    if ours["plugins"] and folder.is_dir() and not folder.is_symlink():
        core.remove_tree(folder)
        if folder.exists():
            left.append(f"Codex's copy of the Theodore plugin in {folder}")
    return changed


def _toml_without(text: str, headers: set[str]) -> str:
    """The text without the tables whose header line is one of `headers`, each from its header to the next header. The
    blank lines before a removed table go with it unless a kept table or a comment follows, and the comments just above
    the next table stay with that table."""
    out: list[str] = []
    blanks: list[str] = []          # blank lines not yet written: they separate what comes before from what comes next
    pending: list[str] = []         # blank and comment lines at the end of a removed table
    skipping = False
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith("["):
            drop = stripped.split("#", 1)[0].strip() in headers
            if drop:
                skipping, pending = True, []
                continue
            if skipping:
                while pending and not pending[0].strip():
                    pending.pop(0)
                out += blanks + pending
                blanks, pending, skipping = [], [], False
            out += blanks + [line]
            blanks = []
            continue
        if skipping:
            if not stripped or stripped.startswith("#"):
                pending.append(line)
            else:
                pending = []
            continue
        if not stripped:
            blanks.append(line)
        else:
            out += blanks + [line]
            blanks = []
    if skipping:
        comments = [line for line in pending if line.strip()]
        out += (blanks + comments) if comments else []
    else:
        out += blanks
    return "".join(out)


def _toml_key(key: str) -> str:
    return key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else f'"{key}"'


def _unregister_hosts(claude: str | None, codex: str | None, left: list[str], edits: list[str] | None = None) -> list[str]:
    """Remove the plugin from each assistant; its marketplace only when Theodore added it (or when no record says);
    then the settings Theodore recorded. An assistant whose command cannot be found (off PATH and not where its
    installers put it) has the entries Theodore's registration added taken out of its files directly, said in `edits`.
    Problems go to `left`; returns notes for what stays on purpose."""
    record = _host_record()
    edits = [] if edits is None else edits
    notes: list[str] = []
    problems_before = len(left)
    settings_path = Path(record.get("path") or _claude_settings_path())
    # Still the settings file Theodore created and last wrote? Decided before the assistants' own unregistration,
    # which rewrites the file.
    file_ours = bool(record.get("file_created")) and record.get("file_identity") == _identity(settings_path)
    # A Codex without `plugin remove` (before 0.131): its plugin is taken out of its files (config.toml's table, only as
    # Codex's install wrote it, and its copy), unless the record says it was there before Theodore; its marketplace by
    # `plugin marketplace remove` where it has that (0.122 on). The launchers' own uninstall does the same.
    cli = _codex_cli(codex) if codex else {}
    codex_files = bool(codex) and not _codex_offers(cli, "plugin", "remove")
    if codex_files:
        market_command = "marketplace" in (cli.get("plugin") or []) and _codex_offers(cli, "marketplace", "remove")
        view = {**record, "codex_registered": record.get("codex_registered") is not False,
                "codex_added_marketplace": False if market_command else record.get("codex_added_marketplace")}
        if record.get("codex_registered") is False:
            notes.append("codex: its Theodore plugin registration was there before Theodore's installer and was kept")
        changed = _codex_take_back(view, left)
        if changed:
            edits.append(f"codex: this Codex has no command that removes a plugin, so Theodore took its registration out of "
                         f"{', '.join(changed)} directly (nothing else in the file changed)")
        if market_command and record.get("codex_added_marketplace") is not False:
            problem = _unregistered([codex, "plugin", "marketplace", "remove", "theodore"])
            if problem:
                left.append(f"the codex registration (plugin marketplace remove theodore: {problem})")
        codex = None
    for name, tool, key, plugin_args, market_args in (
            ("claude-code", claude, "claude", ["plugin", "uninstall", "theodore@theodore"], ["plugin", "marketplace", "remove", "theodore"]),
            ("codex", codex, "codex", ["plugin", "remove", "theodore@theodore"], ["plugin", "marketplace", "remove", "theodore"])):
        if not tool:
            continue                # taken back from the files below
        steps = []
        if record.get(f"{key}_registered") is False:
            notes.append(f"{name}: its Theodore plugin registration was there before Theodore's installer and was kept")
        else:
            steps.append(plugin_args)
        if record.get(f"{key}_added_marketplace") is False:
            notes.append(f"{name}: its theodore marketplace was there before Theodore and was kept")
        else:
            steps.append(market_args)
        for args in steps:
            problem = _unregistered([tool, *args])
            if problem:
                left.append(f"the {name} registration ({' '.join(args)}: {problem})")
    registration = _claude_registration(record) if not claude else {}
    unremoved: list[str] = []
    settings_text = settings_path.read_bytes() if registration and settings_path.is_file() else None
    problem, settings_notes = _claude_settings_restore(file_ours, registration, unremoved)
    if problem:
        left.append(f"the Theodore entries in {settings_path} ({problem})")
    notes += settings_notes
    if not claude:
        changed = _claude_files_take_back(registration, left, settings_path.parent) if registration else []
        if settings_text is not None and (not settings_path.exists() or settings_path.read_bytes() != settings_text):
            changed.insert(0, str(settings_path))
        if changed:
            edits.append(f"claude-code: its claude command was not found, so Theodore took back its registration by editing "
                         f"{', '.join(changed)} directly (read and written again as JSON: the same content, the spacing may differ)")
        residue = unremoved + [f'{p}."{k}"' for p, k in (("enabledPlugins", "theodore@theodore"),) if record.get("claude_registered") is not False
                               and _theodore_entry(settings_path, p, k) and f'{p}."{k}"' not in unremoved]
        if residue:
            left.append(f"Theodore's registration in Claude Code: {' and '.join(residue)} in {settings_path} (Claude Code's claude command "
                        f"was not found, and these entries no longer hold what Theodore's registration wrote; in Claude Code, "
                        f"/plugin uninstall theodore@theodore removes them)")
    if not codex and not codex_files:
        changed = _codex_take_back(record, left)
        if changed:
            edits.append(f"codex: its codex command was not found, so Theodore took back its registration by removing its two tables "
                         f"from {', '.join(changed)} directly (nothing else in the file changed)")
    _shim_take_back(left, notes)
    _codex_rules_take_back(left, notes)
    record = _host_record()
    if "agents_skills" in record:
        _agents_skills_take_back(record, left)
        if record:
            _save_host_record(record)
        else:
            core.remove_tree(_host_record_path())
    if record.get(SYNCED_RECORD_KEY):                   # Claude Code: the account's copy of Theodore back on
        _claude_code_synced_take_back(record, left)
        if record:
            _save_host_record(record)
        else:
            core.remove_tree(_host_record_path())
    if desktop.RECORD_KEY in record:
        changed = desktop.unregister(record, left, notes)
        if changed:
            edits.append(f"claude-desktop: its theodore entry was removed from {', '.join(changed)} (nothing else in the file changed)")
        if record:
            _save_host_record(record)
        else:
            core.remove_tree(_host_record_path())
    _take_back_instructions(left)
    _codex_leftovers()                      # reads the record: before it goes
    if len(left) == problems_before:
        # Everything taken back: the record has done its job (a stale one could later claim a settings file the user
        # made). What it says is not Theodore's stays recorded until the uninstall has finished, so a later
        # register, unregister or uninstall never removes a registration that was there before.
        not_ours = {k: v for k, v in _host_record().items() if k.endswith(("_registered", "_added_marketplace")) and v is False}
        if not_ours:
            _save_host_record(not_ours)
        else:
            core.remove_tree(_host_record_path())
    return notes


# --- the installer's plugin step ----------------------------------------------------------------------------------------

# Codex's server entry on Windows, by the published `sh` form it replaces: the plugin's command (scripts/, which runs
# the native front when the plugin carries it, else the launcher), or the launcher itself in a plugin before it.
CODEX_MCP_WINDOWS_COMMANDS = {"./scripts/theodore": "./scripts/theodore.cmd",
                              "./skills/pptx/scripts/theodore": "./skills/pptx/scripts/theodore.cmd"}
CODEX_MCP_WINDOWS_COMMAND = CODEX_MCP_WINDOWS_COMMANDS["./scripts/theodore"]


def _codex_mcp_for_windows(path: Path) -> None:
    """Codex reads one mcp.json on every system, and the published one starts the tool server with `sh`, which Windows
    does not have (no tool server, so Codex fell back to the shell route and its approvals). Codex's marketplace is
    Theodore's own copy of the plugin (`codex plugin marketplace add <home>/plugin`), so on Windows that copy's entry
    starts the batch launcher instead, the form lane WINDOWS saw start: written at every unpack, so plugin updates keep
    it. Only the published `sh` form is changed; any other content is left as it is."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        entry = data["mcpServers"]["theodore"]
    except (OSError, ValueError, KeyError, TypeError):
        return
    if not isinstance(entry, dict) or entry.get("command") != "sh":
        return
    args = entry.get("args")
    if not isinstance(args, list) or not args or args[0] not in CODEX_MCP_WINDOWS_COMMANDS:
        return
    entry["command"] = CODEX_MCP_WINDOWS_COMMANDS[args[0]]
    entry["args"] = args[1:]
    core.write_atomic(path, json.dumps(data, indent=2) + "\n", 0o644)


def install_plugin(dl_base: str, keys_text: str) -> int:
    """Fetch <dl>/plugin/latest.json, verify it with the keys the installer carries (they are pinned in the
    installer, whose own sha256 the site shows), then fetch the archive it names, check its sha256 and size, and
    unpack it into <home>/plugin. The installer runs this with the Python and client it fetched against pinned
    sha256 values, so nothing unauthenticated runs before or after it."""
    keys = {}
    for item in keys_text.split():
        kid, _, x = item.partition("=")
        if kid and x:
            keys[kid] = x
    home = core.home()
    home.ensure()
    base = dl_base.rstrip("/")
    api.OWN_BASES.append(base)                  # its addresses are tried in turn (api._connect_any)
    what = "the plugin release document"
    try:
        _status, _headers, raw = api.request("GET", f"{base}/plugin/latest.json", timeout=60.0, redirects=False)
        envelope = json.loads(raw.decode("utf-8"))
    except api.NetworkError as error:
        raise api.setup_failed(error.cause, f"{what} could not be downloaded from {base} ({error.detail})") from None
    except api.ApiError as error:
        raise api.setup_failed("NETWORK", f"{what} could not be downloaded from {base} (HTTP {error.http_status})") from None
    except ValueError:
        raise api.setup_failed("HASH_MISMATCH", f"{what} is not a signed document") from None
    if not isinstance(envelope, dict):
        raise api.setup_failed("HASH_MISMATCH", f"{what} is not a signed document")
    doc = account.verify_signed(envelope, what, PLUGIN_LATEST_SCHEMA, keys=keys, platform=False)
    version, archive_name = str(doc.get("version") or ""), str(doc.get("archive") or "")
    sha, size = str(doc.get("sha256") or "").lower(), doc.get("size")
    if not core._SEMVER.match(version) or archive_name != f"theodore-plugin-{version}.tar.gz" or not re.match(r"^[0-9a-f]{64}$", sha) \
            or not isinstance(size, int) or not 0 < size < 64 * 1024 * 1024:
        raise api.setup_failed("HASH_MISMATCH", f"{what} is signed but does not describe a plugin archive")
    installed = core.read_json(home.plugin / "plugins" / "theodore" / ".claude-plugin" / "plugin.json").get("version")
    if installed and core._SEMVER.match(str(installed)) and core.version_key(version) < core.version_key(str(installed)):
        # A signed document cannot be told from a replayed old one; an older plugin than the one installed is refused.
        raise api.setup_failed("HASH_MISMATCH", f"the plugin release document offers {version}, older than the installed plugin {installed}; "
                                                f"refused (a replayed document, or a rollback that only an uninstall can apply)")
    archive = home.staging / archive_name
    try:
        api.download(f"{base}/plugin/{archive_name}", archive, sha256=sha, size=size, timeout=60.0, redirects=False)
    except api.NetworkError as error:
        raise api.setup_failed(error.cause, f"the plugin could not be downloaded from {base} ({error.detail})") from None
    except api.ApiError as error:
        raise api.setup_failed("NETWORK", f"the plugin could not be downloaded from {base} (HTTP {error.http_status})") from None
    if archive.stat().st_size != size:
        core.remove_tree(archive)
        raise api.setup_failed("HASH_MISMATCH", "the plugin archive is not the size its signed document gives")
    partial = home.root / "plugin.partial"
    core.remove_tree(partial)
    try:
        install.extract_tar(archive, partial)
    finally:
        core.remove_tree(archive)
    if not (partial / "plugins" / "theodore" / "skills" / "pptx" / "scripts" / "launcher.json").is_file():
        core.remove_tree(partial)
        raise core.internal("the plugin archive has no launcher.")
    core.remove_tree(home.plugin)
    os.rename(partial, home.plugin)
    if core.IS_WINDOWS:
        _codex_mcp_for_windows(home.plugin / "plugins" / "theodore" / "mcp.json")
    else:
        plugin = home.plugin / "plugins" / "theodore"
        for program in [plugin / "skills" / name / "scripts" / "theodore" for name in ("pptx", "deck-design")] + \
                [plugin / "scripts" / name for name in ("theodore", "theodore-darwin", "theodore-linux-x64", "theodore-linux-arm64")]:
            if program.exists():
                program.chmod(0o755)
    front.refresh()                     # the native front this plugin carries, and launch.json (front.py)
    print(f"theodore-install: plugin {version} is in {home.plugin} (signed by {envelope.get('kid')})", flush=True)
    return 0


# --- uninstall -------------------------------------------------------------------------------------------------------------------

def _drop_empty_cache_parent(cache: Path) -> None:
    """On Windows the engine's cache is %LOCALAPPDATA%\\Theodore\\Cache. Up to 0.4.14 that Theodore folder was also
    Theodore's home and went with it; since 0.4.15 the home is in the user's profile, and the cache's parent would stay
    behind, empty, after an uninstall. It goes when nothing else is in it, and never when it is the home itself."""
    parent = cache.parent
    if not core.IS_WINDOWS or cache.name != "Cache" or parent.name != "Theodore":
        return
    with contextlib.suppress(OSError, core.Status):
        if parent.resolve() != core.home().root.resolve():
            parent.rmdir()                  # refused by the system, and so left, when anything is in it


def _render_cache_dirs() -> list[Path]:
    """The engine's render caches: its current folder (Theodore) and the one engines before 1.0.0-rc.4 used."""
    if sys.platform == "darwin":
        caches = Path.home() / "Library" / "Caches"
        found = [caches / "pptx-runtime", caches / "Theodore"]
        if os.environ.get("XDG_CACHE_HOME"):          # engines up to rc.6 honoured it on every OS
            found.append(Path(os.environ["XDG_CACHE_HOME"]) / "pptx-runtime")
        return found
    if core.IS_WINDOWS:
        local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        found = [local / "pptx-runtime", local / "Theodore" / "Cache"]
        if os.environ.get("XDG_CACHE_HOME"):          # engines up to rc.6 honoured it on every OS
            found.append(Path(os.environ["XDG_CACHE_HOME"]) / "pptx-runtime")
        return found
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return [cache / "pptx-runtime", cache / "theodore"]


# The engine's caches before 1.0.0-rc.7, outside its render cache: ~/.cache/pptx-slide-raster (images of the user's
# slides, <sha256 of the deck>/slide-<nnnn>-<dpi>.jpg), ~/.cache/pptx-icons and ~/.cache/pptx-flags (<sha1>.png and
# <sha1>.uri), and the icons' fallback in the temporary folder. Node's os.homedir() is %USERPROFILE% on Windows, so the
# same names there. Only files of the names the engine writes are removed; a folder goes once nothing else is in it.
_ICON_NAME = re.compile(r"[0-9a-f]{40}\.(png|uri)")
_RASTER_DIR = re.compile(r"[0-9a-f]{64}")
_RASTER_NAME = re.compile(r"slide-[0-9]{4}-[0-9]+\.jpg")


def _old_engine_caches() -> list[Path]:
    user = Path.home()
    folders = [user / ".cache" / "pptx-slide-raster", user / ".cache" / "pptx-icons", user / ".cache" / "pptx-flags"]
    # Node's os.tmpdir(): TMPDIR, TMP or TEMP (on Windows TEMP or TMP), else /tmp.
    names = ("TEMP", "TMP") if core.IS_WINDOWS else ("TMPDIR", "TMP", "TEMP")
    temp = next((os.environ[n] for n in names if os.environ.get(n)), None if core.IS_WINDOWS else "/tmp")
    if temp:
        folders.append(Path(temp.rstrip("/\\") or "/") / "pptx-icons")
    return folders


def _remove_old_engine_caches(left: list[str]) -> list[str]:
    """Remove the engine's former caches (see above). Returns the folders removed; a folder that still holds anything
    else is named in `left`."""
    removed: list[str] = []
    for folder in _old_engine_caches():
        try:
            if folder.is_symlink() or not folder.is_dir():
                continue
            if not core.IS_WINDOWS and folder.stat().st_uid != os.getuid():       # a shared /tmp: another user's
                continue
            raster = folder.name == "pptx-slide-raster"
            for entry in list(folder.iterdir()):
                if raster and _RASTER_DIR.fullmatch(entry.name) and entry.is_dir() and not entry.is_symlink():
                    for item in list(entry.iterdir()):
                        if _RASTER_NAME.fullmatch(item.name) and item.is_file() and not item.is_symlink():
                            item.unlink()
                    with contextlib.suppress(OSError):
                        entry.rmdir()
                elif not raster and _ICON_NAME.fullmatch(entry.name) and entry.is_file() and not entry.is_symlink():
                    entry.unlink()
            folder.rmdir()
            removed.append(str(folder))
        except OSError:
            if folder.exists():
                left.append(f"the folder {folder} (a cache of the engine before 1.0.0-rc.7: its files of the engine's were removed, "
                            f"and what else it holds is not Theodore's and was left)")
    return removed


# What engines before 2.0 kept in the temporary folder (Python's tempfile.gettempdir(), the engine's own rule): an office
# profile and its warm copy, the profile's lock file, and the folder of empty lock files. ACCEPT-LOCAL2 D-B.
_TEMP_PROFILE = ("pptx-soffice-profile", "pptx-soffice-profile.warm-seed")
_TEMP_PROFILE_LOCK = "pptx-soffice-profile.lock"
_TEMP_LOCKS = "theodore-pptx-locks"


def _remove_engine_temp(left: list[str]) -> list[str]:
    """Remove those, only by the engine's names, only this user's, never through a link. Returns what was removed."""
    import tempfile
    base = Path(tempfile.gettempdir())
    removed: list[str] = []

    def mine(path: Path) -> bool:
        try:
            return not path.is_symlink() and (core.IS_WINDOWS or path.lstat().st_uid == os.getuid())
        except OSError:
            return False
    for name in _TEMP_PROFILE:
        folder = base / name
        if folder.is_dir() and mine(folder):
            core.remove_tree(folder)
            (left.append(f"the profile Theodore's engine used in {folder}") if folder.exists() else removed.append(str(folder)))
    lock = base / _TEMP_PROFILE_LOCK
    if lock.is_file() and mine(lock):
        with contextlib.suppress(OSError):
            lock.unlink()
            removed.append(str(lock))
    locks = base / _TEMP_LOCKS
    if locks.is_dir() and mine(locks):
        for item in list(locks.iterdir()):
            if item.suffix == ".lock" and item.is_file() and not item.is_symlink():
                with contextlib.suppress(OSError):
                    item.unlink()
        try:
            locks.rmdir()
            removed.append(str(locks))
        except OSError:
            left.append(f"the folder {locks} (the engine's lock files were removed; what else it holds is not Theodore's and was left)")
    return removed


# An assistant that is on the computer but never had Theodore registered: nothing to remove, not a failure.
_NOT_THERE = ("not found", "not installed", "not configured", "no such", "does not exist", "unknown plugin", "unknown marketplace",
              "not registered", "is not a known", "no plugin named", "no marketplace named")


def _unregistered(command: list[str]) -> str | None:
    """Run one unregistration; None when it worked or there was nothing to remove, else what went wrong."""
    code, out = _run(command)
    if code == 0 or any(text in out.lower() for text in _NOT_THERE):
        return None
    return (out.splitlines()[-1] if out else f"exit {code}")[:160]


def _theodore_entry(path: Path, parent: str, key: str) -> bool:
    settings = _load_settings(path) if path.exists() else None
    return isinstance(settings, dict) and isinstance(settings.get(parent), dict) and key in settings[parent]


def _codex_leftovers() -> None:
    """What Codex keeps after Theodore is unregistered and that holds nothing: its empty plugin cache folder for
    Theodore, and, when Theodore's registration created it, a configuration file left with zero bytes. Anything with
    content, or that was there before, stays. Runs before the record is deleted with state/."""
    base = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    with contextlib.suppress(OSError):
        (base / "plugins" / "cache" / "theodore").rmdir()          # only when empty
    if _host_record().get("codex_config_created"):
        with contextlib.suppress(OSError):
            config = _codex_config()
            if config.is_file() and not config.is_symlink() and config.stat().st_size == 0:
                config.unlink()


def _inside(text: str, root: Path) -> bool:
    """Whether a program path (Windows) or a command line (elsewhere) names something inside Theodore's folder."""
    forms = {str(root).rstrip("\\/")}
    with contextlib.suppress(OSError):
        forms.add(os.path.realpath(root).rstrip("\\/"))
    if core.IS_WINDOWS:
        return any(text.lower().startswith(form.lower() + "\\") for form in forms if form)
    return any(form + "/" in text for form in forms if form)


def _recorded_is_ours(pid: int, record: Path, root: Path, job_word: str | None = None) -> tuple[bool, str]:
    """Whether the process holding `pid` now is the one Theodore wrote `record` for, with the reason when it is not.
    Both must hold (0.4.32):
    - it runs from inside Theodore's folder: on Windows its program file (Theodore's Python or Node), on
      the other systems its command line (Theodore's Python and client; for the launcher's job, `job_word`, which its
      command line carries whichever copy of the launcher started it);
    - it started no later than the record's last write. The process a record was written for, or a parent for it
      (Job.spawn writes the number after the child exists), was running when the record was last written; a process
      that took the number over was started after that one ended, so after the record's last write.
    Anything that cannot be read is no proof: such a process is left alone. A stray Theodore process left behind is
    reported and retried by the uninstall; a stranger's program stopped is not undone."""
    program, started = core.process_facts(pid)
    if not program or started is None:
        return False, "what it runs or when it started cannot be read"
    if not _inside(program, root) and not (job_word and job_word in program.split() and "theodore" in program):
        return False, "it does not run from Theodore's folder"
    try:
        written = record.stat().st_mtime
    except OSError:
        return False, "its record cannot be read"
    if started > written + core.START_TOLERANCE:
        return False, "it started after its record was last written, so the number is another process's now"
    return True, ""


def _theodore_pids() -> dict[int, float | None]:
    """Theodore's own running processes, each found by a file Theodore wrote for it, never by name: every background
    job (state/jobs/*.json) that has not finished, the launcher's bootstrap (state/bootstrap/pid) and every tool server
    (state/servers/<pid>); each only when the process holding the number now is the one its record was written for
    (_recorded_is_ours). Never this process or any process above it. Each with the time it started, so that a number
    is not acted on again once its process has ended and another has it."""
    home = core.home()
    records: list[tuple[int, Path, str | None]] = []
    for path in (sorted(home.jobs.glob("*.json")) if home.jobs.is_dir() else []):
        state = Job(path.stem).read()
        if state.get("done") or state.get("failed"):        # a finished job's number is nobody's of Theodore's
            continue
        with contextlib.suppress(ValueError, TypeError):
            records.append((int(state.get("pid") or 0), path, None))
    with contextlib.suppress(OSError, ValueError):
        bootstrap = home.state / "bootstrap" / "pid"
        records.append((int(bootstrap.read_text(encoding="utf-8").strip() or 0), bootstrap, "__bootstrap"))
    servers = home.state / "servers"
    for path in (servers.iterdir() if servers.is_dir() else []):
        with contextlib.suppress(ValueError):
            records.append((int(path.name), path, None))
    with contextlib.suppress(OSError, ValueError, TypeError):
        service_record = home.state / "run" / "service.json"         # the resident service (service/server.py)
        records.append((int(json.loads(service_record.read_text(encoding="utf-8")).get("pid") or 0), service_record, None))
    mine = core.ancestors()
    found: dict[int, float | None] = {}
    for pid, record, job_word in records:
        if pid <= 0 or pid in mine or pid in found or not core.pid_alive(pid):
            continue
        ours, why = _recorded_is_ours(pid, record, home.root, job_word)
        if ours:
            found[pid] = core.process_facts(pid)[1]
        else:
            core.log(f"uninstall: process {pid} named by {record.name} left alone: {why}")
    return found


def _processes_in_folder(root: Path) -> list[int]:
    """Windows: the processes whose program file is inside Theodore's folder (its Python, its Node, Git Bash, anything
    it fetched), whatever started them; never this process or any process above it. Read with WMI. Empty elsewhere."""
    if not core.IS_WINDOWS or not root.exists():
        return []
    ps = os.path.join(os.environ.get("SystemRoot") or "C:" + os.sep + "Windows", "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    os.environ["THEODORE_ROOT_SCAN"] = str(root).rstrip("\\") + "\\"
    code, out = _run([ps, "-NoProfile", "-NonInteractive", "-Command",
                      "Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and "
                      "$_.ExecutablePath.StartsWith($env:THEODORE_ROOT_SCAN, [StringComparison]::OrdinalIgnoreCase) } | "
                      "ForEach-Object { $_.ProcessId }"], timeout=60)
    mine = core.ancestors()
    return sorted({int(x) for x in out.split() if x.isdigit()} - mine) if code == 0 else []


def _same_process(pid: int, started: float | None) -> bool:
    """Still the process that was chosen: alive, and started when it did then (a number freed meanwhile is another's)."""
    if not core.pid_alive(pid):
        return False
    now = core.process_facts(pid)[1]
    return started is not None and now is not None and abs(now - started) <= core.START_TOLERANCE


def _stop_theodore_processes(wait: float = 15.0) -> list[int]:
    """Stop Theodore's own processes and the processes they started (on Windows the whole tree: a download or an
    unpacker holds files in the folder, and Windows cannot delete a file in use), then wait until they are gone. On
    Windows also every process running a program from inside Theodore's folder (the launcher's bootstrap has no pid
    record there), each logged. A process is stopped by force only while it is still the one chosen."""
    chosen = _theodore_pids()
    pids = list(chosen)
    for pid in _processes_in_folder(core.home().root):
        if pid not in chosen:
            pids.append(pid)
            chosen[pid] = core.process_facts(pid)[1]
            core.log(f"uninstall: process {pid} runs a program from inside {core.home().root}: stopped")
    for pid in pids:
        if core.IS_WINDOWS:
            _run([os.path.join(os.environ.get("SystemRoot") or "C:" + os.sep + "Windows", "System32", "taskkill.exe"),
                  "/PID", str(pid), "/T", "/F"], timeout=30)
        else:
            with contextlib.suppress(OSError):
                os.killpg(os.getpgid(pid), 15) if os.getpgid(pid) == pid else os.kill(pid, 15)
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline and any(_same_process(p, chosen[p]) for p in pids):
        time.sleep(0.25)
    if not core.IS_WINDOWS:
        for pid in pids:
            if _same_process(pid, chosen[pid]):
                with contextlib.suppress(OSError):
                    os.kill(pid, 9)
    return pids


def _stop_all_theodore_processes() -> list[int]:
    """_stop_theodore_processes until a pass finds none left: a job can start another as it is stopped (the due update
    check a command started starts the packs download), and that one, recorded after the first pass read the records,
    went on writing into the folder the uninstall removed (packs/ and state/ left, 29 Nov). At most four passes."""
    stopped = _stop_theodore_processes()
    for _ in range(3):
        more = _stop_theodore_processes(wait=5.0)
        if not more:
            break
        stopped += more
    return stopped


UNINSTALL_MARKER = ".theodore-uninstalling"
# The cleanup's answer to whoever stopped it (0.4.32). The cleanup removes this file, then looks for the marker, before
# every step that could touch what a new installation writes; it writes the file only where no such step is under way
# (removing what it has already renamed, waiting between passes, or stopped). So an installer or launcher that removed
# the marker and then sees this file knows nothing it writes from then on is removed: the next step of the cleanup
# looks for the marker first, finds it gone, and stops. It replaced a fixed five-second pause (on 2026-11-23 a pass
# that had begun before the pause was still removing staging\ when the new installer wrote there: SETUP_FAILED DISK).
CLEANUP_SAFE = ".theodore-cleanup-safe"
# What the cleanup renames a folder to before it removes it. No installer or launcher ever writes a name of this form,
# so removing it is safe at any time, however long it takes; one interrupted (a reboot) is removed by the next pass or
# the next uninstall, and an installation never reads it.
REMOVING = ".removing-"


# The cleanup script's paths reach it only through these variables, never written into it: cmd.exe reads a batch file
# in the console's OEM code page, so a path with a letter outside it (C:\Users\Théo Tester) written into the file is
# another path to cmd, and the cleanup stopped with the folder still there while the uninstall said OK (WINDOWS, W-3).
# The script holds only ASCII; each variable is expanded inside double quotes with delayed expansion off, so a space,
# &, %, !, ^ or a parenthesis in a name is part of the path.
CLEANUP_VARS = ("THEODORE_CLEANUP_ROOT", "THEODORE_CLEANUP_RESULT", "THEODORE_CLEANUP_WORK", "THEODORE_CLEANUP_SCRIPT",
                "THEODORE_CLEANUP_KEEP")


def _cleanup_script(names: list[str], keep_specimen_record: bool) -> str:
    """The cleanup batch file: ASCII only, every path read from CLEANUP_VARS. With the argument "probe" it only answers
    whether it sees the marker in Theodore's folder (exit 0) or not (exit 3), and touches nothing.

    Each folder is first renamed to <name>.removing-<random> (one quick step in the same folder), then removed under
    that name. Only a folder that cannot be renamed (a file in it still held) is removed where it is, as before. Every
    step that could reach what a new installation writes (a rename, a removal in place, a file of state\\) is preceded
    by removing CLEANUP_SAFE and then looking for the marker: until 0.4.31 the marker was looked for once a pass, and a
    pass over a large folder outlasted the installer's pause. The subroutines get only Theodore's own names as
    arguments (`call` expands % once more, so a path is never passed to one)."""
    for name in names:
        if not name.isascii() or not name.replace(".", "").replace("_", "").replace("-", "").isalnum():
            raise ValueError(f"not a folder name the cleanup can hold: {name!r}")
    root, result = "%THEODORE_CLEANUP_ROOT%", "%THEODORE_CLEANUP_RESULT%"
    marker = f'"{root}\\{UNINSTALL_MARKER}"'
    safe = f'"{root}\\{CLEANUP_SAFE}"'
    # Safe at any time: only names no installation uses. Folders, then files (a renamed file, should one be).
    sweep = [f'for /d %%D in ("{root}\\*{REMOVING}*") do rmdir /s /q "%%~fD" >nul 2>&1',
             f'for %%F in ("{root}\\*{REMOVING}*") do del /f /q "%%~fF" >nul 2>&1']
    lines = ["@echo off", "setlocal enableextensions disabledelayedexpansion",
             'if /i "%~1"=="probe" goto probe', "set N=0", "set STOP=",
             # A few seconds first: the launcher that called the client reads its own file to its end once it exits.
             "ping -n 3 127.0.0.1 >nul", ":again",
             f"if not exist {marker} goto stopped"]
    for name in names:
        lines.append("call :keep_state" if name == "state" and keep_specimen_record else f"call :take {name}")
    # Nothing a new installation writes is touched from here to the next pass: the answer is there meanwhile.
    lines += ["if defined STOP goto stopped", f"type nul >{safe} 2>nul"] + sweep
    gone = [n for n in names if not (n == "state" and keep_specimen_record)]
    # Every second for up to five minutes; the result says how many passes it took and what, if anything, stayed.
    lines += [f'if exist "{root}\\{n}" goto wait' for n in gone] + [f'if exist "{root}\\*{REMOVING}*" goto wait']
    lines += ["goto done", ":wait", "set /a N+=1", "if %N% geq 300 goto done", "ping -n 2 127.0.0.1 >nul", "goto again",
              # The marker and the empty folder go only while no installation has started: then the folder is its.
              ":done", f"del /f /q {safe} >nul 2>&1", f"if not exist {marker} set STOP=1",
              f"if not defined STOP del /f /q {marker} >nul 2>&1", f'if not defined STOP rmdir "{root}" >nul 2>&1',
              f'>>"{result}" echo passes: %N%']
    lines += [f'if exist "{root}\\{n}" (>>"{result}" echo left: {n})' for n in gone]
    lines += [f'if exist "{root}\\*{REMOVING}*" (>>"{result}" echo left: renamed folders)']
    lines += [f'if not exist "{root}" (>>"{result}" echo removed: the folder)', "if defined STOP goto stopped", "goto end",
              # Stopped: the answer for whoever stopped it, then what this cleanup renamed goes (it is nobody's now).
              ":stopped", f'>>"{result}" echo stopped: a new installation started in the folder', f"type nul >{safe} 2>nul"]
    lines += sweep
    # The result is kept five minutes for whoever wants to confirm, then this folder goes too: nothing is left.
    # Out of its own folder first: a process's current folder cannot be removed, so the empty
    # %TEMP%\theodore-uninstall-<random> stayed after every uninstall (WINDOWS, W-12). The `cd` comes after `(goto)` on the
    # same line: ending the batch ends its setlocal, which puts the folder it saved (this one) back as the current one.
    lines += [":end", "ping -n 301 127.0.0.1 >nul",
              '(goto) 2>nul & cd /d "%THEODORE_CLEANUP_WORK%\\.." & rmdir /s /q "%THEODORE_CLEANUP_WORK%"',
              ":probe", f"if not exist {marker} exit /b 3", 'if not exist "%THEODORE_CLEANUP_SCRIPT%" exit /b 4', "exit /b 0",
              # One of Theodore's folders (%1): renamed, then removed under its new name in the sweep; in place only
              # when the rename failed. A stop is a flag: a `goto` out of a called label would not end the pass.
              ":take", "if defined STOP exit /b 0", f'if not exist "{root}\\%~1" exit /b 0',
              f"del /f /q {safe} >nul 2>&1", f"if not exist {marker} set STOP=1", "if defined STOP exit /b 0",
              f'set "T=%~1{REMOVING}%RANDOM%%RANDOM%"', f'ren "{root}\\%~1" "%T%" >nul 2>&1',
              f'if not exist "{root}\\%~1" exit /b 0', f'rmdir /s /q "{root}\\%~1" >nul 2>&1', "exit /b 0",
              # state\ with the record of specimen folders still to remove: everything else in it, one entry at a time.
              ":keep_state", f'for /d %%D in ("{root}\\state\\*") do call :drop d "%%~nxD"',
              f'for %%F in ("{root}\\state\\*") do if /i not "%%~nxF"=="%THEODORE_CLEANUP_KEEP%" call :drop f "%%~nxF"',
              "exit /b 0",
              ":drop", "if defined STOP exit /b 0", f"del /f /q {safe} >nul 2>&1", f"if not exist {marker} set STOP=1", "if defined STOP exit /b 0",
              f'if "%~1"=="d" rmdir /s /q "{root}\\state\\%~2" >nul 2>&1',
              f'if "%~1"=="f" del /f /q "{root}\\state\\%~2" >nul 2>&1', "exit /b 0"]
    text = "\r\n".join(lines) + "\r\n"
    assert text.isascii()
    return text


def _cmd_line(cmd: str, probe: bool = False) -> str:
    """cmd.exe running the cleanup script named by THEODORE_CLEANUP_SCRIPT. /c with the whole rest in one more pair of
    quotes: cmd drops the outer pair and keeps the inner one whatever the path holds; /v:off whatever the registry says."""
    return f'"{cmd}" /d /v:off /c ""%THEODORE_CLEANUP_SCRIPT%"{" probe" if probe else ""}"'


def _windows_cleanup(root: Path, names: list[str], keep_specimen_record: bool) -> Path | None:
    """Delete Theodore's folders after this process ends (its Python runs from inside them): a script in a private
    temporary folder, started outside this console's job (a closed console or SSH session does not stop it), retries
    every second for up to five minutes while Windows releases the last files, then writes its result beside it and
    removes itself. Returns the result file, or None when cmd.exe could not see Theodore's folder through the script
    (the folder then stays, and the uninstall must not say it is removed)."""
    import tempfile
    work = Path(tempfile.mkdtemp(prefix="theodore-uninstall-"))
    result = work / "result.txt"
    # The cleanup works only while this marker is there. An installer or launcher that starts in the folder meanwhile
    # (an install right after the uninstall) removes it first, so the cleanup stops instead of deleting the new
    # installation's files as they are written (its sign-in was lost: ACCEPT-LOCAL2, observation b).
    marker = root / UNINSTALL_MARKER
    core.write_atomic(marker, f"{os.getpid()}\n", 0o644)
    script = work / "cleanup.cmd"
    script.write_bytes(_cleanup_script(names, keep_specimen_record).encode("ascii"))
    values = {"THEODORE_CLEANUP_ROOT": str(root).rstrip("\\/"), "THEODORE_CLEANUP_RESULT": str(result),
              "THEODORE_CLEANUP_WORK": str(work), "THEODORE_CLEANUP_SCRIPT": str(script),
              "THEODORE_CLEANUP_KEEP": specimens.registry().name}
    env = {**os.environ, **values}
    system32 = os.path.join(os.environ.get("SystemRoot") or "C:" + os.sep + "Windows", "System32")
    cmd = os.path.join(system32, "cmd.exe")
    quiet = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "cwd": str(work.parent), "env": env}
    # First the same script, the same way, asked only whether it sees the folder: what it sees is what it deletes.
    try:
        seen = subprocess.run(_cmd_line(cmd, probe=True), creationflags=0x08000000, timeout=60, **quiet).returncode
    except (OSError, subprocess.SubprocessError) as exc:
        seen = f"{exc.__class__.__name__}: {exc}"
    if seen != 0:
        core.log(f"uninstall: the cleanup script does not see {root} (probe answered {seen}); not started")
        with contextlib.suppress(OSError):
            marker.unlink()
        core.remove_tree(work)
        return None
    command = _cmd_line(cmd)
    detached, new_group, no_window, breakaway = 0x00000008, 0x00000200, 0x08000000, 0x01000000
    try:                                    # outside this console's job object, when the job allows it
        subprocess.Popen(command, creationflags=detached | new_group | no_window | breakaway, **quiet)
        return result
    except OSError:
        pass
    # A job that forbids breaking away (some SSH servers, some terminals): WMI creates the process outside it. A process
    # WMI creates does not inherit this one's variables, so a PowerShell started by WMI sets them, from an encoded
    # command (ASCII on its command line, each value base64 of its UTF-8), and starts the cleanup.
    ps = os.path.join(system32, "WindowsPowerShell", "v1.0", "powershell.exe")
    code = 1
    if os.path.exists(ps):
        def text(value: str) -> str:
            return f"[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{base64.b64encode(value.encode('utf-8')).decode('ascii')}'))"
        body = "".join(f"$env:{k} = {text(v)}; " for k, v in values.items())
        body += (f"$i = New-Object Diagnostics.ProcessStartInfo; $i.FileName = {text(cmd)}; "
                 f"$i.Arguments = {text(command[len(cmd) + 3:])}; $i.UseShellExecute = $false; $i.CreateNoWindow = $true; "
                 f"$i.WorkingDirectory = $env:THEODORE_CLEANUP_WORK; [void][Diagnostics.Process]::Start($i)")
        launch = f'"{ps}" -NoProfile -NonInteractive -WindowStyle Hidden -EncodedCommand {base64.b64encode(body.encode("utf-16-le")).decode("ascii")}'
        os.environ["THEODORE_CLEANUP"], os.environ["THEODORE_CLEANUP_DIR"] = launch, str(work)
        code, _out = _run([ps, "-NoProfile", "-NonInteractive", "-Command",
                           "$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{CommandLine=$env:THEODORE_CLEANUP; "
                           "CurrentDirectory=$env:THEODORE_CLEANUP_DIR}; exit $r.ReturnValue"], timeout=60)
    if code != 0:
        subprocess.Popen(command, creationflags=detached | new_group | no_window, **quiet)
    return result


def uninstall(keep_hosts: bool) -> int:
    """Its record goes beside Theodore's folder (core.uninstall_log), never into the logs/ folder it removes."""
    core.log_elsewhere(core.uninstall_log())
    core.log(f"uninstall: {core.home().root} (registrations {'kept' if keep_hosts else 'removed'})")
    try:
        code = _uninstall(keep_hosts)
    except BaseException as exc:
        core.log(f"uninstall: stopped ({exc.__class__.__name__}: {exc})")
        raise
    core.log(f"uninstall: ended with exit code {code}")
    return code


def _uninstall(keep_hosts: bool) -> int:
    home = core.home()
    left: list[str] = []
    notes: list[str] = []
    edits: list[str] = []
    if not keep_hosts:
        notes = _unregister_hosts(core.host_executable("claude"), core.host_executable("codex"), left, edits)
    else:
        _take_back_instructions(left)           # its record goes with state/: the block cannot be left without it
    from .service import control            # the service and its workers first: they hold the runtime and engines
    with contextlib.suppress(Exception):
        core.log(f"uninstall: Theodore's service: {control.stop_service()}")
    stopped = _stop_all_theodore_processes()
    if stopped:
        core.log(f"uninstall: stopped Theodore's own processes {stopped}")
    if account.release_installation():
        core.log("uninstall: the service was told that this computer left the account")
    if not credentials.delete():
        left.append(f"the sign-in item in the login keychain (service {credentials.SERVICE})")
    for cache in _render_cache_dirs():
        core.remove_tree(cache)
        if cache.exists():
            left.append(f"the render cache {cache}")
        else:
            _drop_empty_cache_parent(cache)
    old_caches = _remove_old_engine_caches(left)
    if old_caches:
        edits.append(f"the engine's former caches were removed ({', '.join(old_caches)})")
    temp = _remove_engine_temp(left)
    if temp:
        edits.append(f"the engine's profile and lock files were removed from the temporary folder ({', '.join(temp)})")
    specimens_left = specimens.sweep(everything=True)
    for folder in specimens_left:
        left.append(f"the specimen folder {folder} (its record is kept in {specimens.registry()}; running uninstall again retries it)")
    root = home.root
    # Only Theodore's own subfolders go. Anything else in the folder was not put there by Theodore and stays.
    if core.IS_WINDOWS:  # the running interpreter lives inside the folder: a cleanup deletes it after this process ends
        # Everything this process does not run from goes now; its own Python (runtime), its code (client) and the
        # launcher that called it (bin) go a moment after it exits.
        for name in core.OWNED:
            if name in ("runtime", "client", "bin") or (name == "state" and specimens_left):
                continue
            core.remove_tree(root / name)
        # What an earlier cleanup renamed and could not finish removing (a reboot in between) goes too (0.4.32).
        for left_over in (root.glob(f"*{REMOVING}*") if root.is_dir() else []):
            core.remove_tree(left_over)
        names = list(core.OWNED)        # each guarded by "if exist" in the script: a folder written meanwhile (a log) goes too
        pending = any((root / x).exists() for x in names) or (root.is_dir() and any(root.glob(f"*{REMOVING}*")))
        result = _windows_cleanup(root, names, bool(specimens_left)) if pending else None
        if pending and result is None:      # the cleanup could not see the folder: it stays, and is named as left
            left.append(f"Theodore's folder {root} (nothing of Theodore runs any more; it can be deleted by hand)")
        what = (f"its folder {root} is deleted by a cleanup that starts when this command ends (Theodore's own processes are "
                f"stopped; it retries every second for up to five minutes while Windows releases the last files; its result is written to "
                f"{result} for five minutes)") if result else (f"{root} was deleted" if not pending else "its other files were deleted")
        what += (f"; {'; '.join(edits)}" if edits else "") + (f"; left as they are: {'; '.join(notes)}" if notes else "")
        if left:
            print(f"THEODORE RETRY: Theodore's registrations and sign-in were removed and {what}, but these could not be: "
                  f"{'; '.join(left)}.\n"
                  "NEXT: tell the user what is left (each item above names the folder, the file or the command); it can be removed by hand.\n"
                  "TELL THE USER: Theodore is removed, but a few pieces could not be: " + "; ".join(left) + ". Your decks were not touched.",
                  flush=True)
            return 75
        print(f"THEODORE OK: Theodore was removed from this computer (registrations and sign-in removed; {what}).\n"
              f"NEXT: nothing to do. If {root} is still there after two minutes, it can be deleted by hand: nothing of "
              "Theodore runs any more. Deck workspaces keep a small .pptx-state/theodore-engine.json file; it is harmless. "
              f"A record of this uninstall stays in {core.uninstall_log()}; it can be deleted.\n"
              "TELL THE USER: Theodore is uninstalled; its folder disappears within a minute or two. Your decks and workspaces were not touched.",
              flush=True)
        return 0
    else:
        def remove_owned() -> list[str]:
            still: list[str] = []
            for name in core.OWNED:
                if name == "state" and specimens_left:      # the record of folders still to remove survives (it is read again)
                    for child in (root / name).iterdir() if (root / name).is_dir() else []:
                        if child.name != specimens.registry().name:
                            core.remove_tree(child)
                    continue
                core.remove_tree(root / name)
                if (root / name).exists():
                    still.append(f"{root / name}")
            return still
        still = remove_owned()
        if still:       # written while it was removed (a job that started meanwhile): stopped, then removed once more
            core.log(f"uninstall: written again while removed: {still}; stopped {_stop_theodore_processes(wait=5.0)}")
            still = remove_owned()
        left.extend(still)
        kept = sorted(p.name for p in root.iterdir() if p.name not in core.OWNED) if root.exists() else []
        if root.exists() and not any(root.iterdir()):
            try:
                root.rmdir()
            except OSError:
                pass
    what = f"its folders in {root} were deleted; {len(kept)} other item(s) there were not Theodore's and were left alone" if kept else f"{root} was deleted"
    if edits:           # registrations taken back by editing an assistant's files (its command was not found)
        what += "; " + "; ".join(edits)
    if notes:           # what was left on purpose because it was not Theodore's to take back
        what += "; left as they are: " + "; ".join(notes)
    if left:          # say exactly what is still there, never "removed"
        print(f"THEODORE RETRY: Theodore's files were removed ({what}), but these could not be: {'; '.join(left)}.\n"
              "NEXT: tell the user what is left (each item above names the folder, the keychain item or the command); it can be removed by hand, "
              "or run the same command again once the assistant is closed.\n"
              "TELL THE USER: Theodore's files are removed, but a few pieces could not be: " + "; ".join(left) + ". Your decks were not touched.", flush=True)
        return 75
    print(f"THEODORE OK: Theodore was removed from this computer ({what}; sign-in removed).\n"
          "NEXT: nothing to do. Deck workspaces keep a small .pptx-state/theodore-engine.json file; it is harmless. "
          f"A record of this uninstall stays in {core.uninstall_log()}; it can be deleted.\n"
          "TELL THE USER: Theodore is uninstalled. Your decks and workspaces were not touched.", flush=True)
    return 0
