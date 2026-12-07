"""The release pipeline's guards outside tools/release_stamp.py: gate.yml's skip of the release App's own push (pipeline
design A.1, tightened by the release session on 8 Dec 2026)."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"


def job_if(path: Path, job: str | None = None) -> str:
    text = path.read_text(encoding="utf-8")
    if job:
        text = text[text.index(f"\n  {job}:\n"):]
    return re.search(r"^    if: (.*)$", text, re.M).group(1)


class GateSkip(unittest.TestCase):
    def test_only_the_apps_push_to_main_with_the_trailer_is_skipped(self):
        expr = job_if(WORKFLOWS / "gate.yml", "gate")
        for part in ("github.event_name == 'push'", "github.ref == 'refs/heads/main'",
                     "contains(github.event.head_commit.message, 'Release-Stamp:')",
                     "vars.RELEASE_BOT_NAME != ''", "github.actor == vars.RELEASE_BOT_NAME"):
            self.assertIn(part, expr)
        self.assertTrue(expr.startswith("${{ !(") and expr.endswith(") }}"), expr)
        self.assertNotIn("||", expr, "every part must hold for the skip")

    def test_the_proof_jobs_are_gates_condition(self):
        # release-dryrun.yml runs these two on a push by a person: they are gate.yml's condition with main read as the
        # pushed branch, and the bot read once as a fixed App name (typed trailer: runs) and once as the pusher (skipped).
        expr = job_if(WORKFLOWS / "gate.yml", "gate").replace("'refs/heads/main'", "github.ref")
        dryrun = WORKFLOWS / "release-dryrun.yml"
        self.assertEqual(job_if(dryrun, "gate-skip-typed-trailer"), expr.replace("vars.RELEASE_BOT_NAME", "'theodore-release[bot]'"))
        self.assertEqual(job_if(dryrun, "gate-skip-app-push"), expr.replace("vars.RELEASE_BOT_NAME", "github.actor"))


class NeutralCheck(unittest.TestCase):
    """sync_launchers --check --neutral, the gate's form: stamp fields aside, everything else in step."""

    def setUp(self):
        import sys
        sys.path.insert(0, str(ROOT / "tools"))
        import release_stamp
        import sync_launchers
        self.rs, self.sl = release_stamp, sync_launchers
        self.tree = {rel: (ROOT / rel).read_bytes() for rel in (*release_stamp.LAUNCHERS, *release_stamp.INSTALLERS)}

    def edited(self, rel: str, pattern: str, value: str) -> dict:
        text = self.tree[rel].decode("utf-8")
        new = re.sub(pattern, lambda m: m.group(1) + value + m.group(3), text, count=1, flags=re.M)
        self.assertNotEqual(new, text, (rel, pattern))
        return {**self.tree, rel: new.encode("utf-8")}

    def test_in_step_passes_both(self):
        self.assertEqual(self.sl.out_of_step(self.tree), [])
        self.assertEqual(self.sl.out_of_step(self.tree, neutral=True), [])

    def test_a_new_client_pin_is_stale_in_full_and_fine_neutral(self):
        launcher = self.rs.LAUNCHERS[0]
        for pattern, value in ((r'^(\s*"stage1_client_sha256":\s*")([0-9a-f]*)(")', "f" * 64),
                               (r'^(\s*"stage1_client_size":\s*)(\d+)(,?)$', "12345"),
                               (r'^(\s*"shim_version":\s*")([^"]*)(")', "9.9.9")):
            tree = self.edited(launcher, pattern, value)
            self.assertEqual(self.sl.out_of_step(tree), [launcher])
            self.assertEqual(self.sl.out_of_step(tree, neutral=True), [])
        tree = self.edited("install/install.cmd", r'^(set "PIN_CLIENT=client/client-)([^"]*)(")', "9.9.9.tar " + "e" * 64)
        self.assertEqual(self.sl.out_of_step(tree), ["install/install.cmd"])
        self.assertEqual(self.sl.out_of_step(tree, neutral=True), [])

    def test_anything_else_is_stale_either_way(self):
        launcher = self.rs.LAUNCHERS[0]
        for rel, pattern, value in ((launcher, r'^(\s*"stage1_runtime_id":\s*")([^"]*)(")', "0" * 16),
                                    (launcher, r'^(\s*"api_base":\s*")([^"]*)(")', "https://example.invalid"),
                                    ("install/install.sh", r'^(PIN_DL_BASE=")([^"]*)(")', "https://example.invalid")):
            tree = self.edited(rel, pattern, value)
            self.assertEqual(self.sl.out_of_step(tree), [rel])
            self.assertEqual(self.sl.out_of_step(tree, neutral=True), [rel])


if __name__ == "__main__":
    unittest.main()
