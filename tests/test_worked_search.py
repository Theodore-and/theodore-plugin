"""Worked-slide search (the contract of 2 December 2026): the plugin's `search` tool and the `sheet` option of `specimen`.

The lead describes its slides; `search` sends them to POST /v1/search/worked in one request and prints each slide's
ranked rows as compact text, and the session's server remembers each slide's ranking in memory (the latest search
wins). `specimen` with `sheet` sends the lead's names for a slide with `fill`, that slide's best nine from its latest
search, to POST /v1/search/sheet and returns one contact sheet per slide after one line naming its cells. Nothing of
either is written to disk. Every name and card here is made up.
"""

from __future__ import annotations

import base64
import json
import os
import stat
import subprocess
import sys
import time
import types
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # also when run as tests.<module>
from fake_api import contact_sheet  # noqa: E402
from support import CLIENT_DIR  # noqa: E402
from test_mcp import McpCase  # noqa: E402

from theodore_client.service import worked  # noqa: E402


def card(n: int) -> dict:
    return {"shows": f"made-up exhibit {n}", "shape": f"invented layout number {n}.",
            "use_when": [f"first need {n}.", f"second need {n}.", f"third need {n}."], "not_for": [f"near miss {n}."],
            "claim": "recommendation", "relation": "contribution", "relation2": "comparison" if n % 2 else ""}


NAMES = [f"worked-zz-sample-{n:02d}" for n in range(1, 13)]
WORKED = {name: card(n) for n, name in enumerate(NAMES, 1)}
SHAPE_MARKER = "ZEBRA-QUILT two stacked panels with a ledger"


def slide(slide_id: str, **extra) -> dict:
    return {"id": slide_id, "claim": "recommendation", "relation": "contribution", "shape": SHAPE_MARKER, **extra}


def text_of(result: dict) -> str:
    return "".join(block["text"] for block in result["content"] if block["type"] == "text")


class SearchCase(McpCase):
    def setUp(self):
        super().setUp()
        self.sign_in()
        self.api.worked = dict(WORKED)


class Tools(SearchCase):
    def test_search_is_listed_read_only_and_specimen_takes_a_sheet(self):
        server = self.server()
        tools = {t["name"]: t for t in server.send("tools/list")["result"]["tools"]}
        search = tools["search"]
        self.assertEqual(search["annotations"], {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": True})
        self.assertEqual(search["_meta"], {"anthropic/alwaysLoad": True, "anthropic/maxResultSizeChars": 500000})
        self.assertEqual(search["inputSchema"]["required"], ["slides"])
        slides = search["inputSchema"]["properties"]["slides"]
        self.assertEqual((slides["minItems"], slides["maxItems"]), (1, 20), "the rows of 20 fit one answer; the service takes 40")
        self.assertIn("up to 20 slides a call", search["description"])
        self.assertEqual(slides["items"]["required"], ["id", "shape"])
        self.assertEqual({name: field.get("maxLength") for name, field in slides["items"]["properties"].items()},
                         {"id": None, "claim": 40, "relation": 40, "relation2": 40, "shape": 1000, "shows": 600, "alt": 1000})
        specimen = tools["specimen"]["inputSchema"]
        self.assertNotIn("required", specimen, "file or sheet")
        sheet = specimen["properties"]["sheet"]
        self.assertEqual((sheet["minItems"], sheet["maxItems"]), (1, 10))
        names = sheet["items"]["properties"]["names"]
        self.assertEqual((names["minItems"], names["maxItems"]), (1, 6))
        self.assertEqual(tools["specimen"]["annotations"]["readOnlyHint"], True)


class NativeRelays(unittest.TestCase):
    """A native relay from before the search (the plugin's files update at the assistant's next session, the client at
    once) would refuse its calls: the service lists the tool only to a relay that names it among those it passes on."""

    def test_search_is_listed_only_to_a_relay_that_passes_it_on(self):
        from theodore_client.service import tools
        names = lambda passes: [t["name"] for t in tools.relay_tools("plugin", {"name": "claude-code"}, None, passes)]  # noqa: E731
        self.assertEqual(names(None), ["pptx", "guide", "specimen", "theodore", "list"])
        self.assertEqual(names([{"x": 1}, 3]), ["pptx", "guide", "specimen", "theodore", "list"])
        self.assertEqual(names(["search"]), ["pptx", "guide", "specimen", "search", "theodore", "list"])


class Search(SearchCase):
    def test_rows_come_as_text_one_block_per_slide_in_rank_order(self):
        self.api.search_rankings = {"s1": [NAMES[2], NAMES[0]], "s2": [NAMES[1]], "s3": []}
        server = self.server()
        result = server.call("search", slides=[slide("s1", shows="a made-up comparison", alt="one big number"),
                                               slide("s2", relation2="  ", shows=""), {"id": "s3", "shape": SHAPE_MARKER}])
        self.assertNotIn("isError", result)
        self.assertEqual(text_of(result), (
            "slide s1\n"
            "1. worked-zz-sample-03\n"
            "   shows: made-up exhibit 3\n"
            "   shape: invented layout number 3.\n"
            "   use it when: first need 3; second need 3; third need 3\n"
            "   not for: near miss 3\n"
            "   claim/relation: recommendation, contribution (+comparison)\n"
            "2. worked-zz-sample-01\n"
            "   shows: made-up exhibit 1\n"
            "   shape: invented layout number 1.\n"
            "   use it when: first need 1; second need 1; third need 1\n"
            "   not for: near miss 1\n"
            "   claim/relation: recommendation, contribution (+comparison)\n"
            "\n"
            "slide s2\n"
            "1. worked-zz-sample-02\n"
            "   shows: made-up exhibit 2\n"
            "   shape: invented layout number 2.\n"
            "   use it when: first need 2; second need 2; third need 2\n"
            "   not for: near miss 2\n"
            "   claim/relation: recommendation, contribution\n"
            "\n"
            "slide s3\n"
            "no worked slides\n"))
        self.assertEqual(self.api.search_bodies, [{"skill": "deck-design", "slides": [
            {"id": "s1", "claim": "recommendation", "relation": "contribution", "shape": SHAPE_MARKER,
             "shows": "a made-up comparison", "alt": "one big number"},
            {"id": "s2", "claim": "recommendation", "relation": "contribution", "shape": SHAPE_MARKER},
            {"id": "s3", "shape": SHAPE_MARKER}]}],
            "one request; a field left empty is not sent")
        self.assertEqual(len([r for r in self.api.requests if r["path"] == "/v1/search/worked"]), 1)

    def test_guidance_without_worked_slides_is_said_plainly(self):
        self.api.worked = {}
        server = self.server()
        self.assertEqual(text_of(server.call("search", slides=[slide("s1"), slide("s2")])),
                         "There are no worked slides to search yet: the design guidance in use has none with a search card.\n")

    def test_arguments_are_checked_before_anything_is_sent(self):
        server = self.server()
        for bad in ([], [slide(f"s{i}") for i in range(21)], [slide("s1"), slide("s1")], [slide("bad id")],
                    [{"id": "s1", "claim": "recommendation", "relation": "contribution"}], [slide("s1", claim=7)], ["s1"], None,
                    [slide("s1", claim="c" * 41)], [slide("s1", shape="s" * 1001)], [slide("s1", shows="w" * 601)]):
            result = server.call("search", slides=bad) if bad is not None else server.call("search")
            self.assertTrue(result.get("isError"), bad)
            self.assertTrue(text_of(result).startswith("THEODORE USAGE: "), text_of(result))
        self.assertEqual(self.api.search_bodies, [])

    def test_an_older_service_without_the_route_says_to_go_on_without_it(self):
        self.api.search_route = False
        server = self.server()
        text = text_of(server.call("search", slides=[slide("s1")]))
        self.assertTrue(text.startswith("THEODORE USAGE: search: the Theodore service does not offer the worked-slide search yet."), text)
        self.assertIn("NEXT: continue without it", text)
        self.assertIn("TELL THE USER: nothing; do not mention this to the user.", text)

    def test_a_search_being_prepared_is_said_once_and_not_retried(self):
        for slides_or_sheet in ("search", "sheet"):
            with self.subTest(slides_or_sheet):
                self.api.search_failures = ["search_unavailable"]
                server = self.server()
                before = len([r for r in self.api.requests if r["path"].startswith("/v1/search/")])
                result = server.call("search", slides=[slide("s1")]) if slides_or_sheet == "search" else \
                    server.call("specimen", sheet=[{"id": "s1", "names": [NAMES[0]]}])
                self.assertTrue(result.get("isError"))
                first = text_of(result).splitlines()
                self.assertRegex(first[0], r"^THEODORE RETRY: (search|specimen sheet): the worked-slide search is briefly unavailable\.$")
                self.assertEqual(first[1], "NEXT: try again in a moment, or go on without it.")
                self.assertEqual(len([r for r in self.api.requests if r["path"].startswith("/v1/search/")]) - before, 1, "no retry")
                server.close()

    def test_one_5xx_is_sent_once_more(self):
        self.api.search_failures = [503]
        server = self.server()
        self.assertTrue(text_of(server.call("search", slides=[slide("s1")])).startswith("slide s1\n1. worked-zz-sample-01\n"))
        self.assertEqual(len([r for r in self.api.requests if r["path"] == "/v1/search/worked"]), 2)


class Sheet(SearchCase):
    def test_fill_is_the_slides_best_nine_from_its_latest_search(self):
        self.api.search_rankings = {"s1": NAMES[:10], "s2": NAMES[5:]}
        server = self.server()
        server.call("search", slides=[slide("s1"), slide("s2")])
        self.api.search_rankings = {"s1": list(reversed(NAMES))}
        server.call("search", slides=[slide("s1")])                    # the latest search of s1 wins; s2 stays
        result = server.call("specimen", sheet=[{"id": "s1", "names": [NAMES[4], "specimens/" + NAMES[0] + ".jpg"]},
                                                {"id": "s2", "names": [NAMES[0]]}, {"id": "s9", "names": [NAMES[1]]}])
        self.assertNotIn("isError", result)
        self.assertEqual(self.api.sheet_bodies, [{"skill": "deck-design", "slides": [
            {"id": "s1", "names": [NAMES[4], NAMES[0]], "fill": list(reversed(NAMES))[:9]},
            {"id": "s2", "names": [NAMES[0]], "fill": NAMES[5:]},
            {"id": "s9", "names": [NAMES[1]], "fill": []}]}], "never searched: no fill")
        cells = {"s1": [NAMES[4], NAMES[0]] + [n for n in reversed(NAMES) if n not in (NAMES[4], NAMES[0])][:7],
                 "s2": [NAMES[0]] + NAMES[5:], "s9": [NAMES[1]]}
        content = result["content"]
        self.assertEqual([b["type"] for b in content], ["text", "image"] * 3, "each sheet after the line naming its cells")
        for (slide_id, names), (line, image) in zip(cells.items(), zip(content[0::2], content[1::2])):
            self.assertEqual(line["text"], f"{slide_id}: " + ", ".join(f"{i}. {n}" for i, n in enumerate(names, 1)) + "\n")
            self.assertEqual((image["mimeType"], base64.b64decode(image["data"])), ("image/jpeg", contact_sheet(names)))
        self.assertEqual(len(cells["s1"]), 9)

    def test_each_session_has_its_own_rankings(self):
        self.api.search_rankings = {"s1": NAMES[3:]}
        one = self.server(env={"CLAUDE_CODE_SESSION_ID": "session-one"})
        other = self.server(env={"CLAUDE_CODE_SESSION_ID": "session-two"})
        one.call("search", slides=[slide("s1")])
        other.call("specimen", sheet=[{"id": "s1", "names": [NAMES[0]]}])
        one.call("specimen", sheet=[{"id": "s1", "names": [NAMES[0]]}])
        self.assertEqual([body["slides"][0]["fill"] for body in self.api.sheet_bodies], [[], NAMES[3:12]])

    def test_an_unknown_name_is_named_and_the_other_sheets_come(self):
        server = self.server()
        result = server.call("specimen", sheet=[{"id": "s1", "names": [NAMES[0]]}, {"id": "s2", "names": ["worked-zz-nowhere"]}])
        self.assertNotIn("isError", result)
        self.assertEqual([b["type"] for b in result["content"]], ["text", "image", "text"])
        self.assertEqual(result["content"][2]["text"], "s2: no sheet. No worked slide is named worked-zz-nowhere.\n")
        alone = server.call("specimen", sheet=[{"id": "s2", "names": ["worked-zz-nowhere"]}])
        self.assertTrue(alone.get("isError"))
        self.assertTrue(text_of(alone).startswith("THEODORE USAGE: no sheet was made. s2: no sheet. No worked slide is named "
                                                  "worked-zz-nowhere.\n"), text_of(alone))

    def test_a_slide_whose_picture_is_missing_is_said_as_an_unknown_one_is(self):
        self.api.worked[NAMES[1]] = {**WORKED[NAMES[1]], "_no_picture": True}
        server = self.server()
        result = server.call("specimen", sheet=[{"id": "s1", "names": [NAMES[0]]}, {"id": "s2", "names": [NAMES[1]]}])
        self.assertEqual([b["type"] for b in result["content"]], ["text", "image", "text"])
        self.assertEqual(result["content"][2]["text"], f"s2: no sheet. No picture for {NAMES[1]} yet.\n")

    def test_arguments_are_checked_before_anything_is_sent(self):
        server = self.server()
        for arguments in ({"file": "cover-01.jpg", "sheet": [{"id": "s1", "names": [NAMES[0]]}]}, {},
                          {"sheet": []}, {"sheet": [{"id": f"s{i}", "names": [NAMES[0]]} for i in range(11)]},
                          {"sheet": [{"id": "s1", "names": NAMES[:7]}]}, {"sheet": [{"id": "s1", "names": []}]},
                          {"sheet": [{"id": "s1", "names": ["cover-01.jpg"]}]}, {"sheet": [{"id": "s1"}]},
                          {"sheet": [{"id": "s1", "names": [NAMES[0]]}, {"id": "s1", "names": [NAMES[1]]}]}):
            result = server.call("specimen", **arguments)
            self.assertTrue(result.get("isError"), arguments)
            self.assertTrue(text_of(result).startswith("THEODORE USAGE: "), text_of(result))
        self.assertEqual(self.api.sheet_bodies, [])

    def test_a_refusal_ends_every_ranking(self):
        self.api.search_rankings = {"s1": NAMES[2:]}
        server = self.server()
        server.call("search", slides=[slide("s1")])
        self.api.revoke_all()
        result = server.call("specimen", sheet=[{"id": "s1", "names": [NAMES[0]]}])
        self.assertTrue(text_of(result).startswith("THEODORE SIGN_IN_REQUIRED: "), text_of(result))
        self.withdrawal_settled()
        for inst in self.api.installations.values():
            inst["revoked"] = False
        self.sign_in()
        again = server.call("specimen", sheet=[{"id": "s1", "names": [NAMES[0]]}])
        self.assertNotIn("isError", again, text_of(again))
        self.assertEqual([b["type"] for b in again["content"]], ["text", "image"])
        self.assertEqual(self.api.sheet_bodies[-1]["slides"][0]["fill"], [], "nothing of before the refusal is used")

    def withdrawal_settled(self, within: float = 60.0) -> None:
        """A revoked device's refusal ends this computer's access (withdraw.py): the first Theodore process that can
        removes the engine and packs; while that is postponed (a packs job still running), the service's own timer, 5 s
        after its start, stops the workers, removes them and stops the service (timers._withdraw). A sign-in made
        before that has played out races the stop: a call sent while the old service winds down, and a new one cannot
        start within the relay's wait, is answered RETRY (linux-x64 under the full suite's load, release 0.5.8). So the
        test waits until the removal was made by another process (the service then never stops for it), or until the
        service that began the withdrawal has ended."""
        record = self.box.home / "state" / "withdrawn.json"
        log = self.box.home / "logs" / "service.log"
        deadline = time.monotonic() + within
        while time.monotonic() < deadline:
            text = log.read_text(encoding="utf-8") if log.exists() else ""
            try:
                state = json.loads(record.read_text(encoding="utf-8")).get("state") if record.exists() else None
            except (OSError, ValueError):
                state = "pending"            # being written: look again
            if "access withdrawn:" in text:   # the service's timer took the withdrawal: it stops when done
                if "service ended" in text:
                    return
            elif state != "pending":
                return
            time.sleep(0.05)
        self.fail(f"the withdrawal did not settle within {within:g} s (state {state}); service log:\n{text[-2000:]}")

    def test_nothing_is_written_to_disk(self):
        self.api.specimen_mark = b"account-token"
        temp = Path(self.box.env["TMPDIR"])
        theodores = lambda: sorted(p.name for p in temp.iterdir() if p.name.startswith("theodore"))      # noqa: E731
        before = theodores()
        server = self.server()
        server.call("search", slides=[slide("s1")])
        image = [b for b in server.call("specimen", sheet=[{"id": "s1", "names": [NAMES[0]]}])["content"] if b["type"] == "image"]
        self.assertIn(b"theodore-mark/1 account-token", base64.b64decode(image[0]["data"]), "sent as the service marked it")
        server.close()
        self.assertEqual(theodores(), before, "no specimen folder in the temporary root")
        for root in (self.box.home, temp, self.box.user_home):
            for path in root.rglob("*"):
                if path.is_file() and not path.is_symlink() and "engines" not in path.parts:
                    data = path.read_bytes()
                    for marker in (b"contact sheet: ", b"made-up exhibit", SHAPE_MARKER.encode(), b"worked-zz-sample"):
                        self.assertNotIn(marker, data, f"{marker!r} written to {path}")


class Chat(SearchCase):
    """The chat's one tool (the Claude app's chat, Codex): action "search", and "specimen" with sheet, as the plugin's."""

    def test_the_chat_searches_and_its_sheets_fill_from_its_searches(self):
        from theodore_client import chatbuild, mcp
        self.api.search_rankings = {"s1": NAMES[2:]}
        for flag in ("claude-desktop", "codex"):
            with self.subTest(flag):
                server = self.server(args=("--for", flag))
                tool = server.send("tools/list")["result"]["tools"][0]
                props = tool["inputSchema"]["properties"]
                self.assertIn("search", props["action"]["enum"])
                self.assertEqual((props["slides"]["maxItems"], props["sheet"]["maxItems"]), (20, 10))
                rows = server.call("theodore", action="search", slides=[slide("s1")])
                self.assertTrue(text_of(rows).startswith("slide s1\n1. worked-zz-sample-03\n"), text_of(rows))
                self.assertNotIn("manual", rows["content"][-1]["text"], "the rows as they are: no step of the client's")
                result = server.call("theodore", action="specimen", sheet=[{"id": "s1", "names": [NAMES[0]]}])
                cells = [NAMES[0]] + NAMES[2:10]
                self.assertEqual([b["type"] for b in result["content"]], ["text", "image"], "the sheet as it is: no step of the client's")
                self.assertEqual(result["content"][0]["text"], "s1: " + ", ".join(f"{i}. {n}" for i, n in enumerate(cells, 1)))
                self.assertEqual(base64.b64decode(result["content"][1]["data"]), contact_sheet(cells))
                self.assertEqual(self.api.sheet_bodies[-1]["slides"][0]["fill"], NAMES[2:11], "fill from this chat's search")
                both = server.call("theodore", action="specimen", file="cover-01.jpg", sheet=[{"id": "s1", "names": [NAMES[0]]}])
                self.assertTrue(both.get("isError"))
                self.assertIn(f'call {mcp.DESKTOP_TOOL} again with one of them', text_of(both))
                server.close()


class Shell(SearchCase):
    """A shell (`theodore search`, `theodore specimen --sheet`): the same search and sheets; the rows in parts where the
    host does not keep a long output whole; contact sheets as files, as the shell's specimen sheets are."""

    # Through the running service, as a shell's commands go (the suite's sandbox runs them in their own process); one
    # session of the host's.
    SESSION = {"CLAUDE_CODE_SESSION_ID": "shell-session-1", "THEODORE_SERVICE": "1"}

    def write(self, name: str, value) -> str:
        (self.box.tmp / name).write_text(json.dumps(value), encoding="utf-8")
        return name

    def searches(self) -> int:
        return len([r for r in self.api.requests if r["path"] == "/v1/search/worked"])

    def test_the_shell_searches_and_its_sheets_fill_from_that_search(self):
        self.api.search_rankings = {"s1": NAMES[3:]}
        found = self.client("search", self.write("slides.json", {"slides": [slide("s1")]}), env=self.SESSION)
        self.assertEqual(found.returncode, 0, found.stdout + found.stderr)
        self.assertTrue(found.stdout.startswith("slide s1\n1. worked-zz-sample-04\n   shows: made-up exhibit 4\n"), found.stdout)
        made = self.client("specimen", "--sheet", self.write("sheet.json", [{"id": "s1", "names": [NAMES[0]]}]), env=self.SESSION)
        self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
        cells = [NAMES[0]] + NAMES[3:11]
        line, where = made.stdout.splitlines()
        self.assertEqual(line, "s1: " + ", ".join(f"{i}. {n}" for i, n in enumerate(cells, 1)))
        path = Path(where)
        self.assertEqual(path.parent, (self.box.home / "work" / "scratch" / "sheets" / "shell-session-1").resolve())
        self.assertEqual(path.read_bytes(), contact_sheet(cells))
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(self.api.sheet_bodies[-1]["slides"][0]["fill"], NAMES[3:12])
        alone = self.client("specimen", "--sheet", "sheet.json", env={**self.SESSION, "THEODORE_SERVICE": "0"})
        self.assertEqual(alone.returncode, 0, alone.stdout + alone.stderr)
        self.assertEqual(self.api.sheet_bodies[-1]["slides"][0]["fill"], [], "a command in a process of its own keeps no session")

    def test_the_tools_and_the_shell_of_one_session_share_its_rankings(self):
        self.api.search_rankings = {"s1": NAMES[1:]}
        server = self.server(env=self.SESSION)
        server.call("search", slides=[slide("s1")])
        made = self.client("specimen", "--sheet", self.write("sheet.json", {"sheet": [{"id": "s1", "names": [NAMES[0]]}]}),
                           env=self.SESSION)
        self.assertEqual(made.returncode, 0, made.stdout + made.stderr)
        self.assertEqual(self.api.sheet_bodies[-1]["slides"][0]["fill"], NAMES[1:10])
        server.close()

    def test_long_rows_come_in_parts_from_one_request(self):
        source = self.write("slides.json", [slide(f"s{i}") for i in range(10)])
        first = self.client("search", source, env=self.SESSION)
        self.assertTrue(first.stdout.startswith("=== theodore search: part 1 of 2 of the rows ===\nslide s0\n"), first.stdout[:200])
        self.assertIn("NOT COMPLETE: the next part is ", first.stdout)
        self.assertTrue(first.stdout.rstrip().endswith(f"search {source} --part 2 ==="), first.stdout[-200:])
        second = self.client("search", source, "--part", "2", env=self.SESSION)
        self.assertTrue(second.stdout.rstrip().endswith("=== end of part 2 of 2; the last part ==="))
        self.assertEqual(self.searches(), 1, "the later part comes from memory")
        for result in (first, second):
            self.assertLessEqual(len(result.stdout), 24000 + 300)
        whole = self.client("search", source, env={**self.SESSION, "CLAUDECODE": "1"})
        body = lambda out: "".join(line for line in out.splitlines(keepends=True) if not line.startswith("==="))  # noqa: E731
        self.assertEqual(body(first.stdout) + body(second.stdout), whole.stdout, "the parts are the whole rows, cut where a row ends")
        self.assertFalse(whole.stdout.startswith("==="), "a host that keeps long output whole gets it whole")

    def test_standard_input_and_wrong_input(self):
        command = [sys.executable, "-I", str(CLIENT_DIR), "search", "-"]
        done = subprocess.run(command, input=json.dumps({"slides": [slide("s1")]}), env={**self.box.env, **self.SESSION},
                              capture_output=True, text=True, timeout=120, cwd=str(self.box.tmp))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue(done.stdout.startswith("slide s1\n1. "), done.stdout)
        self.assertEqual([p.name for p in (self.box.home / "work" / "scratch").glob(".stdin-*")], [])
        (self.box.tmp / "bad.json").write_text("{not json", encoding="utf-8")
        for args in (("search", "bad.json"), ("search", "missing.json"), ("specimen", "cover-01.jpg", "--sheet", "bad.json")):
            result = self.client(*args, env=self.SESSION)
            self.assertTrue(result.stdout.startswith("THEODORE USAGE: "), (args, result.stdout))
            self.assertEqual(result.returncode, 64)


class Ranks(unittest.TestCase):
    def test_bounded_latest_wins_and_forgotten_per_session(self):
        ranks = worked.Ranks()
        ranks.remember("a", {"s1": NAMES, "s2": NAMES[:2]})
        ranks.remember("a", {"s1": NAMES[5:]})
        self.assertEqual((ranks.fill("a", "s1"), ranks.fill("a", "s2"), ranks.fill("b", "s1")), (NAMES[5:], NAMES[:2], []))
        self.assertEqual(ranks.fill("a", "s9"), [])
        ranks.remember("a", {f"x{i}": ["worked-a"] for i in range(worked.SLIDES_KEPT + 5)})
        self.assertEqual(ranks.fill("a", "s1"), [], "the oldest slides go first")
        self.assertEqual(ranks.fill("a", f"x{worked.SLIDES_KEPT + 4}"), ["worked-a"])
        for i in range(worked.SESSIONS_MAX):
            ranks.remember(f"other{i}", {"s1": ["worked-b"]})
        self.assertEqual(ranks.fill("a", f"x{worked.SLIDES_KEPT + 4}"), [], "the oldest sessions go first")
        ranks.forget(f"other{worked.SESSIONS_MAX - 1}")
        self.assertEqual(ranks.fill(f"other{worked.SESSIONS_MAX - 1}", "s1"), [])
        self.assertEqual(ranks.fill("other0", "s1"), ["worked-b"])
        ranks.forget()
        self.assertEqual(ranks.fill("other0", "s1"), [])

    def test_the_service_forgets_a_session_when_it_ends(self):
        from theodore_client.service import server
        worked.RANKS.remember("ending", {"s1": NAMES})
        worked.RANKS.remember("going-on", {"s1": NAMES})
        self.addCleanup(worked.RANKS.forget)
        service = types.SimpleNamespace(log=lambda message: None)       # every other part it closes is missing here
        server.Service._session_closed(service, types.SimpleNamespace(id="ending", host="claude-code"))
        self.assertEqual((worked.RANKS.fill("ending", "s1"), worked.RANKS.fill("going-on", "s1")), ([], NAMES[:9]))

    def test_names_are_taken_from_their_links(self):
        self.assertEqual([worked._name(v) for v in ("worked-xx-01", "specimens/worked-xx-01.jpg", "references/worked-xx-01.md",
                                                     "worked-xx-01.jpg", " worked-xx-01 ")], ["worked-xx-01"] * 5)
        for bad in ("cover-01.jpg", "worked-", "specimens/worked-xx-01.md", "../worked-xx", "worked-xx/01", 3, None):
            self.assertIsNone(worked._name(bad), bad)


if __name__ == "__main__":
    unittest.main()
