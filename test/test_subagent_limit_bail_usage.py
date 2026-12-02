"""A sub-agent run stopped at a limit records the credits its cancelled prompt reports.

At the turn limit and the child-escalation limit the run answers the request that crossed
it, cancels the prompt and reads the same stream to its end. A terminal the backend sent
with billing is settled into the run's credits and written as one usage row; every other
ending (a cancel that is not acked, the transport's ``cancel_unacked`` terminal or grace
error, no terminal, no billing) writes no row and settles from the provider's live stats.
The error, its failed count, its tombstone and the run's single prompt hold on every path,
and the prompt's Stop hooks fire once when its read reaches an end, as for a stopped prompt.
All in-process against a fake provider; nothing reaches a network. The rules are the
"sub-agent stopped at a limit records its prompt's credits" entry in ``docs/decisions/``.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, PropertyMock, call, patch

import pytest
from subagent_helpers import _mock_sessions

from kiro_crew import tool_permission
from kiro_crew.acp.transport_errors import AcpError
from kiro_crew.acp.types import AcpPromptStats, TurnUsage
from kiro_crew.agent_sdk.drivers.acp_vocab import STOP_REASON_CANCEL_UNACKED
from kiro_crew.execution_context import execution_for_store
from kiro_crew.hooks import HOOK_EVENT_STOP, TOOL_ALLOW, ToolHookResult
from kiro_crew.providers.base import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    LLMEvent,
)
from kiro_crew.recovery.ladder import InfraError
from kiro_crew.slack.gateway import _compose_subagent_completion
from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.testing.wait import async_wait_until, default_timeout

# ``spawn`` refuses while the host looks short of memory, the runner's state, not this test's.
pytestmark = pytest.mark.usefixtures("healthy_host_memory")

AGENT_ID = "limit01"
#: Bound on every wait below; each one ends on an event, never on the clock.
_SETTLE_SECS = default_timeout()
#: What the live prompt's provider stats read when no terminal reports a value.
_LIVE_STATS_CREDITS = 0.25
#: What the backend's terminal reports for the cancelled prompt (the issue's reproduction).
_TERMINAL_CREDITS = 1.46
#: An ``after_cancel`` item that holds the prompt open until the test ends the run.
_HOLD = "hold"


@pytest.fixture(autouse=True)
def _close_subagent_managers(close_subagent_managers):
    """Every manager built here is closed at teardown; the body is in ``conftest``."""


@pytest.fixture(autouse=True)
def _pinned_data_home(tmp_path, _floor_monkeypatch):
    """Each test reads and writes only under its own tmp_path."""
    for var, sub in (("KIROCREW_HOME", "home"), ("KIROCREW_WORKSPACE", "workspace")):
        path = tmp_path / sub
        path.mkdir()
        _floor_monkeypatch.setenv(var, str(path))


def _request(request_id: int, *, child: bool = False) -> LLMEvent:
    command = f"echo {request_id}"
    return LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title=command,
        request_id=request_id,
        tool_name="execute_bash",
        is_shell=True,
        shell_classified=True,
        raw_params_trusted=True,
        raw_tool_params={"command": command},
        sub_session_id="child-a" if child else None,
    )


def _terminal(stop_reason: str, credits: float = 0.0, cost_usd: float = 0.0) -> LLMEvent:
    usage = TurnUsage(credits=credits, cost_usd=cost_usd)
    return LLMEvent(kind=EVENT_COMPLETE, stop_reason=stop_reason, usage=usage)


def _text(text: str) -> LLMEvent:
    return LLMEvent(kind=EVENT_TEXT_CHUNK, text=text)


class _Backend:
    """One prompt: *before* in turn (each permission request once the run answers it);
    then, once the run cancels, *after_cancel* (events, an exception to raise, a callable
    that builds one, or ``_HOLD``). The log names every item the run read after the cancel."""

    def __init__(self, provider: MagicMock, before: list[LLMEvent], after_cancel: list) -> None:
        self.provider = provider
        self.before = before
        self.after_cancel = after_cancel
        self.cancel_outcome = "acked"
        self.log: list[str] = []
        self._cancelled = asyncio.Event()
        self._answered: dict[int, asyncio.Event] = {}

    def _answer_of(self, request_id: object) -> asyncio.Event:
        return self._answered.setdefault(int(request_id), asyncio.Event())  # type: ignore[call-overload]

    async def approve_tool(self, request_id: object) -> bool:
        self.log.append(f"approve:{request_id}")
        self._answer_of(request_id).set()
        return True

    async def reject_tool(self, request_id: object) -> None:
        self.log.append(f"reject:{request_id}")
        self._answer_of(request_id).set()

    async def cancel(self, *, wait_ack_timeout: float = 0.0) -> str:
        self.log.append(f"cancel:{float(wait_ack_timeout)}")
        self._cancelled.set()
        return self.cancel_outcome

    async def stream(self, *_a: object, **_kw: object):  # type: ignore[no-untyped-def]
        self.log.append("prompt")
        try:
            async for event in self._prompt():
                yield event
        finally:
            self.log.append("closed")

    async def _prompt(self):  # type: ignore[no-untyped-def]
        # What the provider's live stats read for this prompt before its terminal.
        self.provider.last_prompt_stats = AcpPromptStats(credits=_LIVE_STATS_CREDITS)
        for event in self.before:
            yield event
            if event.kind == EVENT_PERMISSION_REQUEST:
                await asyncio.wait_for(self._answer_of(event.request_id).wait(), _SETTLE_SECS)
        # A backend goes on only once the run tells it to stop the prompt.
        await asyncio.wait_for(self._cancelled.wait(), _SETTLE_SECS)
        for item in self.after_cancel:
            if item == _HOLD:
                self.log.append("held")
                try:
                    await asyncio.wait_for(asyncio.Event().wait(), _SETTLE_SECS)
                except asyncio.CancelledError:
                    self.log.append("hold-cancelled")
                    raise
            elif callable(item):
                self.log.append("raised")
                raise item()
            else:
                self.log.append(f"sent:{item.kind}")
                yield item
        self.log.append("ended")


class _Run:
    """A sub-agent whose grants approve every request, with *turn_limit* as its limit."""

    def __init__(self, before: list[LLMEvent], after_cancel: list, *, turn_limit: int = 1):
        provider = MagicMock()
        provider.context_usage_pct = lambda: 0.0
        provider.last_prompt_stats = AcpPromptStats()
        provider.last_infra_error = None
        provider.supports_steer = False
        self.backend = _Backend(provider, before, after_cancel)
        provider.stream = MagicMock(side_effect=lambda *a, **kw: self.backend.stream())
        provider.approve_tool = AsyncMock(side_effect=self.backend.approve_tool)
        provider.reject_tool = AsyncMock(side_effect=self.backend.reject_tool)
        provider.cancel = AsyncMock(side_effect=self.backend.cancel)
        self.provider = provider

        sessions = _mock_sessions()
        sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
        sessions.get_approval_policy = MagicMock(return_value="auto")
        ctx = MagicMock()
        ctx.build_message = MagicMock(return_value=("msg", None))
        ctx.hooks.on_tool_call = MagicMock(return_value=ToolHookResult(action=TOOL_ALLOW))
        ctx.hooks.auto_approve_subagent_spawn = True
        #: The ``subagent_done`` payloads a run through ``spawn`` broadcasts.
        self.done_frames: list[dict] = []

        async def _on_event(kind: str, _info: object, extra: dict) -> None:
            if kind == "subagent_done":
                self.done_frames.append(extra)

        self.manager = SubagentManager(
            sessions=sessions,
            ctx_builder=ctx,
            default_turn_limit=turn_limit,
            on_event=_on_event,
            on_done=AsyncMock(),
        )
        self.info = SubagentInfo(
            execution_context=execution_for_store(""),
            id=AGENT_ID,
            task="run eight commands",
            parent_session_key="dashboard:chat-7",
        )
        self.manager._agents[AGENT_ID] = self.info
        self.manager._log_spawned(self.info)
        self.persist = AsyncMock()
        self.tombstones: list[tuple[str, float]] = []
        self.stats = MagicMock()
        self.sel = MagicMock()

    def _patches(self) -> ExitStack:
        stack = ExitStack()
        stack.enter_context(patch("kiro_crew.subagent.Stats", self.stats))
        stack.enter_context(patch("kiro_crew.subagent.sel", self.sel))
        stack.enter_context(
            patch("kiro_crew.dashboard.handlers.usage.persist_token_record_async", self.persist)
        )
        stack.enter_context(
            patch(
                "kiro_crew.dashboard.handlers.usage.read_context_tokens",
                MagicMock(return_value=(0, 0)),
            )
        )
        stack.enter_context(
            patch.object(
                self.manager,
                "_write_tombstone",
                side_effect=lambda run, cause: self.tombstones.append((cause, run.credits)),
            )
        )
        return stack

    async def run(self) -> None:
        with self._patches():
            await asyncio.wait_for(
                self.manager._run_inner(self.info, f"subagent:{AGENT_ID}"), _SETTLE_SECS
            )
            await asyncio.wait_for(asyncio.gather(*self.manager._report_tasks), _SETTLE_SECS)

    def rows(self) -> list[float]:
        """The credits of every usage row the run handed to the writer."""
        return [c.args[2].usage.credits for c in self.persist.await_args_list]

    def prompts(self) -> int:
        return self.backend.log.count("prompt")

    def failed_count(self) -> int:
        return self.stats.return_value.inc_subagent_failed.call_count

    def bail_causes(self, request_id: int) -> list[object]:
        """The audited refusal cause of every answer to *request_id*."""
        calls = self.sel.return_value.log_tool_invocation.call_args_list
        return [c.kwargs.get("error") for c in calls if c.kwargs.get("request_id") == request_id]

    def after_cancel_log(self) -> list[str]:
        """What the run read after its cancel, up to the stream's end."""
        log = self.backend.log
        return [entry for entry in log[log.index("cancel:0.0") + 1 :] if entry != "closed"]

    def stops(self) -> int:
        """How often the run fired Stop."""
        calls = self.manager.hook_store.fire.await_args_list
        return sum(1 for c in calls if c.args[0] == HOOK_EVENT_STOP)

    def watch_stop(self, result: object = ()) -> None:
        """Give the run a hook store whose Stop answers *result*."""

        async def _fire(event: str, *_a: object, **_kw: object) -> object:
            return list(result) if event == HOOK_EVENT_STOP else []  # type: ignore[call-overload]

        self.manager.hook_store = MagicMock()
        self.manager.hook_store.fire = AsyncMock(side_effect=_fire)


@pytest.mark.asyncio
async def test_a_billed_terminal_after_the_turn_limit_writes_its_one_usage_row():
    """The terminal's 1.46 credits, not the live stats' 0.25, reach the row, the run's
    total and the tombstone."""
    run = _Run([_request(1), _request(2)], [_terminal("cancelled", _TERMINAL_CREDITS)])
    await run.run()

    assert run.rows() == [pytest.approx(_TERMINAL_CREDITS)]
    assert run.info.credits == pytest.approx(_TERMINAL_CREDITS)
    assert run.backend.log[:4] == ["prompt", "approve:1", "reject:2", "cancel:0.0"]
    assert run.after_cancel_log() == [f"sent:{EVENT_COMPLETE}", "ended"]
    assert run.provider.cancel.await_args_list == [call(wait_ack_timeout=0)]
    assert run.info.error == "turn_limit:1"
    assert run.failed_count() == 1
    assert run.tombstones == [("turn_limit", pytest.approx(_TERMINAL_CREDITS))]
    assert run.prompts() == 1


@pytest.mark.asyncio
async def test_the_done_frame_and_notice_of_a_spawned_run_carry_the_terminals_credits():
    run = _Run([_request(1), _request(2)], [_terminal("cancelled", _TERMINAL_CREDITS)])
    with run._patches():
        info = run.manager.spawn("run eight commands")
        assert info is not None
        await asyncio.wait_for(run.manager._tasks[info.id], _SETTLE_SECS)
        await asyncio.wait_for(asyncio.gather(*run.manager._report_tasks), _SETTLE_SECS)

    assert info.error == "turn_limit:1"
    assert [frame["credits"] for frame in run.done_frames] == [pytest.approx(_TERMINAL_CREDITS)]
    assert run.rows() == [pytest.approx(_TERMINAL_CREDITS)]
    assert run.failed_count() == 1
    # The parent's failed notice, composed from this run's own record.
    report = _compose_subagent_completion(info, _flush_only=False)
    assert report.status == "failed"
    assert "1.46" in report.usage


@pytest.mark.asyncio
async def test_a_dollar_billed_terminal_writes_its_row_too():
    run = _Run([_request(1), _request(2)], [_terminal("cancelled", cost_usd=0.0123)])
    await run.run()

    assert [c.args[2].usage.cost_usd for c in run.persist.await_args_list] == [
        pytest.approx(0.0123)
    ]
    assert run.info.cost_usd == pytest.approx(0.0123)


@pytest.mark.asyncio
async def test_a_request_after_the_limit_is_rejected_with_the_limits_bail():
    run = _Run(
        [_request(1), _request(2)],
        [_request(3), _request(4, child=True), _terminal("cancelled", _TERMINAL_CREDITS)],
    )
    await run.run()

    assert [entry for entry in run.backend.log if entry.startswith(("approve", "reject"))] == [
        "approve:1",
        "reject:2",
        "reject:3",
        "reject:4",
    ]
    assert run.bail_causes(3) == ["turn_limit"]
    assert run.bail_causes(4) == ["turn_limit"]
    assert run.info.turns == 2, "a request after the limit is not counted"
    assert run.rows() == [pytest.approx(_TERMINAL_CREDITS)]


@pytest.mark.asyncio
async def test_a_refusal_that_fails_after_the_limit_does_not_stop_the_read(monkeypatch):
    real_bail = tool_permission.bail
    raised: list[object] = []

    async def _bail(ask: tool_permission.Ask, policy: object, why: str) -> object:
        if ask.request_id == 3:
            raised.append(ask.request_id)
            raise RuntimeError("the wire refused the answer")
        return await real_bail(ask, policy, why)  # type: ignore[arg-type]

    monkeypatch.setattr(tool_permission, "bail", _bail)
    run = _Run([_request(1), _request(2)], [_request(3), _terminal("cancelled", _TERMINAL_CREDITS)])
    await run.run()

    assert run.after_cancel_log() == [
        f"sent:{EVENT_PERMISSION_REQUEST}",
        f"sent:{EVENT_COMPLETE}",
        "ended",
    ]
    assert raised == [3], "the refusal of request 3 raised"
    assert run.rows() == [pytest.approx(_TERMINAL_CREDITS)]


@pytest.mark.asyncio
async def test_text_after_the_cancel_leaves_the_partial_result():
    run = _Run(
        [_text("first part"), _request(1), _request(2)],
        [_text(" after the cancel"), _terminal("cancelled", _TERMINAL_CREDITS)],
    )
    await run.run()

    assert run.info.result == "first part"
    assert run.rows() == [pytest.approx(_TERMINAL_CREDITS)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "after_cancel, read",
    [
        pytest.param(
            [_terminal(STOP_REASON_CANCEL_UNACKED, 0.5)],
            [f"sent:{EVENT_COMPLETE}", "ended"],
            id="cancel-unacked",
        ),
        pytest.param(
            [lambda: AcpError("Cancel grace window exceeded; agent unresponsive")],
            ["raised"],
            id="grace-error",
        ),
        pytest.param(
            [lambda: AcpError("temporarily unavailable", transient=True)],
            ["raised"],
            id="transient-error",
        ),
        pytest.param(
            [_terminal("cancelled")], [f"sent:{EVENT_COMPLETE}", "ended"], id="no-billing"
        ),
        pytest.param([], ["ended"], id="no-terminal"),
    ],
)
async def test_an_ending_with_no_reported_value_writes_no_row(after_cancel, read):
    run = _Run([_request(1), _request(2)], after_cancel)
    run.watch_stop()
    await run.run()

    assert run.provider.cancel.await_args_list == [call(wait_ack_timeout=0)]
    assert run.after_cancel_log() == read, "the run read the prompt to this ending"
    assert run.rows() == []
    assert run.info.credits == pytest.approx(_LIVE_STATS_CREDITS)
    assert run.info.error == "turn_limit:1"
    assert run.failed_count() == 1
    assert run.tombstones == [("turn_limit", pytest.approx(_LIVE_STATS_CREDITS))]
    # Stop fires once when the read reaches an end, and not for a read that fails.
    assert run.stops() == (0 if read == ["raised"] else 1)
    assert run.prompts() == 1, "no retry after the limit"


@pytest.mark.asyncio
async def test_a_terminal_followed_by_a_failed_read_is_still_recorded():
    run = _Run(
        [_request(1), _request(2)],
        [_terminal("cancelled", _TERMINAL_CREDITS), lambda: AcpError("stream cleanup failed")],
    )
    run.watch_stop()
    await run.run()

    assert run.after_cancel_log() == [f"sent:{EVENT_COMPLETE}", "raised"]
    assert run.rows() == [pytest.approx(_TERMINAL_CREDITS)]
    assert run.info.credits == pytest.approx(_TERMINAL_CREDITS)
    assert run.tombstones == [("turn_limit", pytest.approx(_TERMINAL_CREDITS))]
    assert run.stops() == 0


@pytest.mark.asyncio
async def test_a_stop_hook_that_fails_is_not_fired_again():
    reads: list[str] = []

    class _BrokenResult:
        @property
        def exit_code(self) -> int:
            reads.append("exit_code")
            raise RuntimeError("a malformed hook result")

    run = _Run([_request(1), _request(2)], [_terminal("cancelled", _TERMINAL_CREDITS)])
    run.watch_stop([_BrokenResult()])
    await run.run()

    assert reads == ["exit_code"], "the run read the broken hook result once"
    assert run.stops() == 1
    assert run.rows() == [pytest.approx(_TERMINAL_CREDITS)]
    assert run.info.credits == pytest.approx(_TERMINAL_CREDITS)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["no_turn", "error", "raises"])
async def test_a_cancel_that_is_not_acked_reads_nothing_more(outcome):
    run = _Run([_request(1), _request(2)], [_request(3), _terminal("cancelled", _TERMINAL_CREDITS)])
    if outcome == "raises":
        # The backend would go on, so a run that read on regardless would see request 3.
        run.backend._cancelled.set()
        run.provider.cancel = AsyncMock(side_effect=RuntimeError("the cancel failed"))
    else:
        run.backend.cancel_outcome = outcome
    run.watch_stop()
    await run.run()

    assert run.provider.cancel.await_args_list == [call(wait_ack_timeout=0)]
    assert [e for e in run.backend.log if not e.startswith(("cancel", "closed"))] == [
        "prompt",
        "approve:1",
        "reject:2",
    ]
    assert run.rows() == []
    assert run.info.credits == pytest.approx(_LIVE_STATS_CREDITS)
    assert run.info.error == "turn_limit:1"
    assert run.failed_count() == 1
    assert run.tombstones == [("turn_limit", pytest.approx(_LIVE_STATS_CREDITS))]
    assert run.stops() == 0
    assert run.prompts() == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_reason", ["end_turn", "cancelled"])
async def test_a_stop_hook_fires_once_and_cannot_continue_the_prompt(stop_reason):
    run = _Run([_request(1), _request(2)], [_terminal(stop_reason, _TERMINAL_CREDITS)])
    block = json.dumps({"decision": "block", "reason": "keep going"})
    run.watch_stop([SimpleNamespace(exit_code=0, stdout=block)])
    await run.run()

    assert run.stops() == 1, "Stop fires for the limit's prompt"
    assert run.prompts() == 1, "and cannot continue it"
    assert run.info.error == "turn_limit:1"
    assert run.rows() == [pytest.approx(_TERMINAL_CREDITS)]


@pytest.mark.asyncio
async def test_a_billed_terminal_is_kept_when_its_stop_hook_is_cut():
    """A cancellation of the run while the prompt's Stop hook runs still writes the row
    for the terminal that already arrived."""
    run = _Run([_request(1), _request(2)], [_terminal("cancelled", _TERMINAL_CREDITS)])
    hook_entered = asyncio.Event()

    async def _fire(event: str, *_a: object, **_kw: object) -> list:
        if event == HOOK_EVENT_STOP:
            hook_entered.set()
            await asyncio.wait_for(asyncio.Event().wait(), _SETTLE_SECS)
        return []

    run.manager.hook_store = MagicMock()
    run.manager.hook_store.fire = AsyncMock(side_effect=_fire)
    with run._patches():
        task = asyncio.ensure_future(run.manager._run_inner(run.info, f"subagent:{AGENT_ID}"))
        await asyncio.wait_for(hook_entered.wait(), _SETTLE_SECS)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, _SETTLE_SECS)
        await asyncio.wait_for(asyncio.gather(*run.manager._report_tasks), _SETTLE_SECS)

    assert run.rows() == [pytest.approx(_TERMINAL_CREDITS)]
    assert run.info.credits == pytest.approx(_TERMINAL_CREDITS)
    assert run.info.error == "turn_limit:1"
    assert run.tombstones == [("turn_limit", pytest.approx(_TERMINAL_CREDITS))]


@pytest.mark.asyncio
async def test_a_cancel_of_a_spawned_run_while_the_terminal_is_awaited_keeps_its_ending():
    """The cancel reaches ``_run``'s own arms, which leave a recorded limit ending alone."""
    run = _Run([_request(1), _request(2)], [_HOLD])
    run.watch_stop()
    with run._patches():
        info = run.manager.spawn("run eight commands")
        assert info is not None
        task = run.manager._tasks[info.id]
        await async_wait_until(
            lambda: "held" in run.backend.log,
            timeout=default_timeout(),
            describe=lambda: f"the prompt never reached its hold: {run.backend.log}",
        )
        task.cancel()
        await asyncio.wait({task}, timeout=default_timeout())
        await asyncio.wait_for(asyncio.gather(*run.manager._report_tasks), _SETTLE_SECS)

    assert task.done()
    assert "hold-cancelled" in run.backend.log, "the cancel, not the hold's own bound, ended it"
    assert info.error == "turn_limit:1"
    assert run.rows() == []
    assert info.credits == pytest.approx(_LIVE_STATS_CREDITS)
    assert run.failed_count() == 1
    assert run.tombstones == [("turn_limit", pytest.approx(_LIVE_STATS_CREDITS))]
    assert run.prompts() == 1
    assert run.stops() == 0, "a cancellation of the run skips the Stop hooks"
    assert len(run.done_frames) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["stop-recovery", "infra-retry", "refusal-resume"])
async def test_no_recovery_path_sends_a_second_prompt(path, monkeypatch):
    """Each path would re-admit the prompt without the limit's guard."""
    terminal = "end_turn" if path == "infra-retry" else "cancelled"
    run = _Run([_request(1), _request(2)], [_terminal(terminal, _TERMINAL_CREDITS)])
    stop_recovery = AsyncMock(return_value="continue")
    infra_retry = AsyncMock(return_value="continue")
    monkeypatch.setattr(run.manager, "_yield_for_stop_recovery", stop_recovery)
    monkeypatch.setattr(run.manager, "_yield_for_infra_retry", infra_retry)
    if path == "stop-recovery":
        monkeypatch.setattr(run.manager, "_stop_recovery_wanted", lambda _info, _stop: True)
    elif path == "infra-retry":
        run.provider.last_infra_error = InfraError(error_class="capacity")
    else:
        real_settle = tool_permission.settle

        async def _refuse_first(ask: tool_permission.Ask, policy: object) -> object:
            if ask.request_id != 1:
                return await real_settle(ask, policy)  # type: ignore[arg-type]
            await ask.wire.client.reject_tool(ask.request_id)  # type: ignore[attr-defined]
            return tool_permission.Settled(
                outcome="refused", rung="policy", by="host", cause="policy", reason="not here"
            )

        monkeypatch.setattr(tool_permission, "settle", _refuse_first)
    await run.run()

    assert run.prompts() == 1
    stop_recovery.assert_not_awaited()
    infra_retry.assert_not_awaited()
    assert run.info.error == "turn_limit:1"
    assert run.rows() == [pytest.approx(_TERMINAL_CREDITS)]


@pytest.mark.asyncio
async def test_the_child_escalation_limit_takes_the_same_path():
    # One turn of the run's own, then child escalations past max(turn_limit * 3, 60).
    children = [_request(100 + index, child=True) for index in range(61)]
    run = _Run(
        [_request(1), *children],
        [_request(200, child=True), _terminal("cancelled", _TERMINAL_CREDITS)],
    )
    run.watch_stop()
    await run.run()

    assert run.backend.log[-7:] == [
        "reject:160",
        "cancel:0.0",
        f"sent:{EVENT_PERMISSION_REQUEST}",
        "reject:200",
        f"sent:{EVENT_COMPLETE}",
        "ended",
        "closed",
    ]
    assert run.bail_causes(200) == ["child_escalation_limit"]
    assert run.info.error == "child_escalation_limit:60"
    assert run.rows() == [pytest.approx(_TERMINAL_CREDITS)]
    assert run.info.credits == pytest.approx(_TERMINAL_CREDITS)
    assert run.failed_count() == 1
    assert run.tombstones == [("child_escalation_limit", pytest.approx(_TERMINAL_CREDITS))]
    assert run.prompts() == 1
    assert run.stops() == 1


@pytest.mark.asyncio
async def test_a_run_cut_inside_its_loop_releases_its_stream():
    """The loop alone holds the stream: a run cut while it waits on an approval lets the
    stream close while the cut is still held, as an unnamed iterator does."""
    run = _Run([_request(1), _request(2)], [])

    async def _slow_approve(*_a: object, **_kw: object) -> bool:
        run.backend.log.append("asked")
        await asyncio.wait_for(asyncio.Event().wait(), _SETTLE_SECS)
        return True

    run.provider.approve_tool = AsyncMock(side_effect=_slow_approve)
    with run._patches():
        task = asyncio.ensure_future(run.manager._run_inner(run.info, f"subagent:{AGENT_ID}"))
        await async_wait_until(
            lambda: "asked" in run.backend.log,
            timeout=default_timeout(),
            describe=lambda: f"the run never asked: {run.backend.log}",
        )
        task.cancel()
        await asyncio.wait({task}, timeout=default_timeout())
        assert task.cancelled()
        await async_wait_until(
            lambda: "closed" in run.backend.log,
            timeout=default_timeout(),
            describe=lambda: f"the stream stayed open: {run.backend.log}",
        )


@pytest.mark.asyncio
async def test_a_run_cut_inside_a_refusal_after_the_limit_releases_its_stream():
    run = _Run([_request(1), _request(2)], [_request(3), _terminal("cancelled", _TERMINAL_CREDITS)])
    reject = run.provider.reject_tool.side_effect

    async def _slow_reject(request_id: object) -> None:
        if request_id != 3:
            return await reject(request_id)
        run.backend.log.append("rejecting:3")
        await asyncio.wait_for(asyncio.Event().wait(), _SETTLE_SECS)

    run.provider.reject_tool = AsyncMock(side_effect=_slow_reject)
    with run._patches():
        task = asyncio.ensure_future(run.manager._run_inner(run.info, f"subagent:{AGENT_ID}"))
        await async_wait_until(
            lambda: "rejecting:3" in run.backend.log,
            timeout=default_timeout(),
            describe=lambda: f"the run never refused request 3: {run.backend.log}",
        )
        task.cancel()
        await asyncio.wait({task}, timeout=default_timeout())
        assert task.cancelled()
        await async_wait_until(
            lambda: "closed" in run.backend.log,
            timeout=default_timeout(),
            describe=lambda: f"the stream stayed open: {run.backend.log}",
        )
    assert run.tombstones == [("turn_limit", pytest.approx(_LIVE_STATS_CREDITS))]


@pytest.mark.asyncio
@pytest.mark.parametrize("held", ["stop-recovery", "refusal-resume", "host-refusal"])
async def test_a_completion_held_back_before_the_limit_is_not_resumed(held, monkeypatch):
    """A completion this attempt held back for recovery or a refusal resume, followed by
    the request that crosses the limit, sends no second prompt."""
    run = _Run(
        [_request(1), _terminal("cancelled"), _request(2)],
        [_terminal("cancelled", _TERMINAL_CREDITS)],
    )
    stop_recovery = AsyncMock(return_value="continue")
    monkeypatch.setattr(run.manager, "_yield_for_stop_recovery", stop_recovery)
    # Each read of the transport's refusal record: whether the run had cancelled by then.
    reads: list[bool] = []
    if held == "stop-recovery":
        monkeypatch.setattr(run.manager, "_stop_recovery_wanted", lambda _info, _stop: True)
    elif held == "host-refusal":
        # A refusal the transport made itself and no steer delivered.
        def _record() -> tuple[tuple[str, str, str], ...]:
            reads.append("cancel:0.0" in run.backend.log)
            return (("echo 1", "not here", "policy"),)

        type(run.provider).undelivered_host_refusals = PropertyMock(side_effect=_record)
    else:
        real_settle = tool_permission.settle

        async def _refuse_first(ask: tool_permission.Ask, policy: object) -> object:
            if ask.request_id != 1:
                return await real_settle(ask, policy)  # type: ignore[arg-type]
            await ask.wire.client.reject_tool(ask.request_id)  # type: ignore[attr-defined]
            return tool_permission.Settled(
                outcome="refused", rung="policy", by="host", cause="policy", reason="not here"
            )

        monkeypatch.setattr(tool_permission, "settle", _refuse_first)
    run.watch_stop()
    await run.run()

    assert run.prompts() == 1
    stop_recovery.assert_not_awaited()
    assert run.info.error == "turn_limit:1"
    assert run.rows() == [pytest.approx(_TERMINAL_CREDITS)]
    assert run.info.credits == pytest.approx(_TERMINAL_CREDITS)
    assert run.stops() == 1
    if held == "host-refusal":
        assert "cancel:0.0" in run.backend.log, "the probe's marker is in the log"
        assert reads == [False], "read once, before the limit's cancel"


@pytest.mark.asyncio
async def test_stop_reads_the_terminal_after_the_limit_not_one_held_before(monkeypatch):
    from kiro_crew.subagent_manager import stop_hooks

    ended_ok: list[object] = []

    async def _spy(*_a: object, **kw: object) -> None:
        ended_ok.append(kw["ended_ok"])
        return None

    monkeypatch.setattr(stop_hooks, "child_stop_continuation", _spy)
    run = _Run(
        [_request(1), _terminal("end_turn"), _request(2)],
        [_terminal("cancelled", _TERMINAL_CREDITS)],
    )
    run.watch_stop()
    await run.run()

    assert ended_ok == [False], "Stop judges the cancelled terminal, not the earlier end_turn"
    assert run.rows() == [pytest.approx(_TERMINAL_CREDITS)]


@pytest.mark.asyncio
async def test_the_first_terminal_after_the_cancel_is_the_one_recorded(monkeypatch):
    from kiro_crew.subagent_manager import stop_hooks

    ended_ok: list[object] = []

    async def _spy(*_a: object, **kw: object) -> None:
        ended_ok.append(kw["ended_ok"])
        return None

    monkeypatch.setattr(stop_hooks, "child_stop_continuation", _spy)
    run = _Run(
        [_request(1), _request(2)],
        [_terminal("cancelled", _TERMINAL_CREDITS), _terminal("end_turn", 9.0)],
    )
    run.watch_stop()
    await run.run()

    assert run.rows() == [pytest.approx(_TERMINAL_CREDITS)]
    assert run.info.credits == pytest.approx(_TERMINAL_CREDITS)
    assert ended_ok == [False], "Stop is handed the same first terminal"
