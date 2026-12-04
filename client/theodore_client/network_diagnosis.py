"""Recognise network substitutions without trusting or displaying their content."""

from __future__ import annotations

from dataclasses import dataclass
import re
from urllib.parse import urljoin, urlsplit

PREFIX_LIMIT = 4096
DIAGNOSTIC_CAUSES = ("WEB_FILTER", "TLS_INTERCEPT")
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

    @property
    def detail(self) -> str:
        hint = f" ({self.vendor})" if self.vendor else ""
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


def user_message(cause: str, host: str, issuer: str = "", page: str = "") -> str:
    """`page`: the stamped site's page for administrators of a network that allows only listed sites (the client holds
    no address of its own; api._diagnosis_status builds it from launcher.json's site_base). Without one, no pointer."""
    if cause == "WEB_FILTER":
        text = (f"Your company's network is blocking Theodore's service: {host} answered with the network's own page "
                "instead of Theodore's.")
        return f"{text} If your company allows only listed sites, the steps for its administrators are at {page}." if page else text
    issued = f", issued by '{issuer}'" if issuer else ""
    text = (f"Your company's network inspects secure connections to {host} with a certificate this computer "
            f"does not trust{issued}, so Theodore stopped rather than connect insecurely.")
    return f"{text} The steps for your company's administrators are at {page}." if page else text
