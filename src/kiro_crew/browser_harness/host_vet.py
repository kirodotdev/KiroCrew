"""The URL gate's second pass: a host NAME the gate admitted must not resolve inward.

``url_gate`` judges a host by how it is written, so an IP literal in any encoding is
caught, but a DNS name is admitted by spelling alone, and a public name can point
at this computer or the cloud metadata service. This module resolves such a name
once and reports whether any address it answers with is inward
(:func:`_answer_is_inward`): loopback, unspecified or IPv4 link-local, also when an
IPv4 one is carried in an IPv4-mapped (``::ffff:0:0/96``) or NAT64 (``64:ff9b::/96``)
address. A host with one such answer among others is refused: the browser may pick
either.

The rule for answers is narrower than the one for IP literals
(``link_unfurl.address_is_not_public``) on purpose. Private, CGNAT, ULA and benchmark
answers are ordinary on real networks: a fake-ip TUN proxy (Clash, Surge, sing-box)
answers every name from ``198.18.0.0/15``, DNS64 answers ``64:ff9b::/96``, and
intranet, VPN and Tailscale names answer RFC 1918, ``100.64.0.0/10`` or ULA
addresses. Refusing those refused almost every site on such networks. IPv6
link-local (``fe80::/10``) is admitted too: Bonjour and Windows mDNS answer a
``.local`` name with one, and it reaches the same LAN devices a private IPv4 does.

Only a name ``url_gate.target_is_public`` admitted is resolved, so an operator-listed
loopback origin (``localhost:5173``, ``127.0.0.1:5173``) is never looked up and keeps
working. An operator-listed NAME origin (``myapp.test:80``) is skipped by the
gateway before it calls this module (``browser_ops.check_listed_host``). An IP
literal needs no lookup: the gate already judged it.

Lookups run on this module's own small pool (:func:`_resolver_executor`), not the
loop's default executor, and one lookup per host is in flight at a time: a resolver
that hangs holds at most one of these threads per host and never the threads chat
and other gateway work run on.

A name that does not resolve here is admitted, as it was before this check: a
network whose names only resolve elsewhere keeps browsing. Every admitted name's
page is also judged after it loads, by the address the browser connected to
(:func:`remote_is_inward`, from CDP's ``Network.responseReceived``), whether this
lookup answered or not: Chrome does its own lookup, and a name that answers this
one with a public address and Chrome's moments later with an inward one (DNS
rebinding) is caught there, before the op hands the page back. The address is
judged only on the URL's own port, so a proxy on its own port is never judged, and
a proxy at a private address (a corporate or PAC proxy) is not inward. No proxy
setting of this computer is consulted: Chrome routes by its own, and ``http_get``'s
worker drops the pin itself when urllib sends a request to a proxy
(``helper_worker._PinnedOpen``), so nothing here has to guess the route.
``http_get`` pins its direct connection to the addresses this lookup approved
(``helper_worker._local_http_get``); for a name this lookup could not answer, its
worker looks the name up itself and refuses an inward answer by the same rule.

shortcut: a proxy on this computer (loopback) that listens on the very port a URL
names (a local proxy on 80 or 443, or a debugging proxy on 8080 for a site on
8080) is that page's remote address, so the page is refused; move the proxy to
another port if that case ever matters.

shortcut: a request sent through a proxy, Chrome's or ``http_get``'s, is looked up
again by the proxy, so this rule binds it only as far as the proxy's own destination
rules: a proxy that forwards to an address :func:`_answer_is_inward` refuses is reached
by a name this lookup found public or could not answer. The rule holds there only when
the proxy refuses those destinations itself: loopback, ``0.0.0.0/8``, ``::``,
``169.254.0.0/16`` and :data:`_METADATA`, the IPv4 ones in IPv4-mapped and NAT64
form too.

Gateway-side only: the shim keeps importing ``url_gate`` alone.
"""

from __future__ import annotations

import asyncio
import atexit
import concurrent.futures
import ipaddress
import socket
import threading
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import NamedTuple
from urllib.parse import urlsplit

from kiro_crew.browser_harness import url_gate
from kiro_crew.enqueue_only_pool import EnqueueOnlyThreadPoolExecutor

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
#: Threads for host lookups. One lookup per host is in flight, so this bounds how
#: many distinct hosts a hanging resolver can hold at once, not throughput.
_MAX_RESOLVER_WORKERS = 4
#: Most distinct hosts looked up or queued at once. A timed-out caller leaves its
#: lookup running, so without this a resolver outage would queue without bound.
INFLIGHT_MAX = 64


#: ``0.0.0.0/8``: a connect to ``0.0.0.0`` reaches this computer.
_THIS_NETWORK = ipaddress.IPv4Network("0.0.0.0/8")
#: Cloud metadata services outside the link-local ranges: AWS over IPv6, Alibaba
#: Cloud (inside CGNAT), GCP over IPv6. No ordinary name answers these.
_METADATA = frozenset(
    ipaddress.ip_address(a) for a in ("fd00:ec2::254", "100.100.100.200", "fd20:ce::254")
)


def _answer_is_inward(address: str) -> bool:
    """Whether a DNS answer or remote *address* points at this computer or IPv4 link-local.

    Loopback, unspecified (``0.0.0.0/8``, ``::``) and IPv4 link-local
    (``169.254.0.0/16``, the cloud metadata service's range), plus the few metadata
    addresses outside those ranges (``_METADATA``), judged on the IPv4 inside an
    IPv4-mapped or NAT64 address too. Other private, CGNAT, ULA, benchmark and IPv6
    link-local (``fe80::/10``, an mDNS ``.local`` answer) addresses are not inward.
    Fails closed: a value that is not an IP address is inward.
    """
    try:
        ip: ipaddress.IPv4Address | ipaddress.IPv6Address = ipaddress.ip_address(
            address.strip("[]").split("%", 1)[0]
        )
    except ValueError:
        return True
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip in url_gate._NAT64:
            ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    if ip in _METADATA:
        return True
    if isinstance(ip, ipaddress.IPv4Address):
        return ip in _THIS_NETWORK or ip.is_loopback or ip.is_link_local
    return ip.is_loopback or ip.is_unspecified


class HostCheck(NamedTuple):
    """What resolving a URL's host name found.

    ``inward`` is True when any address is inward (:func:`_answer_is_inward`; refuse). ``addresses`` are the
    resolved addresses, empty when the name did not resolve.
    """

    inward: bool
    addresses: tuple[str, ...]


_pool: concurrent.futures.ThreadPoolExecutor | None = None  # process-cache-ok: worker threads only
_pool_lock = threading.Lock()
#: host -> the lookup running for it now, shared by every caller on any loop.
_inflight: dict[str, concurrent.futures.Future[list[str]]] = {}
#: Reentrant: a lookup that is already done runs its done callback, which takes this
#: lock, on the thread that registers it.
_inflight_lock = threading.RLock()


def _resolver_executor() -> concurrent.futures.ThreadPoolExecutor:
    """Return the host-lookup pool, creating it on first use. Threads are ``mc-hostvet``."""
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = EnqueueOnlyThreadPoolExecutor(
                    max_workers=_MAX_RESOLVER_WORKERS, thread_name_prefix="mc-hostvet"
                )
                atexit.register(_pool.shutdown, wait=False, cancel_futures=True)
    return _pool


def _blocking_getaddrinfo(host: str) -> list[str]:
    return [_address(info[4]) for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)]


def _address(sockaddr: tuple[object, ...]) -> str:
    """The address of *sockaddr*, with an IPv6 scope kept (``fe80::1%en0``).

    An mDNS ``.local`` answer is link-local, and ``http_get``'s pinned connection
    dials these strings: without the interface it cannot reach the device.
    """
    address = str(sockaddr[0])
    scope = sockaddr[3] if len(sockaddr) >= 4 else 0
    if not isinstance(scope, int) or not scope or "%" in address:
        return address
    try:
        return f"{address}%{socket.if_indextoname(scope)}"
    except (OSError, AttributeError):  # no such interface now, or no if_indextoname
        return f"{address}%{scope}"


def _forget(host: str, done: concurrent.futures.Future[list[str]]) -> None:
    with _inflight_lock:
        if _inflight.get(host) is done:
            del _inflight[host]


async def _getaddrinfo(host: str) -> Sequence[str]:
    """``getaddrinfo`` on :func:`_resolver_executor`, joined to a lookup already running for *host*."""
    if _pool is None:
        # Building a pool starts threads and waits for them: never on the loop.
        await asyncio.to_thread(_resolver_executor)
    with _inflight_lock:
        running = _inflight.get(host)
        if running is None and len(_inflight) >= INFLIGHT_MAX:
            # A dead resolver with many hosts asked: this one counts as unresolved
            # instead of queueing behind lookups nobody waits for any more.
            raise OSError(f"{INFLIGHT_MAX} host lookups already in flight")
        if running is None:
            running = _resolver_executor().submit(_blocking_getaddrinfo, host)
            _inflight[host] = running
            running.add_done_callback(lambda done: _forget(host, done))
    # Shielded: a caller that gives up (``RESOLVE_TIMEOUT_S``) must not cancel the
    # lookup the other callers of this host are waiting on.
    answers: list[str] = await asyncio.shield(asyncio.wrap_future(running))
    return answers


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
    return HostCheck(any(_answer_is_inward(a) for a in addresses), addresses)


def _port(parts: object) -> int:
    port = getattr(parts, "port", None)
    if port is None:
        return 443 if getattr(parts, "scheme", "").lower() == "https" else 80
    return int(port)


def remote_is_inward(url: str, remote: tuple[str, int] | None) -> bool:
    """Whether a document for *url*'s host came from an inward address.

    Judged by the same rule as DNS answers (:func:`_answer_is_inward`), so a page
    admitted by its answers is not blanked by its landing.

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
    return bool(same_port and address) and _answer_is_inward(address)


async def landing_inward(
    url: str, remote_of: Callable[[str, int], Awaitable[tuple[str, int] | None]]
) -> bool:
    """The landing check's remote-address half, for every name the gate admitted.

    *remote_of* reads, for that host and the URL's own port, the remote address of the judged tab's last
    document response (``CdpRelay.document_remote``). A name whose answers here were
    inward was refused before the request (:func:`check_url`); this half catches the
    address the browser itself connected to, which a rebinding name points elsewhere.
    """
    host = url_gate.public_dns_name(url)
    if host is None:
        return False
    try:
        port = _port(urlsplit(url))
    except ValueError:
        return False
    return remote_is_inward(url, await remote_of(host, port))


__all__ = ["HostCheck", "check_url", "landing_inward", "remote_is_inward"]
