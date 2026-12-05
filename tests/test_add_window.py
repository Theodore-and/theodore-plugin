"""The set-up offers the Claude account's plugin once, in the app's own window, with the presses in its last words.

The browser seam records what the client asked the system to open. A directory listing, once published, takes fewer
presses and the Code tab can offer Claude's own card without opening a window at all.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # also when run as tests.<module>
from test_chat_reach import AppCase, LINK, CODE_TAB, ASSISTANT, APP_ONLY

from theodore_client import account, core, desktop


APP_LINK = "claude://claude.ai/customize/plugins/new?marketplace=Theodore-and%2Ftheodore-plugin&plugin=theodore"
LISTING = "https://claude.ai/directory/plugins/theodore"
STEPS = "in the Claude window that just opened, wait a few seconds, then press Sync, Add Theodore and Continue"
CHAT_MODE = "claude://claude.ai/new"
FALLBACK = "once you add it to your Claude account: " + LINK


class TheSetUpsAddWindow(AppCase):
    def setUp(self):
        super().setUp()
        self.ready()
        state = self.box.home / "state"
        state.mkdir(parents=True, exist_ok=True)
        (state / "sessions.json").write_text(json.dumps(
            {"sessions": {"s-loaded": {"at": 4102444800, "loaded": {"pptx": {"version": "1.0.0", "at": 4102444800}}}}}))
        self.marker = state / "claude-add-window.json"
        self.log = self.box.tmp / "opened.log"
        script = self.box.tmp / "fake-browser"
        script.write_text(f'#!/bin/sh\necho "$1" >> "{self.log}"\n')
        script.chmod(0o755)
        self.opener = {"THEODORE_NO_BROWSER": "", "THEODORE_TEST_BROWSER": str(script)}

    def welcome(self, env):
        return self.assertStatus(self.client("welcome", env=env), "OK", 0)

    def urls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def assertOpenedOnce(self):
        """Chat mode first, then the add link: from Code mode the add link alone opens the window for this computer,
        not the account's (app-rig, Windows app, 4 Dec 2026). The opener is detached, so its lines may come after the
        welcome returns."""
        deadline = time.monotonic() + 10
        while len(self.urls()) < 2 and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual(self.urls(), [CHAT_MODE, APP_LINK])
        self.assertEqual(desktop.CHAT_MODE_LINK, CHAT_MODE)
        self.assertEqual(desktop.PLUGIN_APP_LINK, APP_LINK)
        self.assertEqual(core.read_json(self.marker).get("url"), APP_LINK)
        self.assertIs(core.read_json(self.marker).get("opened"), True)

    @APP_ONLY
    def test_the_code_tab_opens_the_window_once_and_says_the_presses(self):
        self.app()
        _first, nxt, tell = self.welcome({**CODE_TAB, **self.opener})
        self.assertIn(f"{STEPS} ({LINK} if it did not open)", tell)
        self.assertIn("give the link in it exactly as written", nxt)
        self.assertOpenedOnce()

        _first, _nxt, tell = self.welcome({**CODE_TAB, **self.opener})
        self.assertIn(FALLBACK, tell)
        self.assertNotIn("just opened", tell)
        _first, nxt, _tell = self.assertStatus(self.client("doctor", env=self.opener), "OK", 0)
        self.assertIn(FALLBACK, nxt)
        self.assertNotIn("just opened", nxt)
        self.assertEqual(self.urls(), [CHAT_MODE, APP_LINK])

    @APP_ONLY
    def test_a_person_in_a_terminal_gets_the_window_and_the_presses_too(self):
        self.app()
        # Make the chat-mode handoff take longer than the app's four-second settling time.
        Path(self.opener["THEODORE_TEST_BROWSER"]).write_text(
            f'#!/bin/sh\nif [ "$1" = "{CHAT_MODE}" ]; then /bin/sleep 6; fi\necho "$1" >> "{self.log}"\n'
        )
        result = self.client("welcome", env=self.opener)
        self.assertEqual(result.returncode, 0)
        self.assertIn(f"{STEPS} ({LINK} if it did not open)", result.stdout.splitlines()[-1])
        self.assertOpenedOnce()

    @APP_ONLY
    def test_an_account_with_the_plugin_needs_no_window(self):
        version = "0.5.13"
        self.app(plugin=True, copy_version=version)
        (self.marker.parent / "public-plugin.json").write_text(json.dumps({"version": version, "at": int(time.time())}))
        self.welcome({**CODE_TAB, **self.opener})
        self.assertEqual(self.urls(), [])
        self.assertFalse(self.marker.exists())

    def test_no_app_no_window(self):
        self.welcome({**ASSISTANT, **self.opener})
        self.assertEqual(self.urls(), [])
        self.assertFalse(self.marker.exists())

    @APP_ONLY
    def test_codex_leaves_the_link(self):
        self.app()
        _first, _nxt, tell = self.welcome({**self.opener, "CODEX_THREAD_ID": "codex-session"})
        self.assertIn(FALLBACK, tell)
        self.assertEqual(self.urls(), [])
        self.assertFalse(self.marker.exists())

    @APP_ONLY
    def test_no_browser_leaves_the_link_and_records_that_nothing_opened(self):
        self.app()
        _first, _nxt, tell = self.welcome({**CODE_TAB, "THEODORE_NO_BROWSER": "1"})
        self.assertIn(FALLBACK, tell)
        self.assertNotIn("just opened", tell)
        self.assertEqual(self.urls(), [])
        self.assertIs(core.read_json(self.marker).get("opened"), False)


class TheDirectoryListing(unittest.TestCase):
    def setUp(self):
        with_home = tempfile.TemporaryDirectory(prefix="theodore-add-window-")
        self.addCleanup(with_home.cleanup)
        patches = (mock.patch.dict(os.environ, {"THEODORE_HOME": with_home.name}),
                   mock.patch.object(core, "_HOME", None),
                   mock.patch.object(core, "cloud_sandbox", return_value=False),
                   mock.patch.object(desktop, "LISTING_LINK", LISTING),
                   mock.patch.object(desktop, "config_dirs", return_value=[Path(with_home.name)]),
                   mock.patch.object(desktop, "account_plugin_present", return_value=False))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.opener = self.enterContext(mock.patch.object(account, "_open_browser", return_value=True))
        self.slept = self.enterContext(mock.patch.object(desktop.time, "sleep"))
        self.marker = core.home().state / "claude-add-window.json"

    def test_when_chat_mode_cannot_be_opened_nothing_else_is(self):
        self.opener.return_value = False
        self.assertFalse(desktop.open_add_window(None, False))
        self.opener.assert_called_once_with(CHAT_MODE, wait_s=10.0)
        self.slept.assert_not_called()
        self.assertIs(core.read_json(self.marker).get("opened"), False)

    def test_the_code_tab_offers_the_card_without_opening_the_window(self):
        self.assertFalse(desktop.open_add_window("claude-code", True))
        self.opener.assert_not_called()
        self.assertFalse(self.marker.exists())
        self.assertIn(f"press Add on Theodore's card, then Continue if Claude asks ({LISTING} if no card is shown)",
                      desktop.chats_sentence(card=True))

    def test_elsewhere_the_window_opens_the_listing(self):
        self.assertTrue(desktop.open_add_window(None, False))
        self.assertEqual(self.opener.call_args_list, [mock.call(CHAT_MODE, wait_s=10.0),
                                                     mock.call("claude://claude.ai/directory/plugins/theodore")])
        self.slept.assert_called_once_with(desktop.CHAT_MODE_WAIT_S)
        chats = desktop.chats_sentence(opened=True)
        self.assertIn(f"in the Claude window that just opened, press Add, then Continue if Claude asks "
                      f"({LISTING} if it did not open)", chats)
        self.assertNotIn("Sync", chats)


if __name__ == "__main__":
    unittest.main()
