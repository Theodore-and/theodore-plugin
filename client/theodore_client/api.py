"""The one module that talks HTTP. Every route comes from contract.ROUTES; every failure becomes a Status."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import http.client
import json
import re
import os
import queue
import select
import socket
import sys
import threading
import time
import ssl
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import core, network_diagnosis, proxy, proxy_transport
from .contract import DELETE_CREDENTIAL_ON, DELETE_TOKEN_ON, API_ERRORS, ROUTES
from .core import Status, quoted_launcher


class ApiError(Exception):
    """The server answered with an error body: {"error": {"code", "message", ...}} or the RFC 6749 device form."""

    def __init__(self, http_status: int, code: str, message: str = "", retry_after: str | None = None,
                 reason: str = "", *, well_formed: bool = False):
        super().__init__(f"{http_status} {code}")
        self.http_status, self.code, self.message, self.retry_after = http_status, code, message, retry_after
        self.well_formed = well_formed
        self.reason = reason        # details.reason of the standard shape, e.g. conflict's computer_limit (W-17)


class TooLarge(Exception):
    """An answer longer than the caller accepts; it was not read past that length."""

    def __init__(self, limit: int):
        super().__init__(f"the answer is longer than {limit} bytes")
        self.limit = limit


class NetworkError(Exception):
    """No answer from the server: DNS, connection, timeout, TLS or proxy."""

    def __init__(self, detail: str, cause: str = "NETWORK", *, reason: str = ""):
        super().__init__(detail)
        self.detail, self.cause = detail, cause
        self.reason = reason


class LocalFault(NetworkError):
    """No answer from the service because of this computer's own code, not the network: the system's certificate check
    failing in itself, or an error that is not the network's answer. A NetworkError (cause LOCAL_FAULT), so a step that
    may do without the service still does; where an answer was needed it is INTERNAL (offline()), which the client
    reports to Theodore itself, never OFFLINE: that sent the person to check a connection that was fine."""

    def __init__(self, detail: str):
        super().__init__(detail, "LOCAL_FAULT")


def _ssl_context() -> ssl.SSLContext:
    try:  # the operating system's certificate store, so TLS-inspecting proxies with an installed root work
        import truststore
        context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:
        return ssl.create_default_context()
    _guard_certificate_check()
    return context


# The system's certificate check (truststore) when many Theodore processes start at once. A real session on Windows
# (24 Nov 2026, nine designers started together; lanes/L1.md) had two of them told THEODORE OFFLINE: "access violation
# writing 0x0000000000000048". truststore's Windows check frees the certificate chain it asked crypt32 for even when
# crypt32 built none (CertFreeCertificateChain on NULL), so a failure of crypt32's own became a native fault, and the
# address race counted it as a dead address. Now: a chain that was not built is not freed (the system's own error
# shows); a check that fails in itself (not a certificate it refuses) is tried again, CERT_CHECK_WAITS apart; then the
# address race tries OpenSSL against the same system store (Windows); and what still fails is a LocalFault. Each retry
# and the OpenSSL try write one line through core.log, each with "certificate check failed".
CERT_CHECK_WAITS = (0.25, 0.5, 1.0, 2.0)
_GUARD_LOCK = threading.Lock()
_GUARDED: list[bool] = []


def _guard_certificate_check(trust=None, windows=None) -> None:
    """Wrap truststore's check (its module `_api`, and on Windows `_windows`) once per process; given modules (tests)
    are wrapped as given."""
    with _GUARD_LOCK:
        if trust is None:
            if _GUARDED:
                return
            _GUARDED.append(True)
            try:
                from truststore import _api as trust
            except Exception:       # noqa: BLE001  no truststore: Python's own check, which has no such path
                return
            if sys.platform == "win32":
                with contextlib.suppress(Exception):
                    from truststore import _windows as windows
        check = trust._verify_peercerts

        def verify(sock_or_sslobj, server_hostname):
            fault = None
            for wait in (0.0, *CERT_CHECK_WAITS):
                if wait:
                    # One line a retry (client.log, or the log a service process names): the rig counts them.
                    core.log(f"network: the system's certificate check failed in itself ({fault.__class__.__name__}: "
                             f"{fault}); tried again in {wait:g} s")
                    time.sleep(wait)
                try:
                    return check(sock_or_sslobj, server_hostname)
                except (ssl.SSLError, ValueError):
                    raise           # the certificate refused (a TLS-inspecting network), or a wrong call: as they are
                except Exception as exc:        # noqa: BLE001  the check failed in itself
                    fault = exc
            raise LocalFault(f"the system's certificate check failed {len(CERT_CHECK_WAITS) + 1} times "
                             f"({fault.__class__.__name__}: {fault})") from fault
        trust._verify_peercerts = verify
        if windows is not None and hasattr(windows, "CertFreeCertificateChain"):
            free = windows.CertFreeCertificateChain

            def free_built(chain):
                if chain:           # a NULL chain context: crypt32 built none, and freeing it is a native fault
                    free(chain)
            windows.CertFreeCertificateChain = free_built


_SYSTEM_STORE: list[ssl.SSLContext] = []


def _system_store_context() -> ssl.SSLContext:
    """OpenSSL checking against the system's store, as Python loads it (Windows: its ROOT and CA stores): the address
    race's second way when the system's own check fails in itself. Made once."""
    with _GUARD_LOCK:
        if not _SYSTEM_STORE:
            _SYSTEM_STORE.append(ssl.create_default_context())
        return _SYSTEM_STORE[0]


def _local_fault(exc: BaseException) -> bool:
    """Whether an attempt's failure is this computer's own and not the network's answer: a LocalFault, anything that is
    not an OSError, or a native fault that ctypes reports as an OSError "exception: ..." with no error number."""
    if isinstance(exc, LocalFault) or not isinstance(exc, OSError):
        return True
    return exc.errno is None and getattr(exc, "winerror", None) is None and str(exc).startswith("exception: ")


def _origin(url: str) -> tuple[str, str, int | None]:
    parts = urllib.parse.urlsplit(url)
    port = parts.port or {"https": 443, "http": 80}.get(parts.scheme)
    return parts.scheme.lower(), (parts.hostname or "").lower(), port


def may_carry_bearer(url: str) -> bool:
    """The installation bearer goes only to the configured API origin (scheme, host and port), and only over HTTPS;
    the tests' loopback API is the one plain-HTTP exception."""
    api_origin = _origin(str(core.config().get("api_base") or ""))
    if _origin(url) != api_origin or not api_origin[1]:
        return False
    return api_origin[0] == "https" or (api_origin[0] == "http" and core.is_loopback_api())


class RedirectRefused(urllib.error.URLError):
    pass


class _BoundedBody:
    """The body of a redirect answer, which urllib reads in full before following it: read here up to ERROR_LIMIT,
    and refused (TooLarge) when longer."""

    def __init__(self, fp):
        self._fp = fp

    def read(self, n=-1):
        if n is None or n < 0:
            data = self._fp.read(ERROR_LIMIT + 1) or b""
            if len(data) > ERROR_LIMIT:
                raise TooLarge(ERROR_LIMIT)
            return data
        return self._fp.read(min(n, ERROR_LIMIT + 1))

    def __getattr__(self, name):
        return getattr(self._fp, name)


class _Redirects(urllib.request.HTTPRedirectHandler):
    """A redirect is followed only on the origin it started from (engine and pack downloads may answer 302 to a
    short-lived URL on the same host). One to another host, another port or from HTTPS to HTTP is refused, so
    neither a credential nor the download itself can be sent elsewhere. The redirect's own body is bounded too."""

    def http_error_302(self, req, fp, code, msg, headers):
        try:
            _check_response(req.full_url, code, headers, None, "binary", getattr(fp, "proxy_server", ""))
        except NetworkError:
            fp.close()
            raise
        return super().http_error_302(req, _BoundedBody(fp), code, msg, headers)

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        newurl = urllib.parse.urljoin(req.full_url, newurl)
        if _origin(newurl) != _origin(req.full_url):
            raise RedirectRefused("a redirect to another origin was refused")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _NoRedirects(_Redirects):
    """For the installer's plugin document and archive: no redirect at all, not even on the same origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise RedirectRefused(f"the server answered with a redirect (HTTP {code}), which is not followed for this download")


# --- every address of Theodore's own hosts ------------------------------------------------------------------------------
# Theodore's hosts resolve to several addresses. From some networks one of them is unreachable, or completes the TCP
# connection but never the TLS handshake (or resets it), while another works; http.client tries only the connection,
# and a handshake that hangs or is reset on the first address failed every request. So, for Theodore's own hosts and
# without a proxy (which chooses the address itself), the addresses are raced: the first is tried at once, the next
# STAGGER seconds later (at once when the one before failed), each with CONNECT_EACH seconds to connect and finish the
# handshake, within the request's own timeout; the first handshake that completes wins and the others are closed.
# The address that worked is tried first, in this process and in the next ones: it is kept in state/addresses.json
# for ADDRESS_TTL seconds and only while the name still resolves to it; when it stops working the race moves on after
# STAGGER and the new winner replaces it. A request on a network where one address hangs costs STAGGER the first time
# and nothing after. The certificate is verified for the host name (SNI and verification on the name, never the
# address).
CONNECT_EACH = 3.0
STAGGER = 0.25
ADDRESS_FILE = "addresses.json"
ADDRESS_TTL = 7 * 86400
ADDRESS_REFRESH = 86400          # a remembered address that keeps working is written again once a day (its expiry moves)
_GOOD_ADDRESS: dict[tuple[str, int], tuple] = {}
_ADDRESS_LOCK = threading.Lock()
OWN_BASES: list[str] = []      # bases known before launcher.json exists (the installer's --dl-base)


_domain = network_diagnosis.domain


def _own_host(host: str) -> bool:
    """Theodore's site, API and download hosts and the other names of their domain (the staging forms): the domain of
    the bases this installation was set up for (launcher.json) or given (OWN_BASES). A third party's host
    (PortableGit's release) is reached as before."""
    bases = list(OWN_BASES)
    try:
        cfg = core.config()
        bases += [str(cfg.get(key) or "") for key in ("api_base", "dl_base", "site_base")]
    except Exception:       # noqa: BLE001  the installer's plugin step runs before any launcher.json exists
        pass
    host = (host or "").lower().rstrip(".")
    for base in bases:
        own = (urllib.parse.urlsplit(base).hostname or "").lower().rstrip(".")
        if own and (host == own or (_domain(own) != own and _domain(host) == _domain(own))):
            return True
    return False


def _address_file() -> Path | None:
    """state/addresses.json in Theodore's folder; None while there is no folder yet (an install's first steps) or it
    is being removed (uninstall), so nothing is created there."""
    try:
        root = core.home().root
        if not root.is_dir() or (root / ".theodore-uninstalling").exists():
            return None
        return root / "state" / ADDRESS_FILE
    except Exception:       # noqa: BLE001
        return None


def _read_addresses() -> dict:
    path = _address_file()
    if path is None:
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _remembered(host: str, port: int) -> tuple | None:
    """The address that worked last for host:port: this process's, else the one kept on disk while it is fresh."""
    good = _GOOD_ADDRESS.get((host, port))
    if good:
        return good
    entry = _read_addresses().get(f"{host}:{port}")
    try:
        if isinstance(entry, dict) and 0 <= time.time() - float(entry.get("at") or 0) < ADDRESS_TTL:
            address, at_port = entry.get("address"), entry.get("port", port)
            if isinstance(address, str) and address and isinstance(at_port, int):
                return (address, at_port)
    except (TypeError, ValueError):
        pass
    return None


def _keep_address(host: str, port: int, address: tuple, *, drop: bool = False) -> None:
    """Remember (or, with drop, forget) the address on disk for the next processes. Written only when it changed or
    once a day; one attempt, never an error, never a wait (a reader on Windows may hold the file a moment)."""
    path = _address_file()
    if path is None:
        return
    with _ADDRESS_LOCK, contextlib.suppress(Exception):
        table = _read_addresses()
        key = f"{host}:{port}"
        entry = table.get(key) if isinstance(table.get(key), dict) else {}
        same = entry.get("address") == address[0] and entry.get("port", port) == address[1]
        if drop:
            if not same:
                return
            table.pop(key, None)
        else:
            if same and 0 <= time.time() - float(entry.get("at") or 0) < ADDRESS_REFRESH:
                return
            table[key] = {"address": address[0], "port": address[1], "at": int(time.time())}
        table = {k: v for k, v in table.items()
                 if isinstance(v, dict) and 0 <= time.time() - float(v.get("at") or 0) < ADDRESS_TTL}
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(table, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        try:
            os.replace(tmp, path)
        finally:
            with contextlib.suppress(OSError):
                tmp.unlink()


def _connect_any(host: str, port: int, timeout, source_address, context: ssl.SSLContext):
    """A TLS socket to `host`, from the first of its addresses that connects and completes the handshake, the
    addresses raced as described above. When every address only timed out (a slow link rather than a dead address),
    they are tried once more, one after another, with what is left of the request's own time, as one connection was
    before."""
    budget = timeout if isinstance(timeout, (int, float)) else None
    found, order = set(), []
    for family, kind, proto, _canon, address in socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM):
        if (family, address[:2]) not in found:
            found.add((family, address[:2]))
            order.append((family, kind, proto, address))
    remembered = _remembered(host, port)
    order.sort(key=lambda entry: entry[3][:2] != remembered)    # the address that worked last time first (stable)
    began = time.monotonic()

    def left():
        return None if budget is None else budget - (time.monotonic() - began)

    def attempt(entry, each, tls_context=None):
        family, kind, proto, address = entry
        deadline = time.monotonic() + each
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(each)
            if source_address:
                sock.bind(source_address)
            sock.connect(address)
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
            sock.settimeout(max(deadline - time.monotonic(), 0.05))
            return (tls_context or context).wrap_socket(sock, server_hostname=host)
        except BaseException:
            sock.close()
            raise

    def local(entry, exc):
        """This computer's own failure on this address: on Windows once more through OpenSSL and the system's store
        (the system's check failed in itself: the network answered); else, or failing that, a LocalFault."""
        decided.set()
        drain()
        if core.IS_WINDOWS and isinstance(exc, LocalFault):
            core.log(f"network: {host}: {exc}; the same address once more, checked by OpenSSL against the system's store")
            try:
                return won(entry, attempt(entry, max(left() or 0, CONNECT_EACH), _system_store_context()))
            except ssl.SSLCertVerificationError:
                raise
            except Exception as again:          # noqa: BLE001
                raise LocalFault(f"{exc}; then through OpenSSL: {again.__class__.__name__}: {again}") from exc
        if isinstance(exc, LocalFault):
            raise exc
        raise LocalFault(f"connecting to {host}: {exc.__class__.__name__}: {exc}") from exc

    def won(entry, tls):
        tls.settimeout(timeout if budget is not None else socket.getdefaulttimeout())
        address = entry[3][:2]
        _GOOD_ADDRESS[(host, port)] = address
        _keep_address(host, port, address)
        return tls

    results: queue.Queue = queue.Queue()
    decided = threading.Event()

    def drain():
        while True:                             # another handshake that finished before this point is not used
            try:
                _entry, other, _exc = results.get_nowait()
            except queue.Empty:
                break
            if other is not None:
                with contextlib.suppress(Exception):
                    other.close()

    def racer(entry, each):
        try:
            tls = attempt(entry, each)
        except BaseException as exc:            # noqa: BLE001  reported to the waiting thread
            results.put((entry, None, exc))
            return
        if decided.is_set():                    # another address won meanwhile: this one is not used
            with contextlib.suppress(Exception):
                tls.close()
            return
        results.put((entry, tls, None))

    failures, slow = [], []
    started = running = 0
    while True:
        remaining = left()
        if started < len(order) and (started == 0 or remaining is None or remaining > 0):
            each = CONNECT_EACH if remaining is None else max(min(CONNECT_EACH, remaining), 0.05)
            threading.Thread(target=racer, args=(order[started], each), name="theodore-connect", daemon=True).start()
            started += 1
            running += 1
        if running == 0:
            break
        more = started < len(order) and (remaining is None or remaining > 0)
        wait = STAGGER if more else (None if remaining is None else max(remaining, 0) + 0.25)
        try:
            entry, tls, exc = results.get(timeout=wait)
        except queue.Empty:
            if more:
                continue                        # the next address starts beside the ones still trying
            break                               # the request's own time is spent
        running -= 1
        if tls is not None:
            decided.set()
            drain()
            if remembered and entry[3][:2] != remembered and remembered in [e[3][:2] for e in order]:
                core.log(f"network: {host} answered on another address than the one remembered")
            return won(entry, tls)
        if isinstance(exc, ssl.SSLCertVerificationError):
            decided.set()
            raise exc                           # the same on every address: a TLS-inspecting network
        if _local_fault(exc):
            return local(entry, exc)            # never counted as an address that did not answer ("offline")
        failures.append(f"{entry[3][0]}: {str(exc) or exc.__class__.__name__}")
        if isinstance(exc, TimeoutError) or "timed out" in str(exc):
            slow.append(entry)
    decided.set()
    tried = len(failures)
    if slow and len(slow) == tried == started:
        for entry in slow:
            remaining = left()
            if remaining is not None and remaining <= CONNECT_EACH / 10:
                break
            try:
                return won(entry, attempt(entry, remaining if remaining is not None else 3 * CONNECT_EACH))
            except ssl.SSLCertVerificationError:
                raise
            except Exception as exc:            # noqa: BLE001
                if _local_fault(exc):
                    return local(entry, exc)
                continue
    if remembered and tried == started == len(order):
        _keep_address(host, port, remembered, drop=True)    # nothing answered: the next process starts afresh
    untried = len(order) - started
    pending = started - tried
    raise ConnectionError(f"all {len(order)} addresses of {host} failed ({'; '.join(failures) or 'no answer'}"
                          + (f"; {pending} still trying when the request's {budget:g} s were spent" if pending else "")
                          + (f"; {untried} not tried: the request's {budget:g} s were spent" if untried else "") + ")")


class _ProxyUnavailable(OSError):
    """The TCP connection to a selected proxy failed before CONNECT was sent."""


class _AnyAddressHTTPS(http.client.HTTPSConnection):
    def __init__(self, *args, proxy_connect_timeout=None, **kwargs):
        super().__init__(*args, **kwargs)
        if proxy_connect_timeout is not None:
            connect = self._create_connection

            def connect_proxy(address, timeout, source_address):
                try:
                    sock = connect(address, min(timeout, proxy_connect_timeout), source_address)
                except OSError as error:
                    raise _ProxyUnavailable() from error
                sock.settimeout(timeout)
                return sock

            self._create_connection = connect_proxy

    def connect(self):
        if self._tunnel_host or not _own_host(self.host):       # through a proxy, or a third party's host: as before
            return super().connect()
        sys.audit("http.client.connect", self, self.host, self.port)
        self.sock = _connect_any(self.host, self.port, self.timeout, self.source_address, self._context)


class _HTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_AnyAddressHTTPS, req, context=self._context,
                            proxy_connect_timeout=getattr(req, "_theodore_proxy_connect", None))


_OPENERS: dict = {}     # (redirects, the proxy setting it was built for) -> the opener
_OPENERS_KEPT = 8       # settings kept at once: a service's callers may each have their own


class _ResolvedProxyHandler(urllib.request.ProxyHandler):
    """The route already applied the effective bypass rules for this URL."""
    def proxy_open(self, req, selected, scheme):
        parts = urllib.parse.urlsplit(selected)
        if parts.username is not None:
            pair = ":".join(urllib.parse.unquote(v) for v in (parts.username, parts.password or ""))
            req.add_header("Proxy-authorization", "Basic " + base64.b64encode(pair.encode()).decode("ascii"))
        req.set_proxy(parts.netloc.rsplit("@", 1)[-1], parts.scheme)


class _SingleExchange(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _opener(redirects: bool | None = True, scheme: str = "", selected: str | None = None):
    setting = (scheme, selected)
    opener = _OPENERS.get((redirects, setting))
    if opener is None:
        handlers = [_HTTPSHandler(context=_ssl_context()),
                    _SingleExchange() if redirects is None else _Redirects() if redirects else _NoRedirects(),
                    _ResolvedProxyHandler({scheme: selected}) if selected else urllib.request.ProxyHandler({})]
        if len(_OPENERS) >= _OPENERS_KEPT:
            _OPENERS.clear()
        opener = _OPENERS[(redirects, setting)] = urllib.request.build_opener(*handlers)
    return opener


class _RedirectTarget:
    def open(self, request, timeout=None):
        return request


def _redirect(req, response, redirects, visited):
    handler = _Redirects() if redirects else _NoRedirects()
    handler.add_parent(_RedirectTarget())
    req.timeout = None
    req.redirect_dict = visited
    return handler.http_error_302(req, response, response.status, "", response.headers)


def _connect_failure(exc, server):
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    match = re.match(r"Tunnel connection failed: (\d{3})", str(reason), re.I)
    if match:
        status = int(match[1])
        if status == 403 and sandbox_blocked(str(reason)):
            return None
        return proxy_transport.ProxyFailure("PROXY_AUTH" if status == 407 else "WEB_FILTER", server, status=status)
    failure = reason.__cause__ if isinstance(reason, _ProxyUnavailable) else reason
    hint = proxy_transport.connection_reason(failure)
    if isinstance(reason, _ProxyUnavailable) or hint:
        return proxy_transport.ProxyFailure(server=server, preconnect=True, reason=hint)
    if isinstance(reason, ssl.SSLCertVerificationError):
        return proxy_transport.ProxyFailure("TLS_INTERCEPT", server)
    if isinstance(reason, (ConnectionError, TimeoutError, ssl.SSLError)):
        return proxy_transport.ProxyFailure(server=server)
    return None


def _windows_proxy_auth(route):
    return route.source == "windows" or (route.source == "env" and sys.platform == "win32")


@contextlib.contextmanager
def _one_exchange(req, route, selected, deadline, limit, env, redirects, routes_left, expected=None):
    server = proxy.endpoint(selected)
    if route.native == "mac":
        with proxy_transport.mac_exchange(req, None, deadline, limit, ERROR_LIMIT, env,
                                         config_host=route.config_host, expected=expected) as response:
            with contextlib.closing(response):
                yield response
        return
    windows_auth = _windows_proxy_auth(route)
    if selected and (route.native == "wsl" or (windows_auth and proxy_transport.auth_method(selected) == "powershell")):
        with proxy_transport.powershell_exchange(req, selected, deadline, limit, ERROR_LIMIT, env,
                                                 interop=route.native == "wsl") as response:
            yield response
        return
    automatic_auth = bool(selected) and (route.source == "mac" or windows_auth)
    remaining = proxy._remaining(deadline)
    needs_auth = automatic_auth and proxy_transport.auth_method(selected)
    if not needs_auth and selected and urllib.parse.urlsplit(selected).scheme not in ("http",):
        with proxy_transport.curl_exchange(req, selected, deadline, env, windows=sys.platform == "win32",
                                          auth=automatic_auth) as response:
            yield response
        return
    if not needs_auth:
        response = None
        # ProxyHandler mutates its request. Keep the original for redirects and a pre-origin authentication retry.
        attempt = (urllib.request.Request(req.full_url, data=req.data, headers=dict(req.header_items()),
                                          method=req.get_method()) if selected else req)
        if selected and routes_left > 1:
            attempt._theodore_proxy_connect = min(CONNECT_EACH, remaining / routes_left)
        try:
            opener = _opener(None, req.type, selected) if selected else _opener(redirects)
            response = opener.open(attempt, timeout=remaining)
        except urllib.error.HTTPError as error:
            response = error
        except OSError as error:
            failure = _connect_failure(error, server) if selected else None
            if failure is None:
                raise
            if failure.status != 407 or not automatic_auth:
                raise failure from None
        if response is not None:
            response.proxy_server = server
            with contextlib.closing(response):
                yield response
            return
    if route.source == "mac":
        with proxy_transport.mac_exchange(req, selected, deadline, limit, ERROR_LIMIT, env, expected=expected) as response:
            proxy_transport.require_auth(selected, "native")
            with contextlib.closing(response):
                yield response
    else:
        with contextlib.ExitStack() as stack:
            try:
                response = stack.enter_context(proxy_transport.curl_exchange(
                    req, selected, deadline, env, windows=True, auth=True))
            except proxy_transport.AuthUnavailable:
                response = stack.enter_context(proxy_transport.powershell_exchange(
                    req, selected, deadline, limit, ERROR_LIMIT, env))
                proxy_transport.require_auth(selected, "powershell")
            yield response


@contextlib.contextmanager
def _exchange(req, timeout, exact, redirects, limit, *, initial=None, expected=None):
    if initial is None:
        route, env, start = None, dict(os.environ), time.monotonic()
    else:
        route, env, start = initial
    deadline = start + timeout
    visited = {}
    while True:
        url = req.full_url
        route = route or proxy.route_for(url, env, deadline)
        if route.failed or not route.choices:
            raise _network_error(proxy_transport.ProxyFailure(config=route.config_host, resolution=True), url)
        if not exact:
            deadline = max(deadline, start + _timeout(url, timeout, route))
        next_req = None
        # A static direct decision applies to every same-origin redirect. Leave its original urllib opener in charge.
        direct = route.static and route.choices == (None,) and not route.native
        for index, selected in enumerate(route.choices):
            with contextlib.ExitStack() as stack:
                try:
                    response = stack.enter_context(_one_exchange(req, route, selected, deadline, limit, env,
                                                                 redirects if direct else None,
                                                                 len(route.choices) - index, expected))
                except proxy_transport.ProxyFailure as error:
                    if error.preconnect:
                        proxy.invalidate(url, env)
                        if index + 1 < len(route.choices):
                            continue
                    raise _network_error(error, url) from None
                response.target_url = (getattr(response, "url", None) or url) if direct else url
                try:
                    if not direct and response.status in (301, 302, 303, 307, 308):
                        try:
                            next_req = _redirect(req, response, redirects, visited)
                        except urllib.error.HTTPError as error:
                            # urllib leaves the response for the caller when the method forbids following it.
                            if error.reason and "infinite loop" in str(error.reason):
                                raise _api_error(error.code, b"", error.headers, False, url, None) from None
                            next_req = None
                    if next_req is None:
                        yield response
                        return
                except urllib.error.URLError as error:
                    raise _network_error(error, url) from None
                except proxy_transport.ProxyFailure as error:
                    raise _network_error(error, url) from None
            break
        req, route = next_req, None


def _network_error(exc: Exception, url: str = "") -> NetworkError:
    if isinstance(exc, proxy_transport.ProxyFailure):
        host = network_diagnosis.hostname(url)
        config = exc.config or ("system settings" if exc.resolution else "")
        detail = exc.detail or network_diagnosis.proxy_detail(host, exc.cause, exc.server, exc.status, config,
                                                              reason=exc.reason)
        return NetworkError(detail, exc.cause, reason=exc.reason)
    reason = exc
    if not isinstance(exc, ssl.SSLCertVerificationError) and isinstance(exc, urllib.error.URLError):
        reason = exc.reason
    text = " ".join(str(reason).split())
    # Exception messages can quote URLs from a proxy or redirect.
    text = re.sub(r"""((?:[\w+.-]+:)?//)[^/\s@'"<>]+@""", r"\1", text)
    text = re.sub(r"""\?[^\s'"<>]*""", "", text)
    text = core.scrub_secrets(text)
    host = network_diagnosis.hostname(url)
    detail = f"could not connect to {host}: {text or type(reason).__name__}"[:200]
    if isinstance(reason, ssl.SSLCertVerificationError):
        issuer = network_diagnosis.issuer_cn(reason)
        issued = f", issued by '{issuer}'" if issuer else ""
        detail = f"{host} certificate verification failed{issued}"
        if text:
            detail += f": {text}"
        return NetworkError(detail[:200], "TLS_INTERCEPT")
    if re.match(r"Tunnel connection failed: 407\b", text, re.I):
        return NetworkError(detail, "PROXY_AUTH")
    if not sandbox_blocked(text) and re.match(r"Tunnel connection failed: 403\b", text, re.I):
        return NetworkError(f"{host} refused the proxy tunnel: {text}"[:200], "WEB_FILTER")
    return NetworkError(detail)


# Through a proxy, a new connection can take far longer than a direct one: ChatGPT Work's proxy spends 7 to 10 s on
# every TLS set-up (curl alike). The short waits meant for a direct line (a heartbeat's 2 s, doctor's 5 s) are raised
# to this when a proxy carries the request.
PROXIED_MIN_TIMEOUT = 25.0


def _proxied(url: str, route=None) -> bool:
    route = route if route is not None else proxy.route_for(url, os.environ, time.monotonic() + 5)
    return bool(route.native or any(route.choices))


def _timeout(url: str, timeout: float, route=None) -> float:
    return max(timeout, PROXIED_MIN_TIMEOUT) if timeout < PROXIED_MIN_TIMEOUT and _proxied(url, route) else timeout


# A cloud sandbox's proxy refusing our hosts (claude.ai answers CONNECT with 403) or a sandbox without DNS (ChatGPT's
# ordinary chat): the user can change the first, and should move to Work mode for the second.
_SANDBOX_BLOCKED = re.compile(r"Tunnel connection failed: 403|\(HTTP 403\) during CONNECT|\b403 Forbidden|name resolution|Name or service not known|"
                              r"nodename nor servname|getaddrinfo failed|No address associated|Connection refused", re.I)


def sandbox_blocked(detail: str, reason: str = "") -> bool:
    """True in a cloud sandbox whose network refused or could not resolve our hosts."""
    return core.cloud_sandbox() and (reason in ("refused", "dns") or bool(_SANDBOX_BLOCKED.search(detail or "")))


DEFAULT_LIMIT = 8 << 20          # an API answer (manifest, guide part, list) is far smaller
ERROR_LIMIT = 64 << 10           # an error answer is a short JSON object
DOWNLOAD_LIMIT = 2 << 30         # a download without a published size (none comes near it)


def _expected_kind(url: str, headers: dict | None, expected: str | None) -> str:
    if expected:
        return expected
    accept = next((value.lower() for key, value in (headers or {}).items() if key.lower() == "accept"), "")
    for mime, kind in (("application/zip", "zip"), ("image/jpeg", "jpeg"), ("application/json", "json"),
                       ("text/markdown", "markdown")):
        if accept.startswith(mime):
            return kind
    return "json" if urllib.parse.urlsplit(url).path.endswith(".json") else "binary"


def _check_response(url: str, status: int, headers, prefix: bytes | None, expected: str, server: str = "") -> None:
    if status == 407:
        raise _network_error(proxy_transport.ProxyFailure("PROXY_AUTH", server, status=407), url)
    diagnosis = network_diagnosis.classify(url, status, headers, prefix, expected)
    if diagnosis:
        raise NetworkError(diagnosis.with_proxy(server).detail, diagnosis.cause)


def _read_bounded(response, limit: int, url: str, status: int, expected: str, method: str = "GET",
                  *, authenticated: bool = False) -> bytes:
    """The whole body, or TooLarge when it is (or says it is) longer than `limit`; never more than limit + 1 bytes
    read. The first bytes (at most network_diagnosis.PREFIX_LIMIT, and never past limit + 1) are looked at for a
    network's own page before the body counts as Theodore's."""
    server = getattr(response, "proxy_server", "")
    if status == 407:
        _check_response(url, status, response.headers, None, expected, server)
    declared = str(response.headers.get("Content-Length") or "") if response.headers is not None else ""
    if declared.isdigit() and int(declared) > limit:
        _check_response(url, status, response.headers, None, expected, server)
        if authenticated and 400 <= status < 500 and not network_diagnosis.from_theodore_edge(response.headers):
            raise _unexpected_http_error(url, status)
        raise TooLarge(limit)
    prefix = response.read(min(network_diagnosis.PREFIX_LIMIT, limit + 1)) or b""
    _check_response(url, status, response.headers, prefix if method != "HEAD" else None, expected, server)
    raw = prefix if len(prefix) > limit else prefix + (response.read(limit + 1 - len(prefix)) or b"")
    if len(raw) > limit:
        if authenticated and 400 <= status < 500 and not network_diagnosis.from_theodore_edge(response.headers):
            raise _unexpected_http_error(url, status)
        raise TooLarge(limit)
    if (expected == "json" and raw and (200 <= status < 300 or 400 <= status < 500)
            and not network_diagnosis.from_theodore_edge(response.headers)):
        try:
            json.loads(raw)
        except ValueError:
            raise NetworkError(f"{network_diagnosis.hostname(url)} returned invalid JSON", "WEB_FILTER") from None
    return raw


def request(method: str, url: str, *, bearer: str | None = None, body=None, headers: dict | None = None,
            timeout: float = 20.0, redirects: bool = True, limit: int | None = None, exact_timeout: bool = False,
            learn_refusals: bool = True, expected: str | None = None):
    """One HTTP exchange. Returns (status, headers, bytes) for 2xx and 304; raises ApiError or NetworkError.
    Every body is bounded: a success body longer than `limit` (DEFAULT_LIMIT when not given), or an error body longer
    than ERROR_LIMIT, raises TooLarge and is not read further. A `body` given as bytes is sent as it is (JSON).
    `exact_timeout`: the wait is not raised for a proxy. `learn_refusals=False`: a 401 or 403 changes nothing on this
    computer (the usage counts, which must never change what a command does)."""
    return _request(method, url, bearer, body, headers, timeout, redirects, limit, exact_timeout, learn_refusals, expected)


def _request(method, url, bearer, body, headers, timeout, redirects, limit, exact_timeout, learn_refusals,
             expected, initial=None):
    data = None
    hdrs = {"User-Agent": core.user_agent(), "Accept": "application/json, text/markdown;q=0.9, */*;q=0.1"}
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body, separators=(",", ":")).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    if bearer and may_carry_bearer(url):
        hdrs["Authorization"] = f"Bearer {bearer}"
    hdrs.update(headers or {})
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    kind = _expected_kind(url, headers, expected)
    try:
        bound = DEFAULT_LIMIT if limit is None else limit
        with _exchange(req, timeout, exact_timeout, redirects, bound, initial=initial, expected=kind) as resp:
            return _request_answer(resp, bound, resp.target_url, kind, method, hdrs, bearer, learn_refusals)
    except (OSError, http.client.HTTPException) as exc:
        raise _network_error(exc, url) from None


def _request_answer(resp, bound, url, kind, method, hdrs, bearer, learn_refusals):
    status = resp.status
    if status == 304:
        return 304, resp.headers, b""
    if 200 <= status < 300:
        return status, resp.headers, _read_bounded(resp, bound, url, status, kind, method)
    raw = _read_bounded(resp, ERROR_LIMIT, url, status, kind, method, authenticated="Authorization" in hdrs)
    raise _api_error(status, raw, resp.headers, "Authorization" in hdrs, url, bearer,
                     learn_refusals=learn_refusals)


def _unexpected_http_error(url: str, status: int) -> NetworkError:
    host = network_diagnosis.hostname(url)
    return NetworkError(f"{host} returned an unexpected HTTP {status} response", "WEB_FILTER")


def _api_error(http_status: int, raw: bytes, headers, authenticated: bool, url: str, bearer: str | None,
               *, learn_refusals: bool = True) -> ApiError:
    """Read the service's error envelope. Only a verified refusal changes the stored login."""
    code, message, reason, well_formed = f"http_{http_status}", "", "", False
    try:
        parsed = json.loads(raw.decode("utf-8"))
        err = parsed.get("error")
        if isinstance(err, dict) and isinstance(err.get("code"), str) and err["code"].strip():
            well_formed = True
            code, message = err["code"], str(err.get("message") or "")
            details = err.get("details")
            reason = str(details.get("reason") or "") if isinstance(details, dict) else ""
        elif isinstance(err, str) and not authenticated:
            code, message = err, str(parsed.get("error_description") or "")
    except (ValueError, AttributeError):
        pass
    if authenticated and not well_formed and 400 <= http_status < 500 and not network_diagnosis.from_theodore_edge(headers):
        raise _unexpected_http_error(url, http_status)
    if authenticated and well_formed and learn_refusals and _still_held(bearer):
        _signed_out(http_status, code, url, True)
    retry_after = headers.get("Retry-After") if headers is not None else None
    return ApiError(http_status, code, message, retry_after, reason, well_formed=well_formed)


def _still_held(bearer: str | None) -> bool:
    """Whether the credential a refused request carried is still the one stored on this computer. A logout releases the
    installation and deletes its credential: a request sent with it just before (a detached licence check, 0.5.10) is
    then refused as revoked, which is no news. Taken as one, it removed the engine and packs (withdraw.py), and a sign-in
    made meanwhile lost its new credential. Unknown (no bearer passed): held, as before."""
    if not bearer or holds(bearer):
        return True
    core.log("refusal of a credential this computer no longer holds (signed out or in again meanwhile): nothing changed")
    return False


def holds(bearer: str) -> bool:
    """Whether this is the credential stored on this computer now. Unreadable: yes, so nothing changes by default."""
    from . import credentials
    try:
        cred = credentials.load()
    except Exception:       # noqa: BLE001
        return True
    return bool(cred) and cred.get("installation_secret") == bearer


def replaced(bearer: str) -> bool:
    """Whether this computer holds another sign-in than the one a request carried: signed out, and in again, while it
    was on its way. Its answer is the old sign-in's, so the caller asks once more with the new one (a refused request
    did nothing). False when none is stored: a real refusal has just deleted it (_signed_out)."""
    from . import credentials
    try:
        cred = credentials.load()
    except Exception:       # noqa: BLE001  unreadable: the answer counts as it always did
        return False
    return bool(cred) and cred.get("installation_secret") != bearer


def _signed_out(http_status: int, code: str, url: str = "", well_formed: bool = False) -> None:
    """The service refused this installation's own credential. Whatever route learned it: a revoked or unknown
    installation loses the credential and the stored licence now, so no later command works from what is on disk; an
    account that is refused (403) loses the stored licence. Automatic reports being off is not a refusal of the account.
    A definitive refusal in the service's own error envelope also marks Theodore's engine, manual and packs for removal
    (withdraw.py; made at the end of the command, never while the engine runs). This is the one place that deletes them
    for a refusal: _api_error asks first whether the refused credential is still the one stored (_still_held), and a
    caller that deleted them again after it removed a newer sign-in (13 Dec 2026)."""
    if not well_formed:
        return
    from . import account, credentials, specimens, withdraw
    withdraw.note_refusal(http_status, code, url, well_formed)
    if code in DELETE_CREDENTIAL_ON or code in ("account_suspended", "entitlement_inactive"):
        specimens.sweep(everything=True)        # whatever command learned it: no specimen sheet is kept (never raises)
    if code in DELETE_CREDENTIAL_ON:
        core.mark_refused("revoked", code)      # the command ends with the sign-in block, whatever it does next (core.emit, cli.main)
        credentials.delete()
        account.delete_token()
        core.log(f"signed out by the service ({code}): credential and licence deleted")
    elif code in ("account_suspended", "entitlement_inactive"):
        core.mark_refused("suspended", code)    # the same, central: nothing runs or prints after it; the credential stays
        account.delete_token()
        core.log(f"account refused by the service ({code}): licence deleted, credential kept")
    elif code in DELETE_TOKEN_ON or (http_status in (401, 403) and code not in ("auto_reports_disabled", "device_proof_required")):
        account.delete_token()


def url_for(route: str, query: dict | None = None, **params) -> str:
    _method, template, _auth = ROUTES[route]
    path = template.format(**{k: urllib.parse.quote(str(v), safe="") for k, v in params.items()})
    url = core.config()["api_base"].rstrip("/") + path
    if query:
        url += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
    return url


def call(route: str, *, bearer: str | None = None, body=None, query: dict | None = None, headers: dict | None = None,
         timeout: float = 20.0, redirects: bool = True, limit: int | None = None, exact_timeout: bool = False,
         learn_refusals: bool = True, pool: "KeptAlive | None" = None, expected: str | None = None, **params):
    """`pool`: send it on one of the pool's kept-alive connections (KeptAlive), with the same answers and failures."""
    method, _template, needs_auth = ROUTES[route]
    if needs_auth and not bearer:
        raise sign_in_required()
    pool = pool or DEFAULT_POOL
    send = request if pool is None else pool.request
    if expected is None:
        expected = {"guide": "markdown", "guide_section": "markdown", "guide_specimen": "jpeg",
                    "guide_batch": "zip"}.get(route, "json")
    return send(method, url_for(route, query, **params), bearer=bearer if needs_auth else None, body=body,
                headers=headers, timeout=timeout, redirects=redirects, limit=limit, exact_timeout=exact_timeout,
                learn_refusals=learn_refusals, expected=expected)


def call_json(route: str, **kwargs):
    status, _headers, raw = call(route, expected="json", **kwargs)
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except ValueError:
        raise core.internal(f"the Theodore API answered {route} with something that is not JSON (HTTP {status}).") from None


# --- kept-alive connections to the API ------------------------------------------------------------------------------
# Texts and sheets are served online and authorised on every call (contract C6, Carl, 24 November 2026), so what a call
# must not pay is a new TCP and TLS set-up: 0.26 to 0.4 s from a desk, 7 to 10 s behind a TLS-inspecting proxy (P33).
# urllib cannot keep a connection (it sends Connection: close), so a KeptAlive pool speaks HTTP/1.1 itself through
# http.client: it keeps up to `idle_max` connections to the API origin open between calls and gives each request an
# idle one, or a new one when none is idle, so concurrent calls (one thread each: a lead and its designers) run side by
# side. It reaches the API as request() does (the address race for Theodore's hosts, the system's certificate store, the
# proxy the system names, through CONNECT with the proxy URL's basic credentials) and answers as request() does (the
# same statuses, bounds, errors and refusals). An idle connection that the server or a proxy closed shows when it is
# used: the request goes once more on a new connection, only when no byte of an answer arrived and the request may be
# sent twice (a GET; a caller says so for anything else). A redirect is answered by request(), with its own rules.
# Nothing is written to disk.

KEPT_IDLE_MAX = 8               # connections kept open while idle; more may be open at once, and close when done
KEPT_WARM = 5                   # opened side by side when the tool server starts: a lead and four designers at once
KEPT_IDLE_SECONDS = 240.0       # an idle connection older than this is closed rather than tried (proxies drop them)
_REUSED_LOST = (http.client.RemoteDisconnected, ConnectionResetError, ConnectionAbortedError, BrokenPipeError,
                ssl.SSLEOFError, ssl.SSLZeroReturnError)


def _peer_closed(connection: http.client.HTTPConnection) -> bool:
    """Whether the remote end has closed an idle kept connection: nothing is owed on it, so anything to read (the end
    of the stream, a reset, a TLS close) means it is no longer usable. Asked without waiting, before a request is sent
    on it, so no request is ever sent on a connection known closed."""
    sock = connection.sock
    if sock is None:
        return True
    try:
        readable, _writable, _broken = select.select([sock], [], [], 0)
    except (OSError, ValueError):
        return True
    return bool(readable)


class KeptAlive:
    """A pool of kept-alive connections to the API origin. Thread-safe; one per process (KEPT)."""

    def __init__(self, idle_max: int = KEPT_IDLE_MAX):
        self.idle_max = idle_max
        self.opened = 0                 # connections opened by this pool (tests; doctor)
        self._lock = threading.Lock()
        self._idle: list[tuple[tuple, http.client.HTTPConnection, float]] = []   # (route, connection, idle since)

    def _proxy(self, url: str, deadline: float, env=None):
        return proxy.route_for(url, env if env is not None else os.environ, deadline)

    def _route(self, url: str, decision=None) -> tuple | None:
        """Return the socket pool key for a single compatible route to the API."""
        scheme, host, port = _origin(url)
        if not host or (scheme, host, port) != _origin(str(core.config().get("api_base") or "")):
            return None
        decision = decision or self._proxy(url, time.monotonic() + 20)
        if decision is None:             # direct socket for callers overriding the resolver in tests
            decision = proxy.Route()
        if decision.failed or decision.native or len(decision.choices) != 1:
            return None
        proxy_url = decision.choices[0]
        if proxy_url and (decision.source == "mac" or _windows_proxy_auth(decision)) and proxy_transport.auth_method(proxy_url):
            return None
        if scheme == "http":
            return (scheme, host, port, None) if proxy_url is None and core.is_loopback_api() else None
        if scheme != "https" or (proxy_url is not None and urllib.parse.urlsplit(proxy_url).scheme.lower() != "http"):
            return None
        return scheme, host, port, proxy_url

    def _open(self, route: tuple, timeout: float) -> http.client.HTTPConnection:
        scheme, host, port, proxy = route
        if scheme == "http":
            connection: http.client.HTTPConnection = http.client.HTTPConnection(host, port, timeout=timeout)
        else:
            # A context of its own: truststore's holds a lock through each handshake and certificate check, so connections
            # opened at once on one context were set up one after another (about 150 ms apart on the Windows test machine).
            context = _ssl_context()
            if proxy:
                parts = urllib.parse.urlsplit(proxy)
                connection = _AnyAddressHTTPS(parts.hostname, parts.port or 80, context=context, timeout=timeout)
                tunnel = {}
                if parts.username is not None:
                    pair = f"{urllib.parse.unquote(parts.username)}:{urllib.parse.unquote(parts.password or '')}"
                    tunnel["Proxy-Authorization"] = "Basic " + base64.b64encode(pair.encode("utf-8")).decode("ascii")
                connection.set_tunnel(host, port, headers=tunnel)
            else:
                connection = _AnyAddressHTTPS(host, port, context=context, timeout=timeout)
        try:
            connection.connect()
        except BaseException:
            connection.close()
            raise
        with self._lock:
            self.opened += 1
        return connection

    def _take(self, route: tuple, timeout: float, fresh: bool = False) -> tuple[http.client.HTTPConnection, bool, float]:
        """(connection, reused, idle since): an idle connection of this route, the most recently used first, else a new
        one (`fresh`: always a new one). Connections gone stale, of another route (the API base changed), or that the
        remote end has closed while idle (an edge's idle timeout: seen before anything is sent on them) are closed."""
        found, dropped = None, []
        with self._lock:
            # The clock is read under the lock: a connection given back by another thread between a reading taken
            # before the lock and the lock itself was dated after that reading, read as idle for less than nothing and
            # closed as stale, and a new one opened in its place (release/0.5.0's linux-arm64 job: 9 opened where 6
            # requests at once need 6).
            now = time.monotonic()
            since = now
            kept = []
            for item in self._idle:
                if item[0] != route or not 0 <= now - item[2] <= KEPT_IDLE_SECONDS:
                    dropped.append(item[1])
                else:
                    kept.append(item)
            while kept and not fresh:
                _route, candidate, idle_since = kept.pop()
                if _peer_closed(candidate):
                    dropped.append(candidate)
                    continue
                found, since = candidate, idle_since
                break
            self._idle = kept
        for connection in dropped:
            connection.close()
        if found is not None:
            found.timeout = timeout
            if found.sock is not None:
                found.sock.settimeout(timeout)
            return found, True, since
        return self._open(route, timeout), False, now

    def _drop_idle(self, route: tuple, since: float) -> None:
        """Close this route's idle connections idle since `since` or longer: one of them proved closed by the remote
        end, so the idle timeout that closed it has most likely closed them too."""
        with self._lock:
            dropped = [item[1] for item in self._idle if item[0] == route and item[2] <= since]
            self._idle = [item for item in self._idle if not (item[0] == route and item[2] <= since)]
        for connection in dropped:
            connection.close()

    def _give(self, route: tuple, connection: http.client.HTTPConnection, response: http.client.HTTPResponse) -> None:
        """Keep the connection for the next request when its answer was read to the end and it may stay open."""
        if response.will_close or not response.isclosed():
            connection.close()
            return
        with self._lock:
            if len(self._idle) < self.idle_max:
                self._idle.append((route, connection, time.monotonic()))
                return
        connection.close()

    def warm(self, count: int = 1) -> None:
        """Open connections to the API in the background (TCP and TLS done), side by side, until `count` are idle, so
        the next requests, as many at once, find them. Never raises, never waits."""
        def one(route: tuple) -> None:
            try:
                connection = self._open(route, PROXIED_MIN_TIMEOUT if route[3] else 20.0)
            except Exception:       # noqa: BLE001  warming is a courtesy: the request opens its own connection
                return
            with self._lock:
                if len(self._idle) < self.idle_max:
                    self._idle.append((route, connection, time.monotonic()))
                    return
            connection.close()

        env = dict(os.environ)
        def run() -> None:
            try:
                url = str(core.config().get("api_base") or "").rstrip("/") + "/"
                decision = proxy.route_for(url, env, time.monotonic() + 20)
                if decision.source in ("windows", "gio") and not decision.static:
                    return                            # policy for / cannot authorize warming another URL
                route = self._route(url, decision)
            except Exception:       # noqa: BLE001
                return
            if route is None:
                return
            with self._lock:
                missing = min(count, self.idle_max) - sum(1 for item in self._idle if item[0] == route)
            for _ in range(missing - 1):
                threading.Thread(target=one, args=(route,), name="theodore-warm", daemon=True).start()
            if missing > 0:
                one(route)
        threading.Thread(target=run, name="theodore-warm", daemon=True).start()

    def close(self) -> None:
        with self._lock:
            idle, self._idle = self._idle, []
        for _route, connection, _since in idle:
            connection.close()

    def request(self, method: str, url: str, *, bearer: str | None = None, body=None, headers: dict | None = None,
                timeout: float = 20.0, redirects: bool = True, limit: int | None = None, exact_timeout: bool = False,
                learn_refusals: bool = True, again: bool | None = None, expected: str | None = None):
        """request() on a kept-alive connection: the same arguments, answers and failures. `again`: the request may
        be sent a second time when a reused connection turns out closed (default: GET and HEAD only)."""
        start, env = time.monotonic(), dict(os.environ)
        decision = self._proxy(url, start + timeout, env) or proxy.Route()
        route = self._route(url, decision)
        if route is None:
            return _request(method, url, bearer, body, headers, timeout, redirects, limit, exact_timeout,
                            learn_refusals, expected, initial=(decision, env, start))
        data = None
        hdrs = {"User-Agent": core.user_agent(), "Accept": "application/json, text/markdown;q=0.9, */*;q=0.1"}
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body, separators=(",", ":")).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        if bearer and may_carry_bearer(url):
            hdrs["Authorization"] = f"Bearer {bearer}"
        hdrs.update(headers or {})
        deadline = start + (timeout if exact_timeout else _timeout(url, timeout, decision))
        wait = max(0.001, deadline - time.monotonic())
        parts = urllib.parse.urlsplit(url)
        target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        twice = method in ("GET", "HEAD") if again is None else again
        fresh = False
        for attempt in (1, 2):
            try:
                connection, reused, since = self._take(route, wait, fresh=fresh)
            except (OSError, http.client.HTTPException) as exc:
                selected = route[3]
                failure = _connect_failure(exc, proxy.endpoint(selected)) if selected else None
                if failure and failure.status == 407 and (decision.source == "mac" or _windows_proxy_auth(decision)):
                    proxy_transport.require_auth(selected, "native" if decision.source == "mac" else "probe")
                    return _request(method, url, bearer, body, headers, deadline - start, redirects, limit,
                                    True, learn_refusals, expected, initial=(decision, env, start))
                if failure and failure.preconnect:
                    proxy.invalidate(url, os.environ)
                raise _network_error(failure or exc, url) from None
            try:
                connection.request(method, target, body=data, headers=hdrs)
                response = connection.getresponse()
            except _REUSED_LOST as exc:
                connection.close()
                if reused and twice and attempt == 1:
                    # The remote end closed it just as it was used (it was seen open before the request): once more,
                    # on a new connection, never another idle one; those idle as long go too. Only a failure on the
                    # new one is a network failure.
                    self._drop_idle(route, since)
                    fresh = True
                    continue
                raise _network_error(exc, url) from None
            except (OSError, http.client.HTTPException) as exc:
                connection.close()
                raise _network_error(exc, url) from None
            break
        return self._answer(route, connection, response, method, url, hdrs, redirects, limit, timeout, exact_timeout,
                            learn_refusals, bearer, body, headers, expected)

    def _answer(self, route, connection, response, method, url, hdrs, redirects, limit, timeout, exact_timeout,
                learn_refusals, bearer, body, headers, expected):
        status = response.status
        try:
            if status == 304:
                response.read()
                self._give(route, connection, response)
                return 304, response.headers, b""
            kind = _expected_kind(url, headers, expected)
            response.proxy_server = proxy.endpoint(route[3])
            _check_response(url, status, response.headers, None, kind, response.proxy_server)
            if 300 <= status < 400 and route[3] is None:
                # Keep the existing direct pool behavior and let the request path apply redirect rules.
                connection.close()
                return request(method, url, bearer=bearer, body=body, headers=headers, timeout=timeout,
                               redirects=redirects, limit=limit, exact_timeout=exact_timeout,
                               learn_refusals=learn_refusals, expected=expected)
            if status in (301, 302, 303, 307, 308):
                req = urllib.request.Request(url, headers=hdrs, method=method,
                                             data=(body if isinstance(body, bytes) else json.dumps(body).encode())
                                             if body is not None else None)
                try:
                    target = _redirect(req, response, redirects, {})
                except urllib.error.HTTPError:
                    target = None
                if target:
                    connection.close()
                    return request(target.get_method(), target.full_url, headers=dict(target.header_items()),
                                   bearer=bearer, timeout=timeout, redirects=redirects, limit=limit,
                                   exact_timeout=exact_timeout, learn_refusals=learn_refusals, expected=expected)
            bound = (DEFAULT_LIMIT if limit is None else limit) if 200 <= status < 300 else ERROR_LIMIT
            raw = _read_bounded(response, bound, url, status, kind, method, authenticated="Authorization" in hdrs)
        except (TooLarge, NetworkError):
            connection.close()
            raise
        except (OSError, http.client.HTTPException) as exc:
            connection.close()
            raise _network_error(exc, url) from None
        self._give(route, connection, response)
        if 200 <= status < 300:
            return status, response.headers, raw
        raise _api_error(status, raw, response.headers, "Authorization" in hdrs, url, bearer, learn_refusals=learn_refusals)


KEPT = KeptAlive()              # this process's pool: the tool server's calls and the service's
DEFAULT_POOL: KeptAlive | None = None       # every call() of the process goes on it (the tool server sets KEPT)


DOWNLOAD_ATTEMPTS = 3


def download(url: str, dest: Path, *, sha256: str, bearer: str | None = None, size: int | None = None,
             progress=None, timeout: float = 60.0, redirects: bool = True, resume: bool = False) -> Path:
    """Stream `url` to `dest` and check its sha256, fetching it afresh up to three times when the bytes that arrived do
    not match (a flaky network cuts or damages a download: ACCEPT-LOCAL2) or the connection fails on the way; then the
    last failure is raised. An answer of the service (HTTP 4xx), a file larger than published and a full disk are
    raised at once. Resumable downloads keep partial bytes under their expected checksum and request the remainder."""
    if resume:
        with contextlib.suppress(OSError):
            if dest.is_file() and (size is None or dest.stat().st_size == size) and core.sha256_file(dest) == sha256.lower():
                return dest
    attempt = 0
    while True:
        attempt += 1
        try:
            return _download_once(url, dest, sha256=sha256, bearer=bearer, size=size, progress=progress,
                                  timeout=timeout, redirects=redirects, resume=resume)
        except Status as status:
            if attempt >= DOWNLOAD_ATTEMPTS or "did not match its published checksum" not in status.summary:
                raise
            core.log(f"download {dest.name}: checksum mismatch, attempt {attempt} of {DOWNLOAD_ATTEMPTS}; fetching it again")
        except NetworkError as error:
            if attempt >= DOWNLOAD_ATTEMPTS or error.cause not in ("NETWORK",):
                raise
            core.log(f"download {dest.name}: {error.detail}, attempt {attempt} of {DOWNLOAD_ATTEMPTS}; retrying")
        try:
            quick = core.is_loopback_api()
        except core.Status:                 # the installer's plugin step runs before any launcher.json exists
            quick = False
        time.sleep(0.1 if quick else 2.0 * attempt)


def _download_once(url: str, dest: Path, *, sha256: str, bearer: str | None = None, size: int | None = None,
                   progress=None, timeout: float = 60.0, redirects: bool = True, resume: bool = False) -> Path:
    """Stream `url` to `dest` and check its sha256. A mismatch deletes the file and raises SETUP_FAILED."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    resume = resume and re.fullmatch(r"[0-9a-fA-F]{64}", sha256) is not None
    part = dest.with_name(f"{sha256.lower()}.part" if resume else dest.name + ".part")
    hdrs = {"User-Agent": core.user_agent()}
    if bearer and may_carry_bearer(url):        # a URL off the API origin is fetched without the credential
        hdrs["Authorization"] = f"Bearer {bearer}"
    digest, done = hashlib.sha256(), 0
    bound = size or DOWNLOAD_LIMIT
    try:
        if resume and part.is_file():
            with part.open("rb") as kept:
                done = os.fstat(kept.fileno()).st_size
                if 0 < done <= bound:
                    digest = hashlib.file_digest(kept, "sha256")
            if 0 < done <= bound and (size is None or done == size) and digest.hexdigest() == sha256.lower():
                core.replace(part, dest)
                return dest
            if done >= bound:
                _unlink(part)
                digest, done = hashlib.sha256(), 0
            if done:
                hdrs["Range"] = f"bytes={done}-"
        req = urllib.request.Request(url, headers=hdrs)
        with _exchange(req, timeout, False, redirects, max(bound, network_diagnosis.PREFIX_LIMIT), expected="binary") as resp:
            url = resp.target_url
            if resp.status == 416 and done:
                _unlink(part)
                raise NetworkError("the server rejected the saved download range")
            if not 200 <= resp.status < 300:
                raw = _read_bounded(resp, ERROR_LIMIT, url, resp.status, "binary", authenticated="Authorization" in hdrs)
                error = _api_error(resp.status, raw, resp.headers, "Authorization" in hdrs, url, bearer)
                raise ApiError(error.http_status, error.code, "", error.retry_after, well_formed=error.well_formed)
            server = getattr(resp, "proxy_server", "")
            _check_response(url, resp.status, resp.headers, None, "binary", server)
            declared = str(resp.headers.get("Content-Length") or "")
            length = int(declared) if declared.isdecimal() else 0
            if resp.status == 206:
                match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", resp.headers.get("Content-Range") or "")
                begin, end, total = map(int, match.groups()) if match else (0, 0, 0)
                if not done or begin != done or not begin <= end < total or total > bound or (size and total != size) \
                        or (length and length != end - begin + 1):
                    _unlink(part)
                    raise NetworkError("the server returned an invalid download range")
            else:
                # Servers that ignore Range send the whole file. Replace the prefix and verify that file normally.
                digest, done = hashlib.sha256(), 0
                total = size or length
            read = getattr(resp, "read1", resp.read) if resume else resp.read
            with part.open("ab" if done else "wb") as out:
                block = read(network_diagnosis.PREFIX_LIMIT)
                if not done:
                    _check_response(url, resp.status, resp.headers, block, "binary", server)
                while block:
                    if done + len(block) > bound:
                        out.close()
                        _unlink(part)
                        raise setup_failed("HASH_MISMATCH", f"{dest.name} is larger than its published size")
                    out.write(block)
                    digest.update(block)
                    done += len(block)
                    if progress and total:
                        progress(done * 100.0 / total)
                    block = read(min(1 << 18, bound + 1 - done))
            if resume and total and done < total:
                raise NetworkError(f"the download ended at {done} of {total} bytes")
    except (ApiError, TooLarge):
        _unlink(part)
        raise
    except NetworkError as exc:
        if not resume or exc.cause != "NETWORK":
            _unlink(part)
        raise
    except http.client.IncompleteRead as exc:
        if not resume:
            _unlink(part)
        raise _network_error(exc, url) from None
    except OSError as exc:
        if isinstance(exc, (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, ssl.SSLError)):
            if not resume:
                _unlink(part)
            raise _network_error(exc, url) from None
        _unlink(part)
        raise setup_failed("DISK", f"could not write {dest.name}: {exc}") from None
    if digest.hexdigest() != sha256.lower():
        _unlink(part)
        raise setup_failed("HASH_MISMATCH", f"{dest.name} did not match its published checksum")
    core.replace(part, dest)
    return dest


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


# --- failures as statuses ------------------------------------------------------------------------------------------------

def sign_in_required(detail: str = "this computer is not signed in to Theodore.") -> Status:
    from . import account       # imported here: account imports this module
    if account.cloud_pass_route():       # a cloud chat's workspace: the pass from the connector (account.workspace_sign_in_status)
        return account.workspace_sign_in_status(revoked=detail != account.NOT_SIGNED_IN)
    return Status("SIGN_IN_REQUIRED", detail,
                  f"run {quoted_launcher()} login --start and follow what it prints.",
                  "Theodore needs a one-time sign-in on this computer. I am starting it.")


def setup_network_failed(error: NetworkError, what: str) -> Status:
    detail = f"{error.detail} ({what})" if error.cause in network_diagnosis.DIAGNOSTIC_CAUSES or " via proxy" in error.detail else f"{what} ({error.detail})"
    return setup_failed(error.cause, detail, reason=error.reason)


def setup_failed(cause: str, detail: str, *, reason: str = "") -> Status:
    if cause in network_diagnosis.DIAGNOSTIC_CAUSES or " via proxy configuration " in detail or " via proxy " in detail:
        if not sandbox_blocked(detail, reason):
            return _diagnosis_status("SETUP_FAILED", cause, detail)
        cause = "NETWORK"       # a hosted sandbox's refusal: CONNECTOR_REQUIRED below, as for any refused connection there
    nexts = {
        "NETWORK": "check the internet connection, then run the same command again.",
        "DISK": f"free disk space or make {core.home().root} writable, then run the same command again.",
        "HASH_MISMATCH": "run the same command again. If it fails twice, stop and tell the user to write to support@theodoreand.ai.",
    }
    if cause == "DISK" and core.codex_sandboxed():
        # Codex's sandbox lets a command write only the workspace: the one approval Theodore needs is for this command
        # to run outside it, once (lane ORGDIRECT, TR-KN8R69).
        nexts["DISK"] = (f"this runs inside Codex's sandbox, which does not let Theodore write {core.home().root}. Run the same command "
                         f"again with permission to run outside the sandbox (one approval). That same command also writes Theodore's "
                         f"Codex rules, so its later commands are not asked about again (the user turns that off with "
                         f"{quoted_launcher()} hosts settings --remove).")
    tells = {
        "NETWORK": "Theodore could not download its files. Please check the internet connection.",
        "DISK": "Theodore could not write its files. The disk may be full or the folder protected.",
        "HASH_MISMATCH": "A Theodore download arrived damaged. I am trying again.",
    }
    if cause == "NETWORK" and sandbox_blocked(detail, reason):
        status = Status("CONNECTOR_REQUIRED", f"cause {cause}: {detail}; this cloud workspace cannot reach Theodore's sites, so "
                        "Theodore's engine cannot run here.", core.SANDBOX_NETWORK_NEXT, core.sandbox_network_tell())
    else:
        status = Status("SETUP_FAILED", f"cause {cause}: {detail}", nexts[cause], tells[cause])
    status.cause = cause
    return status


def _diagnosis_status(name: str, cause: str, detail: str) -> Status:
    # The attempted host comes first in diagnosis details, including in persisted setup failures.
    host, _, evidence = detail.partition(" ")
    issued = re.match(r"certificate verification failed, issued by '([^']+)'", evidence)
    site = core.site_base()
    page = f"{site}/install/network" if site else ""
    message = network_diagnosis.user_message(cause, host, issued[1] if issued else "", page, evidence=evidence)
    next_step = "tell the user the message below, word for word; nothing else is needed from them now."
    if cause == "WEB_FILTER":
        message, next_step = f"{message} {network_diagnosis.filter_fallback(site)}", network_diagnosis.filter_next(page)
    status = Status(name, f"cause {cause}: {detail}", next_step, message)
    status.cause = cause
    return status


def offline(error: NetworkError, what: str) -> Status:
    status = _offline(error, what)
    status.cause = error.cause
    return status


def _offline(error: NetworkError, what: str) -> Status:
    if error.cause == "LOCAL_FAULT":
        return core.internal(f"{what}: {error.detail}")
    # A hosted sandbox's proxy refusing Theodore's hosts (claude.ai answers CONNECT with 403) is the chat route's
    # CONNECTOR_REQUIRED, whatever cause the refusal was given where it was made; a company network's page elsewhere
    # keeps its own message.
    if sandbox_blocked(error.detail, error.reason):
        return Status("CONNECTOR_REQUIRED", f"{what}: the Theodore service could not be reached from this cloud workspace "
                      f"({error.detail}), so Theodore's engine cannot run here.", core.SANDBOX_NETWORK_NEXT, core.sandbox_network_tell())
    if error.cause in network_diagnosis.DIAGNOSTIC_CAUSES or " via proxy configuration " in error.detail or " via proxy " in error.detail:
        return _diagnosis_status("OFFLINE", error.cause, f"{error.detail} ({what})")
    return Status("OFFLINE", f"{what}: the Theodore service could not be reached ({error.detail}).",
                  "check the internet connection, then run the same command again.",
                  "Theodore could not reach its service. Please check the internet connection.")


def status_from(error: ApiError, what: str) -> Status:
    """Map an API error code to the status the assistant acts on (contract.API_ERRORS); the code is its cause."""
    status = _status_from(error, what)
    status.cause = error.code
    return status


# A rate-limit answer that asks for more than this is an allowance used up, not a moment of load.
LONG_WAIT_SECONDS = 120


def _status_from(error: ApiError, what: str) -> Status:
    name = API_ERRORS.get(error.code, (0, None))[1]
    if name is None:
        name = "RETRY" if error.http_status >= 500 else "INTERNAL"
    launcher = quoted_launcher()
    detail = f"{what}: {error.message or error.code}"
    if name == "SIGN_IN_REQUIRED":
        reason = "this device was signed out from the Theodore portal." if error.code == "installation_revoked" \
            else "this copy of Theodore was set up on another computer; this computer needs its own log in." \
            if error.code == "device_proof_invalid" else "this computer's sign-in is no longer valid."
        return sign_in_required(reason)
    if name == "NO_ENTITLEMENT":
        return Status(name, detail, f"do not retry. Tell the user; they can check their plan at {core.site_url('/app/plan')}.",
                      f"Your Theodore account does not currently include this skill. You can check your plan at {core.site_name('/app/plan')}.")
    if error.code == "auto_reports_disabled":
        # Off means off: nothing to ask, nothing to tell; only a report the user asked for goes out.
        # The client normally knows before sending (account.automatic_reports); this answer is the server's backstop.
        return Status(name, "automatic reports are off for this account; the Theodore service refused the report and did not store it.",
                      "do not retry and do not ask the user about it; continue with the user's task. Send a report only "
                      "when the user explicitly asks for one, with --origin user_requested.", None)
    if name == "UPDATE_REQUIRED":
        return Status(name, detail, f"run {launcher} update --apply, then run the same command again.",
                      "Theodore needs an update before it can continue. I am installing it.")
    if name == "RETRY":
        wait = error.retry_after or "60"
        if error.code == "rate_limited" and wait.strip().isdigit() and int(wait) > LONG_WAIT_SECONDS:
            # A limit per account and hour, not a busy service: waiting inside this command is pointless, and "busy,
            # I will try again in a moment" would be untrue for most of an hour.
            minutes = -(-int(wait) // 60)
            return Status(name, detail, f"do not wait for it and do not run this command again now: this account has "
                                        f"used what Theodore's service allows of this kind of request for about {minutes} "
                                        f"minutes. Go on with whatever does not need it; run the same command again after "
                                        f"that time if it is still needed.",
                          f"Theodore's service has taken as many of these requests as it allows for now. This one can go "
                          f"again in about {minutes} minutes.")
        return Status(name, detail, f"wait {wait} seconds, then run the same command again (at most three times).",
                      "Theodore's service is busy. I will try again in a moment.")
    if name == "USAGE":
        return core.usage(detail)
    return core.internal(f"{detail} (HTTP {error.http_status}).")
