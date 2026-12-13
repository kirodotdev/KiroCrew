"""A crewmate's cron run that ends quietly wakes nobody.

A Bot's scheduled turn reports a changed result to the Bot's thread
(``mate_thread_wakes.note_cron_result``). A run that ends on ``nothing_to_do``
and writes nothing is delivered as the empty-reply placeholder, and on a job no
surface confirms (a silent one, or one only the bell shows) the dedup anchor
never advances, so before this every such run woke the Bot with an empty
report. A worker's quiet turn already reports nothing (``note_turn_end``); a
cron run now takes the same rule, decided from the ``nothing_to_do`` call the
turn completed (``_cron_quiet_end``), never from the text.

Mutation: drop the ``quiet_end`` check in ``note_cron_result``, or stop passing
the completed directives at either cron site, and these go red.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
import test_cron_crewmate_report as crewmate
from test_cron_sequence_delivery import _KINDS, _Gateway
from test_cron_sequence_delivery import _job as _gateway_job

from kiro_crew import mate_worker
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    EVENT_TEXT_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    AcpEvent,
)
from kiro_crew.dashboard import mate_thread_wakes as wakes
from kiro_crew.slack import gateway as gw
from kiro_crew.slack.gateway_runtime.cron_verdict import _GateTally

#: Every hidden turn the wake starts (the fixture ``test_cron_crewmate_report`` owns).
woken = crewmate.woken


def _call(call_id: str, *, trusted: bool = True, title: str = "") -> AcpEvent:
    """A ``nothing_to_do`` CALL frame: kiro-cli's trusted identity, else only a wire title."""
    if trusted:
        return AcpEvent(
            kind=EVENT_TOOL_CALL,
            tool_call_id=call_id,
            mcp_server_name="kirocrew-core",
            tool_name="nothing_to_do",
        )
    return AcpEvent(kind=EVENT_TOOL_CALL, tool_call_id=call_id, wire_title=title)


def _done(call_id: str) -> AcpEvent:
    return AcpEvent(kind=EVENT_TOOL_RESULT, tool_call_id=call_id, tool_final=True, text="ok")


class _Turn:
    """A cron turn that streams *events* and then completes."""

    def __init__(self, *events: AcpEvent) -> None:
        self.events = events

    async def stream(self, message: str, **_kw: Any) -> AsyncIterator[AcpEvent]:
        for event in self.events:
            yield event
        yield AcpEvent(kind=EVENT_COMPLETE, text="")


async def _completed(*events: AcpEvent) -> tuple[str, set[str]]:
    directives: set[str] = set()
    text, _ = await gw._cron_stream_with_posttoken_resume(
        _Turn(*events),
        "cron prompt",
        job_name="t1",
        directive_refusals=[],
        directives_completed=directives,
    )
    return text, directives


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "call",
    [_call("c1"), _call("c1", trusted=False, title="Running: @kirocrew-core/nothing_to_do")],
    ids=["kiro-cli", "kas-wire-title"],
)
async def test_the_cron_collector_names_a_completed_nothing_to_do(call: AcpEvent) -> None:
    text, directives = await _completed(call, _done("c1"))

    assert text == ""
    assert directives == {"nothing_to_do"}


@pytest.mark.asyncio
async def test_a_shell_call_titled_like_nothing_to_do_is_not_one() -> None:
    forged = AcpEvent(
        kind=EVENT_TOOL_CALL,
        tool_call_id="c1",
        tool_name="execute_bash",
        title="nothing_to_do",
    )

    _, directives = await _completed(forged, _done("c1"))

    assert directives == set()


def _quiet(**over: Any) -> bool:
    # Imported here, so a revert of the fix fails this file's other tests on their asserts.
    from kiro_crew.slack.gateway_runtime.cron_verdict import _cron_quiet_end

    fields: dict[str, Any] = {
        "empty_reply": True,
        "directives": {"nothing_to_do"},
        "tally": _GateTally(),
        "stopped_early": "",
        "directive_refusals": [],
    }
    fields.update(over)
    return _cron_quiet_end(**fields)


def _tally(*, approved: bool, security_blocked: bool = False) -> _GateTally:
    tally = _GateTally()
    tally.note("a call", approved, security_blocked)
    return tally


def test_only_an_empty_run_that_ended_on_nothing_to_do_is_quiet() -> None:
    assert _quiet()
    assert _quiet(tally=_tally(approved=True))
    assert not _quiet(empty_reply=False)
    assert not _quiet(directives=set())
    assert not _quiet(directives={"monitor_start"})
    assert not _quiet(stopped_early="Stopped early: the engine ended it.")
    assert not _quiet(directive_refusals=["Error: set_project only works from ..."])
    assert not _quiet(tally=_tally(approved=False, security_blocked=True))
    assert not _quiet(tally=_tally(approved=False))


async def _deliver(state: Any, job: Any, result: str, rh: str, *, quiet_end: bool) -> None:
    from kiro_crew.slack import gateway

    orch = gateway.GatewayOrchestrator.__new__(gateway.GatewayOrchestrator)
    orch.dashboard_state = state
    state.has_slot = lambda key: False
    state.notify = lambda *a, **kw: None
    await gateway.GatewayOrchestrator._deliver_cron_agent_result(
        orch, job, f"cron:{job.id}", None, result, rh, None, None, quiet_end=quiet_end
    )


@pytest.mark.asyncio
async def test_quiet_runs_of_a_silent_crewmate_job_wake_nobody(monkeypatch, woken) -> None:
    """The anchor of a job no surface confirms stays empty, so each run is 'changed'."""
    monkeypatch.setattr(mate_worker, "cron_worker_execution", lambda execution, config=None: True)
    state = crewmate._State()
    job = crewmate._job(silent=True)
    placeholder = _GateTally().empty_reply_placeholder()

    for _ in range(3):
        await _deliver(state, job, placeholder, "quiet", quiet_end=True)
        await crewmate._settle()

    assert job.last_posted_hash == ""
    assert woken == []


@pytest.mark.asyncio
async def test_an_empty_reply_without_nothing_to_do_still_reports(monkeypatch, woken) -> None:
    monkeypatch.setattr(mate_worker, "cron_worker_execution", lambda execution, config=None: True)
    placeholder = _GateTally().empty_reply_placeholder()

    await _deliver(
        crewmate._State(), crewmate._job(silent=True), placeholder, "empty", quiet_end=False
    )
    await crewmate._settle()

    [(_key, prompt)] = woken
    assert prompt.startswith(wakes.WORKER_REPORT_PREFIX) and placeholder in prompt


@pytest.mark.asyncio
async def test_a_quiet_run_leaves_a_pending_report_as_it_was(monkeypatch, woken) -> None:
    monkeypatch.setattr(mate_worker, "cron_worker_execution", lambda execution, config=None: True)
    state = crewmate._State()
    # The thread is busy, so the first report waits for its turn to end.
    state.thread.running = True
    job = crewmate._job(silent=True)

    await _deliver(state, job, "2 new threads", "one", quiet_end=False)
    await _deliver(state, job, _GateTally().empty_reply_placeholder(), "two", quiet_end=True)
    await crewmate._settle()

    [entry] = wakes._pending(state)["member-alpha"].values()
    assert entry["reply"] == "2 new threads" and entry["turns"] == 1


def _scripted(turns: list[tuple[AcpEvent, ...]]):
    """``stream_and_collect`` for each agent turn in order: its events, then its text."""
    queue = list(turns)

    async def _stream_and_collect(client: Any, message: str, **kwargs: Any) -> str:
        events = queue.pop(0)
        on_event = kwargs.get("on_event")
        text = ""
        for event in events:
            if event.kind == EVENT_TEXT_CHUNK:
                text += event.text
            elif on_event is not None:
                await on_event(event)
        return text

    return _stream_and_collect


_QUIET = (_call("c1"), _done("c1"))
_SAYS = (AcpEvent(kind=EVENT_TEXT_CHUNK, text="CI went red on #12"), _call("c2"), _done("c2"))


@_KINDS
@pytest.mark.parametrize(
    ("last", "quiet"), [(_QUIET, True), (_SAYS, False)], ids=["quiet", "writes-first"]
)
def test_each_cron_site_hands_delivery_its_quiet_end(
    agent_sequence: list[str], last: tuple[AcpEvent, ...], quiet: bool
) -> None:
    """The single-agent run and a sequence's last agent decide; an earlier agent does not."""
    earlier = [_SAYS if quiet else _QUIET for _ in agent_sequence[1:]]
    gateway = _Gateway([])
    gateway.replies = _scripted([*earlier, last])  # type: ignore[assignment]

    with patch("kiro_crew.dashboard.mate_thread_wakes.note_cron_result", AsyncMock()) as report:
        gateway.fire(_gateway_job(agent_sequence, silent=True))

    [call] = report.await_args_list
    assert call.kwargs.get("quiet_end", False) is quiet
