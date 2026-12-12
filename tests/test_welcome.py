"""Lane ONBOARD: the welcome the installers end with, and `theodore studio [on|off]`."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unittest

import os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # also when run as tests.<module> (Windows' groups)
import support
from support import ClientCase, status_lines

# Nothing a user is told describes how Theodore works, says "skills" or shouts.
MECHANISM = re.compile(r"designer|agent|\blead\b|parallel|sub-?agent|skills|!", re.IGNORECASE)
# The design session's check (2026-11-18): Studio is not reliably slower for a whole deck, and "lighter" reads as fewer
# slides: no claim about time, speed or size in any Studio text.
NO_TIME_CLAIM = re.compile(r"longer|faster|lighter|quick|slow", re.IGNORECASE)


class Studio(ClientCase):
    def setUp(self):
        super().setUp()
        self.sign_in()

    def test_reads_turns_off_and_on_for_the_account(self):
        _f, nxt, tell = self.assertStatus(self.client("studio"), "OK", 0)
        self.assertIn("Studio is on: each slide gets a deeper design pass, which uses more of your AI plan.", tell)
        self.assertIn("studio off changes it only if the user asks", nxt)
        self.assertEqual(self.api.studio_puts, [])

        _f, _n, tell = self.assertStatus(self.client("studio", "off"), "OK", 0)
        self.assertEqual(self.api.studio_puts, [{"studio_enabled": False}])
        self.assertEqual(tell, "TELL THE USER: Studio is off for your account: from your next deck, slides get a simpler design pass that uses less of your AI plan. "
                               "Say if you want it on again.")
        _f, _n, tell = self.assertStatus(self.client("studio"), "OK", 0)
        self.assertIn("Studio is off: slides get a simpler design pass that uses less of your AI plan.", tell)

        self.assertStatus(self.client("studio", "off"), "OK", 0)          # already off: nothing sent
        self.assertEqual(len(self.api.studio_puts), 1)
        _f, _n, tell = self.assertStatus(self.client("studio", "on"), "OK", 0)
        self.assertEqual(self.api.studio_puts[-1], {"studio_enabled": True})
        self.assertEqual(tell, "TELL THE USER: Studio is on again for your account: from your next deck, each slide gets a deeper "
                               "design pass, which uses more of your AI plan.")
        for out in (self.client("studio").stdout, self.client("studio", "off").stdout):
            self.assertNotRegex(status_lines(out)[2], MECHANISM)
            self.assertNotRegex(status_lines(out)[2], NO_TIME_CLAIM)

    def test_a_plan_without_studio_changes_nothing(self):
        self.api.studio = {"studio_enabled": True, "included": False, "available": True}
        _f, _n, tell = self.assertStatus(self.client("studio", "off"), "OK", 0)
        self.assertIn("Studio is not part of your Theodore plan, so it is off.", tell)
        self.assertEqual(self.api.studio_puts, [])

    def test_a_wrong_word_and_a_server_before_the_route(self):
        self.assertStatus(self.client("studio", "maybe"), "USAGE", 64)
        self.api.studio = None
        result = self.client("studio", "off")
        self.assertNotIn("Traceback", result.stdout + result.stderr)
        self.assertEqual(self.api.studio_puts, [])


# The words every ready says (lane L3): the welcome's opening, Studio's state, the asset packs' state.
WELCOME = ("Welcome to Theodore: it is set up and signed in on this computer, and from now on I build your presentations "
           "with it, as PowerPoint files.")
STUDIO_ON = "Studio is on: each slide gets a deeper design pass, which uses more of your AI plan."
STUDIO_OFF = "Studio is off: slides get a simpler design pass that uses less of your AI plan."
STUDIO_ASK = ('NEXT: unless you already asked it in this conversation, first ask the user one question with your question '
              'tool where you have one (else one short message): header "Studio", question "Studio is on by default. Keep it on?"')
PACKS_READY = "Its icon, flag, map and background libraries are ready."
# An assistant runs the installer (Claude Code sets these for the commands it runs); a person's terminal has neither.
ASSISTANT = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "s-loaded"}


class Welcome(ClientCase):
    def setUp(self):
        super().setUp()
        self.ready()
        # the assistant's session already loaded Theodore (Claude Code 2.1.330 picks a new plugin up mid-session)
        (self.box.home / "state").mkdir(parents=True, exist_ok=True)
        (self.box.home / "state" / "sessions.json").write_text(json.dumps(
            {"sessions": {"s-loaded": {"at": 4102444800, "loaded": {"pptx": {"version": "1.0.0", "at": 4102444800}}}}}))

    def welcome(self, *args, env=ASSISTANT):
        return self.client("welcome", *args, env=env)

    def test_states_studio_and_the_packs_in_five_short_lines_and_asks_nothing(self):
        _f, nxt, tell = self.assertStatus(self.welcome(), "OK", 0)
        text = tell.removeprefix("TELL THE USER: ")
        self.assertTrue(text.startswith(WELCOME), text)
        self.assertNotIn("Studio", text, "Studio is the person's own answer to one question, not a sentence (Carl, 6 Dec)")
        self.assertIn(PACKS_READY, text)
        self.assertNotIn("?", text, "the welcome itself asks nothing")
        self.assertTrue(text.endswith("To use it in this session, type /reload-plugins first: it loads Theodore here."),
                        "Claude Code: the first deck in the same session, once /reload-plugins has loaded the plugin")
        self.assertNotIn("quit the app", text, "the app's chats only when the user asks")
        self.assertNotRegex(text, MECHANISM)
        self.assertNotRegex(text, NO_TIME_CLAIM)
        self.assertLessEqual(len(text), 600)
        self.assertIn("at most five short lines", nxt)
        self.assertTrue(nxt.startswith(STUDIO_ASK), nxt)
        self.assertIn('if they choose to turn it off, run', nxt)
        self.assertIn("studio off. Then give the user this welcome now", nxt)
        self.assertTrue(self.state("state/style.json")["pending"], "a first welcome leaves the style to the first deck")
        self.assertTrue(nxt.endswith(". This welcome is your whole closing message: say nothing about permissions, settings or "
                                     "uninstalling unless the user asks."), nxt)
        _f, again, _t = self.assertStatus(self.welcome(), "OK", 0)       # set up again: the question is asked again
        self.assertTrue(again.startswith(STUDIO_ASK), again)

    def test_studio_off_not_in_the_plan_or_not_readable(self):
        for answer, said in (({"studio_enabled": False, "included": True, "available": True}, None),
                             ({"studio_enabled": True, "included": False, "available": True},
                              "Studio, a deeper design pass for each slide, is not part of your Theodore plan."),
                             ({"studio_enabled": True, "included": True, "available": False}, None),
                             (None, None)):
            self.api.studio = answer
            _f, nxt, tell = self.assertStatus(self.welcome(), "OK", 0)
            if said:
                self.assertIn(said, tell, answer)
            else:
                self.assertNotIn("Studio", tell, answer)
            asked = bool(answer and answer["included"] and answer["available"])
            self.assertEqual(" studio o" in nxt, asked, (answer, nxt))
            if asked and not answer["studio_enabled"]:
                self.assertIn('question "Studio is off for your account. Turn it on?"', nxt)
                self.assertIn("studio on. Then give", nxt)
            self.assertIn(PACKS_READY, tell)

    def test_packs_still_downloading_say_about_how_much_is_left(self):
        import subprocess
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], stdin=subprocess.DEVNULL)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        (self.box.home / "state" / "jobs" / "packs.json").write_text(json.dumps({"pid": proc.pid, "phase": "packs"}))
        packs = json.loads((self.box.home / "packs" / "state.json").read_text())
        packs["maps"].update(status="downloading", percent=50)
        (self.box.home / "packs" / "state.json").write_text(json.dumps(packs))
        update = self.state("state/update.json")
        update["published_pack_sizes"] = {"icons": 30_000_000, "flags": 10_000_000, "maps": 40_000_000, "backgrounds": 15_000_000}
        (self.box.home / "state" / "update.json").write_text(json.dumps(update))
        _f, _n, tell = self.assertStatus(self.welcome(), "OK", 0)
        self.assertIn("Its icon, flag, map and background libraries are finishing their download by themselves (about 20 MB "
                      "left); a deck can start meanwhile.", tell)

    def test_run_by_a_person_it_ends_in_plain_words_and_the_assistant_gives_the_welcome_later(self):
        result = self.welcome(env={})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("THEODORE ", result.stdout, "no block written for an assistant")
        self.assertNotIn("NEXT:", result.stdout)
        self.assertEqual(result.stdout.splitlines(), ["Theodore is set up and signed in on this computer.", STUDIO_ON, PACKS_READY,
                                                      "Go back to your assistant (Claude or Codex) and ask for your presentation there."])
        self.assertTrue(self.state("state/welcome.json")["owed"])
        # the person goes back to Claude and asks "now is it installed?": Theodore's check gives the welcome, once
        first, nxt, tell = self.assertStatus(self.client("doctor", env=ASSISTANT), "OK", 0)
        self.assertIn("Set-up is finished.", first)
        self.assertTrue(tell.startswith("TELL THE USER: " + WELCOME), tell)
        self.assertTrue(nxt.startswith(STUDIO_ASK), nxt)
        self.assertFalse(self.state("state/welcome.json")["owed"])
        _f, _n, tell = self.assertStatus(self.client("status", env=ASSISTANT), "OK", 0)
        self.assertEqual(tell, f"TELL THE USER: Theodore is ready. {STUDIO_ON} {PACKS_READY}")

    def test_owed_to_an_assistant_that_never_checked_it_heads_its_first_instructions(self):
        self.assertEqual(self.welcome(env={}).returncode, 0)
        body = self.client("skill", "pptx", env=ASSISTANT).stdout
        self.assertTrue(body.startswith(f"THEODORE NOTICE: Theodore is set up and signed in on this computer. "
                                        f"{PACKS_READY} Tell the user once, in one or two lines; it does not stop this task. "
                                        "Then, unless you already asked it in this conversation, ask the user one question "
                                        'with your question tool where you have one (else one short message): header "Studio", '
                                        'question "Studio is on by default. Keep it on?"'), body[:600])
        self.assertNotIn(STUDIO_ON, body.split("\n", 1)[0], "asked, not stated")
        self.assertFalse(self.state("state/welcome.json")["owed"])
        self.assertTrue(self.state("state/style.json").get("pending"), "the owed welcome is a first welcome: style asked once")
        self.assertNotIn("THEODORE NOTICE: Theodore is set up", self.client("skill", "pptx", env=ASSISTANT).stdout, "once")

    def test_an_owed_welcome_asks_studio_then_the_first_deck_asks_the_style(self):
        self.assertEqual(self.welcome(env={}).returncode, 0)
        lines = self.client("skill", "deck-design", env=ASSISTANT).stdout.splitlines()
        notices = [line for line in lines if line.startswith("THEODORE NOTICE:")]
        self.assertEqual(len(notices), 2, notices)
        self.assertIn('"Studio is on by default. Keep it on?"', notices[0])
        self.assertIn(" style and follow its answer", notices[1])

    def test_codex_needs_a_new_session_and_runs_nothing_else(self):
        _f, nxt, tell = self.assertStatus(self.welcome(env={"CODEX_THREAD_ID": "t-1"}), "OK", 0)
        self.assertIn("Start a new session, then ask for your first deck.", tell)
        self.assertIn("Apart from that, run no Theodore command in this session", nxt)
        self.assertIn("ask them to start a new session first", nxt)

    def test_claude_code_keeps_the_first_deck_in_the_same_session_after_reload_plugins(self):
        """Lane L3 (25 Nov): the conversation that installed Theodore has neither its plugin nor its instructions line
        (Claude Code loads them when a conversation starts); there the first deck ran without Studio's designers, and
        in default mode every command asked, so the welcome sent the first deck to a new session, and a person who asked
        for it in the same session was refused (mac-rehearse, 4 Dec). Claude Code's /reload-plugins, typed by the
        person, loads the plugin into that conversation: the welcome names it, and the deck stays there. Whatever the
        installer's own `guide pptx` recorded for the session."""
        for sid in ("s-new", "s-loaded"):
            _f, nxt, tell = self.assertStatus(self.welcome(env={"CLAUDE_CODE_SESSION_ID": sid}), "OK", 0)
            self.assertIn("To use it in this session, type /reload-plugins first: it loads Theodore here.", tell, sid)
            self.assertNotIn("new session, then", tell, sid)
            self.assertIn("If they ask for a deck in this conversation before Theodore's skills are listed in it, ask them "
                          "to type /reload-plugins first, then make the deck here with Theodore's skills", nxt, sid)
            self.assertNotIn("ask them to start a new session first", nxt, sid)
            self.assertNotIn("run no Theodore command", nxt, "Studio on or off still runs here")

    def test_claude_code_gets_the_welcome_while_the_download_is_running(self):
        _f, nxt, tell = self.assertStatus(self.welcome("--downloading"), "OK", 0)
        self.assertTrue(tell.startswith("TELL THE USER: " + WELCOME), tell)
        self.assertIn("A last download finishes by itself", tell)
        self.assertIn("/reload-plugins", tell)
        self.assertNotIn("status --wait", nxt)
        state = self.state("state/welcome.json")
        self.assertFalse(state["owed"])
        self.assertTrue(state["given"])

    def test_run_by_a_person_while_it_downloads(self):
        result = self.welcome("--downloading", env={})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.splitlines()[0],
                         "Theodore is installed on this computer and finishes a download by itself in the next few minutes.")
        self.assertNotIn("THEODORE ", result.stdout)
        self.assertTrue(self.state("state/welcome.json")["owed"])

    def test_a_status_with_no_welcome_owed_answers_as_before(self):
        _f, _n, tell = self.assertStatus(self.client("status"), "OK", 0)
        self.assertEqual(tell, f"TELL THE USER: Theodore is ready. {STUDIO_ON} {PACKS_READY}")
        self.assertStatus(self.welcome(), "OK", 0)                                   # the ready form leaves nothing owed
        self.assertFalse(self.state("state/welcome.json")["owed"])

    def test_in_codex_still_downloading_the_installer_gives_it_at_once(self):
        _f, nxt, tell = self.assertStatus(self.welcome("--downloading", env={"CODEX_THREAD_ID": "t-1"}), "OK", 0)
        self.assertIn("A last download finishes by itself in the next few minutes. Start a new session, then ask for your first deck.", tell)
        self.assertNotIn("status --wait", nxt)
        self.assertFalse(self.state("state/welcome.json")["owed"])


class WelcomeAfterSignInByLink(ClientCase):
    """A set-up whose one-time code was old or missing ends with a sign-in link instead of the welcome; the sign-in that
    link completes gives it, once per computer, by the installer's rules."""

    def setUp(self):
        super().setUp()
        self.ready()
        self.assertStatus(self.client("logout"), "OK", 0)        # signed out, as a set-up that ended with the link
        (self.box.home / "state" / "welcome.json").unlink(missing_ok=True)

    def sign_in_by_link(self, env=None):
        self.assertStatus(self.client("login", "--start"), "SIGN_IN_REQUIRED", 65)
        self.api.approve_device()
        result = self.client("login", "--finish", "--wait", "5", env=env)
        self.wait_sign_in_check()
        return result

    def wait_sign_in_check(self, timeout: float = 60.0):
        """The sign-in's detached refresh (sign-in-check, 0.5.10) ends before the test goes on: in CI of 0.5.10 it ran
        beside the test's logout. Only that job: a set-up job these tests start is asserted on while it runs."""
        record = self.box.home / "state" / "jobs" / "sign-in-check.json"
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and record.exists():
            try:
                state = json.loads(record.read_text())
            except (OSError, ValueError):
                time.sleep(0.05)
                continue
            if state.get("done") or state.get("failed") or not support._alive(int(state.get("pid") or 0)):
                return
            time.sleep(0.05)

    def setup_job_running(self):
        """The setup job still fetching the engine: its record names a live process."""
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], stdin=subprocess.DEVNULL)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        jobs = self.box.home / "state" / "jobs"
        jobs.mkdir(parents=True, exist_ok=True)
        (jobs / "setup.json").write_text(json.dumps({"pid": proc.pid, "phase": "engine", "percent": 40}))
        return jobs / "setup.json"

    def test_the_first_sign_in_by_link_gives_the_welcome(self):
        setup_record = (self.box.home / "state" / "jobs" / "setup.json").read_text()
        first, nxt, tell = self.assertStatus(self.sign_in_by_link(), "OK", 0)
        self.assertEqual((self.box.home / "state" / "jobs" / "setup.json").read_text(), setup_record,
                         "the engine is installed: no set-up job is started")
        self.assertIn("this computer is signed in to Theodore", first)
        self.assertTrue(tell.startswith("TELL THE USER: " + WELCOME), tell)
        self.assertNotIn("Studio", tell)
        self.assertNotIn("A last download", tell)
        self.assertTrue(nxt.startswith(STUDIO_ASK), nxt)
        self.assertIn("Then give the user this welcome now, in this conversation, in at most five short lines", nxt)
        self.assertTrue(nxt.endswith("This welcome is your whole closing message: say nothing about permissions, settings or "
                                     "uninstalling unless the user asks."), nxt)
        state = self.state("state/welcome.json")
        self.assertTrue(state["given"])
        self.assertFalse(state["owed"])

    def test_with_a_download_running_it_is_owed_and_the_first_status_that_says_ok_gives_it(self):
        job = self.setup_job_running()
        # Exit 0: the sign-in succeeded and the download goes on by itself; a host marks any other exit as a failed
        # command (a Windows install in the Claude app's Code tab, 8 Dec 2026). The status line still sends it to wait.
        _f, nxt, tell = self.assertStatus(self.sign_in_by_link(), "SETUP_IN_PROGRESS", 0)
        self.assertEqual(tell, "TELL THE USER: Theodore is installed and is finishing a download in the background; this "
                               "takes a few minutes.")
        self.assertIn("status --wait 100", nxt)
        self.assertNotIn("Welcome", tell + nxt)
        self.assertTrue(self.state("state/welcome.json")["owed"])

        job.write_text(json.dumps({"pid": 0, "phase": "done", "percent": 100, "done": True}))
        first, nxt, tell = self.assertStatus(self.client("status", "--wait", "5"), "OK", 0)
        self.assertIn("Set-up is finished.", first)
        self.assertTrue(tell.startswith("TELL THE USER: " + WELCOME), tell)
        self.assertNotIn("A last download", tell)
        self.assertTrue(nxt.startswith(STUDIO_ASK), nxt)
        state = self.state("state/welcome.json")
        self.assertTrue(state["given"])
        self.assertFalse(state["owed"])
        _f, _n, tell = self.assertStatus(self.client("status"), "OK", 0)
        self.assertEqual(tell, f"TELL THE USER: Theodore is ready. {STUDIO_ON} {PACKS_READY}")

    def test_with_no_engine_the_sign_in_starts_the_set_up_job_and_leaves_the_welcome_owed(self):
        """Staging run of 0.4.8: after a sign-in by link the engine was not installed and nothing was fetching it."""
        shutil.rmtree(self.box.home / "engines")
        _f, nxt, tell = self.assertStatus(self.sign_in_by_link(), "SETUP_IN_PROGRESS", 0)
        self.assertIn("status --wait 100", nxt)
        self.assertNotIn("Welcome", tell + nxt)
        self.assertTrue(self.state("state/welcome.json")["owed"])
        # a set-up job was started: its record is there (none before the sign-in), finished or not (on a fast runner it
        # can be done already: "not done" failed there, 7 Dec 2026, and passed with no job at all)
        self.assertTrue((self.box.home / "state" / "jobs" / "setup.json").exists(), "a new set-up job was started")
        self.box.wait_jobs()
        first, nxt, tell = self.assertStatus(self.client("status", "--wait", "5"), "OK", 0)
        self.assertIn(f"engine {self.ENGINE_VERSION}", first)
        self.assertTrue(tell.startswith("TELL THE USER: " + WELCOME), tell)
        self.assertTrue(self.state("state/welcome.json")["given"])

    def test_with_no_engine_in_codex_the_job_starts_and_the_welcome_comes_at_once(self):
        shutil.rmtree(self.box.home / "engines")
        _f, nxt, tell = self.assertStatus(self.sign_in_by_link(env={"CODEX_THREAD_ID": "t-1"}), "OK", 0)
        self.assertIn("A last download finishes by itself in the next few minutes.", tell)
        self.assertNotIn("status --wait", nxt)
        # a set-up job was started: its record is there (none before the sign-in), finished or not (on a fast runner it
        # can be done already: "not done" failed there, 7 Dec 2026, and passed with no job at all)
        self.assertTrue((self.box.home / "state" / "jobs" / "setup.json").exists(), "a new set-up job was started")
        self.box.wait_jobs()

    def test_when_the_set_up_job_cannot_start_the_sign_in_still_gives_the_welcome(self):
        shutil.rmtree(self.box.home / "engines")
        jobs = self.box.home / "state" / "jobs"
        jobs.chmod(0o500)                       # no job record can be written
        self.addCleanup(jobs.chmod, 0o700)
        first, nxt, tell = self.assertStatus(self.sign_in_by_link(), "OK", 0)
        self.assertIn("this computer is signed in to Theodore", first)
        self.assertTrue(tell.startswith("TELL THE USER: " + WELCOME), tell)
        self.assertNotIn("A last download", tell)
        self.assertTrue(self.state("state/welcome.json")["given"])
        self.assertIn("welcome: the set-up job did not start", (self.box.home / "logs" / "client.log").read_text())

    def test_a_second_sign_in_gives_no_welcome(self):
        self.assertStatus(self.sign_in_by_link(), "OK", 0)
        self.assertStatus(self.client("logout"), "OK", 0)
        shutil.rmtree(self.box.home / "engines")
        setup_record = (self.box.home / "state" / "jobs" / "setup.json").read_text()
        _f, nxt, tell = self.assertStatus(self.sign_in_by_link(), "OK", 0)
        self.assertEqual((self.box.home / "state" / "jobs" / "setup.json").read_text(), setup_record, "nothing is started")
        self.assertEqual(tell, "TELL THE USER: Theodore is signed in on this computer.")
        self.assertEqual(nxt, "NEXT: run the command you were running before the sign-in.")

    def test_in_codex_with_a_download_running_it_is_given_at_once(self):
        self.setup_job_running()
        _f, nxt, tell = self.assertStatus(self.sign_in_by_link(env={"CODEX_THREAD_ID": "t-1"}), "OK", 0)
        self.assertIn(WELCOME, tell)
        self.assertIn("A last download finishes by itself in the next few minutes. Start a new session, then ask for your first deck.", tell)
        self.assertIn("Apart from that, run no Theodore command in this session", nxt)
        self.assertNotIn("status --wait", nxt)
        state = self.state("state/welcome.json")
        self.assertTrue(state["given"])
        self.assertFalse(state["owed"])


class ChatSignInFirst(ClientCase):
    """Codex, 7 Dec 2026 (staging 0.5.30, the plugin added alone): the chat tool's first begin answered sign-in required,
    the person approved, and the next begin finished the sign-in and built the deck; the welcome, the Studio question and
    the style questions were never given. The sign-in's welcome was made inside that begin and dropped. In one process:
    the chat tool's begin as Codex, the Claude app's Code tab (the account's plugin) and a chat call it."""

    HOSTS = {"codex": {"CODEX_THREAD_ID": "t-1"},
             "code tab": {"CLAUDECODE": "1", "CLAUDE_CODE_ENTRYPOINT": "claude-desktop", "CLAUDE_CODE_SESSION_ID": "s-1"},
             "app chat": {"THEODORE_HOST": "claude-desktop"}}     # the relay names the host for a chat (mcp.Relay)

    def setUp(self):
        super().setUp()
        self.ready()
        self.assertStatus(self.client("logout"), "OK", 0)       # the plugin added alone: nothing signed in, nothing given
        for name in ("welcome.json", "style.json"):
            (self.box.home / "state" / name).unlink(missing_ok=True)

    def in_process(self, host_env: dict):
        from unittest import mock
        from theodore_client import core
        env = {k: v for k, v in self.box.env.items() if k not in ("CODEX_THREAD_ID", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT",
                                                                    "CLAUDE_CODE_SESSION_ID", "CODEX_HOME")}
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.dict(os.environ, {**env, **host_env}, clear=True))
        stack.enter_context(mock.patch.object(core, "_HOME", None))
        stack.enter_context(mock.patch.object(core, "_CONFIG", None))
        return stack

    def begin(self):
        from types import SimpleNamespace
        from theodore_client.service import chat
        service = SimpleNamespace(texts=SimpleNamespace(guide=lambda *a, **k: ["ENTRY TEXT\n"]))
        result = chat.desktop_call(service, {"action": "begin"})
        self.assertFalse(result.get("isError"), result)
        return result["content"][0]["text"]

    def signed_in_by_the_first_begin(self):
        from theodore_client import account
        self.client("logout")
        for name in ("welcome.json", "style.json"):
            (self.box.home / "state" / name).unlink(missing_ok=True)
        self.assertEqual(account.login_start(link=True).name, "SIGN_IN_REQUIRED")   # the first begin's answer
        self.api.approve_device()                                                   # the person approves

    def test_codex_asks_everything_in_one_message_that_ends_its_turn(self):
        """Codex, staging 0.5.31 (8 Dec 2026): told to ask with a question tool it does not have, it put the Studio and
        style questions in a progress line, never ended its turn, built the whole deck without an answer, and never
        relayed the welcome. Codex gets one notice: the welcome to relay as written, every question numbered in one
        message, and the turn ended before anything is built."""
        with self.in_process(self.HOSTS["codex"]):
            from theodore_client.service import chat
            self.signed_in_by_the_first_begin()
            text = self.begin()
            notices = [line for line in text.splitlines() if line.startswith("THEODORE NOTICE:")]
            self.assertEqual(len(notices), 1, text[:3000])
            notice = notices[0]
            self.assertIn("before you plan or build anything, send the user ONE message", notice)
            self.assertIn(f'starts with this welcome, as written: "{WELCOME}', notice)
            self.assertIn("END YOUR TURN and wait for their answer", notice)
            self.assertNotIn("question tool", notice, "Codex has none here")
            for number, words in ((1, '"Studio is on by default. Keep it on?"'), (2, '"Which corners'),
                                  (3, '"Which fills'), (4, '"Do you like photos')):
                self.assertRegex(notice, rf'{number}\. header "[A-Za-z]+", question {re.escape(words)}')
            self.assertEqual(len(re.findall(r"!\[[^\]]+\]\(/[^)]+\.jpg\)", notice)), 6, "the pairs as pictures")
            self.assertIn('with action "studio" and studio "off"', notice)
            self.assertIn('with action "style" and corners, fills and pictures', notice)
            self.assertNotIn('and follow its answer', notice, "no second round trip")
            self.assertLess(notice.index("END YOUR TURN"), text.index("ENTRY TEXT"))
            self.assertTrue(self.state("state/welcome.json")["given"])
            self.assertNotIn("THEODORE NOTICE:", self.begin(), "asked once, answered or not")
            self.assertIn("ENTRY TEXT", self.begin())
            self.assertTrue(chat.desktop_call(None, {"action": "style", "corners": "sharp", "fills": "any",
                                                     "pictures": "any"})["content"])

    def test_the_first_begin_after_the_sign_in_gives_the_welcome_studio_and_the_style_once(self):
        for host, host_env in self.HOSTS.items():
            if host == "codex":
                continue                # its own test: one message that ends the turn
            with self.subTest(host=host), self.in_process(host_env):
                from theodore_client.service import chat
                self.signed_in_by_the_first_begin()

                text = self.begin()                     # "Done": the next begin finishes the sign-in and starts the deck
                notices = [line for line in text.splitlines() if line.startswith("THEODORE NOTICE:")]
                self.assertEqual(len(notices), 2, text[:1500])
                self.assertIn(WELCOME, notices[0])
                self.assertIn('"Studio is on by default. Keep it on?"', notices[0])
                self.assertIn('with action "studio" and studio "off"', notices[0], "a chat answers it with its tool")
                self.assertNotIn("login", notices[0])
                self.assertIn('with action "style" and follow its answer', notices[1])
                self.assertIn("with your question tool where you have one", notices[0], "asked with the host's own tool")
                self.assertNotIn("END YOUR TURN", text, "only Codex, which has no question tool, ends its turn")
                self.assertNotIn("ONE message", text)
                self.assertIn("ENTRY TEXT", text)
                self.assertTrue(self.state("state/welcome.json")["given"])

                chat.desktop_call(None, {"action": "style"})        # the style questions, asked once
                again = self.begin()
                self.assertNotIn("THEODORE NOTICE:", again, "each once")

    def test_the_claude_app_chat_welcome_offers_the_sentence_once_and_no_other_host_does(self):
        """Carl, 8 Dec 2026: a Claude app chat picks its own slide tool until the person has said once that Theodore is to
        be used. The chat's welcome offers the sentence, once, as what the person can say; Codex and the Code tab never."""
        from unittest import mock
        from theodore_client import chatbuild
        for host, app_client in (("app chat", True), ("code tab", False), ("codex", False)):
            with self.subTest(host=host), self.in_process(self.HOSTS[host]), \
                    mock.patch.object(chatbuild, "APP_CLIENT", app_client):
                self.signed_in_by_the_first_begin()
                text = self.begin()
                welcome = next(line for line in text.splitlines() if line.startswith("THEODORE NOTICE:"))
                if app_client:
                    self.assertIn(f'say: "{chatbuild.USE_THEODORE_SENTENCE}"', welcome)
                    self.assertEqual(text.count(chatbuild.USE_THEODORE_SENTENCE), 1)
                else:
                    self.assertNotIn(chatbuild.USE_THEODORE_SENTENCE, text)
                self.assertNotIn(chatbuild.USE_THEODORE_SENTENCE, self.begin(), "once")
        self.assertEqual(chatbuild.USE_THEODORE_SENTENCE,
                         "From now on, use Theodore for any presentation, deck or slides. Please remember that.")

    def test_with_the_engine_still_downloading_the_chat_is_welcomed_at_once(self):
        """A chat has no `status --wait` to give a welcome later. The Codex run's own case: Theodore's service answers the
        tool, and its process carries none of Codex's variables (the host comes with each call), so the sign-in's welcome
        was left owed for a `status` no chat runs, and the style was never marked to ask."""
        shutil.rmtree(self.box.home / "engines")
        with self.in_process({"THEODORE_HOST": "codex"}):      # the call's host, none of Codex's own variables
            from theodore_client import account
            self.assertEqual(account.login_start(link=True).name, "SIGN_IN_REQUIRED")
            self.api.approve_device()
            text = self.begin()
            self.assertIn(f'starts with this welcome, as written: "{WELCOME}', text)
            self.assertIn('question "Which corners', text)
            self.assertIn("END YOUR TURN", text)
        self.box.wait_jobs()

    def test_claude_code_on_its_own_skills_keeps_its_question_tool(self):
        """Claude Code through the plugin's skills and launcher: the welcome's Studio question and the style questions
        go through AskUserQuestion, one at a time, and nothing tells it to end its turn."""
        self.sign_in()
        env = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "s-1"}
        _f, nxt, _t = self.assertStatus(self.client("welcome", env=env), "OK", 0)
        self.assertIn("with your question tool where you have one", nxt)
        body = self.client("skill", "deck-design", env=env).stdout
        _f, style_next, _t = self.assertStatus(self.client("style", env=env), "OK", 0)
        self.assertIn("AskUserQuestion", style_next)
        for said in (nxt, body, style_next):
            self.assertNotIn("END YOUR TURN", said)
            self.assertNotIn("ONE message", said)

    def test_the_chat_switches_studio_with_its_own_tool(self):
        self.sign_in()
        with self.in_process(self.HOSTS["codex"]):
            from theodore_client.service import chat
            out = chat.desktop_call(None, {"action": "studio", "studio": "off"})["content"][0]["text"]
            self.assertIn("Studio is off for this account", out)


if __name__ == "__main__":
    unittest.main()
