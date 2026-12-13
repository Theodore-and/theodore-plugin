"""Proxy policy and native transfer fixtures. No machine proxy or trust-store changes."""
from __future__ import annotations

import concurrent.futures
import ctypes
import http.server
import json
import os
import socket
import subprocess
import tempfile
import sys
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "client"))
from theodore_client import api, core, proxy, proxy_transport, proxy_winhttp

URL = "https://theodore.invalid/first"
SECOND = "http://backup.invalid:8080"
FIRST = "http://proxy.invalid:3128"


class Routes(unittest.TestCase):
    def setUp(self):
        proxy.invalidate()
        self.addCleanup(proxy.invalidate)
        self.enterContext(mock.patch.object(proxy, "_mac_settings", None))

    def resolve(self, url=URL, env=None):
        return proxy.route_for(url, env or {}, time.monotonic() + 3)

    def test_environment_wins_for_scheme_and_matching_bypass_only(self):
        with mock.patch.object(proxy, "_discover", return_value=proxy.Route((SECOND,))) as native:
            env = {"HTTP_PROXY": FIRST, "https_proxy": SECOND, "NO_PROXY": "other.invalid"}
            self.assertEqual(self.resolve(env=env).choices, (SECOND,))
            self.assertEqual(self.resolve("http://theodore.invalid/", env).choices, (FIRST,))
            self.assertEqual(self.resolve(env={**env, "no_proxy": ".theodore.invalid"}).choices, (None,))
            native.assert_not_called()
            self.assertEqual(self.resolve(env={"HTTP_PROXY": FIRST, "NO_PROXY": "other.invalid"}).choices, (SECOND,))
            native.assert_called_once()

    def test_no_policy_and_pac_direct_are_distinct_from_failed_resolution(self):
        with mock.patch.object(proxy, "_discover", side_effect=[
            proxy.Route(), proxy.Route(source="windows"), TimeoutError("private PAC query"),
        ]):
            self.assertEqual(self.resolve().choices, (None,))
            self.assertEqual(self.resolve(URL + "/direct").source, "windows")
            failure = self.resolve(URL + "/broken", {"WSL_PAC_URL": "http://user:secret@pac.invalid/pac?secret"})
            self.assertTrue(failure.failed)
            self.assertEqual(failure.config_host, "pac.invalid")
            self.assertNotIn("secret", repr(failure))

    def test_route_is_cached_by_actual_url_and_caller_and_expires(self):
        with mock.patch.object(proxy, "_discover", side_effect=[
            proxy.Route((FIRST, SECOND, None)), proxy.Route((None,)), proxy.Route((SECOND,)), proxy.Route((FIRST,)),
        ]) as native:
            self.assertEqual(self.resolve().choices, (FIRST, SECOND, None))
            self.assertEqual(self.resolve(URL + "?route=direct").choices, (None,))
            self.assertEqual(self.resolve(env={"no_proxy": "unrelated.invalid"}).choices, (SECOND,))
            self.assertEqual(self.resolve().choices, (FIRST, SECOND, None))
            # the last argument is the platform's settings generation (None off Windows and macOS; a tuple on Windows)
            native.assert_called_with(URL, {"no_proxy": "unrelated.invalid"}, mock.ANY, mock.ANY)
            with mock.patch.object(proxy, "TTL", 0):
                proxy.invalidate(URL, {})
                self.assertEqual(self.resolve().choices, (FIRST,))
            self.assertEqual(native.call_count, 4)

    def test_an_expired_route_is_resolved_again(self):
        with mock.patch.object(proxy, "_discover", side_effect=[proxy.Route((FIRST,)), proxy.Route((SECOND,))]), \
                mock.patch.object(proxy.time, "monotonic", return_value=100) as clock:
            self.assertEqual(self.resolve().choices, (FIRST,))
            clock.return_value += proxy.TTL + 1
            self.assertEqual(self.resolve().choices, (SECOND,))

    def test_failed_discovery_cannot_choose_direct(self):
        with mock.patch.object(proxy, "_windows") as windows, mock.patch.object(proxy.sys, "platform", "linux"):
            windows.resolve.return_value = {"failed": True, "pac": "http://pac.invalid/config"}
            route = self.resolve(env={"WSL_PAC_URL": "http://pac.invalid/config"})
            self.assertTrue(route.failed)
            self.assertEqual(route.config_host, "pac.invalid")
            self.assertEqual(route.choices, ())

    def test_wsl_interop_keeps_order_and_transfers_on_windows(self):
        with mock.patch.object(proxy, "_windows") as windows, mock.patch.object(proxy.sys, "platform", "linux"):
            windows.resolve.return_value = {"routes": ["http://127.0.0.1:8000", SECOND, None]}
            env = {"WSL_PAC_URL": "http://pac.invalid/config", "WSL_INTEROP": "/run/wsl/1"}
            route = self.resolve(env=env)
            self.assertEqual(route.native, "wsl")
            self.assertEqual(route.choices, ("http://127.0.0.1:8000", SECOND, None))
            windows.resolve.assert_called_once_with(URL, env["WSL_PAC_URL"], env, mock.ANY)

    def test_misses_coalesce_under_one_deadline(self):
        entered, release = threading.Event(), threading.Event()

        def discover(*_):
            entered.set()
            if not release.wait(2):
                raise TimeoutError()
            return proxy.Route((FIRST,))

        with mock.patch.object(proxy, "_discover", side_effect=discover) as native:
            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                futures = [pool.submit(self.resolve) for _ in range(6)]
                self.assertTrue(entered.wait(2))
                release.set()
                self.assertEqual([f.result().choices for f in futures], [(FIRST,)] * 6)
            native.assert_called_once()

    def test_warm_direct_does_not_spawn_or_resolve_again(self):
        with mock.patch.object(proxy, "_discover", return_value=proxy.Route(static=True)) as discover:
            with mock.patch.object(proxy.subprocess, "Popen", side_effect=AssertionError("spawn on direct path")):
                self.resolve()
                self.resolve(URL + "/next")
            discover.assert_called_once()

    def test_cache_is_bounded_and_mac_generation_invalidation_is_immediate(self):
        with mock.patch.object(proxy, "_mac_settings", return_value=b"one") as generation, \
                mock.patch.object(proxy, "_discover", return_value=proxy.Route()) as discover, \
                mock.patch.object(proxy, "CAPACITY", 2):
            self.resolve()
            generation.return_value = b"two"
            self.resolve()
            self.resolve(URL + "/2")
            self.resolve(URL + "/3")
            self.resolve()
            self.assertEqual(discover.call_count, 5)


class DirectTransport(unittest.TestCase):
    def test_0518_direct_opener_and_request_count_with_no_warm_subprocesses(self):
        requests = []

        class Origin(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_):
                pass

            def do_GET(self):
                requests.append(self.path)
                if self.path == "/redirect":
                    self.send_response(302)
                    self.send_header("Location", "/guide")
                    payload = b""
                else:
                    self.send_response(200)
                    payload = b"{}"
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        origin = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Origin)
        worker = threading.Thread(target=origin.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(origin.server_close)
        self.addCleanup(origin.shutdown)
        base = f"http://127.0.0.1:{origin.server_port}"
        pool = api.KeptAlive()
        self.addCleanup(pool.close)
        proxy.invalidate()
        self.addCleanup(proxy.invalidate)
        env = {key: value for key, value in os.environ.items() if not key.lower().endswith("_proxy")}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(proxy, "_mac_settings", None), \
                mock.patch.object(proxy, "_discover", return_value=proxy.Route(static=True)) as discover, \
                mock.patch.object(core, "config", return_value={"api_base": base}), \
                mock.patch.object(core, "is_loopback_api", return_value=True), \
                mock.patch.object(api, "_OPENERS", {}), \
                mock.patch.object(subprocess, "Popen", side_effect=AssertionError("spawn on direct path")) as spawned:
            with mock.patch.object(api, "_opener", wraps=api._opener) as build:
                self.assertEqual(api.request("GET", base + "/redirect")[2], b"{}")
                build.assert_called_once_with(True)
            opener = api._opener(True)
            # These are the installed urllib handlers used for an empty proxy setting in 0.5.18.
            kinds = {type(handler) for handler in opener.handlers}
            self.assertIn(api._HTTPSHandler, kinds)
            self.assertIn(api._Redirects, kinds)
            self.assertNotIn(api._ResolvedProxyHandler, kinds)
            self.assertNotIn(api._SingleExchange, kinds)
            self.assertFalse(any(isinstance(handler, urllib.request.ProxyHandler) for handler in opener.handlers))
            pool.warm()
            for _ in range(100):
                if pool._idle:
                    break
                threading.Event().wait(0.02)
            self.assertEqual(pool.opened, 1)
            with mock.patch.object(socket, "getaddrinfo", side_effect=AssertionError("DNS on the warm path")) as lookup:
                self.assertEqual(pool.request("GET", base + "/warm")[2], b"{}")
                lookup.assert_not_called()
            self.assertEqual(pool.opened, 1)
            spawned.assert_not_called()
            discover.assert_called_once()
        self.assertEqual(requests, ["/redirect", "/guide", "/warm"])

    @unittest.skipIf(sys.platform == "win32", "Unix shell launcher and installer")
    def test_0518_direct_curl_arguments(self):
        root = Path(__file__).resolve().parents[1]
        for relative in ("install/install.sh", "plugins/theodore/skills/pptx/scripts/theodore"):
            with self.subTest(entry=relative):
                source = (root / relative).read_text()
                fn = source[source.index("curl_once()"):source.index("curl_host() {")]
                command = fn + r"""
fixture() { printf '%s\n' "$@"; }
CURL=fixture
CURL_DATA=
curl_once https://dl.invalid/client -q -sS --proto =https --connect-timeout 20 --speed-limit 1024 --speed-time 60 -m 1800 -o "$1" --retry 2
"""
                child = subprocess.run(["/bin/sh", "-c", command, "fixture", "with spaces/client"], check=True,
                                       capture_output=True, text=True, timeout=5)
                self.assertEqual(child.stdout.splitlines(), ["-q", "-sS", "--proto", "=https", "--connect-timeout",
                    "20", "--speed-limit", "1024", "--speed-time", "60", "-m", "1800", "-o", "with spaces/client",
                    "--retry", "2", "-w", "%{http_code} %{time_appconnect}", "https://dl.invalid/client"])


class WinHTTPResolver(unittest.TestCase):
    def test_windows_structures_and_auto_options(self):
        pointer = ctypes.sizeof(ctypes.c_void_p)
        self.assertEqual(ctypes.sizeof(proxy_winhttp.UserConfig), 4 * pointer)
        self.assertEqual(proxy_winhttp.UserConfig.pac.offset, pointer)
        self.assertEqual(ctypes.sizeof(proxy_winhttp.ProxyInfo), 3 * pointer)
        self.assertEqual(proxy_winhttp.ProxyInfo.proxy.offset, pointer)
        self.assertEqual(ctypes.sizeof(proxy_winhttp.AutoProxyOptions), 16 + 2 * pointer)
        self.assertEqual(proxy_winhttp.AutoProxyOptions.pac.offset, 8)
        self.assertEqual(proxy_winhttp.AutoProxyOptions.reserved_flags.offset, 8 + 2 * pointer)
        for pac, flags, detect in ((None, 1, 3), ("", 1, 3), ("http://pac.invalid/a.pac", 2, 0)):
            with self.subTest(pac=pac):
                opts = proxy_winhttp.auto_options(pac)
                self.assertEqual((opts.flags, opts.detect, opts.pac), (flags, detect, pac or None))
                self.assertEqual((opts.reserved, opts.reserved_flags, opts.auto_logon), (None, 0, 0))

    def test_no_wpad_is_direct_and_cached_across_urls_until_settings_change(self):
        api = mock.Mock()
        api.user.return_value = (True, "", "", "")
        api.machine.return_value = ("", "")
        error = OSError("WPAD not found")
        error.winerror = proxy_winhttp.ERROR_WINHTTP_AUTODETECTION_FAILED
        api.automatic.side_effect = error
        resolver = proxy_winhttp.WindowsResolver(api)
        with mock.patch.object(proxy_winhttp, "resolver", return_value=resolver), \
                mock.patch.object(proxy, "_mac_settings", None), \
                mock.patch.object(proxy, "_windows_generation", return_value=(0,)) as generation, \
                mock.patch.object(proxy.sys, "platform", "win32"), \
                mock.patch.object(subprocess, "Popen") as spawn:
            self.addCleanup(proxy.invalidate)
            deadline = time.monotonic() + 3
            self.assertEqual(proxy.route_for(URL, {}, deadline), proxy.Route(static=True))
            self.assertEqual(proxy.route_for("https://other.invalid/", {}, deadline), proxy.Route(static=True))
            api.automatic.assert_called_once_with(api.open.return_value, URL, "", mock.ANY)
            api.machine.assert_called_once()
            generation.return_value = (1,)
            api.machine.return_value = ("http=plain.invalid:3128;https=secure.invalid:8080", "*.inside.invalid")
            self.assertEqual(proxy.route_for(URL, {}, deadline).choices, ("http://secure.invalid:8080",))
            self.assertEqual(proxy.route_for("https://test.inside.invalid/", {}, deadline).choices, (None,))
            self.assertEqual(api.automatic.call_count, 2)
            api.close.assert_called_once()
            spawn.assert_not_called()

    def test_deadline_bounds_a_blocked_native_call(self):
        api = mock.Mock()
        pac = "http://pac.invalid/config"
        api.user.return_value = (False, pac, "", "")
        entered, release = threading.Event(), threading.Event()

        def blocked(*_):
            entered.set()
            release.wait(5)
            return (FIRST,)

        api.automatic.side_effect = blocked
        resolver = proxy_winhttp.WindowsResolver(api)
        try:
            route = resolver.resolve(URL, (0,), time.monotonic() + 0.2)
            self.assertTrue(entered.is_set())
            self.assertTrue(route.failed)
            self.assertEqual(route.config_host, "pac.invalid")
            self.assertFalse(release.is_set())
            self.assertTrue(resolver.lock.locked())
        finally:
            release.set()
            if resolver.lock.acquire(timeout=5):
                resolver.lock.release()

    @unittest.skipUnless(sys.platform == "win32", "calls WinHTTP with a local PAC")
    def test_native_pac_returns_routes_for_each_url(self):
        class Pac(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = (b'function FindProxyForURL(url, host) { '
                        b'if (shExpMatch(url, "*/direct")) return "DIRECT"; '
                        b'return "PROXY proxy.invalid:3128; PROXY backup.invalid:8080"; }')
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ns-proxy-autoconfig")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        native = proxy_winhttp.WinHTTP()
        native.user()  # Exercise the real WinINET struct and the matching GlobalFree calls.
        native.machine()
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Pac) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            session = native.open("Theodore tests", proxy_winhttp.WINHTTP_ACCESS_TYPE_NO_PROXY, None, None, 0)
            self.assertTrue(session)
            try:
                pac = f"http://127.0.0.1:{server.server_port}/test.pac"
                deadline = time.monotonic() + 10
                self.assertEqual(native.automatic(session, "http://theodore.invalid/direct", pac, deadline), (None,))
                self.assertEqual(native.automatic(session, "http://theodore.invalid/other", pac, deadline),
                                 (FIRST, SECOND))
            finally:
                native.close(session)
                server.shutdown()
                thread.join()


@unittest.skipUnless(sys.platform == "win32", "inbox Windows PowerShell")
class WindowsPolicy(unittest.TestCase):
    def test_powershell_helper_builds_wpad_and_pac_parameters(self):
        source = str(proxy.HELPERS / "proxy-windows.ps1.txt").replace("'", "''")
        code = ("$env:THEODORE_PROXY_SOURCE_ONLY='1'; "
                f". ([ScriptBlock]::Create([IO.File]::ReadAllText('{source}'))); "
                "foreach ($ptr in @([IntPtr]::Zero, [IntPtr]::new(1))) { "
                "$o=[TheodoreWinHttp]::AutoOptions($ptr); "
                "'{0},{1},{2},{3},{4},{5}' -f $o.Flags,$o.Detect,$o.Pac,$o.Reserved,$o.Reserved2,$o.Login }")
        result = subprocess.run(proxy.windows_command() + ["-Command", code], check=True, timeout=25,
                                capture_output=True, text=True)
        self.assertEqual(result.stdout.splitlines(), ["1,3,0,0,0,0", "2,0,1,0,0,0"])

    def test_machine_static_scheme_and_bypass(self):
        helper = proxy.HELPERS / "proxy-windows.ps1.txt"
        source = str(helper).replace("'", "''")
        code = ("$env:THEODORE_PROXY_SOURCE_ONLY='1'; "
                f". ([ScriptBlock]::Create([IO.File]::ReadAllText('{source}'))); "
                "$p = 'http=plain.invalid:3128;https=secure.invalid:8080'; "
                "Get-TheodoreStatic $p '<local>;*.inside.invalid' ([Uri]'https://theodore.invalid/x'); "
                "Get-TheodoreStatic $p '<local>;*.inside.invalid' ([Uri]'https://one.inside.invalid/x')")
        child = subprocess.run(proxy.windows_command() + ["-Command", code], timeout=25, check=True,
                               capture_output=True, text=True)
        self.assertEqual(child.stdout.splitlines(), ["http://secure.invalid:8080"])

    # With an empty module cache PowerShell looks through every module on the computer for the first cmdlet it does not
    # know: 12 to 28 s on hosted Windows (13 Dec 2026), past the 8.5 s the installer gives its resolver, so a computer
    # behind a proxy could not install. Here that search can find nothing, so a helper that needs it fails at once,
    # however fast the machine is.
    NO_SEARCH = "$env:PSModulePath = 'C:\\theodore-no-modules'; $PSModuleAutoLoadingPreference = 'None'; "

    def helper(self, text, env=None, given=""):
        code = self.NO_SEARCH + ". ([ScriptBlock]::Create($env:PX_CODE))"
        return subprocess.run(proxy.windows_command() + ["-Command", code], input=given, capture_output=True, text=True,
                              timeout=60, env={**os.environ, "PX_CODE": text, **(env or {})})

    def test_no_helper_needs_powershell_to_search_the_modules(self):
        class Proxy(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "4")
                self.end_headers()
                self.wfile.write(b"body")

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Proxy)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        endpoint = f"http://127.0.0.1:{server.server_port}"
        install = Path(__file__).resolve().parents[1] / "install"
        resolver = (proxy.HELPERS / "proxy-windows.ps1.txt").read_text(encoding="ascii")
        with self.subTest(helper="none: the search is really off"):
            self.assertNotEqual(self.helper("$ErrorActionPreference='Stop'; Join-Path a b").returncode, 0)
        with self.subTest(helper="proxy-resolve"):
            env = {"PX_URL": URL, "NO_PROXY": "theodore.invalid", "THEODORE_PROXY_SOURCE_ONLY": "1",
                   "HTTPS_PROXY": "", "ALL_PROXY": ""}
            done = self.helper(resolver + "\n" + (install / "proxy-resolve.ps1.txt").read_text(encoding="ascii"), env)
            self.assertEqual((done.returncode, done.stdout.split()), (0, ["DIRECT"]), done.stderr)
        with self.subTest(helper="proxy-stage"), tempfile.TemporaryDirectory() as temp:
            env = {"CH_URL": "http://theodore.invalid/file", "PX_STATUS": "SYS", "PX_ENDPOINT": endpoint, "PX_LIMIT": "30",
                   "PX_OUT": str(Path(temp, "body")), "WORK": temp, "CURL_BODY": "", "PX_HEAD": ""}
            done = self.helper((install / "proxy-stage.ps1.txt").read_text(encoding="ascii"), env)
            self.assertEqual((done.returncode, done.stdout.split()), (0, ["200", "0"]), done.stderr)
            self.assertEqual(Path(temp, "body").read_bytes(), b"body")
            self.assertTrue(Path(temp, "headers.txt").read_text().startswith("HTTP/1.1 200"))
        with self.subTest(helper="proxy-transfer"):
            spec = {"url": "http://theodore.invalid/file", "method": "GET", "timeout": 30, "proxy": endpoint, "headers": {},
                    "body": None, "limit": 100, "errorLimit": 100}
            done = self.helper((proxy.HELPERS / "proxy-transfer.ps1.txt").read_text(encoding="ascii"),
                               given=json.dumps(spec) + "\n")
            self.assertEqual(done.returncode, 0, done.stderr)
            meta, _, body = done.stdout.partition("\n")
            self.assertEqual((json.loads(meta)["status"], body), (200, "body"))


@unittest.skipUnless(sys.platform == "darwin", "requires the macOS URL Loading System")
class MacSession(unittest.TestCase):
    def setUp(self):
        self.seen = []
        seen = self.seen

        class Fixture(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def answer(self):
                data = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                seen.append((self.command, self.path, data))
                status, body = 200, b"fixture bytes"
                if self.path.endswith("/pac"):
                    status = 200
                    body = ('function FindProxyForURL(url, host) { return "PROXY 127.0.0.1:%s"; }'
                            % self.server.server_port).encode()
                if self.path.endswith("/pac-unavailable"):
                    status, body = 404, b"no PAC here"
                if self.path.endswith("/redirect"):
                    self.send_response(302)
                    self.send_header("Location", "http://theodore.invalid/forbidden")
                    self.end_headers()
                    return
                if self.path.endswith("/denied"):
                    status, body = 403, b"denied"
                if self.path.endswith("/large"):
                    body = b"a" * 200000
                self.send_response(status)
                self.send_header("Content-Type", "application/x-ns-proxy-autoconfig" if self.path.endswith("/pac") else "text/plain")
                self.end_headers()
                if self.command != "HEAD":
                    try:
                        self.wfile.write(body)
                    except (BrokenPipeError, ConnectionResetError):
                        pass

            do_GET = do_HEAD = do_POST = answer

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fixture)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_port

    def transfer(self, path, method="GET", body=None, bound=64, dictionary=None):
        req = urllib.request.Request("http://theodore.invalid/" + path, data=body, method=method)
        setting = dictionary or {"HTTPEnable": 1, "HTTPProxy": "127.0.0.1", "HTTPPort": self.port}
        with proxy_transport.mac_exchange(req, None, time.monotonic() + 12, bound, 64, os.environ,
                                          dictionary=setting) as result:
            try:
                return result.status, result.read(), result.proxy_server
            finally:
                result.close()

    def test_proxy_methods_redirect_limit_and_endpoint(self):
        self.assertEqual(self.transfer("artifact", "HEAD")[:2], (200, b""))
        self.assertEqual(self.transfer("artifact")[:2], (200, b"fixture bytes"))
        self.assertEqual(self.transfer("activate", "POST", b"exact bytes")[:2], (200, b"fixture bytes"))
        self.assertEqual(self.transfer("redirect")[0], 302)
        self.assertEqual(self.transfer("large", bound=380)[:2], (200, b"a" * 381))
        self.assertEqual(self.transfer("denied"), (403, b"denied", f"127.0.0.1:{self.port}"))
        self.assertEqual([row for row in self.seen if row[0] == "POST"],
                         [("POST", "http://theodore.invalid/activate", b"exact bytes")])
        self.assertFalse(any(path.endswith("/forbidden") for _, path, _ in self.seen))

    def test_unavailable_explicit_pac_never_connects_to_a_reachable_origin(self):
        target = f"http://127.0.0.1:{self.port}/direct-origin"
        req = urllib.request.Request(target)
        with proxy_transport.mac_exchange(req, None, time.monotonic() + 10, 64, 64, os.environ,
                                          dictionary={"ProxyAutoConfigEnable": 0}) as direct:
            self.assertEqual(direct.status, 200)
            direct.close()
        self.assertEqual(self.seen, [("GET", "/direct-origin", b"")])
        self.seen.clear()
        port = socket.socket()
        self.addCleanup(port.close)
        port.bind(("127.0.0.1", 0))
        for pac in (f"http://127.0.0.1:{port.getsockname()[1]}/pac",
                    f"http://127.0.0.1:{self.port}/pac-unavailable"):
            with self.subTest(pac=pac), self.assertRaises(proxy_transport.ProxyFailure) as caught:
                with proxy_transport.mac_exchange(req, None, time.monotonic() + 10, 64, 64, os.environ,
                        dictionary={"ProxyAutoConfigEnable": 1, "ProxyAutoConfigURLString": pac},
                        config_host="127.0.0.1"):
                    self.fail("the unavailable PAC yielded an origin response")
            self.assertTrue(caught.exception.resolution)
            self.assertEqual(caught.exception.config, "127.0.0.1")
        self.assertTrue(any(path == "/pac-unavailable" for _, path, _ in self.seen))
        self.assertFalse(any(path.endswith("/direct-origin") for _, path, _ in self.seen))

    def test_local_pac_fetch_and_proxy_transfer(self):
        pac = f"http://127.0.0.1:{self.port}/pac"
        with tempfile.TemporaryDirectory() as folder:
            copy = Path(folder) / "proxy-macos.js"
            script = (proxy.HELPERS / copy.name).read_text()
            # Keep the real PAC fetch and native HTTP transfer. Replace only the CFNetwork evaluator in this copy.
            script = script.replace("function evaluatePAC(script, target) {",
                "function evaluatePAC(script, target) {\n" +
                f"    return script.includes('PROXY 127.0.0.1:{self.port}') ? ['http://127.0.0.1:{self.port}'] : [];")
            copy.write_text(script)
            with mock.patch.object(proxy, "HELPERS", copy.parent):
                status, body, _ = self.transfer("artifact",
                    dictionary={"ProxyAutoConfigEnable": 1, "ProxyAutoConfigURLString": pac})
        self.assertEqual((status, body), (200, b"fixture bytes"))
        self.assertEqual(self.seen, [("GET", "/pac", b""), ("GET", "http://theodore.invalid/artifact", b"")])

    def test_local_pac_in_session_dictionary(self):
        probe = r"""ObjC.import('Cocoa'); ObjC.import('CFNetwork');
const script = $('function FindProxyForURL(url, host) {return "DIRECT";}');
const target = $.NSURL.URLWithString('http://theodore.invalid/');
const error = Ref();
const result = $.CFNetworkCopyProxiesForAutoConfigurationScript(script, target, error);
const choices = ObjC.deepUnwrap(ObjC.castRefToObject(result));
if (choices && choices.length) 'available';
else $.CFErrorGetCode(error[0]);"""
        child = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", probe], check=True,
                               capture_output=True, text=True, timeout=10)
        if child.stdout.strip() == "308":
            self.skipTest("CFNetwork returns PAC error 308 on a known-good script in this process environment")
        self.assertEqual(child.stdout.strip(), "available")
        pac = f"http://127.0.0.1:{self.port}/pac"
        status, body, _ = self.transfer("artifact", dictionary={"ProxyAutoConfigEnable": 1, "ProxyAutoConfigURLString": pac})
        self.assertEqual((status, body), (200, b"fixture bytes"))
        self.assertTrue(any(path.endswith("/pac") for _, path, _ in self.seen))
