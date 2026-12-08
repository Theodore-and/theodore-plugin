"""A copy of Theodore's plugin added from Claude's plugin directory (lane catalog, 4 Dec 2026).

claude.ai syncs a plugin on the person's account into Claude Code as plugins/synced/<bucket>/<name>/, and the bucket's
manifest.json names the marketplace each plugin came from: "anthropic-plugin-directory" for Claude's directory,
"theodore-plugin" for the copy Theodore's GitHub link adds. A directory copy:

- is Theodore registered in Claude Code: doctor asks for no `hosts register`, and the first command registers no second
  copy from Theodore's own marketplace beside it;
- is never turned off in Claude Code's settings;
- is updated by Claude once Anthropic publishes a version: no notice asks the person to update it, and a plugin below
  the service's minimum says to wait instead of naming an update command.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "client"))
from theodore_client import commands, core, host_commands, install  # noqa: E402

BUCKET = "698d7e55-0000-4000-8000-000000000002_4428af27-0000-4000-8000-000000000001"


class Layout(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="theodore-directory-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.claude = self.tmp / ".claude"
        (self.claude).mkdir()
        env = mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.claude)})
        env.start()
        self.addCleanup(env.stop)
        for name in ("THEODORE_SKILL_DIR", "CLAUDE_PLUGIN_ROOT"):
            os.environ.pop(name, None)

    def synced(self, marketplace: str) -> Path:
        """Theodore's plugin synced from the account, from `marketplace`, as Claude Code 2.1.292 lays it out."""
        bucket = self.claude / "plugins" / "synced" / BUCKET
        (bucket / "theodore" / "skills" / "pptx").mkdir(parents=True, exist_ok=True)
        (bucket / "manifest.json").write_text(json.dumps({"plugins": [{
            "pluginId": "plugin_1", "name": "theodore", "version": "0001", "marketplaceName": marketplace,
            "marketplaceKind": "account_marketplace"}]}), encoding="utf-8")
        return bucket / "theodore"


class TheRunningCopy(Layout):
    def test_a_copy_from_the_directory_is_told_apart_from_the_github_copy_and_the_cache(self):
        root = self.synced(core.DIRECTORY_MARKETPLACE)
        for env in ({"THEODORE_SKILL_DIR": str(root / "skills" / "pptx")}, {"CLAUDE_PLUGIN_ROOT": str(root)}):
            with self.subTest(env=sorted(env)), mock.patch.dict(os.environ, env):
                self.assertTrue(core.directory_copy())
        root = self.synced("theodore-plugin")
        with mock.patch.dict(os.environ, {"THEODORE_SKILL_DIR": str(root / "skills" / "pptx")}):
            self.assertFalse(core.directory_copy(), "the copy Theodore's GitHub link adds")
        cache = self.claude / "plugins" / "cache" / "theodore" / "theodore" / "0.5.15"
        (cache / "skills" / "pptx").mkdir(parents=True)
        with mock.patch.dict(os.environ, {"THEODORE_SKILL_DIR": str(cache / "skills" / "pptx")}):
            self.assertFalse(core.directory_copy())
        self.assertFalse(core.directory_copy(), "no plugin folder named at all")

    def test_no_update_notice_for_a_directory_copy(self):
        root = self.synced(core.DIRECTORY_MARKETPLACE)
        with mock.patch.dict(os.environ, {"THEODORE_SKILL_DIR": str(root / "skills" / "pptx")}), \
                mock.patch.object(install, "update_state", return_value={"plugin_latest": "9.9.9"}), \
                mock.patch.object(core, "plugin_version", return_value="0.5.15"):
            self.assertIsNone(install.plugin_notice(daily=False))

    def test_below_the_minimum_a_directory_copy_waits_for_claude(self):
        root = self.synced(core.DIRECTORY_MARKETPLACE)
        with mock.patch.object(core, "plugin_version", return_value="0.5.15"):
            with mock.patch.dict(os.environ, {"THEODORE_SKILL_DIR": str(root / "skills" / "pptx")}):
                status = install.plugin_too_old("0.5.16")
            self.assertEqual(status.name, "UPDATE_REQUIRED")
            self.assertIn("Claude's plugin directory", status.summary)
            self.assertIn("do not try to update the plugin or install another copy", status.next_step)
            self.assertNotIn("claude plugin update", status.next_step)
            self.assertNotIn("theodore@theodore", status.next_step + (status.tell_user or ""))
            other = install.plugin_too_old("0.5.16")              # not a directory copy: the update command, as before
            self.assertIn("claude plugin update theodore@theodore", other.next_step)


class TheAccountsCopy(Layout):
    """8 Dec 2026, production report: a Windows Code tab ran Theodore 0.5.13 synced from the person's Claude account
    (`claude plugin list`: synced from claude.ai; the marketplace theodore-plugin "available from claude.ai", not added)
    while 0.5.32 was current. The outdated notice named `claude plugin update theodore@theodore`, which fails there
    ("Plugin theodore not found"), and Claude Code cannot update a synced copy at all ("synced from your claude.ai
    account with no marketplace backing"). The notice names claude.ai's step instead, and never that command."""

    def synced_row(self, kind: str) -> Path:
        root = self.synced("theodore-plugin")
        manifest = root.parent / "manifest.json"
        value = json.loads(manifest.read_text(encoding="utf-8"))
        value["plugins"][0]["marketplaceKind"] = kind
        manifest.write_text(json.dumps(value), encoding="utf-8")
        return root

    def notice(self, root: Path, host: str = "claude-code") -> str | None:
        with mock.patch.dict(os.environ, {"THEODORE_SKILL_DIR": str(root / "skills" / "pptx")}), \
                mock.patch.object(install, "update_state", return_value={
                    "plugin_latest": "0.5.32", "plugin_update": {"version": "0.5.32", "client": "99.0.0", "hosts": {}}}), \
                mock.patch.object(install, "save_update_state"), \
                mock.patch.object(core, "host_name", return_value=host), \
                mock.patch.object(core, "plugin_version", return_value="0.5.13"):
            return install.plugin_notice(daily=False)

    def test_the_running_copy_is_known_as_the_accounts(self):
        root = self.synced_row("account_marketplace")
        with mock.patch.dict(os.environ, {"CLAUDE_PLUGIN_ROOT": str(root)}):
            self.assertEqual((core.synced_copy() or {}).get("marketplaceName"), "theodore-plugin")
        cache = self.claude / "plugins" / "cache" / "theodore" / "theodore" / "0.5.32"
        (cache / "skills" / "pptx").mkdir(parents=True)
        with mock.patch.dict(os.environ, {"THEODORE_SKILL_DIR": str(cache / "skills" / "pptx")}):
            self.assertIsNone(core.synced_copy(), "Theodore's own marketplace copy")
        self.assertIsNone(core.synced_copy(), "no plugin folder named at all")

    def test_the_notice_for_the_accounts_copy_names_claude_ais_step_not_a_command(self):
        notice = self.notice(self.synced_row("account_marketplace"))
        self.assertIsNotNone(notice)
        self.assertNotIn("claude plugin update", notice)
        self.assertNotIn("theodore@theodore", notice)
        self.assertIn("Check for updates", notice)
        self.assertIn("claude.ai", notice)

    def test_an_organisations_copy_is_its_admins_to_re_sync(self):
        notice = self.notice(self.synced_row("organization_marketplace"))
        self.assertNotIn("claude plugin update", notice)
        self.assertIn("admin", notice)
        self.assertIn("Re-sync", notice)

    def test_the_copy_from_theodores_marketplace_still_gets_the_command(self):
        cache = self.claude / "plugins" / "cache" / "theodore" / "theodore" / "0.5.13"
        (cache / "skills" / "pptx").mkdir(parents=True)
        self.assertIn("claude plugin update theodore@theodore", self.notice(cache))

    def test_below_the_minimum_the_accounts_copy_gets_claude_ais_step(self):
        root = self.synced_row("account_marketplace")
        with mock.patch.object(core, "plugin_version", return_value="0.5.13"), \
                mock.patch.dict(os.environ, {"THEODORE_SKILL_DIR": str(root / "skills" / "pptx")}):
            status = install.plugin_too_old("0.5.20")
        self.assertEqual(status.name, "UPDATE_REQUIRED")
        for text in (status.next_step, status.tell_user or ""):
            self.assertNotIn("claude plugin update theodore", text)
            self.assertNotIn("theodore@theodore", text)
        self.assertIn("Check for updates", status.next_step)


class ClaudeCodesCopies(Layout):
    def plugin_list(self, *ids: str):
        return mock.patch.object(host_commands, "_run", return_value=(0, json.dumps([{"id": i} for i in ids])))

    def test_doctor_counts_a_directory_copy_as_registered(self):
        with self.plugin_list("theodore@synced"):
            self.assertFalse(commands._host_registration("claude", "claude"), "no copy on disk yet")
            self.synced("theodore-plugin")
            self.assertFalse(commands._host_registration("claude", "claude"),
                             "the GitHub link's copy, which claude.ai may leave old: the set-up's own copy is still asked for")
            self.synced(core.DIRECTORY_MARKETPLACE)
            self.assertTrue(commands._host_registration("claude", "claude"))
        with self.plugin_list("theodore@theodore"):
            self.assertTrue(commands._host_registration("claude", "claude"))

    def test_the_first_command_registers_no_second_copy_beside_a_directory_copy(self):
        self.assertFalse(commands._claude_has_theodore())
        self.synced("theodore-plugin")
        self.assertFalse(commands._claude_has_theodore())
        self.synced(core.DIRECTORY_MARKETPLACE)
        self.assertTrue(commands._claude_has_theodore())
        self.assertTrue(commands._claude_directory_copy())


if __name__ == "__main__":
    unittest.main()
