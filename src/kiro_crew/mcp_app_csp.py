"""The origins an MCP App may reach, checked, and the frame policy built from them.

An MCP App's ``ui://`` resource declares what its frame needs in ``_meta.ui.csp``
(SEP-1865, ``McpUiResourceCsp``): ``connectDomains`` for fetch, XHR and
WebSocket, ``resourceDomains`` for scripts, styles, images, fonts and media,
``frameDomains`` for nested frames and ``baseUriDomains`` for ``<base>``. The
dashboard serves the app document from ``/sandbox-doc/`` under a header built
from those lists alone (``app_document_policy``), so an origin the app did not
declare is denied and one it did declare is reached.

``check_app_csp`` is the one place a declared origin is judged. The render
broadcast runs it on what the server sent, so the frame, the mint and the MCP
Servers page all see the same kept lists, and every dropped entry is kept with
its reason for the server's details. The mint runs ``check_source`` again on
what the dashboard posts and refuses the document when any entry fails, so a
caller that skipped the broadcast check learns its policy did not hold.

What an entry may be:

* an ``https://`` origin (``wss://`` too in ``connectDomains``): a DNS host or
  an IPv4 address, an optional port, nothing after it. The grammar admits no
  quote, space, ``;`` or ``,``, so an entry can never close its directive or
  open another one;
* with one leading ``*.`` label wildcard, but only over a name that is more than
  a public suffix in the ICANN section of the Public Suffix List (the
  ``publicsuffixlist`` wheel's own copy, read from disk, never fetched):
  ``https://*.cloudfront.net`` names one provider's hosts, while
  ``https://*.com``, ``https://*.co.uk`` or ``https://*.k12.ca.us`` names many
  owners' and is dropped. A private-section suffix (a hosting provider's own
  domain) is one owner's, so a wildcard over it is kept;
* never a bare ``*``, a scheme alone, ``'self'``, ``data:`` or another keyword;
* never a local address: a ``localhost`` name, or an IPv4 address in loopback
  (127.0.0.0/8), the unspecified block (0.0.0.0/8), a private network (10/8,
  172.16/12, 192.168/16) or link-local (169.254/16), however the browser would spell
  it (``127.1``, ``0x7f.0.0.1`` and ``2130706433`` are all 127.0.0.1). The dashboard
  listens on loopback, so an app must reach neither it nor another local service.
  An IPv6 literal is never in the grammar, so ``::1``, ``fc00::/7`` and ``fe80::/10``
  are dropped with every other one.
"""

from __future__ import annotations

import asyncio
import functools
import ipaddress
import re
from typing import Any, NamedTuple

#: The four SEP-1865 fields, in the order the policy and the details list them.
#: Each maps to the stash field the dashboard posts it as.
CSP_FIELDS: tuple[tuple[str, str], ...] = (
    ("connectDomains", "connect"),
    ("resourceDomains", "resource"),
    ("frameDomains", "frame"),
    ("baseUriDomains", "base_uri"),
)

#: Kept per field; an app declaring more keeps the first ones and the rest are
#: shown as dropped. The frontend has no cap of its own: it posts what the
#: broadcast kept.
MAX_SOURCES = 32
#: Characters kept per field: its sources joined by the spaces the policy puts
#: between them. ``resourceDomains`` is repeated in five directives, so at this
#: budget the whole header stays under 8,190 bytes, the per-header limit of the
#: aiohttp client that relays a remote crew's pane (``max_field_size``): a bigger
#: header would reach the hub as a 502.
MAX_FIELD_CHARS = 900
#: A DNS name is at most 253 characters; scheme, wildcard and port add the rest.
MAX_SOURCE_CHARS = 300
#: Entries looked at per field, kept or dropped. Past it the rest of the list is
#: not read at all, so a server cannot make one render do unbounded work.
_MAX_ENTRIES_READ = 256
#: Dropped entries kept for the details, and the characters of each shown.
MAX_REJECTED = 32
REJECTED_VALUE_CHARS = 120

REASON_NOT_A_STRING = "not_a_string"
REASON_NOT_AN_ORIGIN = "not_an_origin"
REASON_TOO_BROAD = "too_broad"
REASON_TOO_LONG = "too_long"
REASON_TOO_MANY = "too_many"
REASON_LOCAL_ADDRESS = "local_address"

_LABEL = r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?"
_SOURCE_RE = re.compile(
    rf"(?P<scheme>https|wss)://(?P<wild>\*\.)?(?P<host>{_LABEL}(?:\.{_LABEL})*)(?::[0-9]{{1,5}})?",
    re.IGNORECASE | re.ASCII,
)


#: The IPv4 blocks a declared origin may not name (see the module docstring).
_LOCAL_NETWORKS = tuple(
    ipaddress.IPv4Network(n)
    for n in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.168.0.0/16",
    )
)
_IPV4_PART_RE = re.compile(r"0[xX][0-9a-fA-F]*|[0-9]+", re.ASCII)


def _ipv4_part(part: str) -> int | None:
    if not _IPV4_PART_RE.fullmatch(part):
        return None
    if part[:2].lower() == "0x":
        return int(part[2:] or "0", 16)
    if len(part) > 1 and part.startswith("0"):
        return int(part, 8) if all(c in "01234567" for c in part) else None
    return int(part)


def _browser_ipv4(host: str) -> int | bool | None:
    """The IPv4 address a browser reads *host* as, False when it would fail to
    parse it as one, None when *host* is a domain name.

    The WHATWG URL parser treats a host whose last label is a number (decimal,
    ``0x`` hex or leading-zero octal) as IPv4, with one to four parts, the last
    filling the remaining bytes.
    """
    parts = host.split(".")
    if parts and parts[-1] == "":
        parts.pop()
    if not parts or _ipv4_part(parts[-1]) is None:
        return None
    values = [_ipv4_part(p) for p in parts]
    if len(values) > 4 or any(v is None for v in values):
        return False
    *head, last = [v for v in values if v is not None]
    if any(v > 255 for v in head) or last >= 256 ** (5 - len(values)):
        return False
    address = last
    for i, v in enumerate(head):
        address += v << (8 * (3 - i))
    return address


def _is_local(host: str) -> bool | None:
    """True for a local host, False for another one, None for one no browser parses."""
    name = host.lower().rstrip(".")
    if name == "localhost" or name.endswith(".localhost"):
        return True
    address = _browser_ipv4(name)
    if address is False:
        return None
    if address is None:
        return False
    ip = ipaddress.IPv4Address(address)
    return any(ip in net for net in _LOCAL_NETWORKS)


class AppCsp(NamedTuple):
    """The checked origins of one app, per field, and what was dropped."""

    connect: tuple[str, ...] = ()
    resource: tuple[str, ...] = ()
    frame: tuple[str, ...] = ()
    base_uri: tuple[str, ...] = ()
    #: ``(field, value, reason)`` for each dropped entry, ``field`` being the
    #: SEP-1865 name. A non-string value is shown as its type name.
    rejected: tuple[tuple[str, str, str], ...] = ()
    #: Every entry dropped, ``rejected`` holding the first ``MAX_REJECTED`` of them,
    #: so the details can say how many more there were.
    dropped_total: int = 0

    def size(self) -> int:
        return sum(len(s) for s in self.connect + self.resource + self.frame + self.base_uri)

    def as_payload(self) -> dict[str, list[str]]:
        """The kept lists under their SEP-1865 names, as the frame payload carries them."""
        return {spec: list(getattr(self, field)) for spec, field in CSP_FIELDS}


def _parse_icann_suffixes() -> Any:
    from publicsuffixlist import PublicSuffixList

    return PublicSuffixList(only_icann=True)


@functools.lru_cache(maxsize=1)
def _icann_suffixes() -> Any:
    """The ICANN section of the bundled Public Suffix List, parsed once.

    The parse takes tens of milliseconds, so the gateway's callers warm it in a
    worker thread first (``warm_public_suffixes``) and the check on the loop only
    reads it.
    """
    return _parse_icann_suffixes()


async def warm_public_suffixes() -> None:
    """Parse the Public Suffix List in a worker thread, once, before a check needs it."""
    if _icann_suffixes.cache_info().currsize == 0:
        await asyncio.to_thread(_icann_suffixes)


def _too_broad(host: str) -> bool:
    labels = host.lower().split(".")
    # A wildcard over an address (``*.0.0.1``) names nothing real.
    if len(labels) < 2 or labels[-1].isdigit():
        return True
    # An unknown top-level name counts as public (``accept_unknown``), so a
    # wildcard over ``*.internal`` is dropped too.
    return bool(_icann_suffixes().is_public(host.lower()))


def check_source(spec_field: str, value: object) -> str | None:
    """Why *value* may not be a source in *spec_field*, or None when it may."""
    if not isinstance(value, str):
        return REASON_NOT_A_STRING
    if len(value) > MAX_SOURCE_CHARS:
        return REASON_TOO_LONG
    match = _SOURCE_RE.fullmatch(value)
    if match is None:
        return REASON_NOT_AN_ORIGIN
    if match["scheme"].lower() == "wss" and spec_field != "connectDomains":
        return REASON_NOT_AN_ORIGIN
    if match["wild"] and _too_broad(match["host"]):
        local_name = match["host"].lower().rstrip(".") == "localhost"
        return REASON_LOCAL_ADDRESS if local_name else REASON_TOO_BROAD
    local = _is_local(match["host"])
    if local is None:
        return REASON_NOT_AN_ORIGIN
    if local:
        return REASON_LOCAL_ADDRESS
    return None


def _shown(value: object) -> str:
    """A dropped entry as the details show it: redacted, then cut.

    A dropped entry is free text from the server, so it can carry a signed URL or
    a token; it is redacted before it is stored or shown.
    """
    if not isinstance(value, str):
        return type(value).__name__
    return redact_shown(value)


def redact_shown(value: str) -> str:
    """*value* as a dropped entry is stored and shown: through the active
    redaction policy (``platform.context.redact_via_context``, so a companion
    edition's patterns apply), then cut."""
    from kiro_crew.platform import context

    return context.redact_via_context(value[: REJECTED_VALUE_CHARS * 4])[:REJECTED_VALUE_CHARS]


def fits_field_budget(sources: list[str] | tuple[str, ...]) -> bool:
    """Whether *sources* fit one field's character budget (``MAX_FIELD_CHARS``)."""
    return len(" ".join(sources)) <= MAX_FIELD_CHARS


def check_app_csp(raw: object) -> AppCsp:
    """The origins *raw* (an app's ``_meta.ui.csp``) declares that may be used.

    Anything that is not a list of valid sources is dropped and recorded, never
    raised: an app with a bad entry still renders, without that origin. A *raw*
    that is not an object declares nothing.
    """
    if not isinstance(raw, dict):
        return AppCsp()
    kept: dict[str, tuple[str, ...]] = {}
    # (field, raw value, reason); only the first MAX_REJECTED are redacted and kept.
    rejected: list[tuple[str, object, str]] = []
    dropped = 0
    for spec, field in CSP_FIELDS:
        value: Any = raw.get(spec)
        if value is None:
            kept[field] = ()
            continue
        if not isinstance(value, list):
            rejected.append((spec, value, REASON_NOT_AN_ORIGIN))
            kept[field] = ()
            continue
        out: list[str] = []
        # Past the entries read, the rest is counted by length, never scanned.
        dropped += max(0, len(value) - _MAX_ENTRIES_READ)
        for item in value[:_MAX_ENTRIES_READ]:
            reason = check_source(spec, item.strip() if isinstance(item, str) else item)
            if reason is None:
                source = item.strip()
                if source in out:
                    continue
                if len(out) < MAX_SOURCES and fits_field_budget([*out, source]):
                    out.append(source)
                    continue
                reason = REASON_TOO_MANY
            rejected.append((spec, item, reason))
        kept[field] = tuple(out)
    shown = tuple((spec, _shown(item), reason) for spec, item, reason in rejected[:MAX_REJECTED])
    return AppCsp(rejected=shown, dropped_total=dropped + len(rejected), **kept)


def app_document_policy(csp: AppCsp) -> str:
    """The fetch directives of an MCP App document's policy, from *csp* alone.

    SEP-1865's restrictive default with each declared list added to its
    directives: what the app did not declare is denied. ``'self'`` and the
    ``data:`` sources are the spec's defaults. ``font-src`` keeps ``data:`` too
    (an inlined font, as the spec's default for images and media allows), and
    ``worker-src 'self' blob:`` lets an app run a Web Worker it built in the
    frame: without it the browser falls back to ``script-src``, which has no
    ``blob:``, and a blob worker takes this same policy, so it reaches nothing
    the document cannot. ``form-action`` does not fall back to ``default-src``
    and the frame grants ``allow-forms``, so it is ``'none'``.
    """

    def directive(name: str, defaults: str, sources: tuple[str, ...]) -> str:
        return " ".join((name, defaults, *sources)) if defaults else " ".join((name, *sources))

    resource = csp.resource
    return "; ".join(
        (
            "default-src 'none'",
            directive("script-src", "'self' 'unsafe-inline'", resource),
            directive("style-src", "'self' 'unsafe-inline'", resource),
            directive("img-src", "'self' data:", resource),
            directive("font-src", "'self' data:", resource),
            directive("media-src", "'self' data:", resource),
            directive("connect-src", "" if csp.connect else "'none'", csp.connect),
            directive("frame-src", "" if csp.frame else "'none'", csp.frame),
            "worker-src 'self' blob:",
            "object-src 'none'",
            directive("base-uri", "'self'", csp.base_uri),
            "form-action 'none'",
        )
    )
