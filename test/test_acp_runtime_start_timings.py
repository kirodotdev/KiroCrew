"""Where a runtime start's time went.

The ``acp_cold_start stage=spawn`` line breaks its span into the steps of the
start (``steps=``), and a new or resumed session logs how long each of its MCP
servers took to report (``acp_session_mcp_init``). The spawn test drives a real child (the
packaged fake ACP backend) through the real ``initialize`` handshake, with the
spawn plan, the native skill projection and the post-handshake spec check
replaced; the session test feeds the real reader loop.
"""

from __future__ import annotations

import asyncio
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from acp_runtime_helpers import _feed, _make_runtime

import kiro_crew.acp.runtime as runtime_mod
from kiro_crew import agent as agent_mod
from kiro_crew import platform_compat
from kiro_crew.acp import runtime_session_create, session_mcp, skill_projection
from kiro_crew.acp.harness.base import SpawnPlan
from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.runtime import AcpRuntime, AcpSessionHandle
from kiro_crew.acp.types import METHOD_SESSION_LOAD, METHOD_SESSION_NEW, JsonRpcMessage
from kiro_crew.testing import fake_acp_backend
from kiro_crew.testing.wait import async_wait_until

posix_only = pytest.mark.skipif(
    not platform_compat.IS_POSIX, reason="the fake backend is launched as a POSIX child here"
)

_SLOW_PLAN_SECS = 0.4
_LOCK_HELD_SECS = 0.3
_SLOW_SERVER_SECS = 0.3
# Python 3.12's ``time.monotonic`` on Windows ticks every 15.6 ms and asyncio may run
# a timer up to one tick early, so the MCP test, which runs there too, allows a tick.
_TICK_MS = 16
_RUNTIME_LOGGER = "kiro_crew.acp.runtime"


@pytest.fixture
def _private_subprocess_pool(_floor_monkeypatch):
    # A ready start scans its tree on ``subprocess_executor``, which every test on
    # this xdist worker shares; this pool is drained before the test ends.
    with ThreadPoolExecutor(max_workers=1) as pool:
        _floor_monkeypatch.setattr(runtime_mod, "subprocess_executor", lambda: pool)
        yield


def _runtime(tmp_path, monkeypatch, plan_hook) -> AcpRuntime:
    """A runtime that starts the fake backend; *plan_hook* runs inside the plan step."""
    monkeypatch.setenv("KIROCREW_NATIVE_SKILL_PROJECTION", "1")
    rt = AcpRuntime(work_dir=tmp_path / "wd", agent="kirocrew", sandbox_mode="off")
    rt._KILL_TERM_TIMEOUT = 1.0
    rt._KILL_REAP_TIMEOUT = 1.0

    async def _plan() -> SpawnPlan:
        await plan_hook()
        return SpawnPlan(
            argv=[sys.executable, fake_acp_backend.__file__, "acp", "--agent", "kirocrew"]
        )

    monkeypatch.setattr(rt, "_resolve_spawn_plan", _plan)
    monkeypatch.setattr(
        skill_projection, "prepare_native_skill_projection", lambda _wd, **_kw: None
    )
    monkeypatch.setattr(agent_mod, "require_unchanged_derived_spec", lambda _snapshot: None)
    return rt


def _spawn_line(caplog) -> tuple[float, dict[str, int]]:
    """The ready ``stage=spawn`` line's ``duration_ms`` and its ``steps=`` entries."""
    lines = [
        r.getMessage()
        for r in caplog.records
        if r.name == _RUNTIME_LOGGER
        and r.getMessage().startswith("acp_cold_start stage=spawn outcome=ready")
    ]
    assert len(lines) == 1, lines
    duration = float(re.search(r"duration_ms=([\d.]+)", lines[0]).group(1))
    field = re.search(r" steps=(\S*)", lines[0])
    assert field, lines[0]
    entries = field.group(1).split(",")
    steps = {name: int(ms) for name, ms in (entry.split(":") for entry in entries)}
    return duration, steps


@posix_only
@pytest.mark.asyncio
@pytest.mark.usefixtures("_private_subprocess_pool")
async def test_the_spawn_line_names_each_step_a_slow_plan_and_a_lock_wait(
    tmp_path, monkeypatch, caplog
):
    planned = asyncio.Event()

    async def _slow_plan() -> None:
        # nosemgrep: kirocrew.test-sleep-as-barrier -- the plan's time is the timed quantity, not a barrier: the step is asserted to be at least this long
        await asyncio.sleep(_SLOW_PLAN_SECS)
        planned.set()

    rt = _runtime(tmp_path, monkeypatch, _slow_plan)
    lock = rt._skill_projection_lock()
    try:
        with caplog.at_level("INFO", logger=_RUNTIME_LOGGER):
            async with lock:
                start = asyncio.ensure_future(rt.spawn())
                # The plan returns without another await, so the start is queued on
                # the lock by the time this task runs again.
                await planned.wait()
                # nosemgrep: kirocrew.test-sleep-as-barrier -- the hold is the timed quantity, not a barrier: the step is asserted to be at least this long
                await asyncio.sleep(_LOCK_HELD_SECS)
            await start
    finally:
        await rt.kill(expected=True, reason="test teardown")

    duration, steps = _spawn_line(caplog)
    assert {
        "source",
        "work_dir",
        "plan",
        "projection_lock",
        "projection",
        "checks",
        "launch",
        "resume",
        "track",
        "scope_admission",
        "initialize",
        "post_init",
    } <= set(steps)
    # The slow plan and the lock wait are each charged to their own step, and no step
    # is counted twice: the steps are parts of the span, each rounded to a whole ms.
    assert steps["plan"] >= _SLOW_PLAN_SECS * 1000
    assert steps["projection_lock"] >= _LOCK_HELD_SECS * 1000
    assert sum(steps.values()) <= duration + len(steps)


def _mcp_frame(server: str, *, failed: bool = False) -> dict:
    method = "server_init_failure" if failed else "server_initialized"
    return {
        "method": f"_kiro.dev/mcp/{method}",
        "params": {"sessionId": "sid-mcp", "serverName": server},
    }


@pytest.mark.asyncio
async def test_a_new_session_logs_each_mcp_servers_time_to_report(caplog):
    rt, reader, _ = _make_runtime()
    task = asyncio.create_task(rt._reader_loop())

    async def _staged(count: int) -> None:
        await async_wait_until(
            lambda: len(rt._pending_init_notifications) == count,
            describe=lambda: f"staged frames: {list(rt._pending_init_notifications)}",
        )

    async def _fake_send(method, params, timeout=None):
        if method != METHOD_SESSION_NEW:
            return {}
        # Frames that arrive while session/new is in flight are staged, and each
        # keeps its arrival time until the session folds it.
        _feed(reader, _mcp_frame("fast"))
        _feed(reader, _mcp_frame("broken", failed=True))
        await _staged(2)
        # nosemgrep: kirocrew.test-sleep-as-barrier -- the gap is the timed quantity, not a barrier: the slow server is asserted to be at least this much later
        await asyncio.sleep(_SLOW_SERVER_SECS)
        _feed(reader, _mcp_frame("slow"))
        await _staged(3)
        return {"sessionId": "sid-mcp"}

    try:
        with patch.object(rt, "_send_and_await", _fake_send):
            with patch.object(AcpSessionHandle, "drain_init", AsyncMock()):
                with caplog.at_level("INFO", logger=_RUNTIME_LOGGER):
                    await rt.create_session(cwd="/w", agent="kirocrew", mcp_servers=[])
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    lines = _mcp_lines(caplog)
    assert len(lines) == 1, lines
    assert " servers=3 starting=0 " in lines[0]
    field = re.search(r"slowest=(\S+)", lines[0]).group(1)
    slowest = {name: int(ms) for name, ms in (entry.split(":") for entry in field.split(","))}
    assert next(iter(slowest)) == "slow"
    assert slowest["slow"] >= _SLOW_SERVER_SECS * 1000 - _TICK_MS
    # Each server is timed to its own frame, not to the ready session: the two
    # that reported before the gap are a gap earlier (each entry rounded to a ms).
    gap = slowest["slow"] - max(slowest["fast"], slowest["broken"])
    assert gap >= _SLOW_SERVER_SECS * 1000 - _TICK_MS - 1


async def _resume_with_frames(caplog, frames: list[dict], declared: tuple[str, ...] = ()):
    """``load_session`` of ``sid-mcp`` while *frames* arrive, its *declared* servers set.

    The frames are fed while ``session/load`` is in flight, so they are staged and
    folded once the session's report opens, as on a real resume. *declared* stands
    for the spec servers the start waits for (``record_declared``), set during the
    readiness drain. The agent's spec is not materialized, so the session is sent
    no spec servers on any host: rebuilt, the default spec names Kiro Crew's own
    servers wherever its launcher resolves, and ``crew=`` would follow the host.
    """
    rt, reader, _ = _make_runtime()
    rt._can_load_session = True
    task = asyncio.create_task(rt._reader_loop())

    async def _fake_send(method, params, timeout=None):
        if method != METHOD_SESSION_LOAD:
            return {}
        for frame in frames:
            _feed(reader, frame)
        await async_wait_until(
            lambda: len(rt._pending_init_notifications) == len(frames),
            describe=lambda: f"staged frames: {list(rt._pending_init_notifications)}",
        )
        return {"modes": {"currentModeId": "kirocrew"}, "models": []}

    async def _drain(*_args, **_kwargs):
        rt._mcp_reports()["sid-mcp"].declared = declared

    try:
        with patch.object(rt, "_send_and_await", _fake_send):
            with patch.object(AcpSessionHandle, "drain_init", _drain):
                with patch.object(session_mcp, "ensure_agent_materialized", lambda _a: True):
                    with caplog.at_level("INFO", logger=_RUNTIME_LOGGER):
                        await rt.load_session(
                            "/s/sid-mcp.json", "sid-mcp", cwd="/w", agent="kirocrew"
                        )
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    return _mcp_lines(caplog)


@pytest.mark.asyncio
async def test_a_resumed_session_logs_the_same_mcp_line_as_a_new_one(caplog):
    frames = [_mcp_frame("fast"), _mcp_frame("broken", failed=True)]
    lines = await _resume_with_frames(caplog, frames)
    assert len(lines) == 1, lines
    assert re.fullmatch(
        rf"acp_session_mcp_init ready_ms=\d+ servers={len(frames)} starting=0 slowest=\S+"
        r" crew= not_ready=",
        lines[0],
    ), lines[0]
    field = re.search(r"slowest=(\S+)", lines[0]).group(1)
    assert {entry.split(":")[0] for entry in field.split(",")} == {"fast", "broken"}
    assert "sid-mcp" not in lines[0]


@pytest.mark.asyncio
async def test_a_resume_none_of_whose_servers_reported_says_so(caplog):
    declared = ("kirocrew-core", "kirocrew-cron")
    lines = await _resume_with_frames(caplog, [], declared=declared)
    assert len(lines) == 1, lines
    assert f" servers=0 starting={len(declared)} slowest=" in lines[0]


@pytest.mark.asyncio
async def test_a_resume_where_no_server_reported_still_logs_the_line(caplog):
    lines = await _resume_with_frames(caplog, [])
    assert len(lines) == 1, lines
    assert " servers=0 starting=0 slowest= crew= not_ready=" in lines[0]


def test_the_mcp_line_names_crew_servers_and_the_ones_not_ready(caplog):
    report = McpSessionReport()
    report.begin_session([{"name": "kirocrew-core"}, {"name": "kirocrew-work"}, {"name": "github"}])
    report.declared = ("kirocrew-cron",)
    for frame in (
        _mcp_frame("kirocrew-core"),
        _mcp_frame("kirocrew-work", failed=True),
        _mcp_frame("github", failed=True),
    ):
        report.record_frame(JsonRpcMessage.from_dict(frame), owned=True)
    runtime = SimpleNamespace(_mcp_reports=lambda: {"sid-mcp": report})
    with caplog.at_level("INFO", logger=_RUNTIME_LOGGER):
        runtime_session_create._log_mcp_settle_times(runtime, "sid-mcp", 0.0)
    lines = _mcp_lines(caplog)
    assert len(lines) == 1, lines
    # Kiro Crew's own servers only, in its order; ``github`` failed but is not one.
    assert lines[0].endswith(
        " crew=kirocrew-cron,kirocrew-core,kirocrew-work"
        " not_ready=kirocrew-cron:connecting,kirocrew-work:failed"
    ), lines[0]


def test_the_mcp_line_counts_the_declared_servers_still_starting(caplog):
    report = McpSessionReport()
    report.begin_session([])
    report.declared = ("early", "late")
    early = JsonRpcMessage.from_dict(_mcp_frame("early"))
    report.record_frame(early, owned=True)
    runtime = SimpleNamespace(_mcp_reports=lambda: {"sid-mcp": report})
    with caplog.at_level("INFO", logger=_RUNTIME_LOGGER):
        runtime_session_create._log_mcp_settle_times(runtime, "sid-mcp", early.received_at)
    lines = _mcp_lines(caplog)
    assert len(lines) == 1, lines
    # ``late`` reports after the session is ready: counted, not timed.
    assert " servers=1 starting=1 slowest=early:0" in lines[0]
    assert "sid-mcp" not in lines[0]


def _mcp_lines(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == _RUNTIME_LOGGER and r.getMessage().startswith("acp_session_mcp_init ")
    ]
