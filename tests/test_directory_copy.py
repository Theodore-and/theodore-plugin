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
