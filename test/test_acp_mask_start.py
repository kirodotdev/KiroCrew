"""The Windows harness mask's labelling does not spend the harness's ``initialize`` budget.

On native Windows a masked harness is started through ``sandbox_windows_launcher``,
which labels every hidden path before it starts the harness. The launcher says so on
stderr once the harness runs, the spawn's stderr drain sets ``_mask_started`` on that
line, and both drivers' ``_admit_scope`` wait for it under its own bound before
``initialize`` gets its whole budget. The startup watchdog widens by that bound on
Windows, so it still expires after every budget the start can spend.

No test starts a process or reaches Win32. Time is a :class:`ManualClock` that moves
only when the wait sleeps, and the processes are fakes. Names this change adds are
imported inside the tests, so on a tree without them each test fails by itself.
"""

from __future__ import annotations

import asyncio
import functools
import sys
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import platform_compat
from kiro_crew import sandbox_windows_launcher as launcher
from kiro_crew.acp import runtime_spawn_launch as rt_launch
from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.client_timeouts import _INIT_TIMEOUT
from kiro_crew.acp.runtime import _INITIALIZE_TIMEOUT, AcpRuntime, AcpRuntimeError
from kiro_crew.config import live
from kiro_crew.constants import INITIALIZE_TIMEOUT_SECS
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import finished

#: The launcher's line, spelled out: it is the protocol between two processes.
_STARTED = "kirocrew-sandbox(windows): the harness started"


def _fake_process() -> MagicMock:
    proc = MagicMock()
    proc.stdin = MagicMock()
    proc.stdin.write = MagicMock()
    proc.stdin.drain = AsyncMock()
    proc.returncode = None
    proc.pid = UNALLOCATABLE_PID
    return proc


def _masked_runtime() -> tuple[AcpRuntime, MagicMock]:
    """A runtime holding a fake, running masked process with no scope."""
    rt = AcpRuntime(work_dir="/tmp")
    proc = _fake_process()
    rt._process = proc
    rt._pid = UNALLOCATABLE_PID
    rt._scope_unit = ""
    rt._mask_started = asyncio.Event()
    return rt, proc


def _masked_client(tmp_path: Path) -> tuple[AcpClient, MagicMock]:
    client = AcpClient(work_dir=tmp_path)
    proc = _fake_process()
    client._process = proc
    client._pid = UNALLOCATABLE_PID
    client._scope_unit = ""
    client._mask_started = asyncio.Event()
    return client, proc


def _manual_wait(monkeypatch: pytest.MonkeyPatch, clock: ManualClock, on_sleep: Any = None) -> None:
    """Run the mask wait on *clock*; *on_sleep(sleeps)* runs at every pause."""
    try:
        from kiro_crew.acp import mask_start
    except ImportError:
        return  # A tree without the stage: there is no wait to put on the clock.

    sleeps = []

    async def _sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock.sleep(seconds)
        if on_sleep is not None:
            on_sleep(len(sleeps))
        await asyncio.sleep(0)

    monkeypatch.setattr(
        mask_start,
        "wait_for_harness",
        functools.partial(mask_start.wait_for_harness, clock=clock.monotonic, sleep=_sleep),
    )


# The launcher says when the harness runs, and only then.


class _Kernel32:
    def CloseHandle(self, _handle: object) -> int:  # noqa: N802 - Win32 name
        return 1

    def WaitForSingleObject(self, _handle: object, _ms: int) -> int:  # noqa: N802
        return launcher._WAIT_OBJECT_0

    def GetExitCodeProcess(self, _handle: object, code: Any) -> int:  # noqa: N802
        code._obj.value = 0
        return 1

    def TerminateJobObject(self, _job: object, _code: int) -> int:  # noqa: N802
        return 1


def _launcher_run(monkeypatch: pytest.MonkeyPatch, *, refuse: bool) -> tuple[int, list]:
    """Run the launcher's ``_run`` on fakes, recording labelling, start and every line."""
    events: list = []

    class _Mask:
        def __init__(self, *_args: object) -> None:
            pass

        def apply(self, _user: object) -> None:
            if refuse:
                raise launcher.Refusal("a hidden path could not be protected")
            events.append("labelled")

    def _start(*_args: object) -> tuple[str, str]:
        events.append("harness")
        return "process", "job"

    monkeypatch.setattr(launcher, "load_plan", lambda _path: {"project": ""})
    monkeypatch.setattr(launcher, "_win", lambda: (object(), _Kernel32()))
    monkeypatch.setattr(launcher, "child_environment", lambda _plan, env: env)
    monkeypatch.setattr(launcher, "trust_project_for_git", lambda *_args: None)
    monkeypatch.setattr(launcher, "Mask", _Mask)
    monkeypatch.setattr(launcher, "build_token", lambda *_args: ("token", "user"))
    monkeypatch.setattr(launcher, "_own_temp", lambda *_args: None)
    monkeypatch.setattr(launcher, "start_harness", _start)
    monkeypatch.setattr(launcher, "_say", lambda message: events.append(("say", message)))
    # The launcher ignores Ctrl+C while it waits; the test process must not.
    monkeypatch.setattr(launcher.signal, "signal", lambda *_args: None)
    return launcher._run(["plan.json", "codex-acp"]), events


@pytest.mark.skipif(sys.platform != "win32", reason="the launcher's _run reads ctypes.wintypes")
def test_the_launcher_says_the_harness_started_after_it_started_it(monkeypatch) -> None:
    code, events = _launcher_run(monkeypatch, refuse=False)

    assert code == 0
    assert events == ["labelled", "harness", ("say", "the harness started")]
    assert launcher.REFUSAL_PREFIX + "the harness started" == _STARTED


@pytest.mark.skipif(sys.platform != "win32", reason="the launcher's _run reads ctypes.wintypes")
def test_a_launcher_that_refuses_never_says_the_harness_started(monkeypatch) -> None:
    code, events = _launcher_run(monkeypatch, refuse=True)

    assert code == launcher.EXIT_REFUSED
    assert "harness" not in events
    assert ("say", "the harness started") not in events


def test_the_launcher_says_the_harness_started_before_resuming_it() -> None:
    """The marker precedes ``ResumeThread``: a resumed harness sharing stderr could
    write an unterminated line that swallows the marker the reader must match."""
    source = Path(launcher.__file__).read_text(encoding="utf-8")
    start = source.index("def start_harness(")
    end = source.index("\ndef ", start + 1)
    body = source[start:end]
    assert body.index("_say(HARNESS_STARTED)") < body.index("ResumeThread(info.hThread)")
    run_start = source.index("def _run(")
    run_body = source[run_start:]
    assert "_say(HARNESS_STARTED)" not in run_body


def test_the_gateway_reads_the_line_the_launcher_writes() -> None:
    from kiro_crew.acp import mask_start

    assert launcher.STARTED_LINE == _STARTED
    assert mask_start.is_started_line(_STARTED)
    assert not mask_start.is_started_line(launcher.REFUSAL_PREFIX + "something else")


# The wait.


@pytest.mark.asyncio
async def test_the_wait_ends_when_the_line_is_read() -> None:
    from kiro_crew.acp import mask_start

    clock = ManualClock(monotonic_start=1000.0)
    started = asyncio.Event()
    pauses = 0

    async def _sleep(seconds: float) -> None:
        nonlocal pauses
        pauses += 1
        clock.sleep(seconds)
        if pauses == 3:
            started.set()

    outcome, waited = await finished(
        mask_start.wait_for_harness(
            started, exited=lambda: False, clock=clock.monotonic, sleep=_sleep
        ),
        "the mask wait",
    )

    assert outcome == mask_start.STARTED
    assert waited == pytest.approx(3 * mask_start.POLL_INTERVAL_S)


@pytest.mark.asyncio
async def test_the_wait_ends_at_its_bound_or_at_an_exit() -> None:
    from kiro_crew.acp import mask_start

    clock = ManualClock(monotonic_start=1000.0)

    async def _sleep(seconds: float) -> None:
        clock.sleep(seconds)

    timed_out = await finished(
        mask_start.wait_for_harness(
            asyncio.Event(), exited=lambda: False, bound_s=2.0, clock=clock.monotonic, sleep=_sleep
        ),
        "the mask wait",
    )
    exited = await finished(
        mask_start.wait_for_harness(
            asyncio.Event(), exited=lambda: True, clock=clock.monotonic, sleep=_sleep
        ),
        "the mask wait",
    )

    assert timed_out == (mask_start.TIMEOUT, pytest.approx(2.0))
    assert exited == (mask_start.EXITED, 0.0)


# Both drivers: initialize keeps its whole budget from the harness's own start.


@pytest.mark.asyncio
async def test_the_runtime_starts_initialize_only_once_the_harness_runs(monkeypatch) -> None:
    rt, proc = _masked_runtime()
    clock = ManualClock(monotonic_start=1000.0)
    # Five minutes of labelling, about what a data home in daily use takes.
    _manual_wait(monkeypatch, clock, lambda n: n == 1200 and rt._mask_started.set())

    budget = await finished(rt_launch._admit_scope(rt), "the mask wait")

    assert clock.monotonic() - 1000.0 == pytest.approx(300.0)
    assert budget == _INITIALIZE_TIMEOUT
    proc.stdin.write.assert_not_called()


@pytest.mark.asyncio
async def test_a_runtime_whose_mask_never_finishes_ends_with_an_error_naming_it(
    monkeypatch,
) -> None:
    rt, proc = _masked_runtime()
    clock = ManualClock(monotonic_start=1000.0)
    _manual_wait(monkeypatch, clock)

    with pytest.raises(AcpRuntimeError) as raised:
        await finished(rt_launch._admit_scope(rt), "the mask wait")

    from kiro_crew.constants import WINDOWS_MASK_PREPARE_TIMEOUT_SECS

    assert "Windows harness mask" in str(raised.value)
    assert f"within {WINDOWS_MASK_PREPARE_TIMEOUT_SECS:g}s" in str(raised.value)
    assert clock.monotonic() - 1000.0 == pytest.approx(WINDOWS_MASK_PREPARE_TIMEOUT_SECS)
    proc.stdin.write.assert_not_called()


@pytest.mark.asyncio
async def test_a_launcher_that_exits_goes_on_to_the_initialize_death(monkeypatch) -> None:
    rt, proc = _masked_runtime()
    proc.returncode = 126
    _manual_wait(monkeypatch, ManualClock(monotonic_start=1000.0))

    assert await finished(rt_launch._admit_scope(rt), "the mask wait") == _INITIALIZE_TIMEOUT


@pytest.mark.asyncio
async def test_an_unmasked_runtime_does_not_wait(monkeypatch) -> None:
    rt, _ = _masked_runtime()
    rt._mask_started = None
    clock = ManualClock(monotonic_start=1000.0)
    _manual_wait(monkeypatch, clock)

    assert await finished(rt_launch._admit_scope(rt), "the mask wait") == _INITIALIZE_TIMEOUT
    assert clock.monotonic() == 1000.0


@pytest.mark.asyncio
async def test_the_client_starts_initialize_only_once_the_harness_runs(
    tmp_path, monkeypatch
) -> None:
    client, proc = _masked_client(tmp_path)
    clock = ManualClock(monotonic_start=1000.0)
    _manual_wait(monkeypatch, clock, lambda n: n == 1200 and client._mask_started.set())

    budget = await finished(client._admit_scope(), "the mask wait")

    assert clock.monotonic() - 1000.0 == pytest.approx(300.0)
    assert budget == _INIT_TIMEOUT
    proc.stdin.write.assert_not_called()


@pytest.mark.asyncio
async def test_a_client_whose_mask_never_finishes_ends_with_a_terminal_error(
    tmp_path, monkeypatch
) -> None:
    client, proc = _masked_client(tmp_path)
    _manual_wait(monkeypatch, ManualClock(monotonic_start=1000.0))

    from kiro_crew.acp.mask_prepare_timeout import AcpMaskPrepareTimeout

    with pytest.raises(AcpMaskPrepareTimeout) as raised:
        await finished(client._admit_scope(), "the mask wait")

    assert "Windows harness mask" in str(raised.value)
    assert raised.value.transient is False
    assert raised.value.user_worded is True
    proc.stdin.write.assert_not_called()


# The drains read the line, and keep it out of the stderr tail.


def _stderr(*lines: bytes) -> asyncio.StreamReader:
    reader = asyncio.StreamReader()
    reader.feed_data(b"".join(lines))
    reader.feed_eof()
    return reader


@pytest.mark.asyncio
async def test_the_runtime_drain_sets_the_event_on_the_launcher_line() -> None:
    rt, proc = _masked_runtime()
    proc.stderr = _stderr(_STARTED.encode() + b"\r\n", b"codex says hello\n")

    await finished(rt._drain_stderr(), "the stderr drain")

    assert rt._mask_started.is_set()
    assert rt._stderr_lines == ["codex says hello"]


@pytest.mark.asyncio
async def test_the_client_drain_sets_the_event_on_the_launcher_line(tmp_path) -> None:
    client, _ = _masked_client(tmp_path)

    await finished(
        client._drain_stderr(_stderr(_STARTED.encode() + b"\r\n", b"codex says hello\n")),
        "the stderr drain",
    )

    assert client._mask_started.is_set()
    assert list(client._stderr_lines) == ["codex says hello"]


# The launch says which spawns are masked.


def test_the_launch_names_a_spawn_that_runs_the_mask_launcher(monkeypatch) -> None:
    from kiro_crew import sandbox_windows
    from kiro_crew.acp import launch as launch_mod
    from kiro_crew.sandbox_argv import _LAUNCHER_INTERPRETER_FLAGS

    masked = [sys.executable, *_LAUNCHER_INTERPRETER_FLAGS, sandbox_windows._launcher_path()]
    masked += ["plan.json", "codex-acp"]
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)

    assert launch_mod._runs_the_windows_mask(masked) is True
    assert launch_mod._runs_the_windows_mask(["codex-acp"]) is False
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    assert launch_mod._runs_the_windows_mask(masked) is False


# The startup watchdog still expires after every budget a masked start can spend.


def _budgets(monkeypatch: pytest.MonkeyPatch, session_new: float, collect: int) -> None:
    from types import SimpleNamespace

    cfg = SimpleNamespace(
        agent=SimpleNamespace(
            session_start_timeout_secs=session_new, start_collect_timeout_secs=collect
        )
    )
    monkeypatch.setattr(live, "snapshot", lambda: cfg)


@pytest.mark.parametrize("windows", [True, False], ids=["windows", "elsewhere"])
def test_the_watchdog_covers_two_masked_rounds_on_windows_only(
    monkeypatch, windows, close_subagent_managers
) -> None:
    from kiro_crew.constants import WINDOWS_MASK_PREPARE_TIMEOUT_SECS
    from kiro_crew.subagent import (
        _STARTUP_COLLECT_GRACE_SECS,
        _STARTUP_LAUNCH_MARGIN_SECS,
        SubagentManager,
    )

    _budgets(monkeypatch, 90, 300)
    manager = SubagentManager(sessions=MagicMock(), ctx_builder=MagicMock())
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    mask = WINDOWS_MASK_PREPARE_TIMEOUT_SECS if windows else 0.0

    deadline = manager._startup_deadline

    assert deadline == int(
        2 * (90 + INITIALIZE_TIMEOUT_SECS + mask)
        + 300
        + _STARTUP_COLLECT_GRACE_SECS
        + _STARTUP_LAUNCH_MARGIN_SECS
    )
