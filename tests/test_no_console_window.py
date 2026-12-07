"""Every child the client starts says how its console is handled (0.5.27: a background plugin update started `codex`
children without CREATE_NO_WINDOW and each opened a Windows Terminal window)."""
from __future__ import annotations

import ast
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402,F401  (puts the client on sys.path)

ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / "client" / "theodore_client"
STARTS = {"run", "Popen", "call", "check_output", "check_call"}


def unflagged() -> list[str]:
    found = []
    for path in sorted(CLIENT.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "subprocess"
                    and node.func.attr in STARTS):
                continue
            names = {k.arg for k in node.keywords}
            if "creationflags" not in names and None not in names:   # None: **kwargs, whose builder sets the flags
                found.append(f"{path.relative_to(ROOT)}:{node.lineno}")
        text = path.read_text(encoding="utf-8")
        for banned in ("os.system(", "os.spawn", "os.popen(", "asyncio.create_subprocess"):
            if banned in text:
                found.append(f"{path.relative_to(ROOT)}: {banned}")
    return found


class EveryChildIsWindowless(unittest.TestCase):
    def test_every_subprocess_call_sets_creationflags(self):
        self.assertEqual(unflagged(), [], "a child started without creationflags opens a console window on Windows "
                                          "when the caller has no console (a background job): pass core.NO_WINDOW, "
                                          "or core.passthrough_flags() for output that goes to a person's terminal")

    def test_codex_app_server_is_windowless(self):
        text = (CLIENT / "host_commands.py").read_text(encoding="utf-8")
        start = text.index('subprocess.Popen([codex, "app-server"]')
        self.assertIn("creationflags=core.NO_WINDOW", text[start:start + 200])


class Flags(unittest.TestCase):
    def test_no_window_is_zero_off_windows(self):
        from theodore_client import core
        self.assertEqual(core.NO_WINDOW, 0x08000000 if os.name == "nt" else 0)

    @unittest.skipUnless(os.name == "nt", "Windows consoles")
    def test_passthrough_shares_a_console_and_hides_without_one(self):
        from theodore_client import core
        with mock.patch("ctypes.windll.kernel32.GetConsoleCP", return_value=437):
            self.assertEqual(core.passthrough_flags(), 0)
        with mock.patch("ctypes.windll.kernel32.GetConsoleCP", return_value=0):
            self.assertEqual(core.passthrough_flags(), 0x08000000)

    @unittest.skipIf(os.name == "nt", "POSIX")
    def test_passthrough_is_zero_off_windows(self):
        from theodore_client import core
        self.assertEqual(core.passthrough_flags(), 0)


if __name__ == "__main__":
    unittest.main()
