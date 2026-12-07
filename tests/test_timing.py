"""Timed tests and the report-only timing row (tests/support.py, ci/timing_row.py, gate-jobs.yml's timing jobs).

A test whose pass depends on the wall clock or on CPU time as a speed figure (how fast the hook answers, how long a
pattern may take) names one bound, is marked @timing_test and checks it through assert_within_bound: twice the bound in
the blocking rows, the bound itself in the report-only row, whose failures open issues and never block a release.

A bound that tells two behaviours apart (an answer at once against a wait of the full network timeout; requests side by
side against one after another) is a functional assertion: it stays blocking at its own bound and is listed in
BEHAVIOUR_BOUNDS below, so a new timed assertion anywhere else fails here until it is classed one way or the other.
"""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import support
from support import ROOT, assert_within_bound, timing_test

TESTS = ROOT / "tests"
# an upper bound on a value whose name says it is a time
TIMED_VALUE = re.compile(r"\b(monotonic|perf_counter|process_time|thread_time|took|elapsed|median|duration|times|began|"
                         r"begun|started|seconds|child_seconds)\b")
# (module, function): the bounds that tell two behaviours apart (module docstring); each blocks at its own value
BEHAVIOUR_BOUNDS = {
    ("test_client.py", "test_a_guide_that_meets_the_engine_lock_of_the_setup_job_answers_setup_in_progress_quickly"),
    ("test_client_addresses.py", "test_a_dead_first_address_falls_over_to_the_next_and_is_remembered"),
    ("test_client_addresses.py", "test_a_hanging_first_address_costs_once_across_processes"),
    ("test_client_addresses.py", "test_the_usage_send_gets_through_a_hanging_first_address_on_a_new_computer"),
    ("test_client_addresses.py", "test_the_request_timeout_still_bounds_the_whole_connection"),
    ("test_client_addresses.py", "test_a_kept_address_that_stopped_working_is_replaced_and_an_old_one_is_not_used"),
    ("test_crash_ports.py", "test_set_and_inherited"),
    ("test_fault_reports.py", "test_filing_is_off_the_answers_path"),
    ("test_first_start.py", "test_a_worker_that_never_ends_is_stopped_and_the_install_goes_on"),
    ("test_front.py", "test_one_shot_when_the_service_cannot_start"),
    ("test_front.py", "test_initialize_and_tools_list_are_answered_at_once"),
    ("test_handover_and_console.py", "test_a_service_that_was_not_handed_over_does_not_wait"),
    ("test_handover_and_console.py", "test_it_never_waits_longer_than_the_bound"),
    ("test_installer.py", "test_registration_and_welcome_precede_the_end_of_background_downloads"),
    ("test_installer.py", "test_a_dead_first_address_falls_over_to_the_next_and_is_remembered"),
    ("test_installer.py", "test_every_address_dead_fails_within_bounds"),
    ("test_launcher.py", "test_a_cut_command_line_is_refused_once_and_the_launcher_returns"),
    ("test_launcher.py", "test_uninstall_without_python_gives_the_keychain_ten_seconds"),
    ("test_launcher.py", "test_a_keychain_call_that_ignores_sigterm_is_killed"),
    ("test_mcp.py", "test_five_calls_sent_at_once_finish_together"),
    ("test_mcp.py", "test_the_sheets_of_one_call_are_asked_for_side_by_side"),
    ("test_outbox.py", "test_a_report_whose_answer_was_lost_is_not_delivered_twice"),
    ("test_proxy_review.py", "check_block_page"),
    ("test_release_and_moved_app.py", "test_a_service_without_the_route_or_no_connection_stops_neither"),
    ("test_repo.py", "test_the_installer_line_tries_three_times_and_runs_nothing_when_every_try_failed"),
    ("test_service.py", "test_modes_secret_and_refusals"),
    ("test_service.py", "test_short_calls_answered_while_a_long_call_runs_and_fifteen_at_once"),
    ("test_service.py", "test_a_worker_gone_while_a_child_holds_its_pipe_is_noticed_at_once"),
    ("test_service.py", "test_a_part_apply_that_runs_on_is_stopped_at_the_part_ceiling_and_told_what_to_do"),
    ("test_service.py", "test_a_command_behind_one_past_its_own_bound_is_told_the_engine_is_busy_at_once"),
    ("test_service.py", "test_it_yields_to_calls_and_a_failure_never_stops_the_service"),
    ("test_service.py", "test_a_call_queued_longer_than_a_start_starts_one"),
    ("test_service.py", "test_no_worker_starts_beside_a_long_call_and_a_call_that_waits_gets_one_at_once"),
    ("test_service.py", "test_a_burst_on_workers_still_warming_is_gathered_onto_them_at_once"),
    ("test_service.py", "test_an_apply_on_a_newer_save_cancels_the_ahead_and_goes_at_once"),
    ("test_service.py", "test_an_apply_after_its_newer_save_is_built_ahead_waits_for_that_ahead_only"),
    ("test_service.py", "test_a_call_that_finds_no_idle_worker_takes_the_aheads"),
    ("test_service.py", "test_a_designers_apply_never_waits_behind_another_parts_ahead"),
    ("test_service.py", "test_applies_that_waited_for_one_ahead_come_to_the_gathering_as_a_group"),
    ("test_service.py", "test_a_part_still_on_its_way_when_the_window_closes_is_waited_for"),
    ("test_service.py", "test_a_burst_whose_every_part_is_in_goes_at_once"),
    ("test_service.py", "test_ctrl_c_cancels_the_call_and_waits_for_its_end"),
    ("test_sessions.py", "test_a_slow_service_costs_two_seconds_at_most"),
    ("test_update_due.py", "test_it_asks_a_minute_after_its_start_and_then_every_minute_whatever_its_age"),
    ("test_usage.py", "test_a_slow_service_is_abandoned_after_two_seconds_and_the_lines_stay"),
    ("test_usage.py", "test_a_slow_service_does_not_hold_up_finish"),
}
# not a time at all: a stored timestamp against now plus a day
NOT_TIMED = {("test_client.py", "test_a_document_dated_in_the_future_is_not_applied_and_a_reset_recovers")}


def modules():
    for path in sorted(TESTS.glob("test_*.py")):
        source = path.read_text(encoding="utf-8")
        yield path, source, ast.parse(source)


def functions(tree):
    return [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]


def raw_upper_bounds(source, fn):
    """The upper-bound assertions in `fn` on a value named as a time, written without assert_within_bound."""
    for node in ast.walk(fn):
        value = None
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args:
            if node.func.attr in ("assertLess", "assertLessEqual"):
                value = node.args[0]
            elif node.func.attr == "assertTrue" and isinstance(node.args[0], ast.Compare) \
                    and any(isinstance(op, (ast.Lt, ast.LtE)) for op in node.args[0].ops):
                value = node.args[0]
        elif isinstance(node, ast.Assert) and isinstance(node.test, ast.Compare) \
                and any(isinstance(op, (ast.Lt, ast.LtE)) for op in node.test.ops):
            value = node.test
        if value is not None and TIMED_VALUE.search(ast.get_source_segment(source, value) or ""):
            yield node.lineno


def calls(fn, name):
    return any(isinstance(n, ast.Call) and ((isinstance(n.func, ast.Name) and n.func.id == name)
                                            or (isinstance(n.func, ast.Attribute) and n.func.attr == name)) for n in ast.walk(fn))


def marked(fn):
    return any((isinstance(d, ast.Name) and d.id == "timing_test") for d in fn.decorator_list)


class Classification(unittest.TestCase):
    def test_every_timed_bound_is_a_timing_test_or_a_listed_behaviour_bound(self):
        found, unlisted = set(), []
        for path, source, tree in modules():
            if path.name == "test_timing.py":
                continue
            for fn in functions(tree):
                lines = list(raw_upper_bounds(source, fn))
                if not lines:
                    continue
                key = (path.name, fn.name)
                found.add(key)
                if key not in BEHAVIOUR_BOUNDS | NOT_TIMED:
                    unlisted.append(f"{path.name}:{lines[0]} {fn.name}")
        self.assertEqual(unlisted, [], "a timed bound outside assert_within_bound: make it a @timing_test (a speed "
                                       "figure) or list it in BEHAVIOUR_BOUNDS (it tells two behaviours apart)")
        self.assertEqual(sorted((BEHAVIOUR_BOUNDS | NOT_TIMED) - found), [], "listed, but no longer there")

    def test_no_test_applies_a_factor_of_its_own(self):
        for path, source, _tree in modules():
            if path.name == "test_timing.py":
                continue
            with self.subTest(path.name):
                self.assertNotRegex(source, r"\bwall_bound\(|TIMING_FACTOR|THEODORE_CI_HOSTED|THEODORE_TIMING_ROW",
                                    "the factor is tests/support.py's alone")

    def test_every_marked_test_checks_a_bound_and_every_check_is_in_a_marked_test(self):
        timed = []
        for path, _source, tree in modules():
            if path.name == "test_timing.py":
                continue
            for cls in [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]:
                methods = {f.name: f for f in cls.body if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef))}
                checkers = {name for name, f in methods.items() if calls(f, "assert_within_bound")}
                helpers = checkers - {n for n in checkers if n.startswith("test_")}
                for name, f in methods.items():
                    checks = name in checkers or any(calls(f, h) for h in helpers)
                    if marked(f):
                        timed.append(f"{path.stem}.{cls.name}.{name}")
                        self.assertTrue(checks, f"{path.name} {name}: marked @timing_test, checks no bound")
                    elif name.startswith("test_"):
                        self.assertFalse(checks, f"{path.name} {name}: checks a timed bound, not marked @timing_test")
        # what the report-only row runs (ci/timing_row.py): the hook's timings, the redaction's patterns, the deadlines
        for expected in ("test_conversations.TheHookLine.test_pre_tool_use_near_cap_stays_under_300_ms_in_bash",
                         "test_conversations.TheHookLine.test_workspace_rejects_dense_payloads_quickly",
                         "test_redact.Pathological.test_each_finishes_in_under_a_second",
                         "test_installer.Installer.test_foreground_deadline_cuts_off_a_slow_bootstrap"):
            self.assertIn(expected, timed)


class TwiceTheBound(unittest.TestCase):
    """The rule (tests/support.py): a value between the bound and twice it passes a blocking row and fails the
    report-only row; past twice it fails both. Measured values are given, not timed: nothing here depends on the clock."""

    @timing_test
    def probe(self):
        pass

    def check(self, factor, measured, bound=0.3):
        case = TwiceTheBound("probe")
        with mock.patch.object(support, "TIMING_FACTOR", factor):
            try:
                assert_within_bound(case, measured, bound, "probe")
            except AssertionError as failure:
                return str(failure)
        return None

    def test_the_rows_factors(self):
        code = "import sys; sys.path.insert(0, 'tests'); import support; print(support.TIMING_FACTOR)"
        for row, factor in ((None, "2.0"), ("report", "1.0"), ("blocking", "2.0")):
            env = {k: v for k, v in os.environ.items() if k != "THEODORE_TIMING_ROW"}
            if row:
                env["THEODORE_TIMING_ROW"] = row
            with self.subTest(row=row):
                done = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), env=env, capture_output=True, text=True)
                self.assertEqual(done.stdout.strip(), factor, done.stderr)

    def test_between_once_and_twice_passes_blocking_and_fails_the_report_row(self):
        self.assertIsNone(self.check(2.0, 0.45))
        self.assertIn("0.450 s, not under 0.300 s", self.check(1.0, 0.45))

    def test_past_twice_fails_both(self):
        self.assertIn("0.650 s, not under 0.600 s", self.check(2.0, 0.65))
        self.assertIsNotNone(self.check(1.0, 0.65))

    def test_under_the_bound_passes_both(self):
        self.assertIsNone(self.check(1.0, 0.29))
        self.assertIsNone(self.check(2.0, 0.29))

    def test_a_check_in_an_unmarked_test_fails(self):
        with self.assertRaisesRegex(AssertionError, "not marked @timing_test"):
            assert_within_bound(self, 0.0, 1.0)

    def test_the_report_row_records_each_failure_for_its_issue(self):
        with tempfile.TemporaryDirectory() as folder:
            record = Path(folder) / "records.jsonl"
            with mock.patch.dict(os.environ, {"THEODORE_TIMING_RECORD": str(record)}):
                self.assertIsNotNone(self.check(1.0, 0.45))
                self.assertIsNone(self.check(1.0, 0.1))
            lines = [json.loads(line) for line in record.read_text().splitlines()]
        # the module's name as the suite loaded it (test_timing, or tests.test_timing on Windows)
        self.assertEqual(lines, [{"test": f"{__name__}.TwiceTheBound.probe", "measured": 0.45, "bound": 0.3, "unit": "s",
                                  "factor": 1.0}])


class TheRow(unittest.TestCase):
    def jobs(self):
        text = (ROOT / ".github" / "workflows" / "gate-jobs.yml").read_text()
        return text, dict(re.findall(r"^  ([\w-]+):\n(.*?)(?=^  [\w-]+:\n|\Z)", text.split("\njobs:\n", 1)[1], re.M | re.S))

    def test_the_timing_row_decides_nothing_and_its_issues_run_no_code(self):
        text, jobs = self.jobs()
        timing, issues = jobs["timing"], jobs["timing-issues"]
        for block in ("REQUIRED_PARTS", "JOB_ROWS", "UNMARKED_PARTS"):
            found = re.search(r"^  %s: \|\n((?:    \S.*\n)+)" % block, text, re.M)
            self.assertNotIn("timing", found.group(1) if found else "", block)
        self.assertIn("continue-on-error: true", timing)
        self.assertRegex(timing, r"permissions:\n      contents: read\n    outputs:")
        self.assertIn("vars.THEODORE_TIMING_ROW == 'on'", timing, "behind its switch")
        self.assertIn("runs-on: [self-hosted, macOS, theodoreci]", timing)
        self.assertNotIn("gate-result-", timing, "no log the status job reads for a test-failure mark")
        self.assertNotIn("actions/checkout", issues)
        self.assertRegex(issues, r"permissions:\n      issues: write\n    steps:")
        self.assertNotIn("timing", re.search(r"^    needs: \[(.*)\]$", jobs["status"], re.M).group(1))
        self.assertIn("  issues: write\n", (ROOT / ".github" / "workflows" / "gate.yml").read_text())

    @unittest.skipIf(os.name == "nt" or not shutil.which("jq"), "the issue job's lines run on a POSIX runner (bash, jq)")
    def test_an_issue_per_failed_test_and_a_comment_while_it_is_open(self):
        done = subprocess.run(["bash", str(ROOT / ".github" / "ci" / "timing-issues.test.sh"), str(ROOT), "owner:plugin"],
                              capture_output=True, text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)


if __name__ == "__main__":
    unittest.main()
