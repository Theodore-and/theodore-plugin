"""Texts and sheets served online on every call (contract C6, service/texts.py): one request per call, conditional when
the body is held, the body held in this process's memory only; a call's items in one batch; the single routes from a
service without the batch route; the shell route's sheet files per session; nothing served without its request."""

from __future__ import annotations

import json
import os
from contextlib import ExitStack
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # also when run as tests.<module>
import support  # noqa: E402,F401  (puts the client on the path)
from fake_api import FakeApi, mark_like_the_service, sha256_hex  # noqa: E402
from theodore_client import api, commands, core, install, specimens  # noqa: E402
from theodore_client.service import texts as texts_module  # noqa: E402

JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00" + b"sheet bytes " * 50 + b"\xff\xd9"
NO_PROXY = {k: "" for k in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy", "NO_PROXY", "no_proxy")}
ENTRY = "# Deck design\n\nENTRY é—“quoted”\n" + "".join(f"line {i:04d}\n" for i in range(50))


class TextsCase(unittest.TestCase):
    def setUp(self):
        self.fake = FakeApi().start()
        self.addCleanup(self.fake.stop)
        self.fake.installations["iid-1"] = {"secret": "secret-1", "revoked": False, "gen": 1, "meta": {}}
        self.fake.guides["deck-design"][""] = ENTRY
        self.fake.guides["deck-design"]["critique"] = "# Critique\n\nCRITIQUE TEXT\n<!-- theodore:if lead -->\nLEAD ONLY\n<!-- theodore:end -->\n"
        self.fake.specimens.update({"a.jpg": JPEG, "b.jpg": JPEG + b"b", "HC3.jpg": JPEG + b"hc3"})
        self.fake.guide_index = {"version": "g1", "sections": [{"name": "critique"}], "specimens": [{"file": "a.jpg"}, {"file": "b.jpg"}, {"file": "HC3.jpg"}]}
        home = Path(tempfile.mkdtemp(prefix="theodore-texts-"))
        self.addCleanup(shutil.rmtree, home, True)
        (home / "bin").mkdir()
        (home / "bin" / "launcher.json").write_text(json.dumps({"api_base": self.fake.base, "dl_base": self.fake.base}))
        saved = (core._HOME, core._CONFIG, core._REFUSAL, core._REFUSAL_EMITTED)
        core._HOME, core._CONFIG, core._REFUSAL, core._REFUSAL_EMITTED = core.Home(home), None, None, False
        self.addCleanup(lambda: setattr(core, "_HOME", saved[0]) or setattr(core, "_CONFIG", saved[1])
                        or setattr(core, "_REFUSAL", saved[2]) or setattr(core, "_REFUSAL_EMITTED", saved[3]))
        self.enterContext(mock.patch.dict(os.environ, {**NO_PROXY, "THEODORE_HOME": str(home), "THEODORE_CREDENTIAL_STORE": "file",
                                                       "THEODORE_WORK_DIR": str(home / "work")}))
        self.home = home
        self.pool = api.KeptAlive()
        self.addCleanup(self.pool.close)
        self.texts = texts_module.Texts(credential=lambda: "secret-1", require=lambda skill: {"plan": "beta"}, pool=self.pool)
        self.addCleanup(self.texts.close)

    def posts(self) -> list[dict]:
        return [r for r in self.fake.requests if r["path"] == "/v1/guide/batch"]


class OneRequestPerCall(TextsCase):
    def test_a_text_is_fetched_then_held_and_every_call_still_asks(self):
        first = self.texts.guide("deck-design", ["critique"], None)
        second = self.texts.guide("deck-design", ["critique"], None)
        self.assertEqual(first, second)
        self.assertIn("CRITIQUE TEXT", first[0])
        self.assertEqual(len(self.posts()), 2, "one request per call, the second conditional")
        self.assertEqual(self.fake.served["guide", "critique", 200], 1)
        self.assertEqual(self.fake.served["guide", "critique", 304], 1)
        self.assertEqual(self.pool.opened, 1, "both on one kept-alive connection")
        self.assertEqual(self.fake.batches[1][0]["etag"][:4], '"b1-')

    def test_several_sections_and_the_role_go_in_one_request(self):
        got = self.texts.guide("deck-design", [None, "critique"], "slide")
        self.assertEqual(len(self.posts()), 1)
        self.assertEqual([item["role"] for item in self.fake.batches[0]], ["slide", "slide"])
        self.assertIn("ENTRY", got[0])
        self.assertNotIn("LEAD ONLY", got[1])
        self.assertIn("LEAD ONLY", self.texts.guide("deck-design", ["critique"], None)[0], "the lead's text is held apart")

    def test_the_tool_and_the_launcher_wordings_are_held_apart(self):
        self.texts.guide("deck-design", ["critique"], None, bindings="tool")
        self.texts.guide("deck-design", ["critique"], None, bindings="launcher")
        self.assertEqual([batch[0]["bindings"] for batch in self.fake.batches], ["tool", "launcher"])
        self.assertNotIn("etag", self.fake.batches[1][0], "nothing held for the launcher's wording yet")
        self.texts.guide("deck-design", ["critique"], None, bindings="chat")      # the chat's tool wording is the tool's
        self.assertEqual(self.fake.batches[2][0]["bindings"], "tool")
        self.assertIn("etag", self.fake.batches[2][0])

    def test_a_changed_text_is_sent_again(self):
        self.texts.guide("deck-design", ["critique"], None)
        self.fake.guides["deck-design"]["critique"] = "# Critique\n\nNEW TEXT\n"
        self.assertIn("NEW TEXT", self.texts.guide("deck-design", ["critique"], None)[0])
        self.assertEqual(self.fake.served["guide", "critique", 200], 2)

    def test_an_unknown_section_names_the_sections_there_are(self):
        with self.assertRaises(core.Status) as caught:
            self.texts.guide("deck-design", ["nothing-here"], None)
        self.assertEqual(caught.exception.name, "USAGE")

    def test_concurrent_calls_all_answer(self):
        results, errors = [], []
        start = threading.Barrier(5)

        def one(section):
            start.wait()
            try:
                results.append(self.texts.guide("deck-design", [section], None)[0])
            except Exception as exc:        # noqa: BLE001
                errors.append(exc)
        threads = [threading.Thread(target=one, args=(section,)) for section in (None, "critique", None, "critique", None)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(30)
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 5)
        self.assertEqual(len(self.posts()), 5)


class Sheets(TextsCase):
    def test_sheets_come_in_one_request_and_a_held_one_is_confirmed(self):
        got = self.texts.specimens(["a.jpg", "b.jpg"])
        self.assertEqual([(name, raw, note) for name, raw, note in got], [("a.jpg", JPEG, None), ("b.jpg", JPEG + b"b", None)])
        self.assertEqual(len(self.posts()), 1)
        again = self.texts.specimens(["b.jpg", "a.jpg"])
        self.assertEqual([raw for _n, raw, _note in again], [JPEG + b"b", JPEG])
        self.assertEqual(len(self.posts()), 2, "every call sends its request")
        self.assertEqual(self.fake.served["specimen", "a.jpg", 304], 1)
        self.assertEqual(self.fake.served["specimen", "a.jpg", 200], 1)

    def test_a_missing_sheet_gets_a_note_and_the_others_come(self):
        got = self.texts.specimens(["a.jpg", "HC4.jpg"])
        self.assertEqual(got[0][1], JPEG)
        self.assertIsNone(got[1][1])
        self.assertIn("no such sheet: HC4.jpg", got[1][2])
        self.assertIn("HC3", got[1][2], "the nearest real names, from the index")

    def test_a_marked_sheet_is_kept_as_sent(self):
        self.fake.specimen_mark = b"token-1"
        raw = self.texts.specimens(["a.jpg"])[0][1]
        self.assertEqual(raw, mark_like_the_service(JPEG, b"token-1"))
        self.assertEqual(specimens.content_sha256(raw), sha256_hex(JPEG))

    def test_a_sheet_that_did_not_arrive_as_sent_is_refused(self):
        self.fake.specimen_sha = "0" * 64
        with self.assertRaises(core.Status) as caught:
            self.texts.specimens(["a.jpg"])
        self.assertEqual(caught.exception.name, "RETRY")


class SheetFiles(TextsCase):
    def test_files_go_in_the_sessions_private_folder_and_go_with_it(self):
        got = self.texts.sheet_files(["a.jpg", "b.jpg"], session="session-1")
        folder = self.home / "work" / "scratch" / "sheets" / "session-1"
        self.assertEqual([path.parent for _n, path, _note in got], [folder, folder])
        self.assertEqual(got[0][1].read_bytes(), JPEG)
        if sys.platform == "win32":
            # Windows has no POSIX modes: the folder's access list is this user alone, set whole, nothing inherited
            # (specimens._make_private), and the file inherits it; as test_hardening checks the shell route's sheets.
            for target in (folder, got[0][1]):
                acl = subprocess.run(["icacls", str(target)], capture_output=True, text=True).stdout
                for other in ("BUILTIN\\Users", "Everyone", "Authenticated Users", "BUILTIN\\Administrators", "NT AUTHORITY\\SYSTEM"):
                    self.assertNotIn(other, acl, acl)
                self.assertEqual(len([line for line in acl.splitlines() if ":(" in line]), 1, acl)
            self.assertNotIn("(I)", subprocess.run(["icacls", str(folder)], capture_output=True, text=True).stdout)
        else:
            self.assertEqual(stat.S_IMODE(os.stat(folder).st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(os.stat(got[0][1]).st_mode), 0o600)
        self.assertTrue(got[0][1].name.endswith("-a.jpg"))
        again = self.texts.sheet_files(["a.jpg"], session="session-1")
        self.assertEqual(again[0][1], got[0][1], "the same sheet: the same file, after its request was answered 304")
        self.assertEqual(self.fake.served["specimen", "a.jpg", 304], 1)
        fresh = texts_module.Texts(credential=lambda: "secret-1", require=lambda skill: {}, pool=self.pool)
        self.assertEqual(fresh.sheet_files(["a.jpg"], session="session-1")[0][1], got[0][1],
                         "a process holding nothing in memory: the session's file is its held copy, confirmed by a 304")
        self.assertEqual(self.fake.served["specimen", "a.jpg", 304], 2)
        self.assertEqual(self.fake.served["specimen", "a.jpg", 200], 1)
        self.fake.specimens["a.jpg"] = JPEG + b"v2"
        changed = self.texts.sheet_files(["a.jpg"], session="session-1")[0][1]
        self.assertNotEqual(changed, got[0][1])
        self.assertEqual(changed.read_bytes(), JPEG + b"v2")
        self.texts.session_closed("session-1")
        self.assertFalse(folder.exists())

    def test_files_older_than_15_minutes_go(self):
        old = self.texts.sheet_files(["a.jpg"], session="s")[0][1]
        fresh = self.texts.sheet_files(["b.jpg"], session="s")[0][1]
        past = time.time() - texts_module.SHEET_FILES_KEEP_S - 5
        os.utime(old, (past, past))
        self.texts.sweep()
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())

    def test_a_file_dated_a_moment_ahead_of_the_clock_is_kept_and_one_far_ahead_goes(self):
        # On Windows before Python 3.13 time.time() ticks every 15.6 ms while the file system dates finer, so a sheet
        # just written can read as a few milliseconds "in the future": release/0.5.0's Windows job swept one so.
        near = self.texts.sheet_files(["a.jpg"], session="s")[0][1]
        far = self.texts.sheet_files(["b.jpg"], session="s")[0][1]
        soon = time.time() + 2
        os.utime(near, (soon, soon))
        ahead = time.time() + specimens.AHEAD_SECONDS + 60
        os.utime(far, (ahead, ahead))
        self.texts.sweep()
        self.assertTrue(near.exists(), "a moment ahead of the clock: recent")
        self.assertFalse(far.exists(), "far ahead of it: not trusted to be recent")

    def test_never_in_the_working_folder(self):
        work = Path(tempfile.mkdtemp(prefix="theodore-cwd-"))
        self.addCleanup(shutil.rmtree, work, True)
        before = os.getcwd()
        os.chdir(work)
        self.addCleanup(os.chdir, before)
        path = self.texts.sheet_files(["a.jpg"], session=None)[0][1]
        self.assertNotIn(work.resolve(), path.resolve().parents)
        self.assertEqual(path.parent.name, "shell")


class Refusals(TextsCase):
    def test_a_revoked_device_gets_nothing_held(self):
        self.texts.guide("deck-design", ["critique"], None)
        self.fake.installations["iid-1"]["revoked"] = True
        with mock.patch.object(texts_module.credentials, "delete"), mock.patch.object(texts_module.account, "delete_token"):
            with self.assertRaises(core.Status) as caught:
                self.texts.guide("deck-design", ["critique"], None)
        self.assertIn(caught.exception.name, ("SIGN_IN_REQUIRED", "SIGN_IN_PENDING"))
        self.assertEqual(len(self.texts._held), 0, "nothing held after a refusal")

    def test_offline_serves_nothing_from_memory(self):
        self.texts.guide("deck-design", ["critique"], None)
        self.fake.down = True
        with self.assertRaises(core.Status) as caught:
            self.texts.guide("deck-design", ["critique"], None)
        self.assertEqual(caught.exception.name, "OFFLINE")

    def test_a_skill_the_plan_lacks_is_refused_as_on_the_single_routes(self):
        self.fake.features = ["pptx"]
        with mock.patch.object(texts_module.account, "delete_token"), mock.patch.object(api, "_signed_out"):
            with self.assertRaises(core.Status) as caught:
                self.texts.guide("deck-design", ["critique"], None)
        self.assertEqual(caught.exception.name, "NO_ENTITLEMENT")


class ServerBlips(TextsCase):
    """A batch answered 500, 502, 503 or 504 is a failure of the service, not a refusal: sent once more a moment later
    (it only reads), and nothing held is dropped (25 Nov: fifteen 500s in four seconds on production, then none)."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(texts_module, "BLIP_PAUSE_SECONDS", 0.0))

    def test_one_5xx_is_sent_once_more_and_the_call_answers(self):
        self.texts.guide("deck-design", ["critique"], None)
        self.fake.batch_failures = [500]
        again = self.texts.guide("deck-design", ["critique"], None)
        self.assertIn("CRITIQUE TEXT", again[0])
        self.assertEqual(len(self.posts()), 3, "the first call, then the failed batch and the one sent again")
        self.assertEqual(self.fake.batches[1], [], "the failed one was not answered")
        self.assertEqual(self.fake.batches[2][0]["etag"][:4], '"b1-', "still conditional: what was held stayed")
        self.assertEqual(self.fake.served["guide", "critique", 304], 1)

    def test_two_in_a_row_answer_retry_and_what_is_held_stays(self):
        self.texts.guide("deck-design", ["critique"], None)
        self.fake.batch_failures = [503, 503]
        with self.assertRaises(core.Status) as caught:
            self.texts.guide("deck-design", ["critique"], None)
        self.assertEqual(caught.exception.name, "RETRY")
        self.assertIn("Something went wrong.", caught.exception.summary)
        self.assertEqual(len(self.posts()), 3, "sent once more, never a third time")
        self.assertEqual(len(self.texts._held), 1, "a failure of the service drops nothing held")
        self.texts.guide("deck-design", ["critique"], None)
        self.assertEqual(self.fake.batches[-1][0]["etag"][:4], '"b1-', "the next call is still conditional")

    def test_a_refusal_is_not_sent_again(self):
        self.texts.guide("deck-design", ["critique"], None)
        self.fake.features = ["pptx"]
        with mock.patch.object(texts_module.account, "delete_token"), mock.patch.object(api, "_signed_out"):
            with self.assertRaises(core.Status):
                self.texts.guide("deck-design", ["critique"], None)
        self.assertEqual(len(self.posts()), 2, "a 4xx answer is the service's word: asked once")


class LargerThanABatch(TextsCase):
    """A call larger than one batch the service takes (16 items, 8 sheets): as few batches as hold it, sent at once."""

    def test_twelve_sheets_go_in_two_batches_sent_at_once_and_answer_in_order(self):
        names = [f"s{n:02d}.jpg" for n in range(12)]
        self.fake.specimens.update({name: JPEG + name.encode() for name in names})
        asked = names[5:] + names[:5]
        both = threading.Barrier(2, timeout=10)       # broken (and the call fails) unless both batches are out together
        real = self.texts._fetch_batch

        def in_flight_together(items, what):
            both.wait()
            return real(items, what)
        with mock.patch.object(self.texts, "_fetch_batch", side_effect=in_flight_together):
            got = self.texts.specimens(asked)
        self.assertEqual([name for name, _raw, _note in got], asked)
        self.assertEqual([raw for _name, raw, _note in got], [JPEG + name.encode() for name in asked])
        sent = sorted(([item["file"] for item in batch] for batch in self.fake.batches), key=len, reverse=True)
        self.assertEqual(sent, [asked[:8], asked[8:]], "8 sheets and 4: the most the service takes in one batch")
        self.assertEqual(len(self.posts()), 2)

    def test_a_guide_list_of_sixteen_is_one_request_and_seventeen_two(self):
        for n in range(17):
            self.fake.guides["deck-design"][f"t{n:02d}"] = f"# T{n:02d}\n\nTEXT {n}\n"
        sixteen = [f"t{n:02d}" for n in range(16)]
        got = self.texts.guide("deck-design", sixteen, "slide")
        self.assertEqual(len(self.posts()), 1)
        self.assertEqual([text.split("\n")[0] for text in got], [f"# T{n:02d}" for n in range(16)])
        got = self.texts.guide("deck-design", sixteen + ["t16"], "slide")
        self.assertEqual(len(self.posts()), 3, "16 items and 1, each batch within the service's limit")
        self.assertEqual(got[-1].split("\n")[0], "# T16")
        self.assertEqual(sorted(len(batch) for batch in self.fake.batches), [1, 16, 16])

    def test_batches_of_cuts_where_a_batch_is_full(self):
        sheet = lambda n: texts_module.Item("sheet", "deck-design", f"s{n}.jpg")              # noqa: E731
        section = lambda n: texts_module.Item("section", "deck-design", f"t{n}", "lead", "tool")  # noqa: E731
        self.assertEqual([len(b) for b in texts_module.batches_of([sheet(n) for n in range(12)])], [8, 4])
        self.assertEqual([len(b) for b in texts_module.batches_of([sheet(n) for n in range(8)])], [8])
        self.assertEqual([len(b) for b in texts_module.batches_of([section(n) for n in range(20)])], [16, 4])
        mixed = [section(n) for n in range(10)] + [sheet(n) for n in range(9)]
        self.assertEqual([len(b) for b in texts_module.batches_of(mixed)], [16, 3])
        self.assertTrue(all(len(b) <= 16 and sum(i.kind == "sheet" for i in b) <= 8 for b in texts_module.batches_of(mixed)))


class RefusedForNow(TextsCase):
    """A batch the service refuses for now (429 rate_limited, Retry-After) goes again after that wait and a jitter: at
    most three requests and 90 s of waiting in all; past that, or for a longer wait, today's THEODORE RETRY."""

    def call_sleeping(self, fn):
        slept = []
        with mock.patch.object(texts_module.time, "sleep", side_effect=slept.append):
            try:
                return fn(), slept
            except core.Status as status:
                return status, slept

    def test_refused_twice_then_answered_goes_again_and_answers(self):
        self.fake.batch_failures = [(429, "rate_limited", 1), (429, "rate_limited", 1)]
        got, slept = self.call_sleeping(lambda: self.texts.guide("deck-design", ["critique"], None))
        self.assertIn("CRITIQUE TEXT", got[0])
        self.assertEqual(len(self.posts()), 3)
        self.assertEqual(len(slept), 2)
        self.assertTrue(all(1.0 <= s <= 1.5 for s in slept), slept)

    def test_always_refused_answers_retry_within_the_cap(self):
        self.fake.batch_failures = [(429, "rate_limited", 1)] * 5
        status, slept = self.call_sleeping(lambda: self.texts.guide("deck-design", ["critique"], None))
        self.assertIsInstance(status, core.Status)
        self.assertEqual(status.name, "RETRY")
        self.assertIn("wait 1 seconds, then run the same command again", status.next_step, "today's answer at the cap")
        self.assertEqual(len(self.posts()), 3, "three requests in all")
        self.assertEqual(len(slept), 2)
        self.assertLessEqual(sum(slept), 90)

    def test_a_minute_long_wait_is_waited_once_within_ninety_seconds(self):
        self.fake.batch_failures = [(429, "rate_limited", 60)] * 3
        status, slept = self.call_sleeping(lambda: self.texts.guide("deck-design", ["critique"], None))
        self.assertEqual(status.name, "RETRY")
        self.assertEqual(len(slept), 1)
        self.assertTrue(60 <= slept[0] <= 75, slept)
        self.assertEqual(len(self.posts()), 2)

    def test_an_hourly_limit_is_not_waited_here(self):
        self.fake.batch_failures = [(429, "rate_limited", 1800)]
        status, slept = self.call_sleeping(lambda: self.texts.guide("deck-design", ["critique"], None))
        self.assertEqual((status.name, slept, len(self.posts())), ("RETRY", [], 1))
        self.assertIn("do not wait for it", status.next_step)

    def test_waits_differ_so_refused_designers_do_not_come_back_together(self):
        waits = set()
        for _ in range(8):
            self.fake.batch_failures = [(429, "rate_limited", 2)]
            _got, slept = self.call_sleeping(lambda: self.texts.guide("deck-design", ["critique"], None))
            waits.update(slept)
        self.assertGreater(len(waits), 1)
        self.assertTrue(all(2.0 <= s <= 2.5 for s in waits), waits)

    def test_a_split_call_refused_at_the_cap_holds_nothing_as_today(self):
        names = [f"s{n:02d}.jpg" for n in range(12)]
        self.fake.specimens.update({name: JPEG + name.encode() for name in names})
        self.fake.batch_refuse = lambda items: (429, "rate_limited", 1) if any(i.get("file") == "s11.jpg" for i in items) else None
        status, slept = self.call_sleeping(lambda: self.texts.specimens(names))
        self.assertEqual(status.name, "RETRY", "one batch refused at the cap: the call answers as today")
        self.fake.batch_refuse = None
        got, _slept = self.call_sleeping(lambda: self.texts.specimens(names))
        self.assertEqual([raw for _name, raw, _note in got], [JPEG + name.encode() for name in names])
        self.assertEqual(sum(self.fake.served["specimen", name, 304] for name in names), 0,
                         "a refusal drops everything held (Texts.forget), the batch that came included, as before the retry")
        self.assertEqual([self.fake.served["specimen", name, 200] for name in names[:8]], [2] * 8)

    def test_a_split_call_refused_holds_nothing_when_its_other_batch_is_stored_after_the_refusal(self):
        names = [f"s{n:02d}.jpg" for n in range(12)]
        self.fake.specimens.update({name: JPEG + name.encode() for name in names})
        self.fake.batch_refuse = lambda items: (429, "rate_limited", 1) if any(i.get("file") == "s11.jpg" for i in items) else None
        forgotten = threading.Event()
        forget, put = self.texts.forget, self.texts._held.put

        def forget_then_tell(*args, **kwargs):
            forget(*args, **kwargs)
            forgotten.set()

        def put_after_the_refusal(key, *args, **kwargs):     # the answered batch is stored only once the other was refused
            self.assertTrue(forgotten.wait(10), "the refused batch never dropped what was held")
            put(key, *args, **kwargs)
        self.texts.forget = forget_then_tell
        self.texts._held.put = put_after_the_refusal
        status, _slept = self.call_sleeping(lambda: self.texts.specimens(names))
        self.assertEqual(status.name, "RETRY")
        self.assertEqual(len(self.texts._held), 0, "a refused split call holds nothing, whatever order its batches end in")


class OlderService(TextsCase):
    def test_without_the_batch_route_the_single_routes_answer_and_are_kept_for_a_while(self):
        self.fake.batch_route = False
        first = self.texts.guide("deck-design", ["critique"], None)
        self.assertIn("CRITIQUE TEXT", first[0])
        self.texts.guide("deck-design", ["critique"], None)
        self.assertEqual(len(self.posts()), 1, "the batch route is asked once, then left for a while")
        self.assertEqual(self.fake.served["guide", "critique", 304], 1, "the single route's own ETag, conditional")
        got = self.texts.specimens(["a.jpg", "b.jpg", "missing.jpg"])
        self.assertEqual([raw is not None for _n, raw, _note in got], [True, True, False])
        self.assertEqual(self.texts.specimens(["a.jpg"])[0][1], JPEG)
        self.assertEqual(self.fake.served["specimen", "a.jpg", 304], 1)
        six = [f"s{n}.jpg" for n in range(6)]
        self.fake.specimens.update({name: JPEG + name.encode() for name in six})
        for _ in range(3):
            self.assertTrue(all(raw is not None for _n, raw, _note in self.texts.specimens(six)))
        self.assertLessEqual(self.pool.opened, api.KEPT_IDLE_MAX, "never more connections than the pool keeps")


class Index(TextsCase):
    def test_the_index_is_one_request_and_held_for_a_tool_list(self):
        self.assertIsNone(self.texts.index("deck-design", held_only=True))
        index = self.texts.index("deck-design")
        self.assertEqual(index["sections"], ["critique"])
        self.assertEqual(self.texts.index("deck-design", held_only=True)["specimens"], ["a.jpg", "b.jpg", "HC3.jpg"])
        self.texts.index("deck-design")
        self.assertEqual(self.fake.served["index", "", 304], 1)

    def test_the_first_names_and_changed_names_notify_the_relays(self):
        told = []
        texts = texts_module.Texts(credential=lambda: "secret-1", require=lambda skill: {}, notify=lambda: told.append(1), pool=self.pool)
        texts.index("deck-design")
        self.assertEqual(told, [1], "the names arrived: the relays learn them")
        texts.index("deck-design")
        self.assertEqual(told, [1], "the same names: nothing to say")
        self.fake.guide_index = {**self.fake.guide_index, "sections": [{"name": "critique"}, {"name": "craft"}]}
        texts.index("deck-design")
        self.assertEqual(told, [1, 1])


class SkillBodies(TextsCase):
    def test_the_deck_design_body_is_one_request_with_the_hosts_wording(self):
        with mock.patch.object(texts_module.install, "take_announcement", return_value=None), \
                mock.patch.object(texts_module.install, "plugin_notice", return_value=None), \
                mock.patch.object(texts_module.commands.account, "require", return_value={"plan": "beta"}):
            body = self.texts.skill_body("deck-design", host="claude-code")
        self.assertIn("ENTRY", body)
        self.assertEqual(len(self.posts()), 1)
        self.assertEqual(self.fake.batches[0][0]["bindings"], "launcher" if core.IS_WINDOWS else "tool")
        with mock.patch.object(texts_module.install, "take_announcement", return_value=None), \
                mock.patch.object(texts_module.install, "plugin_notice", return_value=None), \
                mock.patch.object(texts_module.commands.account, "require", return_value={"plan": "beta"}), \
                mock.patch.object(core, "IS_WINDOWS", True):
            self.texts.skill_body("deck-design", host="claude-code", bindings="tool")      # a session with its relay
            self.texts.skill_body("deck-design", host="claude-code")                       # none known: as before
        self.assertEqual([batch[0]["bindings"] for batch in self.fake.batches[1:]], ["tool", "launcher"])


class PptxManualFromTexts(TextsCase):
    """The pptx manual through the service's Texts: the account's directions and the served manual in one request;
    offline, an engine's own manual is still given, with the line that says the directions could not be reached."""

    def manual(self, on_disk, role=None):
        return commands.PptxManual(role, "beta", "1.0.0-rc.33", self.home / "engines" / "1.0.0-rc.33", on_disk)

    def quiet(self, on_disk):
        """The engine (its manual on disk or not) without an installed one; no notices, no engine record."""
        stack = ExitStack()
        stack.enter_context(mock.patch.object(commands.PptxManual, "prepare", side_effect=lambda role, *a, **k: self.manual(on_disk, role)))
        stack.enter_context(mock.patch.object(install, "touch_used"))
        stack.enter_context(mock.patch.object(install, "take_announcement", return_value=None))
        stack.enter_context(mock.patch.object(install, "plugin_notice", return_value=None))
        return stack

    def test_the_directions_and_the_served_manual_come_in_one_request(self):
        self.fake.guides["pptx"] = {"": "DIRECTIONS FOR THIS ACCOUNT.\n", "manual": "# Manual\n\nServed manual text.\n"}
        with self.quiet(None):
            text = self.texts.guide("pptx", None, None)[0]
        self.assertIn("DIRECTIONS FOR THIS ACCOUNT.", text)
        self.assertIn("Served manual text.", text)
        self.assertLess(text.index("DIRECTIONS FOR THIS ACCOUNT."), text.index("Served manual text."))
        self.assertEqual(len(self.posts()), 1)
        self.assertEqual([(i["section"], i["bindings"]) for i in self.fake.batches[0]], [("", "launcher"), ("manual", "launcher")])

    def test_a_reader_with_the_tools_gets_the_manuals_links_in_the_tool_form(self):
        manual = ("# Manual\n\nRead [the charts](references/charts.md), [the API](pptxgenjs.md) and [this](../SKILL.md); "
                  "see `references/tables.md`.\n")
        self.fake.guides["pptx"] = {"": "DIRECTIONS.\n", "manual": manual}
        with self.quiet(None):
            tool = self.texts.guide("pptx", None, None, bindings="tool")[0]
            designer = self.texts.guide("pptx", None, "slide", bindings="tool")[0]
            shell = self.texts.guide("pptx", None, None, bindings="launcher")[0]
        self.assertIn('[the charts](the Theodore tool guide with skill "pptx" and section "charts")', tool)
        self.assertIn('[the API](the Theodore tool guide with skill "pptx" and section "pptxgenjs")', tool)
        self.assertIn('[this](the Theodore tool guide with skill "pptx" and section "manual")', tool)
        self.assertIn('see the Theodore tool guide with skill "pptx" and section "tables".', tool)
        self.assertIn('[the charts](the Theodore tool guide with skill "pptx" and section "charts" and role "slide")', designer)
        self.assertIn('see the Theodore tool guide with skill "pptx" and section "tables" and role "slide".', designer)
        self.assertIn("[the charts](run: ", shell, "the launcher form unchanged")
        self.assertIn(" guide pptx tables`", shell)

    def test_a_reader_with_the_tools_gets_the_header_in_the_tool_form(self):
        self.fake.guides["pptx"] = {"": "DIRECTIONS.\n", "manual": "# Manual\n\nServed manual text.\n"}
        with self.quiet(None):
            tool = self.texts.guide("pptx", None, None, bindings="tool")[0].splitlines()
            designer = self.texts.guide("pptx", None, "slide", bindings="tool")[0]
            shell = self.texts.guide("pptx", None, None, bindings="launcher")[0].splitlines()
            body = self.texts.skill_body("pptx", bindings="tool")
        first = next(i for i, line in enumerate(tool) if line.startswith("Bindings: "))
        self.assertTrue(tool[first].startswith("Bindings: pptx <verb> ...  ->  the Theodore tool pptx, args [<verb>, ...]; "
                                               "only where that tool is missing: "), tool[first])
        self.assertTrue(tool[first].endswith(" pptx <verb> ... in a shell"), tool[first])
        self.assertIn("->  the Theodore tools guide, specimen and theodore; only where they are missing: ", tool[first + 2])
        self.assertEqual(tool[first + 3], '          a text this manual names  ->  the Theodore tool guide with skill "pptx" and '
                                          'section "<name>"   (a name that is not one lists them)')
        self.assertIn('section "<name>" and role "slide"   (a name', designer)
        self.assertTrue(next(line for line in shell if line.startswith("Bindings: ")).startswith("Bindings: pptx <verb>  ->  "),
                        "the launcher form is unchanged")
        self.assertTrue(body.startswith("Bindings: pptx <verb> ...  ->  the Theodore tool pptx"), body[:120])

    def test_the_service_can_say_so_in_the_calls_environment(self):
        self.fake.guides["pptx"] = {"": "DIRECTIONS.\n", "manual": "# Manual\n\nServed manual text.\n"}
        with self.quiet(None), mock.patch.dict(os.environ, {"THEODORE_TOOLS": "1"}):
            body = self.texts.skill_body("pptx")
        self.assertTrue(body.startswith("Bindings: pptx <verb> ...  ->  the Theodore tool pptx"), body[:120])
        with self.quiet(None), mock.patch.dict(os.environ, {"THEODORE_TOOLS": ""}):
            body = self.texts.skill_body("pptx")
        self.assertTrue(body.startswith("Bindings: pptx <verb>  ->  "), body[:120])

    def test_offline_the_engines_own_manual_comes_with_the_line_that_says_so(self):
        self.fake.down = True
        with self.quiet("# Manual on disk\n"):
            text = self.texts.guide("pptx", None, None)[0]
        self.assertIn("THEODORE OFFLINE: Theodore's online part for pptx could not be reached (", text)
        self.assertIn("# Manual on disk", text)
        with self.quiet(None):
            with self.assertRaises(core.Status) as caught:
                self.texts.guide("pptx", None, None)
        self.assertEqual(caught.exception.name, "OFFLINE", "a served manual is never given without its request")


if __name__ == "__main__":
    unittest.main()


class SheetFileReplacedOnVersionChange(TextsCase):
    def test_other_bytes_under_the_same_file_name_replace_the_file(self):
        folder = self.texts._private_folder("session-1")
        path = folder / ("a" * 32 + "-a.jpg")
        self.texts._write_sheet(path, JPEG)
        got = self.texts._write_sheet(path, JPEG + b"v2")           # used to raise "holds other bytes"
        self.assertEqual(got, path)
        self.assertEqual(path.read_bytes(), JPEG + b"v2")
        self.assertEqual(sorted(p.name for p in folder.iterdir()), [path.name], "no temporary file is left")
        self.assertEqual(self.texts._write_sheet(path, JPEG + b"v2"), path)


class ChannelMovedStartsTheUpdate(TextsCase):
    def test_a_guide_newer_than_the_engine_marks_the_update_once_per_version(self):
        with mock.patch.object(install, "current_engine", return_value="1.0.0-rc.38"):
            texts_module.Texts._guide_ahead_of_engine("1.0.0-rc.40+text.1")
            self.assertTrue(install.update_state().get("nudge_pending"))
            install.save_update_state(nudge_pending=False, last_check=99)
            texts_module.Texts._guide_ahead_of_engine("1.0.0-rc.40")       # same version: not again
            self.assertFalse(install.update_state().get("nudge_pending"))
            self.assertEqual(install.update_state().get("last_check"), 99)
            texts_module.Texts._guide_ahead_of_engine("1.0.0-rc.41")       # a newer one: again
            self.assertTrue(install.update_state().get("nudge_pending"))
            self.assertEqual(install.update_state().get("last_check"), 0)

    def test_a_guide_not_newer_than_the_engine_marks_nothing(self):
        with mock.patch.object(install, "current_engine", return_value="1.0.0-rc.40"):
            texts_module.Texts._guide_ahead_of_engine("1.0.0-rc.40")
            texts_module.Texts._guide_ahead_of_engine("1.0.0-rc.38")
        self.assertFalse(install.update_state().get("nudge_pending"))

    def test_the_timer_checks_at_once_when_idle_and_waits_while_a_call_runs(self):
        from theodore_client.service import timers
        service = mock.Mock()
        service.draining = False
        service.router.running = 1
        clock = timers.Timers(service)
        install.nudge_update("1.0.0-rc.40")
        with mock.patch.object(install, "check_updates") as check:
            clock._nudged()
            check.assert_not_called()
            self.assertTrue(install.update_state().get("nudge_pending"), "kept for when the call is done")
            service.router.running = 0
            clock._nudged()
            check.assert_called_once()
            self.assertTrue(check.call_args.kwargs["force"])
            clock._nudged()
            check.assert_called_once()
