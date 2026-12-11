"""What only a first start pays is paid at install, not by the first command ever (lane firstrun, 26 Nov 2026).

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
from support import ENGINE_DEPENDENCY, FAKE_PPTX, IS_WINDOWS, ClientCase, sandbox_processes, zip_bytes  # noqa: E402

from theodore_client import commands, core, install  # noqa: E402

# A stand-in worker (C2: frames on its standard output, a 4-byte length then JSON). It records how it was started,
# loads a module that sits beside it, says what FIRST_START_SAYS names, and ends when its input closes.
FAKE_WORKER = r'''
import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))     # as the engine's entry does: -I names no folder
import first_start_probe                    # compiled by this start, kept beside its source
# The client lowers a started worker's priority just after it starts it, so a worker that runs first (a loaded
# machine) can read the priority it was born with: when asked, wait for the priority to come, as long as the client
# waits for a first start to end (install.FIRST_START_WAIT_S, 180 s) less a margin. 10 s was not enough on the hosted
# Intel Mac running the whole suite (8 Dec 2026: 0 against 10); a priority that comes at once costs nothing, and one
# that never comes still fails the test.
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


if __name__ == "__main__":
    unittest.main()
