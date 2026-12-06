"""Reproduction fixtures from the independent system-proxy review."""
from __future__ import annotations

import contextlib
import hashlib
import http.server
import io
import json
import os
import re
import shlex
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
from theodore_client import api, core, desktop, proxy, proxy_transport, proxy_winhttp

ROOT = support.ROOT
PAGE = ROOT / "install" / "install.md"
TARGET = "https://theodoreand.ai/install.sh"
WINDOWS_TARGET = "https://api.theodoreand.ai/v1/keys"
PROXY = "http://127.0.0.1:3128"
CODE = "ABCD-2345"


def published():
    heading, body = PAGE.read_text(encoding="utf-8").split("\n\n", 1)
    lines = body.splitlines()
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


@unittest.skipIf(os.name == "nt", "POSIX native shells")
class PublishedPosix(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.env = route_env(self.folder)
        mktemp = shlex.quote(shutil.which("mktemp"))
        executable(self.folder, "mktemp", f'exec {mktemp} "$@" "$HOME/setup.XXXXXX"\n')
        executable(self.folder, "sleep", "exit 0\n")
        executable(self.folder, "timeout", 'shift 3; exec "$@"\n')
        executable(self.folder, "gsettings", "exit 1\n")
        executable(self.folder, "curl", r'''
printf 'curl\n' >>"$HOME/fetches"
printf '%s\n' "$@" >"$HOME/curl-args"
if [ "${CURL_EXIT:-0}" -ne 0 ]; then
    printf '%s\n' "${CURL_ERROR:-curl: connection refused}" >&2
    exit "$CURL_EXIT"
fi
while [ "$#" -gt 0 ]; do
    case "$1" in -o) shift; cp "$HOME/served" "$1" || exit 1 ;; esac
    shift
done
''')
        executable(self.folder, "nscurl", r'''
printf 'native\n' >>"$HOME/fetches"
printf '%s\n' "$@" >"$HOME/native-args"
while [ "$#" -gt 0 ]; do
    case "$1" in
        -D) shift; printf 'HTTP/2 %s Fixture\n\n' "${NATIVE_STATUS:-200}" >"$1" ;;
        -o) shift; cp "$HOME/served" "$1" || exit 1 ;;
    esac
    shift
done
exit "${NATIVE_EXIT:-0}"
''')

    def run_line(self, shell, line, **extra_env):
        # Replace only the absolute executable with the fixture. The published control flow runs as written.
        line = line.replace("/usr/bin/nscurl", shlex.quote(str(self.folder / "nscurl")))
        (self.folder / "fetches").unlink(missing_ok=True)
        return subprocess.run(shell + ["-c", line], cwd=self.folder, env={**self.env, **extra_env}, timeout=15,
                              capture_output=True, text=True)

    def test_review_published_commands_execute_under_zsh_bash_and_sh(self):
        page, installer, *_ = published()
        script = b'printf "ran installer %s %s\\n" "$@"\n'
        install = installer.replace("{{SHA256_INSTALL_SH}}", hashlib.sha256(script).hexdigest())
        curl_opts = ["-q", "--proto", "=https", "-fsS", "--connect-timeout", "10"]
        for name in ("zsh", "bash", "sh"):
            resolved = shutil.which(name)
            if not resolved:
                continue
            shell = [resolved] + (["-f"] if name == "zsh" else [])
            for code in (0, 7):
                for command, url, payload, output, opts, calls in (
                    (page.replace("{{ACTIVATION_CODE}}", CODE), f"https://theodoreand.ai/install.md?code={CODE}",
                     b"Theodore fixture page\n", "Theodore fixture page", curl_opts, 3),
                    (page.replace("?code={{ACTIVATION_CODE}}", ""), "https://theodoreand.ai/install.md",
                     b"Theodore fixture page\n", "Theodore fixture page", curl_opts, 3),
                    (install.replace("{{ACTIVATION_CODE}}", CODE), TARGET, script, f"ran installer --code {CODE}",
                     curl_opts + ["--retry", "2", "--retry-delay", "2", "--retry-connrefused"], 1),
                ):
                    with self.subTest(shell=name, curl_exit=code, url=url):
                        (self.folder / "served").write_bytes(payload)
                        result = self.run_line(shell, command, CURL_EXIT=str(code))
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertIn(output, result.stdout)
                        args = (self.folder / "curl-args").read_text().splitlines()
                        self.assertEqual(args[:-3], opts)
                        self.assertEqual((args[-3], args[-1]), ("-o", url))
                        output_dir = Path(args[-2]).parent
                        self.assertTrue(output_dir.is_relative_to(self.folder))
                        self.assertEqual(output_dir.stat().st_mode & 0o077, 0, "the download folder is private")
                        trace = (self.folder / "fetches").read_text().splitlines()
                        self.assertEqual(trace, ["curl"] * calls + ["native"] if code else ["curl"])
                        if code:
                            native = (self.folder / "native-args").read_text().splitlines()
                            self.assertEqual(native[0:3], ["--ignore-location", "-m", "35"])
                            self.assertEqual(native[-1], url)

    def test_native_fallback_is_gated_by_curl_error_and_requires_http_200(self):
        page = published()[0].replace("{{ACTIVATION_CODE}}", CODE)
        (self.folder / "served").write_text("fixture block page")
        for code, response, attempted in ((5, "", True), (6, "", True), (7, "", True), (28, "", True),
                                          (35, "", True), (56, "", True), (22, "error: 407", True),
                                          (22, "error: 403", False), (60, "", False)):
            with self.subTest(curl_exit=code, response=response):
                result = self.run_line(["/bin/sh"], page, CURL_EXIT=str(code), CURL_ERROR=response, NATIVE_STATUS="404")
                self.assertEqual(result.returncode, code)
                self.assertNotIn("fixture block page", result.stdout)
                trace = (self.folder / "fetches").read_text().splitlines()
                self.assertEqual(trace.count("native"), int(attempted))
        for status, exit_code in (("302", "0"), ("407", "0"), ("200", "7")):
            with self.subTest(native_status=status, native_exit=exit_code):
                result = self.run_line(["/bin/sh"], page, CURL_EXIT="7", NATIVE_STATUS=status, NATIVE_EXIT=exit_code)
                self.assertEqual(result.returncode, 7)
                self.assertNotIn("fixture block page", result.stdout)
        install = published()[1].replace("{{SHA256_INSTALL_SH}}", "0" * 64).replace("{{ACTIVATION_CODE}}", CODE)
        (self.folder / "served").write_text("<!doctype html><title>fixture block page</title>")
        result = self.run_line(["/bin/sh"], install, CURL_EXIT="7")
        self.assertEqual(result.returncode, 68)
        self.assertIn("The download from theodoreand.ai was replaced", result.stderr)
        self.assertNotIn("fixture block page", result.stdout + result.stderr)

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
    def test_published_first_hops_fit_the_release_budget_without_payloads(self):
        from tools import sync_launchers

        text = PAGE.read_text(encoding="utf-8")
        for env in sync_launchers.ORIGINS:
            heading, body = sync_launchers.stamp_site(text, env).split("\n\n", 1)
            self.assertLessEqual(max(map(len, heading.splitlines())), 2243 + 400)
            for shell, published_label, release_size in (
                ("macOS/Linux", "macOS/Linux", 1227),
                ("PowerShell", "Windows PowerShell", 1774),
                ("cmd", "Windows cmd", 1895),
            ):
                with self.subTest(env=env, shell=shell):
                    installer = next(line for line in body.splitlines() if line.strip().startswith(published_label + ":"))
                    page = re.search(rf"{re.escape(shell)} `([^`]+)`", heading)[1]
                    for command in (page, installer):
                        self.assertLessEqual(len(command), release_size + 400, len(command))
                        self.assertNotRegex(command, r"(?i)base64|gzip|encodedcommand|px_script|osascript")

    def test_review_cmd_limit_includes_expanded_profile_pin_and_code(self):
        profile = "C:\\Users\\Redirected Profile\\" + "x" * 130
        profile = profile[:130]
        self.assertEqual(len(profile), 130)
        for raw in published()[2:]:
            with self.subTest(installer="certutil" in raw):
                line = raw.replace("{{SHA256_INSTALL_CMD}}", "0123456789abcdef" * 4)
                line = line.replace("{{ACTIVATION_CODE}}", CODE)
                line = line.replace("%LOCALAPPDATA%", profile).replace("%SystemRoot%", r"C:\Windows")
                filename, url = re.search(r'for %I in \("([^"]+)"\) do @for /f "delims=" %U in \("([^"]+)"\)', line).groups()
                expanded = {"%I": f'"{filename}"', "%~I": filename, "%~dpI": filename.rsplit("\\", 1)[0] + "\\",
                            "%U": url, "%~U": url}
                line = re.sub(r"%~dpI|%~I|%~U|%I|%U", lambda match: expanded[match[0]], line)
                self.assertLessEqual(len(line), 8191, f"expanded cmd length {len(line)}")
                self.assertIn(r'%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe', raw)

    def test_inbox_web_fallback_checks_status_and_saves_raw_bytes(self):
        powershell = proxy.windows_command() if os.name == "nt" else ([shutil.which("pwsh"), "-NoProfile", "-NonInteractive"])
        if not powershell[0]:
            self.skipTest("PowerShell is unavailable")
        fixture = """
function Invoke-WebRequest {
    param($Uri, [switch]$UseBasicParsing, $Proxy, [switch]$ProxyUseDefaultCredentials,
          $TimeoutSec, $MaximumRedirection, $OutFile, [switch]$PassThru)
    if ($Proxy -ne 'http://proxy.invalid:3128' -or !$ProxyUseDefaultCredentials -or !$UseBasicParsing -or
        !$PassThru -or $TimeoutSec -ne 35 -or $MaximumRedirection -ne 0 -or $OutFile -ne $env:TH_FILE) { exit 42 }
    [pscustomobject]@{StatusCode=[int]$env:TH_STATUS; RawContentStream=[IO.MemoryStream]::new([byte[]](1,2,3))}
}
"""
        for raw in published()[2:]:
            native = re.search(r'-Command "([^"]+)" 2>nul', raw)[1]
            native = native.replace("[Net.WebRequest]::GetSystemWebProxy().GetProxy($u)", "[uri]'http://proxy.invalid:3128'")
            for status in (200, 204, 407):
                with self.subTest(status=status), tempfile.TemporaryDirectory() as folder:
                    target = Path(folder, "saved")
                    env = {**os.environ, "TH_STATUS": str(status), "TH_FILE": str(target), "TH_URL": TARGET}
                    result = subprocess.run(powershell + ["-Command", fixture + native], timeout=10,
                                            capture_output=True, env=env)
                    self.assertEqual(result.returncode, int(status != 200), result.stderr)
                    if status == 200:
                        self.assertEqual(target.read_bytes(), b"\x01\x02\x03")
                    else:
                        self.assertFalse(target.exists())

    def test_cmd_first_hops_bind_the_url_as_a_string(self):
        # Rig proof, 5 Dec 2026: in a plain `for %U in ("...")` set, `?` and `*` are file wildcards. The page URL's
        # `?code=` matched no file, so the published cmd page download ran nothing and still exited 0.
        for raw in published()[2:]:
            with self.subTest(installer="certutil" in raw):
                for match in re.finditer(r'\bfor (/f "delims=" )?%(\w) in \(("[^"]*")\)', raw):
                    if not match.group(1):
                        self.assertNotRegex(match.group(3), r"[?*]", f"for %{match.group(2)} set holds a wildcard")
                self.assertIn('for /f "delims=" %U in ("https://theodoreand.ai/install', raw)

    @unittest.skipUnless(os.name == "nt", "runs the published command in cmd.exe")
    def test_published_cmd_page_download_runs_with_a_code_in_the_url(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            trace = folder / "trace"
            page = published()[2].replace("{{ACTIVATION_CODE}}", CODE)
            # curl stands in for itself: it records its URL argument and writes the page
            fixture = folder / "curl-stand-in.py"
            fixture.write_text("import os, sys\nfrom pathlib import Path\nargs = sys.argv[1:]\n"
                               "Path(os.environ['TH_TRACE']).write_text(args[args.index('-o') + 2], encoding='utf-8')\n"
                               "Path(args[args.index('-o') + 1]).write_text('page')\n", encoding="ascii")
            page = page.replace("curl.exe", '"%TH_TEST_PY%" "%TH_TEST_SCRIPT%"', 1)
            env = {**os.environ, "LOCALAPPDATA": str(folder), "TH_TRACE": str(trace),
                   "TH_TEST_PY": sys.executable, "TH_TEST_SCRIPT": str(fixture)}
            cmd = subprocess.list2cmdline([env["COMSPEC"], "/d", "/s", "/v:off", "/c"]) + f' "{page}"'
            result = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(trace.read_text(encoding="utf-8"), f"https://theodoreand.ai/install.md?code={CODE}")
            self.assertEqual((folder / "Theodore-install" / "install.md").read_text(), "page")

    @unittest.skipUnless(os.name == "nt", "runs the published command in cmd.exe")
    def test_published_cmd_first_hop_retries_only_route_failures(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            fixture = folder / "first-hop.py"
            fixture.write_text('''import os, sys
from pathlib import Path
mode, *args = sys.argv[1:]
with Path(os.environ['TH_TRACE']).open('a', encoding='utf-8') as log: print(mode, file=log)
if mode == 'native':
    Path(os.environ['TH_FILE']).write_text('native fixture page')
else:
    rc = int(os.environ['TH_TEST_RC'])
    if rc:
        print('error: ' + os.environ['TH_TEST_HTTP'], file=sys.stderr)
        sys.exit(rc)
    Path(args[args.index('-o') + 1]).write_text('direct fixture page')
''', encoding="ascii")
            page = published()[2].replace("{{ACTIVATION_CODE}}", CODE)
            runner = '"%TH_TEST_PY%" "%TH_TEST_SCRIPT%" '
            page = page.replace("curl.exe", runner + "curl")
            page = re.sub(r'"%SystemRoot%\\System32\\WindowsPowerShell\\v1\.0\\powershell\.exe" -NoProfile -NonInteractive -Command "[^"]+"',
                          runner + "native", page)
            trace = folder / "trace"
            profile = folder / "Théo With Spaces"
            target = profile / "Theodore-install" / "install.md"
            env = {**os.environ, "LOCALAPPDATA": str(profile), "TH_TRACE": str(trace),
                   "TH_TEST_PY": sys.executable, "TH_TEST_SCRIPT": str(fixture)}
            cmd = subprocess.list2cmdline([env["COMSPEC"], "/d", "/s", "/v:off", "/c"]) + f' "{page}"'
            for code, http_status, expected in ((0, "", "direct"), (7, "", "native"), (22, "407", "native"),
                                                (22, "403", ""), (60, "", "")):
                with self.subTest(curl_exit=code, http=http_status):
                    trace.unlink(missing_ok=True)
                    result = subprocess.run(cmd, env={**env, "TH_TEST_RC": str(code), "TH_TEST_HTTP": http_status},
                                            capture_output=True, text=True, timeout=30)
                    self.assertEqual(result.returncode == 0, bool(expected), result.stdout + result.stderr)
                    self.assertEqual(trace.read_text(encoding="utf-8").splitlines(),
                                     ["curl", "native"] if expected == "native" else ["curl"])
                    if expected:
                        self.assertEqual(target.read_text(), expected + " fixture page")
                    else:
                        self.assertFalse(target.exists())

    @unittest.skipUnless(os.name == "nt", "runs the actual Windows batch labels")
    def test_review_batch_env_challenge_and_unconfigured_direct_path(self):
        for source in (ROOT / "install" / "install.cmd", support.LAUNCHER_DIR / "theodore.cmd"):
            for mode in ("direct", "negotiate", "ntlm", "configured", "machine"):
                with self.subTest(source=source.name, mode=mode), tempfile.TemporaryDirectory() as temp:
                    self.run_batch(source, mode, Path(temp))

    @unittest.skipUnless(os.name == "nt", "runs the actual Windows batch labels")
    def test_wpad_only_runs_release_curl_first_and_resolves_only_route_failures(self):
        for source in (ROOT / "install" / "install.cmd", support.LAUNCHER_DIR / "theodore.cmd"):
            for rc, http_status in ((0, 200), (5, 0), (6, 0), (7, 0), (28, 0), (56, 0),
                                    (56, 407), (0, 407), (0, 403), (35, 0), (60, 0)):
                with self.subTest(source=source, exit=rc, http=http_status), tempfile.TemporaryDirectory() as temp:
                    self.run_batch(source, "wpad", Path(temp), rc, http_status)

    def run_batch(self, source, mode, folder, direct_rc=0, direct_http=200):
        fixture = folder / "curl-fixture.py"
        fixture.write_text('''import os, sys
from pathlib import Path
args = sys.argv[1:]
mode = os.environ['REVIEW_MODE']
work = Path(os.environ['WORK'])
if args[0] == 'reg':
    if mode == 'configured' and len(args) == 3:
        print('    ProxyEnable    REG_DWORD    0x1')
        print('    ProxyServer    REG_SZ    127.0.0.1:3128')
    if mode in ('wpad', 'machine') and len(args) > 3:
        print('    DefaultConnectionSettings    REG_BINARY    460000000200000009000000')
elif args[0] == 'netsh':
    print('set proxy 127.0.0.1:3128' if mode == 'machine' else 'reset proxy')
elif '-V' in args:
    print('Features: SSPI')
elif '--help' in args:
    print('--proxy-negotiate --proxy-ntlm')
else:
    with (work / 'calls').open('a', encoding='utf-8') as log: print(' '.join(args), file=log)
    headers = Path(args[args.index('-D') + 1])
    if mode == 'wpad' and '--proxy' not in args:
        http = int(os.environ['REVIEW_HTTP'])
        rc = int(os.environ['REVIEW_RC'])
        headers.write_text(f'HTTP/1.1 {http} Fixture Status\\n' if http else '')
        print(f'{0 if rc == 56 else http:03d} 0.000000')
        sys.exit(rc)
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
                        lambda _: ('echo resolver>>"%WORK%\\calls"\n'
                                   'if "%REVIEW_MODE%"=="wpad" (call :proxy_route_line "' + PROXY +
                                   '") else (call :proxy_route_line "FAILED")'), labels)
        labels += '\n:host_addresses\nset "CH_ADDRS=192.0.2.1"\nexit /b 0\n'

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
        url = WINDOWS_TARGET if mode in ("negotiate", "ntlm", "wpad") else "http://127.0.0.1/artifact"
        env.update(WORK=str(folder), REVIEW_PY=sys.executable, REVIEW_CURL=str(fixture), REVIEW_MODE=mode,
                   REVIEW_URL=url, REVIEW_RC=str(direct_rc), REVIEW_HTTP=str(direct_http))
        if mode in ("negotiate", "ntlm"):
            env["HTTPS_PROXY"] = PROXY
        result = subprocess.run([env["COMSPEC"], "/d", "/c", str(batch)], env=env, timeout=30,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = (folder / "calls").read_text(encoding="utf-8").splitlines()
        if mode in ("configured", "machine"):
            self.assertIn("FAILED 000 5", result.stdout)
            self.assertEqual(calls, ["resolver"])
        elif mode == "wpad":
            host = urllib.parse.urlsplit(url).hostname
            self.assertTrue(calls[0].startswith(f"-q --retry 0 --connect-timeout 4 --resolve {host}:443:192.0.2.1 -D "),
                            calls)
            self.assertTrue(calls[0].endswith(url), calls)
            if direct_rc in (5, 6, 7, 28, 56) or direct_http == 407:
                self.assertEqual(calls[-2], "resolver", calls)
                self.assertTrue(calls[-1].startswith(f"-q --retry 0 --proxy {PROXY} "), calls)
                self.assertEqual(calls.count("resolver"), 1)
                self.assertIn("200 0", result.stdout)
            else:
                self.assertEqual(len(calls), 1, calls)
                self.assertIn(f"DIRECT {direct_http:03d} {direct_rc}", result.stdout)
        else:
            self.assertNotIn("resolver", calls)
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

    def test_review_late_wsl_popen_is_reaped_and_unregistered(self):
        resolver = proxy._WSLResolver()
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

    def test_unavailable_wsl_resolver_program_still_reports_file_not_found(self):
        resolver = proxy._WSLResolver()
        with mock.patch.object(subprocess, "Popen", side_effect=FileNotFoundError):
            with self.assertRaises(FileNotFoundError):
                resolver.resolve(WINDOWS_TARGET, "", {}, self.deadline)
        self.assertIsNone(resolver.child)

    def test_review_windows_no_policy_stays_direct_without_automatic_discovery(self):
        native = mock.Mock()
        native.user.return_value = (False, "", "", "")
        native.machine.return_value = ("", "")
        resolver = proxy_winhttp.WindowsResolver(native)
        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.object(proxy_winhttp, "resolver", return_value=resolver), \
                mock.patch.object(subprocess, "Popen") as spawn:
            route = proxy._discover(WINDOWS_TARGET, {}, self.deadline, None)
        self.assertEqual(route.choices, (None,))
        self.assertFalse(route.failed)
        native.open.assert_not_called()
        native.automatic.assert_not_called()
        spawn.assert_not_called()

    def test_review_windows_empty_user_store_and_direct_winhttp_need_no_automatic_discovery(self):
        winhttp = mock.Mock()
        winhttp.WinHttpGetIEProxyConfigForCurrentUser.return_value = 0

        def machine_configuration(pointer):
            pointer._obj.access = 1
            return 1

        winhttp.WinHttpGetDefaultProxyConfiguration.side_effect = machine_configuration
        with mock.patch.object(proxy.ctypes, "WinDLL", create=True, side_effect=[winhttp, mock.Mock()]), \
                mock.patch.object(proxy.ctypes, "get_last_error", create=True, return_value=2):
            resolver = proxy_winhttp.WindowsResolver(proxy_winhttp.WinHTTP())
            route = resolver.resolve(WINDOWS_TARGET, None, self.deadline)
        self.assertEqual(route, proxy.Route(static=True))
        winhttp.WinHttpGetProxyForUrl.assert_not_called()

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


class ReadableBootstrapScripts(unittest.TestCase):
    SKILLS = (support.LAUNCHER_DIR, support.PLUGIN / "skills" / "deck-design" / "scripts")
    BATCH = (ROOT / "install" / "install.cmd", *(folder / "theodore.cmd" for folder in SKILLS))

    def test_batch_bootstraps_have_no_encoded_powershell_or_file_launch(self):
        for path in self.BATCH:
            with self.subTest(path=path.relative_to(ROOT)):
                text = path.read_text(encoding="ascii")
                self.assertNotRegex(text, r"(?i)(?<!\S)-File\b|-EncodedCommand|FromBase64String|[A-Za-z0-9+/=]{200,}")

    def test_embedded_helpers_match_their_sources(self):
        folder = ROOT / "install"
        windows = (proxy.HELPERS / "proxy-windows.ps1.txt").read_text(encoding="ascii")
        before, _, after = windows.partition("if (!$env:THEODORE_PROXY_SOURCE_ONLY)")
        environment = "function Get-TheodoreEnvProxy" + after.split("function Get-TheodoreEnvProxy", 1)[1]
        resolver = before + environment
        transfer = environment.split("function Get-TheodoreRoute", 1)[0]
        for path in self.BATCH:
            cmd = path.read_bytes()
            for name, shared in (("proxy-resolve", resolver + "\n"), ("proxy-stage", transfer)):
                with self.subTest(path=path.relative_to(ROOT), helper=name):
                    begin = f"\r\nrem --- begin {name}.ps1 ---\r\n".encode("ascii")
                    end = f"rem --- end {name}.ps1 ---\r\n".encode("ascii")
                    body = cmd.split(begin, 1)[1].split(end, 1)[0]
                    source = (folder / f"{name}.ps1.txt").read_text(encoding="ascii")
                    self.assertEqual(body, (shared + source).replace("\n", "\r\n").encode("ascii"))

    def test_wsl_handoff_matches_0_5_24(self):
        # SHA-256 of the WSL transfer branch in be3c454, including its encoded helper and stdin hand-off.
        expected = "860916de7609f3c45086abb5f41e083f023b89a907d669bd3ea99dd2958bebf9"
        for path in (ROOT / "install" / "install.sh", *(folder / "theodore" for folder in self.SKILLS)):
            with self.subTest(path=path.relative_to(ROOT)):
                shell = path.read_bytes()
                branch = shell.split(b'  if [ "$pt_route" = WSL ]; then\n', 1)[1].split(b"\n  else\n", 1)[0]
                self.assertEqual(hashlib.sha256(branch).hexdigest(), expected)


class BatchProxyPolicy(unittest.TestCase):
    """Rig proof, 5 Dec 2026: the batch policy check's `for /f ('""reg.exe" ... 2^>nul"')` kept its caret (it is inside
    the outer quotes when cmd parses the `for`), so reg.exe received `2>nul` as an argument, answered "Invalid syntax"
    and every user WinINET setting (manual proxy, PAC, auto-detect) read as no policy: install.cmd and the launchers
    went direct behind a proxy-only network."""

    SOURCES = (ROOT / "install" / "proxy-bootstrap.cmd", ROOT / "install" / "install.cmd",
               support.LAUNCHER_DIR / "theodore.cmd", support.PLUGIN / "skills" / "deck-design" / "scripts" / "theodore.cmd")

    def test_outer_quoted_for_commands_keep_their_redirections_live(self):
        for source in self.SOURCES:
            for number, line in enumerate(source.read_text(encoding="utf-8").splitlines(), 1):
                for command in re.findall(r"in \('(\"\".*?)'\) do", line):
                    with self.subTest(source=source.name, line=number):
                        self.assertNotIn("^>", command, "a caret inside the outer quotes reaches the command as text")

    @unittest.skipUnless(os.name == "nt", "runs the batch policy check against the real reg.exe")
    def test_batch_policy_check_reads_user_proxy_settings(self):
        import winreg
        for source in self.SOURCES[1:3]:
            text = source.read_text(encoding="utf-8").replace("\r\n", "\n")
            start = text.index("\n:proxy_policy\n") + 1
            end = text.index("\n:", text.index("\n:proxy_flags\n") + 2) + 1
            labels = text[start:end]
            key = rf"Software\TheodoreProxyPolicyTest-{os.getpid()}"
            labels = labels.replace(r"HKCU\Software\Microsoft\Windows\CurrentVersion\Internet Settings", "HKCU\\" + key)
            labels = re.sub(r'(?m)^"%SYS32%\\netsh\.exe" winhttp dump.*$', "rem machine WinHTTP not read here", labels)
            script = ('@echo off\nset "SYS32=%SystemRoot%\\System32"\ncall :proxy_policy\n'
                      'echo POLICY=[%PX_POLICY%]\nexit /b 0\n' + labels)
            settings = {
                "none": [],
                "manual": [("ProxyEnable", winreg.REG_DWORD, 1), ("ProxyServer", winreg.REG_SZ, "127.0.0.1:3128")],
                "pac": [("AutoConfigURL", winreg.REG_SZ, "http://127.0.0.1:8765/p.pac")],
                "detect": [(r"Connections\DefaultConnectionSettings", winreg.REG_BINARY,
                            bytes([0x46, 0, 0, 0, 2, 0, 0, 0, 0x09, 0, 0, 0]) + bytes(32))],
            }
            for name, values in settings.items():
                with self.subTest(source=source.name, settings=name), tempfile.TemporaryDirectory() as temp:
                    try:
                        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as root:
                            winreg.SetValueEx(root, "ProxyEnable", 0, winreg.REG_DWORD, 0)
                            for value_name, kind, value in values:
                                folder, _, leaf = value_name.rpartition("\\")
                                with winreg.CreateKey(root, folder) if folder else winreg.OpenKey(root, "", 0, winreg.KEY_WRITE) as target:
                                    winreg.SetValueEx(target, leaf, 0, kind, value)
                        batch = Path(temp, "policy.cmd")
                        batch.write_bytes(script.replace("\n", "\r\n").encode("ascii"))
                        result = subprocess.run([os.environ["COMSPEC"], "/d", "/c", str(batch)], capture_output=True,
                                                text=True, timeout=30)
                        self.assertNotIn("Invalid syntax", result.stdout + result.stderr)
                        expected = {"none": "", "detect": "WPAD"}.get(name, "1")
                        self.assertIn(f"POLICY=[{expected}]", result.stdout, result.stderr)
                    finally:
                        subprocess.run(["reg", "delete", "HKCU\\" + key, "/f"], capture_output=True)

    @unittest.skipUnless(os.name == "nt", "runs the batch resolver line through cmd and Windows PowerShell")
    def test_batch_resolver_line_parses_and_answers(self):
        # Rig proof, 5 Dec 2026: the line that starts the PowerShell resolver was outer-quoted, which left the
        # script's parentheses bare when cmd parsed the `for`: "'-NoLogo was unexpected at this time." ended
        # install.cmd (exit 255) whenever a policy was found. The review fixture had replaced this line.
        import winreg
        for source in self.SOURCES[1:3]:
            text = source.read_text(encoding="utf-8").replace("\r\n", "\n")
            start = text.index("\n:proxy_route\n") + 1
            labels = text[start:text.index("\n:proxy_carry\n") + 1]
            scripts = text[text.index("\nrem --- attached PowerShell:"):]
            key = rf"Software\TheodoreProxyResolverTest-{os.getpid()}"
            labels = labels.replace(r"HKCU\Software\Microsoft\Windows\CurrentVersion\Internet Settings", "HKCU\\" + key)
            script = ('@echo off\nsetlocal DisableDelayedExpansion\nset "SYS32=%SystemRoot%\\System32"\n'
                      'set "SELF=%~f0"\n'
                      'call :proxy_route "https://theodore.invalid/file"\n'
                      'echo STATUS=[%PX_STATUS%] ROUTE=[%PX_ROUTE%]\nexit /b 0\n' + labels + scripts)
            with self.subTest(source=source.name), tempfile.TemporaryDirectory() as temp:
                try:
                    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as root:
                        winreg.SetValueEx(root, "ProxyEnable", 0, winreg.REG_DWORD, 1)    # a policy: the resolver runs
                    work = Path(temp, "Theodore-install [اختبار]")
                    work.mkdir()
                    batch = work / "resolver.cmd"
                    batch.write_bytes(script.replace("\n", "\r\n").encode("ascii"))
                    env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
                    # The resolver reads this computer's own WinHTTP settings, not the scratch key, and a Windows
                    # account detects proxies automatically by default, so every run asked the network for WPAD (DHCP
                    # and DNS discovery): a CI machine's network decided the answer (release CI, 5 Dec 2026: FAILED
                    # once, not seen on the Windows test machine, where WPAD answered "none" in 25-90 ms). NO_PROXY
                    # names the address, which the resolver answers DIRECT before any discovery; the batch line,
                    # PowerShell, the compiled helper, the watchdog and the answer's parsing all still run.
                    env.update(NO_PROXY="theodore.invalid", WORK=str(work / "missing"),
                               LOCALAPPDATA=str(work.parent), PSExecutionPolicyPreference="AllSigned", PX_CODE="exit 96")
                    result = subprocess.run(support.cmd_command(str(batch)), capture_output=True,
                                            text=True, timeout=60, env=env)
                    said = result.stdout + result.stderr
                    self.assertNotIn("unexpected at this time", said)
                    self.assertEqual(result.returncode, 0, said)
                    self.assertIn("STATUS=[DIRECT] ROUTE=[]", result.stdout, said)
                    self.assertEqual(list(work.glob("*.ps1")), [])
                finally:
                    subprocess.run(["reg", "delete", "HKCU\\" + key, "/f"], capture_output=True)

    @unittest.skipUnless(os.name == "nt", "runs the batch transfer watchdog with Windows PowerShell")
    def test_batch_transfer_returns_child_status_or_watchdog_timeout(self):
        text = self.SOURCES[1].read_text(encoding="ascii")
        start = text.index("\n:proxy_script_runner\n")
        runner = text[start:text.index("\n:proxy_policy\n", start)]
        start = text.index("\n:proxy_powershell\n")
        transfer = text[start:text.index("\n:proxy_message\n", start)]
        harness = (
            '@echo off\nsetlocal EnableExtensions DisableDelayedExpansion\n'
            'set "SELF=%~f0"\nset "WORK=%~dp0."\nset "CURL_ERR=%WORK%\\curl.err"\n'
            'set "PWSH=%SystemRoot%\\System32\\WindowsPowerShell\\v1.0\\powershell.exe"\n'
            'call :proxy_powershell\necho HTTP=[%HTTP%] CRC=[%CRC%]\nexit /b 0\n'
        )
        for command, limit, expected in (("[Console]::WriteLine('407'); exit 56", 8, "HTTP=[407] CRC=[56]"),
                                         ("Start-Sleep -Seconds 20; exit 0", 2, "HTTP=[000] CRC=[28]")):
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as temp:
                work = Path(temp, "Theodore-install اختبار")
                work.mkdir()
                batch = work / "transfer.cmd"
                script = (harness + runner + transfer + "\nrem --- begin proxy-stage.ps1 ---\n"
                          + command + "\nrem --- end proxy-stage.ps1 ---\n")
                batch.write_text(script, encoding="ascii", newline="\r\n")
                env = {**os.environ, "PX_LIMIT": str(limit), "PSExecutionPolicyPreference": "AllSigned"}
                result = subprocess.run(support.cmd_command(str(batch)), capture_output=True, text=True,
                                        timeout=15, env=env)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertEqual(expected, result.stdout.strip(), (work / "curl.err").read_text())
                self.assertEqual(list(work.glob("*.ps1")), [])
