"""Connection helpers of the remote resource holder.

:mod:`kiro_crew.mcp_gateway.resource_holder_http` gives each upstream MCP session
a bounded cookie jar (:func:`_bounded_cookie_jar`), turns on TCP keepalive for its
listen stream (:func:`_keep_alive`), vets and pins its url
(:func:`vetted_connector`), and remembers a server's ``Retry-After`` per
endpoint and sign-in past the link that heard it (:func:`note_retry_after`).
"""

from __future__ import annotations

import asyncio
import copy
import logging
import socket
import time
from typing import Any, Callable, Optional

from kiro_crew.mcp_gateway.resource_holder import REQUEST_TIMEOUT_SECS

logger = logging.getLogger("kiro_crew.mcp_gateway.resource_holder_http")

#: Most cookies one upstream session keeps, and their total name and value bytes.
MAX_COOKIES = 16
MAX_COOKIE_BYTES = 8 * 1024


def _cookie_id(morsel: Any) -> tuple[str, str, str]:
    return (str(morsel.get("domain", "")), str(morsel.get("path", "")), morsel.key)


def _bounded_cookie_jar(aiohttp: Any) -> Any:
    """A cookie jar for one upstream session that keeps at most :data:`MAX_COOKIES`.

    Each cookie is admitted on its own: one that would pass the count or the
    :data:`MAX_COOKIE_BYTES` budget is dropped, the ones already kept (such as a
    replica-affinity cookie set first) stay, and the overflow is logged as a count
    only, never a cookie name or value.
    """

    class _BoundedCookieJar(aiohttp.CookieJar):  # type: ignore[misc, name-defined]
        def _apply(self, cookies: Any, response_url: Any) -> None:
            if response_url is None:
                super().update_cookies(cookies)
            else:
                super().update_cookies(cookies, response_url)

        def update_cookies_from_headers(self, headers: Any, response_url: Any) -> None:
            # aiohttp 3.12+ stores a response's Set-Cookie fields through this method,
            # which in CookieJar skips update_cookies. The abstract jar's version parses
            # them and calls update_cookies, so they meet the same bound; only an aiohttp
            # that has this method calls it.
            from aiohttp.abc import AbstractCookieJar

            AbstractCookieJar.update_cookies_from_headers(self, headers, response_url)

        def update_cookies(self, cookies: Any, response_url: Any = None) -> None:
            items = list(cookies.items()) if hasattr(cookies, "items") else list(cookies)
            dropped = 0
            for name, value in items:
                # The jar's own identity of each kept cookie (domain, path, name):
                # what one update adds or replaces is judged against all the rest.
                before = {_cookie_id(m): m.value for m in self}
                # The kept cookies of this name, whole (path, domain, expiry), so a
                # refused replacement puts back exactly what was accepted.
                prior = [copy.copy(m) for m in self if m.key == name]
                self._apply({name: value}, response_url)
                kept = list(self)
                size = sum(len(m.key) + len(m.value) for m in kept)
                if len(kept) > MAX_COOKIES or size > MAX_COOKIE_BYTES:
                    # Cookies already kept (an affinity cookie) stay; only what this
                    # update added or changed goes, and a replaced one comes back.
                    self.clear(lambda m: before.get(_cookie_id(m)) != m.value)
                    for old in prior:
                        if _cookie_id(old) not in {_cookie_id(m) for m in self}:
                            self._apply({name: old}, response_url)
                    dropped += 1
            if dropped:
                logger.warning(
                    "remote holder: a server set more cookies than kept; %d dropped", dropped
                )

    return _BoundedCookieJar(unsafe=True)


#: TCP keepalive on the listen stream: first probe after this long idle, then
#: every interval, dead after the count of unanswered probes (about 2 minutes).
LISTEN_KEEPALIVE_IDLE_SECS = 60
LISTEN_KEEPALIVE_INTERVAL_SECS = 15
LISTEN_KEEPALIVE_PROBES = 4


def _keep_alive(resp: Any) -> bool:
    """Turn on TCP keepalive for *resp*'s socket; whether it was set."""
    import socket

    connection = getattr(resp, "connection", None)
    transport = getattr(connection, "transport", None)
    sock = transport.get_extra_info("socket") if transport is not None else None
    if sock is None:
        return False
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        for name, value in (
            # Linux names TCP_KEEPIDLE; macOS calls the same option TCP_KEEPALIVE.
            ("TCP_KEEPIDLE", LISTEN_KEEPALIVE_IDLE_SECS),
            ("TCP_KEEPALIVE", LISTEN_KEEPALIVE_IDLE_SECS),
            ("TCP_KEEPINTVL", LISTEN_KEEPALIVE_INTERVAL_SECS),
            ("TCP_KEEPCNT", LISTEN_KEEPALIVE_PROBES),
        ):
            option = getattr(socket, name, None)
            if option is not None:
                sock.setsockopt(socket.IPPROTO_TCP, option, value)
    except OSError:
        return False
    return True


def _timeout(total: Optional[float]) -> Any:
    import aiohttp

    return aiohttp.ClientTimeout(total=total, sock_read=None if total is None else total)


#: Most endpoints whose ``Retry-After`` deadline is kept at once.
MAX_RETRY_DEADLINES = 256
#: Per link key (endpoint and sign-in): the monotonic time before which the server
#: asked not to be contacted again. Kept past the link, so a new link waits too.
_RETRY_UNTIL: dict[str, float] = {}


def note_retry_after(key: str, wait: float) -> None:
    """Remember that *key*'s server asked for *wait* seconds without requests."""
    now = time.monotonic()
    for stale in [k for k, until in _RETRY_UNTIL.items() if until <= now]:
        del _RETRY_UNTIL[stale]
    _RETRY_UNTIL[key] = max(_RETRY_UNTIL.get(key, 0.0), now + wait)
    while len(_RETRY_UNTIL) > MAX_RETRY_DEADLINES:
        del _RETRY_UNTIL[next(iter(_RETRY_UNTIL))]


def retry_after_left(key: str) -> float:
    """Seconds left of *key*'s server-requested wait, 0 when none."""
    left = _RETRY_UNTIL.get(key, 0.0) - time.monotonic()
    if left <= 0:
        _RETRY_UNTIL.pop(key, None)
        return 0.0
    return left


class AddressLookupUnavailable(Exception):
    """The url's host could not be resolved right now (a temporary resolver failure
    or a timeout): its addresses were not checked, so nothing connects, but the
    entry itself is not refused."""


#: ``getaddrinfo`` answers that mean "try again", not "no such host" (POSIX
#: ``EAI_AGAIN``, Windows ``WSATRY_AGAIN``).
_TRANSIENT_LOOKUP_ERRNOS = frozenset({getattr(socket, "EAI_AGAIN", -3), 11002})


def _resolve_or_unavailable(host: str, port: int) -> list[str]:
    from kiro_crew.link_unfurl import _default_resolve

    try:
        return _default_resolve(host, port)
    except socket.gaierror as exc:
        if exc.errno in _TRANSIENT_LOOKUP_ERRNOS:
            raise AddressLookupUnavailable(host) from None
        raise
    except TimeoutError:
        raise AddressLookupUnavailable(host) from None


async def vetted_connector(url: str, *, limit: int = 1) -> Callable[[], Any]:
    """Vet *url* as remote discovery vets it; a maker of connectors pinned to the result,
    each with at most *limit* connections.

    A resolver that cannot answer right now raises :class:`AddressLookupUnavailable`;
    any other failure of the vet is a refusal (``UnfurlRejected``).
    """
    from kiro_crew.link_unfurl import pinned_connector, vet_unfurl_url

    try:
        vetted = await asyncio.wait_for(
            asyncio.to_thread(
                vet_unfurl_url,
                url,
                allow_any_port=True,
                allow_private=True,
                resolve=_resolve_or_unavailable,
            ),
            REQUEST_TIMEOUT_SECS,
        )
    except asyncio.TimeoutError:
        raise AddressLookupUnavailable(url) from None
    return lambda: pinned_connector(vetted, limit=limit)
