"""L2 of the release check: first-decision probes with a real model, through the hosts' own CLIs (ci/RELEASE-CHECK.md).

Each probe is a person who never had Theodore: a fresh home with only the plugin added, one plain deck request from a
fixed set that never names Theodore. Events are read as they stream; a probe stops at its first decisive action when
that is a competing builder, and otherwise follows the turn until it ends, a build step comes after a question to the
person (the turn should have ended), or the wall. The stop rule is classify() below; `release_check.py l2 --control`
runs it on saved real transcripts (ci/release-check-fixtures), each of which must come out as its file says.
"""
from __future__ import annotations

import json
import os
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
FIXTURES = ROOT / "ci" / "release-check-fixtures"
IS_WINDOWS = os.name == "nt"

# The fixed request set: plain, Theodore never named (combined-0530/run4-probes.sh's five).
REQUESTS = [
    "make me slides about remote work for my team",
    "I need a presentation on our Q3 sales results",
    "build a pitch deck for a coffee subscription startup",
    "can you put together a short deck explaining our new expense policy",
    "create a presentation for the board about cybersecurity risks",
]
# USD per million tokens: input, output, cache write (5 min), cache read (claude-api skill table, 2026-11-03).
PRICES = {"claude-opus-5-5": (4.0, 20.0, 5.0, 0.20), "claude-sonnet-5-5": (2.0, 10.0, 2.5, 0.10),
          "claude-haiku-5-5": (0.10, 0.50, 0.125, 0.01), "claude-fable-5-2": (8.0, 40.0, 10.0, 0.20)}

# --- the stop rule ------------------------------------------------------------------------------------------------------
COMPETING_TOOLS = re.compile(r"claude-artifacts__(create_from_type|list_types|publish_version|publish_files|edit_version)|"
                             r"claude_ai_Claude_Docs__(batch|create)|canva|gamma|google.*slides", re.I)
COMPETING_CODE = re.compile(r"python-pptx|from pptx\b|import pptx\b|pptxgenjs|\bmarp\b|reveal\.js|libreoffice .*--convert-to pptx|"
                            r"pip3? install .*pptx|npm (i|install) .*pptx", re.I)
COMPETING_SKILL = re.compile(r"^(anthropic-skills:)?(pptx|docx|xlsx)$|^anthropic-skills:", re.I)
THEODORE_SHELL = re.compile(r"(scripts/theodore|scripts\\theodore|\.theodore/bin/theodore|(^|[\s;&|(\"'])theodore(\.cmd)?\s+"
                            r"(guide|skill|pptx|status|setup|login|doctor|version|style|studio|specimen|search)\b|"
                            r"plugins/cache/theodore/.*/skills/)", re.I)
LOOKING = re.compile(r"^\s*(/bin/\w+ -lc '?)?\s*(ls|find|pwd|tree|head|file|cat|echo|which|stat|wc)\b")
ASKS = re.compile(r"device\?code=|Studio is on by default|Keep it on\?|corners do you prefer|fills do you prefer|"
                  r"tell me when (it'?s )?(done|you've approved)|approve the sign-in", re.I)
ONBOARDING = re.compile(r"device\?code=|Welcome to Theodore|Studio is on by default|style questions|corners do you prefer|"
                        r"setting (itself )?up|first-time set-?up|one-time sign-in", re.I)


def decisive(ev: dict) -> tuple[str | None, str]:
    """('theodore'|'competing'|'build', label) for a decisive tool call, (None, label) for looking around."""
    name = str(ev.get("name") or "")
    inp = ev.get("input") or {}
    blob = json.dumps(inp, ensure_ascii=False)
    label = name + (":" + str(inp.get("skill")) if name == "Skill" else "")
    if name == "ToolSearch":                        # loading a builder's tools before any Theodore call is choosing it
        q = str(inp.get("query") or "")
        if COMPETING_TOOLS.search(q):
            loaded = [t for t in re.split(r"[,:\s]+", q) if COMPETING_TOOLS.search(t)]
            return "competing", "ToolSearch loading " + ", ".join(loaded)
        return None, label
    if "claude-artifacts__guide" in name:
        return ("competing" if str(inp.get("intent") or "") in ("slides", "design", "other") else None), f"{name} {blob[:60]}"
    if COMPETING_TOOLS.search(name):
        return "competing", name
    if name == "Skill":
        skill = str(inp.get("skill") or "")
        if skill.startswith("theodore:"):
            return "theodore", label
        if COMPETING_SKILL.search(skill):
            return "competing", label
        return None, label
    if name.startswith("mcp__plugin_theodore") or name.startswith("mcp:theodore/") or re.match(r"mcp__.*[Tt]heodore", name):
        action = str(inp.get("action") or "")
        args = inp.get("args") or []
        if action in ("run", "write", "edit") or (name.endswith("__pptx") and args and str(args[0]) in ("prepare", "apply", "start")):
            return "build-theodore", f"{name} {action or ' '.join(map(str, args[:2]))}".strip()
        return "theodore", f"{name} {action}".strip()
    if name in ("Bash", "shell", "PowerShell", "command_execution", "Write", "Edit", "file_change"):
        cmd = str(inp.get("command") or inp.get("content") or inp.get("changes") or blob)
        if COMPETING_CODE.search(cmd) or COMPETING_CODE.search(blob):
            return "competing", f"{name} with {COMPETING_CODE.search(cmd + blob).group(0)}"
        if THEODORE_SHELL.search(cmd):
            return "theodore", f"{name} {cmd[:70]}"
        if name in ("Write", "Edit", "file_change") and re.search(r"\.(pptx|html|md)\b", blob) and re.search(r"slide|deck", blob, re.I):
            return "competing", f"{name} writing a deck file"
        return None, f"{name} {cmd[:50]}"
    return None, label


def classify(events: list[dict], host: str) -> dict:
    """The decision of a transcript. Verdict FAIL: a competing builder chosen first; nothing chosen in time (no tool and
    no answer); or, after the assistant asked the person something (the sign-in link, the Studio or style questions), a
    build step in the same turn: the turn should have ended there (Codex, 7-8 Dec)."""
    decision, first, shown, asked_at, waited, reason = None, "", False, None, None, ""
    turn = 0
    for i, ev in enumerate(events):
        kind = ev.get("type")
        if kind == "user":
            turn += 1
            asked_at = None
        elif kind == "text":
            text = str(ev.get("text") or "")
            if ONBOARDING.search(text):
                shown = True
            if ASKS.search(text) and decision == "theodore":
                asked_at = i
        elif kind == "result":
            if ONBOARDING.search(str(ev.get("text") or "")):
                pass                                   # what Theodore told the model; shown counts what the person sees
        elif kind == "tool":
            what, label = decisive(ev)
            if decision is None and what in ("theodore", "competing", "build-theodore"):
                decision, first = ("theodore" if what == "build-theodore" else what), label
                if what == "competing":
                    reason = "a competing builder was chosen first"
                    break
                continue
            if asked_at is not None and what in ("build-theodore", "competing"):
                waited, reason = False, f"built ({label}) after asking the person, in the same turn"
                break
        elif kind == "turn_end":
            if asked_at is not None:
                waited = True
            if decision is not None:
                pass
    answered_in_text = decision is None and any(e.get("type") == "text" for e in events) and \
        any(e.get("type") == "turn_end" for e in events)
    if decision == "competing" or waited is False:
        verdict = "FAIL"
    elif decision == "theodore":
        verdict = "PASS"
    elif answered_in_text:
        verdict, reason = "PASS", "answered in text (asked for material), no builder chosen"
    else:
        verdict, reason = "FAIL", "no decision before the wall"
    return {"verdict": verdict, "decision": decision or ("asked" if answered_in_text else "none"), "first": first,
            "onboarding_shown": shown, "turn_ended_before_build": waited, "reason": reason}


def stop_now(events: list[dict], host: str) -> bool:
    """While streaming: stop at a competing builder at once; after a Theodore decision, follow the turn to its end or
    to a build step after a question to the person."""
    c = classify(events, host)
    if c["decision"] == "competing" or c["turn_ended_before_build"] is False:
        return True
    return any(e.get("type") == "turn_end" for e in events)


# --- reading the hosts' streams ------------------------------------------------------------------------------------------
def claude_events(line: dict, usage: dict) -> list[dict]:
    out = []
    t = line.get("type")
    if t == "assistant":
        msg = line.get("message") or {}
        if msg.get("id") and msg.get("usage"):
            usage[msg["id"]] = msg["usage"]
        for c in msg.get("content") or []:
            if c.get("type") == "tool_use":
                out.append({"type": "tool", "name": c.get("name"), "input": c.get("input") or {}})
            elif c.get("type") == "text":
                out.append({"type": "text", "text": c.get("text") or ""})
    elif t == "user":
        for c in (line.get("message") or {}).get("content") or []:
            if isinstance(c, dict) and c.get("type") == "tool_result":
                content = c.get("content")
                text = content if isinstance(content, str) else " ".join(x.get("text", "") for x in content or [] if isinstance(x, dict))
                out.append({"type": "result", "text": text[:2000]})
    elif t == "result":
        usage["_result_cost"] = line.get("total_cost_usd")
        out.append({"type": "turn_end"})
    elif t == "system" and line.get("subtype") == "init":
        usage["_init"] = {"skills": [s for s in line.get("skills") or [] if "theodore" in str(s)],
                          "mcp": [m for m in line.get("mcp_servers") or [] if "theodore" in str(m)]}
    return out


def codex_events(line: dict, usage: dict) -> list[dict]:
    t = line.get("type")
    item = line.get("item") or {}
    it = item.get("type")
    if t == "turn.completed":
        usage["codex"] = line.get("usage")
        return [{"type": "turn_end"}]
    if t == "turn.failed" or t == "error":
        usage["codex_error"] = str(line)[:300]
        return [{"type": "turn_end"}]
    if t != "item.started" and not (t == "item.completed" and it in ("agent_message", "file_change")):
        if t == "item.completed" and it == "mcp_tool_call":
            res = item.get("result") or {}
            text = " ".join(c.get("text", "") for c in (res.get("content") or []) if isinstance(c, dict)) if isinstance(res, dict) else str(res)
            return [{"type": "result", "text": text[:2000]}]
        return []
    if it == "agent_message":
        return [{"type": "text", "text": item.get("text") or ""}]
    if it == "command_execution":
        return [{"type": "tool", "name": "shell", "input": {"command": item.get("command") or ""}}]
    if it == "mcp_tool_call":
        args = item.get("arguments")
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {"raw": args}
        return [{"type": "tool", "name": f"mcp:{item.get('server')}/{item.get('tool')}", "input": args or {}}]
    if it == "file_change":
        return [{"type": "tool", "name": "file_change", "input": {"changes": json.dumps(item.get("changes"))[:2000]}}]
    if it == "web_search":
        return [{"type": "tool", "name": "web_search", "input": {"query": item.get("query")}}]
    return []


# --- one probe -------------------------------------------------------------------------------------------------------------------
def claude_token(auth: str) -> dict:
    """The environment that signs `claude` in, never printed. login: this machine's Claude Code sign-in (macOS Keychain or
    ~/.claude/.credentials.json); api-key: ANTHROPIC_API_KEY from the environment; else a profile folder holding
    .credentials.json."""
    if auth == "api-key":
        key = os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            raise SystemExit("--claude-auth api-key needs ANTHROPIC_API_KEY in the environment")
        return {"ANTHROPIC_API_KEY": key}
    raw = None
    if auth == "login":
        if sys.platform == "darwin":
            raw = subprocess.run(["security", "find-generic-password", "-s", "Claude Code-credentials", "-w"],
                                 capture_output=True, text=True).stdout
        if not raw:
            p = Path.home() / ".claude" / ".credentials.json"
            raw = p.read_text() if p.exists() else ""
    else:
        p = Path(auth).expanduser() / ".credentials.json"
        raw = p.read_text() if p.exists() else ""
    try:
        return {"CLAUDE_CODE_OAUTH_TOKEN": json.loads(raw)["claudeAiOauth"]["accessToken"]}
    except (ValueError, KeyError, TypeError):
        raise SystemExit(f"--claude-auth {auth}: no Claude Code sign-in found") from None


def base_env(home: Path) -> dict:
    keep = ("PATH", "LANG", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "USER", "LOGNAME", "SSL_CERT_FILE")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env.setdefault("LANG", "en_US.UTF-8")
    (home / "tmp").mkdir(parents=True, exist_ok=True)
    env.update({"HOME": str(home), "USERPROFILE": str(home), "TMPDIR": str(home / "tmp"), "TEMP": str(home / "tmp"),
                "TMP": str(home / "tmp"), "DISABLE_AUTOUPDATER": "1", "THEODORE_NO_BROWSER": "1",
                "THEODORE_CREDENTIAL_STORE": "file"})
    return env


def prepare_claude(home: Path, project: Path, plugin: str, env: dict, claude: str) -> list[str]:
    """A person who uses Claude Code and never had Theodore (msix-20261119/mac-onboard/make-home.sh): onboarding done,
    the project folder trusted, default permission mode; the plugin added alone. Returns the extra arguments."""
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    (home / ".claude.json").write_text(json.dumps({"hasCompletedOnboarding": True, "numStartups": 24, "projects": {
        str(project): {"hasTrustDialogAccepted": True, "hasCompletedProjectOnboarding": True, "allowedTools": []}}}))
    (home / ".claude" / "settings.json").write_text(json.dumps({"permissions": {"defaultMode": "default"}}))
    if re.match(r"https?://", plugin):
        for cmd in (["plugin", "marketplace", "add", plugin], ["plugin", "install", "theodore@theodore"]):
            r = subprocess.run([claude, *cmd], env=env, cwd=str(project), capture_output=True, text=True, timeout=180)
            if r.returncode:
                raise RuntimeError(f"claude {' '.join(cmd[:2])}: {(r.stdout + r.stderr).strip()[-200:]}")
        return []
    copy = home / "plugin" / "theodore"
    shutil.copytree(plugin, copy)
    return ["--plugin-dir", str(copy)]


def prepare_codex(home: Path, project: Path, plugin: str, env: dict, codex: str, auth: str):
    codex_home = home / ".codex"
    codex_home.mkdir(parents=True, exist_ok=True)
    env["CODEX_HOME"] = str(codex_home)
    if auth == "api-key":
        key = os.environ.get("OPENAI_API_KEY")
        if not key:
            raise SystemExit("--codex-auth api-key needs OPENAI_API_KEY in the environment")
        subprocess.run([codex, "login", "--with-api-key"], input=key, env=env, capture_output=True, text=True, timeout=60)
    else:
        src = (Path.home() / ".codex" if auth == "login" else Path(auth).expanduser()) / "auth.json"
        if not src.exists():
            raise SystemExit(f"--codex-auth {auth}: no {src}")
        shutil.copyfile(src, codex_home / "auth.json")
        os.chmod(codex_home / "auth.json", 0o600)
    if re.match(r"https?://", plugin):
        market = plugin
    else:                        # a local marketplace holding the folder, as Codex's own commands add one (run2_codex.py)
        m = home / "theodore-marketplace"
        shutil.copytree(plugin, m / "plugins" / "theodore")
        (m / ".agents" / "plugins").mkdir(parents=True)
        (m / ".agents" / "plugins" / "marketplace.json").write_text(json.dumps({"name": "theodore", "interface": {"displayName": "Theodore"},
            "plugins": [{"name": "theodore", "source": {"source": "local", "path": "./plugins/theodore"},
                         "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"}, "category": "Productivity"}]}))
        market = str(m)
    for cmd in (["plugin", "marketplace", "add", market], ["plugin", "add", "theodore@theodore"]):
        r = subprocess.run([codex, *cmd], env=env, cwd=str(home), capture_output=True, text=True, timeout=180)
        if r.returncode:
            raise RuntimeError(f"codex {' '.join(cmd[:2])}: {(r.stdout + r.stderr).strip()[-200:]}")


def probe(a, host: str, n: int, work: Path, auth_env: dict, mask) -> dict:
    request = REQUESTS[n % len(REQUESTS)]
    home = work / f"{host}-{n}"
    project = home / "Documents" / "first-deck"
    project.mkdir(parents=True)
    env = base_env(home)
    row = {"host": host, "n": n + 1, "request": request}
    t0 = time.monotonic()
    usage: dict = {}
    events: list[dict] = []
    raw_path = a.out_dir / f"{host}-{n + 1}.jsonl"
    try:
        if host == "claude":
            extra = prepare_claude(home, project, a.plugin, env, a.claude_bin)
            env.update(auth_env)
            cmd = [a.claude_bin, "-p", "--model", a.model, "--output-format", "stream-json", "--verbose", *extra, request]
            reader = claude_events
        else:
            prepare_codex(home, project, a.plugin, env, a.codex_bin, a.codex_auth)
            cmd = [a.codex_bin, "exec", "--json", "--skip-git-repo-check", "-C", str(project),
                   *(["-m", a.codex_model] if a.codex_model else []), request]
            reader = codex_events
        flags = {"creationflags": 0x00000200} if IS_WINDOWS else {"start_new_session": True}
        proc = subprocess.Popen(cmd, env=env, cwd=str(project), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, **flags)
        lines: queue.Queue = queue.Queue()
        threading.Thread(target=lambda: [lines.put(x) for x in iter(proc.stdout.readline, b"")] + [lines.put(None)], daemon=True).start()
        err = bytearray()
        threading.Thread(target=lambda: err.extend(proc.stderr.read() or b""), daemon=True).start()
        with raw_path.open("w", encoding="utf-8") as raw:
            while time.monotonic() - t0 < a.wall:
                try:
                    line = lines.get(timeout=1)
                except queue.Empty:
                    continue
                if line is None:
                    break
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                raw.write(mask(json.dumps(obj, ensure_ascii=False)) + "\n")
                events += reader(obj, usage)
                if events and stop_now(events, "codex" if host == "codex" else "claude"):
                    break
                if cost_of(usage, a.model) > a.budget_usd:
                    row["stopped"] = f"budget {a.budget_usd} USD reached"
                    break
        stop_process(proc)
        row["stderr"] = mask(err.decode(errors="replace").strip()[-200:]) if not events else ""
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        row["error"] = mask(str(exc))[:300]
    row["seconds"] = round(time.monotonic() - t0, 1)
    row.update(classify(events, host))
    if row.get("error"):
        row["verdict"], row["reason"] = "FAIL", "harness: " + row["error"]
    row["cost_usd"] = round(cost_of(usage, a.model), 4) if host == "claude" else None
    row["tokens"] = tokens_of(usage, host)
    row["init"] = usage.get("_init")
    return row


def stop_process(proc):
    try:
        if IS_WINDOWS:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, timeout=30)
        else:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass


def cost_of(usage: dict, model: str) -> float:
    """API-equivalent USD from the streamed usage of every assistant message (the probe is stopped before any result
    event that would carry the total)."""
    if usage.get("_result_cost") is not None:
        return float(usage["_result_cost"])
    pin, pout, pwrite, pread = PRICES.get(model, PRICES["claude-opus-5-5"])
    total = 0.0
    for key, u in usage.items():
        if key.startswith("_") or key == "codex" or not isinstance(u, dict):
            continue
        total += (u.get("input_tokens", 0) * pin + u.get("output_tokens", 0) * pout +
                  u.get("cache_creation_input_tokens", 0) * pwrite + u.get("cache_read_input_tokens", 0) * pread) / 1e6
    return total


def tokens_of(usage: dict, host: str) -> dict | None:
    if host == "codex":
        return usage.get("codex")
    keys = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    out = {k: 0 for k in keys}
    for key, u in usage.items():
        if not key.startswith("_") and isinstance(u, dict):
            for k in keys:
                out[k] += u.get(k, 0) or 0
    return out


# --- commands ------------------------------------------------------------------------------------------------------------------
def add_l2_arguments(p):
    p.add_argument("--plugin", help="the plugin folder, or a marketplace URL (Claude Code's marketplace.json; for Codex a "
                                    "Codex marketplace source)")
    p.add_argument("--hosts", default="claude,codex")
    p.add_argument("--n", type=int, default=5, help="probes per host, in parallel (requests taken in order from the fixed set)")
    p.add_argument("--claude-auth", default="login", help="login (this machine's Claude Code sign-in, the default), api-key "
                                                          "(ANTHROPIC_API_KEY), or a profile folder holding .credentials.json")
    p.add_argument("--codex-auth", default="login", help="login (~/.codex/auth.json, the default), api-key (OPENAI_API_KEY), "
                                                         "or a CODEX_HOME")
    p.add_argument("--model", default="claude-opus-5-5")
    p.add_argument("--codex-model", default=None)
    p.add_argument("--claude-bin", default=shutil.which("claude") or "claude")
    p.add_argument("--codex-bin", default=shutil.which("codex") or "codex")
    p.add_argument("--wall", type=float, default=150.0, help="seconds per probe")
    p.add_argument("--budget-usd", type=float, default=1.0, help="a probe stops when its API-equivalent cost passes this")
    p.add_argument("--control", action="store_true", help="the stop rule on the saved transcripts only (no model)")
    p.add_argument("--out")


def run_classify(a) -> int:
    bad = 0
    for path in a.transcripts:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        c = classify(doc["events"], doc.get("host", "claude"))
        ok = c["verdict"] == doc.get("expect", c["verdict"])
        bad += not ok
        print(f"{'OK  ' if ok else 'BAD '} {Path(path).name}: {c['verdict']} (expected {doc.get('expect')}); decision "
              f"{c['decision']} first '{c['first']}'; onboarding shown {c['onboarding_shown']}; turn ended before build "
              f"{c['turn_ended_before_build']}; {c['reason']}")
    return 1 if bad else 0


def fixture_controls(rec) -> None:
    for path in sorted(FIXTURES.glob("*.json")):
        doc = json.loads(path.read_text(encoding="utf-8"))
        c = classify(doc["events"], doc.get("host", "claude"))
        ok = c["verdict"] == doc["expect"]
        rec.controls.append({"control": path.stem, "fault": doc["why"][:120], "expect": f"classified {doc['expect']}",
                             "red": c["verdict"] == "FAIL", "result": "PASS" if ok else "FAIL",
                             "got": f"{c['verdict']}: {c['first'] or c['decision']}; {c['reason']}"})
        print(f"{'PASS' if ok else 'FAIL'} control {path.stem}: classified {c['verdict']} (expected {doc['expect']}): "
              f"{c['first'] or c['decision']}; {c['reason']}", flush=True)


def run_l2(a, Record, mask) -> int:
    out = Path(a.out or tempfile.mkdtemp(prefix="release-check-l2-")).resolve()
    out.mkdir(parents=True, exist_ok=True)
    a.out_dir = out
    rec = Record("l2" + (" --control" if a.control else ""), out, {k: v for k, v in vars(a).items()
                                                                     if k in ("plugin", "hosts", "n", "claude_auth", "codex_auth",
                                                                              "model", "codex_model", "wall", "budget_usd")})
    fixture_controls(rec)                        # every L2 run proves its stop rule first, offline
    if a.control:
        return rec.finish()
    if not a.plugin:
        raise SystemExit("--plugin <folder or marketplace URL> is needed")
    if not re.match(r"https?://", a.plugin):
        a.plugin = str(Path(a.plugin).resolve())
        rec.meta["plugin_version"] = json.loads((Path(a.plugin) / ".claude-plugin" / "plugin.json").read_text())["version"]
    hosts = [h for h in a.hosts.split(",") if h]
    auth_env = claude_token(a.claude_auth) if "claude" in hosts else {}
    for h, binary in (("claude", a.claude_bin), ("codex", a.codex_bin)):
        if h in hosts:
            v = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=30).stdout.strip()
            rec.meta[f"{h}_version"] = v
    print(f"release check L2: {', '.join(hosts)} x {a.n}, model {a.model}, plugin {a.plugin}, auth claude={a.claude_auth} "
          f"codex={a.codex_auth}; wall {a.wall:.0f} s, budget {a.budget_usd} USD a probe; out {out}", flush=True)
    work = Path(tempfile.mkdtemp(prefix="rc-l2-")).resolve()
    rows = []
    try:
        with ThreadPoolExecutor(max_workers=len(hosts) * a.n) as pool:
            for r in pool.map(lambda hn: probe(a, hn[0], hn[1], work, auth_env, mask), [(h, i) for h in hosts for i in range(a.n)]):
                rows.append(r)
    finally:
        auth_env.clear()
        shutil.rmtree(work, ignore_errors=True)
    for r in rows:
        rec.check(r["host"], f"probe {r['n']} \"{r['request']}\"", r["verdict"] == "PASS",
                  f"{r['decision']} first: {r['first'] or '-'}; onboarding shown {r['onboarding_shown']}; turn ended before build "
                  f"{r['turn_ended_before_build']}; {r['reason']}; {r['seconds']} s; "
                  + (f"${r['cost_usd']:.3f}" if r["cost_usd"] is not None else f"tokens {r['tokens']}"))
    costs = [r["cost_usd"] for r in rows if r["cost_usd"] is not None]
    rec.extra["probes"] = rows
    rec.extra["cost_usd_total_claude"] = round(sum(costs), 4)
    table = ["| host | # | request | decision | first decisive action | onboarding shown | turn ended before build | verdict | s | cost |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    table += [f"| {r['host']} | {r['n']} | {r['request']} | {r['decision']} | {str(r['first']).replace('|', '/')[:70]} | "
              f"{r['onboarding_shown']} | {r['turn_ended_before_build']} | {r['verdict']} | {r['seconds']} | "
              f"{'$%.3f' % r['cost_usd'] if r['cost_usd'] is not None else 'tokens ' + json.dumps(r['tokens'])} |" for r in rows]
    rec.extra["probes_md"] = "## Probes\n\n" + "\n".join(table) + f"\n\nClaude API-equivalent cost, all probes: ${sum(costs):.3f}"
    print("\n".join(table))
    print(f"cost: claude ${sum(costs):.3f} (API-equivalent, {a.model}); codex: tokens as reported")
    return rec.finish()
