"""Setting a Bot back to Auto reaches the Bot's chat when that chat inherits its model.

The Bot's own chat usually holds no model of its own (``slot.model`` is ``""``) and
runs the Bot's. Its live session was started on the Bot's pin, and the allocation
stamp records it. Turn admission compares that stamp only with a concrete inherited
model, so when the Bot goes back to Auto with the Default Model on Auto too, the turn
has nothing to compare it with. The save itself has to queue the reset, or the chat
keeps answering on the old pin until its live session ends.

The test counts the resets the save queues for the chat's next turn, the signal
``test_bot_save_resets_bot_chat`` uses for a chat with a model of its own.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig

BOT = "atlas"
KEY = "member-atlas-0123456789ab"
OLD_PIN = "model-the-bot-pinned"


@pytest.fixture(autouse=True)
def _owner_caller(_floor_monkeypatch):
    """Exercise the agent handler past its owner-auth boundary."""
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )


def _bot(tmp_path, monkeypatch, *, live: bool):
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.handlers import api_kirocrew_agent_update

    cfg = KiroCrewConfig.load()
    cfg.agent.model = "auto"
    cfg.agents[BOT] = KiroCrewAgentConfig(
        kiro_agent="kirocrew",
        workspace="default",
        memory_store="default",
        model=OLD_PIN,
        reasoning_effort="medium",
    )
    cfg.save()
    state = _make_state(tmp_path)
    # A live session started on the Bot's pin, or none at all.
    state.sessions.get_provider = MagicMock(return_value=MagicMock() if live else None)
    state.sessions.allocation_requested_model = MagicMock(return_value=OLD_PIN if live else "")
    state.sessions.refresh_defaults = AsyncMock()
    monkeypatch.setattr(chat_handlers, "schedule_eager_spawn", MagicMock(return_value=None))
    # The Bot's own chat with no model or effort of its own: it runs the Bot's.
    chat = state.get_or_create_slot(KEY, agent=BOT, mode="member")
    assert (chat.model, chat.reasoning_effort) == ("", "")
    app = web.Application()
    app.router.add_put("/api/agents/{name}", api_kirocrew_agent_update)
    app["state"] = state
    return SimpleNamespace(state=state, chat=chat, app=app)


@pytest.fixture()
def bot(tmp_path, monkeypatch):
    return _bot(tmp_path, monkeypatch, live=True)


async def _put(app, body) -> None:
    async with TestClient(TestServer(app)) as client:
        resp = await client.put(f"/api/agents/{BOT}", json=body)
        assert resp.status == 200, await resp.text()


def _queued_resets(state) -> int:
    """How many of the Bot's chats owe their live session a reset at the next turn."""
    return sum(
        1
        for s in state._slots.values()
        if s.mode == "member" and s._pending_reset_history_key == f"dashboard:{KEY}"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("auto", ["auto", ""])
async def test_an_editor_save_to_auto_restarts_an_inheriting_chat_at_its_next_turn(bot, auto):
    await _put(bot.app, {"model": auto})

    assert KiroCrewConfig.load().agents[BOT].model in ("", "auto")
    # The chat's live session, started on the old pin, is moved at the next turn.
    assert _queued_resets(bot.state) == 1
    # Never mid-turn: nothing is torn down by the save itself.
    bot.state.sessions.reset.assert_not_called()
    # Nothing of the chat's own changes: it still inherits both.
    assert (bot.chat.model, bot.chat.reasoning_effort) == ("", "")


@pytest.mark.asyncio
@pytest.mark.parametrize("held", ["queued model pick", "jev route"])
async def test_a_save_to_auto_restarts_an_inheriting_chat_that_holds_a_pick_or_route(bot, held):
    from kiro_crew.dashboard.session_control_parts.model_switch import PendingModelPick

    # The chat still runs the Bot's old pin; the save supersedes what it holds.
    if held == "jev route":
        bot.chat.jev_route = True
    else:
        bot.chat._pending_model_pick = PendingModelPick(
            model="model-the-chat-picked",
            caller_session_key="dashboard:chat-9-9",
            caller_tab_id="tab",
            caller_fenced=False,
            pick_gen=bot.chat._model_pick_gen,
            reasoning_effort=None,
            effort_gen=bot.chat._effort_pick_gen,
        )

    await _put(bot.app, {"model": "auto"})

    assert _queued_resets(bot.state) == 1
    bot.state.sessions.reset.assert_not_called()


@pytest.mark.asyncio
async def test_a_cli_edit_to_auto_restarts_an_inheriting_chat_at_its_next_turn(bot):
    from kiro_crew.config.live import ConfigChange, diff_config_docs, watch_document
    from kiro_crew.dashboard.server import _register_config_watch
    from kiro_crew.testing.wait import finished

    # The per-test guard resets config.live on both sides.
    app = web.Application()
    _register_config_watch(app, bot.state, None)
    subs = {s.name: s for s in app["config_watch_subscriptions"]}
    apply = subs["bot_chat.follow"].callback()
    old = KiroCrewConfig.load()
    cfg = KiroCrewConfig.load()
    # `kirocrew config set agents.atlas.model auto`, or a hand edit.
    cfg.agents[BOT].model = "auto"
    cfg.save()
    new = KiroCrewConfig.load()
    changed = diff_config_docs(watch_document(old), watch_document(new))
    apply(ConfigChange(old=old, new=new, changed=changed))
    # The applier hands the clear to a tracked task; wait for exactly those.
    follows = [t for t in bot.state._background_tasks if t.get_name() == "bot-chat-follow"]
    await finished(asyncio.gather(*follows), "the Bot chat follow tasks")

    assert _queued_resets(bot.state) == 1
    bot.state.sessions.reset.assert_not_called()


@pytest.mark.asyncio
async def test_a_save_to_another_pin_leaves_the_reset_to_the_turn(bot):
    # A concrete new pin is what turn admission compares the stamp with.
    await _put(bot.app, {"model": "model-the-bot-pins-next"})

    assert _queued_resets(bot.state) == 0


@pytest.mark.asyncio
async def test_an_inheriting_chat_with_no_live_session_queues_nothing(tmp_path, monkeypatch):
    bot = _bot(tmp_path, monkeypatch, live=False)

    await _put(bot.app, {"model": "auto"})

    # Its next session cold-starts through the rebuilt factory on Auto.
    assert _queued_resets(bot.state) == 0
