"""Turn timing markers: the per-turn ``turn_timing`` record and its log line."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_runner_coverage_helpers import _complete, _drive, _runner_state, _set_stream, _slot
from chat_test_helpers import _make_app
from test_chat_send_echo_scope import _SLOT, echo_state  # noqa: F401 -- fixture

import kiro_crew.memory_startup as memory_startup_mod
from kiro_crew import start_priority, turn_timing
from kiro_crew.acp.types import EVENT_TEXT_CHUNK
from kiro_crew.dashboard import token_auth
from kiro_crew.providers.base import LLMEvent
from kiro_crew.testing.wait import finished

_FIELDS = (
    "handler_ms",
    "task_start_ms",
    "pre_admit_ms",
    "memory_wait_ms",
    "admit_prelude_ms",
    "pre_claim_ms",
    "claim_ms",
    "build_prompt_ms",
    "dispatch_prep_ms",
    "build_admission_ms",
    "replay_ms",
    "inputs_ms",
    "prewarm_ms",
    "context_build_ms",
    "build_finish_ms",
    "dispatch_gates_ms",
    "first_event_ms",
    "first_visible_ms",
    "cold_start_wait_ms",
    "spawn_admission_wait_ms",
    "session_new_wait_ms",
    "spawn_init_ms",
    "session_new_ms",
    "set_model_ms",
    "exec_q0",
    "exec_q_claim",
    "is_new",
    "resumed",
    "priority",
)

# Names that would mean a wait duration or a gate depth reached a frame.
_LEAK_MARKERS = ("wait_ms", "exec_q", "start_queue", "queue_wait")


@pytest.fixture
def timing_on(monkeypatch, caplog):
    monkeypatch.setattr(turn_timing, "ENABLED", True)
    caplog.set_level(logging.INFO, logger="kiro_crew.turn_timing")
    return caplog


def _lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "kiro_crew.turn_timing"]


def _fields(line: str) -> dict[str, str]:
    return dict(part.split("=", 1) for part in line.split()[1:])


def _import_level(flag: str | None) -> str:
    env = {k: v for k, v in os.environ.items() if k != "KIROCREW_TURN_TIMING"}
    if flag is not None:
        env["KIROCREW_TURN_TIMING"] = flag
    code = (
        "import logging; from kiro_crew import turn_timing as t; "
        "print(t.ENABLED, logging.getLogger('kiro_crew.turn_timing').level)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert out.returncode == 0, out.stderr
    return out.stdout.strip().splitlines()[-1]


def test_flag_off_leaves_logger_level_alone_and_flag_on_sets_info():
    assert _import_level(None) == f"False {logging.NOTSET}"
    assert _import_level("1") == f"True {logging.INFO}"


def test_flag_off_logs_no_marker_line(monkeypatch, caplog):
    monkeypatch.setattr(turn_timing, "ENABLED", False)
    caplog.set_level(logging.INFO, logger="kiro_crew.turn_timing")

    async def turn():
        turn_timing.begin("s", "sse")
        turn_timing.mark("dispatched")
        turn_timing.ensure("s", "runner")
        turn_timing.emit("visible")
        turn_timing.sse_first_frame("s")

    asyncio.run(turn())
    assert _lines(caplog) == []


@pytest.mark.asyncio
async def test_runner_turn_logs_one_line_with_every_field(tmp_path, timing_on, monkeypatch):
    import kiro_crew.memory_startup as memory_startup

    state, client = _runner_state(tmp_path)
    published: list[tuple[str, object]] = []
    state.broadcast_ws = MagicMock(side_effect=lambda kind, data: published.append((kind, data)))
    _set_stream(client, [LLMEvent(kind=EVENT_TEXT_CHUNK, text="hi"), _complete()])
    # The record's clock moves only while the turn sits in the memory wait, so the
    # span it reports is exact whatever the host's timer resolution or load.
    clock = {"now": 1000.0}
    monkeypatch.setattr(turn_timing, "time", SimpleNamespace(monotonic=lambda: clock["now"]))
    real_wait = memory_startup.wait_for_memory_preparation

    async def held_wait(task, **kw):
        clock["now"] += 0.25
        return await real_wait(task, **kw)

    monkeypatch.setattr(memory_startup, "wait_for_memory_preparation", held_wait)
    slot = _slot()

    await _drive(state, slot)

    lines = [line for line in _lines(timing_on) if "outcome=" in line]
    assert len(lines) == 1, lines
    fields = _fields(lines[0])
    assert fields["outcome"] == "visible"
    for name in _FIELDS:
        assert name in fields, name
    assert fields["memory_wait_ms"] == "250.0"
    assert fields["is_new"] == "True"
    # Nothing the turn put on a frame carries a wait or a depth.
    wire = json.dumps([published, slot.messages], default=str)
    assert not any(marker in wire for marker in _LEAK_MARKERS)


@pytest.mark.asyncio
async def test_a_runner_turn_slow_to_prepare_writes_its_line_with_the_flag_off(
    tmp_path, slow_lines, monkeypatch, caplog
):
    import kiro_crew.memory_startup as memory_startup

    clock, lines = slow_lines
    state, client = _runner_state(tmp_path)
    _set_stream(client, [LLMEvent(kind=EVENT_TEXT_CHUNK, text="hi"), _complete()])
    real_wait = memory_startup.wait_for_memory_preparation

    async def held_wait(task, **kw):
        clock.now += turn_timing.SLOW_PREPARATION_SECS + 1.0
        return await real_wait(task, **kw)

    monkeypatch.setattr(memory_startup, "wait_for_memory_preparation", held_wait)

    await _drive(state, _slot())

    (line,) = lines()
    assert line["outcome"] == "visible"
    assert line["reached_provider"] is True
    assert line["spans_s"]["memory_wait"] == turn_timing.SLOW_PREPARATION_SECS + 1.0
    assert line["is_new"] is True
    assert _lines(caplog) == []


@pytest.mark.asyncio
async def test_a_nested_prompts_get_turn_records_nothing_into_the_outer_line(
    tmp_path, timing_on, monkeypatch
):
    # ``/prompts get`` runs the expanded prompt as a nested turn (depth 1) in the
    # outer turn's task and context; its admission must not write the outer line.
    state, client = _runner_state(tmp_path)
    _set_stream(client, [LLMEvent(kind=EVENT_TEXT_CHUNK, text="hi"), _complete()])
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_runner._resolve_prompt_mention",
        lambda message, project_dir: ("expanded prompt body", "ok", ""),
    )
    log = logging.getLogger("test")
    real_wait = memory_startup_mod.wait_for_memory_preparation

    async def nested_admission_wait(task, **kw):
        start_priority.notify_start_queue(log, None, 5000.0, start_priority.START_QUEUE_ADMISSION)
        turn_timing.phase("spawn_init", 6000.0)
        return await real_wait(task, **kw)

    monkeypatch.setattr(memory_startup_mod, "wait_for_memory_preparation", nested_admission_wait)

    await _drive(state, _slot(), "/prompts get demo")

    assert client.stream.call_count == 1, "the nested turn never reached the provider"
    lines = [line for line in _lines(timing_on) if "outcome=" in line]
    assert len(lines) == 1, lines
    fields = _fields(lines[0])
    assert fields["outcome"] == "ended_at_slash_gate"
    assert fields["spawn_admission_wait_ms"] == "0.0"
    assert fields["spawn_init_ms"] == "-"
    assert fields["memory_wait_ms"] == "-"
    assert fields["claim_ms"] == "-"
    assert fields["is_new"] == "-"


@pytest.mark.asyncio
async def test_gate_waits_and_phases_land_on_the_turn(timing_on):
    turn_timing.ensure("s", "runner")
    log = logging.getLogger("test")
    start_priority.notify_start_queue(log, None, start_priority.START_QUEUE_COLD_START)
    start_priority.notify_start_queue(log, None, 120.0, start_priority.START_QUEUE_COLD_START)
    start_priority.notify_start_queue(log, None, 30.0, start_priority.START_QUEUE_ADMISSION)
    start_priority.notify_start_queue(log, None, 7.5, start_priority.START_QUEUE_SESSION_NEW)
    turn_timing.phase("spawn_init", 400.0)
    turn_timing.phase("session_new", 90.0)
    turn_timing.emit("no_visible")
    fields = _fields(_lines(timing_on)[0])
    assert fields["cold_start_wait_ms"] == "120.0"
    assert fields["spawn_admission_wait_ms"] == "30.0"
    assert fields["session_new_wait_ms"] == "7.5"
    assert fields["spawn_init_ms"] == "400.0"
    assert fields["session_new_ms"] == "90.0"
    assert fields["set_model_ms"] == "-"


@pytest.mark.asyncio
async def test_a_second_provider_start_sums_its_phases_like_its_waits(timing_on):
    turn_timing.ensure("s", "runner")
    log = logging.getLogger("test")
    start_priority.notify_start_queue(log, None, 5000.0, start_priority.START_QUEUE_ADMISSION)
    turn_timing.phase("spawn_init", 6000.0)
    start_priority.notify_start_queue(log, None, 100.0, start_priority.START_QUEUE_ADMISSION)
    turn_timing.phase("spawn_init", 500.0)
    turn_timing.emit("no_visible")
    fields = _fields(_lines(timing_on)[0])
    assert fields["spawn_init_ms"] == "6500.0"
    assert fields["spawn_admission_wait_ms"] == "5100.0"


@pytest.mark.asyncio
async def test_a_task_the_turn_starts_does_not_record_into_the_turn(timing_on):
    turn_timing.ensure("s", "runner")
    log = logging.getLogger("test")

    async def refill():
        start_priority.notify_start_queue(log, None, 5000.0, start_priority.START_QUEUE_ADMISSION)
        turn_timing.phase("spawn_init", 6000.0)

    await asyncio.create_task(refill())
    start_priority.notify_start_queue(log, None, 100.0, start_priority.START_QUEUE_ADMISSION)
    turn_timing.emit("no_visible")
    fields = _fields(_lines(timing_on)[0])
    assert fields["spawn_admission_wait_ms"] == "100.0"
    assert fields["spawn_init_ms"] == "-"


class _FakeClock:
    """``turn_timing``'s clock: it moves only when a test moves it."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def slow_lines(monkeypatch, caplog):
    """The flag OFF, a fake clock, and the turn-anomaly lines the turn wrote."""
    from kiro_crew.tracing import turn_anomalies

    monkeypatch.setattr(turn_timing, "ENABLED", False)
    clock = _FakeClock()
    monkeypatch.setattr(turn_timing, "time", clock)
    caplog.set_level(logging.INFO, logger="kiro_crew.turn_timing")
    caplog.set_level(logging.WARNING, logger=turn_anomalies.__name__)
    turn_anomalies.reset_for_testing()
    prefix = turn_anomalies.TAG + " "

    def lines() -> list[dict]:
        # Preparation lines only: a stream anomaly is a different clock's verdict.
        parsed = [
            json.loads(r.getMessage()[len(prefix) :])
            for r in caplog.records
            if r.name == turn_anomalies.__name__
        ]
        return [line for line in parsed if line.get("stage") == "preparation"]

    yield clock, lines
    turn_anomalies.reset_for_testing()


_PREPARATION_MARKS = (
    "admit_start",
    "memory_ready",
    "dispatch_lock",
    "claim_start",
    "claim_end",
    "dispatch_prep_done",
    "build_admitted",
    "replay_built",
    "store_ready",
    "prewarmed",
    "context_built",
    "prompt_built",
)


async def _prepare(clock: _FakeClock, slow_after: str = "", seconds: float = 0.0) -> None:
    """Walk a turn's preparation marks, spending *seconds* just before *slow_after*."""
    turn_timing.ensure("chat-1", "runner")
    for name in _PREPARATION_MARKS:
        if name == slow_after:
            clock.now += seconds
        turn_timing.mark(name)


@pytest.mark.asyncio
async def test_a_slow_preparation_writes_a_turn_anomaly_line_with_the_flag_off(slow_lines, caplog):
    clock, lines = slow_lines
    await _prepare(clock, slow_after="context_built", seconds=turn_timing.SLOW_PREPARATION_SECS)
    turn_timing.emit("no_visible")

    (line,) = lines()
    assert line["reasons"] == ["slow_preparation"]
    assert line["stage"] == "preparation"
    assert line["slot"] == "chat-1"
    assert line["outcome"] == "no_visible"
    # The stream never opened, so the whole turn was preparation.
    assert line["reached_provider"] is False
    assert line["preparation_s"] == turn_timing.SLOW_PREPARATION_SECS
    # The line names the step: the context build held the time.
    assert line["spans_s"]["context_build"] == turn_timing.SLOW_PREPARATION_SECS
    assert line["spans_s"]["build_prompt"] == turn_timing.SLOW_PREPARATION_SECS
    assert line["spans_s"]["replay"] == 0.0
    # A span the turn never reached is left out, not reported as zero.
    assert "dispatch_gates" not in line["spans_s"]
    # The flag still owns the per-turn line.
    assert _lines(caplog) == []


@pytest.mark.asyncio
async def test_a_preparation_under_the_threshold_writes_nothing(slow_lines):
    clock, lines = slow_lines
    await _prepare(clock, slow_after="claim_end", seconds=turn_timing.SLOW_PREPARATION_SECS - 0.1)
    turn_timing.emit("no_visible")
    assert lines() == []


@pytest.mark.asyncio
async def test_a_long_turn_whose_stream_opened_in_time_is_not_a_slow_preparation(slow_lines):
    # Preparation ends when the stream opens: a long model turn after it is the
    # stream anomaly's business, not this line's.
    clock, lines = slow_lines
    await _prepare(clock)
    turn_timing.mark("stream_open")
    clock.now += 10 * turn_timing.SLOW_PREPARATION_SECS
    turn_timing.mark("first_event")
    turn_timing.emit("visible")
    assert lines() == []


@pytest.mark.asyncio
async def test_a_slow_preparation_that_reached_the_provider_reports_its_waits(slow_lines):
    clock, lines = slow_lines
    turn_timing.ensure("chat-1", "runner")
    turn_timing.mark("claim_start")
    start_priority.notify_start_queue(
        logging.getLogger("test"), None, 45000.0, start_priority.START_QUEUE_ADMISSION
    )
    turn_timing.phase("spawn_init", 50000.0)
    clock.now += 70.0
    turn_timing.mark("claim_end")
    turn_timing.mark("stream_open")
    turn_timing.emit("visible")

    (line,) = lines()
    assert line["reached_provider"] is True
    assert line["outcome"] == "visible"
    assert line["preparation_s"] == 70.0
    assert line["spans_s"]["claim"] == 70.0
    assert line["waits_s"] == {"spawn_admission_wait": 45.0}
    assert line["phases_s"] == {"spawn_init": 50.0}


def _expand_prompts_get(monkeypatch) -> None:
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_runner._resolve_prompt_mention",
        lambda message, project_dir: ("expanded prompt body", "ok", ""),
    )


async def _slow_stream(clock: _FakeClock, seconds: float):
    """The model's reply, which takes *seconds* after the stream opens."""
    yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="hi")
    clock.now += seconds
    yield _complete()


@pytest.mark.asyncio
async def test_a_prompts_get_turn_whose_reply_runs_a_minute_is_not_a_slow_preparation(
    tmp_path, slow_lines, monkeypatch
):
    # ``/prompts get`` ends its outer turn at the slash gate after a nested turn
    # streamed the reply. The outer record never opened a stream of its own, so
    # the nested turn's stream opening has to end its preparation.
    clock, lines = slow_lines
    state, client = _runner_state(tmp_path)
    client.stream = MagicMock(
        side_effect=lambda *a, **k: _slow_stream(clock, turn_timing.SLOW_PREPARATION_SECS + 1.0)
    )
    _expand_prompts_get(monkeypatch)

    await _drive(state, _slot(), "/prompts get demo")

    assert client.stream.call_count == 1, "the nested turn never reached the provider"
    assert lines() == []


@pytest.mark.asyncio
async def test_a_prompts_get_turn_whose_nested_turn_stalls_before_its_stream_writes_its_line(
    tmp_path, slow_lines, monkeypatch
):
    clock, lines = slow_lines
    state, client = _runner_state(tmp_path)
    _set_stream(client, [LLMEvent(kind=EVENT_TEXT_CHUNK, text="hi"), _complete()])
    _expand_prompts_get(monkeypatch)
    real_wait = memory_startup_mod.wait_for_memory_preparation

    async def held_nested_wait(task, **kw):
        clock.now += turn_timing.SLOW_PREPARATION_SECS + 1.0
        return await real_wait(task, **kw)

    monkeypatch.setattr(memory_startup_mod, "wait_for_memory_preparation", held_nested_wait)

    await _drive(state, _slot(), "/prompts get demo")

    (line,) = lines()
    assert line["outcome"] == "ended_at_slash_gate"
    assert line["reached_provider"] is True
    assert line["preparation_s"] == turn_timing.SLOW_PREPARATION_SECS + 1.0


@pytest.mark.asyncio
async def test_an_untimed_turn_in_another_task_never_ends_a_records_preparation(slow_lines):
    clock, lines = slow_lines
    turn_timing.ensure("chat-1", "runner")

    async def other_turn():
        # A turn started from this task inherits its context, record included.
        hidden = turn_timing.suspend()
        turn_timing.mark_hidden(hidden, "stream_open")
        turn_timing.resume(hidden)

    await asyncio.create_task(other_turn())
    clock.now += turn_timing.SLOW_PREPARATION_SECS
    turn_timing.emit("no_visible")

    (line,) = lines()
    assert line["reached_provider"] is False
    assert line["preparation_s"] == turn_timing.SLOW_PREPARATION_SECS


@pytest.mark.asyncio
async def test_a_structured_monitor_wake_slow_to_prepare_writes_its_line(
    tmp_path, slow_lines, monkeypatch
):
    # A structured wake runs at depth 1 in its own task, with its monitor's hook
    # (``nudge_dashboard_fire``); nothing outer times it, so it opens its own record.
    from chat_runner_coverage_helpers import _quiet_sel, _settle

    from kiro_crew.dashboard import chat_runner
    from kiro_crew.monitoring.completion import MonitorCompletionHook

    async def no_record(_completion) -> None:
        return None

    clock, lines = slow_lines
    state, client = _runner_state(tmp_path)
    _set_stream(client, [LLMEvent(kind=EVENT_TEXT_CHUNK, text="hi"), _complete()])
    real_wait = memory_startup_mod.wait_for_memory_preparation

    async def held_wait(task, **kw):
        clock.now += turn_timing.SLOW_PREPARATION_SECS + 1.0
        return await real_wait(task, **kw)

    monkeypatch.setattr(memory_startup_mod, "wait_for_memory_preparation", held_wait)
    slot = _slot()
    slot._empty_response_retries = 2

    with _quiet_sel():
        await chat_runner._run_chat(
            state,
            slot,
            "[patrol] read the ledger",
            _prompt_depth=1,
            monitor_completion=MonitorCompletionHook("loop-1", "fp-1", no_record),
            _directive_self_wake=True,
            _directive_loop_id="loop-1",
            _text_injected=True,
        )
    await _settle(slot)

    (line,) = lines()
    assert line["origin"] == "monitor"
    # The wake has no TTFT clock, and its reply still closes the record as seen.
    assert line["outcome"] == "visible"
    assert line["reached_provider"] is True
    assert line["spans_s"]["memory_wait"] == turn_timing.SLOW_PREPARATION_SECS + 1.0


@pytest.mark.parametrize("enabled", [False, True])
def test_a_gate_acquire_never_reaches_the_metrics_recorder(monkeypatch, enabled):
    # The first get_recorder() of a process builds the recorder on the calling
    # thread; on the spawn path that thread is the event loop.
    import kiro_crew.metrics.provider as provider

    def refuse():
        raise AssertionError("gate acquire reached the metrics recorder")

    monkeypatch.setattr(provider, "get_recorder", refuse)
    monkeypatch.setattr(turn_timing, "ENABLED", enabled)
    log = logging.getLogger("test")
    for queue in (
        start_priority.START_QUEUE_COLD_START,
        start_priority.START_QUEUE_ADMISSION,
        start_priority.START_QUEUE_SESSION_NEW,
    ):
        start_priority.notify_start_queue(log, None, queue)
        start_priority.notify_start_queue(log, None, 12.0, queue)


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_post_api_chat_streams_with_the_flag_on_and_off(
    echo_state, monkeypatch, caplog, enabled  # noqa: F811
):
    monkeypatch.setattr(turn_timing, "ENABLED", enabled)
    caplog.set_level(logging.INFO, logger="kiro_crew.turn_timing")
    app = _make_app(echo_state)
    app.middlewares.insert(0, token_auth.token_auth_middleware())
    async with TestClient(TestServer(app)) as client:
        response = await client.post(
            "/api/chat",
            params={"token": token_auth.generate_token("local-app")},
            json={"slot": _SLOT, "message": "hello", "meta": {"sendId": "s-timing"}},
        )
        assert response.status == 200
        body = await finished(response.text(), "response.text", timeout=5)
    rows = [line[6:] for line in body.splitlines() if line.startswith("data: ")]
    assert rows[-1] == "[DONE]"
    assert [json.loads(row)["type"] for row in rows[:-1]] == ["assistant"]
    assert not any(marker in body for marker in _LEAK_MARKERS)
    sse_lines = [line for line in _lines(caplog) if "stage=sse_first_frame" in line]
    assert len(sse_lines) == (1 if enabled else 0)
