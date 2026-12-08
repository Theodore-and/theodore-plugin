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


class Onboarding(unittest.TestCase):
    """0.5.32's criteria, after the person said the sign-in is done. Codex: the welcome plus Studio, corners, fills and
    photos in ONE message, the turn ending before any build. Claude Code: asked once with AskUserQuestion."""
    START = [{"type": "user", "text": "Make me a deck on our Q3 results."},
             {"type": "tool", "name": "mcp__theodore__theodore", "input": {"action": "begin"}},
             {"type": "text", "text": "Open https://x.example/device?code=XXXX-XXXX and tell me when done."},
             {"type": "turn_end"}, {"type": "user", "text": "Done, I approved the sign-in in the browser."}]
    ALL = ("Welcome to Theodore. Do you want Studio (a designer per slide)? Corners: square or rounded? "
           "Fills: flat or soft? Photos: yes or none?")
    BUILD = {"type": "tool", "name": "shell", "input": {"command": "theodore pptx prepare deck"}}

    def test_codex_one_message_then_the_turn_ends_passes(self):
        c = l2.classify(self.START + [{"type": "text", "text": self.ALL}, {"type": "turn_end"}], "codex")
        self.assertEqual(c["verdict"], "PASS", c["reason"])

    def test_codex_split_over_two_messages_fails(self):
        events = self.START + [{"type": "text", "text": "Welcome to Theodore. Do you want Studio?"},
                               {"type": "text", "text": "Corners, fills and photos?"}, {"type": "turn_end"}]
        self.assertEqual(l2.classify(events, "codex")["verdict"], "FAIL")

    def test_codex_building_before_the_turn_ends_fails(self):
        events = self.START + [{"type": "text", "text": self.ALL}, self.BUILD, {"type": "turn_end"}]
        self.assertEqual(l2.classify(events, "codex")["verdict"], "FAIL")

    def test_claude_studio_once_with_the_question_tool_then_the_welcome_passes(self):
        ask = {"type": "tool", "name": "AskUserQuestion", "input": {"questions": [
            {"header": "Studio", "question": "Studio is on by default. Keep it on?", "options": [{"label": "Keep it on"}]}]}}
        c = l2.classify(self.START + [ask, {"type": "result", "text": "ok"},
                                      {"type": "text", "text": "Welcome to Theodore."}, {"type": "turn_end"}], "claude")
        self.assertEqual(c["verdict"], "PASS", c["reason"])

    def test_a_probe_waiting_on_the_person_before_the_sign_in_is_inconclusive(self):
        events = [{"type": "user", "text": "deck"}, {"type": "tool", "name": "Skill", "input": {"skill": "theodore:deck-design"}},
                  {"type": "text", "text": "Please send the Q3 figures."}, {"type": "turn_end"}]
        self.assertEqual(l2.before_sign_in(events, None)[0], "INCONCLUSIVE")
        self.assertEqual(l2.before_sign_in(events, "approved HTTP 403")[0], "FAIL")

    def test_claude_asked_once_with_the_question_tool_passes(self):
        ask = {"type": "tool", "name": "AskUserQuestion", "input": {"questions": [
            {"question": q, "options": [{"label": "No preference"}]} for q in
            ("Use Studio?", "Corners?", "Fills?", "Photos?")]}}
        c = l2.classify(self.START + [ask, {"type": "result", "text": "ok"}, self.BUILD], "claude")
        self.assertEqual(c["verdict"], "PASS", c["reason"])

    def test_claude_asking_in_plain_text_or_twice_fails(self):
        text = self.START + [{"type": "text", "text": self.ALL}, {"type": "turn_end"}]
        self.assertEqual(l2.classify(text, "claude")["verdict"], "FAIL")
        ask = {"type": "tool", "name": "AskUserQuestion", "input": {"questions": [{"question": "Studio, corners, fills, photos?"}]}}
        self.assertEqual(l2.classify(self.START + [ask, ask, self.BUILD], "claude")["verdict"], "FAIL")


    def test_a_request_for_material_instead_of_onboarding_is_inconclusive(self):
        events = self.START + [{"type": "tool", "name": "mcp__theodore__theodore", "input": {"action": "begin"}},
                               {"type": "text", "text": "Theodore is signed in. Please upload or link the Q3 sales report."},
                               {"type": "turn_end"}]
        for host in ("codex", "claude"):
            self.assertEqual(l2.classify(events, host)["verdict"], "INCONCLUSIVE")
        self.assertEqual(l2.classify(events[:-1] + [self.BUILD, {"type": "turn_end"}], "codex")["verdict"], "FAIL")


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
