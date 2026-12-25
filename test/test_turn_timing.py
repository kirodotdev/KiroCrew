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
from kiro_crew.dashboard import chat_runner, token_auth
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


def test_the_line_names_the_engine_process_its_co_tenants_and_its_cpu(
    timing_on, monkeypatch, runtime_fabric_on
):
    """The prompt's hand-off records which engine runs the turn and how many sessions
    lease it, with that process's CPU ticks at the hand-off and the first event."""
    import os
    from types import SimpleNamespace

    from kiro_crew import runtime_ownership, turn_timing_fabric

    monkeypatch.setattr(
        runtime_ownership.table(),
        "lease_keys_on_pid",
        lambda pid: (
            frozenset({"chat-a", "chat-b", "chat-c"}) if pid == os.getpid() else frozenset()
        ),
    )
    # The wiring, not procfs: a fixed reading per call, the same on every platform.
    ticks = iter((40, 55))
    monkeypatch.setattr(turn_timing_fabric, "_cpu_ticks", lambda pid: next(ticks))

    async def turn() -> None:
        turn_timing.begin("chat-a", "dashboard")
        turn_timing.ensure("chat-a", "dashboard")
        # As chat_runner hands it: the provider, whose session provider holds the runtime.
        provider = SimpleNamespace(
            _client=SimpleNamespace(_runtime=SimpleNamespace(pid=os.getpid()))
        )
        turn_timing.note_runtime(provider)
        turn_timing.note_first_event()
        turn_timing.emit("visible")

    import asyncio

    asyncio.run(turn())
    fields = _fields([line for line in _lines(timing_on) if "outcome=" in line][0])
    assert fields["runtime_pid"] == str(os.getpid())
    assert fields["runtime_sessions"] == "3"
    assert (fields["runtime_cpu0"], fields["runtime_cpu1"]) == ("40", "55")


_PRE_CLAIM_SPANS = (
    "pc_bindings_ms",
    "pc_owner_ms",
    "pc_execution_ms",
    "pc_mounts_ms",
    "pc_slot_save_ms",
    "pc_session_ms",
    "pc_predecessor_ms",
    "pc_tail_ms",
)


@pytest.mark.asyncio
async def test_a_turn_splits_pre_claim_into_eight_spans_that_add_up(
    tmp_path, timing_on, monkeypatch, runtime_fabric_on
):
    state, client = _runner_state(tmp_path)
    _set_stream(client, [LLMEvent(kind=EVENT_TEXT_CHUNK, text="hi"), _complete()])
    # Each read of the record's clock moves it 1 ms, so every span between two
    # marks is a whole positive number and the eight add up to pre_claim_ms exactly.
    clock = {"now": 1000.0}

    def tick() -> float:
        clock["now"] += 0.001
        return clock["now"]

    monkeypatch.setattr(turn_timing, "time", SimpleNamespace(monotonic=tick))

    await _drive(state, _slot())

    lines = [line for line in _lines(timing_on) if "outcome=" in line]
    assert len(lines) == 1, lines
    fields = _fields(lines[0])
    spans = [float(fields[name]) for name in _PRE_CLAIM_SPANS]
    assert all(value > 0 for value in spans), dict(zip(_PRE_CLAIM_SPANS, spans))
    assert round(sum(spans), 1) == float(fields["pre_claim_ms"])


@pytest.mark.asyncio
async def test_with_the_flag_off_a_turn_records_no_pre_claim_mark(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(turn_timing, "ENABLED", False)
    caplog.set_level(logging.INFO, logger="kiro_crew.turn_timing")
    marked: list[str] = []
    real_mark = turn_timing.mark

    def spy(name: str) -> None:
        real_mark(name)
        record = turn_timing._current.get()
        if record is not None and name in record["marks"]:
            marked.append(name)

    monkeypatch.setattr(turn_timing, "mark", spy)
    state, client = _runner_state(tmp_path)
    _set_stream(client, [LLMEvent(kind=EVENT_TEXT_CHUNK, text="hi"), _complete()])

    await _drive(state, _slot())

    assert client.stream.call_count == 1
    # Main records its own marks with the flag off (its slow-preparation line); none of ours.
    assert sorted(set(marked) - _MAIN_MARKS) == []
    assert _lines(caplog) == []


@pytest.mark.asyncio
async def test_a_message_a_person_sends_reaches_the_turn_as_a_person_s(
    echo_state, monkeypatch  # noqa: F811
):
    """The stack window's signal: ``/api/chat`` from a person hands the turn
    ``_directive_user_origin=True`` (the send's own ``_person_send``)."""
    seen: list[object] = []

    async def spy(state, slot, message, **kwargs):
        seen.append(kwargs.get("_directive_user_origin"))
        slot.append("assistant", "reply")
        slot.append("done", "", "done", broadcast=False)

    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._run_chat", spy)
    app = _make_app(echo_state)
    app.middlewares.insert(0, token_auth.token_auth_middleware())
    async with TestClient(TestServer(app)) as client:
        response = await client.post(
            "/api/chat",
            params={"token": token_auth.generate_token("local-app")},
            json={"slot": _SLOT, "message": "hello", "meta": {"sendId": "s-attended"}},
        )
        assert response.status == 200
        await finished(response.text(), "response.text")
    assert seen == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize("person", [False, True])
async def test_only_a_turn_a_person_sent_arms_the_stack_window(
    tmp_path, timing_on, monkeypatch, person
):
    """A runner-started turn (a dispatched worker's seed, a drained queue, a cron)
    carries no person's send, so the runner notes it unattended."""
    from chat_runner_coverage_helpers import _quiet_sel, _settle

    seen: list[bool] = []
    monkeypatch.setattr(turn_timing, "note_attended", seen.append)
    state, client = _runner_state(tmp_path)
    _set_stream(client, [LLMEvent(kind=EVENT_TEXT_CHUNK, text="hi"), _complete()])
    slot = _slot()
    slot._empty_response_retries = 2
    with _quiet_sel():
        await chat_runner._run_chat(state, slot, "hello", _directive_user_origin=person)
    await _settle(slot)

    assert seen == [person]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="/proc/<pid>/stat is Linux's")
def test_the_cpu_reader_parses_utime_and_stime_from_a_stat_line(tmp_path, monkeypatch):
    """A comm with spaces and a ')' is cut at the LAST ')'; fields 14 and 15 sum."""
    from kiro_crew import turn_timing_fabric

    stat = tmp_path / "stat"
    stat.write_text(
        "4242 (kiro engine (x)) S 1 4242 4242 0 -1 4194560 100 0 0 0 37 5 0 0 20 0 9\n",
        encoding="ascii",
    )
    opened: list[str] = []
    real_open = open

    def fake_open(path, *args, **kwargs):
        opened.append(path)
        return real_open(stat, *args, **kwargs)

    monkeypatch.setattr(turn_timing_fabric, "open", fake_open, raising=False)
    assert turn_timing_fabric._cpu_ticks(4242) == 42
    assert opened == ["/proc/4242/stat"]
    stat.write_text("4242 (short) S 1\n", encoding="ascii")
    assert turn_timing_fabric._cpu_ticks(4242) == -1


# MAIN_BASE value: the keys of turn_timing.emit()'s line for the turn below
_MAIN_LINE_KEYS = ["outcome", "slot", "origin", "total_ms", "exec_q0", "exec_q_claim", "handler_ms", "task_start_ms", "pre_admit_ms", "memory_wait_ms", "admit_prelude_ms", "pre_claim_ms", "claim_ms", "build_prompt_ms", "dispatch_prep_ms", "build_admission_ms", "replay_ms", "inputs_ms", "prewarm_ms", "context_build_ms", "build_finish_ms", "dispatch_gates_ms", "first_event_ms", "first_visible_ms", "cold_start_wait_ms", "spawn_admission_wait_ms", "session_new_wait_ms", "spawn_init_ms", "session_load_ms", "session_new_ms", "set_model_ms", "is_new", "resumed", "priority"]  # fmt: skip  # noqa: E501

#: The mark and phase names main's own tables know (``_SPANS``, ``_PHASE_FIELDS``): with
#: the switch off a record holds no other name, flag on or off.
_MAIN_MARKS = {name for _, start, end in turn_timing._SPANS for name in (start, end) if name}
_MAIN_PHASES = set(turn_timing._PHASE_FIELDS)


def _not_mains(record: dict | None) -> list[str]:
    """The mark and phase names in *record* that main's tables do not know."""
    if record is None:
        return []
    return sorted((set(record["marks"]) - _MAIN_MARKS) | (set(record["phases"]) - _MAIN_PHASES))


@pytest.mark.asyncio
async def test_off_a_turn_through_the_fabric_s_points_writes_mains_line(timing_on, monkeypatch):
    """With the switch off, the fabric's marks, phases and start-place wait reach the
    record and the line keeps main's keys only, in main's order; nothing loads it."""

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")

    records: list[dict | None] = []

    async def turn() -> None:
        turn_timing.begin("chat-a", "dashboard")
        for name in ("dispatched", "runner", "dispatch_lock", "claim_start", "claim_end"):
            turn_timing.mark(name)
        for name in ("pre_claim_bindings", "pre_claim_owner", "turn_task_started"):
            turn_timing.fabric_mark(name)
        turn_timing.phase("session_new", 1.0)
        for name in ("session_prep", "mcp_own_first", "session_new_rpc"):
            turn_timing.fabric_phase(name, 1.0)
        turn_timing.gate_acquired("start place", 5.0)
        turn_timing.gate_acquired("cold-start", 5.0)
        turn_timing.lap_start("prep")
        turn_timing.lap("prep", "x")
        turn_timing.note_attended(True)
        assert turn_timing.prep_window_open() is None
        assert turn_timing.stage_open() is None
        records.append(turn_timing._current.get())
        turn_timing.emit("visible")

    sys.modules.pop("kiro_crew.turn_timing_probe", None)
    import kiro_crew

    # Unloaded for this test only: a seam that took the fabric branch would load it again.
    monkeypatch.delitem(sys.modules, "kiro_crew.turn_timing_fabric", raising=False)
    monkeypatch.delattr(kiro_crew, "turn_timing_fabric", raising=False)
    await turn()
    (line,) = _lines(timing_on)
    assert [part.split("=", 1)[0] for part in line.split()[1:]] == _MAIN_LINE_KEYS
    assert _not_mains(records[0]) == []
    assert "kiro_crew.turn_timing_probe" not in sys.modules
    assert "kiro_crew.turn_timing_fabric" not in sys.modules
    assert not hasattr(kiro_crew, "turn_timing_fabric")


@pytest.mark.asyncio
async def test_off_a_slow_turn_through_the_fabric_s_points_writes_mains_slow_line(
    tmp_path, slow_lines, monkeypatch
):
    """Switch off, flag off: a runner turn slow to prepare passes the fabric's points
    (the pre-claim marks among them) and its record and its slow-preparation line hold
    only the names main's own tables give."""
    import kiro_crew.memory_startup as memory_startup

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    clock, lines = slow_lines
    records: list[dict] = []
    real_warn = turn_timing._warn_slow_preparation

    def warn(rec, *args):
        records.append(rec)
        real_warn(rec, *args)

    monkeypatch.setattr(turn_timing, "_warn_slow_preparation", warn)
    state, client = _runner_state(tmp_path)
    _set_stream(client, [LLMEvent(kind=EVENT_TEXT_CHUNK, text="hi"), _complete()])
    real_wait = memory_startup.wait_for_memory_preparation

    async def held_wait(task, **kw):
        clock.now += turn_timing.SLOW_PREPARATION_SECS + 1.0
        return await real_wait(task, **kw)

    monkeypatch.setattr(memory_startup, "wait_for_memory_preparation", held_wait)

    await _drive(state, _slot())

    (line,) = lines()
    (record,) = records
    assert _not_mains(record) == []
    spans = {field.removesuffix("_ms") for field, _, _ in turn_timing._SPANS}
    waits = {field.removesuffix("_ms") for field in turn_timing._WAIT_FIELDS.values()}
    assert set(line["spans_s"]) <= spans
    assert set(line["waits_s"]) <= waits
    assert set(line["phases_s"]) <= _MAIN_PHASES


#: The fields the switch adds after main's, in the order the line gives them.
_FABRIC_LINE_KEYS = ["t0_epoch_ms", *_PRE_CLAIM_SPANS, "start_place_wait_ms", "session_new_rpc_ms", "mode_switch_ms", "mcp_wait_ms", "mcp_own_ready_ms", "mcp_own_first_ms", "session_prep_ms", "session_register_ms", "tools", "tools_dropped", "mcp_ready", "start_marks", "steps", "steps_dropped", "loop_lag_n", "loop_lag_p50_ms", "loop_lag_max_ms", "claim_lag_max_ms"]  # fmt: skip  # noqa: E501


@pytest.mark.asyncio
async def test_on_the_line_is_mains_line_then_the_fabric_s_fields(
    timing_on, monkeypatch, runtime_fabric_on
):
    """Switch and flag on: the line is what main's own ``_line`` writes for the same
    record, then the fabric's fields, so a field main adds reaches it unedited."""
    clock = _FakeClock()
    monkeypatch.setattr(turn_timing, "time", clock)
    await _prepare(clock, slow_after="context_built", seconds=1.0)
    rec = turn_timing._current.get()
    turn_timing.emit("no_visible")

    (line,) = _lines(timing_on)
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    total_ms = (clock.now - rec["t0"]) * 1000.0
    mains = turn_timing._line(rec, "no_visible", total_ms, turn_timing._spans(rec["marks"]))
    assert line.startswith(mains + " "), (line, mains)
    assert [part.split("=", 1)[0] for part in line[len(mains) + 1 :].split()] == _FABRIC_LINE_KEYS
    fields = _fields(line)
    assert fields["context_build_ms"] == "1000.0"
    assert fields["dispatch_prep_ms"] == "0.0"


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_on_a_slow_preparation_writes_mains_slow_line_flag_on_or_off(
    slow_lines, monkeypatch, caplog, runtime_fabric_on, enabled
):
    """Switch on, with ``KIROCREW_TURN_TIMING`` either way: main's slow-preparation line
    is written with main's spans, and the flag's line carries every span main's does."""
    clock, lines = slow_lines
    monkeypatch.setattr(turn_timing, "ENABLED", enabled)
    # ``slow_lines`` leaves the capture handler at WARNING; the flag's line is INFO.
    caplog.set_level(logging.INFO, logger="kiro_crew.turn_timing")
    await _prepare(clock, slow_after="context_built", seconds=turn_timing.SLOW_PREPARATION_SECS)
    turn_timing.emit("no_visible")

    marks = {"runner", *_PREPARATION_MARKS}
    reached = [
        field
        for field, start, end in turn_timing._SPANS
        if end in marks and (start is None or start in marks)
    ]
    (line,) = lines()
    assert line["reasons"] == ["slow_preparation"]
    assert line["spans_s"]["context_build"] == turn_timing.SLOW_PREPARATION_SECS
    assert sorted(line["spans_s"]) == sorted(field.removesuffix("_ms") for field in reached)
    timing = _lines(caplog)
    if not enabled:
        assert timing == []
        return
    (only,) = timing
    fields = _fields(only)
    assert [field for field in reached if fields[field] == "-"] == []


@pytest.mark.asyncio
async def test_on_a_wait_for_a_start_place_is_on_the_slow_preparation_line(
    slow_lines, runtime_fabric_on
):
    """Switch on, flag off: a turn that waited a minute for a start place names that
    wait on main's slow-preparation line, as main's own gates' waits are named."""
    from kiro_crew import runtime_ownership_leases_fabric

    clock, lines = slow_lines
    turn_timing.ensure("chat-1", "runner")
    clock.now += turn_timing.SLOW_PREPARATION_SECS
    runtime_ownership_leases_fabric._note_place_wait(turn_timing.SLOW_PREPARATION_SECS * 1000.0)
    turn_timing.emit("no_visible")

    (line,) = lines()
    assert line["waits_s"] == {"start_place_wait": turn_timing.SLOW_PREPARATION_SECS}
