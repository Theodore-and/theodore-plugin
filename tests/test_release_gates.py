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


if __name__ == "__main__":
    unittest.main()
