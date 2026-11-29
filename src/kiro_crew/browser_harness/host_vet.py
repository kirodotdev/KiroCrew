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
(:func:`remote_is_inward`, from CDP's ``Network.responseReceived``). No proxy
setting of this computer is consulted: Chrome routes by its own, and ``http_get``'s
worker drops the pin itself when urllib sends a request to a proxy
(``helper_worker._PinnedOpen``), so nothing here has to guess the route.
``http_get`` pins its direct connection to the addresses this lookup approved
(``helper_worker._local_http_get``).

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
#: Longest host name a DNS lookup can answer (RFC 1035): a longer one is not asked.
HOST_MAX = 253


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


#: The resolver; tests replace it.
resolve: Callable[[str], Awaitable[Sequence[str]]] = _getaddrinfo
#: host -> (when it was resolved, the addresses).
_cache: dict[str, tuple[float, tuple[str, ...]]] = {}


async def _lookup(host: str, now: Callable[[], float] = time.monotonic) -> tuple[str, ...]:
    """Every address *host* resolves to, deduplicated, or ``()`` when it does not resolve."""
    if len(host) > HOST_MAX:
        return ()  # no DNS name is this long; nothing to ask or keep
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

    ``None`` means there is no name to judge: an IP literal (already judged), a URL
    the gate refuses, or an operator-listed loopback origin. A name that does not
    resolve is not ``inward`` and has no addresses.
    """
    host = url_gate.public_dns_name(url)
    if host is None:
        return None
    addresses = await _lookup(host)
    return HostCheck(any(address_is_not_public(a) for a in addresses), addresses)


def _port(parts: object) -> int:
    port = getattr(parts, "port", None)
    if port is None:
        return 443 if getattr(parts, "scheme", "").lower() == "https" else 80
    return int(port)


def remote_is_inward(url: str, remote: tuple[str, int] | None) -> bool:
    """Whether a document for *url*'s host came from a non-public address.

    *remote* is ``(remote address, remote port)`` of the tab's last document response
    for that host (``CdpRelay.document_remote``), or ``None``. Judged only on the
    URL's own port, so a document from the cache or a service worker (no address) or
    through a proxy on its own port is not judged at all.
    """
    if remote is None:
        return False
    address, remote_port = remote
    try:
        same_port = _port(urlsplit(url)) == remote_port
    except ValueError:
        return False
    return bool(same_port and address) and address_is_not_public(address.strip("[]"))


async def landing_inward(
    url: str, remote_of: Callable[[str], Awaitable[tuple[str, int] | None]]
) -> bool:
    """The landing check's remote-address half: only for a name that did not resolve.

    A name that resolved was judged by its answers. For one that did not, *remote_of*
    reads, for that host, the remote address of the judged tab's last document
    response (``CdpRelay.document_remote``).
    """
    check = await check_url(url)
    host = url_gate.public_dns_name(url)
    if check is None or check.addresses or host is None:
        return False
    return remote_is_inward(url, await remote_of(host))


__all__ = ["HostCheck", "check_url", "landing_inward", "remote_is_inward"]
