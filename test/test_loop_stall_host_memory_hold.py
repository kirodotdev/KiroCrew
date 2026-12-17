"""A host-wide memory stall does not end the gateway; a real wedge still does.

``LoopStallWatchdog`` with a ``host_stalled`` reader: while it reads a stall, each
beat and each poll arm the kernel alarm ``HOST_STALL_GRACE_MAX_SECS`` past the budget,
and the daemon thread exits on the budget net of the time it could not run. On a
desktop budget (``exit_after`` below ``stall_after``) this is the only thing between
an alarm armed before a host stall and its firing on resume. Off when the desktop
app hosts the gateway, or with no reader. The fake-clock tests record every arm and
exit; the real-child test stops a real watchdog with ``SIGSTOP``.
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest
from test_loop_stall_host_pause_exit import _read_line

from kiro_crew import platform_compat
from kiro_crew.dashboard.loop_watchdog import HOST_STALL_GRACE_MAX_SECS, LoopStallWatchdog

_BUDGET = 25.0
_POLL = 5.0


class _Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


class _Fixture:
    """A started watchdog on the desktop budget whose daemon thread is stepped by hand."""

    def __init__(self, *, desktop_hosted: bool = False, reader: bool = True) -> None:
        self.clock = _Clock()
        self.arms: list[float] = []
        self.exits: list[float] = []
        self.stalled = False
        self.lines: list[str] = []
        log = logging.Logger("test.loop_stall_host_memory_hold")
        handler = logging.Handler()
        handler.emit = lambda record: self.lines.append(record.getMessage())  # type: ignore[method-assign]
        log.addHandler(handler)
        self.wd = LoopStallWatchdog(
            stall_after=30.0,
            exit_after=_BUDGET,
            poll_interval=_POLL,
            enrich_after=1000.0,
            now=self.clock,
            suspend_clock=lambda: None,
            dump=lambda: None,
            arm_later=self.arms.append,
            cancel_later=lambda: None,
            exit_now=lambda: self.exits.append(self.clock.t),
            loop_major_faults=lambda _tid: None,
            # A wedged loop thread's progress is flat. Read for real (the fabric's busy
            # deferral, on), any other thread taking the GIL moves this one's switches.
            loop_progress=lambda _tid: 0,
            log=log,
            host_stalled=(lambda: self.stalled) if reader else None,
            desktop_hosted=desktop_hosted,
        )
        self.wd._run = lambda: None  # type: ignore[method-assign]
        self.wd.start()

    def poll_at(self, silence: float) -> None:
        self.clock.t = self.wd._last_beat + silence
        self.wd.check()

    def close(self) -> None:
        self.wd.stop()


@pytest.fixture
def fx():
    fixture = _Fixture()
    yield fixture
    fixture.close()


def test_without_a_stall_the_desktop_budget_keeps_its_exact_alarm(fx: _Fixture) -> None:
    fx.arms.clear()
    fx.wd.beat()
    fx.poll_at(5.0)
    fx.poll_at(10.0)
    assert fx.arms == [_BUDGET]
    fx.poll_at(30.0)
    assert fx.exits == []  # the kernel alarm, not this thread, ends it


def test_a_stall_moves_the_alarm_and_the_next_beat_keeps_it_moved(fx: _Fixture) -> None:
    fx.wd.beat()
    fx.arms.clear()
    fx.stalled = True
    fx.poll_at(5.0)
    assert fx.arms == [_BUDGET + HOST_STALL_GRACE_MAX_SECS - 5.0]
    assert any("host is stalling on memory" in line for line in fx.lines)
    fx.wd.beat()
    assert fx.arms[-1] == _BUDGET + HOST_STALL_GRACE_MAX_SECS


def test_a_paging_deferral_cannot_pull_the_hold_back(fx: _Fixture) -> None:
    fx.stalled = True
    fx.poll_at(5.0)
    fx.wd.beat()
    # Something (a paging deferral) re-arms the alarm earlier in this silence.
    fx.wd._rearm_alarm(60.0)
    fx.poll_at(10.0)
    assert fx.arms[-1] == _BUDGET + HOST_STALL_GRACE_MAX_SECS - 10.0


def test_a_poll_that_sampled_before_a_beat_leaves_the_beats_ownership(fx: _Fixture) -> None:
    fx.stalled = True
    fx.poll_at(5.0)
    stale = fx.wd._beat_generation
    fx.wd.beat()  # lands during the poll's PSI read
    fx.wd._hold_while_host_stalls(5.0, stale)
    assert fx.wd._held_generation == fx.wd._beat_generation
    fx.stalled = False
    for silence in (5.0, 10.0, 15.0, 20.0, 25.0):
        fx.poll_at(silence)
    assert len(fx.exits) == 1  # the wedge still exits on its budget


def test_a_host_pause_during_a_stall_does_not_exit(fx: _Fixture) -> None:
    fx.stalled = True
    fx.poll_at(5.0)
    fx.wd.beat()
    fx.poll_at(5.0)
    # The host stops every thread for 60 s: the next poll comes 60 s late.
    fx.poll_at(70.0)
    assert fx.exits == []
    assert max(fx.arms) == _BUDGET + HOST_STALL_GRACE_MAX_SECS


def test_a_wedge_during_a_stall_still_exits_on_the_budget(fx: _Fixture) -> None:
    fx.stalled = True
    fx.poll_at(5.0)
    fx.wd.beat()
    for silence in (5.0, 10.0, 15.0, 20.0):
        fx.poll_at(silence)
    assert fx.exits == []
    fx.poll_at(25.0)
    assert len(fx.exits) == 1


def test_a_stall_that_ends_mid_silence_keeps_the_thread_exit(fx: _Fixture) -> None:
    fx.stalled = True
    fx.poll_at(5.0)
    fx.wd.beat()
    fx.poll_at(5.0)
    fx.stalled = False
    fx.poll_at(10.0)
    fx.poll_at(15.0)
    fx.poll_at(20.0)
    fx.poll_at(25.0)
    assert len(fx.exits) == 1
    fx.wd.beat()  # after the stall a beat arms the exact budget again
    assert fx.arms[-1] == _BUDGET


@pytest.mark.parametrize("kind", ["desktop", "no-reader"])
def test_desktop_hosted_or_no_reader_holds_nothing(kind: str) -> None:
    fixture = _Fixture(desktop_hosted=kind == "desktop", reader=kind == "desktop")
    try:
        fixture.stalled = True
        fixture.wd.beat()
        fixture.poll_at(5.0)
        fixture.poll_at(10.0)
        fixture.wd.beat()
        assert set(fixture.arms) == {_BUDGET}
    finally:
        fixture.close()


# ── A real watchdog on a 3 s desktop budget, stopped by SIGSTOP for 6 s ─────────
# The child beats every 0.1 s for 2 s first, so two of the watchdog's 1 s polls
# read the stall and move the alarm before the stop. Without the hold the alarm is
# due 3 s after the last beat, inside the 6 s pause, and fires on resume.
_REAL_BUDGET = 3.0
_REAL_PAUSE = 6.0
_REAL_DEADLINE = 60.0


def _child(dump: Path, hold: bool) -> str:
    return textwrap.dedent(f"""
        import logging, sys, time
        from kiro_crew.dashboard.loop_watchdog import LoopStallWatchdog
        f = open({str(dump)!r}, "w", encoding="utf-8")
        f.write("# header\\n\\n")
        wd = LoopStallWatchdog(
            stall_after=30.0, exit_after={_REAL_BUDGET}, poll_interval=1.0,
            enrich_after=100.0, dump_file=f, log=logging.getLogger("t"),
            host_stalled=(lambda: True) if {hold} else None,
        )
        wd.start()
        give_up = time.monotonic() + {_REAL_DEADLINE}
        # With a reader, beat until a poll has armed the hold, so the parent's stop
        # always lands after it.
        while {hold} and wd._held_generation is None:
            wd.beat()
            time.sleep(0.1)
            if time.monotonic() > give_up:
                sys.exit(4)
        prev = time.monotonic()
        resumed = None
        # The parent may stop us as soon as it reads this line.
        print("beating", flush=True)
        while resumed is None or prev - resumed < 2.0:
            wd.beat()
            time.sleep(0.1)
            now = time.monotonic()
            if resumed is None and now - prev > {_REAL_BUDGET}:
                resumed = now
            prev = now
            if now > give_up:
                sys.exit(3)
        print("survived", flush=True)
        time.sleep({_REAL_DEADLINE})  # the loop wedges: no more beats
        sys.exit(0)
        """)


def _run_paused(tmp_path: Path, hold: bool) -> tuple[str, int, Path]:
    """Stop the beating child for ``_REAL_PAUSE``; its next line, its status, its dump."""
    dump = tmp_path / "loopstall.txt"
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    proc = subprocess.Popen(
        [sys.executable, "-X", "faulthandler", "-c", _child(dump, hold)],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        cwd=str(cwd),
        bufsize=0,
    )
    try:
        assert proc.stdout is not None
        deadline = time.monotonic() + _REAL_DEADLINE
        assert _read_line(proc.stdout, deadline) == "beating"
        os.kill(proc.pid, signal.SIGSTOP)
        time.sleep(_REAL_PAUSE)  # flake-ok: the length of the pause is the scenario under test
        os.kill(proc.pid, signal.SIGCONT)
        line = _read_line(proc.stdout, deadline)
        return line, proc.wait(timeout=max(1.0, deadline - time.monotonic())), dump
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
        proc.stdout.close()


@pytest.mark.skipif(
    not (hasattr(signal, "SIGSTOP") and platform_compat.process_alarm_available()),
    reason="needs SIGSTOP and the kernel process alarm",
)
@pytest.mark.xdist_group(name="loop_stall_host_pause_real_child")
@pytest.mark.parametrize("hold", [True, False])
def test_a_real_host_pause_during_a_stall_leaves_the_gateway_running(
    tmp_path: Path, hold: bool
) -> None:
    line, status, dump = _run_paused(tmp_path, hold)
    # With the hold the child survives the pause, then its wedge still ends it with
    # the alarm's dump; without it the alarm armed before the pause fires on resume.
    assert line == ("survived" if hold else "")
    assert status in (-signal.SIGALRM, -signal.SIGSEGV, -signal.SIGBUS)
    text = dump.read_text(encoding="utf-8", errors="replace")
    assert "Thread 0x" in text or "Current thread 0x" in text


@pytest.mark.parametrize("desktop", [True, False])
def test_the_gateway_wires_the_psi_reader_and_the_desktop_flag(
    monkeypatch: pytest.MonkeyPatch, desktop: bool
) -> None:
    import asyncio

    from kiro_crew.dashboard import server
    from kiro_crew.dashboard.loop_watchdog import host_memory_stalled

    built: list[dict[str, object]] = []

    class _Recording:
        def __init__(self, **kwargs: object) -> None:
            built.append(kwargs)

    # Owner functions run on the server module's globals: patch there.
    monkeypatch.setattr(server, "sweep_stale_dumps", lambda: None)
    monkeypatch.setattr(server, "rotate_dumps", lambda: None)
    monkeypatch.setattr(server, "open_dump_file", lambda: None)
    monkeypatch.setattr(server, "LoopStallWatchdog", _Recording)
    monkeypatch.setattr(server, "load_loop_stall_exit_after", lambda _e: 25)
    monkeypatch.setattr(server, "hosted_by_desktop", lambda: desktop)
    monkeypatch.setattr(server, "register_pre_exec_stop", lambda *_a: None)
    asyncio.run(server._open_loop_watchdog({}))
    assert built[0]["host_stalled"] is host_memory_stalled
    assert built[0]["desktop_hosted"] is desktop


def _windows_off_kwargs(monkeypatch, server, recorder) -> set[str]:
    """The arguments main's Windows branch passes: the same build with the switch off."""
    import asyncio

    from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV

    built: list[dict[str, object]] = []
    monkeypatch.setattr(recorder, "__init__", lambda self, **kw: built.append(kw))
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "0")
    asyncio.run(server._open_loop_watchdog({}))
    monkeypatch.setenv(RUNTIME_FABRIC_ENV, "1")
    return set(built[0])


@pytest.mark.parametrize("desktop", [False, True], ids=["browser", "desktop"])
@pytest.mark.parametrize("fabric", [False, True], ids=["fabric-off", "fabric-on"])
def test_windows_takes_the_page_fault_reader_only_with_the_fabric_on(
    monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest, fabric: bool, desktop: bool
) -> None:
    """On Windows the process page-fault deferral is the runtime fabric's; off, the
    gateway builds main's watchdog there, the PSI reader and desktop flag included."""
    import asyncio

    from kiro_crew.dashboard import server
    from kiro_crew.dashboard.loop_watchdog import (
        host_memory_stalled,
        read_process_pagefaults_under_pressure,
    )
    from kiro_crew.edition_locks import RUNTIME_FABRIC_ENV

    if fabric:
        request.getfixturevalue("runtime_fabric_on")
    else:
        monkeypatch.setenv(RUNTIME_FABRIC_ENV, "0")
    built: list[dict[str, object]] = []

    class _Recording:
        def __init__(self, **kwargs: object) -> None:
            built.append(kwargs)

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(platform_compat, "IS_MACOS", False)
    monkeypatch.setattr(server, "sweep_stale_dumps", lambda: None)
    monkeypatch.setattr(server, "rotate_dumps", lambda: None)
    monkeypatch.setattr(server, "open_dump_file", lambda: None)
    monkeypatch.setattr(server, "LoopStallWatchdog", _Recording)
    monkeypatch.setattr(server, "load_loop_stall_exit_after", lambda _e: 25)
    monkeypatch.setattr(server, "hosted_by_desktop", lambda: desktop)
    monkeypatch.setattr(server, "register_pre_exec_stop", lambda *_a: None)
    asyncio.run(server._open_loop_watchdog({}))
    if fabric:
        off_kwargs = _windows_off_kwargs(monkeypatch, server, _Recording)
        assert built[0]["loop_major_faults"] is read_process_pagefaults_under_pressure
        assert built[0]["host_stalled"] is host_memory_stalled
        assert built[0]["desktop_hosted"] is desktop
        assert callable(built[0]["reasons"])
        assert "tree_hold" in built[0]
        assert set(built[0]) == {*off_kwargs, "loop_major_faults"}
    else:
        assert "loop_major_faults" not in built[0]
        assert built[0]["host_stalled"] is host_memory_stalled
        assert built[0]["desktop_hosted"] is desktop
