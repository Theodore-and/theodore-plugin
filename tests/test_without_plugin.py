"""Theodore in an assistant whose company turned plugins off: one question, then its skills, Studio agent and tool server,
each where that assistant's settings allow it, kept up to date, taken back whole, and gone once the plugin is there.

The fake assistants answer in the words of Claude Code 2.1.292 and Codex 0.174 (the server commands and Codex's plugins
feature from runs of those in a temporary home; the company refusals from their own texts)."""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # also when run as tests.<module>
from support import IS_WINDOWS  # noqa: E402
from test_host_versions import FAKE_CODEX, _Hosts  # noqa: E402
from theodore_client import core, desktop, without_plugin  # noqa: E402

FAKE_CLAUDE = r'''
import json, os, sys
from pathlib import Path
args, refuse = sys.argv[1:], os.environ.get("FAKE_REFUSE", "").split(",")
with open(os.environ["FAKE_HOST_LOG"], "a") as log:
    log.write("claude " + " ".join(args) + "\n")
base = Path(os.environ["CLAUDE_CONFIG_DIR"])
installed, servers = base / "plugins" / "installed_plugins.json", base / ".claude.json"
def load(path):
    return json.loads(path.read_text()) if path.exists() else {}
def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))
if args == ["plugin", "list", "--json"]:
    print(json.dumps([{"id": k, "version": "0.0.1"} for k in load(installed).get("plugins", {})]))
elif args[:2] == ["plugin", "marketplace"] and args[2] == "add" and "plugins" in refuse:
    sys.exit("Marketplace source 'url' is blocked by enterprise policy. No external marketplaces are allowed.")
elif args[:2] == ["plugin", "install"]:
    if "plugins" in refuse:
        sys.exit('Plugin "theodore" not found in marketplace "theodore"')
    if "network" in refuse:
        sys.exit("Failed to download marketplace: getaddrinfo ENOTFOUND")
    save(installed, {"version": 2, "plugins": {"theodore@theodore": [{"scope": "user"}]}})
elif args[:2] == ["mcp", "add"]:
    if "servers" in refuse:
        sys.exit('Cannot add MCP server "theodore": server is not allowed by enterprise policy')
    command = args[args.index("--") + 1:]
    assert args[2:5] == ["--scope", "user", "theodore"], args
    value = load(servers)
    value.setdefault("mcpServers", {})["theodore"] = {"type": "stdio", "command": command[0], "args": command[1:], "env": {}}
    save(servers, value)
elif args == ["mcp", "remove", "--scope", "user", "theodore"]:
    value = load(servers)
    if "theodore" not in value.get("mcpServers", {}):
        sys.exit('No MCP server named "theodore" in user scope')
    del value["mcpServers"]["theodore"]
    save(servers, value)
'''

CODEX_REFUSES = r'''
off = os.environ.get("FAKE_REFUSE", "").split(",")
if args == ["features", "list"]:
    print("apps     stable  true\nplugins  stable  " + ("false" if "plugins" in off else "true")); sys.exit(0)
if args[:2] == ["plugin", "add"] and "plugins" in off:
    sys.exit("Error: plugin `theodore` was not found in marketplace `theodore`")
if args[:2] == ["mcp", "add"]:
    command = args[args.index("--") + 1:]
    drop("[mcp_servers.theodore]")
    table("[mcp_servers.theodore]", f"command = {json.dumps(command[0])}\nargs = {json.dumps(command[1:])}"); sys.exit(0)
if args[:2] == ["mcp", "get"]:
    print(json.dumps({"name": "theodore", "enabled": "servers" not in off, "disabled_reason": "requirements" if "servers" in off else None})); sys.exit(0)
if args[:2] == ["mcp", "remove"]:
    drop("[mcp_servers.theodore]"); sys.exit(0)
if args == ["--version"]:'''

AGENT = '---\nname: studio\ndescription: "Theodore Studio: works in one `part`."\nmodel: inherit\n---\n\nCarry out the "work".\n'


@unittest.skipIf(IS_WINDOWS, "the fake assistants are scripts with a shebang")
class WithoutThePlugin(_Hosts):
    def setUp(self):
        super().setUp()
        self.release("0.5.46")
        self.skills, self.agents = self.claude_dir / "skills", self.claude_dir / "agents"
        self.servers = self.claude_dir / ".claude.json"
        self.launcher = str(self.box.home / "bin" / "theodore")
        self.box.env["FAKE_REFUSE"] = "plugins"

    def release(self, version: str) -> None:
        root = self.plugin / "plugins" / "theodore"
        for skill in ("deck-design", "pptx"):
            (root / "skills" / skill / "scripts").mkdir(parents=True, exist_ok=True)
            (root / "skills" / skill / "scripts" / "theodore").write_text("#!/bin/sh\n")
            (root / "skills" / skill / "SKILL.md").write_text(
                f"---\nname: {skill}\nallowed-tools: mcp__plugin_theodore_theodore__guide\n---\nbody {version}\n")
        (root / "agents").mkdir(exist_ok=True)
        (root / "agents" / "studio.md").write_text(AGENT + version + "\n")
        (root / ".claude-plugin").mkdir(exist_ok=True)
        (root / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "theodore", "version": version}))

    def claude(self) -> None:
        self.tool(self.bin, "claude", FAKE_CLAUDE)

    def refusing_codex(self) -> None:
        self.tool(self.bin, "codex", FAKE_CODEX.replace('\nif args == ["--version"]:', CODEX_REFUSES, 1))

    def register(self, *flags: str, name: str = "OK", code: int = 0):
        result = self.client("hosts", "register", *flags)
        return result, *self.assertStatus(result, name, code)

    def managed(self, **settings) -> None:
        path = self.box.tmp / "managed-settings.json"
        path.write_text(json.dumps(settings))
        self.box.env["THEODORE_TEST_CLAUDE_MANAGED"] = str(path)

    def test_a_refused_plugin_is_one_question_and_nothing_is_added(self):
        self.claude()
        result, _first, nxt, tell = self.register()
        self.assertIn("claude-code: not added (plugins are turned off there)", result.stdout)
        self.assertIn("Do you want to use Theodore there without the plugin?", nxt)
        self.assertIn("Only on a yes, run", nxt)
        self.assertIn("hosts register --without-plugin", nxt)
        self.assertIn("Plugins are turned off in Claude Code", tell)
        self.assertFalse(self.skills.exists() or self.agents.exists() or self.servers.exists() or (self.claude_dir / "CLAUDE.md").exists())
        self.assertFalse([c for c in self.calls() if " mcp " in c])
        self.assertFalse((self.box.home / "state" / "hosts.pending").exists(), "a company's rule is not tried again every hour")

    def test_claude_code_gets_the_parts_on_the_persons_yes_and_gives_them_back(self):
        self.claude()
        (self.skills / "mine").mkdir(parents=True)
        self.servers.write_text(json.dumps({"numStartups": 3, "mcpServers": {"other": {"command": "x"}}}))
        result, _first, _next, tell = self.register("--without-plugin")
        self.assertIn("claude-code: added without the plugin (skills, Studio agent, tool server)", result.stdout)
        self.assertIn("Start a new session", tell)
        self.assertEqual((self.skills / "theodore-pptx" / "SKILL.md").read_text(),
                         "---\nname: theodore-pptx\nallowed-tools: mcp__theodore__guide\n---\nbody 0.5.46\n")
        agent = (self.agents / "theodore-studio.md").read_text()
        self.assertIn("\nname: theodore-studio\n", agent)
        self.assertNotIn("effort", agent)
        server = json.loads(self.servers.read_text())["mcpServers"]["theodore"]
        self.assertEqual((server["command"], server["args"]), (self.launcher, ["mcp"]))
        text = (self.claude_dir / "CLAUDE.md").read_text()
        self.assertIn("(theodore-deck-design, theodore-pptx)", text)
        self.assertIn("it is theodore-studio here", text)
        self.assertIn("added without the plugin", self.register()[0].stdout, "the yes is remembered")
        self.assertStatus(self.client("hosts", "unregister"), "OK", 0)
        self.assertEqual([p.name for p in self.skills.iterdir()], ["mine"])
        self.assertEqual(list(self.agents.iterdir()), [])
        self.assertEqual(json.loads(self.servers.read_text()), {"numStartups": 3, "mcpServers": {"other": {"command": "x"}}})
        self.assertNotIn(without_plugin.KEY, self.record())

    def test_each_part_a_company_refuses_is_left_out_and_said(self):
        self.claude()
        self.box.env["FAKE_REFUSE"] = "plugins,servers"
        self.managed(strictPluginOnlyCustomization=["agents"])
        result, *_rest = self.register("--without-plugin")
        self.assertIn("claude-code: added without the plugin (skills); Studio agent: not allowed by your company's settings; "
                      "tool server: not allowed by your company's settings", result.stdout)
        self.assertFalse(self.agents.exists() or self.servers.exists())
        self.assertNotIn("theodore-studio", (self.claude_dir / "CLAUDE.md").read_text())

    def test_where_only_its_tools_are_allowed_the_line_names_them_and_no_skill(self):
        self.claude()
        self.managed(strictPluginOnlyCustomization=["skills", "agents"])
        result, *_rest = self.register("--without-plugin")
        self.assertIn("claude-code: added without the plugin (tool server); ", result.stdout)
        text = (self.claude_dir / "CLAUDE.md").read_text()
        self.assertIn("use Theodore's tools (mcp__theodore__guide for its method, then mcp__theodore__pptx), unless", text)
        self.assertNotIn("deck-design", text)

    def test_everything_refused_is_said_plainly(self):
        self.claude()
        self.managed(strictPluginOnlyCustomization=True)
        _result, _first, _next, tell = self.register("--without-plugin")
        self.assertIn("do not allow Theodore here", tell)
        self.assertNotIn(without_plugin.KEY, self.record())
        self.assertFalse(self.skills.exists() or self.agents.exists() or self.servers.exists())

    def test_what_the_person_has_under_those_names_stays_theirs(self):
        self.claude()
        (self.skills / "theodore-pptx").mkdir(parents=True)
        (self.skills / "theodore-pptx" / "SKILL.md").write_text("mine\n")
        self.agents.mkdir()
        (self.agents / "theodore-studio.md").write_text("mine\n")
        self.servers.write_text(json.dumps({"mcpServers": {"theodore": {"command": "mine", "args": []}}}))
        result, *_rest = self.register("--without-plugin", name="RETRY", code=75)
        self.assertIn("claude-code: FAILED (skills: ", result.stdout)
        self.client("hosts", "unregister")
        self.assertEqual([p.name for p in self.skills.iterdir()], ["theodore-pptx"])
        self.assertEqual((self.agents / "theodore-studio.md").read_text(), "mine\n")
        self.assertEqual(json.loads(self.servers.read_text())["mcpServers"]["theodore"]["command"], "mine")

    def test_what_changed_since_is_kept_and_named(self):
        self.claude()
        self.register("--without-plugin")
        (self.agents / "theodore-studio.md").write_text("changed\n")
        self.servers.write_text(json.dumps({"mcpServers": {"theodore": {"command": "changed", "args": []}}}))
        result = self.client("hosts", "unregister")
        self.assertIn("theodore-studio.md (changed after Theodore wrote it", result.stdout)
        self.assertIn("the tool server theodore in Claude Code (it was changed after Theodore added it", result.stdout)
        self.assertEqual((self.agents / "theodore-studio.md").read_text(), "changed\n")

    def test_another_failure_is_no_question(self):
        self.claude()
        self.box.env["FAKE_REFUSE"] = "network"
        result, _first, nxt, _tell = self.register(name="RETRY", code=75)
        self.assertIn("claude-code: FAILED (Failed to download marketplace", result.stdout)
        self.assertNotIn("without the plugin", nxt)
        self.assertFalse(self.skills.exists())

    def test_codex_asks_then_gets_the_parts_in_its_own_formats_and_gives_them_back(self):
        self.refusing_codex()
        self.codex_home.mkdir(parents=True, exist_ok=True)
        (self.codex_home / "config.toml").write_text('model = "x"\n')
        _result, _first, nxt, _tell = self.register()
        self.assertIn("Plugins are turned off in Codex", nxt)
        self.assertNotIn("mcp_servers", self.config())
        result, *_rest = self.register("--without-plugin")
        self.assertIn("codex: added without the plugin (skills, Studio agent, tool server)", result.stdout)
        import tomllib
        agent = tomllib.loads((self.codex_home / "agents" / "theodore-studio.toml").read_text())
        self.assertEqual({k: agent[k] for k in ("name", "description")},
                         {"name": "theodore-studio", "description": "Theodore Studio: works in one `part`."})
        self.assertNotIn("model_reasoning_effort", agent)       # the designer works at the session's effort
        self.assertIn('Carry out the "work".', agent["developer_instructions"])
        self.assertEqual(tomllib.loads(self.config())["mcp_servers"]["theodore"],
                         {"command": self.launcher, "args": ["mcp", "--for", "codex"]})
        self.assertIn("it is theodore-studio here", (self.codex_home / "AGENTS.md").read_text())
        self.assertStatus(self.client("hosts", "unregister"), "OK", 0)
        self.assertEqual(self.config().strip(), 'model = "x"')
        self.assertEqual(list((self.codex_home / "agents").iterdir()), [])
        self.assertEqual(list((Path(self.box.env["HOME"]) / ".agents" / "skills").iterdir()), [])

    def test_codex_keeps_a_server_its_company_does_not_list_off_and_theodore_takes_it_out(self):
        self.refusing_codex()
        self.box.env["FAKE_REFUSE"] = "plugins,servers"
        result, *_rest = self.register("--without-plugin")
        self.assertIn("tool server: not allowed by your company's settings", result.stdout)
        self.assertNotIn("mcp_servers", self.config())

    def test_codexs_own_server_of_that_name_is_never_replaced(self):
        self.refusing_codex()
        self.codex_home.mkdir(parents=True, exist_ok=True)
        (self.codex_home / "config.toml").write_text('[mcp_servers.theodore]\ncommand = "mine"\n')
        self.register("--without-plugin", name="RETRY", code=75)
        self.client("hosts", "unregister")
        self.assertIn('command = "mine"', self.config())

    def test_without_the_assistants_command_the_server_goes_out_of_its_file(self):
        self.claude()
        self.refusing_codex()
        self.register("--without-plugin")
        with (self.codex_home / "config.toml").open("a") as config:      # Codex's own note of an approval
            config.write('\n[mcp_servers.theodore.tools.guide]\napproval_mode = "approve"\n\n[mcp_servers.other]\ncommand = "x"\n')
        for name in ("claude", "codex"):
            (self.bin / name).unlink()
        self.client("hosts", "unregister")
        self.assertEqual(json.loads(self.servers.read_text())["mcpServers"], {})
        self.assertNotIn("mcp_servers.theodore", self.config())
        self.assertIn("[mcp_servers.other]", self.config())

    def test_the_plugin_takes_over_when_it_arrives(self):
        self.claude()
        self.refusing_codex()
        self.register("--without-plugin")
        self.box.env["FAKE_REFUSE"] = ""
        result, *_rest = self.register()
        self.assertIn("claude-code: registered", result.stdout)
        self.assertIn("codex: registered", result.stdout)
        self.assert_only_the_plugin()

    def assert_only_the_plugin(self) -> None:
        self.assertEqual(list(self.skills.iterdir()) + list(self.agents.iterdir()), [])
        self.assertNotIn("theodore", json.loads(self.servers.read_text())["mcpServers"])
        self.assertNotIn("mcp_servers", self.config())
        self.assertIn("(theodore:deck-design, theodore:pptx)", (self.claude_dir / "CLAUDE.md").read_text())
        self.assertFalse({without_plugin.KEY, *without_plugin.SKILLS_KEYS.values()} & set(self.record()))

    def test_a_plugin_added_by_the_person_takes_over_at_the_next_command(self):
        self.claude()
        self.refusing_codex()
        self.register("--without-plugin")
        path = self.claude_dir / "plugins" / "installed_plugins.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"plugins": {"theodore@theodore": [{"scope": "user"}]}}))
        with (self.codex_home / "config.toml").open("a") as config:
            config.write('\n[plugins."theodore@theodore"]\nenabled = true\n')
        self.box.env["FAKE_REFUSE"] = ""        # plugins are allowed again
        commands = self.inside()
        commands._one_way_per_host()
        self.assert_only_the_plugin()

    def test_an_update_refreshes_the_parts_and_is_recorded_per_assistant(self):
        self.claude()
        self.refusing_codex()
        self.register("--without-plugin")
        commands = self.inside()
        from theodore_client import install
        (self.agents / "theodore-studio.md").unlink()           # the person removed this one: it stays away
        self.release("0.5.99")

        def run() -> dict:
            with mock.patch.object(install, "update_state", return_value={"plugin_latest": "0.5.99"}), \
                    mock.patch.object(install, "save_update_state") as saved, mock.patch.object(install, "announce"), \
                    mock.patch.object(commands, "refresh_stable_launcher", return_value=None):
                commands._update_plugins(mock.Mock())
            return saved.call_args.kwargs["plugin_update"]
        self.assertEqual(run()["hosts"], {"theodore": "current", "claude-code": "updated", "codex": "updated"})
        self.assertTrue(run()["ok"])
        self.assertEqual(run()["hosts"]["claude-code"], "current")
        self.assertIn("body 0.5.99", (self.skills / "theodore-pptx" / "SKILL.md").read_text())
        self.assertIn("0.5.99", (self.codex_home / "agents" / "theodore-studio.toml").read_text())
        self.assertFalse((self.agents / "theodore-studio.md").exists())

    def test_skill_copies_from_before_the_question_are_no_yes(self):
        self.claude()
        self.register("--without-plugin")
        record = core.read_json(self.box.home / "state" / "host-settings.json")
        record.pop(without_plugin.KEY)                                  # as 0.5.46 left it: the copies alone
        (self.box.home / "state" / "host-settings.json").write_text(json.dumps(record))
        self.assertEqual(without_plugin.refresh("claude-code", None, record, self.plugin), "updated")
        self.assertEqual(without_plugin.added(record, "claude-code"), {})
        (self.box.home / "state" / "host-settings.json").write_text(json.dumps(record))
        _result, _first, nxt, _tell = self.register()
        self.assertIn("Do you want to use Theodore there without the plugin?", nxt)

    def test_a_plugin_table_from_before_the_company_turned_plugins_off_takes_nothing_back(self):
        self.refusing_codex()
        self.codex_home.mkdir(exist_ok=True)
        (self.codex_home / "config.toml").write_text('[plugins."theodore@theodore"]\nenabled = true\n')
        self.register("--without-plugin")
        record = core.read_json(self.box.home / "state" / "host-settings.json")
        with mock.patch.dict(os.environ, self.box.env), mock.patch.object(core, "host_executable", return_value=str(self.bin / "codex")):
            self.assertFalse(without_plugin.give_way(record))

    def test_a_folder_the_person_put_in_the_links_place_is_kept(self):
        mine = self.box.tmp / "skills" / "theodore-pptx"
        mine.mkdir(parents=True)
        (mine / "note.md").write_text("mine")
        record, left = {"agents_skills": [str(mine)]}, []
        without_plugin.take_back("codex", None, record, left)
        self.assertTrue((mine / "note.md").exists())
        self.assertIn(str(mine), left[0])
        self.assertEqual(record, {})

    def test_the_welcome_asks_first_and_never_names_reload(self):
        self.claude()
        self.register()
        self.box.env.update(CLAUDECODE="1")
        commands = self.inside()
        from theodore_client import welcome
        status = welcome._welcome_status("OK", "Theodore is set up", False)
        self.assertTrue(status.next_step.startswith("first ask the user this one question"), status.next_step)
        self.assertNotIn("/reload-plugins", status.next_step + status.tell_user)
        self.assertIn("Start a new session", status.tell_user)
        self.assertEqual(commands._guide_tool(), commands.GUIDE_TOOL)
        self.register("--without-plugin")
        self.assertEqual(commands._guide_tool(), "mcp__theodore__guide")
        doctor = self.client("doctor").stdout
        self.assertRegex(doctor, r"assistant claude.*Theodore is there without its plugin")

    def test_codexs_skills_are_copies_on_windows(self):
        self.inside()
        record: dict = {}
        with mock.patch.object(without_plugin.core, "IS_WINDOWS", True), \
                mock.patch.object(without_plugin.Path, "home", return_value=self.box.tmp / "win"):
            self.assertTrue(without_plugin.link_skills(record, self.plugin))
            copy = self.box.tmp / "win" / ".agents" / "skills" / "theodore-pptx"
            self.assertEqual(record["agents_skills"][1], str(copy))
            self.assertFalse(copy.is_symlink())
            self.release("0.5.99")
            self.assertEqual(without_plugin.refresh("codex", None, record, self.plugin), "updated")
            self.assertIn("body 0.5.99", (copy / "SKILL.md").read_text())
            without_plugin.take_back("codex", None, record, [])
        self.assertFalse(copy.exists())
        self.assertEqual(record, {})


if __name__ == "__main__":
    unittest.main()
