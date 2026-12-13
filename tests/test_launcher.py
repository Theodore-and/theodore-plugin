"""The launcher's decision tree, branch by branch, with exact exit codes. Runs `theodore` (sh) on macOS and
Linux and `theodore.cmd` on Windows against the fake API; the home and plugin paths contain spaces on purpose."""

from __future__ import annotations

import time
import json
import os
import socket
import shutil
import subprocess
import stat
import sys
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # also when run as tests.<module>
from support import wall_bound, populate_work, keep_on_failure, cmd_command, RUNTIME_ID, IS_WINDOWS, ROOT, FakeApi, Sandbox, engine_zip, fake_runtime_parts, pack_zip, status_lines


def closed_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class LauncherCase(unittest.TestCase):
    def setUp(self):
        self.api = FakeApi().start()
        self.addCleanup(self.api.stop)
        self.api.publish_runtime(RUNTIME_ID, fake_runtime_parts())
        self.api.publish_engine("1.0.0-rc.3", engine_zip("1.0.0-rc.3"))
        for pack in ("icons", "flags", "backgrounds", "maps"):
            self.api.publish_pack(pack, "1.0.0", pack_zip(pack, "1.0.0"))
        self.box = Sandbox(self.api)
        self.addCleanup(self.box.close)
        keep_on_failure(self)               # THEODORE_TEST_KEEP_FAILED (CI on Windows): the jobs' records of a failed test

    def run_launcher(self, *args, **kwargs):
        return self.box.run_launcher(*args, **kwargs)

    def assertStatus(self, result, name, code):
        first, nxt, tell = status_lines(result.stdout)
        self.assertEqual(result.returncode, code, f"{result.stdout}\n{result.stderr}")
        self.assertTrue(first.startswith(f"THEODORE {name}: "), first)
        self.assertEqual(len([l for l in result.stdout.splitlines() if l.strip()]), 3, f"exactly three lines:\n{result.stdout}")
        return first, nxt, tell

    def python_key(self) -> str:
        machine = os.uname().machine if hasattr(os, "uname") else "AMD64"
        arch = "arm64" if machine in ("arm64", "aarch64") else "x64"
        system = {"darwin": "darwin", "win32": "win32"}.get(sys.platform, "linux")
        return f"stage1_python_{system}_{arch}"


class FirstRun(LauncherCase):
    def what_the_jobs_left(self) -> str:
        """The job records and the end of the home's logs. On the Windows machine with seven suites side by side the
        background stage ended without its .ready file twice (2026-11-18, 2026-11-19) and nothing said why."""
        parts = []
        jobs, logs = self.box.home / "state" / "jobs", self.box.home / "logs"
        for path in sorted(jobs.glob("*.json")) if jobs.exists() else []:
            parts.append(f"{path.name}: {path.read_text(encoding='utf-8', errors='replace')[:600]}")
        for path in sorted(logs.rglob("*")) if logs.exists() else []:
            if path.is_file():
                parts.append(f"{path.name}: ...{path.read_text(encoding='utf-8', errors='replace')[-1500:]}")
        return "\n".join(parts) or "(no job record and no log in this home)"

    def test_first_run_bootstraps_copies_itself_and_runs_the_client(self):
        result = self.run_launcher("version")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("theodore client", result.stdout)
        stable = self.box.home / "bin"
        source = self.box.launcher.parent
        for name in ("theodore", "theodore.cmd", "launcher.json"):
            self.assertEqual((stable / name).read_bytes(), (source / name).read_bytes(), name)
        if not IS_WINDOWS:
            self.assertTrue(os.access(stable / "theodore", os.X_OK))
        self.assertEqual((self.box.home / "runtime" / "current.txt").read_text().strip(), RUNTIME_ID)
        import build_client
        self.assertEqual((self.box.home / "client" / "current.txt").read_text().strip(), build_client.client_version())
        # 600 s as the hook's own first-run test: on the Windows machine, seven suites side by side, stage 2 was still
        # unpacking after the default 240 s once (2026-11-18). A job that ends returns at once.
        # The background stage may not have begun when the launcher returns: on the loaded Windows machine wait_jobs
        # then saw no job, returned at once, and the .ready file was not there yet (2026-11-18, twice on 2026-11-19;
        # the log it left was empty). So wait for the file itself first, then for the job to end.
        ready = self.box.home / "runtime" / RUNTIME_ID / ".ready"
        deadline = time.monotonic() + 600
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(1)
        self.box.wait_jobs(600)
        self.assertTrue(ready.exists(), "stage 2 ran in the background\n" + self.what_the_jobs_left())
        self.assertEqual(sorted(p.name for p in (self.box.home / "staging").iterdir()), [])
        self.assertFalse((self.box.home / "state" / "bootstrap" / "pid").exists())

    def test_whole_first_use_through_the_launcher(self):
        self.api.issue_activation_code("ABCD-1234")
        self.assertStatus(self.run_launcher("login", "--code", "ABCD-1234"), "OK", 0)
        # As the stage-2 test above: on a loaded Windows machine the background stage may not have begun when the
        # launcher returns, so wait_jobs saw no job and the guide met "still setting up (unpacking wheels, 49%)"
        # (2026-12-02). Wait for the runtime's .ready file first, then for the job to end.
        ready = self.box.home / "runtime" / RUNTIME_ID / ".ready"
        deadline = time.monotonic() + 600
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(1)
        self.box.wait_jobs(600)
        guide = self.run_launcher("guide", "pptx")
        self.assertEqual(guide.returncode, 0, guide.stdout + guide.stderr)
        self.assertTrue(guide.stdout.startswith("=== THEODORE pptx 1.0.0-rc.3 (beta), part 1/1 ==="))
        self.assertIn(f'"{self.box.home / "bin" / ("theodore.cmd" if IS_WINDOWS else "theodore")}" pptx <verb>', guide.stdout)
        self.assertEqual(self.run_launcher("pptx", "exit", "7").returncode, 7, "engine exit codes pass through")
        self.assertEqual(self.run_launcher("pptx", "exit", "0").returncode, 0)
        other = self.box.plugin / "skills" / "deck-design" / "scripts" / self.box.launcher.name
        design = self.run_launcher("guide", "deck-design", launcher=other)
        self.assertEqual(design.returncode, 0, design.stdout + design.stderr)
        self.assertIn("=== END theodore deck-design SKILL.md", design.stdout)
        stable = self.box.home / "bin" / self.box.launcher.name
        self.assertEqual(self.run_launcher("pptx", "exit", "5", launcher=stable).returncode, 5, "the stable copy works on its own")
        self.assertStatus(self.run_launcher("nonsense"), "USAGE", 64)

    def test_slow_bootstrap_reports_progress_and_next_step(self):
        python = next(p for p in self.api.runtime["parts"] if p["part"] == "python")
        with self.api.hold_downloads(python["url"].split("/dl/", 1)[1]):
            result = self.run_launcher("guide", "pptx", env={"THEODORE_BOOTSTRAP_WAIT": "1"})
            first, nxt, tell = self.assertStatus(result, "SETUP_IN_PROGRESS", 0)
            self.assertRegex(first, r"the first part is at \d+% \(")
            self.assertEqual(nxt, "NEXT: run the same command again in 20 seconds. Do not use another slide tool meanwhile.")
            self.assertIn("first time", tell)
            again = self.run_launcher("guide", "pptx", env={"THEODORE_BOOTSTRAP_WAIT": "1"})      # the job is still running: no second one
            self.assertStatus(again, "SETUP_IN_PROGRESS", 0)
            asked = self.run_launcher("guide", "pptx", env={"THEODORE_BOOTSTRAP_WAIT": "1", "THEODORE_STATUS_CODES": "1"})
            self.assertStatus(asked, "SETUP_IN_PROGRESS", 67)
            self.assertEqual((self.box.home / "logs" / "bootstrap.log").read_text().count("\n"), 0, "one quiet job")
            import time
            downloads = lambda: len([r for r in self.api.requests if r["path"].startswith("/dl/runtime/")])
            deadline = time.monotonic() + 90                  # a loaded machine may start the job's download late
            while downloads() == 0 and time.monotonic() < deadline:
                time.sleep(0.5)
            self.assertEqual(downloads(), 1, "one download, not two")
        self.box.wait_jobs()
        self.assertEqual(self.run_launcher("version").returncode, 0)
        self.box.wait_jobs()

    def test_the_claude_apps_plugin_server_waits_for_the_first_part_on_a_slow_link(self):
        """First use from the Claude app's chat (lane chat, 28 Nov): the app starts a Claude account's plugin server on
        the computer with no CLAUDE_CODE_ENTRYPOINT and gives it 120 s; nothing else sets Theodore up there. With the
        runtime's first part taking longer than Claude Code's 20 s, the server still answers initialize, once the
        first part is there, in the same start (before: SETUP_IN_PROGRESS on stderr and exit 1 at 20 s)."""
        import subprocess
        self.api.dl_delay = 12.0                        # the first part's downloads take about 25 s in all
        command = cmd_command(str(self.box.launcher), "mcp") if IS_WINDOWS else ["/bin/sh", str(self.box.launcher), "mcp"]
        env = {k: v for k, v in self.box.env.items() if k not in ("CLAUDE_CODE_ENTRYPOINT", "THEODORE_BOOTSTRAP_WAIT")}
        env["THEODORE_FIRST_START"] = "0"           # the path before the first-start responder (test_first_start: the responder)
        proc = subprocess.Popen(command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                cwd=str(self.box.tmp))
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        started = time.monotonic()
        proc.stdin.write(b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18",'
                         b'"capabilities":{},"clientInfo":{"name":"local-agent-mode-plugin:theodore:theodore","version":"7"}}}\n')
        proc.stdin.flush()
        line = proc.stdout.readline()
        waited = time.monotonic() - started
        if not line:
            proc.wait(timeout=30)
            self.fail(f"no answer: exit {proc.returncode}, stderr {proc.stderr.read()[-600:]!r}")
        answer = json.loads(line)
        self.assertEqual(answer["id"], 1)
        self.assertEqual(answer["result"]["serverInfo"]["name"], "theodore")
        self.assertGreater(waited, 20, "the first part outlasted Claude Code's 20 s, so this start would have ended")
        proc.stdin.close()
        proc.wait(timeout=30)
        self.api.dl_delay = 0
        self.box.wait_jobs()

    @unittest.skipIf(IS_WINDOWS, "on Windows a running job is known by its open lock file; the slow-bootstrap test covers it")
    def test_a_running_job_is_not_started_twice_and_shows_percent(self):
        boot = self.box.home / "state" / "bootstrap"
        boot.mkdir(parents=True)
        (boot / "pid").write_text(str(os.getpid()))          # a live process stands in for the job
        (boot / "phase").write_text("download")
        staging = self.box.home / "staging"
        staging.mkdir()
        config = json.loads((self.box.launcher.parent / "launcher.json").read_text())
        size = config[self.python_key() + "_size"]
        (staging / "stage1-python.tar.gz").write_bytes(b"x" * (size // 4))
        result = self.run_launcher("guide", "pptx")
        first, _n, _t = self.assertStatus(result, "SETUP_IN_PROGRESS", 0)
        self.assertIn("the first part is at 2", first)        # a quarter: 24% or 25%
        self.assertFalse((self.box.home / "logs" / "bootstrap.log").exists(), "no second job was started")
        (boot / "pid").unlink()

    def test_engine_arguments_with_spaces_and_quotes_arrive_intact(self):
        self.api.issue_activation_code("ABCD-1234")
        self.run_launcher("login", "--code", "ABCD-1234")
        self.box.wait_jobs()
        self.run_launcher("guide", "pptx")
        out = self.run_launcher("pptx", "echo", "two words", "it's", 'say "hi"' if not IS_WINDOWS else "plain", "a&b")
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertEqual(json.loads(out.stdout)["args"], ["two words", "it's", 'say "hi"' if not IS_WINDOWS else "plain", "a&b"])


@unittest.skipUnless(IS_WINDOWS, "Windows shells")
class WindowsShells(LauncherCase):
    def _run(self, command):
        import subprocess
        return subprocess.run(command, env=self.box.env, capture_output=True, text=True, timeout=600, stdin=subprocess.DEVNULL, cwd=str(self.box.tmp))

    def setUp(self):
        super().setUp()
        self.assertEqual(self.run_launcher("version").returncode, 0)            # bootstrap once through cmd
        self.box.wait_jobs(600)
        self.cmd_path = str(self.box.launcher)

    def test_powershell_call_operator_and_exit_code(self):
        for policy in ("Bypass", "AllSigned"):                                  # a .cmd is not subject to the execution policy
            done = self._run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", policy, "-Command",
                              f"& '{self.cmd_path}' frobnicate; exit $LASTEXITCODE"])
            self.assertEqual(done.returncode, 64, f"{policy}: {done.stdout}{done.stderr}")
            self.assertIn("THEODORE USAGE: ", done.stdout)

    def test_git_bash_through_the_sh_launcher(self):
        import shutil
        bash = shutil.which("bash")
        if not bash:
            self.skipTest("Git Bash is not installed")
        sh_path = str(self.box.launcher.with_name("theodore")).replace("\\", "/")
        done = self._run([bash, "-c", f'sh "{sh_path}" frobnicate "two words"'])
        self.assertEqual(done.returncode, 64, done.stdout + done.stderr)
        self.assertIn("THEODORE USAGE: ", done.stdout)
        # Embedded quotes and shell metacharacters arrive intact: Git Bash starts the client itself once set up.
        tricky = 'say "hi" & echo pwned | x > y'
        done = self._run([bash, "-c", f"sh \"{sh_path}\" guide '{tricky}'"])
        self.assertEqual(done.returncode, 64, done.stdout + done.stderr)
        self.assertIn(f"unknown skill '{tricky}'", done.stdout)
        self.assertNotIn("pwned", done.stdout.replace(tricky, ""))
        self.assertFalse((self.box.tmp / "y").exists(), "no redirection happened")

    def test_without_powershell_the_job_still_inherits_no_output_handle(self):
        """The fallback starter (WMI) must not hand the job our output pipe: the call returns at once with a status
        while the download goes on, instead of waiting for the download to end."""
        import shutil
        import subprocess
        import time
        if not (Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "wbem" / "WMIC.exe").exists():
            self.skipTest("WMIC is not installed on this Windows")
        fresh = Sandbox(self.api, home_name="fresh home")
        self.addCleanup(fresh.close)
        import ctypes
        fresh.home.mkdir()
        def short(path):
            buffer = ctypes.create_unicode_buffer(1024)
            ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, 1024)
            return buffer.value
        if " " in short(fresh.home) or " " in short(fresh.launcher):
            self.skipTest("this volume makes no 8.3 short names; the WMI starter then falls back to start /b")
        self.api.dl_delay = 30.0
        self.addCleanup(setattr, self.api, "dl_delay", 0.0)
        started = time.monotonic()
        result = fresh.run_launcher("version", env={"THEODORE_TEST_STARTER": "wmic", "THEODORE_BOOTSTRAP_WAIT": "2"}, timeout=120)
        # wall_bound: 1.5 times on hosted CI runners only (THEODORE_CI_HOSTED=1), where this took 26.6 s on 7 Dec
        self.assertLess(time.monotonic() - started, wall_bound(25), "the caller did not wait for the download")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.api.dl_delay = 0.0
        fresh.wait_jobs(120)

    def test_with_no_way_to_detach_setup_runs_in_the_foreground_and_says_so(self):
        fresh = Sandbox(self.api, home_name="foreground home")
        self.addCleanup(fresh.close)
        result = fresh.run_launcher("version", env={"THEODORE_TEST_STARTER": "none"}, timeout=900)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(result.stdout.startswith("theodore: no background job can be started"), result.stdout)
        self.assertIn("theodore client", result.stdout)
        fresh.wait_jobs(300)

    def test_inbox_tools_are_present(self):
        import shutil
        for tool in ("curl.exe", "tar.exe", "certutil.exe", "findstr.exe"):
            self.assertIsNotNone(shutil.which(tool), tool)


class SeveralLines(LauncherCase):
    """Text of more than one line in an argument. cmd ends a command line at its first line feed, which left a quote open
    in theodore.cmd's run line: its exit went into the argument and the launcher fell into the next label and ran the
    command again every two seconds (the first Windows user's report arrived ten times). sh passes "$@" intact."""

    def setUp(self):
        super().setUp()
        self.box.seed_installed_runtime()
        self.assertEqual(self.run_launcher("version").returncode, 0)
        self.box.wait_jobs()

    @unittest.skipUnless(IS_WINDOWS, "cmd cuts a command line at a line feed")
    def test_a_cut_command_line_is_refused_once_and_the_launcher_returns(self):
        started = time.monotonic()
        result = self.run_launcher("report", "--dry-run", "--kind", "bug", "--title", "render failed", "--details",
                                   "first line\nsecond line", timeout=90)
        self.assertLess(time.monotonic() - started, 30, "the launcher returns at once")
        first, nxt, _t = self.assertStatus(result, "USAGE", 64)          # exactly three lines: the client ran once
        self.assertIn("first line break", first)
        self.assertIn("--details-file", nxt)
        self.assertNotIn("runtime is installed", result.stdout + result.stderr)

    @unittest.skipIf(IS_WINDOWS, "the sh launcher")
    def test_sh_passes_an_argument_of_several_lines_intact(self):
        result = self.run_launcher("report", "--dry-run", "--kind", "bug", "--title", "render failed", "--details", "first line\nsecond line")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual("first line second line", json.loads(result.stdout)["details"]["message"])

    def test_details_of_several_lines_from_a_file_through_the_launcher(self):
        path = self.box.tmp / "details.txt"
        path.write_bytes("first line\r\nsecond line & (third) 50% \u00e9\r\n".encode("utf-8"))
        result = self.run_launcher("report", "--dry-run", "--kind", "bug", "--title", "render failed", "--details-file", str(path))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual("first line second line & (third) 50% \u00e9", json.loads(result.stdout)["details"]["message"])


class Failures(LauncherCase):
    def keychain_clock(self, started: Path) -> tuple[dict, Path]:
        """Run the launcher's watchdog without waiting out its real 10 s and 2 s delays."""
        clock = self.box.tmp / "clock"
        clock.mkdir()
        calls = clock / "calls"
        script = clock / "sleep"
        script.write_text(
            "#!/bin/sh\n"
            f'exec "{sys.executable}" -I -c \'\n'
            "import os, sys, time\n"
            "from pathlib import Path\n"
            "delay, started, calls = sys.argv[1:]\n"
            "if delay not in (\"10\", \"2\"):\n"
            "    os.execv(\"/bin/sleep\", [\"sleep\", delay])\n"
            "end = time.monotonic() + 10\n"
            "while not Path(started).exists() and time.monotonic() < end:\n"
            "    time.sleep(0.02)\n"
            "with open(calls, \"a\") as out:\n"
            "    print(delay, file=out)\n"
            f'\' "$1" "{started}" "{calls}"\n',
            encoding="utf-8")
        script.chmod(0o755)
        return {"PATH": f"{clock}{os.pathsep}{self.box.env['PATH']}"}, calls

    def test_a_filter_page_for_stage_one_is_not_a_checksum_failure(self):
        self.api.cf_ray = False
        python = next(p for p in self.api.runtime["parts"] if p["part"] == "python")
        key = python["url"].split("/dl/", 1)[1]
        self.api.files[key] = b" \t \r\n<!doctype html>private block text"
        first, next_step, tell = self.assertStatus(self.run_launcher("guide", "pptx"), "SETUP_FAILED", 68)
        self.assertIn("cause WEB_FILTER", first)
        self.assertIn("theodoreand.ai/connect", tell)
        self.assertNotIn("/install/network", tell)
        self.assertIn("/install/network", next_step)
        self.assertNotIn("private block text", tell)

    def test_wrong_checksum_is_hash_mismatch_and_clears_for_a_retry(self):
        self.box.write_launcher_json(**{self.python_key() + "_sha256": "0" * 64})
        first, nxt, _t = self.assertStatus(self.run_launcher("guide", "pptx"), "SETUP_FAILED", 68)
        self.assertIn("cause HASH_MISMATCH", first)
        self.assertIn("support@theodoreand.ai", nxt)
        self.assertFalse((self.box.home / "runtime" / RUNTIME_ID / "python").exists())
        self.assertEqual(sorted(p.name for p in (self.box.home / "staging").iterdir()), [], "the bad download is deleted")
        self.box.write_launcher_json()
        for name in ("launcher.json",):                       # the stable copy holds the bad pin: same generation, so refresh it
            (self.box.home / "bin" / name).write_bytes((self.box.launcher.parent / name).read_bytes())
        self.assertEqual(self.run_launcher("version").returncode, 0, "the next run retries")
        self.box.wait_jobs()

    def test_client_checksum_is_checked_too(self):
        self.box.write_launcher_json(stage1_client_sha256="0" * 64)
        first, _n, _t = self.assertStatus(self.run_launcher("guide", "pptx"), "SETUP_FAILED", 68)
        self.assertIn("cause HASH_MISMATCH", first)
        self.assertFalse((self.box.home / "client" / "current.txt").exists())

    def test_unreachable_download_host_is_network(self):
        dead = f"http://127.0.0.1:{closed_port()}/python.tar.gz"
        self.box.write_launcher_json(**{self.python_key() + "_url": dead})
        first, nxt, tell = self.assertStatus(self.run_launcher("guide", "pptx"), "SETUP_FAILED", 68)
        self.assertIn("cause NETWORK", first)
        self.assertIn("internet connection", nxt)
        self.assertIn("internet connection", tell)

    def test_tls_failure_is_tls_intercept(self):
        url = self.api.base.replace("http://", "https://") + "/dl/python.tar.gz"     # TLS to a plain-HTTP port
        self.box.write_launcher_json(**{self.python_key() + "_url": url})
        first, nxt, _t = self.assertStatus(self.run_launcher("guide", "pptx"), "SETUP_FAILED", 68)
        self.assertIn("cause TLS_INTERCEPT", first)
        self.assertEqual(nxt, "NEXT: tell the user the message below, word for word; nothing else is needed from them now.")

    def test_a_redirect_is_not_followed(self):
        python = next(p for p in self.api.runtime["parts"] if p["part"] == "python")
        key = python["url"].split("/dl/", 1)[1]
        self.api.files["elsewhere/python.tar.gz"] = self.api.files[key]
        self.api.dl_redirect[key] = self.api.base.replace("127.0.0.1", "localhost") + "/dl/elsewhere/python.tar.gz"
        first, _n, _t = self.assertStatus(self.run_launcher("guide", "pptx"), "SETUP_FAILED", 68)
        self.assertIn("redirect", first)
        self.assertNotIn("/dl/elsewhere/python.tar.gz", [r["path"] for r in self.api.requests])
        self.assertFalse((self.box.home / "runtime" / RUNTIME_ID / "python").exists())

    def test_proxy_authentication_is_proxy_auth(self):
        python = next(p for p in self.api.runtime["parts"] if p["part"] == "python")
        key = python["url"].split("/dl/", 1)[1]
        self.api.dl_status[key] = 407
        result = self.run_launcher("guide", "pptx")
        first, nxt, tell = self.assertStatus(result, "SETUP_FAILED", 68)
        self.assertIn("cause PROXY_AUTH", first)
        self.assertIn("word for word", nxt)
        self.assertIn("407", tell)

    @unittest.skipIf(IS_WINDOWS or os.geteuid() == 0, "needs POSIX permissions and a non-root user")
    def test_home_not_writable_is_disk(self):
        locked = self.box.tmp / "locked"
        locked.mkdir()
        locked.chmod(0o555)
        self.addCleanup(lambda: locked.chmod(0o755))
        result = self.run_launcher("guide", "pptx", env={"THEODORE_HOME": str(locked / "theodore")})
        first, nxt, _t = self.assertStatus(result, "SETUP_FAILED", 68)
        self.assertIn("cause DISK", first)
        self.assertIn("THEODORE_HOME", nxt)

    @unittest.skipIf(IS_WINDOWS, "uname is replaced on PATH")
    def test_unsupported_platform(self):
        fake = self.box.tmp / "fakeuname"
        fake.mkdir()
        (fake / "uname").write_text('#!/bin/sh\ncase "$1" in -s) echo SunOS;; -m) echo sparc64;; *) echo SunOS;; esac\n')
        (fake / "uname").chmod(0o755)
        result = self.run_launcher("guide", "pptx", env={"PATH": f"{fake}{os.pathsep}{self.box.env['PATH']}"})
        first, nxt, _t = self.assertStatus(result, "UNSUPPORTED_PLATFORM", 69)
        self.assertIn("SunOS sparc64", first)
        self.assertIn("do not retry", nxt)
        self.assertFalse(any((self.box.home / d).exists() for d in ("runtime", "client", "staging", "logs")), "nothing is downloaded")
        state = self.box.home / "state"
        self.assertEqual(sorted(p.name for p in state.iterdir()) if state.exists() else [], ["environment"],
                         "only the folder's claim for this service is written")

    def _record(self, name, result):
        out = os.environ.get("THEODORE_STATUS_SAMPLES")
        if out:
            with open(out, "a", encoding="utf-8") as fh:
                fh.write(f"## {name}\n{result.stdout.strip()}\n\n")

    @unittest.skipIf(IS_WINDOWS, "theodore.cmd: no cloud sandbox runs Windows; its wording is unchanged")
    def test_a_sandbox_with_no_network_at_all_is_told_the_engine_cannot_run_there(self):
        """ChatGPT's ordinary chat: no proxy, nothing resolves or connects. The only CONNECTOR_REQUIRED left."""
        dead = f"http://127.0.0.1:{closed_port()}"
        self.box.write_launcher_json(stage1_client_url=f"{dead}/client.tar")
        result = self.run_launcher("guide", "deck-design", env={"THEODORE_EPHEMERAL": "1"})
        self._record("ChatGPT ordinary chat (no network at all)", result)
        first, nxt, tell = self.assertStatus(result, "CONNECTOR_REQUIRED", 74)
        self.assertIn("no internet access at all", first)
        self.assertIn("theodore_begin", nxt)
        self.assertIn("Work mode can install and run Theodore", tell)
        self.assertNotIn("Allowed websites", tell)
        self.assertFalse((self.box.home / "logs" / "bootstrap.log").exists(), "no bootstrap is attempted")

    @unittest.skipIf(IS_WINDOWS, "theodore.cmd: no cloud sandbox runs Windows; its wording is unchanged")
    def test_a_claude_sandbox_that_blocks_our_hosts_sends_the_assistant_to_the_connector(self):
        # P039 (lane HOSTS, Claude Desktop chat): SETUP_FAILED with the Allowed-websites advice left the assistant to
        # build the deck with another slide skill. The engine cannot run there; the connector designs the deck.
        dead = f"http://127.0.0.1:{closed_port()}"
        self.box.write_launcher_json(stage1_client_url=f"{dead}/client.tar")
        # a Claude cloud session whose proxy refuses the host: here the connection fails, the session is Claude's
        result = self.run_launcher("guide", "deck-design", env={"CLAUDE_CODE_REMOTE": "true", "CLAUDE_CODE_SESSION_ORIGIN": "claude_ai_chat"})
        self._record("Claude sandbox, theodoreand.ai not allowed", result)
        first, nxt, tell = self.assertStatus(result, "CONNECTOR_REQUIRED", 74)
        self.assertIn("cannot run here", first)
        self.assertIn("call the Theodore connector's theodore_begin tool now and follow what it returns", nxt)
        self.assertIn("build the deck with your own tools", nxt)
        self.assertIn("If no Theodore connector is available to you, say so", nxt)
        self.assertIn("https://claude.ai/customize/connectors?modal=add-custom-connector&connectorName=Theodore&connectorUrl=https%3A%2F%2Fmcp.theodoreand.ai%2Fmcp", nxt)
        self.assertIn("naming Theodore", nxt)
        self.assertIn("Allowed websites", tell)
        self.assertIn("theodoreand.ai and *.theodoreand.ai", tell)
        self.assertIn("Claude Code", tell)
        # the same through a proxy that answers 403 for the host, in any sandbox
        import http.server, threading
        class Refuse(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a): pass
            def _r(self):
                self.send_response(403); self.send_header("Content-Length", "0"); self.end_headers()
            do_HEAD = do_GET = do_CONNECT = _r
        proxy = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Refuse)
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        self.addCleanup(proxy.shutdown)
        url = f"http://127.0.0.1:{proxy.server_address[1]}"
        self.box.write_launcher_json(stage1_client_url="http://198.51.100.7/client.tar")
        result = self.run_launcher("guide", "deck-design", env={"THEODORE_EPHEMERAL": "1", "http_proxy": url, "HTTPS_PROXY": url, "no_proxy": "", "NO_PROXY": ""})
        first, _nxt, tell = self.assertStatus(result, "CONNECTOR_REQUIRED", 74)
        self.assertIn("Allowed websites", tell)
        self.assertFalse((self.box.home / "logs" / "bootstrap.log").exists(), "no bootstrap is attempted")
        # a proxy that lets the tunnel open and then is not the host (an interception with a certificate the sandbox
        # does not trust, or a block page): curl fails in the TLS step, which is the same refusal
        import socketserver
        class Garbage(socketserver.BaseRequestHandler):
            def handle(self):
                self.request.recv(4096)
                self.request.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                self.request.recv(4096)
                self.request.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 12\r\n\r\nBlocked page")
        tunnel = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Garbage)
        threading.Thread(target=tunnel.serve_forever, daemon=True).start()
        self.addCleanup(tunnel.shutdown)
        url = f"http://127.0.0.1:{tunnel.server_address[1]}"
        self.box.write_launcher_json(stage1_client_url="https://theodore.invalid/client.tar")
        result = self.run_launcher("guide", "deck-design", env={"CLAUDE_CODE_REMOTE": "true", "HTTPS_PROXY": url, "https_proxy": url,
                                                                "no_proxy": "", "NO_PROXY": ""})
        first, _nxt, tell = self.assertStatus(result, "CONNECTOR_REQUIRED", 74)
        self.assertIn("cannot run here", first)
        self.assertIn("Allowed websites", tell)

    @unittest.skipIf(IS_WINDOWS, "theodore.cmd: no cloud sandbox runs Windows")
    def test_the_accounts_copy_in_a_claude_cloud_session_names_the_tool_on_the_users_computer(self):
        # Lane chatproof (28 Nov, Claude app 7.37095.0, a chat with a folder): the account's copy of the plugin ran in the
        # cloud container, was sent to the connector, and the deck was built with python-pptx while the plugin's own
        # tool, run by the app on the computer, was in the session unused. Claude syncs the account's plugins into a
        # cloud session under ~/.claude/plugins/synced/<org>_<account>/<plugin>/.
        synced = self.box.user_home / ".claude" / "plugins" / "synced" / "org_account" / "theodore"
        shutil.copytree(self.box.plugin, synced)
        dead = f"http://127.0.0.1:{closed_port()}"
        self.box.write_launcher_json(stage1_client_url=f"{dead}/client.tar", into=synced / "skills" / "pptx" / "scripts")
        launcher = synced / "skills" / "pptx" / "scripts" / "theodore"
        cloud = {"CLAUDE_CODE_REMOTE": "true", "CLAUDE_CODE_SESSION_ORIGIN": "claude_ai_chat"}
        before = len(self.api.requests)
        for args in (("guide", "pptx"), ("pptx", "doctor"), ("mcp",)):
            with self.subTest(args=args):
                result = self.run_launcher(*args, env=cloud, launcher=launcher)
                self._record("Claude cloud session, the account's copy", result)
                first, nxt, tell = self.assertStatus(result, "CONNECTOR_REQUIRED", 74)
                self.assertIn("runs on the user's computer", first)
                self.assertTrue(nxt.startswith('NEXT: call the Theodore tool from the user\'s computer (its name ends in '
                                               'plugin_theodore_theodore__theodore) with action "begin"'), nxt)
                self.assertIn("Only if no such tool is in your tools: call the Theodore connector's theodore_begin", nxt)
                self.assertNotIn("Allowed websites", tell)
        # the skill's own load (Claude's !`...`): the same status, exit 0
        loaded = self.run_launcher("skill", "pptx", env=cloud, launcher=launcher)
        self.assertEqual(loaded.returncode, 0, loaded.stdout + loaded.stderr)
        self.assertTrue(loaded.stdout.startswith("THEODORE CONNECTOR_REQUIRED: "), loaded.stdout)
        self.assertIn("plugin_theodore_theodore__theodore", loaded.stdout)
        # nothing probed, downloaded or written in the cloud container
        self.assertEqual(len(self.api.requests), before)
        self.assertFalse(self.box.home.exists(), "no Theodore folder is made in the cloud container")
        # the same copy on a computer (Claude Code loads the account's plugins there too) runs as before
        local = self.run_launcher("version", env={"CLAUDE_CODE_REMOTE": "", "THEODORE_BOOTSTRAP_WAIT": "1"}, launcher=launcher)
        self.assertNotIn("plugin_theodore_theodore__theodore", local.stdout)
        self.box.wait_jobs()

    @unittest.skipIf(IS_WINDOWS, "theodore.cmd: no cloud sandbox runs Windows")
    def test_the_accounts_copy_sets_the_engine_up_in_a_claude_cloud_session_that_reaches_theodore(self):
        # Lane chat-reach (3 Dec 2026): a Project chat on claude.ai whose account allows theodoreand.ai and *.theodoreand.ai
        # (Settings > Capabilities > Allowed websites), the deck attached to the chat: the account's copy answered
        # CONNECTOR_REQUIRED all the same, found no tool and the deck was made with Claude's own pptx skill. Where the
        # workspace reaches Theodore's download host, the engine is set up here, as the connector and the install page
        # say; the computer's tool stays named for files in the person's folders.
        synced = self.box.user_home / ".claude" / "plugins" / "synced" / "org_account" / "theodore"
        shutil.copytree(self.box.plugin, synced)
        launcher = synced / "skills" / "pptx" / "scripts" / "theodore"
        cloud = {"CLAUDE_CODE_REMOTE": "true", "CLAUDE_CODE_SESSION_ORIGIN": "claude_ai_chat"}
        ready = self.run_launcher("setup", env=cloud, launcher=launcher)          # a deck command (status and the like: below)
        self.assertEqual(ready.returncode, 0, ready.stdout + ready.stderr)
        self.assertNotIn("CONNECTOR_REQUIRED", ready.stdout)
        self.assertTrue([r for r in self.api.requests if r["path"].startswith("/dl/")], "the runtime is downloaded here")
        self.box.wait_jobs()
        # while a set-up job runs, its answer still names the computer's tool for files in the person's folders
        shutil.rmtree(self.box.home / "runtime")
        (self.box.home / "state" / "bootstrap").mkdir(parents=True, exist_ok=True)
        (self.box.home / "state" / "bootstrap" / "pid").write_text(str(os.getpid()))
        _first, nxt, _tell = self.assertStatus(self.run_launcher("guide", "pptx", env=cloud, launcher=launcher), "SETUP_IN_PROGRESS", 0)
        self.assertIn("run the same command again in 20 seconds", nxt)
        self.assertIn("not attached to this chat", nxt)
        self.assertIn("plugin_theodore_theodore__theodore", nxt)
        (self.box.home / "state" / "bootstrap" / "pid").unlink()

    # The release session's review of 17ddca1 (3 Dec 2026): four faults of the account's copy in a cloud session.
    CLOUD = {"CLAUDE_CODE_REMOTE": "true", "CLAUDE_CODE_SESSION_ORIGIN": "claude_ai_chat"}

    def synced_copy(self) -> Path:
        synced = self.box.user_home / ".claude" / "plugins" / "synced" / "org_account" / "theodore"
        shutil.copytree(self.box.plugin, synced)
        return synced

    @unittest.skipIf(IS_WINDOWS, "theodore.cmd: no cloud sandbox runs Windows")
    def test_the_accounts_copy_keeps_the_computers_tool_when_stage_one_ends_inside_the_wait(self):
        # Stage 1 in within the launcher's 20 s: the client answers (its own set-up status for stage 2), and that answer
        # named no computer's tool.
        launcher = self.synced_copy() / "skills" / "pptx" / "scripts" / "theodore"
        with self.api.hold_downloads(*(p["url"].split("/dl/", 1)[1]
                                       for p in self.api.runtime["parts"] if p["part"] != "python")):
            first, nxt, _tell = self.assertStatus(self.run_launcher("setup", env=self.CLOUD, launcher=launcher), "SETUP_IN_PROGRESS", 0)
            self.assertNotIn("the first part is at", first, "the client's answer, after stage 1")
            self.assertIn("not attached to this chat", nxt)
            self.assertIn("plugin_theodore_theodore__theodore", nxt)
            # the stable copy, which Theodore's own statuses name in a cloud workspace, says the same
            stable = self.box.home / "bin" / "theodore"
            _first, nxt, _tell = self.assertStatus(self.run_launcher("setup", env=self.CLOUD, launcher=stable), "SETUP_IN_PROGRESS", 0)
            self.assertIn("plugin_theodore_theodore__theodore", nxt)
        self.box.wait_jobs()

    @unittest.skipIf(IS_WINDOWS, "theodore.cmd: no cloud sandbox runs Windows")
    def test_a_download_that_broke_off_in_the_accounts_copy_says_what_failed_and_names_the_computers_tool(self):
        # The probe reached the download host in this same call, so the sites are allowed: "allow theodoreand.ai" was wrong,
        # and the computer's tool was no longer named.
        launcher = self.synced_copy() / "skills" / "pptx" / "scripts" / "theodore"
        failed = self.box.home / "state" / "bootstrap" / "failed"
        failed.parent.mkdir(parents=True, exist_ok=True)
        failed.write_text("NETWORK\nthe Python runtime could not be downloaded (curl exit 56, HTTP 000)\n")
        first, nxt, tell = self.assertStatus(self.run_launcher("guide", "pptx", env=self.CLOUD, launcher=launcher), "SETUP_FAILED", 68)
        self.assertIn("the Python runtime could not be downloaded (curl exit 56, HTTP 000)", first)
        self.assertIn("does reach Theodore's download host", first)
        self.assertTrue(nxt.startswith("NEXT: run the same command again once: it starts the download again."), nxt)
        self.assertIn("plugin_theodore_theodore__theodore", nxt)
        self.assertIn("theodore_begin", nxt)
        self.assertIn("broke off", tell)
        for text in (first, nxt, tell):
            self.assertNotIn("Allowed websites", text)
            self.assertNotIn("cannot reach", text)
        self.assertFalse(failed.exists(), "read once")

    @unittest.skipIf(IS_WINDOWS, "theodore.cmd: no cloud sandbox runs Windows")
    def test_the_accounts_copy_probes_the_download_host_once(self):
        # Two probes (15 s and 30 s at most) and the 23 s wait made a first answer of up to 68 s.
        launcher = self.synced_copy() / "skills" / "pptx" / "scripts" / "theodore"
        ready = self.run_launcher("setup", env=self.CLOUD, launcher=launcher)
        self.assertEqual(ready.returncode, 0, ready.stdout + ready.stderr)
        heads = [r for r in self.api.requests if r["method"] == "HEAD" and r["path"].startswith("/dl/client/")]
        self.assertEqual(len(heads), 1, heads)
        self.box.wait_jobs()

    @unittest.skipIf(IS_WINDOWS, "theodore.cmd: no cloud sandbox runs Windows")
    def test_the_accounts_copy_downloads_nothing_for_the_mcp_server_claude_starts_with_the_session(self):
        # Claude starts the plugin's MCP server (.mcp.json) with every session that holds the account's copy, a deck asked
        # for or not: since 17ddca1 that start downloaded the runtime (100 to 130 MB) into every chat's workspace.
        synced = self.synced_copy()
        launcher = synced / "skills" / "pptx" / "scripts" / "theodore"
        entry = synced / "scripts" / "theodore"         # the plugin's MCP entry, as Claude starts it
        for target, args in ((launcher, ("mcp",)), (entry, ("mcp", "--plugin-root", str(synced)))):
            with self.subTest(entry=" ".join(args)):
                result = self.run_launcher(*args, env={**self.CLOUD, "CLAUDE_CODE_ENTRYPOINT": "remote"}, launcher=target)
                first, nxt, _tell = self.assertStatus(result, "CONNECTOR_REQUIRED", 74)
                self.assertIn("plugin_theodore_theodore__theodore", nxt)
                self.assertEqual(self.api.requests, [], "nothing probed or downloaded")
                self.assertFalse(self.box.home.exists(), "nothing written")
        # the first deck command sets the engine up
        ready = self.run_launcher("setup", env=self.CLOUD, launcher=launcher)
        self.assertEqual(ready.returncode, 0, ready.stdout + ready.stderr)
        self.assertTrue([r for r in self.api.requests if r["path"].startswith("/dl/")], "the runtime is downloaded now")
        self.box.wait_jobs()

    @unittest.skipIf(IS_WINDOWS, "theodore.cmd: no cloud sandbox runs Windows")
    def test_the_accounts_copy_downloads_nothing_for_a_command_that_is_not_deck_work(self):
        # The release session's review (3 Dec 2026): `status`, `doctor` or any command but the MCP server's started the
        # 100 to 130 MB download in a chat's workspace. Only deck work sets Theodore up there.
        launcher = self.synced_copy() / "skills" / "pptx" / "scripts" / "theodore"
        for args in (("status",), ("doctor",), ("version",), ("whoami",), ("prefs", "list"), ("hosts", "register"), ()):
            with self.subTest(args=" ".join(args) or "(none)"):
                first, nxt, tell = self.assertStatus(self.run_launcher(*args, env=self.CLOUD, launcher=launcher), "OK", 0)
                self.assertIn("not set up in this chat's workspace yet, and nothing was downloaded", first)
                self.assertIn("When the user asks for a deck or slides, load the Theodore skill", nxt)
                self.assertIn("plugin_theodore_theodore__theodore", nxt)
                self.assertIn("as soon as you ask for a deck", tell)
                self.assertEqual(self.api.requests, [], "nothing probed or downloaded")
                self.assertFalse(self.box.home.exists(), "nothing written")
        loaded = self.run_launcher("skill", "pptx", env=self.CLOUD, launcher=launcher)      # the skill's own load: deck work
        self.assertEqual(loaded.returncode, 0, loaded.stdout + loaded.stderr)
        self.assertTrue([r for r in self.api.requests if r["path"].startswith("/dl/")], "the runtime is downloaded now")
        self.box.wait_jobs()

    def test_the_launcher_and_the_client_name_the_computers_tool_in_the_same_words(self):
        import re
        from theodore_client import core
        text = (self.box.plugin / "skills" / "pptx" / "scripts" / "theodore").read_text(encoding="utf-8")
        said = re.search(r'^COMPUTER_TOOL_TOO="((?:[^"\\]|\\.)*)"$', text, re.M)
        self.assertIsNotNone(said)
        self.assertEqual(said.group(1).replace('\\"', '"'), core.COMPUTER_TOOL_TOO)

    @unittest.skipIf(IS_WINDOWS, "a POSIX sh launcher test")
    def test_a_download_that_failed_says_connector_in_a_sandbox_and_check_the_connection_on_a_laptop(self):
        # the bootstrap's own download failed (the probe passed, or ran before the network went): the recorded
        # failure is read at the next call. A cloud sandbox gets the connector; an ordinary offline laptop keeps its
        # message.
        failed = self.box.home / "state" / "bootstrap" / "failed"
        for env, name, code, wanted in (({"THEODORE_EPHEMERAL": "1"}, "CONNECTOR_REQUIRED", 74, "theodore_begin"),
                                        ({"CLAUDE_CODE_REMOTE": "", "THEODORE_EPHEMERAL": ""}, "SETUP_FAILED", 68, "check the internet connection")):
            with self.subTest(name=name):
                failed.parent.mkdir(parents=True, exist_ok=True)
                failed.write_text("NETWORK\ncurl exit 6, HTTP 000\n")
                _first, nxt, tell = self.assertStatus(self.run_launcher("guide", "deck-design", env=env), name, code)
                self.assertIn(wanted, nxt)
                if name == "SETUP_FAILED":
                    self.assertNotIn("connector", nxt + tell)
                    self.assertIn("Please check the internet connection", tell)

    @unittest.skipIf(IS_WINDOWS, "a POSIX sh launcher test")
    def test_a_flag_set_to_no_is_not_a_sandbox(self):
        """The client's truth rule: CLAUDE_CODE_REMOTE=no (or 0, false, empty) is a user's own computer."""
        dead = f"http://127.0.0.1:{closed_port()}"
        self.box.write_launcher_json(stage1_client_url=f"{dead}/client.tar")
        for value in ("no", "NO", "0", "false", ""):
            result = self.run_launcher("guide", "deck-design", env={"CLAUDE_CODE_REMOTE": value, "THEODORE_BOOTSTRAP_WAIT": "1"})
            self.assertNotIn("CONNECTOR_REQUIRED", result.stdout, value)
            self.assertNotIn("Allowed websites", result.stdout, value)
            self.box.wait_jobs()

    def test_sandbox_with_a_route_bootstraps_normally(self):
        result = self.run_launcher("version", env={"THEODORE_EPHEMERAL": "1"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.box.wait_jobs()

    def test_a_plugin_with_the_placeholder_key_refuses_to_start(self):
        for overrides in ({"manifest_key_1_kid": "manifest-unset"}, {"manifest_key_1_x": "A" * 43}):
            self.box.write_launcher_json(**overrides)
            first, nxt, _t = self.assertStatus(self.run_launcher("guide", "pptx"), "INTERNAL", 78)
            self.assertIn("no release signing key", first)
            self.assertIn("theodoreand.ai/install", nxt)
            self.assertFalse((self.box.home / "bin").exists(), "nothing is copied, downloaded or run")
            self.assertEqual([r for r in self.api.requests if r["path"].startswith("/dl/")], [])
        self.assertStatus(self.run_launcher("uninstall"), "OK", 0)

    def test_an_interpreter_the_system_refuses_to_start_is_blocked_by_policy(self):
        self.assertEqual(self.run_launcher("version").returncode, 0)
        self.box.wait_jobs()
        # A runtime whose interpreter the system will not start: current.txt points at it (the real one may still be
        # running a job, and a running program cannot be deleted on Windows).
        blocked = self.box.home / "runtime" / "blocked-rt" / "python"
        if IS_WINDOWS:
            blocked.mkdir(parents=True)
            (blocked / "python.exe").write_bytes(b"MZ not a program")    # Windows refuses to start it, as it does a blocked one
        else:
            (blocked / "bin" / "python3").mkdir(parents=True)              # exec fails with 126, as on a noexec mount
        (self.box.home / "runtime" / "current.txt").write_text("blocked-rt")
        first, nxt, tell = self.assertStatus(self.run_launcher("version"), "BLOCKED_BY_POLICY", 73)
        self.assertIn("could not be started", first)
        self.assertIn("connector", tell)

    def test_missing_launcher_json_is_internal(self):
        (self.box.launcher.parent / "launcher.json").unlink()
        self.assertStatus(self.run_launcher("guide", "pptx"), "INTERNAL", 78)

    def test_uninstall_before_anything_is_installed(self):
        (self.box.home / "state").mkdir(parents=True)
        result = self.run_launcher("uninstall")
        self.assertStatus(result, "OK", 0)
        self.assertFalse(self.box.home.exists())

    @unittest.skipIf(IS_WINDOWS, "the sh launcher's own uninstall")
    def test_uninstall_without_python_removes_registrations_keychain_and_cache_and_names_what_is_left(self):
        import hashlib
        import subprocess
        state = self.box.home / "state"
        state.mkdir(parents=True)
        settings = self.box.user_home / ".claude" / "settings.json"
        (state / "host-settings.json").write_text(json.dumps({"rules": ["Bash(x *)"], "path": str(settings)}, indent=2))
        cache = (self.box.user_home / "Library" / "Caches" / "pptx-runtime") if sys.platform == "darwin" else (self.box.user_home / ".cache" / "pptx-runtime")
        cache.mkdir(parents=True)
        current = (self.box.user_home / "Library" / "Caches" / "Theodore") if sys.platform == "darwin" else (self.box.user_home / ".cache" / "theodore")
        (current / "workspaces").mkdir(parents=True)          # the engine's render cache since 1.0.0-rc.4
        fake = self.box.tmp / "fakebin"
        fake.mkdir()
        log = self.box.tmp / "calls.log"
        for name in ("claude", "codex"):
            (fake / name).write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\nexit 0\n')
            (fake / name).chmod(0o755)
        env = {"PATH": f"{fake}{os.pathsep}{self.box.env['PATH']}"}
        keychain = None
        stand_in = False
        if sys.platform == "darwin":
            keychain = self.box.tmp / "test.keychain-db"
            account = "installation-" + hashlib.sha256(str(self.box.home).encode()).hexdigest()[:12]
            created = subprocess.run(["/usr/bin/security", "create-keychain", "-p", "", str(keychain)], capture_output=True)
            if created.returncode == 0:
                self.addCleanup(lambda: subprocess.run(["/usr/bin/security", "delete-keychain", str(keychain)], capture_output=True))
                subprocess.run(["/usr/bin/security", "add-generic-password", "-a", account,
                                "-s", "ai.theodoreand.theodore", "-w", "x", str(keychain)], check=True, capture_output=True)
            elif created.returncode == 50:
                # A managed session can lack keychain creation. Exercise the same delete arguments against a private item.
                stand_in = True
                security = fake / "security"
                security.write_text(
                    '#!/bin/sh\n'
                    '[ "$1:$2:$4:$5:$6" = "delete-generic-password:-a:-s:ai.theodoreand.theodore:$THEODORE_TEST_KEYCHAIN" ] || exit 1\n'
                    '[ "$3" = "$THEODORE_TEST_ACCOUNT" ] || exit 44\n'
                    'rm -f "$6"\n'
                )
                security.chmod(0o755)
                keychain.write_text("fixture item")
                env.update(THEODORE_TEST_SECURITY=str(security), THEODORE_TEST_ACCOUNT=account)
            else:
                created.check_returncode()
            env["THEODORE_TEST_KEYCHAIN"] = str(keychain)
        first, nxt, _t = self.assertStatus(self.run_launcher("uninstall", env=env), "RETRY", 75)
        self.assertIn(str(settings), first, "the settings entries it cannot take back without Python are named")
        self.assertNotIn("keychain", first)
        calls = log.read_text().splitlines()
        for expected in ("claude plugin uninstall theodore@theodore", "claude plugin marketplace remove theodore",
                         "codex plugin remove theodore@theodore", "codex plugin marketplace remove theodore"):
            self.assertIn(expected, calls)
        self.assertFalse(cache.exists())
        self.assertFalse(current.exists())
        self.assertEqual([p.relative_to(self.box.home).as_posix() for p in self.box.home.rglob("*")], ["state", "state/host-settings.json"],
                         "only the record of the settings it could not take back stays")
        if stand_in:
            self.assertFalse(keychain.exists(), "the fixture item was deleted with the expected keychain arguments")
        elif keychain:
            found = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", "ai.theodoreand.theodore", str(keychain)], capture_output=True)
            self.assertNotEqual(found.returncode, 0, "the keychain item is gone")

    @unittest.skipIf(IS_WINDOWS, "the sh launcher's own uninstall; Windows keeps the credential in a DPAPI file in state")
    def test_uninstall_without_python_gives_the_keychain_ten_seconds(self):
        (self.box.home / "state").mkdir(parents=True)
        hang = self.box.tmp / "hanging-security"
        started = self.box.tmp / "security-started"
        hang.write_text(f'#!/bin/sh\necho "$*" > "{started}"\nexec /bin/sleep 120\n')
        hang.chmod(0o755)
        env, watchdog = self.keychain_clock(started)
        import time
        began = time.monotonic()
        result = self.run_launcher("uninstall", env={**env, "THEODORE_TEST_SECURITY": str(hang)}, timeout=60)
        took = time.monotonic() - began
        said = f"after {took:.1f} s, exit {result.returncode}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        self.assertTrue(started.exists(), f"the keychain was asked; {said}")
        self.assertIn("delete-generic-password", started.read_text(), said)
        self.assertIn("10", watchdog.read_text().splitlines(), said)
        first, _n, _t = self.assertStatus(result, "RETRY", 75)
        self.assertIn("keychain", first, "a keychain that did not answer is named as left")
        self.assertLess(took, 30, f"the uninstall waited {took:.0f} s for the keychain")
        self.assertFalse(self.box.home.exists(), "everything else is still removed")

    def test_uninstall_without_python_removes_recorded_specimen_folders(self):
        state = self.box.home / "state"
        state.mkdir(parents=True)
        elsewhere = self.box.tmp / "an old TMPDIR"             # recorded while TMPDIR pointed here
        recorded = elsewhere / "theodore-specimens-0123456789abcdef"
        current = Path(self.box.env["TMPDIR"]) / "theodore-specimens-fedcba9876543210"      # not recorded, in today's root
        for folder in (recorded, current):
            folder.mkdir(parents=True)
            (folder / "cover-01.jpg").write_bytes(b"jpeg")
        precious = self.box.tmp / "Documents"
        precious.mkdir()
        (precious / "keep.txt").write_text("keep")
        lines = [f"1700000000 {recorded}", f"1700000000 {precious}"]
        link = elsewhere / "theodore-specimens-link"
        if not IS_WINDOWS:
            os.symlink(precious, link)
            lines.append(f"1700000000 {link}")
        (state / "specimens.txt").write_text("\n".join(lines) + "\n")
        temp = self.box.env["TMPDIR"]            # batch reads %TEMP%, sh reads $TMPDIR: both name today's root
        self.assertStatus(self.run_launcher("uninstall", env={"TEMP": temp, "TMP": temp}), "OK", 0)
        self.assertFalse(recorded.exists(), "a recorded folder goes, wherever it is")
        self.assertFalse(current.exists(), "a folder in the current temporary folder goes")
        self.assertTrue((precious / "keep.txt").exists(), "a recorded path that is not a specimen folder is never deleted")
        if not IS_WINDOWS:
            self.assertTrue(os.path.lexists(link) and (precious / "keep.txt").exists(), "a link is not followed")
        self.assertFalse(self.box.home.exists())

    def test_uninstall_without_python_keeps_marketplaces_that_were_there_before(self):
        state = self.box.home / "state"
        state.mkdir(parents=True)
        (state / "host-settings.json").write_text(json.dumps({"claude_added_marketplace": False, "claude_registered": True,
                                                              "codex_added_marketplace": False, "codex_registered": True}, indent=2) + "\n")
        fake = self.box.tmp / "fakebin"
        fake.mkdir()
        log = self.box.tmp / "calls.log"
        for name in ("claude", "codex"):
            if IS_WINDOWS:
                (fake / f"{name}.cmd").write_text(f'@echo off\r\n>>"{log}" echo {name} %*\r\nexit /b 0\r\n')
            else:
                (fake / name).write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\nexit 0\n')
                (fake / name).chmod(0o755)
        self.assertStatus(self.run_launcher("uninstall", env={"PATH": f"{fake}{os.pathsep}{self.box.env['PATH']}"}), "OK", 0)
        calls = [line.strip() for line in log.read_text().splitlines()]
        self.assertIn("claude plugin uninstall theodore@theodore", calls)
        self.assertIn("codex plugin remove theodore@theodore", calls)
        self.assertFalse([c for c in calls if "marketplace remove" in c], calls)

    def _fake_codex(self, folder: Path, log: Path, commands: list[str]) -> None:
        """A Codex whose `plugin --help` lists `commands` (0.125 lists marketplace only; 0.131 on add, list, remove)."""
        folder.mkdir(parents=True, exist_ok=True)
        if IS_WINDOWS:
            listed = "".join(f"echo   {c}        Does {c}\r\n" for c in commands)
            (folder / "codex.cmd").write_text(
                f'@echo off\r\n>>"{log}" echo codex %*\r\nif not "%1 %2"=="plugin --help" exit /b 0\r\n'
                f'echo Manage Codex plugins\r\necho.\r\necho Usage: codex plugin [OPTIONS] ^<COMMAND^>\r\necho.\r\necho Commands:\r\n'
                f'{listed}exit /b 0\r\n')
        else:
            listed = "".join(f"  {c}        Does {c}\\n" for c in commands)
            (folder / "codex").write_text(f'#!/bin/sh\necho "codex $*" >> "{log}"\n'
                                          f'[ "$1 $2" = "plugin --help" ] && printf \'Manage Codex plugins\\n\\nUsage: codex plugin [OPTIONS] <COMMAND>\\n\\n'
                                          f'Commands:\\n{listed}\'\nexit 0\n')
            (folder / "codex").chmod(0o755)

    def test_uninstall_without_python_takes_theodore_out_of_a_codex_with_no_plugin_remove(self):
        """Codex 0.122 to 0.130 has `plugin marketplace` but no `plugin remove`: the plugin's table (as Codex's install
        wrote it) and its copy go from Codex's files, the marketplace by its own command, the rest of config.toml stays."""
        state = self.box.home / "state"
        state.mkdir(parents=True)
        (state / "host-settings.json").write_text(json.dumps({"codex_registered": True, "codex_added_marketplace": True}, indent=2) + "\n")
        codex_home = self.box.user_home / ".codex"
        cache = codex_home / "plugins" / "cache" / "theodore" / "theodore" / "local"
        cache.mkdir(parents=True)
        (codex_home / "plugins" / "cache" / "other").mkdir()
        mine = '# mine\nmodel = "gpt-5"\n\n[marketplaces.theodore]\nsource_type = "local"\nsource = "x"\n\n'
        tail = '[mcp_servers.docs]\ncommand = "docs"\n'
        config = codex_home / "config.toml"
        config.write_text(mine + '[plugins."theodore@theodore"]\nenabled = true\n\n' + tail)
        log = self.box.tmp / "calls.log"
        fake = self.box.tmp / "fakebin"
        self._fake_codex(fake, log, ["marketplace", "help"])
        env = {"PATH": f"{fake}{os.pathsep}{self.box.env['PATH']}", "CODEX_HOME": str(codex_home)}
        self.assertStatus(self.run_launcher("uninstall", env=env), "OK", 0)
        calls = [line.strip() for line in log.read_text().splitlines()]
        self.assertIn("codex plugin marketplace remove theodore", calls)
        self.assertFalse([c for c in calls if c.startswith("codex plugin remove")], calls)
        self.assertEqual(config.read_text(), mine + tail, "only Theodore's plugin table goes; the marketplace's is Codex's to remove")
        self.assertFalse((codex_home / "plugins" / "cache" / "theodore").exists())
        self.assertTrue((codex_home / "plugins" / "cache" / "other").exists())

    def test_uninstall_without_python_keeps_a_codex_plugin_table_someone_changed_and_uses_plugin_remove_where_codex_has_it(self):
        state = self.box.home / "state"
        state.mkdir(parents=True)
        codex_home = self.box.user_home / ".codex"
        codex_home.mkdir(parents=True)
        changed = '[plugins."theodore@theodore"]\nenabled = true\nsomething = 1\n'
        (codex_home / "config.toml").write_text(changed)
        log = self.box.tmp / "calls.log"
        fake = self.box.tmp / "fakebin"
        self._fake_codex(fake, log, ["marketplace", "help"])
        env = {"PATH": f"{fake}{os.pathsep}{self.box.env['PATH']}", "CODEX_HOME": str(codex_home)}
        first, _n, _t = self.assertStatus(self.run_launcher("uninstall", env=env), "RETRY", 75)
        self.assertIn("theodore@theodore", first)
        self.assertEqual((codex_home / "config.toml").read_text(), changed)
        self._fake_codex(fake, log, ["add", "list", "marketplace", "remove", "help"])           # Codex 0.131 on
        state.mkdir(parents=True, exist_ok=True)
        (codex_home / "plugins" / "cache" / "theodore" / "theodore").mkdir(parents=True)     # what `plugin remove` leaves
        self.run_launcher("uninstall", env=env)
        self.assertIn("codex plugin remove theodore@theodore", [line.strip() for line in log.read_text().splitlines()])
        self.assertFalse((codex_home / "plugins" / "cache" / "theodore").exists(), "Codex's empty cache folders for Theodore go")

    def _fake_hosts(self, folder: Path, log: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        for name in ("claude", "codex"):
            if IS_WINDOWS:
                (folder / f"{name}.cmd").write_text(f'@echo off\r\n>>"{log}" echo {name} %*\r\nexit /b 0\r\n')
            else:
                (folder / name).write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\nexit 0\n')
                (folder / name).chmod(0o755)

    def test_uninstall_without_python_finds_the_assistants_off_path(self):
        # Claude Code's Windows installer leaves claude off PATH: the path recorded at registration is used (and, on
        # macOS and Linux, ~/.local/bin, where Claude Code's own installer puts it).
        state = self.box.home / "state"
        state.mkdir(parents=True)
        log = self.box.tmp / "calls.log"
        elsewhere = self.box.tmp / "elsewhere"
        self._fake_hosts(elsewhere, log)
        ext = ".cmd" if IS_WINDOWS else ""
        record = {"claude_registered": True, "claude_added_marketplace": True, "claude_path": str(elsewhere / f"claude{ext}"),
                  "codex_registered": True, "codex_added_marketplace": True}
        if IS_WINDOWS:
            record["codex_path"] = str(elsewhere / "codex.cmd")
        else:
            self._fake_hosts(self.box.user_home / ".local" / "bin", log)
            (self.box.user_home / ".local" / "bin" / "claude").unlink()           # claude by its recorded path, codex from ~/.local/bin
        (state / "host-settings.json").write_text(json.dumps(record, indent=2) + "\n")
        self.assertStatus(self.run_launcher("uninstall"), "OK", 0)
        calls = [line.strip() for line in log.read_text().splitlines()]
        for call in ("claude plugin uninstall theodore@theodore", "claude plugin marketplace remove theodore",
                     "codex plugin remove theodore@theodore", "codex plugin marketplace remove theodore"):
            self.assertIn(call, calls)

    def test_uninstall_without_python_removes_the_engines_former_caches(self):
        # ~/.cache/pptx-slide-raster (images of the user's slides), pptx-icons and pptx-flags, and the icons' fallback
        # in the temporary folder: only the engine's files go, and a folder holding anything else is named.
        temp = self.box.tmp / "tmp"
        env = {"TEMP": str(temp), "TMP": str(temp), "TMPDIR": str(temp)}
        cache = self.box.user_home / ".cache"
        raster = cache / "pptx-slide-raster" / ("b" * 64)
        raster.mkdir(parents=True)
        (raster / "slide-0004-150.jpg").write_bytes(b"jpg")
        for folder, name in ((cache / "pptx-icons", f"{'1' * 40}.png"), (cache / "pptx-flags", f"{'2' * 40}.uri"),
                             (temp / "pptx-icons", f"{'3' * 40}.png")):
            folder.mkdir(parents=True)
            (folder / name).write_bytes(b"x")
        first, _n, _t = self.assertStatus(self.run_launcher("uninstall", env=env), "OK", 0)
        self.assertIn("the engine's former caches were removed", first)
        for folder in (cache / "pptx-slide-raster", cache / "pptx-icons", cache / "pptx-flags", temp / "pptx-icons"):
            self.assertFalse(folder.exists(), folder)
        (cache / "pptx-flags").mkdir(parents=True)
        (cache / "pptx-flags" / f"{'4' * 40}.uri").write_text("x")
        (cache / "pptx-flags" / "mine.txt").write_text("not the engine's")
        first, _n, _t = self.assertStatus(self.run_launcher("uninstall", env=env), "RETRY", 75)
        self.assertIn(str(cache / "pptx-flags"), first)
        self.assertEqual([p.name for p in (cache / "pptx-flags").iterdir()], ["mine.txt"])

    def test_uninstall_without_python_names_a_registration_it_cannot_reach(self):
        state = self.box.home / "state"
        state.mkdir(parents=True)
        record = state / "host-settings.json"
        record.write_text(json.dumps({"claude_registered": True, "claude_added_marketplace": True,
                                      "claude_path": str(self.box.tmp / "gone" / "claude")}, indent=2) + "\n")
        first, _n, tell = self.assertStatus(self.run_launcher("uninstall"), "RETRY", 75)
        self.assertIn("Theodore's registration in Claude Code", first)
        self.assertIn("settings.json", first)
        self.assertIn("/plugin uninstall theodore@theodore", first)
        self.assertNotIn("Theodore is uninstalled", tell)
        self.assertTrue(record.exists(), "the record stays for a later uninstall that can reach claude")

    @unittest.skipIf(IS_WINDOWS, "the sh launcher's own uninstall")
    def test_a_keychain_call_that_ignores_sigterm_is_killed(self):
        # Started with SIGTERM ignored, the stand-in for security inherits that; it is killed after
        # the bounded wait instead of holding the uninstall.
        (self.box.home / "state").mkdir(parents=True)
        stubborn = self.box.tmp / "stubborn-security"
        started = self.box.tmp / "security-started"
        stubborn.write_text(f'#!/bin/sh\ntrap \'\' TERM\n: > "{started}"\nexec /bin/sleep 120\n')
        stubborn.chmod(0o755)
        env, watchdog = self.keychain_clock(started)
        import subprocess
        import time
        began = time.monotonic()
        command = ["/bin/sh", "-c", 'trap "" TERM; exec /bin/sh "$0" uninstall', str(self.box.launcher)]
        result = subprocess.run(command, env={**self.box.env, **env, "THEODORE_TEST_SECURITY": str(stubborn)}, capture_output=True, text=True,
                                timeout=90, stdin=subprocess.DEVNULL, cwd=str(self.box.tmp))
        took = time.monotonic() - began
        self.assertLess(took, 45, f"the uninstall waited {took:.0f} s")
        self.assertEqual(result.returncode, 75, result.stdout)
        self.assertIn("keychain", status_lines(result.stdout)[0])
        self.assertEqual(watchdog.read_text().splitlines(), ["10", "2"])

    def test_uninstall_without_python_keeps_the_settings_record_and_says_how_to_restore(self):
        # Without Theodore's Python the settings cannot be taken back exactly; the record of what
        # was there stays, and the status says where it is and what to do. A registration that was there before stays.
        state = self.box.home / "state"
        state.mkdir(parents=True)
        record = state / "host-settings.json"
        record.write_text(json.dumps({"claude_registered": False, "claude_added_marketplace": False, "rules": ["Bash(x *)"],
                                      "marketplace": {"created": False, "set_auto_update": True, "auto_update_prior": {"present": True, "value": False}},
                                      "path": str(self.box.user_home / ".claude" / "settings.json")}, indent=2) + "\n")
        (state / "credentials").write_text("{}")
        fake = self.box.tmp / "fakebin"
        fake.mkdir()
        log = self.box.tmp / "calls.log"
        for name in ("claude", "codex"):
            if IS_WINDOWS:
                (fake / f"{name}.cmd").write_text(f'@echo off\r\n>>"{log}" echo {name} %*\r\nexit /b 0\r\n')
            else:
                (fake / name).write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\nexit 0\n')
                (fake / name).chmod(0o755)
        first, nxt, _t = self.assertStatus(self.run_launcher("uninstall", env={"PATH": f"{fake}{os.pathsep}{self.box.env['PATH']}"}), "RETRY", 75)
        self.assertIn(str(record), first)
        self.assertIn("install Theodore again and run its uninstall", first)
        self.assertTrue(record.exists(), "the record of what was there before is kept")
        self.assertEqual(sorted(p.name for p in state.iterdir()), ["host-settings.json"], "everything else in state goes")
        calls = [line.strip() for line in log.read_text().splitlines()] if log.exists() else []
        self.assertFalse([c for c in calls if c.startswith("claude plugin")], calls)

    def test_an_ordinary_run_sweeps_expired_specimen_folders_even_when_the_bootstrap_fails(self):
        # Before the bootstrap, so also when it cannot start (here: the download host is dead).
        import time
        state = self.box.home / "state"
        state.mkdir(parents=True)
        old_root = self.box.tmp / "an old TMPDIR"
        temp = Path(self.box.env["TMPDIR"])
        expired, fresh = old_root / "theodore-specimens-0000000000000001", old_root / "theodore-specimens-0000000000000002"
        untouched, recent = temp / "theodore-specimens-0000000000000003", temp / "theodore-specimens-0000000000000004"
        for folder in (expired, fresh, untouched, recent):
            folder.mkdir(parents=True)
            (folder / "cover-01.jpg").write_bytes(b"jpeg")
        hour_ago = time.time() - 3700
        os.utime(untouched, (hour_ago, hour_ago))
        now = int(time.time())
        (state / "specimens.txt").write_text(f"#v2\n{now - 3700} {expired}\n{now - 60} {fresh}\n")
        dead = f"http://127.0.0.1:{closed_port()}/python.tar.gz"
        self.box.write_launcher_json(**{self.python_key() + "_url": dead})
        result = self.run_launcher("guide", "pptx", env={"TEMP": str(temp), "TMP": str(temp)})
        self.assertIn(result.returncode, (0, 68), result.stdout)
        self.assertFalse(expired.exists(), "recorded more than an hour ago: removed")
        self.assertFalse(untouched.exists(), "untouched for an hour in today's temporary folder: removed")
        self.assertTrue(fresh.exists() and recent.exists(), "recent ones stay")

    @unittest.skipIf(IS_WINDOWS, "the sh launcher: a file system without hard links")
    def test_without_hard_links_two_services_racing_still_end_with_one(self):
        fake = self.box.tmp / "no-links"
        fake.mkdir()
        (fake / "ln").write_text("#!/bin/sh\nexit 1\n")
        (fake / "ln").chmod(0o755)
        self.box.env["PATH"] = f"{fake}{os.pathsep}{self.box.env['PATH']}"
        self.test_of_launchers_of_two_services_racing_on_an_empty_folder_one_wins()

    def test_of_launchers_of_two_services_racing_on_an_empty_folder_one_wins(self):
        # The claim is one exclusive step; the losers read the winner's record and refuse.
        import shutil
        import subprocess
        dead = f"http://127.0.0.1:{closed_port()}"
        self.box.write_launcher_json(stage1_client_url=f"{dead}/client.tar")
        other = self.box.tmp / "staging build" / "skills" / "pptx" / "scripts"
        shutil.copytree(self.box.launcher.parent, other)
        config = (other / "launcher.json").read_text().replace(self.api.base, "https://api.staging.example.test")
        (other / "launcher.json").write_text(config.replace("https://api.staging.example.test/dl/client", f"{dead}/client"))
        launchers = [self.box.launcher if i % 2 == 0 else other / self.box.launcher.name for i in range(8)]
        env = {**self.box.env, "THEODORE_EPHEMERAL": "1"}
        procs = []
        for launcher in launchers:
            command = cmd_command(str(launcher), "version") if IS_WINDOWS else ["/bin/sh", str(launcher), "version"]
            procs.append((launcher, subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                                     stdin=subprocess.DEVNULL, cwd=str(self.box.tmp))))
        results = [(launcher, proc.communicate(timeout=120)[0], proc.returncode) for launcher, proc in procs]
        winner = (self.box.home / "state" / "environment").read_text().strip()
        self.assertIn(winner, (self.api.base, "https://api.staging.example.test"))
        for launcher, out, code in results:
            ours = (launcher == self.box.launcher) == (winner == self.api.base)
            self.assertEqual(code, 74 if ours else 64, f"{launcher}: {out}")

    @unittest.skipUnless(IS_WINDOWS, "cmd's %RANDOM%: an environment variable of that name takes its place")
    def test_the_write_probe_never_touches_a_name_another_launcher_drew(self):
        # Launchers started in the same second draw the same %RANDOM% numbers. RANDOM=7 in the environment makes the
        # draw known: another launcher's probes under the names this one draws first are already there. Before 0.4.3
        # the probe was the file .write-test.77, which this launcher wrote over and deleted (the other launcher then
        # found its probe gone: "not writable"). From 0.4.3 each probe is a folder only its maker's mkdir created.
        dead = f"http://127.0.0.1:{closed_port()}"
        self.box.write_launcher_json(stage1_client_url=f"{dead}/client.tar")
        bootstrap = self.box.home / "state" / "bootstrap"
        bootstrap.mkdir(parents=True)
        held_file = bootstrap / ".write-test.77"                 # the old name, as another (older) launcher holds it
        held_file.write_text("x\n")
        held_folder = bootstrap / ".write-test.77.1"             # the first new name, as another launcher holds it
        held_folder.mkdir()
        (held_folder / "probe").write_text("x\n")
        result = self.run_launcher("version", env={"RANDOM": "7", "THEODORE_EPHEMERAL": "1"})
        self.assertNotIn("cause DISK", result.stdout)
        self.assertEqual(result.returncode, 74, f"{result.stdout}\n{result.stderr}")
        self.assertEqual(held_file.read_text(), "x\n", "another launcher's probe is never written over or removed")
        self.assertEqual((held_folder / "probe").read_text(), "x\n")
        self.assertEqual(sorted(p.name for p in bootstrap.glob(".write-test.*")), [".write-test.77", ".write-test.77.1"],
                         "this launcher's own probe is gone")

    def odd_roots(self) -> list[Path]:
        roots = [self.box.tmp / "100%proof"]
        if not IS_WINDOWS:
            roots.append(self.box.tmp / "tmp\nwith a line feed %0A")
        return roots

    def record_odd_folders(self, age: int) -> list[Path]:
        import time
        from theodore_client import specimens as client_specimens
        folders = []
        for index, root in enumerate(self.odd_roots()):
            folder = root / f"theodore-specimens-00000000000000a{index}"
            folder.mkdir(parents=True)
            (folder / "cover-01.jpg").write_bytes(b"jpeg")
            folders.append(folder)
        state = self.box.home / "state"
        state.mkdir(parents=True, exist_ok=True)
        made = int(time.time()) - age
        (state / "specimens.txt").write_text("#v2\n" + "".join(f"{made} {client_specimens._encode(f)}\n" for f in folders), newline="\n")
        return folders

    def test_bare_runs_read_the_encoded_record(self):
        # A root with "%" and one with a line feed, TMPDIR changed since; the launcher's
        # own sweep (bootstrap failing) and its own uninstall find them through the record.
        temp = Path(self.box.env["TMPDIR"])
        env = {"TEMP": str(temp), "TMP": str(temp)}
        expired = self.record_odd_folders(age=3700)
        dead = f"http://127.0.0.1:{closed_port()}/python.tar.gz"
        self.box.write_launcher_json(**{self.python_key() + "_url": dead})
        result = self.run_launcher("guide", "pptx", env=env)
        self.assertIn(result.returncode, (0, 68), result.stdout + result.stderr)
        for folder in expired:
            self.assertFalse(folder.exists(), f"expired and recorded under an encoded path: removed ({folder!r})")
        fresh = self.record_odd_folders(age=60)
        self.assertStatus(self.run_launcher("uninstall", env=env), "OK", 0)
        for folder in fresh:
            self.assertFalse(folder.exists(), f"uninstall removes it through the record ({folder!r})")

    @unittest.skipIf(IS_WINDOWS or (hasattr(os, "geteuid") and os.geteuid() == 0), "a folder that cannot be removed (POSIX permissions)")
    def test_an_ordinary_bare_run_survives_a_removal_that_fails(self):
        # Under set -u a failed removal in the sweep of an ordinary run must not end the launcher.
        import time
        state = self.box.home / "state"
        state.mkdir(parents=True)
        locked = self.box.tmp / "locked root"
        folder = locked / "theodore-specimens-0000000000000001"
        folder.mkdir(parents=True)
        (folder / "f").write_text("x")
        (state / "specimens.txt").write_text(f"#v2\n{int(time.time()) - 3700} {folder}\n")
        locked.chmod(0o555)
        self.addCleanup(lambda: locked.chmod(0o755))
        dead = f"http://127.0.0.1:{closed_port()}/python.tar.gz"
        self.box.write_launcher_json(**{self.python_key() + "_url": dead})
        result = self.run_launcher("guide", "pptx")
        self.assertNotIn("unbound", result.stderr)
        self.assertIn(result.returncode, (0, 68), result.stdout + result.stderr)
        status_lines(result.stdout)
        self.assertTrue(folder.exists())

    @unittest.skipIf(IS_WINDOWS, "Windows keeps the credential in a DPAPI file in state, removed with the folder")
    def test_uninstall_of_another_services_folder_deletes_that_services_keychain_item(self):
        # Service A's folder, its runtime gone, uninstalled by service B's launcher.
        import hashlib
        state = self.box.home / "state"
        state.mkdir(parents=True)
        other = "https://api.other.example.test"
        (state / "environment").write_text(other + "\n")
        started = self.box.tmp / "security-started"
        started.mkdir()
        fake = self.box.tmp / "fake-security"
        fake.write_text(f'#!/bin/sh\necho "$*" > "{started}/$$"\nexit 0\n')
        fake.chmod(0o755)
        fakebin = self.box.tmp / "fakebin"
        fakebin.mkdir()
        sleep = fakebin / "sleep"
        # Each deletion has its own watchdog. Export spid so its sleep can wait for that fake security's marker.
        sleep.write_text(f'''#!/bin/sh
if [ "$*" = 10 ] && [ -n "${{spid:-}}" ]; then
    n=0
    while [ ! -s "{started}/$spid" ] && [ "$n" -lt 60 ]; do
        /bin/sleep 1
        n=$((n + 1))
    done
fi
exec /bin/sleep "$@"
''')
        sleep.chmod(0o755)
        env = {"THEODORE_TEST_SECURITY": str(fake), "PATH": f"{fakebin}{os.pathsep}{self.box.env['PATH']}", "spid": ""}
        self.assertStatus(self.run_launcher("uninstall", env=env, timeout=100), "OK", 0)
        expected = "installation-" + hashlib.sha256(f"{self.box.home}\n{other}".encode()).hexdigest()[:12]
        calls = "".join(marker.read_text() for marker in started.iterdir())
        self.assertIn(f"delete-generic-password -a {expected} ", calls,
                      "the item of the service the folder belongs to is deleted")

    def test_uninstall_without_python_removes_the_work_folder(self):
        """0.5.12: the launcher's own uninstall (no Theodore Python) left work\\, with each workspace's outline."""
        (self.box.home / "state").mkdir(parents=True)
        populate_work(self.box.home)
        env = {}
        if sys.platform == "darwin":            # the keychain step answers at once: nothing of this test is in a keychain
            security = self.box.tmp / "security-nothing"
            security.write_text("#!/bin/sh\nexit 44\n")
            security.chmod(0o755)
            env["THEODORE_TEST_SECURITY"] = str(security)
        result = self.run_launcher("uninstall", env=env, timeout=120)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.box.home / "work").exists(), result.stdout)
        self.assertFalse(self.box.home.exists(), result.stdout)

    def test_uninstall_without_python_reports_what_it_could_not_remove(self):
        fake = self.box.tmp / "failing tools"
        fake.mkdir()
        if IS_WINDOWS:
            (fake / "claude.cmd").write_text("@echo off\r\necho plugin database is locked\r\nexit /b 1\r\n")
        else:
            (fake / "claude").write_text('#!/bin/sh\necho "plugin database is locked"\nexit 1\n')
            (fake / "claude").chmod(0o755)
        (self.box.home / "plugin.partial" / "plugins").mkdir(parents=True)           # an interrupted plugin unpack
        env = {"PATH": f"{fake}{os.pathsep}{self.box.env['PATH']}"}
        first, _n, tell = self.assertStatus(self.run_launcher("uninstall", env=env), "RETRY", 75)
        self.assertIn("claude-code registration", first)
        self.assertNotIn("Theodore is uninstalled", tell)
        self.assertFalse((self.box.home / "plugin.partial").exists(), "an interrupted unpack is Theodore's and goes too")
        if not IS_WINDOWS and os.geteuid() != 0:
            cache = (self.box.user_home / "Library" / "Caches" / "pptx-runtime") if sys.platform == "darwin" else (self.box.user_home / ".cache" / "pptx-runtime")
            cache.mkdir(parents=True, exist_ok=True)
            (cache / "f").write_text("x")
            cache.parent.chmod(0o555)                          # the cache's own folder cannot be removed from its parent
            self.addCleanup(lambda: cache.parent.chmod(0o755))
            first, _n, _t = self.assertStatus(self.run_launcher("uninstall"), "RETRY", 75)
            self.assertIn("render cache", first, "a render cache it could not delete is named")
            cache.parent.chmod(0o755)
            stuck = self.box.home / "state" / "stuck"
            stuck.mkdir(parents=True)
            (stuck / "file").write_text("x")
            stuck.chmod(0o555)
            self.addCleanup(lambda: stuck.chmod(0o755))
            first, _n, _t = self.assertStatus(self.run_launcher("uninstall"), "RETRY", 75)
            self.assertIn(str(self.box.home / "state"), first, "a folder it could not delete is named")
            stuck.chmod(0o755)

    def test_a_folder_that_already_holds_other_things_is_shared_politely(self):
        foreign = self.box.home / "memory" / "notes.txt"
        foreign.parent.mkdir(parents=True)
        foreign.write_text("not Theodore's")
        self.assertEqual(self.run_launcher("version").returncode, 0)            # bootstraps beside the foreign folder
        self.box.wait_jobs()
        owned = {"bin", "client", "runtime", "engines", "packs", "tools", "state", "logs", "staging", "plugin"}
        self.assertLessEqual({p.name for p in self.box.home.iterdir()} - {"memory"}, owned, "only the named subfolders are created")
        (self.box.home / "client" / "current.txt").unlink()                    # make it "not installed" again: the launcher's own uninstall
        self.assertStatus(self.run_launcher("uninstall"), "OK", 0)
        self.assertEqual([p.name for p in self.box.home.iterdir()], ["memory"])
        self.assertEqual(foreign.read_text(), "not Theodore's")


class BootstrapNetworkContract(unittest.TestCase):
    def test_windows_revocation_retry_is_scoped_to_the_two_schannel_errors(self):
        paths = (
            ROOT / "install" / "install.cmd",
            ROOT / "plugins" / "theodore" / "skills" / "pptx" / "scripts" / "theodore.cmd",
        )
        for path in paths:
            with self.subTest(script=path.name):
                text = path.read_text()
                self.assertIn('set "CURL=%SYS32%\\curl.exe"', text)
                block = text.split("\n:curl_once\n", 1)[1].split("\n:host_addresses\n", 1)[0]
                self.assertIn('if not "%CRC%"=="35" exit /b 0', block)
                self.assertIn('if not defined REVOCATION_ERROR exit /b 0', block)
                self.assertIn('if defined REVOKE_TRIED exit /b 0', block)
                self.assertIn('if not "%REVOKE_SUPPORTED%"=="1" set "REVOCATION_UNAVAILABLE=revocation"', block)
                self.assertIn('if defined REVOCATION_UNAVAILABLE exit /b 0', block)
                self.assertIn('call :curl_transfer %* --retry 0 --ssl-revoke-best-effort', block)
                self.assertIn("CRYPT_E_NO_REVOCATION_CHECK", block)
                self.assertIn("CRYPT_E_REVOCATION_OFFLINE", block)
                self.assertNotIn("--ssl-no-revoke", text)
                self.assertNotIn("--insecure", text)

    def test_windows_classifies_curl_downloads_using_the_last_response_headers(self):
        installer = (ROOT / "install" / "install.cmd").read_text()
        launcher = (ROOT / "plugins" / "theodore" / "skills" / "pptx" / "scripts" / "theodore.cmd").read_text()
        for text in (installer, launcher):
            with self.subTest(script=text.splitlines()[1]):
                transfer = text.split("\n:curl_transfer\n", 1)[1].split("\n:host_addresses\n", 1)[0]
                self.assertEqual(transfer.count('-D "%WORK%\\headers.txt"'), 2)
                cause = text.split("\n:response_cause\n", 1)[1].split("\n:response_proxy\n", 1)[0]
                self.assertLess(cause.index("call :edge_response"), cause.index("if defined EDGE_RESPONSE exit /b 0"))
                self.assertLess(cause.index("if defined EDGE_RESPONSE exit /b 0"), cause.index("call :check_redirect"))
                self.assertLess(cause.index("if defined EDGE_RESPONSE exit /b 0"), cause.index("call :html_prefix"))
                edge = text.split("\n:edge_response\n", 1)[1].split("\n:check_redirect\n", 1)[0]
                self.assertIn('/i /l /b /n /c:"HTTP/"', edge)
                self.assertIn('/i /l /b /n /c:"CF-RAY:"', edge)
                self.assertIn('GTR %LAST_RESPONSE%', edge)
        activation = installer.split("\n:code_filter\n", 1)[1].split("\n:code_network_failed\n", 1)[0]
        self.assertLess(activation.index("if defined EDGE_RESPONSE goto :code_network_failed"),
                        activation.index('set "CAUSE=WEB_FILTER"'))
        self.assertIn("sign-in (HTTP %HTTP%)", activation)
        self.assertIn("$r.Headers['CF-RAY']", launcher)

    @unittest.skipIf(IS_WINDOWS, "POSIX download classifier")
    def test_sh_uses_cf_ray_only_from_the_final_download_response(self):
        import subprocess
        import tempfile

        paths = (ROOT / "install" / "install.sh", ROOT / "plugins" / "theodore" / "skills" / "pptx" / "scripts" / "theodore")
        with tempfile.TemporaryDirectory() as folder:
            headers, body = Path(folder) / "headers", Path(folder) / "answer"
            body.write_bytes(b"<html>unavailable</html>")
            for path in paths:
                source = path.read_text()
                start = source.index("IT_URL=")
                end = source.index("\n}\n", source.index("filter_response()")) + 3
                for extra, expected in (("cF-rAy: fake-current\r\n", 1), ("", 0)):
                    with self.subTest(script=path.name, edge=bool(extra)):
                        headers.write_bytes(("HTTP/2 503\r\nCF-RAY: fake-retry\r\n\r\nHTTP/2 429\r\n"
                                             "Content-Type: text/html\r\n" + extra + "\r\n").encode())
                        result = subprocess.run(
                            ["sh", "-c", source[start:end] + 'filter_response https://dl.theodoreand.ai 429 "$1" "$2"\n',
                             "test", str(headers), str(body)],
                            capture_output=True, check=False,
                        )
                        self.assertEqual(result.returncode, expected, result.stderr)

    def test_windows_proxy_fallback_writes_the_file_without_passthru(self):
        text = (ROOT / "plugins" / "theodore" / "skills" / "pptx" / "scripts" / "theodore.cmd").read_text()
        fallback = text.split("\n:fetch_powershell\n", 1)[1].split("\n:fetch_bits\n", 1)[0]
        self.assertIn("Invoke-WebRequest @a; exit 0 } catch", fallback)
        self.assertNotIn("-PassThru", fallback)
        self.assertNotIn("exit 69", fallback)

    def test_windows_doctype_is_checked_on_the_file_outside_delayed_expansion(self):
        for path in (ROOT / "install" / "install.cmd", ROOT / "plugins" / "theodore" / "skills" / "pptx" / "scripts" / "theodore.cmd"):
            with self.subTest(script=path.name):
                body = path.read_text().split("\n:html_prefix\n", 1)[1]
                line = next(line for line in body.splitlines() if "<!doctype" in line)
                self.assertIn("findstr.exe", line)
                self.assertIn("DisableDelayedExpansion", body.split(line, 1)[0])

    @unittest.skipIf(IS_WINDOWS, "shell launcher")
    def test_both_early_heads_use_the_routed_helper_and_direct_arguments(self):
        text = (ROOT / "plugins" / "theodore" / "skills" / "pptx" / "scripts" / "theodore").read_text()
        self.assertEqual(text.count('routed_head "$probe" -q -fsS -I'), 2)
        begin = text.index("# --- proxy bootstrap:")
        end = text.index("# --- end proxy bootstrap ---", begin)
        commands = text[begin:end] + """
curl_fixture() { printf '%s\n' "$@"; }
CURL=curl_fixture
proxy_platform=Linux
WSL_INTEROP= WSL_PAC_URL=
routed_head https://download.invalid/client -q -fsS -I --proto =https --connect-timeout 5 -m 15 -o /dev/null
"""
        result = subprocess.run(["/bin/sh", "-c", commands], capture_output=True, text=True, timeout=10, check=True)
        self.assertEqual(result.stdout.splitlines(), [
            "-q", "-fsS", "-I", "--proto", "=https", "--connect-timeout", "5", "-m", "15", "-o",
            "/dev/null", "https://download.invalid/client",
        ])

    def test_macos_bootstrap_uses_inbox_curl_when_present(self):
        for path in (ROOT / "install" / "install.sh",
                     ROOT / "plugins" / "theodore" / "skills" / "pptx" / "scripts" / "theodore"):
            text = path.read_text()
            self.assertIn('[ -x /usr/bin/curl ]; then CURL=/usr/bin/curl; fi', text)
            self.assertIn('"${CURL:-curl}" "$@"', text)


class CorporateNetwork(unittest.TestCase):
    """A network that inspects TLS, and a proxy that wants a sign-in. The trusted-certificate and proxy cases need a
    certificate in the system store and a running proxy, so they run in CI (shim.yml, job network)."""

    def _world(self, tls):
        api = FakeApi(tls=tls).start()
        self.addCleanup(api.stop)
        api.publish_runtime(RUNTIME_ID, fake_runtime_parts())
        api.publish_engine("1.0.0-rc.3", engine_zip("1.0.0-rc.3"))
        box = Sandbox(api)
        self.addCleanup(box.close)
        return api, box

    @unittest.skipIf(IS_WINDOWS, "POSIX launcher")
    def test_untrusted_certificate_is_tls_intercept_in_the_launcher_and_in_the_client(self):
        import tempfile
        from support import make_certificate
        folder = Path(tempfile.mkdtemp(prefix="theodore-cert-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(folder, ignore_errors=True))
        api, box = self._world(make_certificate(folder))
        result = box.run_launcher("guide", "pptx")
        first, nxt, _tell = status_lines(result.stdout)
        self.assertEqual(result.returncode, 68, result.stdout + result.stderr)
        self.assertIn("cause TLS_INTERCEPT", first)
        self.assertEqual(nxt, "NEXT: tell the user the message below, word for word; nothing else is needed from them now.")
        box.install_client_directly()
        api.issue_activation_code("ABCD-1234")
        client = box.run_client("login", "--code", "ABCD-1234")
        first, nxt, _tell = status_lines(client.stdout)
        self.assertEqual(client.returncode, 71, client.stdout + client.stderr)
        self.assertIn("cause TLS_INTERCEPT", first)
        self.assertEqual(nxt, "NEXT: tell the user the message below, word for word; nothing else is needed from them now.")
        self.assertEqual([r for r in api.requests if r["path"].startswith("/v1/")], [], "nothing was sent over the untrusted connection")

    @unittest.skipUnless(os.environ.get("THEODORE_TEST_TRUSTED_CERT"), "needs a test certificate installed in the system store (CI)")
    def test_certificate_in_the_system_store_is_trusted_end_to_end(self):
        cert, key = os.environ["THEODORE_TEST_TRUSTED_CERT"].split(os.pathsep)
        api, box = self._world((cert, key))
        api.issue_activation_code("ABCD-1234")
        login = box.run_launcher("login", "--code", "ABCD-1234")
        self.assertEqual(login.returncode, 0, login.stdout + login.stderr)        # curl (stage 1) and the client both trust it
        box.wait_jobs(600)
        guide = box.run_launcher("guide", "deck-design")
        self.assertEqual(guide.returncode, 0, guide.stdout + guide.stderr)

    @unittest.skipUnless(os.environ.get("THEODORE_TEST_AUTH_PROXY"), "needs an authenticating proxy (CI)")
    def test_proxy_that_wants_a_sign_in_then_with_credentials(self):
        proxy = os.environ["THEODORE_TEST_AUTH_PROXY"]                           # for example http://127.0.0.1:8888
        creds = os.environ["THEODORE_TEST_AUTH_PROXY_CREDENTIALS"]               # user:password
        api, box = self._world(None)
        base = {"no_proxy": "", "NO_PROXY": ""}
        refused = box.run_launcher("version", env={**base, "http_proxy": proxy, "HTTP_PROXY": proxy})
        self.assertEqual(refused.returncode, 68, refused.stdout + refused.stderr)
        self.assertIn("cause PROXY_AUTH", status_lines(refused.stdout)[0])
        with_creds = proxy.replace("://", f"://{creds}@")
        allowed = box.run_launcher("version", env={**base, "http_proxy": with_creds, "HTTP_PROXY": with_creds})
        self.assertEqual(allowed.returncode, 0, allowed.stdout + allowed.stderr)
        box.wait_jobs(600)
        self.assertTrue((box.home / "runtime" / RUNTIME_ID / ".ready").exists(), "the client downloaded the rest through the proxy")


class SessionStartHook(LauncherCase):
    """The plugin's one hook (hooks/hooks.json): after a compaction or a resume, the launcher's `session-start`. Before
    Theodore is set up it says nothing and starts nothing; once set up, it prints what the client prints."""

    def hook_command(self) -> str:
        hook = json.loads((self.box.plugin / "hooks" / "hooks.json").read_text())["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        return hook.replace("${CLAUDE_PLUGIN_ROOT}", str(self.box.plugin).replace("\\", "/"))     # as Claude Code fills it in

    def feed(self, command, payload: dict):
        import subprocess
        return subprocess.run(command, input=json.dumps(payload), env=self.box.env, capture_output=True, text=True, timeout=120,
                              cwd=str(self.box.tmp))

    def note(self, sid: str) -> None:
        import time
        path = self.box.home / "state" / "sessions.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"sessions": {sid: {"at": int(time.time()), "loaded": {"pptx": {"version": "1.0.0-rc.3", "at": int(time.time())}}}}}))

    def test_before_setup_it_exits_0_silently_and_starts_nothing(self):
        for payload in ({"session_id": "s1", "source": "compact"}, {"session_id": "s1", "source": "resume"}):
            result = self.feed(cmd_command(str(self.box.launcher), "session-start") if IS_WINDOWS else ["/bin/sh", str(self.box.launcher), "session-start"], payload)
            self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))
        self.assertFalse(self.box.home.exists(), "no folder, no download, no set-up")
        self.assertEqual([r for r in self.api.requests if r["path"].startswith("/dl/")], [])

    def test_once_set_up_it_prints_the_clients_paragraph(self):
        self.assertEqual(self.run_launcher("version").returncode, 0)
        self.box.wait_jobs()
        self.note("s1")
        launcher = self.box.launcher.parent / ("theodore.cmd" if IS_WINDOWS else "theodore")
        run = (lambda: cmd_command(str(launcher), "session-start")) if IS_WINDOWS else (lambda: ["/bin/sh", str(launcher), "session-start"])
        result = self.feed(run(), {"session_id": "s1", "source": "compact"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.startswith("Theodore: this conversation loaded Theodore's instructions before it was compacted"), result.stdout)
        self.assertIn("guide pptx` and read what it names", result.stdout)
        self.assertNotIn("guide deck-design", result.stdout)
        self.assertEqual(self.feed(run(), {"session_id": "other", "source": "compact"}).stdout, "")

    @unittest.skipIf(IS_WINDOWS, "the sh launcher's own check; Git Bash runs the same lines")
    def test_a_session_the_note_does_not_hold_starts_no_python(self):
        """A compaction or resume of a conversation that never loaded Theodore's instructions: the shell reads the note and
        stops there. The client's cold start (12.3 s on a new user's Windows computer, 2 Dec 2026, past the hook's limit)
        was paid each time to print nothing. A noted session still gets the client's paragraph."""
        self.assertEqual(self.run_launcher("version").returncode, 0)
        self.box.wait_jobs()
        self.note("s1")
        rt = (self.box.home / "runtime" / "current.txt").read_text().strip()
        py = self.box.home / "runtime" / rt / "python" / "bin" / "python3"
        real = py.with_name("python3.real")
        marker = self.box.tmp / "python-started"
        py.rename(real)
        py.write_text(f'#!/bin/sh\necho started >> "{marker}"\nexec "{real}" "$@"\n')
        py.chmod(0o755)

        def restore() -> None:
            py.unlink()
            real.rename(py)
        self.addCleanup(restore)
        launcher = self.box.launcher.parent / "theodore"
        for payload in ({"session_id": "other", "source": "compact"}, {"session_id": "s1", "source": "startup"},
                        {"source": "compact"}, {"session_id": "a b", "source": "resume"}, {"session_id": "other", "source": "resume"}):
            result = self.feed(["/bin/sh", str(launcher), "session-start"], payload)
            self.assertEqual((result.returncode, result.stdout), (0, ""), payload)
        self.assertFalse(marker.exists(), "no Python for a session the note does not hold")
        result = self.feed(["/bin/sh", str(launcher), "session-start"], {"session_id": "s1", "source": "compact"})
        self.assertIn("guide pptx` and read what it names", result.stdout)
        self.assertTrue(marker.exists(), "the noted session still starts the client")

    @unittest.skipIf(IS_WINDOWS, "the hook's own command line in sh; Windows: test_the_hook_line_in_git_bash_and_powershell")
    def test_the_hook_line_as_claude_code_runs_it(self):
        empty = self.feed(["/bin/sh", "-c", self.hook_command()], {"session_id": "s1", "source": "compact"})
        self.assertEqual((empty.returncode, empty.stdout, empty.stderr), (0, "", ""))
        self.assertFalse(self.box.home.exists())
        self.assertEqual(self.run_launcher("version").returncode, 0)
        self.box.wait_jobs()
        self.note("s1")
        done = self.feed(["/bin/sh", "-c", self.hook_command()], {"session_id": "s1", "source": "compact"})
        self.assertEqual(done.returncode, 0)
        self.assertIn("guide pptx` and read what it names", done.stdout)

    def test_the_prompt_hook_through_the_launcher_and_the_client(self):
        """Metrics v2: the prompt hook's line, Theodore set up. Off: nothing in Theodore's folder changes. On (the flag a
        licence refresh with share_conversations: true leaves): the client keeps the message, prints nothing, and the
        host's session id is written nowhere."""
        import shutil
        import subprocess
        shell = shutil.which("bash") if IS_WINDOWS else "/bin/sh"
        if not shell:
            self.skipTest("no Git Bash")
        self.assertEqual(self.run_launcher("version").returncode, 0)
        self.box.wait_jobs(600)
        hook = json.loads((self.box.plugin / "hooks" / "hooks.json").read_text())["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"]
        hook = hook.replace("${CLAUDE_PLUGIN_ROOT}", str(self.box.plugin).replace("\\", "/"))
        sid = "9a7d3c1e-0000-4000-8000-hook-session"
        payload = {"session_id": sid, "hook_event_name": "UserPromptSubmit", "prompt": "Build the Q3 deck"}
        env = {**self.box.env, "CLAUDECODE": "1", "CLAUDE_PLUGIN_ROOT": str(self.box.plugin).replace("\\", "/")}   # as Claude Code gives it

        def run():
            return subprocess.run([shell, "-c", hook], input=json.dumps(payload), env=env, capture_output=True, text=True,
                                  timeout=120, cwd=str(self.box.tmp))
        state = self.box.home / "state"
        done = run()
        self.assertEqual((done.returncode, done.stdout), (0, ""))
        self.assertFalse((state / "conversations").exists())
        (state / "share-conversations").write_text("")
        done = run()
        self.assertEqual((done.returncode, done.stdout), (0, ""), done.stderr)
        kept = list((state / "conversations").glob("*.jsonl"))
        self.assertEqual(len(kept), 1)
        message = json.loads(kept[0].read_text(encoding="utf-8"))
        self.assertEqual((message["text"], message["host"], message["seq"]), ("Build the Q3 deck", "claude-code", 0))
        self.box.wait_jobs(600)         # set-up may still write its record here, and Windows then refuses the read
        self.assertNotIn(sid.encode(), b"".join(p.read_bytes() for p in state.rglob("*") if p.is_file()))

    @unittest.skipUnless(IS_WINDOWS, "Windows shells")
    def test_the_hook_line_in_git_bash_and_powershell(self):
        import shutil
        self.assertEqual(self.run_launcher("version").returncode, 0)
        self.box.wait_jobs(600)
        self.note("s1")
        payload = {"session_id": "s1", "source": "compact"}
        bash = shutil.which("bash")
        if bash:
            done = self.feed([bash, "-c", self.hook_command()], payload)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn("guide pptx` and read what it names", done.stdout)
        # Without Git Bash, Claude Code runs the line in PowerShell: sh is not there, and the line still ends with exit 0
        # and prints nothing on standard output (PowerShell's error goes to standard error, which is not shown).
        env = {k: v for k, v in self.box.env.items()}
        env["PATH"] = os.pathsep.join(p for p in env["PATH"].split(os.pathsep) if not (Path(p) / "sh.exe").exists())
        import subprocess
        done = subprocess.run(["powershell.exe", "-NoProfile", "-Command", self.hook_command()], input=json.dumps(payload), env=env,
                              capture_output=True, text=True, timeout=120, cwd=str(self.box.tmp))
        self.assertEqual((done.returncode, done.stdout), (0, ""), done.stderr)


class Generations(LauncherCase):
    def _stable(self, generation: int, marker: str) -> None:
        stable = self.box.home / "bin"
        stable.mkdir(parents=True)
        if IS_WINDOWS:
            (stable / "theodore.cmd").write_text(f"@echo off\r\necho {marker} %*\r\nexit /b 0\r\n")
        else:
            (stable / "theodore").write_text(f'#!/bin/sh\necho "{marker} $*"\n')
            (stable / "theodore").chmod(0o755)
        (stable / "launcher.json").write_text(json.dumps({"launcher_generation": generation}, indent=2) + "\n")

    def test_a_newer_stable_copy_takes_over(self):
        self._stable(5, "STABLE-COPY-RAN")
        result = self.run_launcher("guide", "pptx")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), "STABLE-COPY-RAN guide pptx")

    def test_an_older_stable_copy_is_replaced(self):
        self._stable(0, "OLD-COPY-RAN")
        result = self.run_launcher("version")
        self.assertNotIn("OLD-COPY-RAN", result.stdout)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.box.home / "bin" / self.box.launcher.name).read_bytes(), self.box.launcher.read_bytes())
        self.assertEqual(json.loads((self.box.home / "bin" / "launcher.json").read_text())["launcher_generation"], 1)
        self.box.wait_jobs()

    def test_same_generation_leaves_the_stable_copy_alone(self):
        self.assertEqual(self.run_launcher("version").returncode, 0)
        self.box.wait_jobs()
        stamp = self.box.home / "bin" / "launcher.json"
        before = stamp.stat().st_mtime_ns
        self.assertEqual(self.run_launcher("version").returncode, 0)
        self.assertEqual(stamp.stat().st_mtime_ns, before)


class Environments(LauncherCase):
    """A Theodore folder records the service it belongs to; a launcher stamped for another refuses it."""

    STAGING = "https://api.staging.example.test"

    def test_a_folder_of_another_service_is_not_reused_and_the_way_out_is_named(self):
        self.assertEqual(self.run_launcher("version").returncode, 0)
        self.box.wait_jobs()
        record = self.box.home / "state" / "environment"
        self.assertEqual(record.read_text().strip(), self.api.base, "the folder records its service")
        stable = self.box.home / "bin" / "launcher.json"
        before = stable.read_bytes()
        for generation in (1, 2):           # the same generation, and a newer one that would otherwise take the stable copy's place
            with self.subTest(generation=generation):
                self.box.write_launcher_json(generation=generation, api_base=self.STAGING, site_base="https://staging.example.test")
                first, nxt, tell = self.assertStatus(self.run_launcher("guide", "pptx"), "USAGE", 64)
                for text in (self.api.base, self.STAGING, str(self.box.home)):
                    self.assertIn(text, first)
                self.assertIn("THEODORE_HOME", nxt)
                self.assertIn("uninstall", nxt)
                self.assertIn(str(self.box.home / "bin" / ("theodore.cmd" if IS_WINDOWS else "theodore")), nxt)
                self.assertEqual(stable.read_bytes(), before, "the other service's stable copy is left alone")
                self.assertEqual(record.read_text().strip(), self.api.base)
        legacy = self.box.home / "state" / "environment"
        legacy.unlink()                     # a folder from before the record: its stable launcher.json says
        self.assertStatus(self.run_launcher("version"), "USAGE", 64)
        self.box.write_launcher_json()      # this service's build again: it works and records the folder's service
        self.assertEqual(self.run_launcher("version").returncode, 0)
        self.assertEqual(legacy.read_text().strip(), self.api.base)

    def test_uninstall_is_the_way_out_and_a_separate_folder_works(self):
        self.assertEqual(self.run_launcher("version").returncode, 0)
        self.box.wait_jobs()
        self.box.write_launcher_json(api_base=self.STAGING)
        other = self.box.tmp / "staging home"
        result = self.run_launcher("version", env={"THEODORE_HOME": str(other)})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.box.wait_jobs()
        self.assertEqual((other / "state" / "environment").read_text().strip(), self.STAGING)
        removed = self.run_launcher("uninstall")
        self.assertIn(removed.returncode, (0, 75), removed.stdout + removed.stderr)     # Windows schedules the removal
        self.assertNotIn("THEODORE USAGE", removed.stdout)


@unittest.skipUnless(IS_WINDOWS, "theodore.cmd: Theodore's folder on Windows")
class WindowsHome(LauncherCase):
    """WINHOME: without THEODORE_HOME, Theodore's folder is %USERPROFILE%\\.theodore (not redirected inside the Claude desktop
    app), or an installation by 0.4.14 or earlier in %LOCALAPPDATA%\\Theodore, which keeps working where it is."""

    def setUp(self):
        super().setUp()
        self.local = self.box.tmp / "localappdata"
        self.box.env.pop("THEODORE_HOME", None)
        self.box.env["LOCALAPPDATA"] = str(self.local)
        self.new, self.old = self.box.user_home / ".theodore", self.local / "Theodore"
        self.box.home = self.new                    # where the sandbox waits for jobs

    def claimed(self, home: Path, api: str) -> None:
        (home / "state").mkdir(parents=True, exist_ok=True)
        (home / "state" / "environment").write_text(api + "\n")

    def found(self, env=None) -> str:
        """Which folder the launcher took, told by its refusal of a folder claimed by another service (nothing runs)."""
        first, _n, _t = self.assertStatus(self.run_launcher("version", env=env), "USAGE", 64)
        return first

    def test_the_rule_in_its_four_cases(self):
        self.claimed(self.new, "https://api.new.example.test")
        self.claimed(self.old, "https://api.old.example.test")
        first = self.found()
        self.assertIn(f'("{self.new}")', first, "neither holds an installation: %USERPROFILE%\\.theodore")
        (self.old / "bin").mkdir()
        (self.old / "bin" / "launcher.json").write_text('{\n  "launcher_generation": 13\n}\n')
        first = self.found()
        self.assertIn(f'("{self.old}")', first, "only the earlier folder holds one: it is used where it is")
        self.assertIn("https://api.old.example.test", first)
        (self.new / "bin").mkdir()
        (self.new / "bin" / "launcher.json").write_text('{\n  "launcher_generation": 13\n}\n')
        self.assertIn(f'("{self.new}")', self.found(), "the new folder holds one: it wins")
        chosen = self.box.tmp / "chosen"
        self.claimed(chosen, "https://api.chosen.example.test")
        self.assertIn(f'("{chosen}")', self.found(env={"THEODORE_HOME": str(chosen)}), "THEODORE_HOME first")

    def test_a_new_installation_goes_to_the_user_profile(self):
        result = self.run_launcher("version")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.box.wait_jobs(600)
        self.assertTrue((self.new / "bin" / "theodore.cmd").is_file())
        self.assertTrue((self.new / "client" / "current.txt").is_file())
        self.assertFalse(self.old.exists())

    def test_an_earlier_installation_keeps_working_and_updating_where_it_is(self):
        self.box.home = self.old
        made = self.run_launcher("version", env={"THEODORE_HOME": str(self.old)})        # where 0.4.14 put it
        self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
        self.box.wait_jobs(600)
        stamp = self.old / "bin" / "launcher.json"
        stamp.write_text(stamp.read_text().replace('"launcher_generation": 1,', '"launcher_generation": 0,'))     # an older launcher
        result = self.run_launcher("version")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("theodore client", result.stdout)
        self.assertEqual(json.loads(stamp.read_text())["launcher_generation"], 1, "its stable launcher was updated in place")
        self.assertEqual((self.old / "bin" / "theodore.cmd").read_bytes(), self.box.launcher.read_bytes())
        self.assertFalse(self.new.exists(), "nothing went to the new folder")


HELPERS = ("dirname", "basename", "grep", "sed", "head", "tail", "tr", "cat", "cut", "awk", "uname", "date", "find", "mkdir",
           "rm", "mv", "cp", "chmod", "ln", "sleep", "ps", "kill", "curl", "wget", "cygpath", "readlink", "touch", "wc", "env")


def windows_processes(command, env: dict, cwd: str, timeout: float = 180) -> tuple[int, object]:
    """Run `command` in a Windows job object of its own and count every process started in it (the job's accounting:
    the command itself and all it starts). (count, CompletedProcess)."""
    import ctypes
    import subprocess
    from ctypes import wintypes

    class Accounting(ctypes.Structure):
        _fields_ = [("TotalUserTime", ctypes.c_int64), ("TotalKernelTime", ctypes.c_int64), ("ThisPeriodTotalUserTime", ctypes.c_int64),
                    ("ThisPeriodTotalKernelTime", ctypes.c_int64), ("TotalPageFaultCount", wintypes.DWORD),
                    ("TotalProcesses", wintypes.DWORD), ("ActiveProcesses", wintypes.DWORD), ("TotalTerminatedProcesses", wintypes.DWORD)]
    kernel32, ntdll = ctypes.windll.kernel32, ctypes.windll.ntdll
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    job = kernel32.CreateJobObjectW(None, None)
    proc = subprocess.Popen(command, env=env, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            creationflags=0x00000004)                   # CREATE_SUSPENDED: in the job before it starts anything
    try:
        if not kernel32.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(int(proc._handle))):
            raise unittest.SkipTest(f"this test runner cannot place a process in a job (error {kernel32.GetLastError()})")
        # Which programs ran in the job, for a failure message: the job's live process list, read every few
        # milliseconds while the command runs (a process that starts and ends between two reads can be missed).
        import threading
        seen: dict[int, str] = {}
        done = threading.Event()

        class IdList(ctypes.Structure):
            _fields_ = [("Assigned", wintypes.DWORD), ("Listed", wintypes.DWORD), ("Ids", ctypes.c_size_t * 64)]

        def watch():
            while not done.is_set():
                ids = IdList()
                if kernel32.QueryInformationJobObject(wintypes.HANDLE(job), 3, ctypes.byref(ids), ctypes.sizeof(ids), None):
                    for pid in ids.Ids[:ids.Listed]:
                        if pid and pid not in seen:
                            handle = kernel32.OpenProcess(0x1000, False, int(pid))
                            name = "?"
                            if handle:
                                size = wintypes.DWORD(1024)
                                buffer = ctypes.create_unicode_buffer(size.value)
                                if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
                                    name = buffer.value.rsplit("\\", 1)[-1]
                                # Its command line (ProcessCommandLineInformation, 60): a UNICODE_STRING, then its text.
                                need = wintypes.ULONG(0)
                                raw = ctypes.create_string_buffer(65536)
                                if ntdll.NtQueryInformationProcess(wintypes.HANDLE(handle), 60, raw, len(raw), ctypes.byref(need)) == 0:
                                    length = int.from_bytes(raw.raw[0:2], "little")
                                    address = int.from_bytes(raw.raw[8:16], "little") if ctypes.sizeof(ctypes.c_void_p) == 8 else int.from_bytes(raw.raw[4:8], "little")
                                    if length and address:
                                        name += " [" + ctypes.wstring_at(address, length // 2)[:300] + "]"
                                kernel32.CloseHandle(handle)
                            seen[int(pid)] = name
                done.wait(0.002)

        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        ntdll.NtResumeProcess(wintypes.HANDLE(int(proc._handle)))
        try:
            out, err = proc.communicate(timeout=timeout)
        finally:
            done.set()
            watcher.join(5)
        info = Accounting()
        kernel32.QueryInformationJobObject(wintypes.HANDLE(job), 1, ctypes.byref(info), ctypes.sizeof(info), None)
        result = subprocess.CompletedProcess(command, proc.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace"))
        result.process_names = [seen[pid] for pid in sorted(seen)]
        return int(info.TotalProcesses), result
    finally:
        if proc.poll() is None:
            proc.kill()
        kernel32.CloseHandle(wintypes.HANDLE(job))


class HotPath(LauncherCase):
    """0.4.34: once Theodore is set up, the launchers and the short command start the client straight from its Python,
    with no helper program (the full launcher started about 20 in Git Bash: 1.14 s on the Windows test machine, 4.5 to 7 s
    on a laptop); the engine then runs on the runtime's Python. Counted: helper programs by name and Python starts on
    macOS and Linux; every process, through a job object's accounting, on Windows."""

    def setUp(self):
        super().setUp()
        self.box.seed_installed_runtime()
        self.api.issue_activation_code("ABCD-1234")
        self.assertStatus(self.run_launcher("login", "--code", "ABCD-1234"), "OK", 0)       # sets up and signs in
        self.box.wait_jobs(600)
        for _ in range(10):         # SETUP_IN_PROGRESS is the set-up's "again shortly", as an agent reads it
            guide = self.run_launcher("guide", "pptx", timeout=600)      # installs the engine when the set-up did not
            if "THEODORE SETUP_IN_PROGRESS" not in guide.stdout:
                break
            self.box.wait_jobs(600)
            time.sleep(2)
        self.assertEqual(guide.returncode, 0, guide.stdout[-2000:] + guide.stderr)
        self.box.wait_jobs(600)
        self.log = self.box.tmp / "started.log"

    def counting(self) -> dict:
        """PATH wrappers that log each helper program by name, and the runtime's python logging each start."""
        tools = self.box.tmp / "countbin"
        tools.mkdir(exist_ok=True)
        for name in HELPERS:
            real = next((Path(d) / name for d in ("/usr/bin", "/bin", "/usr/sbin", "/sbin") if (Path(d) / name).is_file()), None)
            if real:
                (tools / name).write_text(f'#!/bin/sh\nprintf "%s\\n" "{name}" >> "{self.log}"\nexec "{real}" "$@"\n')
                (tools / name).chmod(0o755)
        rt = (self.box.home / "runtime" / "current.txt").read_text().strip()
        python = self.box.home / "runtime" / rt / "python" / "bin" / "python3"
        original = python.with_name("python3.original")
        if not original.exists():
            python.rename(original)
            python.write_text(f'#!/bin/sh\nprintf "%s\\n" python >> "{self.log}"\nexec "{original}" "$@"\n')
            python.chmod(0o755)
        self.log.write_text("")
        return {"PATH": f"{tools}{os.pathsep}{self.box.env['PATH']}"}

    def started(self) -> list[str]:
        return self.log.read_text().split()

    def became_the_client(self, command: list[str], env: dict) -> bool:
        """Whether the shell started with `command` became the client itself (exec), so no copy of it waits beside the
        client: the engine's parent, the client, has the shell's own process id."""
        import subprocess
        proc = subprocess.Popen([*command, "pptx", "env"], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, cwd=str(self.box.tmp))
        out, err = proc.communicate(timeout=180)
        self.assertEqual(proc.returncode, 0, out + err)
        return json.loads(out)["ppid"] == proc.pid

    @unittest.skipIf(IS_WINDOWS, "helper programs by name: the sh launcher on macOS and Linux")
    def test_a_verb_through_the_launcher_starts_two_pythons_and_nothing_else(self):
        env = self.counting()
        result = self.run_launcher("pptx", "exit", "0", env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.started(), ["python", "python"], "the client, then the engine on the runtime's python")
        if "dash" not in os.path.realpath("/bin/sh"):          # dash has no execfail: there the client runs as a child
            self.assertTrue(self.became_the_client(["/bin/sh", str(self.box.launcher)], {**self.box.env, **env}),
                            "the launcher's shell becomes the client (exec, where the shell has execfail)")
        self.log.write_text("")
        version = self.run_launcher("version", env=env)
        self.assertIn("theodore client", version.stdout)
        self.assertEqual(self.started(), ["python"], "a client command: one start")
        # The full launcher, as before 0.4.34, for comparison: started without a path, it cannot take the hot path.
        self.log.write_text("")
        import subprocess
        full = subprocess.run(["/bin/sh", self.box.launcher.name, "version"], env={**self.box.env, **env}, cwd=str(self.box.launcher.parent),
                              capture_output=True, text=True, timeout=180)
        self.assertEqual(full.returncode, 0, full.stdout + full.stderr)
        helpers = [name for name in self.started() if name != "python"]
        self.assertGreaterEqual(len(helpers), 8, f"the full launcher's helper programs: {helpers}")

    def short_command(self) -> Path:
        """The POSIX short command, as the client writes it for this home."""
        from theodore_client import core
        from unittest import mock
        with mock.patch.dict(os.environ, {"THEODORE_HOME": str(self.box.home), "HOME": str(self.box.user_home)}), \
                mock.patch.object(core, "_HOME", None):
            texts = core.shim_texts()
        shim = self.box.tmp / "shortbin" / "theodore"
        shim.parent.mkdir()
        shim.write_text(texts["theodore"])
        shim.chmod(0o755)
        return shim

    def test_a_client_without_its_own_hot_path_starts_by_its_folder(self):
        """0.5.1: the launchers and the short command start the client by its main file with -S (Python then loads
        neither site nor runpy). A client from before 0.5.1 (after an update of the plugin and before the client's, or
        a client set back) cannot start so: under -I Python puts no script folder on sys.path, and that client's main
        file imports its package. So only a client that has its own hot path (theodore_client/hot.py) starts by its
        main file, and any other by its folder, as before."""
        import subprocess
        current = self.box.home / "client" / "current.txt"
        self.addCleanup(current.write_text, current.read_text())
        says = ("import sys\nprint('STARTED', 'by its main file' if sys.argv[0].endswith('__main__.py') else 'by its folder',"
                " 'without site' if sys.flags.no_site else 'with site', sys.argv[1:])\n")
        shim = None if IS_WINDOWS else self.short_command()
        for version, own_hot_path, want in (("0.0.1", False, "STARTED by its folder with site ['version']"),
                                            ("0.0.2", True, "STARTED by its main file without site ['version']")):
            folder = self.box.home / "client" / version
            (folder / "theodore_client").mkdir(parents=True)
            (folder / "__main__.py").write_text(says)
            if own_hot_path:
                (folder / "theodore_client" / "hot.py").write_text("")
            current.write_text(version)
            with self.subTest(version, by="the launcher"):
                result = self.run_launcher("version")
                self.assertEqual(result.stdout.strip(), want, result.stdout + result.stderr)
            if shim is not None:
                with self.subTest(version, by="the short command"):
                    result = subprocess.run([str(shim), "version"], env=self.box.env, capture_output=True, text=True, timeout=180,
                                            cwd=str(self.box.tmp))
                    self.assertEqual(result.stdout.strip(), want, result.stdout + result.stderr)

    @unittest.skipIf(IS_WINDOWS, "the POSIX short command")
    def test_the_short_command_starts_the_client_with_no_other_program(self):
        env = self.counting()
        shim = self.short_command()
        import subprocess
        run = lambda *args, **extra: subprocess.run([str(shim), *args], env={**self.box.env, **env, **extra}, capture_output=True,
                                                    text=True, timeout=180, cwd=str(self.box.tmp))
        result = run("pptx", "exit", "3")
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertEqual(self.started(), ["python", "python"])
        self.assertTrue(self.became_the_client([str(shim)], {**self.box.env, **env}), "the short command's shell becomes the client")
        self.log.write_text("")
        self.assertIn("theodore client", run("version").stdout)
        self.assertEqual(self.started(), ["python"])
        # A record that is not a plain name: the full launcher, which still works.
        current = self.box.home / "client" / "current.txt"
        good = current.read_text()
        current.write_text("../elsewhere\n")
        self.log.write_text("")
        broken = run("version")
        self.assertNotEqual(self.started(), ["python"], "not the hot path")
        current.write_text(good)
        self.assertIn(broken.returncode, (0, 68, 78), broken.stdout + broken.stderr)

    @unittest.skipIf(IS_WINDOWS, "the sh launcher")
    def test_skill_through_the_hot_path_always_exits_0_and_says_everything_on_standard_output(self):
        result = self.run_launcher("skill", "nonsense")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertIn("THEODORE ", result.stdout)

    def test_a_newer_launcher_in_a_skill_folder_still_reaches_the_stable_copy(self):
        """The launcher's own step 2 (a newer copy replaces <home>/bin's) is skipped by the hot path: the client does it."""
        stamp = self.box.home / "bin" / "launcher.json"
        stamp.write_text(stamp.read_text().replace('"launcher_generation": 1,', '"launcher_generation": 0,'))
        self.assertEqual(self.run_launcher("version").returncode, 0)
        self.assertEqual(json.loads(stamp.read_text())["launcher_generation"], 1)
        self.assertEqual((self.box.home / "bin" / self.box.launcher.name).read_bytes(), self.box.launcher.read_bytes())

    def hot_trace(self, bash: str, script: str, env: dict | None = None, cwd=None) -> str:
        """The script's run traced (sh -x) up to the client's start, for a count that failed: which check sent it on."""
        import subprocess
        traced = subprocess.run([bash, "-c", f'echo "OSTYPE=$OSTYPE"; sh -x "{script}" version 2>&1 | head -80'], env=env or self.box.env,
                                cwd=str(cwd or self.box.tmp), capture_output=True, text=True, timeout=180)
        return traced.stdout + traced.stderr

    @unittest.skipUnless(IS_WINDOWS, "a job object's accounting: Windows")
    def test_on_windows_a_verb_starts_the_client_and_the_engine_and_little_else(self):
        import shutil
        count, result = windows_processes(cmd_command(str(self.box.launcher), "pptx", "exit", "0"), self.box.env, str(self.box.tmp))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        # cmd, the client's python.exe, the engine's python.exe (no venv redirector), and a console host at most.
        self.assertLessEqual(count, 4, f"processes started through theodore.cmd: {count}")
        bash = shutil.which("bash")
        if bash:
            sh_path = str(self.box.launcher.with_name("theodore")).replace("\\", "/")
            count, result = windows_processes([bash, "-c", f'sh "{sh_path}" pptx exit 0'], self.box.env, str(self.box.tmp))
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            # Git's bash.exe and the bash it starts, sh, the two python.exe: no cygpath, grep, tr, dirname or uname.
            if count > 5:
                self.fail(f"processes started through the sh launcher in Git Bash: {count} > 5\n{self.hot_trace(bash, sh_path)}")

    @unittest.skipUnless(IS_WINDOWS, "the Windows short commands")
    def test_on_windows_the_short_commands_start_the_client_straight(self):
        import shutil
        from theodore_client import core
        from unittest import mock
        # The short command exists only for a default folder: this sandbox's home is %USERPROFILE%\.theodore.
        fresh = Sandbox(self.api, home_name=str(Path("user") / ".theodore"))
        self.addCleanup(fresh.close)
        self.assertEqual(fresh.run_launcher("version").returncode, 0)
        fresh.wait_jobs(600)
        with mock.patch.dict(os.environ, {"THEODORE_HOME": str(fresh.home), "USERPROFILE": str(fresh.user_home),
                                          "LOCALAPPDATA": str(fresh.tmp / "localappdata")}), mock.patch.object(core, "_HOME", None):
            texts = core.shim_texts()
        self.assertIsNotNone(texts)
        folder = fresh.tmp / "shortbin"
        folder.mkdir()
        for name, text in texts.items():
            (folder / name).write_bytes(text.encode("utf-8"))
        env = {**fresh.env, "LOCALAPPDATA": str(fresh.tmp / "localappdata")}
        env.pop("THEODORE_HOME", None)          # the folder by the rule, as a person's shell has it
        # A client command (this home is set up, not signed in): cmd and the client's python.exe, a console host at most.
        count, result = windows_processes(cmd_command(str(folder / "theodore.cmd"), "version"), env, str(fresh.tmp))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("theodore client", result.stdout)
        if count > 3:
            jobs = fresh.home / "state" / "jobs"
            records = {p.name: p.read_text(errors="replace")[:400] for p in jobs.glob("*.json")} if jobs.exists() else {}
            update = (fresh.home / "state" / "update.json")
            self.fail(f"processes started through the batch short command: {count} > 3\n"
                      + "\n".join(f"  {line}" for line in getattr(result, "process_names", [])) + "\n"
                      f"update.json: {update.read_text(errors='replace')[:1500] if update.exists() else '(none)'}\n"
                      f"jobs: {json.dumps(records, indent=1)}")
        bash = shutil.which("bash")
        if bash:
            script = str(folder / "theodore").replace("\\", "/")
            count, result = windows_processes([bash, "-c", f'sh "{script}" version'], env, str(fresh.tmp))
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("theodore client", result.stdout)
            # Git's bash.exe and the bash it starts, sh, then exec: the client's python.exe in its place.
            if count > 4:
                self.fail(f"processes started through the Git Bash short command: {count} > 4\n{self.hot_trace(bash, script, env, fresh.tmp)}")

if __name__ == "__main__":
    unittest.main()
