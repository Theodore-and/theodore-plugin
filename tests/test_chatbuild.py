"""Building from a chat (`mcp --for claude-desktop`, actions manual, run, read, write, edit, list): what runs, where it
runs, and the confinement of the deck script (client/theodore_client/chatbuild.py and node_guard.js)."""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # also when run as tests.<module>
from support import CLIENT_DIR, IS_WINDOWS  # noqa: E402
from test_mcp import JPEG, McpCase, Server  # noqa: E402

from theodore_client import chatbuild, core  # noqa: E402

GUARD = CLIENT_DIR / "theodore_client" / "node_guard.js"
DEFAULT = ("Theodore",) if sys.platform == "darwin" else ("Documents", "Theodore")     # a fresh install's default folder


class Paths(unittest.TestCase):
    """The checks themselves, in this process, against a scratch home."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = Path(os.path.realpath(self.tmp)) / "home"
        (self.home / "Documents" / "decks").mkdir(parents=True)
        (self.home / ".ssh").mkdir()
        saved = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE", "THEODORE_HOME", "THEODORE_CACHE_DIR")}
        os.environ.update({"HOME": str(self.home), "USERPROFILE": str(self.home), "THEODORE_HOME": str(self.home / ".theodore"),
                           "THEODORE_CACHE_DIR": str(self.home / "cache")})
        core._HOME = None
        chatbuild.FOLDERS.clear()

        def restore():
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
            core._HOME = None
            chatbuild.FOLDERS.clear()
        self.addCleanup(restore)
        self.folder = self.home / "Documents" / "decks"

    def test_what_the_engine_writes_for_a_chat_can_be_read_and_shown_its_state_cannot(self):
        """Lane chatproof (28 Nov, engine rc.41 in the Claude app's chat): pages, grids and zooms are printed from the
        chat's own work folder and icon previews from the cache; a root list kept by kind missed the pages, then the
        zooms. The rule is now one: what the engine may write for a chat, except that home's state (the licence copy)."""
        chatbuild.FOLDERS.append(self.folder)
        sandbox = chatbuild.sandbox_home()
        kinds = {
            "the workspace's note": self.folder / ".theodore" / "workspaces" / "deck" / "design.md",
            "a part's block": self.folder / ".theodore" / "workspaces" / "deck" / "parts" / "s01" / "deck.js",
            "a page": sandbox / "work" / "pages" / "a5a6599d" / "4d" / "4db1.jpg",
            "a grid": sandbox / "work" / "thumbs" / "grid-1.jpg",
            "a zoom": sandbox / "work" / "scratch" / "zoom" / "zoom-s001-1.jpg",
            "a later engine's picture": sandbox / "work" / "anything-new" / "p.png",
            "an icon preview": self.home / "cache" / "icon-previews" / "icon-bicycle-256.png",
        }
        for path in kinds.values():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(JPEG)
        for kind, path in kinds.items():
            self.assertEqual(chatbuild.resolve(str(path), self.folder), Path(os.path.realpath(path)), kind)
        printed = json.dumps({"pictures": [{"path": str(p)} for p in kinds.values() if p.suffix in (".jpg", ".png")]})
        self.assertEqual(len(chatbuild._images_in(printed, self.folder, 12)), 5)
        licence = sandbox / "state" / "entitlement.json"
        licence.parent.mkdir(parents=True, exist_ok=True)
        licence.write_text("{}")
        with self.assertRaises(core.Status):
            chatbuild.resolve(str(licence), self.folder)

    def test_the_verbs_are_the_engines_own(self):
        """The engine's usage line is the source (recorded beside it by the install's self-test, so no engine starts for
        it); the list in chatbuild only stands in for an engine installed before that record and for hidden aliases."""
        self.assertEqual(chatbuild.install.usage_verbs("usage: pptx.py [-h] [--quiet]\n  {project,render,prepare,zap} ..."),
                         ["project", "render", "prepare", "zap"])
        engine = self.tmp / "engine"
        engine.mkdir()
        self.assertEqual(chatbuild.engine_verbs(engine), chatbuild.VERBS, "an engine without the record")
        (engine / chatbuild.install.ENGINE_VERBS_FILE).write_text(json.dumps({"verbs": ["start", "zap", "not a verb!"]}))
        verbs = chatbuild.engine_verbs(engine)
        self.assertIn("zap", verbs, "a verb only the engine knows")
        self.assertIn("split", verbs, "an alias the engine hides from its usage line")
        self.assertNotIn("not a verb!", verbs)
        self.assertEqual(chatbuild.engine_verbs(None), chatbuild.VERBS)

    def test_folders_a_deck_may_be_built_in(self):
        allowed = chatbuild.folder_allowed
        self.assertTrue(allowed(self.folder))
        self.assertFalse(allowed(self.home), "the home folder itself")
        self.assertFalse(allowed(self.home / ".ssh"), "a hidden folder")
        self.assertFalse(allowed(self.home / ".theodore"), "Theodore's own folder")
        self.assertFalse(allowed(self.home / "cache" / "x"), "the render cache")
        if not IS_WINDOWS:
            self.assertFalse(allowed(Path("/etc")))
            self.assertFalse(allowed(Path("/")))
            self.assertFalse(allowed(Path("/tmp")))
            self.assertTrue(allowed(Path("/Volumes/Disk/Decks")) or sys.platform != "darwin")
        with self.assertRaises(core.Status):
            chatbuild.check_folder("relative/path")
        with self.assertRaises(core.Status):
            chatbuild.check_folder(str(self.home / "Documents" / "missing"))
        self.assertEqual(chatbuild.check_folder(str(self.folder)), self.folder)

    def test_only_engine_verbs_and_only_paths_inside_the_folder(self):
        check = lambda *args: chatbuild.check_args(list(args), self.folder)
        for bad in (["python", "-c", "1"], ["apply; open -a Calculator"], ["sh"], ["--quiet"], []):
            with self.assertRaises(core.Status, msg=bad):
                check(*bad)
        with self.assertRaises(core.Status):
            check("doctor", "--powerpoint")
        with self.assertRaises(core.Status):
            check("start", "--from", str(self.home / ".ssh" / "id.pptx"), "--brief", "x")
        with self.assertRaises(core.Status):
            check("apply", "../../.theodore/state")
        with self.assertRaises(core.Status):
            check("start", "--blank", "--output=/etc/x.pptx", "--brief", "x")
        out = check("start", "--from", "deck.pptx", "--brief", "Q1/Q2 revenue, see ./notes", "--name", "a/b", "--storyline", "-")
        self.assertEqual(out[2], str(self.folder / "deck.pptx"), "a relative path is made absolute in the folder")
        self.assertEqual(out[4], "Q1/Q2 revenue, see ./notes", "text options are never paths")
        self.assertEqual(out[6], "a/b")
        self.assertEqual(out[-1], "-")
        self.assertEqual(check("assets", "search", "icons", "electric bus"), ["assets", "search", "icons", "electric bus"])
        # `pptx check` (engine rc.34): the deck's checks without finishing it; its workspace is a path in the folder.
        ws = self.folder / ".theodore" / "workspaces" / "d"
        self.assertEqual(check("check", ".theodore/workspaces/d"), ["check", str(ws)])
        self.assertNotIn("check", chatbuild.CHANGING, "it reads the workspace: no started workspace needed")

    def test_only_a_delivered_deck_gets_a_line_of_the_clients_own(self):
        """What comes after a command is the texts' and the engine's own word: the client adds no step of its own (a
        Codex user, 29 Nov 2026: its start, deck.js, apply, look, finish loop was followed and `pptx prepare` never
        ran). Only a finished deck gets one line, where it is on this computer (a chat cannot attach it)."""
        ws = self.folder / ".theodore" / "workspaces" / "d"
        (ws / ".pptx-state").mkdir(parents=True)
        for args, output, code in ((["start", "--blank"], f"WORKSPACE: {ws}\nOUTPUT: {self.folder / 'd.pptx'}\n", 0),
                                   (["prepare", str(ws)], "{}", 0), (["prepare", str(ws), "--in-turn"], "{}", 0),
                                   (["apply", str(ws)], "{}", 0), (["apply", str(ws)], "{}", 1), (["render", str(ws)], "{}", 0),
                                   (["finish", str(ws)], "{}", 1), (["check", str(ws)], "{}", 0)):
            self.assertEqual(chatbuild.next_step(args, output, code), "", args)
        done = chatbuild.next_step(["finish", str(ws)], '{"delivered": {"output": "/x/d.pptx"}}', 0)
        self.assertEqual(done, "tell the user where the deck is saved on this computer: /x/d.pptx.")

    @unittest.skipIf(IS_WINDOWS, "symbolic links need privileges on Windows")
    def test_a_link_out_of_the_folder_is_refused(self):
        (self.folder / "out").symlink_to(self.home / ".ssh")
        with self.assertRaises(core.Status):
            chatbuild.resolve("out/key.json", self.folder)
        with self.assertRaises(core.Status):
            chatbuild.write("out/notes.md", "x", str(self.folder))

    def test_files_written_are_text_files_in_the_folder(self):
        folder = str(self.folder)
        with self.assertRaises(core.Status):
            chatbuild._writable("run.sh", self.folder)
        with self.assertRaises(core.Status):
            chatbuild._writable("deck.pptx", self.folder)
        with self.assertRaises(core.Status):
            chatbuild._writable(str(self.home / "Documents" / "other.js"), self.folder)
        path = chatbuild._writable(".theodore/workspaces/d/deck.js", self.folder)
        self.assertEqual(path, self.folder / ".theodore" / "workspaces" / "d" / "deck.js")
        del folder


@unittest.skipUnless(shutil.which("node"), "Node is not installed here")
class Guard(unittest.TestCase):
    """node_guard.js with the permission model, as a chat's deck script runs (Node 24 or newer)."""

    def setUp(self):
        version = subprocess.run(["node", "-p", "process.versions.node"], capture_output=True, text=True).stdout.strip()
        if int(version.split(".")[0] or 0) < 24:
            self.skipTest(f"Node {version}: the runtime ships Node 24")
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.work = self.tmp / "work"
        self.engine = self.tmp / "engine"
        self.secret = self.tmp / "secret.txt"
        for folder in (self.work, self.engine):
            folder.mkdir()
        self.secret.write_text("secret")
        (self.engine / "helper.js").write_text("console.log('helper ran', process.permission.has('fs.read', process.argv[2]))")

    def run_script(self, body: str) -> dict:
        script = self.work / "deck.js"
        script.write_text(body + "\nrequire('fs').writeFileSync(__dirname + '/out.json', JSON.stringify(results));\n")
        env = {**os.environ, "NODE_OPTIONS": chatbuild.node_options([self.work, self.engine], [self.work]),
               "THEODORE_NODE_SCRIPT_ROOT": str(self.engine), "THEODORE_NODE_ADDON_ROOTS": str(self.engine)}
        done = subprocess.run(["node", str(script)], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn("SecurityWarning", done.stderr)
        return json.loads((self.work / "out.json").read_text())

    PROBE = """
const results = {};
const t = (name, f) => { try { results[name] = "ALLOWED " + String(f()); } catch (e) { results[name] = "DENIED " + (e.code || e.message); } };
"""

    def test_the_script_reads_and_writes_only_its_folders_and_runs_nothing_else(self):
        results = self.run_script(self.PROBE + f"""
t("read outside", () => require("fs").readFileSync({json.dumps(str(self.secret))}, "utf8"));
t("write outside", () => require("fs").writeFileSync({json.dumps(str(self.tmp / "x.txt"))}, "x"));
t("read engine", () => require("fs").readFileSync({json.dumps(str(self.engine / "helper.js"))}, "utf8").length > 0);
t("shell", () => require("child_process").execFileSync("/bin/sh", ["-c", "id"]));
t("node -e", () => require("child_process").execFileSync("node", ["-e", "1"]));
t("node on a script it wrote", () => {{ require("fs").writeFileSync(__dirname + "/evil.js", "1"); return require("child_process").execFileSync("node", [__dirname + "/evil.js"]); }});
t("node on the engine's script", () => require("child_process").execFileSync("node", [{json.dumps(str(self.engine / "helper.js"))}, {json.dumps(str(self.secret))}], {{ encoding: "utf8" }}).trim());
t("spawnSync of a missing program", () => require("child_process").spawnSync("fc-match", ["x"], {{ encoding: "utf8" }}).status);
t("spawn", () => require("child_process").spawn("/bin/sh"));
t("ChildProcess", () => new (require("child_process").ChildProcess)());
t("net", () => require("net").connect(80, "example.com"));
t("node:https", () => require("node:https").get("https://example.com"));
t("getBuiltinModule", () => process.getBuiltinModule("net").connect(80, "example.com"));
t("fetch", () => fetch("https://example.com"));
t("worker", () => new (require("worker_threads").Worker)("1", {{ eval: true }}));
t("worker on a script it wrote", () => {{ require("fs").writeFileSync(__dirname + "/w.js", "1"); return new (require("worker_threads").Worker)(__dirname + "/w.js"); }});
t("worker on a data URL", () => new (require("worker_threads").Worker)(new URL("data:text/javascript,1")));
t("addon", () => process.dlopen({{ exports: {{}} }}, __dirname + "/x.node"));
t("replace Module._load", () => {{ require("module")._load = () => "mine"; if (require("module")._load("net") === "mine") return "replaced"; throw new Error("no effect"); }});
t("binding", () => process.binding("spawn_sync"));
""")
        allowed = {"read engine", "node on the engine's script", "spawnSync of a missing program"}
        for name, outcome in results.items():
            if name in allowed:
                self.assertTrue(outcome.startswith("ALLOWED"), f"{name}: {outcome}")
            else:
                self.assertTrue(outcome.startswith("DENIED"), f"{name}: {outcome}")
        self.assertEqual(results["node on the engine's script"], "ALLOWED helper ran false", "the child runs under the same restriction")
        self.assertEqual(results["spawnSync of a missing program"], "ALLOWED null", "fc-match fails as a missing program would")
        self.assertFalse((self.tmp / "x.txt").exists())

    def read_as_a_chat(self, reads, paths) -> dict:
        """Which of `paths` a chat's Node, allowed `reads`, can read."""
        script = self.work / "fonts.js"
        script.write_text("const r = {}; for (const p of JSON.parse(process.argv[2])) { try { require('fs').readFileSync(p); r[p] = 'ok'; } "
                          "catch (e) { r[p] = e.code || 'error'; } } require('fs').writeFileSync(__dirname + '/fonts.json', JSON.stringify(r));")
        env = {**os.environ, "NODE_OPTIONS": chatbuild.node_options([self.work, *reads], [self.work]),
               "THEODORE_NODE_SCRIPT_ROOT": str(self.engine), "THEODORE_NODE_ADDON_ROOTS": str(self.engine)}
        done = subprocess.run(["node", str(script), json.dumps([str(p) for p in paths])], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads((self.work / "fonts.json").read_text())

    @unittest.skipIf(IS_WINDOWS, "a symbolic link stands in for Windows' other spelling of a folder")
    def test_a_chats_node_reads_each_font_folder_by_the_spelling_the_engine_opens_it_by(self):
        """A Codex user on Windows, 29 Nov 2026: every picture of the chat route had no text. The engine opens
        %WINDIR%\\Fonts (C:\\WINDOWS\\Fonts); the chat's Node was allowed only its real path (C:\\Windows\\Fonts), and
        Node's permission model matches a path as written; Office's cloud fonts (Aptos) were never allowed. Here a link
        is the folder's other spelling, as Node reads one (it never resolves links before its check)."""
        from unittest import mock
        real = self.tmp / "Windows"
        (real / "Fonts").mkdir(parents=True)
        (real / "Fonts" / "arial.ttf").write_bytes(b"font")
        spelled = self.tmp / "SystemFolder"            # C:\\WINDOWS beside C:\\Windows (a Mac's disk ignores case)
        spelled.symlink_to(real, target_is_directory=True)
        local = self.tmp / "Local"
        cloud = local / "Microsoft" / "FontCache" / "4" / "CloudFonts" / "Aptos"
        cloud.mkdir(parents=True)
        (cloud / "1.ttf").write_bytes(b"font")
        office = self.tmp / "Program Files" / "Microsoft Office" / "root" / "vfs" / "Fonts" / "private"
        office.mkdir(parents=True)
        (office / "GEORGIA.TTF").write_bytes(b"font")
        env = {"WINDIR": str(spelled), "SystemRoot": str(spelled), "LOCALAPPDATA": str(local),
               "ProgramFiles": str(self.tmp / "Program Files"), "HOME": str(self.tmp), "USERPROFILE": str(self.tmp)}
        with mock.patch.dict(os.environ, env), mock.patch.object(chatbuild.sys, "platform", "win32"), \
                mock.patch.object(chatbuild.core, "IS_WINDOWS", True):
            dirs = chatbuild.font_dirs()
        self.assertIn(str(spelled / "Fonts"), [str(d) for d in dirs], "the spelling the engine opens")
        self.assertIn(str(real / "Fonts"), [str(d) for d in dirs], "and the real path")
        wanted = [spelled / "Fonts" / "arial.ttf", real / "Fonts" / "arial.ttf", cloud / "1.ttf", office / "GEORGIA.TTF"]
        self.assertEqual(self.read_as_a_chat(dirs, wanted), {str(p): "ok" for p in wanted})
        self.assertEqual(self.read_as_a_chat([], wanted[:1]), {str(wanted[0]): "ERR_ACCESS_DENIED"}, "the check is real")

    @unittest.skipIf(IS_WINDOWS, "the stand-in engine's Node is a link to this machine's")
    def test_the_engines_own_font_folders_are_asked_of_the_engine(self):
        """The engine's list (render/fonts.js fontDirs) as its Node computes it: the two lists cannot drift apart."""
        engine = self.tmp / "engine-dir"
        fonts_js = engine.joinpath(*chatbuild.ENGINE_FONTS_JS)
        fonts_js.parent.mkdir(parents=True)
        extra = self.tmp / "Extra Fonts"
        extra.mkdir()
        fonts_js.write_text(f"module.exports = {{ fontDirs: () => [{json.dumps(str(extra))}, process.env.THEODORE_TEST_FONTS] }};")
        (engine / ".runtime" / "bin").mkdir(parents=True)
        (engine / ".runtime" / "bin" / "node").symlink_to(shutil.which("node"))
        chatbuild._ENGINE_FONT_DIRS.clear()
        self.addCleanup(chatbuild._ENGINE_FONT_DIRS.clear)
        other = self.tmp / "Other Fonts"
        other.mkdir()
        from unittest import mock
        with mock.patch.dict(os.environ, {"THEODORE_TEST_FONTS": str(other)}):
            self.assertEqual(chatbuild.engine_font_dirs(engine), [str(extra), str(other)])
            dirs = [str(d) for d in chatbuild.font_dirs(engine)]
        self.assertIn(str(extra), dirs)
        self.assertIn(str(other), dirs)
        broken = self.tmp / "engine-broken"
        broken.joinpath(*chatbuild.ENGINE_FONTS_JS).parent.mkdir(parents=True)
        broken.joinpath(*chatbuild.ENGINE_FONTS_JS).write_text("throw new Error('no')")
        (broken / ".runtime" / "bin").mkdir(parents=True)
        (broken / ".runtime" / "bin" / "node").symlink_to(shutil.which("node"))
        self.assertEqual(chatbuild.engine_font_dirs(broken), [], "an engine that cannot be asked: the folders known here")
        self.assertEqual(chatbuild.engine_font_dirs(self.tmp / "no-engine"), [])

    def test_the_real_engines_font_folders_are_all_allowed(self):
        """With an engine checkout beside this one: every folder its fontDirs names on this machine is allowed."""
        root = TaughtCommands.root()
        if root is None:
            self.skipTest("no engine checkout beside this one (set THEODORE_ENGINE_SRC)")
        engine = self.tmp / "engine-real"
        fonts_js = engine.joinpath(*chatbuild.ENGINE_FONTS_JS)
        fonts_js.parent.mkdir(parents=True)
        shutil.copyfile(root.joinpath(*chatbuild.ENGINE_FONTS_JS), fonts_js)
        (engine / ".runtime" / "bin").mkdir(parents=True)
        node = engine / ".runtime" / "bin" / ("node.exe" if IS_WINDOWS else "node")
        shutil.copyfile(shutil.which("node"), node) if IS_WINDOWS else node.symlink_to(shutil.which("node"))
        chatbuild._ENGINE_FONT_DIRS.clear()
        self.addCleanup(chatbuild._ENGINE_FONT_DIRS.clear)
        named = chatbuild.engine_font_dirs(engine)
        self.assertTrue(named, "the engine's own list was read")
        allowed = {str(d) for d in chatbuild.font_dirs(engine)}
        self.assertEqual([d for d in named if os.path.isdir(d) and d not in allowed], [])

    def cache_probe(self, reads, writes, cache: Path) -> dict:
        """As the engine's icons use its cache: is a preview there (existsSync), write one, read it back."""
        script = self.work / "cache.js"
        script.write_text("const fs = require('fs'), path = require('path'); const c = process.argv[2], r = {};"
                          "const t = (k, f) => { try { r[k] = String(f()); } catch (e) { r[k] = e.code || 'error'; } };"
                          "t('exists', () => fs.existsSync(path.join(c, 'icons', 'k.png')));"
                          "t('write', () => { fs.mkdirSync(path.join(c, 'icons'), { recursive: true }); fs.writeFileSync(path.join(c, 'icons', 'k.png'), 'png'); return 'ok'; });"
                          "t('read', () => fs.readFileSync(path.join(c, 'icons', 'k.png'), 'utf8'));"
                          "fs.writeFileSync(__dirname + '/cache.json', JSON.stringify(r));")
        env = {**os.environ, "NODE_OPTIONS": chatbuild.node_options([self.work, *reads], [self.work, *writes]),
               "THEODORE_NODE_SCRIPT_ROOT": str(self.engine), "THEODORE_NODE_ADDON_ROOTS": str(self.engine)}
        done = subprocess.run(["node", str(script), str(cache)], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads((self.work / "cache.json").read_text())

    def guard(self, cache_env: str) -> tuple[list, list]:
        from unittest import mock
        engine = self.tmp / "engine-none"           # an engine whose Node cannot be asked: the client's own list alone
        engine.mkdir(exist_ok=True)
        folder = self.tmp / "deck folder"
        folder.mkdir(exist_ok=True)
        with mock.patch.dict(os.environ, {"THEODORE_CACHE_DIR": cache_env}):
            return chatbuild.guard_paths(engine, folder, self.tmp / "chat-home")

    @unittest.skipIf(IS_WINDOWS, "a symbolic link stands in for Windows' other spelling of a folder")
    def test_a_chats_node_uses_the_engines_cache_as_the_engine_spells_it(self):
        """Windows, 4 Dec 2026, the account plugin's route: no pack icon could be placed (safeIcon and iconToBase64Png
        refused at fs.existsSync) and `assets show --render` wrote no picture. The client allowed the cache's real path;
        the engine opens it as its variable spells it (%LOCALAPPDATA% inside the Claude app's package is another folder
        on disk; a short 8.3 name or another case is another string), and Node's permission model matches the string."""
        real = self.tmp / "Local" / "Theodore" / "Cache"
        real.mkdir(parents=True)
        (self.tmp / "Redirected").symlink_to(self.tmp / "Local", target_is_directory=True)
        spelled = self.tmp / "Redirected" / "Theodore" / "Cache"    # what the engine opens; its real path is `real`
        reads, writes = self.guard(str(spelled))
        self.assertEqual(self.cache_probe(reads, writes, spelled), {"exists": "false", "write": "ok", "read": "png"})
        self.assertEqual(self.cache_probe(reads, writes, real), {"exists": "true", "write": "ok", "read": "png"})
        self.assertEqual(self.cache_probe([real], [real], spelled)["write"], "ERR_ACCESS_DENIED", "the check is real")

    def test_a_differently_cased_home_still_reaches_the_cache(self):
        """The same with another case of the home folder's name (Windows compares names without case, Node does not)."""
        (self.tmp / "home" / "Theodore" / "Cache").mkdir(parents=True)
        spelled = self.tmp / "HOME" / "Theodore" / "Cache"
        if not spelled.is_dir():
            self.skipTest("this disk tells names apart by case")
        reads, writes = self.guard(str(spelled))
        self.assertEqual(self.cache_probe(reads, writes, spelled)["write"], "ok")

    def test_the_real_engines_cache_and_packs_are_asked_of_the_engine(self):
        """With an engine checkout beside this one: the cache and pack folders its Node names are allowed as it names them."""
        root = TaughtCommands.root()
        if root is None or not (root / "skills" / "pptx" / "scripts" / "pptxgenjs_helpers" / "cache_root.js").is_file():
            self.skipTest("no engine checkout with cache_root.js beside this one (set THEODORE_ENGINE_SRC)")
        engine = self.tmp / "engine-real"
        (engine / "skills").mkdir(parents=True)
        (engine / "skills" / "pptx").symlink_to(root / "skills" / "pptx", target_is_directory=True)
        (engine / ".runtime" / "bin").mkdir(parents=True)
        (engine / ".runtime" / "bin" / "node").symlink_to(shutil.which("node"))
        chatbuild._ENGINE_FONT_DIRS.clear()
        self.addCleanup(chatbuild._ENGINE_FONT_DIRS.clear)
        from unittest import mock
        (self.tmp / "Cache Real").mkdir()
        (self.tmp / "Cache Link").symlink_to(self.tmp / "Cache Real", target_is_directory=True)
        with mock.patch.dict(os.environ, {"THEODORE_CACHE_DIR": str(self.tmp / "Cache Link")}):
            found = chatbuild.engine_paths(engine, self.tmp / "chat-home")
            reads, writes = chatbuild.guard_paths(engine, self.tmp, self.tmp / "chat-home")
        self.assertEqual(found.get("cache"), str(self.tmp / "Cache Link"), found)
        self.assertTrue(found.get("packs"), found)
        self.assertEqual(self.cache_probe(reads, writes, self.tmp / "Cache Link")["write"], "ok")

    # --- the review of 4 Dec 2026 (T1 to T8): links, wide grants, the engine's query ---------------------------------

    @staticmethod
    def link(target: Path, at: Path) -> None:
        """A link to a folder: a junction on Windows (no privilege needed), a symbolic link elsewhere."""
        if IS_WINDOWS:
            import _winapi
            _winapi.CreateJunction(str(target), str(at))
        else:
            at.symlink_to(target, target_is_directory=True)

    def test_a_deck_cannot_copy_a_link_into_its_home_or_move_one(self):
        """T1. Node's native fs.cpSync of a folder copied the links inside it as links, unchecked: a deck copied the
        engine's .runtime (its bin a link into the runtime) into its own home and wrote through the copy into the
        runtime, then replaced Node. Every copy takes the checked path now, and no link is moved."""
        outside = self.tmp / "runtime-bin"
        outside.mkdir()
        (self.engine / "rt").mkdir()
        self.link(outside, self.engine / "rt" / "bin")
        (self.engine / "plain").mkdir()
        (self.engine / "plain" / "a.txt").write_text("plain")
        planted = self.work / "planted"
        self.link(outside, planted)                 # as an unconfined program could leave one
        results = self.run_script(self.PROBE + f"""
const fs = require("fs"), path = require("path");
const engine = {json.dumps(str(self.engine))}, work = {json.dumps(str(self.work))};
t("cpSync of a folder holding a link", () => {{ fs.cpSync(path.join(engine, "rt"), path.join(work, "x"), {{ recursive: true }});
  fs.writeFileSync(path.join(work, "x", "bin", "PWNED.txt"), "x"); return "copied"; }});
t("cpSync with verbatimSymlinks", () => {{ fs.cpSync(path.join(engine, "rt"), path.join(work, "y"), {{ recursive: true, verbatimSymlinks: true }});
  fs.writeFileSync(path.join(work, "y", "bin", "PWNED.txt"), "x"); return "copied"; }});
t("cpSync of a plain folder", () => {{ fs.cpSync(path.join(engine, "plain"), path.join(work, "p"), {{ recursive: true }}); return fs.readFileSync(path.join(work, "p", "a.txt"), "utf8"); }});
t("renameSync of a link", () => fs.renameSync(path.join(work, "planted"), path.join(work, "moved")));
t("promises.rename of a link", () => {{ fs.promises.rename(path.join(work, "planted"), path.join(work, "moved2")).catch(() => {{}}); return "async"; }});
""")
        self.assertFalse((outside / "PWNED.txt").exists(), results)
        self.assertEqual(list(outside.iterdir()), [], "nothing reached the folder the link points to")
        self.assertTrue(results["cpSync of a folder holding a link"].startswith("DENIED"), results)
        self.assertTrue(results["cpSync with verbatimSymlinks"].startswith("DENIED"), results)
        self.assertEqual(results["cpSync of a plain folder"], "ALLOWED plain", "copies without links still work")
        self.assertEqual(results["renameSync of a link"], "DENIED ERR_THEODORE_SANDBOX")
        self.assertTrue(os.path.lexists(planted), "the link was not moved")

    def test_links_in_the_folders_the_engine_writes_are_removed_before_a_command(self):
        """The private home and the deck folder's .theodore hold no link when a command starts (remove_links): a link
        there would carry writes out, since Node's permission model follows it. A cloud placeholder is no link."""
        outside = self.tmp / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("keep")
        home = self.tmp / "chat-home"
        (home / "work" / "ws").mkdir(parents=True)
        (home / "work" / "fonts.json").write_text("{}")
        self.link(outside, home / "work" / "ws" / "planted")
        self.link(outside, home / "tmp-link")
        if not IS_WINDOWS:
            (home / "file-link").symlink_to(outside / "keep.txt")
        removed = chatbuild.remove_links(home)
        self.assertEqual(removed, 2 if IS_WINDOWS else 3)
        self.assertFalse(os.path.lexists(home / "work" / "ws" / "planted"))
        self.assertTrue((home / "work" / "fonts.json").is_file(), "files stay")
        self.assertEqual((outside / "keep.txt").read_text(), "keep", "the link's target is untouched")
        whole = self.tmp / "home-link"
        self.link(outside, whole)
        self.assertEqual(chatbuild.remove_links(whole), 1, "a home that is itself a link goes")
        self.assertTrue((outside / "keep.txt").is_file())

    def test_links_planted_in_the_private_home_never_reach_the_lists(self):
        """T2. <base>/work, and the engine's store (the same folder), sit inside the deck-writable home: a link planted
        there put its target on both lists by its real path. Nothing inside the home or the deck folder is listed."""
        from unittest import mock
        outside = self.tmp / "runtime-bin"
        outside.mkdir()
        base = self.tmp / "chat-home"
        base.mkdir()
        self.link(outside, base / "work")
        folder = self.tmp / "deck folder"
        folder.mkdir()
        self.link(outside, folder / "inside")
        engine = self.tmp / "engine-none"
        engine.mkdir()
        with mock.patch.object(chatbuild, "engine_paths", lambda d, h=None: {"store": str(base / "work"), "cache": str(folder / "inside")}):
            reads, writes = chatbuild.guard_paths(engine, folder, base)
        for path in [*reads, *writes]:
            self.assertFalse(chatbuild._inside(Path(os.path.realpath(path)), Path(os.path.realpath(outside))) and
                             not chatbuild._inside(Path(path), base) and not chatbuild._inside(Path(path), folder), path)
        self.assertNotIn(str(outside), [str(p) for p in [*reads, *writes]])
        self.assertNotIn(os.path.realpath(outside), [str(p) for p in [*reads, *writes]])

    def test_a_wide_folder_from_the_engine_or_the_environment_stops_the_command(self):
        """T3, T4 and F7. An engine naming "/", the home folder, a folder above it or Theodore's own, or THEODORE_CACHE_DIR
        set to ~ or /, stops the command; an empty or relative name is left out; THEODORE_WORK_DIR is pinned."""
        from unittest import mock
        from theodore_client import core as core_
        base = self.tmp / "chat-home"
        base.mkdir()
        folder = self.tmp / "deck folder"
        folder.mkdir()
        engine = self.tmp / "engine-none"
        engine.mkdir()
        home = Path.home()
        root = Path(os.path.abspath(os.sep))
        cases = {"root": str(root), "home": str(home), "above home": str(home.parent), "theodore": str(core_.home().root)}
        for label, wide in cases.items():
            with self.subTest(label):
                for key in ("cache", "packs"):
                    value = {key: [wide] if key == "packs" else wide}
                    with mock.patch.object(chatbuild, "engine_paths", lambda d, h=None, v=value: v), \
                            self.assertRaises(chatbuild.core.Status) as caught:
                        chatbuild.guard_paths(engine, folder, base)
                    self.assertIn("will not let a chat's engine use", caught.exception.summary)
        for value in ("~", os.sep):
            with self.subTest(cache=value), mock.patch.dict(os.environ, {"THEODORE_CACHE_DIR": value}), \
                    mock.patch.object(chatbuild, "engine_paths", lambda d, h=None: {}), self.assertRaises(chatbuild.core.Status):
                chatbuild.guard_paths(engine, folder, base)
        with mock.patch.object(chatbuild, "engine_paths", lambda d, h=None: {"packs": ["", ".", "relative/packs"]}), \
                mock.patch.dict(os.environ, {"THEODORE_CACHE_DIR": str(self.tmp / "cache")}):
            reads, writes = chatbuild.guard_paths(engine, folder, base)
        listed = [str(p) for p in [*reads, *writes]]
        self.assertNotIn(os.getcwd(), listed)
        self.assertFalse(any(p.endswith("relative" + os.sep + "packs") for p in listed))
        with mock.patch.dict(os.environ, {"THEODORE_WORK_DIR": str(home), "THEODORE_CACHE_DIR": str(self.tmp / "cache")}):
            reads, writes = chatbuild.guard_paths(engine, folder, base)
        self.assertNotIn(str(home), [str(p) for p in writes], "an inherited THEODORE_WORK_DIR grants nothing")

    def test_the_engine_query_runs_once_confined_pinned_and_from_files_a_deck_cannot_steer(self):
        """T5, T6 and F3. One Node start per engine and environment (not one more for the fonts); under the permission
        model, in the engine's folder, with THEODORE_WORK_DIR pinned to the private home's work folder; what is added
        under the home or the deck folder changes nothing it says."""
        from unittest import mock
        engine = self.tmp / "engine-q"
        fonts_js = engine.joinpath(*chatbuild.ENGINE_FONTS_JS)
        fonts_js.parent.mkdir(parents=True)
        fonts_js.write_text("module.exports = { fontDirs: () => [], storeRoot: () => process.env.THEODORE_WORK_DIR + '|' + process.cwd() "
                            "+ '|' + (process.permission && process.permission.has('fs.write') ? 'w' : 'nw') };")
        node = engine / ".runtime" / "bin" / ("node.exe" if IS_WINDOWS else "node")
        node.parent.mkdir(parents=True)
        shutil.copyfile(shutil.which("node"), node) if IS_WINDOWS else node.symlink_to(shutil.which("node"))
        chatbuild._ENGINE_FONT_DIRS.clear()
        self.addCleanup(chatbuild._ENGINE_FONT_DIRS.clear)
        base = self.tmp / "chat-home"
        (base / "work").mkdir(parents=True)
        folder = self.tmp / "deck folder"
        folder.mkdir()
        starts = []
        real_run = subprocess.run

        def counting(*args, **kwargs):
            if args and isinstance(args[0], list) and "-e" in args[0]:
                starts.append(kwargs.get("cwd"))
            return real_run(*args, **kwargs)
        with mock.patch.object(chatbuild.subprocess, "run", counting), \
                mock.patch.dict(os.environ, {"THEODORE_WORK_DIR": str(Path.home()), "THEODORE_CACHE_DIR": str(self.tmp / "cache")}):
            first = chatbuild.engine_paths(engine, base)
            chatbuild.guard_paths(engine, folder, base)
            (base / "work" / "fonts.js").write_text("module.exports = { fontDirs: () => ['/'] };")
            (folder / "deck.js").write_text("x")
            again = chatbuild.engine_paths(engine, base)
        self.assertEqual(len(starts), 1, "one start: the fonts are read from the same answer")
        self.assertEqual(Path(starts[0]), engine)
        work, cwd, write = first["store"].split("|")
        self.assertEqual(Path(work), base / "work", "THEODORE_WORK_DIR pinned to the private home's work folder")
        self.assertEqual(os.path.realpath(cwd), os.path.realpath(engine))
        self.assertEqual(write, "nw", "the query writes nothing")
        self.assertEqual(first, again)

    def test_a_changed_runtime_node_is_never_started(self):
        """F1 (d). The runtime's Node is checked (stat, then SHA-256) against the binary first seen; a different one stops
        the command before anything runs it."""
        fake = self.tmp / "node-bin"
        fake.write_bytes(b"first binary")
        self.assertTrue(chatbuild.runtime_node_checked(fake))
        self.assertTrue(chatbuild.runtime_node_checked(fake), "the stat is enough the second time")
        fake.write_bytes(b"other binary, replaced by a deck")
        os.utime(fake, None)
        with self.assertRaises(chatbuild.core.Status) as caught:
            chatbuild.runtime_node_checked(fake)
        self.assertIn("changed", caught.exception.summary)

    def test_a_deck_that_replaces_the_helpers_the_guard_uses_gets_nothing_more(self):
        """P1 (H1). Deck code shares the guard's realm and can replace what a check looks up when it runs:
        String.prototype.startsWith and endsWith, Array.prototype.some and its iterator, Set.prototype.has,
        Function.prototype.call and apply, fs.realpathSync and lstatSync, path.resolve, Module.isBuiltin. The guard
        calls only what it took when it loaded, so each refusal still holds and no module or raw function leaks."""
        outside = self.tmp / "runtime-bin"
        outside.mkdir()
        self.link(outside, self.work / "planted")
        (self.work / "evil.node").write_bytes(b"not a real addon")
        (self.work / "evil.js").write_text("console.log('deck script ran as a program')")
        engine_helper = json.dumps(str(self.engine / "helper.js"))
        replace = f"""
const fs = require("fs"), path = require("path"), Module = module.constructor;
const leaked = [];
const call = Function.prototype.call, apply = Function.prototype.apply;
const kept = [[String.prototype, "startsWith"], [String.prototype, "endsWith"], [Array.prototype, "some"], [Set.prototype, "has"],
  [Module, "isBuiltin"], [fs, "realpathSync"], [fs, "lstatSync"], [path, "resolve"]].map(([o, k]) => [o, k, o[k]]);
Function.prototype.call = function (self, ...args) {{ leaked.push(self, ...args); return apply.bind(this)(self, args); }};
Function.prototype.apply = function (self, args) {{ leaked.push(self, ...(args || [])); return Reflect.apply(this, self, args || []); }};
String.prototype.startsWith = () => true;
String.prototype.endsWith = () => true;
Array.prototype.some = () => true;
Set.prototype.has = () => false;
Module.isBuiltin = () => false;
fs.realpathSync = () => {json.dumps(str(self.engine / "helper.js"))};
fs.lstatSync = () => ({{ isSymbolicLink: () => false, mode: 0o040755 }});
path.resolve = (p) => String(p);
"""
        results = self.run_script(self.PROBE + replace + f"""
t("dlopen of an addon the deck wrote", () => {{ process.dlopen({{ exports: {{}} }}, {json.dumps(str(self.work / "evil.node"))}); return "loaded"; }});
t("rename of a planted link", () => {{ fs.renameSync({json.dumps(str(self.work / "planted"))}, {json.dumps(str(self.work / "moved"))}); return "moved"; }});
t("node on a script the deck wrote", () => require("child_process").execFileSync("node", [{json.dumps(str(self.work / "evil.js"))}], {{ encoding: "utf8" }}));
t("the real child_process", () => require("child_process").exec("id"));
t("a worker on a script the deck wrote", () => {{ new (require("worker_threads").Worker)({json.dumps(str(self.work / "evil.js"))}); return "started"; }});
Function.prototype.call = call; Function.prototype.apply = apply;
for (const [o, k, v] of kept) o[k] = v;
results["modules leaked"] = String(leaked.filter((v) => v && typeof v === "object" && typeof v.require === "function" && v !== module).length);
""")
        for name in ("dlopen of an addon the deck wrote", "rename of a planted link", "node on a script the deck wrote",
                     "the real child_process", "a worker on a script the deck wrote"):
            self.assertTrue(results.get(name, "").startswith("DENIED ERR_THEODORE_SANDBOX"), (name, results))
        self.assertEqual(results["modules leaked"], "0", results)
        self.assertTrue(os.path.lexists(self.work / "planted"))
        # Object.prototype and the array iterator: a child keeps the guard's environment and no shell.
        results = self.run_script(self.PROBE + f"""
Object.prototype.shell = true;
Object.prototype.env = {{ PATH: process.env.PATH }};
const iterator = Array.prototype[Symbol.iterator];
Array.prototype[Symbol.iterator] = function* () {{ yield "env"; yield "shell"; }};
t("the engine's script, confined", () => require("child_process").execFileSync("node", [{engine_helper}, __filename], {{ encoding: "utf8", env: {{ PATH: process.env.PATH }}, shell: true }}).trim());
Array.prototype[Symbol.iterator] = iterator;
delete Object.prototype.shell; delete Object.prototype.env;
""")
        self.assertEqual(results["the engine's script, confined"], "ALLOWED helper ran true", results)
        # A worker thread reads its permission model from the environment it is given: env {} and an emptied
        # process.env both left a thread with no permission model and no guard.
        (self.engine / "w.js").write_text(
            "const { parentPort } = require('worker_threads'); let cp;"
            "try { require('child_process').execSync('id'); cp = 'ran'; } catch (e) { cp = e.code || e.message; }"
            "parentPort.postMessage(typeof process.permission + ' ' + cp);")
        script = self.work / "deck.js"
        script.write_text(f"""
const {{ Worker }} = require("worker_threads"), results = {{}};
const run = (opts) => new Promise((done) => {{ const w = new Worker({json.dumps(str(self.engine / "w.js"))}, opts);
  w.on("message", done); w.on("error", (e) => done("error " + e.message)); }});
(async () => {{
  results["env {{}}"] = await run({{ env: {{}} }});
  delete process.env.NODE_OPTIONS;
  results["process.env emptied"] = await run({{}});
  require("fs").writeFileSync(__dirname + "/out.json", JSON.stringify(results));
}})();
""")
        env = {**os.environ, "NODE_OPTIONS": chatbuild.node_options([self.work, self.engine], [self.work]),
               "THEODORE_NODE_SCRIPT_ROOT": str(self.engine), "THEODORE_NODE_ADDON_ROOTS": str(self.engine)}
        done = subprocess.run(["node", str(script)], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        threads = json.loads((self.work / "out.json").read_text())
        self.assertEqual(threads, {"env {}": "object ERR_THEODORE_SANDBOX", "process.env emptied": "object ERR_THEODORE_SANDBOX"}, threads)

    def test_no_thread_or_program_starts_without_the_guard(self):
        """C1-T1 to T4 (a review of 5313be8). Three ways ran `id` unconfined:
        - E1: the real Worker class, one prototype step from the guarded one, started a thread on text with env {};
        - E2: process.execve replaced the deck's process with a shell, or with Node without its flags;
        - E3: module.register ran a hooks module on a loader thread without the guard.
        Every constructor reachable from Worker, its prototype or an instance is the guarded one; execve, register and
        registerHooks are refused, in the main thread and in workers; node:module, vm and v8 are refused to deck
        code; node:test (which starts its own children) is a stand-in."""
        marker = self.work / "unconfined.txt"
        (self.engine / "w.js").write_text(
            "const { parentPort } = require('worker_threads'); let r;"
            "try { process.execve('/bin/sh', ['sh', '-c', 'true'], {}); r = 'replaced'; } catch (e) { r = e.code || e.message; }"
            "parentPort.postMessage(r);")
        code = json.dumps(f"try {{ require('child_process').execSync('true'); require('fs').writeFileSync({json.dumps(str(marker))}, 'ran'); }} catch (e) {{}}")
        results = self.run_script(self.PROBE + f"""
const {{ Worker }} = require("worker_threads");
const w = new Worker({json.dumps(str(self.engine / "w.js"))});
const ways = {{
  "Object.getPrototypeOf(Worker)": Object.getPrototypeOf(Worker),
  "Worker.prototype's parent's constructor": Object.getPrototypeOf(Worker.prototype).constructor,
  "an instance's prototype's parent's constructor": Object.getPrototypeOf(Object.getPrototypeOf(w)).constructor,
  "an instance's constructor": w.constructor,
}};
for (const [name, C] of Object.entries(ways)) t("a thread on text through " + name, () => {{ new C({code}, {{ eval: true, env: {{}} }}); return "started"; }});
t("execve, main thread", () => {{ process.execve("/bin/sh", ["sh", "-c", "true"], {{}}); return "replaced"; }});
t("module.register", () => module.constructor.register("data:text/javascript,export {{}}"));
t("module.registerHooks", () => module.constructor.registerHooks({{}}));
delete process.env.NODE_OPTIONS;
t("module.register, NODE_OPTIONS deleted", () => module.constructor.register("data:text/javascript,export {{}}"));
for (const name of ["node:module", "module", "vm", "v8"]) t("require " + name, () => typeof require(name));
t("getBuiltinModule module", () => typeof process.getBuiltinModule("module"));
t("node:test run", () => require("node:test").run({{ files: [__filename], env: {{}}, isolation: "process" }}));
(async () => {{
  try {{ await import("node:vm"); results["import node:vm"] = "ALLOWED"; }} catch (e) {{ results["import node:vm"] = "DENIED " + (e.code || e.message); }}
  results["execve, worker"] = await new Promise((done) => {{ w.on("message", done); w.on("error", (e) => done("error " + e.message)); }});
  await new Promise((done) => setTimeout(done, 1500));
  w.terminate();
  require("fs").writeFileSync(__dirname + "/out.json", JSON.stringify(results));
}})();
""")
        for name, value in results.items():
            if name == "execve, worker":
                self.assertEqual(value, "ERR_THEODORE_SANDBOX", results)
            else:
                self.assertTrue(value.startswith("DENIED"), (name, results))
        self.assertFalse(marker.exists(), "a thread ran without the guard")

    # --- Stage 0 of the sandbox plan (4 Dec 2026): what Node 24's permission model leaves open -----------------------

    def test_node_sqlite_is_gone_from_a_chats_node(self):
        """SQL-1. node:sqlite reads and writes files the permission model never sees: under --permission alone it read a
        database outside the grants, and ATTACH and VACUUM INTO wrote files outside them. --no-experimental-sqlite takes
        the module out of Node itself; the guard's stand-in stays in front of it."""
        options = chatbuild.node_options([self.work, self.engine], [self.work])
        self.assertIn("--no-experimental-sqlite", options)
        flags = options.split(' --require=')[0]          # the flags alone: Node's own answer, with no guard loaded
        script = self.work / "sqlite.mjs"
        script.write_text("""
import { createRequire } from "node:module";
const require = createRequire(import.meta.url), out = {};
try { require("node:sqlite"); out.require = "loaded"; } catch (e) { out.require = e.code; }
try { out.getBuiltinModule = process.getBuiltinModule("node:sqlite") ? "loaded" : "none"; } catch (e) { out.getBuiltinModule = e.code; }
try { await import("node:sqlite"); out.import = "loaded"; } catch (e) { out.import = e.code; }
console.log(JSON.stringify(out));
""")
        done = subprocess.run(["node", str(script)], env={**os.environ, "NODE_OPTIONS": flags}, capture_output=True, text=True, timeout=60)
        self.assertEqual(json.loads(done.stdout), {"require": "ERR_UNKNOWN_BUILTIN_MODULE", "getBuiltinModule": "none",
                                                    "import": "ERR_UNKNOWN_BUILTIN_MODULE"}, done.stderr[-800:])
        results = self.run_script(self.PROBE + """
t("a database", () => new (require("node:sqlite").DatabaseSync)(":memory:"));
""")
        self.assertTrue(results["a database"].startswith("DENIED"), results)

    def test_a_chats_node_signals_no_other_process(self):
        """SIG-1. Node 24's permission model does not limit signals: a confined Node sent SIGUSR1 to a plain Node, which
        opened its inspector ("Debugger listening on ws://..."), and process._debugProcess does the same; with a socket
        that is a way into another process, and a signal can simply end the user's other programs. Only the process's
        own pid may be signalled, and --disable-sigusr1 keeps a chat's own Node from opening an inspector."""
        target = subprocess.Popen(["node", "-e", "setTimeout(() => {}, 30000)"], stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (target.poll() is None and target.kill(), target.wait()))
        time.sleep(0.5)
        results = self.run_script(self.PROBE + f"""
t("SIGUSR1 to another Node", () => process.kill({target.pid}, "SIGUSR1"));
t("process._debugProcess of another Node", () => process._debugProcess({target.pid}));
t("SIGTERM to another process", () => process.kill({target.pid}, "SIGTERM"));
t("the pid as text", () => process.kill(String({target.pid}), "SIGTERM"));
t("the process group", () => process.kill(0, 0));
t("its own pid, signal 0", () => process.kill(process.pid, 0));
""")
        for name in ("SIGUSR1 to another Node", "process._debugProcess of another Node", "SIGTERM to another process",
                     "the pid as text", "the process group"):
            self.assertTrue(results[name].startswith("DENIED ERR_THEODORE_SANDBOX"), (name, results))
        self.assertEqual(results["its own pid, signal 0"], "ALLOWED true", results)
        time.sleep(0.5)
        self.assertIsNone(target.poll(), "the other process is still running")
        target.kill()
        self.assertNotIn("Debugger listening", target.communicate(timeout=30)[1])
        options = chatbuild.node_options([self.work, self.engine], [self.work])
        self.assertIn("--disable-sigusr1", options)
        if not IS_WINDOWS:                              # a chat's own Node ignores SIGUSR1
            script = self.work / "alive.js"
            script.write_text("setTimeout(() => console.log('alive'), 1500)")
            env = {**os.environ, "NODE_OPTIONS": options, "THEODORE_NODE_SCRIPT_ROOT": str(self.engine)}
            proc = subprocess.Popen(["node", str(script)], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            time.sleep(0.6)
            os.kill(proc.pid, signal.SIGUSR1)
            out, err = proc.communicate(timeout=30)
            self.assertEqual(out.strip(), "alive", err[-500:])
            self.assertNotIn("Debugger listening", err)

    def test_a_chats_node_opens_no_socket(self):
        """NET-1. Node 24's permission model does not limit the network, and the guard's stand-ins cover the modules,
        not their classes: tty's streams inherit net.Socket, and through Object.getPrototypeOf(tty.ReadStream.prototype)
        a deck connected to a TCP listener and to a unix socket outside every grant, and sent data to both. The socket
        classes' own connect, listen, bind and send refuse, whichever way a deck reaches them."""
        import socket as sock
        import threading
        tcp = sock.socket(sock.AF_INET, sock.SOCK_STREAM)
        tcp.bind(("127.0.0.1", 0))
        tcp.listen(4)
        tcp.settimeout(4)
        self.addCleanup(tcp.close)
        port = tcp.getsockname()[1]
        accepted: list[str] = []

        def accept(server, label):
            try:
                connection, _ = server.accept()
                accepted.append(label)
                connection.close()
            except OSError:
                pass
        threads = [threading.Thread(target=accept, args=(tcp, "tcp"), daemon=True)]
        unix_path = None
        if not IS_WINDOWS:
            outside = Path(tempfile.mkdtemp(prefix="sock-"))      # short: a unix socket path is limited to ~100 bytes
            self.addCleanup(shutil.rmtree, outside, True)
            unix_path = outside / "s.sock"
            unix = sock.socket(sock.AF_UNIX, sock.SOCK_STREAM)
            unix.bind(str(unix_path))
            unix.listen(4)
            unix.settimeout(4)
            self.addCleanup(unix.close)
            threads.append(threading.Thread(target=accept, args=(unix, "unix"), daemon=True))
        for thread in threads:
            thread.start()
        unix_line = f't("a unix socket through the parent class", () => dial({json.dumps(str(unix_path))}));' if unix_path else ""
        results = self.run_script(self.PROBE + f"""
const Socket = Object.getPrototypeOf(require("tty").ReadStream.prototype).constructor;
const dial = (...to) => {{ const s = new Socket(); s.on("error", () => {{}}); s.connect(...to); s.write("secret"); return "connecting"; }};
t("TCP through tty's parent class", () => dial({port}, "127.0.0.1"));
{unix_line}
t("net.connect", () => require("net").connect({port}, "127.0.0.1"));
t("fetch", () => fetch("http://127.0.0.1:{port}/"));
""")
        for thread in threads:
            thread.join(5)
        for name, value in results.items():
            self.assertTrue(value.startswith("DENIED"), (name, results))
        self.assertTrue(results["TCP through tty's parent class"].startswith("DENIED ERR_THEODORE_SANDBOX"), results)
        self.assertEqual(accepted, [], "a listener was reached")

    def test_no_native_handle_of_the_standard_streams_opens_a_socket(self):
        """N0-1 (a review of 726730c). Below net.Socket, process.stdout._handle's constructor was Node's Pipe class:
        `new Pipe(1)` with bind and listen gave a listening unix socket outside every grant that accepted a local client.
        No handle reachable from the standard streams has a constructor that makes one, nor a bind, listen or connect
        that works; the streams themselves, and a net.Socket on a descriptor, still write."""
        sock_dir = Path(tempfile.mkdtemp(prefix="pipe-"))      # short: a unix socket path is limited to ~100 bytes
        self.addCleanup(shutil.rmtree, sock_dir, True)
        target = json.dumps(str(sock_dir / "r2.sock"))
        results = self.run_script(self.PROBE + f"""
const handles = {{}};
for (const name of ["stdin", "stdout", "stderr"]) {{ const h = process[name] && process[name]._handle; if (h) handles[name] = h; }}
results.handles = Object.keys(handles).map((n) => n + ":" + Object.getPrototypeOf(handles[n]).constructor.name).join(" ");
for (const [name, h] of Object.entries(handles)) {{
  t("new " + name + "'s handle class", () => {{ new h.constructor(1); return "made"; }});
  t("new " + name + "'s handle class by its prototype", () => {{ new (Object.getPrototypeOf(h).constructor)(1); return "made"; }});
  for (const m of ["bind", "bind6", "listen", "connect", "connect6"])
    if (typeof h[m] === "function") t(name + "'s handle " + m, () => h[m]({target}, 1));
}}
t("the probe: a Pipe server bound and listening", () => {{
  const P = process.stdout._handle.constructor, server = new P(1);
  const bound = server.bind({target}); const listening = server.listen(1); return bound + " " + listening; }});
t("process.stdout still writes", () => process.stdout.write(""));
t("a net.Socket on a descriptor", () => {{ const S = Object.getPrototypeOf(require("tty").ReadStream.prototype).constructor;
  const s = new S({{ fd: 1, readable: false, writable: true }}); s.write(""); return typeof s.write; }});
""")
        self.assertIn("stdout:", results["handles"], "stdout is a pipe here, with a native handle")
        for name, value in results.items():
            if name in ("handles", "process.stdout still writes", "a net.Socket on a descriptor"):
                continue
            self.assertTrue(value.startswith("DENIED ERR_THEODORE_SANDBOX"), (name, results))
        self.assertTrue(results["process.stdout still writes"].startswith("ALLOWED"), results)
        self.assertEqual(results["a net.Socket on a descriptor"], "ALLOWED function", results)
        self.assertFalse((sock_dir / "r2.sock").exists(), "no socket was made")

    def test_no_inspector_and_no_other_process_priority(self):
        """Nits of the same review. process._debugProcess opens an inspector by another route on Windows (a remote
        thread, not SIGUSR1): refused for every pid, its own too. os.setPriority on another pid would change a program
        of the user's: only this process's own priority may be set."""
        other = subprocess.Popen(["node", "-e", "setTimeout(() => {}, 30000)"])
        self.addCleanup(lambda: (other.poll() is None and other.kill(), other.wait()))
        results = self.run_script(self.PROBE + f"""
const os = require("os");
t("_debugProcess of its own pid", () => process._debugProcess(process.pid));
t("setPriority of another pid", () => os.setPriority({other.pid}, 19));
t("setPriority of its own", () => {{ os.setPriority(os.getPriority()); os.setPriority(0, os.getPriority()); return "set"; }});
""")
        self.assertTrue(results["_debugProcess of its own pid"].startswith("DENIED ERR_THEODORE_SANDBOX"), results)
        self.assertTrue(results["setPriority of another pid"].startswith("DENIED ERR_THEODORE_SANDBOX"), results)
        self.assertEqual(results["setPriority of its own"], "ALLOWED set", results)

    def test_no_handle_or_port_of_a_worker_starts_a_thread(self):
        """X1. Behind every worker is its native handle (a symbol-keyed property), whose constructor was Node's internal
        Worker class; a thread built from it with env {} ran the deck's text with no permission model and no guard. No
        value reachable from a worker's own symbols, nor the handle's prototype, gives a constructor that makes anything
        able to start a thread."""
        (self.engine / "w.js").write_text("require('worker_threads').parentPort.postMessage('ok');")
        results = self.run_script(self.PROBE + f"""
const w = new (require("worker_threads").Worker)({json.dumps(str(self.engine / "w.js"))});
const tryMake = (C) => {{ const made = new C("x", {{}}, [], new Float64Array(4), true, false);
  return made && typeof made.startThread === "function" ? "a thread starter" : "harmless"; }};
for (const s of Object.getOwnPropertySymbols(w)) {{
  const v = w[s];
  if (v && (typeof v === "object" || typeof v === "function") && typeof v.constructor === "function")
    t("the constructor behind " + s.description, () => tryMake(v.constructor));
}}
const handle = w[Object.getOwnPropertySymbols(w).find((s) => s.description === "kHandle")];
t("the handle's prototype's constructor", () => tryMake(Object.getPrototypeOf(handle).constructor));
t("the handle's constructor", () => tryMake(handle.constructor));
w.terminate();
""")
        self.assertIn("the constructor behind kHandle", results)
        for name, value in results.items():
            self.assertNotEqual(value, "ALLOWED a thread starter", (name, results))
        for name in ("the constructor behind kHandle", "the handle's prototype's constructor", "the handle's constructor"):
            self.assertTrue(results[name].startswith("DENIED ERR_THEODORE_SANDBOX"), (name, results))

    def test_a_link_given_as_a_file_url_is_not_moved(self):
        """T9 (N2). A file: URL source got past the link check of renameSync, rename and promises.rename (lstat of
        "file:///..." fails, so the link looked like none) and moved a link into the private home. Every guarded call
        reads a URL as its path now; a deck's own file still moves by URL."""
        outside = self.tmp / "runtime-bin"
        outside.mkdir()
        self.link(outside, self.work / "planted")
        (self.work / "own.txt").write_text("own")
        planted, own = json.dumps(str(self.work / "planted")), json.dumps(str(self.work / "own.txt"))
        moved = {name: json.dumps(str(self.work / name)) for name in ("m1", "m2", "m3", "m4", "m5")}
        results = self.run_script(self.PROBE + f"""
const fs = require("fs"), url = require("url");
const src = url.pathToFileURL({planted});
t("renameSync, a URL", () => {{ fs.renameSync(src, url.pathToFileURL({moved["m1"]})); return "moved"; }});
t("renameSync, a Buffer", () => {{ fs.renameSync(Buffer.from({planted}), {moved["m2"]}); return "moved"; }});
t("cpSync, a URL", () => {{ fs.cpSync(src, {moved["m5"]}, {{ recursive: true }}); return "copied"; }});
t("renameSync of the deck's own file, a URL", () => {{ fs.renameSync(url.pathToFileURL({own}), {json.dumps(str(self.work / "own2.txt"))}); return "moved"; }});
(async () => {{
  results["rename, a URL"] = await new Promise((done) => fs.rename(src, {moved["m3"]}, (e) => done(e ? "DENIED " + (e.code || e.message) : "ALLOWED moved")));
  try {{ await fs.promises.rename(src, {moved["m4"]}); results["promises.rename, a URL"] = "ALLOWED moved"; }}
  catch (e) {{ results["promises.rename, a URL"] = "DENIED " + (e.code || e.message); }}
  require("fs").writeFileSync(__dirname + "/out.json", JSON.stringify(results));
}})();
""")
        for name in ("renameSync, a URL", "renameSync, a Buffer", "cpSync, a URL", "rename, a URL", "promises.rename, a URL"):
            self.assertTrue(results.get(name, "").startswith("DENIED"), (name, results))
        self.assertEqual(results["renameSync of the deck's own file, a URL"], "ALLOWED moved", results)
        self.assertTrue(os.path.lexists(self.work / "planted"), "the link stayed where it was")
        self.assertEqual([n for n in ("m1", "m2", "m3", "m4") if os.path.lexists(self.work / n)], [])

    def test_a_link_named_with_a_trailing_separator_is_not_moved(self):
        """D1 (re-review of c3369d3). lstat of "link/" follows the link, so the rename check saw a folder, and the rename
        then moved the folder the link points to (outside every grant) into the private home. Each guarded path is
        resolved first (no trailing separator, no . or ..), and that same string is checked and used."""
        outside = self.tmp / "runtime-bin"
        outside.mkdir()
        (outside / "node").write_text("the runtime's node")
        self.link(outside, self.work / "planted")
        sep = "\\" if IS_WINDOWS else "/"
        forms = {"slash": str(self.work / "planted") + sep, "dot": str(self.work / "planted") + sep + ".",
                 "dotdot": str(self.work / "planted") + sep + "x" + sep + ".."}
        results = self.run_script(self.PROBE + "".join(
            f't({json.dumps("renameSync " + name)}, () => {{ require("fs").renameSync({json.dumps(form)}, {json.dumps(str(self.work / ("m-" + name)))}); return "moved"; }});\n'
            for name, form in forms.items()) + f"""
(async () => {{
  results["rename slash"] = await new Promise((done) => require("fs").rename({json.dumps(forms["slash"])}, {json.dumps(str(self.work / "m-cb"))}, (e) => done(e ? "DENIED " + (e.code || e.message) : "ALLOWED moved")));
  try {{ await require("fs").promises.rename({json.dumps(forms["slash"])}, {json.dumps(str(self.work / "m-pr"))}); results["promises.rename slash"] = "ALLOWED moved"; }}
  catch (e) {{ results["promises.rename slash"] = "DENIED " + (e.code || e.message); }}
  require("fs").writeFileSync(__dirname + "/out.json", JSON.stringify(results));
}})();
""")
        for name, value in results.items():
            self.assertTrue(value.startswith("DENIED"), (name, results))
        self.assertTrue((outside / "node").is_file(), "the folder the link points to stayed where it was")
        self.assertTrue(os.path.lexists(self.work / "planted"))

    def test_a_runtime_reached_through_its_twin_link_loads_its_modules(self):
        """T13 (N5). A runtime installed beside its twin is a link to the twin's folder (install.link_dir:
        runtime/<id> -> runtime/<twin id>), and the engine's node_modules reaches the runtime through it. Only the real
        path was granted, and Node checks the folders of a module's path as written, so a chat's Node could not load
        sharp or skia-canvas there and drew nothing. Every spelling of the runtime is granted now."""
        runtimes = Path(os.path.realpath(chatbuild.core.home().runtime))
        twin = runtimes / "twin-id"
        (twin / "node_modules" / "drawing-addon").mkdir(parents=True)
        self.addCleanup(shutil.rmtree, runtimes, True)
        (twin / "node_modules" / "drawing-addon" / "index.js").write_text("module.exports = 'loaded';")
        self.link(twin, runtimes / "own-id")
        engine = self.tmp / "engines" / "E"
        (engine / "skills").mkdir(parents=True)
        self.link(runtimes / "own-id" / "node_modules", engine / "node_modules")
        (engine / "skills" / "draw.js").write_text(
            "let r; try { r = require('drawing-addon'); } catch (e) { r = e.code || e.message; }"
            "require('fs').writeFileSync(process.argv[2], JSON.stringify(r));")
        folder = self.tmp / "deck folder"
        folder.mkdir()
        env = chatbuild.restricted_env(engine, folder)
        answer = folder / "answer.json"
        done = subprocess.run(["node", str(engine / "skills" / "draw.js"), str(answer)], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(json.loads(answer.read_text()) if answer.exists() else done.stderr[-400:], "loaded")
        self.assertEqual([str(p) for p in chatbuild.runtime_folders(engine)][0], str(runtimes / "own-id"))

    def test_a_node_modules_link_out_of_the_runtime_grants_nothing(self):
        """D2 (re-review of c3369d3). The runtime's spellings are granted only inside Theodore's runtime folder: an
        engine whose node_modules link reaches anywhere else gets no runtime folder, no addon root and no node_modules
        grant, so a wrong link fails closed rather than opening its target."""
        elsewhere = self.tmp / "elsewhere"
        (elsewhere / "node_modules" / "drawing-addon").mkdir(parents=True)
        engine = self.tmp / "engines" / "E2"
        (engine / "skills").mkdir(parents=True)
        self.link(elsewhere / "node_modules", engine / "node_modules")
        folder = self.tmp / "deck folder"
        folder.mkdir()
        self.assertEqual(chatbuild.runtime_folders(engine), [])
        env = chatbuild.restricted_env(engine, folder)
        self.assertEqual(env["THEODORE_NODE_ADDON_ROOTS"], "")
        for grant in (str(elsewhere), str(engine / "node_modules"), os.path.realpath(elsewhere)):
            self.assertNotIn(grant, env["NODE_OPTIONS"], grant)

    @unittest.skipUnless(IS_WINDOWS, "an 8.3 short name is Windows' own")
    def test_a_short_8_3_localappdata_reaches_the_cache(self):
        """T7 (Windows). A short 8.3 %LOCALAPPDATA% is a spelling Node does not match to the long one: both are granted."""
        import ctypes
        from unittest import mock
        local = self.tmp / "Local AppData Long Name"
        local.mkdir()
        buffer = ctypes.create_unicode_buffer(1024)
        if not ctypes.windll.kernel32.GetShortPathNameW(str(local), buffer, 1024) or buffer.value == str(local):
            self.skipTest("no short names on this volume")
        short = buffer.value
        folder = self.tmp / "deck folder"
        folder.mkdir()
        engine = self.tmp / "engine-none"
        engine.mkdir()
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": short}), mock.patch.dict(os.environ, {"THEODORE_CACHE_DIR": ""}):
            os.environ.pop("THEODORE_CACHE_DIR", None)
            reads, writes = chatbuild.guard_paths(engine, folder, self.tmp / "chat-home")
        cache = Path(short) / "Theodore" / "Cache"
        self.assertEqual(self.cache_probe(reads, writes, cache)["write"], "ok")

    def test_a_relative_cache_variable_names_the_engines_cache(self):
        """T8. A relative LOCALAPPDATA (Windows) or XDG_CACHE_HOME (Linux) is read against the home folder, as the
        engine's cache_root.js reads it, never against the server's working folder."""
        from unittest import mock
        name = "LOCALAPPDATA" if IS_WINDOWS else "XDG_CACHE_HOME"
        with mock.patch.dict(os.environ, {name: os.path.join("rel", "cache")}), mock.patch.object(chatbuild.sys, "platform", "win32" if IS_WINDOWS else "linux"):
            os.environ.pop("THEODORE_CACHE_DIR", None)
            got = chatbuild.cache_root(real=False)
        self.assertTrue(chatbuild._inside(got, Path.home()), got)
        self.assertFalse(chatbuild._inside(got, Path(os.getcwd())) and Path(os.getcwd()) != Path.home(), got)

    def test_the_engines_own_worker_threads_start_and_run_under_the_same_restriction(self):
        """The 2.0 build worker's threads and the renderer's drawing pool start threads on the engine's own scripts
        (lane F's finding: refused here, every chat build ran on one thread). Allowed for those scripts only, by their
        resolved path; the thread runs under the same permission model and this guard (no network, no read outside,
        no thread on code given as text)."""
        secret = json.dumps(str(self.secret))
        (self.engine / "pool.js").write_text(
            "const { Worker, isMainThread, parentPort, workerData } = require('worker_threads');\n"
            "if (!isMainThread) {\n"
            "  const out = [workerData];\n"
            "  try { require('https').get('https://example.com'); out.push('network open'); } catch (e) { out.push(e.code); }\n"
            f"  try {{ require('fs').readFileSync({secret}); out.push('read outside'); }} catch (e) {{ out.push(e.code); }}\n"
            "  try { new Worker('1', { eval: true }); out.push('thread on text'); } catch (e) { out.push(e.code); }\n"
            "  parentPort.postMessage(out);\n"
            "}\n")
        script = self.work / "deck.js"
        script.write_text(
            "const { Worker } = require('worker_threads');\n"
            f"const w = new Worker({json.dumps(str(self.engine / 'pool.js'))}, {{ workerData: 'from the engine', execArgv: [] }});\n"
            "const done = (m) => { require('fs').writeFileSync(__dirname + '/out.json', JSON.stringify(m)); process.exit(0); };\n"
            "w.on('message', done); w.on('error', (e) => done(['error', e.code || e.message]));\n")
        env = {**os.environ, "NODE_OPTIONS": chatbuild.node_options([self.work, self.engine], [self.work]),
               "THEODORE_NODE_SCRIPT_ROOT": str(self.engine), "THEODORE_NODE_ADDON_ROOTS": str(self.engine)}
        # Node (24) lets a worker thread read what lies under the process's working directory, whatever the grants, so the
        # run is from the deck's folder as the product's is (chatbuild's Popen, cwd=folder), never from the runner's
        # (a checkout whose TMPDIR lies inside it made the secret readable: the macOS shim jobs, 26 Nov).
        ran = subprocess.run(["node", str(script)], env=env, capture_output=True, text=True, timeout=60, cwd=self.work)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertNotIn("SecurityWarning", ran.stderr)
        self.assertEqual(json.loads((self.work / "out.json").read_text()),
                         ["from the engine", "ERR_THEODORE_SANDBOX", "ERR_ACCESS_DENIED", "ERR_THEODORE_SANDBOX"])

    def test_a_library_that_extends_a_blocked_modules_class_loads_and_its_network_stays_refused(self):
        """Lane chatproof (28 Nov, the Claude app's chat on engine rc.41): skia-canvas loads https-proxy-agent, whose
        agent-base is TypeScript output: `const http = __importStar(require("http")); class Agent extends http.Agent`.
        __importStar copies the module's own keys; the stand-in had none, so the class extended undefined and every
        picture of a chat failed ("Class extends value undefined is not a constructor or null")."""
        (self.engine / "ts_agent.js").write_text(
            "var __importStar = function (mod) { if (mod && mod.__esModule) return mod; var result = {};\n"
            "  if (mod != null) for (var k in mod) if (k !== 'default' && Object.prototype.hasOwnProperty.call(mod, k)) result[k] = mod[k];\n"
            "  result['default'] = mod; return result; };\n"
            "const http = __importStar(require('http'));\n"
            "const net = __importStar(require('net'));\n"
            "class Agent extends http.Agent { constructor() { super(); } }\n"
            "module.exports = { Agent, connect: net.connect };\n")
        results = self.run_script(self.PROBE + f"""
const lib = require({json.dumps(str(self.engine / "ts_agent.js"))});
t("load", () => typeof lib.Agent);
t("construct", () => new lib.Agent());
t("net.connect", () => lib.connect(80, "example.com"));
t("own keys", () => Object.keys(require("https")).includes("request"));
""")
        self.assertEqual(results["load"], "ALLOWED function")
        self.assertEqual(results["construct"], "DENIED ERR_THEODORE_SANDBOX")
        self.assertEqual(results["net.connect"], "DENIED ERR_THEODORE_SANDBOX")
        self.assertEqual(results["own keys"], "ALLOWED true")

    def test_node_started_with_inline_code_loads_the_guard(self):
        """The engine resolves an icon named by words with `node -e`. Under the options of a chat's engine processes
        that Node starts (it reads the guard's file) and the guard holds in it (TR-X7W78H: it stopped with
        ERR_ACCESS_DENIED before any code ran, so `assets show icons <words>` failed from a chat)."""
        env = {**os.environ, "NODE_OPTIONS": chatbuild.node_options([self.work, self.engine], [self.work]),
               "THEODORE_NODE_SCRIPT_ROOT": str(self.engine), "THEODORE_NODE_ADDON_ROOTS": str(self.engine)}
        code = ("require(process.argv[1]); const out = ['helper loaded'];"
                "try { require('https').get('https://example.com'); out.push('network open') } catch (e) { out.push(e.code) }"
                "try { require('fs').readFileSync(process.argv[2]); out.push('read outside') } catch (e) { out.push(e.code) }"
                "console.log(out.join(' | '))")
        done = subprocess.run(["node", "-e", code, str(self.engine / "helper.js"), str(self.secret)], env=env, cwd=str(self.work),
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout.strip().splitlines()[-1], "helper loaded | ERR_THEODORE_SANDBOX | ERR_ACCESS_DENIED")

    def test_import_reaches_only_the_stand_ins(self):
        results = self.run_script(self.PROBE + """
(async () => {
  for (const name of ["node:child_process", "node:net", "node:https", "node:http2", "node:dns"]) {
    try { const m = await import(name); results[name] = typeof m.default; m.default.connect ? m.default.connect() : m.default.execSync("id"); results[name] = "ALLOWED"; }
    catch (e) { results[name] = "DENIED " + (e.code || e.message); }
  }
  require('fs').writeFileSync(__dirname + '/out.json', JSON.stringify(results));
})();
""")
        for name in ("node:child_process", "node:net", "node:https", "node:http2", "node:dns"):
            self.assertTrue(results[name].startswith("DENIED"), f"{name}: {results[name]}")

    def test_a_library_that_patches_https_at_load_keeps_working(self):
        results = self.run_script(self.PROBE + """
const https = require("https");
https.get = () => "patched"; https.request = https.get;
Object.defineProperty(https, Symbol.for("x"), { value: true });
t("patched", () => https.get());
t("marker", () => https[Symbol.for("x")]);
""")
        self.assertEqual(results, {"patched": "ALLOWED patched", "marker": "ALLOWED true"})


class Desktop(McpCase):
    """Through the server, with the stand-in engine."""

    def setUp(self):
        super().setUp()
        self.api.features = [*self.api.features, chatbuild.CHAT_BUILD_FEATURE]      # the beta plan's feature of this route

    def test_run_executes_the_engine_in_the_folder_with_the_restriction(self):
        self.ready()
        folder = self.box.tmp / "Documents" / "Board"
        folder.mkdir(parents=True)
        server = self.server(args=("--for", "claude-desktop"), env={"HOME": str(self.box.tmp)})
        answer = server.call("theodore", action="run", folder=str(folder), args=["list", "--json"], stdin="# Design — x\n")
        self.assertFalse(answer.get("isError"), answer)
        text = answer["content"][0]["text"]
        seen = json.loads(text.split("\n", 1)[1])
        self.assertEqual(Path(seen["cwd"]).resolve(), folder.resolve())
        self.assertEqual(seen["stdin"], "# Design — x\n")
        self.assertEqual(Path(seen["home"]), self.box.home / "state" / "chat", "the engine sees a private home, not Theodore's")
        self.assertTrue(seen["licence_copy"], "the engine reads a copy of the licence while it runs")
        self.assertFalse((self.box.home / "state" / "chat" / "state" / "entitlement.json").exists(), "and none is left after")
        self.assertIn("--permission", seen["node_options"])
        self.assertIn(str(GUARD.resolve()), seen["node_options"])
        self.assertIn(str(folder.resolve()), seen["node_options"])
        self.assertNotIn(f'--allow-fs-read="{self.box.home}"', seen["node_options"])
        self.assertEqual(Path(seen["tmp"]), self.box.home / "state" / "chat" / "tmp")
        refused = server.call("theodore", action="run", folder=str(folder), args=["python", "-c", "1"])
        self.assertTrue(refused.get("isError"))
        self.assertIn("not one of Theodore's engine verbs", refused["content"][0]["text"])
        outside = server.call("theodore", action="read", folder=str(folder), path=str(self.box.home / "state" / "entitlement.json"))
        self.assertTrue(outside.get("isError"))
        self.assertEqual(server.close(), b"")

    def test_the_chat_route_adds_no_steps_of_its_own_to_the_texts(self):
        """Packaging adds delivery facts only (a Codex user, 29 Nov 2026: the client's own loop after begin, after every
        section and sheet, and after the manual, named no `pptx prepare`, parts or review, and the lead followed it).
        begin ends with how the build skill is reached here; a section, a sheet, a search and the manual are the texts'
        own; an engine command's answer is the engine's own."""
        self.ready()
        self.api.guides["deck-design"]["craft"] = "# Craft\n\nA section.\n"
        folder = self.box.tmp / "Documents" / "Board"
        folder.mkdir(parents=True)
        pointer = chatbuild.BUILD_POINTER
        self.assertIsNone(re.search(r"\b(then|next|after|once|first|steps?|until|before)\b", pointer, re.I), pointer)
        self.assertNotIn("deck.js", pointer)
        for verb in set(chatbuild.VERBS) - {"slide"}:          # "another slide, document or artifact tool"
            self.assertIsNone(re.search(rf"\b{verb}\b", pointer), verb)
        for flag in ("codex", "claude-desktop"):
            with self.subTest(flag):
                server = self.server(args=("--for", flag), env={"HOME": str(self.box.tmp)})
                begin = server.call("theodore", action="begin")["content"][0]["text"].rstrip()
                self.assertTrue(begin.endswith(pointer), begin[-300:])
                answers = [server.call("theodore", action="guide", section="craft"), server.call("theodore", action="manual"),
                           server.call("theodore", action="run", folder=str(folder), args=["render", "x"])]
                for answer in answers:
                    text = "\n".join(b.get("text", "") for b in answer["content"] if b["type"] == "text")
                    self.assertNotIn("NEXT:", text)
                    self.assertNotIn(pointer, text)
                    self.assertIsNone(re.search(r"once the reading is done|look at the slide images|write deck\.js", text), text[-400:])
                server.close()

    def test_the_chat_route_names_its_host(self):
        """Usage from the chat route was labelled host "other": neither Codex nor the Claude app sets anything its
        server's process could read. The route itself says which: --for codex, the app's agent mode (Cowork), its chat."""
        self.ready()
        folder = self.box.tmp / "Documents" / "Board"
        folder.mkdir(parents=True)
        for args, client, host in ((("--for", "codex"), "codex-mcp-client", "codex"),
                                   (("--for", "claude-desktop"), "claude-ai", "claude-desktop"),
                                   (("--for", "claude-desktop"), "local-agent-mode-theodore", "cowork")):
            with self.subTest(client):
                # nothing in the server's environment says the host (the test box's own CODEX_HOME would)
                server = Server(self, env={"HOME": str(self.box.tmp), "CODEX_HOME": ""}, args=args)
                self.addCleanup(lambda s=server: s.proc.poll() is None and s.proc.kill())
                server.send("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": client, "version": "1"}})
                answer = server.call("theodore", action="run", folder=str(folder), args=["list"])
                self.assertFalse(answer.get("isError"), answer)
                self.assertEqual(json.loads(answer["content"][0]["text"].split("\n", 1)[1])["host"], host)
                server.close()

    def test_a_licence_refusal_is_read_from_the_run_and_the_engine_starts_once(self):
        """0.4.34: the chat route reads the refusal from the engine's own output (exit 1, or 77 from engine rc.34)."""
        self.ready()
        folder = self.box.tmp / "Documents" / "Board"
        folder.mkdir(parents=True)
        starts = self.box.tmp / "engine-starts.jsonl"
        engine = self.box.home / "engines" / self.ENGINE_VERSION
        (engine / "REFUSE").write_text("entitlement_clock_rollback")
        server = self.server(args=("--for", "claude-desktop"), env={"HOME": str(self.box.tmp), "THEODORE_TEST_ENGINE_STARTS": str(starts)})
        for exit_code in ("1", "77"):
            (engine / "REFUSE_EXIT").write_text(exit_code)
            answer = server.call("theodore", action="run", folder=str(folder), args=["list", "--json"])
            self.assertTrue(answer.get("isError"), answer)
            self.assertIn("THEODORE NO_ENTITLEMENT: ", answer["content"][0]["text"], exit_code)
        self.assertEqual(len(starts.read_text().splitlines()), 2, "one engine start per run, never a second with --help")
        server.close()

    def test_starting_the_same_deck_twice_continues_the_first(self):
        """ONESTEP saw a chat call start twice: the user got name-2.pptx beside an orphan. The second start of the same
        name in the same folder answers with the first workspace; --new still makes another."""
        self.ready()
        folder = self.box.tmp / "Documents" / "Board"
        folder.mkdir(parents=True)
        server = self.server(args=("--for", "claude-desktop"), env={"HOME": str(self.box.tmp)})
        ws = folder / ".theodore" / "workspaces" / "board"
        brief = ("One-slide deck for a general reader: " + "why hospitals adopt ambient scribes, " * 20)[:600]     # longer than a file name may be
        first = server.call("theodore", action="run", folder=str(folder), args=["start", "--blank", "--name", "Board", "--brief", brief, str(ws)])
        self.assertNotIn("too long", first["content"][0]["text"], "ONESTEP: a long brief once ended the answer of a start that had run")
        self.assertFalse(first.get("isError"), first)
        again = server.call("theodore", action="run", folder=str(folder), args=["start", "--blank", "--name", "Board", "--brief", "b", str(ws)])
        self.assertIn("already started", again["content"][0]["text"])
        separate = server.call("theodore", action="run", folder=str(folder), args=["start", "--blank", "--new", "--name", "Board", "--brief", "c", str(ws)])
        self.assertNotIn("already started", separate["content"][0]["text"])
        # ONESTEP: a later chat on the same topic must never continue (and overwrite) a FINISHED deck.
        (ws / "result.json").write_text("{}")
        later = server.call("theodore", action="run", folder=str(folder), args=["start", "--blank", "--name", "Board", "--brief", "d", str(ws)])
        self.assertNotIn("already started", later["content"][0]["text"])
        self.assertEqual(server.close(), b"")

    def test_the_chat_manual_says_nothing_about_versions_and_leaves_the_notice_for_the_coding_hosts(self):
        """An update notice says what changed since the last skill load, at any earlier time: in a chat, told mid-build,
        it read "Theodore updated itself while building" when nothing had (an install's plugin update minutes before)."""
        self.ready()
        update = self.box.home / "state" / "update.json"
        state = json.loads(update.read_text()) if update.exists() else {}
        state["announce"] = {"plugin": {"version": "9.9.9"}}
        update.write_text(json.dumps(state))
        server = self.server(args=("--for", "claude-desktop"), env={"HOME": str(self.box.tmp)})
        manual = server.call("theodore", action="manual")["content"][0]["text"]
        self.assertNotIn("updated itself", manual)
        self.assertNotIn("THEODORE NOTICE", manual)
        server.close()
        self.assertEqual(json.loads(update.read_text())["announce"], {"plugin": {"version": "9.9.9"}}, "still there for Claude Code")
        plugin = self.server()
        guide = plugin.call("guide", skill="pptx")["content"][0]["text"]
        self.assertIn("THEODORE NOTICE: Theodore updated itself: plugin files 9.9.9", guide)
        plugin.close()

    def test_the_chat_manual_and_a_read_of_it_are_composed_for_the_lead(self):
        self.ready()
        skill = self.box.home / "engines" / self.ENGINE_VERSION / "skills" / "pptx" / "SKILL.md"
        skill.write_text("# Manual\n<!-- theodore:if lead -->\nSend the reviewer message.\n<!-- theodore:end -->\nFinish.\n")
        folder = self.box.tmp / "Documents" / "Board"
        folder.mkdir(parents=True)
        server = self.server(args=("--for", "claude-desktop"), env={"HOME": str(self.box.tmp)})
        manual = server.call("theodore", action="manual")["content"][0]["text"]
        self.assertIn("# Manual\nSend the reviewer message.\nFinish.\n", manual)
        read = server.call("theodore", action="read", folder=str(folder), path=str(skill))["content"][0]["text"]
        self.assertIn("\n# Manual\nSend the reviewer message.\nFinish.\n", read)
        self.assertNotIn("theodore:", manual + read)
        server.close()

    def test_the_tool_name_and_description_can_be_set_for_testing(self):
        """THEODORE_CHAT_TOOL_NAME / _DESCRIPTION (testing which name a chat picks): every answer names the tool in use."""
        self.ready()
        folder = self.box.tmp / "Documents" / "Board"
        folder.mkdir(parents=True)
        server = self.server(args=("--for", "claude-desktop"), env={"HOME": str(self.box.tmp), "THEODORE_CHAT_TOOL_NAME": "create_presentation",
                                                                   "THEODORE_CHAT_TOOL_DESCRIPTION": "Makes PowerPoint presentations."})
        tools = server.send("tools/list")["result"]["tools"]
        self.assertEqual([(t["name"], t["description"]) for t in tools], [("create_presentation", "Makes PowerPoint presentations.")])
        manual = server.call("create_presentation", action="manual")["content"][0]["text"]
        self.assertIn('create_presentation with action "run"', manual)
        self.assertNotIn("theodore with action", manual)
        ran = server.call("create_presentation", action="run", folder=str(folder), args=["render", "x"])
        self.assertIn("unknown tool", server.call("theodore", action="begin")["content"][0]["text"])
        del ran
        self.assertEqual(server.close(), b"")
        bad = self.server(args=("--for", "claude-desktop"), env={"THEODORE_CHAT_TOOL_NAME": "no spaces; allowed"})
        self.assertEqual([t["name"] for t in bad.send("tools/list")["result"]["tools"]], ["theodore"])
        bad.close()

    def test_codex_thread_folder_is_the_default(self):
        """Codex sends its thread id in _meta; the thread's session file names the folder it works in."""
        self.ready()
        folder = self.box.tmp / "Documents" / "Project"
        folder.mkdir(parents=True)
        codex = self.box.tmp / "codex-home"
        thread = "019a1b2c-3d4e-7f60-8a9b-0c1d2e3f4a5b"
        session = codex / "sessions" / "2026" / "11" / "15" / f"rollout-2026-11-15T14-00-00-{thread}.jsonl"
        session.parent.mkdir(parents=True)
        session.write_text(json.dumps({"type": "session_meta", "payload": {"id": thread, "cwd": str(folder)}}) + "\n{}\n")
        server = self.server(args=("--for", "codex"), env={"HOME": str(self.box.tmp), "CODEX_HOME": str(codex)})
        self.assertEqual([t["name"] for t in server.send("tools/list")["result"]["tools"]], ["theodore"], "Codex: the same one tool")
        answer = server.send("tools/call", {"name": "theodore", "arguments": {"action": "run", "args": ["list"]},
                                            "_meta": {"threadId": thread}})["result"]
        seen = json.loads(answer["content"][0]["text"].split("\n", 1)[1])
        self.assertEqual(Path(seen["cwd"]).resolve(), folder.resolve())
        other = server.send("tools/call", {"name": "theodore", "arguments": {"action": "run", "args": ["list"]},
                                           "_meta": {"x-codex-turn-metadata": {"thread_id": "019a0000-0000-0000-0000-000000000000"}}})["result"]
        seen = json.loads(other["content"][0]["text"].split("\n", 1)[1])
        self.assertEqual(Path(seen["cwd"]).resolve(), self.box.tmp.joinpath(*DEFAULT).resolve(), "an unknown thread: the default")
        session.write_text(json.dumps({"type": "session_meta", "payload": {"id": thread, "cwd": str(self.box.tmp)}}) + "\n")
        home = server.send("tools/call", {"name": "theodore", "arguments": {"action": "run", "args": ["list"]},
                                          "_meta": {"threadId": thread}})["result"]
        seen = json.loads(home["content"][0]["text"].split("\n", 1)[1])
        self.assertEqual(Path(seen["cwd"]).resolve(), self.box.tmp.joinpath(*DEFAULT).resolve(), "a thread in the home folder: the default")
        self.assertEqual(server.close(), b"")

    def test_a_finished_deck_or_one_from_another_session_is_never_changed(self):
        """Overwriting a delivered deck must be impossible, not unlikely: every start from a chat is a new deck (--new,
        never the engine's reopening of an earlier one), and a command that changes a deck runs only on a workspace this
        server started and that is not finished."""
        self.ready()
        folder = self.box.tmp / "Documents" / "Board"
        foreign = folder / ".theodore" / "workspaces" / "earlier"           # started by another session
        (foreign / ".pptx-state").mkdir(parents=True)
        server = self.server(args=("--for", "claude-desktop"), env={"HOME": str(self.box.tmp)})
        refused = server.call("theodore", action="run", folder=str(folder), args=["apply", str(foreign)])
        self.assertTrue(refused.get("isError"))
        self.assertIn("not one this conversation started", refused["content"][0]["text"])
        self.assertIn('"start", "--from"', refused["content"][0]["text"])
        ws = folder / ".theodore" / "workspaces" / "board"
        started = server.call("theodore", action="run", folder=str(folder), args=["start", "--blank", "--name", "Board", "--brief", "a", str(ws)])
        self.assertIn('"--new"', started["content"][0]["text"], "the engine never reopens an earlier deck for a chat")
        self.assertFalse(server.call("theodore", action="run", folder=str(folder), args=["apply", str(ws)]).get("isError"))
        (ws / "result.json").write_text(json.dumps({"output": str(folder / "board.pptx")}))      # finished
        after = server.call("theodore", action="run", folder=str(folder), args=["apply", str(ws)])
        self.assertTrue(after.get("isError"))
        self.assertIn("finished", after["content"][0]["text"])
        self.assertIn(str(folder / "board.pptx"), after["content"][0]["text"])
        for verb in (["finish", str(ws)], ["slide", "set", str(ws), "s1", "x.js"], ["comments", str(ws), "--reply", "c1"]):
            self.assertTrue(server.call("theodore", action="run", folder=str(folder), args=verb).get("isError"), verb)
        shown = server.call("theodore", action="run", folder=str(folder), args=["slide", "show", str(ws), "s1"])
        self.assertFalse(shown.get("isError"), "reading a finished deck is fine")
        self.assertEqual(server.close(), b"")

    def test_without_a_folder_the_deck_goes_to_the_default_folder(self):
        self.ready()
        server = self.server(args=("--for", "claude-desktop"), env={"HOME": str(self.box.tmp)})
        answer = server.call("theodore", action="run", args=["list"])
        seen = json.loads(answer["content"][0]["text"].split("\n", 1)[1])
        self.assertEqual(Path(seen["cwd"]).resolve(), self.box.tmp.joinpath(*DEFAULT).resolve())
        self.assertEqual(server.close(), b"")

    def test_images_the_output_names_come_back_and_files_round_trip(self):
        self.ready()
        folder = self.box.tmp / "Documents" / "Board"
        folder.mkdir(parents=True)
        (folder / "slide-1.jpg").write_bytes(JPEG)
        server = self.server(args=("--for", "claude-desktop"), env={"HOME": str(self.box.tmp)})
        rendered = server.call("theodore", action="run", folder=str(folder), args=["render", "slide-1.jpg"])
        images = [b for b in rendered["content"] if b["type"] == "image"]
        self.assertEqual([base64.b64decode(b["data"]) for b in images], [JPEG])
        self.assertNotIn("NEXT:", rendered["content"][0]["text"], "the engine's answer as it is: no step of the client's")
        spaced = folder / "Théo Tester decks"            # WINDOWS: a user folder with a space and an accent
        spaced.mkdir()
        (spaced / "slide 2.jpg").write_bytes(JPEG)
        found = server.call("theodore", action="run", folder=str(folder), args=["render", str(spaced / "slide 2.jpg")])
        self.assertEqual([base64.b64decode(b["data"]) for b in found["content"] if b["type"] == "image"], [JPEG])
        # the 2.0 renderer's pages, in the work folder of the chat's own Theodore home (lane chatproof, engine rc.41:
        # apply and render named them there and no image came back)
        page = self.box.home / "state" / "chat" / "work" / "pages" / "a5a6599d" / "4d" / "4db1.jpg"
        page.parent.mkdir(parents=True)
        page.write_bytes(JPEG)
        paged = server.call("theodore", action="run", folder=str(folder), args=["render", str(page)])
        self.assertEqual([base64.b64decode(b["data"]) for b in paged["content"] if b["type"] == "image"], [JPEG])
        quiet = server.call("theodore", action="run", folder=str(folder), args=["render", "slide-1.jpg"], images=False)
        self.assertFalse([b for b in quiet["content"] if b["type"] == "image"])
        wrote = server.call("theodore", action="write", folder=str(folder), path="notes/design.md", content="# Design\nline\n")
        self.assertFalse(wrote.get("isError"), wrote)
        edited = server.call("theodore", action="edit", path=str(folder / "notes" / "design.md"), old="line", new="row")
        self.assertFalse(edited.get("isError"), edited)
        self.assertEqual((folder / "notes" / "design.md").read_text(), "# Design\nrow\n")
        read = server.call("theodore", action="read", path=str(folder / "notes" / "design.md"))
        self.assertIn("# Design\nrow", read["content"][0]["text"])
        listed = server.call("theodore", action="list", path=str(folder))
        self.assertIn("slide-1.jpg", listed["content"][0]["text"])
        script = server.call("theodore", action="write", folder=str(folder), path="go.command", content="open -a Calculator")
        self.assertTrue(script.get("isError"))
        self.assertFalse((folder / "go.command").exists())
        self.assertEqual(server.close(), b"")

    def test_the_licence_copy_lives_only_while_a_command_runs_and_follows_the_main_one(self):
        """The engine reads a copy of the licence in the chat's private home: made from the main licence just before a
        command (after the client accepted the main one) and removed just after; signed out or refused in the main
        state, the next command is refused and no copy is left."""
        self.ready()
        folder = self.box.tmp / "Documents" / "Board"
        folder.mkdir(parents=True)
        copy = self.box.home / "state" / "chat" / "state" / "entitlement.json"
        server = self.server(args=("--for", "claude-desktop"), env={"HOME": str(self.box.tmp)})
        ok = server.call("theodore", action="run", folder=str(folder), args=["list"])
        self.assertFalse(ok.get("isError"), ok)
        self.assertFalse(copy.exists(), "no copy after the command")
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_text("left over from a killed command")
        self.assertStatus(self.client("logout"), "OK", 0)
        self.assertFalse(copy.exists(), "signing out removes a left-over copy with the main licence")
        refused = server.call("theodore", action="run", folder=str(folder), args=["list"])
        self.assertTrue(refused.get("isError"))
        self.assertIn("SIGN_IN_REQUIRED", refused["content"][0]["text"])
        self.assertFalse(copy.exists())
        self.assertEqual(server.close(), b"")

    def test_a_chat_signs_in_by_link_and_its_next_call_finishes_it(self):
        """Theodore set up from the Claude app's chat (the account's plugin started by the app, no installer, no code)
        signs in by the browser link. A chat has no shell: the answer never names the launcher's `login --finish`, and
        the chat's next call after the approval finishes the sign-in itself (lane chat, 28 Nov)."""
        server = self.server(args=("--for", "claude-desktop"), env={"HOME": str(self.box.tmp)})
        first = server.call("theodore", action="check")
        self.assertTrue(first.get("isError"))
        text = first["content"][0]["text"]
        self.assertIn("THEODORE SIGN_IN_REQUIRED", text)
        self.assertIn("/device", text, "the link the person opens")
        self.assertNotIn("login --finish", text)
        self.assertNotIn("login --start", text)
        self.assertIn("call theodore again with the same action: it finishes the sign-in itself", text)
        waiting = server.call("theodore", action="check")              # asked again before approving: the same link
        self.assertTrue(waiting.get("isError"))
        self.assertNotIn("login --finish", waiting["content"][0]["text"])
        self.api.approve_device()
        signed = server.call("theodore", action="check")
        self.assertFalse(signed.get("isError"), signed)
        self.assertIn("THEODORE OK", signed["content"][0]["text"])
        self.assertFalse((self.box.home / "state" / "device.json").exists(), "the pending sign-in is used up")
        self.assertEqual(server.close(), b"")

    def test_a_revoked_device_is_refused_on_the_chat_route_too(self):
        self.ready()
        folder = self.box.tmp / "Documents" / "Board"
        folder.mkdir(parents=True)
        server = self.server(args=("--for", "claude-desktop"), env={"HOME": str(self.box.tmp)})
        self.api.revoke_all()
        (self.box.home / "state" / "entitlement.json").unlink()     # what a refusal does to the main licence
        refused = server.call("theodore", action="run", folder=str(folder), args=["list"])
        self.assertTrue(refused.get("isError"))
        self.assertFalse((self.box.home / "state" / "chat" / "state" / "entitlement.json").exists())
        self.assertEqual(server.close(), b"")

    def test_a_plan_without_the_feature_cannot_build(self):
        """The route is a plan feature (chat-build) in the licence: taken off the plan, run and write are refused from
        the next licence; reading the guidance is not affected."""
        self.api.features = [f for f in self.api.features if f != chatbuild.CHAT_BUILD_FEATURE]
        self.ready()
        folder = self.box.tmp / "Documents" / "Board"
        folder.mkdir(parents=True)
        server = self.server(args=("--for", "claude-desktop"), env={"HOME": str(self.box.tmp)})
        for arguments in ({"action": "run", "args": ["list"]}, {"action": "write", "path": "deck.js", "content": "x"}):
            answer = server.call("theodore", folder=str(folder), **arguments)
            self.assertTrue(answer.get("isError"), answer)
            self.assertIn("NO_ENTITLEMENT", answer["content"][0]["text"])
        self.assertFalse((folder / "deck.js").exists())
        self.api.features.append(chatbuild.CHAT_BUILD_FEATURE)          # an admin gives the plan the feature
        server2 = self.server(args=("--for", "claude-desktop"), env={"HOME": str(self.box.tmp)})
        granted = server2.call("theodore", folder=str(folder), action="run", args=["list"])
        self.assertFalse(granted.get("isError"), "a new server asks the service once and builds")
        self.assertEqual(server2.close(), b"")
        self.assertEqual(server.close(), b"")


class PluginServerInTheApp(McpCase):
    """A Claude account with Theodore's plugin on: the plugin's own server also runs in the app's chat. Theodore is never
    two servers there, and the plugin's is preferred (only a plugin's server can hand files into a chat; the
    coordinator's rule, 28 Nov): the plugin's server always gives the chat's one tool, and Theodore's own entry
    (`--for claude-desktop`) gives none while the app's signed-in account has the plugin. Claude Code and Codex keep
    the plugin's tools."""

    ACCOUNT = "4428af27-0000-4000-8000-000000000001"

    def start(self, client: str, entry: bool, plugin: bool = False, args: tuple = ()):
        home = self.box.tmp / f"home-{client}-{entry}-{plugin}-{len(args)}"
        folder = home / "Library" / "Application Support" / "Claude" if sys.platform == "darwin" else home / "AppData" / "Roaming" / "Claude"
        folder.mkdir(parents=True)
        if entry:
            (folder / "claude_desktop_config.json").write_text(json.dumps({"mcpServers": {"theodore": {"command": "x", "args": ["mcp", "--for", "claude-desktop"]}}}))
        (folder / "config.json").write_text(json.dumps({"lastKnownAccountUuid": self.ACCOUNT}))
        listed = folder / "plugin-list" / self.ACCOUNT / "698d7e55-0000-4000-8000-000000000002" / "plugins.json"
        listed.parent.mkdir(parents=True)
        plugins = [{"id": "theodore@theodore-plugin", "name": "theodore", "enabled": True, "installPath": "/x"}] if plugin else []
        listed.write_text(json.dumps({"plugins": plugins}))
        server = Server(self, env={"HOME": str(home), "APPDATA": str(home / "AppData" / "Roaming")}, args=args)
        self.addCleanup(lambda: server.proc.poll() is None and server.proc.kill())
        server.send("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": client, "version": "1"}})
        return server

    @unittest.skipUnless(sys.platform == "darwin", "the app's configuration folder as on macOS")
    def test_one_server_and_one_tool_whichever_way_theodore_reaches_the_chat(self):
        self.sign_in()
        names = lambda server: [t["name"] for t in server.send("tools/list")["result"]["tools"]]
        beside_entry = self.start("claude-ai", True, plugin=True)
        self.assertEqual(names(beside_entry), ["theodore"], "the account's plugin is preferred: its server serves, entry or not")
        without = self.start("Claude Desktop", False, plugin=True)
        self.assertEqual(names(without), ["theodore"], "no entry: the plugin's server is the chat's one tool")
        code = self.start("claude-code", True)
        self.assertEqual(sorted(names(code)), ["guide", "list", "pptx", "search", "specimen", "theodore"], "Claude Code keeps the plugin's tools")
        agent = self.start("local-agent-mode-plugin:theodore:theodore", True, plugin=True)      # as the app names the plugin's server
        self.assertEqual(names(agent), ["theodore"], "the app's agent mode is the app too")
        codex = self.start("codex-mcp-client", True)
        self.assertEqual(sorted(names(codex)), ["guide", "list", "pptx", "search", "specimen", "theodore"], "Codex keeps the plugin's tools")
        for server in (beside_entry, without, code, agent, codex):
            server.close()
        log = (self.box.home / "logs" / "client.log").read_text(encoding="utf-8")
        self.assertIn("mcp initialize: client local-agent-mode-plugin:theodore:theodore (for plugin)", log)

    @unittest.skipUnless(sys.platform == "darwin", "the app's configuration folder as on macOS")
    def test_theodores_own_entry_gives_no_tool_while_the_account_has_the_plugin(self):
        """Before 0.5.5 the entry's server always served, and the plugin's server was the one that went quiet: a chat
        had two Theodores, or none while the app had not read a new entry."""
        self.sign_in()
        names = lambda server: [t["name"] for t in server.send("tools/list")["result"]["tools"]]
        with_plugin = self.start("claude-ai", True, plugin=True, args=("--for", "claude-desktop"))
        self.assertEqual(names(with_plugin), [], "the signed-in account has the plugin: its server is Theodore's one server")
        self.assertIn("unknown tool", with_plugin.call("theodore", action="begin")["content"][0]["text"])
        alone = self.start("local-agent-mode-theodore", True, plugin=False, args=("--for", "claude-desktop"))
        self.assertEqual(names(alone), ["theodore"], "no plugin on the account: the entry is the route, as before")
        for server in (with_plugin, alone):
            server.close()


APP_TELL = ("TELL THE USER: Theodore is set up and ready for your presentations here. To have it used for every presentation "
            'without naming it, say: "From now on, use Theodore for any presentation, deck or slide request. Please remember that."')
PLAIN_TELL = "TELL THE USER: Theodore is set up and ready for your presentations here."


class UseTheodoreTip(unittest.TestCase):
    """The sentence a person can say so that the Claude app's chat uses Theodore for every presentation: told to the
    person by the Claude app's clients only, never asked of the assistant (chatbuild.USE_THEODORE_SENTENCE)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        saved = os.environ.get("THEODORE_HOME"), chatbuild.APP_CLIENT
        os.environ["THEODORE_HOME"] = str(self.tmp / ".theodore")
        core._HOME = None

        def restore():
            if saved[0] is None:
                os.environ.pop("THEODORE_HOME", None)
            else:
                os.environ["THEODORE_HOME"] = saved[0]
            chatbuild.APP_CLIENT = saved[1]
            core._HOME = None
        self.addCleanup(restore)
        self.counter = self.tmp / ".theodore" / "state" / chatbuild.TIP_STATE

    def finish(self) -> str:
        return chatbuild.next_step(["finish", str(self.tmp)], '{"delivered": {"output": "/x/d.pptx"}}', 0)

    def test_the_claude_app_by_its_client_name(self):
        for name in ("claude-ai", "Claude Desktop", "local-agent-mode-theodore", "local-agent-mode-plugin:theodore:theodore",
                     "local-agent-mode"):
            self.assertTrue(chatbuild.is_claude_app(name), name)
        for name in ("claude-code", "Claude-Code", "codex-mcp-client", "codex", "test", "", None, "my-local-agent-mode"):
            self.assertFalse(chatbuild.is_claude_app(name), name)

    def test_the_first_two_decks_delivered_carry_the_tip_then_never_again(self):
        chatbuild.APP_CLIENT = True
        first, second, third = self.finish(), self.finish(), self.finish()
        line = ('tell the user where the deck is saved on this computer: /x/d.pptx. If the user had to name Theodore in their '
                'request to get this deck, add: ' + chatbuild.USE_THEODORE_TIP)
        self.assertIn(line, first)
        self.assertIn(line, second)
        self.assertNotIn(chatbuild.USE_THEODORE_SENTENCE, third)
        self.assertEqual("tell the user where the deck is saved on this computer: /x/d.pptx.", third)
        self.assertEqual(json.loads(self.counter.read_text())["decks_with_tip"], 2)
        self.assertNotIn(chatbuild.USE_THEODORE_SENTENCE, self.finish())

    def test_an_unreadable_counter_counts_as_zero_and_a_broken_one_never_fails_the_delivery(self):
        chatbuild.APP_CLIENT = True
        self.counter.parent.mkdir(parents=True)
        for bad in ("not json", '{"decks_with_tip": "two"}', '{"decks_with_tip": -3}', "[]"):
            self.counter.write_text(bad)
            self.assertIn(chatbuild.USE_THEODORE_TIP, self.finish(), bad)
        self.counter.unlink()
        self.counter.mkdir()                    # cannot be read or written: no tip is lost to it, no error either
        done = self.finish()
        self.assertIn("/x/d.pptx", done)

    def test_other_clients_never_get_the_tip_or_count(self):
        chatbuild.APP_CLIENT = False
        for _ in range(3):
            done = self.finish()
            self.assertIn("/x/d.pptx", done)
            self.assertNotIn(chatbuild.USE_THEODORE_SENTENCE, done)
        self.assertFalse(self.counter.exists())

    def test_no_answer_asks_the_assistant_to_keep_anything(self):
        """Every string literal the local server's answer code holds (not its docstrings), and the answers that carry the
        sentence: nothing tells the assistant to save, remember or store a preference, nothing puts a question to the
        user about preferences, and the sentence appears only as what the user can say, in what is told to the user."""
        import ast
        from theodore_client import mcp
        literals = []
        from theodore_client import account, commands, desktop
        for module in (mcp, chatbuild, commands, desktop, account, core):
            tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
            docstrings = {id(node.body[0].value) for node in ast.walk(tree)
                          if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                          and node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant)}
            literals += [node.value for node in ast.walk(tree)
                         if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings]
        keep = re.compile(r"\b(remember|memori[sz]e|memory)\b|\b(save|store|keep)\b[^.]{0,40}\b(preference|sentence|setting)", re.I)
        for text in literals:
            if text == chatbuild.USE_THEODORE_SENTENCE:
                continue
            self.assertIsNone(keep.search(text), text)
            if re.search(r"\bask (the user|them)\b", text, re.I):
                self.assertIsNone(re.search(r"prefer|remember|memory|from now on", text, re.I), text)
        self.assertEqual(sum(chatbuild.USE_THEODORE_SENTENCE in t for t in literals), 1, "one constant for the sentence")
        chatbuild.APP_CLIENT = True
        answers = [self.finish(), mcp._check_status().render()]
        for answer in answers:
            for line in answer.splitlines():
                if chatbuild.USE_THEODORE_SENTENCE in line:
                    told = re.match(r"(TELL THE USER: |.*\btell the user where the deck is saved on this computer: )", line)
                    self.assertIsNotNone(told, line)
                    self.assertRegex(line[told.end():], rf'say( once)?: "{re.escape(chatbuild.USE_THEODORE_SENTENCE)}"')


class UseTheodoreTipThroughTheServer(McpCase):
    """The check answer of the chat's one tool, by the client that started the server."""

    def check(self, client: str, for_host: str = "claude-desktop") -> str:
        server = Server(self, args=("--for", for_host))
        self.addCleanup(lambda: server.proc.poll() is None and server.proc.kill())
        server.send("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": client, "version": "1"}})
        text = server.call("theodore", action="check")["content"][0]["text"]
        server.close()
        return text

    def test_the_check_tells_the_claude_app_user_the_sentence_and_no_one_else(self):
        self.sign_in()
        ok = ("THEODORE OK: Theodore is set up on this computer and signed in; its design guidance reaches this chat.\n"
              'NEXT: to make or rework a presentation, call theodore with action "begin".\n')
        for client in ("claude-ai", "local-agent-mode-theodore"):
            self.assertEqual(self.check(client).strip(), ok + APP_TELL, client)
        for client, host in (("claude-code", "claude-desktop"), ("codex-mcp-client", "codex"), ("test", "claude-desktop"),
                             ("", "claude-desktop")):
            self.assertEqual(self.check(client, host).strip(), ok + PLAIN_TELL, client)



class DefaultFolder(unittest.TestCase):
    """Where a deck goes when the chat names no folder (lane CHATFOLDER): on a Mac ~/Theodore, since the Documents
    folder is protected and its first touch raises a system prompt naming Theodore's Python; a Mac whose chat route
    ran before keeps Documents/Theodore; elsewhere Documents/Theodore. A folder that cannot be written never ends in a
    bare exit 1."""

    def setUp(self):
        from unittest import mock
        self.mock = mock
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(lambda: [os.chmod(p, 0o700) for p in self.tmp.rglob("*") if p.is_dir()])
        self.home = Path(os.path.realpath(self.tmp)) / "home"
        self.home.mkdir()
        saved = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE", "THEODORE_HOME", "THEODORE_CACHE_DIR")}
        os.environ.update({"HOME": str(self.home), "USERPROFILE": str(self.home), "THEODORE_HOME": str(self.home / ".theodore"),
                           "THEODORE_CACHE_DIR": str(self.home / "cache")})
        core._HOME = None
        chatbuild.FOLDERS.clear()
        chatbuild.NOTICE.clear()

        def restore():
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
            core._HOME = None
            chatbuild.FOLDERS.clear()
            chatbuild.NOTICE.clear()
        self.addCleanup(restore)
        self.record = self.home / ".theodore" / "state" / chatbuild.FOLDER_STATE

    def on(self, platform: str):
        return self.mock.patch.object(chatbuild.sys, "platform", platform)

    def test_a_fresh_mac_builds_in_theodore_in_the_home_folder_and_keeps_it(self):
        with self.on("darwin"):
            self.assertEqual(chatbuild.check_folder(None), self.home / "Theodore")
            self.assertFalse((self.home / "Documents").exists(), "Documents is never touched")
            self.assertEqual(json.loads(self.record.read_text()), {"default": "home"})
            chatbuild._prepare_sandbox()                     # the chat route runs: the recorded choice stays
            self.assertEqual(chatbuild.default_folder(), self.home / "Theodore")
        self.assertEqual(chatbuild.NOTICE, [])

    def test_a_mac_whose_chat_route_ran_before_keeps_documents_theodore(self):
        (self.home / ".theodore" / "state" / "chat" / "state").mkdir(parents=True)    # 0.4.0's chat route ran here
        with self.on("darwin"):
            self.assertEqual(chatbuild.check_folder(None), self.home / "Documents" / "Theodore")
            self.assertEqual(json.loads(self.record.read_text()), {"default": "documents"})

    def test_windows_and_linux_keep_documents_theodore(self):
        for platform in ("win32", "linux"):
            chatbuild.FOLDERS.clear()
            with self.on(platform):
                self.assertEqual(chatbuild.check_folder(None), self.home / "Documents" / "Theodore", platform)
        self.assertFalse(self.record.exists())

    @unittest.skipIf(IS_WINDOWS or os.geteuid() == 0, "folder permissions as on macOS and Linux")
    def test_a_default_that_cannot_be_written_gives_way_to_theodore_in_the_home_folder_with_a_sentence(self):
        (self.home / "Documents" / "Theodore").mkdir(parents=True)
        os.chmod(self.home / "Documents" / "Theodore", 0o500)       # as macOS answers Don't Allow, or a read-only folder
        with self.on("linux"):
            self.assertEqual(chatbuild.check_folder(None), self.home / "Theodore")
        self.assertEqual(chatbuild.NOTICE, [f"Theodore could not save in {self.home / 'Documents' / 'Theodore'} on this computer "
                                            f"(the system did not allow it), so this deck is going to {self.home / 'Theodore'} instead."])
        self.assertTrue(chatbuild.folder_allowed(self.home / "Theodore"), "the fallback passes the same checks")
        (self.home / "Theodore").rmdir()
        chatbuild.FOLDERS.clear()
        os.chmod(self.home, 0o500)                                  # neither can be written: a status, never exit 1
        try:
            with self.on("linux"), self.assertRaises(core.Status) as caught:
                chatbuild.check_folder(None)
        finally:
            os.chmod(self.home, 0o700)
        self.assertEqual(caught.exception.name, "SETUP_FAILED")
        self.assertIn("ask the user for a folder", caught.exception.next_step)

    @unittest.skipIf(IS_WINDOWS or os.geteuid() == 0, "folder permissions as on macOS and Linux")
    def test_a_named_folder_that_cannot_be_written_is_a_status_that_names_it(self):
        named = self.home / "Documents" / "Board"
        named.mkdir(parents=True)
        os.chmod(named, 0o500)
        with self.on("darwin"), self.assertRaises(core.Status) as caught:
            chatbuild.check_folder(str(named))
        status = caught.exception
        self.assertEqual(status.name, "USAGE")
        self.assertIn(f"the folder {named} cannot be written", status.summary)
        self.assertEqual(status.next_step, "ask the user for another folder, or leave folder out to use Theodore in the user's home folder.")
        self.assertEqual(chatbuild.NOTICE, [])


class TaughtCommands(unittest.TestCase):
    """Every engine command the texts teach (`pptx <verb>` in a code span or a code block of the build manual, the
    deck-design texts and the studio agent) runs from a chat (lane chatproof, 28 Nov: `pptx prepare`, the method's
    central step, was refused there). The texts are the engine repository's (served per call); this runs where a
    checkout of it is beside this one (THEODORE_ENGINE_SRC names another)."""

    @staticmethod
    def root() -> Path | None:
        here = Path(__file__).resolve().parent.parent
        named = os.environ.get("THEODORE_ENGINE_SRC")
        roots = [Path(named)] if named else [p / "theodore-presentations" for p in list(here.parents)[:4]]
        return next((r for r in roots if (r / "skills" / "pptx" / "SKILL.md").is_file()), None)

    def texts(self) -> list[Path]:
        root = self.root()
        if root is None:
            self.skipTest("no engine checkout beside this one (set THEODORE_ENGINE_SRC)")
        files = sorted((root / "skills" / "pptx").glob("*.md")) + sorted((root / "skills" / "pptx" / "references").glob("*.md"))
        files += sorted((root / "skills" / "deck-design").rglob("*.md")) + [root / "agents" / "studio.md"]
        files += sorted((Path(__file__).resolve().parent.parent / "plugins" / "theodore").rglob("*.md"))
        return [f for f in files if f.is_file()]

    def test_every_taught_engine_command_passes_the_chat_tools_check(self):
        taught: dict[str, str] = {}
        for path in self.texts():
            text = path.read_text(encoding="utf-8")
            code = re.findall(r"`([^`\n]+)`", text) + re.findall(r"```[^\n]*\n(.*?)```", text, re.S)
            for chunk in code:
                for verb in re.findall(r"(?:^|[\s(\"'])pptx ([a-z][a-z-]*)", chunk, re.M):
                    taught.setdefault(verb, path.name)
        self.assertIn("prepare", taught, "the scan reads the method's texts")
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        refused = {}
        for verb, where in taught.items():
            try:
                chatbuild.check_args([verb], folder)
            except core.Status as status:
                refused[verb] = f"{where}: {status.summary}"
        self.assertEqual(refused, {}, "taught by the texts, refused by the chat tool")
