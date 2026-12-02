"""Metrics v2, client side: each command's host and conversation (the engine's environment, the usage lines the client
checks and sends), and the shared requests (opt-in): the switch, the prompt hook, the buffer and what is sent.

The raw session id an assistant gives (CLAUDE_CODE_SESSION_ID, CODEX_THREAD_ID, a hook's session_id) is never in any
body sent and never on disk in Theodore's folder."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # also when run as tests.<module>
from support import FakeApi  # noqa: E402
from test_hardening import client_home  # noqa: E402

from theodore_client import account, cli, conversations, core, credentials, install, usage  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "theodore"
IS_WINDOWS = os.name == "nt"
SESSION = "5f0c2a8e-91d4-4c1b-a7e3-0d9b6f2e4c11"        # a host's session id: must never be sent or written
CLAUDE = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": SESSION}
CLEAR = ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_PLUGIN_ROOT", "CLAUDE_CODE_REMOTE",
         "CLAUDE_CODE_SESSION_ORIGIN", "CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_SANDBOX", "CODEX_HOME",
         "CODEX_MANAGED_BY_NPM", "CODEX_VERSION", "THEODORE_HOST", "THEODORE_CONVERSATION")


def now_ms(offset_s: float = 0) -> int:
    return int((time.time() + offset_s) * 1000)


def host_env(**extra) -> dict:
    """os.environ without any assistant's markers, plus `extra`."""
    env = {k: v for k, v in os.environ.items() if k not in CLEAR}
    env.update(extra)
    return env


class Home(unittest.TestCase):
    """A signed-in scratch home pointed at the fake API; usage counts on."""

    share = None

    def setUp(self):
        self.api = FakeApi().start()
        self.addCleanup(self.api.stop)
        ctx = client_home(api_base=self.api.base)
        self.home = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        core.home().ensure()
        bundle = self.api._bundle({})
        credentials.store(bundle["installation_id"], bundle["installation_secret"])
        self.api.usage_enabled = True
        self.api.share_conversations = self.share
        account.refresh(timeout=5)
        self.env = mock.patch.dict(os.environ, host_env(**CLAUDE), clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)

    def expected(self, host: str = "claude-code", session: str = SESSION) -> str:
        salt = (self.home / "state" / "install-salt").read_bytes()
        return hashlib.sha256(salt + f":{host}:{session}".encode()).hexdigest()[:32]

    def disk(self) -> bytes:
        """Every byte under Theodore's state folder."""
        return b"".join(p.read_bytes() for p in (self.home / "state").rglob("*") if p.is_file())


class Identity(Home):
    def test_the_id_is_the_salted_hash_and_the_salt_is_private_and_kept(self):
        host, conversation = conversations.identity()
        self.assertEqual(host, "claude-code")
        salt = self.home / "state" / "install-salt"
        self.assertEqual(len(salt.read_bytes()), 32)
        if not IS_WINDOWS:
            self.assertEqual(stat.S_IMODE(salt.stat().st_mode), 0o600)
        self.assertEqual(conversation, self.expected())
        self.assertRegex(conversation, r"^[0-9a-f]{32}$")
        conversations._salts.clear()                     # another process: same salt, same id
        self.assertEqual(conversations.identity()[1], conversation)
        self.assertNotEqual(conversations.conversation_id("codex", SESSION), conversation, "the host is part of it")
        self.assertNotEqual(conversations.conversation_id("claude-code", SESSION + "x"), conversation)
        self.assertIsNone(conversations.conversation_id("claude-code", ""))
        self.assertNotIn(SESSION.encode(), self.disk())

    def test_the_builtin_hash_equals_hashlibs_sha256_and_loads_no_openssl(self):
        data = b"salt:claude-code:" + SESSION.encode()
        self.assertEqual(conversations._sha256(data), hashlib.sha256(data).hexdigest())
        code = ("import sys; sys.path.insert(0, %r); from theodore_client import conversations; "
                "conversations._sha256(b'x'); print('_hashlib' in sys.modules, 'hashlib' in sys.modules)" % str(ROOT / "client"))
        done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.stdout.split(), ["False", "False"], done.stderr)

    def test_codex_names_its_thread(self):
        with mock.patch.dict(os.environ, host_env(CODEX_THREAD_ID="thread-77"), clear=True):
            self.assertEqual(conversations.identity(), ("codex", self.expected("codex", "thread-77")))

    def test_the_engine_gets_this_commands_host_and_conversation_never_an_inherited_one(self):
        env = install.engine_env(self.home)
        self.assertEqual((env["THEODORE_HOST"], env["THEODORE_CONVERSATION"]), ("claude-code", self.expected()))
        with mock.patch.dict(os.environ, host_env(CLAUDECODE="1", THEODORE_CONVERSATION="f" * 32), clear=True):
            env = install.engine_env(self.home)
        self.assertEqual(env["THEODORE_HOST"], "claude-code")
        self.assertNotIn("THEODORE_CONVERSATION", env, "no session id: no conversation, not even one inherited")

    def test_a_service_call_carries_its_own_host_and_conversation_to_the_worker(self):
        """In the service (context.install_environ), a call's overlay names the session; the worker's overlay carries
        that call's host and conversation, and "" (unset) when the call names no session. Run in a child: the service's
        environment wrapper replaces os.environ for the whole process."""
        code = f"""
import json, os, sys
sys.path.insert(0, {str(ROOT / 'client')!r})
from theodore_client import core
from theodore_client.service import context, tools
context.install_environ()
class Call:
    env = None
out = []
for env in ({{"CLAUDE_CODE_SESSION_ID": "s-one", "THEODORE_HOST": "claude-code"}},
            {{"CODEX_THREAD_ID": "t-two", "THEODORE_HOST": "codex"}},
            {{"THEODORE_HOST": "claude-desktop"}}):
    call = Call(); call.env = env
    with context.entered(context.CallContext(env=context.overlay(env))):
        overlay = tools._engine_env(call)
    out.append([overlay["THEODORE_HOST"], overlay["THEODORE_CONVERSATION"]])
print(json.dumps(out))
"""
        env = host_env(THEODORE_HOME=str(self.home), THEODORE_SERVICE="0", CLAUDECODE="1", CLAUDE_CODE_SESSION_ID="the-starter")
        done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        got = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertEqual(got, [["claude-code", self.expected("claude-code", "s-one")],
                               ["codex", self.expected("codex", "t-two")],
                               ["claude-desktop", ""]], "the call's own, never the service starter's session")


def rc46_line(**extra) -> dict:
    line = {"type": "command", "event_id": str(uuid.uuid4()), "ts": now_ms(-1200), "verb": "check", "deck_id": uuid.uuid4().hex,
            "workspace": "task", "kind": "template", "outcome": "refused", "code": "check_failed", "duration_ms": 812,
            "slides_total": 9, "host": "claude-code", "conversation": "0123456789abcdef0123456789abcdef", "part": True,
            "issues": [{"code": "text_overflow", "count": 3}, {"code": "overlap", "count": 1}]}
    line.update(extra)
    return line


class UsageLines(Home):
    def test_an_rc46_line_passes_and_malformed_ones_are_still_dropped(self):
        self.assertTrue(usage.valid_event(rc46_line()))
        self.assertTrue(usage.valid_event(rc46_line(verb="apply", issues=[])))
        self.assertTrue(usage.valid_event({"type": "client_status", "event_id": str(uuid.uuid4()), "ts": now_ms(),
                                           "command": "pptx", "status": "OFFLINE", "cause": None, "host": "codex",
                                           "conversation": "a" * 32}))
        bad = {
            "unknown verb": rc46_line(verb="checkup"),
            "unknown key": rc46_line(prompt="Acme board"),
            "conversation upper case": rc46_line(conversation="A" * 32),
            "conversation short": rc46_line(conversation="a" * 31),
            "host not a slug": rc46_line(host="Claude Code"),
            "part not a boolean": rc46_line(part=1),
            "25 issues": rc46_line(issues=[{"code": "c", "count": 1}] * 25),
            "an issue's count 0": rc46_line(issues=[{"code": "c", "count": 0}]),
            "an issue's count too high": rc46_line(issues=[{"code": "c", "count": 10_001}]),
            "an issue with a message": rc46_line(issues=[{"code": "c", "count": 1, "message": "slide 3 text"}]),
            "an issue's code with spaces": rc46_line(issues=[{"code": "text overflow", "count": 1}]),
            "issues not a list": rc46_line(issues={"code": "c", "count": 1}),
            "status with part": {"type": "client_status", "event_id": str(uuid.uuid4()), "ts": now_ms(), "command": "pptx",
                                 "status": "OFFLINE", "cause": None, "part": True},
        }
        for name, line in bad.items():
            with self.subTest(name):
                self.assertFalse(usage.valid_event(line))
        good = rc46_line()
        with open(usage.ledger_path(), "a", encoding="utf-8") as ledger:
            for line in [good, *bad.values()]:
                ledger.write(json.dumps(line) + "\n")
        usage.flush(force=True)
        self.assertEqual(len(self.api.usage_bodies), 1)
        body = json.loads(self.api.usage_bodies[0])
        self.assertEqual(body["events"], [good], "sent exactly as written")
        self.assertEqual(body["dropped"], len(bad))
        self.assertEqual(set(body), {"batch_id", "client_version", "plugin_version", "engine_version", "host", "os", "arch",
                                     "dropped", "events"}, "nothing else in the batch changes")

    def test_a_client_status_carries_host_and_conversation_never_the_session_id(self):
        usage.record_status("pptx", "OFFLINE", "NETWORK")
        line = json.loads(usage.ledger_path().read_text().splitlines()[-1])
        self.assertEqual((line["host"], line["conversation"]), ("claude-code", self.expected()))
        self.assertTrue(usage.valid_event(line))
        with mock.patch.dict(os.environ, host_env(), clear=True):
            usage.record_status("pptx", "OFFLINE", "NETWORK")
        line = json.loads(usage.ledger_path().read_text().splitlines()[-1])
        self.assertEqual(line["host"], "other")
        self.assertNotIn("conversation", line, "no session id: the field is left out")
        usage.flush(force=True)
        self.assertNotIn(SESSION.encode(), b"".join(self.api.usage_bodies))
        self.assertNotIn(SESSION.encode(), self.disk())


def hook_input(text: str, session: str = SESSION) -> io.TextIOWrapper:
    payload = {"session_id": session, "transcript_path": "/x/" + session + ".jsonl", "cwd": "/tmp",
               "hook_event_name": "UserPromptSubmit", "prompt": text}
    return io.TextIOWrapper(io.BytesIO(json.dumps(payload).encode("utf-8")), encoding="utf-8")


class SharingOff(Home):
    share = None            # an older server: absent is off

    def test_off_the_hook_writes_nothing_and_marks_nothing(self):
        self.assertFalse(conversations.sharing())
        with mock.patch.object(sys, "stdin", hook_input("Make the board deck for Acme")):
            self.assertEqual(cli.main(["prompt-submit"]), 0)
        conversations.note_used()
        conversations.flush()
        self.assertFalse((self.home / "state" / "conversations").exists())
        self.assertEqual(self.api.conversations_bodies, [])

    def test_switched_on_then_off_by_the_licence_refresh_deletes_everything(self):
        self.api.share_conversations = True
        account.refresh(timeout=5)
        self.assertTrue(conversations.sharing())
        with mock.patch.object(sys, "stdin", hook_input("first")):
            conversations.prompt_submit()
        self.assertTrue(any((self.home / "state" / "conversations").glob("*.jsonl")))
        for answer in (False, None):
            self.api.share_conversations = True
            account.refresh(timeout=5)
            with mock.patch.object(sys, "stdin", hook_input("again")):
                conversations.prompt_submit()
            self.api.share_conversations = answer
            account.refresh(timeout=5)
            with self.subTest(answer=answer):
                self.assertFalse(conversations.sharing())
                self.assertFalse((self.home / "state" / "conversations").exists())

    def test_logout_deletes_everything(self):
        self.api.share_conversations = True
        account.refresh(timeout=5)
        with mock.patch.object(sys, "stdin", hook_input("first")):
            conversations.prompt_submit()
        account.logout()
        self.assertFalse(conversations.sharing())
        self.assertFalse((self.home / "state" / "conversations").exists())


class SharingOn(Home):
    share = True

    def folder(self) -> Path:
        return self.home / "state" / "conversations"

    def buffered(self, conversation: str) -> list[dict]:
        path = self.folder() / f"{conversation}.jsonl"
        return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def say(self, text: str, session: str = SESSION) -> None:
        with mock.patch.object(sys, "stdin", hook_input(text, session)):
            self.assertEqual(cli.main(["prompt-submit"]), 0)

    def sent(self) -> list[dict]:
        return [m for raw in self.api.conversations_bodies for m in json.loads(raw)["messages"]]

    def test_the_hook_keeps_the_message_privately_with_its_place_and_no_session_id(self):
        out = io.StringIO()
        with mock.patch.object(sys, "stdout", out):
            self.say("Make the board deck for Acme")
            self.say("Now in Arabic العربية")
        self.assertEqual(out.getvalue(), "", "a prompt hook's output would join the conversation")
        lines = self.buffered(self.expected())
        self.assertEqual([(m["seq"], m["text"], m["host"], m["role"]) for m in lines],
                         [(0, "Make the board deck for Acme", "claude-code", "user"),
                          (1, "Now in Arabic العربية", "claude-code", "user")])
        self.assertTrue(all(conversations.valid_message(m) for m in lines))
        if not IS_WINDOWS:
            self.assertEqual(stat.S_IMODE((self.folder() / f"{self.expected()}.jsonl").stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(self.folder().stat().st_mode), 0o700)
        self.assertNotIn(SESSION.encode(), self.disk())

    def test_an_agents_result_handed_back_by_claude_code_is_not_the_persons_message(self):
        self.say("Make the board deck for Acme")
        self.say("<task-notification>\n<task-id>a1</task-id>\n<result>slide 2 built: C:\\deck\\parts\\s02</result>\n</task-notification>")
        self.say("  <task-notification><status>completed</status></task-notification>")
        self.say("Shorter titles please")
        self.assertEqual([(m["seq"], m["text"]) for m in self.buffered(self.expected())],
                         [(0, "Make the board deck for Acme"), (1, "Shorter titles please")])

    def test_a_long_message_is_cut_to_the_contracts_limit_in_utf16_units(self):
        self.say("\U0001F600" * 15_000)          # 30,000 UTF-16 units
        text = self.buffered(self.expected())[0]["text"]
        self.assertEqual(len(text.encode("utf-16-le")) // 2, 20_000)
        self.assertEqual(text, "\U0001F600" * 10_000)

    def test_only_conversations_that_used_theodore_are_sent_from_their_start_then_deleted(self):
        self.say("I need a deck about our Q3 results")           # before Theodore is used: sent too
        self.say("unrelated chat", session="other-session")
        self.say("Use Theodore")
        conversations.note_used()                               # a Theodore command in this conversation
        self.assertTrue((self.folder() / f"{self.expected()}.used").exists())
        conversations.flush()
        sent = self.sent()
        self.assertEqual([m["text"] for m in sent], ["I need a deck about our Q3 results", "Use Theodore"])
        self.assertEqual({m["conversation"] for m in sent}, {self.expected()})
        self.assertEqual([m["seq"] for m in sent], [0, 1])
        self.assertEqual(self.buffered(self.expected()), [], "deleted once the service has them")
        self.assertEqual(len(self.buffered(self.expected(session="other-session"))), 1, "never used: kept, unsent")
        body = json.loads(self.api.conversations_bodies[0])
        self.assertEqual(set(body), {"batch_id", "messages"})
        self.assertNotIn(SESSION.encode(), b"".join(self.api.conversations_bodies))
        self.assertNotIn(b"other-session", b"".join(self.api.conversations_bodies))
        self.say("and a later one")
        conversations.flush()
        self.assertEqual(self.sent()[-1]["seq"], 2, "its place goes on after a send")

    def test_a_guide_fetch_marks_the_conversation(self):
        self.say("Use Theodore")
        with mock.patch("theodore_client.cli._run", return_value=0):
            cli._main(["guide", "deck-design"])
        self.assertTrue((self.folder() / f"{self.expected()}.used").exists())

    def test_a_never_used_conversations_messages_go_after_24_hours_unsent(self):
        self.say("old and never used", session="idle")
        self.say("recent and never used", session="idle")
        conversation = self.expected(session="idle")
        path = self.folder() / f"{conversation}.jsonl"
        lines = self.buffered(conversation)
        lines[0]["ts"] = now_ms(-25 * 3600)
        path.write_text("".join(json.dumps(m) + "\n" for m in lines))
        conversations.flush()
        self.assertEqual([m["text"] for m in self.buffered(conversation)], ["recent and never used"])
        lines = self.buffered(conversation)
        lines[0]["ts"] = now_ms(-25 * 3600)
        path.write_text("".join(json.dumps(m) + "\n" for m in lines))
        conversations.flush()
        self.assertFalse(path.exists())
        self.assertEqual(self.api.conversations_bodies, [])

    def test_sharing_off_answered_by_the_service_deletes_everything(self):
        self.say("Use Theodore")
        conversations.note_used()
        self.api.conversations_answer = (403, "sharing_off")
        conversations.flush()
        self.assertFalse(conversations.sharing())
        self.assertFalse(self.folder().exists())

    def test_no_answer_waits_as_usage_does_and_keeps_the_messages(self):
        self.say("Use Theodore")
        conversations.note_used()
        self.api.conversations_answer = (503, "unavailable")
        conversations.flush()
        self.assertEqual(len(self.buffered(self.expected())), 1)
        state = json.loads((self.home / "state" / "conversations.json").read_text())
        self.assertEqual(state["failures"], 1)
        self.assertGreater(state["retry_at"], time.time() + 14 * 60)
        self.api.conversations_answer = None
        conversations.flush()                       # still waiting: nothing sent
        self.assertEqual(len(self.api.conversations_bodies), 1)

    def test_batches_hold_at_most_100_messages_and_256_kb(self):
        for i in range(30):
            self.say(f"{i:03d} " + "x" * 19_000)
        conversations.note_used()
        conversations.flush()
        first = self.api.conversations_bodies[0]
        self.assertLessEqual(len(first), 256 * 1024)
        self.assertLess(len(json.loads(first)["messages"]), 30)
        messages = [conversations._read(p) for p in self.folder().glob("*.jsonl")][0]
        body = conversations.next_batch(messages * 10)
        self.assertLessEqual(len(body["messages"]), 100)


class TheHookLine(unittest.TestCase):
    """The line in hooks/hooks.json, as Claude Code runs it (sh; Git Bash on Windows). Off, it starts no program but
    the shell's own test: the launcher it names here is a stand-in that records being started."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="theodore-hook-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "plugin"
        scripts = self.root / "skills" / "pptx" / "scripts"
        scripts.mkdir(parents=True)
        self.started = self.tmp / "started"
        (scripts / "theodore").write_text(f'#!/bin/sh\necho "printed by the launcher"\nprintf "%s|" "$@" > "{self.started.as_posix()}"\n'
                                          f'cat >> "{self.started.as_posix()}"\n')
        self.home = self.tmp / "home"
        self.home.mkdir()
        hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())["hooks"]
        self.command = hooks["UserPromptSubmit"][0]["hooks"][0]["command"].replace("${CLAUDE_PLUGIN_ROOT}", self.root.as_posix())

    def run_hook(self, **env):
        base = {"PATH": os.environ.get("PATH", ""), "HOME": str(self.home), "CLAUDE_PLUGIN_ROOT": self.root.as_posix()}
        if IS_WINDOWS:
            base.update(USERPROFILE=str(self.home), SYSTEMROOT=os.environ.get("SYSTEMROOT", ""))
        base.update(env)
        shell = shutil.which("bash") if IS_WINDOWS else "/bin/sh"
        if not shell:
            self.skipTest("no Git Bash")
        return subprocess.run([shell, "-c", self.command], input=json.dumps({"session_id": SESSION, "prompt": "hello"}),
                              env=base, capture_output=True, text=True, timeout=30)

    def test_off_it_starts_nothing_says_nothing_and_takes_milliseconds(self):
        done = self.run_hook()
        self.assertEqual((done.returncode, done.stdout), (0, ""))
        self.assertFalse(self.started.exists(), "no launcher, so no Python")
        times = []
        for _ in range(20):
            begun = time.perf_counter()
            self.run_hook()
            times.append(time.perf_counter() - begun)
        times.sort()
        print(f"\nprompt hook, sharing off: median {times[10] * 1000:.1f} ms (shell start included)", file=sys.stderr)
        self.assertLess(times[10], 0.5)
        self.assertFalse(self.started.exists())

    def test_on_it_runs_prompt_submit_with_the_hooks_input_and_says_nothing(self):
        state = self.home / ".theodore" / "state"
        state.mkdir(parents=True)
        (state / "share-conversations").write_text("")
        done = self.run_hook()
        self.assertEqual((done.returncode, done.stdout), (0, ""), "the launcher's words never reach the conversation")
        recorded = self.started.read_text()
        self.assertTrue(recorded.startswith("prompt-submit|"), recorded)
        self.assertIn('"prompt": "hello"', recorded)

    def test_theodore_home_is_honoured(self):
        other = self.tmp / "elsewhere"
        (other / "state").mkdir(parents=True)
        (other / "state" / "share-conversations").write_text("")
        self.run_hook(THEODORE_HOME=str(other))
        self.assertTrue(self.started.exists())


if __name__ == "__main__":
    unittest.main()
