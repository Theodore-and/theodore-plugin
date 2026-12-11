#!/usr/bin/env python3
"""The release pipeline's version and stamp (pipeline design A.1). PRs no longer set the version: the pipeline picks
the number after reading every place a number can be taken, stamps it in its own commit ("Release plugin V", trailers
Release-Stamp and Release-Of) and tags it plugin-v<V>.

  next [--published] [--builds FILE ...]     the next free version: 1 + the highest of the repository's version, the
                                             plugin-v* tags and the registered builds (--builds: GET
                                             /api/admin/plugin-builds answers, staging and production), then, with
                                             --published, every number whose archive or client tar is already on either
                                             download host is skipped (an upload never registered). Gaps are allowed.
  stamp --version V [--date D] [--no-pins]   writes V into the client's __init__.py, both plugin.json, both
                                             launcher.json shim_version and the "## Unreleased" heading of CHANGELOG.md
                                             ("## V (D)"), then runs tools/sync_launchers.py for the pins
  neutral-key REV                            the tree of REV with every stamp field replaced by a placeholder (a
                                             temporary index; deterministic): the gate key. Commits that differ only in
                                             stamp fields have the same key
  verify-stamp-only BASE HEAD                exit 0 only when HEAD differs from BASE in stamp fields alone
  verify-release-commits REV [--since TAG]   every release commit (trailer Release-Stamp) on REV's first-parent line
                                             since TAG (TAG's own commit included; without --since, REV and its
                                             restore parent only) has one parent and differs from it in stamp fields
                                             alone, and every restore commit (trailer Roll-Forward-Of) has exactly the
                                             tree of the tag it names. The gate skips the release App's pushes, so
                                             these commits are checked here instead; exit 1 and the reason otherwise
  stamp-edits BASE HEAD                      the PR row "stamp fields": each stamp field whose value differs between BASE
                                             and HEAD (a new "## Unreleased" heading is not one); exit 1 when any does.
                                             --repo DIR (before the command) reads another checkout, so the row can run
                                             the base's copy of this tool against a PR
  shipped-changed --since REV [--head REV]   exit 0 when a shipped file (what the archives and the client tar read, the
                                             install files and the build tools) differs between the two, stamp fields
                                             aside; 1 when nothing shipped changed. Prints the files
  release-of REV                             the Release-Of trailer of REV's commit (empty when none)
  check-source SHA [--main REF]              approved FIX 1: SHA must be reachable from main and be the Release-Of of a
                                             plugin-v* tag; prints that tag, exit 1 otherwise
  last-tag [--before REV]                    the newest plugin-v* tag reachable from REV (default HEAD), by version
  stamp-equivalent PROD STAGING --keys-dir D what production gets is what staging tested: every file of the production
                                             build, with the production hosts and manifest keys turned into staging's,
                                             equals the staging build's byte for byte (archives compared member by member)
  backend-satisfies --required TAG --served TAG   exit 0 when the served backend tag is at least the required one
                                             (backend-YYYYMMDD.N); an untagged or commit-tagged backend never satisfies a
                                             requirement

Only the standard library; network reads (next --published) go to the public download hosts only.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import gzip
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TAG_PREFIX = "plugin-v"
PLACEHOLDER = "@STAMP@"
SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")

INIT = "client/theodore_client/__init__.py"
PLUGIN_JSONS = ("plugins/theodore/plugin.json", "plugins/theodore/.claude-plugin/plugin.json")
LAUNCHERS = ("plugins/theodore/skills/pptx/scripts/launcher.json", "plugins/theodore/skills/deck-design/scripts/launcher.json")
INSTALLERS = ("install/install.sh", "install/install.cmd")
CHANGELOG = "CHANGELOG.md"
STAMP_FILES = (INIT, *PLUGIN_JSONS, *LAUNCHERS, *INSTALLERS, CHANGELOG)

# Every stamp field, as a pattern whose group 1 is kept and group 2 replaced. One list for neutral-key,
# verify-stamp-only and the gate's --neutral check, so they can never disagree.
_V = r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?"
NEUTRAL_RULES: dict[str, list[re.Pattern]] = {
    INIT: [re.compile(r'^(__version__ = ")([^"]*)(")', re.M)],
    **{p: [re.compile(r'^(\s*"version":\s*")([^"]*)(")', re.M)] for p in PLUGIN_JSONS},
    **{p: [re.compile(r'^(\s*"shim_version":\s*")([^"]*)(")', re.M),
           re.compile(r'^(\s*"stage1_client_version":\s*")([^"]*)(")', re.M),
           re.compile(r'^(\s*"stage1_client_url":\s*"[^"]*/client/client-)(' + _V + r')(\.tar")', re.M),
           re.compile(r'^(\s*"stage1_client_sha256":\s*")([0-9a-f]*)(")', re.M),
           re.compile(r'^(\s*"stage1_client_size":\s*)(\d+)(,?)$', re.M)] for p in LAUNCHERS},
    "install/install.sh": [re.compile(r'^(PIN_CLIENT_VERSION=")([^"]*)(")', re.M),
                           re.compile(r'^(PIN_CLIENT="client/client-)(' + _V + r'\.tar [0-9a-f]*)(")', re.M)],
    "install/install.cmd": [re.compile(r'^(set "PIN_CLIENT_VERSION=)([^"]*)(")', re.M),
                            re.compile(r'^(set "PIN_CLIENT=client/client-)(' + _V + r'\.tar [0-9a-f]*)(")', re.M)],
    CHANGELOG: [re.compile(r"^(## )(Unreleased|" + _V + r"(?: \([^)\n]*\))?)([ \t]*)$", re.M)],
}


def neutral_text(path: str, text: str) -> str:
    for rule in NEUTRAL_RULES.get(path, ()):
        text = rule.sub(lambda m: m.group(1) + PLACEHOLDER + m.group(3), text)
    return text


# ------------------------------------------------------------------------------------------------------------ git
def git(*args: str, cwd: Path = ROOT, env: dict | None = None, input: bytes | None = None, check: bool = True) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, env={**os.environ, **(env or {})}, input=input,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if check and done.returncode:
        raise SystemExit(f"git {' '.join(args)}: {done.stderr.decode(errors='replace').strip()}")
    return done.stdout.decode("utf-8", errors="replace").strip()


def git_ok(*args: str, cwd: Path = ROOT) -> bool:
    return subprocess.run(["git", *args], cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


def neutral_key(rev: str, cwd: Path = ROOT) -> str:
    """The tree of rev with every stamp field replaced by the placeholder, built in a temporary index."""
    with tempfile.TemporaryDirectory() as tmp:
        env = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
        git("read-tree", f"{rev}^{{tree}}", cwd=cwd, env=env)
        for path in STAMP_FILES:
            entry = git("ls-tree", rev, "--", path, cwd=cwd)
            if not entry:
                continue
            mode = entry.split()[0]
            blob = subprocess.run(["git", "cat-file", "blob", f"{rev}:{path}"], cwd=cwd, stdout=subprocess.PIPE, check=True).stdout
            neutral = neutral_text(path, blob.decode("utf-8")).encode("utf-8")
            oid = git("hash-object", "-w", "--stdin", cwd=cwd, input=neutral)
            git("update-index", "--cacheinfo", f"{mode},{oid},{path}", cwd=cwd, env=env)
        return git("write-tree", cwd=cwd, env=env)


# ------------------------------------------------------------------------------------------------------- versions
def vkey(version: str) -> tuple[int, int, int] | None:
    m = SEMVER.match(version.strip())
    return (int(m[1]), int(m[2]), int(m[3])) if m else None


def vstr(key: tuple[int, int, int]) -> str:
    return ".".join(map(str, key))


def repo_version(cwd: Path = ROOT) -> str:
    return re.search(r'__version__ = "([^"]+)"', (cwd / INIT).read_text(encoding="utf-8")).group(1)


def tag_versions(cwd: Path = ROOT) -> list[str]:
    return [t[len(TAG_PREFIX):] for t in git("tag", "--list", f"{TAG_PREFIX}*", cwd=cwd).splitlines() if t.strip()]


def build_versions(path: Path) -> list[str]:
    """Versions in a GET /api/admin/plugin-builds answer ({"builds": [...]}, {"items": [...]} or a list)."""
    data = json.loads(path.read_text(encoding="utf-8"))
    rows = data if isinstance(data, list) else (data.get("builds") or data.get("items") or [])
    return [str(r.get("version")) for r in rows if isinstance(r, dict) and r.get("version")]


DL_HOSTS = ("https://dl.theodoreand.ai", "https://staging-dl.theodoreand.ai")


def published(version: str, hosts=DL_HOSTS, opener=urllib.request.urlopen) -> bool:
    """Whether the archive or the client tar of version is already on a download host. 404 is free; any answer
    other than 200 or 404 stops the run (a number must never be guessed free)."""
    for host in hosts:
        for key in (f"plugin/theodore-{version}.zip", f"client/client-{version}.tar"):
            request = urllib.request.Request(f"{host}/{key}", method="HEAD", headers={"User-Agent": "theodore-release-stamp"})
            try:
                with opener(request, timeout=20) as answer:
                    if answer.status == 200:
                        return True
            except urllib.error.HTTPError as error:
                if error.code == 404:
                    continue
                raise SystemExit(f"HEAD {host}/{key} answered {error.code}: cannot tell whether {version} is taken")
            except OSError as error:
                raise SystemExit(f"HEAD {host}/{key}: {error}: cannot tell whether {version} is taken")
    return False


def next_version(seen: list[str], is_published=None) -> str:
    keys = [k for k in (vkey(v) for v in seen) if k]
    if not keys:
        raise SystemExit("no version found anywhere: refusing to guess the first number")
    top = max(keys)
    candidate = (top[0], top[1], top[2] + 1)
    for _ in range(50):
        if not is_published or not is_published(vstr(candidate)):
            return vstr(candidate)
        candidate = (candidate[0], candidate[1], candidate[2] + 1)
    raise SystemExit("50 numbers in a row are taken on a download host: something is publishing outside the pipeline")


# ---------------------------------------------------------------------------------------------------------- stamp
def replace_once(text: str, pattern: str, value: str, path: str, flags=re.M) -> str:
    new, n = re.subn(pattern, lambda m: m.group(1) + value + m.group(3), text, count=1, flags=flags)
    if n != 1:
        raise SystemExit(f"{path}: no stamp field matches {pattern!r}")
    return new


def stamp(version: str, date: str, root: Path = ROOT) -> list[str]:
    if not vkey(version):
        raise SystemExit(f"{version} is not a release version (X.Y.Z)")
    changed = []

    def edit(path: str, fn) -> None:
        file = root / path
        before = file.read_bytes().decode("utf-8")
        after = fn(before)
        if after != before:
            file.write_bytes(after.encode("utf-8"))
            changed.append(path)

    edit(INIT, lambda t: replace_once(t, r'^(__version__ = ")([^"]*)(")', version, INIT))
    for p in PLUGIN_JSONS:
        edit(p, lambda t, p=p: replace_once(t, r'^(\s*"version":\s*")([^"]*)(")', version, p))
    # The source launcher.json only: sync_launchers copies it to the other skill.
    edit(LAUNCHERS[0], lambda t: replace_once(t, r'^(\s*"shim_version":\s*")([^"]*)(")', version, LAUNCHERS[0]))
    edit(CHANGELOG, lambda t: re.sub(r"^## Unreleased[ \t]*$", f"## {version} ({date})", t, count=1, flags=re.M))
    return changed


def run_sync_launchers(root: Path = ROOT) -> None:
    done = subprocess.run([sys.executable, str(root / "tools" / "sync_launchers.py")], cwd=root)
    if done.returncode:
        raise SystemExit("tools/sync_launchers.py failed")


# ----------------------------------------------------------------------------------------------- shipped / source
def shipped_paths(rev: str, cwd: Path = ROOT) -> set[str]:
    """What a build at rev reads, by the build's own functions (as release-plugin.sh's shipped_paths): the archives'
    tree, the client's files, install/* and the three build tools."""
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(f"git archive {rev} | tar -x -C {tmp}", shell=True, cwd=cwd, check=True)
        code = r'''
import importlib.util, sys
from pathlib import Path
root = Path.cwd()
def load(name, path):
    spec = importlib.util.spec_from_file_location(name, root / path)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module); return module
archives = load("build_plugin_archives", "tools/build_plugin_archives.py")
client = load("build_client", "runtime/build/build_client.py")
paths = {p.resolve().relative_to(root.resolve()).as_posix() for p in archives.tree_files(root)}
paths |= {p.resolve().relative_to(root.resolve()).as_posix() for p in client.client_files()}
paths |= {p.relative_to(root).as_posix() for p in (root / "install").iterdir() if p.is_file()}
paths |= {"tools/build_plugin_archives.py", "tools/sync_launchers.py", "runtime/build/build_client.py"}
print("\n".join(sorted(paths)))'''
        out = subprocess.run([sys.executable, "-I", "-c", code], cwd=tmp, stdout=subprocess.PIPE, check=True).stdout.decode()
    return {line for line in out.splitlines() if line}


def shipped_changed(since: str, head: str = "HEAD", cwd: Path = ROOT) -> list[str]:
    diff = git("diff", "--name-only", neutral_key(since, cwd), neutral_key(head, cwd), cwd=cwd).splitlines()
    shipped = shipped_paths(since, cwd) | shipped_paths(head, cwd)
    return sorted(p for p in diff if p in shipped)


def trailer(rev: str, name: str, cwd: Path = ROOT) -> str:
    body = git("log", "-1", "--format=%B", rev, cwd=cwd)
    values = [line.split(":", 1)[1].strip() for line in body.splitlines() if line.startswith(f"{name}:")]
    return values[-1] if values else ""


def release_tags(cwd: Path = ROOT, before: str | None = None) -> list[str]:
    """plugin-v* tags (reachable from before, when given), newest version first."""
    args = ["tag", "--list", f"{TAG_PREFIX}*"] + (["--merged", before] if before else [])
    tags = [t for t in git(*args, cwd=cwd).splitlines() if vkey(t[len(TAG_PREFIX):])]
    return sorted(tags, key=lambda t: vkey(t[len(TAG_PREFIX):]), reverse=True)


def check_source(sha: str, main: str, cwd: Path = ROOT) -> str:
    """FIX 1: a dispatched source is reachable from main and is the Release-Of of a previous release tag."""
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise SystemExit(f"source {sha!r} is not a full commit sha")
    if not git_ok("cat-file", "-e", f"{sha}^{{commit}}", cwd=cwd):
        raise SystemExit(f"source {sha} is not a commit of this repository")
    if not git_ok("merge-base", "--is-ancestor", sha, main, cwd=cwd):
        raise SystemExit(f"source {sha} is not reachable from {main}")
    for tag in release_tags(cwd, before=main):
        if trailer(tag, "Release-Of", cwd) == sha:
            return tag
    raise SystemExit(f"source {sha} is not the Release-Of of any {TAG_PREFIX}* tag on {main}")


def release_commit_problems(rev: str, since: str | None = None, cwd: Path = ROOT) -> list[str]:
    """Release and restore commits on rev's first-parent line (since `since`, its own commit included) that are not
    what the pipeline makes: a release commit is stamp fields over its one parent, a restore commit is a tag's tree."""
    if since:
        exclude = git("rev-parse", f"{since}^{{commit}}^@", cwd=cwd).split()
        revs = git("rev-list", "--first-parent", rev, *(["--not", *exclude] if exclude else []), cwd=cwd).split()
    else:
        revs = [git("rev-parse", f"{rev}^{{commit}}", cwd=cwd)]
        if trailer(revs[0], "Release-Stamp", cwd) and git_ok("rev-parse", "-q", "--verify", f"{revs[0]}^", cwd=cwd):
            revs.append(git("rev-parse", f"{revs[0]}^", cwd=cwd))
    # only commits that carry a trailer are judged: their messages read in one git call, however long the range
    marked = set()
    if revs:
        log = git("log", "--no-walk=unsorted", "--format=%H%x00%B%x1e", "--stdin", cwd=cwd, input="\n".join(revs).encode())
        for record in log.split("\x1e"):
            sha, _, body = record.strip().partition("\x00")
            if re.search(r"^(Release-Stamp|Roll-Forward-Of):", body, re.M):
                marked.add(sha)
    revs = [c for c in revs if c in marked]
    problems = []
    for c in revs:
        if trailer(c, "Release-Stamp", cwd):
            parents = git("rev-list", "--parents", "-n", "1", c, cwd=cwd).split()[1:]
            if len(parents) != 1:
                problems.append(f"{c[:12]}: a release commit with {len(parents)} parents")
                continue
            a, b = neutral_key(parents[0], cwd), neutral_key(c, cwd)
            if a != b:
                files = git("diff", "--name-only", a, b, cwd=cwd).split()
                problems.append(f"{c[:12]}: a release commit that changes more than stamp fields: {', '.join(files)}")
        tag = trailer(c, "Roll-Forward-Of", cwd)
        if tag:
            if not git_ok("rev-parse", "-q", "--verify", f"refs/tags/{tag}", cwd=cwd):
                problems.append(f"{c[:12]}: a restore commit of {tag}, which is no tag here")
            elif git("rev-parse", f"{c}^{{tree}}", cwd=cwd) != git("rev-parse", f"{tag}^{{tree}}", cwd=cwd):
                problems.append(f"{c[:12]}: a restore commit whose tree is not {tag}'s")
    return problems


def stamp_fields(path: str, text: str) -> list[list[str]]:
    """Each stamp rule's values in `text`, in order (CHANGELOG: the version headings; "Unreleased" is a PR's own)."""
    values = [[m.group(2) for m in rule.finditer(text)] for rule in NEUTRAL_RULES.get(path, ())]
    if path == CHANGELOG:
        values = [[v for v in vs if v != "Unreleased"] for vs in values]
    return values


def stamp_edits(base: str, head: str, cwd: Path = ROOT) -> list[str]:
    """Stamp fields whose values differ between base and head: what only the release App's commit may change."""
    edits = []
    for path in STAMP_FILES:
        texts = []
        for rev in (base, head):
            done = subprocess.run(["git", "show", f"{rev}:{path}"], cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            texts.append(done.stdout.decode("utf-8", errors="replace") if done.returncode == 0 else "")
        before, after = (stamp_fields(path, t) for t in texts)
        for rule, old, new in zip(NEUTRAL_RULES[path], before, after):
            if old != new:
                name = "version heading" if path == CHANGELOG else re.search(r"[A-Za-z_][A-Za-z0-9_]{3,}", rule.pattern).group(0)
                gone, came = [v for v in old if v not in new], [v for v in new if v not in old]
                edits.append(f"{path}: {name} {', '.join(gone) or '(none)'} -> {', '.join(came) or '(order or count)'}")
    return edits


# ------------------------------------------------------------------------------------------------ stamp-equivalent
def manifest_pairs(keys_dir: Path) -> list[tuple[str, str]]:
    """(production text, staging text) for each manifest key, kid and x, in the key files' order."""
    def keys(env):
        data = json.loads((keys_dir / f"{env}.json").read_text(encoding="utf-8"))
        return [k for k in data["keys"] if k.get("purpose") == "manifest"]
    prod, stag = keys("production"), keys("staging")
    if len(prod) != len(stag):
        raise SystemExit("the production and staging key files hold different numbers of manifest keys")
    return [(p[f], s[f]) for p, s in zip(prod, stag) for f in ("kid", "x")]


def to_staging(data: bytes, pairs) -> bytes:
    sys.path.insert(0, str(ROOT / "tools"))
    from sync_launchers import stamp_site  # noqa: E402
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return data
    text = stamp_site(text, "staging")
    for prod, stag in pairs:
        text = text.replace(prod, stag)
    return text.encode("utf-8")


def members(path: Path) -> dict[str, bytes]:
    if path.suffix == ".zip":
        with zipfile.ZipFile(path) as z:
            return {i.filename: z.read(i) for i in z.infolist() if not i.is_dir()}
    if path.name.endswith(".tar.gz") or path.suffix == ".tar":
        with tarfile.open(path) as t:
            return {m.name: t.extractfile(m).read() for m in t.getmembers() if m.isfile()}
    return {"": path.read_bytes()}


SKIPPED = ("latest.manifest.json", "plugin-build.json", "build.json")   # they hash the archives (compared by member) or name the env


def stamp_equivalent(prod: Path, staging: Path, keys_dir: Path) -> list[str]:
    pairs = manifest_pairs(keys_dir)
    problems = []
    files = sorted({p.relative_to(prod).as_posix() for p in prod.rglob("*") if p.is_file()}
                   | {p.relative_to(staging).as_posix() for p in staging.rglob("*") if p.is_file()})
    for rel in files:
        if Path(rel).name in SKIPPED:
            continue
        a, b = prod / rel, staging / rel
        if not a.is_file() or not b.is_file():
            problems.append(f"{rel}: only in {'staging' if b.is_file() else 'production'}")
            continue
        ma, mb = members(a), members(b)
        if set(ma) != set(mb):
            problems.append(f"{rel}: member lists differ: {sorted(set(ma) ^ set(mb))[:5]}")
            continue
        for name in sorted(ma):
            if ma[name] != mb[name] and to_staging(ma[name], pairs) != mb[name]:
                problems.append(f"{rel}{'!' + name if name else ''}: differs beyond hosts and keys")
    return problems


# ------------------------------------------------------------------------------------------------------- backend
BACKEND_TAG = re.compile(r"^backend-(\d{8})\.(\d+)$")


def backend_satisfies(required: str, served: str) -> bool:
    required, served = required.strip(), served.strip()
    if not required:
        return True
    r, s = BACKEND_TAG.match(required), BACKEND_TAG.match(served)
    if not r:
        raise SystemExit(f"required backend {required!r} is not a backend-YYYYMMDD.N tag")
    if not s:
        return False
    return (int(s[1]), int(s[2])) >= (int(r[1]), int(r[2]))


# ---------------------------------------------------------------------------------------------------------- main
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--repo", type=Path, default=ROOT, help="the checkout to read (stamp-edits)")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("next"); p.add_argument("--published", action="store_true"); p.add_argument("--builds", action="append", default=[])
    p = sub.add_parser("stamp"); p.add_argument("--version", required=True); p.add_argument("--date"); p.add_argument("--no-pins", action="store_true")
    p = sub.add_parser("neutral-key"); p.add_argument("rev")
    p = sub.add_parser("verify-stamp-only"); p.add_argument("base"); p.add_argument("head")
    p = sub.add_parser("verify-release-commits"); p.add_argument("rev"); p.add_argument("--since")
    p = sub.add_parser("stamp-edits"); p.add_argument("base"); p.add_argument("head")
    p = sub.add_parser("shipped-changed"); p.add_argument("--since", required=True); p.add_argument("--head", default="HEAD")
    p = sub.add_parser("release-of"); p.add_argument("rev")
    p = sub.add_parser("check-source"); p.add_argument("sha"); p.add_argument("--main", default="origin/main")
    p = sub.add_parser("last-tag"); p.add_argument("--before", default="HEAD")
    p = sub.add_parser("stamp-equivalent"); p.add_argument("prod"); p.add_argument("staging"); p.add_argument("--keys-dir", required=True)
    p = sub.add_parser("backend-satisfies"); p.add_argument("--required", required=True); p.add_argument("--served", required=True)
    args = parser.parse_args(argv)

    if args.command == "next":
        seen = [repo_version(), *tag_versions()]
        for f in args.builds:
            seen += build_versions(Path(f))
        print(next_version(seen, published if args.published else None))
    elif args.command == "stamp":
        date = args.date or _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%d")
        for path in stamp(args.version, date):
            print(f"stamped: {path}")
        if not args.no_pins:
            run_sync_launchers()
    elif args.command == "neutral-key":
        print(neutral_key(args.rev))
    elif args.command == "verify-stamp-only":
        a, b = neutral_key(args.base), neutral_key(args.head)
        if a != b:
            for line in git("diff", "--name-only", a, b).splitlines():
                print(f"not a stamp field: {line}")
            return 1
        print(f"stamp only: {args.base[:12]}..{args.head[:12]}")
    elif args.command == "verify-release-commits":
        problems = release_commit_problems(args.rev, args.since)
        for line in problems:
            print(f"refused: {line}")
        if problems:
            return 1
        print(f"release commits stamp-only: {args.rev[:12]}" + (f" since {args.since}" if args.since else ""))
    elif args.command == "stamp-edits":
        edits = stamp_edits(args.base, args.head, args.repo)
        for line in edits:
            print(f"stamp field edited: {line}")
        if edits:
            return 1
        print(f"no stamp field edited: {args.base[:12]}..{args.head[:12]}")
    elif args.command == "shipped-changed":
        files = shipped_changed(args.since, args.head)
        for f in files:
            print(f)
        return 0 if files else 1
    elif args.command == "release-of":
        print(trailer(args.rev, "Release-Of"))
    elif args.command == "check-source":
        print(check_source(args.sha, args.main))
    elif args.command == "last-tag":
        tags = release_tags(before=args.before)
        if not tags:
            return 1
        print(tags[0])
    elif args.command == "stamp-equivalent":
        problems = stamp_equivalent(Path(args.prod), Path(args.staging), Path(args.keys_dir))
        for line in problems:
            print(f"not equivalent: {line}")
        if problems:
            return 1
        print("production build = staging build, hosts and keys aside")
    elif args.command == "backend-satisfies":
        return 0 if backend_satisfies(args.required, args.served) else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
