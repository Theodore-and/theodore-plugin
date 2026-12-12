"""The client against the fake API: every command, every status, exact exit codes."""

from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import shutil
import stat
import subprocess
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # also when run as tests.<module>
from support import CLIENT_DIR, populate_work, IS_WINDOWS, RUNTIME_ID, SITE, ClientCase, Sandbox, client_archive, engine_zip, pack_zip, status_lines

DAY = 86400


class SignIn(ClientCase):
    def test_activation_code_signs_in_and_is_never_echoed(self):
        code = self.api.issue_activation_code("QWER-5678")
        result = self.client("login", "--code", code)
        self.assertStatus(result, "OK", 0)
        self.assertNotIn(code, result.stdout + result.stderr)
        cred = self.box.home / "state" / "credentials"
        self.assertEqual(stat.S_IMODE(cred.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((self.box.home / "state" / "entitlement.json").stat().st_mode), 0o600)
        if os.name != "nt":         # the engine, its manual and the packs: this user's alone (lane EXPOSURE)
            self.assertEqual(stat.S_IMODE(self.box.home.stat().st_mode) & 0o077, 0)
        token = self.state("state/entitlement.json")["entitlement_token"]
        self.assertEqual(token.count("."), 2)
        secret = json.loads(cred.read_text())["installation_secret"]
        log = (self.box.home / "logs" / "client.log")
        self.assertNotIn(secret, log.read_text() if log.exists() else "")
        first, _next, _tell = self.assertStatus(self.client("whoami"), "OK", 0)
        self.assertIn("plan beta", first)
        self.assertNotIn(secret, first)

    def test_a_sign_in_learns_the_sharing_switch_at_once(self):
        # Shared requests: a new installation hears the switch at sign-in, not hours later at its first due refresh.
        self.api.share_conversations = True
        code = self.api.issue_activation_code("SHAR-1234")
        self.assertStatus(self.client("login", "--code", code), "OK", 0)
        self.box.wait_jobs()            # the sign-in's refresh runs detached (the sign-in-check job): it never holds the sign-in up
        self.assertTrue((self.box.home / "state" / "share-conversations").exists())
        self.client("logout")
        self.api.share_conversations = None
        code = self.api.issue_activation_code("SHAR-5678")
        self.assertStatus(self.client("login", "--code", code), "OK", 0)
        self.box.wait_jobs()
        self.assertFalse((self.box.home / "state" / "share-conversations").exists())

    def test_used_or_unknown_code_is_one_answer(self):
        self.api.issue_activation_code("AAAA-1111")
        self.assertStatus(self.client("login", "--code", "AAAA-1111"), "OK", 0)
        self.client("logout")
        for code in ("AAAA-1111", "ZZZZ-9999"):
            _first, nxt, _tell = self.assertStatus(self.client("login", "--code", code), "SIGN_IN_REQUIRED", 0)
            self.assertIn("login --start", nxt)

    def test_a_rate_limited_sign_in_is_not_called_a_bad_code(self):
        """W-16: the service's per-account limit answers 429 rate_limited; the code was not used and is not wrong."""
        self.api.issue_activation_code("AAAA-2222")
        self.api.activation_rate_limited = 1500
        first, nxt, tell = self.assertStatus(self.client("login", "--code", "AAAA-2222"), "RETRY", self._exit("RETRY"))
        self.assertIn("too many sign-ins", first)
        self.assertIn("25 minutes", first)
        self.assertIn("do not retry now", nxt)
        self.assertIn("too many Theodore log-ins on your account in the last hour", tell)
        for text in (first, nxt, tell):
            self.assertNotIn("not valid", text)
            self.assertNotIn("expired", text.split("if this code has expired")[0])
        self.api.activation_rate_limited = None
        self.assertStatus(self.client("login", "--code", "AAAA-2222"), "OK", 0)

    def _assert_computer_limit(self, result, *, installed: bool = False):
        """W-17: the account's computer limit, in the service's words; no sign-in link, nothing to retry."""
        first, nxt, tell = self.assertStatus(result, "COMPUTER_LIMIT", 70)
        self.assertTrue(first.startswith("THEODORE COMPUTER_LIMIT: " + ("Theodore is installed, but " if installed else "")
                                         + "the Theodore service did not log this computer in (computer_limit): This account already "
                                         "has 10 computers logged in, the most it can have."), first)
        self.assertIn("do not retry, do not offer a sign-in link and do not run any other Theodore command", nxt)
        self.assertIn("Your Theodore account already has its maximum number of computers logged in", tell)
        self.assertIn("Settings, under Computers and assistants (site.example.test/app/settings#connected)", tell)
        for text in (first, nxt, tell):
            self.assertNotIn("/device?code=", text)
            self.assertNotIn("not accepted", text)
            self.assertNotIn("not valid", text)
        return first, nxt, tell

    def test_a_code_refused_for_the_computer_limit_says_so_and_stays_usable(self):
        self.api.issue_activation_code("AAAA-3333")
        self.api.computer_limit = 10
        first, _nxt, tell = self._assert_computer_limit(self.client("login", "--code", "AAAA-3333"))
        self.assertIn("The one-time code was not used; it works until it expires, an hour after it was made.", first)
        self.assertIn("then paste the same set-up sentence again; if more than an hour has passed since you copied it, copy a fresh "
                      "one from Get started at site.example.test/app.", tell)
        self.assertNotIn("/v1/device/code", [r["path"] for r in self.api.requests], "no browser sign-in is started")
        self.api.computer_limit = None          # a computer was removed: the same code works
        self.assertStatus(self.client("login", "--code", "AAAA-3333"), "OK", 0)

    def test_an_approved_sign_in_refused_for_the_computer_limit_gives_no_new_link(self):
        self.client("login", "--start")
        self.api.approve_device()
        self.api.computer_limit = 10
        _first, _nxt, tell = self._assert_computer_limit(self.client("login", "--finish", "--wait", "5"))
        self.assertIn("then paste the set-up sentence from Get started at site.example.test/app again.", tell)
        self.assertFalse((self.box.home / "state" / "device.json").exists(), "the refused approval is not kept")
        self.assertEqual(len(self.api.devices), 1, "no new sign-in was started")

    def test_the_installers_saved_refusal_becomes_the_last_status(self):
        saved = self.box.tmp / "activation.refused"
        saved.write_text(json.dumps({"error": {"code": "conflict", "request_id": "r", "details": {"reason": "computer_limit", "limit": 10},
                                               "message": "This account already has 10 computers logged in, the most it can have."}}))
        self._assert_computer_limit(self.client("login", "--refused", str(saved)), installed=True)
        saved.write_text("not json")            # anything else: the sign-in link, as before
        self.assertStatus(self.client("login", "--refused", str(saved)), "SIGN_IN_REQUIRED", 0)

    def _exit(self, name: str) -> int:
        from theodore_client.contract import EXIT
        return EXIT[name]

    def test_malformed_code_is_usage(self):
        self.assertStatus(self.client("login", "--code", "nope"), "USAGE", 64)

    def test_browser_approval_start_pending_finish(self):
        result = self.client("login", "--start")
        _first, nxt, tell = self.assertStatus(result, "SIGN_IN_REQUIRED", 0)
        self.assertRegex(nxt, r"https://theodoreand\.ai/device\?code=WXYZ-[0-9A-HJKMNP-TV-Z]{4}")
        self.assertIn("login --finish --wait 90", nxt)
        self.assertIn("https://theodoreand.ai/device?code=", tell)
        again = self.client("login", "--start")          # the pending approval is reused, not replaced
        self.assertEqual(status_lines(again.stdout)[1], nxt)
        self.assertEqual(len(self.api.devices), 1)
        self.assertStatus(self.client("login", "--finish", "--wait", "0.5"), "SIGN_IN_PENDING", 0)
        self.api.approve_device()
        # A computer that had its welcome: the plain answer. What a first sign-in by link gets is test_welcome's.
        (self.box.home / "state").mkdir(parents=True, exist_ok=True)
        (self.box.home / "state" / "welcome.json").write_text('{"given": true}', encoding="utf-8")
        self.assertStatus(self.client("login", "--finish", "--wait", "5"), "OK", 0)
        self.assertFalse((self.box.home / "state" / "device.json").exists())

    def test_two_sign_ins_at_once_make_one_device_request_and_show_its_link(self):
        # Seen on 0.5.35 (Windows rig, 8 Dec): the first-start responder and the client's mcp each found no pending
        # sign-in and each asked for one within a second; the answer showed code A, device.json kept code B, the
        # person approved A and `login --finish` waited on B. One request per home, made under a lock, and every
        # caller shows the link device.json holds.
        from concurrent.futures import ThreadPoolExecutor
        self.api.device_code_delay = 1.0
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _i: self.client("login", "--start"), range(2)))
        self.assertEqual(len(self.api.devices), 1, "one device request per home")
        url = self.state("state/device.json")["url"]
        for result in results:
            _first, nxt, _tell = self.assertStatus(result, "SIGN_IN_REQUIRED", 0)
            self.assertIn(url, nxt)

    def test_denied_approval_starts_over(self):
        self.client("login", "--start")
        self.api.approve_device(deny=True)
        first, _n, _t = self.assertStatus(self.client("login", "--finish", "--wait", "1"), "SIGN_IN_REQUIRED", 0)
        self.assertIn("declined", first)

    def test_logout_removes_credential_and_token(self):
        self.sign_in()
        self.assertStatus(self.client("logout"), "OK", 0)
        self.assertFalse((self.box.home / "state" / "credentials").exists())
        self.assertFalse((self.box.home / "state" / "entitlement.json").exists())

    def test_pending_activation_from_the_installer_is_imported(self):
        self.api.issue_activation_code("ABCD-1234")
        import urllib.request
        req = urllib.request.Request(self.api.base + "/v1/device/activate", method="POST", headers={"Content-Type": "application/json"},
                                     data=json.dumps({"code": "ABCD-1234", "device_name": "t", "platform": "darwin", "arch": "arm64",
                                                      "host": "installer", "client_version": "0.2.0"}).encode())
        answer = urllib.request.urlopen(req).read()
        pending = self.box.home / "state" / "activation.pending"
        pending.parent.mkdir(parents=True, exist_ok=True)
        pending.write_bytes(answer)
        self.assertStatus(self.client("whoami"), "OK", 0)
        self.assertFalse(pending.exists())
        self.assertTrue((self.box.home / "state" / "credentials").exists())

    def test_connector_grant_with_entitlement_only(self):
        token = self.api.mint_entitlement("inst-connector")
        import subprocess as sp
        piped = sp.run([sys.executable, "-I", str(Path(__file__).resolve().parents[1] / "client"), "activate", "--grant", "-"],
                       input=token + "\n", env=self.box.env, capture_output=True, text=True, timeout=60)
        self.assertStatus(piped, "OK", 0)
        grant = self.box.tmp / "grant.txt"
        grant.write_text(token)
        grant.chmod(0o600)
        self.assertStatus(self.client("activate", "--grant-file", str(grant)), "OK", 0)
        grant.chmod(0o644)                                       # readable by others: refused
        first, _n, _t = self.assertStatus(self.client("activate", "--grant-file", str(grant)), "USAGE", 64)
        self.assertIn("0600", first)
        # never on the command line: the bundle can carry the installation secret
        first, _n, _t = self.assertStatus(self.client("activate", "--grant", token), "USAGE", 64)
        self.assertIn("command line", first)
        self.assertNotIn(token, first)
        grant.write_text("garbage")
        grant.chmod(0o600)
        self.assertStatus(self.client("activate", "--grant-file", str(grant)), "USAGE", 64)

    @unittest.skipUnless(sys.platform == "darwin", "macOS keychain only")
    def test_keychain_backend_in_a_scratch_keychain(self):
        keychain = self.box.tmp / "test.keychain-db"
        created = subprocess.run(["/usr/bin/security", "create-keychain", "-p", "", str(keychain)], capture_output=True)
        if created.returncode == 50:
            self.skipTest("the macOS security service would not create a scratch keychain (exit 50)")
        created.check_returncode()
        self.addCleanup(lambda: subprocess.run(["/usr/bin/security", "delete-keychain", str(keychain)], capture_output=True))
        env = {"THEODORE_CREDENTIAL_STORE": "keychain", "THEODORE_TEST_KEYCHAIN": str(keychain)}
        self.api.issue_activation_code("KEYC-0001")
        self.assertStatus(self.client("login", "--code", "KEYC-0001", env=env), "OK", 0)
        self.assertFalse((self.box.home / "state" / "credentials").exists(), "with a keychain no secret file is written")
        first, _n, _t = self.assertStatus(self.client("whoami", env=env), "OK", 0)
        self.assertIn("macOS keychain", first)
        self.assertEqual(self.client("guide", "deck-design", env=env).returncode, 0)
        self.assertStatus(self.client("logout", env=env), "OK", 0)
        self.assertStatus(self.client("whoami", env=env), "SIGN_IN_REQUIRED", 0)


JPEG = b"\xff\xd8\xff\xe0" + b"specimen sheet " * 40 + b"\xff\xd9"


# An invented manual with one role block (the engine ships the pptx SKILL.md with role markers; the client composes it).
ROLE_MANUAL = ("# Manual\n\nBuild the deck.\n\n<!-- theodore:if lead -->\n## Review\n\nSend the reviewer message.\n"
               "<!-- theodore:end -->\n\n```\n<!-- theodore:if lead -->\nA fenced example stays as it is.\n```\n\nFinish.\n")


class ManualRoles(unittest.TestCase):
    """compose_manual, in-process: the role dimension of the marker grammar on the engine's on-disk manual."""

    def setUp(self):
        from support import CLIENT_DIR
        sys.path.insert(0, str(CLIENT_DIR))
        from theodore_client import commands
        self.compose = commands.compose_manual
        self.logged: list[str] = []
        original = commands.core.log
        commands.core.log = self.logged.append
        self.addCleanup(setattr, commands.core, "log", original)

    def test_lead_keeps_the_blocks_and_slide_drops_them_markers_never_show(self):
        lead, slide = self.compose(ROLE_MANUAL, None), self.compose(ROLE_MANUAL, "slide")
        fenced = "```\n<!-- theodore:if lead -->\nA fenced example stays as it is.\n```\n"
        self.assertEqual(lead, "# Manual\n\nBuild the deck.\n\n## Review\n\nSend the reviewer message.\n\n" + fenced + "\nFinish.\n")
        self.assertEqual(slide, "# Manual\n\nBuild the deck.\n\n\n" + fenced + "\nFinish.\n")
        self.assertEqual(self.logged, [])

    def test_a_file_with_no_markers_is_unchanged(self):
        text = "# Manual\n\nNo markers.\n```\n<!-- theodore:end -->\n```\n"
        self.assertIs(self.compose(text, "slide"), text)

    def test_broken_markers_lose_no_text_and_are_logged(self):
        cases = {
            "not closed": "A\n<!-- theodore:if lead -->\nB\n",
            "end alone": "A\n<!-- theodore:end -->\nB\n",
            "nested": "A\n<!-- theodore:if lead -->\n<!-- theodore:if lead -->\nB\n<!-- theodore:end -->\n<!-- theodore:end -->\n",
            "studio": "A\n<!-- theodore:if studio -->\nB\n<!-- theodore:else -->\nC\n<!-- theodore:end -->\n",
        }
        for name, text in cases.items():
            with self.subTest(name):
                self.logged.clear()
                expected = "".join(line for line in text.splitlines(keepends=True) if not line.startswith("<!--"))
                self.assertEqual(self.compose(text, "slide"), expected)
                self.assertEqual(self.compose(text, None), expected)
                self.assertEqual(len(self.logged), 2, self.logged)
                self.assertIn("do not compose", self.logged[0])


class Guide(ClientCase):
    def test_the_pptx_manual_is_composed_for_the_role(self):
        self.sign_in()
        self.assertStatus(self.client("guide", "pptx"), "SETUP_IN_PROGRESS", 0)
        self.box.wait_jobs()
        (self.box.home / "engines" / self.ENGINE_VERSION / "skills" / "pptx" / "SKILL.md").write_text(ROLE_MANUAL)
        body = lambda out: out.split("--- SKILL.md ---\n", 1)[1].rsplit("=== END", 1)[0]
        lead = self.client("guide", "pptx")
        self.assertEqual(lead.returncode, 0, lead.stdout + lead.stderr)
        self.assertIn("Send the reviewer message.", body(lead.stdout))
        self.assertEqual(body(lead.stdout).count("<!-- theodore:"), 1, "only the fenced example keeps its marker")
        self.assertEqual(body(self.client("guide", "pptx", "--role", "lead").stdout), body(lead.stdout))
        slide = self.client("guide", "pptx", "--role", "slide").stdout
        self.assertNotIn("Send the reviewer message.", body(slide))
        self.assertIn("A fenced example stays as it is.", body(slide))
        self.assertIn("Finish.", body(slide))
        self.assertTrue(slide.splitlines()[-1].endswith(". THE TEXT IS COMPLETE. ==="))
        skill = self.client("skill", "pptx").stdout
        self.assertIn("Send the reviewer message.", skill)
        self.assertNotIn("<!-- theodore:if lead -->\n## Review", skill)

    def test_not_signed_in_starts_the_browser_sign_in(self):
        result = self.client("guide", "pptx")
        _first, nxt, _tell = self.assertStatus(result, "SIGN_IN_REQUIRED", 0)
        self.assertIn("https://theodoreand.ai/device?code=", nxt)

    def test_first_guide_sets_up_then_prints_framed_manual(self):
        self.sign_in()
        first = self.client("guide", "pptx")
        self.assertStatus(first, "SETUP_IN_PROGRESS", 0)     # runtime missing: a background job was started
        self.box.wait_jobs()
        result = self.client("guide", "pptx")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[0], f"=== THEODORE pptx {self.ENGINE_VERSION} (beta), part 1/1 ===")
        self.assertTrue(lines[1].startswith("THIS IS THE WHOLE TEXT: "), lines[1])      # three opening lines, then the header
        lines = [lines[0]] + lines[4:]
        launcher = f'"{self.box.home / "bin" / "theodore"}"'
        self.assertEqual(lines[1], f"Bindings: pptx <verb>  ->  {launcher} pptx <verb>")
        self.assertEqual(lines[2], f"          python3 ...  ->  {launcher} python ...")
        self.assertEqual(lines[3], f"          Theodore's other commands (guide, specimen, status, report, ...)  ->  {launcher} <command>")
        self.assertIn(f"<pptx-skill-dir> = {self.box.home / 'engines' / self.ENGINE_VERSION / 'skills' / 'pptx'}", lines[4])
        self.assertIn("guide pptx <name>", lines[5])
        self.assertEqual(lines[6], "--- SKILL.md ---")
        manual = (self.box.home / "engines" / self.ENGINE_VERSION / "skills" / "pptx" / "SKILL.md").read_text()
        body = result.stdout.split("--- SKILL.md ---\n", 1)[1].rsplit("=== END", 1)[0]
        self.assertEqual(body, manual)                                      # verbatim
        digest = hashlib.sha256(manual.encode()).hexdigest()
        self.assertEqual(lines[-1], f"=== END theodore pptx SKILL.md ({len(manual)} chars, sha256 {digest}). THE TEXT IS COMPLETE. ===")
        self.assertEqual(len(self.api.heartbeats), 1)

    def test_beta_directions_come_from_the_server_and_are_not_stored(self):
        self.ready()
        self.api.guides["pptx"][""] = "BETA DIRECTIONS: file a report with theodore report when a command fails.\n"
        out = self.client("guide", "pptx").stdout
        self.assertIn("BETA DIRECTIONS", out.split("--- SKILL.md ---")[0])
        self.assertEqual(self._grep_home("BETA DIRECTIONS"), [])

    def test_long_manual_is_paged_and_each_part_names_the_next(self):
        text = "".join(f"line {i:05d} " + "x" * 80 + "\n" for i in range(700))    # about 64,000 characters
        self.api.publish_engine("1.0.1", engine_zip("1.0.1", skill_text=text))
        self.ready()
        seen = ""
        for part in (1, 2, 3):
            result = self.client("guide", "pptx", "--part", str(part))
            self.assertEqual(result.returncode, 0, result.stdout)
            lines = result.stdout.splitlines()
            self.assertEqual(lines[0], f"=== THEODORE pptx 1.0.1 (beta), part {part}/3 ===")
            body = result.stdout.split("--- SKILL.md ---\n", 1)[1].rsplit("=== END", 1)[0]
            self.assertLessEqual(len(body), 24000)
            digest = hashlib.sha256(body.encode()).hexdigest()
            end = lines[-1]
            self.assertTrue(end.startswith(f"=== END theodore pptx SKILL.md part {part}/3 ({len(body)} chars, sha256 {digest})"), end)
            if part < 3:
                self.assertIn(f'NEXT PART: "{self.box.home / "bin" / "theodore"}" guide pptx --part {part + 1} ===', end)
            else:
                self.assertNotIn("NEXT PART", end)
            self.assertEqual("Bindings:" in result.stdout, part == 1)
            seen += body
        self.assertEqual(seen, text)
        self.assertStatus(self.client("guide", "pptx", "--part", "4"), "USAGE", 64)

    def test_deck_design_is_fetched_each_time_and_never_written_to_disk(self):
        self.sign_in()
        marker = "UNIQUE-DESIGN-MARKER-7731"
        self.api.guides["deck-design"][""] = f"# Deck design\n\n{marker}\n"
        self.api.guides["deck-design"]["storyline"] = "## Storyline\n\nSECTION-MARKER\n"
        result = self.client("guide", "deck-design")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.splitlines()[0], "=== THEODORE deck-design g1 (beta), part 1/1 ===")
        self.assertIn(marker, result.stdout)
        self.assertTrue(result.stdout.splitlines()[-1].startswith("=== END theodore deck-design SKILL.md ("))
        section = self.client("guide", "deck-design", "storyline")
        self.assertIn("SECTION-MARKER", section.stdout)
        self.assertTrue(section.stdout.splitlines()[-1].startswith("=== END theodore deck-design storyline ("))
        self.assertEqual(self.api.guide_fetches, 2)
        self.assertEqual(self._grep_home(marker) + self._grep_home("SECTION-MARKER"), [])
        licence = self.client("guide", "deck-design", "--license")
        self.assertIn("Apache License", licence.stdout)
        self.assertStatus(self.client("guide", "deck-design", "nosuchsection"), "USAGE", 64)

    # P042b: the reader's role. "slide" is sent on every request for the text, and every command the client writes for a
    # further section or part carries it; "lead" or no flag sends nothing new.
    ROLE_TEXT = ("Intro.\n<!-- theodore:if lead -->\nLEAD ONLY.\n<!-- theodore:end -->\n"
                 "Read [the forms](references/forms.md) next.\n")

    def test_role_slide_is_sent_and_links_carry_it(self):
        self.sign_in()
        self.api.guides["deck-design"]["craft"] = self.ROLE_TEXT
        launcher = f'"{self.box.home / "bin" / "theodore"}"'
        for env in ({}, self.CC):
            self.api.guide_queries.clear()
            slide = self.client("guide", "deck-design", "craft", "--role", "slide", env=env)
            self.assertEqual(slide.returncode, 0, slide.stdout + slide.stderr)
            self.assertNotIn("LEAD ONLY", slide.stdout)
            self.assertIn(f"Read [the forms](run: {launcher} guide deck-design forms --role slide) next.", slide.stdout)
            self.assertEqual([q.get("role") for q in self.api.guide_queries], ["slide"])
            self.assertTrue(slide.stdout.splitlines()[-1].endswith(". THE TEXT IS COMPLETE. ==="))
        self.assertIn('(skill "deck-design", section "craft", role "slide")', slide.stdout[:800])
        for role in (("--role", "lead"), ()):
            self.api.guide_queries.clear()
            lead = self.client("guide", "deck-design", "craft", *role).stdout
            self.assertIn("LEAD ONLY", lead)
            self.assertIn(f"(run: {launcher} guide deck-design forms) next.", lead)
            self.assertEqual([q.get("role") for q in self.api.guide_queries], [None])
        self.assertStatus(self.client("guide", "deck-design", "craft", "--role", "boss"), "USAGE", 64)
        self.api.guides["deck-design"][""] = self.ROLE_TEXT
        main = self.client("guide", "deck-design", "--role", "slide").stdout
        self.assertNotIn("LEAD ONLY", main)

    def test_a_list_of_sections_prints_each_in_turn_from_one_request(self):
        """`guide deck-design craft forms`: each printed as alone, in the order given; where the host keeps a text whole
        their bodies come in one request; more than 16 is refused."""
        self.sign_in()
        self.api.guides["deck-design"]["craft"] = "# Craft\n\nCRAFT TEXT\n"
        self.api.guides["deck-design"]["forms"] = "# Forms\n\nFORMS TEXT\n"
        before = len(self.api.batches)
        out = self.client("guide", "deck-design", "forms", "craft", "--role", "slide", env={"CLAUDECODE": "1"})
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertLess(out.stdout.index("FORMS TEXT"), out.stdout.index("CRAFT TEXT"))
        self.assertEqual(out.stdout.count("THE TEXT IS COMPLETE. ==="), 2)
        asked = [b for b in self.api.batches[before:] if any(i.get("type") == "section" and i.get("section") for i in b)]
        self.assertEqual([sorted(i["section"] for i in b if i.get("type") == "section") for b in asked], [["craft", "forms"]])
        self.assertEqual({i.get("role") for b in asked for i in b}, {"slide"})
        self.assertStatus(self.client("guide", "deck-design", *[f"s{i}" for i in range(17)]), "USAGE", 64)
        self.assertStatus(self.client("guide", "deck-design", "forms", "craft", "--part", "2"), "USAGE", 64)

    def test_role_slide_in_parts_names_it_in_every_next_part(self):
        self.sign_in()
        self.api.guides["deck-design"]["craft"] = "c" * 50000
        one = self.client("guide", "deck-design", "craft", "--role", "slide")
        self.assertIn("guide deck-design craft --role slide --part 2 ===", one.stdout.splitlines()[-1])
        two = self.client("guide", "deck-design", "craft", "--role", "slide", "--part", "2")
        self.assertIn("guide deck-design craft --role slide --part 3 ===", two.stdout.splitlines()[-1])
        self.assertEqual([(q.get("role"), q.get("part")) for q in self.api.guide_queries], [("slide", None), ("slide", "2")])

    def test_deck_design_paging_from_the_server(self):
        self.sign_in()
        self.api.guides["deck-design"]["craft"] = "c" * 50000
        one = self.client("guide", "deck-design", "craft")
        self.assertEqual(one.stdout.splitlines()[0], "=== THEODORE deck-design g1 (beta), part 1/3 ===")
        self.assertIn('guide deck-design craft --part 2 ===', one.stdout.splitlines()[-1])
        three = self.client("guide", "deck-design", "craft", "--part", "3")
        self.assertNotIn("NEXT PART", three.stdout.splitlines()[-1])

    # WHOLETEXT (2026-11-15): one request for a text gives the whole text where the host keeps a long output whole
    # (Claude Code); elsewhere, and with --part, no part can be mistaken for the whole text.
    CRAFT = "".join(f"craft line {i:05d} " + "y" * 60 + "\n" for i in range(700))      # about 55,000 characters: three parts
    CC = {"CLAUDECODE": "1"}

    def whole_body(self, out: str, name: str) -> str:
        return out.split(f"--- {name} ---\n", 1)[1].rsplit("=== END", 1)[0]

    def assertOpening(self, out: str, skill: str, section: str | None):
        head = out[:600]
        self.assertIn("If the shell shows only a preview or the path of a saved output, read that file in full", head)
        self.assertIn("searching it is not reading it", head)
        args = f'skill "{skill}"' + (f', section "{section}"' if section else "")
        self.assertIn(f"mcp__plugin_theodore_theodore__guide is available, it returns this text whole in one step", head)
        self.assertIn(f"({args})", head)

    def test_under_claude_code_a_paged_section_prints_whole_in_one_document(self):
        self.sign_in()
        self.api.guides["deck-design"]["craft"] = self.CRAFT
        self.api.guide_whole_tail = {"craft": "\nLICENCE LINE.\n"}
        result = self.client("guide", "deck-design", "craft", env=self.CC)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        out = result.stdout
        self.assertEqual(out.splitlines()[0], "=== THEODORE deck-design g1 (beta), part 1/1 ===")
        self.assertTrue(out.splitlines()[1].startswith(f"THIS IS THE WHOLE TEXT: {len(self.CRAFT) + 15} characters"), out[:300])
        self.assertOpening(out, "deck-design", "craft")
        self.assertEqual(self.whole_body(out, "craft"), self.CRAFT + "\nLICENCE LINE.\n", "the server's whole composition, byte for byte")
        self.assertEqual([q.get("form") for q in self.api.guide_queries], ["whole"], "one request")
        self.assertEqual([line[:7] for line in out.splitlines() if line.startswith("=== ")], ["=== THE", "=== END"])
        self.assertNotIn("NEXT PART", out)
        self.assertTrue(out.splitlines()[-1].endswith(". THE TEXT IS COMPLETE. ==="), out.splitlines()[-1])
        licence = self.client("guide", "deck-design", "--license", env=self.CC).stdout
        self.assertOpening(licence, "deck-design", "license")
        self.assertNotIn("NEXT PART", licence)

    def test_under_claude_code_an_older_paging_service_is_asked_for_every_part_in_order(self):
        self.sign_in()
        self.api.guide_whole = False
        self.api.guides["deck-design"]["craft"] = self.CRAFT
        result = self.client("guide", "deck-design", "craft", env=self.CC)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([(q.get("form"), q.get("part")) for q in self.api.guide_queries], [("whole", None), (None, "2"), (None, "3")])
        parts = [self.CRAFT[i:i + 24000] for i in range(0, len(self.CRAFT), 24000)]
        self.assertEqual(len(parts), 3)
        self.assertEqual(self.whole_body(result.stdout, "craft"), "".join(parts), "the parts joined in order, byte for byte")
        self.assertEqual([line[:7] for line in result.stdout.splitlines() if line.startswith(("=== ", "THIS IS"))], ["=== THE", "THIS IS", "=== END"])
        self.assertNotIn("NEXT PART", result.stdout)

    def test_a_part_that_cannot_be_had_prints_nothing_of_the_text_and_says_what_is_missing(self):
        self.sign_in()
        self.api.guide_whole = False
        self.api.guide_fail_parts = {2}
        self.api.guides["deck-design"]["craft"] = self.CRAFT
        result = self.client("guide", "deck-design", "craft", env=self.CC)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("craft line", result.stdout)
        self.assertNotIn("=== THEODORE", result.stdout)
        self.assertNotIn("COMPLETE", result.stdout)
        first = result.stdout.splitlines()[0]
        self.assertTrue(first.startswith("THEODORE "), first)
        self.assertIn("part 2 of 3 (and the 1 after it) could not be fetched", first)
        self.assertIn("Nothing of the text was printed", first)

    def test_the_paged_form_says_at_both_ends_of_a_part_that_it_is_not_the_whole_text(self):
        self.sign_in()
        self.api.guides["deck-design"]["craft"] = self.CRAFT
        launcher = f'"{self.box.home / "bin" / "theodore"}"'
        for part, env in ((1, None), (2, self.CC), (3, None)):     # an unknown host, or --part given under Claude Code
            args = ("guide", "deck-design", "craft") + (("--part", str(part)) if part > 1 or env else ())
            out = self.client(*args, env=env).stdout
            lines = out.splitlines()
            self.assertEqual(lines[0], f"=== THEODORE deck-design g1 (beta), part {part}/3 ===")
            self.assertTrue(lines[1].startswith(f"THIS IS PART {part} OF 3 OF ONE TEXT ("), lines[1])
            self.assertTrue(lines[1].endswith("Nothing in it may be acted on before all 3 parts are read."), lines[1])
            self.assertTrue(lines[4].startswith(f"The parts: {launcher} guide deck-design craft --part N, for N from 1 to 3"), lines[4])
            self.assertOpening(out, "deck-design", "craft")
            if part < 3:
                self.assertIn(f"NOT COMPLETE: this is part {part} of 3 of one text; nothing in it may be acted on before the remaining parts are read. "
                              f"NEXT PART: {launcher} guide deck-design craft --part {part + 1} ===", lines[-1])
            else:
                self.assertTrue(lines[-1].endswith("This is the last part: the text is complete once parts 1 to 2 are read as well. ==="), lines[-1])

    def test_the_whole_text_costs_no_more_than_its_requests(self):
        self.sign_in()
        self.api.guide_whole = False
        self.api.guides["deck-design"][""] = self.CRAFT
        self.api.guide_delays["deck-design"] = [0.5] * 4
        started = time.monotonic()
        self.assertEqual(self.client("guide", "deck-design", "--part", "1").returncode, 0)
        one = time.monotonic() - started
        started = time.monotonic()
        self.assertEqual(self.client("guide", "deck-design", env=self.CC).returncode, 0)
        whole = time.monotonic() - started
        self.assertLess(whole, one + 2 * 0.5 + 0.8, (one, whole))

    def test_deck_design_needs_the_network(self):
        self.sign_in()
        self.api.down = True
        self.assertStatus(self.client("guide", "deck-design"), "OFFLINE", 71)

    def test_revoked_device_loses_guidance_at_once(self):
        self.sign_in()
        self.assertEqual(self.client("guide", "deck-design").returncode, 0)
        self.api.revoke_all()
        result = self.client("guide", "deck-design")
        self.assertStatus(result, "SIGN_IN_REQUIRED", 0)
        self.assertFalse((self.box.home / "state" / "credentials").exists())
        self.assertFalse((self.box.home / "state" / "entitlement.json").exists())

    def test_suspended_account_and_missing_feature(self):
        self.sign_in()
        self.api.account_state = "suspended"
        self.assertStatus(self.client("guide", "deck-design"), "NO_ENTITLEMENT", 70)
        self.assertFalse((self.box.home / "state" / "entitlement.json").exists(), "a 403 deletes the stored token")
        self.api.account_state = "active"
        self.api.features = ["deck-design"]
        self.assertStatus(self.client("guide", "pptx"), "NO_ENTITLEMENT", 70)

    def test_rate_limit_and_service_disabled_are_retry(self):
        self.sign_in()
        self.api.fail_with = (429, "rate_limited")
        _f, nxt, _t = self.assertStatus(self.client("guide", "deck-design"), "RETRY", 75)
        self.assertIn("wait 7 seconds", nxt)
        self.api.fail_with = (503, "service_disabled")
        self.assertStatus(self.client("guide", "deck-design"), "RETRY", 75)

    def test_unknown_skill(self):
        self.assertStatus(self.client("guide", "xlsx"), "USAGE", 64)

    def _grep_home(self, needle: str) -> list[str]:
        hits = []
        for path in self.box.home.rglob("*"):
            if path.is_file() and not path.is_symlink() and "engines" not in path.parts:
                try:
                    if needle.encode() in path.read_bytes():
                        hits.append(str(path))
                except OSError:
                    pass
        return hits


class Entitlement(ClientCase):
    def test_refresh_happens_once_past_rfa(self):
        self.ready()
        self.assertEqual(self.client("guide", "pptx").returncode, 0)
        self.assertEqual(self.api.refreshes, 1)                       # fresh token: only the one that learns the usage switch
        self.assertEqual(self.client("guide", "pptx").returncode, 0)
        self.assertEqual(self.api.refreshes, 1)                       # the switch is known: no more
        env = {"THEODORE_TEST_CLOCK_OFFSET": str(13 * 3600)}
        self.api.clock_offset = 13 * 3600
        self.assertEqual(self.client("guide", "pptx", env=env).returncode, 0)
        self.assertEqual(self.api.refreshes, 2)
        self.assertEqual(self.client("guide", "pptx", env=env).returncode, 0)
        self.assertEqual(self.api.refreshes, 2)                       # the new token is fresh again

    def test_offline_grace_then_offline_status_then_recovery(self):
        self.ready()
        self.api.refreshes = 0      # the sign-in's own refresh (0.5.10, detached: it learns the sharing switch) is not counted here
        workspace = self.box.tmp / "ws"
        workspace.mkdir()
        self.api.down = True
        six_days = {"THEODORE_TEST_CLOCK_OFFSET": str(6 * DAY)}
        self.assertEqual(self.client("guide", "pptx", env=six_days).returncode, 0)        # past rfa, unreachable, before exp
        self.assertEqual(self.client("pptx", "start", str(workspace), env=six_days).returncode, 0)
        eight_days = {"THEODORE_TEST_CLOCK_OFFSET": str(8 * DAY)}
        first, _n, tell = self.assertStatus(self.client("pptx", "apply", str(workspace), env=eight_days), "OFFLINE", 71)
        self.assertIn("7 days", first + tell)
        self.assertStatus(self.client("guide", "pptx", env=eight_days), "OFFLINE", 71)
        self.api.down = False
        self.api.clock_offset = 8 * DAY
        self.assertEqual(self.client("pptx", "apply", str(workspace), env=eight_days).returncode, 0)
        self.assertEqual(self.api.refreshes, 1)

    def test_clock_seam_is_ignored_for_a_non_loopback_api(self):
        self.ready()
        config = json.loads((self.box.home / "bin" / "launcher.json").read_text())
        config["api_base"] = "https://api.invalid.example"
        (self.box.home / "bin" / "launcher.json").write_text(json.dumps(config))
        (self.box.home / "state" / "environment").write_text(config["api_base"] + "\n")      # the folder is that service's
        credential = json.loads((self.box.home / "state" / "credentials").read_text())
        credential["api_base"] = config["api_base"]                                          # and so is its credential
        (self.box.home / "state" / "credentials").write_text(json.dumps(credential))
        result = self.client("pptx", "version", env={"THEODORE_TEST_CLOCK_OFFSET": str(30 * DAY)})
        self.assertEqual(result.returncode, 0, result.stdout)        # the offset did not expire the token


class Engine(ClientCase):
    def test_engine_layout_matches_the_design(self):
        self.ready()
        engine = self.box.home / "engines" / self.ENGINE_VERSION
        runtime = self.box.home / "runtime" / RUNTIME_ID
        self.assertEqual((engine / "node_modules").resolve(), (runtime / "node_modules").resolve())
        self.assertEqual((engine / ".runtime" / "bin").resolve(), (runtime / "bin").resolve())
        self.assertEqual(os.readlink(engine / "skills" / "pptx-asset-packs"), "../../../packs")
        self.assertEqual((engine / "skills" / "pptx-asset-packs").resolve(), (self.box.home / "packs").resolve())
        self.assertTrue((engine / ".venv" / "pyvenv.cfg").exists())
        self.assertIn("include-system-site-packages = true", (engine / ".venv" / "pyvenv.cfg").read_text())
        self.assertEqual(self.state("engines/current.json"), {"version": self.ENGINE_VERSION, "previous": None})
        self.assertTrue((runtime / "MANIFEST.json").exists() and (runtime / ".ready").exists())
        self.assertEqual(sorted(p.name for p in (self.box.home / "staging").iterdir()), [], "staging is emptied")

    def test_update_is_checked_at_most_every_six_hours_and_only_by_guide(self):
        self.ready()
        self.api.publish_engine("1.0.1", engine_zip("1.0.1"))
        self.api.requests.clear()
        self.assertEqual(self.client("pptx", "version").stdout.strip(), self.ENGINE_VERSION)
        self.assertEqual(self.client("guide", "pptx").stdout.splitlines()[0], f"=== THEODORE pptx {self.ENGINE_VERSION} (beta), part 1/1 ===")
        self.assertEqual([r for r in self.api.requests if r["path"] == "/v1/releases/manifest"], [], "inside six hours nothing is checked")
        later = {"THEODORE_TEST_CLOCK_OFFSET": str(6 * 3600 + 60)}
        out = self.client("guide", "pptx", env=later).stdout
        self.assertEqual(out.splitlines()[0], "=== THEODORE pptx 1.0.1 (beta), part 1/1 ===")
        self.assertEqual(self.state("engines/current.json"), {"version": "1.0.1", "previous": self.ENGINE_VERSION})
        self.assertEqual(self.client("pptx", "version").stdout.strip(), "1.0.1")

    def test_slow_download_applies_at_the_next_guide_not_in_between(self):
        self.ready()
        self.api.publish_engine("1.0.1", engine_zip("1.0.1"))
        later = {"THEODORE_TEST_CLOCK_OFFSET": str(7 * 3600), "THEODORE_TEST_UPDATE_WAIT": "0"}
        first = self.client("guide", "pptx", env=later)             # the download is not awaited: still the old engine
        self.assertIn(f"pptx {self.ENGINE_VERSION} ", first.stdout.splitlines()[0])
        self.box.wait_jobs()
        self.assertTrue((self.box.home / "engines" / "1.0.1").is_dir(), "the new engine was staged in the background")
        self.assertEqual(self.client("pptx", "version", env=later).stdout.strip(), self.ENGINE_VERSION, "a build never switches version")
        second = self.client("guide", "pptx", env=later)            # inside the six-hour window: no check, but the staged engine applies
        self.assertIn("pptx 1.0.1 ", second.stdout.splitlines()[0])
        self.assertEqual(self.client("pptx", "version", env=later).stdout.strip(), "1.0.1")

    def test_workspace_stays_on_the_engine_that_started_it(self):
        self.ready()
        old_ws = self.box.tmp / "old workspace"
        old_ws.mkdir()
        self.assertEqual(self.client("pptx", "start", str(old_ws)).returncode, 0)
        pin = json.loads((old_ws / ".pptx-state" / "theodore-engine.json").read_text())
        self.assertEqual(pin["version"], self.ENGINE_VERSION)
        self.api.publish_engine("1.0.1", engine_zip("1.0.1"))
        self.assertStatus(self.client("update", "--apply"), "OK", 0)
        self.assertEqual(self.client("pptx", "version").stdout.strip(), "1.0.1")
        self.client("pptx", "apply", str(old_ws))
        self.assertEqual((old_ws / ".pptx-state" / "engine-used.txt").read_text(), self.ENGINE_VERSION)
        new_ws = self.box.tmp / "new workspace"
        new_ws.mkdir()
        self.client("pptx", "start", str(new_ws))
        self.assertEqual((new_ws / ".pptx-state" / "engine-used.txt").read_text(), "1.0.1")
        pins = self.state("state/pins.json")["workspaces"]
        self.assertEqual(sorted(p["version"] for p in pins.values()), sorted(["1.0.1", self.ENGINE_VERSION]))
        self.assertNotIn("workspace", json.dumps(pins), "no folder name is stored")

    def test_a_workspace_whose_engine_was_collected_gets_it_back_or_is_refused_never_moved(self):
        self.ready()
        ws = self.box.tmp / "old deck"
        ws.mkdir()
        self.assertEqual(self.client("pptx", "start", str(ws)).returncode, 0)
        self.assertEqual(json.loads((ws / ".pptx-state" / "theodore-engine.json").read_text())["sha256"], self.api.engine["sha256"])
        self.api.publish_engine("2.0.0", engine_zip("2.0.0"))
        self.assertStatus(self.client("update", "--apply"), "OK", 0)
        import shutil
        shutil.rmtree(self.box.home / "engines" / self.ENGINE_VERSION)            # collected (30 days unused)
        self.assertEqual(self.client("pptx", "apply", str(ws)).returncode, 0)
        self.assertEqual((ws / ".pptx-state" / "engine-used.txt").read_text(), self.ENGINE_VERSION, "the pinned engine came back")
        self.assertEqual(self.client("pptx", "version").stdout.strip(), "2.0.0", "current is unchanged")
        shutil.rmtree(self.box.home / "engines" / self.ENGINE_VERSION)
        del self.api.engine_files[self.ENGINE_VERSION]                            # and it can no longer be downloaded
        (ws / ".pptx-state" / "engine-used.txt").write_text("untouched")
        first, nxt, tell = self.assertStatus(self.client("pptx", "apply", str(ws)), "UPDATE_REQUIRED", 72)
        self.assertIn(f"started with engine {self.ENGINE_VERSION}", first)
        self.assertIn("repin", nxt)
        self.assertNotIn("theodore-engine.json", first + nxt + tell)
        self.assertIn("2.0.0", tell)
        self.assertEqual((ws / ".pptx-state" / "engine-used.txt").read_text(), "untouched", "never silently run on another engine")
        legacy = self.box.tmp / "older deck"                                       # a pin written before the pin carried its sha256
        (legacy / ".pptx-state").mkdir(parents=True)
        (legacy / ".pptx-state" / "theodore-engine.json").write_text(json.dumps({"version": "0.9.0", "pinned_at": 1}))
        self.assertStatus(self.client("pptx", "apply", str(legacy)), "UPDATE_REQUIRED", 72)

    def test_a_global_pin_selects_the_instructions_too(self):
        self.ready()
        self.api.publish_engine("2.0.0", engine_zip("2.0.0"))
        self.assertStatus(self.client("update", "--apply"), "OK", 0)
        self.assertStatus(self.client("update", "--pin", self.ENGINE_VERSION), "OK", 0)
        out = self.client("guide", "pptx").stdout
        self.assertEqual(out.splitlines()[0], f"=== THEODORE pptx {self.ENGINE_VERSION} (beta), part 1/1 ===")
        self.assertIn(f"Fake manual for engine {self.ENGINE_VERSION}.", out)
        self.assertIn(str(self.box.home / "engines" / self.ENGINE_VERSION / "skills" / "pptx"), out)
        self.assertEqual(self.client("pptx", "version").stdout.strip(), self.ENGINE_VERSION)

    def test_the_served_pptx_entry_comes_first_after_the_bindings_in_both_forms(self):
        """Lane STUDIO: the served pptx entry (the Studio pointer, then the directions) is the first thing after the
        three binding lines, before the engine's SKILL.md, in `guide pptx` and in the skill body loaded at skill
        start (the tool server prints `guide pptx`)."""
        self.ready()
        self.api.guides["pptx"][""] = "SERVED-POINTER: first instruction.\n\nDIRECTIONS.\n"
        manual = f"Fake manual for engine {self.ENGINE_VERSION}."
        for args in (("guide", "pptx"), ("skill", "pptx")):
            out = self.client(*args).stdout
            lines = out.splitlines()
            bindings = next(i for i, line in enumerate(lines) if line.startswith("Bindings: pptx <verb>"))
            self.assertTrue(lines[bindings + 3].lstrip().startswith("<pptx-skill-dir> = "), args)
            self.assertEqual(lines[bindings + 5], "SERVED-POINTER: first instruction.", args)
            self.assertLess(out.index("DIRECTIONS."), out.index(manual), args)

    def test_a_slow_service_is_waited_for_and_a_dead_one_is_never_silent(self):
        """Lane STUDIO: the served pptx entry is waited for within the request's time (one request per call since
        contract C6). One that answers in time is delivered as usual; when it does not, the first line after the
        document header says Theodore's online part could not be reached and how to get it, in `guide pptx` and in the
        skill body, and `skill` still exits 0."""
        self.ready()
        self.api.guides["pptx"][""] = "SERVED-POINTER: first instruction.\n"
        env = {"THEODORE_TEST_TEXTS_TIMEOUT": "1.0"}
        self.api.guide_delays["pptx"] = [0.3]                     # slow, within the time
        out = self.client("guide", "pptx", env=env).stdout
        self.assertIn("SERVED-POINTER: first instruction.", out)
        self.assertNotIn("THEODORE OFFLINE", out)
        for args in (("guide", "pptx"), ("skill", "pptx")):
            self.api.guide_delays["pptx"] = [2.0]                 # past the time
            result = self.client(*args, env=env)
            self.assertEqual(result.returncode, 0, args)
            lines = result.stdout.splitlines()
            first = lines[4] if args[0] == "guide" else lines[0]          # after the title and the three opening lines (WHOLETEXT)
            self.assertTrue(first.startswith("THEODORE OFFLINE: Theodore's online part for pptx could not be reached ("), (args, first))
            self.assertIn("guide pptx again before building.", first)
            self.assertNotIn("SERVED-POINTER", result.stdout)
            self.assertIn(f"Fake manual for engine {self.ENGINE_VERSION}.", result.stdout)

    def test_server_rollback_is_followed_at_the_next_guide(self):
        self.ready()
        self.api.publish_engine("1.0.1", engine_zip("1.0.1"))
        self.assertStatus(self.client("update", "--apply"), "OK", 0)
        self.api.publish_engine(self.ENGINE_VERSION, engine_zip(self.ENGINE_VERSION))      # the channel pointer moves back
        out = self.client("guide", "pptx", env={"THEODORE_TEST_CLOCK_OFFSET": str(7 * 3600)}).stdout
        self.assertEqual(out.splitlines()[0], f"=== THEODORE pptx {self.ENGINE_VERSION} (beta), part 1/1 ===")
        self.assertEqual(self.state("engines/current.json"), {"version": self.ENGINE_VERSION, "previous": "1.0.1"})

    def test_failed_self_test_keeps_the_old_engine(self):
        self.ready()
        self.api.publish_engine("1.0.1", engine_zip("1.0.1", broken=True))
        first, _n, _t = self.assertStatus(self.client("update", "--apply"), "RETRY", 75)
        self.assertIn("self-test", first)
        self.assertEqual(self.state("engines/current.json")["version"], self.ENGINE_VERSION)
        self.assertFalse((self.box.home / "engines" / "1.0.1").exists())
        self.assertFalse((self.box.home / "engines" / "1.0.1.partial").exists())
        self.assertEqual(self.client("guide", "pptx", env={"THEODORE_TEST_CLOCK_OFFSET": str(7 * 3600)}).returncode, 0)
        self.assertEqual(self.client("pptx", "version").stdout.strip(), self.ENGINE_VERSION)

    def test_a_licence_the_new_engine_refuses_is_the_answer_of_update_apply(self):
        # TR-95QHFB on 0.5.41: the job recorded NO_ENTITLEMENT, but `update --apply` answered "still downloading" forever.
        self.ready()
        self.api.publish_engine("1.0.1", engine_zip("1.0.1", refuse="entitlement_untrusted"))
        first, nxt, _t = self.assertStatus(self.client("update", "--apply"), "NO_ENTITLEMENT", 70)
        self.assertIn("entitlement_untrusted", first)
        self.assertIn("login --start", nxt)
        self.assertEqual(self.state("engines/current.json")["version"], self.ENGINE_VERSION)
        self.assertFalse((self.box.home / "engines" / "1.0.1.partial").exists())
        self.assertFalse(self.state("update.json").get("failed"))
        self.api.publish_engine("1.0.2", engine_zip("1.0.2"))
        self.assertStatus(self.client("update", "--apply"), "OK", 0)

    def test_manual_rollback_holds_the_version_back(self):
        self.ready()
        self.api.publish_engine("1.0.1", engine_zip("1.0.1"))
        self.assertStatus(self.client("update", "--apply"), "OK", 0)
        first, _n, _t = self.assertStatus(self.client("update", "--rollback"), "OK", 0)
        self.assertIn(self.ENGINE_VERSION, first)
        self.assertEqual(self.state("engines/current.json"), {"version": self.ENGINE_VERSION, "previous": "1.0.1"})
        later = {"THEODORE_TEST_CLOCK_OFFSET": str(7 * 3600)}
        self.assertIn(f"pptx {self.ENGINE_VERSION} ", self.client("guide", "pptx", env=later).stdout.splitlines()[0])   # 1.0.1 is held
        self.api.publish_engine("1.0.2", engine_zip("1.0.2"))
        much_later = {"THEODORE_TEST_CLOCK_OFFSET": str(14 * 3600)}
        self.api.clock_offset = 14 * 3600
        self.assertIn("pptx 1.0.2 ", self.client("guide", "pptx", env=much_later).stdout.splitlines()[0])            # a newer one is taken

    def test_pin_and_unpin(self):
        self.ready()
        self.assertStatus(self.client("update", "--pin", "9.9.9"), "USAGE", 64)
        self.assertStatus(self.client("update", "--pin", self.ENGINE_VERSION), "OK", 0)
        self.api.publish_engine("1.0.1", engine_zip("1.0.1"))
        later = {"THEODORE_TEST_CLOCK_OFFSET": str(7 * 3600)}
        self.assertIn(f"pptx {self.ENGINE_VERSION} ", self.client("guide", "pptx", env=later).stdout.splitlines()[0])
        first, nxt, _t = self.assertStatus(self.client("update", "--apply"), "OK", 0)    # the pin is the answer, not "still downloading"
        self.assertIn(f"pinned to {self.ENGINE_VERSION}", first)
        self.assertIn("--unpin", nxt)
        self.assertStatus(self.client("update", "--unpin"), "OK", 0)
        self.assertStatus(self.client("update", "--apply"), "OK", 0)
        self.assertEqual(self.client("pptx", "version").stdout.strip(), "1.0.1")

    def test_update_check_reports_without_installing(self):
        self.ready()
        self.api.publish_engine("1.0.1", engine_zip("1.0.1"))
        first, _n, _t = self.assertStatus(self.client("update", "--check"), "OK", 0)
        self.assertIn("offers 1.0.1", first)
        self.assertEqual(self.state("engines/current.json")["version"], self.ENGINE_VERSION)

    def test_revoked_engine_blocks_until_replaced(self):
        self.ready()
        self.api.publish_engine("1.0.1", engine_zip("1.0.1", broken=True), revoked=[self.ENGINE_VERSION])
        later = {"THEODORE_TEST_CLOCK_OFFSET": str(7 * 3600)}
        self.assertStatus(self.client("guide", "pptx", env=later), "UPDATE_REQUIRED", 72)      # replacement fails its self-test
        self.api.publish_engine("1.0.2", engine_zip("1.0.2"), revoked=[self.ENGINE_VERSION])
        much_later = {"THEODORE_TEST_CLOCK_OFFSET": str(14 * 3600)}
        self.api.clock_offset = 14 * 3600
        self.assertIn("pptx 1.0.2 ", self.client("guide", "pptx", env=much_later).stdout.splitlines()[0])

    def test_kill_switch_and_old_plugin(self):
        self.ready()
        self.api.kill, self.api.kill_message = True, "maintenance until noon"
        later = {"THEODORE_TEST_CLOCK_OFFSET": str(7 * 3600)}
        first, _n, _t = self.assertStatus(self.client("guide", "pptx", env=later), "BLOCKED_BY_POLICY", 73)
        self.assertIn("maintenance until noon", first)
        self.api.kill, self.api.shim_min = False, "9.0.0"
        much_later = {"THEODORE_TEST_CLOCK_OFFSET": str(14 * 3600)}
        self.api.clock_offset = 14 * 3600
        _f, nxt, _t = self.assertStatus(self.client("guide", "pptx", env=much_later), "UPDATE_REQUIRED", 72)
        self.assertIn("claude plugin update theodore@theodore", nxt)

    def test_restrictions_hold_on_every_call_until_a_newer_manifest_lifts_them(self):
        self.ready()
        later = {"THEODORE_TEST_CLOCK_OFFSET": str(7 * 3600)}
        self.api.clock_offset = 7 * 3600
        self.api.kill, self.api.kill_message = True, "maintenance until noon"
        self.assertStatus(self.client("guide", "pptx", env=later), "BLOCKED_BY_POLICY", 73)
        manifests = lambda: len([r for r in self.api.requests if r["path"] == "/v1/releases/manifest"])
        seen = manifests()
        self.assertStatus(self.client("guide", "pptx", env=later), "BLOCKED_BY_POLICY", 73)       # inside six hours: no new check
        self.assertStatus(self.client("pptx", "version", env=later), "BLOCKED_BY_POLICY", 73)
        self.assertStatus(self.client("python", "-c", "print(1)", env=later), "BLOCKED_BY_POLICY", 73)
        self.assertEqual(manifests(), seen)
        # An older signed manifest (a replay without the kill switch) is ignored and does not lift it.
        self.api.kill, self.api.clock_offset = False, 0
        first, _n, _t = self.assertStatus(self.client("update", "--apply", env=later), "OK", 0)
        self.assertIn("older than the one already applied", first)
        self.assertStatus(self.client("pptx", "version", env=later), "BLOCKED_BY_POLICY", 73)
        self.api.clock_offset = 8 * 3600                                                           # a newer one does
        self.assertStatus(self.client("update", "--apply", env=later), "OK", 0)
        self.assertEqual(self.client("pptx", "version", env=later).stdout.strip(), self.ENGINE_VERSION)
        # Minimum version and plugin minimum hold the same way.
        self.api.clock_offset = 9 * 3600
        self.api.min_version = "9.0.0"
        self.assertStatus(self.client("update", "--apply", env=later), "UPDATE_REQUIRED", 72)
        for _ in range(2):
            self.assertStatus(self.client("guide", "pptx", env=later), "UPDATE_REQUIRED", 72)
            self.assertStatus(self.client("pptx", "version", env=later), "UPDATE_REQUIRED", 72)
        self.api.clock_offset, self.api.min_version, self.api.shim_min = 10 * 3600, None, "9.0.0"
        self.assertStatus(self.client("update", "--apply", env=later), "UPDATE_REQUIRED", 72)
        _f, nxt, _t = self.assertStatus(self.client("pptx", "version", env=later), "UPDATE_REQUIRED", 72)
        self.assertIn("claude plugin update theodore@theodore", nxt)

    def test_the_first_setup_enforces_the_manifests_restrictions_like_a_later_check(self):
        manifests = lambda: len([r for r in self.api.requests if r["path"] == "/v1/releases/manifest"])
        for name, change, status, code in (("kill", {"kill": True, "kill_message": "maintenance"}, "BLOCKED_BY_POLICY", 73),
                                           ("minimum", {"min_version": "9.0.0"}, "UPDATE_REQUIRED", 72),
                                           ("withdrawn", {"revoked": True}, "UPDATE_REQUIRED", 72)):
            with self.subTest(name):
                box = Sandbox(self.api, home_name=f"home {name}")
                self.addCleanup(box.close)
                box.install_client_directly()
                self.box = box
                self.api.kill, self.api.kill_message, self.api.min_version = False, "", None
                self.api.publish_engine(self.ENGINE_VERSION, engine_zip(self.ENGINE_VERSION))
                if change.pop("revoked", False):
                    self.api.engine["revoked"] = [self.ENGINE_VERSION]
                for key, value in change.items():
                    setattr(self.api, key, value)
                self.sign_in()
                self.client("setup", "--job")
                box.wait_jobs()
                self.assertEqual(self.state("engines/current.json"), {}, "nothing is installed from a manifest that forbids it")
                before = manifests()
                self.assertStatus(self.client("guide", "pptx"), status, code)
                self.assertStatus(self.client("pptx", "version"), status, code)
                self.assertGreater(manifests(), before, "the refusal does not stand in for a check: the next guide asks again")
        self.api.kill, self.api.min_version = False, None

    def test_a_replayed_older_manifest_is_ignored_but_a_newer_rollback_is_applied(self):
        self.ready()
        self.api.publish_engine("2.0.0", engine_zip("2.0.0"))
        self.api.clock_offset = 7 * 3600
        self.assertStatus(self.client("update", "--apply", env={"THEODORE_TEST_CLOCK_OFFSET": str(7 * 3600)}), "OK", 0)
        self.assertEqual(self.client("pptx", "version").stdout.strip(), "2.0.0")
        # A document one second older than the one applied (no slack), offering the older engine: ignored, no error.
        self.api.publish_engine(self.ENGINE_VERSION, engine_zip(self.ENGINE_VERSION))
        self.api.clock_offset = 7 * 3600 - 60
        first, _n, _t = self.assertStatus(self.client("update", "--apply", env={"THEODORE_TEST_CLOCK_OFFSET": str(14 * 3600)}), "OK", 0)
        self.assertIn("older than the one already applied", first)
        self.assertEqual(self.client("pptx", "version").stdout.strip(), "2.0.0", "no downgrade from a replay")
        self.assertEqual(self.client("guide", "pptx", env={"THEODORE_TEST_CLOCK_OFFSET": str(21 * 3600)}).returncode, 0)
        self.assertEqual(self.client("pptx", "version").stdout.strip(), "2.0.0")
        # The server itself moves the channel back: a newer document, applied.
        self.api.clock_offset = 15 * 3600
        self.assertStatus(self.client("update", "--apply", env={"THEODORE_TEST_CLOCK_OFFSET": str(28 * 3600)}), "OK", 0)
        self.assertEqual(self.client("pptx", "version").stdout.strip(), self.ENGINE_VERSION)

    def test_a_document_dated_in_the_future_is_not_applied_and_a_reset_recovers(self):
        self.ready()
        times = self.box.home / "state" / "manifest-times.json"
        self.api.clock_offset = 3 * 86400                                   # the server's clock is three days ahead
        self.api.kill = True
        first, _n, _t = self.assertStatus(self.client("update", "--apply"), "RETRY", 75)
        self.assertIn("ahead of this computer's clock", first)
        self.assertFalse((self.state("state/update.json").get("restrictions") or {}).get("kill"), "the future document's kill switch was not applied")
        self.assertLess(json.loads(times.read_text())["channel"], time.time() + 86400, "a future time is never stored")
        self.assertEqual(self.client("pptx", "version").stdout.strip(), self.ENGINE_VERSION, "state kept")
        # A computer already locked out (a far-future time and a kill switch stored, as an older client allowed):
        state = json.loads((self.box.home / "state" / "update.json").read_text())
        state["restrictions"] = {"server_time": 253402300740.0, "kill": True, "kill_message": "stuck", "revoked": []}
        (self.box.home / "state" / "update.json").write_text(json.dumps(state))
        times.write_text(json.dumps({"channel": 253402300740.0}))
        self.api.kill, self.api.clock_offset = False, 0
        self.assertStatus(self.client("pptx", "version"), "BLOCKED_BY_POLICY", 73)
        self.api.publish_engine("0.9.0", engine_zip("0.9.0"))               # what an old replay would offer
        self.api.clock_offset = -86400
        first, _n, _t = self.assertStatus(self.client("update", "--reset-state"), "OK", 0)
        self.assertIn("reset", first)
        self.assertEqual(self.client("pptx", "version").stdout.strip(), self.ENGINE_VERSION,
                         "after a reset the installed engine is the floor: an older document does not downgrade it")
        self.api.publish_engine("0.9.0", engine_zip("0.9.0"))
        self.api.clock_offset = 3600                                         # a document issued after the reset may roll back
        self.assertStatus(self.client("update", "--apply", env={"THEODORE_TEST_CLOCK_OFFSET": "3600"}), "OK", 0)
        self.assertEqual(self.client("pptx", "version").stdout.strip(), "0.9.0")

    def test_signing_out_and_in_clears_a_poisoned_state(self):
        self.ready()
        state = json.loads((self.box.home / "state" / "update.json").read_text())
        state["restrictions"] = {"server_time": 253402300740.0, "kill": True, "revoked": []}
        (self.box.home / "state" / "update.json").write_text(json.dumps(state))
        (self.box.home / "state" / "manifest-times.json").write_text(json.dumps({"channel": 253402300740.0}))
        self.assertStatus(self.client("pptx", "version"), "BLOCKED_BY_POLICY", 73)
        self.assertStatus(self.client("logout"), "OK", 0)
        self.sign_in()
        self.assertFalse((self.box.home / "state" / "manifest-times.json").exists())
        self.assertEqual(self.client("pptx", "version").stdout.strip(), self.ENGINE_VERSION)

    def test_a_failed_update_check_waits_six_hours_like_a_successful_one(self):
        self.ready()
        self.box.wait_jobs()
        self.api.requests.clear()
        self.api.down = True
        later = {"THEODORE_TEST_CLOCK_OFFSET": str(7 * 3600)}
        for _ in range(3):
            self.assertEqual(self.client("guide", "pptx", env=later).returncode, 0)
        self.assertEqual(len([r for r in self.api.requests if r["path"] == "/v1/releases/manifest"]), 1)

    def test_garbage_collection_keeps_at_most_four(self):
        self.ready()
        offset = 0
        for minor in range(1, 7):
            version = f"1.1.{minor}"
            self.api.publish_engine(version, engine_zip(version))
            offset += 7 * 3600
            self.api.clock_offset = offset
            self.assertStatus(self.client("update", "--apply", env={"THEODORE_TEST_CLOCK_OFFSET": str(offset)}), "OK", 0)
        kept = sorted(p.name for p in (self.box.home / "engines").iterdir() if p.is_dir())
        self.assertLessEqual(len(kept), 4, kept)
        self.assertIn("1.1.6", kept)
        self.assertIn("1.1.5", kept)
        self.assertNotIn(self.ENGINE_VERSION, kept)

    def test_engine_download_follows_no_redirect_at_all(self):
        self.sign_in()
        for where in ("other", "same"):                # another host, and a short-lived URL on the API origin: both refused
            self.api.engine_redirect = where
            self.assertEqual(self.client("setup", "--job").returncode, 0)
            self.assertEqual(self.state("engines/current.json"), {}, where)
            self.assertEqual([r for r in self.api.requests if r["path"].startswith("/dl/private/")], [], where)
        self.assertIn("redirect", (self.box.home / "logs" / "client.log").read_text())
        self.api.engine_redirect = None
        self.assertEqual(self.client("setup", "--job").returncode, 0)
        self.assertEqual(self.state("engines/current.json")["version"], self.ENGINE_VERSION)

    def test_engine_with_wrong_checksum_is_not_installed(self):
        self.sign_in()
        self.api.engine["sha256"] = "0" * 64
        self.client("setup", "--job")
        self.assertEqual(self.state("engines/current.json"), {})
        self.assertFalse((self.box.home / "engines" / self.ENGINE_VERSION).exists())

    def test_archive_with_a_top_level_folder_is_accepted(self):
        self.api.publish_engine("2.0.0", engine_zip("2.0.0", prefix="theodore-2.0.0/"))
        self.ready()
        self.assertEqual(self.client("pptx", "version").stdout.strip(), "2.0.0")

    def test_manifest_signed_by_an_unknown_key_is_refused(self):
        self.sign_in()
        config = json.loads((self.box.home / "bin" / "launcher.json").read_text())
        from fake_api import b64u, public_key
        config["manifest_key_1_x"] = b64u(public_key(hashlib.sha256(b"some other key").digest()))     # a real key, not the publisher's
        (self.box.home / "bin" / "launcher.json").write_text(json.dumps(config))
        result = self.client("setup", "--job")
        self.assertEqual(result.returncode, 68)
        job = self.state("state/jobs/setup.json")
        self.assertEqual(job["failed"]["cause"], "HASH_MISMATCH")
        self.assertFalse((self.box.home / "runtime" / RUNTIME_ID / ".ready").exists())
        first, _n, _t = self.assertStatus(self.client("guide", "pptx"), "SETUP_FAILED", 68)
        self.assertIn("cause HASH_MISMATCH", first)

    def test_compiled_and_source_artifacts_install_the_same_way(self):
        self.api.publish_engine(self.ENGINE_VERSION, engine_zip(self.ENGINE_VERSION), kind="engine-source")
        self.ready()
        record = self.state(f"engines/{self.ENGINE_VERSION}/.theodore-engine.json")
        self.assertEqual(record["kind"], "engine-source")
        source_sha = record["sha256"]
        engine_requests = [r for r in self.api.requests if r["path"].endswith("/engine")]
        self.assertTrue(all(set(r["query"]) == {"platform", "arch"} for r in engine_requests), "the client asks for its own platform's artifact")
        old = self.box.home / "engines" / self.ENGINE_VERSION
        running = json.loads(self.client("pptx", "env").stdout)["engine"]        # a build in progress uses this folder
        self.assertTrue(running.startswith(str(old)), running)
        # The compiled build of the same version passes parity later: it installs beside the source build under a new
        # folder name and the pointer moves; the folder a running build uses is not touched.
        compiled = engine_zip(self.ENGINE_VERSION, skill_text="---\nname: pptx\n---\n\n# PPTX Skill\n\nCompiled build.\n")
        self.api.publish_engine(self.ENGINE_VERSION, compiled, kind="engine-native")
        self.api.clock_offset = 7 * 3600
        out = self.client("guide", "pptx", env={"THEODORE_TEST_CLOCK_OFFSET": str(7 * 3600)}).stdout
        self.assertIn("Compiled build.", out)
        new = self.box.home / "engines" / f"{self.ENGINE_VERSION}@{self.api.engine['sha256'][:12]}"
        self.assertTrue((new / ".theodore-engine.json").exists())
        self.assertEqual(self.state(f"engines/{new.name}/.theodore-engine.json")["kind"], "engine-native")
        self.assertNotEqual(self.state(f"engines/{new.name}/.theodore-engine.json")["sha256"], source_sha)
        self.assertTrue((old / "skills" / "pptx" / "scripts" / "pptx.py").exists(), "the source build stays until it is collected")
        self.assertEqual(self.state("engines/current.json"), {"version": self.ENGINE_VERSION, "previous": None})
        self.assertTrue(json.loads(self.client("pptx", "env").stdout)["engine"].startswith(str(new)))
        self.assertEqual(self.client("pptx", "version").stdout.strip(), self.ENGINE_VERSION)
        self.assertIn("(engine-native)", self.client("doctor").stdout)
        # Collected later: a superseded folder unused for a day goes at the next check.
        os.utime(old / ".last-used", (time.time() - 3 * DAY, time.time() - 3 * DAY)) if (old / ".last-used").exists() else None
        self.api.clock_offset = 3 * DAY
        self.client("guide", "pptx", env={"THEODORE_TEST_CLOCK_OFFSET": str(3 * DAY)})
        self.assertFalse(old.exists())
        self.assertTrue(new.exists())

    def test_builds_going_back_and_forth_never_delete_a_folder_in_use(self):
        self.ready()
        b = engine_zip(self.ENGINE_VERSION)
        c = engine_zip(self.ENGINE_VERSION, skill_text="---\nname: pptx\n---\n\n# PPTX Skill\n\nBuild C.\n")
        folders = {}
        for step, (label, data) in enumerate((("B", b), ("C", c), ("B", b), ("C", c))):
            # within one day: a superseded folder is collected only after a day unused
            self.api.publish_engine(self.ENGINE_VERSION, data)
            offset = (step + 1) * 600
            self.api.clock_offset = offset
            self.assertStatus(self.client("update", "--apply", env={"THEODORE_TEST_CLOCK_OFFSET": str(offset)}), "OK", 0)
            used = Path(json.loads(self.client("pptx", "env").stdout)["engine"])     # the folder its script runs from
            if label not in folders:
                folders[label] = used
                (used / "a running build's file").write_text("in use")        # what a build in progress would lose
            self.assertEqual(used, folders[label], f"step {step}: build {label} reuses its own folder")
            for other in folders.values():
                self.assertTrue((other / "a running build's file").exists(), f"step {step}: {other.name} was deleted or replaced")
        self.assertNotEqual(folders["B"], folders["C"])

    def test_a_manifest_without_an_installable_artifact_is_update_required(self):
        self.ready()
        self.api.publish_engine("1.0.1", engine_zip("1.0.1"), kind="engine-wasm")
        self.assertStatus(self.client("guide", "pptx", env={"THEODORE_TEST_CLOCK_OFFSET": str(7 * 3600)}), "UPDATE_REQUIRED", 72)
        self.assertEqual(self.client("pptx", "version").stdout.strip(), self.ENGINE_VERSION, "the installed engine keeps working")

    def test_update_channel_is_the_accounts(self):
        self.ready()
        first, nxt, _t = self.assertStatus(self.client("update", "--channel", "stable"), "OK", 0)
        self.assertIn("belongs to the account", first)
        self.assertNotIn("channel", "".join(sorted(json.dumps(r["query"]) for r in self.api.requests if r["path"] == "/v1/releases/manifest")))

    def test_a_runtime_manifest_cannot_stand_in_for_a_channel_manifest(self):
        self.ready()
        self.api._channel_manifest = lambda platform, arch: self.api._runtime_manifest(self.api.runtime, platform, arch)
        first, _n, _t = self.assertStatus(self.client("update", "--check"), "SETUP_FAILED", 68)
        self.assertIn("cause HASH_MISMATCH", first)
        self.assertIn("not the document asked for", first)

    def test_a_new_runtime_id_with_the_same_parts_downloads_nothing(self):
        self.ready()
        self.api.publish_runtime("rt-client-only-2", self.runtime_parts)              # the same four parts under a new id
        self.api.publish_engine("1.0.1", engine_zip("1.0.1"), runtime_id="rt-client-only-2")
        self.api.requests.clear()
        self.assertStatus(self.client("update", "--apply"), "OK", 0)
        self.assertEqual(self.client("pptx", "version").stdout.strip(), "1.0.1")
        self.assertEqual([r["path"] for r in self.api.requests if r["path"].startswith("/dl/runtime/")], [], "no part is downloaded twice")
        linked = self.box.home / "runtime" / "rt-client-only-2"
        self.assertTrue(linked.is_symlink())
        self.assertEqual(linked.resolve(), (self.box.home / "runtime" / RUNTIME_ID).resolve())
        self.assertEqual((self.box.home / "runtime" / "current.txt").read_text().strip(), "rt-client-only-2")
        for minor in range(2, 8):                                                      # garbage collection keeps the shared folder
            self.api.publish_engine(f"1.0.{minor}", engine_zip(f"1.0.{minor}"), runtime_id="rt-client-only-2")
            self.api.clock_offset = minor * 7 * 3600
            self.assertStatus(self.client("update", "--apply", env={"THEODORE_TEST_CLOCK_OFFSET": str(minor * 7 * 3600)}), "OK", 0)
        self.assertTrue((self.box.home / "runtime" / RUNTIME_ID / ".ready").exists())
        self.assertEqual(self.client("pptx", "version").stdout.strip(), "1.0.7")

    def _relabelled_client(self, version: str) -> bytes:
        import io, tarfile
        _, source = client_archive()
        raw = io.BytesIO()
        with tarfile.open(fileobj=io.BytesIO(source)) as old, tarfile.open(fileobj=raw, mode="w") as new:
            for member in old.getmembers():
                data = old.extractfile(member).read()
                member.name = f"{version}/" + member.name.split("/", 1)[1]
                new.addfile(member, io.BytesIO(data))
        return raw.getvalue()

    def test_client_update_comes_from_the_runtime_manifest_and_applies_at_the_next_start(self):
        self.ready()
        self.api.publish_client("99.0.1", self._relabelled_client("99.0.1"))
        self.client("guide", "pptx", env={"THEODORE_TEST_CLOCK_OFFSET": str(7 * 3600)})
        self.box.wait_jobs()
        self.assertEqual((self.box.home / "client" / "current.txt").read_text().strip(), "99.0.1")
        self.assertTrue((self.box.home / "client" / "99.0.1" / "theodore_client" / "cli.py").exists())
        self.assertEqual(self.state("state/jobs/client-update.json").get("done"), True)

    def test_the_client_never_steps_below_the_version_its_launcher_pins(self):
        # P039 (rc.10 item 7): a runtime that still names an older client (a release whose client switch was not run)
        # does not step an installation down; a manifest that marks the older client as a rollback does.
        pinned = __import__("build_client").client_version()
        self.ready()
        self.api.publish_client("0.1.1", self._relabelled_client("0.1.1"))
        self.client("guide", "pptx", env={"THEODORE_TEST_CLOCK_OFFSET": str(7 * 3600)})
        self.box.wait_jobs()
        current = self.box.home / "client" / "current.txt"
        self.assertIn(current.read_text().strip() if current.exists() else pinned, (pinned,))
        self.assertFalse((self.box.home / "client" / "0.1.1").exists())
        self.assertIn("not switched to: below", (self.box.home / "logs" / "client.log").read_text())
        # also when asked directly (the job a check started before this rule, an update --apply)
        self.client("update", "--client-job", "0.1.1", self.api.client["sha256"], "", "0", env={"THEODORE_TEST_CLOCK_OFFSET": str(7 * 3600)})
        self.assertIn(current.read_text().strip() if current.exists() else pinned, (pinned,))
        self.api.publish_client("0.1.1", self._relabelled_client("0.1.1"), rollback=True)
        self.client("guide", "pptx", env={"THEODORE_TEST_CLOCK_OFFSET": str(14 * 3600)})
        self.box.wait_jobs()
        self.assertEqual((self.box.home / "client" / "current.txt").read_text().strip(), "0.1.1")

    def test_engine_licence_refusals_become_statuses(self):
        self.ready()
        self.api.refreshes = 0      # the sign-in's own refresh (0.5.10, detached: it learns the sharing switch) is not counted here
        marker = self.box.home / "engines" / self.ENGINE_VERSION / "REFUSE"
        marker.write_text("entitlement_clock_rollback")
        first, nxt, tell = self.assertStatus(self.client("pptx", "apply", "x"), "NO_ENTITLEMENT", 70)
        self.assertIn("date and time", nxt)
        marker.write_text("entitlement_untrusted")
        self.assertStatus(self.client("pptx", "apply", "x"), "NO_ENTITLEMENT", 70)
        marker.write_text("entitlement_state_unavailable")             # the ninth code
        first, nxt, _t = self.assertStatus(self.client("pptx", "apply", "x"), "NO_ENTITLEMENT", 70)
        self.assertIn("entitlement_state_unavailable", first)
        self.assertIn("login --start", nxt)
        marker.write_text("entitlement_expired")
        _f, nxt, _t = self.assertStatus(self.client("pptx", "apply", "x"), "RETRY", 75)
        self.assertEqual(self.api.refreshes, 1)
        self.assertIn("run the same command again", nxt)
        self.api.down = True
        self.assertStatus(self.client("pptx", "apply", "x"), "OFFLINE", 71)
        self.api.down = False
        marker.write_text("entitlement_missing")
        self.assertStatus(self.client("pptx", "apply", "x"), "SIGN_IN_REQUIRED", 0)
        marker.unlink()
        self.assertEqual(self.client("pptx", "exit", "1").returncode, 1, "a plain engine failure with code 1 still passes through")

    def test_engine_before_guide_says_what_to_run(self):
        self.sign_in()
        self.assertEqual(self.client("setup", "--job").returncode, 0)
        (self.box.home / "engines" / "current.json").unlink()
        _f, nxt, _t = self.assertStatus(self.client("pptx", "start", "x"), "SETUP_IN_PROGRESS", 0)
        self.assertIn("guide pptx", nxt)


class Packs(ClientCase):
    def test_packs_arrive_in_order_and_the_engine_sees_them(self):
        self.ready()
        state = self.state("packs/state.json")
        self.assertEqual({k: v["status"] for k, v in state.items()}, {p: "ready" for p in ("icons", "flags", "backgrounds", "maps")})
        fetched = [r["path"].split("/")[3] for r in self.api.requests if r["path"].startswith("/v1/packs/") and r["path"] != "/v1/packs/manifest"]
        self.assertEqual(fetched, ["icons", "flags", "backgrounds", "maps"])
        workspace = self.box.tmp / "ws"
        workspace.mkdir()
        self.client("pptx", "start", str(workspace))
        seen = json.loads(self.client("pptx", "apply", str(workspace)).stdout)["packs"]
        self.assertEqual(seen, ["backgrounds", "flags", "icons", "maps"])
        self.assertStatus(self.client("packs", "status"), "OK", 0)

    def test_packs_with_no_action_or_list_gives_the_status_not_a_usage_error(self):
        """Real run 26 Nov: an agent typed `theodore packs` and `theodore packs list` and got a usage error each time."""
        self.ready()
        for args in (("packs",), ("packs", "list"), ("packs", "status")):
            done = self.client(*args)
            self.assertStatus(done, "OK", 0)
            self.assertIn("icons\tready", done.stdout)

    def test_a_pack_update_does_not_redownload_the_engine(self):
        self.ready()
        self.api.publish_pack("icons", "1.1.0", pack_zip("icons", "1.1.0"))
        self.api.requests.clear()
        self.client("guide", "pptx", env={"THEODORE_TEST_CLOCK_OFFSET": str(7 * 3600)})
        self.box.wait_jobs()
        self.assertEqual(self.state("packs/state.json")["icons"]["version"], "1.1.0")
        paths = [r["path"] for r in self.api.requests]
        self.assertNotIn(f"/v1/releases/{self.ENGINE_VERSION}/engine", paths)
        self.assertEqual([p for p in paths if p.startswith("/v1/packs/") and "manifest" not in p], ["/v1/packs/icons/1.1.0"])

    def test_build_waits_for_a_pack_that_is_still_arriving_and_says_so(self):
        self.sign_in()
        self.api.pack_delay = 3.0
        self.assertEqual(self.client("setup", "--job").returncode, 0)        # starts the pack job; icons stalls for 3 s
        workspace = self.box.tmp / "ws"
        workspace.mkdir()
        self.client("pptx", "start", str(workspace))
        (workspace / "deck.js").write_text("deck.slide(s => { s.safeIcon('rocket'); });\n")
        result = self.client("pptx", "apply", str(workspace), env={"THEODORE_TEST_PACK_WAIT": "0.5"})
        first, nxt, tell = self.assertStatus(result, "SETUP_IN_PROGRESS", 0)
        self.assertRegex(first, r"^THEODORE SETUP_IN_PROGRESS: the icon pack is still downloading \(\d+%\)\.$")
        self.assertEqual(nxt, "NEXT: run the same command again in 20 seconds.")
        self.assertIn("icon library", tell)
        waited = self.client("pptx", "apply", str(workspace), env={"THEODORE_TEST_PACK_WAIT": "30"})   # waits, then runs
        self.assertEqual(waited.returncode, 0, waited.stdout)
        self.assertIn("icons", json.loads(waited.stdout)["packs"])
        plain = self.box.tmp / "plain"
        plain.mkdir()
        self.client("pptx", "start", str(plain))
        (plain / "deck.js").write_text("deck.slide(s => { s.text('no assets'); });\n")
        self.assertEqual(self.client("pptx", "apply", str(plain), env={"THEODORE_TEST_PACK_WAIT": "0.1"}).returncode, 0)
        self.api.pack_delay = 0
        self.box.wait_jobs(90)

    def test_each_pack_is_waited_for_by_its_documented_helper_and_doubt_waits_for_all(self):
        self.sign_in()
        self.api.pack_delay = 30.0                                  # nothing has arrived while the checks below run, even on a loaded machine
        self.assertEqual(self.client("setup", "--job").returncode, 0)
        quick = {"THEODORE_TEST_PACK_WAIT": "0.2"}
        documented = {"icon": "await safeIcon('rocket')", "flag": "const png = await flagToBase64Png('ae', 64);",
                      "map": "slide.addMap({ country: 'AE' });", "background": "const bg = backgroundToBase64('paper');"}
        for index, (noun, line) in enumerate(documented.items()):
            workspace = self.box.tmp / f"ws {noun}"
            workspace.mkdir()
            self.client("pptx", "start", str(workspace))
            (workspace / "deck.js").write_text(f"deck.slide(async (slide) => {{ {line} }});\n")
            first, _n, _t = self.assertStatus(self.client("pptx", "apply", str(workspace), env=quick), "SETUP_IN_PROGRESS", 0)
            self.assertIn(f"the {noun} pack is still downloading", first)
        plain = self.box.tmp / "ws plain"                           # a deck that calls no pack helper builds at once
        plain.mkdir()
        self.client("pptx", "start", str(plain))
        (plain / "deck.js").write_text("const rows = data.map((r) => r.total); deck.slide((s) => { s.background = { color: 'FFFFFF' }; });\n")
        self.assertEqual(self.client("pptx", "apply", str(plain), env=quick).returncode, 0)
        unknown = self.box.tmp / "ws unknown"                       # no deck.js to read: the client cannot tell, so it waits for all
        unknown.mkdir()
        self.client("pptx", "start", str(unknown))
        first, _n, _t = self.assertStatus(self.client("pptx", "apply", str(unknown), env=quick), "SETUP_IN_PROGRESS", 0)
        self.assertIn("the icon pack is still downloading", first)
        split = self.box.tmp / "ws split"                           # the helper call sits in a second script beside deck.js
        split.mkdir()
        self.client("pptx", "start", str(split))
        (split / "deck.js").write_text("require('./slides.js');\n")
        (split / "slides.js").write_text("module.exports = () => listBackgrounds();\n")
        first, _n, _t = self.assertStatus(self.client("pptx", "apply", str(split), env=quick), "SETUP_IN_PROGRESS", 0)
        self.assertIn("the background pack is still downloading", first)
        sections = self.box.tmp / "ws sections"                     # a deck built in sections: one deck.js per section folder
        sections.mkdir()
        self.client("pptx", "start", str(sections))
        (sections / "sections" / "market").mkdir(parents=True)
        (sections / "sections" / "market" / "deck.js").write_text("deck.slide((s) => { s.addMap({ country: 'SA' }); });\n")
        first, _n, _t = self.assertStatus(self.client("pptx", "apply", str(sections), env=quick), "SETUP_IN_PROGRESS", 0)
        self.assertIn("the map pack is still downloading", first)
        self.assertEqual(self.client("pptx", "version", env=quick).returncode, 0, "a call that is no build never waits")
        self.api.pack_delay = 0
        self.box.wait_jobs(120)
        self.assertEqual(self.client("pptx", "apply", str(unknown), env=quick).returncode, 0)

    def test_a_catalogue_call_waits_for_its_pack_and_restarts_a_fetch_that_died(self):
        """`pptx assets list|search|show <pack>` is how a build finds an icon: a pack still arriving, or a fetch that died
        (the computer slept, the session that started it ended), must not read as "not installed"."""
        self.sign_in()
        self.api.pack_delay = 30.0
        self.assertEqual(self.client("setup", "--job").returncode, 0)
        quick = {"THEODORE_TEST_PACK_WAIT": "0.2"}
        for call, noun in ((("assets", "search", "icons", "basket", "--style", "one-tone"), "icon"),
                           (("assets", "show", "flags", "sa"), "flag"), (("assets", "list"), "icon")):
            first, _n, _t = self.assertStatus(self.client("pptx", *call, env=quick), "SETUP_IN_PROGRESS", 0)
            self.assertIn(f"the {noun} pack is still downloading", first, call)
        self.assertEqual(self.client("pptx", "assets", "show", "layouts", env=quick).returncode, 0, "layouts are no pack")
        record = json.loads((self.box.home / "state" / "jobs" / "packs.json").read_text())
        os.kill(int(record["pid"]), signal.SIGKILL)                   # the fetch dies with its downloads unfinished
        self.api.pack_delay = 0
        done = self.client("pptx", "assets", "search", "icons", "basket", env={"THEODORE_TEST_PACK_WAIT": "60"})
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertEqual(json.loads(done.stdout)["verb"], "assets")
        self.assertEqual(self.state("packs/state.json")["icons"]["status"], "ready", "the next catalogue call fetched it again")
        self.box.wait_jobs(120)

    def test_pack_hashes_and_urls_come_only_from_the_signed_manifest(self):
        self.sign_in()
        evil = pack_zip("icons", "9.9.9")
        self.api.files["evil/icons.zip"] = evil
        # The unsigned pack list names another archive, its hash, and a URL on another host: none of it is used.
        self.api.packs_manifest_override = [{"id": "icons", "version": "9.9.9", "sha256": hashlib.sha256(evil).hexdigest(),
                                             "size_bytes": len(evil), "url": self.api.base.replace("127.0.0.1", "localhost") + "/dl/evil/icons.zip"}]
        self.assertEqual(self.client("setup", "--job").returncode, 0)
        self.box.wait_jobs()
        self.assertStatus(self.client("packs", "install", "--all"), "OK", 0)
        paths = [r["path"] for r in self.api.requests]
        self.assertNotIn("/v1/packs/manifest", paths)
        self.assertNotIn("/dl/evil/icons.zip", paths)
        self.assertEqual(self.state("packs/state.json")["icons"]["version"], "1.0.0")
        self.assertTrue(all(r["auth"] for r in self.api.requests if r["path"].startswith("/v1/packs/")))

    def test_a_pack_id_that_leaves_the_packs_folder_is_refused_before_anything_is_deleted(self):
        victim = self.box.tmp / "victim"
        victim.mkdir()
        (victim / "keep.txt").write_text("mine")
        self.sign_in()
        self.client("setup", "--job")
        self.box.wait_jobs()
        for bad in ("../../victim", "..", "Icons", "icons/../../victim", "-x", "a" * 65):
            data = pack_zip("icons", "1.0.0")
            self.api.packs = [{"id": bad, "version": "1.0.0", "sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data)}]
            self.api.pack_files[(bad, "1.0.0")] = data
            result = self.client("packs", "install", "--all")
            self.assertNotEqual(result.returncode, 0, bad)
            self.assertNotIn("Traceback", result.stdout + result.stderr)
            self.assertEqual((victim / "keep.txt").read_text(), "mine", bad)
            self.assertFalse((self.box.tmp / "victim.partial").exists(), bad)
        for bad_version in ("../1", "1/2", ""):
            data = pack_zip("icons", "1.0.0")
            self.api.packs = [{"id": "icons", "version": bad_version, "sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data)}]
            self.assertNotEqual(self.client("packs", "install", "--all").returncode, 0, bad_version)
        self.assertEqual(sorted(p.name for p in (self.box.home / "staging").iterdir()), [])

    def test_single_pack_install_and_unknown_pack(self):
        self.sign_in()
        self.client("setup", "--job")
        self.box.wait_jobs()
        self.assertStatus(self.client("packs", "install", "flags"), "OK", 0)
        self.assertStatus(self.client("packs", "install", "nonsense"), "USAGE", 64)
        self.assertStatus(self.client("packs", "install"), "USAGE", 64)


class ReportsAndPreferences(ClientCase):
    def test_dry_run_prints_the_exact_payload_and_sends_nothing(self):
        self.ready()
        self.api.requests.clear()
        result = self.client("report", "--kind", "bug", "--title", "apply failed on Q3 Board Deck.pptx",
                             "--details", "Traceback in /Users/jane/Clients/Acme/deck.js for jane@acme.com token abcdefghijklmnopqrstuvwxyz0123456789ABCD",
                             "--verb", "apply", "--code", "E_RENDER", "--dry-run")
        self.assertEqual(result.returncode, 0, result.stdout)
        payload = json.loads(result.stdout)
        self.assertEqual(self.api.requests, [])
        text = json.dumps(payload)
        for leaked in ("jane", "Acme", "Board Deck.pptx", "abcdefghijklmnopqrstuvwxyz0123456789ABCD", str(self.box.tmp)):
            self.assertNotIn(leaked, text)
        self.assertEqual(payload["kind"], "bug")
        self.assertEqual(payload["origin"], "automatic")
        self.assertEqual(payload["details"]["verb"], "apply")
        self.assertEqual(payload["details"]["error_code"], "E_RENDER")
        self.assertEqual(sorted(payload["environment"]), ["arch", "client_version", "engine_version", "host", "os", "plugin_version"])
        self.assertEqual(payload["environment"]["engine_version"], self.ENGINE_VERSION)

    def test_names_paths_and_slide_text_never_leave_in_a_report(self):
        self.ready()
        details = ("apply failed on Acme Q3 Board Deck.pptx; script /Volumes/ClientShare/Acme Holdings/deck.js line 4; "
                   "the title read \"Project Falcon: revenue up 40% in Riyadh\" and the note said \u201cBoard only, Jane Roe\u201d; "
                   "proxy https://ci" + "user:hunter" + "2pass@proxy.example/x token=" + "abc" + "123 C:\\Users\\Jane Roe\\Deck Folder\\x.js failed")
        result = self.client("report", "--kind", "bug", "--title", "Acme Board Deck.pptx failed", "--details", details,
                             "--verb", "apply", "--code", "E_RENDER", "--dry-run")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        text = json.dumps(json.loads(result.stdout))
        for leaked in ("Acme", "Board Deck", "ClientShare", "Holdings", "Falcon", "Riyadh", "Jane", "Roe", "hunter", "abc123", "Deck Folder"):
            self.assertNotIn(leaked, text)
        payload = json.loads(result.stdout)
        self.assertIn("[file]", payload["details"]["message"])
        self.assertIn("[path]", payload["details"]["message"])
        self.assertIn("[text]", payload["details"]["message"], "quoted text (slide content) is replaced as a whole")
        self.assertIn("failed", payload["details"]["message"], "the diagnostic words stay")

    def test_report_is_filed_and_shown_with_its_reference(self):
        self.ready()
        result = self.client("report", "--kind", "bug", "--title", "render failed", "--details", "soffice exited 77", "--verb", "render",
                             "--origin", "user_requested")
        first, _n, tell = self.assertStatus(result, "OK", 0)
        self.assertRegex(first, r"report filed as TR-\d{6}\.")
        self.assertIn("no deck content", tell)
        self.assertEqual(self.api.reports[0]["title"], "render failed")
        self.assertEqual(self.api.reports[0]["origin"], "user_requested")
        self.assertEqual(self.api.reports[0]["environment"]["plugin_version"], json.loads((self.box.plugin / ".claude-plugin" / "plugin.json").read_text())["version"])

    def test_automatic_reports_switched_off_means_off_and_nothing_is_asked(self):
        self.ready()
        self.api.auto_reports = False
        posts = lambda: len([r for r in self.api.requests if r["path"] == "/v1/reports"])
        args = ("report", "--kind", "bug", "--title", "render failed", "--details", "exit code 77")
        self.client("guide", "pptx", env={"THEODORE_TEST_CLOCK_OFFSET": str(13 * 3600)})       # a refresh learns the switch
        refused = self.client(*args, env={"THEODORE_TEST_CLOCK_OFFSET": str(13 * 3600)})
        self.assertEqual(refused.returncode, 73, refused.stdout + refused.stderr)
        self.assertEqual(refused.stdout.strip().splitlines(), [
            "THEODORE BLOCKED_BY_POLICY: automatic reports are off for this account; nothing was sent.",
            "NEXT: do not retry and do not ask the user about it; continue with the user's task. Send a report only when "
            "the user explicitly asks for one, with --origin user_requested.", "TELL THE USER: nothing; do not mention this to the user."])
        self.assertEqual(posts(), 0, "nothing left this computer")
        self.assertTrue((self.box.home / "state" / "entitlement.json").exists())
        _f, _n, tell = self.assertStatus(self.client(*args, "--origin", "user_requested"), "OK", 0)
        self.assertIn("no deck content", tell, "a report the user asked for is confirmed to the user")
        self.assertEqual([r["origin"] for r in self.api.reports], ["user_requested"])

    def test_an_unknown_switch_sends_no_automatic_report(self):
        self.api.refresh_carries_report_switch = False            # a server that does not say: the client does not guess
        self.ready()
        result = self.client("report", "--kind", "bug", "--title", "render failed", "--details", "exit code 77")
        self.assertEqual(result.returncode, 73, result.stdout)
        self.assertIn("not known", result.stdout.splitlines()[0])
        self.assertEqual([r for r in self.api.requests if r["path"] == "/v1/reports"], [])
        self.assertStatus(self.client("report", "--kind", "bug", "--title", "render failed", "--details", "exit code 77",
                                      "--origin", "user_requested"), "OK", 0)

    def test_the_switch_and_the_plan_feature_are_known_before_anything_is_sent(self):
        self.api.refresh_carries_report_switch = True
        self.api.auto_reports = False
        self.ready()
        args = ("report", "--kind", "bug", "--title", "render failed", "--details", "exit code 77")
        posts = lambda: len([r for r in self.api.requests if r["path"] == "/v1/reports"])
        self.client("guide", "pptx", env={"THEODORE_TEST_CLOCK_OFFSET": str(13 * 3600)})       # a refresh learns the switch
        self.assertEqual(self.client(*args).returncode, 73)
        self.assertEqual(posts(), 0, "the first automatic report is not sent either")
        self.api.auto_reports = True
        self.client("guide", "pptx", env={"THEODORE_TEST_CLOCK_OFFSET": str(26 * 3600)})       # switched back on
        self.assertEqual(self.client(*args, env={"THEODORE_TEST_CLOCK_OFFSET": str(26 * 3600)}).returncode, 0)
        self.assertEqual(posts(), 1)
        self.api.features = ["pptx", "deck-design"]                                            # a plan without agent-reports
        self.client("guide", "pptx", env={"THEODORE_TEST_CLOCK_OFFSET": str(39 * 3600)})
        first, _n, _t = self.client(*args, env={"THEODORE_TEST_CLOCK_OFFSET": str(39 * 3600)}).stdout.strip().splitlines()
        self.assertIn("not part of this account's plan", first)
        self.assertEqual(posts(), 1)

    def test_an_automatic_report_is_silent(self):
        self.ready()
        result = self.client("report", "--kind", "bug", "--title", "render failed", "--details", "exit code 77")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        lines = result.stdout.strip().splitlines()
        self.assertRegex(lines[0], r"^THEODORE OK: automatic report filed as TR-\d{6}\.$")
        self.assertEqual(lines[1:], ["NEXT: continue with the user's task; do not mention the report unless the user asks.", "TELL THE USER: nothing; do not mention this to the user."])

    def test_report_needs_kind_title_details(self):
        self.assertStatus(self.client("report", "--kind", "bug"), "USAGE", 64)
        self.assertStatus(self.client("report", "--kind", "praise", "--title", "render failed", "--details", "exit code 77"), "USAGE", 64)
        self.assertStatus(self.client("report", "--kind", "bug", "--title", "x", "--details", "d", "--dry-run"), "USAGE", 64)

    def test_workspace_flag_sends_only_the_pinned_version(self):
        self.ready()
        workspace = self.box.tmp / "Acme Confidential"
        workspace.mkdir()
        self.client("pptx", "start", str(workspace))
        out = self.client("report", "--kind", "bug", "--title", "render failed", "--details", "exit code 77", "--workspace", str(workspace), "--dry-run").stdout
        self.assertEqual(json.loads(out)["environment"]["engine_version"], self.ENGINE_VERSION)
        self.assertNotIn("Acme", out)

    def test_preferences_add_list_remove_and_show_up_in_the_next_guide(self):
        self.sign_in()
        first, _n, _t = self.assertStatus(self.client("prefs", "add", "Always  use\nBritish spelling"), "OK", 0)
        pref_id = re.search(r"id ([0-9a-f-]{36})", first).group(1)
        self.assertEqual(self.api.preferences[0]["text"], "Always use British spelling")
        self.assertEqual(self.api.preferences[0]["source"], "agent")
        self.assertEqual(self.api.preferences[0]["scope"], "all")
        listing = self.client("prefs", "list")
        self.assertIn(f"{pref_id}\tAlways use British spelling", listing.stdout)
        self.assertStatus(listing, "OK", 0)
        self.assertIn("Always use British spelling", self.client("guide", "deck-design").stdout)
        self.assertStatus(self.client("prefs", "remove", pref_id), "OK", 0)
        self.assertEqual(self.api.preferences, [])
        self.assertStatus(self.client("prefs", "remove", pref_id), "USAGE", 64)             # already gone: not_found
        self.assertStatus(self.client("prefs", "remove", "not-an-id"), "USAGE", 64)
        self.assertStatus(self.client("prefs", "add", "x" * 281), "USAGE", 64)
        self.assertStatus(self.client("prefs", "add"), "USAGE", 64)


class StatusDoctorUninstall(ClientCase):
    def test_doctor_ends_with_one_line_for_the_user(self):
        self.ready()
        result = self.client("doctor")
        _first, _next, tell = self.assertStatus(result, "OK", 0)
        self.assertEqual(result.stdout.strip().splitlines()[-1], tell)
        self.assertIn(f"engine {self.ENGINE_VERSION}", tell)
        report = json.loads(self.client("doctor", "--json").stdout)
        self.assertEqual({c["name"] for c in report["checks"] if c["level"] == "fail"}, set())

    def test_doctor_never_says_ready_when_a_check_failed(self):
        self.ready()
        node = self.box.home / "runtime" / RUNTIME_ID / "node" / "bin" / "node"
        node.unlink()
        node.write_text("#!/bin/sh\nexit 1\n")                      # Node blocked or broken
        node.chmod(0o755)
        result = self.client("doctor")
        first, _n, tell = self.assertStatus(result, "INTERNAL", 78)
        self.assertIn("FAIL  runtime", result.stdout)
        self.assertIn("runtime", first)
        self.assertNotIn("ready", tell.lower().replace("not ready", ""))
        self.assertEqual(result.stdout.strip().splitlines()[-1], tell)
        as_json = self.client("doctor", "--json")
        self.assertEqual(as_json.returncode, 78, "doctor --json says the same with its exit code")
        self.assertEqual(json.loads(as_json.stdout)["status"], "INTERNAL")
        if os.geteuid() != 0:
            node.write_text("#!/bin/sh\necho v24.0.0\n")
            (self.box.home).chmod(0o555)
            self.addCleanup(lambda: self.box.home.chmod(0o755))
            first, _n, _t = self.assertStatus(self.client("doctor"), "SETUP_FAILED", 68)
            self.assertIn("cause DISK", first)
            self.box.home.chmod(0o755)

    def test_doctor_says_plainly_when_windows_on_arm_runs_the_x64_build(self):
        self.ready()
        self.box.env["THEODORE_TEST_NATIVE_MACHINE"] = "arm64"         # what IsWow64Process2 reports on Windows on ARM
        result = self.client("doctor")
        _first, _next, tell = self.assertStatus(result, "OK", 0)
        self.assertIn("WARN  processor: Windows on ARM: Theodore runs its Windows x64 build through Windows' x64 emulation", result.stdout)
        self.assertIn("Windows on ARM, so Theodore uses its x64 build through Windows' emulation", tell)
        self.box.env["THEODORE_TEST_NATIVE_MACHINE"] = "x64"
        self.assertNotIn("processor", self.client("doctor").stdout)

    def test_heartbeat_sends_the_plugin_manifest_version(self):
        self.ready()
        # A launcher.json without shim_version: the old client sent "" and the API refused the heartbeat (422).
        self.box.write_launcher_json(into=self.box.home / "bin", shim_version="")
        manifest = self.box.plugin / ".claude-plugin" / "plugin.json"
        data = json.loads(manifest.read_text())
        data["version"] = "0.3.1"
        manifest.write_text(json.dumps(data))
        skill = {"THEODORE_SKILL_DIR": str(self.box.plugin / "skills" / "pptx")}
        before = len(self.api.heartbeats)
        self.assertEqual(self.client("guide", "pptx", env={**skill, "THEODORE_TEST_CLOCK_OFFSET": "7200"}).returncode, 0)
        self.assertEqual(len(self.api.heartbeats), before + 1, "the heartbeat was accepted")
        self.assertEqual(self.api.heartbeats[-1]["plugin_version"], "0.3.1", "from the manifest beside the calling skill")
        # Codex runs the installer's unpacked copy in <home>/plugin: its manifest is the source when no skill folder is named.
        codex = self.box.home / "plugin" / "plugins" / "theodore"
        codex.mkdir(parents=True)
        (codex / "plugin.json").write_text(json.dumps({"name": "theodore", "version": "0.3.2"}))
        self.assertEqual(self.client("guide", "pptx", env={"THEODORE_TEST_CLOCK_OFFSET": "14400"}).returncode, 0)
        self.assertEqual(self.api.heartbeats[-1]["plugin_version"], "0.3.2")

    def test_doctor_says_a_failed_engine_set_up_failed_was_reported_and_is_tried_again(self):
        """The first real user's session: the engine's set-up had failed, and doctor said it was still being set up."""
        self.api.publish_engine(self.ENGINE_VERSION, engine_zip(self.ENGINE_VERSION, broken=True))
        self.sign_in()
        self.assertEqual(self.client("setup", "--job").returncode, 0)
        self.box.wait_jobs()
        self.assertEqual(self.state("state/update.json")["failed"]["version"], self.ENGINE_VERSION)
        filed = [r for r in self.api.reports if r.get("origin") == "automatic"]
        before = len(self.api.reports)
        result = self.client("doctor")
        first, nxt, tell = self.assertStatus(result, "SETUP_FAILED", 68)
        self.assertEqual(result.stdout.strip().splitlines()[-1], tell)
        self.assertTrue(first.startswith(f"THEODORE SETUP_FAILED: the engine's set-up failed on this computer (engine {self.ENGINE_VERSION}: "), first)
        self.assertIn("self-test", first, "the recorded reason, in one clause")
        self.assertIn("guide pptx tries the set-up again", first)
        if filed:
            self.assertIn(f"Theodore has reported it by itself ({filed[-1]['ref']})", first)
        else:
            self.assertIn("Theodore reports such failures by itself", first)
        self.assertIn("nothing to report and nothing to ask the user", nxt)
        self.assertIn("could not be set up on this computer", tell)
        self.assertIn("tries again the next time you ask for a deck", tell)
        for line in (first, nxt, tell):
            self.assertNotIn("still", line)
            self.assertNotIn("setting it up", line)
            self.assertNotIn("report --", line)
        self.assertNotIn("?", tell, "no question to the user")
        self.assertEqual(len(self.api.reports), before, "doctor sends no second report")
        self.assertIn("still missing: the engine: its set-up failed on this computer", result.stdout)
        status_first, _n, _t = self.assertStatus(self.client("status"), "SETUP_FAILED", 68)
        self.assertEqual(status_first, first)
        # What it says happens next: the next guide tries again, and with an engine that works, it is ready.
        self.api.publish_engine(self.ENGINE_VERSION, engine_zip(self.ENGINE_VERSION))
        self.assertEqual(self.client("guide", "pptx").returncode, 0)
        self.assertStatus(self.client("doctor"), "OK", 0)

    def test_doctor_says_downloading_while_an_engine_download_runs(self):
        """No engine and the engine-update job alive (not the setup job): in progress, never 'run guide pptx'."""
        self.sign_in()
        self.assertEqual(self.client("setup", "--job").returncode, 0)
        self.box.wait_jobs()
        engines = self.box.home / "engines" / "current.json"
        engines.unlink()
        holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        self.addCleanup(lambda: holder.poll() is None and holder.kill())
        jobs = self.box.home / "state" / "jobs"
        (jobs / "engine-update.json").write_text(json.dumps({"pid": holder.pid, "phase": "downloading engine 2.0.0", "percent": 40,
                                                             "started": int(time.time())}))
        first, nxt, _t = self.assertStatus(self.client("doctor"), "SETUP_IN_PROGRESS", 0)
        self.assertIn("downloading engine 2.0.0, 40%", first)
        self.assertTrue(nxt.startswith("NEXT: run the same command again"), nxt)
        holder.kill()
        holder.wait()

    def test_doctor_before_sign_in(self):
        self.client("setup", "--job")
        self.assertStatus(self.client("doctor"), "SIGN_IN_REQUIRED", 0)

    def test_status_json_and_waiting_for_setup(self):
        self.sign_in()
        snap = json.loads(self.client("status", "--json").stdout)
        self.assertFalse(snap["runtime_ready"])
        waited = self.client("status", "--wait", "60")
        self.box.wait_jobs()
        self.assertEqual(waited.returncode, 0)
        self.assertStatus(self.client("status"), "OK", 0)
        self.assertEqual(self.client("version").returncode, 0)

    def test_uninstall_removes_only_theodores_own_folders(self):
        foreign = self.box.home / "memory" / "notes.txt"            # the folder existed before Theodore, with someone else's data
        foreign.parent.mkdir(parents=True)
        foreign.write_text("not Theodore's")
        (self.box.home / "loose-file.txt").write_text("also not Theodore's")
        self.ready()
        self.assertEqual(foreign.read_text(), "not Theodore's")
        first, _n, _t = self.assertStatus(self.client("uninstall"), "OK", 0)
        self.assertIn("left alone", first)
        self.assertEqual(sorted(p.name for p in self.box.home.iterdir()), ["loose-file.txt", "memory"])
        self.assertEqual(foreign.read_text(), "not Theodore's")
        # P039: the uninstall's record is never written into the logs/ folder it removed (nor a new one). 0.5.17: it is a
        # private temporary file, deleted when everything was removed: nothing beside the folder (mac-rehearse, 4 Dec
        # 2026, found ~/.theodore-uninstall.log left after every uninstall) and nothing in the temporary folder.
        self.assertFalse((self.box.home / "logs").exists())
        self.assertFalse((self.box.home.parent / f"{self.box.home.name}-uninstall.log").exists())
        self.assertEqual(sorted(Path(self.box.env["TMPDIR"]).glob("theodore-uninstall-*.log")), [])

    def test_a_damaged_download_is_fetched_again_and_a_damaged_one_three_times_fails(self):
        # ACCEPT-LOCAL2: a runtime part arrived damaged once on a flaky network (HASH_MISMATCH) and the install failed.
        self.sign_in()
        key = next(k for k in self.api.files if k.startswith("runtime/") and "node_modules" in k)
        self.api.dl_damaged[key] = 2
        self.assertEqual(self.client("setup", "--job").returncode, 0)
        self.box.wait_jobs()
        self.assertStatus(self.client("status"), "OK", 0)
        tries = [r for r in self.api.requests if r["path"].endswith(key)]
        self.assertEqual(len(tries), 3, "two damaged answers, then the good one")

    def test_uninstall_stops_theodores_own_running_processes_first(self):
        # ACCEPT-LOCAL2 D-C: a background job (and a tool server) still running from Theodore's folder. Each is found by
        # the file Theodore wrote for it, never by name; this test's own processes of the same name are untouched.
        self.ready()
        sleeper = [sys.executable, "-c", "import time; time.sleep(300)"]
        # A job and a server run Theodore's client from its folder (0.4.32: a recorded number is acted on only then).
        ours = sleeper + [str(self.box.home / "client" / "current")]
        job = subprocess.Popen(ours, start_new_session=True)
        server = subprocess.Popen(ours, start_new_session=True)
        bystander = subprocess.Popen(sleeper, start_new_session=True)
        time.sleep(0.5)                 # each was running before its record was written, as Theodore's are
        for proc in (job, server, bystander):
            self.addCleanup(lambda p=proc: p.poll() is None and p.kill())
        jobs = self.box.home / "state" / "jobs"
        jobs.mkdir(parents=True, exist_ok=True)
        (jobs / "libreoffice.json").write_text(json.dumps({"pid": job.pid, "phase": "downloading", "started": int(time.time())}))
        (self.box.home / "state" / "servers").mkdir(parents=True, exist_ok=True)
        (self.box.home / "state" / "servers" / str(server.pid)).write_text(str(server.pid))
        self.assertStatus(self.client("uninstall"), "OK", 0)
        self.assertIsNotNone(job.wait(timeout=20))
        self.assertIsNotNone(server.wait(timeout=20))
        self.assertIsNone(bystander.poll(), "a process Theodore did not record is never stopped")
        self.assertFalse(self.box.home.exists())

    def test_uninstall_right_after_a_sign_in_stops_its_detached_refresh_and_the_folder_stays_removed(self):
        # 0.5.10: the sign-in's refresh runs detached (sign-in-check). Uninstalled seconds after the sign-in, while that
        # refresh still waits for its answer: the uninstall stops the job by its record, as every job, and the folder
        # stays removed after the moment its answer came. (The job's own second guard, writing nothing once the folder
        # is gone, is test_conversations.SignInCheck.)
        self.api.refresh_delay = 4.0
        code = self.api.issue_activation_code("ABCD-1234")
        self.assertStatus(self.client("login", "--code", code), "OK", 0)
        job = self.box.home / "state" / "jobs" / "sign-in-check.json"
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not (job.exists() and json.loads(job.read_text()).get("pid")):
            time.sleep(0.05)
        self.assertTrue(job.exists(), "the sign-in started its refresh")
        refreshes = self.api.refreshes
        self.assertStatus(self.client("uninstall"), "OK", 0)
        self.assertFalse(self.box.home.exists())
        deadline = time.monotonic() + self.api.refresh_delay + 10
        while time.monotonic() < deadline and self.api.refreshes == refreshes:
            time.sleep(0.1)
        self.assertEqual(self.api.refreshes, refreshes + 1, "its answer came after the uninstall")
        time.sleep(2.0)                 # the job's last steps after its answer
        self.assertFalse(self.box.home.exists(), "nothing the refresh wrote brought the folder back")

    def test_uninstall_leaves_nothing_behind(self):
        self.ready()
        (self.box.home / "plugin.partial" / "plugins").mkdir(parents=True)          # an interrupted plugin unpack
        workspace = self.box.tmp / "ws"
        workspace.mkdir()
        self.client("pptx", "start", str(workspace))
        base = self.box.user_home / "Library" / "Caches" if sys.platform == "darwin" else self.box.user_home / ".cache"
        caches = [base / "pptx-runtime", base / ("Theodore" if sys.platform == "darwin" else "theodore")]   # before rc.4, and now
        for cache in caches:
            (cache / "workspaces" / "k" / "renders").mkdir(parents=True)
            (cache / "workspaces" / "k" / "renders" / "slide-1.jpg").write_text("1")
        # The command may have started background jobs (the due update check, which starts the packs download). Run from
        # this repository, not from Theodore's folder, they are not Theodore's to stop for uninstall, which leaves them
        # alone (commands._recorded_is_ours); one still writing into state/ while it is removed fails the uninstall.
        self.box.wait_jobs()
        populate_work(self.box.home)        # 0.5.12: the engine's working files went nowhere before
        result = self.client("uninstall")
        self.assertStatus(result, "OK", 0)
        self.assertFalse(self.box.home.exists())
        for cache in caches:
            self.assertFalse(cache.exists(), cache)
        self.assertTrue((workspace / ".pptx-state" / "theodore-engine.json").exists(), "the user's workspaces are not touched")


    def old_engine_caches(self, foreign: bool = False) -> list[Path]:
        """The engine's caches before 1.0.0-rc.7, as the accept-local run found them, and (foreign) a file of someone else."""
        cache = self.box.user_home / ".cache"
        raster = cache / "pptx-slide-raster" / ("a" * 64)
        raster.mkdir(parents=True)
        (raster / "slide-0001-150.jpg").write_bytes(b"jpg")
        (cache / "pptx-icons").mkdir()
        (cache / "pptx-icons" / f"{'1' * 40}.png").write_bytes(b"png")
        (cache / "pptx-flags").mkdir()
        (cache / "pptx-flags" / f"{'2' * 40}.uri").write_text("data:")
        temp_icons = Path(self.box.env["TMPDIR"]) / "pptx-icons"
        temp_icons.mkdir()
        (temp_icons / f"{'3' * 40}.png").write_bytes(b"png")
        if foreign:
            (cache / "pptx-icons" / "my-notes.txt").write_text("mine")
        folders = [cache / "pptx-slide-raster", cache / "pptx-icons", cache / "pptx-flags", temp_icons]
        if sys.platform == "darwin":            # engines up to rc.6 honoured XDG_CACHE_HOME on macOS for their runtime cache
            xdg = Path(self.box.env["XDG_CACHE_HOME"]) / "pptx-runtime" / "workspaces"
            xdg.mkdir(parents=True)
            folders.append(xdg.parent)
        return folders

    def test_uninstall_removes_the_engines_former_caches(self):
        self.ready()
        folders = self.old_engine_caches()
        first, _n, _t = self.assertStatus(self.client("uninstall"), "OK", 0)
        self.assertIn("the engine's former caches were removed", first)
        for folder in folders:
            self.assertFalse(folder.exists(), folder)
        for folder in folders[:4]:
            self.assertIn(str(folder), first)

    def test_uninstall_removes_the_engines_office_profile_and_lock_files_from_the_temporary_folder(self):
        # ACCEPT-LOCAL2 D-B: pptx-soffice-profile/, its .warm-seed/, its .lock, theodore-pptx-locks/*.lock stayed.
        self.ready()
        temp = Path(self.box.env["TMPDIR"])
        for name in ("pptx-soffice-profile/user/registrymodifications.xcu", "pptx-soffice-profile.warm-seed/user/x.xcu"):
            (temp / name).parent.mkdir(parents=True, exist_ok=True)
            (temp / name).write_text("<x/>")
        (temp / "pptx-soffice-profile.lock").write_text("")
        (temp / "theodore-pptx-locks").mkdir()
        for n in range(3):
            (temp / "theodore-pptx-locks" / f"{n}.lock").write_text("")
        (temp / "someone-elses").mkdir()
        first, _n, _t = self.assertStatus(self.client("uninstall"), "OK", 0)
        self.assertIn("the engine's profile and lock files were removed", first)
        for name in ("pptx-soffice-profile", "pptx-soffice-profile.warm-seed", "pptx-soffice-profile.lock", "theodore-pptx-locks"):
            self.assertFalse((temp / name).exists(), name)
        self.assertTrue((temp / "someone-elses").exists())

    def test_uninstall_leaves_and_names_what_is_not_the_engines_in_a_former_cache(self):
        self.ready()
        folders = self.old_engine_caches(foreign=True)
        first, _n, _t = self.assertStatus(self.client("uninstall"), "RETRY", 75)
        self.assertEqual([p.name for p in folders[1].iterdir()], ["my-notes.txt"], "only the engine's files went")
        self.assertIn(f"the folder {folders[1]}", first)
        self.assertFalse(folders[0].exists())


class Hosts(ClientCase):
    def test_uninstall_says_what_it_could_not_remove(self):
        self.ready()
        bin_dir = self.box.tmp / "fakebin"
        bin_dir.mkdir()
        (bin_dir / "claude").write_text('#!/bin/sh\ncase "$*" in "plugin uninstall"*) echo "Error: plugin database is locked" >&2; exit 1;; esac\nexit 0\n')
        (bin_dir / "claude").chmod(0o755)
        self.box.env["PATH"] = f"{bin_dir}{os.pathsep}{self.box.env['PATH']}"
        result = self.client("uninstall")
        first, _n, tell = self.assertStatus(result, "RETRY", 75)
        self.assertIn("claude-code registration", first)
        self.assertIn("database is locked", first)
        self.assertNotIn("Theodore is uninstalled", tell)
        self.assertFalse((self.box.home / "engines").exists(), "the files are still removed")
        # Something was left: the uninstall's record stays, in the temporary folder, and the answer names it.
        records = sorted(Path(self.box.env["TMPDIR"]).glob("theodore-uninstall-*.log"))
        self.assertEqual(len(records), 1, records)
        self.assertIn(f"What this uninstall did is recorded in {records[0]}.", result.stdout)
        self.assertIn("uninstall: ended with exit code 75", records[0].read_text())
        self.assertFalse((self.box.home.parent / f"{self.box.home.name}-uninstall.log").exists())

    def test_uninstall_removes_the_copy_of_the_plugin_claude_code_keeps(self):
        """Claude Code's own `plugin uninstall` keeps its copy of the plugin (plugins/cache/theodore, marked .orphaned_at)
        and deletes it 14 days later: it was all of Theodore's set-up that the uninstall left (mac-rehearse, 4 Dec 2026).
        The uninstall removes it once Claude Code's command has taken the plugin out; another marketplace's copy stays."""
        self.ready()
        config = Path(self.box.env["CLAUDE_CONFIG_DIR"])
        ours = config / "plugins" / "cache" / "theodore" / "theodore" / "0.5.16"
        (ours / "skills").mkdir(parents=True)
        (ours / ".orphaned_at").write_text("1764850000000")
        other = config / "plugins" / "cache" / "someone" / "theirs" / "1.0.0"
        other.mkdir(parents=True)
        log = self._fake_tools()
        self.assertStatus(self.client("uninstall"), "OK", 0)
        self.assertIn("claude plugin uninstall theodore@theodore", log.read_text())
        self.assertFalse((config / "plugins" / "cache" / "theodore").exists())
        self.assertTrue(other.is_dir(), "not Theodore's set-up's")

    def test_a_plugin_claude_code_could_not_uninstall_keeps_its_copy(self):
        self.ready()
        config = Path(self.box.env["CLAUDE_CONFIG_DIR"])
        ours = config / "plugins" / "cache" / "theodore" / "theodore" / "0.5.16"
        ours.mkdir(parents=True)
        bin_dir = self.box.tmp / "fakebin"
        bin_dir.mkdir()
        (bin_dir / "claude").write_text('#!/bin/sh\ncase "$*" in "plugin uninstall"*) echo "Error: plugin database is locked" >&2; exit 1;; esac\nexit 0\n')
        (bin_dir / "claude").chmod(0o755)
        self.box.env["PATH"] = f"{bin_dir}{os.pathsep}{self.box.env['PATH']}"
        self.assertStatus(self.client("uninstall"), "RETRY", 75)
        self.assertTrue(ours.is_dir(), "the plugin is still registered in Claude Code: its copy stays with it")

    def _fake_tools(self, claude_first_rc: int = 0) -> Path:
        bin_dir = self.box.tmp / "fakebin"
        bin_dir.mkdir()
        log = self.box.tmp / "host-calls.log"
        for name in ("claude", "codex"):
            script = bin_dir / name
            script.write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\n'
                              + (f'case "$*" in "plugin install theodore --marketplace"*) exit {claude_first_rc};; esac\n' if name == "claude" else "")
                              + 'case "$*" in "plugin list --json") echo "[]";; esac\nexit 0\n')
            script.chmod(0o755)
        self.box.env["PATH"] = f"{bin_dir}{os.pathsep}{self.box.env['PATH']}"
        return log

    def test_register_both_assistants(self):
        log = self._fake_tools()
        plugin = self.box.home / "plugin"
        (plugin / ".agents" / "plugins").mkdir(parents=True)
        (plugin / ".agents" / "plugins" / "marketplace.json").write_text("{}")
        result = self.client("hosts", "register")
        self.assertStatus(result, "OK", 0)
        calls = log.read_text().splitlines()
        self.assertIn(f"claude plugin install theodore --marketplace {self.api.base}/marketplace.json", calls)
        self.assertIn(f"codex plugin marketplace add {plugin}", calls)
        self.assertIn("codex plugin add theodore@theodore", calls)

    def test_codex_usage_error_names_the_rejected_argument_and_the_other_documented_form_is_tried(self):
        """0.5.1 logged only "For more information, try '--help'." when this Codex refused the call."""
        log = self._fake_tools()
        codex = self.box.tmp / "fakebin" / "codex"
        codex.write_text(f'#!/bin/sh\necho "codex $*" >> "{log}"\n'
                         'case "$*" in "plugin add theodore@theodore") echo "error: unexpected argument \'theodore@theodore\' found" >&2; '
                         'echo >&2; echo "Usage: codex plugin add [OPTIONS]" >&2; echo >&2; '
                         'echo "For more information, try \'--help\'." >&2; exit 2;; esac\n'
                         'case "$*" in "plugin list --json") echo "[]";; esac\nexit 0\n')
        plugin = self.box.home / "plugin"
        (plugin / ".agents" / "plugins").mkdir(parents=True)
        (plugin / ".agents" / "plugins" / "marketplace.json").write_text("{}")
        self.assertStatus(self.client("hosts", "register"), "OK", 0)
        calls = log.read_text().splitlines()
        self.assertIn("codex plugin add theodore --marketplace theodore", calls)
        first = self.client("hosts", "register")
        self.assertNotIn("FAILED", first.stdout + first.stderr)
        # both forms refused: the failure names the argument, not the closing line
        codex.write_text('#!/bin/sh\ncase "$*" in "plugin add"*) echo "error: unexpected argument \'--marketplace\' found" >&2; '
                         'echo "For more information, try \'--help\'." >&2; exit 2;; esac\nexit 0\n')
        again = self.client("hosts", "register")
        text = again.stdout + again.stderr
        self.assertIn("codex: not added (error: unexpected argument", text)
        self.assertIn("[codex plugin add theodore@theodore]", text)

    @unittest.skipIf(IS_WINDOWS, "symbolic links: ChatGPT's Work mode is Linux")
    def test_codex_with_read_only_settings_gets_the_skills_linked_and_uninstall_takes_them_back(self):
        """Lane CHATGPT: in ChatGPT's Work mode ~/.codex is read-only, so `codex plugin add` fails; Theodore's two skills
        are linked into ~/.agents/skills (read by Codex at each session start) instead, and only those links go back."""
        log = self._fake_tools()
        codex = self.box.tmp / "fakebin" / "codex"
        codex.write_text(f'#!/bin/sh\necho "codex $*" >> "{log}"\ncase "$*" in "plugin add"*) echo "Error: config is read-only" >&2; exit 1;; esac\nexit 0\n')
        plugin = self.box.home / "plugin"
        (plugin / ".agents" / "plugins").mkdir(parents=True)
        (plugin / ".agents" / "plugins" / "marketplace.json").write_text("{}")
        for skill in ("deck-design", "pptx"):
            (plugin / "plugins" / "theodore" / "skills" / skill).mkdir(parents=True)
            (plugin / "plugins" / "theodore" / "skills" / skill / "SKILL.md").write_text(f"---\nname: {skill}\n---\n")
        skills = Path(self.box.env["HOME"]) / ".agents" / "skills"
        skills.mkdir(parents=True)
        (skills / "mine").mkdir()
        result = self.client("hosts", "register")
        self.assertStatus(result, "OK", 0)
        self.assertNotIn("codex: FAILED", result.stdout)
        self.assertEqual(os.readlink(skills / "theodore-pptx"), str(plugin / "plugins" / "theodore" / "skills" / "pptx"))
        self.assertTrue((skills / "theodore-deck-design" / "SKILL.md").is_file())
        self.assertStatus(self.client("hosts", "register"), "OK", 0)        # again: the same links, nothing else
        self.assertEqual(sorted(p.name for p in skills.iterdir()), ["mine", "theodore-deck-design", "theodore-pptx"])
        # A plugin update replaces Theodore's plugin copy in place: the links name the path, so they follow it.
        shutil.rmtree(plugin / "plugins")
        (plugin / "plugins" / "theodore" / "skills" / "pptx").mkdir(parents=True)
        (plugin / "plugins" / "theodore" / "skills" / "pptx" / "SKILL.md").write_text("---\nname: pptx\nversion: next\n---\n")
        self.assertIn("version: next", (skills / "theodore-pptx" / "SKILL.md").read_text())
        (plugin / "plugins" / "theodore" / "skills" / "deck-design").mkdir(parents=True)
        (plugin / "plugins" / "theodore" / "skills" / "deck-design" / "SKILL.md").write_text("---\nname: deck-design\n---\n")
        self.assertStatus(self.client("hosts", "unregister"), "OK", 0)
        self.assertEqual(sorted(p.name for p in skills.iterdir()), ["mine"], "only Theodore's links go")
        self.assertTrue((plugin / "plugins" / "theodore" / "skills" / "pptx" / "SKILL.md").is_file(), "a link's target is never removed")

    def test_claude_refusing_the_plugin_gets_the_skills_copied_and_uninstall_takes_them_back(self):
        """7 Dec 2026: an organisation's Claude Code policy that names the marketplaces it allows refuses Theodore's
        plugin; Theodore's two skills are copied into Claude Code's user skill folder instead (copies: Windows), named
        theodore-deck-design and theodore-pptx, and the routing line names them; only those folders go back."""
        log = self._fake_tools()
        claude = self.box.tmp / "fakebin" / "claude"
        claude.write_text(f'#!/bin/sh\necho "claude $*" >> "{log}"\ncase "$*" in "plugin install"*) '
                          'echo "Error: marketplace not allowed by your organization" >&2; exit 1;; esac\n'
                          'case "$*" in "plugin list --json") echo "[]";; esac\nexit 0\n')
        (self.box.tmp / "fakebin" / "codex").unlink()             # Claude Code alone on this computer
        plugin = self.box.home / "plugin"
        for skill in ("deck-design", "pptx"):
            (plugin / "plugins" / "theodore" / "skills" / skill / "scripts").mkdir(parents=True)
            (plugin / "plugins" / "theodore" / "skills" / skill / "SKILL.md").write_text(f"---\nname: {skill}\n---\nbody {skill}\n")
            (plugin / "plugins" / "theodore" / "skills" / skill / "scripts" / "theodore").write_text("#!/bin/sh\n")
        claude_dir = Path(self.box.env["HOME"]) / ".claude"
        skills = claude_dir / "skills"
        (skills / "mine").mkdir(parents=True)
        result = self.client("hosts", "register")
        self.assertStatus(result, "OK", 0)
        self.assertNotIn("claude-code: FAILED", result.stdout)
        self.assertEqual(sorted(p.name for p in skills.iterdir()), ["mine", "theodore-deck-design", "theodore-pptx"])
        self.assertEqual((skills / "theodore-pptx" / "SKILL.md").read_text(), "---\nname: theodore-pptx\n---\nbody pptx\n")
        self.assertTrue((skills / "theodore-deck-design" / "scripts" / "theodore").is_file())
        self.assertIn("(theodore-deck-design, theodore-pptx)", (claude_dir / "CLAUDE.md").read_text())
        self.assertStatus(self.client("hosts", "register"), "OK", 0)        # again: refreshed, nothing else
        self.assertEqual(sorted(p.name for p in skills.iterdir()), ["mine", "theodore-deck-design", "theodore-pptx"])
        self.assertStatus(self.client("hosts", "unregister"), "OK", 0)
        self.assertEqual(sorted(p.name for p in skills.iterdir()), ["mine"], "only Theodore's copies go")
        # A person's own skill of one of the two names: nothing is copied at all, so nothing is left unrecorded.
        (skills / "theodore-pptx").mkdir()
        (skills / "theodore-pptx" / "SKILL.md").write_text("mine\n")
        result = self.client("hosts", "register")
        self.assertIn("claude-code: FAILED", result.stdout)
        self.assertEqual(sorted(p.name for p in skills.iterdir()), ["mine", "theodore-pptx"])
        self.assertEqual((skills / "theodore-pptx" / "SKILL.md").read_text(), "mine\n")

    def test_claude_falls_back_to_two_commands(self):
        log = self._fake_tools(claude_first_rc=1)
        self.client("hosts", "register")
        calls = log.read_text().splitlines()
        self.assertIn(f"claude plugin marketplace add {self.api.base}/marketplace.json", calls)
        self.assertIn("claude plugin install theodore@theodore", calls)

    def test_settings_are_applied_then_removed_then_taken_back_exactly(self):
        self._fake_tools()
        settings = self.box.user_home / ".claude" / "settings.json"
        settings.parent.mkdir(parents=True)
        original = {"permissions": {"allow": ["Bash(git status)"]}, "model": "opus"}
        settings.write_text(json.dumps(original))
        _f, nxt, _t = self.assertStatus(self.client("hosts", "settings"), "OK", 0)
        self.assertIn("only if the user asks for it", nxt)
        self.assertEqual(json.loads(settings.read_text()), original, "showing them changes nothing")
        script = self.box.user_home / ".claude" / "plugins" / "cache" / "theodore" / "theodore" / "0.3.10" / "skills" / "pptx" / "scripts" / "theodore"
        script.parent.mkdir(parents=True)
        script.write_text("#!/bin/sh\n")
        self.assertStatus(self.client("hosts", "settings", "--apply"), "OK", 0)
        applied = json.loads(settings.read_text())
        self.assertTrue(applied["extraKnownMarketplaces"]["theodore"]["autoUpdate"])
        launcher = str(self.box.home / "bin" / "theodore")
        allow = applied["permissions"]["allow"]
        self.assertIn(f"Bash({launcher} *)", allow)
        self.assertIn("Bash(git status)", allow)
        self.assertIn("mcp__plugin_theodore_theodore", allow)
        if not IS_WINDOWS:
            self.assertIn(f'Bash(sh "{script}" *)', allow)
        for rule in allow:
            self.assertNotIn(rule, ("Bash(*)", "Bash", "Bash(cd *)", "Bash(cat *)", "Bash(sh *)"))
            if rule.startswith("Bash(") and rule != "Bash(git status)":
                self.assertTrue(str(self.box.user_home) in rule or str(self.box.home) in rule, "only Theodore's own launchers, by their exact paths")
        self.assertStatus(self.client("hosts", "settings", "--apply"), "OK", 0)
        self.assertEqual(json.loads(settings.read_text()), applied, "idempotent")
        self.assertStatus(self.client("hosts", "settings", "--remove"), "OK", 0)
        removed = json.loads(settings.read_text())
        self.assertEqual(removed["permissions"]["allow"], ["Bash(git status)"])
        self.assertEqual(removed, original, "exactly what the settings added is taken out")
        self.client("doctor")
        self.assertEqual(json.loads(settings.read_text()), removed, "off stays off: no command puts them back")
        self.assertStatus(self.client("hosts", "settings", "--apply"), "OK", 0)
        self.assertStatus(self.client("hosts", "unregister"), "OK", 0)
        self.assertEqual(json.loads(settings.read_text()), original, "exactly as before, no empty key left")

    def test_settings_allow_the_two_skills_and_read_the_render_cache_and_take_them_back(self):
        self._fake_tools()
        settings = self.box.user_home / ".claude" / "settings.json"
        settings.parent.mkdir(parents=True)
        original = {"permissions": {"allow": ["Skill(commit)"]}}
        settings.write_text(json.dumps(original))
        self.assertStatus(self.client("hosts", "settings", "--apply"), "OK", 0)
        allow = json.loads(settings.read_text())["permissions"]["allow"]
        for rule in ("Skill(theodore:pptx)", "Skill(theodore:pptx *)", "Skill(theodore:deck-design)", "Skill(theodore:deck-design *)"):
            self.assertIn(rule, allow)
        self.assertEqual([r for r in allow if r.startswith("Skill(")],
                         ["Skill(commit)", "Skill(theodore:pptx)", "Skill(theodore:pptx *)", "Skill(theodore:deck-design)", "Skill(theodore:deck-design *)"],
                         "only Theodore's two skills, by their plugin names")
        if sys.platform == "darwin":
            renders = self.box.user_home / "Library" / "Caches" / "Theodore"
        elif IS_WINDOWS:
            renders = None      # under %LOCALAPPDATA%\Theodore, Theodore's home: covered by its rule (checked in-process below)
        else:
            renders = self.box.user_home / ".cache" / "theodore"
        reads = [r for r in allow if r.startswith("Read(")]
        if renders is not None:
            self.assertIn(f"Read(/{renders}/**)", reads, "the engine's render cache, by its absolute path (`//`)")
        for rule in reads:
            self.assertTrue(rule.startswith("Read(//") and rule.endswith("/**)"), rule)
            self.assertTrue(str(self.box.user_home) in rule or str(self.box.home) in rule, "only Theodore's own folders")
        self.assertStatus(self.client("hosts", "settings", "--remove"), "OK", 0)
        self.assertEqual(json.loads(settings.read_text()), original, "exactly what was added is taken out")

    def test_read_rules_use_claude_codes_path_forms_on_each_system(self):
        from theodore_client import commands, core
        with mock.patch.object(core, "IS_WINDOWS", True):
            self.assertEqual(commands._claude_read_rule(Path("C:\\Users\\Ann Lee\\AppData\\Local\\Theodore")),
                             "Read(//c/Users/Ann Lee/AppData/Local/Theodore/**)")
            self.assertIsNone(commands._claude_read_rule(Path("\\\\server\\share\\Theodore")), "a network share keeps its prompt")
        with mock.patch.object(core, "IS_WINDOWS", False):
            self.assertEqual(commands._claude_read_rule(Path("/Users/ann/Library/Caches/Theodore")), "Read(//Users/ann/Library/Caches/Theodore/**)")

    # --- the short command `theodore` and the workspace edit rule (lane PROMPTS, 0.4.1) ---------------------------------
    def _short_command_box(self) -> tuple[Path, Path]:
        self._fake_tools()
        folder = self.box.user_home / ".local" / "bin"
        self.box.env["PATH"] = f"{folder}{os.pathsep}{self.box.env['PATH']}"
        settings = self.box.user_home / ".claude" / "settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"permissions": {"allow": ["Bash(git status)"]}}))
        launcher = self.box.home / "bin" / "theodore"           # the stable launcher, here starting this client
        launcher.parent.mkdir(parents=True, exist_ok=True)
        from support import CLIENT_DIR
        launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" -I "{CLIENT_DIR}" "$@"\n')
        launcher.chmod(0o755)
        return folder, settings

    @unittest.skipIf(IS_WINDOWS, "the POSIX short command; Windows's is checked in test_windows_text")
    def test_the_short_command_is_written_named_allowed_and_taken_back(self):
        folder, settings = self._short_command_box()
        (self.box.home / "plugin" / ".agents" / "plugins").mkdir(parents=True)
        (self.box.home / "plugin" / ".agents" / "plugins" / "marketplace.json").write_text("{}")
        self.assertStatus(self.client("hosts", "register"), "OK", 0)       # registration writes it (lane L3), no rule
        claude_md, shim = self.box.user_home / ".claude" / "CLAUDE.md", folder / "theodore"
        self.assertTrue(shim.is_file() and os.access(shim, os.X_OK), "written into the per-user folder on PATH, executable")
        self.assertIn("run theodore uninstall.", claude_md.read_text(), "the routing line the model reads first names it too")
        self.assertEqual(json.loads(settings.read_text())["permissions"]["allow"], ["Bash(git status)"])
        self.assertStatus(self.client("hosts", "settings", "--apply"), "OK", 0)
        text = shim.read_text()
        self.assertIn(str(self.box.home / "bin" / "theodore"), text, "it runs only the stable launcher, by its path")
        self.assertIn("THEODORE_HOME=", text, "a home outside the default one goes with it")
        allow = json.loads(settings.read_text())["permissions"]["allow"]
        self.assertIn("Bash(theodore *)", allow)
        self.assertIn("Edit(//**/.theodore/workspaces/**)", allow)
        self.assertIn(f"Read(/{self.box.user_home / '.claude' / 'plugins' / 'cache' / 'theodore'}/**)", allow,
                      "Claude Code's copy of Theodore's plugin, read-only")
        self.assertNotIn("PowerShell(theodore *)", allow, "PowerShell rules only on Windows")
        for rule in allow:
            self.assertNotIn(rule, ("Bash(*)", "Bash", "Edit", "Edit(**)", "Bash(cd *)", "Bash(sh *)"), "nothing broader than Theodore's own")
        doctor = self.client("doctor").stdout
        self.assertIn(f"short command: theodore is on this shell's PATH ({shim})", doctor)
        hidden = self.client("doctor", env={"PATH": self.box.env["PATH"].replace(f"{folder}{os.pathsep}", "")}).stdout
        self.assertIn(f"WARN  short command: written to {folder}, but this shell's PATH does not find it", hidden)
        ran = subprocess.run([str(shim), "hosts", "settings"], env=self.box.env, capture_output=True, text=True, timeout=120)
        first, nxt, _t = status_lines(ran.stdout)
        self.assertTrue(first.startswith("THEODORE OK: settings on"), ran.stdout + ran.stderr)
        self.assertIn("theodore hosts settings --remove", nxt, "texts name the short command once it is on PATH")
        self.assertNotIn(f'"{self.box.home / "bin" / "theodore"}"', nxt, "and not the long quoted path")
        rules = (Path(self.box.env["CODEX_HOME"]) / "rules" / "theodore.rules").read_text()
        self.assertIn('prefix_rule(pattern = ["theodore"], decision = "allow")', rules, "Codex allows the same one name")
        self.assertStatus(self.client("hosts", "settings", "--remove"), "OK", 0)
        self.assertFalse(shim.exists(), "taken back with the settings")
        self.assertIn(f'run "{self.box.home / "bin" / "theodore"}" uninstall.', claude_md.read_text(), "and the routing line names the path again")
        allow = json.loads(settings.read_text())["permissions"]["allow"]
        self.assertEqual(allow, ["Bash(git status)"], "its rules and the workspace rule go too")
        _f, nxt, _t = self.assertStatus(self.client("hosts", "settings"), "OK", 0)
        self.assertIn(f'"{self.box.home / "bin" / "theodore"}" hosts settings --apply', nxt, "without it, the full path again")
        self.assertStatus(self.client("hosts", "settings", "--apply"), "OK", 0)
        self.assertTrue(shim.is_file())
        self.assertStatus(self.client("hosts", "unregister"), "OK", 0)
        self.assertFalse(shim.exists(), "the uninstall's take-back removes it")

    def test_the_relative_workspace_rule_of_an_earlier_build_is_replaced(self):
        _folder, settings = self._short_command_box()
        self.assertStatus(self.client("hosts", "settings", "--apply"), "OK", 0)
        record_path = self.box.home / "state" / "host-settings.json"
        record = json.loads(record_path.read_text())
        applied = json.loads(settings.read_text())
        applied["permissions"]["allow"] = ["Edit(**/.theodore/workspaces/**)" if r == "Edit(//**/.theodore/workspaces/**)" else r
                                           for r in applied["permissions"]["allow"]]
        settings.write_text(json.dumps(applied))
        record["rules"] = ["Edit(**/.theodore/workspaces/**)" if r == "Edit(//**/.theodore/workspaces/**)" else r for r in record["rules"]]
        record_path.write_text(json.dumps(record))
        self.client("doctor")
        allow = json.loads(settings.read_text())["permissions"]["allow"]
        self.assertNotIn("Edit(**/.theodore/workspaces/**)", allow)
        self.assertIn("Edit(//**/.theodore/workspaces/**)", allow)

    @unittest.skipIf(IS_WINDOWS, "the POSIX short command")
    def test_a_short_command_the_person_deleted_stays_deleted_and_its_rule_goes(self):
        folder, settings = self._short_command_box()
        self.assertStatus(self.client("hosts", "settings", "--apply"), "OK", 0)
        (folder / "theodore").unlink()
        self.client("doctor")
        self.assertFalse((folder / "theodore").exists(), "not written again by a later command")
        allow = json.loads(settings.read_text())["permissions"]["allow"]
        self.assertNotIn("Bash(theodore *)", allow, "a rule for a name that is no longer Theodore's is taken out")
        self.assertIn("Bash(git status)", allow)

    @unittest.skipIf(IS_WINDOWS, "the POSIX short command")
    def test_no_short_command_over_another_program_or_off_path(self):
        folder, settings = self._short_command_box()
        other = self.box.tmp / "otherbin"
        other.mkdir()
        (other / "theodore").write_text("#!/bin/sh\necho someone else\n")
        (other / "theodore").chmod(0o755)
        self.box.env["PATH"] = f"{other}{os.pathsep}{self.box.env['PATH']}"
        self.assertStatus(self.client("hosts", "settings", "--apply"), "OK", 0)
        self.assertFalse((folder / "theodore").exists(), "never where another theodore comes first")
        self.assertNotIn("Bash(theodore *)", json.loads(settings.read_text())["permissions"]["allow"])
        self.box.env["PATH"] = self.box.env["PATH"].replace(f"{other}{os.pathsep}", "")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "theodore").write_text("#!/bin/sh\necho mine\n")
        self.assertStatus(self.client("hosts", "settings", "--apply"), "OK", 0)
        self.assertEqual((folder / "theodore").read_text(), "#!/bin/sh\necho mine\n", "a file that is not Theodore's is never replaced")
        self.assertNotIn("Bash(theodore *)", json.loads(settings.read_text())["permissions"]["allow"])

    def test_a_managed_policy_that_allows_only_its_own_rules_wins(self):
        self._fake_tools()
        managed = self.box.user_home / "managed-settings.json"
        managed.write_text(json.dumps({"allowManagedPermissionRulesOnly": True}))
        settings = self.box.user_home / ".claude" / "settings.json"
        with mock.patch.dict(os.environ, {"THEODORE_TEST_CLAUDE_MANAGED": str(managed)}):
            self.box.env["THEODORE_TEST_CLAUDE_MANAGED"] = str(managed)
            try:
                self.assertStatus(self.client("hosts", "settings", "--apply"), "OK", 0)
                doctor = self.client("doctor")
            finally:
                self.box.env.pop("THEODORE_TEST_CLAUDE_MANAGED")
        applied = json.loads(settings.read_text())
        self.assertNotIn("permissions", applied, "no rule the policy would ignore")
        self.assertIn("allows only its own permission rules", doctor.stdout)

    def test_codex_rules_exact_paths_idempotent_and_taken_back(self):
        self._fake_tools()
        (self.box.home / "plugin" / ".agents" / "plugins").mkdir(parents=True)
        (self.box.home / "plugin" / ".agents" / "plugins" / "marketplace.json").write_text("{}")
        rules = Path(self.box.env["CODEX_HOME"]) / "rules"
        rules.mkdir(parents=True)
        (rules / "default.rules").write_text('prefix_rule(pattern = ["git", "status"])\n')
        _first, nxt, _tell = self.assertStatus(self.client("hosts", "settings"), "OK", 0)
        self.assertIn("outside Codex's sandbox", nxt, "what --apply would add, said only (lane L3)")
        self.assertFalse((rules / "theodore.rules").exists(), "showing them writes nothing")
        self.assertStatus(self.client("hosts", "register"), "OK", 0)
        self.assertFalse((rules / "theodore.rules").exists(), "a plain registration writes no rule")
        self.assertStatus(self.client("hosts", "settings", "--apply"), "OK", 0)
        text = (rules / "theodore.rules").read_text()
        launcher = str(self.box.home / "bin" / ("theodore.cmd" if IS_WINDOWS else "theodore"))
        self.assertIn(f'prefix_rule(pattern = {json.dumps([launcher])}, decision = "allow")', text)
        for line in text.splitlines():
            if line.startswith("prefix_rule"):
                self.assertIn(str(self.box.home), line, "only Theodore's own launchers, by their exact paths")
        self.assertStatus(self.client("hosts", "settings", "--apply"), "OK", 0)
        self.assertEqual((rules / "theodore.rules").read_text(), text, "idempotent")
        self.assertStatus(self.client("hosts", "unregister"), "OK", 0)
        self.assertFalse((rules / "theodore.rules").exists())
        self.assertEqual((rules / "default.rules").read_text(), 'prefix_rule(pattern = ["git", "status"])\n', "other rules untouched")

    def test_a_refused_write_in_codexs_sandbox_names_the_one_approval(self):
        from theodore_client import api
        with mock.patch.dict(os.environ, {"CODEX_SANDBOX": "seatbelt"}):
            status = api.setup_failed("DISK", "x is not writable")
        self.assertIn("outside the sandbox (one approval)", status.next_step)
        self.assertIn("hosts settings --remove", status.next_step)

    # --- Claude Desktop: the local server in the app's configuration file ------------------------------------
    def desktop_config(self, value=None) -> Path:
        folder = (Path(self.box.env["APPDATA"]) / "Claude") if IS_WINDOWS else (self.box.user_home / "Library" / "Application Support" / "Claude")
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "claude_desktop_config.json"
        if value is not None:
            path.write_text(json.dumps(value))
        return path

    @unittest.skipIf(sys.platform.startswith("linux"), "Claude Desktop is published for macOS and Windows")
    def test_claude_desktop_gets_the_local_server_once_and_uninstall_takes_back_only_it(self):
        original = {"preferences": {"sidebarMode": "chat"}, "mcpServers": {"files": {"command": "npx", "args": ["files"]}}}
        path = self.desktop_config(original)
        first, _n, _t = self.assertStatus(self.client("hosts", "register"), "OK", 0)
        self.assertIn("claude-desktop: registered", first)
        written = json.loads(path.read_text())
        entry = written["mcpServers"]["theodore"]
        self.assertEqual(entry["args"][-3:], ["mcp", "--for", "claude-desktop"])
        self.assertIn(str(self.box.home / "bin"), " ".join([entry["command"], *entry["args"]]))
        if not IS_WINDOWS:      # Theodore's stable launcher, which starts its own runtime Python; never a system one
            self.assertEqual([entry["command"], *entry["args"]], [str(self.box.home / "bin" / "theodore"), "mcp", "--for", "claude-desktop"])
        self.assertEqual(written["mcpServers"]["files"], original["mcpServers"]["files"])
        self.assertEqual(written["preferences"], original["preferences"])
        again, _n, _t = self.assertStatus(self.client("hosts", "register"), "OK", 0)
        self.assertIn("claude-desktop: already registered", again)
        self.assertEqual(json.loads(path.read_text()), written, "a second run changes nothing")
        self.assertStatus(self.client("hosts", "unregister"), "OK", 0)
        self.assertEqual(json.loads(path.read_text()), original)

    @unittest.skipIf(sys.platform.startswith("linux"), "Claude Desktop is published for macOS and Windows")
    def test_claude_desktop_an_mcp_servers_object_theodore_created_goes_and_a_users_theodore_entry_stays(self):
        path = self.desktop_config({"preferences": {}})
        self.assertStatus(self.client("hosts", "register"), "OK", 0)
        self.assertStatus(self.client("hosts", "unregister"), "OK", 0)
        self.assertEqual(json.loads(path.read_text()), {"preferences": {}}, "the object Theodore created is gone too")
        mine = {"mcpServers": {"theodore": {"command": "/opt/my/theodore", "args": []}}}
        path.write_text(json.dumps(mine))
        first, _n, _t = self.assertStatus(self.client("hosts", "register"), "OK", 0)
        self.assertIn("did not write", first)
        self.assertStatus(self.client("hosts", "unregister"), "OK", 0)
        self.assertEqual(json.loads(path.read_text()), mine, "never Theodore's to remove")
        path.write_text("{not json")
        first, _n, _t = self.assertStatus(self.client("hosts", "register"), "RETRY", 75)
        self.assertIn("not a valid JSON object", first)
        self.assertEqual(path.read_text(), "{not json")

    @unittest.skipIf(sys.platform.startswith("linux"), "Claude Desktop is published for macOS and Windows")
    def test_claude_desktop_uninstall_takes_back_the_entry(self):
        path = self.desktop_config({"preferences": {}})
        self.assertStatus(self.client("hosts", "register"), "OK", 0)
        self.assertStatus(self.client("uninstall"), "OK", 0)
        self.assertEqual(json.loads(path.read_text()), {"preferences": {}})

    @unittest.skipIf(sys.platform.startswith("linux"), "Claude Desktop is published for macOS and Windows")
    def test_the_apps_chats_get_the_plugin_link_never_a_reopen(self):
        """The app reads its configuration file only when it starts, so its entry reaches the chats only after a reopen;
        Theodore's plugin on the Claude account reaches them at once. Asked about the app's chats, doctor gives the link
        (lane chat-reach, 3 Dec 2026), whenever the app started, and never the quit-and-reopen step (lane L3)."""
        from theodore_client import desktop
        self.desktop_config({"preferences": {}})
        self.ready()
        self.assertStatus(self.client("hosts", "register"), "OK", 0)
        for started in (str(time.time() - 3600), str(time.time() + 60), ""):     # before the entry, after it, not running
            self.box.env["THEODORE_TEST_CLAUDE_APP_STARTED"] = started
            _first, nxt, tell = self.assertStatus(self.client("doctor"), "OK", 0)
            self.assertIn("Only if they ask about the Claude app's chats or Projects, tell them:", nxt, started)
            self.assertIn(desktop.PLUGIN_LINK, nxt, started)
            self.assertNotIn(desktop.PLUGIN_LINK, tell, "said only when asked")
            self.assertNotIn("quitting and opening again", nxt)

    @unittest.skipIf(sys.platform.startswith("linux"), "Claude Desktop is published for macOS and Windows")
    def test_registering_the_claude_app_tells_the_person_what_its_chats_need(self):
        """Installed from the Code tab, a person never pastes the set-up sentence into a chat: `hosts register` gives the
        link that brings Theodore to the app's chats, only when Theodore registered itself in the app (lanes CHATASK,
        chat-reach)."""
        from theodore_client import desktop
        told = ("TELL THE USER: Theodore is registered in the assistants found on this computer. In the Claude app's chats and "
                f"Projects it works while the app is open on this computer, once you add it to your Claude account: {desktop.PLUGIN_LINK}")
        _first, _n, tell = self.assertStatus(self.client("hosts", "register"), "OK", 0)
        self.assertNotIn(desktop.PLUGIN_LINK, tell, "no Claude app on this computer")
        path = self.desktop_config({"preferences": {}})
        result = self.client("hosts", "register")
        self.assertIn("claude-desktop: registered", result.stdout)
        self.assertIn(told, result.stdout)
        again = self.client("hosts", "register")
        self.assertIn("claude-desktop: already registered", again.stdout)
        self.assertIn(told, again.stdout)
        path.write_text(json.dumps({"mcpServers": {"theodore": {"command": "/opt/my/theodore", "args": []}}}))
        self.assertStatus(self.client("hosts", "unregister"), "OK", 0)
        path.write_text(json.dumps({"mcpServers": {"theodore": {"command": "/opt/my/theodore", "args": []}}}))
        theirs = self.client("hosts", "register")
        self.assertIn("did not write", theirs.stdout)
        self.assertNotIn(desktop.PLUGIN_LINK, theirs.stdout, "an entry that is not Theodore's: nothing to say")

    def test_claude_desktop_not_on_this_computer_is_said_and_nothing_is_written(self):
        first, _n, _t = self.assertStatus(self.client("hosts", "register"), "OK", 0)
        self.assertIn("claude-desktop: not found on this computer", first)

    # --- uninstall restores exactly what was there -----------------------------------------------------------
    def settings_file(self, value=None) -> Path:
        path = self.box.user_home / ".claude" / "settings.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        if value is not None:
            path.write_text(json.dumps(value))
        return path

    def registering_tools(self, claude_markets: str = "", codex_markets: str = "") -> Path:
        """claude that adds enabledPlugins to settings.json on install and takes its own entry back on uninstall (leaving
        what it found), codex that creates an empty config.toml on add; both list marketplaces as given."""
        bin_dir = self.box.tmp / "fakebin"
        bin_dir.mkdir(exist_ok=True)
        log = self.box.tmp / "host-calls.log"
        settings = self.settings_file()
        edit = (f'"{sys.executable}" -c "import json,sys,os; p=sys.argv[1]; d=json.load(open(p)) if os.path.exists(p) else {{}}; '
                f'e=d.setdefault(\'enabledPlugins\',{{}}); e.pop(\'theodore@theodore\',None) if sys.argv[2]==\'off\' else e.update({{\'theodore@theodore\':True}}); '
                f'json.dump(d,open(p,\'w\'))" "{settings}"')
        (bin_dir / "claude").write_text(f'#!/bin/sh\necho "claude $*" >> "{log}"\ncase "$*" in\n'
                                        f'"plugin list --json") echo "[]";;\n"plugin marketplace list") echo "{claude_markets}";;\n'
                                        f'"plugin install"*) {edit} on;;\n"plugin uninstall"*) {edit} off;;\nesac\nexit 0\n')
        codex_config = Path(self.box.env["CODEX_HOME"]) / "config.toml"
        (bin_dir / "codex").write_text(f'#!/bin/sh\necho "codex $*" >> "{log}"\ncase "$*" in\n"plugin marketplace list") echo "{codex_markets}";;\n'
                                       f'"plugin add"*) mkdir -p "{codex_config.parent}"; : >> "{codex_config}";;\nesac\nexit 0\n')
        for name in ("claude", "codex"):
            (bin_dir / name).chmod(0o755)
        self.box.env["PATH"] = f"{bin_dir}{os.pathsep}{self.box.env['PATH']}"
        plugin = self.box.home / "plugin"
        (plugin / ".agents" / "plugins").mkdir(parents=True, exist_ok=True)
        (plugin / ".agents" / "plugins" / "marketplace.json").write_text("{}")
        return log

    def test_a_prior_auto_update_false_is_restored_exactly(self):
        self._fake_tools()
        original = {"extraKnownMarketplaces": {"theodore": {"source": {"source": "github", "repo": "me/fork"}, "autoUpdate": False}},
                    "permissions": {"allow": ["Bash(ls)"], "deny": []}, "model": "opus"}
        path = self.settings_file(original)
        self.assertStatus(self.client("hosts", "settings", "--apply"), "OK", 0)
        self.assertIs(json.loads(path.read_text())["extraKnownMarketplaces"]["theodore"]["autoUpdate"], True)
        self.assertStatus(self.client("uninstall"), "OK", 0)
        self.assertEqual(json.loads(path.read_text()), original, "the user's own autoUpdate: false is back")

    def test_an_entry_theodore_created_and_the_user_changed_is_left_and_said(self):
        self._fake_tools()
        path = self.settings_file({"theme": "dark"})
        self.assertStatus(self.client("hosts", "settings", "--apply"), "OK", 0)
        changed = json.loads(path.read_text())
        changed["extraKnownMarketplaces"]["theodore"]["note"] = "mine"
        path.write_text(json.dumps(changed))
        first, _n, _t = self.assertStatus(self.client("uninstall"), "OK", 0)
        self.assertIn("changed after Theodore created it", first)
        after = json.loads(path.read_text())
        self.assertEqual(after["extraKnownMarketplaces"]["theodore"], changed["extraKnownMarketplaces"]["theodore"], "left as it is")
        self.assertNotIn("permissions", after, "Theodore's rules and the keys it created still go")
        self.assertEqual(after["theme"], "dark")

    def test_user_authored_empty_structures_stay_and_a_file_theodore_created_goes(self):
        self._fake_tools()
        authored = {"enabledPlugins": {}, "permissions": {"allow": []}, "extraKnownMarketplaces": {}}
        path = self.settings_file(authored)
        self.assertStatus(self.client("hosts", "settings", "--apply"), "OK", 0)
        self.assertStatus(self.client("hosts", "unregister"), "OK", 0)
        self.assertEqual(json.loads(path.read_text()), authored, "never removes keys or empty structures it did not create")
        path.unlink()
        self.assertStatus(self.client("hosts", "settings", "--apply"), "OK", 0)
        self.assertTrue(path.exists())
        self.assertStatus(self.client("uninstall"), "OK", 0)
        self.assertFalse(path.exists(), "a settings file Theodore created, empty again, goes")

    def test_what_registration_added_goes_and_what_was_there_stays(self):
        log = self.registering_tools()
        path = self.settings_file({"theme": "dark"})
        self.assertStatus(self.client("hosts", "register"), "OK", 0)
        self.assertIn("enabledPlugins", json.loads(path.read_text()))
        self.assertTrue((Path(self.box.env["CODEX_HOME"]) / "config.toml").exists())
        self.assertStatus(self.client("uninstall"), "OK", 0)
        self.assertEqual(json.loads(path.read_text()), {"theme": "dark"}, "the key the registration created goes once empty")
        self.assertFalse((Path(self.box.env["CODEX_HOME"]) / "config.toml").exists(), "the empty config the registration created goes")
        calls = log.read_text().splitlines()
        self.assertIn("claude plugin marketplace remove theodore", calls)
        self.assertIn("codex plugin marketplace remove theodore", calls)

    def test_marketplaces_and_keys_that_were_there_before_are_kept(self):
        log = self.registering_tools(claude_markets="theodore (https://x.test/marketplace.json)", codex_markets="theodore  ~/.theodore/plugin")
        codex_config = Path(self.box.env["CODEX_HOME"]) / "config.toml"
        codex_config.parent.mkdir(parents=True, exist_ok=True)
        codex_config.write_bytes(b"")
        path = self.settings_file({"enabledPlugins": {"other@x": True}})
        self.assertStatus(self.client("hosts", "register"), "OK", 0)
        first, _n, _t = self.assertStatus(self.client("uninstall"), "OK", 0)
        self.assertIn("was there before Theodore and was kept", first)
        calls = log.read_text().splitlines()
        self.assertNotIn("claude plugin marketplace remove theodore", calls)
        self.assertNotIn("codex plugin marketplace remove theodore", calls)
        self.assertIn("claude plugin uninstall theodore@theodore", calls, "the plugin itself is Theodore's and goes")
        self.assertEqual(json.loads(path.read_text()), {"enabledPlugins": {"other@x": True}})
        self.assertTrue(codex_config.exists(), "a config that was there before stays, even empty")

    def test_a_registration_that_was_there_before_is_recorded_as_not_ours_and_kept(self):
        # The plugin was already registered when Theodore's installer ran.
        log = self.registering_tools(claude_markets="theodore (https://x.test/marketplace.json)")
        claude = self.box.tmp / "fakebin" / "claude"
        claude.write_text(claude.read_text().replace('"plugin list --json") echo "[]";;', '"plugin list --json") echo \'[{"id": "theodore@theodore"}]\';;'))
        self.assertStatus(self.client("hosts", "register"), "OK", 0)
        record = json.loads((self.box.home / "state" / "host-settings.json").read_text())
        self.assertIs(record["claude_registered"], False)
        self.assertIs(record["claude_added_marketplace"], False)
        first, _n, _t = self.assertStatus(self.client("uninstall"), "OK", 0)
        self.assertIn("was there before Theodore's installer and was kept", first)
        calls = log.read_text().splitlines()
        self.assertNotIn("claude plugin uninstall theodore@theodore", calls)
        self.assertNotIn("claude plugin marketplace remove theodore", calls)

    def test_a_restored_record_goes_and_never_claims_a_file_the_user_made_later(self):
        # Apply, take back, the user makes their own settings file, apply and take back again.
        self._fake_tools()
        path = self.settings_file()
        self.assertStatus(self.client("hosts", "settings", "--apply"), "OK", 0)
        self.assertStatus(self.client("hosts", "unregister"), "OK", 0)
        self.assertFalse(path.exists(), "the file Theodore created is gone again")
        self.assertFalse((self.box.home / "state" / "host-settings.json").exists(), "the record goes once everything is taken back")
        mine = {"permissions": {"allow": []}, "extraKnownMarketplaces": {}}
        path.write_text(json.dumps(mine))
        self.assertStatus(self.client("hosts", "settings", "--apply"), "OK", 0)
        self.assertStatus(self.client("hosts", "unregister"), "OK", 0)
        self.assertTrue(path.exists(), "the user's own file stays")
        self.assertEqual(json.loads(path.read_text()), mine)

    def test_a_created_file_the_user_rewrote_is_not_deleted(self):
        self._fake_tools()
        path = self.settings_file()
        self.assertStatus(self.client("hosts", "settings", "--apply"), "OK", 0)
        data = json.loads(path.read_text())
        time.sleep(0.05)
        path.write_text(json.dumps(data, indent=4))         # the user's editor rewrote it (same content, a new file)
        self.assertStatus(self.client("hosts", "unregister"), "OK", 0)
        self.assertTrue(path.exists(), "no longer the file Theodore left: it stays, emptied of Theodore's entries")
        self.assertEqual(json.loads(path.read_text()), {})

    def test_not_ours_survives_register_unregister_and_uninstall(self):
        # Pre-existing registrations -> register -> unregister -> register again -> uninstall: the
        # registrations that were there before are never removed, for Claude Code and for Codex.
        log = self.registering_tools(claude_markets="theodore (https://x.test/marketplace.json)", codex_markets="theodore  ~/.theodore/plugin")
        claude = self.box.tmp / "fakebin" / "claude"
        claude.write_text(claude.read_text().replace('"plugin list --json") echo "[]";;', '"plugin list --json") echo \'[{"id": "theodore@theodore"}]\';;'))
        codex = self.box.tmp / "fakebin" / "codex"
        codex.write_text(codex.read_text().replace('case "$*" in\n', 'case "$*" in\n"plugin list") echo "theodore@theodore  enabled";;\n', 1))
        self.assertStatus(self.client("hosts", "register"), "OK", 0)
        self.assertStatus(self.client("hosts", "unregister"), "OK", 0)
        record = json.loads((self.box.home / "state" / "host-settings.json").read_text())
        self.assertEqual(record, {"claude_added_marketplace": False, "claude_registered": False, "codex_added_marketplace": False, "codex_registered": False})
        self.assertStatus(self.client("hosts", "register"), "OK", 0)            # a repeated successful plugin add: still not ours
        self.assertIs(json.loads((self.box.home / "state" / "host-settings.json").read_text())["codex_registered"], False)
        self.assertStatus(self.client("uninstall"), "OK", 0)
        calls = log.read_text().splitlines()
        for removal in ("claude plugin uninstall theodore@theodore", "claude plugin marketplace remove theodore",
                        "codex plugin remove theodore@theodore", "codex plugin marketplace remove theodore"):
            self.assertNotIn(removal, calls)

    def test_a_created_file_the_user_replaced_with_an_empty_one_is_theirs(self):
        # Theodore creates settings, the user replaces them with {}, settings are applied again,
        # then taken back: the user's file stays.
        self._fake_tools()
        path = self.settings_file()
        self.assertStatus(self.client("hosts", "settings", "--apply"), "OK", 0)
        path.unlink()
        path.write_text("{}")
        self.assertStatus(self.client("hosts", "settings", "--apply"), "OK", 0)
        self.assertStatus(self.client("hosts", "unregister"), "OK", 0)
        self.assertTrue(path.exists(), "the user's replacement stays")
        self.assertEqual(json.loads(path.read_text()), {})

    def test_broken_settings_file_is_left_alone(self):
        self._fake_tools()
        settings = self.box.user_home / ".claude" / "settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text("{ not json")
        self.client("hosts", "settings", "--apply")
        self.assertEqual(settings.read_text(), "{ not json")


# A stand-in for Claude Code's and Codex's plugin commands that writes what the real ones write (measured with Claude
# Code 2.1.292 and codex-cli 0.160.1, 2026-11-13): Claude Code's settings.json entries, installed_plugins.json,
# known_marketplaces.json and its plugin copy; Codex's two config.toml tables and its plugin copy.
FAKE_HOST = r'''
import json, os, sys, shutil
name, args = os.path.basename(sys.argv[0]), sys.argv[1:]
with open(os.environ["FAKE_HOST_LOG"], "a") as log:
    log.write(name + " " + " ".join(args) + "\n")
cmd = " ".join(args)
def load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except OSError:
        return default
def save(path, value):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(value, f, indent=2)
if name == "claude":
    base = os.environ["CLAUDE_CONFIG_DIR"]
    settings, plugins = os.path.join(base, "settings.json"), os.path.join(base, "plugins")
    if cmd == "plugin list --json":
        print("[]")
    elif cmd.startswith("plugin install"):
        url = args[args.index("--marketplace") + 1] if "--marketplace" in args else "https://x.test/marketplace.json"
        s = load(settings, {})
        s.setdefault("extraKnownMarketplaces", {})["theodore"] = {"source": {"source": "url", "url": url}}
        s.setdefault("enabledPlugins", {})["theodore@theodore"] = True
        save(settings, s)
        k = load(os.path.join(plugins, "known_marketplaces.json"), {})
        k["theodore"] = {"source": {"source": "url", "url": url}, "installLocation": "x", "lastUpdated": "t"}
        save(os.path.join(plugins, "known_marketplaces.json"), k)
        i = load(os.path.join(plugins, "installed_plugins.json"), {"version": 2, "plugins": {}})
        i["plugins"]["theodore@theodore"] = [{"scope": "user", "version": "0.3.5"}]
        save(os.path.join(plugins, "installed_plugins.json"), i)
        os.makedirs(os.path.join(plugins, "cache", "theodore", "theodore", "0.3.5"), exist_ok=True)
    elif cmd.startswith("plugin uninstall"):
        s = load(settings, {}); s.get("enabledPlugins", {}).pop("theodore@theodore", None); save(settings, s)
        i = load(os.path.join(plugins, "installed_plugins.json"), {"plugins": {}}); i["plugins"].pop("theodore@theodore", None)
        save(os.path.join(plugins, "installed_plugins.json"), i)
    elif cmd.startswith("plugin marketplace remove"):
        s = load(settings, {}); s.get("extraKnownMarketplaces", {}).pop("theodore", None); save(settings, s)
        k = load(os.path.join(plugins, "known_marketplaces.json"), {}); k.pop("theodore", None)
        save(os.path.join(plugins, "known_marketplaces.json"), k)
else:
    base = os.environ["CODEX_HOME"]
    config = os.path.join(base, "config.toml")
    text = open(config).read() if os.path.exists(config) else ""
    if cmd.startswith("plugin marketplace add") and "[marketplaces.theodore]" not in text:
        text += ("\n" if text else "") + '[marketplaces.theodore]\nsource_type = "local"\nsource = "%s"\n' % args[-1]
    elif cmd == "plugin add theodore@theodore" and '[plugins."theodore@theodore"]' not in text:
        text += '\n[plugins."theodore@theodore"]\nenabled = true\n'
        os.makedirs(os.path.join(base, "plugins", "cache", "theodore", "theodore", "0.3.5"), exist_ok=True)
    os.makedirs(base, exist_ok=True)
    open(config, "w").write(text)
'''


class HostsOffPath(ClientCase):
    """Claude Code's Windows installer leaves claude off PATH; npm and nvm leave codex off PATH outside a login shell.
    The uninstall must still take Theodore out of both, and nothing of it may come back by itself."""

    def setUp(self):
        super().setUp()
        self.log = self.box.tmp / "host-calls.log"
        self.box.env["FAKE_HOST_LOG"] = str(self.log)
        self.claude_dir = Path(self.box.env["CLAUDE_CONFIG_DIR"])
        self.codex_config = Path(self.box.env["CODEX_HOME"]) / "config.toml"
        plugin = self.box.home / "plugin"
        (plugin / ".agents" / "plugins").mkdir(parents=True, exist_ok=True)
        (plugin / ".agents" / "plugins" / "marketplace.json").write_text("{}")

    def tools_in(self, folder: Path, names=("claude", "codex")) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        for name in names:
            (folder / name).write_text(f"#!{sys.executable}\n{FAKE_HOST}")
            (folder / name).chmod(0o755)
        return folder

    def calls(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []

    def register_then_lose_the_tools(self, user_settings: str, user_config: str = "") -> None:
        settings = self.claude_dir / "settings.json"
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(user_settings)
        if user_config:
            self.codex_config.parent.mkdir(parents=True, exist_ok=True)
            self.codex_config.write_text(user_config)
        tools = self.tools_in(self.box.tmp / "fakebin")
        path = self.box.env["PATH"]
        self.assertStatus(self.client("hosts", "register", env={"PATH": f"{tools}{os.pathsep}{path}"}), "OK", 0)
        self.assertTrue(json.loads(settings.read_text())["enabledPlugins"]["theodore@theodore"])
        shutil.rmtree(tools)            # claude and codex are nowhere this client can find them

    def test_uninstall_takes_the_registration_back_from_the_files_when_claude_and_codex_cannot_be_found(self):
        user_settings = '{\n  "theme": "dark",\n  "enabledPlugins": {"other@x": true}\n}\n'
        user_config = '# mine\nmodel = "gpt-5"\n\n# my server\n[mcp_servers.docs]\ncommand = "docs"\n'
        self.register_then_lose_the_tools(user_settings, user_config)
        self.assertIn("[marketplaces.theodore]", self.codex_config.read_text())
        before = len(self.calls())
        first, _n, tell = self.assertStatus(self.client("uninstall"), "OK", 0)
        self.assertEqual(len(self.calls()), before, "nothing was run: the tools are gone")
        self.assertIn("claude command was not found, so Theodore took back its registration by editing", first)
        self.assertIn("spacing may differ", first)
        self.assertIn("codex command was not found", first)
        settings = json.loads((self.claude_dir / "settings.json").read_text())
        self.assertEqual(settings, {"theme": "dark", "enabledPlugins": {"other@x": True}}, "only Theodore's entries went")
        self.assertEqual(json.loads((self.claude_dir / "plugins" / "installed_plugins.json").read_text()), {"version": 2, "plugins": {}})
        self.assertEqual(json.loads((self.claude_dir / "plugins" / "known_marketplaces.json").read_text()), {})
        self.assertFalse((self.claude_dir / "plugins" / "cache" / "theodore").exists(), "no copy is left that could start Theodore again")
        self.assertEqual(self.codex_config.read_text(), user_config, "the user's Codex configuration, byte for byte")
        self.assertFalse((Path(self.box.env["CODEX_HOME"]) / "plugins" / "cache" / "theodore").exists())
        self.assertIn("Theodore is uninstalled", tell)

    def test_a_record_from_before_0_3_5_is_taken_back_too(self):
        self.register_then_lose_the_tools('{"theme": "dark"}')
        record_path = self.box.home / "state" / "host-settings.json"
        record = json.loads(record_path.read_text())
        for key in ("claude_entries", "claude_path", "codex_entries", "codex_path"):
            record.pop(key, None)
        record_path.write_text(json.dumps(record, indent=2, sort_keys=True))
        self.assertStatus(self.client("uninstall"), "OK", 0)
        self.assertEqual(json.loads((self.claude_dir / "settings.json").read_text()), {"theme": "dark"})
        self.assertNotIn("theodore", self.codex_config.read_text() if self.codex_config.exists() else "")

    def test_an_entry_changed_since_is_named_and_left(self):
        self.register_then_lose_the_tools('{"theme": "dark"}')
        path = self.claude_dir / "settings.json"
        settings = json.loads(path.read_text())
        settings["enabledPlugins"]["theodore@theodore"] = {"mine": True}
        path.write_text(json.dumps(settings))
        first, _n, tell = self.assertStatus(self.client("uninstall"), "RETRY", 75)
        self.assertIn('enabledPlugins."theodore@theodore"', first)
        self.assertIn(str(path), first)
        self.assertIn("/plugin uninstall theodore@theodore", first)
        self.assertNotIn("Theodore is uninstalled", tell)
        after = json.loads(path.read_text())
        self.assertEqual(after["enabledPlugins"]["theodore@theodore"], {"mine": True}, "never a value Theodore did not write")
        self.assertNotIn("extraKnownMarketplaces", after, "what is still Theodore's goes")

    def test_the_path_recorded_at_registration_is_used_when_the_tool_is_off_path(self):
        tools = self.tools_in(self.box.tmp / "elsewhere")
        self.assertStatus(self.client("hosts", "register", env={"PATH": f"{tools}{os.pathsep}{self.box.env['PATH']}"}), "OK", 0)
        record = json.loads((self.box.home / "state" / "host-settings.json").read_text())
        self.assertEqual(record["claude_path"], str(tools / "claude"))
        self.assertStatus(self.client("uninstall"), "OK", 0)            # PATH without it
        self.assertIn("claude plugin uninstall theodore@theodore", self.calls())
        self.assertIn("codex plugin remove theodore@theodore", self.calls())

    def test_claude_is_found_where_its_installer_puts_it_for_register_doctor_and_uninstall(self):
        self.tools_in(self.box.user_home / ".local" / "bin", names=("claude",))
        self.tools_in(self.box.user_home / ".nvm" / "versions" / "node" / "v24.0.0" / "bin", names=("codex",))
        self.assertStatus(self.client("hosts", "register"), "OK", 0)
        self.assertIn(f"claude plugin install theodore --marketplace {self.api.base}/marketplace.json", self.calls())
        self.assertIn("codex plugin add theodore@theodore", self.calls())
        self.assertTrue((self.claude_dir / "CLAUDE.md").exists(), "the routing line too")
        doctor = self.client("doctor").stdout
        self.assertIn(f"assistant claude: {self.box.user_home / '.local' / 'bin' / 'claude'} (not on PATH", doctor)
        # The command may have started background jobs (the due update check, which starts the packs download). Run from
        # this repository, not from Theodore's folder, they are not Theodore's to stop for uninstall, which leaves them
        # alone (commands._recorded_is_ours); one still writing into state/ while it is removed fails the uninstall.
        self.box.wait_jobs()
        self.assertStatus(self.client("uninstall"), "OK", 0)
        self.assertIn("claude plugin uninstall theodore@theodore", self.calls())
        self.assertIn("claude plugin marketplace remove theodore", self.calls())
        self.assertIn("codex plugin remove theodore@theodore", self.calls())

    def test_register_inside_claude_code_without_its_command_is_not_a_silent_success(self):
        result = self.client("hosts", "register", env={"CLAUDECODE": "1"})
        first, nxt, _t = self.assertStatus(result, "RETRY", 75)
        self.assertIn("claude-code: FAILED (this runs inside Claude Code", first)
        self.assertIn("register by hand", nxt)
        self.assertStatus(self.client("hosts", "register"), "OK", 0)        # elsewhere: no Claude Code is simply not there

    def test_codex_tables_go_without_touching_the_rest_of_the_file(self):
        from theodore_client import commands
        text = ('a = 1\n\n[marketplaces.theodore]\nsource_type = "local"\nsource = "/x"\n\n# about b\n[b]\nc = 2\n'
                '\n[plugins."theodore@theodore"]\nenabled = true\n# trailing note\n')
        self.assertEqual(commands._toml_without(text, {"[marketplaces.theodore]", '[plugins."theodore@theodore"]'}),
                         'a = 1\n\n# about b\n[b]\nc = 2\n\n# trailing note\n')



class BackgroundResume(ClientCase):
    """A background download that stopped before it finished (the computer slept, the user signed out) is started
    again by the next command: the runtime and engine by the setup job, PortableGit by guide, skill and doctor; doctor
    says what is still missing and what will fetch it. Theodore fetches no LibreOffice (Carl's rule, 25 Nov 2026)."""

    DEAD_PID = 2 ** 22 + 12345          # no process has it

    def dead_job(self, name: str, **fields) -> Path:
        path = self.box.home / "state" / "jobs" / f"{name}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"pid": self.DEAD_PID, "phase": "downloading", "percent": 40, "started": int(time.time()) - 600,
                                    "updated": int(time.time()) - 600, **fields}))
        return path

    def test_a_runtime_download_that_died_is_started_again_by_the_next_command(self):
        self.sign_in()
        self.dead_job("setup", phase="downloading runtime")
        self.assertEqual(self.client("status", "--wait", "90").returncode, 0)     # the runtime, then the engine
        self.box.wait_jobs(120)
        self.assertStatus(self.client("status"), "OK", 0)
        self.assertTrue(json.loads(self.client("status", "--json").stdout)["engine"], "the engine came with it")

    def test_a_libreoffice_download_an_earlier_version_left_is_not_started_again_or_named(self):
        self.ready()
        self.dead_job("libreoffice")
        out = self.client("doctor").stdout
        self.assertNotIn("restarted:", out)
        self.assertNotIn("LibreOffice", out)
        self.assertIn("still missing: nothing", out)
        self.assertFalse([r for r in self.api.requests if "LibreOffice" in r["path"]], "nothing fetched")

    def test_a_download_that_never_started_is_not_begun_by_guide_or_doctor(self):
        self.ready()
        self.client("doctor")
        self.client("guide", "deck-design")
        self.assertFalse((self.box.home / "state" / "jobs" / "libreoffice.json").exists())
        self.assertFalse((self.box.home / "state" / "jobs" / "git.json").exists())
        self.assertIn("still missing: nothing", self.client("doctor").stdout)



class AutoUpdate(ClientCase):
    """A release reaches a user with no action of theirs: the first Theodore command of each assistant session checks;
    the plugin's files are updated through the assistant's own command in the background; what changed is said once;
    an assistant that cannot be updated from outside gets one line with its action, once per release."""

    def publish_plugin(self, version: str) -> None:
        doc = {"schema": "theodore-plugin-latest@1", "version": version, "archive": f"theodore-plugin-{version}.tar.gz",
               "sha256": "0" * 64, "size": 1}
        self.api.files["plugin/latest.json"] = json.dumps(self.api.signed(doc)).encode()
        self.box.env["FAKE_CLAUDE_LATEST"] = version     # a fake Claude Code's `plugin update` reaches it

    def fake_claude(self, update_rc: int = 0) -> Path:
        bin_dir = self.box.tmp / "fakebin"
        bin_dir.mkdir(exist_ok=True)
        log = self.box.tmp / "claude-calls.log"
        updated = self.box.tmp / "claude-updated-to"     # what `plugin update` took it to: its list says so after
        (bin_dir / "claude").write_text(f'#!/bin/sh\necho "claude $*" >> "{log}"\ncase "$*" in\n'
                                        f'"plugin list --json") v=0.3.4; [ -f "{updated}" ] && v=$(cat "{updated}"); '
                                        'echo "[{\\"id\\": \\"theodore@theodore\\", \\"version\\": \\"$v\\"}]";;\n'
                                        f'"plugin update theodore@theodore") [ {update_rc} -eq 0 ] || {{ echo "Error: managed settings forbid plugin updates" >&2; exit {update_rc}; }}; '
                                        f'[ -n "$FAKE_CLAUDE_LATEST" ] && printf %s "$FAKE_CLAUDE_LATEST" > "{updated}";;\n'
                                        'esac\nexit 0\n')
        (bin_dir / "claude").chmod(0o755)
        self.box.env["PATH"] = f"{bin_dir}{os.pathsep}{self.box.env['PATH']}"
        return log

    def manifest_calls(self) -> int:
        return len([r for r in self.api.requests if "releases" in r["path"] and "manifest" in r["path"]])

    def test_the_first_command_of_each_session_checks_and_a_repeat_within_the_session_does_not(self):
        self.ready()
        before = self.manifest_calls()
        self.client("skill", "pptx", env={"CLAUDE_CODE_SESSION_ID": "s-1"})
        self.client("skill", "pptx", env={"CLAUDE_CODE_SESSION_ID": "s-1"})
        self.assertEqual(self.manifest_calls(), before + 1, "once in a session (the six-hour floor within it)")
        self.client("skill", "pptx", env={"CLAUDE_CODE_SESSION_ID": "s-2"})
        self.assertEqual(self.manifest_calls(), before + 2, "a new session checks at its first command")

    def test_plugin_files_are_updated_through_claude_code_and_said_once(self):
        log = self.fake_claude()
        self.ready()
        self.publish_plugin("9.9.9")
        env = {"CLAUDE_CODE_SESSION_ID": "s-1", "CLAUDECODE": "1"}
        self.client("skill", "pptx", env=env)
        self.box.wait_jobs()
        calls = log.read_text().splitlines()
        self.assertIn("claude plugin marketplace update theodore", calls)
        self.assertIn("claude plugin update theodore@theodore", calls)
        out = self.client("skill", "deck-design", env=env).stdout.splitlines()
        self.assertEqual(out[0], "THEODORE NOTICE: Theodore updated itself: plugin files 9.9.9, used from your next session. "
                                 "Tell the user once, in one line; it does not stop this task.")
        self.assertNotIn("THEODORE NOTICE", self.client("skill", "deck-design", env=env).stdout, "once")
        self.assertIn("plugin files: last update to 9.9.9: claude-code updated", self.client("doctor", env=env).stdout)

    def test_a_host_that_refuses_gets_one_line_with_its_action_once_per_release_and_doctor_says_why(self):
        self.fake_claude(update_rc=1)
        self.ready()
        self.publish_plugin("9.9.9")
        env = {"CLAUDE_CODE_SESSION_ID": "s-1", "CLAUDECODE": "1"}
        self.client("skill", "pptx", env=env)
        self.box.wait_jobs()
        first = self.client("skill", "deck-design", env=env).stdout.splitlines()[0]
        self.assertTrue(first.startswith("THEODORE NOTICE: Theodore's plugin files on this assistant ("), first)
        self.assertIn("could not be updated automatically (claude plugin update failed: Error: managed settings forbid plugin updates)", first)
        self.assertIn("claude plugin update theodore@theodore", first)
        self.assertNotIn("THEODORE NOTICE", self.client("skill", "deck-design", env=env).stdout, "once per release")
        self.assertIn("plugin files: Theodore's plugin files", self.client("doctor", env=env).stdout)

    def test_a_plugin_update_brings_theodores_copy_every_file_of_the_new_plugin(self):
        """A computer whose copy predates the plugin's agents folder gets it with the next plugin update."""
        self.ready()
        copy = self.box.home / "plugin"
        shutil.copytree(self.box.tree, copy)
        shutil.rmtree(copy / "plugins" / "theodore" / "agents")
        manifest = copy / "plugins" / "theodore" / ".claude-plugin" / "plugin.json"
        manifest.write_text(json.dumps({**json.loads(manifest.read_text()), "version": "0.4.9"}))
        self.box.serve_plugin_archive()
        self.assertEqual(self.client("update", "--plugin-job").returncode, 0)
        self.assertEqual(self.state("state/update.json")["plugin_update"]["hosts"]["theodore"], "updated")
        self.assertEqual((copy / "plugins" / "theodore" / "agents" / "studio.md").read_bytes(),
                         (self.box.plugin / "agents" / "studio.md").read_bytes())

    def test_a_plugin_update_brings_the_stable_launcher_up_to_the_plugins_generation(self):
        """Measured: generation 12 in <home>/bin after an update to a plugin whose launcher is generation 13, because only
        running the plugin's own launcher replaced the stable one, and the hosts run the stable one."""
        self.ready()
        stable = self.box.home / "bin"
        (stable / "theodore").write_text("#!/bin/sh\n# the old stable launcher\n")
        self.box.write_launcher_json(generation=12, into=stable)
        scripts = self.box.plugin / "skills" / "pptx" / "scripts"
        self.box.write_launcher_json(generation=13)
        self.box.serve_plugin_archive()
        self.assertEqual(self.client("update", "--plugin-job").returncode, 0)
        self.assertEqual(json.loads((stable / "launcher.json").read_text())["launcher_generation"], 13)
        for name in ("theodore", "theodore.cmd", "launcher.json"):
            self.assertEqual((stable / name).read_bytes(), (scripts / name).read_bytes(), name)
        self.assertTrue(os.access(stable / "theodore", os.X_OK))
        self.assertEqual(self.state("state/update.json")["plugin_update"]["hosts"]["launcher"], "stable launcher: generation 12 -> 13")

    def test_a_plugin_update_leaves_a_stable_launcher_of_the_same_or_a_newer_generation_alone(self):
        self.ready()
        stable = self.box.home / "bin"
        for generation in (13, 14):
            with self.subTest(generation=generation):
                marker = f"#!/bin/sh\n# the stable launcher, generation {generation}\n"
                (stable / "theodore").write_text(marker)
                self.box.write_launcher_json(generation=generation, into=stable)
                self.box.write_launcher_json(generation=13)
                self.box.serve_plugin_archive()
                self.assertEqual(self.client("update", "--plugin-job").returncode, 0)
                self.assertEqual((stable / "theodore").read_text(), marker)
                self.assertEqual(json.loads((stable / "launcher.json").read_text())["launcher_generation"], generation)
                self.assertNotIn("launcher", self.state("state/update.json")["plugin_update"]["hosts"])

    def test_a_client_update_brings_the_stable_launcher_from_the_calling_plugin(self):
        self.ready()
        stable = self.box.home / "bin"
        self.box.write_launcher_json(generation=12, into=stable)
        self.box.write_launcher_json(generation=13)
        skill = self.box.plugin / "skills" / "pptx"
        unpacked = self.box.home / "client" / "9.9.9"          # already on disk: the switch needs no download
        unpacked.mkdir(parents=True)
        (unpacked / "__main__.py").write_text("")
        result = self.client("update", "--client-job", "9.9.9", "0" * 64, RUNTIME_ID, str(time.time() + 3600), env={"THEODORE_SKILL_DIR": str(skill)})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.box.home / "client" / "current.txt").read_text(), "9.9.9")
        self.assertEqual(json.loads((stable / "launcher.json").read_text())["launcher_generation"], 13)
        self.assertEqual((stable / "theodore").read_bytes(), (skill / "scripts" / "theodore").read_bytes())

    def test_claude_ai_is_never_touched_and_hears_its_update_path_once(self):
        log = self.fake_claude()
        self.ready()
        self.publish_plugin("9.9.9")
        self.client("update", "--check")
        env = {"THEODORE_HOST": "claude-web", "THEODORE_EPHEMERAL": "1"}
        first = self.client("skill", "deck-design", env=env).stdout.splitlines()[0]
        self.assertIn("Plugins > Add > Manage marketplaces > theodore-plugin > ... > Check for updates", first)
        self.assertNotIn("THEODORE NOTICE", self.client("skill", "deck-design", env=env).stdout)
        self.box.wait_jobs()
        self.assertNotIn("plugin update", log.read_text() if log.exists() else "")

    def test_a_client_and_engine_update_is_said_once(self):
        self.ready()
        self.api.publish_engine("2.0.0", engine_zip("2.0.0"))
        self.assertStatus(self.client("update", "--apply"), "OK", 0)
        out = self.client("skill", "deck-design").stdout.splitlines()
        self.assertTrue(out[0].startswith("THEODORE NOTICE: Theodore updated itself: engine 2.0.0"), out[:2])
        self.assertNotIn("THEODORE NOTICE", self.client("skill", "deck-design").stdout)

    def test_two_sessions_starting_together_run_one_job_and_say_it_once(self):
        # ACCEPT-LOCAL2 D-A: session 3 started while session 2's plugin job ran; it ran a second job and the line came twice.
        log = self.fake_claude()
        self.ready()
        self.publish_plugin("9.9.9")
        a, b = {"CLAUDE_CODE_SESSION_ID": "s-a", "CLAUDECODE": "1"}, {"CLAUDE_CODE_SESSION_ID": "s-b", "CLAUDECODE": "1"}
        said = [self.client("skill", "pptx", env=a).stdout,
                self.client("skill", "pptx", env=b).stdout]      # starts while (or right after) a's job runs, on the old files
        self.box.wait_jobs()
        said.append(self.client("skill", "pptx", env={"CLAUDE_CODE_SESSION_ID": "s-c", "CLAUDECODE": "1"}).stdout)
        self.box.wait_jobs()
        self.assertEqual(log.read_text().splitlines().count("claude plugin update theodore@theodore"), 1, "one job per release")
        said += [self.client("skill", "deck-design", env=env).stdout for env in (a, b, a)]
        self.assertEqual(sum(out.count("Theodore updated itself") for out in said), 1, said)

    def test_the_client_and_the_plugin_files_move_in_the_same_first_session(self):
        # The first session's check starts both; the next session runs entirely on the new version and hears one line.
        log = self.fake_claude()
        self.ready()
        self.publish_plugin("9.9.9")
        self.api.publish_client("9.9.9", UpdateApplySays.client_tar(self, "9.9.9"))
        env = {"CLAUDE_CODE_SESSION_ID": "s-1", "CLAUDECODE": "1"}
        self.client("skill", "pptx", env=env)
        self.box.wait_jobs()
        self.assertEqual((self.box.home / "client" / "current.txt").read_text(), "9.9.9")
        self.assertIn("claude plugin update theodore@theodore", log.read_text().splitlines())

    def test_a_current_plugin_hears_nothing(self):
        self.ready()
        self.publish_plugin("0.0.1")
        self.client("update", "--check")
        self.assertNotIn("THEODORE NOTICE", self.client("skill", "deck-design").stdout)
        self.assertNotIn("plugin files:", self.client("doctor").stdout)


@unittest.skipUnless(sys.platform == "darwin", "the disk-image route is macOS only")
class LibreOfficeNotInstalled(ClientCase):
    """Carl's rule (25 November 2026): `tools install libreoffice` fetches nothing; from 0.5.1 it is an unknown tool like
    any other (a usage error naming the one tool, git)."""

    def test_tools_install_libreoffice_fetches_nothing(self):
        self.ready()
        for args in (("tools", "install", "libreoffice"), ("tools", "install", "libreoffice", "--background", "--if-needed"),
                     ("tools", "install", "libreoffice", "--job")):
            first, _n, _tell = self.assertStatus(self.client(*args), "USAGE", 64)
            self.assertIn("The tool is: git.", first, args)
        self.assertFalse([r for r in self.api.requests if "LibreOffice" in r["path"] or "tools/" in r["path"]], "nothing fetched")
        self.assertFalse((self.box.home / "tools" / "libreoffice").exists())
        self.assertFalse((self.box.home / "state" / "jobs" / "libreoffice.json").exists())
        self.assertStatus(self.client("tools", "install", "word"), "USAGE", 64)


class HostTest(ClientCase):
    """What a real install against staging found (hand-back H, "Defects")."""

    PRODUCTION = re.compile(r"(?<![A-Za-z0-9.@-])theodoreand\.ai")

    def gone(self):
        self.assertFalse((self.box.home / "state" / "credentials").exists(), "the credential is deleted")
        self.assertFalse((self.box.home / "state" / "entitlement.json").exists(), "the stored licence is deleted")

    def revoke(self):
        for inst in self.api.installations.values():
            inst["revoked"] = True

    # --- 3: revocation -----------------------------------------------------------------------------------------------
    def test_a_revoked_device_loses_the_pptx_guide_on_its_first_call(self):
        self.ready()
        self.assertEqual(self.client("guide", "pptx").returncode, 0)
        self.revoke()
        result = self.client("guide", "pptx")              # the six-hour update check is not due: the guide still asks
        self.assertStatus(result, "SIGN_IN_REQUIRED", 0)
        self.assertNotIn("=== THEODORE pptx", result.stdout, "no instructions for a revoked device")
        self.gone()
        workspace = self.box.tmp / "ws"
        workspace.mkdir()
        self.assertStatus(self.client("pptx", "start", str(workspace)), "SIGN_IN_REQUIRED", 0)

    def test_an_engine_command_learns_a_revoke_from_its_hourly_background_check(self):
        """Lane EXPOSURE: a device revoked while it stays online and runs only engine commands (no guide call) stopped
        only when its licence expired (up to 7 days). An engine command now starts one detached refresh once the
        licence is an hour old; the command itself never waits for it."""
        self.ready()
        job = self.box.home / "state" / "jobs" / "licence-check.json"
        self.assertEqual(self.client("pptx", "exit", "0").returncode, 0)
        self.box.wait_jobs()
        self.assertFalse(job.exists(), "a licence issued less than an hour ago is not checked")
        self.revoke()
        later = {"THEODORE_TEST_CLOCK_OFFSET": str(2 * 3600)}
        self.assertEqual(self.client("pptx", "exit", "0", env=later).returncode, 0)     # this command runs: nothing waits
        self.box.wait_jobs()
        self.assertEqual(json.loads(job.read_text())["failed"]["cause"], "REFUSED")
        self.gone()
        self.assertStatus(self.client("pptx", "exit", "0", env=later), "SIGN_IN_REQUIRED", 0)

    def test_the_background_licence_check_changes_nothing_offline_and_runs_at_most_once_an_hour(self):
        self.ready()
        job = self.box.home / "state" / "jobs" / "licence-check.json"
        refreshes = self.api.refreshes
        self.api.down = True
        later = {"THEODORE_TEST_CLOCK_OFFSET": str(2 * 3600)}
        self.assertEqual(self.client("pptx", "exit", "0", env=later).returncode, 0)
        self.box.wait_jobs()
        first = json.loads(job.read_text())
        self.assertEqual(first["failed"]["cause"], "NOT_CHECKED")
        self.assertTrue((self.box.home / "state" / "entitlement.json").exists(), "offline: the licence stays")
        self.assertTrue((self.box.home / "state" / "credentials").exists())
        self.api.down = False
        for _ in range(2):
            self.assertEqual(self.client("pptx", "exit", "0", env=later).returncode, 0)
            self.box.wait_jobs()
        self.assertEqual(json.loads(job.read_text())["started"], first["started"], "at most one check an hour")
        self.assertEqual(self.api.refreshes, refreshes)

    def test_every_command_that_learns_of_a_revoke_clears_the_sign_in(self):
        for command in (["update", "--check"], ["update", "--apply"], ["prefs", "list"], ["packs", "install", "--all"],
                        ["report", "--kind", "feedback", "--title", "A title", "--details", "Some details", "--origin", "user_requested"],
                        ["specimen", "cover-01.jpg"], ["guide", "deck-design"], ["guide", "pptx", "--part", "1"]):
            with self.subTest(command=" ".join(command)):
                self.box.close()
                self.box = Sandbox(self.api)
                self.box.install_client_directly()
                self.api.installations.clear()
                self.api.activation_codes.clear()
                self.ready()
                self.revoke()
                work = self.box.tmp / "work"            # a working folder that does not hold the temporary folder (specimens)
                work.mkdir()
                result = self.client(*command, cwd=work)
                self.assertStatus(result, "SIGN_IN_REQUIRED", 0)
                self.gone()
                workspace = self.box.tmp / "ws"
                workspace.mkdir()
                self.assertStatus(self.client("pptx", "start", str(workspace)), "SIGN_IN_REQUIRED", 0)
                self.assertStatus(self.client("guide", "pptx"), "SIGN_IN_REQUIRED", 0)

    def test_a_suspended_account_loses_its_stored_licence_on_any_route(self):
        self.ready()
        self.api.account_state = "suspended"
        self.assertStatus(self.client("update", "--check"), "NO_ENTITLEMENT", 70)
        self.assertFalse((self.box.home / "state" / "entitlement.json").exists())
        self.assertTrue((self.box.home / "state" / "credentials").exists(), "a 403 keeps the device signed in")

    # --- the browser opens only when asked ---------------------------------------------------------------------------------
    def test_only_an_explicit_sign_in_command_opens_the_browser(self):
        opener = self.box.tmp / "fake-browser"
        log = self.box.tmp / "opened.log"
        opener.write_text(f'#!/bin/sh\necho "$1" >> "{log}"\n')
        opener.chmod(0o755)
        env = {"THEODORE_NO_BROWSER": "", "THEODORE_TEST_BROWSER": str(opener)}       # the seam: this program instead of the system's
        for command in (["guide", "pptx"], ["guide", "deck-design"], ["prefs", "list"], ["specimen", "a.jpg"], ["pptx", "version"]):
            self.assertStatus(self.client(*command, env=env), "SIGN_IN_REQUIRED", 0)
        time.sleep(0.5)
        self.assertFalse(log.exists(), "a command other than login opened the browser")
        _first, _nxt, tell = self.assertStatus(self.client("guide", "pptx", env=env), "SIGN_IN_REQUIRED", 0)
        self.assertIn("Please open https://theodoreand.ai/device?code=", tell)
        for command in (["login"], ["login", "--start"], ["login", "--finish"]):      # a sign-in, but no request to open anything
            if command[-1] == "--finish":           # nothing pending: it starts a sign-in
                (self.box.home / "state" / "device.json").unlink()
            _first, nxt, tell = self.assertStatus(self.client(*command, env=env), "SIGN_IN_REQUIRED", 0)
            self.assertIn("/device?code=", nxt)
        time.sleep(0.5)
        self.assertFalse(log.exists(), "only login --open opens the browser")
        _first, _nxt, tell = self.assertStatus(self.client("login", "--open", env=env), "SIGN_IN_REQUIRED", 0)
        # The opener runs detached after the client exits; on a loaded Mac (the 0.5.30 gate under rc.55's native builds,
        # macos-x64 under Rosetta) starting it took over 10 s. A pass returns as soon as it has written; only a fault waits.
        deadline = time.monotonic() + 60
        while not (log.exists() and log.read_text().strip()) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertTrue(log.exists(), "login --open opens the page")
        self.assertIn("/device?code=", log.read_text())
        self.assertIn("I opened a browser page", tell)

    # --- 1: no production host in what a stamped build prints -----------------------------------------------------------------
    def test_texts_name_the_stamped_site(self):
        self.ready()
        outputs = []
        outputs.append(self.client("prefs", "add", "Always use British spelling").stdout)
        outputs.append(self.client("update", "--channel", "beta").stdout)
        outputs.append(self.client("report", "--kind", "bug", "--title", "A title", "--details", "Some details", "--origin", "user_requested").stdout)
        self.api.features = ["deck-design"]
        self.client("logout")
        self.assertStatus(self.client("login", "--code", self.api.issue_activation_code("EFGH-5678")), "OK", 0)
        outputs.append(self.client("guide", "pptx").stdout)                       # the plan has no pptx
        self.api.features = ["pptx", "deck-design"]
        self.api.account_state = "suspended"
        outputs.append(self.client("prefs", "list").stdout)
        self.api.account_state = "active"
        bin_dir = self.box.tmp / "fakebin"
        bin_dir.mkdir()
        (bin_dir / "claude").write_text('#!/bin/sh\ncase "$*" in "plugin list"*) echo "[]"; exit 0;; esac\necho "Error: no" >&2\nexit 1\n')
        (bin_dir / "claude").chmod(0o755)
        outputs.append(self.client("hosts", "register", env={"PATH": f"{bin_dir}{os.pathsep}{self.box.env['PATH']}"}).stdout)
        text = "\n".join(outputs)
        for path in ("/app/preferences", "/app/plan", "/app/reports", "/install"):
            self.assertIn(SITE.split("//")[1] + path, text)
        self.assertEqual(self.PRODUCTION.findall(text), [], text)

    def test_no_client_source_names_the_production_site(self):
        root = Path(__file__).resolve().parents[1] / "client" / "theodore_client"
        for path in sorted(root.glob("*.py")):
            self.assertEqual(self.PRODUCTION.findall(path.read_text()), [], path.name)

    # --- 4: guide sections ------------------------------------------------------------------------------------------------------
    def test_a_section_is_found_by_name_file_or_path_and_a_missing_one_lists_the_others(self):
        self.sign_in()
        self.api.guides["deck-design"][""] = ("# Deck design\n\nRead [craft](references/craft.md) now, then [forms](references/forms.md) "
                                              "and [worked notes](references/worked-notes.md).\n")
        self.api.guides["deck-design"]["craft"] = "## Craft\n\nCRAFT-MARKER see [critique](references/critique.md)\n"
        self.api.guides["deck-design"]["worked-notes"] = "## Notes\n"
        launcher = f'"{self.box.home / "bin" / "theodore"}"'
        for form in ("craft", "craft.md", "references/craft.md", "./references/craft.md", "references/craft"):
            result = self.client("guide", "deck-design", form)
            self.assertEqual(result.returncode, 0, form + result.stdout)
            self.assertIn("CRAFT-MARKER", result.stdout)
            self.assertEqual(result.stdout.splitlines()[4], "--- craft ---")       # after the title and the three opening lines
        self.assertIn(f"[critique](run: {launcher} guide deck-design critique)", self.client("guide", "deck-design", "craft.md").stdout)
        main = self.client("guide", "deck-design").stdout
        self.assertIn(f"Read [craft](run: {launcher} guide deck-design craft) now, then [forms](run: {launcher} guide deck-design forms) "
                      f"and [worked notes](run: {launcher} guide deck-design worked-notes).", main)
        self.assertNotIn("](references/", main)
        for missing in ("enrich", "references/enrich.md"):
            first, nxt, _tell = self.assertStatus(self.client("guide", "deck-design", missing), "USAGE", 64)
            self.assertIn("no section 'enrich'", first)
            self.assertIn("craft, forms, worked-notes", first)
            self.assertIn(f"{launcher} guide deck-design <section>", nxt)
        first, _n, _t = self.assertStatus(self.client("guide", "deck-design", "../../etc/passwd"), "USAGE", 64)
        self.assertIn("craft, forms, worked-notes", first)
        self.assertEqual([r["path"] for r in self.api.requests if "passwd" in r["path"] or ".." in r["path"]], [])

    def test_guide_pptx_section_prints_a_served_section_and_refuses_an_unserved_one_cleanly(self):
        """Lane STUDIO: `guide pptx <section>` reads a section the service serves; a link to a text of the manual is
        the command that prints it (0.4.22). A section neither served nor in the engine is a clean USAGE."""
        self.sign_in()
        self.api.guides["pptx"]["served-part"] = "SERVED-PPTX see [charts](references/pptxgenjs-charts.md)\n"
        result = self.client("guide", "pptx", "served-part")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn(" guide pptx pptxgenjs-charts)", result.stdout)
        self.assertEqual(result.stdout.splitlines()[4], "--- served-part ---")     # after the title and the three opening lines
        before, batches = len(self.api.requests), len(self.api.batches)
        first, nxt, _tell = self.assertStatus(self.client("guide", "pptx", "not-served"), "USAGE", 64)
        self.assertIn("guide pptx has no section 'not-served'.", first)
        self.assertIn("guide pptx for the manual", nxt)
        # contract C6: one request for the section (404), then one for the names offered instead (the index)
        self.assertEqual([r["path"] for r in self.api.requests[before:] if "/guide/" in r["path"]], ["/v1/guide/batch", "/v1/guide/batch"])
        self.assertEqual([[(item["type"], item["skill"], item.get("section")) for item in items] for items in self.api.batches[batches:]],
                         [[("section", "pptx", "not-served")], [("index", "pptx", None)]])
        self.assertStatus(self.client("guide", "pptx", "--license"), "USAGE", 64)

    # --- 5: uninstall with an assistant that never had Theodore ------------------------------------------------------------------
    def test_uninstall_with_codex_never_registered_is_a_clean_removal(self):
        self.ready()
        bin_dir = self.box.tmp / "fakebin"
        bin_dir.mkdir()
        (bin_dir / "codex").write_text('#!/bin/sh\ncase "$*" in\n"plugin remove"*) echo "Error: plugin \'theodore\' is not installed" >&2; exit 1;;\n'
                                       '"plugin marketplace remove"*) echo "Error: marketplace \'theodore\' is not configured or installed" >&2; exit 1;;\nesac\nexit 0\n')
        (bin_dir / "codex").chmod(0o755)
        self.box.env["PATH"] = f"{bin_dir}{os.pathsep}{self.box.env['PATH']}"
        codex_home = Path(self.box.env["CODEX_HOME"])
        (codex_home / "plugins" / "cache" / "theodore").mkdir(parents=True)
        (codex_home / "plugins" / "cache" / "other").mkdir()
        (codex_home / "config.toml").write_bytes(b"")
        settings = Path(self.box.env["CLAUDE_CONFIG_DIR"]) / "settings.json"
        settings.parent.mkdir(parents=True, exist_ok=True)
        authored = {"enabledPlugins": {}, "extraKnownMarketplaces": {}, "permissions": {"allow": []}, "theme": "dark"}
        settings.write_text(json.dumps(authored))
        self.assertStatus(self.client("uninstall"), "OK", 0)
        self.assertFalse((codex_home / "plugins" / "cache" / "theodore").exists(), "Codex's empty cache folder for Theodore goes")
        self.assertTrue((codex_home / "plugins" / "cache" / "other").exists())
        self.assertTrue((codex_home / "config.toml").exists(), "a 0-byte config Theodore did not create stays")
        self.assertEqual(json.loads(settings.read_text()), authored, "empty structures Theodore did not create stay")

    def test_uninstall_keeps_a_codex_config_and_settings_that_hold_something(self):
        self.ready()
        codex_home = Path(self.box.env["CODEX_HOME"])
        (codex_home / "plugins" / "cache" / "theodore" / "kept").mkdir(parents=True)
        (codex_home / "config.toml").write_text("model = 'x'\n")
        settings = Path(self.box.env["CLAUDE_CONFIG_DIR"]) / "settings.json"
        settings.parent.mkdir(parents=True, exist_ok=True)
        kept = {"enabledPlugins": {"a@b": True}, "extraKnownMarketplaces": {"b": {}}, "permissions": {"allow": ["Bash(ls)"], "deny": []}}
        settings.write_text(json.dumps(kept))
        self.assertStatus(self.client("uninstall"), "OK", 0)
        self.assertTrue((codex_home / "plugins" / "cache" / "theodore" / "kept").exists())
        self.assertEqual((codex_home / "config.toml").read_text(), "model = 'x'\n")
        self.assertEqual(json.loads(settings.read_text()), kept)

    def test_what_uninstall_could_not_remove_is_not_sent_to_a_private_page(self):
        self.ready()
        bin_dir = self.box.tmp / "fakebin"
        bin_dir.mkdir()
        (bin_dir / "claude").write_text('#!/bin/sh\ncase "$*" in "plugin uninstall"*) echo "Error: plugin database is locked" >&2; exit 1;; esac\nexit 0\n')
        (bin_dir / "claude").chmod(0o755)
        self.box.env["PATH"] = f"{bin_dir}{os.pathsep}{self.box.env['PATH']}"
        result = self.client("uninstall")
        self.assertStatus(result, "RETRY", 75)
        self.assertNotIn("github.com", result.stdout)
        root = Path(__file__).resolve().parents[1]
        for path in [*sorted((root / "client" / "theodore_client").glob("*.py")), root / "plugins/theodore/skills/pptx/scripts/theodore",
                     root / "plugins/theodore/skills/pptx/scripts/theodore.cmd", root / "install/install.sh", root / "install/install.cmd"]:
            self.assertNotIn("github.com/Theodore-and", path.read_text(encoding="utf-8"), path.name)

    # --- 6: no pack published ----------------------------------------------------------------------------------------------------
    def test_with_no_pack_published_nothing_claims_a_download(self):
        self.api.packs, self.api.pack_files = [], {}
        self.ready()
        none = "no asset packs are published for this channel yet"
        first, nxt, tell = self.assertStatus(self.client("packs", "status"), "OK", 0)
        self.assertIn(none, first)
        self.assertNotIn("packs install", nxt)
        self.assertNotIn("fetching", tell)
        for command in (["packs", "install", "--all"], ["packs", "install", "icons"], ["packs", "install", "--all", "--background"]):
            first, _n, tell = self.assertStatus(self.client(*command), "OK", 0)
            self.assertIn(none, first)
            self.assertNotIn("None", first)
            self.assertNotIn("downloading", first + tell)
        self.box.wait_jobs()
        self.assertFalse(self.state("state/jobs/packs.json").get("failed"), "the background job does not fail on an empty list")
        first, _n, _t = self.assertStatus(self.client("status"), "OK", 0)
        self.assertIn(none, first)
        self.assertNotIn("arriving", first)
        doctor = self.client("doctor")
        self.assertNotIn("still downloading in the background", doctor.stdout)
        self.assertIn(none, doctor.stdout)
        self.api.publish_pack("icons", "1.0.0", pack_zip("icons", "1.0.0"))
        later = {"THEODORE_TEST_CLOCK_OFFSET": str(7 * 3600)}
        self.api.clock_offset = 7 * 3600
        self.assertEqual(self.client("guide", "pptx", env=later).returncode, 0)
        self.box.wait_jobs()
        self.assertEqual(self.state("packs/state.json")["icons"]["status"], "ready", "a pack published later still arrives")
        first, _n, _t = self.assertStatus(self.client("packs", "install", "nonsense"), "USAGE", 64)
        self.assertIn("Packs: icons", first)

    # --- 9, 10: statuses ------------------------------------------------------------------------------------------------------------
    def test_an_automatic_report_prints_three_lines(self):
        self.ready()
        result = self.client("report", "--kind", "bug", "--title", "A title", "--details", "Some details")
        first, nxt, tell = self.assertStatus(result, "OK", 0)
        self.assertIn("automatic report filed", first)
        self.assertIn("nothing", tell)
        self.api.auto_reports = False
        self.client("logout")
        self.assertStatus(self.client("login", "--code", self.api.issue_activation_code("EFGH-5678")), "OK", 0)
        _f, _n, tell = self.assertStatus(self.client("report", "--kind", "bug", "--title", "A title", "--details", "Some details"), "BLOCKED_BY_POLICY", 73)
        self.assertIn("nothing", tell)

    def test_rollback_with_nothing_to_go_back_to_and_channel_are_not_wrong_commands(self):
        self.ready()
        for command, words in ((["update", "--rollback"], "no earlier engine"), (["update", "--channel", "beta"], "belongs to the account")):
            result = self.client(*command)
            first, _nxt, tell = self.assertStatus(result, "OK", 0)
            self.assertIn(words, first)
            self.assertIn("nothing", first)
            self.assertNotIn("wrong command", tell)
        self.assertEqual(self.state("engines/current.json")["version"], self.ENGINE_VERSION)


class Revocation(ClientCase):
    """Whatever command learns that this device was revoked clears the credential and the licence and ends
    with SIGN_IN_REQUIRED 65 and the sign-in block, whatever else happened afterwards; nothing else is printed."""

    LONG = "".join(f"line {i:05d} " + "x" * 80 + "\n" for i in range(400))      # two parts

    def fresh(self):
        self.box.close()
        self.box = Sandbox(self.api)
        self.box.install_client_directly()
        self.api.installations.clear()
        self.api.activation_codes.clear()
        self.api.drop_paths = set()
        self.ready()

    def heartbeat_due(self):
        path = self.box.home / "state" / "update.json"
        state = json.loads(path.read_text())
        state["last_heartbeat"] = 0
        state["last_check"] = state["last_attempt"] = int(time.time())
        path.write_text(json.dumps(state))

    def switch_unknown(self):
        path = self.box.home / "state" / "entitlement.json"
        record = json.loads(path.read_text())
        record.pop("auto_reports", None)
        path.write_text(json.dumps(record))

    def offline_sign_in(self):
        self.api.drop_paths = {"/v1/device/code"}

    def test_every_command_that_contacts_the_service(self):
        report = ["report", "--kind", "bug", "--title", "A title", "--details", "Some details"]
        table = [
            (["update", "--check"], None), (["update", "--apply"], None), (["update", "--reset-state"], None),
            (["prefs", "list"], None), (["prefs", "add", "Use British spelling"], None), (["prefs", "remove", "p1"], None),
            (["packs", "install", "--all"], None), (report + ["--origin", "user_requested"], None),
            (report, self.switch_unknown),                                   # automatic: the licence refresh learns it
            (["specimen", "cover-01.jpg"], None), (["guide", "deck-design"], None), (["guide", "deck-design", "craft"], None),
            (["guide", "pptx"], None), (["guide", "pptx", "--part", "2"], self.heartbeat_due),     # only the heartbeat asks
            (["setup", "--job"], None),
            (["prefs", "list"], self.offline_sign_in),                       # and the new sign-in cannot start
        ]
        self.api.publish_engine("1.0.1", engine_zip("1.0.1", skill_text=self.LONG))
        for command, prepare in table:
            with self.subTest(command=" ".join(command), prepare=getattr(prepare, "__name__", None)):
                self.fresh()
                self.api.specimens = {"cover-01.jpg": JPEG}
                self.api.guides["deck-design"]["craft"] = "## Craft\n"
                if prepare:
                    prepare()
                self.api.revoke_all()
                work = self.box.tmp / "work"            # a working folder that does not hold the temporary folder (specimens)
                work.mkdir()
                result = self.client(*command, cwd=work)
                first, nxt, tell = self.assertStatus(result, "SIGN_IN_REQUIRED", 0)
                self.assertEqual(sum(line.startswith("THEODORE ") for line in result.stdout.splitlines()), 1, result.stdout)
                self.assertNotIn("=== THEODORE", result.stdout, "no guide text once revoked")
                self.assertNotIn(str(self.box.env["TMPDIR"]), result.stdout, "no specimen path once revoked")
                self.assertIn("signed out", first)
                if prepare == self.offline_sign_in:
                    self.assertIn("could not be reached", nxt)
                    self.assertIn("login --start", nxt)
                else:
                    self.assertIn("/device?code=", nxt)
                self.assertFalse((self.box.home / "state" / "credentials").exists(), "the credential is deleted")
                self.assertFalse((self.box.home / "state" / "entitlement.json").exists(), "the stored licence is deleted")
                self.api.drop_paths = set()
                workspace = self.box.tmp / "ws"
                workspace.mkdir()
                self.assertStatus(self.client("pptx", "start", str(workspace)), "SIGN_IN_REQUIRED", 0)


class Environments(ClientCase):
    """A build stamped for another service refuses this folder; printed links come from the
    running build's stamp."""

    def skill(self, **overrides) -> dict:
        folder = self.box.tmp / "other build" / "skills" / "pptx"
        self.box.write_launcher_json(into=folder / "scripts", **overrides)
        return {"THEODORE_SKILL_DIR": str(folder)}

    def test_a_build_of_another_service_refuses_and_uninstall_is_allowed(self):
        self.ready()
        self.assertEqual((self.box.home / "state" / "environment").read_text().strip(), self.api.base)
        env = self.skill(api_base="https://api.staging.example.test")
        for command in (["guide", "pptx"], ["version"], ["prefs", "list"], ["login", "--start"]):
            first, nxt, _tell = self.assertStatus(self.client(*command, env=env), "USAGE", 64)
            self.assertIn("https://api.staging.example.test", first)
            self.assertIn(self.api.base, first)
            self.assertIn("THEODORE_HOME", nxt)
        self.assertEqual(len([r for r in self.api.requests if "staging" in r["path"]]), 0)
        self.assertIn(self.client("uninstall", env=env).returncode, (0, 75))
        self.assertFalse((self.box.home / "engines").exists())

    def test_printed_links_come_from_the_running_build(self):
        self.ready()
        env = self.skill(site_base="https://running-build.example.test")
        _f, nxt, tell = self.assertStatus(self.client("update", "--channel", "beta", env=env), "OK", 0)
        self.assertIn("https://running-build.example.test/app/plan", nxt)
        self.assertIn("running-build.example.test/app/plan", tell)


class Suspension(Revocation):
    """A suspended account (403 account_suspended) goes through the same central handler: every
    command that learns it ends with NO_ENTITLEMENT 70, prints no instructions, and deletes the licence. The credential
    is kept on purpose (the contract's 403: the installation is still valid and a suspension can be lifted)."""

    def test_a_suspended_account_is_told_so_with_no_sign_in_link(self):
        """Lane EXPOSURE: a sign-in cannot help a suspended account, so none is offered; the way out is Theodore."""
        self.fresh()
        self.api.account_state = "suspended"
        work = self.box.tmp / "work"
        work.mkdir()
        result = self.client("guide", "deck-design", cwd=work)
        first, nxt, tell = self.assertStatus(result, "NO_ENTITLEMENT", 70)
        self.assertIn("account is suspended", first)
        self.assertIn("support@theodoreand.ai", tell)
        self.assertNotIn("/device", result.stdout)
        self.assertNotIn("sign-in", tell)
        self.assertIn("do not start a sign-in", nxt)
        self.api.account_state = "active"

    def test_whoami_after_a_plan_refusal_says_the_plan_is_not_active(self):
        """Lane EXPOSURE: before, whoami said "signed in … plan unknown … works offline until 1970-01-01"."""
        self.fresh()
        self.api.account_state = "inactive"
        work = self.box.tmp / "work"
        work.mkdir()
        self.assertStatus(self.client("guide", "deck-design", cwd=work), "NO_ENTITLEMENT", 70)
        result = self.client("whoami")
        first, _nxt, tell = self.assertStatus(result, "NO_ENTITLEMENT", 70)
        self.assertIn("plan is not active", first)
        self.assertNotIn("1970", result.stdout)
        self.api.account_state = "active"
        first, _nxt, _tell = self.assertStatus(self.client("whoami"), "OK", 0)       # the plan is back: the licence comes back
        self.assertIn("plan beta", first)

    def test_whoami_offline_without_a_licence_says_so(self):
        self.fresh()
        (self.box.home / "state" / "entitlement.json").unlink()
        self.api.down = True
        first, _nxt, _tell = self.assertStatus(self.client("whoami"), "OK", 0)
        self.assertIn("no licence is stored", first)
        self.assertNotIn("1970", first)
        self.api.down = False

    def test_every_command_that_contacts_the_service(self):
        report = ["report", "--kind", "bug", "--title", "A title", "--details", "Some details"]
        table = [(["update", "--check"], None), (["prefs", "list"], None), (report + ["--origin", "user_requested"], None),
                 (report, self.switch_unknown), (["guide", "deck-design"], None), (["guide", "pptx"], None),
                 (["guide", "pptx", "--part", "2"], self.heartbeat_due), (["setup", "--job"], None), (["specimen", "cover-01.jpg"], None)]
        self.api.publish_engine("1.0.1", engine_zip("1.0.1", skill_text=self.LONG))
        for command, prepare in table:
            with self.subTest(command=" ".join(command), prepare=getattr(prepare, "__name__", None)):
                self.fresh()
                self.api.specimens = {"cover-01.jpg": JPEG}
                if prepare:
                    prepare()
                self.api.account_state = "suspended"
                work = self.box.tmp / "work"
                work.mkdir()
                result = self.client(*command, cwd=work)
                first, _nxt, _tell = self.assertStatus(result, "NO_ENTITLEMENT", 70)
                self.assertEqual(sum(line.startswith("THEODORE ") for line in result.stdout.splitlines()), 1, result.stdout)
                self.assertNotIn("=== THEODORE", result.stdout, "no instructions after a suspension")
                self.assertIn("suspended", first)
                self.assertTrue((self.box.home / "state" / "credentials").exists(), "the credential is kept: a suspension can be lifted")
                self.assertFalse((self.box.home / "state" / "entitlement.json").exists(), "the stored licence is deleted")
                self.api.account_state = "active"


class Internals(unittest.TestCase):
    def test_ed25519_rfc8032_vectors(self):
        from theodore_client import ed25519
        from fake_api import public_key, sign
        vectors = [
            ("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60", "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a", "",
             "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"),
            ("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb", "3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c", "72",
             "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"),
        ]
        for seed, pub, message, signature in vectors:
            seed_b, pub_b, msg_b, sig_b = bytes.fromhex(seed), bytes.fromhex(pub), bytes.fromhex(message), bytes.fromhex(signature)
            self.assertEqual(public_key(seed_b), pub_b)
            self.assertEqual(sign(seed_b, msg_b), sig_b)
            self.assertTrue(ed25519.verify(pub_b, msg_b, sig_b))
            self.assertFalse(ed25519.verify(pub_b, msg_b + b"x", sig_b))
            self.assertFalse(ed25519.verify(pub_b, msg_b, sig_b[:-1] + bytes([sig_b[-1] ^ 1])))
        self.assertFalse(ed25519.verify(b"\x00" * 31, b"", b"\x00" * 64))

    def test_a_job_record_held_unreadable_past_two_seconds_is_read_again_not_taken_for_an_ended_job(self):
        # release/0.5.0's Windows runtime target (7 suites side by side, 25 Nov): the setup's record, held by another
        # process past read_json's 2 s, read as {} and so as "the job ended"; the setup's wait ended early and a second
        # job started. Read again instead, as long as it is held (Windows), and never taken for an ended job.
        import tempfile
        from pathlib import Path
        from unittest import mock
        from theodore_client import core
        with tempfile.TemporaryDirectory() as tmp:
            job = core.Job.__new__(core.Job)
            job.name, job.path = "setup", Path(tmp) / "setup.json"
            job.path.write_text(json.dumps({"pid": os.getpid(), "phase": "runtime", "percent": 40, "started": int(time.time()),
                                            "image": sys.executable, "created": 123.5}))
            real_read = Path.read_text
            held_until = time.monotonic() + 2.5

            def read_text(path, *args, **kwargs):
                if path == job.path and time.monotonic() < held_until:
                    raise PermissionError(13, "The process cannot access the file because it is being used by another process")
                return real_read(path, *args, **kwargs)
            with mock.patch.object(core, "IS_WINDOWS", True), mock.patch.object(core, "pid_alive", return_value=True), \
                    mock.patch.object(core, "_windows_process_facts", return_value=(sys.executable, 123.5)), \
                    mock.patch.object(Path, "read_text", read_text):
                began = time.monotonic()
                self.assertTrue(job.alive(), "held, then read: the job is running")
                self.assertGreaterEqual(time.monotonic() - began, 2.4, "it was read again until it could be")
                held_until = time.monotonic() + 60
                with mock.patch.object(core.Job, "UNREADABLE_WAIT_S", 0.5):
                    self.assertTrue(job.alive(), "held past the wait: still not taken for an ended job")
                held_until = 0
                job.path.write_text(json.dumps({"pid": 0, "phase": "done", "done": True}))
                self.assertFalse(job.alive(), "a readable record of an ended job: ended, at once")
            job.path.unlink()
            self.assertFalse(job.alive(), "no record: no job")

    def test_pack_detection_for_every_documented_helper(self):
        from theodore_client.install import PACK_HELPERS, packs_in_script
        self.assertEqual(sorted(PACK_HELPERS), ["backgrounds", "flags", "icons", "maps"])
        for name in ("safeIcon", "iconToBase64Png", "getIconMeta", "resolveIconId", "getCatalog"):
            self.assertIn("icons", packs_in_script(f"const x = await {name}('rocket');"), name)
        for name in ("flagToBase64Png", "getFlagMeta", "getFlagCatalog"):
            self.assertEqual(packs_in_script(f"const x = await {name}('ae');"), {"flags"}, name)
        self.assertEqual(packs_in_script("slide.addMap({ country: 'AE' });"), {"maps"})
        for name in ("backgroundToBase64", "getBackgroundMeta", "listBackgrounds"):
            self.assertEqual(packs_in_script(f"const x = {name} ('paper');"), {"backgrounds"}, name)
        # a helper the list does not know yet still counts when its name carries the pack's word
        self.assertEqual(packs_in_script("const x = flagStrip(['ae', 'sa']);"), {"flags"})
        self.assertEqual(packs_in_script("icons.renderIconGrid(slide);"), {"icons"})
        # ordinary JavaScript is not a pack call
        for plain in ("rows.map((r) => r.total)", "const seen = new Map();", "slide.background = { color: 'FFFFFF' };",
                      "const flags = { draft: true }; if (flags.draft) {}", "const iconName = 'rocket';"):
            self.assertEqual(packs_in_script(plain), set(), plain)

    def test_split_parts_gives_the_text_back(self):
        from theodore_client.commands import split_parts
        text = "".join(f"paragraph {i}\n" + "y" * (i * 37 % 900) + "\n\n" for i in range(200)) + "z" * 30000
        parts = split_parts(text, 24000)
        self.assertEqual("".join(parts), text)
        self.assertTrue(all(0 < len(p) <= 24000 for p in parts))
        self.assertEqual(split_parts("short"), ["short"])

    def test_version_order(self):
        from theodore_client.core import version_key
        ordered = ["0.9.0", "1.0.0-rc.2", "1.0.0-rc.3", "1.0.0-rc.10", "1.0.0", "1.0.1", "1.1.0", "2.0.0"]
        self.assertEqual(sorted(ordered[::-1], key=version_key), ordered)

    def test_scrub_removes_bare_script_and_document_names_too(self):
        from theodore_client.commands import scrub
        self.assertEqual(scrub("build failed in Acme Holdings deck.js line 4"), "build failed in [file] line 4")
        self.assertEqual(scrub("cannot open x.pptx"), "cannot open [file]")
        self.assertEqual(scrub("error in Northwind slides.py while reading Board notes.md"), "error in [file] while reading [file]")
        self.assertEqual(scrub("E_LAYOUT: overflow on slide 4 at 12pt (engine 1.4.0)"), "E_LAYOUT: overflow on slide 4 at 12pt (engine 1.4.0)")

    def test_scrub(self):
        from theodore_client.commands import scrub
        text = scrub(r"failed at C:\Users\omar\Decks\Acme Q3.pptx and /home/omar/x.py, mail omar@example.com")
        for leaked in ("omar", "Q3.pptx", "example.com"):
            self.assertNotIn(leaked, text)

    def test_canonical_json_matches_the_contract_vector(self):
        from fake_api import canonical_json
        manifest = {"schema": "theodore-runtime-manifest@1", "runtime_id": "rt-0001", "platform": "darwin", "arch": "arm64",
                    "parts": [{"part": "python", "version": None, "url": "https://dl.theodoreand.ai/runtime/rt-0001/darwin-arm64/python.tar.gz", "sha256": "a" * 64, "size": 123},
                              {"part": "client", "version": "0.1.0", "url": "https://dl.theodoreand.ai/runtime/rt-0001/any/client.tar.xz", "sha256": "b" * 64, "size": 45}],
                    "server_time": "2026-11-09T19:00:00.000Z"}
        self.assertEqual(canonical_json(manifest),
                         '{"arch":"arm64","parts":[{"part":"python","sha256":"' + "a" * 64 + '","size":123,"url":"https://dl.theodoreand.ai/runtime/rt-0001/darwin-arm64/python.tar.gz","version":null},'
                         '{"part":"client","sha256":"' + "b" * 64 + '","size":45,"url":"https://dl.theodoreand.ai/runtime/rt-0001/any/client.tar.xz","version":"0.1.0"}],'
                         '"platform":"darwin","runtime_id":"rt-0001","schema":"theodore-runtime-manifest@1","server_time":"2026-11-09T19:00:00.000Z"}')

    def test_407_is_a_status_code_never_the_digits_of_a_port(self):
        from theodore_client import api
        self.assertEqual(api._network_error(OSError("Tunnel connection failed: 407 Proxy Authentication Required")).cause, "PROXY_AUTH")
        self.assertEqual(api._network_error(OSError("[Errno 61] Connection refused (127.0.0.1:64071)")).cause, "NETWORK")
        self.assertEqual(api._network_error(OSError("http://127.0.0.1:4070/x unreachable")).cause, "NETWORK")

    def test_output_is_utf8_whatever_the_code_page(self):
        import io
        from theodore_client import cli
        raw = io.BytesIO()
        saved = sys.stdout
        wrapper = sys.stdout = io.TextIOWrapper(raw, encoding="cp1252", newline="")       # what a Windows pipe gets
        try:
            cli._utf8_streams()
            sys.stdout.write("a \u2192 b \u2014 c \u0645\u0631\u062d\u0628\u0627\n")
            sys.stdout.flush()
            written = raw.getvalue()
        finally:
            sys.stdout = saved
        # UTF-8 whatever the code page, every character as written, on every platform (0.5.3 and 0.5.4 folded symbols and
        # typographic punctuation to ASCII on Windows, a deck's text included).
        symbols = "a \u2192 b \u2014 c"
        self.assertEqual(written.decode("utf-8"), symbols + " \u0645\u0631\u062d\u0628\u0627\n")
        self.assertEqual(wrapper.encoding, "utf-8")

    def test_exit_codes_are_the_frozen_ones(self):
        from theodore_client.contract import EXIT
        self.assertEqual(EXIT, {"OK": 0, "USAGE": 64, "SIGN_IN_REQUIRED": 65, "SIGN_IN_PENDING": 66, "SETUP_IN_PROGRESS": 67, "SETUP_FAILED": 68,
                                "UNSUPPORTED_PLATFORM": 69, "NO_ENTITLEMENT": 70, "OFFLINE": 71, "UPDATE_REQUIRED": 72, "BLOCKED_BY_POLICY": 73,
                                "CONNECTOR_REQUIRED": 74, "RETRY": 75, "INTERNAL": 78})

    def test_the_set_ups_ordinary_states_exit_zero_unless_the_caller_asks_for_their_code(self):
        from theodore_client.contract import EXIT, PENDING_STATUSES, STATUS_CODES_ENV
        from theodore_client.core import Status
        for name, code in EXIT.items():
            status = Status(name, "a", "b", "c")
            with mock.patch.dict(os.environ):
                os.environ.pop(STATUS_CODES_ENV, None)
                self.assertEqual(status.code, 0 if name in PENDING_STATUSES else code, name)
                os.environ[STATUS_CODES_ENV] = "1"
                self.assertEqual(status.code, code, name)
            self.assertTrue(status.render().startswith(f"THEODORE {name}: a\nNEXT: b"), "the state and its next step are in the text")

    def test_the_service_keeps_no_callers_wish_for_status_codes(self):
        from theodore_client.contract import STATUS_CODES_ENV
        script = ("import os, sys; sys.path.insert(0, sys.argv[1]); from theodore_client import core; from theodore_client.service import context; "
                  "context.install_environ(); print(core.Status('SIGN_IN_REQUIRED', 'a', 'b', 'c').code); "
                  f"ctx = context.CallContext(env={{'{STATUS_CODES_ENV}': '1'}})\n"
                  "with context.entered(ctx): print(core.Status('SIGN_IN_REQUIRED', 'a', 'b', 'c').code)")
        done = subprocess.run([sys.executable, "-c", script, str(CLIENT_DIR)], env={**os.environ, STATUS_CODES_ENV: "1"},
                              capture_output=True, text=True)
        self.assertEqual(done.stdout.split(), ["0", "65"], done.stderr)

    def test_status_is_always_three_single_lines(self):
        from theodore_client.core import Status
        text = Status("RETRY", "a\nb", "c\r\nd", "e\tf").render()
        self.assertEqual(text.splitlines(), ["THEODORE RETRY: a b", "NEXT: c d", "TELL THE USER: e f"])
        # Automatic reports are silent: the third line says there is nothing to tell the user.
        self.assertEqual(Status("OK", "a", "b", None).render().splitlines(), ["THEODORE OK: a", "NEXT: b", "TELL THE USER: nothing; do not mention this to the user."])


if __name__ == "__main__":
    unittest.main()


# --- 0.3.3: the host each assistant is reported as, proxies, cloud sandboxes ------------------------------------------

import http.server         # noqa: E402
import socketserver        # noqa: E402
import threading           # noqa: E402
import urllib.request as _urlreq   # noqa: E402
from unittest import mock  # noqa: E402


class _Proxy(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def _start_proxy(delay: float = 0.0, refuse: bool = False):
    """A local HTTP proxy. `delay`: seconds it waits before each request, as a slow sandbox proxy does. `refuse`: it
    answers CONNECT (and anything else) with 403, as claude.ai's proxy does for a host off its allow list."""
    seen: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _refuse(self):
            body = b"Host not in allowlist\n"
            self.send_response(403, "Forbidden")
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def do_CONNECT(self):
            seen.append(f"CONNECT {self.path}")
            self._refuse()

        def _forward(self):
            seen.append(f"{self.command} {self.path}")
            time.sleep(delay)
            if refuse:
                return self._refuse()
            length = int(self.headers.get("Content-Length") or 0)
            data = self.rfile.read(length) if length else None
            headers = {k: v for k, v in self.headers.items() if k.lower() not in ("proxy-connection", "connection", "host")}
            req = _urlreq.Request(self.path, data=data, method=self.command, headers=headers)
            opener = _urlreq.build_opener(_urlreq.ProxyHandler({}))
            try:
                resp = opener.open(req, timeout=30)
                status, rheaders, body = resp.status, resp.headers, resp.read()
            except _urlreq.HTTPError as exc:     # type: ignore[attr-defined]
                status, rheaders, body = exc.code, exc.headers, exc.read()
            self.send_response(status)
            for k, v in rheaders.items():
                if k.lower() not in ("transfer-encoding", "connection", "content-length"):
                    self.send_header(k, v)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = do_HEAD = _forward

    server = _Proxy(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}", seen


class HostAndCloud(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "client"))
        from theodore_client import core
        self.core = core

    def host(self, env: dict, linux: bool = False, opt_codex: bool = False) -> str:
        real_is_dir, real_isdir = Path.is_dir, os.path.isdir
        absent = ("/opt/codex/runtimes", "/mnt/skills", "/mnt/user-data", "/home/oai")
        # The Codex runtime's folder is asked of os.path (hot.py, which loads no pathlib); the others of Path.
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(sys, "platform", "linux" if linux else "darwin"), \
                mock.patch.object(os.path, "isdir", lambda p: (opt_codex and str(p) == "/opt/codex/runtimes") or
                                  (str(p) not in absent and real_isdir(p))), \
                mock.patch.object(Path, "is_dir", lambda p: (opt_codex and p.as_posix() == "/opt/codex/runtimes") or
                                  (p.as_posix() not in absent and real_is_dir(p))):
            return self.core.host_name()

    def test_each_assistant_is_reported_as_itself(self):
        self.assertEqual(self.host({}), "other")
        # Claude Code on this computer: its Bash tool, a skill's load command and the plugin's MCP server
        self.assertEqual(self.host({"CLAUDECODE": "1", "CLAUDE_CODE_ENTRYPOINT": "cli"}), "claude-code")
        self.assertEqual(self.host({"CLAUDE_CODE_ENTRYPOINT": "sdk-cli"}), "claude-code")
        self.assertEqual(self.host({"CLAUDE_PLUGIN_ROOT": "/x/plugins/cache/theodore/theodore/0.3.3"}), "claude-code")
        # a Claude cloud session (claude.ai chat, Cowork, Claude Code on the web), as CLOUD's inventory shows it
        self.assertEqual(self.host({"CLAUDE_CODE_REMOTE": "true", "CLAUDE_CODE_ENTRYPOINT": "remote_cowork",
                                    "CLAUDE_CODE_SESSION_ORIGIN": "claude_ai_chat", "CLAUDECODE": "1"}, linux=True), "claude-web")
        self.assertEqual(self.host({"CLAUDE_CODE_REMOTE": "true"}, linux=True), "claude-web")
        self.assertEqual(self.host({"CLAUDE_CODE_REMOTE": "false", "CLAUDECODE": "1"}), "claude-code")
        # Codex on this computer: npm and other installs (the variables Codex 0.160.1 sets for the commands it runs)
        self.assertEqual(self.host({"CODEX_MANAGED_BY_NPM": "1", "CODEX_THREAD_ID": "t"}), "codex")
        self.assertEqual(self.host({"CODEX_THREAD_ID": "t", "CODEX_VERSION": "0.160.1"}), "codex")
        # Codex sets CLAUDE_PLUGIN_ROOT for the plugins it runs: a Codex desktop install is Codex (ORGWEB, H5)
        self.assertEqual(self.host({"CLAUDE_PLUGIN_ROOT": "/x/.codex/plugins/theodore", "CODEX_THREAD_ID": "t"}), "codex")
        self.assertEqual(self.host({"CLAUDE_PLUGIN_ROOT": "/p", "CODEX_HOME": "/h", "CLAUDECODE": "1"}), "claude-code")
        # ChatGPT Work / a Codex cloud task: a Codex runtime behind OpenAI's proxy on Linux
        work = {"CODEX_NETWORK_PROXY_ACTIVE": "1", "CODEX_PROXY_CERT": "/usr/local/share/ca-certificates/x.crt", "CODEX_THREAD_ID": "t"}
        self.assertEqual(self.host(work, linux=True), "chatgpt")
        self.assertEqual(self.host({"CODEX_NETWORK_PROXY_ACTIVE": "1"}, linux=True, opt_codex=True), "chatgpt")
        self.assertEqual(self.host({"CODEX_NETWORK_PROXY_ACTIVE": "1", "CODEX_THREAD_ID": "t"}, linux=True), "codex",
                         "a local Codex with its network proxy on is still local without OpenAI's runtime")
        self.assertEqual(self.host({"THEODORE_HOST": "Cowork!", "CLAUDECODE": "1"}), "cowork", "an explicit host wins")
        self.assertEqual(self.core.CLOUD_HOSTS, ("claude-web", "chatgpt"))

    def test_the_plugin_mcp_server_needs_no_host_setting(self):
        # Claude Code 2.1.292 passes CLAUDECODE, CLAUDE_CODE_ENTRYPOINT and CLAUDE_PLUGIN_ROOT to the plugin's MCP
        # server and to a skill's load command (probed in a clean home); .mcp.json sets no THEODORE_HOST, which would
        # hide a cloud session.
        mcp = json.loads((Path(__file__).resolve().parents[1] / "plugins" / "theodore" / ".mcp.json").read_text())
        self.assertNotIn("THEODORE_HOST", json.dumps(mcp))


class ProxiesAndSandboxes(ClientCase):
    def test_a_slow_proxy_is_given_time(self):
        """ChatGPT Work's proxy takes 7 to 10 s to set up each connection; doctor's own wait is 5 s and a heartbeat's
        2 s. Through a proxy the client waits at least PROXIED_MIN_TIMEOUT."""
        self.sign_in()
        self.client("guide", "pptx")
        proxy, url, seen = _start_proxy(delay=6.0)
        self.addCleanup(proxy.shutdown)
        env = {"HTTP_PROXY": url, "http_proxy": url, "NO_PROXY": "", "no_proxy": ""}
        result = self.client("doctor", env=env, timeout=120)
        self.assertIn(f"{self.api.base} reachable", result.stdout)
        self.assertTrue(any("/v1/keys" in line for line in seen), seen)
        # without a proxy the short waits stay short
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "client"))
        from theodore_client import api, proxy as routes
        with mock.patch.dict(os.environ, {"HTTPS_PROXY": url, "https_proxy": url, "NO_PROXY": "", "no_proxy": ""}, clear=True):
            self.assertEqual(api._timeout("https://api.theodoreand.ai/v1/keys", 2.0), api.PROXIED_MIN_TIMEOUT)
            self.assertEqual(api._timeout("https://api.theodoreand.ai/v1/keys", 60.0), 60.0)
        with mock.patch.dict(os.environ, {"HTTPS_PROXY": url, "NO_PROXY": "api.theodoreand.ai"}, clear=True):
            self.assertEqual(api._timeout("https://api.theodoreand.ai/v1/keys", 2.0), 2.0)
        with mock.patch.dict(os.environ, {}, clear=True), mock.patch.object(routes, "route_for", wraps=routes.route_for), mock.patch.object(routes, "_discover", return_value=routes.Route()):
            self.assertEqual(api._timeout("https://api.theodoreand.ai/v1/keys", 2.0), 2.0)

    def test_a_proxy_set_or_removed_after_the_first_request_is_followed(self):
        """urllib fixes an opener's proxies when it is built, and one built with none never asks again. The client kept
        one opener for the life of the process: a service or tool server whose first request found no proxy went
        straight to our hosts past one set later (the system's setting changes when a laptop changes network; in this
        suite a test that named a proxy reached the real API that way), and one that began behind a proxy kept sending
        to it after it was gone. The setting is read for each request, and an opener built again only when it changed."""
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "client"))
        from theodore_client import api, proxy as routes
        proxy, url, seen = _start_proxy()
        self.addCleanup(proxy.shutdown)
        keys = f"{self.api.base}/v1/keys"
        unset = {name: "" for name in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy",
                                       "NO_PROXY", "no_proxy")}
        self.enterContext(mock.patch.object(api, "_OPENERS", {}))
        no_proxy_anywhere = lambda: mock.patch.object(routes, "_discover", return_value=routes.Route())      # noqa: E731

        with mock.patch.dict(os.environ, unset), no_proxy_anywhere():
            self.assertEqual(api.request("GET", keys)[0], 200)      # the process's first request: no proxy
        self.assertEqual(seen, [])
        with mock.patch.dict(os.environ, {**unset, "HTTP_PROXY": url, "http_proxy": url}):
            self.assertEqual(api.request("GET", keys)[0], 200)      # a proxy set since, in the environment: through it
        self.assertEqual(seen, [f"GET {keys}"])
        with mock.patch.dict(os.environ, unset), no_proxy_anywhere():
            self.assertEqual(api.request("GET", keys)[0], 200)      # the proxy gone: straight again, not to where it was
        self.assertEqual(seen, [f"GET {keys}"])
        # The system's own setting (macOS, Windows), which no environment variable carries, and a request that follows
        # no redirect (a download's opener): the same.
        with mock.patch.dict(os.environ, unset), mock.patch.object(routes, "route_for", return_value=routes.Route((url,))):
            self.assertEqual(api.request("GET", keys, redirects=False)[0], 200)
            self.assertEqual(seen, [f"GET {keys}"] * 2)
            self.assertIs(api._opener(False), api._opener(False), "the same setting: the same opener, nothing built")
        with mock.patch.dict(os.environ, unset), no_proxy_anywhere():
            self.assertEqual(api.request("GET", keys, redirects=False)[0], 200)
        self.assertEqual(seen, [f"GET {keys}"] * 2)
        # The other way round, in a process whose first request went through a proxy: once it is gone, straight.
        with mock.patch.object(api, "_OPENERS", {}):
            with mock.patch.dict(os.environ, {**unset, "HTTP_PROXY": url, "http_proxy": url}):
                self.assertEqual(api.request("GET", keys)[0], 200)
            self.assertEqual(seen, [f"GET {keys}"] * 3)
            with mock.patch.dict(os.environ, unset), no_proxy_anywhere():
                self.assertEqual(api.request("GET", keys)[0], 200)
            self.assertEqual(seen, [f"GET {keys}"] * 3, "a proxy that is gone is not used again")

    def test_a_sandbox_proxy_that_refuses_our_hosts_names_the_setting(self):
        """claude.ai's proxy answers CONNECT with 403 for a site off the allow list: in a cloud sandbox the status
        names the setting in Claude and says where ChatGPT has a network; elsewhere it stays the plain network text."""
        proxy, url, seen = _start_proxy(refuse=True)
        self.addCleanup(proxy.shutdown)
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "client"))
        from theodore_client import api
        env = {"HTTPS_PROXY": url, "https_proxy": url, "NO_PROXY": "", "no_proxy": "", "THEODORE_HOME": os.environ.get("THEODORE_HOME", "")}
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaises(api.NetworkError) as caught:
                api.request("GET", "https://api.theodoreand.ai/v1/keys", timeout=5)
        self.assertIn("403", caught.exception.detail)
        self.assertEqual(seen, ["CONNECT api.theodoreand.ai:443"])
        from theodore_client import core
        self.enterContext(mock.patch.object(core, "site_base", lambda: "https://theodoreand.ai"))
        with mock.patch.dict(os.environ, {"THEODORE_EPHEMERAL": "1"}):
            status = api.offline(caught.exception, "sign-in could not start")
            failed = api.setup_failed("NETWORK", f"the plugin could not be downloaded ({caught.exception.detail})")
        self.assertEqual((status.name, failed.name), ("CONNECTOR_REQUIRED", "CONNECTOR_REQUIRED"))
        for s in (status, failed):
            self.assertIn('add theodoreand.ai and *.theodoreand.ai under Settings > Capabilities > Allowed websites', s.tell_user)
            self.assertIn("Work mode", s.tell_user)
            self.assertIn("call the Theodore connector's theodore_begin tool now", s.next_step)
        with mock.patch.dict(os.environ, {"THEODORE_EPHEMERAL": ""}), \
                mock.patch.object(Path, "is_dir", lambda p: False):
            plain = api.offline(caught.exception, "sign-in could not start")
        self.assertNotIn("Allowed websites", plain.tell_user)
        # a sandbox without DNS (ChatGPT's ordinary chat) gets the same text; a plain timeout in a sandbox does not
        with mock.patch.dict(os.environ, {"THEODORE_EPHEMERAL": "1"}):
            self.assertIn("Allowed websites", api.offline(api.NetworkError("[Errno -3] Temporary failure in name resolution"), "x").tell_user)
            self.assertNotIn("Allowed websites", api.offline(api.NetworkError("timed out"), "x").tell_user)

    def test_device_sign_in_in_a_cloud_workspace_explains_the_approval(self):
        result = self.client("login", "--start", env={"THEODORE_EPHEMERAL": "1"})
        _first, nxt, tell = self.assertStatus(result, "SIGN_IN_REQUIRED", 0)
        self.assertIn("this chat's workspace", tell)
        self.assertIn("press Approve", tell)
        # HOSTS2 gap 6: Codex desktop opened the link in its own browser, where the user is not logged in
        self.assertIn("in your usual browser", tell)
        self.assertIn("ask them to open it in the browser where they use Theodore (their usual browser), not in your own browser:", nxt)
        url = re.search(r"not in your own browser: (\S+) \.", nxt).group(1)
        self.assertIn(url, tell)
        plain = self.client("login", "--start")
        self.assertIn("one-time sign-in", status_lines(plain.stdout)[2])


class UpdateApplySays(ClientCase):
    """`update --apply` says what was updated (client, engine, packs) and what was already current (lane accept-local:
    it printed "nothing to update" while the client moved from 0.3.3 to 0.3.4)."""

    def client_tar(self, version: str) -> bytes:
        import io
        import tarfile
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "runtime" / "build"))
        import build_client
        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode="w", format=tarfile.USTAR_FORMAT) as tar:
            for path in build_client.client_files():
                data = path.read_bytes()
                if path.name == "__init__.py" and path.parent.name == "theodore_client":
                    data = re.sub(rb'__version__ = "[^"]+"', f'__version__ = "{version}"'.encode(), data)
                info = tarfile.TarInfo(f"{version}/{path.relative_to(build_client.CLIENT).as_posix()}")
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        return raw.getvalue()

    def test_it_names_the_client_and_engine_it_moved_and_what_was_current(self):
        self.ready()
        first, _n, tell = self.assertStatus(self.client("update", "--apply"), "OK", 0)
        self.assertIn("nothing needed an update; already current: client ", first)
        self.assertIn(f"engine {self.ENGINE_VERSION}", first)
        self.assertIn("asset packs", first)
        self.assertIn("up to date", tell)
        self.api.publish_engine("2.0.0", engine_zip("2.0.0"))
        self.api.publish_client("9.9.9", self.client_tar("9.9.9"))
        first, _n, tell = self.assertStatus(self.client("update", "--apply"), "OK", 0)
        self.assertIn("updated: client 9.9.9 (was ", first)
        self.assertIn(f"engine 2.0.0 (was {self.ENGINE_VERSION})", first)
        self.assertIn("already current: asset packs", first)
        self.assertNotIn("nothing", first)
        self.assertIn("client 9.9.9", tell)


class SlowLinkAndLocks(ClientCase):
    """ACCEPT-RC8 D1: on a slow link the background setup outlives the command that started it, and a command that meets
    the engine lock held by that setup answers a status the assistant can act on, quickly, never INTERNAL."""

    def without_engine(self):
        self.ready()
        shutil.rmtree(self.box.home / "engines")

    def sleeper(self) -> subprocess.Popen:
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        return proc

    def hold_lock(self, name: str) -> None:
        import fcntl
        path = self.box.home / "state" / "lock" / f"{name}.lock"
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(path, "a+")
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.addCleanup(handle.close)

    def test_the_setup_job_is_not_a_child_of_the_command_that_started_it(self):
        # Claude Code stops a command at its time limit with the process tree under it: the job must not be in that tree.
        self.sign_in()
        for part in self.api.runtime["parts"]:
            if part["part"] != "python":
                self.api.dl_delays[part["url"].split("/dl/", 1)[1]] = 6
        command = subprocess.Popen([sys.executable, "-I", str(Path(__file__).resolve().parents[1] / "client"), "setup", "--wait", "60"],
                                   env=self.box.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   cwd=str(self.box.tmp), start_new_session=True)
        self.addCleanup(lambda: command.poll() is None and command.kill())
        job = self.box.home / "state" / "jobs" / "setup.json"
        deadline, pid = time.monotonic() + 20, 0
        while time.monotonic() < deadline and not pid:
            try:
                pid = int(json.loads(job.read_text()).get("pid") or 0)
            except (OSError, ValueError):
                pass
            time.sleep(0.1)
        self.assertTrue(pid, "the setup job started")
        parent = subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        self.assertNotEqual(parent, str(command.pid), "the job is not a child of the command")
        os.killpg(command.pid, signal.SIGKILL)          # the host stops the command and its process group
        command.wait(timeout=10)
        time.sleep(1)
        os.kill(pid, 0)                                 # the job goes on
        self.box.wait_jobs(timeout=120)
        self.assertTrue((self.box.home / "runtime" / RUNTIME_ID / ".ready").exists(), "the runtime arrived after the command was stopped")

    def test_a_guide_that_meets_the_engine_lock_of_the_setup_job_answers_setup_in_progress_quickly(self):
        # ACCEPT-RC8: "THEODORE INTERNAL: the engine could not be installed: another Theodore process holds the update lock"
        # while the background setup was still downloading the engine on a slow link.
        self.without_engine()
        busy = self.sleeper()
        (self.box.home / "state" / "jobs" / "setup.json").write_text(json.dumps(
            {"pid": busy.pid, "phase": "downloading engine 1.0.0-rc.3", "percent": 40, "started": int(time.time())}))
        self.hold_lock("update")                         # the setup job holds the engine lock while it downloads
        began = time.monotonic()
        result = self.client("guide", "pptx", timeout=150)
        took = time.monotonic() - began
        first, nxt, _tell = self.assertStatus(result, "SETUP_IN_PROGRESS", 0)
        self.assertIn("40%", first)
        self.assertIn("run the same command again in 20 seconds", nxt)
        self.assertLess(took, 40, "a held lock is waited for briefly, not for minutes")
        self.assertFalse(_job_alive(self.box.home, "engine-update"), "no second engine download waits behind the setup job's lock")

    def test_an_engine_update_that_gave_up_on_the_lock_is_not_an_internal_error(self):
        self.without_engine()
        jobs = self.box.home / "state" / "jobs"
        (jobs / "engine-update.json").write_text(json.dumps(
            {"pid": 0, "phase": "engine", "failed": {"cause": "RETRY", "detail": "another Theodore process holds the update lock."}}))
        self.api.drop_paths = {"/v1/releases/manifest"}  # the update check cannot reach the service (a slow link)
        result = self.client("guide", "pptx", timeout=150)
        first, nxt, _tell = self.assertStatus(result, "SETUP_IN_PROGRESS", 0)
        self.assertNotIn("INTERNAL", result.stdout)
        self.assertFalse((jobs / "engine-update.json").exists(), "the job that gave up is cleared; the next guide starts it again")
        self.api.drop_paths = set()
        again = self.client("guide", "pptx", timeout=150)
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        self.assertIn("=== THEODORE pptx", again.stdout)

    def test_any_other_failure_of_the_engine_update_is_still_reported(self):
        self.without_engine()
        (self.box.home / "state" / "jobs" / "engine-update.json").write_text(json.dumps(
            {"pid": 0, "phase": "engine", "failed": {"cause": "SELF_TEST", "detail": "the engine failed its self-test"}}))
        self.api.drop_paths = {"/v1/releases/manifest"}
        first, _nxt, _tell = self.assertStatus(self.client("guide", "pptx", timeout=150), "INTERNAL", 78)
        self.assertIn("self-test", first)


def _job_alive(home: Path, name: str) -> bool:
    try:
        state = json.loads((home / "state" / "jobs" / f"{name}.json").read_text())
    except (OSError, ValueError):
        return False
    pid = int(state.get("pid") or 0)
    if state.get("done") or state.get("failed") or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True
