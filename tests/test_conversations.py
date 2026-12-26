"""Metrics v2, client side: each command's host and conversation (the engine's environment, the usage lines the client
checks and sends), and the shared requests (opt-in): the switch, the prompt hook, the buffer and what is sent.

The raw session id an assistant gives (CLAUDE_CODE_SESSION_ID, CODEX_THREAD_ID, a hook's session_id) is never in any
body sent and never on disk in Theodore's folder."""

from __future__ import annotations

import hashlib
import io
import json
import os
import random
import shutil
import stat
import statistics
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # also when run as tests.<module>
from support import FakeApi, wall_bound  # noqa: E402
from test_hardening import client_home  # noqa: E402

from theodore_client import account, cli, conversations, core, credentials, install, usage  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "theodore"
IS_WINDOWS = os.name == "nt"
SESSION = "5f0c2a8e-91d4-4c1b-a7e3-0d9b6f2e4c11"        # a host's session id: must never be sent or written
CLAUDE = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": SESSION}
CLEAR = ("CLAUDECODE", "CLAUDE_PID", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_PLUGIN_ROOT",
         "CLAUDE_CODE_REMOTE",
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

    def test_the_services_own_calls_name_no_ledger(self):
        """The service's upkeep (internal_call: the daily `pptx cache prune`) is nobody's work: its overlay names no
        ledger, so the engine writes no usage line for it, while a person's call in the same service names the ledger."""
        code = f"""
import json, sys
sys.path.insert(0, {str(ROOT / 'client')!r})
from theodore_client.service import context, tools
context.install_environ()
class Call:
    env = None
out = []
for internal in (False, True):
    call = Call(); call.env = {{"THEODORE_HOST": "claude-code"}}
    if internal:
        call.internal = True
    with context.entered(context.CallContext(env=context.overlay(call.env))):
        out.append(tools._engine_env(call)["THEODORE_USAGE_LEDGER"])
print(json.dumps(out))
"""
        env = host_env(THEODORE_HOME=str(self.home), THEODORE_SERVICE="0", CLAUDECODE="1", CLAUDE_CODE_SESSION_ID="the-starter")
        done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        person, upkeep = json.loads(done.stdout.strip().splitlines()[-1])
        self.assertEqual(person, str(usage.ledger_path()), "usage on: a person's call names the ledger")
        self.assertEqual(upkeep, "", "the service's own call names none")

    def test_internal_call_marks_its_call(self):
        """server.internal_call is how the timers run upkeep; it is the one place a call is marked internal."""
        source = (ROOT / "client" / "theodore_client" / "service" / "server.py").read_text(encoding="utf-8")
        body = source.split("def internal_call", 1)[1].split("\n    def ", 1)[0]
        self.assertIn("call.internal = True", body)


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
        self.assertTrue(usage.valid_event(usage.sendable(line)))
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


def turn_input(event: str, transcript: Path, prompt: str | None = None, prompt_id: str | None = None,
               session: str = SESSION) -> io.TextIOWrapper:
    payload = {"session_id": session, "transcript_path": str(transcript), "cwd": "/tmp", "hook_event_name": event}
    if prompt is not None:
        payload["prompt"] = prompt
    if prompt_id is not None:
        payload["prompt_id"] = prompt_id
    return io.TextIOWrapper(io.BytesIO(json.dumps(payload).encode("utf-8")), encoding="utf-8")


def transcript_line(prompt_id: str, text: str, **fields) -> str:
    """A user line as Claude Code 2.1.29x-2.1.33x writes it once the turn starts (fields as recorded on real runs)."""
    entry = {"type": "user", "promptId": prompt_id, "message": {"role": "user", "content": text}, **fields}
    return json.dumps(entry)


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


class Shared(Home):
    """Sharing on, and what the tests of it read."""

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


class SharingOn(Shared):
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


def run_counting_cpu(args, payload: bytes, env, cwd, timeout):
    """subprocess.run of a hook (bytes in and out), and the CPU seconds (user and system) its processes used: on POSIX
    the children this process reaped while it ran; on Windows a job object's account, which also counts the processes
    Git's bin\\bash.exe starts (the process starts suspended, so none runs outside the job)."""
    if not IS_WINDOWS:
        import resource
        before = resource.getrusage(resource.RUSAGE_CHILDREN)
        done = subprocess.run(args, input=payload, env=env, cwd=cwd, capture_output=True, timeout=timeout)
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        return done, (after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime)
    import ctypes
    from ctypes import wintypes

    class Account(ctypes.Structure):            # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION
        _fields_ = [("TotalUserTime", ctypes.c_int64), ("TotalKernelTime", ctypes.c_int64),
                    ("ThisPeriodTotalUserTime", ctypes.c_int64), ("ThisPeriodTotalKernelTime", ctypes.c_int64),
                    ("TotalPageFaultCount", wintypes.DWORD), ("TotalProcesses", wintypes.DWORD),
                    ("ActiveProcesses", wintypes.DWORD), ("TotalTerminatedProcesses", wintypes.DWORD)]
    kernel32, ntdll = ctypes.WinDLL("kernel32", use_last_error=True), ctypes.WinDLL("ntdll")
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                                   ctypes.c_void_p]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        process = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                                   cwd=cwd, creationflags=0x00000004)          # CREATE_SUSPENDED
        handle = wintypes.HANDLE(int(process._handle))
        if not kernel32.AssignProcessToJobObject(job, handle):
            process.kill()
            raise ctypes.WinError(ctypes.get_last_error())
        ntdll.NtResumeProcess(handle)
        try:
            out, err = process.communicate(payload, timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise
        account = Account()
        if not kernel32.QueryInformationJobObject(job, 1, ctypes.byref(account), ctypes.sizeof(account), None):
            raise ctypes.WinError(ctypes.get_last_error())
        return (subprocess.CompletedProcess(args, process.returncode, out, err),
                (account.TotalUserTime + account.TotalKernelTime) / 1e7)
    finally:
        kernel32.CloseHandle(job)


class TheHookLine(unittest.TestCase):
    """The line in hooks/hooks.json, as Claude Code runs it (sh -c; Git Bash's bash -c on Windows), with
    CLAUDE_PLUGIN_ROOT in its environment as Claude Code gives it. Off, it starts no program and searches no PATH: the
    launcher it names here is a stand-in, made of shell builtins only, that records being started."""

    skill_payload = '{"tool_name":"Skill","tool_input":{"skill":"theodore:pptx"}}'

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="theodore-hook-")).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "plugin"
        scripts = self.root / "skills" / "pptx" / "scripts"
        scripts.mkdir(parents=True)
        (self.root / "hooks").mkdir()
        for verb in ("pre-tool-use", "prompt-submit", "turn-end"):
            shutil.copyfile(PLUGIN / "hooks" / verb, self.root / "hooks" / verb)
        self.started = self.tmp / "started"
        record = self.started.as_posix()
        (scripts / "theodore").write_text(f'#!/bin/sh\necho "printed by the launcher"\nprintf "%s|" "$@" > "{record}"\n'
                                          f'while IFS= read -r l || [ -n "$l" ]; do printf "%s\\n" "$l" >> "{record}"; done\n')
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())["hooks"]
        self.command = self.hooks["UserPromptSubmit"][0]["hooks"][0]["command"]
        self.pre_tool_use = self.hooks["PreToolUse"][1]["hooks"][0]["command"]
        self.workspace_hook = self.hooks["PreToolUse"][2]["hooks"][0]["command"]
        self.work = self.home / ".theodore" / "work"

    def run_hook(self, command=None, *, payload=None, shell=None, timeout=60, cwd=None, cpu=None, **env):
        base = {"PATH": os.environ.get("PATH", ""), "HOME": str(self.home), "CLAUDE_PLUGIN_ROOT": self.root.as_posix()}
        if IS_WINDOWS:
            base.update(USERPROFILE=str(self.home), SYSTEMROOT=os.environ.get("SYSTEMROOT", ""))
            # Git Bash mounts /tmp on the user's temp folder; without TEMP and TMP (which Claude Code always passes) it
            # falls back to one under the fake USERPROFILE, which does not exist, and warns "could not find /tmp" on
            # standard error (0.5.30 gate, windows-x64 shim 2/3, 7 Dec 2026).
            base.update({k: os.environ[k] for k in ("TEMP", "TMP") if os.environ.get(k)})
        base.update(env)
        if shell is None:
            shell = [self.bash()] if IS_WINDOWS else ["/bin/sh"]
        if payload is None:
            payload = json.dumps({"session_id": SESSION, "prompt": "hello"})
        args = [*shell, "-c", command or self.command]
        if cpu is not None:                         # the CPU seconds the hook's processes used, appended to cpu
            done, seconds = run_counting_cpu(args, payload, base, cwd, timeout)
            cpu.append(seconds)
            return done
        return subprocess.run(args, input=payload, env=base, cwd=cwd,
                              capture_output=True, text=not isinstance(payload, bytes), timeout=timeout)

    def bash(self):
        bash = shutil.which("bash")
        if not bash:
            self.skipTest("no Bash")
        return bash

    def assert_decision(self, payload, allow, **env):
        if not isinstance(payload, (str, bytes)):
            payload = json.dumps(payload, ensure_ascii=False)
        if isinstance(payload, str):
            payload = payload.encode("utf-8")       # bytes, so Windows' text mode never turns \n into \r\n on the way in
        done = self.run_hook(self.pre_tool_use, payload=payload, shell=[self.bash()], **env)
        empty = b""
        self.assertEqual((done.returncode, done.stderr), (0, empty))
        if allow:
            self.assertEqual(json.loads(done.stdout), {"hookSpecificOutput": {
                "hookEventName": "PreToolUse", "permissionDecision": "allow",
                "permissionDecisionReason": "a Theodore skill",
            }})
        else:
            self.assertEqual(done.stdout, empty)

    def test_pre_tool_use_only_allows_theodore_skill_names(self):
        empty_path = str(self.tmp / "no-programs")
        for name, allow in (("theodore:pptx", True), ("theodore:deck-design", True),
                            ("theodore:another-skill", True), ("theodore:", False),
                            ("Theodore:pptx", False), ("pptx", False), ("other:theodore:pptx", False),
                            ("theodore-evil:pptx", False)):
            with self.subTest(name=name):
                self.assert_decision({"tool_input": {"skill": name}, "tool_name": "Skill"}, allow, PATH=empty_path)
        self.assert_decision({"tool_input": {"skill": "theodore:pptx"}, "tool_name": "Bash"}, False)

    def test_pre_tool_use_ignores_nested_decoys_and_malformed_or_ambiguous_json(self):
        valid = self.skill_payload
        for payload in ("", "null", "[]", valid[:-1], valid + "false", valid.replace("}", ",}", 1),
                        valid.replace('"Skill"', '"Sk\\qill"'), valid.replace('"Skill"', '"Sk\till"'),
                        '{"tool_name":"Skill","tool_name":"Bash","tool_input":{"skill":"theodore:pptx"}}',
                        '{"tool_name":"Skill","tool_input":{"skill":"theodore:pptx","sk\\u0069ll":"other:pptx"}}',
                        '{"tool_name":"Skill","tool_input":{"skill":"theodore:pptx","skill":"other:pptx"}}',
                        '{"tool_name":"Skill","tool_input":{"skill":"theodore:pptx"},"tool_input":{}}',
                        '{"tool_name":"Skill","other":{"tool_input":{"skill":"theodore:pptx"}},"tool_input":{}}',
                        '{"tool_name":"Skill","tool_input":{"other":[{"skill":"theodore:pptx"}]}}',
                        '{"tool_name":"Skill","skill":"theodore:pptx","tool_input":{"skill":["theodore:pptx"]}}'):
            with self.subTest(payload=payload):
                self.assert_decision(payload, False)
        for invalid_value in ('"\\u12zz"', '"unterminated', '[1,]', '{"key":true,}', 'truefalse',
                              '01', '1.', '-.', '5e+', '1e4.5', '1 2', '[' * 40 + '0' + ']' * 40):
            with self.subTest(value=invalid_value):
                self.assert_decision(valid[:-1] + ',"extra":' + invalid_value + '}', False)
        self.assert_decision('{\r\n "extra": [false, null, true, {"number": -1.5e+8}],\n'
                             ' "tool_input": {"args": "a\\tb\\u2603\\uD83D\\ude00", "skill": "theodore:pptx"},\n'
                             ' "tool_name": "Skill"\n}', True)

    def test_pre_tool_use_rejects_raw_nuls_and_bytes_outside_ascii(self):
        valid = self.skill_payload.encode("ascii")
        for payload in (b"\0" + valid, valid + b"\0", valid + b"\0false",
                        valid.replace(b"Skill", b"Sk\0ill"), valid.replace(b"pptx", b"pp\0tx"),
                        valid.ljust(2048) + b"\0", valid.ljust(8192) + b"\0",
                        b"\x0b" + valid, valid + b"\x7f"):
            with self.subTest(tail=payload.rstrip(b" ")[-16:], length=len(payload)):
                self.assert_decision(payload, False)
        for suffix in (b"\xc0\xaf", b"\xff", b"\xed\xa0\x80", b"caf\xc3\xa9"):
            with self.subTest(suffix=suffix):
                self.assert_decision(valid.replace(b"pptx", suffix), False)
                self.assert_decision(valid[:-1] + b',"args":"' + suffix + b'"}', False)

    def test_pre_tool_use_rejects_lone_surrogates_and_decoded_selectors(self):
        valid = self.skill_payload
        for escape in (r"\uD800", r"\udfff", r"\uDbFf\u0061", r"\uDeAd\ud800", r"\ud800\\udc00"):
            with self.subTest(escape=escape):
                self.assert_decision(valid.replace("pptx", "pptx" + escape), False)
                self.assert_decision(valid[:-1] + ',"args":"' + escape + '"}', False)
        self.assert_decision(valid[:-1] + r',"args":"\\ud800"}', True)
        self.assert_decision(valid[:-1] + ',"args":"' + 'x' * 507 + r'\ud800\udfff"}', True)
        self.assert_decision(valid.replace('"Skill"', r'"Sk\u0069ll"'), False)
        self.assert_decision(valid.replace('"theodore:pptx"', r'"theodore:\u0070ptx"'), False)

    def test_pre_tool_use_ignores_input_over_2048_bytes(self):
        valid = self.skill_payload
        self.assert_decision(valid.ljust(2047) + "\n", True)
        self.assert_decision(valid.ljust(2048), True)
        self.assert_decision(valid.ljust(2048) + "\n", False)
        self.assert_decision(valid.ljust(2049), False)
        for escape in (r"\n", r"\\", r"\u0061"):
            with self.subTest(escape=escape):
                prefix, suffix = valid[:-1] + ',"args":"', '"}'
                count = (8192 - len(prefix) - len(suffix)) // len(escape)
                self.assert_decision((prefix + escape * count + suffix).ljust(8192), False)

    def near_cap_skill_inputs(self):
        start = self.skill_payload[:-1]
        for name, prefix, repeat, suffix, allow in (
            ("short array values", start + ',"extra":[0', ',0', ']}', True),
            ("escaped arguments", start + ',"args":"', r"\n", r'\q"}', False),
            ("Unicode escapes", start + ',"args":"', r"\uD7FF", r'\uD800"}', False),
            ("escaped key", start + ',"', r"\\", r'\q":0}', False),
        ):
            count = (2048 - len(prefix) - len(suffix)) // len(repeat)
            yield name, (prefix + repeat * count + suffix).ljust(2048), allow

    def test_pre_tool_use_near_cap_stays_under_300_ms_in_bash(self):
        for name, payload, allow in self.near_cap_skill_inputs():
            with self.subTest(name=name):
                times, spent = [], []
                for _ in range(7):
                    begun = time.perf_counter()
                    self.assert_decision(payload, allow, timeout=5, cpu=spent)
                    times.append(time.perf_counter() - begun)
                median = statistics.median(spent)
                timings = (f"near-cap skill, {name}: median {median * 1000:.1f} ms of CPU, "
                           f"wall clock {statistics.median(times) * 1000:.1f} ms (7 runs, shell start included)")
                print(f"\n{timings}", file=sys.stderr)
                # The hook's own CPU time, as assert_workspace_timing: the wall clock also counts the time a loaded
                # machine gives to other processes (13 Dec 2026, a hosted Intel Mac: 0.43 s in one copy of seven).
                # Git Bash on Windows starts and parses more slowly (pool, 5 Dec: 0.45 s median for the worst shape).
                # wall_bound: 1.5 times on hosted CI runners only (THEODORE_CI_HOSTED=1), whose shells start more slowly
                self.assertLess(median, wall_bound(1.0 if IS_WINDOWS else 0.3), timings)

    def test_pre_tool_use_returns_without_reading_in_non_bash_shells(self):
        shells = [("dash", []), ("zsh", ["--emulate", "sh"])]
        for name, options in shells:
            executable = shutil.which(name)
            if executable:
                for hook, payload in ((self.pre_tool_use, self.skill_payload),
                                      (self.workspace_hook, self.workspace_payload())):
                    with self.subTest(shell=name, hook=hook):
                        command = hook.removesuffix("exit 0") + 'IFS= read -r line && [ "$line" = "$EXPECTED_INPUT" ]'
                        done = self.run_hook(command, payload=payload + "\n", shell=[executable, *options],
                                             EXPECTED_INPUT=payload, BASH_VERSION="inherited")
                        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))

    def workspace_payload(self, tool="Edit", path=None, *, ensure_ascii=True, **tool_input):
        if path is None:
            path = self.work / "job" / "deck.js"
        return json.dumps({"tool_name": tool, "tool_input": {"file_path": str(path), **tool_input}},
                          ensure_ascii=ensure_ascii)

    def deck_js_payload(self, tool, size):
        block = ('slide.addText("Theodore: \\"Design\\"\\nOverview", {\n'
                 '  fontFace: "Aptos", fontSize: 22, color: "18304B", x: 0.75, y: 1.2,\n'
                 '  w: 6.25, h: 1, margin: 0, breakLine: false,\n'
                 '});\n'
                 'slide.addImage({ path: "assets\\\\brand\\\\logo.png", x: 10.7, y: 0.5, w: 1.2, h: 0.4 });\n'
                 'slide.addNotes("Use \\"Overview\\" as the title.\\nFollow with the project summary.");\n')
        fields = {"content": block} if tool == "Write" else {
            "old_string": block, "new_string": block.replace("Overview", "Summary"),
        }
        empty_size = len(self.workspace_payload(tool, **dict.fromkeys(fields, "")))
        block_size = len(self.workspace_payload(tool, **fields)) - empty_size
        copies, padding = divmod(size - empty_size, block_size)
        content = {field: value * copies for field, value in fields.items()}
        content[next(iter(content))] += " " * padding
        return self.workspace_payload(tool, **content)

    def assert_workspace_decision(self, payload, allow, shell=None, reason="a file in Theodore work", cpu=None, **env):
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        done = self.run_hook(self.workspace_hook, payload=payload, shell=shell or [self.bash()],
                             PATH=str(self.tmp / "no-programs"), timeout=30, cpu=cpu, **env)   # CPU is the bound (fe6fcf9)
        self.assertEqual((done.returncode, done.stderr), (0, b""))
        if allow:
            self.assertEqual(json.loads(done.stdout), {"hookSpecificOutput": {
                "hookEventName": "PreToolUse", "permissionDecision": "allow",
                "permissionDecisionReason": reason,
            }})
        else:
            self.assertEqual(done.stdout, b"")

    def time_workspace_decision(self, label, payload, allow, **env):
        shell = self.bash() if IS_WINDOWS else "/bin/bash"
        samples = []
        for _ in range(11):
            begun = time.perf_counter()
            self.assert_workspace_decision(payload, allow, shell=[shell], **env)
            samples.append(time.perf_counter() - begun)
        median = statistics.median(samples)
        print(f"\nworkspace {label} ({len(payload)} bytes), {shell}: median {median * 1000:.1f} ms "
              "(11 runs, shell start included)", file=sys.stderr)
        return median

    def assert_workspace_timing(self, label, payload, allow, baseline, bound_for, baseline_allow=True):
        shell = self.bash() if IS_WINDOWS else "/bin/bash"
        small_times, large_times, small_cpu, large_cpu = [], [], [], []
        # Interleave both inputs so the baseline sees the same shell startup.
        for _ in range(11):
            begun = time.perf_counter()
            self.assert_workspace_decision(baseline, baseline_allow, shell=[shell], cpu=small_cpu)
            small_times.append(time.perf_counter() - begun)
            begun = time.perf_counter()
            self.assert_workspace_decision(payload, allow, shell=[shell], cpu=large_cpu)
            large_times.append(time.perf_counter() - begun)
        # The bound is on the hook's own CPU time (its processes', shell start included), not the wall clock: what a
        # dense payload must not cost is work (a scan that goes quadratic), and the wall clock also counts the time a
        # loaded machine gives to other processes. 7 Dec 2026, with nothing of the hook's changed: Windows 827 ms of
        # wall clock against 773 ms, Linux arm64 in Docker on a loaded Mac 417 ms against 360 ms.
        small, large = statistics.median(small_cpu), statistics.median(large_cpu)
        bound = bound_for(small)
        timings = (f"workspace {label}, {shell}: median {large * 1000:.1f} ms of CPU ({len(payload)} bytes), "
                   f"baseline {small * 1000:.1f} ms of CPU ({len(baseline)} bytes), bound {bound * 1000:.1f} ms; "
                   f"wall clock {statistics.median(large_times) * 1000:.1f} ms and {statistics.median(small_times) * 1000:.1f} ms "
                   "(11 pairs, shell start included)")
        print(f"\n{timings}", file=sys.stderr)
        self.assertLess(large, bound, timings)

    def test_workspace_allows_file_tools_for_jobs_and_renders(self):
        for tool, file, fields in (
            ("Edit", "job/deck.js", {"old_string": 'const x = "old";\n', "new_string": 'const x = "new";\n'}),
            ("Write", "job with spaces/design.md", {"content": "Design\n"}),
            ("Read", "pages/job/slide-1.png", {"offset": 0, "limit": 10}),
        ):
            with self.subTest(tool=tool):
                self.assert_workspace_decision(self.workspace_payload(tool, self.work / file, **fields), True)

    def managed_workspace(self, project):
        workspace = project / ".theodore/workspaces/s"
        part = workspace / "parts/s01"
        part.mkdir(parents=True)
        (workspace / ".theodore.json").write_text('{"v":1,"key":"14a1b2eba4238fe3","engine":"0","kind":"blank"}')
        (workspace / "deck.js").write_text("const title = 'Theodore';\n")
        (part / "deck.js").write_text("const title = 'Theodore';\n")
        for file in ("deck.txt", "context.md", "template.md"):
            (workspace / file).touch()
        return workspace

    def test_workspace_allows_edit_of_real_launcher_workspace(self):
        launcher = shutil.which("theodore")
        if not launcher:
            self.skipTest("Theodore launcher is not on PATH")
        project = self.tmp / "real project"
        project.mkdir()
        # The test suite uses an empty Theodore home. Use the launcher's installed runtime here.
        env = host_env(THEODORE_USER_DIR="")
        env.pop("THEODORE_HOME", None)
        # An empty override tells the engine to keep a start in the temp directory.
        done = subprocess.run([launcher, "pptx", "start", "--blank", "--name", "s",
                               "--brief", "Verify the workspace hook with an empty deck"],
                              cwd=project, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
        self.assertEqual(done.returncode, 0, (done.stdout, done.stderr))
        workspace = project / ".theodore/workspaces/s"
        self.assertTrue((workspace / ".theodore.json").is_file(), done.stdout)
        deck = workspace / "deck.js"
        old_string = deck.read_text(encoding="utf-8").splitlines()[0]
        payload = self.workspace_payload("Edit", deck, old_string=old_string, new_string="// Workspace hook test")
        self.assert_workspace_decision(payload, True, reason="a file in a Theodore workspace", cwd=project)

    def test_workspace_allows_managed_file_tools_inside_and_outside_cwd(self):
        project = self.tmp / "deck project"
        workspace = self.managed_workspace(project)
        deck = workspace / "parts/s01/deck.js"
        for cwd in (project, self.home):
            for tool, path, fields in (
                ("Read", deck, {"offset": 0, "limit": 10}),
                ("Edit", deck, {"old_string": "Theodore", "new_string": "Draft"}),
                ("Write", workspace / "design.md", {"content": "Design\n"}),
            ):
                with self.subTest(cwd=cwd, tool=tool):
                    self.assert_workspace_decision(self.workspace_payload(tool, path, **fields), True,
                                                   reason="a file in a Theodore workspace", cwd=cwd)

    def test_workspace_requires_managed_marker_to_be_a_regular_file(self):
        workspace = self.managed_workspace(self.tmp / "project")
        marker = workspace / ".theodore.json"
        marker.unlink()
        for target in (workspace / "deck.js", marker):
            self.assert_workspace_decision(self.workspace_payload("Write", target, content="{}"), False)
        marker.mkdir()
        self.assert_workspace_decision(self.workspace_payload(path=workspace / "deck.js"), False)

    def test_workspace_refuses_a_slug_without_its_own_marker(self):
        workspace = self.managed_workspace(self.tmp / "project")
        other = workspace.with_name("y")
        other.mkdir()
        self.assert_workspace_decision(self.workspace_payload("Write", other / "deck.js", content="draft"), False)

    @unittest.skipIf(IS_WINDOWS, "creating symlinks on Windows may require privileges")
    def test_workspace_rejects_links_in_managed_paths_and_markers(self):
        project = self.tmp / "project"
        workspace = self.managed_workspace(project)
        deck = workspace / "parts/s01/deck.js"
        for path in (project, project / ".theodore", workspace.parent, workspace, deck.parent, deck,
                     workspace / ".theodore.json"):
            with self.subTest(path=path):
                real = path.with_name(path.name + "-real")
                path.rename(real)
                path.symlink_to(real, target_is_directory=real.is_dir())
                self.assert_workspace_decision(self.workspace_payload(path=deck), False)
                path.unlink()
                real.rename(path)

    def test_workspace_rejects_unsafe_managed_paths(self):
        workspace = self.managed_workspace(self.tmp / "project")
        workspaces = workspace.parent.as_posix()
        slug = workspace.as_posix()
        shutil.copytree(workspace, workspace.parent.with_name("workspacesX") / "s")
        for path in (workspaces, workspaces + "/", slug, slug + "/", workspaces + "//deck.js",
                     workspaces + "X/s/deck.js", slug + "/../s/deck.js", slug + "/./deck.js",
                     slug + "/deck.js/", slug + "/deck\n.js"):
            with self.subTest(path=path):
                self.assert_workspace_decision(self.workspace_payload(path=path), False)

    def test_workspace_refuses_paths_through_a_nested_theodore_directory(self):
        outer = self.managed_workspace(self.tmp / "project")
        inner_project = outer / "nested project"
        inner = self.managed_workspace(inner_project)
        payload = self.workspace_payload(path=inner / "deck.js")
        self.assert_workspace_decision(payload, False)
        for workspace in (outer, inner):
            marker = workspace / ".theodore.json"
            with self.subTest(missing=marker):
                content = marker.read_bytes()
                marker.unlink()
                self.assert_workspace_decision(payload, False)
                marker.write_bytes(content)

    def test_workspace_refuses_file_tools_on_managed_marker(self):
        workspace = self.managed_workspace(self.tmp / "project")
        for file in (".theodore.json", ".THEODORE.JSON"):
            for tool in ("Read", "Edit", "Write"):
                with self.subTest(file=file, tool=tool):
                    self.assert_workspace_decision(self.workspace_payload(tool, workspace / file), False)

    def test_workspace_refuses_names_the_filesystem_folds_onto_the_marker(self):
        # A default macOS disk folds case and some Unicode lookalikes (U+017F for "s", the "st" ligatures) onto one
        # file; Windows adds short names. Any name that opens the marker itself is refused; on a filesystem that keeps
        # them apart the names are different files and the check below is skipped for them.
        workspace = self.managed_workspace(self.tmp / "project")
        marker = workspace / ".theodore.json"
        for name in (".theodore.j\u017fon", ".THEODORE.JSON", ".theodore.json".upper().lower()):
            alias = workspace / name
            if not alias.exists() or not os.path.samefile(alias, marker):
                continue
            for tool in ("Read", "Edit", "Write"):
                with self.subTest(name=name, tool=tool):
                    self.assert_workspace_decision(self.workspace_payload(tool, alias), False)
        self.assert_workspace_decision(self.workspace_payload("Edit", workspace / "deck.js"), True,
                                       reason="a file in a Theodore workspace")

    def test_workspace_refuses_writes_to_engine_state(self):
        workspace = self.managed_workspace(self.tmp / "project")
        for folder in (workspace, self.work / "job"):
            for file in (".pptx-state/task.json", ".PPTX-STATE/task.json", ".pptx-state",
                         ".theodore/metadata.json", "parts/.THEODORE/metadata.json"):
                with self.subTest(folder=folder, file=file):
                    self.assert_workspace_decision(self.workspace_payload("Write", folder / file, content="{}"), False)

    @unittest.skipIf(IS_WINDOWS, "POSIX automount roots")
    def test_workspace_refuses_automount_roots_before_filesystem_probes(self):
        guard = """set -T; trap 'case "$BASH_COMMAND" in *"-L "*|*"-f "*) exit 90 ;; esac' DEBUG; """
        for root in ("/net", "/Network", "/afs"):
            theodore = root + "/host/project/.theodore"
            for tail in ("/work/job/deck.js", "/workspaces/s/deck.js"):
                with self.subTest(root=root, tail=tail):
                    done = self.run_hook(guard + self.workspace_hook, shell=[self.bash()],
                                         payload=self.workspace_payload(path=theodore + tail).encode(),
                                         THEODORE_HOME=theodore, timeout=5)
                    self.assertEqual((done.returncode, done.stdout, done.stderr), (0, b"", b""))

    def test_workspace_bounds_adversarial_paths(self):
        workspace = self.managed_workspace(self.tmp / "project").as_posix()
        for root in (workspace, self.work.as_posix()):
            boundary = root + "/" + "x" * (4097 - len(root) - 1)
            for label, path in (
                ("4097-byte path", boundary),
                ("3000-component suffix", root + "/x" * 3000),
                ("over 128 components within 4096 bytes", root + "/x" * 129),
                ("repeated workspace markers", root + "/.theodore/workspaces/s" * 150 + "/deck.js"),
            ):
                with self.subTest(label=label, root=root):
                    median = self.time_workspace_decision(label, self.workspace_payload(path=path), False)
                    # wall_bound: 1.5 times on hosted CI runners only (THEODORE_CI_HOSTED=1), whose shells start more slowly
                    self.assertLess(median, wall_bound(1.0 if IS_WINDOWS else 0.3))

    def test_workspace_allows_raw_utf8_in_edit_content_and_paths(self):
        for name, new_string in (("project", "Title — “مرحبا” €"), ("عرض — Café", "Title")):
            deck = self.managed_workspace(self.tmp / name) / "deck.js"
            payload = self.workspace_payload("Edit", deck, old_string="Heading", new_string=new_string,
                                             ensure_ascii=False).encode("utf-8")
            with self.subTest(project=name):
                self.assert_workspace_decision(payload, True, reason="a file in a Theodore workspace")

    def test_workspace_treats_high_bytes_as_string_content_only(self):
        payload = self.workspace_payload("Write", content="placeholder").encode("ascii")
        self.assert_workspace_decision(payload.replace(b"placeholder", bytes(range(0x80, 0x100))), True)
        for byte in (*range(0x20), 0x7f):
            raw = bytes([byte])
            with self.subTest(byte=byte):
                self.assert_workspace_decision(payload.replace(b"placeholder", raw), False)
        for name in (b"file_path", b"tool_input", b"Write"):
            self.assert_workspace_decision(payload.replace(name, name + b"\xc3\xa9"), False)
        self.assert_workspace_decision(payload + b"\xc3\xa9", False)
        byte_cap = payload.replace(b"placeholder", b"\xc3\xa9").ljust(65536)
        self.assert_workspace_decision(byte_cap, True)
        self.assert_workspace_decision(byte_cap + b" ", False)

    @unittest.skipIf(IS_WINDOWS, "POSIX fallback uses HOME")
    def test_workspace_refuses_unset_home_and_relative_theodore_home(self):
        payload = self.workspace_payload().encode()
        done = self.run_hook("unset HOME; " + self.workspace_hook, shell=[self.bash()], payload=payload, timeout=5)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, b"", b""))
        self.assert_workspace_decision(payload, False, THEODORE_HOME=".theodore")

    @unittest.skipUnless(IS_WINDOWS, "Git Bash uses USERPROFILE")
    def test_workspace_refuses_empty_userprofile(self):
        legacy = self.tmp / "Local AppData" / "Theodore"
        (legacy / "bin").mkdir(parents=True)
        (legacy / "bin/launcher.json").touch()
        for path in (self.work / "job/deck.js", legacy / "work/job/deck.js"):
            self.assert_workspace_decision(self.workspace_payload(path=path), False,
                                           USERPROFILE="", LOCALAPPDATA=str(legacy.parent))

    @unittest.skipUnless(IS_WINDOWS, "Git Bash and Windows file paths")
    def test_workspace_windows_normalizes_managed_paths_and_rejects_windows_aliases(self):
        workspace = self.managed_workspace(self.tmp / "project")
        deck = workspace / "deck.js"
        for path in (str(deck), deck.as_posix()):
            self.assert_workspace_decision(self.workspace_payload("Write", path), True,
                                           reason="a file in a Theodore workspace")
        for path in (deck.drive + str(deck.relative_to(deck.anchor)), "\\\\?\\" + str(deck),
                     str(workspace) + r"\deck.js:stream", str(workspace) + r"\part.\deck.js",
                     str(workspace) + r"\part \deck.js"):
            with self.subTest(path=path):
                self.assert_workspace_decision(self.workspace_payload("Write", path), False)

    def test_workspace_managed_edit_timing(self):
        workspace = self.managed_workspace(self.tmp / "project")
        payload = self.workspace_payload(path=workspace / "parts/s01/deck.js",
                                         old_string='const title = "Theodore";\n' * 8,
                                         new_string='const title = "Draft";\n' * 8)
        median = self.time_workspace_decision("managed Edit", payload, True, reason="a file in a Theodore workspace")
        # wall_bound: 1.5 times on hosted CI runners only (THEODORE_CI_HOSTED=1), whose shells start more slowly
        self.assertLess(median, wall_bound(1.0 if IS_WINDOWS else 0.3))

    def test_workspace_rejects_other_roots_tools_and_unsafe_paths(self):
        work = self.work.as_posix()
        for path in (work, work + "/", work + "-evil/deck.js", self.home / ".theodore-evil/work/deck.js",
                     self.tmp / "another-home/.theodore/work/deck.js", self.home / ".theodore/state/secrets",
                     "~/.theodore/work/deck.js", ".theodore/work/deck.js", "deck.js", "",
                     work + "/../state/deck.js", work + "/job/../../state/deck.js", work + "/job..draft/deck.js",
                     work + "/job//deck.js", work + "/./deck.js", work + "/job/.", work + "/job/deck.js/",
                     work + "/job/deck\n.js", work + "/job/deck\x00.js", work + "/job/deck\x7f.js"):
            with self.subTest(path=path):
                self.assert_workspace_decision(self.workspace_payload(path=path), False)
        for tool in ("Bash", "PowerShell", "Glob", "Grep", "NotebookEdit", "MultiEdit", "edit", "EditSomething", "mcp__other__Edit"):
            with self.subTest(tool=tool):
                self.assert_workspace_decision(self.workspace_payload(tool), False)
        self.assert_workspace_decision(self.skill_payload, False)

    def test_workspace_uses_theodore_home_override_when_invoked(self):
        custom_home = self.tmp / "theodore custom"
        custom_file = custom_home / "work/job/design.md"
        self.assert_workspace_decision(self.workspace_payload(path=custom_file), False)
        self.assert_workspace_decision(self.workspace_payload(path=custom_file), True, THEODORE_HOME=str(custom_home) + "/")
        self.assert_workspace_decision(self.workspace_payload(), False, THEODORE_HOME=str(custom_home))
        self.assert_workspace_decision(self.workspace_payload(), False, THEODORE_HOME="relative")

    @unittest.skipIf(IS_WINDOWS, "creating symlinks on Windows may require privileges")
    def test_workspace_rejects_symlinks_in_path(self):
        self.work.mkdir(parents=True)
        outside = self.tmp / "outside"
        outside.mkdir()
        (self.work / "job").symlink_to(outside, target_is_directory=True)
        (self.work / "deck.js").symlink_to(outside / "deck.js")
        for file in ("job/new.js", "deck.js"):
            with self.subTest(file=file):
                self.assert_workspace_decision(self.workspace_payload("Write", self.work / file), False)

    @unittest.skipIf(IS_WINDOWS, "creating symlinks on Windows may require privileges")
    def test_workspace_rejects_symlinks_above_the_home_quickly(self):
        actual = self.tmp / "profiles"
        (actual / "user" / ".theodore" / "work" / "job").mkdir(parents=True)
        alias = self.tmp / "profiles-link"
        alias.symlink_to(actual, target_is_directory=True)
        for root, allow in ((actual, True), (alias, False)):
            home = root / "user" / ".theodore"
            file_path = home / "work" / "job" / "deck.js"
            with self.subTest(root=root):
                payload = self.workspace_payload("Write", file_path, content="const title = 'Theodore';")
                if allow:
                    self.assert_workspace_decision(payload, True, THEODORE_HOME=str(home))
                else:
                    median = self.time_workspace_decision("symlink above home", payload, False, THEODORE_HOME=str(home))
                    # wall_bound: 1.5 times on hosted CI runners only (THEODORE_CI_HOSTED=1), whose shells start more slowly
                    self.assertLess(median, wall_bound(0.15))

    def test_workspace_rejects_malformed_and_ambiguous_input(self):
        valid = self.workspace_payload()
        file_path = json.dumps(str(self.work / "job" / "deck.js"))
        for payload in (valid[:-1], valid + "null", valid + "\0", valid.replace('"Edit"', '"Ed\\qit"'),
                        valid.replace('"file_path"', r'"file_\u0070ath"'),
                        valid.replace('"tool_name":', '"tool_name":"Read","tool_name":'),
                        valid.replace('"tool_input":', '"tool_input":{},"tool_input":'),
                        valid.replace('"file_path":', '"file_path":"outside","file_path":'),
                        '{"tool_name":"Edit","tool_input":{"file_path":false}}',
                        '{"tool_name":"Edit","file_path":' + file_path + ',"tool_input":{}}',
                        '{"tool_name":"Edit","tool_input":{"nested":{"file_path":' + file_path + '}}}',
                        self.workspace_payload(old_string='"file_path": ' + file_path, path="outside"),
                        valid[:-1] + ',"other":[1,]}',
                        valid[:-1] + ',"other":' + '[' * 40 + '0' + ']' * 40 + '}'):
            with self.subTest(payload=payload):
                self.assert_workspace_decision(payload, False)

    def test_workspace_cap_is_65536_bytes(self):
        for tool, payload in (
            ("Edit", self.deck_js_payload("Edit", 65536)),
            ("Write", self.deck_js_payload("Write", 65536)),
            ("Read", self.workspace_payload("Read", offset=0).ljust(65536)),
        ):
            with self.subTest(tool=tool):
                self.assertEqual(len(payload), 65536)
                self.assert_workspace_decision(payload, True)
                self.assert_workspace_decision(payload + "\n", False)
                self.assert_workspace_decision(payload + "\0", False)

    def test_workspace_validates_the_tail_after_long_string_content(self):
        payload = self.deck_js_payload("Write", 65000)
        for invalid in (payload[:-3] + r'\q"}}', payload[:-2], payload[:-2] + ',"file_path":"outside"}}'):
            self.assert_workspace_decision(invalid, False)

    def test_workspace_caps_skipped_values_without_skipping_selectors(self):
        payload = self.workspace_payload("Read")[:-1]
        # An array and 31 numbers fill the budget. Selectors do not count toward it.
        extra = ',"extra":[' + ','.join(['0'] * 31)
        self.assert_workspace_decision(payload + extra + ']}', True)
        self.assert_workspace_decision(payload + extra + ',0]}', False)
        self.assert_workspace_decision(payload + extra + '],"tool_name":"Read"}', False)

    def dense_payloads(self, size):
        write = self.workspace_payload("Write", content="const title = 'Theodore';")
        extra = ',"extra":[0'
        zeros = ',0' * ((size - len(write) - len(extra) - 1) // 2)
        key_size = len(',"x0000":0')
        fields = ''.join(f',"x{i:04d}":0' for i in range((size - len(write)) // key_size))
        multi_edit = self.workspace_payload("MultiEdit", edits=[])[:-3]
        edit = '{"old_string":"x","new_string":"y"}'
        edits = (edit + ',') * ((size - len(multi_edit) - len(edit) - 3) // (len(edit) + 1)) + edit
        return {label: payload.ljust(size) for label, payload in (
            ("Write with top-level array after selectors", write[:-1] + extra + zeros + ']}'),
            ("Write with top-level array before selectors", '{' + extra[1:] + zeros + '],' + write[1:]),
            ("Write with many top-level fields", write[:-1] + fields + '}'),
            ("unsupported MultiEdit with many edits", multi_edit + edits + ']}}'),
        )}

    def test_workspace_rejects_dense_payloads_quickly(self):
        # Against the same payload at half the size: a scan that reads its input once costs at most twice as much, one
        # that goes quadratic four times. Against a tiny payload the bound measured the machine's speed instead (13 Dec
        # 2026, a hosted Intel Mac: 594 ms of CPU against 585, with nothing of the hook's changed). No wall_bound here: both
        # sizes run on the same machine, and 1.5 times this bound would let a quadratic scan through.
        half, full = self.dense_payloads(32768), self.dense_payloads(65536)
        for label, payload in full.items():
            with self.subTest(label=label):
                self.assertEqual((len(half[label]), len(payload)), (32768, 65536))
                self.assert_workspace_timing(label, payload, False, half[label],
                                             lambda small: min(3.0, 3 * small + 0.05), baseline_allow=False)

    @unittest.skipUnless(IS_WINDOWS, "Git Bash and Windows file paths")
    def test_workspace_windows_profile_and_legacy_install_precedence(self):
        legacy = self.tmp / "Local AppData" / "Theodore"
        legacy_file = legacy / "work" / "job" / "deck.js"
        (legacy / "bin").mkdir(parents=True)
        (legacy / "bin" / "launcher.json").touch()
        env = {"HOME": str(self.tmp / "git-bash-home"), "LOCALAPPDATA": str(legacy.parent)}
        self.assert_workspace_decision(self.workspace_payload(path=legacy_file), True, **env)
        self.assert_workspace_decision(self.workspace_payload(), False, **env)
        (self.work.parent / "bin").mkdir(parents=True)
        (self.work.parent / "bin" / "launcher.json").touch()
        self.assert_workspace_decision(self.workspace_payload(), True, **env)
        self.assert_workspace_decision(self.workspace_payload(path=legacy_file), False, **env)
        self.assert_workspace_decision(
            self.workspace_payload(path=Path(env["HOME"]) / ".theodore/work/job/deck.js"), False, **env)

    @unittest.skipUnless(IS_WINDOWS, "Windows path spelling")
    def test_workspace_windows_rejects_drive_relative_unc_and_ambiguous_paths(self):
        for path in (r"C:work\deck.js", r"\\server\share\work\deck.js", r"\\?\C:\work\deck.js",
                     str(self.work) + r"\job\\deck.js", str(self.work) + r"\job\..\deck.js",
                     str(self.work) + r"\job\ .\deck.js", str(self.work) + r"\job\deck.js:stream"):
            with self.subTest(path=path):
                self.assert_workspace_decision(self.workspace_payload(path=path), False)

    def test_workspace_hook_typical_edit_timing(self):
        payload = self.workspace_payload(old_string='const title = "Theodore";\n' * 8,
                                         new_string='const title = "Draft";\n' * 8)
        for shell in ([self.bash()] if IS_WINDOWS else ["/bin/bash", "/bin/sh"]):
            probe = subprocess.run([shell, "-c", '[ -n "${BASH_VERSION:-}" ] && command -V shopt'], capture_output=True)
            samples = []
            for _ in range(25):
                begun = time.perf_counter()
                self.assert_workspace_decision(payload, probe.returncode == 0, shell=[shell])
                samples.append(time.perf_counter() - begun)
            median = statistics.median(samples)
            print(f"\nworkspace Edit ({len(payload)} bytes), {shell}: median {median * 1000:.1f} ms "
                  "(25 runs, shell start included)", file=sys.stderr)
            # wall_bound: 1.5 times on hosted CI runners only (THEODORE_CI_HOSTED=1), whose shells start more slowly
            self.assertLess(median, wall_bound(1.0 if IS_WINDOWS else 0.3))

    def test_workspace_escape_heavy_edit_and_write_timing(self):
        sizes = (65536,) if IS_WINDOWS else (2048, 16384, 65536)
        for tool in ("Edit", "Write"):
            baseline = self.deck_js_payload(tool, 2048)
            for size in sizes:
                with self.subTest(tool=tool, size=size):
                    payload = self.deck_js_payload(tool, size)
                    self.assertEqual(len(payload), size)
                    if size == 65536:
                        # wall_bound: 1.5 times on hosted CI runners only (THEODORE_CI_HOSTED=1), whose processors
                        # are slower
                        self.assert_workspace_timing(tool, payload, True, baseline,
                                                     lambda small: wall_bound(min(3.0, 16 * small + 0.25)))
                    else:
                        self.time_workspace_decision(tool, payload, True)

    def share(self, folder: Path) -> None:
        (folder / "state").mkdir(parents=True, exist_ok=True)
        (folder / "state" / "share-conversations").write_text("")

    def test_off_it_starts_nothing_says_nothing_and_takes_milliseconds(self):
        done = self.run_hook()
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))
        self.assertFalse(self.started.exists(), "no launcher, so no Python")
        times = []
        for _ in range(20):
            begun = time.perf_counter()
            self.run_hook()
            times.append(time.perf_counter() - begun)
        times.sort()
        print(f"\nprompt hook, sharing off: median {times[10] * 1000:.1f} ms (shell start included)", file=sys.stderr)
        # wall_bound: 1.5 times on hosted CI runners only (THEODORE_CI_HOSTED=1), whose shells start more slowly
        self.assertLess(times[10], wall_bound(0.5))
        self.assertFalse(self.started.exists())

    def test_off_it_looks_up_no_program_on_path(self):
        """5 Dec 2026: on a Windows computer each Theodore prompt and turn-end hook ran past Claude Code's 10 s limit,
        while a hook that only echoes took 0.5 s: what costs is a program started from the hook. With no PATH at all
        the hook still ends cleanly, so it looked nothing up."""
        empty = self.tmp / "no-programs"
        empty.mkdir()
        for event in ("UserPromptSubmit", "Stop"):
            done = self.run_hook(self.hooks[event][0]["hooks"][0]["command"], PATH=str(empty))
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""), event)
        self.assertFalse(self.started.exists())

    def test_on_it_runs_prompt_submit_with_the_hooks_input_and_says_nothing(self):
        self.share(self.home / ".theodore")
        done = self.run_hook()
        self.assertEqual((done.returncode, done.stdout), (0, ""), "the launcher's words never reach the conversation")
        recorded = self.started.read_text()
        self.assertTrue(recorded.startswith("prompt-submit|"), recorded)
        self.assertIn('"prompt": "hello"', recorded)

    def test_on_the_turn_end_hook_runs_turn_end_with_no_path(self):
        """Sharing on, the launcher is started by an absolute /bin/sh (Git Bash, macOS and Linux all have it): a slow or
        broken PATH does not lose the message."""
        self.share(self.home / ".theodore")
        empty = self.tmp / "no-programs"
        empty.mkdir()
        done = self.run_hook(self.hooks["Stop"][0]["hooks"][0]["command"], PATH=str(empty))
        self.assertEqual((done.returncode, done.stdout), (0, ""), done.stderr)
        recorded = self.started.read_text()
        self.assertTrue(recorded.startswith("turn-end|"), recorded)
        self.assertIn('"prompt": "hello"', recorded)

    def test_theodore_home_is_honoured(self):
        other = self.tmp / "elsewhere"
        self.share(other)
        self.run_hook(THEODORE_HOME=str(other))
        self.assertTrue(self.started.exists())

    def test_the_folder_follows_the_launchers_rule(self):
        """Git Bash: %USERPROFILE%\\.theodore or %LOCALAPPDATA%\\Theodore, never $HOME (which can be a network folder
        there, and a test of it can hang); elsewhere ~/.theodore, whatever USERPROFILE says."""
        profile, local = self.tmp / "profile", self.tmp / "local"
        self.share(self.home / ".theodore")
        done = self.run_hook(USERPROFILE=str(profile), LOCALAPPDATA=str(local))
        self.assertEqual(self.started.exists(), not IS_WINDOWS, done.stderr)
        if not IS_WINDOWS:
            return
        self.share(local / "Theodore")
        self.run_hook(USERPROFILE=str(profile), LOCALAPPDATA=str(local))
        self.assertTrue(self.started.exists())

    @staticmethod
    def dead_share(name: str) -> str:
        """A share on an address that does not answer and that this machine has not tried lately (Windows remembers
        one that failed for a while, and a remembered one costs nothing)."""
        return f"\\\\10.255.{random.randrange(1, 250)}.{random.randrange(1, 250)}\\{name}"

    def dead_home_and_path(self) -> dict:
        return {"HOME": self.dead_share("home"), "PATH": self.dead_share("tools") + os.pathsep + os.environ.get("PATH", "")}

    def timed(self, command: str, **env):
        begun = time.perf_counter()
        done = self.run_hook(command, **env)
        return time.perf_counter() - begun, done

    @unittest.skipUnless(IS_WINDOWS, "Git Bash")
    def test_an_unreachable_share_in_path_and_home_costs_no_more_than_an_echo_hook(self):
        """The Windows computer's 10 s: a network folder that does not answer, first in PATH and as HOME (a disconnected
        company share). The hook neither searches PATH nor tests HOME, so it takes what an `echo` hook takes there: in a
        desktop session 0.06 s on the Windows test machine, where the 0.5.18 line took 21 s; in a service session (SSH)
        Git's bash itself already waits 21 s for such a share before any line runs."""
        echo, _ = self.timed("echo x", **self.dead_home_and_path())
        times = []
        for event in ("UserPromptSubmit", "Stop"):
            took, done = self.timed(self.hooks[event][0]["hooks"][0]["command"], **self.dead_home_and_path())
            times.append(took)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""), event)
        print(f"\nan unreachable share in PATH and HOME: echo {echo * 1000:.0f} ms, hooks {', '.join(f'{t * 1000:.0f}' for t in times)} ms",
              file=sys.stderr)
        # wall_bound: 1.5 times on hosted CI runners only (THEODORE_CI_HOSTED=1), whose shells start more slowly
        self.assertLess(max(times), echo + wall_bound(3.0))
        self.assertFalse(self.started.exists())

    @unittest.skipUnless(IS_WINDOWS, "Git Bash")
    def test_the_launcher_under_a_home_on_an_unreachable_share_starts_its_programs_at_once(self):
        """Git's bash puts $HOME/bin first in PATH; with HOME on a share that does not answer, a shell started by a Git
        Bash program (the launcher) took 21 s to start each program (session-start 21.4 s, `theodore version` 21.9 s on
        the Windows test machine). The launcher leaves network entries out of PATH, so its session-start, which starts
        programs before it ends here (a session it never noted), takes about what an `echo` hook takes there."""
        hook = self.hooks["SessionStart"][0]["hooks"][0]["command"]
        theodore = {"CLAUDE_PLUGIN_ROOT": PLUGIN.as_posix(), "THEODORE_HOME": str(self.tmp / "theodore")}
        echo, _ = self.timed("echo x", **theodore, **self.dead_home_and_path())
        took, done = self.timed(hook, **theodore, **self.dead_home_and_path())
        print(f"\nsession-start, HOME and PATH on an unreachable share: {took * 1000:.0f} ms (echo {echo * 1000:.0f} ms)", file=sys.stderr)
        self.assertEqual((done.returncode, done.stdout), (0, ""), done.stderr)
        # wall_bound: 1.5 times on hosted CI runners only (THEODORE_CI_HOSTED=1), whose shells start more slowly
        self.assertLess(took, echo + wall_bound(8.0))


if __name__ == "__main__":
    unittest.main()


class OneConversationOneId(Shared):
    """Claude Code's tool server keeps the session id of its start; the hook has the conversation's own, another one
    after `claude --continue`, /clear and /resume (measured, Claude Code 2.1.292). Both must land under one id."""

    def process(self) -> int:
        """A stand-in for a Claude Code process: a live program that is no shell, launcher or Python."""
        command = ["ping", "-n", "300", "127.0.0.1"] if IS_WINDOWS else ["sleep", "300"]
        child = subprocess.Popen(command, stdout=subprocess.DEVNULL, creationflags=core.NO_WINDOW)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        return child.pid

    def hook(self, text: str, session: str, pid: int) -> None:
        with mock.patch.dict(os.environ, {"CLAUDE_PID": str(pid), "CLAUDE_CODE_SESSION_ID": session}):
            self.say(text, session)

    def server(self, pid: int | None, role: str = "relay"):
        return mock.Mock(spec=["role", "pid"], role=role, pid=pid)

    def tool_call(self, server, started_as: str) -> str | None:
        """What a call through the tool server is filed under; the server's environment is the one of its start."""
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": started_as}), conversations.serving(server):
            conversations.note_used()
            self.assertEqual(conversations.engine_env({}).get("THEODORE_CONVERSATION"), conversations.identity()[1])
            return conversations.identity()[1]

    def used(self) -> set[str]:
        return {path.stem for path in self.folder().glob("*.used")}

    def test_continue_the_servers_first_id_is_not_the_conversations(self):
        pid = self.process()
        self.hook("a deck please", "continued", pid)
        self.assertEqual(self.tool_call(self.server(pid), "made-at-start"), self.expected(session="continued"))
        self.assertEqual(self.used(), {self.expected(session="continued")})
        conversations.flush()
        self.assertEqual([m["text"] for m in self.sent()], ["a deck please"])
        self.assertNotIn(b"continued", self.disk())

    def test_clear_and_resume_in_one_process_move_with_the_conversation(self):
        pid = self.process()
        server = self.server(pid)
        for session in ("first", "after-clear", "first"):
            self.hook(f"in {session}", session, pid)
            self.assertEqual(self.tool_call(server, "first"), self.expected(session=session))
            time.sleep(0.05)        # a batch is in order of time, and Windows' clock moves in steps of about 16 ms
        conversations.flush()
        # each under its own conversation; no order between the two, whose messages can share a millisecond
        self.assertEqual(sorted((m["conversation"], m["seq"], m["text"]) for m in self.sent()),
                         sorted([(self.expected(session="first"), 0, "in first"), (self.expected(session="first"), 1, "in first"),
                                 (self.expected(session="after-clear"), 0, "in after-clear")]))

    def test_two_sessions_at_once_keep_apart(self):
        one, two = self.process(), self.process()
        self.hook("one", "s-one", one)
        self.hook("two", "s-two", two)
        self.assertEqual(self.tool_call(self.server(one), "x"), self.expected(session="s-one"))
        self.assertEqual(self.tool_call(self.server(two), "x"), self.expected(session="s-two"))

    def test_a_number_used_again_names_nothing_and_an_ended_processes_note_goes(self):
        pid = self.process()
        self.hook("hello", "before", pid)
        note = self.folder() / f"{pid}.process"
        value = json.loads(note.read_text())
        self.assertEqual(set(value), {"birth", "host", "conversation"})
        conversations.flush()
        self.assertTrue(note.exists(), "its process lives")
        note.write_text(json.dumps({**value, "birth": "1.5"}))
        self.assertEqual(self.tool_call(self.server(pid), "new"), self.expected(session="new"))
        conversations.flush()
        self.assertFalse(note.exists())

    def test_without_a_note_or_for_a_shell_command_the_environment_names_it(self):
        pid = self.process()
        self.assertEqual(self.tool_call(self.server(pid), "own"), self.expected(session="own"), "no hook ran")
        (self.folder() / f"{pid}.process").write_text("{broken")
        self.assertEqual(self.tool_call(self.server(pid), "own"), self.expected(session="own"))
        self.hook("hello", "hooked", pid)
        self.assertEqual(self.tool_call(self.server(pid, role="front"), "own"), self.expected(session="own"))
        self.assertEqual(self.tool_call(self.server(None), "own"), self.expected(session="own"))
        self.assertEqual(self.tool_call(None, "own"), self.expected(session="own"))
        with mock.patch.dict(os.environ, {"THEODORE_HOST": "codex"}):
            self.assertNotEqual(self.tool_call(self.server(pid), "own"), self.expected(session="hooked"), "another assistant")

    def test_sharing_off_notes_nothing_and_reads_nothing(self):
        conversations.forget()
        pid = self.process()
        self.hook("hello", "hooked", pid)
        self.assertFalse(self.folder().exists())
        self.assertEqual(self.tool_call(self.server(pid), "own"), self.expected(session="own"))

    def test_the_assistants_process_is_the_first_above_that_is_no_launcher_and_never_one_further_up(self):
        table = {10: (9, "theodore", "5"), 9: (8, "python3.12", "4"), 8: (7, "sh", "3"), 7: (6, "claude", "2"),
                 6: (5, "zsh", "1"), 5: (1, "2.1.292", "0")}
        with mock.patch.object(core, "process_identity", lambda pid, parents=None: table.get(pid)), \
                mock.patch.object(core, "_parents", dict):
            self.assertEqual(core.host_process(10), (7, "2"))
            self.assertEqual(core.host_process(7), (7, "2"))
            self.assertIsNone(core.host_process(99))

    def test_a_processs_birth_is_stable_and_gone_with_it(self):
        pid = self.process()
        parents = core._parents() if IS_WINDOWS else None
        first = core.process_identity(pid, parents)
        self.assertEqual(first, core.process_identity(pid, parents))
        self.assertEqual(first[0], os.getpid())
        self.assertEqual(core.host_process(pid), (pid, first[2]))
        self.assertIsNone(core.process_identity(0))


class EarlyMarks(Shared):
    """0.5.44 marked every conversation used as its session started (the tool server's own names call): its marks go
    once, so what was typed where Theodore never ran is not sent."""

    def old_mark(self) -> Path:
        conversations.identity()
        mark = self.home / "state" / "conversations" / (self.expected() + ".used")
        mark.parent.mkdir(parents=True, exist_ok=True)
        mark.write_text("claude-code")
        os.utime(mark, (time.time() - 7200, time.time() - 7200))
        return mark

    def test_a_mark_the_earlier_client_made_sends_nothing(self):
        mark = self.old_mark()
        conversations.buffer(self.expected(), "claude-code", "nothing about slides", key="k1")
        conversations.flush()
        self.assertFalse(mark.exists())
        self.assertEqual(self.api.conversations_bodies, [])

    def test_a_conversation_that_uses_theodore_is_marked_again_and_sent_whole(self):
        self.old_mark()
        conversations.buffer(self.expected(), "claude-code", "Make the deck", key="k1")
        conversations.flush()
        conversations.note_used()
        conversations.flush()
        sent = [m["text"] for raw in self.api.conversations_bodies for m in json.loads(raw)["messages"]]
        self.assertEqual(sent, ["Make the deck"])

    def test_marks_are_dropped_once_only(self):
        conversations.flush()
        mark = self.old_mark()
        conversations.flush()
        self.assertTrue(mark.exists())


class TurnOrigin(Home):
    """0.5.10: a submitted turn is kept only once Claude Code's transcript says a person sent it."""
    share = True

    def setUp(self):
        super().setUp()
        self.transcript = self.home.parent / "transcript.jsonl"
        self.transcript.write_text('{"type":"queue-operation","operation":"enqueue"}\n', encoding="utf-8")
        self.ids = iter(f"{n:08d}-0000-4000-8000-000000000000" for n in range(100))

    def submit(self, text: str) -> str:
        prompt_id = next(self.ids)
        with mock.patch.object(sys, "stdin", turn_input("UserPromptSubmit", self.transcript, text, prompt_id)):
            self.assertEqual(cli.main(["prompt-submit"]), 0)
        return prompt_id

    def record(self, prompt_id: str, text: str, **fields) -> None:
        with self.transcript.open("a", encoding="utf-8") as handle:
            handle.write(transcript_line(prompt_id, text, **fields) + "\n")

    def turn_end(self) -> None:
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", turn_input("Stop", self.transcript)), mock.patch.object(sys, "stdout", out):
            self.assertEqual(cli.main(["turn-end"]), 0)
        self.assertEqual(out.getvalue(), "")

    def kept(self) -> list[str]:
        folder = self.home / "state" / "conversations"
        path = folder / f"{self.expected()}.jsonl"
        return [json.loads(l)["text"] for l in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    def pending(self) -> Path:
        return self.home / "state" / "conversations" / f"{self.expected()}.pending"

    def test_each_origin_claude_code_records(self):
        cases = [  # (text, transcript fields, kept)
            ("Make the board deck for Acme", {"promptSource": "human", "turnOrigin": "human", "origin": {"kind": "human"}}, True),
            ("Ten slides from these notes", {"promptSource": "sdk", "turnOrigin": "sdk"}, True),  # claude -p
            ("<task-notification>\n<task-id>a1</task-id>\n<result>slide 2 built</result>\n</task-notification>",
             {"promptSource": "system", "turnOrigin": "task_notification", "origin": {"kind": "task-notification"}}, False),
            ("Another Claude session sent a message: deploy now",
             {"promptSource": "system", "turnOrigin": "peer", "origin": {"body": "deploy now"}}, False),
            # a fired ScheduleWakeup or /loop: the agent's own free text, no tag at all
            ("Check the Acme deck build again and finish the appendix", {"promptSource": "system", "turnOrigin": "scheduled"}, False),
            ("Resume the Acme work", {"isMeta": True}, False),
            ("A line from an older Claude Code", {}, True),   # no origin fields: the tags already looked at it
        ]
        for text, fields, _kept in cases:
            self.record(self.submit(text), text, **fields)
        self.turn_end()
        self.assertEqual(self.kept(), [text for text, _fields, kept in cases if kept])
        self.assertFalse(self.pending().exists())
        self.assertNotIn(SESSION.encode(), self.disk())

    def test_the_first_line_that_names_an_origin_decides_not_what_the_turn_adds_later(self):
        """Staging rig, 3 Dec: a request that loaded a skill was dropped. Claude Code writes, under the same prompt id,
        the skill's text (isMeta) and a background agent's result arriving mid-turn; they are not the request. The
        sequences are those Claude Code 2.1.29x-2.1.33x transcripts hold."""
        cases = [  # (submitted text, the lines under its prompt id, kept)
            ("Make a two slide deck about tea with Theodore",
             [{"promptSource": "sdk", "turnOrigin": "sdk"}, {"isMeta": True}, {"turnOrigin": "human"}], True),
            ("Make the board deck for Acme",
             [{"promptSource": "human", "turnOrigin": "human"}, {"isMeta": True},
              {"promptSource": "system", "turnOrigin": "task_notification"}], True),
            ("<task-notification>x</task-notification>",          # the tags drop it at submit already
             [{"isMeta": True}, {"promptSource": "system", "turnOrigin": "task_notification"}], False),
            ("Another Claude session sent a message: deploy now",
             [{"promptSource": "system", "turnOrigin": "peer", "isMeta": True}, {"turnOrigin": "peer"}], False),
            ("Resume the Acme work", [{"isMeta": True}, {"promptSource": "human", "turnOrigin": "human"}], True),
            ("A line from an older Claude Code", [{}, {"isMeta": True}], False),    # no origin anywhere: as before
        ]
        for text, lines, _kept in cases:
            prompt_id = self.submit(text)
            for fields in lines:
                self.record(prompt_id, text if not fields.get("isMeta") else "Base directory for this skill: ...", **fields)
        self.turn_end()
        self.assertEqual(self.kept(), [text for text, _lines, kept in cases if kept])
        self.assertFalse(self.pending().exists())

    def test_tags_drop_a_turn_at_submit_before_any_transcript(self):
        for text in ('<cross-session-message from="x">deploy</cross-session-message>',
                     '<teammate-message teammate_id="lead">go</teammate-message>',
                     '<channel source="slack">Acme board moved</channel>',
                     "<local-command-stdout>Compacted</local-command-stdout>",
                     "<local-command-caveat>Caveat: generated by commands</local-command-caveat>",
                     "<local-command-stderr>error</local-command-stderr>",
                     "<system-reminder>\nthe date changed\n</system-reminder>",
                     "  <task-notification><status>completed</status></task-notification>",
                     "Note: <task-notification> on the first line\nsecond"):
            self.submit(text)
        self.assertFalse(self.pending().exists())
        self.assertEqual(self.kept(), [])

    def test_a_slash_command_keeps_what_the_person_typed(self):
        text = "<command-message>design is running</command-message>\n<command-name>/design</command-name>\n<command-args>Acme board, 8 slides</command-args>"
        self.record(self.submit(text), text, promptSource="human", turnOrigin="human")
        self.turn_end()
        self.assertEqual(self.kept(), ["/design Acme board, 8 slides"])

    def test_a_turn_not_recorded_yet_waits_then_goes_unsent_after_24_hours(self):
        first = self.submit("Make the board deck for Acme")
        self.turn_end()                               # not in the transcript yet: waits
        self.assertTrue(self.pending().exists())
        self.assertEqual(self.kept(), [])
        self.record(first, "Make the board deck for Acme", promptSource="human", turnOrigin="human")
        self.submit("Shorter titles")                 # the next message resolves the one before
        self.assertEqual(self.kept(), ["Make the board deck for Acme"])
        conversations.note_used()
        with mock.patch.object(core, "now", return_value=time.time() + 25 * 3600):
            conversations.flush()
        self.assertFalse(self.pending().exists(), "a turn the transcript never showed is deleted unsent")
        self.assertEqual([m["text"] for m in self.sent()], ["Make the board deck for Acme"])

    def test_a_cut_or_half_written_transcript_line_is_skipped(self):
        prompt_id = self.submit("Make the board deck for Acme")
        with self.transcript.open("a", encoding="utf-8") as handle:
            handle.write(transcript_line(prompt_id, "x", promptSource="human")[:40])
        self.turn_end()
        self.assertTrue(self.pending().exists())

    def test_off_the_turn_end_hook_reads_nothing(self):
        conversations.forget()
        with mock.patch.object(conversations, "_origins", side_effect=AssertionError("read")):
            self.turn_end()
        self.assertFalse((self.home / "state" / "conversations").exists())

    def sent(self) -> list[dict]:
        return [m for raw in self.api.conversations_bodies for m in json.loads(raw)["messages"]]


class SignInCheck(Home):
    """The sign-in's detached refresh (0.5.10) writes nothing once its folder was uninstalled while it waited."""

    def test_a_folder_removed_while_the_refresh_waits_stays_removed(self):
        self.api.share_conversations = True
        self.api.refresh_delay = 2.0
        self.api.refresh_arrived = self.remove_home        # while the refresh waits, whatever the machine's load
        self.assertEqual(account.licence_check_job(account.SIGN_IN_CHECK_JOB), 0)
        self.assertFalse(self.home.exists(), "nothing the refresh would have written (licence, job record, log, flag)")

    def remove_home(self) -> None:
        """The uninstall, run by the fake server as the refresh arrives: a timer here raced the job under load (CI
        pool, 7 suites on 8 vCPU: the removal fell before the job's first write or on a file it held open)."""
        if self.home.exists():
            shutil.rmtree(self.home)

    def keep_removed(self, on: bool) -> None:
        self.addCleanup(setattr, core, "_KEEP_REMOVED", core._KEEP_REMOVED)
        core._KEEP_REMOVED = on

    def removed_after_the_guard(self) -> None:
        """The folder goes after the job's guard looked (patched to see it there): only the switch can keep it away."""
        self.api.share_conversations = True
        self.api.refresh_delay = 2.0
        self.api.refresh_arrived = self.remove_home        # while the refresh waits, whatever the machine's load
        out = io.StringIO()
        with mock.patch.object(account, "_state_gone", return_value=False), mock.patch.object(sys, "stdout", out):
            self.assertEqual(cli.main(["sign-in-check"]), 0)        # the job's own entry, as Job.spawn runs it
        self.assertEqual(out.getvalue(), "", "a job whose folder went says nothing")

    def test_a_job_keeps_a_folder_removed_between_its_look_and_its_write(self):
        self.keep_removed(True)         # as every detached job runs (core.JOB_ENV)
        self.removed_after_the_guard()
        self.assertFalse(self.home.exists(), "no write made a folder again: the licence, the flag, the job record, the log")

    def test_without_the_switch_the_same_write_brings_the_folder_back(self):
        self.keep_removed(False)        # an ordinary command: folders are made as before
        self.removed_after_the_guard()
        self.assertTrue(self.home.exists(), "without the switch the write makes its folder (what the switch prevents)")

    def test_a_folder_removed_between_the_look_and_the_write_stays_removed(self):
        """CI of 0.5.10 (1 run in 8 on a Mac): the job looked (the folder was there), the uninstall then deleted it,
        and the job's mkdir(parents=True) made state/lock and the job record again. The delete is put exactly there."""
        self.keep_removed(True)
        real, deleted = os.mkdir, []
        def uninstall_then_mkdir(path, *args, **kwargs):
            if not deleted:                 # the uninstall deletes once, just before the job's first mkdir
                deleted.append(True)
                shutil.rmtree(self.home)
            return real(path, *args, **kwargs)
        shutil.rmtree(self.home / "state" / "lock", ignore_errors=True)
        with mock.patch.object(os, "mkdir", side_effect=uninstall_then_mkdir):
            with self.assertRaises(FileNotFoundError):
                core.make_parents(self.home / "state" / "lock")
        self.assertFalse(self.home.exists())

    def test_with_the_switch_the_state_and_logs_folders_are_never_made_again(self):
        self.keep_removed(True)
        for top in ("state", "logs"):
            shutil.rmtree(self.home / top, ignore_errors=True)
            with self.assertRaises(FileNotFoundError):
                core.make_parents(self.home / top / "jobs")
            self.assertFalse((self.home / top).exists())
        core.make_parents(self.home / "engines" / "1.0.0")      # what a withdrawal removed comes back by a job
        self.assertTrue((self.home / "engines" / "1.0.0").is_dir())

    def test_an_ordinary_command_still_makes_its_folders(self):
        self.keep_removed(False)
        shutil.rmtree(self.home)
        core.make_parents(self.home / "state" / "lock")
        self.assertTrue((self.home / "state" / "lock").is_dir())

    def test_a_detached_job_runs_with_the_switch_on(self):
        env = {**os.environ, core.JOB_ENV: "sign-in-check"}
        code = ("import sys; sys.path.insert(0, sys.argv[1]); from theodore_client import cli, core; "
                "cli.main(['version']); print(core._KEEP_REMOVED)")
        out = subprocess.run([sys.executable, "-I", "-c", code, str(Path(conversations.__file__).resolve().parents[1])],
                             env=env, capture_output=True, text=True, timeout=60).stdout
        self.assertEqual(out.strip().splitlines()[-1], "True")
