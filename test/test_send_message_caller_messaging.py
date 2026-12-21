"""A sender no app owns is asked its own messaging grant at the send route.

The MCP tool asks ``capabilities.messaging`` in a process that knows no agent, and a
script cron's ``notify()`` posts to the route with no tool in front of it. So each
egress leg asks the caller's own key, then once for each agent the key runs as,
whose ``task`` profile can refuse but never permit what the first answer refused.
Driven through the real routes and the real profile store; every refusal has a
control that delivers.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from governance_chokepoints_helpers import _isolate  # noqa: F401
from governance_chokepoints_helpers import _install

from kiro_crew.dashboard.handlers import api_send_message, api_update_message
from kiro_crew.dashboard.handlers.messaging import _send_to_channel_target
from kiro_crew.dashboard.slot_ownership import TASK_REVIEW_SLOT_PREFIX, task_review_session_key
from kiro_crew.discord.transport import DiscordTransport
from kiro_crew.platform import governance_profiles as gp

CRON = "cron:job1"
RUN = "subagent:run1"
CHAT = "dashboard:chat1"
TOKEN = "0123abcd"
REVIEW = task_review_session_key("task1", TOKEN)
ROOM = "C0ROOM123"
EDITED_TS = "1712793600.000001"
OWNER_ID = "424242424242424242"
DM_CHANNEL = "999000111222333444"


@web.middleware
async def _internal(request: web.Request, handler: Any) -> web.StreamResponse:
    """Stand in for ``token_auth_middleware`` after an internal-secret match."""
    request["internal_auth"] = True
    return await handler(request)


@pytest.fixture(autouse=True)
def _no_policy() -> None:
    _install(None)


@pytest.fixture(autouse=True)
def _audit():
    with patch("kiro_crew.sel.sel") as factory:
        factory.return_value = MagicMock()
        yield


def _messaging(name: str, bind_type: str, bind_id: str, enabled: bool) -> None:
    assert gp._PROFILES_DIR is not None
    (gp._PROFILES_DIR / f"{name}.json").write_text(
        json.dumps(
            {
                "name": name,
                "bind": {"type": bind_type, "id": bind_id},
                "capabilities": {"messaging": {"enabled": enabled}},
            }
        ),
        encoding="utf-8",
    )
    gp.reset_store()


def _slack() -> MagicMock:
    slack = MagicMock()
    slack.open_dm = AsyncMock(return_value="D_OWNER")
    slack.post_message = AsyncMock(return_value="1712793600.000009")
    slack.update_message = AsyncMock()
    return slack


def _tab(state: MagicMock, name: str, agent: str, app: str = "", linked: str = "") -> None:
    """Open tab *name* on *state*, running on *linked* or its own name's key, idle."""
    slot = MagicMock()
    slot.key, slot.agent, slot._app, slot.linked_session_key = name, agent, app, linked
    slot._active_turn_session_key = ""
    state._slots[name] = slot


def _state(
    slack: MagicMock, *, run_agent: str = "", chat_agent: str = "", chat_app: str = ""
) -> MagicMock:
    state = MagicMock()
    state.slack_client = slack
    state.owner_id = "U_OWNER"
    state.get_channel_transport = MagicMock(return_value=None)
    state.channel_transports = {}
    state._slots = {}
    state.get_slot = lambda name: state._slots.get(name)
    if chat_agent:
        _tab(state, "chat1", chat_agent, chat_app)
    run = MagicMock(id="run1", agent=run_agent, done=False, conversation_key=RUN)
    state.subagents._agents = {"run1": run} if run_agent else {}
    return state


def _discord() -> tuple[MagicMock, DiscordTransport]:
    client = MagicMock()
    client.create_dm_channel = AsyncMock(return_value=DM_CHANNEL)
    client.send_message = AsyncMock(return_value="1234567890")
    client.is_thread_channel = AsyncMock(return_value=True)
    return client, DiscordTransport(client, allowed_user_ids=(OWNER_ID,), allowed_thread_ids=())


async def _post(state: MagicMock, path: str, body: dict, key: str) -> tuple[int, dict]:
    app = web.Application(middlewares=[_internal])
    app.router.add_post("/api/send-message", api_send_message)
    app.router.add_post("/api/update-message", api_update_message)
    app["state"] = state
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(path, json=body, headers={"X-Session-Key": key})
        return resp.status, await resp.json()


class TestAScriptCronsNotify:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("enabled", [False, True])
    async def test_the_cron_profile_decides_the_send(self, enabled: bool) -> None:
        """The body ``notify()`` posts, with the ``cron`` surface's messaging switch."""
        _messaging("cron", "surface", "cron", enabled)
        slack = _slack()
        status, data = await _post(
            _state(slack), "/api/send-message", {"text": "done", "caller_session": CRON}, CRON
        )
        if enabled:
            assert status == 200, data
            assert data["delivered_to"] == "slack"
            slack.post_message.assert_awaited_once()
        else:
            assert status == 403, data
            assert data["code"] == "channel_not_permitted"
            slack.open_dm.assert_not_called()
            slack.post_message.assert_not_called()


class TestAnAgentsTaskProfile:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("agent", ["researcher", "writer"])
    async def test_it_refuses_only_its_own_agent(self, agent: str) -> None:
        _messaging("researcher-lock", "task", "researcher", False)
        slack = _slack()
        status, data = await _post(
            _state(slack, run_agent=agent),
            "/api/send-message",
            {"text": "hi", "session": "slack"},
            RUN,
        )
        if agent == "researcher":
            assert status == 403, data
            assert data["code"] == "channel_not_permitted"
            slack.post_message.assert_not_called()
        else:
            assert status == 200, data
            slack.post_message.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_it_binds_a_dashboard_chat_on_its_agent(self) -> None:
        _messaging("researcher-lock", "task", "researcher", False)
        slack = _slack()
        status, data = await _post(
            _state(slack, chat_agent="researcher"),
            "/api/send-message",
            {"text": "hi", "session": "slack"},
            CHAT,
        )
        assert status == 403, data
        slack.post_message.assert_not_called()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("agent", ["researcher", "writer"])
    async def test_it_binds_a_task_runner_result_chat_on_its_agent(self, agent: str) -> None:
        """The tab is ``task-review-<token>``, its turns run on the run's chat key."""
        _messaging("researcher-lock", "task", "researcher", False)
        slack = _slack()
        state = _state(slack)
        _tab(state, f"{TASK_REVIEW_SLOT_PREFIX}{TOKEN}", agent, linked=REVIEW)
        status, data = await _post(
            state, "/api/send-message", {"text": "hi", "session": "slack"}, REVIEW
        )
        if agent == "researcher":
            assert status == 403, data
            assert data["code"] == "channel_not_permitted"
            slack.post_message.assert_not_called()
        else:
            assert status == 200, data
            slack.post_message.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_it_cannot_turn_on_what_the_surface_turns_off(self) -> None:
        _messaging("subagent", "surface", "subagent", False)
        _messaging("researcher-open", "task", "researcher", True)
        slack = _slack()
        status, data = await _post(
            _state(slack, run_agent="researcher"),
            "/api/send-message",
            {"text": "hi", "session": "slack"},
            RUN,
        )
        assert status == 403, data
        slack.post_message.assert_not_called()

    @pytest.mark.asyncio
    async def test_with_no_profile_the_send_is_delivered(self) -> None:
        slack = _slack()
        status, data = await _post(
            _state(slack, run_agent="researcher"),
            "/api/send-message",
            {"text": "hi", "session": "slack"},
            RUN,
        )
        assert status == 200, data
        slack.post_message.assert_awaited_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("agent", ["researcher", "writer"])
    async def test_it_refuses_a_configured_target(self, agent: str) -> None:
        _messaging("researcher-lock", "task", "researcher", False)
        client, transport = _discord()
        state = _state(_slack(), run_agent=agent)
        state.channel_transports = {"discord": transport}
        body = {
            "text": "hi",
            "channel_type": "discord",
            "target_id": f"user:{OWNER_ID}",
            "caller_session": RUN,
        }
        status, data = await _post(state, "/api/send-message", body, RUN)
        if agent == "researcher":
            assert status == 403, data
            assert data["code"] == "channel_not_permitted"
            client.create_dm_channel.assert_not_called()
            client.send_message.assert_not_called()
        else:
            assert status == 200, data
            client.send_message.assert_awaited_once_with(DM_CHANNEL, "hi")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("agent", ["researcher", "writer"])
    async def test_it_refuses_an_edit(
        self, agent: str, _floor_monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _floor_monkeypatch.setattr(
            "kiro_crew.slack.handler.is_tracked_channel", lambda cid: cid == ROOM
        )
        _messaging("researcher-lock", "task", "researcher", False)
        slack = _slack()
        body = {"channel": ROOM, "ts": EDITED_TS, "text": "edited"}
        status, data = await _post(_state(slack, run_agent=agent), "/api/update-message", body, RUN)
        if agent == "researcher":
            assert status == 403, data
            slack.update_message.assert_not_called()
        else:
            assert status == 200, data
            slack.update_message.assert_awaited_once()


class TestAnAppsAgent:
    """An app's own profile answers for the app, never for the agent its chat runs as."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("agent", ["researcher", "writer"])
    async def test_its_task_profile_refuses_under_the_apps_own_profile(self, agent: str) -> None:
        _messaging("helper-app", "app", "helper", True)
        _messaging("researcher-lock", "task", "researcher", False)
        slack = _slack()
        status, data = await _post(
            _state(slack, chat_agent=agent, chat_app="helper"),
            "/api/send-message",
            {"text": "hi", "session": "slack"},
            CHAT,
        )
        if agent == "researcher":
            assert status == 403, data
            slack.post_message.assert_not_called()
        else:
            assert status == 200, data
            slack.post_message.assert_awaited_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("agent", ["researcher", "writer"])
    async def test_its_task_profile_refuses_a_configured_target(self, agent: str) -> None:
        _messaging("researcher-lock", "task", "researcher", False)
        client, transport = _discord()
        state = _state(_slack(), chat_agent=agent, chat_app="helper")
        state.channel_transports = {"discord": transport}
        body = {
            "text": "hi",
            "channel_type": "discord",
            "target_id": f"user:{OWNER_ID}",
            "caller_session": CHAT,
        }
        status, data = await _post(state, "/api/send-message", body, CHAT)
        if agent == "researcher":
            assert status == 403, data
            assert data["code"] == "channel_not_permitted"
            client.send_message.assert_not_called()
        else:
            assert status == 200, data
            client.send_message.assert_awaited_once_with(DM_CHANNEL, "hi")


class TestTheGatewaysOwnCronDelivery:
    @pytest.mark.asyncio
    async def test_a_persons_pinned_cron_output_is_not_asked(self) -> None:
        """The configured-target leg the gateway sends cron output and failure alerts on."""
        _messaging("cron", "surface", "cron", False)
        client, transport = _discord()
        state = _state(_slack())
        state.channel_transports = {"discord": transport}
        sent = await _send_to_channel_target(
            state, "discord", f"user:{OWNER_ID}", "cron failed", caller_session=CRON
        )
        assert sent.status == 200
        client.send_message.assert_awaited_once_with(DM_CHANNEL, "cron failed")
