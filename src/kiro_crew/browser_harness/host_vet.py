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

A name that does not resolve here is refused: its addresses were never checked, and
the browser may still reach it (its own DNS cache, or a server that answers it and
not this lookup). That holds behind a proxy too, since which proxy Chrome uses, and
for which hosts, is Chrome's own setting. ``http_get`` makes its own connection, so
it pins the connection to the addresses this lookup approved
(``helper_worker._local_http_get``); an unresolved name is fetched only when the
worker's urllib would send it through a proxy (:func:`proxy_carries`), and then with
no direct connection at all.

shortcut: a name that answers this lookup with a public address and the browser's
own lookup moments later with a private one (DNS rebinding) is not seen for a
browser navigation, which Chrome connects itself; closing it needs the committed
document's remote address from CDP, which reports a proxy's address instead of the
site's and would refuse every page behind a local or corporate proxy.

Gateway-side only: the shim keeps importing ``url_gate`` alone.
"""

from __future__ import annotations

import asyncio
import socket
import time
import urllib.parse
import urllib.request
from collections.abc import Awaitable, Callable, Sequence
from typing import NamedTuple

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


def proxy_carries(url: str) -> bool:
    """Whether urllib sends *url* through an HTTP(S) proxy (its settings and bypass list)."""
    try:
        parts = urllib.parse.urlsplit(url)
        proxy = urllib.request.getproxies().get(parts.scheme.lower())
        return bool(proxy) and not urllib.request.proxy_bypass(parts.hostname or "")
    except Exception:  # noqa: BLE001 - an unreadable setting names no proxy
        return False


#: The resolver; tests replace it.
resolve: Callable[[str], Awaitable[Sequence[str]]] = _getaddrinfo
#: host -> (when it was resolved, the addresses).
_cache: dict[str, tuple[float, tuple[str, ...]]] = {}


async def _lookup(host: str, now: Callable[[], float] = time.monotonic) -> tuple[str, ...]:
    """Every address *host* resolves to, deduplicated, or ``()`` when it does not resolve."""
    stamp = now()
    hit = _cache.get(host)
    if hit is not None and stamp - hit[0] < CACHE_TTL_S:
        return hit[1]
    try:
        answers = await asyncio.wait_for(resolve(host), RESOLVE_TIMEOUT_S)
    except (OSError, UnicodeError, ValueError, asyncio.TimeoutError):
        return ()  # not cached: the next op asks again
    addresses = tuple(dict.fromkeys(str(a) for a in answers))
    if addresses:
        if len(_cache) >= CACHE_MAX:
            _cache.clear()
        _cache[host] = (stamp, addresses)
    return addresses


async def check_url(url: str) -> HostCheck | None:
    """Resolve *url*'s host when the gate admitted it by name; ``None`` when it did not.

    ``None`` means there is no name to judge: an IP literal (already judged), a URL
    the gate refuses, or an operator-listed loopback origin. A name that does not
    resolve is ``inward`` with no addresses (see the module docstring).
    """
    host = url_gate.public_dns_name(url)
    if host is None:
        return None
    addresses = await _lookup(host)
    if not addresses:
        return HostCheck(True, ())
    return HostCheck(any(address_is_not_public(a) for a in addresses), addresses)


async def http_get_refused(url: str, check: HostCheck | None) -> bool:
    """Whether ``http_get`` refuses *url* given its :func:`check_url` answer.

    An inward answer always refuses. An unresolved name refuses unless urllib would
    send it through a proxy (:func:`proxy_carries`); the worker then gets
    ``addresses=[]`` and so no direct connection. The route's check before the op and
    the op itself both ask this, so they cannot disagree.
    """
    if check is None or not check.inward:
        return False
    return bool(check.addresses) or not await asyncio.to_thread(proxy_carries, url)


__all__ = ["HostCheck", "check_url", "http_get_refused", "proxy_carries"]
