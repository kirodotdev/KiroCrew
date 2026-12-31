"""Saving a Bot's model or effort brings the Bot's own chat back onto the Bot's values.

The Bot's chat can hold a model and effort of its own that outrank the Bot's profile
on every turn, and that chat shows no control for them. A save of the Bot's
``model`` or ``reasoning_effort`` through ``PUT /api/agents/{name}`` (the editor, the
Profile card and the Bot's ``set_model`` card) that changes the stored value clears
that field's own value in the Bot's own chat,
so the turn's selection (``slot.model or <Bot's model>``, and the effort override
``slot.reasoning_effort or None``) lands on the Bot's value.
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
BOT_MODEL = "claude-opus-5.5"
OLD_MODEL = "claude-opus-4.8"
NEW_MODEL = "claude-sonnet-5"


def _turn_selection(slot, cfg: KiroCrewConfig) -> tuple[str, str | None]:
    """What a turn asks for, as ``turn_admission`` selects it."""
    agent = cfg.agents[BOT]
    return (
        slot.model or agent.model or "",
        slot.reasoning_effort or agent.reasoning_effort or None,
    )


@pytest.fixture(autouse=True)
def _owner_caller(_floor_monkeypatch):
    """Exercise the agent handler past its owner-auth boundary."""
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )


@pytest.fixture()
def bot(tmp_path, monkeypatch):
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
    # A live session, so a clear queues the reset the next turn runs.
    state.sessions.get_provider = MagicMock(return_value=MagicMock())
    state.sessions.refresh_defaults = AsyncMock()
    monkeypatch.setattr(chat_handlers, "schedule_eager_spawn", MagicMock(return_value=None))
    chat = state.get_or_create_slot(KEY, agent=BOT, mode="member", model=OLD_MODEL)
    chat.reasoning_effort = "max"
    app = web.Application()
    app.router.add_put("/api/agents/{name}", api_kirocrew_agent_update)
    app["state"] = state
    return SimpleNamespace(state=state, chat=chat, app=app)


async def _put(app, body) -> None:
    async with TestClient(TestServer(app)) as client:
        resp = await client.put(f"/api/agents/{BOT}", json=body)
        assert resp.status == 200, await resp.text()


class TestTheEditorSave:
    @pytest.mark.asyncio
    async def test_saving_the_bots_effort_moves_the_chat_onto_it(self, bot):
        await _put(bot.app, {"reasoning_effort": "high"})

        assert bot.chat.reasoning_effort == ""
        assert _turn_selection(bot.chat, KiroCrewConfig.load())[1] == "high"
        # The live session started on "max" is restarted at the next turn, not now.
        assert bot.chat._pending_reset_history_key == f"dashboard:{KEY}"
        bot.state.sessions.reset.assert_not_called()
        # Only the saved field: the chat's own model stays.
        assert bot.chat.model == OLD_MODEL

    @pytest.mark.asyncio
    async def test_saving_the_bots_model_moves_the_chat_onto_it(self, bot):
        await _put(bot.app, {"model": NEW_MODEL})

        assert bot.chat.model == ""
        assert _turn_selection(bot.chat, KiroCrewConfig.load())[0] == NEW_MODEL
        assert bot.chat._pending_reset_history_key == f"dashboard:{KEY}"
        bot.state.sessions.reset.assert_not_called()
        assert bot.chat.reasoning_effort == "max"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("record", ["_active_fallback_model", "_refusal_fallback_primary"])
    # The chat's own model equals the Bot's, or it has none and inherits the Bot's.
    @pytest.mark.parametrize("own_model", [BOT_MODEL, ""])
    async def test_a_save_moves_a_chat_off_a_serving_fallback(self, bot, record, own_model):
        # A fallback serves the session, so the wire model is not the Bot's.
        bot.chat.model = own_model
        setattr(bot.chat, record, OLD_MODEL)

        await _put(bot.app, {"model": NEW_MODEL})

        assert bot.chat.model == ""
        assert bot.chat._pending_reset_history_key == f"dashboard:{KEY}"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "body",
        [
            # A rename or description edit that still carries the stored values.
            {"model": BOT_MODEL, "reasoning_effort": "medium", "display_name": "Atlas"},
            {"description": "unrelated"},
            # A card or a Profile row naming the value the Bot already has.
            {"model": BOT_MODEL},
            {"reasoning_effort": "medium"},
        ],
    )
    async def test_a_save_that_changes_neither_keeps_the_chats_picks(self, bot, body):
        await _put(bot.app, body)

        assert (bot.chat.model, bot.chat.reasoning_effort) == (OLD_MODEL, "max")
        assert _turn_selection(bot.chat, KiroCrewConfig.load()) == (OLD_MODEL, "max")
        assert not bot.chat._pending_reset_history_key

    @pytest.mark.asyncio
    async def test_a_model_change_with_the_stored_effort_clears_only_the_model(self, bot):
        # The effort in the body equals the Bot's, so the chat's own effort stays.
        await _put(bot.app, {"model": NEW_MODEL, "reasoning_effort": "medium"})

        assert (bot.chat.model, bot.chat.reasoning_effort) == ("", "max")

    @pytest.mark.asyncio
    async def test_an_auto_bot_model_leaves_the_chat_inheriting(self, bot):
        await _put(bot.app, {"model": "auto"})

        assert bot.chat.model == ""
        assert KiroCrewConfig.load().agents[BOT].model == ""

    @pytest.mark.asyncio
    async def test_a_model_pick_made_after_the_save_wins_until_the_next_save(self, bot):
        await _put(bot.app, {"model": NEW_MODEL})
        assert bot.chat.model == ""
        # `/model` typed in the chat afterwards.
        bot.chat.model = OLD_MODEL

        await _put(bot.app, {"description": "unrelated"})
        assert _turn_selection(bot.chat, KiroCrewConfig.load())[0] == OLD_MODEL

        await _put(bot.app, {"model": BOT_MODEL})
        assert bot.chat.model == ""

    @pytest.mark.asyncio
    async def test_other_chats_and_the_bots_workers_keep_their_own_picks(self, bot):
        plain = bot.state.get_or_create_slot("chat-1-1", agent=BOT, model=OLD_MODEL)
        plain.reasoning_effort = "max"
        worker = bot.state.get_or_create_slot("chat-2-2", agent=BOT, model=OLD_MODEL)
        worker.reasoning_effort = "max"
        worker._created_by = f"dashboard:{KEY}"

        await _put(
            bot.app,
            {
                "model": NEW_MODEL,
                "reasoning_effort": "high",
                "worker_model": "auto",
                "worker_reasoning_effort": "low",
            },
        )

        assert (bot.chat.model, bot.chat.reasoning_effort) == ("", "")
        for other in (plain, worker):
            assert (other.model, other.reasoning_effort) == (OLD_MODEL, "max")
            assert not other._pending_reset_history_key

    @pytest.mark.asyncio
    @pytest.mark.parametrize("saved", ["model", "reasoning_effort"])
    async def test_a_save_supersedes_only_its_own_half_of_a_queued_pick(self, bot, saved):
        from kiro_crew.dashboard.session_control_parts.model_switch import PendingModelPick

        # A session_set_model pick queued for the idle chat, carrying both halves,
        # while the chat holds no model or effort of its own.
        bot.chat.model = ""
        bot.chat.reasoning_effort = ""
        pick = PendingModelPick(
            model=OLD_MODEL,
            caller_session_key="dashboard:chat-9-9",
            caller_tab_id="tab",
            caller_fenced=False,
            pick_gen=bot.chat._model_pick_gen,
            reasoning_effort="max",
            effort_gen=bot.chat._effort_pick_gen,
        )
        bot.chat._pending_model_pick = pick

        await _put(bot.app, {saved: NEW_MODEL if saved == "model" else "high"})

        # The pick stays queued; apply_pending_model_pick drops the half whose
        # generation moved and keeps the other.
        assert bot.chat._pending_model_pick is pick
        model_superseded = bot.chat._model_pick_gen != pick.pick_gen
        effort_superseded = bot.chat._effort_pick_gen != pick.effort_gen
        assert (model_superseded, effort_superseded) == (saved == "model", saved != "model")

    @pytest.mark.asyncio
    async def test_the_factory_is_refreshed_before_the_chat_reset_is_armed(self, bot):
        # A changed effort rebuilds the provider factory; a turn that consumed the
        # chat's reset before that rebuild would restart on the old Bot effort.
        seen: list[tuple[str, str | None]] = []

        async def refresh(*_a, **_kw):
            seen.append((bot.chat.reasoning_effort, bot.chat._pending_reset_history_key))

        bot.state.sessions.refresh_defaults = AsyncMock(side_effect=refresh)

        await _put(bot.app, {"reasoning_effort": "high"})

        assert seen == [("max", None)]
        assert bot.chat.reasoning_effort == ""
        assert bot.chat._pending_reset_history_key == f"dashboard:{KEY}"

    @pytest.mark.asyncio
    async def test_a_changed_model_refreshes_the_defaults_before_the_reset(self, bot):
        # An inheriting Bot model reaches the session through the session manager's
        # own config, so a reset consumed before that config is current would start
        # the chat on the old Bot model.
        seen: list[tuple[str, str | None]] = []

        async def refresh(*_a, **_kw):
            seen.append((bot.chat.model, bot.chat._pending_reset_history_key))

        bot.state.sessions.refresh_defaults = AsyncMock(side_effect=refresh)

        await _put(bot.app, {"model": "auto"})

        assert seen == [(OLD_MODEL, None)]
        assert bot.chat.model == ""
        assert bot.chat._pending_reset_history_key == f"dashboard:{KEY}"

    @pytest.mark.asyncio
    async def test_an_unchanged_save_rebuilds_nothing(self, bot):
        await _put(bot.app, {"model": BOT_MODEL, "reasoning_effort": "medium"})

        bot.state.sessions.refresh_defaults.assert_not_awaited()
        assert (bot.chat.model, bot.chat.reasoning_effort) == (OLD_MODEL, "max")

    @pytest.mark.asyncio
    async def test_a_worker_pair_save_alone_leaves_the_bots_chat_alone(self, bot):
        await _put(bot.app, {"worker_model": "auto", "worker_reasoning_effort": "low"})

        assert (bot.chat.model, bot.chat.reasoning_effort) == (OLD_MODEL, "max")


class TestAClosedBotChat:
    @pytest.mark.asyncio
    async def test_reopens_on_the_bots_values(self, bot):
        import asyncio

        from kiro_crew import members
        from kiro_crew.dashboard.chat_persistence import rehydrate_slot_from_history_async

        member_id = "atlas-0123456789ab"
        cfg = KiroCrewConfig.load()
        cfg.agents[BOT].member_id = member_id
        cfg.save()
        key = members.member_slot_key(member_id, "")
        members.write_dm_binding(member_id, member=BOT, slot_key=key, memory_store="")
        log = bot.state.conversation_log
        history_key = members.member_thread_session_alias(member_id, "")
        await asyncio.to_thread(log.append, history_key, "user", "keep this conversation")
        await asyncio.to_thread(
            log.update_metadata,
            history_key,
            {
                "agent": BOT,
                "model": OLD_MODEL,
                "reasoning_effort": "max",
                "closed": True,
                "closed_at": 1.0,
            },
        )
        bot.state._slots.clear()

        await _put(bot.app, {"reasoning_effort": "high"})

        meta = await asyncio.to_thread(log.get_metadata, history_key)
        assert (meta["model"], meta["reasoning_effort"]) == (OLD_MODEL, "")
        restored = await rehydrate_slot_from_history_async(bot.state, key, adopt_closed=True)
        assert restored is not None
        assert restored.reasoning_effort == ""


@pytest.fixture()
def watcher(bot):
    """The dashboard's config-watcher applier for the Bot's chat, on *bot*'s state."""
    from kiro_crew.config import live
    from kiro_crew.config.live import ConfigChange, diff_config_docs, watch_document
    from kiro_crew.dashboard.server import _register_config_watch

    live.reset_for_tests()
    app = web.Application()
    _register_config_watch(app, bot.state, None)
    subs = {s.name: s for s in app["config_watch_subscriptions"]}
    # No such applier means the watcher leaves the Bot's chat as it was.
    follow = subs.get("bot_chat.follow")
    apply = follow.callback() if follow is not None else (lambda change: None)

    async def observe(
        old: KiroCrewConfig,
        degraded: frozenset[str] = frozenset(),
        *,
        this_read: frozenset[str] = frozenset(),
    ) -> None:
        # What one watcher cycle hands the applier for the write on disk now: the
        # sections *this_read* discarded, and the ones the loader remembers since.
        new = KiroCrewConfig.load()
        new._degraded_sections = new.degraded_sections | degraded | this_read
        new._read_degraded_sections = (new._read_degraded_sections or frozenset()) | this_read
        changed = diff_config_docs(watch_document(old), watch_document(new))
        apply(ConfigChange(old=old, new=new, changed=changed))
        # The applier hands the clear to a tracked task; wait for exactly those.
        follows = [t for t in bot.state._background_tasks if t.get_name() == "bot-chat-follow"]
        await asyncio.wait_for(asyncio.gather(*follows), timeout=30)

    yield observe
    live.reset_for_tests()


def _edit(**fields) -> KiroCrewConfig:
    """A write from outside the dashboard; returns the config before it."""
    before = KiroCrewConfig.load()
    cfg = KiroCrewConfig.load()
    for field, value in fields.items():
        setattr(cfg.agents[BOT], field, value)
    cfg.save()
    return before


class TestAnEditOutsideTheDashboard:
    """``kirocrew agent update --model``, ``kirocrew config set`` or a hand edit."""

    @pytest.mark.asyncio
    async def test_a_cli_model_change_moves_the_chat_onto_it(self, bot, watcher):
        await watcher(_edit(model=NEW_MODEL))

        assert bot.chat.model == ""
        assert _turn_selection(bot.chat, KiroCrewConfig.load())[0] == NEW_MODEL
        assert bot.chat._pending_reset_history_key == f"dashboard:{KEY}"
        bot.state.sessions.reset.assert_not_called()
        assert bot.chat.reasoning_effort == "max"

    @pytest.mark.asyncio
    async def test_a_hand_edited_auto_spelling_keeps_the_chats_model(self, bot, watcher):
        _edit(model="auto")

        await watcher(_edit(model=""))

        assert bot.chat.model == OLD_MODEL
        assert bot.chat.reasoning_effort == "max"
        assert not bot.chat._pending_reset_history_key

    @pytest.mark.asyncio
    async def test_an_auto_save_and_its_watcher_keep_the_chats_model(self, bot, watcher):
        _edit(model="auto")
        before = KiroCrewConfig.load()
        assert before.agents[BOT].model == "auto"

        await _put(bot.app, {"model": "auto"})
        assert KiroCrewConfig.load().agents[BOT].model == ""
        assert bot.chat.model == OLD_MODEL

        await watcher(before)

        assert bot.chat.model == OLD_MODEL
        assert bot.chat.reasoning_effort == "max"
        assert not bot.chat._pending_reset_history_key

    @pytest.mark.asyncio
    async def test_a_hand_edited_effort_moves_the_chat_onto_it(self, bot, watcher):
        await watcher(_edit(reasoning_effort="high"))

        assert bot.chat.reasoning_effort == ""
        assert _turn_selection(bot.chat, KiroCrewConfig.load())[1] == "high"
        assert bot.chat.model == OLD_MODEL

    @pytest.mark.asyncio
    async def test_a_repaired_config_tear_does_not_stop_the_chat_following(self, bot, watcher):
        from kiro_crew.config.resolution import DEGRADED_WHOLE_CONFIG

        # The loader keeps the whole-config flag for the process's life once one
        # read tore; a dispatched change can only carry it after the repair.
        torn = frozenset({DEGRADED_WHOLE_CONFIG, f"{DEGRADED_WHOLE_CONFIG}config.json"})
        await watcher(_edit(model=NEW_MODEL), degraded=torn)

        assert bot.chat.model == ""

    @pytest.mark.asyncio
    async def test_a_degraded_agents_section_defers_and_clears_nothing(self, bot, watcher):
        from kiro_crew.config.live import ConfigDeferred

        with pytest.raises(ConfigDeferred):
            await watcher(_edit(model=NEW_MODEL), this_read=frozenset({"agents"}))

        assert bot.chat.model == OLD_MODEL

    @pytest.mark.asyncio
    async def test_a_degraded_workspaces_section_defers_and_clears_nothing(self, bot, watcher):
        from kiro_crew.config.live import ConfigDeferred
        from kiro_crew.config.resolution import DEGRADED_WORKSPACES

        # The session manager defers on it too, so its factory still holds the old
        # values, and the loader drops the flag once the table reads again.
        with pytest.raises(ConfigDeferred):
            await watcher(
                _edit(reasoning_effort="high"), this_read=frozenset({DEGRADED_WORKSPACES})
            )

        assert (bot.chat.model, bot.chat.reasoning_effort) == (OLD_MODEL, "max")
        assert bot.chat._pending_reset_history_key != f"dashboard:{KEY}"

    @pytest.mark.asyncio
    async def test_a_section_degraded_until_restart_does_not_hold_the_chat(self, bot, watcher):
        from kiro_crew.config.resolution import _coerced_section

        # One malformed read keeps ``session`` degraded until a restart, the repair
        # included; waiting on it would hold the follow past the restart.
        _coerced_section({"session": []}, "session", set())
        await watcher(_edit(model=NEW_MODEL), degraded=frozenset({"session"}))

        assert bot.chat.model == ""

    @pytest.mark.asyncio
    async def test_an_unrelated_edit_leaves_the_chat_alone(self, bot, watcher):
        await watcher(_edit(description="unrelated"))

        assert (bot.chat.model, bot.chat.reasoning_effort) == (OLD_MODEL, "max")

    @pytest.mark.asyncio
    async def test_the_watcher_does_not_clear_a_dashboard_save_again(self, bot, watcher):
        before = KiroCrewConfig.load()
        await _put(bot.app, {"model": NEW_MODEL})
        assert bot.chat.model == ""
        # `/model` typed in the chat before the watcher's cycle saw the save.
        bot.chat.model = OLD_MODEL

        await watcher(before)

        assert bot.chat.model == OLD_MODEL

    @pytest.mark.asyncio
    async def test_a_save_does_not_clear_again_after_the_watcher_saw_its_write(self, bot, watcher):
        before = KiroCrewConfig.load()

        async def refresh(*_a, **_kw):
            # The watcher's cycle lands between the save's write and its own clear,
            # and a `/model` pick follows it.
            await watcher(before)
            assert bot.chat.model == ""
            bot.chat.model = OLD_MODEL

        bot.state.sessions.refresh_defaults = AsyncMock(side_effect=refresh)

        await _put(bot.app, {"model": NEW_MODEL})

        bot.state.sessions.refresh_defaults.assert_awaited()
        assert bot.chat.model == OLD_MODEL

    @pytest.mark.asyncio
    async def test_a_cli_change_after_a_dashboard_save_still_clears(self, bot, watcher):
        before = KiroCrewConfig.load()
        await _put(bot.app, {"model": NEW_MODEL})
        await watcher(before)
        bot.chat.model = OLD_MODEL

        await watcher(_edit(model=BOT_MODEL))

        assert bot.chat.model == ""


class TestAChatThatInheritsTheBotsEffort:
    """The chat holds no level of its own, so its live session runs the Bot's."""

    @pytest.fixture(autouse=True)
    def _inherits(self, bot):
        bot.chat.reasoning_effort = ""

    @pytest.mark.asyncio
    async def test_an_editor_effort_save_restarts_it_at_its_next_turn(self, bot):
        await _put(bot.app, {"reasoning_effort": "high"})

        assert bot.chat._pending_reset_history_key == f"dashboard:{KEY}"
        bot.state.sessions.reset.assert_not_called()
        assert (bot.chat.model, bot.chat.reasoning_effort) == (OLD_MODEL, "")

    @pytest.mark.asyncio
    async def test_an_effort_edit_outside_the_dashboard_restarts_it(self, bot, watcher):
        await watcher(_edit(reasoning_effort="low"))

        assert bot.chat._pending_reset_history_key == f"dashboard:{KEY}"

    @pytest.mark.asyncio
    async def test_an_effort_save_over_a_queued_effort_pick_restarts_it(self, bot):
        from kiro_crew.dashboard.session_control_parts.model_switch import PendingModelPick

        # The pick has not landed, so the live session still runs the Bot's old level.
        bot.chat._pending_model_pick = PendingModelPick(
            model=None,
            caller_session_key="dashboard:chat-9-9",
            caller_tab_id="tab",
            caller_fenced=False,
            pick_gen=bot.chat._model_pick_gen,
            reasoning_effort="high",
            effort_gen=bot.chat._effort_pick_gen,
        )

        await _put(bot.app, {"reasoning_effort": "high"})

        assert bot.chat._pending_reset_history_key == f"dashboard:{KEY}"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "live, body",
        [
            (False, {"reasoning_effort": "high"}),
            (False, {"model": "auto"}),
            (True, {"model": NEW_MODEL}),
        ],
    )
    async def test_no_live_session_or_a_model_save_queues_no_reset(self, bot, live, body):
        # The chat inherits the Bot's model as well, which turn admission re-checks.
        bot.chat.model = ""
        if not live:
            bot.state.sessions.get_provider = MagicMock(return_value=None)

        await _put(bot.app, body)

        assert not bot.chat._pending_reset_history_key


class TestAChatThatInheritsTheBotsModel:
    """The chat holds no model of its own, so its live session runs the Bot's pin.

    With the Default Model on Auto (the install default), a turn after the Bot
    goes back to Auto has no inherited model to compare that session with.
    """

    @pytest.fixture(autouse=True)
    def _inherits(self, bot):
        bot.chat.model = ""

    @pytest.mark.asyncio
    async def test_an_editor_save_to_auto_restarts_it_at_its_next_turn(self, bot):
        await _put(bot.app, {"model": "auto"})

        assert bot.chat._pending_reset_history_key == f"dashboard:{KEY}"
        bot.state.sessions.reset.assert_not_called()
        assert (bot.chat.model, bot.chat.reasoning_effort) == ("", "max")

    @pytest.mark.asyncio
    async def test_an_auto_edit_outside_the_dashboard_restarts_it(self, bot, watcher):
        await watcher(_edit(model="auto"))

        assert bot.chat._pending_reset_history_key == f"dashboard:{KEY}"

    @pytest.mark.asyncio
    async def test_a_save_to_auto_over_a_queued_model_pick_restarts_it(self, bot):
        from kiro_crew.dashboard.session_control_parts.model_switch import PendingModelPick

        # The pick has not landed, so the live session still runs the Bot's pin.
        bot.chat._pending_model_pick = PendingModelPick(
            model=NEW_MODEL,
            caller_session_key="dashboard:chat-9-9",
            caller_tab_id="tab",
            caller_fenced=False,
            pick_gen=bot.chat._model_pick_gen,
            reasoning_effort=None,
            effort_gen=bot.chat._effort_pick_gen,
        )

        await _put(bot.app, {"model": "auto"})

        assert bot.chat._pending_reset_history_key == f"dashboard:{KEY}"


class TestAChatWhoseSessionStartedOnAuto:
    """The chat holds no model of its own and its live session started with the Bot on Auto.

    That session recorded no start model, so a save of the Bot's model queues the
    restart that moves the chat onto it, as the chat's next turn would.
    """

    @pytest.fixture(autouse=True)
    def _started_on_auto(self, bot):
        _edit(model="")
        bot.chat.model = ""
        bot.state.sessions.allocation_requested_model = MagicMock(return_value="")

    @pytest.mark.asyncio
    async def test_an_editor_save_to_a_model_restarts_it_at_its_next_turn(self, bot):
        await _put(bot.app, {"model": NEW_MODEL})

        assert bot.chat._pending_reset_history_key == f"dashboard:{KEY}"
        # The start record read is the chat's live session's.
        bot.state.sessions.allocation_requested_model.assert_called_once_with(f"dashboard:{KEY}")
        bot.state.sessions.reset.assert_not_called()
        assert (bot.chat.model, bot.chat.reasoning_effort) == ("", "max")

    @pytest.mark.asyncio
    async def test_a_model_edit_outside_the_dashboard_restarts_it(self, bot, watcher):
        await watcher(_edit(model=NEW_MODEL))

        assert bot.chat._pending_reset_history_key == f"dashboard:{KEY}"

    @pytest.mark.asyncio
    async def test_a_session_that_recorded_its_start_model_is_left_to_the_next_turn(self, bot):
        # A concrete Default Model: the turn compares it with the Bot's new model.
        bot.state.sessions.allocation_requested_model = MagicMock(return_value=OLD_MODEL)

        await _put(bot.app, {"model": NEW_MODEL})

        assert not bot.chat._pending_reset_history_key

    @pytest.mark.asyncio
    async def test_a_chat_already_moved_onto_the_saved_model_is_left_to_the_next_turn(self, bot):
        # A model picked in the chat moved the live session in place, which leaves
        # its start record empty; the save clears the pick the session already runs
        # and queues nothing (the chat's next turn restarts it once).
        bot.chat.model = NEW_MODEL

        await _put(bot.app, {"model": NEW_MODEL})

        assert bot.chat.model == ""
        assert not bot.chat._pending_reset_history_key

    @pytest.mark.asyncio
    async def test_no_live_session_queues_no_reset(self, bot):
        bot.state.sessions.get_provider = MagicMock(return_value=None)

        await _put(bot.app, {"model": NEW_MODEL})

        assert not bot.chat._pending_reset_history_key

    @pytest.mark.asyncio
    async def test_a_session_still_starting_is_restarted_too(self, bot):
        # Nothing is registered yet, and the start in flight began with the Bot on Auto.
        bot.state.sessions.get_provider = MagicMock(return_value=None)
        starting = asyncio.get_running_loop().create_future()
        bot.chat._eager_spawn_task = starting

        await _put(bot.app, {"model": NEW_MODEL})
        starting.cancel()

        assert bot.chat._pending_reset_history_key == f"dashboard:{KEY}"


@pytest.mark.asyncio
async def test_an_effort_edited_outside_the_editor_rebuilds_the_factory():
    # The factory reads a Bot's effort from the config it was built with, so the
    # chat's reset must not restart before the session manager rebuilds it.
    from kiro_crew.session_parts import config_apply

    refreshed: list[object] = []

    class _Manager:
        _CONFIG_SECTIONS = config_apply._CONFIG_SECTIONS
        _FACTORY_CONFIG_PATHS = config_apply._FACTORY_CONFIG_PATHS
        # Adopting the config without a rebuild takes the manager's lock.
        _lock = asyncio.Lock()

        async def refresh_defaults(self, cfg=None):
            refreshed.append(cfg)

    new = SimpleNamespace(degraded_sections=frozenset())
    path = f"agents.{BOT}.reasoning_effort"
    change = SimpleNamespace(
        new=new,
        changed=frozenset({path}),
        touched=lambda *prefixes: False,
        under=lambda prefix: frozenset({path}),
    )
    await config_apply._on_config_change(_Manager(), change)
    assert refreshed == [new]
