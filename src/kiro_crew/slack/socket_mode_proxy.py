"""Socket Mode client that chooses its proxy explicitly.

``websockets`` 15 detects a proxy on its own (``proxy=True``) through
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

* the destination host is on the bypass list (``NO_PROXY``, plus the OS list
  when the route comes from the OS settings) -> connect directly. The list is
  matched against the bare host as well as ``host:port``, because macOS
  matches its exception patterns against the whole string and ``*.slack.com``
  never matches ``wss-primary.slack.com:443``;
* otherwise websockets' own precedence (``wss``, then SOCKS, then HTTPS for a
  ``wss://`` URL) picks the proxy from the environment, or from the OS settings
  when the environment sets no proxy variable besides ``NO_PROXY``. A lone
  ``NO_PROXY`` lists bypass hosts and names no route, but ``getproxies()``,
  which websockets reads, would return the environment mapping and hide the OS
  proxy behind it;
* a ``wss://`` URL that websockets' precedence leaves without a proxy takes the
  HTTP entry, read the way ``resolve_proxy`` reads it for the Slack Web API
  calls (``http_proxy.usable_entry``), so both legs of the channel take one
  route for an ``http=``-only setting; an entry the HTTP clients refuse
  leaves it direct;
* a SOCKS pick is kept when ``python-socks`` is importable, else replaced by
  the HTTPS, then HTTP, proxy -- the same entries every other Kiro Crew HTTP
  client uses (``kiro_crew.http_proxy.resolve_proxy``);
* a SOCKS pick with no HTTP(S) proxy to fall back to raises
  :class:`SocksProxyUnavailable`, whose message tells the operator what to
  change. It never falls back to a direct connection: a configured proxy may
  be the only way out of the network, and silently routing around it would
  hide that.

Importing this module also quietens the SDK's ``slack_sdk.socket_mode.websockets``
logger for every client built from it (the gateway's and the owner-claim probe's): the
level goes to WARNING, and the one ERROR the SDK recovers from by itself, the idle
connection drop its receive loop reports (``Failed to receive or enqueue a message:
ConnectionClosed...``, a missed keepalive pong included), is lowered to WARNING. Every
other ERROR on that logger keeps its level: a recv failure of another kind, a failed
reconnect, a failed WSS URL request, a listener exception.
"""

from __future__ import annotations

import asyncio
import importlib
import logging
import urllib.parse
from typing import Any

import websockets
import websockets.exceptions
import websockets.uri
from slack_sdk.socket_mode.websockets import SocketModeClient

from kiro_crew import http_proxy

logger = logging.getLogger(__name__)

_SDK_SOCKET_LOGGER = "slack_sdk.socket_mode.websockets"

# The SDK logs an idle connection drop (no close frame, a missed keepalive pong, a
# clean close) at ERROR from its receive loop, then reconnects by itself, so that
# record is lowered to WARNING. The SDK writes the line as one preformatted string,
# so the match is on its text: a release that rewords it brings the ERROR back, and
# test_slack_sdk_idle_drop_log_level.py drives the real loop to catch that.
_RECOVERED_DROP_PREFIX = "Failed to receive or enqueue a message: ConnectionClosed"


class _IdleDropToWarning(logging.Filter):
    """Lower the SDK's recovered idle-drop record to WARNING; pass every other record as is."""

    def filter(self, record: logging.LogRecord) -> bool:
        if (
            record.levelno == logging.ERROR
            and isinstance(record.msg, str)
            and record.msg.startswith(_RECOVERED_DROP_PREFIX)
        ):
            record.levelno = logging.WARNING
            record.levelname = logging.getLevelName(logging.WARNING)
        return True


# WARNING suppresses the SDK's INFO (session established, reconnecting) and DEBUG
# (every message and ping). ERROR still passes for the failures the SDK does not
# recover from on its own; only the idle drop above is lowered.
logging.getLogger(_SDK_SOCKET_LOGGER).setLevel(logging.WARNING)
logging.getLogger(_SDK_SOCKET_LOGGER).addFilter(_IdleDropToWarning())

# websockets 15 is the first release that detects a proxy, and the first whose
# ``connect`` accepts ``proxy=``. Older releases always connect directly.
_ws_get_proxy = getattr(websockets.uri, "get_proxy", None)


class SocksProxyUnavailable(RuntimeError):
    """A SOCKS proxy is configured for Slack, but nothing can speak SOCKS.

    ``status_reason`` is the message, which is short enough for the settings
    badge that shows why Slack is not connected.
    """

    @property
    def status_reason(self) -> str:
        return str(self)


def _socks_supported() -> bool:
    """Whether ``python-socks`` (what websockets uses for SOCKS) imports."""
    try:
        importlib.import_module("python_socks.async_.asyncio")
    except ImportError:
        return False
    return True


def _is_socks(proxy: str) -> bool:
    return urllib.parse.urlparse(proxy).scheme.lower().startswith("socks")


def _proxies(env: dict[str, str]) -> dict[str, str]:
    """*env*, the environment's proxy map, or the OS settings when it names no proxy."""
    if http_proxy.names_proxy(env):
        return env
    return http_proxy._system_proxies()


def _websockets_pick(uri: str, proxies: dict[str, str]) -> str | None:
    """``websockets.uri.get_proxy``'s choice for *uri*, made from *proxies*."""
    secure = websockets.uri.parse_uri(uri).secure
    for scheme in ("wss", "socks", "https") if secure else ("ws", "socks", "https", "http"):
        proxy = proxies.get(scheme)
        if proxy:
            if scheme == "socks" and proxy.startswith("http://"):
                return "socks5h://" + proxy[len("http://") :]
            return proxy
    return None


def select_socket_mode_proxy(uri: str) -> str | None:
    """Return the proxy URL to open ``uri`` through, or ``None`` for direct.

    Raises :class:`SocksProxyUnavailable` when the only proxy configured for
    ``uri`` is a SOCKS one and ``python-socks`` is not installed.
    """
    if _ws_get_proxy is None:
        return None
    env = http_proxy.proxy_environment()
    if http_proxy.is_bypassed(uri, env):
        return None
    proxies = _proxies(env)
    proxy = _websockets_pick(uri, proxies)
    if proxy is None:
        # The entry as the HTTP clients take it: a schemeless environment value
        # gets ``http://``. One they refuse, or one websockets' own
        # ``parse_proxy`` refuses, keeps main's direct connection, so its text
        # never reaches an ``InvalidProxy`` message.
        entry = http_proxy.usable_entry(proxies, ("http",), schemeless=http_proxy.names_proxy(env))
        if entry is None:
            return None
        try:
            websockets.uri.parse_proxy(entry)
        except (websockets.exceptions.InvalidProxy, ValueError):
            return None
        return entry
    if not _is_socks(proxy) or _socks_supported():
        return proxy
    for scheme in ("https", "http"):
        candidate = proxies.get(scheme)
        if candidate and not _is_socks(candidate):
            logger.info(
                "Slack Socket Mode: a SOCKS proxy is configured but python-socks "
                "is not installed; connecting through the %s proxy instead",
                scheme.upper(),
            )
            return candidate
    raise SocksProxyUnavailable(
        "SOCKS proxy set but python-socks is not installed: set an HTTPS proxy "
        "or bypass *.slack.com*"
    )


class ProxySelectingSocketModeClient(SocketModeClient):
    """slack_sdk's websockets Socket Mode client with an explicit proxy.

    ``connect`` mirrors the parent's body and differs in one argument: the
    ``proxy`` passed to ``websockets.connect``. The SDK's reconnect path calls
    ``connect`` as well, so every new session goes through the same choice.
    """

    async def connect(self) -> None:
        if self.wss_uri is None:
            self.wss_uri = await self.issue_new_wss_url()
        old_session = self.current_session
        connect_kwargs: dict[str, Any] = {"uri": self.wss_uri, "ping_interval": self.ping_interval}
        if _ws_get_proxy is not None:
            connect_kwargs["proxy"] = select_socket_mode_proxy(self.wss_uri)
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
