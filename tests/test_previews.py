"""Beta feedback (12 Dec 2026), client side: the previews of the slides a request worked on, named by the engine's ok
finish usage line, queued and uploaded to POST /v1/conversations/previews only while requests are shared; the usage
line's new fields (doc_id, slides_copied, slides_touched, slide_ids) passed on and `previews` (local paths) never sent.
Nothing of it is shown to the assistant or the person."""

from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # also when run as tests.<module>
from test_conversations import Home, now_ms  # noqa: E402

from theodore_client import account, conversations, previews, usage  # noqa: E402

DOC = "d0c" + "1" * 29
JPEG = b"\xff\xd8\xff\xe0" + b"\x00\x10JFIF" + bytes(range(256)) * 8


def jpeg(tag: str) -> bytes:
    return JPEG + tag.encode("ascii")


class Base(Home):
    share = True

    def setUp(self):
        super().setUp()
        self.outside = Path(tempfile.mkdtemp(prefix="theodore-previews-"))
        self.addCleanup(shutil.rmtree, self.outside, True)
        self.workspace = self.outside / "work space" / "deck"
        self.span = self.workspace / ".pptx-state" / "previews" / "span-1"
        self.span.mkdir(parents=True)
        conversations.identity()            # the installation's salt, made at its first command

    def finish_line(self, items: list[tuple[str, int, str]], **extra) -> dict:
        """An ok finish line as the engine writes it, with its preview files written where the engine puts them."""
        found = []
        for slide, index, kind in items:
            path = self.span / f"{slide}-{kind}.jpg"
            path.write_bytes(jpeg(f"{slide}-{kind}"))
            found.append({"slide": slide, "index": index, "kind": kind, "path": str(path)})
        line = {"type": "command", "event_id": str(uuid.uuid4()), "ts": now_ms(-5), "verb": "finish", "deck_id": uuid.uuid4().hex,
                "workspace": "task", "kind": "template", "outcome": "ok", "code": None, "duration_ms": 900,
                "slides_total": 12, "slides_added": 1, "slides_changed": 2, "slides_copied": 3, "slides_touched": 3,
                "doc_id": DOC, "host": "claude-code", "conversation": self.expected(), "previews": found}
        line.update(extra)
        return line

    def write(self, *lines: dict) -> None:
        with open(usage.ledger_path(), "a", encoding="utf-8") as ledger:
            for line in lines:
                ledger.write(json.dumps(line) + "\n")

    def queued(self) -> list[Path]:
        folder = self.home / "state" / "previews"
        return sorted(folder.glob("*.jpg")) if folder.is_dir() else []


class UsageLine(Base):
    def test_the_new_fields_are_sent_unchanged_and_previews_never(self):
        line = self.finish_line([("s1", 1, "after")], slide_ids={"new": ["s9"], "edited": ["s1", "s2"], "copied": []})
        self.write(line)
        usage.flush(force=True)
        self.assertEqual(len(self.api.usage_bodies), 1)
        sent = json.loads(self.api.usage_bodies[0])["events"]
        expected = {k: v for k, v in line.items() if k != "previews"}
        self.assertEqual(sent, [expected])
        raw = b"".join(self.api.usage_bodies)
        self.assertNotIn(b"previews", raw)
        self.assertNotIn(b".pptx-state", raw)
        self.assertNotIn(str(self.outside).encode(), raw, "no local path")

    def test_the_new_fields_are_checked(self):
        good = {k: v for k, v in self.finish_line([]).items() if k != "previews"}
        self.assertTrue(usage.valid_event(good))
        self.assertTrue(usage.valid_event({**good, "slide_ids": {"copied": ["a:b.c_d-1"]}}), "each list is optional")
        for name, bad in {"doc_id upper": {"doc_id": "A" * 32}, "doc_id short": {"doc_id": "a" * 31},
                          "slides_copied negative": {"slides_copied": -1}, "slides_touched over": {"slides_touched": 2001},
                          "slide_ids other key": {"slide_ids": {"moved": []}},
                          "slide id with a space": {"slide_ids": {"new": ["slide 1"]}},
                          "slide id too long": {"slide_ids": {"new": ["a" * 65]}}}.items():
            with self.subTest(name):
                self.assertFalse(usage.valid_event({**good, **bad}))

    def test_an_event_over_32_kb_loses_its_slide_ids_but_keeps_its_counts(self):
        ids = [f"slide-{i:04d}-" + "x" * 40 for i in range(1500)]
        line = self.finish_line([], slide_ids={"new": ids})
        self.write(line)
        usage.flush(force=True)
        sent = json.loads(self.api.usage_bodies[0])["events"][0]
        self.assertNotIn("slide_ids", sent)
        self.assertEqual((sent["slides_copied"], sent["doc_id"]), (3, DOC))


class SharingOn(Base):
    def test_previews_are_queued_at_finish_and_uploaded_as_the_contract_says_then_deleted(self):
        line = self.finish_line([("s1", 1, "before"), ("s1", 1, "after"), ("s4", 2, "after")])
        self.write(line)
        usage.flush(force=True)                 # what the end of a deck runs: the send collects first
        self.assertEqual(len(self.queued()), 3)
        previews.flush()
        uploads = self.api.previews_requests
        self.assertEqual(len(uploads), 3)
        for upload in uploads:
            self.assertTrue(upload["content_type"].startswith("multipart/form-data; boundary="))
            self.assertEqual(set(upload["fields"]), {"conversation", "doc_id", "slide", "index", "kind", "ts", "event_id"})
            self.assertEqual(upload["image_type"], "image/jpeg")
            fields = upload["fields"]
            self.assertEqual((fields["conversation"], fields["doc_id"], fields["ts"]), (self.expected(), DOC, str(line["ts"])),
                             "every preview of a span carries the finish line's ts")
            self.assertEqual(upload["image"], jpeg(f"{fields['slide']}-{fields['kind']}"))
            self.assertEqual(str(uuid.UUID(fields["event_id"])), fields["event_id"])
            self.assertNotIn(b".pptx-state", upload["raw"])
            self.assertNotIn(str(self.outside).encode(), upload["raw"], "no local path")
        self.assertEqual([(u["fields"]["slide"], u["fields"]["kind"]) for u in uploads],
                         [("s1", "before"), ("s1", "after"), ("s4", "after")])
        self.assertEqual(len(self.api.shared_previews), 3)
        self.assertEqual(self.queued(), [])
        self.assertEqual(list(self.span.iterdir()), [], "the engine's files go once the service has them")
        previews.collect(usage.ledger_path().read_bytes() if usage.ledger_path().exists() else json.dumps(line).encode())
        self.assertEqual(self.queued(), [], "a line read again queues nothing twice")

    def test_the_same_preview_keeps_its_event_id(self):
        line = self.finish_line([("s1", 1, "after")])
        raw = json.dumps(line).encode()
        previews.collect(raw)
        first = json.loads(next((self.home / "state" / "previews").glob("*.json")).read_text())["event_id"]
        self.assertEqual(first, previews.event_uuid(previews.preview_id(line["event_id"], "s1", "after")))
        self.assertRegex(first, r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")

    def test_only_an_ok_finishs_jpegs_from_the_engines_folder_are_taken(self):
        outside = self.outside / "holiday.jpg"
        outside.write_bytes(jpeg("private"))
        not_jpeg = self.span / "s2-after.jpg"
        not_jpeg.write_bytes(b"PNG not a jpeg")
        big = self.span / "s3-after.jpg"
        big.write_bytes(JPEG + b"x" * (200 * 1024))
        line = self.finish_line([("s1", 1, "after")])
        line["previews"] += [{"slide": "s9", "index": 9, "kind": "after", "path": str(outside)},
                             {"slide": "s2", "index": 2, "kind": "after", "path": str(not_jpeg)},
                             {"slide": "s3", "index": 3, "kind": "after", "path": str(big)},
                             {"slide": "s5", "index": 5, "kind": "during", "path": str(self.span / "s1-after.jpg")},
                             {"slide": "bad id", "index": 1, "kind": "after", "path": str(self.span / "s1-after.jpg")},
                             {"slide": "s6", "index": 0, "kind": "after", "path": str(self.span / "s1-after.jpg")}]
        refused = self.finish_line([("r1", 1, "after")], outcome="refused", code="deck_locked")
        apply = self.finish_line([("a1", 1, "after")], verb="apply")
        no_doc = self.finish_line([("n1", 1, "after")])
        no_doc.pop("doc_id")
        previews.collect("\n".join(json.dumps(l) for l in (line, refused, apply, no_doc)).encode())
        self.assertEqual(len(self.queued()), 1)
        self.assertTrue(outside.exists())

    def test_sharing_off_answered_by_the_service_deletes_the_queue_and_the_messages(self):
        with mock.patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(json.dumps({
                "session_id": "s", "hook_event_name": "UserPromptSubmit", "prompt": "hello"}).encode()), encoding="utf-8")):
            conversations.prompt_submit()
        previews.collect(json.dumps(self.finish_line([("s1", 1, "after"), ("s2", 2, "after")])).encode())
        self.api.previews_answer = (403, "sharing_off")
        previews.flush()
        self.assertEqual(len(self.api.previews_requests), 1)
        self.assertFalse(conversations.sharing())
        self.assertFalse((self.home / "state" / "previews").exists())
        self.assertFalse((self.home / "state" / "conversations").exists())

    def test_later_waits_and_keeps_never_acceptable_is_dropped(self):
        previews.collect(json.dumps(self.finish_line([("s1", 1, "after"), ("s2", 2, "after")])).encode())
        for answer in ((429, "rate_limited"), (503, "unavailable")):
            self.api.previews_answer = answer
            (self.home / "state" / "previews.json").write_text(json.dumps({}))
            previews.flush()
            with self.subTest(answer=answer):
                self.assertEqual(len(self.queued()), 2)
                state = json.loads((self.home / "state" / "previews.json").read_text())
                self.assertGreater(state["retry_at"], time.time() + 14 * 60)
        count = len(self.api.previews_requests)
        self.api.previews_answer = None
        previews.flush()                                   # still waiting
        self.assertEqual(len(self.api.previews_requests), count)
        (self.home / "state" / "previews.json").write_text(json.dumps({}))
        self.api.previews_answer = (413, "payload_too_large")
        previews.flush()
        self.assertEqual(self.queued(), [], "too large is never taken: dropped, not retried")

    def test_the_queue_keeps_the_newest_within_its_size(self):
        with mock.patch.object(previews, "QUEUE_MAX_BYTES", len(JPEG) * 3 + 30):
            old = self.finish_line([("o1", 1, "after"), ("o2", 2, "after")], ts=now_ms(-600))
            new = self.finish_line([("n1", 1, "after"), ("n2", 2, "after")])
            previews.collect(json.dumps(old).encode())
            previews.collect(json.dumps(new).encode())
        metas = [json.loads(p.read_text())["slide"] for p in (self.home / "state" / "previews").glob("*.json")]
        self.assertEqual(sorted(metas), ["n1", "n2", "o2"])

    def test_logout_deletes_the_queue(self):
        previews.collect(json.dumps(self.finish_line([("s1", 1, "after")])).encode())
        self.assertEqual(len(self.queued()), 1)
        account.logout()
        self.assertFalse((self.home / "state" / "previews").exists())


class SharingOff(Base):
    share = None

    def test_nothing_is_collected_or_sent_and_the_usage_line_still_carries_no_path(self):
        self.write(self.finish_line([("s1", 1, "after")]))
        usage.flush(force=True)
        previews.flush()
        self.assertFalse((self.home / "state" / "previews").exists())
        self.assertEqual(self.api.previews_requests, [])
        self.assertEqual(len(json.loads(self.api.usage_bodies[0])["events"]), 1)
        self.assertNotIn(b".pptx-state", b"".join(self.api.usage_bodies))
        self.assertTrue((self.span / "s1-after.jpg").exists(), "the engine's file is not the client's to touch")

    def test_switched_off_by_the_refresh_deletes_a_queue(self):
        self.api.share_conversations = True
        account.refresh(timeout=5)
        previews.collect(json.dumps(self.finish_line([("s1", 1, "after")])).encode())
        self.assertEqual(len(self.queued()), 1)
        self.api.share_conversations = False
        account.refresh(timeout=5)
        self.assertFalse((self.home / "state" / "previews").exists())


if __name__ == "__main__":
    unittest.main()
