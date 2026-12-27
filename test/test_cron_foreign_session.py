"""A scheduled run whose chat was switched to another agent since the last run.

Picking an agent in the job's chat leaves an idle session under the job's key. The next
run ends it and runs as the job's own agent; a session with work in flight is kept, and
the deferred run says that the agent was changed and how to get the job running.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from cron_gateway_integration_helpers import _make_gw_for_llm, _make_llm_job, _run_llm_callback

from kiro_crew.acp.client import AcpProcessDied
from kiro_crew.config import KiroCrewConfig
from kiro_crew.cron_service import foreign_session
from kiro_crew.session import SessionManager


class _Live:
    """The sessions another agent holds, ended by a reset that is not declined."""

    def __init__(
        self,
        gw: Any,
        *keys: str,
        busy: bool = False,
        error: bool = False,
        stuck: BaseException | None = None,
    ) -> None:
        self.agents = {key: "picked-agent" for key in keys}
        self.ended: list[str] = []
        self._busy, self._error, self._stuck = busy, error, stuck
        gw.sessions._get_session_agent = MagicMock(side_effect=lambda k: self.agents.get(k, ""))
        gw.sessions.reset = self._reset

    async def _reset(
        self, key: str, *, refuse_if: Any = None, expect_session: Any = None, **flags: Any
    ) -> bool:
        # A step's reload resets with ``skip_if_busy`` alone.
        assert flags["skip_if_busy"] and set(flags) <= {"skip_if_busy", "skip_if_injecting"}
        if self._stuck is not None:
            raise self._stuck
        if self._busy or (refuse_if is not None and refuse_if()):
            return False
        if self.agents.pop(key, None) is None:
            return False
        self.ended.append(key)
        if self._error:
            raise RuntimeError("shutdown failed after the session was removed")
        return True


def _dispatched(gw: Any) -> list[str]:
    return [c.kwargs["agent"] for c in gw.sessions.get_or_create.call_args_list]


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [False, True])
async def test_an_idle_session_is_ended_and_the_job_runs_as_its_own_agent(error) -> None:
    gw = _make_gw_for_llm()
    job = _make_llm_job(agent_id="job-agent")
    live = _Live(gw, f"cron:{job.id}", error=error)
    # Older than the default hold, so that work is taken as finished.
    gw.sessions.get_provider.return_value.background_launch = lambda: (3601.0, "Bash")

    result, _ = await _run_llm_callback(gw, job)

    assert live.ended == [f"cron:{job.id}"]
    assert _dispatched(gw) == ["job-agent"]
    assert result == "Agent response here"
    assert job.run_never_started is False


@pytest.mark.asyncio
async def test_a_sequence_ends_an_idle_session_of_a_step_and_runs_every_step() -> None:
    gw = _make_gw_for_llm()
    job = _make_llm_job(agent_id="", agent_sequence=["seq-a", "seq-b"])
    live = _Live(gw, f"cron:{job.id}:seq-b")

    await _run_llm_callback(gw, job)

    assert live.ended == [f"cron:{job.id}:seq-b"]
    assert _dispatched(gw) == ["seq-a", "seq-b"]


@pytest.mark.asyncio
@pytest.mark.parametrize("work", ["injection", "turn", "background job", "launch"])
@pytest.mark.parametrize("sequence", [False, True])
async def test_a_session_with_work_is_kept_and_the_run_says_why(
    monkeypatch: pytest.MonkeyPatch, work: str, sequence: bool
) -> None:
    gw = _make_gw_for_llm()
    job = _make_llm_job(agent_id="job-agent", agent_sequence=["seq-a"] * 2 if sequence else [])
    key = f"cron:{job.id}:seq-a" if sequence else f"cron:{job.id}"
    live = _Live(gw, key, busy=work == "turn")
    if work == "injection":
        gw._cron_injecting = {key: 1}
    if work == "background job":
        monkeypatch.setattr(foreign_session, "provider_running_jobs", lambda _provider: 1)
    if work == "launch":
        gw.sessions.get_provider.return_value.background_launch = lambda: (60.0, "Bash")

    result, stream = await _run_llm_callback(gw, job)

    assert result is None and live.ended == []
    stream.assert_not_awaited()
    assert job.run_never_started is True
    reason = job.last_error or ""
    assert "the agent was changed" in reason and "'picked-agent'" in reason
    assert ("'seq-a'" if sequence else "'job-agent'") in reason
    assert "stop the work in the job's chat" in reason


@pytest.mark.asyncio
@pytest.mark.parametrize("sequence", [False, True])
async def test_a_session_that_could_not_be_closed_is_not_called_work(sequence: bool) -> None:
    gw = _make_gw_for_llm()
    job = _make_llm_job(agent_id="job-agent", agent_sequence=["seq-a"] * 2 if sequence else [])
    key = f"cron:{job.id}:seq-a" if sequence else f"cron:{job.id}"
    _Live(gw, key, stuck=RuntimeError("the queue file is locked"))

    result, _ = await _run_llm_callback(gw, job)

    assert result is None and _dispatched(gw) == []
    assert job.run_never_started is True
    reason = job.last_error or ""
    assert "could not be closed" in reason and "'picked-agent'" in reason
    assert "still working" not in reason


@pytest.mark.asyncio
@pytest.mark.parametrize("sequence", [False, True])
async def test_a_deadline_while_the_session_is_ended_keeps_the_run_as_never_started(
    sequence: bool,
) -> None:
    gw = _make_gw_for_llm()
    job = _make_llm_job(agent_id="job-agent", agent_sequence=["seq-a"] * 2 if sequence else [])
    key = f"cron:{job.id}:seq-a" if sequence else f"cron:{job.id}"
    _Live(gw, key, stuck=asyncio.CancelledError())

    with pytest.raises(asyncio.CancelledError):
        await _run_llm_callback(gw, job)

    assert _dispatched(gw) == []
    assert job.run_never_started is True


def _chat_starts_first(live: _Live, *outcomes: Exception | bool, at: str = "") -> Any:
    """``get_or_create`` answering the chat's session (True) before the job's own (False)."""
    script = list(outcomes)

    async def claim(key: str, **_kwargs: Any) -> tuple[Any, bool, bool]:
        outcome = script.pop(0) if script and key.endswith(at) else False
        if isinstance(outcome, Exception):
            raise outcome
        if outcome:
            live.agents[key] = "picked-agent"
        return MagicMock(), True, False

    return claim


@pytest.mark.asyncio
@pytest.mark.parametrize("fallback", [False, True])
async def test_a_session_the_chat_starts_during_the_claim_is_given_back_and_ended(
    fallback: bool,
) -> None:
    gw = _make_gw_for_llm()
    job = _make_llm_job(agent_id="job-agent", model="some-model", approval_mode="auto")
    live = _Live(gw)
    first = [RuntimeError("model is unavailable")] if fallback else []

    result, stream = await _run_llm_callback(
        gw, job, get_or_create_side_effect=_chat_starts_first(live, *first, True)
    )

    key = f"cron:{job.id}"
    assert live.ended[0] == key
    assert _dispatched(gw) == ["job-agent"] * (len(first) + 2)
    gw.sessions.rearm_first_turn.assert_called_once()
    # The job's Trust goes to its own session alone: no claim carries it.
    gw.sessions.set_approval_policy.assert_called_once_with(key, "auto")
    assert all("approval_policy" not in c.kwargs for c in gw.sessions.get_or_create.call_args_list)
    assert stream.await_count == 1 and "Agent response here" in (result or "")
    assert job.run_never_started is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("sequence", "at", "busy", "died"),
    [
        (False, "", True, []),
        (False, "", False, []),
        (True, ":seq-a", True, []),
        (True, ":seq-b", True, []),
        # The claim is the re-run of a step whose process died before its prompt.
        (True, ":seq-a", True, [AcpProcessDied("pipe broken")]),
    ],
)
async def test_a_claim_that_keeps_another_agents_session_sends_no_prompt(
    sequence: bool, at: str, busy: bool, died: list[Exception]
) -> None:
    gw = _make_gw_for_llm()
    gw.sessions.is_busy.return_value = False
    # A pinned model: the refusal is not read as that model being unavailable.
    job = _make_llm_job(
        agent_id="model-agent",
        model="some-model",
        agent_sequence=["seq-a", "seq-b"] if sequence else [],
    )
    live = _Live(gw, busy=busy)

    result, stream = await _run_llm_callback(
        gw, job, get_or_create_side_effect=_chat_starts_first(live, *died, True, True, at=at)
    )

    assert result is None
    # The step before the refused one ran, so the run is not kept as never started.
    ran = 1 if at == ":seq-b" else 0
    assert stream.await_count == ran
    # The session given back keeps the policy the chat gave it.
    assert gw.sessions.set_approval_policy.call_count == ran
    assert job.run_never_started is (ran == 0)
    assert job.last_status == "error" and job.consecutive_failures == 0
    reason = job.last_error or ""
    assert "the agent was changed" in reason
    if ran:
        assert "'seq-b' did not start" in reason and "not retried automatically" in reason
        assert "runs again" not in reason
        return
    assert "'picked-agent'" in reason and "runs again" in reason
    assert ("still working" if busy else "kept starting a session") in reason


@pytest.mark.asyncio
async def test_a_session_that_replaces_the_foreign_one_during_the_probe_is_kept() -> None:
    def factory(*_args: Any, **_kwargs: Any) -> Any:
        provider = AsyncMock()
        provider.is_process_alive = provider.is_alive = lambda: True
        provider.context_usage_pct = lambda: 0.0
        return provider

    sessions = SessionManager(KiroCrewConfig(), provider_factory=factory)
    job = _make_llm_job()
    key = f"cron:{job.id}"

    async def switch_back(_key: str) -> bool:
        await sessions.reset(key)
        await sessions.get_or_create(key, agent="job-agent")
        sessions.release(key)
        return False

    gw = MagicMock(sessions=sessions, _cron_key_work_pending=switch_back)
    gw._retained_session_agent_mismatch.side_effect = lambda _job, k, agent: (
        None if sessions._get_session_agent(k) in ("", agent) else "picked-agent"
    )
    try:
        await sessions.get_or_create(key, agent="picked-agent")
        sessions.release(key)
        reason = await foreign_session.end_idle_foreign_session(
            gw, job, key, "job-agent", "picked-agent"
        )
        assert reason == ""
        assert sessions.get_provider(key) is not None
        assert sessions._get_session_agent(key) == "job-agent"
    finally:
        await sessions.close_all()


@pytest.mark.asyncio
async def test_a_start_that_loses_registration_leaves_the_winners_agent() -> None:
    gates = {"picked-agent": asyncio.Event(), "job-agent": asyncio.Event()}
    parked = {name: asyncio.Event() for name in gates}

    def factory(session_key: Any = None, agent: Any = None, **_kwargs: Any) -> Any:
        provider = AsyncMock()

        async def start() -> None:
            parked[agent].set()
            await gates[agent].wait()

        provider.start = start
        provider.disown_work_dir = MagicMock()
        provider.is_process_alive = provider.is_alive = lambda: True
        provider.context_usage_pct = lambda: 0.0
        return provider

    sessions = SessionManager(KiroCrewConfig(), provider_factory=factory)
    key = "cron:lj1"
    chat = asyncio.create_task(sessions.get_or_create(key, agent="picked-agent"))
    job = asyncio.create_task(sessions.get_or_create(key, agent="job-agent"))
    try:
        await asyncio.wait_for(asyncio.gather(*(p.wait() for p in parked.values())), 30)
        gates["picked-agent"].set()
        winner, _, _ = await asyncio.wait_for(chat, 30)
        gates["job-agent"].set()
        sessions.release(key)
        claimed, _, _ = await asyncio.wait_for(job, 30)
        assert claimed is winner
        assert sessions._get_session_agent(key) == "picked-agent"
        sessions.release(key)
    finally:
        chat.cancel()
        job.cancel()
        await sessions.close_all()
