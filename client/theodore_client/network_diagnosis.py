"""Recognise network substitutions without trusting or displaying their content."""

from __future__ import annotations

from dataclasses import dataclass, replace
import re
from urllib.parse import urljoin, urlsplit

PREFIX_LIMIT = 4096
DIAGNOSTIC_CAUSES = ("WEB_FILTER", "TLS_INTERCEPT", "PROXY_AUTH")
_VENDORS = (
    (b"zscaler", "Zscaler"), (b"netskope", "Netskope"), (b"palo alto", "Palo Alto"),
    (b"blue coat", "Blue Coat"), (b"symantec", "Symantec"), (b"forcepoint", "Forcepoint"),
    (b"cisco umbrella", "Cisco Umbrella"), (b"fortiguard", "FortiGuard"), (b"check point", "Check Point"),
    (b"sophos", "Sophos"), (b"trellix", "Trellix"), (b"skyhigh", "Skyhigh"),
)


@dataclass(frozen=True)
class Diagnosis:
    cause: str
    host: str
    vendor: str = ""
    proxy: str = ""

    def with_proxy(self, server: str) -> Diagnosis:
        return replace(self, proxy=server)

    @property
    def detail(self) -> str:
        hint = f" ({self.vendor})" if self.vendor else ""
        if self.proxy:
            return f"{self.host} via proxy {self.proxy} returned an unexpected response{hint}"
        return f"{self.host} returned an unexpected response or redirect{hint}"


def hostname(url: str) -> str:
    try:
        return urlsplit(url).hostname or "Theodore"
    except ValueError:
        return "Theodore"


def domain(host: str) -> str:
    """The two-label domain of a Theodore host. Keep an address intact."""
    host = host.lower().rstrip(".")
    if not host or host.replace(".", "").isdigit() or ":" in host:
        return host
    return ".".join(host.split(".")[-2:])


def from_theodore_edge(headers) -> bool:
    return headers is not None and any(key.lower() == "cf-ray" for key in headers.keys())


def classify(url: str, status: int, headers, prefix: bytes | None, expected: str) -> Diagnosis | None:
    """Use only headers and a prefix. None for the prefix means the body has not been read yet."""
    if status in (204, 304, 407) or from_theodore_edge(headers):
        return None
    fields = {key.lower(): value for key, value in headers.items()} if headers is not None else {}
    host = hostname(url)
    location = fields.get("location")
    if 300 <= status < 400 and location:
        try:
            target = hostname(urljoin(url, location))
        except ValueError:
            target = ""
        if target != host and (not target or domain(target) != domain(host)):
            return Diagnosis("WEB_FILTER", host)
    start = (prefix or b"").removeprefix(b"\xef\xbb\xbf").lstrip().lower()
    mime = fields.get("content-type", "").partition(";")[0].strip().lower()
    html = mime == "text/html" or start.startswith((b"<!doctype html", b"<html"))
    json_start = start.startswith((b"{", b"[", b'"', b"true", b"false", b"null")) or bool(start and start[0] in b"-0123456789")
    # Empty HTTP errors and plain gateway outages retain their HTTP status.
    wrong_format = (expected == "json" and prefix is not None and not json_start
                    and (200 <= status < 300 or (bool(start) and 400 <= status < 500)))
    if html or wrong_format:
        vendor = next((label for marker, label in _VENDORS if marker in (prefix or b"").lower()), "")
        return Diagnosis("WEB_FILTER", host, vendor)
    return None


def issuer_cn(error: Exception) -> str:
    """An SSL verifier rarely exposes the peer certificate. Use only a printable issuer name when it does."""
    cert = getattr(error, "peer_certificate", None) or getattr(error, "certificate", None)
    if isinstance(cert, dict):
        for group in cert.get("issuer", ()):
            for key, value in group:
                if key == "commonName" and isinstance(value, str):
                    return re.sub(r"[^\w .,&()/-]", "", value, flags=re.ASCII)[:80].strip()
    return ""


# A company filter that blocks Theodore's sites on this computer does not block claude.ai: the connector runs from
# Claude's servers, so the person adds it once from their phone at /connect (its log-in is on Theodore's site) and asks
# for decks in claude.ai here. That page carries the rest (the full engine's Allowed websites, if their plan lets them).
def filter_fallback(site: str = "") -> str:
    page = site.split("//", 1)[-1] + "/connect" if site else "Theodore's site"
    return (f"You can still use it in Claude: 1. On your phone, open {page} and tap Connect Theodore to Claude. "
            "2. Then, on this computer, open claude.ai and ask for your deck.")


def filter_next(page: str = "") -> str:
    tail = f" Only if they ask how their IT could allow Theodore on this computer, the steps are at {page}." if page else ""
    return ("tell the user the message below, word for word, as two numbered steps; do not send them to an install page or ask them to contact "
            "IT." + tail)


def user_message(cause: str, host: str, issuer: str = "", page: str = "", *, evidence: str = "") -> str:
    """`page`: the stamped site's page for administrators of a network that allows only listed sites (the client holds
    no address of its own; api._diagnosis_status builds it from launcher.json's site_base). Without one, no pointer."""
    if evidence.startswith("via proxy configuration system settings"):
        return f"This computer's proxy configuration could not be loaded. Theodore could not connect to {host}."
    config = re.match(r"via proxy configuration ([A-Za-z0-9.:%_\[\]-]+)", evidence)
    selected = re.match(r"via proxy ([A-Za-z0-9.:%_\[\]-]+)", evidence)
    status = re.search(r"\(HTTP ([1-5][0-9]{2})\)", evidence)
    if config:
        return f"This computer's proxy configuration could not be loaded from {config[1]}. Theodore could not connect to {host}."
    server = selected[1].rstrip(":") if selected else ""
    proxy_name = f"The proxy {server}" if server else "The network proxy"
    if cause == "PROXY_AUTH":
        return f"{proxy_name} did not accept this account for {host} (HTTP 407). Theodore could not complete the request."
    if cause == "WEB_FILTER" and status and server:
        return f"{proxy_name} refused the connection to {host} (HTTP {status[1]}). Theodore could not complete the request."
    if cause == "WEB_FILTER" and server:
        return f"The connection to {host} through {server} returned the company's block page. Theodore stopped the request."
    if cause == "NETWORK":
        return f"Theodore could not connect to {host} through {server}."
    if cause == "TLS_INTERCEPT" and server:
        return f"This computer could not verify the certificate for {host} through {server}. Theodore stopped the request."
    if cause == "WEB_FILTER":
        return f"Your company's network blocks Theodore on this computer."
    issued = f", issued by '{issuer}'" if issuer else ""
    text = (f"Your company's network inspects secure connections to {host} with a certificate this computer "
            f"does not trust{issued}, so Theodore stopped rather than connect insecurely.")
    return f"{text} The steps for your company's administrators are at {page}." if page else text


def proxy_detail(host: str, cause: str, server: str = "", status: int = 0, config: str = "", *, reason: str = "") -> str:
    if config:
        return f"{host} via proxy configuration {config}"
    route = f"{host} via proxy {server}" if server else host
    if status:
        during = " during CONNECT" if cause == "WEB_FILTER" else ""
        return f"{route} (HTTP {status}){during}"
    if cause == "NETWORK":
        if reason == "refused":
            return f"{route} (connection refused)"
        if reason == "dns":
            return f"{route} (proxy name resolution failed)"
        return f"{route}: the proxy route could not be established"
    return route
