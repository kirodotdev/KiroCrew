"""How the gateway reaches a remote MCP server: directly and pinned, or through the HTTP proxy.

Without a proxy, or for a host the bypass list (``NO_PROXY``) names, the url is vetted by
``link_unfurl.vet_unfurl_url`` and the socket dials only the addresses the vet approved.

An ``https`` url can go through a proxy (:func:`kiro_crew.http_proxy.resolve_proxy`: the
environment, else the Windows or macOS settings, never ``~/.netrc``). The same vet runs
first, so a port, a literal address or a name this computer resolves to a refused address
is refused as before. Then:

- a name with any address that is not public is a server on this computer or in the
  private network: it stays direct and pinned, whatever ``NO_PROXY`` says;
- a name with public addresses only goes through the proxy;
- a name this computer cannot look up goes through the proxy, which looks it up, unless
  it can only be a local one (``localhost``, one label, ``.local``, ``.internal``).

The proxy does its own lookup in both cases, so there is no address to pin behind it. The
certificate is what binds the connection: it is checked end to end inside the ``CONNECT``
tunnel, so whatever address the proxy picks must prove that it is the host in the url
before a request is sent. A plain ``http`` url has no such proof and stays direct.

The Kiro agent engine follows the same rule for its own requests
(:mod:`kiro_crew.acp.kas_engine_proxy`).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import aiohttp

from kiro_crew.http_proxy import ProxyUnavailable, proxy_label, resolve_proxy

logger = logging.getLogger(__name__)

#: How long the local lookup may take while a proxy is configured. A network whose only
#: way out is the proxy often drops DNS queries for outside names instead of refusing them.
#: One sign-in step looks up as many as three urls and has 5 or 8 seconds in all.
LOCAL_LOOKUP_SECS = 1.5
#: Name endings that no proxy outside this network can answer for.
LOCAL_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".onion")


@dataclass(frozen=True)
class RemoteRoute:
    """One vetted url and the way to it."""

    connector: Callable[[], aiohttp.TCPConnector]
    """Makes the connector for one session: pinned when direct."""
    proxy: str | None = None

    @property
    def request_options(self) -> dict[str, Any]:
        """What each aiohttp request on that session needs besides: the proxy, if any."""
        return {} if self.proxy is None else {"proxy": self.proxy}

    def proxy_failure(self, exc: BaseException) -> ConnectionError | None:
        """*exc* in plain words when the proxy itself failed, else ``None``.

        The library's own text can hold the proxy's address with its user name and password.
        """
        if self.proxy is None:
            return None
        shown = proxy_label(self.proxy)
        if isinstance(exc, aiohttp.ClientHttpProxyError):
            hint = " It asks for a user name and password." if exc.status == 407 else ""
            return ConnectionError(
                f"The HTTP proxy {shown} answered HTTP {exc.status} and did not connect.{hint}"
            )
        if isinstance(exc, aiohttp.ClientProxyConnectionError):
            return ConnectionError(
                f"Cannot connect to the HTTP proxy {shown}. Check this computer's proxy settings."
            )
        return None


def is_local_name(host: str) -> bool:
    """Whether *host* can only name something on this computer or in its own network."""
    host = host.rstrip(".").lower()
    return "." not in host or host.endswith(LOCAL_HOST_SUFFIXES)


def _bounded_lookup(host: str, port: int) -> list[str]:
    """The local lookup, given up as failed after :data:`LOCAL_LOOKUP_SECS`."""
    from kiro_crew import link_unfurl

    found: list[list[str]] = []
    failed: list[BaseException] = []

    def look_up() -> None:
        try:
            found.append(link_unfurl._default_resolve(host, port))
        except (OSError, UnicodeError) as exc:
            failed.append(exc)

    worker = threading.Thread(target=look_up, name="mcp-route-lookup", daemon=True)
    worker.start()
    worker.join(LOCAL_LOOKUP_SECS)
    if found:
        return found[0]
    raise failed[0] if failed else TimeoutError("local lookup timed out")


def route_remote_url(
    url: str, *, vet: Callable[..., Any] | None = None, **rules: bool
) -> RemoteRoute:
    """Vet *url* and return the way to it. Blocking (DNS, OS proxy settings).

    *vet* and *rules* are the caller's ``vet_unfurl_url`` and its opt-ins. Raises
    ``UnfurlRejected`` as the vet does. A configured proxy that aiohttp cannot use
    (SOCKS) counts as none, so such a computer connects directly as it always did.
    """
    from kiro_crew import link_unfurl

    check: Callable[..., link_unfurl.VettedUrl] = vet or link_unfurl.vet_unfurl_url
    try:
        proxy = resolve_proxy(url) if url.strip().lower().startswith("https:") else None
    except ProxyUnavailable as exc:
        logger.debug("remote MCP server: %s", exc)
        proxy = None
    if proxy is None:
        vetted = check(url, **rules)
        return RemoteRoute(lambda: link_unfurl.pinned_connector(vetted))
    try:
        vetted = check(url, resolve=_bounded_lookup, **rules)
    except link_unfurl.UnfurlUnresolved:
        if is_local_name(urlsplit(url.strip()).hostname or ""):
            raise
    else:
        if any(link_unfurl.address_is_not_public(address) for address in vetted.addresses):
            return RemoteRoute(lambda: link_unfurl.pinned_connector(vetted))
    return RemoteRoute(lambda: aiohttp.TCPConnector(limit=1), proxy)
