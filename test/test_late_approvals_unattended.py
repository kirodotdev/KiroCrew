"""A scheduled job's and a task step's approval card stays open while the turn goes on.

Each surface runs its own turn loop here (``stream_and_collect``,
``_cron_stream_with_posttoken_resume``, ``task_executor.execute_task``) with a scripted
provider; the person is a future the approver waits on.
"""

from __future__ import annotations

import asyncio
import functools
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_late_approvals import _Provider, _request, _wait_for_a_card

from kiro_crew import late_approvals, platform_compat, task_executor
from kiro_crew.acp.timed_out_continuation import continue_timed_out_calls
from kiro_crew.acp.types import TurnUsage
from kiro_crew.cron_service import held_fires
from kiro_crew.cron_service.claims import RUN_CLAIM
from kiro_crew.cron_service.fields import approval_wait_marker
from kiro_crew.cron_service.model import CronJob, CronSchedule
from kiro_crew.hooks import TOOL_ALLOW, TOOL_AUTO_APPROVE, ToolHookResult
from kiro_crew.late_approvals import LateApprovals
from kiro_crew.llm_helpers import (
    ToolApprovalPolicy,
    _resolve_permission,
    note_approval_expired,
    stream_and_collect,
)
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.slack.gateway import _cron_stream_with_posttoken_resume
from kiro_crew.slack.gateway_runtime.cron_verdict import _GateTally
from kiro_crew.task_models import Project, Task
from kiro_crew.testing.wait import async_wait_until

_HEADING = "Update after the approval card closed (the text above is from before):"


@pytest.fixture(autouse=True)
def _short_wait(_floor_monkeypatch):
    _wait_for_a_card(_floor_monkeypatch, 0.01)


class _Person:
    """The surface's approver, whose person answers when the test says so."""

    def __init__(self) -> None:
        self.answers: list[asyncio.Future[bool | None]] = []
        self.closed = 0

    async def __call__(self, _event) -> bool:
        self.answers.append(asyncio.get_running_loop().create_future())
        try:
            said = await self.answers[-1]
        except asyncio.CancelledError:
            self.closed += 1
            raise
        if said is None:
            note_approval_expired()
        return bool(said)


def _job(**fields) -> CronJob:
    schedule = fields.pop("schedule", CronSchedule(kind="every", every_secs=86400))
    return CronJob(id="j1", name="nightly", message="deploy", schedule=schedule, **fields)


def _hooks() -> MagicMock:
    hooks = MagicMock()
    hooks.on_tool_call = MagicMock(return_value=ToolHookResult(action=TOOL_ALLOW))
    return hooks


def _cron_turn(provider, person, late, job, **kw):
    return _cron_stream_with_posttoken_resume(
        provider,
        "deploy",
        job_name=job.name,
        directive_refusals=[],
        session_key="cron:j1",
        approval_policy=ToolApprovalPolicy.HOOK_BASED,
        hooks=_hooks(),
        on_tool_approval=approval_wait_marker(job, person),
        late=late,
        **kw,
    )


async def _at_its_end(going: asyncio.Task, late: LateApprovals) -> None:
    await async_wait_until(lambda: going.done() or not late.prompt_runs)
    assert not going.done()


# ── A scheduled job ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_job_goes_on_waits_at_its_end_and_makes_the_approved_call():
    provider, person, job, tally = _Provider(asks=2), _Person(), _job(), _GateTally()
    late, ended = held_fires.late_approvals_of(job), []
    going = asyncio.ensure_future(
        _cron_turn(provider, person, late, job, on_tool_gate=tally.note, on_complete=ended.append)
    )
    await _at_its_end(going, late)
    assert provider.rejected == 1 and len(provider.prompts) == 1 and not ended
    assert "make deploy" in job.awaiting_approval
    began = time.monotonic()  # a coarse clock (Windows) must be seen to move during the wait
    await async_wait_until(lambda: time.monotonic() > began + 0.05)
    person.answers[0].set_result(True)
    text, _credits = await going
    assert text == f"answer 1\n\n{_HEADING}\n\nanswer 2"
    assert provider.approved == 1 and len(person.answers) == 1
    assert "approved the call" in provider.prompts[1]
    assert len(ended) == 1 and not job.awaiting_approval
    assert (tally.approved, tally.unresolved) == (1, 0), "the call was not lost"
    assert late.waited > 0


class _Rewords(_Provider):
    """Asks twice in its first prompt and once in its second, each time in other words."""

    async def stream(self, message: str, **_kw):
        self.prompts.append(str(message))
        first = len(self.prompts) == 1
        for why in ("deploy it", "deploy it, please") if first else ("the approved deploy",):
            params = {"command": "make deploy", "description": why}
            yield _request(tool_call_id=why, raw_tool_params=params, tool_input=json.dumps(params))
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="answer")
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


@pytest.mark.asyncio
async def test_a_call_approved_late_was_not_lost_whatever_the_agent_says_it_is_for():
    provider, person, job, tally = _Rewords(asks=0), _Person(), _job(), _GateTally()
    late = held_fires.late_approvals_of(job)
    going = asyncio.ensure_future(_cron_turn(provider, person, late, job, on_tool_gate=tally.note))
    await _at_its_end(going, late)
    person.answers[0].set_result(True)
    await going
    assert (provider.rejected, provider.approved, len(person.answers)) == (2, 1, 1)
    assert (tally.approved, tally.unresolved) == (1, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize(("said", "told"), [(False, "rejected"), (None, "Nobody answered")])
async def test_a_no_and_an_expiry_end_the_job_without_the_call(said, told):
    provider, person, job, tally = _Provider(asks=1), _Person(), _job(), _GateTally()
    late = held_fires.late_approvals_of(job)
    going = asyncio.ensure_future(_cron_turn(provider, person, late, job, on_tool_gate=tally.note))
    await _at_its_end(going, late)
    person.answers[0].set_result(said)
    await going
    assert provider.approved == 0 and told in provider.prompts[1]
    assert (tally.approved, tally.unresolved, tally.lost) == (0, 1, 1)
    assert "(not approved)" in tally.refusal_summary()


@pytest.mark.asyncio
async def test_the_jobs_deadline_closes_its_card_and_names_the_call():
    provider, person, job = _Provider(asks=1), _Person(), _job()
    late = held_fires.late_approvals_of(job)
    going = asyncio.ensure_future(_cron_turn(provider, person, late, job))
    await _at_its_end(going, late)
    going.cancel()
    await asyncio.wait({going})
    await async_wait_until(lambda: person.closed == 1)
    assert going.cancelled() and "make deploy" in job.awaiting_approval


@pytest.mark.asyncio
@pytest.mark.parametrize("answered", [0, 1])
async def test_an_answer_ends_only_its_own_calls_mark(answered):
    person, job = _Person(), _job()
    ask = approval_wait_marker(job, person)
    first = asyncio.ensure_future(ask(_request("first")))
    await async_wait_until(lambda: len(person.answers) == 1)
    second = asyncio.ensure_future(ask(_request("second")))
    await async_wait_until(lambda: len(person.answers) == 2)
    person.answers[answered].set_result(True)
    await (first, second)[answered]
    assert ("second", "first")[answered] in job.awaiting_approval
    person.answers[1 - answered].set_result(True)
    await asyncio.gather(first, second)
    assert not job.awaiting_approval


@pytest.mark.asyncio
@pytest.mark.parametrize(("left", "named"), [(60.0, False), (0.0, True)])
async def test_only_the_deadline_leaves_the_mark_of_a_card_it_closed(monkeypatch, left, named):
    monkeypatch.setattr(platform_compat, "awake_now", lambda: 1000.0)
    person, job = _Person(), _job()
    previous = RUN_CLAIM.get()
    armed = SimpleNamespace(deadline_awake=1000.0 + left)  # flake-ok: a fake clock point
    RUN_CLAIM.set(("j1", armed))
    try:
        asked = asyncio.ensure_future(approval_wait_marker(job, person)(_request()))
        await async_wait_until(lambda: len(person.answers) == 1)
        asked.cancel()
        await asyncio.wait({asked})
    finally:
        RUN_CLAIM.set(previous)
    assert bool(job.awaiting_approval) is named


@pytest.mark.asyncio
async def test_a_call_a_rule_approves_meanwhile_closes_its_card(monkeypatch):
    monkeypatch.setattr("kiro_crew.name_grant.refusal_for_event", AsyncMock(return_value=None))
    provider, person, late = _Provider(asks=0), _Person(), held_fires.late_approvals_of(_job())

    async def _asks(action) -> bool:
        hooks = MagicMock()
        hooks.on_tool_call = MagicMock(return_value=ToolHookResult(action=action))
        return await _resolve_permission(
            provider,
            _request(),
            ToolApprovalPolicy.HOOK_BASED,
            hooks,
            on_tool_approval=person,
            late=late,
        )

    assert await _asks(TOOL_ALLOW) is False and late.waits()
    assert await _asks(TOOL_AUTO_APPROVE) is True
    await async_wait_until(lambda: person.closed == 1)
    assert not late.waits() and provider.approved == 1


@pytest.mark.asyncio
async def test_a_turn_that_keeps_no_cards_waits_the_card_out():
    provider, person = _Provider(asks=1), _Person()
    going = asyncio.ensure_future(
        stream_and_collect(
            provider,
            "deploy",
            approval_policy=ToolApprovalPolicy.HOOK_BASED,
            hooks=_hooks(),
            on_tool_approval=person,
        )
    )
    await async_wait_until(lambda: len(person.answers) == 1)
    person.answers[0].set_result(True)
    assert await going == "answer 1"
    assert provider.rejected == 0 and provider.approved == 1


# ── How long a job's card stays open ─────────────────────────────────────────


@pytest.mark.parametrize(
    ("schedule", "due_in", "secs", "budget"),
    [
        (CronSchedule(kind="every", every_secs=86400), None, 1740.0, 1800),
        (CronSchedule(kind="every", every_secs=600), None, 600.0, 1800),
        (CronSchedule(kind="every", every_secs=60), None, 180.0, 1800),
        (CronSchedule(kind="cron", cron_expr="0 9 * * *"), 900.0, 840.0, 1800),
        (CronSchedule(kind="cron", cron_expr="0 9 * * *"), 90.0, 180.0, 1800),
        (CronSchedule(kind="cron", cron_expr="0 9 * * *"), 250.0, 190.0, 300),
        (CronSchedule(kind="cron", cron_expr="0 9 * * *"), 90000.0, 1740.0, 1800),
    ],
)
def test_a_jobs_card_closes_before_its_deadline_and_its_next_run(
    monkeypatch, schedule, due_in, secs, budget
):
    monkeypatch.setattr(platform_compat, "awake_now", lambda: 1000.0)
    monkeypatch.setattr(
        "kiro_crew.cron_service.execution.effective_wake_budget", lambda _job: budget
    )
    monkeypatch.setattr(
        "kiro_crew.cron_service.schedule.compute_next_run_ts", lambda _job, now: now + due_in
    )
    previous = RUN_CLAIM.get()
    armed = SimpleNamespace(deadline_awake=1000.0 + budget)  # flake-ok: a fake clock point
    RUN_CLAIM.set(("j1", armed))
    try:
        got = held_fires.approval_card_secs(_job(schedule=schedule))
    finally:
        RUN_CLAIM.set(previous)
    assert got == pytest.approx(secs)


@pytest.mark.asyncio
async def test_only_a_card_the_run_goes_on_from_gets_the_runs_window():
    late = LateApprovals(waiting=lambda _w: None, authority=lambda: "", window=lambda: 900.0)
    asked = []

    async def approver():
        asked.append(late_approvals.card_secs(180.0))
        return SimpleNamespace(approved=True)

    await late.ask(_request(), None, "card", approver, lambda _a: True)
    await late.ask(_request(raw_params_trusted=False), None, "card", approver, lambda _a: True)
    assert asked == [900.0, 180.0]
    assert late_approvals.card_secs(180.0) == 180.0


# ── A task step ──────────────────────────────────────────────────────────────


def _step(provider, person, work_dir, *, on_reset=None) -> tuple[Project, Task, asyncio.Task]:
    from taskrunner_helpers import _make_mock_sessions

    sessions = _make_mock_sessions()
    if on_reset is not None:
        sessions.reset = AsyncMock(side_effect=on_reset)
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    task = Task(index=1, title="deploy", description="deploy")
    run = Project(spec_path="/t.md", spec_content="s", status="running", tasks=[task])
    going = asyncio.ensure_future(
        task_executor.execute_task(
            run,
            task,
            session_key="taskrunner:r:task1",
            sessions=sessions,
            ctx=None,
            agent="",
            on_notify=AsyncMock(),
            on_tool_approval=person,
            auto_test=False,
            test_cmd=None,
            work_dir=work_dir,
        )
    )
    return run, task, going


async def _step_waits(run: Project, going: asyncio.Task) -> None:
    await async_wait_until(lambda: going.done() or run.__dict__.get("_approval_waiting"))
    assert run.__dict__["_approval_waiting"] == 1


@pytest.mark.asyncio
async def test_a_step_goes_on_waits_at_its_end_and_makes_the_approved_call(tmp_path, monkeypatch):
    from kiro_crew.dashboard.handlers import usage

    row, made = AsyncMock(), []
    monkeypatch.setattr(usage, "persist_token_record_async", row)
    late_of = task_executor._late_approvals_of
    monkeypatch.setattr(
        task_executor, "_late_approvals_of", lambda run: made.append(late_of(run)) or made[-1]
    )
    provider, person = _Provider(asks=2), _Person()
    run, task, going = _step(provider, person, tmp_path)
    await _step_waits(run, going)
    assert len(provider.prompts) == 1
    made[0].waited += 1000.0  # as if a card before this one had been open that long
    before = run.last_task_time
    person.answers[0].set_result(True)
    assert await going is True
    assert provider.approved == 1 and len(person.answers) == 1
    assert task.result == f"answer 1\n\n{_HEADING}\n\nanswer 2"
    assert run.__dict__["_approval_waiting"] == 0 and run.last_task_time >= before
    assert row.await_args.kwargs["elapsed_ms"] < 0, "the wait is taken off the turn's time"


class _Fails(_Provider):
    """Its first prompt breaks after its call was asked for."""

    async def stream(self, message: str, **kw):
        async for event in super().stream(message, **kw):
            yield event
            if len(self.prompts) == 1:
                raise RuntimeError("the connection broke")


@pytest.mark.asyncio
async def test_a_failed_attempts_card_closes_before_the_step_recovers(tmp_path):
    person, open_at_reset = _Person(), []

    async def _on_reset(_key) -> None:
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        open_at_reset.append(len(person.answers) - person.closed)

    _run, _task, going = _step(_Fails(asks=1), person, tmp_path, on_reset=_on_reset)
    assert await going is True
    assert len(person.answers) == 1 and open_at_reset and not any(open_at_reset)


@pytest.mark.asyncio
async def test_a_stopped_step_closes_its_card(tmp_path):
    person = _Person()
    run, _task, going = _step(_Provider(asks=1), person, tmp_path)
    await _step_waits(run, going)
    going.cancel()
    await asyncio.wait({going})
    await async_wait_until(lambda: person.closed == 1)
    assert run.__dict__["_approval_waiting"] == 0


@pytest.mark.asyncio
async def test_a_step_that_waits_for_a_person_is_not_cancelled_as_stalled(monkeypatch):
    from taskrunner_helpers import _make_mock_sessions
    from test_taskrunner_run_steps import _run_watchdog

    from kiro_crew.taskrunner import _STALL_CANCEL_TIMEOUT, TaskRunner

    sessions = _make_mock_sessions()
    runner = TaskRunner(sessions=sessions, auto_test=False, on_notify=AsyncMock())
    run = Project(spec_path="/t.md", spec_content="s", status="running")
    run.started_at = time.time()
    run.last_task_time = time.time() - _STALL_CANCEL_TIMEOUT - 60
    run.__dict__["_approval_waiting"] = 1
    await _run_watchdog(monkeypatch, runner, run, ticks=1)
    assert run.task_id not in runner._stall_cancelled_ids
    sessions.reset.assert_not_called()


def test_parallel_steps_are_counted_once_each():
    run = Project(spec_path="/t.md", spec_content="s", status="running")
    first, second = (task_executor._late_approvals_of(run) for _ in range(2))
    first._waiting(False)  # its turn went on: it was not counted yet
    first._waiting(True)
    second._waiting(True)
    first._waiting(False)
    first._waiting(False)
    assert run.__dict__["_approval_waiting"] == 1


# ── The continuation every turn loop shares ──────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["end_turn", "cancelled"])
async def test_the_answer_follows_a_prompt_that_ended_well_as_one_turn(stop):
    late = LateApprovals(waiting=lambda _w: None, authority=lambda: "")
    answer = asyncio.get_running_loop().create_future()
    prompts = []

    async def stream(prompt):
        prompts.append(prompt)
        if len(prompts) == 1:
            with pytest.raises(late_approvals.ApprovalDeferred):
                await late.ask(
                    _request(), None, "card", functools.partial(asyncio.shield, answer), bool
                )
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=f"part {len(prompts)}")
        usage = TurnUsage(input_tokens=5)
        yield LLMEvent(kind=EVENT_COMPLETE, stop_reason=stop, usage=usage)

    async def turn():
        return [e async for e in continue_timed_out_calls(stream, "go", late=late)]

    going = asyncio.ensure_future(turn())
    if stop == "end_turn":
        await _at_its_end(going, late)
        answer.set_result(True)
    events = await going
    late.close()
    text = "".join(e.text for e in events if e.kind == EVENT_TEXT_CHUNK)
    ends = [e for e in events if e.kind == EVENT_COMPLETE]
    assert len(ends) == 1
    if stop == "end_turn":
        assert text == f"part 1\n\n{_HEADING}\n\npart 2" and ends[0].usage.input_tokens == 10
    else:
        assert text == "part 1" and len(prompts) == 1
