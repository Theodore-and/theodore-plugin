"""Native HTTP exchanges. Redirects, response interpretation and verification belong to api.py."""
from __future__ import annotations

import base64
import contextlib
import email.parser
import errno
import functools
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import network_diagnosis, proxy

_NO_WINDOW = 0x08000000 if os.name == "nt" else 0    # CREATE_NO_WINDOW: no console window from a background job


class ProxyFailure(OSError):
    def __init__(self, cause="NETWORK", server="", *, status=0, preconnect=False, config="", resolution=False,
                 reason="", detail=""):
        super().__init__(cause)
        self.cause, self.server, self.status = cause, server, status
        self.preconnect, self.config, self.resolution = preconnect, config, resolution
        self.reason, self.detail = reason, detail


class AuthUnavailable(ProxyFailure):
    pass


def connection_reason(error):
    if isinstance(error, socket.gaierror):
        return "dns"
    if isinstance(error, ConnectionRefusedError) or getattr(error, "errno", None) == errno.ECONNREFUSED:
        return "refused"
    return ""


class Response:
    def __init__(self, status, headers, body, server=""):
        self.status, self.headers, self.body, self.proxy_server = status, headers, body, server

    def read(self, size=-1):
        return self.body.read(size)

    def close(self):
        self.body.close()


def _wait(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise ProxyFailure()
    return left


def _message(fields):
    return email.parser.Parser().parsestr("".join(f"{k}: {v}\n" for k, v in fields.items()))


def _spec(req, deadline, limit, error_limit):
    return dict(url=req.full_url, method=req.get_method(), headers=dict(req.header_items()),
                body=base64.b64encode(req.data).decode("ascii") if req.data is not None else None,
                timeout=_wait(deadline), limit=limit, errorLimit=error_limit)


@functools.lru_cache(maxsize=1)
def _native_arch():
    """Under Rosetta (the x64 runtime on Apple silicon) JXA's ObjC.registerSubclass never returns, so every exchange
    ran to its deadline (5 Dec 2026). The helper then starts as arm64; on an Intel Mac the name is unknown."""
    try:
        out = subprocess.run(["/usr/sbin/sysctl", "-n", "sysctl.proc_translated"], stdin=subprocess.DEVNULL,
                             capture_output=True, timeout=5, creationflags=_NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):
        return ()
    return ("/usr/bin/arch", "-arm64") if out.strip() == b"1" else ()


@contextlib.contextmanager
def mac_exchange(req, selected, deadline, limit, error_limit, env, *, dictionary=None, config_host="", expected=None):
    spec = _spec(req, deadline, limit, error_limit)
    if selected:
        parts = urlsplit(selected)
        spec["proxyDictionary"] = {"HTTPEnable": 1, "HTTPProxy": parts.hostname, "HTTPPort": parts.port or 80,
                                   "HTTPSEnable": 1, "HTTPSProxy": parts.hostname, "HTTPSPort": parts.port or 80}
    if dictionary is not None:
        spec["proxyDictionary"] = dictionary
    server = proxy.endpoint(selected)
    with tempfile.TemporaryDirectory(prefix="theodore-proxy-") as folder:
        src, body, result, head = (Path(folder) / name for name in ("request", "body", "result", "headers"))
        src.write_text(json.dumps(spec), encoding="utf-8")
        body.touch()
        cmd = [*_native_arch(), "/usr/bin/osascript", "-l", "JavaScript", str(proxy.HELPERS / "proxy-macos.js"),
               str(src), str(body), str(result), str(head)]
        child = None
        try:
            child = subprocess.Popen(cmd, env=dict(env), stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=_NO_WINDOW)
            _wait(deadline)
            headers = snapshot = None
            seen = -1
            with body.open("rb") as prefix_file:
                while True:
                    rc = child.poll()
                    if expected and headers is None and head.exists():
                        snapshot = json.loads(head.read_text(encoding="utf-8"))
                        headers = _message(snapshot["headers"])
                    bound = min(limit + 1, network_diagnosis.PREFIX_LIMIT)
                    length = min(body.stat().st_size, bound) if headers is not None else -1
                    if headers is not None and length != seen:
                        seen = length
                        prefix_file.seek(0)
                        prefix = prefix_file.read(length) if length and req.get_method() != "HEAD" else None
                        # An incomplete JSON token must not look like a substituted response.
                        kind = expected if length == bound else ""
                        diagnosis = network_diagnosis.classify(req.full_url, snapshot["status"], headers, prefix, kind)
                        if diagnosis:
                            raise ProxyFailure(diagnosis.cause, detail=diagnosis.with_proxy(_endpoint(snapshot, server)).detail)
                    if rc is not None:
                        if rc:
                            raise ProxyFailure(server=server)
                        break
                    time.sleep(min(0.025, _wait(deadline)))
            meta = json.loads(result.read_text(encoding="utf-8"))
        except ProxyFailure:
            raise
        except (OSError, ValueError, subprocess.SubprocessError):
            raise ProxyFailure(server=server) from None
        finally:
            if child is not None:
                if child.poll() is None:
                    child.kill()
                child.wait()
        yield from_response(meta, body, server, config_host)


def _endpoint(meta, server):
    if meta.get("proxy"):
        host = meta["proxy"]
        host = f"[{host}]" if ":" in host and not host.startswith("[") else host
        return proxy.endpoint(f"http://{host}:{meta.get('port', 0)}") or server
    return server


def from_response(meta, body, server, config_host):
    server = _endpoint(meta, server)
    connect = meta.get("connect", 0)
    if connect:
        raise ProxyFailure("PROXY_AUTH" if connect == 407 else "WEB_FILTER", server, status=connect)
    error = meta.get("error")
    if error and not meta.get("overflow"):
        cause = meta.get("cause", "TLS_INTERCEPT" if error in (-1201, -1202, -1203, -1204) else "NETWORK")
        raise ProxyFailure(cause, server, status=407 if cause == "PROXY_AUTH" else 0,
                           preconnect=error in (-1003, -1004), config=config_host if meta.get("resolution") else "",
                           resolution=meta.get("resolution", False), reason="dns" if error == -1003 else "")
    if not meta.get("status"):
        raise ProxyFailure(server=server)
    return Response(meta["status"], _message(meta.get("headers", {})), body.open("rb"), server)


def _quote(value):
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("\r", "\\r").replace("\n", "\\n") + '"'


def _header_block(stream):
    line = stream.readline(8193)
    if not line:
        return None
    match = re.match(rb"HTTP/\S+ ([1-5]\d\d)(?:\s|$)", line)
    if not match or len(line) > 8192:
        raise ProxyFailure()
    lines = []
    for _ in range(128):
        line = stream.readline(8193)
        if line in (b"\r\n", b"\n"):
            return int(match[1]), email.parser.BytesHeaderParser().parsebytes(b"".join(lines))
        if not line or len(line) > 8192:
            break
        lines.append(line)
    raise ProxyFailure()


_AUTH = {}
_AUTH_LOCK = threading.Lock()
_REVOCATION = re.compile(rb"0x8009201[23]|CRYPT_E_(?:NO_REVOCATION_CHECK|REVOCATION_OFFLINE)", re.I)


def auth_method(selected):
    with _AUTH_LOCK:
        known = _AUTH.get(selected)
    return known[0] if known and time.monotonic() < known[1] else ""


def require_auth(selected, scheme):
    with _AUTH_LOCK:
        if len(_AUTH) >= 64:
            _AUTH.clear()
        _AUTH[selected] = (scheme, time.monotonic() + proxy.TTL)


def _supports_auth(method, deadline, env):
    try:
        info = subprocess.run([_curl_command(), "-q", "-V"], timeout=_wait(deadline), env=dict(env),
                              check=True, stdin=subprocess.DEVNULL, capture_output=True, creationflags=_NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return b"SSPI" in info and (b"SPNEGO" in info if method == "negotiate" else b"NTLM" in info)


def _curl_command():
    if sys.platform == "win32":
        return str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "curl.exe")
    if sys.platform == "darwin":
        return "/usr/bin/curl"
    return "curl"


@contextlib.contextmanager
def curl_exchange(req, selected, deadline, env, *, windows=False, auth=False):
    """Curl streams its body through a pipe. CONNECT headers are parsed before origin headers."""
    server = proxy.endpoint(selected)
    tunnel = urlsplit(req.full_url).scheme == "https" and urlsplit(selected).scheme in ("http", "https")
    method = auth_method(selected) if auth else ""
    method = "" if method == "probe" else method
    revoked = False
    authenticated_connect = False
    with tempfile.TemporaryDirectory(prefix="theodore-proxy-") as folder:
        config = [f"url = {_quote(req.full_url)}", f"proxy = {_quote(selected)}", 'noproxy = ""']
        config += [f"header = {_quote(f'{k}: {v}')}" for k, v in req.header_items()]
        if req.data is not None:
            path = Path(folder) / "upload"
            path.write_bytes(req.data)
            config.append(f"data-binary = {_quote('@' + str(path))}")
        for _ in range(3):
            cmd = [_curl_command(), "-q", "--silent", "--show-error", "--include", "--http1.1",
                   "--proto", "=http,https", "--max-time", str(_wait(deadline)), "--config", "-"]
            cmd += ["--head"] if req.get_method() == "HEAD" else ["--request", req.get_method()]
            if method:
                cmd += ["--proxy-" + method, "--proxy-user", ":"]
            if revoked:
                cmd += ["--ssl-revoke-best-effort"]
            with tempfile.TemporaryFile() as errors:
                spec = ("\n".join(config) + "\n").encode("utf-8")
                try:
                    child = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                             stderr=errors, env=dict(env), creationflags=_NO_WINDOW)
                except OSError:
                    raise ProxyFailure(server=server) from None
                def kill():
                    if child.poll() is None:
                        child.kill()

                timer = threading.Timer(max(0, deadline - time.monotonic()), kill)
                timer.start()
                try:
                    try:
                        child.stdin.write(spec)
                        child.stdin.close()
                    except BrokenPipeError:
                        pass
                    block = _header_block(child.stdout)
                    if tunnel and block:
                        connect, fields = block
                        while connect == 407:
                            if method and (following := _header_block(child.stdout)):
                                connect, fields = following
                                continue
                            advertised = " ".join(fields.get_all("Proxy-Authenticate", ()))
                            offered = re.findall(r"\b(negotiate|ntlm)\b", advertised.lower())
                            if auth and windows and not method and offered:
                                method = next((m for m in ("negotiate", "ntlm")
                                               if m in offered and _supports_auth(m, deadline, env)), "")
                                if not method:
                                    raise AuthUnavailable("PROXY_AUTH", server, status=407)
                                break
                            raise ProxyFailure("PROXY_AUTH", server, status=407)
                        if connect == 407:
                            continue
                        if connect != 200:
                            raise ProxyFailure("WEB_FILTER", server, status=connect)
                        authenticated_connect = bool(method)
                        block = _header_block(child.stdout)
                    while block and 100 <= block[0] < 200:
                        block = _header_block(child.stdout)
                    if block is None:
                        rc = child.wait()
                        errors.seek(0)
                        stderr = errors.read(8192)
                        if windows and rc == 35 and not revoked and _REVOCATION.search(stderr):
                            revoked = True
                            continue
                        if method and not authenticated_connect and rc in (2, 4):
                            raise AuthUnavailable("PROXY_AUTH", server, status=407)
                        cause = "TLS_INTERCEPT" if rc in (51, 60, 83, 90, 91) else "NETWORK"
                        reason = "dns" if rc == 5 else "refused" if rc == 7 and b"connection refused" in stderr.lower() else ""
                        raise ProxyFailure(cause, server, preconnect=rc in (5, 7), reason=reason)
                    if authenticated_connect:
                        require_auth(selected, method)
                    yield Response(block[0], block[1], _PipeBody(child, server), server)
                    return
                finally:
                    timer.cancel()
                    kill()
                    child.wait()
                    child.stdin.close()
                    child.stdout.close()
    raise ProxyFailure("PROXY_AUTH", server, status=407)


class _PipeBody:
    def __init__(self, child, server):
        self.child, self.server = child, server

    def read(self, size):
        block = self.child.stdout.read(size)
        if len(block) < size and self.child.wait():
            raise ProxyFailure(server=self.server)
        return block

    def close(self):
        pass


@contextlib.contextmanager
def powershell_exchange(req, selected, deadline, limit, error_limit, env, *, interop=False):
    """WinHTTP policy ran under Windows. Send the request through the Windows proxy and identity, including on WSL."""
    server = proxy.endpoint(selected)
    payload = _spec(req, deadline, limit, error_limit)
    payload["proxy"] = selected
    script = (proxy.HELPERS / "proxy-transfer.ps1.txt").read_text(encoding="utf-8")
    command = proxy.windows_command(interop) + ["-EncodedCommand", base64.b64encode(script.encode("utf-16-le")).decode("ascii")]
    with tempfile.TemporaryFile() as errors:
        try:
            child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors, env=dict(env), creationflags=_NO_WINDOW)
        except OSError:
            raise ProxyFailure(server=server) from None
        timer = threading.Timer(max(0, deadline - time.monotonic()), child.kill)
        timer.start()
        try:
            child.stdin.write((json.dumps(payload) + "\n").encode("ascii"))
            child.stdin.close()
            meta = json.loads(child.stdout.readline(65536))
            if meta.get("error"):
                raise ProxyFailure(meta["error"], server, status=meta.get("connect", 0),
                                   preconnect=meta.get("preconnect", False))
            yield Response(meta["status"], _message(meta["headers"]), _PipeBody(child, server), server)
        except (ValueError, KeyError, BrokenPipeError):
            raise ProxyFailure(server=server) from None
        finally:
            timer.cancel()
            if child.poll() is None:
                child.kill()
            child.wait()
            child.stdin.close()
            child.stdout.close()
