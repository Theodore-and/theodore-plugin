"""The commands an assistant runs: guide, report, prefs, status, doctor, setup, packs, tools, update, hosts, uninstall."""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import __version__, account, core, credentials, faults, install, specimens
from .contract import (GUIDE_PART_CHARS, HEADER_GUIDE_PARTS, HEADER_GUIDE_VERSION, PACK_ORDER, PLUGIN_LATEST_SCHEMA, PREFERENCE_MAX_CHARS,
                       REPORT_MAX_BYTES, REPORT_MESSAGE_MAX, REPORT_TITLE_MAX, SKILLS)
from .core import Job, Status, quoted_launcher


# Status and the MCP relay do not need to load host registration or report and session helpers at startup.
platform = core.LazyModule("platform")
uuid = core.LazyModule("uuid")
api = core.LazyModule(__package__ + ".api")
desktop = core.LazyModule(__package__ + ".desktop")
front = core.LazyModule(__package__ + ".front")
outbox = core.LazyModule(__package__ + ".outbox")
routing = core.LazyModule(__package__ + ".routing")
sessions = core.LazyModule(__package__ + ".sessions")
without_plugin = core.LazyModule(__package__ + ".without_plugin")
_host_commands = core.LazyModule(__package__ + ".host_commands")

# Keep the command entry points and their helpers importable from this module.
_HOST_EXPORTS = frozenset({
    "CLAUDE_MCP_RULE", "CLAUDE_PLUGIN", "CLAUDE_WORKSPACE_EDIT_RULE", "CODEX_CLI",
    "CODEX_MARKETPLACE_FILE", "CODEX_MCP_WINDOWS_COMMAND", "CODEX_MCP_WINDOWS_COMMANDS", "CODEX_RULES_TELL",
    "CODEX_TAKES_THEODORE", "HOSTS_RETRY_S", "RETIRED_RULES", "SET_UP_ID", "SYNCED_ID", "SYNCED_RECORD_KEY",
    "_ASSISTANT_NAMES", "_CODEX_TABLES", "_NOT_THERE", "_PROGRAM_HEADS", "_REGISTERED", "_USAGE_ERROR",
    "_claude_code_one_copy", "_one_way_per_host",
    "_claude_code_synced_take_back", "_claude_directory_copy", "_claude_files_take_back", "_claude_has_theodore",
    "_claude_managed_settings", "_claude_market_allowed", "_claude_read_rule", "_claude_registration",
    "_claude_set_up_copy", "_claude_settings_apply", "_claude_settings_path", "_claude_settings_restore",
    "_claude_skill_launchers", "_claude_synced_theodore", "_codex_app_server_install", "_codex_cli",
    "_codex_config", "_codex_install", "_codex_leftovers", "_codex_lists", "_codex_marketplace_add",
    "_codex_mcp_for_windows", "_codex_offers", "_codex_plugin_add", "_codex_registered", "_codex_rule_patterns",
    "_codex_rules_apply", "_codex_rules_path", "_codex_rules_take_back", "_codex_rules_text", "_codex_tables",
    "_codex_take_back", "_codex_updated", "_codex_version", "_codex_way", "_follow_claude_app", "_help_commands",
    "_host_never_registered", "_host_record", "_host_record_path", "_host_registration", "_hosts_pending_path",
    "_hosts_unregistered_path", "_identity", "_late_claude_app", "_legacy_marketplace", "_listed",
    "_load_settings", "_other_assistants_not_added", "_permission_rules", "_program_stamp", "_register_hosts",
    "_render_cache_dirs", "_run", "_save_host_record", "_shim_apply", "_shim_ours", "_shim_paths",
    "_shim_take_back", "_shim_written", "_short_rules", "_take_back_instructions", "_theodore_entry", "_toml_key",
    "_toml_without", "_unregister_hosts", "_unregistered", "_why_failed", "claude_policy_note",
    "ensure_instructions", "ensure_settings", "hosts", "settings_remove",
})
_UNINSTALL_EXPORTS = frozenset({
    "CLEANUP_SAFE", "CLEANUP_VARS", "REMOVING", "UNINSTALL_MARKER", "_ICON_NAME", "_RASTER_DIR", "_RASTER_NAME",
    "_TEMP_LOCKS", "_TEMP_PROFILE", "_TEMP_PROFILE_LOCK", "_cleanup_script", "_cmd_line",
    "_drop_empty_cache_parent", "_inside", "_old_engine_caches", "_processes_in_folder", "_recorded_is_ours",
    "_remove_engine_temp", "_remove_old_engine_caches", "_same_process", "_stop_all_theodore_processes",
    "_stop_theodore_processes", "_theodore_pids", "_uninstall", "_windows_cleanup", "uninstall",
})


def __getattr__(name: str):
    if name in _HOST_EXPORTS:
        return getattr(_host_commands, name)
    if name in _UNINSTALL_EXPORTS:
        from . import uninstall
        return getattr(uninstall, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _bearer() -> str:
    cred = credentials.load()
    if not cred:
        raise account.login_start()
    return cred["installation_secret"]


def _api(route: str, what: str, *, passing: tuple[str, ...] = (), keep=None, again: bool = True, **kwargs):
    """One authenticated call; every refusal becomes its status, except the error codes in `passing`, and the errors
    for which `keep(error)` is true (a network failure among them), which the caller answers itself. A refusal of an
    earlier sign-in (signed out and in again meanwhile) is asked once more with the one stored now (`again`)."""
    bearer = _bearer()
    try:
        return api.call(route, bearer=bearer, **kwargs)
    except api.NetworkError as error:
        if keep is not None and keep(error):
            raise
        raise api.offline(error, what) from None
    except api.ApiError as error:
        if error.code in passing or (keep is not None and keep(error)):
            raise
        if not error.well_formed:
            raise api.status_from(error, what) from None
        if again and error.http_status in (401, 403) and api.replaced(bearer):
            return _api(route, what, passing=passing, keep=keep, again=False, **kwargs)
        if error.code in ("installation_revoked", "unauthenticated"):      # deleted by now (api._signed_out)
            raise account.login_start("this device was signed out; it needs to sign in again.") from None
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


def _guide_tool() -> str:
    """The same tool under its registered server's name where Claude Code has Theodore without the plugin."""
    direct = without_plugin.added(_host_commands._host_record(), "claude-code")
    return GUIDE_TOOL.replace(without_plugin.PLUGIN_TOOLS, without_plugin.SERVER_TOOLS) if direct else GUIDE_TOOL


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
            f"Where the Theodore tool {_guide_tool()} is available, it returns this text whole in one step and is the "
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
        if skill == "deck-design" and section is None and role in (None, "lead"):   # the lead only, never a slide's designer
            from . import style
            out += [line for line in (style.notice(),) if line]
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
    _host_commands.ensure_instructions()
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
    _heartbeat(manual.version)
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
    _host_commands.ensure_instructions()
    resume_background()
    try:
        if name not in SKILLS:
            raise core.usage(f"unknown skill '{name}'. The skills are: {', '.join(SKILLS)}.")
        body, version_ = skill_text(name, texts.current(), check=True)
    except Status as status:
        core.emit(status)               # a revoked or suspended device gets that refusal instead, once
        return 0
    from . import style
    notices = [line for line in (install.take_announcement(), install.plugin_notice(daily=True),
                                 style.notice() if name == "deck-design" else None) if line]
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


_HEARTBEAT_LOCK = threading.Lock()
_LAST_HEARTBEAT = 0.0


def _heartbeat(engine_version: str) -> None:
    global _LAST_HEARTBEAT
    with _HEARTBEAT_LOCK:
        recorded = float(install.update_state().get("last_heartbeat") or 0)
        if core.now() - max(recorded, _LAST_HEARTBEAT) < 3600:
            return
        if not (cred := credentials.load()):
            return
        if not install.note_heartbeat():
            _LAST_HEARTBEAT = core.now()
    body = {"engine_version": engine_version, "plugin_version": core.plugin_version(),
            "client_version": __version__, "host": core.host_name()}
    try:
        api.call("heartbeat", bearer=cred["installation_secret"], body=body, timeout=2.0)
    except api.ApiError as err:
        if core.read_only_call() and err.http_status in (401, 403) and (
            err.code in api.DELETE_TOKEN_ON or err.code in api.DELETE_CREDENTIAL_ON or err.code == f"http_{err.http_status}"
        ):
            raise api.status_from(err, "heartbeat") from None
    except api.NetworkError:
        pass
    else:
        outbox.flush()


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

AUTO_REPORT_SEND_S = 4.25         # budget for preparing and sending the report
AUTO_REPORT_WAIT_S = 12.0         # allow time for the worker to persist a report after a network timeout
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
        wait = wait_s if wait_s else max(0.5, AUTO_REPORT_SEND_S - (time.monotonic() - started))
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
    """Wait for the worker to send or save the report, up to AUTO_REPORT_WAIT_S.

    A worker still running at the deadline counts as not sent. The verb is the command's first word when available.
    """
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
        # The runtime is ready: begin what set-up needs beside it, PortableGit where Claude Code finds no Git Bash
        # (resume_background). Not before: begun at set-up's start, its 60 MB download ran beside the runtime's and the
        # sign-in link came ~49 s later (Windows rig 3, 0.5.36). The install page's installer also starts it; a
        # plugin-first set-up has only this, and the service's guide as the fallback.
        resume_background()
        account.import_pending_activation()
        if credentials.load():
            try:
                try:
                    manifest = install.fetch_channel_manifest()
                except install.StaleDocument as stale:
                    if stale.future:
                        raise
                    # Another channel check accepted a newer answer while setup fetched this one.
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
                install.save_update_state(last_check=int(core.now()), checked_client=__version__, latest=version, guides=manifest.get("guides") or {},
                                          tools=manifest.get("tools") or {})
                install.start_packs_job(manifest.get("packs") or [])
            except install.EngineInterrupted:
                raise
            except (Status, api.ApiError, api.NetworkError, install.EngineError, install.StaleDocument, KeyError) as exc:
                if getattr(exc, "cause", None) in ("WEB_FILTER", "TLS_INTERCEPT"):
                    raise api.setup_failed(exc.cause, getattr(exc, "detail", None) or exc.summary.partition(": ")[2]) from None
                core.log(f"setup: engine not installed yet: {getattr(exc, 'summary', None) or getattr(exc, 'message', exc)}")
                if isinstance(exc, install.EngineError):
                    file_internal_report(f"the engine could not be installed: {core.scrub_secrets(str(exc))[:300]}", "setup")
        else:
            # Not signed in: the channel check can only answer SIGN_IN_REQUIRED, which it records as an attempt. Record
            # it here, as the check would have: the command that started this setup skipped the check while setup ran,
            # and the next command must not start one only to be refused (tests.test_launcher HotPath on Windows).
            install.save_update_state(last_attempt=int(core.now()), checked_client=__version__)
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
    install.retry_setup_diagnosis()
    install.require_runtime(wait=wait)
    Job("setup").wait(max(0.0, wait - (time.monotonic() - started)))
    if failure := install.setup_diagnosis():
        raise failure
    return core.emit(Status("OK", "Theodore's runtime is installed.", "continue.", "Theodore's runtime is ready."))


def setup_background() -> int:
    """Start the installer's detached setup, including on a runtime installed before sign-in."""
    account.import_pending_activation()
    rid = core.read_text(core.home().runtime / "current.txt")
    if rid and install.runtime_ready(rid) and install.current_engine():
        return 0
    return core.emit(install.setup_status())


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
    """Report the failure of an engine setup that has stopped."""
    if failure := install.setup_diagnosis():
        return failure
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


STILL_SETTING_UP = "still being set up: Theodore is working on it in the background now"


def doctor(as_json: bool) -> int:
    account.import_pending_activation()
    ensure_hosts()
    _host_commands.ensure_instructions()
    resumed = resume_background()
    install.observe_update_jobs()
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
            node_version = subprocess.run([str(node), "--version"], capture_output=True, text=True, timeout=30,
                                          creationflags=core.NO_WINDOW).stdout.strip() or "did not answer"
        except (OSError, subprocess.TimeoutExpired):
            node_version = "did not start"
        add("ok" if node_version.startswith("v") else "fail", "runtime", f"{snap['runtime_id']} (Node {node_version})")
    elif Job("setup").alive():          # on its way, not failed: the same thing the last line says
        add("warn", "runtime", STILL_SETTING_UP)
    else:
        add("fail", "runtime", "not installed yet")
    coming = not snap["engine"] and _engine_job_alive()
    add("ok" if snap["engine"] else "warn" if coming else "fail", "engine",
        f"{snap['engine'] or (STILL_SETTING_UP if coming else 'not installed')}" + (f" ({snap['engine_kind']})" if snap["engine_kind"] else "")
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
        cli = _host_commands._codex_cli(found) if name == "codex" and not core.cloud_sandbox() else None
        if cli and _host_commands._codex_way(cli) == "none":
            add("ok", f"assistant {name}", f"{where}; Codex {cli.get('version') or 'here'}, before 0.122: it cannot load Theodore's plugin "
                "(Theodore registers itself there once Codex is updated)")
            continue
        registered = None if core.cloud_sandbox() else _host_commands._host_registration(name, found)
        host = "claude-code" if name == "claude" else name
        if registered is False and without_plugin.added(_host_commands._host_record(), host):
            add("ok", f"assistant {name}", f"{where}; Theodore is there without its plugin, which is turned off")
        elif registered is False:
            add("warn", f"assistant {name}", f"{where}; Theodore's plugin is not registered in it: run {quoted_launcher()} hosts register, "
                "then start a new session")
        else:
            add("ok", f"assistant {name}", where + ("; Theodore's plugin is registered" if registered else
                                                    "" if core.cloud_sandbox() else
                                                    "; whether Theodore's plugin is registered could not be checked (its command did not answer)"))
    written = _host_commands._host_record().get(routing.RECORD_KEY) or {}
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
    plugin_job = Job("plugin-update")
    if plugin_job.alive() and (install._newer(str(update.get("version") or ""), snap["plugin_version"])
                               or plugin_job.read().get("phase", "").startswith("updating ")):
        add("ok", "plugin files", f"updating to {update.get('version')} in the background; used from the next session")
    elif notice:
        add("warn", "plugin files", notice.removeprefix("THEODORE NOTICE: ").removesuffix(" Tell the user once; it does not stop this task."))
    elif update.get("retry") or "updated" in (update.get("hosts") or {}).values():
        add("warn" if update.get("retry") else "ok", "plugin files",
            f"last update to {update.get('version')}: " + "; ".join(f"{h} {r}" for h, r in sorted(update["hosts"].items())))
    engine_failed = install.update_state().get("failed") or {}
    if engine_failed.get("version") and engine_failed.get("version") != snap.get("engine"):
        add("warn", "engine update", f"engine {engine_failed['version']} is pending: it failed its check ({engine_failed.get('reason', 'unknown')}); "
            f"engine {snap.get('engine')} keeps working and the update is tried again after six hours")
    if failures := install.update_state().get("failures"):
        failure = failures[-1]
        when = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(failure["at"]))
        add("warn", "last update failure", f"{when} ({failure['source']}): {failure['reason']}")
    if core.host_executable("claude") or core.host_executable("codex"):
        state = _host_commands._host_record().get("settings")
        off = state == "off"
        add("ok", "host settings", f"on: rules in the assistants' settings let Theodore's own commands run without asking each time "
            f"(to take them out: {quoted_launcher()} hosts settings --remove)" if state == "on" else
            "none written: Theodore's skills carry the permissions they need, and Claude Code asks once to load each of them")
        note = _host_commands.claude_policy_note() if core.host_executable("claude") else None
        if note:
            add("ok", "claude policy", note)
        if not off:
            shim = _host_commands._shim_paths(_host_commands._host_record())
            core.shim_reset()
            if core.shim_active():
                add("ok", "short command", f"theodore is on this shell's PATH ({shutil.which(core.SHIM_NAME)}); Theodore's texts name it")
            elif shim and _host_commands._shim_written():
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
        elif _engine_job_alive():
            missing.append("the engine: Theodore is setting it up in the background now")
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
    settings = core.read_json(_host_commands._claude_settings_path())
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
    # "Start a new session" only in Codex here: doctor also runs in conversations that have Theodore (in Claude Code's
    # set-up conversation the welcome asks for /reload-plugins, welcome._reload_needed); the Claude app's chats only when
    # asked, and then what the set-up said about them (desktop.chats_sentence: the link that adds Theodore's plugin to the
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
    asked_at = int(core.now())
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
        if pinned := install.pins().get("engine"):
            raise Status("OK", f"engine pinned to {pinned}; channel offers {target}, which is not installed while the pin holds.",
                         f"to update, run {launcher} update --unpin, then {launcher} update --apply; otherwise nothing to do.",
                         f"Theodore is pinned to version {pinned}, so it is not updating.")
        failed = install.update_state().get("failed") or {}
        if failed.get("version") == target:
            raise Status("RETRY", f"engine {target} failed its self-test ({failed.get('reason', 'unknown')}); engine {now_current} stays in use.",
                         "continue with the current engine; do not retry more than once a day.", f"A Theodore update did not pass its checks, so I am staying on version {now_current}.")
        if refused := _engine_update_refused(asked_at, target, now_current):
            raise refused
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
    sources += [script.parent for script in _host_commands._claude_skill_launchers()]
    return core.refresh_stable_launcher(sources)


def update_check_job() -> int:
    """Background (install.check_updates_when_due, from a command or the MCP server when no service runs this): the
    update check as the service's clock runs it, when it is still due (another process may have run it meanwhile). A
    moved channel's mark is taken first, as the service's clock takes it, so it starts one check, not one per command.
    What the check learns that must stop the assistant (a withdrawn engine, a plugin too old) is kept in the update
    state and said by the next command; nothing is printed here."""
    job = Job(install.UPDATE_CHECK_JOB)
    job.begin("check")
    if install.update_due():
        nudged = bool(install.update_state().get("nudge_pending"))
        if nudged:
            install.save_update_state(nudge_pending=False)
        install.background_update_check(force=nudged)
    job.finish()
    return 0


def plugin_update_job() -> int:
    job = Job("plugin-update")
    job.begin("plugin")
    try:
        _update_plugins(job)
    except Exception as exc:
        job.fail("INTERNAL", str(getattr(exc, "summary", exc)))
        install.observe_update_jobs()
        faults.job_failed("plugin-update", exc)
        return 78
    job.finish()
    return 0


def _update_plugins(job: Job) -> None:
    state = install.update_state()
    latest = str(state.get("plugin_latest") or "")
    attempt = state.get("plugin_update") or {}
    # Carried over only from this client's own attempt at this version: an older client's "updated" may be an exit 0
    # that changed nothing, and its retry times would hold this client's job back.
    ours = attempt.get("version") == latest and attempt.get("client") == __version__
    retry = dict(attempt.get("retry") or {}) if ours else {}
    results = dict(attempt.get("hosts") or {}) if ours else {}
    results.pop("launcher", None)
    record = _host_commands._host_record()
    now = int(core.now())
    updated = False

    def due(host: str) -> bool:
        return now >= (retry.get(host) or {}).get("at", 0)

    def result(host: str, detail: str) -> None:
        nonlocal updated
        results[host] = detail
        if detail in ("current", "updated"):
            retry.pop(host, None)
            updated |= host != "theodore" and detail == "updated"
        else:
            count = (retry.get(host) or {}).get("count", 0) + 1
            delay = install.PLUGIN_RETRY_S[min(count, len(install.PLUGIN_RETRY_S)) - 1]
            retry[host] = {"count": count, "at": int(core.now()) + delay}
            install.record_update_failure(f"plugin-update/{host}", detail, cause="PLUGIN_UPDATE")

    def without(host: str, tool: str | None) -> None:
        """An assistant without the plugin: the parts added there instead are brought up to Theodore's plugin copy."""
        if not due(host):
            return
        detail = without_plugin.refresh(host, tool, record, plugin)
        if detail is None:
            results.pop(host, None)
            retry.pop(host, None)
            return
        _host_commands._save_host_record(record)
        result(host, detail)

    plugin = core.home().plugin
    claude = core.host_executable("claude")
    # Claude Code's copy is updated whoever added it: claude_registered False says only that Theodore did not add it
    # (so the uninstall leaves it), and the copy it records is Theodore's plugin all the same (7 Dec: a Windows user's
    # Claude Code stayed on plugin 0.5.2, skipped by every job without a word).
    claude_version = _host_commands._claude_plugin_version(claude) if claude else None
    codex = core.host_executable("codex")
    cli = _host_commands._codex_cli(codex) if codex and record.get("codex_registered") is not False else None
    codex_version = _host_commands._codex_plugin_version(codex, cli) if cli is not None else None
    local = core.read_json(plugin / "plugins" / "theodore" / ".claude-plugin" / "plugin.json").get("version")
    if latest and local and not install._newer(latest, str(local)):
        result("theodore", "current")
    elif due("theodore") and (not latest or local or any(v is not None and install._newer(latest, v)
                                                        for v in (claude_version, codex_version))):
        try:
            job.progress("refreshing Theodore's local marketplace")
            keys = " ".join(f"{kid}={x}" for kid, x in core.manifest_keys().items())
            with contextlib.redirect_stdout(sys.stderr):
                install_plugin(str(core.config().get("dl_base") or ""), keys)
            result("theodore", "updated")
        except Status as status:
            result("theodore", f"its copy could not be refreshed: {status.summary}"[:200])

    # Claude Code with no copy from Theodore's marketplace but an older one synced from the person's Claude account
    # (8 Dec: a Windows Code tab on 0.5.13 so, while 0.5.32 was current): `claude plugin update` cannot reach that copy
    # and claude.ai brings it up to date only when its marketplace syncs. Theodore installs its own copy, as the set-up
    # does, which Claude Code loads in place of the synced one (an installed marketplace plugin outranks a synced one of
    # the same name: code.claude.com/docs/en/plugins/loading.md, "Name conflicts") and the job keeps current from then
    # on; the synced copy is turned off (_claude_code_one_copy). Not where Theodore's own copy was there once and is
    # gone (the person took it out) or Theodore was unregistered: the notice names claude.ai's step there.
    synced = _host_commands._claude_synced_version(claude) if claude and claude_version is None else None
    if synced and latest and install._newer(latest, synced) and "claude_registered" not in record \
            and not _host_commands._hosts_unregistered_path().exists():
        if due("claude-code"):
            job.progress("installing Theodore's own copy in Claude Code beside the account's")
            why, _refused = _host_commands._claude_install(claude, record, core.config(), plugin)
            _host_commands._save_host_record(record)
            _host_commands._claude_code_one_copy()
            installed = _host_commands._claude_plugin_version(claude)
            if installed and not install._newer(latest, installed):
                result("claude-code", "updated")
            else:
                result("claude-code", f"its copy synced from claude.ai is {synced}, and Theodore's own could not be added "
                                      f"({why or 'not listed after its install'})"[:300])
    elif claude_version is None:
        without("claude-code", claude)
    elif latest and claude_version and not install._newer(latest, claude_version):
        result("claude-code", "current")
    elif due("claude-code"):
        job.progress("updating Claude Code's plugin")
        market, market_out = _host_commands._run([claude, "plugin", "marketplace", "update", "theodore"], timeout=60)
        code, out = _host_commands._run([claude, "plugin", "update", "theodore@theodore"], timeout=60)
        installed = _host_commands._claude_plugin_version(claude) if code == 0 and latest else None
        if code != 0:
            result("claude-code", f"claude plugin update failed: {(out.splitlines() or ['no output'])[-1]}"[:200])
        elif latest and (installed is None or install._newer(latest, installed)):
            # Exit 0 is no proof: with its marketplace not refreshed, `plugin update` finds nothing newer and says so.
            why = f"; its marketplace update said: {(market_out.splitlines() or ['no output'])[-1]}" if market != 0 else ""
            result("claude-code", f"claude still reports {installed or 'no installed version'} after update (expected {latest}){why}"[:300])
        else:
            result("claude-code", "updated")

    if codex_version is None:
        without("codex", codex)
    elif latest and codex_version and not install._newer(latest, codex_version):
        result("codex", "current")
    elif due("codex"):
        job.progress("updating Codex's plugin")
        if _host_commands._codex_offers(cli, "marketplace", "upgrade") and not _host_commands._codex_lists(codex, cli, "marketplace", str(plugin)):
            _host_commands._run([codex, "plugin", "marketplace", "upgrade", "theodore"], timeout=300)
        code, out, _kind = _host_commands._codex_install(codex, plugin, cli)
        installed = _host_commands._codex_plugin_version(codex, cli) if code == 0 and latest else None
        if code != 0:
            result("codex", f"codex plugin add failed: {out}"[:300])
        elif latest and installed != latest:
            result("codex", f"codex still reports {installed or 'no installed version'} after add (expected {latest})")
        else:
            result("codex", "updated")
    refreshed = refresh_stable_launcher()
    if refreshed:
        results["launcher"] = refreshed
    finished = int(core.now())
    hosts = {k: results[k] for k in ("claude-code", "codex") if k in results}
    ok = bool(hosts) and all(v in ("current", "updated") for v in hosts.values())
    install.save_update_state(plugin_update={**attempt, "version": latest, "client": __version__, "ok": ok, "hosts": results, "retry": retry,
                                             "finished": finished, "next_check": min((r["at"] for r in retry.values()),
                                                                                     default=finished + install.DAY)})
    if updated:
        install.announce("plugin", latest)
    core.log(f"plugin update to {latest}: {results}")


def _engine_update_refused(asked_at: int, target: str, now_current: str | None) -> Status | None:
    """The answer for an engine update this `update --apply` started and that ended on a status of its own (a licence
    the engine refused at its self-test, TR-95QHFB): that status, never "still downloading" asked again forever."""
    install.observe_update_jobs()
    failures = [f for f in install.update_state().get("failures") or [] if isinstance(f, dict)
                and f.get("source") == "engine-update" and int(f.get("at") or 0) >= asked_at]
    if not failures:
        return None
    failure = failures[-1]
    status, reason = str(failure.get("status") or "RETRY"), str(failure.get("reason") or "unknown")
    code = re.search(r"\b(entitlement_[a-z_]+)\b", reason)
    if status == "NO_ENTITLEMENT" and code and code.group(1) != "entitlement_expired":
        return install._refusal_status(code.group(1))
    if status not in core.EXIT or status in ("OK", "INTERNAL", "SETUP_IN_PROGRESS"):
        status = "RETRY"
    return Status(status, f"engine {target} was not installed ({reason}); engine {now_current or 'none'} stays in use.",
                  "run the same command again now; if the same answer comes back, continue with the current engine.",
                  "A Theodore update could not be installed just now; the current version keeps working.")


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
        install.observe_update_jobs()
        file_internal_report(f"the engine could not be installed: {core.scrub_secrets(str(exc))[:300]}", "update")
        return 1
    except Status as status:
        job.fail(status.name, status.summary)
        install.observe_update_jobs()
        return status.code
    except Exception as exc:
        job.fail("INTERNAL", f"{exc.__class__.__name__}: {exc}")
        install.observe_update_jobs()
        if not faults.machine_condition(exc):
            file_internal_report(f"the engine could not be installed: {core.scrub_secrets(f'{exc.__class__.__name__}: {exc}')[:300]}", "update")
        return 78


def _check_in_the_new_client(version_: str) -> None:
    """After a switch, the new client's own update check, started now: the check that brought it leaves the plugin
    update and the packs to it (install.client_switch_ahead), so they follow in the same session rather than at the
    next command. It waits for that check to end (one check at a time); still running, the next entry point starts it
    (the new client finds the check due: _checked_by_another_client). Never raises."""
    try:
        home = core.home()
        target = home.client / version_
        python = home.runtime_python()
        if version_ == __version__ or core.read_text(home.client / "current.txt") != version_:
            return                          # not switched (a pin, a floor, a newer document): nothing new to start
        if python is None or not python.is_file() or not (target / "__main__.py").is_file():
            return
        check = Job(install.UPDATE_CHECK_JOB)
        if check.wait(30):
            check.spawn(["update", "--check-job"], client_dir=target, python=python)
    except Exception as exc:  # noqa: BLE001  the next entry point checks anyway
        core.log(f"client update: the new client's check not started ({exc.__class__.__name__}: {exc})")


def client_update_job(version_: str, sha256: str, runtime_id: str | None = None, issued: str | None = None) -> int:
    job = Job("client-update")
    job.begin("client")
    try:
        with core.lock("client-update"):
            install.update_client(version_, sha256, runtime_id or None, float(issued) if issued else None, job=job)
            refresh_stable_launcher()       # the plugin that called may carry a newer launcher than <home>/bin's
        job.finish()
        _check_in_the_new_client(version_)
        return 0
    except Exception as exc:
        job.fail(getattr(exc, "cause", None) or getattr(exc, "name", "INTERNAL"), str(getattr(exc, "summary", exc)))
        install.observe_update_jobs()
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
    if background and not as_job and (not if_needed or needs_git_bash()):
        job = Job("git")
        with core.lock("job-git"):          # decided and spawned as one step: two callers at once begin one job
            if not job.alive():
                job.spawn(["tools", "install", "git", *(["--if-needed"] if if_needed else []), "--job"])
        return core.emit(Status("OK", "Git Bash is downloading in the background.", "continue.", "Git Bash is downloading."))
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
    # Record foreground installs too, so a fetch that stopped is restarted by the next guide, skill or doctor.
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
    path = _host_commands._claude_settings_path()
    settings = _host_commands._load_settings(path)
    if settings is None:
        return f"claude-code: settings not changed ({path} is not a valid JSON object)"
    env = settings.get("env", {})
    if not isinstance(env, dict):
        return f"claude-code: settings not changed ({path} has env in another shape than expected)"
    current = env.get("CLAUDE_CODE_GIT_BASH_PATH")
    if current and current != str(bash):       # the user already points Claude Code at a bash: never replaced
        return f"claude-code: CLAUDE_CODE_GIT_BASH_PATH is already set in {path}; left as it is"
    record = _host_commands._host_record()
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
        record["file_identity"] = _host_commands._identity(path)
    _host_commands._save_host_record(record)
    return f"claude-code: Git Bash set in {path}"


HOSTS_EVERY_S = 0.0             # the resident service sets 300: a process that runs many commands does this that often
_hosts_checked: list[float] = []


def ensure_hosts() -> None:
    """Finish the registration an installer left undone, then refresh the host settings. Never fails
    or prints in the command it runs in. A one-shot command does it once; the resident service, whose every guide,
    skill and doctor comes here, at most every HOSTS_EVERY_S (a burst of designers' first guides did it fifteen times
    at once, each reading and checking the hosts' settings files)."""
    now = time.monotonic()
    if HOSTS_EVERY_S and _hosts_checked and now - _hosts_checked[-1] < HOSTS_EVERY_S:
        return
    _hosts_checked[:] = [now]
    _host_commands.refresh_hosts()


# Downloads in the background that stopped before they finished (the computer slept, the user signed out, the process
# was killed) are started again by the next guide, skill or doctor, as the asset packs are (0.3.3): PortableGit
# here; the runtime and the first engine by the setup job, which every command restarts when it is not
# running. PortableGit is also begun here when it never started (no record at all) and Claude Code still finds no Git
# Bash: only the install page's installer starts it, and a plugin-first set-up never runs that (Windows rig 3, 8 Dec
# 2026: no Git, plugin added first, Claude Code's hooks failed in every session and blocked the Skill call). A failure
# that needs the user (a proxy sign-in, TLS inspection, a full disk, a refusal) is not retried; doctor names it. A
# record that is there but cannot be read (Windows: held by its writer or a scan) is left alone: read as "never
# started", it began a second extractor 14 s after the first had failed (rig 3, 0.5.36). Each row is decided and
# spawned under the job's lock, so two callers at once begin one job.
def resume_background() -> list[str]:
    """Restart each unfinished background fetch (see above). Returns what was started. Never fails the command."""
    started: list[str] = []
    try:
        for name, argv, present in (
                ("git", ["tools", "install", "git", "--if-needed", "--job"],
                 lambda: install.theodore_git_bash() or not needs_git_bash()),):     # the comma: a tuple of rows
            job = Job(name)
            try:
                with core.lock(f"job-{name}", timeout=5.0):
                    if _resume_row(job, argv, present):
                        started.append(name)
            except Status as status_:
                if not core.lock_busy(status_):     # another process is deciding it now
                    raise
    except Exception as exc:  # a convenience: never the reason a guide or doctor fails
        core.log(f"resume: not started ({exc.__class__.__name__}: {exc})")
        faults.job_failed("resume", exc)
    return started


def _resume_row(job: Job, argv: list[str], present) -> bool:
    """Begin or restart one background fetch when it needs it (resume_background, under the job's lock)."""
    if not job.path.exists():
        if present():
            return False
        job.spawn(argv)
        core.log(f"started the {job.name} download, which had never started")
        return True
    state = job._state()
    if not state or state.get("done") or job.alive():       # held, unreadable, finished or running: left alone
        return False
    if present():
        job.clear()
        return False
    if state.get("failed") and not install.resumable_failure(state):
        return False
    job.spawn(argv)
    core.log(f"resumed the {job.name} download that had not finished")
    return True


# --- the installer's plugin step ----------------------------------------------------------------------------------------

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
        raise api.setup_network_failed(error, f"{what} could not be downloaded from {base}") from None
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
        raise api.setup_network_failed(error, f"the plugin could not be downloaded from {base}") from None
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
        _host_commands._codex_mcp_for_windows(home.plugin / "plugins" / "theodore" / "mcp.json")
    else:
        plugin = home.plugin / "plugins" / "theodore"
        for program in [plugin / "skills" / name / "scripts" / "theodore" for name in ("pptx", "deck-design")] + \
                [plugin / "scripts" / name for name in ("theodore", "theodore-darwin", "theodore-linux-x64", "theodore-linux-arm64")]:
            if program.exists():
                program.chmod(0o755)
    front.refresh()                     # the native front this plugin carries, and launch.json (front.py)
    print(f"theodore-install: plugin {version} is in {home.plugin} (signed by {envelope.get('kid')})", flush=True)
    return 0
