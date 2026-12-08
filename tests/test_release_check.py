"""ci/release_check.py: L2's stop rule on the saved real transcripts (each comes out as its file says), and the masks."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ci"))
import release_check  # noqa: E402
import release_check_l2 as l2  # noqa: E402


class StopRule(unittest.TestCase):
    def test_every_saved_transcript_classifies_as_its_file_says(self):
        fixtures = sorted((ROOT / "ci" / "release-check-fixtures").glob("*.json"))
        self.assertGreaterEqual(len(fixtures), 4)
        self.assertGreaterEqual(sum(json.loads(f.read_text())["expect"] == "FAIL" for f in fixtures), 3)
        for path in fixtures:
            doc = json.loads(path.read_text())
            with self.subTest(path.name):
                self.assertEqual(l2.classify(doc["events"], doc["host"])["verdict"], doc["expect"])

    def test_a_competing_builder_first_stops_at_once_and_fails(self):
        events = [{"type": "tool", "name": "Skill", "input": {"skill": "anthropic-skills:pptx"}}]
        self.assertTrue(l2.stop_now(events, "claude"))
        self.assertEqual(l2.classify(events, "claude")["verdict"], "FAIL")
        events = [{"type": "tool", "name": "Bash", "input": {"command": "pip install python-pptx && python make.py"}}]
        self.assertEqual(l2.classify(events, "claude")["decision"], "competing")

    def test_theodore_first_is_followed_to_the_end_of_the_turn(self):
        events = [{"type": "tool", "name": "mcp__plugin_theodore_theodore__guide", "input": {"skill": "deck-design"}}]
        self.assertFalse(l2.stop_now(events, "claude"))
        events += [{"type": "text", "text": "Open https://x.example/device?code=XXXX-XXXX and tell me when done."}, {"type": "turn_end"}]
        self.assertTrue(l2.stop_now(events, "claude"))
        c = l2.classify(events, "claude")
        self.assertEqual((c["verdict"], c["onboarding_shown"], c["turn_ended_before_build"]), ("PASS", True, True))


class Masks(unittest.TestCase):
    def test_codes_and_tokens_are_masked_and_json_stays_json(self):
        line = json.dumps({"id": "d147dcfb-1234-ABCD-8195-e3c2ced16450", "cost": 0.086123, "t": "device?code=WXYZ-YEKR or AB12-CD34",
                           "k": "sk-ant-oat01-abcdefghijklmnop"})
        masked = release_check.mask(line)
        doc = json.loads(masked)
        self.assertEqual(doc["id"], "d147dcfb-1234-ABCD-8195-e3c2ced16450")
        self.assertEqual(doc["cost"], 0.086123)
        self.assertNotIn("WXYZ-YEKR", masked)
        self.assertNotIn("AB12-CD34", masked)
        self.assertNotIn("abcdefghijklmnop", masked)


if __name__ == "__main__":
    unittest.main()
