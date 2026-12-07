"""A session's start asks, cheaply, whether a release came out (client 0.5.31).

Before, the channel was checked at most every six hours by the clock on disk (install.update_due), or at a session's
first command when that command ran the check itself: a plugin fix published at noon reached a computer whose last check
was at eleven by five, whatever sessions it opened meanwhile. Now each session's start (the MCP server's start, the
service's session open) asks the two documents the update path reads, with the tags they last answered (If-None-Match),
at most once every fifteen minutes per Theodore home: a 304 is the whole cost; a document that moved marks the update
due (install.nudge_update) and the existing update path runs as for any moved channel. Nothing of it is waited for.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # also when run as tests.<module>
import support  # noqa: E402,F401  (puts the client on the path)
from service_support import make_runtime  # noqa: E402
from theodore_client import __version__, account, api, core, credentials, install  # noqa: E402

MINUTES = 60
PLUGIN_TAG = '"d43667fc1de101d2c4a7b4f991531d1e"'
MANIFEST_TAG = '"m-1"'


class ProbeCase(unittest.TestCase):
    def setUp(self):
        home = Path(tempfile.mkdtemp(prefix="theodore-probe-"))
        self.addCleanup(shutil.rmtree, home, True)
        (home / "bin").mkdir()
        (home / "bin" / "launcher.json").write_text(json.dumps({"api_base": "http://127.0.0.1:9", "dl_base": "http://127.0.0.1:9"}))
        (home / "bin" / ("theodore.cmd" if core.IS_WINDOWS else "theodore")).write_text("")
        saved = (core._HOME, core._CONFIG)
        core._HOME, core._CONFIG = core.Home(home), None
        self.addCleanup(lambda: setattr(core, "_HOME", saved[0]) or setattr(core, "_CONFIG", saved[1]))
        self.enterContext(mock.patch.dict(os.environ, {"THEODORE_HOME": str(home)}))
        for name in ("THEODORE_EPHEMERAL", "CLAUDE_CODE_REMOTE"):
            os.environ.pop(name, None)
        self.addCleanup(install.set_update_hook, None)
        self.enterContext(mock.patch.object(credentials, "load", return_value={"installation_secret": "secret"}))
        self.enterContext(mock.patch.object(core, "cloud_sandbox", return_value=False))
        # the signature is the update path's to check (check_updates verifies again); here the documents are given whole
        self.enterContext(mock.patch.object(account, "verify_signed", side_effect=lambda envelope, *a, **k: envelope["manifest"]))
        make_runtime(home)
        self.home = home
        self.sent: list[tuple[str, dict, float]] = []

    def known(self, *, engine="1.0.0-rc.50", plugin="0.5.30", minutes_ago=7 * 60) -> None:
        """What the last full check learned: the engine the channel offered, the plugin's latest version."""
        when = int(time.time() - minutes_ago * MINUTES)
        install.save_update_state(last_check=when, last_attempt=when, checked_client=__version__, latest=engine,
                                  plugin_latest=plugin, guides={"pptx": "g1"})

    def channel(self, *, engine="1.0.0-rc.50", client=__version__, plugin="0.5.30", plugin_status=200,
                manifest_status=200, delay=0.0, error=None):
        """The two answers: plugin/latest.json on the download host, the channel manifest on the API."""
        manifest = {"schema": "theodore-channel-manifest@1", "engine": {"version": engine, "sha256": "e" * 64},
                    "client": {"version": client, "sha256": "c" * 64}, "guides": {"pptx": "g1"}, "kill": False,
                    "server_time": "2026-12-07T00:00:00Z"}
        plugin_doc = {"schema": "theodore-plugin-latest@1", "version": plugin}

        def answer(kind, headers, timeout):
            self.sent.append((kind, dict(headers or {}), timeout))
            if delay:
                time.sleep(delay)
            if error is not None:
                raise error
            if kind == "plugin":
                if plugin_status == 304:
                    return 304, {"ETag": PLUGIN_TAG}, b""
                return 200, {"ETag": PLUGIN_TAG}, json.dumps({"manifest": plugin_doc, "signature": "s", "kid": "k"}).encode()
            if manifest_status == 304:
                return 304, {"ETag": MANIFEST_TAG}, b""
            return 200, {"ETag": MANIFEST_TAG}, json.dumps({"manifest": manifest, "signature": "s", "kid": "k"}).encode()

        def request(method, url, **kw):
            assert url.endswith("/plugin/latest.json"), url
            return answer("plugin", kw.get("headers"), kw.get("timeout"))

        def call(route, **kw):
            assert route == "releases_manifest", route
            return answer("manifest", kw.get("headers"), kw.get("timeout"))

        self.enterContext(mock.patch.object(api, "request", side_effect=request))
        self.enterContext(mock.patch.object(api, "call", side_effect=call))


class FifteenMinuteFloor(ProbeCase):
    def test_at_most_once_every_fifteen_minutes_per_home(self):
        self.known()
        self.channel()
        self.assertTrue(install.probe_due(), "never probed, last full check seven hours ago")
        install.probe_updates()
        self.assertEqual([kind for kind, _h, _t in self.sent], ["plugin", "manifest"])
        self.assertFalse(install.probe_due(), "just probed")
        with mock.patch.object(core, "now", return_value=time.time() + 14 * MINUTES):
            self.assertFalse(install.probe_due())
            self.assertFalse(install.probe_updates(), "inside the floor nothing is sent, whoever asks")
        self.assertEqual(len(self.sent), 2)
        with mock.patch.object(core, "now", return_value=time.time() + 16 * MINUTES):
            self.assertTrue(install.probe_due())

    def test_a_full_check_a_moment_ago_counts(self):
        self.known(minutes_ago=5)
        self.assertFalse(install.probe_due())

    def test_not_due_the_session_start_starts_nothing(self):
        self.known()
        self.channel()
        install.probe_updates()
        self.sent.clear()
        with mock.patch.object(threading, "Thread") as thread, mock.patch.object(core.Job, "spawn") as spawn:
            self.assertFalse(install.probe_at_session_start())
        thread.assert_not_called()
        spawn.assert_not_called()
        self.assertEqual(self.sent, [])

    def test_two_session_starts_at_once_send_one_probe(self):
        self.known()
        self.channel(delay=0.2)
        threads = [threading.Thread(target=install.probe_updates) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual([kind for kind, _h, _t in self.sent], ["plugin", "manifest"])


class ConditionalRequests(ProbeCase):
    def test_the_tags_last_answered_are_sent_and_a_304_downloads_nothing(self):
        self.known()
        self.channel()
        install.probe_updates()
        self.assertNotIn("If-None-Match", self.sent[0][1], "nothing held yet")
        self.sent.clear()
        self.channel(plugin_status=304, manifest_status=304)
        with mock.patch.object(core, "now", return_value=time.time() + 16 * MINUTES), \
                mock.patch.object(install, "nudge_update") as nudge, \
                mock.patch.object(install, "check_updates_when_due") as due, \
                mock.patch.object(install, "fetch_channel_manifest") as fetch, \
                mock.patch.object(core.Job, "spawn") as spawn:
            install.probe_updates()
        self.assertEqual([(kind, headers.get("If-None-Match")) for kind, headers, _t in self.sent],
                         [("plugin", PLUGIN_TAG), ("manifest", MANIFEST_TAG)])
        nudge.assert_not_called()
        due.assert_not_called()
        fetch.assert_not_called()
        spawn.assert_not_called()

    def test_an_unchanged_document_answered_whole_moves_nothing(self):
        # the API sends no ETag yet: the manifest comes whole every time, and the same offer is no news
        self.known()
        self.channel()
        with mock.patch.object(install, "nudge_update") as nudge, mock.patch.object(core.Job, "spawn") as spawn:
            install.probe_updates()
            with mock.patch.object(core, "now", return_value=time.time() + 16 * MINUTES):
                install.probe_updates()
        nudge.assert_not_called()
        spawn.assert_not_called()


class NewVersionStartsTheUpdate(ProbeCase):
    def test_a_newer_plugin_marks_the_update_due_and_starts_the_check(self):
        self.known(plugin="0.5.30")
        self.channel(plugin="0.5.31")
        with mock.patch.object(core.Job, "spawn") as spawn, mock.patch.object(core.Job, "alive", return_value=False):
            install.probe_updates()
        self.assertTrue(install.update_state().get("nudge_pending"))
        spawn.assert_called_once_with(["update", "--check-job"])     # the existing update path, as for a moved channel

    def test_a_new_engine_on_the_channel_marks_the_update_due(self):
        self.known(engine="1.0.0-rc.50")
        self.channel(engine="1.0.0-rc.51")
        with mock.patch.object(core.Job, "spawn") as spawn, mock.patch.object(core.Job, "alive", return_value=False):
            install.probe_updates()
        self.assertTrue(install.update_state().get("nudge_pending"))
        spawn.assert_called_once_with(["update", "--check-job"])

    def test_in_the_service_it_wakes_the_services_clock_instead_of_a_job(self):
        self.known(plugin="0.5.30")
        self.channel(plugin="0.5.31")
        woken = []
        install.set_update_hook(lambda: woken.append(1))
        with mock.patch.object(core.Job, "spawn") as spawn:
            install.probe_updates()
        self.assertEqual(woken, [1])
        spawn.assert_not_called()


class OfflineAndBounded(ProbeCase):
    def test_offline_is_silent_and_fast(self):
        self.known()
        self.channel(error=api.NetworkError("no route to host"))
        out, err = io.StringIO(), io.StringIO()
        started = time.monotonic()
        with redirect_stdout(out), redirect_stderr(err), mock.patch.object(core.Job, "spawn") as spawn:
            install.probe_updates()
        self.assertLess(time.monotonic() - started, 1.0)
        self.assertEqual((out.getvalue(), err.getvalue()), ("", ""))
        spawn.assert_not_called()
        self.assertEqual([kind for kind, _h, _t in self.sent], ["plugin"], "the first network failure ends the probe")
        self.assertFalse(install.update_state().get("failures"), "no failure recorded: the next probe asks again")
        self.assertFalse(install.probe_due(), "an offline probe counts for the floor too")

    def test_every_request_is_bounded(self):
        self.known()
        self.channel()
        install.probe_updates()
        self.assertTrue(all(0 < timeout <= install.PROBE_TIMEOUT_S <= 5 for _k, _h, timeout in self.sent), self.sent)

    def test_the_session_start_returns_at_once_whatever_the_network_does(self):
        self.known()
        self.channel(delay=2.0)
        started = time.monotonic()
        self.assertTrue(install.probe_at_session_start())
        self.assertLess(time.monotonic() - started, 0.25, "the probe runs beside the start, never before it")
        install._PROBE_THREAD.join(10)     # noqa: SLF001  not past this test's home

    def test_a_cloud_sandbox_or_no_sign_in_sends_nothing(self):
        self.known()
        self.channel()
        with mock.patch.object(core, "cloud_sandbox", return_value=True):
            self.assertFalse(install.probe_at_session_start())
        with mock.patch.object(credentials, "load", return_value=None):
            self.assertFalse(install.probe_updates())
        self.assertEqual(self.sent, [])


class SessionStartsAsk(ProbeCase):
    def test_the_mcp_servers_start_and_the_services_session_open_ask(self):
        from theodore_client import cli
        from theodore_client.service import timers
        with mock.patch.object(install, "probe_at_session_start") as probe, \
                mock.patch.object(install, "check_updates_when_due"), \
                mock.patch("theodore_client.mcp.serve", return_value=0), \
                mock.patch.object(core, "check_environment"):
            cli.main(["mcp", "--for", "claude-code"])
        probe.assert_called_once_with()
        clock = timers.Timers.__new__(timers.Timers)
        with mock.patch.object(install, "probe_at_session_start") as probe:
            clock.session_opened(object())
        probe.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
