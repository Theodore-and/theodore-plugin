"""The service's clocks between calls (3 Dec CPU matrix): the service woke twice a second, its timers once a second and a
Studio deck's part watch ten times a second for twenty minutes after each save, for checks that wait seconds. Each now
looks at its fast pace only while there is something to look for, and its answers are as before."""

from __future__ import annotations

import os
import sys
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # also when run as tests.<module>
import support  # noqa: E402,F401  (puts the client on the path)

from theodore_client.service import ahead, server, timers  # noqa: E402


class TheServiceTick(unittest.TestCase):
    def service(self, running: int, deadline: float | None, draining: bool = False):
        svc = SimpleNamespace(router=SimpleNamespace(running=running), idle_deadline=lambda: deadline, draining=draining)
        return svc

    def test_a_hand_over_past_the_idle_end_ticks_at_its_pace_not_twenty_times_a_second(self):
        wait = server.Service._tick_wait
        self.assertEqual(wait(self.service(0, time.monotonic() - 5, draining=True)), server.TICK_S)

    def test_it_ticks_fast_while_a_call_runs_slowly_otherwise_and_never_past_the_idle_end(self):
        wait = server.Service._tick_wait
        self.assertEqual(wait(self.service(1, None)), server.TICK_S)
        self.assertEqual(wait(self.service(0, None)), server.IDLE_TICK_S)
        self.assertGreater(server.IDLE_TICK_S, server.TICK_S)
        soon = wait(self.service(0, time.monotonic() + 0.3))
        # deadline - now is (t + 0.3) - t: on Windows both monotonic() reads can land in the same clock tick, and the
        # float subtraction then gives 0.30000000000018 (CI windows-x64, 5 Dec 2026), not more time.
        self.assertLessEqual(soon, 0.3 + 1e-9)
        self.assertGreaterEqual(wait(self.service(0, time.monotonic() - 5)), 0.05)


class TheTimers(unittest.TestCase):
    def test_the_shared_requests_are_sent_soon_after_the_last_session_closes(self):
        """The service ends LINGER_S after the last relay: a tick five minutes away never came."""
        from theodore_client.service import server
        clock = timers.Timers(mock.Mock())
        job = next(job for job in clock._jobs if job[1] == clock._conversations)      # noqa: SLF001
        job[2] = time.monotonic() + timers.CONVERSATIONS_EVERY_S
        clock.sessions_closed()
        self.assertLess(job[2] - time.monotonic(), server.LINGER_S / 4)
        job[2] = time.monotonic() - 1                                                  # due already: never later
        before = job[2]
        clock.sessions_closed()
        self.assertEqual(job[2], before)

    def test_it_sleeps_until_its_next_job_not_a_second_at_a_time(self):
        clock = timers.Timers(mock.Mock())
        # Both monotonic() reads in one clock tick, always (Windows' 15.6 ms tick did it on hosted windows-2022, 7 Dec
        # 2026): at this instant (now + 2.0) - now is 2.000000000000057 in floating point (the value the gate saw), not more time; the bound
        # allows that rounding, as the test above does.
        now = 511.4507601686302
        with mock.patch.object(timers.time, "monotonic", return_value=now):
            for job in clock._jobs:
                job[2] = now + 3600.0
            self.assertEqual(clock.next_wait(), timers.MOST_WAIT_S)
            clock._jobs[0][2] = now + 2.0
            self.assertGreater(clock.next_wait(), 2.0, "the instant that rounds up (the injection itself)")
            self.assertLessEqual(clock.next_wait(), 2.0 + 1e-9)
        now = time.monotonic()                      # and on the real clock
        for job in clock._jobs:
            job[2] = now + 3600.0
        clock._jobs[0][2] = now + 2.0
        self.assertLessEqual(clock.next_wait(), 2.0 + 1e-9)
        self.assertGreater(clock.next_wait(), 1.0)
        clock._jobs[0][2] = now - 1.0
        self.assertEqual(clock.next_wait(), 0.05)

    def test_a_calls_due_check_wakes_it_and_it_runs_the_update_check(self):
        service = mock.Mock()
        service.home_present.return_value = True
        clock = timers.Timers(service)
        now = time.monotonic()
        for job in clock._jobs:
            job[2] = now + 3600.0
        ran = threading.Event()
        clock._updates_when_due = lambda: ran.set()
        with mock.patch("theodore_client.install.set_update_hook"):
            clock.start()
            try:
                time.sleep(0.2)
                clock._woken()   # what install.check_updates_when_due's hook does on a call
                self.assertTrue(ran.wait(5.0), "woken by the call, not after its 10 s sleep")
            finally:
                clock.stop()


class TheTimersWithoutAHome(unittest.TestCase):
    def test_while_the_home_is_missing_it_looks_once_a_second_not_twenty_times(self):
        service = mock.Mock()
        looks = []
        service.home_present.side_effect = lambda: looks.append(time.monotonic()) or False
        clock = timers.Timers(service)
        now = time.monotonic()
        for job in clock._jobs:
            job[2] = now - 1.0          # every job overdue: what an absent home leaves them
        with mock.patch("theodore_client.install.set_update_hook"):
            clock.start()
            try:
                time.sleep(1.6)
            finally:
                clock.stop()
        self.assertLessEqual(len(looks), 3, f"{len(looks)} looks in 1.6 s")


class TheStudioPartWatch(unittest.TestCase):
    def part(self, changed_ago: float, ahead_running=False, ready=False):
        burst = SimpleNamespace(changed=time.monotonic() - changed_ago)
        return SimpleNamespace(burst=burst, ahead=object() if ahead_running else None,
                               ready_since=time.monotonic() if ready else None)

    def test_it_looks_fast_after_a_save_or_with_an_ahead_on_its_way_and_slower_once_quiet(self):
        watch = ahead.Ahead.__new__(ahead.Ahead)
        watch.lock = threading.Lock()
        self.assertEqual(watch._pace([self.part(0.5)]), ahead.POLL_S)
        self.assertEqual(watch._pace([self.part(60, ahead_running=True)]), ahead.POLL_S)
        self.assertEqual(watch._pace([self.part(60, ready=True)]), ahead.POLL_S)
        self.assertAlmostEqual(watch._pace([self.part(5)]), ahead.POLL_S * 5)
        self.assertAlmostEqual(watch._pace([self.part(60)]), ahead.POLL_S * 20)
        self.assertEqual(watch._pace([self.part(60), self.part(0.5)]), ahead.POLL_S)  # the most recent save counts
        looks = ahead.SOON_S / ahead.POLL_S + (ahead.QUIET_S - ahead.SOON_S) / (ahead.POLL_S * 5) \
            + (ahead.WATCH_FOR_S - ahead.QUIET_S) / (ahead.POLL_S * 20)
        self.assertLess(looks, ahead.WATCH_FOR_S / ahead.POLL_S / 10)   # 20 minutes after a save: 10x fewer looks


if __name__ == "__main__":
    unittest.main()
