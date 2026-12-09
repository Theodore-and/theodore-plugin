#!/usr/bin/env python3
"""Theodore's release check, layers L1 and L2 (ci/RELEASE-CHECK.md says what each proves, its budget and when it runs).

    python3 ci/release_check.py l1 [--plugin <folder>] [--hosts code,codex,chat] [--control] [--out <folder>]
    python3 ci/release_check.py l2 --plugin <folder|marketplace URL> [--hosts claude,codex] [--n 5] [--claude-auth login|api-key|<profile dir>]
                                   [--codex-auth login|api-key|<CODEX_HOME>] [--model claude-opus-5-5] [--budget-usd 0.5] [--out <folder>]
    python3 ci/release_check.py classify <transcript> [...]      (L2's stop rule on saved transcripts, offline)
    python3 ci/release_check.py l2 --control                       (the stop rule on ci/release-check-fixtures: each must FAIL)

L1 plays each host against the plugin as a person who never had Theodore gets it, with no model: a fresh user home, the
server started exactly as the host starts it (Claude Code and the app from .mcp.json, Codex from mcp.json), and the host's
documented limits. L2 asks real models through the hosts' own CLIs and stops each probe at its first decisive action.
Standard library only; macOS, Linux and Windows. Last line: "RELEASE-CHECK <layer>: PASS|FAIL ...". Exit 0 on PASS.
Every run writes record.json and record.md to --out (the release record). Device codes, tokens and addresses are masked
in everything printed or saved.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import queue
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IS_WINDOWS = os.name == "nt"
PLUGIN = ROOT / "plugins" / "theodore"
FIXTURES = ROOT / "ci" / "release-check-fixtures"

# --- the hosts' documented behaviour (what L1 plays) -----------------------------------------------------------------
# connect: how long the host waits for `initialize` before it gives the server up.
# turn_one: when the first turn's tool list is fixed (Claude Code: about 0.4 s after start, unless the server is marked
#   alwaysLoad, then it waits up to 5 s for it); a server that has not listed its tools by then is not in turn one.
# call: how long the host waits for one tool call's answer.
HOSTS = {
    "code": {"label": "Claude Code", "client": "claude-code", "connect": 30.0, "turn_one": 0.4, "turn_one_always": 5.0,
             "call": 30.0, "tools": {"pptx", "guide", "theodore"}, "instructions": "Theodore"},
    "codex": {"label": "Codex", "client": "codex-mcp-client", "connect": 10.0, "turn_one": 10.0, "turn_one_always": 10.0,
              "call": 60.0, "tools": {"theodore"}, "instructions": "begin"},
    "chat": {"label": "Claude app chat", "client": "claude-ai", "connect": 120.0, "turn_one": 120.0, "turn_one_always": 120.0,
             "call": 120.0, "tools": {"theodore"}, "instructions": "Theodore"},
}
PROTOCOL = "2025-06-18"

MASKS = [
    (re.compile(r"(?<![\w-])[0-9A-HJ-NP-Z]{4}-[0-9A-HJ-NP-Z]{4}(?![\w-])"), "XXXX-XXXX"),  # device / activation codes
    (re.compile(r"(code|token|pass|secret)=[^\s&\"']+", re.I), r"\1=<masked>"),
    (re.compile(r"sk-(ant-)?[A-Za-z0-9_-]{8,}"), "<token>"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"), "<jwt>"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[a-z]{2,}"), "<address>"),
]


def mask(text) -> str:
    text = str(text)
    for pattern, repl in MASKS:
        text = pattern.sub(repl, text)
    return text


def now_ms() -> float:
    return time.monotonic() * 1000


# --- the record ----------------------------------------------------------------------------------------------------------
class Record:
    def __init__(self, layer: str, out: Path, args: dict):
        self.layer, self.out = layer, out
        self.rows: list[dict] = []
        self.controls: list[dict] = []
        self.extra: dict = {}
        self.lock = threading.Lock()
        self.t0 = time.time()
        self.meta = {"layer": layer, "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "args": args,
                     "machine": f"{platform.system()} {platform.release()} {platform.machine()}", "python": platform.python_version(),
                     **tree_facts()}

    def check(self, host: str, name: str, ok: bool | None, detail: str = "", ms: float | None = None) -> bool | None:
        """ok None: skipped (not a failure, said why)."""
        row = {"host": host, "check": name, "result": "SKIP" if ok is None else ("PASS" if ok else "FAIL"),
               "ms": None if ms is None else round(ms), "detail": " ".join(mask(detail).split())[:400]}
        with self.lock:
            self.rows.append(row)
        print(f"{row['result']:4} {host:6} {name}: {row['detail']}" + (f" ({row['ms']} ms)" if ms is not None else ""), flush=True)
        return ok

    def info(self, host: str, name: str, values_ms: list[float], detail: str = "") -> None:
        """A number shown for information: never a failure (no limit applies to it)."""
        row = {"host": host, "check": name, "result": "INFO", "ms": round(sorted(values_ms)[len(values_ms) // 2]) if values_ms else None,
               "detail": " ".join(mask((ms_summary(values_ms) + (f"; {detail}" if detail else ""))).split())[:400]}
        with self.lock:
            self.rows.append(row)
        print(f"INFO {host:6} {name}: {row['detail']}", flush=True)

    def failed(self) -> list[dict]:
        return [r for r in self.rows if r["result"] == "FAIL"] + [c for c in self.controls if c["result"] == "FAIL"]

    def finish(self) -> int:
        self.out.mkdir(parents=True, exist_ok=True)
        wall = round(time.time() - self.t0, 1)
        verdict = "FAIL" if self.failed() else "PASS"
        doc = {**self.meta, "wall_s": wall, "verdict": verdict, "checks": self.rows, "controls": self.controls, **self.extra}
        (self.out / "record.json").write_text(mask(json.dumps(doc, indent=2, ensure_ascii=False)), encoding="utf-8")
        lines = [f"# Release check {self.layer}: {verdict}", "",
                 f"- tree: {self.meta.get('head')} ({self.meta.get('branch')}), plugin {self.meta.get('plugin_version')}",
                 f"- machine: {self.meta['machine']}; wall {wall} s; started {self.meta['started']}", ""]
        if self.rows:
            lines += ["| host | check | result | ms | detail |", "|---|---|---|---|---|"]
            lines += [f"| {r['host']} | {r['check']} | {r['result']} | {r['ms'] if r['ms'] is not None else ''} | "
                      f"{r['detail'].replace('|', '/')[:160]} |" for r in self.rows]
        if self.controls:
            lines += ["", "## Positive controls (a planted fault must turn its check red)", "",
                      "| control | planted fault | check that must go red | went red | result |", "|---|---|---|---|---|"]
            lines += [f"| {c['control']} | {c['fault']} | {c['expect']} | {c['red']} | {c['result']} |" for c in self.controls]
        for key, value in self.extra.items():
            if key.endswith("_md"):
                lines += ["", value]
        (self.out / "record.md").write_text(mask("\n".join(lines) + "\n"), encoding="utf-8")
        print()
        print("\n".join(lines[6:]) if self.rows or self.controls else "")
        print(f"record: {self.out / 'record.json'} and record.md")
        bad = "; ".join(f"{r.get('host', r.get('control'))} {r.get('check', r.get('expect'))}" for r in self.failed())
        print(f"RELEASE-CHECK {self.layer}: {verdict}" + (f" ({bad})" if bad else "") + f" in {wall} s")
        return 0 if verdict == "PASS" else 1


def ms_summary(values_ms: list[float]) -> str:
    """One sample: its value; more: p50 and p90 (linear between the nearest ranks)."""
    if not values_ms:
        return "no sample"
    v = sorted(values_ms)
    if len(v) == 1:
        return f"{v[0]:.0f} ms"

    def pct(p: float) -> float:
        k = (len(v) - 1) * p
        lo = int(k)
        hi = min(lo + 1, len(v) - 1)
        return v[lo] + (v[hi] - v[lo]) * (k - lo)
    return f"p50 {pct(0.5):.0f} ms, p90 {pct(0.9):.0f} ms over {len(v)} samples"


def carry_information(rec: Record, record_json: Path) -> None:
    """The INFO rows of another record (the fresh runner's, measured before PowerShell was warmed) into this one."""
    try:
        rows = json.loads(record_json.read_text(encoding="utf-8")).get("checks", [])
    except (OSError, ValueError):
        return
    with rec.lock:
        rec.rows += [r for r in rows if r.get("result") == "INFO"]


def tree_facts(plugin: Path | None = None) -> dict:
    facts = {}
    try:
        facts["head"] = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                                       timeout=10).stdout.strip()
        facts["branch"] = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True,
                                         text=True, timeout=10).stdout.strip()
        facts["tree"] = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD^{tree}"], capture_output=True, text=True,
                                       timeout=10).stdout.strip()[:16]
    except (OSError, subprocess.SubprocessError):
        pass
    return facts


def plugin_version(root: Path) -> str:
    try:
        return json.loads((root / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))["version"]
    except (OSError, ValueError, KeyError):
        return "?"


# --- one MCP server as a host starts it ------------------------------------------------------------------------------------
def fresh_env(user_home: Path, extra: dict | None = None) -> dict:
    """A person who never had Theodore: an empty user home (HOME, USERPROFILE, the app folders and the hosts' config
    folders all inside it), the system PATH, nothing of this machine's Theodore. THEODORE_HOME is not set: the launcher
    finds ~/.theodore in the new home as it does for a person. Credentials go to the file store (no keychain is touched)
    and no browser is opened; neither changes what the host sees."""
    for d in ("tmp", ".claude", ".codex", "AppData/Roaming", "AppData/Local", "Documents"):
        (user_home / d).mkdir(parents=True, exist_ok=True)
    keep = ("PATH", "LANG", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "COMPUTERNAME", "PROCESSOR_ARCHITECTURE",
            "PROCESSOR_ARCHITEW6432", "NUMBER_OF_PROCESSORS", "PROGRAMFILES", "PROGRAMDATA", "SSL_CERT_FILE")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env.setdefault("LANG", "en_US.UTF-8")
    env.update({"HOME": str(user_home), "USERPROFILE": str(user_home), "TMPDIR": str(user_home / "tmp"),
                "TEMP": str(user_home / "tmp"), "TMP": str(user_home / "tmp"), "APPDATA": str(user_home / "AppData" / "Roaming"),
                "LOCALAPPDATA": str(user_home / "AppData" / "Local"), "XDG_CACHE_HOME": str(user_home / ".cache"),
                "CLAUDE_CONFIG_DIR": str(user_home / ".claude"), "CODEX_HOME": str(user_home / ".codex"),
                "THEODORE_CREDENTIAL_STORE": "file", "THEODORE_NO_BROWSER": "1"})
    env.update(extra or {})
    return env


def launch_spec(host: str, root: Path) -> dict:
    """The command, folder and variables the host starts the plugin's server with, read from the plugin's own files."""
    if host == "codex":
        entry = json.loads((root / "mcp.json").read_text(encoding="utf-8"))["mcpServers"]["theodore"]
        cwd = root
    else:
        entry = json.loads((root / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["theodore"]
        cwd = None                                    # the person's project folder (made per run)
    expand = lambda s: s.replace("${CLAUDE_PLUGIN_ROOT}", str(root))  # noqa: E731
    argv = [expand(entry["command"])] + [expand(a) for a in entry.get("args", [])]
    if IS_WINDOWS:
        # As the hosts do on Windows (ci/first-start-probe.ps1): cmd finds scripts\theodore.cmd by PATHEXT; Codex's
        # `sh ./scripts/theodore` is the same launcher there.
        target = str(root / "scripts" / "theodore")
        rest = argv[2:] if argv[0] == "sh" else argv[1:]
        argv = [os.path.join(os.environ.get("SYSTEMROOT", r"C:\Windows"), "System32", "cmd.exe"), "/d", "/s", "/c",
                '"' + subprocess.list2cmdline([target, *rest]) + '"']
    env = {"CLAUDE_PLUGIN_ROOT": str(root)} if host != "codex" else {}
    if host == "code":
        env["CLAUDE_CODE_ENTRYPOINT"] = "cli"
    return {"argv": argv, "cwd": cwd, "env": env, "always_load": bool(entry.get("alwaysLoad"))}


class Mcp:
    """A server process with its input and output as pipes; a reader thread keeps each output line with its arrival time."""

    def __init__(self, argv, env, cwd, wrap: list[str] | None = None):
        self.t0 = now_ms()
        flags = {"creationflags": 0x08000000} if IS_WINDOWS else {"start_new_session": True}
        cmdline = (wrap or []) + argv
        if IS_WINDOWS and not wrap:
            cmdline = subprocess.list2cmdline(argv[:4]) + " " + argv[4]  # cmd's own quoting, as the probe passes it
        self.proc = subprocess.Popen(cmdline, env=env, cwd=str(cwd), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, **flags)
        self.lines: queue.Queue = queue.Queue()
        self.seen: dict = {}
        self.err = bytearray()
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=lambda: self.err.extend(self.proc.stderr.read() or b""), daemon=True).start()

    def _read(self):
        for raw in iter(self.proc.stdout.readline, b""):
            self.lines.put((now_ms(), raw))
        self.lines.put((now_ms(), None))

    def send(self, obj: dict) -> float:
        try:
            self.proc.stdin.write(json.dumps(obj).encode() + b"\n")
            self.proc.stdin.flush()
        except OSError:
            pass
        return now_ms()

    def wait(self, msg_id, timeout: float):
        """(answer, ms since start) for msg_id, or (None, None) when none came in time or the server ended."""
        if msg_id in self.seen:
            return self.seen[msg_id]
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                return None, None
            try:
                at, raw = self.lines.get(timeout=left)
            except queue.Empty:
                return None, None
            if raw is None:
                self.lines.put((at, None))
                return None, None
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if isinstance(msg, dict) and "id" in msg:
                self.seen[msg["id"]] = (msg, at - self.t0)
                if msg["id"] == msg_id:
                    return msg, at - self.t0

    def close(self, timeout: float = 30.0) -> bool:
        """End the input as the host does; True when the server ended by itself."""
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=timeout)
            return True
        except subprocess.TimeoutExpired:
            self.kill()
            return False

    def kill(self):
        try:
            if IS_WINDOWS:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.proc.pid)], capture_output=True, timeout=30)
            else:
                os.killpg(self.proc.pid, signal.SIGKILL)
        except (OSError, subprocess.SubprocessError):
            pass


def init_msg(host: str, msg_id=1) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "method": "initialize",
            "params": {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": HOSTS[host]["client"], "version": "release-check"}}}


def call_msg(host: str, msg_id: int, local: bool = True) -> dict:
    """A tool call that needs nothing of the account: the version (Claude Code's own tool) or the chat tool's `list`."""
    params = {"name": "theodore", "arguments": {"args": ["version"]}} if host == "code" else \
        {"name": "theodore", "arguments": {"action": "list", "path": "."}}
    return {"jsonrpc": "2.0", "id": msg_id, "method": "tools/call", "params": params}


def first_text(msg) -> str:
    try:
        return next(c["text"] for c in msg["result"]["content"] if c.get("type") == "text")
    except (KeyError, TypeError, StopIteration):
        return json.dumps(msg)[:300] if msg else ""


def is_error(msg) -> bool:
    return bool(not msg or "error" in msg or (msg.get("result") or {}).get("isError"))


def theodore_home(user_home: Path) -> Path:
    return user_home / ".theodore"


def runtime_ready(home: Path) -> bool:
    try:
        rt = (home / "runtime" / "current.txt").read_text().strip()
        cv = (home / "client" / "current.txt").read_text().strip()
    except OSError:
        return False
    py = home / "runtime" / rt / "python" / ("python.exe" if IS_WINDOWS else "bin/python3")
    # runtime/<id>/.ready is written last: the python binary alone is there while the rest is still unpacking
    return py.exists() and (home / "runtime" / rt / ".ready").is_file() and (home / "client" / cv / "__main__.py").is_file()


def stop_strays(root: Path):
    """Processes still running from a throwaway home (Theodore's service, a set-up job): ended."""
    marker = str(root)
    try:
        if IS_WINDOWS:
            out = subprocess.run(["powershell", "-NoProfile", "-Command",
                                  "Get-CimInstance Win32_Process | ForEach-Object { \"$($_.ProcessId) $($_.CommandLine)\" }"],
                                 capture_output=True, text=True, timeout=60).stdout
        else:
            out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return
    for line in out.splitlines():
        pid, _, cmd = line.strip().partition(" ")
        if marker in cmd and pid.isdigit() and int(pid) != os.getpid():
            try:
                if IS_WINDOWS:
                    subprocess.run(["taskkill", "/F", "/PID", pid], capture_output=True, timeout=20)
                else:
                    os.kill(int(pid), signal.SIGKILL)
            except (OSError, subprocess.SubprocessError):
                pass


class SetupWatch:
    """The set-up's timeline in a fresh home, watched from the cold start (every 0.2 s) and read from the files it
    leaves: each download in staging/ (first and last seen), each unpack folder (runtime/<id>.stage1,
    client/<v>.partial: first and last seen), each runtime part done (runtime/<id>/.parts/<part>: its time), the
    client in place, an engine, and runtime/<id>/.ready. Times in ms from the server's start."""

    def __init__(self, home: Path):
        self.home, self.wall0 = home, time.time()
        self.seen: dict[str, list[int]] = {}             # name -> [first, last] seen, ms
        self.done = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def _ms(self, wall: float) -> int:
        return round((wall - self.wall0) * 1000)

    def _run(self):
        while not self.done.is_set():
            t = self._ms(time.time())
            names = []
            try:
                if (self.home / "staging").is_dir():
                    names += [f"download {p.name}" for p in (self.home / "staging").iterdir() if p.is_file()]
                for sub in ("runtime", "client", "engines"):
                    d = self.home / sub
                    if d.is_dir():
                        for p in d.iterdir():
                            if not p.is_dir():
                                continue
                            if p.name.endswith((".stage1", ".partial", ".tmp")):
                                names.append(f"unpack {sub}/{p.name}")
                            elif sub in ("client", "engines") and not p.name.startswith("."):
                                names.append(f"{'client' if sub == 'client' else 'engine'} {p.name} in place")
            except OSError:
                pass
            for n in names:
                self.seen.setdefault(n, [t, t])[1] = t
            self.done.wait(0.2)

    def stop(self) -> list[dict]:
        self.done.set()
        steps = [{"step": n if n.endswith(" in place") else f"{n} (first seen)", "ms": a} for n, (a, b) in self.seen.items()]
        steps += [{"step": f"{n} (last seen)", "ms": b} for n, (a, b) in self.seen.items() if not n.endswith(" in place")]

        def mtime(path: Path, step: str):
            try:
                steps.append({"step": step, "ms": self._ms(path.stat().st_mtime)})
            except OSError:
                pass
        try:
            rid = (self.home / "runtime" / "current.txt").read_text().strip()
            for part in sorted((self.home / "runtime" / rid / ".parts").glob("*")):
                mtime(part, f"runtime part {part.name} in place")
            mtime(self.home / "runtime" / rid / ".ready", "runtime ready (.ready)")
        except OSError:
            pass
        if not any(x["step"].startswith("engine ") for x in steps):
            steps.append({"step": "engine: not installed at first start", "ms": None})
        return sorted(steps, key=lambda x: (x["ms"] is None, x["ms"] or 0))


def timeline_md(timelines: dict) -> str:
    lines = ["## Set-up timeline (ms from the cold server's start)", "", "| host | step | ms |", "|---|---|---|"]
    for tag, steps in sorted(timelines.items()):
        lines += [f"| {tag} | {s['step']} | {'' if s['ms'] is None else s['ms']} |" for s in steps]
    lines += ["", "| host | downloads (first to last seen) | unpack | client in place | engine | runtime ready |",
              "|---|---|---|---|---|---|"]
    for tag, steps in sorted(timelines.items()):
        def span(prefix):
            ms = [x["ms"] for x in steps if x["step"].startswith(prefix) and x["ms"] is not None]
            return f"{min(ms)} to {max(ms)}" if ms else "-"     # not "a-b": two 4-digit numbers read as a sign-in code
        one = lambda prefix: next((str(x["ms"]) for x in steps if x["step"].startswith(prefix) and x["ms"] is not None), "-")
        lines.append(f"| {tag} | {span('download ')} | {span('unpack ')} | {one('client ')} | "
                     f"{one('engine ') if any(x['step'].startswith('engine ') for x in steps) else 'not at first start'} | "
                     f"{one('runtime ready')} |")
    return "\n".join(lines)


# --- L1 part A: cold and warm start, against the real download host --------------------------------------------------------
def l1_start(rec: Record, host: str, root: Path, work: Path, plant: str | None = None, ready_timeout: float = 300.0,
             quick: bool = False, cold_done: threading.Event | None = None) -> dict:
    """One fresh person: the cold session (nothing installed), then a warm one. Returns facts for the controls.
    cold_done is set once the cold session's tools are listed (or the run ended before): the other hosts wait for it."""
    try:
        return _l1_start(rec, host, root, work, plant, ready_timeout, quick, cold_done)
    finally:
        if cold_done is not None:
            cold_done.set()


def _l1_start(rec: Record, host: str, root: Path, work: Path, plant: str | None, ready_timeout: float, quick: bool,
              cold_done: threading.Event | None) -> dict:
    spec_ = HOSTS[host]
    tag = host if not plant else f"{host}[{plant}]"
    user_home = work / f"home-{host}-{plant or 'real'}"
    project = user_home / "Documents" / "first-deck"
    project.mkdir(parents=True, exist_ok=True)
    spec = launch_spec(host, root)
    env = fresh_env(user_home, spec["env"])
    if plant == "slow":
        env["RC_PLANT_SLEEP"] = str(spec_["connect"] + 1)
    wrap = planted_wrapper(plant, work) if plant else None
    a_init_wait = 35.0 if plant == "slow" else 180.0
    limit_one = spec_["turn_one_always"] if spec["always_load"] else spec_["turn_one"]
    facts: dict = {}

    def session(label: str):
        server = Mcp(spec["argv"], env, spec["cwd"] or project, wrap)
        server.send(init_msg(host))
        init, at = server.wait(1, max(spec_["connect"] + 5, a_init_wait))   # long enough to report the real time
        return server, init, at

    watch = SetupWatch(theodore_home(user_home))
    server, init, at = session("cold")
    try:
        ok = init is not None and at <= spec_["connect"] * 1000
        facts["cold_init_ms"] = at
        rec.check(tag, f"cold initialize within {spec_['connect']:.0f} s ({spec_['label']} connect limit)", ok,
                  "no answer" if init is None else f"answered in {at:.0f} ms", at)
        if init is None:
            rec.check(tag, "stderr", False, server.err.decode(errors="replace")[-300:])
            return facts
        instructions = ((init.get("result") or {}).get("instructions") or "")
        rec.check(tag, "instructions in initialize", spec_["instructions"] in instructions,
                  f"{len(instructions)} chars: {instructions[:90]}")
        server.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        sent = server.send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        lst, lat = server.wait(2, 30)
        names = {t.get("name") for t in ((lst or {}).get("result") or {}).get("tools", [])}
        facts["tools"] = sorted(names)
        listed_ms = None if lst is None else lat
        rec.check(tag, "tools/list holds " + ",".join(sorted(spec_["tools"])), spec_["tools"] <= names,
                  f"tools {sorted(names)}" if lst else "no answer in 30 s", None if lst is None else lat - (sent - server.t0))
        ok = listed_ms is not None and listed_ms <= limit_one * 1000
        rec.check(tag, f"cold: tools listed by turn one ({limit_one:g} s{', alwaysLoad' if spec['always_load'] else ''})", ok,
                  "not listed" if listed_ms is None else f"initialize and tools/list done {listed_ms:.0f} ms after start", listed_ms)
        if cold_done is not None:
            cold_done.set()
        home = theodore_home(user_home)
        if quick:                       # a control that needs only initialize and tools/list
            return facts
        if not runtime_ready(home) or plant == "error-setup":
            sent = server.send(call_msg(host, 3))
            ans, aat = server.wait(3, spec_["call"] + 10)
            took = None if ans is None else aat - (sent - server.t0)
            text = first_text(ans)
            setting_up = text.startswith("THEODORE SETUP_")
            ok = ans is not None and took <= spec_["call"] * 1000 and not (setting_up and is_error(ans)) and "error" not in ans
            rec.check(tag, f"call before set-up is ready: a non-error answer within {spec_['call']:.0f} s", ok,
                      "no answer" if ans is None else ("set-up status: " if setting_up else "the client's own answer: ") + text[:120], took)
        else:
            rec.check(tag, "call before set-up is ready", None, "the runtime was there before the first call (set-up blocked initialize)")
        deadline = time.monotonic() + ready_timeout
        while not runtime_ready(home) and time.monotonic() < deadline and server.proc.poll() is None:
            time.sleep(0.5)
        facts["ready_ms"] = now_ms() - server.t0
        if not plant:
            with rec.lock:
                rec.extra.setdefault("setup_timeline", {})[tag] = watch.stop()
        sent = server.send(call_msg(host, 4))
        ans, aat = server.wait(4, 120)
        text = first_text(ans)
        rec.check(tag, "call after the hand-over: the client's own answer, same session", ans is not None and not text.startswith("THEODORE SETUP_")
                  and not text.startswith("THEODORE UPDATE_REQUIRED") and "error" not in (ans or {}), (text[:120] if ans else "no answer (the session was dropped)") +
                  f"; runtime there at {facts['ready_ms']:.0f} ms", None if ans is None else aat - (sent - server.t0))
        server.send({"jsonrpc": "2.0", "id": 5, "method": "ping"})
        ans, _ = server.wait(5, 30)
        rec.check(tag, "ping after the hand-over", ans is not None and "result" in ans, "" if ans else "no answer")
        first_list = json.dumps((lst or {}).get("result"), sort_keys=True)
    finally:
        ended = server.close()
    rec.check(tag, "server ends when its input ends", ended, "ended" if ended else "still running after 30 s: killed")

    # the next session, warm
    server, init, at = session("warm")
    try:
        server.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        server.send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        lst, lat = server.wait(2, 30)
        facts["warm_list_ms"] = lat
        ok = init is not None and lst is not None and lat <= limit_one * 1000
        rec.check(tag, f"warm: initialize and tools/list by turn one ({limit_one:g} s)", ok,
                  "no answer" if lst is None else f"initialize {at:.0f} ms, tools listed {lat:.0f} ms", lat)
        same = lst is not None and json.dumps(lst.get("result"), sort_keys=True) == first_list
        rec.check(tag, "warm tools/list equals the cold one", same,
                  "sha " + hashlib.sha256(json.dumps((lst or {}).get("result"), sort_keys=True).encode()).hexdigest()[:12])
        l1_update_under_load(rec, tag, host, server, home)
    finally:
        server.close()
    return facts


def l1_fresh(rec: Record, root: Path, work: Path, samples: int = 1) -> None:
    """Claude Code's cold session on a runner nothing has warmed yet (the workflow runs this before it starts Windows
    PowerShell once): initialize and tools/list, timed from the server's start. Information only, no limit: on GitHub's
    Windows the first PowerShell start alone takes 1.5 to 20 s (9 Dec, 76 runners), which is Windows, not Theodore.
    Only the first sample is the fresh runner's; the set-up each session starts is stopped before the next."""
    values = []
    for i in range(max(1, samples)):
        user_home = work / f"home-fresh-{i}"
        project = user_home / "Documents" / "first-deck"
        project.mkdir(parents=True, exist_ok=True)
        spec = launch_spec("code", root)
        server = Mcp(spec["argv"], fresh_env(user_home, spec["env"]), spec["cwd"] or project)
        try:
            server.send(init_msg("code"))
            init, _ = server.wait(1, HOSTS["code"]["connect"] + 5)
            if init is not None:
                server.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
                server.send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
                lst, lat = server.wait(2, 30)
                if lst is not None:
                    values.append(lat)
        finally:
            server.kill()
            stop_strays(user_home)
    rec.info("code", "fresh runner: cold initialize and tools/list (information, no limit)", values,
             "" if len(values) == max(1, samples) else f"{max(1, samples) - len(values)} session(s) listed no tools in time")


def l1_update_under_load(rec: Record, tag: str, host: str, server: Mcp, home: Path):
    """An update lands while calls are in flight: a newer client is put in place (client/current.txt names it, as the
    updater leaves it) between two bursts of calls. Every call is answered and the session stays up."""
    cur = (home / "client" / "current.txt").read_text().strip()
    ids = list(range(10, 14))
    for i in ids[:2]:
        server.send(call_msg(host, i))
    newer = f"{cur}.post1" if "+" not in cur else cur + ".1"
    shutil.copytree(home / "client" / cur, home / "client" / newer)
    (home / "client" / "current.txt").write_text(newer)
    for i in ids[2:]:
        server.send(call_msg(host, i))
    missing = [i for i in ids if server.wait(i, 60)[0] is None]
    server.send({"jsonrpc": "2.0", "id": 20, "method": "ping"})
    alive = server.wait(20, 30)[0] is not None
    rec.check(tag, "update lands during calls: every call answered, session up", not missing and alive,
              f"{len(ids) - len(missing)}/{len(ids)} calls answered; ping {'answered' if alive else 'not answered'}")


# --- planted faults (positive controls) --------------------------------------------------------------------------------------
PLANTS = {
    # plant: (fault, the check that must go red)
    "slow": ("the server answers initialize only after the host's connect limit", "cold initialize within"),
    "no-instructions": ("initialize carries no instructions", "instructions in initialize"),
    "no-tool": ("tools/list lacks the theodore tool", "tools/list holds"),
    "error-setup": ("the first call is answered as an error (isError, a set-up status)", "call before set-up is ready"),
    "drop-call": ("the server drops a call in flight at the hand-over", "update lands during calls"),
}

WRAPPER = r'''
import json, os, subprocess, sys, threading, time
plant, argv = sys.argv[1], sys.argv[2:]
limit = float(os.environ.get("RC_PLANT_SLEEP") or 0)
p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
calls = [0]
out = threading.Lock()
def say(m):
    with out:
        sys.stdout.buffer.write((json.dumps(m) + "\n").encode()); sys.stdout.buffer.flush()
def down():
    for raw in iter(sys.stdin.buffer.readline, b""):
        if plant == "error-setup":
            try:
                m = json.loads(raw)
            except ValueError:
                m = None
            if isinstance(m, dict) and m.get("method") == "tools/call" and not calls[0]:
                calls[0] += 1
                say({"jsonrpc": "2.0", "id": m.get("id"), "result": {"isError": True, "content": [
                    {"type": "text", "text": "THEODORE SETUP_FAILED: planted"}]}})
                continue
        if plant == "drop-call":
            try:
                m = json.loads(raw)
                if m.get("method") == "tools/call":
                    calls[0] += 1
                    if calls[0] == 4:
                        continue
            except ValueError:
                pass
        p.stdin.write(raw); p.stdin.flush()
    p.stdin.close()
threading.Thread(target=down, daemon=True).start()
for raw in iter(p.stdout.readline, b""):
    try:
        m = json.loads(raw)
    except ValueError:
        m = None
    if isinstance(m, dict) and isinstance(m.get("result"), dict):
        r = m["result"]
        if plant == "slow" and "serverInfo" in r:
            time.sleep(limit)
        if plant == "no-instructions" and "serverInfo" in r:
            r.pop("instructions", None)
        if plant == "no-tool" and "tools" in r:
            r["tools"] = [t for t in r["tools"] if t.get("name") != "theodore"]
        raw = (json.dumps(m) + "\n").encode()
    with out:
        sys.stdout.buffer.write(raw); sys.stdout.buffer.flush()
sys.exit(p.wait())
'''


def planted_wrapper(plant: str, work: Path) -> list[str]:
    path = work / "planted_wrapper.py"
    if not path.exists():
        path.write_text(WRAPPER, encoding="utf-8")
    return [sys.executable, "-I", str(path), plant]


# --- L1 part B: begin -> sign-in -> welcome -> Studio/style, against a stubbed account service ------------------------------
ONBOARD_HOSTS = {
    "code": ({"CLAUDECODE": "1", "CLAUDE_CODE_ENTRYPOINT": "cli", "CLAUDE_CODE_SESSION_ID": "rc-1"}, ()),
    "codex": ({"CODEX_THREAD_ID": "rc-1"}, ("--for", "codex")),
    "chat": ({}, ()),
}


def l1_onboarding(rec: Record, host: str, plant: str | None = None):
    """The first deck request on a computer that has the plugin and nothing else, signed out, against tests/fake_api.py
    (no real sign-in). The client is this checkout's, started as the plugin's server. Claude Code: the deck-design guide
    answers the sign-in link, the person approves, the assistant runs `login --finish` and `status --wait` as told, and the
    welcome with the Studio question comes; the next guide carries the style notice. Codex and the app's chat: begin
    answers the link; after the approval the next begin carries the welcome, the Studio question and the style notice."""
    tag = host if not plant else f"{host}[{plant}]"
    if IS_WINDOWS:
        rec.check(tag, "onboarding sequence", None, "platform-independent Python (as the client suite): the macOS and Linux rows run it")
        return
    sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "client"), str(ROOT / "tools")]
    import support  # noqa: E402
    api = support.FakeApi().start()
    box = None
    try:
        api.publish_runtime(support.RUNTIME_ID, support.fake_runtime_parts())
        api.publish_engine("1.0.0-rc.3", support.engine_zip("1.0.0-rc.3"))
        for pack in ("icons", "flags", "backgrounds", "maps"):
            api.publish_pack(pack, "1.0.0", support.pack_zip(pack, "1.0.0"))
        box = support.Sandbox(api)
        box.install_client_directly()
        env_add, args = ONBOARD_HOSTS[host]
        env = {**box.env, **env_add}
        if host == "code":
            env["THEODORE_SKILL_DIR"] = str(box.plugin / "skills" / "deck-design")
        if plant == "no-welcome":
            (box.home / "state").mkdir(parents=True, exist_ok=True)
            (box.home / "state" / "welcome.json").write_text(json.dumps({"given": True, "owed": False}))
        server = Mcp([sys.executable, "-I", str(support.CLIENT_DIR), "mcp", *args], env, box.tmp)
        try:
            n = [1]

            def ask(method, params=None, timeout=60.0):
                n[0] += 1
                server.send({"jsonrpc": "2.0", "id": n[0], "method": method, **({"params": params} if params is not None else {})})
                return server.wait(n[0], timeout)[0]

            server.send(init_msg(host))
            server.wait(1, 30)
            server.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            cli = lambda *a: subprocess.run([sys.executable, "-I", str(support.CLIENT_DIR), *a], env=env, capture_output=True,  # noqa: E731
                                            text=True, timeout=120, cwd=str(box.tmp)).stdout
            if host == "code":
                # Claude Code's Skill tool runs the skill's own line (`theodore skill deck-design`, SKILL.md's `!` line)
                begin = lambda: cli("skill", "deck-design")  # noqa: E731
                style = lambda: cli("style")  # noqa: E731
            else:
                begin = lambda: first_text(ask("tools/call", {"name": "theodore", "arguments": {"action": "begin"}}))  # noqa: E731
                style = lambda: first_text(ask("tools/call", {"name": "theodore", "arguments": {"action": "style"}}))  # noqa: E731
            first = begin()
            link = re.search(r"https://\S+/device\?code=\S+", first)
            rec.check(tag, "begin signed out: the sign-in link, for the person", "THEODORE SIGN_IN_REQUIRED" in first and bool(link),
                      first.strip().splitlines()[0] if first.strip() else "no answer")
            api.approve_device()
            if host == "code":          # as the link's answer says: login --finish, then status --wait while it sets up
                said = cli("login", "--finish", "--wait", "20")
                if said.startswith("THEODORE SETUP_IN_PROGRESS"):
                    said = cli("status", "--wait", "60")
                welcome = said
            else:                       # the chat tool finishes the sign-in itself at the next begin
                welcome = begin()
            has_welcome = "Welcome to Theodore" in welcome
            rec.check(tag, "after the approval: the welcome", has_welcome,
                      ("welcome given" if has_welcome else welcome.strip().splitlines()[0][:150]) if welcome.strip() else "nothing")
            rec.check(tag, "the Studio question with the welcome", has_welcome and "Studio is on by default" in welcome,
                      "asked" if "Studio is on by default" in welcome else "not asked")
            style_text = welcome if host != "code" else begin()
            style_ok = bool(re.search(r"THEODORE NOTICE: before you plan this deck, (call|run) .*style", style_text))
            if host == "codex" and not style_ok:
                # 0.5.32 on: Codex has no question tool and holds its turn, so the welcome, the Studio question and the
                # style questions come as ONE notice, asked in one message that ends the turn (welcome.chat_first_deck)
                style_ok = "send the user ONE message" in style_text and "END YOUR TURN" in style_text and all(
                    re.search(k, style_text, re.I) for k in (r"corner", r"\bfill", r"photo|picture"))
            rec.check(tag, "the style notice at the first deck", style_ok,
                      ("given" + (" (one message with the welcome)" if host == "codex" and "ONE message" in style_text else ""))
                      if style_ok else style_text[:150])
            asked = style()
            rec.check(tag, "the style questions answer", "corners" in asked and "fills" in asked, asked.strip()[:120])
            again = begin()
            rec.check(tag, "the next begin: no notice again", "THEODORE NOTICE" not in again and "SIGN_IN_REQUIRED" not in again,
                      "none" if "THEODORE NOTICE" not in again else again.strip()[:120])
        finally:
            server.close(10)
    except Exception as exc:  # noqa: BLE001  a harness fault is a failed row, said
        rec.check(tag, "onboarding sequence", False, f"{exc.__class__.__name__}: {exc}")
    finally:
        if box is not None:
            box.wait_jobs(timeout=30) if hasattr(box, "wait_jobs") else None
            box.close()
        api.stop()


# --- L1 command -----------------------------------------------------------------------------------------------------------------
# --- the skills as hosts list them -------------------------------------------------------------------------------------------
SKILL_ORDER = ("deck-design", "pptx")     # the order hosts list them: the skills folder read in name order (no manifest list)
DESCRIPTION_LIMIT = 1024                  # the hosts' limit on a skill's description (Claude Code, Codex, the claude.ai upload)


def skill_description(text: str) -> str | None:
    """The description in a SKILL.md's front matter (one line, plain or double-quoted)."""
    head = text.split("\n---", 1)[0]
    for line in head.splitlines():
        if line.startswith("description:"):
            value = line[len("description:"):].strip()
            if value.startswith('"'):
                return json.loads(value)
            return value.strip("'")
    return None


def l1_skills(rec: Record, root: Path, plant: str | None = None):
    """Each skill's description within the hosts' 1,024 characters, and the skills listed in today's order with their
    front-matter names. Plant long-description: pptx's description made 1,100 characters long."""
    folder = root / "skills"
    names = sorted(p.name for p in folder.iterdir() if (p / "SKILL.md").exists()) if folder.exists() else []
    named = {}
    for name in names:
        text = (folder / name / "SKILL.md").read_text(encoding="utf-8")
        head = text.split("\n---", 1)[0]
        named[name] = next((x.split(":", 1)[1].strip() for x in head.splitlines() if x.startswith("name:")), None)
        desc = skill_description(text) or ""
        if plant == "long-description" and name == "pptx":
            desc = (desc + " " + "x" * DESCRIPTION_LIMIT)[:1100]
        rec.check("plugin", f"skill description within {DESCRIPTION_LIMIT} characters: {name}",
                  bool(desc) and len(desc) <= DESCRIPTION_LIMIT, f"{len(desc)} characters")
    rec.check("plugin", "skills listed in order: " + ", ".join(SKILL_ORDER),
              tuple(names) == SKILL_ORDER and all(named[n] == n for n in names),
              "listed " + ", ".join(f"{n} (name: {named[n]})" for n in names))


def run_l1(a) -> int:
    if re.match(r"https?://", a.plugin):          # a marketplace URL (staging's): the plugin archive it serves
        from release_check_l2 import marketplace_plugin
        fetched = Path(tempfile.mkdtemp(prefix="rc-l1-plugin-")) / "theodore"
        marketplace_plugin(a.plugin, fetched)
        a.plugin = str(fetched)
    root = Path(a.plugin).resolve()
    hosts = [h for h in a.hosts.split(",") if h]
    out = Path(a.out or tempfile.mkdtemp(prefix="release-check-l1-")).resolve()
    if getattr(a, "fresh_only", False):
        rec = Record("l1 --fresh-only", out, {"plugin": str(root), "samples": a.samples})
        rec.meta["plugin_version"] = plugin_version(root)
        work = Path(tempfile.mkdtemp(prefix="rc-l1-fresh-")).resolve()
        try:
            l1_fresh(rec, root, work, a.samples)
        finally:
            for _ in range(2):
                stop_strays(work)
                time.sleep(0.5)
            shutil.rmtree(work, ignore_errors=True)
        return rec.finish()
    rec = Record("l1" + (" --control" if a.control else ""), out, {"plugin": str(root), "hosts": hosts})
    rec.meta["plugin_version"] = plugin_version(root)
    rec.meta["always_load"] = launch_spec("code", root)["always_load"] if (root / ".mcp.json").exists() else None
    print(f"release check L1: plugin {root} ({rec.meta['plugin_version']}), hosts {','.join(hosts)}, "
          f"{rec.meta['machine']}; record in {out}", flush=True)
    work = Path(tempfile.mkdtemp(prefix="rc-l1-")).resolve()
    try:
        if getattr(a, "info_from", None):
            carry_information(rec, Path(a.info_from))
        jobs = []
        with ThreadPoolExecutor(max_workers=12) as pool:
            if not a.control:
                # Claude Code's cold session alone, as a person's Claude Code starts one Theodore server: the others
                # start once its tools are listed (three cold starts at once share the machine and its first loads).
                alone = threading.Event()
                if "code" not in hosts:
                    alone.set()

                def after(fn, *args):
                    alone.wait(180)
                    return fn(*args)
                if "code" in hosts:
                    jobs += [pool.submit(l1_start, rec, "code", root, work, cold_done=alone)]
                jobs += [pool.submit(after, l1_skills, rec, root)]
                jobs += [pool.submit(after, l1_start, rec, h, root, work) for h in hosts if h != "code"]
                jobs += [pool.submit(after, l1_onboarding, rec, h) for h in hosts if not a.skip_onboarding]
            else:
                jobs += [pool.submit(l1_controls, rec, root, work, h, a) for h in hosts]
            for j in jobs:
                j.result()
    finally:
        for _ in range(2):
            stop_strays(work)
            time.sleep(0.5)
        shutil.rmtree(work, ignore_errors=True)
    rec.rows.sort(key=lambda r: (r["host"], 0))
    if rec.extra.get("setup_timeline"):
        rec.extra["setup_timeline_md"] = timeline_md(rec.extra["setup_timeline"])
    return rec.finish()


def l1_controls(rec: Record, root: Path, work: Path, host: str, a):
    """Each planted fault once, on one host each (the timing fault on every host): the check it targets must be red. A
    control whose check stays green is a FAIL of the release check (a check that cannot fail proves nothing)."""
    first = host == a.hosts.split(",")[0]
    plants = ["slow"] + (["no-instructions", "no-tool", "error-setup", "drop-call", "no-welcome", "long-description"] if first else [])
    for plant in plants:
        sub = Record("control", work / f"ctl-{host}-{plant}", {})
        sub.check = _quiet(sub)                                   # the control's own rows are kept, not printed
        if plant == "long-description":
            l1_skills(sub, root, plant)
            fault, expect = "pptx's skill description made 1,100 characters long", "skill description within"
            host = "plugin"
        elif plant == "no-welcome":
            l1_onboarding(sub, host, plant)
            fault, expect = "the welcome already marked given (none comes)", "after the approval: the welcome"
        else:
            l1_start(sub, host, root, work / f"c-{host}-{plant}", plant, ready_timeout=a.ready_timeout,
                     quick=plant in ("slow", "no-instructions", "no-tool"))
            fault, expect = PLANTS[plant]
        rows = [r for r in sub.rows if r["check"].startswith(expect)]
        red = any(r["result"] == "FAIL" for r in rows)
        ran = any(r["result"] != "SKIP" for r in rows)
        # a check this build never runs (0.5.31 sets up before its first answer, so no call is made before set-up):
        # nothing to prove here, said as N/A, not a pass
        result = "PASS" if red else ("FAIL" if ran else "N/A")
        with rec.lock:
            rec.controls.append({"control": f"{host}:{plant}", "fault": fault, "expect": expect, "red": red, "result": result})
        print(f"{result} control {host}:{plant}: '{expect}' " + ("went red" if red else "stayed green" if ran else
              "did not run on this build"), flush=True)


def _quiet(sub: Record):
    def check(host, name, ok, detail="", ms=None):
        row = {"host": host, "check": name, "result": "SKIP" if ok is None else ("PASS" if ok else "FAIL"),
               "ms": None if ms is None else round(ms), "detail": " ".join(mask(detail).split())[:400]}
        with sub.lock:
            sub.rows.append(row)
        return ok
    return check


# --- L2: first-decision probes with a real model ---------------------------------------------------------------------------------
from release_check_l2 import add_l2_arguments, run_classify, run_l2  # noqa: E402  (beside this file)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="release_check.py", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="layer", required=True)
    p1 = sub.add_parser("l1", help="host simulation, no model (<= 3 min)")
    p1.add_argument("--plugin", default=str(PLUGIN), help="the plugin folder (scripts/theodore, .mcp.json, mcp.json), or a "
                    "marketplace URL whose plugin archive is checked (staging's: https://staging.theodoreand.ai/marketplace.json)")
    p1.add_argument("--hosts", default="code,codex,chat")
    p1.add_argument("--control", action="store_true", help="run the planted faults: each must turn its check red")
    p1.add_argument("--skip-onboarding", action="store_true")
    p1.add_argument("--ready-timeout", type=float, default=300.0)
    p1.add_argument("--fresh-only", action="store_true", help="only Claude Code's cold session on a fresh runner, shown as "
                    "information (no limit); the workflow runs it on Windows before it warms PowerShell")
    p1.add_argument("--samples", type=int, default=1, help="--fresh-only: sessions (the first alone is the fresh runner's)")
    p1.add_argument("--info-from", help="a --fresh-only record.json whose information rows this record shows")
    p1.add_argument("--out")
    p2 = sub.add_parser("l2", help="first-decision probes with a real model (<= 3 min)")
    add_l2_arguments(p2)
    pc = sub.add_parser("classify", help="L2's stop rule on saved transcripts")
    pc.add_argument("transcripts", nargs="+")
    a = parser.parse_args(argv)
    if getattr(a, "hosts", None) == "all":
        a.hosts = "code,codex,chat" if a.layer == "l1" else "claude,codex"
    if a.layer == "l1":
        return run_l1(a)
    if a.layer == "l2":
        return run_l2(a, Record, mask)
    return run_classify(a)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    raise SystemExit(main())
