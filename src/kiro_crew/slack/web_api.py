"""The one place the Crew builds a Slack Web API client.

In socket mode (``slack.transport: socket``, the default) a client is
``slack_sdk``'s own, on the token it is given. ``slack_sdk`` reads the proxy
variables itself and nothing else, so when the environment names no proxy the
client is handed the Windows or macOS system proxy (:func:`system_proxy`), the
route Socket Mode takes (:mod:`kiro_crew.slack.socket_mode_proxy`).

In relay mode (``slack.transport: relay``) the Crew holds no Slack token. Every
client is pointed at the Kiro relay's answer door, ``https://slack.<suffix>/api/``,
and proves which Crew it is with the relay host token the relay client holds now.
The relay checks the method, the one channel field and that the channel's row names
this Crew, then calls Slack with the shared app's bot token, which never leaves the
relay. Its rules, mirrored here so a refusal is clean and local:

- Only the methods in :data:`RELAY_METHODS` go out. Any other (files, modals, the
  Home tab, direct messages, lookups by email, the channel list, the code-channel
  calls) fails at once with :data:`RELAY_MODE_OFF`, in Slack's own error shape,
  so the caller's existing Slack-error handling answers it.
- ``agents.sessions.setStatus`` and ``rename`` go out only with a ``channel_id``.
- Arguments go in one ``POST`` body (JSON when the caller sent JSON, else a form):
  the relay reads them from the body only.
- Nothing goes to Slack's file host (:class:`SlackRelayModeOff`): a download there
  would carry the host token.
- ``auth.test`` and ``users.info`` carry a channel bound to this Crew (the door
  checks it and drops it before calling Slack): the channel of the latest relayed
  event, else the first configured one.
- No ``team_id`` is sent: the relay's install is one workspace and refuses a call
  that names another (an Enterprise Grid ``team_id`` is not resolved in relay mode).
- A ``429`` is waited out as its ``Retry-After`` says, then tried again.
- No system proxy is added: like the relay connection itself
  (``relay_client.connection.env_proxy_for``), a relay call takes its proxy from
  the proxy variables only.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Callable, Optional
from urllib.parse import urlsplit

from slack_sdk.errors import SlackApiError
from slack_sdk.http_retry import default_retry_handlers
from slack_sdk.http_retry.builtin_async_handlers import (
    AsyncRateLimitErrorRetryHandler,
    async_default_handlers,
)
from slack_sdk.http_retry.builtin_handlers import RateLimitErrorRetryHandler
from slack_sdk.web import SlackResponse, WebClient
from slack_sdk.web.async_client import AsyncSlackResponse, AsyncWebClient

from kiro_crew import http_proxy

logger = logging.getLogger(__name__)

#: The ``error`` a call that relay mode turns off fails with.
RELAY_MODE_OFF = "not_available_in_relay_mode"
#: The ``error`` a call fails with while the Crew has no relay connection.
RELAY_NOT_CONNECTED = "relay_not_connected"
#: The ``error`` a call fails with until the workspace passed the enterprise gate
#: (or after it was refused): no content leaves for a workspace not admitted.
RELAY_WORKSPACE_NOT_ADMITTED = "relay_workspace_not_admitted"
#: A base URL for a client built before the first connection; every call replaces it.
_NO_ROUTE = "https://slack.invalid/api/"
#: The methods the relay's answer door allows, by the field that holds the channel.
RELAY_METHODS = frozenset(
    {
        "chat.postMessage",
        "chat.update",
        "chat.delete",
        "chat.postEphemeral",
        "chat.getPermalink",
        "chat.startStream",
        "chat.appendStream",
        "chat.stopStream",
        "reactions.add",
        "reactions.remove",
        "pins.add",
        "pins.remove",
        "pins.list",
        "conversations.info",
        "conversations.history",
        "conversations.replies",
        "assistant.threads.setStatus",
        "assistant.threads.setTitle",
        "assistant.threads.setSuggestedPrompts",
        "agents.sessions.setStatus",
        "agents.sessions.rename",
        "auth.test",
        "users.info",
    }
)
#: Methods the door checks against a channel the call itself does not name.
_GATE_CHANNEL_METHODS = frozenset({"auth.test", "users.info"})
#: Methods Slack lets run with no ``channel_id`` (a direct message's session) and
#: the door does not: its check needs the channel.
_CHANNEL_ID_REQUIRED = frozenset({"agents.sessions.setStatus", "agents.sessions.rename"})


class SlackRelayModeOff(RuntimeError):
    """A Slack feature relay mode does not carry (a file download, say)."""


#: How many times a ``429`` is waited out before the call fails.
_RATE_LIMIT_RETRIES = 2


@dataclass(frozen=True)
class RelayRoute:
    """Where relay mode's calls go, and what proves the Crew."""

    #: ``https://slack.<suffix>/api/`` for the relay connected now and its host token,
    #: each ``""`` while the Crew is not connected. Read once per call: the
    #: connection can end between two reads.
    door: Callable[[], tuple[str, str]]
    #: A channel bound to this Crew for ``auth.test`` and ``users.info``, or ``""``.
    gate_channel: Callable[[], str]
    #: Whether the workspace passed the enterprise gate. Until it does, only
    #: ``auth.test`` (the gate's own call) goes out.
    workspace_admitted: Callable[[], bool] = lambda: True


_route: Optional[RelayRoute] = None


def use_relay(route: Optional[RelayRoute]) -> None:
    """Build every later client for relay mode (*route*), or for socket mode (``None``)."""
    global _route
    _route = route


def relay_mode() -> bool:
    return _route is not None


def relay_api_url(host_url: str) -> str:
    """The answer door's URL for the relay a host connection dials, or ``""``.

    The door is ``slack.<suffix>`` where the host leg is ``host-<suffix>`` (or
    ``host.<suffix>``): the same zone, so a Crew that can dial one reaches the other.
    shortcut: derived from the dial name; read it from the lease answer once the
    relay names it there.
    """
    host = (urlsplit(host_url).hostname or "").lower()
    label, _, rest = host.partition(".")
    if label == "host" and rest:
        suffix = rest
    elif label.startswith("host-") and rest:
        suffix = f"{label[len('host-'):]}.{rest}"
    else:
        return ""
    return f"https://slack.{suffix}/api/"


def _relay_call(
    route: RelayRoute,
    door: tuple[str, str],
    api_method: str,
    *,
    files: Optional[dict],
    auth: Optional[dict],
    data: Any,
    params: Optional[dict],
    json: Optional[dict],
) -> tuple[str, Optional[dict], Optional[dict]]:
    """``(refusal, data, json)`` for one relay call.

    *refusal* is the ``error`` a call fails with here, unsent, or ``""``. Otherwise
    the arguments become one body (JSON when the caller sent JSON, else a form),
    without ``team_id``, with the gate channel added where the door needs one.
    """
    if api_method not in RELAY_METHODS or files is not None or auth is not None:
        logger.info("Slack %s is off in relay mode; not sent", api_method)
        return RELAY_MODE_OFF, None, None
    if not all(door):
        return RELAY_NOT_CONNECTED, None, None
    if api_method != "auth.test" and not route.workspace_admitted():
        return RELAY_WORKSPACE_NOT_ADMITTED, None, None
    body: dict = dict(json if json is not None else (data or {}))
    body.update(params or {})
    body.pop("team_id", None)
    if api_method in _CHANNEL_ID_REQUIRED and not body.get("channel_id"):
        logger.info("Slack %s with no channel_id is off in relay mode; not sent", api_method)
        return RELAY_MODE_OFF, None, None
    if api_method in _GATE_CHANNEL_METHODS and "channel" not in body:
        channel = route.gate_channel()
        if channel:
            body["channel"] = channel
    return ("", None, body) if json is not None else ("", body, None)


def _refusal(client: Any, response_cls: Any, api_method: str, error: str) -> SlackApiError:
    """*error* in Slack's own shape, so the caller's Slack-error handling answers it."""
    response = response_cls(
        client=client,
        http_verb="POST",
        api_url=f"{client.base_url}{api_method}",
        req_args={},
        data={"ok": False, "error": error},
        headers={},
        status_code=200,
    )
    return SlackApiError(f"Slack {api_method} was not sent ({error})", response)


class _RelayAsyncWebClient(AsyncWebClient):
    """``AsyncWebClient`` on the relay's answer door (see the module docstring)."""

    def __init__(self, route: RelayRoute, **kwargs: Any) -> None:
        self._relay_route = route
        super().__init__(token=None, base_url=route.door()[0] or _NO_ROUTE, **kwargs)

    async def api_call(  # type: ignore[override]
        self,
        api_method: str,
        *,
        http_verb: str = "POST",
        files: Optional[dict] = None,
        data: Any = None,
        params: Optional[dict] = None,
        json: Optional[dict] = None,
        headers: Optional[dict] = None,
        auth: Optional[dict] = None,
    ) -> AsyncSlackResponse:
        route = self._relay_route
        door = route.door()
        refusal, data, json = _relay_call(
            route, door, api_method, files=files, auth=auth, data=data, params=params, json=json
        )
        if refusal:
            raise _refusal(self, AsyncSlackResponse, api_method, refusal)
        # Read at each call: the host token is renewed, and the relay can move,
        # while the client lives.
        self.base_url, self.token = door
        # files and auth are None here (_relay_call refuses either); params went into
        # the body, which is the only place the door reads arguments.
        return await super().api_call(
            api_method,
            http_verb="POST",
            files=files,
            data=data,
            params=None,
            json=json,
            headers=headers,
            auth=auth,
        )


class _RelayWebClient(WebClient):
    """The blocking ``WebClient`` on the relay's answer door."""

    def __init__(self, route: RelayRoute, **kwargs: Any) -> None:
        self._relay_route = route
        super().__init__(token=None, base_url=route.door()[0] or _NO_ROUTE, **kwargs)

    def api_call(  # type: ignore[override]
        self,
        api_method: str,
        *,
        http_verb: str = "POST",
        files: Optional[dict] = None,
        data: Any = None,
        params: Optional[dict] = None,
        json: Optional[dict] = None,
        headers: Optional[dict] = None,
        auth: Optional[dict] = None,
    ) -> SlackResponse:
        route = self._relay_route
        door = route.door()
        refusal, data, json = _relay_call(
            route, door, api_method, files=files, auth=auth, data=data, params=params, json=json
        )
        if refusal:
            raise _refusal(self, SlackResponse, api_method, refusal)
        self.base_url, self.token = door
        return super().api_call(
            api_method,
            http_verb="POST",
            files=files,
            data=data,
            params=None,
            json=json,
            headers=headers,
            auth=auth,
        )


def system_proxy(url: str = WebClient.BASE_URL) -> Optional[str]:
    """The system proxy to hand a ``slack_sdk`` web client that calls *url*, or ``None``.

    Read only when the environment sets no proxy variable besides ``NO_PROXY``,
    as Socket Mode reads it: any proxy variable leaves the choice to ``slack_sdk``,
    and Linux has no system settings. The pick is
    :func:`kiro_crew.http_proxy.resolve_proxy`'s: a host on ``NO_PROXY`` or on the
    system bypass list stays direct, and the HTTPS, then HTTP, entry is used. When
    the settings name only a proxy ``slack_sdk`` cannot speak (SOCKS), that entry
    is still handed over, with a warning that names it: each call then fails at
    the proxy instead of connecting around it.
    """
    if http_proxy.names_proxy(http_proxy.proxy_environment()):
        return None
    try:
        return http_proxy.resolve_proxy(url)
    except http_proxy.ProxyUnavailable as unusable:
        logger.warning("Slack Web API: %s", unusable)
        proxies = http_proxy._system_proxies()
        return next((proxies[key] for key in ("https", "http", "socks") if proxies.get(key)), None)


async def system_proxy_off_loop() -> str:
    """:func:`system_proxy` for a caller on the event loop, ``""`` for none.

    Reading the system settings blocks, so it runs in a worker thread. The caller
    hands the answer to a factory as ``proxy``, where ``""`` says the choice is
    made and nothing is read again. Relay mode reads no system proxy.
    """
    if _route is not None:
        return ""
    proxy: Optional[str] = await asyncio.to_thread(system_proxy)
    return proxy or ""


def proxy_kwargs(**kwargs: Any) -> dict[str, Any]:
    """*kwargs* for a ``slack_sdk`` web client, plus ``proxy`` when one applies.

    ``proxy`` absent or ``None`` reads :func:`system_proxy` here, which blocks: a
    caller on the event loop passes :func:`system_proxy_off_loop`'s answer
    instead. An empty answer leaves ``proxy`` out, so such a client gets the
    arguments it would get with no system proxy at all.
    """
    proxy = kwargs.pop("proxy", None)
    if proxy is None:
        proxy = system_proxy(kwargs.get("base_url") or WebClient.BASE_URL)
    return {**kwargs, "proxy": proxy} if proxy else kwargs


def async_web_client(token: str, **kwargs: Any) -> AsyncWebClient:
    """A Slack Web API client: on *token* in socket mode, on the relay in relay mode."""
    route = _route
    if route is None:
        # Looked up at call time, so a test that replaces the SDK class reaches it.
        from slack_sdk.web.async_client import AsyncWebClient as SdkAsyncWebClient

        return SdkAsyncWebClient(token=token, **proxy_kwargs(**kwargs))
    handlers = list(kwargs.pop("retry_handlers", None) or async_default_handlers())
    handlers.append(AsyncRateLimitErrorRetryHandler(max_retry_count=_RATE_LIMIT_RETRIES))
    return _RelayAsyncWebClient(route, retry_handlers=handlers, **kwargs)


def sync_web_client(token: str, **kwargs: Any) -> WebClient:
    """The blocking form of :func:`async_web_client`, for calls made off the loop."""
    route = _route
    if route is None:
        # Looked up at call time, so a test that replaces the SDK module reaches it.
        from slack_sdk.web import WebClient as SdkWebClient

        return SdkWebClient(token=token, **proxy_kwargs(**kwargs))
    handlers = list(kwargs.pop("retry_handlers", None) or default_retry_handlers())
    handlers.append(RateLimitErrorRetryHandler(max_retry_count=_RATE_LIMIT_RETRIES))
    return _RelayWebClient(route, retry_handlers=handlers, **kwargs)
