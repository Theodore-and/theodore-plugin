"""Command line of the Theodore client. Every outcome is an engine exit code (0 to 63) or a three-line status."""

from __future__ import annotations

import contextlib
import os
import sys
from pathlib import Path

from . import account, core, specimens, usage, withdraw
from .core import Status

# An engine command (`pptx`, `python`) goes to verbs.py: the command table, the argument parser and the network stack
# load only for the client's other commands (0.4.34; core.LazyModule).
api = core.LazyModule(__package__ + ".api")
commands = core.LazyModule(__package__ + ".commands")

HELP = """Theodore client commands (run through the launcher):
  guide <pptx|deck-design> [section] [--part N] [--license] [--role lead|slide]   print the skill instructions
  specimen <file.jpg|CODE> [...] fetch deck-design specimen sheets (at most 8) and print where they are
  specimen --sheet <file.json|-> contact sheets of worked slides ([{"id", "names"}], at most 10): each one's cells, then where it is
  search <file.json|-> [--part N] rank the worked slides for each slide ({"slides": [...]}, at most 20) and print the rows
  skill <pptx|deck-design>       the skill's instructions as a skill file's body (always exits 0)
  mcp                            the assistant's tools (pptx, guide, specimen, search, theodore, list) over MCP on standard input and output
  wait <call-id> [--timeout S]   the answer of a command that said STILL_RUNNING: waits for it (at most S seconds, default 5 minutes)
  stop                           stop Theodore's service (the next command starts it again)
  pptx <verb...>                 run the engine          python <args...>   run the engine's Python
  login [--start | --open | --finish --wait S | --code XXXX-XXXX | --pass P]    logout    whoami
                                 (--open: also open the sign-in page in the browser; nothing else ever opens one;
                                 --pass: the cloud pass the Theodore connector gives a cloud chat's workspace)
  status [--json] [--wait S]     doctor [--json]         version (also --version, -V)
  update [--check | --apply | --rollback | --channel C | --pin V | --unpin | --reset-state]
  repin <workspace>              move a deck and all its slide parts to the current engine (its next build redraws every slide)
  report --kind bug|feedback --title T --details D|--details-file F [--verb V --code C --workspace DIR] [--origin user_requested] [--dry-run]
                                 (details of more than one line: put them in a UTF-8 file and pass --details-file; --details - reads standard input)
  prefs add "<text>" | list | remove <id>
  packs install <pack>|--all [--background]    packs status     tools install git [--background]
  hosts register [--without-plugin] | unregister | settings [--apply | --remove] | add-window
                                 (--without-plugin: only on the user's yes, where their company turned plugins off)
  activate --grant - | --grant-file F          uninstall
  usage [--show]                 where the usage counts stand; --show prints the next batch exactly as it would be sent
  studio [on|off]                whether Studio is on for the account; on or off changes it (only when the user asks)
  style [save <corners> <fills> <pictures>]   the person's style questions, asked once; save keeps their answer as one preference
"""


def _parser():
    import argparse

    class _Parser(argparse.ArgumentParser):
        def error(self, message):  # argparse would print its own text and exit 2
            raise core.usage(f"{self.prog}: {message}")

    parser = _Parser(prog="theodore", add_help=False)
    sub = parser.add_subparsers(dest="command", parser_class=_Parser)
    g = sub.add_parser("guide", add_help=False)
    g.add_argument("skill")
    g.add_argument("section", nargs="*")      # one section, or up to 16 printed in turn from one request (guide_many)
    g.add_argument("--part", type=int, default=None)
    g.add_argument("--license", action="store_true")
    g.add_argument("--role")
    sp = sub.add_parser("specimen", add_help=False)
    sp.add_argument("files", nargs="*")
    sp.add_argument("--sheet")
    se = sub.add_parser("search", add_help=False)
    se.add_argument("source")
    se.add_argument("--part", type=int, default=None)
    lg = sub.add_parser("login", add_help=False)
    lg.add_argument("--start", action="store_true")
    lg.add_argument("--open", action="store_true")
    lg.add_argument("--finish", action="store_true")
    lg.add_argument("--wait", type=float, default=0.0)
    lg.add_argument("--code")
    lg.add_argument("--pass", dest="cloud_pass")     # a cloud chat's workspace: the connector's one-time pass (tcp_...)
    lg.add_argument("--refused", help=argparse.SUPPRESS)      # the installers' saved refusal of their code (W-17)
    sub.add_parser("mcp", add_help=False)
    sk = sub.add_parser("skill", add_help=False)
    sk.add_argument("name")
    sub.add_parser("logout", add_help=False)
    sub.add_parser("whoami", add_help=False)
    st = sub.add_parser("status", add_help=False)
    st.add_argument("--json", action="store_true")
    st.add_argument("--wait", type=float, default=0.0)
    dr = sub.add_parser("doctor", add_help=False)
    dr.add_argument("--json", action="store_true")
    sub.add_parser("version", add_help=False)
    wt = sub.add_parser("wait", add_help=False)
    wt.add_argument("call")
    wt.add_argument("--timeout", type=float, default=None)
    sub.add_parser("help", add_help=False)
    up = sub.add_parser("update", add_help=False)
    mode = up.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--rollback", action="store_true")
    mode.add_argument("--channel")
    mode.add_argument("--pin")
    mode.add_argument("--unpin", action="store_true")
    mode.add_argument("--reset-state", action="store_true")
    mode.add_argument("--engine-job", action="store_true")
    mode.add_argument("--plugin-job", action="store_true")
    mode.add_argument("--client-job", nargs="+")         # version sha256 runtime-id [issued]
    mode.add_argument("--check-job", action="store_true")      # the due check an entry point starts (install.check_updates_when_due)
    rn = sub.add_parser("repin", add_help=False)
    rn.add_argument("workspace")
    rp = sub.add_parser("report", add_help=False)
    rp.add_argument("--kind", choices=("bug", "feedback"), required=True)
    rp.add_argument("--title", required=True)
    details = rp.add_mutually_exclusive_group(required=True)
    details.add_argument("--details", help="'-': read the details from standard input")
    details.add_argument("--details-file")
    rp.add_argument("--verb")
    rp.add_argument("--code")
    rp.add_argument("--workspace")
    rp.add_argument("--origin", choices=("automatic", "user_requested"), default="automatic")
    rp.add_argument("--dry-run", action="store_true")
    pf = sub.add_parser("prefs", add_help=False)
    pf.add_argument("action", choices=("add", "list", "remove"))
    pf.add_argument("value", nargs="?")
    pk = sub.add_parser("packs", add_help=False)
    pk.add_argument("action", nargs="?", default="status", choices=("install", "status", "list"))  # bare / list = status
    pk.add_argument("name", nargs="?")
    pk.add_argument("--all", action="store_true")
    pk.add_argument("--background", action="store_true")
    pk.add_argument("--job", action="store_true")
    tl = sub.add_parser("tools", add_help=False)
    tl.add_argument("action", choices=("install",))
    tl.add_argument("name")
    tl.add_argument("--background", action="store_true")
    tl.add_argument("--if-needed", action="store_true")
    tl.add_argument("--job", action="store_true")
    su = sub.add_parser("setup", add_help=False)
    su.add_argument("--job", action="store_true")
    su.add_argument("--background", action="store_true")
    su.add_argument("--wait", type=float, default=0.0)
    hs = sub.add_parser("hosts", add_help=False)
    hs.add_argument("action", choices=("register", "unregister", "settings", "add-window"))
    hs.add_argument("--apply", action="store_true")
    hs.add_argument("--remove", action="store_true")
    hs.add_argument("--local", action="store_true", help=argparse.SUPPRESS)
    hs.add_argument("--without-plugin", action="store_true")
    ac = sub.add_parser("activate", add_help=False)
    grant = ac.add_mutually_exclusive_group(required=True)
    grant.add_argument("--grant", help="'-': read the grant from standard input")
    grant.add_argument("--grant-file")
    ip = sub.add_parser("install-plugin", add_help=False)       # the installer's step: not for assistants
    ip.add_argument("--dl-base", required=True)
    ip.add_argument("--keys", required=True)
    un = sub.add_parser("uninstall", add_help=False)
    un.add_argument("--keep-hosts", action="store_true")
    sub.add_parser("licence-check", add_help=False)        # the detached refresh an engine command starts: not for assistants
    sub.add_parser("sign-in-check", add_help=False)        # the detached refresh a sign-in starts: not for assistants
    us = sub.add_parser("usage", add_help=False)
    us.add_argument("--show", action="store_true")
    us.add_argument("--send", action="store_true", help=argparse.SUPPRESS)       # the detached send a command starts
    us.add_argument("--force", action="store_true", help=argparse.SUPPRESS)
    us.add_argument("--reports", action="store_true", help=argparse.SUPPRESS)
    so = sub.add_parser("studio", add_help=False)
    so.add_argument("action", nargs="?", choices=("on", "off"))
    st = sub.add_parser("style", add_help=False)
    st.add_argument("action", nargs="?")
    st.add_argument("values", nargs="*")
    we = sub.add_parser("welcome", add_help=False)              # the installers' last status: not for assistants
    we.add_argument("--downloading", action="store_true")
    return parser


def _help_for(command: str) -> str | None:
    """The lines of HELP that give ``command``'s form (with their continuation lines), or None when HELP has none."""
    import re

    named = re.compile(r"(?:^|\s{2,})" + re.escape(command) + r"(?:\s|$)")
    lines, keep = [], False
    for line in HELP.splitlines()[1:]:
        if line.startswith("   ") and line.lstrip().startswith("("):      # a continuation of the line above
            if keep:
                lines.append(line)
            continue
        keep = bool(named.search(line[2:]))
        if keep:
            lines.append(line)
    return "\n".join([HELP.splitlines()[0], *lines]) + "\n" if lines else None


def _dispatch(argv: list[str]) -> int:
    if not argv or argv[0] in ("help", "-h", "--help"):
        print(HELP, end="")
        return 0
    if argv[0] in ("pptx", "python"):
        from . import verbs
        return verbs.run_pptx(argv[1:]) if argv[0] == "pptx" else verbs.run_python(argv[1:])
    if any(a in ("-h", "--help") for a in argv[1:]):
        # `theodore report --help` is the command's form, never a usage error naming its missing options
        print(_help_for(argv[0]) or HELP, end="")
        return 0
    args = _parser().parse_args(argv)
    cmd = args.command
    if cmd == "guide":
        if len(args.section) > 1:
            return guide_many(args.skill, args.section, args.part, args.license, args.role)
        return commands.guide(args.skill, (args.section or [None])[0], args.part, args.license, args.role)
    if cmd == "skill":
        return commands.skill(args.name)
    if cmd == "specimen":
        return commands.specimen(args.files, args.sheet)
    if cmd == "search":
        from .service import worked
        return worked.shell_search(args.source, args.part)
    if cmd == "login":
        if args.refused:
            return core.emit(account.activation_refused(args.refused))
        if args.cloud_pass is not None:
            return core.emit(account.login_pass(args.cloud_pass))
        if args.code:
            return core.emit(account.login_code(args.code))
        if args.finish:
            return core.emit(account.login_finish(args.wait))
        # only `login --open` opens a browser; asked for, the link is given in a cloud workspace too
        return core.emit(account.login_start(open_browser=args.open, link=True))
    if cmd == "logout":
        return core.emit(account.logout())
    if cmd == "whoami":
        return core.emit(account.whoami())
    if cmd == "status":
        return commands.status(args.json, args.wait)
    if cmd == "doctor":
        return commands.doctor(args.json)
    if cmd == "version":
        return commands.version()
    if cmd == "wait":      # with a service this was answered by it (shell.run); here none runs, so nothing is running
        return core.emit(core.usage(f"no Theodore service is running, so no call {args.call!r} is running.",
                                    "read the files the command writes to see whether it finished, or run the same command again."))
    if cmd == "update":
        if args.engine_job:
            return commands.engine_update_job()
        if args.client_job:
            return commands.client_update_job(*args.client_job)
        if args.plugin_job:
            return commands.plugin_update_job()
        if args.check_job:
            return commands.update_check_job()
        action = "check" if args.check else "rollback" if args.rollback else "pin" if args.pin else "unpin" if args.unpin \
            else "reset" if args.reset_state \
            else "channel" if args.channel else "apply"
        return commands.update(action, args.pin or args.channel)
    if cmd == "repin":
        from . import install
        return core.emit(install.repin(args.workspace))
    if cmd == "report":
        return commands.report(args.kind, args.title, _details(args.details, args.details_file), args.verb, args.code, args.workspace,
                               args.origin, args.dry_run)
    if cmd == "prefs":
        return commands.prefs(args.action, args.value)
    if cmd == "packs":
        return commands.packs("status" if args.action == "list" else args.action, args.name, args.all, args.background, args.job)
    if cmd == "tools":
        return commands.tools(args.name, args.background, args.job, args.if_needed)
    if cmd == "setup":
        if args.background:
            return commands.setup_background()
        return commands.setup_job() if args.job else commands.setup(args.wait)
    if cmd == "hosts":
        return commands.hosts(args.action, args.apply, args.remove, local=args.local, agreed=args.without_plugin)
    if cmd == "activate":
        return core.emit(account.activate_grant(account.read_grant(args.grant, args.grant_file)))
    if cmd == "uninstall":
        return commands.uninstall(args.keep_hosts)
    if cmd == "install-plugin":
        return commands.install_plugin(args.dl_base, args.keys)
    if cmd == "usage":
        if args.send:
            return usage.send_job(args.force, args.reports)
        return usage.show(args.show)
    if cmd == "licence-check":
        return account.licence_check_job()
    if cmd == "sign-in-check":
        return account.licence_check_job(account.SIGN_IN_CHECK_JOB)
    if cmd == "studio":
        from . import welcome
        return welcome.studio(args.action)
    if cmd == "style":
        from . import style
        return style.command(args.action, args.values)
    if cmd == "welcome":
        from . import welcome
        return welcome.welcome(args.downloading)
    raise core.usage(f"unknown command '{argv[0]}'.")


def _details(details: str | None, path: str | None) -> str:
    """A report's details: the argument, standard input for "-", or a UTF-8 file read whole (text of several lines cannot
    pass as an argument through cmd, which ends a command line at its first line feed)."""
    try:
        if path is not None:
            with open(path, "rb") as handle:
                return handle.read().decode("utf-8-sig")
        if details == "-":
            if sys.stdin is None:
                raise core.usage("--details - reads standard input, and this command has none.")
            return sys.stdin.buffer.read().decode("utf-8-sig")
    except OSError as exc:
        raise core.usage(f"--details-file: the file could not be read ({exc.strerror or exc.__class__.__name__}).") from None
    except UnicodeDecodeError:
        raise core.usage(f"the details ({'--details-file' if path is not None else 'standard input'}) are not UTF-8 text.") from None
    return details or ""


# The text that follows the arguments on the Windows launcher's run line (theodore.cmd, :run_client). cmd ends a command
# line at its first line feed, so an argument of several lines leaves a quote open and the rest of that line arrives
# inside the last argument; the command is then not run (test_launcher ties this text to the launcher's line).
LAUNCHER_TAIL = "& if not errorlevel 0 (echo THEODORE BLOCKED_BY_POLICY"


def cut_command_line(argv: list[str]) -> Status | None:
    if not any(LAUNCHER_TAIL in arg for arg in argv):
        return None
    return core.usage("the command line was cut at its first line break: on Windows, cmd ends a command at a line feed, so an "
                      "argument of more than one line does not arrive whole. Nothing was run.",
                      "pass text of more than one line in a UTF-8 file (report: --details-file <path>) or keep each argument on "
                      "one line, then run the command again.")


def _utf8_streams() -> None:
    """Text goes out as UTF-8 whatever the system's code page: on Windows a pipe or a file otherwise gets the ANSI code
    page (cp1252), and a guidance character outside it would end the command with UnicodeEncodeError."""
    for stream in (sys.stdout, sys.stderr):
        encoding = (getattr(stream, "encoding", "") or "").lower().replace("-", "").replace("_", "")
        if encoding != "utf8" and hasattr(stream, "reconfigure"):
            with contextlib.suppress(Exception):
                stream.reconfigure(encoding="utf-8", errors="replace")


def main(argv: list[str] | None = None) -> int:
    _utf8_streams()
    argv = list(sys.argv[1:] if argv is None else argv)
    for value in core.secret_values(argv):      # a pass or a code on the command line: in no line printed or logged
        core.register_secret(value)
    if os.environ.get(core.JOB_ENV):
        core.keep_removed_home()        # a detached job: an uninstall that removed the folder meanwhile is final
    if argv[:1] in (["--version"], ["-V"]):
        argv = ["version"]
    cut = cut_command_line(argv)
    if cut is not None:
        return core.emit(cut)
    if argv[:1] == ["service"]:     # the resident service (service/server.py): its home first, before anything reads it
        from .service import server
        return server.main(argv[1:])
    if argv[:1] == ["mcp"]:         # the relay (C1): standard output carries only the protocol
        from . import mcp
        blocked = None
        try:
            core.check_environment("mcp")
            _newest_launcher()
        except Status as status:
            blocked = status
        with contextlib.suppress(Exception):
            account.register_disk_secrets()
        if blocked is None:
            from . import install
            install.check_updates_when_due()     # the MCP server's start: due by the clock on disk, a detached check
        rest = argv[1:]
        for_host = rest[rest.index("--for") + 1] if "--for" in rest[:-1] else None
        plugin_root = rest[rest.index("--plugin-root") + 1] if "--plugin-root" in rest[:-1] else None
        return mcp.serve(blocked=blocked, for_host=for_host, plugin_root=plugin_root)
    if argv[:1] == ["stop"]:        # the service stops (it starts again at the next command)
        from .service import control
        return control.stop()
    if argv[:1] == ["session-start"]:   # the plugin's hook: reads Theodore's session note only; silent, exit 0, no network unless resumed
        from . import sessions               # not an update entry point: the hook's promise is no network but a resume's
        return sessions.session_start()
    if argv[:1] == ["prompt-submit"]:   # the plugin's prompt hook, run only while requests are shared: silent, exit 0
        from . import conversations
        return conversations.prompt_submit()
    if argv[:1] == ["turn-end"]:        # the plugin's Stop hook, run only while requests are shared: silent, exit 0
        from . import conversations
        return conversations.turn_end()
    if argv[:1] == ["skill"]:       # injected into a skill by the host: whatever happens, exit 0 with something to act on
        code = _main(argv)
        return 0 if code != 130 else code
    return _main(argv)


def _newest_launcher() -> None:
    """A launcher in a skill folder (THEODORE_SKILL_DIR) that is newer than <home>/bin's stable copy replaces it, as the
    launcher's own step 2 did before its hot path (0.4.34) went straight to this client: a few small reads, and the
    three files written only when that copy is older (core.refresh_stable_launcher, which never raises)."""
    skill = os.environ.get("THEODORE_SKILL_DIR")
    if skill:
        core.refresh_stable_launcher([Path(skill) / "scripts"])


def _main(argv: list[str]) -> int:
    try:
        core.check_environment(argv[0] if argv else None)      # before anything touches the folder
    except Status as status:
        return core.emit(status)
    _newest_launcher()
    if argv[:1] and argv[0] in ("pptx", "guide", "specimen", "search", "skill", "wait"):
        from .service import shell                  # through the running service; None: run here, as before
        try:
            code = shell.run(argv)
        except Exception as exc:
            from .service import endpoint           # only on this path: an engine command's start loads no socket module
            if not isinstance(exc, (OSError, endpoint.StateUnavailable)):
                raise
            status = core.internal(f"the Theodore service could not be started: {exc}")
            if isinstance(exc, endpoint.StateUnavailable):
                status.auto_report = False
            return core.emit(status)
        if code is not None:
            return code
    if argv[:1] and argv[0] in ("pptx", "guide", "specimen", "search", "skill"):
        from . import conversations
        conversations.note_used()           # Theodore ran in this conversation (only while its requests are shared)
    try:
        account.register_disk_secrets()     # before any server diagnostic can be printed
    except Exception:       # noqa: BLE001  a scrubber that knows less is no reason not to run
        pass
    # Specimen sheets older than an hour go before anything else is done; an engine verb reads only the record unless
    # one has expired (specimens.sweep, quick).
    specimens.sweep(quick=bool(argv) and argv[0] in ("pptx", "python"))
    withdraw.resume()       # Theodore's files, when the service ended this computer's access and they are still here
    if argv[:1] and argv[0] not in _NO_USAGE_FLUSH:
        usage.send_in_background()      # a detached send when the oldest waiting line is 15 minutes old; never waits
    if argv[:1] and argv[0] not in _NO_UPDATE_CHECK and not any(a.endswith("-job") or a in ("--job", "--send") for a in argv[1:]) \
            and not _checks_itself(argv):
        from . import install
        install.check_updates_when_due()    # due by the clock on disk: a detached check; not due, a stat (install.py)
    code = _run(argv)
    withdraw.resume()       # learned by this command: removed now that it is done (never while an engine runs)
    last = core.last_emitted()
    if last is not None and last.name != "OK" and code == last.code:
        usage.record_status(argv[0] if argv else None, last.name, last.cause)     # only while usage is on; never raises
    return code


# Commands that never send the usage counts at their start: the one that shows them, and those that end the sign-in or
# the installation (logout and uninstall remove the ledger).
_NO_USAGE_FLUSH = ("usage", "logout", "uninstall", "install-plugin", "licence-check", "sign-in-check", "help", "-h", "--help")
# Commands that never start the due update check: those that check, set up or remove the installation themselves, the
# sign-in's own steps, the installer's, and the jobs (`--job`, `--*-job`, `--send`).
_NO_UPDATE_CHECK = ("update", "setup", "uninstall", "install-plugin", "licence-check", "sign-in-check", "usage", "logout", "login", "activate",
                    "welcome", "hosts", "help", "-h", "--help")


GUIDE_MAX_SECTIONS = 16            # sections one guide command prints (mcp.GUIDE_MAX_PER_CALL)


def guide_many(skill: str, sections: list[str], part: int | None, license_text: bool, role: str | None) -> int:
    """`guide <skill> <section> <section> ...`: up to GUIDE_MAX_SECTIONS sections, each printed as `guide <skill>
    <section>` prints it, in the order given; the bodies come first, in one request (a skill's whole texts; the paged
    form asks per part as before)."""
    if part is not None or license_text:
        raise core.usage("a list of sections takes no --part or --license: give one section for those.")
    if len(sections) > GUIDE_MAX_SECTIONS:
        raise core.usage(f"guide takes one section or a list of up to {GUIDE_MAX_SECTIONS}; {len(sections)} were given.",
                         f"run the rest in another {core.quoted_launcher()} guide {skill} command.")
    if skill not in commands.SKILLS:
        raise core.usage(f"unknown skill '{skill}'. The skills are: {', '.join(commands.SKILLS)}.")
    names = [commands._section_name(section) for section in sections]
    for given, name in zip(sections, names):
        if not commands.SECTION_NAME.fullmatch(name):
            raise commands._no_such_section(skill, commands._section_name(given), commands._role(role))
    fetched = None
    if skill == "pptx" or commands.whole_by_default():           # the forms that read a whole text (_guide_remote, _whole_text)
        from .service import texts as texts_module
        account.require(skill)
        wanted = [n for n in dict.fromkeys(names) if not (skill == "pptx" and n.lower() in commands.MANUAL_NAMES)]
        items = [texts_module.Item("section", skill, n, commands._role(role) or "lead", "launcher") for n in wanted]
        fetched = dict(zip((item.key for item in items), texts_module.current().fetch(items, f"guide {skill}"))) if items else {}
    token = commands._FETCHED.set(fetched)
    try:
        for number, name in enumerate(names):
            if number:
                sys.stdout.write("\n")
            code = commands.guide(skill, name, None, False, role)
            if code:
                return code
        return 0
    finally:
        commands._FETCHED.reset(token)


def _checks_itself(argv: list[str]) -> bool:
    """The pptx manual (`skill pptx`, `guide pptx` without a section) runs the update check itself, in the foreground,
    and applies what it finds before it answers (a session's first, a release, a downloaded engine): a detached check
    started a moment before would take the check from it (its attempt counts), and the answer would miss the update."""
    if argv[:2] == ["skill", "pptx"]:
        return True
    rest = argv[2:]
    section = [a for i, a in enumerate(rest) if not a.startswith("-") and not (i and rest[i - 1] in ("--part", "--role"))]
    return argv[:2] == ["guide", "pptx"] and not section


def _run(argv: list[str]) -> int:
    try:
        with core.read_only_scope(bool(argv) and argv[0] in core.READ_ONLY_VERBS):
            code = _dispatch(argv)
        if core.refused():          # learned on the way and not answered yet (a job, a swallowed refusal)
            return core.emit(account.refusal_status())
        return code
    except Status as status:
        return core.emit(status)
    except api.TooLarge as exc:
        return core.emit(core.internal(f"an answer from the Theodore service was longer than {exc.limit} bytes; it was refused and not read further."))
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # never show a traceback to the assistant: it would try to "fix" it
        if core.home_removed():         # a detached job whose folder was uninstalled under it: nothing to say or file
            return 0
        core.log(f"internal error in {argv[:1]}: {exc.__class__.__name__}: {exc}")
        from . import faults
        status = core.internal(f"{exc.__class__.__name__}: {exc}")
        if faults.machine_condition(exc):   # this computer's state or a reader that left (`| head`): said, never filed
            status.auto_report = False
        try:
            return core.emit(status)
        except (OSError, ValueError):       # standard output has no reader any more: nobody is left to tell
            from .hot import release
            release(sys.stdout)
            return 141                      # what a shell gives a command its closed pipe stopped (128 + SIGPIPE)
