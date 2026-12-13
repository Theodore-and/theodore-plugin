"""Lane PROTECT2: Theodore's licensed files (engine, manual, packs) leave the computer when the service ends its access,
and only then; they come back as on a first install when access is active again."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # also when run as tests.<module>
from support import CLIENT_DIR, IS_WINDOWS, ClientCase, Sandbox, status_lines

sys.path.insert(0, str(CLIENT_DIR))


class Withdrawal(ClientCase):
    ENGINE = None

    def fresh(self):
        self.box.close()
        self.box = Sandbox(self.api)
        self.box.install_client_directly()
        self.api.installations.clear()
        self.api.activation_codes.clear()
        self.api.account_state = "active"
        self.api.fail_with = self.api.fail_raw = None
        self.api.down = False
        self.ready()
        self.assertTrue(self.installed(), "the engine and the packs are installed before the test")
        # What is not Theodore's own, or not the licensed files: these must all survive.
        self.workspace = self.box.tmp / "my decks" / "q3"
        (self.workspace / ".pptx-state").mkdir(parents=True)
        (self.workspace / "deck.pptx").write_bytes(b"the person's deck")
        (self.box.home / "notes.txt").write_text("not Theodore's", encoding="utf-8")
        self.runtime_files = sorted(p.relative_to(self.box.home) for p in (self.box.home / "runtime").rglob("*"))
        self.assertTrue(self.runtime_files)
        self.work = self.box.tmp / "work"
        self.work.mkdir(exist_ok=True)

    def installed(self) -> bool:
        engines = self.box.home / "engines"
        return any(engines.glob("*/.theodore-engine.json")) and (self.box.home / "packs" / "icons").is_dir()

    def assertRemoved(self):
        home = self.box.home
        self.assertFalse((home / "engines").exists(), "the engine folder (with the manual) is removed")
        self.assertFalse((home / "packs").exists(), "the asset packs are removed")
        self.assertFalse(list((home / "staging").glob("engine-*")) if (home / "staging").exists() else [])
        self.assertTrue((home / "state").is_dir(), "the state stays")
        self.assertTrue((home / "logs").is_dir(), "the logs stay")
        self.assertEqual(sorted(p.relative_to(home) for p in (home / "runtime").rglob("*")), self.runtime_files, "the runtime is untouched")
        self.assertEqual((self.workspace / "deck.pptx").read_bytes(), b"the person's deck")
        self.assertEqual((home / "notes.txt").read_text(encoding="utf-8"), "not Theodore's")
        self.assertEqual(json.loads((home / "state" / "withdrawn.json").read_text())["state"], "removed")

    def assertKept(self):
        self.assertTrue(self.installed(), "the engine and the packs stay")
        record = self.box.home / "state" / "withdrawn.json"
        self.assertTrue(not record.exists() or json.loads(record.read_text()).get("state") != "removed")

    # --- the definitive refusals -------------------------------------------------------------------------------------

    def test_a_revoked_installation_loses_the_engine_the_manual_and_the_packs(self):
        for command in (["guide", "deck-design"], ["prefs", "list"], ["update", "--check"]):
            with self.subTest(command=" ".join(command)):
                self.fresh()
                self.api.revoke_all()
                result = self.client(*command, cwd=self.work)
                first, _nxt, _tell = self.assertStatus(result, "SIGN_IN_REQUIRED", 0)
                self.assertIn("removed from this computer as well", first)
                self.assertRemoved()

    def test_an_engine_only_user_loses_them_through_the_hourly_background_check(self):
        self.fresh()
        self.api.revoke_all()
        result = self.client("licence-check")          # what an engine command starts once the licence is an hour old
        self.assertNotIn("Traceback", result.stdout + result.stderr)
        self.assertRemoved()

    def test_a_suspended_account_loses_them_and_gets_them_back_once_access_is_active_again(self):
        self.fresh()
        self.api.account_state = "suspended"
        first, _nxt, _tell = self.assertStatus(self.client("prefs", "list", cwd=self.work), "NO_ENTITLEMENT", 70)
        self.assertIn("removed from this computer as well", first)
        self.assertRemoved()
        self.assertTrue((self.box.home / "state" / "credentials").exists(), "the sign-in stays: a suspension can be lifted")
        self.api.account_state = "active"
        # The next command fetches a licence again; the setup job downloads what is missing, as on a first install.
        self.client("whoami")
        self.box.wait_jobs(120)
        self.assertTrue(self.installed(), "the engine and the packs are back")
        record = json.loads((self.box.home / "state" / "withdrawn.json").read_text())
        self.assertEqual(record["state"], "restored", "the notice is still to be said")

    def test_after_a_restore_the_download_status_says_why_once(self):
        self.fresh()
        self.api.account_state = "inactive"
        self.client("guide", "deck-design", cwd=self.work)
        self.client("whoami")                    # no licence: the refresh says the plan is not active
        self.assertRemoved()
        self.api.account_state = "active"
        self.api.pack_delay = 5.0       # the setup job is still at it when the next command runs
        ws = self.box.tmp / "ws"
        ws.mkdir()
        result = self.client("pptx", "start", str(ws))
        first, _nxt, tell = self.assertStatus(result, "SETUP_IN_PROGRESS", 0)
        self.assertIn("access on this computer is active again", first)
        self.assertIn("downloading it again", tell)
        again = self.client("pptx", "start", str(ws))
        if "THEODORE SETUP_IN_PROGRESS" in again.stdout:
            self.assertNotIn("active again", again.stdout, "said once")
        self.box.wait_jobs(120)
        self.api.pack_delay = 0.0
        self.assertFalse((self.box.home / "state" / "withdrawn.json").exists(), "the record goes once the notice is said")

    def test_a_plan_refusal_on_a_guide_route_alone_removes_nothing(self):
        """403 entitlement_inactive on a guide or sheet route can mean the plan lacks that one skill: only the licence
        refresh's answer says the account has no plan."""
        self.fresh()
        self.client("guide", "deck-design", cwd=self.work)         # the first command after a log in refreshes once
        self.api.account_state = "inactive"
        before = len(self.api.requests)
        result = self.client("guide", "deck-design", cwd=self.work)
        self.assertStatus(result, "NO_ENTITLEMENT", 70)
        self.assertEqual([r["path"] for r in self.api.requests[before:]], ["/v1/guide/deck-design"], "learned on the guide route")
        self.assertKept()
        self.assertStatus(self.client("whoami"), "NO_ENTITLEMENT", 70)          # the licence refresh: definitive
        self.assertRemoved()

    # --- what never removes anything ----------------------------------------------------------------------------------

    def test_no_removal_on_a_network_error_a_5xx_a_malformed_answer_or_another_code(self):
        cases = [
            ("down", lambda: setattr(self.api, "down", True)),
            ("503", lambda: setattr(self.api, "fail_with", (503, "service_disabled"))),
            ("500", lambda: setattr(self.api, "fail_with", (500, "internal_error"))),
            ("429", lambda: setattr(self.api, "fail_with", (429, "rate_limited"))),
            ("401 page", lambda: setattr(self.api, "fail_raw", (401, b"<html>installation_revoked</html>"))),
            ("401 device shape", lambda: setattr(self.api, "fail_raw", (401, b'{"error": "installation_revoked"}'))),
            ("403 page", lambda: setattr(self.api, "fail_raw", (403, b"<html>Forbidden by proxy</html>"))),
            ("401 wrong status", lambda: setattr(self.api, "fail_with", (403, "installation_revoked"))),
            ("unauthenticated", lambda: setattr(self.api, "fail_with", (401, "unauthenticated"))),
            ("forbidden", lambda: setattr(self.api, "fail_with", (403, "forbidden"))),
        ]
        for name, prepare in cases:
            with self.subTest(case=name):
                self.fresh()
                prepare()
                for command in (["whoami"], ["prefs", "list"], ["guide", "deck-design"], ["update", "--check"]):
                    result = self.client(*command, cwd=self.work)
                    self.assertNotIn("Traceback", result.stdout + result.stderr)
                self.assertKept()
                self.api.down, self.api.fail_with, self.api.fail_raw = False, None, None

    def test_an_expired_licence_offline_removes_nothing(self):
        self.fresh()
        self.api.down = True
        offset = {"THEODORE_TEST_CLOCK_OFFSET": str(30 * 86400)}
        result = self.client("pptx", "--help", env=offset)
        self.assertStatus(result, "OFFLINE", 71)
        self.assertKept()

    def test_logout_keeps_every_file(self):
        self.fresh()
        self.assertStatus(self.client("logout"), "OK", 0)
        self.assertKept()
        self.assertFalse((self.box.home / "state" / "withdrawn.json").exists())

    def refused_after(self, logout: bool, pooled: bool):
        """One licence refresh sent with the credential read before (and, with `logout`, released by a logout since),
        through request() or through the kept-alive pool (KEPT: the tool server's and the service's), then the end of
        the command (withdraw.resume). Its error code is printed."""
        send = ("api.KEPT.request('POST', api.url_for('licence_refresh'), bearer=cred['installation_secret'], body=body, timeout=10)"
                if pooled else "api.call_json('licence_refresh', bearer=cred['installation_secret'], body=body, timeout=10)")
        script = ("import sys; sys.path.insert(0, sys.argv[1]);"
                  "from theodore_client import account, api, credentials, withdraw;"
                  "body = {'client_version': '0.0.1'}; cred = credentials.load()\n"
                  + ("account.logout()\n" if logout else "")
                  + f"try:\n {send}\nexcept api.ApiError as e:\n print(e.code)\n"
                  "withdraw.resume()")
        result = subprocess.run([sys.executable, "-c", script, str(CLIENT_DIR)], env=self.box.env, capture_output=True,
                                text=True, timeout=60)
        self.assertEqual(result.stdout.strip(), "installation_revoked", result.stdout + result.stderr)

    def test_a_refusal_of_the_credential_a_logout_just_released_changes_nothing(self):
        """CI of 0.5.10: a sign-in's detached refresh (sign-in-check) sent with the credential a logout released a moment
        before was refused as revoked, and that removed the engine and the packs. The same race, without timing: the
        credential is read, the logout releases it, then the request is sent with it; by request() and by the pool."""
        for pooled in (False, True):
            with self.subTest(pooled=pooled):
                self.fresh()
                self.refused_after(logout=True, pooled=pooled)
                self.assertKept()
                self.assertFalse((self.box.home / "state" / "withdrawn.json").exists(), "no removal is even marked")
                self.assertIn("refusal of a credential this computer no longer holds",
                              (self.box.home / "logs" / "client.log").read_text())

    def test_a_refusal_of_the_credential_still_held_removes_them_as_before(self):
        """The other side of the same check: the stored credential refused, by the same request, still counts."""
        for pooled in (False, True):
            with self.subTest(pooled=pooled):
                self.fresh()
                self.api.revoke_all()
                self.refused_after(logout=False, pooled=pooled)
                self.assertRemoved()

    # --- not while a build runs ---------------------------------------------------------------------------------------

    def hold_engine_run(self) -> tuple[subprocess.Popen, Path]:
        """Another Theodore process in the middle of a build: it holds its engine-run lock until `release` exists."""
        release = self.box.tmp / "release"
        script = ("import sys, time, pathlib; sys.path.insert(0, sys.argv[1]);"
                  "from theodore_client import withdraw;"
                  "cm = withdraw.engine_run(); cm.__enter__(); print('held', flush=True);"
                  "p = pathlib.Path(sys.argv[2])\nwhile not p.exists(): time.sleep(0.05)\ncm.__exit__(None, None, None)")
        holder = subprocess.Popen([sys.executable, "-c", script, str(CLIENT_DIR), str(release)], env=self.box.env,
                                  stdout=subprocess.PIPE, text=True)
        self.assertEqual(holder.stdout.readline().strip(), "held")
        return holder, release

    def test_a_running_build_postpones_the_removal_to_the_next_command(self):
        self.fresh()
        holder, release = self.hold_engine_run()
        try:
            self.api.revoke_all()
            self.assertStatus(self.client("prefs", "list", cwd=self.work), "SIGN_IN_REQUIRED", 0)
            self.assertTrue(self.installed(), "nothing is removed under a running build")
            self.assertEqual(json.loads((self.box.home / "state" / "withdrawn.json").read_text())["state"], "pending")
            self.client("version")
            self.assertTrue(self.installed(), "still running: still postponed")
        finally:
            release.write_text("")
            holder.wait(30)
            holder.stdout.close()
        self.client("version")              # the next command after the build
        self.assertRemoved()

    # --- links ---------------------------------------------------------------------------------------------------------

    def test_links_are_never_followed_out_of_theodores_folder(self):
        self.fresh()
        outside = self.box.tmp / "outside"
        outside.mkdir()
        (outside / "precious.txt").write_text("keep", encoding="utf-8")
        engine = next((self.box.home / "engines").glob("*/.theodore-engine.json")).parent
        os.symlink(outside, engine / "a-link-out", target_is_directory=True)
        os.symlink(outside / "precious.txt", engine / "a-file-link")
        self.api.revoke_all()
        self.assertStatus(self.client("prefs", "list", cwd=self.work), "SIGN_IN_REQUIRED", 0)
        self.assertRemoved()
        self.assertEqual((outside / "precious.txt").read_text(encoding="utf-8"), "keep")

    def test_a_packs_folder_that_is_a_link_is_left_alone(self):
        self.fresh()
        packs = self.box.home / "packs"
        moved = self.box.tmp / "packs elsewhere"
        packs.rename(moved)
        os.symlink(moved, packs, target_is_directory=True)
        self.api.revoke_all()
        self.assertStatus(self.client("prefs", "list", cwd=self.work), "SIGN_IN_REQUIRED", 0)
        self.assertFalse((self.box.home / "engines").exists())
        self.assertTrue((moved / "icons").is_dir(), "nothing is removed through a link")
        self.assertTrue(packs.is_symlink())


class InUse(unittest.TestCase):
    """Windows answers "in use" for a file a process holds open: the removal stays marked and is retried, and the
    command never fails. Simulated on every platform by refusing one deletion."""

    def setUp(self):
        from theodore_client import core
        self.core = core
        self.tmp = Path(tempfile.mkdtemp(prefix="theodore-withdraw-"))
        self.addCleanup(lambda: core.remove_tree(self.tmp))
        self.home = self.tmp / "theodore"
        for rel in ("engines/1.0.0/skills/pptx/SKILL.md", "engines/1.0.0/.theodore-engine.json", "engines/current.json",
                    "packs/icons/a.svg", "packs/state.json", "state/x", "runtime/rt/python"):
            path = self.home / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x", encoding="utf-8")
        self.env = mock.patch.dict(os.environ, {"THEODORE_HOME": str(self.home)})
        self.env.start()
        self.addCleanup(self.env.stop)
        core._HOME = None
        self.addCleanup(setattr, core, "_HOME", None)

    def test_a_file_in_use_is_retried_at_the_next_command(self):
        from theodore_client import withdraw
        withdraw.note_refusal(401, "installation_revoked", "https://api.example/v1/guide/deck-design", True)
        self.assertTrue(withdraw.pending())
        held = self.home / "packs" / "icons" / "a.svg"
        real = os.unlink

        def unlink(path, *args, **kwargs):
            if Path(path) == held:
                raise PermissionError(32, "The process cannot access the file because it is being used by another process")
            return real(path, *args, **kwargs)

        with mock.patch("os.unlink", unlink), mock.patch.object(withdraw.os, "chmod"):
            withdraw.resume()           # never raises
        self.assertTrue(withdraw.pending(), "still marked")
        self.assertTrue(held.exists())
        self.assertFalse((self.home / "engines").exists())
        self.assertFalse((self.home / "packs" / "state.json").exists(), "nothing half-removed still looks installed")
        withdraw.resume()
        self.assertFalse((self.home / "packs").exists())
        self.assertEqual(withdraw.record()["state"], "removed")
        self.assertTrue((self.home / "runtime" / "rt" / "python").exists())
        self.assertTrue((self.home / "state" / "x").exists())

    def test_only_definitive_well_formed_refusals_count(self):
        from theodore_client import withdraw
        refresh, guide = "https://api.example/v1/licence/refresh", "https://api.example/v1/guide/deck-design"
        self.assertTrue(withdraw.definitive(401, "installation_revoked", guide, True))
        self.assertTrue(withdraw.definitive(403, "account_suspended", guide, True))
        self.assertTrue(withdraw.definitive(403, "entitlement_inactive", refresh, True))
        self.assertFalse(withdraw.definitive(403, "entitlement_inactive", guide, True))
        self.assertFalse(withdraw.definitive(401, "installation_revoked", guide, False))
        self.assertFalse(withdraw.definitive(403, "installation_revoked", guide, True))
        for code in ("unauthenticated", "device_proof_invalid", "forbidden", "http_401", "rate_limited"):
            self.assertFalse(withdraw.definitive(401, code, refresh, True), code)

    def test_a_run_in_another_thread_of_this_process_postpones_it(self):
        import threading
        from theodore_client import withdraw
        withdraw.note_refusal(403, "account_suspended", "", True)
        entered, leave = threading.Event(), threading.Event()

        def build():
            with withdraw.engine_run():
                entered.set()
                leave.wait(10)
        thread = threading.Thread(target=build)
        thread.start()
        entered.wait(10)
        withdraw.resume()
        self.assertTrue((self.home / "engines").exists(), "a build in this process holds it off too")
        leave.set()
        thread.join(10)
        withdraw.resume()
        self.assertFalse((self.home / "engines").exists())


class LateAnswers(ClientCase):
    """A person signs out, and in again, while a request of the first sign-in is on its way (its detached licence check,
    slow on a loaded computer). Its answer is about the first sign-in: the new one's credential and licence stay. Found by
    the gate on GitHub's Macs, 13 Dec 2026: the check was refused late, and the new sign-in was gone."""

    def setUp(self):
        super().setUp()
        from theodore_client import core
        self.ready()
        for patch in (mock.patch.dict(os.environ, dict(self.box.env), clear=True), mock.patch.object(core, "_HOME", None),
                      mock.patch.object(core, "_CONFIG", None), mock.patch.object(core, "_REFUSAL", None),
                      mock.patch.object(core.Job, "spawn")):
            patch.start()
            self.addCleanup(patch.stop)
        from theodore_client import credentials
        self.old = credentials.load()

    def sign_in_again(self):
        from theodore_client import account
        account.logout()
        self.assertEqual(account.login_start(link=True).name, "SIGN_IN_REQUIRED")
        self.api.approve_device()
        self.assertEqual(account.login_finish(5, chat=True).name, "OK")

    def meanwhile(self, owner, name: str, act, after: bool = False) -> list:
        """`act` runs once, while the first request sent through owner.name with the old credential is on its way: before
        the service has it, or (`after`) when it has answered. Returns the bearers that were sent."""
        real, sent = getattr(owner, name), []

        def send(*args, **kwargs):
            bearer = kwargs.get("bearer")
            sent.append(bearer)
            first = bearer == self.old["installation_secret"] and sent.count(bearer) == 1
            if first and not after:
                act()
            answer = real(*args, **kwargs)
            if first and after:
                act()
            return answer
        patch = mock.patch.object(owner, name, send)
        patch.start()
        self.addCleanup(patch.stop)
        return sent

    def assertNewSignInKept(self):
        from theodore_client import account, core, credentials
        held = credentials.load()
        self.assertIsNotNone(held, "the new sign-in's credential stays")
        self.assertNotEqual(held["installation_id"], self.old["installation_id"])
        self.assertEqual(account.stored_token()[1].get("iid"), held["installation_id"], "and its own licence")
        self.assertFalse(core.refused())
        return held["installation_secret"]

    def refresh_route(self):
        """device.for_refresh sends its own requests through call_json first; only the refresh itself is held."""
        from theodore_client import api
        real = api.call_json
        box = type("Box", (), {"refresh": staticmethod(lambda **kwargs: real("licence_refresh", **kwargs))})
        patch = mock.patch.object(api, "call_json", lambda route, **kwargs: box.refresh(**kwargs) if route == "licence_refresh"
                                  else real(route, **kwargs))
        patch.start()
        self.addCleanup(patch.stop)
        return box

    def test_a_late_refusal_of_the_old_licence_check_keeps_the_new_sign_in_and_asks_for_it(self):
        from theodore_client import account
        sent = self.meanwhile(self.refresh_route(), "refresh", self.sign_in_again)
        self.assertTrue(account.refresh().get("entitlement_token"))
        self.assertEqual(sent, [self.old["installation_secret"], self.assertNewSignInKept()], "once more, with the new one")

    def test_a_late_licence_of_the_old_sign_in_never_replaces_the_new_ones(self):
        from theodore_client import account
        sent = self.meanwhile(self.refresh_route(), "refresh", self.sign_in_again, after=True)
        account.refresh()
        self.assertEqual(sent, [self.old["installation_secret"], self.assertNewSignInKept()])

    def test_a_late_licence_after_a_logout_is_not_stored_and_turns_nothing_on(self):
        from theodore_client import account, conversations
        self.api.share_conversations = True
        self.meanwhile(self.refresh_route(), "refresh", lambda: (account.logout(), conversations.forget()), after=True)
        account.refresh()
        self.assertEqual(account.stored_token(), (None, {}))
        self.assertFalse(conversations.sharing())

    def test_a_command_refused_for_the_old_sign_in_is_answered_for_the_new_one(self):
        from theodore_client import api, commands
        sent = self.meanwhile(api, "call", self.sign_in_again)
        status, _headers, _raw = commands._api("studio_get", "Studio")                                  # noqa: SLF001
        self.assertEqual(status, 200, "no log-in link for a person who is signed in")
        self.assertEqual(sent[0], self.old["installation_secret"])
        self.assertEqual(sent[-1], self.assertNewSignInKept())

    def test_a_text_refused_for_the_old_sign_in_is_answered_for_the_new_one_and_what_is_held_stays(self):
        from theodore_client import api
        from theodore_client.service import texts
        store = texts.Texts(pool=api.KeptAlive())
        self.addCleanup(store.pool.close)
        sent = self.meanwhile(store.pool, "request", self.sign_in_again)
        with mock.patch.object(store, "forget") as forget:
            status, _headers, _raw = store._send("GET", api.url_for("studio_get"), "Studio")[:3]         # noqa: SLF001
        self.assertEqual(status, 200)
        forget.assert_not_called()
        self.assertEqual(sent, [self.old["installation_secret"], self.assertNewSignInKept()])

    def test_an_item_refused_for_the_old_sign_in_is_asked_again_for_the_new_one(self):
        """A batch is answered whole, its items each with a status: a 403 in it is the account's it was sent for."""
        from theodore_client import api
        from theodore_client.service import texts
        store = texts.Texts(pool=api.KeptAlive())
        self.addCleanup(store.pool.close)
        real, sent = store._read_batch, []                                                               # noqa: SLF001

        def read(*args):
            got = real(*args)
            sent.append(1)
            if len(sent) == 1:
                self.sign_in_again()
                return [texts.Got(403, None, None, code="entitlement_inactive") for _item in got]
            return got
        with mock.patch.object(store, "_read_batch", read), mock.patch.object(store, "forget") as forget:
            got = store.fetch([texts.Item("section", "deck-design", "", "lead", "launcher")], "guide deck-design")
        self.assertEqual([answer.status for answer in got], [200])
        forget.assert_not_called()
        self.assertNewSignInKept()

    def test_a_key_made_for_the_old_sign_in_never_brings_its_credential_back(self):
        from theodore_client import account, credentials, device
        real = device.new_private_key
        for meanwhile, act in (("signed in again", self.sign_in_again), ("signed out", account.logout)):
            with self.subTest(meanwhile=meanwhile):
                bare = {k: v for k, v in credentials.load().items() if k != "device_key"}
                calls = []

                def slow():
                    calls.append(1)
                    if len(calls) == 1:         # the new sign-in makes its own key
                        act()
                    return real()
                with mock.patch.object(device, "new_private_key", slow):
                    self.assertEqual(device.ensure_key(bare), bare)
                if act is account.logout:
                    self.assertIsNone(credentials.load())
                else:
                    self.assertNewSignInKept()

    def test_a_real_revocation_still_ends_the_sign_in_from_every_place(self):
        from theodore_client import account, api, commands, core, credentials
        from theodore_client.service import texts
        store = texts.Texts(pool=api.KeptAlive())
        self.addCleanup(store.pool.close)
        for place, ask in (("refresh", account.refresh), ("command", lambda: commands._api("studio_get", "Studio")),
                           ("texts", lambda: store._send("GET", api.url_for("studio_get"), "Studio"))):     # noqa: SLF001
            with self.subTest(place=place):
                self.assertIsNotNone(credentials.load())
                self.api.revoke_all()
                with self.assertRaises(Exception):
                    ask()
                self.assertIsNone(credentials.load())
                self.assertEqual(account.stored_token(), (None, {}))
                self.assertTrue(core.refused())
                core._REFUSAL = None                                                                     # noqa: SLF001
                self.sign_in_again()


if __name__ == "__main__":
    unittest.main()
