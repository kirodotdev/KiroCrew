"""Four lookups reach a tab whose name is not its session key folded.

A Task Runner result chat is the tab ``task-review-<token>`` running on
``taskrunner:<task>:chat:<token>``, and a workflow result tab minted for a closed
chat is ``workflow-<run>`` running on that chat's ``dashboard:<chat>`` key, so the
key folded (``dashboard_slot_key``) names a slot that does not exist. These must
still find the tab:

1. the ``slot`` a sub-agent's frames and the slot row's sub-agent fields carry
   (``subagent_event_slot``);
2. the Task Runner notice a run also posts into the conversation it was started
   from (``task_run_notices.post_to_origin_tab``);
3. the link on a bell note the chat's agent publishes
   (``_publishing_session_meta``);
4. the tabs the idle sweep keeps for a session that holds an MCP resource
   subscription (``slot_retention._subscribed_slot_keys``).

Tabs whose fold is their name (an ordinary chat, a channel-born tab, a cron tab)
answer as before, and so does a session no tab shows.

Driven against a real ``DashboardState``, its slots and the real surface registry.
Counts rows and compares names, never time: the idle tabs carry fixed timestamps.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from chat_test_helpers import _make_state
from test_session_notices_reach_named_tab import _FOLDED_TABS, _IDS, _RESULT_TABS

from kiro_crew.dashboard import slot_retention
from kiro_crew.dashboard import task_run_notices as origin
from kiro_crew.dashboard.chat_utils import (
    _sync_dashboard_slots,
    slot_history_key,
    subagent_event_slot,
)
from kiro_crew.dashboard.handlers.messaging import _publishing_session_meta
from kiro_crew.dashboard.state_parts.slots_frame import (
    _published_queued_by_slot,
    _published_queued_reason_by_slot,
    _running_by_slot,
)
from kiro_crew.dashboard.system_notices import TASKRUNNER_NOTICE_KIND
from kiro_crew.dashboard.ws import build_persisted_subagent_frame
from kiro_crew.session_surface import dashboard_tab_name, set_dashboard_surfaced

_ALL_TABS = _RESULT_TABS + _FOLDED_TABS
_CLOSED_CHAT = "dashboard:chat-closed-42"
_NOW = datetime(2026, 10, 1, tzinfo=timezone.utc)
_CUTOFF = (_NOW - timedelta(days=7)).timestamp()
_NO_TAB = ["dashboard:chat-gone", "taskrunner:task-7c2e", "telegram:5501:78", "cron:weekly"]
_NO_TAB_IDS = ["closed-chat", "task-run-with-no-chat", "channel-chat-with-no-tab", "cron-no-tab"]


@pytest.fixture
def state(tmp_path):
    made = _make_state(tmp_path)
    made.broadcast_ws = lambda kind, data: None
    yield made
    set_dashboard_surfaced(())


def _idle(state, name: str, key: str = ""):
    """Open tab *name* (on *key* when given) with one message a month old."""
    slot = state.get_or_create_slot(name, linked_session_key=key)
    slot.append("user", "msg", ts=(_NOW - timedelta(days=30)).isoformat())
    slot.drain()
    return slot


def _subscribe(monkeypatch, *session_keys: str) -> None:
    """A started resource subscription service holding one record per key."""
    from kiro_crew.mcp_gateway import resource_subscriptions

    records = [SimpleNamespace(session_key=key) for key in session_keys]
    service = SimpleNamespace(started=True, store_unreadable=False, records=lambda: records)
    monkeypatch.setattr(resource_subscriptions, "active_service", lambda: service)


# ── 1. Sub-agent frames ──


@pytest.mark.parametrize("name,key", _ALL_TABS, ids=_IDS)
def test_a_sub_agents_frames_carry_the_name_of_the_tab_showing_its_parent(state, name, key):
    state.get_or_create_slot(name, linked_session_key=key)
    subs = MagicMock()
    subs.published_queued_depths.return_value = {key: 2}
    subs.published_queued_labels.return_value = {key: {"reason": "capacity"}}
    # A nested child counts on the chat its spawn tree started from.
    subs.running = [SimpleNamespace(root_session_key=key, parent_session_key="subagent:p1")]

    assert subagent_event_slot(key) == name
    # The slot row's queued depth, wait label and running flag are routed the same way.
    assert _published_queued_by_slot(subs) == {name: 2}
    assert _published_queued_reason_by_slot(subs) == {name: {"reason": "capacity"}}
    assert _running_by_slot(subs) == frozenset({name})
    # So is a finished run's card replayed from its durable record.
    frame = build_persisted_subagent_frame({"id": "a1", "parent_session": key}, redact=str)
    assert frame["data"]["slot"] == name


@pytest.mark.parametrize("order", ["origin-first", "result-first"])
def test_a_reopened_origin_chat_gets_the_frames_whichever_tab_opened_first(state, order):
    names = ["chat-closed-42", "workflow-r1"]
    for name in names if order == "origin-first" else reversed(names):
        state.get_or_create_slot(name, linked_session_key=_CLOSED_CHAT)

    # The tab a sub-agent's completion is delivered to, so frames and result meet there.
    assert dashboard_tab_name(_CLOSED_CHAT) == "chat-closed-42"
    assert subagent_event_slot(_CLOSED_CHAT) == "chat-closed-42"


def test_two_result_tabs_of_one_closed_chat_route_the_frames_to_the_first(state):
    state.get_or_create_slot("workflow-r1", linked_session_key=_CLOSED_CHAT)
    state.get_or_create_slot("workflow-r2", linked_session_key=_CLOSED_CHAT)

    assert subagent_event_slot(_CLOSED_CHAT) == "workflow-r1"


@pytest.mark.parametrize("order", ["cron-first", "result-first"])
def test_a_cron_tab_keeps_its_frames_beside_a_result_tab_on_its_key(state, order):
    names = ["cron-nightly", "workflow-r1"]
    for name in names if order == "cron-first" else reversed(names):
        state.get_or_create_slot(name, linked_session_key="cron:nightly")

    assert subagent_event_slot("cron:nightly") == "cron-nightly"
    # A run of the job has no tab of its own: its frames go to the job's tab, as before.
    assert subagent_event_slot("cron:nightly:run-1") == "cron-nightly"


def test_a_tab_linked_after_it_opened_gets_the_frames_from_the_next_slot_sync(state):
    # The older workflow fallback opens ``workflow-<run>`` first and links the
    # closed chat's key afterwards, so no tab name is published for that key yet.
    result = state.get_or_create_slot("workflow-r1")
    result.linked_session_key = _CLOSED_CHAT
    assert subagent_event_slot(_CLOSED_CHAT) == "chat-closed-42"

    state.get_or_create_slot("chat-2")

    assert subagent_event_slot(_CLOSED_CHAT) == "workflow-r1"


class _NotAString:
    """What a broken session map can answer for a channel stem: hashable, not a string."""


def test_two_tabs_linked_to_one_key_that_is_not_a_string_are_published_unfolded(state):
    # ``surface_channel_session`` binds what the session map answers, and a test
    # double's map answers every stem with one object. The sync must publish it
    # by identity, as it always did, and never fold it as a string.
    key = _NotAString()
    first = state.get_or_create_slot("chat-a")
    second = state.get_or_create_slot("chat-b")
    first.linked_session_key = second.linked_session_key = key

    _sync_dashboard_slots(state)

    assert dashboard_tab_name(key) == "chat-a"


@pytest.mark.parametrize("key", _NO_TAB, ids=_NO_TAB_IDS)
def test_a_parent_no_tab_shows_keeps_its_raw_slot_value(state, key):
    state.get_or_create_slot("chat-1")
    state.get_or_create_slot("workflow-r1", linked_session_key=_CLOSED_CHAT)

    assert subagent_event_slot(key) == key.removeprefix("dashboard:")


# ── 2. Task Runner notices ──


@pytest.mark.asyncio
@pytest.mark.parametrize("name,key", _ALL_TABS, ids=_IDS)
async def test_a_task_run_notice_lands_in_the_tab_showing_its_origin(state, name, key):
    slot = state.get_or_create_slot(name, linked_session_key=key)

    assert await origin.post_to_origin_tab(state, key, "Step 3: process died", "task-7c2e")

    rows = [(r["content"], r["meta"]["kind"], r["meta"]["task_id"]) for r in slot._messages]
    assert rows == [("Step 3: process died", TASKRUNNER_NOTICE_KIND, "task-7c2e")]


@pytest.mark.asyncio
@pytest.mark.parametrize("running", [False, True], ids=["between-turns", "running-a-turn"])
async def test_a_task_run_notice_goes_to_the_tab_running_the_turn_else_the_origin(state, running):
    reopened = state.get_or_create_slot("chat-closed-42")
    result = state.get_or_create_slot("workflow-r1", linked_session_key=_CLOSED_CHAT)
    if running:
        result._active_turn_session_key = _CLOSED_CHAT

    assert await origin.post_to_origin_tab(state, _CLOSED_CHAT, "Step 3: process died")

    landed, other = (result, reopened) if running else (reopened, result)
    assert [r["content"] for r in landed._messages] == ["Step 3: process died"]
    assert other._messages == []


@pytest.mark.asyncio
@pytest.mark.parametrize("key", _NO_TAB, ids=_NO_TAB_IDS)
async def test_a_task_run_notice_for_a_session_no_tab_shows_is_left_to_the_bell(state, key):
    other = state.get_or_create_slot("chat-1")
    result = state.get_or_create_slot("workflow-r1", linked_session_key=_CLOSED_CHAT)

    assert await origin.post_to_origin_tab(state, key, "Step 3: process died") is False

    assert other._messages == result._messages == []


# ── 3. The link on a bell note ──


@pytest.mark.parametrize("name,key", _ALL_TABS, ids=_IDS)
def test_a_bell_note_links_back_to_the_tab_showing_its_publisher(state, name, key):
    slot = state.get_or_create_slot(name, linked_session_key=key)

    assert _publishing_session_meta(state, key) == {
        "slot": name,
        "history_key": slot_history_key(slot),
    }


@pytest.mark.parametrize("running", [False, True], ids=["between-turns", "running-a-turn"])
def test_a_bell_note_links_to_the_tab_running_the_turn_else_the_origin(state, running):
    state.get_or_create_slot("chat-closed-42")
    result = state.get_or_create_slot("workflow-r1", linked_session_key=_CLOSED_CHAT)
    if running:
        result._active_turn_session_key = _CLOSED_CHAT

    meta = _publishing_session_meta(state, _CLOSED_CHAT)

    assert meta == {
        "slot": "workflow-r1" if running else "chat-closed-42",
        "history_key": _CLOSED_CHAT,
    }


@pytest.mark.parametrize("key", _NO_TAB + [""], ids=_NO_TAB_IDS + ["no-attested-key"])
def test_a_bell_note_from_a_session_no_tab_shows_carries_no_link(state, key):
    state.get_or_create_slot("chat-1")
    state.get_or_create_slot("workflow-r1", linked_session_key=_CLOSED_CHAT)

    assert _publishing_session_meta(state, key) is None


# ── 4. The idle sweep ──


@pytest.mark.parametrize("name,key", _ALL_TABS, ids=_IDS)
def test_the_idle_selection_keeps_the_tab_whose_session_holds_a_subscription(
    state, monkeypatch, name, key
):
    _idle(state, name, key)
    _idle(state, "idle-other")
    _subscribe(monkeypatch, key)

    assert slot_retention._subscribed_slot_keys([key]) == {name}
    assert slot_retention.service_subscribed_slot_keys() == {name}
    stale, _active = slot_retention.select_idle_slot_keys(state, looped=set(), cutoff=_CUTOFF)

    # The tab nobody subscribes is idle; the subscribed session's tab is kept.
    assert stale == ["idle-other"]


def test_the_idle_selection_keeps_one_tab_of_a_subscribed_session_shown_in_two(state, monkeypatch):
    _idle(state, "workflow-r1", _CLOSED_CHAT)
    _idle(state, "chat-closed-42")
    _subscribe(monkeypatch, _CLOSED_CHAT)

    stale, _active = slot_retention.select_idle_slot_keys(state, looped=set(), cutoff=_CUTOFF)

    # The reopened chat is kept. Closing the result tab leaves the subscription
    # with the session, which the chat still shows.
    assert stale == ["workflow-r1"]


@pytest.mark.parametrize("key", _NO_TAB, ids=_NO_TAB_IDS)
def test_a_subscription_of_a_session_no_tab_shows_keeps_no_tab(state, monkeypatch, key):
    _idle(state, "chat-1")
    _idle(state, "workflow-r1", _CLOSED_CHAT)
    _subscribe(monkeypatch, key)

    stale, _active = slot_retention.select_idle_slot_keys(state, looped=set(), cutoff=_CUTOFF)

    assert stale == ["chat-1", "workflow-r1"]
