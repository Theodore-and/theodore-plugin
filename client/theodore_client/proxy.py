"""Resolve one destination under the caller's effective proxy settings."""
from __future__ import annotations

import atexit
import ctypes
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import proxy_bypass_environment

TTL = 60
CAPACITY = 128
HELPERS = Path(__file__).parent


@dataclass(frozen=True)
class Route:
    # None in choices is an OS-authorized DIRECT route. A resolver failure has no choices.
    choices: tuple[str | None, ...] = field(default=(None,), repr=False)
    native: str = ""
    config_host: str = ""
    failed: bool = False
    source: str = ""
    static: bool = False


def endpoint(proxy: str | None) -> str:
    if not proxy:
        return ""
    try:
        parts = urlsplit(proxy if "://" in proxy else "//" + proxy)
        host, port = parts.hostname, parts.port
        if host and re.fullmatch(r"[A-Za-z0-9.:%_-]+", host):
            host = f"[{host}]" if ":" in host else host
            return f"{host}:{port}" if port else host
    except ValueError:
        pass
    return ""


def proxy_url(value: str) -> str:
    parts = urlsplit(value)
    if (parts.scheme not in ("http", "https", "socks4", "socks4a", "socks5", "socks5h")
            or parts.username is not None or not endpoint(value)
            or parts.path not in ("", "/") or parts.query or parts.fragment):
        raise ValueError("invalid system proxy endpoint")
    return f"{parts.scheme}://{endpoint(value)}"


def _env_overrides(url, env):
    # urllib's lower-case values win, including an explicitly empty value.
    proxies = {}
    for name, value in env.items():
        if value and name.lower().endswith("_proxy"):
            proxies[name.lower()[:-6]] = value
    if "REQUEST_METHOD" in env:
        proxies.pop("http", None)
    for name, value in env.items():
        if name.endswith("_proxy") and name == name.lower():
            if value:
                proxies[name[:-6]] = value
            else:
                proxies.pop(name[:-6], None)
    parts = urlsplit(url)
    host = parts.netloc.rsplit("@", 1)[-1]
    if proxy_bypass_environment(host, proxies):
        return Route(source="env", static=True)
    # urllib has always selected the environment proxy by scheme.
    if value := proxies.get(parts.scheme) or proxies.get("all"):
        return Route((value if "://" in value else "http://" + value,), source="env")
    return None


def _remaining(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("proxy deadline expired")
    return left


def windows_command(interop=False):
    if interop and sys.platform != "win32":
        return ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive"]
    root = os.environ.get("SystemRoot", r"C:\Windows")
    return [str(Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"),
            "-NoLogo", "-NoProfile", "-NonInteractive"]


class _WSLResolver:
    """A single interactive-user resolver for WSL. An exchange owns the pipes until it finishes."""
    def __init__(self):
        self.lock = threading.Lock()
        self._start_lock = threading.Lock()
        self._stopping = False
        self.child = None

    def close(self):
        child = self.child
        if child is not None:
            # Keep the child visible to process shutdown until it has been reaped.
            try:
                if child.poll() is None:
                    child.kill()
                child.wait()
            finally:
                self.child = None
            child.stdin.close()
            child.stdout.close()

    def stop(self, deadline):
        """At process exit, stop the helper even if an exchange owns its pipes."""
        self._stopping = True
        if not self._start_lock.acquire(timeout=max(0, deadline - time.monotonic())):
            return
        try:
            child = self.child
        finally:
            self._start_lock.release()
        if child is not None:
            if child.poll() is None:
                child.kill()
            # Process exit closes the pipe descriptors; closing the buffered streams here could wait on the exchange.
            child.wait(timeout=max(0, deadline - time.monotonic()))

    def _start(self, env):
        with self._start_lock:
            if self._stopping:
                raise TimeoutError("Windows proxy resolver is shutting down")
            if self.child is None:
                import base64
                interop = sys.platform != "win32"
                script = (HELPERS / "proxy-windows.ps1.txt").read_text(encoding="utf-8")
                encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
                self.child = subprocess.Popen(windows_command(interop) + ["-EncodedCommand", encoded],
                                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                              stderr=subprocess.DEVNULL, env=dict(env),
                                              creationflags=0x08000000 if os.name == "nt" else 0)
            if self._stopping:   # shutdown may have started during Popen; resolve's error path stops the child too
                raise TimeoutError("Windows proxy resolver is shutting down")
            return self.child

    def resolve(self, url, pac, env, deadline):
        if not self.lock.acquire(timeout=_remaining(deadline)):
            raise TimeoutError("proxy resolver busy")
        worker = None
        try:
            child = self._start(env)
            answer = queue.Queue(1)
            payload = json.dumps({"url": url, "pac": pac, "ms": int(_remaining(deadline) * 1000)}).encode("ascii")

            def exchange():
                try:
                    child.stdin.write(payload + b"\n")
                    child.stdin.flush()
                    answer.put(json.loads(child.stdout.readline(65536)))
                except (OSError, ValueError) as exc:
                    answer.put(exc)

            worker = threading.Thread(target=exchange, daemon=True)
            worker.start()
            result = answer.get(timeout=max(0, deadline - time.monotonic()))
            if isinstance(result, Exception):
                raise result
            return result
        except (queue.Empty, OSError, ValueError) as error:
            self.close()
            if worker is not None:
                worker.join()
            if isinstance(error, FileNotFoundError):
                raise  # WSL without interop can still use Linux policy when no PAC was configured.
            raise TimeoutError("Windows proxy resolution failed") from None
        finally:
            self.lock.release()


_windows = _WSLResolver()
atexit.register(_windows.close)


def stop_wsl_resolver(deadline):
    _windows.stop(deadline)


@lru_cache(maxsize=1)
def _mac():
    # Property-list conversion avoids PyObjC and keeps static routing in-process.
    import plistlib
    cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    net = ctypes.CDLL("/System/Library/Frameworks/CFNetwork.framework/CFNetwork")
    P = ctypes.c_void_p

    def bind(lib, name, args, result):
        fn = getattr(lib, name)
        fn.argtypes, fn.restype = args, result
        return fn

    release = bind(cf, "CFRelease", [P], None)
    data = bind(cf, "CFPropertyListCreateData", [P, P, ctypes.c_long, ctypes.c_ulong, P], P)
    length = bind(cf, "CFDataGetLength", [P], ctypes.c_long)
    pointer = bind(cf, "CFDataGetBytePtr", [P], P)
    urlref = bind(cf, "CFURLCreateWithBytes", [P, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint, P], P)
    settings = bind(net, "CFNetworkCopySystemProxySettings", [], P)
    select = bind(net, "CFNetworkCopyProxiesForURL", [P, P], P)

    def decode(ref):
        blob = data(None, ref, 200, 0, None)
        if not blob:
            raise ValueError("unreadable macOS proxy settings")
        try:
            return ctypes.string_at(pointer(blob), length(blob))
        finally:
            release(blob)

    def resolve(url=None):
        config = settings()
        if not config:
            return b""
        try:
            if url is None:
                return decode(config)
            raw = url.encode("utf-8")
            target = urlref(None, raw, len(raw), 0x08000100, None)
            if not target:
                raise ValueError("invalid destination")
            try:
                choices = select(target, config)
                try:
                    return plistlib.loads(decode(choices))
                finally:
                    if choices:
                        release(choices)
            finally:
                release(target)
        finally:
            release(config)

    return resolve


def _mac_query(url=None):
    return _mac()(url)


_mac_settings = _mac_query if sys.platform == "darwin" else None


_windows_epoch = 0
_windows_watches = []


def cancel_windows_network_watches():
    for cancel, handle, _callback in _windows_watches[:]:
        cancel(handle)


@lru_cache(maxsize=1)
def _watch_windows_network():
    notify = ctypes.WinDLL("iphlpapi").NotifyIpInterfaceChange
    callback_type = ctypes.WINFUNCTYPE(None, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int)

    @callback_type
    def changed(_context, _row, _kind):
        global _windows_epoch
        _windows_epoch += 1

    notify.argtypes = (ctypes.c_ushort, callback_type, ctypes.c_void_p, ctypes.c_ubyte,
                       ctypes.POINTER(ctypes.c_void_p))
    notify.restype = ctypes.c_ulong
    handle = ctypes.c_void_p()
    if not notify(0, changed, None, 0, ctypes.byref(handle)):
        cancel = ctypes.WinDLL("iphlpapi").CancelMibChangeNotify2
        cancel.argtypes = (ctypes.c_void_p,)
        cancel.restype = ctypes.c_ulong
        _windows_watches.append((cancel, handle, changed))
        atexit.register(cancel, handle)
        return changed  # keep the native callback alive until registration is cancelled
    return None


def _windows_generation():
    # The registry timestamps also change when user or machine proxy policy is edited on the same network.
    _watch_windows_network()
    import winreg
    settings = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
    generation = [_windows_epoch]
    for root, path in ((winreg.HKEY_CURRENT_USER, settings),
                       (winreg.HKEY_CURRENT_USER, settings + r"\Connections"),
                       (winreg.HKEY_LOCAL_MACHINE, settings + r"\Connections")):
        try:
            with winreg.OpenKey(root, path) as key:
                generation.append(winreg.QueryInfoKey(key)[2])
        except OSError:
            generation.append(0)
    return tuple(generation)


def _mac_route(url, generation):
    import plistlib
    if not generation:
        return Route(static=True)
    settings = plistlib.loads(generation)
    # Scoped configurations may carry automatic policy even if the top level has none.
    supplemental = settings.get("__SUPPLEMENTAL__", [])
    if isinstance(supplemental, dict):
        supplemental = supplemental.values()
    for item in (settings, *settings.get("__SCOPED__", {}).values(), *supplemental):
        if item.get("ProxyAutoConfigEnable") or item.get("ProxyAutoDiscoveryEnable"):
            return Route(native="mac", config_host=endpoint(item.get("ProxyAutoConfigURLString")), source="mac")
    choices = []
    for entry in _mac_settings(url):
        kind = entry.get("kCFProxyTypeKey")
        if kind == "kCFProxyTypeNone":
            choices.append(None)
        elif kind in ("kCFProxyTypeHTTP", "kCFProxyTypeHTTPS", "kCFProxyTypeSOCKS"):
            # HTTPS in the settings describes destinations, not TLS to the proxy.
            scheme = "socks5h" if kind == "kCFProxyTypeSOCKS" else "http"
            host = entry["kCFProxyHostNameKey"]
            host = f"[{host}]" if ":" in host else host
            choices.append(proxy_url(f"{scheme}://{host}:{entry['kCFProxyPortNumberKey']}"))
        elif kind in ("kCFProxyTypeAutoConfigurationURL", "kCFProxyTypeAutoConfigurationJavaScript"):
            return Route(native="mac", config_host=endpoint(entry.get("kCFProxyAutoConfigurationURLKey")),
                         source="mac")
    return Route(tuple(choices), source="mac", static=True) if choices else Route((), failed=True)


def _discover(url, env, deadline, generation):
    if sys.platform == "win32":
        from .proxy_winhttp import resolver
        return resolver().resolve(url, generation, deadline)
    pac = env.get("WSL_PAC_URL", "")
    if pac or env.get("WSL_INTEROP") or env.get("WSL_DISTRO_NAME"):
        try:
            result = _windows.resolve(url, pac, env, deadline)
            config_host = endpoint(result.get("pac") or pac)
            if result.get("failed"):
                return Route((), failed=True, config_host=config_host)
            choices = tuple(proxy_url(p) if p else None for p in result["routes"])
            if not choices:
                return Route((), failed=True, config_host=config_host)
            return Route(choices, source="windows", config_host=config_host, static=bool(result.get("static")),
                         native="wsl" if any(choices) else "")
        except FileNotFoundError:
            if pac:
                return Route((), failed=True, config_host=endpoint(pac))
    if _mac_settings is not None:
        return _mac_route(url, generation)
    # GIO is optional. Use it only when the distribution already provides its Python binding.
    try:
        from gi.repository import Gio
    except (ImportError, ValueError):
        return Route(static=True)
    resolver = Gio.ProxyResolver.get_default()
    if resolver.__gtype__.name == "GDummyProxyResolver":
        return Route(static=True)
    cancellable = Gio.Cancellable()
    timer = threading.Timer(_remaining(deadline), cancellable.cancel)
    timer.start()
    try:
        choices = resolver.lookup(url, cancellable)
        return Route(tuple(None if p == "direct://" else proxy_url(p) for p in choices), source="gio")
    finally:
        timer.cancel()


_lock = threading.Lock()
_cache = OrderedDict()
_pending = {}


def _key(url, env):
    values = tuple(sorted((k, v) for k, v in env.items() if k.lower().endswith("_proxy")
                          or k in ("WSL_PAC_URL", "WSL_INTEROP", "WSL_DISTRO_NAME", "REQUEST_METHOD")))
    # Keep signed queries and credentials out of cache keys and out of diagnostics.
    import hashlib
    return hashlib.sha256(repr((url, values)).encode("utf-8", "surrogatepass")).digest()


def invalidate(url=None, caller_env=None):
    with _lock:
        if url is None:
            _cache.clear()
        else:
            env = caller_env if caller_env is not None else os.environ
            _cache.pop(_key(url, env), None)
            _cache.pop(_key(_site(url), env), None)


def _site(url):
    parts = urlsplit(url)
    return parts.scheme, parts.netloc.rsplit("@", 1)[-1]


def route_for(url, caller_env, deadline):
    if override := _env_overrides(url, caller_env):
        return override
    key = _key(url, caller_env)
    static_key = _key(_site(url), caller_env)
    try:
        generation = (_mac_settings() if _mac_settings is not None else
                      _windows_generation() if sys.platform == "win32" else None)
    except (ValueError, OSError):
        return Route((), failed=True)
    while True:
        with _lock:
            for cache_key in (key, static_key):
                hit = _cache.get(cache_key)
                if hit and hit[0] == generation and time.monotonic() < hit[1]:
                    _cache.move_to_end(cache_key)
                    return hit[2]
            pending = _pending.get(key)
            if pending is None:
                pending = _pending[key] = threading.Event()
                break
        if not pending.wait(max(0, deadline - time.monotonic())):
            return Route((), failed=True, config_host=endpoint(caller_env.get("WSL_PAC_URL")))
    result = Route((), failed=True, config_host=endpoint(caller_env.get("WSL_PAC_URL")))
    try:
        _remaining(deadline)
        result = _discover(url, caller_env, deadline, generation)
    except Exception:
        # Native exceptions can contain the full destination and credentials.
        pass
    finally:
        with _lock:
            cache_key = static_key if result.static else key
            _cache[cache_key] = (generation, time.monotonic() + (1 if result.failed else TTL), result)
            _cache.move_to_end(cache_key)
            if len(_cache) > CAPACITY:
                _cache.popitem(last=False)
            _pending.pop(key).set()
    return result
