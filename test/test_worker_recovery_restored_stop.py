"""A Stop of a restored worker in its recovery delay is on disk before it answers.

The worker's turn died; the gateway restarted and restored its tab from disk (the
open-tab restore, which leaves the slot clean); the recovery scheduled its resume after
the start delay; a person pressed Stop during that delay. The Stop's mark is a change to
a row the restore loaded, not a new row, so the save must still write it. Otherwise the
Stop answers "saved", and the next start resumes the stopped worker.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import pytest
from test_worker_recovery_stop_once import _BLOCKED, _ERR, _chat, _fire, _report_kind, _world

from kiro_crew.dashboard import worker_orphans
from kiro_crew.dashboard import worker_recovery as wr
from kiro_crew.dashboard.chat_persistence import restore_open_slots
from kiro_crew.dashboard.chat_utils import _history_key_for

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _marked_on_disk(state, key: str) -> bool:
    path = state.conversation_log._path(_history_key_for(key))
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    return any("recovery_stop_told" in (r.get("meta") or {}) for r in rows)


async def _gateway_start(suite, state, monkeypatch, tmp_path, client):
    """A clean stop of the old gateway, then a new one that restores the tabs from disk."""
    import kiro_crew.dashboard.chat_resume_all as cra
    import kiro_crew.dashboard.work_dispatch_batch as wdb

    monkeypatch.setattr(cra, "_memory_preparation_settled", AsyncMock(return_value=None))
    monkeypatch.setattr(
        worker_orphans, "report_orphans", AsyncMock(return_value=None), raising=False
    )
    monkeypatch.setattr(wdb, "restart_unstarted", AsyncMock(return_value=None))
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: None)
    state._persist_open_slots()
    fresh = suite._make_state(tmp_path, monkeypatch)
    suite._wire_sessions(fresh, client)
    with fresh.suspend_slots_push():
        restore_open_slots(fresh)
    await wr.resume_after_start(fresh)
    return fresh


@pytest.mark.asyncio
async def test_a_stop_in_the_recovery_delay_of_a_restored_worker_is_saved(tmp_path, monkeypatch):
    from kiro_crew.dashboard.chat import _run_chat

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))  # where the restore reads the tabs
    _item, bells, reports = _world(monkeypatch, "error")
    suite, state, slot, calls, mode = await _chat(tmp_path, monkeypatch, "error", False)
    client = state.sessions.get_or_create.return_value[0]  # the same engine after a start
    with patch("kiro_crew.dashboard.chat_runner._recovery_delay", AsyncMock(return_value=None)):
        await _run_chat(state, slot, "hello")  # dies: its resume is due
        await suite._drain_bg(state)
        new = await _gateway_start(suite, state, monkeypatch, tmp_path, client)
        restored = new._slots["s1"]
        assert restored._dirty is False and restored._resumed_count > 0  # as the restore left it
        assert "s1" in wr.recovery(new).due  # its resume waits out the start delay
        answered = await wr.stop_held(new, restored)
        await suite._drain_bg(new)
        assert answered is True
        assert _marked_on_disk(new, "s1"), "the Stop answered saved, but its mark is not on disk"
        before = len(calls)
        mode["fail"] = False
        again = await _gateway_start(suite, new, monkeypatch, tmp_path, client)
        await _fire(suite, again)
    assert len(calls) - before == 0, "a second start resumed the stopped worker"
    assert bells == [_ERR] and [_report_kind(r) for r in reports][-1] == _BLOCKED


@pytest.mark.asyncio
@pytest.mark.parametrize("rows", ["no_new_rows", "new_rows"])
async def test_the_stop_mark_reaches_disk_with_or_without_new_rows(rows, tmp_path, monkeypatch):
    """A restored worker that gained a row after the start (a person's note, say) was
    already dirty; one that gained none must be written all the same."""
    from kiro_crew.dashboard.chat import _run_chat

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _world(monkeypatch, "error")
    suite, state, slot, _calls, _mode = await _chat(tmp_path, monkeypatch, "error", False)
    client = state.sessions.get_or_create.return_value[0]
    with patch("kiro_crew.dashboard.chat_runner._recovery_delay", AsyncMock(return_value=None)):
        await _run_chat(state, slot, "hello")
        await suite._drain_bg(state)
        new = await _gateway_start(suite, state, monkeypatch, tmp_path, client)
        restored = new._slots["s1"]
        if rows == "new_rows":
            restored.append("system", "a note after the start", "msg msg-sys")
        assert await wr.stop_held(new, restored) is True
        await suite._drain_bg(new)
    assert _marked_on_disk(new, "s1")


@pytest.mark.asyncio
async def test_a_stop_whose_save_fails_answers_not_saved_and_stays_dirty(tmp_path, monkeypatch):
    """The save raising: the Stop answers False, and the slot stays dirty so the
    periodic flush writes the mark."""
    from kiro_crew.dashboard import chat_persistence
    from kiro_crew.dashboard.chat import _run_chat

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _world(monkeypatch, "error")
    suite, state, slot, _calls, _mode = await _chat(tmp_path, monkeypatch, "error", False)
    client = state.sessions.get_or_create.return_value[0]
    with patch("kiro_crew.dashboard.chat_runner._recovery_delay", AsyncMock(return_value=None)):
        await _run_chat(state, slot, "hello")
        await suite._drain_bg(state)
        new = await _gateway_start(suite, state, monkeypatch, tmp_path, client)
        restored = new._slots["s1"]
        monkeypatch.setattr(
            chat_persistence, "save_slot_off_loop", AsyncMock(side_effect=OSError("disk full"))
        )
        assert await wr.stop_held(new, restored) is False
        await suite._drain_bg(new)
    assert restored._dirty is True and not _marked_on_disk(new, "s1")
