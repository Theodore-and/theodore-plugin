"""0.4.24: two things found on 2026-11-22 while a first-user journey was replayed on a wiped Windows computer.

A computer that leaves the account says so. `theodore logout` and `theodore uninstall` deleted the sign-in on the
computer and told the service nothing, so the account kept listing the computer as logged in; the test account met
its limit of ten computers after ten installs, each of them uninstalled.

The Claude app for Windows moved its data. Since its update of November 2026 it keeps its configuration file in
%LOCALAPPDATA%\\Claude-Data\\<its package family> and leaves a file `.user-data-left.<family>` where the data was. A
set-up wrote Theodore's entry into the folder the app had left, where nothing reads it, and told the user the Claude
app was registered; an uninstall left the entry in the file the app had carried to its new folder.
"""

from __future__ import annotations

import base64
import contextlib
import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError, URLError

import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # also when run as tests.<module> (Windows' groups)
from support import ClientCase, IS_WINDOWS, status_lines  # noqa: F401  (support puts the client on sys.path)

from theodore_client import account, api, cli, core, credentials, desktop, uninstall  # noqa: E402

RELEASE = "/v1/installation/release"
REFRESH = "/v1/licence/refresh"


class AComputerThatLeavesSaysSo(ClientCase):
    def releases(self) -> list[dict]:
        return [request for request in self.api.requests if request["path"] == RELEASE]

    def test_logout_tells_the_service_before_the_sign_in_goes(self):
        self.sign_in()
        installation = next(iter(self.api.installations))
        self.assertStatus(self.client("logout"), "OK", 0)
        self.assertEqual(self.api.released, [installation], "the computer released itself")
        self.assertEqual([(r["method"], r["auth"]) for r in self.releases()], [("POST", True)], "once, with its own sign-in")
        self.assertStatus(self.client("whoami"), "SIGN_IN_REQUIRED", 65)

    def test_uninstall_tells_the_service(self):
        self.sign_in()
        installation = next(iter(self.api.installations))
        self.assertStatus(self.client("uninstall"), "OK", 0)
        self.assertEqual(self.api.released, [installation])
        self.assertFalse(self.box.home.exists(), "and Theodore is gone from the computer as before")

    def test_a_service_without_the_route_or_no_connection_stops_neither(self):
        self.sign_in()
        self.api.release_route = False                       # a service from before 0.4.24's route
        self.assertStatus(self.client("logout"), "OK", 0)
        self.assertEqual(self.api.released, [])
        self.assertEqual(len(self.releases()), 1, "it was asked, and its 'no such route' changed nothing")
        self.api.issue_activation_code("WXYZ-5678")
        self.assertStatus(self.client("login", "--code", "WXYZ-5678"), "OK", 0)
        self.api.down = True                                 # no connection at all
        started = time.monotonic()
        self.assertStatus(self.client("uninstall"), "OK", 0)
        self.assertLess(time.monotonic() - started, 40, "a few seconds for the call, never a wait for the network")
        self.assertFalse(self.box.home.exists())

    def test_a_computer_that_was_never_signed_in_sends_nothing(self):
        self.assertStatus(self.client("logout"), "OK", 0)
        self.assertEqual(self.releases(), [])


class UninstallRelease(unittest.TestCase):
    """Exercise real credential and HTTP handling without a server socket."""

    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.log = tmp / "uninstall.log"
        self.home = tmp / "theodore"
        self.enterContext(mock.patch.dict(os.environ, {
            "HOME": str(tmp), "USERPROFILE": str(tmp), "TMPDIR": str(tmp),
            "THEODORE_HOME": str(self.home), "THEODORE_CREDENTIAL_STORE": "file",
            "CLAUDE_CONFIG_DIR": str(tmp / "claude"), "CODEX_HOME": str(tmp / "codex"),
            "XDG_CACHE_HOME": str(tmp / "cache"), "PATH": os.defpath,
        }, clear=True))
        config = {"api_base": "https://api.example.test", "site_base": "https://site.example.test"}
        self.enterContext(mock.patch.multiple(core, _HOME=None, _CONFIG=config, _LOG_FILE=None, _REFUSAL=None))
        self.enterContext(mock.patch.object(core, "uninstall_log", return_value=self.log))
        self.enterContext(mock.patch.object(api, "DEFAULT_POOL", None))
        core.home().ensure()
        credentials.store("installation", "installation-secret")
        self.write_entitlement(expired=False)
        self.calls = []
        self.errors = {}
        self.tokens_at_release = []
        self.opener = self.enterContext(mock.patch.object(api, "_opener"))
        self.opener.return_value.open.side_effect = self.open_request

    def token(self, *, expired=False):
        payload = json.dumps({"exp": int(time.time()) + (-60 if expired else 3600)}).encode()
        return f"header.{base64.urlsafe_b64encode(payload).decode().rstrip('=')}.signature"

    def write_entitlement(self, *, expired):
        core.write_json(account._token_path(), {"entitlement_token": self.token(expired=expired)}, 0o600)

    def open_request(self, request, *, timeout):
        path = request.selector
        self.calls.append(path)
        self.assertEqual(request.get_header("Authorization"), "Bearer installation-secret")
        if path == RELEASE:
            self.tokens_at_release.append(account.stored_token()[1].get("exp"))
        if path in self.errors:
            status, code = self.errors[path]
            payload = io.BytesIO(json.dumps({"error": {"code": code}}).encode())
            raise HTTPError(request.full_url, status, code, {}, payload)
        payload = {REFRESH: {"entitlement_token": self.token()},
                   RELEASE: {"released": True, "installation_id": "installation"}}[path]
        response = io.BytesIO(json.dumps(payload).encode())
        response.status, response.headers = 200, {}
        return response

    def uninstall(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = cli.main(["uninstall", "--keep-hosts"])
        self.assertEqual(code, 0, out.getvalue())
        self.assertFalse(self.home.exists())
        return status_lines(out.getvalue())

    def test_uninstall_refreshes_an_expired_entitlement_before_release(self):
        self.write_entitlement(expired=True)

        first, _, tell = self.uninstall()

        self.assertEqual(self.calls, [REFRESH, RELEASE])
        self.assertGreater(self.tokens_at_release[0], core.now())
        self.assertIn("sign-in was released", first)
        self.assertIn("sign-in was released", tell)

    def test_windows_uninstall_removes_an_empty_home_without_scheduling_cleanup(self):
        with (mock.patch.object(uninstall, "core", mock.Mock(wraps=core, IS_WINDOWS=True, OWNED=core.OWNED)),
              mock.patch.object(uninstall, "_processes_in_folder", return_value=[]),
              mock.patch.object(uninstall, "_windows_cleanup") as cleanup):
            self.uninstall()
        cleanup.assert_not_called()

    def test_windows_uninstall_defers_removal_when_the_empty_home_is_held_open(self):
        real_rmdir = Path.rmdir

        def rmdir(path):
            if path == self.home:
                raise PermissionError("the directory is held open")
            return real_rmdir(path)

        with (mock.patch.object(uninstall, "core", mock.Mock(wraps=core, IS_WINDOWS=True, OWNED=core.OWNED)),
              mock.patch.object(uninstall, "_processes_in_folder", return_value=[]),
              mock.patch.object(Path, "rmdir", rmdir),
              mock.patch.object(uninstall, "_windows_cleanup", return_value=self.home.parent / "result.txt") as cleanup,
              contextlib.redirect_stdout(io.StringIO()) as out):
            code = cli.main(["uninstall", "--keep-hosts"])
        self.assertEqual(code, 0, out.getvalue())
        cleanup.assert_called_once_with(self.home, list(core.OWNED), False, shims=[])
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertEqual(self.calls, [RELEASE])

    def test_uninstall_reports_a_503_and_removes_local_files(self):
        self.errors[RELEASE] = (503, "service_unavailable")

        first, nxt, tell = self.uninstall()

        self.assertEqual(self.calls, [RELEASE])
        self.assertFalse(self.log.exists())
        for line in (first, tell):
            self.assertIn("sign-in could not be released", line)
            self.assertNotIn("sign-in removed", line)
        self.assertIn("/app/settings#connected", nxt)
        self.assertIn("/app/settings#connected", tell)

    def test_uninstall_reports_an_unreachable_release(self):
        self.opener.return_value.open.side_effect = URLError("connection refused")

        first, _, tell = self.uninstall()

        self.opener.return_value.open.assert_called_once()
        self.assertIn("sign-in could not be released", first)
        self.assertIn("/app/settings#connected", tell)

    def test_uninstall_uses_the_normal_proxy_timeout_for_release(self):
        self.enterContext(mock.patch.object(api, "_proxied", return_value=True))

        def slow_proxy(request, *, timeout):
            if timeout < 8:
                raise TimeoutError("proxy TLS setup took eight seconds")
            return self.open_request(request, timeout=timeout)

        self.opener.return_value.open.side_effect = slow_proxy

        first, _, _ = self.uninstall()

        self.assertEqual(self.calls, [RELEASE])
        self.assertIn("sign-in was released", first)

    def test_uninstall_reports_an_unreadable_keychain_credential(self):
        credentials._file().unlink()
        self.enterContext(mock.patch.dict(os.environ, {"THEODORE_CREDENTIAL_STORE": "keychain"}))
        self.enterContext(mock.patch.object(credentials, "_keychain_load", return_value=None))
        self.enterContext(mock.patch.object(credentials, "_keychain_delete", return_value=True))

        first, _, tell = self.uninstall()

        self.assertEqual(self.calls, [])
        self.assertIn("sign-in could not be released", first)
        self.assertIn("/app/settings#connected", tell)

    def test_uninstall_releases_before_deleting_keychain_and_token_even_if_refresh_is_refused(self):
        self.write_entitlement(expired=True)
        self.errors[REFRESH] = (401, "unauthenticated")
        keychain = credentials._file().read_text()
        credentials._file().unlink()
        token_path = account._token_path()
        self.enterContext(mock.patch.dict(os.environ, {"THEODORE_CREDENTIAL_STORE": "keychain"}))
        self.enterContext(mock.patch.object(credentials, "_keychain_load", return_value=keychain))
        at_release = []

        def open_request(request, *, timeout):
            if request.selector == RELEASE:
                at_release.append(token_path.is_file())
            return self.open_request(request, timeout=timeout)

        def delete_keychain():
            self.calls.append("delete-keychain")
            return True

        self.opener.return_value.open.side_effect = open_request
        self.enterContext(mock.patch.object(credentials, "_keychain_delete", side_effect=delete_keychain))

        self.uninstall()

        self.assertEqual(self.calls, [REFRESH, RELEASE, "delete-keychain"])
        self.assertEqual(at_release, [True])
        self.assertFalse(token_path.exists())

    def test_uninstall_counts_an_already_revoked_installation_as_released(self):
        self.errors[RELEASE] = (401, "installation_revoked")

        first, _, tell = self.uninstall()

        self.assertEqual(self.calls, [RELEASE])
        self.assertIn("sign-in was released", first)
        self.assertIn("sign-in was released", tell)

    def test_logout_releases_the_installation_and_deletes_the_local_sign_in(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = cli.main(["logout"])

        self.assertEqual(code, 0, out.getvalue())
        self.assertEqual(self.calls, [RELEASE])
        self.assertIsNotNone(self.tokens_at_release[0])
        self.assertFalse(credentials._file().exists())
        self.assertFalse(account._token_path().exists())


class TheClaudeAppMovedItsData(unittest.TestCase):
    """The Windows rules, with this computer's folders stood in by a temporary one (the client suite itself does not
    run on Windows; these are the module's own functions under core.IS_WINDOWS)."""

    FAMILY = "Claude_pzs8sxrjxfjjc"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="theodore-moved-"))
        self.addCleanup(lambda: core.remove_tree(self.tmp))
        self.local = self.tmp / "AppData" / "Local"
        self.roaming = self.tmp / "AppData" / "Roaming"
        self.old = self.local / "Packages" / self.FAMILY / "LocalCache" / "Roaming" / "Claude"      # where the app kept its data
        self.new = self.local / "Claude-Data" / self.FAMILY.lower()                                  # where it keeps it now
        self.launcher = str(self.tmp / "home" / "bin" / "theodore.cmd")
        patches = [mock.patch.object(core, "IS_WINDOWS", True),
                   mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.local), "APPDATA": str(self.roaming), "COMSPEC": "cmd.exe"}),
                   mock.patch.object(core, "home", lambda: mock.Mock(launcher=lambda: self.launcher)),
                   mock.patch.object(core, "write_atomic", lambda path, text, mode=None: Path(path).write_text(text, encoding="utf-8"))]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def config(self, folder: Path, value: dict | None = None) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "claude_desktop_config.json"
        if value is not None:
            path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def leave(self, folder: Path) -> None:
        """What the app does to the folder it moves out of: nothing stays but its marker."""
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f".user-data-left.{self.FAMILY.lower()}").write_text('{"v":1}', encoding="utf-8")

    def servers(self, path: Path) -> dict:
        return json.loads(path.read_text(encoding="utf-8")).get("mcpServers") or {}

    def test_before_the_move_the_package_folder_is_the_apps_folder(self):
        self.config(self.old, {"preferences": {}})
        self.assertEqual(desktop.config_dirs(), [self.old])
        record: dict = {}
        self.assertEqual(desktop.register(record), ["claude-desktop: registered for the Claude app's chats"])
        self.assertIn("theodore", self.servers(self.old / "claude_desktop_config.json"))

    def test_after_the_move_the_entry_goes_where_the_app_reads_and_not_where_it_was(self):
        self.leave(self.old)
        new = self.config(self.new, {"preferences": {"sidebarMode": "chat"}, "mcpServers": {"files": {"command": "npx"}}})
        self.assertEqual(desktop.config_dirs(), [self.new], "the folder the app left is not one of its folders")
        record: dict = {}
        lines = desktop.register(record)
        self.assertEqual(lines, ["claude-desktop: registered for the Claude app's chats"])
        self.assertEqual(sorted(self.servers(new)), ["files", "theodore"])
        self.assertEqual(json.loads(new.read_text(encoding="utf-8"))["preferences"], {"sidebarMode": "chat"}, "nothing else in the file changed")
        self.assertFalse((self.old / "claude_desktop_config.json").exists(), "nothing is written into the folder the app left")
        self.assertEqual(list(record[desktop.RECORD_KEY]), [str(new)])
        self.assertTrue(desktop.entry_present())

    def test_the_apps_own_msix_package_folder_is_found_before_the_move(self):
        """The app's own MSIX names its family AnthropicPBC.Claude_<hash> (a Windows desktop app's Code tab, 28 Nov):
        its package folder holds the app's data before the move, as the Store build's Claude_<hash> did."""
        own = self.local / "Packages" / "AnthropicPBC.Claude_0abc1def2ghj3" / "LocalCache" / "Roaming" / "Claude"
        self.config(own, {"preferences": {}})
        self.assertEqual(desktop.config_dirs(), [own])
        self.assertEqual(desktop.register({}), ["claude-desktop: registered for the Claude app's chats"])
        self.assertIn("theodore", self.servers(own / "claude_desktop_config.json"))

    def test_the_roaming_folder_the_app_left_is_skipped_too(self):
        self.leave(self.roaming / "Claude")
        self.config(self.new, {})
        self.assertEqual(desktop.config_dirs(), [self.new])

    def test_the_app_never_installed_is_still_said(self):
        self.assertEqual(desktop.register({}), ["claude-desktop: not found on this computer"])

    def test_uninstall_takes_the_entry_back_from_the_file_the_app_carried_along(self):
        old = self.config(self.old, {"preferences": {}})
        record: dict = {}
        desktop.register(record)                                     # installed before the app moved
        carried = json.loads(old.read_text(encoding="utf-8"))
        old.unlink()
        self.leave(self.old)
        new = self.config(self.new, carried)                         # the app moved its file, Theodore's entry in it
        left, notes = [], []
        changed = desktop.unregister(record, left, notes)
        self.assertEqual(changed, [str(new)])
        self.assertEqual(json.loads(new.read_text(encoding="utf-8")), {"preferences": {}}, "the entry and the object Theodore made for it are gone")
        self.assertEqual((left, notes, record), ([], [], {}))

    def test_uninstall_leaves_an_entry_in_the_new_file_that_theodore_did_not_write(self):
        old = self.config(self.old, {})
        record: dict = {}
        desktop.register(record)
        old.unlink()
        self.leave(self.old)
        theirs = {"command": "C:\\\\tools\\\\other.exe", "args": ["serve"]}
        new = self.config(self.new, {"mcpServers": {"theodore": theirs}})
        self.assertEqual(desktop.unregister(record, [], []), [])
        self.assertEqual(self.servers(new), {"theodore": theirs})

    def test_an_install_made_after_the_move_is_put_right_at_the_next_command(self):
        # 0.4.23 and before: the package folder still exists (it holds the app's marker), so the entry was written there
        self.leave(self.old)
        new = self.config(self.new, {"preferences": {}})
        stale = self.config(self.old, {"mcpServers": {"theodore": desktop.entry()}})
        record = {desktop.RECORD_KEY: {str(stale): {"ours": True, "created_servers": True, "entry": desktop.entry(), "written_at": 1.0}}}
        self.assertTrue(desktop.left_behind(record))
        lines = desktop.follow(record)
        self.assertEqual(lines, ["claude-desktop: registered for the Claude app's chats"])
        self.assertEqual(self.servers(new), {"theodore": desktop.entry()})
        self.assertFalse(stale.exists(), "the file Theodore alone had made in the folder nothing reads is gone")
        self.assertEqual(list(record[desktop.RECORD_KEY]), [str(new)])
        self.assertFalse(desktop.left_behind(record), "done once: the next command has nothing to follow")

    def test_following_keeps_what_else_is_in_the_old_file_and_an_entry_the_app_already_carried(self):
        self.leave(self.old)
        carried = {"mcpServers": {"theodore": desktop.entry(), "files": {"command": "npx"}}}
        new = self.config(self.new, carried)
        stale = self.config(self.old, {"mcpServers": {"theodore": desktop.entry(), "notes": {"command": "notes.exe"}}})
        record = {desktop.RECORD_KEY: {str(stale): {"ours": True, "entry": desktop.entry()}}}
        self.assertEqual(desktop.follow(record), ["claude-desktop: already registered"])
        self.assertEqual(json.loads(new.read_text(encoding="utf-8")), carried)
        self.assertEqual(self.servers(stale), {"notes": {"command": "notes.exe"}}, "only Theodore's entry left the old file")
        self.assertEqual(list(record[desktop.RECORD_KEY]), [str(new)])

    def test_a_file_theodore_alone_made_in_the_old_folder_goes_whichever_record_names_it(self):
        # The same file was recorded twice by a set-up run inside the app's package (%APPDATA%\\Claude is that folder
        # there): the second record does not say Theodore made the object, and the emptied file must not stay.
        self.leave(self.old)
        new = self.config(self.new, {"preferences": {}})
        stale = self.config(self.old, {"mcpServers": {"theodore": desktop.entry()}})
        record = {desktop.RECORD_KEY: {str(stale): {"ours": True, "entry": desktop.entry()}}}
        desktop.follow(record)
        self.assertFalse(stale.exists())
        self.assertEqual(self.servers(new), {"theodore": desktop.entry()})

    def test_a_settings_file_that_starts_with_a_byte_order_mark_is_read_and_written_plain(self):
        self.leave(self.old)
        new = self.config(self.new)
        new.write_bytes(b"\xef\xbb\xbf" + json.dumps({"preferences": {"sidebarMode": "chat"}}).encode("utf-8"))
        record: dict = {}
        self.assertEqual(desktop.register(record), ["claude-desktop: registered for the Claude app's chats"])
        raw = new.read_bytes()
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), "written back as plain JSON")
        written = json.loads(raw.decode("utf-8"))
        self.assertEqual(written["preferences"], {"sidebarMode": "chat"})
        self.assertIn("theodore", written["mcpServers"])

    def test_nothing_is_followed_while_the_app_has_not_moved(self):
        old = self.config(self.old, {})
        record: dict = {}
        desktop.register(record)
        self.assertFalse(desktop.left_behind(record))
        self.assertFalse(desktop.left_behind({}))
        self.assertIn("theodore", self.servers(old))


if __name__ == "__main__":
    unittest.main()
