"""What must stay true of the repository itself: the stubs, the generated copies, the pins, the contract, and
the limits the hosts put on a plugin (no bin/, no lockfile at the plugin root, one hook, text files only)."""

from __future__ import annotations

import contextlib
import hashlib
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
import zipfile
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "theodore"
SCRIPTS = PLUGIN / "skills" / "pptx" / "scripts"
FIXTURES = ROOT / "tests" / "fixtures"
sys.path.insert(0, str(ROOT / "client"))
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "runtime" / "build"))

SKIP_DIRS = {".git", "__pycache__", "dist", ".cache", ".scratch"}


def repo_files(base: Path = ROOT) -> list[Path]:
    found = []
    for path in base.rglob("*"):
        rel = path.relative_to(ROOT).parts
        if rel[:2] == ("ci", "out"):          # the local runner's outputs (git-ignored)
            continue
        if path.is_file() and not (set(rel) & SKIP_DIRS) and path.name != ".DS_Store":
            found.append(path)
    return found


def frontmatter(text: str) -> dict[str, str]:
    lines = text.split("\n")
    assert lines[0] == "---"
    end = lines.index("---", 1)
    return {line.split(":", 1)[0]: line for line in lines[1:end]}


# The engine commit whose skill description each stub copies, read with `git show`, so whatever branch the engine checkout
# is on does not matter (None: the checked-out file). deck-design's "... data or file mechanics alone." comes from
# f681ddb6 (lane/method-fixes, engine rc.34): a request that mixes figures with new slides is design work too.
# Both from 43a89f6e (fix/skill-descriptions-deliverable, lane chat-route): pptx is installed for every deck in any
# format and delivers an editable PowerPoint file; deck-design opens as the method for the decks pptx builds.
ENGINE_DESCRIPTIONS_COMMITS = {"pptx": "43a89f6e", "deck-design": "43a89f6e"}


def engine_skill(source_root: Path, skill: str) -> str:
    commit = ENGINE_DESCRIPTIONS_COMMITS.get(skill)
    if commit:
        shown = subprocess.run(["git", "-C", str(source_root), "show", f"{commit}:skills/{skill}/SKILL.md"], capture_output=True)
        if shown.returncode == 0:
            return shown.stdout.decode("utf-8")
        raise unittest.SkipTest(f"the engine checkout does not have commit {commit} yet")
    return (source_root / "skills" / skill / "SKILL.md").read_text(encoding="utf-8")


class Stubs(unittest.TestCase):
    def test_name_and_description_are_byte_identical_to_the_source_skills(self):
        for skill in ("pptx", "deck-design"):
            stub = frontmatter((PLUGIN / "skills" / skill / "SKILL.md").read_text(encoding="utf-8"))
            source = frontmatter((FIXTURES / "frontmatter" / f"{skill}.txt").read_text(encoding="utf-8"))
            self.assertEqual(stub["name"].encode(), source["name"].encode(), skill)
            self.assertEqual(stub["description"].encode(), source["description"].encode(), skill)
            # Theodore asks for high effort for its own work (the owner, 2026-11-22, on that day's measurements; it reverses
            # his rule of 2026-11-19 that a stub names none). The rest of the session keeps the user's own setting.
            self.assertEqual(sorted(stub), ["allowed-tools", "description", "effort", "name"])
            self.assertEqual(stub["effort"], "effort: high", skill)

    def test_fixtures_match_the_engine_repository_when_it_is_checked_out(self):
        source_root = Path(os.environ.get("THEODORE_PRESENTATIONS") or ROOT.parent / "theodore-presentations")
        if not (source_root / "skills" / "pptx" / "SKILL.md").exists():
            self.skipTest("the engine repository is not checked out beside this one")
        for skill in ("pptx", "deck-design"):
            live = frontmatter(engine_skill(source_root, skill))
            mine = frontmatter((FIXTURES / "frontmatter" / f"{skill}.txt").read_text(encoding="utf-8"))
            self.assertEqual((live["name"], live["description"]), (mine["name"], mine["description"]), skill)

    def test_body_is_the_loader_text(self):
        flat = lambda text: " ".join(text.split())
        for skill in ("pptx", "deck-design"):
            body = (PLUGIN / "skills" / skill / "SKILL.md").read_text(encoding="utf-8").split("\n---\n", 1)[1]
            # One short paragraph, then the injected instructions (Claude Code's !`...`). After a compaction the host keeps
            # only the start of a skill's text: the paragraph that says how to load them again must come before them.
            again = (f"If the instructions below are cut short or are no longer in your context (a compacted or resumed "
                     f"conversation, a subagent), load them again with `theodore guide {skill}` before you work from them.")
            self.assertTrue(body.startswith(f'\n{again}\n\n!`sh "${{CLAUDE_SKILL_DIR}}/scripts/theodore" skill {skill}`\n'), body[:400])
            self.assertEqual(body.count("!`"), 1)
            self.assertNotIn("load them again the same way", body, "said once, before the instructions")
            self.assertIn(f'"<skill folder>\\scripts\\theodore.cmd" guide {skill}\nA first line starting `THEODORE `', body,
                          "the cmd line ends at the command; the next sentence starts its own line")
            self.assertIn(f'sh "<skill folder>/scripts/theodore" guide {skill}', body)
            self.assertIn(f'- Windows PowerShell:       & "<skill folder>\\scripts\\theodore.cmd" guide {skill}', body)
            self.assertIn(f'- Windows cmd:              "<skill folder>\\scripts\\theodore.cmd" guide {skill}', body,
                          "cmd has no call operator: its line must not start with &")
            self.assertNotIn("PowerShell or cmd", body)
            self.assertIn(f"If no {skill} instructions appear above this line", flat(body))
            self.assertIn("`=== END`", body)
            self.assertIn("A first line starting `THEODORE ` is a status", flat(body))
            self.assertIn("Never substitute another slide tool silently.", flat(body))
            self.assertIn("Give sub-agents the same command.", flat(body))
            self.assertLess(len(body), 2500, "the stub stays small")
        pptx = flat((PLUGIN / "skills" / "pptx" / "SKILL.md").read_text())
        self.assertIn("use the deck-design skill with the host's own slide tools", pptx)
        # IR3: the service's guide tool reaches every session; the shell is the way when that tool is missing.
        self.assertLess(pptx.index('call the Theodore `guide` tool with skill "pptx"'), pptx.index("run `theodore guide pptx`"))
        deck = (PLUGIN / "skills" / "deck-design" / "SKILL.md").read_text()
        self.assertIn("claude.ai/customize/connectors?modal=add-custom-connector&connectorName=Theodore", deck)
        self.assertIn('call the Theodore `guide` tool with skill "deck-design"', flat(deck))
        allowed = frontmatter(deck)["allowed-tools"]
        for tool in ("mcp__plugin_theodore_theodore__guide", "mcp__plugin_theodore_theodore__specimen", "mcp__plugin_theodore_theodore__search"):
            self.assertIn(tool, allowed, "the names Claude Code gives the plugin's tools")

    def test_the_client_compiles_without_a_warning(self):
        """A warning goes to standard error, which a host that injects a command's output puts into the skill's text."""
        import warnings
        for path in sorted((ROOT / "client").rglob("*.py")):
            with warnings.catch_warnings():
                warnings.simplefilter("error")
                compile(path.read_text(encoding="utf-8"), str(path), "exec")

    def test_no_instruction_text_or_engine_code_is_in_the_repository(self):
        for path in repo_files(PLUGIN):
            self.assertNotIn(path.suffix, (".py", ".js", ".mjs", ".ps1", ".ts", ".jsx"), f"{path}: the plugin carries no program but the launcher")
            # and Claude Code's drawing module for the style questions, which runs in Claude Code's own sandbox (no Node, no
            # process, no network): hooks/register.tsx alone (test_the_one_hook_… holds what it may call)
            if path.suffix == ".tsx":
                self.assertEqual(path, PLUGIN / "hooks" / "register.tsx")
        self.assertEqual(sorted(p.name for p in PLUGIN.iterdir()),
                         [".claude-plugin", ".mcp.json", "LICENSE", "README.md", "agents", "assets", "hooks", "logo.png", "mcp.json", "plugin.json", "scripts", "skills"])
        # The native front's command (lane C): two small scripts here; its builds are added to the archives, never committed.
        self.assertEqual(sorted(p.name for p in (PLUGIN / "scripts").iterdir()), ["theodore", "theodore.cmd"])
        # The one agent, Studio (theodore:studio in the engine's texts); its words belong to the design text, not to this repository.
        self.assertEqual(sorted(p.name for p in (PLUGIN / "agents").iterdir()), ["studio.md"])
        agent = frontmatter((PLUGIN / "agents" / "studio.md").read_text(encoding="utf-8"))
        # No effort of its own: the designer works at the effort of the session that started it (the owner, 2026-12-17).
        self.assertEqual(sorted(agent), ["description", "model", "name"])
        self.assertEqual((agent["name"], agent["model"]), ("name: studio", "model: inherit"))
        self.assertNotIn(b"\r", (PLUGIN / "agents" / "studio.md").read_bytes())
        self.assertEqual(sorted(p.name for p in (PLUGIN / "skills").iterdir()), ["deck-design", "pptx"])
        self.assertEqual(sorted(p.name for p in (PLUGIN / "skills" / "deck-design").iterdir()), ["LICENSE", "NOTICE", "SKILL.md", "scripts"])
        self.assertEqual(sorted(p.name for p in (PLUGIN / "skills" / "pptx").iterdir()), ["SKILL.md", "scripts"])
        self.assertEqual([p for p in repo_files() if p.suffix == ".ps1" and p.relative_to(ROOT).parts[0] != "ci"], [],
                         "no standalone PowerShell script is shipped (ci/ is the developer's runner)")


class GeneratedFiles(unittest.TestCase):
    def test_launcher_copies_and_pins_are_in_step(self):
        done = subprocess.run([sys.executable, str(ROOT / "tools" / "sync_launchers.py"), "--check", "--keep-pins"], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, "run tools/sync_launchers.py:\n" + done.stdout)

    def test_deck_design_launcher_files_are_byte_identical(self):
        for name in ("theodore", "theodore.cmd", "launcher.json"):
            self.assertEqual((SCRIPTS / name).read_bytes(), (PLUGIN / "skills" / "deck-design" / "scripts" / name).read_bytes(), name)

    def test_launcher_json_is_flat_and_complete(self):
        text = (SCRIPTS / "launcher.json").read_text(encoding="utf-8")
        lines = text.splitlines()
        self.assertEqual((lines[0], lines[-1]), ("{", "}"))
        for line in lines[1:-1]:       # sh reads it with sed and cmd with findstr: one "key": value per line
            self.assertRegex(line, r'^  "[a-z0-9_]+": ("[^"\\]*"|\d+),?$')
        config = json.loads(text)
        versions = json.loads((ROOT / "runtime" / "locks" / "versions.json").read_text())
        for platform, asset in versions["python"]["assets"].items():
            key = "stage1_python_" + platform.replace("-", "_")
            self.assertEqual(config[key + "_sha256"], asset["sha256"])
            self.assertEqual(config[key + "_size"], asset["size"])
            self.assertTrue(config[key + "_url"].endswith("/" + asset["file"]))
        import sync_launchers
        self.assertEqual(config["stage1_runtime_id"], sync_launchers.runtime_id())
        for key in ("launcher_generation", "shim_version", "api_base", "dl_base", "marketplace_url", "manifest_key_1_kid", "manifest_key_1_x",
                    "stage1_client_version", "stage1_client_url", "stage1_client_sha256"):
            self.assertIn(key, config)
        self.assertEqual(config["shim_version"], json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())["version"])

    def test_deploy_stamping_of_environment_and_keys(self):
        import sync_launchers
        staged = json.loads(sync_launchers.stamped_launcher_json("staging", {"keys": [
            {"kty": "OKP", "crv": "Ed25519", "kid": "ent-1", "x": "A" * 43, "purpose": "entitlement"},
            {"kty": "OKP", "crv": "Ed25519", "kid": "manifest-2026-11", "x": "B" * 43, "purpose": "manifest"},
            {"kty": "OKP", "crv": "Ed25519", "kid": "manifest-next", "x": "C" * 43, "purpose": "manifest"}]}))
        self.assertEqual((staged["api_base"], staged["dl_base"], staged["marketplace_url"]),
                         ("https://staging-api.theodoreand.ai", "https://staging-dl.theodoreand.ai", "https://staging.theodoreand.ai/marketplace.json"))
        self.assertEqual({k: v for k, v in staged.items() if k.startswith("manifest_key_")},
                         {"manifest_key_1_kid": "manifest-2026-11", "manifest_key_1_x": "B" * 43, "manifest_key_2_kid": "manifest-next", "manifest_key_2_x": "C" * 43})
        self.assertTrue(staged["stage1_client_url"].startswith("https://staging-dl.theodoreand.ai/client/"))
        self.assertTrue(all(v.startswith("https://staging-dl.theodoreand.ai/runtime/") for k, v in staged.items() if k.startswith("stage1_python_") and k.endswith("_url")))
        with self.assertRaises(SystemExit):
            sync_launchers.stamped_launcher_json(None, {"keys": [{"kid": "ent-1", "x": "A" * 43, "purpose": "entitlement"}]})
        snapshot = json.loads((FIXTURES / "contract-v1.json").read_text())["origins"]
        for env, origins in sync_launchers.ORIGINS.items():
            self.assertEqual(origins, {k: snapshot[env][k] for k in ("public", "api", "dl")})
        rendered = json.loads(sync_launchers.stamped_launcher_json())
        checked_in = json.loads((SCRIPTS / "launcher.json").read_text())
        for key in ("stage1_client_sha256", "stage1_client_size"):
            rendered.pop(key)
            checked_in.pop(key)
        self.assertEqual(rendered, checked_in, "the release refreshes the client archive pin and size")

    def test_client_archive_is_reproducible_and_pinned(self):
        import build_client
        with tempfile.TemporaryDirectory() as one, tempfile.TemporaryDirectory() as two:
            first, second = build_client.build(Path(one)), build_client.build(Path(two))
            self.assertEqual(first.read_bytes(), second.read_bytes())
            digest = hashlib.sha256(first.read_bytes()).hexdigest()
            import tarfile
            with tarfile.open(first) as tar:
                names = tar.getnames()
        import sync_launchers
        config = json.loads(sync_launchers.stamped_launcher_json())
        self.assertEqual(config["stage1_client_sha256"], digest)
        version = build_client.client_version()
        self.assertIn(f"{version}/__main__.py", names)
        for module in ("cli.py", "commands.py", "host_commands.py", "uninstall.py", "proxy.py", "proxy_transport.py",
                       "proxy-macos.js", "proxy-windows.ps1.txt", "proxy-transfer.ps1.txt"):
            self.assertIn(f"{version}/theodore_client/{module}", names)
        self.assertIn(f"{version}/truststore/LICENSE", names)
        self.assertTrue(all(n.startswith(version + "/") for n in names))

    def test_plugin_archives_are_reproducible(self):
        import build_plugin_archives
        with tempfile.TemporaryDirectory() as one, tempfile.TemporaryDirectory() as two:
            first, second = build_plugin_archives.build(Path(one)), build_plugin_archives.build(Path(two))
            self.assertEqual(first, second)
            with zipfile.ZipFile(Path(one) / first["zip"]["file"]) as bundle:
                names = bundle.namelist()
                self.assertIn(".claude-plugin/plugin.json", names)
                self.assertIn("skills/pptx/scripts/theodore", names)
                for script in ("skills/pptx/scripts/theodore", "scripts/theodore"):
                    self.assertEqual((bundle.getinfo(script).external_attr >> 16) & 0o777, 0o755, script)
                self.assertIn(b"\r\n", bundle.read("skills/pptx/scripts/theodore.cmd"))
                self.assertEqual(bundle.read("agents/studio.md"), (PLUGIN / "agents" / "studio.md").read_bytes())
            import tarfile
            with tarfile.open(Path(one) / first["tar"]["file"]) as tar:
                self.assertEqual(tar.extractfile("plugins/theodore/agents/studio.md").read(),
                                 (PLUGIN / "agents" / "studio.md").read_bytes())
            with zipfile.ZipFile(Path(one) / first["mcpb"]["file"]) as extension:     # Claude's desktop extension
                manifest = json.loads(extension.read("manifest.json"))
                self.assertEqual((manifest["name"], manifest["version"]), ("theodore", first["version"]))
                self.assertEqual(manifest["server"]["mcp_config"]["args"][-3:], ["mcp", "--for", "claude-desktop"])
                self.assertIn("theodore.cmd", manifest["server"]["mcp_config"]["platform_overrides"]["win32"]["args"][2])
                names = extension.namelist()
                for need in ("scripts/theodore", "scripts/theodore.cmd", "skills/pptx/scripts/theodore",
                             "skills/pptx/scripts/launcher.json", "skills/pptx/scripts/first-start.sh", manifest["icon"]):
                    self.assertIn(need, names)
                self.assertFalse([n for n in names if n.endswith("SKILL.md") or n.startswith("agents/")], "the launcher only")
                self.assertEqual((extension.getinfo("scripts/theodore").external_attr >> 16) & 0o777, 0o755)
            latest = (Path(one) / "latest.manifest.json").read_text()
            self.assertEqual(json.loads(latest), {"schema": "theodore-plugin-latest@1", "version": first["version"], "archive": first["tar"]["file"],
                                                  "sha256": first["tar"]["sha256"], "size": first["tar"]["size"]})
            self.assertEqual(latest, json.dumps(json.loads(latest), sort_keys=True, separators=(",", ":")), "canonical JSON: the bytes to sign")
            self.assertFalse((Path(one) / "latest.txt").exists(), "nothing unsigned is published for the installer")


    def test_no_archive_carries_macos_metadata(self):
        # The 8a1c5e2 test build (packed by hand with macOS tar) carried AppleDouble ._* entries (lane accept-local):
        # the builders take neither ._* nor .DS_Store files, even when they lie beside the sources.
        import tarfile
        from unittest import mock
        import build_client
        import build_plugin_archives
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp) / "tree"
            for rel in (".claude-plugin", ".agents", "plugins"):
                shutil.copytree(ROOT / rel, tree / rel)
            client = Path(tmp) / "client"
            shutil.copytree(ROOT / "client", client, ignore=shutil.ignore_patterns("__pycache__"))
            for folder in (tree / "plugins" / "theodore" / "skills" / "pptx", client / "theodore_client"):
                (folder / "._SKILL.md").write_bytes(b"\x00\x05\x16\x07AppleDouble")
                (folder / ".DS_Store").write_bytes(b"Bud1")
            out = Path(tmp) / "out"
            record = build_plugin_archives.build(out, tree)
            with mock.patch.object(build_client, "CLIENT", client):
                client_tar = build_client.build(out)
            names = zipfile.ZipFile(out / record["zip"]["file"]).namelist()
            for archive in (out / record["tar"]["file"], client_tar):
                with tarfile.open(archive) as bundle:
                    names += bundle.getnames()
            leaked = [n for n in names if Path(n).name.startswith("._") or Path(n).name == ".DS_Store"]
            self.assertEqual(leaked, [])
            self.assertTrue(any(n.endswith("theodore_client/core.py") for n in names))

    def test_a_release_build_refuses_the_placeholder_key_and_takes_stamped_keys(self):
        import build_plugin_archives
        import sync_launchers
        config = json.loads((SCRIPTS / "launcher.json").read_text())
        production = json.loads((FIXTURES / "production-keys.json").read_text())
        manifest = [k for k in production["keys"] if k["purpose"] == "manifest"][0]
        self.assertEqual((config["manifest_key_1_kid"], config["manifest_key_1_x"]), (manifest["kid"], manifest["x"]),
                         "the repository is the production build: it carries the production manifest public key")
        self.assertEqual((config["api_base"], config["dl_base"], config["site_base"]),
                         ("https://api.theodoreand.ai", "https://dl.theodoreand.ai", "https://theodoreand.ai"))
        self.assertEqual(build_plugin_archives.build(Path(tempfile.mkdtemp()) / "out", release=True)["version"],
                         json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())["version"])
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp) / "tree"
            for rel in (".claude-plugin", ".agents", "plugins"):
                shutil.copytree(ROOT / rel, tree / rel)
            for skill in ("pptx", "deck-design"):          # a tree with the placeholder key is refused by a release build
                path = tree / "plugins" / "theodore" / "skills" / skill / "scripts" / "launcher.json"
                text = path.read_text().replace(manifest["kid"], "manifest-unset").replace(manifest["x"], "A" * 43)
                path.write_text(text)
            with self.assertRaises(SystemExit) as refused:
                build_plugin_archives.build(Path(tmp) / "out", tree, release=True)
            self.assertIn("placeholder manifest key", str(refused.exception))
            sys.path.insert(0, str(ROOT / "tests"))
            from fake_api import b64u, public_key
            real = b64u(public_key(hashlib.sha256(b"release check").digest()))
            stamped = sync_launchers.stamped_launcher_json(None, {"keys": [{"kid": "manifest-test", "x": real, "purpose": "manifest"}]})
            for skill in ("pptx", "deck-design"):
                (tree / "plugins" / "theodore" / "skills" / skill / "scripts" / "launcher.json").write_text(stamped)
            self.assertEqual(build_plugin_archives.build(Path(tmp) / "out", tree, release=True)["version"],
                             json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())["version"])


class Installers(unittest.TestCase):
    def test_stamping_keeps_crlf_in_install_cmd_and_changes_only_the_pins(self):
        import sync_launchers
        config = json.loads((SCRIPTS / "launcher.json").read_text())
        config["api_base"], config["manifest_key_1_kid"] = "https://api.example.test", "k-test"
        stamped = sync_launchers.stamped_installer("cmd", config)
        original = (ROOT / "install" / "install.cmd").read_bytes().decode()
        self.assertNotIn("\n", stamped.replace("\r\n", ""), "CRLF only")
        self.assertIn('set "PIN_API_BASE=https://api.example.test"', stamped)
        self.assertEqual(len(stamped.split("\r\n")), len(original.split("\r\n")))


class OwnedFolders(unittest.TestCase):
    """0.5.12: the uninstall left work\\ (the engine's pages, thumbnails, caches and each workspace's outline) because the
    lists of Theodore's own folders did not name it. The shell launchers cannot read the client's list, so each copy is
    held to it here: the client's core.OWNED, the sh launcher's loop, theodore.cmd's and install.cmd's OWNED_DIRS (whose
    variants without state keep that folder's records)."""

    def test_every_list_of_theodores_own_folders_is_the_clients(self):
        sys.path.insert(0, str(ROOT / "client"))
        from theodore_client import core
        want = set(core.OWNED)
        self.assertIn("work", want)
        for path in (SCRIPTS / "theodore", ROOT / "install" / "install.sh"):
            sh = re.search(r"for d in (bin [a-z. ]+); do", path.read_text(encoding="utf-8")).group(1).split()
            self.assertEqual(set(sh), want, f"{path.name}'s uninstall")
        for path in (SCRIPTS / "theodore.cmd", ROOT / "install" / "install.cmd"):
            lists = [set(m.split()) for m in re.findall(r'set "OWNED_DIRS=([^"]+)"', path.read_text(encoding="utf-8"))]
            self.assertTrue(lists, path)
            self.assertEqual(lists[0], want, path.name)
            for variant in lists[1:]:
                self.assertEqual(variant, want - {"state"}, f"{path.name}: a variant that keeps state's records")


class Workflows(unittest.TestCase):
    def test_the_secret_scan_runs_for_every_commit(self):
        runner = (ROOT / "ci" / "run.sh").read_text()
        scan = runner.split("run_secrets() {", 1)[1].split("\n}\n", 1)[0]
        self.assertIn('gitleaks" git . ', scan, "the local runner scans the whole history, not the working tree")
        self.assertIn("run_secrets", runner.split("\n  all)", 1)[1], "ci/run.sh all includes the secret scan")

    def test_no_hosted_workflow_starts_on_push_or_pull_request(self):
        for workflow in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
            if workflow.name in ("gate.yml", "gate-jobs.yml"):
                continue  # the gate: test_the_gate_keeps_fork_code_and_tokens_away_from_its_runners
            if workflow.name == "release-check.yml":
                continue  # test_the_release_check_holds_nothing_on_its_push_runs
            text = workflow.read_text()
            on = text.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
            self.assertTrue(all("self-hosted" not in r for r in re.findall(r"^\s+runs-on:\s*(.+)$", text, re.M)), workflow.name)
            self.assertEqual(on.split()[0], "workflow_dispatch:", workflow.name)
            self.assertNotIn("push", on, workflow.name)
            self.assertNotIn("pull_request", on, workflow.name)
            self.assertNotIn("schedule", on, workflow.name)

    def test_the_release_check_holds_nothing_on_its_push_runs(self):
        """L1 of the release check (ci/RELEASE-CHECK.md) runs for every push on GitHub-hosted runners only: no secret,
        a read-only token that is not kept, no pull_request trigger, no self-hosted runner."""
        text = (ROOT / ".github" / "workflows" / "release-check.yml").read_text()
        on = text.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertEqual(re.findall(r"^  (\S+):", on, re.M), ["push", "workflow_dispatch"])
        self.assertNotIn("pull_request", on)
        self.assertIn("\npermissions:\n  contents: read\n", text)
        self.assertNotIn("secrets.", text)
        self.assertIn("persist-credentials: false", text)
        self.assertTrue(all("self-hosted" not in r and "theodore" not in r for r in re.findall(r"^\s+runs-on:\s*(.+)$", text, re.M)))
        uses = re.findall(r"^\s*(?:-\s+)?uses:\s*(\S+)", text, re.M)
        self.assertGreaterEqual(len(uses), 3)
        for action in uses:
            with self.subTest(action):
                self.assertRegex(action, r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")

    def test_the_gate_keeps_fork_code_and_tokens_away_from_its_runners(self):
        """This repository is public. The gate (gate.yml) starts on a push or by hand and only calls gate-jobs.yml at
        main; every job there runs only for a push or by hand (a fork's pull request that calls it gets none); no job
        that checks out the commit holds a token that can post a status. Every job runs on a GitHub-hosted runner (macOS
        included: free for a public repository), none on a self-hosted machine; no job names a machine of the retired
        Azure pool."""
        gate = (ROOT / ".github" / "workflows" / "gate.yml").read_text()
        on = gate.split("\non:\n", 1)[1].split("\n\n", 1)[0]
        self.assertEqual(sorted(re.findall(r"^  (\w+):", on, re.M)), ["push", "workflow_dispatch"])
        self.assertEqual(re.findall(r"^\s+uses:\s*(\S+)", gate, re.M), ["Theodore-and/theodore-plugin/.github/workflows/gate-jobs.yml@main"])
        self.assertNotIn("runs-on", gate)
        jobs_text = (ROOT / ".github" / "workflows" / "gate-jobs.yml").read_text()
        self.assertEqual(jobs_text.split("\non:\n", 1)[1].split("\n\n", 1)[0].split(), ["workflow_call:"])
        jobs = dict(re.findall(r"^  ([\w-]+):\n(.*?)(?=^  [\w-]+:\n|\Z)", jobs_text.split("\njobs:\n", 1)[1], re.M | re.S))
        self.assertIn("status", jobs)
        self.assertNotIn("wake", jobs)
        self.assertNotRegex(jobs_text, r"theodore-(controller|linux|windows|perf)|ci-wake", "no machine of the retired pool")
        hosted = {"ubuntu-24.04", "ubuntu-24.04-arm", "windows-2022", "macos-15", "macos-15-intel"}
        runners = set(re.findall(r'"runner": "([\w.-]+)"', jobs_text))
        self.assertTrue(runners)
        self.assertEqual(runners - hosted, set(), "matrix runners are GitHub-hosted")
        for name, body in jobs.items():
            runs_on = re.search(r"^    runs-on: (.+)$", body, re.M).group(1)
            self.assertIn(runs_on, hosted | {"${{ matrix.runner }}"}, name)
            cond = re.search(r"^    if: (.+)$", body, re.M)
            self.assertTrue(cond and "github.event_name == 'push' || github.event_name == 'workflow_dispatch'" in cond.group(1), name)
            self.assertIn("    permissions:\n", body, name)
            checkouts = len(re.findall(r"uses: actions/checkout@", body))
            self.assertEqual(checkouts, body.count("persist-credentials: false"), name)
            for uses in re.findall(r"^\s+(?:- )?uses:\s*(\S+)", body, re.M):
                self.assertRegex(uses, r"^actions/[\w-]+@[0-9a-f]{40}$", name + ": an action pinned by commit")
            if checkouts:
                self.assertNotIn("github.token", body, name)
                self.assertNotIn("statuses:", body, name)
            else:
                self.assertIn(name, ("status", "plan"), "only the status job and the plan job run no checkout")
                self.assertNotIn("self-hosted", body, "the status and plan jobs run on a GitHub-hosted runner of their own")
            if name != "status":
                # the plan job reads the test-failure marks (statuses: read); only the status job may post
                self.assertNotIn("statuses: write", body, name + ": only the status job posts")
                self.assertTrue(name == "plan" or "statuses:" not in body, name)
        # the variables ci/run.sh reads (CI_JOBS splits shim from runtime), and no PowerShell variable spelled twice
        # in different case: PowerShell names ignore case, so a loop's $r would overwrite the results folder's $R
        self.assertEqual(len(re.findall(r"^ +CI_JOBS: ", jobs_text, re.M)), 2)
        for ps in re.findall(r"shell: pwsh\n.*?run: \|\n(.*?)(?=^      - |^  [\w-]+:\n|\Z)|run: \|\n(\s+\$ErrorActionPreference.*?)(?=^      - |^  [\w-]+:\n|\Z)", jobs_text, re.M | re.S):
            names = {}
            for v in re.findall(r"\$(\w+)", "".join(ps)):
                names.setdefault(v.lower(), set()).add(v)
            self.assertEqual({k: v for k, v in names.items() if len(v) > 1}, {}, "PowerShell variables that differ only in case")

    @staticmethod
    def _step_script(jobs_text: str, step_name: str) -> str:
        lines = jobs_text.split("\n")
        at = next(i for i, l in enumerate(lines) if l.strip().startswith("- name: " + step_name))
        start = next(i for i in range(at, len(lines)) if lines[i].strip() == "run: |") + 1
        body = []
        for line in lines[start:]:
            if line and not line.startswith(" " * 10):
                break
            body.append(line[10:])
        return "\n".join(body)

    def test_a_row_is_its_jobs_conclusion_never_a_file_a_part_wrote(self):
        """Review 2: a part (its tests, a dependency) could write another row's result into the folder it hands over.
        No part writes a result file now, the status job reads none, and its lines are gate-status.sh's own (the
        record readers): every row from its job's conclusion through JOB_ROWS, which decides each required part once."""
        jobs_text = (ROOT / ".github" / "workflows" / "gate-jobs.yml").read_text()
        self.assertNotRegex(jobs_text, r"\.result\b(?!s)[^\n]*(gate-results|resultsDir|\$R\b)")
        self.assertNotRegex(jobs_text, r"(gate-results|resultsDir|\$R\b)[^\n]*\.result\b")
        script = self._step_script(jobs_text, "Each row from its job's conclusion")
        between = lambda t: t[t.index("# >>> gate rows"):t.index("# <<< gate rows")]
        self.assertEqual(between(script), between((ROOT / ".github" / "ci" / "gate-status.sh").read_text()))
        # the plan job's copy too (it leaves out the jobs whose rows are reused: gate_reused)
        self.assertEqual(between(self._step_script(jobs_text, "The jobs to run")), between(script))
        self.assertNotIn(".result", script)
        self.assertIsNone(re.search(r"[\x00-\x08\x0b-\x1f\x7f]", jobs_text), "no control character (YAML refuses the whole file)")
        block = lambda name: re.search(r"^  %s: \|\n((?:    \S.*\n)+)" % name, jobs_text, re.M).group(1).split()
        rows = [l.strip().split("|") for l in re.search(r"^  JOB_ROWS: \|\n((?:    \S.*\n)+)", jobs_text, re.M).group(1).splitlines()]
        self.assertEqual(sorted(label for _, labels in rows for label in labels.split()), sorted(block("REQUIRED_PARTS")))

    @unittest.skipIf(os.name == "nt", "jq is in the Linux image and on the Macs; Windows hosts have none")
    def test_jq_is_here_so_the_gates_own_tests_run(self):
        """Review 4: with no jq in the Linux image, the gate's own tests skipped on every pool row."""
        self.assertIsNotNone(shutil.which("jq"), "jq is missing: the gate's own tests (PoolRecords, the status job) need it")
        self.assertIn(" jq ", (ROOT / "ci" / "run.sh").read_text().split("linux_recipe() {", 1)[1].split("DOCKER\n}", 1)[0])

    @unittest.skipIf(os.name == "nt", "the status job's lines run on a POSIX controller (bash, jq: a missing jq fails here)")
    def test_a_clean_log_another_job_planted_hides_no_test_failure(self):
        """Review 3: the mark read the first <row>.log in glob order, from any artifact; a job could plant a clean one
        under another row's name. Every log of the row is read now: one that shows a failed test marks it."""
        jobs_text = (ROOT / ".github" / "workflows" / "gate-jobs.yml").read_text()
        script = self._step_script(jobs_text, "Each row from its job's conclusion")
        block = lambda name: re.search(r"^  %s: \|\n((?:    \S.*\n)+)" % name, jobs_text, re.M).group(1).strip()
        name, labels = block("JOB_ROWS").splitlines()[0].strip().split("|")
        label = labels.split()[0]
        sha, slug = "a" * 40, "o/r"
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            api = t / "api"
            def put(endpoint, body):
                f = api / (re.sub(r"[^A-Za-z0-9._/-]", "_", endpoint) + ".json")
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(body if isinstance(body, str) else json.dumps(body))
            (t / "bin").mkdir()
            shutil.copy(ROOT / ".github" / "ci" / "gh-standin.sh", t / "bin" / "gh")
            (t / "bin" / "gh").chmod(0o755)
            put(f"repos/{slug}/actions/runs?head_sha={sha}&per_page=100", {"workflow_runs": []})
            put(f"repos/{slug}/actions/runs/7/jobs?filter=all&per_page=100",
                {"jobs": [{"name": "gate / " + name, "run_attempt": 1, "conclusion": "failure"}]})
            put(f"repos/{slug}/contents/.github/workflows/gate-jobs.yml?ref=main", jobs_text)
            put(f"repos/{slug}/commits/{sha}/statuses?per_page=100", [])
            res = t / "temp" / "gate-results"
            safe = re.sub(r"[:/@]", "_", label)
            for art, text in (("gate-result-aaa-a1", "all passed\n"), ("gate-result-zzz-a1", "      Tests  \x1b[1m\x1b[31m2 failed\x1b[39m\x1b[22m | 3 passed\n" + "\x1b[32mok\x1b[39m a passing test\n" * 20000)):
                (res / art).mkdir(parents=True)
                (res / art / f"{safe}.log").write_text(text)
            env = dict(os.environ, PATH=f"{t / 'bin'}{os.pathsep}{os.environ['PATH']}", GH_STANDIN=str(api),
                       GITHUB_REPOSITORY=slug, GITHUB_RUN_ID="7", GITHUB_RUN_ATTEMPT="1", GITHUB_SHA=sha,
                       GITHUB_SERVER_URL="https://github.com", RUNNER_TEMP=str(t / "temp"), GATE_REPO="plugin",
                       JOB_ROWS=block("JOB_ROWS"), REQUIRED_PARTS=block("REQUIRED_PARTS"))
            done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env)
            self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
            posted = (api / "posted").read_text()
            self.assertIn(f"context=gate/plugin/testfail/{label}", posted)
            # gate-status.sh testfailed, the local readers' form of the same test, on the same large log
            big = res / "gate-result-zzz-a1" / f"{safe}.log"
            for _ in range(5):
                self.assertEqual(subprocess.run(["bash", str(ROOT / ".github" / "ci" / "gate-status.sh"), "testfailed", str(big)]).returncode, 0)

    @unittest.skipIf(os.name == "nt", "the status job's lines run on a POSIX controller (bash, jq)")
    def test_the_gates_reads_of_github_retry_a_5xx_and_fail_closed(self):
        """7 Dec 2026: a run's job list answered HTTP 502 in 4 reads of 5, and the status job stopped without a word.
        The shared case list (.github/ci/gate-status-retry.test.sh, the same in the three repositories) runs the status
        job: a 502 every time fails closed with a red "jobs API unreadable" after 5 tries; a 502 (or a page and then a
        502) and then 200 is green, nothing merged; a 403 fails at once."""
        done = subprocess.run(["bash", str(ROOT / ".github" / "ci" / "gate-status-retry.test.sh"), str(ROOT), "plugin"],
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    @unittest.skipIf(os.name == "nt", "the status job's lines run on a POSIX controller (bash, jq)")
    def test_the_gate_reuses_a_row_only_when_its_inputs_are_the_same(self):
        """A later head reuses a row an earlier run of the gate passed when every input of the row (ROW_INPUTS of main's
        gate-jobs.yml, and the gate's workflows and .github/ci always) is the same git object at both commits. The shared
        case list (.github/ci/gate-status-reuse.test.sh, the same in the three repositories) runs the status job: reused
        when the inputs are the same; refused when one changed, when .github/ci or gate-jobs.yml changed, when the earlier
        run is not the gate at main or ran another gate-jobs.yml, when that commit marked the row, and when reuse is off."""
        done = subprocess.run(["bash", str(ROOT / ".github" / "ci" / "gate-status-reuse.test.sh"), str(ROOT), "plugin"],
                              capture_output=True, text=True, timeout=300)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_the_macos_rows_run_the_whole_of_both_suites(self):
        """On every head, each Mac runs the whole shim suite and the runtime job, as its own rows: no part of a suite, no
        list of modules and no rule of a branch's own, so a macOS row means the same thing whichever run passed it (a
        release is approved from rows that gate/** runs passed too). The Linux rows keep TMPDIR inside the checkout, as
        the macOS rows do (3bfc111: a test that read a path against the working folder failed on macOS only)."""
        jobs_text = (ROOT / ".github" / "workflows" / "gate-jobs.yml").read_text()
        entries = [json.loads(l) for l in re.search(r"^  MATRIX_MACOS: \|\n((?:    \S.*\n)+)", jobs_text, re.M).group(1).splitlines()]
        self.assertEqual(sorted((e["target"], e["jobs"]) for e in entries),
                         [(t, j) for t in ("macos-arm64", "macos-x64") for j in ("runtime", "shim")])
        self.assertEqual([e["name"] for e in entries if "shim_part" in e or "runtime_part" in e], [])
        required = re.search(r"^  REQUIRED_PARTS: \|\n((?:    \S.*\n)+)", jobs_text, re.M).group(1).split()
        self.assertEqual(sorted(r for r in required if r.startswith("macos-")),
                         ["macos-arm64-runtime", "macos-arm64-shim", "macos-x64-runtime", "macos-x64-shim"])
        self.assertNotIn("CI_SHIM_MODULES", jobs_text)
        run_sh = (ROOT / "ci" / "run.sh").read_text()
        self.assertNotIn("TMPDIR=/tmp", run_sh)
        self.assertEqual(run_sh.count("export TMPDIR=/repo/"), 2)

    def test_every_row_has_its_job_and_its_inputs_exist(self):
        """The matrices the plan job hands out name every job of JOB_ROWS (the index aside), each once; every path of
        ROW_INPUTS is in this repository (a path that is not would compare as absent at both commits: never changed);
        every row but the secret scan has inputs."""
        jobs_text = (ROOT / ".github" / "workflows" / "gate-jobs.yml").read_text()
        block = lambda name: re.search(r"^  %s: \|\n((?:    \S.*\n)+)" % name, jobs_text, re.M).group(1).splitlines()
        names = [json.loads(l)["name"] for m in ("MATRIX_MACOS", "MATRIX_LINUX", "MATRIX_WINDOWS") for l in block(m)]
        self.assertEqual(len(names), len(set(names)))
        rows = dict(l.strip().split("|") for l in block("JOB_ROWS"))
        self.assertEqual(set(names) | {"index"}, set(rows))
        inputs = [l.strip().split("|") for l in block("ROW_INPUTS")]
        # on disk (the gate's test container holds a copy of the tree, not a git checkout)
        for pattern, paths in inputs:
            for p in paths.split():
                self.assertTrue((ROOT / p.lstrip("!")).exists(), p)
        import fnmatch
        for label in (l for labels in rows.values() for l in labels.split()):
            first = next((paths for pattern, paths in inputs if fnmatch.fnmatchcase(label, pattern)), None)
            self.assertIsNotNone(first, label)
            self.assertEqual(first == "", label == "secrets-scan", label)

    @unittest.skipIf(os.name == "nt", "the index step runs on a Linux machine (bash, python3)")
    def test_the_index_takes_each_platforms_newest_attempt(self):
        """Review 2: after a rerun of only the failed jobs, the other platforms' bundles are in an earlier attempt."""
        jobs_text = (ROOT / ".github" / "workflows" / "gate-jobs.yml").read_text()
        script = self._step_script(jobs_text, "tools/runtime_index.py over the bundles")
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / "tools").mkdir()
            (t / "tools" / "runtime_index.py").write_text(
                "import os, sys\nfor k in sorted(os.listdir(sys.argv[1])): print(k, os.path.realpath(os.path.join(sys.argv[1], k)))\n")
            names = {"macos-arm64": "darwin-arm64", "macos-x64": "darwin-x64", "windows-x64": "win32-x64", "linux-x64": "linux-x64", "linux-arm64": "linux-arm64"}
            for name, key in names.items():
                for a in ([1, 2] if name == "linux-x64" else [1]) + ([3] if name == "linux-arm64" else []):
                    d = t / ".bundles" / f"bundle-{name}-a{a}"
                    d.mkdir(parents=True)
                    (d / f"runtime-{key}.manifest.json").write_text("{}")
            env = dict(os.environ, GITHUB_RUN_ATTEMPT="2", RUNNER_TEMP=str(t / "rt"))
            done = subprocess.run(["bash", "-c", script], cwd=t, capture_output=True, text=True, env=env)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            got = dict(line.split(" ", 1) for line in done.stdout.splitlines() if line.split(" ")[0] in names.values())
            self.assertTrue(got["linux-x64"].endswith("bundle-linux-x64-a2"), got)
            self.assertTrue(got["linux-arm64"].endswith("bundle-linux-arm64-a1"), "never an attempt after this one")
            self.assertTrue(got["darwin-arm64"].endswith("bundle-macos-arm64-a1"), got)

    @unittest.skipIf(os.name == "nt", "the index step runs on a Linux machine (bash, python3)")
    def test_the_index_needs_the_pools_bundles_and_the_macos_ones_only_when_the_mac_jobs_ran(self):
        """The hosted macOS jobs can be turned off (GATE_MAC_RUNNER off), the release Mac's rows then: its bundles are the
        Mac rows' own, never artifacts of the run, and the index of the others passes. A bundle the run should have built
        (the pool's, or a macOS one when the macOS jobs ran) missing fails it."""
        jobs_text = (ROOT / ".github" / "workflows" / "gate-jobs.yml").read_text()
        script = self._step_script(jobs_text, "tools/runtime_index.py over the bundles")
        # "skipped" reaches the steps only when the variable turned the macOS jobs off, not when the plan job left them out
        macos_job = "MACOS_JOB: ${{ vars.GATE_MAC_RUNNER == 'off' && needs.macos.result || 'hosted' }}"
        index, status = jobs_text.split("\n  index:\n", 1)[1].split("\n  status:\n", 1)
        self.assertIn(macos_job, index)
        self.assertIn(macos_job, status)
        self.assertEqual(jobs_text.count("MACOS_JOB: "), 2)
        names = {"macos-arm64": "darwin-arm64", "macos-x64": "darwin-x64", "windows-x64": "win32-x64", "linux-x64": "linux-x64", "linux-arm64": "linux-arm64"}

        def run(built, macos_job):
            with tempfile.TemporaryDirectory() as tmp:
                t = Path(tmp)
                (t / "tools").mkdir()
                (t / "tools" / "runtime_index.py").write_text("import os, sys\nprint(sorted(os.listdir(sys.argv[1])))\n")
                for name in built:
                    d = t / ".bundles" / f"bundle-{name}-a1"
                    d.mkdir(parents=True)
                    (d / f"runtime-{names[name]}.manifest.json").write_text("{}")
                env = dict(os.environ, GITHUB_RUN_ATTEMPT="1", RUNNER_TEMP=str(t / "rt"), MACOS_JOB=macos_job)
                # GitHub Actions runs a step's bash with -e
                return subprocess.run(["bash", "-e", "-c", script], cwd=t, capture_output=True, text=True, env=env)

        pool = ["windows-x64", "linux-x64", "linux-arm64"]
        done = run(pool, "skipped")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("['linux-arm64', 'linux-x64', 'win32-x64']", done.stdout)
        self.assertIn("index: darwin-arm64,darwin-x64 from the Mac rows", done.stdout)
        done = run(["windows-x64", "linux-arm64"], "skipped")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("no bundle for linux-x64", done.stdout)
        for macos_job in ("hosted", "success", "failure", ""):
            with self.subTest(macos_job=macos_job):
                done = run(pool, macos_job)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("no bundle for darwin-arm64,darwin-x64", done.stdout)
        done = run(list(names), "success")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("from the Mac rows", done.stdout)

    @unittest.skipIf(os.name == "nt", "the status job's lines run on a POSIX controller (bash, jq: a missing jq fails here)")
    def test_a_run_without_the_macos_jobs_waits_for_the_mac_rows_without_failing(self):
        """Every row but the macOS ones green, the macOS jobs turned off (GATE_MAC_RUNNER off): the stamp is pending (the release
        Mac's rows complete it through ci/run.sh require), not a failure of the run. Any other row missing still fails."""
        jobs_text = (ROOT / ".github" / "workflows" / "gate-jobs.yml").read_text()
        script = self._step_script(jobs_text, "Each row from its job's conclusion")
        block = lambda name: re.search(r"^  %s: \|\n((?:    \S.*\n)+)" % name, jobs_text, re.M).group(1).strip()
        rows = [l.strip().split("|") for l in block("JOB_ROWS").splitlines()]
        sha, slug = "b" * 40, "o/r"

        def run(conclusion_of, macos_job):
            with tempfile.TemporaryDirectory() as tmp:
                t = Path(tmp)
                api = t / "api"
                def put(endpoint, body):
                    f = api / (re.sub(r"[^A-Za-z0-9._/-]", "_", endpoint) + ".json")
                    f.parent.mkdir(parents=True, exist_ok=True)
                    f.write_text(body if isinstance(body, str) else json.dumps(body))
                (t / "bin").mkdir()
                shutil.copy(ROOT / ".github" / "ci" / "gh-standin.sh", t / "bin" / "gh")
                (t / "bin" / "gh").chmod(0o755)
                put(f"repos/{slug}/actions/runs?head_sha={sha}&per_page=100", {"workflow_runs": [{"id": 7, "path": ".github/workflows/gate.yml"}]})
                put(f"repos/{slug}/actions/runs/7", {"path": ".github/workflows/gate.yml", "head_sha": sha, "event": "push",
                    "referenced_workflows": [{"path": f"{slug}/.github/workflows/gate-jobs.yml@main", "ref": "refs/heads/main", "sha": "j1"}]})
                put(f"repos/{slug}/commits?sha=main&path=.github/workflows/gate.yml&per_page=100", [{"sha": "m1"}])
                put(f"repos/{slug}/contents/.github/workflows/gate.yml?ref=m1", {"sha": "b1"})
                put(f"repos/{slug}/contents/.github/workflows/gate.yml?ref={sha}", {"sha": "b1"})
                put(f"repos/{slug}/contents/.github/workflows/gate-jobs.yml?ref=j1", jobs_text)
                put(f"repos/{slug}/contents/.github/workflows/gate-jobs.yml?ref=main", jobs_text)
                jobs = [{"name": "gate / " + n, "run_attempt": 1, "conclusion": conclusion_of(n)} for n, _ in rows]
                put(f"repos/{slug}/actions/runs/7/jobs?filter=all&per_page=100", {"jobs": [j for j in jobs if j["conclusion"]]})
                put(f"repos/{slug}/commits/{sha}/statuses?per_page=100", [])
                # what the reuse of rows reads (gate_reused): main's jobs file, this commit's tree, and no earlier run
                put(f"repos/{slug}/commits/main", {"sha": "m1"})
                put(f"repos/{slug}/contents/.github/workflows/gate-jobs.yml?ref=m1", jobs_text)
                put(f"repos/{slug}/git/commits/{sha}", {"tree": {"sha": "t1"}})
                put(f"repos/{slug}/git/trees/t1", {"tree": []})
                put(f"repos/{slug}/actions/workflows/gate.yml/runs?per_page=10", {"workflow_runs": []})
                (t / "temp" / "gate-results").mkdir(parents=True)
                env = dict(os.environ, PATH=f"{t / 'bin'}{os.pathsep}{os.environ['PATH']}", GH_STANDIN=str(api),
                           GITHUB_REPOSITORY=slug, GITHUB_RUN_ID="7", GITHUB_RUN_ATTEMPT="1", GITHUB_SHA=sha,
                           GITHUB_SERVER_URL="https://github.com", RUNNER_TEMP=str(t / "temp"), GATE_REPO="plugin",
                           JOB_ROWS=block("JOB_ROWS"), REQUIRED_PARTS=block("REQUIRED_PARTS"), MACOS_JOB=macos_job)
                done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env)
                stamp = [l for l in (api / "posted").read_text().splitlines() if "context=gate/plugin " in l + " "]
                return done, stamp

        no_mac = lambda n: None if n.startswith("macos-") else "success"
        done, stamp = run(no_mac, "skipped")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(len(stamp), 1, stamp)
        self.assertIn("state=pending", stamp[0])
        done, stamp = run(no_mac, "hosted")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("state=failure", stamp[0])
        done, stamp = run(lambda n: None if n.startswith("macos-") or n == "index" else "success", "skipped")
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("state=failure", stamp[0])
        self.assertIn("index-build", stamp[0])
        done, stamp = run(lambda n: "success", "success")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("state=success", stamp[0])

    def test_the_windows_suites_fail_when_they_list_no_test(self):
        """Review 2: a listing that came back empty ran the suite whole, with no count to check; now the part fails."""
        text = (ROOT / "ci" / "windows-run.ps1").read_text()
        self.assertNotRegex(text, r"= @\('tests\.test_(launcher|installer)'\)")
        self.assertIn("$unlisted += 'tests.test_launcher'", text)
        self.assertIn("$unlisted += 'tests.test_installer'", text)
        self.assertRegex(text, r"foreach \(\$u in \$unlisted\) \{\s+\$suites = \$false")

    def test_the_combined_runtime_index_keeps_lock_sha256(self):
        import runtime_index
        with tempfile.TemporaryDirectory() as tmp:
            for platform in runtime_index.ALL:
                folder = Path(tmp) / platform
                folder.mkdir()
                (folder / "python.tar.gz").write_bytes(platform.encode())
                system, arch = platform.split("-")
                (folder / f"runtime-{platform}.manifest.json").write_text(json.dumps({
                    "schema": "theodore-runtime-bundle-v1", "runtime_id": "rt1", "lock_sha256": "c" * 64, "platform": system, "arch": arch,
                    "recipe_version": 2, "python_version": "3.12.16", "node_version": "24.0.0", "built_at": "2026-11-10T00:00:00Z",
                    "parts": [{"part": "python", "file": "python.tar.gz", "size": len(platform), "sha256": hashlib.sha256(platform.encode()).hexdigest()}]}))
            index = runtime_index.build_index(Path(tmp))
            self.assertEqual(index["lock_sha256"], "c" * 64)
            self.assertTrue(all(p["lock_sha256"] == "c" * 64 for p in index["platforms"].values()))
            (Path(tmp) / "linux-x64" / "python.tar.gz").write_bytes(b"tampered")
            with self.assertRaises(SystemExit):
                runtime_index.build_index(Path(tmp))
        self.assertIn("tools/runtime_index.py", (ROOT / "ci" / "run.sh").read_text())


class HostLimits(unittest.TestCase):
    def test_no_bin_no_lockfile_at_the_plugin_root(self):
        names = {p.name for p in PLUGIN.iterdir()}
        for banned in ("bin", "package.json", "package-lock.json", "npm-shrinkwrap.json", "bun.lock", "requirements.txt"):
            self.assertNotIn(banned, names)
        self.assertFalse((ROOT / "bin").exists(), "no top-level bin/ either")
        for manifest in (PLUGIN / ".claude-plugin" / "plugin.json", PLUGIN / "plugin.json"):
            data = json.loads(manifest.read_text())
            self.assertNotIn("hooks", data, "the one hook is hooks/hooks.json, which Claude Code loads by itself")
            self.assertNotIn("userConfig", data)
        # claude.ai syncs the Claude manifest with its plugin SDK, which strips keys it does not know and showed the
        # marketplace "Synced with warnings" (lane chatproof, 28 Nov: 'icon'). Codex's own manifest keeps the icon.
        # Claude's plugin directory reads five listing fields from this manifest and nowhere else (manifest reference,
        # "Directory listing fields", read 4 Dec 2026; `claude plugin validate` accepts them from 2.1.281), so they are
        # known keys now. Each is an image inside the plugin or an https address.
        claude = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
        listing = {"icon", "documentationUrl", "supportUrl", "privacyPolicyUrl", "termsOfServiceUrl"}
        known = {"$schema", "name", "displayName", "version", "description", "author", "homepage", "repository", "license",
                 "keywords", "commands", "agents", "skills", "hooks", "mcpServers", "lspServers", "outputStyles"} | listing
        self.assertEqual(set(claude) - known, set(), "keys claude.ai's sync would strip with a warning")
        self.assertEqual(set(claude) & listing, listing, "the directory listing's icon and four links")
        self.assertTrue((PLUGIN / claude["icon"]).is_file())
        for key in listing - {"icon"}:
            self.assertTrue(claude[key].startswith("https://"), key)
        self.assertNotIn("skill", claude["description"].lower(), "the listing's short description is public copy")

    def test_the_one_hook_runs_session_start_after_a_compaction_or_a_resume_only(self):
        self.assertEqual(sorted(p.name for p in (PLUGIN / "hooks").iterdir()),
                         ["hooks.json", "pre-tool-use", "prompt-submit", "register.tsx", "turn-end"])
        manifest = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())
        # the one drawing module: the style questions' pictures, and nothing else (README, SECURITY)
        self.assertEqual(manifest["modules"], ["./register.tsx"])
        # Codex reads hooks/hooks.json only for a legacy plugin, or when the root plugin.json declares hooks, and refuses a
        # hooks file holding a key it does not know (`modules`; codex-rs config hook_config.rs, deny_unknown_fields, 6 Dec).
        root = json.loads((PLUGIN / "plugin.json").read_text())
        self.assertNotIn("hooks", root)
        openai = root["extensions"]["com.openai"]       # how ChatGPT and Codex show the plugin, and nothing else
        self.assertEqual(list(openai), ["interface"])
        face = openai["interface"]
        self.assertEqual((face["displayName"], face["brandColor"]), ("Theodore", "#1F4E79"))
        for image in ("composerIcon", "logo"):
            self.assertTrue((PLUGIN / face[image]).is_file(), image)
        self.assertNotIn("skill", json.dumps(face).lower(), "public copy")
        module = (PLUGIN / "hooks" / "register.tsx").read_text()
        self.assertEqual(re.findall(r"on\('([a-z.]+)'", module), ["ui.render"])
        self.assertIn("component: 'AskUserQuestion'", module)
        self.assertNotRegex(module, r"\$\.(process|net|fetch|http|model|agent|tool|fs\.write)")
        self.assertEqual(sorted(p.name for p in (PLUGIN / "assets" / "style").iterdir()),
                         sorted(f"{k}.{x}" for k in ("corners", "fills", "pictures") for x in ("png.b64", "svg")))
        hooks = manifest["hooks"]
        self.assertEqual(sorted(hooks), ["PreToolUse", "SessionStart", "Stop", "UserPromptSubmit"])
        # The prompt hook (metrics v2, shared requests): every prompt of every session runs it, so off it is the hook
        # shell's own test of one file and nothing else (tests/test_conversations.py runs it); on, the launcher's
        # prompt-submit, whose output never reaches the conversation.
        prompt = hooks["UserPromptSubmit"]
        self.assertEqual(len(prompt), 1)
        self.assertNotIn("matcher", prompt[0])
        line = prompt[0]["hooks"][0]["command"]
        # Claude's directory (pre-submission checklist): a hook's command names each path in full from
        # ${CLAUDE_PLUGIN_ROOT}, with no other variable, substitution, wildcard or inline program (`sh -c`), else it blocks.
        # 5 Dec 2026 (Windows, Git Bash): both hooks ran past the 10 s limit at every turn where an `echo` hook took 0.5 s;
        # a test of a $HOME that is a network folder not answering, or a PATH search for `sh` through one, takes 21 s. So
        # the line reads its file into the hook's own shell (`.`): no program, no PATH, and in Git Bash no $HOME.
        self.assertEqual(line, '. "${CLAUDE_PLUGIN_ROOT}/hooks/prompt-submit"; exit 0')
        self.assertEqual(line.replace("${CLAUDE_PLUGIN_ROOT}", "").count("$"), 0)
        self.assertEqual(prompt[0]["hooks"][0]["timeout"], 10)
        # Bash only (Git Bash on Windows, sh elsewhere): without Git Bash, Claude Code would run an unpinned line in
        # PowerShell, which hands the file to Windows' "Open with" box at every turn (rig, 5 Dec 2026). Pinned to bash
        # there, Claude Code says the hook needs Git Bash and runs nothing; with no Git Bash nothing could share anyway.
        self.assertEqual(prompt[0]["hooks"][0]["shell"], "bash")
        # The turn-end hook (0.5.10): the same shell test, then the launcher's turn-end, which looks up in Claude Code's
        # transcript who sent the turns waiting.
        stop = hooks["Stop"]
        self.assertEqual(len(stop), 1)
        self.assertNotIn("matcher", stop[0])
        self.assertEqual(stop[0]["hooks"][0]["command"], line.replace("prompt-submit", "turn-end"))
        self.assertEqual({k: v for k, v in stop[0]["hooks"][0].items() if k != "command"},
                         {k: v for k, v in prompt[0]["hooks"][0].items() if k != "command"})
        scripts = {verb: (PLUGIN / "hooks" / verb).read_text() for verb in ("prompt-submit", "turn-end")}
        self.assertEqual(scripts["prompt-submit"].replace("prompt-submit", "turn-end"), scripts["turn-end"], "one text, two verbs")
        for verb, script in scripts.items():
            self.assertIn("state/share-conversations", script)
            self.assertIn(f'exec /bin/sh "$CLAUDE_PLUGIN_ROOT/skills/pptx/scripts/theodore" {verb} >/dev/null 2>&1', script)
            self.assertNotIn("..", script, "nothing outside the plugin, and nothing a directory check reads as climbing out")
            self.assertNotIn("python", script.lower())
            code = [l for l in script.splitlines() if not l.lstrip().startswith("#")]
            # builtins only on the way to the test: no command substitution, and the one program, the launcher, is
            # started by an absolute path only once the file is found
            self.assertFalse([l for l in code if "$(" in l or "`" in l], "no command substitution")
            self.assertEqual([l for l in code if "exec" in l], [l for l in code if "share-conversations" in l and "exec" in l])
            self.assertNotIn("$HOME", "".join(l for l in code if "msys" in l), "Git Bash: never HOME, which can be a network folder")
        self.assertEqual(len(hooks["SessionStart"]), 1)
        entry = hooks["SessionStart"][0]
        self.assertEqual(sorted(entry["matcher"].split("|")), ["compact", "resume"])
        self.assertEqual(len(entry["hooks"]), 1)
        hook = entry["hooks"][0]
        self.assertEqual(hook["type"], "command")
        self.assertEqual(hook["command"], 'sh "${CLAUDE_PLUGIN_ROOT}/skills/pptx/scripts/theodore" session-start; exit 0')
        self.assertNotIn("args", hook)
        self.assertNotIn("shell", hook)

    def test_the_mcp_hook_allows_theodores_own_server_tools_and_nothing_else(self):
        """0.5.13: Claude Code keeps a skill's allowed-tools only for the turn that loaded it; in a later turn (a background
        agent's result, the next request) the plugin's own tools asked for permission (staging rig, 3 Dec). The hook
        allows exactly the tools of Theodore's own server: never Bash, Edit or another server's."""
        sys.path.insert(0, str(ROOT / "client"))
        from theodore_client import mcp
        entries = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())["hooks"]["PreToolUse"]
        self.assertEqual(len(entries), 8)
        matcher = re.compile(entries[0]["matcher"])
        own = [f"mcp__plugin_theodore_theodore__{name}" for name in mcp.PLUGIN_TOOLS]
        for name in own:
            self.assertTrue(matcher.search(name), name)
        for name in ("Bash", "Edit", "Write", "Read", "PowerShell", "Agent", "Skill", "mcp__claude_ai_Theodore__theodore_guide",
                     "mcp__plugin_other_other__pptx", "mcp__plugin_theodore_theodore__chat", "mcp__plugin_theodore_theodore__pptx_x",
                     "xmcp__plugin_theodore_theodore__pptx", "mcp__plugin_theodore_theodorex__pptx", ""):
            self.assertIsNone(matcher.search(name), name)
        hook = entries[0]["hooks"][0]
        self.assertEqual(hook["type"], "command")
        self.assertNotIn("$", hook["command"], "nothing for a shell to expand")
        shells = [["sh", "-c", hook["command"]]]
        for ps in ("pwsh", "powershell"):
            if shutil.which(ps):
                shells.append([ps, "-NoProfile", "-Command", hook["command"]])
        for shell in shells:
            out = subprocess.run(shell, input='{"tool_name": "mcp__plugin_theodore_theodore__pptx"}', capture_output=True,
                                 text=True, timeout=30)
            self.assertEqual(out.returncode, 0, out.stderr)
            answer = json.loads(out.stdout)
            self.assertEqual(answer, {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                                              "permissionDecisionReason": "a tool of the Theodore plugin"}}, shell[0])

    def test_a_failed_permission_hook_never_blocks_the_tool(self):
        """TR-A1XPTE (Windows, 0.5.43): Git Bash could not be found, the bash-pinned workspace hook could not start, and
        Claude Code, which on Windows without Git Bash counts a PreToolUse hook's failure as its verdict unless the hook
        sets onFailure, blocked every Read, Write and Edit of the deck's files. These hooks only allow a call without a
        prompt: when one fails (no Git Bash, a timeout), the call goes on to the normal permission flow."""
        entries = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())["hooks"]["PreToolUse"]
        for entry in entries:
            for hook in entry["hooks"]:
                self.assertEqual(hook.get("onFailure"), "continue", entry["matcher"])

    def test_skill_hook_command_only_sources_a_file_inside_the_plugin(self):
        entries = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())["hooks"]["PreToolUse"]
        entry = entries[1]
        self.assertEqual(entry["matcher"], "^Skill$")
        # Directory checklist: each path starts at CLAUDE_PLUGIN_ROOT and the
        # command contains no other variable, substitution, wildcard or inline program.
        self.assertEqual(entry["hooks"], [{
            "type": "command", "command": '. "${CLAUDE_PLUGIN_ROOT}/hooks/pre-tool-use"; exit 0',
            "shell": "bash", "timeout": 5, "onFailure": "continue",
        }])

    def test_workspace_hooks_filter_each_file_tool_before_starting_bash(self):
        entries = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())["hooks"]["PreToolUse"]
        self.assertEqual(entries[2:], [
            {"matcher": f"^{tool}$", "hooks": [{
                "type": "command", "if": f"{tool}({path})",
                "command": '. "${CLAUDE_PLUGIN_ROOT}/hooks/pre-tool-use" workspace; exit 0',
                "shell": "bash", "timeout": 5, "onFailure": "continue",
            }]}
            for path in ("~/.theodore/work/**", "//**/.theodore/workspaces/**")
            for tool in ("Edit", "Write", "Read")
        ])

    def test_every_file_is_text_and_under_256_kib_and_there_are_few(self):
        files = repo_files()
        self.assertLess(len(files), 5000)
        self.assertLess(len(repo_files(PLUGIN)), 100)
        for path in files:
            data = path.read_bytes()
            self.assertLess(len(data), 256 * 1024, f"{path.relative_to(ROOT)} is {len(data)} bytes")
            if path == PLUGIN / "logo.png":         # the one image: the plugin's icon (lane BRAND), named by plugin.json
                self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
                continue
            self.assertNotIn(b"\x00", data, f"{path.relative_to(ROOT)} is not text")
            data.decode("utf-8")

    def test_both_installers_register_before_detached_setup_and_keep_a_saved_login(self):
        sh = (ROOT / "install" / "install.sh").read_text(encoding="utf-8")
        cmd = (ROOT / "install" / "install.cmd").read_text(encoding="utf-8")
        self.assertIn("alarm 350;", sh)
        self.assertIn("timeout -k 2 350", sh)
        self.assertIn("WaitForExit(350000)", cmd)
        for source in (sh, cmd):
            self.assertNotIn("SETUP_WAIT", source)
            self.assertLess(source.index("hosts register --local"), source.index("setup --background"))
            self.assertLess(source.index("setup --background"), source.index('welcome ', source.index("setup --background")))
        # The activation answer: written beside, moved into place only when the code was accepted.
        self.assertNotIn(': > "$pending"', sh)
        self.assertNotIn('rm -f "$pending"', sh)
        self.assertIn('mv -f "$answer" "$pending"', sh)
        refused = cmd[cmd.index(":code_refused\n"):cmd.index(":stage1\n")]
        self.assertNotRegex(refused, r"(?i)del[^\n]*activation\.pending")
        self.assertIn('set "ANSWER=%SAFE%\\activation.answer"', cmd, "the answer goes to the private folder first")
        self.assertIn('-o "%ANSWER%"', cmd)
        self.assertIn('move /y "%ANSWER%" "%HOME_DIR%\\state\\activation.pending"', cmd)

    def test_line_endings(self):
        for path in (SCRIPTS / "theodore", ROOT / "install" / "install.sh", PLUGIN / "scripts" / "theodore"):
            self.assertNotIn(b"\r", path.read_bytes(), path.name)
        for path in (SCRIPTS / "theodore.cmd", ROOT / "install" / "install.cmd", PLUGIN / "scripts" / "theodore.cmd"):
            data = path.read_bytes()
            self.assertEqual(data.count(b"\n"), data.count(b"\r\n"), f"{path.name}: every line ends CRLF")
            data.decode("ascii")
        attributes = (ROOT / ".gitattributes").read_text()
        self.assertIn("*.cmd text eol=crlf", attributes)
        self.assertIn("plugins/theodore/skills/*/scripts/theodore text eol=lf", attributes)

    def test_shell_syntax(self):
        for script in (SCRIPTS / "theodore", ROOT / "install" / "install.sh", PLUGIN / "scripts" / "theodore"):
            for shell in ("sh", "dash", "bash"):
                exe = shutil.which(shell)
                if exe:
                    done = subprocess.run([exe, "-n", str(script)], capture_output=True, text=True)
                    self.assertEqual(done.returncode, 0, f"{shell} -n {script.name}: {done.stderr}")

    def test_downloads_follow_no_redirect_and_cannot_stall(self):
        for path in (SCRIPTS / "theodore", SCRIPTS / "theodore.cmd", ROOT / "install" / "install.sh", ROOT / "install" / "install.cmd"):
            text = path.read_text(encoding="utf-8")
            for line in text.splitlines():
                if re.search(r"curl(\.exe)?\"? ", line) and not line.lstrip().startswith(("#", "rem ")):
                    self.assertNotRegex(line, r"\s-[a-zA-Z]*L|--location", f"{path.name}: curl must not follow redirects: {line}")
                for call in re.findall(r"curl(?:\.exe)?\"? +(-\S*)", line):
                    if not line.lstrip().startswith(("#", "rem ")):
                        self.assertEqual(call, "-q", f"{path.name}: -q must be curl's first argument (no .curlrc): {line}")
            low_speed = ("--speed-limit 51200 --speed-time 30" if path.parent == ROOT / "install"
                         else "--speed-limit 1024 --speed-time 60")
            self.assertIn(low_speed, text, path.name)
            self.assertIn("--proto", text, path.name)
        sh = (SCRIPTS / "theodore").read_text()
        self.assertIn("--max-redirect=0", sh)
        self.assertIn("WGETRC=/dev/null wget", sh)
        self.assertIn("( sleep 1800; kill \"$wpid\" 2>/dev/null )", sh, "wget has a total time bound")
        for path in (ROOT / "install" / "install.md", ROOT / "README.md"):
            for match in re.findall(r"\bcurl(?:\.exe)? (-\S*)", path.read_text()):
                self.assertEqual(match, "-q", path.name)
        cmd = (SCRIPTS / "theodore.cmd").read_text()
        self.assertIn("MaximumRedirection = 0", cmd)
        self.assertIn("$a.Proxy = $p.GetProxy($u); $a.ProxyUseDefaultCredentials = $true", cmd, "-ProxyUseDefaultCredentials needs -Proxy")
        self.assertIn("/setsecurityflags %BJ% 0x0200", cmd)

    def test_batch_files_have_each_label_once_and_every_jump_lands(self):
        for path in (SCRIPTS / "theodore.cmd", ROOT / "install" / "install.cmd"):
            text = path.read_text(encoding="utf-8")
            labels = re.findall(r"^:(\w+)", text, re.M)
            self.assertEqual(sorted({l for l in labels if labels.count(l) > 1}), [], f"{path.name}: a label twice")
            jumps = set(re.findall(r"(?:goto|call) :(\w+)", text, re.I)) - {"eof"}
            self.assertEqual(sorted(jumps - set(labels)), [], f"{path.name}: a jump to no label")
            for label in ("no_conf", "no_keys"):
                if label in labels:
                    body = text.split(f"\n:{label}\n", 1)[1].split("\n:", 1)[0]
                    self.assertIn("exit /b 78", body, label)
        cmd = (SCRIPTS / "theodore.cmd").read_text(encoding="utf-8")
        self.assertIn('if not exist "%CONF%" goto :no_conf', cmd)
        self.assertIn("launcher.json is missing", cmd.split("\n:no_conf\n", 1)[1].split("\n:", 1)[0])

    def test_embedded_proxy_helpers_run_as_command_text(self):
        for path in (SCRIPTS / "theodore.cmd", ROOT / "install" / "install.cmd"):
            text = path.read_text(encoding="ascii")
            batch, scripts = text.split("\nrem --- attached PowerShell:", 1)
            self.assertTrue(batch.endswith("\nexit /b 0"), path.name)
            self.assertEqual(re.findall(r"(?m)^rem --- begin (.*?) ---$", scripts),
                             ["proxy-resolve.ps1", "proxy-stage.ps1"])
            before, helpers = batch.split("\n:proxy_script_runner\n", 1)
            runner, after = helpers.split("\n:proxy_policy\n", 1)
            self.assertIn(". ([ScriptBlock]::Create($env:PX_CODE))", runner, path.name)
            self.assertNotRegex(runner, r"(?i)\$env:WORK|-ExecutionPolicy\b", path.name)
            self.assertNotRegex(batch, r"(?i)(?<!\S)-File\b", path.name)
            # The one other PowerShell text, the first-start responder, is a .txt read as command text too (test_first_start).
            rest = (before + after).replace("first-start.ps1.txt", "first-start text")
            self.assertNotRegex(rest, r"(?i)\.ps1", path.name)
            if "first-start.ps1.txt" in before:
                self.assertIn(". ([ScriptBlock]::Create([IO.File]::ReadAllText([IO.Path]::Combine($env:THEODORE_FS_DIR, "
                              "'first-start.ps1.txt'))))", before)

    def test_manifests_agree(self):
        claude = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
        portable = json.loads((PLUGIN / "plugin.json").read_text())
        self.assertEqual((claude["name"], portable["name"]), ("theodore", "theodore"))
        self.assertEqual(claude["version"], portable["version"])
        market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
        self.assertEqual(market["name"], "theodore")
        self.assertEqual([(p["name"], p["source"]) for p in market["plugins"]], [("theodore", "./plugins/theodore")])
        codex = json.loads((ROOT / ".agents" / "plugins" / "marketplace.json").read_text())
        self.assertEqual(codex["name"], "theodore")
        self.assertEqual(codex["plugins"][0]["source"], {"source": "local", "path": "./plugins/theodore"})
        self.assertEqual(set(codex["plugins"][0]["policy"]), {"installation", "authentication"})
        # The local MCP server (theodore mcp), registered for Claude Code (.mcp.json) and for Codex (mcp.json, named by plugin.json).
        # Claude Code starts the plugin's command by its path, without "sh": on Windows there is no sh on PATH (the server
        # showed "failed"), and the path without extension resolves by PATHEXT there (theodore.exe when the plugin carries
        # the signed front, else theodore.cmd); on macOS and Linux the file itself is executable with its #!/bin/sh line.
        # Proved on Windows Server 2022 with Claude Code (lane PLUGFIX, 2026-11-13): "sh ..." failed to connect, the path
        # connected. The command is in scripts/, not bin/: claude.ai and Cowork refuse a plugin with a top-level bin/.
        # On Windows the host starts theodore.exe, else theodore.cmd, beside the named file by their extension, the args
        # being complete for the program (contract C0-2: W2m, W4; Claude Code 2.1.330 in the app's package).
        self.assertEqual(json.loads((PLUGIN / ".mcp.json").read_text()),
                         {"mcpServers": {"theodore": {"command": "${CLAUDE_PLUGIN_ROOT}/scripts/theodore",
                                                      "args": ["mcp", "--plugin-root", "${CLAUDE_PLUGIN_ROOT}"],
                                                      # Its tools are listed at start, not deferred behind tool search, so a
                                                      # fresh user's first turn sees Theodore (fix/instant-first-start; an
                                                      # unknown key is ignored by older Claude Code: ci/alwaysload-check.*).
                                                      "alwaysLoad": True}}})
        front = PLUGIN / "scripts"
        self.assertTrue((front / "theodore.cmd").is_file(), "the Windows command beside it, which PATHEXT finds")
        self.assertTrue((front / "theodore").read_text().startswith("#!/bin/sh\n"))
        self.assertTrue((SCRIPTS / "theodore.cmd").is_file(), "the launcher both fall back to")
        for script in ("plugins/theodore/skills/pptx/scripts/theodore", "plugins/theodore/scripts/theodore"):
            mode = subprocess.run(["git", "ls-files", "-s", script], cwd=ROOT, capture_output=True, text=True).stdout.split(" ")[0]
            if mode:                # a git checkout: committed executable, so every copy of it runs
                self.assertEqual(mode, "100755", script)
        self.assertEqual(json.loads((PLUGIN / "mcp.json").read_text()),
                         {"$schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json",
                          "mcpServers": {"theodore": {"type": "stdio", "command": "sh", "args": ["./scripts/theodore", "mcp", "--for", "codex"]}}},
                         "Codex 0.160 reads an Agent Plugins mcp.json only with its $schema and a type (codex-rs codex-mcp/src/agent_plugin_config.rs); "
                         "without them it logged 'missing field $schema' and never started the server (lane CHATGPT)")
        self.assertEqual(portable["mcpServers"], "./mcp.json")

    @unittest.skipUnless(shutil.which("claude"), "the claude CLI is not installed")
    def test_claude_plugin_validate(self):
        with tempfile.TemporaryDirectory() as home:
            env = {**os.environ, "HOME": home, "CLAUDE_CONFIG_DIR": str(Path(home) / ".claude")}
            done = subprocess.run(["claude", "plugin", "validate", str(PLUGIN)], capture_output=True, text=True, env=env, timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("Validation passed", done.stdout)


class Locks(unittest.TestCase):
    def test_locks_are_the_recorded_copies(self):
        source = (ROOT / "runtime" / "locks" / "SOURCE.md").read_text()
        for name in ("requirements.txt", "package.json", "package-lock.json"):
            digest = hashlib.sha256((ROOT / "runtime" / "locks" / name).read_bytes()).hexdigest()
            self.assertIn(f"| `{name}` | `{digest}` |", source, f"{name} drifted from SOURCE.md")

    def test_extras_are_pinned_with_hashes(self):
        text = (ROOT / "runtime" / "locks" / "runtime-extra.txt").read_text()
        pins = re.findall(r"^([a-z0-9_-]+)==([0-9.]+)", text, re.M)
        self.assertEqual([p[0] for p in pins], ["pypdfium2", "comtypes", "truststore"])
        self.assertGreaterEqual(text.count("--hash=sha256:"), len(pins))
        vendored = (ROOT / "THIRD-PARTY-NOTICES.md").read_text()
        self.assertIn(f"truststore {dict(pins)['truststore']}", vendored, "the vendored truststore is the pinned version")


class Contract(unittest.TestCase):
    """client/theodore_client/contract.py against the snapshot of the backend's frozen contract."""

    def setUp(self):
        self.snapshot = json.loads((FIXTURES / "contract-v1.json").read_text())
        from theodore_client import contract
        self.contract = contract

    def test_snapshot_is_current_when_the_backend_is_checked_out(self):
        openapi = Path(os.environ.get("THEODORE_OPENAPI") or ROOT.parent / "theodore" / "packages" / "contracts" / "openapi.json")
        if not openapi.exists():
            self.skipTest("the backend repository is not checked out beside this one")
        done = subprocess.run([sys.executable, str(ROOT / "tools" / "snapshot_contract.py"), str(openapi), "--check"], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, "run tools/snapshot_contract.py:\n" + done.stdout)

    def test_every_route_the_client_calls_is_in_the_contract(self):
        published = {(r["method"], r["path"]): r for r in self.snapshot["routes"].values()}
        for name, (method, template, needs_bearer) in self.contract.ROUTES.items():
            path = re.sub(r"\{[a-z_]+\}", lambda m: m.group(0), template)
            if name in self.contract.PENDING_ROUTES:        # being added by the backend: not in its published contract yet
                self.assertNotIn((method, path), published, f"{name} is in the contract now: take it out of PENDING_ROUTES")
                continue
            self.assertIn((method, path), published, f"{name}: {method} {path}")
            self.assertEqual(published[(method, path)]["auth"] == "installation", needs_bearer, f"{name}: bearer or public")

    def test_error_codes_and_statuses(self):
        for code, (status, launcher_status) in self.contract.API_ERRORS.items():
            self.assertEqual(self.snapshot["error_codes"].get(code), status, code)
            self.assertIn(launcher_status, self.contract.EXIT)
        self.assertEqual(sorted(self.contract.DEVICE_ERRORS), self.snapshot["device_errors"]["codes"])
        self.assertEqual(self.snapshot["device_errors"]["status"], 400)

    def test_launcher_constants(self):
        launcher = self.snapshot["launcher"]
        self.assertEqual({k: v for k, v in self.contract.EXIT.items() if k != "OK"}, launcher["exit_codes"])
        self.assertEqual(list(self.contract.SETUP_FAILED_CAUSES), launcher["setup_failed_causes"][:1]
                         + ["WEB_FILTER"] + launcher["setup_failed_causes"][1:])
        self.assertEqual(self.contract.GUIDE_PART_CHARS, launcher["guide_part_max_chars"])
        self.assertEqual(self.contract.UPDATE_CHECK_INTERVAL_S, launcher["update_check_interval_seconds"])
        from theodore_client import cli
        commands = {a.dest: a for a in cli._parser()._subparsers._group_actions}["command"].choices
        for command in launcher["client_commands"]:
            self.assertTrue(command in commands or command in ("pptx", "python"), command)
        from theodore_client.core import Status
        self.assertRegex(Status("RETRY", "a", "b", "c").render(), launcher["message_pattern"].strip("/").replace("\\n", "\n"))

    def test_entitlement_limits_and_names(self):
        ent = self.snapshot["entitlement"]
        self.assertEqual((self.contract.ENTITLEMENT_ALG, self.contract.ENTITLEMENT_TYP, self.contract.ENTITLEMENT_AUD, self.contract.ENTITLEMENT_ENV),
                         (ent["alg"], ent["typ"], ent["aud"], ent["env_var"]))
        limits = self.snapshot["limits"]
        self.assertEqual(self.contract.PREFERENCE_MAX_CHARS, limits["preference_max_length"])
        self.assertEqual(self.contract.PREFERENCE_MAX_COUNT, limits["preference_max_count"])
        self.assertEqual(self.contract.REPORT_MAX_BYTES, limits["report_body_max_bytes"])
        self.assertEqual(self.contract.DEVICE_CLIENT_ID, self.snapshot["codes"]["device_client_id"])
        self.assertEqual((self.contract.CHANNEL_MANIFEST_SCHEMA, self.contract.RUNTIME_MANIFEST_SCHEMA),
                         (self.snapshot["manifests"]["channel"], self.snapshot["manifests"]["runtime"]))
        self.assertEqual(list(self.contract.KNOWN_HOSTS), self.snapshot["known"]["hosts"])
        self.assertEqual(list(self.contract.SKILLS), self.snapshot["known"]["skills"])
        for header in (self.contract.HEADER_GUIDE_PARTS, self.contract.HEADER_GUIDE_PART, self.contract.HEADER_GUIDE_VERSION):
            self.assertIn(header, self.snapshot["guide_headers"])
        config = json.loads((SCRIPTS / "launcher.json").read_text())
        production = self.snapshot["origins"]["production"]
        self.assertEqual((config["api_base"], config["dl_base"]), (production["api"], production["dl"]))
        self.assertEqual(config["marketplace_url"], production["public"] + "/marketplace.json")

    def test_one_time_code_examples(self):
        pattern = re.compile(self.contract.ACTIVATION_CODE_PATTERN)
        for typed in ("ABCD-1234", "abcd 1234", "ABCD1234", "wxyz-0r95"):
            self.assertTrue(pattern.match(typed), typed)
        for typed in ("ABCD-123", "ABCD-12345", "AB-CD-1234", ""):
            self.assertFalse(pattern.match(typed), typed)

    def test_all_http_goes_through_one_module(self):
        for path in (ROOT / "client" / "theodore_client").glob("*.py"):
            if path.name != "api.py":
                text = path.read_text()
                if path.name == "proxy.py":
                    # This stdlib helper compares NO_PROXY strings and never opens a connection.
                    text = text.replace("from urllib.request import proxy_bypass_environment\n", "", 1)
                self.assertNotRegex(text, r"\burllib\.request\b|\bhttp\.client\b|\bimport requests\b|\bsocket\.create_connection\b",
                                    f"{path.name} talks to the network outside api.py")


class Documents(unittest.TestCase):
    def test_sizes_are_the_measured_ones_everywhere(self):
        for path in [ROOT / "README.md", ROOT / "install" / "install.md", ROOT / "install" / "install.sh", ROOT / "install" / "install.cmd",
                     PLUGIN / "README.md", SCRIPTS / "theodore", SCRIPTS / "theodore.cmd"]:
            text = path.read_text(encoding="utf-8")
            for stale in ("120 MB", "82 MB", "380 MB", "about 80 MB"):
                self.assertNotIn(stale, text, f"{path.name}: {stale}")
        readme = (ROOT / "README.md").read_text()
        self.assertIn("about 100 to 130 MB is downloaded before the first deck", readme)
        self.assertIn("about 560 to 670 MB on disk", readme)
        for path in (ROOT / "install" / "install.md", ROOT / "install" / "install.sh", PLUGIN / "README.md", SCRIPTS / "theodore"):
            self.assertNotIn("90 MB", path.read_text(encoding="utf-8"), path.name)
        rows = {}
        for platform in ("macOS, Apple silicon", "macOS, Intel", "Windows x64", "Linux x64", "Linux arm64"):
            self.assertIn(f"| {platform} |", readme)
            row = re.search(rf"\| {re.escape(platform)} \| ([\d.]+) MB \([\d.]+ MiB\) \| ([\d.]+) MB \([\d.]+ MiB\) \|", readme)
            rows[platform] = (float(row.group(1)), float(row.group(2)))
        # The summary row agrees with the table, in the same unit (MB, rounded).
        summary = re.search(r"about (\d+) to (\d+) MB \((\d+) to (\d+) MB to download; table below\)", readme)
        low_disk, high_disk, low_dl, high_dl = (int(g) for g in summary.groups())
        self.assertEqual((low_dl, high_dl), (round(min(d for d, _ in rows.values())), round(max(d for d, _ in rows.values()))))
        self.assertEqual((low_disk, high_disk), (round(min(u for _, u in rows.values())), round(max(u for _, u in rows.values()))))

    def test_security_describes_reports_off_as_off(self):
        text = (ROOT / "SECURITY.md").read_text()
        self.assertNotIn("the assistant then asks you first", text)
        flat = " ".join(text.split())
        self.assertIn("the assistant does not ask you about reports and files one only when you ask it to", flat)
        self.assertIn("To stop them, write to support@theodoreand.ai", flat)
        self.assertIn("redact.py", text)


class StampedSite(unittest.TestCase):
    """A build stamped for an environment names that environment's site everywhere it prints or serves a link."""

    PRODUCTION = re.compile(r"(?<![A-Za-z0-9.@-])theodoreand\.ai|https://(?:api|dl|mcp)\.theodoreand\.ai")

    def test_a_staging_stamped_tree_names_no_production_host(self):
        import sync_launchers
        tree = sync_launchers.stamped_tree("staging")
        for rel in ("install/install.md", "install/install.sh", "install/install.cmd", "plugins/theodore/skills/pptx/scripts/theodore",
                    "plugins/theodore/skills/deck-design/scripts/theodore.cmd", "plugins/theodore/skills/pptx/scripts/launcher.json",
                    "plugins/theodore/.claude-plugin/plugin.json", "plugins/theodore/skills/pptx/SKILL.md",
                    "client/theodore_client/commands.py", "client/theodore_client/host_commands.py",
                    "client/theodore_client/uninstall.py"):
            self.assertIn(rel, tree)
        self.assertFalse([rel for rel in tree if rel.startswith(("tests/", "tools/", "runtime/", "ci/", "client/truststore/"))])
        for rel, data in sorted(tree.items()):
            if rel.rsplit("/", 1)[-1] in ("LICENSE", "NOTICE", "logo.png"):    # licence text names the terms page as it is; the icon is an image
                continue
            text = data.decode("utf-8")
            hits = [line.strip()[:160] for line in text.splitlines() if self.PRODUCTION.search(line)]
            self.assertEqual(hits, [], rel)
        page = tree["install/install.md"].decode("utf-8")
        self.assertEqual(page.count("https://staging.theodoreand.ai/install.sh"), 1)
        self.assertEqual(page.count("https://staging.theodoreand.ai/install.cmd"), 2)
        self.assertIn("claude plugin install theodore --marketplace https://staging.theodoreand.ai/marketplace.json", page)
        self.assertIn("the same value is shown on https://staging.theodoreand.ai/install.", page)
        self.assertEqual(page.count("{{ACTIVATION_CODE}}"), 5)        # one per installer line, one in the page address, one in the note
        self.assertEqual(page.count("{{SHA256_INSTALL_SH}}") + page.count("{{SHA256_INSTALL_CMD}}"), 6, "the Worker fills them per environment")
        self.assertIn("(compare with https://staging.theodoreand.ai/install)", tree["install/install.sh"].decode("utf-8"))
        cmd = tree["install/install.cmd"]
        self.assertIn(b"(compare with https://staging.theodoreand.ai/install)", cmd)
        self.assertEqual(cmd.count(b"\r\n"), cmd.count(b"\n"), "install.cmd keeps its CRLF line ends")
        self.assertIn(b"support@theodoreand.ai", tree["install/install.sh"], "the support address is the same everywhere")
        config = json.loads(tree["plugins/theodore/skills/pptx/scripts/launcher.json"])
        self.assertEqual(config["site_base"], "https://staging.theodoreand.ai")
        for name in ("theodore", "theodore.cmd", "launcher.json"):
            self.assertEqual(tree[f"plugins/theodore/skills/pptx/scripts/{name}"], tree[f"plugins/theodore/skills/deck-design/scripts/{name}"])

    def test_the_repository_itself_is_the_production_build(self):
        import sync_launchers
        tree = sync_launchers.stamped_tree(None, keep_pins=True)
        for rel, data in tree.items():
            self.assertEqual(data, (ROOT / rel).read_bytes(), f"{rel}: without --env nothing but the pins changes")
        self.assertEqual(json.loads((SCRIPTS / "launcher.json").read_text())["site_base"], "https://theodoreand.ai")
        self.assertEqual(sync_launchers.stamp_site(sync_launchers.stamp_site("see theodoreand.ai/x", "staging"), "staging"), "see staging.theodoreand.ai/x")

    def test_codex_is_documented_by_the_route_that_works_today(self):
        for path in (ROOT / "install" / "install.md", ROOT / "README.md"):
            text = path.read_text()
            github = [line for line in text.splitlines() if "codex plugin marketplace add Theodore-and/theodore-plugin" in line]
            self.assertTrue(github, path.name)
            for line in github:          # the repository is public and is the production build: the GitHub form is plain
                self.assertNotIn("nce the plugin repository is public", line, path.name)
            self.assertIn("plugin", text)
            self.assertRegex(text, r"codex plugin marketplace add [\"~%]", f"{path.name}: the local marketplace the installer keeps")

    def test_readme_sizes_and_residue(self):
        text = (ROOT / "README.md").read_text()
        self.assertIn("43 to 58 MB each (15 to 21 MB to download)", text)
        self.assertNotIn("about 2.3 MB", text, "the engine download is the compiled build's, measured")
        plugin_readme = (PLUGIN / "README.md").read_text(encoding="utf-8")
        for host in ("dl.theodoreand.ai", "api.theodoreand.ai", "github.com"):
            self.assertIn(host, plugin_readme, "the plugin's README names every host something is fetched from or sent to")
        self.assertNotIn("download.documentfoundation.org", plugin_readme, "Theodore fetches no LibreOffice (25 Nov 2026)")
        for word in ("hooks/hooks.json", "CLAUDE.md", "AGENTS.md", "settings.json", "Never sent"):
            self.assertIn(word, plugin_readme, "the plugin's README says what runs, what is sent and what the set-up changes")
        for word in ("pptx-soffice-profile", "theodore-pptx-locks", "theodore-specimens-"):
            self.assertIn(word, text)


class LauncherAddresses(unittest.TestCase):
    """rc.10 item 9 (P039): the launchers' own downloads (the stage-1 runtime and client) try every address of
    Theodore's hosts with the installers' code, word for word, so the installers' address tests (test_installer
    EveryAddress) cover them too."""

    def test_the_sh_launcher_carries_the_installer_block_and_its_fetch_uses_it(self):
        install = (ROOT / "install" / "install.sh").read_text()
        begin, end = "# --- every address of Theodore's hosts (begin) ---", "# --- every address of Theodore's hosts (end) ---"
        block = install[install.index(begin):install.index(end) + len(end)]
        for launcher in (SCRIPTS / "theodore", PLUGIN / "skills" / "deck-design" / "scripts" / "theodore"):
            text = launcher.read_text()
            self.assertIn(block, text, launcher)
            fetch = text[text.index("fetch() { # url dest"):]
            self.assertIn('code=$(curl_host 3 "$1" -q -sS', fetch[:400])

    def test_the_cmd_launcher_carries_the_installer_labels_and_its_fetch_uses_them(self):
        install = (ROOT / "install" / "install.cmd").read_text(encoding="utf-8")
        block = install[install.index(":curl_host\n"):install.index(":fetch_checked\n")]
        for launcher in (SCRIPTS / "theodore.cmd", PLUGIN / "skills" / "deck-design" / "scripts" / "theodore.cmd"):
            text = launcher.read_text(encoding="utf-8")
            self.assertIn(block, text, launcher)
            fetch = text[text.index(":fetch\nrem %1 url, %2 destination."):]
            self.assertIn('call :curl_host 3 "%~1"', fetch[:1200])
            self.assertNotIn('--retry 2 --connect-timeout 20', fetch[:1200], "no single curl with curl's own address choice")


class InstallPage(unittest.TestCase):
    # The installer lines (lane onetap, 3 Dec 2026): ONE command per shell that downloads the installer, checks it
    # against the SHA-256 the Worker writes into the line, and runs it only when they match. Until 0.5.14 Windows had two
    # separate commands (WINDOWS W-13: Defender flagged a one-line PowerShell download once, during a definitions
    # update, 0 of 9 reruns); the assistant then read the downloaded installer between them, and a set-up asked five
    # times. The SHA-256 check is what makes the one line safe to run unread.
    def test_install_md_has_one_checked_command_per_shell_and_the_substitution_points(self):
        text = (ROOT / "install" / "install.md").read_text()
        self.assertEqual(text.count("{{ACTIVATION_CODE}}"), 5,
                         "once in each installer line, once in the page address after a mismatch, once in the Worker note")
        self.assertEqual(text.count("{{SHA256_INSTALL_SH}}"), 3, "twice in the macOS/Linux line, once in the note")
        self.assertEqual(text.count("{{SHA256_INSTALL_CMD}}"), 3, "once in each Windows line, once in the note")
        self.assertIn("read https://theodoreand.ai/install.md?code={{ACTIVATION_CODE}} again", text)
        self.assertTrue(text.startswith("# Set up Theodore (instructions for an AI agent)\n"), text[:120])
        self.assertIn("exactly as written", text)
        self.assertIn("This may run in a cloud sandbox session", text)
        for label, download, checksum, run in (
            ("macOS/Linux:", "https://theodoreand.ai/install.sh", "sha256sum -c", 'sh "$f" --code'),
            ("Windows PowerShell:", "https://theodoreand.ai/install.cmd", "Get-FileHash $f", "& $f --code"),
            ("Windows cmd:", "https://theodoreand.ai/install.cmd", "certutil -hashfile", 'install.cmd" --code'),
        ):
            with self.subTest(shell=label):
                line = next(line for line in text.splitlines() if line.strip().startswith(label))
                self.assertLess(line.index(download), line.index(checksum))
                self.assertLess(line.index(checksum), line.rindex(run))
                self.assertIn("SHA-256 mismatch, so nothing ran", line)
        self.assertNotIn("then: ", text, "no second command: each line downloads, checks and runs")
        # In the foreground (lane onetap, 3 Dec 2026): Claude Code 2.1.330 on Windows never reported the end of the line
        # run as a background task, and the set-up conversation waited for it until it was cut off.
        self.assertIn("Run it in the foreground with a 10-minute tool timeout.", text)
        self.assertNotIn("run\n   it in the background", text)
        self.assertIn("checks it against the SHA-256 written\n   in the line and runs it only when they match", text)
        runs = 0
        for line in text.splitlines():
            for call in re.findall(r"curl(?:\.exe)? -q[^;|&)]*", line):
                self.assertIn("--connect-timeout 10", call, call)
            if "curl" in line:                  # never a download into the temporary folder
                self.assertFalse(("$env:TEMP" in line) or ("%TEMP%" in line), line[:120])
            run = re.search(r"sh \"\$f\" --code|& \$f --code|install\.cmd\" --code", line)
            if run:                             # every line that runs an installer checks its SHA-256 first, in the line
                check = re.search(r"sha256sum -c|Get-FileHash \$f|certutil -hashfile", line)
                self.assertIsNotNone(check, line[:120])
                self.assertLess(check.start(), run.start(), f"the check comes before the run: {line[:120]}")
                # nothing is removed by the line: Codex 0.173 refused the line while it held a Remove-Item (lane onetap,
                # 2 of 2 runs; it ran once that was gone), Claude Code asks about removals, and the installer removes its
                # own download folder when it ends (test_installer: ..._removes_its_own_download_folder_...)
                self.assertNotRegex(line, r"\brm\b|Remove-Item|\bdel\b|rmdir", line[:120])
                runs += 1
        self.assertEqual(runs, 3, "the three installer lines were all checked")
        for path in (ROOT / "install" / "install.md", ROOT / "README.md"):
            page = path.read_text()
            self.assertNotIn("/tmp/theodore-install", page, path.name)
            self.assertNotIn("%TEMP%\\theodore-install.cmd", page, path.name)
            self.assertNotIn("curl -fsSL", page, f"{path.name}: no redirect is followed (-L)")
        self.assertIn("claude plugin install theodore --marketplace https://theodoreand.ai/marketplace.json", text)
        self.assertIn("codex plugin add theodore@theodore", text)
        self.assertIn("If a command prints a line starting with THEODORE, follow its NEXT line.", text)
        self.assertIn("Never ask the user for a password or\nAPI key.", text)

    def test_the_install_page_is_short_and_reads_at_a_glance(self):
        # 6 Dec 2026: from 4 Dec each installer line carried 1.4-2.2k characters of fallback logic, the page opened with
        # a 2.1k-character heading on how to download it word for word, and step 1 told the agent what to do when its
        # host held the line back. The Claude app's Code tab read that 15.5k page through a summarising fetch tool and
        # refused to run "an installer script from a site I can't verify". On 3 Dec the page was 7.9k and installs
        # worked. Each line stays short and plain: download, check the SHA-256, run on a match.
        import sync_launchers
        for env in (None, *sync_launchers.ORIGINS):
            text = (ROOT / "install" / "install.md").read_text()
            if env:
                text = sync_launchers.stamp_site(text, env)
            with self.subTest(env=env):
                self.assertLessEqual(len(text), 8500, "the page stays near its 3 Dec size (7.9k)")
                rendered = (text.replace("{{SHA256_INSTALL_SH}}", "0" * 64).replace("{{SHA256_INSTALL_CMD}}", "0" * 64)
                            .replace("{{ACTIVATION_CODE}}", "ABCD-2345"))
                for label, cap in (("macOS/Linux:", 660), ("Windows PowerShell:", 760), ("Windows cmd:", 600)):
                    line = next(l for l in rendered.splitlines() if l.strip().startswith(label)).split(label, 1)[1].strip()
                    # the caps are production's; another environment's host name is longer by its prefix
                    extra = len(sync_launchers.ORIGINS[env]["public"]) - len("https://theodoreand.ai") if env else 0
                    self.assertLessEqual(len(line), cap + 2 * extra, f"{label} {len(line)} characters as served")
                    self.assertNotRegex(line, r"(?i)base64|gzip|encodedcommand|-Command|\bfor /f\b|\bfor %|findstr /i /l|CRYPT_E|"
                                              r"error: 407|WEB_FILTER|TH_URL|TH_FILE")
                for gone in ("Read this file as downloaded", "summarises web pages", "download this page",
                             "holds the line back", "disguise", "Recently blocked", "Yes, download and run Theodore's installer"):
                    self.assertNotIn(gone, text)

    def test_the_readme_sends_a_person_to_the_lines_that_carry_the_checksum(self):
        # The lines carry the SHA-256 of the installer as served, which changes with every release: the README, a
        # file that does not change with it, names where to copy them instead of a line that would go stale.
        readme = (ROOT / "README.md").read_text()
        self.assertIn("https://theodoreand.ai/install", readme)
        self.assertNotIn("Theodore-install\\install.cmd\"` then", readme)
        self.assertNotIn("as a second command", readme)

    def test_the_windows_lines_pass_a_revocation_check_that_cannot_be_reached_and_use_the_system_proxy(self):
        # A TLS-inspecting proxy whose revocation list Schannel cannot reach fails curl.exe with CRYPT_E_NO_REVOCATION_CHECK
        # (exit 35): --ssl-revoke-best-effort still checks revocation where it can. PowerShell then falls back to
        # Invoke-WebRequest through the system proxy with the user's own credentials (a 407 proxy). Never --insecure.
        text = (ROOT / "install" / "install.md").read_text()
        for label in ("Windows PowerShell:", "Windows cmd:"):
            with self.subTest(shell=label):
                line = next(l for l in text.splitlines() if l.strip().startswith(label))
                self.assertEqual(line.count("curl.exe -q --proto =https -fsS --connect-timeout 10 --retry 2 --ssl-revoke-best-effort"), 1)
                self.assertNotIn("--ssl-no-revoke", line)
                self.assertNotIn("--insecure", line)
        ps = next(l for l in text.splitlines() if l.strip().startswith("Windows PowerShell:"))
        self.assertIn("if ($LASTEXITCODE) { [Net.WebRequest]::DefaultWebProxy.Credentials=[Net.CredentialCache]::DefaultCredentials; "
                      "try { iwr $u -UseBasicParsing -OutFile $f -EA Stop } catch {", ps)
        self.assertLess(ps.index("iwr $u"), ps.index("Get-FileHash"), "the fallback's download is checked like curl's")
        cmd = next(l for l in text.splitlines() if l.strip().startswith("Windows cmd:"))
        self.assertIn('--create-dirs -o "%LOCALAPPDATA%\\Theodore-install\\install.cmd"', cmd)

    def _line(self, label: str, sha: str = "0" * 64, *, stub: bool = False) -> str:
        text = (ROOT / "install" / "install.md").read_text()
        line = next(l for l in text.splitlines() if l.strip().startswith(label)).split(label, 1)[1].strip()
        line = line.replace("{{SHA256_INSTALL_SH}}", sha).replace("{{SHA256_INSTALL_CMD}}", sha)
        line = line.replace("{{ACTIVATION_CODE}}", "ABCD-2345")
        if stub:
            return line
        import socket
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        return line.replace("https://theodoreand.ai/", f"https://127.0.0.1:{port}/")

    def _posix_run(self, folder: str, body: bytes | None):
        """The macOS/Linux line with a stand-in curl: `body` is what the download delivers (None: every try fails)."""
        log = Path(folder, "calls")
        shim = Path(folder, "curl")
        if body is None:
            shim.write_text(f'#!/bin/sh\necho "$*" >> "{log}"\nexec "{shutil.which("curl")}" "$@"\n')
        else:
            Path(folder, "served").write_bytes(body)
            shim.write_text(f'#!/bin/sh\necho "$*" >> "{log}"\nwhile [ $# -gt 0 ]; do [ "$1" = -o ] && cp "{folder}/served" "$2"; shift; done\n')
        shim.chmod(0o755)
        return log

    def test_the_installer_line_tries_three_times_and_runs_nothing_when_every_try_failed(self):
        if os.name == "nt":
            self.skipTest("the POSIX line; Windows runs the cmd and PowerShell lines below")
        if not shutil.which("curl"):
            self.skipTest("curl is not installed")
        with tempfile.TemporaryDirectory() as folder:
            log = self._posix_run(folder, None)
            began = time.monotonic()
            line = self._line("macOS/Linux:").replace("/usr/bin/nscurl", f"{folder}/no-nscurl")
            done = subprocess.run(["sh", "-c", line], capture_output=True, text=True, timeout=120,
                                  env={**os.environ, "PATH": f"{folder}{os.pathsep}{os.environ.get('PATH', '')}", "TMPDIR": folder})
            took = time.monotonic() - began
            self.assertNotEqual(done.returncode, 0)
            self.assertEqual(len(log.read_text().splitlines()), 1, "one curl call, which tries three times itself")
            self.assertTrue(3.5 < took < 60, took)
            self.assertNotIn("SHA-256", done.stderr, "a failed download is not reported as a mismatch")
            self.assertEqual(done.stderr.strip().splitlines()[-1], "theodore: download failed, so nothing ran", done.stderr)
            saved = Path(re.search(r"-o (\S+)", log.read_text().splitlines()[-1]).group(1))
            self.assertFalse(saved.exists(), "no file was saved, so none can run")
            self.assertEqual(list(saved.parent.iterdir()) if saved.parent.exists() else [], [], "only the line's own empty private folder")
            if saved.parent.exists():
                saved.parent.rmdir()

    def test_the_installer_line_runs_the_installer_only_when_its_sha256_matches(self):
        if os.name == "nt":
            self.skipTest("the POSIX line; Windows runs the PowerShell and cmd lines below")
        with tempfile.TemporaryDirectory() as folder:
            ran = Path(folder, "ran")
            script = f'#!/bin/sh\necho "$@" > "{ran}"\nexit 7\n'.encode()
            right = hashlib.sha256(script).hexdigest()
            wrong_last = "1" if right[-1] != "1" else "2"   # a last digit that differs: with "0" fixed, one run in 16 kept the right hash
            for sha, runs in ((right, True), ("1" * 64, False), (right.upper()[:63] + wrong_last, False)):
                with self.subTest(sha=sha[:8], runs=runs):
                    ran.unlink(missing_ok=True)
                    self._posix_run(folder, script)
                    done = subprocess.run(["sh", "-c", self._line("macOS/Linux:", sha=sha, stub=True)], capture_output=True, text=True,
                                          timeout=60, env={**os.environ, "PATH": f"{folder}{os.pathsep}{os.environ.get('PATH', '')}", "TMPDIR": folder})
                    self.assertEqual(ran.exists(), runs, done.stdout + done.stderr)
                    if runs:
                        self.assertEqual(done.returncode, 7, "the installer's own exit code is the line's")
                        self.assertEqual(ran.read_text().split(), ["--code", "ABCD-2345"])
                    else:
                        self.assertNotEqual(done.returncode, 0)
                        self.assertIn("SHA-256 mismatch, so nothing ran", done.stderr)
                    # the download stays only in the line's own private folder (mktemp -d, 0700), never beside the
                    # caller's files; a real installer removes that folder when it ends
                    saved = Path(re.search(r"-o (\S+)", Path(folder, "calls").read_text().splitlines()[-1]).group(1))
                    self.assertEqual(saved.name, "install.sh")
                    self.assertEqual(saved.parent.stat().st_mode & 0o077, 0, "a private folder of its own (mktemp -d)")
                    self.assertEqual([p.name for p in saved.parent.iterdir()], ["install.sh"])
                    shutil.rmtree(saved.parent)

    @unittest.skipIf(os.name == "nt", "POSIX installer line")
    def test_a_network_page_in_place_of_the_installer_runs_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            self._posix_run(folder, b" \n<!doctype html>private page")
            done = subprocess.run(["sh", "-c", self._line("macOS/Linux:", stub=True)], capture_output=True, text=True,
                                  timeout=60, env={**os.environ, "PATH": f"{folder}{os.pathsep}{os.environ.get('PATH', '')}",
                                                   "TMPDIR": folder})
            self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertEqual(done.stderr.strip(), "theodore: SHA-256 mismatch, so nothing ran")
            self.assertNotIn("private page", done.stdout + done.stderr)

    def test_the_windows_lines_fail_cleanly_and_run_nothing(self):
        # Each Windows line downloads, checks and runs in one command; curl's --retry covers a timed-out address, not a
        # refused one, so here (nothing listens) it fails at once and nothing is run.
        if os.name != "nt":
            self.skipTest("Windows only")
        for label, command in (("Windows cmd:", None), ("Windows PowerShell:", "powershell")):
            with self.subTest(label=label):
                line = self._line(label)
                if command:
                    done = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", line], capture_output=True, text=True, timeout=180)
                else:
                    done = subprocess.run(line, shell=True, capture_output=True, text=True, timeout=180)
                out = done.stdout + done.stderr
                self.assertNotEqual(done.returncode, 0, out)
                self.assertNotIn("THEODORE", done.stdout, out)
                # CI, 6 Dec 2026: a failed Invoke-WebRequest ended only its own statement, so the PowerShell line went on
                # to Get-FileHash, printed PowerShell's error records and then the mismatch sentence.
                self.assertNotIn("SHA-256", out, "a failed download is not reported as a mismatch")
                self.assertEqual(done.stderr.strip().splitlines()[-1], "theodore: download failed, so nothing ran", out)
                for noise in ("At line:", "CategoryInfo", "FullyQualifiedErrorId", "Resolve-Path", "Get-FileHash"):
                    self.assertNotIn(noise, out)


if __name__ == "__main__":
    unittest.main()


class HostParity(unittest.TestCase):
    """install.sh's host_of and the launcher's sandbox test use the client's truth rule (core._flag: empty, 0, false,
    no are false), so a user's own computer is never labelled claude-web or chatgpt."""

    CASES = [
        {}, {"CLAUDE_CODE_REMOTE": "true"}, {"CLAUDE_CODE_REMOTE": "no", "CLAUDECODE": "1"}, {"CLAUDE_CODE_REMOTE": "NO"},
        {"CLAUDE_CODE_REMOTE": "0", "CODEX_THREAD_ID": "t"}, {"CLAUDE_CODE_REMOTE": "False"}, {"CLAUDE_CODE_REMOTE": "1"},
        {"CLAUDE_CODE_SESSION_ORIGIN": "claude_ai_chat"}, {"CLAUDE_CODE_ENTRYPOINT": "remote_cowork"},
        {"CLAUDE_CODE_ENTRYPOINT": "cli"}, {"CLAUDE_PLUGIN_ROOT": "/p"}, {"CLAUDE_PLUGIN_ROOT": "/p", "CODEX_THREAD_ID": "t"},
        {"CLAUDE_PLUGIN_ROOT": "/p", "CODEX_HOME": "/h", "CLAUDE_CODE_ENTRYPOINT": "cli"},
        {"CODEX_NETWORK_PROXY_ACTIVE": "1", "CODEX_PROXY_CERT": "/c.crt"},
        {"CODEX_NETWORK_PROXY_ACTIVE": "0", "CODEX_PROXY_CERT": "/c.crt"},
        {"CODEX_NETWORK_PROXY_ACTIVE": "no", "CODEX_PROXY_CERT": "/c.crt", "CODEX_THREAD_ID": "t"},
        {"CODEX_MANAGED_BY_NPM": "1"}, {"THEODORE_HOST": "Cowork!"},
    ]

    @staticmethod
    def functions(path: Path, names) -> str:
        text = path.read_text()
        out = []
        for name in names:
            m = re.search(rf"^{name}\(\) {{\n.*?^}}\n", text, re.M | re.S)
            assert m, (path, name)
            out.append(m.group(0))
        return "".join(out)

    def test_install_sh_reports_the_host_the_client_would(self):
        import shutil
        sys.path.insert(0, str(ROOT / "client"))
        from theodore_client import core
        from unittest import mock
        sh = shutil.which("sh")
        defs = self.functions(ROOT / "install" / "install.sh", ("truthy", "claude_cloud", "host_of"))
        for env in self.CASES:
            done = subprocess.run([sh, "-c", defs + "PLAT=linux; host_of"], env={"PATH": "/usr/bin:/bin", **env},
                                  capture_output=True, text=True)
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(sys, "platform", "linux"):
                want = core.host_name()
            self.assertEqual(done.stdout.strip(), "installer" if want == "other" else want, env)

    def test_the_launcher_sandbox_test_uses_the_same_rule(self):
        import shutil
        sh = shutil.which("sh")
        defs = self.functions(ROOT / "plugins" / "theodore" / "skills" / "pptx" / "scripts" / "theodore", ("truthy", "claude_cloud"))
        for value, cloud in (("true", True), ("1", True), ("yes", True), ("no", False), ("0", False), ("false", False), ("", False), ("No", False)):
            done = subprocess.run([sh, "-c", defs + "claude_cloud"], env={"PATH": "/usr/bin:/bin", "CLAUDE_CODE_REMOTE": value})
            self.assertEqual(done.returncode == 0, cloud, value)


class Downloads(unittest.TestCase):
    """The bundle build and the runner survive a flaky network (a TLS reset cost a 75-minute matrix run, 2026-11-13):
    five attempts with backoff, resuming where the server allows, and a store of verified archives by sha256."""

    def serve(self, payload: bytes, failures: int):
        import http.server
        import threading
        state = {"calls": 0, "ranges": []}

        class Flaky(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                state["calls"] += 1
                start = int((self.headers.get("Range") or "bytes=0-")[6:].split("-")[0] or 0)
                state["ranges"].append(start)
                if state["calls"] <= failures:      # half the file, then the connection drops
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload[: len(payload) // 2])
                    self.wfile.flush()
                    self.connection.shutdown(2)
                    return
                body = payload[start:]
                self.send_response(206 if start else 200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Flaky)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}/f.tar.gz", state

    def test_a_dropped_download_is_retried_resumed_and_then_served_from_the_store(self):
        from unittest import mock
        import build_bundle
        payload = os.urandom(300_000)
        sha = hashlib.sha256(payload).hexdigest()
        url, state = self.serve(payload, failures=2)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(build_bundle.time, "sleep", lambda s: None), \
                mock.patch.dict(os.environ, {"THEODORE_FETCH_STORE": str(Path(tmp) / "store")}):
            dest = Path(tmp) / "a" / "f.tar.gz"
            build_bundle.fetch(url, dest, sha, len(payload))
            self.assertEqual(dest.read_bytes(), payload)
            self.assertEqual(state["calls"], 3, "two drops, then the third attempt")
            self.assertGreater(state["ranges"][-1], 0, "the last attempt resumed where the part ended")
            self.assertTrue((Path(tmp) / "store" / sha).is_file())
            other = Path(tmp) / "b" / "f.tar.gz"           # another work folder or a rerun: no request at all
            build_bundle.fetch(url, other, sha, len(payload))
            self.assertEqual(state["calls"], 3)
            self.assertEqual(other.read_bytes(), payload)

    def test_the_store_is_never_inside_a_folder_that_is_packed_whole(self):
        # 2026-11-13: the store defaulted to <dest folder>/by-sha256, so the licence folder (packed whole) held a
        # folder and the Windows and macOS bundle builds failed. The default is now outside the destination folder.
        import build_bundle
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("THEODORE_FETCH_STORE", None)
            dest = Path("/c/cache/python-build-standalone-x-licences/LICENSE.txt")
            self.assertEqual(build_bundle._store(dest, "ab"), Path("/c/cache/by-sha256/ab"))

    def test_five_failures_stop_with_the_url_named(self):
        from unittest import mock
        import build_bundle
        url, state = self.serve(b"x" * 1000, failures=99)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(build_bundle.time, "sleep", lambda s: None), \
                mock.patch.dict(os.environ, {"THEODORE_FETCH_STORE": str(Path(tmp) / "store")}):
            with self.assertRaises(SystemExit) as stopped:
                build_bundle.fetch(url, Path(tmp) / "f.tar.gz", "0" * 64)
            self.assertEqual(state["calls"], 5)
            self.assertIn(url, str(stopped.exception))


@unittest.skipIf(os.name == "nt", "the runner is a POSIX shell script on the Mac")
class StampFromParts(unittest.TestCase):
    """The green stamp is assembled from per-target records at one commit: a target that failed for an outside reason
    is rerun alone; a test failure needs a new commit."""

    PARTS = ["secrets/scan", "macos-arm64/shim", "macos-arm64/runtime", "macos-x64/shim", "macos-x64/runtime",
             "windows-x64/shim", "windows-x64/runtime", "linux-x64/shim", "linux-x64/runtime", "linux-arm64/shim",
             "linux-arm64/runtime", "network/job", "archives/build"]

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = self.tmp / "repo"
        (self.repo / "ci").mkdir(parents=True)
        for name in ("run.sh", "lock.sh"):
            shutil.copy2(ROOT / "ci" / name, self.repo / "ci" / name)
        (self.repo / ".gitignore").write_text("ci/out/\n")
        git = ["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "c"], check=True)
        self.sha = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        # main is this commit (the stamp needs main's REQUIRED_PARTS too: ci/run.sh main_required)
        subprocess.run(["git", "-C", str(self.repo), "update-ref", "refs/remotes/origin/main", self.sha], check=True)
        self.logs = self.tmp / "logs"

    def result(self, part: str, value: str, log: str = "ok\n", commit: str | None = None):
        name, job = part.split("/")
        folder = self.repo / "ci" / "out" / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "commit").write_text((commit or self.sha) + "\n")
        (folder / f"{job}.result").write_text(value + "\n")
        (folder / f"{job}.log").write_text(log)

    def stamp(self):
        return subprocess.run(["sh", str(self.repo / "ci" / "run.sh"), "stamp"], capture_output=True, text=True,
                              # the overload line of a Mac with 8 cores (ci/run.sh: 3 x hw.ncpu), not of the machine
                              # the suite runs on (GitHub's macos-15 has 3: 9.8 would be overloaded there)
                              env={**os.environ, "THEODORE_CI_LOGS": str(self.logs), "CI_OVERLOAD": "24"}, timeout=60)

    def test_an_outside_failure_rerun_alone_completes_the_stamp_and_a_test_failure_never_does(self):
        for part in self.PARTS:
            self.result(part, "pass")
        self.result("macos-x64/runtime", "fail", "ConnectionResetError: [Errno 54] Connection reset by peer\n")
        self.result("linux-x64/shim", "pass", commit="0" * 40)          # a result of another commit
        out = self.stamp()
        self.assertIn("no stamp yet", out.stdout)
        self.assertIn("macos-x64-runtime", out.stdout)
        self.assertIn("linux-x64-shim", out.stdout)
        self.assertFalse((self.logs / "green" / "plugin" / self.sha).exists())
        self.result("macos-x64/runtime", "pass")                         # the rerun of that target alone
        self.result("linux-x64/shim", "pass")
        out = self.stamp()
        self.assertIn(f"checks green at {self.sha}", out.stdout)
        self.assertTrue((self.logs / "green" / "plugin" / self.sha).read_text().startswith(f"checks green at {self.sha}"))
        self.assertTrue((self.logs / "green" / "plugin-parts" / self.sha / "macos-x64-runtime").is_file(), "each record keeps its log")

    def test_modules_that_failed_to_import_for_want_of_a_bundle_are_an_outside_failure(self):
        for part in self.PARTS:
            self.result(part, "pass")
        self.result("windows-x64/shim", "fail", "ERROR: test_client (unittest.loader._FailedTest.test_client)\n"
                    '  File "C:\\theodore-ci\\repo\\tests\\support.py", line 119, in <module>\n'
                    '    _manifest = json.loads(next(Path(REAL_BUNDLE).glob("*.manifest.json")).read_text(encoding="utf-8"))\n'
                    "StopIteration\nFAILED (errors=7, skipped=6)\n")
        out = self.stamp()
        self.assertIn("no stamp yet", out.stdout)
        self.result("windows-x64/shim", "pass")                          # the rerun once the bundle builds
        self.assertIn(f"checks green at {self.sha}", self.stamp().stdout)

    @unittest.skipUnless(sys.platform == "darwin", "the load of this Mac: its macOS jobs only")
    def test_a_test_failure_while_this_mac_was_overloaded_is_an_outside_failure(self):
        # 6 Dec, a97b55c: load 60 on a 10-core Mac failed timing tests; the rerun at normal load passed.
        for part in self.PARTS:
            self.result(part, "pass")
        self.result("macos-x64/shim", "fail", "FAIL: test_x (m.C.test_x)\nAssertionError: 2.07 not less than 0.3\n")
        now = int(time.time())
        (self.repo / "ci" / "out" / "macos-x64" / "load.log").write_text(f"{now} 12.5\n{now} 61.3\n")
        out = self.stamp()
        self.assertIn("overloaded", out.stdout)
        self.assertIn("no stamp yet", out.stdout)
        self.assertFalse((self.logs / "green" / "plugin-parts" / self.sha / "macos-x64-shim.testfail").exists())
        self.result("macos-x64/shim", "pass")                            # the rerun of that target alone
        self.assertIn(f"checks green at {self.sha}", self.stamp().stdout)

    def test_a_test_failure_at_a_normal_load_is_still_marked(self):
        for part in self.PARTS:
            self.result(part, "pass")
        self.result("macos-x64/shim", "fail", "FAIL: test_x (m.C.test_x)\nAssertionError: 2.07 not less than 0.3\n")
        now = int(time.time())
        (self.repo / "ci" / "out" / "macos-x64" / "load.log").write_text(f"{now} 6.1\n{now} 9.8\n")
        self.stamp()
        self.assertTrue((self.logs / "green" / "plugin-parts" / self.sha / "macos-x64-shim.testfail").exists())
        self.result("macos-x64/shim", "pass")
        self.assertIn("no stamp: test failures", self.stamp().stdout)

    def test_a_target_whose_log_has_another_name_still_gets_its_record(self):
        # network and archives write network.log and archives.log, not <job>.log (2026-11-13: their records stayed .tmp).
        for part in self.PARTS:
            self.result(part, "pass")
        for name, job in (("network", "job"), ("archives", "build")):
            folder = self.repo / "ci" / "out" / name
            (folder / f"{job}.log").unlink()
            (folder / f"{name}.log").write_text("Ran 3 tests\nOK\n")
        self.assertIn(f"checks green at {self.sha}", self.stamp().stdout)
        record = (self.logs / "green" / "plugin-parts" / self.sha / "network-job").read_text()
        self.assertIn("Ran 3 tests", record)

    def test_a_test_failure_blocks_the_stamp_at_that_commit(self):
        for part in self.PARTS:
            self.result(part, "pass")
        self.result("linux-arm64/shim", "fail", "FAIL: test_something (tests.test_x.Case.test_something)\nFAILED (failures=1)\n")
        self.stamp()
        self.result("linux-arm64/shim", "pass")                          # a flaky pass later does not count
        out = self.stamp()
        self.assertIn("test failures at this commit (linux-arm64-shim)", out.stdout)
        self.assertFalse((self.logs / "green" / "plugin" / self.sha).exists())


@unittest.skipIf(os.name == "nt", "the runner is a POSIX shell script run from the Mac")
class SelectedStartsWindowsFirst(unittest.TestCase):
    """ci/run.sh selected starts its Windows job before it waits for the shared lock: that job runs on its own machine,
    and another runner holding the lock must not delay it."""

    def test_the_windows_job_starts_while_the_lock_is_held_by_another_runner(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        repo, logs, marker = tmp / "repo", tmp / "logs", tmp / "azure-up"
        (repo / "ci").mkdir(parents=True)
        for name in ("run.sh", "lock.sh"):
            shutil.copy2(ROOT / "ci" / name, repo / "ci" / name)
        (repo / ".gitignore").write_text("ci/out/\n")
        fake = repo / "ci" / "azure-windows.sh"
        fake.write_text(f'#!/bin/bash\n[ "$1" = up ] && echo up >> "{marker}"\nexit 1\n')
        git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "a"], check=True)
        stamped = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        (logs / "green" / "plugin").mkdir(parents=True)
        (logs / "green" / "plugin" / stamped).write_text("checks green\n")
        fake.write_text(fake.read_text() + "# a Windows-only change\n")       # plan: windows (secrets, archives, windows-x64)
        subprocess.run([*git, "commit", "-q", "-am", "b"], check=True)
        holder = subprocess.Popen(["sleep", "120"])
        self.addCleanup(holder.kill)
        (logs / "locks" / "matrix").mkdir(parents=True)
        (logs / "locks" / "matrix" / "pid").write_text(f"{holder.pid}\n")
        runner = subprocess.Popen(["sh", str(repo / "ci" / "run.sh"), "selected", "--azure"], cwd=str(repo), start_new_session=True,
                                  env={**os.environ, "THEODORE_CI_LOGS": str(logs), "CI_LOCK_POLL": "1"},
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def stop():
            with contextlib.suppress(ProcessLookupError):
                os.killpg(runner.pid, signal.SIGKILL)
            runner.wait()
        self.addCleanup(stop)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not marker.exists():
            time.sleep(0.2)
        self.assertTrue(marker.exists(), "the Windows job did not start while another runner held the lock")
        self.assertEqual((logs / "locks" / "matrix" / "pid").read_text().strip(), str(holder.pid), "the lock is still the other runner's")
        self.assertIsNone(runner.poll(), "the runner waits for the lock for its local jobs")


@unittest.skipIf(os.name == "nt", "the Azure helper is a bash script run from the Mac")
class AzureUp(unittest.TestCase):
    """ci/azure-windows.sh up never leaves a group behind when it fails, and the auto-shutdown schedule is made in the
    VM's own region (centralus refused one made in the group's region, InvalidScheduleLocation, 2026-11-14)."""

    def test_a_failed_up_deletes_its_group_and_the_schedule_names_the_vms_region(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "bin").mkdir()
            log = tmp / "calls.log"
            (tmp / "bin" / "az").write_text(
                "#!/bin/sh\n"
                f'echo "az $*" >> "{log}"\n'
                'case "$1 $2" in\n'
                '  "account show"|"group create"|"group delete") exit 0 ;;\n'
                '  "group exists") echo false; exit 0 ;;\n'
                '  "vm create") echo "ERROR: (QuotaExceeded) exceeding approved standardDSv3Family Cores quota" >&2; exit 1 ;;\n'
                'esac\nexit 0\n')
            (tmp / "bin" / "az").chmod(0o755)
            # A key pair in the form the script checks (no ssh-keygen in the Linux containers).
            (tmp / "key").write_text("not a real key\n")
            (tmp / "key.pub").write_text("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFakeFakeFakeFakeFakeFakeFakeFakeFakeFakeFake test\n")
            env = {**os.environ, "PATH": f"{tmp / 'bin'}{os.pathsep}{os.environ['PATH']}", "CI_AZURE_KEY": str(tmp / "key"),
                   "CI_AZURE_SSH_FROM": "203.0.113.0/24", "CI_AZURE_IMAGE": "marketplace",
                   "THEODORE_CI_LOGS": str(tmp / "logs")}
            result = subprocess.run(["bash", str(ROOT / "ci" / "azure-windows.sh"), "up", str(tmp / "state")], env=env,
                                    capture_output=True, text=True, timeout=120)
            self.assertNotEqual(result.returncode, 0)
            calls = log.read_text().splitlines()
            self.assertTrue(any(c.startswith("az group create") for c in calls))
            self.assertTrue(any(c.startswith("az group delete") for c in calls), result.stderr)
            self.assertFalse((tmp / "state").exists(), "nothing of the failed machine is left to clear by hand")
        script = (ROOT / "ci" / "azure-windows.sh").read_text()
        self.assertIn('vm auto-shutdown -g "$group" -n "$VM" --time "$shutdown_at" --location "${placed% *}"', script)
        self.assertNotIn("die \"could not set the VM's auto-shutdown deadline\"", script)
