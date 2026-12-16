"""The ``browser`` tool's URL gate: public http(s), or a local origin the operator listed.

A listed origin is exact ``host:port``: a loopback spelling, a dev name, or a
private-network IPv4 address (a router's admin page). Nothing a page or the agent
writes can add one.

One module, two callers. The ``browser`` MCP tool (``mcp_tools/browser.py``, the
stdio shim) applies :func:`url_allowed` to the URL an op is ASKED to open, before
the op leaves the shim. The gateway (``browser_harness/ops.py``, through
``OpContext.url_allowed``) applies the same predicate to the URL the navigation
actually COMMITTED on, after every redirect: a public page that answers 302 to
``http://127.0.0.1:<port>/`` or a link-local address would otherwise be read back
through a browser that may be the person's logged-in Chrome, one hop past the
gate. The gateway also judges the URL an op asks to open, with one input only it
has: the origins it trusts as itself (a tunnel, a tailnet name, ``dashboard.url``),
so this dashboard is refused under those names as under its loopback port. This
module judges a host by how it is written; the gateway resolves a public NAME the
gate admitted (:func:`public_dns_name`) in ``browser_harness.host_vet``.

Imports nothing from the dashboard or ``mcp_core``, so the shim can import it
without pulling the gateway in; the gateway's own port and origins are parameters.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable
from typing import Any
from urllib.parse import unquote_to_bytes, urlsplit

from kiro_crew.security import canonicalize_ip

_LOOPBACK_HOST_NAMES = {"localhost", "ip6-localhost", "ip6-loopback"}
#: The loopback spellings a listed origin may use (``urlsplit`` drops the brackets).
#: Any other listed host is a name, also checked against the gateway's own origins.
_LISTED_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
#: NAT64's well-known prefix (RFC 6052): the low 32 bits are the IPv4 it reaches.
_NAT64 = ipaddress.IPv6Network("64:ff9b::/96")
#: The IPv4-compatible form (``::a.b.c.d``): the low 32 bits are an IPv4 address too.
_V4_COMPAT = ipaddress.IPv6Network("::/96")

# Code points a browser refuses in a host once it is percent-decoded.
_FORBIDDEN_DECODED_HOST_CHARS = frozenset("%/@?#[]:\\<>^| ")


def _percent_decoded_host(host: str) -> str | None:
    """Decode ``host`` once, as the browser's URL parser does.

    ``urlsplit`` keeps ``%31%32%37.0.0.1`` encoded, but the browser decodes it
    to ``127.0.0.1``. Returns None when the browser would reject the decoded
    host (invalid UTF-8, or a char a host may not carry).
    """
    try:
        decoded = unquote_to_bytes(host).decode("utf-8")
    except UnicodeDecodeError:
        return None
    if any(
        ch in _FORBIDDEN_DECODED_HOST_CHARS or ord(ch) < 0x21 or ord(ch) == 0x7F for ch in decoded
    ):
        return None
    return decoded


def target_is_public(url: str) -> bool:
    """True iff ``url`` is an ordinary public http(s) page, judged by how its host is written.

    The browser accepts ANY http(s) URL, so without this a ``navigate`` op could
    drive a loopback control plane (this dashboard included) or the
    ``169.254.169.254`` metadata endpoint. Kept LOCAL (not imported from the
    dashboard) so the ``kirocrew-core`` shim stays free of dashboard deps.

    ``is_global`` subsumes loopback/link-local/private/CGNAT/reserved in one
    predicate, applied to the address and any embedded IPv4 (``ipv4_mapped``,
    ``sixtofour``, and the low 32 bits of a NAT64 ``64:ff9b::/96`` or IPv4-compatible
    ``::/96`` literal). The host is first run through ``security.canonicalize_ip`` so
    an alternate IPv4 encoding the browser would still normalize -- decimal
    (``2852039166``), hex (``0x...``), octal, short/mixed, IPv6-mapped -- is
    resolved to dotted-quad and caught rather than mistaken for a DNS name. DNS
    names are NOT resolved here (the shim calls this on its hot path); the gateway
    resolves the name this admits (:func:`public_dns_name`) before the browser
    opens it and on every landing (``browser_harness.host_vet``).

    A percent-encoded host (``%31%32%37.0.0.1``, ``loc%61lhost``) is decoded
    first, as the browser does, so every check below sees the browser's host.
    """
    return _judge(url)[0]


def public_dns_name(url: str) -> str | None:
    """The host name :func:`target_is_public` admitted *url* on, or ``None``.

    ``None`` for an IP literal in any encoding (already judged by address), for a
    URL the gate refuses, and so for every loopback origin an operator lists
    (``localhost``, ``127.0.0.1``, ``[::1]``): only a name that still has to be
    resolved is returned, folded as the browser reads it.
    """
    public, name = _judge(url)
    return name if public else None


def _judge(url: str) -> tuple[bool, str | None]:
    """``(public, dns_name)`` for :func:`target_is_public` and :func:`public_dns_name`."""
    raw = url.strip()
    # Parser-differential SSRF: reject backslash (Chromium treats it as '/'),
    # and any control/whitespace char (tab/CR/LF and the rest), which browsers
    # strip or normalize but urlsplit does not -- e.g.
    # ``http://169.254.169.254\@example.com/`` parses to host ``example.com``
    # here yet Chromium navigates to the metadata endpoint. A legitimate URL
    # needs none of these (percent-encode instead), so refuse rather than parse.
    if "\\" in raw or " " in raw or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        return False, None
    parts = urlsplit(raw)
    if parts.scheme.lower() not in ("http", "https"):
        return False, None
    host = parts.hostname or ""
    if "%" in host and ":" not in host:  # bracketed IPv6 keeps its own path
        decoded = _percent_decoded_host(host)
        if decoded is None:
            return False, None
        host = decoded
    host = host.lower().rstrip(".")
    if not host or host in _LOOPBACK_HOST_NAMES or host.endswith(".localhost"):
        return False, None
    # Reject non-ASCII hosts: a fullwidth-digit / IDN form the browser may
    # normalize toward a private IP would otherwise slip through the DNS branch
    # below. Legitimate IDN sites are reached by their ASCII punycode (xn--...).
    if any(ord(ch) > 0x7F for ch in host):
        return False, None
    try:
        addr: Any = ipaddress.ip_address(canonicalize_ip(host))
    except ValueError:
        return True, host  # a DNS name (not an IP in any encoding): the gateway resolves it
    candidates = [addr]
    for embedding in ("ipv4_mapped", "sixtofour"):
        embedded = getattr(addr, embedding, None)
        if embedded is not None:
            candidates.append(embedded)
    if addr in _NAT64 or addr in _V4_COMPAT:
        candidates.append(ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF))
    return all(c.is_global for c in candidates), None


def target_is_allowed_local(url: str, allowed: frozenset[str], gateway_port: int | None) -> bool:
    """True iff ``url`` is a local origin the operator listed, exactly.

    The exception to :func:`target_is_public`, never a relaxation of
    it: the same parser-differential refusals run first, then the URL's own
    ``host:port`` (default port filled in from the scheme) must equal an entry
    byte for byte. Only the shapes ``config.sections`` admits can ever match (the
    three loopback spellings, a host name the operator typed such as
    ``myapp.test:80``, or a dotted-quad RFC 1918 address such as ``10.0.0.1:80``),
    so an alternate IPv4 encoding (``0x7f000001``, ``2130706433``, ``010.0.0.1``)
    or a ``*.localhost`` name stays refused even when the address it spells is
    listed. A listed name is not resolved by
    ``host_vet``: the operator named it, and a page cannot write the list.
    Userinfo is refused outright so ``http://localhost:5173@host/`` cannot be
    read two ways. The gateway's own port (*gateway_port*) is refused even when
    listed: it is the control plane this gate exists to keep the browser away
    from; an unknown port refuses every local target.
    """
    if not allowed:
        return False
    origin = _origin_as_listed(url)
    if origin is None or f"{origin[0]}:{origin[1]}" not in allowed:
        return False
    if gateway_port is None:
        return False  # gateway port unknowable -> cannot prove this is not it
    return origin[1] != gateway_port


#: The host spellings a ``dashboard.browser_local_origins`` entry can carry.
_LISTABLE_HOSTS = frozenset({"localhost", "127.0.0.1", "[::1]"})


def _origin_as_listed(url: str) -> tuple[str, int] | None:
    """``(host, port)`` of *url* in the form a local-origins entry is written, or None.

    The same parser-differential refusals :func:`target_is_allowed_local` relies
    on: a backslash, space, control character, userinfo or non-http(s) scheme
    names no origin. The default port is filled in from the scheme.
    """
    raw = url.strip()
    if "\\" in raw or " " in raw or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        return None
    parts = urlsplit(raw)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or "@" in parts.netloc:
        return None
    host = (parts.hostname or "").lower()
    if host == "::1":
        host = "[::1]"
    try:
        port = parts.port
    except ValueError:
        return None
    if port is None:
        port = 443 if scheme == "https" else 80
    return host, port


def local_refusal_reason(url: str, gateway_port: int | None) -> str | None:
    """Why listing *url* under local origins could not open it, or None when it could.

    ``"gateway_port"``: a loopback spelling an entry can carry, on the gateway's
    own port, which :func:`target_is_allowed_local` refuses even when listed.
    ``"port_unknown"``: such a spelling while the gateway port cannot be read,
    when every local target is refused. Either way, telling the agent to have
    the origin listed sends the user on a round trip that cannot succeed.
    """
    origin = _origin_as_listed(url)
    if origin is None or origin[0] not in _LISTABLE_HOSTS:
        return None
    if gateway_port is None:
        return "port_unknown"
    return "gateway_port" if origin[1] == gateway_port else None


def _browser_origin(url: str) -> str:
    """``scheme://host[:port]`` of *url* as the browser reads it, or ``""``.

    The host is decoded and folded as :func:`target_is_public` folds it (an IP in
    any encoding to its canonical form) and a default port is dropped, so
    ``HTTPS://Dash.Example.com.:443/x`` and ``https://dash.example.com`` are one
    origin, as are ``http://134744072/`` and ``http://8.8.8.8/``.
    """
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:  # an unparsable entry or port names no origin
        return ""
    scheme = parts.scheme.lower()
    host = parts.hostname or ""
    if "%" in host and ":" not in host:
        host = _percent_decoded_host(host) or ""
    host = host.lower().rstrip(".")
    try:
        host = str(ipaddress.ip_address(canonicalize_ip(host)))
    except ValueError:
        pass  # a DNS name, compared as folded above
    if scheme not in ("http", "https") or not host:
        return ""
    if ":" in host:
        host = f"[{host}]"
    if port is None or port == (443 if scheme == "https" else 80):
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


def url_allowed(
    url: Any,
    allowed_local: frozenset[str],
    gateway_port: int | None,
    own_origins: Iterable[str] = (),
) -> bool:
    """The navigate gate: public, or an operator-listed local origin (never the gateway's).

    *own_origins* are the origins the gateway trusts as itself (its live
    ``allowed_origins``). A public URL, or a listed host NAME, on one of them is this
    dashboard under another name, refused like its loopback port; only the gateway
    knows them.
    """
    if not isinstance(url, str):
        return False
    if target_is_allowed_local(url, allowed_local, gateway_port):
        if (urlsplit(url.strip()).hostname or "").lower() in _LISTED_LOOPBACK_HOSTS:
            return True  # a loopback spelling: judged by the gateway port above
    elif not target_is_public(url):
        return False
    origin = _browser_origin(url)
    return all(_browser_origin(own) != origin for own in own_origins)


__all__ = ["public_dns_name", "target_is_allowed_local", "target_is_public", "url_allowed"]
