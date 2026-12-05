"""Windows user, PAC, WPAD and machine proxy policy through WinHTTP."""
from __future__ import annotations

import ctypes
import fnmatch
import re
import threading
import time
from concurrent.futures import Future
from functools import lru_cache
from urllib.parse import urlsplit

from .proxy import TTL, Route, _remaining, endpoint, proxy_url

DWORD = ctypes.c_uint32
BOOL = ctypes.c_int32
PTR = ctypes.c_void_p
WSTRING = ctypes.c_wchar_p

WINHTTP_ACCESS_TYPE_NO_PROXY = 1
WINHTTP_AUTOPROXY_AUTO_DETECT = 1
WINHTTP_AUTOPROXY_CONFIG_URL = 2
WINHTTP_AUTO_DETECT_TYPE_DHCP = 1
WINHTTP_AUTO_DETECT_TYPE_DNS_A = 2
ERROR_FILE_NOT_FOUND = 2
ERROR_WINHTTP_AUTODETECTION_FAILED = 12180


class UserConfig(ctypes.Structure):
    _fields_ = [("detect", BOOL), ("pac", PTR), ("proxy", PTR), ("bypass", PTR)]


class ProxyInfo(ctypes.Structure):
    _fields_ = [("access", DWORD), ("proxy", PTR), ("bypass", PTR)]


class AutoProxyOptions(ctypes.Structure):
    _fields_ = [("flags", DWORD), ("detect", DWORD), ("pac", WSTRING),
                ("reserved", PTR), ("reserved_flags", DWORD), ("auto_logon", BOOL)]


def auto_options(pac):
    # An explicit PAC takes precedence. WinHTTP requires a null pointer for WPAD
    # and zero discovery flags when a PAC URL is provided.
    if pac:
        return AutoProxyOptions(flags=WINHTTP_AUTOPROXY_CONFIG_URL, pac=pac)
    return AutoProxyOptions(flags=WINHTTP_AUTOPROXY_AUTO_DETECT,
                            detect=WINHTTP_AUTO_DETECT_TYPE_DHCP | WINHTTP_AUTO_DETECT_TYPE_DNS_A)


class WinHTTP:
    def __init__(self):
        library = ctypes.WinDLL("winhttp", use_last_error=True)
        kernel = ctypes.WinDLL("kernel32")

        def bind(lib, name, result, *args):
            fn = getattr(lib, name)
            fn.restype, fn.argtypes = result, args
            return fn

        self.user_config = bind(library, "WinHttpGetIEProxyConfigForCurrentUser", BOOL, ctypes.POINTER(UserConfig))
        self.machine_config = bind(library, "WinHttpGetDefaultProxyConfiguration", BOOL, ctypes.POINTER(ProxyInfo))
        self.open = bind(library, "WinHttpOpen", PTR, WSTRING, DWORD, WSTRING, WSTRING, DWORD)
        self.close = bind(library, "WinHttpCloseHandle", BOOL, PTR)
        self.timeouts = bind(library, "WinHttpSetTimeouts", BOOL, PTR, BOOL, BOOL, BOOL, BOOL)
        self.get_proxy = bind(library, "WinHttpGetProxyForUrl", BOOL, PTR, WSTRING,
                              ctypes.POINTER(AutoProxyOptions), ctypes.POINTER(ProxyInfo))
        self.free = bind(kernel, "GlobalFree", PTR, PTR)

    def strings(self, *pointers):
        try:
            return tuple(ctypes.wstring_at(p) if p else "" for p in pointers)
        finally:
            for ptr in pointers:
                if ptr:
                    self.free(ptr)

    def user(self):
        info = UserConfig()
        ok = self.user_config(ctypes.byref(info))
        error = ctypes.get_last_error() if not ok else 0
        pac, servers, bypass = self.strings(info.pac, info.proxy, info.bypass)
        if error and error != ERROR_FILE_NOT_FOUND:
            raise ctypes.WinError(error)
        return bool(info.detect), pac, servers, bypass

    def machine(self):
        info = ProxyInfo()
        ok = self.machine_config(ctypes.byref(info))
        error = ctypes.get_last_error() if not ok else 0
        servers, bypass = self.strings(info.proxy, info.bypass)
        if not ok:
            raise ctypes.WinError(error)
        return ("", "") if info.access == WINHTTP_ACCESS_TYPE_NO_PROXY else (servers, bypass)

    def automatic(self, session, url, pac, deadline):
        ms = max(1, int(_remaining(deadline) * 1000))
        self.timeouts(session, ms, ms, ms, ms)
        info = ProxyInfo()
        options = auto_options(pac)
        ok = self.get_proxy(session, url, ctypes.byref(options), ctypes.byref(info))
        error = ctypes.get_last_error() if not ok else 0
        servers, _ = self.strings(info.proxy, info.bypass)
        if not ok:
            raise ctypes.WinError(error)
        if info.access == WINHTTP_ACCESS_TYPE_NO_PROXY:
            return (None,)
        return tuple(None if item.upper() == "DIRECT" else _proxy(item)
                     for item in re.split(r"[;\s]+", servers) if item)


def _proxy(server):
    value = proxy_url(server if "://" in server else "http://" + server)
    parts = urlsplit(value)
    return value if parts.port else value + (":443" if parts.scheme == "https" else ":80")


def _static_route(url, servers, bypass):
    if servers:
        target = urlsplit(url)
        host = target.hostname or ""
        authority = target.netloc.rsplit("@", 1)[-1].lower()
        for pattern in re.split(r"[;\s]+", bypass.lower()):
            if ((pattern == "<local>" and "." not in host)
                    or fnmatch.fnmatchcase(host, pattern) or fnmatch.fnmatchcase(authority, pattern)):
                return Route(source="windows", static=True)
        for item in re.split(r"[;\s]+", servers):
            scheme, equal, server = item.partition("=")
            if item and (not equal or scheme.lower() == target.scheme):
                return Route((_proxy(server if equal else item),), source="windows", static=True)
        return Route(source="windows", static=True)
    return Route(static=True)


class WindowsResolver:
    def __init__(self, api):
        self.api = api
        self.lock = threading.Lock()
        self.session = None
        self.generation = None
        self.expires = 0
        self.settings = ()
        self.no_wpad = False
        self.static = None

    def resolve(self, url, generation, deadline):
        deadline = min(deadline, time.monotonic() + 6.5)
        if not self.lock.acquire(timeout=_remaining(deadline)):
            raise TimeoutError("WinHTTP proxy resolver busy")
        # WinHttpGetProxyForUrl is synchronous. The caller owns the deadline, and
        # the worker owns the session until WinHTTP returns, even after a timeout.
        started = False
        try:
            if self.generation != generation or time.monotonic() >= self.expires:
                if self.session:
                    self.api.close(self.session)
                    self.session = None
                self.settings = self.api.user()
                self.generation, self.expires = generation, time.monotonic() + TTL
                self.no_wpad, self.static = False, None
            detect, pac, servers, bypass = self.settings
            if not pac and (not detect or self.no_wpad):
                return self._static_route(url, servers, bypass)
            answer = Future()
            worker = threading.Thread(target=self._automatic, args=(url, pac, servers, bypass, deadline, answer),
                                      daemon=True)
            worker.start()
            started = True
        finally:
            if not started:
                self.lock.release()
        try:
            return answer.result(timeout=_remaining(deadline))
        except TimeoutError:
            return Route((), failed=True, config_host=endpoint(pac))

    def _static_route(self, url, servers, bypass):
        if self.static is None:
            self.static = (servers, bypass) if servers else self.api.machine()
        return _static_route(url, *self.static)

    def _automatic(self, url, pac, servers, bypass, deadline, answer):
        try:
            answer.set_result(self._auto_route(url, pac, servers, bypass, deadline))
        except Exception as error:
            answer.set_exception(error)
        finally:
            self.lock.release()

    def _auto_route(self, url, pac, servers, bypass, deadline):
        try:
            if self.session is None:
                self.session = self.api.open("Theodore", WINHTTP_ACCESS_TYPE_NO_PROXY, None, None, 0)
                if not self.session:
                    raise ctypes.WinError(ctypes.get_last_error())
            choices = self.api.automatic(self.session, url, pac, deadline)
            return Route(choices, source="windows", config_host=endpoint(pac), failed=not choices)
        except OSError as error:
            if pac or getattr(error, "winerror", None) != ERROR_WINHTTP_AUTODETECTION_FAILED:
                return Route((), failed=True, config_host=endpoint(pac))
            self.no_wpad = True
            return self._static_route(url, servers, bypass)


@lru_cache(maxsize=1)
def resolver():
    return WindowsResolver(WinHTTP())
