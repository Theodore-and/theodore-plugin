"""The suites never write in the user's own home (8 Dec 2026). A test of the relay started `theodore mcp` with the real
HOME and without CLAUDE_CONFIG_DIR or CODEX_HOME; the server's first start writes Theodore's routing block, and it wrote
it in the developer's own ~/.claude/CLAUDE.md and ~/.codex/AGENTS.md, naming a test box's launcher, deleted minutes
later. On macOS a child started without HOME reaches the same files: Path.home() then reads the account's entry.

What Theodore writes in a home is watched here: the two instructions files, Codex's rules file, the skills Theodore
copies and its short command. A test after which one of them changed fails with an error naming it (unittest's
stopTest), and so does the run when one changed after its last test (stopTestRun); ci/par_unittest.py compares the same
snapshot around its whole pool. Only Theodore's own entries are watched, so an assistant running beside the suite
changing its settings is never a failure; another suite run on the same computer at the same time can be (the error says
so)."""

from __future__ import annotations

import os
import unittest
from pathlib import Path

FILES = (".claude/CLAUDE.md", ".codex/AGENTS.md", ".codex/rules/theodore.rules", ".local/bin/theodore", "bin/theodore")
FOLDERS = (".claude/skills", ".agents/skills", ".claude/agents", ".codex/agents")         # their theodore* entries


REAL_HOME_ENV = "THEODORE_TESTS_REAL_HOME"
TESTS_HOME_PREFIX = "theodore-tests-"


def _a_tests_home(path: Path) -> bool:
    """A home the suite made (tests/support.py): never the user's. ci/par_unittest.py imports support while it discovers
    the units, so they inherit its temporary HOME; watching it failed unrelated tests whenever any unit wrote there."""
    return any(part.startswith(TESTS_HOME_PREFIX) for part in path.parts)


def homes() -> list[Path]:
    """The user's home as this process found it: HOME (USERPROFILE on Windows), and the account's entry, which is where
    Path.home() goes for a child started without HOME."""
    found: list[Path] = []
    # The home this suite was started with, named by the first support import (REAL_HOME_ENV) and inherited by every
    # unit and child: a unit started from a process whose HOME support had already moved still watches the user's own.
    for raw in (os.environ.get(REAL_HOME_ENV), os.environ.get("HOME"), os.environ.get("USERPROFILE")):
        if raw and not _a_tests_home(Path(raw)):
            found.append(Path(raw))
    try:
        import pwd
        found.append(Path(pwd.getpwuid(os.getuid()).pw_dir))
    except (ImportError, KeyError, OSError):
        pass
    unique: dict[str, Path] = {}
    for path in found:
        try:
            unique.setdefault(os.path.realpath(path), path)
        except OSError:
            continue
    return list(unique.values())


def _stat(path: Path):
    try:
        st = os.lstat(path)
    except OSError:
        return None
    return st.st_ino, st.st_size, st.st_mtime_ns


# The suite's homes and guard, made once per process (tests/support.py): support imported both as `support` and as
# `tests.support` ran twice and made two homes; the later one moved HOME, the earlier module kept its own (0.5.35's
# Windows gate, run 48096057955). This module has one name, so what it holds is the process's.
SUITE: dict = {}


def snapshot(roots: list[Path]) -> dict[str, object]:
    seen: dict[str, object] = {}
    for root in roots:
        for rel in FILES:
            seen[str(root / rel)] = _stat(root / rel)
        for rel in FOLDERS:
            folder = root / rel
            try:
                names = sorted(n for n in os.listdir(folder) if n.lower().startswith("theodore"))
            except OSError:
                names = []
            for name in names:
                seen[str(folder / name)] = _stat(folder / name)
            seen[str(folder) + os.sep + "theodore*"] = tuple(names)
    return seen


def changes(before: dict[str, object], after: dict[str, object]) -> list[str]:
    return sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))


class HomeWritten(AssertionError):
    pass


class Guard:
    """Watches `roots` (the user's home, before the tests move HOME) from its creation on."""

    def __init__(self, roots: list[Path] | None = None):
        self.roots = roots if roots is not None else homes()
        self.last = snapshot(self.roots)

    def check(self) -> list[str]:
        now = snapshot(self.roots)
        changed = changes(self.last, now)
        self.last = now
        return changed

    def install(self) -> None:
        """Every unittest result in this process reports a change in the watched home as an error of the test that just
        ended (or of the run, after its last test)."""
        guard = self
        stop_test, stop_run = unittest.TestResult.stopTest, unittest.TestResult.stopTestRun
        if getattr(stop_test, "_home_guard", False):
            return

        def report(result, test, changed):
            try:
                raise HomeWritten("the suite wrote in the user's own home (a test, a process it started, or another "
                                  "suite run on this computer at the same time): " + ", ".join(changed))
            except HomeWritten:
                import sys
                result.addError(test, sys.exc_info())

        def stopTest(result, test):
            changed = guard.check()
            if changed:
                report(result, test, changed)
            stop_test(result, test)

        def stopTestRun(result):
            changed = guard.check()
            if changed:
                report(result, unittest.FunctionTestCase(lambda: None, description="the user's home after the run"), changed)
            stop_run(result)

        stopTest._home_guard = True         # type: ignore[attr-defined]
        unittest.TestResult.stopTest, unittest.TestResult.stopTestRun = stopTest, stopTestRun
