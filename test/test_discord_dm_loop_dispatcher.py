"""A loop can be armed on a Discord DM: the running transport names its dispatcher.

``POST /api/autonudge`` and the nudge fire path reach the Discord dispatcher only
through ``DiscordTransport.dispatcher``, which finds it as the owner of the bound
``dispatch`` callback. These tests build the transport the way the gateway does, by
driving the real ``maybe_start_discord`` with the real ``DiscordTransport`` and only
the network client and the dispatcher faked, then arm a loop on a DM session through
the real route. The controls show an unwired transport, and one wired to a plain
function, still answer ``None``, so the route keeps refusing when no dispatcher runs.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew import autonudge_authz
from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.dashboard.handlers import autonudge as autonudge_handler
from kiro_crew.discord import gateway as gw
from kiro_crew.discord.transport import DiscordTransport
from kiro_crew.testing.wait import await_until

_USER_ID = "42"
_DM_KEY = f"discord:kirocrew:direct:{_USER_ID}"


class _Client:
    """The Gateway/REST client, with every network call answered in memory."""

    fatal_error = ""

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.message_handler: Any = None
        self.on_close: Any = None
        self.on_state_change: Any = None

    def set_message_handler(self, handler: Any) -> None:
        self.message_handler = handler

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def wait_ready(self, *, timeout: float) -> bool:
        return True

    async def register_application_commands(self, payload: Any) -> bool:
        return True


class _Dispatcher:
    """The Discord dispatcher's authorization and session-key contract."""

    instances: list["_Dispatcher"] = []

    def __init__(self, **kwargs: Any) -> None:
        self.allowed = set(kwargs["allowed_user_ids"])
        self.client: Any = None
        self.transport: Any = None
        self._session_resume = SimpleNamespace(dashboard_state=None)
        _Dispatcher.instances.append(self)

    async def on_interaction(self, *a: Any) -> None:
        return None

    async def handle_message(self, message: Any, **kwargs: Any) -> None:
        return None

    def register_allowed_thread(self, thread_id: str) -> None:
        return None

    async def deliver_spawn_approval(self, *a: Any) -> None:
        return None

    async def _drain_queue(self, *a: Any) -> None:
        return None

    def is_authorized(self, user_id: str) -> bool:
        return user_id in self.allowed

    def current_session_key(self, user_id: str) -> str:
        return f"discord:kirocrew:direct:{user_id}"


class _State:
    """The dashboard state the gateway registers its live transport on."""

    def __init__(self) -> None:
        self.channel_transports: dict[str, Any] = {}
        self._slots: dict[str, Any] = {}
        self.sessions = None
        self.owner_id = ""
        self.discord_connected: Any = None
        self.discord_connect_error: Any = None

    def register_channel_transport(self, transport: Any) -> None:
        self.channel_transports[transport.channel_type] = transport


@pytest.fixture()
def started(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    """Patch the client and dispatcher in; the transport stays the real one."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(_Dispatcher, "instances", [])
    monkeypatch.setattr(gw, "DiscordClient", _Client)
    monkeypatch.setattr(gw, "DiscordDispatcher", _Dispatcher)
    monkeypatch.setattr(gw, "application_command_payload", lambda: [])
    monkeypatch.setattr(gw, "register_channel_delivery", lambda *a: None)
    monkeypatch.setattr(gw, "unregister_channel_delivery", lambda *a: None)
    monkeypatch.setattr(gw, "unregister_drain", lambda *a: None)
    monkeypatch.setattr(gw, "_reopen_owner_dm", lambda *a: None)

    async def _start() -> _State:
        state = _State()
        orch = SimpleNamespace(
            _discord_enabled=True,
            _discord_bot_token="bot-secret",
            _discord_allowed_user_ids=[_USER_ID],
            _discord_allowed_thread_ids=[],
            _discord_allowed_channel_ids=[],
            sessions=object(),
            ctx_builder=object(),
            _cfg=SimpleNamespace(agent=SimpleNamespace(approval_mode="interactive")),
            dashboard_state=state,
        )
        assert await gw.maybe_start_discord(orch) is not None
        for task in list(gw._PENDING_REGISTRATIONS):
            await await_until(task, what="the slash-menu registration")
        return state

    return _start


@pytest.mark.asyncio
async def test_the_started_transport_names_its_dispatcher(started: Any) -> None:
    state = await started()
    transport = state.channel_transports["discord"]
    assert isinstance(transport, DiscordTransport)
    (dispatcher,) = _Dispatcher.instances
    assert transport.dispatcher is dispatcher


@pytest.mark.asyncio
async def test_a_loop_can_be_armed_on_a_discord_dm(
    started: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    state = await started()
    svc = AutoNudgeService(base_dir=tmp_path / "loops")
    monkeypatch.setattr(autonudge_handler, "_autonudge_get", lambda: svc)
    monkeypatch.setattr(
        autonudge_handler, "sel", lambda: SimpleNamespace(log_api_access=lambda **kw: None)
    )
    monkeypatch.setattr(
        autonudge_authz, "sel", lambda: SimpleNamespace(log_tool_invocation=lambda **kw: None)
    )
    app = web.Application()
    app["state"] = state
    request = make_mocked_request("POST", "/api/autonudge", app=app)
    request["user"] = "local-app"
    request["app"] = ""
    request.json = AsyncMock(  # type: ignore[method-assign]
        return_value={"slot_key": _DM_KEY, "message": "keep an eye on the build"}
    )
    try:
        response = await autonudge_handler.api_autonudge_start(request)
        assert isinstance(response.body, bytes)
        body = json.loads(response.body.decode("utf-8"))
        assert response.status == 200, body
        assert body["ok"] is True
        assert svc.get_by_slot(_DM_KEY) is not None
    finally:
        svc.stop()


def test_an_unwired_transport_still_has_no_dispatcher() -> None:
    assert DiscordTransport(_Client()).dispatcher is None  # type: ignore[arg-type]


def test_a_transport_wired_to_a_plain_function_still_has_no_dispatcher() -> None:
    async def _plain(message: Any) -> None:
        return None

    transport = DiscordTransport(_Client(), dispatch=_plain)  # type: ignore[arg-type]
    assert transport.dispatcher is None
