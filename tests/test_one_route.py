"""0.5.5: one Theodore per assistant (lane cowork, the coordinator's rule of 28 Nov).

The Claude app's chats get Theodore by one link that adds Theodore's plugin to the person's Claude account; the app runs
the plugin's server on the computer, and only a plugin's server can hand files into a chat. Theodore never leaves the
person with two copies of itself:

- In the Claude app: when the app's signed-in account has Theodore's plugin (the app's own plugin-list file), the set-up
  and every later command do not write Theodore's claude_desktop_config.json entry and remove the one Theodore wrote
  (never one the person wrote or changed); the entry comes back if the plugin leaves the account. Read from the app's
  folders on macOS and Windows (Claude-Data, the Microsoft Store package's folder, %APPDATA%).
- In Claude Code: the account's plugin also arrives there as `theodore@synced` beside the set-up's `theodore@theodore`.
  The set-up's copy stays (it updates from Theodore's own marketplace); the synced copy is turned off in Claude Code's
  user settings, recorded, and turned back on when the set-up's copy is gone or Theodore is unregistered.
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

ACCOUNT = "4428af27-0000-4000-8000-000000000001"
OTHER_ACCOUNT = "be7e8e23-0000-4000-8000-000000000003"
ORG = "698d7e55-0000-4000-8000-000000000002"
PLUGIN = {"id": "theodore@theodore-plugin", "name": "theodore", "enabled": True, "installPath": "/x/rpm/plugin_1"}


class TheAppsOwnFolders(unittest.TestCase):
    """The rules on Windows' layouts, the app's folders stood in by a temporary one (macOS has the same files in
    ~/Library/Application Support/Claude; TheNextCommand below runs it there)."""

    FAMILY = "claude_pzs8sxrjxfjjc"

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="theodore-one-route-"))
        self.addCleanup(lambda: core.remove_tree(self.tmp))
        self.local = self.tmp / "AppData" / "Local"
        self.roaming = self.tmp / "AppData" / "Roaming"
        self.data = self.local / "Claude-Data" / self.FAMILY                                      # the app's data since Nov
        self.store = self.local / "Packages" / "Claude_pzs8sxrjxfjjc" / "LocalCache" / "Roaming" / "Claude"   # Store build
        self.launcher = str(self.tmp / "home" / "bin" / "theodore.cmd")
        patches = [mock.patch.object(core, "IS_WINDOWS", True),
                   mock.patch.dict(os.environ, {"LOCALAPPDATA": str(self.local), "APPDATA": str(self.roaming), "COMSPEC": "cmd.exe"}),
                   mock.patch.object(core, "home", lambda: mock.Mock(launcher=lambda: self.launcher)),
                   mock.patch.object(core, "write_atomic", lambda path, text, mode=None: Path(path).write_text(text, encoding="utf-8"))]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        os.environ.pop(desktop.PLUGIN_LIST_ENV, None)

    def app(self, folder: Path, account: str | None = ACCOUNT, plugins: dict | None = None, config: dict | None = None) -> Path:
        """The app's folder: its own config.json (the signed-in account), the plugin lists it wrote, its MCP file."""
        folder.mkdir(parents=True, exist_ok=True)
        if account is not None:
            (folder / "config.json").write_text(json.dumps({"lastKnownAccountUuid": account, "locale": "en-US"}), encoding="utf-8")
        for (acct, org), listed in (plugins or {}).items():
            path = folder / "plugin-list" / acct / org / "plugins.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"plugins": listed}), encoding="utf-8")
        path = folder / "claude_desktop_config.json"
        if config is not None:
            path.write_text(json.dumps(config), encoding="utf-8")
        return path

    def servers(self, path: Path) -> dict:
        return json.loads(path.read_text(encoding="utf-8")).get("mcpServers") or {}

    # --- what the app's files say -------------------------------------------------------------------------------------

    def test_the_signed_in_accounts_plugin_list_is_read_in_every_folder_the_app_uses(self):
        for folder in (self.data, self.store, self.roaming / "Claude"):
            with self.subTest(folder=folder.relative_to(self.tmp)):
                core.remove_tree(self.local)
                core.remove_tree(self.roaming)
                self.app(folder, plugins={(ACCOUNT, ORG): [PLUGIN]})
                self.assertTrue(desktop.account_plugin_present())

    def test_only_the_signed_in_account_counts(self):
        self.app(self.data, plugins={(OTHER_ACCOUNT, ORG): [PLUGIN], (ACCOUNT, ORG): []})
        self.assertFalse(desktop.account_plugin_present(), "another account of the app has it, this one not")
        self.app(self.data, account=OTHER_ACCOUNT)
        self.assertTrue(desktop.account_plugin_present())

    def test_shortened_folder_names_and_what_does_not_count(self):
        self.app(self.data, plugins={(ACCOUNT[:8], ORG[:8]): [PLUGIN]})                    # the app's short paths
        self.assertTrue(desktop.account_plugin_present())
        for listed in ([{**PLUGIN, "enabled": False}], [{**PLUGIN, "name": "slides", "id": "slides@x"}],
                       [{**PLUGIN, "id": "other@market"}], []):
            with self.subTest(listed=listed):
                core.remove_tree(self.data)
                self.app(self.data, plugins={(ACCOUNT, ORG): listed})
                self.assertFalse(desktop.account_plugin_present())
        core.remove_tree(self.data)
        self.app(self.data, account=None, plugins={(ACCOUNT, ORG): [PLUGIN]})              # no readable signed-in account
        self.assertFalse(desktop.account_plugin_present(), "unknown: the entry route stays")
        self.assertFalse(TheAppsOwnFolders.present_with_garbage(self))

    def present_with_garbage(self) -> bool:
        core.remove_tree(self.data)
        self.app(self.data, plugins={(ACCOUNT, ORG): [PLUGIN]})
        (self.data / "config.json").write_text("{not json", encoding="utf-8")
        return desktop.account_plugin_present()

    def test_the_apps_pointer_given_to_a_plugin_server_counts(self):
        listed = self.tmp / "plugins.json"
        listed.write_text(json.dumps({"plugins": [PLUGIN]}), encoding="utf-8")
        with mock.patch.dict(os.environ, {desktop.PLUGIN_LIST_ENV: str(listed)}):
            self.assertTrue(desktop.account_plugin_present())

    # --- the set-up and every later command -----------------------------------------------------------------------------

    def test_with_the_plugin_the_set_up_writes_no_entry_and_keeps_it_owed(self):
        path = self.app(self.data, plugins={(ACCOUNT, ORG): [PLUGIN]}, config={"preferences": {"sidebarMode": "chat"}})
        record: dict = {}
        self.assertEqual(desktop.register(record), ["claude-desktop: Theodore's plugin on the Claude account serves the app's chats"])
        self.assertEqual(self.servers(path), {})
        self.assertTrue(desktop.owed(record), "comes back if the plugin leaves the account")
        self.assertEqual(desktop.one_route(record), [], "nothing to do at the next command")

    def test_the_entry_theodore_wrote_goes_when_the_plugin_comes_and_comes_back_when_it_leaves(self):
        path = self.app(self.data, config={"mcpServers": {"files": {"command": "npx"}}})
        record: dict = {}
        self.assertEqual(desktop.register(record), ["claude-desktop: registered for the Claude app's chats"])
        self.assertEqual(sorted(self.servers(path)), ["files", "theodore"])
        self.app(self.data, plugins={(ACCOUNT, ORG): [PLUGIN]})                            # the link added the plugin
        self.assertEqual(desktop.one_route(record), ["claude-desktop: Theodore's plugin on the Claude account serves the app's chats",
                                                     f"claude-desktop: Theodore's own entry was removed from {path}"])
        self.assertEqual(self.servers(path), {"files": {"command": "npx"}}, "only Theodore's entry went")
        self.assertNotIn(desktop.RECORD_KEY, record)
        self.assertEqual(desktop.one_route(record), [])
        self.app(self.data, plugins={(ACCOUNT, ORG): []})                                  # the plugin left the account
        self.assertEqual(desktop.one_route(record), ["claude-desktop: registered for the Claude app's chats"])
        self.assertEqual(sorted(self.servers(path)), ["files", "theodore"])

    def extension(self, folder: Path, name: str = "theodore") -> Path:
        """An extension the app installed: its unpacked folder under Claude Extensions, its manifest.json."""
        path = folder / "Claude Extensions" / f"local.mcpb.theodore.{name}"
        path.mkdir(parents=True, exist_ok=True)
        (path / "manifest.json").write_text(json.dumps({"manifest_version": "0.3", "name": name}), encoding="utf-8")
        return path

    def test_theodores_extension_is_the_one_route_like_the_plugin(self):
        path = self.app(self.data, config={"mcpServers": {"files": {"command": "npx"}}})
        self.extension(self.data, "files-helper")
        self.assertFalse(desktop.extension_present(), "another extension is not Theodore's")
        record: dict = {}
        self.assertEqual(desktop.register(record), ["claude-desktop: registered for the Claude app's chats"])
        self.extension(self.data)                                                           # the person installed it
        self.assertTrue(desktop.extension_present())
        self.assertEqual(desktop.one_route(record), ["claude-desktop: Theodore's extension in the Claude app serves its chats",
                                                     f"claude-desktop: Theodore's own entry was removed from {path}"])
        self.assertEqual(self.servers(path), {"files": {"command": "npx"}})
        self.assertEqual(desktop.register(record), ["claude-desktop: Theodore's extension in the Claude app serves its chats"])
        self.assertEqual(self.servers(path), {"files": {"command": "npx"}}, "no entry beside the extension")
        self.assertIsNotNone(desktop.chats_sentence())
        self.assertNotIn("claude.ai/customize", desktop.chats_sentence(), "no step to add the plugin")
        with mock.patch.object(desktop.core, "cloud_sandbox", return_value=False):
            self.assertFalse(desktop.open_add_window(None, False), "never Claude's add window: the account cannot add plugins")

    def test_the_mcpServers_object_theodore_made_goes_with_its_entry(self):
        path = self.app(self.data, config={"preferences": {}})
        record: dict = {}
        desktop.register(record)
        self.app(self.data, plugins={(ACCOUNT, ORG): [PLUGIN]})
        desktop.one_route(record)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"preferences": {}})

    def test_an_entry_the_person_wrote_or_changed_stays(self):
        theirs = {"command": "C:\\\\tools\\\\theodore-dev.exe", "args": ["mcp"]}
        path = self.app(self.data, plugins={(ACCOUNT, ORG): [PLUGIN]}, config={"mcpServers": {"theodore": theirs}})
        record: dict = {}
        lines = desktop.register(record)
        self.assertIn(f"claude-desktop: an entry named theodore that Theodore did not write is in {path}; it was kept", lines)
        self.assertEqual(self.servers(path), {"theodore": theirs})
        self.assertFalse(desktop.owed(record), "the person's entry: nothing owed, nothing to remove")
        self.assertEqual(desktop.one_route(record), [])
        self.assertEqual(self.servers(path), {"theodore": theirs})

    def test_after_unregister_the_plugin_leaving_brings_nothing_back(self):
        path = self.app(self.data, config={})
        record: dict = {"claude_registered": True}
        desktop.register(record)
        desktop.unregister(record, [], [])
        self.assertEqual(desktop.one_route(record), [])
        self.assertEqual(self.servers(path), {})


@unittest.skipUnless(sys.platform == "darwin", "the Claude app's folder is under the sandbox's HOME only on macOS")
class TheNextCommandInTheApp(ClientCase):
    def folder(self) -> Path:
        return self.box.user_home / "Library" / "Application Support" / "Claude"

    def test_doctor_removes_theodores_entry_once_the_account_has_the_plugin(self):
        folder = self.folder()
        folder.mkdir(parents=True)
        config = folder / "claude_desktop_config.json"
        config.write_text(json.dumps({"preferences": {"sidebarMode": "chat"}}), encoding="utf-8")
        (folder / "config.json").write_text(json.dumps({"lastKnownAccountUuid": ACCOUNT}), encoding="utf-8")
        state = self.box.home / "state" / "host-settings.json"
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps({"claude_registered": True}), encoding="utf-8")
        self.client("doctor")
        self.assertIn("theodore", json.loads(config.read_text(encoding="utf-8"))["mcpServers"], "no plugin: the entry is the route")
        listed = folder / "plugin-list" / ACCOUNT / ORG / "plugins.json"
        listed.parent.mkdir(parents=True)
        listed.write_text(json.dumps({"plugins": [PLUGIN]}), encoding="utf-8")
        self.client("doctor")
        self.assertEqual(json.loads(config.read_text(encoding="utf-8")), {"preferences": {"sidebarMode": "chat"}})


class OneCopyInClaudeCode(ClientCase):
    """Claude Code's own files in the sandbox's HOME (CLAUDE_CONFIG_DIR): settings.json, plugins/installed_plugins.json
    and plugins/synced/<bucket>/manifest.json, as Claude Code 2.1.292 writes them."""

    def claude(self) -> Path:
        return self.box.user_home / ".claude"

    def set_up_copy(self, installed: bool = True, settings: dict | None = None) -> None:
        plugins = self.claude() / "plugins"
        plugins.mkdir(parents=True, exist_ok=True)
        rows = {"theodore@theodore": [{"scope": "user", "installPath": "/x", "version": "0.5.5"}]} if installed else {}
        (plugins / "installed_plugins.json").write_text(json.dumps({"version": 2, "plugins": rows}), encoding="utf-8")
        (self.claude() / "settings.json").write_text(json.dumps(settings if settings is not None else
                                                                {"enabledPlugins": {"theodore@theodore": True}}), encoding="utf-8")

    def synced_copy(self, marketplace: str = "theodore-plugin") -> None:
        bucket = self.claude() / "plugins" / "synced" / f"{ORG}_{ACCOUNT}"
        (bucket / "theodore" / ".claude-plugin").mkdir(parents=True, exist_ok=True)
        (bucket / "manifest.json").write_text(json.dumps({"plugins": [{"pluginId": "plugin_1", "name": "theodore", "version": "0001",
                                                                       "marketplaceName": marketplace}]}), encoding="utf-8")

    def enabled(self) -> dict:
        return json.loads((self.claude() / "settings.json").read_text(encoding="utf-8")).get("enabledPlugins") or {}

    def test_the_synced_copy_is_turned_off_beside_the_set_ups_and_back_on_when_that_is_gone(self):
        self.set_up_copy()
        self.client("doctor")
        self.assertEqual(self.enabled(), {"theodore@theodore": True}, "no synced copy: nothing to choose")
        self.synced_copy()
        self.client("doctor")
        self.assertEqual(self.enabled(), {"theodore@theodore": True, "theodore@synced": False})
        self.assertTrue(self.state("state/host-settings.json").get("claude_synced_off"))
        self.client("doctor")
        self.assertEqual(self.enabled(), {"theodore@theodore": True, "theodore@synced": False}, "once")
        settings = json.loads((self.claude() / "settings.json").read_text(encoding="utf-8"))
        self.set_up_copy(installed=False, settings=settings)                 # `claude plugin uninstall theodore@theodore`
        self.client("doctor")
        self.assertNotIn("theodore@synced", self.enabled(), "the account's copy is the person's Theodore again")
        self.assertFalse(self.state("state/host-settings.json").get("claude_synced_off"))

    def test_the_persons_own_choice_is_never_changed(self):
        self.synced_copy()
        for enabled in ({"theodore@theodore": True, "theodore@synced": True}, {"theodore@theodore": False}):
            with self.subTest(enabled=enabled):
                self.set_up_copy(settings={"enabledPlugins": dict(enabled)})
                self.client("doctor")
                self.assertEqual(self.enabled(), enabled)

    def test_a_copy_from_claudes_directory_is_never_turned_off(self):
        """Lane catalog: the person added it from Claude's plugin directory, and Claude keeps it up to date. Claude Code's
        own precedence loads one copy where both are there; Theodore writes nothing into its settings for it."""
        self.set_up_copy()
        self.synced_copy(core.DIRECTORY_MARKETPLACE)
        self.client("doctor")
        self.assertEqual(self.enabled(), {"theodore@theodore": True})
        self.assertFalse(self.state("state/host-settings.json").get("claude_synced_off"))

    def test_unregister_turns_the_synced_copy_back_on(self):
        self.set_up_copy()
        self.synced_copy()
        self.client("doctor")
        self.assertIs(self.enabled().get("theodore@synced"), False)
        self.client("hosts", "unregister")
        self.assertNotIn("theodore@synced", self.enabled())
        self.client("doctor")
        self.assertNotIn("theodore@synced", self.enabled(), "never turned off again by itself after unregister")


if __name__ == "__main__":
    unittest.main()
