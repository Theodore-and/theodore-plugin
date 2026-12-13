"""install.sh end to end against the fake API, in a clean home, with stand-ins for `claude` and `codex`."""

from __future__ import annotations

import json
import os
import sys
import socket
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # also when run as tests.<module>
from support import wall_bound, populate_work, keep_on_failure, RUNTIME_ID, IS_WINDOWS, ROOT, FakeApi, Sandbox, cmd_command, engine_zip, fake_runtime_parts, pack_zip, status_lines, wait_until

STABLE = "theodore.cmd" if IS_WINDOWS else "theodore"
# An assistant runs the installer: Claude Code sets its session's id for the commands it runs (a person's terminal has
# none); CLAUDECODE is left out so the activation still names the host the test home makes (Codex, by CODEX_HOME).
ASSISTANT = {"CLAUDE_CODE_SESSION_ID": "s-installer"}


class Installer(unittest.TestCase):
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
        self.box.serve_plugin_archive()
        fake = self.box.tmp / "fakebin"
        fake.mkdir()
        self.calls = self.box.tmp / "host-calls.log"
        # Stand-ins that remember a registration, as the assistants do: Claude Code lists it as JSON, Codex as text.
        for name, add, remove in (("claude", "install", "uninstall"), ("codex", "add", "remove")):
            flag = self.box.tmp / f"{name}-registered"
            if IS_WINDOWS:
                listing = ('if "%*"=="plugin list --json" if exist "{f}" echo [{{"id": "theodore@theodore"}}]\r\n'
                           'if "%*"=="plugin list --json" if not exist "{f}" echo []\r\n' if name == "claude" else
                           'if "%*"=="plugin list" if exist "{f}" echo theodore@theodore  enabled\r\n').format(f=flag)
                (fake / f"{name}.cmd").write_text(f'@echo off\r\n>>"{self.calls}" echo {name} %*\r\n{listing}'
                                                  f'if "%1 %2"=="plugin {add}" type nul >"{flag}"\r\n'
                                                  f'if "%1 %2"=="plugin {remove}" del /q "{flag}" 2>nul\r\nexit /b 0\r\n')
            else:
                listing = (f'"plugin list --json") if [ -f "{flag}" ]; then echo \'[{{"id": "theodore@theodore"}}]\'; else echo "[]"; fi;;'
                           if name == "claude" else f'"plugin list") [ -f "{flag}" ] && echo "theodore@theodore  enabled";;')
                (fake / name).write_text(f'#!/bin/sh\necho "{name} $*" >> "{self.calls}"\ncase "$*" in\n{listing}\n'
                                         f'"plugin {add}"*) : > "{flag}";;\n"plugin {remove}"*) rm -f "{flag}";;\nesac\nexit 0\n')
                (fake / name).chmod(0o755)
        self.box.env["PATH"] = f"{fake}{os.pathsep}{self.box.env['PATH']}"
        self.box.env["THEODORE_DL_BASE"] = f"{self.api.base}/dl"

    def host_calls(self) -> list[str]:
        # The fake .cmd logs %*, which keeps the quotes cmd needed around a path with a space; compare without them.
        lines = self.calls.read_text().splitlines()
        return [line.replace('"', "") for line in lines] if IS_WINDOWS else lines

    def hold_stage_two(self):
        return self.api.hold_downloads(*(p["url"].split("/dl/", 1)[1]
                                         for p in self.api.runtime["parts"] if p["part"] != "python"))

    def wait_ready(self, seconds: float = 360.0) -> tuple[bool, str]:
        """Wait for the runtime's .ready file itself. Between two background steps (the launcher's bootstrap, then the
        client's set-up job) no job is running for a moment; on a loaded Windows machine wait_jobs returned in that gap
        and the file was not there yet (2026-11-21). A download that stopped still fails: the wait is bounded. Returns
        whether the file is there and, for a failure's message, what the jobs' records say."""
        ready = self.box.home / "runtime" / RUNTIME_ID / ".ready"
        reached = wait_until(ready.is_file, seconds)
        jobs = self.box.home / "state" / "jobs"
        said = "; ".join(f"{j.name}: {j.read_text(errors='replace')[:300]}" for j in sorted(jobs.glob("*.json"))) if jobs.exists() else "no job record"
        return reached, said

    def wait_gone(self, path: Path, seconds: float = 150.0, output: str = "") -> float:
        """Wait for the folder the uninstall's cleanup removes and return the seconds it took. The cleanup retries for up
        to five minutes; 150 s leaves a loaded Windows machine room (30 s did not, review 4) and costs nothing when it is quick."""
        import time
        began = time.monotonic()
        if not wait_until(lambda: not path.exists(), seconds):
            try:
                left = sorted(p.name for p in path.iterdir())
            except OSError:
                left = "(gone while listing)"
            self.fail(f"{path} is still there after {seconds:.0f} s: {left}; status: {output[:600]}")
        return time.monotonic() - began

    @unittest.skipUnless(IS_WINDOWS, "a running Theodore process that holds a file in the folder: Windows cannot delete it")
    def test_uninstall_stops_theodores_own_background_process_and_removes_the_folder_in_one_run(self):
        # ACCEPT-LOCAL2 D-C: the background LibreOffice download's python.exe held the runtime; the folder stayed, and the
        # status asked to run the deleted launcher again.
        import subprocess
        import time
        self.api.issue_activation_code("ABCD-1234")
        self.assertEqual(self.install("--code", "ABCD-1234").returncode, 0)
        self.box.wait_jobs()
        home = self.box.home
        held = home / "runtime" / "held-by-a-job.bin"
        # The job runs Theodore's own Python, inside the folder (0.4.32: an uninstall stops a recorded number only when
        # the process runs from Theodore's folder and was running when its record was written). This suite installs
        # the real runtime bundle on Windows, so that Python is there and runs; its child is the same Python.
        python = home / "runtime" / (home / "runtime" / "current.txt").read_text(encoding="utf-8").strip() / "python" / "python.exe"
        self.assertTrue(python.is_file(), python)
        started = self.box.tmp / "holder-ready"
        holder = subprocess.Popen([str(python), "-I", "-c", "import sys, time; f = open(sys.argv[1], 'wb'); "
                                   "child = __import__('subprocess').Popen([sys.executable, '-c', 'import time; time.sleep(600)']); "
                                   "open(sys.argv[2], 'wb').close(); time.sleep(600)", str(held), str(started)],
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: holder.poll() is None and holder.kill())
        self.assertTrue(wait_until(started.is_file, 30), "the job opened the file and started its child")
        (home / "state" / "jobs").mkdir(parents=True, exist_ok=True)
        (home / "state" / "jobs" / "libreoffice.json").write_text(json.dumps({"pid": holder.pid, "phase": "downloading LibreOffice",
                                                                                "percent": 30, "started": int(time.time())}))
        removed = self.install("--uninstall")
        self.assertEqual(removed.returncode, 0, removed.stdout + removed.stderr)
        self.assertTrue(status_lines(removed.stdout)[0].startswith("THEODORE OK: Theodore was removed"), removed.stdout)
        self.assertNotIn("run the same command again", removed.stdout)
        holder.wait(timeout=30)                 # stopped by its job file's pid, with its child
        self.wait_gone(home, output=removed.stdout)

    @unittest.skipUnless(IS_WINDOWS, "runs the installed short command through cmd.exe")
    def test_uninstall_through_the_windowsapps_shim_exits_cleanly_and_removes_both_paths(self):
        self.box.home = self.box.user_home / ".theodore"
        local = self.box.user_home / "AppData" / "Local"
        windows_apps = local / "Microsoft" / "WindowsApps"
        windows_apps.mkdir(parents=True)
        self.box.env.update(THEODORE_HOME=str(self.box.home), LOCALAPPDATA=str(local),
                            PATH=f"{windows_apps}{os.pathsep}{self.box.env['PATH']}")
        desktop = Path(self.box.env["APPDATA"]) / "Claude" / "claude_desktop_config.json"
        desktop.parent.mkdir(parents=True)
        desktop.write_text('{"preferences": {}}', encoding="utf-8")
        self.api.issue_activation_code("ABCD-1234")
        installed = self.install("--code", "ABCD-1234", env=ASSISTANT)
        self.assertEqual(installed.returncode, 0, installed.stdout + installed.stderr)
        self.box.wait_jobs()
        shim = windows_apps / "theodore.cmd"
        self.assertTrue(shim.is_file(), installed.stdout)
        removed = self.box.run_launcher("uninstall", launcher=shim)
        output = removed.stdout + removed.stderr
        self.assertEqual(removed.returncode, 0, output)
        self.assertNotIn("batch file cannot be found", output.lower())
        self.assertEqual(len(removed.stdout.strip().splitlines()), 3, output)
        first, nxt, tell = status_lines(removed.stdout)
        for part in ("Claude Code plugin", "claude-desktop: its theodore entry was removed", "CLAUDE.md", "AGENTS.md", "sign-in"):
            self.assertIn(part, first)
        self.assertIn("nothing to check", nxt)
        self.assertNotIn("result.txt", output)
        self.assertIn("Theodore is uninstalled. Start a new Claude Code session.", tell)
        self.wait_gone(self.box.home, output=output)
        self.assertFalse(shim.exists(), shim)
        self.assertEqual(json.loads(desktop.read_text(encoding="utf-8")), {"preferences": {}})

    def install(self, *args, env=None, installer=None):
        import subprocess
        installer = installer or self.box.installer()
        command = cmd_command(str(installer), *args) if IS_WINDOWS else ["/bin/sh", str(installer), *args]
        return subprocess.run(command, env={**self.box.env, **(env or {})}, capture_output=True, text=True,
                              timeout=365, stdin=subprocess.DEVNULL, cwd=str(self.box.tmp))

    def test_installer_carries_activation_and_pinned_downloads_through_caller_route(self):
        from test_client import _start_proxy
        proxy, url, seen = _start_proxy()
        self.addCleanup(proxy.server_close)
        self.addCleanup(proxy.shutdown)
        self.api.issue_activation_code("ABCD-1234")
        env = {**ASSISTANT, "http_proxy": url, "HTTP_PROXY": url, "NO_PROXY": "", "no_proxy": ""}
        result = self.install("--code", "ABCD-1234", env=env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(sum(line.startswith("POST ") and line.endswith("/v1/device/activate") for line in seen), 1)
        for fragment in ("/dl/runtime/", "/dl/client/"):
            self.assertTrue(any(line.startswith("GET ") and fragment in line for line in seen), fragment)

    def test_install_with_a_code_then_again_then_uninstall(self):
        self.api.issue_activation_code("ABCD-1234")
        result = self.install("--code", "ABCD-1234", env=ASSISTANT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        out = result.stdout
        self.assertRegex(out.splitlines()[0], r"^theodore-install: installer sha256 [0-9a-f]{64} ")
        self.assertNotIn("ABCD-1234", out + result.stderr)
        first, nxt, tell = status_lines(out)
        self.assertNotIn("THEODORE OK: Theodore is ready", out)
        self.assertTrue(first.startswith("THEODORE OK: Theodore is set up and signed in"), first)
        self.assertTrue(tell.startswith("TELL THE USER: Welcome to Theodore:"), tell)
        # The welcome no longer states Studio: the assistant asks it, once, with its question tool (welcome.owed_notice).
        self.assertNotIn("Studio is on", tell)
        self.assertIn("Studio is on by default. Keep it on?", nxt)
        self.assertIn("studio off", nxt)
        self.assertTrue(nxt.endswith("This welcome is your whole closing message: say nothing about permissions, settings or "
                                     "uninstalling unless the user asks."), nxt)
        self.assertFalse(json.loads((self.box.home / "state" / "welcome.json").read_text())["owed"])
        self.assertEqual(out.strip().splitlines()[-1], tell)
        home = self.box.home
        self.assertIn(f'the stable launcher is "{home / "bin" / STABLE}"', out)    # quoted: a name with & or ( stays one path
        # the code is redeemed before any large download
        paths = [r["path"] for r in self.api.requests]
        self.assertLess(paths.index("/v1/device/activate"), min(i for i, p in enumerate(paths) if p.startswith("/dl/runtime/")))
        # the assistant running the installer, as the client tells it (the test home sets CODEX_HOME); install.cmd says "installer"
        self.assertEqual(self.api.activations[0]["host"], "installer" if IS_WINDOWS else "codex")
        self.assertFalse((home / "state" / "activation.pending").exists(), "the pending answer was moved into the credential store")
        self.assertTrue((home / "state" / "credentials").exists())
        self.box.wait_jobs()
        self.assertEqual(json.loads((home / "engines" / "current.json").read_text())["version"], "1.0.0-rc.3")
        self.assertTrue((home / "plugin" / ".agents" / "plugins" / "marketplace.json").exists())
        self.assertTrue((home / "plugin" / "plugins" / "theodore" / "skills" / "deck-design" / "SKILL.md").exists())
        self.assertTrue((home / "plugin" / "plugins" / "theodore" / "agents" / "studio.md").exists(), "the whole plugin, its agent too")
        calls = self.host_calls()
        self.assertIn(f"claude plugin marketplace add {home / 'plugin'}", calls)
        self.assertIn("claude plugin install theodore@theodore", calls)
        self.assertIn(f"codex plugin marketplace add {home / 'plugin'}", calls)
        self.assertIn("codex plugin add theodore@theodore", calls)
        # Lane L3: no permission rule and no other setting goes into Claude Code's settings (the skills carry them).
        self.assertNotIn("without asking", out)
        settings_file = self.box.user_home / ".claude" / "settings.json"
        self.assertFalse(settings_file.exists() and "permissions" in json.loads(settings_file.read_text()), "no rule written")
        self.box.wait_jobs()
        self.assertEqual({v["status"] for v in json.loads((home / "packs" / "state.json").read_text()).values()}, {"ready"})
        self.assertEqual([p.name for p in (home / "staging").iterdir() if p.name.startswith("install")], [], "the installer removed its own files")
        if IS_WINDOWS:          # state\ is the current user's alone, whatever folder THEODORE_HOME points at
            import subprocess
            acl = subprocess.run(["icacls", str(home / "state")], capture_output=True, text=True).stdout
            self.assertNotIn("(I)", acl, acl)
            self.assertNotIn("BUILTIN\\Users", acl, acl)

        again = self.install("--code", "ABCD-1234", "--accept-settings", env=ASSISTANT)   # idempotent; the spent code is harmless
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertIn("the one-time code was not accepted", again.stdout)
        first, again_next, tell = status_lines(again.stdout)
        self.assertEqual(first, "THEODORE OK: Theodore is set up and signed in.")
        self.assertIn("Studio is on by default. Keep it on?", again_next, "every welcome asks it, unless already asked")
        self.assertFalse(settings_file.exists() and "permissions" in json.loads(settings_file.read_text()), "still no rule")
        self.box.wait_jobs()

        removed = self.install("--uninstall")
        self.assertEqual(removed.returncode, 0, removed.stdout + removed.stderr)
        self.assertNotIn("run the same command again", removed.stdout, "never a command that no longer exists")
        if IS_WINDOWS:          # the folder goes a moment after the client has exited
            self.wait_gone(home, output=removed.stdout)
        self.assertFalse(home.exists())
        calls = self.host_calls()
        for expected in ("claude plugin uninstall theodore@theodore", "claude plugin marketplace remove theodore",
                         "codex plugin remove theodore@theodore", "codex plugin marketplace remove theodore"):
            self.assertIn(expected, calls)
        self.assertFalse((self.box.user_home / ".claude" / "settings.json").exists(), "the settings file Theodore created is gone again")
        if not IS_WINDOWS:          # on Windows the folder goes a moment after the client has exited
            self.assertEqual(status_lines(self.install("--uninstall").stdout)[0].split(":")[0], "THEODORE OK")

    @unittest.skipUnless(IS_WINDOWS, "install.cmd (install.sh: lane CHATGPT's test of the same name)")
    def test_in_codex_on_windows_a_slow_link_ends_with_nothing_to_poll(self):
        """install.cmd as install.sh in Codex (lane WINFIX, mirroring lane CHATGPT): OK with the download going on by
        itself, and the assistant told to run nothing more (no doctor polls)."""
        self.api.issue_activation_code("ABCD-1234")
        with self.hold_stage_two():
            result = self.install("--code", "ABCD-1234", env={"CODEX_THREAD_ID": "01a1df00-test"})
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            first, nxt, tell = status_lines(result.stdout)
            self.assertEqual(result.stdout.strip().splitlines()[-1], tell)
            self.assertTrue(first.startswith("THEODORE OK: Theodore is set up and signed in; the rest of its runtime"), first)
            self.assertIn("Apart from that, run no Theodore command in this session", nxt)
            self.assertIn("here each Theodore command would ask for approval", nxt)
            self.assertIn("Start a new session, then ask for your first deck.", tell)
            self.assertNotIn("SETUP_IN_PROGRESS", first)
        ready, jobs = self.wait_ready(360)
        self.assertTrue(ready, "the download went on after the installer ended; the jobs say: " + jobs)

    @unittest.skipIf(IS_WINDOWS, "install.sh")
    def test_in_codex_a_ready_install_ends_by_sending_the_deck_to_a_new_session(self):
        """Lane CHATGPT: Codex loads the plugin, its tool and the rules only at a session's start; asked for a deck in the
        install session, every Theodore command asked (30 approvals, measured). The last words send the deck to a new session."""
        self.box.seed_installed_runtime()
        self.api.issue_activation_code("ABCD-1234")
        initial = self.install("--code", "ABCD-1234")
        self.assertEqual(initial.returncode, 0, initial.stdout + initial.stderr)
        self.box.wait_jobs()
        result = self.install("--code", "ABCD-1234", env={"CODEX_THREAD_ID": "01a1df00-test"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        first, nxt, tell = status_lines(result.stdout)
        self.assertEqual(first, "THEODORE OK: Theodore is set up and signed in.")
        self.assertIn("Apart from that, run no Theodore command in this session", nxt)
        self.assertIn("if they ask for a deck here, ask them to start a new session first", nxt)
        self.assertIn("Start a new session, then ask for your first deck.", tell)
        self.assertEqual(result.stdout.strip().splitlines()[-1], tell)

    @unittest.skipIf(IS_WINDOWS, "install.sh")
    def test_in_codex_a_slow_link_ends_with_nothing_to_poll(self):
        """Lane CHATGPT: Codex asks before every command of the install session, so the installer's last words there are
        OK with the download going on by itself, and tell the assistant to run nothing more (no doctor polls)."""
        self.api.issue_activation_code("ABCD-1234")
        with self.hold_stage_two():
            result = self.install("--code", "ABCD-1234", env={"CODEX_THREAD_ID": "01a1df00-test"})
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            first, nxt, tell = status_lines(result.stdout)
            self.assertEqual(result.stdout.strip().splitlines()[-1], tell)
            self.assertTrue(first.startswith("THEODORE OK: Theodore is set up and signed in; the rest of its runtime"), first)
            self.assertIn("Apart from that, run no Theodore command in this session", nxt)
            self.assertIn("if they ask for a deck here, ask them to start a new session first", nxt)
            self.assertNotIn("status --wait", nxt)
            self.assertIn("A last download finishes by itself in the next few minutes. Start a new session, then ask for your first deck.", tell)
            self.assertNotIn("SETUP_IN_PROGRESS", first)
        self.box.wait_jobs(timeout=360)
        self.assertTrue((self.box.home / "runtime" / RUNTIME_ID / ".ready").exists(), "the download went on after the installer ended")

    def test_registration_and_welcome_precede_the_end_of_background_downloads(self):
        import time
        self.api.issue_activation_code("ABCD-1234")
        with self.hold_stage_two():
            began = time.monotonic()
            result = self.install("--code", "ABCD-1234", env=ASSISTANT)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            first, nxt, tell = status_lines(result.stdout)
            self.assertTrue(first.startswith("THEODORE OK: Theodore is set up and signed in"), first)
            self.assertIn("A last download finishes by itself", tell)
            self.assertTrue(tell.startswith("TELL THE USER: Welcome to Theodore:"), tell)
            self.assertNotIn("status --wait", nxt)
            self.assertEqual(result.stdout.strip().splitlines()[-1], tell)
            self.assertLess(time.monotonic() - began, 45)
            ready = self.box.home / "runtime" / RUNTIME_ID / ".ready"
            self.assertFalse(ready.exists(), "the welcome came before the runtime was ready")
            self.assertLess(result.stdout.index("codex: registered"), result.stdout.index("download in the background"))
            self.assertLess(result.stdout.index("claude-code: registered"), result.stdout.index("download in the background"))
            for name in (".claude/CLAUDE.md", ".codex/AGENTS.md"):
                self.assertIn("theodore:begin", (self.box.user_home / name).read_text())
            self.assertFalse((self.box.home / "state" / "hosts.pending").exists())
            self.assertFalse(json.loads((self.box.home / "state" / "welcome.json").read_text())["owed"])

            # A new session can call the registered launcher's client while the job is still running.
            stable = self.box.home / "bin" / STABLE
        given = self.box.run_launcher("status", "--wait", "100", launcher=stable)
        self.assertEqual(given.returncode, 0, given.stdout + given.stderr)
        self.assertTrue(ready.exists())
        self.assertTrue(status_lines(given.stdout)[2].startswith("TELL THE USER: Theodore is ready."), given.stdout)

    def test_foreground_deadline_cuts_off_a_slow_bootstrap(self):
        import time
        installer = self.box.installer()
        python_key = next(part["url"].split("/dl/", 1)[1] for part in self.api.runtime["parts"] if part["part"] == "python")
        self.api.dl_delays[python_key] = 120
        # Scale down the production watchdog with every network timeout left at its real value.
        source = installer.read_bytes()
        if IS_WINDOWS:
            source = source.replace(b"WaitForExit(350000)", b"WaitForExit(10000)")
        else:
            source = source.replace(b"alarm 350;", b"alarm 10;").replace(b"timeout -k 2 350", b"timeout -k 2 10")
        installer.write_bytes(source)
        began = time.monotonic()
        result = self.install(installer=installer)
        self.assertLess(time.monotonic() - began, wall_bound(40))
        self.assertEqual(result.returncode, 68, result.stdout + result.stderr)
        self.assertIn("cause TIMEOUT", status_lines(result.stdout)[0])
        # Cut while the first download was still waiting: curl gives a silent download up after 30 s and the installer
        # asks again, so a second request is an installer that went on past its limit, however fast the machine is.
        self.assertEqual([r["path"] for r in self.api.requests].count(f"/dl/{python_key}"), 1)

    def test_a_stalled_bootstrap_resumes_the_pinned_archive(self):
        installer = self.box.installer()
        # Shorten just curl's low-speed interval so the fake can recover in seconds.
        installer.write_bytes(installer.read_bytes().replace(b"--speed-time 30", b"--speed-time 2"))
        python_key = next(part["url"].split("/dl/", 1)[1] for part in self.api.runtime["parts"] if part["part"] == "python")
        self.api.dl_stalls[python_key] = (64, 15)
        self.api.issue_activation_code("ABCD-1234")
        result = self.install("--code", "ABCD-1234", env=ASSISTANT, installer=installer)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.api.dl_ranges.get(python_key), ["bytes=64-"])
        self.assertIn("stopped downloading; resuming it", result.stdout)
        self.assertIn("TELL THE USER: Welcome to Theodore:", result.stdout)
        self.box.wait_jobs()

    def test_web_filter_during_activation_leaves_pending_login_and_stops_before_downloads(self):
        from unittest.mock import patch

        state = self.box.home / "state"
        state.mkdir(parents=True)
        pending = state / "activation.pending"
        saved = b'{"installation_id":"saved","installation_secret":"saved","entitlement_token":"saved"}'
        pending.write_bytes(saved)
        self.api.cf_ray = False
        replies = [
            (200, "text/html", b"<html>private block text", {}),
            (403, "application/json", b'{"error":"unknown"}', {}),
            (403, "text/plain", b"<!doctype html>private block text", {}),
            (429, "text/html", b"<html>private block text", {}),
            (200, "application/json", b"", {}),
            (200, "application/json", b'{invalid}', {}),
            (200, "application/json", b'{"installation_id":"missing-fields"}', {}),
            (302, "text/plain", b"", {"Location": "https://foreign.invalid/?secret=hidden"}),
        ]
        for status, mime, body, headers in replies:
            with self.subTest(status=status, mime=mime, body=body), patch.object(
                self.api, "_route", side_effect=lambda h, *_: self.api._send(h, status, body, headers, mime)
            ):
                result = self.install("--code", "ABCD-1234")
                self.assertEqual(result.returncode, 68, result.stdout + result.stderr)
                first, next_step, tell = status_lines(result.stdout)
                self.assertIn("cause WEB_FILTER", first)
                self.assertIn("127.0.0.1", first)
                # No IT asked for: the connector, added once from the phone, works in claude.ai on this computer.
                self.assertIn("theodoreand.ai/connect", tell)
                self.assertNotIn("/install/network", tell)
                self.assertIn("/install/network", next_step)
                self.assertNotIn("/device?code=", result.stdout)
                for hidden in ("private block text", "secret=hidden", "ABCD-1234", "this computer is signed in"):
                    self.assertNotIn(hidden, result.stdout + result.stderr)
                self.assertEqual(pending.read_bytes(), saved)
                self.assertFalse(any(r["path"].startswith("/dl/") for r in self.api.requests))

    def test_proxy_auth_refusal_during_activation_preserves_pending_login(self):
        state = self.box.home / "state"
        state.mkdir(parents=True)
        pending = state / "activation.pending"
        saved = b'{"installation_id":"saved","installation_secret":"saved","entitlement_token":"saved"}'
        pending.write_bytes(saved)
        self.api.cf_ray = False
        self.api.path_errors["/v1/device/activate"] = (407, "proxy_auth", {"Proxy-Authenticate": 'Basic realm="test"'})
        result = self.install("--code", "ABCD-1234")
        self.assertEqual(result.returncode, 68, result.stdout + result.stderr)
        first, _nxt, tell = status_lines(result.stdout)
        self.assertIn("cause PROXY_AUTH", first)
        self.assertIn("407", tell)
        self.assertNotIn("/device?code=", result.stdout)
        self.assertEqual(pending.read_bytes(), saved)
        self.assertEqual([r["path"] for r in self.api.requests], ["/v1/device/activate"])

    def test_a_rate_limited_code_is_not_called_bad_and_the_last_status_says_when_to_run_again(self):
        """W-16: the service's per-account sign-in limit (429 rate_limited) is not a wrong code: install.sh and
        install.cmd say so, install everything else, and end with when to run the same line again."""
        self.api.issue_activation_code("ABCD-1234")
        self.api.activation_rate_limited = 1500
        result = self.install("--code", "ABCD-1234")
        self.assertEqual(result.returncode, 75, result.stdout + result.stderr)
        first, nxt, tell = status_lines(result.stdout)
        self.assertTrue(first.startswith("THEODORE RETRY: Theodore is installed, but this computer is not signed in: there have been too many log-ins"), first)
        self.assertIn("25 minutes", first)
        self.assertIn("run the same install line again in 25 minutes", nxt)
        self.assertIn("your code was not used", tell)
        self.assertNotIn("was not accepted", result.stdout, "the code is never reported as invalid")
        self.assertIn("too many log-ins on this Theodore account in the last hour", result.stdout)
        # As in the next test: the runtime arrives by a background job that can still be running when the installer
        # returns (this assertion lost that race once on the Windows machine under load, 2026-11-20).
        self.box.wait_jobs()
        self.assertTrue((self.box.home / "runtime" / RUNTIME_ID / ".ready").exists(), "everything else is installed\n" + result.stdout + result.stderr)
        self.api.activation_rate_limited = None
        # Signed in only now: the engine's one step is the installer's guide pptx, whose wait for the download (15 s)
        # ran out on Windows with 7 suites side by side (25 Nov). Waited for as long as the load needs.
        done = self.install("--code", "ABCD-1234", env={"THEODORE_TEST_UPDATE_WAIT": "120"})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(len(self.api.activations), 1, "the same code works once the limit has passed")
        self.box.wait_jobs()

    def test_a_code_refused_for_the_computer_limit_ends_with_the_limit_and_no_sign_in_link(self):
        """W-17: the account already has its maximum number of computers logged in (409 conflict, computer_limit).
        install.sh and install.cmd say so, install everything else, print no sign-in link (it would be refused the same
        way) and end with the client's COMPUTER_LIMIT; the code was not used, so the same line works once a computer is
        removed."""
        self.api.issue_activation_code("ABCD-1234")
        self.api.computer_limit = 10
        result = self.install("--code", "ABCD-1234")
        self.assertEqual(result.returncode, 70, result.stdout + result.stderr)
        first, nxt, tell = status_lines(result.stdout)
        self.assertTrue(first.startswith("THEODORE COMPUTER_LIMIT: Theodore is installed, but the Theodore service did not log this "
                                         "computer in (computer_limit): This account already has 10 computers logged in, the most it can have."), first)
        self.assertIn("The one-time code was not used", first)
        self.assertIn("do not retry, do not offer a sign-in link", nxt)
        self.assertIn("Your Theodore account already has its maximum number of computers logged in", tell)
        self.assertIn("/app/settings#connected", tell)
        self.assertIn("this account already has its maximum number of computers logged in (the one-time code was not used)", result.stdout)
        self.assertNotIn("was not accepted", result.stdout, "the code is never reported as invalid")
        self.assertNotIn("SIGN_IN_REQUIRED", result.stdout)
        self.assertNotIn("/device?code=", result.stdout)
        self.assertEqual(result.stdout.strip().splitlines()[-1], tell)
        # The runtime arrives by a background job the installer waits for only so long: under load it can still be
        # running when the installer returns (seen once with 8 suites at once on Windows, 2026-11-17).
        self.box.wait_jobs()
        self.assertTrue((self.box.home / "runtime" / RUNTIME_ID / ".ready").exists(), "everything else is installed\n" + result.stdout + result.stderr)
        self.api.computer_limit = None
        # As above: the engine's one step is the installer's guide pptx (its 15 s ran out under load, 25 Nov).
        done = self.install("--code", "ABCD-1234", env={"THEODORE_TEST_UPDATE_WAIT": "120"})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(len(self.api.activations), 1, "the same code works once a computer is removed")
        self.box.wait_jobs()

    def test_an_account_refusal_ends_with_the_saved_reason_and_no_sign_in_link(self):
        self.api.issue_activation_code("ABCD-1234")
        self.api.activation_failure = (403, "account_suspended")
        result = self.install("--code", "ABCD-1234")
        self.assertEqual(result.returncode, 70, result.stdout + result.stderr)
        first, nxt, tell = status_lines(result.stdout)
        self.assertTrue(first.startswith("THEODORE NO_ENTITLEMENT:"), first)
        self.assertIn("account_suspended", first)
        self.assertIn("do not retry or start a sign-in", nxt)
        self.assertIn("suspended", tell)
        self.assertNotIn("/device?code=", result.stdout)
        self.assertEqual(result.stdout.strip().splitlines()[-1], tell)
        self.box.wait_jobs()

    def test_an_expired_code_ends_with_a_browser_sign_in_link(self):
        self.api.issue_activation_code("ABCD-1234", expired=True)
        result = self.install("--code", "ABCD-1234")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        first, nxt, tell = status_lines(result.stdout)
        self.assertIn("the one-time code was not accepted (it may have expired or been used)", result.stdout)
        self.assertTrue(first.startswith("THEODORE SIGN_IN_REQUIRED:"), first)
        self.assertIn("/device?code=", nxt)
        self.assertIn("/device?code=", tell)
        self.assertEqual(result.stdout.strip().splitlines()[-1], tell)
        self.assertEqual(self.api.activations, [])
        self.box.wait_jobs()

    def test_a_failure_of_the_service_is_not_called_a_bad_code(self):
        """W-17: a 5xx answer (and no answer at all) leaves the code unused and is never "not accepted"."""
        self.box.seed_installed_runtime()
        self.api.issue_activation_code("ABCD-1234")
        self.api.activation_failure = (503, "service_disabled")
        result = self.install("--code", "ABCD-1234")
        self.assertIn("the Theodore service answered HTTP 503, so the one-time code was not used", result.stdout)
        self.assertNotIn("was not accepted", result.stdout)
        self.assertEqual(status_lines(result.stdout)[0].split(":")[0], "THEODORE SIGN_IN_REQUIRED", result.stdout)
        self.api.activation_failure = None
        self.box.wait_jobs()

    def test_running_the_line_again_with_its_spent_code_keeps_the_sign_in_the_first_run_saved(self):
        # ACCEPT-RC8 D1: the first run redeemed the code and was stopped; the agent ran the same line again, whose step 1
        # emptied state/activation.pending before the (refused) activation and then deleted it: the sign-in was lost.
        self.api.issue_activation_code("ABCD-1234")
        broken = {k: "0" * 64 for k in json.loads((self.box.plugin / "skills" / "pptx" / "scripts" / "launcher.json").read_text())
                  if k.startswith("stage1_python_") and k.endswith("_sha256")}
        cut = self.install("--code", "ABCD-1234", installer=self.box.installer(**broken))     # stops right after step 1
        self.assertEqual(cut.returncode, 68, cut.stdout + cut.stderr)
        pending = self.box.home / "state" / "activation.pending"
        saved = pending.read_bytes()
        self.assertIn(b"installation_secret", saved)
        again = self.install("--code", "ABCD-1234", installer=self.box.installer(**broken))
        self.assertIn("the login that run saved is kept", again.stdout)
        self.assertEqual(pending.read_bytes(), saved, "a refused code leaves the saved sign-in as it was")
        done = self.install("--code", "ABCD-1234", env=ASSISTANT)       # as an assistant runs it: its ending is a status
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue(status_lines(done.stdout)[0].startswith("THEODORE OK: Theodore is set up and signed in"), done.stdout)
        self.assertNotIn("/device?code=", done.stdout)
        self.assertEqual(len(self.api.activations), 1, "one code, one installation")
        self.box.wait_jobs()

    @unittest.skipIf(IS_WINDOWS, "install.sh; install.cmd takes the same branch when its move fails")
    def test_an_accepted_code_whose_login_cannot_be_saved_says_so_and_when_to_run_again(self):
        # ORGWEB: the code was accepted but state/ refused the answer; the backend lets the same code work again on this
        # computer within 30 minutes, so the installer says to fix the folder and run the same line again.
        import shutil
        self.api.issue_activation_code("ABCD-1234")
        shims = self.box.tmp / "shims"
        shims.mkdir()
        (shims / "mv").write_text('#!/bin/sh\nfor last; do :; done\ncase "$last" in */state/activation.pending) '
                                  f'echo "mv: Permission denied" >&2; exit 1 ;; esac\nexec "{shutil.which("mv")}" "$@"\n')
        (shims / "mv").chmod(0o755)
        result = self.install("--code", "ABCD-1234", env={"PATH": f"{shims}{os.pathsep}{self.box.env.get('PATH', os.environ.get('PATH', ''))}"})
        first, nxt, _tell = status_lines(result.stdout)
        self.assertEqual(result.returncode, 68, result.stdout + result.stderr)
        self.assertIn("cause DISK", first)
        self.assertIn("the one-time code was accepted but this computer could not save the login (cause DISK); fix the "
                      "folder's permissions and run the same line again within 30 minutes", nxt)

    def test_doctor_checks_the_registration_and_the_next_command_finishes_one_the_installer_left_undone(self):
        # ACCEPT-RC8 D1: the installer was stopped before it registered the plugin; doctor then said ready although
        # Claude Code had no Theodore plugin.
        self.api.issue_activation_code("ABCD-1234")
        self.assertEqual(self.install("--code", "ABCD-1234").returncode, 0)
        self.box.wait_jobs()
        stable = self.box.home / "bin" / STABLE
        (self.box.tmp / "claude-registered").unlink()       # Claude Code has no Theodore plugin
        doctor = self.box.run_launcher("doctor", launcher=stable)
        self.assertEqual(doctor.returncode, 75, doctor.stdout + doctor.stderr)
        first, nxt, _tell = status_lines(doctor.stdout)
        self.assertIn("not registered in Claude Code", first)
        self.assertIn("hosts register", nxt)
        self.assertRegex(doctor.stdout, r"WARN  assistant claude: .*not registered")
        self.assertEqual(self.box.run_launcher("hosts", "register", launcher=stable).returncode, 0)
        self.assertTrue(status_lines(self.box.run_launcher("doctor", launcher=stable).stdout)[0].startswith("THEODORE OK: Theodore is ready"))

        # An install stopped before step 5 leaves the installer's marker: the next Theodore command registers by itself.
        (self.box.tmp / "claude-registered").unlink()
        (self.box.tmp / "codex-registered").unlink()
        (self.box.home / "state" / "hosts.pending").write_text("")
        before = len(self.host_calls())
        guide = self.box.run_launcher("guide", "pptx", launcher=stable)
        self.assertEqual(guide.returncode, 0, guide.stdout + guide.stderr)
        self.assertTrue(guide.stdout.startswith("=== THEODORE pptx"), guide.stdout[:300])
        calls = self.host_calls()[before:]
        self.assertIn(f"claude plugin install theodore --marketplace {self.api.base}/marketplace.json", calls)
        self.assertIn("codex plugin add theodore@theodore", calls)
        self.assertFalse((self.box.home / "state" / "hosts.pending").exists())
        self.assertTrue(status_lines(self.box.run_launcher("doctor", launcher=stable).stdout)[0].startswith("THEODORE OK: Theodore is ready"))

    @unittest.skipUnless(IS_WINDOWS, "install.cmd: the confirmation run after a deferred removal")
    def test_uninstall_confirms_only_when_the_render_cache_is_gone_too(self):
        # The run that confirms a scheduled removal (no launcher left) checks every path the uninstall removes,
        # the render cache under %LOCALAPPDATA% included, and keeps answering 75 while any of it remains.
        local = self.box.tmp / "localappdata"
        cache = local / "pptx-runtime"
        cache.mkdir(parents=True)
        held = open(cache / "f", "w")           # an open file cannot be deleted on Windows
        try:
            left = self.install("--uninstall", env={"LOCALAPPDATA": str(local)})
            self.assertEqual(left.returncode, 75, left.stdout + left.stderr)
            self.assertIn("pptx-runtime", status_lines(left.stdout)[0])
        finally:
            held.close()
        self.assertTrue(cache.exists())
        done = self.install("--uninstall", env={"LOCALAPPDATA": str(local)})
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertFalse(cache.exists())

    def test_run_by_a_person_the_installer_ends_in_plain_words_and_leaves_the_welcome_owed(self):
        """Lane L3: the set-up of 24 November 2026 was run by the person in a terminal; its ending, written for an
        assistant, never reached the conversation. A person now gets plain words, and the welcome is owed to the
        assistant they go back to (status, doctor or its first instructions give it)."""
        self.box.seed_installed_runtime()
        self.api.issue_activation_code("ABCD-1234")
        result = self.install("--code", "ABCD-1234")          # no assistant's variables: a person's terminal
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        tail = result.stdout.strip().splitlines()[-4:]
        # The first line says whether a download still goes on after the installer: on Windows the rest of the runtime
        # is often still downloading in the background when it ends; elsewhere here it is done.
        self.assertIn(tail[0], ("Theodore is set up and signed in on this computer.",
                                "Theodore is installed on this computer and finishes a download by itself in the next few minutes."),
                      result.stdout)
        self.assertTrue(tail[1].startswith("Studio is on: "), tail)
        self.assertEqual(tail[-1], "Go back to your assistant (Claude or Codex) and ask for your presentation there.")
        self.assertNotIn("TELL THE USER:", "\n".join(tail))
        self.assertTrue(json.loads((self.box.home / "state" / "welcome.json").read_text())["owed"])
        self.box.wait_jobs()                       # the welcome is given by the first status that says OK
        given = self.box.run_launcher("status", launcher=self.box.home / "bin" / STABLE)
        self.assertTrue(status_lines(given.stdout)[2].startswith("TELL THE USER: Welcome to Theodore:"), given.stdout)

    def test_install_uninstall_install_again_at_once_stays_signed_in(self):
        # ACCEPT-LOCAL2 observation (b): a second install on the same profile right after an uninstall said "signed in"
        # and ended with SIGN_IN_REQUIRED. On Windows the first uninstall's cleanup was still running and removed the new
        # installation's state (its sign-in) as it was written. Elsewhere the removal is done before uninstall returns.
        self.api.issue_activation_code("ABCD-1234")
        self.assertEqual(self.install("--code", "ABCD-1234").returncode, 0)
        self.box.wait_jobs()
        removed = self.install("--uninstall")
        self.assertEqual(removed.returncode, 0)
        self.api.issue_activation_code("ABCD-2345")
        again = self.install("--code", "ABCD-2345", env=ASSISTANT)     # as an assistant runs it: its ending is a status
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertTrue(status_lines(again.stdout)[0].startswith("THEODORE OK: Theodore is set up and signed in"), again.stdout)
        self.box.wait_jobs()
        status = self.box.run_launcher("status", launcher=self.box.home / "bin" / STABLE)
        self.assertTrue(status_lines(status.stdout)[0].startswith("THEODORE OK"), status.stdout + status.stderr)

    def test_a_damaged_download_is_fetched_again(self):
        # ACCEPT-LOCAL2: on a flaky network a download arrived damaged once and the install stopped.
        config = json.loads((self.box.plugin / "skills" / "pptx" / "scripts" / "launcher.json").read_text())
        client_key = config["stage1_client_url"].split("/dl/", 1)[1]
        self.api.dl_damaged[client_key] = 2
        self.api.issue_activation_code("ABCD-1234")
        result = self.install("--code", "ABCD-1234")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("arrived damaged; downloading it again", result.stdout)
        self.assertEqual(len([r for r in self.api.requests if r["path"].endswith(client_key)]), 3)
        self.box.wait_jobs()

    def test_the_installer_removes_its_own_download_folder_when_the_cleanup_was_dropped(self):
        # Codex ran the install line split in two and dropped "rm -rf $d" (lane PORTAL, 2026-11-12): the installer
        # removes its own download folder when it ends, only a folder of the line's own name holding nothing else.
        import shutil
        name = "install.cmd" if IS_WINDOWS else "install.sh"
        for folder_name in ("theodore-1a2b3c", "tmp.Ab12Cd34") if not IS_WINDOWS else ("theodore-1a2b3c",):
            folder = self.box.tmp / folder_name
            folder.mkdir()
            shutil.copy2(self.box.installer(), folder / name)
            result = self.install("--uninstall", installer=folder / name)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(status_lines(result.stdout)[0].startswith("THEODORE OK"), result.stdout)
            self.assertFalse(folder.exists(), f"{folder_name}: the download folder is gone")
        kept = self.box.tmp / "theodore-keep"
        kept.mkdir()
        shutil.copy2(self.box.installer(), kept / name)
        (kept / "notes.txt").write_text("someone else's")
        self.assertEqual(self.install("--uninstall", installer=kept / name).returncode, 0)
        self.assertEqual(sorted(p.name for p in kept.iterdir()), sorted([name, "notes.txt"]), "a folder with anything else stays whole")
        other = self.box.tmp / "downloads"
        other.mkdir()
        shutil.copy2(self.box.installer(), other / name)
        self.assertEqual(self.install("--uninstall", installer=other / name).returncode, 0)
        self.assertTrue((other / name).exists(), "a folder of another name is never touched")

    def test_the_installer_removes_install_md_copies_holding_the_code(self):
        # The agent saved install.md, whose first line carries the one-time code, to /tmp (lane accept-local): the
        # installer removes a copy it can identify by that first line, and nothing else.
        import shutil
        page = (Path(__file__).resolve().parents[1] / "install" / "install.md").read_text().replace("{{ACTIVATION_CODE}}", "ABCD-2345")
        temp = Path(self.box.env["TMPDIR"]) if not IS_WINDOWS else self.box.tmp / "temp"
        temp.mkdir(exist_ok=True)
        env = {"TMPDIR": str(temp), "TEMP": str(temp), "TMP": str(temp)}
        loose = temp / "install.md"
        loose.write_text(page)
        name = "install.cmd" if IS_WINDOWS else "install.sh"
        own = self.box.tmp / "theodore-own"
        own.mkdir()
        shutil.copy2(self.box.installer(), own / name)
        (own / "install.md").write_text(page)
        private = temp / "tmp.Xy12Ab34"
        private.mkdir()
        (private / "install.md").write_text(page)
        other = temp / "notes"
        other.mkdir()
        (other / "install.md").write_text("# my own install notes\n")
        result = self.install("--uninstall", env=env, installer=own / name)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(loose.exists(), "the copy straight in the temporary folder")
        self.assertFalse(own.exists(), "the installer's own folder, with its copy")
        if not IS_WINDOWS:
            self.assertFalse(private.exists(), "a private folder holding only the copy")
        self.assertEqual((other / "install.md").read_text(), "# my own install notes\n", "a file of another content stays")

    def test_uninstall_with_no_installation_still_removes_the_engines_former_caches(self):
        temp = self.box.tmp / "tmp"
        env = {"TEMP": str(temp), "TMP": str(temp), "TMPDIR": str(temp)}
        cache = self.box.user_home / ".cache"
        raster = cache / "pptx-slide-raster" / ("c" * 64)
        raster.mkdir(parents=True)
        (raster / "slide-0001-150.jpg").write_bytes(b"jpg")
        (cache / "pptx-icons").mkdir()
        (cache / "pptx-icons" / f"{'1' * 40}.png").write_bytes(b"png")
        (cache / "pptx-icons" / "mine.txt").write_text("not the engine's")
        result = self.install("--uninstall", env=env)
        self.assertEqual(result.returncode, 75, result.stdout + result.stderr)
        self.assertIn(str(cache / "pptx-icons"), status_lines(result.stdout)[0])
        self.assertFalse((cache / "pptx-slide-raster").exists())
        self.assertEqual([p.name for p in (cache / "pptx-icons").iterdir()], ["mine.txt"])
        (cache / "pptx-icons" / "mine.txt").unlink()
        done = self.install("--uninstall", env=env)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertFalse((cache / "pptx-icons").exists())

    def test_without_a_code_it_prints_the_sign_in_link_opens_no_browser_and_still_sets_up(self):
        opened = self.box.tmp / "opened.log"
        if IS_WINDOWS:
            browser = self.box.tmp / "fake-browser.cmd"
            browser.write_text(f'@echo off\r\n>>"{opened}" echo %*\r\n')
        else:
            browser = self.box.tmp / "fake-browser"
            browser.write_text(f'#!/bin/sh\necho "$1" >> "{opened}"\n')
            browser.chmod(0o755)
        result = self.install(env={"THEODORE_NO_BROWSER": "", "THEODORE_TEST_BROWSER": str(browser)})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        first, nxt, tell = status_lines(result.stdout)
        self.assertTrue(first.startswith("THEODORE SIGN_IN_REQUIRED"), first)
        self.assertIn("https://theodoreand.ai/device?code=", nxt, "the last block carries the sign-in link for the assistant to relay")
        self.assertIn("https://theodoreand.ai/device?code=", tell)
        self.assertEqual(result.stdout.strip().splitlines()[-1], tell)
        self.box.wait_jobs()            # the background job may still be unpacking when the installer returns
        self.assertFalse(opened.exists(), "the installer opens no browser")
        self.assertTrue((self.box.home / "runtime" / RUNTIME_ID / ".ready").exists(), "the runtime is installed while the user approves")
        self.assertNotIn("/v1/device/activate", [r["path"] for r in self.api.requests])

    def test_a_folder_of_another_service_is_refused_before_anything_is_downloaded(self):
        (self.box.home / "state").mkdir(parents=True)
        (self.box.home / "state" / "environment").write_text("https://api.other.example.test\n")
        result = self.install()
        self.assertEqual(result.returncode, 64, result.stdout + result.stderr)
        first, nxt, _tell = status_lines(result.stdout)
        self.assertIn("https://api.other.example.test", first)
        self.assertIn(self.api.base, first)
        self.assertIn("THEODORE_HOME", nxt)
        self.assertIn("uninstall", nxt)
        self.assertEqual([r for r in self.api.requests if r["path"].startswith("/dl/")], [], "nothing was downloaded")
        self.assertEqual(sorted(p.name for p in self.box.home.iterdir()), ["state"])

    def test_a_failed_background_engine_set_up_is_reported_on_first_use(self):
        self.api.publish_engine("1.0.0-rc.3", engine_zip("1.0.0-rc.3", broken=True))
        self.api.issue_activation_code("ABCD-1234")
        result = self.install("--code", "ABCD-1234", env=ASSISTANT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("TELL THE USER: Welcome to Theodore:", result.stdout)
        self.box.wait_jobs()
        result = self.box.run_launcher("doctor", launcher=self.box.home / "bin" / STABLE)
        self.assertEqual(result.returncode, 68, result.stdout + result.stderr)
        first, nxt, _tell = status_lines(result.stdout)
        self.assertTrue(first.startswith("THEODORE SETUP_FAILED: the engine's set-up failed on this computer (engine 1.0.0-rc.3: "), first)
        self.assertIn("guide pptx tries the set-up again", first)
        self.assertIn("nothing to report and nothing to ask the user", nxt)

    def windows_profile_home(self, local: Path) -> Path:
        """The sandbox without THEODORE_HOME: Theodore's folder by the Windows rule, %USERPROFILE%\\.theodore, with
        %LOCALAPPDATA% in the sandbox too. The sandbox's home follows, so its jobs are waited for and removed."""
        self.box.env.pop("THEODORE_HOME", None)
        self.box.env["LOCALAPPDATA"] = str(local)
        self.box.home = self.box.user_home / ".theodore"
        return self.box.home

    def earlier_windows_installation(self, local: Path, answer: int) -> tuple[Path, Path]:
        """A stand-in for an installation by 0.4.14 or earlier in %LOCALAPPDATA%\\Theodore: its stable launcher records each
        call (its arguments and the THEODORE_HOME it was given) and answers `answer`; answering 0 to uninstall, it takes its
        launcher.json away, as the real uninstall takes the folder."""
        old = local / "Theodore"
        (old / "bin").mkdir(parents=True)
        (old / "bin" / "launcher.json").write_text('{\n  "launcher_generation": 13\n}\n')
        record = self.box.tmp / "earlier-launcher-calls.txt"
        gone = 'if "%1"=="uninstall" del /q "%~dp0launcher.json"\r\n' if answer == 0 else ""
        (old / "bin" / "theodore.cmd").write_text(f'@echo off\r\n>>"{record}" echo %*^|%THEODORE_HOME%\r\n{gone}exit /b {answer}\r\n')
        return old, record

    @unittest.skipUnless(IS_WINDOWS, "install.cmd: Theodore's folder on Windows")
    def test_on_windows_an_earlier_installation_is_retired_and_theodore_goes_to_the_user_profile(self):
        local = self.box.tmp / "localappdata"
        new = self.windows_profile_home(local)
        old, record = self.earlier_windows_installation(local, 0)
        self.api.issue_activation_code("ABCD-1234")
        result = self.install("--code", "ABCD-1234")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(record.read_text().splitlines(), [f"uninstall|{old}"], "its own uninstall, told exactly which folder")
        self.assertIn(f'theodore-install: an earlier Theodore in "{old}" was removed; Theodore now lives in "{new}"', result.stdout)
        self.assertIn(f'the stable launcher is "{new / "bin" / STABLE}"', result.stdout)
        self.assertTrue((new / "bin" / STABLE).is_file())
        self.assertTrue((new / "runtime" / "current.txt").is_file())
        settings_file = self.box.user_home / ".claude" / "settings.json"
        settings = json.loads(settings_file.read_text(encoding="utf-8")) if settings_file.exists() else {}
        self.assertNotIn("permissions", settings, "lane L3: no rule is written")
        self.assertNotIn(str(old), json.dumps(settings), "nothing names the earlier folder")
        again = self.install("--code", "ABCD-1234")       # the earlier one is not found again: nothing more is retired
        self.assertEqual(len(record.read_text().splitlines()), 1, again.stdout)

    @unittest.skipUnless(IS_WINDOWS, "install.cmd: Theodore's folder on Windows")
    def test_on_windows_an_earlier_installation_that_cannot_be_removed_does_not_stop_the_install(self):
        local = self.box.tmp / "localappdata"
        new = self.windows_profile_home(local)
        old, record = self.earlier_windows_installation(local, 75)
        self.api.issue_activation_code("ABCD-1234")
        result = self.install("--code", "ABCD-1234")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f'theodore-install: an earlier Theodore in "{old}" could not be removed completely (its uninstall answered 75); '
                      f'Theodore now lives in "{new}", and "{old}\\bin\\theodore.cmd" uninstall removes what is left there', result.stdout)
        self.assertTrue((new / "bin" / STABLE).is_file())

    @unittest.skipUnless(IS_WINDOWS, "install.cmd: Theodore's folder on Windows")
    def test_on_windows_a_chosen_folder_leaves_an_earlier_installation_alone(self):
        local = self.box.tmp / "localappdata"
        self.box.env["LOCALAPPDATA"] = str(local)          # THEODORE_HOME stays: the sandbox's own folder
        _old, record = self.earlier_windows_installation(local, 0)
        self.api.issue_activation_code("ABCD-1234")
        result = self.install("--code", "ABCD-1234")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(record.exists(), "THEODORE_HOME is a folder the person chose: nothing else is retired")
        self.assertTrue((self.box.home / "bin" / STABLE).is_file())

    @unittest.skipUnless(IS_WINDOWS, "install.cmd's own removal of Theodore's folders when no launcher is left; install.sh leaves them to the launcher")
    def test_uninstall_without_a_launcher_removes_the_work_folder(self):
        """0.5.12: install.cmd --uninstall with no launcher left removed Theodore's folders but not work\\."""
        (self.box.home / "state").mkdir(parents=True)
        (self.box.home / "logs").mkdir()
        populate_work(self.box.home)
        result = self.install("--uninstall")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.box.home / "work").exists(), result.stdout)
        self.assertFalse(self.box.home.exists(), result.stdout)

    @unittest.skipIf(IS_WINDOWS, "install.sh's own removal; install.cmd's is the test above")
    def test_uninstall_without_a_launcher_removes_what_is_left_of_theodore_and_keeps_the_rest(self):
        """0.5.12: install.sh --uninstall with no launcher removed the specimen folders and state, then said Theodore was
        not installed while engines/, packs/ and work/ (each workspace's outline) were still in its folder."""
        home = self.box.home
        (home / "state").mkdir(parents=True)
        (home / "state" / "install-salt").write_text("x")
        populate_work(home)
        for rel in ("engines/1.0.0-rc.48/.theodore-engine.json", "packs/icons/state.json", "logs/client.log"):
            (home / rel).parent.mkdir(parents=True, exist_ok=True)
            (home / rel).write_text("{}")
        (home / "my notes.txt").write_text("not Theodore's")
        result = self.install("--uninstall")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for name in ("work", "engines", "packs", "logs", "state"):
            self.assertFalse((home / name).exists(), f"{name}: {result.stdout}")
        self.assertEqual((home / "my notes.txt").read_text(), "not Theodore's", "what is not Theodore's stays")
        first, _nxt, tell = status_lines(result.stdout)
        self.assertIn("what was left of it there was removed", first)
        self.assertIn("work", first)
        self.assertIn("stays: it holds files that are not Theodore's", first)
        self.assertEqual(tell, "TELL THE USER: What was left of Theodore on this computer is removed.")
        (home / "my notes.txt").unlink()
        again = self.install("--uninstall")
        self.assertEqual(again.returncode, 0, again.stdout)
        self.assertFalse(home.exists(), "nothing left: the folder goes too")
        self.assertEqual(status_lines(again.stdout)[2], "TELL THE USER: Theodore was not installed on this computer.")

    def test_uninstall_without_a_launcher_still_removes_recorded_specimen_folders(self):
        state = self.box.home / "state"
        state.mkdir(parents=True)
        recorded = self.box.tmp / "an old TMPDIR" / "theodore-specimens-0123456789abcdef"
        recorded.mkdir(parents=True)
        (recorded / "cover-01.jpg").write_bytes(b"jpeg")
        precious = self.box.tmp / "Documents"
        precious.mkdir()
        (state / "specimens.txt").write_text(f"1700000000 {recorded}\n1700000000 {precious}\n")
        result = self.install("--uninstall")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(recorded.exists())
        self.assertTrue(precious.exists())

    def test_bad_arguments(self):
        for args in (("--frobnicate",), ("--code", "nope")):
            result = self.install(*args)
            self.assertEqual(result.returncode, 64, result.stdout)
            self.assertTrue(status_lines(result.stdout)[0].startswith("THEODORE USAGE: "))
        self.assertFalse((self.box.home / "plugin").exists())

    def test_blocked_download_host_points_to_the_direct_route(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        result = self.install("--code", "ABCD-1234", env={"THEODORE_DL_BASE": f"http://127.0.0.1:{port}"})
        self.assertEqual(result.returncode, 68, result.stdout)
        first, nxt, _tell = status_lines(result.stdout)
        self.assertIn("cause NETWORK", first)
        self.assertIn("register the plugin directly", nxt)

    def test_tampered_plugin_archive_is_refused(self):
        """Whoever controls the download host (or an accepted inspecting proxy) cannot substitute the plugin: the
        release document must carry a signature from a pinned key, and the archive must match it."""
        from fake_api import b64u, sign
        signed = json.loads(self.api.files["plugin/latest.json"])
        document = json.loads(signed["manifest"])
        other_seed = __import__("hashlib").sha256(b"an attacker's key").digest()
        tampered_archive = self.api.files[f"plugin/{document['archive']}"][:-10] + b"0123456789"
        forged = dict(document, sha256=__import__("hashlib").sha256(tampered_archive).hexdigest(), size=len(tampered_archive))
        from fake_api import canonical_json
        cases = {
            "unsigned latest.txt only": None,
            "a release document signed with another key": {"manifest": canonical_json(forged), "kid": signed["kid"],
                                                           "signature": b64u(sign(other_seed, canonical_json(forged).encode()))},
            "a signed document with a substituted archive": signed,
            "a signed document of another kind": self.api.signed(dict(document, schema="theodore-channel-manifest@1")),
        }
        for name, envelope in cases.items():
            with self.subTest(name):
                self.api.files.pop("plugin/latest.json", None)
                self.api.files["plugin/latest.txt"] = f"{document['version']} {forged['sha256']}\n".encode()
                if envelope is not None:
                    self.api.files["plugin/latest.json"] = json.dumps(envelope).encode()
                self.api.files[f"plugin/{document['archive']}"] = tampered_archive
                result = self.install()
                self.assertEqual(result.returncode, 68, result.stdout + result.stderr)
                self.assertIn("cause HASH_MISMATCH" if envelope is not None else "cause NETWORK", status_lines(result.stdout)[0])
                self.assertFalse((self.box.home / "plugin").exists())
                self.assertFalse((self.box.home / "bin").exists(), "no launcher from the download ever ran")
                self.assertEqual(sorted(p.name for p in (self.box.home / "staging").iterdir()), [], "the installer removed its own files")

    @unittest.skipUnless(IS_WINDOWS, "Windows ACLs")
    def test_the_activation_answer_is_private_even_in_a_folder_others_may_read(self):
        import subprocess
        state = self.box.home / "state"
        state.mkdir(parents=True)
        subprocess.run(["icacls", str(state), "/grant", "*S-1-1-0:(OI)(CI)R"], check=True, capture_output=True)   # Everyone may read
        self.api.issue_activation_code("ABCD-1234")
        # Stop right after the code is redeemed (Python's pin does not match), so the answer is still on disk.
        broken = {k: "0" * 64 for k in json.loads((self.box.plugin / "skills" / "pptx" / "scripts" / "launcher.json").read_text())
                  if k.startswith("stage1_python_") and k.endswith("_sha256")}
        result = self.install("--code", "ABCD-1234", installer=self.box.installer(**broken))
        self.assertEqual(result.returncode, 68, result.stdout + result.stderr)
        pending = state / "activation.pending"
        self.assertTrue(pending.exists(), result.stdout)
        acl = subprocess.run(["icacls", str(pending)], capture_output=True, text=True).stdout
        self.assertNotIn("Everyone", acl, acl)
        self.assertNotIn("S-1-1-0", acl, acl)
        self.assertEqual([p.name for p in state.iterdir() if p.name.startswith("incoming-")], [], "the private folder is gone")

    def test_the_plugin_document_and_archive_follow_no_redirect(self):
        signed = self.api.files["plugin/latest.json"]
        self.api.files["old/latest.json"] = signed
        self.api.dl_redirect["plugin/latest.json"] = f"{self.api.base}/dl/old/latest.json"      # same origin, still refused
        result = self.install()
        self.assertEqual(result.returncode, 68, result.stdout + result.stderr)
        self.assertIn("redirect", status_lines(result.stdout)[0])
        self.assertNotIn("/dl/old/latest.json", [r["path"] for r in self.api.requests])
        self.assertFalse((self.box.home / "plugin").exists())

    def test_an_older_plugin_than_the_installed_one_is_refused(self):
        self.api.issue_activation_code("ABCD-1234")
        self.assertEqual(self.install("--code", "ABCD-1234").returncode, 0)
        self.box.wait_jobs()
        installed = self.box.home / "plugin" / "plugins" / "theodore" / ".claude-plugin" / "plugin.json"
        data = json.loads(installed.read_text())
        offered = json.loads((self.box.plugin / ".claude-plugin" / "plugin.json").read_text())["version"]
        major, minor, patch = (int(x) for x in offered.split("-")[0].split("."))
        for newer in ("9.0.0", f"{major}.{minor}.{patch + 1}+build"):     # build metadata does not hide a newer version
            data["version"] = newer                                   # the computer already has a newer plugin
            installed.write_text(json.dumps(data))
            result = self.install()
            self.assertEqual(result.returncode, 68, result.stdout + result.stderr)
            self.assertIn(f"older than the installed plugin {newer}", status_lines(result.stdout)[0])
            self.assertEqual(json.loads(installed.read_text())["version"], newer, "nothing was replaced")
        self.box.wait_jobs()

    def test_python_and_client_are_checked_against_the_installers_pins_before_anything_runs(self):
        python_key = next(k for k in json.loads((self.box.plugin / "skills" / "pptx" / "scripts" / "launcher.json").read_text())
                          if k.startswith("stage1_python_") and k.endswith("_sha256") and (("win32" in k) == IS_WINDOWS))
        for overrides in ({k: "0" * 64 for k in json.loads((self.box.plugin / "skills" / "pptx" / "scripts" / "launcher.json").read_text())
                           if k.startswith("stage1_python_") and k.endswith("_sha256")}, {"stage1_client_sha256": "0" * 64}):
            with self.subTest(sorted(overrides)[0]):
                result = self.install(installer=self.box.installer(**overrides))
                self.assertEqual(result.returncode, 68, result.stdout + result.stderr)
                self.assertIn("cause HASH_MISMATCH", status_lines(result.stdout)[0])
                self.assertIn("SHA-256 this installer carries", status_lines(result.stdout)[0])
                self.assertNotIn("/dl/plugin/latest.json", [r["path"] for r in self.api.requests])
                self.assertEqual(sorted(p.name for p in (self.box.home / "staging").iterdir()), [])
        self.assertTrue(python_key)

    def test_an_installer_without_release_keys_refuses_to_run(self):
        result = self.install(installer=self.box.installer(manifest_key_1_kid="manifest-unset"))
        self.assertEqual(result.returncode, 78, result.stdout + result.stderr)
        self.assertIn("carries no release signing key", status_lines(result.stdout)[0])
        self.assertEqual([r for r in self.api.requests], [], "nothing is downloaded")

    def test_the_repository_installers_carry_the_launcher_pins(self):
        import sync_launchers
        config = json.loads((ROOT / "plugins" / "theodore" / "skills" / "pptx" / "scripts" / "launcher.json").read_text())
        for kind, path in sync_launchers.INSTALLERS.items():
            text = path.read_bytes().decode("utf-8")
            for key, value in sync_launchers.installer_pins(config).items():
                if kind == "cmd" and key.startswith("PIN_PYTHON_") and key != "PIN_PYTHON_win32_x64":
                    continue
                if kind == "sh" and key == "PIN_PYTHON_win32_x64":
                    continue
                self.assertIn(value, text, f"{path.name}: {key}")
            self.assertNotIn("latest.txt", text)


@unittest.skipIf(IS_WINDOWS, "install.sh's address loop; install.cmd's runs on Windows")
class InstallerEveryAddress(unittest.TestCase):
    """RC9: install.sh's downloads from Theodore's hosts try each address in turn. curl itself moves to the next
    address only when the TCP connection fails, never after a TLS handshake that hangs or is reset, and --retry starts
    from the same first address again. The installer's own loop (curl_host) is run here with the real curl; a stand-in
    curl only turns each `--resolve host:port:ADDRESS` into a `--connect-to` the local port that plays that address,
    and trusts the test certificate. A stand-in getent is the resolver."""

    HOST = "dl.theodore.test"
    DEAD, LIVE = "198.51.100.7", "198.51.100.8"

    def setUp(self):
        import shutil
        import tempfile
        from support import AddressBench
        self.real_curl = shutil.which("curl")
        if not self.real_curl:
            self.skipTest("curl is not installed")
        self.dir = Path(tempfile.mkdtemp(prefix="theodore-addr-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.bench = AddressBench(self.dir, self.HOST)
        self.addCleanup(self.bench.close)
        text = (ROOT / "install" / "install.sh").read_text()
        begin = text.index("# --- every address of Theodore's hosts (begin) ---")
        end = text.index("# --- every address of Theodore's hosts (end) ---")
        (self.dir / "block.sh").write_text(text[begin:end])
        import re
        # the time install.sh gives each address to connect and finish the handshake (its curl --connect-timeout)
        self.per_address = float(re.search(r"--connect-timeout (\d+) --resolve", text[begin:end]).group(1))
        fake = self.dir / "bin"
        fake.mkdir()
        (fake / "curl").write_text(f"""#!{sys.executable}
import os, sys
ports = dict(pair.split("=") for pair in os.environ["FAKE_PORTS"].split())
args, address, connect = [], "-", "-"
words = iter(sys.argv[1:])
for word in words:
    if word == "--resolve":
        host, port, ip = next(words).split(":", 2)
        address = ip.strip("[]")
        args += ["--connect-to", f"{{host}}:{{port}}:127.0.0.1:{{ports[address]}}"]
        continue
    if word == "--connect-timeout":
        connect = next(words)
        args += [word, connect]
        continue
    args.append(word)
with open(os.environ["CURL_LOG"], "a") as log:
    log.write(f"{{address}} {{connect}}\\n")
first = ["-q"] if args[:1] == ["-q"] else []
os.execv(os.environ["REAL_CURL"], [os.environ["REAL_CURL"], *first, "--cacert", os.environ["FAKE_CA"], *args[len(first):]])
""")
        (fake / "getent").write_text('#!/bin/sh\necho "getent $*" >> "$RESOLVER_LOG"\n'
                                     '[ "$1" = ahostsv4 ] && for a in $FAKE_V4; do echo "$a STREAM $2"; done\nexit 0\n')
        for name in ("curl", "getent"):
            (fake / name).chmod(0o755)
        self.env = {"PATH": f"{fake}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}", "HOME": str(self.dir),
                    "REAL_CURL": self.real_curl, "FAKE_CA": self.bench.cert, "CURL_LOG": str(self.dir / "curl.log"),
                    "RESOLVER_LOG": str(self.dir / "resolver.log"), "FAKE_V4": f"{self.DEAD} {self.LIVE}"}
        self.url = f"https://{self.HOST}:{self.bench.live}/x"

    def run_block(self, script: str, dead_port: int, env: dict | None = None):
        import subprocess
        import time
        for log in ("curl.log", "resolver.log"):
            (self.dir / log).write_text("")
        env = {**self.env, "FAKE_PORTS": f"{self.DEAD}={dead_port} {self.LIVE}={self.bench.live}", "URL": self.url,
               "OUT": str(self.dir / "out"), **(env or {})}
        began = time.monotonic()
        done = subprocess.run(["/bin/sh", "-c", f'. "{self.dir / "block.sh"}"\n{script}'], env=env, capture_output=True,
                              text=True, timeout=120, cwd=str(self.dir))
        return done, time.monotonic() - began, (self.dir / "curl.log").read_text().split("\n")[:-1]

    def within(self, script: str, waits: int, every_dead: bool = False) -> float:
        """The longest a run of `script` may take when `waits` addresses each use up their own time: that time, plus
        half of one more (an address tried twice, or a timeout doubled, is caught), plus twice what the same script
        takes, with as many curl calls, when the dead address refuses at once (the shell, the stand-in curl and curl
        itself: slow on a loaded machine), measured now, the shorter of two runs (a test's first run is slowed by cold
        caches, which would hide a doubled wait). A fixed bound failed under load (9.9 s against 9.0 for one 4 s
        address)."""
        fast = {"FAKE_PORTS": f"{self.DEAD}={self.bench.refused} {self.LIVE}={self.bench.refused}"} if every_dead else None
        baseline = min(self.run_block(script, self.bench.refused, fast)[1] for _ in range(2))
        return waits * self.per_address + self.per_address / 2 + 2 * baseline

    def test_a_dead_first_address_falls_over_to_the_next_and_is_remembered(self):
        twice = ('curl_host 3 "$URL" -q -fsS --proto =https --connect-timeout 20 -m 60 -o "$OUT"; echo " rc=$?"\n'
                 'curl_host 3 "$URL" -q -fsS --proto =https --connect-timeout 20 -m 60 -o "$OUT"; echo " rc=$?"')
        for dead in ("silent", "no_accept", "refused"):         # the handshake that hangs: the case a user met
            with self.subTest(dead=dead):
                bound = self.within(twice, 1)
                done, took, calls = self.run_block(twice, getattr(self.bench, dead))
                self.assertEqual(done.stdout.split(), ["200", "rc=0", "200", "rc=0"], done.stdout + done.stderr)
                self.assertEqual((self.dir / "out").read_bytes(), b"ok")
                # 4 s for the dead address at most, then the live one; the second request starts with the live one
                self.assertEqual(calls, [f"{self.DEAD} 4", f"{self.LIVE} 4", f"{self.LIVE} 4"])
                self.assertLess(took, bound, f"{dead}: {took:.1f} s")

    def test_the_body_is_sent_again_to_the_next_address(self):
        script = 'CURL_DATA=\'{"code":"ABCD-1234"}\'\ncurl_host 1 "$URL" -q -sS --proto =https -m 60 -o "$OUT"; echo " rc=$?"'
        done, _took, calls = self.run_block(script, self.bench.refused)
        self.assertEqual(done.stdout.split(), ["200", "rc=0"], done.stdout + done.stderr)
        self.assertEqual((self.dir / "out").read_text(), '{"code":"ABCD-1234"}')
        self.assertEqual(calls, [f"{self.DEAD} 4", f"{self.LIVE} 4"])

    def test_every_address_dead_fails_within_bounds(self):
        script = 'curl_host 1 "$URL" -q -fsS --proto =https --connect-timeout 20 -m 60 -o "$OUT"; echo " rc=$?"'
        bound = self.within(script, 1, every_dead=True)          # the silent address's own time, once; the refused one at once
        done, took, calls = self.run_block(script, self.bench.silent, {"FAKE_PORTS": f"{self.DEAD}={self.bench.silent} "
                                                                                     f"{self.LIVE}={self.bench.refused}"})
        self.assertEqual(done.stdout.split()[0], "000", done.stdout + done.stderr)
        self.assertNotEqual(done.stdout.split()[1], "rc=0")
        self.assertEqual(calls, [f"{self.DEAD} 4", f"{self.LIVE} 4"])
        self.assertLess(took, bound, f"{took:.1f} s")

    def test_a_slow_link_gets_the_callers_own_connect_time_once(self):
        # every address only ran out of its 4 s: the first is tried once more with the caller's own connect timeout
        script = 'curl_host 1 "$URL" -q -fsS --proto =https --connect-timeout 8 -m 60 -o "$OUT"; echo " rc=$?"'
        done, _took, calls = self.run_block(script, self.bench.slow, {"FAKE_PORTS": f"{self.DEAD}={self.bench.slow} "
                                                                                   f"{self.LIVE}={self.bench.slow}"})
        self.assertEqual(done.stdout.split(), ["200", "rc=0"], done.stdout + done.stderr)
        self.assertEqual(calls, [f"{self.DEAD} 4", f"{self.LIVE} 4", f"{self.DEAD} 8"])

    def test_with_a_proxy_curl_runs_as_before(self):
        script = 'curl_host 3 "$URL" -q -fsS --proto =https --connect-timeout 20 -m 20 -o "$OUT"; echo " rc=$?"'
        proxy = f"http://127.0.0.1:{self.bench.refused}"
        for name in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY"):
            with self.subTest(proxy=name):
                done, _took, calls = self.run_block(script, self.bench.silent, {name: proxy})
                self.assertNotEqual(done.stdout.split()[-1], "rc=0")
                self.assertEqual(calls, ["- 20"], "one curl, its own address choice, its own wait")
                self.assertEqual((self.dir / "resolver.log").read_text(), "")


@unittest.skipIf(IS_WINDOWS, "POSIX activation fixture without a listening socket")
class ActivationResponse(unittest.TestCase):
    def test_activation_checks_the_transport_and_content_before_replacing_the_pending_login(self):
        import subprocess
        import tempfile

        source = (ROOT / "install" / "install.sh").read_text()
        helpers = source[source.index("IT_URL="):source.index("fetch() {")]
        activation = source[source.index("RATE_WAIT= LIMIT_REFUSED="):source.index("# --- 2. Python")]
        script = """
status() { printf '%s\n' "$3" "$5"; exit "$2"; }
say() { printf '%s\n' "$*"; }
host_of() { echo installer; }
proto() { echo =https; }
curl_host() {
  shift 2
  while [ "$#" -gt 0 ]; do
    case "$1" in
      -D) printf 'HTTP/1.1 %s\r\nContent-Type: %s\r\n%s\r\n' "$MOCK_HTTP" "$MOCK_MIME" "$MOCK_HEADERS" > "$2" ;;
      -o) printf '%s' "$MOCK_BODY" > "$2" ;;
    esac
    shift
  done
  printf '%s' "$MOCK_HTTP"
  printf '%s' "$MOCK_ERROR" >&2
  return "$MOCK_EXIT"
}
"""
        saved = '{"installation_id":"old","installation_secret":"old","entitlement_token":"old"}'
        valid = '{"installation_id":"new","installation_secret":"new","entitlement_token":"new"}'
        cases = (
            ("200", "text/html", "<html>private page", "", "", "0", "WEB_FILTER"),
            ("200", "application/json", "{invalid}", "", "", "0", "WEB_FILTER"),
            ("429", "text/html", "<html>private page", "cF-rAy: fake-limit", "", "0", "NETWORK"),
            ("429", "text/html", "<html>private page", "", "", "0", "WEB_FILTER"),
            ("403", "application/json", '{"error":{"code":"account_suspended"}}', "CF-RAY: fake-forbidden", "", "0", "REFUSED"),
            ("403", "application/json", '{"error":{"code":"entitlement_inactive"}}', "", "", "0", "REFUSED"),
            ("403", "application/json", '{"unrelated":"not an error envelope"}', "CF-RAY: fake-forbidden", "", "0", "NETWORK"),
            ("400", "application/json", '{"error":"future_code"}', "CF-RAY: fake-bad", "", "0", "NETWORK"),
            ("409", "application/json", '{"error":{"code":"future_code"}}', "CF-RAY: fake-conflict", "", "0", "NETWORK"),
            ("200", "application/json", valid, "", "", "18", "NETWORK"),
            ("302", "text/plain", "", "Location: https://foreign.invalid/?secret=hidden", "", "0", "WEB_FILTER"),
            ("000", "", "", "", "CONNECT tunnel failed, response 403", "56", "WEB_FILTER"),
            ("000", "", "", "", "Failed to connect to api.theodoreand.ai port 443: Connection refused", "7", "UNREACHABLE"),
            ("000", "", "", "", "OpenSSL SSL_connect: Connection reset by peer", "35", "NETWORK"),
            ("000", "", "", "", "SSL certificate problem: unable to get local issuer certificate", "35", "TLS_INTERCEPT"),
            ("000", "", "", "", "Received HTTP code 407 from proxy after CONNECT", "56", "PROXY_AUTH"),
            ("201", "application/json; charset=utf-8", valid, "", "", "0", ""),
        )
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            (home / "state").mkdir()
            pending = home / "state" / "activation.pending"
            for http, mime, body, headers, error, exit_code, cause in cases:
                with self.subTest(http=http, mime=mime, headers=headers, cause=cause, error=error):
                    pending.write_text(saved)
                    result = subprocess.run(
                        ["sh", "-c", script + helpers + activation],
                        env={**os.environ, "WORK": folder, "HOME_DIR": folder, "CODE": "ABCD-1234",
                             "API_BASE": "https://api.theodoreand.ai", "PLAT": "linux", "ARCH": "x64",
                             "PIN_CLIENT_VERSION": "0.5.16", "MOCK_HTTP": http, "MOCK_MIME": mime,
                             "MOCK_BODY": body, "MOCK_HEADERS": headers, "MOCK_ERROR": error, "MOCK_EXIT": exit_code},
                        capture_output=True, text=True, check=False,
                    )
                    continued = cause in ("REFUSED", "UNREACHABLE", "")
                    self.assertEqual(result.returncode, 0 if continued else 68, result.stdout + result.stderr)
                    if not continued:
                        self.assertIn(f"cause {cause}", result.stdout)
                    if cause == "REFUSED":
                        self.assertEqual((home / "activation.refused").read_text(), body)
                        self.assertNotIn("WEB_FILTER", result.stdout)
                    if cause == "UNREACHABLE":
                        self.assertIn("the Theodore service could not be reached", result.stdout)
                        self.assertNotIn("WEB_FILTER", result.stdout)
                    if headers.lower().startswith("cf-ray:") and not continued:
                        self.assertIn(f"sign-in (HTTP {http})", result.stdout)
                    self.assertEqual(pending.read_text(), saved if cause else valid)
                    for private in ("private page", "secret=hidden", "ABCD-1234"):
                        self.assertNotIn(private, result.stdout + result.stderr)


class InstallerNetworkRegressions(unittest.TestCase):
    def test_the_client_reports_the_account_state_from_a_saved_403(self):
        import tempfile
        from unittest.mock import patch
        from theodore_client import account, core

        with tempfile.TemporaryDirectory() as folder, patch.object(core, "_CONFIG", {"site_base": "https://theodoreand.ai"}):
            response = Path(folder) / "activation.refused"
            for code, detail in (("account_suspended", "suspended"), ("entitlement_inactive", "not active")):
                with self.subTest(code=code):
                    response.write_text(json.dumps({"error": {"code": code}}))
                    result = account.activation_refused(str(response))
                    self.assertEqual(result.name, "NO_ENTITLEMENT")
                    self.assertIn(code, result.summary)
                    self.assertIn(detail, result.tell_user)

    def test_windows_activation_requires_specific_connect_tunnel_evidence(self):
        source = (ROOT / "install" / "install.cmd").read_text()
        activation = source.split('call :response_cause "%ANSWER%"', 1)[1].split("\n:code_not_saved", 1)[0]
        self.assertNotIn("CONNECT.*failed", activation)
        self.assertNotIn("CONNECT.*refused", activation)
        self.assertIn("CONNECT tunnel failed", activation)
        self.assertIn('if "%CRC%"=="7" goto :code_unreachable', activation)

    def test_windows_installer_does_not_infer_certificate_failure_from_exit_35(self):
        source = (ROOT / "install" / "install.cmd").read_text()
        fetch = source.split("\n:fetch\n", 1)[1].split("\n:curl_host\n", 1)[0]
        self.assertNotIn('if "%CRC%"=="35" set "CAUSE=TLS_INTERCEPT"', fetch)
        self.assertIn("SEC_E_UNTRUSTED_ROOT", source)

    def test_windows_activation_403_checks_the_refusal_before_calling_it_a_filter(self):
        source = (ROOT / "install" / "install.cmd").read_text()
        self.assertNotIn('if "%HTTP%"=="403" goto :code_filter', source)
        self.assertIn('if "%HTTP%"=="403" goto :code_account_refused', source)
        refusal = source.split("\n:code_account_refused\n", 1)[1].split("\n:code_filter\n", 1)[0]
        self.assertIn('call :activation_object "%ANSWER%"', refusal)
        self.assertIn('"%WORK%\\activation.refused"', refusal)


if __name__ == "__main__":
    unittest.main()
