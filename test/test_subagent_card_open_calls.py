"""A managed ``spawn_run`` card's calls that are still open when the run ends.

However a run ends (completed, failed, past its deadline, cancelled, stopped), each call
the card noted and the run still tracks as in flight gets the row a finished call gets
(``test_subagent_card_tool_results.py``), with status ``unknown``: sent as one
``subagent_tool_result`` frame, kept in ``SubagentInfo.tool_calls``, recorded in
``tool_calls.jsonl`` and returned by ``GET /api/spawn/{id}``. The frame precedes the
``subagent_done`` the run itself reports; a stop's reap reports on its own task, so there
the two come in either order. A finished call, a call an earlier prompt left, a native
child's gated call, a native dispatch the roster ended and a call the card never noted
get none.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from handlers_messaging_coverage_helpers import _payload, _Req, _state
from subagent_helpers import _mock_ctx_builder_auto_spawn, _mock_sessions

import kiro_crew.dashboard.handlers.messaging as messaging
from kiro_crew.agent_sdk.drivers.acp_vocab import TERMINAL_TOOL_STATUSES
from kiro_crew.agent_sdk.kas_subagent_runs import liveness_key
from kiro_crew.crew_log.store_tail_repair import TOOL_STATUS_UNKNOWN
from kiro_crew.execution_context import execution_for_store
from kiro_crew.providers.base import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_SUBAGENT_LIST,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    LLMEvent,
)
from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.subagent_manager import card_tool_results
from kiro_crew.subagent_manager.card_tool_titles import MAX_CALL_ID_CHARS
from kiro_crew.subagent_persistence import _agent_dir
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import async_wait_until, await_until, default_timeout

# ``SubagentManager.spawn`` refuses -- registering no task -- while the host
# looks short of memory, which is the runner's state, not this test's input; and
# every manager a test builds is closed, so its task store's files do not leak.
pytestmark = pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")

# The contract's word, restated so a changed one is a decision.
_UNKNOWN = "unknown"
_FILE = "tool_calls.jsonl"
_ROW = "subagent_tool_result"
_DONE = "subagent_done"

_TOKEN = github_classic()


def _call(call_id: str, **kw: Any) -> LLMEvent:
    return LLMEvent(kind=EVENT_TOOL_CALL, tool_call_id=call_id, **kw)


def _result(call_id: str, **kw: Any) -> LLMEvent:
    return LLMEvent(kind=EVENT_TOOL_RESULT, tool_call_id=call_id, **kw)


@dataclass
class _Ended:
    """A run that ended: its record and every frame it sent, in order."""

    info: SubagentInfo
    frames: list[tuple[str, dict]] = field(default_factory=list)
    # The reports the run had started when each row was sent.
    reports_at_row: list[int] = field(default_factory=list)
    # How often the run's task was asked to cancel; its deadline takes its own back.
    cancels: int = 0

    @property
    def rows(self) -> list[dict]:
        return [extra for etype, extra in self.frames if etype == _ROW]


_Ending = Callable[[SubagentManager, SubagentInfo, "asyncio.Task[None]"], Awaitable[object]]


async def _run_managed(
    events: list[LLMEvent | BaseException],
    run_id: str,
    *,
    ending: _Ending | None = None,
    send_error: BaseException | None = None,
    cancel_in_row: str = "",
) -> _Ended:
    """Run one managed child to its end; its provider streams *events*, an exception raised.

    With *ending*, the stream holds after *events* until *ending* ends the run. With
    *send_error*, every row's frame raises it. The run's task is cancelled while it sends
    the row of the call *cancel_in_row*.
    """
    streamed = asyncio.Event()

    async def _stream(*_a: Any, **_kw: Any) -> Any:
        for event in events:
            if isinstance(event, BaseException):
                raise event
            yield event
        # Resumed: the run has handled the last event.
        streamed.set()
        if ending is not None:
            await asyncio.Event().wait()

    provider = AsyncMock()
    provider.context_usage_pct = lambda: 0.0
    provider.stream = MagicMock(side_effect=_stream)
    sessions = _mock_sessions()
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    manager = SubagentManager(sessions=sessions, ctx_builder=_mock_ctx_builder_auto_spawn())
    info = SubagentInfo(execution_context=execution_for_store(""), id=run_id, task="t")
    # The folder seed runs on a worker thread; the record must not race it.
    _agent_dir(run_id).mkdir(parents=True, exist_ok=True)
    manager._log_spawned(info)
    manager._agents[run_id] = info
    manager._running_count = 1
    ended = _Ended(info)

    async def _record(etype: str, _info: object, extra: dict | None = None) -> None:
        ended.frames.append((etype, dict(extra or {})))
        if etype == _ROW:
            ended.reports_at_row.append(len(manager._report_tasks))
        if etype == _ROW and send_error is not None:
            raise send_error
        if etype == _ROW and extra and extra["tool_call_id"] == cancel_in_row:
            task.cancel()
            await asyncio.Event().wait()

    with (
        patch.object(manager, "_fire_event", side_effect=_record),
        patch.object(manager, "_on_done", new_callable=AsyncMock),
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
    ):
        task = asyncio.create_task(manager._run(info))
        manager._tasks[run_id] = task
        if ending is not None:
            await await_until(streamed, what="the run handling its last event")
            await ending(manager, info, task)
        await await_until(asyncio.gather(task, return_exceptions=True), what="the run ending")
        for report in list(manager._report_tasks):
            await await_until(report, what="the run's report")
    assert info.done
    ended.cancels = task.cancelling()
    return ended


def _recorded(run_id: str) -> list[dict]:
    path = _agent_dir(run_id) / _FILE
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


# ── the row ──────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_call_open_at_the_end_is_sent_kept_and_recorded_as_unknown(monkeypatch) -> None:
    clock = ManualClock()
    clock.install(monkeypatch, card_tool_results)
    # Read right after the run: the ending's wait for its write must not run out first.
    monkeypatch.setattr("kiro_crew.subagent._STATE_DRAIN_TIMEOUT", 600.0)
    waited = 90

    async def _end_after_a_wait(_manager: object, _info: object, task: asyncio.Task[None]) -> None:
        clock.advance(waited)
        task.cancel()

    ended = await _run_managed(
        [_call("tc-1", title="wait", tool_kind="other", tool_input='{"seconds": 600}')],
        "oc-row",
        ending=_end_after_a_wait,
    )

    row = {
        "tool_call_id": "tc-1",
        "input": '{"seconds": 600}',
        "status": _UNKNOWN,
        "duration_ms": waited * 1000,
    }
    assert ended.rows == [row]
    kept = {**row, "tool": "wait", "tool_kind": "other"}
    assert ended.info.tool_calls == [kept]
    assert _recorded("oc-row") == [kept]


@pytest.mark.asyncio
async def test_a_progress_results_output_reaches_the_open_calls_row() -> None:
    ended = await _run_managed(
        [
            _call("tc-1", title="Run"),
            _result("tc-1", tool_output="12 of 40 passed", tool_status="in_progress"),
            RuntimeError("the runtime went away"),
        ],
        "oc-output",
    )

    assert [(row["status"], row.get("output")) for row in ended.rows] == [
        (_UNKNOWN, "12 of 40 passed")
    ]


@pytest.mark.asyncio
async def test_only_the_calls_still_open_get_a_row_at_the_end() -> None:
    ended = await _run_managed(
        [
            _call("tc-done", title="Read"),
            _call("tc-open", title="Run"),
            _result("tc-done", tool_output="ok", tool_final=True, tool_status="completed"),
            _call("tc-open-2", title="Search"),
            RuntimeError("the runtime went away"),
        ],
        "oc-mixed",
    )

    expected = [("tc-done", "completed"), ("tc-open", _UNKNOWN), ("tc-open-2", _UNKNOWN)]
    assert [(row["tool_call_id"], row["status"]) for row in ended.rows] == expected
    assert [(row["tool_call_id"], row["status"]) for row in ended.info.tool_calls] == expected
    # Each row was sent before the run's report was started.
    assert ended.reports_at_row == [0, 0, 0]


@pytest.mark.asyncio
async def test_a_finished_run_no_longer_holds_its_cards_calls() -> None:
    ended = await _run_managed(
        [_call("tc-1", title="Run"), RuntimeError("the runtime went away")], "oc-drop"
    )

    assert ended.info._card_calls is None


@pytest.mark.asyncio
async def test_the_open_calls_row_names_its_call_redacted() -> None:
    ended = await _run_managed(
        [_call(f"tc-{_TOKEN}", title="Run"), RuntimeError("the runtime went away")], "oc-id"
    )

    [row] = ended.rows
    assert row["status"] == _UNKNOWN and _TOKEN not in row["tool_call_id"]
    assert _TOKEN not in ended.info.tool_calls[0]["tool_call_id"]


@pytest.mark.asyncio
async def test_a_second_terminal_result_of_a_call_sends_no_second_row() -> None:
    ended = await _run_managed(
        [
            _call("tc-1", title="Run"),
            _result("tc-1", tool_output="ok", tool_final=True, tool_status="completed"),
            _result("tc-1", tool_output="ok", tool_final=True, tool_status="completed"),
            RuntimeError("the runtime went away"),
        ],
        "oc-twice",
    )

    assert [(row["tool_call_id"], row["status"]) for row in ended.rows] == [("tc-1", "completed")]
    assert [row["tool_call_id"] for row in ended.info.tool_calls] == ["tc-1"]


# ── which calls are open ─────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "events",
    [
        [_call("tc-1", title="Run"), _result("tc-1", tool_output="ok", tool_final=True)],
        [_call("i" * (MAX_CALL_ID_CHARS + 1), title="Run")],
        [_call("", title="Run")],
        [
            LLMEvent(
                kind=EVENT_PERMISSION_REQUEST,
                tool_call_id="child-tc",
                request_id="req-1",
                title="Run",
                sub_session_id="child-a",
            )
        ],
        [
            # KAS turns a dispatch's ``tool_call`` frame into a roster event: its request
            # is the one frame that names the call to the run's loop.
            LLMEvent(
                kind=EVENT_PERMISSION_REQUEST,
                tool_call_id="dispatch-1",
                request_id="req-dispatch",
                title="Sub-agent: agent",
            ),
            LLMEvent(
                kind=EVENT_SUBAGENT_LIST,
                subagents=[
                    {
                        "dispatch_call": liveness_key("dispatch-1"),
                        "status": {"type": "completed"},
                    }
                ],
            ),
        ],
    ],
    ids=[
        "finished",
        "id-over-its-cap",
        "no-id",
        "native-childs-gated-call",
        "native-dispatch-the-roster-ended",
    ],
)
async def test_a_call_the_run_does_not_hold_open_by_name_gets_no_row_at_the_end(
    events: list[LLMEvent],
) -> None:
    ended = await _run_managed([*events, RuntimeError("the runtime went away")], "oc-none")

    # The run listed the call and its report went out, so its ending ran past it.
    sent = [etype for etype, _extra in ended.frames]
    assert "subagent_tool" in sent and _DONE in sent
    assert _UNKNOWN not in [row["status"] for row in ended.rows]
    assert _UNKNOWN not in [row["status"] for row in ended.info.tool_calls]


@pytest.mark.asyncio
async def test_a_call_an_earlier_prompt_left_open_gets_no_row_at_the_end() -> None:
    info = SubagentInfo(id="oc-prompts", task="t", memory_mode="temporary")
    manager = SimpleNamespace(_fire_event=AsyncMock())
    info._card_calls = card = card_tool_results.CardCalls(object())
    for call_id in ("tc-earlier", "tc-now"):
        SubagentManager._clear_tool_dispatch(info)  # what each prompt starts with
        event = _call(call_id, title="Run")
        SubagentManager._note_tool_dispatch(info, event)
        card.note_call(event)

    await card_tool_results.close_open_calls(manager, info)

    assert [row["tool_call_id"] for row in info.tool_calls] == ["tc-now"]
    manager._fire_event.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_native_childs_request_under_an_open_calls_id_changes_nothing_of_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = ManualClock()
    clock.install(monkeypatch, card_tool_results)
    info = SubagentInfo(id="oc-child-id", task="t", memory_mode="temporary")
    manager = SimpleNamespace(_fire_event=AsyncMock())
    info._card_calls = card = card_tool_results.CardCalls(object())
    parent = _call("tc-1", title="Run", tool_input="ls -la")
    SubagentManager._note_tool_dispatch(info, parent)
    card.note_call(parent)
    clock.advance(3.0)
    # A native child asks under the parent's id: its details and its approval are not the parent's.
    child = LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        tool_call_id="tc-1",
        title="Write",
        tool_input="echo secret > out.txt",
        sub_session_id="child-1",
    )
    SubagentManager._note_tool_dispatch(info, child)
    card.note_call(child)
    card.settled(child, approved=True)
    clock.advance(1.0)

    await card_tool_results.close_open_calls(manager, info)

    (row,) = info.tool_calls
    assert (row["tool"], row["input"], row["duration_ms"]) == ("Run", "ls -la", 4000)


@pytest.mark.asyncio
async def test_a_same_session_childs_request_refines_the_call_the_card_holds_and_restarts_its_clock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = ManualClock()
    clock.install(monkeypatch, card_tool_results)
    info = SubagentInfo(id="oc-child-same", task="t", memory_mode="temporary")
    manager = SimpleNamespace(_fire_event=AsyncMock())
    info._card_calls = card = card_tool_results.CardCalls(object())
    # claude announces a child's call on the run's session, then asks for it under its id.
    announced = _call("tc-1", title="Bash")
    SubagentManager._note_tool_dispatch(info, announced)
    card.note_call(announced)
    clock.advance(3.0)
    asked = LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        tool_call_id="tc-1",
        title="Bash: echo hi",
        tool_input='{"command": "echo hi"}',
        native_child_call=True,
    )
    SubagentManager._note_tool_dispatch(info, asked)
    card.note_call(asked)
    clock.advance(5.0)
    card.settled(asked, approved=True)
    clock.advance(2.0)

    await card.finish(manager, info, _result("tc-1", tool_output="hi", tool_final=True))

    (row,) = info.tool_calls
    assert (row["tool"], row["input"], row["duration_ms"]) == (
        "Bash: echo hi",
        '{"command": "echo hi"}',
        2000,
    )


@pytest.mark.asyncio
async def test_a_same_session_childs_request_for_a_call_the_card_never_listed_makes_no_row() -> (
    None
):
    # KAS names a child's call by its request only and ends it by no tool result.
    info = SubagentInfo(id="oc-child-unlisted", task="t", memory_mode="temporary")
    manager = SimpleNamespace(_fire_event=AsyncMock())
    info._card_calls = card = card_tool_results.CardCalls(object())
    asked = LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        tool_call_id="child-tc",
        title="echo outside",
        tool_input="echo outside",
        native_child_call=True,
    )
    SubagentManager._note_tool_dispatch(info, asked)
    card.note_call(asked)
    card.settled(asked, approved=True)
    assert "child-tc" in info._active_tool_calls

    await card_tool_results.close_open_calls(manager, info)

    assert info.tool_calls == []
    manager._fire_event.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_same_session_childs_request_leaves_an_earlier_prompts_open_call_as_it_was(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = ManualClock()
    clock.install(monkeypatch, card_tool_results)
    info = SubagentInfo(id="oc-child-stale", task="t", memory_mode="temporary")
    manager = SimpleNamespace(_fire_event=AsyncMock())
    info._card_calls = card = card_tool_results.CardCalls(object())
    first = _call("tc-1", title="agent", tool_input="look into the failing build")
    SubagentManager._note_tool_dispatch(info, first)
    card.note_call(first)
    clock.advance(5.0)
    SubagentManager._clear_tool_dispatch(info)  # the next prompt starts with nothing in flight
    child = LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        tool_call_id="tc-1",
        title="Write",
        tool_input="echo secret > out.txt",
        native_child_call=True,
    )
    SubagentManager._note_tool_dispatch(info, child)
    card.note_call(child)
    card.settled(child, approved=True)
    clock.advance(7.0)

    # The earlier call's own result still finishes its row, with nothing of the child's.
    await card.finish(manager, info, _result("tc-1", tool_final=True))

    (row,) = info.tool_calls
    assert (row["tool"], row["input"], row["duration_ms"]) == (
        "agent",
        "look into the failing build",
        12000,
    )


@pytest.mark.asyncio
async def test_a_same_session_childs_request_under_an_earlier_prompts_open_id_gets_no_closing_row() -> (
    None
):
    info = SubagentInfo(id="oc-child-stale-end", task="t", memory_mode="temporary")
    manager = SimpleNamespace(_fire_event=AsyncMock())
    info._card_calls = card = card_tool_results.CardCalls(object())
    first = _call("tc-1", title="agent")
    SubagentManager._note_tool_dispatch(info, first)
    card.note_call(first)
    SubagentManager._clear_tool_dispatch(info)  # the next prompt starts with nothing in flight
    # The run tracks the child's call under the id; the card's record of it is the old prompt's.
    child = LLMEvent(
        kind=EVENT_PERMISSION_REQUEST, tool_call_id="tc-1", title="Write", native_child_call=True
    )
    SubagentManager._note_tool_dispatch(info, child)
    card.note_call(child)
    assert "tc-1" in info._active_tool_calls

    await card_tool_results.close_open_calls(manager, info)

    assert info.tool_calls == []


@pytest.mark.asyncio
async def test_a_result_that_comes_under_the_next_prompt_still_finishes_its_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = ManualClock()
    clock.install(monkeypatch, card_tool_results)
    info = SubagentInfo(id="oc-late-result", task="t", memory_mode="temporary")
    manager = SimpleNamespace(_fire_event=AsyncMock())
    info._card_calls = card = card_tool_results.CardCalls(object())
    first = _call("tc-1", title="Run", tool_input="make test")
    SubagentManager._note_tool_dispatch(info, first)
    card.note_call(first)
    clock.advance(5.0)
    SubagentManager._clear_tool_dispatch(info)  # the next prompt starts with nothing in flight
    clock.advance(7.0)

    await card.finish(manager, info, _result("tc-1", tool_output="all passed", tool_final=True))

    (row,) = info.tool_calls
    assert (row["tool"], row["output"], row["status"], row["duration_ms"]) == (
        "Run",
        "all passed",
        "completed",
        12000,
    )


@pytest.mark.asyncio
async def test_a_reused_id_asked_first_in_the_next_prompt_keeps_no_earlier_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = ManualClock()
    clock.install(monkeypatch, card_tool_results)
    info = SubagentInfo(id="oc-reused-request", task="t", memory_mode="temporary")
    manager = SimpleNamespace(_fire_event=AsyncMock())
    info._card_calls = card = card_tool_results.CardCalls(object())
    SubagentManager._clear_tool_dispatch(info)
    first = _call("tc-1", title="Run", tool_input="first prompt")
    SubagentManager._note_tool_dispatch(info, first)
    card.note_call(first)
    await card.finish(manager, info, _result("tc-1", tool_output="progress of the first prompt"))
    clock.advance(5.0)
    SubagentManager._clear_tool_dispatch(info)  # the next prompt starts with nothing in flight
    # The next prompt's first frame for the id is a permission request, not a ``tool_call``.
    asked = LLMEvent(
        kind=EVENT_PERMISSION_REQUEST, tool_call_id="tc-1", title="Search", tool_input="second"
    )
    SubagentManager._note_tool_dispatch(info, asked)
    card.note_call(asked)
    card.settled(asked, approved=True)
    clock.advance(1.0)

    await card.finish(manager, info, _result("tc-1", tool_final=True))

    (row,) = info.tool_calls
    assert (row["tool"], row["input"], row["status"], row["duration_ms"]) == (
        "Search",
        "second",
        "completed",
        1000,
    )
    assert "output" not in row


@pytest.mark.asyncio
async def test_a_gated_dispatch_only_its_request_named_keeps_its_closing_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # KAS turns a native dispatch's ``tool_call`` frame into a roster event, so the run's
    # loop hears of a gated one by its request alone: that is the call, and it is open.
    clock = ManualClock()
    clock.install(monkeypatch, card_tool_results)
    info = SubagentInfo(id="oc-request-only", task="t", memory_mode="temporary")
    manager = SimpleNamespace(_fire_event=AsyncMock())
    info._card_calls = card = card_tool_results.CardCalls(object())
    asked = LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        tool_call_id="invoke_subagent_1",
        title="Sub-agent: semantic_reviewer",
    )
    SubagentManager._note_tool_dispatch(info, asked)
    card.note_call(asked)
    clock.advance(5.0)
    card.settled(asked, approved=True)
    clock.advance(2.0)

    await card_tool_results.close_open_calls(manager, info)

    (row,) = info.tool_calls
    assert (row["tool"], row["status"], row["duration_ms"]) == (
        "Sub-agent: semantic_reviewer",
        TOOL_STATUS_UNKNOWN,
        2000,
    )


@pytest.mark.asyncio
async def test_a_call_whose_approval_was_pending_at_the_ending_gets_its_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Announced, then asked, never answered: the row counts from the announcement.
    clock = ManualClock()
    clock.install(monkeypatch, card_tool_results)
    info = SubagentInfo(id="oc-pending", task="t", memory_mode="temporary")
    manager = SimpleNamespace(_fire_event=AsyncMock())
    info._card_calls = card = card_tool_results.CardCalls(object())
    announced = _call("tc-1", title="Run", tool_input="rm -r build")
    SubagentManager._note_tool_dispatch(info, announced)
    card.note_call(announced)
    clock.advance(2.0)
    asked = LLMEvent(
        kind=EVENT_PERMISSION_REQUEST, tool_call_id="tc-1", title="Run", tool_input="rm -r build"
    )
    SubagentManager._note_tool_dispatch(info, asked)
    card.note_call(asked)
    clock.advance(3.0)

    await card_tool_results.close_open_calls(manager, info)

    (row,) = info.tool_calls
    assert (row["tool"], row["input"], row["status"], row["duration_ms"]) == (
        "Run",
        "rm -r build",
        TOOL_STATUS_UNKNOWN,
        5000,
    )


@pytest.mark.asyncio
async def test_a_call_id_the_next_prompt_reuses_starts_its_call_afresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = ManualClock()
    clock.install(monkeypatch, card_tool_results)
    info = SubagentInfo(id="oc-reused-id", task="t", memory_mode="temporary")
    manager = SimpleNamespace(_fire_event=AsyncMock())
    info._card_calls = card = card_tool_results.CardCalls(object())
    SubagentManager._clear_tool_dispatch(info)
    first = _call("tc-1", title="Run", tool_input="first prompt")
    SubagentManager._note_tool_dispatch(info, first)
    card.note_call(first)
    # A progress result of the first prompt's call, held for a terminal one that never comes.
    await card.finish(manager, info, _result("tc-1", tool_output="progress of the first prompt"))
    clock.advance(5.0)
    SubagentManager._clear_tool_dispatch(info)  # the next prompt starts with nothing in flight
    second = _call("tc-1", title="Search", tool_input="second prompt")
    SubagentManager._note_tool_dispatch(info, second)
    card.note_call(second)
    clock.advance(1.0)

    await card_tool_results.close_open_calls(manager, info)

    (row,) = info.tool_calls
    assert (row["tool"], row["input"], row["duration_ms"]) == ("Search", "second prompt", 1000)
    assert "output" not in row


@pytest.mark.asyncio
async def test_a_second_tool_call_frame_for_an_id_starts_its_call_afresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A harness that announces one call twice: the row is the second announcement's.
    clock = ManualClock()
    clock.install(monkeypatch, card_tool_results)
    info = SubagentInfo(id="oc-twice", task="t", memory_mode="temporary")
    manager = SimpleNamespace(_fire_event=AsyncMock())
    info._card_calls = card = card_tool_results.CardCalls(object())
    first = _call("tc-1", title="Run", tool_input="attempt one")
    SubagentManager._note_tool_dispatch(info, first)
    card.note_call(first)
    await card.finish(manager, info, _result("tc-1", tool_output="half way"))
    clock.advance(5.0)
    second = _call("tc-1", title="Run", tool_input="attempt two")
    SubagentManager._note_tool_dispatch(info, second)
    card.note_call(second)
    clock.advance(1.0)

    await card_tool_results.close_open_calls(manager, info)

    (row,) = info.tool_calls
    assert (row["input"], row["duration_ms"]) == ("attempt two", 1000)
    assert "output" not in row


@pytest.mark.asyncio
async def test_a_run_handed_to_its_recovery_closes_no_call() -> None:
    info = SubagentInfo(id="oc-recovery", task="t", memory_mode="temporary")
    manager = SimpleNamespace(_fire_event=AsyncMock())
    info._card_calls = card = card_tool_results.CardCalls(object())
    event = _call("tc-1", title="Run")
    SubagentManager._note_tool_dispatch(info, event)
    card.note_call(event)
    info._recovering = True

    await card_tool_results.close_open_calls(manager, info)

    assert info.tool_calls == [] and info._card_calls is None
    manager._fire_event.assert_not_awaited()


# ── the status word ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_finished_calls_unlisted_status_is_completed_and_never_unknown() -> None:
    # ``unknown`` is the run's word for a call nothing ended, the crew log's too; the
    # terminal set is what a harness reports, so a harness saying it ends no call by it.
    assert card_tool_results.TOOL_STATUS_UNKNOWN == TOOL_STATUS_UNKNOWN == _UNKNOWN
    assert _UNKNOWN not in TERMINAL_TOOL_STATUSES

    ended = await _run_managed(
        [
            _call("tc-1", title="Run"),
            _result("tc-1", tool_output="ok", tool_final=True, tool_status=_UNKNOWN),
            LLMEvent(kind=EVENT_COMPLETE, text="", stop_reason="end_turn"),
        ],
        "oc-word",
    )

    assert [row["status"] for row in ended.rows] == ["completed"]


# ── the endings ──────────────────────────────────────────────────────────────


async def _cancelled(_manager: object, _info: object, task: asyncio.Task[None]) -> None:
    task.cancel()


async def _past_its_deadline(_manager: object, info: SubagentInfo, _task: object) -> None:
    assert info._exec_timeout is not None
    info._exec_timeout.reschedule(asyncio.get_running_loop().time())


async def _stopped(manager: SubagentManager, info: SubagentInfo, _task: object) -> None:
    assert await manager.cancel(info.id) is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("last", "ending", "outcome", "error"),
    [
        (RuntimeError("the runtime went away"), None, "failed", "the runtime went away"),
        (None, _past_its_deadline, "failed", "Timed out after"),
        (None, _cancelled, "failed", "cancelled"),
        (None, _stopped, "stopped", ""),
        (
            LLMEvent(kind=EVENT_COMPLETE, text="", stop_reason="end_turn"),
            None,
            "completed",
            "",
        ),
    ],
    ids=["failed", "timed-out", "cancelled", "stopped", "completed"],
)
async def test_every_ending_sends_the_open_calls_row_once(
    last: LLMEvent | BaseException | None, ending: _Ending | None, outcome: str, error: str
) -> None:
    events: list[LLMEvent | BaseException] = [_call("tc-1", title="wait")]
    ended = await _run_managed([*events, *([last] if last else [])], "oc-end", ending=ending)

    assert ended.info.outcome == outcome
    assert error in ended.info.error
    for rows in (ended.rows, ended.info.tool_calls):
        assert [(row["tool_call_id"], row["status"]) for row in rows] == [("tc-1", _UNKNOWN)]
    assert [etype for etype, _extra in ended.frames].count(_DONE) == 1
    # Closing the call asks for no cancel the ending did not get.
    assert ended.cancels == (ending in (_cancelled, _stopped))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "send_error", [asyncio.CancelledError(), OSError("socket closed")], ids=["cancel", "error"]
)
async def test_a_row_that_fails_to_send_costs_neither_the_next_row_nor_the_report(
    send_error: BaseException,
) -> None:
    ended = await _run_managed(
        [
            _call("tc-1", title="Run"),
            _call("tc-2", title="Search"),
            LLMEvent(kind=EVENT_COMPLETE, text="", stop_reason="end_turn"),
        ],
        "oc-send",
        send_error=send_error,
    )

    assert [row["tool_call_id"] for row in ended.info.tool_calls] == ["tc-1", "tc-2"]
    assert [etype for etype, _extra in ended.frames if etype in (_ROW, _DONE)] == [
        _ROW,
        _ROW,
        _DONE,
    ]
    # Nor the answer: a cancel nobody asked of the run is not handed on to its teardown.
    assert ended.info.outcome == "completed"


@pytest.mark.asyncio
async def test_a_cancel_during_a_row_costs_no_row_and_still_reaches_the_runs_teardown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Read right after the run: the ending's wait for its write must not run out first.
    monkeypatch.setattr("kiro_crew.subagent._STATE_DRAIN_TIMEOUT", 600.0)
    ended = await _run_managed(
        [
            _call("tc-1", title="Run"),
            _call("tc-2", title="Search"),
            _call("tc-3", title="Read"),
            LLMEvent(kind=EVENT_COMPLETE, text="", stop_reason="end_turn"),
        ],
        "oc-late-cancel",
        cancel_in_row="tc-2",
    )

    for rows in (ended.rows, ended.info.tool_calls):
        assert [row["tool_call_id"] for row in rows] == ["tc-1", "tc-2", "tc-3"]
    # The cancel lands after the rows are written, where it lands with no call open.
    assert [row["tool_call_id"] for row in _recorded("oc-late-cancel")] == ["tc-1", "tc-2", "tc-3"]
    assert "the teardown was cancelled" in ended.info.error
    assert [etype for etype, _extra in ended.frames].count(_DONE) == 1
    assert ended.info._card_calls is None


@pytest.mark.asyncio
async def test_a_record_write_that_never_returns_holds_neither_the_rows_nor_the_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Bounded as the result cap below the rows is: ``cancel_all()`` gathers with no timeout.
    clock, held, bound = ManualClock(), threading.Event(), 600.0
    written: list[list[str]] = []
    waits: list[float | None] = []

    def _never_returns(_agent_id: str, text: str, _replace: bool) -> None:
        written.append([json.loads(line)["tool_call_id"] for line in text.splitlines()])
        held.wait()

    async def _expires_at_the_hang(writes: Any, *, timeout: float | None = None) -> Any:
        # The bound runs out when the write is held, not by a clock.
        waits.append(timeout)
        await async_wait_until(lambda: len(written) == len(waits))
        clock.advance(bound + 1)
        return await asyncio.wait(writes, timeout=0)

    clock.install(monkeypatch, card_tool_results)
    # The rows' wait only: the ending's other writes wait under the same bound.
    card_asyncio = SimpleNamespace(**{**vars(asyncio), "wait": _expires_at_the_hang})
    monkeypatch.setattr(card_tool_results, "asyncio", card_asyncio)
    monkeypatch.setattr(card_tool_results, "_record", _never_returns)
    monkeypatch.setattr("kiro_crew.subagent._STATE_DRAIN_TIMEOUT", bound)
    try:
        ended = await _run_managed(
            [
                _call("tc-1", title="Run"),
                _call("tc-2", title="Search"),
                RuntimeError("the runtime went away"),
            ],
            "oc-wedged",
        )
    finally:
        held.set()

    for rows in (ended.rows, ended.info.tool_calls):
        assert [row["tool_call_id"] for row in rows] == ["tc-1", "tc-2"]
    # One write and one bound for all the ending's rows: nothing is written beside it.
    assert written == [["tc-1", "tc-2"]]
    assert waits == [bound]
    assert [etype for etype, _extra in ended.frames].count(_DONE) == 1


@pytest.mark.asyncio
async def test_rows_sent_past_the_bound_are_kept_and_their_write_is_still_queued(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Every reading of the clock is past the bound the ending started with.
    ticks, held = iter(range(0, 10**9, 601)), threading.Event()
    written: list[list[str]] = []
    monkeypatch.setattr(card_tool_results, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    monkeypatch.setattr("kiro_crew.subagent._STATE_DRAIN_TIMEOUT", 600.0)

    def _held_until_released(_agent_id: str, text: str, _replace: bool) -> None:
        written.append([json.loads(line)["tool_call_id"] for line in text.splitlines()])
        # A release that never comes fails the write by name, not as a hang.
        if not held.wait(default_timeout()):
            raise TimeoutError("the held record write was never released")

    monkeypatch.setattr(card_tool_results, "_record", _held_until_released)

    async def _seven_appended_then_cancelled(
        _manager: object, info: SubagentInfo, task: asyncio.Task[None]
    ) -> None:
        info.tool_call_appends = 7
        task.cancel()

    try:
        ended = await _run_managed(
            [_call("tc-1", title="Run")], "oc-past", ending=_seven_appended_then_cancelled
        )
        # The run ended while its rows' write is still held: the bound was spent before the
        # write was handed off, so the ending waited for none of it, and the write is queued.
        writer = ended.info._tool_calls_write
        await async_wait_until(
            lambda: written == [["tc-1"]], describe=lambda: "the write never started"
        )
        assert not writer.done() and not held.is_set()
        assert [row["tool_call_id"] for row in ended.info.tool_calls] == ["tc-1"]
        assert ended.info.tool_call_appends == 8
    finally:
        held.set()
    await async_wait_until(
        lambda: writer.done(), describe=lambda: "the released write never landed"
    )
    writer.result()


@pytest.mark.asyncio
async def test_a_record_write_that_fails_at_the_ending_is_logged_and_costs_no_report(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def _fails(_agent_id: str, _text: str, _replace: bool) -> None:
        raise OSError("no room on the record")

    # Read right after the run: the ending's wait for its write must not run out first.
    monkeypatch.setattr("kiro_crew.subagent._STATE_DRAIN_TIMEOUT", 600.0)
    monkeypatch.setattr(card_tool_results, "_record", _fails)
    caplog.set_level(logging.DEBUG, logger=card_tool_results.logger.name)

    ended = await _run_managed(
        [_call("tc-1", title="Run"), RuntimeError("the runtime went away")], "oc-write-fails"
    )

    assert [row["tool_call_id"] for row in ended.info.tool_calls] == ["tc-1"]
    assert "Could not record the open tool calls of oc-write-fails" in caplog.text
    assert [etype for etype, _extra in ended.frames].count(_DONE) == 1


@pytest.mark.asyncio
async def test_an_encoding_that_outlasts_the_bound_still_queues_the_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The clock stands until the rows are encoded, which alone takes it past the bound.
    clock, written = ManualClock(), []

    def _slow_dumps(row: Any, **kw: Any) -> str:
        clock.advance(601.0)
        return json.dumps(row, **kw)

    clock.install(monkeypatch, card_tool_results)
    monkeypatch.setattr(
        card_tool_results, "json", SimpleNamespace(**{**vars(json), "dumps": _slow_dumps})
    )
    monkeypatch.setattr(card_tool_results, "_record", lambda *write: written.append(write))
    monkeypatch.setattr("kiro_crew.subagent._STATE_DRAIN_TIMEOUT", 600.0)

    ended = await _run_managed(
        [_call("tc-1", title="Run"), RuntimeError("the runtime went away")], "oc-slow-encode"
    )

    assert [row["tool_call_id"] for row in ended.info.tool_calls] == ["tc-1"]
    await async_wait_until(lambda: len(written) == 1, describe=lambda: "the write never landed")
    assert [w[0] for w in written] == ["oc-slow-encode"]
    assert ended.info.tool_call_appends == 1


@pytest.mark.asyncio
async def test_the_ending_of_a_run_that_is_not_persistent_records_no_row() -> None:
    async def _temporary_then_cancelled(
        _manager: object, info: SubagentInfo, task: asyncio.Task[None]
    ) -> None:
        info.memory_mode = "temporary"
        task.cancel()

    ended = await _run_managed(
        [_call("tc-1", title="Run")], "oc-temporary", ending=_temporary_then_cancelled
    )

    assert [row["tool_call_id"] for row in ended.info.tool_calls] == ["tc-1"]
    assert not (_agent_dir("oc-temporary") / _FILE).exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(("finished", "still_open"), [(48, 3), (49, 2), (98, 2)])
async def test_an_endings_rows_that_reach_the_fiftieth_write_rewrite_the_record(
    finished: int, still_open: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    events: list[LLMEvent | BaseException] = []
    for i in range(finished):
        events += [_call(f"d-{i}"), _result(f"d-{i}", tool_final=True, tool_status="completed")]
    events += [_call(f"tc-{i}") for i in range(still_open)]
    events.append(LLMEvent(kind=EVENT_COMPLETE, text="", stop_reason="end_turn"))

    # Read right after the run: the ending's wait for its write must not run out first.
    monkeypatch.setattr("kiro_crew.subagent._STATE_DRAIN_TIMEOUT", 600.0)
    ended = await _run_managed(events, "oc-wrap")

    # One rewrite to the kept rows: no row lost or repeated, and the file keeps its bound.
    assert len(ended.info.tool_calls) == card_tool_results.KEPT_CALLS
    assert _recorded("oc-wrap") == ended.info.tool_calls
    assert [row["tool_call_id"] for row in ended.info.tool_calls[-still_open:]] == [
        f"tc-{i}" for i in range(still_open)
    ]
    assert ended.info.tool_call_appends == 0


@pytest.mark.asyncio
async def test_a_cancel_during_a_rows_write_loses_neither_the_write_nor_the_teardown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop, record = asyncio.get_running_loop(), card_tool_results._record
    writing, written, cancelled = asyncio.Event(), asyncio.Event(), threading.Event()
    unreleased: list[str] = []

    def _held(agent_id: str, text: str, replace: bool) -> None:
        loop.call_soon_threadsafe(writing.set)
        if not cancelled.wait(default_timeout()):
            unreleased.append(agent_id)
        record(agent_id, text, replace)
        loop.call_soon_threadsafe(written.set)

    async def _cancelled_in_the_write(
        manager: SubagentManager, info: SubagentInfo, task: asyncio.Task[None]
    ) -> None:
        await _past_its_deadline(manager, info, task)
        await await_until(writing, what="the row's write starting")
        task.cancel()
        cancelled.set()

    monkeypatch.setattr(card_tool_results, "_record", _held)
    # The write is let go by the cancel: the bound must never run out here.
    monkeypatch.setattr("kiro_crew.subagent._STATE_DRAIN_TIMEOUT", 600.0)
    ended = await _run_managed(
        [_call("tc-1", title="Run")], "oc-write-cancel", ending=_cancelled_in_the_write
    )
    await await_until(written, what="the row's write ending")

    assert unreleased == [], "the held write was never let go"
    assert [row["tool_call_id"] for row in _recorded("oc-write-cancel")] == ["tc-1"]
    assert [etype for etype, _extra in ended.frames].count(_DONE) == 1


@pytest.mark.asyncio
async def test_a_cancel_before_a_closing_rows_write_starts_does_not_drop_the_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop, to_thread = asyncio.get_running_loop(), asyncio.to_thread
    pool, busy, queued = ThreadPoolExecutor(max_workers=1), threading.Event(), asyncio.Event()
    holds: list[Any] = []

    async def _behind_a_busy_worker(func: Any, /, *args: Any, **kw: Any) -> Any:
        if func is not card_tool_results._record:
            return await to_thread(func, *args, **kw)
        holds.append(pool.submit(busy.wait, default_timeout()))
        queued.set()
        return await loop.run_in_executor(pool, func, *args)

    async def _cancelled_before_the_write(
        manager: SubagentManager, info: SubagentInfo, task: asyncio.Task[None]
    ) -> None:
        await _past_its_deadline(manager, info, task)
        await await_until(queued, what="the row's write queued")
        task.cancel()

    monkeypatch.setattr(asyncio, "to_thread", _behind_a_busy_worker)
    # The run leaves its wait by the cancel: the bound must never run out here.
    monkeypatch.setattr("kiro_crew.subagent._STATE_DRAIN_TIMEOUT", 600.0)
    try:
        # The run ends with the write still queued: the worker is freed only after it.
        ended = await _run_managed(
            [_call("tc-1", title="Run")], "oc-queued-cancel", ending=_cancelled_before_the_write
        )
    finally:
        busy.set()
        pool.shutdown(wait=True)

    assert [hold.result() for hold in holds] == [True], "the busy worker was never freed"
    assert [row["tool_call_id"] for row in _recorded("oc-queued-cancel")] == ["tc-1"]
    assert [etype for etype, _extra in ended.frames].count(_DONE) == 1


# ── the status read ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_status_read_returns_the_open_calls_row_redacted() -> None:
    ended = await _run_managed(
        [
            _call("tc-1", title="Run", tool_kind="execute", tool_input=f"push {_TOKEN}"),
            RuntimeError("the runtime went away"),
        ],
        "oc-read",
    )
    mgr = MagicMock()
    mgr.get.return_value = ended.info
    req = _Req(_state(subagents=mgr), None, match_info={"agent_id": "oc-read"})

    data = _payload(await messaging.api_spawn_status(req))

    [row] = data["tool_calls"]
    assert (row["tool_call_id"], row["tool"], row["tool_kind"], row["status"]) == (
        "tc-1",
        "Run",
        "execute",
        _UNKNOWN,
    )
    assert row["input"].startswith("push ") and _TOKEN not in row["input"]
