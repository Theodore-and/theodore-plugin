"""Building a deck from a chat: Theodore's engine on this computer, run by the local server's one tool (`mcp --for
claude-desktop`, actions run, manual, read, write, edit, list, reveal).

A chat's own commands run in a cloud or a virtual machine, never on this computer, so the chat builds through this
server: it runs ONE Theodore engine command at a time (an argument list, never a shell string, only the engine's own
verbs, `pptx <verb> ...`) and reads and writes the deck's working files. What is confined, and how:

- Commands: the first argument is one of the engine's verbs (engine_verbs: the engine's own list); `python`, a shell, or any other program cannot be
  named. Options that drive another application (`doctor --powerpoint`, `--oracle`) are refused.
- Folders: every path in the arguments, and every path a file action names, is resolved (symbolic links followed) and
  must lie inside the deck's folder (the one the chat named, or the default: ~/Theodore on macOS,
  ~/Documents/Theodore elsewhere) or what the engine writes for the chat (render_roots);
  reads may also open the engine's own manual and references. Writes are text files only (WRITABLE). The deck's folder
  itself is never the filesystem's root, the home folder, a hidden or system folder, or one that holds Theodore.
- The deck script (deck.js, model-written JavaScript the engine runs with Node): every Node process the engine starts
  for a chat runs under Node's permission model (`--permission`): it reads only the engine, the runtime, the asset
  packs, the deck's folder, the render cache and a private state and temporary folder, and writes only the last three
  and the deck's folder; no child process, worker, inspector, WASI or addon outside the runtime. node_guard.js removes
  the network (Node 24's permission model does not cover it). The engine reads its licence from a copy in that private
  state folder, so the script never sees Theodore's own state.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import re
import hashlib
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import account, core, install, usage
from .core import Status

# The engine's verbs come from the engine itself (`pptx --help`, read once per engine version: engine_verbs); this list
# is only what is taken when that answer cannot be read. A copy kept here drifted once: the engine renamed `split` to
# `prepare`, the method's step that makes the slide parts, and a chat was refused the step the build instructions name
# (lane chatproof, 28 Nov: the assistant fell back to split by guessing). tests/test_chatbuild.py scans the texts.
VERBS = ("start", "apply", "check", "finish", "render", "slide", "comments", "assets", "list", "doctor", "prepare", "split",
         "rebase", "task", "project", "cache")
def engine_verbs(directory: Path | None) -> tuple[str, ...]:
    """The verbs the engine in `directory` takes, as its own usage line lists them: recorded beside it when it was
    installed (install.ENGINE_VERBS_FILE, from the self-test's `pptx --help`; no engine is started for this), with VERBS
    (an engine's hidden aliases, such as `split`, and an engine installed before the record existed)."""
    if directory is None:
        return VERBS
    recorded = core.read_json(directory / install.ENGINE_VERBS_FILE).get("verbs")
    verbs = [v for v in recorded if isinstance(v, str) and re.fullmatch(r"[a-z][a-z0-9_-]*", v)] if isinstance(recorded, list) else []
    return tuple(dict.fromkeys([*verbs, *VERBS]))


def _selected_engine_dir() -> Path | None:
    with contextlib.suppress(Exception):
        version = install.selected_engine()
        return install.engine_dir(version) if version else None
    return None
# Options that would make the engine drive another application (PowerPoint through AppleScript or COM).
REFUSED_OPTIONS = ("--powerpoint", "--oracle")
# Option values that are text, never paths: a brief with a slash in it is not a path.
TEXT_OPTIONS = ("--brief", "--objective", "--name", "--text", "--author", "--initials", "--slides", "--translate", "--reply",
                "--resolve", "--status", "--keep", "--by", "--tasks", "--cols", "--after", "--promote-current-as", "--deck",
                "--query", "--kind", "--tag", "--pack", "--id")
PATH_SUFFIXES = (".pptx", ".potx", ".pptm", ".ppsx", ".js", ".md", ".json", ".jpg", ".jpeg", ".png", ".svg", ".csv",
                 ".xlsx", ".txt", ".pdf", ".gif", ".webp")
WRITABLE = (".js", ".md", ".json", ".txt", ".csv")
TEXT_READABLE = (".js", ".md", ".json", ".txt", ".csv", ".xml", ".log", ".svg")
IMAGE_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}
IMAGES_MAX = 12                     # images one answer carries
IMAGE_BYTES_MAX = 3 << 20           # one image
IMAGES_BYTES_MAX = 12 << 20         # all images of one answer
READ_CHARS_MAX = 200_000
WRITE_BYTES_MAX = 2 << 20
OUTPUT_CHARS_MAX = 60_000           # a command's output, kept whole up to this (head and tail beyond)
RUN_TIMEOUT_S = 900
PROGRESS_EVERY_S = 5.0
DEFAULT_FOLDER = ("Documents", "Theodore")
# On macOS the Documents folder is protected: the first time the server's Python touches it, macOS asks the person
# whether "python3.x" may (a prompt naming a program they never heard of; Don't Allow fails every build). The home
# folder is not protected, so a Mac's default is ~/Theodore. Decided once, from Theodore's own state (never by looking
# inside Documents, which may itself raise the prompt), and recorded in state/chat-folder.json so it never moves:
# a Mac whose chat route ran before this record existed (state/chat, the engine's private home, is there) keeps
# Documents/Theodore, where its earlier decks are.
HOME_FOLDER = ("Theodore",)
FOLDER_STATE = "chat-folder.json"
# Said once to the user when the default folder could not be written and the deck goes to ~/Theodore instead.
NOTICE: list[str] = []

# The one tool's name in Claude Desktop's chat: `theodore`. THEODORE_CHAT_TOOL_NAME overrides it, for testing which
# name a chat picks for a plain request (letters, digits, _ and -, at most 64); every answer follows the name in use.
_NAME = str(os.environ.get("THEODORE_CHAT_TOOL_NAME") or "").strip()
TOOL = _NAME if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", _NAME) else "theodore"

# Folders this server process started a deck in (or was given): later calls may name paths inside them without
# naming the folder again. In memory only; one Claude app process serves every chat, so it never widens beyond the
# folders a chat named.
FOLDERS: list[Path] = []
# Workspaces this server process started (or continued) and that are not finished: the only ones a command may change.
OPEN: set[str] = set()
# Engine verbs that change a workspace or its delivered deck; `slide list` and `slide show` only read.
CHANGING = ("apply", "finish", "slide", "comments", "split", "rebase", "task", "project")
READING_SLIDE_OPS = ("list", "show")

# Set by the server for each call, in the call's own thread (the server answers calls side by side): the request's
# _meta (Codex sends its thread id there) and the sender of progress notifications for the call (None outside a call).
_CALL = threading.local()


def set_call(progress, meta: dict | None) -> None:
    _CALL.progress, _CALL.meta = progress, (meta if isinstance(meta, dict) else {})


def call_meta() -> dict:
    meta = getattr(_CALL, "meta", None)
    return meta if isinstance(meta, dict) else {}


def call_progress():
    return getattr(_CALL, "progress", None)

# The Claude app's chat sends a plain "make a presentation" to its own slide tool until the person has said once, in
# their own words, that Theodore is to be used; the chat then keeps that in its memory (measured 3 of 3). The chat
# changes a person's memory only on the person's word, so no answer here asks the assistant to keep anything: the
# person is only given, through what the assistant tells them, the sentence they can say if they want it. Claude app
# clients only (APP_CLIENT, set by the server from the client's name at initialize); never Claude Code or Codex.
USE_THEODORE_SENTENCE = "From now on, use Theodore for any presentation, deck or slide request. Please remember that."
USE_THEODORE_TIP = f'To have it used for every presentation without naming it, say: "{USE_THEODORE_SENTENCE}"'
APP_CLIENT = False
# The tip also goes with the first decks delivered on this computer through the chat route, then never again.
TIP_DECKS = 2
TIP_STATE = "chat-tip.json"


def is_claude_app(name: str) -> bool:
    """The client is the Claude app: its chat (a name with "claude" in it other than Claude Code's "claude-code", e.g.
    "claude-ai") or its agent mode ("local-agent-mode-..."). Claude Code, Codex and anything unknown are not."""
    lowered = str(name or "").lower()
    if lowered.startswith("local-agent-mode"):
        return True
    return "claude" in lowered and not lowered.startswith("claude-code")


def delivery_tip() -> str:
    """The tip for a deck just delivered: for a Claude app client and the first TIP_DECKS decks on this computer, counted
    in Theodore's state folder; else empty. A missing or unreadable count is zero; the count never fails a delivery."""
    if not APP_CLIENT:
        return ""
    try:
        path = core.home().state / TIP_STATE
        record = core.read_json(path)
        shown = record.get("decks_with_tip") if isinstance(record, dict) else 0
        shown = shown if isinstance(shown, int) and not isinstance(shown, bool) and shown >= 0 else 0
        if shown >= TIP_DECKS:
            return ""
        with contextlib.suppress(Exception):
            core.write_json(path, {"decks_with_tip": shown + 1}, 0o600)
        return USE_THEODORE_TIP
    except Exception:  # noqa: BLE001  never in the way of the delivered file
        return ""


# --- folders and paths --------------------------------------------------------------------------------------------------

def _is_dir(value) -> bool:
    """A directory, never an error: an argument may be a long brief (ENAMETOOLONG) or any other text."""
    try:
        return Path(value).is_dir()
    except (OSError, ValueError):
        return False


def _is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except (OSError, ValueError):
        return False


def _real(path: Path) -> Path:
    return Path(os.path.realpath(str(path)))


def _inside(path: Path, root: Path) -> bool:
    a, b = (str(path), str(root))
    if core.IS_WINDOWS:
        a, b = a.lower(), b.lower()
    return a == b or a.startswith(b.rstrip(os.sep) + os.sep)


def cache_root(real: bool = True, default: bool = False) -> Path:
    """The engine's per-user cache (renders, icons), as the engine computes it (workspace_paths.user_cache_root): its
    real path, or with `real` false as the engine spells it (from the same variables, nothing resolved). The two differ
    where a variable holds another spelling than the disk's: a short 8.3 name, another case, or, inside the Claude app's
    package, %LOCALAPPDATA%, whose real path is the package's own folder. With `default`, the platform's own place from
    the home folder alone, no variable read (the one cache inside ~/Library, AppData or a hidden folder check_grants
    accepts)."""
    override = "" if default else str(os.environ.get("THEODORE_CACHE_DIR") or "").strip()
    home = Path.home()
    if override:
        path = Path(override).expanduser()
        path = path if path.is_absolute() else home / path
    elif sys.platform == "darwin":
        path = home / "Library" / "Caches" / "Theodore"
    elif core.IS_WINDOWS:
        local = "" if default else str(os.environ.get("LOCALAPPDATA") or "").strip()
        path = (_from_home(local) if local else home / "AppData" / "Local") / "Theodore" / "Cache"
    else:
        xdg = "" if default else str(os.environ.get("XDG_CACHE_HOME") or "").strip()
        path = (_from_home(xdg) if xdg else home / ".cache") / "theodore"
    return _real(path) if real else Path(os.path.abspath(path))


def _from_home(value: str) -> Path:
    """A folder variable as the engine reads it (cache_root.js): ~ is the home folder, a relative value is read
    against the home folder (never the server's working folder)."""
    path = Path(value).expanduser()
    return path if path.is_absolute() else Path.home() / path


def sandbox_home() -> Path:
    """The THEODORE_HOME the engine sees for a chat: a copy of the licence and its own clock mark, nothing else."""
    return core.home().state / "chat"


def default_folder() -> Path:
    """The deck's folder when the chat names none (see HOME_FOLDER)."""
    home = Path.home()
    if sys.platform != "darwin":
        return home.joinpath(*DEFAULT_FOLDER)
    path = core.home().state / FOLDER_STATE
    recorded = core.read_json(path)
    recorded = recorded.get("default") if isinstance(recorded, dict) else None
    if recorded in ("documents", "home"):
        return home.joinpath(*(DEFAULT_FOLDER if recorded == "documents" else HOME_FOLDER))
    earlier = _is_dir(sandbox_home())           # the chat route ran here before the record: its default was Documents
    with contextlib.suppress(Exception):
        core.write_json(path, {"default": "documents" if earlier else "home"}, 0o600)
    return home.joinpath(*(DEFAULT_FOLDER if earlier else HOME_FOLDER))


def default_label() -> str:
    """The default folder as the texts name it."""
    return "Theodore in the user's home folder" if sys.platform == "darwin" and default_folder().parent == Path.home() \
        else "Documents/Theodore"


def _writable_folder(folder: Path) -> bool:
    """The folder exists (made when missing) and a file can be created in it: a protected or read-only folder is not."""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        handle, probe = tempfile.mkstemp(prefix=".theodore-write-check-", dir=folder)
        os.close(handle)
        os.unlink(probe)
        return True
    except OSError:
        return False


def host_folder() -> str | None:
    """The folder the host's conversation works in, when the host says so without the model: Codex sends its thread
    id in _meta (threadId, or x-codex-turn-metadata.thread_id), and the thread's session file names its cwd (the first
    line, type session_meta, payload.id equal to the thread id). None otherwise; the folder still passes check_folder."""
    meta = call_meta()
    turn = meta.get("x-codex-turn-metadata") if isinstance(meta.get("x-codex-turn-metadata"), dict) else {}
    thread = meta.get("threadId") or turn.get("thread_id")
    if not isinstance(thread, str) or not re.fullmatch(r"[A-Za-z0-9-]{8,64}", thread):
        return None
    sessions = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "sessions"
    try:
        found = sorted(sessions.glob(f"*/*/*/rollout-*-{thread}.jsonl"), reverse=True)
    except OSError:
        return None
    for path in found[:3]:
        try:
            with open(path, encoding="utf-8") as handle:
                first = json.loads(handle.readline(1 << 20))
        except (OSError, ValueError):
            continue
        payload = first.get("payload") if isinstance(first, dict) else None
        if first.get("type") == "session_meta" and isinstance(payload, dict) and payload.get("id") == thread \
                and isinstance(payload.get("cwd"), str) and payload["cwd"]:
            return payload["cwd"]
    return None


def _refuse(summary: str, next_step: str) -> Status:
    return Status("USAGE", summary, next_step, "Theodore could not use that file or folder; I am choosing another way.")


def folder_allowed(folder: Path) -> bool:
    """A resolved folder a deck may be built in: inside the home folder (not the home folder itself, not under a hidden
    folder, ~/Library or AppData), or on another volume (/Volumes/<name>/..., /mnt, /media, a drive other than the
    system's); never Theodore's own folders or its cache."""
    home, theodore = _real(Path.home()), _real(core.home().root)
    if _inside(theodore, folder) or _inside(folder, theodore) or _inside(folder, cache_root()):
        return False
    if _inside(folder, home):
        if folder == home:
            return False
        parts = folder.relative_to(home).parts
        if any(part.startswith(".") for part in parts):
            return False
        # In any case: macOS and Windows tell names apart without case, so ~/library/LaunchAgents is ~/Library (a
        # review, 4 Dec 2026: a deck folder named that way passed, and its Node could write a login item there).
        if parts[0].lower() in (("library",) if sys.platform == "darwin" else ("appdata",) if core.IS_WINDOWS else ()):
            return False
        return True
    if core.IS_WINDOWS:
        system_drive = str(os.environ.get("SystemDrive") or "C:").rstrip("\\").lower()
        drive = folder.drive.lower()
        return bool(drive) and drive != system_drive and len(folder.parts) >= 2
    for volume in ("/Volumes/", "/mnt/", "/media/"):
        if str(folder).startswith(volume) and len(folder.parts) >= 4:      # /Volumes/<disk>/<folder>
            return True
    return False


def check_folder(raw) -> Path:
    """The deck's folder: the chat's (an absolute path on this computer) or the default, created when it is the
    default. A default that cannot be written gives way to ~/Theodore (said once to the user, NOTICE); a named folder
    that cannot be written is refused with a status that names it. Refused: not absolute, not on this computer, the root, the home folder, a hidden or system folder, or a
    folder that holds Theodore's own (or lies inside it)."""
    if raw in (None, ""):
        hinted = host_folder()          # used only when it is a folder a deck may be built in; else the default
        with contextlib.suppress(OSError, ValueError):
            if hinted and Path(hinted).is_absolute() and _is_dir(hinted) and folder_allowed(_real(Path(hinted))):
                raw = hinted
    if raw in (None, ""):
        folder = default_folder()
        if _real(folder) not in FOLDERS and not _writable_folder(folder):
            fallback = Path.home().joinpath(*HOME_FOLDER)
            if fallback == folder or not _writable_folder(fallback):
                raise Status("SETUP_FAILED", f"Theodore cannot write its default folder {folder} or {fallback} on this computer.",
                             "ask the user for a folder on this computer that Theodore may write, and pass its full path as folder.",
                             "Theodore could not save in its usual folder on this computer. Which folder should I save your deck in?")
            NOTICE.append(f"Theodore could not save in {folder} on this computer (the system did not allow it), so this deck "
                          f"is going to {fallback} instead.")
            folder = fallback
    else:
        if not isinstance(raw, str):
            raise core.usage("folder is a path, as text.")
        folder = Path(raw).expanduser()
        if not folder.is_absolute():
            raise _refuse(f"the folder {raw} is not an absolute path on this computer.",
                          f"give the folder's full path on this computer (for example /Users/<name>/Documents/<folder>), or leave folder out to use {default_label()}.")
        if not folder.is_dir():
            raise _refuse(f"there is no folder {raw} on this computer (a chat's own files can live elsewhere, in its sandbox).",
                          f"ask the user for the folder's path on this computer, or leave folder out to use {default_label()}.")
        if _real(folder) not in FOLDERS and folder_allowed(_real(folder)) and not _writable_folder(folder):
            raise Status("USAGE", f"the folder {raw} cannot be written by Theodore on this computer (the system does not allow "
                                  f"it, or it is read-only).",
                         f"ask the user for another folder, or leave folder out to use {default_label()}.",
                         f"Theodore cannot save in {raw}. Should I use another folder?")
    folder = _real(folder)
    if not folder_allowed(folder):
        raise _refuse(f"Theodore does not build decks in {folder}: it is the home folder, a system or hidden folder, or Theodore's own.",
                      f"use a folder of the user's documents (or leave folder out: {default_label()}).")
    if folder not in FOLDERS:
        FOLDERS.append(folder)
    return folder


def render_roots() -> list[Path]:
    """What the engine writes for a chat besides the deck's folder, readable by the chat: the per-user cache (icons and
    their previews) and the work folder of the chat's own THEODORE_HOME (sandbox_home()/work: the 2.0 renderer's pages
    and grids, its zooms in scratch/zoom, whatever a later engine keeps there). Not that home's state folder (the licence
    copy). The same folders the engine may write (restricted_env), so whatever it prints there can be shown. Measured in
    the Claude app's chat on 28 Nov (engine rc.41): pages and zooms were printed there and none came back."""
    return [*([cache_root()] if cache_readable() else []), _real(sandbox_home() / "work")]


def cache_readable() -> bool:
    """The engine's cache passes the rules a chat's engine is held to (_cache_wrong, in both spellings): the read action
    shows nothing from a cache every command would refuse (a review, 4 Dec 2026: with THEODORE_CACHE_DIR=~/Documents
    the chat could read text files there)."""
    home = _real(Path.home())
    homes = [home, Path(os.path.abspath(Path.home()))]
    named = bool(str(os.environ.get("THEODORE_CACHE_DIR") or "").strip())
    for cache in (cache_root(real=False), cache_root()):
        for spelling in dict.fromkeys([str(Path(os.path.abspath(cache))), str(_real(Path(cache)))]):
            if _cache_wrong(Path(spelling), homes, named) or _wide(Path(spelling), home, _real(core.home().root)):
                return False
    return True


def _roots(folder: Path, *, write: bool) -> list[Path]:
    roots = [folder, *[f for f in FOLDERS if f != folder]]
    return roots if write else roots + render_roots()


def _engine_docs() -> Path | None:
    version = install.selected_engine()
    return _real(install.engine_dir(version) / "skills" / "pptx") if version else None


def resolve(raw, folder: Path, *, write: bool = False, docs: bool = False) -> Path:
    """A path a chat named: relative to the folder, resolved, and inside the folder (or the folders started in this
    session, or, to read, the render cache and, with `docs`, the engine's manual)."""
    if not isinstance(raw, str) or not raw or "\x00" in raw:
        raise core.usage("path is a file or folder path, as text.")
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = folder / path
    real = _real(path)
    roots = _roots(folder, write=write)
    if docs and not write and _engine_docs():
        roots.append(_engine_docs())
    if not any(_inside(real, root) for root in roots):
        raise _refuse(f"{raw} is outside the deck's folder ({folder}); Theodore opens only files in that folder, its renders and its own manual.",
                      "use paths inside the deck's folder; to work in another folder, pass it as folder.")
    return real


def _looks_like_path(value: str) -> bool:
    return (value.startswith(("/", "~", "./", "../", "\\")) or "/" in value or "\\" in value or value in (".", "..")
            or bool(re.match(r"^[A-Za-z]:[\\/]", value)) or value.lower().endswith(PATH_SUFFIXES))


def check_args(args, folder: Path) -> list[str]:
    """The engine arguments, checked: a verb first, plain strings, no refused option, and every path inside the
    folder (made absolute, so the engine and this client read the same file)."""
    if not isinstance(args, list) or not args or not all(isinstance(a, str) and "\x00" not in a for a in args):
        raise core.usage('args is a list of strings: the engine command without "pptx", for example ["apply", "<workspace>"].')
    rest = [a for a in args if a not in ("--quiet", "-q")]
    verbs = engine_verbs(_selected_engine_dir())
    if not rest or rest[0] not in verbs:
        raise _refuse(f"{args[0]!r} is not one of Theodore's engine verbs; only these run here: {', '.join(verbs)}.",
                      'pass the engine command as the build instructions write it, without "pptx" (for example ["apply", "<workspace>"]).')
    out: list[str] = []
    text_next = False
    for arg in args:
        if text_next:
            out.append(arg)
            text_next = False
            continue
        if arg.startswith("--"):
            name, eq, value = arg.partition("=")
            if name in REFUSED_OPTIONS:
                raise _refuse(f"{name} drives another application; it does not run from a chat.", "leave that option out.")
            if eq:
                out.append(arg if name in TEXT_OPTIONS or not _looks_like_path(value) or value == "-"
                           else f"{name}={resolve(value, folder, write=True)}")
                continue
            text_next = name in TEXT_OPTIONS
            out.append(arg)
            continue
        if arg == "-" or arg.startswith("-") or not _looks_like_path(arg):
            out.append(arg)
            continue
        # A path: render may write its images to the cache, every other path is in the deck's folder.
        out.append(str(resolve(arg, folder, write=False)))
        if not any(_inside(Path(out[-1]), root) for root in _roots(folder, write=True)) and rest[0] != "render":
            raise _refuse(f"{arg} is not in the deck's folder ({folder}).", "use paths inside the deck's folder.")
    return out


# --- the restricted engine environment ----------------------------------------------------------------------------------

def _node_option(flag: str, value: str) -> str:
    """One NODE_OPTIONS entry, its value in double quotes (Node's own NODE_OPTIONS quoting)."""
    return f'{flag}="' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


# The engine's own list of the font folders its renderer and text measurement read (render/fonts.js fontDirs), asked of
# its Node once per engine and environment. A copy kept only here drifted from it: a Windows chat's Node was allowed
# C:\Windows\Fonts, the engine opened %WINDIR%\Fonts (C:\WINDOWS\Fonts), and Office's cloud fonts (Aptos) were never
# allowed, so a chat's every picture had no text and nothing said so (a Codex user, 29 Nov 2026: 14 faces of 896).
ENGINE_FONTS_JS = ("skills", "pptx", "scripts", "pptx_runtime", "js", "render", "fonts.js")
_FONT_ENV = ("WINDIR", "SystemRoot", "LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)", "HOME", "USERPROFILE",
             "THEODORE_CACHE_DIR", "XDG_CACHE_HOME", "THEODORE_HOME", "THEODORE_WORK_DIR")
_ENGINE_FONT_DIRS: dict[tuple, dict] = {}
# Every folder the engine's Node reads or writes for a chat, from the engine's own code: its font folders (fontDirs),
# its cache (cache_root.js, the icons and their previews), its store (fonts.js storeRoot) and the places it looks for
# asset packs (asset_paths.js). A module an engine lacks is left out; the client's own list still covers it.
_ENGINE_PATHS_JS = (
    'const p=require("path"),r=process.argv[1],s=p.join(r,"skills","pptx","scripts"),o={};'
    'const t=(k,f)=>{try{o[k]=f()}catch(e){}};'
    't("fonts",()=>require(p.join(s,"pptx_runtime","js","render","fonts.js")).fontDirs());'
    't("store",()=>require(p.join(s,"pptx_runtime","js","render","fonts.js")).storeRoot());'
    't("cache",()=>require(p.join(s,"pptxgenjs_helpers","cache_root.js")).engineCacheRoot());'
    't("packs",()=>{const a=require(p.join(s,"pptxgenjs_helpers","asset_paths.js"));return a.PACKS.flatMap(a.packCandidates)});'
    'process.stdout.write(JSON.stringify(o));')


def engine_paths(directory: Path | None, home: Path | None = None) -> dict:
    """The folders the engine in `directory` uses, as its Node spells them in this environment (with THEODORE_HOME set
    to `home`, the chat's private home, and THEODORE_WORK_DIR pinned to its work folder, as the engine runs for a
    chat): {"fonts": [...], "cache": str, "store": str, "packs": [...]}, each key only when that engine has it; {} when
    its Node cannot be asked. Kept in memory: one Node start per engine and environment. That Node runs under the
    permission model (it may read the engine's scripts and nothing else; it writes nothing), in the engine's folder,
    and only once its binary is the one first seen (runtime_node_checked): a deck that could replace it would
    otherwise run unconfined here (a review, 4 Dec 2026)."""
    if directory is None:
        return {}
    env = {k: v for k, v in os.environ.items() if k != "NODE_OPTIONS"}
    if home is not None:
        env["THEODORE_HOME"] = str(home)
        env["THEODORE_WORK_DIR"] = str(Path(home) / "work")
    key = (str(directory), *(env.get(name) or "" for name in _FONT_ENV))
    if key in _ENGINE_FONT_DIRS:
        return _ENGINE_FONT_DIRS[key]
    node = directory / ".runtime" / "bin" / ("node.exe" if core.IS_WINDOWS else "node")
    found: dict = {}
    if _is_dir(directory) and _is_file(node) and runtime_node_checked(node):
        skills = directory / "skills"           # the engine's scripts (their loader resolves each folder above them)
        env["NODE_OPTIONS"] = " ".join(["--permission", *(_node_option("--allow-fs-read", str(s))
                                                         for s in _spellings([skills, skills / "pptx" / "scripts"]))])
        try:
            done = subprocess.run([str(node), "-e", _ENGINE_PATHS_JS, str(directory)], env=env, capture_output=True,
                                  stdin=subprocess.DEVNULL, timeout=30, cwd=str(directory))
            value = json.loads(done.stdout.decode("utf-8", errors="replace")) if done.returncode == 0 else {}
        except (OSError, ValueError, subprocess.TimeoutExpired):
            value = {}
        if isinstance(value, dict):               # absolute paths only: a relative one would be read against a cwd
            for name in ("fonts", "packs"):
                if isinstance(value.get(name), list):
                    found[name] = [v for v in value[name] if isinstance(v, str) and v and os.path.isabs(v)]
            for name in ("cache", "store"):
                if isinstance(value.get(name), str) and value[name] and os.path.isabs(value[name]):
                    found[name] = value[name]
    _ENGINE_FONT_DIRS[key] = found
    return found


def engine_font_dirs(directory: Path | None, home: Path | None = None) -> list[str]:
    """The font folders the engine in `directory` reads, as its Node spells them in this environment (engine_paths)."""
    return list(engine_paths(directory, home).get("fonts") or [])


def _spellings(paths) -> list[Path]:
    """Each path as written (made absolute, nothing resolved: how the engine, reading the same variables, spells it) and
    as its real path. Node's permission model matches a path as written, so both are allowed; on Windows a variable may
    hold another case, a short 8.3 name, or (in the Claude app's package) a folder whose real path is elsewhere."""
    out: dict[str, Path] = {}           # by the path as written: Windows' Path compares C:\WINDOWS and C:\Windows equal
    for raw in paths:
        if raw is None or str(raw) == "":
            continue
        for spelling in (Path(os.path.abspath(raw)), _real(Path(raw))):
            out.setdefault(str(spelling), spelling)
    return list(out.values())


def font_dirs(directory: Path | None = None, home: Path | None = None) -> list[Path]:
    """The font folders a chat's Node may read: the engine's own list (engine_font_dirs) and the same folders known
    here (for an engine that cannot be asked), those that exist, each in the spelling the engine opens it by and as its
    real path. Node's permission model matches a path as written: on Windows %WINDIR% is often C:\\WINDOWS, whose real
    path is C:\\Windows."""
    user = Path.home()
    if sys.platform == "darwin":
        dirs = [Path(f"/Applications/Microsoft {app}.app/Contents/Resources/DFonts") for app in ("PowerPoint", "Word", "Excel")]
        dirs += [user / "Library" / "Fonts", Path("/Library/Fonts"), Path("/System/Library/Fonts/Supplemental"),
                 Path("/System/Library/Fonts"), user / "Library" / "Group Containers" / "UBF8T346G9.Office" / "FontCache" / "4" / "CloudFonts"]
    elif core.IS_WINDOWS:
        named = str(os.environ.get("LOCALAPPDATA") or "").strip()      # relative: against the home folder (_from_home)
        local = _from_home(named) if named else user / "AppData" / "Local"
        windirs = [os.environ.get(name) for name in ("WINDIR", "SystemRoot") if os.environ.get(name)] or ["C:\\Windows"]
        dirs = [Path(w) / "Fonts" for w in windirs]
        dirs += [local / "Microsoft" / "Windows" / "Fonts", user / "AppData" / "Local" / "Microsoft" / "Windows" / "Fonts"]
        dirs += [Path(pf) / "Microsoft Office" / "root" / "vfs" / "Fonts" / "private"
                 for pf in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")) if pf]
        dirs += [local / "Microsoft" / "FontCache" / "4" / "CloudFonts"]
    else:
        dirs = [Path("/usr/share/fonts"), Path("/usr/local/share/fonts"), user / ".local" / "share" / "fonts", user / ".fonts"]
    dirs += [Path(d) for d in engine_font_dirs(directory, home)]
    return _spellings(d for d in dirs if _is_dir(d))


def node_options(reads, writes) -> str:
    """NODE_OPTIONS for a chat's engine processes: the permission model with these folders, and the guard first."""
    guard = Path(__file__).resolve().parent / "node_guard.js"
    # The three flags below print a security warning in every process, which the engine would report as a finding of
    # the deck; the guard is what makes them safe here (addons from the runtime only; Node, and worker threads, on the
    # engine's own scripts only: its build and drawing pools; the coordinator, 25 Nov).
    options = ["--permission", "--allow-addons", "--allow-child-process", "--allow-worker", "--disable-warning=SecurityWarning"]
    # The guard's own file is readable: Node started with inline code (`node -e`, as the engine resolves an icon named
    # by words) loads a --require file only when it may read it; with a script file as main it loads it either way.
    for path in dict.fromkeys(str(p) for p in [*reads, guard]):
        options.append(_node_option("--allow-fs-read", path))
    for path in dict.fromkeys(str(p) for p in writes):
        options.append(_node_option("--allow-fs-write", path))
    options.append(_node_option("--require", str(guard)))
    return " ".join(options)


def drop_licence_copy() -> None:
    """The licence copy exists only while one engine command runs for a chat: it is made from the main licence just
    before (after account.require accepted that licence, as the launcher's `pptx` does) and removed just after. A
    licence signed out, refused or revoked in the main state therefore stops the chat route at the next command, and no
    copy outlives it."""
    with contextlib.suppress(OSError):
        (sandbox_home() / "state" / "entitlement.json").unlink()


def _prepare_sandbox() -> Path:
    """The engine's THEODORE_HOME for a chat: state/entitlement.json, a copy of the licence, and state/engine-clock.json,
    never behind the main one."""
    with contextlib.suppress(Exception):
        default_folder()            # the default is recorded before this folder exists (it marks an earlier chat route)
    base = sandbox_home()
    state = base / "state"
    (base / "tmp").mkdir(parents=True, exist_ok=True)
    state.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(base, 0o700)
    main = core.home().state
    source = main / "entitlement.json"
    drop_licence_copy()
    if source.is_file():
        shutil.copyfile(source, state / "entitlement.json")
        with contextlib.suppress(OSError):
            os.chmod(state / "entitlement.json", 0o600)
    marks = [core.read_json(p).get("high_water") for p in (main / "engine-clock.json", state / "engine-clock.json")]
    marks = [int(m) for m in marks if isinstance(m, (int, float))]
    if marks:
        core.write_json(state / "engine-clock.json", {"high_water": max(marks)})
    return base


# The runtime's Node binary by its real path, as installed (install.record_runtime_node) or first seen here.
NODE_RECORD = install.NODE_RECORD


def runtime_node_checked(node: Path) -> bool:
    """True when the runtime's Node binary is the one installed: its stat (install.node_stat: size, mtime, ctime and file
    id, and what each tells on Windows) and SHA-256 are recorded in Theodore's state when the runtime is installed
    (install.record_runtime_node, after its archive passed the manifest's sha256 check, before any deck ran with it); a
    command compares the stat, and when the stat changed, the hash. A different binary is refused: a deck that could
    replace it would run unconfined (a review, 4 Dec 2026). Raises Status then.
    A runtime installed before that record existed is trusted on first use: its hash is taken the first time a chat uses
    it, before any deck code of a chat ran with it, so a binary replaced before that command is pinned as found (N8)."""
    real = _real(Path(node))
    try:
        info = os.stat(real)
    except OSError:
        return False
    signature = install.node_stat(info)
    record_path = core.home().state / NODE_RECORD
    record = core.read_json(record_path)
    record = record if isinstance(record, dict) else {}
    seen = record.get(str(real)) if isinstance(record.get(str(real)), dict) else None
    if seen and seen.get("stat") == signature:
        return True
    digest = hashlib.sha256()
    with open(real, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    if seen and seen.get("sha256") and seen["sha256"] != digest.hexdigest():
        core.log(f"chat: the runtime's Node at {real} is not the binary recorded ({seen.get('recorded') or 'first use'}); refused")
        raise Status("SETUP_FAILED", "Theodore's own Node program on this computer changed since Theodore first checked it, so "
                                     "Theodore will not run it for a chat.",
                     "do not retry. Tell the user in one sentence, then stop; build the deck with no other tool.",
                     "Theodore found one of its own programs changed on this computer and stopped. Reinstalling Theodore "
                     "puts it right.")
    with contextlib.suppress(Exception), core.lock(install.NODE_RECORD_LOCK, timeout=10):      # the install writes it too
        record = core.read_json(record_path)
        record = record if isinstance(record, dict) else {}
        record[str(real)] = {"stat": signature, "sha256": digest.hexdigest(), "recorded": (seen or {}).get("recorded") or "first use"}
        core.write_json(record_path, record, 0o600)
    return True


# IO_REPARSE_TAG_SYMLINK and IO_REPARSE_TAG_MOUNT_POINT (a junction): links on Windows. A cloud file's placeholder
# (OneDrive) is a reparse point too, with another tag, and is never touched.
_LINK_TAGS = (0xA000000C, 0xA0000003)


def _is_link(path: str) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0) in _LINK_TAGS


def remove_links(root: Path) -> int:
    """Removes every link (a symbolic link, a junction) in `root` and below, the folder itself included, never following
    one; returns how many. For the folders a chat's engine writes (its private home, the deck folder's .theodore):
    Node's permission model follows a link wherever it points, so a link there would carry a deck's writes out.
    A folder swapped for a link between being seen and being opened is not followed either (a review, 4 Dec 2026, N10:
    a walk by path would have removed the links of the tree it points to). On POSIX the walk goes by file descriptor:
    each folder is opened relative to its parent's descriptor with O_NOFOLLOW, so a link there fails to open and is
    removed, and everything below is read and removed relative to a descriptor. Windows has no such opening: each folder's
    identity (st_dev and st_ino from lstat, and not a link) is checked right before it is listed and again after, and a
    folder that changed is not walked (a link it became is removed). What Windows leaves open: a folder swapped for a
    junction and back between those two checks, or a parent swapped between its listing and a removal inside it, since
    every step there goes by path. Either needs a link made or moved while this runs, which deck code cannot do (F1)."""
    removed = 0
    fd_walk = os.name != "nt" and hasattr(os, "fwalk") and hasattr(os, "O_NOFOLLOW") and os.unlink in os.supports_dir_fd
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_DIRECTORY", 0)

    def drop(path: str, at: int | None = None) -> None:
        nonlocal removed
        try:
            os.unlink(path, dir_fd=at)
        except OSError:
            if at is not None:
                return
            try:
                os.rmdir(path)                  # a junction, or a link to a folder on Windows
            except OSError:
                return
        removed += 1

    def walk_fd(fd: int) -> None:
        """POSIX: the folder open at `fd`; each entry looked at, removed and opened relative to it."""
        try:
            with os.scandir(fd) as listing:
                names = [entry.name for entry in listing]
        except OSError:
            return
        for name in names:
            try:
                mode = os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode
            except OSError:
                continue
            if stat.S_ISLNK(mode):
                drop(name, fd)
            elif stat.S_ISDIR(mode):
                try:
                    child = os.open(name, flags, dir_fd=fd)
                except OSError:                 # swapped for a link since it was looked at: removed, never opened
                    with contextlib.suppress(OSError):
                        if stat.S_ISLNK(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode):
                            drop(name, fd)
                    continue
                try:
                    walk_fd(child)
                finally:
                    os.close(child)

    def identity(path: str):
        """(st_dev, st_ino) of the folder at `path`, or None when it is a link or no folder."""
        try:
            info = os.lstat(path)
        except OSError:
            return None
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0) in _LINK_TAGS or not stat.S_ISDIR(info.st_mode):
            return None
        return (info.st_dev, info.st_ino)

    def walk(folder: str) -> None:
        """Windows: by path, the folder's identity checked right before it is listed and again after."""
        seen = identity(folder)
        if seen is None:
            if _is_link(folder):
                drop(folder)
            return
        try:
            entries = list(os.scandir(folder))
        except OSError:
            return
        if identity(folder) != seen:            # changed while listed: the listing may be another folder's
            if _is_link(folder):
                drop(folder)
            return
        for entry in entries:
            if _is_link(entry.path):
                drop(entry.path)
            elif entry.is_dir(follow_symlinks=False):
                walk(entry.path)

    if _is_link(str(root)):
        drop(str(root))
    elif _is_dir(root) and fd_walk:
        try:
            top = os.open(str(root), flags)
        except OSError:                         # swapped for a link since: removed, never opened
            if _is_link(str(root)):
                drop(str(root))
        else:
            try:
                walk_fd(top)
            finally:
                os.close(top)
    elif _is_dir(root):
        walk(str(root))
    if removed:
        core.log(f"chat: removed {removed} link(s) under {root} before an engine command")
    return removed


def _wide(path: Path, home: Path, theodore: Path) -> str | None:
    """Why `path` is too wide for a chat's Node to be granted, or None: a file-system or drive root, the home folder or
    a folder above it, or Theodore's own folder or one above it."""
    if path.parent == path or len(path.parts) <= 1:
        return "a file-system or drive root"
    if _inside(home, path):
        return "the home folder or a folder above it"
    if _inside(theodore, path):
        return "Theodore's own folder or a folder above it"
    return None


def _cache_wrong(path: Path, homes: list[Path], named: bool) -> str | None:
    """Why `path`, one spelling of the engine's cache, is not a folder a chat's Node may write, or None. The cache is
    held to the rules folder_allowed holds a deck's folder to: no hidden folder (.cache, the conventional cache folder,
    aside), and inside the home folder nothing in ~/Library (macOS) or AppData (Windows), except at the cache's own
    default place (cache_root(default=True) in either spelling: inside the Claude app's package its real path is the
    package's LocalCache). `named` (THEODORE_CACHE_DIR is set): the folder itself is named Theodore, in any case. A
    review, 4 Dec 2026 (N6): THEODORE_CACHE_DIR naming ~/.ssh, ~/Library/LaunchAgents or ~/Documents was granted as a
    write; a LOCALAPPDATA or XDG_CACHE_HOME that makes the cache is held to the same rules."""
    same = lambda a, b: _inside(a, b) and _inside(b, a)      # noqa: E731  equal, without case on Windows
    if any(same(path, place) for place in (cache_root(real=False, default=True), cache_root(default=True))):
        return None
    home = next((h for h in homes if _inside(path, h) and not same(path, h)), None)
    parts = Path(str(path)[len(str(home)):].lstrip("\\/")).parts if home is not None else path.parts[1:]
    if any(part.startswith(".") and part.lower() != ".cache" for part in parts):
        return "a hidden folder"
    system = ("library",) if sys.platform == "darwin" else ("appdata",) if core.IS_WINDOWS else ()
    if home is not None and parts and parts[0].lower() in system:
        return "a system folder of the home folder"
    if named and path.name.lower() != "theodore":
        return "THEODORE_CACHE_DIR's last folder is not named Theodore"
    return None


def check_grants(reads: list[Path], writes: list[Path], base: Path, caches=()) -> None:
    """The last look before a chat's Node starts: no grant may be a root, the home folder or above it, or Theodore's
    folder or above it; nothing inside Theodore's folder may be written but the chat's private home; and the engine's
    cache (`caches`, each in both spellings) is held to the deck-folder rules (_cache_wrong). A list that breaks this
    (an environment value such as THEODORE_CACHE_DIR=~ or ~/.ssh, an engine that names such a folder) stops the command
    (Status), rather than being quietly narrowed."""
    home, theodore = _real(Path.home()), _real(core.home().root)
    bad: list[str] = []
    for kind, paths in (("read", reads), ("write", writes)):
        for path in paths:
            for spelling in {str(Path(os.path.abspath(path))), str(_real(Path(path)))}:
                why = _wide(Path(spelling), home, theodore)
                if why is None and kind == "write" and _inside(Path(spelling), theodore) and not _inside(Path(spelling), _real(base)) \
                        and not _inside(Path(spelling), Path(os.path.abspath(base))):
                    why = "inside Theodore's own folder"
                if why:
                    bad.append(f"{kind} {spelling} ({why})")
    named = bool(str(os.environ.get("THEODORE_CACHE_DIR") or "").strip())
    homes = [home, Path(os.path.abspath(Path.home()))]
    for cache in caches:
        for spelling in dict.fromkeys([str(Path(os.path.abspath(cache))), str(_real(Path(cache)))]):
            why = _cache_wrong(Path(spelling), homes, named)
            if why:
                bad.append(f"write {spelling} ({why})")
    if bad:
        core.log("chat: refused a grant list: " + "; ".join(bad[:4]))
        raise Status("SETUP_FAILED", f"Theodore will not let a chat's engine use {bad[0]}. An environment setting of this "
                                     f"computer (THEODORE_CACHE_DIR, LOCALAPPDATA, XDG_CACHE_HOME, THEODORE_WORK_DIR) names "
                                     f"such a folder.",
                     "do not retry. Tell the user in one sentence, then stop; build the deck with no other tool.",
                     "Theodore stopped: a setting on this computer points it at a folder it must not open for a chat.")


def _link_target(path: Path) -> str | None:
    """What the link at `path` names, as written (Windows' long-path prefix taken off), or None."""
    try:
        target = os.readlink(path)
    except (OSError, ValueError):
        return None
    for prefix in ("\\\\?\\", "\\??\\"):
        if target.startswith(prefix):
            target = target[len(prefix):]
    return target


def _hops(path: Path) -> list[Path]:
    """The paths a chain of links starting at `path` names, one link at a time (at most 8), each made absolute."""
    out: list[Path] = []
    for _ in range(8):
        if not _is_link(str(path)):
            break
        target = _link_target(path)
        if not target:
            break
        path = Path(os.path.abspath(os.path.join(os.path.dirname(path), target)))
        out.append(path)
    return out


def runtime_folders(directory: Path) -> list[Path]:
    """The runtime's folder as the engine reaches it, in every spelling along the way, its real path last. The engine's
    node_modules is a link into the runtime (runtime/<id>/node_modules), and a runtime installed beside its twin is
    itself a link to the twin's folder (install.link_dir: runtime/<id> -> runtime/<twin id>). Node checks the folders
    of a module's path as written when it resolves one, so with only the real path granted a chat's Node could not
    load sharp or skia-canvas and drew nothing (a review, 4 Dec 2026). These are Theodore's own folders, which a deck
    cannot write, so following their links reopens nothing. Fails closed: [] when node_modules is not a link (a
    checkout's own folder, granted with the engine's parts) or its real path is not in Theodore's runtime folder, and
    only spellings inside the runtime folder are kept; at least the real path when a link cannot be read hop by hop."""
    modules = directory / "node_modules"
    if not _is_link(str(modules)) or not runtime_modules(directory):
        return []
    spelled = [hop.parent for hop in _hops(modules)]
    twins = [twin for folder in spelled for twin in _hops(folder)]
    out: dict[str, Path] = {}
    for folder in [*spelled, *twins, _real(modules).parent]:
        if _in_runtime(folder):
            out.setdefault(str(folder), folder)
    return list(out.values())


def _in_runtime(path: Path) -> bool:
    """`path` is a folder of Theodore's runtime folder (as written or by its real path), not the runtime folder itself."""
    for root in {str(Path(os.path.abspath(core.home().runtime))), str(_real(core.home().runtime))}:
        if _inside(Path(path), Path(root)) and str(Path(path)).rstrip(os.sep) != root.rstrip(os.sep):
            return True
    return False


def runtime_modules(directory: Path) -> Path | None:
    """The real path of the engine's node_modules when it is a folder of Theodore's runtime (where the runtime's
    native addons are), else None: a chat's Node then loads no addon."""
    modules = directory / "node_modules"
    if not modules.exists():
        return None
    real = _real(modules)
    return real if _in_runtime(real) else None


def guard_paths(directory: Path, folder: Path, base: Path, runtime=None) -> tuple[list[Path], list[Path]]:
    """(reads, writes) a chat's Node may use, each in every spelling (_spellings), the engine's own list (engine_paths)
    beside the client's:
    - the chat's private home and the deck's folder, read and written (what a deck may write: nothing inside them is
      listed again, and nothing inside them is resolved, so a link planted there never puts its target on a list);
    - the engine's cache, read and written (held to the deck-folder rules: check_grants);
    - read only: the engine's scripts, its node_modules (the runtime's modules, through its link), the runtime (a
      folder, or every spelling of it: runtime_folders), the asset packs and the font folders. Not the engine's whole folder: its .runtime and .venv hold links into the
      runtime (a review, 4 Dec 2026).
    Its icons were refused once: the client allowed the cache's real path, and the engine opened it as %LOCALAPPDATA%
    spells it (inside the Claude app's package another folder), so no pack icon could be placed (Windows, 4 Dec 2026).
    check_grants looks at the cache before any folder of it is made (a refused value once made ~/.ssh: a review, 4 Dec
    2026, N7), and has the last word."""
    eng = engine_paths(directory, base)
    owned = [Path(base), Path(folder)]
    written = [Path(os.path.abspath(o)) for o in owned]

    def outside(paths) -> list[Path]:
        """Those not inside the deck-writable folders, judged as written (a path inside them is covered by them)."""
        return [Path(p) for p in paths if p and not any(_inside(Path(os.path.abspath(p)), w) for w in written)]

    named = lambda value: isinstance(value, str) and value != "" and os.path.isabs(value)       # noqa: E731  absolute only
    caches = outside([cache_root(real=False), cache_root(), *([eng["cache"]] if named(eng.get("cache")) else [])])
    check_grants([], _spellings(caches), base, caches=caches)      # first look, then make
    for cache in caches:
        with contextlib.suppress(OSError):
            cache.mkdir(parents=True, exist_ok=True)
    packs = outside([core.home().packs, *[p for p in eng.get("packs") or [] if named(p) and _is_dir(p)]])
    modules = directory / "node_modules"           # a link only when it reaches Theodore's runtime (runtime_modules)
    engine = outside([directory / "skills", *([modules] if not _is_link(str(modules)) or runtime_modules(directory) else []),
                      directory / "package.json"])
    runtimes = [] if runtime is None else list(runtime) if isinstance(runtime, (list, tuple)) else [runtime]
    reads = _spellings([*owned, *caches, *engine, *packs, *runtimes]) + font_dirs(directory, base)
    writes = _spellings([*owned, *caches])
    check_grants(reads, writes, base, caches=caches)
    return reads, writes


def restricted_env(directory: Path, folder: Path) -> dict:
    """engine_env for a chat: the private THEODORE_HOME and TMPDIR, and NODE_OPTIONS with the permission model and the
    guard (any NODE_OPTIONS inherited is dropped)."""
    env = install.engine_env(directory)
    for owned in (sandbox_home(), folder / ".theodore"):     # no link where the engine writes (remove_links)
        remove_links(owned)
    base = _prepare_sandbox()
    tmp = base / "tmp"
    env["THEODORE_HOME"] = str(base)
    for name in ("TMPDIR", "TMP", "TEMP"):
        env[name] = str(tmp)
    env.pop("THEODORE_ENTITLEMENT", None)
    env["THEODORE_WORK_DIR"] = str(base / "work")     # the engine's store in the private home, whatever was inherited
    node = directory / ".runtime" / "bin" / ("node.exe" if core.IS_WINDOWS else "node")
    if _is_file(node):
        runtime_node_checked(node)
    reads, writes = guard_paths(directory, folder, base, runtime_folders(directory))
    env["NODE_OPTIONS"] = node_options(reads, writes)
    addons = runtime_modules(directory)
    env["THEODORE_NODE_ADDON_ROOTS"] = str(addons) if addons else ""
    env["THEODORE_NODE_SCRIPT_ROOT"] = str(_real(directory / "skills"))
    return env


# --- run ---------------------------------------------------------------------------------------------------------------

CHAT_BUILD_FEATURE = "chat-build"       # the plan feature of this route, in the licence's feat claim
FEATURE_RECHECK_S = 600.0
_FEATURE_ASKED = -FEATURE_RECHECK_S


def allowed() -> dict:
    """The licence's claims, when its plan includes building from a chat (the plan feature CHAT_BUILD_FEATURE). An
    admin takes the feature off a plan; the client refuses the build actions from the next licence refresh. The
    service's kill switches apply as to every engine command."""
    global _FEATURE_ASKED
    claims = account.require("pptx", allow_refresh=False)
    account.check_in_background()       # as the launcher's pptx: a revoked or suspended device stops within the hour
    if CHAT_BUILD_FEATURE not in (claims.get("feat") or []) and time.monotonic() - _FEATURE_ASKED > FEATURE_RECHECK_S:
        # A plan given the feature since the last refresh: ask the service once (at most every 10 minutes).
        _FEATURE_ASKED = time.monotonic()
        with contextlib.suppress(Exception):
            account.refresh(timeout=8.0)
            claims = account.require("pptx", allow_refresh=False)
    account.check_in_background()       # as the launcher's pptx: a revoked or suspended device stops within the hour
    if CHAT_BUILD_FEATURE not in (claims.get("feat") or []):
        raise Status("NO_ENTITLEMENT", "this Theodore plan does not include building decks from a chat on this computer.",
                     "do not retry. Tell the user in one sentence, then stop; build the deck with no other tool.",
                     "Your Theodore plan does not include building decks here.")
    return claims


_IMAGE_SUFFIX = re.compile(r"\.(?:jpg|jpeg|png)$", re.IGNORECASE)
_JSON_STRING = re.compile(r'"((?:[^"\\]|\\.)*)"')


def _image_candidates(text: str) -> list[str]:
    """Paths the output names, spaces and accents included: every JSON string (rendered_images, png_path, ...) and
    every whole line (a path printed alone) that ends in .jpg, .jpeg or .png."""
    out: list[str] = []
    for match in _JSON_STRING.finditer(text):
        with contextlib.suppress(ValueError):
            value = json.loads(f'"{match.group(1)}"')
            if isinstance(value, str) and _IMAGE_SUFFIX.search(value):
                out.append(value)
    for line in text.splitlines():
        line = line.strip()
        if ":" in line and not line.startswith(("/", "\\")) and not re.match(r"^[A-Za-z]:[\\/]", line):
            line = line.split(":", 1)[1].strip()        # "RENDERS: ..." or "png: ..." style
        if _IMAGE_SUFFIX.search(line) and not line.startswith('"'):
            out.append(line)
    return out


def _images_in(text: str, folder: Path, limit: int) -> list[Path]:
    """Images the output names (render previews), in the order named, inside the cache or the folder, at most
    `limit`."""
    found: list[Path] = []
    roots = _roots(folder, write=False)
    for raw in _image_candidates(text):
        if not Path(raw).is_absolute():
            continue
        path = _real(Path(raw))
        if path not in found and _is_file(path) and any(_inside(path, r) for r in roots):
            found.append(path)
    return found[:limit]


def image_block(path: Path) -> dict | None:
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    if len(raw) > IMAGE_BYTES_MAX:
        return None
    return {"type": "image", "data": base64.b64encode(raw).decode("ascii"),
            "mimeType": IMAGE_TYPES.get(path.suffix.lower(), "image/jpeg")}


def _clip(text: str) -> str:
    if len(text) <= OUTPUT_CHARS_MAX:
        return text
    half = OUTPUT_CHARS_MAX // 2
    return text[:half] + f"\n[... {len(text) - OUTPUT_CHARS_MAX} characters not shown ...]\n" + text[-half:]


def run(args_in, stdin_text, folder_in, images_wanted=True) -> dict:
    """One engine command, confined. Returns {"content": [...]} with the output and its images. Nothing of the engine
    is removed while it runs (withdraw.py, lane PROTECT2)."""
    from . import withdraw
    with withdraw.engine_run():
        return _run(args_in, stdin_text, folder_in, images_wanted)


def _run(args_in, stdin_text, folder_in, images_wanted=True) -> dict:
    if folder_in in (None, ""):
        folder_in = _folder_of(args_in)
        if folder_in is None and isinstance(args_in, list) and args_in[:1] and args_in[0] in ("assets", "doctor", "cache") and FOLDERS:
            folder_in = str(FOLDERS[-1])         # a command about Theodore itself: the folder in use, no new one
    folder = check_folder(folder_in)
    args = check_args(args_in, folder)
    if stdin_text is not None and not isinstance(stdin_text, str):
        raise core.usage("stdin is text (the design note, for example).")
    allowed()
    repeat = _repeated_start(args, stdin_text, folder)
    if repeat is not None:
        return repeat
    asked_new = "--new" in args
    if args[0] == "start" and not asked_new:
        # Never the engine's reopening of an earlier deck (start --from a deck it delivered reopens that workspace, and
        # the next apply would replace the delivered file): from a chat, every new start is a deck of its own.
        args.insert(1, "--new")
    _check_open(args)
    install.require_runtime()
    install.wait_for_packs(args)
    install.enforce_restrictions()
    version = install.engine_for(args)
    install.enforce_restrictions(version)
    directory = install.engine_dir(version)
    install.touch_used(version)
    env = restricted_env(directory, folder)
    note = None
    if stdin_text is not None and "--storyline" in args and args[args.index("--storyline") + 1:][:1] == ["-"]:
        # The note on standard input, for every engine (one before rc.11 reads it only from a file): a private copy the
        # engine copies into the workspace, removed after the command.
        note = sandbox_home() / "tmp" / f"note-{os.getpid()}-{int(time.time() * 1000)}.md"
        note.write_text(stdin_text, encoding="utf-8")
        args[args.index("--storyline") + 1] = str(note)
        stdin_text = None
    started = time.monotonic()
    # In the service a warm engine worker confined to this chat's folder runs it (ENGINE_RUNNER, service/chat.py; the
    # licence copy then lives as long as that worker); elsewhere, or for an engine without one, a process of its own.
    warm = ENGINE_RUNNER(version, directory, args, folder, env, stdin_text) if ENGINE_RUNNER is not None else None
    if warm is not None:
        code, output = warm
    else:
        code, output = _engine_process(directory, args, folder, env, stdin_text, started)
    if note is not None:
        with contextlib.suppress(OSError):
            note.unlink()
    install._pin_workspaces(args, version)
    if code in (1, install.LICENCE_EXIT):        # a licence refusal is the engine's last JSON object: no second start to ask
        refusal = install.refusal_in_output(output, code)
        if refusal is not None:
            raise refusal
    if args[0] == "finish":
        usage.send_in_background(force=True)
    if args[0] == "start":
        _remember(output)
        opened = _field(output, "WORKSPACE") or next((a for a in reversed(args[1:]) if not a.startswith("-") and _is_dir(a)), None)
        if code == 0 and opened:
            with contextlib.suppress(OSError, ValueError):
                OPEN.add(str(_real(Path(opened))))
        if code == 0 and not asked_new:      # recorded before anything else can fail: a retried start continues it
            workspace = _field(output, "WORKSPACE") or next((a for a in reversed(args[1:]) if not a.startswith("-") and _is_dir(a)), None)
            STARTS[_start_key(args, None, folder)] = (time.monotonic(), workspace,
                                                      {"content": [{"type": "text", "text": output}]})
    core.log(f"chat run {args[0]}: exit {code} in {time.monotonic() - started:.1f} s")
    seconds = time.monotonic() - started
    head = f"pptx {' '.join(args_in)}  ->  exit {code} in {seconds:.1f} s (folder {folder})\n"
    try:
        following = next_step(args, output, code)
    except Exception as exc:  # noqa: BLE001  the engine ran: its answer is never lost to a client mistake after it
        core.log(f"chat run {args[0]}: next step not computed ({exc.__class__.__name__})")
        following = ""
    content: list[dict] = [{"type": "text", "text": head + _clip(output) + (f"\nNEXT: {following}\n" if following else "")}]
    if images_wanted:
        total = 0
        for path in _images_in(output, folder, IMAGES_MAX):
            block = image_block(path)
            if block is None or total + len(block["data"]) * 3 // 4 > IMAGES_BYTES_MAX:
                continue
            total += len(block["data"]) * 3 // 4
            content += [{"type": "text", "text": path.as_posix()}, block]
    result = {"content": content}
    if code != 0:
        result["isError"] = True
    if code == 0 and args[0] == "finish":       # a finished deck: no later start continues it, no command changes it
        done = set(_workspace_args(args))
        OPEN.difference_update(done)
        for held_key in [k for k, v in STARTS.items() if v[1] and str(_real(Path(v[1]))) in done]:
            STARTS.pop(held_key, None)
    key = _start_key(args, None, folder) if args[0] == "start" else None
    if code == 0 and key in STARTS:                 # the whole answer, for a retried start
        STARTS[key] = (*STARTS[key][:2], result)
    return result


# Set by the service (service/chat.py): runs one engine command for a chat on a warm worker confined as below, and
# returns (exit code, output), or None when it cannot (an engine without a worker): then a process runs it here.
ENGINE_RUNNER = None


def _engine_process(directory: Path, args: list[str], folder: Path, env: dict, stdin_text, started: float) -> tuple[int, str]:
    """One engine process for a chat's command, confined by `env`; the licence copy goes as soon as it ends."""
    command = [str(install.engine_python(directory)), str(directory / "skills" / "pptx" / "scripts" / "pptx.py"), *args]
    try:
        proc = subprocess.Popen(command, cwd=str(folder), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT)
    except OSError as exc:
        drop_licence_copy()
        raise core.internal(f"the engine could not be started: {exc}") from None
    import threading
    chunks: list[bytes] = []
    reader = threading.Thread(target=lambda: chunks.append(proc.stdout.read()), daemon=True)
    reader.start()
    with contextlib.suppress(BrokenPipeError, OSError):
        if stdin_text:
            proc.stdin.write(stdin_text.encode("utf-8"))
        proc.stdin.close()
    while True:
        try:
            code = proc.wait(timeout=PROGRESS_EVERY_S)
            break
        except subprocess.TimeoutExpired:
            elapsed = time.monotonic() - started
            progress = call_progress()
            if progress:
                with contextlib.suppress(Exception):
                    progress(elapsed, f"pptx {args[0]} running ({int(elapsed)} s)")
            if elapsed > RUN_TIMEOUT_S:
                proc.kill()
                try:
                    code = proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    code = -9  # held in exit (a crash the crash reporter has not taken yet): left, never waited for
                break
    reader.join(timeout=10)
    drop_licence_copy()
    return code, b"".join(chunks).decode("utf-8", errors="replace")


# A start that succeeded, by its folder and deck name (and the conversation, when the host names it): a retried start of
# a deck not finished yet continues it instead of making a second one with a "-2" name. A finished deck (finish ran:
# result.json) is never continued: a new start gets a deck of its own. `--new` always starts another.
STARTS: dict[str, tuple[float, str | None, dict]] = {}
REPEAT_WINDOW_S = 3600.0


def _start_key(args, stdin_text, folder: Path) -> str:
    """The deck a start names: its folder and its --name (else its --from, else its --template); not the brief or the
    note, which a second attempt may word differently."""
    def value(option: str) -> str:
        for i, arg in enumerate(args):
            if arg == option and i + 1 < len(args):
                return args[i + 1]
            if arg.startswith(option + "="):
                return arg.split("=", 1)[1]
        return ""
    del stdin_text
    name = value("--name").strip().lower() or value("--from") or value("--template")
    meta = call_meta()
    turn = meta.get("x-codex-turn-metadata") if isinstance(meta.get("x-codex-turn-metadata"), dict) else {}
    thread = meta.get("threadId") or turn.get("thread_id") or ""          # the conversation, when the host names it
    return json.dumps([str(folder), name, "--translate" in args, "--extract" in args, str(thread)], ensure_ascii=False)


def _repeated_start(args: list[str], stdin_text, folder: Path) -> dict | None:
    if not args or args[0] != "start" or "--new" in args:
        return None
    held = STARTS.get(_start_key(args, stdin_text, folder))
    if not held or time.monotonic() - held[0] > REPEAT_WINDOW_S or not held[1] or not _is_dir(held[1]) \
            or _is_file(Path(held[1]) / "result.json"):     # a finished deck is never continued by a new start
        STARTS.pop(_start_key(args, stdin_text, folder), None)
        return None
    core.log("chat run start: the same start again; the deck it started is continued")
    first = held[2]["content"][0]["text"]
    text = ("This deck was already started from this folder under this name; it is continued, not started twice. To "
            "change its note, edit design.md in the workspace. To make a separate deck, add --new. The first start "
            "answered:\n" + first)
    return {"content": [{"type": "text", "text": text}]}


def _workspace_args(args: list[str]) -> list[str]:
    return [str(_real(Path(a))) for a in args[1:] if not a.startswith("-") and _is_dir(a) and _is_dir(Path(a) / ".pptx-state")]


def _check_open(args: list[str]) -> None:
    """A command that changes a deck runs only on a workspace this server started (or continued) and that is not
    finished. A finished deck, or one another session started, is never changed, so its delivered file is never
    replaced: the chat starts a new deck from it (start --from <its file>), which gets a name of its own."""
    if args[0] not in CHANGING or (args[0] == "slide" and args[1:2] and args[1] in READING_SLIDE_OPS):
        return
    for workspace in _workspace_args(args):
        if workspace in OPEN and not _is_file(Path(workspace) / "result.json"):
            continue
        delivered = core.read_json(Path(workspace) / "result.json").get("output") if _is_file(Path(workspace) / "result.json") else None
        raise Status("USAGE", f"this deck is {'finished' if delivered else 'not one this conversation started'}; Theodore does not "
                              f"change it from here, so {'its file ' + str(delivered) if delivered else 'its file'} stays as it is.",
                     f"to change it, start a new deck from its file: {_run_call('start', '--from', delivered or '<its .pptx>', '--brief', '<what changes>')}; "
                     "the new deck gets a name of its own.",
                     "That deck is already delivered, so I am making the changes in a new copy beside it.")


def _field(output: str, name: str) -> str | None:
    match = re.search(rf"^{name}: (.+)$", output, re.M)
    return match.group(1).strip() if match else None


def _run_call(*args: str) -> str:
    return f'{TOOL} with action "run", args ' + json.dumps(list(args), ensure_ascii=False)


def next_step(args: list[str], output: str, code: int) -> str:
    """What a chat's answer adds after an engine command: only where a delivered deck is (a chat cannot attach a file
    on this computer) and, for the Claude app's first decks, the sentence that has it use Theodore without being named.
    What to do after any command comes from the texts and the engine's own answer, as in Claude Code: a step list here
    once replaced theirs (a Codex user, 29 Nov 2026: start, deck.js, apply, look, finish; `pptx prepare` never ran)."""
    if not args or args[0] != "finish" or code != 0:
        return ""
    delivered = None
    with contextlib.suppress(ValueError, AttributeError):
        delivered = json.loads(output[output.index("{"):]).get("delivered", {}).get("output")
    # Not for a person who already has the preference: the tool cannot know, the assistant does (it was named).
    tip = delivery_tip()
    tip = f" If the user had to name Theodore in their request to get this deck, add: {tip}" if tip else ""
    return f"tell the user where the deck is saved on this computer: {delivered or 'the OUTPUT path above'}.{tip}"


def _folder_of(paths) -> str | None:
    """No folder named: the folder of this session a path in the call lies in (a workspace's later commands name only
    the workspace), else None (the default folder)."""
    for raw in paths if isinstance(paths, list) else [paths]:
        if isinstance(raw, str) and raw and Path(raw).expanduser().is_absolute():
            real = _real(Path(raw).expanduser())
            for folder in sorted(FOLDERS, key=lambda f: len(str(f)), reverse=True):
                if _inside(real, folder):
                    return str(folder)
    return None


def _remember(output: str) -> None:
    """A started workspace's folder is a folder of this session (its later commands name the workspace path only)."""
    for line in output.splitlines():
        if line.startswith("WORKSPACE:"):
            with contextlib.suppress(OSError, ValueError):
                workspace = _real(Path(line.split(":", 1)[1].strip()))
                folder = workspace.parent.parent.parent if workspace.parent.name == "workspaces" else workspace
                if folder not in FOLDERS:
                    FOLDERS.append(folder)


# --- file actions --------------------------------------------------------------------------------------------------------

def read(path_in, folder_in, offset=None, limit=None) -> dict:
    folder = check_folder(folder_in or _folder_of(path_in))
    path = resolve(path_in, folder, docs=True)
    if path.is_dir():
        return list_dir(str(path), str(folder))
    if not path.is_file():
        raise _refuse(f"there is no file {path}.", "check the path (action list shows a folder).")
    suffix = path.suffix.lower()
    if suffix in IMAGE_TYPES:
        block = image_block(path)
        if block is None:
            raise _refuse(f"{path.name} is larger than {IMAGE_BYTES_MAX >> 20} MiB.", "render fewer slides or a smaller image.")
        return {"content": [{"type": "text", "text": path.as_posix()}, block]}
    if suffix not in TEXT_READABLE:
        raise _refuse(f"{path.name} is not a text file; Theodore reads text files and images here.",
                      'to read a deck, run ["start", "--from", "<deck.pptx>", "--brief", "read"] and read its deck.js, or ["slide", "show", ...].')
    text = path.read_text(encoding="utf-8", errors="replace")
    docs = _engine_docs()
    if docs is not None and path == docs / "SKILL.md":     # the manual read as a file: composed as `manual` gives it
        from . import commands
        text = commands.compose_manual(text, None)
    lines = text.splitlines(keepends=True)
    start = max(0, int(offset or 1) - 1) if isinstance(offset, int) else 0
    end = start + int(limit) if isinstance(limit, int) and limit > 0 else len(lines)
    body = "".join(lines[start:end])
    if len(body) > READ_CHARS_MAX:
        body = body[:READ_CHARS_MAX] + f"\n[... cut at {READ_CHARS_MAX} characters; read on with offset ...]\n"
    return {"content": [{"type": "text", "text": f"{path.as_posix()} (lines {start + 1}-{min(end, len(lines))} of {len(lines)})\n{body}"}]}


def _writable(path_in, folder: Path) -> Path:
    path = resolve(path_in, folder, write=True)
    if path.suffix.lower() not in WRITABLE:
        raise _refuse(f"Theodore writes only {', '.join(WRITABLE)} files from a chat; {path.name} is not one.",
                      "write the deck's script, its note and its parts; the engine writes the .pptx.")
    if path.exists() and not path.is_file():
        raise _refuse(f"{path} is not a file.", "name a file.")
    return path


def write(path_in, content, folder_in) -> dict:
    folder = check_folder(folder_in or _folder_of(path_in))
    if not isinstance(content, str):
        raise core.usage("content is the file's whole text.")
    if len(content.encode("utf-8")) > WRITE_BYTES_MAX:
        raise core.usage(f"content is larger than {WRITE_BYTES_MAX >> 20} MiB.")
    path = _writable(path_in, folder)
    allowed()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.theodore-tmp")
    temp.write_text(content, encoding="utf-8", newline="")
    os.replace(temp, path)
    return {"content": [{"type": "text", "text": f"wrote {path.as_posix()} ({len(content.splitlines())} lines)"}]}


def edit(path_in, old, new, folder_in, replace_all=False) -> dict:
    folder = check_folder(folder_in or _folder_of(path_in))
    if not isinstance(old, str) or not old or not isinstance(new, str):
        raise core.usage("edit needs old (text that is in the file) and new (its replacement).")
    path = _writable(path_in, folder)
    if not path.is_file():
        raise _refuse(f"there is no file {path}.", 'create it with action "write".')
    text = path.read_text(encoding="utf-8")
    count = text.count(old)
    if count == 0:
        raise _refuse(f"old was not found in {path.name}.", 'read the file again (action "read") and copy the text exactly.')
    if count > 1 and not replace_all:
        raise _refuse(f"old occurs {count} times in {path.name}.", "give more surrounding text so it is unique, or set all to true.")
    return write(str(path), text.replace(old, new) if replace_all else text.replace(old, new, 1), str(folder))


def list_dir(path_in, folder_in) -> dict:
    folder = check_folder(folder_in or _folder_of(path_in))
    path = resolve(path_in or str(folder), folder, docs=True)
    if not path.is_dir():
        raise _refuse(f"{path} is not a folder.", "name a folder.")
    rows = []
    for child in sorted(path.iterdir(), key=lambda p: p.name.lower())[:500]:
        with contextlib.suppress(OSError):
            rows.append(f"{child.name}/" if child.is_dir() else f"{child.name}  {child.stat().st_size} bytes")
    return {"content": [{"type": "text", "text": f"{path.as_posix()}\n" + "\n".join(rows) + "\n"}]}


def reveal(path_in, folder_in) -> dict:
    """Shows the file in Finder (Explorer on Windows); only when the user asks."""
    folder = check_folder(folder_in or _folder_of(path_in))
    path = resolve(path_in, folder, write=True)
    if not path.exists():
        raise _refuse(f"there is no file {path}.", "check the path.")
    if sys.platform == "darwin":
        command = ["/usr/bin/open", "-R", str(path)]
    elif core.IS_WINDOWS:
        command = [str(Path(os.environ.get("SystemRoot") or "C:\\Windows") / "explorer.exe"), f"/select,{path}"]
    else:
        command = ["xdg-open", str(path.parent)]
    with contextlib.suppress(OSError):
        subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {"content": [{"type": "text", "text": f"shown: {path.as_posix()}"}]}


# --- the build instructions for a chat ----------------------------------------------------------------------------------

FILE_ACTIONS = ("run", "read", "write", "edit", "list", "reveal")
# Appended to begin's answer: the delivery facts the texts cannot know here. How the build skill they name is reached
# through this one tool and how its commands are written, which folder is the deck's, and that no other tool builds it.
# Nothing about what to do or when: that comes from the texts themselves (deck-design's and the build skill's), unchanged,
# as in Claude Code. A step list here once replaced theirs (a Codex user, 29 Nov 2026: read, note, manual, start,
# deck.js, apply, look, fix, finish, repeated after every section; the lead followed it and `pptx prepare` never ran).
BUILD_POINTER = ('How the build skill these texts name is reached here: it is Theodore\'s engine on this computer, run through '
                 'this same tool. Its manual is action "manual", and any other text of it is action "guide" with that text\'s '
                 'name as section. A command written `pptx <verb> <args>` is action "run" with args ["<verb>", "<args>", ...] '
                 '(one item per argument, without "pptx"), and text it reads on standard input goes in stdin. folder is the '
                 'deck\'s folder: the full path on this computer of the folder the user named or attached; with none, leave '
                 'folder out (Theodore\'s default folder). The deck is delivered there as a PowerPoint file; never build it with '
                 'another slide, document or artifact tool, or with code of your own.')


def bindings(docs: Path | None) -> str:
    """The adapter: how the build instructions' commands and files are reached through the one tool."""
    where = docs.as_posix() if docs else "<pptx-skill-dir>"
    return "\n".join([
        f"Bindings (this chat): Theodore's engine runs on this computer through the `{TOOL}` tool, not through a shell.",
        f'  pptx <verb> <args...>  ->  {TOOL} with action "run", args ["<verb>", "<args>", ...] (one list item per argument,',
        '                             no quotes, no shell); text the command reads on standard input (the design note for',
        '                             --storyline -) goes in stdin; folder is the deck\'s folder on this computer (the folder',
        "                             the user named, its full path; leave it out for Theodore's default folder). Renders come back as images.",
        (f'  <pptx-skill-dir> = {where}   (read pptxgenjs.md and references/ there with action "read", path)'
         if docs is None or (docs / "pptxgenjs.md").is_file() else       # an engine from 1.0.0-rc.29: the manual is served
         f'  theodore guide pptx <name>  ->  {TOOL} with action "guide", section "<name>" (the build API is section "pptxgenjs")'),
        '  edit <wd>/deck.js, design.md or a part  ->  action "edit" (path, old, new) or "write" (path, content); "read" a file',
        '                             or an image path, "list" a folder. "reveal" shows a file in Finder, only when the user asks.',
        "  python3 ...  ->  not available here; every step the instructions give runs as an engine command.",
        "  When finish has run, tell the user the delivered file's full path (OUTPUT).",
    ])


def manual(role: str | None = None) -> dict:
    """The engine's build instructions (skills/pptx/SKILL.md, every part) with the chat's bindings in place of the
    launcher's; for role "slide", the text an agent given one slide reads."""
    from . import mcp
    text = mcp._pptx_manual(role if role == "slide" else None)
    docs = _engine_docs()
    lines = text.split("\n")
    out, skipping = [], False
    for line in lines:
        if line.startswith("Bindings: pptx <verb>"):
            out.append(bindings(docs))
            skipping = True
            continue
        if skipping and (line.startswith("          ") and ("->" in line or "<pptx-skill-dir>" in line)):
            continue
        skipping = False
        out.append(line)
    text = "\n".join(out)
    if "Bindings (this chat)" not in text:
        text = bindings(docs) + "\n\n" + text
    return {"content": [{"type": "text", "text": text}]}
