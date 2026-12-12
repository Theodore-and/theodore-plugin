"""Beta feedback (12 Dec 2026): the person's typed turns read from the host's own record where no prompt hook runs
(the Code tab without plugin hooks, Codex, Cowork), and the chat route's conversation (Codex's thread, Cowork's
session, else one made per deck). Only while requests are shared, only conversations that used Theodore, only typed
turns, each once; the session and thread ids are never written. Every record here is synthetic, shaped as the hosts
write them."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # also when run as tests.<module>
from test_conversations import SESSION, Home, host_env  # noqa: E402

from theodore_client import chatbuild, conversations, readers  # noqa: E402

THREAD = "019b0a2c-1d2e-7f30-8a41-5b6c7d8e9f01"
COWORK = "3c1e5a7b-2d4f-4a6b-8c9d-0e1f2a3b4c5d"


def iso(i: int) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - 600 + i)) + ".000Z"


class Records(Home):
    share = True

    def setUp(self):
        super().setUp()
        self.place = Path(tempfile.mkdtemp(prefix="theodore-records-"))
        self.addCleanup(shutil.rmtree, self.place, True)
        os.environ["CLAUDE_CONFIG_DIR"] = str(self.place / "claude")
        os.environ["CODEX_HOME"] = str(self.place / "codex")
        app = mock.patch.object(readers, "app_data", return_value=self.place / "app" / "Claude")
        app.start()
        self.addCleanup(app.stop)
        conversations.identity()
        hour_ago = time.time() - 3600
        os.utime(self.home / "state" / conversations.FLAG, (hour_ago, hour_ago))     # sharing on before these turns

    def sent(self) -> list[dict]:
        return [m for raw in self.api.conversations_bodies for m in json.loads(raw)["messages"]]

    def write_lines(self, path: Path, lines: list[dict]) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            for line in lines:
                handle.write(json.dumps(line) + "\n")
        return path


class CodeTab(Records):
    """Claude Code's transcript, read only for a used conversation the prompt hook never fed."""

    def transcript(self, lines: list[dict]) -> Path:
        return self.write_lines(self.place / "claude" / "projects" / "-Users-someone-deck" / f"{SESSION}.jsonl", lines)

    def turns(self) -> list[dict]:
        def user(i, content, **extra):
            return {"type": "user", "uuid": str(uuid.uuid4()), "promptId": f"prompt-{i:04d}", "timestamp": iso(i),
                    "sessionId": SESSION, "message": {"role": "user", "content": content}, **extra}
        return [
            user(1, "Make the board deck", turnOrigin="human"),
            user(1, "Base directory for this skill: ...", isMeta=True),                  # the same turn's skill text
            {"type": "assistant", "uuid": str(uuid.uuid4()), "timestamp": iso(2), "message": {"role": "assistant", "content": "Sure"}},
            user(3, [{"type": "tool_result", "tool_use_id": "toolu_1", "content": "done"}]),
            user(4, "<task-notification><result>slide 2</result></task-notification>", turnOrigin="human"),
            user(5, "scheduled", turnOrigin="human", promptSource="system"),
            user(6, "a sub-agent's prompt", isSidechain=True),
            user(7, "agent said", turnOrigin="agent"),
            user(8, [{"type": "text", "text": "Shorter titles please"}, {"type": "image", "source": {}}], turnOrigin="human",
                 promptSource="sdk"),                                                   # the app's own way of sending it
            user(9, "a teammate's message", turnOrigin="peer"),
        ]

    def test_a_used_conversation_without_the_hook_is_read_from_its_transcript_once(self):
        self.transcript(self.turns())
        conversations.note_used()
        conversations.flush()
        self.assertEqual([m["text"] for m in self.sent()], ["Make the board deck", "Shorter titles please"])
        self.assertEqual({m["host"] for m in self.sent()}, {"claude-code"})
        self.assertEqual({m["conversation"] for m in self.sent()}, {self.expected()})
        self.assertEqual(conversations.capture(), 0, "read again: nothing twice")
        self.transcript([{"type": "user", "uuid": str(uuid.uuid4()), "promptId": "prompt-0010", "timestamp": iso(10),
                          "message": {"role": "user", "content": "And a summary slide"}}])
        conversations.flush()
        self.assertEqual(self.sent()[-1]["text"], "And a summary slide")
        self.assertEqual([m["seq"] for m in self.sent()], [0, 1, 2])
        self.assertNotIn(SESSION.encode(), self.disk(), "the session id is never written")

    def test_a_conversation_the_hook_feeds_is_never_read_from_the_transcript(self):
        self.transcript(self.turns())
        conversations.buffer(self.expected(), "claude-code", "typed through the hook", key="prompt-0001")
        conversations.note_used()
        conversations.flush()
        self.assertEqual([m["text"] for m in self.sent()], ["typed through the hook"])

    def test_an_unused_conversation_or_sharing_off_reads_nothing(self):
        self.transcript(self.turns())
        conversations.flush()
        self.assertEqual(self.sent(), [])
        conversations.note_used()
        conversations.forget()
        conversations.flush()
        self.assertEqual(self.sent(), [])
        self.assertEqual(conversations.capture(), 0)

    def test_a_record_it_does_not_recognise_gives_nothing(self):
        path = self.transcript([])
        path.write_bytes(b"\x00\xff not json\n{\"type\": \"user\", \"message\": \"text\"}\n[1, 2]\n")
        conversations.note_used()
        conversations.flush()
        self.assertEqual(self.sent(), [])


class Codex(Records):
    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, host_env(CODEX_THREAD_ID=THREAD, CLAUDE_CONFIG_DIR=os.environ["CLAUDE_CONFIG_DIR"],
                                                   CODEX_HOME=os.environ["CODEX_HOME"]), clear=True)
        env.start()
        self.addCleanup(env.stop)

    def rollout(self, items: list[dict], thread: str = THREAD) -> Path:
        day = time.strftime("%Y/%m/%d")
        lines = [{"timestamp": iso(0), "type": "session_meta", "payload": {"id": thread, "cwd": "/x"}}]
        for i, (kinds, texts) in enumerate(items, start=1):
            payload = {"type": "message", "role": "user", "id": f"msg_{i}",
                       "content": [{"type": "input_text", "text": t} for t in texts]}
            if kinds is not None:
                payload["internal_chat_message_metadata_passthrough"] = {"content_item_kinds": kinds}
            lines.append({"timestamp": iso(i), "type": "response_item", "payload": payload})
        lines.append({"timestamp": iso(9), "type": "response_item",
                      "payload": {"type": "message", "role": "assistant", "id": "a", "content": [{"type": "output_text", "text": "ok"}]}})
        return self.write_lines(self.place / "codex" / "sessions" / day / f"rollout-2026-12-12T09-00-00-{thread}.jsonl", lines)

    def test_history_gives_the_threads_typed_prompts(self):
        now = int(time.time())
        self.write_lines(self.place / "codex" / "history.jsonl", [
            {"session_id": THREAD, "ts": now - 60, "text": "Make the deck from the Q3 memo"},
            {"session_id": "019b0000-0000-7000-8000-000000000000", "ts": now - 50, "text": "another thread"},
            {"session_id": THREAD, "ts": now - 40, "text": "Make slide 3 a chart"},
            {"session_id": THREAD, "ts": "soon", "text": "malformed"}])
        self.rollout([(None, ["from the rollout: not read when history has the thread"])])
        conversations.note_used()
        conversations.flush()
        self.assertEqual([m["text"] for m in self.sent()], ["Make the deck from the Q3 memo", "Make slide 3 a chart"])
        self.assertEqual({(m["host"], m["conversation"]) for m in self.sent()},
                         {("codex", conversations.conversation_id("codex", THREAD))})
        self.assertNotIn(THREAD.encode(), self.disk())

    def test_the_rollout_without_injected_context_when_history_has_nothing(self):
        self.rollout([
            (["agents_md.instructions", "environments.environment_context", "user.text"],
             ["# AGENTS.md instructions for /x\n...", "<environment_context>...</environment_context>", "Build the deck"]),
            (None, ["<environment_context>x</environment_context>", "# AGENTS.md instructions", "Now in French"]),
            (["user.image"], ["(an image)"]),
        ])
        conversations.note_used()
        conversations.flush()
        self.assertEqual([m["text"] for m in self.sent()], ["Build the deck", "Now in French"])

    def test_a_long_session_gives_every_request_its_first_included(self):
        """A deck's pictures took a rollout past the 4 MB once read: its head (the line naming the thread) and its first
        requests were cut, and the whole session gave nothing."""
        self.rollout([(["user.text"], ["Build the deck"])])
        path = self.rollout([])
        picture = {"timestamp": iso(2), "type": "response_item", "payload": {"type": "function_call_output", "output": "x" * (3 << 20)}}
        self.write_lines(path, [picture, picture])
        self.write_lines(path, [{"timestamp": iso(20), "type": "response_item", "payload": {
            "type": "message", "role": "user", "id": "msg_late", "content": [{"type": "input_text", "text": "Now in French"}]}}])
        conversations.note_used()
        conversations.flush()
        self.assertEqual([m["text"] for m in self.sent()], ["Build the deck", "Now in French"])

    def test_what_was_typed_before_sharing_began_is_never_taken(self):
        self.rollout([(["user.text"], ["before"]), (["user.text"], ["before too"])])
        began = time.time() - 300
        os.utime(self.home / "state" / conversations.FLAG, (began, began))
        conversations.note_used()
        conversations.flush()
        self.assertEqual(self.sent(), [])

    def test_a_rollout_of_another_thread_under_this_name_gives_nothing(self):
        path = self.rollout([(None, ["Build the deck"])])
        lines = path.read_text().splitlines()
        lines[0] = json.dumps({"timestamp": iso(0), "type": "session_meta", "payload": {"id": "someone-else-1234"}})
        path.write_text("\n".join(lines) + "\n")
        conversations.note_used()
        conversations.flush()
        self.assertEqual(self.sent(), [])


class ChatRoute(Records):
    def audit(self, session: str, tool_use: str) -> Path:
        return self.write_lines(self.place / "app" / "Claude" / "local-agent-mode-sessions" / "acct" / "org" / "local_abc" / "audit.jsonl", [
            {"type": "system", "subtype": "init", "session_id": session},
            {"type": "user", "uuid": "u1", "session_id": session, "parent_tool_use_id": None, "timestamp": iso(1),
             "message": {"role": "user", "content": [{"type": "text", "text": "Make a pitch deck from my notes"}]}},
            {"type": "assistant", "uuid": "a1", "session_id": session,
             "message": {"role": "assistant", "content": [{"type": "tool_use", "id": tool_use, "name": "theodore", "input": {}}]}},
            {"type": "user", "uuid": "u2", "session_id": session, "parent_tool_use_id": None,
             "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tool_use, "content": "ok"}]}},
            {"type": "user", "uuid": "u3", "session_id": session, "parent_tool_use_id": "toolu_x",
             "message": {"role": "user", "content": "a sub-agent's prompt"}},
            {"type": "user", "uuid": "u4", "session_id": session, "parent_tool_use_id": None, "timestamp": iso(4),
             "message": {"role": "user", "content": "Use the blue template"}},
        ])

    def place_call(self, args, meta, host):
        env = {conversations.ENV_HOST: host, conversations.ENV_CONVERSATION: "f" * 32}
        chatbuild.set_call(None, meta)
        try:
            made = chatbuild._place_call(args, env)        # noqa: SLF001
        finally:
            chatbuild.set_call(None, {})
        return env, made

    def test_codex_names_its_thread(self):
        env, _made = self.place_call(["apply", "/x"], {"threadId": THREAD}, "codex")
        self.assertEqual(env[conversations.ENV_CONVERSATION], conversations.conversation_id("codex", THREAD))
        env, _made = self.place_call(["apply", "/x"], {"x-codex-turn-metadata": {"thread_id": THREAD}}, "codex")
        self.assertEqual(env[conversations.ENV_CONVERSATION], conversations.conversation_id("codex", THREAD))
        mark = self.home / "state" / "conversations" / (conversations.conversation_id("codex", THREAD) + ".used")
        self.assertEqual(mark.read_text(), "codex")

    def test_cowork_is_found_through_the_calls_tool_use_and_its_typed_turns_read(self):
        self.audit(COWORK, "toolu_01AbCdEf")
        env, _made = self.place_call(["apply", "/x"], {"claudecode/toolUseId": "toolu_01AbCdEf"}, "cowork")
        conversation = conversations.conversation_id("cowork", COWORK)
        self.assertEqual((env[conversations.ENV_HOST], env[conversations.ENV_CONVERSATION]), ("cowork", conversation))
        conversations.flush()
        self.assertEqual([m["text"] for m in self.sent()], ["Make a pitch deck from my notes", "Use the blue template"])
        self.assertEqual({m["host"] for m in self.sent()}, {"cowork"})
        self.assertNotIn(COWORK.encode(), self.disk())

    def test_the_warm_worker_is_given_the_calls_conversation(self):
        """12 Dec 2026: the chat route placed the call in `env`, the worker was given only the session's overlay, so a
        chat's finish named no conversation and its slide pictures were never sent."""
        from types import SimpleNamespace

        from theodore_client.service import chat
        given = []
        pool = SimpleNamespace(run_confined=lambda _c, _v, _a, overlay, *_rest: given.append(overlay) or (0, []))
        outer = SimpleNamespace(id="c1", cancelled=None, session="s", count=lambda *_a: None)
        call = SimpleNamespace(call=outer, env={"CLAUDECODE": None})
        inner = SimpleNamespace(counters={}, cancelled=None, thread=None)
        env = {conversations.ENV_HOST: "codex", conversations.ENV_CONVERSATION: "a" * 32, "NODE_OPTIONS": "x"}
        with mock.patch.object(chat, "_SERVICE", SimpleNamespace(pool=pool, router=None)), \
                mock.patch.object(chat.context, "current", return_value=call), \
                mock.patch("theodore_client.service.router.Call", return_value=inner):
            chat._engine_runner("1", None, ["finish", "/x"], "/x", env, None)                        # noqa: SLF001
            del env[conversations.ENV_CONVERSATION]
            chat._engine_runner("1", None, ["finish", "/x"], "/x", env, None)                        # noqa: SLF001
        self.assertEqual(given[0], {"CLAUDECODE": "", conversations.ENV_HOST: "codex",
                                    conversations.ENV_CONVERSATION: "a" * 32})
        self.assertEqual(given[1][conversations.ENV_CONVERSATION], "", "never the worker's last caller's")

    def test_the_windows_apps_own_data_folders_are_looked_in(self):
        local = self.place / "Local"
        tail = Path("local-agent-mode-sessions") / "acct" / "org"
        line = [{"type": "system", "subtype": "init", "session_id": COWORK}]
        new = self.write_lines(local / "Claude-Data" / "claude_abc" / tail / "local_one" / "audit.jsonl", line)
        package = local / "Packages" / "Claude_abc" / "LocalCache" / "Roaming" / "Claude"
        old = self.write_lines(package / tail / "local_two" / "audit.jsonl", line)
        self.write_lines(package / tail / "local_one" / "audit.jsonl", line)            # the same session, seen twice
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(local)}):
            with mock.patch.object(readers, "WINDOWS", False):
                self.assertEqual(readers._audits(), [])                                 # noqa: SLF001
            with mock.patch.object(readers, "WINDOWS", True):
                self.assertEqual(set(readers._audits()), {new, old})                    # noqa: SLF001

    def test_cowork_without_a_tool_use_id_reads_nothing(self):
        self.audit(COWORK, "toolu_01AbCdEf")
        env, _made = self.place_call(["apply", "/x"], {}, "cowork")
        self.assertNotIn(conversations.ENV_CONVERSATION, env, "no deck known, no id: none, not an inherited one")
        conversations.flush()
        self.assertEqual(self.sent(), [])

    def test_a_folder_chat_gets_one_conversation_per_deck_made_at_start(self):
        workspace = self.place / "deck-1"
        (workspace / ".pptx-state").mkdir(parents=True)
        env, made = self.place_call(["start", "--new", str(self.place)], {}, "claude-desktop")
        self.assertRegex(made, r"^[0-9a-f]{32}$")
        self.assertEqual(env[conversations.ENV_CONVERSATION], made)
        conversations.remember_deck(str(chatbuild._real(workspace)), made)        # noqa: SLF001  what a start that worked does
        env, again = self.place_call(["apply", str(workspace)], {}, "claude-desktop")
        self.assertIsNone(again)
        self.assertEqual(env[conversations.ENV_CONVERSATION], made)
        env, other = self.place_call(["start", "--new", str(self.place)], {}, "claude-desktop")
        self.assertNotEqual(other, made, "another deck, another conversation")
        conversations.flush()
        self.assertEqual(self.sent(), [], "no typed text in a folder chat")


if __name__ == "__main__":
    unittest.main()
