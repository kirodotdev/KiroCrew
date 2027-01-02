"""A restart brings an open Task Runner result chat back, and a pinned one stays pinned.

The result chat is the tab ``task-review-<token>`` running on
``taskrunner:<task>:chat:<token>``. The task id is not in the tab's name, so the
name alone cannot lead back to the transcript: the open-tab registry records
the transcript key beside the name, and the restore reads it from there.

Driven against a real ``DashboardState`` and its real ``ConversationLog``, with
the tab minted the way ``handlers/taskrunner._open_result_slot`` mints it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from chat_test_helpers import _make_state
from windows_sim import read_text_sharing_violation

from kiro_crew.dashboard.chat_persistence import restore_open_slots, restore_open_slots_async
from kiro_crew.dashboard.chat_persistence_parts import restore_drivers
from kiro_crew.dashboard.slot_ownership import TASK_REVIEW_SLOT_PREFIX, task_review_session_key

_TOKEN = "0f3c5a9e7b2d4c18a6e0f1b2c3d4e5f6"
_TAB = f"{TASK_REVIEW_SLOT_PREFIX}{_TOKEN}"
_SESSION = task_review_session_key("nightly:docs", _TOKEN)
_CRON_TAB = "cron-1a2b3c4d"
_CRON_SESSION = "cron:1a2b3c4d"


def _open_tabs(state, *, pinned: bool = False) -> None:
    """A result tab and a cron tab, each with one saved message."""
    result = state.get_or_create_slot(_TAB, linked_session_key=_SESSION)
    result.pinned = pinned
    result.append("user", "review the run")
    state.flush_slot_now(result)
    cron = state.get_or_create_slot(_CRON_TAB, linked_session_key=_CRON_SESSION)
    cron.append("user", "tick")
    state.flush_slot_now(cron)


def _restarted(tmp_path, *, pinned: bool = False):
    """Open both tabs, persist the open-tab set, and return a fresh state."""
    first = _make_state(tmp_path / "sessions")
    first.open_slots_restored = True
    _open_tabs(first, pinned=pinned)
    first._persist_open_slots()
    return _make_state(tmp_path / "sessions")


@pytest.mark.parametrize("pinned", [False, True], ids=["unpinned", "pinned"])
def test_restart_restores_an_open_result_tab(tmp_path, monkeypatch, pinned):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    state = _restarted(tmp_path, pinned=pinned)

    assert restore_open_slots(state) == 2
    slot = state._slots[_TAB]
    assert slot.linked_session_key == _SESSION
    assert slot.channel_origin is False
    assert state._slots[_CRON_TAB].channel_origin is False
    assert [m["content"] for m in slot.messages] == ["review the run"]
    assert bool(slot.pinned) is pinned


def test_restore_keeps_the_result_mapping_when_a_later_snapshot_read_fails(tmp_path, monkeypatch):
    """A sharing violation after the registry read cannot detach the result tab."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    state = _restarted(tmp_path)
    real_read_text = Path.read_text
    seen = {"n": 0}

    def _fail_second_read(path, *args, **kwargs):
        if path.name == "open_slots.json":
            seen["n"] += 1
            if seen["n"] == 2:
                raise PermissionError(f"[WinError 32] simulated sharing violation reading {path}")
        return real_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _fail_second_read)

    assert restore_open_slots(state) == 2
    assert seen["n"] >= 2
    assert state._slots[_TAB].linked_session_key == _SESSION


def test_a_transient_carried_mapping_read_failure_skips_the_snapshot_write(tmp_path, monkeypatch):
    """An unreadable mapping is unknown, not permission to erase it."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    state = _restarted(tmp_path)
    state.open_slots_restored = True
    state.unrestored_slot_keys = {_TAB}
    path = tmp_path / "open_slots.json"
    before = path.read_bytes()

    with read_text_sharing_violation(match="open_slots.json", times=2) as seen:
        state._persist_open_slots()

    assert seen["n"] == 2
    assert path.read_bytes() == before

    state._persist_open_slots()
    persisted = json.loads(path.read_text(encoding="utf-8"))
    assert persisted["transcripts"][_TAB] == _SESSION


def test_async_restart_restores_an_open_result_tab(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    state = _restarted(tmp_path, pinned=True)

    import asyncio

    assert asyncio.run(restore_open_slots_async(state)) == 2
    assert state._slots[_TAB].linked_session_key == _SESSION
    assert state._slots[_TAB].pinned


def test_the_next_flush_keeps_the_restored_result_tab(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    state = _restarted(tmp_path)
    restore_open_slots(state)
    state._persist_open_slots()

    again = _make_state(tmp_path / "sessions")
    assert restore_open_slots(again) == 2
    assert _TAB in again._slots


def test_a_flush_before_the_restore_keeps_the_result_tabs_transcript(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    state = _restarted(tmp_path)
    state.get_or_create_slot("chat-9-boot")
    state._persist_open_slots()

    assert restore_open_slots(state) == 2
    assert state._slots[_TAB].linked_session_key == _SESSION


def test_a_pinned_result_tab_past_the_budget_is_kept(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    state = _restarted(tmp_path, pinned=True)
    monkeypatch.setattr("kiro_crew.dashboard.chat_persistence.RESTORE_SLOT_BUDGET", 0)
    monkeypatch.setattr(restore_drivers, "_loop_slot_keys", lambda: set())

    restore_open_slots(state)

    assert _TAB in state._slots
    assert _CRON_TAB not in state._slots


def test_a_recorded_key_that_is_not_the_tabs_own_is_ignored(tmp_path, monkeypatch):
    """The registry can only point a result tab at its own minted session."""
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    state = _restarted(tmp_path)
    other = f"taskrunner:other:chat:{'9' * 32}"
    state.conversation_log.append(other, "user", "another chat")
    path = tmp_path / "open_slots.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["transcripts"] = {_TAB: other}
    path.write_text(json.dumps(data), encoding="utf-8")

    assert restore_open_slots(state) == 1
    assert _TAB not in state._slots
