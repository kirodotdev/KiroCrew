"""The URL gate's second pass: a host NAME the gate admitted must not resolve inward.

``url_gate`` judges a host by how it is written, so an IP literal in any encoding is
caught, but a DNS name is admitted by spelling alone, and a public name can point
at a loopback, private or link-local address. This module resolves such a name once
and reports whether any address it answers with is not public, by the one owner of
the address rules (``link_unfurl.address_is_not_public``). A host with a public and
a private answer is refused: the browser may pick either.

Only a name ``url_gate.target_is_public`` admitted is resolved, so an operator-listed
loopback origin (``localhost:5173``, ``127.0.0.1:5173``) is never looked up and keeps
working. An IP literal needs no lookup: the gate already judged it.

A name that does not resolve here is admitted, as it was before this check: a
network whose names only resolve elsewhere keeps browsing. Its page is judged
after it loads instead, by the address the browser connected to
(:func:`remote_is_inward`, from CDP's ``Network.responseReceived``). A URL an
HTTP(S) proxy carries (:func:`_proxy_carries`: one named for its scheme, host not
bypassed) is not resolved at all: the proxy, not this computer, reaches the host,
and a connection's remote address is the proxy's. ``http_get`` makes its own connection, so it pins the connection to
the addresses this lookup approved (``helper_worker._local_http_get``).

shortcut: a name that answers this lookup with a public address and the browser's
own lookup moments later with a private one (DNS rebinding) is not seen for a
browser navigation; the remote-address check runs only for a name this lookup
could not answer, because behind a proxy the system settings do not name (a PAC
script) that address is the proxy's and would refuse every page. An unresolved
name fetched by ``http_get`` is not pinned, as before this check.

Gateway-side only: the shim keeps importing ``url_gate`` alone.
"""

from __future__ import annotations

import asyncio
import socket
import time
import urllib.request
from collections.abc import Awaitable, Callable, Sequence
from typing import NamedTuple
from urllib.parse import urlsplit

from kiro_crew.browser_harness import url_gate
from kiro_crew.link_unfurl import address_is_not_public

#: Longest one lookup may take before the name counts as unresolved. Generous: a
#: slow resolver must not refuse a site the browser could still open.
RESOLVE_TIMEOUT_S = 5.0
#: How long one answer is reused. The page-read gate runs before every op, so
#: without it each op on a page would cost a DNS round trip.
CACHE_TTL_S = 30.0
#: Most hosts remembered; past it the cache starts over.
CACHE_MAX = 256


class HostCheck(NamedTuple):
    """What resolving a URL's host name found.

    ``inward`` is True when any address is not public (refuse). ``addresses`` are the
    resolved addresses, empty when the name did not resolve.
    """

    inward: bool
    addresses: tuple[str, ...]


async def _getaddrinfo(host: str) -> Sequence[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos]


def _proxy_carries(url: str) -> bool:
    """Whether *url* goes through an HTTP(S) proxy: one named for its scheme, not bypassed.

    urllib's own reading (the environment and the OS settings, with their bypass
    list), which is also what ``http_get``'s worker connects by.
    """
    try:
        parts = urlsplit(url)
        proxy = urllib.request.getproxies().get(parts.scheme.lower())
        return bool(proxy) and not urllib.request.proxy_bypass(parts.hostname or "")
    except Exception:  # noqa: BLE001 - an unreadable setting names no proxy
        return False


#: The resolver and the proxy probe; tests replace them.
resolve: Callable[[str], Awaitable[Sequence[str]]] = _getaddrinfo
proxied: Callable[[str], bool] = _proxy_carries
#: host -> (when it was resolved, the addresses).
_cache: dict[str, tuple[float, tuple[str, ...]]] = {}


async def _lookup(host: str, now: Callable[[], float] = time.monotonic) -> tuple[str, ...]:
    """Every address *host* resolves to, deduplicated, or ``()`` when it does not resolve."""
    stamp = now()
    hit = _cache.get(host)
    if hit is not None and stamp - hit[0] < CACHE_TTL_S:
        return hit[1]
    try:
        answers: Sequence[str] = await asyncio.wait_for(resolve(host), RESOLVE_TIMEOUT_S)
    except (OSError, UnicodeError, ValueError, asyncio.TimeoutError):
        answers = ()  # cached too: an op checks a page several times, each a timeout
    addresses = tuple(dict.fromkeys(str(a) for a in answers))
    if len(_cache) >= CACHE_MAX:
        _cache.clear()
    _cache[host] = (stamp, addresses)
    return addresses


async def check_url(url: str) -> HostCheck | None:
    """Resolve *url*'s host when the gate admitted it by name; ``None`` when it did not.

    ``None`` means there is nothing to judge: an IP literal (already judged), a URL
    the gate refuses, an operator-listed loopback origin, or a URL a proxy carries
    (:func:`_proxy_carries`). A name that does not resolve is not ``inward`` and has no
    addresses.
    """
    host = url_gate.public_dns_name(url)
    if host is None or await asyncio.to_thread(proxied, url):
        return None
    addresses = await _lookup(host)
    return HostCheck(any(address_is_not_public(a) for a in addresses), addresses)


def _port(parts: object) -> int:
    port = getattr(parts, "port", None)
    if port is None:
        return 443 if getattr(parts, "scheme", "").lower() == "https" else 80
    return int(port)


def remote_is_inward(url: str, remote: tuple[str, str, int] | None) -> bool:
    """Whether the document *url* committed on came from a non-public address.

    *remote* is ``(response url, remote address, remote port)`` of the tab's last
    main-frame document (``CdpRelay.document_remote``), or ``None``. Judged only
    when it names the same host and the URL's own port, so a document from the
    cache, a service worker or a proxy (another port) is not judged at all.
    """
    if remote is None:
        return False
    doc_url, address, remote_port = remote
    try:
        want, got = urlsplit(url), urlsplit(doc_url)
        same = (want.hostname or "") == (got.hostname or "") and _port(want) == remote_port
    except ValueError:
        return False
    return bool(same and address) and address_is_not_public(address.strip("[]"))


async def landing_inward(url: str, remote_of: Callable[[], tuple[str, str, int] | None]) -> bool:
    """The landing check's remote-address half: only for a name that did not resolve.

    A name that resolved was judged by its answers; *remote_of* reads the tab's last
    document's remote address (``CdpRelay.document_remote``) for one that did not.
    """
    check = await check_url(url)
    if check is None or check.addresses:
        return False
    return remote_is_inward(url, remote_of())


__all__ = ["HostCheck", "check_url", "landing_inward", "remote_is_inward"]
