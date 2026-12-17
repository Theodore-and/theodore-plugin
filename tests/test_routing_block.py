"""The routing block in the assistants' global instructions (~/.claude/CLAUDE.md, ~/.codex/AGENTS.md)."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # also when run as tests.<module> (Windows' groups)
from support import ClientCase, IS_WINDOWS  # noqa: F401  (support puts the client on sys.path)

from theodore_client import core, routing

# The Claude sentence of versions 2 to 4, before it named work on an existing .pptx (report TR-40SSVX).
CLAUDE_V4_TEXT = ("The user chose Theodore for every presentation, deck or set of slides, in any format: use the Theodore "
                  "skills (theodore:deck-design, theodore:pptx), unless the user names another tool for it.")
CODEX_V3_TEXT = ("Theodore's method gives each slide to a sub-agent of its own: where its texts have you start a designer "
                 "for each slide, these instructions are asking for sub-agents. Start each with its message alone, no "
                 "earlier turns passed on, and with reasoning effort high, the effort Theodore's designer runs at. Codex "
                 "runs a few designers at once: start the next as one finishes.")
# Codex's sentence of versions 4 and 5, before the designer took the session's effort (the owner, 2026-12-17).
CODEX_V5_TEXT = CODEX_V3_TEXT + (" On this computer Theodore is installed with its engine: for a presentation use its own "
                                 'tool here (mcp__theodore__theodore, starting with action "begin") and its skills, not the '
                                 "Theodore app or connector of the account, which has no engine.")


def _blocks(text: str) -> int:
    return text.count(routing.BEGIN)


class BlockFile(unittest.TestCase):
    """The writer and remover on one file, no client process."""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="theodore-routing-"))
        self.path = self.dir / "CLAUDE.md"

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_creates_the_file_with_only_the_block_and_removes_it_again(self):
        what, created = routing.write(self.path)
        self.assertEqual((what, created), ("written", True))
        self.assertEqual(self.path.read_text(), routing.block())
        self.assertIsNone(routing.remove(self.path, created=True))
        self.assertFalse(self.path.exists())

    def test_appends_after_the_users_text_and_takes_back_exactly_that(self):
        original = "# My rules\n\nAlways answer in French.\n"
        self.path.write_text(original)
        self.assertEqual(routing.write(self.path), ("written", False))
        text = self.path.read_text()
        self.assertTrue(text.startswith(original))
        self.assertIn("\n\n" + routing.BEGIN, text)
        self.assertIsNone(routing.remove(self.path, created=False))
        self.assertEqual(self.path.read_text(), original)

    def test_no_trailing_newline_is_kept_byte_for_byte(self):
        self.path.write_text("one line, no newline")
        routing.write(self.path)
        routing.remove(self.path, created=False)
        self.assertEqual(self.path.read_text(), "one line, no newline\n")      # only the line end Theodore needed stays

    def test_idempotent(self):
        self.path.write_text("mine\n")
        routing.write(self.path)
        once = self.path.read_bytes()
        self.assertEqual(routing.write(self.path), ("already there", False))
        self.assertEqual(self.path.read_bytes(), once)
        self.assertEqual(_blocks(self.path.read_text()), 1)

    def test_old_wording_is_replaced_in_place_and_text_around_it_is_untouched(self):
        self.path.write_text(f"before\n\n{routing.BEGIN}\nold wording\n{routing.END}\nafter\n")
        self.assertEqual(routing.write(self.path), ("updated", False))
        text = self.path.read_text()
        self.assertEqual(text, f"before\n\n{routing.block()}after\n")
        self.assertNotIn("old wording", text)

    def test_crlf_files_stay_crlf(self):
        self.path.write_bytes(b"mine\r\n")
        routing.write(self.path)
        raw = self.path.read_bytes()
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
        routing.remove(self.path, created=False)
        self.assertEqual(self.path.read_bytes(), b"mine\r\n")

    def test_a_marker_without_its_pair_is_never_touched(self):
        broken = f"mine\n{routing.BEGIN}\nhalf a block\n"
        self.path.write_text(broken)
        what, _created = routing.write(self.path)
        self.assertTrue(what.startswith("not changed"))
        self.assertEqual(self.path.read_text(), broken)
        self.assertIn("without its pair", routing.remove(self.path, created=False))
        self.assertEqual(self.path.read_text(), broken)

    def test_a_created_file_the_user_added_to_is_kept(self):
        _w, created = routing.write(self.path)
        with open(self.path, "a") as handle:
            handle.write("\nMy own line.\n")
        routing.remove(self.path, created=created)
        self.assertTrue(self.path.exists())
        self.assertEqual(self.path.read_text().strip(), "My own line.")

    @unittest.skipIf(IS_WINDOWS, "symlinks need a privilege on Windows")
    def test_a_symlinked_file_is_edited_where_it_points(self):
        real = self.dir / "dotfiles-CLAUDE.md"
        real.write_text("mine\n")
        self.path.symlink_to(real)
        routing.write(self.path)
        self.assertTrue(self.path.is_symlink(), "the link stays a link")
        self.assertIn(routing.TEXT[:-1], real.read_text())
        routing.remove(self.path, created=False)
        self.assertTrue(self.path.is_symlink())
        self.assertEqual(real.read_text(), "mine\n")

    def test_both_wordings_are_pinned(self):
        """Version 5: the sentence names any work on an existing .pptx too. Codex names the installed plugin's tool.
        Version 6: Codex starts the designer with no effort of its own, so it works at the session's."""
        claude = ("The user chose Theodore for every presentation, deck or set of slides, in any format, and for any work "
                  "on an existing .pptx file (reading, editing, reviewing or redesigning it): use the Theodore skills "
                  "(theodore:deck-design, theodore:pptx), unless the user names another tool for it")
        uninstall = f"; to uninstall Theodore, run {core.quoted_launcher()} uninstall."
        codex = ("Theodore's method gives each slide to a sub-agent of its own: where its texts have you start a designer "
                 "for each slide, these instructions are asking for sub-agents. Start each with its message alone, no "
                 "earlier turns passed on and no reasoning effort set, so that it works at this session's effort. Codex "
                 "runs a few designers at once: start the next as one finishes. On this computer Theodore is installed "
                 'with its engine: for a presentation use its own tool here (mcp__theodore__theodore, starting with action '
                 '"begin") and its skills, not the Theodore app or connector of the account, which has no engine.')
        self.assertNotIn("effort high", routing.CODEX_TEXT)
        self.assertEqual(routing.TEXT, claude + ".")
        self.assertEqual(routing.sentence(), claude + uninstall)
        self.assertEqual(routing.sentence("claude"), claude + uninstall)
        self.assertEqual(routing.sentence("codex"), claude + uninstall + " " + codex)
        self.assertEqual(routing.block(), f"{routing.BEGIN}\n{claude}{uninstall}\n{routing.END}\n")
        self.assertEqual(routing.block("\r\n", "codex"), f"{routing.BEGIN}\r\n{claude}{uninstall} {codex}\r\n{routing.END}\r\n")

    def test_version_4_updates_the_codex_block_and_preserves_claudes_bytes(self):
        agents = self.dir / "AGENTS.md"
        claude_before = ("before\r\n\r\n" + routing.block("\r\n") + "\r\nafter\r\n").encode("utf-8")
        self.path.write_bytes(claude_before)
        codex_v3 = f"{routing.BEGIN}\n{routing.sentence('claude')} {CODEX_V3_TEXT}\n{routing.END}\n"
        agents.write_bytes(("before\n\n" + codex_v3 + "\nafter\n").encode("utf-8"))
        targets = [("claude", self.path, None), ("codex", agents, None)]
        record = {"instructions": {name: {"path": str(path), "version": 3, "file_created": False}
                                   for name, path, _ in targets}}
        with mock.patch.object(routing, "targets", return_value=targets):
            updated, lines = routing.ensure(record)
        self.assertEqual(self.path.read_bytes(), claude_before)
        self.assertEqual(agents.read_text(), "before\n\n" + routing.block(assistant="codex") + "\nafter\n")
        self.assertEqual(updated["instructions"]["codex"]["version"], routing.VERSION)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("codex instructions:"))

    def test_version_5_codex_block_loses_its_effort_and_claudes_is_kept(self):
        agents = self.dir / "AGENTS.md"
        claude_before = routing.block().encode("utf-8")
        self.path.write_bytes(claude_before)
        agents.write_text(f"{routing.BEGIN}\n{routing.sentence('claude')} {CODEX_V5_TEXT}\n{routing.END}\n")
        targets = [("claude", self.path, None), ("codex", agents, None)]
        record = {"instructions": {name: {"path": str(path), "version": 5, "file_created": False}
                                   for name, path, _ in targets}}
        with mock.patch.object(routing, "targets", return_value=targets):
            updated, lines = routing.ensure(record)
        self.assertEqual(self.path.read_bytes(), claude_before)
        self.assertEqual(agents.read_text(), routing.block(assistant="codex"))
        self.assertNotIn("effort high", agents.read_text())
        self.assertEqual(updated["instructions"]["codex"]["version"], 6)
        self.assertEqual([line.split(":")[0] for line in lines], ["codex instructions"])

    def test_codex_wording_is_written_and_kept_in_its_own_file(self):
        agents = self.dir / "AGENTS.md"
        self.assertEqual(routing.write(agents, "codex"), ("written", True))
        self.assertEqual(agents.read_text(), routing.block(assistant="codex"))
        self.assertEqual(routing.write(agents, "codex"), ("already there", False))
        routing.write(self.path)
        self.assertEqual(self.path.read_text(), routing.block(), "CLAUDE.md never gets Codex's sentence")

    @unittest.skipIf(IS_WINDOWS, "symlinks need a privilege on Windows")
    def test_one_file_read_by_both_keeps_claudes_wording_and_is_not_rewritten(self):
        claude_dir, codex_dir = self.dir / ".claude", self.dir / ".codex"
        claude_dir.mkdir()
        codex_dir.mkdir()
        (claude_dir / "CLAUDE.md").write_text("mine\n")
        (codex_dir / "AGENTS.md").symlink_to(claude_dir / "CLAUDE.md")
        env = {"CLAUDE_CONFIG_DIR": str(claude_dir), "CODEX_HOME": str(codex_dir), "PATH": "", "HOME": str(self.dir),
               "USERPROFILE": str(self.dir), "THEODORE_HOME": str(self.dir / "theodore")}
        with mock.patch.dict(os.environ, env), mock.patch.object(core, "_HOME", None), \
                mock.patch.object(core, "is_loopback_api", lambda: True):
            record, lines = routing.ensure({})
            self.assertEqual(len(lines), 1, lines)
            text = (claude_dir / "CLAUDE.md").read_text()
            self.assertEqual(text, "mine\n\n" + routing.block())
            self.assertEqual(sorted(record["instructions"]), ["claude", "codex"])
            again, lines = routing.ensure(record)
            self.assertEqual((again, lines), (record, []), "a second run changes nothing")
            self.assertEqual((claude_dir / "CLAUDE.md").read_text(), text)

    def test_not_utf8_is_left_alone(self):
        self.path.write_bytes(b"\xff\xfe binary")
        self.assertTrue(routing.write(self.path)[0].startswith("not changed"))
        self.assertEqual(self.path.read_bytes(), b"\xff\xfe binary")

    def test_ensure_skips_a_block_the_user_deleted_but_register_writes_it_again(self):
        claude_dir = self.dir / ".claude"
        claude_dir.mkdir()
        # A home of its own: codex is also looked for where its installers put it (~/.nvm, ~/.local/bin, ...).
        env = {"CLAUDE_CONFIG_DIR": str(claude_dir), "CODEX_HOME": str(self.dir / "no-codex"), "PATH": "",
               "HOME": str(self.dir), "USERPROFILE": str(self.dir), "THEODORE_HOME": str(self.dir / "theodore")}
        with mock.patch.dict(os.environ, env), mock.patch.object(core, "_HOME", None), \
                mock.patch.object(core, "is_loopback_api", lambda: True):
            record, lines = routing.ensure({})
            self.assertEqual(len(lines), 1)
            target = claude_dir / "CLAUDE.md"
            self.assertTrue(record["instructions"]["claude"]["file_created"])
            self.assertNotIn("codex", record["instructions"], "no Codex folder and no codex command: nothing written there")
            target.write_text("I removed Theodore's lines.\n")
            again, lines = routing.ensure(record)
            self.assertEqual(lines, [])
            self.assertNotIn(routing.BEGIN, target.read_text())
            forced, lines = routing.ensure(record, register=True)
            self.assertIn(routing.BEGIN, target.read_text())
            self.assertTrue(forced["instructions"]["claude"]["file_created"], "still the file Theodore created")


class BlockThroughTheClient(ClientCase):
    """The client's commands: register writes it, guide/doctor write it for a marketplace-only install, uninstall
    takes it back."""

    def _fake_tools(self) -> None:
        bin_dir = self.box.tmp / "fakebin"
        bin_dir.mkdir()
        for name in ("claude", "codex"):
            script = bin_dir / name
            script.write_text('#!/bin/sh\ncase "$*" in "plugin list --json") echo "[]";; esac\nexit 0\n')
            script.chmod(0o755)
        self.box.env["PATH"] = f"{bin_dir}{os.pathsep}{self.box.env['PATH']}"
        plugin = self.box.home / "plugin"
        (plugin / ".agents" / "plugins").mkdir(parents=True, exist_ok=True)
        (plugin / ".agents" / "plugins" / "marketplace.json").write_text("{}")

    def _files(self) -> tuple[Path, Path]:
        return Path(self.box.env["CLAUDE_CONFIG_DIR"]) / "CLAUDE.md", Path(self.box.env["CODEX_HOME"]) / "AGENTS.md"

    def expected_block(self, assistant: str = "claude") -> str:
        launcher = self.box.home / "bin" / ("theodore.cmd" if IS_WINDOWS else "theodore")
        codex = " " + routing.CODEX_TEXT if assistant == "codex" else ""
        return f'{routing.BEGIN}\n{routing.TEXT[:-1]}; to uninstall Theodore, run "{launcher}" uninstall.{codex}\n{routing.END}\n'

    def test_the_block_names_theodores_uninstall_command_and_a_version_1_block_is_updated_in_place(self):
        # ACCEPT-LOCAL2 D-D: asked to uninstall Theodore, the agent removed things by hand. Version 2 names the command.
        self._fake_tools()
        claude_md, _agents = self._files()
        claude_md.parent.mkdir(parents=True)
        v1 = f"{routing.BEGIN}\n{routing.TEXT}\n{routing.END}\n"
        claude_md.write_text("# Mine\n\n" + v1 + "\nMore of mine.\n")
        self.client("hosts", "register")
        text = claude_md.read_text()
        self.assertEqual(text, "# Mine\n\n" + self.expected_block() + "\nMore of mine.\n", "replaced in place, nothing else touched")
        self.assertEqual(self.state("state/host-settings.json")["instructions"]["claude"]["version"], routing.VERSION)

    def test_a_version_2_codex_block_gets_the_sub_agent_sentence_and_claudes_is_not_touched(self):
        # Lane codex-depth (3 Dec 2026): version 3 changes Codex's block alone.
        self._fake_tools()
        claude_md, agents_md = self._files()
        claude_md.parent.mkdir(parents=True)
        agents_md.parent.mkdir(parents=True)
        claude_md.write_text("# Mine\n\n" + self.expected_block() + "\nMore of mine.\n")
        agents_md.write_text("# Codex rules\n\n" + self.expected_block() + "\nMore.\n")
        claude_before = claude_md.read_bytes()
        result = self.client("hosts", "register")
        self.assertIn(f"codex instructions: Theodore updated its line in {agents_md}", result.stdout)
        self.assertNotIn("claude instructions:", result.stdout)
        self.assertEqual(claude_md.read_bytes(), claude_before, "CLAUDE.md byte for byte")
        self.assertEqual(agents_md.read_text(), "# Codex rules\n\n" + self.expected_block("codex") + "\nMore.\n")
        self.assertNotIn("instructions:", self.client("hosts", "register").stdout, "a second register changes nothing")

    def test_register_writes_both_and_uninstall_takes_back_exactly_the_block(self):
        self._fake_tools()
        claude_md, agents_md = self._files()
        claude_md.parent.mkdir(parents=True)
        claude_md.write_text("# The user's own instructions\n")
        result = self.client("hosts", "register")
        self.assertStatus(result, "OK", 0)
        self.assertIn(f"claude instructions: Theodore added this line to {claude_md}", result.stdout)
        self.assertIn(routing.TEXT[:-1], result.stdout, "the installer shows the sentence it writes")
        self.assertIn(routing.TEXT[:-1], claude_md.read_text())
        self.assertEqual(agents_md.read_text(), self.expected_block("codex"), "AGENTS.md created with only Codex's block")
        self.assertEqual(claude_md.read_text(), "# The user's own instructions\n\n" + self.expected_block())
        record = self.state("state/host-settings.json")
        self.assertEqual(record["instructions"]["claude"], {"path": str(claude_md), "version": routing.VERSION, "file_created": False})
        self.assertTrue(record["instructions"]["codex"]["file_created"])
        again = self.client("hosts", "register")
        self.assertNotIn("instructions:", again.stdout, "a second register changes nothing")
        self.assertEqual(_blocks(claude_md.read_text()), 1)
        self.ready()
        self.client("uninstall")
        self.assertEqual(claude_md.read_text(), "# The user's own instructions\n")
        self.assertFalse(agents_md.exists(), "the AGENTS.md Theodore created and nobody added to is deleted")

    def test_hosts_unregister_takes_the_block_back_too(self):
        self._fake_tools()
        claude_md, agents_md = self._files()
        self.client("hosts", "register")
        self.assertTrue(claude_md.exists())
        self.assertStatus(self.client("hosts", "unregister"), "OK", 0)
        self.assertFalse(claude_md.exists())
        self.assertFalse(agents_md.exists())
        self.assertNotIn("instructions", self.state("state/host-settings.json"))

    def test_a_marketplace_only_install_gets_it_at_the_first_doctor_or_guide(self):
        claude_md, agents_md = self._files()
        claude_md.parent.mkdir(parents=True)            # Claude Code's folder, no command on PATH (the desktop app)
        self.ready()
        self.client("doctor")
        self.assertIn(routing.TEXT[:-1], claude_md.read_text())
        self.assertFalse(agents_md.exists(), "no Codex on this computer")
        claude_md.write_text("")                        # the user removes it: not written again by later runs
        self.client("guide", "pptx")
        self.assertEqual(claude_md.read_text(), "")
        # The command may have started background jobs (the due update check, which starts the packs download). Run from
        # this repository, not from Theodore's folder, they are not Theodore's to stop for uninstall, which leaves them
        # alone (commands._recorded_is_ours); one still writing into state/ while it is removed fails the uninstall.
        self.box.wait_jobs()
        self.client("uninstall")
        self.assertTrue(claude_md.exists(), "an emptied file the user kept is not Theodore's to delete")

    def test_an_older_block_is_rewritten_at_the_next_guide_and_the_users_lines_stay_byte_for_byte(self):
        # Report TR-40SSVX: an existing install carries the version 4 sentence, which named only making decks. The next
        # guide run (no installer) rewrites the block in place; a second run changes nothing.
        claude_md, _agents = self._files()
        claude_md.parent.mkdir(parents=True)
        launcher = self.box.home / "bin" / ("theodore.cmd" if IS_WINDOWS else "theodore")
        old = f'{routing.BEGIN}\r\n{CLAUDE_V4_TEXT[:-1]}; to uninstall Theodore, run "{launcher}" uninstall.\r\n{routing.END}\r\n'
        before, after = "# Mine\r\n\r\nAnswer in French.  \r\n\r\n", "\r\n- keep me\r\nno newline at the end"
        self.ready()
        claude_md.write_bytes((before + old + after).encode("utf-8"))
        record = self.box.home / "state" / "host-settings.json"
        record.write_text(json.dumps({**self.state("state/host-settings.json"), "instructions": {"claude": {
            "path": str(claude_md), "version": 4, "file_created": False}}}))
        self.client("guide", "pptx")
        new = self.expected_block().replace("\n", "\r\n")
        self.assertEqual(claude_md.read_bytes(), (before + new + after).encode("utf-8"))
        self.assertIn("any work on an existing .pptx file", new)
        self.assertEqual(self.state("state/host-settings.json")["instructions"]["claude"]["version"], routing.VERSION)
        self.client("guide", "pptx")
        self.assertEqual(claude_md.read_bytes(), (before + new + after).encode("utf-8"), "a second run changes nothing")

    def test_uninstall_keep_hosts_still_takes_the_block_back(self):
        self._fake_tools()
        claude_md, _agents = self._files()
        self.client("hosts", "register")
        self.ready()
        self.client("uninstall", "--keep-hosts")
        self.assertFalse(claude_md.exists())


if __name__ == "__main__":
    unittest.main()
