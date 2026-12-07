"""tools/release_stamp.py: the pipeline's version, stamp, gate key and source checks (pipeline design A.1, FIX 1)."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import release_stamp as rs  # noqa: E402

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.invalid", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def run(cwd: Path, *args: str) -> str:
    return subprocess.run(args, cwd=cwd, env={**os.environ, **GIT_ENV}, check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE).stdout.decode().strip()


class Repo:
    """A scratch repository holding the real stamp files (and one other file) of this checkout."""

    def __init__(self, tmp: Path):
        self.path = tmp / "repo"
        self.path.mkdir()
        run(self.path, "git", "init", "-q", "-b", "main")
        for rel in rs.STAMP_FILES:
            (self.path / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / rel, self.path / rel)
        (self.path / "client/theodore_client/core.py").write_text("x = 1\n")
        self.commit("base")

    def commit(self, message: str, *trailers: str) -> str:
        run(self.path, "git", "add", "-A")
        args = ["git", "commit", "-q", "--allow-empty", "-m", message]
        for t in trailers:
            args += ["--trailer", t]
        run(self.path, *args)
        return run(self.path, "git", "rev-parse", "HEAD")

    def edit(self, rel: str, old: str, new: str) -> None:
        file = self.path / rel
        text = file.read_bytes().decode("utf-8")
        assert old in text, (rel, old)
        file.write_bytes(text.replace(old, new, 1).encode("utf-8"))


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()


class NeutralRulesMatchTheRealFiles(Base):
    def test_every_rule_matches_this_checkout(self):
        # A format change in a stamp file must fail here, not silently leave a field out of the gate key.
        for path, rules in rs.NEUTRAL_RULES.items():
            text = (ROOT / path).read_bytes().decode("utf-8")
            for rule in rules:
                self.assertTrue(rule.search(text), f"{path}: {rule.pattern} matches nothing")

    def test_neutral_text_keeps_everything_else(self):
        text = (ROOT / rs.LAUNCHERS[0]).read_text(encoding="utf-8")
        neutral = rs.neutral_text(rs.LAUNCHERS[0], text)
        self.assertIn('"shim_version": "@STAMP@"', neutral)
        self.assertIn('"stage1_client_size": @STAMP@', neutral)
        runtime = json.loads(text)["stage1_runtime_id"]
        self.assertIn(f'"stage1_runtime_id": "{runtime}"', neutral)       # not a stamp field: kept
        self.assertEqual(text.count("\n"), neutral.count("\n"))


class StampAndKey(Base):
    def test_stamp_changes_only_stamp_fields_and_keeps_the_key(self):
        repo = Repo(self.tmp)
        base = run(repo.path, "git", "rev-parse", "HEAD")
        repo.edit(rs.CHANGELOG, "# Changes\n", "# Changes\n\n## Unreleased\n\n- a fix.\n")
        before = repo.commit("a change with a changelog entry")
        changed = rs.stamp("9.8.7", "2026-12-07", root=repo.path)
        self.assertEqual(set(changed), {rs.INIT, *rs.PLUGIN_JSONS, rs.LAUNCHERS[0], rs.CHANGELOG})
        # what sync_launchers would do for the pins: the copy and the client pins move with the version
        for rel in (rs.LAUNCHERS[1],):
            shutil.copyfile(repo.path / rs.LAUNCHERS[0], repo.path / rel)
        repo.edit(rs.LAUNCHERS[0], '"stage1_client_size": ', '"stage1_client_size": 1')
        repo.edit(rs.INSTALLERS[0], 'PIN_CLIENT_VERSION="', 'PIN_CLIENT_VERSION="9.8.7')
        after = repo.commit("Release plugin 9.8.7", "Release-Stamp: 9.8.7", f"Release-Of: {before}")
        text = (repo.path / rs.CHANGELOG).read_text()
        self.assertIn("## 9.8.7 (2026-12-07)\n\n- a fix.", text)
        self.assertIn('__version__ = "9.8.7"', (repo.path / rs.INIT).read_text())
        self.assertEqual(rs.neutral_key(before, repo.path), rs.neutral_key(after, repo.path))
        self.assertNotEqual(rs.neutral_key(base, repo.path), rs.neutral_key(before, repo.path))   # a real changelog edit
        self.assertEqual(rs.trailer(after, "Release-Of", repo.path), before)

    def test_without_unreleased_the_changelog_is_untouched(self):
        repo = Repo(self.tmp)
        self.assertNotIn(rs.CHANGELOG, rs.stamp("9.8.7", "2026-12-07", root=repo.path))

    def test_a_non_stamp_change_changes_the_key(self):
        repo = Repo(self.tmp)
        a = run(repo.path, "git", "rev-parse", "HEAD")
        repo.edit(rs.LAUNCHERS[0], '"stage1_runtime_id": "', '"stage1_runtime_id": "0')
        b = repo.commit("runtime id")
        self.assertNotEqual(rs.neutral_key(a, repo.path), rs.neutral_key(b, repo.path))
        repo.edit("client/theodore_client/core.py", "x = 1", "x = 2")
        c = repo.commit("code")
        self.assertNotEqual(rs.neutral_key(b, repo.path), rs.neutral_key(c, repo.path))

    def test_the_key_is_deterministic_and_leaves_the_index_alone(self):
        repo = Repo(self.tmp)
        before = (repo.path / ".git" / "index").read_bytes()
        self.assertEqual(rs.neutral_key("HEAD", repo.path), rs.neutral_key("HEAD", repo.path))
        self.assertEqual(before, (repo.path / ".git" / "index").read_bytes())

    def test_stamp_refuses_a_prerelease_or_garbage(self):
        repo = Repo(self.tmp)
        for bad in ("0.5.31-rc.1", "v0.5.31", "0.5"):
            with self.assertRaises(SystemExit):
                rs.stamp(bad, "2026-12-07", root=repo.path)


class NextVersion(Base):
    def test_one_above_the_highest_anywhere(self):
        self.assertEqual(rs.next_version(["0.5.29", "0.5.27", "0.5.31-rc.4", "junk"]), "0.5.30")
        self.assertEqual(rs.next_version(["0.5.29", "0.5.33"]), "0.5.34")

    def test_a_number_already_on_a_download_host_is_skipped(self):
        taken = {"0.5.30", "0.5.31"}
        self.assertEqual(rs.next_version(["0.5.29"], lambda v: v in taken), "0.5.32")

    def test_nothing_known_refuses(self):
        with self.assertRaises(SystemExit):
            rs.next_version(["junk"])

    def test_build_lists_in_every_shape(self):
        f = self.tmp / "b.json"
        for body in ({"builds": [{"version": "0.5.40"}]}, {"items": [{"version": "0.5.40"}]}, [{"version": "0.5.40"}]):
            f.write_text(json.dumps(body))
            self.assertEqual(rs.build_versions(f), ["0.5.40"])

    def test_published_reads_head_answers(self):
        def opener(answers):
            def open_(request, timeout):
                code = answers.get(request.full_url, 404)
                if code == 200:
                    class A:
                        status = 200
                        def __enter__(self): return self
                        def __exit__(self, *a): return False
                    return A()
                raise urllib.error.HTTPError(request.full_url, code, "x", {}, io.BytesIO())
            return open_
        hosts = ("https://dl.example", "https://staging-dl.example")
        self.assertFalse(rs.published("1.0.0", hosts, opener({})))
        self.assertTrue(rs.published("1.0.0", hosts, opener({"https://staging-dl.example/client/client-1.0.0.tar": 200})))
        with self.assertRaises(SystemExit):
            rs.published("1.0.0", hosts, opener({"https://dl.example/plugin/theodore-1.0.0.zip": 503}))


class Source(Base):
    def test_only_a_release_of_reachable_from_main(self):
        repo = Repo(self.tmp)
        merged = repo.commit("a merge")
        release = repo.commit("Release plugin 9.8.7", "Release-Stamp: 9.8.7", f"Release-Of: {merged}")
        run(repo.path, "git", "tag", "plugin-v9.8.7", release)
        self.assertEqual(rs.check_source(merged, "main", repo.path), "plugin-v9.8.7")
        self.assertEqual(rs.release_tags(repo.path, before="main"), ["plugin-v9.8.7"])
        with self.assertRaises(SystemExit):
            rs.check_source(release, "main", repo.path)              # a release commit is not a Release-Of
        with self.assertRaises(SystemExit):
            rs.check_source("abc", "main", repo.path)                # not a full sha
        run(repo.path, "git", "checkout", "-q", "-b", "side")
        side = repo.commit("not on main")
        side_release = repo.commit("Release plugin 9.8.8", "Release-Stamp: 9.8.8", f"Release-Of: {side}")
        run(repo.path, "git", "tag", "plugin-v9.8.8", side_release)
        with self.assertRaises(SystemExit):
            rs.check_source(side, "main", repo.path)                 # not reachable from main


class Backend(unittest.TestCase):
    def test_tags_compare_by_date_then_number(self):
        self.assertTrue(rs.backend_satisfies("", "untagged"))
        self.assertTrue(rs.backend_satisfies("backend-20261207.1", "backend-20261207.1"))
        self.assertTrue(rs.backend_satisfies("backend-20261207.2", "backend-20261208.1"))
        self.assertTrue(rs.backend_satisfies("backend-20261207.2", "backend-20261207.10"))
        self.assertFalse(rs.backend_satisfies("backend-20261207.2", "backend-20261207.1"))
        self.assertFalse(rs.backend_satisfies("backend-20261207.1", "untagged"))
        self.assertFalse(rs.backend_satisfies("backend-20261207.1", "0e22fef1a2b3"))
        with self.assertRaises(SystemExit):
            rs.backend_satisfies("latest", "backend-20261207.1")


class Equivalent(Base):
    def keys(self):
        d = self.tmp / "keys"
        d.mkdir()
        for env, kid, x in (("production", "man-p", "P" * 43), ("staging", "man-s", "S" * 43)):
            (d / f"{env}.json").write_text(json.dumps({"keys": [{"kid": kid, "x": x, "purpose": "manifest"}]}))
        return d

    def build(self, env: str, extra: bytes = b"") -> Path:
        host = "theodoreand.ai" if env == "production" else "staging.theodoreand.ai"
        dl = "https://dl.theodoreand.ai" if env == "production" else "https://staging-dl.theodoreand.ai"
        kid, x = ("man-p", "P" * 43) if env == "production" else ("man-s", "S" * 43)
        out = self.tmp / env
        (out / "plugin").mkdir(parents=True)
        (out / "install").mkdir()
        with zipfile.ZipFile(out / "plugin" / "theodore-1.0.0.zip", "w") as z:
            z.writestr("skills/pptx/scripts/launcher.json", json.dumps({"dl_base": dl, "manifest_key_1_kid": kid, "manifest_key_1_x": x}))
            z.writestr("icon.png", b"\x89PNG\x00\xff" + extra)
        (out / "install" / "install.md").write_text(f"see https://{host}/install\n")
        (out / "plugin" / "plugin-build.json").write_text(env)
        return out

    def test_hosts_and_keys_aside_the_builds_are_equal(self):
        keys = self.keys()
        self.assertEqual(rs.stamp_equivalent(self.build("production"), self.build("staging"), keys), [])

    def test_any_other_difference_is_named(self):
        keys = self.keys()
        prod = self.build("production", b"1")
        problems = rs.stamp_equivalent(prod, self.build("staging"), keys)
        self.assertEqual(problems, ["plugin/theodore-1.0.0.zip!icon.png: differs beyond hosts and keys"])


if __name__ == "__main__":
    unittest.main()
