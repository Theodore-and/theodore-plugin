"""Filter and certificate failures at the HTTP boundary."""

import hashlib
import socket
import ssl
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from email.message import Message
from io import BytesIO
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))  # also when run as tests.<module>
import support  # noqa: E402,F401

from theodore_client import api, core  # noqa: E402

URL = "https://api.theodoreand.ai"
SITE = "https://theodoreand.ai"
IT_URL = SITE + "/install/network"   # the stamped site's page (the client holds no address of its own)
NEXT = "tell the user the message below, word for word; nothing else is needed from them now."


class Response(BytesIO):
    def __init__(self, status, body, mime):
        super().__init__(body)
        self.status = status
        self.headers = Message()
        self.headers["Content-Length"] = str(len(body))
        self.headers["Content-Type"] = mime


class NetworkDiagnosisTests(unittest.TestCase):
    def serve(self, status, mime, body, *, edge=False):
        response = Response(status, body, mime)
        if edge:
            response.headers["Cf-RaY"] = "fixture"
        opener = mock.Mock()
        if status >= 400:
            opener.open.side_effect = urllib.error.HTTPError(URL, status, "", response.headers, response)
        else:
            opener.open.return_value = response
        patcher = mock.patch.object(api, "_opener", lambda *_: opener)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.patch_config()
        return opener

    def patch_config(self):
        for patcher in (mock.patch.object(core, "_CONFIG", {"api_base": URL}), mock.patch.object(core, "site_base", lambda: SITE)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def temp_path(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return Path(directory.name)

    def test_json_filter_response(self):
        cases = [
            (200, "text/html", b"access denied"),
            (403, "text/plain", b" \r\n<!DOCTYPE html>private response"),
            (451, "text/plain", b"<HTML>private response"),
            (200, "text/plain", b"unexpected response"),
            (200, "application/json", b"{invalid"),
        ]
        for status, mime, body in cases:
            with self.subTest(status=status, mime=mime, body=body):
                self.serve(status, mime, body)
                with self.assertRaises(api.NetworkError) as caught:
                    api.call_json("keys")
                self.assertEqual(caught.exception.cause, "WEB_FILTER")
                answer = api.offline(caught.exception, "fetch Theodore's keys")
                self.assertEqual(answer.name, "OFFLINE")
                # The person is not sent to IT: Claude's connector runs from Claude's servers, added once from the phone.
                self.assertTrue(answer.next_step.startswith("tell the user the message below, word for word, as two numbered steps; do not send them"))
                self.assertIn(IT_URL, answer.next_step)
                self.assertEqual(
                    answer.tell_user,
                    "Your company's network blocks Theodore on this computer. You can still use it in "
                    "Claude: 1. On your phone, open theodoreand.ai/connect and tap Connect Theodore to Claude. 2. Then, on this "
                    "computer, open claude.ai and ask for your deck.",
                )
                self.assertNotIn(IT_URL, answer.tell_user)
                self.assertNotIn("private response", str(caught.exception))

    def test_api_refusal_or_outage_keeps_its_code(self):
        for status, body, expected in (
            (403, b'{"error":{"code":"forbidden"}}', "forbidden"),
            (503, b"temporarily unavailable", "http_503"),
        ):
            with self.subTest(status=status, body=body, expected=expected):
                self.serve(status, "text/plain", body)
                with self.assertRaises(api.ApiError) as caught:
                    api.call_json("keys")
                self.assertEqual(caught.exception.code, expected)

    def test_download_classifies_before_published_size(self):
        tmp_path = self.temp_path()
        self.serve(200, "application/octet-stream", b"<html>" + b"x" * 8192)
        dest = tmp_path / "artifact.tar"
        with self.assertRaises(api.NetworkError) as caught:
            api.download(URL + "/artifact", dest, sha256=hashlib.sha256(b"x").hexdigest(), size=1)
        self.assertEqual(caught.exception.cause, "WEB_FILTER")
        self.assertFalse(list(tmp_path.iterdir()))

    def test_foreign_redirect_is_never_followed_or_printed(self):
        headers = Message()
        headers["Location"] = "//foreign.invalid/deny?secret=hidden"
        for handler in (api._Redirects(), api._NoRedirects()):
            with self.subTest(handler=type(handler).__name__):
                request = urllib.request.Request(URL + "/a")
                with self.assertRaises(api.NetworkError) as caught:
                    handler.http_error_302(request, BytesIO(), 302, "", headers)
                self.assertEqual(caught.exception.cause, "WEB_FILTER")
                self.assertNotIn("secret", str(caught.exception))

    def test_tls_verification_and_reset_are_distinct(self):
        verify = ssl.SSLCertVerificationError("untrusted")
        verify.peer_certificate = {"issuer": ((("commonName", "Corp\r\n<root>"),),)}
        for reason, cause in (
            (verify, "TLS_INTERCEPT"),
            (ssl.SSLError("unexpected EOF"), "NETWORK"),
            (OSError("Tunnel connection failed: 407 Proxy Authentication Required"), "PROXY_AUTH"),
        ):
            with self.subTest(reason=reason, cause=cause):
                opener = self.serve(200, "application/json", b"{}")
                opener.open.side_effect = urllib.error.URLError(reason)
                with self.assertRaises(api.NetworkError) as caught:
                    api.request("GET", URL + "/a")
                self.assertEqual(caught.exception.cause, cause)
                if cause == "TLS_INTERCEPT":
                    failure = api.setup_network_failed(caught.exception, "setup")
                    persisted = api.setup_failed(caught.exception.cause, failure.summary.split(": ", 1)[1])
                    for status in (api.offline(caught.exception, "connect to Theodore"), failure, persisted):
                        self.assertEqual(status.next_step, NEXT)
                        self.assertEqual(
                            status.tell_user,
                            "Your company's network inspects secure connections to api.theodoreand.ai with a certificate "
                            "this computer does not trust, issued by 'Corproot', so Theodore stopped rather than connect "
                            f"insecurely. The steps for your company's administrators are at {IT_URL}.",
                        )
                    self.assertTrue(caught.exception.detail.endswith(f": {verify}"))

    def test_connect_refusal_keeps_the_existing_cloud_status(self):
        opener = self.serve(200, "application/json", b"{}")
        opener.open.side_effect = urllib.error.URLError(OSError("Tunnel connection failed: 403 Forbidden"))
        for cloud, name, cause in ((False, "OFFLINE", "WEB_FILTER"), (True, "CONNECTOR_REQUIRED", "NETWORK")):
            with self.subTest(cloud=cloud, name=name, cause=cause):
                with mock.patch.object(core, "cloud_sandbox", return_value=cloud):
                    with self.assertRaises(api.NetworkError) as caught:
                        api.request("GET", URL + "/a")
                    self.assertEqual(api.offline(caught.exception, "connect").name, name)
                self.assertEqual(caught.exception.cause, cause)

    def test_only_html_without_an_edge_header_is_a_filter(self):
        for edge in (True, False):
            for status in (404, 429, 502):
                with self.subTest(status=status, edge=edge):
                    self.serve(status, "text/html", b"<!doctype html><html>unavailable</html>", edge=edge)
                    if edge:
                        with self.assertRaises(api.ApiError) as caught:
                            api.call_json("keys")
                        self.assertEqual(caught.exception.http_status, status)
                        self.assertEqual(caught.exception.code, f"http_{status}")
                    else:
                        with self.assertRaises(api.NetworkError) as caught:
                            api.call_json("keys")
                        self.assertEqual(caught.exception.cause, "WEB_FILTER")

    def test_invalid_edge_json_keeps_the_internal_error(self):
        self.serve(200, "application/json", b"{invalid", edge=True)
        with self.assertRaises(core.Status) as caught:
            api.call_json("keys")
        self.assertEqual(caught.exception.name, "INTERNAL")
        self.assertIn(
            "the Theodore API answered keys with something that is not JSON (HTTP 200).",
            caught.exception.summary,
        )

    def test_connection_detail_preserves_dns_reason_and_strips_credentials_and_query(self):
        opener = self.serve(200, "application/json", b"{}")
        reason = socket.gaierror(-2, "Name or service not known")
        opener.open.side_effect = urllib.error.URLError(reason)
        with self.assertRaises(api.NetworkError) as caught:
            api.request("GET", URL + "/a?code=hidden")
        self.assertEqual(caught.exception.detail, f"could not connect to api.theodoreand.ai: {reason}")
        answer = api.offline(caught.exception, "connect")
        self.assertEqual(
            answer.tell_user, "Theodore could not reach its service. Please check the internet connection."
        )

        reason = OSError("proxy https://name:pass@example.com/check?code=hidden failed " + "x" * 200)
        error = api._network_error(urllib.error.URLError(reason), URL)
        self.assertIn("proxy https://example.com/check failed", error.detail)
        self.assertNotIn("name:pass", error.detail)
        self.assertNotIn("hidden", error.detail)
        self.assertEqual(len(error.detail), 200)

    def test_authenticated_non_envelope_403_is_web_filter(self):
        for body in (b"Access denied", b'{"error":{}}', b'{"error":"installation_revoked"}'):
            for kind in ("markdown", "zip", "jpeg", "binary", "json"):
                with self.subTest(kind=kind, body=body):
                    self.serve(403, "text/plain", body)
                    with mock.patch.object(api, "_signed_out") as signed_out, self.assertRaises(api.NetworkError) as caught:
                        api.request("GET", URL + "/test", expected=kind, bearer="held")
                    self.assertEqual(caught.exception.cause, "WEB_FILTER")
                    signed_out.assert_not_called()

    def test_edge_error_without_envelope_does_not_sign_out(self):
        for status, body in ((401, b"<html>Denied"), (403, b"Denied")):
            with self.subTest(status=status, body=body):
                self.serve(status, "text/plain", body, edge=True)
                with mock.patch.object(api, "_still_held", return_value=True), mock.patch.object(api, "_signed_out") as signed_out:
                    with self.assertRaises(api.ApiError) as caught:
                        api.request("GET", URL + "/test", bearer="held")
                    self.assertEqual(caught.exception.http_status, status)
                signed_out.assert_not_called()

    def test_authenticated_download_missing_at_edge_is_an_api_error(self):
        tmp_path = self.temp_path()
        self.serve(404, "text/plain", b"not found", edge=True)
        with self.assertRaises(api.ApiError) as caught:
            api.download(URL + "/missing", tmp_path / "file", sha256="0" * 64, bearer="held")
        self.assertEqual(caught.exception.http_status, 404)

    def test_bare_pooled_and_wrapped_cert_errors_have_the_same_diagnosis(self):
        error = ssl.SSLCertVerificationError("certificate rejected")
        error.reason = "CERTIFICATE_VERIFY_FAILED"
        self.patch_config()
        pool = api.KeptAlive()
        with mock.patch.object(pool, "_proxy", return_value=None), mock.patch.object(pool, "_open", side_effect=error):
            with self.assertRaises(api.NetworkError) as caught:
                pool.request("GET", URL + "/test")
        wrapped = api._network_error(urllib.error.URLError(error), URL)
        self.assertEqual(caught.exception.cause, wrapped.cause)
        self.assertEqual(wrapped.cause, "TLS_INTERCEPT")
        self.assertEqual(caught.exception.detail, wrapped.detail)

    def test_oversized_unverified_403_is_a_filter_for_an_authenticated_download(self):
        tmp_path = self.temp_path()
        self.serve(403, "text/plain", b"x" * (api.ERROR_LIMIT + 1))
        with self.assertRaises(api.NetworkError) as caught:
            api.download(URL + "/denied", tmp_path / "file", sha256="0" * 64, bearer="held")
        self.assertEqual(caught.exception.cause, "WEB_FILTER")


class ResolvedProxyTests(unittest.TestCase):
    serve = NetworkDiagnosisTests.serve
    patch_config = NetworkDiagnosisTests.patch_config
    temp_path = NetworkDiagnosisTests.temp_path

    def test_connect_refusals_do_not_bypass_proxy_or_learn_origin_credentials(self):
        from theodore_client import proxy
        choice = "http://user:proxy-private@proxy.invalid:3128"
        for status, cause in ((407, "PROXY_AUTH"), (403, "WEB_FILTER")):
            with self.subTest(status=status):
                opener = self.serve(200, "application/json", b"{}")
                opener.open.side_effect = urllib.error.URLError(OSError(f"Tunnel connection failed: {status}"))
                with mock.patch.object(proxy, "route_for", return_value=proxy.Route((choice, None))), \
                        self.assertRaises(api.NetworkError) as caught:
                    api.request("POST", URL + "/activate?code=private-code", bearer="private-bearer", body=b"{}")
                self.assertEqual(opener.open.call_count, 1)
                self.assertEqual(caught.exception.cause, cause)
                detail = str(caught.exception)
                self.assertIn("proxy.invalid:3128", detail)
                self.assertIn(api.network_diagnosis.hostname(URL), detail)
                for secret in ("proxy-private", "private-code", "private-bearer"):
                    self.assertNotIn(secret, detail)

    def test_same_origin_redirect_reresolves_actual_target(self):
        from theodore_client import proxy
        opener = self.serve(200, "application/json", b"{}")
        first = Response(302, b"", "text/plain")
        first.headers["Location"] = "/next?policy=2"
        opener.open.side_effect = [first, Response(200, b"{}", "application/json")]
        with mock.patch.object(proxy, "route_for", side_effect=[
            proxy.Route(("http://one.invalid:8080",)), proxy.Route(("http://two.invalid:8080",))
        ]) as decide:
            self.assertEqual(api.request("GET", URL + "/first", expected="json")[2], b"{}")
        self.assertEqual([call.args[0] for call in decide.call_args_list], [URL + "/first", URL + "/next?policy=2"])

    def test_proxy_download_overrun_cleans_partial_file(self):
        from theodore_client import proxy
        destination = self.temp_path() / "artifact"
        opener = self.serve(200, "application/octet-stream", b"too long")
        with mock.patch.object(proxy, "route_for", return_value=proxy.Route(("http://selected.invalid:8080",))), \
                self.assertRaises(core.Status):
            api._download_once(URL + "/artifact", destination, sha256="0" * 64, size=2)
        self.assertFalse(destination.exists())
        self.assertFalse(destination.with_suffix(".part").exists())
        self.assertEqual(opener.open.call_count, 1)
