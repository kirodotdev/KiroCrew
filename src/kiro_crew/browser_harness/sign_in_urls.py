"""How the sign-in guard reads URLs and paused requests: hosts, origins, a
browser's own spelling of a URL, a paused response's headers, and which sign-in a
URL starts. ``sign_in_guard`` stays the import path for every name.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import parse_qs, quote, urljoin, urlsplit


def patterns(hosts: Sequence[str]) -> list[dict[str, str]]:
    """The ``Fetch.enable`` patterns: every document response, every sign-in-host request."""
    return [{"urlPattern": "*", "resourceType": "Document", "requestStage": "Response"}] + [
        # Any scheme and port; ``classify`` keeps the exact host, so a longer name
        # this wildcard also matches goes on.
        {"urlPattern": f"*://{host}*", "requestStage": "Request"}
        for host in hosts
    ]


def host_of(url: Any) -> str:
    """*url*'s host, lowercase, one trailing dot dropped (``host.`` is ``host``)."""
    try:
        host = (urlsplit(url).hostname or "").lower() if isinstance(url, str) else ""
    except ValueError:
        return ""
    return _bare(host)


def _bare(host: str) -> str:
    """*host* without one trailing dot: ``host.`` names the same host."""
    return host[:-1] if host.endswith(".") else host


def origin_of(url: Any) -> str:
    """``https://host[:port]`` of an ``https`` *url*, else ``""``."""
    try:
        parts = urlsplit(url) if isinstance(url, str) else None
        port = parts.port if parts is not None else None
    except ValueError:
        return ""
    if parts is None or parts.scheme != "https" or not parts.hostname or "@" in parts.netloc:
        return ""
    host = parts.hostname.lower()
    return f"https://{host}" + (f":{port}" if port and port != 443 else "")


def classify(event: Mapping[str, Any], hosts: Sequence[str]) -> tuple[str, str]:
    """``("continue" | "block" | "sign", sign_in_url)`` for one ``Fetch.requestPaused``."""
    request = event.get("request") or {}
    url = str(request.get("url") or "")
    status = event.get("responseStatusCode")
    if status is None:
        if host_of(url) not in hosts:
            return "continue", ""
        return ("sign" if event.get("resourceType") == "Document" else "block"), url
    if isinstance(status, int) and 300 <= status < 400:
        location = _header(event, "location")
        to = _join(url, location) if location else ""
        if to and host_of(to) in hosts:
            return "sign", to
    return "continue", ""


def _join(url: str, location: str) -> str:
    """*location* resolved against *url*; ``""`` for one ``urljoin`` cannot parse."""
    try:
        return urljoin(url, location)
    except ValueError:
        return ""


#: What a browser strips from both ends of a URL it parses (C0 controls and space),
#: and what it removes from anywhere in it (tab and newlines).
_URL_TRIM = "".join(map(chr, range(0x21)))
_URL_DROP = str.maketrans("", "", "\t\n\r")


def _as_sent(url: str) -> str:
    """The URL a browser requests for *url* (the navigate's, or a resolved
    ``Location``), to compare with the URL of a request it did send, which is compared
    as it is and never rewritten; ``""`` when it does not parse or carries a user name.

    Only what every browser does to such a URL is applied: both ends trimmed of
    controls and space, tab and newlines removed, the fragment dropped, scheme and
    host lowercase, a default port and an empty path dropped or made ``/``, an empty
    ``?`` kept, and a control character, space or non-ASCII character in the path or
    query percent-encoded as UTF-8. So the result is either the request the browser
    sends, or a spelling it never sends (one it would rewrite in another way, such as
    a bracket it encodes or a dot segment), which matches no request and fails closed.
    Two requests the browser sent differently never compare equal."""
    text = url.strip(_URL_TRIM).translate(_URL_DROP).split("#", 1)[0]
    try:
        parts = urlsplit(text)
        port = parts.port
        path = _encode_unsafe(parts.path or "/")
        query = _encode_unsafe("?" + parts.query) if "?" in text else ""
    except (ValueError, UnicodeError):
        return ""
    scheme, host = parts.scheme.lower(), (parts.hostname or "").lower()
    if not scheme or not host or "@" in parts.netloc:
        return ""
    if ":" in host:
        host = f"[{host}]"
    if port is not None and port != {"https": 443, "http": 80}.get(scheme):
        host = f"{host}:{port}"
    return f"{scheme}://{host}{path}{query}"


def _encode_unsafe(part: str) -> str:
    """*part* with each character no browser sends as it is (a control character, a
    space, DEL, anything past ASCII) percent-encoded as UTF-8, and the rest kept."""
    return "".join(ch if " " < ch < "\x7f" else quote(ch, safe="") for ch in part)


def _header(event: Mapping[str, Any], name: str) -> str:
    for item in event.get("responseHeaders") or []:
        if isinstance(item, Mapping) and str(item.get("name", "")).lower() == name:
            return str(item.get("value") or "")
    return ""


def _set_cookie_pairs(event: Mapping[str, Any]) -> list[dict[str, str]]:
    """``name=value`` of each ``Set-Cookie`` on the paused response (CDP joins them by newline)."""
    out = []
    for item in event.get("responseHeaders") or []:
        if not isinstance(item, Mapping) or str(item.get("name", "")).lower() != "set-cookie":
            continue
        for line in str(item.get("value") or "").split("\n"):
            pair = line.split(";", 1)[0]
            if "=" in pair:
                name, value = pair.split("=", 1)
                if name.strip():
                    out.append({"name": name.strip(), "value": value.strip()})
    return out


def _sign_in_kind(url: str) -> str:
    """Which sign-in *url* starts: its host, path, ``client_id`` and ``redirect_uri``
    (two sign-ins of one site may share a client and differ only in where the answer
    goes), never a value that changes per attempt (``state``, ``nonce``). ``""``
    when it names none. Held in memory only, as a fixed-size digest (:func:`digest`),
    to tell a second sign-in of a host from the same one again."""
    try:
        parts = urlsplit(url)
        query = parse_qs(parts.query)
    except ValueError:
        return ""
    if not parts.hostname:
        return ""
    client = (query.get("client_id") or [""])[0]
    redirect = (query.get("redirect_uri") or [""])[0]
    return digest(f"{parts.hostname.lower()}{parts.path}?{client} {redirect}")


def digest(text: str) -> str:
    """A fixed-size stand-in for *text* (a page-supplied URL or a part of one), so what
    the guard keeps to compare is bounded whatever the page sends."""
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()
