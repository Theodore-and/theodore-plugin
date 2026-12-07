"""The shell can read guidance when the resident service cannot write its startup files."""

import builtins
import contextlib
import errno
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # also when run as tests.<module> (Windows' groups)
from fake_api import b64u, iso, public_key, sign
from service_support import install_engine, make_runtime
from theodore_client import __version__, account, api, cli, commands, core, credentials, device, install, mcp, usage
from theodore_client.contract import CHANNEL_MANIFEST_SCHEMA, ENTITLEMENT_AUD, ENTITLEMENT_FILE_KEY
from theodore_client.service import endpoint, server, texts


class GuideStartLock(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / ".theodore"
        self.enterContext(mock.patch.dict(os.environ, {"HOME": str(self.home.parent), "USERPROFILE": str(self.home.parent),
                                                       "THEODORE_HOME": str(self.home), "CODEX_THREAD_ID": "test-session"},
                                          clear=True))
        self.enterContext(mock.patch.object(core, "_HOME", core.Home(self.home)))
        self.enterContext(mock.patch.object(core, "_CONFIG", None))
        self.enterContext(mock.patch.object(account, "_REFUSAL_STATUS", None))
        self.enterContext(mock.patch.object(commands, "_LAST_HEARTBEAT", 0.0))
        self.real_require = account.require
        self.enterContext(mock.patch.object(account, "require", return_value={"plan": "test"}))
        self.enterContext(mock.patch.object(credentials, "load", return_value={"installation_secret": "test"}))
        self.enterContext(mock.patch.object(api, "call", return_value=(200, {}, b"# Design guide\n\nServed design text.")))
        self.enterContext(mock.patch.object(texts.Texts, "fetch", autospec=True, side_effect=self.fetch))
        make_runtime(self.home)
        install_engine(self.home, "1.0.0-rc.90")
        (self.home / "bin").mkdir()
        core.write_json(self.home / "bin" / "launcher.json",
                        {"api_base": "http://127.0.0.1:9", "dl_base": "http://127.0.0.1:9"})
        self.run_dir = self.home / "state" / "run"
        self.run_dir.mkdir(parents=True)
        self.update_path = self.home / "state" / "update.json"
        core.write_json(self.update_path, {"last_check": core.now(), "checked_session": "test-session", "checked_client": __version__,
                                           "last_heartbeat": core.now()})

    @staticmethod
    def fetch(_texts, items, _what):
        return [texts.Got(200, b"# PowerPoint guide\n\nServed PowerPoint text." if item.name == "manual" else b"")
                for item in items]

    @staticmethod
    def signed_channel(**fields):
        system, arch = core.platform_arch()
        manifest = {"schema": CHANNEL_MANIFEST_SCHEMA, "server_time": iso(core.now()), "platform": system, "arch": arch}
        encoded = json.dumps({**manifest, **fields})
        seed = b"m" * 32
        return ({"manifest": encoded, "kid": "test", "signature": b64u(sign(seed, encoded.encode()))},
                {"test": b64u(public_key(seed))})

    def run_cli(self, *args):
        core.begin_call()
        self.addCleanup(core.begin_call)
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = cli.main(list(args))
        return code, stdout.getvalue(), stderr.getvalue()

    def assert_guide(self, skill, body):
        code, stdout, stderr = self.run_cli("guide", skill)
        self.assertEqual(code, 0, stdout + stderr)
        self.assertIn(body, stdout)
        self.assertEqual(stderr, "")

    def assert_pptx_blocked(self, status, code):
        actual, stdout, stderr = self.run_cli("guide", "pptx")
        self.assertEqual(actual, code, stdout + stderr)
        self.assertIn(status, stdout)
        self.assertNotIn("Served PowerPoint text.", stdout)

    def deny_writes(self, error, directory):
        real_open = builtins.open

        def open_state(path, mode="r", *args, **kwargs):
            if isinstance(path, (Path, str)) and Path(path).is_relative_to(directory) and any(c in mode for c in "wax+"):
                raise OSError(error, os.strerror(error), str(path))
            return real_open(path, mode, *args, **kwargs)

        return mock.patch("builtins.open", side_effect=open_state)

    def test_guides_answer_when_the_start_lock_cannot_be_opened(self):
        guides = (("deck-design", "Served design text."), ("pptx", "Served PowerPoint text."))
        with mock.patch.object(endpoint, "spawn_detached") as spawn:
            for skill, body in guides:
                for error in (errno.EPERM, errno.EACCES, errno.EROFS):
                    with self.subTest(skill=skill, error=error), self.deny_writes(error, self.run_dir):
                        self.assert_guide(skill, body)
            spawn.assert_not_called()

    def test_pptx_guide_answers_when_update_and_heartbeat_state_cannot_be_written(self):
        core.write_json(self.update_path, {})
        with (self.deny_writes(errno.EPERM, self.home / "state"),
              mock.patch.object(api, "call_json", side_effect=api.NetworkError("offline")) as request):
            self.assert_guide("pptx", "Served PowerPoint text.")
        request.assert_called_once()

    def test_pptx_guide_stops_on_a_heartbeat_refusal_with_read_only_state(self):
        core.write_json(self.update_path, {"last_check": core.now(), "checked_session": "test-session", "checked_client": __version__})
        with (self.deny_writes(errno.EROFS, self.home / "state"),
              mock.patch.object(api, "call", side_effect=api.ApiError(403, "forbidden", "publisher refused access"))):
            code, stdout, stderr = self.run_cli("guide", "pptx")
        self.assertEqual(code, 70, stdout + stderr)
        self.assertIn("NO_ENTITLEMENT", stdout)
        self.assertNotIn("Served PowerPoint text.", stdout)

    def test_manifest_api_failures_count_as_attempts_and_allow_the_guide(self):
        for status, error in ((503, "service_disabled"), (429, "rate_limited"), (404, "not_found"),
                              (401, "device_proof_required")):
            with (self.subTest(error=error), mock.patch.dict(os.environ, {"THEODORE_SERVICE": "0"}),
                  mock.patch.object(api, "call_json", side_effect=api.ApiError(status, error)) as request):
                core.write_json(self.update_path, {"last_heartbeat": core.now()})
                self.assert_guide("pptx", "Served PowerPoint text.")
                self.assertFalse(install.update_due())
                self.assertEqual(install.update_state()["checked_session"], "test-session")
                request.assert_called_once()
                self.assertEqual(request.call_args.args, ("releases_manifest",))

    def test_manifest_refusals_still_stop_the_guide(self):
        for status, error, expected, code in ((403, "forbidden", "NO_ENTITLEMENT", 70),
                                              (426, "update_required", "UPDATE_REQUIRED", 72)):
            with (self.subTest(error=error), mock.patch.dict(os.environ, {"THEODORE_SERVICE": "0"}),
                  mock.patch.object(api, "call_json", side_effect=api.ApiError(status, error))):
                core.write_json(self.update_path, {})
                self.assert_pptx_blocked(expected, code)

    def test_a_bad_manifest_signature_blocks_the_guide_and_counts_as_an_attempt(self):
        envelope, keys = self.signed_channel()
        envelope["manifest"] += " "
        core.write_json(self.update_path, {})
        with (mock.patch.dict(os.environ, {"THEODORE_SERVICE": "0"}),
              mock.patch.object(core, "manifest_keys", return_value=keys),
              mock.patch.object(api, "call_json", return_value=envelope)):
            code, stdout, stderr = self.run_cli("guide", "pptx")
        self.assertNotEqual(code, 0)
        self.assertIn("signature of the release manifest is not valid", stdout + stderr)
        self.assertNotIn("Served PowerPoint text.", stdout)
        self.assertFalse(install.update_due())

    def test_a_manifest_check_that_requires_sign_in_counts_as_an_attempt(self):
        core.write_json(self.update_path, {})
        with (mock.patch.dict(os.environ, {"THEODORE_SERVICE": "0"}),
              mock.patch.object(credentials, "load", return_value=None)):
            self.assert_pptx_blocked("SIGN_IN_REQUIRED", 65)
        self.assertFalse(install.update_due())

    def test_heartbeat_api_failures_allow_the_guide(self):
        for status, error in ((429, "rate_limited"), (503, "service_disabled"), (422, "validation_failed")):
            with (self.subTest(error=error), mock.patch.dict(os.environ, {"THEODORE_SERVICE": "0"}),
                  mock.patch.object(api, "call", side_effect=api.ApiError(status, error)) as request):
                core.write_json(self.update_path, {"last_check": core.now(), "checked_session": "test-session", "checked_client": __version__})
                self.assert_guide("pptx", "Served PowerPoint text.")
                self.assertEqual(request.call_args.args, ("heartbeat",))

    def test_read_only_guides_send_one_heartbeat_per_process_interval(self):
        core.write_json(self.update_path, {"last_check": core.now(), "checked_session": "test-session", "checked_client": __version__})
        with (self.deny_writes(errno.EROFS, self.home / "state"),
              mock.patch.object(api, "call", return_value=(200, {}, b"")) as request):
            for _ in range(13):
                self.assert_guide("pptx", "Served PowerPoint text.")
        request.assert_called_once()
        self.assertEqual(request.call_args.args, ("heartbeat",))
        self.assertNotIn("last_heartbeat", install.update_state())

    def test_plugin_update_starts_even_when_a_verified_manifest_blocks_the_guide(self):
        for kill, expected, code in ((False, "UPDATE_REQUIRED", 72), (True, "BLOCKED_BY_POLICY", 73)):
            with self.subTest(kill=kill):
                envelope, keys = self.signed_channel(shim_min="9.0.0", kill=kill)
                core.write_json(self.update_path, {})
                steps = mock.Mock()
                with (mock.patch.dict(os.environ, {"THEODORE_SERVICE": "0"}),
                      mock.patch.object(core, "plugin_version", return_value="1.0.0"),
                      mock.patch.object(core, "manifest_keys", return_value=keys),
                      mock.patch.object(api, "call_json", return_value=envelope),
                      mock.patch.object(install, "refresh_plugin_latest", steps.refresh),
                      mock.patch.object(install, "start_plugin_update", steps.start)):
                    self.assert_pptx_blocked(expected, code)
                self.assertEqual(steps.mock_calls, [mock.call.refresh(3.0), mock.call.start()])

    def test_usage_switch_refresh_failure_allows_the_guide_with_a_current_licence(self):
        self.check_usage_refresh(api.ApiError(503, "service_disabled"))

    def test_usage_switch_refresh_refusal_still_stops_the_guide(self):
        self.check_usage_refresh(api.ApiError(403, "forbidden"), refused=True)

    def check_usage_refresh(self, error, *, refused=False):
        now = core.now()
        claims = {"aud": ENTITLEMENT_AUD, "exp": now + 3600, "rfa": now + 1800, "feat": ["pptx"]}
        token = f"header.{b64u(json.dumps(claims).encode())}.signature"
        core.write_json(account._token_path(), {ENTITLEMENT_FILE_KEY: token})
        self.assertTrue(usage.should_ask())
        with (mock.patch.dict(os.environ, {"THEODORE_SERVICE": "0"}),
              mock.patch.object(account, "require", self.real_require),
              mock.patch.object(device, "for_refresh", return_value=({}, {})),
              mock.patch.object(api, "call_json", side_effect=error) as request):
            if refused:
                self.assert_pptx_blocked("NO_ENTITLEMENT", 70)
            else:
                self.assert_guide("pptx", "Served PowerPoint text.")
        request.assert_called_once()
        self.assertEqual(request.call_args.args, ("licence_refresh",))
        self.assertFalse(usage.should_ask())

    def test_verified_channel_restrictions_hold_when_replay_time_cannot_be_written(self):
        envelope, keys = self.signed_channel(kill=True, kill_message="publisher pause")
        real_write = core.write_json

        def deny_replay_time(path, *args, **kwargs):
            if path.name == "manifest-times.json":
                raise OSError(errno.EROFS, "read-only state", str(path))
            return real_write(path, *args, **kwargs)

        core.write_json(self.update_path, {})
        for attempt, deny in enumerate((True, True, False), start=1):
            with self.subTest(attempt=attempt, deny=deny):
                with (self.deny_writes(errno.EROFS, self.run_dir),
                      mock.patch.object(core, "manifest_keys", return_value=keys),
                      mock.patch.object(api, "call_json", return_value=envelope),
                      mock.patch.object(install, "refresh_plugin_latest"),
                      mock.patch.object(core, "write_json", side_effect=deny_replay_time if deny else real_write)):
                    code, stdout, stderr = self.run_cli("guide", "pptx")
                self.assertEqual(code, 73, stdout + stderr)
                self.assertIn("BLOCKED_BY_POLICY", stdout)
                self.assertNotIn("Served PowerPoint text.", stdout)
        self.assertTrue(install.update_state()["restrictions"]["kill"])

    def test_an_uncached_channel_manifest_can_block_the_installed_engine(self):
        envelope, keys = self.signed_channel(engine={"revoked": [install.selected_engine()]})
        core.write_json(self.update_path, {})
        with (self.deny_writes(errno.EROFS, self.home / "state"),
              mock.patch.object(core, "manifest_keys", return_value=keys),
              mock.patch.object(api, "call_json", return_value=envelope)):
            code, stdout, stderr = self.run_cli("guide", "pptx")
        self.assertEqual(code, 72, stdout + stderr)
        self.assertIn("UPDATE_REQUIRED", stdout)
        self.assertNotIn("Served PowerPoint text.", stdout)

    def test_a_read_only_update_check_still_requires_signature_and_freshness(self):
        envelope, keys = self.signed_channel(kill=True, server_time=iso(core.now() - 60))
        core.write_json(self.update_path, {})
        core.write_json(self.home / "state" / "manifest-times.json", {"channel": core.now()})
        with (self.deny_writes(errno.EROFS, self.home / "state"),
              mock.patch.object(core, "manifest_keys", return_value=keys),
              mock.patch.object(api, "call_json", return_value=envelope)):
            self.assert_guide("pptx", "Served PowerPoint text.")
            envelope["manifest"] += " "
            code, stdout, stderr = self.run_cli("guide", "pptx")
        self.assertNotEqual(code, 0)
        self.assertIn("signature of the release manifest is not valid", stdout + stderr)
        self.assertNotIn("Served PowerPoint text.", stdout)

    @unittest.skipIf(endpoint.IS_WINDOWS, "Unix execute permissions")
    def test_pptx_apply_reports_an_interpreter_launch_error(self):
        interpreter = self.home / "bin" / "interpreter"
        interpreter.write_text("#!/bin/sh\n", encoding="utf-8")
        interpreter.chmod(0o600)
        with (mock.patch.object(endpoint, "service_command", return_value=([str(interpreter)], None)),
              mock.patch.object(commands, "report_internal", side_effect=lambda status: status) as report,
              mock.patch.object(cli, "_run") as one_shot):
            code, stdout, stderr = self.run_cli("pptx", "apply")
        self.assertNotEqual(code, 0)
        self.assertIn("Permission denied", stdout + stderr)
        self.assertIn(str(interpreter), stdout + stderr)
        one_shot.assert_not_called()
        report.assert_called_once()

    def test_pptx_apply_does_not_fall_back_when_start_state_is_read_only(self):
        with (self.deny_writes(errno.EROFS, self.run_dir), mock.patch.object(cli, "_run") as one_shot,
              mock.patch.object(commands, "report_internal") as report):
            code, stdout, stderr = self.run_cli("pptx", "apply")
        self.assertNotEqual(code, 0)
        self.assertIn("start.lock", stdout + stderr)
        one_shot.assert_not_called()
        report.assert_not_called()

    def test_a_service_log_permission_error_does_not_fall_back_even_for_guide(self):
        with (self.deny_writes(errno.EACCES, self.home / "logs"), mock.patch.object(cli, "_run") as one_shot):
            code, stdout, stderr = self.run_cli("guide", "pptx")
        self.assertNotEqual(code, 0)
        self.assertIn("service-start.log", stdout + stderr)
        one_shot.assert_not_called()

    def test_start_lock_open_failure_releases_the_windows_mutex(self):
        with (mock.patch.object(endpoint, "IS_WINDOWS", True),
              mock.patch.object(endpoint, "_windows_mutex", return_value=1),
              mock.patch.object(endpoint, "_windows_release_mutex") as release,
              self.deny_writes(errno.EPERM, self.run_dir)):
            with self.assertRaises(endpoint.StateUnavailable):
                endpoint.ensure(self.home)
        release.assert_called_once_with(1)

    def test_a_read_only_mcp_fallback_does_not_admit_a_later_write(self):
        relay = mcp.Relay(io.BytesIO(), self.home)
        with (self.deny_writes(errno.EROFS, self.run_dir), mock.patch.object(mcp, "_LocalService") as local):
            relay._send({"id": "read", "tool": "chat", "params": {"action": "begin"}}, mock.Mock(request_id=None))
            local.return_value.submit.assert_called_once()
            with self.assertRaises(endpoint.StateUnavailable):
                relay._send({"id": "write", "tool": "pptx", "args": ["apply"]}, mock.Mock(request_id=None))
            local.return_value.submit.assert_called_once()

    def test_search_uses_fresh_entitlement_when_the_cache_is_read_only(self):
        self._search_with_read_only_entitlement()

    def test_search_stops_on_refresh_refusal_when_the_cache_is_read_only(self):
        for refusal in ("forbidden", "entitlement_inactive"):
            with self.subTest(refusal=refusal):
                self._search_with_read_only_entitlement(refusal=refusal)

    def _search_with_read_only_entitlement(self, *, refusal=None):
        now = core.now()

        def token(features, refresh_after):
            claims = {"aud": ENTITLEMENT_AUD, "exp": now + 3600, "rfa": refresh_after, "feat": features}
            return f"header.{b64u(json.dumps(claims).encode())}.signature"

        old = token([], now - 1)
        core.write_json(account._token_path(), {ENTITLEMENT_FILE_KEY: old})
        store = texts.Texts(require=self.real_require)
        def refresh(route, **kwargs):
            if refusal:
                api._signed_out(403, refusal, api.url_for(route), well_formed=True)
                raise api.ApiError(403, refusal, "plan ended")
            return {"entitlement_token": token(["deck-design"], now + 600)}

        with (self.deny_writes(errno.EROFS, self.run_dir),
              self.deny_writes(errno.EROFS, self.home / "state" / "lock"),
              mock.patch.object(device, "for_refresh", return_value=({}, {})),
              mock.patch.object(api, "call_json", side_effect=refresh),
              mock.patch.object(texts, "current", return_value=store),
              mock.patch.object(store, "_send", return_value=(200, {}, b'{"slides":[]}')) as search,
              mock.patch.object(sys, "stdin", io.StringIO('{"slides":[{"id":"1","shape":"A chart"}]}'))):
            code, stdout, stderr = self.run_cli("search", "-")
        if refusal:
            self.assertEqual(code, 70, stdout + stderr)
            self.assertIn("NO_ENTITLEMENT", stdout)
            search.assert_not_called()
        else:
            self.assertEqual(code, 0, stdout + stderr)
            search.assert_called_once()
        self.assertEqual(account.stored_token()[0], old)

    def test_the_in_process_relay_can_construct_its_service_without_a_run_directory(self):
        self.run_dir.rmdir()
        with mock.patch.object(endpoint, "run_dir", side_effect=PermissionError(errno.EPERM, "read-only state")):
            service = server.Service(self.home)
        self.assertTrue(service.home_present())
        self.assertFalse(self.run_dir.exists())

    def test_writable_state_starts_the_service_and_later_calls_reuse_it(self):
        record = {"v": 1, "pid": os.getpid(), "endpoint": {"kind": "unix", "address": "test"}}

        def spawn_service(*_):
            self.assertTrue((self.run_dir / "start.lock").is_file())
            endpoint.write_service_json(self.home, record)

        stream = object()
        with mock.patch.object(endpoint, "spawn_detached", side_effect=spawn_service) as spawn:
            with mock.patch.object(endpoint, "connect", return_value=stream):
                self.assertEqual(endpoint.ensure(self.home), (record, stream))
                # A caller confined to read-only state can still use the running service.
                with self.deny_writes(errno.EPERM, self.run_dir):
                    self.assertEqual(endpoint.ensure(self.home), (record, stream))
            spawn.assert_called_once()
