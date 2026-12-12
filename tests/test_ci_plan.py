"""The check runner's plan (ci/run.sh plan, ci/textcheck.py): which class a commit lands in, from what changed since its
nearest stamped ancestor. A release that changes only text and bumps the version is class text; anything more is not."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("textcheck", ROOT / "ci" / "textcheck.py")
textcheck = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(textcheck)

SHA_A, SHA_B = "a" * 64, "b" * 64


def launcher(version: str, sha: str, size: int, base: str = "https://dl.theodoreand.ai") -> str:
    return ('{\n  "launcher_generation": 12,\n  "shim_version": "%s",\n  "dl_base": "%s",\n  "stage1_client_version": "%s",\n'
            '  "stage1_client_url": "%s/client/client-%s.tar",\n  "stage1_client_sha256": "%s",\n  "stage1_client_size": %d,\n'
            '  "stage1_python_linux_x64_size": 1\n}\n') % (version, base, version, base, version, sha, size)


def installer_cmd(version: str, sha: str) -> str:
    return 'echo off\r\nset "PIN_CLIENT_VERSION=%s"\r\nset "PIN_CLIENT=client/client-%s.tar %s"\r\nexit /b 0\r\n' % (version, version, sha)


class VersionOnly(unittest.TestCase):
    def test_a_clean_bump_of_each_version_carrying_file(self):
        v = textcheck.version_only
        self.assertTrue(v(textcheck.CLIENT_INIT, '"""x"""\n__version__ = "0.4.13"\n', '"""x"""\n__version__ = "0.4.14"\n', "0.4.13", "0.4.14"))
        self.assertTrue(v("plugins/theodore/.claude-plugin/plugin.json", '{\n  "name": "t",\n  "version": "0.4.13",\n}\n',
                          '{\n  "name": "t",\n  "version": "0.4.14",\n}\n', "0.4.13", "0.4.14"))
        self.assertTrue(v("plugins/theodore/skills/pptx/scripts/launcher.json", launcher("0.4.13", SHA_A, 798720),
                          launcher("0.4.14", SHA_B, 799000), "0.4.13", "0.4.14"))
        self.assertTrue(v("install/install.cmd", installer_cmd("0.4.13", SHA_A), installer_cmd("0.4.14", SHA_B), "0.4.13", "0.4.14"))

    def test_anything_more_than_the_bump_is_not_version_only(self):
        v = textcheck.version_only
        old = launcher("0.4.13", SHA_A, 798720)
        self.assertFalse(v("plugins/theodore/skills/pptx/scripts/launcher.json", old,
                           launcher("0.4.14", SHA_B, 1).replace('"launcher_generation": 12', '"launcher_generation": 13'), "0.4.13", "0.4.14"))
        self.assertFalse(v("plugins/theodore/skills/pptx/scripts/launcher.json", old,
                           launcher("0.4.14", SHA_B, 1, base="https://elsewhere.example"), "0.4.13", "0.4.14"), "the download base is not the version")
        self.assertFalse(v("plugins/theodore/skills/pptx/scripts/launcher.json", old, launcher("0.4.15", SHA_B, 1), "0.4.13", "0.4.14"),
                         "the version must become the client's")
        self.assertFalse(v(textcheck.CLIENT_INIT, '__version__ = "0.4.13"\n', '__version__ = "0.4.14"\nX = 1\n', "0.4.13", "0.4.14"))
        self.assertFalse(v("install/install.cmd", installer_cmd("0.4.13", SHA_A), installer_cmd("0.4.14", SHA_B).replace("\r\n", "\n"),
                           "0.4.13", "0.4.14"), "line endings are part of the file")
        self.assertFalse(v("client/theodore_client/cli.py", 'V = "0.4.13"\n', 'V = "0.4.14"\n', "0.4.13", "0.4.14"), "not a version-carrying file")
        self.assertFalse(v(textcheck.CLIENT_INIT, '__version__ = "0.4.13"\n', '__version__ = "0.4.13"\n', "0.4.13", "0.4.13"))

    def test_shipped_differences_are_member_by_member(self):
        base = {("plugin tar", "plugins/theodore/agents/studio.md"): "1", ("client tar", "client/theodore_client/cli.py"): "2"}
        head = {("plugin tar", "plugins/theodore/agents/studio.md"): "3", ("client tar", "client/theodore_client/cli.py"): "2",
                ("plugin tar", "plugins/theodore/extra"): "4"}
        self.assertEqual(textcheck.shipped_differences(base, head),
                         [("plugin tar", "plugins/theodore/agents/studio.md"), ("plugin tar", "plugins/theodore/extra")])


@unittest.skipIf(os.name == "nt" or not shutil.which("sh") or not shutil.which("git"), "ci/run.sh runs on the Mac (sh and git)")
class Plan(unittest.TestCase):
    """`ci/run.sh plan` in a throwaway repository whose first commit is stamped."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo, self.logs = self.tmp / "repo", self.tmp / "logs"
        for name in ("run.sh", "lock.sh", "textcheck.py"):
            self.write("ci/" + name, (ROOT / "ci" / name).read_text(encoding="utf-8"))
        self.release("0.4.13", SHA_A)
        self.write("plugins/theodore/agents/studio.md", "The Studio agent.\n")
        self.write("plugins/theodore/skills/pptx/SKILL.md", "The stub.\n")
        self.write("client/theodore_client/cli.py", "print('hi')\n")
        self.write("runtime/locks/versions.json", "{}\n")
        self.write("CHANGELOG.md", "## 0.4.13\n")
        self.git("init", "-q")
        self.commit("stamped")
        (self.logs / "green" / "plugin").mkdir(parents=True)
        (self.logs / "green" / "plugin" / self.git("rev-parse", "HEAD")).write_text("checks green\n")

    def write(self, rel: str, text: str):
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))

    def release(self, version: str, sha: str):
        self.write(textcheck.CLIENT_INIT, '"""The client."""\n\n__version__ = "%s"\n' % version)
        self.write("plugins/theodore/.claude-plugin/plugin.json", '{\n  "name": "theodore",\n  "version": "%s",\n  "x": 1\n}\n' % version)
        self.write("plugins/theodore/skills/pptx/scripts/launcher.json", launcher(version, sha, 798720 + len(sha)))
        self.write("install/install.sh", '#!/bin/sh\nPIN_CLIENT_VERSION="%s"\nPIN_CLIENT="client/client-%s.tar %s"\n' % (version, version, sha))
        self.write("install/install.cmd", installer_cmd(version, sha))

    def git(self, *args: str) -> str:
        done = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *args],
                              cwd=self.repo, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def commit(self, message: str):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def plan(self) -> str:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "CODEX", "THEODORE_"))}
        env["THEODORE_CI_LOGS"] = str(self.logs)
        done = subprocess.run(["sh", "ci/run.sh", "plan"], cwd=self.repo, capture_output=True, text=True, env=env)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stdout.split(":", 1)[0]

    def test_text_only(self):
        self.write("plugins/theodore/skills/pptx/SKILL.md", "The stub, reworded.\n")
        self.commit("text")
        self.assertEqual(self.plan(), "text")

    def test_the_agent_file_only(self):
        self.write("plugins/theodore/agents/studio.md", "The Studio agent, reworded.\n")
        self.commit("agent")
        self.assertEqual(self.plan(), "text")

    def test_text_and_a_clean_version_bump(self):
        self.release("0.4.14", SHA_B)
        self.write("plugins/theodore/agents/studio.md", "The Studio agent, reworded.\n")
        self.write("CHANGELOG.md", "## 0.4.14\n\n## 0.4.13\n")
        self.commit("0.4.14")
        self.assertEqual(self.plan(), "text")

    def test_a_version_bump_with_one_more_changed_line_is_client(self):
        self.release("0.4.14", SHA_B)
        self.write("plugins/theodore/.claude-plugin/plugin.json", '{\n  "name": "theodore",\n  "version": "0.4.14",\n  "x": 2\n}\n')
        self.commit("0.4.14 and more")
        self.assertEqual(self.plan(), "client")

    def test_a_new_client_file_is_client(self):
        self.release("0.4.14", SHA_B)
        self.write("client/theodore_client/new.py", "X = 1\n")
        self.commit("new file")
        self.assertEqual(self.plan(), "client")

    def test_a_runtime_lock_is_runtime(self):
        self.write("plugins/theodore/agents/studio.md", "The Studio agent, reworded.\n")
        self.write("runtime/locks/versions.json", '{"x": 1}\n')
        self.commit("lock")
        self.assertEqual(self.plan(), "runtime")


@unittest.skipIf(os.name == "nt" or not all(shutil.which(tool) for tool in ("sh", "git", "shasum", "tar")),
                 "ci/run.sh runs on the Mac (sh, git, shasum, tar)")
class ExitStatus(unittest.TestCase):
    """A target exits 0 only when its result is pass, and record and stamp only when the stamp was written (2026-11-25:
    the runner exited 0 after a failed target, so a caller reading the status took a failed check for a green one).
    The secret scan, with a stand-in gitleaks, in the throwaway repository of the plan's tests."""

    setUp, write, release, git, commit = Plan.setUp, Plan.write, Plan.release, Plan.git, Plan.commit

    def run_target(self, target: str, leak: bool = False) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "CODEX", "THEODORE_"))}
        env.update(THEODORE_CI_LOGS=str(self.logs), FAKE_LEAK="1" if leak else "")
        return subprocess.run(["sh", "ci/run.sh", target], cwd=self.repo, capture_output=True, text=True, env=env, timeout=120)

    def result(self, name: str) -> str:
        path = self.repo / "ci" / "out" / (name + ".result")
        return path.read_text().strip() if path.is_file() else "absent"

    def fake_gitleaks(self):
        """The archive run_secrets would download, already in its cache: a gitleaks that finds a leak when FAKE_LEAK is set."""
        version = re.search(r"^GITLEAKS_VERSION=(\S+)", (ROOT / "ci" / "run.sh").read_text(encoding="utf-8"), re.M).group(1)
        # ci/run.sh's host_key: this machine's gitleaks asset (macOS or Linux, arm64 or x64)
        system, machine = os.uname().sysname, os.uname().machine
        asset = ("darwin" if system == "Darwin" else "linux") + ("_arm64" if machine in ("arm64", "aarch64") else "_x64")
        cache = self.repo / "ci" / "out" / "cache"
        cache.mkdir(parents=True)
        body = b'#!/bin/sh\n[ -z "${FAKE_LEAK:-}" ] || { echo "leaks found: 1"; exit 1; }\necho "no leaks found"\n'
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
            info = tarfile.TarInfo("gitleaks")
            info.size, info.mode = len(body), 0o755
            tar.addfile(info, io.BytesIO(body))
        name = "gitleaks_%s_%s.tar.gz" % (version, asset)
        (cache / name).write_bytes(buffer.getvalue())
        (cache / ("gitleaks_%s_checksums.txt" % version)).write_text("%s  %s\n" % (hashlib.sha256(buffer.getvalue()).hexdigest(), name))

    def test_a_target_exits_zero_only_when_its_result_is_pass(self):
        self.write("client/theodore_client/cli.py", "print('hello')\n")
        self.commit("a commit without a stamp")
        self.fake_gitleaks()
        done = self.run_target("secrets")
        self.assertEqual((self.result("secrets/scan"), done.returncode), ("pass", 0), done.stdout + done.stderr)
        done = self.run_target("secrets", leak=True)
        self.assertEqual(self.result("secrets/scan"), "fail", done.stdout + done.stderr)
        self.assertNotEqual(done.returncode, 0, "secrets scan: fail, and the runner exited 0")

    def test_record_and_stamp_exit_non_zero_without_the_stamp(self):
        self.write("client/theodore_client/cli.py", "print('hello')\n")
        self.commit("a commit without a stamp")
        self.fake_gitleaks()
        self.assertEqual(self.run_target("secrets").returncode, 0)
        self.assertEqual(self.run_target("summary").returncode, 0)
        for target in ("record", "stamp", "require"):  # one green record of many: no stamp
            done = self.run_target(target)
            self.assertNotEqual(done.returncode, 0, target + ": " + done.stdout + done.stderr)
        self.assertIn("checks NOT green", self.run_target("record").stdout)

    def test_a_test_failure_in_the_network_or_archives_log_gets_a_mark(self):
        """The network job writes network.log and the archives job archives.log, not job.log and build.log: a test
        failure there was looked up in a file that does not exist, so it never got a mark (review, 6 Dec)."""
        self.write("client/theodore_client/cli.py", "print('hello')\n")
        self.commit("a commit without a stamp")
        sha = self.git("rev-parse", "HEAD")
        for name, job, log in (("network", "job", "network.log"), ("archives", "build", "archives.log")):
            out = self.repo / "ci" / "out" / name
            out.mkdir(parents=True, exist_ok=True)
            (out / "commit").write_text(sha + "\n")
            (out / log).write_text("FAIL: test_proxy (tests.test_launcher.CorporateNetwork)\n")
            (out / (job + ".result")).write_text("fail\n")
        done = self.run_target("stamp")
        self.assertNotEqual(done.returncode, 0)
        parts = self.logs / "green" / "plugin-parts" / sha
        for part in ("network-job", "archives-build"):
            self.assertTrue((parts / (part + ".testfail")).is_file(), part + ": " + done.stdout + done.stderr)


@unittest.skipIf(os.name == "nt" or not all(shutil.which(tool) for tool in ("sh", "bash", "git")),
                 "ci/run.sh runs on a POSIX host (sh, bash, git; jq, whose absence fails these tests)")
class PoolRecords(unittest.TestCase):
    """`ci/run.sh require` takes the GitHub Actions gate's rows as records of the commit (the pool's rows) and writes the
    stamp once this Mac holds its own records of the macOS rows; a test failure the gate marked keeps it off. A row is its
    job's conclusion (the newest attempt) in a run of the gate at main, never a status: GitHub's answers come from a
    folder (.github/ci/gh-standin.sh)."""

    setUp, write, release, git, commit = Plan.setUp, Plan.write, Plan.release, Plan.git, Plan.commit
    # the gate's rows but the macOS ones (this Mac's own records here), as gate-jobs.yml splits them
    POOL = [p for p in re.search(r"^  REQUIRED_PARTS: \|\n((?:    \S.*\n)+)", (ROOT / ".github" / "workflows" / "gate-jobs.yml")
            .read_text(encoding="utf-8"), re.M).group(1).split() if not p.startswith("macos-")]
    MAC = ["macos-arm64-shim", "macos-arm64-runtime", "macos-x64-shim", "macos-x64-runtime"]
    SLUG = "Theodore-and/theodore-plugin"

    def put(self, endpoint: str, body) -> None:
        import json
        f = self.api / (re.sub(r"[^A-Za-z0-9._/-]", "_", endpoint) + ".json")
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(body if isinstance(body, str) else json.dumps(body))

    def prepare(self, conclusions: dict, marks=(), statuses=(), ref="refs/heads/main", blob="b1", main_floor=True):
        self.write(".github/ci/gate-status.sh", (ROOT / ".github" / "ci" / "gate-status.sh").read_text(encoding="utf-8"))
        self.write("client/theodore_client/cli.py", "print('hello')\n")
        self.commit("a commit the gate ran")
        self.sha = self.git("rev-parse", "HEAD")
        if main_floor:
            self.git("update-ref", "refs/remotes/origin/main", self.sha)
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir(exist_ok=True)
        shutil.copy(ROOT / ".github" / "ci" / "gh-standin.sh", bin_dir / "gh")
        (bin_dir / "gh").chmod(0o755)
        self.api = self.tmp / "api"
        workflow = (ROOT / ".github" / "workflows" / "gate-jobs.yml").read_text(encoding="utf-8")
        rows = [l.strip().split("|") for l in re.search(r"^  JOB_ROWS: \|\n((?:    \S.*\n)+)", workflow, re.M).group(1).splitlines()]
        job_of = {label: name for name, labels in rows for label in labels.split()}
        s, sha = self.SLUG, self.sha
        self.put(f"repos/{s}/actions/runs?head_sha={sha}&per_page=100", {"workflow_runs": [{"id": 7, "path": ".github/workflows/gate.yml"}]})
        self.put(f"repos/{s}/actions/runs/7", {"path": ".github/workflows/gate.yml", "head_sha": sha, "event": "push",
                 "referenced_workflows": [{"path": f"{s}/.github/workflows/gate-jobs.yml@main", "ref": ref, "sha": "j1"}]})
        # main's gate.yml was b1, then b9 (edited after this commit was gated): a file main has had counts
        self.put(f"repos/{s}/commits?sha=main&path=.github/workflows/gate.yml&per_page=100", [{"sha": "m2"}, {"sha": "m1"}])
        self.put(f"repos/{s}/contents/.github/workflows/gate.yml?ref=m2", {"sha": "b9"})
        self.put(f"repos/{s}/contents/.github/workflows/gate.yml?ref=m1", {"sha": "b1"})
        self.put(f"repos/{s}/contents/.github/workflows/gate.yml?ref={sha}", {"sha": blob})
        self.put(f"repos/{s}/contents/.github/workflows/gate-jobs.yml?ref=j1", workflow)
        self.put(f"repos/{s}/contents/.github/workflows/gate-jobs.yml?ref=main", workflow)
        jobs = {job_of[label]: c for label, c in conclusions.items()}
        self.put(f"repos/{s}/actions/runs/7/jobs?filter=all&per_page=100",
                 {"jobs": [{"name": "gate / " + n, "run_attempt": 1, "conclusion": c} for n, c in jobs.items()]})
        bot = {"login": "github-actions[bot]"}
        self.put(f"repos/{s}/commits/{sha}/statuses?per_page=100",
                 [{"context": "gate/plugin/testfail/" + m, "state": "failure", "creator": bot} for m in marks]
                 + [{"context": c, "state": st, "creator": bot, "target_url": f"https://github.com/{s}/actions/runs/7"} for c, st in statuses])
        self.path = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")

    def require(self, **extra: str) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "CODEX", "THEODORE_", "GITHUB_", "CI_"))}
        env.update(THEODORE_CI_LOGS=str(self.logs), PATH=self.path, GH_STANDIN=str(self.api), **extra)
        return subprocess.run(["sh", "ci/run.sh", "require", self.sha], cwd=self.repo, capture_output=True, text=True, env=env, timeout=60)

    def mac_records(self):
        parts = self.logs / "green" / "plugin-parts" / self.sha
        parts.mkdir(parents=True, exist_ok=True)
        for part in self.MAC:
            (parts / part).write_text("green at %s\n" % self.sha)

    def all(self, conclusion="success"):
        return {p: conclusion for p in self.POOL}

    def test_the_pool_rows_alone_are_not_green(self):
        self.prepare(self.all())
        done = self.require()
        self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("macos-arm64-shim", done.stderr)
        parts = self.logs / "green" / "plugin-parts" / self.sha
        self.assertIn("the GitHub Actions gate", (parts / "linux-x64-shim").read_text())
        self.assertFalse((parts / "macos-arm64-shim").exists())

    def test_the_pool_rows_and_this_macs_macos_rows_are_green(self):
        self.prepare(self.all())
        self.mac_records()
        done = self.require()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(done.stdout.strip(), "checks green at " + self.sha)
        self.assertIn("GitHub Actions gate", (self.logs / "green" / "plugin-parts" / self.sha / "linux-x64-shim").read_text())

    def test_one_part_of_a_split_row_missing_is_not_green(self):
        some = {p: c for p, c in self.all().items() if not p.startswith("windows-x64-") or ":1of" in p}
        self.assertIn("windows-x64-shim", {p.split(":")[0] for p in some}, "a part of the row is there, the others are not")
        self.prepare(some)
        self.mac_records()
        done = self.require()
        self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("windows-x64-shim", done.stderr)

    def test_a_marked_test_failure_keeps_the_stamp_off_after_a_rerun_passed(self):
        self.prepare(self.all(), marks=["linux-arm64-shim"])
        self.mac_records()
        done = self.require()
        self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("test failures", done.stderr)

    def test_statuses_are_not_records_and_only_the_gate_at_main_counts(self):
        """A status any job or workflow could post (every row and the stamp, success) with no job behind it, a run that
        called gate-jobs.yml at another ref, and a run whose gate.yml is not main's: none of them is a record."""
        forged = [("gate/plugin/" + p, "success") for p in self.POOL] + [("gate/plugin", "success")]
        for kwargs in ({"conclusions": {}, "statuses": forged},
                       {"conclusions": self.all(), "ref": "refs/heads/feature"},
                       {"conclusions": self.all(), "blob": "b2"}):
            with self.subTest(kwargs=list(kwargs)):
                self.setUp()
                self.prepare(**kwargs)
                self.mac_records()
                done = self.require()
                self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertFalse((self.logs / "green" / "plugin" / self.sha).exists())

    def test_the_stamp_needs_mains_parts_too(self):
        """A commit that drops a part from its own REQUIRED_PARTS still needs main's; main unreadable, no stamp."""
        self.prepare(self.all(), main_floor=False)
        self.mac_records()
        done = self.require()
        self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("main's REQUIRED_PARTS is not readable", done.stderr)
        run_sh = (self.repo / "ci" / "run.sh").read_text(encoding="utf-8")
        self.write("ci/run.sh", re.sub(r'^REQUIRED_PARTS="', 'REQUIRED_PARTS="extra-part ', run_sh, flags=re.M))
        self.commit("main needs one more part")
        self.git("update-ref", "refs/remotes/origin/main", self.git("rev-parse", "HEAD"))
        done = self.require()
        self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("extra-part", done.stderr)

    def test_ci_pool_off_reads_no_status(self):
        self.prepare(self.all())
        self.mac_records()
        self.assertNotEqual(self.require(CI_POOL="off").returncode, 0)

if __name__ == "__main__":
    unittest.main()
