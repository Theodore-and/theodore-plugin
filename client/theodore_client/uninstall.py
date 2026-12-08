"""Remove the local Theodore installation, including deferred cleanup on Windows."""

from __future__ import annotations

import base64
import contextlib
import json
import os
import re
import subprocess
import time
from pathlib import Path

from . import account, core, credentials, host_commands, specimens
from .core import Job


def _drop_empty_cache_parent(cache: Path) -> None:
    """On Windows the engine's cache is %LOCALAPPDATA%\\Theodore\\Cache. Up to 0.4.14 that Theodore folder was also
    Theodore's home and went with it; since 0.4.15 the home is in the user's profile, and the cache's parent would stay
    behind, empty, after an uninstall. It goes when nothing else is in it, and never when it is the home itself."""
    parent = cache.parent
    if not core.IS_WINDOWS or cache.name != "Cache" or parent.name != "Theodore":
        return
    with contextlib.suppress(OSError, core.Status):
        if parent.resolve() != core.home().root.resolve():
            parent.rmdir()                  # refused by the system, and so left, when anything is in it


# The engine's caches before 1.0.0-rc.7, outside its render cache: ~/.cache/pptx-slide-raster (images of the user's
# slides, <sha256 of the deck>/slide-<nnnn>-<dpi>.jpg), ~/.cache/pptx-icons and ~/.cache/pptx-flags (<sha1>.png and
# <sha1>.uri), and the icons' fallback in the temporary folder. Node's os.homedir() is %USERPROFILE% on Windows, so the
# same names there. Only files of the names the engine writes are removed; a folder goes once nothing else is in it.
_ICON_NAME = re.compile(r"[0-9a-f]{40}\.(png|uri)")
_RASTER_DIR = re.compile(r"[0-9a-f]{64}")
_RASTER_NAME = re.compile(r"slide-[0-9]{4}-[0-9]+\.jpg")


def _old_engine_caches() -> list[Path]:
    user = Path.home()
    folders = [user / ".cache" / "pptx-slide-raster", user / ".cache" / "pptx-icons", user / ".cache" / "pptx-flags"]
    # Node's os.tmpdir(): TMPDIR, TMP or TEMP (on Windows TEMP or TMP), else /tmp.
    names = ("TEMP", "TMP") if core.IS_WINDOWS else ("TMPDIR", "TMP", "TEMP")
    temp = next((os.environ[n] for n in names if os.environ.get(n)), None if core.IS_WINDOWS else "/tmp")
    if temp:
        folders.append(Path(temp.rstrip("/\\") or "/") / "pptx-icons")
    return folders


def _remove_old_engine_caches(left: list[str]) -> list[str]:
    """Remove the engine's former caches (see above). Returns the folders removed; a folder that still holds anything
    else is named in `left`."""
    removed: list[str] = []
    for folder in _old_engine_caches():
        try:
            if folder.is_symlink() or not folder.is_dir():
                continue
            if not core.IS_WINDOWS and folder.stat().st_uid != os.getuid():       # a shared /tmp: another user's
                continue
            raster = folder.name == "pptx-slide-raster"
            for entry in list(folder.iterdir()):
                if raster and _RASTER_DIR.fullmatch(entry.name) and entry.is_dir() and not entry.is_symlink():
                    for item in list(entry.iterdir()):
                        if _RASTER_NAME.fullmatch(item.name) and item.is_file() and not item.is_symlink():
                            item.unlink()
                    with contextlib.suppress(OSError):
                        entry.rmdir()
                elif not raster and _ICON_NAME.fullmatch(entry.name) and entry.is_file() and not entry.is_symlink():
                    entry.unlink()
            folder.rmdir()
            removed.append(str(folder))
        except OSError:
            if folder.exists():
                left.append(f"the folder {folder} (a cache of the engine before 1.0.0-rc.7: its files of the engine's were removed, "
                            f"and what else it holds is not Theodore's and was left)")
    return removed


# What engines before 2.0 kept in the temporary folder (Python's tempfile.gettempdir(), the engine's own rule): an office
# profile and its warm copy, the profile's lock file, and the folder of empty lock files. ACCEPT-LOCAL2 D-B.
_TEMP_PROFILE = ("pptx-soffice-profile", "pptx-soffice-profile.warm-seed")
_TEMP_PROFILE_LOCK = "pptx-soffice-profile.lock"
_TEMP_LOCKS = "theodore-pptx-locks"


def _remove_engine_temp(left: list[str]) -> list[str]:
    """Remove those, only by the engine's names, only this user's, never through a link. Returns what was removed."""
    import tempfile
    base = Path(tempfile.gettempdir())
    removed: list[str] = []

    def mine(path: Path) -> bool:
        try:
            return not path.is_symlink() and (core.IS_WINDOWS or path.lstat().st_uid == os.getuid())
        except OSError:
            return False
    for name in _TEMP_PROFILE:
        folder = base / name
        if folder.is_dir() and mine(folder):
            core.remove_tree(folder)
            (left.append(f"the profile Theodore's engine used in {folder}") if folder.exists() else removed.append(str(folder)))
    lock = base / _TEMP_PROFILE_LOCK
    if lock.is_file() and mine(lock):
        with contextlib.suppress(OSError):
            lock.unlink()
            removed.append(str(lock))
    locks = base / _TEMP_LOCKS
    if locks.is_dir() and mine(locks):
        for item in list(locks.iterdir()):
            if item.suffix == ".lock" and item.is_file() and not item.is_symlink():
                with contextlib.suppress(OSError):
                    item.unlink()
        try:
            locks.rmdir()
            removed.append(str(locks))
        except OSError:
            left.append(f"the folder {locks} (the engine's lock files were removed; what else it holds is not Theodore's and was left)")
    return removed


def _inside(text: str, root: Path) -> bool:
    """Whether a program path (Windows) or a command line (elsewhere) names something inside Theodore's folder."""
    forms = {str(root).rstrip("\\/")}
    with contextlib.suppress(OSError):
        forms.add(os.path.realpath(root).rstrip("\\/"))
    if core.IS_WINDOWS:
        return any(text.lower().startswith(form.lower() + "\\") for form in forms if form)
    return any(form + "/" in text for form in forms if form)


def _recorded_is_ours(pid: int, record: Path, root: Path, job_word: str | None = None) -> tuple[bool, str]:
    """Whether the process holding `pid` now is the one Theodore wrote `record` for, with the reason when it is not.
    Both must hold (0.4.32):
    - it runs from inside Theodore's folder: on Windows its program file (Theodore's Python or Node), on
      the other systems its command line (Theodore's Python and client; for the launcher's job, `job_word`, which its
      command line carries whichever copy of the launcher started it);
    - it started no later than the record's last write. The process a record was written for, or a parent for it
      (Job.spawn writes the number after the child exists), was running when the record was last written; a process
      that took the number over was started after that one ended, so after the record's last write.
    Anything that cannot be read is no proof: such a process is left alone. A stray Theodore process left behind is
    reported and retried by the uninstall; a stranger's program stopped is not undone."""
    program, started = core.process_facts(pid)
    if not program or started is None:
        return False, "what it runs or when it started cannot be read"
    if not _inside(program, root) and not (job_word and job_word in program.split() and "theodore" in program):
        return False, "it does not run from Theodore's folder"
    try:
        written = record.stat().st_mtime
    except OSError:
        return False, "its record cannot be read"
    if started > written + core.START_TOLERANCE:
        return False, "it started after its record was last written, so the number is another process's now"
    return True, ""


def _theodore_pids() -> dict[int, float | None]:
    """Theodore's own running processes, each found by a file Theodore wrote for it, never by name: every background
    job (state/jobs/*.json) that has not finished, the launcher's bootstrap (state/bootstrap/pid) and every tool server
    (state/servers/<pid>); each only when the process holding the number now is the one its record was written for
    (_recorded_is_ours). Never this process or any process above it. Each with the time it started, so that a number
    is not acted on again once its process has ended and another has it."""
    home = core.home()
    records: list[tuple[int, Path, str | None]] = []
    for path in (sorted(home.jobs.glob("*.json")) if home.jobs.is_dir() else []):
        state = Job(path.stem).read()
        if state.get("done") or state.get("failed"):        # a finished job's number is nobody's of Theodore's
            continue
        with contextlib.suppress(ValueError, TypeError):
            records.append((int(state.get("pid") or 0), path, None))
    with contextlib.suppress(OSError, ValueError):
        bootstrap = home.state / "bootstrap" / "pid"
        records.append((int(bootstrap.read_text(encoding="utf-8").strip() or 0), bootstrap, "__bootstrap"))
    servers = home.state / "servers"
    for path in (servers.iterdir() if servers.is_dir() else []):
        with contextlib.suppress(ValueError):
            records.append((int(path.name), path, None))
    with contextlib.suppress(OSError, ValueError, TypeError):
        service_record = home.state / "run" / "service.json"         # the resident service (service/server.py)
        records.append((int(json.loads(service_record.read_text(encoding="utf-8")).get("pid") or 0), service_record, None))
    mine = core.ancestors()
    found: dict[int, float | None] = {}
    for pid, record, job_word in records:
        if pid <= 0 or pid in mine or pid in found or not core.pid_alive(pid):
            continue
        ours, why = _recorded_is_ours(pid, record, home.root, job_word)
        if ours:
            found[pid] = core.process_facts(pid)[1]
        else:
            core.log(f"uninstall: process {pid} named by {record.name} left alone: {why}")
    return found


def _processes_in_folder(root: Path) -> list[int]:
    """Windows: the processes whose program file is inside Theodore's folder (its Python, its Node, Git Bash, anything
    it fetched), whatever started them; never this process or any process above it. Read with WMI. Empty elsewhere."""
    if not core.IS_WINDOWS or not root.exists():
        return []
    ps = os.path.join(os.environ.get("SystemRoot") or "C:" + os.sep + "Windows", "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    os.environ["THEODORE_ROOT_SCAN"] = str(root).rstrip("\\") + "\\"
    code, out = host_commands._run([ps, "-NoProfile", "-NonInteractive", "-Command",
                      "Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -and "
                      "$_.ExecutablePath.StartsWith($env:THEODORE_ROOT_SCAN, [StringComparison]::OrdinalIgnoreCase) } | "
                      "ForEach-Object { $_.ProcessId }"], timeout=60)
    mine = core.ancestors()
    return sorted({int(x) for x in out.split() if x.isdigit()} - mine) if code == 0 else []


def _same_process(pid: int, started: float | None) -> bool:
    """Still the process that was chosen: alive, and started when it did then (a number freed meanwhile is another's)."""
    if not core.pid_alive(pid):
        return False
    now = core.process_facts(pid)[1]
    return started is not None and now is not None and abs(now - started) <= core.START_TOLERANCE


def _stop_theodore_processes(wait: float = 15.0, *, scan: bool = True) -> list[int]:
    """Stop Theodore's own processes and the processes they started (on Windows the whole tree: a download or an
    unpacker holds files in the folder, and Windows cannot delete a file in use), then wait until they are gone. On
    Windows also every process running a program from inside Theodore's folder (the launcher's bootstrap has no pid
    record there), each logged. A process is stopped by force only while it is still the one chosen."""
    chosen = _theodore_pids()
    pids = list(chosen)
    for pid in (_processes_in_folder(core.home().root) if scan else []):
        if pid not in chosen:
            pids.append(pid)
            chosen[pid] = core.process_facts(pid)[1]
            core.log(f"uninstall: process {pid} runs a program from inside {core.home().root}: stopped")
    for pid in pids:
        if core.IS_WINDOWS:
            host_commands._run([os.path.join(os.environ.get("SystemRoot") or "C:" + os.sep + "Windows", "System32", "taskkill.exe"),
                  "/PID", str(pid), "/T", "/F"], timeout=30)
        else:
            with contextlib.suppress(OSError):
                os.killpg(os.getpgid(pid), 15) if os.getpgid(pid) == pid else os.kill(pid, 15)
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline and any(_same_process(p, chosen[p]) for p in pids):
        time.sleep(0.25)
    if not core.IS_WINDOWS:
        for pid in pids:
            if _same_process(pid, chosen[pid]):
                with contextlib.suppress(OSError):
                    os.kill(pid, 9)
    return pids


def _stop_all_theodore_processes() -> list[int]:
    """_stop_theodore_processes until a pass finds none left: a job can start another as it is stopped (the due update
    check a command started starts the packs download), and that one, recorded after the first pass read the records,
    went on writing into the folder the uninstall removed (packs/ and state/ left, 29 Nov). At most four passes, with
    the WMI scan on the first pass only."""
    stopped = _stop_theodore_processes()
    for _ in range(3):
        more = _stop_theodore_processes(wait=5.0, scan=False)
        if not more:
            break
        stopped += more
    return stopped


UNINSTALL_MARKER = ".theodore-uninstalling"
# The cleanup's answer to whoever stopped it (0.4.32). The cleanup removes this file, then looks for the marker, before
# every step that could touch what a new installation writes; it writes the file only where no such step is under way
# (removing what it has already renamed, waiting between passes, or stopped). So an installer or launcher that removed
# the marker and then sees this file knows nothing it writes from then on is removed: the next step of the cleanup
# looks for the marker first, finds it gone, and stops. It replaced a fixed five-second pause (on 2026-11-23 a pass
# that had begun before the pause was still removing staging\ when the new installer wrote there: SETUP_FAILED DISK).
CLEANUP_SAFE = ".theodore-cleanup-safe"
# What the cleanup renames a folder to before it removes it. No installer or launcher ever writes a name of this form,
# so removing it is safe at any time, however long it takes; one interrupted (a reboot) is removed by the next pass or
# the next uninstall, and an installation never reads it.
REMOVING = ".removing-"


# The cleanup script's paths reach it only through these variables, never written into it: cmd.exe reads a batch file
# in the console's OEM code page, so a path with a letter outside it (C:\Users\Théo Tester) written into the file is
# another path to cmd, and the cleanup stopped with the folder still there while the uninstall said OK (WINDOWS, W-3).
# The script holds only ASCII; each variable is expanded inside double quotes with delayed expansion off, so a space,
# &, %, !, ^ or a parenthesis in a name is part of the path.
CLEANUP_VARS = ("THEODORE_CLEANUP_ROOT", "THEODORE_CLEANUP_RESULT", "THEODORE_CLEANUP_WORK", "THEODORE_CLEANUP_SCRIPT",
                "THEODORE_CLEANUP_KEEP")


def _cleanup_script(names: list[str], keep_specimen_record: bool, shim_count: int = 0) -> str:
    """The cleanup batch file: ASCII only, with installation and shim paths supplied through the environment.
    With the argument "probe" it only answers
    whether it sees the marker in Theodore's folder (exit 0) or not (exit 3), and touches nothing.

    Each folder is first renamed to <name>.removing-<random> (one quick step in the same folder), then removed under
    that name. Only a folder that cannot be renamed (a file in it still held) is removed where it is, as before. Every
    step that could reach what a new installation writes (a rename, a removal in place, a file of state\\) is preceded
    by removing CLEANUP_SAFE and then looking for the marker: until 0.4.31 the marker was looked for once a pass, and a
    pass over a large folder outlasted the installer's pause. The subroutines get only Theodore's own names as
    arguments (`call` expands % once more, so a path is never passed to one)."""
    for name in names:
        if not name.isascii() or not name.replace(".", "").replace("_", "").replace("-", "").isalnum():
            raise ValueError(f"not a folder name the cleanup can hold: {name!r}")
    root, result = "%THEODORE_CLEANUP_ROOT%", "%THEODORE_CLEANUP_RESULT%"
    marker = f'"{root}\\{UNINSTALL_MARKER}"'
    safe = f'"{root}\\{CLEANUP_SAFE}"'
    # Safe at any time: only names no installation uses. Folders, then files (a renamed file, should one be).
    sweep = [f'for /d %%D in ("{root}\\*{REMOVING}*") do rmdir /s /q "%%~fD" >nul 2>&1',
             f'for %%F in ("{root}\\*{REMOVING}*") do del /f /q "%%~fF" >nul 2>&1']
    lines = ["@echo off", "setlocal enableextensions disabledelayedexpansion",
             'if /i "%~1"=="probe" goto probe', "set N=0", "set STOP=",
             # A few seconds first: the launcher that called the client reads its own file to its end once it exits.
             "ping -n 3 127.0.0.1 >nul"]
    for i in range(shim_count):
        shim = f'"%THEODORE_CLEANUP_SHIM_{i}%"'
        saved = f'"%THEODORE_CLEANUP_WORK%\\shim-{i}.cmd"'
        # Compare with the owned shim we found before waiting. A replacement at that path belongs to its writer.
        lines += [f'del /f /q {safe} >nul 2>&1', f'if not exist {marker} goto stopped',
                  f'"%SystemRoot%\\System32\\fc.exe" /b {shim} {saved} >nul 2>&1',
                  f'if not errorlevel 1 if exist {marker} del /f /q {shim} >nul 2>&1']
    lines += [":again", f"if not exist {marker} goto stopped"]
    for name in names:
        lines.append("call :keep_state" if name == "state" and keep_specimen_record else f"call :take {name}")
    # Nothing a new installation writes is touched from here to the next pass: the answer is there meanwhile.
    lines += ["if defined STOP goto stopped", f"type nul >{safe} 2>nul"] + sweep
    gone = [n for n in names if not (n == "state" and keep_specimen_record)]
    # Every second for up to five minutes; the result says how many passes it took and what, if anything, stayed.
    lines += [f'if exist "{root}\\{n}" goto wait' for n in gone] + [f'if exist "{root}\\*{REMOVING}*" goto wait']
    lines += ["goto done", ":wait", "set /a N+=1", "if %N% geq 300 goto done", "ping -n 2 127.0.0.1 >nul", "goto again",
              # The marker and the empty folder go only while no installation has started: then the folder is its.
              ":done", f"del /f /q {safe} >nul 2>&1", f"if not exist {marker} set STOP=1",
              f"if not defined STOP del /f /q {marker} >nul 2>&1", f'if not defined STOP rmdir "{root}" >nul 2>&1',
              f'>>"{result}" echo passes: %N%']
    lines += [f'if exist "{root}\\{n}" (>>"{result}" echo left: {n})' for n in gone]
    lines += [f'if exist "{root}\\*{REMOVING}*" (>>"{result}" echo left: renamed folders)']
    lines += [f'if not exist "{root}" (>>"{result}" echo removed: the folder)', "if defined STOP goto stopped", "goto end",
              # Stopped: the answer for whoever stopped it, then what this cleanup renamed goes (it is nobody's now).
              ":stopped", f'>>"{result}" echo stopped: a new installation started in the folder', f"type nul >{safe} 2>nul"]
    lines += sweep
    # Out of its own folder first: a process's current folder cannot be removed, so the empty
    # %TEMP%\theodore-uninstall-<random> stayed after every uninstall (WINDOWS, W-12). The `cd` comes after `(goto)` on the
    # same line: ending the batch ends its setlocal, which puts the folder it saved (this one) back as the current one.
    lines += [":end",
              '(goto) 2>nul & cd /d "%THEODORE_CLEANUP_WORK%\\.." & rmdir /s /q "%THEODORE_CLEANUP_WORK%"',
              ":probe", f"if not exist {marker} exit /b 3", 'if not exist "%THEODORE_CLEANUP_SCRIPT%" exit /b 4', "exit /b 0",
              # One of Theodore's folders (%1): renamed, then removed under its new name in the sweep; in place only
              # when the rename failed. A stop is a flag: a `goto` out of a called label would not end the pass.
              ":take", "if defined STOP exit /b 0", f'if not exist "{root}\\%~1" exit /b 0',
              f"del /f /q {safe} >nul 2>&1", f"if not exist {marker} set STOP=1", "if defined STOP exit /b 0",
              f'set "T=%~1{REMOVING}%RANDOM%%RANDOM%"', f'ren "{root}\\%~1" "%T%" >nul 2>&1',
              f'if not exist "{root}\\%~1" exit /b 0', f'rmdir /s /q "{root}\\%~1" >nul 2>&1', "exit /b 0",
              # state\ with the record of specimen folders still to remove: everything else in it, one entry at a time.
              ":keep_state", f'for /d %%D in ("{root}\\state\\*") do call :drop d "%%~nxD"',
              f'for %%F in ("{root}\\state\\*") do if /i not "%%~nxF"=="%THEODORE_CLEANUP_KEEP%" call :drop f "%%~nxF"',
              "exit /b 0",
              ":drop", "if defined STOP exit /b 0", f"del /f /q {safe} >nul 2>&1", f"if not exist {marker} set STOP=1", "if defined STOP exit /b 0",
              f'if "%~1"=="d" rmdir /s /q "{root}\\state\\%~2" >nul 2>&1',
              f'if "%~1"=="f" del /f /q "{root}\\state\\%~2" >nul 2>&1', "exit /b 0"]
    text = "\r\n".join(lines) + "\r\n"
    assert text.isascii()
    return text


def _cmd_line(cmd: str, probe: bool = False) -> str:
    """cmd.exe running the cleanup script named by THEODORE_CLEANUP_SCRIPT. /c with the whole rest in one more pair of
    quotes: cmd drops the outer pair and keeps the inner one whatever the path holds; /v:off whatever the registry says."""
    return f'"{cmd}" /d /v:off /c ""%THEODORE_CLEANUP_SCRIPT%"{" probe" if probe else ""}"'


def _windows_cleanup(root: Path, names: list[str], keep_specimen_record: bool, shims: list[Path] | None = None) -> Path | None:
    """Delete Theodore's folders after this process ends (its Python runs from inside them): a script in a private
    temporary folder, started outside this console's job (a closed console or SSH session does not stop it), retries
    every second for up to five minutes while Windows releases the last files, then writes its result beside it and
    removes itself. Returns the result file, or None when cmd.exe could not see Theodore's folder through the script
    (the folder then stays, and the uninstall must not say it is removed)."""
    import tempfile
    work = Path(tempfile.mkdtemp(prefix="theodore-uninstall-"))
    result = work / "result.txt"
    # The cleanup works only while this marker is there. An installer or launcher that starts in the folder meanwhile
    # (an install right after the uninstall) removes it first, so the cleanup stops instead of deleting the new
    # installation's files as they are written (its sign-in was lost: ACCEPT-LOCAL2, observation b).
    marker = root / UNINSTALL_MARKER
    core.write_atomic(marker, f"{os.getpid()}\n", 0o644)
    script = work / "cleanup.cmd"
    values = {"THEODORE_CLEANUP_ROOT": str(root).rstrip("\\/"), "THEODORE_CLEANUP_RESULT": str(result),
              "THEODORE_CLEANUP_WORK": str(work), "THEODORE_CLEANUP_SCRIPT": str(script),
              "THEODORE_CLEANUP_KEEP": specimens.registry().name}
    shim_count = 0
    for path in shims or ():
        try:
            original = path.read_bytes()
        except FileNotFoundError:
            continue
        if core.SHIM_MARK.encode("utf-8") in original[:400]:
            (work / f"shim-{shim_count}.cmd").write_bytes(original)
            values[f"THEODORE_CLEANUP_SHIM_{shim_count}"] = str(path)
            shim_count += 1
    script.write_bytes(_cleanup_script(names, keep_specimen_record, shim_count).encode("ascii"))
    env = {**os.environ, **values}
    system32 = os.path.join(os.environ.get("SystemRoot") or "C:" + os.sep + "Windows", "System32")
    cmd = os.path.join(system32, "cmd.exe")
    quiet = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "cwd": str(work.parent), "env": env}
    # First the same script, the same way, asked only whether it sees the folder: what it sees is what it deletes.
    try:
        seen = subprocess.run(_cmd_line(cmd, probe=True), creationflags=core.CREATE_NO_WINDOW, timeout=60, **quiet).returncode
    except (OSError, subprocess.SubprocessError) as exc:
        seen = f"{exc.__class__.__name__}: {exc}"
    if seen != 0:
        core.log(f"uninstall: the cleanup script does not see {root} (probe answered {seen}); not started")
        with contextlib.suppress(OSError):
            marker.unlink()
        core.remove_tree(work)
        return None
    command = _cmd_line(cmd)
    try:                                    # outside this console's job object, when the job allows it
        subprocess.Popen(command, creationflags=core.HIDDEN_PROCESS_GROUP | core.CREATE_BREAKAWAY_FROM_JOB, **quiet)
        return result
    except OSError:
        pass
    # A job that forbids breaking away (some SSH servers, some terminals): WMI creates the process outside it. A process
    # WMI creates does not inherit this one's variables, so a PowerShell started by WMI sets them, from an encoded
    # command (ASCII on its command line, each value base64 of its UTF-8), and starts the cleanup.
    ps = os.path.join(system32, "WindowsPowerShell", "v1.0", "powershell.exe")
    code = 1
    if os.path.exists(ps):
        def text(value: str) -> str:
            return f"[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{base64.b64encode(value.encode('utf-8')).decode('ascii')}'))"
        body = "".join(f"$env:{k} = {text(v)}; " for k, v in values.items())
        body += (f"$i = New-Object Diagnostics.ProcessStartInfo; $i.FileName = {text(cmd)}; "
                 f"$i.Arguments = {text(command[len(cmd) + 3:])}; $i.UseShellExecute = $false; $i.CreateNoWindow = $true; "
                 f"$i.WorkingDirectory = $env:THEODORE_CLEANUP_WORK; [void][Diagnostics.Process]::Start($i)")
        launch = f'"{ps}" -NoProfile -NonInteractive -EncodedCommand {base64.b64encode(body.encode("utf-16-le")).decode("ascii")}'
        # A console program WMI starts gets a console of its own, which Windows Terminal shows where it is the default
        # terminal, -WindowStyle Hidden or not (rig, 8 Dec): conhost.exe --headless hosts it with no window instead.
        conhost = os.path.join(system32, "conhost.exe")
        if os.path.exists(conhost):
            launch = f'"{conhost}" --headless {launch}'
        os.environ["THEODORE_CLEANUP"], os.environ["THEODORE_CLEANUP_DIR"] = launch, str(work)
        code, _out = host_commands._run(
            [ps, "-NoProfile", "-NonInteractive", "-Command",
             "$ErrorActionPreference = 'Stop'; $startup = New-CimInstance -ClassName Win32_ProcessStartup "
             "-ClientOnly -Property @{ShowWindow=[uint16]0}; "
             "$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{CommandLine=$env:THEODORE_CLEANUP; "
             "CurrentDirectory=$env:THEODORE_CLEANUP_DIR; ProcessStartupInformation=$startup}; exit $r.ReturnValue"], timeout=60)
    if code != 0:
        subprocess.Popen(command, creationflags=core.HIDDEN_PROCESS_GROUP, **quiet)
    return result


def uninstall(keep_hosts: bool) -> int:
    """Its record goes to a private temporary file (core.uninstall_log), never into the logs/ folder it removes. When
    everything was removed the record goes too, so nothing of Theodore is left; otherwise it stays, named in the answer."""
    record = core.uninstall_log()
    core.log_elsewhere(record)
    core.log(f"uninstall: {core.home().root} (registrations {'kept' if keep_hosts else 'removed'})")
    try:
        code = _uninstall(keep_hosts)
    except BaseException as exc:
        core.log(f"uninstall: stopped ({exc.__class__.__name__}: {exc})")
        raise
    core.log(f"uninstall: ended with exit code {code}")
    if code == 0:
        core.log_elsewhere(Path(os.devnull))         # nothing more is written anywhere: Theodore's folders are gone
        with contextlib.suppress(OSError):
            record.unlink()
    return code


def _uninstall(keep_hosts: bool) -> int:
    home = core.home()
    left: list[str] = []
    edits: list[str] = []
    shims: list[Path] | None = [] if core.IS_WINDOWS else None

    @contextlib.contextmanager
    def step(name: str):
        started = time.monotonic()
        try:
            yield
        finally:
            core.log(f"uninstall: {name} took {time.monotonic() - started:.2f}s")

    from .service import control            # the service and its workers first: they hold the runtime and engines
    with step("stop service"), contextlib.suppress(Exception):
        core.log(f"uninstall: Theodore's service: {control.stop_service()}")
    with step("stop background processes"):
        stopped = _stop_all_theodore_processes()
    if stopped:
        core.log(f"uninstall: stopped Theodore's own processes {stopped}")
    with step("release sign-in"):
        released = account.release_installation()
    sign_in = ""
    release_help = ""
    if released is True:
        core.log("uninstall: the service confirmed release of this computer")
        sign_in = " This computer's sign-in was released on Theodore's side."
    elif released is False:
        sign_in = " This computer's sign-in could not be released on Theodore's side."
        release_help = (f" Remove this computer under Computers and assistants in your Theodore account settings "
                        f"({core.site_url(account.COMPUTERS_PAGE)}), or contact {account.SUPPORT_EMAIL}.")
    with step("clear local sign-in"):
        if not credentials.delete():
            left.append(f"the sign-in item in the login keychain (service {credentials.SERVICE})")
        elif core.IS_WINDOWS:
            sign_in = " Local sign-in cleared." + sign_in
    notes: list[str] = []
    with step("remove host registrations and instructions"):
        if not keep_hosts:
            notes = host_commands._unregister_hosts(core.host_executable("claude"), core.host_executable("codex"), left, edits, shims)
        else:
            host_commands._take_back_instructions(left, edits)   # its record goes with state/
    with step("remove caches and temporary files"):
        for cache in host_commands._render_cache_dirs():
            core.remove_tree(cache)
            if cache.exists():
                left.append(f"the render cache {cache}")
            else:
                _drop_empty_cache_parent(cache)
        old_caches = _remove_old_engine_caches(left)
        temp = _remove_engine_temp(left)
    if old_caches:
        edits.append(f"the engine's former caches were removed ({', '.join(old_caches)})")
    if temp:
        edits.append(f"the engine's profile and lock files were removed from the temporary folder ({', '.join(temp)})")
    with step("remove specimen folders"):
        specimens_left = specimens.sweep(everything=True)
    for folder in specimens_left:
        left.append(f"the specimen folder {folder} (its record is kept in {specimens.registry()}; running uninstall again retries it)")
    root = home.root
    # Only Theodore's own subfolders go. Anything else in the folder was not put there by Theodore and stays.
    if core.IS_WINDOWS:  # the running interpreter lives inside the folder: a cleanup deletes it after this process ends
        # Everything this process does not run from goes now; its own Python (runtime), its code (client) and the
        # launcher that called it (bin) go a moment after it exits.
        with step("remove installation files"):
            for name in core.OWNED:
                if name in ("runtime", "client", "bin") or (name == "state" and specimens_left):
                    continue
                core.remove_tree(root / name)
            # What an earlier cleanup renamed and could not finish removing (a reboot in between) goes too (0.4.32).
            for left_over in (root.glob(f"*{REMOVING}*") if root.is_dir() else []):
                core.remove_tree(left_over)
        names = list(core.OWNED)        # each guarded by "if exist" in the script: a folder written meanwhile (a log) goes too
        pending = bool(shims) or any((root / x).exists() for x in names) or (root.is_dir() and any(root.glob(f"*{REMOVING}*")))
        if not pending and root.is_dir() and not any(root.iterdir()):
            # A partial install, or a client run from elsewhere, can leave only the directory itself.
            with contextlib.suppress(OSError):
                root.rmdir()
            pending = root.exists()       # Windows can hold the directory open until this process exits
        result = None
        if pending:
            with step("schedule Windows cleanup"):
                result = _windows_cleanup(root, names, bool(specimens_left), shims=shims)
        if pending and result is None:      # the cleanup could not see the folder: it stays, and is named as left
            left.append(f"Theodore's folder {root} (nothing of Theodore runs any more; it can be deleted by hand)")
            left.extend(f"the short command {path}" for path in shims or ())
        what = "automatic folder cleanup was scheduled" if result else (f"{root} was deleted" if not pending else "its other files were deleted")
        what += (f"; {'; '.join(edits)}" if edits else "") + (f"; left as they are: {'; '.join(notes)}" if notes else "")
        if left:
            print(f"THEODORE RETRY: {what}, and these still need to be removed: {'; '.join(left)}.{sign_in}\n"
                  "NEXT: tell the user what is left (each item above names the folder, the file or the command); it can be removed by hand. "
                  f"What this uninstall did is recorded in {core.uninstall_log()}.{release_help}\n"
                  f"TELL THE USER: A few pieces of Theodore still need to be removed: {'; '.join(left)}.{sign_in}{release_help} "
                  "Your decks were not touched.",
                  flush=True)
            return 75
        cleanup_note = " The folder disappears on its own, usually within a minute." if result else ""
        print(f"THEODORE OK: Theodore was removed from this computer ({what}).{sign_in}\n"
              f"NEXT: nothing to check.{cleanup_note}{release_help}\n"
              f"TELL THE USER: Theodore is uninstalled. Start a new Claude Code session.{sign_in}{release_help}",
              flush=True)
        return 0
    else:
        def remove_owned() -> list[str]:
            still: list[str] = []
            for name in core.OWNED:
                if name == "state" and specimens_left:      # the record of folders still to remove survives (it is read again)
                    for child in (root / name).iterdir() if (root / name).is_dir() else []:
                        if child.name != specimens.registry().name:
                            core.remove_tree(child)
                    continue
                core.remove_tree(root / name)
                if (root / name).exists():
                    still.append(f"{root / name}")
            return still
        still = remove_owned()
        if still:       # written while it was removed (a job that started meanwhile): stopped, then removed once more
            core.log(f"uninstall: written again while removed: {still}; stopped {_stop_theodore_processes(wait=5.0)}")
            still = remove_owned()
        left.extend(still)
        kept = sorted(p.name for p in root.iterdir() if p.name not in core.OWNED) if root.exists() else []
        if root.exists() and not any(root.iterdir()):
            try:
                root.rmdir()
            except OSError:
                pass
    what = f"its folders in {root} were deleted; {len(kept)} other item(s) there were not Theodore's and were left alone" if kept else f"{root} was deleted"
    if edits:           # registrations taken back by editing an assistant's files (its command was not found)
        what += "; " + "; ".join(edits)
    if notes:           # what was left on purpose because it was not Theodore's to take back
        what += "; left as they are: " + "; ".join(notes)
    if left:          # say exactly what is still there, never "removed"
        print(f"THEODORE RETRY: Theodore's files were removed ({what}), but these could not be: {'; '.join(left)}.{sign_in}\n"
              "NEXT: tell the user what is left (each item above names the folder, the keychain item or the command); it can be removed by hand, "
              f"or run the same command again once the assistant is closed. What this uninstall did is recorded in {core.uninstall_log()}.{release_help}\n"
              f"TELL THE USER: A few pieces of Theodore still need to be removed: {'; '.join(left)}.{sign_in}{release_help} "
              "Your decks were not touched.", flush=True)
        return 75
    print(f"THEODORE OK: Theodore was removed from this computer ({what}).{sign_in}\n"
          f"NEXT:{release_help or ' nothing to do.'} Deck workspaces keep a small .pptx-state/theodore-engine.json file; it is harmless.\n"
          f"TELL THE USER: Theodore is uninstalled.{sign_in}{release_help} Your decks and workspaces were not touched.", flush=True)
    return 0
