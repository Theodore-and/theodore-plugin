"""The shim job's test suite in several processes: what `python -m unittest discover -s tests -v` runs, each test once.

    python ci/par_unittest.py <processes> [--only module ...] [--split module ...] [--part k/n | --part a-b/n]

Every test module under tests/ (test_*.py) is one unit of work (with --only, only the modules named there: the runtime
job's launcher and installer suites, what `python -m unittest -v tests.<module> ...` runs); a module named with --split
is listed test by test and
dealt round-robin into <processes> units of its own (a long module would otherwise be the tail). Units run in a pool of
<processes> processes, longest first by their module's measured time (ci/test-durations.txt: seconds per module, from
the gate's logs; a module not in it by its size, at the table's seconds per byte), each process with its own TMPDIR,
TEMP and TMP (the suites
already point HOME and the Theodore folders into temporary folders: tests/support.py). Theodore's entries in the user's
own home are compared before and after the pool (tests/home_guard.py): a change fails the run. The output of every unit is
printed whole, in a fixed order (by name), after the pool ends, then one line that sums them:

    par_unittest: <n> units, ran <tests> tests in <s> s (wall), failures <f>, errors <e>, skipped <k>: OK|FAILED

Exit 0 only when every unit exited 0 and the units together ran as many tests as discovery lists (none lost, none twice).

--part k/n (1 <= k <= n): the units are dealt into n parts, longest first into the lightest part (by the same times), and
only part k runs: one machine of n (a-b/n: parts a to b, on one machine). Every machine computes the same deal from the
same discovery, so the n parts are every unit once. With --part, a module named with --split is dealt into <processes>
units per part (n times as many), so a part holds a share of it the size of its other units. The count check is then the
part's own: its units ran as many tests as those units hold. The last line names the part and the totals of the whole
discovery ("part k/n: ran <t> of the <d> tests discovered"), so the parts' counts can be summed against it.
With Python 3.12 or later each unit prints its tests' durations (unittest --durations 0), for the table.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# What a unit runs: `python -m unittest -v <names>`, with the tests folder first on the path as discover puts it there
RUNNER = """import os, sys, unittest
mode, names = sys.argv[1], sys.argv[2:]
if mode == "discover":
    sys.path.insert(0, os.path.abspath("tests"))
timed = ["--durations", "0"] if sys.version_info >= (3, 12) else []
unittest.main(module=None, argv=["python -m unittest", "-v", *timed, *names])
"""
DURATIONS = ROOT / "ci" / "test-durations.txt"


def measured() -> dict[str, float]:
    """ci/test-durations.txt: <module> <seconds> a line (the gate's measured time of each whole module)."""
    try:
        lines = DURATIONS.read_text().splitlines()
    except OSError:
        return {}
    out = {}
    for line in lines:
        parts = line.split()
        if len(parts) == 2 and not line.startswith("#"):
            out[parts[0]] = float(parts[1])
    return out


def ids(suite):
    for t in suite:
        if isinstance(t, unittest.TestSuite):
            yield from ids(t)
        else:
            yield t.id()


def main() -> int:
    args = sys.argv[1:]
    procs = max(1, int(args[0])) if args else 4
    lists: dict[str, set[str]] = {"--only": set(), "--split": set()}
    share = None
    cur = None
    rest = iter(args[1:])
    for a in rest:
        if a == "--part":
            ks, n = next(rest).split("/")
            n = int(n)
            lo, _, hi = ks.partition("-")
            lo, hi = int(lo), int(hi or lo)
            if not 1 <= lo <= hi <= n:
                raise SystemExit(f"par_unittest: --part {ks}/{n}: parts must be 1 to n")
            share = (set(range(lo, hi + 1)), n, ks)
            cur = None
        elif a in lists:
            cur = a
        elif cur:
            lists[cur].add(a)
    only, split = lists["--only"], lists["--split"]
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    # The names each way of running gives its tests: `unittest discover -s tests` imports the modules from tests/ as
    # top-level modules (test_client.Class.test); `unittest tests.test_launcher` from the repository (tests.test_launcher.
    # Class.test). A unit runs its names the same way (RUNNER), so every test sees what it sees in the serial run.
    if only:
        prefix, mode = "tests.", "names"
        # each test under the module that was asked for: a test class a module imports by its top-level name
        # (`from test_mcp import McpCase`) has an id without "tests." ("test_mcp.McpCase.test_..."), which names no
        # module of the list
        pairs = [(i, m) for m in sorted(only) for i in ids(unittest.defaultTestLoader.loadTestsFromName(f"tests.{m}"))]
        discovered = [i for i, _ in pairs]
    else:
        prefix, mode = "", "discover"
        discovered = list(ids(unittest.defaultTestLoader.discover("tests")))
    # a module that fails to import shows up as unittest.loader._FailedTest: run the suite itself then, serially
    if any(i.startswith("unittest.loader") for i in discovered):
        print("par_unittest: a module did not import: the suite runs whole, in one process", flush=True)
        whole = [f"tests.{m}" for m in sorted(only)] if only else ["discover", "-s", "tests"]
        return subprocess.call([sys.executable, "-m", "unittest", *whole, "-v"])     # `discover` must come first
    def module_of(test_id: str) -> str:
        return test_id[len(prefix):].split(".")[0]
    owner = [m for _, m in pairs] if only else [module_of(i) for i in discovered]
    modules = sorted(set(owner))
    sizes = {m: (ROOT / "tests" / f"{m}.py").stat().st_size for m in modules}
    times = measured()
    known = [m for m in modules if m in times]
    per_byte = sum(times[m] for m in known) / max(1, sum(sizes[m] for m in known)) if known else 0.0
    # a module's weight: its measured seconds, else its size at the table's seconds per byte (no table: its size)
    weight = {m: times[m] if m in times else (sizes[m] * per_byte if per_byte else float(sizes[m])) for m in modules}
    pieces = procs * (share[1] if share else 1)
    units: list[tuple[str, float, list[str]]] = []
    for m in modules:
        names = [i for i, o in zip(discovered, owner) if o == m]
        if m in split and len(names) > 1:
            for k in range(pieces):
                part = names[k::pieces]
                if part:
                    units.append((f"{m}#{k}", weight[m] * len(part) / len(names), part))
        else:
            units.append((m, weight[m], [f"{prefix}{m}"]))
    order = sorted(units, key=lambda u: (-u[1], u[0]))
    if share:
        ks, n, _ = share
        load, mine = [0.0] * n, []
        for u in order:                      # longest first, each into the lightest part (ties: the lower part)
            best = min(range(n), key=lambda i: (load[i], i))
            load[best] += u[1]
            if best + 1 in ks:
                mine.append(u)
        order = mine
        # what each unit runs: its names, or every test its module's suite holds (a test class a module imports from
        # another is discovered under its own module's name, but runs with the importing module too: counting the ids
        # by module would move those tests between parts)
        def held(name: str, names: list[str]) -> int:
            if names[0] != f"{prefix}{name}":
                return len(names)
            return sum(1 for _ in ids(unittest.defaultTestLoader.loadTestsFromName(names[0])))
        expected = sum(held(name, names) for name, _, names in order)
    else:
        expected = len(discovered)
    out: dict[str, tuple[int, str, float]] = {}
    base = Path(tempfile.mkdtemp(prefix="par-"))
    fixtures = base / "fixtures"

    def run(unit):
        name, _, names = unit
        # a neutral name: a test's own output contains its temporary paths, and one asserts that a word (its module's
        # name, "usage") is absent from it
        tmp = Path(tempfile.mkdtemp(prefix="u", dir=base))
        env = dict(os.environ, TMPDIR=str(tmp), TEMP=str(tmp), TMP=str(tmp), THEODORE_TEST_FIXTURES=str(fixtures))
        t0 = time.monotonic()
        p = subprocess.run([sys.executable, "-c", RUNNER, mode, *names], cwd=ROOT, env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out[name] = (p.returncode, p.stdout.decode("utf-8", "backslashreplace"), time.monotonic() - t0)

    sys.path.insert(0, str(ROOT / "tests"))
    import home_guard                       # the user's own home, around the whole pool (tests/home_guard.py)
    guard = home_guard.Guard()
    t0 = time.monotonic()
    with ThreadPoolExecutor(procs) as pool:
        list(pool.map(run, order))
    wall = time.monotonic() - t0
    written = guard.check()
    ran = fails = errors = skipped = 0
    bad = []
    for name in sorted(out):
        code, text, secs = out[name]
        print(f"===== {name}: exit {code}, {secs:.0f} s", flush=True)
        sys.stdout.write(text)
        m = re.search(r"^Ran (\d+) tests? in", text, re.M)
        ran += int(m.group(1)) if m else 0
        tail = text[text.rfind("\nRan "):] if "\nRan " in text else ""
        for word, var in (("failures", "f"), ("errors", "e"), ("skipped", "s")):
            n = sum(int(x) for x in re.findall(rf"{word}=(\d+)", tail))
            if var == "f":
                fails += n
            elif var == "e":
                errors += n
            else:
                skipped += n
        if code != 0:
            bad.append(name)
    if written:
        print("par_unittest: the suite wrote in the user's own home (a test, a process it started, or another suite run on "
              "this computer at the same time): " + ", ".join(written), flush=True)
        bad.append("home")
    ok = not bad and ran == expected
    if ran != expected:
        print(f"par_unittest: the units ran {ran} tests, {'this part holds' if share else 'discovery lists'} {expected}", flush=True)
    where = f"part {share[2]}/{share[1]}: ran {ran} of the {len(discovered)} tests discovered; " if share else ""
    print(f"par_unittest: {where}{len(out)} units, ran {ran} tests in {wall:.0f} s (wall), failures {fails}, errors {errors}, "
          f"skipped {skipped}: {'OK' if ok else 'FAILED ' + ' '.join(bad)}", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
