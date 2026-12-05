"""A reader that stops reading (`theodore guide pptx | head`) is not Theodore's fault: no report, no traceback.

Staging reports TR-2E97JM and TR-0S87EF (22 and 24 Nov): `guide` answered THEODORE INTERNAL with
`BrokenPipeError: [Errno 32] Broken pipe` and filed an automatic report, because the reader of its standard output had
closed it. The command's output had nowhere to go; nothing in Theodore failed.
"""
from __future__ import annotations

import os
import select
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # also when run as tests.<module>
from support import CLIENT_DIR, ClientCase  # noqa: E402
from test_service import ServiceCase  # noqa: E402


class ClosedOutputThroughTheService(ServiceCase):
    """The same through the running service, on both of its fronts: the full client's (service/shell.py, a folder the
    client has not recorded yet) and the short command's hot path (hot.py). The call goes on to its end and its exit
    code is the command's; a write that fails on the reader thread is never read as a lost service (which sent the call
    again)."""

    def into_closed_pipe(self, *args: str) -> tuple[int, str]:
        command = [sys.executable, "-I", "-S", "-X", "importtime", str(CLIENT_DIR / "__main__.py"), *args]
        # Import timings can fill a pipe before the command writes any stdout.
        with tempfile.TemporaryFile() as timings, subprocess.Popen(
            command, env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=timings, cwd=str(self.box.tmp),
        ) as proc:
            if not select.select([proc.stdout], [], [], 60)[0]:
                proc.kill()
                self.fail("the command did not write to stdout")
            proc.stdout.read1(64)
            proc.stdout.close()
            try:
                proc.wait(timeout=60)
            except subprocess.TimeoutExpired:
                proc.kill()
                self.fail("the command never ended once its reader had gone")
            timings.seek(0)
            return proc.returncode, timings.read().decode("utf-8", "replace")

    def test_both_fronts_end_with_the_commands_code_and_say_nothing_more(self):
        self.service()
        big = self.box.tmp / "big.txt"
        big.write_text("A line of a long block.\n" * 60000)            # far more than a pipe holds
        for front in ("the full client's front", "the hot path"):
            with self.subTest(front):
                code, err = self.into_closed_pipe("pptx", "show-file", str(big))
                imported = {line.split("|")[-1].strip() for line in err.splitlines() if line.startswith("import time:")}
                self.assertEqual("theodore_client.cli" in imported, front == "the full client's front", front)
                said = "\n".join(line for line in err.splitlines() if not line.startswith("import time:"))
                self.assertNotIn("Traceback", said)
                self.assertNotIn("BrokenPipeError", said)
                self.assertEqual(code, 0, said[-2000:])
        log = (self.box.home / "logs" / "service.log").read_text(errors="replace")
        self.assertNotIn("resend", log.lower(), "nothing was sent again")
        self.assertEqual([r for r in self.api.reports if r.get("origin") == "automatic"], [])


class ClosedOutput(ClientCase):
    def guide_into_closed_pipe(self, *args: str) -> tuple[int, str]:
        """Run `guide pptx` with standard output a pipe that is closed after its first bytes, as `| head -c 64` does."""
        command = [sys.executable, "-I", str(CLIENT_DIR), "guide", "pptx", *args]
        proc = subprocess.Popen(command, env=self.box.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, cwd=str(self.box.tmp))
        proc.stdout.read(64)
        proc.stdout.close()
        try:
            _out, err = proc.communicate(timeout=120)
        except subprocess.TimeoutExpired:
            proc.kill()
            raise
        return proc.returncode, err.decode("utf-8", "replace")

    def automatic_reports(self) -> list[dict]:
        return [r for r in self.api.reports if r.get("origin") == "automatic"]

    def test_guide_into_a_closed_pipe_files_nothing_and_prints_no_traceback(self):
        self.ready()
        self.mark_updates_checked()
        self.api.guides["pptx"][""] = "A long manual line.\n" * 20000        # longer than any pipe buffer holds
        code, err = self.guide_into_closed_pipe()
        time.sleep(0.5)                                          # a report would be sent before the process ends
        self.assertEqual(self.automatic_reports(), [], "a closed reader is no fault of Theodore's")
        self.assertNotIn("Traceback", err)
        self.assertNotIn("BrokenPipeError", err)
        self.assertIn(code, (0, 141), err)

    def test_a_reader_that_reads_everything_still_gets_everything(self):
        self.ready()
        self.mark_updates_checked()
        self.api.guides["pptx"][""] = "A long manual line.\n" * 20000
        result = self.client("guide", "pptx")
        self.assertEqual(result.returncode, 0, result.stdout[-400:] + result.stderr)
        self.assertEqual(result.stdout.count("A long manual line."), 20000)
        self.assertEqual(self.automatic_reports(), [])


if __name__ == "__main__":
    unittest.main()
