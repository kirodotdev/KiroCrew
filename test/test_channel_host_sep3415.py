"""SEP-3415 on the channel host: the real ``events/poll`` method, the tool as fallback.

The channel shim polls ``events/poll`` only when ``routing.core`` is on for
``channel_host`` and the server advertises the events extension (in ``initialize``,
else in a stateless ``server/discover``) and lists the name in ``events/list``; the
``events_poll`` tool otherwise, byte for byte as before. The shipped Slack and bot
messaging servers answer the method as their tool does.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import routing_core
from kiro_crew.channel_host import shim
from kiro_crew.channel_host.mcp_http import EVENTS_EXTENSION, McpHttpClient
from kiro_crew.config.service_sections import RoutingConfig


def _set_mode(monkeypatch: pytest.MonkeyPatch, core: str, fallback: tuple[str, ...] = ()) -> None:
    routing = RoutingConfig(core=core, fallback=list(fallback))
    monkeypatch.setattr(routing_core, "routing_of", lambda _cfg: routing)


def _event(cursor: int) -> dict[str, Any]:
    return {
        "eventId": f"chat:bot-main:{cursor}",
        "name": "message.received",
        "cursor": str(cursor),
        "data": {
            "channel_type": "chat",
            "conversation_id": "C1",
            "thread_id": "",
            "message_id": f"m{cursor}",
            "user_id": "U1",
            "text": f"hello {cursor}",
        },
    }


# -- SEP-3415 -----------------------------------------------------------------


class _SepClient:
    """A connection to a server that may advertise the events extension."""

    def __init__(self, advertises: bool = True, names: tuple[str, ...] = ("message.received",)):
        self.capabilities = {"extensions": {EVENTS_EXTENSION: {}}} if advertises else {}
        self.names = names
        self.asked: list[tuple[str, str, dict[str, Any]]] = []
        self.list_fails = False

    async def request(self, method: str, params: dict[str, Any], timeout: float = 30) -> Any:
        self.asked.append(("method", method, params))
        if method == "events/list":
            if self.list_fails:
                raise shim.ChannelServerError("no such method")
            return {"events": [{"name": n, "delivery": ["poll"]} for n in self.names]}
        return {"events": [], "cursor": "0", "_meta": {"stamp": 1}}

    async def call_tool(self, name: str, args: dict[str, Any], timeout: float) -> Any:
        self.asked.append(("tool", name, args))
        return {"events": [], "cursor": "0"}


def _sep_shim(tmp_path: Any) -> shim.EventsShim:
    store = shim.CursorStore(tmp_path / "c.json")

    async def take(_e: Any) -> bool:
        return True

    return shim.EventsShim("chat", "momo", lambda: "http://127.0.0.1:1/mcp", "k", store, take)


@pytest.mark.asyncio
async def test_the_method_is_polled_only_when_advertised_and_on(monkeypatch, tmp_path) -> None:
    _set_mode(monkeypatch, "on")
    s, client = _sep_shim(tmp_path), _SepClient(names=("message.received", shim.STOP_QUERY))
    s._methods = await s._method_names(client)
    assert s._methods == {"message.received", shim.STOP_QUERY}
    out = await s._poll(client, s.event_name, s.cursor, s.timeout_ms)
    assert out == {"events": [], "cursor": "0"}  # the envelope is no part of the answer
    assert client.asked[-1] == (
        "method",
        "events/poll",
        {"name": "message.received", "arguments": {"timeoutMs": 20_000}, "cursor": "0"},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "core, fallback, advertises, fails",
    [
        ("off", (), True, False),
        ("shadow", (), True, False),
        ("on", ("channel_host",), True, False),
        ("on", (), False, False),
        ("on", (), True, True),
    ],
)
async def test_the_tool_is_polled_otherwise(
    monkeypatch, tmp_path, core, fallback, advertises, fails
) -> None:
    _set_mode(monkeypatch, core, fallback)
    s, client = _sep_shim(tmp_path), _SepClient(advertises=advertises)
    client.list_fails = fails
    s._methods = await s._method_names(client)
    assert s._methods == frozenset()
    await s._poll(client, s.event_name, s.cursor, s.timeout_ms)
    assert client.asked[-1] == (
        "tool",
        "events_poll",
        {"name": "message.received", "cursor": "0", "timeoutMs": 20_000},
    )
    if core != "on" or not advertises:
        assert [a for a in client.asked if a[0] == "method"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("discovered", [True, False, None])
async def test_a_2025_handshake_asks_server_discover(monkeypatch, tmp_path, discovered) -> None:
    """The pinned server SDK leaves extensions out of a 2025 ``initialize``: the
    shim asks the stateless ``server/discover`` (None: it fails) before it decides."""
    _set_mode(monkeypatch, "on")
    s, client = _sep_shim(tmp_path), _SepClient(advertises=False)

    async def discover() -> dict[str, Any]:
        if discovered is None:
            raise shim.ChannelServerError("Method not found")
        return {"extensions": {EVENTS_EXTENSION: {}}} if discovered else {}

    client.discover = discover  # type: ignore[attr-defined]
    s._methods = await s._method_names(client)
    assert s._methods == ({"message.received"} if discovered else frozenset())


@pytest.mark.asyncio
async def test_a_name_the_server_does_not_list_keeps_the_tool(monkeypatch, tmp_path) -> None:
    _set_mode(monkeypatch, "on")
    s, client = _sep_shim(tmp_path), _SepClient(names=("message.received",))
    s._methods = await s._method_names(client)
    await s._poll(client, shim.STOP_QUERY, "3", 0)
    assert client.asked[-1][:2] == ("tool", "events_poll")


@pytest.mark.asyncio
async def test_a_vouched_poll_by_method_carries_its_nonce_and_checks_the_mac(
    monkeypatch, tmp_path
) -> None:
    _set_mode(monkeypatch, "on")
    secret = b"s" * 32
    s = _sep_shim(tmp_path)

    class Client(_SepClient):
        async def request(self, method: str, params: dict[str, Any], timeout: float = 30) -> Any:
            if method == "events/list":
                return await super().request(method, params, timeout)
            self.asked.append(("method", method, params))
            answer = {"events": [], "cursor": "0", "live": []}
            answer["mac"] = shim.answer_mac(secret, params["arguments"]["nonce"], answer)
            return answer

    client = Client()
    s._methods = await s._method_names(client)
    out = await s._poll_vouched(client, 1, secret)
    _kind, method, params = client.asked[-1]
    assert method == "events/poll" and set(params["arguments"]) == {"timeoutMs", "nonce"}
    assert callable(out["vouched"])


@pytest.mark.asyncio
async def test_run_decides_once_per_connection(monkeypatch, tmp_path) -> None:
    _set_mode(monkeypatch, "on")
    client = _SepClient()
    pages = iter([{"events": [_event(1)], "cursor": "1"}])

    async def request(method: str, params: dict[str, Any], timeout: float = 30) -> Any:
        client.asked.append(("method", method, params))
        if method == "events/list":
            return {"events": [{"name": "message.received"}]}
        return next(pages)

    client.request = request  # type: ignore[method-assign]

    class Connect:
        async def __aenter__(self) -> Any:
            return client

        async def __aexit__(self, *a: Any) -> None:
            return None

    store = shim.CursorStore(tmp_path / "c.json")

    async def take(_e: Any) -> bool:
        raise asyncio.CancelledError

    s = shim.EventsShim("chat", "momo", lambda: "u", "k", store, take)
    monkeypatch.setattr(s, "_connect", lambda: Connect())
    with pytest.raises(asyncio.CancelledError):
        await s.run()
    assert [a[1] for a in client.asked] == ["events/list", "events/poll"]


@pytest.mark.asyncio
async def test_the_http_client_advertises_the_extension_and_keeps_capabilities() -> None:
    client = McpHttpClient("http://127.0.0.1:1/mcp", "k")
    sent: list[tuple[str, dict[str, Any]]] = []

    async def request(method: str, params: dict[str, Any], timeout: float) -> dict[str, Any]:
        sent.append((method, params))
        return {"capabilities": {"extensions": {EVENTS_EXTENSION: {}}}}

    async def post(body: dict[str, Any], timeout: float) -> None:
        return None

    client._request = request  # type: ignore[method-assign]
    client._post = post  # type: ignore[method-assign]
    await client._initialize()
    assert sent[0][1]["capabilities"] == {"extensions": {EVENTS_EXTENSION: {}}}
    assert client.capabilities == {"extensions": {EVENTS_EXTENSION: {}}}
    assert await client.request("events/list", {}) == {
        "capabilities": {"extensions": {EVENTS_EXTENSION: {}}}
    }


# -- SEP-3415, server side ----------------------------------------------------


def _headers(key: str) -> SimpleNamespace:
    return SimpleNamespace(request=SimpleNamespace(headers={"authorization": f"Bearer {key}"}))


async def _method(mcp: Any, method: str, ctx: Any, params: dict[str, Any]) -> Any:
    entry = mcp._lowlevel_server.get_request_handler(method)
    assert entry is not None
    return await entry.handler(ctx, entry.params_type.model_validate(params))


async def _tool(mcp: Any, ctx: Any, **args: Any) -> Any:
    tool = mcp._tool_manager.get_tool("events_poll")
    return await tool.fn(ctx=SimpleNamespace(headers=ctx.request.headers), **args)


def _bot_messaging_server(tmp_path: Any) -> Any:
    import json

    from kirocrew_channel_bot_messaging.server import create_server

    return create_server(
        {
            "CHANNEL_STATE_DIR": str(tmp_path),
            "CHANNEL_ACTION_KEYS": json.dumps({"act": "momo"}),
            "CHANNEL_EVENT_KEYS": json.dumps({"ev": "momo"}),
        }
    )


def test_the_shipped_servers_advertise_the_events_extension(monkeypatch, tmp_path) -> None:
    from test_channel_host_slack_relay import _relay_server

    slack, _seen = _relay_server(monkeypatch, CHANNEL_EVENT_KEYS='{"ev": "momo"}')
    for mcp in (slack, _bot_messaging_server(tmp_path)):
        caps = mcp._lowlevel_server.get_capabilities()
        assert EVENTS_EXTENSION in (caps.extensions or {})
        assert mcp._tool_manager.get_tool("events_poll") is not None  # the fallback stays


@pytest.mark.asyncio
async def test_bot_messaging_answers_events_poll_as_its_tool(tmp_path) -> None:
    from mcp.shared.exceptions import MCPError

    mcp = _bot_messaging_server(tmp_path)
    ev = _headers("ev")
    listed = await _method(mcp, "events/list", ev, {})
    assert {"message.received", "message.stop"} <= {e["name"] for e in listed["events"]}
    for name in ("message.received", "message.stop", "*"):
        by_method = await _method(
            mcp, "events/poll", ev, {"name": name, "cursor": "0", "arguments": {"timeoutMs": 0}}
        )
        by_tool = await _tool(mcp, ev, name=name, cursor="0", timeoutMs=0)
        assert by_method == by_tool
    with pytest.raises(MCPError, match="not allowed"):
        await _method(mcp, "events/poll", _headers("act"), {"name": "message.received"})
    with pytest.raises(MCPError, match="not allowed"):
        await _method(mcp, "events/list", _headers("act"), {})
    with pytest.raises(MCPError, match="cursor must be a number"):
        await _method(mcp, "events/poll", ev, {"name": "message.received", "cursor": "x"})


@pytest.mark.asyncio
async def test_slack_answers_events_poll_as_its_tool(monkeypatch) -> None:
    from mcp.shared.exceptions import MCPError
    from test_channel_host_slack_relay import _relay_server

    mcp, _seen = _relay_server(monkeypatch, CHANNEL_EVENT_KEYS='{"ev": "momo"}')
    ev = _headers("ev")
    listed = await _method(mcp, "events/list", ev, {})
    assert [e["name"] for e in listed["events"]] == ["message.received", shim.STOP_QUERY]
    for name in ("message.received", shim.STOP_QUERY):
        by_method = await _method(
            mcp, "events/poll", ev, {"name": name, "cursor": "0", "arguments": {"timeoutMs": 0}}
        )
        by_tool = await _tool(mcp, ev, name=name, cursor="0", timeoutMs=0)
        assert by_method == by_tool
    with pytest.raises(MCPError, match="not for the model"):
        await _method(mcp, "events/poll", _headers("nobody"), {"name": "message.received"})
    with pytest.raises(MCPError, match="no event"):
        await _method(mcp, "events/poll", ev, {"name": "other", "arguments": {"timeoutMs": 0}})
