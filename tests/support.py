"""Shared test helpers: scratch homes, a tiny fake runtime and engine, and runners for the launcher and client.

Nothing here touches the real home: HOME, THEODORE_HOME, CLAUDE_CONFIG_DIR and CODEX_HOME all point into a
temporary directory, the credential store is the 0600 file (never the login keychain), and no browser opens.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import zipfile
from functools import cached_property, lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLIENT_DIR = ROOT / "client"
PLUGIN = ROOT / "plugins" / "theodore"
LAUNCHER_DIR = PLUGIN / "skills" / "pptx" / "scripts"
IS_WINDOWS = os.name == "nt"
# The wall-clock bounds of timed tests are set on developers' machines and the release Mac. GitHub's hosted runners,
# where the gate runs (.github/workflows/gate-jobs.yml sets THEODORE_CI_HOSTED=1), are 2 to 4 vCPU virtual machines
# and measured slower (7 Dec 2026: a 313 ms bound met at 360-383 ms on ubuntu-24.04, 300 ms at 401 ms on macos-x64);
# there every bound given through wall_bound is 1.5 times as long. Locally and on the release Mac the factor is 1.
CI_TIME_FACTOR = 1.5 if os.environ.get("THEODORE_CI_HOSTED") == "1" else 1.0


def wall_bound(seconds: float) -> float:
    """A timed test's wall-clock bound, on the machine the suite runs on (CI_TIME_FACTOR)."""
    return seconds * CI_TIME_FACTOR

sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "runtime" / "build"))
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(CLIENT_DIR))

from fake_api import FakeApi  # noqa: E402

# The tests never inherit the identity of the host that launched them (WHOLETEXT2, 2026-11-15): run from a Claude Code
# or Codex session, CLAUDECODE and the like would change what the client prints. Every variable the client reads to
# name its host goes, here, for the in-process tests and every command they start; a test of a host sets it itself.
HOST_MARKERS = ("CLAUDECODE", "CLAUDE_PID", "THEODORE_HOST")
HOST_MARKER_PREFIXES = ("CLAUDE_CODE_", "CLAUDE_PLUGIN_", "CODEX_")
for _name in [n for n in os.environ if n in HOST_MARKERS or n.startswith(HOST_MARKER_PREFIXES)]:
    del os.environ[_name]
# Nor its Theodore home: outside a test's own box the client finds an empty home, no account and no service address,
# so nothing a test leaves running (a background report, a late thread) can reach the real service (26 Nov: a report
# outlived its test and reached production as TR-BBR7DB). A test that needs a home sets THEODORE_HOME itself.
# Made once per process, however this module is imported (home_guard.SUITE).
import home_guard  # noqa: E402
if not os.environ.get(home_guard.REAL_HOME_ENV):     # the user's own home, before anything below moves HOME
    os.environ[home_guard.REAL_HOME_ENV] = os.environ.get("USERPROFILE" if IS_WINDOWS else "HOME") or str(Path.home())
if "no_home" not in home_guard.SUITE:
    home_guard.SUITE["no_home"] = tempfile.mkdtemp(prefix="theodore-tests-no-home-")
    # Nor the user's own home (tests/home_guard.py): a test after which Theodore's entries there changed fails. Made
    # before HOME moves below: it watches the home this process was started with.
    home_guard.SUITE["guard"] = home_guard.Guard()
    home_guard.SUITE["guard"].install()
os.environ["THEODORE_HOME"] = home_guard.SUITE["no_home"]
HOME_GUARD = home_guard.SUITE["guard"]
# And every test, and every process a test starts from this environment, finds a home of its own: HOME (USERPROFILE on
# Windows), CLAUDE_CONFIG_DIR and CODEX_HOME point into one temporary folder (a test of a host sets its own). Cargo and
# rustup stay where they are installed (test_front builds the front with them).
for _tool, _folder in (("CARGO_HOME", ".cargo"), ("RUSTUP_HOME", ".rustup")):
    if not os.environ.get(_tool) and (Path.home() / _folder).is_dir():
        os.environ[_tool] = str(Path.home() / _folder)
USER_HOME = home_guard.SUITE.setdefault("user_home", Path(tempfile.mkdtemp(prefix="theodore-tests-user-home-")).resolve())
os.environ.update({"HOME": str(USER_HOME), "CLAUDE_CONFIG_DIR": str(USER_HOME / ".claude"),
                   "CODEX_HOME": str(USER_HOME / ".codex")})
if IS_WINDOWS:
    os.environ["USERPROFILE"] = str(USER_HOME)
import build_client  # noqa: E402

FAKE_PPTX = r'''"""A stand-in engine entry for the client's tests. It only echoes what it was asked."""
import json, os, sys
from pathlib import Path
HERE = Path(__file__).resolve()
ROOT = HERE.parents[3]
VERSION = (ROOT / "VERSION").read_text().strip()
args = sys.argv[1:]
if os.environ.get("THEODORE_TEST_ENGINE_STARTS"):      # every start of this engine, one line each (a test counts them)
    with open(os.environ["THEODORE_TEST_ENGINE_STARTS"], "a", encoding="utf-8") as starts:
        starts.write(json.dumps(args) + "\n")
LEDGER = os.environ.get("THEODORE_USAGE_LEDGER")
if LEDGER and args and args[0] in ("start", "apply", "finish", "render"):      # one usage line per command, as the engine
    import time, uuid
    with open(LEDGER, "a", encoding="utf-8") as ledger:
        ledger.write(json.dumps({"type": "command", "event_id": str(uuid.uuid4()), "ts": int(time.time() * 1000), "verb": args[0],
                                 "deck_id": None, "workspace": "task", "kind": "blank", "outcome": "ok", "code": None,
                                 "duration_ms": 5}) + "\n")
if (ROOT / "REFUSE").exists():          # stands in for the real engine's licence check: one JSON object, exit code 1
    print(json.dumps({"ok": False, "error": "refused for the test", "code": (ROOT / "REFUSE").read_text().strip()}))
    sys.exit(int((ROOT / "REFUSE_EXIT").read_text()) if (ROOT / "REFUSE_EXIT").exists() else 1)   # 77 from engine rc.34
if "--help" in args or not args:
    if (ROOT / "BROKEN").exists():
        print("engine is broken", file=sys.stderr); sys.exit(3)
    print("usage: pptx <verb>"); sys.exit(0)
verb = args[0]
if verb == "version":
    print(VERSION)
elif verb == "start":
    ws = Path(args[-1]); (ws / ".pptx-state").mkdir(parents=True, exist_ok=True)
    (ws / ".pptx-state" / "engine-used.txt").write_text(VERSION)
    print(f"WORKSPACE: {ws}")
    print(json.dumps({"ok": True, "engine": VERSION, "args": args[1:]}))
elif verb == "apply":
    ws = Path(args[-1]); (ws / ".pptx-state" / "engine-used.txt").write_text(VERSION)
    print(json.dumps({"ok": True, "engine": VERSION, "packs": sorted(p.name for p in (ROOT / "skills" / "pptx-asset-packs").iterdir() if p.is_dir())}))
elif verb == "list":     # what a chat's run sees (mcp --for claude-desktop): folder, private home, Node's options, stdin
    print(json.dumps({"cwd": os.getcwd(), "home": os.environ.get("THEODORE_HOME"), "node_options": os.environ.get("NODE_OPTIONS"),
                      "tmp": os.environ.get("TMPDIR"), "stdin": sys.stdin.read() if not sys.stdin.isatty() else None,
                      "script_root": os.environ.get("THEODORE_NODE_SCRIPT_ROOT"), "args": args[1:], "host": os.environ.get("THEODORE_HOST"),
                      "licence_copy": (Path(os.environ.get("THEODORE_HOME", "/nonexistent")) / "state" / "entitlement.json").is_file()}))
elif verb == "show-file":       # as `slide show` prints a block: a file's bytes, whatever its characters
    sys.stdout.buffer.write(Path(args[1]).read_bytes()); sys.stdout.buffer.flush()
elif verb == "exit":
    sys.exit(int(args[1]))
elif verb == "env":
    print(json.dumps({"path0": os.environ["PATH"].split(os.pathsep)[0], "home": os.environ.get("THEODORE_HOME"),
                      "usage_ledger": os.environ.get("THEODORE_USAGE_LEDGER"),
                      "soffice": os.environ.get("SOFFICE_BIN"), "node_modules": (ROOT / "node_modules").is_dir(),
                      "venv": sys.prefix != sys.base_prefix, "exe": sys.executable, "engine": str(ROOT),
                      "runtime_python": os.environ.get("THEODORE_TEST_STARTED_BY") == "runtime-python", "ppid": os.getppid()}))
else:
    print(json.dumps({"verb": verb, "args": args[1:], "engine": VERSION}))
'''


def tar_bytes(files: dict[str, bytes | tuple[bytes, int]], mode: str = "w:gz", links: dict[str, str] | None = None) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode=mode) as tar:
        for name, content in sorted(files.items()):
            data, perm = content if isinstance(content, tuple) else (content, 0o644)
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), perm
            tar.addfile(info, io.BytesIO(data))
        for name, target in sorted((links or {}).items()):
            info = tarfile.TarInfo(name)
            info.type, info.linkname = tarfile.SYMTYPE, target
            tar.addfile(info)
    return raw.getvalue()


def zip_bytes(files: dict[str, bytes], prefix: str = "") -> bytes:
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as bundle:
        for name, data in sorted(files.items()):
            bundle.writestr(prefix + name, data)
    return raw.getvalue()


@lru_cache(maxsize=32)
def engine_zip(version: str, skill_text: str | None = None, broken: bool = False, prefix: str = "", refuse: str | None = None) -> bytes:
    files = {
        "VERSION": version.encode(),
        "package.json": json.dumps({"name": "fake-engine", "dependencies": {ENGINE_DEPENDENCY: "*"}}).encode(),
        "requirements.txt": b"# none\n",
        "skills/pptx/SKILL.md": (skill_text if skill_text is not None else f"---\nname: pptx\n---\n\n# PPTX Skill\n\nFake manual for engine {version}.\n").encode("utf-8"),
        "skills/pptx/pptxgenjs.md": b"# build API (fake)\n",
        "skills/pptx/scripts/pptx.py": FAKE_PPTX.encode("utf-8"),
    }
    if broken:
        files["BROKEN"] = b"1"
    if refuse:
        files["REFUSE"] = refuse.encode()
    return zip_bytes(files, prefix)


@lru_cache(maxsize=32)
def pack_zip(pack_id: str, version: str, prefix: str = "") -> bytes:
    return zip_bytes({"pack.json": json.dumps({"schema": "pptx-asset-pack-v1", "id": pack_id, "version": version}).encode(),
                      "catalog.json": b"{}", "data/one.txt": b"1"}, prefix)


# THEODORE_TEST_BUNDLE=<output folder of runtime/build/build_bundle.py> makes the tests install the real runtime
# bundle instead of the tiny stand-in. CI sets it on Windows, where a shell-script "python" cannot stand in.
REAL_BUNDLE = os.environ.get("THEODORE_TEST_BUNDLE")
RUNTIME_ID = "rt-test-1"
ENGINE_DEPENDENCY = "fakedep"
if REAL_BUNDLE:
    _manifest = json.loads(next(Path(REAL_BUNDLE).glob("*.manifest.json")).read_text(encoding="utf-8"))
    RUNTIME_ID = _manifest["runtime_id"]
    ENGINE_DEPENDENCY = "sharp"     # in every runtime; 2.0 has no npm pptxgenjs


def fake_runtime_parts() -> dict[str, tuple[str, bytes | Path]]:
    """A runtime small enough for tests: `python` is a wrapper around the interpreter running the tests."""
    if REAL_BUNDLE:
        return {p["part"]: (p["file"], Path(REAL_BUNDLE) / p["file"]) for p in _manifest["parts"] if p["part"] != "client"}
    if IS_WINDOWS:
        raise unittest.SkipTest("on Windows the tests need the real runtime bundle: set THEODORE_TEST_BUNDLE")
    return dict(_fake_runtime_parts(shutil.which("node")))


@lru_cache(maxsize=4)
def _fake_runtime_parts(node: str | None) -> dict[str, tuple[str, bytes]]:
    # The runtime's python names itself to what it runs (THEODORE_TEST_STARTED_BY), so a test can tell it from the
    # engine's venv, whose interpreter is the test's own Python directly.
    # macOS loses a priority set on a process while it execs (13 Dec 2026: 321 of 2,500 starts through a shell like this
    # one, none of 2,500 started directly, as the client starts the real interpreter). So where a first start's test
    # waits for its low priority (FIRST_START_WAIT_NICE), this shell has it before its exec; 150 s at most, and not at
    # all where there is no ps. There the shell is bash itself: macOS's /bin/sh execs bash at its own start, and a
    # priority set in that moment was lost for good and waited for in vain (69 of 1,500 starts under load, /bin/bash
    # none of 1,500).
    shell = "/bin/bash" if sys.platform == "darwin" else "/bin/sh"
    wrapper = f'''#!{shell}
case "${{FIRST_START_WAIT_NICE:-}} $* " in
  [1-9]*" serve "*) n=0
    while [ $n -lt 1500 ] && ni=$(ps -o ni= -p $$ 2>/dev/null) && [ "$ni" -lt "$FIRST_START_WAIT_NICE" ]; do n=$((n+1)); sleep 0.1; done ;;
esac
THEODORE_TEST_STARTED_BY=runtime-python exec "{sys.executable}" "$@"
'''.encode()
    node_script = (f'#!/bin/sh\nexec "{node}" "$@"\n' if node else '#!/bin/sh\necho v24.0.0-fake\n').encode()
    return {
        "python": ("python.tar.gz", tar_bytes({"python/bin/python3": (wrapper, 0o755)})),
        "wheels": ("wheels.tar.xz", tar_bytes({"python/lib/python3.12/site-packages/fakewheel/__init__.py": b"VERSION = '1'\n"}, "w:xz")),
        "node": ("node.tar.xz", tar_bytes({"node/bin/node": (node_script, 0o755), "licenses/node/LICENSE": b"MIT\n"}, "w:xz")),
        "node_modules": ("node_modules.tar.xz", tar_bytes({"node_modules/fakedep/package.json": b'{"name":"fakedep","version":"1.0.0"}',
                                                            "node_modules/fakedep/index.js": b"module.exports = 1;\n"}, "w:xz")),
    }


def make_certificate(folder: Path) -> tuple[str, str]:
    """A throwaway self-signed certificate for 127.0.0.1 that no certificate store trusts."""
    openssl = shutil.which("openssl")
    if not openssl:
        raise unittest.SkipTest("openssl is not installed")
    cert, key = folder / "test-cert.pem", folder / "test-key.pem"
    done = subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key), "-out", str(cert), "-days", "2",
                           "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1,DNS:localhost"], capture_output=True, text=True)
    if done.returncode != 0:
        raise unittest.SkipTest(f"openssl could not make a certificate: {done.stderr.strip()[-200:]}")
    return str(cert), str(key)


class AddressBench:
    """A host with one working address and three kinds of dead one, all on this computer: `live` serves HTTPS for
    `host` (a certificate no store trusts but `cert`); `refused` has nothing listening; `no_accept` is a listening
    socket whose queue is full, so a connection to it times out; `silent` accepts and never speaks TLS; `slow` is the
    live host on a slow link (its handshake starts SLOW_HANDSHAKE seconds late). Each is a port on 127.0.0.1. `accepted["silent"]` counts the connections the silent one took."""

    def __init__(self, folder: Path, host: str):
        import socket
        import ssl
        import threading
        import http.server
        openssl = shutil.which("openssl")
        if not openssl:
            raise unittest.SkipTest("openssl is not installed")
        self.cert, key = str(folder / "host-cert.pem"), str(folder / "host-key.pem")
        done = subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", self.cert, "-days", "2",
                               "-subj", f"/CN={host}", "-addext", f"subjectAltName=DNS:{host}"], capture_output=True, text=True)
        if done.returncode != 0:
            raise unittest.SkipTest(f"openssl could not make a certificate: {done.stderr.strip()[-200:]}")
        self.host, self.accepted, self._closing = host, {"silent": 0}, []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(self.cert, key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self._server, self.live = server, server.server_address[1]

        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        self.refused = probe.getsockname()[1]
        probe.close()

        full = socket.socket()
        full.bind(("127.0.0.1", 0))
        full.listen(1)
        self.no_accept = full.getsockname()[1]
        self._closing.append(full)
        for _ in range(64):         # fill its queue: the next connection is neither accepted nor refused
            filler = socket.socket()
            filler.settimeout(0.3)
            try:
                filler.connect(("127.0.0.1", self.no_accept))
            except OSError:
                filler.close()
                break
            self._closing.append(filler)
        else:
            raise unittest.SkipTest("this system accepts every connection to a full listening queue")

        silent = socket.socket()
        silent.bind(("127.0.0.1", 0))
        silent.listen(16)
        self.silent = silent.getsockname()[1]
        self._closing.append(silent)

        def hold():
            while True:
                try:
                    conn, _ = silent.accept()
                except OSError:
                    return
                self.accepted["silent"] += 1
                self._closing.append(conn)
        threading.Thread(target=hold, daemon=True).start()

        slow = socket.socket()
        slow.bind(("127.0.0.1", 0))
        slow.listen(16)
        self.slow = slow.getsockname()[1]
        self._closing.append(slow)

        def late(conn):         # a slow link: the handshake starts SLOW_HANDSHAKE seconds after the connection
            import time
            try:
                time.sleep(self.SLOW_HANDSHAKE)
                tls = context.wrap_socket(conn, server_side=True)
                tls.recv(65536)
                tls.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
                tls.close()
            except OSError:
                conn.close()

        def answer_late():
            while True:
                try:
                    conn, _ = slow.accept()
                except OSError:
                    return
                threading.Thread(target=late, args=(conn,), daemon=True).start()
        threading.Thread(target=answer_late, daemon=True).start()

    SLOW_HANDSHAKE = 4.5         # past both the client's 3 s and the installers' 4 s

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        for sock in self._closing:
            try:
                sock.close()
            except OSError:
                pass


SITE = "https://site.example.test"       # the stamped site base of the test build: texts must name it, never production


@lru_cache(maxsize=1)
def client_archive() -> tuple[str, bytes]:
    """The checkout's deterministic client tar, shared as immutable bytes within a test process."""
    with tempfile.TemporaryDirectory(prefix="test-client-archive-") as tmp:
        archive = build_client.build(Path(tmp))
        return archive.stem.removeprefix("client-"), archive.read_bytes()


def _extract_runtime_fixture(root: Path) -> None:
    from theodore_client.install import extract_tar

    for _, archive in fake_runtime_parts().values():
        extract_tar(archive, root)
    for path in root.rglob("*"):
        if not path.is_symlink() and path.is_file():
            path.chmod(path.stat().st_mode & ~0o222)


@lru_cache(maxsize=1)
def _local_runtime_fixture() -> tempfile.TemporaryDirectory:
    scratch = tempfile.TemporaryDirectory(prefix="test-installed-runtime-")
    _extract_runtime_fixture(Path(scratch.name))
    return scratch


@lru_cache(maxsize=1)
def _unpacked_runtime() -> Path:
    """Keep one read-only runtime per suite, with a process-local fallback for direct unittest runs."""
    shared = os.environ.get("THEODORE_TEST_FIXTURES")
    if not shared:
        return Path(_local_runtime_fixture().name)
    import fcntl

    folder = Path(shared)
    folder.mkdir(parents=True, exist_ok=True)
    root = folder / "runtime"
    with (folder / "runtime.lock").open("ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not root.exists():
            with tempfile.TemporaryDirectory(dir=folder) as tmp:
                staged = Path(tmp) / "runtime"
                _extract_runtime_fixture(staged)
                staged.rename(root)
    return root


class Sandbox:
    """One scratch directory holding a clean user home, a Theodore home and a copy of the plugin wired to a fake API."""

    def __init__(self, api: FakeApi | None = None, home_name: str = "theodore home"):
        self.tmp = Path(tempfile.mkdtemp(prefix="theodore-test-")).resolve()
        self.api = api
        self.user_home = self.tmp / "user"
        self.home = self.tmp / home_name          # a space in the path on purpose
        self.user_home.mkdir()
        self.env = {
            "HOME": str(self.user_home), "USERPROFILE": str(self.user_home), "THEODORE_HOME": str(self.home),
            "CLAUDE_CONFIG_DIR": str(self.user_home / ".claude"), "CODEX_HOME": str(self.user_home / ".codex"),
            "XDG_CACHE_HOME": str(self.user_home / ".cache"), "TMPDIR": str(self.tmp / "tmp"),
            "THEODORE_CREDENTIAL_STORE": "file", "THEODORE_NO_BROWSER": "1", "THEODORE_BOOTSTRAP_WAIT": "60",
            "THEODORE_TEST_POLL_INTERVAL": "0.2",
            # Shell commands run in their own process here, as they do when no service can start; the relay still
            # reaches a real service (test_mcp, test_chatbuild), and test_service covers the shell route through it.
            # A service this home started ends within a second of the sandbox's removal (its home is gone).
            "THEODORE_SERVICE": "0", "THEODORE_SERVICE_LINGER_S": "5",
            "PATH": os.pathsep.join(["/usr/bin", "/bin", "/usr/sbin", "/sbin"]) if not IS_WINDOWS else os.environ["PATH"],
            "LANG": "en_US.UTF-8",
        }
        ps_dir = os.environ.get("THEODORE_TEST_PS_DIR")
        if ps_dir and not IS_WINDOWS:
            self.env["PATH"] = os.pathsep.join((ps_dir, self.env["PATH"]))
        if IS_WINDOWS:
            # The processor variables are how a batch file learns the architecture; every real session has them.
            for key in ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "TEMP", "TMP", "LOCALAPPDATA", "APPDATA",
                        "COMPUTERNAME", "PROCESSOR_ARCHITECTURE", "PROCESSOR_ARCHITEW6432", "NUMBER_OF_PROCESSORS"):
                if key in os.environ:
                    self.env[key] = os.environ[key]
            self.env["APPDATA"] = str(self.user_home / "AppData" / "Roaming")     # Claude Desktop's folder: never the real one
        (self.tmp / "tmp").mkdir()
        self._initial_launcher_config = self.launcher_config() if api else None

    @cached_property
    def tree(self) -> Path:
        """A private marketplace tree, needed only by tests that use the plugin or launcher."""
        tree = self.tmp / "plugin copy"
        plugin = tree / "plugins" / "theodore"
        shutil.copytree(PLUGIN, plugin)
        for rel in (".claude-plugin/marketplace.json", ".agents/plugins/marketplace.json"):
            (tree / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / rel, tree / rel)
        if self._initial_launcher_config is not None:
            self._write_launcher_json(self._initial_launcher_config, self._script_folders(plugin))
        return tree

    @property
    def plugin(self) -> Path:
        return self.tree / "plugins" / "theodore"

    @property
    def launcher(self) -> Path:
        return self.plugin / "skills" / "pptx" / "scripts" / ("theodore.cmd" if IS_WINDOWS else "theodore")

    # --- configuration -----------------------------------------------------------------------------------------------
    def launcher_config(self, generation: int = 1) -> dict:
        api = self.api
        version, client_bytes = client_archive()
        api.publish_client(version, client_bytes)
        config = {"launcher_generation": generation, "shim_version": json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())["version"], "api_base": api.base, "dl_base": f"{api.base}/dl",
                  "marketplace_url": f"{api.base}/marketplace.json", "site_base": SITE, "manifest_key_1_kid": api.MANIFEST_KID,
                  "manifest_key_1_x": api.manifest_public_key(), "stage1_runtime_id": (api.runtime or {}).get("runtime_id", RUNTIME_ID),
                  "stage1_client_version": version, "stage1_client_url": f"{api.base}/dl/client/client-{version}.tar",
                  "stage1_client_sha256": api.client["sha256"], "stage1_client_size": len(client_bytes)}
        python = next((p for p in (api.runtime or {}).get("parts", []) if p["part"] == "python"), None)
        if python:
            for key in ("darwin_arm64", "darwin_x64", "linux_x64", "linux_arm64", "win32_x64"):
                config[f"stage1_python_{key}_url"] = python["url"]
                config[f"stage1_python_{key}_sha256"] = python["sha256"]
                config[f"stage1_python_{key}_size"] = python["size"]
        return config

    def write_launcher_json(self, generation: int = 1, into: Path | None = None, **overrides) -> dict:
        config = self.launcher_config(generation)
        config.update(overrides)
        self._write_launcher_json(config, [into] if into else self._script_folders(self.plugin))
        return config

    @staticmethod
    def _script_folders(plugin: Path) -> list[Path]:
        return [plugin / "skills" / skill / "scripts" for skill in ("pptx", "deck-design")]

    @staticmethod
    def _write_launcher_json(config: dict, folders: list[Path]) -> None:
        text = "{\n" + ",\n".join(f"  {json.dumps(k)}: {json.dumps(v)}" for k, v in config.items()) + "\n}\n"
        for folder in folders:
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "launcher.json").write_text(text, encoding="utf-8")

    def serve_plugin_archive(self) -> dict:
        """Build the plugin archives from this sandbox's tree (test launcher.json inside) and serve them under /dl/plugin/,
        with latest.json signed by the fake's manifest key as the publish step signs it."""
        import build_plugin_archives
        out = self.tmp / "plugin-dist"
        record = build_plugin_archives.build(out, self.tree)
        for path in out.iterdir():
            self.api.files[f"plugin/{path.name}"] = path.read_bytes()
        self.api.files["plugin/latest.json"] = json.dumps(self.api.signed(json.loads((out / "latest.manifest.json").read_text()))).encode()
        return record

    def installer(self, **overrides) -> Path:
        """install.sh or install.cmd with its pins stamped for this sandbox (the fake's key, API and stage-1 files)."""
        import sync_launchers
        config = json.loads((self.plugin / "skills" / "pptx" / "scripts" / "launcher.json").read_text(encoding="utf-8"))
        config.update(overrides)
        kind = "cmd" if IS_WINDOWS else "sh"
        path = self.tmp / "installer" / f"install.{kind}"
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(sync_launchers.stamped_installer(kind, config).encode("utf-8"))
        return path

    def install_client_directly(self) -> None:
        """Skip the launcher: put launcher.json where the client looks for it, so `run_client` works alone."""
        self.write_launcher_json(into=self.home / "bin")
        (self.home / "bin" / "theodore").write_text("#!/bin/sh\n", encoding="utf-8")

    def seed_installed_runtime(self) -> None:
        """Use the installed runtime for warm launcher tests, with private state and client files."""
        if not REAL_BUNDLE or IS_WINDOWS:
            return
        from theodore_client import core
        from theodore_client.install import _finalize_runtime

        root = _unpacked_runtime()
        runtime = self.home / "runtime"
        base = runtime / RUNTIME_ID
        base.mkdir(parents=True)
        python = root / "python"

        def copy_python_file(source, destination):
            # Concurrent macOS launches of a hard-linked executable can resolve its path in another
            # sandbox. Python uses that path to locate its standard library, which teardown can remove.
            if sys.platform == "darwin" and Path(source).parent == python / "bin":
                return shutil.copy2(source, destination)
            return os.link(source, destination)

        shutil.copytree(python, base / "python", symlinks=True, copy_function=copy_python_file)
        for name in ("node", "node_modules", "licenses"):
            (base / name).symlink_to(root / name, target_is_directory=True)
        system, arch = core.platform_arch()
        manifest = self.api._runtime_manifest(self.api.runtime, system, arch)
        parts = base / ".parts"
        parts.mkdir()
        for part in self.api.runtime["parts"]:
            (parts / part["part"]).write_text(part["sha256"] + "\n")
        _finalize_runtime(base, manifest)
        (runtime / "current.txt").write_text(RUNTIME_ID)
        version, archive = client_archive()
        client = self.home / "client"
        client.mkdir()
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            tar.extractall(client, filter="data")
        (client / "current.txt").write_text(version)

    # --- runners ---------------------------------------------------------------------------------------------------------
    def run_launcher(self, *args: str, env: dict | None = None, timeout: float = 180, launcher: Path | None = None):
        target = str(launcher or self.launcher)
        command = cmd_command(target, *args) if IS_WINDOWS else ["/bin/sh", target, *args]
        return subprocess.run(command, env={**self.env, **(env or {})}, capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL, cwd=str(self.tmp))

    def run_client(self, *args: str, env: dict | None = None, timeout: float = 180, cwd: Path | None = None):
        command = [sys.executable, "-I", str(CLIENT_DIR), *args]
        return subprocess.run(command, env={**self.env, **(env or {})}, capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL, cwd=str(cwd or self.tmp))

    def wait_jobs(self, timeout: float | None = None) -> None:
        """Wait for detached jobs of this home to end, so a test can assert on their result and clean up.

        The default is 240 s (THEODORE_TEST_JOB_WAIT overrides): a job that ends returns at once, so this costs a passing
        test nothing, and only a machine running every suite at once needs the time (60 s ran out there twice, on 8
        vCPU). A job that hangs is still caught: the wait ends at the deadline and the test's next assertion on the job's
        result (stage 2's .ready file, an empty staging folder, no bootstrap pid) fails.
        """
        import time
        if timeout is None:
            timeout = float(os.environ.get("THEODORE_TEST_JOB_WAIT") or 240)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            busy = False
            jobs = self.home / "state" / "jobs"
            for path in list(jobs.glob("*.json")) if jobs.exists() else []:
                try:
                    state = json.loads(path.read_text())
                except (OSError, ValueError):
                    busy = True
                    continue
                if state.get("done") or state.get("failed"):
                    continue
                pid = int(state.get("pid") or 0)
                # A record still "starting" (pid 0 under a run id, written before the job's process exists) is busy too,
                # for the 30 s the client itself counts it alive (Job.alive).
                starting = not pid and state.get("run_id") and time.time() - float(state.get("started") or 0) < 30
                if starting or _alive(pid):
                    busy = True
            pid_file = self.home / "state" / "bootstrap" / "pid"
            if pid_file.exists():
                try:
                    busy = busy or _alive(int(pid_file.read_text().strip() or 0))
                except (OSError, ValueError):
                    pass
            lock_file = self.home / "state" / "bootstrap" / "job.lock"       # Windows: the running job keeps it open
            if IS_WINDOWS and lock_file.exists():
                try:
                    open(lock_file, "a").close()
                except OSError:
                    busy = True
            if not busy:
                return
            time.sleep(0.2)

    def close(self) -> None:
        # A service this home started (a relay's lingers after its test) and its workers end before the folder goes,
        # whether the test passed or not. One that outlives SIGKILL fails the test: something in it is stuck.
        left = stop_sandbox_processes(self.tmp, self.home)
        self.wait_jobs(20)

        def onerror(func, path, _exc):
            try:
                os.chmod(path, stat.S_IRWXU)
                func(path)
            except OSError:
                pass

        shutil.rmtree(self.tmp, onerror=onerror)
        if left:
            raise AssertionError("processes started in this test's sandbox outlived SIGKILL:\n" + "\n".join(left))


def cmd_command(script: str, *args: str) -> str:
    """The command line a shell gives cmd.exe for `script args...`: `cmd /d /s /c ""script" "arg" ..."`.

    /s makes cmd strip exactly the outer pair of quotes (without it, a line with more than two quotes loses its first
    and last quote and a path with a space breaks). An argument with a space or a character cmd treats specially is
    quoted, as PowerShell and Git Bash do; cmd cannot carry a literal double quote inside an argument."""
    def quote(arg: str) -> str:
        return f'"{arg}"' if not arg or any(c in arg for c in ' \t&|<>^()%!,;=') else arg
    return 'cmd /d /s /c "' + " ".join([f'"{script}"', *map(quote, args)]) + '"'


def sandbox_processes(name: str) -> list[tuple[int, str]]:
    """(pid, command line) of the live processes whose command line names `name`, a sandbox's own folder name: the
    services, workers and engines started there. POSIX; a zombie is left out (its parent reaps it)."""
    found = []
    if sys.platform.startswith("linux") and os.path.isdir("/proc"):
        for entry in os.listdir("/proc"):
            if not entry.isdigit() or int(entry) == os.getpid():
                continue
            try:
                with open(f"/proc/{entry}/cmdline", "rb") as handle:
                    line = handle.read().replace(b"\0", b" ").decode("utf-8", "replace")
                with open(f"/proc/{entry}/stat", "rb") as handle:
                    state = handle.read().rsplit(b")", 1)[1].split()[0]
            except (OSError, IndexError):
                continue
            if name in line and state != b"Z":
                found.append((int(entry), line))
        return found
    out = subprocess.run(["ps", "-axww", "-o", "pid=,stat=,command="], capture_output=True, text=True, timeout=30).stdout
    for row in out.splitlines():
        parts = row.split(None, 2)
        if len(parts) == 3 and name in parts[2] and not parts[1].startswith("Z") and int(parts[0]) != os.getpid():
            found.append((int(parts[0]), parts[2]))
    return found


def stop_sandbox_processes(root: Path, home: Path, wait: float = 5.0) -> list[str]:
    """End what a sandbox started, once a service ran in its home: each service by SIGTERM first (its own stop ends
    its workers and removes its socket), then SIGKILL for anything left or started meanwhile. Windows: the service
    named in service.json and its tree (its job object ends the workers). Returns what is alive after `wait` seconds."""
    import signal
    import time
    if not (home / "state" / "run").exists():
        return []                       # no service ever started here
    if IS_WINDOWS:
        try:
            pid = int(json.loads((home / "state" / "run" / "service.json").read_text())["pid"])
        except (OSError, ValueError, KeyError, TypeError):
            return []
        image = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True, text=True,
                               timeout=30).stdout.lower()
        if "python" in image:           # not a number since given to another program
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, timeout=30)
        return []
    services = [pid for pid, line in sandbox_processes(root.name) if " service --home " in line]
    for pid in services:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    end = time.monotonic() + 3.0
    while time.monotonic() < end and any(_alive(pid) for pid in services):
        time.sleep(0.05)
    deadline = time.monotonic() + wait
    while True:
        found = sandbox_processes(root.name)
        if not found or time.monotonic() >= deadline:
            return [f"{pid} {line[:240]}" for pid, line in found]
        for pid, _line in found:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        time.sleep(0.1)


def _alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if IS_WINDOWS:
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        code = ctypes.c_ulong()
        ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return code.value == 259
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def wait_until(condition, timeout: float, interval: float = 0.05) -> bool:
    """Observe a condition in another process, checking immediately and stopping at the deadline."""
    deadline = time.monotonic() + timeout
    while not condition():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(interval, remaining))
    return True


def status_lines(output: str) -> tuple[str, str, str]:
    """The last three-line status in a command's output: (first line, NEXT line, TELL THE USER line)."""
    lines = [l for l in output.splitlines() if l.strip()]
    for index in range(len(lines) - 3, -1, -1):
        if lines[index].startswith("THEODORE ") and lines[index + 1].startswith("NEXT: ") and lines[index + 2].startswith("TELL THE USER: "):
            return lines[index], lines[index + 1], lines[index + 2]
    raise AssertionError(f"no three-line status in output:\n{output}")


def populate_work(home: Path) -> Path:
    """Theodore's work folder as the engine and the client leave it after a build: a workspace's outline, thumbnails, the
    template and page caches, specimen scratch sheets (0.5.12: every uninstall left it, deck outlines included)."""
    work = Path(home) / "work"
    for rel, data in (("ws/76005237acce1cc3/outline.json", '{"title": "Q3 board deck for Acme"}'),
                      ("thumbs/slide-1.jpg", "jpg"), ("templates/t1/index.json", "{}"), ("src/a.json", "{}"),
                      ("scratch/sheets/cover-01.jpg", "jpg"), ("fonts.json", "{}"), ("activity.stamp", "")):
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).write_text(data, encoding="utf-8")
    return work


def keep_on_failure(case) -> None:
    """THEODORE_TEST_KEEP_FAILED=<folder> (ci/windows-run.ps1 sets it): when `case` fails, what its Theodore home holds
    about background jobs is copied there before the home is removed: state/jobs/*.json, state/bootstrap/*, logs/*.log,
    the home's file list and this machine's process list. CI of 0.5.10 at 45710967: an installer test failed on Windows
    under load and its set-up job's record went with the folder. Registered after box.close, so it runs before it."""
    folder = os.environ.get("THEODORE_TEST_KEEP_FAILED")
    if not folder:
        return

    def keep():
        result = getattr(getattr(case, "_outcome", None), "result", None)
        if result is None:
            return
        failed = [t for t, _tb in list(getattr(result, "failures", [])) + list(getattr(result, "errors", []))
                  if getattr(t, "test_case", t) is case]
        box = getattr(case, "box", None)
        if not failed or box is None:
            return
        import shutil
        import subprocess
        dest = Path(folder) / case.id()
        dest.mkdir(parents=True, exist_ok=True)
        home = Path(box.home)
        for pattern in ("state/jobs/*.json", "state/bootstrap/*", "logs/*.log"):
            for path in home.glob(pattern):
                if path.is_file():
                    with contextlib.suppress(OSError):
                        shutil.copy2(path, dest / (path.parent.name + "-" + path.name))
        with contextlib.suppress(OSError):
            (dest / "tree.txt").write_text("\n".join(sorted(str(p.relative_to(home)) for p in home.rglob("*"))), encoding="utf-8")
        if IS_WINDOWS:
            command = ["powershell", "-NoProfile", "-NonInteractive", "-Command",
                       "Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,CreationDate,ExecutablePath,CommandLine "
                       "| Format-List | Out-String -Width 4096"]
        else:
            command = ["ps", "-ax", "-o", "pid,ppid,etime,command"]
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            listing = subprocess.run(command, capture_output=True, text=True, timeout=60).stdout
            (dest / "processes.txt").write_text(listing, encoding="utf-8")

    case.addCleanup(keep)


def utc_day_clock(case) -> int:
    """Puts every command of `case` on one clock that starts at the next 12:00 UTC (never behind the fake service's
    clock, which issues licences at real time), and returns its offset (a later step
    passes THEODORE_TEST_CLOCK_OFFSET = offset + N). An automatic report counts once a UTC day: CI of 0.5.10 ran a test
    at 23:57 UTC whose step 200 s later was a new day. THEODORE_TEST_UTC_START (HH:MM:SS) moves the start, to show it."""
    import time
    h, m, sec = (int(x) for x in os.environ.get("THEODORE_TEST_UTC_START", "12:00:00").split(":"))
    now = time.time()
    offset = int(now - now % 86400 + h * 3600 + m * 60 + sec - now)
    if offset < 0:
        offset += 86400     # that time today has passed: the next one (forward only, as every later step)
    case.box.env["THEODORE_TEST_CLOCK_OFFSET"] = str(offset)
    return offset


class ClientCase(unittest.TestCase):
    """A fake API with a published runtime, engine and packs, and a clean home with the client wired to it."""

    ENGINE_VERSION = "1.0.0-rc.3"

    def setUp(self):
        self.api = FakeApi().start()
        self.addCleanup(self.api.stop)
        if IS_WINDOWS:
            raise unittest.SkipTest("the client suite is platform-independent Python and runs on macOS and Linux; Windows runs the launcher suite")
        self.runtime_parts = fake_runtime_parts()
        self.api.publish_runtime(RUNTIME_ID, self.runtime_parts)
        self.api.publish_engine(self.ENGINE_VERSION, engine_zip(self.ENGINE_VERSION))
        for pack in ("icons", "flags", "backgrounds", "maps"):
            self.api.publish_pack(pack, "1.0.0", pack_zip(pack, "1.0.0"))
        self.box = Sandbox(self.api)
        self.addCleanup(self.box.close)
        self.box.install_client_directly()

    def client(self, *args, **kwargs):
        return self.box.run_client(*args, **kwargs)

    def assertStatus(self, result, name: str, code: int):
        first, nxt, tell = status_lines(result.stdout)
        self.assertEqual(result.returncode, code, f"exit code for {name}:\n{result.stdout}\n{result.stderr}")
        self.assertTrue(first.startswith(f"THEODORE {name}: "), f"expected THEODORE {name}, got: {first}")
        self.assertNotIn("Traceback", result.stdout + result.stderr)
        return first, nxt, tell

    def sign_in(self):
        code = self.api.issue_activation_code("ABCD-1234")
        result = self.client("login", "--code", code)
        self.assertStatus(result, "OK", 0)
        self.box.wait_jobs()        # the sign-in's detached refresh (sign-in-check, 0.5.10) is not a later command's request

    def ready(self):
        """Signed in, runtime and engine installed, packs fetched."""
        self.sign_in()
        result = self.client("setup", "--job")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.box.wait_jobs()

    def mark_updates_checked(self) -> None:
        """The update check ran a moment ago: a test that counts a command's own requests does not count the due check
        any command starts in the background (install.check_updates_when_due, 0.5.5)."""
        path = self.box.home / "state" / "update.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        state = json.loads(path.read_text()) if path.exists() else {}
        import time as _time
        state.update(last_check=int(_time.time()), last_attempt=int(_time.time()))
        path.write_text(json.dumps(state))

    def state(self, name: str) -> dict:
        path = self.box.home / name
        return json.loads(path.read_text()) if path.exists() else {}
