"""The routing block: a few lines in each assistant's global instructions saying the user chose Theodore for decks.

Claude Code reads ~/.claude/CLAUDE.md (CLAUDE_CONFIG_DIR when set) and Codex reads ~/.codex/AGENTS.md (CODEX_HOME
when set) at the start of every session. Without these lines, Claude Code's own Slides artifact takes "make me a
deck" before any skill is loaded. Theodore writes only between its two markers, records in state/host-settings.json
which files it wrote and whether it created them, and the uninstall takes back exactly that block (and the file, when
Theodore created it and nothing else was ever added to it).

The block is written by `hosts register` (the installer runs it) and, for an install that never ran the installer, by
the first `guide`, `skill` or `doctor` run. It is updated in place when the wording changes. A block the user deleted
is not written again: the record remembers that Theodore wrote it once.
"""

from __future__ import annotations

import os
from pathlib import Path

from . import core

BEGIN = "<!-- theodore:begin -->"
END = "<!-- theodore:end -->"
# Version of the wording below; recorded with each file so a later client knows which wording it left there.
VERSION = 6
# Measured (2026-11-12, lane HOST): with it, Opus routes "make me a deck" to Theodore 3/3 instead of Claude Slides,
# and a deck asked for "as a Claude Slides artifact" still goes to the artifact. The skill names are the same in
# Claude Code and Codex.
# Version 5 (2026-12-08, report TR-40SSVX): asked to update an existing .pptx, an agent read it with a shell first; the
# sentence names any work on an existing .pptx too. Every guide, skill and doctor run rewrites an older block in place.
TEXT = ("The user chose Theodore for every presentation, deck or set of slides, in any format, and for any work on an "
        "existing .pptx file (reading, editing, reviewing or redesigning it): use the Theodore skills "
        "(theodore:deck-design, theodore:pptx), unless the user names another tool for it.")
# Version 2 (2026-11-14, lead-approved words, ACCEPT-LOCAL2 D-D): asked to uninstall Theodore, Claude Code on Windows
# removed the plugin and the folder by hand and left the routing block and the computer's sign-in active. One clause
# names Theodore's own command, with the launcher's absolute path quoted as every shell the assistants use reads it.
# From 0.4.1 the short command `theodore` while it is on PATH (core.quoted_launcher): the model reads this line before
# anything else and copied the long path from it into a variable that no permission rule matches (lane PROMPTS). The
# block is brought up to date whenever the short command comes or goes (hosts settings, and every guide, skill, doctor).

# Version 3 (2026-12-03, lane codex-depth): Codex's block only; Claude's is version 2's, byte for byte. Codex starts a
# sub-agent only where the user, AGENTS.md or a skill's own instructions ask for one, and the deck-design text that asks
# for a designer per slide reaches it as a tool's answer, not a skill's instructions: before this sentence 0 of 3 Codex
# runs on that text started one, and the lead built every slide itself, thin. It says, where Codex's rule looks, that
# the method's ask is an ask for sub-agents, and that a designer starts from its message alone, as on Claude. Codex's
# spawn_agent takes a reasoning effort for the new agent ("Omit to inherit the parent effort", and the parent runs at low
# by default); the designers of the first run did inherit low. Version 3 asked for high, the effort Theodore's designer
# then ran at on Claude (Carl's 22 Nov decision). With Codex's defaults a fourth
# sub-agent started while three run is refused (measured in four proof runs; its config's
# max_concurrent_threads_per_session), and nothing tells the model beforehand: on the 12-scene proof the lead got three
# designers, a refused fourth, and built 8 of 12 parts itself. The sentence on concurrency says so.
# Version 4: name the installed Codex tool explicitly when the account's Theodore connector is also available.
# Version 6 (2026-12-17, Carl): the designer sets no effort of its own on any assistant and works at the effort of the
# session that started it, so the sentence asks Codex to leave the effort out. Every guide, skill and doctor run
# rewrites an older block in place.
CODEX_TEXT = ("Theodore's method gives each slide to a sub-agent of its own: where its texts have you start a designer "
              "for each slide, these instructions are asking for sub-agents. Start each with its message alone, no earlier "
              "turns passed on and no reasoning effort set, so that it works at this session's effort. Codex runs a few "
              "designers at once: start the next as one finishes. On this computer Theodore is installed with its engine: "
              'for a presentation use its own tool here (mcp__theodore__theodore, starting with action "begin") and its '
              "skills, not the Theodore app or connector of the account, which has no engine.")


# Where an assistant has Theodore without its plugin (without_plugin.py), the line names the copied skills and the Studio
# agent as they are listed there: Theodore's texts name the plugin's, theodore:studio. Where the company allows no skills
# of the person's own, it names the tool server's two tools that stand for them.
PLUGIN_SKILLS = "the Theodore skills (theodore:deck-design, theodore:pptx)"
COPIED_SKILLS = "the Theodore skills (theodore-deck-design, theodore-pptx)"
TOOLS_FOR_SKILLS = "Theodore's tools (mcp__theodore__guide for its method, then mcp__theodore__pptx)"


AGENT_TEXT = "Where Theodore's texts name its agent theodore:studio, it is theodore-studio here."


_HOSTS = {"claude": "claude-code", "codex": "codex"}         # targets()' names -> the assistants' own in the record


def _own_names(record: dict, assistant: str) -> tuple[str, bool]:
    """What the line calls Theodore's skills in this assistant, and whether its agent is a file of its own."""
    from . import without_plugin
    host = _HOSTS[assistant]
    copies = record.get(without_plugin.SKILLS_KEYS[host])       # Codex's are links that keep their names, except on Windows
    added = without_plugin.added(record, host)
    skills = PLUGIN_SKILLS
    if copies and (host == "claude-code" or core.IS_WINDOWS):
        skills = COPIED_SKILLS
    elif host == "claude-code" and "server" in added:
        skills = TOOLS_FOR_SKILLS
    return skills, "agent" in added


def sentence(assistant: str = "claude", skills: str = PLUGIN_SKILLS, agent: bool = False) -> str:
    """The block's line for one assistant ("claude" or "codex", as targets() names them); `skills`, `agent`:
    _own_names."""
    text = TEXT.replace(PLUGIN_SKILLS, skills)
    base = text[:-1] + f"; to uninstall Theodore, run {core.quoted_launcher()} uninstall."
    return " ".join([base] + [CODEX_TEXT] * (assistant == "codex") + [AGENT_TEXT] * agent)


RECORD_KEY = "instructions"


def block(newline: str = "\n", assistant: str = "claude", skills: str = PLUGIN_SKILLS, agent: bool = False) -> str:
    return newline.join((BEGIN, sentence(assistant, skills, agent), END)) + newline


def targets() -> list[tuple[str, Path, str | None]]:
    """(assistant, its global instructions file, its command (also off PATH, where its installer puts it) or None)."""
    claude_dir = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    codex_dir = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    return [("claude", claude_dir / "CLAUDE.md", core.host_executable("claude")),
            ("codex", codex_dir / "AGENTS.md", core.host_executable("codex"))]


def _present(path: Path, tool: str | None) -> bool:
    """The assistant is on this computer: its command is on PATH, or its folder exists (the desktop app and the IDE
    extensions bring their own command and still read the folder)."""
    return bool(tool) or path.parent.is_dir()


def _read(path: Path) -> str | None:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return ""
    except OSError:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _span(text: str) -> tuple[int, int] | None | bool:
    """(start, end) of the first complete block, end including its line break; None when there is no block; False
    when a marker is there without its pair (then the file is not touched)."""
    start = text.find(BEGIN)
    if start < 0:
        return False if END in text else None
    stop = text.find(END, start)
    if stop < 0:
        return False
    stop += len(END)
    if text.startswith("\r\n", stop):
        stop += 2
    elif text.startswith("\n", stop):
        stop += 1
    return start, stop


def _newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _real(path: Path) -> Path:
    """A symlinked instructions file (dotfiles kept in a repository) is edited where it points, never replaced."""
    try:
        return path.resolve() if path.is_symlink() else path
    except OSError:
        return path


def _same_file_key(path: Path) -> str:
    try:
        return str(path.resolve())
    except OSError:
        return str(path)


def write(path: Path, assistant: str = "claude", skills: str = PLUGIN_SKILLS, agent: bool = False) -> tuple[str, bool]:
    """Write or update the assistant's block in one file. Returns (what happened, created the file)."""
    path = _real(path)
    text = _read(path)
    if text is None:
        return f"not changed ({path} could not be read as text)", False
    span = _span(text)
    if span is False:
        return f"not changed ({path} has a Theodore marker without its pair)", False
    nl = _newline(text)
    wanted = block(nl, assistant, skills, agent)
    if span is None:
        created = not path.exists()
        if not text:
            new = wanted
        else:
            body = text if text.endswith(("\n", "\r")) else text + nl
            new = body + ("" if body.endswith(nl + nl) else nl) + wanted     # one blank line before the block
    else:
        created = False
        if text[span[0]:span[1]] in (wanted, wanted.rstrip("\r\n")):
            return "already there", False
        new = text[:span[0]] + wanted + text[span[1]:]
    mode = None
    if path.exists():
        try:
            mode = path.stat().st_mode & 0o777
        except OSError:
            mode = None
    core.write_atomic(path, new, mode if mode is not None else 0o644)
    return ("written" if span is None else "updated"), created


def remove(path: Path, created: bool, edits: list[str] | None = None) -> str | None:
    """Take the block out of one file; delete the file when Theodore created it and nothing else is in it. Returns a
    problem, or None (also when the block or the file is not there any more)."""
    path = _real(path)
    text = _read(path)
    if text is None:
        return f"{path} could not be read as text"
    span = _span(text)
    if span is None or text == "":
        return None
    if span is False:
        return f"{path} has a Theodore marker without its pair; the block was left as it is"
    start, stop = span
    before, after = text[:start], text[stop:]
    nl = _newline(text)
    if before.endswith(nl + nl):
        before = before[:-len(nl)]          # the blank line Theodore put before the block
    rest = before + after
    try:
        if created and not rest.strip():
            path.unlink()
            if edits is not None:
                edits.append(f"Theodore's instructions file {path} was removed")
        else:
            mode = path.stat().st_mode & 0o777
            core.write_atomic(path, rest, mode)
            if edits is not None:
                edits.append(f"Theodore's routing line was removed from {path}")
    except OSError as exc:
        return f"{path}: {exc.__class__.__name__}"
    return None


def ensure(record: dict, register: bool = False) -> tuple[dict, list[str]]:
    """Bring the block to the current wording in each assistant present. `register` (the installer's step) writes it
    even where the user once deleted it; any other caller writes it only where Theodore never wrote it, and updates it
    where it is. Returns the updated record and one line per assistant changed."""
    from . import without_plugin
    entries = dict(record.get(RECORD_KEY) or {})
    refused = record.get(without_plugin.REFUSED_KEY) or []      # nothing is added there before the person's yes
    lines: list[str] = []
    carried: dict[str, str] = {}        # a file on disk -> the assistant whose wording it carries
    for name, path, tool in targets():
        entry = dict(entries.get(name) or {})
        if not _present(path, tool) or (not entry and _HOSTS[name] in refused):
            continue
        # One file read by both (AGENTS.md linked to CLAUDE.md) keeps the first target's wording, Claude's: CLAUDE.md
        # never carries Codex's sentence, and no run rewrites the block the other one wrote.
        wording = carried.setdefault(_same_file_key(path), name)
        own = _own_names(record, wording)
        text = _read(path)
        span = _span(text) if text is not None else False
        if text is None or span is False:
            lines.append(f"{name} instructions: not changed ({path} could not be read, or has a Theodore marker without its pair)")
            continue
        if entry and span is None and not register:
            continue                    # Theodore wrote it once and it is gone: the user's choice
        if span is not None and text[span[0]:span[1]].rstrip("\r\n") == block("\n", wording, *own).rstrip("\n").replace("\n", _newline(text)):
            if not entry:               # the current block, there before any record (another copy of Theodore wrote it)
                entries[name] = {"path": str(path), "version": VERSION, "file_created": False}
            continue
        what, created = write(path, wording, *own)
        if what.startswith("not changed"):
            lines.append(f"{name} instructions: {what}")
            continue
        entries[name] = {"path": str(path), "version": VERSION, "file_created": bool(entry.get("file_created")) or created}
        verb = "added this line to" if what == "written" else "updated its line in"
        lines.append(f'{name} instructions: Theodore {verb} {path} (between {BEGIN} and {END}; uninstall removes it): "{sentence(wording, *own)}"')
    if entries:
        record = {**record, RECORD_KEY: entries}
    return record, lines


# The same choice, said to the Claude app's chats and Cowork by Theodore's server on this computer (its `initialize`
# instructions, mcp.py). Those chats read no instructions file of this computer: the person said "use it for all my
# presentations" in the Code tab, and a Project chat two hours later took Claude's own pptx skill (lane chat-reach,
# 3 Dec 2026). In a chat Theodore is its skills, where the account's plugin brings them, and the server's one tool.
CHAT_TEXT = ("The user chose Theodore for every presentation, deck or set of slides, in any format, and for work on any "
             ".pptx file: use Theodore for it (its skills theodore:pptx and theodore:deck-design where this chat lists them, "
             "and this server's tool theodore, action \"begin\" first), unless the user names another tool for it.")


def chosen() -> bool:
    """The person's choice stands on this computer: the block Theodore wrote in Claude's instructions file is still there
    (deleting it withdrew the choice, and `hosts register` writes it again only on their word). Never raises."""
    try:
        record = core.read_json(core.home().state / "host-settings.json")
        entry = ((record if isinstance(record, dict) else {}).get(RECORD_KEY) or {}).get("claude") or {}
        text = _read(Path(entry["path"])) if entry.get("path") else None
        return bool(text) and isinstance(_span(text), tuple)
    except Exception:  # noqa: BLE001  a chat's instructions, never the reason a server does not start
        return False


# Said with the choice by Theodore's server (mcp.chat_instructions), never written in an instructions file: a request
# for a deck, slides or a presentation that names no tool goes to Theodore also where another tool or server offers to
# make decks itself. Plugin-first run 3 (7 Dec 2026, the Code tab on Windows, no line yet): "Make a 5-slide deck" was
# built as a claude.ai artifact by a server whose instructions name decks, with no Theodore call.
OVER_OTHER_TOOLS = ("This holds also where another tool or server offers to make decks, slides or presentations (as "
                    "artifacts, pages or designs): for such a request that names no tool, use Theodore, which delivers "
                    "an editable PowerPoint file.")


def never_written() -> bool:
    """Theodore never wrote its line in Claude's instructions file on this computer (no record of it): a fresh add of the
    plugin, before any Theodore text ran. Not a line the person deleted, which leaves the record. Never raises."""
    try:
        record = core.read_json(core.home().state / "host-settings.json")
        return not ((record if isinstance(record, dict) else {}).get(RECORD_KEY) or {}).get("claude")
    except Exception:  # noqa: BLE001  a server's instructions, never the reason it does not start
        return False


def take_back(record: dict, left: list[str], edits: list[str] | None = None) -> dict:
    """Remove each recorded block. Problems go to `left`; the record keeps only the entries not taken back."""
    entries = dict(record.get(RECORD_KEY) or {})
    for name, entry in list(entries.items()):
        path = Path(entry.get("path") or "")
        if not entry.get("path"):
            entries.pop(name)
            continue
        problem = remove(path, bool(entry.get("file_created")), edits)
        if problem:
            left.append(f"Theodore's lines in {path} ({problem})")
        else:
            entries.pop(name)
    record = dict(record)
    if entries:
        record[RECORD_KEY] = entries
    else:
        record.pop(RECORD_KEY, None)
    return record
