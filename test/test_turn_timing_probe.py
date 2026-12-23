"""Turn timing's named steps, loop-lag sampler and preparation stack captures.

All three exist only with ``KIROCREW_TURN_TIMING=1``: with the flag off the entry
points create no task, no thread and no timer.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from types import SimpleNamespace

import pytest

from kiro_crew import turn_timing, turn_timing_fabric, turn_timing_probe
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, await_until

#: These lines are the runtime fabric's: its timing points run only with the switch on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _records(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "kiro_crew.turn_timing"]


@pytest.fixture
def fresh_probe(monkeypatch):
    monkeypatch.setattr(turn_timing_probe, "_state", {"task": None, "window": None})
    monkeypatch.setattr(turn_timing_probe, "_samples", type(turn_timing_probe._samples)(maxlen=50))
    yield
    task = turn_timing_probe._state["task"]
    if task is not None and not task.get_loop().is_closed():
        task.cancel()


@pytest.mark.asyncio
async def test_off_nothing_is_created(monkeypatch, fresh_probe, caplog):
    monkeypatch.setattr(turn_timing, "ENABLED", False)
    caplog.set_level(logging.DEBUG, logger="kiro_crew.turn_timing")
    tasks, threads = asyncio.all_tasks(), set(threading.enumerate())

    turn_timing.ensure("chat-off", "sse")
    turn_timing.lap_start("prep")
    turn_timing.lap("prep", "step")
    window = turn_timing.prep_window_open()
    turn_timing.prep_window_close(window)
    turn_timing.emit("visible")
    await asyncio.sleep(0)

    assert window is None
    assert turn_timing_probe._state == {"task": None, "window": None}
    assert len(turn_timing_probe._samples) == 0
    assert asyncio.all_tasks() <= tasks
    assert set(threading.enumerate()) <= threads
    assert _records(caplog) == []


def _fields(caplog) -> dict[str, str]:
    (line,) = _records(caplog)
    return dict(part.split("=", 1) for part in line.split()[1:])


def _tool(kind: str, status: str, call: str, **names: str) -> SimpleNamespace:
    return SimpleNamespace(
        kind=kind, tool_status=status, tool_call_id=call, **{"tool_name": call, **names}
    )


@pytest.mark.asyncio
async def test_the_line_carries_every_field_of_the_turn(monkeypatch, fresh_probe, caplog):
    """Named steps, the pool call's parts, the loop lag, the engine's session, the own
    servers, the start marks, and each tool until its terminal status, not its first output."""
    monkeypatch.setattr(turn_timing, "ENABLED", True)
    caplog.set_level(logging.INFO, logger="kiro_crew.turn_timing")
    before = time.time() * 1000.0
    turn_timing.ensure("chat-on", "sse")
    turn_timing.note_runtime(SimpleNamespace(session_id="sess_0123abcd"))
    turn_timing.mark("turn_task_started")
    turn_timing.lap("prep", "before_start")  # no lap_start yet: nothing
    turn_timing.lap_start("prep")
    for name in ("_source_agent", "_source_agent", "_session_work_dir"):
        turn_timing.lap("prep", name)

    def build(value):
        turn_timing.segment("owner")
        turn_timing.segment("recall")
        return value * 2

    assert await asyncio.to_thread(turn_timing.pool_call(build), 21) == 42
    turn_timing.segment("outside")  # not inside a wrapped call: nothing
    required = ("kirocrew-core", "time")
    for pending in (("time",), ()):
        readiness = SimpleNamespace(required=required, pending_names=pending)
        turn_timing.own_first_ready(readiness, turn_timing.now())
    await async_wait_until(lambda: len(turn_timing_probe._samples) >= 2)

    clock = [100.0]
    scripted = SimpleNamespace(monotonic=lambda: clock[0], time=time.time)
    with monkeypatch.context() as patched:
        patched.setattr(turn_timing, "time", scripted)
        for at, event in (
            (0.0, _tool("tool_call", "pending", "shell", mcp_server_name="kirocrew-work")),
            (1.0, _tool("tool_result", "in_progress", "shell")),
            (5.0, _tool("tool_result", "completed", "shell")),
            (6.0, _tool("tool_result", "completed", "shell")),  # a repeat moves nothing
            (6.0, _tool("tool_call", "pending", "running")),
            (7.0, _tool("tool_result", "in_progress", "running")),
            (7.0, _tool("tool_call", "pending", "file")),
            (9.0, _tool("tool_result", "", "file")),  # read back from kiro-cli's session file
            (9.0, _tool("text_chunk", "", "text")),
        ):
            clock[0] = 100.0 + at
            turn_timing.tool_event(event)
    turn_timing.emit("visible")

    fields = _fields(caplog)
    assert [step.rsplit(":", 1)[0] for step in fields["steps"].split(",")] == [
        *("prep._source_agent", "prep._session_work_dir"),
        *("msg.owner", "msg.recall", "embed.queued", "embed.running"),
    ]
    assert fields["steps_dropped"] == "0"
    assert int(fields["loop_lag_n"]) >= 2 and float(fields["loop_lag_max_ms"]) >= 0.0
    assert fields["claim_lag_max_ms"] == "-"  # this turn never claimed
    assert fields["acp_sid"] == "sess_0123abcd"
    # The field is whole ms, so it may round up past the clock by under 1 ms.
    assert before - 1.0 <= float(fields["t0_epoch_ms"]) <= time.time() * 1000.0 + 1.0
    assert [x.split(":")[0] for x in fields["mcp_ready"].split(",")] == list(required)
    assert fields["start_marks"].startswith("turn_task_started:")
    tools = fields["tools"].split(",")
    assert [t.split("@")[0] for t in tools] == ["kirocrew-work/shell", "running", "file"]
    assert [t.split("+")[1] for t in tools] == ["5000.0", "-", "2000.0"]


@pytest.mark.asyncio
async def test_each_list_on_the_line_is_capped_and_counts_the_rest(
    monkeypatch, fresh_probe, caplog
):
    """``tools`` is a sample, so it is no denominator for a turn's tool calls: past the cap a
    call is counted once (its ``tool_call``), not its updates; after the line, nothing."""
    monkeypatch.setattr(turn_timing, "ENABLED", True)
    monkeypatch.setattr(turn_timing_fabric, "_MAX_STEPS", 1)
    caplog.set_level(logging.INFO, logger="kiro_crew.turn_timing")
    turn_timing.ensure("chat-many", "sse")
    for n in range(turn_timing_fabric._MAX_TOOLS + 5):
        turn_timing.tool_event(_tool("tool_call", "pending", f"t{n}"))
        turn_timing.tool_event(_tool("tool_call_update", "completed", f"t{n}"))
    servers = tuple(f"server-{n}" for n in range(20))
    turn_timing.own_first_ready(SimpleNamespace(required=servers, pending_names=()), 0.0)

    def build():
        turn_timing.segment("owner")
        turn_timing.segment("recall")  # past the cap of one

    await asyncio.to_thread(turn_timing.pool_call(build))
    turn_timing.emit("visible")
    turn_timing.tool_event(_tool("tool_call", "pending", "late"))

    fields = _fields(caplog)
    assert len(fields["tools"].split(",")) == turn_timing_fabric._MAX_TOOLS
    assert (fields["tools_dropped"], fields["steps_dropped"]) == ("5", "1")
    assert len(fields["mcp_ready"].split(",")) == 16


@pytest.mark.asyncio
async def test_the_sampler_is_one_task_per_loop(monkeypatch, fresh_probe):
    monkeypatch.setattr(turn_timing, "ENABLED", True)
    turn_timing.ensure("chat-a", "runner")
    first = turn_timing_probe._state["task"]
    turn_timing.emit("visible")
    turn_timing.ensure("chat-b", "runner")
    assert turn_timing_probe._state["task"] is first


@pytest.mark.asyncio
async def test_a_person_s_preparation_logs_its_stacks_until_it_closes(
    monkeypatch, fresh_probe, caplog
):
    monkeypatch.setattr(turn_timing, "ENABLED", True)
    at_ms = (1, 2, 60_000)
    monkeypatch.setattr(turn_timing_probe, "STACK_AT_MS", at_ms)  # flake-ok: capture offsets only
    caplog.set_level(logging.INFO, logger="kiro_crew.turn_timing")
    turn_timing.ensure("chat-person", "sse")
    turn_timing.note_attended(True)

    window = turn_timing.prep_window_open()
    assert window is not None
    assert turn_timing.prep_window_open() is None  # one window at a time
    await async_wait_until(lambda: len(_stacks(caplog)) >= 2)
    turn_timing.prep_window_close(window)

    assert turn_timing_probe._state["window"] is None
    assert all(handle.cancelled() for handle in window[2:])
    line = _stacks(caplog)[0]
    assert line.startswith("turn_timing stage=prep_stacks slot=chat-person at_ms=")
    assert " own=" in line and " others=" in line


def _stacks(caplog) -> list[str]:
    return [line for line in _records(caplog) if "stage=prep_stacks" in line]


@pytest.mark.asyncio
async def test_a_worker_s_preparation_takes_no_stacks(monkeypatch, fresh_probe):
    monkeypatch.setattr(turn_timing, "ENABLED", True)
    turn_timing.ensure("chat-worker", "sse")
    turn_timing.note_attended(False)
    assert turn_timing.prep_window_open() is None


@pytest.mark.asyncio
async def test_a_window_left_open_frees_itself_at_the_last_capture(monkeypatch, fresh_probe):
    monkeypatch.setattr(turn_timing, "ENABLED", True)
    at_ms = (1, 2, 3)
    monkeypatch.setattr(turn_timing_probe, "STACK_AT_MS", at_ms)  # flake-ok: capture offsets only
    turn_timing.ensure("chat-raised", "sse")
    turn_timing.note_attended(True)
    assert turn_timing.prep_window_open() is not None
    await async_wait_until(lambda: turn_timing_probe._state["window"] is None)


def test_off_a_tool_event_records_nothing(monkeypatch):
    monkeypatch.setattr(turn_timing, "ENABLED", False)
    turn_timing.tool_event(object())  # returns before reading the event


def test_a_frame_outside_the_package_names_only_its_file():
    def frame(filename: str):
        return SimpleNamespace(
            f_code=SimpleNamespace(co_name="f", co_filename=filename), f_lineno=7
        )

    assert (
        turn_timing_probe._frame(frame("/home/someone/x/lib/asyncio/tasks.py")) == "f(tasks.py:7)"
    )
    assert turn_timing_probe._frame(frame("C:\\Users\\someone\\a.py")) == "f(a.py:7)"
    inside = frame("/home/someone/src/kiro_crew/acp/runtime.py")
    assert turn_timing_probe._frame(inside) == "f(acp/runtime.py:7)"


@pytest.mark.asyncio
async def test_off_the_new_marks_build_nothing(monkeypatch, fresh_probe):
    monkeypatch.setattr(turn_timing, "ENABLED", False)

    def func():
        return 1

    assert turn_timing.pool_call(func) is func
    turn_timing.segment("owner")
    turn_timing.note_attended(True)
    assert turn_timing._current.get() is None


@pytest.mark.asyncio
async def test_the_own_stack_follows_the_await_chain_to_the_innermost_frame(
    monkeypatch, fresh_probe
):
    gate, entered = asyncio.Event(), asyncio.Event()

    async def innermost_wait():
        entered.set()
        await gate.wait()

    async def middle():
        await innermost_wait()

    task = asyncio.ensure_future(middle())
    try:
        await async_wait_until(entered.is_set)
        names = [frame.f_code.co_name for frame in turn_timing_probe._await_chain(task)]
        assert names[:2] == ["wait", "innermost_wait"]
        assert names[-1] == "middle"
    finally:
        gate.set()
        await task


@pytest.mark.asyncio
async def test_no_tool_title_reaches_the_line(monkeypatch, fresh_probe, caplog):
    """A tool with no name prints its ACP kind or ``-``; its title never prints."""
    monkeypatch.setattr(turn_timing, "ENABLED", True)
    caplog.set_level(logging.INFO, logger="kiro_crew.turn_timing")
    turn_timing.ensure("chat-titles", "sse")
    titles = [
        "/home/someone/bin/deploy.sh",
        "https://wiki.example.com/team/secret-plan",
        "alice@example.com",
        "env",
    ]
    for n, title in enumerate(titles):
        turn_timing.tool_event(
            SimpleNamespace(
                kind="tool_call", tool_call_id=f"t{n}", tool_name="", title=title, tool_kind=""
            )
        )
    turn_timing.tool_event(
        SimpleNamespace(
            kind="tool_call", tool_call_id="tk", tool_name="", title="ls", tool_kind="execute"
        )
    )
    turn_timing.emit("visible")

    (line,) = _records(caplog)
    for title in titles:
        assert title not in line
    tools = dict(part.split("=", 1) for part in line.split()[1:])["tools"].split(",")
    assert [t.split("@")[0] for t in tools] == ["-", "-", "-", "-", "kind:execute"]


class _GrowsWhileRead(dict):
    """A steps dict a pool thread adds to while the line walks it."""

    def items(self):
        walk = iter(super().items())
        first = next(walk)
        self[f"late.{len(self)}"] = 1.0  # the thread's write, mid-walk
        yield first
        yield from walk


@pytest.mark.asyncio
async def test_a_pool_thread_still_writing_never_breaks_the_line(monkeypatch, fresh_probe, caplog):
    monkeypatch.setattr(turn_timing, "ENABLED", True)
    caplog.set_level(logging.INFO, logger="kiro_crew.turn_timing")
    turn_timing.ensure("chat-race", "sse")
    rec = turn_timing._current.get()
    rec["steps"] = _GrowsWhileRead({"msg.owner": 1.0, "msg.recall": 2.0})

    turn_timing.emit("no_visible")  # raised on the walk before the copy

    (line,) = _records(caplog)
    assert "steps=msg.owner:1.0,msg.recall:2.0" in line


@pytest.mark.asyncio
async def test_after_the_line_a_late_build_writes_nothing(monkeypatch, fresh_probe):
    monkeypatch.setattr(turn_timing, "ENABLED", True)
    turn_timing.ensure("chat-late", "sse")
    rec = turn_timing._current.get()
    release = asyncio.Event()
    loop = asyncio.get_running_loop()

    def build():
        turn_timing.segment("owner")
        asyncio.run_coroutine_threadsafe(release.wait(), loop).result(FALLBACK_TIMEOUT_SECS)
        turn_timing.segment("recall")  # after the line was written
        return "built"

    future = asyncio.ensure_future(asyncio.to_thread(turn_timing.pool_call(build)))
    try:
        await async_wait_until(lambda: "msg.owner" in rec.get("steps", {}))
        turn_timing.emit("no_visible")
    finally:
        release.set()
        built = await await_until(future, what="the build")
    assert built == "built"
    assert set(rec["steps"]) == {"msg.owner"}


@pytest.mark.asyncio
async def test_a_task_that_is_not_the_turn_s_gets_its_call_unwrapped(monkeypatch, fresh_probe):
    monkeypatch.setattr(turn_timing, "ENABLED", True)
    turn_timing.ensure("chat-own", "sse")

    def func():
        return 1

    async def other_task():
        return turn_timing.pool_call(func)

    assert await asyncio.ensure_future(other_task()) is func
    assert turn_timing.pool_call(func) is not func


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_the_embed_pool_hands_its_call_through_pool_call(monkeypatch, fresh_probe, enabled):
    from kiro_crew import executors

    monkeypatch.setattr(turn_timing, "ENABLED", enabled)
    turn_timing.ensure("chat-pool-seam", "sse")
    handed: list[object] = []
    real = turn_timing.pool_call

    def spy(call):
        out = real(call)
        handed.append((call, out))
        return out

    monkeypatch.setattr(turn_timing, "pool_call", spy)
    assert await executors.run_in_embed_pool(lambda value: value + 1, 41) == 42
    ((call, out),) = handed
    assert (out is call) is (not enabled)


@pytest.mark.asyncio
async def test_a_wrapped_call_s_error_reaches_its_caller(monkeypatch, fresh_probe):
    monkeypatch.setattr(turn_timing, "ENABLED", True)
    turn_timing.ensure("chat-raise", "sse")

    def build():
        raise ValueError("the build's own error")

    with pytest.raises(ValueError, match="the build's own error"):
        await asyncio.to_thread(turn_timing.pool_call(build))


def test_the_test_floor_puts_the_probe_back_as_import_left_it(fresh_probe):
    """A window armed on a loop the test closed would refuse every later window, and
    a sample one test took would land in the next test's turn: the per-test floor
    puts both back as import left them."""
    import conftest_resets_memos

    turn_timing_probe._samples.append((time.monotonic(), 1.0))
    turn_timing_probe._state["window"] = ["armed"]
    conftest_resets_memos._to_import_state()
    assert len(turn_timing_probe._samples) == 0
    assert turn_timing_probe._state == {"task": None, "window": None}


@pytest.mark.asyncio
async def test_a_tool_record_keeps_bounded_strings(monkeypatch, fresh_probe):
    from kiro_crew.constants import MAX_SHORT_STRING

    monkeypatch.setattr(turn_timing, "ENABLED", True)
    turn_timing.ensure("chat-long", "sse")
    call = dict(tool_call_id="i" * 100_000, tool_name="n" * 100_000, mcp_server_name="s")
    turn_timing.tool_event(SimpleNamespace(kind="tool_call", tool_status="pending", **call))
    turn_timing.tool_event(SimpleNamespace(kind="tool_result", tool_status="completed", **call))
    ((key, entry),) = turn_timing._current.get()["tools"].items()
    assert len(key) <= MAX_SHORT_STRING and len(entry["name"]) <= MAX_SHORT_STRING
    assert "end" in entry  # both events reached one record
