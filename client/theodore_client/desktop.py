"""Claude Desktop: Theodore's local server as an entry in the app's own configuration file.

Why: on a Claude Team or Enterprise plan only an Owner can add a remote connector, while local MCP servers in
claude_desktop_config.json are on for every member unless the organisation turns them off (MDM key
`isLocalDevMcpEnabled`, default true; Enterprise: "Allow local MCP servers"). The entry runs this installation's
stable launcher, `theodore mcp --for claude-desktop`, which serves the guidance and the specimen sheets through this
computer's own sign-in, held in memory only (mcp.py). The app reads the file when it starts.

Only the `mcpServers.theodore` entry is ever written or removed; every other key, server and preference stays as it
was. The record (state/host-settings.json, key `claude_desktop`) says which file it was written to, the entry as
written and whether Theodore created the `mcpServers` object, so the uninstall takes back exactly that, and an entry
the user made or changed since is never removed.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import time
from pathlib import Path

from . import core, proxy

ENTRY_NAME = "theodore"
RECORD_KEY = "claude_desktop"
# Set while the Claude app was not on this computer when Theodore registered itself: its entry is still owed, and is
# written by the first command after the app's folder appears (late). Gone once the entry is written or found.
WANTED_KEY = "claude_desktop_wanted"
# Keys of the record that say Theodore registered itself in an assistant (host_commands._register_hosts): an installation
# from before WANTED_KEY whose record has one of these and no RECORD_KEY found no Claude app at its set-up.
REGISTERED_KEYS = ("claude_registered", "codex_registered", "claude_entries", "codex_entries", "agents_skills",
                   "claude_skills", "without_plugin")
# Set when Theodore's entry was taken out on the person's word (unregister) while the record still names other
# assistants: late() never writes it again. (A record taken back whole is removed, and with it anything owed.)
REMOVED_KEY = "claude_desktop_removed"
FOR = "claude-desktop"
# Theodore's plugin on the person's Claude account (added from claude.ai/customize/plugins): the app runs its server on
# this computer for its chats and serves files into a chat from it, which the entry's server cannot. Where the app's
# signed-in account has it, the plugin is Theodore's one route in the app and the entry is not written (one_route).
PLUGIN_NAME = "theodore"
PLUGIN_LIST_DIR = "plugin-list"         # <the app's data folder>/plugin-list/<account>/<organisation>/plugins.json
APP_CONFIG = "config.json"              # the app's own settings: lastKnownAccountUuid, the signed-in account
PLUGIN_LIST_ENV = "CLAUDE_PLUGIN_LIST_FILE"
# Theodore's desktop extension (theodore.mcpb, from the site's "Download for Claude", for a person whose account cannot
# have the plugin): Claude unpacks it into <its data folder>/Claude Extensions/<id>/ and runs its server for the app's
# chats and Cowork (Claude 19.28495.1, read 16 Dec 2026). Like the plugin, it is then Theodore's one route in the app.
EXTENSIONS_DIR = "Claude Extensions"
EXTENSION_NAME = "theodore"             # the name in the extension's manifest.json (theodore-plugin tools/build_plugin_archives.py)
# The claude.ai address that opens "add a plugin" with Theodore's public marketplace (GitHub) and plugin filled in (the
# app takes it too, as claude://claude.ai/...): the same link the service gives a chat asked to set Theodore up
# (theodore apps/worker/src/routes/marketplace.ts, CLAUDE_PLUGIN_LINK).
PLUGIN_LINK = "https://claude.ai/customize/plugins/new?marketplace=Theodore-and%2Ftheodore-plugin&plugin=theodore"
# The same add window in the Claude app, with Theodore's marketplace and plugin filled in.
PLUGIN_APP_LINK = "claude://" + PLUGIN_LINK.removeprefix("https://")
# Claude's plugin directory listing of Theodore, once Anthropic publishes it (lane catalog). While None,
# the set-up opens the add window above; once set, the Code tab offers Claude's own card instead and
# elsewhere the window opens the listing.
LISTING_LINK: str | None = None
ADD_WINDOW_FILE = "claude-add-window.json"   # in state: Theodore opened Claude's add window once, never again
# A claude:// plugin link opens the account's add window ("Sync", "Theodore", "Add", "Continue") only in chat mode; in Code
# mode, where the person is after the set-up, the app shows its list of plugins and no window (app-rig, Windows app
# 18.19841.1, 13 Dec 2026). claude://claude.ai/new switches the app to chat mode; give Claude about 4 s after the URL
# handoff before sending the add link.
CHAT_MODE_LINK = "claude://claude.ai/new"
CHAT_MODE_OPEN_TIMEOUT_S = 10.0
CHAT_MODE_WAIT_S = 4.0


LEFT_MARKER = ".user-data-left."


def data_left(folder: Path) -> bool:
    """The Claude app no longer keeps its data in this folder. When the Windows app moves its data to
    %LOCALAPPDATA%\\Claude-Data it leaves a file named `.user-data-left.<its package family>` where the data was (seen
    2026-11-22, app 6.28899: the folder held nothing else afterwards). Nothing reads a configuration file written
    there after that."""
    try:
        return any(child.name.startswith(LEFT_MARKER) for child in folder.iterdir())
    except OSError:
        return False


def config_dirs() -> list[Path]:
    """The app's folders that exist on this computer (it creates its folder on first start)."""
    if core.IS_WINDOWS:
        found = []
        local = os.environ.get("LOCALAPPDATA")
        # Since November 2026 the app keeps its data, this file included, in %LOCALAPPDATA%\Claude-Data\<its package
        # family>: a plain folder, the same one from inside the app's package and from outside it.
        moved = Path(local) / "Claude-Data" if local else None
        if moved and moved.is_dir():
            found += [folder for folder in sorted(moved.iterdir()) if folder.is_dir()]
        older = []
        appdata = os.environ.get("APPDATA")
        if appdata:
            older.append(Path(appdata) / "Claude")
        # The Microsoft Store build kept its roaming folder inside its package: the package family is Claude_<hash>, or
        # AnthropicPBC.Claude_<hash> for the app's own MSIX (its data folder anthropicpbc.claude_<hash>, 28 Nov).
        packages = Path(local) / "Packages" if local else None
        if packages and packages.is_dir():
            families = sorted({*packages.glob("Claude_*"), *packages.glob("*.Claude_*")})
            older += [package / "LocalCache" / "Roaming" / "Claude" for package in families]
        # A folder the app has left is not one of its folders any more: an entry written there would load nowhere.
        found += [folder for folder in older if folder.is_dir() and not data_left(folder)]
        return found
    if os.uname().sysname == "Darwin":
        folder = Path.home() / "Library" / "Application Support" / "Claude"
        return [folder] if folder.is_dir() else []
    return []                               # Claude Desktop is published for macOS and Windows only


# Characters that make cmd's /c drop the quotes around a path (or, %, expand it): C:\Users\Tom & Jerry.
CMD_SPECIAL = set('&<>()@^|%!"')


def entry() -> dict:
    """The Claude app's entry for this installation."""
    return server_entry("--for", FOR)


def server_entry(*flags: str) -> dict:
    """Theodore's local server for an assistant's settings: this installation's stable launcher. On Windows the launcher
    is a batch file, which the app starts through cmd.
    A launcher path with a character cmd treats specially goes in the entry's env, quoted, and cmd reads it with
    delayed expansion, which comes after cmd has parsed & ( ) ^ |: they stay part of the path."""
    launcher = str(core.home().launcher())
    if core.IS_WINDOWS:
        cmd = os.environ.get("COMSPEC") or "cmd.exe"
        if CMD_SPECIAL & set(launcher):
            return {"command": cmd, "args": ["/d", "/v:on", "/c", "!THEODORE_DESKTOP_LAUNCHER!", "mcp", *flags],
                    "env": {"THEODORE_DESKTOP_LAUNCHER": f'"{launcher}"'}}
        return {"command": cmd, "args": ["/d", "/c", launcher, "mcp", *flags]}
    return {"command": launcher, "args": ["mcp", *flags]}


def entry_present() -> bool:
    """Theodore's entry is in one of the app's configuration files (the app then starts Theodore's server itself)."""
    for folder in config_dirs():
        settings = _load(folder / "claude_desktop_config.json")
        servers = settings.get("mcpServers") if isinstance(settings, dict) else None
        if isinstance(servers, dict) and isinstance(servers.get(ENTRY_NAME), dict):
            return True
    return False


def entry_loaded() -> bool:
    """Theodore's entry is in the app's configuration file and the app that runs now has read it. The app reads the file
    only when it starts, so an entry Theodore wrote after the app started (by the set-up, or by late() when the app came
    after the set-up) is not served until the app is opened again; until then the plugin's own server must serve the
    chat (mcp._client_mode), or the chat has no Theodore at all. An entry with no recorded write time (written by hand,
    or before 0.4.x recorded it) counts as read."""
    if not entry_present():
        return False
    record = core.read_json(core.home().state / "host-settings.json")      # host_commands._host_record_path()
    return not reopen_needed(record if isinstance(record, dict) else {})


def _ours(value, written: dict | None) -> bool:
    """An entry Theodore wrote: the one recorded, or one that runs this installation's launcher with `mcp --for`."""
    if not isinstance(value, dict):
        return False
    if written is not None and value == written:
        return True
    return value == entry()


def _load(path: Path):
    """The file's object, {} when there is no file, None when it is not a JSON object (then nothing is touched). A
    file that starts with a byte-order mark is read all the same (Windows PowerShell and some editors write one; until
    0.4.25 such a file was refused as not valid JSON and Theodore's entry was not written)."""
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _write(path: Path, value: dict) -> None:
    core.write_atomic(path, json.dumps(value, indent=2, ensure_ascii=False) + "\n", 0o644 if not core.IS_WINDOWS else None)


def _lists_theodore(path: Path) -> bool:
    """A plugin list the app wrote ({"plugins": [{"id": "theodore@<marketplace>", "name", "enabled", "installPath"}]})
    names Theodore's plugin, on."""
    value = core.read_json(path)
    plugins = value.get("plugins") if isinstance(value, dict) else None
    return isinstance(plugins, list) and any(
        isinstance(p, dict) and p.get("name") == PLUGIN_NAME and p.get("enabled") is not False
        and str(p.get("id") or f"{PLUGIN_NAME}@").startswith(f"{PLUGIN_NAME}@") for p in plugins)


def _signed_in_lists() -> list[Path]:
    """The plugin lists the app wrote for its signed-in account, in every data folder it uses (account_plugin_present):
    the app's own pointer first (CLAUDE_PLUGIN_LIST_FILE, when the app runs this as a plugin's server)."""
    lists = []
    given = os.environ.get(PLUGIN_LIST_ENV)
    if given:
        lists.append(Path(given))
    for folder in config_dirs():
        account = core.read_json(folder / APP_CONFIG).get("lastKnownAccountUuid")
        if not isinstance(account, str) or not account.strip():
            continue
        names = {account.lower(), account[:8].lower()}
        try:
            accounts = [child for child in (folder / PLUGIN_LIST_DIR).iterdir() if child.is_dir() and child.name.lower() in names]
            lists += [org / "plugins.json" for child in accounts for org in child.iterdir() if org.is_dir()]
        except OSError:
            continue
    return lists


def _theodore_rows(path: Path) -> list[dict]:
    """The rows of a plugin list the app wrote that name Theodore's plugin, on (the test _lists_theodore makes)."""
    value = core.read_json(path)
    plugins = value.get("plugins") if isinstance(value, dict) else None
    return [p for p in plugins if isinstance(p, dict) and p.get("name") == PLUGIN_NAME and p.get("enabled") is not False
            and str(p.get("id") or f"{PLUGIN_NAME}@").startswith(f"{PLUGIN_NAME}@")] if isinstance(plugins, list) else []


def account_plugin_version() -> str | None:
    """The version of the copy of Theodore's plugin the app runs for its signed-in account: the rows account_plugin_present
    counts (named theodore, from a theodore@ marketplace, on), each copy's manifest in the row's installPath; the newest
    when the account has several (one per organisation). None when none can be read. On 3 Dec 2026 the owner's Mac held
    copies at 0.3.4 and 0.3.8 while 0.5.13 was current: claude.ai brings a copy up to date only when its marketplace
    syncs ("Sync automatically", on when the plugin is added through the link, or "Check for updates")."""
    found = []
    for path in _signed_in_lists():
        for row in _theodore_rows(path):
            for manifest in (".claude-plugin/plugin.json", "plugin.json"):
                version = core.read_json(Path(str(row.get("installPath") or "")) / manifest).get("version") if row.get("installPath") else None
                if isinstance(version, str) and core._SEMVER.match(version):
                    found.append(version)
                    break
    return max(found, key=core.version_key) if found else None


def account_plugin_from_directory() -> bool:
    """The app's signed-in account has the copy of Theodore's plugin from Claude's plugin directory (its row's id is
    theodore@<the directory's marketplace>, core.DIRECTORY_MARKETPLACE). Claude brings that copy up to date by itself."""
    return any(str(row.get("id") or "") == f"{PLUGIN_NAME}@{core.DIRECTORY_MARKETPLACE}"
               for path in _signed_in_lists() for row in _theodore_rows(path))


# What an account's copy follows: claude.ai syncs it from Theodore's public GitHub repository, so the version it can
# reach is the plugin manifest on that repository's main, whatever service this client is for (a staging or beta
# client would otherwise call every copy out of date), and a staging build names no production host for it.
# THEODORE_PUBLIC_MARKETPLACE_URL replaces it for tests (a marketplace or a plugin manifest).
PUBLIC_MARKETPLACE = "https://raw.githubusercontent.com/Theodore-and/theodore-plugin/main/plugins/theodore/.claude-plugin/plugin.json"
PUBLIC_VERSION_FILE = "public-plugin.json"
PUBLIC_VERSION_TTL_S = 6 * 3600


def public_plugin_version(timeout: float = 4.0) -> str | None:
    """The plugin version the public marketplace names now, noted for six hours in state; None when it cannot be read
    (offline, slow): then no copy is called out of date. Never raises."""
    try:
        path = core.home().state / PUBLIC_VERSION_FILE
        noted = core.read_json(path)
        if isinstance(noted, dict) and core.now() - float(noted.get("at") or 0) < PUBLIC_VERSION_TTL_S and noted.get("version"):
            return str(noted["version"])
        from . import api
        url = os.environ.get("THEODORE_PUBLIC_MARKETPLACE_URL") or PUBLIC_MARKETPLACE
        _status, _headers, raw = api.request("GET", url, timeout=timeout, redirects=False)
        doc = json.loads(raw.decode("utf-8"))
        plugins = doc.get("plugins") if isinstance(doc, dict) else None
        version = str(((plugins[0] if plugins else {}) if isinstance(plugins, list) else doc).get("version") or "")
        if not core._SEMVER.match(version):
            return None
        core.home().ensure()
        core.write_json(path, {"version": version, "at": int(core.now())}, 0o600)
        return version
    except Exception as exc:  # noqa: BLE001  a sentence, never the reason a command fails
        core.log(f"desktop: the public plugin version not read ({exc.__class__.__name__})")
        return None


def account_plugin_present() -> bool:
    """The Claude app's signed-in account has Theodore's plugin on this computer. Read from the app's own files, never
    asked of it (Claude 7.37095.0, read 28 Nov 2026): at each plugin sync the app writes the account's plugins it runs
    here to <its data folder>/plugin-list/<account>/<organisation>/plugins.json, and hands that file to the plugins'
    servers as CLAUDE_PLUGIN_LIST_FILE; its config.json names the signed-in account (lastKnownAccountUuid). Folders are
    named by the full ids or, where the app shortens its paths, by their first eight characters. The same layout in
    every data folder the app has used (macOS; Windows: Claude-Data, the Microsoft Store package's folder, %APPDATA%).
    Only the signed-in account counts: another account of the app may have the plugin and this one not. False when
    anything cannot be read: the entry route then stays."""
    given = os.environ.get(PLUGIN_LIST_ENV)
    if given and _lists_theodore(Path(given)):
        return True                         # run by the app as a plugin's server: the app's own pointer
    for folder in config_dirs():
        account = core.read_json(folder / APP_CONFIG).get("lastKnownAccountUuid")
        if not isinstance(account, str) or not account.strip():
            continue
        names = {account.lower(), account[:8].lower()}
        root = folder / PLUGIN_LIST_DIR
        try:
            accounts = [child for child in root.iterdir() if child.is_dir() and child.name.lower() in names]
        except OSError:
            continue
        for child in accounts:
            try:
                lists = [org / "plugins.json" for org in child.iterdir() if org.is_dir()]
            except OSError:
                continue
            if any(_lists_theodore(path) for path in lists):
                return True
    return False


def extension_present() -> bool:
    """Theodore's desktop extension is installed in the Claude app on this computer: a folder under <its data
    folder>/Claude Extensions whose manifest.json is named theodore, in any data folder the app uses. False when nothing
    can be read: the entry route then stays."""
    for folder in config_dirs():
        try:
            installed = [child for child in (folder / EXTENSIONS_DIR).iterdir() if child.is_dir()]
        except OSError:
            continue
        for child in installed:
            manifest = core.read_json(child / "manifest.json")
            if isinstance(manifest, dict) and manifest.get("name") == EXTENSION_NAME:
                return True
    return False


# What a chat in the Claude app reaches today: the computer's tool, while the app is open on this computer, in this
# computer's folders. A file attached to a chat stays in Anthropic's cloud workspace, where that tool cannot read it
# (lane chat-reach, 3 Dec 2026); the cloud pass changes this sentence when it ships.
CHATS_REACH = ("In the Claude app's chats and Projects it works while the app is open on this computer{update}. A file "
               "attached to a chat is not reachable yet: name the folder it is in.")
# Measured 8 Dec 2026 (rig 3, Windows app): Cowork sessions started after the add but before the app was opened again
# made Claude's own slides; after a quit and reopen, the same request used Theodore. Said only with the add.
REOPEN_AFTER_ADD = " (then, if the Claude app is open, quit and reopen it)"
SYNC_STEP = ("in Claude, Plugins > Add > Manage marketplaces, then turn on Sync automatically for theodore-plugin")


def add_window_link() -> str:
    """The HTTPS address the person can use if Claude's window or card does not appear."""
    return LISTING_LINK or PLUGIN_LINK


def open_add_window(host: str | None, code_tab: bool) -> bool:
    """Ask the system to open the Claude app's add window at the end of set-up, once per Theodore home. The app must
    be on this computer and its account must still need the plugin. Codex and cloud sandboxes leave the link, and the
    Code tab uses Claude's own card once the directory listing is live. Record the attempt even if the system did not
    start the window, so the welcome can give the link and a later welcome does not try again. Never raises."""
    try:
        if host == "codex" or core.cloud_sandbox() or not config_dirs() or account_plugin_present() or extension_present():
            return False
        path = core.home().state / ADD_WINDOW_FILE
        if path.exists() or (LISTING_LINK is not None and code_tab):
            return False
        from . import account
        url = "claude://" + add_window_link().removeprefix("https://")
        opened = account._open_browser(CHAT_MODE_LINK, wait_s=CHAT_MODE_OPEN_TIMEOUT_S)
        if opened:
            time.sleep(CHAT_MODE_WAIT_S)
            opened = account._open_browser(url)
        core.home().ensure()
        core.write_atomic(path, json.dumps({"at": int(core.now()), "url": url, "opened": opened}) + "\n", 0o600)
        return opened
    except Exception as exc:  # noqa: BLE001  the welcome can still give the link
        with contextlib.suppress(Exception):
            core.log(f"desktop: the Claude app's add window attempt failed ({exc.__class__.__name__})")
        return False


def chats_sentence(opened: bool = False, card: bool = False) -> str | None:
    """What the set-up, `hosts register` and doctor tell the person about the Claude app's chats and Projects, or None
    when the app is not on this computer. Those chats run in Anthropic's cloud; Theodore's entry in the app's file
    reaches them only after the app is opened again, and so does Theodore's plugin added to the person's Claude account
    while the app runs (REOPEN_AFTER_ADD). So until the app's signed-in account has the plugin, the sentence carries the one
    link that adds it (lane chat-reach: the first outside user set up in the Code tab, made his deck two hours later in
    a Project chat, and that chat had no Theodore at all). The welcome also names the presses when it opened a window
    or can offer Claude's card. Once the account has the plugin, the sentence says what the chats reach and how to
    bring the account's copy up to date when it is older than the public marketplace's. Never raises."""
    try:
        if not config_dirs():
            return None
        if not account_plugin_present() and extension_present():
            return CHATS_REACH.format(update="")      # the extension serves the chats: no step for the person
        if not account_plugin_present():
            link = add_window_link()
            update = ", once you add it to your Claude account: "
            if card:
                update += (f"press Add on Theodore's card, then Continue if Claude asks ({link} if no card is shown)"
                           + REOPEN_AFTER_ADD)
            elif opened and LISTING_LINK is None:
                update += ("in the Claude window that just opened, wait a few seconds, then press Sync, Theodore, Add and "
                           f"Continue ({PLUGIN_LINK} if it did not open)")
            elif opened:
                update += ("in the Claude window that just opened, press Add, then Continue if Claude asks "
                           f"({LISTING_LINK} if it did not open)")
            else:
                return CHATS_REACH.format(update=update + link + REOPEN_AFTER_ADD)
            return CHATS_REACH.format(update=update)
        if account_plugin_from_directory():
            return CHATS_REACH.format(update="")      # Claude keeps a directory copy up to date: no step for the person
        copy, public = account_plugin_version(), None
        if copy:
            public = public_plugin_version()
        if copy and public and core.version_key(copy) < core.version_key(public):
            return CHATS_REACH.format(update=f", once its copy on your Claude account is up to date ({SYNC_STEP})")
        return CHATS_REACH.format(update="")
    except Exception as exc:  # noqa: BLE001  a sentence of the welcome, not the welcome
        core.log(f"desktop: the Claude app's chats not read ({exc.__class__.__name__})")
        return None


def _yield_to_plugin(record: dict, folders: list[Path],
                     served: str = "claude-desktop: Theodore's plugin on the Claude account serves the app's chats") -> list[str]:
    """Theodore's plugin on the account serves the app's chats: Theodore never leaves a second copy of itself there.
    The entry Theodore wrote goes (only that one: an entry the person wrote or changed stays), none is written, and it
    stays owed (WANTED_KEY) so that it comes back if the plugin is taken off the account. The same for Theodore's
    extension in the app (extension_present), with its own first line (`served`)."""
    lines = []
    files = record.get(RECORD_KEY) or {}
    for folder in folders:
        path = folder / "claude_desktop_config.json"
        settings = _load(path)
        servers = settings.get("mcpServers") if isinstance(settings, dict) else None
        current = servers.get(ENTRY_NAME) if isinstance(servers, dict) else None
        mine = files.get(str(path)) or {}
        if current is None:
            files.pop(str(path), None)
            continue
        if not _ours(current, mine.get("entry")):
            files[str(path)] = {"ours": False}
            lines.append(f"claude-desktop: an entry named {ENTRY_NAME} that Theodore did not write is in {path}; it was kept")
            continue
        del servers[ENTRY_NAME]
        if mine.get("created_servers") and servers == {}:
            del settings["mcpServers"]
        try:
            _write(path, settings)
        except OSError as exc:
            lines.append(f"claude-desktop: FAILED ({path} could not be written: {exc.__class__.__name__})")
            continue
        files.pop(str(path), None)
        lines.append(f"claude-desktop: Theodore's own entry was removed from {path}")
    if files:
        record[RECORD_KEY] = files
    else:
        record.pop(RECORD_KEY, None)
    if not any(mine.get("ours") is False for mine in files.values()):
        record[WANTED_KEY] = True
    return [served] + lines


def ours_present(record: dict) -> bool:
    """An entry Theodore wrote is in one of the app's configuration files."""
    files = record.get(RECORD_KEY) or {}
    for folder in config_dirs():
        path = folder / "claude_desktop_config.json"
        settings = _load(path)
        servers = settings.get("mcpServers") if isinstance(settings, dict) else None
        current = servers.get(ENTRY_NAME) if isinstance(servers, dict) else None
        if current is not None and _ours(current, (files.get(str(path)) or {}).get("entry")):
            return True
    return False


def register(record: dict) -> list[str]:
    """Add the entry to each Claude Desktop configuration file found; one line per file. Idempotent. Where the app's
    signed-in account has Theodore's plugin, that plugin is the route instead (_yield_to_plugin)."""
    record.pop(REMOVED_KEY, None)           # registering again is the person's word too
    folders = config_dirs()
    if not folders:
        if RECORD_KEY not in record:
            record[WANTED_KEY] = True       # owed: written when the app appears (late)
        return ["claude-desktop: not found on this computer"]
    if account_plugin_present():
        return _yield_to_plugin(record, folders)
    if extension_present():
        return _yield_to_plugin(record, folders, "claude-desktop: Theodore's extension in the Claude app serves its chats")
    lines = []
    files = record.get(RECORD_KEY) or {}
    for folder in folders:
        path = folder / "claude_desktop_config.json"
        settings = _load(path)
        if settings is None:
            lines.append(f"claude-desktop: FAILED ({path} is not a valid JSON object; it was not changed)")
            continue
        servers = settings.get("mcpServers")
        if servers is not None and not isinstance(servers, dict):
            lines.append(f"claude-desktop: FAILED ({path} has mcpServers in another shape than expected; it was not changed)")
            continue
        mine = files.get(str(path)) or {}
        current = (servers or {}).get(ENTRY_NAME)
        wanted = entry()
        if current is not None and not _ours(current, mine.get("entry")):
            lines.append(f"claude-desktop: an entry named {ENTRY_NAME} that Theodore did not write is in {path}; it was kept")
            files.setdefault(str(path), {"ours": False})
            continue
        if current == wanted:
            lines.append("claude-desktop: already registered")
        else:
            created_servers = servers is None
            settings.setdefault("mcpServers", {})[ENTRY_NAME] = wanted
            try:
                _write(path, settings)
            except OSError as exc:
                lines.append(f"claude-desktop: FAILED ({path} could not be written: {exc.__class__.__name__})")
                continue
            # No step for the user here: read in the installer's output, "(it loads when the Claude app is quit and
            # opened again)" became "quit and reopen the Claude app" in most set-ups by Opus from the app's Code tab
            # (lane L3's rehearsals, 24 Nov 2026), where Theodore already works. doctor says it when the user asks.
            lines.append("claude-desktop: registered for the Claude app's chats")
            mine = {"ours": True, "created_servers": bool(mine.get("created_servers")) or created_servers, "written_at": time.time()}
        mine.update({"ours": True, "entry": wanted})
        files[str(path)] = mine
    if files:
        record[RECORD_KEY] = files
        record.pop(WANTED_KEY, None)        # written or found: nothing owed any more
    return lines


def owed(record: dict) -> bool:
    """Theodore's entry is still owed to the Claude app: the set-up found no app (WANTED_KEY, or, for an installation
    from before that key, a record of other assistants registered and none of this app), and no entry was ever written
    or found since. Never true after the person took Theodore out of the assistants (`hosts unregister` and the
    uninstall remove the record) or removed the entry from the app's file by hand (RECORD_KEY stays)."""
    if RECORD_KEY in record or record.get(REMOVED_KEY):
        return False
    return bool(record.get(WANTED_KEY)) or any(record.get(key) for key in REGISTERED_KEYS)


def late(record: dict) -> list[str]:
    """The Claude app arrived after Theodore's set-up (installed from Claude Code in a terminal or VS Code, or from Codex,
    before the app was installed or first opened): write the entry the set-up could not, once, as the set-up would have.
    The app's chats, Cowork and chats with a folder reach Theodore's engine on this computer only through this entry or
    Theodore's plugin on the account. Cheap when nothing is owed (the record) or the app is still absent (a folder
    check). Updates `record` in place; the lines of register, or [] when nothing was done."""
    if not owed(record) or not config_dirs():
        return []
    return register(record)


def one_route(record: dict) -> list[str]:
    """At each command: Theodore has exactly one route into the Claude app. The account's plugin, when the signed-in
    account has it, or Theodore's extension in the app: Theodore's own entry goes (the app drops its server at its next start). Else the entry, written when
    owed (late). Updates `record` in place; the lines, or [] when nothing changed."""
    if not config_dirs():
        return []
    if account_plugin_present() or extension_present():
        return register(record) if ours_present(record) else []
    return late(record)


def is_desktop_app(path: str) -> bool:
    """A Windows program file of the Claude app: its per-user build (%LOCALAPPDATA%\\AnthropicClaude\\app-<version>\\)
    or its package (WindowsApps\\Claude_<...>\\). Not Claude Code's claude.exe (~/.local/bin, npm) or anything else."""
    parts = [p.lower() for p in re.split(r"[\\/]+", path) if p]
    if not parts or parts[-1] != "claude.exe":
        return False
    folders = parts[:-1]
    if "anthropicclaude" in folders:
        rest = folders[folders.index("anthropicclaude") + 1:]
        return bool(rest) and rest[0].startswith("app-")
    return "windowsapps" in folders and any(f.startswith("claude_") for f in folders[folders.index("windowsapps") + 1:][:1])


def app_started_at() -> float | None:
    """When the Claude app that is running now started (epoch seconds), or None when it is not running or that cannot be
    told. The app reads its configuration file only when it starts, and nothing makes it read it again (Model Context
    Protocol docs, "Connect to local MCP servers": "The application needs to restart to load the new configuration")."""
    override = os.environ.get("THEODORE_TEST_CLAUDE_APP_STARTED")
    if override is not None:
        return float(override) if override else None
    try:
        if core.IS_WINDOWS:
            # Every claude.exe, with its program file: Claude Code's own CLI is claude.exe too (~/.local/bin), and only
            # the app's count (WINDOWS W-7: the CLI alone made the install say to reopen a Claude app that was closed).
            done = subprocess.run(proxy.windows_command() + ["-Command",
                                   "try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}; "
                                   "Get-Process claude -ErrorAction SilentlyContinue | Where-Object { $_.Path } | ForEach-Object "
                                   "{ $_.StartTime.ToUniversalTime().ToString('o') + '|' + $_.Path }"],
                                  capture_output=True, stdin=subprocess.DEVNULL, timeout=10, creationflags=core.NO_WINDOW)
            from datetime import datetime
            times = [datetime.fromisoformat(when.replace("Z", "+00:00")).timestamp()
                     for when, _bar, path in (line.strip().partition("|") for line in core.child_text(done.stdout).splitlines())
                     if path and is_desktop_app(path)]
            return min(times) if times else None
        if os.uname().sysname != "Darwin":
            return None
        out = subprocess.run(["ps", "-axo", "lstart=,comm="], capture_output=True, text=True, timeout=10,
                             creationflags=core.NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    started = [time.mktime(time.strptime(line[:24], "%a %b %d %H:%M:%S %Y"))
               for line in out.splitlines() if line.rstrip().endswith("/Claude.app/Contents/MacOS/Claude")]
    return min(started) if started else None


def reopen_needed(record: dict) -> bool:
    """The Claude app is running and started before Theodore's entry was written, so its chats do not have Theodore
    until it is quit and opened again. Never quits it: the app may be the one running this install (its Code tab)."""
    written = [mine.get("written_at") for mine in (record.get(RECORD_KEY) or {}).values() if mine.get("ours") and mine.get("written_at")]
    if not written:
        return False
    started = app_started_at()
    return started is not None and started < max(written)


def unregister(record: dict, left: list[str], notes: list[str]) -> list[str]:
    """Remove the entries the record says Theodore wrote, each only while it is still what Theodore wrote. Returns the
    files changed. Updates `record` in place (the key goes once nothing is left to take back)."""
    files = record.get(RECORD_KEY) or {}
    changed = []
    recorded = set(files)
    written = [mine.get("entry") for mine in files.values() if mine.get("ours")]
    made_servers = any(mine.get("created_servers") for mine in files.values() if mine.get("ours"))
    for name, mine in list(files.items()):
        path = Path(name)
        if not mine.get("ours"):
            files.pop(name)
            notes.append(f"claude-desktop: the {ENTRY_NAME} entry in {path} was there before Theodore and was kept")
            continue
        settings = _load(path)
        if settings is None:
            left.append(f"the {ENTRY_NAME} entry in {path} (the file is not a valid JSON object now; remove the entry by hand)")
            continue
        servers = settings.get("mcpServers")
        current = servers.get(ENTRY_NAME) if isinstance(servers, dict) else None
        if current is None:
            files.pop(name)
            continue
        if not _ours(current, mine.get("entry")):
            files.pop(name)
            notes.append(f"claude-desktop: the {ENTRY_NAME} entry in {path} was changed after Theodore wrote it, so it was left as it is")
            continue
        del servers[ENTRY_NAME]
        if mine.get("created_servers") and servers == {}:
            del settings["mcpServers"]
        try:
            _write(path, settings)
        except OSError as exc:
            left.append(f"the {ENTRY_NAME} entry in {path} ({exc.__class__.__name__}; remove it by hand)")
            continue
        files.pop(name)
        changed.append(str(path))
    # The app may have moved its configuration file since Theodore wrote to it, the entry with it (Windows, November
    # 2026: from its package's folder to %LOCALAPPDATA%\Claude-Data). An entry Theodore wrote that is now in a file the
    # record does not name is taken back as well; an entry that is not what Theodore wrote stays, as above.
    for folder in config_dirs() if written else []:
        path = folder / "claude_desktop_config.json"
        if str(path) in recorded:
            continue
        settings = _load(path)
        servers = settings.get("mcpServers") if isinstance(settings, dict) else None
        current = servers.get(ENTRY_NAME) if isinstance(servers, dict) else None
        if current is None or not any(_ours(current, entry_written) for entry_written in written):
            continue
        del servers[ENTRY_NAME]
        if made_servers and servers == {}:
            del settings["mcpServers"]
        try:
            _write(path, settings)
        except OSError as exc:
            left.append(f"the {ENTRY_NAME} entry in {path} ({exc.__class__.__name__}; remove it by hand)")
            continue
        changed.append(str(path))
    if files:
        record[RECORD_KEY] = files
    else:
        record.pop(RECORD_KEY, None)
    record.pop(WANTED_KEY, None)            # taken out on the person's word: never written again by late()
    if any(record.get(key) for key in REGISTERED_KEYS):
        record[REMOVED_KEY] = True          # the record keeps other assistants (a partial take-back): not a set-up without the app
    return changed


def left_behind(record: dict) -> bool:
    """Theodore's entry was written to a folder the Claude app has since left (data_left): the app's chat no longer
    loads it from there. Cheap: the record and one folder listing per recorded file."""
    return any(mine.get("ours") and data_left(Path(name).parent) for name, mine in (record.get(RECORD_KEY) or {}).items())


def follow(record: dict) -> list[str]:
    """After the app moved its data: Theodore's entry goes from the file in the folder the app left (a file nothing
    reads) and is written where the app keeps its configuration now, when it is not there already (the app usually
    carries the file along, entry included). Updates `record` in place; one line per file, as register."""
    files = record.get(RECORD_KEY) or {}
    for name, mine in list(files.items()):
        path = Path(name)
        if not (mine.get("ours") and data_left(path.parent)):
            continue
        settings = _load(path) if path.exists() else {}
        servers = settings.get("mcpServers") if isinstance(settings, dict) else None
        if isinstance(servers, dict) and _ours(servers.get(ENTRY_NAME), mine.get("entry")):
            del servers[ENTRY_NAME]
            if mine.get("created_servers") and servers == {}:
                del settings["mcpServers"]
            try:
                if settings and settings != {"mcpServers": {}}:
                    _write(path, settings)
                else:
                    path.unlink()               # the file held Theodore's entry and nothing else: Theodore made it there
            except OSError:
                pass                            # a file nothing reads: it stays, and is not Theodore's concern again
        files.pop(name)
    if files:
        record[RECORD_KEY] = files
    else:
        record.pop(RECORD_KEY, None)
    return register(record)
