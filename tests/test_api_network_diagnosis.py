"""Filter and certificate failures at the HTTP boundary."""

import hashlib
from io import BytesIO
import socket
import ssl
import urllib.error
import urllib.request
from email.message import Message
from unittest import mock

import pytest

import support  # noqa: F401
from theodore_client import api, core

URL = "https://api.theodoreand.ai"
IT_URL = "https://github.com/Theodore-and/theodore-plugin/blob/main/docs/IT-ADMINS.md"
NEXT = "tell the user the message below, word for word; nothing else is needed from them now."


class Response(BytesIO):
    def __init__(self, status, body, mime):
        super().__init__(body)
        self.status = status
        self.headers = Message()
        self.headers["Content-Length"] = str(len(body))
        self.headers["Content-Type"] = mime


def serve(monkeypatch, status, mime, body, *, edge=False):
    response = Response(status, body, mime)
    if edge:
        response.headers["Cf-RaY"] = "fixture"
    opener = mock.Mock()
    if status >= 400:
        opener.open.side_effect = urllib.error.HTTPError(URL, status, "", response.headers, response)
    else:
        opener.open.return_value = response
    monkeypatch.setattr(api, "_opener", lambda *_: opener)
    monkeypatch.setattr(core, "_CONFIG", {"api_base": URL})
    return opener


@pytest.mark.parametrize("status, mime, body", [
    (200, "text/html", b"access denied"),
    (403, "text/plain", b" \r\n<!DOCTYPE html>private response"),
    (451, "text/plain", b"<HTML>private response"),
    (200, "text/plain", b"unexpected response"),
    (200, "application/json", b"{invalid"),
])
def test_json_filter_response(monkeypatch, status, mime, body):
    serve(monkeypatch, status, mime, body)
    with pytest.raises(api.NetworkError) as caught:
        api.call_json("keys")
    assert caught.value.cause == "WEB_FILTER"
    answer = api.offline(caught.value, "fetch Theodore's keys")
    assert answer.name == "OFFLINE"
    assert answer.next_step == NEXT
    assert answer.tell_user == (
        "Your company's network is blocking Theodore's service: api.theodoreand.ai answered with the network's own page "
        "instead of Theodore's. If your company allows only listed sites, the steps for its administrators are at "
        f"{IT_URL}."
    )
    assert "private response" not in str(caught.value)


@pytest.mark.parametrize("status, body, expected", [
    (403, b'{"error":{"code":"forbidden"}}', "forbidden"),
    (503, b"temporarily unavailable", "http_503"),
])
def test_api_refusal_or_outage_keeps_its_code(monkeypatch, status, body, expected):
    serve(monkeypatch, status, "text/plain", body)
    with pytest.raises(api.ApiError) as caught:
        api.call_json("keys")
    assert caught.value.code == expected


def test_download_classifies_before_published_size(monkeypatch, tmp_path):
    serve(monkeypatch, 200, "application/octet-stream", b"<html>" + b"x" * 8192)
    dest = tmp_path / "artifact.tar"
    with pytest.raises(api.NetworkError) as caught:
        api.download(URL + "/artifact", dest, sha256=hashlib.sha256(b"x").hexdigest(), size=1)
    assert caught.value.cause == "WEB_FILTER"
    assert not list(tmp_path.iterdir())


def test_foreign_redirect_is_never_followed_or_printed():
    headers = Message()
    headers["Location"] = "//foreign.invalid/deny?secret=hidden"
    for handler in (api._Redirects(), api._NoRedirects()):
        request = urllib.request.Request(URL + "/a")
        with pytest.raises(api.NetworkError) as caught:
            handler.http_error_302(request, BytesIO(), 302, "", headers)
        assert caught.value.cause == "WEB_FILTER"
        assert "secret" not in str(caught.value)


def test_tls_verification_and_reset_are_distinct(monkeypatch):
    verify = ssl.SSLCertVerificationError("untrusted")
    verify.peer_certificate = {"issuer": ((("commonName", "Corp\r\n<root>"),),)}
    for reason, cause in ((verify, "TLS_INTERCEPT"),
                          (ssl.SSLError("unexpected EOF"), "NETWORK"),
                          (OSError("Tunnel connection failed: 407 Proxy Authentication Required"), "PROXY_AUTH")):
        opener = serve(monkeypatch, 200, "application/json", b"{}")
        opener.open.side_effect = urllib.error.URLError(reason)
        with pytest.raises(api.NetworkError) as caught:
            api.request("GET", URL + "/a")
        assert caught.value.cause == cause
        if cause == "TLS_INTERCEPT":
            failure = api.setup_network_failed(caught.value, "setup")
            persisted = api.setup_failed(caught.value.cause, failure.summary.split(": ", 1)[1])
            for status in (api.offline(caught.value, "connect to Theodore"), failure, persisted):
                assert status.next_step == NEXT
                assert status.tell_user == (
                    "Your company's network inspects secure connections to api.theodoreand.ai with a certificate "
                    "this computer does not trust, issued by 'Corproot', so Theodore stopped rather than connect "
                    f"insecurely. The steps for your company's administrators are at {IT_URL}."
                )
            assert caught.value.detail.endswith(f": {verify}")


def test_connect_refusal_keeps_the_existing_cloud_status(monkeypatch):
    opener = serve(monkeypatch, 200, "application/json", b"{}")
    opener.open.side_effect = urllib.error.URLError(OSError("Tunnel connection failed: 403 Forbidden"))
    for cloud, name, cause in ((False, "OFFLINE", "WEB_FILTER"), (True, "CONNECTOR_REQUIRED", "NETWORK")):
        with mock.patch.object(core, "cloud_sandbox", return_value=cloud), pytest.raises(api.NetworkError) as caught:
            api.request("GET", URL + "/a")
        with mock.patch.object(core, "cloud_sandbox", return_value=cloud):
            assert api.offline(caught.value, "connect").name == name
        assert caught.value.cause == cause


@pytest.mark.parametrize("status", [404, 429, 502])
@pytest.mark.parametrize("edge", [True, False])
def test_only_html_without_an_edge_header_is_a_filter(monkeypatch, status, edge):
    serve(monkeypatch, status, "text/html", b"<!doctype html><html>unavailable</html>", edge=edge)
    if edge:
        with pytest.raises(api.ApiError) as caught:
            api.call_json("keys")
        assert caught.value.http_status == status
        assert caught.value.code == f"http_{status}"
    else:
        with pytest.raises(api.NetworkError) as caught:
            api.call_json("keys")
        assert caught.value.cause == "WEB_FILTER"


def test_invalid_edge_json_keeps_the_internal_error(monkeypatch):
    serve(monkeypatch, 200, "application/json", b"{invalid", edge=True)
    with pytest.raises(core.Status) as caught:
        api.call_json("keys")
    assert caught.value.name == "INTERNAL"
    assert "the Theodore API answered keys with something that is not JSON (HTTP 200)." in caught.value.summary


def test_connection_detail_preserves_dns_reason_and_strips_credentials_and_query(monkeypatch):
    opener = serve(monkeypatch, 200, "application/json", b"{}")
    reason = socket.gaierror(-2, "Name or service not known")
    opener.open.side_effect = urllib.error.URLError(reason)
    with pytest.raises(api.NetworkError) as caught:
        api.request("GET", URL + "/a?code=hidden")
    assert caught.value.detail == f"could not connect to api.theodoreand.ai: {reason}"
    answer = api.offline(caught.value, "connect")
    assert answer.tell_user == "Theodore could not reach its service. Please check the internet connection."

    reason = OSError("proxy https://name:pass@example.com/check?code=hidden failed " + "x" * 200)
    error = api._network_error(urllib.error.URLError(reason), URL)
    assert "proxy https://example.com/check failed" in error.detail
    assert "name:pass" not in error.detail and "hidden" not in error.detail
    assert len(error.detail) == 200


@pytest.mark.parametrize("kind", ["markdown", "zip", "jpeg", "binary", "json"])
@pytest.mark.parametrize("body", [b"Access denied", b'{"error":{}}', b'{"error":"installation_revoked"}'])
def test_authenticated_non_envelope_403_is_web_filter(monkeypatch, kind, body):
    serve(monkeypatch, 403, "text/plain", body)
    with mock.patch.object(api, "_signed_out") as signed_out, pytest.raises(api.NetworkError) as caught:
        api.request("GET", URL + "/test", expected=kind, bearer="held")
    assert caught.value.cause == "WEB_FILTER"
    signed_out.assert_not_called()


@pytest.mark.parametrize("status, body", [(401, b"<html>Denied"), (403, b"Denied")])
def test_edge_error_without_envelope_does_not_sign_out(monkeypatch, status, body):
    serve(monkeypatch, status, "text/plain", body, edge=True)
    with mock.patch.object(api, "_still_held", return_value=True), mock.patch.object(api, "_signed_out") as signed_out:
        with pytest.raises(api.ApiError) as caught:
            api.request("GET", URL + "/test", bearer="held")
        assert caught.value.http_status == status
    signed_out.assert_not_called()


def test_authenticated_download_missing_at_edge_is_an_api_error(monkeypatch, tmp_path):
    serve(monkeypatch, 404, "text/plain", b"not found", edge=True)
    with pytest.raises(api.ApiError) as caught:
        api.download(URL + "/missing", tmp_path / "file", sha256="0" * 64, bearer="held")
    assert caught.value.http_status == 404


def test_bare_pooled_and_wrapped_cert_errors_have_the_same_diagnosis(monkeypatch):
    error = ssl.SSLCertVerificationError("certificate rejected")
    error.reason = "CERTIFICATE_VERIFY_FAILED"
    monkeypatch.setattr(core, "_CONFIG", {"api_base": URL})
    pool = api.KeptAlive()
    with mock.patch.object(pool, "_proxy", return_value=None), mock.patch.object(pool, "_open", side_effect=error):
        with pytest.raises(api.NetworkError) as caught:
            pool.request("GET", URL + "/test")
    wrapped = api._network_error(urllib.error.URLError(error), URL)
    assert caught.value.cause == wrapped.cause == "TLS_INTERCEPT"
    assert caught.value.detail == wrapped.detail



def test_oversized_unverified_403_is_a_filter_for_an_authenticated_download(monkeypatch, tmp_path):
    serve(monkeypatch, 403, "text/plain", b"x" * (api.ERROR_LIMIT + 1))
    with pytest.raises(api.NetworkError) as caught:
        api.download(URL + "/denied", tmp_path / "file", sha256="0" * 64, bearer="held")
    assert caught.value.cause == "WEB_FILTER"
