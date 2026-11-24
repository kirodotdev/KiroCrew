"""Socket Mode client that chooses its proxy explicitly.

``websockets`` 15, the floor ``setup.cfg`` sets because its ``connect`` is
the first to take ``proxy=``, detects a proxy on its own (``proxy=True``) through
``urllib.request.getproxies()``, and for a ``wss://`` URL it prefers a SOCKS
entry over the HTTPS one. On macOS ``getproxies()`` also reads the system proxy
settings, which local proxy tools such as Clash fill with HTTP, HTTPS *and*
SOCKS at once. Speaking SOCKS needs the optional ``python-socks`` package,
which Kiro Crew does not depend on, so the connect failed with ``ImportError``
even though the same proxy also answered HTTP CONNECT.

slack_sdk's websockets client calls ``websockets.connect`` without a ``proxy``
argument, so the only place to decide is its ``connect`` method, which
:class:`ProxySelectingSocketModeClient` overrides. The choice itself is
:func:`select_socket_mode_proxy`:

* the destination host is on the bypass list -> connect directly. The list is
  matched against the bare host as well as ``host:port``, because macOS
  matches its exception patterns against the whole string and ``*.slack.com``
  never matches ``wss-primary.slack.com:443``;
* proxies read from the OS settings (no ``WSS_PROXY``, ``SOCKS_PROXY``, ``HTTPS_PROXY``, ``HTTP_PROXY`` or
  ``ALL_PROXY`` set):
  a usable HTTPS or HTTP entry is taken first, the one the Web API takes, so a
  Windows ``socks=`` entry the stdlib also writes into ``https`` as
  ``socks4://`` cannot shadow a real HTTP proxy. With only SOCKS configured,
  the SOCKS proxy is kept when ``python-socks`` imports, else
  :class:`SocksProxyUnavailable` is raised as below; only a map with no
  usable HTTPS or HTTP entry and no SOCKS entry connects directly;
* otherwise the operator's environment applies with websockets' own precedence;
* a SOCKS pick is kept when ``python-socks`` is importable (a bare
  ``socks://`` as ``socks5h://``), else replaced by the first https, then
  http, entry of the same map whose scheme is ``http`` or ``https`` (Socket
  Mode's own recovery, ``http_proxy.usable_entry``; the HTTP clients'
  ``resolve_proxy`` likewise passes over an environment SOCKS entry for a later
  usable key, and goes direct when none is usable);
* a SOCKS pick with no such ``http``/``https``-scheme entry to fall back to raises
  :class:`SocksProxyUnavailable`, whose message tells the operator what to
  change. It never falls back to a direct connection: a configured proxy may
  be the only way out of the network, and silently routing around it would
  hide that.
"""

from __future__ import annotations

import asyncio
import importlib
import logging
import urllib.parse
import urllib.request
from typing import Any

import websockets
import websockets.uri
from slack_sdk.socket_mode.websockets import SocketModeClient
from websockets.uri import get_proxy as _ws_get_proxy

from kiro_crew import http_proxy as _http_proxy
from kiro_crew.http_proxy import (
    SOCKET_MODE_PROXY_KEYS,
    is_bypassed,
    os_bypassed,
    os_phase_needed,
    proxy_environment,
    system_proxies,
    usable_entry,
)

logger = logging.getLogger(__name__)


class SocksProxyUnavailable(RuntimeError):
    """A SOCKS proxy is configured for Slack, but nothing can speak SOCKS.

    ``status_reason`` is the message, which is short enough for the settings
    badge that shows why Slack is not connected.
    """

    @property
    def status_reason(self) -> str:
        return str(self)


#: The import :func:`_socks_supported` makes, a module name so a test can stand
#: it in without patching the process-wide ``importlib.import_module``.
_import_module = importlib.import_module


def _socks_supported() -> bool:
    """Whether ``python-socks`` (what websockets uses for SOCKS) imports."""
    try:
        _import_module("python_socks.async_.asyncio")
    except ImportError:
        return False
    return True


def _is_socks(proxy: str) -> bool:
    return urllib.parse.urlparse(proxy).scheme.lower().startswith("socks")


def _socks_for_websockets(proxy: str) -> str:
    """*proxy* with a bare ``socks://`` scheme (any case) as ``socks5h://``.

    websockets 15 rejects ``socks://`` with ``InvalidProxy``; the schemes it
    accepts (``socks5h``, ``socks5``, ``socks4a``, ``socks4``) pass unchanged.
    """
    scheme, sep, rest = proxy.partition("://")
    if sep and scheme.lower() == "socks":
        return "socks5h://" + rest
    return proxy


def select_socket_mode_proxy(uri: str) -> str | None:
    """Return the proxy URL to open ``uri`` through, or ``None`` for direct.

    Raises :class:`SocksProxyUnavailable` when the proxy chosen for ``uri``
    (websockets' pick, or a SOCKS-only OS map) is SOCKS, ``python-socks`` is not
    installed and, for an environment pick, no ``http``/``https``-scheme entry
    can replace it (``http_proxy.usable_entry``).
    """
    if is_bypassed(uri, SOCKET_MODE_PROXY_KEYS):
        return None
    proxies, from_os = system_proxies()
    if from_os:
        return _from_os_map(proxies)
    parsed = websockets.uri.parse_uri(uri)
    return _settle(_ws_get_proxy(parsed), proxies)


def select_socket_mode_proxy_from_os(uri: str, env: dict[str, str]) -> str | None:
    """``select_socket_mode_proxy`` when *env* names none of the proxies websockets or the HTTP clients read.

    Reads the OS settings and the *env* snapshot, not ``os.environ``, so the
    connect path runs it in a worker thread while the loop may write it.
    """
    if os_bypassed(uri, env):
        return None
    return _from_os_map(_http_proxy._system_proxies())


def _from_os_map(proxies: dict[str, str]) -> str | None:
    # A SOCKS-only map without python-socks is an actionable error, never a
    # silent direct connection. A map with no usable HTTP(S) entry and no SOCKS
    # entry (empty, or holding only other schemes) goes direct.
    usable = usable_entry(proxies)
    if usable is not None:
        return usable
    socks = _os_socks_entry(proxies)
    if socks is None:
        return None
    if _socks_supported():
        return socks
    raise SocksProxyUnavailable(
        "SOCKS proxy set but python-socks is not installed: set an HTTPS proxy "
        "or bypass *.slack.com*"
    )


def _os_socks_entry(proxies: dict[str, str]) -> str | None:
    """The OS map's SOCKS proxy in a form websockets accepts, or ``None``.

    Windows writes ``socks=h:p`` as ``socks4://h:p`` under https/http and
    ``socks://h:p`` under socks; macOS writes ``http://h:p`` under socks. A
    single ``ProxyServer=socks://h:p`` reaches https/http as ``socks://h:p``.
    A bare ``socks://`` scheme, in any case, becomes ``socks5h://``
    (:func:`_socks_for_websockets`), as does macOS's ``http://`` under socks;
    other SOCKS schemes are kept as given.
    """
    for scheme in ("https", "http"):
        proxy = proxies.get(scheme)
        if proxy and _is_socks(proxy):
            return _socks_for_websockets(proxy)
    proxy = proxies.get("socks")
    if proxy:
        if proxy.lower().startswith("http://"):
            return "socks5h://" + proxy[len("http://") :]
        return _socks_for_websockets(proxy)
    return None


def _settle(proxy: str | None, proxies: dict[str, str]) -> str | None:
    if proxy is None or not _is_socks(proxy):
        return proxy
    if _socks_supported():
        return _socks_for_websockets(proxy)
    candidate = usable_entry(proxies)
    if candidate is not None:
        logger.info(
            "Slack Socket Mode: a SOCKS proxy is configured but python-socks "
            "is not installed; connecting through the HTTP(S) proxy instead"
        )
        return candidate
    raise SocksProxyUnavailable(
        "SOCKS proxy set but python-socks is not installed: set an HTTPS proxy "
        "or bypass *.slack.com*"
    )


class ProxySelectingSocketModeClient(SocketModeClient):
    """slack_sdk's websockets Socket Mode client with an explicit proxy.

    ``connect`` follows the parent's body, leaves out its two DEBUG log blocks,
    and chooses the proxy it passes to ``websockets.connect``: in a worker thread
    when ``os_phase_needed`` is true, else on the loop. This must agree with
    "Socket Mode proxy choice" in ``docs/system-specs/modules/slack-gateway.md``.
    The SDK's reconnect path calls ``connect`` as well.
    """

    async def connect(self) -> None:
        if self.wss_uri is None:
            self.wss_uri = await self.issue_new_wss_url()
        old_session = self.current_session
        connect_kwargs: dict[str, Any] = {"uri": self.wss_uri, "ping_interval": self.ping_interval}
        env = proxy_environment()
        if os_phase_needed(env, SOCKET_MODE_PROXY_KEYS):
            # Off the loop: the OS bypass matcher can block on a DNS lookup.
            # The environment was read above, on the loop that writes it.
            proxy = await asyncio.to_thread(select_socket_mode_proxy_from_os, self.wss_uri, env)
        else:
            proxy = select_socket_mode_proxy(self.wss_uri)
        connect_kwargs["proxy"] = proxy
        self.current_session = await websockets.connect(**connect_kwargs)
        session_id = await self.session_id()
        self.auto_reconnect_enabled = self.default_auto_reconnect_enabled
        self.logger.info(f"A new session ({session_id}) has been established")

        if self.current_session_monitor is not None:
            self.current_session_monitor.cancel()
        self.current_session_monitor = asyncio.ensure_future(self.monitor_current_session())

        if self.message_receiver is not None:
            self.message_receiver.cancel()
        self.message_receiver = asyncio.ensure_future(self.receive_messages())

        if old_session is not None:
            await old_session.close()
            self.logger.info(
                f"The old session ({self.build_session_id(old_session)}) has been abandoned"
            )
