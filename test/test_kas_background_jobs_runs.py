"""KAS background jobs in a model cron run and a spawn_run sub-agent.

Such a run states jobs on as a person's chat does, waits for its jobs, reads
the turns their ends start before it ends, and stops what still runs at its own
deadline (``agent_sdk.background_settle``).
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew import platform_compat
from kiro_crew.acp import kas_background_jobs as jobs
from kiro_crew.acp.provider_labels import PROVIDER_LABEL_KAS
from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent
from kiro_crew.agent_sdk import background_settle as settle
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.context_assembly import agent_spec, sections
from kiro_crew.cron_service import held_fires
from kiro_crew.testing.wait import DEFAULT_INTERVAL_SECS, async_wait_until

# Sub-agent spawns here must not queue on a memory-pressured runner.
pytestmark = pytest.mark.usefixtures("healthy_host_memory")


SID = "sid-run-1"
JOB = "job-1"
_CAPS = {"_meta": {"kiro": {"extensionMethods": list(bt.JOB_CLIENT_METHODS)}}}
#: How long a test grant lasts; it ends long before.
_GRANT_SECS = 3600


@pytest.fixture
def preview(monkeypatch):
    """``agent.agent_started_turns`` on."""
    monkeypatch.setattr(jobs, "started_turns_on", lambda cfg=None: True)
    # Kiro Crew's own job limits watch the store (the dashboard installs them).
    monkeypatch.setattr(bt.STORE, "watched", lambda: True)


class _Run:
    """A run's provider whose session started with jobs on: its wake turns and its jobs."""

    def __init__(self) -> None:
        self.pending = False
        self.cancels: list[dict[str, Any]] = []
        self.probes = 0  # how often the run's wait asked for a pending turn

    def agent_turn_pending(self) -> bool:
        self.probes += 1
        return self.pending

    def end_job(self, task_id: str = JOB, *, wake: bool = True) -> None:
        """The job ends; KAS's notification and, with *wake*, the turn it starts."""
        bt.STORE.upsert(SID, bt.BACKEND_KAS, task_id, status=bt.STATUS_COMPLETED)
        if wake:
            bt.STORE.note_wake_notification(SID, task_id)
            bt.STORE.note_wake_start(SID, object())
            self.pending = True


@pytest.fixture
def run(monkeypatch):
    provider = _Run()

    async def _job_call(p, method, params, timeout):
        assert p is provider and method == bt.METHOD_JOB_CANCEL
        provider.cancels.append(params)
        return _CONFIRMED(params)

    monkeypatch.setattr(bt, "provider_jobs_on", lambda p: p is provider)
    monkeypatch.setattr(
        bt, "provider_session", lambda p: (SID, bt.BACKEND_KAS) if p is provider else ("", "")
    )
    monkeypatch.setattr(bt, "provider_job_call", _job_call)
    monkeypatch.setattr(settle, "_POLL_SECS", DEFAULT_INTERVAL_SECS)
    return provider


def _CONFIRMED(params: dict[str, Any]) -> dict[str, Any]:
    """KAS's answer to a stop whose work ended (JOBS.md, ``_kiro/job/cancel``)."""
    return {"results": [{"jobId": params["jobId"], "wasRunning": True, "confirmed": True}]}


def _start_job(task_id: str = JOB) -> None:
    bt.STORE.upsert(
        SID,
        bt.BACKEND_KAS,
        task_id,
        status=bt.STATUS_RUNNING,
        description="build",
        started_at="2026-01-01T00:00:00+00:00",
    )


# ── which sessions get jobs, and how ──


@pytest.mark.parametrize("key", ["cron:nightly", "cron:nightly:run-7", "subagent:ab12"])
def test_with_started_turns_off_a_run_states_jobs_off_as_on_main(monkeypatch, key):
    monkeypatch.setattr(jobs, "started_turns_on", lambda cfg=None: False)
    settle.admit(key)
    try:
        assert jobs.session_gets_jobs(key, "default", _CAPS) is False
        assert bt.jobs_need_cold_start(key, "default") is False
        assert jobs.jobs_settings(False) == {"universalBackgroundTool": {"enabled": False}}
    finally:
        settle.release(key)
    assert settle.admitted(key) is False


@pytest.mark.parametrize("key", ["cron:nightly", "cron:nightly:run-7", "subagent:ab12"])
def test_a_run_that_reads_its_jobs_gets_them_with_long_calls_moved(preview, key):
    # Not admitted (an agent sequence's step, a KAS engine sub-agent): off, as on main.
    assert jobs.session_gets_jobs(key, "default", _CAPS) is False
    assert bt.jobs_need_cold_start(key, "default") is False
    settle.admit(key)
    try:
        assert jobs.session_gets_jobs(key, "default", _CAPS) is True
        assert bt.jobs_need_cold_start(key, "default") is True
    finally:
        settle.release(key)
    # As a person's own chat: without the move KAS offers no way to ask for a job.
    assert jobs.jobs_settings(True) == {
        "universalBackgroundTool": {"enabled": True, "autoMoveToBackground": True}
    }


def test_a_run_gets_no_jobs_where_kiro_crews_own_job_limits_do_not_watch(preview, monkeypatch):
    # A gateway with no dashboard installs no run-time limit, memory relief or Trust stop.
    monkeypatch.setattr(bt.STORE, "watched", lambda: False)
    settle.admit("cron:nightly")
    try:
        assert jobs.session_gets_jobs("cron:nightly", "default", _CAPS) is False
    finally:
        settle.release("cron:nightly")
    assert jobs.session_gets_jobs("dashboard:chat-1", "default", _CAPS) is True


_PROMPT = (Path(jobs.__file__).parents[1] / "config" / "prompt.md").read_text(encoding="utf-8")


def _contract(key: str, jobs_mode) -> str:
    return agent_spec._render_contract(
        "kirocrew",
        _PROMPT,
        key,
        cap_figure=lambda: "3",
        computer_use=lambda: False,
        browser=lambda: False,
        substitute_bot_name=lambda s: s,
        background_jobs=jobs_mode,
    )


@pytest.mark.parametrize("key", ["cron:nightly", "subagent:abc"])
def test_a_run_that_reads_its_jobs_is_told_the_run_waits_for_them(preview, monkeypatch, key):
    """Its long calls move to jobs by themselves (``auto_background_on``), so its
    contract tells it so, in a run's words: no person to tell, and the run, not a
    turn of its own, waits for the job."""
    from kiro_crew.agent_sdk import background_job_contract as contract

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    runtime = SimpleNamespace(_agent_capabilities=_CAPS, _harness=SimpleNamespace())
    today = _contract(key, lambda: "")
    settle.admit(key)
    try:
        assert asyncio.run(jobs.kas_jobs_on(runtime, key, "default")) is True
        assert contract.contract_jobs_mode(PROVIDER_LABEL_KAS, key) == contract.CONTRACT_JOBS_RUN
        rendered = _contract(key, lambda: agent_spec._live_background_jobs(PROVIDER_LABEL_KAS, key))
    finally:
        settle.release(key)
    expected = today.replace(
        sections.RUNTIME_PROCESS_RULE, sections.JOBS_RUN_RUNTIME_PROCESS_RULE
    ).replace(sections.WAIT_UNTIL_PID_SENTENCE, sections.JOBS_NO_SCHEDULE_WAIT_SENTENCE)
    if key.startswith("subagent:"):
        # A sub-agent reads the agent-reader span, whose line on waiting changes too.
        assert sections.AGENT_READER_WAIT_SENTENCE in today
        expected = expected.replace(
            sections.AGENT_READER_WAIT_SENTENCE, sections.JOBS_RUN_AGENT_READER_WAIT_SENTENCE
        )
    assert rendered == expected and rendered != today
    assert sections.JOBS_RUNTIME_PROCESS_RULE not in rendered
    # A person's chat keeps the chat's words.
    assert asyncio.run(jobs.kas_jobs_on(runtime, "dashboard:chat-1", "default")) is True
    assert (
        contract.contract_jobs_mode(PROVIDER_LABEL_KAS, "dashboard:chat-1")
        == contract.CONTRACT_JOBS_CHAT
    )


def test_a_chat_whose_auto_background_is_off_keeps_todays_contract(preview, monkeypatch):
    """With the switch off KAS's shell tool takes no ``start_in_background``, so the chat
    can start no job itself: its start records that (``MOVED_JOBS``), its request reads
    the switch from the same record, and its contract keeps today's words."""
    from kiro_crew.agent_sdk import background_job_contract as contract

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(jobs, "auto_background_on", lambda key, cfg=None: False)
    runtime = SimpleNamespace(_agent_capabilities=_CAPS, _harness=SimpleNamespace())
    key = "dashboard:chat-auto-off"
    today = _contract(key, lambda: "")
    assert asyncio.run(jobs.kas_jobs_on(runtime, key, "default")) is True
    assert bt.session_jobs_record(key) == contract.MOVED_JOBS
    assert jobs.moves_long_calls(key) is False
    # Jobs are still on for it: the panel and a person's move of a call still apply.
    assert contract.started_with_jobs(key) is True
    assert contract.contract_jobs_mode(PROVIDER_LABEL_KAS, key) == contract.CONTRACT_JOBS_OFF
    live = _contract(key, lambda: agent_spec._live_background_jobs(PROVIDER_LABEL_KAS, key))
    assert live == today
    monkeypatch.setattr(jobs, "auto_background_on", lambda key, cfg=None: True)
    assert asyncio.run(jobs.kas_jobs_on(runtime, key, "default")) is True
    assert bt.session_jobs_record(key) is True and jobs.moves_long_calls(key) is True
    assert contract.contract_jobs_mode(PROVIDER_LABEL_KAS, key) == contract.CONTRACT_JOBS_CHAT


def test_a_run_reads_as_many_job_turns_as_a_chat_may_take_in_an_hour():
    """One turn reads each job's end, so the caps bound a runaway, not a long task: a
    fix-and-test loop that runs its tests as jobs opens one turn for each run of them."""
    from kiro_crew.dashboard import background_tasks as dash_bt

    assert settle.MAX_RUN_WAKES == dash_bt.WAKE_CAP == 60
    assert dash_bt.GATEWAY_WAKE_CAP == 240


def test_a_run_whose_start_stated_jobs_off_keeps_todays_contract(preview, monkeypatch):
    from kiro_crew.agent_sdk import background_job_contract as contract

    monkeypatch.setattr(bt.STORE, "watched", lambda: False)
    runtime = SimpleNamespace(_agent_capabilities=_CAPS, _harness=SimpleNamespace())
    settle.admit("cron:nightly")
    try:
        assert asyncio.run(jobs.kas_jobs_on(runtime, "cron:nightly", "default")) is False
        assert (
            contract.contract_jobs_mode(PROVIDER_LABEL_KAS, "cron:nightly")
            == contract.CONTRACT_JOBS_OFF
        )
    finally:
        settle.release("cron:nightly")


def test_two_runs_on_one_key_keep_it_until_both_end():
    settle.admit("cron:nightly")
    settle.admit("cron:nightly")
    settle.release("cron:nightly")
    assert settle.admitted("cron:nightly") is True
    settle.release("cron:nightly")
    assert settle.admitted("cron:nightly") is False


# ── a cron run waits for its jobs (read_wakes) ──


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["cron:nightly", "cron:nightly:run-7"])
async def test_a_cron_runs_moved_call_ends_in_its_result_before_the_run_ends(run, key):
    # A long foreground call moved to a job; the turn its end starts carries the outcome.
    settle.admit(key)
    reads: list[str] = []

    async def read_one() -> str:
        reads.append("wake")
        run.pending = False
        return "the build passed"

    try:
        assert settle.track(key, run) is True
        _start_job()
        asyncio.get_running_loop().call_later(0.05, run.end_job)
        texts, stopped = await asyncio.wait_for(
            settle.read_wakes(key, run, settle.awake() + 30, read_one, max_wakes=10), 30
        )
    finally:
        settle.release(key)
    assert texts == ["the build passed"] and stopped == ""
    assert reads == ["wake"] and run.cancels == []


@pytest.mark.asyncio
async def test_a_run_whose_session_has_no_job_ends_at_once(run):
    settle.admit("cron:nightly")
    read_one = AsyncMock(return_value="")
    try:
        settle.track("cron:nightly", run)
        # It never waits: a wait would call this.
        settle._EVENTS["cron:nightly"].wait = AsyncMock(side_effect=AssertionError("waited"))
        texts, stopped = await settle.read_wakes(
            "cron:nightly", run, settle.awake() + 30, read_one, max_wakes=10
        )
    finally:
        settle.release("cron:nightly")
    assert (texts, stopped) == ([], "")
    read_one.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_session_that_started_with_jobs_off_waits_for_nothing(run, monkeypatch):
    monkeypatch.setattr(bt, "provider_jobs_on", lambda p: False)
    settle.admit("cron:nightly")
    try:
        assert settle.track("cron:nightly", run) is False
        _start_job()
        texts, stopped = await settle.read_wakes(
            "cron:nightly", run, settle.awake() + 30, AsyncMock(), max_wakes=10
        )
    finally:
        settle.release("cron:nightly")
    assert (texts, stopped) == ([], "") and run.cancels == []


@pytest.mark.asyncio
async def test_at_its_deadline_a_cron_run_stops_its_jobs_and_says_which(run):
    settle.admit("cron:nightly")
    try:
        settle.track("cron:nightly", run)
        _start_job()
        texts, stopped = await asyncio.wait_for(
            settle.read_wakes(
                "cron:nightly", run, settle.awake() + 0.05, AsyncMock(), max_wakes=10
            ),
            30,
        )
    finally:
        settle.release("cron:nightly")
    assert texts == []
    assert "Kiro Crew stopped 1" in stopped and "time limit" in stopped and '"build"' in stopped
    assert run.cancels == [{"jobId": JOB}]
    assert bt.STORE.get(SID, JOB).stop_reason == bt.STOP_RUN_DEADLINE


@pytest.mark.asyncio
async def test_past_its_turn_cap_a_cron_run_stops_its_jobs(run):
    settle.admit("cron:nightly")

    async def read_one() -> str:
        # Each turn reads one job's end; a second job keeps running and checks in.
        run.pending = False
        asyncio.get_running_loop().call_later(0.02, setattr, run, "pending", True)
        return "still going"

    try:
        settle.track("cron:nightly", run)
        _start_job("job-2")
        run.pending = True
        texts, stopped = await asyncio.wait_for(
            settle.read_wakes("cron:nightly", run, settle.awake() + 30, read_one, max_wakes=2),
            30,
        )
    finally:
        settle.release("cron:nightly")
    assert texts == ["still going", "still going"]
    assert "most turns" in stopped and run.cancels == [{"jobId": "job-2"}]


@pytest.mark.asyncio
async def test_past_its_turn_cap_a_run_says_a_finished_jobs_turn_went_unread(run):
    # The last job ended and its turn waits, but the run may read no more: no job is
    # left to stop, and the result still says an outcome is missing.
    settle.admit("cron:nightly")
    try:
        settle.track("cron:nightly", run)
        _start_job()
        run.end_job()
        texts, stopped = await settle.read_wakes(
            "cron:nightly", run, settle.awake() + 30, AsyncMock(), max_wakes=0
        )
    finally:
        settle.release("cron:nightly")
    assert texts == [] and run.cancels == []
    assert "was not read" in stopped and "stopped" not in stopped


@pytest.mark.asyncio
async def test_a_wake_turn_that_fails_is_named_in_the_result_not_raised(run):
    # The run's own prompt already ran: a failed wake read must not send it again.
    settle.admit("cron:nightly")
    try:
        settle.track("cron:nightly", run)
        _start_job()
        run.pending = True
        texts, stopped = await asyncio.wait_for(
            settle.read_wakes(
                "cron:nightly",
                run,
                settle.awake() + 30,
                AsyncMock(side_effect=RuntimeError("the engine exited")),
                max_wakes=10,
            ),
            30,
        )
    finally:
        settle.release("cron:nightly")
    assert texts == [] and "could not read" in stopped and "the engine exited" in stopped
    assert run.cancels == [{"jobId": JOB}]


@pytest.mark.asyncio
async def test_a_stop_the_engine_does_not_confirm_is_not_called_stopped(run, monkeypatch):
    async def _no_answer(p, method, params, timeout):
        run.cancels.append(params)
        return None

    monkeypatch.setattr(bt, "provider_job_call", _no_answer)
    settle.admit("cron:nightly")
    try:
        settle.track("cron:nightly", run)
        _start_job()
        texts, stopped = await asyncio.wait_for(
            settle.read_wakes("cron:nightly", run, settle.awake(), AsyncMock(), max_wakes=10),
            30,
        )
    finally:
        settle.release("cron:nightly")
    assert "did not confirm" in stopped and "Kiro Crew stopped" not in stopped
    # Not recorded as Kiro Crew's stop: the job counts against every limit again.
    assert bt.STORE.get(SID, JOB).stop_reason is None


@pytest.mark.asyncio
async def test_a_run_already_inside_its_margin_waits_for_no_stop_and_release_asks(run):
    settle.admit("cron:nightly")
    try:
        settle.track("cron:nightly", run)
        _start_job()
        texts, stopped = await settle.read_wakes(
            "cron:nightly", run, settle.awake() - 60, AsyncMock(), max_wakes=10, stop_secs=10
        )
        assert run.cancels == [] and "asks the engine to stop them as the run ends" in stopped
        assert "did not confirm" not in stopped
    finally:
        settle.release("cron:nightly")
    # The run's end asks KAS to stop what is left.
    await async_wait_until(lambda: run.cancels)
    assert run.cancels == [{"jobId": JOB}]


@pytest.mark.asyncio
async def test_a_wake_turn_past_the_runs_deadline_is_cut_and_its_jobs_stopped(run):
    settle.admit("cron:nightly")
    hang = asyncio.Event()

    async def read_one() -> str:
        await hang.wait()  # a wake turn that would outlast the run
        return ""

    try:
        settle.track("cron:nightly", run)
        _start_job()
        run.pending = True
        texts, stopped = await asyncio.wait_for(
            settle.read_wakes("cron:nightly", run, settle.awake() + 0.05, read_one, max_wakes=10),
            30,
        )
    finally:
        settle.release("cron:nightly")
    assert texts == [] and "time limit" in stopped and run.cancels == [{"jobId": JOB}]
    assert "Kiro Crew stopped 1" in stopped and "was not read" in stopped


# ── a sub-agent's next prompt (run_next_wake) ──


@pytest.mark.asyncio
async def test_a_sub_agent_with_no_turn_left_stops_its_jobs_and_says_so(run):
    settle.admit("subagent:ab12")
    try:
        settle.track("subagent:ab12", run)
        _start_job()
        run.pending = True
        ended = SimpleNamespace(stop_reason="end_turn")
        wake, note = await settle.run_next_wake("subagent:ab12", run, 600.0, 60.0, 5, 5, ended)
    finally:
        settle.release("subagent:ab12")
    assert wake is False and "turn limit, 5" in note
    # The run ends as unfinished work, not a plain success.
    assert ended.stop_reason == settle.WAKE_UNFINISHED
    assert run.cancels == [{"jobId": JOB}]


@pytest.mark.asyncio
async def test_a_sub_agent_over_a_limit_of_its_own_stops_its_jobs_at_once(run):
    settle.admit("subagent:ab12")
    try:
        settle.track("subagent:ab12", run)
        _start_job()
        ended = SimpleNamespace(stop_reason="end_turn")
        # Time and turns are both left: only the caller's reason ends the wait.
        wake, note = await settle.run_next_wake(
            "subagent:ab12",
            run,
            float("inf"),
            60.0,
            0,
            sys.maxsize,
            ended,
            stop_why="the run reached its credit budget",
        )
    finally:
        settle.release("subagent:ab12")
    assert wake is False and "(the run reached its credit budget)" in note
    assert ended.stop_reason == settle.WAKE_UNFINISHED
    assert run.cancels == [{"jobId": JOB}]


@pytest.mark.asyncio
async def test_a_sub_agent_past_its_deadline_stops_its_jobs(run):
    settle.admit("subagent:ab12")
    try:
        settle.track("subagent:ab12", run)
        _start_job()
        # 61 s left, 60 s kept to report: it waits 1 s, then stops the job in the reserve.
        wake, note = await settle.run_next_wake("subagent:ab12", run, 61.0, 60.0, 0, 5)
    finally:
        settle.release("subagent:ab12")
    assert wake is False and "time limit" in note
    assert bt.STORE.get(SID, JOB).stop_reason == bt.STOP_RUN_DEADLINE


async def _subagent(
    run: _Run, *, end_job: bool, stop_reason: str = "end_turn"
) -> tuple[Any, Any, list[str]]:
    """Spawn one sub-agent whose first prompt starts a job; its provider, record, events."""
    from subagent_helpers import _mock_ctx_builder, _mock_sessions

    from kiro_crew.subagent import SubagentManager

    events: list[str] = []
    sessions = _mock_sessions()
    provider = sessions.get_or_create.return_value[0]

    async def _main(*_a: object, **_kw: object):
        _start_job()
        if end_job:
            asyncio.get_running_loop().call_later(0.05, run.end_job)
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="started the build.")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason=stop_reason)

    async def _wake(*_a: object, **_kw: object):
        run.pending = False
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="the build passed.")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    provider.stream = MagicMock(side_effect=_main)
    provider.stream_unsolicited = MagicMock(side_effect=_wake)
    provider.agent_turn_pending = run.agent_turn_pending
    run.provider = provider

    async def _event(etype: str, _info: object, _extra: dict) -> None:
        events.append(etype)

    manager = SubagentManager(
        sessions=sessions, ctx_builder=_mock_ctx_builder(), on_event=_event, is_yolo=lambda: True
    )
    return provider, manager, events


@pytest.fixture
def run_provider(run, monkeypatch, close_subagent_managers):
    """``run``, whose provider is the sub-agent's own mocked session; each manager it
    builds is closed after the test (``close_subagent_managers``)."""
    monkeypatch.setattr(bt, "provider_jobs_on", lambda p: p is getattr(run, "provider", None))
    monkeypatch.setattr(
        bt,
        "provider_session",
        lambda p: (SID, bt.BACKEND_KAS) if p is getattr(run, "provider", None) else ("", ""),
    )

    async def _job_call(p, method, params, timeout):
        run.cancels.append(params)
        return _CONFIRMED(params)

    monkeypatch.setattr(bt, "provider_job_call", _job_call)
    return run


@pytest.mark.asyncio
async def test_a_sub_agents_moved_call_ends_in_its_one_report(run_provider):
    # A long foreground call moved to a job: one report, after the turn its end starts.
    provider, manager, events = await _subagent(run_provider, end_job=True)
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        info = manager.spawn("build it", parent_session_key="dashboard:parent")
        await asyncio.wait_for(manager._tasks[info.id], 30)
    assert events.count("subagent_done") == 1
    assert provider.stream.call_count == 1 and provider.stream_unsolicited.call_count == 1
    # The answers of the two turns stand apart.
    assert info.result == "started the build.\n\nthe build passed."
    assert info.turns == 1 and not info.error


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("timeout_secs", "turn_limit", "seconds_left", "margin", "turns_allowed"),
    [
        # 0 is "no limit" on a sub-agent: no deadline to wait by, a turn for every wake.
        (0, 0, float("inf"), 60.0, sys.maxsize),
        (0, 7, float("inf"), 60.0, 7),
        (300, 0, 300.0, 30.0, sys.maxsize),
        (10_800, 1_000, 10_800.0, 60.0, 1_000),
    ],
)
async def test_a_sub_agents_job_wait_reads_zero_as_no_limit(
    monkeypatch, timeout_secs, turn_limit, seconds_left, margin, turns_allowed
):
    from kiro_crew.subagent import SubagentInfo
    from kiro_crew.subagent_manager import turn_support

    asked: list[tuple[tuple[object, ...], dict[str, object]]] = []

    async def _run_next_wake(*args: object, **kwargs: object) -> tuple[bool, str]:
        asked.append((args, kwargs))
        return False, ""

    monkeypatch.setattr(settle, "run_next_wake", _run_next_wake)
    info = SubagentInfo(id="a1", task="build it")
    info.timeout_secs = timeout_secs  # no execution scope: the whole budget is left
    sent = ("subagent:a1", "client", seconds_left, margin, 3, turns_allowed, None)

    assert await turn_support.jobs_wait(info, "subagent:a1", "client", 3, turn_limit, None) == (
        False,
        "",
    )
    await turn_support.jobs_wait(info, "subagent:a1", "client", 3, turn_limit, None, True)
    # A run over its credit budget passes the reason; the same numbers either way.
    assert asked == [
        (sent, {"stop_why": ""}),
        (sent, {"stop_why": "the run reached its credit budget"}),
    ]
    assert info._jobs_wait is False


@pytest.mark.asyncio
async def test_a_sub_agent_over_its_credit_budget_does_not_wait_for_its_job(run_provider):
    # No deadline and no turn limit: the credit budget is the limit left, and a run that
    # crossed it on its last prompt ends, its job stopped, not held by a job that never ends.
    provider, manager, _events = await _subagent(run_provider, end_job=False)
    manager._default_max_credits = 5.0
    real = provider.stream.side_effect

    async def _spends(*a: object, **kw: object):
        next(iter(manager._agents.values())).credits = 9.0
        async for event in real(*a, **kw):
            yield event

    provider.stream = MagicMock(side_effect=_spends)
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        info = manager.spawn("build it", parent_session_key="dashboard:parent")
        await asyncio.wait_for(manager._tasks[info.id], 30)
    assert provider.stream_unsolicited.call_count == 0
    assert "started the build." in info.result
    assert "(the run reached its credit budget)" in info.result
    # Stopped as the run's own stop. This double sends no frame for the job's end, so the
    # run's release asks the engine once more: every ask names the one job.
    assert bt.STORE.get(SID, JOB).stop_reason == bt.STOP_RUN_DEADLINE
    assert run_provider.cancels and all(c == {"jobId": JOB} for c in run_provider.cancels)


@pytest.mark.asyncio
async def test_a_sub_agent_waiting_on_its_job_is_not_flagged_stalled(run_provider, monkeypatch):
    # Quiet while its job runs: the idle-stall flag skips it, and only while it waits.
    from kiro_crew.agent_sdk import background_settle as settle

    provider, manager, _events = await _subagent(run_provider, end_job=True)
    manager._stall_idle_secs, seen = 1, []
    real = settle.run_next_wake

    async def _checked(*a: object, **kw: object):
        info = next(iter(manager._agents.values()))
        info.last_activity, info._stall_suspect_at = 0.0, 1.0
        info._exec_started_mono = None
        await manager._maybe_flag_stall(info.id, info, 10_000.0)
        seen.append((info._jobs_wait, info.stalled))
        return await real(*a, **kw)

    monkeypatch.setattr(settle, "run_next_wake", _checked)
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        info = manager.spawn("build it", parent_session_key="dashboard:parent")
        await asyncio.wait_for(manager._tasks[info.id], 30)
    assert seen and all(s == (True, False) for s in seen)
    assert info._jobs_wait is False and "the build passed." in info.result


@pytest.mark.asyncio
async def test_a_sub_agent_whose_prompt_failed_reads_no_wake_and_stops_its_job(run_provider):
    # A later wake must not turn a failed prompt into a successful run.
    provider, manager, events = await _subagent(
        run_provider, end_job=False, stop_reason="max_tokens"
    )
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        info = manager.spawn("build it", parent_session_key="dashboard:parent")
        await asyncio.wait_for(manager._tasks[info.id], 30)
        await async_wait_until(lambda: run_provider.cancels)
    assert provider.stream_unsolicited.call_count == 0 and info.turns == 0
    assert events.count("subagent_done") == 1 and run_provider.cancels == [{"jobId": JOB}]


@pytest.mark.asyncio
async def test_a_sub_agents_failed_job_turn_is_gone_on_from_once(run_provider, monkeypatch):
    # KAS starts no turn again for that end: the run sends one prompt, and ends on its answer.
    provider, manager, events = await _subagent(run_provider, end_job=True)
    monkeypatch.setattr(settle, "FAILED_WAKE_SETTLE_SECS", 0.0, raising=False)
    first, prompts = provider.stream.side_effect, []

    async def _main(prompt: object, *_a: object, **_kw: object):
        prompts.append(str(prompt))
        if len(prompts) == 1:
            async for event in first():
                yield event
            return
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="the build passed.")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    async def _failed_wake(*_a: object, **_kw: object):
        run_provider.pending = False
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="The build")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="error")

    provider.stream = MagicMock(side_effect=_main)
    provider.stream_unsolicited = MagicMock(side_effect=_failed_wake)
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        info = manager.spawn("build it", parent_session_key="dashboard:parent")
        await asyncio.wait_for(manager._tasks[info.id], 30)
    assert provider.stream_unsolicited.call_count == 1
    assert len(prompts) == 2 and settle.FAILED_WAKE_PROMPT in prompts[1]
    assert "started the build." in info.result
    # The failed turn's text is not glued to the answer of the prompt that goes on.
    assert info.result.endswith("The build\n\nthe build passed.")
    assert events.count("subagent_done") == 1 and not info.error


@pytest.mark.asyncio
async def test_stopping_the_parent_stops_its_sub_agents_job(run_provider):
    provider, manager, events = await _subagent(run_provider, end_job=False)
    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        info = manager.spawn("build it", parent_session_key="dashboard:parent")
        await async_wait_until(lambda: provider.stream.call_count == 1)
        # The run's turn ended and it now waits for its job.
        await async_wait_until(lambda: run_provider.probes > 1)
        assert not manager._tasks[info.id].done()
        await manager.cancel_for_parent("dashboard:parent")
        await async_wait_until(lambda: run_provider.cancels)
    assert run_provider.cancels == [{"jobId": JOB}]
    assert provider.stream_unsolicited.call_count == 0


# ── the wake turn goes through the turn's own path (stream_and_collect) ──


@pytest.mark.asyncio
async def test_a_wake_turn_is_read_not_sent_and_its_text_collected():
    from kiro_crew.llm_helpers import stream_and_collect

    async def _wake():
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="job done")
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

    provider = SimpleNamespace(
        stream_unsolicited=MagicMock(side_effect=_wake),
        stream=MagicMock(side_effect=AssertionError("a wake turn sends nothing")),
    )
    text = await stream_and_collect(provider, "", agent_started=True)
    assert text == "job done"
    provider.stream.assert_not_called()


# ── the deadline a waiting cron run keeps (held_fires) ──


def test_a_run_waits_until_its_own_budget_less_a_margin(monkeypatch):
    from kiro_crew import platform_compat
    from kiro_crew.cron_service.claims import RUN_CLAIM

    monkeypatch.setattr(platform_compat, "awake_now", lambda: 1000.0)
    job = SimpleNamespace(  # flake-ok: the budget under test, not a wait
        timeout_secs=1800, kind="message", payload_kind="message"
    )
    monkeypatch.setattr("kiro_crew.cron_service.execution.effective_wake_budget", lambda _job: 1800)
    # Armed 100 s ago (after any jitter wait): 1800 - 100 - 60 left.
    previous = RUN_CLAIM.get()
    armed = SimpleNamespace(deadline_awake=2700.0)  # flake-ok: a fake clock point
    RUN_CLAIM.set(("j1", armed))
    try:
        until, margin = held_fires.background_jobs_until(job)
    finally:
        RUN_CLAIM.set(previous)
    assert (until, margin) == (2700.0 - 60.0, 60.0)  # on the awake clock


# ── Kiro Crew's own stops reach a run's jobs (dashboard.background_tasks) ──


def test_a_run_job_started_under_a_timed_grant_stops_when_the_grant_ends(run, monkeypatch):
    from kiro_crew.dashboard import background_tasks as dash_bt

    state = SimpleNamespace(_slots={}, _background_tasks=set())
    stopped: list[str] = []
    monkeypatch.setattr(
        dash_bt, "crew_stop", lambda _s, _sid, task, reason, _n: stopped.append(task.id) or True
    )
    bt.STORE.add_global_listener(dash_bt._on_any_change(state))
    settle.admit("cron:nightly")
    try:
        settle.track("cron:nightly", run)
        # No chat card recorded its call: under a time-limited grant it is tied to it.
        monkeypatch.setattr(dash_bt, "_timed_grant_active", lambda: True)
        _start_job("under")
        monkeypatch.setattr(dash_bt, "_timed_grant_active", lambda: False)
        assert dash_bt.on_timed_grant_expired(state) == 1
        assert stopped == ["under"]
        # A call the ended grant approved that moves to a job only now: stopped at once.
        _start_job("moved-late")
        assert stopped == ["under", "moved-late"]
    finally:
        settle.release("cron:nightly")
    # A run that starts after the grant ended is not touched by it.
    settle.admit("cron:later")
    try:
        settle.track("cron:later", run)
        _start_job("after")
    finally:
        settle.release("cron:later")
    assert stopped == ["under", "moved-late"]


@pytest.mark.asyncio
async def test_a_job_whose_engine_stopped_is_named_in_the_result(run, monkeypatch):
    # The engine exited while the job ran: no turn comes, and its outcome is unknown.
    monkeypatch.setattr(  # flake-ok: a lost job's grace; nothing waits on it
        settle, "WAKE_GRACE_SECS", 0.05
    )
    settle.admit("cron:nightly")
    try:
        settle.track("cron:nightly", run)
        _start_job()
        bt.STORE.upsert(SID, bt.BACKEND_KAS, JOB, status=bt.STATUS_OUTCOME_UNKNOWN)
        marks: list[str] = []
        texts, note = await asyncio.wait_for(
            settle.read_wakes(
                "cron:nightly",
                run,
                settle.awake() + 30,
                AsyncMock(),
                max_wakes=10,
                on_unsettled=lambda: marks.append("unsettled"),
            ),
            30,
        )
    finally:
        settle.release("cron:nightly")
    assert texts == [] and "not known" in note and '"build"' in note
    assert marks == ["unsettled"]  # an unknown outcome is not a finished run


@pytest.mark.asyncio
async def test_a_lost_job_is_named_at_the_deadline_and_an_earlier_runs_is_not(run):
    bt.STORE.upsert(SID, bt.BACKEND_KAS, "old", status=bt.STATUS_OUTCOME_UNKNOWN)
    settle.admit("cron:nightly")
    try:
        settle.track("cron:nightly", run)  # "old" ended before this run
        _start_job()
        _start_job("lost")
        bt.STORE.upsert(SID, bt.BACKEND_KAS, "lost", status=bt.STATUS_OUTCOME_UNKNOWN)
        texts, note = await asyncio.wait_for(
            settle.read_wakes("cron:nightly", run, settle.awake(), AsyncMock(), max_wakes=10),
            30,
        )
    finally:
        settle.release("cron:nightly")
    assert "time limit" in note and "not known" in note
    assert note.count('"build"') == 2 and '"old"' not in note  # never the earlier run's
    assert run.cancels == [{"jobId": JOB}]


@pytest.mark.asyncio
async def test_a_late_moved_job_after_a_grant_ended_is_stopped_once(run, monkeypatch):
    # The real stop: its own mark notifies the listener again, which must not re-stop.
    from kiro_crew.dashboard import background_tasks as dash_bt

    state = SimpleNamespace(_slots={}, _background_tasks=set())
    bt.STORE.add_global_listener(dash_bt._on_any_change(state))
    monkeypatch.setattr(dash_bt, "_timed_grant_active", lambda: False)
    settle.admit("cron:nightly")
    try:
        settle.track("cron:nightly", run)
        dash_bt.on_timed_grant_expired(state)  # a grant ends during the run
        _start_job()
        await async_wait_until(lambda: run.cancels)
        for _ in range(20):  # let any second stop the listener queued run
            await asyncio.sleep(0)
    finally:
        settle.release("cron:nightly")
    assert run.cancels == [{"jobId": JOB}]
    assert bt.STORE.get(SID, JOB).stop_reason == bt.STOP_TRUST_EXPIRED


@pytest.mark.asyncio
async def test_a_grant_that_lapsed_unread_stops_the_job_whose_first_update_reads_it(run):
    # Nothing read the grant after its deadline, so the job's own first update is the
    # read that ends it: that end counts for this job.
    from kiro_crew.dashboard import background_tasks as dash_bt
    from kiro_crew.safety_override import safety_override

    state = SimpleNamespace(
        _slots={},
        _background_tasks=set(),
        sessions=SimpleNamespace(get_provider=lambda _key: None),
        broadcast_ws=lambda *_args: None,
    )
    grant = safety_override()
    assert grant.activate("dashboard", _GRANT_SECS).active
    dash_bt.install(state)
    settle.admit("cron:nightly")
    try:
        settle.track("cron:nightly", run)
        grant._expires_at = platform_compat.deadline_now() - 1  # past its deadline, not read yet
        _start_job()
        await async_wait_until(lambda: run.cancels)
    finally:
        settle.release("cron:nightly")
        dash_bt.uninstall()
    assert run.cancels == [{"jobId": JOB}]
    assert bt.STORE.get(SID, JOB).stop_reason == bt.STOP_TRUST_EXPIRED


@pytest.mark.asyncio
async def test_a_wait_that_ends_unsettled_tells_the_caller_and_one_that_settles_does_not(run):
    marks: list[str] = []
    settle.admit("cron:nightly")
    try:
        settle.track("cron:nightly", run)
        _start_job()
        run.end_job()  # a wake is queued, but the run is already past its cutoff
        await settle.read_wakes(
            "cron:nightly",
            run,
            settle.awake() - 1,
            AsyncMock(),
            max_wakes=10,
            on_unsettled=lambda: marks.append("unsettled"),
        )
        assert marks == ["unsettled"]
        # A wait with nothing left to read settles: no call.
        run.pending = False
        await settle.read_wakes(
            "cron:nightly",
            run,
            settle.awake() + 30,
            AsyncMock(),
            max_wakes=10,
            on_unsettled=lambda: marks.append("again"),
        )
    finally:
        settle.release("cron:nightly")
    assert marks == ["unsettled"]


@pytest.mark.asyncio
async def test_a_deadline_with_no_time_left_keeps_a_stop_already_in_progress(run):
    settle.admit("cron:nightly")
    try:
        settle.track("cron:nightly", run)
        _start_job()
        bt.STORE.mark_crew_stop(SID, JOB, bt.STOP_TRUST_EXPIRED, "trust ended")
        await settle.read_wakes(
            "cron:nightly", run, settle.awake() - 60, AsyncMock(), max_wakes=10, stop_secs=10
        )
        assert bt.STORE.get(SID, JOB).stop_reason == bt.STOP_TRUST_EXPIRED
    finally:
        settle.release("cron:nightly")


@pytest.mark.asyncio
async def test_a_wake_read_cut_at_the_cutoff_keeps_what_it_streamed():
    from kiro_crew.session_directive import _REFUSAL_SENTINEL
    from kiro_crew.slack import gateway as gw

    stall, seen = asyncio.Event(), asyncio.Event()

    class _Wake:
        async def stream_unsolicited(self, **_kw: Any):
            yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="the build passed")
            yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="\n" + _REFUSAL_SENTINEL)
            seen.set()
            await stall.wait()  # stalls after streaming its outcome

    read = asyncio.ensure_future(
        gw._cron_stream_with_posttoken_resume(
            _Wake(), "", job_name="t1", directive_refusals=[], agent_started=True
        )
    )
    await asyncio.wait_for(seen.wait(), 30)
    read.cancel()
    with pytest.raises(asyncio.CancelledError) as cut:
        await read
    assert getattr(cut.value, "partial_output", "") == "the build passed"


def test_a_runs_start_and_a_grants_end_are_ordered_on_a_coarse_clock(monkeypatch):
    # Windows' monotonic clock ticks about every 16 ms: two reads can be equal.
    monkeypatch.setattr(settle, "time", SimpleNamespace(monotonic=lambda: 100.0))
    first, second = settle.stamp(), settle.stamp()
    assert second > first >= 100.0


@pytest.mark.asyncio
async def test_a_wake_read_the_engine_ends_keeps_what_it_streamed():
    from kiro_crew.slack import gateway as gw

    class _Wake:
        async def stream_unsolicited(self, **_kw: Any):
            yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="the build passed")
            raise RuntimeError("the engine exited")

    with pytest.raises(RuntimeError) as ended:
        await gw._cron_stream_with_posttoken_resume(
            _Wake(), "", job_name="t1", directive_refusals=[], agent_started=True
        )
    assert getattr(ended.value, "partial_output", "") == "the build passed"


@pytest.mark.asyncio
async def test_a_wake_read_whose_error_names_a_partial_keeps_the_folded_text():
    # A timeout names its own partial; the wake's is the folded text it delivered.
    from kiro_crew.session_directive import _REFUSAL_SENTINEL
    from kiro_crew.slack import gateway as gw

    class _Timeout(RuntimeError):
        partial_output = "raw"

    class _Wake:
        async def stream_unsolicited(self, **_kw: Any):
            yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="the build passed")
            yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="\n" + _REFUSAL_SENTINEL)
            raise _Timeout("timed out")

    with pytest.raises(_Timeout) as ended:
        await gw._cron_stream_with_posttoken_resume(
            _Wake(), "", job_name="t1", directive_refusals=[], agent_started=True
        )
    assert ended.value.partial_output == "the build passed"


@pytest.mark.asyncio
async def test_a_job_a_report_turn_starts_after_the_run_ended_is_stopped_and_named(run):
    settle.admit("cron:nightly")
    try:
        settle.track("cron:nightly", run)
    finally:
        settle.release("cron:nightly")
    _start_job()  # a sub-agent's report turn on the kept session starts a job
    text = await settle.stop_after_run(run, "the report")
    assert text.startswith("the report") and '"build"' in text
    assert run.cancels[-1] == {"jobId": JOB}
    bt.STORE.upsert(SID, bt.BACKEND_KAS, JOB, status=bt.STATUS_COMPLETED)  # KAS confirms
    assert await settle.stop_after_run(run, "the next") == "the next"


def test_one_turn_that_tells_of_two_jobs_leaves_neither_to_wait_for(run):
    settle.admit("cron:nightly")
    try:
        settle.track("cron:nightly", run)
        for job in (JOB, "job-2"):
            bt.STORE.upsert(SID, bt.BACKEND_KAS, job, status=bt.STATUS_COMPLETED)
            bt.STORE.note_wake_notification(SID, job)
        assert bt.STORE.note_wake_start(SID, object()) is True
        settle.begin_wake("cron:nightly", run)
        assert settle._unread_end("cron:nightly", SID) is False
    finally:
        settle.release("cron:nightly")


def test_a_check_in_turn_for_a_running_job_leaves_its_end_to_read(run):
    # KAS checks in on a running job: that turn is not the job's outcome.
    settle.admit("cron:nightly")
    try:
        settle.track("cron:nightly", run)
        _start_job()
        bt.STORE.note_wake_notification(SID, JOB)
        assert bt.STORE.note_wake_start(SID, object()) is True
        settle.begin_wake("cron:nightly", run)
        run.end_job(wake=False)
        assert settle._unread_end("cron:nightly", SID) is True
    finally:
        settle.release("cron:nightly")
