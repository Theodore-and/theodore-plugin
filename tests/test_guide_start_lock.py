"""The shell can read guidance when the resident service cannot write its startup files."""

import builtins
import contextlib
import errno
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from service_support import install_engine, make_runtime
from theodore_client import account, api, cli, core, credentials
from theodore_client.service import endpoint, server, texts


class GuideStartLock(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / ".theodore"
        self.enterContext(mock.patch.dict(os.environ, {"HOME": str(self.home.parent), "THEODORE_HOME": str(self.home),
                                                       "CODEX_THREAD_ID": "test-session"}, clear=True))
        self.enterContext(mock.patch.object(core, "_HOME", core.Home(self.home)))
        self.enterContext(mock.patch.object(core, "_CONFIG", None))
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
        core.write_json(self.update_path, {"last_check": core.now(), "checked_session": "test-session",
                                           "last_heartbeat": core.now()})

    @staticmethod
    def fetch(_texts, items, _what):
        return [texts.Got(200, b"# PowerPoint guide\n\nServed PowerPoint text." if item.name == "manual" else b"")
                for item in items]

    def assert_guide(self, skill, body):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = cli.main(["guide", skill])
        self.assertEqual(code, 0, stdout.getvalue() + stderr.getvalue())
        self.assertIn(body, stdout.getvalue())
        self.assertEqual(stderr.getvalue(), "")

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
        with self.deny_writes(errno.EPERM, self.home / "state"):
            self.assert_guide("pptx", "Served PowerPoint text.")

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
