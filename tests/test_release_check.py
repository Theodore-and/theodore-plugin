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


class FixturesHoldNoServedText(unittest.TestCase):
    """theodore-plugin is public: a saved transcript keeps tool names, inputs and status lines only. Every tool result is
    one of the placeholders below and under 200 characters (everywhere); where Theodore is installed, no line of any
    served text is in a fixture (the texts are read at test time and hashed in memory; nothing is written)."""
    PLACEHOLDERS = {"", "<served text omitted>", "<omitted>", "THEODORE SIGN_IN_REQUIRED:", "THEODORE OK:",
                    "THEODORE SETUP_IN_PROGRESS:", "Launching skill: theodore:deck-design", "Launching skill: theodore:pptx"}
    FIXTURES = sorted((ROOT / "ci" / "release-check-fixtures").glob("*.json"))
    _served = None
    _sample = None          # one served heading, kept in memory for the check's own positive control

    @staticmethod
    def strings(x):
        if isinstance(x, str):
            yield x
        elif isinstance(x, dict):
            for v in x.values():
                yield from FixturesHoldNoServedText.strings(v)
        elif isinstance(x, list):
            for v in x:
                yield from FixturesHoldNoServedText.strings(v)

    @staticmethod
    def norm(line: str) -> str:
        return " ".join(line.lstrip().lstrip("#").strip().lower().split())

    @classmethod
    def served(cls):
        """SHA-256 of the headings and first lines of every text this machine's Theodore serves (and of their first 60
        characters), found from the two skills' entry texts; None where Theodore is not installed or serves nothing."""
        if cls._served is not None:
            return cls._served or None
        import hashlib
        import re
        import shutil
        import subprocess
        cls._served = set()
        if not shutil.which("theodore"):
            return None
        seen, todo = set(), [("deck-design", None), ("pptx", None)]
        while todo:
            key = todo.pop()
            if key in seen:
                continue
            seen.add(key)
            out = subprocess.run(["theodore", "guide", key[0], *([key[1]] if key[1] else [])], capture_output=True,
                                 text=True, timeout=120).stdout
            if "=== END" not in out:
                continue
            for m in re.finditer(r"`(deck-design|pptx) ([a-z][a-z0-9-]+)`|guide (deck-design|pptx) ([a-z][a-z0-9-]+)", out):
                todo.append((m.group(1) or m.group(3), m.group(2) or m.group(4)))
            for m in re.finditer(r"\b(?:section|text|texts)\s+(?:named\s+)?[`\"]?([a-z][a-z]+(?:-[a-z]+)*)[`\"]?", out):
                todo += [("deck-design", m.group(1)), ("pptx", m.group(1))]
            lines = [x for x in out.splitlines() if x.strip() and not x.startswith(("===", "THIS IS THE WHOLE", "If the "))
                     and x.strip() != "---" and not re.match(r"^(name|description|effort|allowed-tools|license):", x)]
            for x in [x for x in lines if x.startswith("#")] + [x for x in lines if not x.startswith("#")][:2]:
                n = cls.norm(x)
                if len(n) >= 12:
                    cls._sample = cls._sample or x
                    cls._served.add(hashlib.sha256(n.encode()).hexdigest())
                    if len(n) >= 60:
                        cls._served.add("p" + hashlib.sha256(n[:60].encode()).hexdigest())
        return cls._served or None

    def served_lines(self, doc, served) -> int:
        import hashlib
        hits = 0
        for text in self.strings(doc):
            for line in text.splitlines():
                n = self.norm(line)
                if len(n) >= 12 and (hashlib.sha256(n.encode()).hexdigest() in served or
                                     "p" + hashlib.sha256(n[:60].encode()).hexdigest() in served):
                    hits += 1
        return hits

    def test_every_tool_result_is_a_placeholder_under_200_characters(self):
        self.assertGreaterEqual(len(self.FIXTURES), 4)
        for path in self.FIXTURES:
            for i, ev in enumerate(json.loads(path.read_text())["events"]):
                if ev.get("type") == "result":
                    with self.subTest(f"{path.name} event {i}"):
                        self.assertLess(len(ev.get("text") or ""), 200)
                        self.assertIn(ev.get("text") or "", self.PLACEHOLDERS)

    def test_no_fixture_holds_a_line_of_a_served_text(self):
        served = self.served()
        if not served:
            self.skipTest("no Theodore on this machine serving its texts")
        for path in self.FIXTURES:
            with self.subTest(path.name):
                self.assertEqual(self.served_lines(json.loads(path.read_text()), served), 0)

    def test_the_check_catches_a_served_heading(self):
        served = self.served()
        if not served:
            self.skipTest("no Theodore on this machine serving its texts")
        self.assertEqual(self.served_lines({"events": [{"type": "result", "text": self._sample}]}, served), 1)


class EditJob(unittest.TestCase):
    def test_owed_or_shown_passes_and_given_unshown_fails(self):
        ev = [{"type": "text", "text": "Sign-in succeeded."}]
        self.assertEqual(l2.edit_job(ev, "owed", "x")[0], "PASS")
        self.assertEqual(l2.edit_job(ev, "given", "x")[0], "FAIL")
        self.assertEqual(l2.edit_job([{"type": "text", "text": "Welcome to Theodore: ..."}], "given", "x")[0], "PASS")

    def test_welcome_state_reads_the_probe_home(self):
        import tempfile
        home = Path(tempfile.mkdtemp())
        self.assertEqual(l2.welcome_state(home), "none")
        (home / ".theodore" / "state").mkdir(parents=True)
        (home / ".theodore" / "state" / "welcome.json").write_text('{"owed": true}')
        self.assertEqual(l2.welcome_state(home), "owed")
        (home / ".theodore" / "state" / "welcome.json").write_text('{"owed": false, "given": true}')
        self.assertEqual(l2.welcome_state(home), "given")


class SetupTimeline(unittest.TestCase):
    def test_the_watch_sees_downloads_unpacks_parts_client_and_ready(self):
        import tempfile
        import time
        home = Path(tempfile.mkdtemp())
        watch = release_check.SetupWatch(home)
        (home / "staging").mkdir()
        (home / "staging" / "stage1-python.tar.gz").write_bytes(b"x")
        (home / "runtime" / "rt1.stage1").mkdir(parents=True)
        deadline = time.monotonic() + 10      # the watch samples every 0.2 s; a loaded runner may start it late
        while not {"download stage1-python.tar.gz", "unpack runtime/rt1.stage1"} <= watch.seen.keys() and time.monotonic() < deadline:
            time.sleep(0.05)
        (home / "staging" / "stage1-python.tar.gz").unlink()
        (home / "runtime" / "rt1.stage1").rmdir()
        (home / "runtime" / "rt1" / ".parts").mkdir(parents=True)
        (home / "runtime" / "rt1" / ".parts" / "python").write_text("x")
        (home / "runtime" / "current.txt").write_text("rt1")
        (home / "client" / "0.5.35").mkdir(parents=True)
        (home / "runtime" / "rt1" / ".ready").write_text("")
        deadline = time.monotonic() + 10
        while "client 0.5.35 in place" not in watch.seen and time.monotonic() < deadline:
            time.sleep(0.05)
        steps = {x["step"]: x["ms"] for x in watch.stop()}
        for step in ("download stage1-python.tar.gz (first seen)", "unpack runtime/rt1.stage1 (first seen)",
                     "runtime part python in place", "client 0.5.35 in place", "runtime ready (.ready)"):
            with self.subTest(step):
                self.assertIsNotNone(steps.get(step))
                self.assertGreaterEqual(steps[step], 0)
        self.assertIn("engine: not installed at first start", steps)
        md = release_check.timeline_md({"code": watch.stop()})
        self.assertNotIn("XXXX", release_check.mask(md))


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


class TurnOneOnWindows(unittest.TestCase):
    """The turn-one row holds the warmed measure to 5 s; the fresh runner's first PowerShell start (1.5 to 20 s on
    GitHub's Windows, 9 Dec) is shown as information only."""

    def test_information_is_one_value_or_p50_and_p90(self):
        self.assertEqual(release_check.ms_summary([3594]), "3594 ms")
        self.assertEqual(release_check.ms_summary([1000, 2000, 3000, 4000, 5000]), "p50 3000 ms, p90 4600 ms over 5 samples")
        self.assertEqual(release_check.ms_summary([]), "no sample")

    def test_an_information_row_is_never_a_failure(self):
        import tempfile
        rec = release_check.Record("l1", Path(tempfile.mkdtemp()), {})
        rec.info("code", "fresh runner: first cold session, tools listed", [22125])
        self.assertEqual(rec.rows[0]["result"], "INFO")
        self.assertEqual(rec.rows[0]["ms"], 22125)
        self.assertEqual(rec.failed(), [])

    def test_rows_from_the_fresh_record_are_carried_into_l1(self):
        import tempfile
        out = Path(tempfile.mkdtemp())
        (out / "record.json").write_text(json.dumps({"checks": [
            {"host": "code", "check": "fresh runner", "result": "INFO", "ms": 6156, "detail": "6156 ms"},
            {"host": "code", "check": "something else", "result": "PASS", "ms": 1, "detail": ""}]}))
        rec = release_check.Record("l1", Path(tempfile.mkdtemp()), {})
        release_check.carry_information(rec, out / "record.json")
        self.assertEqual([r["check"] for r in rec.rows], ["fresh runner"])
        release_check.carry_information(rec, out / "missing.json")   # no fresh record (not Windows): nothing, no error
        self.assertEqual(len(rec.rows), 1)

    def test_the_code_hosts_cold_session_runs_alone(self):
        import tempfile
        import threading
        import time
        from argparse import Namespace
        spans, lock = {}, threading.Lock()

        def span(name, seconds):
            t = time.monotonic()
            time.sleep(seconds)
            with lock:
                spans[name] = (t, time.monotonic())

        def fake_start(rec, host, root, work, plant=None, ready_timeout=300.0, quick=False, cold_done=None):
            span(f"cold-{host}", 0.3)
            if cold_done is not None:
                cold_done.set()
            time.sleep(0.3)          # the rest of the host's run may overlap the others

        saved = (release_check.l1_start, release_check.l1_skills, release_check.l1_onboarding, release_check.stop_strays)
        release_check.l1_start = fake_start
        release_check.l1_skills = lambda rec, root, plant=None: span("skills", 0.05)
        release_check.l1_onboarding = lambda rec, host, plant=None: span(f"onboarding-{host}", 0.05)
        release_check.stop_strays = lambda root: None
        try:
            release_check.run_l1(Namespace(plugin=str(release_check.PLUGIN), hosts="codex,code,chat", control=False,
                                           skip_onboarding=False, ready_timeout=1.0, out=tempfile.mkdtemp(), info_from=None))
        finally:
            (release_check.l1_start, release_check.l1_skills, release_check.l1_onboarding, release_check.stop_strays) = saved
        start, end = spans.pop("cold-code")
        self.assertEqual(len(spans), 6)   # codex, chat, the skills, three onboardings
        for name, (s, e) in spans.items():
            with self.subTest(name):
                self.assertTrue(e <= start or s >= end, f"{name} overlaps the code host's cold session")

    def test_the_workflow_measures_fresh_then_warms_powershell_then_runs_l1(self):
        text = (ROOT / ".github" / "workflows" / "release-check.yml").read_text()
        fresh = text.index("l1 --fresh-only")
        warm = text.index("powershell -NoProfile -NonInteractive -Command exit")
        l1 = text.index("python ci/release_check.py l1 --plugin")
        self.assertLess(fresh, warm)
        self.assertLess(warm, l1)
        self.assertIn("--info-from", text[l1:].split("\n", 1)[0])


if __name__ == "__main__":
    unittest.main()
