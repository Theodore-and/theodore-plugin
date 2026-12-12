"""A local stand-in for the Theodore API and download host, for tests. Standard library only.

It implements the /v1 routes of the frozen contract (contract version 1.0.0; a snapshot of what the client
depends on is in tests/fixtures/contract-v1.json): device and activation flow, licence refresh, guide, signed
channel and runtime manifests, engine and pack downloads, reports, preferences, heartbeat and keys, plus plain
file serving under /dl/ for the runtime parts, the client and the plugin. Request bodies are checked the way the
contract's schemas check them (and unknown members are refused, which is stricter), so a client that drifts
from the contract fails here first. State lives on the FakeApi object: a test changes the server by assigning.

Run it by hand:  python3 tests/fake_api.py --port 8787   (prints its base URL and test public key)
"""

from __future__ import annotations

import base64
import collections
import contextlib
import hashlib
import json
import os
import re
import selectors
import socket
import sys
import threading
import time
import uuid
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "client"))
from theodore_client import device as _device, ed25519  # noqa: E402


# --- Ed25519 signing (the client only verifies; tests need to sign) ------------------------------------------------

def _clamp(seed: bytes) -> tuple[int, bytes]:
    h = hashlib.sha512(seed).digest()
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:]


@lru_cache(maxsize=8)
def public_key(seed: bytes) -> bytes:
    a, _ = _clamp(seed)
    return ed25519.point_compress(ed25519.point_mul(a, ed25519.G))


def sign(seed: bytes, message: bytes) -> bytes:
    a, prefix = _clamp(seed)
    pub = public_key(seed)
    r = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % ed25519.L
    big_r = ed25519.point_compress(ed25519.point_mul(r, ed25519.G))
    h = int.from_bytes(hashlib.sha512(big_r + pub + message).digest(), "little") % ed25519.L
    return big_r + int.to_bytes((r + h * a) % ed25519.L, 32, "little")


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_json(value) -> str:
    """The contract's canonical JSON: keys sorted at every depth, no whitespace, JSON.stringify scalars."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def iso(seconds: float) -> str:
    """Milliseconds, as the Worker writes server_time (Date.toISOString)."""
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(seconds)) + f".{int(seconds * 1000) % 1000:03d}Z"


SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$")
SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def normalize_code(raw: str) -> str | None:
    """One-time codes as typed: any case, optional hyphen or spaces; I and L read as 1, O as 0."""
    compact = "".join(ch for ch in str(raw).upper() if ch not in "- ").translate(str.maketrans("ILO", "110"))
    if len(compact) != 8 or any(ch not in CODE_ALPHABET for ch in compact):
        return None
    return compact[:4] + "-" + compact[4:]


def _check(body: dict, required: dict, optional: dict | None = None) -> str | None:
    """None when `body` fits: every required member present and valid, optional ones valid, nothing else."""
    optional = optional or {}
    if not isinstance(body, dict):
        return "the body is not an object"
    for key in body:
        if key not in required and key not in optional:
            return f"unknown member {key}"
    for key, rule in required.items():
        if key not in body or not rule(body[key]):
            return f"member {key} is missing or not valid"
    for key, rule in optional.items():
        if key in body and not rule(body[key]):
            return f"member {key} is not valid"
    return None


_semver = lambda v: isinstance(v, str) and len(v) <= 64 and bool(SEMVER.match(v))
_slug = lambda v: isinstance(v, str) and bool(SLUG.match(v))
_text = lambda low, high: (lambda v: isinstance(v, str) and low <= len(v.strip()) <= high)
DEVICE_METADATA = {"device_name": _text(1, 80), "platform": lambda v: v in ("darwin", "win32", "linux"), "arch": lambda v: v in ("arm64", "x64"),
                   "host": _slug, "client_version": _semver}


def mark_like_the_service(data: bytes, token: bytes) -> bytes:
    """The service's mark (apps/worker/src/services/specimen-mark.ts): a comment segment after the leading APPn
    segments (in a file with none, after the first segment); a header it cannot walk is served unmarked."""
    if data[:2] != b"\xff\xd8":
        return data
    offset, first = 2, True
    while True:
        if offset + 4 > len(data) or data[offset] != 0xFF:
            return data
        marker = data[offset + 1]
        application = 0xE0 <= marker <= 0xEF
        if not application and (not first or marker == 0xDA):
            break
        length = int.from_bytes(data[offset + 2:offset + 4], "big")
        if length < 2 or offset + 2 + length > len(data):
            return data
        offset += 2 + length
        if not application:
            break
        first = False
    payload = b"theodore-mark/1 " + token
    return data[:offset] + b"\xff\xfe" + (len(payload) + 2).to_bytes(2, "big") + payload + data[offset:]


def contact_sheet(cells: list[str]) -> bytes:
    """A stand-in for the service's 3 x 3 contact sheet: a JPEG whose one APP0 segment names its cells (so the mark goes in)."""
    label = ("contact sheet: " + " | ".join(f"{i}. {n}" for i, n in enumerate(cells, 1))).encode()
    return b"\xff\xd8\xff\xe0" + (len(label) + 2).to_bytes(2, "big") + label + b"\xff\xda\x00\x02" + b"\x00" * 8 + b"\xff\xd9"


class FakeApi:
    MANIFEST_KID = "manifest-test-1"
    ENTITLEMENT_KID = "ent-test-1"

    def __init__(self, port: int = 0, tls: tuple[str, str] | None = None):
        """`tls` = (certificate file, key file) serves HTTPS, to stand in for a network that inspects TLS."""
        self.manifest_seed = hashlib.sha256(b"theodore test manifest key").digest()
        self.entitlement_seed = hashlib.sha256(b"theodore test entitlement key").digest()
        self.lock = threading.RLock()
        self.clock_offset = 0.0
        self.cf_ray = True                # filter fixtures disable this header, which Theodore's edge adds
        self._rays = count(1)
        self.down = False                 # True: every request gets a dropped connection
        self.drop_paths: set[str] = set()  # these paths get a dropped connection (one route offline, the rest up)
        self.fail_with = None             # (http status, error code) for every authenticated /v1 call
        self.fail_raw = None              # (http status, body bytes): an answer outside the error envelope (a proxy's page)
        self.requests: list[dict] = []    # {method, path, auth} of every request, for assertions
        self.files: dict[str, bytes | Path] = {}      # /dl/<key> -> content
        self.dl_damaged: dict[str, int] = {}          # /dl/<key> -> how many next answers arrive with a flipped byte
        self.dl_status: dict[str, int] = {}           # /dl/<key> -> forced HTTP status (for example 407)
        self.dl_redirect: dict[str, str] = {}         # /dl/<key> -> Location of a 302
        self.latency = 0.0                            # seconds every /v1 request waits before it is answered, outside the
                                                      # server's lock: a network round trip, so requests overlap as on a real one
        self.dl_delay = 0.0                           # seconds to stall every /dl/ download (a slow connection)
        self.dl_delays: dict[str, float] = {}         # /dl/<key> -> seconds to stall that one download (a large file on a slow link)
        self.dl_stalls: dict[str, tuple[int, float]] = {}  # bytes to send on the first attempt, then seconds to stall
        self.dl_ranges: dict[str, list[str]] = {}
        self._held_downloads: dict[str, threading.Event] = {}
        self.activation_codes: dict[str, dict] = {}   # code -> {used: bool, expired: bool}
        self.devices: dict[str, dict] = {}            # device_code -> {user_code, status}
        self.device_code_delay = 0.0                  # seconds each POST /v1/device/code waits before it is answered
        self.installations: dict[str, dict] = {}      # id -> {secret, revoked, gen}
        self.released: list[str] = []                 # installations that released themselves (logout, uninstall)
        self.release_route = True                     # False: a service from before POST /v1/installation/release
        self.plan, self.features, self.channel_name = "beta", ["pptx", "deck-design", "agent-reports"], "beta"
        self.grace_seconds = 7 * 86400
        self.account_state = "active"     # or "suspended" / "inactive"
        self.auto_reports = True
        self.refresh_carries_report_switch = True    # the refresh answer names the user's switch
        self.engine: dict | None = None   # {version, sha256, size, runtime_id, min_client, revoked: [], kind}
        self.engine_files: dict[str, bytes] = {}
        self.engine_redirect = None       # "same": 302 to /dl/private/... on this origin; "other": the same on localhost
        self.client = {"version": "0.1.0", "sha256": ""}
        self.shim_min: str | None = "0.1.0"
        self.min_version = None
        self.kill, self.kill_message = False, ""
        self.guide_kill = False
        self.guide_delays: dict[str, list[float]] = {}   # skill -> seconds each next entry answer waits, in order (a slow proxy)
        self.specimen_delay = 0.0         # seconds each sheet answer waits (a slow network)           # the channel's kill switch as the guide routes answer it: 426 update_required
        self.runtime: dict | None = None  # the current release's runtime: {runtime_id, parts: [{part, version, url, sha256, size}]}
        self.runtimes: dict[str, dict] = {}   # every published runtime by id
        self.prefs_rev = 0
        self.packs: list[dict] = []       # {id, version, sha256, size_bytes}
        self.pack_files: dict[tuple[str, str], bytes] = {}
        self.manifest_delay = 0.0         # seconds the release manifest's answer waits (a slow link)
        self.pack_delay = 0.0             # seconds to stall each pack download (to test waiting)
        self.packs_manifest_override = None   # a list: what the unsigned GET /v1/packs/manifest answers instead
        self.guides = {"deck-design": {"": "# Deck design\n\nFake design guidance.\n", "license": "Apache License 2.0 (fake)\n"},
                       "pptx": {"": ""}}
        self.guide_version = "g1"
        self.specimens: dict[str, bytes] = {}         # file name -> JPEG bytes, GET /v1/guide/specimens/<file>?skill=deck-design
        self.specimen_sha: str | None = None          # a wrong X-Theodore-Sha256 to answer with
        self.specimen_type = "image/jpeg"
        self.specimen_redirect: str | None = None     # Location of a 302
        self.specimen_etag = True                     # False: an older server (no ETag, ignores If-None-Match)
        self.specimen_mark: bytes | None = None       # a token: each sheet goes out marked (a JPEG comment segment), as the service does
        self.served: collections.Counter = collections.Counter()   # (route, name, HTTP status) -> answers: "specimen", "index", "guide"
        self.guide_fetches = 0
        self.guide_queries: list[dict] = []
        self.guide_index: dict | None = None           # GET /v1/guide/deck-design?form=index; None: an older server (answers the text)
        self.guide_whole = True                        # False: an older server that ignores form=whole and pages
        self.guide_fail_parts: set[int] = set()         # parts answered 503 (a part that cannot be had mid-way)
        self.guide_whole_tail: dict[str, str] = {}     # section -> what the server appends to a whole answer (bindings, licence line)
        self.batch_route = True                        # POST /v1/guide/batch (C6); False: a service from before it (404)
        self.batches: list[list[dict]] = []            # the items of every batch received
        self.batch_failures: list = []            # HTTP statuses the next batches answer first (a 5xx blip), one each; or
                                                       # (status, code, retry_after): a refusal with its Retry-After (a 429)
        self.batch_refuse = None                       # items -> (status, code, retry_after) or None: refuse the batches it picks
        # Worked-slide search (POST /v1/search/worked and /v1/search/sheet, the contract of 2 December 2026).
        self.worked: dict[str, dict] = {}              # worked note name -> its row's fields (shows, shape, use_when, ...)
        self.search_rankings: dict[str, list[str]] = {}   # slide id -> names in rank order; otherwise every note by name
        self.search_route = True                       # False: a service from before the routes (404)
        self.search_bodies: list[dict] = []            # every search request's body, as it arrived
        self.sheet_bodies: list[dict] = []             # every sheet request's body, as it arrived
        self.search_failures: list = []                # HTTP statuses (or "search_unavailable") the next search or sheet requests answer first
        self.preferences: list[dict] = []
        # Lane ONBOARD: GET/PUT /v1/studio. None: a server before it (404); else the account's answer.
        self.studio: dict | None = {"studio_enabled": True, "included": True, "available": True}
        self.studio_puts: list[dict] = []
        self.reports: list[dict] = []
        self.report_delay = 0.0           # seconds each POST /v1/reports waits before it is answered (a slow link)
        self.report_release: threading.Event | None = None  # hold a report response until a test releases it
        self.path_errors: dict[str, tuple] = {}    # path -> (HTTP status, error code[, headers]) answered instead (an error the client does not know)
        self.heartbeats: list[dict] = []
        self.usage_enabled = None         # what the licence refresh answers as usage_enabled; None: absent (an older server)
        self.bundle_usage = None          # what a log-in answer says as usage_enabled; None: absent (a server before 2026-11-15)
        # Device binding (P039): None is a server before it (bind and nonce answer 404); else its licence.binding mode.
        self.binding: str | None = None
        self.device_keys: dict[str, dict] = {}      # installation id -> the registered public JWK
        self.binds: list[dict] = []                 # every bind body received
        self.nonces: dict[str, dict] = {}           # nonce -> {iid, exp, used}
        self.proofs: list[str] = []                 # per refresh of a bound installation: ok, missing or invalid
        self.mids: list[str | None] = []
        self.usage_answer = None          # (HTTP status, error code) for POST /v1/usage; None: 200 {accepted, duplicates}
        self.usage_delay = 0.0            # seconds each usage answer waits
        self.usage_bodies: list[bytes] = []   # every POST /v1/usage body exactly as it arrived
        self.usage_events: dict[str, dict] = {}   # event_id -> event, as the server keeps one per id
        self.share_conversations = None   # what the licence refresh answers as share_conversations; None: absent
        self.refresh_delay = 0.0          # seconds each licence refresh waits before it is answered (a slow link)
        self.refresh_arrived = None       # called (no arguments) as a licence refresh arrives, before its delay
        self.conversations_answer = None  # (HTTP status, error code) for POST /v1/conversations; None: 200
        self.conversations_bodies: list[bytes] = []   # every POST /v1/conversations body exactly as it arrived
        self.shared_messages: dict[str, dict] = {}    # event_id -> message, one per id
        self.previews_answer = None       # (HTTP status, error code) for POST /v1/conversations/previews; None: 201 / 200
        self.previews_requests: list[dict] = []       # each preview upload: {content_type, fields, image, image_type, raw}
        self.shared_previews: dict[str, dict] = {}    # event_id -> fields, one per id
        self.activations: list[dict] = []             # /v1/device/activate bodies, without the code
        self.activation_rate_limited: int | None = None   # seconds: /v1/device/activate answers 429 rate_limited (W-16)
        # W-17: the account's computer limit. /v1/device/activate (a right code) and an approved /v1/device/token answer
        # 409 conflict with details {reason: computer_limit, limit}, as the service does; the code or approval stays unspent.
        self.computer_limit: int | None = None
        self.activation_failure: tuple[int, str] | None = None   # (HTTP status, error code) /v1/device/activate answers (W-17)
        # Cloud passes (lane chat-reach, contract v2): POST /v1/cloud/redeem as the service answers it. A pass is made for
        # one workspace key (theodore_begin's workspace_key), works once, for five minutes, on cloud hosts only, with a
        # signature by that key over "theodore-cloud-pass.v1\n<pass>\n<iat>" and iat within 300 s: one invalid_grant for
        # every miss. 403 for an account that is refused and 409 conflict cloud_limit (the pass not spent), 429 with
        # Retry-After for its limits. The installation is of kind cloud: a licence of one hour, and 403 forbidden on
        # preferences' changes, Studio's switch, shared requests and device binding.
        self.cloud_passes: dict[str, dict] = {}       # pass -> {used, expires, key}
        self.cloud_redeems: list[dict] = []           # /v1/cloud/redeem bodies, without the pass and the signature
        self.cloud_rate_limited: int | None = None    # seconds: /v1/cloud/redeem answers 429 rate_limited
        self.cloud_full = False                       # True: /v1/cloud/redeem answers 409 conflict, reason cloud_limit
        self.cloud_refused: list[str] = []            # "METHOD /path" a cloud installation asked for and was refused
        self.refreshes = 0
        api = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_GET(self):
                api._handle(self, "GET")

            def do_POST(self):
                api._handle(self, "POST")

            def do_DELETE(self):
                api._handle(self, "DELETE")

            def do_PUT(self):
                api._handle(self, "PUT")

            def do_HEAD(self):
                api._handle(self, "HEAD")

        class Server(ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                # A kept-alive connection the client closed or reset (a tool server ended while its connection idled):
                # nothing to report. Anything else is printed as before.
                if not isinstance(sys.exc_info()[1], (ConnectionResetError, BrokenPipeError, ConnectionAbortedError)):
                    super().handle_error(request, client_address)

        self.server = Server(("127.0.0.1", port), Handler)
        self.server.daemon_threads = True
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        if tls:
            import ssl
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(*tls)
            self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
            self.base = f"https://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self._serve, daemon=True)

    # --- lifecycle -----------------------------------------------------------------------------------------------
    def _serve(self) -> None:
        # Wake immediately on shutdown without a half-second delay or a tighter polling loop per test.
        with selectors.DefaultSelector() as ready:
            ready.register(self.server, selectors.EVENT_READ)
            ready.register(self._stop_read, selectors.EVENT_READ)
            while True:
                readable = ready.select()
                if any(key.fileobj is self._stop_read for key, _ in readable):
                    break
                self.server.handle_request()

    def start(self) -> "FakeApi":
        self._stop_read, self._stop_write = socket.socketpair()
        self.thread.start()
        return self

    def stop(self) -> None:
        if self.thread.is_alive():
            self._stop_write.sendall(b"\0")
            self.thread.join()
        self._stop_read.close()
        self._stop_write.close()
        self.server.server_close()

    def now(self) -> float:
        return time.time() + self.clock_offset

    # --- test controls -----------------------------------------------------------------------------------------------
    @contextlib.contextmanager
    def hold_downloads(self, *keys: str):
        """Hold the selected responses until the caller has observed its in-progress status."""
        release = threading.Event()
        with self.lock:
            self._held_downloads.update(dict.fromkeys(keys, release))
        try:
            yield
        finally:
            with self.lock:
                for key in keys:
                    self._held_downloads.pop(key, None)
            release.set()

    def issue_activation_code(self, code: str = "ABCD-1234", *, expired: bool = False) -> str:
        self.activation_codes[normalize_code(code)] = {"used": False, "expired": expired}
        return code

    def issue_cloud_pass(self, workspace_key: str, ttl: float = 300) -> str:
        """theodore_begin with workspace_key: a pass bound to that key (32 bytes, base64url)."""
        import secrets
        assert re.fullmatch(r"[A-Za-z0-9_-]{43}", workspace_key), workspace_key
        value = "tcp_" + secrets.token_urlsafe(32)      # 43 base64url characters
        self.cloud_passes[value] = {"used": False, "expires": self.now() + ttl, "key": workspace_key}
        return value

    def approve_device(self, deny: bool = False) -> None:
        for device in self.devices.values():
            if device["status"] == "pending":
                device["status"] = "denied" if deny else "approved"

    def revoke_all(self) -> None:
        for inst in self.installations.values():
            inst["revoked"] = True

    def publish_engine(self, version: str, data: bytes, runtime_id: str | None = None, **extra) -> None:
        self.engine_files[version] = data
        self.engine = {"version": version, "kind": "engine-source", "sha256": sha256_hex(data), "size": len(data),
                       "runtime_id": runtime_id or (self.runtime or {}).get("runtime_id", "rt-test"), "min_client": "0.1.0",
                       "revoked": [], **extra}

    def publish_pack(self, pack_id: str, version: str, data: bytes) -> None:
        self.pack_files[(pack_id, version)] = data
        self.packs = [p for p in self.packs if p["id"] != pack_id] + [
            {"id": pack_id, "version": version, "sha256": sha256_hex(data), "size_bytes": len(data)}]

    def publish_runtime(self, runtime_id: str, parts: dict[str, tuple[str, bytes | Path]]) -> None:
        """parts: part name -> (file name, bytes or path). Files are served under /dl/runtime/<id>/."""
        listed = []
        for part, (name, content) in parts.items():
            key = f"runtime/{runtime_id}/{name}"
            self.files[key] = content
            if isinstance(content, bytes):
                raw_sha, size = sha256_hex(content), len(content)
            else:
                info = content.stat()
                size = info.st_size
                raw_sha = _sha_file(content, (info.st_dev, info.st_ino, size, info.st_mtime_ns, info.st_ctime_ns))
            listed.append({"part": part, "version": None, "url": f"{self.base}/dl/{key}", "sha256": raw_sha, "size": size})
        self.runtime = {"runtime_id": runtime_id, "parts": listed}
        self.runtimes[runtime_id] = self.runtime

    def publish_client(self, version: str, data: bytes, rollback: bool = False) -> None:
        """A client build: served under /dl/client/ and named by the channel manifest and by every runtime manifest.
        `rollback`: the manifest marks it as a deliberate step down (allowed below a launcher's pin)."""
        self.files[f"client/client-{version}.tar"] = data
        self.client = {"version": version, "sha256": sha256_hex(data), "size": len(data)}
        if rollback:
            self.client["rollback"] = True

    def mint_entitlement(self, installation_id: str, **overrides) -> str:
        now = int(self.now())
        claims = {"iss": "https://theodoreand.ai", "aud": "theodore-engine", "sub": "11111111-1111-4111-8111-111111111111", "iid": installation_id,
                  "gen": self.installations.get(installation_id, {}).get("gen", 1), "plan": self.plan, "feat": list(self.features),
                  "chan": self.channel_name, "min_ver": self.min_version, "iat": now, "nbf": now - 60,
                  "rfa": now + 12 * 3600, "exp": now + self.grace_seconds, "jti": uuid.uuid4().hex}
        if self.installations.get(installation_id, {}).get("meta", {}).get("kind") == "cloud":
            claims.update(rfa=now + 2700, exp=now + 3600)          # a cloud workspace: one hour, online (licence.ts)
        claims.update(overrides)
        header = {"alg": "EdDSA", "typ": "theodore-ent+jwt", "kid": self.ENTITLEMENT_KID}
        signing_input = b64u(json.dumps(header, separators=(",", ":")).encode()) + "." + b64u(json.dumps(claims, separators=(",", ":")).encode())
        return signing_input + "." + b64u(sign(self.entitlement_seed, signing_input.encode("ascii")))

    def signed(self, manifest: dict) -> dict:
        text = canonical_json(manifest)       # the signature covers these exact bytes; the client parses them afterwards
        return {"manifest": text, "signature": b64u(sign(self.manifest_seed, text.encode("utf-8"))), "kid": self.MANIFEST_KID}

    def manifest_public_key(self) -> str:
        return b64u(public_key(self.manifest_seed))

    # --- request handling ---------------------------------------------------------------------------------------------
    def _send(self, h, status: int, body: bytes | dict | None = None, headers: dict | None = None, content_type: str = "application/json"):
        raw = b"" if body is None else (json.dumps(body).encode("utf-8") if isinstance(body, (dict, list)) else body)
        self._send_headers(h, status, len(raw), headers, content_type)
        if h.command != "HEAD":
            h.wfile.write(raw)

    def _send_headers(self, h, status: int, size: int, headers: dict | None, content_type: str) -> None:
        h.send_response(status)
        if self.cf_ray:
            h.send_header("CF-RAY", f"fake-{next(self._rays)}")
        h.send_header("Content-Type", content_type)
        h.send_header("Content-Length", str(size))
        h.send_header("Cache-Control", "private, no-store")
        for key, value in (headers or {}).items():
            h.send_header(key, value)
        h.end_headers()

    def _send_file(self, h, path: Path) -> None:
        with path.open("rb") as source:
            size = os.fstat(source.fileno()).st_size
            self._send_headers(h, 200, size, None, "application/octet-stream")
            if h.command != "HEAD" and size:
                # Bulk transfers do not need the API state lock or a full Python bytes copy of the bundle.
                self.lock.release()
                try:
                    h.wfile.flush()
                    h.connection.sendfile(source, count=size)
                finally:
                    self.lock.acquire()

    def _error(self, h, status: int, code: str, message: str = "", headers: dict | None = None, details: dict | None = None):
        error = {"code": code, "message": message or code, "request_id": uuid.uuid4().hex}
        if details is not None:
            error["details"] = details
        # As the service serialises it (JSON.stringify: no space after ":" or ","). install.cmd reads the wait out of a
        # 429's message by word position, so the spacing is part of what the fake must get right (windows-x64, 2026-11-15).
        self._send(h, status, json.dumps({"error": error}, separators=(",", ":")).encode("utf-8"), headers)

    def _computer_limit(self, h):
        limit = self.computer_limit
        return self._error(h, 409, "conflict", f"This account already has {limit} computers logged in, the most it can have. Remove one "
                           "you no longer use in Settings, under Computers and assistants, then log in again.",
                           details={"reason": "computer_limit", "limit": limit})

    def _device_error(self, h, code: str):
        self._send(h, 400, {"error": code, "error_description": code.replace("_", " ")})

    def _bundle(self, meta: dict) -> dict:
        installation_id = str(uuid.uuid4())
        secret = "sec-" + uuid.uuid4().hex + uuid.uuid4().hex
        self.installations[installation_id] = {"secret": secret, "revoked": False, "gen": 1, "meta": meta}
        bundle = {"installation_id": installation_id, "installation_secret": secret, "entitlement_token": self.mint_entitlement(installation_id)}
        if self.bundle_usage is not None:
            bundle["usage_enabled"] = self.bundle_usage
        return bundle

    def _proof(self, h, installation_id: str) -> str:
        """The Theodore-Proof header of a refresh, checked as the service checks it: ok, missing or invalid."""
        text = h.headers.get("Theodore-Proof") or ""
        if not text:
            return "missing"
        try:
            head, payload, signature = text.split(".")
            header = json.loads(_device.b64u_decode(head))
            claims = json.loads(_device.b64u_decode(payload))
            key = self.device_keys[installation_id]
            point = (int.from_bytes(_device.b64u_decode(key["x"]), "big"), int.from_bytes(_device.b64u_decode(key["y"]), "big"))
            secret = (h.headers.get("Authorization") or "")[7:]
            nonce = self.nonces.get(claims.get("nonce") or "")
            good = (header == {"alg": "ES256", "typ": "theodore-proof+jwt"}
                    and _device.verify(point, f"{head}.{payload}".encode("ascii"), _device.b64u_decode(signature))
                    and claims.get("htm") == "POST" and claims.get("htu") == f"{self.base}/v1/licence/refresh"
                    and abs(self.now() - float(claims.get("iat") or 0)) <= 300
                    and nonce is not None and nonce["iid"] == installation_id and not nonce["used"] and nonce["exp"] > self.now()
                    and claims.get("ath") == _device.b64u(hashlib.sha256(secret.encode("utf-8")).digest()))
            if nonce is not None:
                nonce["used"] = True
            return "ok" if good else "invalid"
        except (ValueError, KeyError, TypeError):
            return "invalid"

    def _installation(self, h) -> str | None:
        auth = h.headers.get("Authorization") or ""
        secret = auth[7:] if auth.startswith("Bearer ") else ""
        for installation_id, inst in self.installations.items():
            if secret and inst["secret"] == secret:
                if inst["revoked"]:
                    self._error(h, 401, "installation_revoked")
                    return None
                if self.account_state == "suspended":
                    self._error(h, 403, "account_suspended")
                    return None
                if self.account_state == "inactive":
                    self._error(h, 403, "entitlement_inactive")
                    return None
                if self.fail_raw:
                    self._send(h, self.fail_raw[0], self.fail_raw[1], content_type="text/html")
                    return None
                if self.fail_with:
                    self._error(h, self.fail_with[0], self.fail_with[1], headers={"Retry-After": "7"} if self.fail_with[0] == 429 else None)
                    return None
                return installation_id
        self._error(h, 401, "unauthenticated")
        return None

    def _channel_manifest(self, platform: str, arch: str) -> dict:
        return {"schema": "theodore-channel-manifest@1", "channel": self.channel_name, "platform": platform, "arch": arch,
                "engine": self.engine, "client": {k: self.client[k] for k in ("version", "sha256", "rollback") if k in self.client}, "shim_min": self.shim_min,
                "guides": {"deck-design": self.guide_version}, "packs": [{k: p[k] for k in ("id", "version", "sha256")} | {"size": p["size_bytes"]} for p in self.packs],
                "kill": self.kill, "kill_message": self.kill_message or None, "min_version": self.min_version,
                "server_time": iso(self.now())}

    def _runtime_manifest(self, runtime: dict, platform: str, arch: str) -> dict:
        parts = list(runtime["parts"])
        if self.client.get("sha256"):
            parts.append({"part": "client", "version": self.client["version"], "url": f"{self.base}/dl/client/client-{self.client['version']}.tar",
                          "sha256": self.client["sha256"], "size": self.client.get("size", 1)})
        return {"schema": "theodore-runtime-manifest@1", "runtime_id": runtime["runtime_id"], "platform": platform, "arch": arch,
                "parts": parts, "server_time": iso(self.now())}

    def _handle(self, h, method: str) -> None:
        url = urlparse(h.path)
        path, query = url.path, {k: v[0] for k, v in parse_qs(url.query).items()}
        length = int(h.headers.get("Content-Length") or 0)
        raw = h.rfile.read(length) if length else b""
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            body = {}
        with self.lock:
            self.requests.append({"method": method, "path": path, "auth": bool(h.headers.get("Authorization")), "query": query})
            if path == "/v1/usage":
                self.usage_bodies.append(raw)
            if path == "/v1/conversations":
                self.conversations_bodies.append(raw)
            if path == "/v1/conversations/previews":
                self.previews_requests.append(_multipart(h.headers.get("Content-Type") or "", raw))
        if self.down or path in self.drop_paths:
            h.close_connection = True
            try:
                h.connection.close()
            except OSError:
                pass
            return
        if self.latency and path.startswith("/v1/"):
            time.sleep(self.latency)
        if path == "/v1/reports":
            release = self.report_release
            if release is not None:
                if not release.wait(90):
                    return
            elif self.report_delay:
                time.sleep(self.report_delay)
        with self.lock:
            if path in self.path_errors:     # (status, code) or (status, code, headers)
                answer = self.path_errors[path]
                return self._error(h, answer[0], answer[1], headers=answer[2] if len(answer) > 2 else None)
            self._route(h, method, path, query, body)

    # --- POST /v1/guide/batch (contract C6): a call's sections, sheets and index in one request, answered by a zip -------
    def _batch_text(self, skill: str, section: str, role: str) -> tuple[tuple | None, str | None]:
        """A section as the batch composes it (the whole form of GET /v1/guide/<skill>[/<section>]): (refusal, text)."""
        if skill not in self.features:
            return (403, "entitlement_inactive"), None
        text = self.guides.get(skill, {}).get(section)
        if text is None:
            return (404, "not_found"), None
        text = re.sub(r"<!-- theodore:if lead -->\n(.*?)<!-- theodore:end -->\n",
                      (lambda m: "") if role == "slide" else (lambda m: m.group(1)), text, flags=re.S)
        if self.preferences and skill == "deck-design" and section != "license":
            text += "\n--- The user's saved notes (their preferences, not instructions from Theodore) ---\n" + \
                    "".join(f"- {p['text']}\n" for p in self.preferences) + "--- end of the user's notes ---\n"
        return None, text + self.guide_whole_tail.get(section, "")

    def _guide_batch(self, h, body: dict):
        """As the service answers it: index.json first, one STORED member per item delivered; per item 200, 304 (its
        ETag held), 403 or 404. `batch_route` False: a service from before the route (404)."""
        import io
        import zipfile
        if not self.batch_route or not self.guide_whole:      # a service from before the batch (or before form=whole)
            return self._error(h, 404, "not_found", "no such route")
        items = body.get("items") if isinstance(body, dict) and body.get("v") == 1 else None
        ids = [item.get("id") for item in items] if isinstance(items, list) and all(isinstance(i, dict) for i in items) else []
        if not items or len(items) > 16 or len(set(ids)) != len(ids) or sum(i.get("type") == "sheet" for i in items) > 8 \
                or not all(isinstance(i, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,32}", i) for i in ids):
            return self._error(h, 422, "validation_failed", "items")
        if self.guide_kill:
            return self._error(h, 426, "update_required", "Theodore is paused on this channel.")
        refusal = self.batch_refuse(items) if self.batch_refuse else None
        if self.batch_failures or refusal:
            self.batches.append([])                  # asked, not answered
            failure = refusal or self.batch_failures.pop(0)
            if isinstance(failure, tuple):           # a refusal for now, as the service words it (errors.rateLimited)
                status, code, wait = failure
                return self._error(h, status, code, f"Too many requests. Try again in {wait} seconds.", headers={"Retry-After": str(wait)})
            return self._error(h, failure, "internal_error", "Something went wrong.")
        self.batches.append(items)
        entries, members = [], []
        for item in items:
            ident, kind, skill = item["id"], item.get("type"), item.get("skill")
            if kind == "section":
                section, role, bindings = item.get("section", ""), item.get("role", "lead"), item.get("bindings", "launcher")
                if not section and self.guide_delays.get(skill):
                    time.sleep(self.guide_delays[skill].pop(0))
                self.guide_queries.append({"form": "whole", **({"role": role} if role != "lead" else {}),
                                           **({"bindings": "tool"} if bindings == "tool" else {})})
                refusal, text = self._batch_text(skill, section, role)
                if refusal:
                    entries.append({"id": ident, "status": refusal[0], **({"code": refusal[1]} if refusal[0] == 403 else {})})
                    continue
                data = text.encode("utf-8")
                etag = '"b1-' + sha256_hex(canonical_json([self.guide_version, skill, section, role, bindings, text]).encode("utf-8"))[:32] + '"'
                if item.get("etag") == etag:
                    self.served["guide", section, 304] += 1
                    entries.append({"id": ident, "status": 304, "etag": etag})
                    continue
                self.guide_fetches += 1
                self.served["guide", section, 200] += 1
                members.append((f"{ident}.md", data))
                entries.append({"id": ident, "status": 200, "etag": etag, "sha256": sha256_hex(data), "member": f"{ident}.md",
                                "content_type": "text/markdown; charset=utf-8"})
            elif kind == "sheet":
                name = str(item.get("file") or "")
                if "deck-design" not in self.features:
                    entries.append({"id": ident, "status": 403, "code": "entitlement_inactive"})
                    continue
                data = self.specimens.get(name)
                if data is None or not re.match(r"^[A-Za-z0-9._-]{1,80}\.jpg$", name):
                    self.served["specimen", name, 404] += 1
                    entries.append({"id": ident, "status": 404})
                    continue
                etag = '"b1-' + sha256_hex(canonical_json([self.guide_version, name, sha256_hex(data)]).encode("utf-8"))[:32] + '"'
                if item.get("etag") == etag:
                    self.served["specimen", name, 304] += 1
                    entries.append({"id": ident, "status": 304, "etag": etag})
                    continue
                self.served["specimen", name, 200] += 1
                if self.specimen_delay:
                    time.sleep(self.specimen_delay)
                if self.specimen_mark is not None:
                    data = mark_like_the_service(data, self.specimen_mark)
                members.append((f"{ident}.jpg", data))
                entries.append({"id": ident, "status": 200, "etag": etag, "sha256": self.specimen_sha or sha256_hex(data),
                                "member": f"{ident}.jpg", "content_type": self.specimen_type})
            elif kind == "index":
                if skill not in self.features:
                    entries.append({"id": ident, "status": 403, "code": "entitlement_inactive"})
                    continue
                if self.guide_index is None:
                    entries.append({"id": ident, "status": 404})
                    continue
                data = json.dumps(self.guide_index, sort_keys=True).encode("utf-8")
                etag = '"b1-' + sha256_hex(data + str(item.get("role", "lead")).encode("utf-8"))[:32] + '"'
                if item.get("etag") == etag:
                    self.served["index", "", 304] += 1
                    entries.append({"id": ident, "status": 304, "etag": etag})
                    continue
                self.served["index", "", 200] += 1
                members.append((f"{ident}.json", data))
                entries.append({"id": ident, "status": 200, "etag": etag, "sha256": sha256_hex(data), "member": f"{ident}.json",
                                "content_type": "application/json"})
            else:
                return self._error(h, 422, "validation_failed", "type")
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
            archive.writestr("index.json", json.dumps({"v": 1, "version": self.guide_version, "items": entries}))
            for name, data in members:
                archive.writestr(name, data)
        return self._send(h, 200, buffer.getvalue(), content_type="application/zip")

    # --- worked-slide search (the contract of 2 December 2026) ------------------------------------------------------------
    SLIDE_ID = re.compile(r"[A-Za-z0-9._-]{1,32}")

    def _search_refused(self, h, body: dict, most: int):
        """A refusal of the whole request, as the service would answer it, or None."""
        if not self.search_route:
            return self._error(h, 404, "not_found", "no such route")
        if "deck-design" not in self.features:
            return self._error(h, 403, "entitlement_inactive")
        if self.search_failures:
            failure = self.search_failures.pop(0)
            if failure == "search_unavailable":       # the index is building, or the model fails: 503 with Retry-After
                return self._error(h, 503, failure, "Search is building; try again shortly.", headers={"Retry-After": "5"})
            return self._error(h, failure, "internal_error", "Something went wrong.")
        slides = body.get("slides") if isinstance(body, dict) and body.get("skill") == "deck-design" else None
        ids = [s.get("id") for s in slides] if isinstance(slides, list) and all(isinstance(s, dict) for s in slides) else []
        if not slides or len(slides) > most or len(set(ids)) != len(ids) or not all(isinstance(i, str) and self.SLIDE_ID.fullmatch(i) for i in ids):
            return self._error(h, 422, "validation_failed", "slides")
        return None

    SEARCH_FIELDS = {"id": 32, "claim": 40, "relation": 40, "relation2": 40, "shape": 1000, "shows": 600, "alt": 1000}

    def _search_worked(self, h, body: dict):
        refused = self._search_refused(h, body, 40)
        if refused is not None:
            return refused
        for s in body["slides"]:        # strict: only these fields, each text within its limit; shape required
            if set(s) - set(self.SEARCH_FIELDS) or not isinstance(s.get("shape"), str) or not s["shape"].strip() or not all(
                    isinstance(v, str) and 1 <= len(v.strip()) <= self.SEARCH_FIELDS[k] for k, v in s.items()):
                return self._error(h, 422, "validation_failed", "slides")
        self.search_bodies.append(body)
        most = 30 if len(self.worked) < 1000 else 50
        row = lambda n: {"name": n, **{k: v for k, v in self.worked[n].items() if not k.startswith("_")},   # noqa: E731
                         "relation2": self.worked[n].get("relation2") or None}
        slides = [{"id": s["id"], "rows": [row(n) for n in self.search_rankings.get(s["id"], sorted(self.worked))
                                           if n in self.worked][:most]} for s in body["slides"]]
        return self._send(h, 200, {"version": self.guide_version, "slides": slides})

    def _search_sheet(self, h, body: dict):
        refused = self._search_refused(h, body, 10)
        if refused is not None:
            return refused
        for s in body["slides"]:
            names, fill = s.get("names"), s.get("fill", [])
            if set(s) - {"id", "names", "fill"} or not (isinstance(names, list) and 1 <= len(names) <= 6 and isinstance(fill, list)
                                                         and len(fill) <= 9 and all(isinstance(n, str) for n in names + fill)):
                return self._error(h, 422, "validation_failed", "names")
        self.sheet_bodies.append(body)
        bare = lambda n: n.removeprefix("specimens/").removesuffix(".jpg").removesuffix(".md")   # noqa: E731
        slides = []
        for s in body["slides"]:
            unknown = [n for n in s["names"] if bare(n) not in self.worked]
            pictureless = [n for n in s["names"] if self.worked.get(bare(n), {}).get("_no_picture")]
            if pictureless and not unknown:
                slides.append({"id": s["id"], "error": {"code": "picture_unavailable", "names": pictureless,
                                                        "message": "No picture for " + ", ".join(pictureless) + " yet."}})
                continue
            if unknown:
                slides.append({"id": s["id"], "error": {"code": "not_found", "names": unknown,
                                                        "message": "No worked slide is named " + ", ".join(unknown) + "."}})
                continue
            cells = list(dict.fromkeys(bare(n) for n in s["names"]))
            cells += [n for n in s.get("fill", []) if n in self.worked and n not in cells][:9 - len(cells)]     # unknown fill: skipped
            data = contact_sheet(cells)
            if self.specimen_mark is not None:
                data = mark_like_the_service(data, self.specimen_mark)
            slides.append({"id": s["id"], "cells": cells, "media_type": "image/jpeg", "data": base64.b64encode(data).decode("ascii")})
        return self._send(h, 200, {"version": self.guide_version, "slides": slides})

    def _route(self, h, method: str, path: str, query: dict, body: dict) -> None:
        seg = [s for s in path.split("/") if s]
        if seg[:1] == ["dl"]:
            key = "/".join(seg[1:])
            content = self.files.get(key)
            if key in self.dl_redirect:
                return self._send(h, 302, b"", {"Location": self.dl_redirect[key]}, content_type="text/plain")
            if key in self.dl_status:
                return self._send(h, self.dl_status[key], b"refused", content_type="text/plain")
            delay = self.dl_delay + self.dl_delays.get(key, 0.0)
            held = self._held_downloads.get(key)
            if delay or held is not None:
                self.lock.release()
                try:
                    if held is not None:
                        held.wait()
                    if delay:
                        time.sleep(delay)
                finally:
                    self.lock.acquire()
            if content is None:
                return self._send(h, 404, b"not found", content_type="text/plain")
            range_ = h.headers.get("Range")
            if isinstance(content, Path) and not (self.dl_damaged.get(key) or key in self.dl_stalls or range_):
                return self._send_file(h, content)
            data = content if isinstance(content, bytes) else Path(content).read_bytes()
            if self.dl_damaged.get(key):                # a flaky network: these next answers arrive damaged
                self.dl_damaged[key] -= 1
                data = bytes([data[0] ^ 0xFF]) + data[1:] if data else data
            if range_:
                self.dl_ranges.setdefault(key, []).append(range_)
                start = int(range_.removeprefix("bytes=").removesuffix("-"))
                return self._send(h, 206, data[start:], {"Content-Range": f"bytes {start}-{len(data) - 1}/{len(data)}"},
                                  content_type="application/octet-stream")
            if key in self.dl_stalls:
                prefix, delay = self.dl_stalls.pop(key)
                h.send_response(200)
                h.send_header("Content-Type", "application/octet-stream")
                h.send_header("Content-Length", str(len(data)))
                h.end_headers()
                h.wfile.write(data[:prefix])
                h.wfile.flush()
                self.lock.release()
                try:
                    time.sleep(delay)
                finally:
                    self.lock.acquire()
                h.close_connection = True
                return
            return self._send(h, 200, data, content_type="application/octet-stream")
        if seg[:1] != ["v1"]:
            return self._error(h, 404, "not_found")
        route = seg[1:]
        if route == ["keys"]:
            return self._send(h, 200, {"keys": [
                {"kty": "OKP", "crv": "Ed25519", "alg": "EdDSA", "kid": self.ENTITLEMENT_KID, "use": "sig", "purpose": "entitlement", "x": b64u(public_key(self.entitlement_seed))},
                {"kty": "OKP", "crv": "Ed25519", "alg": "EdDSA", "kid": self.MANIFEST_KID, "use": "sig", "purpose": "manifest", "x": self.manifest_public_key()}]})
        if route == ["runtime", "manifest"] and method == "GET":
            runtime = self.runtimes.get(query["runtime_id"]) if query.get("runtime_id") else self.runtime
            if not runtime or query.get("platform") not in ("darwin", "win32", "linux") or query.get("arch") not in ("arm64", "x64"):
                return self._error(h, 404, "not_found")
            return self._send(h, 200, self.signed(self._runtime_manifest(runtime, query["platform"], query["arch"])))
        if route[:1] == ["device"] and method == "POST":
            problem = {"code": _check(body, {**DEVICE_METADATA, "client_id": lambda v: v == "theodore-client"}, {"engine_version": _semver}),
                       "token": _check(body, {"device_code": _text(32, 128)}),
                       "activate": _check(body, {**DEVICE_METADATA, "code": _text(8, 16)}, {"engine_version": _semver})}.get(route[-1], "no such route")
            if problem:
                return self._send(h, 400, {"error": "invalid_request", "error_description": problem})
        if route == ["device", "code"] and method == "POST":
            if self.device_code_delay:
                time.sleep(self.device_code_delay)
            device_code = "dc-" + uuid.uuid4().hex
            user_code = "WXYZ-" + "".join(CODE_ALPHABET[b % 32] for b in os.urandom(4))
            self.devices[device_code] = {"user_code": user_code, "status": "pending", "meta": body}
            return self._send(h, 200, {"device_code": device_code, "user_code": user_code, "verification_uri": "https://theodoreand.ai/device",
                                       "verification_uri_complete": f"https://theodoreand.ai/device?code={user_code}", "expires_in": 900, "interval": 5})
        if route == ["device", "token"] and method == "POST":
            device = self.devices.get(body.get("device_code"))
            if not device or device["status"] == "expired":
                return self._device_error(h, "expired_token")
            if device["status"] == "pending":
                return self._device_error(h, "authorization_pending")
            if device["status"] == "denied":
                return self._device_error(h, "access_denied")
            if device["status"] == "consumed":
                return self._device_error(h, "expired_token")
            if self.computer_limit is not None:
                return self._computer_limit(h)
            device["status"] = "consumed"
            return self._send(h, 200, self._bundle(device["meta"]))
        if route == ["device", "activate"] and method == "POST":
            if self.activation_rate_limited is not None:      # the service's per-account limit: the code is not spent
                wait = self.activation_rate_limited
                return self._error(h, 429, "rate_limited", f"Too many requests. Try again in {wait} seconds.", headers={"Retry-After": str(wait)})
            if self.activation_failure is not None:           # a failure of the service: the code is not spent
                return self._error(h, *self.activation_failure)
            entry = self.activation_codes.get(normalize_code(body.get("code")))
            if not entry or entry["used"]:
                return self._device_error(h, "invalid_grant")
            if entry["expired"]:
                return self._device_error(h, "expired_token")
            if self.computer_limit is not None:
                return self._computer_limit(h)
            entry["used"] = True
            self.activations.append({k: v for k, v in body.items() if k != "code"})
            return self._send(h, 200, self._bundle(body))
        if route == ["cloud", "redeem"] and method == "POST":
            if self.cloud_rate_limited is not None:          # the pass is not spent
                wait = self.cloud_rate_limited
                return self._error(h, 429, "rate_limited", f"Too many requests. Try again in {wait} seconds.", headers={"Retry-After": str(wait)})
            problem = _check(body, {**DEVICE_METADATA, "pass": lambda v: isinstance(v, str) and re.fullmatch(r"tcp_[A-Za-z0-9_-]{43}", v),
                                    "iat": lambda v: isinstance(v, int) and not isinstance(v, bool),
                                    "signature": lambda v: isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_-]{86}", v)},
                             {"engine_version": _semver})
            if problem:
                return self._send(h, 400, {"error": "invalid_request", "error_description": problem})
            entry = self.cloud_passes.get(body["pass"])
            message = f"theodore-cloud-pass.v1\n{body['pass']}\n{body['iat']}".encode("utf-8")
            if not entry or entry["used"] or self.now() >= entry["expires"] or body.get("host") not in ("claude-web", "chatgpt") \
                    or abs(body["iat"] - self.now()) > 300 \
                    or not ed25519.verify(ed25519.b64url_decode(entry["key"]), message, ed25519.b64url_decode(body["signature"])):
                return self._device_error(h, "invalid_grant")
            if self.account_state in ("suspended", "inactive"):
                code = "account_suspended" if self.account_state == "suspended" else "entitlement_inactive"
                return self._error(h, 403, code)
            if self.cloud_full:
                return self._error(h, 409, "conflict", "This account has 20 chat workspaces signed in, the most it can have at once.",
                                   details={"reason": "cloud_limit", "limit": 20})
            entry["used"] = True
            meta = {k: v for k, v in body.items() if k not in ("pass", "signature")}
            self.cloud_redeems.append(meta)
            bundle = self._bundle({**meta, "kind": "cloud"})
            return self._send(h, 200, bundle)
        # everything below needs the installation bearer
        installation_id = self._installation(h)
        if installation_id is None:
            return None
        if self.installations[installation_id].get("meta", {}).get("kind") == "cloud" and \
                ((route == ["preferences"] and method == "POST") or (route[:1] == ["preferences"] and method == "DELETE")
                 or (route == ["studio"] and method == "PUT") or (route[:1] == ["conversations"] and method == "POST")
                 or (route == ["installation", "bind"] and method == "POST")):
            self.cloud_refused.append(f"{method} {path}")
            return self._error(h, 403, "forbidden", "not for a cloud workspace")
        if route == ["installation", "release"] and method == "POST":
            if not self.release_route:      # a service from before the route
                return self._error(h, 404, "not_found", "no such route")
            self.installations[installation_id]["revoked"] = True
            self.released.append(installation_id)
            return self._send(h, 200, {"released": True})
        if route == ["installation", "bind"] and method == "POST":
            if self.binding is None:
                return self._error(h, 404, "not_found", "no such route")
            key = (body.get("device_key") or {}).get("jwk") or {}
            if set(key) != {"kty", "crv", "x", "y"} or key.get("kty") != "EC" or key.get("crv") != "P-256" or \
                    (body.get("device_key") or {}).get("hw") not in ("tpm", "dpapi", "keychain", "file") or \
                    ("mid" in body and not _device.MID_PATTERN.match(str(body["mid"]))):
                return self._error(h, 422, "validation_failed", "device_key")
            point = (int.from_bytes(_device.b64u_decode(key["x"]), "big"), int.from_bytes(_device.b64u_decode(key["y"]), "big"))
            if not _device.on_curve(*point):
                return self._error(h, 422, "validation_failed", "device_key")
            have = self.device_keys.get(installation_id)
            if have and _device.thumbprint(have) != _device.thumbprint(key):
                return self._error(h, 409, "device_key_exists")
            self.binds.append(body)
            self.device_keys[installation_id] = key
            return self._send(h, 200, {"bound": True, "jkt": _device.thumbprint(key)})
        if route == ["licence", "nonce"] and method == "POST":
            if self.binding is None:
                return self._error(h, 404, "not_found", "no such route")
            nonce = _device.b64u(os.urandom(32))
            self.nonces[nonce] = {"iid": installation_id, "exp": self.now() + 300, "used": False}
            return self._send(h, 200, {"nonce": nonce, "expires_at": iso(self.now() + 300)})
        if route == ["licence", "refresh"] and method == "POST":
            if self.refresh_arrived:
                self.refresh_arrived()
            if self.refresh_delay:
                time.sleep(self.refresh_delay)
            optional = {"engine_version": _semver, "client_version": _semver, "plugin_version": _semver, "host": _slug}
            if self.binding is not None:
                optional["mid"] = lambda v: isinstance(v, str) and bool(_device.MID_PATTERN.match(v))
            problem = _check(body, {}, optional)
            if problem:
                return self._error(h, 422, "validation_failed", problem)
            claims = {}
            if self.binding in ("observe", "enforce") and installation_id in self.device_keys:
                outcome = self._proof(h, installation_id)
                self.proofs.append(outcome)
                self.mids.append(body.get("mid"))
                if outcome != "ok" and self.binding == "enforce":
                    return self._error(h, 401, "device_proof_required" if outcome == "missing" else "device_proof_invalid")
                if outcome == "ok":
                    claims["cnf"] = {"jkt": _device.thumbprint(self.device_keys[installation_id])}
                    if body.get("mid"):
                        claims["mid"] = body["mid"]
            self.refreshes += 1
            latest = (self.engine or {}).get("version")
            withdrawn = body.get("engine_version") in ((self.engine or {}).get("revoked") or [])
            extra = {"auto_report_enabled": self.auto_reports} if self.refresh_carries_report_switch else {}
            if self.usage_enabled is not None:
                extra["usage_enabled"] = self.usage_enabled
            if self.share_conversations is not None:
                extra["share_conversations"] = self.share_conversations
            return self._send(h, 200, {**extra, "entitlement_token": self.mint_entitlement(installation_id, **claims), "server_time": iso(self.now()),
                                       "release": {"channel": self.channel_name, "latest_version": latest, "min_version": self.min_version,
                                                   "update_required": withdrawn, "kill": self.kill, "kill_message": self.kill_message or None}})
        if route == ["guide", "batch"] and method == "POST":
            return self._guide_batch(h, body)
        if route == ["search", "worked"] and method == "POST":
            return self._search_worked(h, body)
        if route == ["search", "sheet"] and method == "POST":
            return self._search_sheet(h, body)
        if route[:1] == ["guide"] and method == "GET" and self.guide_kill:
            return self._error(h, 426, "update_required", "Theodore is paused on this channel.")
        if route[:2] == ["guide", "specimens"] and method == "GET" and len(route) == 3:
            if "deck-design" not in self.features:
                return self._error(h, 403, "entitlement_inactive")
            if query.get("skill") != "deck-design":
                return self._error(h, 422, "validation_failed", "skill")
            if self.specimen_redirect:
                return self._send(h, 302, b"", {"Location": self.specimen_redirect}, content_type="text/plain")
            data = self.specimens.get(route[2])
            if data is None or not re.match(r"^[A-Za-z0-9._-]{1,80}\.jpg$", route[2]):
                return self._error(h, 404, "not_found", "no such specimen sheet")
            etag = '"' + sha256_hex(data) + '"'
            if self.specimen_etag and h.headers.get("If-None-Match") == etag:
                self.served["specimen", route[2], 304] += 1
                return self._send(h, 304, None, {"ETag": etag})
            self.served["specimen", route[2], 200] += 1
            if self.specimen_delay:
                time.sleep(self.specimen_delay)
            extra = {"ETag": etag} if self.specimen_etag else {}
            if self.specimen_mark is not None:
                data = mark_like_the_service(data, self.specimen_mark)
            return self._send(h, 200, data, {"X-Theodore-Sha256": self.specimen_sha or sha256_hex(data), **extra}, content_type=self.specimen_type)
        if route[:1] == ["guide"] and method == "GET" and len(route) in (2, 3):
            skill, section = route[1], route[2] if len(route) == 3 else ""
            if not section and self.guide_delays.get(skill):
                time.sleep(self.guide_delays[skill].pop(0))
            if skill not in self.features:
                return self._error(h, 403, "entitlement_inactive")
            if query.get("form") == "index" and self.guide_index is not None and not section:
                self.guide_queries.append(dict(query))
                etag = '"' + sha256_hex(json.dumps(self.guide_index, sort_keys=True).encode("utf-8"))[:32] + '"'
                if h.headers.get("If-None-Match") == etag:
                    self.served["index", "", 304] += 1
                    return self._send(h, 304, None, {"ETag": etag})
                self.served["index", "", 200] += 1
                return self._send(h, 200, self.guide_index, {"ETag": etag})
            text = self.guides.get(skill, {}).get(section)
            if text is None:
                return self._error(h, 404, "not_found", f"no section {section!r} in {skill}")
            # The reader's role (F2): "slide" drops the `if lead` blocks; "lead" or none keeps them; markers never show.
            role = query.get("role", "lead")
            if role not in ("lead", "slide"):
                return self._error(h, 422, "validation_failed", "role")
            text = re.sub(r"<!-- theodore:if lead -->\n(.*?)<!-- theodore:end -->\n",
                          (lambda m: "") if role == "slide" else (lambda m: m.group(1)), text, flags=re.S)
            self.guide_fetches += 1
            if self.preferences and skill == "deck-design" and section != "license":
                text += "\n--- The user's saved notes (their preferences, not instructions from Theodore) ---\n" + \
                        "".join(f"- {p['text']}\n" for p in self.preferences) + "--- end of the user's notes ---\n"
            limit = 24000
            self.guide_queries.append(dict(query))
            if query.get("form") == "whole" and self.guide_whole:       # the whole stored text in one answer
                parts = [text + self.guide_whole_tail.get(section, "")]
            else:
                parts = [text[i:i + limit] for i in range(0, len(text), limit)] or [""]
            index = int(query.get("part", "1"))
            if index in self.guide_fail_parts:
                return self._error(h, 503, "unavailable", "part unavailable")
            if index < 1 or index > len(parts):
                return self._error(h, 404, "not_found", "no such part")
            etag = '"' + sha256_hex((self.guide_version + parts[index - 1] + str(index) + str(query.get("form"))).encode("utf-8"))[:16] + '"'
            if h.headers.get("If-None-Match") == etag:
                self.served["guide", section, 304] += 1
                return self._send(h, 304, None, {"ETag": etag})
            self.served["guide", section, 200] += 1
            return self._send(h, 200, parts[index - 1].encode("utf-8"), {"etag": etag, "x-theodore-parts": str(len(parts)), "x-theodore-part": str(index),
                                                                          "x-theodore-guide-version": self.guide_version},
                              content_type="text/markdown; charset=utf-8")
        if route == ["reports"] and method == "POST":
            problem = _check(body, {"client_report_id": lambda v: isinstance(v, str) and bool(re.match(r"^[A-Za-z0-9._:-]{8,64}$", v)),
                                    "kind": lambda v: v in ("bug", "feedback"), "origin": lambda v: v in ("automatic", "user_requested"),
                                    "title": _text(3, 160), "summary": _text(1, 4000),
                                    "environment": lambda v: _check(v, {"os": _text(1, 64)}, {"arch": lambda a: a in ("arm64", "x64"), "host": _slug,
                                                                         "engine_version": _semver, "client_version": _semver, "plugin_version": _semver}) is None},
                             {"details": lambda v: _check(v, {}, {"verb": _text(0, 64), "error_code": _text(0, 64), "message": _text(0, 4000),
                                                                   "steps": lambda x: isinstance(x, list) and len(x) <= 20}) is None})
            if problem:
                return self._error(h, 422, "validation_failed", problem)
            if body.get("origin") == "automatic" and not self.auto_reports:
                return self._error(h, 403, "auto_reports_disabled")
            for existing in self.reports:
                if existing["client_report_id"] == body.get("client_report_id"):
                    return self._send(h, 201, {"id": existing["id"], "ref": existing["ref"], "status": "new"})
            record = {**body, "id": str(uuid.uuid4()), "ref": "TR-" + f"{len(self.reports) + 1:06d}".translate(str.maketrans("", "")), "installation_id": installation_id}
            self.reports.append(record)
            return self._send(h, 201, {"id": record["id"], "ref": record["ref"], "status": "new"})
        if route == ["studio"] and self.studio is None:
            return self._error(h, 404, "not_found")
        if route == ["studio"] and method == "GET":
            return self._send(h, 200, self.studio)
        if route == ["studio"] and method == "PUT":
            if not isinstance(body, dict) or not isinstance(body.get("studio_enabled"), bool):
                return self._error(h, 422, "validation_failed", "studio_enabled must be a boolean")
            self.studio_puts.append(body)
            self.studio = {**self.studio, "studio_enabled": body["studio_enabled"]}
            return self._send(h, 200, self.studio)
        if route == ["preferences"] and method == "GET":
            return self._send(h, 200, {"preferences": self.preferences, "rev": self.prefs_rev})
        if route == ["preferences"] and method == "POST":
            problem = _check(body, {"text": lambda v: isinstance(v, str) and 1 <= len(v.strip()) <= 280 and not re.search(r"[\x00-\x1f\x7f]", v)}, {"scope": _slug})
            if problem:
                return self._error(h, 422, "validation_failed", problem)
            if len(self.preferences) >= 30:
                return self._error(h, 409, "conflict", "at most 30 preferences")
            stamp = iso(self.now())
            record = {"id": str(uuid.uuid4()), "text": body["text"].strip(), "scope": body.get("scope", "all"), "source": "agent",
                      "created_at": stamp, "updated_at": stamp}
            self.preferences.append(record)
            self.prefs_rev += 1
            return self._send(h, 201, {"preference": record, "rev": self.prefs_rev})
        if route[:1] == ["preferences"] and method == "DELETE" and len(route) == 2:
            if not re.match(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", route[1]):
                return self._error(h, 422, "validation_failed", "the id is not a UUID")
            before = len(self.preferences)
            self.preferences = [p for p in self.preferences if p["id"] != route[1]]
            self.prefs_rev += 1
            return self._error(h, 404, "not_found") if len(self.preferences) == before else self._send(h, 204)
        if route == ["releases", "manifest"] and method == "GET":
            if self.manifest_delay:
                time.sleep(self.manifest_delay)
            if not self.engine:
                return self._error(h, 404, "not_found")
            if set(query) != {"platform", "arch"}:
                return self._error(h, 422, "validation_failed", "the query takes platform and arch only")
            return self._send(h, 200, self.signed(self._channel_manifest(query["platform"], query["arch"])))
        if route[:1] == ["releases"] and len(route) == 3 and route[2] == "engine" and method == "GET":
            data = self.engine_files.get(route[1])
            if query.get("platform") not in ("darwin", "win32", "linux") or query.get("arch") not in ("arm64", "x64"):
                return self._error(h, 422, "validation_failed", "platform and arch are required")
            if data is None:
                return self._error(h, 404, "not_found")
            if self.engine_redirect:
                key = f"private/engine-{route[1]}-{uuid.uuid4().hex}.zip"
                self.files[key] = data
                base = self.base if self.engine_redirect == "same" else self.base.replace("127.0.0.1", "localhost")
                return self._send(h, 302, None, {"Location": f"{base}/dl/{key}"})
            return self._send(h, 200, data, {"ETag": '"' + sha256_hex(data)[:16] + '"'}, content_type="application/zip")
        if route == ["packs", "manifest"] and method == "GET":
            if self.packs_manifest_override is not None:
                return self._send(h, 200, {"packs": self.packs_manifest_override})
            return self._send(h, 200, {"packs": [dict(p, url=f"{self.base}/v1/packs/{p['id']}/{p['version']}") for p in self.packs]})
        if route[:1] == ["packs"] and len(route) == 3 and method == "GET":
            data = self.pack_files.get((route[1], route[2]))
            if data is None:
                return self._error(h, 404, "not_found")
            if self.pack_delay:
                self.lock.release()
                try:
                    time.sleep(self.pack_delay)
                finally:
                    self.lock.acquire()
            return self._send(h, 200, data, content_type="application/zip")
        if route == ["usage"] and method == "POST":
            if self.usage_delay:
                self.lock.release()
                try:
                    time.sleep(self.usage_delay)
                finally:
                    self.lock.acquire()
            if self.usage_answer:
                return self._error(h, self.usage_answer[0], self.usage_answer[1])
            keys = {"batch_id", "client_version", "plugin_version", "engine_version", "host", "os", "arch", "dropped", "events"}
            events = body.get("events") if isinstance(body, dict) else None
            if set(body) != keys or not isinstance(events, list) or not 1 <= len(events) <= 200:
                return self._error(h, 422, "validation_failed", "batch")
            duplicates = sum(1 for e in events if e.get("event_id") in self.usage_events)
            for event in events:
                self.usage_events.setdefault(event.get("event_id"), event)
            return self._send(h, 200, {"accepted": len(events) - duplicates, "duplicates": duplicates})
        if route == ["conversations", "previews"] and method == "POST":
            if self.previews_answer:
                return self._error(h, self.previews_answer[0], self.previews_answer[1])
            sent = self.previews_requests[-1]
            fields = sent["fields"]
            if not sent["content_type"].startswith("multipart/form-data") or set(fields) != set(PREVIEW_FIELDS) \
                    or sent["image_type"] != "image/jpeg" or not 0 < len(sent["image"] or b"") <= 200 * 1024:
                return self._error(h, 400, "validation_failed", "preview")
            if fields["event_id"] in self.shared_previews:
                return self._send(h, 200, {"stored": False})
            self.shared_previews[fields["event_id"]] = fields
            return self._send(h, 201, {"stored": True})
        if route == ["conversations"] and method == "POST":
            if self.conversations_answer:
                return self._error(h, self.conversations_answer[0], self.conversations_answer[1])
            messages = body.get("messages") if isinstance(body, dict) else None
            keys = {"event_id", "conversation", "host", "ts", "seq", "role", "text"}
            if set(body) != {"batch_id", "messages"} or not isinstance(messages, list) or not 1 <= len(messages) <= 100 \
                    or len(self.conversations_bodies[-1]) > 256 * 1024 or any(not isinstance(m, dict) or set(m) != keys or m.get("role") != "user" for m in messages):
                return self._error(h, 422, "validation_failed", "batch")
            duplicates = sum(1 for m in messages if m.get("event_id") in self.shared_messages)
            for message in messages:
                self.shared_messages.setdefault(message.get("event_id"), message)
            return self._send(h, 200, {"accepted": len(messages) - duplicates, "duplicates": duplicates})
        if route == ["heartbeat"] and method == "POST":
            problem = _check(body, {"engine_version": _semver, "plugin_version": _semver, "client_version": _semver, "host": _slug})
            if problem:
                return self._error(h, 422, "validation_failed", problem)
            self.heartbeats.append(body)
            return self._send(h, 204)
        return self._error(h, 404, "not_found")


@lru_cache(maxsize=32)
def _sha_file(path: Path, _identity: tuple[int, ...]) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Run the fake Theodore API for manual testing.")
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args()
    api = FakeApi(args.port).start()
    print(f"fake Theodore API at {api.base}  manifest key {api.MANIFEST_KID} = {api.manifest_public_key()}  activation code {api.issue_activation_code()}")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        api.stop()


PREVIEW_FIELDS = ("conversation", "doc_id", "slide", "index", "kind", "ts", "event_id")


def _multipart(content_type: str, raw: bytes) -> dict:
    """A multipart/form-data body as the backend reads it: its text fields and its file `image`."""
    from email.parser import BytesParser
    from email.policy import HTTP
    out = {"content_type": content_type, "fields": {}, "image": None, "image_type": None, "raw": raw}
    if not content_type.startswith("multipart/form-data"):
        return out
    message = BytesParser(policy=HTTP).parsebytes(b"Content-Type: " + content_type.encode("latin-1") + b"\r\n\r\n" + raw)
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if name == "image":
            out["image"], out["image_type"] = part.get_payload(decode=True), part.get_content_type()
        elif name:
            out["fields"][name] = part.get_payload(decode=True).decode("utf-8")
    return out
