"""The update check is due by the wall clock kept on disk, and every entry point asks (client 0.5.5).

Before, it ran only at a session's first skill load and on the service's six-hour clock counted from its start: the
owner's computer (28 Nov) sat on client 0.5.2 with its last check 34 hours old, its service restarted often and used
through the tools. Now: six hours since the last check or attempt by any process (update.json), a moved channel or an
engine downloaded and not applied make it due; each command, the MCP server's start, every call the service answers
and the service's own clock ask; not due costs a stat and no network; due, the check starts without anyone waiting."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # also when run as tests.<module>
import support  # noqa: E402,F401  (puts the client on the path)
from support import ClientCase  # noqa: E402
from fake_api import iso  # noqa: E402
from service_support import make_runtime  # noqa: E402
from theodore_client import account, api, cli, commands, core, credentials, install, usage  # noqa: E402

HOURS = 3600


class HomeCase(unittest.TestCase):
    def setUp(self):
        home = Path(tempfile.mkdtemp(prefix="theodore-due-"))
        self.addCleanup(shutil.rmtree, home, True)
        (home / "bin").mkdir()
        (home / "bin" / "launcher.json").write_text(json.dumps({"api_base": "http://127.0.0.1:9", "dl_base": "http://127.0.0.1:9"}))
        (home / "bin" / ("theodore.cmd" if core.IS_WINDOWS else "theodore")).write_text("")
        saved = (core._HOME, core._CONFIG)
        core._HOME, core._CONFIG = core.Home(home), None
        self.addCleanup(lambda: setattr(core, "_HOME", saved[0]) or setattr(core, "_CONFIG", saved[1]))
        self.enterContext(mock.patch.dict(os.environ, {"THEODORE_HOME": str(home)}))
        self.addCleanup(install.set_update_hook, None)
        self.home = home

    def checked(self, hours_ago: float, **more) -> None:
        from theodore_client import __version__
        when = int(time.time() - hours_ago * HOURS)
        install.save_update_state(**{"last_check": when, "last_attempt": when, "checked_client": __version__, **more})


class DueByTheClockOnDisk(HomeCase):
    def test_six_hours_since_the_last_check_or_attempt_whoever_made_it(self):
        self.assertTrue(install.update_due(), "never checked")
        self.checked(5.9)
        self.assertFalse(install.update_due())
        self.checked(34)                                    # the owner's computer
        self.assertTrue(install.update_due())
        install.save_update_state(last_attempt=int(time.time()))        # an attempt that failed counts
        self.assertFalse(install.update_due())

    def test_a_moved_channel_and_an_engine_waiting_to_be_applied_are_due_at_once(self):
        self.checked(0)
        install.nudge_update("1.0.0-rc.42")
        self.assertTrue(install.update_due())
        install.save_update_state(nudge_pending=False)
        self.checked(0)
        self.assertFalse(install.update_due())
        install.save_update_state(pending={"version": "1.0.0-rc.42", "sha256": "x"})
        self.assertTrue(install.update_due())
        with mock.patch.object(core.Job, "alive", return_value=True):
            self.assertFalse(install.update_due(), "still downloading: its job applies it")

    def test_not_due_is_a_stat_and_starts_nothing(self):
        self.checked(1)
        with mock.patch.object(core.Job, "spawn") as spawn, mock.patch.object(install, "fetch_channel_manifest") as fetch:
            self.assertFalse(install.check_updates_when_due())
        spawn.assert_not_called()
        fetch.assert_not_called()

    def test_a_plugin_check_due_alone_starts_nothing_from_a_command(self):
        # 0.5.26 CI: a published plugin with no attempt recorded yet (a fresh set-up) made every command start the
        # per-assistant plugin job, one process more on the hot path. It rides on the channel check instead.
        make_runtime(self.home)
        self.checked(1, plugin_latest="0.5.26")
        self.assertTrue(install.plugin_update_due(install.update_state()))
        with mock.patch.object(core.Job, "spawn") as spawn, mock.patch.object(install, "fetch_channel_manifest") as fetch:
            self.assertFalse(install.check_updates_when_due())
            self.assertIsNone(install.check_updates(wait=0.0, timeout=1.0))
        spawn.assert_not_called()
        fetch.assert_not_called()

    def test_due_it_starts_one_detached_check_and_never_waits(self):
        make_runtime(self.home)
        self.checked(34)
        with mock.patch.object(core.Job, "spawn") as spawn, mock.patch.object(core.Job, "alive", return_value=False):
            self.assertTrue(install.check_updates_when_due())
        spawn.assert_called_once_with(["update", "--check-job"])
        with mock.patch.object(core.Job, "spawn") as spawn, mock.patch.object(core.Job, "alive", return_value=True):
            self.assertFalse(install.check_updates_when_due(), "one at a time")
        spawn.assert_not_called()

    def test_the_detached_check_leaves_the_first_engine_to_setup(self):
        setup = core.Job("setup")
        setup.update(pid=0, phase="downloading runtime")
        with mock.patch.object(core.Job, "spawn") as spawn:
            self.assertFalse(install.check_updates_when_due())
            make_runtime(self.home)
            setup.begin("first engine")
            self.assertFalse(install.check_updates_when_due())
        spawn.assert_not_called()

    def test_in_the_service_it_wakes_the_services_clock_instead(self):
        self.checked(34)
        woken = []
        install.set_update_hook(lambda: woken.append(1))
        with mock.patch.object(core.Job, "spawn") as spawn:
            self.assertTrue(install.check_updates_when_due())
        self.assertEqual(woken, [1])
        spawn.assert_not_called()

    def test_never_in_a_cloud_sandbox_and_never_raises(self):
        self.checked(34)
        with mock.patch.object(core, "cloud_sandbox", return_value=True), mock.patch.object(core.Job, "spawn") as spawn:
            self.assertFalse(install.check_updates_when_due())
        spawn.assert_not_called()
        with mock.patch.object(install, "update_state", side_effect=OSError("disk")):
            self.assertFalse(install.check_updates_when_due())


class TheServicesClock(HomeCase):
    def clock(self, running: int = 0):
        from theodore_client.service import timers
        service = mock.Mock()
        service.draining = False
        service.router.running = running
        clock = timers.Timers(service)
        return clock, service

    def test_it_asks_a_minute_after_its_start_and_then_every_minute_whatever_its_age(self):
        from theodore_client.service import timers
        clock, _service = self.clock()
        update = [job for job in clock._jobs if job[1] == clock._updates_when_due]
        self.assertEqual(len(update), 1)
        self.assertEqual(update[0][0], timers.UPDATE_EVERY_S)
        self.assertLessEqual(update[0][2] - time.monotonic(), 16.0, "soon after the service starts, not six hours after")
        self.assertLessEqual(timers.UPDATE_EVERY_S, 60.0)

    def test_due_and_idle_it_checks_once_busy_it_waits_for_the_call(self):
        self.checked(34)
        clock, service = self.clock(running=1)
        clock._due = mock.Mock()
        with mock.patch.object(install, "check_updates") as check:
            clock._updates_when_due()
            check.assert_not_called()
            clock._due.set.assert_called_once()                 # asked again at the next tick
            service.router.running = 0
            clock._updates_when_due()
            check.assert_called_once()
            self.assertFalse(check.call_args.kwargs["force"])
            self.assertEqual(check.call_args.kwargs["timeout"], 20)
        self.checked(0)
        with mock.patch.object(install, "check_updates") as check:
            clock._updates_when_due()
            check.assert_not_called()

    def test_a_moved_channel_stays_with_the_nudge_rule(self):
        self.checked(0)
        install.nudge_update("1.0.0-rc.42")
        clock, _service = self.clock()
        with mock.patch.object(install, "check_updates") as check:
            clock._updates_when_due()
            check.assert_not_called()
            clock._nudged()
            check.assert_called_once()
            self.assertTrue(check.call_args.kwargs["force"])
            self.assertEqual(check.call_args.kwargs["timeout"], 20)

    def test_every_call_the_service_answers_asks_the_chat_tools_too(self):
        from theodore_client.service import tools
        call = mock.Mock(tool="chat", env={}, host="claude-desktop", session="s", client_role="relay", proxy=None)
        with mock.patch.object(install, "check_updates_when_due") as asked, \
                mock.patch.dict(tools.HANDLERS, {"chat": lambda service, call: 0}):
            tools.run(mock.Mock(), call)
        asked.assert_called_once()


class SetupAndUpdate(HomeCase):
    def test_a_background_timeout_records_the_attempt_and_emits_one_update_usage_event(self):
        failure = api.NetworkError("the request timed out")
        with (mock.patch.object(install, "fetch_channel_manifest", side_effect=failure) as fetch,
              mock.patch.object(usage, "enabled", return_value=True), mock.patch.object(core, "now", return_value=time.time())):
            self.assertEqual(commands.update_check_job(), 0)
        fetch.assert_called_once_with(timeout=20, record=False)
        state = install.update_state()
        self.assertEqual(len(state["failures"]), 1)
        self.assertEqual(state["failures"][0], {"at": state["last_attempt"], "source": "update-check", "status": "OFFLINE",
                                                "cause": "NETWORK", "reason": str(failure)})
        event, = [json.loads(line) for line in usage.ledger_path().read_text().splitlines()]
        self.assertEqual((event["command"], event["status"], event["cause"]), ("update", "OFFLINE", "NETWORK"))

    def test_failed_and_dead_jobs_are_recorded_once(self):
        failed = core.Job("engine-update")
        failed.begin("download")
        failed.fail("SETUP_FAILED", "the archive could not be verified")
        core.Job("client-update").update(pid=999, phase="download", started=1, run_id="old")
        with (mock.patch.object(core, "pid_alive", return_value=False), mock.patch.object(usage, "record_status") as sent):
            install.observe_update_jobs()
            install.observe_update_jobs()
        self.assertEqual(sent.call_count, 2)
        self.assertEqual({f["cause"] for f in install.update_state()["failures"]}, {"JOB_DIED", "SETUP_FAILED"})

    def test_a_windows_job_without_progress_whose_process_still_runs_is_not_recorded_dead(self):
        # On Windows a record with no progress for STALE_AFTER_S stops blocking a new run (Job.alive), and after a sleep
        # every running job's record is that old. A process that is still the job's own has not died: no JOB_DIED line
        # for it, until its process is gone.
        stale = int(time.time()) - core.Job.STALE_AFTER_S - 60
        core.write_json(core.Job("client-update").path, {"pid": 4242, "phase": "client", "percent": 0, "started": stale, "updated": stale,
                                                         "run_id": "slept", "image": sys.executable, "created": 123.5})
        with (mock.patch.object(core, "IS_WINDOWS", True), mock.patch.object(core, "lock", lambda *a, **k: contextlib.nullcontext()),
              mock.patch.object(core, "_windows_process_facts", return_value=(sys.executable, 123.5)),
              mock.patch.object(usage, "record_status") as sent):
            with mock.patch.object(core, "pid_alive", return_value=True):
                self.assertFalse(core.Job("client-update").alive(), "no progress for 20 minutes: a new run may start")
                install.observe_update_jobs()
                sent.assert_not_called()
            with mock.patch.object(core, "pid_alive", return_value=False):
                install.observe_update_jobs()
            sent.assert_called_once_with("update", "RETRY", "JOB_DIED")

    def test_a_job_replaced_before_it_began_ends_without_a_usage_line(self):
        # A newer run of the same job took the record before this one began (Job.begin): this one ends, and no update
        # failure is counted for it; the newer run reports its own outcome.
        core.write_json(core.Job("client-update").path, {"pid": 0, "phase": "starting", "percent": 0, "started": int(time.time()),
                                                         "run_id": "newer"})
        with (mock.patch.dict(os.environ, {core.JOB_ENV: "client-update", core.JOB_RUN_ENV: "older"}),
              mock.patch.object(install, "update_client") as installed, mock.patch.object(usage, "send_in_background"),
              mock.patch.object(usage, "record_status") as sent):
            code = cli._main(["update", "--client-job", "9.9.9", "0" * 64, "", "0"])
        self.assertEqual(code, core.Status("RETRY", "", "", None).code)
        installed.assert_not_called()
        sent.assert_not_called()
        self.assertEqual(core.Job("client-update").read()["run_id"], "newer")

    def test_unverified_channel_is_recorded_once(self):
        error = api.setup_failed("HASH_MISMATCH", "the release manifest signature is invalid")
        with (mock.patch.object(install, "fetch_channel_manifest", side_effect=error),
              mock.patch.object(usage, "record_status") as sent):
            install.background_update_check()
        sent.assert_called_once_with("update", "SETUP_FAILED", "HASH_MISMATCH")
        self.assertIn("signature is invalid", install.update_state()["failures"][-1]["reason"])

    def test_setup_fetches_again_if_an_update_accepts_a_newer_manifest_first(self):
        make_runtime(self.home)
        version = "1.0.0-rc.90"
        engine = {"version": version, "kind": "engine-source", "sha256": "test"}
        now = core.now()
        older = {"server_time": iso(now - 1), "engine": engine}
        newer = {"server_time": iso(now), "engine": engine}
        requests = []

        def channel(route, **kwargs):
            self.assertEqual(route, "releases_manifest")
            requests.append(route)
            if len(requests) == 1:
                install.check_updates(wait=0)
                return older
            return newer

        def stage(entry, job):
            self.assertEqual(entry, engine)
            core.write_json(install.engine_dir(version) / ".theodore-engine.json", entry)
            return version

        with (mock.patch.object(credentials, "load", return_value={"installation_secret": "test"}),
              mock.patch.object(api, "call_json", side_effect=channel),
              mock.patch.object(account, "verify_signed", side_effect=lambda doc, *_: doc),
              mock.patch.object(install, "install_runtime"), mock.patch.object(install, "compile_client"),
              mock.patch.object(install, "stage_engine", side_effect=stage),
              mock.patch.object(install, "start_packs_job"), mock.patch.object(install, "refresh_plugin_latest")):
            self.assertEqual(commands.setup_job(), 0)
        self.assertEqual(install.current_engine(), version)
        self.assertEqual(len(requests), 3)


class AClientJumpChecksAgain(HomeCase):
    """7 Dec, a Windows user: the session's first check (client 0.5.6) installed client 0.5.27 and stopped at RETRY
    (the engine needs the newer client) before it chose an engine. That check counted as the session's and as the
    six-hour one, and every later session reached Theodore through the plugin's tools, which ask only the clock: the
    engine stayed on rc.44. A check made by an older client is due for the client it installed, by any entry point."""

    def test_a_check_by_an_older_client_is_due_at_once(self):
        from theodore_client import __version__
        self.checked(0, checked_client="0.5.6")
        self.assertTrue(install.update_due(), "the check that installed this client chose no engine for it")
        self.checked(0, checked_client=__version__)
        self.assertFalse(install.update_due())
        self.checked(0, checked_client="99.0.0")
        self.assertFalse(install.update_due(), "an old service still draining never checks because the new one did")
        install.save_update_state(checked_client=None)
        self.assertTrue(install.update_due(), "a check by a client up to 0.5.27, which kept no record of itself")

    def test_a_check_by_a_client_that_kept_no_record_of_itself_is_due_at_once(self):
        when = int(time.time())
        core.write_json(self.home / "state" / "update.json", {"last_check": when, "last_attempt": when, "checked_session": "s1",
                                                               "latest": "1.0.0-rc.54"})       # as 0.5.6 left it
        self.assertTrue(install.update_due())

    def test_the_new_clients_check_runs_in_the_same_session_and_is_recorded_as_its_own(self):
        for by in ("0.5.6", None):
            with self.subTest(checked_client=by):
                self._the_new_clients_check(by)

    def _the_new_clients_check(self, by):
        from theodore_client import __version__
        install._CLIENT_CHECKED_IN_PROCESS.clear()
        make_runtime(self.home)
        self.enterContext(mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "s1"}))
        self.checked(0, checked_client=by, checked_session="s1")
        with mock.patch.object(install, "fetch_channel_manifest", side_effect=api.NetworkError("offline")) as fetch:
            self.assertIsNone(install.check_updates(wait=0.0, timeout=1.0))
        fetch.assert_called_once()
        self.assertEqual(install.update_state()["checked_client"], __version__)
        self.assertFalse(install.update_due(), "checked once by this client: the six-hour rule again")
        with mock.patch.object(install, "fetch_channel_manifest") as fetch:
            self.assertIsNone(install.check_updates(wait=0.0, timeout=1.0))
        fetch.assert_not_called()

    def test_a_refused_check_is_still_this_clients_and_is_not_repeated(self):
        from theodore_client import __version__
        install._CLIENT_CHECKED_IN_PROCESS.clear()
        make_runtime(self.home)
        self.enterContext(mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "s1"}))
        self.checked(0, checked_client=None, checked_session="s1")      # as a client up to 0.5.27 left it
        refusal = api.ApiError(401, "unauthenticated")
        with mock.patch.object(install, "fetch_channel_manifest", side_effect=refusal):
            with self.assertRaises(core.Status):
                install.check_updates(wait=0.0, timeout=1.0)
        self.assertEqual(install.update_state()["checked_client"], __version__)
        install._CLIENT_CHECKED_IN_PROCESS.clear()             # a later process reads the record on disk
        self.assertFalse(install.update_due(), "a refusal answers for this client: no check by every later call")

    def test_unwritable_state_is_checked_once_per_process(self):
        install._CLIENT_CHECKED_IN_PROCESS.clear()
        make_runtime(self.home)
        self.enterContext(mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": "s1"}))
        self.checked(0, checked_client=None, checked_session="s1")      # as a client up to 0.5.27 left it
        with (mock.patch.object(install, "save_update_state", side_effect=OSError(30, "Read-only file system")),
              mock.patch.object(core, "read_only_state_error", return_value=True),
              mock.patch.object(install, "fetch_channel_manifest", side_effect=api.NetworkError("offline")) as fetch):
            for _ in range(3):
                install.check_updates(wait=0.0, timeout=1.0)
        fetch.assert_called_once()
        self.assertIsNone(install.update_state().get("checked_client"), "nothing could be written")
        self.assertFalse(install.update_due())


class EveryEntryPoint(ClientCase):
    """Against the fake service, in their own processes, as on a computer: what a restart cannot reset."""

    def manifest_calls(self) -> int:
        return len([r for r in self.api.requests if "releases" in r["path"] and "manifest" in r["path"]])

    def set_checked(self, hours_ago: float, **more) -> None:
        path = self.box.home / "state" / "update.json"
        state = json.loads(path.read_text()) if path.exists() else {}
        when = int(time.time() - hours_ago * HOURS)
        state.update(last_check=when, last_attempt=when, **more)
        path.write_text(json.dumps(state))

    def update_state(self) -> dict:
        return json.loads((self.box.home / "state" / "update.json").read_text())

    def test_doctor_includes_the_latest_update_failure(self):
        self.ready()
        self.set_checked(0, failures=[{"at": 1760000000, "source": "client-update", "reason": "download timed out"}])
        done = self.client("doctor")
        self.assertIn("last update failure:", done.stdout)
        self.assertIn("(client-update): download timed out", done.stdout)

    def test_any_command_starts_the_check_when_it_is_due_and_only_then(self):
        self.ready()
        self.set_checked(34)
        before = self.manifest_calls()
        self.client("status")                 # not a skill load, not a guide: before 0.5.5 this never checked
        self.box.wait_jobs()
        self.assertEqual(self.manifest_calls(), before + 1)
        self.assertGreater(self.update_state()["last_check"], time.time() - 120)
        self.client("status")
        self.client("version")
        self.box.wait_jobs()
        self.assertEqual(self.manifest_calls(), before + 1, "not due again for six hours, in any process")

    def test_the_pptx_manual_checks_itself_and_starts_no_second_check(self):
        """`guide pptx` and `skill pptx` check in the foreground and apply what they find before they answer: a detached
        check started by the same command took the check from them (the CI's flaky engine test, 29 Nov)."""
        from theodore_client import cli
        self.assertTrue(cli._checks_itself(["skill", "pptx"]))
        self.assertTrue(cli._checks_itself(["guide", "pptx", "--part", "2"]))
        self.assertFalse(cli._checks_itself(["guide", "pptx", "build-api"]), "a section of the manual does not check")
        self.assertFalse(cli._checks_itself(["guide", "deck-design"]))
        self.ready()
        self.set_checked(34)
        before = self.manifest_calls()
        self.client("guide", "pptx")
        self.box.wait_jobs()
        self.assertEqual(self.manifest_calls(), before + 1, "one check: the manual's own")
        self.assertFalse((self.box.home / "state" / "jobs" / "update-check.json").exists(), "no detached check beside it")

    def test_the_mcp_servers_start_starts_it(self):
        self.ready()
        self.set_checked(34)
        before = self.manifest_calls()
        self.client("mcp")                    # the host starts the server; it ends with its input
        self.box.wait_jobs()
        self.assertEqual(self.manifest_calls(), before + 1)

    def test_a_moved_channel_is_checked_by_the_next_command_once(self):
        self.ready()
        self.set_checked(0, nudge_pending=True)
        state = self.update_state()
        state.update(last_check=0, last_attempt=0)
        (self.box.home / "state" / "update.json").write_text(json.dumps(state))
        before = self.manifest_calls()
        self.client("status")
        self.box.wait_jobs()
        self.assertEqual(self.manifest_calls(), before + 1)
        self.assertFalse(self.update_state().get("nudge_pending"), "taken by the check, not one check per command")
        self.client("status")
        self.box.wait_jobs()
        self.assertEqual(self.manifest_calls(), before + 1)



class WindowsJobRecords(HomeCase):
    """Job.alive on Windows: a starting record (run id, no process yet) holds for its start; after that only a recorded
    identity proves that a live number is the job's (a number may be reused); a record without one never does."""

    def test_a_starting_record_holds_and_an_identity_less_one_does_not(self):
        job = core.Job("packs")
        core.write_json(job.path, {"pid": 0, "phase": "starting", "started": int(time.time()), "run_id": "1"})
        with mock.patch.object(core, "IS_WINDOWS", True):
            self.assertTrue(job.alive(), "a job being started: no second one")
        core.write_json(job.path, {"pid": 4242, "phase": "download", "started": int(time.time()), "updated": int(time.time())})
        with mock.patch.object(core, "IS_WINDOWS", True), mock.patch.object(core, "pid_alive", return_value=True):
            self.assertFalse(job.alive(), "a live number without a recorded identity may be another program's")

    def test_a_recorded_identity_must_match(self):
        job = core.Job("packs")
        now = int(time.time())
        core.write_json(job.path, {"pid": 4242, "phase": "download", "started": now, "updated": now,
                                   "image": "C:\\py\\python.exe", "created": 1000.5})
        with mock.patch.object(core, "IS_WINDOWS", True), mock.patch.object(core, "pid_alive", return_value=True):
            with mock.patch.object(core, "_windows_process_facts", return_value=("C:\\py\\python.exe", 1000.5)):
                self.assertTrue(job.alive())
            with mock.patch.object(core, "_windows_process_facts", return_value=("C:\\other\\app.exe", 2000.0)):
                self.assertFalse(job.alive(), "the PID now belongs to another process")


class SetupBeforeSignIn(HomeCase):
    """0.5.26: on a fresh home the first command starts setup and skips the check while setup runs. Setup before sign-in
    records the attempt, as the check would (it can only answer SIGN_IN_REQUIRED), so the next command starts no check
    job (on Windows that job was the extra process tests.test_launcher HotPath counted)."""

    def test_setup_without_sign_in_leaves_the_check_not_due(self):
        self.assertTrue(install.update_due())
        with mock.patch.object(install, "install_runtime"), mock.patch.object(install, "compile_client"), \
                mock.patch.object(account, "import_pending_activation"), mock.patch.object(credentials, "load", return_value=None), \
                mock.patch.object(commands.Job, "begin"), mock.patch.object(commands.Job, "finish"):
            self.assertEqual(commands.setup_job(), 0)
        self.assertFalse(install.update_due())
        with mock.patch.object(install.Job, "spawn") as spawn:
            self.assertFalse(install.check_updates_when_due())
        spawn.assert_not_called()


class BackgroundJobsWaitForTheNewClient(HomeCase):
    """8 Dec, TR-NZM0AE and TR-2WVX89 (Windows, install 64b57798): client 0.5.13, started by plugin 0.5.32 before its own
    switch, ran its packs job beside client 0.5.32's and failed with WinError 3 (the 0.5.13 installer takes no per-pack
    lock: 802b914). The same order left Claude Code's plugin copy behind: the check that brings a client started the
    plugin job in the client before it. A check that hands over to a newer client starts neither job; that client
    checks at once and starts them in its own code."""

    def check(self, client_version: str, **state):
        from theodore_client import __version__
        make_runtime(self.home)
        install.save_update_state(**state)
        manifest = {"server_time": iso(time.time()), "engine": {}, "packs": [{"id": "icons", "version": "1.0.0", "sha256": "a" * 64}],
                    "client": {"version": client_version, "sha256": "b" * 64} if client_version else {}}
        self.assertNotEqual(__version__, "99.0.0")
        with (mock.patch.object(install, "fetch_channel_manifest", return_value=manifest),
              mock.patch.object(install, "engine_artifact", return_value={}),     # no engine to change: the jobs alone
              mock.patch.object(install, "refresh_plugin_latest"),
              mock.patch.object(install, "start_plugin_update") as plugin,
              mock.patch.object(install, "start_packs_job") as packs,
              mock.patch.object(core.Job, "spawn") as spawn,
              mock.patch.object(core.Job, "alive", return_value=False)):
            install.check_updates(force=True, wait=0.0, timeout=1.0)
        return plugin, packs, spawn

    def test_a_check_that_hands_over_starts_no_packs_or_plugin_job_of_its_own(self):
        plugin, packs, spawn = self.check("99.0.0")
        self.assertEqual([c.args[0][:2] for c in spawn.call_args_list], [["update", "--client-job"]])
        plugin.assert_not_called()
        packs.assert_not_called()
        self.assertEqual(install.published_packs(), ["icons"], "the packs are remembered for the new client")

    def test_the_same_client_starts_both(self):
        from theodore_client import __version__
        plugin, packs, spawn = self.check(__version__)
        spawn.assert_not_called()
        plugin.assert_called_once()
        packs.assert_called_once()

    def test_a_switch_that_keeps_failing_leaves_the_work_to_this_client(self):
        failed = [{"at": int(time.time()) - 60, "source": "client-update", "status": "RETRY", "cause": "NETWORK", "reason": "x"}]
        plugin, packs, _spawn = self.check("99.0.0", failures=failed)
        plugin.assert_called_once()
        packs.assert_called_once()

    def test_a_client_below_the_launchers_pin_is_no_hand_over(self):
        with mock.patch.object(install, "pinned_client", return_value="100.0.0"):
            plugin, packs, spawn = self.check("99.0.0")
        spawn.assert_not_called()
        plugin.assert_called_once()
        packs.assert_called_once()


if __name__ == "__main__":
    unittest.main()
