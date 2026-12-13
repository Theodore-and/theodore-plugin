"""Sign-in (browser approval or activation code), the entitlement token and its refresh, signed manifests."""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import time

from . import __version__, core, credentials
from .contract import (ACTIVATION_CODE_PATTERN, CLOUD_PASS_PATTERN, DELETE_CREDENTIAL_ON, DEVICE_CLIENT_ID,
                       ENTITLEMENT_AUD, ENTITLEMENT_ENV, ENTITLEMENT_FILE_KEY)
from .core import Status, quoted_launcher

api = core.LazyModule(__package__ + ".api")     # the network stack only when a call needs it (an engine command does not)
ed25519 = core.LazyModule(__package__ + ".ed25519")       # a signature is checked only when a licence or a release arrives
socket = core.LazyModule("socket")


# --- signed documents --------------------------------------------------------------------------------------------------

def verify_signed(envelope: dict, what: str, schema: str | None = None, keys: dict | None = None, platform: bool = True) -> dict:
    """Check {manifest, signature, kid} against the manifest keys pinned in launcher.json; return the manifest.

    The signature covers the bytes of the `manifest` string exactly as received; it is parsed only afterwards.
    `schema` pins the kind of manifest, so one signed for another purpose cannot stand in for it, and `platform`
    pins it to this computer's platform and arch. `keys` (kid -> base64url key) replaces launcher.json's keys; the
    installer passes the keys it carries before any launcher.json exists.
    """
    manifest, signature, kid = envelope.get("manifest"), envelope.get("signature"), envelope.get("kid")
    keys = core.manifest_keys() if keys is None else {k: v for k, v in keys.items() if not core.placeholder_key(k, v)}
    if not keys:
        raise core.no_release_keys()
    if manifest is None or not signature or kid not in keys:
        raise api.setup_failed("HASH_MISMATCH", f"the {what} is not signed with a key this launcher knows")
    if isinstance(manifest, str):
        message, parsed = manifest.encode("utf-8"), None
    else:  # an object: the signature covers its canonical form (sorted keys, no spaces, UTF-8)
        message = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        parsed = manifest
    try:
        ok = ed25519.verify(ed25519.b64url_decode(keys[kid]), message, ed25519.b64url_decode(signature))
    except ValueError:
        ok = False
    if not ok:
        raise api.setup_failed("HASH_MISMATCH", f"the signature of the {what} is not valid")
    if parsed is None:
        try:
            parsed = json.loads(manifest)
        except ValueError:
            raise api.setup_failed("HASH_MISMATCH", f"the {what} is not valid JSON") from None
    if schema:
        system, arch = core.platform_arch()
        if not isinstance(parsed, dict) or parsed.get("schema") != schema or \
                (platform and (parsed.get("platform"), parsed.get("arch")) != (system, arch)):
            raise api.setup_failed("HASH_MISMATCH", f"the {what} is signed but is not the document asked for")
    return parsed


# --- entitlement token -------------------------------------------------------------------------------------------------

def _token_path():
    return core.home().state / "entitlement.json"


def decode_claims(token: str) -> dict:
    """The claims of a JWS compact token. The engine verifies the signature; the client only reads the dates (with no
    signature code loaded: ed25519 computes its curve's points when imported)."""
    import base64
    try:
        _header, payload, _sig = token.split(".")
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return claims if isinstance(claims, dict) else {}
    except (ValueError, AttributeError):
        return {}


def stored_token() -> tuple[str | None, dict]:
    env = os.environ.get(ENTITLEMENT_ENV)
    token = env or core.read_json(_token_path()).get(ENTITLEMENT_FILE_KEY)
    core.register_secret(token)
    return (token, decode_claims(token)) if token else (None, {})


def save_token(token: str, release: dict | None = None, auto_reports: bool | None = None, asked_at: float | None = None,
               bearer: str | None = None) -> bool:
    """Store the token. What is known about automatic reports is kept with it: the server's answer when it gives
    one, otherwise what was known before. Read and written under the `entitlement` lock; an "on" from a refresh asked
    at `asked_at` never replaces an "off" recorded after that moment (a refusal another process learned meanwhile).
    `bearer`: the credential a refresh was asked with. False, and nothing stored, when this computer holds another one
    by now, or none. Asked under the lock: a sign-in stores its credential first and its licence here after, so either
    it is seen, or its licence is written after this one."""
    with core.lock("entitlement", timeout=30):
        if bearer is not None and not api.holds(bearer):
            core.log("licence of a credential this computer no longer holds (signed out or in again meanwhile): not stored")
            return False
        old = core.read_json(_token_path())
        known = old.get("auto_reports") if isinstance(old.get("auto_reports"), dict) else None
        record = {ENTITLEMENT_FILE_KEY: token, "saved_at": int(time.time())}
        if release:
            record["release"] = release
        newer_off = bool(known and known.get("enabled") is False and asked_at is not None and float(known.get("at") or 0) >= int(asked_at))
        if auto_reports is not None and not (auto_reports and newer_off):
            record["auto_reports"] = {"enabled": bool(auto_reports), "source": "server", "at": int(core.now())}
        elif known:
            record["auto_reports"] = known
        core.write_json(_token_path(), record, 0o600)
    from . import withdraw
    withdraw.access_back()          # a licence again: what was removed when access ended downloads again
    return True


AGENT_REPORTS_FEATURE = "agent-reports"
SWITCH_FRESH_SECONDS = 3600


def automatic_reports() -> tuple[bool, str]:
    """Whether an automatic report may be sent, decided before anything is sent: (allowed, why not).

    The plan feature `agent-reports` is in the entitlement's feat claim. The user's switch is cached with the
    entitlement: from the licence refresh answer (auto_report_enabled), or from a 403 auto_reports_disabled (off).
    A cached value, on or off, is trusted for an hour; older, or dated ahead of the clock, it is "unknown", the
    caller asks the service again, and no automatic report is sent unless the fresh answer says on."""
    token, claims = stored_token()
    if token and AGENT_REPORTS_FEATURE not in (claims.get("feat") or []):
        return False, "plan"
    known = core.read_json(_token_path()).get("auto_reports") or {}
    enabled, source = known.get("enabled"), known.get("source")
    if isinstance(enabled, bool) and (source == "server" or (source == "refused" and enabled is False)):
        if 0 <= core.now() - float(known.get("at") or 0) <= SWITCH_FRESH_SECONDS:
            return (True, "") if enabled else (False, "off")
    return False, "unknown"         # not said, or said too long ago: no automatic report (a report the user asks for still goes)


def remember_automatic_reports_off() -> None:
    path = _token_path()
    with core.lock("entitlement", timeout=30):
        record = core.read_json(path)
        if record:
            record["auto_reports"] = {"enabled": False, "source": "refused", "at": int(core.now())}
            core.write_json(path, record, 0o600)


def delete_token() -> None:
    try:
        with core.lock("entitlement", timeout=30):      # never between a refresh's read and its write
            core.remove_tree(_token_path())
            core.remove_tree(core.home().state / "chat" / "state" / "entitlement.json")   # a chat command's copy (chatbuild)
    except OSError as exc:
        if not core.read_only_state_error(exc):
            raise


def release_hint() -> dict:
    return core.read_json(_token_path()).get("release") or {}


def device_metadata() -> dict:
    system, arch = core.platform_arch()
    name = re.sub(r"[^A-Za-z0-9 ._-]", "", socket.gethostname() or "computer")[:60] or "computer"
    return {"device_name": name, "platform": system, "arch": arch, "host": core.host_name(), "client_version": __version__}


def _adopt(bundle: dict, cloud: bool = False) -> None:
    """Store what every sign-in route returns: {installation_id, installation_secret, entitlement_token}. `cloud`: a
    cloud pass's installation (core.cloud_installation), which binds no device key (the service refuses it)."""
    core.register_secret(bundle.get("installation_secret"))
    core.register_secret(bundle.get("entitlement_token"))
    if not all(bundle.get(k) for k in ("installation_id", "installation_secret", "entitlement_token")):
        raise core.internal("the sign-in answer from the Theodore API is incomplete.")
    core.home().ensure()
    credentials.store(bundle["installation_id"], bundle["installation_secret"])
    save_token(bundle["entitlement_token"])
    if (core.home().state / "update.json").exists():   # a sign-in starts from fresh replay times (installed versions stay the floor)
        _fresh_update_state("signed in")
    core.remove_tree(core.home().state / "device.json")
    marker = core.home().state / "cloud-installation"
    if cloud:
        core.write_atomic(marker, "cloud\n", 0o600)
    else:
        core.remove_tree(marker)
    try:            # device binding: a new installation registers its key now (an older server: nothing happens)
        from . import device
        device.forget()
        cred = credentials.load()
        if cred and not cloud:
            device.bind(device.ensure_key(cred))
    except Exception as exc:        # noqa: BLE001  never in the way of the sign-in
        core.log(f"device: not bound at sign-in ({exc.__class__.__name__})")
    try:            # usage counts: a server that says the switch in the log-in answer saves the first refresh
        from . import usage
        usage.learned_at_sign_in(bundle.get("usage_enabled"))
    except Exception as exc:        # noqa: BLE001  never in the way of the sign-in
        core.log(f"usage: switch at sign-in not recorded ({exc.__class__.__name__})")
    try:            # shared requests: their switch comes only with a licence refresh, and a new sign-in's token is not
        # due one for hours: one refresh now, detached (the licence-check job), so a person who switched sharing on is
        # heard from their first message and the sign-in (the installer's path) never waits for it
        job = core.Job(SIGN_IN_CHECK_JOB)
        if not job.alive():
            job.spawn([SIGN_IN_CHECK_JOB])
    except Exception as exc:        # noqa: BLE001  never in the way of the sign-in
        core.log(f"conversations: switch at sign-in not asked ({exc.__class__.__name__})")


def register_disk_secrets() -> None:
    """Every credential-like value this home holds on disk goes to the scrubber before anything can be printed: the
    pending sign-in's device code, an activation answer waiting to be imported, the stored licence. The installation
    secret is registered whenever it is loaded (credentials.load), which every authenticated call does first."""
    state = core.home().state
    core.register_secret(str(core.read_json(state / "device.json").get("device_code") or ""))
    pending = core.read_json(state / "activation.pending")
    for key in ("installation_secret", "entitlement_token"):
        core.register_secret(str(pending.get(key) or ""))
    stored_token()


def import_pending_activation() -> None:
    """The installer redeems the activation code with curl before any large download and leaves the answer in
    state/activation.pending (0600). Move it into the credential store and delete the file."""
    pending = core.home().state / "activation.pending"
    if not pending.exists():
        return
    bundle = core.read_json(pending)
    if bundle.get("installation_secret"):
        _adopt(bundle)          # the file is the only copy of the secret: it goes only once the credential is stored
    core.remove_tree(pending)


def refresh(timeout: float = 20.0, *, nudge_updates: bool = True, unless_gone: bool = False,
            learn_refusals: bool = True, again: bool = True) -> dict:
    """POST /v1/licence/refresh. Saves the new token. Raises ApiError / NetworkError to the caller. `nudge_updates`:
    when the channel moved, the next guide checks the manifest at once (off for the refresh made only to learn the
    usage switch, which must not change when updates are looked for). `learn_refusals=False` leaves the local sign-in
    in place for a subsequent release request, even when the refresh is refused. When the person signed out and in again
    while it was on its way (a sign-in's detached check, slow), the answer is the old sign-in's: nothing of it is kept,
    and it is asked once more (`again`) for the new one, whose own check did not start while this one ran."""
    cred = credentials.load()
    if not cred:
        raise api.sign_in_required()
    engine = core.read_json(core.home().engines / "current.json").get("version")
    body = {"client_version": __version__, "plugin_version": core.plugin_version(), "host": core.host_name()}
    if engine:
        body["engine_version"] = engine
    from . import device
    proof_headers, proof_fields = device.for_refresh(cred, timeout=min(timeout, 8.0), learn_refusals=learn_refusals)
    body.update(proof_fields)
    cred = credentials.load() or cred
    asked_at = core.now()
    try:
        answer = api.call_json("licence_refresh", bearer=cred["installation_secret"], body=body, timeout=timeout,
                               headers=proof_headers or None, learn_refusals=learn_refusals)
    except api.ApiError as error:
        if not error.well_formed:
            raise
        if learn_refusals and again and error.http_status in (401, 403) and api.replaced(cred["installation_secret"]):
            return refresh(timeout, nudge_updates=nudge_updates, unless_gone=unless_gone, again=False)
        raise                       # what a refusal deletes is gone by now (api._signed_out)
    if unless_gone and _state_gone():
        return answer       # a detached refresh whose folder was uninstalled while it waited: it writes nothing
    token = answer.get("entitlement_token")
    if not token:
        raise core.internal("the licence refresh answer has no entitlement token.")
    release = answer.get("release") or {}
    switch = answer.get("auto_report_enabled", release.get("auto_report_enabled"))
    core.register_secret(token)
    try:
        if not save_token(token, release, switch if isinstance(switch, bool) else None, asked_at, cred["installation_secret"]):
            if again and api.replaced(cred["installation_secret"]):
                return refresh(timeout, nudge_updates=nudge_updates, unless_gone=unless_gone, learn_refusals=learn_refusals,
                               again=False)
            return answer           # signed out meanwhile: none of its switches is kept either
    except OSError as exc:
        if not core.read_only_state_error(exc):
            raise
    try:            # usage counts: on only when this answer says usage_enabled: true (absent is an older server: off)
        from . import usage
        usage.remember(answer.get("usage_enabled"), asked_at)
    except Exception as exc:        # noqa: BLE001  never in the way of the licence
        core.log(f"usage: switch not recorded ({exc.__class__.__name__})")
    try:            # shared requests: on only when this answer says share_conversations: true; off deletes the buffer
        from . import conversations
        conversations.remember(answer.get("share_conversations"))
    except Exception as exc:        # noqa: BLE001  never in the way of the licence
        core.log(f"conversations: switch not recorded ({exc.__class__.__name__})")
    if nudge_updates and (release.get("update_required") or release.get("kill") or (release.get("latest_version") and release["latest_version"] != engine)):
        # the channel moved: let the next guide check the manifest now instead of waiting out the six hours
        from . import install          # imported here: install imports this module
        try:
            install.nudge_update(release.get("latest_version") or None)
        except OSError as exc:
            if not core.read_only_state_error(exc):
                raise
    return answer


# Engine commands never wait for the service: they run on the stored licence, offline too, until it expires. So that a
# device revoked, or an account suspended, deleted or without a plan, is learned while the computer stays online and
# only engine commands run (no guide call), an engine command whose licence was issued more than an hour ago starts
# one detached licence refresh: at most one an hour, nothing printed and nothing waited for. A refusal there deletes
# the stored licence as every refresh does, so the next engine command stops; a network failure changes nothing.
BACKGROUND_CHECK_SECONDS = 3600
BACKGROUND_CHECK_JOB = "licence-check"
SIGN_IN_CHECK_JOB = "sign-in-check"


def check_in_background() -> None:
    """Start the detached licence refresh when it is due (see above). Never raises, never prints."""
    try:
        if os.environ.get(ENTITLEMENT_ENV):
            return
        token, claims = stored_token()      # a file read: the cheap test first, so a fresh licence costs nothing more
        if not token or core.now() - float(claims.get("iat") or 0) < BACKGROUND_CHECK_SECONDS:
            return
        job = core.Job(BACKGROUND_CHECK_JOB)
        started = float(job.read().get("started") or 0)         # wall-clock seconds, as Job writes them
        if job.alive() or 0 <= time.time() - started < BACKGROUND_CHECK_SECONDS or not credentials.load():
            return
        job.spawn([BACKGROUND_CHECK_JOB])     # detached; the refresh in it is bounded by its own 20 s timeout
    except Exception as exc:        # noqa: BLE001  never in the way of the engine command
        core.log(f"licence check: not started ({exc.__class__.__name__})")
        from . import faults
        faults.job_failed("licence-check", exc)


def _state_gone() -> bool:
    """Uninstalled before a detached refresh began or while it waited (the uninstall stops a job by its record; this is
    the second guard, and core.keep_removed_home the third, for a removal between this look and a write): the job
    writes nothing more, neither its record, nor the log, nor the licence, so the folder stays removed."""
    return not core.home().state.is_dir()


def licence_check_job(name: str = BACKGROUND_CHECK_JOB) -> int:
    """The detached refresh an engine command starts (licence-check), or a sign-in (sign-in-check: its own record, so
    the hourly check keeps its own pace). Its outcome goes to the log only."""
    gone = _state_gone
    if gone():
        return 0
    job = core.Job(name)
    job.begin("licence check")
    try:
        refresh(timeout=20.0, nudge_updates=False, unless_gone=True)
        if not gone():
            job.finish()
    except api.ApiError as error:
        if not gone():
            job.fail("REFUSED", f"HTTP {error.http_status} {error.code}")
            core.log(f"licence check: refused ({error.code})")
    except Exception as exc:        # noqa: BLE001  offline or anything else: the licence stays as it was
        if not gone():
            job.fail("NOT_CHECKED", exc.__class__.__name__)
            core.log(f"licence check: not made ({exc.__class__.__name__})")
    return 0


def _required_refresh(timeout: float, *, nudge_updates: bool = True) -> tuple[str | None, dict]:
    try:
        answer = refresh(timeout=timeout, nudge_updates=nudge_updates)
    except api.ApiError as error:
        if error.code in DELETE_CREDENTIAL_ON and not core.read_only_call():
            raise login_start("this device was signed out; it needs to sign in again.") from None
        raise api.status_from(error, "licence check") from None
    if core.read_only_call():
        token = answer["entitlement_token"]
        return token, decode_claims(token)
    return stored_token()


def require(feature: str, *, allow_refresh: bool = True) -> dict:
    """The claims of a valid entitlement that covers `feature`, refreshing past `rfa` when the network allows.

    No credential: SIGN_IN_REQUIRED (the device flow is started so the message carries the URL).
    Server says no: NO_ENTITLEMENT / SIGN_IN_REQUIRED / UPDATE_REQUIRED. Expired and unreachable: OFFLINE.
    """
    import_pending_activation()
    token, claims = stored_token()
    now = core.now()
    env_only = bool(os.environ.get(ENTITLEMENT_ENV))
    if not env_only:
        expired = not token or now >= float(claims.get("exp") or 0)
        # An engine command (allow_refresh False) does not read the credential while the stored licence holds: on a Mac
        # that read is a keychain process (21 to 62 ms, up to 10 s behind a keychain dialog), on Windows a DPAPI call,
        # and the engine checks the licence itself. A credential removed meanwhile is learned at the next refresh (the
        # hourly background check, or the next guide).
        # A cloud workspace's licence lasts an hour and the service wants it refreshed before it ends: with less than
        # ten minutes left, every command refreshes it, an engine command too (offline, the licence holds to its end).
        ending = bool(token) and not expired and float(claims.get("exp") or 0) - now < CLOUD_TOKEN_REFRESH_S \
            and core.cloud_installation()
        if (allow_refresh or expired or ending) and not credentials.load():
            raise login_start()
        stale = expired or now >= float(claims.get("rfa") or 0)
        if expired or ending or (stale and allow_refresh):
            try:
                token, claims = _required_refresh(8.0 if token and not expired else 20.0)
            except api.NetworkError as error:
                if not token or now >= float(claims.get("exp") or 0):
                    if error.cause in ("LOCAL_FAULT", "WEB_FILTER", "TLS_INTERCEPT"):
                        raise api.offline(error, "licence check") from None
                    days = ("this chat's workspace's licence (an hour, refreshed online) has ended" if core.cloud_installation()
                            else "the offline period (7 days since the last successful check) has ended")
                    raise Status("OFFLINE", f"{days} and the Theodore service could not be reached ({error.detail}).",
                                 "ask the user to connect to the internet, then run the same command again.",
                                 "Theodore has been offline for more than 7 days and needs a connection to confirm your licence.") from None
        elif allow_refresh and token:
            # Usage counts: their switch comes only with a licence refresh, and the token a new log in brings is not
            # due one for 12 hours. The first command after a log in asks once; any failure leaves the licence as it is.
            # At most one try an hour while it fails (offline), so a command is never held up twice.
            try:
                from . import usage
                if usage.should_ask():
                    usage.note_asking()
                    if core.read_only_call():
                        token, claims = _required_refresh(8.0, nudge_updates=False)
                    else:
                        refresh(timeout=8.0, nudge_updates=False)
            except Status as status:
                if core.read_only_call() and (core.refused() or status.name in core.SHEET_REFUSALS):
                    raise
                core.log("usage: first refresh not made (Status)")
            except Exception as exc:        # noqa: BLE001  never in the way of the licence
                core.log(f"usage: first refresh not made ({exc.__class__.__name__})")
            if not core.read_only_call():
                token, claims = stored_token()  # a refresh that signed this device out removed the token: log in again
    if not token:
        raise login_start()
    if now >= float(claims.get("exp") or 0):
        raise Status("OFFLINE", "the stored licence has expired and could not be refreshed.",
                     "ask the user to connect to the internet, then run the same command again.",
                     "Theodore needs a connection to confirm your licence.")
    if claims.get("aud") != ENTITLEMENT_AUD or feature not in (claims.get("feat") or []):
        raise Status("NO_ENTITLEMENT", f"this account's plan ({claims.get('plan', 'unknown')}) does not include {feature}.",
                     f"do not retry. Tell the user; they can check their plan at {core.site_url('/app/plan')}.",
                     f"Your Theodore plan does not include {feature}. You can check it at {core.site_name('/app/plan')}.")
    return claims


# --- sign-in ---------------------------------------------------------------------------------------------------------------

def _open_browser(url: str, *, wait_s: float | None = None) -> bool:
    """Hand a URL to the system, optionally waiting for the opener to exit successfully."""
    if os.environ.get("THEODORE_NO_BROWSER"):
        return False
    try:
        seam = os.environ.get("THEODORE_TEST_BROWSER")      # a test's own program, honoured only against a loopback API
        if seam and core.is_loopback_api():
            command = [seam, url]
        elif sys.platform == "darwin":
            command = ["/usr/bin/open", url]
        elif core.IS_WINDOWS:
            os.startfile(url)  # type: ignore[attr-defined]
            return True
        elif os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
            command = ["xdg-open", url]
        else:
            return False
        if wait_s is not None:
            return subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  timeout=wait_s, creationflags=core.NO_WINDOW).returncode == 0
        subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=core.NO_WINDOW)
        return True
    except (OSError, subprocess.TimeoutExpired):
        return False


DEVICE_LOCK_S = 60.0     # a device request is one call; a second caller waits for it rather than making its own


def _pending_device_request() -> dict | Status:
    """The unexpired pending browser sign-in from state/device.json, or a new one asked for and written there. One
    request per home at a time, under the device lock: two callers at once (the first-start responder and the client's
    mcp at the hand-over, or two tool calls) each found no pending request and each asked for one, so the link shown
    was not the one device.json kept and `login --finish` waited on a code nobody approved (0.5.35, 8 Dec). The second
    caller now waits, re-reads device.json and shows the same link."""
    pending_path = core.home().state / "device.json"
    core.home().ensure()
    with core.lock("device", timeout=DEVICE_LOCK_S):
        pending = core.read_json(pending_path)
        if pending.get("device_code") and pending.get("url") and core.now() < float(pending.get("expires_at") or 0):
            return pending
        body = {"client_id": DEVICE_CLIENT_ID, **device_metadata()}
        try:
            answer = api.call_json("device_code", body=body)
        except api.NetworkError as error:
            return api.offline(error, "sign-in could not start")
        except api.ApiError as error:
            return api.status_from(error, "sign-in could not start")
        core.register_secret(str(answer.get("device_code") or ""))
        pending = {"device_code": answer["device_code"], "user_code": answer.get("user_code"),
                   "url": answer.get("verification_uri_complete") or answer.get("verification_uri"),
                   "interval": int(answer.get("interval") or 5),
                   "expires_at": core.now() + int(answer.get("expires_in") or 900)}
        core.write_json(pending_path, pending, 0o600)
        return pending


def login_start(reason: str = "this computer is not signed in to Theodore.", open_browser: bool = False, link: bool = False) -> Status:
    """Begin browser approval (or reuse the pending one) and return SIGN_IN_REQUIRED carrying the URL. The browser is
    opened only when the user asked for it (`login --open`); everything else, the installers included, prints the link
    for the assistant to relay. In an assistant's cloud workspace the link is given only when asked for (`login`,
    `login --start`, `link`): every other answer there is the cloud pass's (workspace_sign_in_status)."""
    if not link and not open_browser and cloud_pass_route():
        return workspace_sign_in_status(revoked=reason != NOT_SIGNED_IN)
    try:
        pending = _pending_device_request()
    except Status as busy:          # the lock: another process is asking for one this minute
        return busy
    if isinstance(pending, Status):
        return pending
    opened = _open_browser(pending["url"]) if open_browser else False
    if core.cloud_sandbox() and not opened:
        # A cloud chat's workspace is a machine of its own (on claude.ai a new one for every chat), so each one is
        # approved once; the link carries the code, so approving is one click on a signed-in browser.
        tell = (f"Theodore needs your approval for this chat's workspace, which runs on its own machine. Open "
                f"{pending['url']} in your usual browser and press Approve (one click when you are signed in to Theodore), then tell me when done.")
    else:
        tell = "Theodore needs a one-time sign-in. " + (
            "I opened a browser page; approve it and tell me when done." if opened
            else f"Please open {pending['url']} in your usual browser, approve, and tell me when done.")
    return Status("SIGN_IN_REQUIRED", reason,
                  f"give the user this link and ask them to open it in the browser where they use Theodore (their usual "
                  f"browser), not in your own browser: {pending['url']} . If it opens somewhere they are not logged in, the "
                  f"page shows the address to copy into their usual browser. Once they have approved, run: "
                  f"{quoted_launcher()} login --finish --wait 90",
                  tell)


NOT_SIGNED_IN = "this computer is not signed in to Theodore."


# --- a cloud chat's workspace: the cloud pass (lane chat-reach, 3 Dec 2026; v2 after the release session's review) ------
# A claude.ai chat (and the Claude app's chats, Cowork, Claude Code on the web; ChatGPT's Work mode) runs in a fresh
# cloud workspace: each one was a new Theodore installation, signed in through the browser and counted against the
# account's computers, and the eleventh in an hour was refused. The Theodore connector in the same chat is signed in to
# the account already. The workspace makes an Ed25519 key pair of its own (the private key stays in its Theodore
# folder, 0600, and is never printed); the connector's theodore_begin, given the public key as workspace_key, answers
# with workspace_sign_in, "theodore login --pass tcp_...": a pass bound to that key, that works once, for five minutes,
# and is never shown to the person. `login --pass` signs "theodore-cloud-pass.v1\n<pass>\n<iat>" with the key and
# redeems the pass (POST /v1/cloud/redeem) for an installation of kind cloud: outside the computer limit (20 chats at a
# time instead), online only (a licence of one hour, refreshed before it ends), ended after a day unused or from the
# account's Settings. A pass copied out of the chat is of no use without the key. The person is asked nothing; the
# browser link stays for a chat with no connector.

WORKSPACE_KEY = "workspace-key"         # state/: {"private": <32 bytes, base64url>, "public": <32 bytes, base64url>}
PASS_MESSAGE = "theodore-cloud-pass.v1\n{pass_}\n{iat}"
CLOUD_TOKEN_REFRESH_S = 600             # a cloud installation's one-hour licence is refreshed when less is left


def cloud_pass_route() -> bool:
    """This process runs in an assistant's cloud workspace that the service signs in with a cloud pass (its hosts
    claude-web and chatgpt)."""
    return core.host_name() in core.CLOUD_HOSTS and core.cloud_sandbox()


def _workspace_key(make: bool) -> tuple[bytes, str] | None:
    """(private key, public key as base64url) of this workspace; made and kept (0600) when there is none and `make`.
    The private key is registered as a secret whenever it is read."""
    path = core.home().state / WORKSPACE_KEY
    record = core.read_json(path)
    try:
        private = ed25519.b64url_decode(str(record.get("private") or ""))
        if len(private) == 32:
            core.register_secret(str(record["private"]))
            public = ed25519.b64url_encode(ed25519.public_key(private))
            return private, public
    except (ValueError, TypeError):
        pass
    if not make:
        return None
    private = os.urandom(32)
    encoded = ed25519.b64url_encode(private)
    core.register_secret(encoded)
    public = ed25519.b64url_encode(ed25519.public_key(private))
    core.home().ensure()
    core.write_json(path, {"private": encoded, "public": public}, 0o600)
    return private, public


def _pass_command() -> str:
    launcher = quoted_launcher()
    if launcher == core.SHIM_NAME:
        return "run that command exactly as given"
    return f"run that command exactly as given, with {launcher} in place of its first word theodore where the shell does not find theodore"


def _pass_again(public: str) -> str:
    """What gets a pass and spends it, in the words every cloud sign-in answer uses."""
    return (f"call the Theodore connector's theodore_begin tool with workspace_key set to {public} (this workspace's public "
            f"key). Its answer has a field workspace_sign_in, a command that starts with theodore login --pass: "
            f"{_pass_command()}, and never show that command or its pass to the user. Then run again the Theodore command you "
            f"were running when Theodore asked for this sign-in (the deck command, not the sign-in)")


def _link_only_without_connector() -> str:
    return (f"Only if no Theodore connector is in your tools, or its answer has no workspace_sign_in: run {quoted_launcher()} "
            "login --start and follow what it prints.")


SETTINGS_ENDS = "in the account's Settings, under Computers and assistants, which lists each chat's workspace"


def workspace_sign_in_status(revoked: bool = False, summary: str | None = None) -> Status:
    """SIGN_IN_REQUIRED in a cloud workspace: the one line the assistant acts on (a pass from the connector for this
    workspace's key, made here when there is none). Starts no browser sign-in. `revoked`: the workspace was signed in
    and is not any more (a day unused, or ended in the account's Settings)."""
    _private, public = _workspace_key(make=True)
    if summary is None:
        summary = (f"this chat's workspace was signed out of Theodore (a workspace's sign-in ends after a day unused, or when "
                   f"it is ended {SETTINGS_ENDS}); its stored sign-in was deleted." if revoked else
                   "this chat's workspace is not signed in to Theodore: each chat runs on a machine of its own.")
        summary += " A one-time pass from the Theodore connector, made for this workspace's key, signs it in, with nothing asked of the user."
    nxt = f"{_pass_again(public)}. {_link_only_without_connector()}"
    if core.account_copy_in_cloud():
        nxt += core.COMPUTER_TOOL_TOO
    return Status("SIGN_IN_REQUIRED", summary, nxt,
                  "nothing; Theodore signs this chat's workspace in through the Theodore connector by itself.")


def set_up_after_sign_in(who: str = "sign-in") -> bool:
    """No engine and no set-up job (it ended before this sign-in: the engine needs one): the job is started, as the
    installer does after activation, and never waited for. True when a set-up job runs now. Never raises. `who` names
    the caller in the log (the welcome after a browser sign-in, or a cloud pass)."""
    from .core import Job
    try:
        from . import install
        if not install.current_engine() and not Job("setup").alive():
            started = install.setup_status()        # starts the set-up job, which goes on to the engine when signed in
            if not Job("setup").alive():
                core.log(f"{who}: the set-up job did not start ({started.name}: {started.summary})")
    except Exception as exc:  # noqa: BLE001  the sign-in goes on without it
        core.log(f"{who}: the set-up job did not start ({exc.__class__.__name__})")
    return Job("setup").alive()


def login_pass(value: str) -> Status:
    """Redeem a cloud pass (`login --pass`), proving this workspace's key. The pass and the key are secrets from the
    first line on: no status, log line or report carries either (core.register_secret, and core's scrubber for any copy
    of a pass)."""
    value = (value or "").strip()
    core.register_secret(value)
    key = _workspace_key(make=False)
    if key is None:
        return workspace_sign_in_status(summary="this workspace holds no key for a cloud pass (a pass is made for one "
                                                "workspace's key, given to theodore_begin as workspace_key): a key was made now.")
    private, public = key
    if not re.match(CLOUD_PASS_PATTERN, value):
        return core.usage("a cloud pass is tcp_ followed by 43 letters, digits, - or _; what was given is not one.",
                          f"{_pass_again(public)}. {_link_only_without_connector()}")
    iat = int(core.now())
    signature = ed25519.b64url_encode(ed25519.sign(private, PASS_MESSAGE.format(pass_=value, iat=iat).encode("utf-8")))
    try:
        bundle = api.call_json("cloud_redeem", body={**device_metadata(), "pass": value, "iat": iat, "signature": signature})
    except api.NetworkError as error:
        return api.offline(error, "the cloud pass could not be redeemed")
    except api.ApiError as error:
        if error.code == "invalid_grant":
            # One answer for an unknown, used or expired pass, a pass made for another key, a clock too far off, and a
            # workspace the service does not take for a cloud one.
            return Status("SIGN_IN_REQUIRED", "the cloud pass was not accepted: a pass works once, for five minutes, only in "
                                              "the cloud workspace whose key it was made for.",
                          f"get a fresh one: {_pass_again(public)}. If a fresh pass is refused too, or no Theodore connector is "
                          f"in your tools: run {quoted_launcher()} login --start and follow what it prints.",
                          "nothing; Theodore is fetching a fresh sign-in pass from the Theodore connector.")
        if error.code == "rate_limited":
            return _cloud_pass_rate_limited(error.retry_after, public)
        if error.code == "conflict" and getattr(error, "reason", "") == "cloud_limit":
            return _cloud_limit(public)
        if error.code == "account_suspended":
            return Status("NO_ENTITLEMENT", "the Theodore service refused this chat's sign-in (account_suspended): the account "
                                            "is suspended. The pass was not used.",
                          f"do not retry and do not start a sign-in. Tell the user that their Theodore account is suspended and "
                          f"that they can write to {SUPPORT_EMAIL}.",
                          f"Your Theodore account is suspended, so Theodore cannot run in this chat. Please contact Theodore at {SUPPORT_EMAIL}.")
        if error.code in ("entitlement_inactive", "forbidden"):
            return Status("NO_ENTITLEMENT", f"the Theodore service refused this chat's sign-in ({error.code}): the account's "
                                            "subscription is not active. The pass was not used.",
                          f"do not retry and do not start a sign-in. Tell the user; they can check their plan at {core.site_url('/app/plan')}.",
                          f"Your Theodore subscription is not active, so Theodore cannot run in this chat. You can check it at "
                          f"{core.site_name('/app/plan')}.")
        return api.status_from(error, "cloud sign-in")
    _adopt(bundle, cloud=True)
    core.remove_tree(core.home().state / WORKSPACE_KEY)        # its one signature is made: the key has no other use
    set_up_after_sign_in()
    claims = stored_token()[1]
    return Status("OK", f"this chat's workspace is signed in to Theodore (plan {claims.get('plan', 'unknown')}).",
                  "run again the Theodore command you were running before the sign-in.",
                  "nothing; go on with what the user asked for.")


def _cloud_pass_rate_limited(retry_after: str | None, public: str) -> Status:
    """The service's limit on cloud sign-ins (60 an hour per account, and one per network): when to try again."""
    try:
        minutes = max(1, -(-int(str(retry_after).strip()) // 60))
    except (TypeError, ValueError):
        minutes = 60
    plural = "s" if minutes != 1 else ""
    return Status("RETRY", f"too many cloud sign-ins on this Theodore account (or from this network) in the last hour; the "
                           f"pass was not used. A new one can be redeemed in {minutes} minute{plural}.",
                  f"do not retry now. In {minutes} minute{plural}, {_pass_again(public)}: a pass lasts five minutes, so get a "
                  f"fresh one then. Meanwhile go on with whatever does not need Theodore's engine.",
                  f"Theodore has signed in many chats on your account in the last hour; it can sign this one in again in "
                  f"about {minutes} minute{plural}.")


def _cloud_limit(public: str) -> Status:
    """409 conflict, reason cloud_limit: the account has its most chat workspaces signed in at once (20), none idle for
    15 minutes (one that is gets ended to make room). The pass was not used."""
    return Status("RETRY", "the Theodore service did not sign this chat's workspace in (cloud_limit): the account already has "
                           "the most chat workspaces it can have signed in at once, and none has been idle for 15 minutes. "
                           "The pass was not used.",
                  f"do not retry now. In 15 minutes (a workspace idle that long makes room), {_pass_again(public)}. Tell the "
                  f"user what follows.",
                  f"Theodore is signed in in the most chats your account can have at once. It can start in this chat in about "
                  f"15 minutes, or at once if you end a chat you no longer use in Settings, under Computers and assistants "
                  f"({core.site_name(COMPUTERS_PAGE)}).")


_REFUSAL_STATUS: Status | None = None


def refusal_status() -> Status:
    """The one answer of a command that learned, on any authenticated call, that the device was revoked or the account
    suspended (core.refusal). It cannot raise: whatever fails while it is built, a fixed block is answered."""
    global _REFUSAL_STATUS
    held = getattr(core._SCOPE, "status", None) if core._SCOPED else _REFUSAL_STATUS     # the tool server: per call
    if held is None:
        kind, code = core.refusal() or ("revoked", "unauthenticated")
        try:
            built = revoked_status() if kind == "revoked" else suspended_status(code)
        except BaseException:           # noqa: BLE001  the central handler never fails
            built = _static_sign_in(kind)
        built.refusal = True
        from . import withdraw
        held = withdraw.annotate(built)
        if core._SCOPED:
            core._SCOPE.status = held
        else:
            _REFUSAL_STATUS = held
    return held


_REVOKED_REASON = ("this device was signed out of Theodore (from the portal, by a suspension of the account that has since "
                   "been lifted, or its sign-in is no longer valid); its stored sign-in and licence were deleted, and one new "
                   "sign-in brings it back.")
SUPPORT_EMAIL = "support@theodoreand.ai"


def _static_sign_in(kind: str) -> Status:
    if kind == "revoked":
        try:
            if cloud_pass_route():
                return workspace_sign_in_status(revoked=True)
        except Exception:  # noqa: BLE001  the fixed block below, whatever fails here
            pass
    if kind != "revoked":
        return Status("NO_ENTITLEMENT", "the Theodore account is suspended or its plan is not active; the stored licence was deleted.",
                      f"do not retry and do not start a sign-in. Tell the user to check their Theodore account or write to {SUPPORT_EMAIL}.",
                      "Your Theodore account is not active at the moment.")
    return Status("SIGN_IN_REQUIRED", _REVOKED_REASON, f"run {quoted_launcher()} login --start and follow what it prints.",
                  "Theodore was signed out on this computer and needs a one-time sign-in again.")


def revoked_status() -> Status:
    """SIGN_IN_REQUIRED with the sign-in link, or, when a new sign-in cannot be started, what to do once the connection
    is back. Never opens a browser."""
    try:
        started = login_start(_REVOKED_REASON)
    except Exception as exc:        # noqa: BLE001  an answer too large, a broken one: the fixed block, with why
        started = core.internal(f"{exc.__class__.__name__}")
    if started.name != "SIGN_IN_REQUIRED":
        started = Status("SIGN_IN_REQUIRED", _REVOKED_REASON,
                         f"a new sign-in could not be started ({started.summary}). "
                         f"When the connection is back, run {quoted_launcher()} login --start and follow what it prints.",
                         "Theodore was signed out on this computer and needs a new sign-in; I will start it once the internet connection is back.")
    return started


def suspended_status(code: str) -> Status:
    """The account is suspended or its plan inactive (403): the licence is deleted, the credential kept (a suspension
    can be lifted; a deleted account's installations are revoked, which is the 401 route)."""
    if code == "account_suspended":     # a sign-in cannot help: no link, the way out is Theodore (lane EXPOSURE)
        return Status("NO_ENTITLEMENT", "the Theodore service refused this account (account_suspended): the account is suspended. "
                                        "The stored licence was deleted; nothing runs until Theodore lifts the suspension.",
                      f"do not retry and do not start a sign-in. Tell the user that their Theodore account is suspended and that "
                      f"they can write to {SUPPORT_EMAIL}.",
                      f"Your Theodore account is suspended, so Theodore cannot run. Please contact Theodore at {SUPPORT_EMAIL}.")
    return Status("NO_ENTITLEMENT", f"the Theodore service refused this account ({code}): its plan is not active. "
                                    "The stored licence was deleted; nothing runs until the plan is active again.",
                  f"do not retry. Tell the user; they can check their plan at {core.site_url('/app/plan')}.",
                  f"Your Theodore plan is not active at the moment. You can check it at {core.site_name('/app/plan')}.")


def signed_in_status(claims: dict) -> Status:
    return Status("OK", f"this computer is signed in to Theodore (plan {claims.get('plan', 'unknown')}).",
                  "run the command you were running before the sign-in.",
                  "Theodore is signed in on this computer.")


def finish_pending(wait_seconds: float) -> bool:
    """A sign-in started from a chat, which has no shell for `login --finish`: when a browser sign-in is pending (and
    not expired) and this computer has no credential yet, ask the service whether it was approved, for at most
    `wait_seconds`, and adopt it. True when this computer is signed in now. Cheap when nothing is pending: one file
    check, no credential read (state/device.json goes away with every sign-in)."""
    pending_path = core.home().state / "device.json"
    if not pending_path.exists():
        return False
    pending = core.read_json(pending_path)
    if not pending.get("device_code") or core.now() >= float(pending.get("expires_at") or 0):
        return False
    if credentials.load():
        return False
    return login_finish(wait_seconds, chat=True).name == "OK"


def login_finish(wait_seconds: float, chat: bool = False) -> Status:
    """`login --finish`, or (`chat`) a chat tool's call finishing the sign-in it started (finish_pending): that call
    answers with its own action, so the welcome is left owed for the chat's next begin (welcome.chat_welcome)."""
    pending_path = core.home().state / "device.json"
    pending = core.read_json(pending_path)
    core.register_secret(str(pending.get("device_code") or ""))
    if credentials.load() and not pending.get("device_code"):
        return signed_in_status(stored_token()[1])
    if not pending.get("device_code"):
        return login_start(link=True)
    interval = max(1, int(pending.get("interval") or 5))
    if core.is_loopback_api() and os.environ.get("THEODORE_TEST_POLL_INTERVAL"):
        interval = float(os.environ["THEODORE_TEST_POLL_INTERVAL"])
    deadline = time.monotonic() + max(0.0, wait_seconds)
    while True:
        try:
            bundle = api.call_json("device_token", body={"device_code": pending["device_code"]})
            _adopt(bundle)
            from . import welcome       # a set-up that ended with this link: its welcome, once per computer
            return welcome.after_sign_in(signed_in_status(stored_token()[1]), chat=chat)
        except api.NetworkError as error:
            return api.offline(error, "sign-in could not finish")
        except api.ApiError as error:
            if is_computer_limit(error):
                # W-17: approved in the browser, refused for the account's computer limit; a new link would be too
                core.remove_tree(pending_path)
                return computer_limit_status(error.message, via="link")
            if error.code == "slow_down":
                interval += 5
            elif error.code in ("access_denied", "expired_token", "invalid_grant"):
                core.remove_tree(pending_path)
                why = "the sign-in was declined in the browser." if error.code == "access_denied" else "the sign-in page expired."
                return login_start(why + " A new sign-in was started.", link=True)
            elif error.code != "authorization_pending":
                return api.status_from(error, "sign-in")
        if time.monotonic() + interval > deadline:
            return Status("SIGN_IN_PENDING", "the sign-in has not been approved in the browser yet.",
                          f"ask the user to approve at {pending['url']}, then run: {quoted_launcher()} login --finish --wait 90",
                          "I am still waiting for you to approve the Theodore sign-in in your browser.")
        time.sleep(interval)


COMPUTERS_PAGE = "/app/settings#connected"     # the portal's Settings, its group "Computers and assistants"


def is_computer_limit(error: "api.ApiError") -> bool:
    """The service refused a new computer for the account (409 conflict, details.reason computer_limit): activation
    with a code and the device flow's finish alike (W-17)."""
    return error.code == "conflict" and getattr(error, "reason", "") == "computer_limit"


def computer_limit_status(message: str, via: str, installed: bool = False) -> Status:
    """The account already has its maximum number of computers logged in (W-17). Another sign-in is refused the same
    way, so there is no link and nothing to retry; the person removes a computer in the portal. A code refused this way
    is not used: it works until it expires, an hour after it was made. `via`: "code" or "link" (the browser sign-in)."""
    said = " ".join(str(message or "").split())[:400] or "This account already has the most computers it can have logged in."
    if not said.endswith((".", "!", "?")):
        said += "."
    unused = ("The one-time code was not used; it works until it expires, an hour after it was made." if via == "code"
              else "The sign-in approved in the browser was not used.")
    again = ("paste the same set-up sentence again; if more than an hour has passed since you copied it, copy a fresh one "
             f"from Get started at {core.site_name('/app')}" if via == "code"
             else f"paste the set-up sentence from Get started at {core.site_name('/app')} again")
    return Status("COMPUTER_LIMIT",
                  f"{'Theodore is installed, but ' if installed else ''}the Theodore service did not log this computer in "
                  f"(computer_limit): {said} {unused}",
                  "do not retry, do not offer a sign-in link and do not run any other Theodore command: a new sign-in is "
                  "refused the same way until the user has removed a computer from their account. Tell the user what follows.",
                  f"Your Theodore account already has its maximum number of computers logged in, so this computer was not "
                  f"logged in. Remove one you no longer use in Settings, under Computers and assistants "
                  f"({core.site_name(COMPUTERS_PAGE)}), then {again}.")


def activation_refused(path: str) -> Status:
    """`login --refused FILE`: report the service's saved refusal of a one-time code."""
    try:
        with open(path, "rb") as handle:
            error = json.loads(handle.read(64 * 1024).decode("utf-8")).get("error")
        details = error.get("details") if isinstance(error, dict) else None
        if isinstance(details, dict) and error.get("code") == "conflict" and details.get("reason") == "computer_limit":
            return computer_limit_status(str(error.get("message") or ""), via="code", installed=True)
        code = error.get("code") if isinstance(error, dict) else None
        if code == "account_suspended":
            return Status("NO_ENTITLEMENT", "the Theodore service refused activation (account_suspended): the account is suspended.",
                          "do not retry or start a sign-in. Tell the user the message below.",
                          f"Your Theodore account is suspended. Please contact Theodore at {SUPPORT_EMAIL}.")
        if code in ("entitlement_inactive", "forbidden"):
            return Status("NO_ENTITLEMENT", f"the Theodore service refused activation ({code}): the account's plan is not active.",
                          "do not retry or start a sign-in. Tell the user the message below.",
                          f"Your Theodore plan is not active at the moment. You can check it at {core.site_name('/app/plan')}.")
        if isinstance(code, str) and code.strip():
            return api.status_from(api.ApiError(403, code, str(error.get("message") or "")), "activation")
    except (OSError, ValueError, AttributeError):
        pass
    return login_start()


def activation_rate_limited(retry_after: str | None) -> Status:
    """The service's limit on sign-ins per account (and per network) in an hour (W-16): the code was not used and is
    not wrong, so it is never reported as invalid."""
    try:
        minutes = max(1, -(-int(str(retry_after).strip()) // 60))
    except (TypeError, ValueError):
        minutes = 60
    return Status("RETRY", f"too many sign-ins on this Theodore account (or from this network) in the last hour; the "
                           f"activation code was not used. Try again in {minutes} minute{'s' if minutes != 1 else ''}.",
                  f"do not retry now. Tell the user, and run the same command again in {minutes} minutes (with a fresh "
                  f"sentence from {core.site_url('/app')} if this code has expired by then).",
                  f"There have been too many Theodore log-ins on your account in the last hour. Please try again in about "
                  f"{minutes} minute{'s' if minutes != 1 else ''}; your code was not used.")


def login_code(code: str) -> Status:
    """Redeem a one-time activation code from the portal. The code is never printed or logged."""
    code = code.strip().upper()
    core.register_secret(code)
    if not re.match(ACTIVATION_CODE_PATTERN, code):
        return core.usage("the activation code must look like ABCD-1234.",
                          f"use the code exactly as it appears in the sentence the user pasted, or run {quoted_launcher()} login --start.")
    try:
        bundle = api.call_json("device_activate", body={"code": code, **device_metadata()})
    except api.NetworkError as error:
        return api.offline(error, "the activation code could not be redeemed")
    except api.ApiError as error:
        if error.code == "rate_limited":
            return activation_rate_limited(error.retry_after)
        if is_computer_limit(error):
            return computer_limit_status(error.message, via="code")
        if error.code == "invalid_grant":
            # The service gives one answer for an unknown, used or expired code (no oracle of which codes exist).
            return Status("SIGN_IN_REQUIRED", "the activation code was not accepted: it may have expired or been used (codes last an hour and work once).",
                          f"run {quoted_launcher()} login --start and follow what it prints, or ask the user for a fresh sentence from {core.site_url('/app')}.",
                          "The Theodore activation code was not accepted (it may have expired or been used). I am starting a browser sign-in instead.")
        return api.status_from(error, "activation")
    _adopt(bundle)
    return signed_in_status(stored_token()[1])


def read_grant(flag: str | None, path: str | None) -> str:
    """The connector's grant from standard input (`--grant -`) or from a file only its owner can read
    (`--grant-file`), never from the command line: a credential bundle holds the installation secret, and a
    process's arguments are visible to other users and land in shell histories and logs."""
    if path:
        file = __import__("pathlib").Path(path)
        try:
            if not core.IS_WINDOWS and file.stat().st_mode & 0o077:
                raise core.usage("the grant file must be readable only by its owner (mode 0600).",
                                 "write it with mode 0600 (or pass it on standard input with --grant -) and run the command again.")
            return file.read_text(encoding="utf-8")
        except OSError as exc:
            raise core.usage(f"the grant file could not be read ({exc.__class__.__name__}).") from None
    if flag == "-":
        return sys.stdin.read()
    raise core.usage("a grant is never taken from the command line (it can carry the installation secret).",
                     "pass it on standard input: activate --grant - , or in a 0600 file: activate --grant-file <path>.")


def activate_grant(blob: str) -> Status:
    """Connector route: accept an entitlement token, or a base64url JSON credential bundle, handed over by the connector."""
    blob = blob.strip()
    if blob.count(".") == 2 and decode_claims(blob).get("aud") == ENTITLEMENT_AUD:
        core.home().ensure()
        save_token(blob)
        return signed_in_status(decode_claims(blob))
    try:
        bundle = json.loads(ed25519.b64url_decode(blob))
        _adopt(bundle)
    except (ValueError, TypeError):
        return core.usage("the grant is not a Theodore entitlement or credential bundle.",
                          "call the Theodore connector's begin tool again and pass its grant unchanged.")
    return signed_in_status(stored_token()[1])


def _fresh_update_state(reason: str) -> None:
    from . import install          # imported here: install imports this module
    install.reset_update_state(reason)


RELEASE_TIMEOUT = 5.0


def release_installation() -> bool | None:
    """Try to release this computer before its credential is deleted. True means confirmed by the service,
    False means unconfirmed, and None means there is no local sign-in record."""
    try:
        cred = credentials.load()
        if not cred:
            if credentials.has_local_record() or stored_token()[0]:
                core.log("release: the installation credential could not be read")
                return False
            return None
        try:
            token, claims = stored_token()
            if token and core.now() >= float(claims.get("exp") or 0):
                refresh(timeout=RELEASE_TIMEOUT, nudge_updates=False, learn_refusals=False)
        except Exception as error:
            # Release uses the installation secret and can still succeed if the licence refresh fails.
            core.log(f"release: licence refresh failed ({error})" if isinstance(error, api.ApiError)
                     else f"release: licence refresh failed ({error.__class__.__name__})")
        # An empty object as the body (the route reads none): a POST with no length is refused by some proxies.
        answer = api.call_json("installation_release", bearer=cred["installation_secret"], body={}, timeout=RELEASE_TIMEOUT,
                               redirects=False, learn_refusals=False)
        if isinstance(answer, dict) and answer.get("released") is True:
            return True
        core.log("release: the service's response did not confirm release")
    except api.ApiError as error:
        if error.http_status == 401 and error.code == "installation_revoked":
            return True
        core.log(f"release: the service did not confirm release (HTTP {error.http_status} {error.code})")
    except api.NetworkError as error:
        core.log(f"release: could not reach the service ({error.cause})")
    except Exception as error:       # never the reason a logout or an uninstall fails
        core.log(f"release: could not confirm release ({error.__class__.__name__})")
    return False


def logout() -> Status:
    release_installation()
    credentials.delete()
    delete_token()
    from . import device
    device.forget()
    _fresh_update_state("signed out")
    core.remove_tree(core.home().state / "device.json")
    core.remove_tree(core.home().state / "cloud-installation")      # a later sign-in says what it is
    from . import usage
    with contextlib.suppress(Exception):
        usage.forget()          # a later sign-in may be another account: nothing recorded for this one stays
    from . import conversations
    with contextlib.suppress(Exception):
        conversations.forget()  # shared requests waiting belong to this account: they are not sent for the next one
    from . import outbox
    with contextlib.suppress(Exception):
        outbox.forget()         # reports kept for later belong to this account: they are not sent for the next one
    return Status("OK", "this computer is signed out of Theodore.",
                  f"to sign in again run {quoted_launcher()} login --start.",
                  "Theodore is signed out on this computer.")


def whoami() -> Status:
    import_pending_activation()
    token, claims = stored_token()
    cred = credentials.load()
    if not cred and not token:
        return login_start()
    iid = (cred or {}).get("installation_id") or claims.get("iid") or "unknown"
    if cred and not token and not os.environ.get(ENTITLEMENT_ENV):
        # Signed in, no licence: the service refused the account (its plan ended, or it is suspended), or none was
        # fetched yet. Ask once; a refusal answers with its own status (cli prints it), offline says so (lane EXPOSURE).
        try:
            refresh(timeout=8.0, nudge_updates=False)
            token, claims = stored_token()
        except api.ApiError as error:
            if core.refused():
                raise api.status_from(error, "licence check") from None
            if error.code in DELETE_CREDENTIAL_ON:
                return login_start("this device was signed out; it needs to sign in again.")
            raise api.status_from(error, "licence check") from None
        except api.NetworkError:
            return Status("OK", f"signed in: installation {iid}, but no licence is stored and the Theodore service could not be "
                                f"reached to fetch one; credential in {credentials.describe()}.",
                          "nothing to do now; the next Theodore command fetches the licence when the computer is online.",
                          "Theodore is signed in on this computer and will confirm the licence once it is online.")
    exp = time.strftime("%Y-%m-%d", time.gmtime(float(claims.get("exp") or 0)))
    return Status("OK", f"signed in: installation {iid}, plan {claims.get('plan', 'unknown')}, channel {claims.get('chan', 'unknown')}, "
                        f"skills {', '.join(claims.get('feat') or []) or 'none'}, works offline until {exp}, credential in {credentials.describe()}.",
                  "nothing to do.", "Theodore is signed in on this computer.")
