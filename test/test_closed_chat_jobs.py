"""What closing a chat does to the background jobs that run in it.

The close's answer counts them and each is recorded as cancelled by the close, so the
engine's exit that follows does not turn them into jobs whose end is not known. Driven
through the real DELETE handler and the real close path, with the history save and the
session teardown stubbed out.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest
from chat_test_helpers import _make_state
from test_conductor_close_closes_workers import _crew, _quiet_close, _Req  # noqa: F401

from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard import chat_handlers as handlers
from kiro_crew.dashboard.chat_utils_slots import effective_session_key

_EXIT = "The engine that ran this job stopped; how the job ended is not known."


def _run_job(slot, job: str) -> str:
    """A running job in *slot*'s chat, on an engine of its own; its session id."""
    sid = f"sid-{slot.key}"
    bt.STORE.upsert(
        sid,
        bt.BACKEND_KAS,
        job,
        runtime_tag=f"rt-{slot.key}",
        status=bt.STATUS_RUNNING,
        # A KAS job always names its start, which is what a stop's leftover check reads.
        started_at="2026-01-01T00:00:00+00:00",
    )
    bt.STORE.bind(sid, effective_session_key(slot), None)
    return sid


async def _close(state, name: str) -> dict:
    resp = await handlers.api_chat_slot_delete(_Req(state, name))
    assert resp.status == 200
    return json.loads(resp.text)


def _ended(sid: str, job: str) -> tuple[str, str | None]:
    task = bt.STORE.get(sid, job)
    assert task is not None
    return task.status, task.stop_reason


@pytest.mark.asyncio
async def test_a_closed_chats_jobs_are_counted_and_recorded_as_stopped_by_the_close(tmp_path):
    state = _make_state(tmp_path)
    chat, other = (state.get_or_create_slot(n) for n in ("chat-1", "chat-10"))
    sid, other_sid = _run_job(chat, "j1"), _run_job(other, "k1")
    _run_job(chat, "j2")
    _run_job(chat, "j3")
    bt.STORE.mark_crew_stop(sid, "j3", bt.STOP_TIME_LIMIT, "stopping")
    bt.STORE.upsert(sid, bt.BACKEND_KAS, "done", status=bt.STATUS_COMPLETED)

    async def _engine_exits(*_a, **_k) -> None:
        bt.STORE.runtime_exited("rt-chat-1", _EXIT)

    state.sessions.remove = AsyncMock(side_effect=_engine_exits)
    body = await _close(state, "chat-1")
    assert body == {"ok": True, "background_jobs_running": 3}
    for job in ("j1", "j2"):
        assert _ended(sid, job) == (bt.STATUS_CANCELLED, bt.STOP_SESSION_CLOSE)
    assert _ended(sid, "j3") == (bt.STATUS_CANCELLED, bt.STOP_TIME_LIMIT)
    assert _ended(sid, "done") == (bt.STATUS_COMPLETED, None)
    assert _ended(other_sid, "k1") == (bt.STATUS_RUNNING, None)


@pytest.mark.asyncio
async def test_closing_the_tab_of_a_channels_session_leaves_its_jobs_running(tmp_path):
    """The session outlives its tab, so nothing stops and the answer names nothing."""
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot.linked_session_key = "slack:C1:1.2"
    sid = _run_job(slot, "j1")
    assert await _close(state, "chat-1") == {"ok": True}
    assert _ended(sid, "j1") == (bt.STATUS_RUNNING, None)


@pytest.mark.asyncio
async def test_a_conductors_close_counts_its_workers_jobs_but_not_those_that_stayed_open(
    tmp_path, monkeypatch
):
    state, slots = _crew(tmp_path)
    sids = {n: _run_job(slots[n], "j") for n in ("cond", "w1", "w2", "other")}
    real_close = handlers.close_slot

    async def _close_slot(state_, slot, name, **kw):
        if name == "w2":
            raise handlers.SlotCloseError("save failed", "history_save_failed")
        return await real_close(state_, slot, name, **kw)

    monkeypatch.setattr(handlers, "close_slot", _close_slot)
    body = await _close(state, "cond")
    assert body["failed_workers"] == ["w2"]
    assert body["background_jobs_running"] == 2  # the conductor's and w1's
    ended = {n: _ended(sid, "j")[0] for n, sid in sids.items()}
    assert ended == {
        "cond": bt.STATUS_CANCELLED,
        "w1": bt.STATUS_CANCELLED,
        "w2": bt.STATUS_RUNNING,
        "other": bt.STATUS_RUNNING,
    }
