"""Bots' Slack channel servers over the Kiro relay (``channel_host.slack_relay``).

With ``slack.transport: relay`` a Bot's Slack entry holds no token and opens no
Socket Mode: the gateway hands it the relayed events of the channels its Bots
list and sends its calls on through the relay, on the host token it alone holds.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiohttp
import anyio
import pytest
from slack_sdk.web import WebClient

from kiro_crew.channel_host import boot
from kiro_crew.channel_host.host import ServerProcess
from kiro_crew.channel_host.private_line import MARK
from kiro_crew.channel_host.settings import BotSpec, ServerSpec
from kiro_crew.channel_host.slack_relay import (
    KEY_ENV,
    NOT_CLAIMED,
    URL_ENV,
    BotRelay,
    claims,
    without_own_app,
)
from kiro_crew.config.loader_config import KiroCrewConfig
from kiro_crew.relay_client import services
from kiro_crew.slack.events_inbound import SeenCache
from kiro_crew.slack.relay_inbound import SlackRelayDoor

TEAM = "T0TEAM"
HOST_TOKEN = "relay-host-token-never-in-a-child"


def _entry(name: str, convs: list[str], real: bool = True) -> ServerSpec:
    env = {"SLACK_BOT_TOKEN": f"secret://{name}-bot", "SLACK_APP_TOKEN": f"secret://{name}-app"}
    if real:
        env["CHANNEL_REAL"] = "1"
    return ServerSpec(
        name,
        (sys.executable, "-P", "-m", "kirocrew_channel_slack"),
        env,
        name,
        (BotSpec("momo", "dashboard:momo", ("U0OWNER",), allow_conversations=tuple(convs)),),
        "slack",
    )


class _Relay:
    """The relay mode Slack client (``web_api._RelayAsyncWebClient``) as a stub."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.retry_handlers: list[Any] = ["the relay client's own"]

    async def api_call(
        self, method: str, *, json: dict[str, Any] | None = None, data: dict[str, Any] | None = None
    ) -> Any:
        self.calls.append((method, {"json": json} if json is not None else {"form": data}))
        return SimpleNamespace(
            data={"ok": True, "ts": "9.9", "user_id": "UBOT", "team_id": TEAM},
            headers={"x-oauth-scopes": "chat:write,assistant:write", "x-other": "no"},
        )

    async def users_info(self, user: str) -> dict[str, Any]:
        return {"user": {"is_bot": user == "UOTHERBOT"}}


def _event(channel: str, ts: str = "1.1", text: str = "hi <@UBOT>") -> dict[str, Any]:
    return {
        "type": "event_callback",
        "team_id": TEAM,
        "event": {"type": "message", "user": "U0OWNER", "channel": channel, "ts": ts, "text": text},
    }


def _request(body: dict[str, Any], channel: str) -> services.ServiceRequest:
    return services.ServiceRequest(
        "slack", "POST", "/slack/events", f"svc:slack:{TEAM}:{channel}", json.dumps(body).encode()
    )


@pytest.fixture
def dispatched(monkeypatch: pytest.MonkeyPatch) -> list[tuple]:
    calls: list[tuple] = []

    async def dispatch_envelope(orch: Any, seen: Any, kind: str, payload: dict) -> None:
        calls.append((kind, payload))

    async def workspace_ok(self: Any) -> bool:
        return True

    monkeypatch.setattr("kiro_crew.slack.events.dispatch_envelope", dispatch_envelope)
    monkeypatch.setattr(SlackRelayDoor, "_workspace_validated", workspace_ok)
    return calls


def test_a_channel_is_a_bot_s_only_when_its_conversation_list_names_it() -> None:
    table = claims(
        [
            _entry("slack-momo", ["C0MOMO", "D0DM"]),
            # Every conversation on its own app; over the shared app, none.
            _entry("slack-empty", []),
            # A loopback stand-in is not real Slack: the relay never serves it.
            _entry("slack-fake", ["C0FAKE"], real=False),
            _entry("slack-late", ["C0MOMO", "C0LATE"]),
        ]
    )
    assert table == {"C0MOMO": "slack-momo", "C0LATE": "slack-late"}


@pytest.mark.asyncio
async def test_a_relayed_message_reaches_the_bot_that_lists_its_channel(
    tmp_path: Path, dispatched: list[tuple]
) -> None:
    relay = BotRelay(
        [_entry("slack-momo", ["C0MOMO"]), _entry("slack-kiki", ["C0KIKI"])],
        tmp_path,
        client=_Relay,
    )
    orch = SimpleNamespace(
        slack=object(), sessions=None, _handler_tasks=set(), _bot_slack_relay=relay
    )
    door = SlackRelayDoor(orch, SeenCache())
    assert await door(_request(_event("C0KIKI"), "C0KIKI")) == 200
    assert await door(_request(_event("C0BUILTIN"), "C0BUILTIN")) == 200
    await asyncio.gather(*orch._handler_tasks)

    kiki = relay.journals["slack-kiki"].rows
    assert [(r["kind"], r["body"]) for r in kiki] == [("events_api", _event("C0KIKI"))]
    assert relay.journals["slack-momo"].rows == []
    # The built-in Slack gets only the channel no Bot lists.
    assert [p["event"]["channel"] for _k, p in dispatched] == ["C0BUILTIN"]


@pytest.mark.asyncio
async def test_a_private_line_a_person_forwards_is_not_kept(
    tmp_path: Path, dispatched: list[tuple]
) -> None:
    """A Bot's shell can read the journal, which is where a relayed message goes first."""
    relay = BotRelay([_entry("slack-momo", ["C0MOMO"])], tmp_path, client=_Relay)
    door = SlackRelayDoor(
        SimpleNamespace(slack=object(), sessions=None, _bot_slack_relay=relay), SeenCache()
    )
    block = {"type": "section", "block_id": MARK, "text": {"type": "mrkdwn", "text": "one-time"}}
    forward = {"is_share": True, "message_blocks": [{"message": {"blocks": [block]}}]}
    body, other = _event("C0MOMO", text="look"), {"text": "a link's preview"}
    body["event"]["attachments"] = [forward, other]
    assert await door(_request(body, "C0MOMO")) == 200

    (row,) = relay.journals["slack-momo"].path.read_text("utf-8").splitlines()
    body["event"]["attachments"] = [other]
    assert json.loads(row)["body"] == body


@pytest.mark.asyncio
async def test_without_a_bot_relay_every_event_goes_to_the_built_in_slack(
    dispatched: list[tuple],
) -> None:
    orch = SimpleNamespace(slack=object(), sessions=None, _handler_tasks=set())
    assert await SlackRelayDoor(orch, SeenCache())(_request(_event("C0MOMO"), "C0MOMO")) == 200
    await asyncio.gather(*orch._handler_tasks)
    assert [p["event"]["channel"] for _k, p in dispatched] == ["C0MOMO"]


@pytest.mark.asyncio
async def test_a_bot_s_channel_is_held_until_the_channel_host_has_started(
    monkeypatch: pytest.MonkeyPatch, dispatched: list[tuple]
) -> None:
    specs = [_entry("slack-momo", ["C0MOMO"])]
    monkeypatch.setattr("kiro_crew.channel_host.settings.parse_servers", lambda cfg: specs)
    orch = SimpleNamespace(
        slack=object(),
        sessions=None,
        _handler_tasks=set(),
        _slack_transport="relay",
        _cfg=SimpleNamespace(channel_servers=SimpleNamespace(servers={})),
    )
    door = SlackRelayDoor(orch, SeenCache())
    # The door is open before the channel host has built the Bots' relay: a Bot's
    # channel is refused, so the relay has Slack send it again, never routed here.
    assert await door(_request(_event("C0MOMO"), "C0MOMO")) == 503
    assert await door(_request(_event("C0BUILTIN", ts="1.2"), "C0BUILTIN")) == 200
    await asyncio.gather(*orch._handler_tasks)
    assert [p["event"]["channel"] for _k, p in dispatched] == ["C0BUILTIN"]
    # Once the channel host has started, with no Bot relay (say, the entry is denied),
    # the channel is the built-in Slack's again.
    orch._bot_slack_settled = True
    assert await door(_request(_event("C0MOMO", ts="1.3"), "C0MOMO")) == 200
    await asyncio.gather(*orch._handler_tasks)
    assert [p["event"]["channel"] for _k, p in dispatched] == ["C0BUILTIN", "C0MOMO"]


@pytest.mark.asyncio
async def test_stopping_the_channel_host_holds_its_bot_channels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dispatched: list[tuple]
) -> None:
    specs = [_entry("slack-momo", ["C0MOMO"])]
    monkeypatch.setattr("kiro_crew.channel_host.settings.parse_servers", lambda cfg: specs)
    orch = SimpleNamespace(
        slack=object(),
        sessions=None,
        _handler_tasks=set(),
        _slack_transport="relay",
        _cfg=SimpleNamespace(channel_servers=SimpleNamespace(servers={})),
        _bot_slack_relay=BotRelay(specs, tmp_path, client=_Relay),
        _bot_slack_settled=True,
    )
    door = SlackRelayDoor(orch, SeenCache())
    await boot.stop_channel_host(orch)
    await boot.stop_channel_host(orch)
    assert orch._bot_slack_relay is None
    assert await door(_request(_event("C0MOMO"), "C0MOMO")) == 503
    assert await door(_request(_event("C0BUILTIN", ts="1.2"), "C0BUILTIN")) == 200
    await asyncio.wait_for(asyncio.gather(*orch._handler_tasks), 30)
    assert [p["event"]["channel"] for _k, p in dispatched] == ["C0BUILTIN"]


@pytest.mark.asyncio
async def test_the_door_sends_only_a_bot_s_own_channels_on_through_the_relay(
    tmp_path: Path,
) -> None:
    stub = _Relay()
    relay = BotRelay(
        [_entry("slack-momo", ["C0MOMO"]), _entry("slack-kiki", ["C0KIKI"])],
        tmp_path,
        client=lambda: stub,
    )
    await relay.start()
    try:
        url = relay.url
        assert url.startswith("http://127.0.0.1:")
        momo = {"Authorization": f"Bearer {relay.keys['slack-momo']}"}
        async with aiohttp.ClientSession() as http:

            async def call(method: str, body: dict, headers: dict) -> tuple[int, dict, Any]:
                async with http.post(url + method, json=body, headers=headers) as r:
                    return r.status, await r.json(), r.headers

            for bad in ({}, {"Authorization": "Bearer not-a-key"}):
                status, data, _h = await call("chat.postMessage", {"channel": "C0MOMO"}, bad)
                assert status == 401 and data["error"] == "invalid_auth"
            # The raw byte 0xFF as aiohttp delivers it: no key, never a raise.
            assert relay._server_of("Bearer a\udcffb") is None
            # Another Bot's channel, or one no Bot lists: refused here, never sent.
            for channel in ("C0KIKI", "C0BUILTIN", "D0DM"):
                _s, data, _h = await call("chat.postMessage", {"channel": channel}, momo)
                assert data == {"ok": False, "error": NOT_CLAIMED}
            _s, data, _h = await call("agents.sessions.setStatus", {"channel_id": "C0KIKI"}, momo)
            assert data["error"] == NOT_CLAIMED
            assert stub.calls == []

            _s, data, _h = await call(
                "chat.postMessage", {"channel": "C0MOMO", "text": "hello"}, momo
            )
            assert data["ts"] == "9.9"
            _s, data, headers = await call("auth.test", {}, momo)
            # Its own channel: the relay checks it against one bound to this Crew.
            assert stub.calls[-1] == ("auth.test", {"json": {"channel": "C0MOMO"}})
            # Both channel fields must be its own.
            _s, data2, _h = await call(
                "assistant.threads.setStatus", {"channel": "C0MOMO", "channel_id": "C0KIKI"}, momo
            )
            assert data2["error"] == NOT_CLAIMED
            status, data3, _h = await call("chat.postMessage", {"channel": ["C0MOMO"]}, momo)
            assert (status, data3["error"]) == (200, NOT_CLAIMED)
            # The scope header set_session_status reads; nothing else of the relay's.
            assert headers.get("x-oauth-scopes") == "chat:write,assistant:write"
            assert "x-other" not in headers
        # The server's own client (a form body for the history calls) reaches it too.
        web = WebClient(token=relay.keys["slack-momo"], base_url=url)
        r = await asyncio.to_thread(
            web.api_call, "conversations.history", data={"channel": "C0MOMO", "limit": "5"}
        )
        assert r["ok"] is True
        assert [m for m, _b in stub.calls] == [
            "chat.postMessage",
            "auth.test",
            "conversations.history",
        ]
        # Sent on as the form it came as; Slack reads history arguments from a form only.
        assert stub.calls[2][1] == {"form": {"channel": "C0MOMO", "limit": "5"}}
        # A 429 goes back to the server, which asks the posting policy before a resend.
        assert stub.retry_handlers == []
    finally:
        await relay.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("named,second_ok", [(False, True), (False, False), (True, True)])
@pytest.mark.parametrize("raises", [False, True])
async def test_no_channel_call_tries_claimed_channels_in_sorted_order(
    tmp_path: Path, named: bool, second_ok: bool, raises: bool
) -> None:
    class StaleRelay(_Relay):
        async def api_call(self, method: str, **kwargs: Any) -> Any:
            response = await super().api_call(method, **kwargs)
            channel = kwargs["json"]["channel"]
            if channel == "C0A" or not second_ok:
                response.data = {"ok": False, "error": channel}
                if raises:
                    from slack_sdk.errors import SlackApiError

                    response.status_code = 403
                    raise SlackApiError("channel refused", response)
            return response

    stub = StaleRelay()
    relay = BotRelay([_entry("slack-momo", ["C0B", "C0A"])], tmp_path, client=lambda: stub)
    await relay.start()
    try:
        headers = {"Authorization": f"Bearer {relay.keys['slack-momo']}"}
        async with aiohttp.ClientSession() as http:
            async with http.post(
                relay.url + "auth.test",
                json={"channel": "C0A"} if named else {},
                headers=headers,
            ) as r:
                data = await r.json()
        assert stub.calls == [
            ("auth.test", {"json": {"channel": channel}})
            for channel in (["C0A"] if named else ["C0A", "C0B"])
        ]
        if named or not second_ok:
            assert data == {"ok": False, "error": "C0A" if named else "C0B"}
        else:
            assert data["ok"] is True and data["team_id"] == TEAM
    finally:
        await relay.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error,retryable",
    [
        (aiohttp.ClientConnectionError, True),
        (ConnectionError, True),
        (TimeoutError, False),
        (aiohttp.ServerTimeoutError, False),
        (RuntimeError, False),
    ],
)
async def test_relay_connection_errors_use_the_servers_retryable_error(
    tmp_path: Path, error: type[Exception], retryable: bool
) -> None:
    from kirocrew_channel_slack.server import _CONNECTION_ERRORS

    class BrokenRelay(_Relay):
        async def api_call(self, method: str, **kwargs: Any) -> Any:
            raise error("upstream unavailable")

    relay = BotRelay([_entry("slack-momo", ["C0MOMO"])], tmp_path, client=BrokenRelay)
    await relay.start()
    try:
        headers = {"Authorization": f"Bearer {relay.keys['slack-momo']}"}
        async with aiohttp.ClientSession() as http:
            async with http.post(
                relay.url + "chat.postMessage", json={"channel": "C0MOMO"}, headers=headers
            ) as r:
                data = await r.json()
        assert data["ok"] is False
        if retryable:
            assert data["error"] in _CONNECTION_ERRORS
        else:
            assert data["error"] == "relay_call_failed"
    finally:
        await relay.stop()


class _LimitedRelay(_Relay):
    async def api_call(self, method: str, **_kw: Any) -> Any:
        from slack_sdk.errors import SlackApiError
        from slack_sdk.web import SlackResponse

        await super().api_call(method, **_kw)
        response = SlackResponse(
            client=None,
            http_verb="POST",
            api_url=method,
            req_args={},
            data={"ok": False, "error": "ratelimited"},
            headers={"Retry-After": "7"},
            status_code=429,
        )
        raise SlackApiError("ratelimited", response)


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["chat.postMessage", "auth.test"])
async def test_a_relay_429_reaches_the_server_with_its_retry_after(
    tmp_path: Path, method: str
) -> None:
    stub = _LimitedRelay()
    relay = BotRelay([_entry("slack-momo", ["C0MOMO", "C0OTHER"])], tmp_path, client=lambda: stub)
    await relay.start()
    try:
        momo = {"Authorization": f"Bearer {relay.keys['slack-momo']}"}
        async with aiohttp.ClientSession() as http:
            async with http.post(
                relay.url + method,
                json={"channel": "C0MOMO"} if method == "chat.postMessage" else {},
                headers=momo,
            ) as r:
                status, data, after = r.status, await r.json(), r.headers.get("Retry-After")
        assert (status, data["error"], after) == (429, "ratelimited", "7")
        assert stub.calls == [(method, {"json": {"channel": "C0MOMO"}})]
    finally:
        await relay.stop()


@pytest.mark.asyncio
async def test_only_a_row_taken_from_the_relay_in_this_run_is_live(tmp_path: Path) -> None:
    relay = BotRelay([_entry("slack-momo", ["C0MOMO"])], tmp_path, client=_Relay)
    await relay.take("events_api", _event("C0MOMO"), "C0MOMO")
    await relay.start()
    try:
        headers = {"Authorization": f"Bearer {relay.keys['slack-momo']}"}
        async with aiohttp.ClientSession() as http:
            body = {"offset": 1, "timeout_s": 0}
            async with http.post(relay.url + "events.poll", json=body, headers=headers) as r:
                updates = (await r.json())["updates"]
        assert [(u["update_id"], u["live"]) for u in updates] == [(1, True)]
    finally:
        await relay.stop()
    # A gateway restart reads the row back from the file: not one it took itself.
    again = BotRelay([_entry("slack-momo", ["C0MOMO"])], tmp_path, client=_Relay)
    rows = await again.journals["slack-momo"].fetch(1, 0)
    assert [(r["update_id"], r["live"]) for r in rows] == [(1, False)]
    await again.take("events_api", _event("C0MOMO", ts="2.2"), "C0MOMO")
    rows = await again.journals["slack-momo"].fetch(1, 0)
    assert [(r["update_id"], r["live"]) for r in rows] == [(1, False), (2, True)]


def test_the_server_gets_the_door_and_neither_the_bot_s_nor_the_host_s_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.relay_client.token_source import HostCredential

    monkeypatch.setattr(services, "host_credential", lambda: HostCredential(token=HOST_TOKEN))
    spec = _entry("slack-momo", ["C0MOMO"])
    relay = BotRelay([spec], tmp_path, client=_Relay)
    resolved: list[dict[str, str]] = []

    def resolve(env: dict[str, str]) -> dict[str, str]:
        resolved.append(dict(env))
        return {k: v.replace("secret://", "xox-") for k, v in env.items()}

    proc = ServerProcess(
        without_own_app(spec), tmp_path, resolve, host_env=relay.env_for("slack-momo")
    )
    env = proc._child_env()
    # The vault is never asked for the Bot's own tokens.
    assert resolved == [{"CHANNEL_REAL": "1"}]
    assert env[URL_ENV] == relay.url and env[KEY_ENV] == relay.keys["slack-momo"]
    assert not {"SLACK_BOT_TOKEN", "SLACK_APP_TOKEN"} & set(env)
    assert HOST_TOKEN not in json.dumps(env)


class _Host:
    """``ChannelHost`` as a recorder: what the boot would run."""

    made: list[dict[str, Any]] = []

    def __init__(self, specs: list[ServerSpec], *args: Any, **kwargs: Any) -> None:
        _Host.made.append({"specs": specs, "host_env": kwargs.get("host_env")})

    async def run(self) -> None:
        await asyncio.Event().wait()


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["relay", "socket"])
async def test_the_boot_runs_a_slack_entry_over_the_relay_only_in_relay_mode(
    transport: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_bot_messaging(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(
        "kiro_crew.channel_host.bot_messaging_boot.start_bot_messaging", no_bot_messaging
    )
    monkeypatch.setattr("kiro_crew.channel_host.host.ChannelHost", _Host)
    _Host.made = []
    cfg = KiroCrewConfig()
    cfg.dashboard.feature_previews = {"slack_v2": True, "mcp_events": True}
    cfg.channel_servers.servers = {
        "slack-momo": {
            # An absolute path on every OS: the entry parser skips a relative one.
            "command": [sys.executable, "-P", "-m", "kirocrew_channel_slack"],
            "env": {
                "CHANNEL_REAL": "1",
                "SLACK_BOT_TOKEN": "secret://bot",
                "SLACK_APP_TOKEN": "secret://app",
            },
            "channel_type": "slack",
            "bots": {"momo": {"session": "dashboard:momo", "allow_conversations": ["C0MOMO"]}},
        }
    }
    orch = SimpleNamespace(
        _cfg=cfg,
        _channel_host_task=None,
        dashboard_state=None,
        _slack_enabled=True,
        _slack_transport=transport,
    )
    await boot.start_channel_host(orch, lambda member: True)
    try:
        [made] = _Host.made
        env = made["specs"][0].env
        relay = getattr(orch, "_bot_slack_relay", None)
        if transport == "relay":
            assert env == {"CHANNEL_REAL": "1"}
            assert relay is not None and relay.claims == {"C0MOMO": "slack-momo"}
            assert made["host_env"] == {"slack-momo": relay.env_for("slack-momo")}
        else:
            # Relay off: the entry runs exactly as written, on its own app.
            assert env == cfg.channel_servers.servers["slack-momo"]["env"]
            assert relay is None and made["host_env"] is None
    finally:
        await boot.stop_channel_host(orch)
    assert getattr(orch, "_bot_slack_relay", None) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["relay", "socket"])
async def test_disabled_builtin_slack_never_starts_a_relay_entry_on_its_own_app(
    transport: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from unittest.mock import AsyncMock

    monkeypatch.setattr(
        "kiro_crew.channel_host.bot_messaging_boot.start_bot_messaging", AsyncMock()
    )
    monkeypatch.setattr("kiro_crew.channel_host.host.ChannelHost", _Host)
    monkeypatch.setattr(_Host, "made", [])
    specs = [_entry("slack-momo", ["C0MOMO"]), _entry("slack-fake", [], real=False)]
    monkeypatch.setattr("kiro_crew.channel_host.settings.parse_servers", lambda cfg: specs)
    cfg = KiroCrewConfig()
    cfg.dashboard.feature_previews = {"slack_v2": True, "mcp_events": True}
    orch = SimpleNamespace(
        _cfg=cfg,
        _channel_host_task=None,
        dashboard_state=None,
        _slack_enabled=False,
        _slack_transport=transport,
    )
    try:
        await boot.start_channel_host(orch, lambda member: True)
        [made] = _Host.made
        assert made["specs"] == (specs[1:] if transport == "relay" else specs)
        assert made["host_env"] is None
        assert getattr(orch, "_bot_slack_relay", None) is None
        if transport == "relay":
            assert "slack-momo" in caplog.text
            assert "relay's Slack is not running" in caplog.text
    finally:
        await boot.stop_channel_host(orch)


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["relay", "socket"])
async def test_boot_skips_a_relay_entry_that_claims_no_channel(
    transport: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from unittest.mock import AsyncMock

    monkeypatch.setattr(
        "kiro_crew.channel_host.bot_messaging_boot.start_bot_messaging", AsyncMock()
    )
    monkeypatch.setattr("kiro_crew.channel_host.host.ChannelHost", _Host)
    monkeypatch.setattr(_Host, "made", [])
    specs = [_entry("slack-momo", ["C0MOMO"]), _entry("slack-empty", [])]
    monkeypatch.setattr("kiro_crew.channel_host.settings.parse_servers", lambda cfg: specs)
    cfg = KiroCrewConfig()
    cfg.dashboard.feature_previews = {"slack_v2": True, "mcp_events": True}
    orch = SimpleNamespace(
        _cfg=cfg,
        _channel_host_task=None,
        dashboard_state=None,
        _slack_enabled=True,
        _slack_transport=transport,
    )
    try:
        await boot.start_channel_host(orch, lambda member: True)
        [made] = _Host.made
        assert [s.name for s in made["specs"]] == (
            ["slack-momo"] if transport == "relay" else ["slack-momo", "slack-empty"]
        )
        if transport == "relay":
            assert "slack-empty" in caplog.text
            assert "claims no channel over the relay" in caplog.text
    finally:
        await boot.stop_channel_host(orch)


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["relay", "socket"])
async def test_a_token_less_entry_runs_over_the_relay_and_never_on_socket_mode(
    transport: str, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from dataclasses import replace
    from unittest.mock import AsyncMock

    monkeypatch.setattr(
        "kiro_crew.channel_host.bot_messaging_boot.start_bot_messaging", AsyncMock()
    )
    monkeypatch.setattr("kiro_crew.channel_host.host.ChannelHost", _Host)
    monkeypatch.setattr(_Host, "made", [])
    from kiro_crew.bot_channels import MANAGED_BY

    # As the Bots page saves one over the relay: no token reference at all.
    bare = replace(_entry("slack-bare", ["C0BARE"]), env={"CHANNEL_REAL": "1"})
    # A hand-written entry whose launcher loads its tokens some other way.
    hand = replace(_entry("slack-hand", ["C0HAND"]), env={"CHANNEL_REAL": "1"})
    specs = [_entry("slack-momo", ["C0MOMO"]), bare, hand]
    monkeypatch.setattr("kiro_crew.channel_host.settings.parse_servers", lambda cfg: specs)
    cfg = KiroCrewConfig()
    cfg.channel_servers.servers = {
        "slack-bare": {"managed_by": MANAGED_BY},
        "slack-hand": {"command": ["/opt/slack-launcher"]},
    }
    cfg.dashboard.feature_previews = {"slack_v2": True, "mcp_events": True}
    orch = SimpleNamespace(
        _cfg=cfg,
        _channel_host_task=None,
        dashboard_state=None,
        _slack_enabled=True,
        _slack_transport=transport,
    )
    try:
        await boot.start_channel_host(orch, lambda member: True)
        [made] = _Host.made
        names = [s.name for s in made["specs"]]
        if transport == "relay":
            assert names == ["slack-momo", "slack-bare", "slack-hand"]
        else:
            assert names == ["slack-momo", "slack-hand"]
            assert "not starting slack-bare: no Slack bot and app token" in caplog.text
    finally:
        await boot.stop_channel_host(orch)


def test_an_own_app_is_both_tokens_or_an_env_file() -> None:
    from dataclasses import replace

    from kiro_crew.channel_host.slack_relay import lacks_own_app

    spec = _entry("slack-momo", ["C0MOMO"])
    assert not lacks_own_app(spec)
    one = {"CHANNEL_REAL": "1", "SLACK_BOT_TOKEN": "secret://b"}
    assert lacks_own_app(replace(spec, env=one))
    assert not lacks_own_app(replace(spec, env={**one, "SLACK_ENV_FILE": "/x"}))
    # A fake-Slack entry (no CHANNEL_REAL) is not a real one: its own rules apply.
    assert not lacks_own_app(replace(_entry("slack-fake", [], real=False), env={}))


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["relay", "socket"])
async def test_a_bot_with_no_conversations_is_not_run_over_the_relay(
    transport: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace
    from unittest.mock import AsyncMock

    monkeypatch.setattr(
        "kiro_crew.channel_host.bot_messaging_boot.start_bot_messaging", AsyncMock()
    )
    monkeypatch.setattr("kiro_crew.channel_host.host.ChannelHost", _Host)
    monkeypatch.setattr(_Host, "made", [])
    base = _entry("slack-momo", ["C0MOMO"])
    # Two Bots on one entry: only the first lists a channel.
    quiet = BotSpec("kiki", "dashboard:kiki", ("U0OWNER",), allow_conversations=())
    specs = [replace(base, bots=(*base.bots, quiet))]
    monkeypatch.setattr("kiro_crew.channel_host.settings.parse_servers", lambda cfg: specs)
    cfg = KiroCrewConfig()
    cfg.dashboard.feature_previews = {"slack_v2": True, "mcp_events": True}
    orch = SimpleNamespace(
        _cfg=cfg,
        _channel_host_task=None,
        dashboard_state=None,
        _slack_enabled=True,
        _slack_transport=transport,
    )
    try:
        await boot.start_channel_host(orch, lambda member: True)
        [made] = _Host.made
        bots = [b.name for b in made["specs"][0].bots]
        # On its own app an empty list is every conversation; over the relay, none.
        assert bots == (["momo"] if transport == "relay" else ["momo", "kiki"])
    finally:
        await boot.stop_channel_host(orch)


def _relay_server(monkeypatch: pytest.MonkeyPatch, **env: str) -> Any:
    from kirocrew_channel_kit.posture import PostureGate
    from kirocrew_channel_slack import relay_feed, server, socket_feed

    seen: list[str] = []

    class Feed(relay_feed.RelayFeed):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            seen.append("relay feed")
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(relay_feed, "RelayFeed", Feed)

    def no_socket(*_a: Any, **_k: Any) -> None:
        raise AssertionError("no Socket Mode over the relay")

    monkeypatch.setattr(socket_feed, "SocketModeClient", no_socket)
    monkeypatch.setattr(PostureGate, "admit_account", lambda self, ids: True)
    monkeypatch.setattr(PostureGate, "exit_when_account_revoked", lambda self: None)

    def auth_test(self: WebClient, **_k: Any) -> Any:
        seen.append(f"{self.base_url} {self.token}")
        return SimpleNamespace(
            get={"user_id": "UBOT", "team_id": TEAM}.get, headers={"x-oauth-scopes": ""}
        )

    monkeypatch.setattr(WebClient, "auth_test", auth_test)
    base = {
        "CHANNEL_REAL": "1",
        "CHANNEL_TYPE": "slack",
        "CHANNEL_SLACK_RELAY_URL": "http://127.0.0.1:9/api/",
        "CHANNEL_SLACK_RELAY_KEY": "door-key",
    }
    return server.create_server({**base, **env}), seen


def test_a_relay_mode_server_needs_no_slack_token_and_has_no_file_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mcp, seen = _relay_server(monkeypatch)
    assert seen == ["http://127.0.0.1:9/api/ door-key", "relay feed"]
    names = {t.name for t in mcp._tool_manager.list_tools()}
    assert {"send_message", "reply_in_thread"} <= names and "events_poll" not in names
    assert not {"upload_file", "download_file", "search"} & names
    assert "cannot be fetched or sent" in (mcp.instructions or "")


def test_a_relay_door_must_be_loopback_and_the_entry_real(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(SystemExit, match="loopback"):
        _relay_server(monkeypatch, CHANNEL_SLACK_RELAY_URL="https://slack.com/api/")
    with pytest.raises(SystemExit, match="CHANNEL_REAL"):
        _relay_server(monkeypatch, CHANNEL_REAL="")


def _feed(tmp_path: Path) -> Any:
    from kirocrew_channel_slack.relay_feed import RelayFeed

    async def call(method: str, **body: Any) -> dict[str, Any]:
        raise AssertionError("not polled here")

    # Name lookups go to a closed loopback port, never to slack.com.
    web = WebClient(base_url="http://127.0.0.1:9/api/")
    return RelayFeed(call, web, "UBOT", tmp_path / "socket-journal.jsonl", 0, team_id=TEAM)


@pytest.mark.parametrize("sync_fails", [False, True])
def test_relay_feed_syncs_a_new_journal_directory_before_accepting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sync_fails: bool
) -> None:
    feed = _feed(tmp_path)
    calls: list[Path] = []

    def sync(directory: Path) -> None:
        calls.append(directory)
        if sync_fails:
            raise OSError("directory sync failed")

    monkeypatch.setattr("kiro_crew.atomic_write.fsync_dir", sync)
    if sync_fails:
        with pytest.raises(OSError, match="directory sync failed"):
            feed.take("first", {"text": "first"}, "relay")
        assert feed.journal.read_bytes() == b""
        assert feed.seq == 0 and feed._rows == []
        # The empty file now exists, yet its name is still owed a sync.
        sync_fails = False
        assert feed.take("first", {"text": "first"}, "relay")
        assert feed.take("second", {"text": "second"}, "relay")
        assert calls == [feed.journal.parent, feed.journal.parent]
    else:
        assert feed.take("first", {"text": "first"}, "relay")
        assert feed.take("second", {"text": "second"}, "relay")
        assert calls == [feed.journal.parent]


@pytest.mark.parametrize("existing", [False, True])
def test_relay_feed_cuts_a_failed_append_before_the_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, existing: bool
) -> None:
    from kirocrew_channel_slack import socket_feed

    feed = _feed(tmp_path)
    if existing:
        assert feed.take("kept", {"text": "kept"}, "relay")
    saved = feed.journal.read_bytes() if existing else b""
    fsync = socket_feed.os.fsync
    failed = False

    def fail_once(fd: int) -> None:
        nonlocal failed
        if not failed:
            failed = True
            raise OSError("fsync failed")
        fsync(fd)

    with monkeypatch.context() as patch:
        patch.setattr(socket_feed.os, "fsync", fail_once)
        with pytest.raises(OSError, match="fsync failed"):
            feed.take("first", {"text": "first"}, "relay")
        assert feed.journal.read_bytes() == saved
        assert feed.take("second", {"text": "second"}, "relay")
    disk = [json.loads(line) for line in feed.journal.read_bytes().splitlines()]
    rows = anyio.run(_feed(tmp_path).fetch, 1)
    expected = ["kept", "second"] if existing else ["second"]
    assert [r["message"]["text"] for r in disk] == expected
    assert [r["message"]["text"] for r in rows] == expected
    assert [r["update_id"] for r in rows] == list(range(1, len(expected) + 1))


@pytest.mark.parametrize("rollback_failures", [1, 2])
@pytest.mark.parametrize("compact", [False, True])
def test_relay_feed_retries_failed_rollback_before_another_append(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rollback_failures: int, compact: bool
) -> None:
    from contextlib import contextmanager
    from unittest.mock import Mock

    from kirocrew_channel_slack import socket_feed

    feed = _feed(tmp_path)
    open_append = socket_feed.open_append_nofollow
    truncates = 0

    @contextmanager
    def fail_rollback(path: Path) -> Any:
        nonlocal truncates
        with open_append(path) as fh:
            truncate = fh.truncate

            def truncate_once(size: int) -> int:
                nonlocal truncates
                truncates += 1
                if truncates <= rollback_failures:
                    raise OSError("truncate failed")
                return truncate(size)

            monkeypatch.setattr(fh, "truncate", truncate_once)
            yield fh

    with monkeypatch.context() as patch:
        patch.setattr(socket_feed, "open_append_nofollow", fail_rollback)
        fake_os = SimpleNamespace(**vars(socket_feed.os))
        fake_os.fsync = Mock(side_effect=[OSError("fsync failed"), None])
        patch.setattr(socket_feed, "os", fake_os)
        with pytest.raises(OSError, match="fsync failed"):
            feed.take("first", {"text": "first"}, "relay")
        pending = feed.journal.read_bytes()
        assert pending
        if compact:
            # A replacement must not invalidate the remembered rollback offset.
            feed._compact(1)
            assert feed.journal.read_bytes() == pending
        if rollback_failures == 2:
            with pytest.raises(OSError, match="truncate failed"):
                feed.take("second", {"text": "second"}, "relay")
            assert feed.journal.read_bytes() == pending
        assert feed.take("second", {"text": "second"}, "relay")
    assert truncates == rollback_failures + 1
    disk = [json.loads(line) for line in feed.journal.read_bytes().splitlines()]
    rows = anyio.run(_feed(tmp_path).fetch, 1)
    assert [(r["update_id"], r["message"]["text"]) for r in disk] == [(1, "second")]
    assert [(r["update_id"], r["message"]["text"]) for r in rows] == [(1, "second")]


@pytest.mark.parametrize("sync_fails", [False, True])
def test_relay_feed_compaction_syncs_the_file_then_its_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sync_fails: bool
) -> None:
    from kiro_crew import atomic_write

    feed = _feed(tmp_path)
    assert feed.take("kept", {"text": "kept"}, "relay")
    calls: list[tuple[str, Any]] = []
    write = atomic_write.atomic_write

    def record_write(path: Path, content: Any, **kwargs: Any) -> None:
        if path == feed.journal:
            calls.append(("file", kwargs.get("fsync")))
        write(path, content, **kwargs)

    def record_sync(path: Path) -> None:
        calls.append(("directory", path))
        if sync_fails:
            raise OSError("directory sync failed")

    monkeypatch.setattr(atomic_write, "atomic_write", record_write)
    monkeypatch.setattr(atomic_write, "fsync_dir", record_sync)
    # The replacement is in place either way: a failing sync never stops the inbox.
    feed._compact(1)
    assert calls == [("file", True), ("directory", feed.journal.parent)]
    # A failed sync is owed: the next append syncs the name before it succeeds.
    owed = sync_fails
    calls.clear()
    sync_fails = False
    assert feed.take("next", {"text": "next"}, "relay")
    assert calls == ([("directory", feed.journal.parent)] if owed else [])


def test_a_failed_child_compaction_keeps_the_rows_and_does_not_raise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import atomic_write

    feed = _feed(tmp_path)
    assert feed.take("kept", {"text": "kept"}, "relay")
    saved = feed.journal.read_bytes()
    rows, keys = list(feed._rows), list(feed._keys)

    write = atomic_write.atomic_write

    def fail(path: Path, content: Any, **kwargs: Any) -> None:
        if path == feed.journal:
            raise OSError("no space left")
        write(path, content, **kwargs)

    monkeypatch.setattr(atomic_write, "atomic_write", fail)
    feed._compact(10**9)
    assert feed.journal.read_bytes() == saved
    assert feed._rows == rows and list(feed._keys) == keys


def test_a_failed_marks_write_keeps_the_rows_and_does_not_raise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    feed = _feed(tmp_path)
    assert feed.take("kept", {"text": "kept"}, "relay")
    saved = feed.journal.read_bytes()
    rows, keys = list(feed._rows), list(feed._keys)

    def fail() -> None:
        raise OSError("no space left")

    monkeypatch.setattr(feed, "_save_marks", fail)
    feed._compact(10**9)
    assert feed.journal.read_bytes() == saved
    assert feed._rows == rows and list(feed._keys) == keys


@pytest.mark.asyncio
async def test_a_failed_inbox_save_asks_for_the_page_again_and_keeps_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import atomic_write
    from kiro_crew.testing.wait import async_wait_until
    from kirocrew_channel_kit import inbox as inbox_module
    from kirocrew_channel_kit.inbox import Inbox

    row = {
        "update_id": 1,
        "message": {"user": "U0OWNER", "conversation": "C0MOMO", "text": "hi", "ts": "1.0"},
    }
    asked: list[int] = []
    more = asyncio.Event()

    async def fetch(offset: int) -> list[dict[str, Any]]:
        asked.append(offset)
        if offset <= 1:
            return [row]
        await more.wait()
        return []

    write, failed = atomic_write.atomic_write, []

    def fail_once(path: Path, content: Any, **kwargs: Any) -> None:
        if not failed:
            failed.append(path)
            raise OSError("I/O error")
        write(path, content, **kwargs)

    async def no_wait(_s: float) -> None:
        await asyncio.sleep(0)

    monkeypatch.setattr(atomic_write, "atomic_write", fail_once)
    monkeypatch.setattr(inbox_module.anyio, "sleep", no_wait)
    inbox = Inbox("slack", "T0TEAM", fetch, {"momo": ["U0OWNER"]}, tmp_path / "inbox.json")
    task = asyncio.create_task(inbox.run())
    try:
        await async_wait_until(lambda: 2 in asked)
        # The failed save was undone, the same page asked for again, then kept.
        assert failed and asked[:2] == [1, 1]
        assert inbox.fetched == 1 and len(inbox.events) == 1
        assert json.loads((tmp_path / "inbox.json").read_bytes())["fetched"] == 1
    finally:
        task.cancel()
        more.set()
        await asyncio.gather(task, return_exceptions=True)


def test_the_inbox_state_is_synced_before_the_feed_may_drop_its_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import atomic_write
    from kirocrew_channel_kit.inbox import Inbox

    seen: list[Any] = []
    write = atomic_write.atomic_write

    def record(path: Path, content: Any, **kwargs: Any) -> None:
        seen.append(kwargs.get("fsync"))
        write(path, content, **kwargs)

    async def no_fetch(offset: int) -> list[dict[str, Any]]:
        return []

    inbox = Inbox("slack", "T0TEAM", no_fetch, {"momo": ["U0OWNER"]}, tmp_path / "inbox.json")
    monkeypatch.setattr(atomic_write, "atomic_write", record)
    inbox._save()
    assert seen == [True]


@pytest.mark.asyncio
async def test_a_poll_tries_the_next_claimed_channel_when_the_first_is_inconclusive(
    tmp_path: Path,
) -> None:
    asked: list[str] = []
    verdicts = {"C0AAA": None, "C0BBB": True}

    async def admitted(channel: str) -> bool | None:
        asked.append(channel)
        return verdicts[channel]

    relay = BotRelay(
        [_entry("slack-momo", ["C0AAA", "C0BBB"])], tmp_path, client=_Relay, admitted=admitted
    )
    await relay.take("events_api", _event("C0BBB"), "C0BBB")
    await relay.start()
    try:
        headers = {"Authorization": f"Bearer {relay.keys['slack-momo']}"}
        async with aiohttp.ClientSession() as http:
            body = {"offset": 1, "timeout_s": 0}
            async with http.post(relay.url + "events.poll", json=body, headers=headers) as r:
                data = await r.json()
        assert len(data["updates"]) == 1 and asked == ["C0AAA", "C0BBB"]
        # A refusal is the workspace's: no other channel is asked.
        asked.clear()
        verdicts["C0AAA"] = False
        async with aiohttp.ClientSession() as http:
            async with http.post(relay.url + "events.poll", json=body, headers=headers) as r:
                data = await r.json()
        assert data["error"] == "relay_workspace_not_admitted" and asked == ["C0AAA"]
    finally:
        await relay.stop()


@pytest.mark.asyncio
async def test_relay_pump_retries_a_failed_local_take(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import AsyncMock

    from kirocrew_channel_slack import relay_feed

    feed = _feed(tmp_path)
    monkeypatch.setattr(feed, "_with_names", lambda message, **kw: message)
    updates = [{"update_id": 1, "kind": "events_api", "body": _event("C0MOMO")}]
    offsets: list[int] = []
    attempts = 0
    parked = asyncio.Event()
    release = asyncio.Event()
    logs: list[tuple[str, dict]] = []
    take = feed.take_updates

    async def call(method: str, **body: Any) -> dict:
        assert method == "events.poll"
        offsets.append(body["offset"])
        if len(offsets) <= 2:
            return {"updates": updates}
        parked.set()
        await asyncio.wait_for(release.wait(), 30)
        return {}

    def take_once_failed(page: list[dict]) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OSError("local write failed")
        take(page)

    sleep = AsyncMock()
    monkeypatch.setattr(
        relay_feed, "anyio", SimpleNamespace(to_thread=anyio.to_thread, sleep=sleep)
    )
    monkeypatch.setattr(feed, "call", call)
    monkeypatch.setattr(feed, "take_updates", take_once_failed)
    monkeypatch.setattr(feed, "log", lambda event, **kw: logs.append((event, kw)))
    pump = asyncio.create_task(feed.pump())
    ready = asyncio.create_task(parked.wait())
    try:
        done, _ = await asyncio.wait({pump, ready}, timeout=30, return_when=asyncio.FIRST_COMPLETED)
        if pump in done:
            pump.result()
        assert ready in done and not pump.done()
        assert offsets == [1, 1, 2]
        assert attempts == 2 and feed.cursor == 1
        assert len(await asyncio.wait_for(feed.fetch(1), 30)) == 1
        assert [(e, kw) for e, kw in logs if e.startswith("relay_")] == [
            ("relay_take_failed", {"error": "OSError"})
        ]
        sleep.assert_awaited_once_with(1.0)
    finally:
        pump.cancel()
        ready.cancel()
        await asyncio.wait_for(asyncio.gather(pump, ready, return_exceptions=True), 30)


def test_failed_relay_cursor_write_does_not_advance_the_poll(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import atomic_write

    feed = _feed(tmp_path)
    monkeypatch.setattr(feed, "_with_names", lambda message, **kw: message)
    updates = [{"update_id": 1, "kind": "events_api", "body": _event("C0MOMO")}]
    write = atomic_write.atomic_write
    failed = False

    def fail_cursor_once(path: Path, content: Any, **kw: Any) -> None:
        nonlocal failed
        if path == feed.cursor_file and not failed:
            failed = True
            raise OSError("cursor write failed")
        write(path, content, **kw)

    monkeypatch.setattr(atomic_write, "atomic_write", fail_cursor_once)
    with pytest.raises(OSError, match="cursor write failed"):
        feed.take_updates(updates)
    assert feed.cursor == 0
    feed.take_updates(updates)
    assert feed.cursor == 1
    assert json.loads(feed.cursor_file.read_bytes()) == {"cursor": 1}
    assert len(anyio.run(feed.fetch, 1)) == 1


def test_the_server_takes_the_relayed_envelopes_once_and_live_only_as_the_gateway_says(
    tmp_path: Path,
) -> None:
    mention = {**_event("C0MOMO"), "event": {**_event("C0MOMO")["event"], "type": "app_mention"}}
    other_team = {**_event("C0MOMO", ts="3.3"), "team_id": "T0ELSE"}
    feed = _feed(tmp_path)
    feed.take_updates(
        [
            {"update_id": 1, "kind": "events_api", "body": _event("C0MOMO"), "live": True},
            # The same message as a mention: one row.
            {"update_id": 2, "kind": "events_api", "body": mention, "live": True},
            {"update_id": 3, "kind": "events_api", "body": _event("C0MOMO", ts="2.2")},
            {"update_id": 4, "kind": "events_api", "body": other_team, "live": True},
        ]
    )
    rows = anyio.run(feed.fetch, 1)
    assert [(r["message"]["message_id"], r["live"]) for r in rows] == [
        ("1.1", True),
        ("2.2", False),
    ]
    assert rows[0]["message"]["mentions_bot"] is True
    # A restart starts past what it took; the gateway's page again adds nothing.
    again = _feed(tmp_path)
    assert again.cursor == 4
    again.take_updates([{"update_id": 1, "kind": "events_api", "body": _event("C0MOMO")}])
    assert len(anyio.run(again.fetch, 1)) == 2


@pytest.mark.asyncio
async def test_a_relayed_message_reaches_the_bot_s_server_through_the_door(tmp_path: Path) -> None:
    from kiro_crew.testing.wait import async_wait_until
    from kirocrew_channel_slack.relay_feed import RelayFeed
    from kirocrew_channel_slack.server import SlackApi, web_client

    relay = BotRelay([_entry("slack-momo", ["C0MOMO"])], tmp_path / "gw", client=_Relay)
    await relay.start()
    try:
        client = web_client(relay.url, relay.keys["slack-momo"])
        feed = RelayFeed(
            SlackApi(client).web_call, client, "UBOT", tmp_path / "socket-journal.jsonl", 0
        )
        pump = asyncio.create_task(feed.pump())
        await relay.take("events_api", _event("C0MOMO"), "C0MOMO")
        await async_wait_until(lambda: feed.cursor == 1)
        pump.cancel()
        rows = await feed.fetch(1)
        assert [(r["message"]["conversation"], r["live"]) for r in rows] == [("C0MOMO", True)]
    finally:
        await relay.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("initial", [None, False])
async def test_nothing_but_auth_test_leaves_before_the_workspace_passed_the_gate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, initial: bool | None
) -> None:
    from unittest.mock import AsyncMock

    stub = _Relay()
    verdict: list[bool | None] = [initial]

    async def admitted(channel: str) -> bool | None:
        assert channel == "C0MOMO"
        return verdict[0]

    relay = BotRelay(
        [_entry("slack-momo", ["C0MOMO"])], tmp_path, client=lambda: stub, admitted=admitted
    )
    await relay.take("events_api", _event("C0MOMO"), "C0MOMO")
    journal = relay.journals["slack-momo"]
    saved = journal.path.read_bytes()
    fetch = AsyncMock(wraps=journal.fetch)
    monkeypatch.setattr(journal, "fetch", fetch)
    await relay.start()
    try:
        headers = {"Authorization": f"Bearer {relay.keys['slack-momo']}"}
        async with aiohttp.ClientSession() as http:

            async def call(method: str, body: dict) -> dict:
                async with http.post(relay.url + method, json=body, headers=headers) as r:
                    assert r.status == 200
                    return dict(await r.json())

            assert (await call("auth.test", {}))["ok"] is True
            post = {"channel": "C0MOMO", "text": "hi"}
            assert (await call("chat.postMessage", post))["error"] == "relay_workspace_not_admitted"
            for offset in (1, 2):
                assert await call("events.poll", {"offset": offset}) == {
                    "ok": False,
                    "error": "relay_workspace_not_admitted",
                }
            fetch.assert_not_awaited()
            assert journal.path.read_bytes() == saved and journal._floor == 1
            verdict[0] = True
            assert (await call("events.poll", {"offset": 1}))["updates"] == [
                {**journal.rows[0], "live": True}
            ]
            assert (await call("chat.postMessage", post))["ok"] is True
        assert [m for m, _b in stub.calls] == ["auth.test", "chat.postMessage"]
    finally:
        await relay.stop()


@pytest.mark.asyncio
async def test_concurrent_events_each_get_their_own_number(tmp_path: Path) -> None:
    relay = BotRelay([_entry("slack-momo", ["C0MOMO"])], tmp_path, client=_Relay)
    await asyncio.gather(
        *(relay.take("events_api", _event("C0MOMO", ts=f"{n}.0"), "C0MOMO") for n in range(20))
    )
    rows = await relay.journals["slack-momo"].fetch(1, 0)
    assert sorted(r["update_id"] for r in rows) == list(range(1, 21))


@pytest.mark.asyncio
async def test_a_compaction_keeps_the_number_a_restart_counts_on_from(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.channel_host import slack_relay

    monkeypatch.setattr(slack_relay, "COMPACT_AT", 2)
    relay = BotRelay([_entry("slack-momo", ["C0MOMO"])], tmp_path, client=_Relay)
    for n in range(5):
        await relay.take("events_api", _event("C0MOMO", ts=f"{n}.0"), "C0MOMO")
    # The server took all five: none is left to serve, yet the newest stays on disk.
    assert await relay.journals["slack-momo"].fetch(6, 0) == []
    again = BotRelay([_entry("slack-momo", ["C0MOMO"])], tmp_path, client=_Relay)
    assert again.journals["slack-momo"].seq == 5


@pytest.mark.parametrize("channels", [("C1", "C2"), ("C2", "C1"), ("C1",)])
def test_startup_rewrites_unclaimed_rows_and_preserves_sequence(
    tmp_path: Path, channels: tuple[str, ...]
) -> None:
    from kiro_crew.channel_host.slack_relay import RelayJournal

    relay = BotRelay([_entry("slack-momo", ["C1", "C2"])], tmp_path, client=_Relay)
    journal = relay.journals["slack-momo"]
    for channel in channels:
        journal.take("events_api", {}, channel)
    again = BotRelay([_entry("slack-momo", ["C2"])], tmp_path, client=_Relay)
    kept = again.journals["slack-momo"].rows
    saved = [json.loads(line) for line in journal.path.read_bytes().splitlines()]
    assert [r for r in saved if r["kind"] != "seq"] == kept
    assert all(r["channel"] == "C2" for r in kept)
    assert saved[-1]["update_id"] == journal.seq
    assert (saved[-1]["kind"] == "seq") == (channels[-1] == "C1")
    assert RelayJournal(journal.path).seq == journal.seq == len(channels)


def test_startup_filter_keeps_polling_after_a_failed_rewrite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from unittest.mock import Mock

    relay = BotRelay([_entry("slack-momo", ["C1", "C2"])], tmp_path, client=_Relay)
    journal = relay.journals["slack-momo"]
    for channel in ("C1", "C2"):
        journal.take("events_api", {}, channel)
    saved = journal.path.read_bytes()
    write = Mock(side_effect=OSError("disk full"))
    monkeypatch.setattr("kiro_crew.atomic_write.atomic_write", write)
    again = BotRelay([_entry("slack-momo", ["C2"])], tmp_path, client=_Relay)
    write.assert_called_once()
    assert "OSError" in caplog.text
    assert journal.path.read_bytes() == saved
    filtered = again.journals["slack-momo"]
    assert filtered.seq == 2
    assert [r["channel"] for r in filtered._page(1)] == ["C2"]


def test_compaction_preserves_sequence_from_dropped_channels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.channel_host import slack_relay

    monkeypatch.setattr(slack_relay, "COMPACT_AT", 2)
    relay = BotRelay([_entry("slack-momo", ["C1", "C2"])], tmp_path, client=_Relay)
    journal = relay.journals["slack-momo"]
    for channel in ("C2", "C2", "C2", "C1", "C1"):
        journal.take("events_api", {"channel": channel}, channel)
    again = BotRelay([_entry("slack-momo", ["C2"])], tmp_path, client=_Relay)
    filtered = again.journals["slack-momo"]
    assert filtered.seq == journal.seq == 5
    assert len(filtered.rows) > slack_relay.COMPACT_AT
    assert filtered._page(6) == []
    restarted = slack_relay.RelayJournal(journal.path)
    assert restarted.seq == journal.seq
    assert [row["update_id"] for row in restarted.rows] == [3]
    assert all(row["kind"] != "seq" for row in restarted.rows)
    restarted.take("events_api", {"channel": "C2"}, "C2")
    assert restarted.rows[-1]["update_id"] == 6


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["directory", "permission"])
async def test_unreadable_journal_holds_only_its_server(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    dispatched: list[tuple],
    failure: str,
) -> None:
    from kiro_crew.channel_host import slack_relay

    path = tmp_path / "relay" / "slack-momo.jsonl"
    path.parent.mkdir()
    if failure == "directory":
        path.mkdir()
    else:
        path.write_bytes(b"unreadable journal contents\n")
        read = slack_relay._read_nofollow

        def unreadable(target: Path) -> bytes:
            if target == path:
                raise PermissionError("not readable")
            return read(target)

        monkeypatch.setattr(slack_relay, "_read_nofollow", unreadable)
    relay = BotRelay(
        [_entry("slack-momo", ["C0MOMO"]), _entry("slack-kiki", ["C0KIKI"])],
        tmp_path,
        client=_Relay,
    )
    warnings = [r for r in caplog.records if r.name == slack_relay.__name__]
    assert len(warnings) == 1 and warnings[0].levelname == "WARNING"
    assert str(path) in warnings[0].getMessage()
    error_names = (
        ("PermissionError",)
        if failure == "permission"
        else ("IsADirectoryError", "PermissionError")
    )
    assert any(name in warnings[0].getMessage() for name in error_names)
    with pytest.raises(OSError):
        await relay.take("events_api", _event("C0MOMO"), "C0MOMO")
    await relay.take("events_api", _event("C0KIKI"), "C0KIKI")
    assert len(relay.journals["slack-kiki"].rows) == 1
    orch = SimpleNamespace(
        slack=object(), sessions=None, _handler_tasks=set(), _bot_slack_relay=relay
    )
    assert await SlackRelayDoor(orch, SeenCache())(_request(_event("C0MOMO"), "C0MOMO")) == 503
    assert dispatched == []
    await relay.start()
    try:
        headers = {"Authorization": f"Bearer {relay.keys['slack-momo']}"}
        async with aiohttp.ClientSession() as http:
            async with http.post(
                relay.url + "events.poll", json={"offset": 1}, headers=headers
            ) as response:
                assert (await response.json())["updates"] == []
    finally:
        await relay.stop()
    if failure == "directory":
        assert path.is_dir() and list(path.iterdir()) == []
    else:
        assert path.read_bytes() == b"unreadable journal contents\n"


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [False, True])
async def test_restart_drops_unclaimed_rows_without_reusing_their_numbers(
    tmp_path: Path, legacy: bool
) -> None:
    relay = BotRelay([_entry("slack-momo", ["C0MOMO"])], tmp_path, client=_Relay)
    await relay.take("events_api", _event("C0MOMO"), "C0MOMO")
    path = relay.journals["slack-momo"].path
    if legacy:
        row = json.loads(path.read_text(encoding="utf-8"))
        row.pop("channel", None)
        path.write_text(json.dumps(row) + "\n", encoding="utf-8")
    again = BotRelay(
        [_entry("slack-momo", ["C0OTHER"]), _entry("slack-kiki", ["C0MOMO"])],
        tmp_path,
        client=_Relay,
    )
    await again.start()
    try:
        headers = {"Authorization": f"Bearer {again.keys['slack-momo']}"}
        async with aiohttp.ClientSession() as http:
            async with http.post(
                again.url + "events.poll", json={"offset": 1}, headers=headers
            ) as response:
                assert (await response.json())["updates"] == []
        await again.take("events_api", _event("C0OTHER"), "C0OTHER")
        rows = await again.journals["slack-momo"].fetch(1, 0)
        assert [(r["update_id"], r["body"]) for r in rows] == [(2, _event("C0OTHER"))]
        saved = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        assert saved[-1]["channel"] == "C0OTHER"
    finally:
        await again.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("offset", [1, 2])
async def test_compaction_never_blocks_a_page_and_skips_unchanged_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, offset: int
) -> None:
    from unittest.mock import Mock

    from kiro_crew.channel_host import slack_relay

    monkeypatch.setattr(slack_relay, "COMPACT_AT", 2)
    journal = slack_relay.RelayJournal(tmp_path / "j.jsonl")
    for n in range(3):
        journal.take("events_api", {"n": n}, "C0MOMO")
    original = list(journal.rows)
    saved = journal.path.read_bytes()
    write = Mock(side_effect=OSError("disk full"))
    monkeypatch.setattr("kiro_crew.atomic_write.atomic_write", write)
    rows = await journal.fetch(offset, 0)
    assert [r["update_id"] for r in rows] == list(range(offset, 4))
    assert all(r["live"] for r in rows)
    assert journal.rows == original
    assert journal.path.read_bytes() == saved
    assert write.call_count == (0 if offset == 1 else 1)
    warnings = [r for r in caplog.records if r.name == slack_relay.__name__]
    assert len(warnings) == (0 if offset == 1 else 1)
    if warnings:
        assert warnings[0].levelname == "WARNING"


@pytest.mark.asyncio
@pytest.mark.parametrize("initial_channel", ["", "C0KNOWN", None])
@pytest.mark.parametrize("channel_field", ["channel", "channel_id"])
async def test_boot_probes_the_posts_claimed_channel_before_any_inbound_event(
    monkeypatch: pytest.MonkeyPatch, initial_channel: str | None, channel_field: str
) -> None:
    from unittest.mock import AsyncMock

    from kiro_crew.slack.relay_inbound import _gate

    monkeypatch.setattr(
        "kiro_crew.channel_host.bot_messaging_boot.start_bot_messaging", AsyncMock()
    )
    monkeypatch.setattr("kiro_crew.channel_host.host.ChannelHost", _Host)
    monkeypatch.setattr(_Host, "made", [])
    specs = [_entry("slack-momo", ["C0A_STALE", "C0MOMO"])]
    monkeypatch.setattr("kiro_crew.channel_host.settings.parse_servers", lambda cfg: specs)
    cfg = KiroCrewConfig()
    cfg.dashboard.feature_previews = {"slack_v2": True, "mcp_events": True}
    orch = SimpleNamespace(
        _cfg=cfg,
        _channel_host_task=None,
        dashboard_state=None,
        _slack_enabled=True,
        _slack_transport="relay",
        _tracking_channels=set(),
    )
    probed: list[str] = []

    async def validate() -> bool:
        channel = _gate(orch)
        probed.append(channel)
        return channel in {"C0MOMO", "C0KNOWN"}

    orch._slack_relay_door = (
        None
        if initial_channel is None
        else SimpleNamespace(last_channel=initial_channel, _workspace_validated=validate)
    )
    stub = _Relay()
    monkeypatch.setattr("kiro_crew.channel_host.slack_relay._relay_client", lambda: stub)
    try:
        await boot.start_channel_host(orch, lambda member: True)
        relay = orch._bot_slack_relay
        headers = {"Authorization": f"Bearer {relay.keys['slack-momo']}"}
        async with aiohttp.ClientSession() as http:
            async with http.post(relay.url + "auth.test", json={}, headers=headers) as response:
                assert (await response.json())["ok"] is True
            assert probed == []
            async with http.post(
                relay.url + "chat.postMessage",
                json={channel_field: "C0MOMO", "text": "hi"},
                headers=headers,
            ) as response:
                data = await response.json()
        if initial_channel is None:
            assert data == {"ok": False, "error": "relay_workspace_not_admitted"}
            assert probed == []
            assert [method for method, _body in stub.calls] == ["auth.test"]
        else:
            assert data["ok"] is True
            assert probed == [initial_channel or "C0MOMO"]
    finally:
        await boot.stop_channel_host(orch)


@pytest.mark.asyncio
@pytest.mark.parametrize("inbound_channel", ["", "C0INBOUND"])
@pytest.mark.parametrize("raises", [False, True])
async def test_boot_probe_channel_is_temporary_and_preserves_inbound_channel(
    monkeypatch: pytest.MonkeyPatch, inbound_channel: str, raises: bool
) -> None:
    from unittest.mock import AsyncMock

    monkeypatch.setattr(
        "kiro_crew.channel_host.bot_messaging_boot.start_bot_messaging", AsyncMock()
    )
    monkeypatch.setattr("kiro_crew.channel_host.host.ChannelHost", _Host)
    monkeypatch.setattr(_Host, "made", [])
    specs = [_entry("slack-momo", ["C0STALE", "C0WORKING"])]
    monkeypatch.setattr("kiro_crew.channel_host.settings.parse_servers", lambda cfg: specs)
    cfg = KiroCrewConfig()
    cfg.dashboard.feature_previews = {"slack_v2": True, "mcp_events": True}
    probed: list[str] = []
    door = SimpleNamespace(last_channel="")

    async def validate() -> bool | None:
        probed.append(door.last_channel)
        if door.last_channel == "C0STALE":
            if inbound_channel:
                door.last_channel = inbound_channel
            if raises:
                raise OSError("probe failed")
            return None
        return True

    door._workspace_validated = validate
    orch = SimpleNamespace(
        _cfg=cfg,
        _channel_host_task=None,
        dashboard_state=None,
        _slack_enabled=True,
        _slack_transport="relay",
        _slack_relay_door=door,
    )
    monkeypatch.setattr("kiro_crew.channel_host.slack_relay._relay_client", _Relay)
    try:
        await boot.start_channel_host(orch, lambda member: True)
        relay = orch._bot_slack_relay
        if raises:
            with pytest.raises(OSError, match="probe failed"):
                await relay._admitted("C0STALE")
            assert door.last_channel == inbound_channel
            assert await relay._admitted("C0WORKING") is True
        else:
            headers = {"Authorization": f"Bearer {relay.keys['slack-momo']}"}
            async with aiohttp.ClientSession() as http:
                for channel in ("C0STALE", "C0WORKING"):
                    async with http.post(
                        relay.url + "chat.postMessage",
                        json={"channel": channel, "text": "hi"},
                        headers=headers,
                    ) as response:
                        data = await response.json()
                    assert data["ok"] is (channel == "C0WORKING")
                    assert door.last_channel == inbound_channel
        assert probed == ["C0STALE", inbound_channel or "C0WORKING"]
        assert door.last_channel == inbound_channel
    finally:
        await boot.stop_channel_host(orch)


@pytest.mark.asyncio
async def test_concurrent_boot_probes_each_use_their_own_channel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import AsyncMock

    monkeypatch.setattr(
        "kiro_crew.channel_host.bot_messaging_boot.start_bot_messaging", AsyncMock()
    )
    monkeypatch.setattr("kiro_crew.channel_host.host.ChannelHost", _Host)
    monkeypatch.setattr(_Host, "made", [])
    specs = [_entry("slack-momo", ["C0STALE", "C0WORKING"])]
    monkeypatch.setattr("kiro_crew.channel_host.settings.parse_servers", lambda cfg: specs)
    cfg = KiroCrewConfig()
    cfg.dashboard.feature_previews = {"slack_v2": True, "mcp_events": True}
    door = SimpleNamespace(last_channel="")
    first_probing = asyncio.Event()
    release_first = asyncio.Event()
    second_started = asyncio.Event()
    probed: list[str] = []

    async def validate() -> bool:
        channel = door.last_channel
        probed.append(channel)
        if len(probed) == 1:
            first_probing.set()
            await asyncio.wait_for(release_first.wait(), 30)
        return channel == "C0WORKING"

    door._workspace_validated = validate
    orch = SimpleNamespace(
        _cfg=cfg,
        _channel_host_task=None,
        dashboard_state=None,
        _slack_enabled=True,
        _slack_transport="relay",
        _slack_relay_door=door,
    )
    tasks: list[asyncio.Task] = []
    try:
        await boot.start_channel_host(orch, lambda member: True)
        admitted = orch._bot_slack_relay._admitted

        async def second() -> bool:
            second_started.set()
            return await admitted("C0WORKING")

        tasks.append(asyncio.create_task(admitted("C0STALE")))
        await asyncio.wait_for(first_probing.wait(), 30)
        tasks.append(asyncio.create_task(second()))
        # Setting the event does not yield: the second call reaches its probe
        # or parks on the admission lock before this waiter resumes.
        await asyncio.wait_for(second_started.wait(), 30)
        release_first.set()
        results = await asyncio.wait_for(asyncio.gather(*tasks), 30)
        assert probed == ["C0STALE", "C0WORKING"]
        assert results == [False, True]
        assert door.last_channel == ""
    finally:
        release_first.set()
        for task in tasks:
            task.cancel()
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 30)
        await boot.stop_channel_host(orch)


def test_a_torn_last_line_is_cut_so_the_next_row_survives_a_restart(tmp_path: Path) -> None:
    from kiro_crew.channel_host.slack_relay import RelayJournal

    path = tmp_path / "j.jsonl"
    whole = json.dumps({"update_id": 1, "kind": "events_api", "body": {}})
    path.write_text(whole + "\n" + '{"update_id": 2, "ki')
    RelayJournal(path).take("events_api", {"n": 2}, "C0MOMO")
    assert [r["body"] for r in RelayJournal(path).rows] == [{}, {"n": 2}]


def test_invalid_utf8_skips_only_its_journal_row_without_changing_the_file(
    tmp_path: Path,
) -> None:
    from kiro_crew.channel_host.slack_relay import RelayJournal

    path = tmp_path / "j.jsonl"
    row = {"update_id": 1, "kind": "events_api", "body": {}, "channel": "C0MOMO"}
    saved = json.dumps(row).encode("utf-8") + b'\n{"body": "\xff"}\n'
    path.write_bytes(saved)
    journal = RelayJournal(path)
    assert journal.rows == [row]
    assert journal.seq == 1
    assert path.read_bytes() == saved


@pytest.mark.parametrize("excess", [0, 1])
def test_failed_compaction_caps_retained_rows_even_after_they_are_consumed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, excess: int
) -> None:
    from unittest.mock import Mock

    from kiro_crew.channel_host import slack_relay

    monkeypatch.setattr(slack_relay, "MAX_PENDING", 2)
    monkeypatch.setattr(slack_relay, "COMPACT_AT", 2)
    count = slack_relay.MAX_PENDING + slack_relay.COMPACT_AT + excess
    rows = [
        {"update_id": n, "kind": "events_api", "body": {}, "channel": "C0MOMO"}
        for n in range(1, count + 1)
    ]
    path = tmp_path / "j.jsonl"
    saved = "".join(json.dumps(row) + "\n" for row in rows).encode("utf-8")
    path.write_bytes(saved)
    journal = slack_relay.RelayJournal(path)
    write = Mock(side_effect=OSError("disk full"))
    monkeypatch.setattr("kiro_crew.atomic_write.atomic_write", write)
    assert journal._page(count + 1) == []
    assert journal._floor == count + 1
    write.assert_called_once()
    with pytest.raises(slack_relay.JournalFull):
        journal.take("events_api", {"new": True}, "C0MOMO")
    assert journal.rows == rows
    assert journal.path.read_bytes() == saved
    assert journal._page(1) == [{**row, "live": False} for row in rows]


@pytest.mark.parametrize("new_parent", [False, True])
def test_new_journal_syncs_directory_entries_only_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, new_parent: bool
) -> None:
    from kiro_crew.channel_host.slack_relay import RelayJournal

    path = (tmp_path / "relay" if new_parent else tmp_path) / "j.jsonl"
    calls: list[Path] = []
    monkeypatch.setattr("kiro_crew.atomic_write.fsync_dir", calls.append)
    journal = RelayJournal(path)
    journal.take("events_api", {}, "C0MOMO")
    expected = [path.parent, path.parent.parent] if new_parent else [path.parent]
    assert calls == expected
    journal.take("events_api", {}, "C0MOMO")
    assert calls == expected


@pytest.mark.parametrize("failures", [0, 1, 2])
def test_compaction_syncs_its_replacement_before_an_append_can_succeed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failures: int
) -> None:
    from kiro_crew.channel_host import slack_relay

    monkeypatch.setattr(slack_relay, "COMPACT_AT", 2)
    journal = slack_relay.RelayJournal(tmp_path / "j.jsonl")
    for n in range(3):
        journal.take("events_api", {"n": n}, "C0MOMO")
    calls: list[Path] = []

    def sync(directory: Path) -> None:
        calls.append(directory)
        if len(calls) <= failures:
            raise OSError("directory sync failed")

    monkeypatch.setattr("kiro_crew.atomic_write.fsync_dir", sync)
    journal._compact(3)
    assert calls == [journal.path.parent]
    assert [r["update_id"] for r in journal.rows] == [3]
    assert [json.loads(line)["update_id"] for line in journal.path.read_bytes().splitlines()] == [3]
    if failures == 2:
        with pytest.raises(OSError, match="directory sync failed"):
            journal.take("events_api", {"n": 99}, "C0MOMO")
        assert journal.seq == 3
    journal.take("events_api", {"n": 3}, "C0MOMO")
    assert calls == [journal.path.parent] * (failures + 1)
    journal.take("events_api", {"n": 4}, "C0MOMO")
    assert calls == [journal.path.parent] * (failures + 1)
    assert [r["body"] for r in slack_relay.RelayJournal(journal.path).rows] == [
        {"n": 2},
        {"n": 3},
        {"n": 4},
    ]


@pytest.mark.parametrize("failed_directory", ["parent", "grandparent"])
def test_directory_sync_failure_rolls_back_and_retries_the_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failed_directory: str
) -> None:
    from kiro_crew.channel_host.slack_relay import RelayJournal

    path = tmp_path / "relay" / "j.jsonl"
    target = path.parent if failed_directory == "parent" else tmp_path
    calls: list[Path] = []
    failed = False

    def fail_once(directory: Path) -> None:
        nonlocal failed
        calls.append(directory)
        if directory == target and not failed:
            failed = True
            raise OSError("directory sync failed")

    monkeypatch.setattr("kiro_crew.atomic_write.fsync_dir", fail_once)
    journal = RelayJournal(path)
    with pytest.raises(OSError, match="directory sync failed"):
        journal.take("events_api", {"n": 1}, "C0MOMO")
    assert journal.seq == 0 and journal.rows == []
    journal.take("events_api", {"n": 2}, "C0MOMO")
    assert calls.count(target) == 2
    assert [r["body"] for r in RelayJournal(path).rows] == [{"n": 2}]
    assert journal.seq == 1


@pytest.mark.parametrize("between", ["nothing", "failed_truncate", "compaction"])
def test_a_failed_append_is_cut_before_the_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, between: str
) -> None:
    from kiro_crew.channel_host import slack_relay

    path = tmp_path / "j.jsonl"
    journal = slack_relay.RelayJournal(path)
    if between == "compaction":
        monkeypatch.setattr(slack_relay, "COMPACT_AT", 1)
        journal.take("events_api", {"n": -1}, "C0MOMO")
        journal.take("events_api", {"n": 0}, "C0MOMO")
    fsync = slack_relay.os.fsync
    failed = False

    def fail_once(fd: int) -> None:
        nonlocal failed
        if not failed:
            failed = True
            raise OSError("fsync failed")
        fsync(fd)

    with monkeypatch.context() as patch:
        patch.setattr(slack_relay.os, "fsync", fail_once)
        with pytest.raises(OSError, match="fsync failed"):
            journal.take("events_api", {"n": 1}, "C0MOMO")
        if between == "failed_truncate":
            failed = False
            with pytest.raises(OSError, match="fsync failed"):
                journal.take("events_api", {"n": 99}, "C0MOMO")
        elif between == "compaction":
            journal._compact(3)
        journal.take("events_api", {"n": 2}, "C0MOMO")
    expected = [-1, 0, 2] if between == "compaction" else [2]
    assert slack_relay.RelayJournal(path).rows == [
        {"update_id": i, "kind": "events_api", "body": {"n": n}, "channel": "C0MOMO"}
        for i, n in enumerate(expected, 1)
    ]


@pytest.mark.asyncio
async def test_a_bot_that_takes_nothing_has_new_events_refused_not_dropped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dispatched: list[tuple]
) -> None:
    from kiro_crew.channel_host import slack_relay

    monkeypatch.setattr(slack_relay, "MAX_PENDING", 2)
    relay = BotRelay([_entry("slack-momo", ["C0MOMO"])], tmp_path, client=_Relay)
    orch = SimpleNamespace(
        slack=object(), sessions=None, _handler_tasks=set(), _bot_slack_relay=relay
    )
    door = SlackRelayDoor(orch, SeenCache())
    codes = [await door(_request(_event("C0MOMO", ts=f"{n}.0"), "C0MOMO")) for n in range(3)]
    # The third is asked again later (503); the two taken stay.
    assert codes == [200, 200, 503]
    assert len(relay.journals["slack-momo"].rows) == 2 and dispatched == []
    # Once the server has taken them, a new one fits.
    await relay.journals["slack-momo"].fetch(3, 0)
    assert await door(_request(_event("C0MOMO", ts="9.0"), "C0MOMO")) == 200
