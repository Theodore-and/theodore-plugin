"""Reproduction fixtures from the independent system-proxy review."""
from __future__ import annotations

import base64
import contextlib
import gzip
import hashlib
import http.server
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from tests import support
from theodore_client import api, core, desktop, proxy, proxy_transport

ROOT = support.ROOT
PAGE = ROOT / "install" / "install.md"
TARGET = "https://theodoreand.ai/install.sh"
WINDOWS_TARGET = "https://api.theodoreand.ai/v1/keys"
PROXY = "http://127.0.0.1:3128"
CODE = "ABCD-2345"


def published():
    heading, *lines = PAGE.read_text(encoding="utf-8").splitlines()
    page = re.search(r"macOS/Linux `([^`]+)`", heading)[1]
    installer = next(line.strip().partition(":")[2].strip() for line in lines if line.strip().startswith("macOS/Linux:"))
    cmd_page = re.search(r"cmd `([^`]+)`", heading)[1]
    cmd_install = next(line.strip().partition(":")[2].strip() for line in lines if line.strip().startswith("Windows cmd:"))
    return page, installer, cmd_page, cmd_install


def route_env(folder):
    env = {key: val for key, val in os.environ.items() if not key.lower().endswith("_proxy")
           and not key.startswith("WSL_")}
    return {**env, "HOME": str(folder), "XDG_CONFIG_HOME": str(folder), "TMPDIR": str(folder),
            "PATH": str(folder) + os.pathsep + env["PATH"]}


def executable(folder, name, body):
    file = folder / name
    file.write_text("#!/bin/sh\n" + body)
    file.chmod(0o755)
    return file


@unittest.skipIf(os.name == "nt", "POSIX desktop native shells")
class PublishedPosix(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.env = route_env(self.folder)
        executable(self.folder, "uname", "echo Linux\n")
        executable(self.folder, "timeout", 'shift 3; exec "$@"\n')
        executable(self.folder, "gsettings", "exit 1\n")
        executable(self.folder, "curl", r'''
printf '%s\n' "$@" >"$HOME/curl-args"
while [ "$#" -gt 0 ]; do
    case "$1" in -o) shift; cp "$HOME/served" "$1" || exit 1 ;; --config) cat >"$HOME/curl-config" ;; esac
    shift
done
printf 200
''')

    def run_line(self, shell, line):
        return subprocess.run(shell + ["-c", line], cwd=self.folder, env=self.env, timeout=15,
                              capture_output=True, text=True)

    def test_review_published_commands_execute_under_zsh_bash_and_sh(self):
        page, installer, *_ = published()
        for name in ("zsh", "bash", "sh"):
            with self.subTest(shell=name):
                resolved = shutil.which(name)
                if not resolved:
                    self.skipTest(f"{name} is unavailable")
                shell = [resolved] + (["-f"] if name == "zsh" else [])
                (self.folder / "served").write_text("Theodore fixture page\n")
                read = self.run_line(shell, page.replace("{{ACTIVATION_CODE}}", CODE))
                self.assertEqual(read.returncode, 0, read.stderr)
                self.assertIn("Theodore fixture page", read.stdout)
                self.assertIn(f"code={CODE}", (self.folder / "curl-config").read_text())
                plain = self.run_line(shell, page.replace("?code={{ACTIVATION_CODE}}", ""))
                self.assertEqual(plain.returncode, 0, plain.stderr)
                self.assertIn("Theodore fixture page", plain.stdout)
                self.assertNotIn("?code=", (self.folder / "curl-config").read_text())
                script = b'printf "ran installer %s %s\\n" "$@"\n'
                (self.folder / "served").write_bytes(script)
                line = installer.replace("{{SHA256_INSTALL_SH}}", hashlib.sha256(script).hexdigest())
                install = self.run_line(shell, line.replace("{{ACTIVATION_CODE}}", CODE))
                self.assertEqual(install.returncode, 0, install.stderr)
                self.assertIn(f"ran installer --code {CODE}", install.stdout)

    def test_review_gnome_manual_proxy_is_used_before_runtime(self):
        executable(self.folder, "gsettings", '''
case "$2/$3" in
  org.gnome.system.proxy/mode) echo "'manual'" ;;
  org.gnome.system.proxy/ignore-hosts) echo "['localhost', '.inside.invalid']" ;;
  org.gnome.system.proxy.https/host) echo "'manual.proxy.invalid'" ;;
  org.gnome.system.proxy.https/port) echo 3128 ;;
  *) exit 1 ;;
esac
''')
        self._assert_desktop_proxy("http://manual.proxy.invalid:3128")

    def test_review_kde_manual_proxy_is_used_before_runtime(self):
        self.env["XDG_CURRENT_DESKTOP"] = "KDE"
        (self.folder / "kioslaverc").write_text(
            "[Proxy Settings]\nProxyType=1\nhttpsProxy=http://kde.proxy.invalid 8080\n"
            "NoProxyFor=localhost,.inside.invalid\n")
        self._assert_desktop_proxy("http://kde.proxy.invalid:8080")

    def test_gnome_pac_uses_the_installed_desktop_resolver(self):
        executable(self.folder, "gsettings", '''
case "$3" in
  mode) echo "'auto'" ;;
  autoconfig-url) echo "'http://pac.invalid/policy'" ;;
  *) exit 1 ;;
esac
''')
        executable(self.folder, "gjs", 'cat >"$HOME/pac-target"; echo http://pac-selected.invalid:3128\n')
        self._assert_desktop_proxy("http://pac-selected.invalid:3128", has_bypass=False)
        self.assertEqual((self.folder / "pac-target").read_text().strip(), TARGET)

    def _assert_desktop_proxy(self, endpoint, *, has_bypass=True):
        page, *_ = published()
        (self.folder / "served").write_text("proxy-only fixture page\n")
        fixture = self.folder / "curl"
        fixture.write_text(fixture.read_text().replace('while [', f'case " $* " in *" --proxy {endpoint} "*) ;; *) exit 47 ;; esac\nwhile [', 1))
        executable(self.folder, "sleep", "exit 0\n")
        for shell in (["/bin/sh"], [shutil.which("zsh"), "-f"]):
            if shell[0]:
                issued = self.run_line(shell, page.replace("{{ACTIVATION_CODE}}", CODE))
                self.assertEqual(issued.returncode, 0, issued.stdout + issued.stderr)
        source = (ROOT / "install" / "install.sh").read_text()
        source = source[source.index("\nproxy_helper()"):source.index("\n# --- end proxy bootstrap")]
        command = source + '\nproxy_platform=Linux; proxy_dir=$HOME; proxy_route "$1"'
        decision = self.run_line(["/bin/sh"], command.replace('proxy_route "$1"', f'proxy_route "{TARGET}"'))
        self.assertEqual(decision.stdout.splitlines(), [endpoint], decision.stderr)
        if has_bypass:
            bypass = self.run_line(["/bin/sh"], command.replace('proxy_route "$1"', 'proxy_route https://host.inside.invalid/file'))
            self.assertEqual(bypass.stdout.strip(), "DIRECT", bypass.stderr)
        self.env["HTTPS_PROXY"] = "http://exported.invalid:80"
        self.assertEqual(self.run_line(["/bin/sh"], command.replace('proxy_route "$1"', f'proxy_route "{TARGET}"')).stdout.strip(), "ENV")


class WindowsFirstHop(unittest.TestCase):
    def test_review_cmd_limit_includes_expanded_profile_pin_and_code(self):
        profile = "C:\\Users\\Redirected Profile\\" + "x" * 130
        profile = profile[:130]
        self.assertEqual(len(profile), 130)
        for raw in published()[2:]:
            with self.subTest(installer="certutil" in raw):
                line = raw.replace("{{SHA256_INSTALL_CMD}}", "0123456789abcdef" * 4)
                line = line.replace("{{ACTIVATION_CODE}}", CODE)
                line = line.replace("%LOCALAPPDATA%", profile).replace("%SystemRoot%", r"C:\Windows")
                self.assertLessEqual(len(line), 8191, f"expanded cmd length {len(line)}")
                self.assertIn(r'%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe', raw)

    def test_compact_power_shell_entry_runs_the_private_payload_and_keeps_its_exit(self):
        powershell = proxy.windows_command() if os.name == "nt" else ([shutil.which("pwsh"), "-NoProfile", "-NonInteractive"])
        if not powershell[0]:
            self.skipTest("PowerShell is unavailable")
        payload = base64.b64encode(gzip.compress(b"exit 42")).decode("ascii")
        for raw in published()[2:]:
            encoded = re.search(r"-EncodedCommand ([a-zA-Z0-9+/=]+)", raw)[1]
            result = subprocess.run(powershell + ["-EncodedCommand", encoded], timeout=10, capture_output=True,
                                    env={**os.environ, "PX_SCRIPT": payload})
            self.assertEqual(result.returncode, 42, result.stderr)

    @unittest.skipUnless(os.name == "nt", "runs the actual Windows batch labels")
    def test_review_batch_env_challenge_and_unconfigured_direct_path(self):
        for source in (ROOT / "install" / "install.cmd", support.LAUNCHER_DIR / "theodore.cmd"):
            for mode in ("direct", "negotiate", "ntlm", "configured"):
                with self.subTest(source=source.name, mode=mode), tempfile.TemporaryDirectory() as temp:
                    self.run_batch(source, mode, Path(temp))

    def run_batch(self, source, mode, folder):
        fixture = folder / "curl-fixture.py"
        fixture.write_text('''import os, sys
from pathlib import Path
args = sys.argv[1:]
mode = os.environ['REVIEW_MODE']
work = Path(os.environ['WORK'])
if args[0] == 'reg':
    if mode == 'configured' and len(args) == 3: print('    AutoDetect    REG_DWORD    0x1')
elif args[0] == 'netsh':
    print('reset proxy')
elif '-V' in args:
    print('Features: SSPI')
elif '--help' in args:
    print('--proxy-negotiate --proxy-ntlm')
else:
    with (work / 'calls').open('a') as log: print(' '.join(args), file=log)
    headers = Path(args[args.index('-D') + 1])
    if mode in ('negotiate', 'ntlm') and '-U' not in args:
        headers.write_text('HTTP/1.1 407 Proxy Authentication Required\\nProxy-Authenticate: ' + mode + '\\n')
        print('000 0')
        sys.exit(56)
    headers.write_text('HTTP/1.1 200 OK\\n')
    print('200 0')
''', encoding="ascii")
        text = source.read_text(encoding="utf-8")
        start = text.index("\n:proxy_route\n")
        end = text.index("\n:host_addresses\n", start)
        # Only replace the external processes. Keep route, CONNECT, and curl dispatch control flow from the shipped file.
        labels = text[start:end].replace('"%CURL%"', '"%REVIEW_PY%" "%REVIEW_CURL%"')
        for name in ("reg", "netsh"):
            labels = labels.replace(f'"%SYS32%\\{name}.exe"', f'"%REVIEW_PY%" "%REVIEW_CURL%" {name}')
        labels = re.sub(r"(?m)^for /f .* -Command .* do call :proxy_route_line .*$",
                        'echo resolver-called\ncall :proxy_route_line "FAILED"', labels)
        batch = folder / "review.cmd"
        batch.write_bytes((r'''@echo off
setlocal DisableDelayedExpansion
set "SYS32=%SystemRoot%\System32"
set "CURL_ARGS=-q"
set "CURL_ERR=%WORK%\error"
set "PX_LIMIT=8"
call :curl_host 1 "%REVIEW_URL%"
echo %PX_STATUS% %HTTP% %CRC%
exit /b 0
''' + labels).replace("\n", "\r\n").encode("ascii"))
        env = {key: value for key, value in os.environ.items() if not key.lower().endswith("_proxy")}
        url = WINDOWS_TARGET if mode in ("negotiate", "ntlm") else "http://127.0.0.1/artifact"
        env.update(WORK=str(folder), REVIEW_PY=sys.executable, REVIEW_CURL=str(fixture), REVIEW_MODE=mode, REVIEW_URL=url)
        if mode in ("negotiate", "ntlm"):
            env["HTTPS_PROXY"] = PROXY
        result = subprocess.run([env["COMSPEC"], "/d", "/c", str(batch)], env=env, timeout=30,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        if mode == "configured":
            self.assertIn("resolver-called", result.stdout)
            self.assertIn("FAILED 000 5", result.stdout)
            self.assertFalse((folder / "calls").exists())
        else:
            self.assertNotIn("resolver-called", result.stdout)
            calls = (folder / "calls").read_text().splitlines()
            if mode in ("negotiate", "ntlm"):
                self.assertIn("ENV 200 0", result.stdout)
                self.assertEqual(len(calls), 2)
                self.assertNotIn("-U :", calls[0])
                self.assertIn(f"--proxy-{mode} -U :", calls[1])
                self.assertNotIn("--proxy ", calls[1])  # curl keeps the exact caller environment route
            else:
                self.assertIn("DIRECT 200 0", result.stdout)
                self.assertEqual(len(calls), 1)


class RuntimeReview(unittest.TestCase):
    def setUp(self):
        self.env = {}
        self.deadline = time.monotonic() + 5

    def requesting(self, route):
        req = urllib.request.Request(WINDOWS_TARGET, headers={"Authorization": "Bearer review-fixture"})
        return api._one_exchange(req, route, PROXY, self.deadline, 4096, self.env, None, 1)

    def test_review_windows_cached_bearer_uses_inbox_powershell(self):
        child = mock.Mock()
        child.poll.return_value = 0
        child.stdout.readline.return_value = b'{"status":200,"headers":{}}\n'
        with mock.patch.dict(os.environ, {"SystemRoot": r"C:\Windows"}), \
                mock.patch.object(proxy_transport, "auth_method", return_value="powershell"), \
                mock.patch.object(subprocess, "Popen", return_value=child) as spawn:
            with self.requesting(proxy.Route((PROXY,), source="windows")):
                pass
        program = spawn.call_args.args[0][0].replace("/", "\\")
        self.assertEqual(program, r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe")
        self.assertNotIn("review-fixture", str(spawn.call_args.args[0]))
        self.assertIn(b"Bearer review-fixture", child.stdin.write.call_args.args[0])
        finished = subprocess.CompletedProcess([], 0, b"")
        with mock.patch.dict(os.environ, {"SystemRoot": r"C:\Windows"}), \
                mock.patch.object(core, "IS_WINDOWS", True), mock.patch.object(subprocess, "run", return_value=finished) as run:
            desktop.app_started_at()
        self.assertEqual(run.call_args.args[0][0].replace("/", "\\"), program)

    def test_review_exported_windows_proxy_retries_advertised_integrated_auth(self):
        self.env["HTTPS_PROXY"] = PROXY
        req = urllib.request.Request(WINDOWS_TARGET)
        route = proxy._env_overrides(req.full_url, self.env)
        opener = mock.Mock()
        opener.open.side_effect = urllib.error.URLError(OSError("Tunnel connection failed: 407 Proxy Authentication Required"))
        challenged = proxy_transport.AuthUnavailable("PROXY_AUTH", "127.0.0.1:3128", status=407)
        with mock.patch.object(sys, "platform", "win32"), mock.patch.object(api, "_opener", return_value=opener), \
                mock.patch.object(proxy_transport, "auth_method", return_value=""), \
                mock.patch.object(proxy_transport, "require_auth"), \
                mock.patch.object(proxy_transport, "curl_exchange", side_effect=challenged) as curl, \
                mock.patch.object(proxy_transport, "powershell_exchange", return_value=contextlib.nullcontext(object())) as ps:
            with self.requesting(route):
                pass
        self.assertEqual(curl.call_args.args[1], PROXY)
        self.assertTrue(curl.call_args.kwargs["auth"])
        self.assertEqual(ps.call_args.args[1], PROXY)
        self.assertFalse(ps.call_args.kwargs.get("interop", False))

    def test_review_curl_uses_only_an_advertised_integrated_scheme_after_connect(self):
        for advertised, method in (("NTLM, Negotiate", "negotiate"), ("NTLM", "ntlm")):
            with self.subTest(advertised=advertised):
                children = [mock.Mock(), mock.Mock()]
                for child in children:
                    child.poll.return_value = 0
                children[0].stdout = io.BytesIO(f"HTTP/1.1 407 Authentication Required\r\nProxy-Authenticate: {advertised}\r\n\r\n".encode())
                children[1].stdout = io.BytesIO(b"HTTP/1.1 200 Connection established\r\n\r\nHTTP/1.1 200 OK\r\n\r\norigin")
                req = urllib.request.Request(WINDOWS_TARGET, headers={"Authorization": "Bearer review-fixture"})
                with mock.patch.object(proxy_transport, "_supports_auth", return_value=True), \
                        mock.patch.object(proxy_transport, "auth_method", return_value=""), \
                        mock.patch.object(proxy_transport, "require_auth"), \
                        mock.patch.object(subprocess, "Popen", side_effect=children) as spawn:
                    with proxy_transport.curl_exchange(req, PROXY, self.deadline, {}, windows=True, auth=True) as result:
                        self.assertEqual((result.status, result.read()), (200, b"origin"))
                initial, integrated = [call.args[0] for call in spawn.call_args_list]
                self.assertNotIn("--proxy-user", initial)
                self.assertIn("--proxy-" + method, integrated)
                self.assertEqual(integrated[integrated.index("--proxy-user") + 1], ":")
                for child, cmd in zip(children, (initial, integrated)):
                    self.assertIn(b'proxy = "http://127.0.0.1:3128"', child.stdin.write.call_args.args[0])
                    self.assertNotIn("review-fixture", str(cmd))

    def test_review_refused_hosted_proxy_keeps_connector_required(self):
        for reason in (ConnectionRefusedError(), socket.gaierror()):
            with self.subTest(reason=type(reason)), \
                    mock.patch.dict(os.environ, {"THEODORE_EPHEMERAL": "1", "HTTPS_PROXY": PROXY}), \
                    mock.patch.object(api, "_opener") as opener:
                opener.return_value.open.side_effect = urllib.error.URLError(reason)
                with self.assertRaises(api.NetworkError) as caught:
                    api.request("GET", WINDOWS_TARGET)
                self.assertEqual(api.offline(caught.exception, "fixture").name, "CONNECTOR_REQUIRED")
                self.assertEqual(api.setup_network_failed(caught.exception, "fixture").name, "CONNECTOR_REQUIRED")

    def test_review_late_popen_is_reaped_and_unregistered(self):
        resolver = proxy._WindowsResolver()
        child = mock.Mock()
        child.poll.return_value = None
        now = [10.0]

        def late_spawn(*_args, **_kw):
            now[0] = 12.0
            return child

        with mock.patch.object(proxy.time, "monotonic", side_effect=lambda: now[0]), \
                mock.patch.object(subprocess, "Popen", side_effect=late_spawn):
            with self.assertRaises(TimeoutError):
                resolver.resolve(WINDOWS_TARGET, "", {}, 11.0)
        child.kill.assert_called_once_with()
        child.wait.assert_called_once_with()
        self.assertIsNone(resolver.child)

    def test_unavailable_resolver_program_still_reports_file_not_found(self):
        resolver = proxy._WindowsResolver()
        with mock.patch.object(subprocess, "Popen", side_effect=FileNotFoundError):
            with self.assertRaises(FileNotFoundError):
                resolver.resolve(WINDOWS_TARGET, "", {}, self.deadline)
        self.assertIsNone(resolver.child)

    def test_review_windows_no_policy_stays_direct_without_resolver(self):
        native = mock.Mock(return_value={"failed": True})
        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.object(proxy, "_windows_policy_configured", create=True, return_value=False), \
                mock.patch.object(proxy._windows, "resolve", native):
            route = proxy._discover(WINDOWS_TARGET, {}, self.deadline, None)
        self.assertEqual(route.choices, (None,))
        self.assertFalse(route.failed)
        native.assert_not_called()

    def test_review_windows_empty_user_store_and_direct_winhttp_need_no_resolver(self):
        winhttp = mock.Mock()
        winhttp.WinHttpGetIEProxyConfigForCurrentUser.return_value = 0

        def machine_configuration(pointer):
            pointer._obj.access = 1
            return 1

        winhttp.WinHttpGetDefaultProxyConfiguration.side_effect = machine_configuration
        with mock.patch.object(proxy.ctypes, "WinDLL", create=True, side_effect=[winhttp, mock.Mock()]), \
                mock.patch.object(proxy.ctypes, "get_last_error", create=True, return_value=2):
            self.assertFalse(proxy._windows_policy_configured())

    def test_review_native_metadata_with_html_headers_stops_before_any_body(self):
        child = mock.Mock()
        child.poll.return_value = None

        def header_only(argv, **_kw):
            if len(argv) > 7:
                Path(argv[-1]).write_text(json.dumps({"status": 200, "headers": {"Content-Type": "text/html"}}))
            return child

        req = urllib.request.Request("https://theodoreand.ai/artifact")
        # The legacy helper would wait for the entire body and see only a timeout.
        with mock.patch.object(subprocess, "Popen", side_effect=header_only), \
                mock.patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("native-fixture", 3)):
            with self.assertRaises(proxy_transport.ProxyFailure) as caught:
                with proxy_transport.mac_exchange(req, None, self.deadline, 4096, 4096, {}, expected="binary"):
                    self.fail("the HTML headers were already sufficient to stop the exchange")
        self.assertEqual(caught.exception.cause, "WEB_FILTER")
        child.kill.assert_called_once_with()
        child.wait.assert_called_once_with()


@unittest.skipUnless(sys.platform == "darwin", "macOS URLSession")
class MacSlowBlockPage(unittest.TestCase):
    def test_review_block_page_headers_and_prefix_stop_a_stalled_pac_download(self):
        for media, prefix in (("text/html", b"blocked by the company proxy"),
                              ("application/octet-stream", b"<!doctype html><html>blocked")):
            with self.subTest(media=media):
                self.check_block_page(media, prefix)

    def check_block_page(self, media, prefix):
        records = []
        release = threading.Event()

        class Proxy(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                records.append(self.path)
                self.send_response(200)
                if self.path == "/pac":
                    body = b'function FindProxyForURL(u,h) {return "PROXY localhost:3128";}'
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_header("Content-Type", media)
                    self.send_header("Content-Length", "10000")
                    self.end_headers()
                    if prefix:
                        self.wfile.write(prefix)
                    self.wfile.flush()
                    release.wait(12)

        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Proxy) as server, tempfile.TemporaryDirectory() as temp:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                folder = Path(temp)
                helper = proxy.HELPERS / "proxy-macos.js"
                source = helper.read_text().replace("function evaluatePAC(script, target) {",
                    f"function evaluatePAC(script, target) {{ return ['http://127.0.0.1:{server.server_port}'];")
                (folder / helper.name).write_text(source)
                pac = {"ProxyAutoConfigEnable": 1,
                       "ProxyAutoConfigURLString": f"http://127.0.0.1:{server.server_port}/pac"}
                exchange = proxy_transport.mac_exchange
                def session(*args, **kw):
                    return exchange(*args, **kw, dictionary=pac)
                url = "http://theodore.invalid/artifact"
                target = folder / "artifact"
                # Bound the broken path too, so the red fixture doesn't spend the production proxy minimum.
                with mock.patch.object(proxy, "HELPERS", folder), \
                        mock.patch.object(proxy, "route_for", return_value=proxy.Route(native="mac")), \
                        mock.patch.object(proxy_transport, "mac_exchange", side_effect=session), \
                        mock.patch.object(api, "PROXIED_MIN_TIMEOUT", 2.5), \
                        mock.patch.object(api, "DOWNLOAD_ATTEMPTS", 2), \
                        mock.patch.object(core, "user_agent", return_value="review"), \
                        mock.patch.object(core, "is_loopback_api", return_value=True):
                    started = time.monotonic()
                    with self.assertRaises(api.NetworkError) as caught:
                        api.download(url, target, sha256="0" * 64, timeout=2.5)
                    elapsed = time.monotonic() - started
                self.assertEqual(caught.exception.cause, "WEB_FILTER")
                self.assertLess(elapsed, 2.5)
                self.assertEqual(records, ["/pac", url])
                self.assertFalse(target.with_suffix(".part").exists())
            finally:
                release.set()
                server.shutdown()
                worker.join()
