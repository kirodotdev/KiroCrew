"""A control-plane answer that lands in the loop step its deadline fires.

``_send_and_await`` waits on the answer future with ``asyncio.wait_for``. On
Python 3.12 that wait is a ``timeouts.timeout`` around ``await future``: when the
reader loop resolves the future and the deadline's timer runs in the same loop
step, the timer's ``task.cancel()`` still cancels the waiting task, so an answer
already delivered would read as a timeout. For ``session/new`` the timeout arm
then handed the start collector a future nothing could resolve, and the session
the host created stayed in the shared process with no owner.

Driven through the real reader loop over a real ``StreamReader``. The loop's
clock keeps running but only a jump the test makes brings a deadline due, so loop
steps, not wall time, set the order:

* ``reader_first``: the answer is read, then the deadline fires, in one step;
* ``timer_first``: the deadline fires, and the answer is read in the next step,
  before the timed-out wait resumes;
* ``after``: the timed-out wait has already raised when the answer is read;
* ``None``: no answer at all.
"""

import asyncio

import pytest
from acp_runtime_helpers import _fast_no_report_ceiling  # noqa: F401
from acp_runtime_helpers import _pinned_kiro_cli_version  # noqa: F401
from acp_runtime_helpers import _drain, _feed, _make_runtime, _start_reader, _stop_reader

from kiro_crew.acp.runtime import SessionStartGate, StartCollector
from kiro_crew.acp.session_handle import AcpRequestTimeout, AcpRuntimeError
from kiro_crew.acp.types import (
    METHOD_KAS_SESSION_DELETE,
    METHOD_SESSION_LOAD,
    METHOD_SESSION_NEW,
    METHOD_SET_MODE,
)
from kiro_crew.testing.wait import await_until

_BUDGET = 90.0
_PARAMS = {
    METHOD_SESSION_NEW: {"cwd": "/work/project", "mcpServers": []},
    METHOD_SESSION_LOAD: {"sessionId": "sA", "cwd": "/work/project", "mcpServers": []},
    METHOD_SET_MODE: {"sessionId": "sA", "modeId": "a"},
    METHOD_KAS_SESSION_DELETE: {"sessionId": "sA"},
}
_NEW_RESULT = {"result": {"sessionId": "s-late"}}


def _unmatched(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == "kiro_crew.acp.runtime" and r.getMessage().startswith("Unmatched response")
    ]


def _moved_clock(monkeypatch) -> list[float]:
    """Return the jump the test adds to the loop clock; the clock keeps running.

    Only the jump makes a deadline due, so loop steps still set the order, and a
    bounded wait after it (``_drain``) can still time out by name.
    """
    loop = asyncio.get_running_loop()
    real_time = loop.time
    clock = [0.0]
    monkeypatch.setattr(loop, "time", lambda: real_time() + clock[0])
    return clock


async def _sent(rt, method):
    """Start the request; return its task and id once it is registered and waiting."""
    call = asyncio.ensure_future(
        rt._send_and_await(
            method,
            _PARAMS[method],
            timeout=_BUDGET,  # flake-ok: the code's own deadline, on the moved loop clock
        )
    )
    # Loop turns, not a timed poll: no deadline is due until the test jumps the clock.
    for _ in range(50):
        if rt._pending_requests or call.done():
            break
        await asyncio.sleep(0)
    assert rt._pending_requests and not call.done(), f"the request was never registered: {call!r}"
    # Let the wait suspend with its deadline armed.
    for _ in range(5):
        await asyncio.sleep(0)
    return call, next(iter(rt._pending_requests))


async def _at_the_deadline(monkeypatch, method, frame_body, order):
    """Send *method*; answer it with *frame_body* in *order* relative to its deadline.

    Returns ``(outcome, rt, req_id)``: *outcome* is the result dict or the exception
    ``_send_and_await`` raised. Every fed frame has been read on return.
    """
    rt, reader, _proc = _make_runtime()
    reading = await _start_reader(rt)
    try:
        clock = _moved_clock(monkeypatch)
        call, req_id = await _sent(rt, method)
        frame = {"jsonrpc": "2.0", "id": req_id, **frame_body}
        loop = asyncio.get_running_loop()
        if order == "reader_first":
            _feed(reader, frame)  # the reader's wakeup is queued ahead of the due timer
        elif order == "timer_first":
            loop.call_soon(_feed, reader, frame)  # read one step after the timer ran
        clock[0] += _BUDGET + 1.0
        try:
            outcome = await call
        except Exception as exc:  # noqa: BLE001 - the outcome under test
            outcome = exc
        if order == "after":
            _feed(reader, frame)
        if order is not None:
            await _drain(reader)
        return outcome, rt, req_id
    finally:
        await _stop_reader(reading)


@pytest.mark.asyncio
@pytest.mark.parametrize("order", ["reader_first", "timer_first"])
async def test_session_new_answered_at_its_deadline_is_returned(monkeypatch, caplog, order):
    caplog.set_level("DEBUG", logger="kiro_crew.acp.runtime")
    outcome, rt, req_id = await _at_the_deadline(
        monkeypatch, METHOD_SESSION_NEW, _NEW_RESULT, order
    )
    assert outcome == {"sessionId": "s-late"}, f"answered session/new reported as {outcome!r}"
    assert req_id not in rt._pending_requests
    assert _unmatched(caplog) == []


@pytest.mark.asyncio
async def test_session_new_answered_after_its_deadline_reaches_the_collector(monkeypatch, caplog):
    """The wait gave up first: the future it hands on is the one the reader resolves,
    so the start collector owns the late session and tears it down."""
    caplog.set_level("DEBUG", logger="kiro_crew.acp.runtime")
    rt, reader, _proc = _make_runtime()
    torn: list[str] = []

    async def _terminate(session_id: str) -> None:
        torn.append(session_id)

    monkeypatch.setattr(rt, "terminate_session", _terminate)
    reading = await _start_reader(rt)
    try:
        clock = _moved_clock(monkeypatch)
        call, req_id = await _sent(rt, METHOD_SESSION_NEW)
        clock[0] += _BUDGET + 1.0
        with pytest.raises(AcpRequestTimeout) as raised:
            await call
        adopted = raised.value.adopted_future
        assert rt._pending_requests.get(req_id) is adopted
        assert req_id in rt._pending_requests.adopted

        gate = SessionStartGate(2)
        permit = await await_until(asyncio.ensure_future(gate.acquire()))
        assert permit.hold_for_collector() is True
        collector = StartCollector(
            rt,
            req_id,
            adopted,
            permit=permit,
            timeout=_BUDGET,  # flake-ok: the collector's own deadline, on the moved loop clock
        )
        rt._start_collectors[req_id] = collector
        collector.start()
        _feed(reader, {"jsonrpc": "2.0", "id": req_id, **_NEW_RESULT})
        await await_until(collector.settled, what="the collector settled on the late answer")
        await await_until(collector._task, what="the collector's task ended")
    finally:
        await _stop_reader(reading)

    assert (collector.outcome, collector.session_id, torn) == ("torn_down", "s-late", ["s-late"])
    assert _unmatched(caplog) == []


@pytest.mark.asyncio
async def test_session_new_error_answer_at_its_deadline_is_the_error(monkeypatch):
    """A refusal answered as the deadline fires is the refusal, not a stall."""
    error = {"error": {"code": -32000, "message": "refused"}}
    outcome, rt, req_id = await _at_the_deadline(
        monkeypatch, METHOD_SESSION_NEW, error, "reader_first"
    )
    assert isinstance(outcome, AcpRuntimeError) and not isinstance(outcome, AcpRequestTimeout)
    assert "refused" in str(outcome)
    assert req_id not in rt._pending_requests


@pytest.mark.asyncio
@pytest.mark.parametrize("method", [METHOD_SET_MODE, METHOD_SESSION_LOAD])
async def test_a_control_answer_read_as_its_deadline_fires_is_returned(monkeypatch, method):
    outcome, rt, req_id = await _at_the_deadline(
        monkeypatch, method, {"result": {}}, "reader_first"
    )
    assert outcome == {}, f"answered {method} reported as {outcome!r}"
    assert req_id not in rt._pending_requests


@pytest.mark.asyncio
@pytest.mark.parametrize("order", ["timer_first", None])
@pytest.mark.parametrize("method", [METHOD_SET_MODE, METHOD_SESSION_LOAD])
async def test_a_control_request_past_its_deadline_is_dropped(monkeypatch, caplog, method, order):
    """No late listening is added: past the deadline the request is popped, and an
    answer read after the timer cancelled it is the reader's unmatched response."""
    caplog.set_level("DEBUG", logger="kiro_crew.acp.runtime")
    outcome, rt, req_id = await _at_the_deadline(monkeypatch, method, {"result": {}}, order)
    assert isinstance(outcome, AcpRequestTimeout)
    assert getattr(outcome, "adopted_future", None) is None
    assert getattr(outcome, "late_answer", None) is None
    assert req_id not in rt._pending_requests
    expected = [f"Unmatched response id={req_id}"] if order == "timer_first" else []
    assert _unmatched(caplog) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("order", ["reader_first", "timer_first"])
async def test_a_kas_delete_answered_at_its_deadline_is_returned(monkeypatch, order):
    outcome, rt, req_id = await _at_the_deadline(
        monkeypatch, METHOD_KAS_SESSION_DELETE, {"result": {"ok": True}}, order
    )
    assert outcome == {"ok": True}
    assert req_id not in rt._pending_requests


@pytest.mark.asyncio
async def test_a_kas_delete_answered_after_its_deadline_still_reaches_its_late_answer(
    monkeypatch,
):
    outcome, rt, req_id = await _at_the_deadline(
        monkeypatch, METHOD_KAS_SESSION_DELETE, {"result": {"ok": True}}, "after"
    )
    assert isinstance(outcome, AcpRequestTimeout)
    late = outcome.late_answer
    assert late.done() and late.result() == {"ok": True}
    assert req_id not in rt._pending_requests


@pytest.mark.asyncio
@pytest.mark.parametrize("method", [METHOD_SET_MODE, METHOD_SESSION_NEW])
async def test_a_caller_that_leaves_cancels_its_request(method):
    """A stopped caller's request is not read, as before: its future is cancelled."""
    rt, _reader, _proc = _make_runtime()
    reading = await _start_reader(rt)
    try:
        call, req_id = await _sent(rt, method)
        future = rt._pending_requests[req_id]
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
        assert future.cancelled()
    finally:
        await _stop_reader(reading)
