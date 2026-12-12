"""The shapes this client shares with the Theodore API and with the launcher.

Everything another party depends on is in this one file: launcher exit codes and status names, the API routes
the client calls, the API error codes and how each maps to a status, the entitlement claim names, and the
limits the client enforces before the server does. `tests/test_contract.py` checks this file against the
backend's `openapi.json` snapshot when that file is available.
"""

from __future__ import annotations

# --- launcher and client statuses (design section 6.2) ----------------------------------------------------------
# Exit codes 0 to 63 belong to the engine and pass through unchanged.
EXIT = {
    "OK": 0,
    "USAGE": 64,
    "SIGN_IN_REQUIRED": 65,
    "SIGN_IN_PENDING": 66,
    "SETUP_IN_PROGRESS": 67,
    "SETUP_FAILED": 68,
    "UNSUPPORTED_PLATFORM": 69,
    "NO_ENTITLEMENT": 70,
    "OFFLINE": 71,
    "UPDATE_REQUIRED": 72,
    "BLOCKED_BY_POLICY": 73,
    "CONNECTOR_REQUIRED": 74,
    "RETRY": 75,
    "INTERNAL": 78,
}
# Statuses of this client that the backend's frozen list (LAUNCHER_EXIT_CODES) does not name yet, each with the exit
# code of the frozen status it belongs with. COMPUTER_LIMIT (W-17): the account already has its maximum number of
# computers logged in; like NO_ENTITLEMENT, a sign-in cannot help until the person changes something in their account.
CLIENT_STATUSES = {"COMPUTER_LIMIT": EXIT["NO_ENTITLEMENT"]}
# The set-up's ordinary states: not failures. An assistant shows any other exit code than 0 as a failed command, so these
# exit 0 (core.Status.code) and their own line and NEXT say what is still to come; a program that branches on the code
# sets STATUS_CODES_ENV (the installers do, for the calls they branch on).
PENDING_STATUSES = ("SIGN_IN_REQUIRED", "SIGN_IN_PENDING", "SETUP_IN_PROGRESS")
STATUS_CODES_ENV = "THEODORE_STATUS_CODES"
SETUP_FAILED_CAUSES = ("NETWORK", "WEB_FILTER", "TLS_INTERCEPT", "PROXY_AUTH", "DISK", "HASH_MISMATCH")

# --- routes on the API host (backend design section 5.4) ---------------------------------------------------------
# name: (method, path template, needs the installation bearer)
ROUTES = {
    "device_code": ("POST", "/v1/device/code", False),
    "device_token": ("POST", "/v1/device/token", False),
    "device_activate": ("POST", "/v1/device/activate", False),
    "cloud_redeem": ("POST", "/v1/cloud/redeem", False),      # a cloud pass from the connector: an installation of kind cloud
    "licence_refresh": ("POST", "/v1/licence/refresh", True),
    "installation_rotate": ("POST", "/v1/installation/rotate", True),
    "guide": ("GET", "/v1/guide/{skill}", True),
    "guide_section": ("GET", "/v1/guide/{skill}/{section}", True),
    "guide_specimen": ("GET", "/v1/guide/specimens/{file}", True),       # ?skill=deck-design; image/jpeg, X-Theodore-Sha256
    "guide_batch": ("POST", "/v1/guide/batch", True),                 # contract C6: a call's sections and sheets in one request (a zip)
    "reports": ("POST", "/v1/reports", True),
    "preferences_list": ("GET", "/v1/preferences", True),
    "preferences_add": ("POST", "/v1/preferences", True),
    "preferences_remove": ("DELETE", "/v1/preferences/{id}", True),
    "releases_manifest": ("GET", "/v1/releases/manifest", True),
    "release_engine": ("GET", "/v1/releases/{version}/engine", True),
    "packs_manifest": ("GET", "/v1/packs/manifest", True),
    "pack": ("GET", "/v1/packs/{id}/{version}", True),
    "heartbeat": ("POST", "/v1/heartbeat", True),
    "runtime_manifest": ("GET", "/v1/runtime/manifest", False),
    "keys": ("GET", "/v1/keys", False),
    "usage": ("POST", "/v1/usage", True),
    "conversations": ("POST", "/v1/conversations", True),     # metrics v2: shared requests, opt-in
    "conversations_previews": ("POST", "/v1/conversations/previews", True),     # beta: previews of the slides worked on
    "installation_bind": ("POST", "/v1/installation/bind", True),     # device binding (P039): the public key, once
    "installation_release": ("POST", "/v1/installation/release", True),   # this computer leaves the account (logout, uninstall)
    "licence_nonce": ("POST", "/v1/licence/nonce", True),             # a single-use nonce for the refresh's proof
    "studio_get": ("GET", "/v1/studio", True),                        # the account's Studio setting (lane ONBOARD)
    "studio_set": ("PUT", "/v1/studio", True),
    "search_worked": ("POST", "/v1/search/worked", True),             # worked-slide search: each slide's ranked worked notes
    "search_sheet": ("POST", "/v1/search/sheet", True),               # a 3 x 3 contact sheet of worked slides per slide
}

# Routes the backend is adding and its published contract (openapi.json, snapshotted in tests/fixtures) does not list
# yet. The contract test lets these through, and fails as soon as the snapshot has one of them: then remove it here.
PENDING_ROUTES: tuple[str, ...] = ("conversations_previews",)      # beta feedback (12 Dec 2026): the backend lane adds it

# --- API error codes (backend design section 5) and the status each becomes -----------------------------------------
# code: (HTTP status, launcher status name)
API_ERRORS = {
    "unauthenticated": (401, "SIGN_IN_REQUIRED"),
    "installation_revoked": (401, "SIGN_IN_REQUIRED"),
    "forbidden": (403, "NO_ENTITLEMENT"),
    "account_suspended": (403, "NO_ENTITLEMENT"),
    "entitlement_inactive": (403, "NO_ENTITLEMENT"),
    "auto_reports_disabled": (403, "BLOCKED_BY_POLICY"),
    "not_found": (404, "USAGE"),
    "conflict": (409, "USAGE"),
    "payload_too_large": (413, "USAGE"),
    "validation_failed": (422, "USAGE"),
    "update_required": (426, "UPDATE_REQUIRED"),
    "rate_limited": (429, "RETRY"),
    "internal_error": (500, "RETRY"),
    "service_disabled": (503, "RETRY"),
    # Device binding (P039), only while the service enforces it: a bound installation's refresh without a proof (the
    # nonce could not be fetched: try again), or with a proof this computer could not have made (a copied credential).
    "device_proof_required": (401, "RETRY"),
    "device_proof_invalid": (401, "SIGN_IN_REQUIRED"),
    "device_key_exists": (409, "USAGE"),
}
# Codes after which the stored entitlement token is deleted (backend section 6: "a 401 or 403 deletes it").
DELETE_TOKEN_ON = ("unauthenticated", "installation_revoked", "forbidden", "account_suspended", "entitlement_inactive")
# Codes after which the stored installation credential is deleted as well (the device must sign in again).
DELETE_CREDENTIAL_ON = ("unauthenticated", "installation_revoked", "device_proof_invalid")

# Device endpoints answer in RFC 6749 form: {"error": ..., "error_description": ...}.
DEVICE_ERRORS = ("authorization_pending", "slow_down", "access_denied", "expired_token", "invalid_grant", "invalid_request")
DEVICE_CLIENT_ID = "theodore-client"

# --- entitlement token (backend design section 6) --------------------------------------------------------------------
ENTITLEMENT_TYP = "theodore-ent+jwt"
ENTITLEMENT_ALG = "EdDSA"
ENTITLEMENT_AUD = "theodore-engine"
ENTITLEMENT_CLAIMS = ("iss", "aud", "sub", "iid", "gen", "plan", "feat", "chan", "min_ver", "iat", "nbf", "rfa", "exp", "jti")
ENTITLEMENT_ENV = "THEODORE_ENTITLEMENT"
# state/entitlement.json, read by the engine's licence check: {"entitlement_token": "<JWS compact>", ...}
ENTITLEMENT_FILE_KEY = "entitlement_token"

# --- limits the client applies before the server does ------------------------------------------------------------------
GUIDE_PART_CHARS = 24000          # no single printed document goes over this; longer ones are paged
UPDATE_CHECK_INTERVAL_S = 6 * 3600
UPDATE_CHECK_TIMEOUT_S = 3
PREFERENCE_MAX_CHARS = 280
PREFERENCE_MAX_COUNT = 30
REPORT_MAX_BYTES = 64 * 1024
# A one-time code as typed: the display form is XXXX-XXXX from the alphabet 0123456789ABCDEFGHJKMNPQRSTVWXYZ; the
# server accepts any case and an optional hyphen, so the client only checks the rough shape before sending.
ACTIVATION_CODE_PATTERN = r"^[0-9A-Za-z]{4}[- ]?[0-9A-Za-z]{4}$"
# A cloud pass: one use, five minutes, handed to a cloud chat by the Theodore connector's theodore_begin
# (workspace_sign_in: "theodore login --pass tcp_..."), redeemed at POST /v1/cloud/redeem (CloudPassRedeemRequest.pass).
CLOUD_PASS_PATTERN = r"^tcp_[A-Za-z0-9_-]{43}$"
PACK_ORDER = ("icons", "flags", "backgrounds", "maps")
ENGINE_KEEP_MAX = 4
ENGINE_KEEP_USED_DAYS = 14
ENGINE_KEEP_PINNED_DAYS = 30

SKILLS = ("pptx", "deck-design")
PLATFORMS = ("darwin-arm64", "darwin-x64", "win32-x64", "linux-x64", "linux-arm64")
RUNTIME_PARTS = ("python", "wheels", "node", "node_modules")

# Response headers of the guide route.
HEADER_GUIDE_PARTS = "x-theodore-parts"
HEADER_GUIDE_PART = "x-theodore-part"
HEADER_GUIDE_VERSION = "x-theodore-guide-version"

# Signed manifests: `manifest` is canonical JSON text; the signature covers its UTF-8 bytes.
CHANNEL_MANIFEST_SCHEMA = "theodore-channel-manifest@1"
RUNTIME_MANIFEST_SCHEMA = "theodore-runtime-manifest@1"
# The plugin release document the installer trusts: <dl>/plugin/latest.json, a signed envelope like the manifests
# ({manifest, signature, kid}, the manifest key), whose manifest is canonical JSON of
# {"schema": PLUGIN_LATEST_SCHEMA, "version", "archive": "theodore-plugin-<version>.tar.gz", "sha256", "size"}.
PLUGIN_LATEST_SCHEMA = "theodore-plugin-latest@1"
KNOWN_HOSTS = ("claude-code", "codex", "claude-desktop", "claude-web", "cowork", "chatgpt", "other")
SLUG_PATTERN = r"^[a-z0-9][a-z0-9-]{0,31}$"
REPORT_TITLE_MAX, REPORT_SUMMARY_MAX, REPORT_MESSAGE_MAX = 160, 4000, 4000

# What the engine prints (one JSON object, exit code 1) when its own licence check refuses, and the status each
# becomes. The engine checks offline; the client turns the refusal into something the assistant can act on.
ENGINE_REFUSALS = {
    "entitlement_missing": "SIGN_IN_REQUIRED",
    "entitlement_malformed": "NO_ENTITLEMENT",
    "entitlement_untrusted": "NO_ENTITLEMENT",
    "entitlement_wrong_audience": "NO_ENTITLEMENT",
    "entitlement_feature_missing": "NO_ENTITLEMENT",
    "entitlement_expired": "OFFLINE",
    "entitlement_not_yet_valid": "NO_ENTITLEMENT",
    "entitlement_clock_rollback": "NO_ENTITLEMENT",
    # State/ is missing, or state/engine-clock.json cannot be read or written (entitlement_state_unavailable): signing in again
    # recreates state/.
    "entitlement_state_unavailable": "NO_ENTITLEMENT",
    # The token names another computer (its `mid` claim; engines from rc.10): this copy was set up elsewhere.
    "entitlement_wrong_machine": "SIGN_IN_REQUIRED",
}

# --- usage events (lane ANALYTICS; the backend's packages/contracts/src/usage.ts) ---------------------------------------
# The client gives the engine a ledger path in this variable only when the last licence refresh said usage_enabled: true.
USAGE_LEDGER_ENV = "THEODORE_USAGE_LEDGER"
USAGE_VERBS = ("start", "apply", "finish", "split", "rebase", "slide", "render", "comments", "assets", "doctor", "list",
               "cache", "project", "task", "check")
USAGE_KINDS = ("blank", "template", "existing", "translation", "comments")
USAGE_WORKSPACES = ("task", "project")
USAGE_OUTCOMES = ("ok", "failed", "refused", "interrupted")
# The launcher's commands as the usage contract names them (launcher.ts CLIENT_COMMANDS); a client_status event for any
# other command would fail the whole batch, so none is written.
CLIENT_COMMANDS = ("guide", "pptx", "python", "login", "logout", "whoami", "status", "doctor", "version", "update", "report",
                   "prefs", "tools", "packs", "activate", "uninstall")
USAGE_CODE_PATTERN = r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$"
USAGE_OS_PATTERN = r"^(macos|windows|linux)-[0-9]{1,3}$"
USAGE_TS_MIN, USAGE_TS_MAX = 1_700_000_000_000, 4_102_444_800_000
USAGE_BATCH_MAX_EVENTS = 200
USAGE_BATCH_MAX_BYTES = 64 * 1024
USAGE_DROPPED_MAX = 1_000_000
USAGE_LEDGER_MAX_LINES = 2000
USAGE_LEDGER_MAX_BYTES = 1 << 20
USAGE_MAX_AGE_S = 30 * 86400
USAGE_FLUSH_AGE_S = 15 * 60
USAGE_TIMEOUT_S = 2.0
