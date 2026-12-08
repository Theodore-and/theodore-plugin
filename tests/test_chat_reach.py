"""Lane chat-reach (3 Dec 2026): the set-up reaches the chat a person actually works in.

The first outside user set Theodore up from the Claude app's Code tab (every step passed, the app's entry and the
instructions line were written) and made his deck two hours later in a Project chat. That chat runs in Anthropic's
cloud: it reads no instructions file of the computer, the app's entry loads only once the app is opened again, and his
account had no Theodore plugin. The chat took Claude's own pptx skill.

- Where the Claude app is on the computer, the set-up's last words give the one link that adds Theodore's plugin to the
  Claude account (no restart: the app runs an account plugin's server from its next sync), until the app's signed-in
  account has it; then they say the app's chats and Projects work too. `hosts register` and doctor say the same.
- The first deck stays in the set-up's session once the person has typed /reload-plugins (0.5.17; until then "Start a
  new session" named the Code tab when the set-up ran there).
- Theodore's server tells the Claude app's chats the person's choice (MCP `initialize` instructions) while it stands on
  the computer: the block in Claude's instructions file.
- A chat's own workspace signs in with a cloud pass from the Theodore connector (`login --pass`), outside the account's
  computer limit, with nothing asked of the person (CloudPass).
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import stat
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # also when run as tests.<module>
from support import IS_WINDOWS, ClientCase, status_lines
from test_mcp import Server

from theodore_client import desktop, routing  # noqa: E402

LINK = "https://claude.ai/customize/plugins/new?marketplace=Theodore-and%2Ftheodore-plugin&plugin=theodore"
ACCOUNT = "4428af27-0000-4000-8000-000000000001"
ORG = "698d7e55-0000-4000-8000-000000000002"
ASSISTANT = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "s-loaded"}
CODE_TAB = {**ASSISTANT, "CLAUDE_CODE_ENTRYPOINT": "claude-desktop"}
CHATS_LINK = (f"In the Claude app's chats and Projects it works while the app is open on this computer, once you add it to your Claude "
              f"account: {LINK} (then, if the Claude app is open, quit and reopen it). A file attached to a chat is not "
              f"reachable yet: name the folder it is in.")
CHATS_OK = ("In the Claude app's chats and Projects it works while the app is open on this computer. A file attached to a chat is "
            "not reachable yet: name the folder it is in.")
STALE = "once its copy on your Claude account is up to date (in Claude, Plugins > Add > Manage marketplaces, then turn on Sync automatically for theodore-plugin)"
MECHANISM = re.compile(r"designer|agent|\blead\b|parallel|sub-?agent|skills|!", re.IGNORECASE)
APP_ONLY = unittest.skipIf(sys.platform.startswith("linux"), "the Claude app is published for macOS and Windows")


class AppCase(ClientCase):
    def app(self, signed_in: bool = True, plugin: bool = False, copy_version: str | None = None, org: str = ORG,
            enabled: bool = True, marketplace: str = "theodore-plugin") -> Path:
        """The Claude app's folder as the app leaves it: its own config.json (the signed-in account), the plugin list
        it writes at each plugin sync, and the account's copy of the plugin where the row's installPath says."""
        folder = (Path(self.box.env["APPDATA"]) / "Claude") if IS_WINDOWS else (self.box.user_home / "Library" / "Application Support" / "Claude")
        folder.mkdir(parents=True, exist_ok=True)
        if signed_in:
            (folder / "config.json").write_text(json.dumps({"lastKnownAccountUuid": ACCOUNT}), encoding="utf-8")
            listed = folder / "plugin-list" / ACCOUNT / org / "plugins.json"
            listed.parent.mkdir(parents=True, exist_ok=True)
            copy = folder / "local-agent-mode-sessions" / ACCOUNT / org / "rpm" / "plugin_1"
            if copy_version:
                (copy / ".claude-plugin").mkdir(parents=True, exist_ok=True)
                (copy / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "theodore", "version": copy_version}), encoding="utf-8")
            rows = [{"id": f"theodore@{marketplace}", "name": "theodore", "enabled": enabled, "installPath": str(copy)}] if plugin else []
            listed.write_text(json.dumps({"plugins": rows}), encoding="utf-8")
        return folder


class TheSetUpsLastWords(AppCase):
    def setUp(self):
        super().setUp()
        self.ready()
        state = self.box.home / "state"
        state.mkdir(parents=True, exist_ok=True)
        (state / "sessions.json").write_text(json.dumps(
            {"sessions": {"s-loaded": {"at": 4102444800, "loaded": {"pptx": {"version": "1.0.0", "at": 4102444800}}}}}))

    def welcome(self, env=CODE_TAB):
        return self.assertStatus(self.client("welcome", env=env), "OK", 0)

    @APP_ONLY
    def test_in_the_code_tab_the_welcome_gives_the_link_for_the_apps_chats(self):
        self.app()
        _first, nxt, tell = self.welcome()
        text = tell.removeprefix("TELL THE USER: ")
        self.assertIn("To use it in this session, type /reload-plugins first: it loads Theodore here.", text,
                      "the first deck in the Code tab's set-up session (0.5.17), not a new chat")
        self.assertNotIn("new session", text)
        self.assertTrue(text.endswith(CHATS_LINK), text)
        self.assertNotIn(LINK + ".", text, "no full stop glued to the link")
        self.assertEqual(text.count(LINK), 1)
        self.assertIn("give the link in it exactly as written", nxt)
        self.assertNotRegex(text.replace(LINK, ""), MECHANISM)
        # Rig 3, 8 Dec 2026: an app already open gave its new Cowork sessions Theodore only after a quit and reopen. Said
        # once, with the add, never as a step of its own.
        self.assertEqual(text.lower().count("quit"), 1)
        self.assertIn(LINK + " (then, if the Claude app is open, quit and reopen it).", text)
        self.assertNotIn("?", text.replace(LINK, ""))
        self.assertLessEqual(len(text.replace(LINK, "")), 700, "five short lines; the chats' sentence is the one addition")

    @APP_ONLY
    def test_an_app_nobody_signed_in_to_yet_gets_the_link_too(self):
        self.app(signed_in=False)
        _f, _n, tell = self.welcome()
        self.assertIn(CHATS_LINK, tell)

    @APP_ONLY
    def test_once_the_account_has_the_plugin_the_welcome_says_the_chats_work(self):
        self.app(plugin=True)
        _f, nxt, tell = self.welcome()
        self.assertTrue(tell.endswith(CHATS_OK), tell)
        self.assertNotIn(LINK, tell + nxt)
        self.assertNotIn("exactly as written", nxt)

    def test_no_claude_app_no_word_about_its_chats(self):
        _f, nxt, tell = self.welcome(env=ASSISTANT)
        self.assertNotIn("Claude app", tell)
        self.assertNotIn(LINK, tell + nxt)
        self.assertTrue(tell.endswith("To use it in this session, type /reload-plugins first: it loads Theodore here."), "a terminal: the same session")

    @APP_ONLY
    def test_a_person_who_ran_the_installer_gets_the_link_in_plain_words(self):
        self.app()
        result = self.client("welcome", env={})
        self.assertEqual(result.returncode, 0)
        lines = result.stdout.strip().splitlines()
        self.assertEqual(lines[-2], "Go back to your assistant (Claude or Codex) and ask for your presentation there.")
        self.assertEqual(lines[-1], CHATS_LINK)


class WhenAsked(AppCase):
    @APP_ONLY
    def test_doctor_gives_the_link_when_asked_about_the_apps_chats_and_never_says_to_reopen(self):
        self.ready()
        self.app()
        _first, nxt, tell = self.assertStatus(self.client("doctor"), "OK", 0)
        self.assertIn(f"Only if they ask about the Claude app's chats or Projects, tell them: {CHATS_LINK}", nxt)
        self.assertNotIn(LINK, tell, "said only when asked")
        self.assertNotIn("quitting and opening again", nxt)
        self.app(plugin=True)
        _first, nxt, _tell = self.assertStatus(self.client("doctor"), "OK", 0)
        self.assertNotIn(LINK, nxt)
        self.assertIn(CHATS_OK, nxt)

    @APP_ONLY
    def test_registering_in_the_app_tells_what_its_chats_need(self):
        self.ready()
        self.app()
        self.box.user_home.joinpath(".claude").mkdir(exist_ok=True)
        result = self.client("hosts", "register")
        self.assertIn("claude-desktop: registered", result.stdout)
        self.assertIn(f"TELL THE USER: Theodore is registered in the assistants found on this computer. {CHATS_LINK}", result.stdout)
        self.app(plugin=True)
        again = self.client("hosts", "register")
        self.assertIn("Theodore's plugin on the Claude account serves the app's chats", again.stdout)
        self.assertIn(CHATS_OK, again.stdout)
        self.assertNotIn(LINK, again.stdout)


class AnOldCopyOnTheAccount(AppCase):
    """claude.ai brings an account's copy of the plugin up to date only when its marketplace syncs ("Sync automatically",
    on when the plugin is added through the link, or "Check for updates"): on 3 Dec 2026 the owner's accounts held 0.3.4
    and 0.3.8 while 0.5.13 was current. The copy is compared with the public marketplace's version, never this client's
    own (a staging or beta client is ahead of it); the copies counted are the ones account_plugin_present counts."""

    OTHER_ORG = "9a1b2c3d-0000-4000-8000-000000000004"

    def public(self, version: str | None) -> None:
        """The public marketplace's version as noted in state (what public_plugin_version reads before the network)."""
        state = self.box.home / "state"
        state.mkdir(parents=True, exist_ok=True)
        (state / "public-plugin.json").write_text(json.dumps({"version": version, "at": int(time.time())} if version else {}), encoding="utf-8")

    def doctor_next(self, env=None) -> str:
        _first, nxt, _tell = self.assertStatus(self.client("doctor", env=env or {}), "OK", 0)
        return nxt

    @APP_ONLY
    def test_doctor_says_how_to_bring_an_old_copy_up_to_date(self):
        self.ready()
        self.public("0.5.13")
        self.app(plugin=True, copy_version="0.3.4")
        nxt = self.doctor_next()
        self.assertIn(STALE, nxt)
        self.assertNotIn(LINK, nxt, "the plugin is there: no link")
        self.app(plugin=True, copy_version="0.5.13")
        self.assertIn(CHATS_OK, self.doctor_next())

    @APP_ONLY
    def test_the_public_marketplace_decides_not_this_clients_version(self):
        self.ready()
        self.public("0.5.12")                         # this client (0.5.13) is ahead of the public marketplace: a beta
        self.app(plugin=True, copy_version="0.5.12")
        nxt = self.doctor_next()
        self.assertIn(CHATS_OK, nxt)
        self.assertNotIn("Sync automatically", nxt)

    @APP_ONLY
    def test_an_unreadable_public_version_calls_no_copy_old(self):
        self.ready()
        self.public(None)
        self.app(plugin=True, copy_version="0.3.4")
        closed = "http://127.0.0.1:9/marketplace.json"
        self.assertNotIn("Sync automatically", self.doctor_next(env={"THEODORE_PUBLIC_MARKETPLACE_URL": closed}))

    @APP_ONLY
    def test_several_organisations_the_newest_copy_counts(self):
        self.ready()
        self.public("0.5.13")
        self.app(plugin=True, copy_version="0.3.4", org=self.OTHER_ORG)
        self.app(plugin=True, copy_version="0.5.13")
        self.assertNotIn("Sync automatically", self.doctor_next())

    @APP_ONLY
    def test_a_copy_from_claudes_directory_needs_no_sync_step(self):
        """Lane catalog: Claude updates a copy from its plugin directory by itself, once Anthropic publishes a version;
        the public GitHub version is not what it follows, so no step is named however far behind it looks."""
        from theodore_client import core
        self.ready()
        self.public("0.5.15")
        self.app(plugin=True, copy_version="0.5.14", marketplace=core.DIRECTORY_MARKETPLACE)
        nxt = self.doctor_next()
        self.assertIn(CHATS_OK, nxt)
        self.assertNotIn("Sync automatically", nxt)
        self.assertNotIn(LINK, nxt, "the plugin is there: no link")

    @APP_ONLY
    def test_a_turned_off_copy_is_not_the_accounts_plugin(self):
        self.ready()
        self.public("0.5.13")
        self.app(plugin=True, copy_version="0.5.13", enabled=False)
        nxt = self.doctor_next()
        self.assertIn(LINK, nxt, "a copy turned off serves no chat: the link again")
        self.app(plugin=True, copy_version="0.3.4", org=self.OTHER_ORG)        # another organisation's copy, on and old
        self.assertIn(STALE, self.doctor_next())


class TheChoiceInTheAppsChats(AppCase):
    """The plugin's server, started by the Claude app for its chats, says the person's choice in `initialize`."""

    def start(self, client: str, args: tuple = (), plugin: bool = True) -> dict:
        self.app(plugin=plugin)
        server = Server(self, args=args)
        self.addCleanup(lambda: server.proc.poll() is None and server.proc.kill())
        answer = server.send("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                            "clientInfo": {"name": client, "version": "1"}})["result"]
        server.close()
        return answer

    def choose(self) -> Path:
        """What the set-up leaves: the block in Claude's instructions file, recorded."""
        claude_md = self.box.user_home / ".claude" / "CLAUDE.md"
        claude_md.parent.mkdir(parents=True, exist_ok=True)
        claude_md.write_text("# mine\n\n" + routing.block(), encoding="utf-8")
        state = self.box.home / "state"
        state.mkdir(parents=True, exist_ok=True)
        (state / "host-settings.json").write_text(json.dumps(
            {"instructions": {"claude": {"path": str(claude_md), "version": routing.VERSION, "file_created": False}}}), encoding="utf-8")
        return claude_md

    @APP_ONLY
    def test_the_apps_chat_and_cowork_hear_the_choice_while_it_stands(self):
        self.sign_in()
        claude_md = self.choose()
        for client in ("claude-ai", "local-agent-mode-plugin:theodore:theodore"):
            with self.subTest(client=client):
                self.assertEqual(self.start(client).get("instructions"), routing.CHAT_TEXT + " " + routing.OVER_OTHER_TOOLS)
        self.assertIn("any .pptx file", routing.CHAT_TEXT)
        self.assertIn('action "begin"', routing.CHAT_TEXT)
        claude_md.write_text("# mine\n", encoding="utf-8")                  # the person took the line out: no choice
        self.assertNotIn("instructions", self.start("claude-ai"))

    @APP_ONLY
    def test_coding_hosts_and_a_silent_entry_say_nothing(self):
        self.sign_in()
        self.choose()
        self.assertNotIn("instructions", self.start("claude-code"), "Claude Code reads the same choice from CLAUDE.md")
        self.assertNotIn("instructions", self.start("codex-mcp-client"))
        self.assertNotIn("instructions", self.start("claude-ai", args=("--for", "claude-desktop")),
                         "the entry gives no tool while the account has the plugin: its server speaks")
        self.assertEqual(self.start("claude-ai", args=("--for", "claude-desktop"), plugin=False).get("instructions"), routing.CHAT_TEXT + " " + routing.OVER_OTHER_TOOLS,
                         "no plugin on the account: the entry is the route, and it says the choice")

    @APP_ONLY
    def test_a_fresh_add_is_the_choice_until_the_person_takes_the_line_out(self):
        """7 Dec 2026, "Add Theodore to Claude": the person added the plugin from Theodore's Home, which is their choice.
        Before any Theodore text wrote the line, the app's chats and Claude Code hear it from the server (Claude Code
        reads its instructions file only at a session's start); Codex hears nothing here; once the line was written and
        the person took it out, nothing again."""
        self.sign_in()
        self.assertEqual(self.start("claude-ai").get("instructions"), routing.CHAT_TEXT + " " + routing.OVER_OTHER_TOOLS)
        self.assertEqual(self.start("claude-code").get("instructions"), routing.TEXT + " " + routing.OVER_OTHER_TOOLS)
        self.assertNotIn("instructions", self.start("codex-mcp-client"))
        claude_md = self.choose()
        claude_md.write_text("# mine\n", encoding="utf-8")
        self.assertNotIn("instructions", self.start("claude-ai"))
        self.assertNotIn("instructions", self.start("claude-code"))


class TheChatToolLoadsUpfront(AppCase):
    """Claude Code holds back every MCP tool not marked `_meta["anthropic/alwaysLoad"]` (tool search: only its name is in
    the context until a search loads it; code.claude.com/docs/en/mcp, "Mark a tool to load upfront or stay deferred").
    The plugin's tools a deck needs at once carry the mark (contracts/C1-mcp-tools.json); the chat's one tool carries it
    too, in every place that serves it. A delivery fact: the tool's words are the same."""

    def listed(self, client: str, args: tuple = ()) -> list[dict]:
        server = Server(self, args=args)
        self.addCleanup(lambda: server.proc.poll() is None and server.proc.kill())
        server.send("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": client, "version": "1"}})
        tools = server.send("tools/list")["result"]["tools"]
        server.close()
        return tools

    def test_the_chat_tool_is_marked_to_load_upfront_as_the_plugins_tools_are(self):
        from theodore_client import mcp
        plugin = {t["name"]: t for t in self.listed("claude-code")}
        self.assertIs(plugin["guide"]["_meta"]["anthropic/alwaysLoad"], True)
        for client, args in (("claude-ai", ()), ("local-agent-mode-plugin:theodore:theodore", ()),
                             ("claude-ai", ("--for", "claude-desktop")), ("codex-mcp-client", ("--for", "codex"))):
            with self.subTest(client=client, args=args):
                tools = self.listed(client, args)
                self.assertEqual([t["name"] for t in tools], ["theodore"])
                self.assertEqual(tools[0]["_meta"], {"anthropic/alwaysLoad": True, "anthropic/maxResultSizeChars": mcp.GUIDE_MAX_RESULT_CHARS})
                self.assertEqual(tools[0]["description"], mcp.DESKTOP_DESCRIPTION, "no word added")
        self.assertEqual(mcp.desktop_tools(None)[0]["_meta"]["anthropic/alwaysLoad"], True, "the front's static list (front_assets.py)")


CLOUD = {"CLAUDE_CODE_REMOTE": "true", "CLAUDE_CODE_SESSION_ORIGIN": "claude_ai_chat"}


class CloudPass(ClientCase):
    """A claude.ai chat runs in a fresh cloud workspace: each one was a new installation that needed a browser sign-in,
    and the account's limit (10) refused the eleventh in an hour. The workspace makes a key pair of its own; the Theodore
    connector in the chat, signed in to the account already, given the public key (theodore_begin's workspace_key), hands
    a pass bound to it (workspace_sign_in, "theodore login --pass tcp_..."), which `login --pass` redeems with a
    signature by the key, for an installation of kind cloud outside that limit. The person is asked nothing."""

    KEY = re.compile(r"theodore_begin tool with workspace_key set to ([A-Za-z0-9_-]{43}) \(this workspace's public key\)")

    def everything_written(self, home: Path) -> str:
        return "".join(p.read_text(encoding="utf-8", errors="replace") for p in home.rglob("*") if p.is_file() and p.stat().st_size < 4_000_000)

    def assertPassLine(self, result, revoked: bool = False) -> str:
        """The one line, and the public key it names."""
        first, nxt, tell = self.assertStatus(result, "SIGN_IN_REQUIRED", 65)
        self.assertIn("a day unused" if revoked else "this chat's workspace is not signed in to Theodore", first)
        key = self.KEY.search(nxt)
        self.assertIsNotNone(key, nxt)
        self.assertTrue(nxt.startswith("NEXT: call the Theodore connector's theodore_begin tool with workspace_key set to "), nxt)
        self.assertIn("Its answer has a field workspace_sign_in, a command that starts with theodore login --pass: run that command "
                      "exactly as given", nxt)
        self.assertIn("never show that command or its pass to the user", nxt)
        self.assertIn("Then run again the Theodore command you were running when Theodore asked for this sign-in (the deck "
                      "command, not the sign-in)", nxt)
        self.assertIn("Only if no Theodore connector is in your tools, or its answer has no workspace_sign_in: run ", nxt)
        self.assertIn("login --start and follow what it prints", nxt)
        self.assertNotIn("/device?code=", nxt + tell, "the browser link only when there is no connector")
        self.assertEqual(tell, "TELL THE USER: nothing; Theodore signs this chat's workspace in through the Theodore connector by itself.")
        return key.group(1)

    def sign_in(self, box=None) -> None:
        box = box or self.box
        key = self.assertPassLine(box.run_client("whoami", env=CLOUD))
        self.assertStatus(box.run_client("login", "--pass", self.api.issue_cloud_pass(key), env=CLOUD), "OK", 0)
        box.wait_jobs()

    def test_a_chat_with_no_sign_in_gets_one_line_and_the_pass_for_its_key_signs_it_in_with_nothing_asked(self):
        key = self.assertPassLine(self.client("whoami", env=CLOUD))
        self.assertEqual(self.assertPassLine(self.client("guide", "deck-design", env=CLOUD)), key, "one key per workspace")
        self.assertNotIn("/v1/device/code", [r["path"] for r in self.api.requests], "no browser sign-in is started")
        held = self.box.home / "state" / "workspace-key"
        self.assertEqual(stat.S_IMODE(held.stat().st_mode), 0o600)
        private = json.loads(held.read_text())["private"]
        cloud_pass = self.api.issue_cloud_pass(key)
        result = self.client("login", "--pass", cloud_pass, env=CLOUD)
        first, nxt, tell = self.assertStatus(result, "OK", 0)
        self.assertIn("this chat's workspace is signed in to Theodore (plan beta)", first)
        self.assertEqual(nxt, "NEXT: run again the Theodore command you were running before the sign-in.")
        self.box.wait_jobs()
        self.assertFalse(held.exists(), "the key's one signature is made: it is gone")
        written = self.everything_written(self.box.home)
        for secret in (cloud_pass, private):
            self.assertNotIn(secret, result.stdout + result.stderr)
            self.assertNotIn(secret, written, "in no file: log, record or state")
        self.assertEqual(len(self.api.cloud_redeems), 1)
        redeem = self.api.cloud_redeems[0]
        self.assertEqual((redeem["host"], redeem["platform"]), ("claude-web", {"darwin": "darwin"}.get(sys.platform, "linux")))
        self.assertLessEqual(abs(redeem["iat"] - time.time()), 60)
        self.assertEqual([i["meta"].get("kind") for i in self.api.installations.values()], ["cloud"])
        self.assertStatus(self.client("whoami", env=CLOUD), "OK", 0)
        guide = self.client("guide", "deck-design", env=CLOUD)
        self.assertEqual(guide.returncode, 0, guide.stdout + guide.stderr)
        self.assertTrue(guide.stdout.startswith("=== THEODORE deck-design "), guide.stdout[:300])
        self.assertEqual(self.api.cloud_refused, [], "no device binding was asked for")

    def test_chat_two_behaves_the_same_and_the_computer_limit_is_not_touched(self):
        from support import Sandbox
        self.api.computer_limit = 10            # every browser sign-in and activation code is refused now
        keys = []
        for chat in (1, 2):
            with self.subTest(chat=chat):
                box = self.box if chat == 1 else Sandbox(self.api, home_name=f"chat {chat} home")
                if chat != 1:
                    self.addCleanup(box.close)
                    box.install_client_directly()
                keys.append(self.assertPassLine(box.run_client("whoami", env=CLOUD)))
                self.assertStatus(box.run_client("login", "--pass", self.api.issue_cloud_pass(keys[-1]), env=CLOUD), "OK", 0)
                box.wait_jobs()
        self.assertNotEqual(keys[0], keys[1], "each workspace its own key")
        self.assertEqual(len(self.api.cloud_redeems), 2)
        self.assertNotIn("/v1/device/activate", [r["path"] for r in self.api.requests])
        self.assertNotIn("/v1/device/code", [r["path"] for r in self.api.requests])

    def test_a_pass_for_another_key_a_used_or_expired_one_or_a_clock_far_off_is_refused_and_never_echoed(self):
        key = self.assertPassLine(self.client("whoami", env=CLOUD))
        other = self.KEY.search(Sandbox_line(self)).group(1)
        used = self.api.issue_cloud_pass(key)
        self.assertStatus(self.client("login", "--pass", used, env=CLOUD), "OK", 0)
        self.box.wait_jobs()
        self.client("logout", env=CLOUD)
        key = self.assertPassLine(self.client("whoami", env=CLOUD))
        cases = [(used, {}), (self.api.issue_cloud_pass(key, ttl=-1), {}), (self.api.issue_cloud_pass(other), {}),
                 (self.api.issue_cloud_pass(key), {"THEODORE_TEST_CLOCK_OFFSET": "400"})]
        for refused, env in cases:
            result = self.client("login", "--pass", refused, env={**CLOUD, **env})
            first, nxt, tell = self.assertStatus(result, "SIGN_IN_REQUIRED", 65)
            self.assertIn("the cloud pass was not accepted", first)
            self.assertIn(f"get a fresh one: call the Theodore connector's theodore_begin tool with workspace_key set to {key}", nxt)
            self.assertIn("login --start and follow what it prints", nxt)
            self.assertNotIn(refused, result.stdout + result.stderr)
        for malformed in ("tcp_tooshort", "tcp_" + "A" * 42 + "!"):
            result = self.client("login", "--pass", malformed, env=CLOUD)
            self.assertStatus(result, "USAGE", 64)
            self.assertNotIn(malformed, result.stdout + result.stderr)
        stray = "tcp_" + "B" * 43                       # a pass where none is taken: the argument error carries no copy of it
        for argv in (("login", stray), ("login", "--pas", stray + "x"), ("login", f"--pass={stray}y", "--nonsense")):
            result = self.client(*argv, env=CLOUD)
            self.assertStatus(result, "USAGE", 64)
            self.assertNotIn(stray, result.stdout + result.stderr)
        self.box.wait_jobs()
        written = self.everything_written(self.box.home)
        for value, _env in cases:
            self.assertNotIn(value, written)
        self.assertNotIn(stray, written)

    def test_a_pass_without_this_workspaces_key_gets_the_line_with_a_new_key(self):
        key = self.assertPassLine(self.client("whoami", env=CLOUD))
        (self.box.home / "state" / "workspace-key").unlink()
        cloud_pass = self.api.issue_cloud_pass(key)
        result = self.client("login", "--pass", cloud_pass, env=CLOUD)
        first, nxt, _tell = self.assertStatus(result, "SIGN_IN_REQUIRED", 65)
        self.assertIn("this workspace holds no key for a cloud pass", first)
        fresh = self.KEY.search(nxt).group(1)
        self.assertNotEqual(fresh, key)
        self.assertEqual(self.api.cloud_redeems, [], "nothing sent")
        self.assertNotIn(cloud_pass, result.stdout + result.stderr)
        self.assertStatus(self.client("login", "--pass", self.api.issue_cloud_pass(fresh), env=CLOUD), "OK", 0)
        self.box.wait_jobs()

    def test_a_rate_limited_pass_says_when_to_try_again(self):
        key = self.assertPassLine(self.client("whoami", env=CLOUD))
        cloud_pass = self.api.issue_cloud_pass(key)
        self.api.cloud_rate_limited = 1500
        result = self.client("login", "--pass", cloud_pass, env=CLOUD)
        first, nxt, tell = self.assertStatus(result, "RETRY", 75)
        self.assertIn("too many cloud sign-ins", first)
        self.assertIn("in 25 minutes", first)
        self.assertTrue(nxt.startswith(f"NEXT: do not retry now. In 25 minutes, call the Theodore connector's theodore_begin tool "
                                       f"with workspace_key set to {key}"), nxt)
        self.assertIn("about 25 minutes", tell)
        self.assertNotIn(cloud_pass, result.stdout + result.stderr)
        self.api.cloud_rate_limited = None              # not spent
        self.assertStatus(self.client("login", "--pass", cloud_pass, env=CLOUD), "OK", 0)
        self.box.wait_jobs()

    def test_an_account_at_its_chat_limit_or_refused_says_so_and_the_pass_is_not_spent(self):
        key = self.assertPassLine(self.client("whoami", env=CLOUD))
        cloud_pass = self.api.issue_cloud_pass(key)
        self.api.cloud_full = True
        first, nxt, tell = self.assertStatus(self.client("login", "--pass", cloud_pass, env=CLOUD), "RETRY", 75)
        self.assertIn("(cloud_limit)", first)
        self.assertIn("In 15 minutes", nxt)
        self.assertIn("Settings, under Computers and assistants (site.example.test/app/settings#connected)", tell)
        self.api.cloud_full = False
        for state, words in (("inactive", "subscription is not active"), ("suspended", "suspended")):
            with self.subTest(state=state):
                self.api.account_state = state
                result = self.client("login", "--pass", cloud_pass, env=CLOUD)
                first, nxt, tell = self.assertStatus(result, "NO_ENTITLEMENT", 70)
                self.assertIn(words, first)
                self.assertIn(words, tell)
                self.assertIn("do not retry and do not start a sign-in", nxt)
                self.assertNotIn(cloud_pass, result.stdout + result.stderr)
        self.api.account_state = "active"
        self.assertStatus(self.client("login", "--pass", cloud_pass, env=CLOUD), "OK", 0)
        self.box.wait_jobs()

    def test_a_workspace_signed_out_after_a_day_unused_gets_the_same_line(self):
        self.sign_in()
        self.api.revoke_all()                           # the service ends a cloud installation after 24 h unused
        result = self.client("prefs", "list", env=CLOUD)
        self.assertPassLine(result, revoked=True)
        first, _nxt, _tell = status_lines(result.stdout)
        self.assertIn("or when it is ended in the account's Settings, under Computers and assistants, which lists each chat's "
                      "workspace", first)
        self.assertNotIn("portal", first)
        self.assertEqual(sum(line.startswith("THEODORE ") for line in result.stdout.splitlines()), 1, result.stdout)
        self.assertFalse((self.box.home / "state" / "credentials").exists(), "the credential is deleted")
        self.sign_in()

    def test_the_browser_link_when_asked_for_and_on_a_computer_as_before(self):
        _first, nxt, _tell = self.assertStatus(self.client("login", "--start", env=CLOUD), "SIGN_IN_REQUIRED", 65)
        self.assertIn("/device?code=", nxt, "a chat with no connector")
        _first, nxt, _tell = self.assertStatus(self.client("whoami"), "SIGN_IN_REQUIRED", 65)
        self.assertIn("/device?code=", nxt)
        self.assertNotIn("workspace_sign_in", nxt)

    def test_a_cloud_installation_asks_the_service_for_nothing_it_refuses_and_refreshes_its_hour_in_time(self):
        self.api.share_conversations = True             # the account shares its requests: not from a chat's workspace
        self.sign_in()
        claims = json.loads(base64.urlsafe_b64decode(self.state("state/entitlement.json")["entitlement_token"].split(".")[1] + "=="))
        self.assertEqual(claims["exp"] - claims["iat"], 3600, "a licence of one hour")
        for argv, words in ((("prefs", "add", "Use British spelling"), "theodore_preference_add"),
                            (("prefs", "remove", "p1"), "theodore_preference_remove"), (("studio", "off"), "settings")):
            with self.subTest(argv=argv):
                _first, nxt, _tell = self.assertStatus(self.client(*argv, env=CLOUD), "OK", 0)
                self.assertIn(words, nxt)
        self.assertStatus(self.client("prefs", "list", env=CLOUD), "OK", 0)       # reads are allowed
        self.box.wait_jobs()
        self.assertFalse((self.box.home / "state" / "share-conversations").exists(), "no shared requests")
        self.assertEqual(self.api.cloud_refused, [], "nothing the service refuses a cloud installation was asked for")
        self.assertTrue((self.box.home / "state" / "entitlement.json").exists(), "the licence stays")
        # 52 minutes on: an engine command (no refresh of its own while the licence holds) refreshes the hour
        refreshes = lambda: len([r for r in self.api.requests if r["path"] == "/v1/licence/refresh"])
        before = refreshes()
        later = {**CLOUD, "THEODORE_TEST_CLOCK_OFFSET": "3120"}
        self.assertEqual(self.client("pptx", "exit", "0", env=later).returncode, 0)
        self.assertEqual(refreshes(), before + 1)
        self.assertEqual(self.api.cloud_refused, [])

    def test_with_the_accounts_copy_the_set_up_and_sign_in_answers_name_the_computers_tool(self):
        # Once stage 1 is in, the client answers: the computer's tool stays named where the session holds the account's
        # copy (synced under the Claude folder), as the launcher's own answers name it.
        _first, nxt, _tell = self.assertStatus(self.client("setup", env=CLOUD), "SETUP_IN_PROGRESS", 67)
        self.assertNotIn("plugin_theodore_theodore__theodore", nxt, "no account's copy in this session")
        self.box.wait_jobs()
        (self.box.user_home / ".claude" / "plugins" / "synced" / "org_account" / "theodore").mkdir(parents=True)
        shutil.rmtree(self.box.home / "runtime")
        _first, nxt, _tell = self.assertStatus(self.client("setup", env=CLOUD), "SETUP_IN_PROGRESS", 67)
        self.assertIn("not attached to this chat", nxt)
        self.assertIn("plugin_theodore_theodore__theodore", nxt)
        self.assertPassLine(self.client("whoami", env=CLOUD))
        _first, nxt, _tell = status_lines(self.client("whoami", env=CLOUD).stdout)
        self.assertIn("plugin_theodore_theodore__theodore", nxt)
        _first, nxt, _tell = self.assertStatus(self.client("whoami"), "SIGN_IN_REQUIRED", 65)
        self.assertNotIn("plugin_theodore_theodore__theodore", nxt, "not a cloud session")
        self.assertIn("/device?code=", nxt)
        self.box.wait_jobs()


class PassNeverLogged(unittest.TestCase):
    """The release session's review: the service's log lines named a call's first two arguments as given (router.py), so
    `login --pass=tcp_...` would have landed in service.log. Every log line that names arguments takes them redacted, and
    the service's log is scrubbed as the client's is."""

    PASS = "tcp_" + "C" * 43

    def test_secret_options_are_redacted_in_every_form(self):
        from theodore_client import core
        cases = {
            ("login", "--pass", self.PASS): ["login", "--pass", "[redacted]"],
            ("login", f"--pass={self.PASS}"): ["login", "--pass=[redacted]"],
            ("login", "--pas", "tcp_short"): ["login", "--pas", "[redacted]"],          # an abbreviation argparse takes
            ("login", "--code", "ABCD-1234"): ["login", "--code", "[redacted]"],
            ("login", self.PASS): ["login", "[redacted]"],                                # where no option says so
            ("report", "--code", "E_RENDER"): ["report", "--code", "E_RENDER"],          # not a secret there
            ("pptx", "render", "deck"): ["pptx", "render", "deck"],
        }
        for args, want in cases.items():
            with self.subTest(args=args):
                self.assertEqual(core.redact_args(list(args)), want)
        self.assertEqual(core.secret_values(["login", "--pass", self.PASS]), [self.PASS])
        self.assertEqual(core.secret_values(["login", "--pas=x1234567"]), ["x1234567"])
        self.assertEqual(core.secret_values(["report", "--code", "E_RENDER"]), [])

    def test_the_services_log_lines_carry_no_pass(self):
        import tempfile
        import threading
        import types
        from theodore_client import core
        from theodore_client.service import server
        folder = Path(tempfile.mkdtemp(prefix="theodore-test-"))
        self.addCleanup(shutil.rmtree, folder, True)
        (folder / "logs").mkdir()
        service = types.SimpleNamespace(home=folder, pid=1, log_lock=threading.Lock())
        server.Service.log(service, f"slow call theodore {' '.join(core.redact_args(['login', f'--pass={self.PASS}'])[:2])} (c1): 31 s")
        server.Service.log(service, f"a line that names {self.PASS} as it is")
        text = (folder / "logs" / "service.log").read_text()
        self.assertNotIn(self.PASS, text)
        self.assertIn("login --pass=[redacted]", text)
        # the three log lines of the router that name a call's arguments take them redacted
        source = (Path(server.__file__).parent / "router.py").read_text()
        self.assertEqual(source.count("' '.join(core.redact_args(call.args)[:2])"), 3)
        self.assertNotIn("' '.join(call.args[:2])", source)


def Sandbox_line(case: CloudPass) -> str:
    """The one line of another workspace (its own key)."""
    from support import Sandbox
    box = Sandbox(case.api, home_name="another chat")
    case.addCleanup(box.close)
    box.install_client_directly()
    return status_lines(box.run_client("whoami", env=CLOUD).stdout)[1]


class OneLink(unittest.TestCase):
    def test_the_link_is_the_services(self):
        """The same address as the service's chat answer (theodore apps/worker/src/routes/marketplace.ts)."""
        self.assertEqual(desktop.PLUGIN_LINK, LINK)


if __name__ == "__main__":
    unittest.main()
