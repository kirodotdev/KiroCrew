"""A cron agent run that the reaper or a Cancel took is not run again after their kill.

``cancel()`` and the reaper take the run's claim and flag it before their kill
awaits (``cron_service/service/run_teardown.py``). The kill ends the session's
process, so the turn raises an error one of the two retry rules re-runs a turn on:
the crash reload after the prompt went out, the transient backoff before it. A
run a teardown took is theirs to end: it is never re-run, and the failure handler
ends it as theirs, whether its claim is still stored or the teardown's
``finish_taken`` already popped it. These tests fire a real job on a real
``CronService`` through the gateway's real cron callback. Only the engine's prompt
build and stream are stood in: the first call of the one the kill lands in does
what the teardown does before its kill, then raises the kill's error.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from cron_gate_pool_stub import inline_cron_gate_pool
from cron_gateway_integration_helpers import _make_gw_for_llm

from kiro_crew.acp.client import AcpError
from kiro_crew.acp.session_handle_runtime_contract import AcpRuntimeDead
from kiro_crew.cron import CronService
from kiro_crew.slack import gateway

REPLY = "Posted the daily summary."
JOB = "daily-summary"
#: What a turn raises once a SIGKILL ended its session's process. After the prompt
#: went out, the client's exit text (the reload rule's); before it, the runtime
#: wire's broken pipe, worded as a transient error (the backoff rule's).
KILLS = {
    "after-dispatch": lambda: AcpError("ACP process exited (code=-9)"),
    "before-dispatch": lambda: AcpRuntimeDead("pipe broken: [Errno 104] Connection reset by peer"),
}
ARMS = {"single-agent": {}, "sequence-step": {"agent_sequence": ["alpha", "beta"]}}


@dataclass(frozen=True)
class _Run:
    turns: int
    retry_lines: list[str]
    alerts: int
    endings: list[str]


async def _fire(
    tmp_path: Any, caplog: Any, teardown: str, kill: str, *, popped: bool = False, **fields: Any
) -> _Run:
    """Run one job manually and return what its turns did.

    The kill lands in the first prompt build (``"before-dispatch"``) or the first
    stream (``"after-dispatch"``). That call marks the run as *teardown*
    (``"cancelled"``, ``"reaped"``, or ``""`` for none) as ``cancel()`` and the
    reaper do, then raises the kill's error. With *popped* it also drops the stored
    claim, as ``finish_taken`` does once the kill passes. Every other call answers.
    Each turn builds its prompt once, so the builds count the turns.
    """
    gw = _make_gw_for_llm()
    gw._deliver_failure_alert = AsyncMock(return_value=(False, True, False))
    gw.sessions.get_or_create = AsyncMock(return_value=(MagicMock(name="client"), True, False))
    ending = MagicMock(name="inject_cron_run_ending_to_dashboard")
    calls = {"before-dispatch": 0, "after-dispatch": 0}

    def _maybe_kill(at: str) -> None:
        calls[at] += 1
        if at != kill or calls[at] > 1:
            return
        if teardown:
            taken = svc._runs.take(job.id)
            assert taken is not None
            setattr(taken, teardown, True)
            if popped:
                # What a turn in its own task (fair admission's, behind a shield)
                # can see: the claim popped, its own task not yet cancelled.
                del svc._runs.claims[job.id]
        raise KILLS[kill]()

    async def _build(*_a: Any, **_kw: Any) -> tuple[str, None]:
        _maybe_kill("before-dispatch")
        return "full prompt", None

    async def _stream(_client: Any, _message: str, **_kw: Any) -> str:
        _maybe_kill("after-dispatch")
        return REPLY

    captured: dict[str, Any] = {}

    def _capture(on_job: Any = None, **_kw: Any) -> MagicMock:
        captured["on_job"] = on_job
        stub = MagicMock(name="cron_svc")
        stub.start = AsyncMock()
        # The run's own service answers which teardown took it, as the gateway's does.
        stub.run_teardown = lambda job_id: svc.run_teardown(job_id)
        return stub

    with (
        caplog.at_level(logging.WARNING),
        patch("kiro_crew.slack.gateway.CronService") as cron_cls,
        patch("kiro_crew.slack.gateway.run_in_embed_pool", _build),
        patch("kiro_crew.slack.gateway.stream_and_collect", _stream),
        patch("kiro_crew.slack.gateway.transient_retry_delay", return_value=0.0),
        patch("kiro_crew.slack.gateway.sel"),
        patch("kiro_crew.slack.gateway.persist_token_record_async", AsyncMock()),
        patch("kiro_crew.slack.gateway.inject_cron_run_ending_to_dashboard", ending),
        inline_cron_gate_pool(),
    ):
        cron_cls.create = AsyncMock(side_effect=_capture)
        await gw._init_cron()
        svc = CronService(base_dir=tmp_path, on_job=captured["on_job"])
        await asyncio.to_thread(svc._load)
        job = await svc.add_job_async(
            name=JOB, message="Post the daily summary", every_secs=86400, **fields
        )
        assert await svc.run_job(job.id)

    return _Run(
        turns=calls["before-dispatch"],
        # This job's own retry lines, from the callback's logger only.
        retry_lines=[
            m
            for r in caplog.records
            if r.name == gateway.logger.name
            and f"'{JOB}'" in (m := r.getMessage())
            and "retrying" in m
        ],
        alerts=gw._deliver_failure_alert.await_count,
        endings=[c.args[2] for c in ending.call_args_list],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("popped", [False, True], ids=["claim-stored", "claim-popped"])
@pytest.mark.parametrize("kill", KILLS)
@pytest.mark.parametrize("teardown", ["cancelled", "reaped"])
@pytest.mark.parametrize("fields", ARMS.values(), ids=ARMS.keys())
async def test_a_run_a_teardown_took_is_not_run_again(
    tmp_path, caplog, fields, teardown, kill, popped
) -> None:
    run = await _fire(tmp_path, caplog, teardown, kill, popped=popped, **fields)

    assert run.turns == 1, run
    assert run.retry_lines == [], run
    if teardown == "cancelled":
        # The user's stop: no tab row, no alert.
        assert (run.endings, run.alerts) == ([], 0), run
    else:
        assert len(run.endings) == 1, run
        assert run.endings[0].startswith("it ran past its time limit and was stopped"), run


@pytest.mark.asyncio
@pytest.mark.parametrize("kill", KILLS)
@pytest.mark.parametrize("fields", ARMS.values(), ids=ARMS.keys())
async def test_a_process_death_no_teardown_took_is_still_run_again_once(
    tmp_path, caplog, fields, kill
) -> None:
    run = await _fire(tmp_path, caplog, "", kill, **fields)

    # The re-run answers; a sequence then runs its second step.
    assert run.turns == (3 if "agent_sequence" in fields else 2), run
    assert len(run.retry_lines) == 1, run
    assert (run.endings, run.alerts) == ([], 0), run
