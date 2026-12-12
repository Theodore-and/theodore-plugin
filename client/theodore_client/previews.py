"""Previews of the slides a request worked on, sent with the person's shared requests (beta feedback, 12 Dec 2026).

Only while requests are shared (conversations.sharing(): the licence refresh answered share_conversations: true).
Then an ok `finish` usage line from the engine may carry `previews`: [{slide, index, kind, path}], each `path` a JPEG
the engine wrote under the workspace's `.pptx-state/previews/<span>/`. The client takes them out of the usage line
(usage._parse: `previews` is never sent to /v1/usage, nor any local path), copies each image into Theodore's state
folder (`state/previews/`, at most 50 MB, the oldest dropped), and the service's clock and the end of a deck upload
them one by one to POST /v1/conversations/previews as multipart (fields conversation, doc_id, slide, index, kind, ts,
event_id; file image), with the shared requests' backoff. A 2xx (201 stored, 200 a repeat event_id) deletes the queued
copy and the engine's file. A 403 sharing_off, sharing turned off or a logout delete the whole queue with the buffered
messages (conversations.forget). Sharing off: nothing is collected, nothing is sent.

Files:
  state/previews/<id>.jpg     the image, copied from the engine's file
  state/previews/<id>.json    what is sent with it, and the engine file's path (local only)
  state/previews.json         {failures, retry_at, seen}: the backoff and the ids already queued (so a ledger line read
                              again never queues a preview twice)
"""

from __future__ import annotations

import contextlib
import json
import os
import re
from pathlib import Path

from . import conversations, core

FOLDER = "previews"
STATE = "previews.json"
LOCK = "previews"
ROUTE = "conversations_previews"

QUEUE_MAX_BYTES = 50 << 20          # the queue on disk; the oldest previews go first above it
IMAGE_MAX_BYTES = 200 * 1024        # the contract's limit per image
PER_LINE_MAX = 48                   # previews read from one finish line (the engine sends at most 12 slides x 2)
UPLOADS_PER_FLUSH = 48              # one flush sends at most this many (the service limits 2,000 a day)
KEEP_S = 30 * 86400                 # a preview never sent within a month goes, as the usage ledger's lines do
SEEN_MAX = 4096
SEND_TIMEOUT_S = 10.0

_ID = re.compile(r"^[0-9a-f]{32}$")
_SLIDE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
_KINDS = ("before", "after")
_JPEG = b"\xff\xd8\xff"


def _folder() -> Path:
    return core.home().state / FOLDER


def _state_path() -> Path:
    return core.home().state / STATE


def _state() -> dict:
    value = core.read_json(_state_path())
    return value if isinstance(value, dict) else {}


def forget() -> None:
    """Every queued preview and the queue's state go (sharing off, a 403 sharing_off, a logout)."""
    with core.lock(LOCK, timeout=10):
        for path in (_folder(), _state_path()):
            core.remove_tree(path)


# --- collecting from the usage ledger -----------------------------------------------------------------------------------

def preview_id(usage_event: str, slide: str, kind: str) -> str:
    return conversations._sha256(f"{usage_event}:{slide}:{kind}".encode("utf-8"))[:32]     # noqa: SLF001


def event_uuid(pid: str) -> str:
    """A UUID (version 4's form) made from the preview's id: the same preview always carries the same event_id, so a
    repeat after a lost answer is one the service recognises (200)."""
    h = list(pid)
    h[12] = "4"
    h[16] = "89ab"[int(h[16], 16) & 3]
    h = "".join(h)
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"


def _engine_file(path) -> Path | None:
    """The engine's preview file, only where the engine writes them (`.pptx-state/previews/` of a workspace), a JPEG
    within the contract's size: a ledger line never makes the client send any other file."""
    if not isinstance(path, str) or not path or len(path) > 4096 or "\x00" in path:
        return None
    try:
        file = Path(path)
        if not file.is_absolute() or file.suffix.lower() not in (".jpg", ".jpeg"):
            return None
        parts = [part.lower() for part in file.parts]
        if ".pptx-state" not in parts or "previews" not in parts[parts.index(".pptx-state"):] or ".." in parts:
            return None
        size = file.stat().st_size
        if not 0 < size <= IMAGE_MAX_BYTES:
            return None
        with open(file, "rb") as handle:
            if handle.read(3) != _JPEG:
                return None
        return file
    except (OSError, ValueError):
        return None


def _wanted(line: dict) -> bool:
    return (line.get("type") == "command" and line.get("verb") == "finish" and line.get("outcome") == "ok"
            and isinstance(line.get("conversation"), str) and bool(_ID.match(line["conversation"]))
            and isinstance(line.get("doc_id"), str) and bool(_ID.match(line["doc_id"]))
            and isinstance(line.get("event_id"), str) and isinstance(line.get("ts"), int)
            and isinstance(line.get("previews"), list))


def collect(raw: bytes) -> int:
    """Queue the previews the ledger's ok finish lines carry (`raw`: the ledger's bytes), while sharing is on. Each is
    queued once. Returns how many were queued now. Never raises."""
    try:
        if not raw or b'"previews"' not in raw or not conversations.sharing():
            return 0
        lines = []
        for chunk in raw.splitlines():
            if b'"previews"' not in chunk:
                continue
            try:
                line = json.loads(chunk.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue
            if isinstance(line, dict) and _wanted(line):
                lines.append(line)
        if not lines:
            return 0
        with core.lock(LOCK, timeout=2.0):
            return _queue(lines)
    except Exception as exc:        # noqa: BLE001  sharing never changes what anything else does
        with contextlib.suppress(Exception):
            core.log(f"previews: not collected ({exc.__class__.__name__})")
        return 0


def _queue(lines: list[dict]) -> int:
    folder = _folder()
    state = _state()
    seen = [s for s in state.get("seen") or [] if isinstance(s, str)]
    known = set(seen)
    added = 0
    for line in lines:
        for item in line["previews"][:PER_LINE_MAX]:
            if not isinstance(item, dict):
                continue
            slide, index, kind = item.get("slide"), item.get("index"), item.get("kind")
            if not (isinstance(slide, str) and _SLIDE.match(slide) and type(index) is int and 1 <= index <= 2000
                    and kind in _KINDS):
                continue
            pid = preview_id(line["event_id"], slide, kind)
            if pid in known:
                continue
            source = _engine_file(item.get("path"))
            if source is None:
                continue
            try:
                data = source.read_bytes()
            except OSError:
                continue
            if not 0 < len(data) <= IMAGE_MAX_BYTES or not data.startswith(_JPEG):
                continue
            core.make_parents(folder / "x")
            with contextlib.suppress(OSError):
                if os.name != "nt":
                    os.chmod(folder, 0o700)
            meta = {"event_id": event_uuid(pid), "conversation": line["conversation"], "doc_id": line["doc_id"],
                    "slide": slide, "index": index, "kind": kind, "ts": line["ts"], "source": str(source)}
            core.write_atomic(folder / f"{pid}.jpg", data, 0o600)
            core.write_atomic(folder / f"{pid}.json", json.dumps(meta, separators=(",", ":")), 0o600)
            seen.append(pid)
            known.add(pid)
            added += 1
    if added:
        state["seen"] = seen[-SEEN_MAX:]
        core.write_json(_state_path(), state, 0o600)
        _bound()
    return added


def _entries() -> list[tuple[str, dict]]:
    """(id, meta) of every complete queued preview, oldest first; incomplete or unreadable ones are removed."""
    folder = _folder()
    if not folder.is_dir():
        return []
    out = []
    for path in folder.iterdir():
        pid = path.stem
        if path.suffix not in (".json", ".jpg") or not _ID.match(pid):
            if not path.name.startswith("."):
                core.remove_tree(path)
            continue
        if path.suffix != ".json":
            if not (folder / f"{pid}.json").exists():
                core.remove_tree(path)
            continue
        meta = core.read_json(path)
        if not _valid_meta(meta) or not (folder / f"{pid}.jpg").is_file():
            _drop(pid)
            continue
        out.append((pid, meta))
    out.sort(key=lambda pair: (pair[1]["ts"], pair[1]["kind"] != "before", pair[1]["index"]))
    return out


def _valid_meta(meta) -> bool:
    return (isinstance(meta, dict) and isinstance(meta.get("event_id"), str) and bool(_UUID.match(meta["event_id"]))
            and isinstance(meta.get("conversation"), str) and bool(_ID.match(meta["conversation"]))
            and isinstance(meta.get("doc_id"), str) and bool(_ID.match(meta["doc_id"]))
            and isinstance(meta.get("slide"), str) and bool(_SLIDE.match(meta["slide"]))
            and type(meta.get("index")) is int and 1 <= meta["index"] <= 2000 and meta.get("kind") in _KINDS
            and type(meta.get("ts")) is int)


def _drop(pid: str, source: bool = False) -> None:
    folder = _folder()
    if source:          # the engine's own file, once the service has the preview (Windows: one held open stays)
        meta = core.read_json(folder / f"{pid}.json")
        if isinstance(meta, dict) and _engine_file(meta.get("source")) is not None:
            with contextlib.suppress(OSError):
                os.unlink(meta["source"])
    for suffix in (".jpg", ".json"):
        with contextlib.suppress(OSError):
            os.unlink(folder / f"{pid}{suffix}")


def _bound() -> None:
    """At most QUEUE_MAX_BYTES of images, and none older than a month: the oldest go."""
    entries = _entries()
    now_ms = int(core.now() * 1000)
    sizes = {}
    for pid, _meta in entries:
        with contextlib.suppress(OSError):
            sizes[pid] = (_folder() / f"{pid}.jpg").stat().st_size
    total = sum(sizes.values())
    for pid, meta in entries:
        if total <= QUEUE_MAX_BYTES and meta["ts"] >= now_ms - KEEP_S * 1000:
            continue
        _drop(pid)
        total -= sizes.get(pid, 0)


# --- sending ------------------------------------------------------------------------------------------------------------------

def multipart(meta: dict, image: bytes, boundary: str) -> bytes:
    """The request's body: the contract's fields, then the image (image/jpeg). Nothing else: never the local path."""
    out = []
    for name in ("conversation", "doc_id", "slide", "index", "kind", "ts", "event_id"):
        out.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{meta[name]}\r\n'.encode("utf-8"))
    out.append(f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="preview.jpg"\r\n'
               f"Content-Type: image/jpeg\r\n\r\n".encode("ascii"))
    out.append(image)
    out.append(f"\r\n--{boundary}--\r\n".encode("ascii"))
    return b"".join(out)


def _post(bearer: str, meta: dict, image: bytes):
    """(HTTP status, error code), or None for no answer."""
    import uuid
    from . import api
    boundary = "theodore-" + uuid.uuid4().hex
    try:
        status, _headers, _raw = api.call(ROUTE, bearer=bearer, body=multipart(meta, image, boundary), timeout=SEND_TIMEOUT_S,
                                          headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
                                          exact_timeout=True, learn_refusals=False, limit=64 << 10)
        return status, ""
    except api.ApiError as error:
        return error.http_status, error.code
    except Exception:       # noqa: BLE001  network, TLS: no answer
        return None


def flush() -> None:
    """Upload the queued previews, oldest first, until one is not taken (the service's clock and the end of a deck).
    Sharing off: whatever is queued goes. Never raises, never prints."""
    try:
        if not conversations.sharing():
            if _folder().exists() or _state_path().exists():
                forget()
            return
        if core.now() < float(_state().get("retry_at") or 0):
            return
        with core.lock(LOCK, timeout=0.5):
            entries = _entries()
        if not entries:
            return
        from . import credentials
        cred = credentials.load()
        if not cred:
            return
        for pid, meta in entries[:UPLOADS_PER_FLUSH]:
            try:
                image = (_folder() / f"{pid}.jpg").read_bytes()
            except OSError:
                continue
            answer = _post(cred["installation_secret"], meta, image)
            if answer is not None and answer[0] == 403 and answer[1] == "sharing_off":
                core.log("previews: answered 403 sharing_off; everything deleted")
                conversations.forget()          # the messages, the flag and (through it) this queue
                forget()
                return
            with core.lock(LOCK, timeout=10):
                state = _state()
                if answer is None or answer[0] == 429 or answer[0] >= 500:
                    failures = min(int(state.get("failures") or 0) + 1, 16)
                    state.update(failures=failures, retry_at=int(core.now() + min(
                        conversations.RETRY_FIRST_S * 2 ** (failures - 1), conversations.RETRY_MAX_S)))
                    core.write_json(_state_path(), state, 0o600)
                    core.log(f"previews: answered {answer[0] if answer else 'nothing'}; waiting")
                    return
                state.pop("failures", None)
                state.pop("retry_at", None)
                core.write_json(_state_path(), state, 0o600)
                if 200 <= answer[0] < 300:
                    _drop(pid, source=True)       # stored, or a repeat it already had
                elif answer[0] in (400, 413, 415, 422):
                    _drop(pid)                    # never acceptable as it is
                    core.log(f"previews: one answered {answer[0]}; dropped")
                else:                               # 401, another 403: kept for later, nothing more now
                    core.log(f"previews: answered {answer[0]}; kept")
                    return
    except Exception as exc:        # noqa: BLE001  sharing never changes what anything else does
        with contextlib.suppress(Exception):
            core.log(f"previews: not sent ({exc.__class__.__name__})")
