"""The hooks a dashboard state gives the KAS workflow router.

``router.dashboard_hooks(state)`` turns a held step ask into one bell note that
opens its chat, marks that note read once the ask is gone, writes a run's notice
rows into an open chat, and marks an open chat as reached by other work. These
tests drive each hook against a stand-in state and check what the state was told.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from kiro_crew.kas_workflows import router as router_mod
from kiro_crew.testing.wait import await_until


class _State:
    """A dashboard state with one open chat, a bell log and a record of each call."""

    def __init__(self, notes: list[dict] | None = None) -> None:
        self.slot = SimpleNamespace(key="chat-1", _others_wrote=False, _wake_foreign_wrote=False)
        self._notification_log = list(notes or [])
        self.notified: list[tuple[tuple, dict]] = []
        self.acked: list[str] = []
        self.all_acked = asyncio.Event()
        self.expected_acks = 0

    def get_slot(self, key: str):
        return self.slot if key == "chat-1" else None

    def notify(self, *args, **kwargs) -> None:
        self.notified.append((args, kwargs))

    async def ack_notification(self, ts: str) -> None:
        self.acked.append(ts)
        if len(self.acked) >= self.expected_acks:
            self.all_acked.set()


def test_a_held_step_ask_becomes_one_critical_approval_note_that_opens_its_chat():
    # Given: the hooks of a dashboard state
    state = _State()
    hooks = router_mod.dashboard_hooks(state)

    # When: the router reports a held step ask for the chat "chat 1/a"
    hooks.notify("ask-7", "chat 1/a", "Step waits", "Allow fs_write?", {"run": "w1"})

    # Then: one approval note on the system.approval channel links to that chat
    assert len(state.notified) == 1
    args, kwargs = state.notified[0]
    assert args == ("approval", "Step waits", "Allow fs_write?")
    assert kwargs == {
        "meta": {"run": "w1", "slot": "chat 1/a"},
        "kas_ask": "ask-7",
        "url": "/chat?slot=chat%201%2Fa",
        "channel": "system.approval",
        "publisher_session": "chat 1/a",
    }


@pytest.mark.asyncio
async def test_a_gone_ask_marks_only_its_own_unread_notes_read():
    # Given: two unread notes and one read note of ask-7, and an unread note of another ask
    state = _State(
        [
            {"kas_ask": "ask-7", "ts": "t1"},
            {"kas_ask": "ask-7", "ts": "t2", "acked": True},
            {"kas_ask": "ask-8", "ts": "t3"},
            {"kas_ask": "ask-7", "ts": "t4"},
            {"kas_ask": "ask-7", "ts": ""},
        ]
    )
    state.expected_acks = 2
    hooks = router_mod.dashboard_hooks(state)

    # When: ask-7 is gone
    hooks.retire("ask-7")
    await await_until(state.all_acked, what="both notes of ask-7 marked read")

    # Then: its two unread notes with a stamp are marked read, and nothing else
    assert sorted(state.acked) == ["t1", "t4"]


def test_a_gone_ask_with_no_event_loop_marks_nothing_and_does_not_raise():
    # Given: an unread note of ask-7 and no running event loop
    state = _State([{"kas_ask": "ask-7", "ts": "t1"}])
    hooks = router_mod.dashboard_hooks(state)

    # When: ask-7 is gone
    hooks.retire("ask-7")

    # Then: no note is marked read
    assert state.acked == []


def test_a_notice_row_for_an_open_chat_is_written_and_reported_written():
    # Given: the hooks of a state whose chat-1 is open
    state = _State()
    hooks = router_mod.dashboard_hooks(state)

    # When: the router writes a run's outcome into chat-1
    with patch("kiro_crew.dashboard.state.append_and_surface") as append:
        written = hooks.append_marker("chat-1", "Run finished", {"run": "w1"})

    # Then: one notice row is appended to that chat and the hook says it was written
    assert written is True
    append.assert_called_once_with(
        state, state.slot, "notice", "Run finished", "msg msg-info", meta={"run": "w1"}
    )


def test_a_notice_row_for_a_chat_that_is_not_open_is_not_written():
    # Given: the hooks of a state where chat-2 is not open
    state = _State()
    hooks = router_mod.dashboard_hooks(state)

    # When: the router writes a run's outcome into chat-2
    with patch("kiro_crew.dashboard.state.append_and_surface") as append:
        written = hooks.append_marker("chat-2", "Run finished", {"run": "w1"})

    # Then: nothing is appended and the hook says so
    assert written is False
    append.assert_not_called()


def test_marking_a_chat_that_is_not_open_changes_no_chat():
    # Given: the hooks of a state where only chat-1 is open
    state = _State()
    hooks = router_mod.dashboard_hooks(state)

    # When: the router marks chat-2 as reached by other work
    hooks.mark_others_wrote("chat-2")

    # Then: chat-1 is left as it was
    assert state.slot._others_wrote is False
    assert state.slot._wake_foreign_wrote is False


def test_marking_an_open_chat_marks_it_for_its_deny_rules_and_its_job_wakes():
    # Given: the hooks of a state whose chat-1 is open and unmarked
    state = _State()
    hooks = router_mod.dashboard_hooks(state)

    # When: the router marks chat-1 as reached by other work
    hooks.mark_others_wrote("chat-1")

    # Then: both marks are set: the deny-rule one and the background job wake one
    assert state.slot._others_wrote is True
    assert state.slot._wake_foreign_wrote is True
