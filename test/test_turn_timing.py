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
    assert marked == []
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


# B=41b3bb88f3c value: the keys of turn_timing.emit()'s line for the turn below
_MAIN_LINE_KEYS = ["outcome", "slot", "origin", "total_ms", "exec_q0", "exec_q_claim", "handler_ms", "task_start_ms", "pre_admit_ms", "memory_wait_ms", "admit_prelude_ms", "pre_claim_ms", "claim_ms", "build_prompt_ms", "dispatch_gates_ms", "first_event_ms", "first_visible_ms", "cold_start_wait_ms", "spawn_admission_wait_ms", "session_new_wait_ms", "spawn_init_ms", "session_load_ms", "session_new_ms", "set_model_ms", "is_new", "resumed", "priority"]  # fmt: skip  # noqa: E501


@pytest.mark.asyncio
async def test_off_a_turn_through_the_fabric_s_points_writes_mains_line(timing_on, monkeypatch):
    """With the switch off, the fabric's marks, phases and start-place wait reach the
    record and the line keeps main's keys only, in main's order; nothing loads it."""

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")

    async def turn() -> None:
        turn_timing.begin("chat-a", "dashboard")
        for name in ("dispatched", "runner", "dispatch_lock", "pre_claim_bindings"):
            turn_timing.mark(name)
        for name in ("pre_claim_owner", "claim_start", "claim_end", "turn_task_started"):
            turn_timing.mark(name)
        for name in ("session_new", "session_prep", "mcp_own_first", "session_new_rpc"):
            turn_timing.phase(name, 1.0)
        turn_timing.gate_acquired("start place", 5.0)
        turn_timing.gate_acquired("cold-start", 5.0)
        turn_timing.lap_start("prep")
        turn_timing.lap("prep", "x")
        turn_timing.note_attended(True)
        assert turn_timing.prep_window_open() is None
        assert turn_timing.stage_open() is None
        turn_timing.emit("visible")

    sys.modules.pop("kiro_crew.turn_timing_probe", None)
    import kiro_crew

    # Unloaded for this test only: a seam that took the fabric branch would load it again.
    monkeypatch.delitem(sys.modules, "kiro_crew.turn_timing_fabric", raising=False)
    monkeypatch.delattr(kiro_crew, "turn_timing_fabric", raising=False)
    await turn()
    (line,) = _lines(timing_on)
    assert [part.split("=", 1)[0] for part in line.split()[1:]] == _MAIN_LINE_KEYS
    assert "kiro_crew.turn_timing_probe" not in sys.modules
    assert "kiro_crew.turn_timing_fabric" not in sys.modules
    assert not hasattr(kiro_crew, "turn_timing_fabric")
