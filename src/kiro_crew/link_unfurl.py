"""Pure, network-free logic behind the link-preview (unfurl) endpoint.

Two responsibilities, both deliberately kept out of the aiohttp handler so they
are unit-testable without a socket:

1. :func:`vet_unfurl_url` — the SSRF vet. It is the *only* place that decides a
   URL may be fetched, and it returns the resolved IP so the caller connects to
   that exact address. Resolving inside the vet and handing the address back is
   what closes the DNS-rebind window: if the caller re-resolved the hostname at
   connect time, an attacker-controlled DNS server could answer the vet with a
   public address and the connect with 127.0.0.1, and the vet would have proved
   nothing.
2. :class:`PinnedResolver` and :func:`pinned_connector` — the other half of
   that close. The resolver answers with the addresses the vet already approved
   — all of them, so a multi-homed host keeps its fallbacks — and nothing else,
   so the socket cannot be opened anywhere the vet did not check. The factory is
   the one place that spells out the connector it has to be installed on. They live
   here, beside the vet whose result they serve, because every caller that
   fetches a vetted URL needs them: the link-preview handler, WeCom media, and
   any channel added later.
3. HTML/icon extraction — parsing an untrusted document into the handful of
   short, capped strings the client renders.

Nothing here opens a connection. The single OS call is ``getaddrinfo`` in the
vet, which is injectable (``resolve=``) precisely so tests never touch DNS —
:class:`PinnedResolver` answers from a value it was handed and performs no lookup
of its own.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import socket
from base64 import b64encode
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import TYPE_CHECKING, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urljoin, urlsplit, urlunsplit

import aiohttp.abc
import yarl

if TYPE_CHECKING:  # `ResolveResult` only exists from aiohttp 3.10; see resolve() below.
    from aiohttp.abc import ResolveResult

from kiro_crew.browser_harness.url_gate import _NAT64  # RFC 6052 well-known prefix
from kiro_crew.security import _IMDS_IPV6, canonicalize_ip

logger = logging.getLogger(__name__)

# --- limits (contract § 1) --------------------------------------------------

#: Total wall-clock budget for one upstream fetch.
FETCH_TIMEOUT_SECONDS = 5.0
#: Redirect hops followed; every hop is re-vetted, so this bounds the vet cost
#: as well as the fetch cost.
MAX_REDIRECTS = 3
#: Hard cap on an HTML body. Applied as a read cap, never by trusting
#: ``Content-Length``. A page above this is TRUNCATED to the cap, not dropped:
#: ``<head>`` — the only part a preview reads — is at the top, so the prefix is
#: everything. See ``link_meta._read_capped``.
MAX_BODY_BYTES = 256 * 1024
#: Hard cap on a favicon. An icon above this is DROPPED, not truncated: a
#: truncated image is a broken image, and the card reads fine without one.
MAX_ICON_BYTES = 32 * 1024

TITLE_MAX_CHARS = 200
DESCRIPTION_MAX_CHARS = 300
#: Not in the contract, which leaves ``site_name`` uncapped. Bounded anyway:
#: every other field is, and an unbounded attacker-controlled string has no
#: business reaching the client.
SITE_NAME_MAX_CHARS = 200

ALLOWED_SCHEMES = frozenset({"http", "https"})
#: ``None`` covers a URL with no explicit port (the scheme default).
ALLOWED_PORTS = frozenset({80, 443})
#: Suffixes that never name a public host: Tor hidden services and mDNS names.
#: Both would otherwise sail past the IP checks — ``.local`` resolves through a
#: side channel and ``.onion`` does not resolve at all.
BLOCKED_HOST_SUFFIXES = (".onion", ".local")

HTML_CONTENT_TYPES = frozenset({"text/html", "application/xhtml+xml"})
#: ``image/svg+xml`` is deliberately absent: SVG is active content (script,
#: foreignObject, external refs) and this byte string lands in an ``<img src>``
#: as a ``data:`` URI. Raster only.
ICON_CONTENT_TYPES = frozenset(
    {
        "image/png",
        "image/jpeg",
        "image/gif",
        "image/webp",
        "image/x-icon",
        "image/vnd.microsoft.icon",
    }
)

_WHITESPACE_RUN = re.compile(r"\s+")
_META_CHARSET = re.compile(rb"""charset\s*=\s*["']?\s*([\w.:+-]{1,40})""", re.IGNORECASE)
_COLOR_SCHEME_MEDIA = re.compile(r"prefers-color-scheme\s*:\s*(dark|light)", re.IGNORECASE)
_MEDIA_NEGATION = re.compile(r"\bnot\b", re.IGNORECASE)
#: Tags that may appear before the body starts. After any non-document tag in
#: this set starts an omitted head, another start tag begins the body.
_HEAD_CONTENT_TAGS = frozenset(
    {
        "html",
        "head",
        "base",
        "basefont",
        "bgsound",
        "link",
        "meta",
        "noframes",
        "noscript",
        "script",
        "style",
        "template",
        "title",
    }
)
#: Elements whose children never end the head: a browser reads ``<noframes>``
#: and ``<noscript>`` in the head as raw text, and ``<template>`` content is inert.
_HEAD_RAW_CONTAINERS = frozenset({"noframes", "noscript", "template"})
#: Title shapes an auth wall serves in place of the page a link names. Every
#: alternative is anchored at BOTH ends: the leading gate phrase must be
#: followed by the end of the title, an explicit separator, or a gate
#: continuation ("to …", "with your …") — a bare prefix match would also blank
#: real titles that merely start with the phrase ("Login security best
#: practices", "Sign in with Apple: a guide"). English-only on purpose: each
#: added language multiplies the false-positive surface, and a missed gate
#: degrades to today's behavior.
_LOGIN_PAGE_TITLE = re.compile(
    r"""(?x)
      ^\s* (?:please\s+)? (?:sign|log) [\s-]? (?:in|on)
          \s* (?: $ | [|\-–—·:•] | to\b | with\s+your\b )   # "Sign In", "Sign in to X | Slack"
    | [|\-–—·:•] \s* (?:sign|log) [\s-]? in \s*$            # "Acme Corp - Sign In"
    | ^\s* single\s+sign [\s-]? on \s* (?: $ | [|\-–—·:•] ) # "Single Sign-On", "Single Sign-On | X"
    | ^\s* authentication\s+required \s*$
    """,
    re.IGNORECASE,
)


class UnfurlRejected(Exception):
    """A URL must not be fetched. ``code`` is the wire code the client sees.

    Two codes, both surfaced as 400 by the handler:

    * ``invalid_url`` — the input is not an absolute http(s) URL at all
      (unparseable, wrong scheme, no host). A client bug or a user typo.
    * ``blocked_url`` — a well-formed URL that failed the SSRF vet. A
      *refusal*, not a malformed input.

    The split is only informational (both are 400 and the frontend renders a
    plain anchor either way), but conflating them would make an SSRF refusal
    indistinguishable from a typo in the logs.
    """

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class UnfurlUnresolved(UnfurlRejected):
    """Every other check passed, and this computer cannot look the host up.

    A refusal like any other ``blocked_url``. Its own type is for the one caller that has
    another way there: a configured HTTP proxy looks the name up itself
    (:func:`kiro_crew.mcp_remote_route.route_remote_url`).
    """

    def __init__(self) -> None:
        super().__init__("blocked_url")


@dataclass(frozen=True)
class VettedUrl:
    """A URL that passed the vet, plus the address the caller must connect to."""

    url: str
    """Normalized absolute URL (fragment stripped)."""
    scheme: str
    host: str
    """Hostname as written, lowercased, trailing dot stripped. Used for TLS SNI
    and the ``Host`` header — never for a second resolution."""
    wire_host: str
    """The host the HTTP client hands its resolver (``yarl.URL.raw_host``: IDNA
    encoded, trailing dot settled). Pin the resolver on THIS, not on ``host`` —
    they differ for every internationalized domain."""
    port: int
    """Effective port (the scheme default when the URL omitted one)."""
    ip: str
    """First vetted address. Kept for callers that dial one address; prefer
    ``addresses``, which is what a pinned connector must serve."""
    addresses: Tuple[str, ...]
    """EVERY address the vet resolved and approved, in the resolver's own order
    (deduplicated). A pin built from ``ip`` alone silently drops the fallbacks a
    multi-homed host relies on: an HTTP client tries the resolved addresses in
    turn, so a CDN whose first node is down still succeeds — unless the resolver
    hands it one address, and then that node being down is a failed download.
    Every entry passed the same internal-address check, so serving all of them
    costs the vet nothing. One entry for an IP literal."""
    domain: str
    """Display host: lowercased, leading ``www.`` stripped."""


@dataclass(frozen=True)
class ExtractedMeta:
    """The capped strings pulled out of one HTML document."""

    title: str
    description: str
    site_name: str
    icon_candidates: Tuple[str, ...]
    """Absolute icon URLs for a light or unknown surface, best first,
    ``/favicon.ico`` last. Excludes icons the document scopes to a dark colour
    scheme — one of those on a light surface is the same invisible-glyph bug as
    using a light icon on a dark one."""
    dark_icon_candidates: Tuple[str, ...] = ()
    """Absolute icon URLs the document declares for
    ``(prefers-color-scheme: dark)``, best first. Empty for the great majority of
    sites, which ship one icon; no ``/favicon.ico`` fallback is appended, because
    a site's generic favicon is not a dark variant of anything."""
    title_complete: bool = False
    """Whether :attr:`title` is a whole, non-empty title rather than a fragment.

    True when a non-empty title exists AND either an ``og:title`` supplied it (a
    meta attribute parses atomically or not at all) or the ``<title>`` element
    that produced it closed. False for no title, an empty one, and a title whose
    element was left open — "nothing" and "half a word" are both incomplete. Only
    a caller holding a TRUNCATED document needs this; for a document read in full
    a short title is simply what the page served.
    """


#: Cloud metadata / platform addresses that are NOT link-local (or, for the
#: Azure wire server, report ``is_global=True`` in Python's :mod:`ipaddress`).
#: Refused in both the default rule and ``allow_private``.
_CLOUD_METADATA_IPV4 = frozenset(
    (
        ipaddress.IPv4Address("168.63.129.16"),  # Azure wire server
        ipaddress.IPv4Address("192.0.0.192"),  # OCI metadata
    )
)
_CLOUD_METADATA_IPV6 = frozenset(
    (
        # Named from the always-on IMDS shell floor's own constant, so the two cannot drift.
        ipaddress.IPv6Address(_IMDS_IPV6),  # AWS EC2 IMDSv6 (fd00:ec2::254)
        ipaddress.IPv6Address("fd00:ec2::23"),  # AWS EKS Pod Identity IPv6
    )
)
#: Compared by ``.packed`` bytes so a scoped spelling (``fd00:ec2::23%0``)
#: matches like the bare form; ``==`` treats a scope id as a different address.
_CLOUD_METADATA_IPV6_PACKED = frozenset(addr.packed for addr in _CLOUD_METADATA_IPV6)


def _is_cloud_metadata(
    ip: "ipaddress.IPv4Address | ipaddress.IPv6Address",
) -> bool:
    """Whether *ip* is a known non-link-local cloud metadata or wire-server address."""
    if ip.version == 4:
        return ip in _CLOUD_METADATA_IPV4
    return ip.packed in _CLOUD_METADATA_IPV6_PACKED


def _is_not_public(
    ip: "ipaddress.IPv4Address | ipaddress.IPv6Address",
) -> bool:
    """Whether *ip* is anything other than a globally reachable unicast address.

    Allowlist AND denylist, deliberately both. ``is_global`` is the allowlist half
    and is the only formulation that closes a whole class rather than one instance
    — enumerating non-public categories already leaked ``100.64.0.0/10`` (RFC 6598
    shared space, what a Tailscale tailnet and most CGNAT hand out), which CPython
    special-cases in ``is_global`` but not in ``is_private``.

    ``is_global`` alone is NOT sufficient either, because CPython's IPv6
    ``is_global`` is just ``not is_private`` and its private table omits ranges
    that are plainly not routable: ``ff00::/8`` multicast and the deprecated
    ``fec0::/10`` site-local both report ``is_global=True``. So every category flag
    ``ipaddress`` exposes is also rejected. Neither half is redundant: the
    allowlist catches what the flags forgot, the flags catch what ``is_global``
    forgot, and ``test_vet_rejects_every_special_purpose_range`` pins the union
    against a table of IANA special-purpose prefixes so the next gap is found by
    the suite instead of by a reviewer.
    """
    return (
        not ip.is_global
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_link_local
        or ip.is_loopback
        or ip.is_unspecified
        # IPv6-only; absent on IPv4Address.
        or getattr(ip, "is_site_local", False)
        # Azure wire server (168.63.129.16) reports is_global=True in ipaddress.
        or _is_cloud_metadata(ip)
    )


def _literal_is_not_public(
    ip: "ipaddress.IPv4Address | ipaddress.IPv6Address",
) -> bool:
    """Whether an already-PARSED literal is non-public, tunnel encodings unwrapped.

    Split out so a caller holding a resolution result reaches the same decision
    through :func:`address_is_not_public` instead of enumerating category flags
    again. The two encodings handled here are about how an address was WRITTEN,
    which is why they do not belong in :func:`_is_not_public`, and both are
    bypasses if skipped:

    * IPv4-mapped IPv6 is unwrapped explicitly. ``IPv6Address("::ffff:127.0.0.1")``
      reports ``is_loopback == False``, and its ``is_private`` only consults the
      mapped address on Python 3.13+ — so on every supported version below that,
      the mapped form is a clean bypass unless unwrapped by hand.
    * 6to4 is checked on BOTH readings, not unwrapped. ``2002:0a00:0001::1`` is a
      routable v6 address AND names the v4 tunnel endpoint ``10.0.0.1``, so each
      has to pass: ``2002::/16`` entered CPython's IPv6 private table only with
      gh-113171 (3.10.14, 3.11.9, 3.12.4), so on an older patch release of a
      version this project supports the v6 form reports ``is_global`` while the
      packet goes inward — and substituting the payload instead would let
      ``2002:8000::`` through, whose payload ``128.0.0.0`` is public.
    """
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    # 6to4 is an ADDITIONAL refusal rather than a substitution — see the docstring
    # for why the two encodings are not symmetric.
    sixtofour = getattr(ip, "sixtofour", None)
    if sixtofour is not None and _is_not_public(sixtofour):
        return True
    return _is_not_public(ip)


def address_is_not_public(address: str) -> bool:
    """Whether *address*, an IP literal from a resolution result, is non-public.

    The entry point for a caller that has ALREADY resolved a host and holds the
    answers — the Teams attachment fetch and the WeCom media fetch — so the
    address rules have one owner rather than a category-flag list re-enumerated
    per channel. Each such list written independently has missed the same two
    ranges: ``100.64.0.0/10`` (RFC 6598 shared space, what a tailnet and most
    CGNAT hand out) is not in CPython's ``is_private`` table and only
    ``is_global`` rejects it, and ``fec0::/10`` reports ``is_global=True`` so an
    ``is_private``-only check approves it. :func:`_is_not_public` documents why
    both halves are required.

    Fails CLOSED: a value that does not parse as an IP literal returns ``True``.
    That is the opposite of :func:`_reject_if_internal_ip`'s default, and
    deliberately so — for the URL vet a non-literal is a hostname still to be
    resolved, while here it is a resolution result about to reach a socket, and an
    address this function cannot read is one it cannot approve.
    """
    try:
        ip = ipaddress.ip_address(canonicalize_ip(address))
    except ValueError:
        return True
    return _literal_is_not_public(ip)


def _reject_if_internal_ip(candidate: str) -> None:
    """Raise ``blocked_url`` if *candidate* parses as a non-public IP.

    Returns silently when *candidate* is not an IP literal at all — the caller
    then treats it as a hostname to resolve. :func:`address_is_not_public` is the
    sibling for values that are already known to be addresses; it fails closed on
    an unparseable one instead of passing it through as a name.

    ``canonicalize_ip`` folds the alternate IPv4 encodings the OS resolver accepts
    but :mod:`ipaddress` rejects (``0x7f000001``, ``0177.0.0.1``, ``2130706433``,
    ``127.1``). Without it those fall through to the hostname branch and reach the
    metadata endpoint. The ipv4-mapped and 6to4 unwrapping lives in
    :func:`_literal_is_not_public`.
    """
    try:
        ip = ipaddress.ip_address(canonicalize_ip(candidate))
    except ValueError:
        return  # a hostname, not a literal
    if _literal_is_not_public(ip):
        raise UnfurlRejected("blocked_url")


def _literal_is_metadata(
    ip: "ipaddress.IPv4Address | ipaddress.IPv6Address",
) -> bool:
    """Whether a parsed literal is link-local or a cloud metadata / wire-server address.

    The rule :func:`vet_unfurl_url` applies under ``allow_private``. Tunnel
    encodings are unwrapped as :func:`_literal_is_not_public` unwraps them, so an
    IPv4-mapped or 6to4 spelling of a link-local or metadata address is refused
    too. So is its NAT64 spelling (``64:ff9b::a9fe:a9fe``): a DNS64/NAT64 host
    translates it to the IPv4 address in its low 32 bits. The default rule needs
    no NAT64 step, because ``64:ff9b::/96`` is not ``is_global`` and is refused
    whole.
    """
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    sixtofour = getattr(ip, "sixtofour", None)
    if sixtofour is not None and (sixtofour.is_link_local or _is_cloud_metadata(sixtofour)):
        return True
    if ip.version == 6 and ip in _NAT64:
        v4 = ipaddress.IPv4Address(ip.packed[-4:])
        if v4.is_link_local or _is_cloud_metadata(v4):
            return True
    return ip.is_link_local or _is_cloud_metadata(ip)


def _reject_if_metadata_ip(candidate: str) -> None:
    """Raise ``blocked_url`` if *candidate* parses as a link-local or metadata IP.

    The ``allow_private`` counterpart of :func:`_reject_if_internal_ip`: same
    canonicalization, and a non-literal is a hostname still to be resolved.
    """
    try:
        ip = ipaddress.ip_address(canonicalize_ip(candidate))
    except ValueError:
        return  # a hostname, not a literal
    if _literal_is_metadata(ip):
        raise UnfurlRejected("blocked_url")


def _default_resolve(host: str, port: int) -> List[str]:
    """Resolve *host* to every address the OS would connect to."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


def vet_unfurl_url(
    url: str,
    *,
    resolve: Optional[Callable[[str, int], Sequence[str]]] = None,
    allow_any_port: bool = False,
    allow_private: bool = False,
) -> VettedUrl:
    """Vet *url* for fetching and return the address to connect to.

    Raises :class:`UnfurlRejected`. Checks run in the contract's order so the
    cheapest rejections happen before the one that costs a DNS round trip.

    Blocking: performs one ``getaddrinfo``. Call it from a worker thread.

    *allow_any_port* lifts the ``{80, 443}`` port allowlist for THIS call only.
    The ADDRESS rules are untouched, so the SSRF protection does not live in the
    port check. It exists for a caller that legitimately reaches a host on a
    non-web port: the remote MCP server probe, which commonly runs on ``:8443`` /
    ``:8000`` / ``:3000``, where the port allowlist (a link-preview concern) is a
    false positive rather than a safety control.

    *allow_private* narrows the address rule, for THIS call only, to
    link-local addresses and the cloud metadata endpoint
    (:func:`_literal_is_metadata`): a loopback, private-network or ``.local``
    host passes. Everything else holds -- one resolution, every address checked,
    the same canonical and tunnel encodings, and the approved addresses returned
    for the pin. It exists for the remote MCP probe, whose targets the operator
    configures: a local or LAN server (an app backend on ``127.0.0.1``, a dev
    server on ``10.x``) is a normal setup that kiro-cli itself connects to.
    """
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        raise UnfurlRejected("invalid_url") from None

    # 1. scheme
    scheme = parts.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise UnfurlRejected("invalid_url")

    # 2. host — absent means this is not an absolute URL; an internal IP literal
    #    means it is a refusal. Different codes, hence the split.
    host = (parts.hostname or "").strip().rstrip(".").lower()
    if not host:
        raise UnfurlRejected("invalid_url")
    # Userinfo is refused rather than stripped. aiohttp promotes URL userinfo into
    # an `Authorization: Basic` header unconditionally, so a model-emitted
    # `https://<key>:<secret>@host/` would ship the embedded secret to a
    # model-chosen host — and the same userinfo would then be written unredacted
    # to the gateway log by the debug/warning lines that echo the cache key.
    # Refusing is safe: the frontend's `safeHttpUrl` already declines this shape,
    # so no legitimate caller reaches here with credentials in the URL.
    if parts.username or parts.password:
        raise UnfurlRejected("invalid_url")
    reject_address = _reject_if_metadata_ip if allow_private else _reject_if_internal_ip
    reject_address(host)

    # 4. port — before DNS: a rejected port makes the resolution wasted work.
    #    ``parts.port`` raises on a non-numeric or out-of-range port.
    try:
        explicit_port = parts.port
    except ValueError:
        raise UnfurlRejected("invalid_url") from None
    if explicit_port is not None and not allow_any_port and explicit_port not in ALLOWED_PORTS:
        raise UnfurlRejected("blocked_url")
    if explicit_port is not None:
        port = explicit_port
    else:
        # ALLOWED_SCHEMES is http/https only, so these two defaults cover it.
        port = 443 if scheme == "https" else 80

    # 5. suffixes that cannot name a public host. Under ``allow_private`` a
    #    ``.local`` (mDNS) name is a LAN host like any other: it is resolved and
    #    every address it answers with is checked below.
    for suffix in () if allow_private else BLOCKED_HOST_SUFFIXES:
        if host.endswith(suffix):
            raise UnfurlRejected("blocked_url")

    # 3. DNS, exactly once. EVERY returned address is checked, not just the one
    #    we keep: a host that answers with both a public and a private address
    #    is a rebind attempt whichever one we happen to pick first.
    literal = canonicalize_ip(host)
    try:
        ipaddress.ip_address(literal)
    except ValueError:
        resolver = resolve or _default_resolve
        try:
            addresses: Sequence[str] = resolver(host, port)
        except (OSError, UnicodeError) as exc:
            # NXDOMAIN, no route, resolver timeout. Fail CLOSED: an unresolvable
            # host is one whose addresses we could not check, and the vet's
            # contract is "safe to connect to", not "probably fine".
            #
            # `UnicodeError` is listed because it is NOT an `OSError` -- it is a
            # `ValueError`. `getaddrinfo` raises it for a host carrying a lone
            # surrogate (`https://\ud800.example/`), which arrives intact from a
            # JSON string, so an `OSError`-only catch let it escape the vet
            # entirely and surface as a 500. A host the resolver cannot encode is
            # a host whose addresses were never checked: the same answer as
            # NXDOMAIN, for the same reason.
            if isinstance(exc, OSError):
                raise UnfurlUnresolved() from None
            raise UnfurlRejected("blocked_url") from None
        if not addresses:
            raise UnfurlUnresolved()
        for address in addresses:
            reject_address(address)
    else:
        # An IP literal needs no resolution, but the CANONICAL form is what the
        # caller must dial — `host` may still be an alternate encoding
        # (`0x1a2b3c4d`) that no socket API accepts.
        addresses = [literal]

    normalized = urlunsplit((scheme, parts.netloc, parts.path or "/", parts.query, ""))
    # yarl raises `UnicodeError` (a `ValueError`, not an `OSError`) encoding a host
    # that carries a lone surrogate — reachable because a JSON string can hold one,
    # so it arrives intact from a request body or a config value. Refused rather
    # than propagated: a URL whose wire form cannot be derived is one this function
    # cannot promise anything about, which is the same fail-closed answer the
    # resolver branch gives. Derived here, before the result is built, so the
    # failure has one exit instead of a half-constructed `VettedUrl`.
    try:
        wire_host = yarl.URL(normalized).raw_host or host
    except (ValueError, UnicodeError):
        raise UnfurlRejected("invalid_url") from None
    return VettedUrl(
        url=normalized,
        scheme=scheme,
        host=host,
        # The form the HTTP client will hand its resolver, which is NOT `host`:
        # aiohttp asks with `yarl.URL.raw_host`, i.e. the IDNA-encoded label set
        # (`例え.jp` -> `xn--r8jz45g.jp`) with the trailing dot already settled. A
        # resolver pinned on the unicode form would never match, so every IDN
        # link would be refused by our own pin, surface as a 502, and sit in the
        # negative cache for ten minutes. Deriving it here keeps "the pinned host
        # is exactly what the client asks for" true in one provable place.
        wire_host=wire_host,
        port=port,
        ip=str(addresses[0]),
        # Deduplicated, order preserved: `getaddrinfo` can report one address
        # more than once (a host answering on several socket protocols), and a
        # repeat would make the client dial the same dead node twice before
        # trying the next one.
        addresses=tuple(dict.fromkeys(str(address) for address in addresses)),
        domain=host[4:] if host.startswith("www.") else host,
    )


class PinnedResolver(aiohttp.abc.AbstractResolver):
    """Resolver that answers with the address the vet already approved.

    This is the mechanism that makes the vet meaningful. aiohttp would otherwise
    resolve the hostname itself when opening the connection — a second lookup,
    which an attacker-controlled DNS server is free to answer differently from
    the first (DNS rebinding). Pinning means the TCP connection goes to the exact
    address that was checked, while the hostname still drives SNI and the
    ``Host`` header so virtual hosting and certificate validation keep working.

    It answers with EVERY vetted address, not just the first. aiohttp dials the
    addresses a resolver returns in order and falls back to the next one when a
    connection fails, so pinning to a single address turns one dead CDN node — or
    an AAAA record on a host with no working IPv6 route — into a failed fetch that
    would have succeeded before the pin existed. Every address the vet returned
    passed the same internal-address check, so the whole set is as safe as its
    first element.

    Callers do not build it directly: :func:`pinned_connector` constructs it
    from a :class:`VettedUrl` together with the connector settings the pin needs
    to stay effective.

    ``wire_host`` rather than ``host``: aiohttp asks its resolver with
    ``yarl.URL.raw_host``, so a pin on the unicode form never matches an
    internationalized domain and the fetch is refused by our own pin.
    """

    def __init__(self, host: str, ips: "Tuple[str, ...]", port: int) -> None:
        # `Tuple[str, ...]` rather than `Sequence[str]`: a bare `str` IS a
        # `Sequence[str]`, so a sequence annotation would let one through to be
        # iterated into single characters — a connector pinned to "9", "3", "."
        # answers every lookup with nonsense. A tuple annotation is the one shape
        # a type checker rejects a bare string against.
        self._host = host
        self._ips: Tuple[str, ...] = tuple(ips)
        self._port = port
        if not self._ips:
            # Fail closed at construction: a resolver with nothing to serve would
            # answer every lookup with an empty list, which aiohttp reports as an
            # unrelated connection error far from the cause.
            raise ValueError(f"pinned resolver for {host} was given no addresses")

    async def resolve(
        self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_INET
    ) -> "List[ResolveResult]":
        if host != self._host:
            # Cannot happen on the current call paths (one session per vetted
            # URL), but a future caller reusing the session for a second host
            # would silently get the first host's address. Refuse instead.
            raise OSError(f"resolver pinned to {self._host}, refusing {host}")
        return [
            # Built as plain dicts, and `ResolveResult` imported only under
            # TYPE_CHECKING: that name landed in aiohttp 3.10, while setup.cfg
            # allows `aiohttp>=3.9`, so importing it at runtime would make this
            # module — and therefore the whole gateway — fail to import on an
            # allowed install. 3.9 annotates `AbstractResolver.resolve` as
            # `List[Dict[str, Any]]` and every version since reads the same six
            # keys, so one dict satisfies both while the quoted annotation still
            # gives the type checker the real TypedDict.
            {
                "hostname": self._host,
                "host": ip,
                "port": port or self._port,
                # Per address, not once for the set: a host answering on both
                # families reports each entry with its own, and announcing a v6
                # literal as AF_INET is an immediate connection failure.
                "family": socket.AF_INET6 if ":" in ip else socket.AF_INET,
                "proto": 0,
                "flags": 0,
            }
            for ip in self._ips
        ]

    async def close(self) -> None:
        return None


def pinned_connector(vetted: VettedUrl, *, limit: int = 1) -> aiohttp.TCPConnector:
    """A connector that can only reach the address *vetted* approved.

    One function rather than the recipe at each call site: the two settings below
    are what make the pin hold, they are not obvious from reading them, and a
    caller that copies the resolver but drops ``family`` re-opens the very window
    the pin closes. Every caller of the vet that opens its own session gets the
    connector from here.

    Install it on a session used for that ONE URL, and let the session own it —
    :class:`aiohttp.ClientSession` closes the connector it is handed. *limit* is
    how many connections that one URL may have open at once.
    """
    return aiohttp.TCPConnector(
        # The whole vetted set, so a multi-homed host keeps the fallbacks it had
        # before the pin.
        resolver=PinnedResolver(vetted.wire_host, vetted.addresses, vetted.port),
        # One URL only: nothing else may ride this pinned pool, however many
        # connections it has.
        limit=limit,
        # The pinned resolver already returns a literal with its family, so
        # aiohttp must not narrow or re-derive it: constraining the family here
        # would either drop a valid IPv6 target or re-open the door to a second
        # lookup.
        family=socket.AF_UNSPEC,
    )


def normalize_cache_key(url: str) -> str:
    """Cache key for *url*: the fragment is dropped, everything else is kept.

    Deliberately conservative — a query string routinely selects the content, so
    stripping or reordering it would serve one page's title for another's URL.
    """
    parts = urlsplit(url.strip())
    return urlunsplit((parts.scheme.lower(), parts.netloc, parts.path, parts.query, ""))


def clean_text(value: str, cap: int) -> str:
    """Normalize already-decoded HTMLParser text and hard-cap its length."""
    collapsed = _WHITESPACE_RUN.sub(" ", value).strip()
    return collapsed[:cap]


def base_content_type(header: str) -> str:
    """Return the bare type from a ``Content-Type`` header, lowercased."""
    return header.split(";", 1)[0].strip().lower()


def decode_html(body: bytes, content_type: str) -> str:
    """Decode *body* to text, best-effort and never raising.

    Charset precedence: the ``Content-Type`` header, then a ``<meta charset>``
    in the first 4 KB, then UTF-8. ``errors="replace"`` throughout — a
    mis-declared encoding must degrade to a slightly mangled title, not a 502,
    because the encoding is attacker-controlled and this is a decoration.
    """
    candidates: List[str] = []
    if "charset=" in content_type.lower():
        candidates.append(content_type.lower().split("charset=", 1)[1].strip().strip("\"'; "))
    sniffed = _META_CHARSET.search(body[:4096])
    if sniffed is not None:
        candidates.append(sniffed.group(1).decode("ascii", "ignore"))
    candidates.append("utf-8")
    for charset in candidates:
        if not charset:
            continue
        try:
            return body.decode(charset, errors="replace")
        except (LookupError, ValueError):
            continue
    return body.decode("utf-8", errors="replace")


def icon_color_scheme(media: str) -> str:
    """``"dark"`` / ``"light"`` when *media* scopes an icon to one colour scheme.

    Returns ``""`` for no media attribute, a media query that says nothing about
    the colour scheme, and — deliberately — any query carrying ``not``. A
    negation inverts the match (``not all and (prefers-color-scheme: dark)``
    applies to LIGHT clients), and this is a single regex, not a media-query
    engine: guessing at a negation would put an icon in the wrong lane, which is
    exactly the failure being fixed. Treating it as unscoped keeps such an icon
    in the default lane, where it stays usable as the ordinary icon.
    """
    if not media or _MEDIA_NEGATION.search(media):
        return ""
    found = _COLOR_SCHEME_MEDIA.search(media)
    return found.group(1).lower() if found else ""


class _HeadParser(HTMLParser):
    """Collect the meta/title/icon tags from an untrusted document.

    Stops collecting at ``</head>``, the first ``<body>``, or the first
    body-content tag after an omitted head has started. Leading body-like
    markup is ignored until a later explicit ``<head>``, ``<!doctype>``, or
    ``<html>`` boundary restarts document parsing. This preserves metadata
    after server warning output without collecting metadata from the warning
    or body. Everything of interest is declared in the head, and a
    multi-hundred-KB body should not be walked for tags that cannot appear in
    it. An explicit ``<head>`` keeps collecting past a stray tag until it
    closes, so metadata after that tag still counts.

    ``convert_charrefs`` is left at its default (True) so entity decoding
    happens once in the parser for both text and attributes. Downstream helpers
    preserve any literal entity spellings that remain after that decoding.
    """

    def __init__(self) -> None:
        super().__init__()
        self.done = False
        self.og: Dict[str, str] = {}
        self.meta_name: Dict[str, str] = {}
        self.title = ""
        #: Whether a ``</title>`` was seen, i.e. whether :attr:`title` is the WHOLE
        #: element text rather than however much of it the document supplied. It
        #: matters only for a truncated document: a cut inside ``<title>`` leaves a
        #: word-fragment here that reads like a real title, and only the parser can
        #: tell the two apart.
        self.title_closed = False
        #: Every icon link in document order, as ``(href, colour scheme, is
        #: apple-touch)``. One list rather than a list per lane because document
        #: order is the preference order WITHIN a lane, and splitting on arrival
        #: would only have to be re-merged to preserve it.
        self._icon_links: List[Tuple[str, str, bool]] = []
        self._in_title = False
        #: An explicit head tolerates stray body-content tags until ``</head>``.
        self._saw_head = False
        #: Whether a non-document head tag started an omitted head.
        self._implicit_head_started = False
        #: Leading body-like markup is skipped while seeking a later explicit head.
        self._awaiting_explicit_head = False
        #: Open ``<noframes>``/``<noscript>``/``<template>`` depth; tags inside
        #: them do not end the head.
        self._raw_depth = 0

    # -- HTMLParser hooks ---------------------------------------------------

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        if self.done:
            return
        if tag == "body":
            self.done = True
            return
        if tag == "head":
            self._saw_head = True
            self._awaiting_explicit_head = False
        elif tag == "html":
            self._awaiting_explicit_head = False
        elif self._awaiting_explicit_head:
            return
        if (
            not self._saw_head
            and tag not in _HEAD_CONTENT_TAGS
            and not self._raw_depth
            and not self._in_title
        ):
            if self._implicit_head_started:
                self.done = True
            else:
                self._awaiting_explicit_head = True
            return
        if not self._saw_head and tag not in {"html", "head"}:
            self._implicit_head_started = True
        if tag in _HEAD_RAW_CONTAINERS:
            self._raw_depth += 1
        attr = {k.lower(): (v or "") for k, v in attrs}
        if tag == "title":
            self._in_title = True
            # A NEW title element is not yet complete, whatever an earlier one did.
            # `<title>First</title><title>Frag` must not inherit the first
            # element's closure, or a cut inside the second reads as whole.
            self.title_closed = False
        elif tag == "meta":
            prop = attr.get("property", "").strip().lower()
            content = attr.get("content", "")
            if prop.startswith("og:"):
                # First wins: a duplicated og:title is either a template bug or
                # an attempt to shadow the real one.
                self.og.setdefault(prop, content)
            name = attr.get("name", "").strip().lower()
            if name:
                self.meta_name.setdefault(name, content)
        elif tag == "link":
            rels = attr.get("rel", "").lower().split()
            href = attr.get("href", "").strip()
            if not href:
                return
            is_apple = any(r.startswith("apple-touch-icon") for r in rels)
            if "icon" in rels and not is_apple:
                self._icon_links.append((href, icon_color_scheme(attr.get("media", "")), False))
            elif is_apple:
                self._icon_links.append((href, icon_color_scheme(attr.get("media", "")), True))

    def handle_decl(self, decl: str) -> None:
        if decl.lstrip().lower().startswith("doctype"):
            self._awaiting_explicit_head = False

    def handle_startendtag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag in _HEAD_RAW_CONTAINERS and self._raw_depth:
            self._raw_depth -= 1

    def handle_endtag(self, tag: str) -> None:
        if tag in _HEAD_RAW_CONTAINERS:
            self._raw_depth = max(0, self._raw_depth - 1)
        if tag == "title":
            # Only a close that matches an OPEN we saw proves the collected text is
            # whole. A stray `</title>` — before any `<title>`, or left over from
            # sloppy markup — must not mark a later, truncated title as complete.
            if self._in_title:
                self.title_closed = True
            self._in_title = False
        elif tag == "head":
            self.done = True

    def handle_data(self, data: str) -> None:
        if self._in_title and not self.done and len(self.title) < TITLE_MAX_CHARS * 4:
            self.title += data

    # -- results ------------------------------------------------------------

    def ordered_icon_hrefs(self, *, dark: bool = False) -> List[str]:
        """One lane's hrefs, ``rel=icon`` first, then ``apple-touch-icon``.

        Plain ``rel=icon`` is preferred because it is the small one; an
        apple-touch-icon is often 180px+ and more likely to trip the 32 KB cap.

        ``dark=False`` is the default lane: every icon EXCEPT the ones the
        document scopes to a dark colour scheme. ``dark=True`` is only those.
        A light-scoped icon therefore sits in the default lane, which is correct
        — the default lane is what a light or unmeasurable surface uses.
        """
        keep = (lambda s: s == "dark") if dark else (lambda s: s != "dark")
        return [h for h, s, apple in self._icon_links if not apple and keep(s)] + [
            h for h, s, apple in self._icon_links if apple and keep(s)
        ]


def is_login_page_title(title: str) -> bool:
    """Whether *title* names an auth gate rather than the page the URL names.

    An unauthenticated fetch of an auth-gated link is answered with the site's
    sign-in page — a 200, so it parses like any other document — and its title
    ("Sign in to Amazon | Slack") describes the gate, not the linked content.
    Rendering it verbatim mislabels the chip; the caller blanks the text fields
    instead so the client falls back to the domain.

    The pattern is deliberately conservative (see :data:`_LOGIN_PAGE_TITLE`).
    The asymmetry justifies the remaining false positives: matching a real
    article title costs a domain-labelled chip that is still true, while missing
    a gate title shows a claim about the page that is false.
    """
    return bool(_LOGIN_PAGE_TITLE.search(title))


def extract_meta(html: str, *, base_url: str) -> ExtractedMeta:
    """Pull title/description/site_name/icon candidates out of *html*.

    Never raises: a malformed document yields empty strings. ``HTMLParser`` is
    lenient by design, but a ``strict``-era ``AssertionError`` on pathological
    markup is still possible, so the walk is guarded — a broken page must not
    turn one chip into a 502.
    """
    parser = _HeadParser()
    try:
        parser.feed(html)
    except Exception:  # noqa: BLE001 — untrusted input; any parse fault degrades
        logger.debug("link unfurl: HTML parse failed for %s", base_url[:120], exc_info=True)
    finally:
        try:
            parser.close()
        except Exception:  # noqa: BLE001
            pass

    # A whitespace-only og value counts as absent, so the fallback still applies.
    og_title = parser.og.get("og:title", "").strip()
    title = clean_text(og_title or parser.title, TITLE_MAX_CHARS)
    description = clean_text(
        parser.og.get("og:description", "").strip() or parser.meta_name.get("description", ""),
        DESCRIPTION_MAX_CHARS,
    )
    site_name = clean_text(parser.og.get("og:site_name", ""), SITE_NAME_MAX_CHARS)

    candidates: List[str] = []
    for href in parser.ordered_icon_hrefs():
        absolute = _absolutize(href, base_url)
        if absolute and absolute not in candidates:
            candidates.append(absolute)
    fallback = _absolutize("/favicon.ico", base_url)
    if fallback and fallback not in candidates:
        candidates.append(fallback)

    dark_candidates: List[str] = []
    for href in parser.ordered_icon_hrefs(dark=True):
        absolute = _absolutize(href, base_url)
        # An href listed in both lanes is not a dark VARIANT of anything, so it
        # would only buy a second fetch of bytes the default lane already has.
        if absolute and absolute not in dark_candidates and absolute not in candidates:
            dark_candidates.append(absolute)

    return ExtractedMeta(
        title=title,
        description=description,
        site_name=site_name,
        icon_candidates=tuple(candidates),
        dark_icon_candidates=tuple(dark_candidates),
        # "Complete" requires a title to exist AND to be whole. An `og:title` is
        # whole by construction (an attribute parses atomically or not at all);
        # otherwise the `<title>` element must have closed. The `bool(title)` term
        # is what keeps an empty-but-closed `<title></title>` from reading as a
        # complete title on a truncated document.
        title_complete=bool(title) and (bool(og_title) or parser.title_closed),
    )


def _absolutize(href: str, base_url: str) -> str:
    """Resolve *href* against *base_url*, keeping only http(s) results.

    A ``data:`` icon href is dropped rather than passed through: it would skip
    the content-type allowlist and the size cap entirely, which is exactly the
    ``data:image/svg+xml`` hole the allowlist exists to close.
    """
    try:
        resolved = urljoin(base_url, href.strip())
    except ValueError:
        return ""
    return resolved if urlsplit(resolved).scheme in ALLOWED_SCHEMES else ""


def build_icon_data_uri(content_type: str, body: bytes) -> str:
    """Inline *body* as a ``data:`` URI, or return ``""`` to drop the icon.

    Inlining (rather than handing back the remote URL) is what keeps this
    endpoint from becoming an open fetch proxy: a second ``?url=``-driven asset
    route would let any page turn the gateway into a request laundry, and an
    ``<img src>`` on an attacker host is a tracking beacon.

    Dropped when the type is not in the raster allowlist (notably
    ``image/svg+xml``), the body is empty, or it exceeds
    :data:`MAX_ICON_BYTES` — oversized is DROPPED, never truncated, because
    half an image is a broken image.
    """
    kind = base_content_type(content_type)
    if kind not in ICON_CONTENT_TYPES:
        return ""
    if not body or len(body) > MAX_ICON_BYTES:
        return ""
    return f"data:{kind};base64," + b64encode(body).decode("ascii")
