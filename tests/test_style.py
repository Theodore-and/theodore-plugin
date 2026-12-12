"""Lane onboarding (6 Dec 2026): the person's style, asked once at the first deck and kept as one soft preference note."""

from __future__ import annotations

import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # also when run as tests.<module> (Windows' groups)
from support import ClientCase

ASSISTANT = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "s-loaded"}
CODEX = {"CODEX_THREAD_ID": "t-1"}
NOTICE = re.compile(r"^THEODORE NOTICE: before you plan this deck, run .+ style and follow its answer", re.MULTILINE)


class Style(ClientCase):
    def setUp(self):
        super().setUp()
        self.ready()

    def notes(self) -> list[str]:
        return [p["text"] for p in self.api.preferences]

    def test_a_first_welcome_asks_the_style_once_at_the_first_deck(self):
        self.assertStatus(self.client("welcome", env=ASSISTANT), "OK", 0)
        self.assertTrue(self.state("state/style.json")["pending"])
        self.assertRegex(self.client("skill", "deck-design", env=ASSISTANT).stdout, NOTICE)
        self.assertRegex(self.client("guide", "deck-design", env=ASSISTANT).stdout, NOTICE)
        self.assertNotRegex(self.client("guide", "deck-design", "--role", "slide", env=ASSISTANT).stdout, NOTICE,
                            "a slide's designer never asks the person anything")
        self.assertNotRegex(self.client("skill", "pptx", env=ASSISTANT).stdout, NOTICE)

        _f, nxt, _t = self.assertStatus(self.client("style", env=ASSISTANT), "OK", 0)
        self.assertIn("AskUserQuestion", nxt)
        for key in ("corners", "fills", "pictures"):
            self.assertIn('"theodore-style-<key>"', nxt)
            self.assertIn(key, nxt)
        self.assertNotIn("![", nxt, "in Claude Code the plugin draws the pictures above the question")
        self.assertIn('"No preference"', nxt)
        self.assertIn("Do not comment on or repeat what they chose", nxt)
        # asked once: left unanswered, it is not asked again
        self.assertNotRegex(self.client("skill", "deck-design", env=ASSISTANT).stdout, NOTICE)
        self.assertFalse(self.state("state/style.json")["pending"])

    def test_codex_shows_the_pictures_in_its_reply(self):
        _f, nxt, _t = self.assertStatus(self.client("style", env=CODEX), "OK", 0)
        pictures = re.findall(r"!\[[^\]]+\]\(([^)]+)\)", nxt)
        self.assertEqual(len(pictures), 6, nxt)
        for path in pictures:
            self.assertTrue(path.startswith("/") or re.match(r"^[A-Za-z]:/", path), path)
            self.assertRegex(path, r"/style/(corners-(soft|sharp)|fills-(gradient|flat)|pictures-(film|none))\.jpg$")
        self.assertNotIn("AskUserQuestion", nxt)

    def test_people_already_using_theodore_are_never_asked(self):
        self.assertNotRegex(self.client("skill", "deck-design", env=ASSISTANT).stdout, NOTICE)
        self.assertNotRegex(self.client("guide", "deck-design", env=ASSISTANT).stdout, NOTICE)

    def test_the_answer_is_one_soft_note_of_what_is_liked_less(self):
        self.assertStatus(self.client("prefs", "add", "Use British spelling"), "OK", 0)
        _f, nxt, _t = self.assertStatus(self.client("style", "save", "sharp", "flat", "any", env=ASSISTANT), "OK", 0)
        self.assertIn("do not comment on or repeat the style chosen", nxt)
        self.assertEqual(self.notes(), ["Use British spelling",
                                        "User tends to like slightly less rounded corners and gradients than usual: a mild "
                                        "lean, never a rule. Use them a little less often or more lightly, still wherever a "
                                        "slide gains from them."])
        self.assertStatus(self.client("style", "save", "pictures=none", "corners=soft", env=ASSISTANT), "OK", 0)
        self.assertEqual(self.notes()[1:], ["User tends to like slightly less square corners and photo panels under an "
                                            "overlay than usual: a mild lean, never a rule. Use them a little less often or "
                                            "more lightly, still wherever a slide gains from them."])
        # a liking saves nothing: the library already uses gradients and photos plenty
        self.assertStatus(self.client("style", "save", "any", "gradient", "film", env=ASSISTANT), "OK", 0)
        self.assertEqual(self.notes(), ["Use British spelling"])
        self.assertTrue(self.state("state/style.json")["asked"])
        for note in self.notes():
            self.assertNotRegex(note.lower(), r"\b(always|never use|avoid|do not|don't|must)\b")

    def test_a_note_saved_elsewhere_means_nothing_to_ask(self):
        self.assertStatus(self.client("welcome", env=ASSISTANT), "OK", 0)
        self.assertStatus(self.client("prefs", "add", "User tends to like slightly less gradients than usual."), "OK", 0)
        first, _n, _t = self.assertStatus(self.client("style", env=ASSISTANT), "OK", 0)
        self.assertIn("already has its style note", first)
        self.assertNotRegex(self.client("skill", "deck-design", env=ASSISTANT).stdout, NOTICE)

    def test_a_wrong_value_is_a_usage_status(self):
        self.assertStatus(self.client("style", "save", "round"), "USAGE", 64)
        self.assertStatus(self.client("style", "save", "corners=gradient"), "USAGE", 64)
        self.assertStatus(self.client("style", "again"), "USAGE", 64)
        self.assertEqual(self.api.preferences, [])

    def test_the_pictures_ship_with_the_client(self):
        _f, nxt, _t = self.assertStatus(self.client("style", env=CODEX), "OK", 0)
        for path in re.findall(r"!\[[^\]]+\]\(([^)]+)\)", nxt):
            data = open(path, "rb").read()
            self.assertEqual(data[:3], b"\xff\xd8\xff", path)
            self.assertLess(len(data), 200_000, path)

if __name__ == "__main__":
    unittest.main()
