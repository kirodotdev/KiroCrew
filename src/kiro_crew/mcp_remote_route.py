"""How the gateway reaches a remote MCP server: directly and pinned, or through the HTTP proxy.

Without a proxy, or for a host the bypass list (``NO_PROXY``) names, the url is vetted by
``link_unfurl.vet_unfurl_url`` and the socket dials only the addresses the vet approved.

An ``https`` url can go through a proxy (:func:`kiro_crew.http_proxy.resolve_proxy`: the
environment, else the Windows or macOS settings, never ``~/.netrc``). The same vet runs
first, so a port, a literal address or a name this computer resolves to a refused address
is refused as before. Then:

- a name with any address that is not public is a server on this computer or in the
  private network: it stays direct and pinned, whatever ``NO_PROXY`` says;
- a name with public addresses only goes through the proxy, which is asked for one of the
  addresses the vet approved and never for the name;
- a name this computer cannot look up goes through the proxy, which looks it up, unless
  it can only be a local one (``localhost``, one label, ``.local``, ``.internal``).

So the proxy resolves a name only when this computer cannot, and only then is there no
address to hold it to. The certificate is checked end to end inside the ``CONNECT`` tunnel
in both cases, so whatever answers must prove that it is the host in the url before a
request is sent. A plain ``http`` url has no such proof and stays direct.

A proxy that allows by name only can refuse the address. That refusal is reported; the
name is not tried after it.

The Kiro agent engine follows the same rule for its own requests
(:mod:`kiro_crew.acp.kas_engine_proxy`).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import aiohttp
from yarl import URL

from kiro_crew.http_proxy import ProxyUnavailable, proxy_label, resolve_proxy

logger = logging.getLogger(__name__)

#: How long the local lookup may take while a proxy is configured. A network whose only
#: way out is the proxy often drops DNS queries for outside names instead of refusing them.
#: A sign-in step has 5 or 8 seconds in all and fetches several urls of one or two hosts:
#: :func:`failed_lookups_once` makes it wait at most once for each host.
LOCAL_LOOKUP_SECS = 1.5
#: Name endings that no proxy outside this network can answer for.
LOCAL_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".onion")

_failed_hosts: ContextVar[set[str] | None] = ContextVar("mcp_route_failed_hosts", default=None)


@contextmanager
def failed_lookups_once() -> Iterator[None]:
    """Inside, a host whose bounded lookup failed is not looked up again.

    For one operation with a time limit of its own, tasks and threads it starts included.
    """
    if _failed_hosts.get() is not None:
        yield
        return
    token = _failed_hosts.set(set())
    try:
        yield
    finally:
        _failed_hosts.reset(token)


class ProxyConnector(aiohttp.TCPConnector):
    """A connector for requests with a proxy that asks it for *targets*, not for the url's host.

    aiohttp takes the ``CONNECT`` target and that request's ``Host`` from the request, so
    both name the target while the tunnel is made. The certificate, SNI and the request
    inside the tunnel keep the url's own host.
    """

    def __init__(self, targets: Sequence[str], **options: Any) -> None:
        super().__init__(limit=1, **options)
        # IPv4 first: many proxies have no way out over IPv6.
        self._targets = sorted(targets, key=lambda target: ":" in target)

    async def connect(self, req: Any, traces: Any, timeout: Any) -> Any:
        url, host = req.url, req.headers["Host"]
        # A certificate names the host without the dot that can end a full name.
        req.server_hostname = (req.server_hostname or req.host).rstrip(".")
        try:
            for target in self._targets:
                req.url = url.with_host(target)
                shown = f"[{target}]" if ":" in target else target
                req.headers["Host"] = f"{shown}:{url.port}"
                try:
                    return await super().connect(req, traces, timeout)
                except aiohttp.ClientHttpProxyError as exc:
                    # A 5xx says that the proxy cannot reach this address; 4xx is a refusal.
                    if exc.status < 500 or target == self._targets[-1]:
                        raise
        finally:
            req.url, req.headers["Host"] = url, host


@dataclass(frozen=True)
class RemoteRoute:
    """One vetted url and the way to it."""

    connector: Callable[[], aiohttp.TCPConnector]
    """Makes the connector for one session: it reaches only the vetted addresses, if any."""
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


def _proxy_for(url: str) -> str | None:
    """:func:`resolve_proxy`, with the bypass list read for both spellings of an IDN host."""
    proxy = resolve_proxy(url)
    if proxy is None:
        return None
    try:
        parsed = URL(url)
        spellings = {parsed.host or "", parsed.raw_host or ""}
    except ValueError:
        return proxy  # the vet refuses it
    if len(spellings) > 1 and any(
        resolve_proxy(f"https://{host}:{parsed.port}/") is None for host in spellings
    ):
        return None
    return proxy


def is_local_name(host: str) -> bool:
    """Whether *host* can only name something on this computer or in its own network."""
    host = host.rstrip(".").lower()
    return "." not in host or host.endswith(LOCAL_HOST_SUFFIXES)


def _bounded_lookup(host: str, port: int) -> list[str]:
    """The local lookup, given up as failed after :data:`LOCAL_LOOKUP_SECS`."""
    from kiro_crew import link_unfurl

    already_failed = _failed_hosts.get()
    if already_failed is not None and host in already_failed:
        raise TimeoutError("local lookup failed just before")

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
    if already_failed is not None:
        already_failed.add(host)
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
        proxy = _proxy_for(url.strip()) if url.strip().lower().startswith("https:") else None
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
        targets = [(URL(url.strip()).raw_host or "").rstrip(".")]
    else:
        if any(link_unfurl.address_is_not_public(address) for address in vetted.addresses):
            return RemoteRoute(lambda: link_unfurl.pinned_connector(vetted))
        targets = list(vetted.addresses)
    return RemoteRoute(lambda: ProxyConnector(targets), proxy)
