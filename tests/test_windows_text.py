"""Windows text: paths with letters outside the console code page (C:\\Users\\Théo Tester), and what the client
generates for cmd.exe and PowerShell. Unit-level, on every platform: what is written, how it is invoked, and what cmd
would read from it (a batch file is read in the OEM code page)."""

from __future__ import annotations

import base64
import contextlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402,F401  (puts the client on sys.path)

from theodore_client import commands, core, host_commands, specimens, uninstall  # noqa: E402
from theodore_client.service import endpoint  # noqa: E402

# A home with é, a space, an ampersand, a CJK letter and every character cmd treats specially.
STRANGE = "Théo Tester & 测试 (x) 50%off! ^a"


class WindowsProcessFlags(unittest.TestCase):
    def test_job_and_service_have_a_hidden_console_even_when_breakaway_is_denied(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "home"
            with (mock.patch.dict(os.environ, {"THEODORE_HOME": str(root)}), mock.patch.object(core, "_HOME", None),
                  mock.patch.object(core, "IS_WINDOWS", True), mock.patch.object(endpoint, "IS_WINDOWS", True),
                  mock.patch.object(core.Home, "ensure"), mock.patch.object(core, "lock", return_value=contextlib.nullcontext()),
                  mock.patch.object(core, "_windows_process_facts", return_value=(sys.executable, 123.5)),
                  mock.patch.object(core, "_in_job_that_kills_on_close", return_value=False),
                  mock.patch.object(core, "_start_through_wmi") as wmi):
                (root / "logs").mkdir(parents=True)
                for spawn in (lambda: core.Job("test").spawn(["setup", "--job"]),
                              lambda: endpoint.spawn_detached([sys.executable], root)):
                    with mock.patch.object(subprocess, "Popen", side_effect=[OSError("breakaway denied"), mock.Mock(pid=19)]) as popen:
                        spawn()
                        self.assertEqual([c.kwargs["creationflags"] for c in popen.call_args_list], [0x09000200, 0x08000200])
                wmi.assert_not_called()         # a job that does not end its processes keeps them as before
                self.assertEqual(core.Job("test").read()["image"], sys.executable)
                self.assertEqual(core.Job("test").read()["created"], 123.5)

    def test_a_job_that_kills_on_close_and_forbids_breakaway_is_left_through_wmi(self):
        """Codex's MCP servers run in a job that forbids breaking away and ends its processes with the session (rig,
        12 Dec): the job and the service start through WMI, outside it, and the record names the relay's child."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "home"
            with (mock.patch.dict(os.environ, {"THEODORE_HOME": str(root)}), mock.patch.object(core, "_HOME", None),
                  mock.patch.object(core, "IS_WINDOWS", True), mock.patch.object(endpoint, "IS_WINDOWS", True),
                  mock.patch.object(core.Home, "ensure"), mock.patch.object(core, "lock", return_value=contextlib.nullcontext()),
                  mock.patch.object(core, "_windows_process_facts", return_value=(sys.executable, 123.5)),
                  mock.patch.object(core, "_in_job_that_kills_on_close", return_value=True),
                  mock.patch.object(core, "_start_through_wmi", return_value=4242) as wmi):
                (root / "logs").mkdir(parents=True)
                (root / "state" / "jobs").mkdir(parents=True)
                for spawn in (lambda: core.Job("engine-update").spawn(["update", "--engine-job"]),
                              lambda: endpoint.spawn_detached([sys.executable, "service"], root)):
                    with mock.patch.object(subprocess, "Popen", side_effect=OSError("breakaway denied")) as popen:
                        spawn()
                        self.assertEqual([c.kwargs["creationflags"] for c in popen.call_args_list], [0x09000200])
                self.assertEqual(wmi.call_count, 2)
                job, service = wmi.call_args_list
                self.assertEqual(job.args[0][-2:], ["update", "--engine-job"])
                self.assertEqual(job.kwargs["env"][core.JOB_ENV], "engine-update")
                self.assertEqual(job.kwargs["stdout"], root / "logs" / "client.log")
                self.assertEqual(service.kwargs["stderr"], root / "logs" / "service-start.log")
                self.assertIsNone(service.kwargs["stdout"])
                record = core.Job("engine-update").read()
                self.assertEqual((record["pid"], record["image"], record["phase"]), (4242, sys.executable, "starting"))
                # the relay started it but its number did not come back: the record waits for the job's own begin()
                wmi.return_value = 0
                with mock.patch.object(subprocess, "Popen", side_effect=OSError("breakaway denied")):
                    core.Job("engine-update").spawn(["update", "--engine-job"])
                record = core.Job("engine-update").read()
                self.assertEqual((record["pid"], record["phase"]), (0, "starting"))
                self.assertNotIn("image", record)
                # WMI refused: started in the job, as before (it may end with the session, but it starts)
                wmi.return_value = None
                with mock.patch.object(subprocess, "Popen", side_effect=[OSError("breakaway denied"), mock.Mock(pid=19)]) as popen:
                    core.Job("engine-update").spawn(["update", "--engine-job"])
                self.assertEqual([c.kwargs["creationflags"] for c in popen.call_args_list], [0x09000200, 0x08000200])
                self.assertEqual(core.Job("engine-update").read()["pid"], 19)

    def test_the_wmi_route_hands_the_relay_a_private_spec_and_reads_back_the_number(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            calls = []

            def powershell(argv, **kwargs):
                calls.append((argv, kwargs))
                line = kwargs["env"]["THEODORE_START_LINE"]
                spec = Path(re.findall(r"\S+\.json", line)[-1].strip('"'))
                self.assertEqual(json.loads(spec.read_text(encoding="utf-8"))["env"], {"A": "é"})
                spec.unlink()                                   # what the relay does
                spec.with_suffix(".pid").write_text("777", encoding="ascii")
                return subprocess.CompletedProcess(argv, 0)

            with (mock.patch.object(os.path, "exists", return_value=True),
                  mock.patch.object(subprocess, "run", side_effect=powershell)):
                pid = core._start_through_wmi(["python", "-I", "client", "update"], cwd=str(work), env={"A": "é"},
                                              stdout=work / "client.log", stderr=work / "client.log", work=work)
            self.assertEqual(pid, 777)
            argv, kwargs = calls[0]
            self.assertTrue(argv[0].lower().endswith("powershell.exe"))
            self.assertIn("ShowWindow=[uint16]0", argv[-1])
            self.assertNotIn("CreateFlags=[uint32]0", argv[-1])                 # WMI answers 21, Invalid Parameter
            self.assertIn("--headless", kwargs["env"]["THEODORE_START_LINE"])     # its console hosted with no window
            self.assertEqual(kwargs["creationflags"], 0x08000000)
            self.assertIn("detached.py", kwargs["env"]["THEODORE_START_LINE"])
            self.assertEqual(list(work.iterdir()), [], "no spec and no answer is left behind")
            # WMI refuses: the spec is taken back and nothing is reported started
            with (mock.patch.object(os.path, "exists", return_value=True),
                  mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 2))):
                self.assertIsNone(core._start_through_wmi(["python"], cwd=str(work), env={}, stdout=None, stderr=None, work=work))
            self.assertEqual(list(work.iterdir()), [])

    def test_the_relay_starts_the_command_hidden_and_deletes_its_spec(self):
        from theodore_client import detached
        with tempfile.TemporaryDirectory() as tmp:
            spec = Path(tmp) / "start-x.json"
            log = Path(tmp) / "client.log"
            spec.write_text(json.dumps({"command": ["python", "job"], "cwd": tmp, "env": {"K": "v"},
                                        "stdout": str(log), "stderr": str(log)}), encoding="utf-8")
            with mock.patch.object(subprocess, "Popen", return_value=mock.Mock(pid=31)) as popen:
                self.assertEqual(detached.main(str(spec)), 0)
            call = popen.call_args
            self.assertEqual(call.args[0], ["python", "job"])
            self.assertEqual(call.kwargs["creationflags"], 0x08000200)
            self.assertEqual((call.kwargs["cwd"], call.kwargs["env"]), (tmp, {"K": "v"}))
            self.assertIs(call.kwargs["stdout"], call.kwargs["stderr"])
            self.assertFalse(spec.exists())
            self.assertEqual((Path(tmp) / "start-x.pid").read_text(encoding="ascii"), "31")

    @unittest.skipUnless(os.name == "nt", "a Windows job object")
    def test_a_job_started_inside_a_kill_on_close_job_outlives_it(self):
        """The real thing: a process in a job that forbids breaking away and kills on close (as Codex starts its MCP
        servers) starts a job with start_hidden, and the job object is closed; the job still finishes."""
        with tempfile.TemporaryDirectory() as tmp:
            done = Path(tmp) / "done.txt"
            client = Path(core.__file__).resolve().parent.parent
            sleeper = Path(tmp) / "sleeper.py"
            sleeper.write_text("import sys, time\ntime.sleep(4)\nopen(sys.argv[1], 'w').write('ok')\n", encoding="utf-8")
            starter = Path(tmp) / "starter.py"
            starter.write_text("import os, sys\nfrom pathlib import Path\nsys.path.insert(0, sys.argv[1])\n"
                               "from theodore_client import core\nassert core._in_job_that_kills_on_close()\n"
                               "print(core.start_hidden([sys.executable, sys.argv[2], sys.argv[3]], cwd=sys.argv[4], env=dict(os.environ),\n"
                               "                        stdout=Path(sys.argv[4]) / 'job.log', stderr=Path(sys.argv[4]) / 'job.log', work=Path(sys.argv[4])))\n", encoding="utf-8")
            inner = [str(starter), str(client), str(sleeper), str(done), tmp]
            # The real interpreter, as Theodore's runtime is: a venv's python.exe is a launcher that puts its child in a
            # job of its own, from which breaking away lands in the test's job instead of leaving it.
            python = getattr(sys, "_base_executable", None) or sys.executable
            outer = ("import ctypes, subprocess, sys\nfrom ctypes import wintypes\n"
                     "k = ctypes.WinDLL('kernel32', use_last_error=True)\n"
                     "class B(ctypes.Structure):\n"
                     "    _fields_ = [('a', ctypes.c_int64), ('b', ctypes.c_int64), ('f', wintypes.DWORD), ('c', ctypes.c_size_t), ('d', ctypes.c_size_t), ('e', wintypes.DWORD), ('g', ctypes.c_size_t), ('h', wintypes.DWORD), ('i', wintypes.DWORD)]\n"
                     "class E(ctypes.Structure):\n"
                     "    _fields_ = [('b', B), ('io', ctypes.c_uint64 * 6), ('m1', ctypes.c_size_t), ('m2', ctypes.c_size_t), ('m3', ctypes.c_size_t), ('m4', ctypes.c_size_t)]\n"
                     "k.CreateJobObjectW.restype = wintypes.HANDLE\n"
                     "job = k.CreateJobObjectW(None, None)\n"
                     "e = E(); e.b.f = 0x2000\n"
                     "assert k.SetInformationJobObject(wintypes.HANDLE(job), 9, ctypes.byref(e), ctypes.sizeof(e))\n"
                     "p = subprocess.Popen([sys.executable, *sys.argv[1:]], creationflags=0x4)\n"
                     "assert k.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(int(p._handle)))\n"
                     "ctypes.WinDLL('ntdll').NtResumeProcess(wintypes.HANDLE(int(p._handle)))\n"
                     "sys.exit(p.wait())\n")
            ran = subprocess.run([python, "-c", outer, *inner], capture_output=True, text=True, timeout=120)
            self.assertEqual(ran.returncode, 0, ran.stderr)
            deadline = time.monotonic() + 30
            while not done.exists() and time.monotonic() < deadline:
                time.sleep(0.2)
            self.assertTrue(done.exists(), f"the job ended with the job object it was started in: {ran.stdout} {ran.stderr} "
                            f"{sorted(p.name for p in Path(tmp).iterdir())} {(Path(tmp) / 'job.log').read_text(errors='replace') if (Path(tmp) / 'job.log').exists() else ''}")
            time.sleep(1)                   # the job's folder is this one: let it end before the folder goes

    def test_a_live_pid_must_match_the_image_and_creation_time_recorded_for_the_job(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(core, "IS_WINDOWS", True):
            job = core.Job.__new__(core.Job)
            job.name, job.path = "engine-update", Path(tmp) / "job.json"
            record = {"pid": 19, "image": sys.executable, "created": 123.5, "started": int(time.time())}
            core.write_json(job.path, record)
            with (mock.patch.object(core, "pid_alive", return_value=True),
                  mock.patch.object(core, "_windows_process_facts") as facts):
                for image, created in (("unrelated.exe", 123.5), (sys.executable, 124.5)):
                    facts.return_value = image, created
                    self.assertFalse(job.alive())
                facts.return_value = sys.executable, 123.5
                self.assertTrue(job.alive())
                core.write_json(job.path, {"pid": 19, "started": record["started"]})
                self.assertFalse(job.alive(), "legacy records cannot prove ownership")

    def test_a_matching_windows_job_without_progress_stops_blocking_updates(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(core, "IS_WINDOWS", True):
            job = core.Job.__new__(core.Job)
            job.name, job.path = "client-update", Path(tmp) / "job.json"
            now = int(time.time())
            record = {"pid": 19, "image": sys.executable, "created": 123.5, "started": now - job.STALE_AFTER_S - 10}
            with (mock.patch.object(core, "pid_alive", return_value=True),
                  mock.patch.object(core, "_windows_process_facts", return_value=(sys.executable, 123.5))):
                core.write_json(job.path, {**record, "updated": now - job.STALE_AFTER_S - 1})
                self.assertFalse(job.alive())
                core.write_json(job.path, {**record, "updated": now - 5})
                self.assertTrue(job.alive(), "a recent heartbeat keeps an older job alive")

    def test_claude_plugin_command_is_hidden_and_has_a_sixty_second_timeout(self):
        with (mock.patch.object(core, "IS_WINDOWS", True),
              mock.patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, b"", b"")) as run):
            self.assertIsNone(host_commands._unregistered(["claude", "plugin", "uninstall", "theodore@theodore"], timeout=60))
        self.assertEqual(run.call_args.kwargs["creationflags"], 0x08000000)
        self.assertEqual(run.call_args.kwargs["timeout"], 60)


def cmd_reads(text: bytes, env: dict) -> list[str]:
    """The script as cmd.exe would see it after percent expansion: decoded in the OEM code page, each %NAME% replaced
    once by its value (cmd never expands the result again)."""
    lines = text.decode("cp437").split("\r\n")
    return [re.sub(r"%(THEODORE_CLEANUP_[A-Z]+)%", lambda m: env[m.group(1)], line) for line in lines]


class WindowsCleanup(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / STRANGE / "AppData" / "Local" / "Theodore"
        (self.root / "bin").mkdir(parents=True)
        env = {"THEODORE_HOME": str(self.root), "TMPDIR": str(self.tmp / STRANGE / "Temp"), "TEMP": str(self.tmp / STRANGE / "Temp")}
        (self.tmp / STRANGE / "Temp").mkdir()
        patches = [mock.patch.dict(os.environ, env), mock.patch.object(core, "_HOME", None),
                   mock.patch.object(tempfile, "tempdir", None)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def run_cleanup(self, probe_code: int = 0, popen_error: bool = False, shims=None):
        calls = []

        def run(command, **kwargs):
            calls.append(("run", command, kwargs))
            return subprocess.CompletedProcess(command, probe_code)

        def popen(command, **kwargs):
            calls.append(("popen", command, kwargs))
            if popen_error and len([c for c in calls if c[0] == "popen"]) == 1:
                raise OSError("job forbids breakaway")
            return mock.Mock()

        ran = []
        with mock.patch.object(commands.subprocess, "run", run), mock.patch.object(commands.subprocess, "Popen", popen), \
                mock.patch.object(host_commands, "_run", lambda command, timeout=0: ran.append(command) or (0, "")):
            result = commands._windows_cleanup(self.root, list(core.OWNED), keep_specimen_record=True, shims=shims)
        return result, calls, ran

    def test_no_path_is_written_into_the_script_and_cmd_finds_every_path_through_variables(self):
        result, calls, _ran = self.run_cleanup()
        self.assertIsNotNone(result)
        script = result.parent / "cleanup.cmd"
        raw = script.read_bytes()
        self.assertTrue(raw.isascii(), "the batch file holds only ASCII")
        for piece in ("Théo", "测试", "&", "50%off", str(self.tmp)):
            self.assertNotIn(piece.encode("utf-8"), raw.replace(b"& rmdir", b"").replace(b"& cd /d", b"").replace(b"2>&1", b""))
        probe, started = calls[0], calls[1]
        self.assertEqual(("run", "popen"), (probe[0], started[0]), "the probe runs first, synchronously, then the cleanup")
        self.assertEqual(probe[2]["creationflags"], 0x08000000)
        self.assertEqual(started[2]["creationflags"], 0x09000200)
        env = started[2]["env"]
        self.assertEqual(str(self.root), env["THEODORE_CLEANUP_ROOT"])
        self.assertEqual(str(script), env["THEODORE_CLEANUP_SCRIPT"])
        self.assertEqual(specimens.registry().name, env["THEODORE_CLEANUP_KEEP"])
        self.assertIs(probe[2]["env"], env)
        seen = cmd_reads(raw, env)
        self.assertIn(f'if not exist "{self.root}\\{commands.UNINSTALL_MARKER}" goto stopped', seen)
        self.assertIn(f'ren "{self.root}\\%~1" "%T%" >nul 2>&1', seen)       # each folder renamed first (0.4.32)
        self.assertIn(f'rmdir /s /q "{self.root}\\%~1" >nul 2>&1', seen)
        self.assertIn(f'if not defined STOP rmdir "{self.root}" >nul 2>&1', seen)
        # Every expanded path sits inside double quotes, so &, ( ) and ^ in it are never cmd syntax.
        for line in raw.decode("ascii").split("\r\n"):
            for m in re.finditer(r"%THEODORE_CLEANUP_[A-Z]+%", line):
                self.assertEqual(1, line[:m.start()].count('"') % 2, line)
            self.assertNotIn("enabledelayedexpansion", line.replace("disabledelayedexpansion", ""))
        # The command lines name no path but cmd.exe's; the script comes from a variable, in a pair cmd keeps.
        for _kind, command, _kw in calls:
            self.assertTrue(command.isascii())
            self.assertIn('/d /v:off /c ""%THEODORE_CLEANUP_SCRIPT%"', command)
        self.assertTrue(probe[1].endswith('" probe"'))
        self.assertTrue((self.root / commands.UNINSTALL_MARKER).exists())

    def test_a_probe_that_does_not_see_the_folder_starts_nothing_and_says_so(self):
        result, calls, _ran = self.run_cleanup(probe_code=3)
        self.assertIsNone(result)
        self.assertEqual(["run"], [c[0] for c in calls], "no cleanup is started")
        self.assertFalse((self.root / commands.UNINSTALL_MARKER).exists())
        self.assertFalse(any(p.name.startswith("theodore-uninstall-") for p in (self.tmp / STRANGE / "Temp").iterdir()))

    def test_the_wmi_way_carries_the_variables_in_an_encoded_command(self):
        system32 = self.tmp / "Windows" / "System32"
        ps = system32 / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        ps.parent.mkdir(parents=True)
        ps.write_text("")
        with mock.patch.dict(os.environ, {"SystemRoot": str(self.tmp / "Windows")}):
            result, calls, ran = self.run_cleanup(popen_error=True)
            launch = os.environ["THEODORE_CLEANUP"]
        self.assertIsNotNone(result)
        self.assertEqual(1, len(ran))
        self.assertIn("ShowWindow=[uint16]0", ran[0][-1])
        self.assertIn("ProcessStartupInformation=$startup", ran[0][-1])
        self.assertTrue(launch.isascii())
        body = base64.b64decode(launch.split("-EncodedCommand ")[1]).decode("utf-16-le")
        values = {k: base64.b64decode(v).decode("utf-8") for k, v in
                  re.findall(r"\$env:(THEODORE_CLEANUP_[A-Z]+) = \[Text\.Encoding\]::UTF8\.GetString\(\[Convert\]::FromBase64String\('([^']*)'\)\)", body)}
        self.assertEqual(str(self.root), values["THEODORE_CLEANUP_ROOT"])
        self.assertEqual(str(result.parent / "cleanup.cmd"), values["THEODORE_CLEANUP_SCRIPT"])
        self.assertTrue(body.isascii(), "no value is written as a literal")

    def test_the_cleanup_fallback_without_breakaway_is_also_hidden(self):
        with mock.patch.dict(os.environ, {"SystemRoot": str(self.tmp / "Windows")}):
            result, calls, _ran = self.run_cleanup(popen_error=True)
        self.assertIsNotNone(result)
        self.assertEqual([kw["creationflags"] for kind, _command, kw in calls if kind == "popen"], [0x09000200, 0x08000200])

    def test_a_shim_path_is_deferred_and_compared_with_its_original_contents(self):
        shim = self.tmp / STRANGE / "theodore.cmd"
        original = f"@echo off\r\nrem {core.SHIM_MARK}\r\n".encode()
        shim.write_bytes(original)
        result, calls, _ran = self.run_cleanup(shims=[shim])
        self.assertEqual(shim.read_bytes(), original)
        self.assertEqual(calls[-1][2]["env"]["THEODORE_CLEANUP_SHIM_0"], str(shim))
        self.assertEqual((result.parent / "shim-0.cmd").read_bytes(), original)
        script = (result.parent / "cleanup.cmd").read_text(encoding="ascii")
        self.assertLess(script.index("ping -n 3"), script.index("fc.exe"))
        self.assertIn('del /f /q "%THEODORE_CLEANUP_SHIM_0%"', script)

    def test_only_the_first_pass_scans_all_windows_processes(self):
        with (mock.patch.object(uninstall, "_theodore_pids", return_value={}) as records,
              mock.patch.object(uninstall, "_processes_in_folder", return_value=[]) as scan):
            self.assertEqual(uninstall._stop_all_theodore_processes(), [])
        scan.assert_called_once_with(self.root)
        self.assertEqual(records.call_count, 2)

    def test_script_names_must_be_plain(self):
        with self.assertRaises(ValueError):
            commands._cleanup_script(["bin&x"], False)


def fake_mklink(seen: list):
    """subprocess.run as mklink /J would act, with a symlink in place of the junction (POSIX can run it too)."""
    def run(command, **kw):
        if "mklink" not in str(command):        # another program (the engine's venv): it succeeds
            return subprocess.CompletedProcess(command, 0, b"", b"")
        seen.append((command, kw["env"]))
        if os.path.isdir(kw["env"]["THEODORE_LINK_TARGET"]):
            os.symlink(kw["env"]["THEODORE_LINK_TARGET"], kw["env"]["THEODORE_LINK"], target_is_directory=True)
    return run


class Junction(unittest.TestCase):
    def test_a_junction_takes_its_paths_through_variables(self):
        tmp = Path(tempfile.mkdtemp()) / STRANGE
        (tmp / "target").mkdir(parents=True)
        seen = []
        with mock.patch.object(core, "IS_WINDOWS", True), mock.patch.object(core.subprocess, "run", fake_mklink(seen)):
            core.link_dir(tmp / "link", tmp / "target")
        command, env = seen[0]
        self.assertTrue(command.isascii(), command)
        self.assertTrue(command.endswith('/d /v:off /c "mklink /J "%THEODORE_LINK%" "%THEODORE_LINK_TARGET%""'))
        self.assertEqual(str(tmp / "link"), env["THEODORE_LINK"])
        self.assertEqual(os.path.realpath(tmp / "target"), env["THEODORE_LINK_TARGET"])

    def test_the_junction_stores_the_real_path_of_a_target_reached_through_a_link(self):
        """The first Windows user (the Claude desktop app, an MSIX package): the runtime's folder was reached through a
        redirect, a junction to the plain path led nowhere. The junction is given the target's final real path."""
        tmp = Path(tempfile.mkdtemp()) / STRANGE
        (tmp / "real" / "runtime" / "node_modules").mkdir(parents=True)
        os.symlink(tmp / "real", tmp / "seen", target_is_directory=True)
        seen = []
        with mock.patch.object(core, "IS_WINDOWS", True), mock.patch.object(core.subprocess, "run", fake_mklink(seen)):
            core.link_dir(tmp / "engine" / "node_modules", tmp / "seen" / "runtime" / "node_modules")
        stored = seen[0][1]["THEODORE_LINK_TARGET"]
        self.assertEqual(os.path.realpath(tmp / "real" / "runtime" / "node_modules"), stored)
        self.assertNotIn(os.sep + "seen" + os.sep, stored)

    def test_a_link_whose_target_is_not_reachable_says_so_with_both_paths(self):
        tmp = Path(tempfile.mkdtemp()) / STRANGE
        tmp.mkdir(parents=True)
        with mock.patch.object(core, "IS_WINDOWS", True), mock.patch.object(core.subprocess, "run", fake_mklink([])):
            with self.assertRaises(core.LinkError) as raised:
                core.link_dir(tmp / "link", tmp / "nowhere")
        message = str(raised.exception)
        self.assertIn(str(tmp / "link"), message)
        self.assertIn(os.path.realpath(tmp / "nowhere"), message)
        self.assertIn("not reachable from here", message)

    def test_an_engine_link_that_leads_nowhere_is_an_engine_error(self):
        """stage_engine records and cleans up an EngineError; the link's error must arrive as one, not as a crash."""
        from theodore_client import install
        tmp = Path(tempfile.mkdtemp())
        with mock.patch.dict(os.environ, {"THEODORE_HOME": str(tmp / "home")}), mock.patch.object(core, "_HOME", None), \
                mock.patch.object(core, "IS_WINDOWS", True), mock.patch.object(core.subprocess, "run", fake_mklink([])):
            with self.assertRaises(install.EngineError) as raised:
                install._prepare_engine(tmp / "engine.partial", "rt")
        self.assertIn("not reachable from here", str(raised.exception))

    @unittest.skipUnless(os.name == "nt", "a real junction")
    def test_a_real_junction_through_a_junction_stores_the_real_path(self):
        tmp = Path(tempfile.mkdtemp())
        (tmp / "real" / "node_modules" / "acorn").mkdir(parents=True)
        (tmp / "real" / "node_modules" / "acorn" / "package.json").write_text("{}")
        core.link_dir(tmp / "seen", tmp / "real")
        core.link_dir(tmp / "engine" / "node_modules", tmp / "seen" / "node_modules")
        stored = os.readlink(tmp / "engine" / "node_modules")
        self.assertEqual(os.path.normcase(os.path.realpath(tmp / "real" / "node_modules")),
                         os.path.normcase(stored.removeprefix("\\\\?\\")))
        self.assertTrue((tmp / "engine" / "node_modules" / "acorn" / "package.json").is_file())
        with self.assertRaises(core.LinkError):
            core.link_dir(tmp / "broken", tmp / "missing")


class SelfTestModules(unittest.TestCase):
    def run_self_test(self, in_runtime: bool) -> str:
        from theodore_client import install
        tmp = Path(tempfile.mkdtemp())
        directory, runtime = tmp / "engine", tmp / "home" / "runtime" / "rt"
        (directory / "skills" / "pptx" / "scripts").mkdir(parents=True)
        (directory / "skills" / "pptx" / "scripts" / "pptx.py").write_text("")
        (directory / "package.json").write_text(json.dumps({"dependencies": {"acorn": "1"}}))
        (directory / "node_modules").mkdir()
        if in_runtime:
            (runtime / "node_modules" / "acorn").mkdir(parents=True)
            (runtime / "node_modules" / "acorn" / "package.json").write_text("{}")
        ok = subprocess.CompletedProcess([], 0, b"", b"")
        with mock.patch.dict(os.environ, {"THEODORE_HOME": str(tmp / "home")}), mock.patch.object(core, "_HOME", None), \
                mock.patch.object(install.subprocess, "run", lambda *a, **k: ok), \
                mock.patch.object(install, "engine_env", lambda d: {}), mock.patch.object(install, "engine_python", lambda d: "py"):
            with self.assertRaises(install.EngineError) as raised:
                install._self_test(directory, "rt")
        return str(raised.exception)

    def test_a_module_the_runtime_lacks(self):
        self.assertEqual("the runtime rt lacks the Node module acorn", self.run_self_test(in_runtime=False))

    def test_a_module_the_runtime_has_but_the_link_does_not_reach(self):
        message = self.run_self_test(in_runtime=True)
        self.assertIn("the engine's link to the runtime rt does not resolve", message)
        self.assertNotIn("lacks", message)


class BatchFiles(unittest.TestCase):
    """CALL doubles every caret, quoted or not, and expands % a second time: a path in a variable goes to CALL as
    %%NAME%% (expanded once, after that), so C:\\Users\\a^b or 50%off stay themselves."""
    FILES = [support.ROOT / "install" / "install.cmd", support.LAUNCHER_DIR / "theodore.cmd"]

    def test_no_call_of_a_path_variable_expanded_before_call(self):
        for path in self.FILES:
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if line.lstrip().lower().startswith("rem "):
                    continue
                self.assertIsNone(re.search(r'\bcall "%[A-Za-z_]+%', line, re.I), f"{path.name}:{n}: {line}")

    def test_install_cmd_registers_before_detached_setup_and_uses_the_client_welcome(self):
        """The same ending serves Codex and the other assistants, including while the job is still downloading."""
        cmd = self.FILES[0].read_text(encoding="ascii")
        self.assertIn("WaitForExit(350000)", cmd)
        register = cmd.index(" hosts register --local ")
        setup = cmd.index(" setup --background ")
        welcome = cmd.index(" welcome %WELCOME_ARG%")
        self.assertLess(register, setup)
        self.assertLess(setup, welcome)
        ending = cmd[setup:welcome]
        asked = cmd.index('set "THEODORE_STATUS_CODES=1"')
        self.assertTrue(register < asked < setup, "the two calls branched on answer a set-up state with its own code")
        self.assertIn(' whoami >nul 2>&1\nset "RC=%ERRORLEVEL%"\nset "THEODORE_STATUS_CODES="\nif not "%RC%"=="0" goto :sign_in_last', ending)
        self.assertIn('if "%RC%"=="0" goto :signed_in', ending)
        self.assertIn('if not "%RC%"=="67" (\n  type "%WORK%\\setup.txt"\n  goto :finish\n)', ending)
        self.assertIn('set "WELCOME_ARG=--downloading"', ending)
        self.assertIn(':signed_in\nif not "%HOSTS_RC%"=="0" goto :hosts_left', ending)
        self.assertNotRegex(cmd, r"SETUP_WAIT|setup --wait|status --wait")
        self.assertNotIn("CODEX_THREAD_ID", cmd[register:welcome])

    def test_the_batch_files_are_ascii(self):
        for path in self.FILES:
            self.assertTrue(path.read_bytes().isascii(), path)


class NoWindowStarts(unittest.TestCase):
    """No start on Windows may open a window. Windows Terminal, where it is the default terminal, shows the console a
    program started by ShellExecute (or by WMI) gets, -WindowStyle Hidden or not (rig, 8 Dec). So a start either
    redirects or shares a console with CreateNoWindow, or is conhost.exe --headless (which hosts its program's
    console with no window); never WindowStyle, Start-Process, "start" or a bare ShellExecute."""
    PLUGIN = support.ROOT / "plugins" / "theodore"
    # The bounded installer child shares the user's console on purpose, so its welcome and statuses show.
    SHARED_CONSOLE = {"install.cmd": 1}

    def files(self):
        found = [support.ROOT / "install" / "install.cmd", support.ROOT / "install" / "proxy-bootstrap.cmd"]
        found += sorted(self.PLUGIN.rglob("*.cmd")) + sorted(self.PLUGIN.rglob("*.ps1.txt"))
        found += sorted((support.ROOT / "install").glob("*.ps1.txt"))
        client = support.ROOT / "client" / "theodore_client"
        found += sorted(client.rglob("*.py")) + sorted(client.rglob("*.ps1.txt"))
        return found

    @staticmethod
    def code(path):
        """The file without its comment lines (rem / :: in batch, # in PowerShell and Python)."""
        kept = []
        for line in path.read_text(encoding="utf-8").splitlines():
            bare = line.strip().lower()
            if path.suffix == ".cmd" and (bare.startswith("rem ") or bare == "rem" or bare.startswith("::")):
                continue
            if path.suffix != ".cmd" and bare.startswith("#"):
                continue
            kept.append(line)
        return "\n".join(kept)

    def test_every_start_opens_no_window(self):
        files = self.files()
        self.assertGreater(len(files), 10)
        for path in files:
            text = self.code(path)
            name = path.name
            for bad in (r"WindowStyle", r"Start-Process", r"\bShellExecute(Ex)?W?\b"):
                self.assertIsNone(re.search(bad, text, re.I | re.M), f"{path}: {bad}")
            if path.suffix == ".cmd":  # cmd's own start command
                self.assertIsNone(re.search(r"(^\s*|[&|(]\s*|\)\s*)@?start(\s|$)", text, re.I | re.M), f"{path}: start")
            for match in re.finditer(r"UseShellExecute\s*=\s*\$true", text, re.I):
                self.assertIn("--headless", text[max(0, match.start() - 600):match.start()], f"{path}: ShellExecute without conhost --headless")
            for match in re.finditer(r"Win32_Process\b.{0,80}Create|process call create", text, re.I | re.S):
                around = text[max(0, match.start() - 1500):match.end() + 300]
                self.assertIn("--headless", around, f"{path}: a WMI start without conhost --headless")
            shared = 0
            for match in re.finditer(r"UseShellExecute\s*=\s*\$false", text, re.I):
                if not re.match(r"[^\n]{0,80}CreateNoWindow\s*=\s*\$true", text[match.end():]):
                    shared += 1
            self.assertEqual(self.SHARED_CONSOLE.get(name, 0) if path.parent.name == "install" else 0, shared,
                             f"{path}: a ProcessStartInfo without CreateNoWindow")
            if path.suffix == ".py":
                self.assertTrue("os.startfile" not in text or name == "account.py", f"{path}: os.startfile")

    def test_a_self_extractor_reads_its_folder_and_starts_hidden(self):
        """PortableGit's self-extractor (a 7z Setup SFX) reads only -o<folder> and -y, and stops reading at the first
        switch it does not know: -gm2 and -nr were never read, and before -o they lost it (0.5.33 to 0.5.36, measured
        on a GitHub Windows runner, 9 Dec 2026). Its progress dialog shows unless it starts with SW_HIDE, which
        CREATE_NO_WINDOW does not give a windowed program. Every call: the folder first, only switches it reads, and
        a hidden STARTUPINFO."""
        found = 0
        for path in sorted((support.ROOT / "client" / "theodore_client").rglob("*.py")):
            text = self.code(path)
            for match in re.finditer(r'\[[^\]\n]*f"-o\{[^\]\n]*\]|\[[^\]\n]*"-y"[^\]\n]*f"-o\{', text):
                found += 1
                self.assertRegex(match.group(0), r'^\[[^,\]]*,\s*f"-o\{', f"{path}: -o after another switch is never read")
                for switch in re.findall(r'(?<!f)"(-[^"]*)"', match.group(0)):
                    self.assertEqual(switch, "-y", f"{path}: {switch} is not read, and ends the extractor's reading")
                call = text[match.end():match.end() + 400].split("\n\n", 1)[0]
                self.assertIn("startupinfo=_hidden_startupinfo()", call, f"{path}: a self-extractor started without SW_HIDE")
        self.assertGreaterEqual(found, 1)

    def test_the_guard_catches_a_hidden_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            sample = Path(tmp) / "x.cmd"
            sample.write_text('rem WindowStyle in a remark is fine\n"%PWSH%" -WindowStyle Hidden -Command "x"\n', encoding="utf-8")
            self.assertIn("WindowStyle", self.code(sample))
            self.assertNotIn("remark", self.code(sample))


class DesktopEntry(unittest.TestCase):
    def entry(self, home: str) -> dict:
        from theodore_client import desktop
        with mock.patch.object(core, "IS_WINDOWS", True), mock.patch.dict(os.environ, {"COMSPEC": "C:\\Windows\\system32\\cmd.exe"}), \
                mock.patch.object(core, "home", lambda: mock.Mock(launcher=lambda: home + "\\bin\\theodore.cmd")):
            return desktop.entry()

    def test_a_plain_path_keeps_the_form_that_works(self):
        value = self.entry("C:\\Users\\Théo Tester\\AppData\\Local\\Theodore")
        self.assertEqual(["/d", "/c", "C:\\Users\\Théo Tester\\AppData\\Local\\Theodore\\bin\\theodore.cmd", "mcp", "--for", "claude-desktop"], value["args"])
        self.assertNotIn("env", value)

    def test_a_path_cmd_would_parse_goes_through_the_env_and_survives_json(self):
        import json
        home = "C:\\Users\\Tom & Jerry (x) 50%off ^a!\\AppData\\Local\\Theodore"
        value = self.entry(home)
        self.assertEqual(["/d", "/v:on", "/c", "!THEODORE_DESKTOP_LAUNCHER!", "mcp", "--for", "claude-desktop"], value["args"])
        for arg in value["args"]:
            self.assertFalse(set(arg) & set(' "&()^%'), arg)       # nothing the app's quoting or cmd's parsing touches
        self.assertEqual(f'"{home}\\bin\\theodore.cmd"', json.loads(json.dumps(value, ensure_ascii=False))["env"]["THEODORE_DESKTOP_LAUNCHER"])


class DesktopAppProcess(unittest.TestCase):
    """W-7: Claude Code's CLI is claude.exe too; only the Claude app's own program files count as the app running."""

    def test_only_the_apps_program_files_count(self):
        from theodore_client import desktop
        for path in (r"C:\Users\Théo Tester\AppData\Local\AnthropicClaude\app-3.6556.2\claude.exe",
                     r"C:\Program Files\WindowsApps\Claude_5.11492.5.0_x64__pzs8sxrjxfjjc\app\claude.exe"):
            self.assertTrue(desktop.is_desktop_app(path), path)
        for path in (r"C:\Users\Théo Tester\.local\bin\claude.exe", r"C:\Users\T\AppData\Roaming\npm\claude.exe",
                     r"C:\Users\T\AppData\Local\AnthropicClaude\Update.exe", r"C:\Users\T\AppData\Local\AnthropicClaude\claude.exe",
                     r"C:\Program Files\WindowsApps\Other_1.0\claude.exe", ""):
            self.assertFalse(desktop.is_desktop_app(path), path)

    def test_the_cli_alone_is_not_the_app_running(self):
        from theodore_client import desktop
        out = ("2026-11-15T13:16:39.0000000Z|C:\\Users\\Théo Tester\\.local\\bin\\claude.exe\r\n"
               "2026-11-15T13:20:00.0000000Z|C:\\Users\\Théo Tester\\AppData\\Local\\AnthropicClaude\\app-3.6556.2\\claude.exe\r\n").encode("utf-8")
        with mock.patch.object(core, "IS_WINDOWS", True), mock.patch.dict(os.environ, {}, clear=False), \
                mock.patch.object(desktop.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, out, b"")):
            os.environ.pop("THEODORE_TEST_CLAUDE_APP_STARTED", None)
            from datetime import datetime
            self.assertEqual(datetime.fromisoformat("2026-11-15T13:20:00+00:00").timestamp(), desktop.app_started_at())
        cli_only = out.split(b"\r\n")[0]
        with mock.patch.object(core, "IS_WINDOWS", True), \
                mock.patch.object(desktop.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, cli_only, b"")):
            self.assertIsNone(desktop.app_started_at())


class LauncherPartialUninstall(unittest.TestCase):
    def test_its_last_line_reads_paths_after_parsing(self):
        text = (support.LAUNCHER_DIR / "theodore.cmd").read_text(encoding="utf-8")
        line = next(l for l in text.splitlines() if l.startswith("(for %%D in (%OWNED_DIRS%) do rmdir"))
        before = text.splitlines()[text.splitlines().index(line) - 2]
        self.assertEqual("setlocal EnableDelayedExpansion", before)
        self.assertNotIn("call echo", line)
        self.assertNotIn("%HOME_DIR%", line)
        self.assertNotIn("%LEFT", line)

    def test_the_cleanup_block_exits_once_after_printing_the_selected_status(self):
        text = (support.LAUNCHER_DIR / "theodore.cmd").read_text(encoding="ascii")
        report = text.split("\n:bare_retry_done\n", 1)[1].split("\n:old_engine_caches\n", 1)[0]
        # cmd /c can return 0 if exit /b skips commands in the same block.
        self.assertEqual(re.findall(r"(?im)^ *exit /b\b.*$", report), ["    exit /b !BARE_RC!"])
        self.assertEqual(report.rstrip().splitlines()[-2:], ["    exit /b !BARE_RC!", ")"])
        self.assertIn('if defined LEFT (\n        set "BARE_RC=75"\n', report)
        self.assertIn('    ) else (\n        set "BARE_RC=0"\n', report)

    def test_the_installer_passes_through_the_launchers_uninstall_status(self):
        text = (support.ROOT / "install" / "install.cmd").read_text(encoding="ascii")
        self.assertIn('call "%%HOME_DIR%%\\bin\\theodore.cmd" uninstall\nexit /b %ERRORLEVEL%\n', text)


class PowerShellInstallLine(unittest.TestCase):
    def test_the_powershell_line_reads_the_installers_utf8(self):
        """W-4: PowerShell 5.1 decodes a program's output in the console's code page (cp437: "Th├⌐o"), in a console
        and in anything PowerShell does with it. The documented line sets UTF-8 first; where no console is attached the
        setting throws and is skipped."""
        page = (support.ROOT / "install" / "install.md").read_text(encoding="utf-8")
        run = next(l for l in page.splitlines() if l.strip().startswith("Windows PowerShell: ")).strip()
        self.assertTrue(run.startswith("Windows PowerShell: try {[Console]::OutputEncoding=[Text.Encoding]::UTF8} catch {}; "), run)
        self.assertIn("{ & $f --code ", run, "the installer runs in the same line, after the UTF-8 setting")


class UninstallRecord(unittest.TestCase):
    def test_a_new_log_on_windows_starts_with_a_utf8_mark_once(self):
        target = Path(tempfile.mkdtemp()) / STRANGE / "Theodore-uninstall.log"
        target.parent.mkdir(parents=True)
        with mock.patch.object(core, "IS_WINDOWS", True), mock.patch.object(core, "_LOG_FILE", target):
            core.log("uninstall: C:\\Users\\Théo Tester\\AppData\\Local\\Theodore")
            core.log("uninstall: ended")
        raw = target.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(1, raw.count(b"\xef\xbb\xbf"))
        self.assertIn("Théo Tester", raw.decode("utf-8-sig"))

    def test_elsewhere_the_log_has_no_mark(self):
        target = Path(tempfile.mkdtemp()) / "x.log"
        with mock.patch.object(core, "IS_WINDOWS", False), mock.patch.object(core, "_LOG_FILE", target):
            core.log("é")
        self.assertFalse(target.read_bytes().startswith(b"\xef\xbb\xbf"))


class ChildText(unittest.TestCase):
    def test_utf8_from_a_child_is_read_as_utf8(self):
        path = "C:\\Users\\Théo Tester\\测试"
        self.assertEqual(path, core.child_text(path.encode("utf-8")))
        self.assertNotIn("Ã", core.child_text("Théo".encode("utf-8")))

    def test_a_code_page_byte_is_still_text(self):
        self.assertTrue(core.child_text("Théo".encode("cp1252")).startswith("Th"))
        self.assertEqual("", core.child_text(None))

    def test_the_engine_writes_utf8(self):
        from theodore_client import install
        self.assertEqual("utf-8", install.engine_env(Path(tempfile.mkdtemp()))["PYTHONIOENCODING"])

    def test_the_self_test_error_names_the_path_as_written(self):
        from theodore_client import install
        directory = Path(tempfile.mkdtemp())
        (directory / "skills" / "pptx" / "scripts").mkdir(parents=True)
        (directory / "skills" / "pptx" / "scripts" / "pptx.py").write_text("")
        message = "[WinError 448] untrusted mount point: 'C:\\\\Users\\\\Théo Tester\\\\x'"
        failed = subprocess.CompletedProcess([], 1, b"", message.encode("utf-8"))
        with mock.patch.object(install.subprocess, "run", lambda *a, **k: failed), \
                mock.patch.object(install, "engine_env", lambda d: {}), mock.patch.object(install, "engine_python", lambda d: "py"):
            with self.assertRaises(install.EngineError) as raised:
                install._self_test(directory, "rt")
        self.assertIn("Théo Tester", str(raised.exception))


if __name__ == "__main__":
    unittest.main()


class CleanupLeavesNoFolder(unittest.TestCase):
    def test_the_script_leaves_its_own_folder_before_removing_it(self):
        """W-12: cmd cannot remove its own current folder, so every uninstall left an empty theodore-uninstall-<random>."""
        lines = commands._cleanup_script(list(core.OWNED), keep_specimen_record=True).split("\r\n")
        last = next(i for i, line in enumerate(lines) if 'rmdir /s /q "%THEODORE_CLEANUP_WORK%"' in line)
        self.assertEqual(lines[last], '(goto) 2>nul & cd /d "%THEODORE_CLEANUP_WORK%\\.." & rmdir /s /q "%THEODORE_CLEANUP_WORK%"',
                         "after (goto), on the same line: the script's setlocal would otherwise put this folder back as current")
        self.assertIn("setlocal", lines[1])
        self.assertLess(lines.index(":end"), last, "on every way out, a stopped cleanup included")


class WindowsShortCommand(unittest.TestCase):
    """Lane PROMPTS: `theodore` in a per-user folder on PATH, for the PowerShell tool and Git Bash alike."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.local = self.tmp / STRANGE / "AppData" / "Local"
        (self.local / "Theodore" / "bin").mkdir(parents=True)
        env = {"LOCALAPPDATA": str(self.local), "USERPROFILE": str(self.tmp / STRANGE), "HOME": str(self.tmp / STRANGE)}
        patches = [mock.patch.dict(os.environ, env), mock.patch.object(core, "IS_WINDOWS", True), mock.patch.object(core, "_HOME", None)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop("THEODORE_HOME", None)

    def test_the_batch_file_names_no_path_and_the_bash_script_runs_the_sh_launcher(self):
        texts = core.shim_texts()
        self.assertEqual(set(texts), {"theodore.cmd", "theodore"}, "PowerShell and cmd find the .cmd (PATHEXT), Git Bash the script")
        batch = texts["theodore.cmd"]
        self.assertTrue(batch.isascii(), "cmd reads a batch file in the OEM code page: no é in it")
        # The home by the one rule, from the variables (WINHOME): %USERPROFILE%\.theodore, else an earlier installation in
        # %LOCALAPPDATA%\Theodore, THEODORE_HOME first.
        self.assertIn('set "THEODORE_SHIM_HOME=%USERPROFILE%\\.theodore"\r\n', batch)
        self.assertIn('if not exist "%USERPROFILE%\\.theodore\\bin\\launcher.json" if exist "%LOCALAPPDATA%\\Theodore\\bin\\launcher.json" '
                      'set "THEODORE_SHIM_HOME=%LOCALAPPDATA%\\Theodore"\r\n', batch)
        self.assertIn('if defined THEODORE_HOME set "THEODORE_SHIM_HOME=%THEODORE_HOME%"\r\n', batch)
        self.assertTrue(batch.endswith('"%THEODORE_SHIM_HOME%\\bin\\theodore.cmd" %*\r\n'), batch)
        self.assertNotIn(STRANGE, batch, "no path baked in")
        self.assertIn('h=$(cygpath -u "$USERPROFILE" 2>/dev/null)/.theodore\n', texts["theodore"])
        self.assertIn('[ ! -f "$h/bin/launcher.json" ] && [ -f "$o/bin/launcher.json" ] && h=$o\n', texts["theodore"])
        self.assertEqual(batch.lower().count("call "), 1, "no CALL of a program: it doubles carets and expands % again")
        self.assertIn(" else call exit /b %%ERRORLEVEL%%\r\n", batch, "the one CALL: cmd's exit code is the client's")
        self.assertIn('exec sh "$b/theodore" "$@"', texts["theodore"], "Git Bash: the sh launcher, which carries every argument exactly")
        self.assertTrue(texts["theodore"].startswith("#!/bin/sh\n"))
        # 0.4.34: straight to the client's python.exe by cmd's own reads of the folder's records, else the launcher.
        lines = batch.split("\r\n")
        self.assertIn('if exist "%THEODORE_SHIM_HOME%\\runtime\\current.txt" set /p THEODORE_SHIM_RT=<"%THEODORE_SHIM_HOME%\\runtime\\current.txt"', lines)
        self.assertIn('if exist "%THEODORE_SHIM_HOME%\\client\\current.txt" set /p THEODORE_SHIM_CV=<"%THEODORE_SHIM_HOME%\\client\\current.txt"', lines)
        run = next(line for line in lines if line.startswith('"%THEODORE_SHIM_HOME%\\runtime\\%THEODORE_SHIM_RT%\\python\\python.exe" -I '))
        self.assertTrue(run.endswith(core.RUN_LINE_TAIL), "the launcher's own end of the run line")
        # 0.5.1: by its main file with -S (no site, no runpy), and only a client that has its own hot path; a client from
        # before 0.5.1 starts by its folder only, which the launcher does.
        self.assertTrue(run.startswith('"%THEODORE_SHIM_HOME%\\runtime\\%THEODORE_SHIM_RT%\\python\\python.exe" -I -S '
                                       '"%THEODORE_SHIM_HOME%\\client\\%THEODORE_SHIM_CV%\\__main__.py" %*'), run[:160])
        guard = 'if not exist "%THEODORE_SHIM_HOME%\\client\\%THEODORE_SHIM_CV%\\theodore_client\\hot.py" goto :launcher'
        self.assertLess(lines.index(guard), lines.index(run))
        self.assertEqual(lines[lines.index(run) + 1:], [":launcher", '"%THEODORE_SHIM_HOME%\\bin\\theodore.cmd" %*', ""],
                         "nothing after the run line but the launcher's label: the file may be rewritten while the client runs")
        for program in ("findstr", "cygpath", "powershell", "where "):
            self.assertNotIn(program, batch.lower())

    def test_the_git_bash_short_command_bakes_the_folder_and_keeps_the_rule_after(self):
        with mock.patch.object(core, "_msys_path", lambda path: "/c/Users/T/.theodore"):
            text = core.shim_texts()["theodore"]
        hot, rest = text.split('h=$(cygpath -u "$USERPROFILE" 2>/dev/null)/.theodore\n', 1)
        self.assertNotIn("cygpath", hot, "the hot path starts no program before the client")
        self.assertIn(f"w={core._sh_quote(str(core.home().root))} h='/c/Users/T/.theodore'\n", hot)
        self.assertIn('    exec "$h/runtime/$r/python/python.exe" -I -S "$w\\\\client\\\\$c\\\\__main__.py" "$@"\n', hot,
                      "the client gets Windows paths; exec: no forked copy of the shell waits beside it")
        self.assertLess(hot.index("shopt -s execfail"), hot.index("exec "), "a refused start falls through to the launcher, which says so")
        self.assertLess(hot.index('[ -f "$h/client/$c/theodore_client/hot.py" ]'), hot.index("exec "),
                        "only a client that has its own hot path starts by its main file; the launcher starts any other")
        self.assertIn('exec sh "$b/theodore" "$@"', rest)
        self.assertEqual((core._msys_path("C:\\Users\\Théo\\.theodore"), core._msys_path("\\\\srv\\share\\x"), core._msys_path("rel")),
                         ("/c/Users/Théo/.theodore", None, None))

    def test_the_launchers_run_line_ends_as_the_short_commands(self):
        from theodore_client import cli
        for skill in ("pptx", "deck-design"):
            lines = (Path(support.PLUGIN) / "skills" / skill / "scripts" / "theodore.cmd").read_bytes().decode("utf-8").split("\r\n")
            run = next(line for line in lines[lines.index(":run_client"):] if line.startswith('"%PY%" -I "%HOME_DIR%\\client\\%CV%" %*'))
            self.assertTrue(run.endswith(core.RUN_LINE_TAIL), skill)
            hot = next(line for line in lines if line.startswith('"%PY%" -I -S "%HOME_DIR%\\client\\%CV%\\__main__.py" %*'))
            self.assertTrue(hot.endswith(core.RUN_LINE_TAIL), skill)
            self.assertLess(lines.index(hot), lines.index(":hot_miss"), "the hot path's own run line, before anything else")
        self.assertTrue(core.RUN_LINE_TAIL.startswith(" " + cli.LAUNCHER_TAIL))

    def test_the_written_batch_file_is_recognised_as_theodores(self):
        """WINDOWS's recount: read as text, the batch file's CRLF became LF, so it never matched what Theodore writes:
        no short-name rules, and every text kept the long path."""
        texts = core.shim_texts()
        folder = self.tmp / STRANGE / ".local" / "bin"
        for name, text in texts.items():
            core.write_atomic(folder / name, text, 0o755)
        self.assertTrue(all(core.shim_matches(folder / n, t) for n, t in texts.items()))
        with mock.patch.object(host_commands, "_host_record", lambda: {"shim": {"files": [str(folder / n) for n in texts]}}):
            self.assertTrue(commands._shim_written(), "its rules are written")
        for found in ("theodore.cmd", "theodore.CMD"):       # PATHEXT's spelling, as Windows' which() gives it
            if not (folder / found).exists():                # a case-sensitive disk (Linux): Windows opens either spelling
                core.write_atomic(folder / found, texts[found.lower()], 0o755)
            with mock.patch.dict(os.environ, {"PATH": str(folder)}), mock.patch.object(core.shutil, "which", lambda n, f=found: str(folder / f)):
                core.shim_reset()
                self.assertEqual(core.quoted_launcher(), "theodore", f"and the texts name it ({found})")
                core.shim_reset()

    def test_a_home_elsewhere_gets_no_short_command_on_windows(self):
        with mock.patch.dict(os.environ, {"THEODORE_HOME": str(self.tmp / "elsewhere")}), mock.patch.object(core, "_HOME", None):
            self.assertIsNone(core.shim_texts(), "no path is written into a batch file")
        new = self.tmp / STRANGE / ".theodore"
        with mock.patch.dict(os.environ, {"THEODORE_HOME": str(new)}), mock.patch.object(core, "_HOME", None):
            self.assertIsNotNone(core.shim_texts(), "the launchers always set THEODORE_HOME: the default folder named so still gets it")
        with mock.patch.dict(os.environ, {"THEODORE_HOME": str(self.local / "Theodore")}), mock.patch.object(core, "_HOME", None):
            self.assertIsNone(core.shim_texts(), "the earlier folder without an installation: the short command would find another")
        (self.local / "Theodore" / "bin" / "launcher.json").write_text("{}")
        with mock.patch.dict(os.environ, {"THEODORE_HOME": str(self.local / "Theodore")}), mock.patch.object(core, "_HOME", None):
            self.assertIsNotNone(core.shim_texts(), "an installation by 0.4.14 or earlier, which the rule finds: it gets it too")
        (new / "bin").mkdir(parents=True)
        (new / "bin" / "launcher.json").write_text("{}")
        with mock.patch.dict(os.environ, {"THEODORE_HOME": str(self.local / "Theodore")}), mock.patch.object(core, "_HOME", None):
            self.assertIsNone(core.shim_texts(), "both hold one: the short command finds the new one, so the old one gets none")

    def test_the_folders_it_may_use_and_only_on_path(self):
        candidates = core.shim_dir_candidates()
        self.assertEqual(candidates, [self.tmp / STRANGE / ".local" / "bin", self.local / "Microsoft" / "WindowsApps"])
        with mock.patch.dict(os.environ, {"PATH": os.pathsep.join([str(self.local / "Microsoft" / "WindowsApps"), "/usr/bin"])}):
            self.assertEqual(core.shim_dir(), self.local / "Microsoft" / "WindowsApps", "a stock Windows: WindowsApps is on PATH")
        with mock.patch.dict(os.environ, {"PATH": "/usr/bin"}):
            self.assertIsNone(core.shim_dir(), "never a folder that is not on PATH")

    def test_powershell_rules_for_the_launcher_the_skill_launchers_and_the_short_command(self):
        launcher = str(core.home().launcher())
        script = self.tmp / "cache" / "skills" / "pptx" / "scripts" / "theodore.cmd"
        with mock.patch.object(host_commands, "_claude_skill_launchers", lambda: [script]), \
                mock.patch.object(host_commands, "_render_cache_dirs", lambda: []), \
                mock.patch.object(commands.specimens, "cache_root", lambda: self.local / "Theodore" / "Cache" / "specimens"), \
                mock.patch.object(host_commands, "_shim_written", lambda: True):
            rules = commands._permission_rules()
        for rule in (f"PowerShell({launcher} *)", f'PowerShell(& "{launcher}" *)', f'PowerShell(& "{script}" *)',
                     "PowerShell(theodore *)", "PowerShell(& theodore *)", "Bash(theodore *)", "Edit(//**/.theodore/workspaces/**)"):
            self.assertIn(rule, rules)
        self.assertFalse([r for r in rules if r in ("PowerShell", "PowerShell(*)", "PowerShell(& *)", "Bash(*)")], "nothing broader")
        with mock.patch.object(host_commands, "_claude_skill_launchers", lambda: []), mock.patch.object(host_commands, "_render_cache_dirs", lambda: []), \
                mock.patch.object(commands.specimens, "cache_root", lambda: self.local / "Theodore" / "Cache" / "specimens"), \
                mock.patch.object(host_commands, "_shim_written", lambda: False):
            rules = commands._permission_rules()
        self.assertFalse([r for r in rules if "(theodore " in r or "(& theodore " in r], "no rule for the name without the command")


class WindowsHomeRule(unittest.TestCase):
    """WINHOME: Theodore's folder on Windows is %USERPROFILE%\\.theodore, which an MSIX app (the Claude desktop app) does not
    redirect; an installation by 0.4.14 or earlier in %LOCALAPPDATA%\\Theodore keeps working where it is."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.profile = self.tmp / STRANGE
        self.local = self.profile / "AppData" / "Local"
        self.new, self.old = self.profile / ".theodore", self.local / "Theodore"
        env = {"LOCALAPPDATA": str(self.local), "USERPROFILE": str(self.profile), "HOME": str(self.profile)}
        patches = [mock.patch.dict(os.environ, env), mock.patch.object(core, "IS_WINDOWS", True), mock.patch.object(core, "_HOME", None)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop("THEODORE_HOME", None)

    def installed(self, home: Path) -> None:
        (home / "bin").mkdir(parents=True, exist_ok=True)
        (home / "bin" / "launcher.json").write_text('{\n  "launcher_generation": 13\n}\n')

    def home(self) -> Path:
        core._HOME = None
        return core.home().root

    def test_the_rule_in_its_four_cases(self):
        self.assertEqual(self.home(), self.new, "neither holds an installation: a new one goes to %USERPROFILE%\\.theodore")
        self.old.mkdir(parents=True)                # the engine's caches live under it (Theodore\\Cache): not an installation
        (self.old / "Cache").mkdir()
        self.assertEqual(self.home(), self.new)
        self.installed(self.old)
        self.assertEqual(self.home(), self.old, "only the earlier one holds an installation: it keeps working where it is")
        self.installed(self.new)
        self.assertEqual(self.home(), self.new, "the new one holds an installation: it wins")
        with mock.patch.dict(os.environ, {"THEODORE_HOME": str(self.tmp / "chosen")}):
            self.assertEqual(self.home(), self.tmp / "chosen", "THEODORE_HOME first, always")

    def test_what_is_written_for_others_names_the_resolved_home(self):
        self.installed(self.new)
        launcher = self.new / "bin" / "theodore.cmd"
        self.assertEqual(core.home().launcher(), launcher)
        self.assertEqual(core.full_launcher(), f'"{launcher}"')
        with mock.patch.object(core, "shim_active", lambda: False):
            self.assertEqual(core.quoted_launcher(), f'"{launcher}"')
        with mock.patch.object(host_commands, "_claude_skill_launchers", lambda: []), mock.patch.object(host_commands, "_render_cache_dirs", lambda: []), \
                mock.patch.object(commands.specimens, "cache_root", lambda: self.local / "Theodore" / "Cache" / "specimens"), \
                mock.patch.object(host_commands, "_shim_written", lambda: True), \
                mock.patch.object(host_commands, "_claude_read_rule", lambda folder: f"Read({folder})"):
            rules = commands._permission_rules()
        for rule in (f"Bash({launcher} *)", f'Bash("{launcher}" *)', f"PowerShell({launcher} *)", f'PowerShell(& "{launcher}" *)',
                     f"Read({self.new})"):
            self.assertIn(rule, rules)
        self.assertFalse([r for r in rules if str(self.old / "bin") in r], "nothing names the earlier folder's launcher")
        from theodore_client import routing
        with mock.patch.object(core, "shim_active", lambda: False):
            self.assertIn(f'run "{launcher}" uninstall', routing.sentence())
        from theodore_client import desktop
        self.assertEqual(desktop.entry()["env"]["THEODORE_DESKTOP_LAUNCHER"], f'"{launcher}"', "the Claude app's entry runs it")

    def test_an_earlier_installation_keeps_its_folder_for_everything_it_writes(self):
        self.installed(self.old)
        launcher = self.old / "bin" / "theodore.cmd"
        self.assertEqual(core.home().launcher(), launcher)
        self.assertIsNotNone(core.shim_texts(), "its short command, which finds it by the same rule")
        with mock.patch.object(core, "shim_active", lambda: False):
            self.assertEqual(core.quoted_launcher(), f'"{launcher}"')
        self.assertNotIn(self.local, core.uninstall_log().parents, "the uninstall's record is a temporary file, not beside the folder")

    def test_the_rule_is_the_same_text_in_every_launcher_and_the_installer(self):
        """The batch rule is three lines, literally the same in both skill launchers and install.cmd; the sh launcher's
        Git Bash branch and the short command read the same two places in the same order."""
        rule = ['set "HOME_DIR=%USERPROFILE%\\.theodore"',
                'if not exist "%USERPROFILE%\\.theodore\\bin\\launcher.json" if exist "%LOCALAPPDATA%\\Theodore\\bin\\launcher.json" set "HOME_DIR=%LOCALAPPDATA%\\Theodore"',
                'if defined THEODORE_HOME set "HOME_DIR=%THEODORE_HOME%"']
        root = Path(support.PLUGIN).parents[1]
        for path in (Path(support.PLUGIN) / "skills" / "pptx" / "scripts" / "theodore.cmd",
                     Path(support.PLUGIN) / "skills" / "deck-design" / "scripts" / "theodore.cmd", root / "install" / "install.cmd"):
            raw = path.read_bytes()
            self.assertNotIn(b"\n", raw.replace(b"\r\n", b""), f"{path}: batch files need CRLF")
            lines = raw.decode("utf-8").split("\r\n")
            start = lines.index(rule[0])
            self.assertEqual(lines[start:start + 3], rule, path)
            self.assertFalse([l for l in lines if l.startswith('set "HOME_DIR=%LOCALAPPDATA%')], path)
        sh = (Path(support.PLUGIN) / "skills" / "pptx" / "scripts" / "theodore").read_text(encoding="utf-8")
        self.assertIn('wh_new="${USERPROFILE:-}\\\\.theodore" wh_old="${LOCALAPPDATA:-}\\\\Theodore"', sh)
        self.assertNotIn("${LOCALAPPDATA:-}\\\\Theodore}", sh, "no copy of the earlier default is left")
        self.assertEqual(sh.count("$(win_home)"), 2, "the session-start hook and the Git Bash branch")


class StableLauncherRefresh(unittest.TestCase):
    """WINHOME: an update brings <home>\\bin's stable launcher up to a newer launcher of the plugin (Windows files)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.home = self.tmp / STRANGE / ".theodore"
        patches = [mock.patch.dict(os.environ, {"THEODORE_HOME": str(self.home)}), mock.patch.object(core, "IS_WINDOWS", True),
                   mock.patch.object(core, "_HOME", None)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def launcher(self, folder: Path, generation: int, api: str = "https://api.example.test") -> dict:
        folder.mkdir(parents=True, exist_ok=True)
        files = {"theodore.cmd": f"@echo off\r\nrem generation {generation}\r\n".encode(), "theodore": f"#!/bin/sh\n# {generation}\n".encode(),
                 "launcher.json": f'{{\r\n  "launcher_generation": {generation},\r\n  "api_base": "{api}"\r\n}}\r\n'.encode()}
        for name, data in files.items():
            (folder / name).write_bytes(data)
        return files

    def test_a_newer_generation_replaces_all_three_files_byte_for_byte(self):
        self.launcher(self.home / "bin", 12)
        plugin = self.tmp / "plugin" / "skills" / "pptx" / "scripts"
        files = self.launcher(plugin, 13)
        self.assertEqual(core.refresh_stable_launcher([plugin]), "stable launcher: generation 12 -> 13")
        for name, data in files.items():
            self.assertEqual((self.home / "bin" / name).read_bytes(), data, f"{name}: CRLF kept")
        self.assertEqual([p.name for p in (self.home / "bin").iterdir() if p.name.endswith(".tmp")], [], "no half-written file left")

    def test_an_equal_or_older_one_or_another_services_is_left_alone(self):
        stable = self.launcher(self.home / "bin", 13)
        for generation, api in ((13, "https://api.example.test"), (12, "https://api.example.test"), (14, "https://api.elsewhere.test")):
            plugin = self.tmp / f"plugin-{generation}"
            self.launcher(plugin, generation, api)
            self.assertIsNone(core.refresh_stable_launcher([plugin]), generation)
        for name, data in stable.items():
            self.assertEqual((self.home / "bin" / name).read_bytes(), data)

    def test_no_stable_launcher_yet_is_not_made_here(self):
        plugin = self.tmp / "plugin"
        self.launcher(plugin, 13)
        self.assertIsNone(core.refresh_stable_launcher([plugin]))
        self.assertFalse((self.home / "bin").exists(), "the launcher makes the first stable copy itself")


class CodexServerOnWindows(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "mcp.json"

    def test_the_sh_entry_becomes_the_batch_command(self):
        published = json.loads((Path(support.PLUGIN) / "mcp.json").read_text())
        self.path.write_text(json.dumps(published))
        commands._codex_mcp_for_windows(self.path)
        entry = json.loads(self.path.read_text())["mcpServers"]["theodore"]
        self.assertEqual(entry["command"], "./scripts/theodore.cmd", "the plugin's command: the front, else the launcher")
        self.assertEqual(entry["args"], ["mcp", "--for", "codex"])
        self.assertEqual(entry["type"], "stdio")
        self.assertTrue((Path(support.PLUGIN) / "scripts" / "theodore.cmd").is_file())
        # A plugin from before the front: its launcher, the form lane WINDOWS saw Codex start.
        published["mcpServers"]["theodore"]["args"] = ["./skills/pptx/scripts/theodore", "mcp", "--for", "codex"]
        self.path.write_text(json.dumps(published))
        commands._codex_mcp_for_windows(self.path)
        entry = json.loads(self.path.read_text())["mcpServers"]["theodore"]
        self.assertEqual(entry["command"], "./skills/pptx/scripts/theodore.cmd")
        self.assertTrue((Path(support.PLUGIN) / "skills" / "pptx" / "scripts" / "theodore.cmd").is_file())

    def test_any_other_entry_is_left_as_it_is(self):
        other = {"mcpServers": {"theodore": {"type": "stdio", "command": "node", "args": ["x"]}}}
        self.path.write_text(json.dumps(other))
        commands._codex_mcp_for_windows(self.path)
        self.assertEqual(json.loads(self.path.read_text()), other)
        self.path.write_text("not json")
        commands._codex_mcp_for_windows(self.path)
        self.assertEqual(self.path.read_text(), "not json")


class GitBashBeingFetched(unittest.TestCase):
    def test_a_running_portablegit_download_is_said_with_how_far(self):
        """W-9: doctor told the person to install Git for Windows while Theodore's own PortableGit was downloading."""
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"THEODORE_HOME": tmp}), mock.patch.object(core, "_HOME", None):
            self.assertIsNone(commands._git_fetching())
            job = commands.Job("git")
            job.begin("git")
            job.progress("downloading", 40)
            self.assertEqual(commands._git_fetching(), "downloading, 40%")
            job.finish()
            self.assertIsNone(commands._git_fetching())


class InstallCmdRateLimit(unittest.TestCase):
    """W-16 in install.cmd (its run is on Windows CI): the 429 rate_limited answer is told apart from a wrong code, and
    the wait is the 7th space-separated word of the service's body, as for /f "tokens=7" reads it."""

    def test_the_branch_and_the_word_it_reads(self):
        text = (Path(support.ROOT) / "install" / "install.cmd").read_text(encoding="ascii")
        pattern = '\\"code\\"[ \t]*:[ \t]*\\"rate_limited\\"'
        self.assertIn(r'if "%HTTP%"=="429" "%SYS32%\findstr.exe" /r '
                      f'/c:"{pattern}" <"%ANSWER%" >nul 2>&1 && call :rate_wait', text)
        self.assertIn('if "%HTTP%"=="429" if not defined RATE_WAIT goto :code_filter', text)
        self.assertIn('for /f "usebackq tokens=7 delims= " %%S in ("%ANSWER%")', text)
        self.assertIn("echo THEODORE RETRY: Theodore is installed, but this computer is not signed in: there have been too many log-ins", text)
        body = json.dumps({"error": {"code": "rate_limited", "message": "Too many requests. Try again in 1500 seconds.",
                                     "request_id": "r"}}, separators=(",", ":"))
        self.assertEqual(body.split(" ")[6], "1500", "the service's JSON body, as the batch file splits it")


class InstallCmdComputerLimit(unittest.TestCase):
    """W-17 in install.cmd (its run is on Windows CI): the 409 computer_limit answer is kept for the client's last status
    (no sign-in link), and no answer or a 5xx is never called a code that was not accepted. As install.sh."""

    def test_the_branches(self):
        text = (Path(support.ROOT) / "install" / "install.cmd").read_text(encoding="ascii")
        pattern = '\\"reason\\"[ \t]*:[ \t]*\\"computer_limit\\"'
        self.assertIn(r'if "%HTTP%"=="409" "%SYS32%\findstr.exe" /r '
                      f'/c:"{pattern}" <"%ANSWER%" >nul 2>&1 && '
                      r'move /y "%ANSWER%" "%WORK%\activation.refused" >nul 2>&1 && set "LIMIT_REFUSED=%WORK%\activation.refused"', text)
        self.assertIn('if "%HTTP%"=="409" if not defined LIMIT_REFUSED goto :code_filter', text)
        self.assertIn(":sign_in_last\nif defined LIMIT_REFUSED goto :limit_last\n", text)
        ending = text.split("\n:limit_last\n", 1)[1].split("\nrem ===", 1)[0]
        self.assertIn(r'"%PY%" -I "%HOME_DIR%\client\%CV%" login --refused "%LIMIT_REFUSED%"', ending)
        self.assertIn('set "RC=%ERRORLEVEL%"\ngoto :finish', ending)
        self.assertNotIn("login --start", ending)
        self.assertIn('set "LIMIT_REFUSED="', text)
        self.assertIn('if "%HTTP%"=="000" if "%CRC%"=="7" goto :code_unreachable', text)
        self.assertIn('if "%HTTP:~0,1%"=="5" goto :code_service_failed', text)
        for label in ("code_unreachable", "code_service_failed"):
            branch = text.split(f"\n:{label}\n", 1)[1].split("\n:", 1)[0]
            self.assertIn("the one-time code was not used", branch)
            self.assertTrue(branch.endswith("\ngoto :stage1"), branch)
        sh = (Path(support.ROOT) / "install" / "install.sh").read_text(encoding="utf-8")
        self.assertIn("theodore login --refused \"$LIMIT_REFUSED\"", sh)


@unittest.skipUnless(os.name == "nt", "requires Windows cmd.exe and findstr.exe")
class InstallCmdRefusalResponses(unittest.TestCase):
    def test_the_saved_refusal_reaches_the_client_through_a_quoted_path(self):
        text = (support.ROOT / "install" / "install.cmd").read_text(encoding="ascii")
        branch = text.split("\n:limit_last\n", 1)[1].split("\nrem ===", 1)[0]
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            work = home / "work 50%off"
            work.mkdir()
            refusal = work / "activation.refused"
            refusal.write_text('{"error":"test-refusal"}', encoding="ascii")
            client = home / "client" / "test"
            client.mkdir(parents=True)
            (client / "__main__.py").write_text(
                'import json, sys\nfrom pathlib import Path\n'
                'assert sys.argv[1:3] == ["login", "--refused"]\n'
                'assert len(sys.argv) == 4 and json.loads(Path(sys.argv[3]).read_text())["error"] == "test-refusal"\n'
                'raise SystemExit(70)\n', encoding="ascii",
            )
            script = home / "refusal.cmd"
            script.write_text('@echo off\nsetlocal DisableDelayedExpansion\n' + branch + '\n:finish\nexit /b %RC%\n',
                              encoding="ascii", newline="\r\n")
            result = subprocess.run(support.cmd_command(str(script)), capture_output=True, text=True, timeout=10,
                                    env={**os.environ, "PY": sys.executable, "HOME_DIR": folder, "CV": "test",
                                         "LIMIT_REFUSED": str(refusal)})
            self.assertEqual(result.returncode, 70, result.stdout + result.stderr)

    def test_service_error_fields_in_an_unterminated_response(self):
        text = (support.ROOT / "install" / "install.cmd").read_text(encoding="ascii")
        branches = text[text.index("\n:code_refused\n"):text.index("\n:no_safe_folder\n")]
        helpers = text[text.index("\n:activation_object\n"):text.index("\n:remove_specimens\n")]
        script = (
            '@echo off\nsetlocal EnableExtensions DisableDelayedExpansion\n'
            'set "SYS32=%SystemRoot%\\System32"\nset "RATE_WAIT="\nset "LIMIT_REFUSED="\n'
            'call :activation_object "%ANSWER%"\nif errorlevel 1 exit /b 3\n'
            + branches + '\n\n:stage1\nexit /b 0\n'
            ':code_filter\nexit /b 2\n' + helpers
        )
        cases = (
            ("429", {"code": "rate_limited", "message": "Too many requests. Try again in 1500 seconds."}, 0),
            ("429", {"code": "other", "message": "rate_limited"}, 2),
            ("409", {"code": "conflict", "details": {"reason": "computer_limit"}}, 0),
            ("409", {"code": "conflict", "details": {"reason": "other"}, "message": "computer_limit"}, 2),
        )
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            batch = work / "refusal.cmd"
            batch.write_text(script, encoding="ascii", newline="\r\n")
            for http, error, expected in cases:
                with self.subTest(http=http, error=error), tempfile.TemporaryDirectory(dir=work) as safe:
                    answer = Path(safe) / "activation.answer"
                    body = json.dumps({"error": error}, separators=(",", ":")).encode("ascii")
                    answer.write_bytes(body)
                    saved = work / "activation.refused"
                    saved.unlink(missing_ok=True)
                    result = subprocess.run(support.cmd_command(str(batch)), capture_output=True, text=True, timeout=10,
                                            env={**os.environ, "HTTP": http, "ANSWER": str(answer), "SAFE": safe, "WORK": folder})
                    self.assertEqual(expected, result.returncode, result.stdout + result.stderr)
                    if http == "429" and expected == 0:
                        self.assertIn("25 minutes", result.stdout)
                    if http == "409" and expected == 0:
                        self.assertIn("this account already has its maximum number of computers logged in", result.stdout)
                        self.assertEqual(body, saved.read_bytes())
                    else:
                        self.assertFalse(saved.exists())



@unittest.skipUnless(os.name == "nt", "runs cmd.exe on the real batch files")
class AccentedFolders(unittest.TestCase):
    r"""findstr and tar.exe convert a file name they are given to the console's OEM code page and open that: a letter
    outside it is lost (Arabic or Polish with code page 437; è Ü ï on the CI pool's runner), so the file cannot be
    opened and a test on it reads as "no match". On 5 Dec 2026, set-up under an Arabic profile name stopped at the
    one-time code with a false WEB_FILTER (and, past that, at Python's archive with a false DISK), and the env-proxy
    challenge under C:\Tèst Ünï fell through to curl exit 56. The batch files now give findstr and tar each file on
    stdin, which cmd opens by its Unicode name. Real cmd.exe, with TEMP, TMP, LOCALAPPDATA and APPDATA in such a folder
    (PYTHONUTF8 for the Python stand-ins, whose own files then carry any name)."""

    NAMES = ("Tèst Ünï", "اختبار ł")

    @contextlib.contextmanager
    def accented(self, name: str):
        with tempfile.TemporaryDirectory() as base:
            root = Path(base) / name
            env = {"TEMP": root / "Temp", "TMP": root / "Temp", "LOCALAPPDATA": root / "Local", "APPDATA": root / "Roaming"}
            for folder in env.values():
                folder.mkdir(parents=True, exist_ok=True)
            with mock.patch.dict(os.environ, {"PYTHONUTF8": "1", **{key: str(value) for key, value in env.items()}}):
                yield root

    def run_cmd(self, root: Path, script: str, **env: str) -> subprocess.CompletedProcess:
        batch = root / "Temp" / "case.cmd"
        batch.write_text(script, encoding="ascii", newline="\r\n")
        return subprocess.run(support.cmd_command(str(batch)), capture_output=True, text=True, timeout=30,
                              env={**os.environ, **env})

    def test_installer_prints_the_arabic_launcher_path_as_utf8(self):
        text = (support.ROOT / "install" / "install.cmd").read_text(encoding="ascii")
        output_labels = text[text.index("\n:print_stable_launcher\n"):]
        script = (
            '@echo off\nsetlocal EnableExtensions DisableDelayedExpansion\n'
            'chcp 437 >nul || exit /b 1\n'
            'set "SYS32=%SystemRoot%\\System32"\n'
            'set "T=%USERPROFILE%\\.theodore\\bin\\theodore.cmd"\n'
            'call :print_stable_launcher\nexit /b\n' + output_labels
        )
        with self.accented("اختبار ł") as root:
            batch = root / "Temp" / "launcher-output.cmd"
            batch.write_text(script, encoding="ascii", newline="\r\n")
            result = subprocess.run(support.cmd_command(str(batch)), capture_output=True, timeout=30,
                                    creationflags=subprocess.CREATE_NEW_CONSOLE, cwd=root,
                                    env={**os.environ, "USERPROFILE": str(root)})
            self.assertEqual(0, result.returncode, result.stderr)
            launcher = root / ".theodore" / "bin" / "theodore.cmd"
            self.assertEqual(f'theodore-install: the stable launcher is "{launcher}"\r\n'.encode("utf-8"),
                             result.stdout)

    def test_env_proxy_challenge_with_negotiate_and_ntlm(self):
        from tests.test_proxy_review import WindowsFirstHop
        for name in self.NAMES:
            for source in (support.ROOT / "install" / "install.cmd", support.LAUNCHER_DIR / "theodore.cmd"):
                for mode in ("negotiate", "ntlm"):
                    with self.subTest(folder=name, source=source.name, mode=mode), self.accented(name) as root:
                        work = root / "Temp" / "review"
                        work.mkdir()
                        WindowsFirstHop.run_batch(self, source, mode, work)

    def test_installer_reads_the_activation_answer(self):
        text = (support.ROOT / "install" / "install.cmd").read_text(encoding="ascii")
        start = text.rindex("\n", 0, text.index('/c:"application/json$"')) + 1
        checks = text[start:text.index('move /y "%ANSWER%" "%HOME_DIR%\\state\\activation.pending"')]
        helpers = text[text.index("\n:activation_object\n"):text.index("\n:remove_specimens\n")]
        script = ('@echo off\nsetlocal EnableExtensions DisableDelayedExpansion\nset "SYS32=%SystemRoot%\\System32"\n'
                  + checks + 'exit /b 0\n:code_filter\nexit /b 2\n:code_refused\nexit /b 4\n' + helpers)
        answer = {"installation_id": "i-1", "installation_secret": "s-1", "entitlement_token": "t-1"}
        for name in self.NAMES:
            with self.subTest(folder=name), self.accented(name) as root:
                work = root / "Local" / "work"
                work.mkdir()
                (work / "http.txt").write_bytes(b"200 0.1\r\napplication/json\r\n\r\n")   # curl -w, as :curl_host writes it
                (work / "activation.answer").write_bytes(json.dumps(answer).encode("ascii"))  # no line end, as served
                result = self.run_cmd(root, script, HTTP="200", WORK=str(work), ANSWER=str(work / "activation.answer"))
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)
                self.assertEqual("", result.stdout + result.stderr)

    def test_installer_unpacks_python_and_the_client(self):
        import io
        import tarfile
        text = (support.ROOT / "install" / "install.cmd").read_text(encoding="ascii")
        start = text.index('mkdir "%WORK%\\py" 2>nul\n')
        unpack = text[start:text.index("if errorlevel 1 goto :not_writable\n", start)] + "if errorlevel 1 goto :not_writable\n"
        helper = text[text.index("\n:untar\n"):text.index("\n:activation_object\n")] if "\n:untar\n" in text else ""
        script = ('@echo off\nsetlocal EnableExtensions DisableDelayedExpansion\nset "SYS32=%SystemRoot%\\System32"\n'
                  'set "TAR=%SYS32%\\tar.exe"\nset "RT_DIR=%WORK%\\rt"\n' + unpack
                  + 'exit /b 0\n:not_writable\nexit /b 2\n' + helper)
        for name in self.NAMES:
            with self.subTest(folder=name), self.accented(name) as root:
                work = root / "Local" / "work"
                work.mkdir()
                data = io.BytesIO()
                with tarfile.open(fileobj=data, mode="w:gz") as archive:
                    body = b"python stand-in"
                    entry = tarfile.TarInfo("python/python.exe")
                    entry.size = len(body)
                    archive.addfile(entry, io.BytesIO(body))
                (work / "python.tar.gz").write_bytes(data.getvalue())
                result = self.run_cmd(root, script, WORK=str(work))
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)
                self.assertEqual(b"python stand-in", (work / "py" / "python" / "python.exe").read_bytes())

    def test_launcher_reads_its_keys_and_service(self):
        text = (support.LAUNCHER_DIR / "theodore.cmd").read_text(encoding="ascii")
        keys = [line for line in text.splitlines() if "manifest_key_[0-9]*_" in line and line.endswith("goto :no_keys")]
        self.assertEqual(2, len(keys))
        jget = text[text.index("\n:jget\n"):]
        jget = jget[:jget.index("\nexit /b 0\n", jget.index("if not defined JV exit /b 0") + 1) + len("\nexit /b 0\n")]
        script = ('@echo off\nsetlocal EnableExtensions DisableDelayedExpansion\nset "SYS32=%SystemRoot%\\System32"\n'
                  + "\n".join(keys) + '\ncall :jget api_base "%CONF%"\necho API=%JV%\nexit /b 0\n:no_keys\nexit /b 2\n' + jget)
        conf = '{\n  "api_base": "https://api.example.test",\n  "manifest_key_1_kid": "k1",\n  "manifest_key_1_x": "x1"\n}'
        for name in self.NAMES:
            with self.subTest(folder=name), self.accented(name) as root:
                (root / "Roaming" / "launcher.json").write_text(conf, encoding="ascii")
                result = self.run_cmd(root, script, CONF=str(root / "Roaming" / "launcher.json"))
                self.assertEqual(0, result.returncode, result.stdout + result.stderr)
                self.assertEqual("API=https://api.example.test", result.stdout.strip(), result.stderr)

# theodore.cmd's two lines that start the client: the hot path's (by its main file, 0.5.1) and :run_client's (by its folder).
RUN_LINES = ('"%PY%" -I -S "%HOME_DIR%\\client\\%CV%\\__main__.py" %* ', '"%PY%" -I "%HOME_DIR%\\client\\%CV%" %* ')


class CutCommandLine(unittest.TestCase):
    """cmd ends a command line at its first line feed: an argument of several lines leaves a quote open, and the rest of
    theodore.cmd's run line arrives inside the client's last argument. The client knows that text and runs nothing."""

    def test_the_marker_is_the_text_after_the_arguments_on_the_launchers_run_line(self):
        from theodore_client import cli
        for folder in ("pptx", "deck-design"):
            text = (support.PLUGIN / "skills" / folder / "scripts" / "theodore.cmd").read_text(encoding="ascii")
            runs = [line for line in text.splitlines() if line.startswith(RUN_LINES)]
            self.assertEqual(2, len(runs), f"{folder}: the hot path at the top and :run_client")
            for run in runs:
                self.assertTrue(run.split(" %* ", 1)[1].startswith(cli.LAUNCHER_TAIL), run[:160])

    def test_the_run_line_is_followed_by_the_end_of_the_batch(self):
        lines = (support.LAUNCHER_DIR / "theodore.cmd").read_text(encoding="ascii").splitlines()
        runs = [i for i, line in enumerate(lines) if line.startswith(RUN_LINES)]
        self.assertEqual([lines[i].startswith(RUN_LINES[0]) for i in runs], [True, False], "the hot path at the top, and :run_client")
        for run in runs:
            self.assertEqual("call exit /b %%ERRORLEVEL%%", lines[run + 1], "a cut run line falls through only to the end of the batch")
        self.assertLess(lines.index(":mcp_not_ready"), runs[1], "no label follows the run line where a fall-through would reach it")

    def test_the_hot_path_is_the_files_first_lines_and_calls_nothing(self):
        """cmd reads a batch file again for every line, and looks for a label through the whole file: the launcher's
        hot path (a call and a goto before the client) took 78 ms over cmd's own 19 on a 4-core test machine. So it is
        the first lines, with no call, no goto taken and no program before the client; and it starts by its main file
        only a client that has its own hot path (a client from before 0.5.1 cannot start so: :run_client's line)."""
        lines = (support.LAUNCHER_DIR / "theodore.cmd").read_text(encoding="ascii").splitlines()
        run = next(i for i, line in enumerate(lines) if line.startswith(RUN_LINES[0]))
        self.assertEqual(lines[run + 2], ":hot_miss")
        self.assertLess(run, 26, "no line added before the client without a reason")
        before = lines[:run]
        self.assertEqual([line for line in before if line.startswith(":")], [], "no label before the client")
        self.assertEqual({line.rsplit("goto ", 1)[1] for line in before if "goto " in line}, {":hot_miss"})
        text = "\n".join(before).lower()
        for word in ("call ", "findstr", "for /f", "|"):
            self.assertNotIn(word, text, f"{word!r} on the hot path")
        self.assertLessEqual(sum(line.startswith("rem ") for line in before), 1, "a comment line is a read of the file too")
        self.assertIn('if not exist "%HOME_DIR%\\client\\%CV%\\theodore_client\\hot.py" goto :hot_miss', before)
        for word in ("session-start", "uninstall", "__bootstrap"):
            self.assertTrue(any(f'"%~1"=="{word}" goto :hot_miss' in line for line in before), word)

    def test_an_argument_holding_the_marker_is_refused_on_every_platform(self):
        from theodore_client import cli
        argv = ["report", "--kind", "bug", "--title", "t t t", "--details", "first line " + cli.LAUNCHER_TAIL + ": Theodore's Python"]
        status = cli.cut_command_line(argv)
        self.assertEqual("USAGE", status.name)
        self.assertIn("--details-file", status.next_step)
        self.assertIsNone(cli.cut_command_line(["report", "--details", "an ordinary & line (with brackets)"]))
