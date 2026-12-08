"""The suites stay out of the user's own home (tests/home_guard.py, tests/support.py; 8 Dec 2026)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # also when run as tests.<module>
import home_guard  # noqa: E402
import support  # noqa: E402


class HomeGuard(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="home-guard-")).resolve()
        self.addCleanup(shutil.rmtree, self.root, True)

    def test_a_change_to_theodore_entries_is_seen(self):
        guard = home_guard.Guard([self.root])
        self.assertEqual(guard.check(), [])
        (self.root / ".claude").mkdir()
        (self.root / ".claude" / "CLAUDE.md").write_text("<!-- theodore:begin -->\n")
        (self.root / ".agents" / "skills" / "theodore-pptx").mkdir(parents=True)
        changed = guard.check()
        self.assertIn(str(self.root / ".claude" / "CLAUDE.md"), changed)
        self.assertTrue(any("theodore-pptx" in c or c.endswith("theodore*") for c in changed), changed)
        self.assertEqual(guard.check(), [], "each change is reported once")

    def test_other_entries_are_not_watched(self):
        guard = home_guard.Guard([self.root])
        (self.root / ".claude").mkdir()
        (self.root / ".claude" / "settings.json").write_text("{}")
        (self.root / ".claude" / "skills" / "mine").mkdir(parents=True)
        self.assertEqual(guard.check(), [])

    def test_the_tests_home_is_not_the_users(self):
        self.assertEqual(Path.home().resolve(), support.USER_HOME)
        self.assertNotIn(support.USER_HOME, [p.resolve() for p in support.HOME_GUARD.roots])
        for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME"):
            self.assertTrue(Path(os.environ[name]).resolve().is_relative_to(support.USER_HOME), name)

    def test_a_home_the_suite_made_is_never_watched_and_the_users_always_is(self):
        """ci/par_unittest.py discovers the units after support moved its HOME: the units inherited that temporary home,
        and their guards watched it and failed unrelated tests (8 Dec 2026)."""
        made = self.root / "theodore-tests-user-home-x1"
        made.mkdir()
        mine = self.root / "me"
        mine.mkdir()
        with mock.patch.dict(os.environ, {"HOME": str(made), "USERPROFILE": str(made), home_guard.REAL_HOME_ENV: str(mine)}):
            watched = [os.path.realpath(p) for p in home_guard.homes()]
        self.assertIn(os.path.realpath(mine), watched)
        self.assertNotIn(os.path.realpath(made), watched)
        self.assertTrue(os.environ.get(home_guard.REAL_HOME_ENV), "support names the user's own home for every unit")
        self.assertFalse(home_guard._a_tests_home(Path(os.environ[home_guard.REAL_HOME_ENV])))

    def test_a_child_without_the_assistants_folders_writes_in_the_tests_home(self):
        """What the relay test did: a child started with the assistants' variables dropped. Its routing targets are in the
        tests' home, never the user's."""
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "CODEX"))}
        code = "from theodore_client import routing; print('\\n'.join(str(p) for _, p, _ in routing.targets()))"
        out = subprocess.run([sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(support.CLIENT_DIR)!r}); {code}"],
                             env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        for line in out.stdout.split():
            self.assertTrue(Path(line).resolve().is_relative_to(support.USER_HOME), line)


if __name__ == "__main__":
    unittest.main()
