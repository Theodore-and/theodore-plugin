"""The service's clock: everything today's commands did on their way that no command needs to wait for (DESIGN §3.1).

- the usage counts (usage.flush, which sends only what is due) and the reports kept for later (outbox.flush);
- the shared requests of conversations that used Theodore, only while the person shares them (conversations.flush),
  and the previews of the slides their requests worked on (previews.flush);
- the update check when it is due by the clock on disk (install.update_due: six hours since the last check by any
  process, a moved channel, a downloaded engine to apply), looked at every minute from the service's start and woken
  by every call (install.check_updates_when_due), run when no call is in flight; and the hourly heartbeat;
- a withdrawal of this computer's access (withdraw.resume), after the workers are stopped;
- the sweeps: specimen folders older than an hour, transient sheet files, dead MCP servers' markers;
- the pool: idle workers retired, statistics of busy ones.
Nothing here is ever on a call's path, and nothing here raises.
"""

from __future__ import annotations

import contextlib
import threading
import time

from .. import core

USAGE_EVERY_S = 300.0
CONVERSATIONS_EVERY_S = 300.0      # shared requests (opt-in): one batch at most per tick, under the server's 30 an hour
CONVERSATIONS_AT_CLOSE_S = 5.0     # and once this long after the last session closed (server.LINGER_S ends it soon after)
OUTBOX_EVERY_S = 300.0
WITHDRAW_EVERY_S = 60.0
SWEEP_EVERY_S = 3600.0
TEXTS_SWEEP_EVERY_S = 60.0
KEEP_WARM_EVERY_S = 45.0           # the texts' kept-alive connection, while a relay is attached (lane D's keep_warm)
UPDATE_EVERY_S = 60.0              # how often the clock asks whether the check is due (a stat): not how often it checks
NUDGE_EVERY_S = 10.0              # a moved channel (install.nudge_update) is acted on at once, when no call is in flight
HEARTBEAT_EVERY_S = 600.0
POOL_EVERY_S = 10.0
MARKERS_EVERY_S = 86400.0
PRUNE_EVERY_S = 86400.0            # the engine's store and caches (`pptx cache prune`; lane E's store.prune), daily
MOST_WAIT_S = 10.0                 # the clock's longest sleep (the shortest job's period)
HOME_GONE_WAIT_S = 1.0          # while the home is missing (an uninstall: the service is stopping): once a second


class Timers:
    def __init__(self, service):
        self.service = service
        self._stop = threading.Event()
        now = time.monotonic()
        self._jobs = [
            [POOL_EVERY_S, self._pool, now + POOL_EVERY_S],
            [TEXTS_SWEEP_EVERY_S, self._texts_sweep, now + TEXTS_SWEEP_EVERY_S],
            [KEEP_WARM_EVERY_S, self._keep_warm, now + KEEP_WARM_EVERY_S],
            [WITHDRAW_EVERY_S, self._withdraw, now + 5.0],
            [USAGE_EVERY_S, self._usage, now + 30.0],
            [OUTBOX_EVERY_S, self._outbox, now + 60.0],
            [CONVERSATIONS_EVERY_S, self._conversations, now + 45.0],
            [HEARTBEAT_EVERY_S, self._heartbeat, now + 120.0],
            [UPDATE_EVERY_S, self._updates_when_due, now + 15.0],
            [NUDGE_EVERY_S, self._nudged, now + NUDGE_EVERY_S],
            [SWEEP_EVERY_S, self._sweep, now + 10.0],
            [MARKERS_EVERY_S, self._markers, now + 15.0],
            [PRUNE_EVERY_S, self._prune, now + 3600.0],
        ]

    def start(self) -> None:
        from .. import install
        self._due = threading.Event()
        self._wake = threading.Event()
        install.set_update_hook(self._woken)        # every call's due check wakes this clock instead of a job
        threading.Thread(target=self._loop, name="service-timers", daemon=True).start()

    def stop(self) -> None:
        from .. import install
        install.set_update_hook(None)
        self._stop.set()
        wake = getattr(self, "_wake", None)
        if wake is not None:
            wake.set()

    def _woken(self) -> None:
        self._due.set()
        self._wake.set()

    def sessions_closed(self) -> None:
        """The last relay went: the service ends before the next tick of the shared requests, so what was asked since
        the last one is sent now (12 Dec 2026: a conversation's last requests waited for another day's use)."""
        for job in self._jobs:
            if job[1] == self._conversations:
                job[2] = min(job[2], time.monotonic() + CONVERSATIONS_AT_CLOSE_S)
        wake = getattr(self, "_wake", None)
        if wake is not None:
            wake.set()

    def next_wait(self) -> float:
        """Seconds until the next job is due (10 s at most): the clock sleeps until then or until a call wakes it, not
        a second at a time (3 Dec CPU matrix: its shortest job runs every 10 s)."""
        now = time.monotonic()
        wait = max(0.05, min(MOST_WAIT_S, min(job[2] for job in self._jobs) - now))
        return max(wait, HOME_GONE_WAIT_S) if getattr(self, "_home_gone", False) else wait

    def _loop(self) -> None:
        while not self._stop.is_set():
            wake = getattr(self, "_wake", None)
            if wake is not None:
                wake.wait(self.next_wait())
                wake.clear()
            elif self._stop.wait(self.next_wait()):
                break
            if self._stop.is_set():
                break
            if not self.service.home_present():
                self._home_gone = True  # removed (an uninstall): the service is stopping, and nothing writes it again;
                continue                # its jobs stay due, so the clock looks again once a second, not at once
            self._home_gone = False
            now = time.monotonic()
            woken = getattr(self, "_due", None)
            if woken is not None and woken.is_set():
                woken.clear()
                self._safely(self._updates_when_due)
            for job in self._jobs:
                every, run, due = job
                if now >= due:
                    job[2] = now + every
                    self._safely(run)

    def _safely(self, run) -> None:
        try:
            run()
        except Exception as exc:  # noqa: BLE001  a timer never ends the service
            self.service.log(f"timer {getattr(run, '__name__', run)}: {exc.__class__.__name__}: {exc}")

    # --- jobs -----------------------------------------------------------------------------------------------------------

    def _pool(self) -> None:
        self.service.pool.tick()

    def _texts_sweep(self) -> None:
        sweep = getattr(self.service.texts, "sweep", None)
        if sweep is not None:
            sweep()

    def _keep_warm(self) -> None:
        keep_warm = getattr(self.service.texts, "keep_warm", None)
        if keep_warm is not None and self.service.relays_attached():
            keep_warm()

    def _withdraw(self) -> None:
        from .. import withdraw
        if not withdraw.pending():
            return
        self.service.log("access withdrawn: stopping the workers, then removing Theodore's files")
        self.service.pool.close("this computer's access was withdrawn")
        with contextlib.suppress(Exception):
            self.service.texts.forget(refused=True)
        withdraw.resume()
        self.service.stop("this computer's access was withdrawn")

    def _usage(self) -> None:
        from .. import usage
        usage.flush()

    def _conversations(self) -> None:
        from .. import conversations, previews
        conversations.flush()
        previews.flush()

    def _outbox(self) -> None:
        from .. import outbox
        outbox.flush()

    def _heartbeat(self) -> None:
        from .. import commands, install
        version = install.selected_engine()
        if version:
            commands._heartbeat(version)            # noqa: SLF001  hourly at most, by its own record

    def _updates_when_due(self) -> None:
        """The update check when it is due by the clock on disk (install.update_due), with no call in flight (an engine
        already on disk may be switched to); busy, it is asked again at the next tick. A moved channel is _nudged's."""
        from .. import install
        if not self.service.router.running and not self.service.draining:
            install.observe_update_jobs()
        state = install.update_state()
        channel_due = install.update_due() and not state.get("nudge_pending")
        plugin_due = install.plugin_update_due(state)
        if not (channel_due or plugin_due):
            return
        if self.service.router.running or self.service.draining:
            if getattr(self, "_due", None) is not None:
                self._due.set()
            return
        if channel_due:
            self._updates()
        else:
            install.start_plugin_update()

    def _updates(self, session_id: str | None = None) -> None:
        """install.check_updates as the first command of a session runs it (that session's id names it new)."""
        from .. import install
        from . import context
        ctx = context.CallContext(session=session_id or "", env={"CLAUDE_CODE_SESSION_ID": session_id} if session_id else {})
        with context.entered(ctx):
            install.background_update_check()

    def _nudged(self) -> None:
        """The channel moved since the last check (licence or guide answer): the engine and client update job starts now,
        in the background, once the service has no call in flight (a hand-over is safe). The mark is cleared first, so
        a failed check waits for the six-hour tick or the next new version."""
        from .. import install
        if not install.update_state().get("nudge_pending"):
            return
        if self.service.router.running or self.service.draining:
            return
        install.save_update_state(nudge_pending=False)
        self.service.log("the channel moved: checking for the update now")
        self._updates_forced()

    def _updates_forced(self) -> None:
        from .. import install
        from . import context
        with context.entered(context.CallContext(session="", env={})):
            install.background_update_check(force=True)

    def session_opened(self, session) -> None:
        """Nothing more at a session's open: its first skill load (`skill pptx`, run in this service) checks for updates
        for that session, as before, and this clock checks whenever the check is due by the clock on disk."""
        del session

    def _sweep(self) -> None:
        from .. import specimens
        specimens.sweep()

    def _prune(self) -> None:
        """Once a day, when nothing runs: `pptx cache prune` on a warm worker (fragments, pages and emits no record
        names after 7 days, archives after 30, the store under its cap: C3 "Finish, restore, prune")."""
        if self.service.router.running or self.service.draining:
            return
        self.service.internal_call("pptx", ["cache", "prune"])

    def _markers(self) -> None:
        """state/servers/<pid>: the markers today's MCP servers left; one naming a dead process goes."""
        from . import endpoint
        folder = core.home().state / "servers"
        if not folder.is_dir():
            return
        for marker in folder.iterdir():
            with contextlib.suppress(OSError, ValueError):
                if marker.name.isdigit() and not endpoint.pid_alive(int(marker.name)):
                    marker.unlink()
