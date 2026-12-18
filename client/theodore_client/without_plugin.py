"""Theodore in an assistant that refuses its plugin: the same parts, added one by one where the assistant allows each.

A company can turn plugins off in Claude Code or Codex. Then `hosts register` adds nothing there by itself: it gives the
assistant one question for the person (question()), and only `hosts register --without-plugin`, their yes, adds
Theodore's two skills, its Studio agent and its tool server in that assistant's own user settings. Each part has its own
company setting. A part that is refused is left out and said; nothing here is tried another way.

What was added is recorded in state/host-settings.json: the skill folders or links (SKILLS_KEYS) and, per assistant under
KEY, the agent file with its hash, the server entry and the plugin version the copies are from. An update refreshes the
copies (refresh), the uninstall takes back what is still as recorded (take_back), and so does the plugin's arrival.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from pathlib import Path

from . import core, desktop

_hosts = core.LazyModule(__package__ + ".host_commands")

KEY = "without_plugin"
REFUSED_KEY = "plugin_refused"          # the assistants that refused the plugin with no yes from the person yet
SKILLS_KEYS = {"claude-code": "claude_skills", "codex": "agents_skills"}
SKILL_NAMES = {"deck-design": "theodore-deck-design", "pptx": "theodore-pptx"}
AGENT_NAME = "theodore-studio"          # a user agent's name may not hold the plugin's colon (theodore:studio)
SERVER_NAME = "theodore"
PLUGIN_TOOLS, SERVER_TOOLS = "mcp__plugin_theodore_theodore__", f"mcp__{SERVER_NAME}__"
NAMES = {"claude-code": "Claude Code", "codex": "Codex"}

# How Claude Code 2.1 and Codex 0.174 word a refusal by a company's settings, in the plugin and the server commands.
_POLICY = re.compile(r"(?i)\bpolicy\b|\benterprise\b|managed settings|your organi[sz]ation|not allowed by requirements|"
                     r"source restrictions are enabled|allowed marketplace list")
REFUSED = "not allowed by your company's settings"


def refused(*outputs: str) -> bool:
    return any(_POLICY.search(out) for out in outputs)


def question(hosts: list[str]) -> str:
    where = " and ".join(NAMES[h] for h in hosts)
    return (f'ask the user this one question: "Plugins are turned off in {where} on this computer, usually by your company. '
            f'Do you want to use Theodore there without the plugin?" Only on a yes, run {core.quoted_launcher()} hosts '
            "register --without-plugin; otherwise leave it")


def _entry(record: dict, host: str) -> dict:
    entry = (record.get(KEY) or {}).get(host)
    return entry if isinstance(entry, dict) else {}


def added(record: dict, host: str) -> dict:
    """What is recorded for an assistant that has Theodore without its plugin on the person's yes; {} for none. Skill
    copies from before 0.5.47 were added without that question, so they are no yes (`agreed` is absent)."""
    entry = _entry(record, host)
    return entry if entry.get("agreed") else {}


def _claude_dir() -> Path:
    return Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")


def _codex_dir() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def _plugins_only(host: str, part: str) -> bool:
    """Claude Code's managed setting that keeps it from loading a person's own skills, agents or servers."""
    value = _hosts._claude_managed_settings().get("strictPluginOnlyCustomization") if host == "claude-code" else None
    return value is True or (isinstance(value, list) and part in value)


# --- the two skills ---------------------------------------------------------------------------------------------------


def _skills_dir(host: str) -> Path:
    return _claude_dir() / "skills" if host == "claude-code" else Path.home() / ".agents" / "skills"


def link_skills(record: dict, plugin_dir: Path) -> bool:
    """Codex's user skill folder (~/.agents/skills), read at the start of each session: links to Theodore's two skills,
    which follow its plugin copy. On Windows, where links need a right of their own, copies. Only what Theodore made is
    recorded; an entry of that name that is not its own is left alone, and then nothing is added."""
    if core.IS_WINDOWS:
        return copy_skills("codex", record, plugin_dir) is None
    target, made = _skills_dir("codex"), list(record.get(SKILLS_KEYS["codex"]) or [])
    for skill, name in SKILL_NAMES.items():
        source, link = plugin_dir / "plugins" / "theodore" / "skills" / skill, target / name
        if not (source / "SKILL.md").is_file():
            return False
        try:
            if not (link.is_symlink() and os.readlink(link) == str(source)):
                if link.exists() or link.is_symlink():
                    return False
                target.mkdir(parents=True, exist_ok=True)
                os.symlink(str(source), str(link))
        except OSError:
            return False
        if str(link) not in made:
            made.append(str(link))
    record[SKILLS_KEYS["codex"]] = made
    return True


def copy_skills(host: str, record: dict, plugin_dir: Path) -> str | None:
    """Copies of Theodore's two skills in the assistant's user skill folder, named theodore-deck-design and
    theodore-pptx, with the tools of the registered server in place of the plugin's. Only folders Theodore made
    (recorded) are replaced. Why not, or None."""
    target, key = _skills_dir(host), SKILLS_KEYS[host]
    made: list[str] = list(record.get(key) or [])
    for skill, name in SKILL_NAMES.items():             # every check first: nothing is copied unless both can be
        dest = target / name
        if not (plugin_dir / "plugins" / "theodore" / "skills" / skill / "SKILL.md").is_file():
            return f"no plugin copy in {plugin_dir}"
        if (dest.exists() or dest.is_symlink()) and str(dest) not in made:
            return f"{dest} is there already and is not Theodore's"
    for skill, name in SKILL_NAMES.items():
        dest, tmp = target / name, target / f".{name}.theodore-new"
        try:
            target.mkdir(parents=True, exist_ok=True)
            core.remove_tree(tmp)
            shutil.copytree(plugin_dir / "plugins" / "theodore" / "skills" / skill, tmp)
            md = tmp / "SKILL.md"
            text = re.sub(rf"(?m)^name: {re.escape(skill)}\s*$", f"name: {name}", md.read_text(encoding="utf-8"), count=1)
            md.write_text(text.replace(PLUGIN_TOOLS, SERVER_TOOLS), encoding="utf-8")
            core.remove_tree(dest)
            os.replace(tmp, dest)
        except OSError as exc:
            core.remove_tree(tmp)
            if made:
                record[key] = made          # what is there is recorded: the uninstall still takes it back
            return f"{dest}: {exc.__class__.__name__}"
        if str(dest) not in made:
            made.append(str(dest))
    record[key] = made
    return None


def _skills_take_back(host: str, record: dict, left: list[str]) -> None:
    kept: list[str] = []
    for raw in record.pop(SKILLS_KEYS[host], None) or []:
        path = Path(raw)
        try:
            if path.is_symlink():
                path.unlink()
            elif host == "codex" and not core.IS_WINDOWS:       # Theodore made a link here: a folder is the person's
                if path.exists():
                    left.append(f"{path} (no longer Theodore's link, so it was left as it is)")
            else:
                core.remove_tree(path)
        except OSError as exc:
            left.append(f"Theodore's skill {path} ({exc.__class__.__name__})")
            kept.append(raw)
    if kept:
        record[SKILLS_KEYS[host]] = kept


# --- the Studio agent -------------------------------------------------------------------------------------------------


def _agent(host: str, plugin_dir: Path) -> tuple[Path, str] | None:
    """The agent's file and its text in the assistant's own format, from the plugin's agents/studio.md."""
    source = core.read_text(plugin_dir / "plugins" / "theodore" / "agents" / "studio.md") or ""
    parts = source.replace("\r\n", "\n").split("---\n", 2)
    if len(parts) != 3:
        return None
    _empty, head, body = parts
    if host == "claude-code":
        head = re.sub(r"(?m)^name: .*$", f"name: {AGENT_NAME}", head, count=1)
        return _claude_dir() / "agents" / f"{AGENT_NAME}.md", f"---\n{head}---\n{body.rstrip()}\n"
    about = re.search(r'(?m)^description: "(.*)"$', head)
    values = {"name": AGENT_NAME, "description": about.group(1) if about else "Theodore Studio",
              "developer_instructions": body.strip()}     # no effort: the designer works at the session's
    # A JSON string is a TOML basic string.
    return _codex_dir() / "agents" / f"{AGENT_NAME}.toml", "".join(
        f"{key} = {json.dumps(value, ensure_ascii=False)}\n" for key, value in values.items())


def _sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _add_agent(host: str, entry: dict, plugin_dir: Path) -> str | None:
    found = _agent(host, plugin_dir)
    if found is None:
        return f"no plugin copy in {plugin_dir}"
    path, text = found
    ours = entry.get("agent") or {}
    if path.exists() and not (ours.get("path") == str(path) and ours.get("sha256") == _sha256(path)):
        return f"{path} is there already and is not as Theodore wrote it"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        core.write_atomic(path, text, 0o644)
    except OSError as exc:
        return f"{path}: {exc.__class__.__name__}"
    entry["agent"] = {"path": str(path), "sha256": _sha256(path)}
    return None


def _agent_take_back(entry: dict, left: list[str]) -> None:
    ours = entry.pop("agent", None)
    if not ours or not Path(ours["path"]).exists():
        return
    path = Path(ours["path"])
    if _sha256(path) != ours["sha256"]:
        left.append(f"the agent {path} (changed after Theodore wrote it, so it was left as it is)")
        return
    try:
        path.unlink()
    except OSError as exc:
        left.append(f"the agent {path} ({exc.__class__.__name__})")
        entry["agent"] = ours


# --- the tool server --------------------------------------------------------------------------------------------------


def _claude_servers_path() -> Path:
    base = os.environ.get("CLAUDE_CONFIG_DIR")
    return (Path(base) if base else Path.home()) / ".claude.json"


def _server(host: str) -> dict | None:
    """The assistant's own server entry named theodore as its command and arguments; {} for none, None when its
    settings cannot be read."""
    if host == "claude-code":
        settings = _hosts._load_settings(_claude_servers_path())
        servers = None if settings is None else settings.get("mcpServers")
    else:
        settings = _hosts._codex_tables()
        servers = None if settings is None else settings.get("mcp_servers")
    if settings is None:
        return None
    entry = servers.get(SERVER_NAME) if isinstance(servers, dict) else None
    return {k: entry.get(k) for k in ("command", "args")} if isinstance(entry, dict) else {}


def _wanted(host: str) -> dict:
    return desktop.server_entry(*(("--for", "codex") if host == "codex" else ()))


def _target(host: str) -> dict:
    wanted = _wanted(host)
    return {k: wanted[k] for k in ("command", "args")}


def _remove_command(host: str, tool: str) -> list[str]:
    return [tool, "mcp", "remove", *(["--scope", "user"] if host == "claude-code" else []), SERVER_NAME]


def _add_server(host: str, tool: str, entry: dict) -> str | None:
    """Registers `theodore mcp` with the assistant's own command. `codex mcp add` replaces an entry of that name without
    a word, so the entry is read first: one that is not Theodore's stays."""
    wanted, now, target = _wanted(host), _server(host), _target(host)
    if now is None:
        return "its settings could not be read"
    if now == target:
        return None                         # Theodore's, or the same entry added by the person: then never recorded
    if now:
        if now != entry.get("server"):
            return f"a server named {SERVER_NAME} is there already and is not Theodore's"
        _hosts._run(_remove_command(host, tool), timeout=60)
    claude = host == "claude-code"
    env = [arg for k, v in (wanted.get("env") or {}).items() for arg in ("--env", f"{k}={v}")]
    code, out = _hosts._run([tool, "mcp", "add", *(["--scope", "user"] if claude else []), SERVER_NAME, *env, "--",
                             wanted["command"], *wanted["args"]], timeout=60)
    if code != 0:
        return REFUSED if refused(out) else (out.splitlines() or ["no output"])[-1][:160]
    entry["server"] = target
    if not claude:      # a company's list of allowed servers: Codex writes the entry, then keeps it off and says why
        _code, out = _hosts._run([tool, "mcp", "get", SERVER_NAME, "--json"], timeout=60)
        try:
            off = json.loads(out).get("disabled_reason")
        except (ValueError, AttributeError):
            off = None
        if off:
            _server_take_back(host, tool, entry, [])
            return REFUSED
    return None


def _server_out_of_its_file(host: str) -> str | None:
    """The entry out of the assistant's file where its command cannot be found. Why not, or None."""
    try:
        if host == "claude-code":
            path = _claude_servers_path()
            settings = _hosts._load_settings(path)
            del settings["mcpServers"][SERVER_NAME]
            core.write_atomic(path, json.dumps(settings, indent=2, ensure_ascii=False) + "\n", 0o600)
            return None
        return _hosts._codex_drop_tables([("mcp_servers", SERVER_NAME)])
    except (OSError, KeyError, TypeError) as exc:
        return exc.__class__.__name__


def _server_take_back(host: str, tool: str | None, entry: dict, left: list[str]) -> None:
    ours = entry.pop("server", None)
    now = _server(host) if ours else {}
    if now == {}:
        return
    if now == ours:
        problem = _hosts._unregistered(_remove_command(host, tool), timeout=60) if tool else _server_out_of_its_file(host)
    else:
        problem = "its settings could not be read" if now is None else "it was changed after Theodore added it, so it was left as it is"
    if problem:
        if now in (None, ours):
            entry["server"] = ours          # still Theodore's to remove: the next uninstall tries again
        left.append(f"the tool server {SERVER_NAME} in {NAMES[host]} ({problem})")


# --- all of it, per assistant -----------------------------------------------------------------------------------------


def _plugin_version(plugin_dir: Path) -> str:
    return str(core.read_json(plugin_dir / "plugins" / "theodore" / ".claude-plugin" / "plugin.json").get("version") or "")


def add(host: str, tool: str, record: dict, plugin_dir: Path) -> str:
    """Every part the assistant's settings allow, on the person's yes. The line to report."""
    entry = dict(_entry(record, host))
    parts = (("skills", "skills", lambda: copy_skills(host, record, plugin_dir) if host == "claude-code" or core.IS_WINDOWS
              else None if link_skills(record, plugin_dir) else f"they could not be linked into {_skills_dir(host)}"),
             ("Studio agent", "agents", lambda: _add_agent(host, entry, plugin_dir)),
             ("tool server", "mcp", lambda: _add_server(host, tool, entry)))
    done, not_added = [], {}
    for name, setting, step in parts:
        why = REFUSED if _plugins_only(host, setting) else step()
        if why is None:
            done.append(name)
        else:
            not_added[name] = why
    if done:
        record[KEY] = {**(record.get(KEY) or {}), host: {**entry, "agreed": True, "version": _plugin_version(plugin_dir)}}
    missing = "; ".join(f"{name}: {why}" for name, why in not_added.items())
    if any(why != REFUSED for why in not_added.values()):
        return f"{host}: FAILED ({missing})" + (f"; added without the plugin: {', '.join(done)}" if done else "")
    return (f"{host}: added without the plugin ({', '.join(done)})" if done else f"{host}: not added") + (f"; {missing}" if missing else "")


def refresh(host: str, tool: str | None, record: dict, plugin_dir: Path) -> str | None:
    """After an update of Theodore's plugin copy: the parts that are there, as Theodore left them, brought up to it. A part
    the person removed or changed stays so. "current", "updated", what went wrong, or None for nothing added here."""
    entry, key = dict(_entry(record, host)), SKILLS_KEYS[host]
    copies = [p for p in record.get(key) or [] if Path(p).is_dir() and not Path(p).is_symlink()]
    if not entry and not copies:
        return None
    version = _plugin_version(plugin_dir)
    server = entry.get("server")
    moved = bool(tool and server) and _server(host) == server != _target(host)
    if entry.get("version") == version and not moved:
        return "current"
    agent = entry.get("agent") or {}
    problems = [copy_skills(host, record, plugin_dir) if len(copies) == len(SKILL_NAMES) else None,
                _add_agent(host, entry, plugin_dir) if agent and _sha256(Path(agent["path"])) == agent["sha256"] else None,
                _add_server(host, tool, entry) if moved else None]
    problem = "; ".join(p for p in problems if p)
    if not problem:
        entry["version"] = version
    record[KEY] = {**(record.get(KEY) or {}), host: entry}
    return problem or "updated"


def take_back(host: str, tool: str | None, record: dict, left: list[str]) -> None:
    """What was added in this assistant, where it is still as recorded; what stays is said in `left`."""
    entry = dict(_entry(record, host))
    _skills_take_back(host, record, left)
    _agent_take_back(entry, left)
    _server_take_back(host, tool, entry, left)
    entry.pop("version", None)
    entry.pop("agreed", None)
    everything = {**(record.get(KEY) or {}), host: entry}
    record.pop(KEY, None)
    if kept := {h: e for h, e in everything.items() if e}:
        record[KEY] = kept
    asked = [h for h in record.pop(REFUSED_KEY, None) or [] if h != host]
    if asked:
        record[REFUSED_KEY] = asked


def give_way(record: dict) -> bool:
    """The plugin has arrived in an assistant that had Theodore without it: the plugin stays, the added parts go. Read
    from the assistants' files only, and only where something was added. Whether `record` changed."""
    changed = False
    for host in NAMES:
        if not _entry(record, host) and not record.get(SKILLS_KEYS[host]):
            continue
        tool = core.host_executable("claude" if host == "claude-code" else "codex")
        if host == "claude-code":
            arrived = _hosts._claude_has_theodore()
        else:
            tables = _hosts._codex_tables() or {}
            plugin = (tables.get("plugins") or {}).get("theodore@theodore")
            arrived = isinstance(plugin, dict) and plugin.get("enabled") is not False and (tables.get("features") or {}).get("plugins") is not False
            # The table can be from before the company turned plugins off: it is in the person's file, the rule is not.
            arrived = arrived and not (tool and _hosts._codex_plugins_off(tool))
        if arrived:
            left: list[str] = []
            take_back(host, tool, record, left)
            core.log(f"hosts: {host}: the plugin is there, so what was added without it was taken back" + "".join(f"; not removed: {i}" for i in left))
            changed = True
    return changed
