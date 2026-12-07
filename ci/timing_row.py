"""The report-only timing row (.github/workflows/gate-jobs.yml "timing (report only)"): every test marked
@timing_test (tests/support.py), each held to its bound itself, not to the twice-the-bound of the blocking rows.

    python ci/timing_row.py <records file>

Each failure is one JSON line in <records file> ({"test", "measured", "bound", "unit", "factor"}; a timed test that failed
or errored without a measurement, or a module with timed tests that did not import, gets a line with no measurement), for
the gate's issue job, which opens or comments on one issue per test. Exit 0 when every timed test held its bound; 1
otherwise; 2 when no timed test was found. Never a release's gate: this row is in no REQUIRED_PARTS.
"""
from __future__ import annotations

import json
import os
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"


def tests_of(suite):
    for item in suite:
        if isinstance(item, unittest.TestSuite):
            yield from tests_of(item)
        else:
            yield item


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 64
    records = Path(sys.argv[1]).resolve()
    records.parent.mkdir(parents=True, exist_ok=True)
    records.touch()
    # before tests/support.py is imported: it reads both once
    os.environ["THEODORE_TIMING_ROW"] = "report"
    os.environ["THEODORE_TIMING_RECORD"] = str(records)
    os.chdir(ROOT)
    sys.path.insert(0, str(TESTS))

    def note(test_id: str) -> None:
        with records.open("a", encoding="utf-8") as out:
            out.write(json.dumps({"test": test_id, "measured": None, "bound": None, "unit": "s", "factor": 1.0}) + "\n")

    # the modules that hold timed tests, by their text: one that does not import is a failure of this row, not a row
    # with nothing to run
    timed_modules = sorted(p.stem for p in TESTS.glob("test_*.py") if re.search(r"^\s*@timing_test\b", p.read_text(encoding="utf-8"), re.M))
    chosen, broken = unittest.TestSuite(), []
    for test in tests_of(unittest.defaultTestLoader.discover(str(TESTS))):
        if test.id().startswith("unittest.loader"):
            name = test.id().rsplit(".", 1)[-1]
            if name in timed_modules:
                broken.append(name)
            continue
        if getattr(getattr(test, test._testMethodName, None), "timing_test", False):
            chosen.addTest(test)
    for name in broken:
        print(f"timing row: {name} did not import", file=sys.stderr)
        note(f"{name} (did not import)")
    print(f"timing row: {chosen.countTestCases()} timed tests from {', '.join(timed_modules)}", file=sys.stderr)
    if not chosen.countTestCases():
        note("the timing row (no timed test found)")
        return 2
    before = {json.loads(line)["test"] for line in records.read_text(encoding="utf-8").splitlines() if line.strip()}
    result = unittest.TextTestRunner(verbosity=2).run(chosen)
    measured = {json.loads(line)["test"] for line in records.read_text(encoding="utf-8").splitlines() if line.strip()}
    for test, _trace in result.failures + result.errors:
        test_id = getattr(test, "test_case", test).id()        # a subtest's failure is its test's
        if test_id not in measured | before:
            note(test_id)
            measured.add(test_id)
    return 0 if result.wasSuccessful() and not broken else 1


if __name__ == "__main__":
    sys.exit(main())
