"""A sub-agent prompt that its run continues in place still writes its usage row.

``_run_inner_impl`` writes one usage row per prompt the child answers. A prompt
held back and continued on the same session (a tool stall recovered in place, a
call the MCP gateway refused for capacity, a turn the backend ended on a host
refusal) is settled into the run's credits, so it must leave its own row too: the
row is what the Usage page, the spend sums and the per-turn metrics read. These
run the real ``SubagentManager._run_inner`` against a scripted provider and count
the rows handed to ``persist_token_record_async``.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from subagent_helpers import _mock_ctx_builder_auto_spawn, _mock_sessions

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.acp.types_stop import STOP_RECOVERY_MAX_RETRIES
from kiro_crew.constants import DENY_CAUSE_POLICY
from kiro_crew.execution_context import execution_for_store
from kiro_crew.recovery.ladder import InfraError

pytestmark = pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")

STALL = "error: tool stall"


async def _run(
    ends: list[str],
    *,
    capacity_first: bool = False,
    refused_first: bool = False,
    infra_retry: AsyncMock | None = None,
    rows: list | None = None,
):
    """Run one child whose n-th prompt ends with ``ends[n]``.

    ``infra_retry`` stands in for the capacity re-admission; ``rows`` collects the
    completions a usage row was written for. Returns the prompts sent, those rows
    and the finished run.
    """
    from kiro_crew.subagent import SubagentInfo, SubagentManager

    prompts: list[str] = []
    provider = AsyncMock()
    provider.context_usage_pct = lambda: 0.0
    provider.last_infra_error = None
    provider.undelivered_host_refusals = ()

    async def _stream(msg, *_a, **_kw):
        prompts.append(msg)
        first = len(prompts) == 1
        provider.last_infra_error = (
            InfraError(error_class="capacity") if capacity_first and first else None
        )
        provider.undelivered_host_refusals = (
            (("shell: rm -rf build", "not allowed here", DENY_CAUSE_POLICY),)
            if refused_first and first
            else ()
        )
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text=f"step {len(prompts)}. ")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason=ends[len(prompts) - 1])

    provider.stream = MagicMock(side_effect=_stream)
    sessions = _mock_sessions()
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    ctx = _mock_ctx_builder_auto_spawn()
    ctx.hooks.auto_approve_subagent_tools = True
    manager = SubagentManager(sessions=sessions, ctx_builder=ctx)

    async def _recover(run, _event):
        run._stop_recovery_used += 1
        return "continue the work"

    manager._yield_for_stop_recovery = AsyncMock(side_effect=_recover)
    manager._yield_for_infra_retry = infra_retry or AsyncMock(
        return_value="re-issue the refused call"
    )
    manager.hook_store = None
    info = SubagentInfo(
        execution_context=execution_for_store(""),
        id="s01",
        task="do the work",
        parent_session_key="dashboard:parent",
    )
    manager._log_spawned(info)
    config = SimpleNamespace(agent=SimpleNamespace(max_stop_hook_nudges=100))
    rows = [] if rows is None else rows

    async def _row(_key, _model, completion, *_a, **_kw):
        rows.append(completion)

    with (
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
        patch("kiro_crew.config.KiroCrewConfig.load", return_value=config),
        patch(
            "kiro_crew.dashboard.handlers.usage.persist_token_record_async",
            new=AsyncMock(side_effect=_row),
        ),
    ):
        try:
            await manager._run_inner(info, "subagent:s01")
        finally:
            await asyncio.gather(*list(manager._report_tasks), return_exceptions=True)
    return prompts, rows, info


def _one_row_per_prompt(prompts: list[str], rows: list, ends: list[str]) -> None:
    assert len(rows) == len(prompts), f"{len(prompts)} answered prompts, {len(rows)} usage rows"
    assert len({id(row) for row in rows}) == len(rows), "a prompt was recorded twice"
    assert sorted(row.stop_reason for row in rows) == sorted(ends[: len(prompts)])


@pytest.mark.asyncio
@pytest.mark.parametrize("stalls", sorted({1, STOP_RECOVERY_MAX_RETRIES}))
async def test_a_prompt_recovered_from_a_stall_writes_its_row(stalls):
    ends = [STALL] * stalls + ["end_turn"]
    prompts, rows, info = await _run(ends)

    assert len(prompts) == stalls + 1 and info.done and not info.error
    _one_row_per_prompt(prompts, rows, ends)


@pytest.mark.asyncio
async def test_a_prompt_withheld_for_a_capacity_refusal_writes_its_row():
    ends = ["end_turn", "end_turn"]
    prompts, rows, _info = await _run(ends, capacity_first=True)

    assert len(prompts) == 2
    _one_row_per_prompt(prompts, rows, ends)


@pytest.mark.asyncio
async def test_a_turn_resumed_after_a_host_refusal_writes_its_row():
    ends = ["cancelled", "end_turn"]
    prompts, rows, _info = await _run(ends, refused_first=True)

    assert len(prompts) == 2 and "refused" in prompts[1]
    _one_row_per_prompt(prompts, rows, ends)


@pytest.mark.asyncio
async def test_a_stall_that_surfaces_is_recorded_once():
    # One stall past the recovery budget ends the run: its prompt keeps the single ending row.
    ends = [STALL] * (STOP_RECOVERY_MAX_RETRIES + 1)
    prompts, rows, info = await _run(ends)

    assert len(prompts) == STOP_RECOVERY_MAX_RETRIES + 1 and info.error
    _one_row_per_prompt(prompts, rows, ends)


@pytest.mark.asyncio
async def test_a_withheld_completion_that_surfaces_is_recorded_once():
    # Re-admission refused: the withheld completion becomes the run's ending.
    ends = ["end_turn"]
    prompts, rows, _info = await _run(
        ends, capacity_first=True, infra_retry=AsyncMock(return_value=None)
    )

    assert len(prompts) == 1
    _one_row_per_prompt(prompts, rows, ends)


@pytest.mark.asyncio
async def test_a_withheld_prompt_keeps_its_row_when_the_wait_is_cancelled():
    # A stop cuts the capacity wait: the prompt it billed still has its row.
    rows: list = []
    with pytest.raises(asyncio.CancelledError):
        await _run(
            ["end_turn", "end_turn"],
            capacity_first=True,
            infra_retry=AsyncMock(side_effect=asyncio.CancelledError),
            rows=rows,
        )

    assert [row.stop_reason for row in rows] == ["end_turn"]


@pytest.mark.asyncio
async def test_a_run_that_ends_at_once_writes_one_row():
    ends = ["end_turn"]
    prompts, rows, _info = await _run(ends)

    assert len(prompts) == 1
    _one_row_per_prompt(prompts, rows, ends)
