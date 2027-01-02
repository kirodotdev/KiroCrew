"""A request queued unread when a turn ends on a ``requests_only`` queue is handed off.

A KAS session's queue is ``requests_only`` with the runtime fabric on and background
jobs off. A request queued while a turn runs opens nothing (the turn is trusted to read
it); a turn that ends without reading it must not leave it with nothing pending. Every
turn end sets ``_turn_done``, which re-shows the queue to the request hand-off
(``fabric_session_handle_reshow``). A request a cancelled turn left stays out of it.
"""

from __future__ import annotations

import asyncio
import gc
import weakref
from unittest.mock import AsyncMock

import pytest
from test_kas_step_request_between_turns import (
    PARENT,
    _kas_parent,
    _outcomes,
    _read_and_decide,
    _start_engine_turn,
    _step_request,
    _step_tool_call,
)

from kiro_crew.acp.elicitation import ELICITATION_METHODS
from kiro_crew.acp.fabric_session_handle_reshow import install_reshow
from kiro_crew.acp.runtime import AcpSessionHandle
from kiro_crew.acp.session_handle_agent_turns import AgentTurnQueue, KasJobsFrameQueue
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST, JsonRpcMessage
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, finished

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


async def _settle() -> None:
    """Let the show scheduled by a set run, and the hand-off callback it schedules."""
    for _ in range(3):
        await asyncio.sleep(0)


def _end_turn_over(handle, *frames) -> None:
    """A turn that ends having read none of *frames*, which landed while it ran."""
    install_reshow(handle)  # what ``_run_turn`` does as each turn starts
    handle._turn_done.clear()
    for frame in frames:
        handle._queue.put_nowait(frame)
    handle._turn_done.set()


@pytest.mark.asyncio
async def test_a_request_queued_in_the_step_of_a_prompt_terminal_is_handed_off():
    rt, _reader, proc, queue, handle, calls = _kas_parent(watched=True)

    started: list[JsonRpcMessage] = []

    async def answered(*_args, **_kwargs) -> int:
        queue.put_nowait(JsonRpcMessage(id=9, result={"stopReason": "end_turn"}))
        started.append(_start_engine_turn(queue, 71))
        return 9

    rt.send_request = AsyncMock(side_effect=answered)
    async for _event in handle.prompt("work", timeout=FALLBACK_TIMEOUT_SECS):
        pass
    await _settle()
    assert calls == ["turn"] and handle._agent_turn_start is started[0]
    events = handle.stream_unsolicited(timeout=FALLBACK_TIMEOUT_SECS)
    assert await _read_and_decide(rt, handle, events, "yolo") == [71]
    assert (71, "allow_once") in _outcomes(proc)


@pytest.mark.asyncio
@pytest.mark.parametrize("stale_kind", ["permission", "elicitation"])
async def test_a_request_queued_while_a_turn_start_fails_in_the_drain_is_handed_off(stale_kind):
    """The pre-turn drain is cancelled on a stale frame: it puts the frame back and the
    turn never starts (``session_handle_turn``: permission, then elicitation)."""
    rt, _reader, _proc, queue, handle, calls = _kas_parent(watched=True)
    stale = (
        _step_request(61)
        if stale_kind == "permission"
        else JsonRpcMessage(id=61, method=sorted(ELICITATION_METHODS)[0], params={})
    )
    callback, handle._on_agent_turn = handle._on_agent_turn, None
    _end_turn_over(handle, stale)  # no hand-off yet: nothing is watching
    handle._on_agent_turn = callback
    assert calls == [] and not handle.agent_turn_pending()

    async def cancelled(*_args, **_kwargs):
        queue.put_nowait(_step_request(62))  # lands while this turn starts
        raise asyncio.CancelledError

    handle.reject_tool = cancelled  # type: ignore[method-assign]
    rt.send_response = cancelled  # type: ignore[method-assign]
    with pytest.raises(asyncio.CancelledError):
        async for _event in handle.prompt("work", timeout=FALLBACK_TIMEOUT_SECS):
            pass
    await _settle()
    assert calls == ["turn"] and handle.agent_turn_pending()
    assert sorted(m.id for m in queue._queue) == [61, 62]  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_two_requests_queued_unread_are_one_hand_off_and_both_stay_queued():
    _rt, _reader, _proc, queue, handle, calls = _kas_parent(watched=True)
    _end_turn_over(handle, _step_request(71), _step_request(72))
    await _settle()
    assert calls == ["turn"] and handle._agent_turn_start.id == 71
    assert [m.id for m in queue._queue] == [71, 72]  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_a_request_behind_tool_call_frames_starts_the_turn_at_the_first_call():
    _rt, _reader, _proc, _queue, handle, calls = _kas_parent(watched=True)
    call = JsonRpcMessage.from_dict(_step_tool_call())
    _end_turn_over(handle, call, _step_request(71))
    await _settle()
    assert calls == ["turn"] and handle._agent_turn_start is call


@pytest.mark.asyncio
async def test_a_turn_end_with_no_request_queued_hands_off_nothing():
    _rt, _reader, _proc, _queue, handle, calls = _kas_parent(watched=True)
    _end_turn_over(handle, JsonRpcMessage.from_dict(_step_tool_call()))
    _end_turn_over(handle)
    await _settle()
    assert calls == [] and not handle.agent_turn_pending()


@pytest.mark.asyncio
async def test_the_death_sentinel_alone_hands_off_nothing():
    _rt, _reader, _proc, _queue, handle, calls = _kas_parent(watched=True)
    _end_turn_over(handle, _step_request(71))  # installs the seam; hands 71 off
    await _settle()
    handle._agent_turn_start = None
    calls.clear()
    handle._queue._queue.clear()  # type: ignore[attr-defined]
    _end_turn_over(handle, None)
    await _settle()
    assert calls == []


@pytest.mark.asyncio
async def test_a_second_turn_end_while_a_turn_is_pending_adds_no_hand_off():
    _rt, _reader, _proc, _queue, handle, calls = _kas_parent(watched=True)
    _end_turn_over(handle, _step_request(71))
    handle._turn_done.clear()
    handle._turn_done.set()
    await _settle()
    assert calls == ["turn"]


@pytest.mark.asyncio
async def test_no_hand_off_while_a_response_is_awaited_or_the_prompt_reader_left():
    _rt, _reader, _proc, _queue, handle, calls = _kas_parent(watched=True)
    handle._awaited_responses.add(5)
    _end_turn_over(handle, _step_request(71))
    handle._awaited_responses.clear()
    handle._abandoned_prompt_id = 4
    handle._turn_done.clear()
    handle._turn_done.set()
    await _settle()
    assert calls == [] and not handle.agent_turn_pending()


@pytest.mark.asyncio
async def test_a_watcher_that_stopped_gets_no_hand_off():
    _rt, _reader, _proc, _queue, handle, calls = _kas_parent(watched=True)
    install_reshow(handle)
    handle._turn_done.clear()
    handle._queue.put_nowait(_step_request(71))
    handle.watch_agent_turns(None)
    handle._turn_done.set()
    await _settle()
    assert calls == [] and not handle.agent_turn_pending()


def _tool_call(call_id: str = "t1") -> JsonRpcMessage:
    frame = _step_tool_call()
    frame["params"]["update"]["toolCallId"] = call_id
    return JsonRpcMessage.from_dict(frame)


def test_a_set_with_no_running_loop_never_raises_where_main_s_does_not():
    _rt, _reader, _proc, queue, handle, calls = _kas_parent(watched=True)
    install_reshow(handle)
    handle._turn_done.clear()
    queue._queue.append(_step_request(62))  # type: ignore[attr-defined]  # queued while a turn read
    handle._turn_done.set()
    assert handle._turn_done.is_set() and calls == []


@pytest.mark.asyncio
async def test_an_equal_earlier_frame_does_not_move_the_scan_to_a_left_request():
    _rt, _reader, _proc, queue, handle, calls = _kas_parent(watched=True)
    install_reshow(handle)
    handle._turn_done.clear()
    old_call, left, new_call = _tool_call(), _step_request(61), _tool_call()
    assert old_call == new_call and old_call is not new_call
    queue._queue.extend([old_call, left, new_call])  # type: ignore[attr-defined]
    queue.note_left([old_call, left])
    handle._turn_done.set()
    await _settle()
    assert calls == [] and not handle.agent_turn_pending()


@pytest.mark.asyncio
async def test_a_left_frame_before_a_new_request_starts_the_turn_at_the_new_one():
    _rt, _reader, _proc, queue, handle, calls = _kas_parent(watched=True)
    install_reshow(handle)
    handle._turn_done.clear()
    left_call, left, new = _tool_call("a"), _step_request(61), _step_request(62)
    queue._queue.extend([left_call, left, new])  # type: ignore[attr-defined]
    queue.note_left([left_call, left])
    handle._turn_done.set()
    await _settle()
    assert calls == ["turn"] and handle._agent_turn_start is new


@pytest.mark.asyncio
async def test_a_left_request_before_only_tool_calls_hands_off_nothing():
    _rt, _reader, _proc, queue, handle, calls = _kas_parent(watched=True)
    install_reshow(handle)
    handle._turn_done.clear()
    left, call = _step_request(61), _tool_call()
    queue._queue.extend([left, call])  # type: ignore[attr-defined]
    queue.note_left([left])
    handle._turn_done.set()
    await _settle()
    assert calls == [] and not handle.agent_turn_pending()


@pytest.mark.asyncio
async def test_a_none_sentinel_between_a_call_and_a_request_is_skipped_in_the_scan():
    _rt, _reader, _proc, _queue, handle, calls = _kas_parent(watched=True)
    call = _tool_call()
    _end_turn_over(handle, call, None, _step_request(71))
    await _settle()
    assert calls == ["turn"] and handle._agent_turn_start is call


@pytest.mark.parametrize("queue_class", [AgentTurnQueue, KasJobsFrameQueue])
def test_a_claude_or_a_jobs_queue_gets_no_wrapper(queue_class):
    rt, _reader, _proc, _queue, _handle, _calls = _kas_parent(watched=False)
    handle = AcpSessionHandle("other", queue_class(), rt)
    install_reshow(handle)
    assert "set" not in vars(handle._turn_done) and "_rearm_agent_turn" not in vars(handle)


@pytest.mark.asyncio
async def test_many_turns_leave_one_wrapper_layer():
    _rt, _reader, _proc, _queue, handle, _calls = _kas_parent(watched=True)
    install_reshow(handle)
    wrapped = handle._turn_done.set
    for _ in range(3):
        install_reshow(handle)
    assert handle._turn_done.set is wrapped and "_rearm_agent_turn" not in vars(handle)


@pytest.mark.asyncio
async def test_the_hand_off_waits_until_the_old_turn_has_unwound():
    """A request in the terminal's step: the set comes first, the consumer is slow to
    leave, and the next turn must not start under the old one's ``finally``."""
    rt, _reader, _proc, queue, handle, calls = _kas_parent(watched=True)

    started: list[JsonRpcMessage] = []

    async def answered(*_args, **_kwargs) -> int:
        queue.put_nowait(JsonRpcMessage(id=9, result={"stopReason": "end_turn"}))
        started.append(_start_engine_turn(queue, 71))
        return 9

    rt.send_request = AsyncMock(side_effect=answered)
    at_complete, leave = asyncio.Event(), asyncio.Event()

    async def consume() -> None:
        async for event in handle.prompt("work", timeout=FALLBACK_TIMEOUT_SECS):
            if event.kind == EVENT_COMPLETE:
                at_complete.set()
                await leave.wait()

    task = asyncio.ensure_future(consume())
    await finished(at_complete.wait(), "the terminal")
    await _settle()
    assert calls == [], "the next turn was started while the old one had not unwound"
    leave.set()
    await finished(task, "the old turn's end")
    await _settle()
    assert calls == ["turn"]
    seen = []
    async for event in handle.stream_unsolicited(timeout=FALLBACK_TIMEOUT_SECS):
        if event.kind == EVENT_PERMISSION_REQUEST:
            seen.append((handle._agent_turn_reading, handle._turn_done.is_set()))
            break
    assert seen == [(True, False)]


@pytest.mark.asyncio
async def test_a_request_queued_in_the_step_of_the_engine_s_turn_end_is_handed_off():
    """The engine's own ``turn_end`` for this session ends a request-opened turn before
    the quiet poll. A request queued in that same step is handed off to the next turn,
    so no request waits in the queue with no turn to read it."""
    from test_acp_observe_turn import _info

    from kiro_crew.acp.kas_wire import KIND_TURN_END, KIND_TURN_START

    _rt, _reader, _proc, queue, handle, calls = _kas_parent(watched=True)
    queue.put_nowait(_step_request(61))
    await _settle()
    assert calls == ["turn"]
    for frame in (_info(KIND_TURN_START), _info(KIND_TURN_END, stopReason="end_turn")):
        frame["params"]["sessionId"] = PARENT
        queue.put_nowait(JsonRpcMessage.from_dict(frame))
    queue.put_nowait(_step_request(62))
    kinds = []
    async for event in handle.stream_unsolicited(timeout=FALLBACK_TIMEOUT_SECS):
        kinds.append(event.kind)
    await _settle()
    assert kinds[-1] == EVENT_COMPLETE
    assert calls == ["turn", "turn"] and handle._agent_turn_start.id == 62


def test_a_rearm_with_no_running_loop_never_raises_where_main_s_does_not():
    rt, _reader, _proc, queue, handle, calls = _kas_parent(watched=True)

    async def prepare() -> None:
        install_reshow(handle)
        handle._turn_done.clear()
        rt._turn_active_sessions.add(PARENT)
        queue._queue.append(_step_request(62))  # type: ignore[attr-defined]
        handle._turn_done.set()  # the show runs with the turn active: it waits for the rearm
        await _settle()
        rt._turn_active_sessions.discard(PARENT)

    asyncio.run(prepare())
    handle._rearm_agent_turn()
    assert calls == []


@pytest.mark.asyncio
async def test_a_send_that_fails_with_a_request_queued_is_handed_off():
    """The set comes before the turn is marked inactive and nothing rearms after it, so
    only the show scheduled on the loop sees the session inactive."""
    rt, _reader, _proc, queue, handle, calls = _kas_parent(watched=True)

    async def failing(*_args, **_kwargs) -> int:
        queue.put_nowait(_step_request(62))
        raise RuntimeError("send failed")

    rt.send_request = AsyncMock(side_effect=failing)
    with pytest.raises(RuntimeError):
        async for _event in handle.prompt("work", timeout=FALLBACK_TIMEOUT_SECS):
            pass
    await _settle()
    assert calls == ["turn"] and handle._agent_turn_start.id == 62


@pytest.mark.asyncio
async def test_a_request_queued_behind_an_awaited_response_opens_a_turn_when_the_wait_ends():
    """No turn ran, so no turn end shows it: the end of the last wait does."""
    _rt, _reader, _proc, queue, handle, calls = _kas_parent(watched=True)
    wait = asyncio.create_task(handle._wait_for_response(5))
    await _settle()
    assert handle._awaited_responses == {5}
    # Both in one read: the request is queued before the waiter runs again.
    queue.put_nowait(JsonRpcMessage(id=5, result={}))
    queue.put_nowait(_step_request(71))
    await finished(wait, "the wait")
    await _settle()
    assert calls == ["turn"] and handle._agent_turn_start.id == 71


@pytest.mark.asyncio
async def test_what_a_cancelled_turn_left_is_not_held_once_it_leaves_the_queue():
    _rt, _reader, _proc, queue, _handle, _calls = _kas_parent(watched=True)
    left = _step_request(61)
    gone = weakref.ref(left)
    queue.note_left([left, None])  # None: the death sentinel a dead runtime queued
    queue.put_nowait(left)
    assert queue.oldest() is None
    del left
    queue.get_nowait()
    gc.collect()
    assert gone() is None
    fresh = _step_request(62)
    queue.put_nowait(fresh)
    assert queue.oldest() is fresh
