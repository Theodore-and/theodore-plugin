"""Registration in the assistants as each version offers it (TR-RJB6PE, TR-HWBAFS, TR-S4HYBY, 28 Nov 2026).

Codex: which plugin commands a Codex has is read from its own help, once per version, and the plugin goes in the way
that version takes one: `codex plugin add` (0.131 on), the app server's plugin/install (0.122 to 0.130, which have no
`plugin add`), or not at all (before 0.122, which cannot read Theodore's .claude-plugin manifest), which is said and
never a failure. The fake Codex here answers as the
releases do (openai/codex, codex-rs/cli: the commands per version are in host_commands.py above CODEX_TAKES_THEODORE).

Claude Code: found where it lives also when it is not on PATH: the Claude Code running the command (its
CLAUDE_CODE_EXECPATH, the program of CLAUDE_PID), the Claude app's own copy (claude-code/<version>/<sha12>/), the editor
extensions' copy; registered by other means is read from its files; one that Theodore never met is registered by the
next command, never again after `hosts unregister`."""

from __future__ import annotations

import json
import os
import re
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # also when run as tests.<module>
from support import IS_WINDOWS, ClientCase  # noqa: E402
from theodore_client import host_commands  # noqa: E402

FAKE_CODEX = r'''
import json, os, sys
from pathlib import Path
version, args = os.environ.get("FAKE_CODEX_VERSION", "0.172.0"), sys.argv[1:]
with open(os.environ["FAKE_HOST_LOG"], "a") as log:
    log.write("codex " + " ".join(args) + "\n")
v = tuple(int(n) for n in version.split("."))
home = Path(os.environ["CODEX_HOME"])
config = home / "config.toml"
top = ["exec", "login", "mcp"] + (["marketplace"] if v == (0, 121, 0) else []) + (["plugin"] if v >= (0, 122, 0) else []) \
    + (["app-server"] if v >= (0, 110, 0) else []) + ["help"]
plugin = (["add", "list"] if v >= (0, 131, 0) else []) + ["marketplace"] + (["remove"] if v >= (0, 131, 0) else []) + ["help"]
market = ["add"] + (["list"] if v >= (0, 133, 0) else []) + ["upgrade", "remove", "help"]
def helptext(usage, names):
    return (f"Manage it\n\nUsage: {usage} [OPTIONS] <COMMAND>\n\nCommands:\n" + "".join(f"  {n:<12} Does {n}\n" for n in names)
            + "\nOptions:\n  -h, --help\n          Print help\n")
def text():
    return config.read_text() if config.exists() else ""
def table(header, body):
    home.mkdir(parents=True, exist_ok=True)
    if header not in text():
        config.write_text(text() + ("\n" if text() else "") + f"{header}\n{body}\n")
def drop(header):
    out, skip = [], False
    for line in text().splitlines(keepends=True):
        if line.startswith("["):
            skip = line.strip() == header
        if not skip:
            out.append(line)
    config.write_text("".join(out))
def refuse(word, usage):
    print(f"error: unrecognized subcommand '{word}'\n\nUsage: {usage} [OPTIONS] <COMMAND>\n\nFor more information, try '--help'.",
          file=sys.stderr)
    sys.exit(2)
if args == ["--version"]:
    print(f"codex-cli {version}"); sys.exit(0)
if args == ["--help"]:
    print("Codex CLI\n\n" + helptext("codex", top).replace("Usage: codex [OPTIONS] <COMMAND>",
          "Usage: codex [OPTIONS] [PROMPT]\n       codex [OPTIONS] <COMMAND> [ARGS]")); sys.exit(0)
if args and args[0] not in top and args[0] != "--help":           # clap takes the word for a prompt: the top help
    if "--help" in args:
        print("Codex CLI\n\nUsage: codex [OPTIONS] [PROMPT]\n"); sys.exit(0)
    print("Error: stdin is not a terminal", file=sys.stderr); sys.exit(1)
if args == ["plugin", "--help"]:
    print(helptext("codex plugin", plugin)); sys.exit(0)
if args == ["plugin", "marketplace", "--help"]:
    print(helptext("codex marketplace" if v < (0, 125, 0) else "codex plugin marketplace", market)); sys.exit(0)
if args[:2] == ["marketplace", "add"] or args[:3] == ["plugin", "marketplace", "add"]:
    table("[marketplaces.theodore]", 'source_type = "local"\nsource = %s' % json.dumps(args[-1])); sys.exit(0)
if args[:2] == ["plugin", "marketplace"]:
    if args[2] not in market:
        refuse(args[2], "codex plugin marketplace")
    if args[2] == "list":
        print("theodore  local" if "[marketplaces.theodore]" in text() else "")
    if args[2] == "remove":
        drop("[marketplaces.theodore]")
    sys.exit(0)
if args[:1] == ["plugin"]:
    if args[1] not in plugin:
        refuse(args[1], "codex plugin")
    if args[1] == "add":
        if os.environ.get("FAKE_CODEX_ADD") == "readonly":
            print("Error: config is read-only", file=sys.stderr); sys.exit(1)
        table('[plugins."theodore@theodore"]', "enabled = true"); sys.exit(0)
    if args[1] == "list":
        present = '[plugins."theodore@theodore"]' in text()
        installed = os.environ.get("FAKE_CODEX_PLUGIN_VERSION")
        if installed and "--json" in args:
            print(json.dumps({"installed": [{"pluginId": "theodore@theodore", "version": installed}] if present else []}))
        else:
            print("theodore@theodore  installed" if present else "no plugins")
    if args[1] == "remove":
        drop('[plugins."theodore@theodore"]')
    sys.exit(0)
if args == ["app-server"]:
    mode = os.environ.get("FAKE_CODEX_APP_SERVER", "ok")
    ready = False
    for line in sys.stdin:
        message = json.loads(line)
        method, mid = message.get("method"), message.get("id")
        if method == "initialize":
            print(json.dumps({"id": mid, "result": {"userAgent": "codex", "codexHome": str(home)}}), flush=True)
        elif method == "initialized":
            ready = True
        elif mid is not None and not ready:
            print(json.dumps({"id": mid, "error": {"code": -32600, "message": "Not initialized"}}), flush=True)
        elif method == "plugin/install":
            if mode == "unknown":
                print(json.dumps({"id": mid, "error": {"code": -32601, "message": "Method not found"}}), flush=True)
                continue
            if mode == "policy":
                print(json.dumps({"id": mid, "error": {"code": -32600, "message": "marketplace source is not allowed by policy"}}), flush=True)
                continue
            params = message["params"]
            assert Path(params["marketplacePath"]).is_absolute() and Path(params["marketplacePath"]).is_file(), params
            assert params["pluginName"] == "theodore", params
            table('[plugins."theodore@theodore"]', "enabled = true")
            (home / "plugins" / "cache" / "theodore" / "theodore" / "local").mkdir(parents=True, exist_ok=True)
            print(json.dumps({"method": "skills/changed", "params": {}}), flush=True)
            print(json.dumps({"id": mid, "result": {"authPolicy": "ON_USE", "appsNeedingAuth": []}}), flush=True)
    sys.exit(0)
sys.exit(0)
'''

FAKE_CLAUDE = r'''
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_HOST_LOG"], "a") as log:
    log.write(sys.argv[0] + " " + " ".join(args) + "\n")
base = os.environ["CLAUDE_CONFIG_DIR"]
installed = os.path.join(base, "plugins", "installed_plugins.json")
if args == ["plugin", "list", "--json"]:
    print(json.dumps([{"id": k} for k in (json.load(open(installed))["plugins"] if os.path.exists(installed) else {})]))
elif args[:2] == ["plugin", "install"]:
    os.makedirs(os.path.dirname(installed), exist_ok=True)
    json.dump({"version": 2, "plugins": {"theodore@theodore": [{"scope": "user", "version": "0.5.5"}]}}, open(installed, "w"))
'''

VERSIONS = {          # what each Codex's help lists, and how it takes Theodore's plugin
    "0.105.0": ("none", None),
    "0.112.0": ("none", None),
    "0.119.0": ("none", None),
    "0.121.0": ("none", None),
    "0.122.0": ("app-server", "plugin marketplace add"),
    "0.123.0": ("app-server", "plugin marketplace add"),
    "0.125.0": ("app-server", "plugin marketplace add"),
    "0.131.0": ("add", "plugin marketplace add"),
    "0.172.0": ("add", "plugin marketplace add"),
}


class _Hosts(ClientCase):
    def setUp(self):
        super().setUp()
        self.log = self.box.tmp / "host-calls.log"
        self.box.env["FAKE_HOST_LOG"] = str(self.log)
        self.codex_home = Path(self.box.env["CODEX_HOME"])
        self.claude_dir = Path(self.box.env["CLAUDE_CONFIG_DIR"])
        self.plugin = self.box.home / "plugin"
        (self.plugin / ".agents" / "plugins").mkdir(parents=True, exist_ok=True)
        (self.plugin / ".agents" / "plugins" / "marketplace.json").write_text('{"name": "theodore", "plugins": []}')
        self.bin = self.box.tmp / "fakebin"
        self.bin.mkdir()
        self.box.env["PATH"] = f"{self.bin}{os.pathsep}{self.box.env['PATH']}"

    def tool(self, folder: Path, name: str, source: str) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        path.write_text(f"#!{sys.executable}\n{source}")
        path.chmod(0o755)
        return path

    def codex(self, version: str) -> Path:
        self.box.env["FAKE_CODEX_VERSION"] = version
        if getattr(self, "_inside", False):            # the in-process client reads os.environ (patched, put back after)
            os.environ["FAKE_CODEX_VERSION"] = version
        return self.tool(self.bin, "codex", FAKE_CODEX)

    def calls(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []

    def config(self) -> str:
        path = self.codex_home / "config.toml"
        return path.read_text() if path.exists() else ""

    def record(self) -> dict:
        path = self.box.home / "state" / "host-settings.json"
        return json.loads(path.read_text()) if path.exists() else {}

    def inside(self, **env):
        """The client in this process, in the box's environment (for the functions themselves)."""
        patch = mock.patch.dict(os.environ, {**self.box.env, **env})
        patch.start()
        self.addCleanup(patch.stop)
        self._inside = True
        from theodore_client import core
        for name in ("_HOME", "_CONFIG"):
            other = mock.patch.object(core, name, None)
            other.start()
            self.addCleanup(other.stop)
        from theodore_client import commands
        return commands


@unittest.skipIf(IS_WINDOWS, "the fake assistants are scripts with a shebang; Windows is proven on the rig")
class CodexByVersion(_Hosts):
    def test_each_version_is_read_from_its_own_help_and_takes_the_plugin_its_way(self):
        commands = self.inside()
        for version, (way, market) in VERSIONS.items():
            with self.subTest(version=version):
                codex = str(self.codex(version))
                (self.box.home / "state" / "codex-cli.json").unlink(missing_ok=True)
                cli = commands._codex_cli(codex)
                self.assertEqual(cli["version"], version)
                self.assertEqual(commands._codex_way(cli), way)
                command = commands._codex_marketplace_add(codex, cli, self.plugin)
                self.assertEqual(" ".join(command[1:-1]) if command else None, market)
                self.assertEqual("add" in (cli["plugin"] or []), way == "add")

    def test_the_help_is_read_once_per_codex_version(self):
        commands = self.inside()
        codex = str(self.codex("0.125.0"))
        commands._codex_cli(codex)
        first = len(self.calls())
        self.assertGreaterEqual(first, 4, "version, top help, plugin help, marketplace help")
        commands._codex_cli(codex)
        self.assertEqual(self.calls()[first:], ["codex --version"], "then only the version is asked")
        self.codex("0.172.0")                       # the person updated Codex: read again
        self.assertIn("add", commands._codex_cli(codex)["plugin"])

    def test_a_help_that_cannot_be_read_keeps_todays_form(self):
        self.tool(self.bin, "codex", 'import sys\nopen(__import__("os").environ["FAKE_HOST_LOG"], "a").write("codex " + " ".join(sys.argv[1:]) + "\\n")\n')
        commands = self.inside()
        cli = commands._codex_cli(str(self.bin / "codex"))
        self.assertEqual(commands._codex_way(cli), "add")
        self.assertFalse((self.box.home / "state" / "codex-cli.json").exists(), "nothing kept for a Codex that said nothing")

    def test_a_codex_without_plugin_add_is_registered_through_its_app_server(self):
        """TR-RJB6PE: that Codex had `plugin marketplace` but no `plugin add` (0.122 to 0.130)."""
        self.codex("0.125.0")
        result = self.client("hosts", "register")
        self.assertStatus(result, "OK", 0)
        self.assertIn("codex: registered", result.stdout)
        calls = self.calls()
        self.assertIn(f"codex plugin marketplace add {self.plugin}", calls)
        self.assertIn("codex app-server", calls)
        self.assertFalse([c for c in calls if c.startswith(("codex plugin add", "codex plugin list", "codex plugin remove"))], calls)
        self.assertIn('[plugins."theodore@theodore"]', self.config())
        self.assertTrue(self.record().get("codex_registered"))
        doctor = self.client("doctor")
        self.assertRegex(doctor.stdout, r"assistant codex.*Theodore's plugin is registered")
        again = self.client("hosts", "register")             # registered: said from its config.toml, no command for it
        self.assertIn("codex: registered", again.stdout)
        unregister = self.client("hosts", "unregister")
        self.assertStatus(unregister, "OK", 0)
        self.assertNotIn("theodore", self.config())
        self.assertFalse((self.codex_home / "plugins" / "cache" / "theodore").exists())
        self.assertFalse([c for c in self.calls() if c.startswith("codex plugin remove")])

    def test_a_marketplace_added_before_a_failed_install_is_taken_back(self):
        self.codex("0.172.0")
        self.box.env["FAKE_CODEX_ADD"] = "readonly"
        self.assertIn("codex:", self.client("hosts", "register").stdout)
        self.assertIn("[marketplaces.theodore]", self.config())
        self.assertTrue(self.record().get("codex_added_marketplace"))
        self.client("hosts", "unregister")
        self.assertNotIn("theodore", self.config())

    def test_a_codex_that_cannot_load_theodores_plugin_gets_one_actionable_line_once_and_no_fault(self):
        for version in ("0.112.0", "0.121.0"):
            with self.subTest(version=version):
                self.codex(version)
                self.log.unlink(missing_ok=True)
                (self.box.home / "state" / "host-settings.json").unlink(missing_ok=True)
                result = self.client("hosts", "register")
                self.assertStatus(result, "OK", 0)
                self.assertNotIn("FAILED", result.stdout)
                self.assertIn(f"codex: not added (this Codex is {version}: update Codex to 0.122 or later to use Theodore there)",
                              result.stdout)
                self.assertFalse([c for c in self.calls() if c == "codex app-server" or c.startswith(("codex plugin", "codex marketplace"))
                                  and "--help" not in c], self.calls())
                self.assertFalse((self.box.home / "state" / "hosts.pending").exists(), "nothing left to retry")
                doctor = self.client("doctor").stdout
                self.assertRegex(doctor, rf"OK +assistant codex: .*Codex {re.escape(version)}, before 0\.122")
                self.assertNotIn("update Codex", doctor, "the sentence is said once, at registration")
                self.assertNotIn("theodore", self.config())

    def test_an_old_codex_updated_later_gets_theodore_at_the_next_command(self):
        self.codex("0.121.0")
        self.assertIn("update Codex to 0.122", self.client("hosts", "register").stdout)
        commands = self.inside()
        self.assertFalse(commands._codex_updated(), "the same program: nothing to do")
        time.sleep(0.01)
        self.codex("0.172.0")                                # the person updated Codex: its program changed
        self.assertTrue(commands._codex_updated())
        with mock.patch.object(commands.front, "refresh"), mock.patch.object(host_commands, "ensure_settings"), \
                mock.patch.object(host_commands, "_follow_claude_app"), mock.patch.object(host_commands, "_late_claude_app"), \
                mock.patch.object(commands.faults, "queue") as filed:
            commands.ensure_hosts()
        self.assertIn("codex plugin add theodore@theodore", self.calls())
        self.assertIn('[plugins."theodore@theodore"]', self.config())
        self.assertNotIn("codex_too_old", self.record())
        self.assertFalse(commands._codex_updated())
        filed.assert_not_called()

    def test_the_current_codex_is_registered_as_before(self):
        self.codex("0.172.0")
        self.assertIn("codex: registered", self.client("hosts", "register").stdout)
        self.assertIn("codex plugin add theodore@theodore", self.calls())
        self.assertNotIn("codex app-server", self.calls())
        self.client("hosts", "unregister")
        self.assertIn("codex plugin remove theodore@theodore", self.calls())

    def test_the_plugin_update_uses_the_same_way(self):
        self.codex("0.125.0")
        self.assertIn("codex: registered", self.client("hosts", "register").stdout)
        commands = self.inside()
        start = len(self.calls())
        with mock.patch.object(commands, "install_plugin"), mock.patch.object(commands, "refresh_stable_launcher", return_value=None), \
                mock.patch.object(commands.install, "announce"):
            commands.plugin_update_job()
        new = self.calls()[start:]
        self.assertIn("codex app-server", new)
        self.assertFalse([c for c in new if c.startswith(("codex plugin add", "codex plugin list", "codex plugin marketplace upgrade"))], new)
        self.assertEqual("updated", commands.install.update_state()["plugin_update"]["hosts"]["codex"])

    def test_a_successful_add_that_leaves_codex_on_the_old_version_is_retried_in_the_same_session(self):
        self.codex("0.172.0")
        self.assertIn("codex: registered", self.client("hosts", "register").stdout)
        commands = self.inside(FAKE_CODEX_PLUGIN_VERSION="0.5.13")
        install, core = commands.install, commands.core
        local = self.plugin / "plugins" / "theodore" / ".claude-plugin" / "plugin.json"
        core.write_json(local, {"version": "0.5.25"})
        install.save_update_state(plugin_latest="0.5.25", plugin_update={"version": "0.5.25", "ok": True, "session": "-"})
        started = time.time()
        add = "codex plugin add theodore@theodore"
        before = self.calls().count(add)
        with (mock.patch.object(core, "now", return_value=started) as now,
              mock.patch.object(core, "session_id", return_value=""), mock.patch.object(core.Job, "spawn") as spawn,
              mock.patch.object(commands, "refresh_stable_launcher", return_value=None), mock.patch.object(install, "announce") as announce):
            for count, delay in enumerate(install.PLUGIN_RETRY_S, start=1):
                self.assertTrue(install.start_plugin_update())
                self.assertEqual(commands.plugin_update_job(), 0)
                state = install.update_state()["plugin_update"]
                self.assertFalse(state["ok"])
                self.assertIn("still reports 0.5.13", state["hosts"]["codex"])
                self.assertEqual(state["retry"]["codex"], {"count": count, "at": int(now.return_value) + delay})
                self.assertEqual(self.calls().count(add), before + count)
                self.assertFalse(install.start_plugin_update(), "the retry is bounded by the backoff")
                now.return_value += delay
            self.assertEqual(spawn.call_count, 3)
            announce.assert_not_called()


@unittest.skipIf(IS_WINDOWS, "the fake assistants are scripts with a shebang; Windows is proven on the rig")
class OnlyTheodoresOwnFaultsAreFiled(_Hosts):
    """The background job files a host failure only when it is Theodore's: the assistant rejected a form its own help
    offered, or its app server did not know the request. Absent, too old, its own refusal: said, never filed."""

    def ensure(self, commands) -> list[str]:
        marker = commands._hosts_pending_path()
        marker.parent.mkdir(parents=True, exist_ok=True)
        commands.core.write_atomic(marker, "1", 0o600)
        filed: list[str] = []
        with mock.patch.object(commands.front, "refresh"), mock.patch.object(host_commands, "ensure_settings"), \
                mock.patch.object(host_commands, "_follow_claude_app"), \
                mock.patch.object(commands.faults, "queue", side_effect=lambda summary, *a: filed.append(summary)):
            commands.ensure_hosts()
        return filed

    def test_conditions_of_the_computer_are_not_filed(self):
        for version, env in (("0.112.0", {}), ("0.125.0", {"FAKE_CODEX_APP_SERVER": "policy"}),
                             ("0.172.0", {"FAKE_CODEX_ADD": "readonly"})):
            with self.subTest(version=version, env=env):
                self.codex(version)
                for name in ("codex-cli.json", "host-settings.json"):
                    (self.box.home / "state" / name).unlink(missing_ok=True)
                commands = self.inside(**env)
                self.assertEqual([], self.ensure(commands))

    def test_claude_code_not_found_inside_it_is_not_filed(self):
        commands = self.inside(CLAUDECODE="1")
        self.assertEqual([], self.ensure(commands))

    def test_a_form_its_help_offered_and_it_refused_is_filed_once(self):
        self.codex("0.125.0")
        commands = self.inside(FAKE_CODEX_APP_SERVER="unknown")
        filed = self.ensure(commands)
        self.assertEqual(1, len(filed), filed)
        self.assertIn("background job hosts failed", filed[0])
        self.assertIn("codex 0.125.0", filed[0])
        self.assertIn("Method not found", filed[0])


class ClaudeWhereItLives(_Hosts):
    def found(self, **env) -> str | None:
        self.inside(**env)
        from theodore_client import core
        return core.host_executable("claude")

    def test_the_running_claude_code_says_where_it_is(self):
        binary = self.box.user_home / "elsewhere" / ("claude.exe" if IS_WINDOWS else "claude")
        binary.parent.mkdir(parents=True)
        binary.write_text("")
        binary.chmod(0o755)
        self.assertIsNone(self.found())
        self.assertEqual(self.found(CLAUDE_CODE_EXECPATH=str(binary)), str(binary))
        node = binary.with_name("node")
        node.write_text("")
        self.assertIsNone(self.found(CLAUDE_CODE_EXECPATH=str(node)), "Claude Code run by Node: its program is not claude")

    def test_a_resident_service_finds_it_by_the_process_it_names(self):
        """The service sees CLAUDE_PID only (C1's allow-list), not CLAUDE_CODE_EXECPATH: the program of that process."""
        self.inside()
        from theodore_client import core
        here = core._process_program(os.getpid())          # this very process: its program, read from the system
        self.assertIsNotNone(here)
        self.assertTrue(here.is_file(), here)
        self.assertIsNone(core._process_program(2 ** 22 + 12345), "no such process")
        binary = self.box.user_home / "app" / ("claude.exe" if IS_WINDOWS else "claude")
        binary.parent.mkdir(parents=True)
        binary.write_text("")
        binary.chmod(0o755)
        with mock.patch.object(core, "_process_program", side_effect=lambda pid: binary if pid == 4242 else here):
            self.assertEqual(self.found(CLAUDE_PID="4242"), str(binary))
            self.assertIsNone(self.found(CLAUDE_PID="4243"), "a process whose program is not claude")
            self.assertIsNone(self.found(CLAUDE_PID="not a pid"))

    def test_the_claude_apps_own_copy_newest_first_on_windows(self):
        self.inside()
        from theodore_client import core, desktop
        data = self.box.user_home / "AppData" / "Local" / "Claude-Data" / "claude_pzs8sxrjxfjjc"
        old = data / "claude-code" / "2.1.98" / "0123456789ab" / "claude.exe"
        new = data / "claude-code" / "2.1.325" / "485fdac4332e" / "claude.exe"
        legacy = data / "claude-code" / "2.1.40" / "claude.exe"
        for path in (old, new, legacy):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("")
        with mock.patch.object(core, "IS_WINDOWS", True), mock.patch.object(desktop, "config_dirs", return_value=[data]):
            self.assertEqual(core.bundled_claude()[:3], [new, old, legacy])
            self.assertEqual(core.host_executable("claude"), str(new))

    @unittest.skipUnless(sys.platform == "darwin", "the Claude app's macOS layout")
    def test_the_claude_apps_own_copy_on_macos(self):
        app = self.box.user_home / "Library" / "Application Support" / "Claude" / "claude-code" / "2.1.325" / "485fdac4332e"
        binary = app / "claude.app" / "Contents" / "MacOS" / "claude"
        binary.parent.mkdir(parents=True)
        binary.write_text("")
        binary.chmod(0o755)
        self.assertEqual(self.found(), str(binary))

    def test_an_editor_extensions_copy(self):
        exe = "claude.exe" if IS_WINDOWS else "claude"
        for version in ("2.1.300", "2.1.332"):
            binary = self.box.user_home / ".vscode" / "extensions" / f"anthropic.claude-code-{version}-darwin-arm64" / "resources" / "native-binary" / exe
            binary.parent.mkdir(parents=True)
            binary.write_text("")
            binary.chmod(0o755)
        self.assertIn("2.1.332", self.found())

    def test_codex_as_an_editor_extension_carries_it(self):
        self.inside()
        from theodore_client import core
        exe = "codex.exe" if IS_WINDOWS else "codex"
        binary = self.box.user_home / ".vscode" / "extensions" / "openai.chatgpt-26.1120.50957-darwin-arm64" / "bin" / "macos-aarch64" / exe
        binary.parent.mkdir(parents=True)
        binary.write_text("")
        binary.chmod(0o755)
        self.assertEqual(core.host_executable("codex"), str(binary))

    def program(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")
        path.chmod(0o755)
        return path

    @unittest.skipUnless(sys.platform == "darwin", "the ChatGPT app's macOS layout")
    def test_codex_as_the_chatgpt_app_carries_it(self):
        self.inside()
        from theodore_client import core
        self.assertIsNone(core.host_executable("codex"), "a test never sees the app of the computer it runs on")
        apps = self.box.user_home / "Applications"
        old = self.program(apps / "Codex.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex")
        self.assertEqual(core.host_executable("codex"), str(old))
        own = self.program(apps / "ChatGPT.app/Contents/Resources/codex-cli/bin/codex")
        self.assertEqual(core.host_executable("codex"), str(own))
        installed = self.program(self.bin / "codex")
        self.assertEqual(core.host_executable("codex"), str(installed), "elsewhere the person's own Codex comes first")
        for name, value in (("CODEX_INTERNAL_ORIGINATOR_OVERRIDE", "Codex Desktop"), ("__CFBundleIdentifier", "com.openai.codex")):
            with mock.patch.dict(os.environ, {name: value}):
                self.assertEqual(core.host_executable("codex"), str(own), "in the app, the app's")

    def test_codex_as_the_chatgpt_app_copies_it_on_windows_newest_first(self):
        self.inside()
        from theodore_client import core
        store = self.box.user_home / "AppData" / "Local" / "OpenAI" / "Codex" / "bin"
        old, new = self.program(store / "codex.exe"), self.program(store / "0123456789abcdef" / "codex.exe")
        other = self.program(store / "backup" / "codex.exe")
        os.utime(old, (1000, 1000))
        with mock.patch.object(core, "IS_WINDOWS", True), mock.patch.dict(os.environ, {"LOCALAPPDATA": str(store.parents[2])}):
            self.assertEqual(core.app_codex(), [new, old])
            self.assertNotIn(other, core.app_codex())
            self.assertEqual(core.host_executable("codex"), str(new))


@unittest.skipIf(IS_WINDOWS, "the fake assistants are scripts with a shebang; Windows is proven on the rig")
class ClaudeOnlyInTheApp(_Hosts):
    """TR-HWBAFS, TR-S4HYBY: the Claude app's Code tab with no claude command anywhere on PATH."""

    def app_claude(self) -> Path:
        folder = self.box.user_home / ".vscode" / "extensions" / "anthropic.claude-code-2.1.332-linux-x64" / "resources" / "native-binary"
        return self.tool(folder, "claude", FAKE_CLAUDE)

    def test_registration_uses_the_copy_the_running_claude_code_names(self):
        binary = self.tool(self.box.user_home / "app-copy", "claude", FAKE_CLAUDE)
        result = self.client("hosts", "register", env={"CLAUDECODE": "1", "CLAUDE_CODE_EXECPATH": str(binary)})
        self.assertStatus(result, "OK", 0)
        self.assertIn("claude-code: registered", result.stdout)
        self.assertIn(f"{binary} plugin install theodore --marketplace {self.api.base}/marketplace.json", self.calls())
        self.assertEqual(self.record()["claude_path"], str(binary))
        self.assertIn("theodore@theodore", (self.claude_dir / "plugins" / "installed_plugins.json").read_text())

    def test_registered_by_other_means_needs_no_command(self):
        installed = self.claude_dir / "plugins" / "installed_plugins.json"
        installed.parent.mkdir(parents=True)
        installed.write_text(json.dumps({"version": 2, "plugins": {"theodore@theodore": [{"scope": "user"}]}}))
        result = self.client("hosts", "register", env={"CLAUDECODE": "1"})
        self.assertStatus(result, "OK", 0)
        self.assertIn("claude-code: already registered", result.stdout)
        self.assertNotIn("FAILED", result.stdout)

    def test_an_installation_that_never_met_it_registers_it_at_the_next_command_once(self):
        """A computer already in that state when 0.5.5 arrives: no new pasted sentence."""
        commands = self.inside()
        self.assertFalse(commands._host_never_registered(), "no Claude Code anywhere")
        binary = self.app_claude()
        self.assertTrue(commands._host_never_registered())
        with mock.patch.object(commands.front, "refresh"), mock.patch.object(host_commands, "ensure_settings"), \
                mock.patch.object(host_commands, "_follow_claude_app"), mock.patch.object(commands.faults, "queue"):
            commands.ensure_hosts()
        self.assertIn(f"{binary} plugin install theodore --marketplace {self.api.base}/marketplace.json", self.calls())
        self.assertEqual(self.record()["claude_path"], str(binary))
        self.assertFalse(commands._host_never_registered(), "met now: never again by itself")
        commands.hosts("unregister", False)
        self.assertFalse(commands._host_never_registered(), "taken out by the person: never again by itself")


FAKE_CLAUDE_UPDATE = r'''
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_HOST_LOG"], "a") as log:
    log.write("claude " + " ".join(args) + "\n")
installed = os.path.join(os.environ["CLAUDE_CONFIG_DIR"], "plugins", "installed_plugins.json")
record = json.load(open(installed))
if args == ["plugin", "list", "--json"]:
    print(json.dumps([{"id": k, "version": v[0].get("version")} for k, v in record["plugins"].items()]))
elif args == ["plugin", "marketplace", "update", "theodore"]:
    if os.environ.get("FAKE_CLAUDE_MARKET") == "fail":
        print("Error: failed to refresh marketplace theodore", file=sys.stderr); sys.exit(1)
elif args == ["plugin", "update", "theodore@theodore"]:
    to = os.environ.get("FAKE_CLAUDE_UPDATE_TO")
    if to:
        record["plugins"]["theodore@theodore"][0]["version"] = to
        json.dump(record, open(installed, "w"))
        print(f"Plugin theodore updated to {to}")
    else:
        print("theodore is already at the latest version")
'''


@unittest.skipIf(IS_WINDOWS, "the fake assistants are scripts with a shebang; Windows is proven on the rig")
class ClaudeCodesCopyIsUpdated(_Hosts):
    """7 Dec, a Windows user on client 0.5.27: Claude Code still ran plugin 0.5.2 from its cache, and that is the
    version the platform records (core.plugin_version reads the calling skill folder first). The job skipped Claude
    Code whenever Theodore had found the plugin already there at registration (claude_registered False: not ours to
    remove, which governs the uninstall only), and it took `claude plugin update`'s exit 0 as proof of an update."""

    def job(self, registered_by_theodore: bool, **env):
        installed = self.claude_dir / "plugins" / "installed_plugins.json"
        installed.parent.mkdir(parents=True, exist_ok=True)
        installed.write_text(json.dumps({"version": 2, "plugins": {"theodore@theodore": [{"scope": "user", "version": "0.5.2"}]}}))
        claude = self.tool(self.bin, "claude", FAKE_CLAUDE_UPDATE)
        commands = self.inside(**env)
        install, core = commands.install, commands.core
        core.write_json(self.box.home / "state" / "host-settings.json",
                        {"claude_path": str(claude), "claude_registered": registered_by_theodore})
        install.save_update_state(plugin_latest="0.5.27")
        with mock.patch.object(commands, "install_plugin"), mock.patch.object(commands, "refresh_stable_launcher", return_value=None), \
                mock.patch.object(install, "announce"):
            self.assertEqual(commands.plugin_update_job(), 0)
        return install.update_state()["plugin_update"], json.loads(installed.read_text())

    def test_a_copy_theodore_found_already_there_is_updated_too(self):
        state, record = self.job(False, FAKE_CLAUDE_UPDATE_TO="0.5.27")
        self.assertIn("claude plugin update theodore@theodore", self.calls())
        self.assertEqual(state["hosts"].get("claude-code"), "updated")
        self.assertEqual(record["plugins"]["theodore@theodore"][0]["version"], "0.5.27")
        self.assertNotIn("claude-code", state.get("retry") or {})

    def test_an_update_that_leaves_the_old_version_is_a_failure_with_a_retry(self):
        state, _record = self.job(True, FAKE_CLAUDE_MARKET="fail")
        self.assertIn("claude plugin update theodore@theodore", self.calls())
        detail = state["hosts"]["claude-code"]
        self.assertTrue(detail.startswith("claude still reports 0.5.2 after update (expected 0.5.27)"), detail)
        self.assertIn("its marketplace update said: Error: failed to refresh marketplace theodore", detail)
        self.assertEqual(state["retry"]["claude-code"]["count"], 1)
        self.assertFalse(state["ok"])



@unittest.skipIf(IS_WINDOWS, "the fake assistants are scripts with a shebang; Windows is proven on the rig")
class PluginJobAfterTheClientSwitch(_Hosts):
    """8 Dec, production: a Windows Claude Code on plugin 0.5.2 under client 0.5.31, a Mac on plugin 0.5.24 under client
    0.5.32. The check that brings a new client starts the plugin job first, in the old client's code (Job.spawn runs the
    calling client), so the job for a release ran as a client up to 0.5.27 wrote it: Claude Code skipped, or an exit 0
    recorded as "updated", and the next try held a day away. The new client found that attempt current and did
    nothing; the false "updated" also kept the skill load's notice quiet. An attempt by an older client (none named: a
    client up to 0.5.32) is now due at once, and its results and retries are not carried into this client's job."""

    def setUp(self):
        super().setUp()
        self.started = time.time()

    def plant(self, copy: str, attempt_client: str | None = None, **env):
        installed = self.claude_dir / "plugins" / "installed_plugins.json"
        installed.parent.mkdir(parents=True, exist_ok=True)
        installed.write_text(json.dumps({"version": 2, "plugins": {"theodore@theodore": [{"scope": "user", "version": copy}]}}))
        claude = self.tool(self.bin, "claude", FAKE_CLAUDE_UPDATE)
        commands = self.inside(**env)
        install, core = commands.install, commands.core
        core.write_json(self.box.home / "state" / "host-settings.json", {"claude_path": str(claude), "claude_registered": False})
        core.write_json(self.plugin / "plugins" / "theodore" / ".claude-plugin" / "plugin.json", {"version": "0.5.32"})
        old = {"version": "0.5.32", "ok": True, "hosts": {"claude-code": "updated", "theodore": "updated"}, "retry": {},
               "finished": int(self.started), "next_check": int(self.started) + install.DAY}     # what a client <= 0.5.27 wrote
        if attempt_client:
            old["client"] = attempt_client
        install.save_update_state(plugin_latest="0.5.32", plugin_update=old)
        self.now = self.enterContext(mock.patch.object(core, "now", return_value=self.started))
        self.spawn = self.enterContext(mock.patch.object(core.Job, "spawn"))
        self.enterContext(mock.patch.object(commands, "install_plugin"))
        self.enterContext(mock.patch.object(commands, "refresh_stable_launcher", return_value=None))
        self.enterContext(mock.patch.object(install, "announce"))
        return commands, install, core, installed

    def copy_version(self, installed: Path) -> str:
        return json.loads(installed.read_text())["plugins"]["theodore@theodore"][0]["version"]

    def test_an_older_clients_attempt_is_due_at_once_and_the_new_client_updates_the_copy(self):
        from theodore_client import __version__
        commands, install, _core, installed = self.plant("0.5.27", FAKE_CLAUDE_UPDATE_TO="0.5.32")
        self.assertTrue(install.plugin_update_due(install.update_state()), "the old client's day-long hold does not apply")
        self.assertTrue(install.start_plugin_update())
        started = install.update_state()["plugin_update"]
        self.assertEqual(started["client"], __version__)
        self.assertNotIn("hosts", started, "the old client's false \"updated\" is not carried")
        self.assertEqual(commands.plugin_update_job(), 0)
        state = install.update_state()["plugin_update"]
        self.assertIn("claude plugin update theodore@theodore", self.calls())
        self.assertEqual(state["hosts"]["claude-code"], "updated")
        self.assertEqual(state["client"], __version__)
        self.assertEqual(self.copy_version(installed), "0.5.32")

    def test_a_0_5_24_copy_under_a_newer_client_catches_up_at_its_first_check(self):
        commands, install, _core, installed = self.plant("0.5.24", FAKE_CLAUDE_UPDATE_TO="0.5.32")
        self.assertTrue(install.start_plugin_update())
        self.assertEqual(commands.plugin_update_job(), 0)
        self.assertEqual(self.copy_version(installed), "0.5.32")

    def test_the_false_updated_no_longer_keeps_the_notice_quiet(self):
        commands, install, core, _installed = self.plant("0.5.27", FAKE_CLAUDE_MARKET="fail")
        quiet = dict(directory_copy=mock.patch.object(core, "directory_copy", return_value=False),
                     host=mock.patch.object(core, "host_name", return_value="claude-code"),
                     version=mock.patch.object(core, "plugin_version", return_value="0.5.27"))
        with quiet["directory_copy"], quiet["host"], quiet["version"]:
            self.assertIsNotNone(install.plugin_notice(daily=False), "the older client's \"updated\" is not this client's")
            self.assertTrue(install.start_plugin_update())
            self.assertEqual(commands.plugin_update_job(), 0)
            notice = install.plugin_notice(daily=False)
        self.assertIsNotNone(notice)
        self.assertIn("claude still reports 0.5.27 after update (expected 0.5.32)", notice)

    def test_the_same_client_does_not_run_again_at_every_tick(self):
        commands, install, _core, _installed = self.plant("0.5.27", FAKE_CLAUDE_UPDATE_TO="0.5.32")
        self.assertTrue(install.start_plugin_update())
        # killed before it wrote a result: the one-hour retry holds, by this client
        self.assertFalse(install.plugin_update_due(install.update_state()))
        self.now.return_value += install.PLUGIN_RETRY_S[0]
        self.assertTrue(install.start_plugin_update())
        self.assertEqual(commands.plugin_update_job(), 0)
        for _tick in range(5):
            self.now.return_value += 60
            self.assertFalse(install.plugin_update_due(install.update_state()))
            self.assertFalse(install.start_plugin_update())
        self.assertEqual(self.spawn.call_count, 2)

    def test_the_retry_spacing_holds_after_the_switch(self):
        commands, install, _core, _installed = self.plant("0.5.27", FAKE_CLAUDE_MARKET="fail")
        update = "claude plugin update theodore@theodore"
        for count, delay in enumerate(install.PLUGIN_RETRY_S, start=1):
            self.assertTrue(install.start_plugin_update())
            self.assertEqual(commands.plugin_update_job(), 0)
            state = install.update_state()["plugin_update"]
            self.assertEqual(state["retry"]["claude-code"], {"count": count, "at": int(self.now.return_value) + delay})
            self.assertEqual(self.calls().count(update), count)
            self.now.return_value += delay - 1
            self.assertFalse(install.start_plugin_update(), "the retry is bounded by the backoff")
            self.now.return_value += 1
        self.assertEqual(self.spawn.call_count, 3)

    def test_a_newer_clients_attempt_is_not_redone_by_an_older_one(self):
        _commands, install, _core, _installed = self.plant("0.5.27", attempt_client="99.0.0")
        self.assertFalse(install.plugin_update_due(install.update_state()))
        self.assertFalse(install.start_plugin_update())
        self.spawn.assert_not_called()


FAKE_CLAUDE_SYNCED = r"""
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_HOST_LOG"], "a") as log:
    log.write("claude " + " ".join(args) + "\n")
installed = os.path.join(os.environ["CLAUDE_CONFIG_DIR"], "plugins", "installed_plugins.json")
record = json.load(open(installed)) if os.path.exists(installed) else {"version": 2, "plugins": {}}
if args == ["plugin", "list", "--json"]:
    rows = [{"id": k, "version": v[0].get("version"), "scope": "user", "enabled": True} for k, v in record["plugins"].items()]
    # what Claude Code 2.1.292 lists for a copy synced from the person's Claude account
    rows.append({"id": "theodore@synced", "version": os.environ["FAKE_SYNCED_VERSION"], "scope": "user", "enabled": True})
    print(json.dumps(rows))
elif args[:2] == ["plugin", "install"]:
    if os.environ.get("FAKE_CLAUDE_INSTALL") == "fail":
        print("Error: marketplace theodore could not be reached", file=sys.stderr); sys.exit(1)
    record["plugins"]["theodore@theodore"] = [{"scope": "user", "version": os.environ["FAKE_CLAUDE_INSTALL_VERSION"]}]
    os.makedirs(os.path.dirname(installed), exist_ok=True)
    json.dump(record, open(installed, "w"))
    print("Installed theodore")
elif args[:2] == ["plugin", "update"]:
    if args[2] not in record["plugins"]:
        print(f'Failed to update plugin "{args[2]}": Plugin "theodore" not found', file=sys.stderr); sys.exit(1)
elif args[:3] == ["plugin", "marketplace", "list"]:
    print("Configured marketplaces:")
"""


@unittest.skipIf(IS_WINDOWS, "the fake assistants are scripts with a shebang; Windows is proven on the rig")
class TheAccountsSyncedCopy(_Hosts):
    """8 Dec, production report: a Windows Code tab with no theodore marketplace added in Claude Code ran Theodore 0.5.13
    synced from the person's Claude account while 0.5.32 was current. The job skipped Claude Code (no theodore@theodore)
    and the notice named `claude plugin update theodore@theodore`, which fails there. The job now installs Theodore's
    own copy, which Claude Code loads in place of the synced one, and turns the synced one off; where it cannot, or must
    not (the person took Theodore's copy out), it never runs `claude plugin update` on a copy that is not there."""

    def plant(self, record: dict | None = None, **env):
        env.setdefault("FAKE_SYNCED_VERSION", "0.5.13")
        env.setdefault("FAKE_CLAUDE_INSTALL_VERSION", "0.5.32")
        claude = self.tool(self.bin, "claude", FAKE_CLAUDE_SYNCED)
        commands = self.inside(**env)
        install, core = commands.install, commands.core
        bucket = self.claude_dir / "plugins" / "synced" / "bucket"
        (bucket / "theodore" / ".claude-plugin").mkdir(parents=True)
        core.write_json(bucket / "manifest.json", {"plugins": [{"name": "theodore", "marketplaceName": "theodore-plugin",
                                                                  "marketplaceKind": "account_marketplace"}]})
        core.write_json(bucket / "theodore" / ".claude-plugin" / "plugin.json", {"name": "theodore", "version": env["FAKE_SYNCED_VERSION"]})
        core.write_json(self.box.home / "state" / "host-settings.json", {"claude_path": str(claude), **(record or {})})
        install.save_update_state(plugin_latest="0.5.32")
        self.enterContext(mock.patch.object(commands, "install_plugin"))
        self.enterContext(mock.patch.object(commands, "refresh_stable_launcher", return_value=None))
        self.enterContext(mock.patch.object(install, "announce"))
        return commands, install, core

    def settings(self) -> dict:
        path = self.claude_dir / "settings.json"
        return json.loads(path.read_text()) if path.exists() else {}

    def test_theodores_own_copy_is_installed_and_the_synced_one_turned_off(self):
        commands, install, _core = self.plant()
        self.assertEqual(commands.plugin_update_job(), 0)
        state = install.update_state()["plugin_update"]
        self.assertEqual(state["hosts"]["claude-code"], "updated")
        self.assertTrue(any(c.startswith("claude plugin install theodore") for c in self.calls()), self.calls())
        self.assertFalse(any(c.startswith("claude plugin update") for c in self.calls()), self.calls())
        self.assertIs(self.settings().get("enabledPlugins", {}).get("theodore@synced"), False)
        self.assertTrue(self.record().get("claude_registered"), "the uninstall takes Theodore's copy back")

    def test_a_failed_install_is_retried_later_and_the_notice_names_no_command(self):
        commands, install, core = self.plant(FAKE_CLAUDE_INSTALL="fail")
        self.assertEqual(commands.plugin_update_job(), 0)
        state = install.update_state()["plugin_update"]
        self.assertIn("its copy synced from claude.ai is 0.5.13", state["hosts"]["claude-code"])
        self.assertEqual(state["retry"]["claude-code"]["count"], 1)
        self.assertFalse(any(c.startswith("claude plugin update") for c in self.calls()), self.calls())
        root = self.claude_dir / "plugins" / "synced" / "bucket" / "theodore"
        with mock.patch.dict(os.environ, {"THEODORE_SKILL_DIR": str(root / "skills" / "pptx")}), \
                mock.patch.object(core, "host_name", return_value="claude-code"):
            notice = install.plugin_notice(daily=False)
        self.assertIsNotNone(notice)
        self.assertNotIn("claude plugin update", notice)
        self.assertIn("Check for updates", notice)

    def test_not_again_once_the_person_took_theodores_copy_out(self):
        commands, install, _core = self.plant({"claude_registered": True})
        self.assertEqual(commands.plugin_update_job(), 0)
        self.assertFalse(any(c.startswith("claude plugin install") or c.startswith("claude plugin update") for c in self.calls()),
                         self.calls())
        self.assertNotIn("claude-code", install.update_state()["plugin_update"]["hosts"])

    def test_a_current_synced_copy_is_left_alone(self):
        commands, install, _core = self.plant(FAKE_SYNCED_VERSION="0.5.32")
        self.assertEqual(commands.plugin_update_job(), 0)
        self.assertFalse(any(c.startswith("claude plugin install") for c in self.calls()), self.calls())


class PluginVersionReadFromTheCallingCopy(ClientCase):
    """The version the platform records is the manifest's whole version string, read from the plugin folder of the
    skill that called (Claude Code's cache/theodore/theodore/<version>/skills/pptx): 0.5.27 is never cut to 0.5.2."""

    def test_the_cache_folder_shapes(self):
        from theodore_client import core
        for version in ("0.5.2", "0.5.27", "0.5.32"):
            root = self.box.tmp / "claude" / "plugins" / "cache" / "theodore" / "theodore" / version
            (root / "skills" / "pptx").mkdir(parents=True, exist_ok=True)
            core.write_json(root / ".claude-plugin" / "plugin.json", {"name": "theodore", "version": version})
            with mock.patch.dict(os.environ, {"THEODORE_SKILL_DIR": str(root / "skills" / "pptx")}):
                self.assertEqual(core.plugin_version(), version)


if __name__ == "__main__":
    unittest.main()
