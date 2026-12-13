"""Authenticated/configured HTTP boundary; deliberately independent of domain modules.

No redirects, including same-origin: a redirect is not authorization to replay
credentials, request bodies, signatures or a billable operation. Public web
navigation uses its own DNS-pinned, credential-free transport instead.
"""
from __future__ import annotations

import ipaddress
import urllib.error
import urllib.parse
import urllib.request


class UnsafeEndpoint(urllib.error.URLError):
    """A request rejected locally, before any network I/O."""


def origin(url: str) -> tuple[str, str, int]:
    try:
        p = urllib.parse.urlsplit(url)
        if p.scheme not in {"http", "https"} or not p.hostname or p.username is not None or p.password is not None:
            raise ValueError
        if any(ord(c) < 32 or ord(c) == 127 for c in url) or "\\" in p.netloc:
            raise ValueError
        host = p.hostname.encode("idna").decode("ascii").lower()
        port = p.port if p.port is not None else (443 if p.scheme == "https" else 80)
        if not 1 <= port <= 65535:
            raise ValueError
        return p.scheme, host, port
    except (ValueError, UnicodeError, TypeError):
        raise UnsafeEndpoint("invalid configured HTTP endpoint") from None


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_target(url: str) -> tuple[str, str, int]:
    target = origin(url)
    if target[0] == "http" and not is_loopback(target[1]):
        raise UnsafeEndpoint("configured remote HTTP endpoint requires HTTPS")
    return target


class RejectRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def open_request(request: urllib.request.Request, *, timeout: float):
    """Open once, with normal TLS verification and no ambient global opener.

    Loopback does not use environment proxies. Configured HTTPS retains system
    proxy support (including corporate TLS trust); OS trust remains authoritative.
    """
    _, host, _ = validate_target(request.full_url)
    handlers = [RejectRedirects()]
    if is_loopback(host):
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers).open(request, timeout=timeout)
