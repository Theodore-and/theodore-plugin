"""The update hand-over's successor waits for the engine update before it starts a worker, `theodore --version` prints the
versions, and a Windows shell gets symbols as ASCII (26 Nov: a colleague's machine, mojibake for the warning sign)."""

from __future__ import annotations

import io
import subprocess
from pathlib import Path
import os
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402,F401  (puts the client on sys.path)
from support import CLIENT_DIR  # noqa: E402

from theodore_client import cli, hot, install  # noqa: E402
from theodore_client.service import workers  # noqa: E402


class _Service:
    def __init__(self, handed_over: bool):
        self.handed_over = handed_over

    def log(self, _message):
        pass


class Settle(unittest.TestCase):
    def pool(self, handed_over: bool):
        with mock.patch.object(workers, "pool_sizes", return_value=(1, 2)):
            return workers.Pool(_Service(handed_over))

    def test_a_service_that_was_not_handed_over_does_not_wait(self):
        began = time.monotonic()
        with mock.patch.object(install, "engine_update_pending", return_value=True):
            self.pool(False).settle()
        self.assertLess(time.monotonic() - began, 0.5)

    def test_a_successor_waits_for_the_update_and_for_a_steady_engine(self):
        state = {"engine": "rc.37", "pending": True}
        pool = self.pool(True)
        seen = []

        def flip():
            time.sleep(0.6)
            state["engine"], state["pending"] = "rc.38", False
        import threading
        threading.Thread(target=flip, daemon=True).start()
        with mock.patch.object(workers, "SETTLE_QUIET_S", 0.5), mock.patch.object(workers, "SETTLE_MAX_S", 20.0), \
                mock.patch.object(install, "selected_engine", side_effect=lambda: state["engine"]), \
                mock.patch.object(install, "engine_update_pending", side_effect=lambda: state["pending"]):
            began = time.monotonic()
            pool.settle()
            seen.append(state["engine"])
            took = time.monotonic() - began
        self.assertEqual(seen, ["rc.38"], "it returned only after the engine moved")
        self.assertGreaterEqual(took, 1.0, "the update (0.6 s) and the quiet time (0.5 s)")
        self.assertTrue(pool.settled)

    def test_it_never_waits_longer_than_the_bound(self):
        pool = self.pool(True)
        with mock.patch.object(workers, "SETTLE_MAX_S", 0.6), mock.patch.object(install, "selected_engine", return_value="rc.37"), \
                mock.patch.object(install, "engine_update_pending", return_value=True):
            began = time.monotonic()
            pool.settle()
        self.assertLess(time.monotonic() - began, 3.0)


class Version(unittest.TestCase):
    def test_version_flags_print_the_client_plugin_and_engine(self):
        for flag in ("--version", "-V", "version"):
            out = io.StringIO()
            with mock.patch("theodore_client.commands._snapshot", return_value={
                    "plugin_version": "0.5.2", "launcher_generation": 3, "engine": "1.0.0-rc.38", "runtime_id": "rt"}), \
                    mock.patch.object(sys, "stdout", out), mock.patch("theodore_client.core.check_environment"), \
                    mock.patch.object(cli, "_newest_launcher"):
                code = cli.main([flag])
            self.assertEqual(code, 0, flag)
            text = out.getvalue()
            self.assertIn("theodore client ", text)
            self.assertIn("plugin 0.5.2", text)
            self.assertIn("engine 1.0.0-rc.38", text)


# A deck's text as an agent meets it in `slide show` and pastes it back into `slide set`: typographic quotes, dashes,
# bullets, an ellipsis, a multiplication sign, a no-break space, Arabic, CJK and the symbols the engine's messages use.
DECK_TEXT = ("\u201cq\u201d \u2018s\u2019 en\u2013dash em\u2014dash \u2022 bullet \u2026 \u00d7 nb\u00a0sp "
             "\u0645\u0631\u062d\u0628\u0627 \u4e2d\u6587\u30c6\u30b9\u30c8 \u26a0\ufe0f \u2192 \u2713 \U0001F680")


class Console(unittest.TestCase):
    """0.5.3 and 0.5.4 folded symbols and typographic punctuation to ASCII on Windows in every answer, deck text included
    (lane nhci, 28 Nov): a block pasted back from `slide show` changed. Every host measured on Windows reads UTF-8 as
    written (hot.py), so an answer is its exact UTF-8 bytes on every platform."""

    def test_a_front_writes_the_exact_utf8_bytes_on_windows_too(self):
        for name in ("nt", "posix"):
            with mock.patch.object(hot.os, "name", name):
                self.assertEqual(hot.console_text(DECK_TEXT), DECK_TEXT.encode("utf-8"), name)
        self.assertFalse(hasattr(hot, "fold"), "no fold is left to call")

    def test_the_clients_own_streams_on_windows_write_utf8_and_change_nothing(self):
        raw = io.BytesIO()
        saved = sys.stdout
        wrapper = sys.stdout = io.TextIOWrapper(raw, encoding="cp1252", newline="")      # what a Windows pipe gets by default
        try:
            with mock.patch.object(cli.os, "name", "nt"):
                cli._utf8_streams()             # noqa: SLF001
            sys.stdout.write(DECK_TEXT + "\n")
            sys.stdout.flush()
            written = raw.getvalue()
        finally:
            sys.stdout = saved
        self.assertIs(sys.stdout, saved)
        self.assertEqual(written, (DECK_TEXT + "\n").encode("utf-8"))
        self.assertEqual(wrapper.encoding, "utf-8")

    def test_theodores_own_words_are_ascii(self):
        """What the client says itself needs no host to read UTF-8: no symbol of its own in a message."""
        import ast
        from pathlib import Path
        folder = Path(cli.__file__).parent
        found = []
        for path in folder.rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.JoinedStr):
                    for part in node.values:
                        if isinstance(part, ast.Constant) and isinstance(part.value, str) and not part.value.isascii():
                            found.append(f"{path.name}:{node.lineno}")
        self.assertEqual(found, [], "an f-string message with a character outside ASCII")


def _block(folder: Path) -> Path:
    path = folder / "s001.js"
    path.write_bytes(('deck.slide({ id: "s001" }, (slide) => {\n  slide.addText("' + DECK_TEXT + '", { x: 1, y: 1 });\n});\n')
                     .encode("utf-8"))
    return path


class DeckTextThroughTheOneShotClient(support.ClientCase):
    """A block `slide show` prints, as the agent gets it from the client run on its own: the bytes the engine wrote."""

    def test_the_block_arrives_byte_for_byte(self):
        self.ready()
        path = _block(self.box.tmp)
        done = subprocess.run([sys.executable, "-I", str(CLIENT_DIR), "pptx", "show-file", str(path)], env=self.box.env,
                              capture_output=True, timeout=180, cwd=str(self.box.tmp))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout, path.read_bytes())


import test_service  # noqa: E402  (its ServiceCase: a signed-in home, a stand-in worker, the service)


class DeckTextThroughTheServicesShellRoute(test_service.ServiceCase):
    """The same through the service's shell route (the hot path's front, service/shell.py on the full client's)."""

    def test_the_block_arrives_byte_for_byte(self):
        self.service()
        path = _block(self.box.tmp)
        done = subprocess.run([sys.executable, "-I", "-S", "-X", "importtime", str(CLIENT_DIR / "__main__.py"), "pptx", "show-file",
                               str(path)], env=self.env, capture_output=True, timeout=60, cwd=str(self.box.tmp))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout, path.read_bytes())
        imported = {line.split(b"|")[-1].strip() for line in done.stderr.splitlines() if line.startswith(b"import time:")}
        self.assertIn(b"theodore_client.service.client", imported, "answered by the service")
        self.assertNotIn(b"theodore_client.verbs", imported, "not by an engine of the client's own")


if __name__ == "__main__":
    unittest.main()
