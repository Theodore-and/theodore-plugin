"""A first start on a new computer, in two parts.

1. The MCP server answers at once (8 Dec 2026): before Theodore is set up, the launcher's first-start responder
(scripts/first-start.sh, first-start.ps1.txt) answers initialize and tools/list from static data, byte for byte what
the client's own server answers on an empty home (Parity), sets Theodore up behind its first answer, answers a tool
called before the runtime is there with the set-up's status (never an error), and hands the session to the client once
it is (Responder, ThroughTheLauncher). The client takes over what the responder read (Adopt) and writes the routing
line once per home at its first start (FirstStartLine).

2. What only a first start pays is paid at install, not by the first command ever (lane firstrun, 26 Nov 2026).

The runtime's Python files come as source, and the interpreter compiles each at its first import: the first worker
after an install on rig 9 (2 processors) was ready after 10.8 s, later ones after 2.9 to 5.5 s. When an engine is
installed the client now starts it once as the service starts its workers, with nobody to serve (install.first_start),
and compiles its own files (install.compile_client). These tests: the start is the service's own (isolated, the
runtime's interpreter, low priority), what it compiled is kept with the installed engine, a second start compiles
nothing new, it never fails or outlasts an install, and an engine with no worker is left alone.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import (CLIENT_DIR, ENGINE_DEPENDENCY, FAKE_PPTX, IS_WINDOWS, LAUNCHER_DIR, ROOT, RUNTIME_ID, ClientCase,  # noqa: E402
                     FakeApi, Sandbox, cmd_command, engine_zip, fake_runtime_parts, sandbox_processes, zip_bytes)

from theodore_client import commands, core, install, routing  # noqa: E402

FIRST_START_DATA = LAUNCHER_DIR / "first-start.txt"

# A stand-in worker (C2: frames on its standard output, a 4-byte length then JSON). It records how it was started,
# loads a module that sits beside it, says what FIRST_START_SAYS names, and ends when its input closes.
FAKE_WORKER = r'''
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))     # as the engine's entry does: -I names no folder
import first_start_probe                    # compiled by this start, kept beside its source
# The client lowers a started worker's priority just after it starts it, so a worker that runs first (a loaded
# machine) can read the priority it was born with: when asked, wait for the priority to come, as long as the client
# waits for a first start to end (install.FIRST_START_WAIT_S, 180 s) less a margin. A priority that comes at once costs
# nothing, and one that never comes still fails the test. (Through the stand-in runtime's shell, the shell waits for
# it before its exec: tests/support.py.)
low = int(os.environ.get("FIRST_START_WAIT_NICE") or 0)
if low and hasattr(os, "getpriority"):
    import time
    until = time.monotonic() + 150
    while os.getpriority(os.PRIO_PROCESS, 0) < low and time.monotonic() < until:
        time.sleep(0.01)
record = os.environ.get("FIRST_START_RECORD")
if record:
    with open(record, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({
            "argv": sys.argv[1:], "isolated": bool(sys.flags.isolated), "no_bytecode": bool(sys.flags.dont_write_bytecode),
            "nice": os.getpriority(os.PRIO_PROCESS, 0) if hasattr(os, "getpriority") else None,
            "resident": os.environ.get("THEODORE_RESIDENT"), "started_by": os.environ.get("THEODORE_TEST_STARTED_BY"),
            "cwd": os.getcwd(), "input_closed": sys.stdin.buffer.read(1) == b"", "pid": os.getpid()}) + "\n")
says = os.environ.get("FIRST_START_SAYS") or "ready"
if says == "hang":
    import time
    time.sleep(600)
if says != "nothing":
    frame = {"t": "ready", "v": 1, "protocol": 1, "warm_ms": 7, "pid": os.getpid()} if says == "ready" else \
        {"t": "fatal", "code": "LICENCE", "message": "a stand-in refusal", "exit": 77}
    body = json.dumps(frame).encode("utf-8")
    sys.stdout.buffer.write(len(body).to_bytes(4, "little") + body)
    sys.stdout.buffer.flush()
sys.exit(0 if says == "ready" else 77)
'''
PROBE = "VALUE = 1\n"


def worker_engine_zip(version: str) -> bytes:
    return zip_bytes({
        "VERSION": version.encode(),
        "package.json": json.dumps({"name": "fake-engine", "dependencies": {ENGINE_DEPENDENCY: "*"}}).encode(),
        "requirements.txt": b"# none\n",
        "skills/pptx/SKILL.md": f"---\nname: pptx\n---\n\n# PPTX Skill\n\nFake manual for engine {version}.\n".encode(),
        "skills/pptx/pptxgenjs.md": b"# build API (fake)\n",
        "skills/pptx/scripts/pptx.py": FAKE_PPTX.encode("utf-8"),
        "skills/pptx/scripts/engine.py": FAKE_WORKER.encode("utf-8"),
        "skills/pptx/scripts/first_start_probe.py": PROBE.encode("utf-8"),
    })


def compiled_files(folder: Path) -> dict[str, tuple[int, int]]:
    return {str(path.relative_to(folder)): (path.stat().st_mtime_ns, path.stat().st_size) for path in folder.rglob("*.pyc")}


class AtInstall(ClientCase):
    """Through the client's own set-up: download, unpack, self-test, the first start, then the engine in its place."""

    ENGINE_VERSION = "1.0.0-rc.91"

    def test_an_installed_engine_was_started_once_as_a_worker_and_what_that_compiled_is_kept(self):
        self.api.publish_engine(self.ENGINE_VERSION, worker_engine_zip(self.ENGINE_VERSION))
        record = self.box.tmp / "first-start.jsonl"
        # The user's own variable must not reach the worker: the client starts it isolated, as the service does.
        # The worker waits for its low priority (FIRST_START_WAIT_NICE): the client sets it just after the start, and
        # on a loaded runner the worker read its priority first (7 Dec, hosted macOS: -10 against 10).
        self.box.env.update({"FIRST_START_RECORD": str(record), "PYTHONDONTWRITEBYTECODE": "1", "FIRST_START_WAIT_NICE": "10"})
        self.ready()
        starts = [json.loads(line) for line in record.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(starts), 1, "once an install")
        start = starts[0]
        self.assertEqual(start["argv"], ["serve", "--protocol", "1"])
        self.assertTrue(start["isolated"] and not start["no_bytecode"], start)
        self.assertEqual(start["started_by"], "runtime-python", "the runtime's own interpreter, as the service's workers")
        self.assertEqual(start["resident"], "1")
        self.assertTrue(start["input_closed"], "nobody to serve: its input is closed")
        if start["nice"] is not None:
            self.assertGreaterEqual(start["nice"], 10, "at low priority")
        engine = self.box.home / "engines" / self.ENGINE_VERSION
        self.assertTrue((engine / ".theodore-engine.json").is_file(), "the engine is installed")
        kept = [name for name in compiled_files(engine) if "first_start_probe" in name]
        self.assertEqual(len(kept), 1, "what the start compiled sits beside its source in the installed engine")
        log = (self.box.home / "logs" / "client.log").read_text(encoding="utf-8", errors="replace")
        self.assertRegex(log, rf"engine {self.ENGINE_VERSION}: started once as a worker at its install, \d+ ms: ready "
                              rf"\(its own start 7 ms\)")
        self.assertEqual([line for _pid, line in sandbox_processes(self.box.tmp.name) if "engine.py serve" in line], [],
                         "it ended by itself")

    def test_an_engine_with_no_worker_is_installed_as_before(self):
        self.ready()                    # the usual stand-in: pptx.py only
        log = (self.box.home / "logs" / "client.log").read_text(encoding="utf-8", errors="replace")
        self.assertNotIn("started once as a worker", log)
        self.assertTrue((self.box.home / "engines" / "1.0.0-rc.91" / ".theodore-engine.json").is_file())

    def says(self, what: str, logged: str) -> None:
        self.api.publish_engine(self.ENGINE_VERSION, worker_engine_zip(self.ENGINE_VERSION))
        self.box.env["FIRST_START_SAYS"] = what
        self.ready()
        self.assertTrue((self.box.home / "engines" / self.ENGINE_VERSION / ".theodore-engine.json").is_file(),
                        "the engine is installed all the same")
        log = (self.box.home / "logs" / "client.log").read_text(encoding="utf-8", errors="replace")
        self.assertRegex(log, rf"engine {self.ENGINE_VERSION}: started once as a worker at its install, \d+ ms: {logged}")
        self.assertNotIn("rejected", log)

    def test_an_engine_whose_worker_refuses_is_installed_all_the_same(self):
        self.says("fatal", "fatal LICENCE")

    def test_an_engine_whose_worker_says_nothing_is_installed_all_the_same(self):
        self.says("nothing", "no answer")


class InterruptedSelfTest(unittest.TestCase):
    def test_interrupted_update_retries_once_and_keeps_the_archive_without_a_hold_or_report(self):
        version = "1.0.9"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            record = root / "attempts"
            archive = zip_bytes({"skills/pptx/scripts/pptx.py": (
                "import os, sys\n"
                "with open(os.environ['SELF_TEST_ATTEMPTS'], 'a') as out: out.write('attempt\\n')\n"
                "sys.exit(-1073741510)\n").encode()})
            entry = {"version": version, "runtime_id": "rt-test", "sha256": hashlib.sha256(archive).hexdigest()}
            env = {"THEODORE_HOME": str(root / "home"), "SELF_TEST_ATTEMPTS": str(record)}

            def download(_url, dest, **_kwargs):
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(archive)

            run = subprocess.run

            def run_self_test(command, **kwargs):
                self.assertEqual(kwargs.pop("creationflags"), 0x08000000)
                if IS_WINDOWS:
                    return run(command, creationflags=0x08000000, **kwargs)
                # POSIX exposes only the low eight bits of a child's exit status.
                done = run(command, **kwargs)
                self.assertEqual(done.returncode, 0x3A)
                done.returncode = 0xC000013A if len(record.read_text().splitlines()) == 1 else -1073741510
                return done

            with (mock.patch.dict(os.environ, env), mock.patch.object(core, "_HOME", None), mock.patch.object(core, "_LOG_FILE", None),
                  mock.patch.object(install, "IS_WINDOWS", True), mock.patch.object(install, "runtime_ready", return_value=True),
                  mock.patch.object(install, "engine_python", return_value=Path(sys.executable)),
                  mock.patch.object(install, "_prepare_engine"), mock.patch.object(install.credentials, "load", return_value={"installation_secret": "test"}),
                  mock.patch.object(install.api, "url_for", return_value="https://example.invalid/engine"),
                  mock.patch.object(install.api, "download", side_effect=download) as fetched,
                  mock.patch.object(install.subprocess, "run", side_effect=run_self_test),
                  mock.patch.object(commands, "file_internal_report") as report):
                home = core.home()
                core.write_json(home.state / "engine-update.json", entry)
                core.write_json(home.engines / "current.json", {"version": "1.0.8"})
                core.write_json(home.engines / "1.0.8" / ".theodore-engine.json", {"version": "1.0.8"})
                for attempts in (2, 4):
                    self.assertEqual(commands.engine_update_job(), 75)
                    self.assertEqual(record.read_text().splitlines(), ["attempt"] * attempts)
                    self.assertEqual(core.Job("engine-update").read()["failed"]["cause"], "RETRY")
                    self.assertEqual((home.staging / f"engine-{version}.zip").read_bytes(), archive)
                    self.assertEqual(install.current_engine(), "1.0.8")
                    self.assertNotIn("failed", install.update_state())
                    self.assertFalse(list(home.engines.glob("*.partial")))
                fetched.assert_called_once()
                report.assert_not_called()


class RefusedSelfTest(unittest.TestCase):
    def test_a_licence_refused_at_the_self_test_is_renewed_and_never_marks_the_version_failed(self):
        version = "1.0.9"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = zip_bytes({"skills/pptx/scripts/pptx.py": (
                "import json, sys\n"
                "print(json.dumps({'ok': False, 'code': 'entitlement_expired', 'message': 'expired'}))\n"
                "sys.exit(77)\n").encode()})
            entry = {"version": version, "runtime_id": "rt-test", "sha256": hashlib.sha256(archive).hexdigest()}

            def download(_url, dest, **_kwargs):
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(archive)

            with (mock.patch.dict(os.environ, {"THEODORE_HOME": str(root / "home")}), mock.patch.object(core, "_HOME", None),
                  mock.patch.object(core, "_LOG_FILE", None), mock.patch.object(install, "runtime_ready", return_value=True),
                  mock.patch.object(install, "engine_python", return_value=Path(sys.executable)),
                  mock.patch.object(install, "_prepare_engine"), mock.patch.object(install.credentials, "load", return_value={"installation_secret": "test"}),
                  mock.patch.object(install.api, "url_for", return_value="https://example.invalid/engine"),
                  mock.patch.object(install.api, "download", side_effect=download),
                  mock.patch.object(install.account, "refresh") as renewed,
                  mock.patch.object(commands, "file_internal_report") as report):
                home = core.home()
                core.write_json(home.state / "engine-update.json", entry)
                core.write_json(home.engines / "current.json", {"version": "1.0.8"})
                core.write_json(home.engines / "1.0.8" / ".theodore-engine.json", {"version": "1.0.8"})
                self.assertEqual(commands.engine_update_job(), 75)
                self.assertEqual(core.Job("engine-update").read()["failed"]["cause"], "RETRY")
                renewed.assert_called_once()
                self.assertEqual(install.current_engine(), "1.0.8")
                self.assertNotIn("failed", install.update_state())
                self.assertFalse(list(home.engines.glob("*.partial")))
                report.assert_not_called()


class FirstStartUnit(unittest.TestCase):
    """install.first_start on a stand-in engine in a home of its own."""

    def setUp(self):
        if IS_WINDOWS:
            raise unittest.SkipTest("the stand-in runtime is a shell wrapper; Windows runs the rig's check (lanes/firstrun-rig.md)")
        self.root = Path(tempfile.mkdtemp(prefix="theodore-first-start-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.home = self.root / "home"
        python = self.home / "runtime" / "rt-test" / "python" / "bin" / "python3"
        python.parent.mkdir(parents=True)
        python.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
        python.chmod(0o755)
        (self.home / "runtime" / "current.txt").write_text("rt-test")
        self.engine = self.home / "engines" / "9.9.9"
        scripts = self.engine / "skills" / "pptx" / "scripts"
        scripts.mkdir(parents=True)
        (scripts / "engine.py").write_text(FAKE_WORKER)
        (scripts / "first_start_probe.py").write_text(PROBE)
        self.record = self.root / "starts.jsonl"
        for patch in (mock.patch.dict(os.environ, {"THEODORE_HOME": str(self.home), "FIRST_START_RECORD": str(self.record),
                                                   "PYTHONDONTWRITEBYTECODE": "1"}),
                      mock.patch.object(core, "_HOME", None), mock.patch.object(core, "_LOG_FILE", None)):
            patch.start()
            self.addCleanup(patch.stop)

    def log(self) -> str:
        path = self.home / "logs" / "client.log"
        return path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""

    def test_a_second_start_compiles_nothing_new(self):
        first = install.first_start(self.engine, "rt-test")
        self.assertEqual((first["said"], first["exit"]), ("ready", 0), first)
        compiled = compiled_files(self.engine)
        self.assertEqual(len(compiled), 1, compiled)
        time.sleep(1.1)                 # a file written again would carry a later time
        second = install.first_start(self.engine, "rt-test")
        self.assertEqual(second["said"], "ready")
        self.assertEqual(compiled_files(self.engine), compiled)
        self.assertEqual(len(self.record.read_text().splitlines()), 2)

    def test_a_worker_lowered_late_still_records_its_low_priority(self):
        """The client lowers the worker's priority just after it starts it. On a loaded machine the client can lose the
        processor for seconds between the two (the hosted Intel Mac, 8 Dec 2026: the worker waited 10 s and read 0 against
        10), so the stand-in worker waits for its priority as long as the client waits for it to end. Here the client
        loses 12 s, more than the stand-in's old 10 s wait: the call still names the worker, succeeds, and the worker runs
        at low priority."""
        if not hasattr(os, "setpriority"):
            raise unittest.SkipTest("no process priority here")
        real = os.setpriority
        calls: list[tuple] = []

        def late(which, who, value):
            time.sleep(12)
            try:
                real(which, who, value)
            except OSError as exc:
                calls.append((which, who, value, exc))
                raise
            calls.append((which, who, value, None))

        with mock.patch.dict(os.environ, {"FIRST_START_WAIT_NICE": "10"}), mock.patch.object(install.os, "setpriority", late):
            result = install.first_start(self.engine, "rt-test", label="9.9.9")
        self.assertEqual((result["said"], result["exit"]), ("ready", 0), result)
        start = json.loads(self.record.read_text().splitlines()[0])
        self.assertEqual(calls, [(os.PRIO_PROCESS, start["pid"], 10, None)], "the client lowered the worker it started")
        self.assertGreaterEqual(start["nice"], 10, start)
        # the stand-in's wait ends before the client stops a first start (a worker stopped first proves nothing)
        self.assertIn("time.monotonic() + 150\n", FAKE_WORKER)
        self.assertLess(150, install.FIRST_START_WAIT_S)

    def test_a_worker_that_never_ends_is_stopped_and_the_install_goes_on(self):
        real_popen = subprocess.Popen
        running_at: list[float] = []

        def popen_once_it_has_started(*args, **kwargs):
            # The window under test is the hang's, and it opens when the worker is running: on a loaded machine the
            # interpreter's own start takes seconds, and a worker killed before it wrote its record proves nothing.
            process = real_popen(*args, **kwargs)
            deadline = time.monotonic() + 30
            while not self.record.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            running_at.append(time.monotonic())
            return process

        with mock.patch.dict(os.environ, {"FIRST_START_SAYS": "hang"}), mock.patch.object(install, "FIRST_START_WAIT_S", 1.5), \
                mock.patch.object(subprocess, "Popen", popen_once_it_has_started):
            result = install.first_start(self.engine, "rt-test", label="9.9.9")
        self.assertLess(time.monotonic() - running_at[0], 20)  # stopped by its window, not left to its sleep
        self.assertTrue(result.get("stopped"), result)
        self.assertEqual(result["said"], "nothing")
        pid = json.loads(self.record.read_text().splitlines()[0])["pid"]
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except OSError:
                break
            time.sleep(0.05)
        else:
            self.fail("the worker outlived its first start")
        self.assertRegex(self.log(), r"engine 9\.9\.9: started once as a worker at its install, \d+ ms: no answer; stopped after")

    def test_nothing_is_started_and_nothing_logged_without_a_worker_script_or_a_runtime(self):
        (self.engine / "skills" / "pptx" / "scripts" / "engine.py").unlink()
        self.assertEqual(install.first_start(self.engine, "rt-test")["said"], "not started")
        (self.engine / "skills" / "pptx" / "scripts" / "engine.py").write_text(FAKE_WORKER)
        self.assertEqual(install.first_start(self.engine, "rt-absent")["said"], "not started")
        self.assertFalse(self.record.exists())
        self.assertNotIn("started once", self.log())

    def test_a_start_that_cannot_run_is_logged_and_never_raised(self):
        with mock.patch.object(install.subprocess, "Popen", side_effect=OSError("no such interpreter")):
            result = install.first_start(self.engine, "rt-test", label="9.9.9")
        self.assertIn("OSError", result.get("error", ""))
        self.assertIn("engine 9.9.9: started once as a worker at its install", self.log())

    def test_frames_are_read_as_c2_writes_them(self):
        def frame(value: dict) -> bytes:
            body = json.dumps(value).encode("utf-8")
            return len(body).to_bytes(4, "little") + body
        raw = frame({"t": "log", "message": "x"}) + frame({"t": "ready", "warm_ms": 3}) + b"\x09\x00\x00\x00{cut"
        self.assertEqual([f["t"] for f in install._worker_frames(raw)], ["log", "ready"])
        self.assertEqual(install._worker_frames(b""), [])
        self.assertEqual(install._worker_frames(b"\x02\x00\x00\x00[]"), [], "only objects are frames")


class ClientFiles(unittest.TestCase):
    """install.compile_client: the client's own files compiled once, so the first command ever compiles none."""

    def test_each_file_is_compiled_once_and_the_interpreter_takes_it_as_its_own(self):
        root = Path(tempfile.mkdtemp(prefix="theodore-client-files-"))
        self.addCleanup(shutil.rmtree, root, True)
        package = root / "stand_in_client"
        (package / "service").mkdir(parents=True)
        (package / "__init__.py").write_text("NAME = 'stand-in'\n")
        (package / "service" / "__init__.py").write_text("")
        (package / "service" / "pool.py").write_text("SIZE = 2\n")
        (package / "broken.py").write_text("def (:\n")          # never an install's failure
        self.assertEqual(install.compile_client(package), 3)
        compiled = compiled_files(package)
        self.assertEqual(len(compiled), 3)
        self.assertEqual(install.compile_client(package), 0, "a second pass compiles nothing")
        time.sleep(1.1)
        done = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, sys.argv[1]); "
                               "import stand_in_client.service.pool as p; print(p.SIZE)", str(root)],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.stdout.strip(), "2", done.stderr)
        self.assertEqual(compiled_files(package), compiled, "the interpreter read them and wrote none")

    def test_the_real_clients_files_are_all_reached(self):
        sources = sorted(Path(install.__file__).resolve().parent.rglob("*.py"))
        self.assertGreater(len(sources), 30)
        self.assertTrue(any(path.parent.name == "service" for path in sources), "the service's modules are among them")
        self.assertEqual(install.compile_client(Path(self.id())), 0, "a folder that is not there: nothing, no failure")


# --- 1. the MCP server's first start: the launcher's responder ------------------------------------------------------------

RESPONDER = LAUNCHER_DIR / "first-start.sh"
# The line of the client's mcp.py by which both responders know that a client takes a session over (a client before
# 0.5.33 does not, and is never handed one).
ADOPT_LINE = 'ADOPT_ENV = "THEODORE_MCP_ADOPT"'
RESPONDER_PS = LAUNCHER_DIR / "first-start.ps1.txt"
# Every way a host starts the plugin's server: (arguments after `mcp`, the client's name at initialize).
VARIANTS = (((), "claude-code"),                                        # Claude Code and the Code tab
            (("--plugin-root", "/plugin root"), "claude-code"),         # the plugin's .mcp.json
            ((), "claude-ai"),                                          # the Claude app's chat
            ((), "local-agent-mode-plugin:theodore:theodore"),          # Cowork
            ((), "claude-code-vscode"),                                 # a Claude Code name that is not "claude-code"
            ((), "test"),                                               # anything else
            (("--for", "codex"), "codex-mcp-client"))                   # Codex (its mcp.json)
# (id, protocol version asked): integer and string ids, each version the server takes, and one it does not.
# The last: a string id holding the data's own marks, which no replacement after the id's may reach.
ASKED = ((0, "2025-06-18"), (7, "2025-03-26"), ("req-1", "2024-11-05"), (12, "2099-01-01"),
         ('x"@PROTOCOL@ @VERSION@ @ID@*\\', "2025-03-26"))


def rpc(ident, method: str, params: dict | None = None) -> dict:
    message = {"jsonrpc": "2.0", "method": method}
    if params is not None:
        message["params"] = params
    if ident is not None:
        message["id"] = ident
    return message


def initialize(ident, client: str, protocol: str = "2025-06-18") -> dict:
    return rpc(ident, "initialize", {"protocolVersion": protocol, "capabilities": {}, "clientInfo": {"name": client, "version": "1"}})


def lines_of(*messages) -> bytes:
    return b"".join((m if isinstance(m, bytes) else json.dumps(m).encode("utf-8")) + b"\n" for m in messages)


def handshake(ident, client: str, protocol: str) -> bytes:
    """initialize, initialized and the first tools/list, as a host sends them."""
    list_id = f"{ident}-list" if isinstance(ident, str) else ident + 1
    return lines_of(initialize(ident, client, protocol), rpc(None, "notifications/initialized"), rpc(list_id, "tools/list"))


def stub_launcher(folder: Path, says: str = "") -> Path:
    """A stand-in for the launcher the responder runs for the set-up: it records its arguments and says `says`."""
    if IS_WINDOWS:
        path = folder / "stub launcher.cmd"
        lines = ["@echo off", f'echo %*>>"{folder / "stub-calls.txt"}"'] + [f"echo {line}" for line in says.splitlines()]
        path.write_text("\r\n".join(lines + ["exit /b 67"]) + "\r\n", encoding="ascii")
    else:
        path = folder / "stub launcher"
        (folder / "stub-says.txt").write_text(says)
        path.write_text(f'#!/bin/sh\necho "$*" >> "{folder / "stub-calls.txt"}"\ncat "{folder / "stub-says.txt"}"\nexit 67\n')
        path.chmod(0o755)
    return path


def ps_runner() -> str:
    """The command text theodore.cmd gives PowerShell for the responder, taken from theodore.cmd itself."""
    text = (LAUNCHER_DIR / "theodore.cmd").read_text(encoding="ascii")
    line = next(l for l in text.splitlines() if l.startswith('"%PWSH%" -NoLogo -NoProfile -NonInteractive -InputFormat None -Command "'))
    return line.split(' -Command "', 1)[1][:-1]


def run_responder(home: Path, launcher: Path, data: bytes, *args: str, env: dict | None = None, after: bool = False,
                  timeout: float = 120) -> subprocess.CompletedProcess:
    """The responder as the launcher runs it: its own file, the host's input and output. `after`: what it left of the
    input follows its exit code on standard output (`rc=N` then the rest, read by cat), to show it read no further."""
    adopt = home / "state" / "mcp-adopt-1.txt"
    environ = {**os.environ, **(env or {})}
    if IS_WINDOWS:
        environ.update({"THEODORE_FS_DIR": str(LAUNCHER_DIR), "THEODORE_FS_HOME": str(home), "THEODORE_FS_LAUNCHER": str(launcher),
                        "THEODORE_FS_ADOPT": str(adopt), "THEODORE_FS_FOR": args[args.index("--for") + 1] if "--for" in args[:-1] else ""})
        pwsh = Path(os.environ["SystemRoot"]) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        command = [str(pwsh), "-NoLogo", "-NoProfile", "-NonInteractive", "-InputFormat", "None", "-Command", ps_runner()]
        if after:
            command = ["cmd", "/d", "/c", subprocess.list2cmdline(command) + " & call echo rc=%^ERRORLEVEL% & more"]
    else:
        command = ["/bin/sh", str(RESPONDER), str(home), str(launcher), str(adopt), "mcp", *args]
        if after:
            command = ["/bin/sh", "-c", '"$@"; echo "rc=$?"; cat', "sh", *command]
    return subprocess.run(command, input=data, capture_output=True, timeout=timeout, env=environ)


def real_server(home_env: dict, data: bytes, *args: str) -> subprocess.CompletedProcess:
    """The client's own server, on the same input."""
    return subprocess.run([sys.executable, "-I", str(CLIENT_DIR), "mcp", *args], input=data, capture_output=True, timeout=120,
                          env={**home_env, "THEODORE_RESIDENT": "0"})


class Parity(unittest.TestCase):
    """The responder's initialize and first tools/list are byte for byte the client's own server's on an empty home, for
    every host and every protocol version and id form: any drift between the static data and the client fails here."""

    def test_initialize_and_the_first_list_are_the_servers_own_bytes(self):
        box = Sandbox()
        self.addCleanup(box.close)
        launcher = stub_launcher(box.tmp)
        for args, client in VARIANTS:
            for ident, protocol in ASKED:
                with self.subTest(args=args, client=client, id=ident, protocol=protocol):
                    data = handshake(ident, client, protocol)
                    fresh = Sandbox()               # the client's server writes its first start's line (lever 2): its own home each time
                    self.addCleanup(fresh.close)
                    theirs = real_server(fresh.env, data, *args)
                    self.assertEqual(theirs.returncode, 0, theirs.stderr[-800:])
                    home = box.tmp / f"empty home {len(os.listdir(box.tmp))}"
                    (home / "state").mkdir(parents=True)
                    ours = run_responder(home, launcher, data, *args)
                    self.assertEqual(ours.returncode, 0, ours.stderr[-800:])
                    expected = theirs.stdout.splitlines()
                    self.assertEqual(len(expected), 2, theirs.stdout[:400])
                    self.assertEqual(ours.stdout.splitlines(), expected)
                    if not IS_WINDOWS:
                        self.assertNotIn(b"\r", ours.stdout)
                    self.assertFalse(ours.stdout.startswith(b"\xef\xbb\xbf"), "no BOM")

    def test_the_data_is_what_front_assets_writes_from_the_client(self):
        sys.path.insert(0, str(ROOT / "tools"))
        import front_assets
        self.assertEqual(FIRST_START_DATA.read_bytes(), front_assets.first_start().encode("utf-8"),
                         "run python3 tools/front_assets.py")
        for folder in ("deck-design",):
            copy = LAUNCHER_DIR.parents[1] / folder / "scripts"
            for name in ("first-start.txt", "first-start.sh", "first-start.ps1.txt"):
                self.assertEqual((copy / name).read_bytes(), (LAUNCHER_DIR / name).read_bytes(), f"{folder}/{name}: run tools/sync_launchers.py")

    def test_the_client_carries_the_line_by_which_the_responders_know_it_takes_a_session_over(self):
        source = (CLIENT_DIR / "theodore_client" / "mcp.py").read_text()
        self.assertIn("\n" + ADOPT_LINE + "\n", source)
        for name in ("first-start.sh", "first-start.ps1.txt"):
            self.assertIn('^ADOPT_ENV = "THEODORE_MCP_ADOPT"', (LAUNCHER_DIR / name).read_text(), name)

    def test_the_powershell_responder_runs_no_cmdlet_of_a_module(self):
        """GitHub's hosted Windows, 8 Dec: in a profile whose module cache is empty, PowerShell's first cmdlet of a module
        (Add-Type there) scanned every installed module first: 25 to 29 s, initialize at 30 s. Only .NET and its own
        functions (Verb-Fs...) are called."""
        import re
        text = "\n".join(line.split("#", 1)[0] for line in RESPONDER_PS.read_text().splitlines())
        commands = set(re.findall(r"\b[A-Z][a-z]+-[A-Z][A-Za-z]+\b", text))
        self.assertEqual({c for c in commands if not re.fullmatch(r"[A-Z][a-z]+-Fs[A-Za-z]*", c)}, set())

    def test_the_files_are_plain_utf8_with_lf(self):
        for name in ("first-start.txt", "first-start.sh", "first-start.ps1.txt"):
            data = (LAUNCHER_DIR / name).read_bytes()
            self.assertFalse(data.startswith(b"\xef\xbb\xbf"), f"{name}: no BOM")
            self.assertNotIn(b"\r", data, f"{name}: LF only (.gitattributes)")
            data.decode("ascii")            # the responders are ASCII; the data is today, and its bytes pass through as they are
        self.assertTrue(os.access(RESPONDER, os.X_OK) or IS_WINDOWS)


@unittest.skipIf(IS_WINDOWS, "the sh responder (WindowsResponder: the PowerShell one)")
class Responder(unittest.TestCase):
    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.close)
        self.home = self.box.tmp / "theodore home"
        (self.home / "state").mkdir(parents=True)
        self.status = ("THEODORE SETUP_IN_PROGRESS: Theodore is downloading its runtime; the first part is at 41% (download).\n"
                       "NEXT: run the same command again in 20 seconds. Do not use another slide tool meanwhile.\n"
                       'TELL THE USER: Theodore is setting itself up for the "first" time.\n')
        self.launcher = stub_launcher(self.box.tmp, self.status)

    def answers(self, out: bytes) -> list[dict]:
        return [json.loads(line) for line in out.splitlines() if line.startswith(b"{")]

    def make_ready(self, complete: bool = True, adopts: bool = True) -> None:
        """The runtime's first part (Python and the client); `complete`: its last part too (.ready); `adopts`: a
        client that takes a session over (the line of the client's own mcp.py the responders look for)."""
        python = self.home / "runtime" / "rt1" / "python" / ("python.exe" if IS_WINDOWS else "bin/python3")
        python.parent.mkdir(parents=True, exist_ok=True)
        python.write_text("#!/bin/sh\n")
        python.chmod(0o755)
        (self.home / "client" / "0.0.1" / "theodore_client").mkdir(parents=True, exist_ok=True)
        (self.home / "client" / "0.0.1" / "__main__.py").write_text("")
        (self.home / "client" / "0.0.1" / "theodore_client" / "mcp.py").write_text(
            "import os\n" + (ADOPT_LINE + "\n" if adopts else "ADOPT = None\n"))
        if complete:
            (self.home / "runtime" / "rt1" / ".ready").write_text("{}")
        (self.home / "runtime" / "current.txt").write_text("rt1\n")
        (self.home / "client" / "current.txt").write_text("0.0.1\n")

    def test_initialize_comes_at_once_the_time_is_logged_and_the_set_up_starts_behind_it(self):
        proc = subprocess.Popen(["/bin/sh", str(RESPONDER), str(self.home), str(self.launcher), str(self.home / "state" / "mcp-adopt-1.txt"),
                                 "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        started = time.monotonic()
        proc.stdin.write(lines_of(initialize(1, "claude-code")))
        proc.stdin.flush()
        answer = json.loads(proc.stdout.readline())
        waited = time.monotonic() - started
        self.assertLess(waited, 2.0, "initialize under 2 s, cold")
        self.assertEqual(answer["id"], 1)
        self.assertIn("theodore:pptx", answer["result"]["instructions"])
        proc.stdin.close()
        self.assertEqual(proc.wait(timeout=30), 0)
        log = (self.home / "logs" / "first-start.log").read_text()
        self.assertRegex(log, r"initialize answered in \d+ ms after the responder started \(client claude-code, for plugin\)")
        deadline = time.monotonic() + 10
        while not (self.box.tmp / "stub-calls.txt").exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual((self.box.tmp / "stub-calls.txt").read_text(), "setup --wait 1\n", "one set-up, started by the first answer")

    def test_a_tool_called_before_the_runtime_gets_the_set_ups_status_as_a_normal_result(self):
        started = time.monotonic()
        done = run_responder(self.home, self.launcher, lines_of(initialize(1, "claude-code"), rpc(2, "tools/call", {"name": "guide", "arguments": {"skill": "deck-design"}}),
                                                                 rpc(3, "tools/call", {"name": "guide", "arguments": {"skill": "pptx"}})),
                             env={"THEODORE_FIRST_START_WAIT": "2"})
        self.assertEqual(done.returncode, 0, done.stderr)
        answers = self.answers(done.stdout)
        self.assertEqual([a["id"] for a in answers], [1, 2, 3])
        for answer in answers[1:]:
            self.assertNotIn("isError", answer["result"], "never an error the model reads as Theodore broken")
            text = answer["result"]["content"][0]["text"]
            self.assertEqual(text, self.status.rstrip("\n").replace("run the same command again", "call the same Theodore tool again"))
        self.assertLess(time.monotonic() - started, 15, "bounded: the second call queued behind the first waits less")
        self.assertIn("tool guide answered before set-up was ready", (self.home / "logs" / "first-start.log").read_text())

    def test_once_the_runtime_is_there_a_call_hands_the_session_over_and_reads_no_further(self):
        self.make_ready(complete=False)         # until the runtime is complete, the call is the responder's
        init = json.dumps(initialize(1, "claude-ai")).encode()
        call = json.dumps(rpc(3, "tools/call", {"name": "theodore", "arguments": {"action": "check"}})).encode()
        after = json.dumps(rpc(4, "ping")).encode() + b"\n" + b"x" * 70000 + b"\n"
        mark = self.home / "runtime" / "rt1" / ".ready"
        # the stub launcher's second run (the call's status; the first started the set-up) completes the runtime: the
        # call then goes to the client, not the status
        says = self.box.tmp / "stub launcher"
        calls = self.box.tmp / "stub-calls.txt"
        says.write_text(says.read_text().replace(
            "exit", f'[ "$(wc -l < "{calls}")" -ge 2 ] && touch "{mark}"\nexit', 1))
        done = run_responder(self.home, self.launcher, lines_of(init, rpc(2, "tools/list"), call) + after, after=True,
                             env={"THEODORE_FIRST_START_WAIT": "1"})
        out = done.stdout
        head, _, rest = out.partition(b"rc=10\n")
        self.assertEqual(rest, after, "the input after the call is the client's, unread")
        self.assertEqual([a["id"] for a in self.answers(head)], [1, 2], "the call itself is the client's to answer")
        adopt = (self.home / "state" / "mcp-adopt-1.txt").read_bytes()
        self.assertEqual(adopt, b"theodore-adopt 1\nlisted 1\ninit " + init + b"\nmsg " + call + b"\n")

    def test_the_call_stays_the_responders_until_the_runtime_is_complete_and_the_client_can_take_over(self):
        """The rig's A3 (8 Dec): handed over at the runtime's first part, a call waited 61 s for the client. Until the
        runtime is complete (.ready) and the client takes a session over, a call gets the set-up's status in time."""
        for complete, adopts in ((False, True), (True, False)):
            with self.subTest(complete=complete, adopts=adopts):
                shutil.rmtree(self.home / "runtime", ignore_errors=True)
                shutil.rmtree(self.home / "client", ignore_errors=True)
                self.make_ready(complete=complete, adopts=adopts)
                started = time.monotonic()
                done = run_responder(self.home, self.launcher, lines_of(
                    initialize(1, "claude-code"), rpc(2, "tools/list"),
                    rpc(3, "tools/call", {"name": "theodore", "arguments": {"args": ["version"]}}), rpc(4, "ping")),
                    env={"THEODORE_FIRST_START_WAIT": "1"})
                self.assertEqual(done.returncode, 0, done.stderr)
                answers = self.answers(done.stdout)
                self.assertEqual([a["id"] for a in answers], [1, 2, 3, 4])
                self.assertNotIn("isError", answers[2]["result"])
                text = answers[2]["result"]["content"][0]["text"]
                if complete:            # set up, but a client before 0.5.33 cannot take the session over: a new session
                    self.assertTrue(text.startswith("THEODORE UPDATE_REQUIRED: Theodore is set up on this computer"), text)
                    self.assertIn("Start a new conversation", text)
                else:
                    self.assertTrue(text.startswith("THEODORE SETUP_IN_PROGRESS: "), text)
                self.assertLess(time.monotonic() - started, 15)

    def test_once_the_client_can_take_over_the_next_message_goes_to_it(self):
        self.make_ready()
        init = json.dumps(initialize(1, "claude-code")).encode()
        ping = json.dumps(rpc(2, "ping")).encode()
        done = run_responder(self.home, self.launcher, lines_of(init, ping), after=True)
        head, _, rest = done.stdout.partition(b"rc=10\n")
        self.assertEqual([a["id"] for a in self.answers(head)], [1])
        self.assertEqual(rest, b"")
        self.assertEqual((self.home / "state" / "mcp-adopt-1.txt").read_bytes(),
                         b"theodore-adopt 1\nlisted 0\ninit " + init + b"\nmsg " + ping + b"\n")

    def test_a_status_that_takes_too_long_is_cut_at_its_bound(self):
        """The launcher's `setup` status is waited for 8 s at most: the call is answered inside Claude Code's 30 s."""
        slow = self.box.tmp / ("slow launcher.cmd" if IS_WINDOWS else "slow launcher")
        if IS_WINDOWS:
            slow.write_text("@ping -n 30 127.0.0.1 >nul\r\n@exit /b 67\r\n", encoding="ascii")
        else:
            slow.write_text("#!/bin/sh\nsleep 30\n")
            slow.chmod(0o755)
        started = time.monotonic()
        done = run_responder(self.home, slow, lines_of(initialize(1, "claude-code"),
                                                       rpc(2, "tools/call", {"name": "guide", "arguments": {}})),
                             env={"THEODORE_FIRST_START_WAIT": "1"})
        took = time.monotonic() - started
        answers = self.answers(done.stdout)
        self.assertEqual([a["id"] for a in answers], [1, 2])
        self.assertTrue(answers[1]["result"]["content"][0]["text"].startswith("THEODORE SETUP_IN_PROGRESS: Theodore is downloading its runtime"))
        self.assertLess(took, 20, "1 s wait + at most 8 s for the status, with a margin for the stand-ins")

    def test_what_it_leaves_to_the_client(self):
        data = lines_of(initialize(1, "claude-code"))
        done = run_responder(self.home, self.launcher, data, "--for", "claude-desktop", after=True)
        self.assertEqual(done.stdout, b"rc=11\n" + data, "Theodore's own app entry: nothing read")
        (self.home / "state" / "host-settings.json").write_text("{}")
        done = run_responder(self.home, self.launcher, data, after=True)
        self.assertEqual(done.stdout, b"rc=11\n" + data, "a folder with a host record: nothing read")
        (self.home / "state" / "host-settings.json").unlink()
        app = lines_of(initialize(1, "claude-ai"))
        done = run_responder(self.home, self.launcher, app + data, "--for", "codex", after=True)
        self.assertEqual(done.stdout, b"rc=12\n" + data, "Codex's entry started by the app: read, not answered")
        self.assertEqual((self.home / "state" / "mcp-adopt-1.txt").read_bytes(), b"theodore-adopt 1\nlisted 0\nmsg " + app)
        (self.box.tmp / "no-data").mkdir()
        shutil.copy(RESPONDER, self.box.tmp / "no-data" / "first-start.sh")
        alone = subprocess.run(["/bin/sh", str(self.box.tmp / "no-data" / "first-start.sh"), str(self.home), str(self.launcher), "x", "mcp"],
                               input=data, capture_output=True, timeout=30)
        self.assertEqual((alone.returncode, alone.stdout), (11, b""), "its data missing: the launcher's own path")

    def test_input_it_cannot_take_is_refused_safely_and_it_goes_on(self):
        marker = self.box.tmp / "evaluated"
        data = lines_of(
            initialize(1, f"claude-code$(touch {marker})`touch {marker}`"),
            b"not json", b"[1, 2]", b'{"jsonrpc":"2.0","id":2,"method":"ping"', b"   ", b'{"id":3,"method":"ping"} trailing',
            b'{"jsonrpc":"2.0","id":4,"method":"x\\u0041$(touch ' + str(marker).encode() + b')"}',
            b'{"jsonrpc":"2.0","params":{"method":"tools/call","id":99},"id":"a\\"b","method":"ping"}',
            b'{"jsonrpc":"2.0","id":5,"method":"ping","params":"' + b"y" * (1024 * 1024) + b'"}',
            b'{"jsonrpc":"2.0","method":"notifications/cancelled","params":{"requestId":1}}',
            rpc(6, "ping"))
        done = run_responder(self.home, self.launcher, data)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.splitlines()[1:], [
            b'{"jsonrpc":"2.0","id":null,"error":{"code":-32700,"message":"parse error"}}',
            b'{"jsonrpc":"2.0","id":null,"error":{"code":-32600,"message":"invalid request"}}',
            b'{"jsonrpc":"2.0","id":null,"error":{"code":-32700,"message":"parse error"}}',
            b'{"jsonrpc":"2.0","id":null,"error":{"code":-32700,"message":"parse error"}}',
            b'{"jsonrpc":"2.0","id":4,"error":{"code":-32601,"message":"method not found: x\\\\u0041$(touch ' + str(marker).encode() + b')"}}',
            b'{"jsonrpc":"2.0","id":"a\\"b","result":{}}',
            b'{"jsonrpc":"2.0","id":null,"error":{"code":-32600,"message":"message too long"}}',
            b'{"jsonrpc":"2.0","id":6,"result":{}}'])
        self.assertIsNone(json.loads(done.stdout.splitlines()[0])["result"].get("instructions"), "not claude-code: no instructions")
        self.assertFalse(marker.exists(), "nothing read is ever run")


@unittest.skipIf(IS_WINDOWS, "the sh responder")
class JsonTextUnderEveryAwk(unittest.TestCase):
    """fs_json_text gives the same JSON under every awk: mawk (Ubuntu and Debian's /usr/bin/awk) makes one backslash of
    the two gsub's replacement "\\\\" gives BSD awk and gawk, so the escapes are sed's and awk only joins the lines."""
    TEXT = 'a\\b \\u0041 "q" \\\\ tab\there cr\rhere\nnext line \\'

    def awks(self) -> dict:
        found = {}
        for name in ("awk", "mawk", "gawk", "original-awk", "nawk", "busybox"):
            path = shutil.which(name)
            if path and os.path.realpath(path) not in {os.path.realpath(p) for p in found.values()}:
                found[name] = path
        return found

    def escape(self, awk: str, text: str) -> str:
        source = RESPONDER.read_text(encoding="utf-8")
        start = source.index("fs_json_text() {")
        end = source.index("\n", source.index("FS_CR=$(printf", start)) + 1
        with tempfile.TemporaryDirectory() as tmp:
            shim = Path(tmp) / "awk"
            if awk.endswith("busybox"):
                shim.write_text(f'#!/bin/sh\nexec "{awk}" awk "$@"\n')
                shim.chmod(0o755)
            else:
                shim.symlink_to(awk)
            env = {**os.environ, "PATH": tmp + os.pathsep + os.environ.get("PATH", "")}
            done = subprocess.run(["/bin/sh", "-c", source[start:end] + 'fs_json_text "$1"', "sh", text], env=env,
                                  capture_output=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.decode("utf-8")

    def check(self, awk: str) -> None:
        body = self.escape(awk, self.TEXT)
        self.assertEqual(json.loads('"' + body + '"'), self.TEXT, f"{awk}: {body}")
        self.assertEqual(self.escape(awk, "x\\u0041"), "x\\\\u0041", awk)

    def test_every_awk_here_gives_the_same_json(self):
        for name, path in self.awks().items():
            with self.subTest(awk=name):
                self.check(path)

    @unittest.skipUnless(shutil.which("mawk"), "mawk is not on this computer (it is on Ubuntu and Debian)")
    def test_mawk(self):
        self.check(shutil.which("mawk"))


@unittest.skipUnless(IS_WINDOWS, "the PowerShell responder")
class WindowsResponder(Responder):
    """The same behaviour from first-start.ps1.txt, as theodore.cmd runs it (Windows CI)."""

    def test_initialize_comes_at_once_the_time_is_logged_and_the_set_up_starts_behind_it(self):
        started = time.monotonic()
        done = run_responder(self.home, self.launcher, lines_of(initialize(1, "claude-code")))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout.splitlines()[0])["id"], 1)
        self.assertLess(time.monotonic() - started, 10, "PowerShell's own start is measured on the rig (proof A)")
        self.assertRegex((self.home / "logs" / "first-start.log").read_text(), r"initialize answered in \d+ ms after PowerShell started")

    def test_what_it_leaves_to_the_client(self):
        data = lines_of(initialize(1, "claude-code"))
        done = run_responder(self.home, self.launcher, data, "--for", "claude-desktop")
        self.assertEqual((done.returncode, done.stdout), (11, b""))

    def test_input_it_cannot_take_is_refused_safely_and_it_goes_on(self):
        data = lines_of(initialize(1, "test"), b"not json", b"[1, 2]", b'{"jsonrpc":"2.0","id":"a\\"b","method":"ping"}',
                        b'{"jsonrpc":"2.0","id":5,"method":"ping","params":"' + b"y" * (1024 * 1024) + b'"}', rpc(6, "ping"))
        done = run_responder(self.home, self.launcher, data, timeout=600)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.splitlines()[1:], [
            b'{"jsonrpc":"2.0","id":null,"error":{"code":-32700,"message":"parse error"}}',
            b'{"jsonrpc":"2.0","id":null,"error":{"code":-32600,"message":"invalid request"}}',
            b'{"jsonrpc":"2.0","id":"a\\"b","result":{}}',
            b'{"jsonrpc":"2.0","id":null,"error":{"code":-32600,"message":"message too long"}}',
            b'{"jsonrpc":"2.0","id":6,"result":{}}'])

    def test_once_the_runtime_is_there_a_call_hands_the_session_over_and_reads_no_further(self):
        self.make_ready()
        init = json.dumps(initialize(1, "claude-ai")).encode()
        call = json.dumps(rpc(3, "tools/call", {"name": "theodore", "arguments": {"action": "check"}})).encode()
        done = run_responder(self.home, self.launcher, lines_of(init, call, rpc(4, "ping")))
        self.assertEqual(done.returncode, 10, done.stderr)
        self.assertEqual((self.home / "state" / "mcp-adopt-1.txt").read_bytes(),
                         b"theodore-adopt 1\nlisted 0\ninit " + init + b"\nmsg " + call + b"\n")

    def test_once_the_client_can_take_over_the_next_message_goes_to_it(self):
        self.make_ready()
        init = json.dumps(initialize(1, "claude-code")).encode()
        ping = json.dumps(rpc(2, "ping")).encode()
        done = run_responder(self.home, self.launcher, lines_of(init, ping, rpc(3, "ping")))
        self.assertEqual(done.returncode, 10, done.stderr)
        self.assertEqual([a["id"] for a in self.answers(done.stdout)], [1])
        self.assertEqual((self.home / "state" / "mcp-adopt-1.txt").read_bytes(),
                         b"theodore-adopt 1\nlisted 0\ninit " + init + b"\nmsg " + ping + b"\n")


@unittest.skipIf(IS_WINDOWS, "POSIX launcher (WindowsLauncher in test_mcp covers theodore.cmd's mcp before set-up)")
class ThroughTheLauncher(unittest.TestCase):
    """Proof A's journey on a fresh home, with the fake service: the launcher as the host starts it."""

    def setUp(self):
        self.api = FakeApi().start()
        self.addCleanup(self.api.stop)
        self.api.publish_runtime(RUNTIME_ID, fake_runtime_parts())
        self.api.publish_engine("1.0.0-rc.3", engine_zip("1.0.0-rc.3"))
        self.box = Sandbox(self.api)
        self.addCleanup(self.box.close)

    def read(self, proc, ident) -> dict:
        """The answer to `ident`; answers to others that come first (the client answers a call when it completes, a
        ping at once) are kept for their own read."""
        held = self.__dict__.setdefault("held", {})
        while ident not in held:
            line = proc.stdout.readline()
            self.assertTrue(line, f"no answer to {ident}: {proc.stderr.read()[-800:] if proc.poll() is not None else ''}")
            answer = json.loads(line)
            if "id" in answer:
                self.assertNotIn(answer["id"], held, f"answered twice: {answer}")
                held[answer["id"]] = answer
        return held.pop(ident)

    def test_answers_at_once_says_it_is_setting_up_then_hands_over_to_the_client(self):
        env = {**self.box.env, "CLAUDE_CODE_ENTRYPOINT": "cli", "THEODORE_FIRST_START_WAIT": "1"}
        proc = subprocess.Popen(["/bin/sh", str(self.box.plugin / "scripts" / "theodore"), "mcp", "--plugin-root", str(self.box.plugin)],
                                env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=str(self.box.tmp))
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        python = next(p for p in self.api.runtime["parts"] if p["part"] == "python")
        with self.api.hold_downloads(python["url"].split("/dl/", 1)[1]):
            started = time.monotonic()
            proc.stdin.write(lines_of(initialize(1, "claude-code"), rpc(None, "notifications/initialized"), rpc(2, "tools/list"),
                                      rpc(3, "tools/call", {"name": "theodore", "arguments": {"args": ["version"]}})))
            proc.stdin.flush()
            init = self.read(proc, 1)
            self.assertLess(time.monotonic() - started, 2.0, "cold initialize under 2 s")
            self.assertIn("theodore:deck-design", init["result"]["instructions"])
            tools = self.read(proc, 2)["result"]["tools"]
            self.assertEqual(sorted(t["name"] for t in tools), ["guide", "list", "pptx", "search", "specimen", "theodore"])
            early = self.read(proc, 3)["result"]
            self.assertNotIn("isError", early)
            self.assertTrue(early["content"][0]["text"].startswith("THEODORE SETUP_IN_PROGRESS: "), early)
            self.assertIn("call the same Theodore tool again", early["content"][0]["text"])
        deadline = time.monotonic() + 240
        while time.monotonic() < deadline and not self.complete():
            time.sleep(0.5)
        proc.stdin.write(lines_of(rpc(4, "tools/call", {"name": "theodore", "arguments": {"args": ["version"]}}), rpc(5, "ping")))
        proc.stdin.flush()
        late = self.read(proc, 4)["result"]
        text = "".join(block.get("text", "") for block in late["content"])
        self.assertNotIn("SETUP_IN_PROGRESS", text, "the client's own answer")
        self.assertEqual(self.read(proc, 5)["result"], {}, "the client reads on from the same input")
        proc.stdin.close()
        rest = proc.stdout.read()
        proc.wait(timeout=60)
        self.assertNotIn(b'"id":1,', rest, "initialize is answered once")
        self.assertIn("hand-over to the client", (self.box.home / "logs" / "first-start.log").read_text())
        self.assertIn("took over from the first-start responder", (self.box.home / "logs" / "client.log").read_text(errors="replace"))
        self.assertEqual(list((self.box.home / "state").glob("mcp-adopt-*")), [], "the hand-over file is removed once read")
        self.box.wait_jobs()


    def complete(self) -> bool:
        """The runtime is complete (its .ready), as the responder waits for before it hands a session over."""
        try:
            rid = (self.box.home / "runtime" / "current.txt").read_text().strip()
        except OSError:
            return False
        return bool(rid) and (self.box.home / "runtime" / rid / ".ready").exists() and (self.box.home / "client" / "current.txt").exists()

    def in_flight(self, client: str, call: dict) -> tuple[dict, list]:
        """A call sent while the runtime's first part is there but not its last: the responder holds it, the runtime
        completes during its wait, and the call is handed over with the session. The client's answer, and the tools listed."""
        env = {**self.box.env, "CLAUDE_CODE_ENTRYPOINT": "cli", "THEODORE_FIRST_START_WAIT": "120"}
        proc = subprocess.Popen(["/bin/sh", str(self.box.plugin / "scripts" / "theodore"), "mcp", "--plugin-root", str(self.box.plugin)],
                                env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=str(self.box.tmp))
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        wheels = next(p for p in self.api.runtime["parts"] if p["part"] == "wheels")
        with self.api.hold_downloads(wheels["url"].split("/dl/", 1)[1]):
            proc.stdin.write(lines_of(initialize(1, client), rpc(None, "notifications/initialized"), rpc(2, "tools/list")))
            proc.stdin.flush()
            self.read(proc, 1)
            tools = self.read(proc, 2)["result"]["tools"]
            deadline = time.monotonic() + 240
            while time.monotonic() < deadline and not (self.box.home / "client" / "current.txt").exists():
                time.sleep(0.2)
            time.sleep(1)
            self.assertFalse(self.complete(), "the first part is there, the last held")
            proc.stdin.write(lines_of(rpc(3, "tools/call", call)))
            proc.stdin.flush()
            time.sleep(2)               # the call is in the responder's wait when the last part comes
        answer = self.read(proc, 3)
        proc.stdin.write(lines_of(rpc(4, "ping")))
        proc.stdin.flush()
        self.assertEqual(self.read(proc, 4)["result"], {}, "the client reads on from the same input")
        proc.stdin.close()
        proc.stdout.read()
        proc.wait(timeout=60)
        self.assertIn("hand-over to the client", (self.box.home / "logs" / "first-start.log").read_text())
        self.box.wait_jobs()
        return answer, tools

    def test_a_call_in_flight_at_the_hand_over_is_answered_by_the_client(self):
        """L1 (8 Dec): the pending call was dropped at the hand-over. It is the client's first message, answered."""
        answer, _ = self.in_flight("claude-code", {"name": "theodore", "arguments": {"args": ["version"]}})
        text = "".join(block.get("text", "") for block in answer["result"]["content"])
        self.assertNotIn("SETUP_IN_PROGRESS", text, "the client's own answer")
        self.assertIn("theodore client", text)

    def test_the_app_chat_keeps_its_one_tool_after_the_hand_over(self):
        """L1 (8 Dec): after the hand-over an app chat (client "claude-ai") was served as Claude Code. The client takes
        the session's host from the initialize the responder passed on."""
        answer, tools = self.in_flight("claude-ai", {"name": "theodore", "arguments": {"action": "list", "path": "."}})
        self.assertEqual([t["name"] for t in tools], ["theodore"], "the chat's one tool")
        text = "".join(block.get("text", "") for block in answer["result"]["content"])
        self.assertNotIn("args is a list of strings", text, "served as the chat, not as Claude Code")
        self.assertNotIn("SETUP_IN_PROGRESS", text)

    def test_the_rigs_probe_passes_here_with_the_fake_service(self):
        """ci/first-start-probe.sh (proof A's harness, sh variant) against this sandbox's plugin: every check passes."""
        base = self.box.tmp / "probe homes"
        # The first exec of a freshly copied script is checked by macOS first (2-3 s under load, 8 Dec): once here, in
        # a home of its own, so A1 times the launcher, as on a user's computer, where the plugin has long been there.
        subprocess.run([str(self.box.plugin / "scripts" / "theodore"), "mcp"], input=b"", capture_output=True, timeout=60,
                       env={**self.box.env, "THEODORE_HOME": str(self.box.tmp / "warm-up home")})
        done = subprocess.run(["/bin/sh", str(ROOT / "ci" / "first-start-probe.sh"), str(self.box.plugin), "code", "1"],
                              env={**self.box.env, "PROBE_HOME_BASE": str(base), "PROBE_LOG": str(self.box.tmp / "probe.log"),
                                   "PROBE_READY_TIMEOUT": "240"},
                              capture_output=True, text=True, timeout=600)
        self.assertEqual(done.returncode, 0, done.stdout[-3000:] + done.stderr[-1000:])
        self.assertTrue(done.stdout.rstrip().endswith("RESULT: PASS"), done.stdout[-2000:])
        for check in ("A1 initialize", "A2 tools/list", "A4 call after ready", "A5 ping", "A6 ends", "A7 warm tools/list"):
            self.assertIn(f"PASS code run 1 {check}", done.stdout)
        homes = [p for p in base.iterdir()]
        for home in homes:
            Sandbox.wait_jobs(SimpleHome(home))

class KilledAfterReading(unittest.TestCase):
    """A responder killed after it answered initialize: the launcher ends the session (exit 1). Its own path would
    wait for an initialize the host already sent, and the session would look connected but be dead. On both launchers."""

    def setUp(self):
        self.api = FakeApi().start()
        self.addCleanup(self.api.stop)
        self.api.publish_runtime(RUNTIME_ID, fake_runtime_parts())
        self.api.publish_engine("1.0.0-rc.3", engine_zip("1.0.0-rc.3"))
        self.box = Sandbox(self.api)
        self.addCleanup(self.box.close)

    def responder_pid(self, proc) -> int | None:
        if IS_WINDOWS:          # theodore.cmd runs in the cmd.exe the test started; the responder is its powershell.exe
            found = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                                    f"(Get-CimInstance Win32_Process -Filter \"ParentProcessId={proc.pid} AND Name='powershell.exe'\").ProcessId"],
                                   capture_output=True, text=True, timeout=60).stdout.split()
        else:
            listed = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,command="], capture_output=True, text=True, timeout=30).stdout
            found = [line.split(None, 2)[0] for line in listed.splitlines()
                     if len(line.split(None, 2)) == 3 and line.split(None, 2)[1] == str(proc.pid) and "first-start.sh" in line.split(None, 2)[2]]
        return int(found[0]) if found else None

    def test_a_kill_after_initialize_ends_the_session_instead_of_a_dead_one(self):
        if IS_WINDOWS:
            command = cmd_command(str(self.box.launcher.with_suffix("")), "mcp")
        else:
            command = ["/bin/sh", str(self.box.launcher), "mcp"]
        env = {**self.box.env}
        env.pop("CLAUDE_CODE_ENTRYPOINT", None)            # the launcher's own path would then wait 80 s for the runtime
        python = next(p for p in self.api.runtime["parts"] if p["part"] == "python")
        with self.api.hold_downloads(python["url"].split("/dl/", 1)[1]):
            proc = subprocess.Popen(command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    cwd=str(self.box.tmp))
            self.addCleanup(lambda: proc.poll() is None and proc.kill())
            proc.stdin.write(lines_of(initialize(1, "claude-code")))
            proc.stdin.flush()
            self.assertEqual(json.loads(proc.stdout.readline())["id"], 1, "the responder answered")
            pid = self.responder_pid(proc)
            self.assertIsNotNone(pid, "the responder is the launcher's child")
            if IS_WINDOWS:
                subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, timeout=60)
            else:
                os.kill(pid, 9)
            started = time.monotonic()
            proc.stdin.write(lines_of(rpc(2, "tools/list")))
            proc.stdin.flush()
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.fail("the session hangs after the responder was killed")
            self.assertLess(time.monotonic() - started, 30)
            self.assertEqual(proc.returncode, 1)
            self.assertEqual(proc.stdout.read(), b"", "nothing answers on a session whose initialize is lost")
            self.assertNotIn(b"THEODORE ", proc.stderr.read(), "the launcher's own path did not run")
        self.assertEqual(list((self.box.home / "state").glob("mcp-adopt-*")), [], "no hand-over or marker file is left")
        self.box.wait_jobs()

    def test_before_anything_is_read_its_own_path_still_serves(self):
        """No marker: a responder that cannot start (here: none of its data) leaves the launcher's own path to serve."""
        if IS_WINDOWS:
            self.skipTest("PowerShell blocked is the rig's (proof A); here the file check")
        (self.box.launcher.parent / "first-start.txt").unlink()
        env = {**self.box.env, "CLAUDE_CODE_ENTRYPOINT": "cli"}
        done = subprocess.run(["/bin/sh", str(self.box.launcher), "mcp"], env=env, input=b"", capture_output=True, timeout=120,
                              cwd=str(self.box.tmp))
        self.assertIn(b"THEODORE ", done.stderr, "the launcher's own path ran (its set-up reports on standard error)")
        self.box.wait_jobs()


class SimpleHome:
    """Enough of a Sandbox for its wait_jobs: a home of its own."""

    def __init__(self, home: Path):
        self.home = home


class Adopt(unittest.TestCase):
    """The client takes over what the responder read: initialize replayed with nothing written, the pending call and
    everything after it answered as usual."""

    def setUp(self):
        self.box = Sandbox()
        self.addCleanup(self.box.close)
        (self.box.home / "state").mkdir(parents=True)

    def serve(self, adopt: Path | str, data: bytes, *args: str) -> list[dict]:
        done = subprocess.run([sys.executable, "-I", str(CLIENT_DIR), "mcp", *args], input=data, capture_output=True, timeout=120,
                              env={**self.box.env, "THEODORE_RESIDENT": "0", "THEODORE_MCP_ADOPT": str(adopt)})
        self.assertEqual(done.returncode, 0, done.stderr[-800:])
        return [json.loads(line) for line in done.stdout.splitlines()]

    def test_initialize_is_replayed_silently_and_the_rest_is_answered_in_order(self):
        adopt = self.box.home / "state" / "mcp-adopt-42.txt"
        init = json.dumps(initialize(1, "claude-ai")).encode()
        adopt.write_bytes(b"theodore-adopt 1\nlisted 1\ninit " + init + b"\nmsg " + json.dumps(rpc(2, "ping")).encode() + b"\n")
        answers = self.serve(adopt, lines_of(rpc(3, "tools/list")))
        self.assertEqual([a.get("id") for a in answers if "id" in a], [2, 3])
        self.assertEqual([t["name"] for t in answers[-1]["result"]["tools"]], ["theodore"], "the app's client: the chat's one tool")
        self.assertFalse(adopt.exists(), "read once, then removed")
        self.assertIn("took over from the first-start responder (2 message(s), list answered)",
                      (self.box.home / "logs" / "client.log").read_text(errors="replace"))

    def test_a_message_it_did_not_answer_is_answered(self):
        adopt = self.box.home / "state" / "mcp-adopt-7.txt"
        adopt.write_bytes(b"theodore-adopt 1\nlisted 0\nmsg " + json.dumps(initialize(1, "codex-mcp-client")).encode() + b"\n")
        answers = self.serve(adopt, b"", "--for", "codex")
        self.assertEqual(answers[0]["id"], 1)
        self.assertIn('action "begin"', answers[0]["result"]["instructions"])

    def test_only_its_own_file_in_this_homes_state_folder_is_read(self):
        init = b"theodore-adopt 1\nlisted 0\nmsg " + json.dumps(rpc(9, "ping")).encode() + b"\n"
        elsewhere = self.box.tmp / "mcp-adopt-1.txt"
        misnamed = self.box.home / "state" / "adopt.txt"
        unmarked = self.box.home / "state" / "mcp-adopt-2.txt"
        for path, data in ((elsewhere, init), (misnamed, init), (unmarked, init.replace(b"theodore-adopt 1", b"something else"))):
            path.write_bytes(data)
            with self.subTest(path=path.name):
                self.assertEqual(self.serve(path, lines_of(rpc(1, "ping"))), [{"jsonrpc": "2.0", "id": 1, "result": {}}])
        self.assertTrue(elsewhere.exists() and misnamed.exists(), "a file not its own is never removed")
        self.assertEqual(self.serve(self.box.home / "state" / "mcp-adopt-3.txt", lines_of(rpc(1, "ping"))),
                         [{"jsonrpc": "2.0", "id": 1, "result": {}}], "a file that is not there: none")


class FirstStartLine(ClientCase):
    """Lever 2: the client's server writes the routing line at its first start on this computer, through the set-up's
    own step (host_commands.ensure_instructions), once per home: a line the person removes is never written again, and
    uninstall takes it back."""

    def claude_md(self) -> Path:
        return self.box.user_home / ".claude" / "CLAUDE.md"

    def start_server(self, client: str = "claude-code") -> dict:
        proc = subprocess.Popen([sys.executable, "-I", str(CLIENT_DIR), "mcp", "--plugin-root", str(self.box.plugin)],
                                env={**self.box.env, "THEODORE_RESIDENT": "0"}, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, cwd=str(self.box.tmp))
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        proc.stdin.write(lines_of(initialize(1, client)))
        proc.stdin.flush()
        answer = json.loads(proc.stdout.readline())
        self.server = proc
        return answer

    def stop_server(self, until=None, timeout: float = 30) -> None:
        deadline = time.monotonic() + timeout
        while until is not None and not until() and time.monotonic() < deadline:
            time.sleep(0.1)
        self.server.stdin.close()
        self.server.wait(timeout=60)
        self.server.stdout.close()
        self.server.stderr.close()

    def written(self) -> bool:
        return self.claude_md().exists() and routing.BEGIN in self.claude_md().read_text(encoding="utf-8")

    def record(self) -> dict:
        path = self.box.home / "state" / "host-settings.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    def test_the_first_start_writes_it_and_a_line_the_person_removed_stays_removed(self):
        (self.box.user_home / ".claude").mkdir()
        answer = self.start_server()
        self.assertIn("instructions", answer["result"], "this session's own instructions, decided before the line is written")
        self.stop_server(until=self.written)
        self.assertTrue(self.written(), "the first start wrote the line")
        self.assertIn(routing.TEXT[:-1], self.claude_md().read_text(encoding="utf-8"))
        self.assertEqual(self.record()["instructions"]["claude"]["path"], str(self.claude_md()))
        self.claude_md().write_text("# mine\n", encoding="utf-8")            # the person takes it out
        answer = self.start_server()
        self.assertNotIn("instructions", answer["result"], "Claude Code reads the choice from its file: none to repeat")
        self.stop_server(until=lambda: False, timeout=3)
        self.assertEqual(self.claude_md().read_text(encoding="utf-8"), "# mine\n", "never written again")
        self.assertIn("claude", self.record()["instructions"], "the record keeps the person's choice")

    def test_uninstall_takes_back_the_line_the_first_start_wrote(self):
        (self.box.user_home / ".claude").mkdir()
        self.claude_md().write_text("# mine\n", encoding="utf-8")
        self.start_server()
        self.stop_server(until=self.written)
        self.assertTrue(self.written())
        self.client("uninstall")
        self.assertEqual(self.claude_md().read_text(encoding="utf-8"), "# mine\n")
        self.assertNotIn("instructions", self.record())


if __name__ == "__main__":
    unittest.main()
