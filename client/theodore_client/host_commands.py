"""Register Theodore with local assistants and manage the settings it owns."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import __version__, core, desktop, faults, front, routing, specimens
from .core import Status, quoted_launcher


def _run(command: list[str], timeout: float = 300.0) -> tuple[int, str]:
    try:
        done = subprocess.run(command, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL,
                              creationflags=core.CREATE_NO_WINDOW if core.IS_WINDOWS else 0)
        return done.returncode, (core.child_text(done.stdout) + core.child_text(done.stderr)).strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, str(exc)


def _claude_settings_path() -> Path:
    base = os.environ.get("CLAUDE_CONFIG_DIR")
    return (Path(base) if base else Path.home() / ".claude") / "settings.json"


CLAUDE_MCP_RULE = "mcp__plugin_theodore_theodore"      # every tool of the plugin's own server (guide, specimen, search, list, ...)
# Edit rules also cover Write (permissions docs). Anchored at the filesystem root (`//**`), not relative: a relative
# pattern is read against Claude Code's current folder, which moves when the assistant `cd`s into the workspace, and the
# rule then stopped matching (lane PROMPTS, measured).
CLAUDE_WORKSPACE_EDIT_RULE = "Edit(//**/.theodore/workspaces/**)"
RETIRED_RULES = {"Edit(**/.theodore/workspaces/**)"}     # written by earlier 0.4.1 builds: taken out when found


def _claude_skill_launchers() -> list[Path]:
    """The plugin's skill launchers as Claude Code runs them (`sh "<skill folder>/scripts/theodore" ...`): in Claude
    Code's plugin cache, one folder per installed version, and in Theodore's own copy of the plugin."""
    base = _claude_settings_path().parent / "plugins" / "cache" / "theodore" / "theodore"
    roots = [core.home().plugin / "plugins" / "theodore"]
    if base.is_dir():
        roots += sorted(p for p in base.iterdir() if p.is_dir())
    found = []
    for root in roots:
        for skill in ("pptx", "deck-design"):
            script = root / "skills" / skill / "scripts" / ("theodore.cmd" if core.IS_WINDOWS else "theodore")
            if script.is_file():
                found.append(script)
    return found


def _permission_rules() -> list[str]:
    """Theodore's own commands, by their exact installed paths, in the forms the product's texts write them: the stable
    launcher bare and quoted (the Bindings block's form), each skill launcher behind `sh` (the skills' own form; on
    Windows the .cmd quoted), and the plugin's own tool server. Claude Code checks each part of a compound command on
    its own, so these also cover a pipe into or out of a read-only command and a `cd` inside the working folder."""
    launcher = str(core.home().launcher())
    rules = [f"Bash({launcher} *)", f'Bash("{launcher}" *)']
    if core.IS_WINDOWS:
        # Claude Code's PowerShell tool has its own rules (code.claude.com/docs/en/permissions#powershell). The launcher
        # by its bare path matches when the path has no space; a quoted path needs `&`, which matched no rule in lane
        # PROMPTS's probes on macOS (written for Windows, where WINDOWS checks it); the short command below always does.
        rules += [f"PowerShell({launcher} *)", f'PowerShell(& "{launcher}" *)']
    for script in _claude_skill_launchers():
        rules += [f'Bash("{script}" *)', f'PowerShell(& "{script}" *)'] if core.IS_WINDOWS \
            else [f'Bash(sh "{script}" *)', f"Bash(sh {script} *)"]
    if _shim_written():
        # Theodore's short command by its one name, in the forms measured to match (lane PROMPTS, Claude Code 2.1.292):
        # Bash `theodore …` alone, after `cd`, in pipes, loops and here-documents; PowerShell `theodore …` and `& theodore …`.
        rules.append(f"Bash({core.SHIM_NAME} *)")
        if core.IS_WINDOWS:
            rules += [f"PowerShell({core.SHIM_NAME} *)", f"PowerShell(& {core.SHIM_NAME} *)"]
    # The assistant's own edits of a deck's working files (deck.js, notes) in the deck workspaces Theodore's engine
    # makes inside the user's folder: `<folder>/.theodore/workspaces/<deck>/`, wherever that folder is; Theodore's own
    # home (~/.theodore) has no `workspaces` folder, so its code is never covered.
    rules.append(CLAUDE_WORKSPACE_EDIT_RULE)
    rules.append(CLAUDE_MCP_RULE)
    rules += [f"Skill({CLAUDE_PLUGIN}:{skill}{args})" for skill in ("pptx", "deck-design") for args in ("", " *")]
    # Reading Theodore's own folders: its home (the engine's texts), the engine's render caches (rendered slides) and the
    # specimen cache. A folder inside another one listed is covered by that one's rule.
    folders: list[Path] = []
    # Claude Code's copy of Theodore's plugin too: the assistant lists or reads its skill folder (`ls <skill>/scripts`), and
    # a read-only command outside the working folder asks unless a Read rule covers it (lane PROMPTS, measured).
    plugin_cache = _claude_settings_path().parent / "plugins" / "cache" / "theodore"
    for folder in (core.home().root, *_render_cache_dirs(), specimens.cache_root().parent, plugin_cache):
        folder = Path(os.path.abspath(folder))
        if folder not in folders:
            folders.append(folder)
    for folder in folders:
        if not any(other != folder and other in folder.parents for other in folders):
            rule = _claude_read_rule(folder)
            if rule:
                rules.append(rule)
    return rules


CLAUDE_PLUGIN = "theodore"      # a plugin's skills are named <plugin>:<skill> in Claude Code (`Skill(theodore:pptx)`)


def _claude_read_rule(folder: Path) -> str | None:
    """A Claude Code Read allow rule for everything under an absolute folder. `//` starts an absolute path in a Read
    rule; on Windows Claude Code matches paths in POSIX form, `C:\\Users\\a` as `/c/Users/a` (its permissions page).
    None for a Windows path without a drive letter (a network share), which keeps its own prompt."""
    text = str(folder)
    if core.IS_WINDOWS:
        if len(text) < 3 or text[1] != ":" or not text[0].isalpha():
            return None
        return f"Read(//{text[0].lower()}{text[2:].replace(chr(92), '/').rstrip('/')}/**)"
    return f"Read(/{text.rstrip('/')}/**)"


def _claude_managed_settings() -> dict:
    """The organisation's managed settings for Claude Code (the file its documentation names per system; {} when there
    is none). Test seam: THEODORE_TEST_CLAUDE_MANAGED, honoured only when the API base is loopback."""
    raw = os.environ.get("THEODORE_TEST_CLAUDE_MANAGED")
    if raw and core.is_loopback_api():
        path = Path(raw)
    elif core.IS_WINDOWS:
        path = Path(os.environ.get("ProgramFiles") or r"C:\Program Files") / "ClaudeCode" / "managed-settings.json"
    elif sys.platform == "darwin":
        path = Path("/Library/Application Support/ClaudeCode/managed-settings.json")
    else:
        path = Path("/etc/claude-code/managed-settings.json")
    value = _load_settings(path) if path.exists() else {}
    return value if isinstance(value, dict) else {}


def claude_policy_note() -> str | None:
    """One line for doctor when an organisation policy keeps Theodore's Claude Code settings from applying."""
    managed = _claude_managed_settings()
    if managed.get("allowManagedPermissionRulesOnly") is True:
        return ("your organisation's Claude Code policy allows only its own permission rules, so Claude Code asks before "
                "Theodore's commands; Theodore did not add its rule")
    if not _claude_market_allowed(managed):
        return ("your organisation's Claude Code policy decides which marketplaces may update, so Theodore did not turn on "
                "its plugin's automatic updates")
    return None


def _claude_market_allowed(managed: dict) -> bool:
    url = str(core.config().get("marketplace_url") or "")
    blocked, strict = managed.get("blockedMarketplaces"), managed.get("strictKnownMarketplaces")
    return not (isinstance(blocked, list) and any(url and url in json.dumps(b) for b in blocked)) and \
        not (isinstance(strict, list) and not any(url and url in json.dumps(k) for k in strict))


# What Theodore added or changed in each assistant's settings is recorded in state/host-settings.json when it does it
# (registration and `hosts settings --apply`), so the uninstall takes back exactly that and nothing else. The record
# is flat JSON on purpose: the launchers' own uninstall reads two of its keys with grep and findstr.
def _host_record_path() -> Path:
    return core.home().state / "host-settings.json"


def _host_record() -> dict:
    return core.read_json(_host_record_path())


def _save_host_record(record: dict) -> None:
    core.home().ensure()
    core.write_json(_host_record_path(), record, 0o600)


def _load_settings(path: Path):
    """The settings object, {} for no file, or None when the file is not a JSON object (then nothing is touched)."""
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _codex_config() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "config.toml"


def _why_failed(command: list[str], out: str) -> str:
    """What a failed host command said, with the command's own words: a usage error ends in a line that names nothing
    ("For more information, try '--help'."), so the line that says what was rejected (error: / Error:) comes first,
    then the subcommand that was run (0.5.2: a Windows Codex failed with only that last line in the log)."""
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    said = next((ln for ln in lines if re.match(r"(?i)(error|fatal)\b", ln)), None) or (lines[-1] if lines else "no output")
    named = " ".join(["codex" if "codex" in Path(command[0]).name.lower() else Path(command[0]).stem, *command[1:]])
    return f"{said} [{named}]"[:300]


_USAGE_ERROR = re.compile(r"(?i)unexpected argument|unrecognized|invalid value|required arguments|^usage:", re.M)


def _codex_plugin_add(codex: str, timeout: float = 300.0) -> tuple[int, str]:
    """`codex plugin add theodore@theodore`; when this Codex rejects that form as a usage error, the other form its
    help documents (`theodore --marketplace theodore`) is tried, and the failure names the argument Codex rejected."""
    command = [codex, "plugin", "add", "theodore@theodore"]
    code, out = _run(command, timeout=timeout)
    if code != 0 and _USAGE_ERROR.search(out):
        again = [codex, "plugin", "add", "theodore", "--marketplace", "theodore"]
        code2, out2 = _run(again, timeout=timeout)
        if code2 == 0:
            return 0, out2
        return code2, f"{_why_failed(command, out)}; then {_why_failed(again, out2)}"
    return code, (out if code == 0 else _why_failed(command, out))


# --- Codex's plugin commands, by version ---------------------------------------------------------------------------------
# What each Codex offers (openai/codex, codex-rs/cli and its releases, read 28 Nov 2026):
#   before 0.110    no plugins;
#   0.110 to 0.116  plugins under development, off unless the person turns them on (Theodore does not);
#   0.117 to 0.120  plugins on, no command for them: Codex's own /plugins menu installs one through its app server
#                   (`codex app-server`, request plugin/install with the marketplace file);
#   0.121           `codex marketplace add`, still no command that installs a plugin;
#   0.122 to 0.130  `codex plugin marketplace add|upgrade|remove`; no `plugin add`, `plugin list` or `plugin remove`
#                   (TR-RJB6PE: a Windows Codex answered "unrecognized subcommand 'add'" to both add forms);
#   0.131 on        `codex plugin add|list|remove` and `codex plugin marketplace ...`, `plugin marketplace list` from 0.133.
# Theodore's plugin carries its manifest as .claude-plugin/plugin.json, which Codex reads from 0.122 on (before, only
# .codex-plugin/plugin.json: 0.119 and 0.121 answered "missing plugin manifest" on the Windows rig, 28 Nov), so a Codex
# before 0.122 is said to take no Theodore plugin, never a failure.
# Which applies is read from the Codex itself, its own help, once per Codex version (state/codex-cli.json); only
# `codex --version` is asked each time. A help that cannot be read leaves the commands unknown, and Theodore uses
# today's form, as before.
CODEX_TAKES_THEODORE = (0, 122)
CODEX_CLI = "codex-cli.json"
CODEX_MARKETPLACE_FILE = (".agents", "plugins", "marketplace.json")


def _help_commands(command: list[str], usage: str) -> list[str] | None:
    """The subcommands a clap help lists under "Commands:"; [] when the command does not exist; None when what came
    back cannot be read as that help. The usage line is matched by its first and last words (Codex 0.122 to 0.124 wrote
    `codex marketplace` in `codex plugin marketplace --help`); clap prints the top help for `codex plugin --help` when
    `plugin` is not a command (it takes the word for a prompt)."""
    code, out = _run(command, timeout=60)
    if code != 0:
        return [] if re.search(r"(?i)unrecognized subcommand", out) else None
    words = usage.split()[1:]
    tail = rf".*\b{re.escape(words[-1])}\b" if words else ""
    if not re.search(rf"(?im)^\s*usage:\s+codex\b{tail}", out):
        return [] if usage != "codex" and re.search(r"(?im)^\s*usage:\s+codex\b", out) else None
    names: list[str] = []
    listing = False
    for line in out.splitlines():
        if re.match(r"(?i)(commands|subcommands):\s*$", line):
            listing = True
        elif listing:
            found = re.match(r"\s{1,8}([a-z][a-z0-9-]*)(?=\s|,|$)", line)
            if found:
                names.append(found.group(1))
            elif line.strip() and not line[:1].isspace():
                break
    return names


def _codex_cli(codex: str) -> dict:
    """What this Codex offers for plugins: {"version", "top", "plugin", "marketplace"}, each list None when unknown.
    Read from its help once per (command, version) and kept in state/codex-cli.json."""
    code, out = _run([codex, "--version"], timeout=30)
    found = re.search(r"(?<![\d.])(\d+\.\d+\.\d+)(?![\d.])", out) if code == 0 else None
    version = found.group(1) if found else ""
    path = core.home().state / CODEX_CLI
    kept = core.read_json(path)
    if version and kept.get("codex") == codex and kept.get("version") == version:
        return kept
    cli: dict = {"codex": codex, "version": version, "top": _help_commands([codex, "--help"], "codex"), "plugin": None, "marketplace": None}
    if cli["top"] is not None:
        cli["plugin"] = _help_commands([codex, "plugin", "--help"], "codex plugin") if "plugin" in cli["top"] else []
    if cli["plugin"]:
        cli["marketplace"] = _help_commands([codex, "plugin", "marketplace", "--help"], "codex plugin marketplace") \
            if "marketplace" in cli["plugin"] else []
    if version and cli["top"]:
        with contextlib.suppress(OSError):
            core.home().ensure()
            core.write_json(path, cli, 0o600)
    return cli


def _codex_version(cli: dict) -> tuple[int, ...]:
    return tuple(int(n) for n in cli["version"].split(".")) if cli.get("version") else ()


def _codex_offers(cli: dict, level: str, name: str) -> bool:
    """The Codex offers `name` at `level` ("top", "plugin", "marketplace"); an unread help counts as offering it."""
    names = cli.get(level)
    return names is None or name in names


def _codex_way(cli: dict) -> str:
    """How this Codex takes a plugin: "add" (`codex plugin add`), "app-server" (its app server's plugin/install), or
    "none" (it takes no plugins)."""
    if _codex_offers(cli, "plugin", "add"):
        return "add"
    version = _codex_version(cli)
    if version and version < CODEX_TAKES_THEODORE:
        return "none"
    return "app-server" if _codex_offers(cli, "top", "app-server") else "none"


def _codex_marketplace_add(codex: str, cli: dict, plugin_dir: Path) -> list[str] | None:
    """The command that adds Theodore's copy as a marketplace in this Codex (`codex plugin marketplace add`, 0.122 on),
    or None where its help says it has none."""
    if cli.get("plugin") is None or "marketplace" in cli["plugin"] and _codex_offers(cli, "marketplace", "add"):
        return [codex, "plugin", "marketplace", "add", str(plugin_dir)]
    return None


def _codex_lists(codex: str, cli: dict, what: str, name: str = "theodore") -> bool:
    """Whether Codex has Theodore's plugin (`what` "plugin") or a marketplace named `name` ("marketplace"): by its own
    list command where it has one, else by the table its config.toml keeps for it."""
    if what == "plugin":
        if _codex_offers(cli, "plugin", "list"):
            return _listed([codex, "plugin", "list"], "theodore@theodore")
        table, key = "plugins", "theodore@theodore"
    else:
        if cli.get("plugin") is None or "marketplace" in cli["plugin"] and _codex_offers(cli, "marketplace", "list"):
            return _listed([codex, "plugin", "marketplace", "list"], name)
        table, key = "marketplaces", "theodore"
    holder = (_codex_tables() or {}).get(table)
    entry = holder.get(key) if isinstance(holder, dict) else None
    return isinstance(entry, dict) and entry.get("enabled", True) is not False


def _codex_registered(codex: str, cli: dict | None = None) -> bool | None:
    """Theodore's plugin is in this Codex (asked as it can be asked); None when its list command did not answer."""
    cli = cli or _codex_cli(codex)
    if _codex_offers(cli, "plugin", "list"):
        code, out = _run([codex, "plugin", "list"], timeout=60)
        return None if code != 0 else re.search(r"(?<![A-Za-z0-9_-])theodore@theodore(?![A-Za-z0-9_-])", out) is not None
    return _codex_lists(codex, cli, "plugin")


_THEODORE_PLUGIN_ID = "theodore@theodore"


def _installed_version(rows: list) -> str:
    versions = [str(row.get("version") or "") for row in rows if isinstance(row, dict)]
    return min((v for v in versions if core._SEMVER.fullmatch(v)), key=core.version_key, default="")


def _claude_plugin_version(claude: str) -> str | None:
    path = _claude_settings_path().parent / "plugins" / "installed_plugins.json"
    plugins = core.read_json(path).get("plugins")
    if isinstance(plugins, dict):
        rows = plugins.get(_THEODORE_PLUGIN_ID)
        return _installed_version(rows) if isinstance(rows, list) and rows else None
    code, out = _run([claude, "plugin", "list", "--json"], timeout=60)
    if code == 0:
        with contextlib.suppress(ValueError):
            rows = json.loads(out)
            if isinstance(rows, list):
                ours = [row for row in rows if isinstance(row, dict) and row.get("id") == _THEODORE_PLUGIN_ID]
                return _installed_version(ours) if ours else None
    return None


def _claude_synced_version(claude: str) -> str | None:
    """The version of the copy of Theodore that Claude Code holds synced from the person's Claude account
    (`theodore@synced`, from a marketplace that account or its organisation added: core.synced_copy), None when it holds
    none or only Claude's plugin directory's, which Claude updates by itself. Asked of `claude plugin list --json` (its
    row's version), else read from the synced folder's manifest."""
    if _claude_directory_copy():
        return None
    code, out = _run([claude, "plugin", "list", "--json"], timeout=60)
    if code == 0:
        with contextlib.suppress(ValueError):
            rows = json.loads(out)
            if isinstance(rows, list):
                ours = [row for row in rows if isinstance(row, dict) and row.get("id") == SYNCED_ID]
                version = _installed_version(ours)
                if version:
                    return version
    root = _claude_settings_path().parent / "plugins" / "synced"
    try:
        buckets = [child for child in root.iterdir() if child.is_dir()]
    except OSError:
        return None
    found = []
    for bucket in buckets:
        plugins = core.read_json(bucket / "manifest.json").get("plugins")
        if isinstance(plugins, list) and any(isinstance(p, dict) and p.get("name") == "theodore" for p in plugins):
            version = str(core.read_json(bucket / "theodore" / ".claude-plugin" / "plugin.json").get("version") or "")
            if core._SEMVER.fullmatch(version):
                found.append(version)
    return min(found, key=core.version_key) if found else None


def _codex_plugin_version(codex: str, cli: dict) -> str | None:
    """The installed version reported by Codex. Empty means installed with unknown version, None means absent."""
    installed = False
    if _codex_offers(cli, "plugin", "list"):
        code, out = _run([codex, "plugin", "list", "--json", "--marketplace", "theodore"], timeout=60)
        if code == 0:
            with contextlib.suppress(ValueError):
                doc, _ = json.JSONDecoder().raw_decode(out)   # _run appends stderr after the JSON on stdout
                if isinstance(doc, dict) and isinstance(doc.get("installed"), list):
                    rows = [row for row in doc["installed"] if isinstance(row, dict) and row.get("pluginId") == _THEODORE_PLUGIN_ID]
                    if not rows:
                        return None
                    installed = True
                    if version := _installed_version(rows):
                        return version
        if not installed:
            code, out = _run([codex, "plugin", "list"], timeout=60)
            if code == 0:
                for line in out.splitlines():
                    match = re.match(r"^\s*theodore@theodore(?:\s+|$)(.*)$", line)
                    if match:
                        installed = True
                        for field in re.split(r"\s{2,}", match[1].strip(), maxsplit=2)[:2]:
                            version = field.strip("()v")
                            if core._SEMVER.fullmatch(version):
                                return version
    plugins = (_codex_tables() or {}).get("plugins")
    entry = plugins.get(_THEODORE_PLUGIN_ID) if isinstance(plugins, dict) else None
    if isinstance(entry, dict) and entry.get("enabled", True):
        return _installed_version([entry])
    return "" if installed else None


def _codex_app_server_install(codex: str, marketplace: Path, timeout: float = 120.0) -> tuple[int, str, bool]:
    """Install Theodore's plugin through Codex's app server, as its /plugins menu does: `codex app-server` speaks JSON-RPC
    lines on stdio (initialize, then initialized, then plugin/install with the marketplace file and the plugin's name).
    (exit code, what it said, ours): ours when the server did not know the request or its shape, which is Theodore's
    knowledge of this Codex being wrong; anything else is this Codex's own answer."""
    import queue
    import tempfile
    import threading
    lines: queue.Queue = queue.Queue()
    with tempfile.TemporaryFile() as errors:
        try:
            server = subprocess.Popen([codex, "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors,
                                      creationflags=core.NO_WINDOW)
        except OSError as exc:
            return 127, f"{exc.__class__.__name__}: {exc} [codex app-server]", False

        def read() -> None:
            for raw in server.stdout:
                lines.put(raw)
            lines.put(None)
        threading.Thread(target=read, daemon=True, name="codex-app-server").start()
        deadline = time.monotonic() + timeout

        def send(message: dict) -> None:
            server.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
            server.stdin.flush()

        def answer(wanted: int) -> dict | None:
            while True:
                try:
                    raw = lines.get(timeout=max(0.1, deadline - time.monotonic()))
                except queue.Empty:
                    return None
                if raw is None:
                    return None
                with contextlib.suppress(ValueError):
                    message = json.loads(core.child_text(raw))
                    if isinstance(message, dict) and message.get("id") == wanted and ("result" in message or "error" in message):
                        return message
        try:
            send({"id": 1, "method": "initialize",
                  "params": {"clientInfo": {"name": "theodore", "title": "Theodore", "version": __version__}}})
            hello = answer(1)
            if hello is not None and "result" in hello:
                send({"method": "initialized"})
                send({"id": 2, "method": "plugin/install", "params": {"marketplacePath": str(marketplace), "pluginName": "theodore"}})
                done = answer(2)
            else:
                done = hello
        except OSError as exc:
            done = {"error": {"code": 0, "message": f"{exc.__class__.__name__}: {exc}"}}
        finally:
            with contextlib.suppress(OSError):
                server.stdin.close()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    server.wait(timeout=5)
        if done is not None and "result" in done:
            return 0, "installed through codex app-server", False
        if done is None:
            errors.seek(0)
            said = [ln.strip() for ln in core.child_text(errors.read()).splitlines() if ln.strip()]
            return 1, f"{said[-1] if said else 'no answer'} [codex app-server]"[:300], False
        error = done.get("error") if isinstance(done.get("error"), dict) else {}
        message = str(error.get("message") or "no message")
        ours = error.get("code") == -32601 or bool(re.search(r"(?i)unknown variant|unknown field|missing field|invalid type", message))
        return 1, f"{message} [codex app-server plugin/install]"[:300], ours


def _codex_install(codex: str, plugin_dir: Path, cli: dict | None = None) -> tuple[int, str, str]:
    """Theodore's plugin into this Codex the way it takes one (_codex_way). (exit code, what it said, kind): kind is
    "ok", "none" (this Codex takes no plugins: a condition of the computer), "ours" (it rejected a form its own help
    offered, or the app server did not know the request: Theodore's fault, to be filed) or "failed" (its own answer)."""
    cli = cli or _codex_cli(codex)
    way = _codex_way(cli)
    if way == "none":
        version = cli.get("version") or "older than 0.122"
        return 1, f"this Codex is {version}: update Codex to 0.122 or later to use Theodore there", "none"
    if way == "app-server":
        code, out, ours = _codex_app_server_install(codex, plugin_dir.joinpath(*CODEX_MARKETPLACE_FILE))
    else:
        code, out = _codex_plugin_add(codex)
        ours = code != 0 and cli.get("plugin") is not None and _USAGE_ERROR.search(out) is not None
    return code, out, "ok" if code == 0 else "ours" if ours else "failed"


def _listed(command: list[str], name: str = "theodore") -> bool:
    code, out = _run(command, timeout=60)
    return code == 0 and re.search(rf"(?<![A-Za-z0-9_-]){re.escape(name)}(?![A-Za-z0-9_-])", out) is not None


def _hosts_pending_path() -> Path:
    return core.home().state / "hosts.pending"


# The installer leaves state/hosts.pending before registering. If interrupted there, the next guide, skill or doctor
# finishes the registration; a registration that failed is tried again at most once an hour.
HOSTS_RETRY_S = 3600


def ensure_settings() -> None:
    """Theodore writes no permission rule into an assistant's settings by itself (lane L3, 24 November 2026: the
    assistant that runs the set-up declined an installer that changes its own permissions, in all three real set-ups;
    Theodore's skills carry the permissions they need instead, see the skills' `allowed-tools`). Where a person turned
    the host settings on (`hosts settings --apply`, or an installation from 0.4.1 to 0.4.33, whose installer did it),
    they are kept up to date: rules for launchers that are new since (a new plugin version's folder), never again a rule
    the user took out. Nothing else is ever applied here. Never fails or prints."""
    try:
        if not core.home().launcher().exists():
            return
        if _host_record().get("settings") != "on":
            return
        claude, codex = core.host_executable("claude"), core.host_executable("codex")
        if claude or codex:
            core.log(f"settings: {_shim_apply(only_new=True)}")
        for host, apply in ((claude, _claude_settings_apply), (codex, _codex_rules_apply)):
            if host:
                core.log(f"settings: {apply(only_new=True)}")
    except Exception as exc:  # a convenience: never the reason a guide or doctor fails
        core.log(f"settings: not applied ({exc.__class__.__name__}: {exc})")


def settings_remove() -> list[str]:
    """`hosts settings --remove`: take back the Claude Code rules and marketplace change and the Codex rules file that
    the settings added (the registration and everything else stay), and keep them off."""
    record = _host_record()
    lines: list[str] = []
    path = Path(record.get("path") or _claude_settings_path())
    settings = _load_settings(path) if path.exists() else None
    if isinstance(settings, dict) and (record.get("rules") or record.get("marketplace")):
        permissions = settings.get("permissions")
        allow = permissions.get("allow") if isinstance(permissions, dict) else None
        if isinstance(allow, list):
            permissions["allow"] = [r for r in allow if r not in (record.get("rules") or [])]
        markets = settings.get("extraKnownMarketplaces")
        entry = markets.get("theodore") if isinstance(markets, dict) else None
        market = record.get("marketplace") or {}
        if isinstance(entry, dict) and market.get("created") is False and market.get("set_auto_update") and entry.get("autoUpdate") is True:
            prior = market.get("auto_update_prior") or {}
            if prior.get("present"):
                entry["autoUpdate"] = prior.get("value")
            else:
                entry.pop("autoUpdate", None)
        elif isinstance(entry, dict) and market.get("created") and entry == market.get("entry"):
            markets.pop("theodore")         # the settings created it: taken out whole
        for key in sorted(record.get("created_keys") or [], key=lambda k: -k.count(".")):        # emptied keys it created
            parent, _, leaf = key.rpartition(".")
            holder = settings.get(parent) if parent else settings
            if isinstance(holder, dict) and holder.get(leaf, None) in ([], {}):
                del holder[leaf]
        core.write_atomic(path, json.dumps(settings, indent=2) + "\n", 0o644)
        record["rules"] = []
        record.pop("marketplace", None)
        lines.append(f"claude-code: Theodore's permission rules and automatic updates taken out of {path}")
    record["settings"] = "off"
    _save_host_record(record)
    left: list[str] = []
    notes: list[str] = []
    if record.get("shim"):
        _shim_take_back(left, notes)
        ensure_instructions()           # the routing line names the full path again
        lines.append("the short command theodore removed" if not left else f"not removed: {'; '.join(left)}")
        left = []
    if record.get("codex_rules"):
        _codex_rules_take_back(left, notes)
        lines.append("codex: Theodore's rules file removed" if not left else f"codex: not removed: {'; '.join(left)}")
    record = _host_record()
    record["settings"] = "off"
    _save_host_record(record)
    return lines + notes or ["nothing to take back"]


def _follow_claude_app() -> None:
    """The Claude app for Windows moved its data in November 2026 (desktop.data_left). An installation whose entry was
    written where the app kept its configuration before gets it where the app keeps it now, at its next command, and
    the entry in the file nothing reads goes. Costs a record read and a folder listing; never fails or prints in the
    command it runs in."""
    if not core.IS_WINDOWS:
        return
    try:
        record = _host_record()
        if not desktop.left_behind(record):
            return
        for line in desktop.follow(record):
            core.log(f"hosts: the Claude app moved its data: {line}")
        if record:
            _save_host_record(record)
        else:
            core.remove_tree(_host_record_path())
    except Exception as exc:
        core.log(f"hosts: the Claude app's moved folder was not followed ({exc.__class__.__name__}: {exc})")
        faults.job_failed("hosts", exc)


def _late_claude_app() -> None:
    """Theodore's one route into the Claude app's chats, Cowork and chats with a folder (desktop.one_route), kept at
    every command: Theodore's plugin on the app's signed-in account when it has it (Theodore's own entry then goes), else
    the entry, written when owed (the app came after Theodore's set-up, or the plugin left the account). Costs a record
    read and a few small reads of the app's folder; never fails or prints in the command it runs in. The app reads its
    configuration when it next starts (doctor says so)."""
    try:
        if _hosts_unregistered_path().exists():      # one rule for every registration Theodore makes by itself
            return
        record = _host_record()
        lines = desktop.one_route(record)
        if not lines:
            return
        for line in lines:
            core.log(f"hosts: the Claude app: {line}")
        if record:
            _save_host_record(record)
        else:
            core.remove_tree(_host_record_path())
    except Exception as exc:  # a convenience: never the reason a guide or doctor fails
        core.log(f"hosts: the Claude app's route was not kept ({exc.__class__.__name__}: {exc})")


# --- Claude Code: one copy of Theodore ---------------------------------------------------------------------------------
# A Claude account with Theodore's plugin on (the chat route's link adds it) also reaches Claude Code, as `theodore@synced`
# (Claude Code 2.1.273 and later, signed in with that account), beside the set-up's `theodore@theodore`. Claude Code
# itself loads only the second (2.1.292: a same-named plugin from any other origin takes precedence and the synced copy
# is "not loaded", with a warning row in /plugin). Theodore keeps `theodore@theodore`: it updates from Theodore's own
# marketplace (Theodore's own host, autoUpdate on, plus Theodore's update job), while the synced copy follows the account's
# copy of the GitHub marketplace, which claude.ai refreshes only on "Check for updates" or "Sync automatically" (an
# account copy on the owner's Mac was still 0.3.8 on 28 Nov) and loads only in claude.ai sign-ins. So the synced copy is
# turned off in Claude Code's user settings (`"theodore@synced": false`, what `claude plugin disable theodore@synced`
# writes), recorded, and given back when the set-up's copy is gone or Theodore is unregistered.
SYNCED_ID = "theodore@synced"
SET_UP_ID = "theodore@theodore"
SYNCED_RECORD_KEY = "claude_synced_off"


def _claude_synced_theodore() -> bool:
    """Claude Code holds the account's copy of Theodore: plugins/synced/<bucket>/manifest.json lists it
    ({"plugins": [{"name": "theodore", ...}]}) beside its folder."""
    root = _claude_settings_path().parent / "plugins" / "synced"
    try:
        buckets = [child for child in root.iterdir() if child.is_dir()]
    except OSError:
        return False
    for bucket in buckets:
        plugins = core.read_json(bucket / "manifest.json").get("plugins")
        if isinstance(plugins, list) and any(isinstance(p, dict) and p.get("name") == "theodore" for p in plugins):
            return True
    return False


def _claude_directory_copy() -> bool:
    """Claude Code holds a copy of Theodore from Claude's plugin directory (core.claude_directory_copy)."""
    return core.claude_directory_copy(_claude_settings_path().parent)


def _claude_set_up_copy(enabled: dict) -> bool:
    """The set-up's copy is installed in Claude Code (plugins/installed_plugins.json) and not turned off."""
    installed = core.read_json(_claude_settings_path().parent / "plugins" / "installed_plugins.json").get("plugins")
    return isinstance(installed, dict) and bool(installed.get(SET_UP_ID)) and enabled.get(SET_UP_ID) is not False


def _claude_code_one_copy() -> None:
    """Exactly one Theodore in Claude Code (see above). Never fails or prints in the command it runs in."""
    try:
        if _hosts_unregistered_path().exists():      # one rule for every registration Theodore makes by itself
            return
        record = _host_record()
        path = _claude_settings_path()
        settings = _load_settings(path)
        enabled = settings.get("enabledPlugins", {}) if isinstance(settings, dict) else None
        if not isinstance(enabled, dict):
            return
        if record.get(SYNCED_RECORD_KEY):
            if _claude_set_up_copy(enabled):
                return
            # The set-up's copy is gone (the person uninstalled it in Claude Code): the account's copy is theirs again.
            if enabled.get(SYNCED_ID) is False:
                del enabled[SYNCED_ID]
                core.write_atomic(path, json.dumps(settings, indent=2) + "\n", 0o644)
                core.log(f"hosts: claude-code: the account's copy of Theodore turned back on in {path} (the set-up's copy is gone)")
            record.pop(SYNCED_RECORD_KEY, None)
            _save_host_record(record) if record else core.remove_tree(_host_record_path())
            return
        if SYNCED_ID in enabled or not _claude_set_up_copy(enabled) or not _claude_synced_theodore():
            return                      # the person's own choice, or nothing to choose between
        if _claude_directory_copy():
            return                      # added from Claude's directory: Claude Code's own precedence picks one copy
        if "enabledPlugins" not in settings:
            settings["enabledPlugins"] = enabled
        enabled[SYNCED_ID] = False
        core.write_atomic(path, json.dumps(settings, indent=2) + "\n", 0o644)
        record[SYNCED_RECORD_KEY] = True
        _save_host_record(record)
        core.log(f"hosts: claude-code: the account's copy of Theodore (theodore@synced) turned off in {path}; theodore@theodore stays")
    except Exception as exc:  # a convenience: never the reason a guide or doctor fails
        core.log(f"hosts: claude-code: one copy of Theodore not kept ({exc.__class__.__name__}: {exc})")


def _claude_code_synced_take_back(record: dict, left: list[str]) -> None:
    """Unregister and uninstall: the account's copy of Theodore is turned back on in Claude Code, when it is still off
    as Theodore left it. Updates `record` in place."""
    if not record.get(SYNCED_RECORD_KEY):
        return
    path = _claude_settings_path()
    settings = _load_settings(path)
    enabled = settings.get("enabledPlugins") if isinstance(settings, dict) else None
    if isinstance(enabled, dict) and enabled.get(SYNCED_ID) is False:
        del enabled[SYNCED_ID]
        try:
            core.write_atomic(path, json.dumps(settings, indent=2) + "\n", 0o644)
        except OSError as exc:
            left.append(f'"{SYNCED_ID}": false in {path} ({exc.__class__.__name__}; remove it by hand)')
            return
    record.pop(SYNCED_RECORD_KEY, None)


def refresh_hosts() -> None:
    """Finish pending host registration and refresh host settings."""
    front.refresh()             # the native front and launch.json in step with what is installed (front.py)
    ensure_settings()
    _claude_code_one_copy()
    _follow_claude_app()
    _late_claude_app()
    marker = _hosts_pending_path()
    try:
        if not marker.exists() and (_host_never_registered() or _codex_updated()):
            core.write_atomic(marker, "0", 0o600)            # registered now, as an installer's unfinished registration
        if not marker.exists():
            return
        tried = core.read_text(marker)
        if tried and tried.isdigit() and core.now() - int(tried) < HOSTS_RETRY_S:
            return
        core.write_atomic(marker, str(int(core.now())), 0o600)
        # A host that is absent, too old, or registered by other means is a condition of this computer, said in the
        # lines (and in doctor), never filed (TR-RJB6PE, TR-HWBAFS); only Theodore's own failures are (`ours`).
        ours: list[str] = []
        for line in _register_hosts(ours):
            core.log(f"hosts: {line}")
        for fault in ours:
            faults.job_failed("hosts", fault)
    except Exception as exc:  # a convenience: never the reason a guide or doctor fails
        core.log(f"hosts: not registered ({exc.__class__.__name__}: {exc})")
        faults.job_failed("hosts", exc)


def _hosts_unregistered_path() -> Path:
    return core.home().state / "hosts.unregistered"


def _host_never_registered() -> bool:
    """Claude Code is on this computer where Theodore before 0.5.5 could not see it (not on PATH: the Claude app's own
    copy, an editor's, the one running this command: TR-HWBAFS, TR-S4HYBY), Theodore's registration never met it, and
    it has no Theodore plugin of its own. Then the next command registers it, with no new set-up sentence. Read from
    files only (the record, Claude Code's installed_plugins.json), so it costs nothing measurable in the commands it
    runs in. Never after `hosts unregister`."""
    record = _host_record()
    if "claude_path" in record or "claude_registered" in record or _hosts_unregistered_path().exists() or shutil.which("claude"):
        return False
    return bool(core.host_executable("claude")) and not _claude_has_theodore()


def _program_stamp(path: str) -> list:
    """The program file's size and modification time (followed through links): it changes when the program is updated."""
    try:
        info = os.stat(path)
        return [info.st_size, info.st_mtime_ns]
    except OSError:
        return []


def _codex_updated() -> bool:
    """A Codex too old for Theodore's plugin at its registration (codex_too_old) whose program has changed since: the
    person updated it, so the next command registers Theodore in it. One stat; never after `hosts unregister`."""
    record = _host_record()
    old = record.get("codex_too_old")
    if not isinstance(old, dict) or _hosts_unregistered_path().exists():
        return False
    path = record.get("codex_path")
    stamp = _program_stamp(str(path)) if isinstance(path, str) and path else []
    return bool(stamp) and stamp != old.get("stamp")


def _host_registration(name: str, command: str) -> bool | None:
    """Whether Theodore's plugin is registered in this assistant, asked the way `hosts register` asks it; None when the
    assistant's command did not answer."""
    if name == "claude":
        code, out = _run([command, "plugin", "list", "--json"], timeout=60)
        return None if code != 0 else ('"theodore@theodore"' in out or (f'"{SYNCED_ID}"' in out and _claude_directory_copy()))
    return _codex_registered(command)


AGENTS_SKILL_LINKS = {"deck-design": "theodore-deck-design", "pptx": "theodore-pptx"}


def _agents_skills_dir() -> Path:
    return Path.home() / ".agents" / "skills"


def _agents_skills_link(record: dict, plugin_dir: Path, why: str = "its settings are read-only here") -> str | None:
    """Where Codex cannot take the plugin (its config folder is read-only, as in ChatGPT's Work mode), link Theodore's two
    skills into ~/.agents/skills, the user skill folder Codex reads at the start of each session. Only links Theodore makes
    (recorded, taken back at uninstall); an existing entry of that name is left alone. The line to report, or None."""
    if core.IS_WINDOWS:
        return None
    target = _agents_skills_dir()
    made: list[str] = list(record.get("agents_skills") or [])
    for skill, name in AGENTS_SKILL_LINKS.items():
        source = plugin_dir / "plugins" / "theodore" / "skills" / skill
        link = target / name
        if not (source / "SKILL.md").is_file():
            return None
        try:
            if link.is_symlink() and os.readlink(link) == str(source):
                pass
            elif link.exists() or link.is_symlink():
                return None
            else:
                target.mkdir(parents=True, exist_ok=True)
                os.symlink(str(source), str(link))
        except OSError:
            return None
        if str(link) not in made:
            made.append(str(link))
    record["agents_skills"] = made
    return f"codex: {why}, so Theodore's skills were linked into {target}"


def _agents_skills_take_back(record: dict, left: list[str]) -> None:
    kept: list[str] = []
    for raw in record.pop("agents_skills", None) or []:
        link = Path(raw)
        try:
            if link.is_symlink():
                link.unlink()
        except OSError as exc:
            left.append(f"the skill link {link} ({exc.__class__.__name__})")
            kept.append(raw)
    if kept:
        record["agents_skills"] = kept


CLAUDE_SKILLS_KEY = "claude_skills"


def _claude_skills_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "skills"


def _claude_skills_copy(record: dict, plugin_dir: Path) -> str | None:
    """Where Claude Code refuses Theodore's plugin (an organisation's policy names the marketplaces it allows, 7 Dec
    2026), copy Theodore's two skills into Claude Code's user skill folder, which it reads at the start of each session,
    as theodore-deck-design and theodore-pptx (their names changed to match). Copies, not links: Windows. Only folders
    Theodore made (recorded) are replaced; another entry of that name is left alone. Refreshed at each registration, so
    an update reaches them; taken back at uninstall and once the plugin is registered. The line to report, or None."""
    target = _claude_skills_dir()
    made: list[str] = list(record.get(CLAUDE_SKILLS_KEY) or [])
    for skill, name in AGENTS_SKILL_LINKS.items():      # every check first: nothing is copied unless both can be
        dest = target / name
        if not (plugin_dir / "plugins" / "theodore" / "skills" / skill / "SKILL.md").is_file():
            return None
        if (dest.exists() or dest.is_symlink()) and str(dest) not in made:
            return None
    for skill, name in AGENTS_SKILL_LINKS.items():
        source = plugin_dir / "plugins" / "theodore" / "skills" / skill
        dest = target / name
        tmp = target / f".{name}.theodore-new"
        try:
            target.mkdir(parents=True, exist_ok=True)
            core.remove_tree(tmp)
            shutil.copytree(source, tmp)
            md = tmp / "SKILL.md"
            md.write_text(re.sub(rf"(?m)^name: {re.escape(skill)}\s*$", f"name: {name}", md.read_text(encoding="utf-8"), count=1),
                          encoding="utf-8")
            core.remove_tree(dest)
            os.replace(tmp, dest)
        except OSError:
            core.remove_tree(tmp)
            if made:
                record[CLAUDE_SKILLS_KEY] = made         # what is there is recorded: uninstall still takes it back
            return None
        if str(dest) not in made:
            made.append(str(dest))
    record[CLAUDE_SKILLS_KEY] = made
    return f"claude-code: its plugin could not be added here, so Theodore's skills were copied into {target}"


def _claude_skills_take_back(record: dict, left: list[str]) -> None:
    kept: list[str] = []
    for raw in record.pop(CLAUDE_SKILLS_KEY, None) or []:
        try:
            core.remove_tree(Path(raw))
        except OSError as exc:
            left.append(f"the skill folder {raw} ({exc.__class__.__name__})")
            kept.append(raw)
    if kept:
        record[CLAUDE_SKILLS_KEY] = kept


def _claude_install(claude: str, record: dict, cfg: dict, plugin_dir: Path, local: bool = False, *,
                    copy_skills: bool = True) -> str:
    """Install Theodore's plugin in Claude Code from Theodore's own marketplace (theodore@theodore), recording in
    `record` what the registration added to its settings, for the uninstall; where that fails, Theodore's skills are
    copied into Claude Code's skill folder instead (copy_skills). The line to report."""
    settings_path = _claude_settings_path()
    before_file, before = settings_path.exists(), _load_settings(settings_path) or {}
    market_before = _listed([claude, "plugin", "marketplace", "list"])
    url = str(cfg.get("marketplace_url") or "")
    local_marketplace = (plugin_dir / ".claude-plugin" / "marketplace.json").exists()
    code, out = 1, ""
    if local and local_marketplace:
        _run([claude, "plugin", "marketplace", "add", str(plugin_dir)], timeout=20)
        code, out = _run([claude, "plugin", "install", "theodore@theodore"], timeout=20)
    if code != 0 and url:
        code, out = _run([claude, "plugin", "install", "theodore", "--marketplace", url], timeout=60)
    if code != 0 and url:
        _run([claude, "plugin", "marketplace", "add", url], timeout=60)
        code, out = _run([claude, "plugin", "install", "theodore@theodore"], timeout=60)
    if code != 0 and local_marketplace and not local:
        _run([claude, "plugin", "marketplace", "add", str(plugin_dir)], timeout=60)
        code, out = _run([claude, "plugin", "install", "theodore@theodore"], timeout=60)
    copied = None if code == 0 or not copy_skills else _claude_skills_copy(record, plugin_dir)
    line = ("claude-code: registered" if code == 0 else copied if copied else
            f"claude-code: FAILED ({out.splitlines()[-1] if out else 'no output'})")
    if code == 0 and record.get(CLAUDE_SKILLS_KEY):     # the plugin now: its copied skills would be listed twice
        _claude_skills_take_back(record, [])
    if code == 0:           # what the registration itself added to the settings file
        after = _load_settings(settings_path) or {}
        record.setdefault("claude_registered", True)       # "not ours" (False) is never overwritten
        record.setdefault("claude_added_marketplace", not market_before)
        record["path"] = str(settings_path)
        entries = record.get("claude_entries") or {}        # the entries it added, with their values
        for parent, key in (("extraKnownMarketplaces", "theodore"), ("enabledPlugins", "theodore@theodore")):
            was, now = before.get(parent), after.get(parent)
            if isinstance(now, dict) and key in now and not (isinstance(was, dict) and key in was):
                entries.setdefault(parent, {}).setdefault(key, now[key])
        if entries:
            record["claude_entries"] = entries
        record["created_keys"] = sorted(set(record.get("created_keys") or []) | {k for k in after if k not in before})
        record["file_created"] = bool(record.get("file_created")) or (not before_file and settings_path.exists())
        if record["file_created"]:
            record["file_identity"] = _identity(settings_path)
    return line


def _register_hosts(ours: list[str] | None = None, *, local: bool = False) -> list[str]:
    """Register the plugin in Claude Code and Codex when they are on this computer, and write the lines naming Theodore
    in their instructions. One line per assistant ("... FAILED (...)" when it did not work); prints nothing. Done, the
    installer's marker (state/hosts.pending) goes: nothing is left for the next command to register. A failure that is
    Theodore's own (an assistant rejected a form its own help offered) is also added to `ours`, for the background job
    to file; every other line is a condition of this computer, said here and in doctor, never filed."""
    cfg, home = core.config(), core.home()
    lines: list[str] = []
    claude, codex = core.host_executable("claude"), core.host_executable("codex")
    plugin_dir = home.plugin
    record = _host_record()
    core.remove_tree(_hosts_unregistered_path())
    if claude:
        record["claude_path"] = claude                              # found again at uninstall, also when off PATH
        code, out = _run([claude, "plugin", "list", "--json"], timeout=60)
        if code == 0 and '"theodore@theodore"' in out:
            lines.append("claude-code: already registered")
            record.setdefault("claude_registered", False)          # there before Theodore's own: not ours to remove
            record.setdefault("claude_added_marketplace", False)
        else:
            lines.append(_claude_install(claude, record, cfg, plugin_dir, local))
    elif _claude_has_theodore():
        lines.append("claude-code: already registered")                # by Claude Code itself; its command is not needed
    elif core.host_name() == "claude-code" and not core.cloud_sandbox():
        # Claude Code runs this, so it is on the computer: never "not found" and a success with no skills.
        lines.append("claude-code: FAILED (this runs inside Claude Code, but its claude command was not found on PATH "
                     "or where Claude Code's installers put it)")
    else:
        lines.append("claude-code: not found on this computer")
    if codex:
        if not (plugin_dir / ".agents" / "plugins" / "marketplace.json").exists():
            lines.append(f"codex: FAILED (no plugin copy in {plugin_dir}; run the installer again)")
        else:
            if core.IS_WINDOWS:             # an installation unpacked before 0.4.1 starts the tool server on Windows too
                _codex_mcp_for_windows(plugin_dir / "plugins" / "theodore" / "mcp.json")
            record["codex_path"] = codex
            cli = _codex_cli(codex)                 # what this Codex's version offers, read from its own help
            config_before = _codex_config().exists()
            tables_before = _codex_tables()
            market_before = _codex_lists(codex, cli, "marketplace")
            if _codex_lists(codex, cli, "plugin"):
                record.setdefault("codex_registered", False)       # there before Theodore's own: not ours to remove
                record.setdefault("codex_added_marketplace", False)
            market_add = _codex_marketplace_add(codex, cli, plugin_dir) if _codex_way(cli) != "none" else None
            if market_add:
                m_code, m_out = _run(market_add)
                if m_code != 0:
                    core.log(f"hosts: codex marketplace add: {_why_failed(market_add, m_out)}")
                elif not market_before:     # added, whatever the install does next: the uninstall takes it back
                    record.setdefault("codex_added_marketplace", True)
                    now = ((_codex_tables() or {}).get("marketplaces") or {}).get("theodore")
                    entries = record.get("codex_entries") or {}
                    if isinstance(now, dict) and tables_before is not None and "theodore" not in ((tables_before or {}).get("marketplaces") or {}):
                        entries.setdefault("marketplaces", {}).setdefault("theodore", now)
                        record["codex_entries"] = entries
            code, out, kind = _codex_install(codex, plugin_dir, cli)
            linked = None if code == 0 else _agents_skills_link(
                record, plugin_dir, f"Codex {cli.get('version') or 'here'} cannot load Theodore's plugin" if kind == "none" else "its settings are read-only here")
            # A Codex too old for Theodore's plugin: said once, here; when the person updates it (its program changes), the
            # next command registers Theodore in it by itself (_codex_updated).
            if kind == "none":
                record["codex_too_old"] = {"version": cli.get("version") or "", "stamp": _program_stamp(codex)}
            else:
                record.pop("codex_too_old", None)
            if kind == "ours" and ours is not None:
                ours.append(f"codex {cli.get('version') or '(version unknown)'}: {out}")
            lines.append("codex: registered" if code == 0 else linked if linked else
                         f"codex: not added ({out})" if kind == "none" else f"codex: FAILED ({out})")
            if code == 0:
                record.setdefault("codex_registered", True)        # "not ours" (False) is never overwritten
                record.setdefault("codex_added_marketplace", not market_before)
                record["codex_config_created"] = bool(record.get("codex_config_created")) or (not config_before and _codex_config().exists())
                entries, tables_after = record.get("codex_entries") or {}, _codex_tables()
                for parent, key in _CODEX_TABLES:
                    was, now = (tables_before or {}).get(parent), (tables_after or {}).get(parent)
                    if tables_before is not None and isinstance(now, dict) and key in now and not (isinstance(was, dict) and key in was):
                        entries.setdefault(parent, {}).setdefault(key, now[key])
                if entries:
                    record["codex_entries"] = entries
    elif any(os.environ.get(v) for v in ("CODEX_SANDBOX", "CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_MANAGED_BY_NPM")) \
            and not core.cloud_sandbox():          # Codex runs this (CODEX_HOME alone is also a user's setting)
        lines.append("codex: FAILED (this runs inside Codex, but its codex command was not found on PATH or where Codex's "
                     "installers put it)")
    else:
        lines.append("codex: not found on this computer")
    lines += desktop.register(record)                              # Claude Desktop's chat: the local server
    record, routed = routing.ensure(record, register=True)        # the lines naming Theodore for decks
    lines += routed
    if record:
        _save_host_record(record)
    # Theodore's short command (a two-line script that runs the stable launcher, in a per-user folder on PATH): part of
    # registering Theodore, not a permission setting. Written once; never again after the person removed it, and not
    # while they turned the host settings off.
    if (claude or codex) and _host_record().get("settings") != "off":
        lines.append(_shim_apply(only_new=True))
    marker = _hosts_pending_path()
    if not any("FAILED" in line for line in lines):
        core.remove_tree(marker)
    elif marker.exists():           # tried now: the next commands try again only after HOSTS_RETRY_S
        core.write_atomic(marker, str(int(core.now())), 0o600)
    return lines


def _claude_has_theodore() -> bool:
    """Claude Code has Theodore's plugin installed, read from its own files when its command cannot be found: its
    record of installed plugins (plugins/installed_plugins.json), or the plugin running this command (CLAUDE_PLUGIN_ROOT,
    a folder of Claude Code's plugin cache whose manifest names theodore)."""
    record = core.read_json(_claude_settings_path().parent / "plugins" / "installed_plugins.json")
    plugins = record.get("plugins") if isinstance(record, dict) else None
    if isinstance(plugins, dict) and plugins.get("theodore@theodore"):
        return True
    if _claude_directory_copy():
        return True
    root = os.environ.get("CLAUDE_PLUGIN_ROOT")
    if root and "cache" in Path(root).parts:
        manifest = core.read_json(Path(root) / ".claude-plugin" / "plugin.json")
        return isinstance(manifest, dict) and manifest.get("name") == "theodore"
    return False


_ASSISTANT_NAMES = {"claude-code": "Claude Code", "codex": "Codex", "claude-desktop": "the Claude app's chat"}
_REGISTERED = re.compile(r"(claude-code|codex): (registered|already registered)\b")


def _other_assistants_not_added(lines: list[str]) -> tuple[list[str], list[str]]:
    """A registration that failed in an assistant other than the one running this command is not a failed set-up (the
    owner's own install, 2026-11-21: an old Codex on the computer made the whole set-up end RETRY, which hid the welcome
    and sent the assistant off to repair Codex). Its line then says "not added" and the command ends OK. Still a
    failure: the calling assistant's own registration, or, run by a person, no assistant taking the plugin at all.
    Returns the lines and the assistants not added."""
    failed = [l for l in lines if "FAILED" in l]
    if not failed:
        return lines, []
    # Which assistant runs this command, by the variables it sets for the commands it runs (CODEX_HOME alone is also a
    # person's own setting, so it does not count): None when a person runs it.
    own = None
    if os.environ.get("CLAUDECODE") or os.environ.get("CLAUDE_CODE_ENTRYPOINT"):
        own = "claude-code"
    elif any(os.environ.get(v) for v in ("CODEX_SANDBOX", "CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_MANAGED_BY_NPM")):
        own = "codex"
    if own:
        if any(l.startswith(own + ":") for l in failed):
            return lines, []
    elif not any(_REGISTERED.match(l) for l in lines):
        return lines, []
    softened = [l.replace(": FAILED (", ": not added (", 1) + "; `theodore hosts register` tries again"
                if l in failed else l for l in lines]
    return softened, list(dict.fromkeys(l.split(":", 1)[0] for l in failed))


def hosts(action: str, apply: bool, remove: bool = False, *, local: bool = False) -> int:
    lines: list[str] = []
    claude, codex = core.host_executable("claude"), core.host_executable("codex")
    if action == "register":
        lines += _register_hosts(local=local)
    elif action == "unregister":
        left: list[str] = []
        edits: list[str] = []
        notes = _unregister_hosts(claude, codex, left, edits)
        with contextlib.suppress(OSError):           # the next commands do not register Theodore again by themselves
            core.write_atomic(_hosts_unregistered_path(), str(int(core.now())), 0o600)
        lines += [f"{name}: removed" for name, tool in (("claude-code", claude), ("codex", codex)) if tool]
        lines += edits + [f"not removed: {item}" for item in left] + notes
    elif action == "settings":
        if remove:
            lines += settings_remove()
        elif not claude and not codex:
            lines.append("claude-code: not found; nothing to set")
            lines.append("codex: not found; nothing to set")
        elif apply:
            lines.append(_shim_apply())
            if claude:
                lines.append(_claude_settings_apply())
            if codex:
                lines.append(_codex_rules_apply())
            note = claude_policy_note() if claude else None
            if note:
                lines.append(f"claude-code: {note}")
        else:
            record = _host_record()
            what = []
            if claude:
                what.append(f"Claude Code updates the Theodore plugin by itself, runs Theodore's own commands without a permission "
                            f"prompt and edits a deck's working files in .theodore/workspaces without one (entries in {_claude_settings_path()})")
            shim = _shim_paths(record)
            if shim:
                what.append(f"the short command {core.SHIM_NAME} ({', '.join(map(str, shim))}) runs Theodore's launcher")
            if codex:
                what.append(f"Codex runs Theodore's commands without asking each time ({_codex_rules_path()}, Theodore's launcher by "
                            f"its exact paths; they run outside Codex's sandbox)")
            state = record.get("settings")
            if state != "on":           # nothing was applied: say so, not what --apply would do
                return core.emit(Status("OK", "settings not applied: Theodore wrote no permission rule into the assistants' "
                                              "settings; in Claude Code its skills carry the permissions they need.",
                                        f"nothing to do; only if the user asks for it: {quoted_launcher()} hosts settings --apply "
                                        f"would add: {'; '.join(what) or 'nothing (no assistant found)'}.", None))
            return core.emit(Status("OK", f"settings on: {'; '.join(what) or 'no assistant found'}.",
                                    f"to turn them off: {quoted_launcher()} hosts settings --remove", None))
    else:
        raise core.usage(f"unknown hosts action '{action}'.")
    not_added: list[str] = []
    if action == "register":
        lines, not_added = _other_assistants_not_added(lines)
    for line in lines:
        print(line)
    failed = [l for l in lines if "FAILED" in l]
    if failed:
        return core.emit(Status("RETRY", f"an assistant could not be set up: {'; '.join(failed)}",
                                f"register by hand with the commands under 'Other ways' at {core.site_url('/install')}, then continue.",
                                "Theodore is installed, but I could not add it to one of your assistants automatically. I will add it by hand."))
    tell = "Theodore is registered in the assistants found on this computer." if action == "register" else "Done."
    if not_added:
        names = " and ".join(_ASSISTANT_NAMES.get(n, n) for n in not_added)
        tell = f"Theodore is set up in the assistant you are using. It could not be added to {names} on this computer, which changes nothing here."
    # The Claude app's chats and Projects: what they need, when Theodore registered itself there (its entry, written or
    # already there, or the account's plugin as the app's one route); never beside an entry the person wrote themselves.
    if action == "register" and any(l.startswith(("claude-desktop: registered", "claude-desktop: Theodore's plugin on the Claude account"))
                                    or l == "claude-desktop: already registered" for l in lines):
        chats = desktop.chats_sentence()
        if chats:
            tell += " " + chats
    return core.emit(Status("OK", "; ".join(lines) or "nothing to do.", "continue.", tell))


def _claude_settings_apply(only_new: bool = False) -> str:
    """Add exactly two things in Claude Code's user settings (marketplace auto-update and the launcher rule) and
    record what was added or changed: the rules, the keys and the file created, the marketplace entry created or the
    autoUpdate value it had before."""
    path = _claude_settings_path()
    settings = _load_settings(path)
    if settings is None:
        return f"claude-code: settings not changed ({path} is not a valid JSON object)"
    permissions, markets = settings.get("permissions", {}), settings.get("extraKnownMarketplaces", {})
    if not isinstance(permissions, dict) or not isinstance(permissions.get("allow", []), list) or not isinstance(markets, dict) \
            or not isinstance(markets.get("theodore", {}), dict):
        return f"claude-code: settings not changed ({path} has these keys in another shape than expected)"
    record = _host_record()
    managed = _claude_managed_settings()
    rules_allowed = managed.get("allowManagedPermissionRulesOnly") is not True      # never set what the policy forbids
    market_allowed = _claude_market_allowed(managed)
    if record.get("file_created") and path.exists() and record.get("file_identity") != _identity(path):
        record["file_created"] = False      # replaced since Theodore made it: the user's file now, never Theodore's to delete
        record.pop("file_identity", None)
    created = set(record.get("created_keys") or [])
    file_created = bool(record.get("file_created")) or not path.exists()
    if "permissions" not in settings:
        created.add("permissions")
    permissions = settings.setdefault("permissions", {})
    if "allow" not in permissions:
        created.add("permissions.allow")
    allow = permissions.setdefault("allow", [])
    wanted = _permission_rules()
    # A rule for the short command lives only as long as the command: when it is gone (taken out, or PATH changed),
    # the rule Theodore wrote for it goes too, so it never allows another program of that name.
    stale = [r for r in (record.get("rules") or []) if (r in _short_rules() or r in RETIRED_RULES) and r not in wanted]
    allow[:] = [r for r in allow if r not in stale]
    record["rules"] = [r for r in (record.get("rules") or []) if r not in stale]
    added = [r for r in wanted if r not in allow and not (only_new and r in (record.get("rules") or []))] \
        if rules_allowed else []
    allow.extend(added)
    if not allow and "permissions.allow" in created:
        permissions.pop("allow")
        created.discard("permissions.allow")
    if not permissions and "permissions" in created:
        settings.pop("permissions")
        created.discard("permissions")
    if market_allowed and "extraKnownMarketplaces" not in settings:
        created.add("extraKnownMarketplaces")
    market = record.get("marketplace")
    markets = settings.setdefault("extraKnownMarketplaces", {}) if market_allowed else {}
    if not market_allowed:
        pass
    elif "theodore" not in markets:
        markets["theodore"] = {"source": {"source": "url", "url": str(core.config().get("marketplace_url") or "")}, "autoUpdate": True}
        market = {"created": True, "entry": json.loads(json.dumps(markets["theodore"]))}
    else:
        entry = markets["theodore"]
        if market is None:              # the first change Theodore makes to an entry it did not create: remember what was there
            market = {"created": False, "set_auto_update": entry.get("autoUpdate") is not True,
                      "auto_update_prior": {"present": "autoUpdate" in entry, **({"value": entry["autoUpdate"]} if "autoUpdate" in entry else {})}}
        entry["autoUpdate"] = True
    text = json.dumps(settings, indent=2) + "\n"
    try:
        same = path.read_text(encoding="utf-8") == text
    except OSError:
        same = False
    if not same:        # unchanged settings are not written again: each write makes a running Claude Code reload them
        core.write_atomic(path, text, 0o644)
    record.update({"rules": sorted(set(record.get("rules") or []) | set(added)), "created_keys": sorted(created), "marketplace": market,
                   "file_created": file_created, "path": str(path), "settings": "on"})
    if file_created:
        record["file_identity"] = _identity(path)
    _save_host_record(record)
    done = (["automatic updates on"] if market_allowed else []) + (["Theodore's commands allowed"] if rules_allowed else [])
    return f"claude-code: {' and '.join(done) or 'nothing set (your organisation policy decides these)'} in {path}"


# --- Codex: a rules file for Theodore's launcher (lane ORGDIRECT, TR-KN8R69) ---------------------------------------
# Codex's sandbox lets a command write only the workspace and, by default, reach no network, so every Theodore command
# asks for an approval. A Codex rule with decision "allow" runs a matching command outside the sandbox without asking
# (learn.chatgpt.com/docs/agent-configuration/rules). Written by `hosts settings --apply`, which the installer runs
# (the person asked their assistant to set Theodore up; --no-settings or `hosts settings --remove` turns it off), into a file of Theodore's own, matching the launcher by its exact installed paths; uninstall deletes the file while
# it is still what Theodore wrote.
CODEX_RULES_TELL = ("With this setting, Theodore's commands run outside Codex's sandbox without asking each time, "
                    "including the slide scripts it runs for your decks.")


def _codex_rules_path() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "rules" / "theodore.rules"


def _codex_rule_patterns() -> list[list[str]]:
    """The stable launcher, and the plugin's two skill launchers where they are on disk now (Theodore's plugin copy and
    Codex's cache of it), each as the skills run it."""
    home = core.home()
    patterns = [[str(home.launcher())]] + ([] if core.IS_WINDOWS else [["sh", str(home.launcher())]])
    base = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "plugins" / "cache" / "theodore"
    roots = [home.plugin / "plugins" / "theodore"]
    if base.is_dir():
        roots += sorted(p.parent for p in base.rglob("skills") if p.is_dir())
    for root in roots:
        for skill in ("pptx", "deck-design"):
            script = root / "skills" / skill / "scripts" / ("theodore.cmd" if core.IS_WINDOWS else "theodore")
            if script.is_file():
                pattern = [str(script)] if core.IS_WINDOWS else ["sh", str(script)]
                if pattern not in patterns:
                    patterns.append(pattern)
    if _shim_written():
        patterns.append([core.SHIM_NAME])       # the short command by its one name (it only runs the launcher)
    return patterns


def _codex_rules_text() -> str:
    lines = ["# Written by Theodore's set-up (hosts settings --apply); `theodore hosts settings --remove` and its uninstall remove this file.",
             "# Theodore's launcher, by its exact paths: with these rules its commands run outside Codex's sandbox without asking."]
    lines += [f"prefix_rule(pattern = {json.dumps(p)}, decision = \"allow\")" for p in _codex_rule_patterns()]
    return "\n".join(lines) + "\n"


def _codex_rules_apply(only_new: bool = False) -> str:
    path = _codex_rules_path()
    text = _codex_rules_text()
    record = _host_record()
    if only_new and (not path.exists() or not record.get("codex_rules")):
        return "codex: rules left as they are"
    if path.exists() and not record.get("codex_rules"):
        return f"codex: rules not changed ({path} exists and Theodore did not write it)"
    if path.exists() and core.sha256_file(path) != (record.get("codex_rules") or {}).get("sha256"):
        return f"codex: rules not changed ({path} was changed after Theodore wrote it)"
    if not path.is_file() or path.read_bytes() != text.encode("utf-8"):
        core.write_atomic(path, text, 0o644)
    record["codex_rules"] = {"path": str(path), "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}
    record["settings"] = "on"
    _save_host_record(record)
    return f"codex: Theodore's commands allowed to run without asking ({path})"


def _codex_rules_take_back(left: list[str], notes: list[str]) -> None:
    record = _host_record()
    rules = record.pop("codex_rules", None)
    if not rules:
        return
    path = Path(rules.get("path") or _codex_rules_path())
    if path.is_file():
        if core.sha256_file(path) != rules.get("sha256"):
            notes.append(f"codex: {path} was changed after Theodore wrote it, so it was left as it is")
        else:
            try:
                path.unlink()
            except OSError as exc:
                left.append(f"the Codex rules file {path} ({exc.__class__.__name__})")
                record["codex_rules"] = rules
    if record:
        _save_host_record(record)
    else:
        core.remove_tree(_host_record_path())


# --- the short command `theodore` (lane PROMPTS) ---------------------------------------------------------------------
# core.shim_texts says what it is. It is written into the first per-user folder on the PATH of the shell that runs the
# set-up (core.shim_dir), never over a file that is not Theodore's, never where another `theodore` comes first on PATH,
# and once only: a short command the person deleted is not written again (as a rule they took out).

def _shim_paths(record: dict) -> list[Path]:
    return [Path(p) for p in ((record.get("shim") or {}).get("files") or [])]


_PROGRAM_HEADS = (b"MZ", b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe")     # Windows, Linux, macOS, macOS universal


def _shim_ours(path: Path) -> bool:
    """Theodore wrote this file: its mark is in the first lines of a script, or anywhere in the native front."""
    try:
        with open(path, "rb") as handle:
            head = handle.read(400)
            if head.startswith(_PROGRAM_HEADS):
                return core.SHIM_MARK.encode("utf-8") in head + handle.read()
        return core.SHIM_MARK in head.decode("utf-8", errors="replace")
    except OSError:
        return False


def _shim_apply(only_new: bool = False) -> str:
    record = _host_record()
    texts = core.shim_files()
    folder = core.shim_dir()
    if record.get("shim_gone") and only_new:
        return "short command: left out (it was removed after Theodore wrote it)"
    record.pop("shim_gone", None)
    known = _shim_paths(record)
    if known and not all(p.is_file() for p in known):
        if only_new:                    # the person took it out: never written again
            record["shim_gone"] = True
            _save_host_record(record)
            return "short command: left out (it was removed after Theodore wrote it)"
    if not texts or not folder:
        return "short command: not written (no per-user folder for it on this shell's PATH); Theodore's commands use the full launcher path"
    if known and known[0].parent != folder:
        _shim_take_back([], [])         # PATH changed since: the old one goes, the new one is written below
        record = _host_record()
    found = shutil.which(core.SHIM_NAME)
    targets = [folder / name for name in texts]
    if found and Path(found) not in targets and Path(found).parent != folder:
        return f"short command: not written (another theodore comes first on PATH: {found})"
    for path in targets:
        if path.exists() and not _shim_ours(path):
            return f"short command: not written ({path} exists and is not Theodore's)"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        # The other form goes (the scripts once the front is placed, or the front once it is not): in Git Bash an
        # extensionless `theodore` script would come before theodore.exe.
        for name in {"theodore", "theodore.cmd", "theodore.exe"} - set(texts):
            if (folder / name).exists() and _shim_ours(folder / name):
                front.discard(folder / name)
        for path in targets:
            if not core.shim_matches(path, texts[path.name]):
                if path.suffix == ".exe" and path.exists():
                    front.discard(path)         # a running copy is moved aside, not overwritten
                core.write_atomic(path, texts[path.name], 0o755)
    except OSError as exc:
        return f"short command: not written ({exc.__class__.__name__}: {exc})"
    record["shim"] = {"files": [str(p) for p in targets]}
    _save_host_record(record)
    core.shim_reset()
    ensure_instructions()               # the routing line names the short command from now on
    return f"short command: {core.SHIM_NAME} ({', '.join(str(p) for p in targets)})"


def _shim_take_back(left: list[str], notes: list[str], deferred_shims: list[Path] | None = None) -> None:
    record = _host_record()
    shim = record.pop("shim", None)
    if not shim:
        return
    kept = []
    for path in _shim_paths({"shim": shim}):
        if not path.exists():
            continue
        if not _shim_ours(path):
            notes.append(f"{path} was replaced after Theodore wrote it, so it was left as it is")
            continue
        if deferred_shims is not None and path.suffix.lower() == ".cmd":
            # cmd.exe still needs the batch file after the uninstall's Python exits.
            deferred_shims.append(path)
            continue
        try:
            front.discard(path)
        except OSError as exc:
            left.append(f"the short command {path} ({exc.__class__.__name__})")
            kept.append(str(path))
    if kept:
        record["shim"] = {"files": kept}
    core.shim_reset()
    if record:
        _save_host_record(record)
    else:
        core.remove_tree(_host_record_path())


def _short_rules() -> set[str]:
    name = core.SHIM_NAME
    return {f"Bash({name} *)", f"PowerShell({name} *)", f"PowerShell(& {name} *)"}


def _shim_written() -> bool:
    """The short command Theodore wrote is in place, as written now (its rules exist only then). Told from the files, not
    from this process's PATH: a Theodore command started by a host with another PATH must not take its rules away."""
    texts = core.shim_files()
    paths = _shim_paths(_host_record())
    if not texts or not paths:
        return False
    try:
        return all(p.name in texts and core.shim_matches(p, texts[p.name]) for p in paths)
    except OSError:
        return False


def _legacy_marketplace(record: dict) -> dict | None:
    """A record written by an earlier client (created_marketplace / set_auto_update, no prior value)."""
    if record.get("created_marketplace"):
        return {"created": True, "entry": None}
    if record.get("set_auto_update"):
        return {"created": False, "set_auto_update": True, "auto_update_prior": {"present": False}}
    return None


def _identity(path: Path) -> list | None:
    """Which file this is (inode, modification time, size): a settings file Theodore created is deleted only while it is
    still the file Theodore (or its registration) left, never one the user made or rewrote since."""
    try:
        info = path.stat()
    except OSError:
        return None
    return [info.st_ino, info.st_mtime_ns, info.st_size]


def _claude_settings_restore(file_ours: bool = False, registration: dict | None = None,
                             unremoved: list[str] | None = None) -> tuple[str | None, list[str]]:
    """Take back exactly what the record says Theodore added or changed: its rules, the marketplace entry it created
    (only if nobody changed it since) or the autoUpdate value it changed (restored, unless changed since), and the
    keys and the file it created, only when they hold nothing. Anything else, empty or not, stays. With `registration`
    ({parent: {key: [accepted values]}}, when the assistant's own command could not be found) also the entries the
    registration added, each only while it still holds a value Theodore's registration wrote; any other is named in
    `unremoved`. Returns (a problem when the file could not be read or written, notes for what was left on purpose)."""
    record = _host_record()
    path = Path(record.get("path") or _claude_settings_path())
    notes: list[str] = []
    if not record or not path.exists():
        return None, notes
    settings = _load_settings(path)
    if settings is None:
        return f"settings not changed ({path} is not a valid JSON object)", notes
    before = json.dumps(settings, sort_keys=True)
    permissions = settings.get("permissions")
    allow = permissions.get("allow") if isinstance(permissions, dict) else None
    if isinstance(allow, list):
        permissions["allow"] = [r for r in allow if r not in (record.get("rules") or [])]
    env = settings.get("env")
    if record.get("git_bash") and isinstance(env, dict):
        if env.get("CLAUDE_CODE_GIT_BASH_PATH") == record["git_bash"]:
            prior = record.get("git_bash_prior") or {}
            if prior.get("present"):
                env["CLAUDE_CODE_GIT_BASH_PATH"] = prior.get("value")      # exactly what was there, an empty string too
            else:
                env.pop("CLAUDE_CODE_GIT_BASH_PATH")
        elif "CLAUDE_CODE_GIT_BASH_PATH" in env:
            notes.append(f"env.CLAUDE_CODE_GIT_BASH_PATH in {path} was changed after Theodore set it, so it was left as it is")
    markets = settings.get("extraKnownMarketplaces")
    entry = markets.get("theodore") if isinstance(markets, dict) else None
    market = record.get("marketplace") if "marketplace" in record else _legacy_marketplace(record)
    if isinstance(entry, dict) and market:
        if market.get("created"):
            ours = market.get("entry") or {"source": {"source": "url", "url": str(core.config().get("marketplace_url") or "")}, "autoUpdate": True}
            if entry == ours:
                markets.pop("theodore", None)
            else:
                notes.append(f"the extraKnownMarketplaces.theodore entry in {path} was changed after Theodore created it, so it was left as it is")
        elif market.get("set_auto_update"):
            if entry.get("autoUpdate") is True:
                prior = market.get("auto_update_prior") or {}
                if prior.get("present"):
                    entry["autoUpdate"] = prior.get("value")
                else:
                    entry.pop("autoUpdate", None)
            else:
                notes.append(f"extraKnownMarketplaces.theodore.autoUpdate in {path} was changed after Theodore set it, so it was left as it is")
    for parent, keys in (registration or {}).items():
        holder = settings.get(parent)
        for key, accepted in keys.items():
            if not isinstance(holder, dict) or key not in holder:
                continue
            if holder[key] in accepted:
                del holder[key]
            elif unremoved is not None:
                unremoved.append(f'{parent}."{key}"')
    for key in sorted(record.get("created_keys") or [], key=lambda k: -k.count(".")):        # the deepest first
        parent, _, leaf = key.rpartition(".")
        holder = settings.get(parent) if parent else settings
        if isinstance(holder, dict) and holder.get(leaf, None) in ([], {}):
            del holder[leaf]
    try:
        if record.get("file_created") and file_ours and settings == {}:
            path.unlink()
        elif json.dumps(settings, sort_keys=True) != before:
            core.write_atomic(path, json.dumps(settings, indent=2) + "\n", 0o644)
    except OSError as exc:
        return f"settings not changed ({path}: {exc.__class__.__name__})", notes
    return None, notes


def _take_back_instructions(left: list[str], edits: list[str] | None = None) -> None:
    """Remove the routing block from each file the record names, and those entries from the record."""
    record = _host_record()
    if routing.RECORD_KEY not in record:
        return
    record = routing.take_back(record, left, edits)
    if record:
        _save_host_record(record)
    else:
        core.remove_tree(_host_record_path())


def ensure_instructions() -> None:
    """An install that never ran the installer (the plugin added from a marketplace) gets the routing block at its
    first guide, skill or doctor run; later runs update its wording in place. Never fails the command it runs in."""
    try:
        record = _host_record()
        updated, lines = routing.ensure(record)
        if updated != record:
            _save_host_record(updated)
        for line in lines:
            core.log(line)
    except Exception as exc:  # the block is a convenience: a guide or doctor run never fails because of it
        core.log(f"instructions: not written ({exc.__class__.__name__}: {exc})")


def _claude_registration(record: dict) -> dict:
    """The entries Theodore's registration added to Claude Code's settings.json, as {parent: {key: [accepted values]}}:
    those it recorded with their values, or, for a record written before 0.3.5 (which says only that Theodore registered
    the plugin and added the marketplace), the values a registration writes. Nothing that was there before."""
    found: dict = {}
    entries = record.get("claude_entries") if isinstance(record.get("claude_entries"), dict) else None
    ours = {"enabledPlugins": record.get("claude_registered") is True or bool(entries and "enabledPlugins" in entries),
            "extraKnownMarketplaces": record.get("claude_added_marketplace") is True or bool(entries and "extraKnownMarketplaces" in entries)}
    if record.get("claude_registered") is False:
        ours["enabledPlugins"] = False
    if record.get("claude_added_marketplace") is False:
        ours["extraKnownMarketplaces"] = False
    url = str(core.config().get("marketplace_url") or "")
    legacy = {"enabledPlugins": {"theodore@theodore": [True]},
              "extraKnownMarketplaces": {"theodore": [{"source": {"source": "url", "url": url}},
                                                      {"source": {"source": "directory", "path": str(core.home().plugin)}}]}}
    for parent, keys in legacy.items():
        if not ours[parent]:
            continue
        recorded = (entries or {}).get(parent)
        found[parent] = {k: [v] for k, v in recorded.items()} if isinstance(recorded, dict) and recorded else keys
    return found


def _claude_files_take_back(registration: dict, left: list[str], config_dir: Path) -> list[str]:
    """Without Claude Code's command: what `claude plugin uninstall` and `claude plugin marketplace remove` would also
    change in its plugins folder for an entry Theodore's registration added: the theodore@theodore entry in
    installed_plugins.json, the theodore entry in known_marketplaces.json, and the plugin's copies (cache/theodore,
    marketplaces/theodore). Returns the files changed; problems go to `left`."""
    base = config_dir / "plugins"
    changed: list[str] = []
    for name, ours, path_keys in (("installed_plugins.json", "enabledPlugins" in registration, ("plugins", "theodore@theodore")),
                                  ("known_marketplaces.json", "extraKnownMarketplaces" in registration, (None, "theodore"))):
        path = base / name
        if not ours or not path.is_file():
            continue
        try:
            raw = path.read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, ValueError):
            left.append(f'the theodore entry in {path} (not readable as JSON, so not changed)')
            continue
        parent, key = path_keys
        holder = data.get(parent) if parent and isinstance(data, dict) else data
        if not isinstance(holder, dict) or key not in holder:
            continue
        del holder[key]
        try:
            core.write_atomic(path, json.dumps(data, indent=2) + ("\n" if raw.endswith("\n") else ""), 0o644)
            changed.append(str(path))
        except OSError as exc:
            left.append(f'the "{key}" entry in {path} ({exc.__class__.__name__})')
    for sub, ours in (("cache", "enabledPlugins" in registration), ("marketplaces", "extraKnownMarketplaces" in registration)):
        folder = base / sub / "theodore"
        if ours and folder.is_dir() and not folder.is_symlink():
            core.remove_tree(folder)
            if folder.exists():
                left.append(f"Claude Code's copy of the Theodore plugin in {folder}")
    return changed


def _claude_cache_take_back(config_dir: Path, left: list[str]) -> None:
    """Claude Code's copy of the plugin from the theodore marketplace (plugins/cache/theodore), once its own `plugin
    uninstall` has taken the plugin out: Claude Code keeps that copy, marked .orphaned_at, and deletes it itself 14 days
    later, so it was the one thing of Theodore's set-up the uninstall left (mac-rehearse, 4 Dec 2026). Only that folder:
    a copy from another marketplace or from the person's Claude account (plugins/synced) is not Theodore's set-up's."""
    folder = config_dir / "plugins" / "cache" / "theodore"
    if folder.is_dir() and not folder.is_symlink():
        core.remove_tree(folder)
        if folder.exists():
            left.append(f"Claude Code's copy of the Theodore plugin in {folder}")


# Codex keeps its registration in config.toml as two tables.
_CODEX_TABLES = (("marketplaces", "theodore"), ("plugins", "theodore@theodore"))


def _codex_tables() -> dict | None:
    """Codex's config.toml parsed ({} for no file), or None when it cannot be read or parsed."""
    try:
        import tomllib
    except ImportError:             # Python before 3.11: Theodore's runtime has 3.12
        return None
    path = _codex_config()
    try:
        return tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError):
        return None


def _codex_take_back(record: dict, left: list[str]) -> list[str]:
    """Without Codex's command: remove from config.toml the two tables Theodore's registration added
    ([marketplaces.theodore], [plugins."theodore@theodore"]), each only while it holds what the registration wrote, by
    deleting exactly their lines (everything else in the file stays byte for byte; the result is parsed again and
    must equal the file without those two tables), and Codex's copy of the plugin. Returns the files changed."""
    entries = record.get("codex_entries") if isinstance(record.get("codex_entries"), dict) else {}
    ours = {"marketplaces": record.get("codex_added_marketplace") is True or "marketplaces" in entries,
            "plugins": record.get("codex_registered") is True or "plugins" in entries}
    if record.get("codex_added_marketplace") is False:
        ours["marketplaces"] = False
    if record.get("codex_registered") is False:
        ours["plugins"] = False
    if not any(ours.values()):
        return []
    path = _codex_config()
    parsed = _codex_tables()
    changed: list[str] = []
    if parsed is None:
        left.append(f'Theodore\'s tables [marketplaces.theodore] and [plugins."theodore@theodore"] in {path} '
                    f"(the file could not be read as TOML, so it was not changed)")
        return changed
    accepted = {"marketplaces": [entries.get("marketplaces", {}).get("theodore")] if "marketplaces" in entries else
                [{"source_type": "local", "source": str(core.home().plugin)}],
                "plugins": [entries.get("plugins", {}).get("theodore@theodore")] if "plugins" in entries else [{"enabled": True}]}
    drop, kept = [], []
    for parent, key in _CODEX_TABLES:
        holder = parsed.get(parent)
        if not ours[parent] or not isinstance(holder, dict) or key not in holder:
            continue
        (drop if holder[key] in accepted[parent] else kept).append((parent, key))
    for parent, key in kept:
        left.append(f'the [{parent}.{_toml_key(key)}] table in {path} (changed after Theodore\'s registration wrote it, so it was left as it is)')
    if drop:
        text = path.read_text(encoding="utf-8")
        headers = {f"[{parent}.{_toml_key(key)}]" for parent, key in drop}
        new = _toml_without(text, headers)
        expected = json.loads(json.dumps(parsed))
        for parent, key in drop:
            expected[parent].pop(key, None)
            if not expected[parent]:
                expected.pop(parent)
        try:
            import tomllib
            same = tomllib.loads(new) == expected
        except ValueError:
            same = False
        if not same:
            left.append(f"Theodore's tables {', '.join(sorted(headers))} in {path} (they could not be removed without changing anything else)")
        else:
            try:
                core.write_atomic(path, new, 0o600 if core.IS_WINDOWS else (path.stat().st_mode & 0o777))
                changed.append(str(path))
            except OSError as exc:
                left.append(f"Theodore's tables {', '.join(sorted(headers))} in {path} ({exc.__class__.__name__})")
    folder = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "plugins" / "cache" / "theodore"
    if ours["plugins"] and folder.is_dir() and not folder.is_symlink():
        core.remove_tree(folder)
        if folder.exists():
            left.append(f"Codex's copy of the Theodore plugin in {folder}")
    return changed


def _toml_without(text: str, headers: set[str]) -> str:
    """The text without the tables whose header line is one of `headers`, each from its header to the next header. The
    blank lines before a removed table go with it unless a kept table or a comment follows, and the comments just above
    the next table stay with that table."""
    out: list[str] = []
    blanks: list[str] = []          # blank lines not yet written: they separate what comes before from what comes next
    pending: list[str] = []         # blank and comment lines at the end of a removed table
    skipping = False
    for line in text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith("["):
            drop = stripped.split("#", 1)[0].strip() in headers
            if drop:
                skipping, pending = True, []
                continue
            if skipping:
                while pending and not pending[0].strip():
                    pending.pop(0)
                out += blanks + pending
                blanks, pending, skipping = [], [], False
            out += blanks + [line]
            blanks = []
            continue
        if skipping:
            if not stripped or stripped.startswith("#"):
                pending.append(line)
            else:
                pending = []
            continue
        if not stripped:
            blanks.append(line)
        else:
            out += blanks + [line]
            blanks = []
    if skipping:
        comments = [line for line in pending if line.strip()]
        out += (blanks + comments) if comments else []
    else:
        out += blanks
    return "".join(out)


def _toml_key(key: str) -> str:
    return key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else f'"{key}"'


def _unregister_hosts(claude: str | None, codex: str | None, left: list[str], edits: list[str] | None = None,
                      deferred_shims: list[Path] | None = None) -> list[str]:
    """Remove the plugin from each assistant; its marketplace only when Theodore added it (or when no record says);
    then the settings Theodore recorded. An assistant whose command cannot be found (off PATH and not where its
    installers put it) has the entries Theodore's registration added taken out of its files directly, said in `edits`.
    Problems go to `left`; returns notes for what stays on purpose."""
    record = _host_record()
    edits = [] if edits is None else edits
    notes: list[str] = []
    problems_before = len(left)
    settings_path = Path(record.get("path") or _claude_settings_path())
    # Still the settings file Theodore created and last wrote? Decided before the assistants' own unregistration,
    # which rewrites the file.
    file_ours = bool(record.get("file_created")) and record.get("file_identity") == _identity(settings_path)
    # A Codex without `plugin remove` (before 0.131): its plugin is taken out of its files (config.toml's table, only as
    # Codex's install wrote it, and its copy), unless the record says it was there before Theodore; its marketplace by
    # `plugin marketplace remove` where it has that (0.122 on). The launchers' own uninstall does the same.
    cli = _codex_cli(codex) if codex else {}
    codex_files = bool(codex) and not _codex_offers(cli, "plugin", "remove")
    if codex_files:
        market_command = "marketplace" in (cli.get("plugin") or []) and _codex_offers(cli, "marketplace", "remove")
        view = {**record, "codex_registered": record.get("codex_registered") is not False,
                "codex_added_marketplace": False if market_command else record.get("codex_added_marketplace")}
        if record.get("codex_registered") is False:
            notes.append("codex: its Theodore plugin registration was there before Theodore's installer and was kept")
        changed = _codex_take_back(view, left)
        if changed:
            edits.append(f"codex: this Codex has no command that removes a plugin, so Theodore took its registration out of "
                         f"{', '.join(changed)} directly (nothing else in the file changed)")
        if market_command and record.get("codex_added_marketplace") is not False:
            problem = _unregistered([codex, "plugin", "marketplace", "remove", "theodore"])
            if problem:
                left.append(f"the codex registration (plugin marketplace remove theodore: {problem})")
        codex = None
    for name, tool, key, plugin_args, market_args in (
            ("claude-code", claude, "claude", ["plugin", "uninstall", "theodore@theodore"], ["plugin", "marketplace", "remove", "theodore"]),
            ("codex", codex, "codex", ["plugin", "remove", "theodore@theodore"], ["plugin", "marketplace", "remove", "theodore"])):
        if not tool:
            continue                # taken back from the files below
        steps = []
        if record.get(f"{key}_registered") is False:
            notes.append(f"{name}: its Theodore plugin registration was there before Theodore's installer and was kept")
        else:
            steps.append(plugin_args)
        if record.get(f"{key}_added_marketplace") is False:
            notes.append(f"{name}: its theodore marketplace was there before Theodore and was kept")
        else:
            steps.append(market_args)
        for args in steps:
            started = time.monotonic()
            problem = _unregistered([tool, *args], timeout=60 if key == "claude" else 300)
            core.log(f"unregister: {name} {' '.join(args)} took {time.monotonic() - started:.2f}s")
            if problem:
                left.append(f"the {name} registration ({' '.join(args)}: {problem})")
            elif key == "claude" and args is plugin_args:
                edits.append("the Claude Code plugin registration was cleared")
                _claude_cache_take_back(settings_path.parent, left)
    registration = _claude_registration(record) if not claude else {}
    unremoved: list[str] = []
    settings_text = settings_path.read_bytes() if registration and settings_path.is_file() else None
    problem, settings_notes = _claude_settings_restore(file_ours, registration, unremoved)
    if problem:
        left.append(f"the Theodore entries in {settings_path} ({problem})")
    notes += settings_notes
    if not claude:
        changed = _claude_files_take_back(registration, left, settings_path.parent) if registration else []
        if settings_text is not None and (not settings_path.exists() or settings_path.read_bytes() != settings_text):
            changed.insert(0, str(settings_path))
        if changed:
            edits.append(f"claude-code: its claude command was not found, so Theodore took back its registration by editing "
                         f"{', '.join(changed)} directly (read and written again as JSON: the same content, the spacing may differ)")
        residue = unremoved + [f'{p}."{k}"' for p, k in (("enabledPlugins", "theodore@theodore"),) if record.get("claude_registered") is not False
                               and _theodore_entry(settings_path, p, k) and f'{p}."{k}"' not in unremoved]
        if residue:
            left.append(f"Theodore's registration in Claude Code: {' and '.join(residue)} in {settings_path} (Claude Code's claude command "
                        f"was not found, and these entries no longer hold what Theodore's registration wrote; in Claude Code, "
                        f"/plugin uninstall theodore@theodore removes them)")
    if not codex and not codex_files:
        changed = _codex_take_back(record, left)
        if changed:
            edits.append(f"codex: its codex command was not found, so Theodore took back its registration by removing its two tables "
                         f"from {', '.join(changed)} directly (nothing else in the file changed)")
    _shim_take_back(left, notes, deferred_shims)
    _codex_rules_take_back(left, notes)
    record = _host_record()
    if CLAUDE_SKILLS_KEY in record:
        _claude_skills_take_back(record, left)
        if record:
            _save_host_record(record)
        else:
            core.remove_tree(_host_record_path())
    if "agents_skills" in record:
        _agents_skills_take_back(record, left)
        if record:
            _save_host_record(record)
        else:
            core.remove_tree(_host_record_path())
    if record.get(SYNCED_RECORD_KEY):                   # Claude Code: the account's copy of Theodore back on
        _claude_code_synced_take_back(record, left)
        if record:
            _save_host_record(record)
        else:
            core.remove_tree(_host_record_path())
    if desktop.RECORD_KEY in record:
        changed = desktop.unregister(record, left, notes)
        if changed:
            edits.append(f"claude-desktop: its theodore entry was removed from {', '.join(changed)} (nothing else in the file changed)")
        if record:
            _save_host_record(record)
        else:
            core.remove_tree(_host_record_path())
    _take_back_instructions(left, edits)
    _codex_leftovers()                      # reads the record: before it goes
    if len(left) == problems_before:
        # Everything taken back: the record has done its job (a stale one could later claim a settings file the user
        # made). What it says is not Theodore's stays recorded until the uninstall has finished, so a later
        # register, unregister or uninstall never removes a registration that was there before.
        not_ours = {k: v for k, v in _host_record().items() if k.endswith(("_registered", "_added_marketplace")) and v is False}
        if not_ours:
            _save_host_record(not_ours)
        else:
            core.remove_tree(_host_record_path())
    return notes


# Codex's server entry on Windows, by the published `sh` form it replaces: the plugin's command (scripts/, which runs
# the native front when the plugin carries it, else the launcher), or the launcher itself in a plugin before it.
CODEX_MCP_WINDOWS_COMMANDS = {"./scripts/theodore": "./scripts/theodore.cmd",
                              "./skills/pptx/scripts/theodore": "./skills/pptx/scripts/theodore.cmd"}
CODEX_MCP_WINDOWS_COMMAND = CODEX_MCP_WINDOWS_COMMANDS["./scripts/theodore"]


def _codex_mcp_for_windows(path: Path) -> None:
    """Codex reads one mcp.json on every system, and the published one starts the tool server with `sh`, which Windows
    does not have (no tool server, so Codex fell back to the shell route and its approvals). Codex's marketplace is
    Theodore's own copy of the plugin (`codex plugin marketplace add <home>/plugin`), so on Windows that copy's entry
    starts the batch launcher instead, the form lane WINDOWS saw start: written at every unpack, so plugin updates keep
    it. Only the published `sh` form is changed; any other content is left as it is."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        entry = data["mcpServers"]["theodore"]
    except (OSError, ValueError, KeyError, TypeError):
        return
    if not isinstance(entry, dict) or entry.get("command") != "sh":
        return
    args = entry.get("args")
    if not isinstance(args, list) or not args or args[0] not in CODEX_MCP_WINDOWS_COMMANDS:
        return
    entry["command"] = CODEX_MCP_WINDOWS_COMMANDS[args[0]]
    entry["args"] = args[1:]
    core.write_atomic(path, json.dumps(data, indent=2) + "\n", 0o644)


def _render_cache_dirs() -> list[Path]:
    """The engine's render caches: its current folder (Theodore) and the one engines before 1.0.0-rc.4 used."""
    if sys.platform == "darwin":
        caches = Path.home() / "Library" / "Caches"
        found = [caches / "pptx-runtime", caches / "Theodore"]
        if os.environ.get("XDG_CACHE_HOME"):          # engines up to rc.6 honoured it on every OS
            found.append(Path(os.environ["XDG_CACHE_HOME"]) / "pptx-runtime")
        return found
    if core.IS_WINDOWS:
        local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        found = [local / "pptx-runtime", local / "Theodore" / "Cache"]
        if os.environ.get("XDG_CACHE_HOME"):          # engines up to rc.6 honoured it on every OS
            found.append(Path(os.environ["XDG_CACHE_HOME"]) / "pptx-runtime")
        return found
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return [cache / "pptx-runtime", cache / "theodore"]


# An assistant that is on the computer but never had Theodore registered: nothing to remove, not a failure.
_NOT_THERE = ("not found", "not installed", "not configured", "no such", "does not exist", "unknown plugin", "unknown marketplace",
              "not registered", "is not a known", "no plugin named", "no marketplace named")


def _unregistered(command: list[str], timeout: float = 300) -> str | None:
    """Run one unregistration; None when it worked or there was nothing to remove, else what went wrong."""
    code, out = _run(command, timeout=timeout)
    if code == 0 or any(text in out.lower() for text in _NOT_THERE):
        return None
    return (out.splitlines()[-1] if out else f"exit {code}")[:160]


def _theodore_entry(path: Path, parent: str, key: str) -> bool:
    settings = _load_settings(path) if path.exists() else None
    return isinstance(settings, dict) and isinstance(settings.get(parent), dict) and key in settings[parent]


def _codex_leftovers() -> None:
    """What Codex keeps after Theodore is unregistered and that holds nothing: its empty plugin cache folder for
    Theodore, and, when Theodore's registration created it, a configuration file left with zero bytes. Anything with
    content, or that was there before, stays. Runs before the record is deleted with state/."""
    base = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    with contextlib.suppress(OSError):
        (base / "plugins" / "cache" / "theodore").rmdir()          # only when empty
    if _host_record().get("codex_config_created"):
        with contextlib.suppress(OSError):
            config = _codex_config()
            if config.is_file() and not config.is_symlink() and config.stat().st_size == 0:
                config.unlink()
