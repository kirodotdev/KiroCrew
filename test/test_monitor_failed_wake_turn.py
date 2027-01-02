"""A pull-request watch whose wake turn fails gets its claim back when that turn ends.

The first half drives ``_run_chat`` alone with a recording completion hook, once per
way a wake turn can end without a terminal event. The second half drives one watch
through a failed wake with the real service, controller, gateway wake path, runner
and dashboard handlers, on a clock that moves by whole minutes; the stand-ins are the
pull-request reading, the model client and the wall clock the monitor code reads.
"""

from __future__ import annotations

import asyncio
import json
import time
from contextlib import contextmanager, suppress
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from chat_test_helpers import _make_state
from dashboard_chat_helpers import _provider_mock
from monitor_controller_helpers import _Provider, _result

from kiro_crew.acp.transport_errors import (
    AcpAuthRequired,
    AcpProcessDied,
    AcpTimeoutError,
    _raise_acp_error,
)
from kiro_crew.acp.types import AcpPromptStats, TurnUsage
from kiro_crew.autonudge import AutoNudgeService, MonitorUpdateConflict
from kiro_crew.autonudge_service import monitor_records
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.chat import _run_chat
from kiro_crew.dashboard.handlers import autonudge as handlers
from kiro_crew.monitoring import completion
from kiro_crew.monitoring.completion import MonitorCompletionHook
from kiro_crew.monitoring.controller import MonitorController
from kiro_crew.monitoring.models import (
    MonitorActionCompletion,
    MonitorActionDisposition,
    MonitorBudgets,
    MonitorObservationStatus,
)
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.slack import gateway as gw
from kiro_crew.testing.clock import ManualClock

SLOT = "chat-1-123"
OWNER = "U_OWNER"
PR_ONE = "https://github.com/acme/widgets/pull/7"
PR_TWO = "https://github.com/acme/widgets/pull/8"
LIMIT_FRAME = {
    "code": -32603,
    "message": "Internal error",
    "data": "You have reached your usage limit. The monthly usage limit has been reached.",
}
PROVIDER_FRAME = {"code": -32603, "message": "Internal error", "data": "upstream overloaded"}


def _usage_limit() -> None:
    _raise_acp_error(LIMIT_FRAME)


def _provider_error() -> None:
    _raise_acp_error(PROVIDER_FRAME)


def _process_died() -> None:
    raise AcpProcessDied("the agent process exited")


def _timeout() -> None:
    raise AcpTimeoutError()


def _sign_in() -> None:
    raise AcpAuthRequired("sign in again", backend="kas")


def _stream_ends() -> None:
    """The stream returns after its text with no terminal event."""


def _runner_state(tmp_path, stream):
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    state.push_slots_update = MagicMock()
    state.context_builder = None
    state.consolidator = None
    state._hook_store = None
    state._yolo = False
    client = _provider_mock()
    client.set_mcp_report_changed_hook = MagicMock()
    client.set_mcp_consent_hook = MagicMock()
    client.settings_withheld_reason = MagicMock(return_value=None)
    client.last_prompt_stats = None
    client._client = client._handle = client._sess = client.provider = None
    client.stream = stream
    client.stream_command = stream
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    return state


class _Recorder:
    def __init__(self) -> None:
        self.records: list[MonitorActionCompletion] = []

    async def __call__(self, record: MonitorActionCompletion) -> None:
        self.records.append(record)

    def hook(self) -> MonitorCompletionHook:
        return MonitorCompletionHook("monitor1", "wake-a", self)


@pytest.fixture(autouse=True)
def _autonudge_on(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setenv("KIROCREW_AUTONUDGE", "1")


@pytest.fixture
def _no_summary(monkeypatch):
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_runner.generate_session_summary",
        AsyncMock(return_value=None),
    )


@pytest.mark.parametrize(
    "end",
    [_usage_limit, _provider_error, _process_died, _timeout, _sign_in, _stream_ends],
    ids=["usage_limit", "provider_error", "process_died", "timeout", "sign_in", "stream_ends"],
)
@pytest.mark.asyncio
async def test_a_wake_turn_with_no_terminal_event_reports_one_failure(tmp_path, _no_summary, end):
    async def _stream(_message, *_a, **_kw):
        end()
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="partial")

    state = _runner_state(tmp_path, _stream)
    slot = state.get_or_create_slot(SLOT)
    recorder = _Recorder()

    await _run_chat(state, slot, "wake", monitor_completion=recorder.hook(), _prompt_depth=1)

    assert [(r.disposition, r.input_tokens, r.output_tokens) for r in recorder.records] == [
        (MonitorActionDisposition.FAILURE, None, None)
    ]
    assert not slot.running


@pytest.mark.parametrize("end", [_usage_limit, _stream_ends], ids=["usage_limit", "stream_ends"])
@pytest.mark.asyncio
async def test_a_failed_wake_turn_reports_the_tokens_already_billed(tmp_path, _no_summary, end):
    """Counts the engine reported before the turn failed reach the watch's token budget."""

    async def _stream(_message, *_a, **_kw):
        client.last_prompt_stats = AcpPromptStats()
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="partial")
        client.last_prompt_stats.apply_prompt_token_usage(12, 4, 0, 0)
        end()

    state = _runner_state(tmp_path, _stream)
    client = state.sessions.get_or_create.return_value[0]
    slot = state.get_or_create_slot(SLOT)
    recorder = _Recorder()

    await _run_chat(state, slot, "wake", monitor_completion=recorder.hook(), _prompt_depth=1)

    assert [(r.disposition, r.input_tokens, r.output_tokens) for r in recorder.records] == [
        (MonitorActionDisposition.FAILURE, 12, 4)
    ]


@pytest.mark.parametrize("gateway_stop", [False, True], ids=["person", "gateway_stop"])
@pytest.mark.asyncio
async def test_a_cancelled_wake_turn_reports_one_cancellation(tmp_path, _no_summary, gateway_stop):
    entered = asyncio.Event()

    async def _stream(_message, *_a, **_kw):
        entered.set()
        await asyncio.Event().wait()
        yield  # pragma: no cover

    state = _runner_state(tmp_path, _stream)
    slot = state.get_or_create_slot(SLOT)
    recorder = _Recorder()
    task = asyncio.create_task(
        _run_chat(state, slot, "wake", monitor_completion=recorder.hook(), _prompt_depth=1)
    )
    try:
        await asyncio.wait_for(entered.wait(), 30)
        if gateway_stop:
            state.sessions.final_drain_started = True
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await asyncio.wait_for(task, 30)

    assert [r.disposition for r in recorder.records] == [MonitorActionDisposition.CANCELLATION]


@pytest.mark.asyncio
async def test_a_completed_wake_turn_reports_once(tmp_path, _no_summary):
    async def _stream(_message, *_a, **_kw):
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="done")
        yield LLMEvent(
            kind=EVENT_COMPLETE,
            stop_reason="end_turn",
            usage=TurnUsage(input_tokens=12, output_tokens=4),
        )

    state = _runner_state(tmp_path, _stream)
    slot = state.get_or_create_slot(SLOT)
    recorder = _Recorder()

    await _run_chat(state, slot, "wake", monitor_completion=recorder.hook(), _prompt_depth=1)

    assert [(r.disposition, r.input_tokens, r.output_tokens) for r in recorder.records] == [
        (MonitorActionDisposition.SUCCESS, 12, 4)
    ]


@pytest.mark.asyncio
async def test_a_wake_refused_before_the_provider_reports_nothing(tmp_path, _no_summary):
    async def _stream(_message, *_a, **_kw):
        _usage_limit()
        yield  # pragma: no cover

    state = _runner_state(tmp_path, _stream)
    slot = state.get_or_create_slot(SLOT)
    recorder = _Recorder()
    hook = MonitorCompletionHook(
        "monitor1", "wake-a", recorder, authorization_callback=AsyncMock(return_value=False)
    )

    await _run_chat(state, slot, "wake", monitor_completion=hook, _prompt_depth=1)

    assert not hook.accepted
    assert recorder.records == []


@pytest.mark.asyncio
async def test_a_cancel_on_the_report_is_raised_after_the_turn_hands_off(tmp_path, _no_summary):
    async def _stream(_message, *_a, **_kw):
        _usage_limit()
        yield  # pragma: no cover

    calls: list[MonitorActionDisposition] = []

    async def _cancelled_report(record: MonitorActionCompletion) -> None:
        calls.append(record.disposition)
        raise asyncio.CancelledError

    state = _runner_state(tmp_path, _stream)
    slot = state.get_or_create_slot(SLOT)
    hook = MonitorCompletionHook("monitor1", "wake-a", _cancelled_report)

    with pytest.raises(asyncio.CancelledError):
        await _run_chat(state, slot, "wake", monitor_completion=hook, _prompt_depth=1)

    assert calls == [MonitorActionDisposition.FAILURE]
    assert not slot.running


class Watch:
    """One session, one PR watch, and a clock that moves by whole minutes."""

    def __init__(self, base_dir) -> None:
        self.clock = ManualClock(start=time.time())
        self.minute = 0
        self.fail_turn = True
        self.model_turns = 0
        self.state = _runner_state(base_dir, self._stream)
        self.state.owner_id = OWNER
        self.slot = self.state.get_or_create_slot(SLOT)
        self.service = AutoNudgeService(base_dir=base_dir)
        cfg = KiroCrewConfig()
        with patch.object(cfg, "load_credentials", return_value={"KIROCREW_OWNER_ID": OWNER}):
            self.orch = gw.GatewayOrchestrator(cfg, no_dashboard=True, no_crons=True, no_open=True)
        self.orch.dashboard_state = self.state
        self.orch.autonudge_svc = self.service
        self.orch._session_tasks = {}
        self.controller = MonitorController(
            self.service,
            self.orch._fire_dashboard_nudge,
            providers={
                "github_pull_request": _Provider(_result(MonitorObservationStatus.ACTIONABLE))
            },
            clock=self.now,
        )
        self.loop_id = ""

    def now(self) -> float:
        return self.clock.time()

    @property
    def loop(self):
        return self.service.get_by_id(self.loop_id)

    async def _stream(self, _message, *_a, **_kw):
        self.model_turns += 1
        if self.fail_turn:
            _usage_limit()
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="done")
        yield LLMEvent(
            kind=EVENT_COMPLETE,
            stop_reason="end_turn",
            usage=TurnUsage(input_tokens=12, output_tokens=4),
        )

    @contextmanager
    def patched(self):
        clock = self.clock.as_time_module()
        with (
            patch.object(monitor_records, "time", clock),
            patch.object(completion, "time", clock),
            patch.object(handlers, "_autonudge_get", lambda: self.service),
            patch("kiro_crew.autonudge.get_instance", return_value=self.service),
            patch(
                "kiro_crew.dashboard.chat_runner.generate_session_summary",
                AsyncMock(return_value=None),
            ),
        ):
            try:
                yield self
            finally:
                self.service.stop()

    async def advance(self, minute: int) -> None:
        """Move the clock, running the watch's tick at each minute it is due."""
        while self.minute < minute:
            self.minute += 1
            self.clock.advance(60)
            loop = self.loop
            if loop is not None and 0 < loop.next_due_ts <= self.now():
                await self.controller.tick(loop, now=self.now())
                if self.slot.task is not None:
                    await self.slot.task

    async def after_a_failed_wake(self) -> None:
        loop = await self.service.add_monitor(
            slot_key=SLOT,
            kind="github_pull_request",
            target=PR_ONE,
            objective="review_ready",
            cadence_secs=300,
            budgets=MonitorBudgets(),
            now=self.now(),
        )
        self.loop_id = loop.id
        await self.advance(5)
        assert self.model_turns == 1, "the wake turn never reached the model"
        assert not self.slot.running

    async def call(self, handler, verb: str, body: dict | None = None) -> tuple[int, dict]:
        app = web.Application()
        app["state"] = self.state
        request = make_mocked_request(
            "PATCH" if body is not None else "POST",
            f"/api/monitors/{self.loop_id}{verb}",
            app=app,
            match_info={"monitor_id": self.loop_id},
            headers={"Content-Type": "application/json"},
        )
        request["user"] = OWNER
        request["app"] = ""
        if body is not None:
            request._read_bytes = json.dumps(body).encode()
        response = await handler(request)
        return response.status, json.loads(response.body)


@pytest.mark.asyncio
async def test_the_watch_reads_on_after_a_failed_wake(tmp_path) -> None:
    watch = Watch(tmp_path)
    with watch.patched():
        await watch.after_a_failed_wake()
        state = watch.loop.monitor
        assert not state.wake_in_flight
        assert state.agent_turns == 1
        assert state.last_completion_disposition is MonitorActionDisposition.FAILURE
        await watch.advance(40)
        assert watch.loop.active, watch.loop.monitor.stopped_reason
        assert watch.loop.monitor.probe_count > 1


async def _clear(watch: Watch) -> tuple[int, dict]:
    assert (await watch.call(handlers.api_monitor_stop, "/stop"))[0] == 200
    return await watch.call(handlers.api_monitor_clear, "/clear")


async def _restart(watch: Watch) -> tuple[int, dict]:
    assert (await watch.call(handlers.api_monitor_stop, "/stop"))[0] == 200
    return await watch.call(handlers.api_monitor_restart, "/restart")


async def _retarget(watch: Watch) -> tuple[int, dict]:
    return await watch.call(handlers.api_monitor_update, "", {"target": PR_TWO})


async def _rearm(watch: Watch) -> tuple[int, dict]:
    await watch.service.stop_monitor(watch.loop_id, by_agent=True)
    try:
        fresh = await watch.service.add_monitor(
            slot_key=SLOT,
            kind="github_pull_request",
            target=PR_TWO,
            objective="review_ready",
            cadence_secs=300,
            budgets=MonitorBudgets(),
            replace_existing=False,
            replace_stopped=True,
        )
    except MonitorUpdateConflict as exc:
        return 409, {"error": str(exc)}
    return 200, {"target": fresh.monitor.target}


@pytest.mark.parametrize(
    "repair", [_clear, _restart, _retarget, _rearm], ids=["clear", "restart", "retarget", "rearm"]
)
@pytest.mark.asyncio
async def test_the_person_can_repair_the_watch_after_a_failed_wake(tmp_path, repair) -> None:
    watch = Watch(tmp_path)
    with watch.patched():
        await watch.after_a_failed_wake()
        await watch.advance(7)
        status, body = await repair(watch)
        assert status == 200, body


@pytest.mark.asyncio
async def test_a_stop_after_a_failed_wake_leaves_no_claim_to_restore(tmp_path) -> None:
    watch = Watch(tmp_path)
    with watch.patched():
        await watch.after_a_failed_wake()
        assert (await watch.call(handlers.api_monitor_stop, "/stop"))[0] == 200
        assert not watch.loop.monitor.wake_in_flight
        watch.service.stop()
        watch.service = AutoNudgeService(base_dir=tmp_path)
        watch.service._load()
        assert not watch.loop.monitor.wake_in_flight
