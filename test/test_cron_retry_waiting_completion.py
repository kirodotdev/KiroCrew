"""A completion waiting on a cron run's session reaches the run's retry, not a bare runtime.

When a cron turn's backend loses its session, or its process dies, the ACP retry arm
of ``_cron_run_single`` releases the run's permit, resets the session and runs the
turn again on the same key. A sub-agent completion of that run that was waiting for
the permit must not take the key in between: it would find no session, start a
runtime with none of the job's agent, folder, model or environment, read it as new,
and hand its result to the bell only. The arm holds the key in a replay gap from
before its release until the retry is done, so the completion waits it out and is
injected into the session the retry ran on.

The cron callback is the real one on a real ``CronService`` and a real
``SessionManager`` lease (``test_cron_agent_arm_parity``'s harness), with only the
stream, the context build and the injection's prompt stood in. No sleeps: every
hand-off is an event or an awaited task.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from cron_gateway_integration_helpers import _make_llm_job
from test_cron_agent_arm_parity import _JOB_ID, _SINGLE, _Arm, _lost_session, _process_exited

from kiro_crew.config import KiroCrewConfig
from kiro_crew.session import SessionManager
from kiro_crew.subagent import SubagentInfo
from kiro_crew.testing.wait import finished

_KEY = f"cron:{_JOB_ID}"


def _provider_factory(started: list[Any]) -> Any:
    def factory(session_key: Any = None, agent: Any = None, channel_id: Any = None, **kwargs: Any):
        provider = MagicMock()
        provider.start = AsyncMock()
        provider.memory_mode = kwargs.get("memory_mode", "persistent")
        provider.shutdown = AsyncMock()
        provider.is_process_alive = lambda: True
        provider.disown_work_dir = MagicMock()
        provider.context_usage_pct = lambda: 0.0
        provider.context_window_tokens = lambda: 0
        provider.has_active_turn = lambda: False
        provider.runtime_abort_target = lambda: None
        provider.spawn_identity = ""
        provider.cwd = ""
        provider._runtime = None
        provider.cancel = AsyncMock(return_value="acked")
        started.append(provider)
        return provider

    return factory


async def _poll(condition: Any) -> None:
    """Yield until *condition* holds; the caller bounds the wait by wall clock."""
    while not condition():
        await asyncio.sleep(0)


def _parked_on_the_permit(sessions: SessionManager) -> bool:
    session = sessions._sessions.get(_KEY)
    waiters = getattr(getattr(session, "semaphore", None), "_waiters", None)
    return bool(waiters)


class _Run:
    """One fire whose first turn fails with *error* while a completion waits on its session.

    With *second_completion*, another completion arrives once the retry's turn is
    streaming. With *retry_error*, the retry's turn fails too.
    """

    def __init__(
        self,
        tmp_path: Path,
        error: BaseException,
        *,
        early_completion: bool = True,
        second_completion: bool = False,
        retry_error: BaseException | None = None,
    ) -> None:
        self.arm = _Arm(tmp_path, _SINGLE, [], "done", 1, None, None)
        self.started: list[Any] = []
        self.sessions = SessionManager(
            KiroCrewConfig(), provider_factory=_provider_factory(self.started)
        )
        gw = self.arm.gw
        gw.sessions = self.sessions
        gw._cron_injecting = {}
        gw._inline_parked = {}
        gw._inline_tasks = set()
        self.sessions.parent_turns.on_released = gw._settle_inline
        gw.subagent_mgr = MagicMock()
        gw.subagent_mgr.running = []
        gw.subagent_mgr.queued_count_for_async = AsyncMock(return_value=0)
        gw._deliver_cron_response = AsyncMock()
        gw._inject_with_retry = self._inject
        self.error = error
        self.early_completion = early_completion
        self.second_completion = second_completion
        self.retry_error = retry_error
        # The provider each turn of the run streamed on, in order.
        self.turns: list[Any] = []
        # The provider each completion was injected into, by completion id.
        self.injected: dict[str, Any] = {}
        self.completions: list[asyncio.Task[None]] = []
        self.status: str | None = None
        self.arm._stream = self._stream  # type: ignore[method-assign]

    def _complete(self, agent_id: str) -> None:
        info = SubagentInfo(id=agent_id, task="work", parent_session_key=_KEY)
        info.result = "done"
        info.done = True
        self.completions.append(
            asyncio.create_task(
                self.arm.gw._finish_subagent_cron_or_notify(
                    info,
                    announce=f"{agent_id} done",
                    body="b",
                    title="t",
                    carried=(agent_id,),
                    parent_key=_KEY,
                )
            )
        )

    async def _wait_until(self, condition: Any, what: str) -> None:
        await finished(_poll(condition), f"the completion that {what}")

    async def _stream(self, client: Any, *_args: Any, **_kwargs: Any) -> Any:
        self.turns.append(client)
        if len(self.turns) == 1:
            if self.early_completion:
                self._complete("child-1")
                await self._wait_until(
                    lambda: _parked_on_the_permit(self.sessions), "parked on the run's permit"
                )
            raise self.error
        if self.second_completion:
            self._complete("child-2")
            # Counted before its claim, which waits while this turn holds the key.
            await self._wait_until(
                lambda: self.arm.gw._cron_injecting.get(_KEY, 0)
                == sum(not task.done() for task in self.completions),
                "began its delivery",
            )
        if self.retry_error is not None:
            raise self.retry_error
        return "done"

    async def _inject(self, info: Any, client: Any, _msg: Any, _key: str, _label: str, **_kw):
        self.injected[info.id] = client
        return "noted"

    def fire(self) -> None:
        async def go() -> None:
            job = _make_llm_job(id=_JOB_ID, agent_sequence=_SINGLE, persistent_session=True)
            try:
                with patch(
                    "kiro_crew.slack.gateway.session_store_for_turn", AsyncMock(return_value=None)
                ):
                    async with self.arm.scheduler() as service:
                        await service._execute_with_timeout(job)
                        self.status = job.last_status
                        await finished(asyncio.gather(*self.completions), "the completions")
            finally:
                await self.sessions.close_all()

        asyncio.run(go())


_LOSSES = pytest.mark.parametrize(
    "error",
    [_lost_session(), _process_exited(words="ACP process exited (code=1) not running")],
    ids=["lost-session", "process-died"],
)


@_LOSSES
def test_a_waiting_completion_is_injected_into_the_retry_runtime(tmp_path: Path, error) -> None:
    run = _Run(tmp_path, error)
    run.fire()
    assert len(run.turns) == 2, "the arm retried the turn"
    assert run.status == "ok"
    first, retry = run.turns
    assert retry is not first
    assert run.injected == {"child-1": retry}
    # The run's runtime and the retry's: no bare runtime was started for the completion.
    assert run.started == [first, retry]


def test_a_completion_arriving_during_the_retry_is_injected_into_it(tmp_path: Path) -> None:
    run = _Run(tmp_path, _lost_session(), early_completion=False, second_completion=True)
    run.fire()
    assert run.status == "ok"
    _first, retry = run.turns
    assert run.injected == {"child-2": retry}
    assert len(run.started) == 2


def test_two_completions_both_reach_the_retry(tmp_path: Path) -> None:
    run = _Run(tmp_path, _lost_session(), second_completion=True)
    run.fire()
    assert run.status == "ok"
    _first, retry = run.turns
    assert run.injected == {"child-1": retry, "child-2": retry}
    assert len(run.started) == 2


def test_with_no_completion_waiting_the_retry_runs_as_before(tmp_path: Path) -> None:
    run = _Run(tmp_path, _lost_session(), early_completion=False)
    run.fire()
    assert run.status == "ok"
    assert len(run.turns) == 2
    assert run.injected == {}
    assert len(run.started) == 2
    assert not run.sessions.has_open_replay_gap(_KEY)


def test_a_failed_retry_still_lets_the_waiting_completion_in(tmp_path: Path) -> None:
    run = _Run(tmp_path, _lost_session(), retry_error=RuntimeError("boom"))
    run.fire()
    assert run.status == "error"
    # The gap closed with the failed retry, so the completion did not wait for good.
    # The run failed for good, so the retry ended its conversation with its sub-agents
    # (``_end_failed_cron_turn``): the woken completion's claim comes back as a new
    # session, which it resets as a gone parent, and nothing is injected.
    assert len(run.turns) == 2
    assert run.injected == {}
    assert len(run.started) == 3
    assert not run.sessions.has_open_replay_gap(_KEY)


def test_a_completion_arriving_inside_the_gap_waits_for_the_retry_session() -> None:
    """A completion that starts its delivery while the key has no session yet.

    That is a completion parked on the failed turn's inline results, which the
    release re-routes, or one that finishes between the reset and the retry's
    claim. It waits out the gap and is injected into the session the gap's owner
    claims, instead of reading the key as gone and leaving its result to the bell.
    """
    from test_subagent_injection_live_turn import _gateway

    started: list[Any] = []
    sessions = SessionManager(KiroCrewConfig(), provider_factory=_provider_factory(started))
    gateway = _gateway(sessions)
    injected: list[Any] = []

    async def inject(_info: Any, client: Any, *_args: Any, **_kw: Any) -> str:
        injected.append(client)
        return "noted"

    gateway._inject_with_retry = inject
    gateway._deliver_cron_response = AsyncMock()

    async def go() -> Any:
        gap_open = asyncio.Event()
        let_retry_claim = asyncio.Event()

        async def retry() -> Any:
            sessions.open_replay_gap(_KEY)
            gap_open.set()
            await let_retry_claim.wait()
            try:
                provider, _is_new, _resumed = await sessions.get_or_create(_KEY)
                sessions.release(_KEY)
                return provider
            finally:
                sessions.close_replay_gap(_KEY)

        try:
            owner = asyncio.create_task(retry())
            await finished(gap_open.wait(), "the gap opening")
            info = SubagentInfo(id="child-1", task="work", parent_session_key=_KEY)
            info.result = "done"
            info.done = True
            completion = asyncio.create_task(
                gateway._finish_subagent_cron_or_notify(
                    info,
                    announce="child-1 done",
                    body="b",
                    title="t",
                    carried=(info.id,),
                    parent_key=_KEY,
                )
            )
            await finished(
                _poll(lambda: gateway._cron_injecting.get(_KEY, 0) == 1 or completion.done()),
                "the completion's delivery",
            )
            # It waits at the gap: counted, not finished, and no runtime started for it.
            assert gateway._cron_injecting.get(_KEY) == 1 and not completion.done()
            assert started == []
            let_retry_claim.set()
            retry_provider = await finished(owner, "the retry")
            await finished(completion, "the completion")
            return retry_provider
        finally:
            await sessions.close_all()

    retry_provider = asyncio.run(go())
    assert injected == [retry_provider]
    assert started == [retry_provider]
