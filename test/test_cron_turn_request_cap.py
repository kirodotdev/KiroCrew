"""A cron agent turn that ends at the engine's request cap is a failed run.

kiro-cli ends a turn that made the most model requests one turn may make with the
stop reason ``max_turn_requests``. ``classify_stop_reason`` classes it ``failed``
(``docs/system-specs/modules/subagent.md``, "Stop reason → state"), and a failed
cron run counts toward ``consecutive_failures``, sends the failure alert and files
a ``failure`` row in the job's History. These tests fire a real job on a real
``CronService`` through the gateway's real cron callback, with only the engine's
stream replaced at the ``stream_and_collect`` seam, and read the run where a
person does: the stored job, its History row and the failure alert.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from cron_gate_pool_stub import inline_cron_gate_pool
from cron_gateway_integration_helpers import _make_gw_for_llm

from kiro_crew.acp import types_stop
from kiro_crew.acp.client import AcpError
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent, classify_stop_reason
from kiro_crew.cron import CronService
from kiro_crew.llm_helpers import unfinished_turn_error
from kiro_crew.testing.wait import await_until

REPLY = "Phases 1 and 2 are done. Starting phase 3: commit the edits."
PRIOR_FAILURES = 2

#: Every stop reason a completion can carry to the cron turn, split by the shared
#: classifier, so a reason added there is covered here without editing this file.
#: Left out: the wire-only spellings, normalised before any completion, and the
#: reasons ``stream_and_collect`` raises for instead of returning an answer.
_STOP_REASONS = sorted(
    v
    for k, v in vars(types_stop).items()
    if k.startswith("STOP_REASON_")
    and not k.endswith("_WIRE")
    and isinstance(v, str)
    and unfinished_turn_error(AcpEvent(kind=EVENT_COMPLETE, stop_reason=v), "") is None
)
#: A cron turn has no continue-nudge, so only a finished or cancelled turn is clean.
_CLEAN_CLASSES = (types_stop.STOP_CLASS_SUCCEEDED, types_stop.STOP_CLASS_CANCELLED)
FAILED_REASONS = [
    r
    for r in _STOP_REASONS
    if classify_stop_reason(r).name not in _CLEAN_CLASSES
    and r != types_stop.STOP_REASON_MAX_TURN_REQUESTS
]
OTHER_REASONS = [r for r in _STOP_REASONS if classify_stop_reason(r).name in _CLEAN_CLASSES]

JOB_KINDS = {
    "persistent": {},
    "stateless": {"persistent_session": False},
    "minimal_context": {"minimal_context": True},
}


@dataclass(frozen=True)
class _Run:
    last_status: str | None
    last_error: str | None
    last_result: str | None
    consecutive_failures: int
    history: list[str]
    alerts: int
    steps: int
    prompt: dict[str, Any] = field(repr=False)
    key: str = ""

    def outcome(self) -> tuple[Any, ...]:
        return (self.last_status, self.history, self.consecutive_failures, self.alerts)


async def _fire(
    tmp_path: Any,
    stop_reason: str,
    *,
    raises: BaseException | None = None,
    cancel: bool = False,
    blocked: bool = False,
    denied: bool = False,
    delivery_raises: bool = False,
    **job_fields: Any,
) -> _Run:
    """Run one job manually on a real service and return what it recorded."""
    gw = _make_gw_for_llm()
    gw._deliver_failure_alert = AsyncMock(return_value=(False, True, False))
    if delivery_raises:
        gw._deliver_cron_agent_result = AsyncMock(side_effect=RuntimeError("delivery failed"))
    gw.sessions.get_or_create = AsyncMock(return_value=(MagicMock(name="client"), True, False))
    embed = AsyncMock(return_value=("full prompt", None))
    streaming = asyncio.Event()
    steps: list[str] = []

    async def _stream(_client: Any, message: str, **kw: Any) -> str:
        steps.append(message)
        if blocked:
            kw["on_tool_gate"]("execute_bash", False, True, "denied by policy", False)
        elif denied:
            # Not a security block: a governance denial is tallied unresolved.
            kw["on_tool_gate"]("execute_bash", False, False, "denied by governance", False)
        else:
            kw["on_tool_gate"]("execute_bash", True, False, "", False)
        if raises is not None:
            raise raises
        if cancel:
            streaming.set()
            await asyncio.Event().wait()
        kw["on_complete"](AcpEvent(kind=EVENT_COMPLETE, stop_reason=stop_reason))
        return REPLY

    captured: dict[str, Any] = {}

    def _capture(on_job: Any = None, **_kw: Any) -> MagicMock:
        captured["on_job"] = on_job
        stub = MagicMock(name="cron_svc")
        stub.start = AsyncMock()
        stub.remove_job_async = AsyncMock(return_value=True)
        stub.list_jobs_async = AsyncMock(return_value=[])
        # The run's own service answers which teardown took it, as the gateway's does.
        stub.run_teardown = lambda job_id: svc.run_teardown(job_id)
        return stub

    def _seed_failures(job_id: str) -> None:
        with svc._file_lock():
            svc._sync_for_write()
            next(j for j in svc._jobs if j.id == job_id).consecutive_failures = PRIOR_FAILURES
            svc._save()

    with (
        patch("kiro_crew.slack.gateway.CronService") as cron_cls,
        patch("kiro_crew.slack.gateway.run_in_embed_pool", embed),
        patch("kiro_crew.slack.gateway.stream_and_collect", _stream),
        patch("kiro_crew.slack.gateway.sel"),
        patch("kiro_crew.slack.gateway.persist_token_record_async", AsyncMock()),
        inline_cron_gate_pool(),
    ):
        cron_cls.create = AsyncMock(side_effect=_capture)
        await gw._init_cron()
        svc = CronService(base_dir=tmp_path, on_job=captured["on_job"])
        await asyncio.to_thread(svc._load)
        job = await svc.add_job_async(
            name="nightly-runbook",
            message="Run the nightly runbook",
            every_secs=86400,
            **job_fields,
        )
        await asyncio.to_thread(_seed_failures, job.id)
        if cancel:
            run = asyncio.ensure_future(svc.run_job(job.id))
            await await_until(streaming, what="the cron turn's stream")
            assert await svc.cancel(job.id)
            await await_until(run, what="the cancelled run")
        else:
            assert await svc.run_job(job.id)

    stored = svc.get_job(job.id)
    assert stored is not None
    rows, _total = await svc.get_history().get_job_history(job.id)
    return _Run(
        last_status=stored.last_status,
        last_error=stored.last_error,
        last_result=stored.last_result,
        consecutive_failures=stored.consecutive_failures,
        history=[row["status"] for row in rows],
        alerts=gw._deliver_failure_alert.await_count,
        steps=len(steps),
        prompt=dict(embed.call_args.kwargs) if embed.call_args else {},
        key=gw.sessions.get_or_create.call_args.args[0].removeprefix(f"cron:{job.id}"),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("fields", JOB_KINDS.values(), ids=JOB_KINDS.keys())
async def test_a_turn_cut_at_the_request_cap_is_a_failed_run(tmp_path, fields) -> None:
    run = await _fire(tmp_path, "max_turn_requests", **fields)

    assert run.prompt.get("minimal_context") is bool(fields.get("minimal_context"))
    assert bool(run.key) is (fields.get("persistent_session") is False), run.key
    assert run.outcome() == ("error", ["failure"], PRIOR_FAILURES + 1, 1), run
    assert "max_turn_requests" in (run.last_error or ""), run
    assert run.last_result == f"{run.last_error}\n\n{REPLY}", run


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_reason", FAILED_REASONS)
async def test_every_other_failed_stop_reason_is_a_failed_run_too(tmp_path, stop_reason) -> None:
    run = await _fire(tmp_path, stop_reason)

    assert run.outcome() == ("error", ["failure"], PRIOR_FAILURES + 1, 1), run
    assert stop_reason in (run.last_error or ""), run


@pytest.mark.asyncio
@pytest.mark.parametrize("fields", JOB_KINDS.values(), ids=JOB_KINDS.keys())
async def test_a_turn_the_tool_stall_watchdog_ended_is_a_failed_run(tmp_path, fields) -> None:
    """The stall is classed ``stalled``, not ``failed``, yet the cron turn
    has nothing that continues it, so the line before the hung call is no answer."""
    run = await _fire(tmp_path, types_stop.STOP_REASON_TOOL_STALL, **fields)

    assert run.outcome() == ("error", ["failure"], PRIOR_FAILURES + 1, 1), run
    assert "tool-stall watchdog" in (run.last_error or ""), run
    assert types_stop.STOP_REASON_TOOL_STALL in (run.last_error or ""), run
    assert run.last_result == f"{run.last_error}\n\n{REPLY}", run


@pytest.mark.asyncio
async def test_a_sequence_step_the_tool_stall_watchdog_ended_fails_the_run(tmp_path) -> None:
    run = await _fire(tmp_path, types_stop.STOP_REASON_TOOL_STALL, agent_sequence=["alpha", "beta"])

    assert run.outcome() == ("error", ["failure"], PRIOR_FAILURES + 1, 1), run
    assert run.steps == 1, run
    assert (run.last_result or "").startswith("Sequence step 'alpha': Stopped early"), run


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_reason", OTHER_REASONS)
async def test_a_stop_reason_the_classifier_does_not_fail_keeps_todays_status(
    tmp_path, stop_reason
) -> None:
    run = await _fire(tmp_path, stop_reason)

    assert run.outcome() == ("ok", ["success"], 0, 0), run


@pytest.mark.asyncio
async def test_a_capped_turn_whose_delivery_raises_is_counted_once(tmp_path) -> None:
    run = await _fire(tmp_path, "max_turn_requests", delivery_raises=True)

    assert (run.last_status, run.consecutive_failures) == ("error", PRIOR_FAILURES + 1), run


def test_a_completion_after_a_teardown_took_the_run_is_not_read_as_a_failure() -> None:
    from kiro_crew.slack.gateway import _cron_stopped_early

    assert _cron_stopped_early(types_stop.STOP_REASON_MAX_TURN_REQUESTS)
    for teardown in ("cancelled", "reaped"):
        assert _cron_stopped_early(types_stop.STOP_REASON_CANCEL_UNACKED, teardown=teardown) == ""


def test_a_run_that_ended_before_its_jobs_names_the_reason_and_blames_no_engine() -> None:
    from kiro_crew.agent_sdk.background_settle import WAKE_UNFINISHED, stopped_note
    from kiro_crew.slack.gateway import _cron_stopped_early

    note = stopped_note((["build"], []), why="the run reached its time limit")
    said = _cron_stopped_early(WAKE_UNFINISHED, jobs_note=note)

    assert said == (
        "Stopped early: Kiro Crew stopped 1 background job(s) still running "
        '(the run reached its time limit): "build".'
    )


@pytest.mark.asyncio
async def test_a_capped_turn_whose_calls_were_all_blocked_is_counted_once(tmp_path) -> None:
    run = await _fire(tmp_path, "max_turn_requests", blocked=True)

    assert run.outcome() == ("error", ["failure"], PRIOR_FAILURES + 1, 1), run
    # The reason still names the refused call the gate verdict would have named.
    assert "max_turn_requests" in (run.last_error or ""), run
    assert "execute_bash" in (run.last_error or ""), run


@pytest.mark.asyncio
@pytest.mark.parametrize("stop_reason", ["end_turn", "max_turn_requests"])
async def test_a_governance_denial_keeps_its_exemption_when_the_turn_is_capped(
    tmp_path, stop_reason
) -> None:
    """The gate verdict's no-count arm stands for a capped run as on a finished one."""
    run = await _fire(tmp_path, stop_reason, denied=True)

    assert (run.last_status, run.consecutive_failures) == ("error", PRIOR_FAILURES), run
    assert "execute_bash" in (run.last_error or ""), run
    assert (stop_reason in (run.last_error or "")) is (stop_reason == "max_turn_requests"), run


@pytest.mark.asyncio
async def test_a_sequence_step_cut_at_the_request_cap_fails_the_run(tmp_path) -> None:
    run = await _fire(tmp_path, "max_turn_requests", agent_sequence=["alpha", "beta"])

    assert run.outcome() == ("error", ["failure"], PRIOR_FAILURES + 1, 1), run
    assert run.steps == 1, run
    assert "max_turn_requests" in (run.last_error or ""), run
    assert (run.last_result or "").startswith("Sequence step 'alpha': Stopped early"), run


@pytest.mark.asyncio
@pytest.mark.parametrize("fields", JOB_KINDS.values(), ids=JOB_KINDS.keys())
@pytest.mark.parametrize("stop_reason", ["end_turn", ""], ids=["end_turn", "absent"])
async def test_a_turn_that_finished_stays_a_clean_run(tmp_path, stop_reason, fields) -> None:
    run = await _fire(tmp_path, stop_reason, **fields)

    assert run.outcome() == ("ok", ["success"], 0, 0), run


@pytest.mark.asyncio
async def test_a_turn_that_raises_is_a_failed_run(tmp_path) -> None:
    run = await _fire(tmp_path, "", raises=AcpError("Internal error: the backend went away"))

    assert run.outcome() == ("error", ["failure"], PRIOR_FAILURES + 1, 1), run


@pytest.mark.asyncio
async def test_a_run_cancelled_mid_turn_keeps_its_cancelled_row(tmp_path) -> None:
    run = await _fire(tmp_path, "cancelled", cancel=True)

    assert run.outcome() == ("error", ["cancelled"], PRIOR_FAILURES, 0), run


@pytest.mark.asyncio
async def test_a_cancelled_completion_keeps_todays_status(tmp_path) -> None:
    run = await _fire(tmp_path, "cancelled")

    assert run.outcome() == ("ok", ["success"], 0, 0), run


class _ScriptedProvider:
    def __init__(self, stop_reason: str) -> None:
        self._stop_reason = stop_reason

    async def stream(self, _message: str):
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text=REPLY)
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason=self._stop_reason)


@pytest.mark.asyncio
async def test_the_collected_turn_returns_a_capped_turn_as_an_answer() -> None:
    """The seam the cron tests replace: ``stream_and_collect`` hands the cap to
    ``on_complete`` and returns the text, where it raises for a turn the backend
    never finished."""
    from kiro_crew.acp.client import AcpTimeoutError
    from kiro_crew.llm_helpers import stream_and_collect

    seen: list[str] = []
    text = await stream_and_collect(
        _ScriptedProvider("max_turn_requests"),  # type: ignore[arg-type]
        "q",
        retry_transient=False,
        on_complete=lambda ev: seen.append(ev.stop_reason),
    )
    assert (text, seen) == (REPLY, ["max_turn_requests"])

    with pytest.raises(AcpTimeoutError):
        await stream_and_collect(
            _ScriptedProvider("stale_recover"),  # type: ignore[arg-type]
            "q",
            retry_transient=False,
        )
