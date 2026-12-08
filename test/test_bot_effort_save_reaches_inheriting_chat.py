"""A Bot effort save reaches the Bot's chat when that chat has no effort of its own.

The Bot's own chat usually inherits the Bot's ``reasoning_effort`` (``slot.reasoning_effort``
is ``""``). Its live session resolved that level from the provider factory when it
started, and the save rebuilds the factory for new sessions only ("live sessions
untouched"). Turn admission re-checks only the inherited *model* against the live
session's allocation stamp, so nothing moves an inheriting chat's live session onto
the saved effort: the chat keeps answering at the old level until that session ends.

The test counts the resets the save queues for the chat's next turn (the same signal
the existing ``test_bot_save_resets_bot_chat`` uses for a chat with its own level).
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
BOT_MODEL = "model-the-bot-saved"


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
    cfg.agents[BOT] = KiroCrewAgentConfig(
        kiro_agent="kirocrew",
        workspace="default",
        memory_store="default",
        model=BOT_MODEL,
        reasoning_effort="medium",
    )
    cfg.save()
    state = _make_state(tmp_path)
    # A live session started on the Bot's "medium", or none at all.
    state.sessions.get_provider = MagicMock(return_value=MagicMock() if live else None)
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
async def test_an_editor_effort_save_restarts_an_inheriting_chat_at_its_next_turn(bot):
    await _put(bot.app, {"reasoning_effort": "high"})

    # The save rebuilt the factory for new sessions ...
    bot.state.sessions.refresh_defaults.assert_awaited()
    # ... and the chat's live session, started on "medium", is moved at the next turn.
    assert _queued_resets(bot.state) == 1
    # Never mid-turn: nothing is torn down by the save itself.
    bot.state.sessions.reset.assert_not_called()
    # Nothing of the chat's own changes: it still inherits both.
    assert (bot.chat.model, bot.chat.reasoning_effort) == ("", "")


@pytest.mark.asyncio
async def test_a_cli_effort_edit_restarts_an_inheriting_chat_at_its_next_turn(bot):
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
    # `kirocrew config set agents.atlas.reasoning_effort high`, or a hand edit.
    cfg.agents[BOT].reasoning_effort = "high"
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
async def test_a_model_only_save_leaves_an_inheriting_chats_effort_session_alone(bot):
    # The inherited-model drift is turn admission's (allocation stamp), not this save's.
    await _put(bot.app, {"model": "model-the-person-saved"})

    assert _queued_resets(bot.state) == 0


@pytest.mark.asyncio
async def test_an_inheriting_chat_with_no_live_session_queues_nothing(tmp_path, monkeypatch):
    bot = _bot(tmp_path, monkeypatch, live=False)

    await _put(bot.app, {"reasoning_effort": "high"})

    # Its next session cold-starts through the rebuilt factory on "high".
    assert _queued_resets(bot.state) == 0


@pytest.mark.asyncio
async def test_an_effort_save_over_a_queued_effort_pick_restarts_the_chat(bot):
    from kiro_crew.dashboard.session_control_parts.model_switch import PendingModelPick

    # A session_set_model effort pick queued for the idle chat; the chat itself
    # still runs the Bot's "medium". The save supersedes the pick's effort half.
    bot.chat._pending_model_pick = PendingModelPick(
        model=None,
        caller_session_key="dashboard:chat-9-9",
        caller_tab_id="tab",
        caller_fenced=False,
        pick_gen=bot.chat._model_pick_gen,
        reasoning_effort="max",
        effort_gen=bot.chat._effort_pick_gen,
    )

    await _put(bot.app, {"reasoning_effort": "high"})

    assert _queued_resets(bot.state) == 1
