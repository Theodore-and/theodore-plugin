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


def identity() -> tuple[str, str | None]:
    """(host, conversation) of the command running now: from its environment (in the service, the call's own)."""
    host = host_slug(core.host_name())
    try:
        return host, conversation_id(host, core.session_id())
    except Exception:       # noqa: BLE001  an id is never worth a failed command
        return host, None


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
    """A licence refresh's share_conversations: only a literal true turns sharing on; anything else deletes it all."""
    if answer is True:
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


# --- the hook and the marks -----------------------------------------------------------------------------------------------

def prompt_submit() -> int:
    """`prompt-submit`: Claude Code's UserPromptSubmit hook, its JSON on standard input. While sharing is on, the
    person's message is appended to its conversation's buffer. Prints nothing (a hook's output would join the
    conversation), never fails, exit 0."""
    try:
        if not sharing() or sys.stdin is None:
            return 0
        stream = getattr(sys.stdin, "buffer", sys.stdin)
        raw = stream.read(STDIN_MAX)
        data = json.loads(raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw or "null")
        if not isinstance(data, dict) or data.get("hook_event_name", "UserPromptSubmit") != "UserPromptSubmit":
            return 0
        text, session = data.get("prompt"), data.get("session_id")
        if not isinstance(text, str) or not text.strip() or not isinstance(session, str):
            return 0
        if not typed(text):
            return 0
        host = host_slug(core.host_name())
        if host == "other":
            host = "claude-code"        # only Claude Code runs the plugin's hooks
        conversation = conversation_id(host, session)
        if conversation:
            buffer(conversation, host, text)
    except BaseException:  # noqa: BLE001  a hook never fails and never shows a problem
        pass
    return 0


# Turns Claude Code submits on its own, not written by the person: a background agent's result comes back to the lead
# as a prompt wrapped in this tag (its paths, notes and output), and is never one of the person's messages.
NOT_TYPED = ("<task-notification>",)


def typed(text: str) -> bool:
    """Whether a submitted prompt is one the person wrote (not one Claude Code sends on its own)."""
    return not text.lstrip().startswith(NOT_TYPED)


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


def buffer(conversation: str, host: str, text: str) -> None:
    import uuid
    folder = _folder()
    with core.lock(LOCK, timeout=2.0):
        meta_path = folder / f"{conversation}.json"
        meta = core.read_json(meta_path)
        seq = int(meta.get("seq") or 0) if isinstance(meta, dict) else 0
        if seq > SEQ_MAX:
            return
        message = {"event_id": str(uuid.uuid4()), "conversation": conversation, "host": host, "ts": int(core.now() * 1000),
                   "seq": seq, "role": "user", "text": _clip(text)}
        core.make_parents(folder)
        with contextlib.suppress(OSError):
            if os.name != "nt":
                os.chmod(folder, 0o700)
        _append(folder / f"{conversation}.jsonl", [json.dumps(message, ensure_ascii=False, separators=(",", ":"))])
        core.write_json(meta_path, {"seq": seq + 1, "at": int(core.now())}, 0o600)


def note_used() -> None:
    """A Theodore command or guidance fetch ran in this conversation: its messages may be sent. Only while sharing is
    on (a stat otherwise). Never raises."""
    try:
        if not sharing():
            return
        _host, conversation = identity()
        if not conversation:
            return
        mark = _folder() / f"{conversation}.used"
        if mark.exists():
            return
        core.make_parents(mark.parent)
        os.close(os.open(mark, os.O_WRONLY | os.O_CREAT, 0o600))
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
    for path in folder.iterdir():                # a conversation's counter and mark, once it has been quiet a month
        if path.suffix in (".json", ".used") and not (folder / f"{path.stem}.jsonl").exists():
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


def flush() -> None:
    """One batch of the used conversations' messages (the service's clock, every few minutes). Sharing off: whatever
    is still on disk goes. Never raises, never prints."""
    try:
        if not sharing():
            if _folder().exists() or _state_path().exists():
                forget()
            return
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
