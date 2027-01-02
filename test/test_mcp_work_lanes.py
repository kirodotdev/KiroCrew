"""``kirocrew-work`` runs each call in its caller's lane, off the loop's one worker.

The pooled work server answers every session on the host. These tests pin that calls
from different sessions run side by side, that one session's calls still run one at a
time in the order they arrived, that a call which leaves early (cancelled, abandoned,
failed or forgotten) frees its lane, and that long ``accept_eval`` calls leave the
rest of the step pool to the quick writes. The last four drive the real stdio loop,
two of them through stdin EOF while a call runs.
"""

from __future__ import annotations

import gc
import logging
import threading
import time
from typing import Any

import pytest
from mcp_shared_helpers import (  # noqa: F401 -- autouse fixture
    _framing_undetected,
    _LoopHarness,
    _tools_call_with_caller,
)

from kiro_crew import mcp_shared, mcp_work, mcp_work_lanes
from kiro_crew.mcp_work_lanes import LONG_CALLS_MAX, LaneCall
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until


def _due(call: LaneCall) -> bool:
    # The clock is read first: a waiting call's ``due_at`` is later than any time
    # read before it, however long the thread is paused in between.
    now = time.monotonic()
    return call.due_at() <= now


def _text(value: str) -> Any:
    return lambda: value


# ── the lane rules ─────────────────────────────────────────────────────────


def test_calls_from_two_sessions_may_both_start() -> None:
    first = LaneCall("dashboard:a", "work_report", _text("a"))
    second = LaneCall("dashboard:b", "work_report", _text("b"))
    assert _due(first) and _due(second)


def test_one_sessions_calls_start_in_turn() -> None:
    first = LaneCall("dashboard:a", "work_ledger_record", _text("first"))
    second = LaneCall("dashboard:a", "work_ledger_record", _text("second"))
    assert _due(first) and not _due(second)
    # Not its turn: the step does nothing and the call stays parked.
    assert second.step() is None
    assert first.step() == "first"
    assert _due(second)
    assert second.step() == "second"
    assert mcp_work_lanes._lanes == {}


def test_a_call_that_raises_frees_its_lane() -> None:
    def _boom() -> str:
        raise RuntimeError("gateway down")

    first = LaneCall("dashboard:a", "work_report", _boom)
    second = LaneCall("dashboard:a", "work_report", _text("second"))
    with pytest.raises(RuntimeError):
        first.step()
    assert _due(second)


def test_a_cancelled_call_frees_the_calls_behind_it() -> None:
    first = LaneCall("dashboard:a", "work_report", _text("first"))
    second = LaneCall("dashboard:a", "work_report", _text("second"))
    first.cancel()
    assert _due(second)
    assert first.step() is None


def test_an_abandoned_call_that_never_ran_may_be_sent_again() -> None:
    first = LaneCall("dashboard:a", "work_report", _text("first"))
    second = LaneCall("dashboard:a", "work_report", _text("second"))
    assert first.abandon() is None
    assert _due(second)


def test_an_abandoned_call_that_ran_says_its_answer_was_lost() -> None:
    entered, release = threading.Event(), threading.Event()

    def _held() -> str:
        entered.set()
        release.wait(FALLBACK_TIMEOUT_SECS)
        return "done"

    call = LaneCall("dashboard:a", "work_ledger_record", _held)
    runner = threading.Thread(target=call.step, daemon=True)
    runner.start()
    try:
        assert entered.wait(FALLBACK_TIMEOUT_SECS)
        text = call.abandon()
        assert text is not None and text.startswith("Error:")
        assert "work_ledger_record" in text and "work_ledger_read" in text
    finally:
        release.set()
        runner.join(FALLBACK_TIMEOUT_SECS)


def test_a_call_nothing_refers_to_leaves_its_lane() -> None:
    LaneCall("dashboard:a", "work_report", _text("lost"))
    gc.collect()
    later = LaneCall("dashboard:a", "work_report", _text("later"))
    assert _due(later)


def test_long_calls_leave_the_rest_of_the_pool_to_quick_ones() -> None:
    entered = threading.Semaphore(0)
    release = threading.Event()

    def _held() -> str:
        entered.release()
        release.wait(FALLBACK_TIMEOUT_SECS)
        return "verdicts"

    running = [LaneCall(f"dashboard:c{i}", "accept_eval", _held) for i in range(LONG_CALLS_MAX)]
    threads = [threading.Thread(target=call.step, daemon=True) for call in running]
    for thread in threads:
        thread.start()
    try:
        for _ in running:
            assert entered.acquire(timeout=FALLBACK_TIMEOUT_SECS)
        one_more = LaneCall("dashboard:other", "accept_eval", _text("later"))
        quick = LaneCall("dashboard:other2", "work_ledger_record", _text("written"))
        assert not _due(one_more)
        assert one_more.step() is None
        assert _due(quick) and quick.step() == "written"
    finally:
        release.set()
        for thread in threads:
            thread.join(FALLBACK_TIMEOUT_SECS)
    assert _due(one_more) and one_more.step() == "later"


# ── through the real stdio loop ────────────────────────────────────────────


@pytest.fixture
def _work_handler(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """``mcp_work``'s handler replaced by one the test can hold, with no gateway."""
    state: dict[str, Any] = {"hold": None, "started": [], "finished": []}
    lock = threading.Lock()

    def _inner(name: str, args: dict[str, Any]) -> str:
        sk = mcp_work._resolve_session_key()
        with lock:
            state["started"].append(sk)
        hold = state["hold"]
        if hold is not None:
            hold(sk)
        with lock:
            state["finished"].append(sk)
        return f"read for {sk}"

    monkeypatch.setattr(mcp_work, "_call_tool_inner", _inner)
    return state


def _loop(monkeypatch: pytest.MonkeyPatch) -> _LoopHarness:
    return _LoopHarness(
        monkeypatch,
        mcp_work._call_tool_in_lane,
        loop_kwargs={"advertise_caller_identity": True},
        server_name="kirocrew-work",
    )


def test_two_sessions_calls_run_at_the_same_time_in_the_loop(
    monkeypatch: pytest.MonkeyPatch, _work_handler: dict[str, Any]
) -> None:
    """Each call waits for the other to start, so they finish only if both ran at once."""
    both = threading.Barrier(2, timeout=FALLBACK_TIMEOUT_SECS)
    _work_handler["hold"] = lambda _sk: both.wait()
    harness = _loop(monkeypatch)
    try:
        harness.send(_tools_call_with_caller(1, "work_ledger_read", "dashboard:a"))
        harness.send(_tools_call_with_caller(2, "work_ledger_read", "dashboard:b"))
        assert harness.wait_for(lambda: len(harness.responses) == 2)
    finally:
        harness.close()
    texts = {rid: result["content"][0]["text"] for rid, result, _error in harness.responses}
    assert texts == {1: "read for dashboard:a", 2: "read for dashboard:b"}


def _replied(harness: _LoopHarness) -> list[Any]:
    return [rid for rid, _r, _e in harness.responses]


def test_one_sessions_calls_run_in_order_in_the_loop(
    monkeypatch: pytest.MonkeyPatch, _work_handler: dict[str, Any]
) -> None:
    """The second call starts only after the first has finished.

    Whichever of the session's calls runs first holds the first gate and the other
    holds the second, which opens only once call 1's answer is in. So the replies
    come as 3, 1, 2 only when the calls ran in the order they arrived.
    """
    first_entered = threading.Event()
    gates = [threading.Event(), threading.Event()]
    a_calls = iter(gates)

    def _hold_session_a(sk: str) -> None:
        if sk != "dashboard:a":
            return
        gate = next(a_calls)
        if gate is gates[0]:
            first_entered.set()
        gate.wait(FALLBACK_TIMEOUT_SECS)

    _work_handler["hold"] = _hold_session_a
    harness = _loop(monkeypatch)
    try:
        harness.send(_tools_call_with_caller(1, "work_ledger_read", "dashboard:a"))
        harness.send(_tools_call_with_caller(2, "work_ledger_read", "dashboard:a"))
        assert first_entered.wait(FALLBACK_TIMEOUT_SECS)
        # A third session is not held behind the first one's call.
        harness.send(_tools_call_with_caller(3, "work_ledger_read", "dashboard:c"))
        assert harness.wait_for(lambda: _replied(harness) == [3])
        assert _work_handler["started"] == ["dashboard:a", "dashboard:c"]
        gates[0].set()
        assert harness.wait_for(lambda: _replied(harness) == [3, 1])
        gates[1].set()
        assert harness.wait_for(lambda: len(harness.responses) == 3)
    finally:
        for gate in gates:
            gate.set()
        harness.close()
    assert _replied(harness) == [3, 1, 2]
    assert _work_handler["finished"] == ["dashboard:c", "dashboard:a", "dashboard:a"]


def _read_spy(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Every frame the loop reads from stdin, ``None`` for EOF, in order."""
    reads: list[Any] = []
    real = mcp_shared._read_message

    def _spy(stdin: Any) -> Any:
        value = real(stdin)
        reads.append(value)
        return value

    monkeypatch.setattr(mcp_shared, "_read_message", _spy)
    return reads


def test_a_call_that_ends_inside_the_eof_wait_is_answered_and_audited(
    monkeypatch: pytest.MonkeyPatch, _work_handler: dict[str, Any]
) -> None:
    """The call ends only once stdin's EOF is read, so its answer and its audit row come
    from the loop's EOF wait. On Windows the stdin pump reads ahead, so the call may be
    answered first; the same assertions hold."""
    reads = _read_spy(monkeypatch)
    entered = threading.Event()

    def _until_eof(_sk: str) -> None:
        entered.set()
        wait_until(lambda: None in reads)

    _work_handler["hold"] = _until_eof
    harness = _loop(monkeypatch)
    try:
        harness.send(_tools_call_with_caller(1, "work_ledger_read", "dashboard:a"))
        assert entered.wait(FALLBACK_TIMEOUT_SECS)
    finally:
        harness.close()
    assert not harness._thread.is_alive(), "the loop did not exit at EOF"
    assert _replied(harness) == [1]
    rows = [
        (c.kwargs["tool_name"], c.kwargs["outcome"])
        for c in harness.sel_mock.log_tool_invocation.call_args_list
    ]
    assert rows == [("work_ledger_read", "completed")]


def test_a_call_still_running_after_the_eof_wait_is_logged_as_abandoned(
    monkeypatch: pytest.MonkeyPatch,
    _work_handler: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="kiro_crew.mcp_shared")
    monkeypatch.setattr(mcp_shared, "_EOF_JOIN_SECS", 0)
    entered, release = threading.Event(), threading.Event()

    def _held(_sk: str) -> None:
        entered.set()
        release.wait(FALLBACK_TIMEOUT_SECS)

    _work_handler["hold"] = _held
    harness = _loop(monkeypatch)
    try:
        harness.send(_tools_call_with_caller(1, "work_ledger_read", "dashboard:a"))
        assert entered.wait(FALLBACK_TIMEOUT_SECS)
    finally:
        harness.close()
        release.set()
    assert not harness._thread.is_alive(), "the loop did not exit at EOF"
    assert harness.responses == []
    [line] = [
        r.getMessage()
        for r in caplog.records
        if r.getMessage().startswith("stdio EOF: tool call abandoned")
    ]
    assert line.startswith("stdio EOF: tool call abandoned; tool=work_ledger_read age_s=")
    assert line.endswith(" join_s=0.0")
