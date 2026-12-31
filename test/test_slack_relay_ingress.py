"""Slack events over the Kiro relay: the service-frame rule, the offer, and the Slack door.

A ``request`` frame with a ``service`` field is the relay's own request for one of
its doors. It reaches its source's handler only, never the dashboard; a frame
without the field reaches the dashboard as before, whatever its ``user`` says.
"""

from __future__ import annotations

import asyncio
import json
import sys
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import MagicMock

import pytest
from relay_client_helpers import ready_frame, valid_message
from slack_gateway_helpers import _HungUpTerminal

from kiro_crew.relay_client import services
from kiro_crew.relay_client.connection import HostConnection, RelayTimings
from kiro_crew.relay_client.ingress import IngressUnreachable
from kiro_crew.relay_client.protocol import FrameError, build_hello, parse_inbound
from kiro_crew.relay_client.streams import HttpStream
from kiro_crew.relay_client.token_source import HostCredential
from kiro_crew.slack import interactions, repeat_clicks
from kiro_crew.slack.events_inbound import SeenCache
from kiro_crew.slack.relay_inbound import RELAY_NO_CLIENT, SlackRelayDoor, connect_relay_door
from kiro_crew.testing.wait import await_until

TEAM = "T0TEAM"
CHANNEL = "C0CHAN"
CALLER = f"svc:slack:{TEAM}:{CHANNEL}"

EVENT = {
    "type": "event_callback",
    "team_id": TEAM,
    "api_app_id": "A0APP",
    "event": {"type": "app_mention", "user": "U0OWNER", "channel": CHANNEL, "ts": "1.1"},
}
CLICK = {
    "type": "block_actions",
    "team": {"id": TEAM},
    "channel": {"id": CHANNEL},
    "user": {"id": "U0OWNER"},
    "container": {"type": "message", "message_ts": "1.1"},
    "actions": [{"action_id": "approve", "block_id": "b", "action_ts": "2.2"}],
}


# ── the frame rule ──


def _service_head(**overrides: Any) -> Dict[str, Any]:
    body = json.dumps(EVENT).encode()
    head = valid_message(
        "frames/request",
        0,
        method="POST",
        path="/slack/events",
        query="",
        headers={"content-length": str(len(body))},
        user=CALLER,
        service="slack",
    )
    head.pop("accessToken", None)
    head.update(overrides)
    return head


def test_a_service_field_that_is_not_a_source_name_is_refused() -> None:
    with pytest.raises(FrameError):
        parse_inbound(json.dumps(_service_head(service="Slack!")))
    with pytest.raises(FrameError):
        parse_inbound(json.dumps(_service_head(service=7)))
    assert parse_inbound(json.dumps(_service_head()))["service"] == "slack"


def test_hello_offers_service_words_only_when_asked() -> None:
    assert not any(f.startswith("svc.") for f in build_hello(client_version="1")["features"])
    hello = build_hello(client_version="1", extra_features=("svc.slack",))
    assert "svc.slack" in hello["features"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("offered", "relay_agrees", "agreed"),
    [
        (("slack",), ["svc.slack"], {"slack"}),
        (("slack",), [], set()),
        # The relay may list a word this Crew never offered; it is not taken.
        ((), ["svc.slack"], set()),
    ],
)
async def test_a_connection_serves_only_the_sources_both_sides_agreed(
    offered, relay_agrees, agreed
) -> None:
    conn = HostConnection(
        session=MagicMock(),
        url="wss://relay.example/v1/host",
        credential=HostCredential(token="a.b.c"),
        ingress=MagicMock(),
        binding=("", ""),
        client_version="1",
        timings=RelayTimings(),
        services=offered,
    )
    ready = ready_frame()
    ready["features"] = [*ready["features"], *relay_agrees]
    await conn._on_ready(parse_inbound(json.dumps(ready)))
    assert conn.agreed_services == agreed


class _Ingress:
    def __init__(self) -> None:
        self.seen: List[Any] = []

    async def open_http(self, request: Any, body: Any) -> Any:
        self.seen.append(request)
        raise IngressUnreachable("stop here")


async def _run(head: Dict[str, Any], *, agreed: frozenset = frozenset({"slack"})):
    sent: List[Dict[str, Any]] = []
    handoffs: List[Any] = []
    ingress = _Ingress()

    async def send(frame: Dict[str, Any], unless: Any = None) -> None:
        sent.append(frame)

    stream = HttpStream(
        parse_inbound(json.dumps(head)),
        send=send,
        ingress=ingress,  # type: ignore[arg-type]
        on_done=lambda _sid: None,
        credit=None,
        first_byte_seconds=50.0,
        services=agreed,
        on_handoff=handoffs.append,
    )
    stream.start()
    stream.feed(json.dumps(EVENT).encode())
    stream.end_body()
    await await_until(asyncio.ensure_future(stream.wait()), what="the stream")
    status = next((f["status"] for f in sent if f["type"] == "response"), None)
    if "service" in head:
        # A service answer never reached the web server: no hand-off outcome.
        assert handoffs == []
    return status, ingress.seen


@pytest.mark.asyncio
async def test_an_agreed_slack_frame_reaches_the_handler_and_not_the_dashboard() -> None:
    got: List[services.ServiceRequest] = []

    async def handler(request: services.ServiceRequest) -> int:
        got.append(request)
        return 200

    services.register_service_handler("slack", handler)
    status, dashboard = await _run(_service_head())
    assert status == 200 and not dashboard
    assert got[0].user == CALLER and json.loads(got[0].body) == EVENT


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("overrides", "agreed", "status"),
    [
        ({}, frozenset(), 403),  # not agreed on this connection
        ({"accessToken": "a.b.c"}, frozenset({"slack"}), 403),  # a person's credential
        ({"service": "github"}, frozenset({"slack"}), 403),  # another source
    ],
)
async def test_a_service_frame_that_is_not_what_it_says_is_refused(
    overrides, agreed, status
) -> None:
    async def handler(request: services.ServiceRequest) -> int:
        raise AssertionError("a refused frame reached the handler")

    services.register_service_handler("slack", handler)
    got, dashboard = await _run(_service_head(**overrides), agreed=agreed)
    assert got == status and not dashboard


@pytest.mark.asyncio
async def test_an_agreed_source_with_no_handler_yet_asks_for_a_retry() -> None:
    status, dashboard = await _run(_service_head())
    assert status == 503 and not dashboard


@pytest.mark.asyncio
async def test_a_frame_without_the_field_reaches_the_dashboard_whatever_its_user() -> None:
    async def handler(request: services.ServiceRequest) -> int:
        raise AssertionError("a person's frame reached the Slack door")

    services.register_service_handler("slack", handler)
    head = _service_head()
    del head["service"]
    _status, dashboard = await _run(head)
    assert [r.user for r in dashboard] == [CALLER]


# ── the Slack door ──


def _orch(*, slack: Any = object()) -> Any:
    return SimpleNamespace(slack=slack, sessions=None, _handler_tasks=set())


def _request(body: Any, *, user: str = CALLER, path: str = "/slack/events"):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    return services.ServiceRequest("slack", "POST", path, user, raw)


@pytest.fixture
def dispatched(monkeypatch) -> List[tuple]:
    calls: List[tuple] = []

    async def dispatch_envelope(orch: Any, seen: Any, kind: str, payload: dict) -> None:
        calls.append((orch, seen, kind, payload))

    monkeypatch.setattr("kiro_crew.slack.events.dispatch_envelope", dispatch_envelope)

    async def workspace_ok(self: Any) -> bool:
        return True

    # The workspace gate is its own test (test_slack_relay_answers.py).
    monkeypatch.setattr(SlackRelayDoor, "_workspace_validated", workspace_ok)
    return calls


@pytest.mark.asyncio
@pytest.mark.parametrize(("body", "kind"), [(EVENT, "events_api"), (CLICK, "interactive")])
async def test_the_door_answers_at_once_and_routes_like_the_socket(dispatched, body, kind) -> None:
    orch, seen = _orch(), SeenCache()
    assert await SlackRelayDoor(orch, seen)(_request(body)) == 200
    await asyncio.gather(*orch._handler_tasks)
    assert dispatched == [(orch, seen, kind, body)]


def _event(event: Dict[str, Any]) -> Dict[str, Any]:
    return {**EVENT, "event": event}


REACTION = _event(
    {
        "type": "reaction_added",
        "user": "U0OWNER",
        "reaction": "eyes",
        "item": {"type": "message", "channel": CHANNEL, "ts": "1.1"},
        "event_ts": "3.3",
    }
)
STOPPED = _event(
    {"type": "agent_session_stopped", "user": "U0OWNER", "channel": CHANNEL, "thread_ts": "1.1"}
)
RENAMED = _event(
    {
        "type": "agent_session_title_changed",
        "user": "U0OWNER",
        "channel": CHANNEL,
        "thread_ts": "1.1",
        "title": "t",
    }
)


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [REACTION, STOPPED, RENAMED])
async def test_a_reaction_and_agent_session_events_route_by_their_channel(dispatched, body) -> None:
    orch, seen = _orch(), SeenCache()
    assert await asyncio.wait_for(SlackRelayDoor(orch, seen)(_request(body)), timeout=30) == 200
    await asyncio.wait_for(asyncio.gather(*orch._handler_tasks), timeout=30)
    assert dispatched == [(orch, seen, "events_api", body)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "event",
    [
        # A reaction's channel is its item's, never another field's.
        {
            **REACTION["event"],
            "channel": CHANNEL,
            "item": {**REACTION["event"]["item"], "channel": "C0OTHER"},
        },
        # A reaction to a file names no channel.
        {**REACTION["event"], "item": {"type": "file", "file": "F0FILE"}},
        {**REACTION["event"], "item": {"type": "file", "channel": CHANNEL}},
        {k: v for k, v in REACTION["event"].items() if k != "item"},
    ],
)
async def test_a_reaction_off_its_callers_channel_is_refused(dispatched, event) -> None:
    orch = _orch()
    assert await SlackRelayDoor(orch, SeenCache())(_request(_event(event))) == 400
    assert not orch._handler_tasks and not dispatched


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("request_", "status"),
    [
        (_request(EVENT, user="svc:slack:T0TEAM:C0OTHER"), 400),
        (_request(b"not json"), 400),
        (_request({"type": "view_submission"}), 400),
        (_request(EVENT, path="/slack/other"), 404),
    ],
)
async def test_the_door_refuses_what_the_relay_never_sends(dispatched, request_, status) -> None:
    orch = _orch()
    assert await SlackRelayDoor(orch, SeenCache())(request_) == status
    assert not orch._handler_tasks and not dispatched


@pytest.mark.asyncio
async def test_the_door_asks_for_a_retry_while_it_cannot_take_an_event(
    dispatched, monkeypatch
) -> None:
    no_client = _orch(slack=None)
    assert await SlackRelayDoor(no_client, SeenCache())(_request(EVENT)) == 503

    async def refuse(*_a: Any, **_k: Any) -> bool:
        return False

    monkeypatch.setattr("kiro_crew.slack.relay_inbound.admit_inbound_callback", refuse)
    restarting = SimpleNamespace(slack=object(), sessions=object(), _handler_tasks=set())
    assert await SlackRelayDoor(restarting, SeenCache())(_request(EVENT)) == 503
    await asyncio.gather(*restarting._handler_tasks)
    assert not dispatched


# ── a button click Slack sent twice ──


@pytest.mark.asyncio
async def test_a_repeated_relayed_click_is_routed_once(dispatched) -> None:
    orch = _orch()
    door = SlackRelayDoor(orch, SeenCache())
    assert await door(_request(CLICK)) == 200
    # The same click again is answered 200 and not routed.
    assert await door(_request(CLICK)) == 200
    # A new click on the same button is a new click.
    other = json.loads(json.dumps(CLICK))
    other["actions"][0]["action_ts"] = "3.3"
    assert await door(_request(other)) == 200
    await asyncio.gather(*orch._handler_tasks)
    assert [c[3]["actions"][0]["action_ts"] for c in dispatched] == ["2.2", "3.3"]


@pytest.mark.asyncio
async def test_a_click_refused_by_admission_stays_retryable(dispatched, monkeypatch) -> None:
    answers = iter([False, True])

    async def admit(*_a: Any, **_k: Any) -> bool:
        return next(answers)

    monkeypatch.setattr("kiro_crew.slack.relay_inbound.admit_inbound_callback", admit)
    orch = SimpleNamespace(slack=object(), sessions=object(), _handler_tasks=set())
    door = SlackRelayDoor(orch, SeenCache())
    assert await door(_request(CLICK)) == 503
    # Slack sends it again once admission reopens: routed, not dropped as a repeat.
    assert await door(_request(CLICK)) == 200
    await asyncio.gather(*orch._handler_tasks)
    assert len(dispatched) == 1


@pytest.mark.asyncio
async def test_socket_mode_click_dispatch_never_checks_for_repeats(monkeypatch) -> None:
    def boom(*_a: Any) -> bool:
        raise AssertionError("socket-mode dispatch called the relay repeat guard")

    monkeypatch.setattr(repeat_clicks, "click_seen_before", boom)
    primed: List[str] = []

    async def prime(user_id: str, orch: Any) -> None:
        primed.append(user_id)
        raise RuntimeError("stop after the access check starts")

    monkeypatch.setattr(interactions, "prime_shared_user", prime)
    for _ in range(2):
        with pytest.raises(RuntimeError):
            await interactions.dispatch(json.loads(json.dumps(CLICK)))
    # Both deliveries reach the handler, as before this change.
    assert primed == ["U0OWNER", "U0OWNER"]


# ── opening the door, and what Reconnect reports ──


def _boot_orch(*, slack: Any) -> Any:
    orch = SimpleNamespace(
        slack=slack, _slack_transport="relay", _slack_connect_error="", _handler_tasks=set()
    )
    orch._slack_relay_door = SlackRelayDoor(orch, SeenCache())
    return orch


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("slack", "permitted", "opened", "error"),
    [
        (object(), True, True, ""),
        (object(), False, False, ""),
        # A door with no client could only answer 503: it is not opened.
        (None, True, False, RELAY_NO_CLIENT),
    ],
)
async def test_the_door_opens_only_when_it_can_answer(slack, permitted, opened, error) -> None:
    from kiro_crew.slack.reconnect import RELAY_MODE_RESTART_NEEDED, reconnect_slack

    orch = _boot_orch(slack=slack)
    door = orch._slack_relay_door
    assert connect_relay_door(orch, permitted) is opened
    assert (services.service_handler("slack") is door) is opened
    assert orch._slack_connect_error == error
    answer = await reconnect_slack(orch)
    assert answer == {
        "connected": opened,
        "connect_error": "" if opened else (error or RELAY_MODE_RESTART_NEEDED),
    }


@pytest.mark.asyncio
async def test_a_hung_up_terminal_does_not_stop_the_door_opening(monkeypatch) -> None:
    """A gateway whose terminal has closed fails every write to stdout; the door's
    line is best-effort, so the door still opens and takes the relayed events."""
    orch = _boot_orch(slack=object())
    monkeypatch.setattr(sys, "stdout", _HungUpTerminal())
    try:
        opened = connect_relay_door(orch, True)
    except OSError as exc:
        pytest.fail(f"the door's line print stopped the door opening: {exc}")
    assert opened is True
    assert services.service_handler("slack") is orch._slack_relay_door


@pytest.mark.asyncio
@pytest.mark.parametrize("bot_token", ["xoxb-own", ""])
async def test_relay_start_up_installs_shared_access_like_the_socket(
    monkeypatch, bot_token
) -> None:
    from kiro_crew.slack import events, relay_inbound

    installed: List[Any] = []
    probed: List[Any] = []

    async def prepared(orch: Any, **kw: Any) -> bool:
        # The door runs the workspace gate on the first event, not start-up.
        assert kw == {"check_workspace": False}
        return True

    monkeypatch.setattr(events, "prepare_slack", prepared)
    monkeypatch.setattr(
        "kiro_crew.slack.web_api.async_web_client", lambda token, proxy=None: ("client", token)
    )
    monkeypatch.setattr(events, "_wire_slack_code_capability_probe", lambda o, c: probed.append(c))
    monkeypatch.setattr("kiro_crew.slack.shared_access.install", installed.append)
    monkeypatch.setattr("kiro_crew.messaging.queue_drain.register_drain", lambda *_a: None)
    orch = SimpleNamespace(_slack_enabled=True, _bot_token=bot_token, _slack_relay_door=None)
    await relay_inbound.init_relay_mode(orch, SeenCache())  # type: ignore[arg-type]
    # The relay-mode client needs no bot token, so it is installed either way.
    expected = [("client", bot_token)]
    assert installed == expected and probed == expected
    assert isinstance(orch._slack_relay_door, SlackRelayDoor)
