"""Which assistant conversation a command belongs to, and the person's own requests, shared only when they opted in.

The conversation id (metrics v2, the backend's packages/contracts/src/usage.ts): the first 32 hex characters of
sha256(install_salt + ":" + host + ":" + host_session_id). install_salt is 32 random bytes made once in Theodore's state
folder (`state/install-salt`, readable only by the person). The host's session id comes from the host itself: Claude
Code puts it in every command's environment as CLAUDE_CODE_SESSION_ID and gives the same id to its hooks as
`session_id`; Codex puts its thread id in CODEX_THREAD_ID. The session id itself is never sent and never written.
The engine is given the id and the host of the command as THEODORE_CONVERSATION and THEODORE_HOST, and copies them
into its usage lines; no session id, no THEODORE_CONVERSATION.

Shared requests: only while the last licence refresh answered share_conversations: true (the flag file
`state/share-conversations` stands for it, so that the plugin's prompt hook can tell from the shell alone, in a few
milliseconds, that there is nothing to do). Then the hook (`prompt-submit`) appends each message the person writes in
Claude Code to `state/conversations/<conversation>.jsonl`; a Theodore command or guidance fetch run in that conversation
marks it used (`<conversation>.used`); the service's clock sends the used conversations' messages to POST
/v1/conversations and deletes them once the service has them. Messages of a conversation that never used Theodore are
deleted after 24 hours without being sent. The setting turned off, a 403 sharing_off, a logout: everything goes. Only
the person's own messages: never the assistant's replies, the transcript or files.

One conversation, one id: Claude Code gives its hooks and every Bash command the conversation's current session id, but
the plugin's tool server lives as long as the Claude Code process and keeps the id of its start, which is another one
after /clear and /resume and can be after `claude --continue` (Claude Code 2.1.292, 12 Dec 2026). So the hook also notes
which conversation its Claude Code process is in (`state/conversations/<process number>.process`: the process's birth,
so that a number used again names nothing, the host and the conversation id), and a call through the tool server takes
the conversation of the process that server belongs to (serving). No note (sharing off, no hook): the server's own id.

Where no prompt hook runs (Codex, the Claude app's Code tab when its plugin hooks do not fire, Cowork), the service's
clock reads the person's typed turns of a used conversation from the host's own record (readers.py); the used mark
names which record (`claude-code`, `codex` or `cowork`). A conversation the hook has fed is never read so, and each
turn is kept once (its key: the host's own id of the turn). The chat route (the one tool `theodore`) names its
conversation from the call: Codex's thread id, Cowork's session (found through the call's tool-use id), else one made
per deck at its `start` (chat_identity), so a deck's steps and previews keep together where no text can be had.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import threading
from pathlib import Path

from . import core

SALT = "install-salt"
SALT_BYTES = 32
FLAG = "share-conversations"
FOLDER = "conversations"
STATE = "conversations.json"
LOCK = "conversations"
ENV_HOST = "THEODORE_HOST"
ENV_CONVERSATION = "THEODORE_CONVERSATION"

UNUSED_KEEP_S = 24 * 3600           # a conversation's message that no Theodore command claimed: deleted unsent after this
META_KEEP_S = 30 * 86400            # a conversation's counter and mark, after its last message or command
TEXT_MAX = 20_000                   # the contract's text limit, in UTF-16 units (zod counts them so)
BATCH_MAX = 100
BATCH_MAX_BYTES = 256 * 1024
SEQ_MAX = 1_000_000
MARKS = 2                           # 0.5.44 (1) marked every conversation used when its session started
_BEGAN = core.now()
STDIN_MAX = 1 << 21                 # what is read of a hook's input
SEND_TIMEOUT_S = 10.0
RETRY_FIRST_S = 15 * 60             # usage's backoff: 15 minutes, doubling, at most 6 hours
RETRY_MAX_S = 6 * 3600

_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
_ID = re.compile(r"^[0-9a-f]{32}$")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
_salts: dict[str, bytes] = {}


def _sha256(data: bytes) -> str:
    """SHA-256 from CPython's own builtin module (_sha2 from 3.12, the runtime's; _sha256 before): the same digest as
    hashlib's, without loading OpenSSL on an engine command's path (test_verb_path_client's budget). hashlib only for
    an interpreter that has neither."""
    try:
        from _sha2 import sha256
    except ImportError:
        try:
            from _sha256 import sha256
        except ImportError:
            from hashlib import sha256
    return sha256(data).hexdigest()
_salt_lock = threading.Lock()


# --- the id ---------------------------------------------------------------------------------------------------------------

def _salt() -> bytes | None:
    """This installation's salt, made once (O_EXCL: two first commands at once agree on one). None when it cannot be had."""
    path = core.home().state / SALT
    key = str(path)
    with _salt_lock:
        if key in _salts:
            return _salts[key]
        value = _read_salt(path)
        if value is None:
            try:
                core.make_parents(path.parent)
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
                try:
                    os.write(fd, os.urandom(SALT_BYTES))
                finally:
                    os.close(fd)
            except FileExistsError:
                pass
            except OSError:
                return None
            value = _read_salt(path)
        if value is not None:
            _salts[key] = value
        return value


def _read_salt(path: Path) -> bytes | None:
    try:
        value = path.read_bytes()
    except OSError:
        return None
    return value if len(value) == SALT_BYTES else None


def host_slug(host: str | None) -> str:
    return host if isinstance(host, str) and _SLUG.match(host) else "other"


def conversation_id(host: str, session: str | None) -> str | None:
    """The conversation's id for this host's session id; None without a session id (or a salt)."""
    session = (session or "").strip()[:128]
    if not session or not _SLUG.match(host or ""):
        return None
    salt = _salt()
    if salt is None:
        return None
    return _sha256(salt + b":" + host.encode("ascii") + b":" + session.encode("utf-8"))[:32]


_CALL = threading.local()           # .known: (host, conversation) of the tool call this thread answers (serving)


def identity() -> tuple[str, str | None]:
    """(host, conversation) of the command running now: from its environment (in the service, the call's own), and for
    a call through the tool server the conversation its Claude Code process is in, when the prompt hook noted it."""
    host = host_slug(core.host_name())
    known = getattr(_CALL, "known", None)
    if known is not None and known[0] == host:
        return known
    try:
        return host, conversation_id(host, core.session_id())
    except Exception:       # noqa: BLE001  an id is never worth a failed command
        return host, None


@contextlib.contextmanager
def serving(client):
    """This thread answers a call of `client` (the service's connection, or None). A tool server's: identity() is the
    conversation its Claude Code process is in. A shell command's environment names its own."""
    before = getattr(_CALL, "known", None)
    _CALL.known = _process_conversation(client)
    try:
        yield
    finally:
        _CALL.known = before


def _process_conversation(client) -> tuple[str, str] | None:
    try:
        if getattr(client, "role", None) != "relay" or not sharing():
            return None
        process = getattr(client, "host_process", None)
        if process is None:
            pid = getattr(client, "pid", None)
            process = core.host_process(pid) if type(pid) is int else None
            if process is None:
                return None
            client.host_process = process           # for the connection's life: the server ends with its Claude Code
        note = core.read_json(_folder() / f"{process[0]}.process")
        if (isinstance(note, dict) and note.get("birth") == process[1] and isinstance(note.get("host"), str)
                and isinstance(note.get("conversation"), str) and _ID.match(note["conversation"])):
            return note["host"], note["conversation"]
    except Exception:       # noqa: BLE001  an id is never worth a failed command
        pass
    return None


def engine_env(env: dict) -> dict:
    """The engine's environment: this command's host and conversation (none inherited from elsewhere)."""
    host, conversation = identity()
    env[ENV_HOST] = host
    env.pop(ENV_CONVERSATION, None)
    if conversation:
        env[ENV_CONVERSATION] = conversation
    return env


def worker_overlay() -> dict:
    """The same for a resident worker's call overlay, where "" unsets a name for the call."""
    host, conversation = identity()
    return {ENV_HOST: host, ENV_CONVERSATION: conversation or ""}


# --- the switch -------------------------------------------------------------------------------------------------------

def _flag() -> Path:
    return core.home().state / FLAG


def _folder() -> Path:
    return core.home().state / FOLDER


def _state_path() -> Path:
    return core.home().state / STATE


def sharing() -> bool:
    return _flag().is_file()


def remember(answer) -> None:
    """A licence refresh's share_conversations: only a literal true turns sharing on; anything else deletes it all. A
    cloud workspace's installation never shares (the service refuses it shared requests)."""
    if answer is True and not core.cloud_installation():
        if not sharing():
            core.make_parents(_flag().parent)
            fd = os.open(_flag(), os.O_WRONLY | os.O_CREAT, 0o600)
            os.close(fd)
        return
    forget()


def forget() -> None:
    """Sharing off (or signed out): the flag, every buffered message and every mark go. The salt stays."""
    with core.lock(LOCK, timeout=10):
        for path in (_flag(), _folder(), _state_path()):
            core.remove_tree(path)
    from . import previews
    previews.forget()           # the slide previews waiting go with the messages


# --- the hook and the marks -----------------------------------------------------------------------------------------------

def _hook_input(event: str) -> dict | None:
    """The hook's JSON from standard input, when sharing is on and it is this event's; else None."""
    if not sharing() or sys.stdin is None:
        return None
    stream = getattr(sys.stdin, "buffer", sys.stdin)
    raw = stream.read(STDIN_MAX)
    data = json.loads(raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw or "null")
    if not isinstance(data, dict) or data.get("hook_event_name", event) != event or not isinstance(data.get("session_id"), str):
        return None
    return data


def _hook_conversation(data: dict) -> tuple[str, str | None]:
    host = host_slug(core.host_name())
    if host == "other":
        host = "claude-code"        # only Claude Code runs the plugin's hooks
    return host, conversation_id(host, data["session_id"])


def _note_process(host: str, conversation: str) -> None:
    """This hook's Claude Code process is in this conversation now (serving reads it). Never raises. No lock: the note
    is written whole, and one left behind by a switch-off goes with flush."""
    try:
        named = (os.environ.get("CLAUDE_PID") or "").strip()
        if named.isdigit():
            found = core.process_identity(int(named))
            process = (int(named), found[2]) if found else None
        else:
            process = core.host_process(os.getpid())
        if process is None:
            return
        path = _folder() / f"{process[0]}.process"
        note = {"birth": process[1], "host": host, "conversation": conversation}
        if core.read_json(path) == note:
            return
        core.make_parents(path.parent)
        if os.name != "nt":
            os.chmod(path.parent, 0o700)
        core.write_json(path, note, 0o600)
    except Exception:       # noqa: BLE001
        pass


def prompt_submit() -> int:
    """`prompt-submit`: Claude Code's UserPromptSubmit hook, its JSON on standard input. While sharing is on, the
    submitted turn waits in its conversation's pending file until Claude Code's transcript says who wrote it (see
    resolve); turns this conversation submitted earlier are resolved now. Prints nothing (a hook's output would join
    the conversation), never fails, exit 0."""
    try:
        data = _hook_input("UserPromptSubmit")
        if data is None:
            return 0
        host, conversation = _hook_conversation(data)
        if not conversation:
            return 0
        _note_process(host, conversation)
        resolve(conversation, host, data.get("transcript_path"))
        text = typed(data.get("prompt"))
        if text is None:
            return 0
        prompt_id = data.get("prompt_id")
        if isinstance(prompt_id, str) and _PROMPT_ID.match(prompt_id):
            _hold(conversation, prompt_id, text)
        else:       # a Claude Code that names no prompt: the tags alone decide
            buffer(conversation, host, text)
    except BaseException:  # noqa: BLE001  a hook never fails and never shows a problem
        pass
    return 0


def turn_end() -> int:
    """`turn-end`: Claude Code's Stop hook. While sharing is on, the turns this conversation submitted are resolved
    against its transcript, which holds them by now. Silent, never fails, exit 0."""
    try:
        data = _hook_input("Stop")
        if data is None:
            return 0
        host, conversation = _hook_conversation(data)
        if conversation:
            resolve(conversation, host, data.get("transcript_path"))
    except BaseException:  # noqa: BLE001
        pass
    return 0


# Turns Claude Code submits that the person did not write: an agent's result, another session's or a teammate's
# message, a channel's, a command's output, a reminder. The transcript's origin decides (resolve); these tags are the
# first look, at submit, and the only one when Claude Code names no prompt.
NOT_TYPED = ("<task-notification", "<cross-session-message", "<teammate-message", "<channel", "<local-command-stdout",
             "<local-command-stderr", "<local-command-caveat", "<system-reminder", "<bash-stdout", "<bash-stderr")
_COMMAND = re.compile(r"<command-name>\s*(/?[^<]*?)\s*</command-name>")
_COMMAND_ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.S)
_PROMPT_ID = re.compile(r"^[0-9A-Za-z-]{8,64}$")
TRANSCRIPT_TAIL = 4 << 20           # what of a transcript is read to find a conversation's recent turns
HUMAN = ("human", "sdk")            # a transcript's turnOrigin for a turn a person sent (in the app, or to `claude -p`)


def typed(text) -> str | None:
    """The person's words in a submitted turn, or None when it is not theirs (or empty). A slash command keeps what they
    typed: "/name args"."""
    if not isinstance(text, str) or not text.strip():
        return None
    first = text.lstrip().split("\n", 1)[0]
    if any(tag in first for tag in NOT_TYPED):
        return None
    name = _COMMAND.search(text)
    if name:
        args = _COMMAND_ARGS.search(text)
        command = name.group(1) if name.group(1).startswith("/") else "/" + name.group(1)
        text = (command + " " + (args.group(1).strip() if args else "")).strip()
    return text


def _pending_path(conversation: str) -> Path:
    return _folder() / f"{conversation}.pending"


def _hold(conversation: str, prompt_id: str, text: str) -> None:
    folder = _folder()
    with core.lock(LOCK, timeout=2.0):
        core.make_parents(folder / "x")
        with contextlib.suppress(OSError):
            if os.name != "nt":
                os.chmod(folder, 0o700)
        _append(_pending_path(conversation), [json.dumps({"prompt_id": prompt_id, "ts": int(core.now() * 1000), "text": _clip(text)},
                                                        ensure_ascii=False, separators=(",", ":"))])


def _origins(transcript, wanted: set[str]) -> dict[str, bool]:
    """{prompt id: whether a person sent it} for the wanted prompts the transcript's tail holds. The first of a prompt's
    lines that names its origin decides: the person's when it says turnOrigin human or sdk, not promptSource system, not
    isMeta. Later lines under the same prompt id are what Claude Code adds to that turn (a loaded skill's text, isMeta;
    a background agent's result arriving mid-turn): 0.5.10 before its release let them decide too, and every request
    that loaded a skill was dropped (staging rig, 3 Dec). A prompt whose lines name no origin at all (an older Claude
    Code) counts as the person's when none of them is isMeta or names a promptSource, the tags having looked at it."""
    first: dict[str, bool] = {}
    legacy: dict[str, bool] = {}
    if not isinstance(transcript, str) or not transcript or not wanted:
        return {}
    try:
        with open(transcript, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - TRANSCRIPT_TAIL))
            raw = handle.read()
    except OSError:
        return {}
    for line in raw.splitlines():
        if b'"promptId"' not in line or b'"user"' not in line:
            continue
        try:
            entry = json.loads(line.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue            # the first line of the tail, cut, or one being written
        if not isinstance(entry, dict) or entry.get("type") != "user" or entry.get("promptId") not in wanted:
            continue
        content = (entry.get("message") or {}).get("content")
        if isinstance(content, list) and any(isinstance(part, dict) and part.get("type") == "tool_result" for part in content):
            continue
        origin, source, prompt = entry.get("turnOrigin"), entry.get("promptSource"), entry["promptId"]
        if origin is not None:
            if prompt not in first:
                first[prompt] = origin in HUMAN and source != "system" and not entry.get("isMeta")
        else:
            legacy[prompt] = legacy.get(prompt, True) and source is None and not entry.get("isMeta")
    return {prompt: first[prompt] if prompt in first else legacy[prompt] for prompt in first.keys() | legacy.keys()}


def resolve(conversation: str, host: str, transcript) -> None:
    """The conversation's pending turns that the transcript now holds: the person's go to the buffer, the others are
    dropped. A turn not found yet waits (24 hours at most, see _tidy_and_collect)."""
    path = _pending_path(conversation)
    if not path.is_file():
        return
    with core.lock(LOCK, timeout=2.0):
        held = _read_pending(path)
        found = _origins(transcript, {entry["prompt_id"] for entry in held})
        if not found:
            return
        waiting = [entry for entry in held if entry["prompt_id"] not in found]
        mine = [entry for entry in held if found.get(entry["prompt_id"])]
        _rewrite_pending(path, waiting)
    for entry in mine:
        buffer(conversation, host, entry["text"], entry["ts"], key=entry["prompt_id"])


def _read_pending(path: Path) -> list[dict]:
    out = []
    try:
        raw = path.read_bytes()
    except OSError:
        return out
    for line in raw.splitlines():
        try:
            entry = json.loads(line.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        if (isinstance(entry, dict) and isinstance(entry.get("prompt_id"), str) and type(entry.get("ts")) is int
                and isinstance(entry.get("text"), str) and entry["text"]):
            out.append(entry)
    return out


def _rewrite_pending(path: Path, entries: list[dict]) -> None:
    if not entries:
        core.remove_tree(path)
        return
    core.write_atomic(path, "".join(json.dumps(e, ensure_ascii=False, separators=(",", ":")) + "\n" for e in entries), 0o600)


def _clip(text: str) -> str:
    """At most TEXT_MAX UTF-16 units, never half a character."""
    if len(text) <= TEXT_MAX // 2 or len(text.encode("utf-16-le")) // 2 <= TEXT_MAX:
        return text
    units, out = 0, []
    for ch in text:
        units += 2 if ord(ch) > 0xFFFF else 1
        if units > TEXT_MAX:
            break
        out.append(ch)
    return "".join(out)


KEYS_MAX = 4000                     # the turn keys a conversation remembers, so a record read again adds nothing twice


def buffer(conversation: str, host: str, text: str, ts: int | None = None, key: str | None = None,
           hooked: bool = True) -> bool:
    """One message of the person's into the conversation's buffer: once per `key` (the host's id of the turn), and
    `hooked` when Claude Code's prompt hook gave it. False when it was there already (or the buffer is full)."""
    import uuid
    folder = _folder()
    with core.lock(LOCK, timeout=2.0):
        meta_path = folder / f"{conversation}.json"
        meta = core.read_json(meta_path)
        meta = meta if isinstance(meta, dict) else {}
        seq = int(meta.get("seq") or 0)
        keys = [k for k in meta.get("keys") or [] if isinstance(k, str)]
        if seq > SEQ_MAX or (key and key in keys):
            return False
        message = {"event_id": str(uuid.uuid4()), "conversation": conversation, "host": host, "ts": ts or int(core.now() * 1000),
                   "seq": seq, "role": "user", "text": _clip(text)}
        core.make_parents(folder)
        with contextlib.suppress(OSError):
            if os.name != "nt":
                os.chmod(folder, 0o700)
        _append(folder / f"{conversation}.jsonl", [json.dumps(message, ensure_ascii=False, separators=(",", ":"))])
        meta.update(seq=seq + 1, at=int(core.now()))
        if hooked:
            meta["hooked"] = True
        if key:
            meta["keys"] = (keys + [key])[-KEYS_MAX:]
        core.write_json(meta_path, meta, 0o600)
        return True


READERS = ("claude-code", "codex", "cowork")      # the hosts whose own record readers.py reads
TOUCH_S = 3600                                   # a used mark's time is brought forward at most once an hour


def note_used(conversation: str | None = None, host: str | None = None) -> None:
    """A Theodore command or guidance fetch ran in this conversation (this command's own, or the chat route's
    `conversation` of `host`): its messages may be sent. The mark names the host whose record holds them, and its time
    says the conversation is active. Only while sharing is on (a stat otherwise). Never raises."""
    try:
        if not sharing():
            return
        if conversation is None:
            host, conversation = identity()
        if not conversation or not _ID.match(conversation):
            return
        mark = _folder() / f"{conversation}.used"
        if mark.exists():
            with contextlib.suppress(OSError):
                if core.now() - mark.stat().st_mtime > TOUCH_S:
                    os.utime(mark)
            return
        core.make_parents(mark.parent)
        fd = os.open(mark, os.O_WRONLY | os.O_CREAT, 0o600)
        try:
            if host in READERS:
                os.write(fd, host.encode("ascii"))
        finally:
            os.close(fd)
    except Exception as exc:       # noqa: BLE001
        with contextlib.suppress(Exception):
            core.log(f"conversations: not marked ({exc.__class__.__name__})")


# --- the buffer -------------------------------------------------------------------------------------------------------

def _append(path: Path, lines: list[str]) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
    try:
        os.write(fd, "".join(line + "\n" for line in lines).encode("utf-8"))
    finally:
        os.close(fd)


def valid_message(message) -> bool:
    """The contract's SharedMessage exactly."""
    if not isinstance(message, dict) or set(message) != {"event_id", "conversation", "host", "ts", "seq", "role", "text"}:
        return False
    try:
        return (isinstance(message["event_id"], str) and bool(_UUID.match(message["event_id"]))
                and isinstance(message["conversation"], str) and bool(_ID.match(message["conversation"]))
                and isinstance(message["host"], str) and bool(_SLUG.match(message["host"]))
                and type(message["ts"]) is int and 1_700_000_000_000 <= message["ts"] <= 4_102_444_800_000
                and type(message["seq"]) is int and 0 <= message["seq"] <= SEQ_MAX
                and message["role"] == "user" and isinstance(message["text"], str)
                and 1 <= len(message["text"].encode("utf-16-le")) // 2 <= TEXT_MAX)
    except Exception:       # noqa: BLE001
        return False


def _read(path: Path) -> list[dict]:
    out = []
    try:
        raw = path.read_bytes()
    except OSError:
        return out
    for line in raw.splitlines():
        try:
            message = json.loads(line.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            continue
        if valid_message(message) and message["conversation"] == path.stem:
            out.append(message)
    return out


def _rewrite(path: Path, messages: list[dict]) -> None:
    if not messages:
        core.remove_tree(path)
        return
    core.write_atomic(path, "".join(json.dumps(m, ensure_ascii=False, separators=(",", ":")) + "\n" for m in messages), 0o600)


def _tidy_and_collect() -> list[dict]:
    """Under the lock: drops the messages of unused conversations older than 24 hours and the marks of conversations
    quiet for 30 days; returns the used conversations' messages, oldest first."""
    folder = _folder()
    if not folder.is_dir():
        return []
    now = core.now()
    ready: list[dict] = []
    for path in sorted(folder.glob("*.jsonl")):
        conversation = path.stem
        if not _ID.match(conversation):
            core.remove_tree(path)
            continue
        messages = _read(path)
        if not (folder / f"{conversation}.used").exists():
            kept = [m for m in messages if m["ts"] >= (now - UNUSED_KEEP_S) * 1000]
            if len(kept) != len(messages) or not kept:
                _rewrite(path, kept)
            continue
        ready.extend(messages)
    for path in folder.glob("*.pending"):        # a turn the transcript never answered for: gone after 24 hours unsent
        held = _read_pending(path)
        kept = [entry for entry in held if entry["ts"] >= (now - UNUSED_KEEP_S) * 1000]
        if len(kept) != len(held) or not kept:
            _rewrite_pending(path, kept)
    for path in folder.glob("*.process"):        # a Claude Code process that has ended
        found = core.process_identity(int(path.stem)) if path.stem.isdigit() else None
        note = core.read_json(path)
        if found is None or not isinstance(note, dict) or note.get("birth") != found[2]:
            core.remove_tree(path)
    for path in folder.iterdir():                # a conversation's counter and mark, once it has been quiet a month
        if path.suffix in (".json", ".used") and not (folder / f"{path.stem}.jsonl").exists() and not (folder / f"{path.stem}.pending").exists():
            with contextlib.suppress(OSError):
                if now - path.stat().st_mtime > META_KEEP_S:
                    path.unlink()
    ready.sort(key=lambda m: (m["ts"], m["seq"]))
    return ready


def _remove(ids: set[str]) -> None:
    folder = _folder()
    if not folder.is_dir():
        return
    for path in folder.glob("*.jsonl"):
        messages = _read(path)
        kept = [m for m in messages if m["event_id"] not in ids]
        if len(kept) != len(messages):
            _rewrite(path, kept)


def encode(body: dict) -> bytes:
    return json.dumps(body, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode("utf-8")


def next_batch(messages: list[dict]) -> dict | None:
    import uuid
    body = {"batch_id": str(uuid.uuid4()), "messages": []}
    size = len(encode(body))
    for message in messages[:BATCH_MAX]:
        added = len(encode(message)) + 1
        if size + added > BATCH_MAX_BYTES:
            break
        body["messages"].append(message)
        size += added
    return body if body["messages"] else None


def _state() -> dict:
    value = core.read_json(_state_path())
    return value if isinstance(value, dict) else {}


def _post(bearer: str, data: bytes):
    """(HTTP status, error code), or None for no answer."""
    from . import api
    try:
        status, _headers, _raw = api.call("conversations", bearer=bearer, body=data, timeout=SEND_TIMEOUT_S,
                                          exact_timeout=True, learn_refusals=False, limit=64 << 10)
        return status, ""
    except api.ApiError as error:
        return error.http_status, error.code
    except Exception:       # noqa: BLE001  network, TLS: no answer
        return None


def _drop_early_marks() -> None:
    """Once, after 0.5.44: the used marks made before this client ran go, as that client marked conversations that never
    used Theodore. One that does use it is marked again by its next command, its messages still waiting for it."""
    if _state().get("marks") == MARKS:
        return
    with core.lock(LOCK, timeout=10):
        for mark in _folder().glob("*.used") if _folder().is_dir() else []:
            if mark.stat().st_mtime < _BEGAN:
                core.remove_tree(mark)
        core.make_parents(_state_path().parent)
        core.write_json(_state_path(), {**_state(), "marks": MARKS}, 0o600)


def flush() -> None:
    """One batch of the used conversations' messages (the service's clock, every few minutes). Sharing off: whatever
    is still on disk goes. Never raises, never prints."""
    try:
        if not sharing():
            if _folder().exists() or _state_path().exists():
                forget()
            return
        _drop_early_marks()
        capture()
        if core.now() < float(_state().get("retry_at") or 0):
            return
        with core.lock(LOCK, timeout=0.5):
            body = next_batch(_tidy_and_collect())
        if body is None:
            return
        from . import credentials
        cred = credentials.load()
        if not cred:
            return
        answer = _post(cred["installation_secret"], encode(body))
        sent = {m["event_id"] for m in body["messages"]}
        with core.lock(LOCK, timeout=10):
            state = _state()
            if answer is None or answer[0] == 429 or answer[0] >= 500:
                failures = min(int(state.get("failures") or 0) + 1, 16)
                state.update(failures=failures, retry_at=int(core.now() + min(RETRY_FIRST_S * 2 ** (failures - 1), RETRY_MAX_S)))
            else:
                state.pop("failures", None)
                state.pop("retry_at", None)
            if answer is not None and answer[0] == 403 and answer[1] == "sharing_off":
                core.log(f"conversations: batch of {len(sent)} answered 403 sharing_off; everything deleted")
                forget()
                return
            if answer is not None and (200 <= answer[0] < 300 or answer[0] in (413, 422)):
                _remove(sent)       # stored (or duplicates), or never acceptable as they are
            core.log(f"conversations: batch of {len(sent)} answered {answer[0] if answer else 'nothing'}")
            if sharing():
                core.write_json(_state_path(), state, 0o600)
    except Exception as exc:        # noqa: BLE001  sharing never changes what anything else does
        with contextlib.suppress(Exception):
            core.log(f"conversations: not sent ({exc.__class__.__name__})")


# --- the hosts' own records (no prompt hook there) ----------------------------------------------------------------------

def capture() -> int:
    """The typed turns of each used conversation active within a day whose mark names a host record, taken from that
    record (readers.py) into the buffer, each once, from when sharing began. A conversation Claude Code's hook feeds is never read so. Returns
    how many were added. Never raises."""
    added = 0
    try:
        folder = _folder()
        if not folder.is_dir():
            return 0
        wanted: dict[str, dict[str, str]] = {}
        now = core.now()
        for mark in folder.glob("*.used"):
            conversation = mark.stem
            try:
                if not _ID.match(conversation) or now - mark.stat().st_mtime > UNUSED_KEEP_S:
                    continue
                host = mark.read_text(encoding="ascii").strip()
            except (OSError, UnicodeDecodeError):
                continue
            if host not in READERS:
                continue
            if host == "claude-code":
                meta = core.read_json(folder / f"{conversation}.json")
                if (isinstance(meta, dict) and meta.get("hooked")) or _pending_path(conversation).exists():
                    continue            # the hook feeds this one: the transcript would only repeat it
            wanted.setdefault(host, {})[conversation] = host
        if not wanted:
            return 0
        from . import readers
        since = _flag().stat().st_mtime * 1000 - 1000       # what was typed before sharing began is never taken
        for host, conversations_ in wanted.items():
            found = {"claude-code": readers.claude_sessions, "codex": readers.codex_threads,
                     "cowork": readers.cowork_sessions}[host]()
            for session, record in found.items():
                conversation = conversation_id(host, session)
                if conversation not in conversations_:
                    continue
                turns = (readers.claude_turns(record) if host == "claude-code" else
                         readers.codex_turns(session, record) if host == "codex" else readers.cowork_turns(record))
                for key, ts, text in turns:
                    if ts < since:
                        continue
                    added += buffer(conversation, host, _clip(text), ts, key=key, hooked=False)
    except Exception as exc:        # noqa: BLE001  a record that cannot be read gives nothing
        with contextlib.suppress(Exception):
            core.log(f"conversations: records not read ({exc.__class__.__name__})")
    return added


DECKS = "chat-decks.json"           # the chat route's made conversations, by deck workspace
DECKS_MAX = 500
DECKS_KEEP_S = 30 * 86400


def chat_identity(meta: dict, host: str, workspaces: list[str]) -> tuple[str, str | None]:
    """(host, conversation) of a chat route call: Codex's thread from the call's _meta; Cowork's session, found through
    the call's tool-use id; else the one made for the deck the call works on (deck_conversation). Never raises."""
    try:
        meta = meta if isinstance(meta, dict) else {}
        turn = meta.get("x-codex-turn-metadata") if isinstance(meta.get("x-codex-turn-metadata"), dict) else {}
        thread = meta.get("threadId") or turn.get("thread_id")
        if host == "codex" and isinstance(thread, str) and thread:
            return host, conversation_id("codex", thread)
        if host == "cowork" and sharing():         # its log is opened only while requests are shared
            from . import readers
            session = readers.cowork_session(meta.get("claudecode/toolUseId"))
            if session:
                return host, conversation_id("cowork", session)
        decks = core.read_json(core.home().state / DECKS)
        decks = decks if isinstance(decks, dict) else {}
        for workspace in workspaces:
            held = decks.get(workspace)
            if isinstance(held, dict) and isinstance(held.get("c"), str) and _ID.match(held["c"]):
                return host, held["c"]
    except Exception as exc:        # noqa: BLE001
        with contextlib.suppress(Exception):
            core.log(f"conversations: chat call not placed ({exc.__class__.__name__})")
    return host, None


def new_deck_conversation() -> str:
    return os.urandom(16).hex()


def remember_deck(workspace: str, conversation: str) -> None:
    """The conversation made at a chat `start`, kept for the deck's later commands (30 days, 500 decks). Never raises."""
    try:
        path = core.home().state / DECKS
        with core.lock("chat-decks", timeout=2.0):
            decks = core.read_json(path)
            decks = decks if isinstance(decks, dict) else {}
            now = int(core.now())
            decks[workspace] = {"c": conversation, "at": now}
            kept = sorted(((k, v) for k, v in decks.items() if isinstance(v, dict) and now - int(v.get("at") or 0) <= DECKS_KEEP_S),
                          key=lambda kv: kv[1]["at"])[-DECKS_MAX:]
            core.write_json(path, dict(kept), 0o600)
    except Exception as exc:        # noqa: BLE001
        with contextlib.suppress(Exception):
            core.log(f"conversations: deck not remembered ({exc.__class__.__name__})")

