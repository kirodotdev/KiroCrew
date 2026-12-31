"""KAS background jobs: a check-in on a silent running job opens a turn the chat reads.

KAS 0.66.179 names a check-in's job only in its row's ``notifyId``. Unread, the turn's
first ask waits for an answer nobody gives, and the job's end lands in that stuck turn.
Helpers and frame shapes are ``test_kas_background_jobs``'s.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from test_kas_background_jobs import (
    _END,
    JOB,
    SID,
    _card,
    _collect,
    _feed,
    _info,
    _job_update,
    _notification,
    _session,
    _slot,
    _State,
    _stop,
    _update,
    _wake_chunk,
)

from kiro_crew.acp import kas_background_jobs as jobs
from kiro_crew.acp.session_handle_agent_turns import KasJobsFrameQueue
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    METHOD_REQUEST_PERMISSION,
    METHOD_SESSION_UPDATE,
)
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard import background_tasks as dash_bt
from kiro_crew.testing.wait import async_wait_until, await_until


@pytest.fixture
def _fresh_store():
    """The store this test starts with: the suite-wide reset gave every test a cold one."""
    return bt.STORE


def _check_in(n: int = 1) -> dict:
    """A check-in on a silent running job, as KAS 0.66.179 sent it live: no ``jobId``."""
    note_id = f"notify-job-{JOB}-check-in-{n}"
    return _update(
        {
            "sessionUpdate": "user_message_chunk",
            "content": {"type": "text", "text": "[JOB NOTIFICATION] ... still running ..."},
            "_meta": {
                "kiro": {
                    "notification": {
                        "kind": "system-notification",
                        "status": "info",
                        "notifyId": note_id,
                    },
                    "messageId": note_id,
                    "source": "steer",
                }
            },
        }
    )


def _permission(request_id: int, call: str) -> dict:
    return {
        "id": request_id,
        "method": METHOD_REQUEST_PERMISSION,
        "params": {
            "sessionId": SID,
            "toolCall": {"toolCallId": call, "title": "tail -c 1500 /tmp/gate.log"},
            "options": [
                {"optionId": "accept", "kind": "allow_once", "name": "Allow"},
                {"optionId": "reject", "kind": "reject_once", "name": "Deny"},
            ],
        },
    }


@pytest.mark.asyncio
async def test_a_check_in_turn_is_read_so_its_ask_reaches_the_chat(_fresh_store):
    # KAS checks in on a silent job and starts a turn. Its row names the job only in
    # ``notifyId``. Unread, that turn's first ask waits for an answer nobody gives, and
    # the job's end lands in the stuck turn.
    rt, reader, proc, handle, task = await _session(KasJobsFrameQueue())
    calls: list[str] = []
    try:
        handle.watch_agent_turns(lambda: calls.append("turn"))
        _feed(reader, _job_update("running"))
        _feed(reader, _card())
        _feed(reader, _check_in())
        _feed(reader, _info("turn_start", turnStart=True))
        # KAS names a check-in's turn ``job-end-wake`` too.
        _feed(reader, _wake_chunk("checking the log"))
        _feed(reader, _permission(9, "tc-tail"))
        # Its end too, so a stream that skipped the ask ends instead of waiting on.
        _feed(reader, _info("turn_end", stopReason="end_turn"))
        await async_wait_until(lambda: calls == ["turn"], describe=lambda: "check-in callback")
        stream = handle.stream_unsolicited()
        seen: list[Any] = []
        async for event in stream:
            seen.append(event)
            if event.kind == EVENT_PERMISSION_REQUEST:
                break
        await stream.aclose()
    finally:
        await _stop(task)
    assert seen[-1].kind == EVENT_PERMISSION_REQUEST
    assert [e.text for e in seen if e.kind == EVENT_TEXT_CHUNK] == ["checking the log"]
    _fresh_store.take_wake(SID)
    # A check-in on the job, not its end: the job still runs.
    assert _fresh_store.wake_origin(SID) == {"reason": "check_in", "task_id": None}
    assert _fresh_store.tasks(SID)[0].status == bt.STATUS_RUNNING


@pytest.mark.asyncio
async def test_after_a_check_in_turn_the_jobs_end_opens_its_own_turn(_fresh_store):
    rt, reader, proc, handle, task = await _session(KasJobsFrameQueue())
    calls: list[str] = []
    try:
        handle.watch_agent_turns(lambda: calls.append("turn"))
        _feed(reader, _job_update("running"))
        _feed(reader, _check_in())
        _feed(reader, _info("turn_start", turnStart=True))
        _feed(reader, _wake_chunk("still running, I wait"))
        _feed(reader, _info("turn_end", stopReason="end_turn"))
        await async_wait_until(lambda: calls == ["turn"], describe=lambda: "check-in callback")
        first = await await_until(
            asyncio.ensure_future(_collect(handle.stream_unsolicited())), what="the check-in"
        )
        _fresh_store.take_wake(SID)
        assert _fresh_store.wake_origin(SID) == {"reason": "check_in", "task_id": None}
        _feed(reader, _card(_END))
        _feed(reader, _job_update("completed", endedAt="2026-12-16T08:33:24.697Z"))
        _feed(reader, _notification())
        _feed(reader, _info("turn_start", turnStart=True))
        _feed(reader, _wake_chunk("finished: BG_DONE"))
        _feed(reader, _info("turn_end", stopReason="end_turn"))
        await async_wait_until(lambda: calls == ["turn", "turn"], describe=lambda: "end wake")
        second = await await_until(
            asyncio.ensure_future(_collect(handle.stream_unsolicited())), what="the end wake"
        )
    finally:
        await _stop(task)
    assert first[-1].kind == EVENT_COMPLETE
    assert [e.text for e in second if e.kind == EVENT_TEXT_CHUNK] == ["finished: BG_DONE"]
    _fresh_store.take_wake(SID)
    assert _fresh_store.wake_origin(SID) == {"reason": "job_end", "task_id": JOB}


@pytest.mark.parametrize(
    "notify_id",
    [
        "notify-job-toolu_1",  # a job end's id: it names its job in ``jobId``
        "notify-other-toolu_1-check-in-1",
        "notify-job-toolu_1-check-in-",
        "notify-job--check-in-1",
        None,
    ],
)
def test_only_a_check_in_id_arms_a_wake_without_a_job_id(_fresh_store, notify_id):
    note = {"kind": "system-notification", "status": "info", "notifyId": notify_id}
    update = {"sessionUpdate": "user_message_chunk", "_meta": {"kiro": {"notification": note}}}
    msg = SimpleNamespace(method=METHOD_SESSION_UPDATE, id=None, params={"update": update})
    assert jobs.observe_frame(SID, msg) is False
    assert not _fresh_store.note_wake_start(SID)


def test_a_check_in_turn_says_so_before_its_first_row(monkeypatch, _fresh_store):
    # Without the reason the live view reads a turn that names no job as a job's end
    # ("Background task finished") while the job runs.
    from kiro_crew.dashboard import chat_runner

    slot = _slot()
    state = _State(slot)
    monkeypatch.setattr(bt, "provider_session", lambda _p: ("sid-1", bt.BACKEND_KAS))
    monkeypatch.setattr(bt, "provider_jobs_on", lambda _p: True)
    monkeypatch.setattr(dash_bt, "wake_allowed", lambda _s, _k: True)
    _fresh_store.upsert("sid-1", bt.BACKEND_KAS, "job-a", status=bt.STATUS_RUNNING)
    _fresh_store.note_wake_notification("sid-1", "job-a", check_in=True)
    _fresh_store.bind("sid-1", "dashboard:chat-1", lambda _sid, _task: None)
    assert _fresh_store.note_wake_start("sid-1", object()) is True
    # The reader loop may see its first chunk, named ``job-end-wake`` by KAS, before
    # the chat takes the wake.
    _fresh_store.note_wake_reason("sid-1", "job_end")
    turn = SimpleNamespace(_kas_wake=False, _agent_cancel_owed=False)
    chat_runner._note_kas_wake(state, slot, turn, object())
    assert state.frames == [
        (dash_bt.WS_WAKE_TURN, {"slot": "chat-1", "task_id": None, "reason": "check_in"})
    ]
    assert _fresh_store.wake_origin("sid-1") == {"reason": "check_in", "task_id": None}
    # A run's settle reads no job's end from it.
    assert _fresh_store.wake_task_id("sid-1") is None


def test_a_check_in_names_its_origin_before_any_chunk(_fresh_store):
    # A check-in turn that fails before its first chunk still saves why it began.
    _fresh_store.note_wake_notification(SID, JOB, check_in=True)
    assert _fresh_store.note_wake_start(SID, object()) is True
    _fresh_store.take_wake(SID)
    assert _fresh_store.wake_origin(SID) == {"reason": "check_in", "task_id": None}


def test_a_check_in_row_holds_no_notice_so_it_ends_no_wait(monkeypatch, _fresh_store):
    # Only a job's end row is held for a running turn (``held_job_notices``), which
    # ends a ``wait`` on that job; a check-in on a job still running must not.
    held: list[Any] = []
    monkeypatch.setattr(jobs.held_job_notices, "note_held", lambda *a: held.append(a))
    row = _check_in()
    row["params"]["update"]["_meta"]["kiro"]["notification"]["bufferOnly"] = True
    msg = SimpleNamespace(method=METHOD_SESSION_UPDATE, id=None, params=row["params"])
    assert jobs.observe_frame(SID, msg) is True
    assert held == []
    assert _fresh_store.note_wake_start(SID, object()) is True
