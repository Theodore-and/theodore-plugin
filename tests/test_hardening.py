"""Hardening, in process where the behaviour is a pure function of the client's state: signing keys,
credentials leaving their origin, redirects, pack metadata, persisted restrictions, credential storage."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))     # also when run as tests.<module>
from support import CLIENT_DIR, ROOT  # noqa: E402,F401
from fake_api import b64u, canonical_json, public_key, sign  # noqa: E402

from theodore_client import account, api, core, ed25519  # noqa: E402

SEED = hashlib.sha256(b"hardening test key").digest()
ZERO_X = "A" * 43


@contextlib.contextmanager
def client_home(**config):
    """A scratch THEODORE_HOME with a launcher.json in bin/, and the client's caches pointed at it."""
    tmp = Path(tempfile.mkdtemp(prefix="theodore-hardening-"))
    base = {"api_base": "https://api.example.test", "dl_base": "https://dl.example.test",
            "manifest_key_1_kid": "k1", "manifest_key_1_x": b64u(public_key(SEED))}
    base.update(config)
    (tmp / "bin").mkdir()
    (tmp / "bin" / "launcher.json").write_text(json.dumps(base))
    saved = (core._HOME, core._CONFIG)
    core._HOME, core._CONFIG = core.Home(tmp), None
    try:
        # THEODORE_SERVICE=0: a shell command run in this process (cli._main) runs here, where the test's mocks are,
        # and starts no service in the scratch home (as in the Sandbox's environment).
        with mock.patch.dict(os.environ, {"THEODORE_HOME": str(tmp), "THEODORE_CREDENTIAL_STORE": "file",
                                          "THEODORE_SERVICE": "0"}):
            yield tmp
    finally:
        core._HOME, core._CONFIG = saved
        shutil.rmtree(tmp, ignore_errors=True)


def envelope(manifest: dict, seed: bytes = SEED, kid: str = "k1") -> dict:
    text = canonical_json(manifest)
    return {"manifest": text, "signature": b64u(sign(seed, text.encode("utf-8"))), "kid": kid}


def small_order_forgery() -> tuple[bytes, bytes]:
    """A message and a 'signature' that the all-zero public key accepts unless small-order keys are refused:
    R is the identity, s = 0, and the message is chosen so that h is a multiple of the key's order (4)."""
    zero = b"\x00" * 32
    identity = (1).to_bytes(32, "little")
    for nonce in range(1000):
        message = canonical_json({"schema": "x", "nonce": nonce}).encode()
        h = int.from_bytes(hashlib.sha512(identity + zero + message).digest(), "little") % ed25519.L
        if h % 8 == 0:
            return message, identity + b"\x00" * 32
    raise AssertionError("no forgery found")


class PlaceholderKeys(unittest.TestCase):
    def test_small_order_public_keys_are_refused_by_both_verifiers(self):
        message, signature = small_order_forgery()
        zero = b"\x00" * 32
        # The arithmetic without the guard accepts it: this is the forgery the review found.
        A, R = ed25519.point_decompress(zero), ed25519.point_decompress(signature[:32])
        h = int.from_bytes(hashlib.sha512(signature[:32] + zero + message).digest(), "little") % ed25519.L
        self.assertTrue(ed25519.point_equal(ed25519.point_mul(0, ed25519.G), ed25519.point_add(R, ed25519.point_mul(h, A))))
        self.assertFalse(ed25519.verify(zero, message, signature))
        with mock.patch.dict(sys.modules, {"cryptography": None, "cryptography.exceptions": None,
                                           "cryptography.hazmat.primitives.asymmetric.ed25519": None}):
            self.assertFalse(ed25519.verify(zero, message, signature), "the pure-Python verifier refuses it too")

    def test_a_launcher_json_with_the_placeholder_key_refuses_every_manifest(self):
        message, signature = small_order_forgery()
        forged = {"manifest": message.decode(), "signature": b64u(signature), "kid": "manifest-unset"}
        for config in ({"manifest_key_1_kid": "manifest-unset", "manifest_key_1_x": ZERO_X},
                       {"manifest_key_1_kid": "manifest-unset", "manifest_key_1_x": b64u(public_key(SEED))},
                       {"manifest_key_1_kid": "anything", "manifest_key_1_x": ZERO_X}):
            with client_home(**config):
                self.assertEqual(core.manifest_keys(), {})
                for candidate in (forged, dict(forged, kid=config["manifest_key_1_kid"]),
                                  envelope({"schema": "x"}, kid=config["manifest_key_1_kid"])):
                    with self.assertRaises(core.Status) as caught:
                        account.verify_signed(candidate, "release manifest")
                    self.assertEqual(caught.exception.name, "INTERNAL")
                    self.assertIn("no release signing key", caught.exception.summary)

    def test_a_real_key_beside_a_placeholder_still_works(self):
        with client_home(manifest_key_2_kid="manifest-unset", manifest_key_2_x=ZERO_X):
            self.assertEqual(account.verify_signed(envelope({"schema": "x"}), "test"), {"schema": "x"})
            self.assertEqual(sorted(core.manifest_keys()), ["k1"])


class CredentialBoundary(unittest.TestCase):
    """The installation bearer goes to the configured API origin over HTTPS and nowhere else; no redirect leaves the
    origin it started on or drops to plain HTTP."""

    def setUp(self):
        from fake_api import FakeApi
        self.api = FakeApi().start()
        self.addCleanup(self.api.stop)
        self.api.files["thing.bin"] = b"payload"
        self.sha = hashlib.sha256(b"payload").hexdigest()

    def test_only_the_api_origin_over_https_may_carry_the_bearer(self):
        with client_home(api_base="https://api.example.test"):
            self.assertTrue(api.may_carry_bearer("https://api.example.test/v1/packs/icons/1.0.0"))
            for url in ("http://api.example.test/v1/x", "https://api.example.test:8443/v1/x", "https://dl.example.test/x",
                        "https://attacker.example/v1/x", "https://api.example.test.attacker.example/v1/x", "ftp://api.example.test/x"):
                self.assertFalse(api.may_carry_bearer(url), url)
        with client_home(api_base="http://api.example.test"):
            self.assertFalse(api.may_carry_bearer("http://api.example.test/v1/x"), "plain HTTP never carries it, loopback aside")
        with client_home(api_base=self.api.base):
            self.assertTrue(api.may_carry_bearer(self.api.base + "/v1/x"), "the tests' loopback API over HTTP")
            self.assertFalse(api.may_carry_bearer(self.api.base.replace("127.0.0.1", "localhost") + "/v1/x"))

    def test_a_download_from_another_origin_gets_no_bearer(self):
        with client_home(api_base=self.api.base) as home:
            other = self.api.base.replace("127.0.0.1", "localhost") + "/dl/thing.bin"
            api.download(other, home / "out.bin", sha256=self.sha, bearer="secret-value")
            api.download(self.api.base + "/dl/thing.bin", home / "out2.bin", sha256=self.sha, bearer="secret-value")
        self.assertEqual([r["auth"] for r in self.api.requests if r["path"] == "/dl/thing.bin"], [False, True])

    def test_an_interrupted_download_keeps_its_prefix_and_requests_the_remaining_bytes(self):
        payload = b"payload" * 16384
        sha = hashlib.sha256(payload).hexdigest()
        self.api.files["archive.zip"] = payload
        self.api.dl_stalls["archive.zip"] = (4096, 0.2)
        with client_home(api_base=self.api.base) as home:
            url = self.api.base + "/dl/archive.zip"
            dest = home / "archive.zip"
            partial = home / f"{sha}.part"
            with mock.patch.object(api, "DOWNLOAD_ATTEMPTS", 1), self.assertRaises(api.NetworkError):
                api.download(url, dest, sha256=sha, size=len(payload), resume=True)
            self.assertEqual(partial.read_bytes(), payload[:4096])
            self.assertFalse(dest.exists())
            api.download(url, dest, sha256=sha, size=len(payload), resume=True)
            self.assertEqual(dest.read_bytes(), payload)
            self.assertFalse(partial.exists())
        self.assertEqual(self.api.dl_ranges["archive.zip"], ["bytes=4096-"])

    def test_a_full_response_to_a_range_request_replaces_the_prefix(self):
        payload = b"payload"
        with client_home(api_base=self.api.base) as home:
            partial = home / f"{self.sha}.part"
            partial.write_bytes(b"stale")
            response = io.BytesIO(payload)
            response.status, response.target_url = 200, self.api.base + "/dl/thing.bin"
            response.headers = {"Content-Type": "application/octet-stream", "Content-Length": str(len(payload))}
            dest = home / "thing.bin"
            with mock.patch.object(api, "_exchange", return_value=contextlib.nullcontext(response)) as exchange:
                api.download(response.target_url, dest, sha256=self.sha, size=len(payload), resume=True)
            self.assertEqual(exchange.call_args.args[0].get_header("Range"), "bytes=5-")
            self.assertEqual(dest.read_bytes(), payload)
            self.assertFalse(partial.exists())

    def test_a_redirect_to_another_host_is_refused_and_one_on_the_same_origin_is_followed(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        seen = []
        target = {"location": ""}

        class Redirector(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                seen.append((self.path, bool(self.headers.get("Authorization"))))
                if self.path == "/same":
                    self.send_response(302)
                    self.send_header("Location", "/dl")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                elif self.path == "/dl":
                    self.send_response(200)
                    self.send_header("Content-Length", "7")
                    self.end_headers()
                    self.wfile.write(b"payload")
                else:
                    self.send_response(302)
                    self.send_header("Location", target["location"])
                    self.send_header("Content-Length", "0")
                    self.end_headers()

        server = ThreadingHTTPServer(("127.0.0.1", 0), Redirector)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_address[1]}"
        with client_home(api_base=base) as home:
            api.download(base + "/same", home / "a.bin", sha256=self.sha, bearer="secret-value")
            self.assertEqual(seen, [("/same", True), ("/dl", True)])
            for elsewhere in (self.api.base + "/dl/thing.bin", base.replace("127.0.0.1", "localhost") + "/dl"):
                target["location"] = elsewhere
                with self.assertRaises(api.NetworkError) as caught:
                    api.download(base + "/elsewhere", home / "b.bin", sha256=self.sha, bearer="secret-value")
                self.assertIn("redirect", caught.exception.detail)
                with self.assertRaises(api.NetworkError):
                    api.request("GET", base + "/elsewhere", bearer="secret-value")
        self.assertEqual([r for r in self.api.requests if r["path"] == "/dl/thing.bin"], [], "the other host was never contacted")

    def test_a_redirect_from_https_to_http_is_refused(self):
        handler = api._Redirects()
        request = __import__("urllib.request").request.Request("https://api.example.test/v1/x", headers={"Authorization": "Bearer s"})
        with self.assertRaises(Exception) as caught:
            handler.redirect_request(request, None, 302, "Found", {}, "http://api.example.test/v1/x")
        self.assertIn("redirect", str(caught.exception))


class CredentialStorage(unittest.TestCase):
    def test_a_credential_saved_while_the_keychain_is_locked_wins_over_the_old_keychain_item(self):
        from theodore_client import credentials
        keychain = {"item": json.dumps({"installation_id": "old", "installation_secret": "old-secret"})}
        locked = {"value": True}

        def store(secret):
            if locked["value"]:
                return False
            keychain["item"] = secret
            return True

        with client_home(), mock.patch.dict(os.environ, {"THEODORE_CREDENTIAL_STORE": "keychain"}), \
                mock.patch.object(credentials, "_keychain_store", store), \
                mock.patch.object(credentials, "_keychain_load", lambda: keychain.get("item")), \
                mock.patch.object(credentials, "_keychain_delete", lambda: locked["value"] or keychain.pop("item", None)):
            core.home().ensure()
            self.assertEqual(credentials.store("new", "new-secret"), "file")
            self.assertEqual(credentials.load()["installation_id"], "new", "the newer credential, not the stale keychain item")
            locked["value"] = False                                     # the keychain is unlocked later
            self.assertEqual(credentials.load()["installation_id"], "new")
            self.assertEqual(credentials.store("newer", "newer-secret"), "keychain")
            self.assertFalse((core.home().state / "credentials").exists())
            self.assertEqual(credentials.load()["installation_id"], "newer")

    def test_a_pending_activation_is_kept_until_the_credential_is_stored(self):
        from theodore_client import credentials
        with client_home() as home:
            core.home().ensure()
            pending = home / "state" / "activation.pending"
            bundle = {"installation_id": "i-1", "installation_secret": "s-1", "entitlement_token": "a.b.c"}
            pending.write_text(json.dumps(bundle))
            with mock.patch.object(credentials, "store", side_effect=OSError(28, "No space left on device")):
                with self.assertRaises(OSError):
                    account.import_pending_activation()
            self.assertTrue(pending.exists(), "the only copy of the installation secret survives a full disk")
            account.import_pending_activation()
            self.assertFalse(pending.exists())
            self.assertEqual(credentials.load()["installation_id"], "i-1")


class Restrictions(unittest.TestCase):
    def test_sub_second_order_and_equal_instants(self):
        from theodore_client import install
        base = {"schema": "x", "engine": {"version": "1.0.0", "revoked": []}, "shim_min": None, "min_version": None}
        with client_home():
            core.home().ensure()
            install.save_restrictions({**base, "kill": True, "kill_message": "stop", "server_time": "2026-11-10T12:00:00.900Z"})
            install.save_restrictions({**base, "kill": False, "server_time": "2026-11-10T12:00:00.100Z"})     # older, same second
            self.assertTrue(install.update_state()["restrictions"]["kill"])
            install.save_restrictions({**base, "kill": False, "min_version": "2.0.0", "server_time": "2026-11-10T12:00:00.900Z"})
            rules = install.update_state()["restrictions"]
            self.assertTrue(rules["kill"], "the same instant cannot lift the kill switch")
            self.assertEqual(rules["min_version"], "2.0.0", "and the stricter minimum holds")
            install.save_restrictions({**base, "kill": False, "server_time": "2026-11-10T12:00:01.000Z"})
            self.assertFalse(install.update_state()["restrictions"]["kill"], "a newer document lifts it")


class Round5(unittest.TestCase):
    def test_server_time_is_utc_whatever_the_local_time_zone(self):
        # In a fresh interpreter per zone: TZ is read at start, and not every Python has time.tzset.
        import subprocess
        seen = []
        for zone in ("UTC", "America/New_York", "Asia/Dubai"):
            done = subprocess.run([sys.executable, "-c", "import sys; sys.path.insert(0, sys.argv[1]); from theodore_client import install; "
                                   "print(repr(install._manifest_time('2026-07-01T12:00:00.250Z')))", str(CLIENT_DIR)],
                                  env={**os.environ, "TZ": zone}, capture_output=True, text=True, timeout=60)
            seen.append(float(done.stdout.strip() or "nan"))
        self.assertEqual(seen, [1782907200.25] * 3)

    def test_semantic_version_precedence(self):
        from theodore_client.core import version_key
        ordered = ["1.0.0-alpha", "1.0.0-alpha.1", "1.0.0-alpha.beta", "1.0.0-beta", "1.0.0-beta.2", "1.0.0-beta.11",
                   "1.0.0-rc.1", "1.0.0", "1.0.1-rc.1", "1.0.1", "2.0.0"]
        self.assertEqual(sorted(reversed(ordered), key=version_key), ordered)
        self.assertEqual(version_key("1.0.1+build.5"), version_key("1.0.1"), "build metadata is ignored")
        self.assertGreater(version_key("1.0.1+build"), version_key("1.0.0"))
        self.assertLess(version_key("1.0.0-x-y"), version_key("1.0.0-x-z"), "a hyphen inside an identifier is part of it")

    def test_a_cached_on_switch_is_good_for_an_hour(self):
        from theodore_client import account
        with client_home() as home:
            core.home().ensure()
            account.save_token("a.e30.c", auto_reports=True)
            record = json.loads((home / "state" / "entitlement.json").read_text())
            self.assertEqual(account.automatic_reports()[1], "plan")      # no agent-reports in an empty token
            token = "x." + b64u(json.dumps({"feat": ["agent-reports"], "exp": 9999999999}).encode()) + ".y"
            account.save_token(token, auto_reports=True)
            self.assertEqual(account.automatic_reports(), (True, ""))
            record = json.loads((home / "state" / "entitlement.json").read_text())
            record["auto_reports"]["at"] -= 3601
            (home / "state" / "entitlement.json").write_text(json.dumps(record))
            self.assertEqual(account.automatic_reports(), (False, "unknown"), "an hour-old 'on' must be asked again")


def _iso(epoch: float) -> str:
    import time
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(epoch)) + ".000Z"


class Round6(unittest.TestCase):
    """Activation decided under one lock against the newest accepted document and the floor; a cache 'from the future'."""

    def engine_on_disk(self, version: str) -> dict:
        from theodore_client import install
        entry = {"version": version, "sha256": hashlib.sha256(version.encode()).hexdigest(), "kind": "engine-source"}
        folder = core.home().engines / version
        folder.mkdir(parents=True, exist_ok=True)
        (folder / ".theodore-engine.json").write_text(json.dumps(entry))
        return entry

    def manifest(self, issued: float, entry: dict) -> dict:
        return {"server_time": _iso(issued), "engine": entry}

    def check(self, fetch):
        from theodore_client import install
        with mock.patch.object(install, "fetch_channel_manifest", side_effect=lambda **_: fetch()), \
                mock.patch.object(install, "engine_artifact", side_effect=lambda m: m["engine"]), \
                mock.patch.object(install, "runtime_ready", return_value=True), \
                mock.patch.object(install, "start_packs_job", return_value=False), \
                mock.patch.object(install, "collect_garbage", return_value=[]), \
                mock.patch.object(install.Job, "spawn", side_effect=AssertionError("no download is needed here")):
            return install.check_updates(force=True, wait=0)

    def current(self, version: str) -> None:
        core.write_json(core.home().engines / "current.json", {"version": version})

    def test_two_checks_at_once_never_activate_the_older_document_last(self):
        from theodore_client import install
        with client_home():
            core.home().ensure()
            two, three = self.engine_on_disk("2.0.0"), self.engine_on_disk("3.0.0")
            self.engine_on_disk("1.9.0")
            self.current("1.9.0")                   # both checks see an update to make
            now = core.now()
            older, newer = self.manifest(now - 60, two), self.manifest(now - 1, three)
            activated = []
            real = install.activate_engine
            def recording(version):
                activated.append(version)
                return real(version)

            def after_recording(timeout):
                # check A accepts the 12:00 document; before it activates, check B accepts and applies 12:01
                with mock.patch.object(install, "refresh_plugin_latest"):
                    self.check(lambda: newer)

            with (mock.patch.object(install, "activate_engine", side_effect=recording),
                  mock.patch.object(install, "refresh_plugin_latest", side_effect=after_recording)):
                self.check(lambda: older)
            self.assertEqual(install.current_engine(), "3.0.0", f"activations in order: {activated}")
            self.assertNotEqual(activated[-1:], ["2.0.0"])

    def test_an_older_check_may_activate_only_the_engine_the_newest_document_chose(self):
        # Setup and a guide fetch one after the other: the first to finish its download may hold the older document.
        # It activates the engine only when the newest document names that same engine; any other engine is refused.
        from theodore_client import install
        with client_home(), mock.patch.object(install, "collect_garbage", return_value=[]):
            core.home().ensure()
            two, three = self.engine_on_disk("2.0.0"), self.engine_on_disk("3.0.0")
            now = core.now()
            install.accept_fresh("channel", self.manifest(now - 60, three), "release manifest")
            install.accept_fresh("channel", self.manifest(now - 1, three), "release manifest")
            self.assertFalse(install.activate_checked("2.0.0", now - 60, "test"))
            self.assertIsNone(install.current_engine())
            self.assertTrue(install.activate_checked("3.0.0", now - 60, "test"), "the same engine as the newest document")
            self.assertEqual(install.current_engine(), "3.0.0")
            install.accept_fresh("channel", self.manifest(now, two), "release manifest")       # a newer document rolls back
            self.assertFalse(install.activate_checked("3.0.0", now - 1, "test"))
            self.assertTrue(install.activate_checked("2.0.0", now, "test"))
            self.assertEqual(install.current_engine(), "2.0.0")

    def test_the_comparison_and_the_activation_happen_under_one_lock(self):
        # While another process holds the activate lock, a check can neither compare nor activate; a newer document
        # accepted in that time is what it compares against once the lock is free.
        import threading
        from theodore_client import install
        with client_home():
            core.home().ensure()
            two, three = self.engine_on_disk("2.0.0"), self.engine_on_disk("3.0.0")
            now = core.now()
            install.accept_fresh("channel", self.manifest(now - 60, two), "release manifest")
            answer = []
            worker = threading.Thread(target=lambda: answer.append(install.activate_checked("2.0.0", now - 60, "test")))
            with core.lock(install.UPDATE_LOCK, timeout=10):
                worker.start()
                worker.join(1.0)
                self.assertTrue(worker.is_alive(), "the check must wait for the activate lock")
                self.assertIsNone(install.current_engine())
                install.accept_fresh("channel", self.manifest(now - 1, three), "release manifest")
            worker.join(30)
            self.assertEqual(answer, [False])
            self.assertIsNone(install.current_engine())

    def test_a_pending_engine_below_the_floor_is_never_activated_after_a_reset(self):
        from theodore_client import install
        with client_home():
            core.home().ensure()
            one, two = self.engine_on_disk("1.0.0"), self.engine_on_disk("2.0.0")
            self.current("2.0.0")
            install.save_update_state(pending={"version": "1.0.0", "sha256": one["sha256"]})
            install.reset_update_state("test")
            self.assertFalse(install.update_state().get("pending"), "a reset drops what was waiting to be activated")
            install.save_update_state(pending={"version": "1.0.0", "sha256": one["sha256"]})     # an older client's leftover
            before = float(install.update_state()["floor"]["since"]) - 60
            self.check(lambda: install.accept_fresh("channel", self.manifest(before, one), "release manifest") or self.manifest(before, one))
            self.assertEqual(install.current_engine(), "2.0.0")
            self.assertFalse(install.update_state().get("pending"))

    def test_a_cached_on_switch_from_the_future_is_not_trusted(self):
        with client_home() as home:
            core.home().ensure()
            token = "x." + b64u(json.dumps({"feat": ["agent-reports"], "exp": 9999999999}).encode()) + ".y"
            account.save_token(token, auto_reports=True)
            record = json.loads((home / "state" / "entitlement.json").read_text())
            record["auto_reports"]["at"] += 86400          # cached while the clock was a day fast, then corrected
            (home / "state" / "entitlement.json").write_text(json.dumps(record))
            self.assertEqual(account.automatic_reports(), (False, "unknown"))


class Specimens(unittest.TestCase):
    """Deck-design specimen sheets: online on every call (contract C6), as files only for a shell, in the session's own
    private folder in Theodore's work folder (<home>/work/scratch/sheets/<session>/). In process, so it also runs on
    Windows (the client suite against the fake server runs on macOS and Linux)."""

    JPEG = b"\xff\xd8\xff\xe0 sheet \xff\xd9"

    @contextlib.contextmanager
    def temp(self):
        from theodore_client import specimens
        root = Path(tempfile.mkdtemp(prefix="theodore-hardening-tmp-")).resolve()
        work = Path(tempfile.mkdtemp(prefix="theodore-hardening-cwd-")).resolve()
        before = os.getcwd()
        os.chdir(work)          # the runner's temporary folder may lie inside its working folder, which is never used
        try:
            with mock.patch.object(specimens, "roots", return_value=[root]):
                yield root
        finally:
            os.chdir(before)
            shutil.rmtree(root, ignore_errors=True)
            shutil.rmtree(work, ignore_errors=True)

    def batch(self, sheets: dict, sha: str | None = None, kind: str = "image/jpeg"):
        """A Texts whose one request is answered by a batch zip of these sheets, as the service sends it."""
        import io
        import zipfile
        from theodore_client.service import texts

        def send(_self, method, url, what, **kwargs):
            sent.append((method, url, kwargs.get("body")))
            entries, buffer = [], io.BytesIO()
            with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
                members = []
                for item in kwargs["body"]["items"]:
                    data = sheets.get(item["file"])
                    if data is None:
                        entries.append({"id": item["id"], "status": 404})
                        continue
                    entries.append({"id": item["id"], "status": 200, "etag": '"b1-' + "a" * 32 + '"', "member": f"{item['id']}.jpg",
                                    "sha256": sha or hashlib.sha256(data).hexdigest(), "content_type": kind})
                    members.append((f"{item['id']}.jpg", data))
                archive.writestr("index.json", json.dumps({"v": 1, "version": "g1", "items": entries}))
                for name, data in members:
                    archive.writestr(name, data)
            return 200, {}, buffer.getvalue()
        sent: list = []
        store = texts.Texts(credential=lambda: "secret", require=lambda skill: {"plan": "beta"})
        return store, sent, mock.patch.object(texts.Texts, "_send", send)

    def test_the_folder_and_the_files_are_the_current_users_alone(self):
        from theodore_client import commands, specimens
        from theodore_client.service import texts
        with client_home() as home, self.temp():
            core.home().ensure()
            store, sent, patched = self.batch({"cover-01.jpg": self.JPEG, "b.jpg": self.JPEG + b"b"})
            out = []
            with patched, mock.patch.object(texts, "current", return_value=store), \
                    mock.patch("builtins.print", side_effect=lambda *a, **k: out.append(a[0])):
                self.assertEqual(commands.specimen(["cover-01.jpg", "cover-01.jpg", "b.jpg"]), 0)
            self.assertEqual(len(sent), 1, "one request for the call")
            self.assertEqual([item["file"] for item in sent[0][2]["items"]], ["cover-01.jpg", "b.jpg"], "a name given twice is asked once")
            self.assertEqual(len(out), 3)
            self.assertEqual(out[0], out[1])
            self.assertNotIn("\\", out[0], "forward slashes on every system")
            path = Path(out[0])
            self.assertTrue(path.is_absolute() and path.read_bytes() == self.JPEG)
            self.assertEqual(path.parent.parent, (home / "work" / "scratch" / "sheets").resolve())
            if sys.platform == "win32":
                import subprocess
                for target in (path.parent, path):
                    acl = subprocess.run(["icacls", str(target)], capture_output=True, text=True).stdout
                    for other in ("BUILTIN\\Users", "Everyone", "Authenticated Users", "BUILTIN\\Administrators", "NT AUTHORITY\\SYSTEM"):
                        self.assertNotIn(other, acl, acl)
                    self.assertEqual(len([line for line in acl.splitlines() if ":(" in line]), 1, acl)
                self.assertNotIn("(I)", subprocess.run(["icacls", str(path.parent)], capture_output=True, text=True).stdout)
            else:
                import stat
                self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(specimens.sweep(everything=True), [])
            self.assertFalse(path.parent.exists(), "uninstall removes them all")

    def test_a_folder_that_cannot_be_made_private_is_not_used(self):
        from theodore_client import specimens
        with client_home(), self.temp():
            core.home().ensure()
            store, _sent, patched = self.batch({"a.jpg": self.JPEG})
            with patched, mock.patch.object(specimens, "_make_private", side_effect=OSError("icacls failed")):
                with self.assertRaises(core.Status) as raised:
                    store.sheet_files(["a.jpg"])
            self.assertEqual(raised.exception.name, "INTERNAL")
            self.assertEqual(list(specimens.sheets_root().rglob("*")), [], "no folder, no file")

    def test_a_refused_sheet_leaves_nothing(self):
        from theodore_client import specimens
        for answer, status in ((dict(sha="1" * 64), "RETRY"), (dict(kind="text/html"), "INTERNAL")):
            with client_home(), self.temp():
                core.home().ensure()
                store, _sent, patched = self.batch({"a.jpg": self.JPEG}, **answer)
                with patched:
                    with self.assertRaises(core.Status) as raised:
                        store.sheet_files(["a.jpg"])
                self.assertEqual(raised.exception.name, status)
                self.assertEqual(list(specimens.sheets_root().rglob("*.jpg")), [])
        with client_home(), self.temp():
            core.home().ensure()
            store, _sent, patched = self.batch({"big.jpg": b"\xff\xd8" + b"x" * (1 << 20)})
            with patched:
                with self.assertRaises(core.Status) as raised:
                    store.sheet_files(["big.jpg"])
            self.assertEqual(raised.exception.name, "INTERNAL")
            self.assertIn("1 MiB", raised.exception.summary)

    def test_a_folder_removed_while_the_sheets_are_written_is_a_retry(self):
        """The session's folder can go under a call (an uninstall, a sign-out in another window): the next sheet then has
        nowhere to go. That is said as a retry, not as an internal error that sends the assistant to doctor."""
        from theodore_client.service import texts
        with client_home(), self.temp():
            core.home().ensure()
            store, _sent, patched = self.batch({"a.jpg": self.JPEG, "b.jpg": self.JPEG + b"b"})
            real = texts.Texts._write_sheet

            def write(path, raw):
                written = real(path, raw)
                core.remove_tree(path.parent)       # the folder goes after the first sheet
                return written
            with patched, mock.patch.object(texts.Texts, "_write_sheet", staticmethod(write)), \
                    mock.patch.object(texts.Texts, "_private_folder", lambda self, session: texts.specimens.sheets_root() / "shell"):
                (texts.specimens.sheets_root() / "shell").mkdir(parents=True)
                with self.assertRaises(core.Status) as raised:
                    store.sheet_files(["a.jpg", "b.jpg"])
            self.assertEqual(raised.exception.name, "RETRY")
            self.assertIn("b.jpg", raised.exception.summary)

    def test_a_response_is_read_up_to_its_limit_and_no_further(self):
        import io

        class Response(io.BytesIO):
            status, headers = 200, {}
            asked = []

            def read(self, n=-1):
                self.asked.append(n)
                return super().read(n)

        class Opener:
            def __init__(self, body, headers):
                self.body, self.headers = body, headers

            def open(self, req, timeout=0):
                response = Response(self.body)
                response.headers = self.headers
                return response
        with client_home():
            for body, headers, fits in ((b"x" * 100, {}, True), (b"x" * 101, {}, False), (b"", {"Content-Length": "101"}, False)):
                Response.asked = []
                with mock.patch.object(api, "_opener", return_value=Opener(body, headers)):
                    if fits:
                        self.assertEqual(api.request("GET", "https://api.example.test/v1/x", limit=100)[2], body)
                    else:
                        with self.assertRaises(api.TooLarge):
                            api.request("GET", "https://api.example.test/v1/x", limit=100)
                self.assertTrue(all(0 <= n <= 101 for n in Response.asked), Response.asked)

    def test_names(self):
        from theodore_client import specimens
        for good in ("cover-01.jpg", "Grid_2.b.jpg", "x" * 80 + ".jpg", "..jpg"):
            self.assertTrue(specimens.valid_name(good), good)
        for bad in ("", ".jpg", "a.png", "a.JPG", "../a.jpg", "a/b.jpg", "a\\b.jpg", "a b.jpg", "x" * 81 + ".jpg", "a.jpg\n", "NUL.jpg", "con.jpg",
                    "COM1.a.jpg", "lpt9.jpg", "a:b.jpg", "é.jpg", "a.jpg.exe"):
            self.assertFalse(specimens.valid_name(bad), bad)

    def test_guide_links_name_the_file_and_one_direction_follows(self):
        from theodore_client import specimens
        untouched = ("[up](specimens/../x.jpg) [sub](specimens/a/b.jpg) [png](specimens/a.png) [abs](/specimens/a.jpg) "
                     "[web](https://x.test/specimens/a.jpg) [long](specimens/" + "x" * 81 + ".jpg) [sp](specimens/a b.jpg) specimens/a.jpg\n")
        text = "# Covers\n![Cover](specimens/cover-01.jpg) [grid](specimens/Grid_2.b.jpg)\n" + untouched
        out = specimens.guide_links(text, '"/x y/theodore"')
        self.assertTrue(out.startswith("# Covers\n![Cover](cover-01.jpg) [grid](Grid_2.b.jpg)\n" + untouched))
        tail = out[out.index(untouched) + len(untouched):]
        self.assertEqual(tail.count('"/x y/theodore" specimen <file>'), 1)
        for word in ("open the path it prints", "only the sheets", "Do not copy"):
            self.assertIn(word, tail)
        self.assertEqual(specimens.guide_links(untouched, "theodore"), untouched, "no sheet link: nothing is added")
        self.assertTrue(specimens.guide_links("no newline ![c](specimens/c.jpg)", "t").startswith("no newline ![c](c.jpg)\n\n---"))

    def test_old_folders_go_and_only_theodores_own(self):
        from theodore_client import specimens
        import time
        with client_home(), self.temp() as root:
            now = time.time()
            for name, age in (("theodore-specimens-old", 3601), ("theodore-specimens-new", 3500), ("theodore-specimens-ahead", -3600), ("other-old", 99999)):
                (root / name).mkdir()
                (root / name / "f.jpg").write_bytes(b"x")
                os.utime(root / name, (now - age, now - age))
            (root / "theodore-specimens-file").write_bytes(b"x")
            specimens.sweep()
            self.assertEqual(sorted(p.name for p in root.iterdir()), ["other-old", "theodore-specimens-file", "theodore-specimens-new"])
            self.assertEqual(specimens.sweep(everything=True), [])
            self.assertEqual(sorted(p.name for p in root.iterdir()), ["other-old", "theodore-specimens-file"])


class HostTest(unittest.TestCase):
    """Hand-back H: a keychain that does not answer, statuses of three lines."""

    @unittest.skipIf(sys.platform == "win32", "the keychain is macOS-only; on Windows a just-written file's time can read "
                     "a few ms ahead of time.time(), so the forced keychain path re-asks and the note repeats (2026-11-13)")
    def test_every_keychain_call_has_a_time_limit_and_falls_back_to_the_file(self):
        import io
        import subprocess
        from theodore_client import credentials
        calls = []

        def hang(command, **kwargs):
            calls.append((command, kwargs.get("timeout")))
            raise subprocess.TimeoutExpired(command, kwargs.get("timeout"))
        with client_home() as home, mock.patch.dict(os.environ, {"THEODORE_CREDENTIAL_STORE": "keychain"}), \
                mock.patch.object(subprocess, "run", side_effect=hang), mock.patch("sys.stderr", new=io.StringIO()) as err:
            core.home().ensure()
            self.assertEqual(credentials.store("inst-1", "secret-1"), "file")
            path = home / "state" / "credentials"
            self.assertTrue(path.exists())
            if sys.platform != "win32":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(credentials.load(), {"installation_id": "inst-1", "installation_secret": "secret-1"})
            self.assertTrue(calls)
            self.assertEqual({limit for _c, limit in calls}, {10}, calls)
            note = [line for line in err.getvalue().splitlines() if "keychain" in line]
            self.assertEqual(len(note), 1, err.getvalue())
            self.assertIn("10 seconds", note[0])
            self.assertNotIn("secret-1", err.getvalue())
            before = len(calls)
            path.unlink()
            self.assertIsNone(credentials.load(), "no item, and the keychain is not asked again while it does not answer")
            self.assertEqual(credentials.store("inst-2", "secret-2"), "file")
            self.assertEqual(len(calls), before, calls[before:])
            self.assertTrue(credentials.delete())
            self.assertFalse(path.exists())

    def test_a_keychain_that_answers_is_still_used(self):
        import subprocess
        from theodore_client import credentials
        seen = []

        def fine(command, **kwargs):
            seen.append(kwargs.get("timeout"))
            return subprocess.CompletedProcess(command, 0, "", "")
        with client_home() as home, mock.patch.dict(os.environ, {"THEODORE_CREDENTIAL_STORE": "keychain"}), mock.patch.object(subprocess, "run", side_effect=fine):
            core.home().ensure()
            self.assertEqual(credentials.store("inst-1", "secret-1"), "keychain")
            self.assertFalse((home / "state" / "credentials").exists())
            self.assertEqual(set(seen), {10})

    def test_every_status_is_three_lines(self):
        silent = core.Status("OK", "automatic report filed as TR-1.", "continue.", None).render().splitlines()
        self.assertEqual(len(silent), 3)
        self.assertTrue(silent[2].startswith("TELL THE USER: nothing"), silent[2])
        self.assertEqual(len(core.Status("OK", "a", "b", "c").render().splitlines()), 3)

    def test_the_site_named_in_texts_is_the_stamped_one(self):
        with client_home(site_base="https://staging.example.test/"):
            self.assertEqual(core.site_url("/app/plan"), "https://staging.example.test/app/plan")
            self.assertEqual(core.site_name("/install"), "staging.example.test/install")
        with client_home(marketplace_url="https://older.example.test/marketplace.json"):      # a launcher.json from before site_base
            self.assertEqual(core.site_url("/app/plan"), "https://older.example.test/app/plan")
        with client_home():
            self.assertEqual(core.site_url("/install"), "the Theodore site")
            self.assertNotIn("theodoreand.ai", core.no_release_keys().render().replace("@theodoreand.ai", ""))


class NoLibreOfficeInstalled(unittest.TestCase):
    """Carl's rule (25 November 2026): Theodore installs no LibreOffice. Its own renderer draws the slides; a feature it
    cannot draw is drawn by PowerPoint where installed (Windows), else pictured approximately and marked so. From 0.5.1
    (engine 2.0 calls none) the client neither looks for one nor names one, and a copy an earlier Theodore fetched is
    neither used nor kept (service/cleanup.py). In process."""

    @contextlib.contextmanager
    def machine(self, *, powerpoint=False, windows=True):
        from theodore_client import install
        with mock.patch.object(install, "IS_WINDOWS", windows), \
                mock.patch.object(install, "powerpoint_registered", return_value=powerpoint):
            yield install

    def test_doctor_names_what_draws_what_theodore_cannot_and_never_warns(self):
        from theodore_client import commands, install, welcome
        def answer(**case):
            """doctor's renderer line, its still-missing parts and its last status, on this machine's answers."""
            with self.machine(**case) as win:
                snap = {"engine": "1.0.0", "plan": "beta", "runtime_ready": True, "signed_in": True, "packs": {},
                        "renderer": {"powerpoint": win.powerpoint_registered(), "pdftoppm": None}}
                check = commands._renderer_check(snap)
                with mock.patch.object(install, "published_packs", return_value=[]):
                    missing = commands._still_missing(snap)
                return check, missing, commands._doctor_verdict([check], snap, core.home())

        with client_home(), mock.patch.object(commands, "needs_git_bash", return_value=False), \
                mock.patch.object(welcome, "studio_state", return_value=None), \
                mock.patch.object(welcome, "packs_sentence", return_value=None), \
                mock.patch.object(welcome, "_new_session_needed", return_value=True):
            powerpoint = ("ok", "renderer", "Theodore's own; Microsoft PowerPoint, installed on this computer, draws what Theodore's renderer cannot")
            for case, expected in (({"powerpoint": True}, powerpoint),
                                   ({}, ("ok", "renderer", "Theodore's own; a feature it cannot draw is pictured approximately and marked so")),
                                   ({"windows": False}, ("ok", "renderer", "Theodore's own; a feature it cannot draw is pictured approximately and marked so"))):
                check, missing, verdict = answer(**case)
                self.assertEqual(check, expected, case)
                self.assertEqual(missing, [], case)
                self.assertEqual(verdict.name, "OK", case)
                self.assertEqual(verdict.tell_user, "Theodore is ready (engine 1.0.0). Start a new session and ask for a deck.", case)
                self.assertNotIn("tools install libreoffice", verdict.render(), case)
                self.assertNotIn("LibreOffice", verdict.render(), case)

    def test_tools_install_knows_only_git(self):
        # `tools install libreoffice` is an unknown tool like any other: no job, no download, no answer naming it.
        from theodore_client import commands, install
        with client_home(), self.machine(), mock.patch.object(install.Job, "spawn", side_effect=AssertionError("nothing to fetch")), \
                mock.patch.object(install.api, "download", side_effect=AssertionError("nothing to download")):
            for name in ("libreoffice", "vlc"):
                with self.assertRaises(core.Status) as raised:
                    commands.tools(name, False, False)
                self.assertIn("The tool is: git.", raised.exception.summary, name)
            self.assertFalse((core.home().tools / "libreoffice").exists())

    def test_the_engine_is_never_pointed_at_a_libreoffice(self):
        # Before 0.5.1 a copy an earlier Theodore fetched into tools/libreoffice was handed to the engine (SOFFICE_BIN).
        from theodore_client import install
        with client_home():
            program = core.home().tools / "libreoffice" / "program"
            program.mkdir(parents=True)
            (program / "soffice.exe").write_text("")
            with mock.patch.dict(os.environ, {"SOFFICE_BIN": ""}):
                os.environ.pop("SOFFICE_BIN")
                self.assertNotIn("SOFFICE_BIN", install.engine_env(core.home().root))
        for gone in ("libreoffice_binary", "system_libreoffice", "known_libreoffice", "RENDERER_FILE"):
            self.assertFalse(hasattr(install, gone), gone)
        for module in ("install.py", "commands.py", "host_commands.py", "uninstall.py", "verbs.py", "welcome.py",
                       "chatbuild.py", "service/tools.py"):
            text = (CLIENT_DIR / "theodore_client" / module).read_text(encoding="utf-8")
            self.assertNotIn("LibreOffice", text, module)
            self.assertNotIn("SOFFICE_BIN", text, module)

    def test_no_installer_or_engine_call_fetches_or_waits_for_libreoffice(self):
        from theodore_client import install
        for name in ("install.sh", "install.cmd"):
            text = (ROOT / "install" / name).read_text(encoding="utf-8")
            self.assertNotIn("tools install libreoffice", text, name)
            self.assertNotIn("300 MB", text, name)
        for gone in ("install_libreoffice", "LIBREOFFICE_PINS", "libreoffice_pin", "needs_libreoffice", "wait_for_renderer",
                     "libreoffice_install_action", "msi_unpack", "msiexec_admin"):
            self.assertFalse(hasattr(install, gone), gone)
        for module in ("verbs.py", "chatbuild.py", "service/tools.py"):
            self.assertNotIn("wait_for_renderer", (CLIENT_DIR / "theodore_client" / module).read_text(encoding="utf-8"), module)

    def test_a_libreoffice_download_left_by_an_earlier_version_is_neither_resumed_nor_mentioned(self):
        from theodore_client import commands, install, welcome
        with client_home(), self.machine(), mock.patch.object(install.Job, "spawn", side_effect=AssertionError("nothing to resume")):
            install.Job("libreoffice").update(pid=0, phase="downloading LibreOffice", percent=40, started=1)
            self.assertEqual(commands.resume_background(), [])
            core.write_json(core.home().jobs / "libreoffice.json", {"pid": os.getpid(), "phase": "downloading", "started": 1})
            self.assertFalse(welcome._downloading(), "the welcome says no download goes on for it")


class ResumeGitDownload(unittest.TestCase):
    def test_a_git_download_that_did_not_finish_is_started_again(self):
        """0.3.5 to 0.5.1: the loop's rows were not wrapped in a tuple, so `resume: not started (too many values to
        unpack)` ended every call and the PortableGit download was never resumed."""
        from theodore_client import commands, install
        with client_home(), mock.patch.object(commands, "needs_git_bash", return_value=True), \
                mock.patch.object(install, "theodore_git_bash", return_value=None), \
                mock.patch.object(install.Job, "spawn") as spawn, mock.patch.object(install.Job, "alive", return_value=False):
            install.Job("git").update(pid=0, phase="downloading", percent=40, started=1)
            self.assertEqual(commands.resume_background(), ["git"])
            spawn.assert_called_once_with(["tools", "install", "git", "--if-needed", "--job"])
            log = (core.home().logs / "client.log").read_text(encoding="utf-8") if (core.home().logs / "client.log").exists() else ""
            self.assertNotIn("resume: not started", log)

    def test_a_git_download_that_never_started_is_begun_when_claude_code_needs_it(self):
        """Windows rig 3, 8 Dec 2026: no Git, the plugin added first (no install page, so nothing started the fetch):
        Claude Code's hooks failed in every session and blocked the Skill call. The next guide, skill or doctor begins it."""
        from theodore_client import commands, install
        with client_home(), mock.patch.object(commands, "needs_git_bash", return_value=True), \
                mock.patch.object(install, "theodore_git_bash", return_value=None), \
                mock.patch.object(install.Job, "spawn") as spawn, mock.patch.object(install.Job, "alive", return_value=False):
            self.assertEqual(commands.resume_background(), ["git"])
            spawn.assert_called_once_with(["tools", "install", "git", "--if-needed", "--job"])

    def test_a_plugin_first_set_up_begins_it_once_the_runtime_is_ready(self):
        """Windows rig 3, 0.5.36 (8 Dec 2026): begun at the start of set-up, the 60 MB download ran beside the runtime's
        and the sign-in link came ~49 s later. It is begun once the runtime is installed and compiled."""
        from theodore_client import commands, credentials, install
        order = []
        with client_home(), mock.patch.object(commands, "needs_git_bash", return_value=True), \
                mock.patch.object(install, "theodore_git_bash", return_value=None), \
                mock.patch.object(install.Job, "spawn", side_effect=lambda argv, **k: order.append(argv[:3])), \
                mock.patch.object(install, "install_runtime", side_effect=lambda job: order.append("runtime")), \
                mock.patch.object(install, "compile_client", side_effect=lambda: order.append("compiled")), \
                mock.patch.object(credentials, "load", return_value=None):
            self.assertEqual(commands.setup_job(), 0)
        self.assertEqual(order, ["runtime", "compiled", ["tools", "install", "git"]])

    def test_the_services_guide_begins_it_at_most_once_in_ten_minutes(self):
        from theodore_client import commands
        from theodore_client.service import texts
        with mock.patch.object(commands, "resume_background") as resume, mock.patch.object(texts, "_RESUMED_AT", [0.0]):
            texts._resume_background()
            texts._resume_background()
            self.assertEqual(resume.call_count, 1)
            with mock.patch.object(texts.time, "monotonic", return_value=texts.time.monotonic() + texts.RESUME_EVERY_S + 1):
                texts._resume_background()
            self.assertEqual(resume.call_count, 2)
        with mock.patch.object(commands, "resume_background", side_effect=RuntimeError("boom")), \
                mock.patch.object(texts, "_RESUMED_AT", [0.0]):
            texts._resume_background()          # never fails the guide
        self.assertIn("_resume_background()", Path(texts.__file__).read_text(encoding="utf-8").split("def guide(", 1)[1][:800])

    def test_nothing_is_begun_on_a_windows_computer_that_has_git_bash_or_no_claude_code(self):
        from theodore_client import commands, install
        for case, claude, bash in (("Claude Code finds a Git Bash", r"C:\claude.exe", r"C:\Git\bin\bash.exe"),
                                   ("no Claude Code here", None, None)):
            with self.subTest(case), client_home(), mock.patch.object(core, "IS_WINDOWS", True), \
                    mock.patch.object(core, "host_executable", return_value=claude), \
                    mock.patch.object(commands, "claude_git_bash", return_value=bash), \
                    mock.patch.object(install, "theodore_git_bash", return_value=None), \
                    mock.patch.object(install.Job, "spawn", side_effect=AssertionError("nothing to begin")):
                self.assertFalse(commands.needs_git_bash())
                self.assertEqual(commands.resume_background(), [])
                self.assertEqual(install.Job("git").read(), {})

    def test_a_failed_or_unreadable_job_is_not_begun_again_behind_the_users_back(self):
        """Windows rig 3, 0.5.36 (8 Dec 2026): a second extractor, its dialog showing, started 14 s after the git job had
        failed. A failure that needs the user (here DISK) is left for doctor to name; a record that is there but cannot be
        read (Windows: held by its writer or a scan) is a job, not one that never started. Neither the set-up job nor the
        service's guide begins another."""
        from theodore_client import commands, credentials, install
        from theodore_client.service import texts
        cases = (("failed DISK", lambda job: job.update(pid=0, started=1, failed={"cause": "DISK", "detail": "x"})),
                 ("failed NETWORK a moment ago", lambda job: job.update(pid=0, failed={"cause": "NETWORK", "detail": "x"})),
                 ("a record that is not JSON", lambda job: (job.path.parent.mkdir(parents=True, exist_ok=True),
                                                            job.path.write_text("{", encoding="utf-8"))),
                 ("a record held by another process", lambda job: job.update(pid=0, phase="downloading")))
        for case, make in cases:
            with self.subTest(case), client_home(), mock.patch.object(commands, "needs_git_bash", return_value=True), \
                    mock.patch.object(install, "theodore_git_bash", return_value=None), \
                    mock.patch.object(install.Job, "spawn") as spawn, \
                    mock.patch.object(install, "install_runtime"), mock.patch.object(install, "compile_client"), \
                    mock.patch.object(credentials, "load", return_value=None), mock.patch.object(texts, "_RESUMED_AT", [0.0]):
                make(install.Job("git"))
                held = mock.patch.object(core, "read_json", return_value={}) if "held" in case else contextlib.nullcontext()
                held_state = mock.patch.object(install.Job, "_state", return_value=None) if "held" in case else contextlib.nullcontext()
                with held, held_state, mock.patch.object(install.Job, "alive", return_value=False):
                    self.assertEqual(commands.resume_background(), [])
                    self.assertEqual(commands.setup_job(), 0)
                    texts._resume_background()
                spawn.assert_not_called()


def _sfx_argv(command) -> list[str]:
    """The arguments PortableGit's self-extractor sees: a list is joined as Windows joins it (list2cmdline), then split
    as its command line is (quotes group and are dropped; enough for these paths, none ends in a backslash)."""
    line = command if isinstance(command, str) else subprocess.list2cmdline([str(c) for c in command])
    args, current, quoted, started = [], "", False, False
    for ch in line:
        if ch == '"':
            quoted, started = not quoted, True
        elif ch in " \t" and not quoted:
            if current or started:
                args.append(current)
            current, started = "", False
        else:
            current += ch
    if current or started:
        args.append(current)
    return args


def portable_git_sfx(command) -> Path:
    """A stand-in for PortableGit's self-extractor as it was measured on a real Windows (windows-latest, 8 Dec 2026,
    the pinned 2.56.0.4): a "7z Setup SFX" (7zS.sfx) that reads -y and -o<folder> in order and stops at the first
    switch it does not know (-gm2, -nr, -InstallPath=...): with no -o read, it unpacks to its config's InstallPath,
    %%S\\PortableGit, beside the archive. Then its RunProgram runs post-install.bat, which deletes itself. Returns the
    folder it unpacked to."""
    argv = _sfx_argv(command)
    archive = Path(argv[0])
    target = archive.parent / "PortableGit"
    for arg in argv[1:]:
        if arg == "-y":
            continue
        if arg.startswith("-o") and len(arg) > 2:
            target = Path(arg[2:])
            continue
        break
    (target / "bin").mkdir(parents=True, exist_ok=True)
    (target / "bin" / "bash.exe").write_bytes(b"bash")
    return target


class _StartupInfo:
    """subprocess.STARTUPINFO's shape, for a test run on a computer other than Windows."""

    def __init__(self):
        self.dwFlags, self.wShowWindow = 0, 0


@contextlib.contextmanager
def portable_git_install(run):
    """install.install_git on a stand-in Windows: the pinned file "downloads", and every process goes to `run`."""
    from theodore_client import install
    pin = {"version": "2.56.0.windows.4", "url": "https://github.example.test/PortableGit-2.56.0.4-64-bit.7z.exe",
           "sha256": "0" * 64, "size": 10}

    def download(url, path, **kwargs):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_bytes(b"sfx")

    with client_home() as home, mock.patch.object(install, "IS_WINDOWS", True), \
            mock.patch.dict(os.environ, {"SystemRoot": r"C:\Windows"}), \
            mock.patch.object(install, "git_pin", return_value=pin), \
            mock.patch.object(install.api, "download", side_effect=download), \
            mock.patch.object(install.subprocess, "STARTUPINFO", _StartupInfo, create=True), \
            mock.patch.object(install.subprocess, "run", side_effect=run):
        yield home


class PortableGitUnpack(unittest.TestCase):
    """PortableGit's self-extractor, as a real Windows runs it (portable_git_sfx). Windows rig 3, 0.5.36 (8 Dec 2026):
    `-y -gm2 -nr -o<folder>` stopped reading at -gm2, so it unpacked beside the archive (staging\PortableGit), the job
    failed "unpacked but bin\bash.exe is missing" and tools\ stayed empty; and its "N% Please, wait..." dialog showed,
    -gm2 hiding nothing. It is now given only the switches it reads, and started hidden (SW_HIDE)."""

    def test_the_unpack_lands_in_theodores_tools_folder(self):
        from theodore_client import install
        unpacked = []

        def run(command, **kwargs):
            if _sfx_argv(command)[0].endswith(".7z.exe"):
                unpacked.append(portable_git_sfx(command))
            return mock.Mock(returncode=0, stdout=b"", stderr=b"")

        with portable_git_install(run) as home:
            bash = install.install_git()
            self.assertEqual(bash, home / "tools" / "git" / "bin" / "bash.exe")
            self.assertTrue(bash.is_file())
            self.assertEqual(install.core.read_text(home / "tools" / "git" / ".version"), "2.56.0.windows.4")
            self.assertEqual(unpacked, [home / "tools" / "git.partial"], "the extractor was given the folder it reads")
            self.assertFalse((home / "staging" / "PortableGit").exists(), "nothing unpacked beside the archive")

    def test_the_extractor_reads_every_switch_it_is_given(self):
        """Only -y and -o: a switch it does not know ends its reading, and every one after it is lost."""
        from theodore_client import install
        seen = []

        def run(command, **kwargs):
            argv = _sfx_argv(command)
            if argv[0].endswith(".7z.exe"):
                seen.append(argv[1:])
                portable_git_sfx(command)
            return mock.Mock(returncode=0, stdout=b"", stderr=b"")

        with portable_git_install(run) as home:
            install.install_git()
        self.assertEqual(len(seen), 1, seen)
        for arg in seen[0]:
            self.assertTrue(arg == "-y" or arg.startswith("-o"), f"{arg!r}: the extractor stops reading there")
        self.assertEqual(seen[0][0], f"-o{home / 'tools' / 'git.partial'}",
                         "the folder first: the extractor stops reading switches at the first it does not know (-gm2)")

    def test_a_folder_with_a_space_is_one_argument(self):
        from theodore_client import install

        def run(command, **kwargs):
            if _sfx_argv(command)[0].endswith(".7z.exe"):
                portable_git_sfx(command)
            return mock.Mock(returncode=0, stdout=b"", stderr=b"")

        with portable_git_install(run) as home:
            spaced = home / "First Last"
            shutil.copytree(home / "bin", spaced / "bin")
            with mock.patch.object(install.core, "home", return_value=install.core.Home(spaced)):
                self.assertEqual(install.install_git(), spaced / "tools" / "git" / "bin" / "bash.exe")

    def test_the_extractor_is_started_hidden(self):
        """CREATE_NO_WINDOW hides a console only: the extractor is a windowed program, and its progress dialog showed
        until it was started with SW_HIDE (measured: no visible window at all then)."""
        from theodore_client import install
        started = []

        def run(command, **kwargs):
            if _sfx_argv(command)[0].endswith(".7z.exe"):
                started.append(kwargs)
                portable_git_sfx(command)
            return mock.Mock(returncode=0, stdout=b"", stderr=b"")

        with portable_git_install(run):
            install.install_git()
        self.assertEqual(len(started), 1)
        kwargs = started[0]
        self.assertEqual(kwargs.get("creationflags", 0) & 0x08000000, 0x08000000)
        info = kwargs.get("startupinfo")
        self.assertIsNotNone(info, "started with a STARTUPINFO")
        self.assertEqual(info.dwFlags & 0x1, 0x1, "STARTF_USESHOWWINDOW")
        self.assertEqual(info.wShowWindow, 0, "SW_HIDE")
        self.assertIs(kwargs.get("stdin"), subprocess.DEVNULL)

    def test_one_unpack_at_a_time_and_a_second_run_uses_the_first(self):
        """Two runs at once (a background job and a `tools install git`, or two jobs): one unpacks, the other waits for
        it and returns its Git Bash; never two extractors side by side."""
        import threading
        import time as time_
        from theodore_client import install
        calls, running, most, results = [], [0], [0], []
        guard = threading.Lock()

        def run(command, **kwargs):
            if _sfx_argv(command)[0].endswith(".7z.exe"):
                with guard:
                    calls.append(1)
                    running[0] += 1
                    most[0] = max(most[0], running[0])
                time_.sleep(0.3)
                portable_git_sfx(command)
                with guard:
                    running[0] -= 1
            return mock.Mock(returncode=0, stdout=b"", stderr=b"")

        def install_once():
            try:
                results.append(install.install_git())
            except BaseException as exc:      # recorded, so the test names it
                results.append(exc)

        with portable_git_install(run) as home:
            threads = [threading.Thread(target=install_once) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(30)
        self.assertEqual(results, [home / "tools" / "git" / "bin" / "bash.exe"] * 2)
        self.assertEqual((len(calls), most[0]), (1, 1))

    def test_post_install_left_behind_runs_windowless_and_a_failure_keeps_git_bash(self):
        """The extractor's RunProgram runs post-install.bat (which deletes itself). Were it left behind, cmd runs it in a
        hidden console; a failure there is logged and Git Bash is kept."""
        from theodore_client import install
        calls = []

        def run(command, **kwargs):
            calls.append((command, kwargs))
            if _sfx_argv(command)[0].endswith(".7z.exe"):
                (portable_git_sfx(command) / "post-install.bat").write_text("@exit /b 1\r\n")
                return mock.Mock(returncode=0, stdout=b"", stderr=b"")
            raise subprocess.TimeoutExpired(command, 300)

        with portable_git_install(run) as home:
            self.assertEqual(install.install_git(), home / "tools" / "git" / "bin" / "bash.exe")
        post, post_kwargs = calls[1]
        self.assertEqual(post[0].lower(), r"c:\windows\system32\cmd.exe")
        self.assertEqual(post[1:3], ["/d", "/c"])
        self.assertEqual(post_kwargs.get("creationflags"), 0x08000000)


    def test_post_install_that_deletes_itself_is_a_normal_end_and_one_left_failing_is_logged(self):
        """post-install.bat deletes itself as its last step, and cmd, its batch file gone, then ends with 1: a normal
        end, so nothing is logged (rig 2, 9 Dec 2026, where every install logged "ended with 1"). A script that fails
        and is still there is logged with its output."""
        from theodore_client import core, install
        for deletes, expect_line in ((True, False), (False, True)):
            with self.subTest(deletes=deletes):
                lines = []

                def run(command, **kwargs):
                    if _sfx_argv(command)[0].endswith(".7z.exe"):
                        (portable_git_sfx(command) / "post-install.bat").write_text("@exit /b 1\r\n")
                        return mock.Mock(returncode=0, stdout=b"", stderr=b"")
                    if deletes:
                        Path(command[3]).unlink()
                    return mock.Mock(returncode=1, stdout=b"", stderr=b"The batch file cannot be found.")

                with portable_git_install(run) as home, mock.patch.object(core, "log", side_effect=lines.append):
                    self.assertEqual(install.install_git(), home / "tools" / "git" / "bin" / "bash.exe")
                post = [line for line in lines if "post-install.bat" in line]
                self.assertEqual(bool(post), expect_line, post)

class ClaudeGitBash(unittest.TestCase):
    """Windows' Claude Code loads Theodore's skills through Git Bash; doctor says so when it would find none."""

    def test_git_bash_is_found_where_claude_code_looks_and_its_absence_is_a_doctor_note(self):
        from theodore_client import commands
        with client_home() as home:
            claude_dir = home / "user" / ".claude"
            git_root = home / "Git"
            (git_root / "cmd").mkdir(parents=True)
            (git_root / "cmd" / "git.exe").write_text("")
            env = {"CLAUDE_CONFIG_DIR": str(claude_dir), "ProgramFiles": str(home / "pf"), "ProgramFiles(x86)": str(home / "pf86"),
                   "ProgramW6432": str(home / "pf"), "LOCALAPPDATA": str(home / "lad")}
            which = lambda name: str(git_root / "cmd" / "git.exe") if name == "git" else None
            with mock.patch.dict(os.environ, env), mock.patch.object(commands.shutil, "which", side_effect=which):
                os.environ.pop("CLAUDE_CODE_GIT_BASH_PATH", None)
                self.assertIsNone(commands.claude_git_bash(), "git.exe without bin/bash.exe beside it")
                (git_root / "bin").mkdir()
                (git_root / "bin" / "bash.exe").write_text("")
                self.assertEqual(commands.claude_git_bash(), str((git_root / "bin" / "bash.exe").resolve()))
            with mock.patch.dict(os.environ, env), mock.patch.object(commands.shutil, "which", return_value=None):
                self.assertIsNone(commands.claude_git_bash())
                user_install = home / "lad" / "Programs" / "Git" / "bin"
                user_install.mkdir(parents=True)
                (user_install / "bash.exe").write_text("")
                self.assertEqual(commands.claude_git_bash(), str(user_install / "bash.exe"), "a per-user Git for Windows")
                user_install.joinpath("bash.exe").unlink()
                claude_dir.mkdir(parents=True)
                custom = home / "tools" / "bash.exe"
                custom.parent.mkdir()
                custom.write_text("")
                (claude_dir / "settings.json").write_text(json.dumps({"env": {"CLAUDE_CODE_GIT_BASH_PATH": str(custom)}}))
                self.assertEqual(commands.claude_git_bash(), str(custom), "the path set in Claude Code's settings")
            verdict = commands._doctor_verdict([("warn", "claude git bash", "not found")],
                                               {"engine": "1.0.0", "plan": "beta", "runtime_ready": True, "signed_in": True}, core.home())
            self.assertEqual(verdict.name, "OK")
            self.assertIn("Git for Windows", verdict.tell_user)

    def test_portable_git_is_fetched_set_for_claude_code_and_taken_back(self):
        from theodore_client import commands, install
        pin = {"version": "2.56.0.windows.4", "url": "https://github.example.test/PortableGit-2.56.0.4-64-bit.7z.exe", "sha256": "0" * 64, "size": 10}

        def extract(command, **_kwargs):                # the self-extractor: <archive> ... -o<folder>
            if not command[0].endswith(".7z.exe"):      # its post-install step, run windowless after it
                return mock.Mock(returncode=0)
            target = Path(next(a for a in command if a.startswith("-o"))[2:])
            (target / "bin").mkdir(parents=True)
            (target / "bin" / "bash.exe").write_bytes(b"bash")
            return mock.Mock(returncode=0)

        with client_home() as home:
            claude_dir = home / "user" / ".claude"
            claude_dir.mkdir(parents=True)
            settings = claude_dir / "settings.json"
            settings.write_text(json.dumps({"enabledPlugins": {"theodore@theodore": True}}))
            env = {"CLAUDE_CONFIG_DIR": str(claude_dir), "ProgramFiles": str(home / "pf"), "ProgramFiles(x86)": str(home / "pf86"),
                   "ProgramW6432": str(home / "pf"), "LOCALAPPDATA": str(home / "lad"), "CLAUDE_CODE_GIT_BASH_PATH": ""}
            with mock.patch.dict(os.environ, env), mock.patch.object(core, "IS_WINDOWS", True), \
                    mock.patch.object(core, "lock", return_value=contextlib.nullcontext()), \
                    mock.patch.object(core, "_windows_process_facts", return_value=(sys.executable, 123.5)), \
                    mock.patch.object(commands.shutil, "which", side_effect=lambda n: r"C:\claude.exe" if n == "claude" else None), \
                    mock.patch.object(install, "git_pin", return_value=pin), \
                    mock.patch.object(install.api, "download", side_effect=lambda url, path, **k: (Path(path).parent.mkdir(parents=True, exist_ok=True), Path(path).write_bytes(b"sfx"))), \
                    mock.patch.object(install.subprocess, "run", side_effect=extract), mock.patch("builtins.print"):
                self.assertTrue(commands.needs_git_bash())
                self.assertEqual(commands.tools("git", False, False, if_needed=True), 0)
                bash = home / "tools" / "git" / "bin" / "bash.exe"
                self.assertEqual(json.loads(settings.read_text())["env"], {"CLAUDE_CODE_GIT_BASH_PATH": str(bash)})
                self.assertEqual(commands.claude_git_bash(), str(bash))
                self.assertFalse(commands.needs_git_bash(), "Claude Code now finds it")
                self.assertEqual(commands.tools("git", False, False, if_needed=True), 0)      # nothing more to do
                problem, _notes = commands._claude_settings_restore()
                self.assertIsNone(problem)
                self.assertEqual(json.loads(settings.read_text()), {"enabledPlugins": {"theodore@theodore": True}}, "env was Theodore's: gone")
                settings.write_text(json.dumps({"env": {"CLAUDE_CODE_GIT_BASH_PATH": r"D:\mine\bash.exe"}}))
                self.assertIn("already set", commands._claude_git_bash_apply(bash))
                self.assertEqual(json.loads(settings.read_text())["env"]["CLAUDE_CODE_GIT_BASH_PATH"], r"D:\mine\bash.exe")

    def test_the_git_bash_setting_restores_exactly_what_was_there(self):
        from theodore_client import commands
        with client_home() as home:
            claude_dir = home / "user" / ".claude"
            claude_dir.mkdir(parents=True)
            settings = claude_dir / "settings.json"
            bash = home / "tools" / "git" / "bin" / "bash.exe"
            with mock.patch.dict(os.environ, {"CLAUDE_CODE_GIT_BASH_PATH": "", "CLAUDE_CONFIG_DIR": str(claude_dir)}):
                os.environ.pop("CLAUDE_CODE_GIT_BASH_PATH")
                cases = (("absent", {"model": "x"}, {"model": "x"}),
                         ("empty", {"env": {"CLAUDE_CODE_GIT_BASH_PATH": "", "OTHER": "1"}}, {"env": {"CLAUDE_CODE_GIT_BASH_PATH": "", "OTHER": "1"}}),
                         ("env without the key", {"env": {"OTHER": "1"}}, {"env": {"OTHER": "1"}}))
                for name, before, after in cases:
                    commands._host_record_path().unlink(missing_ok=True)
                    settings.write_text(json.dumps(before))
                    self.assertIn("Git Bash set", commands._claude_git_bash_apply(bash), name)
                    self.assertEqual(json.loads(settings.read_text())["env"]["CLAUDE_CODE_GIT_BASH_PATH"], str(bash), name)
                    self.assertIn("Git Bash set", commands._claude_git_bash_apply(bash), name)        # again: the prior state stays the first one
                    problem, _notes = commands._claude_settings_restore()
                    self.assertIsNone(problem, name)
                    self.assertEqual(json.loads(settings.read_text()), after, name)
                commands._host_record_path().unlink(missing_ok=True)
                settings.write_text(json.dumps({"env": {"CLAUDE_CODE_GIT_BASH_PATH": r"D:\mine\bash.exe"}}))
                self.assertIn("already set", commands._claude_git_bash_apply(bash))
                self.assertEqual(json.loads(settings.read_text()), {"env": {"CLAUDE_CODE_GIT_BASH_PATH": r"D:\mine\bash.exe"}})
                self.assertNotIn("git_bash", commands._host_record(), "nothing recorded when nothing was changed")

    def test_the_installer_asks_for_git_bash_only_through_if_needed(self):
        text = (ROOT / "install" / "install.cmd").read_text(encoding="utf-8")
        self.assertIn('tools install git --if-needed --background', text)
        self.assertIn('/c:"\\"git_bash\\":"', text, "an uninstall without the runtime knows a setting is left to take back")
