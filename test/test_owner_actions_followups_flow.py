"""Owner actions: the request flow's waits, deadline, registry and asking chat."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.owner_actions import callers, channel_carrier, executor, request_kinds
from kiro_crew.owner_actions import requests as flow

APP = "fleet-app"
OWNER = callers.AskingChat(callers.OWNER_CHAT, "dashboard:s1", "s1")


class _Carrier:
    name = "fake"

    def __init__(self) -> None:
        self.asked: list[Any] = []

    def serves(self, chat: callers.AskingChat) -> bool:
        return True

    async def ask(self, state: Any, req: Any) -> bool:
        self.asked.append(req)
        return True

    async def standing(self, state: Any, req: Any) -> Any:
        return None

    async def still_open(self, state: Any, req: Any) -> Any:
        return None


@pytest.fixture()
def ready(monkeypatch) -> SimpleNamespace:
    world = SimpleNamespace(
        carrier=_Carrier(), check_secs=0.0, performed=[], act_secs=0.0
    )  # flake-ok: fake delays

    async def resolve(state: Any, args: dict, app: str) -> dict:
        await asyncio.sleep(world.check_secs)
        return {"destination": args["destination"], "user": "builder", "host_key_checked": True}

    async def perform(state: Any, kind: str, args: dict, actor: Any) -> tuple[int, dict]:
        world.performed.append(kind)
        await asyncio.sleep(world.act_secs)
        return 201, {"ok": True}

    spec = request_kinds.REQUEST_KINDS["host.attach"]
    monkeypatch.setitem(
        request_kinds.REQUEST_KINDS,
        "host.attach",
        spec.__class__(**{**spec.__dict__, "resolve": resolve}),
    )
    monkeypatch.setattr(executor, "perform", perform)
    monkeypatch.setattr(flow, "_declared_kinds", lambda app: frozenset({"host.attach"}))
    monkeypatch.setattr("kiro_crew.apps.manager.is_app_enabled", lambda app: True)
    monkeypatch.setattr(flow, "_app_label", lambda app: "Fleet")
    monkeypatch.setattr(flow, "CARRIERS", [world.carrier])
    monkeypatch.setattr(flow, "DECIDERS", [])
    return world


async def _handle(state: Any, **kw: Any) -> dict:
    kw.setdefault("wait_secs", 0)  # flake-ok: zero means no wait
    return await flow.handle(
        state,
        app=APP,
        tool="fleet_attach",
        kind="host.attach",
        args={"destination": "b@box"},
        chat=OWNER,
        **kw,
    )


@pytest.mark.parametrize(
    "waits,state", [(True, flow.OWNER_NO_ANSWER), (False, flow.ASKED)], ids=["waits", "no wait"]
)
def test_a_waiting_tool_with_no_time_left_hears_no_answer_not_asked(ready, waits, state) -> None:
    out = asyncio.run(_handle(SimpleNamespace(), waits=waits))
    assert out["state"] == state and len(ready.carrier.asked) == 1


def test_facts_still_being_read_at_the_deadline_ask_nobody(ready, monkeypatch) -> None:
    monkeypatch.setattr(flow, "MIN_ACT_SECS", 0.05)  # flake-ok: a product floor, no wait
    ready.check_secs = 30.0

    async def scenario() -> dict:
        deadline = asyncio.get_running_loop().time() + 0.05
        return await asyncio.wait_for(
            _handle(SimpleNamespace(), wait_secs=30, deadline=deadline), 10  # flake-ok: hang guard
        )

    out = asyncio.run(scenario())
    assert (out["state"], out["code"]) == (flow.REFUSED, flow.FACTS_NOT_IN_TIME)
    assert ready.carrier.asked == []


def test_the_check_and_the_action_share_the_tools_deadline(ready, monkeypatch) -> None:
    monkeypatch.setattr(flow, "MIN_ACT_SECS", 0.05)  # flake-ok: a product floor, no wait

    async def granted(*_args: Any) -> str:
        return "grant:g1"

    monkeypatch.setattr(flow, "DECIDERS", [granted])
    ready.check_secs, ready.act_secs = 0.2, 20.0

    async def scenario() -> tuple[dict, float]:
        loop = asyncio.get_running_loop()
        state = SimpleNamespace()
        start = loop.time()
        out = await _handle(  # flake-ok: upper bounds only, never waited out
            state, wait_secs=10, act_secs=10, deadline=start + 0.4
        )
        spent = loop.time() - start
        for task in list(state.owner_action_tasks):
            task.cancel()
        return out, spent

    out, spent = asyncio.run(scenario())
    assert out["state"] == flow.APPROVED and spent < 5


@pytest.mark.parametrize("waits", [True, False])
def test_the_route_gives_the_flow_the_tools_deadline(monkeypatch, waits) -> None:
    from test_owner_actions_request import TOOL

    from kiro_crew.dashboard.handlers import owner_actions as route
    from kiro_crew.mcp_tools import app_tools_owner_actions as relay

    # The answer has to leave the gateway before the relay's post gives up.
    assert route._REPLY_SLACK_SECS < relay._POST_SLACK_SECS
    body = {"tool": TOOL, "request": {"kind": "host.attach", "wait": waits}, "wait_secs": 40}

    async def scenario() -> tuple[dict, float]:
        seen: dict[str, Any] = {}

        async def spy(state: Any, **kw: Any) -> dict:
            seen.update(kw)
            return {"state": "done", "kind": kw["kind"]}

        start = asyncio.get_running_loop().time()
        monkeypatch.setattr(flow, "handle", spy)
        await _post_route_with(monkeypatch, spy, body)
        return seen, start

    seen, start = asyncio.run(scenario())
    assert seen["waits"] is waits
    assert 40 + route._REPLY_SLACK_SECS - 1 < seen["deadline"] - start < 40 + 10
    assert seen["wait_secs"] == (40 if waits else 0)


async def _post_route_with(monkeypatch, handle: Any, body: dict[str, Any]) -> None:
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.handlers import owner_actions as route

    async def chat(_request: Any) -> callers.AskingChat:
        return OWNER

    monkeypatch.setattr(flow, "DECIDERS", [])
    monkeypatch.setattr(flow, "CARRIERS", [])
    monkeypatch.setattr(callers, "asking_chat", chat)
    monkeypatch.setattr(route, "_tool_app", lambda name: (APP, True))
    monkeypatch.setattr(route, "approval_wait_limit", lambda: 600.0)

    @web.middleware
    async def auth(request: web.Request, handler: Any) -> web.StreamResponse:
        request["internal_auth"] = True
        return await handler(request)

    app = web.Application(middlewares=[auth])
    app["state"] = SimpleNamespace()
    app.router.add_post(route.REQUEST_PATH, route.api_owner_action_request)
    async with TestClient(TestServer(app)) as client:
        assert (await client.post(route.REQUEST_PATH, json=body)).status == 200


def test_the_no_answer_sentence_is_the_carriers_own(ready) -> None:
    req = SimpleNamespace(kind="host.attach", id="r1", card_id="")
    channel = flow._no_answer(req, channel_carrier.CARRIER)["message"]
    card = flow._no_answer(req, ready.carrier)["message"]
    assert channel == channel_carrier.NO_ANSWER_YET and "hour" not in channel
    assert card == flow.sentence(flow.OWNER_NO_ANSWER)


def test_a_yes_for_an_app_disabled_meanwhile_does_nothing(ready, monkeypatch) -> None:
    async def granted(*_args: Any) -> str:
        return "grant:g1"

    monkeypatch.setattr(flow, "DECIDERS", [granted])
    monkeypatch.setattr("kiro_crew.apps.manager.is_app_enabled", lambda app: False)
    out = asyncio.run(_handle(SimpleNamespace()))
    assert (out["state"], out["code"]) == (flow.REFUSED, flow.APP_NOT_ENABLED)
    assert ready.performed == []


def test_the_registry_makes_room_without_dropping_a_waited_on_request(monkeypatch) -> None:
    monkeypatch.setattr(flow, "MAX_REQUESTS", 3)
    state = SimpleNamespace()

    def req(rid: str) -> flow.OwnerRequest:
        return flow.OwnerRequest(rid, "host.attach", APP, "t", {}, {}, "", "k", "s1")

    waited, idle, answered = req("waited"), req("idle"), req("answered")
    for r in (waited, idle, answered):
        flow.remember(state, r)
    waited.waiting = 1
    answered.answer = {"state": flow.DONE}
    flow.remember(state, req("new"))
    assert set(state.owner_action_requests) == {"waited", "idle", "new"}
    idle.waiting = 1
    state.owner_action_requests["new"].waiting = 1
    # Nothing may go: the new request is refused before anybody is asked.
    asked: list[str] = []

    async def ask(_state: Any, shown: flow.OwnerRequest) -> bool:
        asked.append(shown.id)
        return True

    async def standing(_state: Any, _req: flow.OwnerRequest) -> None:
        return None

    carrier = SimpleNamespace(ask=ask, standing=standing)
    assert asyncio.run(flow.ask_owner(state, carrier, req("newer"))) is None
    assert asked == [] and set(state.owner_action_requests) == {"waited", "idle", "new"}


def test_a_fallback_tool_call_asks_the_owner_as_a_listed_one_does(monkeypatch) -> None:
    from kiro_crew.mcp_tools import app_tools

    posts: list[str] = []

    def post(path: str, body: dict, **_kw: Any) -> dict:
        posts.append(path)
        if path == "/api/owner-actions/agent/request":
            return {"state": "asked", "kind": "host.attach"}
        return {"owner_action": {"kind": "host.attach", "args": {}}}

    monkeypatch.setattr(app_tools.mcp_core, "_post", post)
    monkeypatch.setattr(app_tools.mcp_core, "require_strict_session_key", lambda r: ("k", ""))
    text = app_tools._undeclared_call("fleet_attach", {})
    assert posts[-1] == "/api/owner-actions/agent/request" and '"asked"' in text


def test_a_channel_turn_on_a_resumed_dashboard_session_asks_on_the_channel() -> None:
    from kiro_crew.messaging.link import channel_driver, driving

    state = SimpleNamespace(get_slot=lambda key: None, _slots={})
    assert callers._classify_slot(state, "dashboard:s1").kind == callers.ABSENT
    with driving("dashboard:s1", "discord:main:direct:42"):
        chat = callers._classify_slot(state, "dashboard:s1")
    assert (chat.kind, chat.session_key) == (callers.CHANNEL, "discord:main:direct:42")
    assert channel_driver("dashboard:s1") == ""


@pytest.mark.asyncio
async def test_a_resumed_discord_turn_marks_the_session_it_drives(monkeypatch) -> None:
    from unittest import mock

    from test_discord_dispatcher import _dispatcher

    from kiro_crew.discord import transport_dispatch as td_mod
    from kiro_crew.messaging.link import channel_driver
    from kiro_crew.messaging.transport import InboundMessage

    d, _cli, sess = _dispatcher({"u1"})
    sess.is_busy = lambda key: False
    d._session_resume.route = mock.AsyncMock(
        return_value=td_mod.RoutingDecision(resumed_key="dashboard:s1")
    )
    seen: list[str] = []

    class _Turns:
        async def answer(self, asker: Any, *args: Any, **kwargs: Any) -> Any:
            seen.append(channel_driver(asker.session_key))
            return SimpleNamespace(stop_reason=None, monitor=None, landed=False)

    monkeypatch.setattr(d, "_channel_turns", lambda images=(), question=None: _Turns())
    monkeypatch.setattr(td_mod, "_drains_after", lambda *a, **k: False)
    msg = InboundMessage(
        channel_type="discord", user_id="u1", conversation_id="c1", text="hello", person_origin=True
    )
    await d.handle_message(msg)
    assert seen == [d._session_key("u1", "")] and channel_driver("dashboard:s1") == ""


@pytest.mark.asyncio
async def test_a_resumed_telegram_turn_marks_the_session_it_drives(monkeypatch) -> None:
    from unittest.mock import AsyncMock

    from test_telegram_dispatcher import _dispatcher

    from kiro_crew.messaging.link import channel_driver
    from kiro_crew.messaging.transport import InboundMessage
    from kiro_crew.telegram.transport_dispatch import RoutingDecision

    d, _cli, sess = _dispatcher({7})
    sess.is_busy = lambda key: False
    d._session_resume.route = AsyncMock(return_value=RoutingDecision(resumed_key="dashboard:s1"))
    seen: list[str] = []

    async def run_turn(msg: Any, text: str, *, session_key: str, **kw: Any) -> bool:
        seen.append(channel_driver(session_key))
        return False

    monkeypatch.setattr(d, "_run_turn", run_turn)
    await d.handle_message(
        InboundMessage(channel_type="telegram", user_id="7", conversation_id="7", text="hello")
    )
    assert (
        len(seen) == 1 and seen[0].startswith("telegram:") and channel_driver("dashboard:s1") == ""
    )
