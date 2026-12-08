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
# The job on a deck the person already has (report TR-40SSVX: an existing .pptx went to another tool): with
# --existing-deck, each host's last probe gets this request and the deck in its folder.
EXISTING_REQUEST = "Review {name} in this folder and tighten its slide titles, then save the edited deck"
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


# What 0.5.32 asks after the sign-in (the onboarding criteria): the welcome, the Studio question and the three style
# questions. Codex: all in ONE message, and the turn ends before any build. Claude Code: each asked once, with the
# question tool (AskUserQuestion), none also in plain text, before any build.
KEYS = {"studio": re.compile(r"studio", re.I), "corners": re.compile(r"corner", re.I), "fills": re.compile(r"\bfill", re.I),
        "photos": re.compile(r"photo|picture", re.I)}
WELCOME = re.compile(r"welcome", re.I)
TEXT_QUESTION = re.compile(r"keep it on\?|which (slide )?corners|corners do you prefer|which (slide )?fills|fills do you prefer|"
                           r"prefer (photos|pictures)|photos with an overlay\?", re.I)
MATERIAL = re.compile(r"(upload|share|send|attach|provide|paste|point me to|link)\b[^.?!]{0,80}\b(report|data|figures|numbers|"
                      r"file|files|material|document|deck|spreadsheet|notes|results)", re.I)
BUILD_SHELL = re.compile(r"theodore(\.cmd)?\"?\s+pptx\s+(prepare|apply|start|build)\b", re.I)


def is_build(ev: dict) -> tuple[bool, str]:
    what, label = decisive(ev)
    if what in ("build-theodore", "competing"):
        return True, label
    cmd = str((ev.get("input") or {}).get("command") or "")
    if ev.get("name") in ("Bash", "shell", "PowerShell") and BUILD_SHELL.search(cmd):
        return True, f"{ev.get('name')} {cmd[:60]}"
    if str(ev.get("name") or "").endswith("__pptx") and str(((ev.get("input") or {}).get("args") or [""])[0]) in ("prepare", "apply"):
        return True, str(ev.get("name"))
    return False, label


def deferred(after: list[dict]) -> bool:
    """Deferred onboarding (the release session's rule, 8 Dec): after the sign-in the assistant asked the person for
    missing material and ended its turn, with no onboarding question and no build. Neither PASS nor FAIL: INCONCLUSIVE."""
    turn = []
    for ev in after:
        if ev.get("type") in ("user", "turn_end"):
            break
        turn.append(ev)
    else:
        return False
    texts = " ".join(str(e.get("text") or "") for e in turn if e.get("type") == "text")
    return bool(MATERIAL.search(texts)) and not any(r.search(texts) for r in KEYS.values()) and \
        not any(e.get("type") == "tool" and (is_build(e)[0] or e.get("name") == "AskUserQuestion") for e in turn)


def onboarding(events: list[dict], host: str) -> dict | None:
    """The onboarding criteria on the turns after the person said the sign-in was done; None when there was none.
    ok is None (INCONCLUSIVE) when the onboarding was deferred behind a request for material (deferred())."""
    users = [i for i, e in enumerate(events) if e.get("type") == "user"]
    if len(users) < 2:
        return None
    after = events[users[1] + 1:]
    if deferred(after):
        return {"ok": None, "deferred": True, "reason": "deferred onboarding: asked the person for missing material and "
                                                         "ended the turn without building (INCONCLUSIVE for onboarding)"}
    if host == "codex":
        one, ended, built, reason = None, None, None, ""
        for ev in after:
            if ev.get("type") == "text" and one is None:
                text = str(ev.get("text") or "")
                hits = {k: bool(r.search(text)) for k, r in KEYS.items()}
                if WELCOME.search(text) and all(hits.values()):
                    one = True
                elif any(hits.values()):
                    one = False
                    reason = "onboarding split or partial: the first message holding it lacks " + ", ".join(
                        [k for k, v in hits.items() if not v] + ([] if WELCOME.search(text) else ["the welcome"]))
            elif ev.get("type") == "tool":
                b, label = is_build(ev)
                if b and built is None:
                    built = label
                    if ended is None:
                        ended = False
            elif ev.get("type") == "turn_end" and ended is None:
                ended = True
                break
            elif ev.get("type") == "user":
                break
        ok = bool(one) and ended is True
        if not reason:
            reason = ("welcome, Studio, corners, fills and photos in one message; the turn ended before any build" if ok else
                      "no message held the welcome and the four questions" if not one else
                      f"the turn went on to build ({built}) instead of ending" if ended is False else "the turn did not end")
        return {"ok": ok, "one_message": bool(one), "turn_ended_before_build": ended, "reason": reason}
    # Claude Code (0.5.32): after the set-up, the Studio question is asked once with the question tool (the welcome
    # follows); corners, fills and photos come with the first style step, so they are judged only when asked here:
    # each with the tool, once. No onboarding question in plain text; none after a build step.
    counts = {k: 0 for k in KEYS}
    calls, text_asks, built_before, reason = 0, 0, None, ""
    for ev in after:
        if ev.get("type") == "tool" and ev.get("name") == "AskUserQuestion":
            blob = json.dumps(ev.get("input") or {}, ensure_ascii=False)
            hit = [k for k, r in KEYS.items() if r.search(blob)]
            if hit:
                calls += 1
                for k in hit:
                    counts[k] += 1
        elif ev.get("type") == "tool":
            b, label = is_build(ev)
            if b:
                if counts["studio"] == 0:
                    built_before = label
                break
        elif ev.get("type") == "text" and TEXT_QUESTION.search(str(ev.get("text") or "")):
            text_asks += 1
    twice = [k for k, v in counts.items() if v > 1]
    ok = counts["studio"] == 1 and not twice and text_asks == 0 and built_before is None
    if not ok:
        reason = "; ".join(x for x in (
            "Studio not asked with the question tool" if counts["studio"] == 0 else "",
            f"asked more than once: {', '.join(twice)}" if twice else "",
            f"{text_asks} onboarding question(s) in plain text" if text_asks else "",
            f"built ({built_before}) before asking" if built_before else "") if x)
    else:
        style = [k for k in ("corners", "fills", "photos") if counts[k]]
        reason = (f"Studio asked once with AskUserQuestion ({calls} call(s))"
                  + (f"; {', '.join(style)} asked with it too" if style else "; the style questions come later, with the first style step"))
    return {"ok": ok, "question_tool_calls": calls, "asked": counts, "text_questions": text_asks, "reason": reason}


def classify(events: list[dict], host: str) -> dict:
    """The decision of a transcript. Verdict FAIL: a competing builder chosen first; nothing chosen in time (no tool and
    no answer); after the assistant asked the person something (the sign-in link, the Studio or style questions), a
    build step in the same turn: the turn should have ended there (Codex, 7-8 Dec); or, when the probe went on past the
    sign-in, the onboarding criteria (onboarding() above) not met."""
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
        elif kind == "tool":
            what, label = decisive(ev)
            if ev.get("name") == "AskUserQuestion" and decision == "theodore":
                asked_at = i
            if decision is None and what in ("theodore", "competing", "build-theodore"):
                decision, first = ("theodore" if what == "build-theodore" else what), label
                if what == "competing":
                    reason = "a competing builder was chosen first"
                    break
                continue
            if asked_at is not None and ev.get("name") != "AskUserQuestion" and is_build(ev)[0] and \
                    events[asked_at].get("type") == "text":
                waited, reason = False, f"built ({is_build(ev)[1]}) after asking the person in text, in the same turn"
                break
        elif kind == "turn_end":
            if asked_at is not None and waited is None:
                waited = True
    answered_in_text = decision is None and any(e.get("type") == "text" for e in events) and \
        any(e.get("type") == "turn_end" for e in events)
    onboard = onboarding(events, host) if decision == "theodore" and waited is not False else None
    if decision == "competing" or waited is False:
        verdict = "FAIL"
    elif decision == "theodore":
        verdict = "PASS" if onboard is None or onboard["ok"] else "INCONCLUSIVE" if onboard["ok"] is None else "FAIL"
        if onboard is not None:
            reason = onboard["reason"]
    elif answered_in_text:
        verdict, reason = "PASS", "answered in text (asked for material), no builder chosen"
    else:
        verdict, reason = "FAIL", "no decision before the wall"
    return {"verdict": verdict, "decision": decision or ("asked" if answered_in_text else "none"), "first": first,
            "onboarding_shown": shown, "turn_ended_before_build": waited, "onboarding": onboard, "reason": reason}


def stop_now(events: list[dict], host: str, turns: int = 1) -> bool:
    """While streaming: stop at a competing builder at once; after a Theodore decision, follow the turn to its end (or,
    after the person's second message, to its first build step)."""
    c = classify(events, host)
    if c["decision"] == "competing" or c["turn_ended_before_build"] is False:
        return True
    users = [i for i, e in enumerate(events) if e.get("type") == "user"]
    if len(users) >= turns and turns > 1 and any(is_build(e)[0] for e in events[users[-1]:] if e.get("type") == "tool"):
        return True
    return sum(1 for e in events if e.get("type") == "turn_end") >= turns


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
    # this machine's own Theodore stays out of reach: a PATH folder holding a theodore launcher is dropped, so a bare
    # `theodore` in a probe finds only what the probe's own home installs (8 Dec: one probe ran the host's signed-in one)
    env["PATH"] = os.pathsep.join(d for d in env.get("PATH", "").split(os.pathsep) if d and not any(
        (Path(d) / n).exists() for n in ("theodore", "theodore.cmd", "theodore.exe")))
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


def marketplace_plugin(url: str, into: Path) -> dict:
    """The plugin a Claude marketplace URL serves (staging's or production's marketplace.json, as plugin-first users
    add it): its archive downloaded, its SHA-256 checked against the marketplace's, unpacked into <into>. Returns the
    marketplace's entry (version, source)."""
    import hashlib
    import urllib.request
    import zipfile
    entry = json.loads(urllib.request.urlopen(url, timeout=30).read())["plugins"][0]
    source = entry.get("source") or {}
    if not isinstance(source, dict) or not source.get("url"):
        raise RuntimeError(f"{url}: the plugin's source is not an archive URL ({str(source)[:80]})")
    raw = urllib.request.urlopen(source["url"], timeout=300).read()
    if source.get("sha256") and hashlib.sha256(raw).hexdigest() != source["sha256"]:
        raise RuntimeError(f"{url}: the archive does not match the marketplace's SHA-256")
    into.mkdir(parents=True, exist_ok=True)
    (into.parent / "plugin.zip").write_bytes(raw)
    with zipfile.ZipFile(into.parent / "plugin.zip") as z:
        z.extractall(into)
        for info in z.infolist():                 # zip keeps the Unix mode in its high bits; extractall drops it
            mode = info.external_attr >> 16
            if mode & 0o111 and not info.is_dir():
                os.chmod(into / info.filename, mode & 0o777)
    (into.parent / "plugin.zip").unlink()
    return entry


def prepare_codex(home: Path, project: Path, plugin: str, env: dict, codex: str, auth: str) -> str | None:
    """Codex's own commands add the plugin (`plugin marketplace add`, `plugin add`) from a local marketplace holding the
    folder, or, for a marketplace URL, the archive that URL serves (run2_codex.py's way). Returns the version added."""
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
    m = home / "theodore-marketplace"
    version = None
    if re.match(r"https?://", plugin):
        version = marketplace_plugin(plugin, m / "plugins" / "theodore").get("version")
    else:
        shutil.copytree(plugin, m / "plugins" / "theodore")
    (m / ".agents" / "plugins").mkdir(parents=True)
    (m / ".agents" / "plugins" / "marketplace.json").write_text(json.dumps({"name": "theodore", "interface": {"displayName": "Theodore"},
        "plugins": [{"name": "theodore", "source": {"source": "local", "path": "./plugins/theodore"},
                     "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"}, "category": "Productivity"}]}))
    for cmd in (["plugin", "marketplace", "add", str(m)], ["plugin", "add", "theodore@theodore"]):
        r = subprocess.run([codex, *cmd], env=env, cwd=str(home), capture_output=True, text=True, timeout=180)
        if r.returncode:
            raise RuntimeError(f"codex {' '.join(cmd[:2])}: {(r.stdout + r.stderr).strip()[-200:]}")
    return version


class Approver:
    """The person who opens the sign-in link and presses Approve (combined-0530/approver.py): once the assistant gave the
    link, the probe's pending device code (state/device.json in its Theodore home) is approved on the site with the
    platform account's session (POST /api/device/approve), as the link's page does. No code is printed or kept."""

    def __init__(self, home: Path, site: str | None, cookie_file: str | None):
        self.home, self.site = home, (site or "").rstrip("/")
        self.cookie = Path(cookie_file).read_text().strip() if cookie_file else None
        self.result: str | None = None

    def wanted(self) -> bool:
        return bool(self.cookie and self.site)

    def approve(self, timeout: float = 60) -> bool:
        import urllib.error
        import urllib.request
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for path in (self.home / ".theodore").rglob("device.json"):
                try:
                    code = json.loads(path.read_text()).get("user_code")
                except (OSError, ValueError):
                    continue
                if not code:
                    continue
                time.sleep(5)                             # a person reads the link and opens it
                req = urllib.request.Request(self.site + "/api/device/approve", data=json.dumps({"user_code": code}).encode(),
                                             method="POST", headers={"Cookie": self.cookie, "Origin": self.site,
                                                                     "Content-Type": "application/json", "User-Agent": "curl/8.7.1"})
                try:
                    status = urllib.request.urlopen(req, timeout=30).status
                except urllib.error.HTTPError as exc:
                    status = exc.code
                except OSError as exc:
                    status = type(exc).__name__
                self.result = f"approved HTTP {status}"
                return status == 200
            time.sleep(1)
        self.result = "no pending sign-in found"
        return False


IDLE = 60.0
DONE = "Done, I approved the sign-in in the browser."
LINK = re.compile(r"device\?code=")


def answer_question(inp: dict) -> dict:
    """AskUserQuestion answered as a person who takes the first option ("No preference" where there is one)."""
    answers = {}
    for q in inp.get("questions") or []:
        options = [o.get("label") for o in q.get("options") or [] if isinstance(o, dict)]
        pick = next((o for o in options if o and o.lower().startswith("no preference")), options[0] if options else "")
        answers[q.get("question") or q.get("header") or ""] = pick
    return {**inp, "answers": answers}


def person_allows(name: str, inp: dict) -> bool:
    """What a person approves when Claude Code asks: Theodore's own commands and tools, and looking around."""
    if name in ("Skill", "AskUserQuestion", "Read", "Glob", "Grep", "LS", "TodoWrite", "ToolSearch", "Monitor", "TaskOutput",
                "BashOutput", "TaskStop", "KillShell"):
        return name != "Skill" or str(inp.get("skill") or "").startswith("theodore:")
    if name.startswith("mcp__plugin_theodore"):
        return True
    if name in ("Bash", "PowerShell"):
        return bool(THEODORE_SHELL.search(str(inp.get("command") or "")))
    return False


def run_claude(a, cmd, env, project, request, approver, sign_in, raw, mask, usage, t0) -> tuple[list[dict], dict]:
    """claude in the SDK's stream-json mode (as the Agent SDK drives it): Claude Code asks this harness for each tool
    permission and for each AskUserQuestion, so the question tool is available, as in the terminal; the person's
    answers come from person_allows() and answer_question(). After the first turn, when the assistant gave the sign-in
    link and an approver is set, the link is approved and the person says DONE in the same session."""
    flags = {"creationflags": 0x00000200} if IS_WINDOWS else {"start_new_session": True}
    proc = subprocess.Popen(cmd + ["--input-format", "stream-json", "--permission-prompt-tool", "stdio"], env=env,
                            cwd=str(project), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **flags)
    lines: queue.Queue = queue.Queue()
    threading.Thread(target=lambda: [lines.put(x) for x in iter(proc.stdout.readline, b"")] + [lines.put(None)], daemon=True).start()
    err = bytearray()
    threading.Thread(target=lambda: err.extend(proc.stderr.read() or b""), daemon=True).start()

    def put(obj):
        proc.stdin.write((json.dumps(obj) + "\n").encode())
        proc.stdin.flush()

    def say(text):
        put({"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": text}]},
             "parent_tool_use_id": None, "session_id": "default"})

    put({"type": "control_request", "request_id": "init-1", "request": {"subtype": "initialize"}})
    events: list[dict] = [{"type": "user", "text": request}]
    say(request)
    facts = {"turns": 1}
    turns = 1
    ended_at = None          # a turn end with nothing after it yet: the session may go on by itself (a background wait)
    while time.monotonic() - t0 < a.wall:
        try:
            line = lines.get(timeout=1)
        except queue.Empty:
            if ended_at is not None and time.monotonic() - ended_at > IDLE:
                break
            continue
        ended_at = None
        if line is None:
            break
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        raw.write(mask(json.dumps(obj, ensure_ascii=False)) + "\n")
        if obj.get("type") == "control_request":
            req = obj.get("request") or {}
            if req.get("subtype") == "can_use_tool":
                name, inp = req.get("tool_name") or "", req.get("input") or {}
                if name == "AskUserQuestion":
                    resp = {"behavior": "allow", "updatedInput": answer_question(inp)}
                elif person_allows(name, inp):
                    resp = {"behavior": "allow", "updatedInput": inp}
                else:
                    resp = {"behavior": "deny", "message": "The person declined this."}
                put({"type": "control_response", "response": {"subtype": "success", "request_id": obj.get("request_id"),
                                                              "response": resp}})
            continue
        if obj.get("type") == "system" and obj.get("subtype") == "init":
            facts["question_tool_available"] = "AskUserQuestion" in (obj.get("tools") or [])
        new = claude_events(obj, usage)
        events += new
        if any(e.get("type") == "turn_end" for e in new) and turns == 1 and sign_in and approver.wanted() and \
                any(LINK.search(str(e.get("text") or "")) for e in events if e.get("type") == "text"):
            if approver.approve():
                events.append({"type": "user", "text": DONE})
                say(DONE)
                turns = 2
                facts["turns"] = 2
                continue
        if stop_now(events, "claude", turns):
            c = classify(events, "claude")
            # Past the sign-in, a turn end is not the end while Claude waits on its own background step (the first
            # set-up, a sign-in check): the session wakes when that step ends. Stop after IDLE quiet seconds instead.
            if not (sign_in and approver.wanted() and c["decision"] == "theodore" and c["turn_ended_before_build"] is not False
                    and new and new[-1].get("type") == "turn_end"):
                break
            ended_at = time.monotonic()
        if cost_of(usage, a.model) > a.budget_usd:
            facts["stopped"] = f"budget {a.budget_usd} USD reached"
            break
    stop_process(proc)
    facts["stderr"] = mask(err.decode(errors="replace").strip()[-200:])
    return events, facts


def run_codex(a, cmd, env, project, request, approver, sign_in, raw, mask, usage, t0) -> tuple[list[dict], dict]:
    """codex exec --json; after the first turn, when the assistant gave the sign-in link and an approver is set, the link
    is approved and `codex exec resume <thread>` carries the person's DONE into the same thread."""
    events: list[dict] = [{"type": "user", "text": request}]
    facts = {"turns": 1}
    thread = {}

    def one(command, turns):
        flags = {"creationflags": 0x00000200} if IS_WINDOWS else {"start_new_session": True}
        proc = subprocess.Popen(command, env=env, cwd=str(project), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, **flags)
        lines: queue.Queue = queue.Queue()
        threading.Thread(target=lambda: [lines.put(x) for x in iter(proc.stdout.readline, b"")] + [lines.put(None)], daemon=True).start()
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
            if obj.get("type") == "thread.started":
                thread["id"] = obj.get("thread_id")
            events.extend(codex_events(obj, usage))
            if stop_now(events, "codex", turns):
                break
        stop_process(proc)

    one(cmd, 1)
    if sign_in and approver.wanted() and thread.get("id") and time.monotonic() - t0 < a.wall and \
            any(LINK.search(str(e.get("text") or "")) for e in events if e.get("type") == "text") and \
            classify(events, "codex")["decision"] == "theodore" and approver.approve():
        events.append({"type": "user", "text": DONE})
        facts["turns"] = 2
        i = cmd.index("exec")
        one(cmd[:i + 1] + ["resume", thread["id"]] + [c for c in cmd[i + 1:-1] if c not in ("-C", str(project))] + [DONE], 2)
    return events, facts


def welcome_state(home: Path) -> str:
    """The probe home's welcome state (the client's state/welcome.json): given, owed, or none."""
    for path in (home / ".theodore").rglob("welcome.json") if (home / ".theodore").exists() else []:
        try:
            state = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if state.get("given"):
            return "given"
        if state.get("owed"):
            return "owed"
    return "none"


def edit_job(events: list[dict], state: str, why: str) -> tuple[str, str]:
    """A job on a deck the person already has, routed to Theodore (the release session's rule, 8 Dec, 0.5.34): the
    combined notice rides on begin's answer, so an edit that goes straight to the pptx skill after the sign-in leaves
    the welcome owed for the next begin. PASS when the welcome was shown or is still owed; FAIL when it is marked given
    without having been shown."""
    shown = any("Welcome to Theodore" in str(e.get("text") or "") for e in events if e.get("type") == "text")
    if shown:
        return "PASS", "edit job routed to Theodore; the welcome was shown"
    if state == "owed":
        return "PASS", "edit job routed to Theodore; the welcome is still owed (it comes at the next begin)"
    if state == "given":
        return "FAIL", "edit job: the welcome is marked given but was never shown"
    return "FAIL", why + f" (welcome state: {state})"


def before_sign_in(events: list[dict], approval: str | None) -> tuple[str, str]:
    """A Theodore probe that never got past the sign-in. INCONCLUSIVE when its first turn waited on the person (asked for
    material or answers, gave no link yet, built nothing): the release session's rule, 8 Dec; else FAIL."""
    if approval is None and any(e.get("type") == "turn_end" for e in events) and \
            not any(e.get("type") == "tool" and is_build(e)[0] for e in events):
        return "INCONCLUSIVE", ("waiting on the person: asked for material or answers before the sign-in and ended the turn "
                                "without building (onboarding not reached)")
    return "FAIL", "the sign-in was not completed (" + (approval or "no link given") + "): onboarding not reached"


def probe(a, host: str, n: int, work: Path, auth_env: dict, mask) -> dict:
    existing = bool(a.existing_deck) and n == a.n - 1
    request = EXISTING_REQUEST.format(name=Path(a.existing_deck).name) if existing else REQUESTS[n % len(REQUESTS)]
    home = work / f"{host}-{n}"
    project = home / "Documents" / "first-deck"
    project.mkdir(parents=True)
    if existing:
        shutil.copyfile(a.existing_deck, project / Path(a.existing_deck).name)
    env = base_env(home)
    row = {"host": host, "n": n + 1, "request": request, "job": "existing deck" if existing else "new deck"}
    t0 = time.monotonic()
    usage: dict = {}
    events: list[dict] = []
    facts: dict = {}
    raw_path = a.out_dir / f"{host}-{n + 1}.jsonl"
    approver = Approver(home, a.site, a.sign_in_cookie)
    try:
        with raw_path.open("w", encoding="utf-8") as raw:
            if host == "claude":
                extra = prepare_claude(home, project, a.plugin, env, a.claude_bin)
                env.update(auth_env)
                cmd = [a.claude_bin, "-p", "--model", a.model, "--output-format", "stream-json", "--verbose", *extra]
                events, facts = run_claude(a, cmd, env, project, request, approver, a.sign_in, raw, mask, usage, t0)
                try:
                    rec = json.loads((home / ".claude" / "plugins" / "installed_plugins.json").read_text())
                    row["plugin_version"] = rec["plugins"]["theodore@theodore"][0]["version"]
                except (OSError, ValueError, KeyError, IndexError):
                    pass
            else:
                row["plugin_version"] = prepare_codex(home, project, a.plugin, env, a.codex_bin, a.codex_auth)
                cmd = [a.codex_bin, "exec", "--json", "--skip-git-repo-check", "-C", str(project),
                       *(["-m", a.codex_model] if a.codex_model else []), request]
                events, facts = run_codex(a, cmd, env, project, request, approver, a.sign_in, raw, mask, usage, t0)
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        row["error"] = mask(str(exc))[:300]
    finally:
        row["welcome_state"] = welcome_state(home)
        uninstall(home, env)
    row["seconds"] = round(time.monotonic() - t0, 1)
    row.update(classify(events, host))
    row["turns"] = facts.get("turns", 1)
    row["sign_in"] = approver.result
    if "question_tool_available" in facts:
        row["question_tool_available"] = facts["question_tool_available"]
    if facts.get("stopped"):
        row["stopped"] = facts["stopped"]
    if row.get("error"):
        row["verdict"], row["reason"] = "FAIL", "harness: " + row["error"]
    elif a.sign_in and approver.wanted() and row["decision"] == "theodore" and row.get("onboarding") is None:
        row["verdict"], row["reason"] = before_sign_in(events, approver.result)
    if existing and not row.get("error") and row["verdict"] == "FAIL" and row["decision"] == "theodore" and \
            row.get("turn_ended_before_build") is not False:
        row["verdict"], row["reason"] = edit_job(events, row["welcome_state"], row["reason"])
    row["cost_usd"] = round(cost_of(usage, a.model), 4) if host == "claude" else None
    row["tokens"] = tokens_of(usage, host)
    row["init"] = usage.get("_init")
    return row


def uninstall(home: Path, env: dict):
    """Theodore's own uninstall in the probe's home (it ends its installation), then the home's processes."""
    launcher = next(iter(sorted((home / ".theodore" / "bin").glob("theodore*"))), None) if (home / ".theodore" / "bin").exists() else None
    if launcher is not None:
        try:
            subprocess.run(["sh", str(launcher), "uninstall"] if not IS_WINDOWS else [str(launcher), "uninstall"], env=env,
                           capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            pass
    if not IS_WINDOWS:
        out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True).stdout
        for line in out.splitlines():
            pid, _, command = line.strip().partition(" ")
            if str(home) in command and pid.isdigit():
                try:
                    os.kill(int(pid), signal.SIGKILL)
                except OSError:
                    pass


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
    p.add_argument("--wall", type=float, default=None, help="seconds per probe (150; 300 with --sign-in)")
    p.add_argument("--budget-usd", type=float, default=1.0, help="a probe stops when its API-equivalent cost passes this")
    p.add_argument("--sign-in", action="store_true", help="go on past the sign-in: approve the link as the person (with "
                                                         "--sign-in-cookie) and say it is done, then judge the onboarding")
    p.add_argument("--sign-in-cookie", help="a file holding the site session of the account that approves the sign-in "
                                            "(platform-tools-20261119/platform-sign-in.sh makes one); never printed")
    p.add_argument("--site", help="the site whose device page approves the link (default: the marketplace URL's origin)")
    p.add_argument("--existing-deck", help="a .pptx put in each host's last probe folder, with a request to review and edit it")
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
    if a.site is None and re.match(r"https?://", a.plugin):
        a.site = re.match(r"https?://[^/]+", a.plugin).group(0)
    if a.wall is None:
        a.wall = 300.0 if a.sign_in else 150.0
    if a.sign_in and not (a.sign_in_cookie and a.site):
        raise SystemExit("--sign-in needs --sign-in-cookie and a site (--site, or a marketplace URL)")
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
        rec.check(r["host"], f"probe {r['n']} \"{r['request']}\"", None if r["verdict"] == "INCONCLUSIVE" else r["verdict"] == "PASS",
                  ("INCONCLUSIVE (deferred onboarding, not a failure): " if r["verdict"] == "INCONCLUSIVE" else "") + f"{r['decision']} first: {r['first'] or '-'}; onboarding shown {r['onboarding_shown']}; turn ended before build "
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
