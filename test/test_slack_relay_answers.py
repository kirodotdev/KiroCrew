"""Slack answers through the Kiro relay: the one client builder, in relay mode.

Every client calls the relay's answer door on the host token, sends its arguments
in one POST body, adds a bound channel to ``auth.test`` and ``users.info``, sends
no ``team_id``, waits out a 429, and refuses locally what relay mode turns off.
Socket mode builds the SDK's own client on the token it is given, as before.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List
from urllib.parse import parse_qs

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer
from slack_sdk.errors import SlackApiError
from slack_sdk.web.async_client import AsyncWebClient

from kiro_crew.slack import web_api
from kiro_crew.slack.client import RealSlackClient
from kiro_crew.slack.web_api import (
    RELAY_MODE_OFF,
    RELAY_NOT_CONNECTED,
    RelayRoute,
    SlackRelayModeOff,
    async_web_client,
    relay_api_url,
    sync_web_client,
)

HOST_TOKEN = "host.token.value"


class _Door:
    """A stand-in for the relay's answer door on loopback."""

    def __init__(self) -> None:
        self.calls: List[Dict[str, Any]] = []
        self.limited = 0

    async def handle(self, request: web.Request) -> web.Response:
        raw = await request.read()
        if request.content_type == "application/json":
            args = json.loads(raw)
        else:
            args = {k: v[0] for k, v in parse_qs(raw.decode()).items()}
        self.calls.append(
            {
                "verb": request.method,
                "method": request.match_info["method"],
                "auth": request.headers.get("Authorization", ""),
                "args": args,
            }
        )
        if self.limited:
            self.limited -= 1
            return web.json_response(
                {"ok": False, "error": "ratelimited"}, status=429, headers={"Retry-After": "0"}
            )
        return web.json_response({"ok": True, "user_id": "U0BOT", "bot_id": "B0BOT", "ts": "1.2"})


@pytest_asyncio.fixture
async def door():
    stand_in = _Door()
    app = web.Application()
    app.router.add_route("*", "/api/{method}", stand_in.handle)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    stand_in.url = f"http://127.0.0.1:{server.port}/api/"  # type: ignore[attr-defined]
    yield stand_in
    await server.close()


def _relay(url: str, *, token: str = HOST_TOKEN, gate: str = "C0GATE") -> None:
    web_api.use_relay(RelayRoute(door=lambda: (url, token), gate_channel=lambda: gate))


@pytest.mark.parametrize(
    ("host_url", "api_url"),
    [
        (
            "wss://host-us-east-1.stage.relay.example.dev/v1/host",
            "https://slack.us-east-1.stage.relay.example.dev/api/",
        ),
        ("wss://host.relay.example.dev/v1/host", "https://slack.relay.example.dev/api/"),
        ("wss://relay.example.dev/v1/host", ""),
        ("", ""),
    ],
)
def test_the_answer_door_is_the_host_legs_zone(host_url, api_url) -> None:
    assert relay_api_url(host_url) == api_url


def test_socket_mode_builds_the_sdk_client_on_its_token() -> None:
    client = async_web_client("xoxb-own")
    assert type(client) is AsyncWebClient and client.token == "xoxb-own"
    assert not web_api.relay_mode()


@pytest.mark.asyncio
async def test_a_call_goes_to_the_door_on_the_host_token_without_team(door) -> None:
    _relay(door.url)
    client = async_web_client("")
    await client.chat_postMessage(channel="C0CHAN", text="hi", team_id="T0OTHER")
    await client.users_info(user="U0PERSON")
    await client.auth_test()
    post, user, auth = door.calls
    assert post["method"] == "chat.postMessage" and post["auth"] == f"Bearer {HOST_TOKEN}"
    assert post["args"]["channel"] == "C0CHAN" and "team_id" not in post["args"]
    # users.info is a GET in the SDK; the door reads its arguments from a POST body.
    assert user["verb"] == "POST"
    assert user["args"] == {"user": "U0PERSON", "channel": "C0GATE"}
    assert auth["args"] == {"channel": "C0GATE"}


@pytest.mark.asyncio
async def test_a_rate_limited_call_waits_and_goes_again(door) -> None:
    _relay(door.url)
    door.limited = 1
    answer = await async_web_client("").chat_postMessage(channel="C0CHAN", text="hi")
    assert answer["ok"] and len(door.calls) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "call",
    [
        lambda c: c.conversations_open(users="U0PERSON"),
        lambda c: c.conversations_list(),
        lambda c: c.views_open(trigger_id="t", view={}),
        lambda c: c.users_lookupByEmail(email="a@example.com"),
        lambda c: c.files_upload_v2(channel="C0CHAN", content="x", filename="x.txt"),
    ],
)
async def test_what_relay_mode_turns_off_fails_here_in_slacks_shape(door, call) -> None:
    _relay(door.url)
    with pytest.raises(SlackApiError) as caught:
        await call(async_web_client(""))
    assert caught.value.response["error"] == RELAY_MODE_OFF
    assert door.calls == []


@pytest.mark.asyncio
async def test_agent_session_calls_go_out_with_their_channel_id(door) -> None:
    _relay(door.url)
    client = async_web_client("")
    status = {"channel_id": "C0CHAN", "thread_ts": "1.1", "status": "processing"}
    await client.api_call("agents.sessions.setStatus", params=status)
    rename = {"channel_id": "C0CHAN", "thread_ts": "1.1", "title": "t"}
    await client.api_call("agents.sessions.rename", params=rename)
    assert [(c["method"], c["args"]) for c in door.calls] == [
        ("agents.sessions.setStatus", status),
        ("agents.sessions.rename", rename),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["agents.sessions.setStatus", "agents.sessions.rename"])
@pytest.mark.parametrize("channel", [{}, {"channel_id": ""}])
async def test_an_agent_session_call_with_no_channel_id_is_not_sent(door, method, channel) -> None:
    _relay(door.url)
    with pytest.raises(SlackApiError) as caught:
        await async_web_client("").api_call(method, params={**channel, "thread_ts": "1.1"})
    assert caught.value.response["error"] == RELAY_MODE_OFF and door.calls == []


@pytest.mark.asyncio
async def test_a_call_before_the_relay_connects_is_not_sent(door) -> None:
    _relay(door.url, token="")
    with pytest.raises(SlackApiError) as caught:
        await async_web_client("").chat_postMessage(channel="C0CHAN", text="hi")
    assert caught.value.response["error"] == RELAY_NOT_CONNECTED and door.calls == []


@pytest.mark.asyncio
async def test_nothing_but_auth_test_goes_out_before_the_workspace_is_admitted(door) -> None:
    web_api.use_relay(
        RelayRoute(
            door=lambda: (door.url, HOST_TOKEN),
            gate_channel=lambda: "C0GATE",
            workspace_admitted=lambda: False,
        )
    )
    client = async_web_client("")
    with pytest.raises(SlackApiError) as caught:
        await client.chat_postMessage(channel="C0CHAN", text="hi")
    assert caught.value.response["error"] == web_api.RELAY_WORKSPACE_NOT_ADMITTED
    await client.auth_test()
    assert [c["method"] for c in door.calls] == ["auth.test"]


@pytest.mark.asyncio
async def test_the_blocking_client_follows_the_same_rules(door) -> None:
    _relay(door.url)
    answer = await asyncio.to_thread(lambda: sync_web_client("").auth_test())
    assert answer["user_id"] == "U0BOT"
    assert door.calls == [
        {
            "verb": "POST",
            "method": "auth.test",
            "auth": f"Bearer {HOST_TOKEN}",
            "args": {"channel": "C0GATE"},
        }
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("blocking", [False, True], ids=["async", "blocking"])
async def test_a_connection_lost_during_a_call_leaves_the_door_it_checked(door, blocking) -> None:
    serving = [(door.url, HOST_TOKEN)]

    def gate() -> str:  # runs after the call's check and before its dispatch
        serving[0] = ("", "")
        return "C0GATE"

    web_api.use_relay(RelayRoute(door=lambda: serving[0], gate_channel=gate))
    if blocking:
        await asyncio.to_thread(lambda: sync_web_client("").auth_test())
    else:
        await async_web_client("").auth_test()
    assert [c["auth"] for c in door.calls] == [f"Bearer {HOST_TOKEN}"]


@pytest.mark.asyncio
async def test_a_file_download_never_carries_the_host_token(door, tmp_path) -> None:
    _relay(door.url)
    client = RealSlackClient("")
    with pytest.raises(SlackRelayModeOff):
        await client.download_file(
            "https://files.slack.com/files-pri/T/F/x.png", str(tmp_path / "x")
        )
    assert door.calls == []


def test_the_route_reads_the_serving_connection_and_a_bound_channel(monkeypatch) -> None:
    from types import SimpleNamespace

    from kiro_crew.relay_client import services
    from kiro_crew.relay_client.token_source import HostCredential
    from kiro_crew.slack.relay_inbound import install_relay_route

    monkeypatch.setattr(services, "_host_credentials", {})
    orch = SimpleNamespace(
        _cfg=SimpleNamespace(slack_channels={"C0CONF": object()}),
        _tracking_channels=set(),
        _slack_relay_door=None,
    )
    install_relay_route(orch)  # type: ignore[arg-type]
    route = web_api._route
    assert route is not None and route.door() == ("", "")
    assert route.gate_channel() == "C0CONF"
    services.note_host_credential(
        object(),
        HostCredential(token=HOST_TOKEN, host_url="wss://host-r1.relay.example.dev/v1/host"),
    )
    assert route.door() == ("https://slack.r1.relay.example.dev/api/", HOST_TOKEN)
    assert not route.workspace_admitted()
    orch._slack_relay_door = SimpleNamespace(last_channel="C0LIVE", workspace_ok=None)
    assert route.gate_channel() == "C0LIVE"
    assert not route.workspace_admitted()
    orch._slack_relay_door.workspace_ok = True
    assert route.workspace_admitted()


@pytest.mark.parametrize(
    ("transport", "offered"), [("relay", ("slack",)), ("socket", ()), (None, ())]
)
def test_relay_settings_ask_for_slack_in_relay_mode_only(transport, offered) -> None:
    from types import SimpleNamespace

    from kiro_crew.config.section_builders import _build_slack_config
    from kiro_crew.relay_client.provider import RelaySettings

    slack = _build_slack_config({} if transport is None else {"transport": transport})
    cfg = SimpleNamespace(tunnel=None, slack=slack)
    assert RelaySettings.from_config(cfg).services == offered


def test_an_unknown_transport_reads_as_the_socket() -> None:
    from kiro_crew.config.section_builders import _build_slack_config

    assert _build_slack_config({"transport": "Relay"}).transport == "socket"
    assert _build_slack_config({}).transport == "socket"
    assert _build_slack_config({"transport": "relay"}).transport == "relay"


def test_settings_verification_gets_a_relay_client_without_a_bot_token(door) -> None:
    from kiro_crew.dashboard.slack_shared_access import _web_client

    assert _web_client("") is None
    _relay(door.url)
    assert isinstance(_web_client(""), web_api._RelayAsyncWebClient)


def _relay_event_door(monkeypatch: Any) -> tuple[Any, List[Any], Any]:
    from types import SimpleNamespace

    from kiro_crew.relay_client.services import ServiceRequest
    from kiro_crew.slack.events_inbound import SeenCache
    from kiro_crew.slack.relay_inbound import SlackRelayDoor

    routed: List[Any] = []

    async def dispatch_envelope(*args: Any) -> None:
        routed.append(args)

    monkeypatch.setattr("kiro_crew.slack.events.dispatch_envelope", dispatch_envelope)
    orch = SimpleNamespace(
        slack=object(),
        sessions=None,
        _handler_tasks=set(),
        _bot_token="",
        _cfg=SimpleNamespace(slack_enterprise_ids=set()),
    )
    event = {"type": "event_callback", "team_id": "T0", "event": {"channel": "C0CHAN"}}
    request = ServiceRequest(
        "slack", "POST", "/slack/events", "svc:slack:T0:C0CHAN", json.dumps(event).encode()
    )
    return SlackRelayDoor(orch, SeenCache()), routed, request  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_the_first_relayed_event_validates_the_workspace_through_the_relay(
    door, monkeypatch
) -> None:
    from kiro_crew.slack import enterprise

    _relay(door.url, gate="C0CHAN")
    slack_door, routed, request = _relay_event_door(monkeypatch)
    assert await slack_door(request) == 200
    assert await slack_door(request) == 200
    await asyncio.gather(*slack_door._orch._handler_tasks)
    # One auth.test, on the bound channel; the gate cached the bot's own identity.
    assert [c["method"] for c in door.calls] == ["auth.test"]
    assert door.calls[0]["args"] == {"channel": "C0CHAN"}
    assert enterprise.validated_self_user_id() == "U0BOT"
    assert len(routed) == 2
    enterprise.set_validated_self_identity()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("verdict", "identity", "status", "asked"),
    [
        (False, "U0BOT", 403, 1),  # auth.test answered, workspace refused: final
        (False, "", 503, 2),  # auth.test did not answer (allowlist set): asked again
        (True, "", 503, 2),  # default-open but unverified: asked again
    ],
)
async def test_no_relayed_event_is_routed_before_the_workspace_passes(
    monkeypatch, verdict, identity, status, asked
) -> None:
    from types import SimpleNamespace

    from kiro_crew.slack import enterprise

    calls: List[Any] = []

    def validate(token: str, *, extra_ids: Any = None) -> bool:
        calls.append(token)
        return verdict

    gate = SimpleNamespace(validate_enterprise=validate)
    monkeypatch.setattr(
        "kiro_crew.platform.current_context", lambda: SimpleNamespace(slack_gate=gate)
    )
    # The gate caches the bot's own id only from an auth.test answer.
    monkeypatch.setattr(enterprise, "validated_self_user_id", lambda: identity)
    slack_door, routed, request = _relay_event_door(monkeypatch)
    assert await slack_door(request) == status
    assert await slack_door(request) == status
    assert not routed
    assert len(calls) == asked
    assert (slack_door.workspace_ok is False) is (status == 403)
    from kiro_crew.slack.relay_inbound import relay_door_ready

    # Reconnect reports a refused workspace as not taking events.
    slack_door._orch._slack_relay_door = slack_door
    assert relay_door_ready(slack_door._orch) is (status != 403)
