"""0.5.5: the Claude app that came after Theodore (lane cowork, 28 Nov 2026).

The Claude app's chats, Cowork and chats with a folder on the computer run in a cloud or a virtual machine, never on the
computer itself; they reach Theodore's engine only through the local server entry Theodore writes in the app's
configuration file (desktop.py), which the app starts on the computer and passes to those sessions. The set-up wrote
that entry only when the app's folder was there at that moment. Theodore installed from Claude Code in a terminal or
VS Code, or from Codex, before the Claude app was installed or first opened, said "claude-desktop: not found on this
computer" and never wrote it afterwards: a chat with a folder then answered that Theodore was not reachable from it.
Now the entry is owed, and the first command after the app's folder appears writes it, once, as the set-up would have;
never after the person took Theodore out, and never over an entry they removed or wrote themselves.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # also when run as tests.<module> (Windows' groups)
from support import ClientCase  # noqa: F401  (support puts the client on sys.path)

from theodore_client import core, desktop  # noqa: E402


class TheAppArrivesLater(unittest.TestCase):
    """The module's own rules, with the app's folder stood in by a temporary one (Windows' layout, as in
    test_release_and_moved_app: the rules are the same on macOS, where the folder is ~/Library/Application Support/Claude)."""

    FAMILY = "claude_pzs8sxrjxfjjc"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="theodore-late-app-"))
        self.addCleanup(lambda: core.remove_tree(self.tmp))
        self.local = self.tmp / "AppData" / "Local"
        self.roaming = self.tmp / "AppData" / "Roaming"
        self.app = self.local / "Claude-Data" / self.FAMILY          # where the app keeps its data, once it has run
        self.launcher = str(self.tmp / "home" / "bin" / "theodore.cmd")
        patches = [mock.patch.object(core, "IS_WINDOWS", True),
                   mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.local), "APPDATA": str(self.roaming), "COMSPEC": "cmd.exe"}),
                   mock.patch.object(core, "home", lambda: mock.Mock(launcher=lambda: self.launcher)),
                   mock.patch.object(core, "write_atomic", lambda path, text, mode=None: Path(path).write_text(text, encoding="utf-8"))]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def open_app(self, value: dict | None = None) -> Path:
        """What the app does when it first runs: its folder, often with a configuration file of its own."""
        self.app.mkdir(parents=True, exist_ok=True)
        path = self.app / "claude_desktop_config.json"
        if value is not None:
            path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def servers(self, path: Path) -> dict:
        return json.loads(path.read_text(encoding="utf-8")).get("mcpServers") or {}

    def test_the_set_up_without_the_app_leaves_the_entry_owed_and_the_app_gets_it_when_it_comes(self):
        record: dict = {}
        self.assertEqual(desktop.register(record), ["claude-desktop: not found on this computer"])
        self.assertTrue(desktop.owed(record))
        self.assertEqual(desktop.late(record), [], "still no app: nothing written, nothing said")
        path = self.open_app({"preferences": {"sidebarMode": "chat"}})
        self.assertEqual(desktop.late(record), ["claude-desktop: registered for the Claude app's chats"])
        self.assertEqual(self.servers(path), {"theodore": desktop.entry()})
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["preferences"], {"sidebarMode": "chat"}, "nothing else changed")
        self.assertNotIn(desktop.WANTED_KEY, record)
        self.assertEqual(list(record[desktop.RECORD_KEY]), [str(path)], "recorded as the set-up records it, for the uninstall")
        self.assertFalse(desktop.owed(record))
        self.assertEqual(desktop.late(record), [], "once: the next command has nothing to do")

    def test_an_app_that_has_no_configuration_file_yet_gets_one(self):
        record: dict = {}
        desktop.register(record)
        path = self.open_app()
        self.assertEqual(desktop.late(record), ["claude-desktop: registered for the Claude app's chats"])
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"mcpServers": {"theodore": desktop.entry()}})

    def test_an_installation_from_before_this_release_is_put_right_too(self):
        # 0.5.4 and before kept no "owed": a record of assistants Theodore registered, and none of this app, says the
        # app was not found at the set-up.
        for registered in ({"claude_registered": True}, {"codex_registered": True}, {"agents_skills": ["x"]}):
            with self.subTest(registered=registered):
                core.remove_tree(self.app)
                record = dict(registered)
                path = self.open_app({})
                self.assertEqual(desktop.late(record), ["claude-desktop: registered for the Claude app's chats"])
                self.assertIn("theodore", self.servers(path))

    def test_nothing_is_owed_where_theodore_registered_nothing(self):
        self.open_app({})
        for record in ({}, {"claude_registered": False, "claude_added_marketplace": False}, {"settings": "off"}):
            with self.subTest(record=record):
                self.assertFalse(desktop.owed(record))
                self.assertEqual(desktop.late(dict(record)), [])
        self.assertEqual(self.servers(self.app / "claude_desktop_config.json"), {})

    def test_an_entry_the_person_removed_by_hand_stays_removed(self):
        path = self.open_app({})
        record: dict = {}
        desktop.register(record)
        path.write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")       # Settings > Developer > Edit config
        self.assertFalse(desktop.owed(record))
        self.assertEqual(desktop.late(record), [])
        self.assertEqual(self.servers(path), {})

    def test_after_unregister_it_is_never_written_again_until_the_person_registers(self):
        record: dict = {"claude_registered": True}   # set up from Claude Code; no app then
        desktop.register(record)
        path = self.open_app({})
        desktop.late(record)
        # `hosts unregister` whose Claude Code take-back failed: the record still names Claude Code
        self.assertEqual(desktop.unregister(record, [], []), [str(path)])
        self.assertTrue(record.get(desktop.REMOVED_KEY))
        self.assertFalse(desktop.owed(record))
        self.assertEqual(desktop.late(record), [], "taken out on the person's word")
        self.assertEqual(self.servers(path), {})
        self.assertEqual(desktop.register(record), ["claude-desktop: registered for the Claude app's chats"], "their own register")
        self.assertNotIn(desktop.REMOVED_KEY, record)

    def test_an_entry_of_that_name_that_theodore_did_not_write_is_kept(self):
        theirs = {"command": "C:\\\\tools\\\\other.exe", "args": ["serve"]}
        record: dict = {}
        desktop.register(record)
        path = self.open_app({"mcpServers": {"theodore": theirs}})
        self.assertEqual(desktop.late(record), [f"claude-desktop: an entry named theodore that Theodore did not write is in {path}; it was kept"])
        self.assertEqual(self.servers(path), {"theodore": theirs})
        self.assertFalse(desktop.owed(record), "recorded as theirs: never asked again")

    def test_a_file_that_is_not_json_is_left_and_tried_again_later(self):
        record: dict = {}
        desktop.register(record)
        path = self.open_app()
        path.write_text("{not json", encoding="utf-8")
        self.assertEqual(desktop.late(record), [f"claude-desktop: FAILED ({path} is not a valid JSON object; it was not changed)"])
        self.assertEqual(path.read_text(encoding="utf-8"), "{not json")
        self.assertTrue(desktop.owed(record), "still owed: the app shows its own error, and a fixed file gets the entry")
        path.write_text("{}", encoding="utf-8")
        self.assertEqual(desktop.late(record), ["claude-desktop: registered for the Claude app's chats"])


@unittest.skipUnless(sys.platform == "darwin", "the app's folder is under the sandbox's HOME only on macOS")
class TheNextCommandWritesIt(ClientCase):
    """End to end on macOS: a set-up made before the app (its record), then the app's folder, then any command."""

    def app_config(self) -> Path:
        return self.box.user_home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"

    def record(self, value: dict) -> None:
        path = self.box.home / "state" / "host-settings.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")

    def test_doctor_after_the_app_arrived_writes_the_entry_once(self):
        self.record({"claude_registered": True})                # Theodore set up from Claude Code, no Claude app then
        self.client("doctor")
        self.assertFalse(self.app_config().exists(), "no app, nothing written")
        self.app_config().parent.mkdir(parents=True)
        self.app_config().write_text(json.dumps({"preferences": {"sidebarMode": "chat"}}), encoding="utf-8")
        self.client("doctor")
        written = json.loads(self.app_config().read_text(encoding="utf-8"))
        self.assertEqual(written["preferences"], {"sidebarMode": "chat"})
        self.assertEqual(written["mcpServers"]["theodore"]["args"], ["mcp", "--for", "claude-desktop"])
        record = self.state("state/host-settings.json")
        self.assertIn(desktop.RECORD_KEY, record)
        self.assertTrue(record["claude_registered"])
        written["mcpServers"] = {}                              # the person takes it out by hand
        self.app_config().write_text(json.dumps(written), encoding="utf-8")
        self.client("doctor")
        self.assertEqual(json.loads(self.app_config().read_text(encoding="utf-8"))["mcpServers"], {}, "never put back")


if __name__ == "__main__":
    unittest.main()
