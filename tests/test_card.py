"""Theodore's card (card.py, card_files/): an MCP App for an assistant that draws one, and nothing at all for the rest."""

from __future__ import annotations

import json
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from support import ClientCase
from test_mcp import Server

from theodore_client import card, core, style  # noqa: E402

DRAWS = {"extensions": {card.EXTENSION: {"mimeTypes": [card.MIME]}}}


class CardCase(ClientCase):
    def server(self, client: str = "claude-ai", capabilities: dict | None = DRAWS, args: tuple = ()) -> Server:
        server = Server(self, env={"THEODORE_TEST_POLL_INTERVAL": "0"}, args=args)
        self.addCleanup(server.close)
        self.hello = server.send("initialize", {"protocolVersion": "2025-06-18", "capabilities": capabilities or {},
                                                "clientInfo": {"name": client, "version": "1"}})["result"]
        return server

    def state(self, server: Server, **more) -> dict:
        return server.call("card", do="state", **more)["structuredContent"]


class Protocol(CardCase):
    def test_an_assistant_that_draws_no_cards_is_told_nothing_of_them(self):
        for capabilities in ({}, {"extensions": {}}, {"extensions": {card.EXTENSION: {"mimeTypes": ["text/plain"]}}}):
            server = self.server(capabilities=capabilities)
            self.assertEqual(self.hello["capabilities"], {"tools": {"listChanged": True}})
            self.assertEqual([t["name"] for t in server.send("tools/list")["result"]["tools"]], ["theodore"])
            self.assertEqual(server.send("resources/list")["error"]["code"], -32601)
            self.assertTrue(server.call("show", what="setup")["isError"])
            text = server.call("theodore", action="begin")["content"][0]["text"]
            self.assertIn("/device?code=", text, "the link, in words")
            self.assertNotIn(" show ", text)

    def test_the_card_is_listed_and_read_with_a_policy_that_fetches_nothing(self):
        for client, first in (("claude-ai", ["theodore"]), ("claude-code", ["pptx", "guide", "specimen", "search", "theodore", "list"])):
            server = self.server(client)
            self.assertEqual(self.hello["capabilities"]["resources"], {})
            tools = server.send("tools/list")["result"]["tools"]
            self.assertEqual([t["name"] for t in tools], first + ["show", "card"])
            self.assertEqual(tools[-2]["_meta"]["ui"]["resourceUri"], card.URI)
            self.assertEqual(tools[-1]["_meta"]["ui"]["visibility"], ["app"], "the assistant never sees the card's own tool")
            self.assertEqual([r["uri"] for r in server.send("resources/list")["result"]["resources"]], [card.URI])
            contents = server.send("resources/read", {"uri": card.URI})["result"]["contents"]
            self.assertEqual(len(contents), 1)
            self.assertEqual((contents[0]["mimeType"], contents[0]["_meta"]["ui"]["csp"]),
                             (card.MIME, {"connectDomains": [], "resourceDomains": []}))
            self.assertEqual(contents[0]["text"], card.page())
            self.assertEqual(server.send("resources/read", {"uri": "ui://theodore/other"})["error"]["code"], -32002)

    def test_the_icon_is_small_and_whole(self):
        self.server(capabilities={})
        icon = self.hello["serverInfo"]["icons"][0]
        self.assertTrue(icon["src"].startswith("data:image/png;base64,iVBOR"))
        self.assertLess(len(json.dumps(self.hello["serverInfo"])), 16_000)

    def test_log_in_then_progress_then_ready(self):
        server = self.server()
        begin = server.call("theodore", action="begin")
        self.assertNotIn("isError", begin, "nothing has failed")
        self.assertIn('show with what "setup"', begin["content"][0]["text"])
        shown = server.call("show", what="setup")
        self.assertNotIn("isError", shown)
        opened = shown["structuredContent"]
        self.assertEqual((opened["view"], opened["state"]), ("setup", "sign_in"))
        self.assertIn("/device?code=", opened["url"])
        self.assertIn("Only if they see no card: please open " + opened["url"], shown["content"][0]["text"])
        self.assertEqual(self.state(server)["state"], "sign_in")
        self.assertEqual(self.state(server)["url"], opened["url"], "one sign-in, one link")
        self.api.approve_device()
        seen, deadline = [], time.monotonic() + 60
        while (now := self.state(server))["state"] != "done":
            self.assertEqual(now["state"], "working", now)
            seen.append(now["part"])
            self.assertLess(time.monotonic(), deadline, seen)
            time.sleep(0.05)
        self.assertEqual(seen, sorted(seen, key=["runtime", "engine"].index), "the runtime first, then the engine")
        self.assertEqual(server.call("show", what="setup")["structuredContent"], {"view": "setup", "state": "done"})

    def test_a_declined_log_in_gives_a_new_link(self):
        server = self.server()
        first = server.call("show", what="setup")["structuredContent"]["url"]
        self.api.approve_device(deny=True)
        again = self.state(server)
        self.assertEqual(again["state"], "sign_in")
        self.assertNotEqual(again["url"], first)

    def test_an_engine_that_cannot_be_set_up_is_a_failure_until_tried_again(self):
        self.api.publish_engine("1.0.0-rc.91", b"not a zip")
        server = self.server()
        server.call("show", what="setup")
        self.api.approve_device()
        deadline = time.monotonic() + 60
        while (now := self.state(server))["state"] == "working":
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.2)
        self.assertEqual(now["state"], "failed", now)
        self.assertTrue(now["why"].startswith("THEODORE "))
        self.assertEqual(self.state(server)["state"], "failed", "it stands")
        self.assertEqual(self.state(server, again=True)["state"], "working")


class Style(CardCase):
    def test_the_first_deck_asks_the_style_with_the_card_and_keeps_the_answer(self):
        self.ready()
        core.write_json(self.box.home / "state" / style.FILE, {"pending": True})
        server = self.server()
        begin = server.call("theodore", action="begin")["content"][0]["text"]
        self.assertIn('call the Theodore tool show with what "style"', begin)
        asked = server.call("show", what="style")["structuredContent"]
        self.assertEqual(asked["view"], "style")
        self.assertNotIn("show with", server.call("theodore", action="begin")["content"][0]["text"], "asked once")
        self.assertEqual(server.call("card", do="style", since=asked["asked"])["structuredContent"], {"view": "style"})
        chosen = {"corners": "soft", "fills": "flat", "pictures": "none"}
        self.assertEqual(server.call("card", do="style", **chosen)["structuredContent"], {"view": "style", "chosen": chosen})
        self.assertEqual([p["text"] for p in self.api.preferences], [style.note_text(chosen)])
        self.assertEqual(server.call("card", do="style", since=asked["asked"])["structuredContent"]["chosen"], chosen,
                         "a conversation opened again shows what was chosen")
        self.assertNotIn("chosen", server.call("card", do="style", since=asked["asked"] + 60)["structuredContent"])

    def test_codex_asks_the_style_with_the_card_and_not_in_words(self):
        self.ready()
        core.write_json(self.box.home / "state" / style.FILE, {"pending": True})
        begin = self.server("codex-mcp-client", args=("--for", "codex")).call("theodore", action="begin")["content"][0]["text"]
        self.assertTrue(begin.startswith("THEODORE NOTICE: before you plan this deck, call the Theodore tool show"), begin[:300])
        self.assertNotIn("![", begin)


class File(unittest.TestCase):
    def test_it_is_one_page_under_its_size_that_names_no_address(self):
        text = card.page()
        self.assertLess(len(text.encode("utf-8")), 512 * 1024)
        page, *media = text.split('<script type="application/json" class="media">')
        self.assertNotRegex(page, r'(src|href)="?https?:|@import|url\((?!#)')
        self.assertEqual({value.split(":", 1)[0] for part in media for value in json.loads(part.partition("</script>")[0]).values()}, {"data"})


if __name__ == "__main__":
    unittest.main()
