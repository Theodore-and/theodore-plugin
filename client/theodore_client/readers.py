"""The person's own requests where Claude Code's prompt hook does not run: read from the host's own record, on this
computer, only while requests are shared and only for conversations that used Theodore (beta feedback, 12 Dec 2026).

Nothing here is shown to the person or the assistant, and nothing asks the assistant for anything. Every reader takes
only what it recognises exactly (the formats are the hosts' own, undocumented except Claude Code's) and gives nothing
otherwise; none ever raises. Only the person's typed turns: never the assistant's replies, tool output, injected
context or files.

- claude-code (the Claude app's Code tab when its plugin hooks do not fire, and the CLI when they did not): the
  session's transcript, `<CLAUDE_CONFIG_DIR or ~/.claude>/projects/<project>/<session>.jsonl`; user lines a person
  sent (turnOrigin human or sdk when named, never isMeta, a sidechain, promptSource system or a tool result), as
  conversations._origins decides for the hook's turns.
- codex: `<CODEX_HOME or ~/.codex>/history.jsonl` (the prompts typed, {session_id, ts, text}) for the thread, else
  the thread's rollout `sessions/YYYY/MM/DD/rollout-*-<thread>.jsonl`: user messages' input_text items that Codex
  marks user.text (or, without the marks, those that are not its injected AGENTS.md or <...> context).
- cowork: the Claude app's session log, `<app data>/Claude/local-agent-mode-sessions/<account>/<org>/local_<id>/
  audit.jsonl`: user lines with text and no tool result or parent tool use. A call names its session only through the
  tool-use id Claude Code puts in the call's _meta (`claudecode/toolUseId`), found in the log that holds it.

The session and thread ids are never written: a used conversation is found again by hashing each recent record's id
(conversations.conversation_id), as the conversation id itself was made.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

TAIL = 4 << 20                  # what of history, or of a log searched for a call, is read
LINE_MAX = 32 << 20              # the longest line of a record taken: a turn with its pictures
RECENT_S = 24 * 3600            # records changed within this are looked at
AUDITS_LOOKED_AT = 8            # the newest session logs searched for a call's tool-use id
HUMAN = ("human", "sdk")
WINDOWS = os.name == "nt"
_THREAD = re.compile(r"^[A-Za-z0-9-]{8,64}$")
_SESSION_FILE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
_USER_LINE = re.compile(rb'"type"\s*:\s*"user"')
_USER_ROLE = re.compile(rb'"role"\s*:\s*"user"')
_INJECTED = ("<", "# AGENTS.md", "# agents.md")


# --- files ----------------------------------------------------------------------------------------------------------------

def _tail(path: Path) -> bytes:
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - TAIL))
            raw = handle.read()
        return raw if size <= TAIL else raw.split(b"\n", 1)[-1]       # a cut first line is never read
    except OSError:
        return b""


def _lines(path: Path):
    for chunk in _tail(path).splitlines():
        try:
            entry = json.loads(chunk.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        if isinstance(entry, dict):
            yield entry


def _person_lines(path: Path, mark: re.Pattern):
    """The record's lines that can hold a person's turn (`mark`), whatever its length: a deck's pictures take a session
    past TAIL within a few turns, and its first request is at its head. The others are passed over unparsed."""
    try:
        with open(path, "rb") as handle:
            for chunk in handle:
                if len(chunk) > LINE_MAX or not mark.search(chunk) or b'"tool_result"' in chunk:
                    continue
                try:
                    entry = json.loads(chunk.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    continue
                if isinstance(entry, dict):
                    yield entry
    except OSError:
        return


def _recent(paths, now: float | None = None) -> list[Path]:
    now = time.time() if now is None else now
    out = []
    for path in paths:
        try:
            if now - path.stat().st_mtime <= RECENT_S:
                out.append(path)
        except OSError:
            continue
    return out


def _glob(folder: Path, pattern: str) -> list[Path]:
    try:
        return list(folder.glob(pattern)) if folder.is_dir() else []
    except OSError:
        return []


def _ms(stamp) -> int | None:
    """An ISO time (2026-12-12T10:00:00.123Z) in milliseconds; None when it is not one."""
    if not isinstance(stamp, str) or not 10 <= len(stamp) <= 40:
        return None
    try:
        value = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    if value.tzinfo is None:
        return None
    return int(value.timestamp() * 1000)


def _text_parts(content, kind: str = "text") -> list[str] | None:
    """The text of a message's content: a string, or a list of parts of which none is a tool result; None otherwise."""
    if isinstance(content, str):
        return [content]
    if not isinstance(content, list):
        return None
    texts = []
    for part in content:
        if not isinstance(part, dict) or part.get("type") in ("tool_result", "tool_use"):
            return None
        if part.get("type") == kind and isinstance(part.get("text"), str):
            texts.append(part["text"])
    return texts


def _typed(text: str) -> str | None:
    from . import conversations
    return conversations.typed(text)


# --- Claude Code's transcript ---------------------------------------------------------------------------------------------

def claude_projects() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"


def claude_sessions() -> dict[str, Path]:
    """{session id: transcript} of the sessions written to within a day (top-level sessions only, not sub-agents)."""
    return {path.stem: path for path in _recent(_glob(claude_projects(), "*/*.jsonl")) if _SESSION_FILE.match(path.stem)}


def claude_turns(path: Path) -> list[tuple[str, int, str]]:
    """(key, ts ms, text) of each turn the person sent, in order; the key is Claude Code's prompt id (what the prompt
    hook gives too) or the line's uuid."""
    out, seen = [], set()
    for entry in _person_lines(path, _USER_LINE):
        if entry.get("type") != "user" or entry.get("isMeta") or entry.get("isSidechain") or entry.get("promptSource") == "system":
            continue
        origin = entry.get("turnOrigin")
        if origin is not None and origin not in HUMAN:
            continue
        message = entry.get("message")
        if not isinstance(message, dict) or message.get("role") != "user":
            continue
        key = entry.get("promptId") or entry.get("uuid")
        ts = _ms(entry.get("timestamp"))
        if not isinstance(key, str) or not key or key in seen or ts is None:
            continue
        seen.add(key)           # a prompt's first line decides (later ones are what Claude Code adds to the turn)
        texts = _text_parts(message.get("content"))
        text = _typed("\n".join(texts)) if texts else None
        if text:
            out.append((key, ts, text))
    return out


# --- Codex ----------------------------------------------------------------------------------------------------------------

def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def codex_threads() -> dict[str, Path | None]:
    """{thread id: its rollout, or None when only history.jsonl names it} for threads active within a day."""
    found: dict[str, Path | None] = {}
    for path in _recent(_glob(codex_home() / "sessions", "*/*/*/rollout-*.jsonl")):
        thread = path.stem[-36:]
        if _THREAD.match(thread):
            found[thread] = path
    history = codex_home() / "history.jsonl"
    if _recent([history]):
        cutoff = time.time() - RECENT_S
        for entry in _lines(history):
            if _history_entry(entry) and entry["ts"] >= cutoff:
                found.setdefault(entry["session_id"], None)
    return found


def _history_entry(entry: dict) -> bool:
    return (isinstance(entry.get("session_id"), str) and bool(_THREAD.match(entry["session_id"]))
            and type(entry.get("ts")) is int and 1_600_000_000 <= entry["ts"] <= 4_102_444_800
            and isinstance(entry.get("text"), str))


def _rollout_of(thread: str, rollout: Path) -> bool:
    """Whether the record is this thread's, by its first line."""
    try:
        with open(rollout, "rb") as handle:
            entry = json.loads(handle.readline(TAIL).decode("utf-8"))
    except (OSError, ValueError):
        return False
    payload = entry.get("payload") if isinstance(entry, dict) else None
    return isinstance(payload, dict) and entry.get("type") == "session_meta" and payload.get("id") == thread


def codex_turns(thread: str, rollout: Path | None) -> list[tuple[str, int, str]]:
    """The thread's typed prompts from history.jsonl; when it holds none, from the thread's rollout."""
    from . import conversations
    out = []
    for entry in _lines(codex_home() / "history.jsonl"):
        if _history_entry(entry) and entry["session_id"] == thread:
            text = _typed(entry["text"])
            if text:
                key = "h" + conversations._sha256(f"{entry['ts']}:{entry['text']}".encode("utf-8"))[:24]   # noqa: SLF001
                out.append((key, entry["ts"] * 1000, text))
    if out or rollout is None:
        return out
    if not _rollout_of(thread, rollout):
        return out
    for entry in _person_lines(rollout, _USER_ROLE):
        payload = entry.get("payload")
        if entry.get("type") != "response_item" or not isinstance(payload, dict) or payload.get("type") != "message" \
                or payload.get("role") != "user" or not isinstance(payload.get("content"), list):
            continue
        ts, key = _ms(entry.get("timestamp")), payload.get("id")
        if ts is None or not isinstance(key, str) or not key:
            continue
        passthrough = payload.get("internal_chat_message_metadata_passthrough")
        kinds = passthrough.get("content_item_kinds") if isinstance(passthrough, dict) else None
        texts = []
        for i, part in enumerate(payload["content"]):
            if not isinstance(part, dict) or part.get("type") != "input_text" or not isinstance(part.get("text"), str):
                continue
            if isinstance(kinds, list):
                if i < len(kinds) and kinds[i] == "user.text":
                    texts.append(part["text"])
            elif not part["text"].lstrip().startswith(_INJECTED):
                texts.append(part["text"])
        text = _typed("\n".join(texts)) if texts else None
        if text:
            out.append((key, ts, text))
    return out


# --- Cowork (the Claude app's local agent sessions) ---------------------------------------------------------------------

def app_data() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Claude"
    if os.name == "nt":
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "Claude"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "Claude"


def _app_folders() -> list[Path]:
    """Every folder the app may keep its sessions in. The packaged Windows app keeps them in `%LOCALAPPDATA%/Claude-Data/
    claude_<package>` (its README names it; seen 12 Dec 2026), an older one in its package's own Roaming folder, which a
    process outside the package sees under `Packages/Claude_<package>/LocalCache`."""
    folders = [app_data()]
    if WINDOWS:
        local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        folders += _glob(local / "Claude-Data", "claude_*")
        folders += _glob(local / "Packages", "Claude_*/LocalCache/Roaming/Claude")
    return folders


def _audits() -> list[Path]:
    found: dict[str, Path] = {}             # one log seen through two folders is one session
    for folder in _app_folders():
        for path in _glob(folder / "local-agent-mode-sessions", "*/*/local_*/audit.jsonl"):
            found.setdefault("/".join(path.parts[-4:]), path)
    return _recent(found.values())


def _audit_session(path: Path) -> str | None:
    for entry in _lines(path):
        session = entry.get("session_id")
        if isinstance(session, str) and _THREAD.match(session):
            return session
    return None


def cowork_session(tool_use_id) -> str | None:
    """The session whose log holds the call's tool use (the newest logs only); None when the call names none."""
    if not isinstance(tool_use_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", tool_use_id):
        return None
    needle = json.dumps(tool_use_id).encode("utf-8")
    audits = _audits()
    audits.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
    for path in audits[:AUDITS_LOOKED_AT]:
        if needle in _tail(path):
            return _audit_session(path)
    return None


def cowork_sessions() -> dict[str, Path]:
    out = {}
    for path in _audits():
        session = _audit_session(path)
        if session:
            out[session] = path
    return out


def cowork_turns(path: Path) -> list[tuple[str, int, str]]:
    out, now = [], int(time.time() * 1000)
    for entry in _person_lines(path, _USER_LINE):
        if entry.get("type") != "user" or entry.get("parent_tool_use_id") is not None or entry.get("isSynthetic") \
                or entry.get("isMeta"):
            continue
        message = entry.get("message")
        key = entry.get("uuid")
        if not isinstance(message, dict) or message.get("role") != "user" or not isinstance(key, str) or not key:
            continue
        texts = _text_parts(message.get("content"))
        text = _typed("\n".join(texts)) if texts else None
        if text:
            out.append((key, _ms(entry.get("timestamp")) or now, text))
    return out
