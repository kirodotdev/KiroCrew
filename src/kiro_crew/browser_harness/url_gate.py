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
#: Cloud metadata services outside the link-local ranges: AWS over IPv6 (instance
#: metadata and EKS Pod Identity), Alibaba Cloud (inside CGNAT), GCP over IPv6, the
#: Azure wire server and OCI's. No ordinary name answers these. The Azure one is
#: ``is_global``, so a literal of it is refused by this list, not by that flag.
#: ``host_vet`` judges DNS answers by the same set.
_METADATA = frozenset(
    ipaddress.ip_address(a)
    for a in (
        "fd00:ec2::254",
        "fd00:ec2::23",
        "100.100.100.200",
        "fd20:ce::254",
        "168.63.129.16",
        "192.0.0.192",
    )
)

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


def _ipv4_number(part: str) -> bool:
    """Whether *part* is one IPv4 number as a browser reads it.

    Decimal digits, ``0x`` and hex digits (a bare ``0x`` is 0), or a leading ``0`` and octal
    digits. Python's ``int(part, 0)`` also takes ``_``, ``+`` and ``0b``, which a browser
    reads as part of a name.
    """
    if part.startswith("0x"):
        return all(ch in "0123456789abcdef" for ch in part[2:])
    if part.startswith("0"):
        return all(ch in "01234567" for ch in part[1:])
    return bool(part) and all(ch in "0123456789" for ch in part)


def _literal_text(host: str) -> str:
    """*host* (lowercase, trailing dots dropped) folded to its canonical IP text, or unchanged.

    An IPv4 host is a literal only when every part is an :func:`_ipv4_number`; any other
    spelling (``1_2.0.0.1``) is a name, so the gateway resolves it as one.
    """
    if ":" in host:
        return canonicalize_ip(host)  # IPv6: urlsplit dropped the brackets
    parts = host.split(".")
    if len(parts) <= 4 and all(_ipv4_number(part) for part in parts):
        return canonicalize_ip(".".join("0" if part == "0x" else part for part in parts))
    return host


def target_is_public(url: str) -> bool:
    """True iff ``url`` is an ordinary public http(s) page, judged by how its host is written.

    The browser accepts ANY http(s) URL, so without this a ``navigate`` op could
    drive a loopback control plane (this dashboard included) or the
    ``169.254.169.254`` metadata endpoint. Kept LOCAL (not imported from the
    dashboard) so the ``kirocrew-core`` shim stays free of dashboard deps.

    ``is_global`` subsumes loopback/link-local/private/CGNAT/reserved in one
    predicate, applied to the address and any embedded IPv4 (``ipv4_mapped``,
    ``sixtofour``, and the low 32 bits of a NAT64 ``64:ff9b::/96`` or IPv4-compatible
    ``::/96`` literal), plus the cloud metadata addresses in ``_METADATA``. The host is first run through ``security.canonicalize_ip`` so
    an alternate IPv4 encoding the browser would still normalize -- decimal
    (``2852039166``), hex (``0x...``), octal, short/mixed, IPv6-mapped -- is
    resolved to dotted-quad and caught rather than mistaken for a DNS name; a spelling
    that is no number to a browser (``1_2.0.0.1``) is judged as a name (:func:`_literal_text`). DNS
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
    public, name, _address = _judge(url)
    return name if public else None


def literal_address(url: str) -> str | None:
    """The address *url*'s host is an IP literal for, as the gate folded it, or ``None``.

    ``None`` for a host name and for a URL the gate refuses outright. An alternate or
    percent-encoded spelling (``1572395022``, ``93.184.215.14.``) comes back canonical
    (``93.184.216.14``, ``93.184.215.14``), whether or not it is public: ``http_get``
    dials this address, never the host text, which ``http.client`` and the OS resolver
    can read as something else. ``None`` too for a host ending in two or more dots
    (``8.8.8.8..``): a browser reads it as a name, so it is handed to ``host_vet`` as
    that name (:func:`public_dns_name`).
    """
    address = _judge(url)[2]
    return None if address is None else str(address)


def _judge(url: str) -> tuple[bool, str | None, Any]:
    """``(public, dns_name, literal address)`` for the functions above."""
    raw = url.strip()
    # Parser-differential SSRF: reject backslash (Chromium treats it as '/'),
    # and any control/whitespace char (tab/CR/LF and the rest), which browsers
    # strip or normalize but urlsplit does not -- e.g.
    # ``http://169.254.169.254\@example.com/`` parses to host ``example.com``
    # here yet Chromium navigates to the metadata endpoint. A legitimate URL
    # needs none of these (percent-encode instead), so refuse rather than parse.
    if "\\" in raw or " " in raw or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw):
        return False, None, None
    parts = urlsplit(raw)
    if parts.scheme.lower() not in ("http", "https"):
        return False, None, None
    try:
        parts.port
    except ValueError:
        # ``http://1.2.3.4:x.example:80/``: urlsplit ends the host at the first colon,
        # ``http.client`` at the last, and a browser refuses the URL.
        return False, None, None
    host = parts.hostname or ""
    if "%" in host and ":" not in host:  # bracketed IPv6 keeps its own path
        decoded = _percent_decoded_host(host)
        if decoded is None:
            return False, None, None
        host = decoded
    host = host.lower()
    # A browser drops one trailing dot and reads a host with more as a name, so a
    # literal spelled that way goes to ``host_vet`` as that name.
    dotted_name = host if host.endswith("..") else None
    host = host.rstrip(".")
    if not host or host in _LOOPBACK_HOST_NAMES or host.endswith(".localhost"):
        return False, None, None
    # Reject non-ASCII hosts: a fullwidth-digit / IDN form the browser may
    # normalize toward a private IP would otherwise slip through the DNS branch
    # below. Legitimate IDN sites are reached by their ASCII punycode (xn--...).
    if any(ord(ch) > 0x7F for ch in host):
        return False, None, None
    try:
        addr: Any = ipaddress.ip_address(_literal_text(host))
    except ValueError:
        return True, host, None  # a DNS name: the gateway resolves it
    candidates = [addr]
    for embedding in ("ipv4_mapped", "sixtofour"):
        embedded = getattr(addr, embedding, None)
        if embedded is not None:
            candidates.append(embedded)
    if addr in _NAT64 or addr in _V4_COMPAT:
        candidates.append(ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF))
    public = all(c.is_global and c not in _METADATA for c in candidates)
    if dotted_name is not None:
        return public, dotted_name if public else None, None
    return public, None, addr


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
        host = str(ipaddress.ip_address(_literal_text(host)))
    except ValueError:
        pass  # a DNS name, compared as folded above
    if scheme not in ("http", "https") or not host:
        return ""
    if ":" in host:
        host = f"[{host}]"
    if port is None or port == (443 if scheme == "https" else 80):
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


class NeverLocal(str):
    """One of the gateway's own origins that no listed local preview may stand for.

    :func:`url_allowed` judges a listed loopback spelling by the gateway port alone,
    so another own origin on loopback, a dev server, opens when the operator lists
    it. An origin of this type is refused there too: when its host is loopback or
    the unspecified address, in any spelling the gate reads as one of the two
    (:func:`_is_loopback_host`), its port is refused under every listed loopback
    spelling, as the gateway's own port is.
    """

    __slots__ = ()


def _is_loopback_host(host: str) -> bool:
    """Whether *host*, as ``urlsplit`` gives it, is this machine's loopback.

    The spellings :func:`target_is_public` refuses as loopback: a loopback name, a
    ``*.localhost`` name, and a loopback address in any encoding a browser folds,
    with the IPv4 address an IPv6 literal embeds; trailing dots are dropped. The
    unspecified address (``0.0.0.0``, ``::``) counts too: a connection to it
    reaches this machine.
    """
    if "%" in host and ":" not in host:
        host = _percent_decoded_host(host) or ""
    host = host.lower().rstrip(".")
    if host in _LOOPBACK_HOST_NAMES or host.endswith(".localhost"):
        return True
    try:
        addr: Any = ipaddress.ip_address(_literal_text(host))
    except ValueError:
        return False
    candidates = [addr]
    for embedding in ("ipv4_mapped", "sixtofour"):
        embedded = getattr(addr, embedding, None)
        if embedded is not None:
            candidates.append(embedded)
    if addr in _NAT64 or addr in _V4_COMPAT:
        candidates.append(ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF))
    return any(c.is_loopback or c.is_unspecified for c in candidates)


def _held_loopback_ports(own_origins: Iterable[str]) -> set[int]:
    """The ports of the :class:`NeverLocal` origins among *own_origins* on loopback."""
    ports: set[int] = set()
    for own in own_origins:
        listed = _origin_as_listed(own) if isinstance(own, NeverLocal) else None
        if listed is not None and _is_loopback_host(listed[0].strip("[]")):
            ports.add(listed[1])
    return ports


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
    knows them. A :class:`NeverLocal` one is refused under a listed loopback
    spelling as well.
    """
    if not isinstance(url, str):
        return False
    own = tuple(own_origins)
    if target_is_allowed_local(url, allowed_local, gateway_port):
        if (urlsplit(url.strip()).hostname or "").lower() in _LISTED_LOOPBACK_HOSTS:
            # A loopback spelling: judged by the gateway port above, and by the port
            # of each loopback origin no preview may stand for.
            listed = _origin_as_listed(url)
            return listed is not None and listed[1] not in _held_loopback_ports(own)
    elif not target_is_public(url):
        return False
    origin = _browser_origin(url)
    return all(_browser_origin(entry) != origin for entry in own)


__all__ = [
    "NeverLocal",
    "literal_address",
    "public_dns_name",
    "target_is_allowed_local",
    "target_is_public",
    "url_allowed",
]
