"""Where the installation credential lives (design section 9).

macOS: the login keychain through /usr/bin/security (no prompt when the Python path changes).
Windows: a file protected with DPAPI for the current user.
Elsewhere, and when the keychain cannot be used (for example over SSH): a 0600 file under state/.

The credential is {"installation_id", "installation_secret"} and, from 0.3.9, "device_key": the installation's P-256
private key (device.py), kept in the same store so it is protected and deleted with the credential. None of it is
ever printed or logged.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

from . import core

hashlib = core.LazyModule("hashlib")

SERVICE = "ai.theodoreand.theodore"
SECURITY = "/usr/bin/security"
KEYCHAIN_TIMEOUT_S = 10         # a keychain that shows a system dialog never answers: no call may wait for it
KEYCHAIN_SKIP_S = 86400


def _skip_marker() -> Path:
    return core.home().state / "keychain-unavailable"


def _tombstone() -> Path:
    """The keychain item of this home holds a credential that must not be used again (it was revoked or signed out,
    and deleting the item failed or timed out). While it exists the item is never read, and every load tries to delete
    it again; a successful keychain store replaces the item and removes the tombstone."""
    return core.home().state / "keychain-revoked"


def _holds_marker() -> Path:
    """Written when a credential is stored in the keychain, removed when its deletion is confirmed: whether an item of
    ours may be there, which a keychain that does not answer cannot tell."""
    return core.home().state / "keychain-holds"


def _keychain_skipped() -> bool:
    try:
        return 0 <= core.now() - _skip_marker().stat().st_mtime <= KEYCHAIN_SKIP_S
    except OSError:
        return False


def _security(arguments: list[str], command: str | None = None):
    """One call of /usr/bin/security with a time limit. None when it did not answer: the keychain is then left
    alone for a day (the 0600 file is used instead) and one line on standard error says so."""
    if _keychain_skipped():
        return None
    try:
        return subprocess.run([SECURITY, *arguments], input=command, text=True, capture_output=True, timeout=KEYCHAIN_TIMEOUT_S,
                              **({} if command is not None else {"stdin": subprocess.DEVNULL}))
    except subprocess.TimeoutExpired:
        with contextlib.suppress(OSError):
            core.write_atomic(_skip_marker(), str(int(core.now())), 0o600)
        print(f"theodore: the macOS keychain did not answer within {KEYCHAIN_TIMEOUT_S} seconds (a system dialog may be waiting); "
              "the sign-in is kept in a file only this user can read instead.", file=sys.stderr, flush=True)
        return None
    except OSError:
        return None


def _service_base() -> str:
    return str(core.running_stamp().get("api_base") or "").strip().rstrip("/")


def _account() -> str:
    """One item per Theodore folder and service: a staging build can never read a production credential, even in a
    folder a production installation left behind. The launchers' bare uninstall computes the same name."""
    return "installation-" + hashlib.sha256(f"{core.home().root}\n{_service_base()}".encode("utf-8")).hexdigest()[:12]


def _account_for(service: str) -> str:
    return "installation-" + hashlib.sha256(f"{core.home().root}\n{service}".encode("utf-8")).hexdigest()[:12]


def _legacy_account() -> str:
    """The name an earlier client used (the folder alone): never read, only deleted."""
    return "installation-" + hashlib.sha256(str(core.home().root).encode("utf-8")).hexdigest()[:12]


def _file() -> Path:
    return core.home().state / "credentials"


def _keychain_args() -> list[str]:
    # Test seam: a keychain file of the test's own, honoured only when the API base is a loopback address.
    path = os.environ.get("THEODORE_TEST_KEYCHAIN")
    return [path] if path and core.is_loopback_api() else []


def backend() -> str:
    choice = os.environ.get("THEODORE_CREDENTIAL_STORE", "").lower()
    if choice in ("file", "keychain", "dpapi"):
        return choice
    if sys.platform == "darwin" and os.path.exists(SECURITY):
        return "keychain"
    if core.IS_WINDOWS:
        return "dpapi"
    return "file"


def _dpapi(data: bytes, protect: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    source = Blob(len(data), ctypes.cast(ctypes.create_string_buffer(data, len(data)), ctypes.POINTER(ctypes.c_char)))
    target = Blob()
    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    func = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    if not func(ctypes.byref(source), None, None, None, None, 0x01, ctypes.byref(target)):  # CRYPTPROTECT_UI_FORBIDDEN
        raise OSError("DPAPI call failed")
    try:
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        kernel32.LocalFree(target.pbData)


def _keychain_store(secret: str) -> bool:
    # The command goes through stdin (`security -i`), so the secret never appears in a process argument list.
    # The value is base64url text, so it needs no quoting inside the command line.
    encoded = base64.urlsafe_b64encode(secret.encode("utf-8")).decode("ascii")
    command = f'add-generic-password -a "{_account()}" -s "{SERVICE}" -l "Theodore" -w "{encoded}" -U'
    for extra in _keychain_args():
        command += f' "{extra}"'
    done = _security(["-i"], command + "\n")
    return done is not None and done.returncode == 0 and "error" not in (done.stderr or "").lower()


def _keychain_load(account: str | None = None) -> str | None:
    done = _security(["find-generic-password", "-a", account or _account(), "-s", SERVICE, "-w", *_keychain_args()])
    if done is None or done.returncode != 0 or not done.stdout.strip():
        return None
    try:
        return base64.urlsafe_b64decode(done.stdout.strip()).decode("utf-8")
    except ValueError:
        return None


def _keychain_delete() -> bool:
    """True when no item is left: deleted, or there was none (security exits 44 for "not found"). A keychain left
    alone after a timeout cannot confirm it: True only when no credential was ever stored there (no holds marker).
    A deletion that is not confirmed leaves the tombstone, so the old item is never used again."""
    if _keychain_skipped():         # nothing can be confirmed: an item known or suspected to be there stays tombstoned
        gone = not _holds_marker().exists() and not _tombstone().exists()
    else:
        # This build's item, the item of the service the folder records (another service's folder being uninstalled),
        # And the item of an earlier client.
        accounts = [_account()]
        recorded = core.home_environment()
        if recorded and recorded != _service_base():
            accounts.append(_account_for(recorded))
        accounts.append(_legacy_account())
        gone = True
        for account in accounts:
            done = _security(["delete-generic-password", "-a", account, "-s", SERVICE, *_keychain_args()])
            if done is None or done.returncode not in (0, 44):
                gone = False
                break
    if gone:
        core.remove_tree(_tombstone())
        core.remove_tree(_holds_marker())
    else:
        with contextlib.suppress(OSError):
            core.write_atomic(_tombstone(), str(int(core.now())), 0o600)
    return gone


def _migrate_legacy_item() -> str | None:
    """A sign-in kept by an earlier client (the item named by the folder alone) is moved, not stranded, but only
    when this folder's recorded service is this build's: then it can only be this service's credential. Write the new
    item, read it back, then delete the old one; if the move fails the credential is still used for this run. With
    another service's record it is never read."""
    own = _service_base()
    if not own or core.home_environment() != own:
        return None
    raw = _keychain_load(_legacy_account())
    if raw is None:
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    if not (isinstance(value, dict) and value.get("installation_id") and value.get("installation_secret")):
        return None
    core.register_secret(value["installation_secret"])
    payload = json.dumps({"installation_id": value["installation_id"], "installation_secret": value["installation_secret"],
                          "api_base": own}, separators=(",", ":"))
    if _keychain_store(payload) and _keychain_load() is not None:
        with contextlib.suppress(OSError):
            core.write_atomic(_holds_marker(), str(int(core.now())), 0o600)
        _security(["delete-generic-password", "-a", _legacy_account(), "-s", SERVICE, *_keychain_args()])
        core.log("the keychain sign-in was moved to its per-service item")
    return payload


def store(installation_id: str, installation_secret: str, device_key: str | None = None) -> str:
    """Save the credential (with the installation's device key when given). Returns the backend that holds it."""
    _forget_kept()
    value = {"installation_id": installation_id, "installation_secret": installation_secret, "api_base": _service_base()}
    if device_key:
        core.register_secret(device_key)
        value["device_key"] = device_key
    payload = json.dumps(value, separators=(",", ":"))
    kind = backend()
    if kind == "keychain":
        if _keychain_store(payload):
            core.write_atomic(_holds_marker(), str(int(core.now())), 0o600)
            core.remove_tree(_tombstone())          # the item now holds this credential, not the revoked one
            core.remove_tree(_file())
            return "keychain"
        kind = "file"  # locked or unavailable keychain (for example an SSH session): fall back to the 0600 file
        _keychain_delete()  # an older item must not win later; when the keychain refuses this too, load() prefers the file
    if kind == "dpapi":
        core.write_atomic(_file(), b"DPAPI1" + _dpapi(payload.encode("utf-8"), True), 0o600)
        return "dpapi"
    core.write_atomic(_file(), payload, 0o600)
    return "file"


# The tool server (one process for a whole assistant session) keeps the credential in memory once read (keep_in_memory):
# on a Mac each read is a keychain process (21 to 62 ms, two per guide call before 0.4.34), on Windows a DPAPI call. It
# is read again when this process stores or deletes one, and when another process did: the stamp of the files that
# change with every store and delete (the 0600 file, the keychain markers) differs from the one it was read under.
_KEEP = False
_KEPT: tuple | None = None          # (stamp, credential or None)
_KEPT_LOCK = threading.Lock()


def keep_in_memory() -> None:
    global _KEEP
    _KEEP = True


def _forget_kept() -> None:
    global _KEPT
    with _KEPT_LOCK:
        _KEPT = None


def _stamp() -> tuple:
    out = []
    for path in (_file(), _holds_marker(), _tombstone(), _skip_marker()):
        try:
            info = os.stat(path)
            out.append((info.st_mtime_ns, info.st_size, info.st_ino))
        except OSError:
            out.append(None)
    return (core.home().root, _service_base(), *out)


def load() -> dict | None:
    global _KEPT
    if not _KEEP:
        return _load()
    stamp = _stamp()
    with _KEPT_LOCK:
        if _KEPT is not None and _KEPT[0] == stamp:
            return dict(_KEPT[1]) if _KEPT[1] else None
    found = _load()
    with _KEPT_LOCK:
        _KEPT = (stamp, dict(found) if found else None)
    return found


def _load() -> dict | None:
    # The file wins when it exists: a successful keychain store deletes it, so a file beside a keychain item is
    # always the newer credential (saved while the keychain was locked).
    raw: str | None = None
    if backend() == "keychain" and _tombstone().exists():
        _keychain_delete()          # retried on every run until it is confirmed; the item is never read meanwhile
    elif backend() == "keychain" and not _file().exists():
        raw = _keychain_load()
        if raw is None:
            raw = _migrate_legacy_item()
        if raw and not _holds_marker().exists():          # stored by a client from before the marker
            with contextlib.suppress(OSError):
                core.write_atomic(_holds_marker(), str(int(core.now())), 0o600)
    if raw is None and _file().exists():
        try:
            data = _file().read_bytes()
            raw = _dpapi(data[6:], False).decode("utf-8") if data.startswith(b"DPAPI1") else data.decode("utf-8")
        except (OSError, ValueError):
            raw = None
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    if isinstance(value, dict) and value.get("installation_id") and value.get("installation_secret"):
        core.register_secret(value["installation_secret"])
        if value.get("api_base") and str(value["api_base"]).rstrip("/") != _service_base():
            return None             # another service's credential (a folder it left behind): never used here
        loaded = {"installation_id": value["installation_id"], "installation_secret": value["installation_secret"]}
        if isinstance(value.get("device_key"), str) and value["device_key"]:
            core.register_secret(value["device_key"])
            loaded["device_key"] = value["device_key"]
        return loaded
    return None


def has_local_record() -> bool:
    """Whether this home has a sign-in record, even if its secret cannot be read."""
    return any(path.exists() for path in (_file(), _holds_marker(), _tombstone(), core.home().state / "activation.pending"))


def delete() -> bool:
    """Remove the credential. False when the keychain item could not be deleted (it is then still there)."""
    _forget_kept()
    gone = _keychain_delete() if backend() == "keychain" else True
    core.remove_tree(_file())
    return gone and not _file().exists()


def hardware() -> str:
    """Where the credential (and so the device key) is kept, as the binding route names it: keychain, dpapi or file."""
    kind = backend()
    if kind == "keychain" and _file().exists():
        return "file"
    return kind if kind in ("keychain", "dpapi") else "file"


def describe() -> str:
    kind = backend()
    if kind == "keychain" and _file().exists():
        return "file (0600; the keychain was not available)"
    return {"keychain": "macOS keychain", "dpapi": "DPAPI-protected file", "file": "file (0600)"}[kind]
