"""A sub-agent run's completion tail leaves an ending another path owns.

A Stop, a parent end, or an error a failed child (``on_child_failure=fail_parent``) or
an expired wait stamps owns the run's ending before the stop's cancel lands, so the run
can still be reading its stream. When that stream completes or ends first, the tail
keeps the owner's error and outcome and adds no note of a failure of its own
(``limit_bail.ending_owned``). One test per place the run loop goes on after the ending
became owned: a prompt opened with it, a withheld completion surfaced when re-admission
fails, the output kept after a generation failure, and the stream read on after a
terminal tool result.

Drives the real ``spawn`` -> ``_run`` -> ``_run_inner`` path and the real ``cancel``,
``_force_reap`` and wait expiry. The ACP session provider is faked, stop-recovery
re-admission (``_yield_for_stop_recovery``) is replaced where a test stamps its owner
there, and a scheduled cancel or a Stop's reap is held until the run has ended, the
order the race produces.
"""

from __future__ import annotations

import asyncio
import logging
from unittest.mock import MagicMock, patch

import pytest
from subagent_stop_reason_helpers import _complete, _manager, _mock_sessions, _text

from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.acp.types import STOP_REASON_CANCELLED, STOP_REASON_STALE_RECOVER
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TOOL_CALL, EVENT_TOOL_RESULT, LLMEvent
from kiro_crew.subagent_ending import SubagentEnding
from kiro_crew.testing.wait import async_wait_until, await_until

pytestmark = pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")

#: What ``admission/waits.py`` stamps on a parent whose child failed, before the
#: cancel it schedules lands.
_FAIL_PARENT = "child c1 failed (on_child_failure=fail_parent)"


async def _wait_until(predicate, what: str) -> None:
    await async_wait_until(predicate, describe=lambda: f"waiting for {what}")


def _run_manager(factory):
    sessions = _mock_sessions(factory)
    provider = sessions._provider
    provider.settings_withheld_reason = MagicMock(return_value="")
    provider.mcp_session_report = MagicMock(return_value=McpSessionReport())
    provider.context_window_tokens = MagicMock(return_value=0)
    provider.context_used_tokens = MagicMock(return_value=0)
    mgr = _manager(sessions)
    delivered: list[tuple[str, str, object, str]] = []

    async def _on_done(done_info):
        delivered.append((done_info.outcome, done_info.error, done_info.ending, done_info.result))

    mgr._on_done = _on_done
    return mgr, sessions, delivered


def _hold_cancels(mgr) -> tuple[asyncio.Event, list[asyncio.Task]]:
    """Hold every cancel the admission layer schedules until the gate opens."""
    gate = asyncio.Event()
    real_cancel = mgr.cancel
    held: list[asyncio.Task] = []

    async def _held_cancel(agent_id: str) -> bool:
        task = asyncio.current_task()
        assert task is not None
        held.append(task)
        await gate.wait()
        return await real_cancel(agent_id)

    mgr.cancel = _held_cancel
    return gate, held


async def _finish(mgr, run: asyncio.Task, delivered, held=()) -> None:
    await await_until(asyncio.gather(run, return_exceptions=True), what="the run finishing")
    await _wait_until(
        lambda: all(t.done() or t in held for t in mgr._report_tasks) and delivered,
        "the terminal report",
    )


@pytest.mark.asyncio
async def test_a_prompt_opened_after_a_failed_child_keeps_the_parents_error():
    """Site 1: the next prompt opens with the error already stamped."""
    calls = [0]

    def factory(msg: str, *a, **kw):
        calls[0] += 1
        first = calls[0] == 1

        async def _gen():
            if first:
                yield _text("half of the work ")
                yield _complete(STOP_REASON_STALE_RECOVER)
                return
            yield _text("more ")
            yield _complete(STOP_REASON_CANCELLED)

        return _gen()

    mgr, _sessions, delivered = _run_manager(factory)
    gate, held = _hold_cancels(mgr)
    readmits: list[str] = []

    async def _readmit(info, _event):
        # The child fails while this run waits for re-admission: the parent's
        # error is stamped and its cancel scheduled, not yet landed, and the
        # next prompt opens.
        info.error = info.error or _FAIL_PARENT
        mgr._admission._schedule_cancel(info.id)
        readmits.append(info.id)
        return "continue"

    mgr._yield_for_stop_recovery = _readmit
    try:
        with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
            info = mgr.spawn("do work")
            assert info is not None
            await _finish(mgr, mgr._tasks[info.id], delivered, held)
            gate.set()
            await await_until(asyncio.gather(*held), what="the scheduled cancel")
    finally:
        gate.set()

    # The site was reached: one re-admission, and a second prompt opened after it.
    assert readmits == [info.id] and len(held) == 1
    assert calls[0] == 2, calls
    assert len(delivered) == 1, delivered
    outcome, error, ending, _result = delivered[0]
    assert error == _FAIL_PARENT, error
    assert ending is SubagentEnding.FAILED, ending
    assert outcome == "failed"


@pytest.mark.asyncio
async def test_a_withheld_completion_surfaced_after_an_expired_wait_keeps_its_error():
    """Site 2: re-admission returns None and the withheld completion surfaces."""
    calls = [0]

    def factory(msg: str, *a, **kw):
        calls[0] += 1

        async def _gen():
            yield _text("half of the work ")
            yield _complete(STOP_REASON_STALE_RECOVER)

        return _gen()

    mgr, _sessions, delivered = _run_manager(factory)
    gate, held = _hold_cancels(mgr)
    readmits: list[str] = []

    async def _readmit(info, _event):
        # The wait expires while this run waits for re-admission: the real expiry
        # stamps the error and schedules the cancel, and re-admission gives up.
        mgr._admission.taskq_expire_waits_apply([info.id])
        readmits.append(info.id)
        return None

    mgr._yield_for_stop_recovery = _readmit
    try:
        with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
            info = mgr.spawn("do work")
            assert info is not None
            await _finish(mgr, mgr._tasks[info.id], delivered, held)
            gate.set()
            await await_until(asyncio.gather(*held), what="the scheduled cancel")
    finally:
        gate.set()

    # The site was reached: re-admission gave up once, and no second prompt opened.
    assert readmits == [info.id] and calls[0] == 1, (readmits, calls)
    assert len(held) == 1, held
    assert len(delivered) == 1, delivered
    outcome, error, ending, result = delivered[0]
    assert error == "wait deadline passed", error
    assert ending is SubagentEnding.FAILED, ending
    assert outcome == "failed"
    assert result.startswith("half of the work"), result


@pytest.mark.asyncio
async def test_output_kept_after_a_generation_failure_names_no_failure_on_a_stop(caplog):
    """Site 3: the generation-failure fallback returns and EOF reaches the tail."""
    calls = [0]
    holder: dict = {}
    reap_go = asyncio.Event()

    def factory(msg: str, *a, **kw):
        calls[0] += 1
        n = calls[0]

        async def _gen():
            yield _text("what the stop kept " if n == 1 else "streamed before the stop ")
            if n == 2:
                # The person presses Stop between the continue and its failure:
                # cancel() stamps the stop and keeps what streamed so far, then
                # waits on its reap.
                info = holder["info"]
                holder["stopping"] = asyncio.ensure_future(mgr.cancel(info.id))
                await _wait_until(lambda: info.user_stopped, "the stop's stamp")
                holder["kept"] = info.result
                yield _text("streamed after the stop ")
            raise AcpError("Kiro failed to generate a response", transient=True)

        return _gen()

    mgr, _sessions, delivered = _run_manager(factory)
    real_reap = mgr._force_reap

    async def _held_reap(*a, **kw):
        await reap_go.wait()
        return await real_reap(*a, **kw)

    mgr._force_reap = _held_reap
    caplog.set_level(logging.WARNING, logger="kiro_crew.subagent")
    try:
        with (
            patch("kiro_crew.subagent.Stats"),
            patch("kiro_crew.subagent.sel"),
            patch("kiro_crew.subagent.transient_retry_delay", return_value=0.0),
        ):
            info = mgr.spawn("do work")
            assert info is not None
            holder["info"] = info
            run = mgr._tasks[info.id]
            await _wait_until(lambda: run.done(), "the run's own ending")
            assert not info._reap_started, "the Stop's reap was meant to be held"
            reap_go.set()
            await await_until(holder["stopping"], what="the Stop returning")
            await _finish(mgr, run, delivered)
    finally:
        reap_go.set()

    # The site was reached: the continue ran and its failure kept the output.
    assert calls[0] == 2, calls
    assert any("kept output after a transient error" in r.getMessage() for r in caplog.records)
    assert holder["kept"], holder
    assert len(delivered) == 1, delivered
    outcome, error, ending, result = delivered[0]
    assert outcome == "stopped", (outcome, error)
    assert ending is SubagentEnding.INTERRUPTED_BY_PARENT, ending
    assert error == "", error
    # The run's whole text, not the copy the Stop kept, and no note of a backend
    # failure the Stop's ending does not report.
    assert "streamed after the stop" not in holder["kept"], holder
    assert "streamed after the stop" in result, result
    assert "failed to generate a final response" not in result, result
    assert info.partial, "the kept output is still flagged partial"


@pytest.mark.asyncio
async def test_a_stream_read_on_after_a_tool_result_keeps_an_expired_waits_error():
    """Site 4: the loop resumes after a terminal tool result and a completion lands."""
    holder: dict = {}
    noted: list[str] = []

    def factory(msg: str, *a, **kw):
        async def _gen():
            yield _text("half of the work ")
            yield LLMEvent(kind=EVENT_TOOL_CALL, title="read part1", tool_call_id="t1")
            yield LLMEvent(
                kind=EVENT_TOOL_RESULT, tool_call_id="t1", tool_final=True, tool_output="ok"
            )
            # The loop asks for the next event only once the result is handled.
            holder["noted_at_expiry"] = list(noted)
            # The wait expires while the call returns: the real expiry stamps the
            # error and schedules the cancel, which has not landed yet.
            mgr._admission.taskq_expire_waits_apply([holder["info"].id])
            yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_CANCELLED)

        return _gen()

    mgr, _sessions, delivered = _run_manager(factory)
    gate, held = _hold_cancels(mgr)
    real_note = mgr._note_tool_result

    def _note(info, event):
        noted.append(event.tool_call_id)
        return real_note(info, event)

    mgr._note_tool_result = _note
    try:
        with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
            info = mgr.spawn("do work")
            assert info is not None
            holder["info"] = info
            await _finish(mgr, mgr._tasks[info.id], delivered, held)
            gate.set()
            await await_until(asyncio.gather(*held), what="the scheduled cancel")
    finally:
        gate.set()

    # The site was reached: the terminal result was handled before the wait expired.
    assert holder["noted_at_expiry"] == ["t1"], holder
    assert len(held) == 1, held
    assert len(delivered) == 1, delivered
    outcome, error, ending, _result = delivered[0]
    assert error == "wait deadline passed", error
    assert ending is SubagentEnding.FAILED, ending
    assert outcome == "failed"


@pytest.mark.asyncio
async def test_a_run_that_ends_by_itself_still_records_its_own_ending():
    """No other owner: the tail records the run's own failed ending as before."""

    def factory(msg: str, *a, **kw):
        async def _gen():
            yield _text("half of the work ")
            yield _complete(STOP_REASON_CANCELLED)

        return _gen()

    mgr, _sessions, delivered = _run_manager(factory)
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        info = mgr.spawn("do work")
        assert info is not None
        await _finish(mgr, mgr._tasks[info.id], delivered)

    assert len(delivered) == 1, delivered
    outcome, error, ending, result = delivered[0]
    assert outcome == "failed"
    assert ending is SubagentEnding.FAILED, ending
    assert error, error
    assert "wait deadline passed" not in error and _FAIL_PARENT not in error, error
    assert result.startswith("half of the work"), result
