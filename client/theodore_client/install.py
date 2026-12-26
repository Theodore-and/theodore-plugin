"""What the client keeps on disk: the runtime, the engines, the asset packs and the optional renderer."""

from __future__ import annotations

import contextlib
import copy
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import __version__, account, core, credentials, usage
from .contract import (CHANNEL_MANIFEST_SCHEMA, ENGINE_KEEP_MAX, ENGINE_KEEP_PINNED_DAYS, ENGINE_KEEP_USED_DAYS, ENGINE_REFUSALS,
                       PACK_ORDER, RUNTIME_MANIFEST_SCHEMA, RUNTIME_PARTS, SETUP_FAILED_CAUSES, UPDATE_CHECK_INTERVAL_S,
                       UPDATE_CHECK_TIMEOUT_S)
from .core import IS_WINDOWS, Job, Status, quoted_launcher

# Loaded when first used: an engine command's path needs neither the network nor the archives (core.LazyModule).
api = core.LazyModule(__package__ + ".api")
tarfile = core.LazyModule("tarfile")
zipfile = core.LazyModule("zipfile")
concurrent = core.LazyModule("concurrent.futures")
shutil = core.LazyModule("shutil")
urlparse = core.urlparse

DAY = 86400


# --- archives ------------------------------------------------------------------------------------------------------------

def _safe_target(dest: Path, name: str) -> Path:
    target = (dest / name).resolve()
    if os.path.commonpath([str(dest.resolve()), str(target)]) != str(dest.resolve()):
        raise api.setup_failed("HASH_MISMATCH", f"an archive entry points outside its folder ({name})")
    return target


# Unpacking on Windows with several writers. A computer that scans every new file (Windows Defender, a company's
# endpoint protection) spends a set-up's time on each entry's path check and on creating and closing each file: one
# thread reads the archive in order, and these writers share that work. Only what is plainly safe goes this way: a
# regular file or a directory whose name is relative with no "..", in a folder whose real location is inside the
# target. Anything else (a link, a special file, an odd name, a link met on the way, any error) sends the whole archive
# to tarfile's own "data" extraction with one writer, which decides as it did up to 0.4.15. macOS and Linux always use
# that: their archives hold links, and creating a file costs them little.
UNPACK_WRITERS = min(8, 2 * (os.cpu_count() or 2))
UNPACK_INLINE_BYTES = 8 << 20       # a file this large is streamed by the reading thread, never held whole
UNPACK_PENDING_BYTES = 64 << 20     # what may wait for its writer, in all
_ODD_NAME = re.compile(r'[\\:*?"<>|]|(^|/)\.{1,2}($|/)|^/|//')


class _NotPlain(Exception):
    """An entry the several-writers path does not decide."""


def _file_mode(mode: int | None) -> int | None:
    """tarfile's "data" rule for a regular file: no set-id or sticky bit, group and others never write, nobody
    executes what its owner cannot, and the owner reads and writes."""
    if mode is None:
        return None
    mode &= 0o755
    if not mode & 0o100:
        mode &= ~0o111
    return mode | 0o600


def _write_file(target: str, data: bytes, mode: int | None, mtime: float | None) -> None:
    with open(target, "wb") as out:
        out.write(data)
    _file_attrs(target, mode, mtime)


def _file_attrs(target: str, mode: int | None, mtime: float | None) -> None:
    if mode is not None and not IS_WINDOWS:
        os.chmod(target, mode)
    if mtime is not None:
        os.utime(target, (mtime, mtime))


def _inside(root: str, folder: str, checked: set[str]) -> None:
    """Confirm that the folder is inside root, then make what is missing of it. The nearest part of the path that
    exists already is resolved first: nothing is made beyond a link that leads out of root. `checked` holds the
    folders known to be inside (root itself from the start)."""
    if folder in checked:
        return
    missing = []
    current = folder
    while current not in checked and not os.path.lexists(current):
        missing.append(current)
        current = os.path.dirname(current)
    if current not in checked:
        real = os.path.realpath(current)
        if not os.path.isdir(current) or not (real == root or real.startswith(root + os.sep)):
            raise _NotPlain(current)
        checked.add(current)
    for path in reversed(missing):
        try:
            os.mkdir(path)
        except FileExistsError:             # another writer made it a moment ago
            if os.path.islink(path) or not os.path.isdir(path):
                raise _NotPlain(path) from None
        checked.add(path)


def _plain_entry(root: str, target: str, data: bytes | None, mode: int | None, mtime: float | None, checked: set[str]) -> None:
    if data is None:
        _inside(root, target, checked)
        return
    _inside(root, os.path.dirname(target), checked)
    if os.path.islink(target):
        raise _NotPlain(target)
    _write_file(target, data, mode, mtime)


class _Writers:
    """The entries of one archive, each handled by one of several threads. The first failure of a writer is raised by
    a later call, by drain or at the end of the with block."""

    def __init__(self, workers: int):
        self.pool = concurrent.ThreadPoolExecutor(workers)
        self.pending: list = []
        self.names: set[str] = set()
        self.bytes = 0

    def __enter__(self):
        return self

    def __exit__(self, kind, _exc, _tb):
        try:
            if kind is None:
                self.drain()
        finally:
            self.pool.shutdown(wait=True, cancel_futures=True)
        return False

    def run(self, name: str, size: int, work, *args) -> None:
        if name in self.names:              # the same name twice in one archive: the later entry wins, as in order
            self.drain()
        self.names.add(name)
        self.pending.append(self.pool.submit(work, *args))
        self.bytes += size
        if self.bytes > UNPACK_PENDING_BYTES or len(self.pending) >= 1024:
            self.drain()

    def drain(self) -> None:
        pending, self.pending, self.bytes = self.pending, [], 0
        self.names = set()
        for future in pending:
            future.result()


def _plain_target(root: str, name: str) -> str:
    name = name.rstrip("/")
    if not name or _ODD_NAME.search(name):
        raise _NotPlain(name)
    return os.path.join(root, *name.split("/"))


def _unpack_tar_plain(archive: Path, dest: Path) -> None:
    root = os.path.realpath(dest)
    checked: set[str] = {root}
    with tarfile.open(archive) as tar, _Writers(UNPACK_WRITERS) as writers:
        for member in tar:
            if not (member.isdir() or member.isreg()):
                raise _NotPlain(member.name)
            target = _plain_target(root, member.name)
            if member.isdir():
                writers.run(target, 0, _plain_entry, root, target, None, None, None, checked)
            elif member.size > UNPACK_INLINE_BYTES:
                writers.drain()
                _inside(root, os.path.dirname(target), checked)
                if os.path.islink(target):
                    raise _NotPlain(target)
                with open(target, "wb") as out:
                    shutil.copyfileobj(tar.extractfile(member), out, 1 << 20)
                _file_attrs(target, _file_mode(member.mode), member.mtime)
            else:
                writers.run(target, member.size, _plain_entry, root, target, tar.extractfile(member).read(),
                            _file_mode(member.mode), member.mtime, checked)


def extract_tar(archive: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    try:
        if IS_WINDOWS and hasattr(tarfile, "data_filter"):
            try:
                _unpack_tar_plain(archive, dest)
                return
            except (_NotPlain, OSError, ValueError):
                pass                                        # tarfile's own extraction decides, as up to 0.4.15
        with tarfile.open(archive) as tar:
            if hasattr(tarfile, "data_filter"):
                tar.extractall(dest, filter="data")
            else:  # older Python: the same checks by hand
                for member in tar.getmembers():
                    _safe_target(dest, member.name)
                    if member.issym() or member.islnk():
                        _safe_target(dest, os.path.join(os.path.dirname(member.name), member.linkname))
                tar.extractall(dest)
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise api.setup_failed("DISK", f"could not unpack {archive.name}: {exc}") from None


def _unpack_zip_plain(archive: Path, dest: Path) -> None:
    root = os.path.realpath(dest)
    checked: set[str] = {root}
    with zipfile.ZipFile(archive) as bundle, _Writers(UNPACK_WRITERS) as writers:
        for info in bundle.infolist():
            target = _plain_target(root, info.filename)
            if info.is_dir():
                writers.run(target, 0, _plain_entry, root, target, None, None, None, checked)
            elif info.file_size > UNPACK_INLINE_BYTES:
                writers.drain()
                _inside(root, os.path.dirname(target), checked)
                if os.path.islink(target):
                    raise _NotPlain(target)
                with bundle.open(info) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out, 1 << 20)
            else:
                writers.run(target, info.file_size, _plain_entry, root, target, bundle.read(info), None, None, checked)


def extract_zip(archive: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    try:
        if IS_WINDOWS:
            try:
                _unpack_zip_plain(archive, dest)
                return
            except (_NotPlain, OSError, ValueError):
                pass                                        # one writer and the full check per entry, as up to 0.4.15
        with zipfile.ZipFile(archive) as bundle:
            for info in bundle.infolist():
                target = _safe_target(dest, info.filename)
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with bundle.open(info) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out, 1 << 20)
                mode = (info.external_attr >> 16) & 0o777
                if mode and not IS_WINDOWS:
                    os.chmod(target, mode | 0o600)
    except (zipfile.BadZipFile, OSError) as exc:
        raise api.setup_failed("DISK", f"could not unpack {archive.name}: {exc}") from None


def _hoist(root: Path, marker: str) -> None:
    """If the archive wrapped everything in one top-level folder, lift its content up so `marker` sits at root."""
    if (root / marker).exists():
        return
    children = [c for c in root.iterdir() if not c.name.startswith(".")]
    if len(children) == 1 and children[0].is_dir() and (children[0] / marker).exists():
        inner = children[0]
        for item in list(inner.iterdir()):
            os.rename(item, root / item.name)
        inner.rmdir()


# --- runtime -------------------------------------------------------------------------------------------------------------

def runtime_ready(runtime_id: str | None = None) -> bool:
    base = core.home().runtime_dir(runtime_id)
    return bool(base) and (base / ".ready").exists()


def _finalize_runtime(base: Path, manifest: dict) -> None:
    bin_dir = base / "bin"
    bin_dir.mkdir(exist_ok=True)
    if IS_WINDOWS:
        source, link = base / "node" / "node.exe", bin_dir / "node.exe"
        if source.exists() and not link.exists():
            try:
                os.link(source, link)
            except OSError:
                shutil.copy2(source, link)
    else:
        link = bin_dir / "node"
        if link.is_symlink() or link.exists():
            link.unlink()
        os.symlink("../node/bin/node", link)
    core.write_json(base / "MANIFEST.json", manifest)
    core.write_json(base / ".ready", {"runtime_id": manifest["runtime_id"], "at": int(time.time())})


def fetch_runtime_manifest(runtime_id: str | None = None, timeout: float = 20.0) -> dict:
    """The signed runtime manifest for this platform: of `runtime_id`, or of the current release when None."""
    system, arch = core.platform_arch()
    try:
        envelope = api.call_json("runtime_manifest", query={"platform": system, "arch": arch, "runtime_id": runtime_id}, timeout=timeout)
    except api.ApiError as error:
        raise api.status_from(error, "runtime manifest") from None
    except api.NetworkError as error:
        raise api.setup_network_failed(error, "the runtime list could not be fetched") from None
    manifest = account.verify_signed(envelope, "runtime manifest", RUNTIME_MANIFEST_SCHEMA)
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$", str(manifest.get("runtime_id") or "")):
        raise core.internal("the runtime manifest names a runtime id that cannot be a folder name.")
    # No replay check here: a runtime id names a fixed set of parts (a new set gets a new id), so an older document
    # for the same id names the same files; which runtime and client to use comes from the channel manifest.
    return manifest


def _is_link(path: Path) -> bool:
    return path.is_symlink() or bool(getattr(os.path, "isjunction", lambda _p: False)(path))


def _same_runtime_installed(signature: list, skip: Path) -> Path | None:
    """A complete runtime folder holding exactly these four parts (a runtime id that differs only in its client)."""
    root = core.home().runtime
    for other in root.iterdir() if root.exists() else []:
        if other == skip or _is_link(other) or not (other / ".ready").exists():
            continue
        if [core.read_text(other / ".parts" / n) for n in RUNTIME_PARTS] == signature:
            return other
    return None


def install_runtime(job: Job | None = None, timeout: float = 20.0, runtime_id: str | None = None) -> str:
    """Fetch the signed runtime manifest and install every missing part. Returns the runtime id.

    The id is the server's name for a set of parts. Two ids with the same Python, wheels, Node and node_modules
    (they differ only in the client) share one folder on disk: the second is a link to the first, and nothing is
    downloaded twice. A stage-1 Python already on disk is copied, not downloaded again.
    """
    home = core.home()
    home.ensure()
    home.runtime.mkdir(parents=True, exist_ok=True)
    manifest = fetch_runtime_manifest(runtime_id, timeout)
    rid = str(manifest["runtime_id"])
    base = home.runtime / rid
    with core.lock("runtime"):
        if not (base / ".ready").exists():
            parts = {p["part"]: p for p in manifest.get("parts", [])}
            missing = [n for n in RUNTIME_PARTS if n not in parts]
            if missing:
                raise core.internal(f"the runtime manifest lacks parts: {', '.join(missing)}.")
            twin = _same_runtime_installed([parts[n]["sha256"] for n in RUNTIME_PARTS], base)
            running_here = base.exists() and base.resolve() in Path(sys.executable).resolve().parents
            if twin is not None and not running_here:
                core.remove_tree(base)
                core.link_dir(base, twin)
            total = sum(int(parts[n].get("size") or 0) for n in RUNTIME_PARTS) or 1
            done = 0
            for name in RUNTIME_PARTS if not (base / ".ready").exists() else ():
                part = parts[name]
                marker = base / ".parts" / name
                if name == "python" and core.read_text(marker) != part["sha256"]:
                    for donor in home.runtime.iterdir():        # a clean Python from stage 1 under another id
                        if donor != base and not _is_link(donor) and core.read_text(donor / ".parts" / "python") == part["sha256"] \
                                and not (donor / ".parts" / "wheels").exists() and (donor / "python").is_dir():
                            core.remove_tree(base / "python")
                            shutil.copytree(donor / "python", base / "python", symlinks=True)
                            core.write_atomic(marker, part["sha256"] + "\n", 0o644)
                            break
                if core.read_text(marker) != part["sha256"]:
                    if job:
                        job.progress(f"downloading {name}", done * 100.0 / total)
                    archive = home.staging / (Path(urlparse(part["url"]).path).name or f"runtime-{rid}-{name}.tar")
                    size = int(part.get("size") or 0)
                    try:
                        api.download(part["url"], archive, sha256=part["sha256"], size=size or None, redirects=False, resume=True,
                                     progress=(lambda pct, d=done, s=size: job.progress(f"downloading {name}", (d + s * pct / 100.0) * 100.0 / total)) if job else None)
                    except api.NetworkError as error:
                        raise api.setup_network_failed(error, f"the runtime part {name} could not be downloaded") from None
                    except api.ApiError as error:
                        raise api.setup_failed("NETWORK", f"the runtime part {name} could not be downloaded (HTTP {error.http_status})") from None
                    if job:
                        job.progress(f"unpacking {name}")
                    extract_tar(archive, base)
                    core.write_atomic(marker, part["sha256"] + "\n", 0o644)
                    core.remove_tree(archive)
                done += int(part.get("size") or 0)
            if not (base / ".ready").exists():
                _finalize_runtime(base, manifest)
        if core.read_text(home.runtime / "current.txt") != rid:
            core.write_atomic(home.runtime / "current.txt", rid, 0o644)  # no newline: cmd reads it with set /p
    return rid


def setup_status() -> Status:
    """SETUP_IN_PROGRESS (or SETUP_FAILED) describing the background setup job; starts the job if none is running."""
    job = Job("setup")
    state = job.read()
    failed = state.get("failed")
    if failed and not job.alive():
        job.clear()
        if failed.get("cause") in SETUP_FAILED_CAUSES:
            return api.setup_failed(failed["cause"], failed.get("detail", "setup failed"))
        if failed.get("cause") == "RETRY":
            return Status("RETRY", failed.get("detail") or "Theodore's setup was interrupted.", "run the same command again.",
                          "Theodore's setup was interrupted. Please try again.")
        return core.internal(f"setup failed: {failed.get('detail', 'unknown error')}")
    if not job.alive():
        job.spawn(["setup", "--job"])
        state = job.read()
    percent = int(state.get("percent") or 0)
    return Status("SETUP_IN_PROGRESS",
                  f"Theodore is still setting up its runtime on this computer ({state.get('phase', 'starting')}, {percent}%).",
                  "run the same command again in 20 seconds. Do not use another slide tool meanwhile.",
                  "Theodore is finishing its first-time setup. This takes a few minutes; I will continue when it is ready.")


def setup_diagnosis() -> Status | None:
    """Report an engine download diagnosis after the runtime is already ready."""
    job = Job("setup")
    failed = job.read().get("failed") or {}
    cause = failed.get("cause")
    if cause in ("WEB_FILTER", "TLS_INTERCEPT") and not job.alive() and not current_engine():
        return api.setup_failed(cause, failed["detail"])
    return None


def retry_setup_diagnosis() -> None:
    if setup_diagnosis():
        with core.lock("setup-retry"):
            if setup_diagnosis():
                Job("setup").spawn(["setup", "--job"])


def require_runtime(wait: float = 0.0) -> str:
    """The id of a complete runtime, or raise SETUP_IN_PROGRESS / SETUP_FAILED."""
    rid = read_text_by_stat(core.home().runtime / "current.txt")
    if rid and runtime_ready(rid):
        return rid
    status = setup_status()
    if status.name == "SETUP_IN_PROGRESS" and wait > 0:
        Job("setup").wait(wait)
        rid = core.read_text(core.home().runtime / "current.txt")
        if rid and runtime_ready(rid):
            return rid
        status = setup_status()
    raise status


# --- engines -------------------------------------------------------------------------------------------------------------

# --- small state files read on every command (a resident service reads them per call) ----------------------------------

# A file whose stat (size, mtime_ns, file id) is the one seen at its last read is not read again: the service answers 15
# designers' commands at once, and each reads these files on its way (rig 1: admission 18-52 ms in a burst). A file is
# kept only once it is older than RACY_S at its read, so a rewrite within the same clock tick that kept its size is never
# mistaken for the same bytes (the store's racy rule), and a change made by another process is seen at the next call.
RACY_S = 2.0
_BY_STAT: dict[str, tuple[tuple, object]] = {}
_BY_STAT_LOCK = threading.Lock()


def _stamp(path: Path) -> tuple | None:
    try:
        info = os.stat(path)
    except OSError:
        return None
    return (info.st_size, info.st_mtime_ns, getattr(info, "st_ino", 0), getattr(info, "st_dev", 0))


def _by_stat(path: Path, read):
    """`read(path)` answered from memory while the file's stat is the one of a read past the racy window."""
    key = str(path)
    stamp = _stamp(path)
    if stamp is not None:
        with _BY_STAT_LOCK:
            kept = _BY_STAT.get(key)
        if kept is not None and kept[0] == stamp:
            return copy.deepcopy(kept[1])
    value = read(path)
    if stamp is not None and time.time() - stamp[1] / 1e9 >= RACY_S and _stamp(path) == stamp:
        with _BY_STAT_LOCK:
            _BY_STAT[key] = (stamp, copy.deepcopy(value))
    else:
        with _BY_STAT_LOCK:
            _BY_STAT.pop(key, None)
    return value


def read_json_by_stat(path: Path) -> dict:
    """core.read_json for a state file read on every command; a copy, so a caller may change what it gets."""
    return _by_stat(path, core.read_json)


def read_text_by_stat(path: Path) -> str:
    return _by_stat(path, core.read_text)


def engines_state() -> dict:
    return read_json_by_stat(core.home().engines / "current.json")


def update_state() -> dict:
    return read_json_by_stat(core.home().state / "update.json")


# One lock for everything that decides which engine is current: accepting a signed document (the replay times), the
# update state (pending download, floor, restrictions), activating an engine and the reset. Whoever holds it reads
# the state afresh; whoever cannot have it within the bound gets RETRY and writes nothing.
UPDATE_LOCK = "update-state"
UPDATE_LOCK_TIMEOUT_S = 60.0


def update_lock():
    return core.lock(UPDATE_LOCK, timeout=UPDATE_LOCK_TIMEOUT_S)


def save_update_state(**fields) -> None:
    with update_lock():
        state = update_state()
        state.update(fields)
        core.write_json(core.home().state / "update.json", state)


def note_heartbeat() -> bool:
    """Record the heartbeat's time before sending it, when the state permits writes."""
    return _save_check_state(last_heartbeat=int(core.now()))


def nudge_update(version: str | None = None) -> bool:
    """The channel moved (a licence answer or a guide answer says so): the update check is due now, not at the next
    six-hour tick. Marks it for the service's clock (`nudge_pending`); once per version, so a failing update is not
    retried by every later answer. True when this call marked it."""
    key = str(version or "required").split("+")[0]
    with update_lock():
        state = update_state()
        if state.get("nudged") == key:
            return False
        state.update(last_check=0, last_attempt=0, nudged=key, nudge_pending=True)
        core.write_json(core.home().state / "update.json", state)
    return True


def pins() -> dict:
    return read_json_by_stat(core.home().state / "pins.json")


def engine_dirs() -> dict:
    """engines/dirs.json: version -> folder name, for a version whose build was replaced (the compiled build of a
    version first installed from source). Without an entry the folder is engines/<version>."""
    return core.read_json(core.home().engines / "dirs.json")


def engine_dir(version: str) -> Path:
    return core.home().engines / str(engine_dirs().get(version) or version)


def installed_versions() -> list[str]:
    root = core.home().engines
    found = {core.read_json(c / ".theodore-engine.json").get("version") for c in (root.iterdir() if root.exists() else []) if c.is_dir()}
    return sorted(v for v in found if v and engine_installed(v))


def engine_installed(version: str) -> bool:
    return bool(version) and (engine_dir(version) / ".theodore-engine.json").exists()


def current_engine() -> str | None:
    version = engines_state().get("version")
    return version if version and engine_installed(version) else None


def engine_python(directory: Path) -> Path:
    """The interpreter an engine runs on: its runtime's own Python. The venv beside the engine adds nothing (made with
    --system-site-packages, nothing installed into it), and on Windows its python.exe is a redirector that starts the
    runtime's python.exe as a second process (45 to 50 ms a command on the Windows test machine). The runtime is the
    one the engine was installed for (.theodore-engine.json), else the one its venv names (pyvenv.cfg); the venv's own
    interpreter only when neither is on disk."""
    venv = directory / ".venv" / ("Scripts/python.exe" if IS_WINDOWS else "bin/python")
    runtime_id = str(core.read_json(directory / ".theodore-engine.json").get("runtime_id") or "")
    if runtime_id and re.fullmatch(r"[A-Za-z0-9._-]{1,64}", runtime_id) and runtime_id not in (".", ".."):
        base = core.home().runtime_python(runtime_id)
        if base is not None and base.is_file():
            return base
    try:
        for line in (directory / ".venv" / "pyvenv.cfg").read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            if key.strip() == "home" and value.strip():
                base = Path(value.strip()) / ("python.exe" if IS_WINDOWS else "python3")
                if base.is_file():
                    return base
    except OSError:
        pass
    return venv


def engine_env(directory: Path) -> dict:
    env = dict(os.environ)
    env["PATH"] = str(directory / ".runtime" / "bin") + os.pathsep + env.get("PATH", "")
    env["THEODORE_HOME"] = str(core.home().root)
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    # The engine's text streams in UTF-8 on every platform, as on macOS: on Windows a pipe otherwise gets the ANSI code
    # page, the engine's lines then differ in encoding from the client's around them, and a letter outside it fails.
    env["PYTHONIOENCODING"] = "utf-8"
    usage.engine_env(env)       # the usage ledger's path, only while the last licence refresh said usage_enabled: true
    from . import conversations
    conversations.engine_env(env)   # THEODORE_HOST and THEODORE_CONVERSATION: this command's, never inherited ones
    return env


def fetch_channel_manifest(timeout: float = 20.0, *, record: bool = True) -> dict:
    cred = credentials.load()
    if not cred:
        raise api.sign_in_required()
    system, arch = core.platform_arch()
    query = {"platform": system, "arch": arch}      # the channel is the account's, decided by the server
    envelope = api.call_json("releases_manifest", bearer=cred["installation_secret"], query=query, timeout=timeout)
    if not isinstance(envelope, dict):
        raise api.setup_failed("HASH_MISMATCH", "the release manifest is not a signed document")
    manifest = account.verify_signed(envelope, "release manifest", CHANNEL_MANIFEST_SCHEMA)
    if record:
        accept_fresh("channel", manifest, "release manifest")
    return manifest


def _prepare_engine(directory: Path, runtime_id: str) -> None:
    home = core.home()
    runtime = home.runtime / runtime_id
    python = home.runtime_python(runtime_id)
    try:
        done = subprocess.run([str(python), "-I", "-m", "venv", "--system-site-packages", "--without-pip", str(directory / ".venv")],
                              capture_output=True, stdin=subprocess.DEVNULL, timeout=300,
                              creationflags=core.CREATE_NO_WINDOW if IS_WINDOWS else 0)
    except subprocess.TimeoutExpired:
        raise EngineError("could not create the engine's Python environment: it did not finish within 300 s") from None
    if done.returncode != 0:
        raise EngineError(f"could not create the engine's Python environment: {core.child_text(done.stderr or done.stdout).strip()[:200]}")
    try:        # a link that leads nowhere is the engine's failure: recorded and cleaned up as one (stage_engine)
        core.link_dir(directory / "node_modules", runtime / "node_modules")
        core.link_dir(directory / ".runtime" / "bin", runtime / "bin")
        home.packs.mkdir(parents=True, exist_ok=True)
        core.link_dir(directory / "skills" / "pptx-asset-packs", home.packs, relative="../../../packs")
    except core.LinkError as exc:
        raise EngineError(f"the engine could not be linked to its runtime: {exc}") from None


class EngineError(Exception):
    pass


class EngineInterrupted(Status):
    def __init__(self, returncode: int):
        super().__init__("RETRY", f"Windows interrupted the engine's self-test (exit {returncode}).",
                         "run the same command again.", "Windows interrupted a Theodore update. Please try again.")


# Beside an installed engine: the verbs its usage line lists (`pptx --help`, read by the self-test at install).
ENGINE_VERBS_FILE = ".theodore-verbs.json"
_USAGE_CHOICES = re.compile(r"\{([a-z][a-z0-9_-]*(?:,[a-z][a-z0-9_-]*)+)\}")


def usage_verbs(text: str) -> list[str]:
    """The subcommands an argparse usage line lists ({start,apply,...}); empty when there is none."""
    found = _USAGE_CHOICES.search(text or "")
    return found.group(1).split(",") if found else []


def _self_test(directory: Path, runtime_id: str) -> None:
    script = directory / "skills" / "pptx" / "scripts" / "pptx.py"
    if not script.is_file():
        raise EngineError("the engine archive has no skills/pptx/scripts/pptx.py")
    flags = core.CREATE_NO_WINDOW if IS_WINDOWS else 0
    try:
        done = subprocess.run([str(engine_python(directory)), str(script), "--help"], env=engine_env(directory),
                              capture_output=True, timeout=180, cwd=str(directory), creationflags=flags)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise EngineError(f"the engine did not start: {exc}") from None
    # STATUS_CONTROL_C_EXIT and STATUS_DLL_INIT_FAILED, in signed or unsigned form.
    if IS_WINDOWS and (done.returncode & 0xFFFFFFFF) in (0xC000013A, 0xC0000142):
        raise EngineInterrupted(done.returncode)
    if done.returncode in (1, LICENCE_EXIT):     # the licence, not the engine: answered as a command's refusal is
        refusal = refusal_in_output(done.stdout, done.returncode)
        if refusal is not None:
            raise refusal
    if done.returncode != 0:
        raise EngineError(f"the engine's self-test exited {done.returncode}: {core.child_text(done.stderr or done.stdout).strip()[-200:]}")
    verbs = usage_verbs(core.child_text(done.stdout))
    if verbs:           # what a chat may run is the engine's own list (chatbuild.engine_verbs), read without a start
        with contextlib.suppress(OSError):
            core.write_json(directory / ENGINE_VERBS_FILE, {"verbs": verbs})
    package = core.read_json(directory / "package.json")
    for name in (package.get("dependencies") or {}):
        if not (directory / "node_modules" / name / "package.json").is_file():
            own = core.home().runtime / runtime_id / "node_modules"
            if (own / name / "package.json").is_file():     # the runtime has it: the engine's link does not lead there
                raise EngineError(f"the engine's link to the runtime {runtime_id} does not resolve: the Node module {name} is in "
                                  f"{own} but not reachable through {directory / 'node_modules'}")
            raise EngineError(f"the runtime {runtime_id} lacks the Node module {name}")
    node = core.home().runtime / runtime_id / "bin" / ("node.exe" if IS_WINDOWS else "node")
    try:
        if subprocess.run([str(node), "--version"], capture_output=True, timeout=60, creationflags=flags).returncode != 0:
            raise EngineError("the runtime's Node did not start")
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise EngineError(f"the runtime's Node did not start: {exc}") from None


# --- the first start, at install ---------------------------------------------------------------------------------------
#
# What only a first start pays is paid when an engine is installed, not by the first command ever. The runtime's Python
# files come as source (the standard library as its publisher ships it, the packages installed without compiling), and
# the interpreter compiles each on its first import and keeps the result beside it: on rig 9 (2 processors) the first
# worker after an install was ready after 10.8 s, later ones after 2.9 to 5.5 s. So after an engine's self-test the
# client starts it once exactly as the service starts its workers (`engine.py serve`, contract C2, the runtime's own
# interpreter with -I, so no PYTHONDONTWRITEBYTECODE of the user's applies), with its input closed: the worker loads
# what every worker loads before `ready`, finds no service and ends by itself, having started nothing else. The
# compiled files are the interpreter's own, beside their sources in the runtime's folder (Theodore's home, the user's
# own folder, the same real files for a process inside or outside an app's package), where every later worker reads
# them. Nothing is listed here and nothing else is stored. At low priority: an engine update's first start yields to
# the session it runs beside. It never fails an install: an engine that does not start as a worker still runs one-shot.
FIRST_START_WAIT_S = 180.0
_BELOW_NORMAL_PRIORITY = 0x00004000     # Windows BELOW_NORMAL_PRIORITY_CLASS


def _worker_frames(raw: bytes) -> list[dict]:
    """The C2 frames in a worker's output: a 4-byte little-endian length, then that many bytes of JSON, each."""
    frames, at = [], 0
    while at + 4 <= len(raw):
        size = int.from_bytes(raw[at:at + 4], "little")
        body = raw[at + 4:at + 4 + size]
        if len(body) < size:
            break
        at += 4 + size
        with contextlib.suppress(ValueError):
            frame = json.loads(body.decode("utf-8"))
            if isinstance(frame, dict):
                frames.append(frame)
    return frames


def first_start(directory: Path, runtime_id: str | None = None, label: str | None = None) -> dict:
    """Start the engine in `directory` once as a worker and wait for it to end (see above). Returns what happened, for
    the log and the tests: {"said": "ready" | "fatal" | "nothing" | "not started", "ms": the whole start, ...}."""
    began = time.monotonic()
    result: dict = {"said": "not started"}
    name = label or directory.name
    try:
        script = directory / "skills" / "pptx" / "scripts" / "engine.py"
        python = core.home().runtime_python(runtime_id)
        if not script.is_file() or python is None or not python.is_file():
            return result           # an engine with no worker, or no runtime of ours: nothing to start
        env = engine_env(directory)
        env["THEODORE_RESIDENT"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        flags = {"creationflags": core.CREATE_NO_WINDOW | _BELOW_NORMAL_PRIORITY} if IS_WINDOWS else {}
        process = subprocess.Popen([str(python), "-I", str(script), "serve", "--protocol", "1"], stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, cwd=str(directory), **flags)
        if not IS_WINDOWS:
            with contextlib.suppress(OSError):
                os.setpriority(os.PRIO_PROCESS, process.pid, 10)
        try:
            out, _ = process.communicate(timeout=FIRST_START_WAIT_S)
        except subprocess.TimeoutExpired:
            process.kill()
            out, _ = process.communicate()
            result["stopped"] = True
        frame = next((f for f in _worker_frames(out or b"") if f.get("t") in ("ready", "fatal")), {})
        result.update(said=str(frame.get("t") or "nothing"), exit=process.returncode)
        if frame.get("t") == "ready":
            result["ready_ms"] = frame.get("warm_ms")
        elif frame.get("t") == "fatal":
            result["code"] = frame.get("code")
    except Exception as exc:  # noqa: BLE001  a head start only: never an install's failure
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        result["ms"] = int((time.monotonic() - began) * 1000)
        if result["said"] != "not started" or "error" in result:
            detail = {"ready": f"ready (its own start {result.get('ready_ms')} ms)", "fatal": f"fatal {result.get('code')}",
                      "nothing": "no answer"}.get(result["said"], "not started")
            core.log(f"engine {name}: started once as a worker at its install, {result['ms']} ms: {detail}"
                     f"{'; stopped after ' + str(int(FIRST_START_WAIT_S)) + ' s' if result.get('stopped') else ''}"
                     f"{'; ' + result['error'] if result.get('error') else ''}")
    return result


def compile_client(folder: Path | None = None) -> int:
    """This client's own Python files (or those under `folder`) compiled where one is not yet: the service's modules
    are first loaded by the first command ever. Returns how many were compiled; never fails."""
    done = 0
    with contextlib.suppress(Exception):
        import importlib.util
        import py_compile
        for source in sorted((folder or Path(__file__).resolve().parent).rglob("*.py")):
            with contextlib.suppress(Exception):
                compiled = importlib.util.cache_from_source(str(source))
                if os.path.exists(compiled):
                    continue
                if py_compile.compile(str(source), cfile=compiled, doraise=False, quiet=2):
                    done += 1
    return done


ENGINE_KINDS = ("engine-native", "engine-source")


def engine_artifact(manifest: dict) -> dict:
    """The one place that decides which engine artifact this computer takes from a channel manifest.

    The manifest is asked for with this platform and architecture, and the server puts exactly one artifact in it:
    the compiled build (`engine-native`) for this platform when it has passed parity, otherwise the source build
    (`engine-source`, one archive for every platform) when source builds are allowed. Both unpack to the same
    layout and are started the same way, as a child process. Anything else is refused.
    """
    entry = manifest.get("engine") or {}
    system, arch = core.platform_arch()
    if entry.get("kind") not in ENGINE_KINDS or not entry.get("version") or not entry.get("sha256"):
        raise Status("UPDATE_REQUIRED", f"the release manifest offers no engine this client can install for {system}-{arch} "
                                        f"(kind {entry.get('kind')!r}).",
                     f"run {quoted_launcher()} update --apply once; if it repeats, tell the user Theodore has no build for this computer yet.",
                     "Theodore has no engine build for this computer in the current release yet.")
    if entry["kind"] == "engine-native" and (manifest.get("platform"), manifest.get("arch")) != (system, arch):
        raise api.setup_failed("HASH_MISMATCH", "the release manifest offers a compiled engine for another platform")
    return entry


# A command the assistant waits for gives up on the engine lock after this long, with RETRY (a background download may
# hold it for many minutes on a slow link); the background jobs wait for it as long as core.lock allows.
ENGINE_LOCK_WAIT_S = 25.0


def stage_engine(entry: dict, job: Job | None = None, lock_timeout: float = 600.0) -> str:
    """Download, verify, unpack and self-test the engine named by a manifest entry. Does not make it current."""
    version = str(entry["version"])
    home = core.home()
    with core.lock("update", timeout=lock_timeout):
        target = engine_dir(version)
        if core.read_json(target / ".theodore-engine.json").get("sha256") == entry["sha256"]:
            return version
        home.engines.mkdir(parents=True, exist_ok=True)
        for child in home.engines.iterdir():       # this exact build is already on disk (B, then C, then B again)
            record = core.read_json(child / ".theodore-engine.json")
            if child.is_dir() and not child.name.endswith(".partial") and record.get("version") == version and record.get("sha256") == entry["sha256"]:
                with core.lock("current"):
                    dirs = engine_dirs()
                    if child.name == version:
                        dirs.pop(version, None)
                    else:
                        dirs[version] = child.name
                    core.write_json(home.engines / "dirs.json", dirs)
                return version
        runtime_id = str(entry.get("runtime_id") or core.read_text(home.runtime / "current.txt"))
        if not runtime_ready(runtime_id):
            got = install_runtime(job, runtime_id=runtime_id)
            if got != runtime_id:
                raise Status("RETRY", f"engine {version} needs runtime {runtime_id}, which is not published for this platform yet.",
                             "run the same command again in 10 minutes.", "A Theodore update is still being published. I will keep using the current version.")
        cred = credentials.load()
        if not cred:
            raise api.sign_in_required()
        system, arch = core.platform_arch()
        archive = home.staging / f"engine-{version}.zip"
        verified = False
        with contextlib.suppress(OSError):
            verified = archive.is_file() and core.sha256_file(archive) == entry["sha256"]
        try:
            if not verified:
                if job:
                    job.progress(f"downloading engine {version}", 0)
                api.download(api.url_for("release_engine", {"platform": system, "arch": arch}, version=version), archive,
                             sha256=entry["sha256"], bearer=cred["installation_secret"], size=int(entry.get("size") or 0) or None,
                             redirects=False, resume=True,
                             progress=(lambda pct: job.progress(f"downloading engine {version}", pct)) if job else None)
        except api.ApiError as error:
            raise api.status_from(error, f"engine {version} download") from None
        except api.NetworkError as error:
            raise api.offline(error, f"engine {version} could not be downloaded") from None
        partial = home.engines / f"{version}@{str(entry['sha256'])[:12]}.partial"
        core.remove_tree(partial)
        try:
            extract_zip(archive, partial)
            _hoist(partial, "package.json")
            _prepare_engine(partial, runtime_id)
            try:
                _self_test(partial, runtime_id)
            except EngineInterrupted as exc:
                if job is None:
                    raise
                core.log(f"engine {version}: {exc} Retrying the self-test once.")
                job.progress(f"retrying engine {version} self-test")
                _self_test(partial, runtime_id)
            first_start(partial, runtime_id, label=version)
        except Status:      # interrupted, or a refused licence: not a fault of this engine, never marked failed
            core.remove_tree(partial)
            raise
        except EngineError as exc:
            core.remove_tree(partial)
            core.remove_tree(archive)
            save_update_state(failed={"version": version, "reason": str(exc), "at": int(core.now())})
            core.log(f"engine {version} rejected: {exc}")
            raise
        core.write_json(partial / ".theodore-engine.json", {"version": version, "sha256": entry["sha256"], "runtime_id": runtime_id,
                                                              "kind": entry.get("kind"), "installed_at": int(core.now())})
        if target.exists():
            # The same version in another build (source, then compiled): installed beside it under a new name and the
            # pointer moves. The old folder may be in use by a running build; it is collected once unused for a day.
            final = home.engines / f"{version}@{str(entry['sha256'])[:12]}"
            while final.exists():               # never replace a folder: it may be the one a running build uses
                final = final.with_name(final.name + "x")
            os.rename(partial, final)
            with core.lock("current"):
                dirs = engine_dirs()
                dirs[version] = final.name
                core.write_json(home.engines / "dirs.json", dirs)
        else:
            os.rename(partial, target)
        core.remove_tree(archive)
    return version


def activate_engine(version: str) -> None:
    with core.lock("current"):
        state = engines_state()
        old = state.get("version")
        if old == version:
            return
        core.write_json(core.home().engines / "current.json", {"version": version, "previous": old if old and engine_installed(old) else state.get("previous")})
    collect_garbage()
    from . import front
    front.refresh()             # launch.json names the engine now current


def touch_used(version: str) -> None:
    marker = engine_dir(version) / ".last-used"
    try:
        if not marker.exists() or time.time() - marker.stat().st_mtime > 3600:
            marker.write_text(str(int(time.time())))
    except OSError:
        pass


SUPERSEDED_KEEP_S = DAY


def collect_garbage() -> list[str]:
    """Keep current, previous, and every engine a workspace pinned to it used within the pin window (30 days): a deck
    in progress never needs a download for its next command. Engines no such workspace needs are kept while used
    within 14 days, up to four engines in all. A folder replaced by another build of its version goes once unused for
    a day. Returns what was removed."""
    home, state, now = core.home(), engines_state(), core.now()
    keep_always = {v for v in (state.get("version"), state.get("previous"), pins().get("engine")) if v}
    pinned = {}
    for record in (pins().get("workspaces") or {}).values():
        pinned[record.get("version")] = max(pinned.get(record.get("version"), 0), float(record.get("at") or 0))
    keep_always |= {v for v, at in pinned.items() if v and now - at < ENGINE_KEEP_PINNED_DAYS * DAY}
    candidates, removed = [], []
    for child in home.engines.iterdir() if home.engines.exists() else []:
        if not child.is_dir() or child.name.endswith(".partial") or not (child / ".theodore-engine.json").exists():
            continue
        version = str(core.read_json(child / ".theodore-engine.json").get("version") or child.name)
        used = (child / ".last-used").stat().st_mtime if (child / ".last-used").exists() else core.read_json(child / ".theodore-engine.json").get("installed_at", 0)
        if engine_dir(version) != child:              # superseded by another build of the same version
            if now - float(used) > SUPERSEDED_KEEP_S:
                core.remove_tree(child)
                removed.append(child.name)
            continue
        recent = now - float(used) < ENGINE_KEEP_USED_DAYS * DAY
        candidates.append((version in keep_always, recent, float(used), child))
    candidates.sort(key=lambda c: (c[0], c[1], c[2]), reverse=True)
    for index, (always, recent, _used, child) in enumerate(candidates):
        if always or (recent and index < ENGINE_KEEP_MAX):
            continue
        core.remove_tree(child)
        removed.append(child.name)
    survivors = [c for c in home.engines.iterdir() if c.is_dir() and (c / ".theodore-engine.json").exists()] if home.engines.exists() else []
    referenced = {core.read_json(c / ".theodore-engine.json").get("runtime_id") for c in survivors}
    referenced.add(core.read_text(home.runtime / "current.txt"))
    referenced.discard(None)
    in_use = {(home.runtime / name).resolve() for name in referenced if name}      # a linked id keeps its target alive
    running = Path(sys.executable).resolve()
    children = sorted(home.runtime.iterdir(), key=lambda c: not _is_link(c)) if home.runtime.exists() else []
    for child in children:                                                          # links first, then real folders
        if not child.is_dir() or child.name in referenced:
            continue
        if _is_link(child):
            if IS_WINDOWS:
                os.rmdir(child)
            else:
                child.unlink()
            removed.append(f"runtime {child.name}")
        elif child.resolve() not in in_use and child.resolve() not in running.parents:
            core.remove_tree(child)
            removed.append(f"runtime {child.name}")
    return removed


def rollback() -> Status:
    with core.lock("current"):
        state = engines_state()
        current, previous = state.get("version"), state.get("previous")
        if not previous or not engine_installed(previous):
            return Status("OK", f"there is no earlier engine version on this computer to go back to; nothing changed, engine {current or 'none'} stays in use.",
                          "nothing to do; continue with the current version.",
                          "There is no earlier Theodore version on this computer to go back to, so nothing changed.")
        core.write_json(core.home().engines / "current.json", {"version": previous, "previous": current})
    save_update_state(held=current)
    return Status("OK", f"engine {previous} is current again; {current} is held back until a newer version is published.",
                  f"run {quoted_launcher()} guide pptx again before continuing, because the instructions belong to the engine version.",
                  f"Theodore went back to version {previous}.")


def _manifest_time(value) -> float:
    """A manifest's server_time (ISO 8601 in UTC, with milliseconds) as epoch seconds, fraction kept: two documents
    signed within the same second still have an order. Parsed as UTC whatever the computer's time zone."""
    import calendar
    text = str(value or "")
    match = re.match(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(\.\d+)?Z?$", text)
    if not match:
        return 0.0
    try:
        whole = calendar.timegm(time.strptime(match.group(1), "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, OverflowError):
        return 0.0
    return whole + float(match.group(2) or 0)


FUTURE_LIMIT_S = 86400


class StaleDocument(Exception):
    """A signed document this computer must not apply: older than the newest of its kind already applied (a replay),
    or dated more than a day ahead of this computer's clock. `future` tells the two apart."""

    def __init__(self, message: str, future: bool = False):
        super().__init__(message)
        self.message, self.future = message, future


def accept_fresh(kind: str, manifest: dict, what: str) -> None:
    """Apply only documents at least as new as the newest of their kind applied here. The server's server_time is the
    issue time. An older one (a replay: valid signature, old content) is ignored, with no slack: two jobs fetching at
    the same moment get the same or a newer document. A newer one that rolls back is the server's choice. A time more
    than a day ahead of this computer's clock is not stored or applied, so one bad document cannot lock the computer
    out of every later one (and `update --reset-state` or signing in again clears what an older client stored)."""
    with update_lock():
        seen = _freshness_record(kind, manifest, what)
        if seen is not None:
            core.write_json(_manifest_times_path(), seen)


def _manifest_times_path() -> Path:
    return core.home().state / "manifest-times.json"


def _freshness_record(kind: str, manifest: dict, what: str) -> dict | None:
    """Check the issue time and prepare the replay record under the caller's update lock, if writable."""
    when = _manifest_time(manifest.get("server_time"))
    if when > core.now() + FUTURE_LIMIT_S:
        raise StaleDocument(f"the {what} is dated {manifest.get('server_time')}, more than a day ahead of this computer's clock "
                            f"({time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(core.now()))}); it was not applied", future=True)
    seen = core.read_json(_manifest_times_path(), strict_permissions=True)
    newest = float(seen.get(kind) or 0)
    if when < newest:
        raise StaleDocument(f"the {what} (server_time {manifest.get('server_time')}) is older than the one already applied here; "
                            f"it was ignored")
    if when == newest:
        return None
    seen[kind] = when
    if kind == "channel":           # what the newest document chose: an older check may still activate that
        seen["channel_engine"] = (manifest.get("engine") or {}).get("version")
        seen["channel_client"] = (manifest.get("client") or {}).get("version")
        seen["channel_client_rollback"] = (manifest.get("client") or {}).get("rollback") is True
    return seen


def reset_update_state(reason: str) -> None:
    """Forget the replay times and the stored restrictions (a clock that was wrong, a document from the future).
    The engine and client installed now become the floor: until a document issued after this moment says otherwise,
    nothing older is installed. Under the update lock: an activation decided before the reset finishes first (and the
    engine it made current is the floor), or starts after it and sees the floor."""
    with update_lock():
        core.remove_tree(core.home().state / "manifest-times.json")
        state = update_state()
        state.pop("restrictions", None)
        state.pop("pending", None)          # a download chosen by a document from before the reset is not activated
        state["last_check"] = state["last_attempt"] = 0
        state["floor"] = {"engine": current_engine(), "client": __version__, "since": core.now(), "reason": reason}
        core.write_json(core.home().state / "update.json", state)


def newer_document_accepted(issued: float) -> bool:
    return issued < float(core.read_json(core.home().state / "manifest-times.json").get("channel") or 0)


def below_floor(version: str | None, issued: float) -> bool:
    """After a reset the engine installed then is the floor: a document issued before the reset cannot go below it."""
    floor = update_state().get("floor") or {}
    return bool(floor.get("engine") and version and issued < float(floor.get("since") or 0)
                and core.version_key(str(version)) < core.version_key(str(floor["engine"])))


def activate_checked(version: str, issued: float, why: str) -> bool:
    """Make an engine current only if the document that chose it is still the newest accepted (or the newest chose the
    same engine: setup and a guide may fetch one after the other), it is not below the floor and not forbidden. The
    update lock is held from the reads to the switch, and accepting a document and the reset take the same lock, so
    nothing can change between the check and the activation. The loser does nothing. True when the engine is current
    afterwards."""
    with update_lock():
        seen = core.read_json(core.home().state / "manifest-times.json")
        newest = float(seen.get("channel") or 0)
        if issued < newest and version != seen.get("channel_engine"):
            core.log(f"{why}: engine {version} not activated: a newer release manifest was accepted meanwhile")
            return False
        if below_floor(version, issued):
            core.log(f"{why}: engine {version} not activated: below the engine installed at the last reset")
            return False
        if forbidden(version):
            core.log(f"{why}: engine {version} not activated: withdrawn or below the channel's minimum")
            return False
        before = current_engine()
        activate_engine(version)
    if before and before != version:
        announce("engine", version, update_state().get("latest_notes"))
    return True


def save_restrictions(manifest: dict) -> None:
    """Keep what a verified channel manifest forbids (kill switch, plugin minimum, engine minimum, withdrawn
    versions) until a newer verified manifest says otherwise. An older manifest, replayed, changes nothing. Compared
    and written under the update lock."""
    with update_lock():
        stored = update_state().get("restrictions") or {}
        rules = _manifest_restrictions(manifest, stored)
        if rules is not stored:
            save_update_state(restrictions=rules)


def _manifest_restrictions(manifest: dict, stored: dict) -> dict:
    when = _manifest_time(manifest.get("server_time"))
    engine = manifest.get("engine") or {}
    fresh = {"server_time": when, "kill": bool(manifest.get("kill")), "kill_message": manifest.get("kill_message"),
             "shim_min": manifest.get("shim_min"), "min_version": manifest.get("min_version"),
             "revoked": list(engine.get("revoked") or []), "offered": engine.get("version")}
    if stored and when < float(stored.get("server_time") or 0):       # an older document changes nothing
        return stored
    if stored and when == float(stored.get("server_time") or 0):      # same instant: the stricter of the two holds
        newer = lambda a, b: a if not b or (a and core.version_key(str(a)) >= core.version_key(str(b))) else b
        fresh = {"server_time": when, "kill": bool(stored.get("kill")) or fresh["kill"],
                 "kill_message": fresh["kill_message"] or stored.get("kill_message"),
                 "shim_min": newer(fresh["shim_min"], stored.get("shim_min")), "min_version": newer(fresh["min_version"], stored.get("min_version")),
                 "revoked": sorted(set(fresh["revoked"]) | set(stored.get("revoked") or [])), "offered": fresh["offered"]}
    return fresh


def forbidden(version: str | None, rules: dict | None = None) -> bool:
    rules = (update_state().get("restrictions") or {}) if rules is None else rules
    return bool(version) and (version in (rules.get("revoked") or []) or
                              bool(rules.get("min_version") and core.version_key(version) < core.version_key(str(rules["min_version"]))))


# How a release reaches a user without any action of theirs:
# - Guidance is fetched on use. The client, the engine and the packs update themselves: the first Theodore command of
#   each assistant session checks the channel (check_updates), and what it brings applies between builds.
# - The plugin's own files (the skill stubs, the launcher, the tool-server configuration) live in each assistant's plugin
#   folder. When the signed plugin/latest.json names a newer plugin than an assistant runs, a background job updates
#   them through that assistant's own command (Claude Code: `claude plugin marketplace update theodore`, then
#   `claude plugin update theodore@theodore`; Codex: Theodore's own copy refreshed, then `codex plugin add`), found
#   with core.host_executable. It takes effect at the assistant's next session. The installer says Theodore keeps
#   itself up to date; the user turned that on by installing it, and uninstalling is one command.
# - What changed is said once, in one line, at the next skill load or guide (announce / take_announcement).
# - Where an assistant cannot be updated from outside (claude.ai's account-level plugin), or its command failed (a
#   managed setting forbids it), the skill load says once per release, in one line, what the user can do there.
# - Nothing is applied in the middle of a build, and a failure never blocks work: the current version keeps working
#   and doctor says what is pending and why.


def _first_line(text) -> str | None:
    line = str(text or "").strip().splitlines()[0].strip() if str(text or "").strip() else ""
    return line[:200] or None


def announce(kind: str, version: str, note: str | None = None) -> None:
    """Note an update to say once at the next skill load or guide: once per kind and version, however many processes
    learn of it (two sessions starting together each ran the plugin job and the user was told twice: ACCEPT-LOCAL2 D-A).
    Read and written under the update lock."""
    try:
        with update_lock():
            state = update_state()
            said = dict(state.get("announced") or {})
            if said.get(kind) == version:
                return
            said[kind] = version
            pending = dict(state.get("announce") or {})
            pending[kind] = {"version": version, **({"note": note} if note else {})}
            save_update_state(announce=pending, announced=said)
    except Exception as exc:  # an announcement never fails an update
        core.log(f"announce: {exc.__class__.__name__}")


def take_announcement() -> str | None:
    """The one line saying what updated itself since the last one, then forgotten. After access came back, first the
    line saying why Theodore downloads its engine again (withdraw.py). Before an update's line, the welcome an installer
    run by a person left owed (welcome.owed_notice), once."""
    from . import welcome, withdraw
    restored = withdraw.notice_line()
    if restored:
        return restored
    owed = welcome.owed_notice()
    updated = _update_announcement()
    return "\n".join(line for line in (owed, updated) if line) or None


def _update_announcement() -> str | None:
    try:
        with update_lock():                 # taken and cleared in one step: two sessions never both print it
            pending = update_state().get("announce") or {}
            if not pending:
                return None
            save_update_state(announce={})
        names = {"client": "client", "engine": "engine", "packs": "asset pack", "plugin": "plugin files"}
        parts = []
        for kind in ("plugin", "client", "engine", "packs"):
            item = pending.get(kind)
            if item:
                parts.append(f"{names[kind]} {item['version']}" + (f" ({item['note']})" if item.get("note") else "")
                             + ((", now in use" if core.plugin_version() == item["version"] else ", used from your next session")
                                if kind == "plugin" else ""))
        return (f"THEODORE NOTICE: Theodore updated itself: {'; '.join(parts)}. "
                f"Tell the user once, in one line; it does not stop this task.")
    except Exception as exc:
        core.log(f"announcement: {exc.__class__.__name__}")
        return None


def refresh_plugin_latest(timeout: float) -> None:
    """Note the current plugin version from the signed plugin/latest.json. Silent on any failure."""
    from .contract import PLUGIN_LATEST_SCHEMA
    try:
        base = str(core.config().get("dl_base") or "").rstrip("/")
        _status, _headers, raw = api.request("GET", f"{base}/plugin/latest.json", timeout=timeout, redirects=False)
        envelope = json.loads(raw.decode("utf-8"))
        doc = account.verify_signed(envelope, "the plugin release document", PLUGIN_LATEST_SCHEMA, platform=False)
        version = str(doc.get("version") or "")
        if not core._SEMVER.fullmatch(version):
            raise api.setup_failed("HASH_MISMATCH", "the signed plugin release document has no valid version")
        _save_check_state(plugin_latest=version)
    except (api.NetworkError, api.ApiError, ValueError, AttributeError, Status) as exc:
        record_update_failure("plugin-check", exc, "OFFLINE" if isinstance(exc, api.NetworkError) else "RETRY",
                              getattr(exc, "cause", None) or getattr(exc, "code", None) or "MANIFEST")


def _newer(a: str, b: str) -> bool:
    return bool(a) and core._SEMVER.match(a) is not None and (not b or core.version_key(a) > core.version_key(b))


PLUGIN_RETRY_S = (3600, 6 * 3600, DAY)


def plugin_attempt_by_older_client(attempt: dict) -> bool:
    """The recorded plugin attempt was made by an older client than this one (none named: a client up to 0.5.32, which
    kept no such record). Its results and its retry time are that client's: the job it started ran that client's code,
    so a client switch makes the job due at once (8 Dec: a Windows user's Claude Code stayed on plugin 0.5.27 under
    client 0.5.31; the check that brought client 0.5.31 had started the plugin job in client 0.5.27, which skipped
    Claude Code or took `claude plugin update`'s exit 0 as an update, then held the next try a day away). Older only,
    as for the channel check: a newer client's attempt is never redone by an old one still draining."""
    by = str(attempt.get("client") or "")
    return not core._SEMVER.match(by) or core.version_key(by) < core.version_key(__version__)


def plugin_update_due(state: dict) -> bool:
    latest = str(state.get("plugin_latest") or "")
    attempt = state.get("plugin_update") or {}
    return core._SEMVER.fullmatch(latest) is not None and (
        attempt.get("version") != latest or plugin_attempt_by_older_client(attempt)
        or core.now() >= float(attempt.get("next_check") or 0))


def start_plugin_update() -> bool:
    """Schedule a check of the hosts' installed versions, independently of the calling client's plugin or session."""
    try:
        if not plugin_update_due(update_state()) or core.cloud_sandbox():
            return False
        with update_lock():
            state = update_state()
            job = Job("plugin-update")
            if not plugin_update_due(state) or job.alive():
                return False
            observe_update_jobs()
            latest = state["plugin_latest"]
            attempt = state.get("plugin_update") or {}
            if attempt.get("version") != latest or attempt.get("client") != __version__:
                attempt = {}            # another version's, or another client's: its results and retries are not this job's
            now = int(core.now())
            # A job that is killed before it can schedule a retry gets a one-hour retry as well (by this client: it
            # does not make the job due again at every tick).
            save_update_state(plugin_update={**attempt, "version": latest, "client": __version__, "started": now,
                                             "next_check": now + PLUGIN_RETRY_S[0]})
            job.spawn(["update", "--plugin-job"])
        return True
    except Exception as exc:
        record_update_failure("plugin-update", exc, cause="JOB_START")
        from . import faults
        faults.job_failed("plugin-update", exc)
        return False


# A copy claude.ai synced into Claude Code from the person's Claude account follows claude.ai's copy of Theodore's
# marketplace, which claude.ai refreshes only when that marketplace syncs: "Check for updates" (or "Sync automatically")
# for a marketplace the person added, "Re-sync" by an admin for one their organisation added (code.claude.com/docs/en/
# plugins/loading.md "Synced plugins"; claude.com/docs/plugins/overview.md "Get updates"; claude.com/docs/plugins/
# admin.md). `claude plugin update` cannot reach it, so no command is named for it.
ACCOUNT_MARKETPLACE_UPDATE = "Plugins > Add > Manage marketplaces > theodore-plugin > ... > Check for updates"
ORG_MARKETPLACE_UPDATE = ("ask your Claude organisation's admin to re-sync Theodore's marketplace (Organization settings > "
                          "Plugins & skills > Marketplaces > theodore-plugin > ... > Re-sync)")


def synced_update_action(row: dict | None, then: str = "then start a new session") -> str:
    """The step that brings a copy synced from claude.ai up to date, by who added its marketplace (the bucket's row:
    marketplaceKind "account_marketplace" for the person's own; any other kind is their organisation's)."""
    kind = str((row or {}).get("marketplaceKind") or "account_marketplace")
    if kind != "account_marketplace":
        return f"{ORG_MARKETPLACE_UPDATE}, {then}"
    return f"in Claude (claude.ai or the Claude app): {ACCOUNT_MARKETPLACE_UPDATE}, {then}"


def plugin_update_action(host: str | None = None) -> str:
    host = host or core.host_name()
    if host == "claude-web":
        return f"in Claude: {ACCOUNT_MARKETPLACE_UPDATE}, then start a new chat"
    synced = core.synced_copy()
    if synced is not None:              # Claude Code (or any assistant) running the account's copy: no command reaches it
        return synced_update_action(synced)
    if host == "claude-code":
        return "in Claude Code: run `claude plugin update theodore@theodore` (or /plugin > Marketplaces > theodore > Update), then start a new session"
    if host in ("codex", "chatgpt"):
        return ("in Codex: run `codex plugin marketplace upgrade theodore` (an install by Theodore's installer: run the installer "
                "again), then start a new session")
    return "update the Theodore plugin in your assistant, then start a new session"


def plugin_notice(daily: bool) -> str | None:
    """When the calling plugin is older than the current one and Theodore could not update it itself (an assistant it
    cannot reach, like claude.ai's account-level plugin, or its command failed): one line with that assistant's action,
    once per release (`daily` False: every time, for doctor). None when the update succeeded (it is announced instead)."""
    try:
        if core.directory_copy():
            return None                   # Claude updates a copy from its plugin directory itself, once Anthropic publishes it
        state = update_state()
        latest, mine = str(state.get("plugin_latest") or ""), core.plugin_version()
        if not latest or mine == "0.0.0" or core.version_key(mine) >= core.version_key(latest):
            return None
        done = state.get("plugin_update") or {}
        host = core.host_name()
        # An older client's result is not this one's (its "updated" may be an exit 0 that changed nothing): the job
        # runs again under this client first, and its result decides.
        reached = None if plugin_attempt_by_older_client(done) else (done.get("hosts") or {}).get(host)
        if done.get("version") == latest and reached in ("updated", "current"):
            return None                                   # the new files are there: they load at the next session
        if done.get("version") == latest and Job("plugin-update").alive():
            return None                                   # being updated now
        if host not in core.CLOUD_HOSTS and reached is None and done.get("version") != latest:
            return None                                   # not tried yet: the update runs first
        if daily:
            if state.get("plugin_notice_version") == latest:
                return None
            save_update_state(plugin_notice_version=latest)
        why = f" ({reached})" if reached and reached != "updated" else ""
        return (f"THEODORE NOTICE: Theodore's plugin files on this assistant ({mine}) are older than the current version ({latest}) "
                f"and could not be updated automatically{why}; {plugin_update_action()}. Tell the user once; it does not stop this task.")
    except Exception as exc:  # a notice is never the reason a skill fails to load
        core.log(f"plugin notice: {exc.__class__.__name__}")
        return None


def plugin_too_old(shim_min) -> Status:
    shim = core.plugin_version()
    if core.directory_copy():           # the person cannot update it: Claude does, once Anthropic publishes the version
        return Status("UPDATE_REQUIRED", f"the Theodore plugin {shim} is older than the minimum {shim_min}; this copy comes from "
                                         "Claude's plugin directory, which updates it by itself.",
                      "do not try to update the plugin or install another copy. Tell the user, and run the same command again in "
                      "a new session once Claude has updated the plugin.",
                      "Theodore's plugin needs an update, which Claude installs by itself. Please try again in a new session a "
                      "little later.")
    synced = core.synced_copy()
    if synced is not None:              # `claude plugin update` cannot reach a copy synced from claude.ai
        return Status("UPDATE_REQUIRED", f"the Theodore plugin {shim} is older than the minimum {shim_min}; this copy is synced "
                                         "from the user's Claude account, which only claude.ai updates.",
                      f"do not run claude plugin update. Tell the user the one step: {synced_update_action(synced)}; "
                      "then run the same command again.",
                      f"Theodore's plugin needs an update: {synced_update_action(synced)}.")
    return Status("UPDATE_REQUIRED", f"the Theodore plugin {shim} is older than the minimum {shim_min}.",
                  "update the plugin in the assistant (Claude Code: claude plugin update theodore@theodore; Codex: codex plugin marketplace upgrade theodore), start a new session, then run the same command again.",
                  "The Theodore plugin needs an update. I am updating it; a new session may be needed.")


def enforce_restrictions(engine_version: str | None = None, *, rules: dict | None = None) -> None:
    """Refuse what the last verified manifest forbids, on every call: BLOCKED_BY_POLICY for the kill switch,
    UPDATE_REQUIRED for a plugin below its minimum or for running an engine that is withdrawn or below the minimum."""
    if rules is None:
        rules = update_state().get("restrictions") or {}
    if rules.get("kill"):
        message = rules.get("kill_message") or "no reason given"
        raise Status("BLOCKED_BY_POLICY", f"Theodore has paused this channel: {message}",
                     f"do not retry today. Tell the user; status is at {core.site_url('/support')}.",
                     f"Theodore is paused by its publisher: {rules.get('kill_message') or 'please check ' + core.site_name() + ' for news'}.")
    shim_min = rules.get("shim_min")
    if shim_min and core.version_key(core.plugin_version()) < core.version_key(str(shim_min)):
        raise plugin_too_old(shim_min)
    if engine_version is None and not current_engine() and forbidden(rules.get("offered"), rules):
        raise Status("UPDATE_REQUIRED", f"the engine this channel offers ({rules.get('offered')}) is withdrawn or below the channel's minimum "
                                        f"({rules.get('min_version') or 'withdrawn'}); nothing can be installed until a newer one is published.",
                     f"tell the user Theodore is waiting for a new release; run {quoted_launcher()} update --apply later.",
                     "Theodore is waiting for a new release from its publisher before it can be installed. Please try again later.")
    if engine_version and forbidden(engine_version, rules):
        raise Status("UPDATE_REQUIRED", f"engine {engine_version} was withdrawn or is below the channel's minimum ({rules.get('min_version') or 'withdrawn'}).",
                     f"run {quoted_launcher()} update --apply, then run the same command again.",
                     "Theodore needs an update before it can continue. I am installing it.")


# When the update check runs. Before 0.5.5 it ran only at a session's first skill load (and `guide pptx` from a shell) and
# on the service's six-hour clock counted from the service's start: a computer whose service restarted often, or used
# only through the plugin's tools or the chat tool, never checked (the owner's computer, 28 Nov: client 0.5.2, its last
# check 34 hours old). Now the check is due by the wall clock kept on disk (update.json: the last check or attempt,
# whichever process made it; a restart changes nothing), and every entry point asks: each command, the MCP server's
# start, every call the service answers (the chat tool's too), the service's start and its clock. Not due, the answer
# is a stat of update.json and nothing else; due, the check starts without anyone waiting for it.
UPDATE_CHECK_JOB = "update-check"
BACKGROUND_UPDATE_TIMEOUT_S = 20.0
UPDATE_JOBS = (UPDATE_CHECK_JOB, "client-update", "engine-update", "plugin-update")
_UPDATE_HOOK = None         # the service's clock (service/timers.py) when this process is the service


def record_update_failure(source: str, error, status: str = "RETRY", cause: str | None = None, *, run_id: str | None = None) -> None:
    reason = " ".join(core.scrub_secrets(str(getattr(error, "summary", error))).split())[:300]
    if isinstance(error, Status):
        status, cause = error.name, error.cause or cause
    if status not in core.EXIT or status == "OK":
        cause, status = cause or status, "RETRY"
    with contextlib.suppress(Exception):
        with update_lock():
            state = update_state()
            reported = dict(state.get("reported_update_jobs") or {})
            if run_id and reported.get(source) == run_id:
                return
            if run_id:
                reported[source] = run_id
            failures = list(state.get("failures") or [])[-19:]
            failures.append({"at": int(core.now()), "source": source, "status": status, "cause": cause, "reason": reason})
            save_update_state(failures=failures, reported_update_jobs=reported)
    core.log(f"{source}: {status}: {reason}")
    usage.record_status("update", status, cause)


def observe_update_jobs() -> None:
    """Record a failed or abandoned update job once, before its next run replaces the job record."""
    for name in UPDATE_JOBS:
        job = Job(name)
        state = job.read()
        if not state or state.get("done"):
            continue
        run_id = str(state.get("run_id") or state.get("started") or state.get("updated") or state.get("pid"))
        if (update_state().get("reported_update_jobs") or {}).get(name) == run_id:
            continue
        if failure := state.get("failed"):
            cause = failure.get("cause") or "JOB_FAILED"
            status = cause if cause in core.EXIT else ("OFFLINE" if cause == "NETWORK" else "RETRY")
            record_update_failure(name, failure.get("detail") or cause, status, cause, run_id=run_id)
        elif not job.alive() and job.read() == state:
            if job.holds_process(state):
                # Windows: no progress for Job.STALE_AFTER_S, so a new run may start, but the process still runs. It is
                # slow, or the computer slept with it (every record is that old at the wake): not a job that died.
                continue
            record_update_failure(name, f"job stopped without finishing ({state.get('phase') or 'starting'})", cause="JOB_DIED", run_id=run_id)


def background_update_check(*, force: bool = False) -> None:
    try:
        check_updates(force=force, wait=0.0, timeout=BACKGROUND_UPDATE_TIMEOUT_S)
    except Status as status:
        record_update_failure(UPDATE_CHECK_JOB, status, cause="MANIFEST")
    except StaleDocument as error:
        record_update_failure(UPDATE_CHECK_JOB, error.message, cause="MANIFEST")
    except TimeoutError as error:
        record_update_failure(UPDATE_CHECK_JOB, error, "OFFLINE", "NETWORK")
    except Exception as error:
        record_update_failure(UPDATE_CHECK_JOB, error, "INTERNAL", "JOB_FAILED")
        from . import faults
        faults.job_failed(UPDATE_CHECK_JOB, error)


def set_update_hook(hook) -> None:
    """The service runs the due check on its own clock (no call in flight); None goes back to the detached job."""
    global _UPDATE_HOOK
    _UPDATE_HOOK = hook


def update_due() -> bool:
    """The update check is due: six hours since the last check or attempt on disk, the channel moved since (the nudge a
    licence or guide answer leaves), an engine update downloaded and not yet applied, or a last check made by an
    older client (_checked_by_another_client). No network."""
    state = update_state()
    if state.get("nudge_pending"):
        return True
    if (state.get("pending") or {}).get("version") and not Job("engine-update").alive():
        return True
    if _checked_by_another_client(state):
        return True
    last = max(float(state.get("last_check") or 0), float(state.get("last_attempt") or 0))
    return core.now() - last >= UPDATE_CHECK_INTERVAL_S


def _checked_by_another_client(state: dict) -> bool:
    """The last check was made by an older client than this one: the client it installed is running now. That check
    may have stopped at the client's switch (RETRY: the engine needs the newer client) before it chose an engine, and
    it counted as the session's check and the six-hour one: the new client checks at once, by any entry point, so
    the engine follows the client (7 Dec: client 0.5.6 to 0.5.27, engine left on rc.44 through every later session).
    Older only: an old service still draining after a hand-over never checks again because the new one did. A check
    recorded with no client named was made by a client up to 0.5.27, which kept no such record: older too."""
    if not (state.get("last_check") or state.get("last_attempt")):
        return False                    # never checked: due by the clock already
    if str(core.home().root) in _CLIENT_CHECKED_IN_PROCESS:
        return False                    # this process already checked: state it could not write asks for no second one
    by = str(state.get("checked_client") or "")
    return not core._SEMVER.match(by) or core.version_key(by) < core.version_key(__version__)


_CLIENT_CHECKED_IN_PROCESS: set[str] = set()       # the Theodore homes this process has checked for


def _note_client_checked() -> None:
    """A check by this client was attempted, whatever its outcome: one per process even where update.json cannot be
    written, and on disk (checked_client) where it can, so a refused or failed check is not repeated by every call."""
    _CLIENT_CHECKED_IN_PROCESS.add(str(core.home().root))


def check_updates_when_due() -> bool:
    """What every entry point runs: when the update check is due (update_due), start it and return at once: on the
    service's clock in the service, else as the detached job `update --check-job`. Never raises, never prints, never
    waits. True when a check was started."""
    try:
        # Only the channel check's own cadence starts anything here. The plugin's per-assistant check runs inside that
        # check (check_updates calls start_plugin_update) and on the service's clock, never as an extra job of a
        # command: a command that is not due starts no process (tests.test_launcher HotPath).
        if not update_due() or core.cloud_sandbox() or not core.home().launcher().exists():
            return False
        hook = _UPDATE_HOOK
        if hook is not None:
            hook()
            return True
        # Setup checks the channel itself. A detached check started by status could accept a newer manifest while
        # setup fetches the first engine, then skip that download because setup is still alive.
        if not current_engine() and (not runtime_ready() or Job("setup").alive()):
            return False
        with core.lock("update-check-start", timeout=0.0):
            job = Job(UPDATE_CHECK_JOB)
            if job.alive():
                return False
            observe_update_jobs()
            job.spawn(["update", "--check-job"])
        return True
    except Status as status:
        if not core.lock_busy(status):
            record_update_failure(UPDATE_CHECK_JOB, status, cause="JOB_START")
        return False
    except Exception as exc:        # noqa: BLE001  an update check is never the reason a command fails
        with contextlib.suppress(Exception):
            record_update_failure(UPDATE_CHECK_JOB, exc, cause="JOB_START")
        return False


def _save_check_state(**fields) -> bool:
    try:
        save_update_state(**fields)
    except OSError as exc:
        if not core.read_only_state_error(exc):
            raise
        return False
    return True


@contextlib.contextmanager
def _check_update_lock():
    """Acquire the update lock for optional activation work during a foreground guide."""
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(update_lock())
        except OSError as exc:
            if not core.read_only_state_error(exc):
                raise
            yield False
        else:
            yield True


def _record_channel_check(manifest: dict, attempt: dict, timeout: float) -> bool:
    """Record and enforce the verified channel rules. Without writable state, enforce against the installed engine."""
    write_error = None
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(update_lock())
        except OSError as exc:
            if not core.write_denied(exc):
                raise
            write_error = exc

        seen = _freshness_record("channel", manifest, "release manifest")
        rules = _manifest_restrictions(manifest, update_state().get("restrictions") or {})
        if write_error is None:
            try:
                if seen is not None:
                    core.write_json(_manifest_times_path(), seen)
                save_update_state(**attempt, restrictions=rules, last_check=int(core.now()),
                                  latest=(manifest.get("engine") or {}).get("version"),
                                  guides=manifest.get("guides") or {}, tools=manifest.get("tools") or {},
                                  latest_notes=_first_line((manifest.get("engine") or {}).get("notes")),
                                  client_notes=_first_line((manifest.get("client") or {}).get("notes")))
            except OSError as exc:
                if not core.write_denied(exc):
                    raise
                write_error = exc

    if write_error is not None:
        enforce_restrictions(rules=rules)
        enforce_restrictions(current_engine(), rules=rules)
        version = selected_engine()
        enforce_restrictions(version, rules=rules)
        if not core.read_only_call() or not version:
            raise write_error
        enforce_restrictions(version)
        return False
    try:
        refresh_plugin_latest(timeout)
        if not client_switch_ahead(manifest):
            start_plugin_update()       # else the new client starts it at its own first check, in its own code
    finally:
        enforce_restrictions(rules=rules)   # engine replacement, when possible, is decided below
        enforce_restrictions()             # include restrictions recorded during the plugin check
    return True


def client_switch_ahead(manifest: dict) -> bool:
    """This check is about to hand over to a newer client: the background jobs (the plugin update, the packs) are left to
    that client, which checks at once by any entry point (_checked_by_another_client). A job started here would run this
    client's code beside the new client's, by locks it does not know (8 Dec, TR-NZM0AE and TR-2WVX89: client 0.5.13,
    started by plugin 0.5.32 before its own switch, ran its packs job beside client 0.5.32's and failed with WinError 3;
    the plugin job for a release ran in the client before it, which left Claude Code's copy behind). Not while the
    switch keeps failing (a client-update failure within a day): then this client goes on doing the work itself."""
    client = manifest.get("client") or {}
    version = str(client.get("version") or "")
    if not (client.get("sha256") and core._SEMVER.match(version) and core.version_key(version) > core.version_key(__version__)):
        return False
    if below_pin(version, client):
        return False
    return not any(f.get("source") == "client-update" and core.now() - float(f.get("at") or 0) < DAY
                   for f in update_state().get("failures") or [] if isinstance(f, dict))


def check_updates(*, force: bool = False, wait: float = 15.0, timeout: float = UPDATE_CHECK_TIMEOUT_S) -> dict | None:
    """The update check that `guide` runs: at most every six hours (a failed attempt counts), short timeout,
    silent on network failure.

    Raises only what must stop the assistant: BLOCKED_BY_POLICY (kill switch) and UPDATE_REQUIRED (a revoked or
    below-minimum engine, or a plugin too old) when the fix could not be applied. Those restrictions are kept from
    the last verified manifest and enforced between checks too.
    """
    observe_update_jobs()
    state = update_state()
    if (state.get("pending") or {}).get("version") and not Job("engine-update").alive():
        # a download that outlasted an earlier guide: it applies now, at this guide, never in the middle of a build
        # only if the document that chose it is still the newest and the floor allows it (an older client's
        # pending item carries no issue time: it counts as older than any document accepted since). Read again
        # under the lock: a reset in between has dropped it.
        with _check_update_lock() as locked:
            if locked:
                pending = update_state().get("pending") or {}
                if pending.get("version"):
                    if core.read_json(engine_dir(pending["version"]) / ".theodore-engine.json").get("sha256") == pending.get("sha256"):
                        activate_checked(pending["version"], float(pending.get("issued") or 0), "pending update")
                    _save_check_state(pending=None)
        state = update_state()
    last = max(float(state.get("last_check") or 0), float(state.get("last_attempt") or 0))
    enforced_engine = selected_engine if core.read_only_call() else current_engine
    # The first Theodore command of each assistant session checks (one request), so a release reaches a user at their
    # next session; within a session the six-hour rule stays the floor for repeated checks.
    session = core.session_id()
    new_session = bool(session) and state.get("checked_session") != session
    if not force and not new_session and not _checked_by_another_client(state) and core.now() - last < UPDATE_CHECK_INTERVAL_S:
        # No channel check now, so no plugin check either: it follows each channel check (below, at a session's first
        # command and every six hours) and the service's clock, and a retry waits for the next of those.
        enforce_restrictions(enforced_engine())
        return None
    attempt = {"last_attempt": int(core.now()), "checked_client": __version__}
    _note_client_checked()
    if new_session:
        attempt["checked_session"] = session
    try:
        try:
            manifest = fetch_channel_manifest(timeout=timeout, record=False)
        except Status:
            _save_check_state(**attempt)
            raise
        if not _record_channel_check(manifest, attempt, timeout):
            return manifest
    except api.NetworkError as error:
        _save_check_state(**attempt)
        record_update_failure(UPDATE_CHECK_JOB, error, "OFFLINE", error.cause)
        enforce_restrictions(enforced_engine())
        return None
    except StaleDocument as stale:
        _save_check_state(**attempt)
        core.log(f"update check: {stale.message}")
        if force:
            raise
        record_update_failure(UPDATE_CHECK_JOB, stale.message, cause="MANIFEST")
        enforce_restrictions(enforced_engine())
        return None
    except api.ApiError as error:
        if core.refused() or error.code in ("update_required", "installation_revoked", "unauthenticated",
                                           "account_suspended", "entitlement_inactive") or (
            error.http_status in (401, 403) and error.code in ("forbidden", "device_proof_invalid")
        ):
            # A refusal is not an attempt on the six-hour clock (the next command asks again), but it was this client's
            # check: an older client's record no longer makes every call due.
            _save_check_state(checked_client=__version__)
            raise api.status_from(error, "update check") from None
        _save_check_state(**attempt)
        record_update_failure(UPDATE_CHECK_JOB, error, cause=error.code)
        enforce_restrictions(enforced_engine())
        return None
    engine = engine_artifact(manifest)
    client = manifest.get("client") or {}
    client_floor = (update_state().get("floor") or {}).get("client")
    if client_floor and client.get("version") and _manifest_time(manifest.get("server_time")) < float((update_state().get("floor") or {}).get("since") or 0) \
            and core.version_key(str(client["version"])) < core.version_key(str(client_floor)):
        client = {}                                 # an older client from a document issued before the reset: not installed
    if client.get("version") and below_pin(str(client["version"]), client):
        if client["version"] != __version__:
            core.log(f"client {client['version']} not switched to: below {pinned_client()}, the version this computer's launcher pins")
        client = {}
    if client.get("version") and client.get("sha256") and client["version"] != __version__:
        if not Job("client-update").alive():
            Job("client-update").spawn(["update", "--client-job", client["version"], client["sha256"], str(engine.get("runtime_id") or ""),
                                        repr(_manifest_time(manifest.get("server_time")))])
        if engine.get("min_client") and core.version_key(__version__) < core.version_key(str(engine["min_client"])):
            Job("client-update").wait(60)
            raise Status("RETRY", "the Theodore client was updated and must restart.", "run the same command again now.",
                         "Theodore updated itself; I am continuing.")
    if client_switch_ahead(manifest):
        remember_published_packs(manifest.get("packs") or [])     # the new client fetches them, at its first check
    else:
        start_packs_job(manifest.get("packs") or [])
    target = engine.get("version")
    issued = _manifest_time(manifest.get("server_time"))
    # Decide and act under one hold of the update lock: the floor read and cleared, the restrictions compared and the
    # activation of an engine already on disk. A reset or another check cannot come between them.
    with _check_update_lock() as locked:
        if not locked:
            enforce_restrictions(current_engine())
            enforce_restrictions(enforced_engine())
            if not enforced_engine():
                raise core.internal("the update state cannot be opened for writing.")
            return manifest
        state = update_state()
        current = current_engine()
        floor = state.get("floor") or {}
        if floor and issued >= float(floor.get("since") or 0) and not newer_document_accepted(issued):
            _save_check_state(floor=None)          # a document issued after the reset, and still the newest: it may roll back
        under_floor = below_floor(target, issued)
        must = bool(current) and (current in (engine.get("revoked") or []) or
                                  (manifest.get("min_version") and core.version_key(current) < core.version_key(str(manifest["min_version"]))))
        pinned = pins().get("engine")
        held = state.get("held")
        failed = state.get("failed") or {}
        skip = under_floor or forbidden(target, update_state().get("restrictions") or {}) or (pinned and not must) or (held == target and not must and not force) or \
               (failed.get("version") == target and core.now() - float(failed.get("at") or 0) < UPDATE_CHECK_INTERVAL_S and not force)
        have_exact = engine_installed(target) and core.read_json(engine_dir(target) / ".theodore-engine.json").get("sha256") == engine.get("sha256")
        act = bool(target and (target != current or not have_exact) and not skip and runtime_ready())
        if act and have_exact:
            activate_checked(target, issued, "update check")
        elif act:       # recorded under the same hold: a reset after this point drops it
            act = _save_check_state(pending={"version": target, "sha256": engine.get("sha256"), "issued": issued})
        if act and held and held != target:
            _save_check_state(held=None)
    # The setup job is fetching the first engine itself (it holds the engine lock while it downloads): a second download
    # would only wait for that lock. The pending item stays; the next guide activates what setup leaves on disk.
    if act and not have_exact and not Job("setup").alive():   # without the lock; its activation takes it again and rechecks
        job = Job("engine-update")
        if not job.alive():
            try:
                core.write_json(core.home().state / "engine-update.json", engine)
            except OSError as exc:
                enforce_restrictions(current_engine())
                enforce_restrictions(enforced_engine())
                if not core.read_only_state_error(exc) or not enforced_engine():
                    raise
                return manifest
            job.spawn(["update", "--engine-job"])
        if job.wait(wait if current and not must else max(wait, 90.0)) and engine_installed(target):
            with _check_update_lock() as locked:
                if locked and (update_state().get("pending") or {}).get("version") == target:
                    activate_checked(target, issued, "update check")
                    _save_check_state(pending=None)
    if must and current_engine() == current:
        raise Status("UPDATE_REQUIRED", f"engine {current} was withdrawn and the replacement {target or ''} is not installed yet.",
                     f"run {quoted_launcher()} update --apply, then run the same command again.",
                     "Theodore needs an update before it can continue. I am installing it.")
    enforce_restrictions(current_engine())
    if core.read_only_call():
        enforce_restrictions(selected_engine())
    if not current_engine():
        enforce_restrictions(None)
    collect_garbage()
    return manifest


def pinned_client() -> str | None:
    """The highest client version a launcher on this computer pins (stage1_client_version in the launcher.json of the
    skill folder that called us and in <home>/bin): the client never switches below it, so a runtime that still names
    an older client (a release whose second step was not run) cannot step an installation down."""
    pins = []
    for stamp in (core.running_stamp(), _bin_stamp()):
        version = str((stamp or {}).get("stage1_client_version") or "")
        if version and core._SEMVER.match(version):
            pins.append(version)
    return max(pins, key=core.version_key) if pins else None


def _bin_stamp() -> dict:
    try:
        return core.config()
    except Status:
        return {}


def below_pin(version: str, manifest_client: dict | None = None) -> bool:
    """True when switching to `version` would go below a launcher's pin and the manifest does not mark the client as a
    deliberate rollback (`rollback: true`)."""
    if (manifest_client or {}).get("rollback") is True:
        return False
    pin = pinned_client()
    return bool(pin) and core.version_key(version) < core.version_key(pin)


def update_client(version: str, sha256: str, runtime_id: str | None = None, issued: float | None = None, *, job: Job | None = None) -> None:
    """Install the client the channel manifest names: the `client` part of the engine's runtime. Verify, unpack
    beside the running one, switch. It takes effect the next time the launcher starts the client. The switch is
    decided under the update lock: not when a newer accepted document names another client, not below the floor of
    a reset that came after the document that chose it."""
    home = core.home()
    target = home.client / version
    if not (target / "__main__.py").exists():
        url = f"{core.config()['dl_base'].rstrip('/')}/client/client-{version}.tar"
        try:
            for part in fetch_runtime_manifest(runtime_id).get("parts", []):
                if part.get("part") == "client" and part.get("version") == version and part.get("sha256") == sha256:
                    url = part["url"]
        except Status:
            pass
        archive = api.download(url, home.staging / f"client-{version}.archive", sha256=sha256, redirects=False, resume=True,
                               progress=(lambda pct: job.progress(f"downloading client {version}", pct)) if job else None)
        if job:
            job.progress(f"unpacking client {version}")
        partial = home.client / f"{version}.partial"
        core.remove_tree(partial)
        extract_tar(archive, partial)
        _hoist(partial, "__main__.py")
        core.remove_tree(target)
        os.rename(partial, target)
        core.remove_tree(archive)
    with update_lock():
        when = float(issued or 0)
        seen = core.read_json(home.state / "manifest-times.json")
        floor = update_state().get("floor") or {}
        if when < float(seen.get("channel") or 0) and seen.get("channel_client") and version != seen.get("channel_client"):
            core.log(f"client {version} not switched to: a newer release manifest names client {seen.get('channel_client')}")
            return
        if floor.get("client") and when < float(floor.get("since") or 0) and core.version_key(version) < core.version_key(str(floor["client"])):
            core.log(f"client {version} not switched to: below the client installed at the last reset")
            return
        if below_pin(version, {"rollback": seen.get("channel_client_rollback") is True and seen.get("channel_client") == version}):
            core.log(f"client {version} not switched to: below {pinned_client()}, the version this computer's launcher pins")
            return
        previous = core.read_text(home.client / "current.txt")
        core.write_atomic(home.client / "current.txt", version, 0o644)  # no newline: cmd reads it with set /p
    from . import front
    front.refresh()             # launch.json names the client now current (the service then hands over to it)
    if previous and previous != version:
        announce("client", version, update_state().get("client_notes"))
    for child in home.client.iterdir():
        if child.is_dir() and child.name not in (version, __version__, core.read_text(home.client / "current.txt")):
            core.remove_tree(child)


# --- running the engine ----------------------------------------------------------------------------------------------------

def _workspaces(args: list[str]) -> list[Path]:
    found = []
    for arg in args:
        if arg.startswith("-"):
            continue
        try:
            path = Path(arg)
            if path.is_dir() and (path / ".pptx-state").is_dir():
                found.append(path.resolve())
        except OSError:
            continue
    return found


# A slide's part, as the engine knows it (slide_parts.part_parent): `<deck>/parts/<id>/` holding a part.json of the
# part schema whose id is the folder's name, under a deck that has a task.json and lists its parts in
# .pptx-state/parts.json; the part folder and the parts folder are real folders, not links.
PART_SCHEMA = "pptx-slide-part-v1"
PARTS_DIR = "parts"
_PART_ID = re.compile(r"^s\d{2,}$")
PIN_FILE = "theodore-engine.json"


def deck_of(workspace: Path) -> Path | None:
    """The deck a workspace is a slide's part of, or None when it is not a part."""
    try:
        workspace = Path(workspace)
        record = core.read_json(workspace / "part.json")
        pid = record.get("id") if isinstance(record, dict) else None
        if record.get("schema") != PART_SCHEMA or pid != workspace.name or not isinstance(pid, str) or not _PART_ID.match(pid):
            return None
        workspace = workspace.resolve()
        deck = workspace.parent.parent
        root = deck / PARTS_DIR
        if workspace.parent.name != PARTS_DIR or not (deck / "task.json").is_file() or not (deck / ".pptx-state" / "parts.json").is_file():
            return None
        if os.path.islink(root) or not root.is_dir() or os.path.islink(root / pid) or (root / pid).resolve() != workspace:
            return None
        return deck
    except (OSError, ValueError, AttributeError):
        return None


def deck_parts(deck: Path) -> list[Path]:
    """The slide parts of a deck that carry a workspace of their own (.pptx-state/), in folder order."""
    deck = Path(deck).resolve()
    root = deck / PARTS_DIR
    try:
        children = sorted(root.iterdir()) if root.is_dir() and not os.path.islink(root) else []
    except OSError:
        return []
    return [c.resolve() for c in children if c.is_dir() and (c / ".pptx-state").is_dir() and deck_of(c) == deck]


def _align_part(part: Path, deck: Path, record: dict) -> dict:
    """The pin a part runs with: its deck's, written into the part when it has none or another (one deck, one engine).
    A part of a deck that has no pin yet keeps its own record."""
    wanted = core.read_json(deck / ".pptx-state" / PIN_FILE)
    if not wanted.get("version"):
        return record
    if (record.get("version"), record.get("sha256")) != (wanted.get("version"), wanted.get("sha256")):
        if record.get("version"):
            core.log(f"a slide part was pinned to engine {record.get('version')}, its deck to {wanted.get('version')}: the deck's pin wins")
        try:
            core.write_json(part / ".pptx-state" / PIN_FILE, wanted)
        except OSError:
            pass                            # it still runs on the deck's engine
    return wanted


def repin(target: str) -> Status:
    """Move one deck, and every slide part of it, to the engine new decks use on this computer. The previous pin of
    each stays beside it as theodore-engine.json.previous, so it can be put back by hand."""
    found = _workspaces([target]) if target and not target.startswith("-") else []
    if not found:
        raise core.usage(f"{target or '(none given)'} is not a deck workspace (a folder holding .pptx-state/); nothing was changed.",
                         f"run {quoted_launcher()} repin with the deck's workspace folder, the one the build commands are given.")
    deck = deck_of(found[0]) or found[0]
    version = selected_engine()
    if not version:
        raise Status("SETUP_IN_PROGRESS", "the engine is not installed yet.",
                     f"run {quoted_launcher()} guide pptx first; it installs the engine and prints the instructions.",
                     "Theodore's engine is not installed yet. I am setting it up.")
    parts = deck_parts(deck)
    spaces = [deck, *parts]
    olds = {space: core.read_json(space / ".pptx-state" / PIN_FILE) for space in spaces}
    if olds[deck].get("version") == version and all(o.get("version") in (None, version) for o in olds.values()):
        return Status("OK", f"this deck{f' and its {len(parts)} parts' if parts else ''} already use engine {version}, the current one; nothing was changed.",
                      "run the same build command again.", f"This deck already uses Theodore {version}.")
    new = _pin_record(version)
    record = pins()
    entries = record.setdefault("workspaces", {})
    for space in spaces:
        pin_file = space / ".pptx-state" / PIN_FILE
        if olds[space].get("version"):
            shutil.copyfile(pin_file, pin_file.with_name(PIN_FILE + ".previous"))
        core.write_json(pin_file, new)
        entries[_pin_key(space)] = {"version": version, "at": int(core.now())}
    core.write_json(core.home().state / "pins.json", record)
    before = sorted({str(o.get("version")) for o in olds.values() if o.get("version")}) or ["no engine"]
    core.log(f"repin: a deck and {len(parts)} parts moved from engine {', '.join(before)} to {version}")
    what = f"the deck and its {len(parts)} part{'s' if len(parts) != 1 else ''}" if parts else "the deck"
    return Status("OK", f"moved {what} from engine {', '.join(before)} to {version}; each previous pin is kept beside it as "
                        f"{PIN_FILE}.previous.",
                  "run the same build command again.",
                  f"This deck now uses Theodore {version}, so its next build redraws every slide once.")


def engine_update_pending() -> bool:
    """An engine update is on its way: one recorded as pending, or its job running. The current engine is about to
    change; nothing is warmed on the one that is current now (service/workers.py, Pool.settle)."""
    with contextlib.suppress(Exception):
        if update_state().get("pending"):
            return True
        return Job("engine-update").alive()
    return False


def selected_engine() -> str | None:
    """The engine a call without a workspace uses: the global pin (update --pin) when installed, else current."""
    forced = pins().get("engine")
    if forced and engine_installed(forced):
        return forced
    return current_engine()


def _restore_engine(workspace: Path, record: dict) -> str:
    """A workspace pinned to an engine that is no longer on disk gets that engine back (same version, same sha256,
    from the release route), or is refused. It is never run on another engine without being asked."""
    version, sha = str(record.get("version") or ""), str(record.get("sha256") or "")
    reason = "its pin does not name the build's checksum"
    if sha:
        try:
            return stage_engine({"version": version, "sha256": sha, "kind": record.get("kind"), "runtime_id": record.get("runtime_id")},
                                lock_timeout=ENGINE_LOCK_WAIT_S)
        except EngineInterrupted:
            raise
        except EngineError as exc:
            reason = str(exc)
        except Status as status:
            if core.lock_busy(status):
                raise                       # another Theodore process is installing an engine: RETRY, nothing refused
            reason = status.summary
    other = selected_engine() or "the current version"
    repin = f'{quoted_launcher()} repin "{workspace}"'
    raise Status("UPDATE_REQUIRED", f"this workspace was started with engine {version}, which is no longer on this computer and could not be "
                                    f"fetched again ({reason}); {repin} moves the whole deck to engine {other} in one step.",
                 f"ask the user. To continue this deck with engine {other} (it may lay the deck out differently), run {repin}, "
                 f"then run the same command again.",
                 f"This deck was started with Theodore {version}, which is no longer installed and could not be downloaded again. "
                 f"I can continue it with version {other}, which may change its layout. Shall I?")


def engine_for(args: list[str]) -> str:
    """Workspace pin when an argument is a directory holding .pptx-state/, otherwise the global pin or current."""
    for workspace in _workspaces(args):
        deck = deck_of(workspace)
        record = core.read_json(workspace / ".pptx-state" / "theodore-engine.json")
        if deck is not None:                # a slide's part runs on its deck's engine, never on another
            record = _align_part(workspace, deck, record)
        pinned = record.get("version")
        if pinned:
            return pinned if engine_installed(pinned) else _restore_engine(deck or workspace, record)
    current = selected_engine()
    if not current:
        raise Status("SETUP_IN_PROGRESS", "the engine is not installed yet.",
                     f"run {quoted_launcher()} guide pptx first; it installs the engine and prints the instructions.",
                     "Theodore's engine is not installed yet. I am setting it up.")
    return current


def _pin_record(version: str) -> dict:
    """A workspace's pin to an installed engine, with the build's checksum, so a collected engine can be fetched back exactly."""
    build = core.read_json(engine_dir(version) / ".theodore-engine.json")
    return {"version": version, "pinned_at": int(core.now()), "sha256": build.get("sha256"), "kind": build.get("kind"),
            "runtime_id": build.get("runtime_id")}


def _pin_key(workspace: Path) -> str:
    return core.sha256_hex(str(workspace).encode("utf-8"))[:16]     # a hash: no folder name is stored


_PINS_LOCK = threading.Lock()      # the service's calls side by side: one rewrite of pins.json at a time, none lost


def _pin_workspaces(args: list[str], version: str) -> None:
    with _PINS_LOCK:
        _pin_workspaces_locked(args, version)


def _pin_workspaces_locked(args: list[str], version: str) -> None:
    record = pins()
    spaces = record.setdefault("workspaces", {})
    changed = False
    for workspace in _workspaces(args):
        pin_file = workspace / ".pptx-state" / "theodore-engine.json"
        if not pin_file.exists():
            try:
                core.write_json(pin_file, _pin_record(version))
            except OSError:
                continue
        pinned = core.read_json(pin_file).get("version") or version
        key = _pin_key(workspace)
        if spaces.get(key, {}).get("version") != pinned or core.now() - float(spaces[key].get("at") or 0) > DAY:
            spaces[key] = {"version": pinned, "at": int(core.now())}
            changed = True
    if changed:
        core.write_json(core.home().state / "pins.json", record)


def run_engine(args: list[str], *, python_passthrough: bool = False) -> int:
    from . import withdraw          # imported here: withdraw imports this module at run time
    with withdraw.engine_run():     # nothing of the engine is removed while it runs (lane PROTECT2)
        return _run_engine(args, python_passthrough=python_passthrough)


def _run_engine(args: list[str], *, python_passthrough: bool = False) -> int:
    enforce_restrictions()
    version = engine_for(args)
    enforce_restrictions(version)
    directory = engine_dir(version)
    touch_used(version)
    python = engine_python(directory)
    command = [str(python), *args] if python_passthrough else [str(python), str(directory / "skills" / "pptx" / "scripts" / "pptx.py"), *args]
    # The engine's standard output passes through this process as it comes (an assistant's shell reads a pipe either
    # way), so a licence refusal is read from the engine's own last JSON object instead of starting the engine a second
    # time with --help to ask (0.25 s on the Windows test machine, 1 to 1.5 s on a laptop, per failing verb). A person's
    # terminal keeps the engine's own terminal output; there the second start stays. `theodore python` runs as it is.
    help_file = None if python_passthrough else _help_file(directory, args)
    if help_file is not None and help_file.is_file():
        return _print_help(help_file)
    output = None
    try:
        if python_passthrough or _stdout_is_terminal():
            code = subprocess.call(command, env=engine_env(directory), creationflags=core.passthrough_flags())
        else:
            code, output, whole = _call_passing_output(command, engine_env(directory))
            if help_file is not None and code == 0 and whole and output:
                _keep_help(help_file, output)
    except KeyboardInterrupt:
        return 130
    except OSError as exc:
        blocked = isinstance(exc, PermissionError)
        raise Status("BLOCKED_BY_POLICY" if blocked else "INTERNAL", f"the engine could not be started: {exc}",
                     "do not retry. Tell the user; a security policy on this computer may block programs in the user folder." if blocked
                     else f"run {quoted_launcher()} doctor.",
                     "This computer's security policy blocked Theodore's engine. Your IT team can allow it, or you can use Theodore through its connector." if blocked
                     else "Theodore's engine could not start. I am checking why.") from None
    if python_passthrough:
        return code
    _pin_workspaces(args, version)
    if code in (1, LICENCE_EXIT):
        refusal = refusal_in_output(output, code) if output is not None else _engine_refusal(directory)
        if refusal is not None:
            raise refusal
    return code


# The engine's reserved exit code for a licence refusal (contracts/README "Exit codes": 77, with today's licence JSON on
# standard output; engines from rc.34). Earlier engines refuse with exit code 1 and the same JSON; both are read here.
LICENCE_EXIT = 77
OUTPUT_TAIL_BYTES = 64 << 10


def _stdout_is_terminal() -> bool:
    try:
        return sys.stdout.isatty()
    except (AttributeError, ValueError, OSError):
        return False


# The engine's help (`pptx --help`, `pptx <verb> --help`) is the same for every call to one engine build: printed from
# a file kept beside it (.theodore-help/) once the engine has printed it, with no engine start (1.7 s on the Windows
# test machine through the launcher, the engine's start 0.3 s of it). Kept per engine version and build, removed with
# the engine. Only plain words before the flag: nothing that names a file or a folder. The file is named by the build's
# digest and the words themselves (no hash to compute: hashlib loads OpenSSL's library on Windows).
HELP_FLAGS = ("--help", "-h")
_HELP_WORD = re.compile(r"[a-z][a-z0-9-]{0,24}")
_BUILD = re.compile(r"[0-9a-f]{16,128}")


def _help_file(directory: Path, args: list[str]) -> Path | None:
    if not args or args[-1] not in HELP_FLAGS or len(args) > 4 or not all(_HELP_WORD.fullmatch(a) for a in args[:-1]):
        return None
    build = str(core.read_json(directory / ".theodore-engine.json").get("sha256") or "")
    build = build[:16] if _BUILD.fullmatch(build) else "build"
    return directory / ".theodore-help" / (".".join([build, "pptx", *args[:-1]]) + ".txt")


def kept_help(args: list[str]) -> int | None:
    """`pptx --help` (or `pptx <verb> --help`) printed from the engine's kept text, before anything else of an engine
    command (no lock, no pack or renderer check): its exit code, or None when no text is kept yet (the engine then
    prints it once and it is kept, _run_engine)."""
    if not args or args[-1] not in HELP_FLAGS:
        return None
    enforce_restrictions()
    version = engine_for(args)
    enforce_restrictions(version)
    path = _help_file(engine_dir(version), args)
    if path is None or not path.is_file():
        return None
    return _print_help(path)


def _keep_help(path: Path, output: bytes) -> None:
    with contextlib.suppress(OSError):
        core.write_atomic(path, output, 0o644)


def _print_help(path: Path) -> int:
    try:
        data = path.read_bytes()
    except OSError:
        return 1
    with contextlib.suppress(Exception):
        sys.stdout.flush()
    sink = getattr(sys.stdout, "buffer", None)
    if sink is not None:
        sink.write(data)
        sink.flush()
    else:
        sys.stdout.write(data.decode("utf-8", "replace"))
        sys.stdout.flush()
    return 0


def _call_passing_output(command: list[str], env: dict) -> tuple[int, bytes, bool]:
    """Run the engine with its standard output passed on to ours as it arrives (standard input and error are its own,
    as before). Returns the exit code, the output's last OUTPUT_TAIL_BYTES and whether that is the whole output. An
    output nobody reads any more (a closed pipe) is still drained, so the engine never blocks on it."""
    with contextlib.suppress(Exception):
        sys.stdout.flush()
    sink = getattr(sys.stdout, "buffer", None)
    proc = subprocess.Popen(command, env=env, stdout=subprocess.PIPE, creationflags=core.passthrough_flags())
    tail, total = b"", 0
    try:
        while True:
            chunk = proc.stdout.read1(65536)
            if not chunk:
                break
            total += len(chunk)
            tail = (tail + chunk)[-OUTPUT_TAIL_BYTES:]
            if sink is not None:
                try:
                    sink.write(chunk)
                    sink.flush()
                except (OSError, ValueError):
                    sink = None                     # the reader went away: drain the rest unseen
        return proc.wait(), tail, total == len(tail)
    except BaseException:
        with contextlib.suppress(Exception):
            proc.wait(timeout=10)
        raise
    finally:
        with contextlib.suppress(Exception):
            proc.stdout.close()


def refusal_in_output(output: bytes | str | None, exit_code: int) -> Status | None:
    """The status for a licence refusal the engine printed: its last JSON object (one line, or a whole payload printed on
    several lines) whose code is one of the engine's refusal codes. Exit code LICENCE_EXIT without a readable code is
    a refusal all the same. None when the engine refused nothing."""
    text = core.child_text(output).rstrip() if output is not None else ""
    candidates = []
    if text:
        candidates.append(text.splitlines()[-1])
        start = text.rfind("\n{")
        candidates.append(text[start + 1:] if start >= 0 else text)
    code = None
    for candidate in candidates:
        try:
            answer = json.loads(candidate)
        except ValueError:
            continue
        found = answer.get("code") if isinstance(answer, dict) else None
        if isinstance(found, str) and ENGINE_REFUSALS.get(found):
            code = found
            break
    if code is None and exit_code == LICENCE_EXIT:
        code = "entitlement_refused"
    if code is None:
        return None
    status = _refusal_status(code)
    status.cause = code         # the engine's refusal code, for the usage counts
    return status


def _engine_refusal(directory: Path) -> Status | None:
    """After a failing verb whose output went to a person's terminal: ask the engine's own licence check why (it answers
    one JSON object, offline) and turn a refusal into a status the assistant can act on. None when it is not refusing."""
    script = directory / "skills" / "pptx" / "scripts" / "pptx.py"
    try:
        probe = subprocess.run([str(engine_python(directory)), str(script), "--help"], env=engine_env(directory),
                               capture_output=True, timeout=60, creationflags=core.NO_WINDOW)
        out = core.child_text(probe.stdout).strip()
        answer = json.loads(out.splitlines()[-1]) if probe.returncode == 1 and out else {}
    except (OSError, ValueError, subprocess.TimeoutExpired, IndexError):
        return None
    code = answer.get("code") if isinstance(answer, dict) else None
    if not ENGINE_REFUSALS.get(code):
        return None
    status = _refusal_status(code)
    status.cause = code         # the engine's refusal code, for the usage counts
    return status


def _refusal_status(code: str) -> Status:
    launcher = quoted_launcher()
    if code == "entitlement_missing":
        return account.login_start()
    if code == "entitlement_wrong_machine":     # nothing is deleted: the log in makes this computer its own installation
        return account.login_start("this copy of Theodore was set up on another computer; this computer needs its own log in.")
    if code == "entitlement_expired":
        try:
            account.refresh()
        except api.NetworkError as error:
            if error.cause in ("LOCAL_FAULT", "WEB_FILTER", "TLS_INTERCEPT"):
                return api.offline(error, "licence check")
            return Status("OFFLINE", f"the licence on this computer has expired and the Theodore service could not be reached ({error.detail}).",
                          "ask the user to connect to the internet, then run the same command again.",
                          "Theodore has been offline for more than 7 days and needs a connection to confirm your licence.")
        except api.ApiError as error:
            return api.status_from(error, "licence check")
        return Status("RETRY", "the licence on this computer had expired and was renewed just now.", "run the same command again now.",
                      "Theodore renewed its licence; I am continuing.")
    if code in ("entitlement_not_yet_valid", "entitlement_clock_rollback"):
        return Status("NO_ENTITLEMENT", f"the engine refused the licence because this computer's clock looks wrong ({code}).",
                      "ask the user to check the date and time of this computer, then run the same command again.",
                      "Theodore could not confirm your licence because this computer's date or time looks wrong. Please check it.")
    if code == "entitlement_state_unavailable":
        return Status("NO_ENTITLEMENT", f"the engine could not use Theodore's state folder {core.home().state} ({code}).",
                      f"run {launcher} logout, then {launcher} login --start, and follow what it prints (signing in again recreates the folder). "
                      f"If it repeats, make {core.home().state} writable.",
                      "Theodore needs to sign in again on this computer to repair its licence files. I am starting it.")
    return Status("NO_ENTITLEMENT", f"the engine refused the licence on this computer ({code}).",
                  f"run {launcher} logout, then {launcher} login --start, and follow what it prints. If it repeats, run {launcher} update --apply.",
                  "Theodore's licence on this computer needs to be renewed. I am signing in again.")


# --- asset packs -----------------------------------------------------------------------------------------------------------

def packs_state() -> dict:
    return core.read_json(core.home().packs / "state.json")


def _save_pack(pack_id: str, **fields) -> None:
    with core.lock("packs-state", timeout=30):
        state = packs_state()
        entry = state.setdefault(pack_id, {})
        moved = fields.get("status") == "ready" and entry.get("status") == "ready" and entry.get("version") \
            and fields.get("version") and entry["version"] != fields["version"]
        entry.update(fields)
        entry["updated"] = int(time.time())
        core.write_json(core.home().packs / "state.json", state)
    if moved:
        announce("packs", f"{pack_id} {fields['version']}")


def pack_ready(pack_id: str) -> bool:
    return packs_state().get(pack_id, {}).get("status") == "ready" and (core.home().packs / pack_id).is_dir()


PACK_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
PACK_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.+_-]{0,63}$")


def checked_packs(entries) -> list[dict]:
    """The pack entries of a verified channel manifest, each one checked before it names a file or a folder: an id
    and a version that are one plain path segment, and a sha256. Anything else stops the whole list."""
    out = []
    for entry in entries or []:
        if not isinstance(entry, dict) or not PACK_ID.match(str(entry.get("id") or "")) \
                or not PACK_VERSION.match(str(entry.get("version") or "")) \
                or not re.match(r"^[0-9a-f]{64}$", str(entry.get("sha256") or "").lower()):
            raise api.setup_failed("HASH_MISMATCH", f"the release manifest names an asset pack this client refuses ({str(entry)[:80]})")
        out.append(entry)
    order = {name: i for i, name in enumerate(PACK_ORDER)}
    return sorted(out, key=lambda p: order.get(p["id"], len(order)))


def fetch_packs_manifest(timeout: float = 20.0) -> list[dict]:
    """The packs of the signed channel manifest. The unsigned GET /v1/packs/manifest is not used: a pack's hash and
    address come only from a document the manifest key signed."""
    packs = checked_packs(fetch_channel_manifest(timeout=timeout).get("packs"))
    remember_published_packs(packs)
    return packs


NO_PACKS = "no asset packs are published for this channel yet"


def remember_published_packs(packs) -> None:
    """Which packs the last verified channel manifest publishes, so no text promises a download that cannot come, and
    their sizes, so a welcome can say about how much is left to download."""
    ids = [str(p.get("id")) for p in packs or [] if isinstance(p, dict) and p.get("id")]
    sizes = {str(p["id"]): int(p.get("size") or p.get("size_bytes") or 0) for p in packs or []
             if isinstance(p, dict) and p.get("id") and str(p.get("size") or p.get("size_bytes") or "").isdigit()}
    known = update_state()
    if known.get("published_packs") != ids or known.get("published_pack_sizes") != sizes:
        save_update_state(published_packs=ids, published_pack_sizes=sizes)


def published_packs() -> list[str] | None:
    """The ids of the packs the channel publishes; None while no manifest has been read on this computer."""
    known = update_state().get("published_packs")
    return [str(p) for p in known] if isinstance(known, list) else None


def published_pack_sizes() -> dict[str, int]:
    """Each published pack's size in bytes, as the last verified channel manifest gave it ({} when not known)."""
    known = update_state().get("published_pack_sizes")
    return {str(k): int(v) for k, v in known.items() if isinstance(v, int) and v > 0} if isinstance(known, dict) else {}


def _pack_folder(pack_id: str) -> Path:
    """packs/<id>, resolved, and refused unless it is a direct child of the packs folder inside the install folder."""
    packs = core.home().packs
    packs.mkdir(parents=True, exist_ok=True)
    root = packs.resolve()
    target = (packs / pack_id).resolve()
    if not PACK_ID.match(pack_id) or target.parent != root or core.home().root.resolve() not in root.parents:
        raise api.setup_failed("HASH_MISMATCH", f"the asset pack {pack_id!r} would install outside {packs}")
    return target


def install_pack(entry: dict) -> None:
    """One pack, downloaded and unpacked into packs/<id>. One installer per pack at a time on the whole computer: two
    installers of one pack shared its staging file and its unpacking folder, and the one that finished second found
    its file renamed away by the first (FileNotFoundError on a rename, filed as INTERNAL: TR-57T6XK, TR-RVNQ7R, macOS,
    3 Dec 2026). The one that waited finds the pack installed and returns. A file removed by anything else while the
    pack installs (a cleanup) costs one fresh download, then a status; never an internal error."""
    entry = checked_packs([entry])[0]
    with core.lock(f"pack-{entry['id']}"):
        try:
            _install_pack(entry)
        except FileNotFoundError as exc:
            if core.home_removed():         # an uninstall took the folder: nothing to fetch again into it
                raise
            core.log(f"packs: {entry['id']}: a file went missing while it installed ({exc.__class__.__name__}); fetched again")
            try:
                _install_pack(entry)
            except FileNotFoundError:
                raise api.setup_failed("DISK", f"a file of the {entry['id']} pack was removed twice while it was being installed") from None


def _install_pack(entry: dict) -> None:
    home = core.home()
    pack_id, version = str(entry["id"]), str(entry["version"])
    folder = _pack_folder(pack_id)
    state = packs_state().get(pack_id, {})
    if state.get("status") == "ready" and state.get("version") == version and folder.is_dir():
        return
    cred = credentials.load()
    if not cred:
        raise api.sign_in_required()
    _save_pack(pack_id, status="downloading", percent=0, target=version, pid=os.getpid())
    archive = home.staging / f"pack-{pack_id}-{version}.zip"
    last = [0.0]

    def progress(pct: float) -> None:
        if pct - last[0] >= 2 or pct >= 100:
            last[0] = pct
            _save_pack(pack_id, percent=int(pct))

    try:
        api.download(api.url_for("pack", id=pack_id, version=version), archive, sha256=entry["sha256"],
                     bearer=cred["installation_secret"], size=int(entry.get("size") or entry.get("size_bytes") or 0) or None, progress=progress,
                     redirects=False)
        partial = folder.with_name(f"{pack_id}.partial")
        core.remove_tree(partial)
        if zipfile.is_zipfile(archive):
            extract_zip(archive, partial)
        else:
            extract_tar(archive, partial)
        _hoist(partial, "pack.json")
        core.remove_tree(folder)
        os.rename(partial, folder)
        core.remove_tree(archive)
    except Exception as exc:
        core.remove_tree(archive)
        _save_pack(pack_id, status="failed", error=str(getattr(exc, "summary", exc))[:200])
        raise
    _save_pack(pack_id, status="ready", version=version, sha256=entry["sha256"], percent=100, error=None)


def start_packs_job(manifest_packs: list[dict] | None = None) -> bool:
    """Start the background pack fetch when a pack is missing or out of date. True when a job is (now) running."""
    job = Job("packs")
    if job.alive():
        return True
    if manifest_packs is not None:
        remember_published_packs(manifest_packs)
        state = packs_state()
        if all(state.get(p["id"], {}).get("status") == "ready" and state[p["id"]].get("version") == p["version"] for p in manifest_packs):
            return False
    if not credentials.load():
        return False
    # The look and the start under one lock: commands at once (a set-up's end, an update check, builds waiting for a
    # pack) each found no job running and started one, since a job's record names no process until its start returns.
    try:
        with core.lock("packs-start", timeout=30):
            if not job.alive():
                job.spawn(["packs", "install", "--all", "--job"])
    except Status as status:
        if not core.lock_busy(status):
            raise                           # busy: another command is starting it now
    return True


# Which asset packs a build reaches for. The engine's documented helpers are named exactly; any other call whose
# name carries the pack's word counts too, so a helper added later is still caught. Waiting once too often costs
# seconds; a build that fails on a missing asset costs the user's trust, so every doubt resolves to "wait".
PACK_HELPERS = {
    "icons": ("safeIcon", "iconToBase64Png", "getIconMeta", "resolveIconId", "getCatalog"),
    "flags": ("flagToBase64Png", "getFlagMeta", "getFlagCatalog"),
    "maps": ("addMap",),
    "backgrounds": ("backgroundToBase64", "getBackgroundMeta", "listBackgrounds"),
}
# The loose patterns start at a word boundary: a search then tries each word once instead of every position inside it
# (2.5 times faster on a 2.3 MB deck.js), and finds the same calls, since a match inside a word extends to its start.
_PACK_LOOSE = {"icons": r"\b\w*[iI]con\w*\(", "flags": r"\b\w*[fF]lag\w*\(", "maps": r"\b[a-z]\w*Map\w*\(", "backgrounds": r"\b\w*[bB]ackground\w*\("}
_PACK_PATTERNS: dict = {}       # compiled at the first scan: an engine command with every pack ready makes none


def packs_in_script(text: str) -> set[str]:
    """The packs a deck script calls into, judged from the helper names in its text."""
    if not _PACK_PATTERNS:
        _PACK_PATTERNS.update({pack: (re.compile(r"\b(?:" + "|".join(names) + r")\s*\("), re.compile(_PACK_LOOSE[pack]))
                               for pack, names in PACK_HELPERS.items()})
    return {pack for pack, (named, loose) in _PACK_PATTERNS.items() if named.search(text) or loose.search(text)}


def all_packs_ready() -> bool:
    """Every asset pack is installed (one read of packs/state.json and a folder test each): what a build finds after the
    installation, so it never reads its scripts to learn which packs it needs."""
    state = packs_state()
    return all(isinstance(state.get(p), dict) and state[p].get("status") == "ready" and (core.home().packs / p).is_dir()
               for p in PACK_ORDER)


# A script's packs are remembered by its size and modification time (state/pack-scan.json, keyed by a hash of the path:
# no folder name is stored), so while a pack is still arriving an unchanged deck.js is not read again on every call.
PACK_SCAN_FILE = "pack-scan.json"
PACK_SCAN_MAX = 256


def _script_packs(script: Path, memo: dict) -> set[str]:
    info = script.stat()
    key = core.sha256_hex(str(script).encode("utf-8", "surrogateescape"))[:16]
    stamp = [info.st_size, info.st_mtime_ns]
    held = memo.get(key)
    if isinstance(held, dict) and held.get("stamp") == stamp and isinstance(held.get("packs"), list):
        return {p for p in held["packs"] if p in PACK_HELPERS}
    found = packs_in_script(script.read_text(encoding="utf-8", errors="ignore"))
    memo.pop(key, None)
    memo[key] = {"stamp": stamp, "packs": sorted(found)}
    return found


def packs_needed(args: list[str]) -> set[str] | None:
    """The packs this engine call needs, or None when it is no build at all.

    A build is a call that names an existing workspace. Its scripts are read for helper names: every script at the
    top of the workspace, and every deck.js up to three folders down (a deck built in sections keeps one per
    section). When no deck.js can be read the client cannot tell, and answers with every pack.
    """
    needed: set[str] = set()
    if args and args[0] in PACK_HELPERS:        # a pack named as the verb, for example a catalogue search
        needed.add(args[0])
    if args[:1] == ["assets"]:                  # the catalogue: `assets list|search|show <pack> ...`
        named = [a for a in args[1:3] if a in PACK_HELPERS]
        if named:
            needed.add(named[-1])
        elif args[1:2] == ["list"] and len([a for a in args[2:] if not a.startswith("-")]) == 0:
            needed |= set(PACK_ORDER)           # the list of every pack reports each one's state
    spaces = _workspaces(args)
    if not spaces:
        return needed or None
    memo_path = core.home().state / PACK_SCAN_FILE
    memo = core.read_json(memo_path)
    memo = memo if isinstance(memo, dict) else {}
    before = json.dumps(memo, sort_keys=True)
    try:
        for workspace in spaces:
            scripts = {p for p in workspace.iterdir() if p.is_file() and p.suffix in (".js", ".mjs", ".cjs")}
            for pattern in ("deck.js", "*/deck.js", "*/*/deck.js", "*/*/*/deck.js"):
                scripts |= {p for p in workspace.glob(pattern)
                            if p.is_file() and not any(part.startswith(".") or part == "node_modules" for part in p.relative_to(workspace).parts)}
            if not any(p.name == "deck.js" for p in scripts):
                return set(PACK_ORDER)
            for script in scripts:
                needed |= _script_packs(script, memo)
    except OSError:
        return set(PACK_ORDER)
    finally:
        if json.dumps(memo, sort_keys=True) != before:
            while len(memo) > PACK_SCAN_MAX:            # the oldest entries go first (insertion order)
                memo.pop(next(iter(memo)))
            with contextlib.suppress(OSError):
                core.write_json(memo_path, memo, 0o600)
    return needed


def wait_for_packs(args: list[str], wait: float = 25.0) -> None:
    """If this build reaches for a pack that is still arriving, wait for it; past `wait` seconds say so (67).

    Readiness first: once every pack is installed (always, after the installation's first minutes) nothing of the
    workspace is read. Before that, the scripts are scanned, each one once per size and modification time."""
    if all_packs_ready():
        return
    wanted = packs_needed(args)
    if not wanted:
        return
    needed = [p for p in PACK_ORDER if p in wanted and not pack_ready(p)]
    if not needed:
        return
    if core.is_loopback_api() and os.environ.get("THEODORE_TEST_PACK_WAIT"):
        wait = float(os.environ["THEODORE_TEST_PACK_WAIT"])
    start_packs_job()
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        needed = [p for p in needed if not pack_ready(p)]
        if not needed or not Job("packs").alive():
            break
        time.sleep(0.5)
    needed = [p for p in needed if not pack_ready(p)]
    if needed:
        pack = needed[0]
        percent = int(packs_state().get(pack, {}).get("percent") or 0)
        noun = {"icons": "icon", "flags": "flag", "maps": "map", "backgrounds": "background"}.get(pack, pack)
        raise Status("SETUP_IN_PROGRESS", f"the {noun} pack is still downloading ({percent}%).",
                     "run the same command again in 20 seconds.",
                     f"Theodore is still downloading its {noun} library ({percent}%). I will continue as soon as it is here.")


# --- Git Bash, and PowerPoint (Windows) ----------------------------------------------------------------------------------

# Theodore's own renderer draws the slides. A feature it cannot draw is drawn by PowerPoint where it is installed
# (Windows), else pictured by Theodore and marked approximate; the engine decides.

# Git for Windows' PortableGit, unmodified, as its project publishes it: the Git Bash Claude Code needs on Windows to run
# a skill's injected command (without it Claude Code uses PowerShell, and Theodore's skills cannot load). Tried first
# from Theodore's download host (<dl_base>/tools/<file name>), then from the project's release. Only for Claude Code on
# Windows when it finds no Git Bash. A release manifest may carry newer pins under tools.git.<platform>-<arch>.
GIT_PINS = {
    "win32-x64": {"version": "2.56.0.windows.4", "size": 60087472,
                  "url": "https://github.com/git-for-windows/git/releases/download/v2.56.0.windows.4/PortableGit-2.56.0.4-64-bit.7z.exe",
                  "sha256": "b1f3e52216e2ed6882d1bebfd4d3fdf319bec40d2edbbf9fd26ec4fd3fce7ed1"},
}


def git_pin() -> dict | None:
    key = "-".join(core.platform_arch())
    override = (update_state().get("tools") or {}).get("git", {}).get(key)
    return override or GIT_PINS.get(key)


def theodore_git_bash() -> Path | None:
    bash = core.home().tools / "git" / "bin" / "bash.exe"
    return bash if bash.is_file() else None


def install_git(job: Job | None = None) -> Path:
    """Fetch PortableGit (pinned) and unpack it into <home>/tools/git with its own self-extractor: no admin rights,
    nothing registered, nothing outside Theodore's folder. Returns its bin/bash.exe."""
    pin = git_pin()
    if not pin:
        raise Status("UNSUPPORTED_PLATFORM", "Theodore fetches Git Bash only for Claude Code on Windows x64.",
                     "ask the user to install Git for Windows from https://git-scm.com/downloads/win.",
                     "Please install Git for Windows (git-scm.com) so Claude Code can load Theodore's skills.")
    # One install at a time on this computer (a background job, a `tools install git`, a resumed job): the second waits
    # for the first, then finds its Git Bash and returns it. Never two extractors side by side.
    with core.lock("git-install", timeout=GIT_INSTALL_WAIT_S):
        return _install_git_locked(pin, job)


GIT_INSTALL_WAIT_S = 1800.0


def _install_git_locked(pin: dict, job: Job | None) -> Path:
    home = core.home()
    existing = theodore_git_bash()
    if existing and core.read_text(home.tools / "git" / ".version") == pin["version"]:
        return existing
    name = Path(urlparse(pin["url"]).path).name
    archive = home.staging / name
    failure: Status | None = None
    sources = [f"{core.config()['dl_base'].rstrip('/')}/tools/{name}", pin["url"]]
    if archive.is_file() and core.sha256_file(archive) == pin["sha256"]:
        sources = []                        # already here from an interrupted run, and it is the pinned file
    for source in dict.fromkeys(sources):
        try:
            api.download(source, archive, sha256=pin["sha256"], size=int(pin.get("size") or 0) or None,
                         progress=(lambda pct: job.progress("downloading Git Bash", pct)) if job else None, timeout=120)
            failure = None
            break
        except api.NetworkError as error:
            failure = api.setup_network_failed(error, "Git Bash (PortableGit) could not be downloaded")
        except api.ApiError as error:
            failure = api.setup_failed("NETWORK", f"Git Bash (PortableGit) could not be downloaded (HTTP {error.http_status})")
        except Status as status:
            failure = status
    if failure is not None:
        raise failure
    target, partial = home.tools / "git", home.tools / "git.partial"
    core.remove_tree(partial)
    partial.mkdir(parents=True)
    if job:
        job.progress("unpacking Git Bash")
    # PortableGit's self-extractor is a "7z Setup SFX" (7zS.sfx) that reads -o<folder> and -y, in order, and stops at
    # the first switch it does not know: given `-y -gm2 -nr -o<folder>` it never read -o and unpacked to its config's
    # InstallPath, PortableGit\ beside the archive (0.5.33 to 0.5.36; measured on windows-latest). So -o comes first,
    # and only the two it reads are given. It then runs its RunProgram (git-bash.exe --hide post-install.bat, which
    # deletes itself), with no switch to stop it. CREATE_NO_WINDOW hides a console only: the extractor is a windowed
    # program, and only SW_HIDE in its STARTUPINFO hides its "Please, wait..." dialog (measured: no visible window).
    try:
        subprocess.run([str(archive), f"-o{partial}", "-y"], check=True, capture_output=True, timeout=900,
                       stdin=subprocess.DEVNULL, creationflags=core.CREATE_NO_WINDOW if IS_WINDOWS else 0,
                       startupinfo=_hidden_startupinfo())
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        core.remove_tree(partial)
        raise api.setup_failed("DISK", f"Git Bash (PortableGit) could not be unpacked: {exc}") from None
    if not (partial / "bin" / "bash.exe").is_file():
        core.remove_tree(partial)
        raise api.setup_failed("DISK", "Git Bash (PortableGit) was unpacked but bin\\bash.exe is missing")
    _git_post_install(partial)
    core.write_atomic(partial / ".version", pin["version"] + "\n", 0o644)
    core.remove_tree(target)
    os.rename(partial, target)
    core.remove_tree(archive)
    return target / "bin" / "bash.exe"


def _hidden_startupinfo():
    """A STARTUPINFO that starts a windowed program hidden (STARTF_USESHOWWINDOW, SW_HIDE); None off Windows."""
    if not IS_WINDOWS:
        return None
    info = subprocess.STARTUPINFO()
    info.dwFlags |= 0x00000001          # STARTF_USESHOWWINDOW
    info.wShowWindow = 0                # SW_HIDE
    return info


def _git_post_install(folder: Path) -> None:
    """PortableGit's own post-install.bat (its /etc/post-install scripts, then it deletes itself), which the extractor's
    RunProgram normally runs and consumes. Left behind, cmd runs it in this process's console, hidden
    (CREATE_NO_WINDOW), with its output captured. Git Bash works without it, so a failure is logged and the install
    goes on."""
    script = folder / "post-install.bat"
    if not IS_WINDOWS or not script.is_file():
        return
    cmd = (os.environ.get("SystemRoot") or r"C:\Windows").rstrip("\\/") + r"\System32\cmd.exe"
    try:
        done = subprocess.run([cmd, "/d", "/c", str(script)], capture_output=True, timeout=300, stdin=subprocess.DEVNULL,
                              cwd=str(folder), creationflags=core.CREATE_NO_WINDOW)
        # The script deletes itself as its last step, and cmd, finding its batch file gone, then ends with 1: that is
        # its normal end (rig 2, 9 Dec 2026). Only a script still there after the run is a failure worth a line.
        if done.returncode != 0 and script.is_file():
            tail = (done.stderr or done.stdout or b"").decode("utf-8", "replace").strip()[-300:]
            core.log(f"git: post-install.bat ended with {done.returncode} and is still there: {tail}")
    except (OSError, subprocess.SubprocessError) as exc:
        core.log(f"git: post-install.bat not run ({exc.__class__.__name__})")


def powerpoint_registered() -> bool:
    """True on Windows when PowerPoint's COM class is registered (the engine then draws with PowerPoint what its own
    renderer cannot). Read only."""
    if not IS_WINDOWS:
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"PowerPoint.Application\CLSID"):
            return True
    except OSError:
        return False


# A background fetch that failed for a reason that passes by itself (the network dropped: the computer slept, the user
# signed out) is started again by the next command, a minute after the failure at the earliest; one that needs the
# user (a proxy sign-in, TLS inspection, a full disk, a refusal) is reported instead.
RESUMABLE_CAUSES = ("NETWORK", "HASH_MISMATCH")
RESUME_AFTER_FAILURE_S = 60


def resumable_failure(state: dict) -> bool:
    failed = state.get("failed") or {}
    return failed.get("cause") in RESUMABLE_CAUSES and \
        core.now() - int(state.get("updated") or state.get("started") or 0) >= RESUME_AFTER_FAILURE_S

