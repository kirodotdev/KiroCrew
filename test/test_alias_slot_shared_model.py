"""Tabs on one conversation share one model and reasoning effort.

The model, its routing choice, the reasoning effort with its overlay mark, and the
pick counters and deferred-pick marker compared against them are one unit
(``transcript_binding.MODEL_UNIT``), held in the ``TranscriptBinding`` that alias slots
(live slots on one transcript) share. A pick through one tab is what every tab shows,
runs, cold-starts on and saves, and no tab's save writes an older model or level back
to the conversation's saved line.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_agent_selection_helpers import TEMPLATE, _finished, _template_chat
from chat_slot_switch_atomicity_helpers import _make_app, _mock_state
from chat_test_helpers import _make_app_with_agent_routes, _make_state
from dashboard_owner_helpers import as_owner
from test_alias_slot_shared_agent import (  # noqa: F401 -- an autouse fixture
    CLOSED,
    _fresh_surface_registry,
    _surface,
)
from test_alias_slot_shared_project import CHANNEL_KEY, KEY, _state
from test_chat_runner_coverage import _drive, _slot
from test_chat_send_agent_model_default import SLOT_PIN, _config, _turn_state

from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard.chat_persistence import _save_slot_to_history
from kiro_crew.dashboard.chat_utils import effective_session_key, slot_history_key
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.dashboard.transcript_binding import bind_transcript

# Names the model unit adds to ``transcript_binding`` are imported inside the tests
# that use them, so the file still collects against a tree without them.
#: The tab a cold-start or turn test runs (``_slot``) and the result tab beside it.
TURN_KEY = "dashboard:chat-cov-1"


def _pick(slot, model: str) -> None:
    """Commit *model* through *slot*, the way the model picker commits a pick."""
    slot.model, slot.jev_route = model, False
    slot._model_pick_gen += 1


def _unit(slot) -> tuple:
    return (slot.model, slot.reasoning_effort, slot._effort_overlay_clear)


def _beside(state, tab) -> _ChatSlot:
    """A live result tab on *tab*'s conversation, bound into one group with *tab*."""
    peer = _ChatSlot("workflow-r1")
    peer.linked_session_key = slot_history_key(tab)
    state._slots[peer.key] = peer
    bind_transcript(state, tab)
    return peer


def _turn_harness(tmp_path, monkeypatch):
    """A scripted ``_run_chat`` turn whose allocation resolves the default as the real one."""
    cfg = _config(tmp_path)
    monkeypatch.setattr(chat_runner.KiroCrewConfig, "load", MagicMock(return_value=cfg))
    return _turn_state(tmp_path)


def _allocation_kwargs(state) -> dict:
    state.sessions.get_or_create.assert_awaited_once()
    return state.sessions.get_or_create.await_args.kwargs


# -- the shared cells ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("model", "model-a"),
        ("jev_route", True),
        ("jev_range", {"models": ["model-a"], "effort_min": "low", "effort_max": "high"}),
        ("reasoning_effort", "high"),
        ("_effort_overlay_clear", True),
        ("_model_pick_gen", 4),
        ("_effort_pick_gen", 4),
        ("_deferred_model_switch_key", KEY),
        ("_turn_pick_gen", 4),
        ("_model_runtime_pick_gen", 4),
    ],
)
def test_a_model_unit_field_written_through_one_tab_reads_back_on_every_tab(
    tmp_path, monkeypatch, field, value
):
    """Each field of the model unit written through one tab reads back on the other."""
    state = _state(tmp_path, monkeypatch)
    a = state.get_or_create_slot("a", linked_session_key=KEY)
    b = state.get_or_create_slot("b", linked_session_key=KEY)
    lone = state.get_or_create_slot("lone")

    setattr(a, field, value)

    assert getattr(b, field) == value
    assert getattr(lone, field) != value


@pytest.mark.parametrize("field", ["model", "reasoning_effort"])
def test_a_pick_through_one_tab_is_what_the_other_tab_shows_and_saves(tmp_path, monkeypatch, field):
    """A model or effort pick through one tab is what the stale tab shows and saves.

    The stale tab's full save keeps the pick on the saved line, and a restore reads it
    back; an effort pick moves the one write generation both tabs hold.
    """
    from kiro_crew.dashboard.slot_persistence import metadata_codec as codec

    state = _state(tmp_path, monkeypatch)
    a = state.get_or_create_slot("workflow-a", linked_session_key=KEY)
    b = state.get_or_create_slot("workflow-b", linked_session_key=KEY)
    old, new = ("model-old", "model-new") if field == "model" else ("low", "high")
    setattr(b, field, old)

    setattr(a, field, new)

    assert getattr(b, field) == new
    assert b._effort_pick_gen == a._effort_pick_gen == (2 if field == "reasoning_effort" else 0)
    b.messages.append({"role": "user", "content": "hi", "ts": 1.0})
    _save_slot_to_history(state, b, force=True)
    line = state.conversation_log._read_metadata(KEY)
    assert line.get(field) == new
    reopened = _state(tmp_path, monkeypatch)
    restored = reopened.get_or_create_slot("r")
    codec.apply(reopened, restored, line, codec.Restore(name="r"))
    assert getattr(restored, field) == new


def test_a_born_model_is_not_a_choice_and_a_read_of_the_default_is(tmp_path, monkeypatch):
    """A tab's constructor model is not chosen; a read line naming the default model is.

    The result tab beside the conversation was born with a model; the joining tab read a
    line that follows the default, so the group follows the default.
    """
    from kiro_crew.dashboard.slot_persistence.metadata_values import _restore_model_fields

    state = _state(tmp_path, monkeypatch)
    peer = state.get_or_create_slot("workflow-r1", model="model-born", linked_session_key=KEY)
    joiner = _ChatSlot("joiner")
    _restore_model_fields(joiner, {"model": ""}, cfg=None)
    state._slots[joiner.key] = joiner
    joiner.linked_session_key = KEY

    bind_transcript(state, joiner)

    assert joiner._binding is peer._binding
    assert peer.model == joiner.model == ""


# -- turns through the other tab -----------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.usefixtures("ample_host_free_memory")
async def test_the_other_tabs_next_turn_runs_the_pick_without_resetting_the_session(
    tmp_path, monkeypatch
):
    """A live session allocated on a pick through one tab is reused by the other tab's turn.

    The other tab holds the pick, so it inherits no default to hold against the
    session's stamp: its admission arms no reset and asks the session for the pick.
    """
    state, client = _turn_harness(tmp_path, monkeypatch)
    client.has_active_turn = MagicMock(return_value=False)
    state.sessions.get_provider = MagicMock(return_value=client)
    state.sessions.allocation_requested_model = MagicMock(return_value=SLOT_PIN)
    state.sessions.reset = AsyncMock(return_value=True)
    b = _slot()
    a = _beside(state, b)
    _pick(a, SLOT_PIN)

    await _drive(state, b)

    assert TURN_KEY not in [c.args[0] for c in state.sessions.reset.await_args_list]
    assert _allocation_kwargs(state)["model"] == SLOT_PIN


@pytest.mark.asyncio
@pytest.mark.usefixtures("ample_host_free_memory")
async def test_a_cold_start_through_the_other_tab_starts_on_the_pick(tmp_path, monkeypatch):
    """With no live session, the other tab's turn starts one on the picked model and level."""
    state, _client = _turn_harness(tmp_path, monkeypatch)
    b = _slot()
    a = _beside(state, b)
    _pick(a, SLOT_PIN)
    a.reasoning_effort = "high"

    await _drive(state, b)

    kwargs = _allocation_kwargs(state)
    assert (kwargs["model"], kwargs["reasoning_effort_override"]) == (SLOT_PIN, "high")


# -- session_set_model through the other tab -----------------------------------------


def _control_tabs(tmp_path, monkeypatch):
    """A caller, a chat (the ``session_set_model`` target) and a result tab on that chat."""
    monkeypatch.setattr(sc, "session_control_enabled", lambda: True)
    state = _make_state(tmp_path)
    caller = state.get_or_create_slot("chat-1")
    chat = state.get_or_create_slot("chat-2")
    result = state.get_or_create_slot("workflow-r1", linked_session_key=slot_history_key(chat))
    assert result._binding is chat._binding
    return state, caller, chat, result


def _queue(state, caller, model: str) -> dict:
    return asyncio.run(
        sc.set_model_target(
            state, caller_session_key=slot_history_key(caller), target="chat-2", model=model
        )
    )


@pytest.mark.parametrize("through", ["the same tab", "the other tab"])
def test_a_pending_pick_yields_to_a_newer_pick_through_either_tab(tmp_path, monkeypatch, through):
    """A ``session_set_model`` pick queued on one tab yields to a newer pick through either.

    Through the same tab this pins the existing rule; through the other tab the newer
    pick moves the generation the queued pick is judged against.
    """
    state, caller, chat, result = _control_tabs(tmp_path, monkeypatch)
    _queue(state, caller, "sonnet")

    _pick(chat if through == "the same tab" else result, "model-newer")

    assert sc.apply_pending_model_pick(state, chat) is False
    assert chat.model == "model-newer"


def test_a_session_model_change_waits_out_a_picker_transaction_through_the_other_tab(
    tmp_path, monkeypatch
):
    """A pick asked while a picker runs through the other tab is refused as busy.

    The picker's generation bump is provisional, and the generation is the
    conversation's; once the picker rolls back, a pick asked then is kept.
    """
    state, caller, chat, result = _control_tabs(tmp_path, monkeypatch)
    gen = result._model_pick_gen

    async def _during_pick() -> str:
        async with result._model_pick_lock:
            result._model_pick_gen += 1  # the provisional picker bump
            try:
                await sc.set_model_target(
                    state,
                    caller_session_key=slot_history_key(caller),
                    target="chat-2",
                    model="sonnet",
                )
            except sc.SessionControlError as exc:
                return exc.code
            finally:
                result._model_pick_gen = gen  # the picker's rollback
        return "accepted"

    assert asyncio.run(_during_pick()) == "target_busy"
    assert chat._pending_model_pick is None

    out = _queue(state, caller, "sonnet")

    assert sc.apply_pending_model_pick(state, chat) is True
    assert chat.model == result.model == out["model"]


# -- follow-default clear ------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_follow_default_clear_through_one_tab_restarts_the_session_for_the_other(
    tmp_path, monkeypatch
):
    """A follow-default clear through one tab arms the model reset on every tab.

    The second tab's visit finds the shared model already cleared and skips, so the
    first visit's reset is what restarts the session at the other tab's next turn.
    """
    from kiro_crew.dashboard import chat_follow_default as follow

    # The session double answers a live session for every key, so the reset is armed.
    state = await asyncio.to_thread(_state, tmp_path, monkeypatch)
    chat = state.get_or_create_slot("shared")
    result = state.get_or_create_slot("workflow-r1", linked_session_key=KEY)
    _pick(chat, "model-kept")

    outcome = await follow._clear_loaded(state, "shared", chat, "model-kept", frozenset(), "")

    assert outcome == follow.CHANGED
    assert chat.model == result.model == ""
    assert result._pending_reset_history_key == effective_session_key(result) == KEY
    assert chat._pending_reset_history_key == KEY


@pytest.mark.asyncio
async def test_a_follow_default_clear_keeps_a_model_a_fallback_on_the_other_tab_serves(
    tmp_path, monkeypatch
):
    """A follow-default clear leaves the chat alone while a fallback recorded on the other tab serves it.

    The clear would bump the pick generation the tabs share, so the restore on the tab
    holding the record would read it as a pick and leave the session on the fallback.
    """
    from kiro_crew.dashboard import chat_follow_default as follow

    state = await asyncio.to_thread(_state, tmp_path, monkeypatch)
    chat = state.get_or_create_slot("shared")
    result = state.get_or_create_slot("workflow-r1", linked_session_key=KEY)
    _pick(chat, "model-kept")
    result._refusal_fallback_primary = "model-kept"
    # The swap snapshots the pick generation when it writes the record.
    result._refusal_pick_gen = result._model_pick_gen

    outcome = await follow._clear_loaded(state, "shared", chat, "model-kept", frozenset(), "")

    assert outcome == follow.SKIPPED
    assert chat.model == "model-kept"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("record", "snapshot"),
    [
        ("_active_fallback_model", "_fallback_pick_gen"),
        ("_refusal_fallback_primary", "_refusal_pick_gen"),
    ],
)
async def test_a_follow_default_clear_counts_a_chat_whose_other_tabs_fallback_a_later_pick_superseded(
    tmp_path, monkeypatch, record, snapshot
):
    """A follow-default clear counts a chat whose other tab holds a fallback a later pick superseded.

    That record is dropped unrestored at its tab's next turn, which a result tab may never take.
    """
    from kiro_crew.dashboard import chat_follow_default as follow

    state = await asyncio.to_thread(_state, tmp_path, monkeypatch)
    chat = state.get_or_create_slot("shared")
    result = state.get_or_create_slot("workflow-r1", linked_session_key=KEY)
    setattr(result, record, "model-fallback")
    setattr(result, snapshot, result._model_pick_gen)
    _pick(chat, "model-kept")

    outcome = await follow._clear_loaded(state, "shared", chat, "model-kept", frozenset(), "")

    assert outcome == follow.CHANGED
    assert chat.model == result.model == ""


# -- the join ------------------------------------------------------------------------


def test_a_joiner_takes_a_live_peers_chosen_model_unit(tmp_path, monkeypatch):
    """A joiner takes the model unit of a live peer that chose one, not its born model."""
    state = _state(tmp_path, monkeypatch)
    peer = state.get_or_create_slot("peer", linked_session_key=KEY)
    _pick(peer, "model-peer")
    peer.reasoning_effort = "high"

    joiner = state.get_or_create_slot("joiner", model="model-joiner", linked_session_key=KEY)

    assert joiner._binding is peer._binding
    assert (joiner.model, joiner.reasoning_effort) == ("model-peer", "high")


def test_an_unchosen_peer_takes_a_chosen_joiners_whole_model_unit(tmp_path, monkeypatch):
    """A live peer that never chose a model takes the joiner's model, level and counters."""
    state = _state(tmp_path, monkeypatch)
    peer = state.get_or_create_slot("workflow-r1", linked_session_key=KEY)
    joiner = _ChatSlot("joiner")
    _pick(joiner, "model-joiner")
    joiner.reasoning_effort = "low"
    state._slots[joiner.key] = joiner
    joiner.linked_session_key = KEY

    bind_transcript(state, joiner)

    assert joiner._binding is peer._binding
    assert (peer.model, peer.reasoning_effort) == ("model-joiner", "low")
    assert (peer._model_pick_gen, peer._effort_pick_gen) == (1, 1)


def test_a_tab_leaving_a_group_keeps_a_private_model_unit(tmp_path, monkeypatch):
    """A tab that leaves its group keeps the values and counters it shared, privately."""
    state = _state(tmp_path, monkeypatch)
    a = state.get_or_create_slot("a", linked_session_key=KEY)
    b = state.get_or_create_slot("b", linked_session_key=KEY)
    _pick(b, "model-b")
    b.reasoning_effort = "high"

    a.linked_session_key = "dashboard:elsewhere"
    bind_transcript(state, a)

    assert a._binding is not b._binding
    assert (a.model, a.reasoning_effort, a._model_pick_gen) == ("model-b", "high", 1)
    _pick(a, "model-a")
    assert (b.model, b._model_pick_gen) == ("model-b", 1)


# -- seeds from the saved line -------------------------------------------------------

LINE = {"model": "model-old", "reasoning_effort": "low", "effort_overlay_clear": True}


def _seed(state, how: str, *, live: bool) -> _ChatSlot:
    """Read :data:`LINE` into a tab on the channel conversation, by restore or surfacing."""
    from kiro_crew.dashboard.slot_persistence import metadata_codec as codec

    if how == "surface":
        slot = _surface(state, {"agent": "older", **LINE})
        assert slot is not None
        return slot
    name = "r" if live else "lone"
    slot = state.get_or_create_slot(name, linked_session_key=CHANNEL_KEY if live else "")
    line = {"linked_session_key": CHANNEL_KEY, **LINE} if live else dict(LINE)
    codec.apply(state, slot, line, codec.Restore(name=name))
    return slot


@pytest.mark.parametrize("how", ["restore", "surface"])
def test_a_seed_from_the_saved_line_keeps_a_live_peers_model_unit(tmp_path, monkeypatch, how):
    """A restore or a surfacing beside a tab holding a chosen unit applies none of the line."""
    state = _state(tmp_path, monkeypatch)
    live = state.get_or_create_slot("w", linked_session_key=CHANNEL_KEY)
    _pick(live, "model-new")
    live.reasoning_effort = "high"

    slot = _seed(state, how, live=True)

    assert slot._binding is live._binding
    assert _unit(slot) == _unit(live) == ("model-new", "high", False)


@pytest.mark.parametrize("how", ["restore", "surface"])
def test_a_lone_tab_reads_the_lines_model_and_effort(tmp_path, monkeypatch, how):
    """With no live tab beside it, a tab reads the line's model, level and overlay mark."""
    state = _state(tmp_path, monkeypatch)

    slot = _seed(state, how, live=False)

    assert _unit(slot) == ("model-old", "low", True)


@pytest.mark.asyncio
async def test_a_new_result_tab_for_a_closed_chat_keeps_the_chats_saved_model_and_effort(
    tmp_path, monkeypatch
):
    """A result tab minted for a closed chat starts from the chat's saved model and level."""
    from kiro_crew.dashboard.workflow_inject import inject_bound_workflow_result
    from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef

    state = await asyncio.to_thread(_state, tmp_path, monkeypatch)
    await asyncio.to_thread(
        state.conversation_log.update_metadata,
        CLOSED,
        {"model": "model-saved", "reasoning_effort": "high"},
    )
    record = ExecutionContext(
        None, MemoryStoreRef("default"), "template", "research", selection_name="research"
    ).to_record()
    snapshot = {
        "session_key": CLOSED,
        "run_id": "r1",
        "status": "finished",
        "result": "RESULT-r1",
        "execution_context": record,
    }

    assert await inject_bound_workflow_result(state, "r1", snapshot)

    tab = state.get_slot("workflow-r1")
    assert (tab.model, tab.reasoning_effort) == ("model-saved", "high")


@pytest.mark.asyncio
async def test_a_bot_follow_clears_the_model_of_a_tab_still_open_on_the_bots_closed_chat(
    tmp_path, monkeypatch
):
    """A Bot save clears the model and level a result tab on the Bot's closed chat holds.

    The reopened chat joins that tab's unit, so a pick left on it would outrank the save.
    """
    from types import SimpleNamespace

    from kiro_crew import members
    from kiro_crew.dashboard import bot_chat_follow

    state = await asyncio.to_thread(_state, tmp_path, monkeypatch)
    line = members.member_thread_session_alias("atlas")
    tab = state.get_or_create_slot("workflow-r1", linked_session_key=line)
    _pick(tab, "model-a")
    tab.reasoning_effort = "high"
    monkeypatch.setattr(members, "member_slug", lambda name, cfg=None: "atlas")
    binding = {"member": "atlas", "slot_key": members.member_slot_key("atlas")}
    monkeypatch.setattr(members, "read_dm_binding", lambda slug: binding)
    bot = SimpleNamespace(model="model-bot", reasoning_effort="low")

    await bot_chat_follow._follow(state, "atlas", MagicMock(), bot, {"model", "reasoning_effort"})

    assert (tab.model, tab.reasoning_effort) == ("", "")


# -- a tab minted onto a live conversation -------------------------------------------


@pytest.mark.asyncio
async def test_a_create_naming_another_model_keeps_the_live_conversations_model(
    tmp_path, monkeypatch
):
    """A create onto a live conversation keeps its model and level, and is not refused."""
    state, _chat, _private = await _finished(
        _template_chat(tmp_path, monkeypatch, first_turn=False), "the template chat setup"
    )
    result = state.get_or_create_slot("workflow-r1", agent=TEMPLATE, linked_session_key=CLOSED)
    result.agent_kind = "template"
    _pick(result, "model-live")
    result.reasoning_effort = "high"

    async with TestClient(TestServer(as_owner(_make_app_with_agent_routes(state)))) as client:
        response = await _finished(
            client.post(
                "/api/chat/slots",
                json={"name": "closed-chat", "agent": TEMPLATE, "model": "model-other"},
            ),
            "the create's response",
        )
        assert response.status == 200, await response.text()

    tab = state._slots["closed-chat"]
    assert tab._binding is result._binding
    assert (tab.model, tab.reasoning_effort) == ("model-live", "high")
    assert result.model == "model-live"


# -- rollbacks -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_effort_rollback_leaves_a_newer_write_in_place(monkeypatch):
    """A declined effort reset restores the prior level only over the request's own write.

    The other tab writes a newer level while the reset awaits; the route then finds a
    turn in flight and answers 409, leaving that newer level in place.
    """
    from kiro_crew.providers.base import LLMProvider

    a = _ChatSlot("a")
    a.reasoning_effort = "high"
    b = _ChatSlot("b")
    b.linked_session_key = slot_history_key(a)
    state = _mock_state(a)
    state._slots[b.key] = b
    bind_transcript(state, b)
    busy = MagicMock(spec=LLMProvider)
    busy.has_active_turn.return_value = True

    async def _newer_level_then_decline(*_args, **_kwargs):
        b.reasoning_effort = "max"
        state.sessions.get_provider.return_value = busy
        return False

    state.sessions.reset = AsyncMock(side_effect=_newer_level_then_decline)
    async with TestClient(TestServer(_make_app(state))) as client:
        response = await client.post(
            "/api/chat/slots/a/reasoning-effort", json={"reasoning_effort": "low"}
        )
        assert response.status == 409, await response.text()

    assert a.reasoning_effort == b.reasoning_effort == "max"


# -- guards --------------------------------------------------------------------------


def test_the_shallow_copy_guard_covers_the_model_unit():
    """Every cell of the model unit is a ``_ChatSlot`` property the copy guard covers.

    ``test_the_shallow_copy_paths_never_write_a_binding_field`` is the check that reads
    the source; this ties its field set to the unit.
    """
    from test_alias_slot_shared_project import SHALLOW_COPY_GUARDED

    from kiro_crew.dashboard.transcript_binding import MODEL_UNIT

    cells = [name for name in MODEL_UNIT if name != "model_set"]
    on_slot = {
        name if isinstance(getattr(_ChatSlot, name, None), property) else f"_{name}"
        for name in cells
    }
    assert on_slot
    assert all(isinstance(getattr(_ChatSlot, name), property) for name in on_slot)
    assert on_slot <= SHALLOW_COPY_GUARDED
