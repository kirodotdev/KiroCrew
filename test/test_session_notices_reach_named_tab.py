"""Session notices reach a tab whose name is not its session key folded.

A Task Runner result chat is the tab ``task-review-<token>`` running its turns on
the session ``taskrunner:<task>:chat:<token>`` (``handlers/taskrunner.py``); a
workflow result tab minted for a closed chat is ``workflow-<run>`` running on that
chat's ``dashboard:<chat>`` key (``workflow_inject._mint_result_tab``). The slot
sync publishes each key with its tab's name (``_sync_dashboard_slots`` ->
``set_dashboard_surfaced(keys, tabs)``), while ``dashboard_slot_key`` answers the
key folded, a slot that does not exist. Every callback in
``dashboard/state_parts/session_events.py`` must still find the tab: the
compaction notice, the context-meter reset, the composer's "Compacting" flag, the
watchdog recycle notice (and the note that tells the agent its background work
ended), the stuck-turn, leftover-memory and RSS-hold notices. So must the memory
guard's stop notice (``dashboard/memory_guard_events.py``), which a channel chat
without a tab of its own still gets on its channel. Tabs whose fold is
their name (an ordinary chat, a channel-born tab, a cron tab) keep working, and a
reopened origin chat still wins over a workflow result tab on the same key.

Driven against a real ``DashboardState``, its slots and the real surface registry.
"""

from __future__ import annotations

import asyncio

import pytest
from chat_test_helpers import _make_state

from kiro_crew import session_ledger
from kiro_crew.dashboard import memory_guard_events, memory_guard_report
from kiro_crew.dashboard.chat_utils import dashboard_slot_key
from kiro_crew.dashboard.memory_guard_events import wire_memory_guard
from kiro_crew.dashboard.slot_ownership import TASK_REVIEW_SLOT_PREFIX, task_review_session_key
from kiro_crew.dashboard.state import _SESSION_RECYCLED_NOTICE, stuck_turn_notice
from kiro_crew.dashboard.state_parts.injected_turns import SESSION_RESTARTED_NOTICE_PREFIX
from kiro_crew.dashboard.state_parts.session_events import rss_hold_notice
from kiro_crew.session_rss_rebound import RssHold
from kiro_crew.session_surface import (
    dashboard_tab_name,
    has_dashboard_surface,
    set_dashboard_surfaced,
)

_TOKEN = "3f9a0c1d2e4b5a69"
_HOLD = RssHold(rss_mb=3100, ceiling_mb=2048, limit_mb=4096, recycles=3)

#: (tab name, the session key its turns run on). The first two are named apart
#: from their key's fold; the rest are tabs whose fold already is their name.
_RESULT_TABS = [
    (f"{TASK_REVIEW_SLOT_PREFIX}{_TOKEN}", task_review_session_key("task-7c2e", _TOKEN)),
    ("workflow-r1", "dashboard:chat-closed-42"),
]
_FOLDED_TABS = [
    ("chat-1", "dashboard:chat-1"),
    ("telegram_5501_77", "telegram:5501:77"),
    ("cron-nightly", "cron:nightly"),
]
_IDS = ["task-review", "workflow-result", "dashboard", "channel", "cron"]


def _open(tmp_path, name: str, key: str):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot(name, linked_session_key=key)
    slot.append("user", "Why did step 3 fail?", "msg msg-u", broadcast=False)
    slot.append("assistant", "The fixture path was wrong.", "msg msg-a", broadcast=False)
    frames: list[tuple[str, dict]] = []
    state.broadcast_ws = lambda kind, data: frames.append((kind, data))

    async def _no_channel_notice(*_args, **_kwargs) -> None:
        return None

    # A channel key's compaction also goes to its conversation; that leg is not
    # what this file pins, so it is answered here without a transport.
    state._notify_channel_compaction = _no_channel_notice
    return state, slot, frames


@pytest.fixture(params=_RESULT_TABS + _FOLDED_TABS, ids=_IDS)
def tab(tmp_path, request):
    name, key = request.param
    state, slot, frames = _open(tmp_path, name, key)
    yield state, slot, frames, name, key
    set_dashboard_surfaced(())


@pytest.fixture
def no_oauth_banners(monkeypatch):
    from kiro_crew.dashboard import chat_utils

    monkeypatch.setattr(chat_utils, "_broadcast_expired_oauth_banners", lambda state, slot: None)


@pytest.mark.parametrize("name,key", _RESULT_TABS, ids=_IDS[:2])
def test_a_result_tab_is_published_under_its_own_name_and_the_fold_names_no_slot(
    tmp_path, name, key
):
    state, _slot, _frames = _open(tmp_path, name, key)
    try:
        assert has_dashboard_surface(key)
        assert dashboard_tab_name(key) == name
        assert dashboard_slot_key(key) != name
        assert state.get_slot(dashboard_slot_key(key)) is None
    finally:
        set_dashboard_surfaced(())


@pytest.mark.asyncio
async def test_a_threshold_compaction_posts_its_notice_and_resets_the_meter(tab):
    state, slot, frames, name, key = tab
    state.wire_session_compact_callback()
    (on_compacted,) = state.sessions.set_compact_callback.call_args.args
    (on_compacting,) = state.sessions.set_compacting_callback.call_args.args
    before = len(slot._messages)

    on_compacting(key, True)
    assert slot._compacting is True
    await on_compacted(key, 86.0, success=True)
    on_compacting(key, False)
    assert slot._compacting is False

    assert [r["content"] for r in slot._messages[before:]] == ["🔄 Auto-compacted at 86%."]
    resets = [d for k, d in frames if k == "context_usage" and d.get("reset")]
    assert resets == [{"slot": name, "pct": 0.0, "reset": True}]


@pytest.mark.asyncio
async def test_a_watchdog_recycle_and_the_mid_turn_notices_post_their_rows(tab, no_oauth_banners):
    state, slot, _frames, _name, key = tab
    state.wire_session_recycle_callback()
    (on_recycled,) = state.sessions.set_recycle_callback.call_args.args
    before = len(slot._messages)

    await on_recycled(key, reason="RSS over the limit")
    state.sessions.on_stuck_turn(key, 600.0)
    state.sessions.on_leftover_memory(key, "leftover notice")
    state.sessions.on_rss_hold(key, _HOLD)

    assert [r["content"] for r in slot._messages[before:]] == [
        _SESSION_RECYCLED_NOTICE.format(reason="RSS over the limit"),
        stuck_turn_notice(600.0),
        "leftover notice",
        rss_hold_notice(_HOLD),
    ]
    # The agent's next prompt is told its background work ended with the process.
    notes = [
        n for n in slot._pending_subagent_failures if n.startswith(SESSION_RESTARTED_NOTICE_PREFIX)
    ]
    assert len(notes) == 1


@pytest.mark.asyncio
async def test_a_reopened_origin_chat_wins_over_its_workflow_result_tab(tmp_path):
    state = _make_state(tmp_path)
    key = "dashboard:chat-closed-42"
    origin = state.get_or_create_slot("chat-closed-42")
    result = state.get_or_create_slot("workflow-r1", linked_session_key=key)
    try:
        # The result tab opened second, and the slot sync still publishes the chat
        # its key's fold names: the published name and the lookup agree on the origin.
        assert dashboard_tab_name(key) == "chat-closed-42"
        state.broadcast_ws = lambda kind, data: None
        state.wire_session_compact_callback()
        (on_compacted,) = state.sessions.set_compact_callback.call_args.args
        before_result = len(result._messages)

        await on_compacted(key, 86.0, success=True)

        assert origin._messages[-1]["content"] == "🔄 Auto-compacted at 86%."
        assert len(result._messages) == before_result
    finally:
        set_dashboard_surfaced(())


def test_a_mid_turn_notice_goes_to_the_tab_running_the_turn(tmp_path):
    state = _make_state(tmp_path)
    key = "dashboard:chat-closed-42"
    origin = state.get_or_create_slot("chat-closed-42")
    result = state.get_or_create_slot("workflow-r1", linked_session_key=key)
    try:
        result._active_turn_session_key = key
        state.broadcast_ws = lambda kind, data: None
        state.wire_session_recycle_callback()
        before_origin = len(origin._messages)

        state.sessions.on_stuck_turn(key, 600.0)

        assert result._messages[-1]["content"] == stuck_turn_notice(600.0)
        assert len(origin._messages) == before_origin
    finally:
        set_dashboard_surfaced(())


@pytest.mark.asyncio
async def test_a_result_tab_linked_after_it_opened_still_gets_the_notice(tmp_path):
    # The older workflow fallback opens ``workflow-<run>`` first and links the
    # closed chat's key afterwards, so no tab name is published for that key.
    state = _make_state(tmp_path)
    key = "dashboard:chat-closed-42"
    result = state.get_or_create_slot("workflow-r1")
    result.linked_session_key = key
    try:
        assert dashboard_tab_name(key) == ""
        state.broadcast_ws = lambda kind, data: None
        state.wire_session_compact_callback()
        (on_compacted,) = state.sessions.set_compact_callback.call_args.args

        await on_compacted(key, 86.0, success=True)

        assert result._messages[-1]["content"] == "🔄 Auto-compacted at 86%."
    finally:
        set_dashboard_surfaced(())


def test_the_compacting_flag_clears_on_a_tab_that_stopped_being_first(tmp_path):
    state = _make_state(tmp_path)
    key = "dashboard:chat-closed-42"
    result = state.get_or_create_slot("workflow-r1", linked_session_key=key)
    try:
        state.wire_session_compact_callback()
        (on_compacting,) = state.sessions.set_compacting_callback.call_args.args
        on_compacting(key, True)
        assert result._compacting is True

        # The origin chat is reopened while the compaction runs.
        origin = state.get_or_create_slot("chat-closed-42")
        on_compacting(key, False)

        assert result._compacting is False
        assert origin._compacting is False
    finally:
        set_dashboard_surfaced(())


def test_a_memory_guard_stop_posts_its_notice(tab):
    state, slot, _frames, _name, key = tab
    wire_memory_guard(state)
    before = len(slot._messages)

    state.sessions.on_memory_guard_stop(key, "stopped it", None)

    assert [r["content"] for r in slot._messages[before:]] == ["stopped it"]


def test_a_memory_guard_notice_goes_to_the_tab_running_the_turn(tmp_path):
    state = _make_state(tmp_path)
    key = "dashboard:chat-closed-42"
    origin = state.get_or_create_slot("chat-closed-42")
    result = state.get_or_create_slot("workflow-r1", linked_session_key=key)
    try:
        result._active_turn_session_key = key
        state.broadcast_ws = lambda kind, data: None
        wire_memory_guard(state)
        before_origin = len(origin._messages)

        state.sessions.on_memory_guard_stop(key, "stopped it", None)

        assert [r["content"] for r in result._messages] == ["stopped it"]
        assert len(origin._messages) == before_origin
    finally:
        set_dashboard_surfaced(())


def test_a_memory_guard_notice_goes_to_a_reopened_origin_chat_between_turns(tmp_path):
    state = _make_state(tmp_path)
    key = "dashboard:chat-closed-42"
    origin = state.get_or_create_slot("chat-closed-42")
    result = state.get_or_create_slot("workflow-r1", linked_session_key=key)
    try:
        state.broadcast_ws = lambda kind, data: None
        wire_memory_guard(state)

        state.sessions.on_memory_guard_stop(key, "stopped it", None)

        assert [r["content"] for r in origin._messages] == ["stopped it"]
        assert result._messages == []
    finally:
        set_dashboard_surfaced(())


@pytest.mark.asyncio
@pytest.mark.parametrize("running", [False, True], ids=["between-turns", "running-a-turn"])
async def test_a_channel_chat_shown_only_in_a_result_tab_keeps_its_channel_notice(
    tmp_path, monkeypatch, running
):
    sent: list[tuple[str, str, str]] = []
    delivered = asyncio.Event()

    async def deliver(state, session_key, text, *, tool_name, ready):
        sent.append((session_key, text, tool_name))
        delivered.set()

    monkeypatch.setattr(memory_guard_events, "deliver_channel_text", deliver)
    state = _make_state(tmp_path)
    key = "telegram:5501:77"
    result = state.get_or_create_slot("workflow-r1", linked_session_key=key)
    try:
        if running:
            result._active_turn_session_key = key
        state.broadcast_ws = lambda kind, data: None
        wire_memory_guard(state)

        state.sessions.on_memory_guard_stop(key, "stopped it", None)

        # The person is on the channel: a result tab does not take the notice from it.
        assert result._messages == []
        await asyncio.wait_for(delivered.wait(), timeout=30)
        assert sent == [(key, "stopped it", "chat.memory_guard_notice")]
    finally:
        set_dashboard_surfaced(())


@pytest.mark.asyncio
@pytest.mark.parametrize("name,key", _RESULT_TABS, ids=_IDS[:2])
async def test_a_result_tabs_guard_report_is_filed_under_its_session_key(
    tmp_path, monkeypatch, name, key
):
    filed: list[tuple[str, str, str | None]] = []
    recorded = asyncio.Event()

    async def record(state, worker_key, summary, *, expect_item=None):
        filed.append((worker_key, summary, expect_item))
        recorded.set()

    monkeypatch.setattr(memory_guard_report, "record_guard_report", record)
    state, slot, _frames = _open(tmp_path, name, key)
    try:
        wire_memory_guard(state)

        state.sessions.on_memory_guard_stop(key, "stopped it", "summary", "it_9")
        await asyncio.wait_for(recorded.wait(), timeout=30)

        # The ledger is keyed by the session, whatever the tab that shows it is called.
        assert filed == [(session_ledger.ledger_key(dashboard_slot_key(key)), "summary", "it_9")]
        assert slot._messages[-1]["content"] == "stopped it"
    finally:
        set_dashboard_surfaced(())
