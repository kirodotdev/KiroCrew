"""A tool the oracle reads as steadily there is asked again once per ``check_after_secs``.

The dispatch loop wakes every ``QUEUE_POLL_SECS`` on an empty queue. Past
``check_after_secs`` of tool silence a wake consults the liveness oracle;
asked on every wake, a parked shell call would cost about twelve consults a
minute however long it ran. After two steady readings in a row (a /proc shell
child the oracle tracks, or a trusted ``wait`` inside its duration) the next
consult waits a whole ``check_after_secs``. Every other reading keeps the
per-wake cadence, and what a consult decides is unchanged.

The oracle is the real one, on a fake ``/proc`` tree and the same fake clock
as the handle; the polled queue advances that clock by one exact poll per
empty read, so every instant below is computed, not measured.
"""

from __future__ import annotations

import asyncio
import types
from collections.abc import Callable
from unittest.mock import AsyncMock, MagicMock

import pytest
from test_acp_liveness import FakeProc, _needs_tick_rate
from test_acp_liveness_darwin import FakeBackend

from conftest import requires_symlinks
from kiro_crew import platform_compat
from kiro_crew.acp import (
    fabric_session_handle_dispatch,
    liveness,
    liveness_proc,
    session_handle,
    session_handle_class,
    session_handle_watchdog,
)
from kiro_crew.acp.fabric_liveness import DispatchLoopOracle
from kiro_crew.acp.liveness import VERDICT_UNKNOWN, VERDICT_WORKING, LivenessOracle, ToolCallState
from kiro_crew.acp.session_handle import AcpSessionHandle, WatchdogSettings
from kiro_crew.acp.session_handle_dispatch import QUEUE_POLL_SECS
from kiro_crew.acp.types import METHOD_SUBAGENT_LIST_UPDATE, STOP_REASON_TOOL_STALL, JsonRpcMessage
from kiro_crew.session_directive import CORE_MCP_SERVER

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")  # the fabric's own behaviour

_START = 1024.0
_POLL = QUEUE_POLL_SECS
_CHECK = 60.0
#: First consult: the first poll whose idle exceeds check_after_secs.
_FIRST = _CHECK + _POLL
_RUNTIME = 100
_CHILD = 200
_COMMAND = "python3 long_check.py"
#: The engine's answer to the turn's prompt (request 1) once it took the cancel.
_CANCELLED_ANSWER = JsonRpcMessage(id=1, result={"stopReason": "cancelled"})


class _Clock:
    def __init__(self) -> None:
        self.now = _START

    def __call__(self) -> float:
        return self.now

    @property
    def t(self) -> float:
        return self.now - _START


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(session_handle, "time", types.SimpleNamespace(monotonic=fake))
    monkeypatch.setattr(platform_compat, "awake_now", fake)
    return fake


class _LinkProc(FakeProc):
    """The fake tree, answering a blocked read's target as procfs does: the text it was
    given. A real link reads back in the host's own path format."""

    _read_link = staticmethod(liveness_proc.fd_target)

    def __init__(self, root) -> None:
        super().__init__(root)
        self.targets: dict[tuple[int, int], str] = {}

    def set_blocked_read(self, pid: int, fd: int, target: str) -> None:
        super().set_blocked_read(pid, fd, target)
        self.targets[pid, fd] = target

    def fd_target(self, proc_root: str, pid: int, fd: int) -> str:
        return self.targets.get((pid, fd)) or self._read_link(proc_root, pid, fd)


@pytest.fixture
def proc(tmp_path, monkeypatch: pytest.MonkeyPatch) -> FakeProc:
    fake = _LinkProc(tmp_path / "proc")
    for owner in (liveness, liveness_proc):
        monkeypatch.setattr(owner, "fd_target", fake.fd_target)
    fake.add_pid(_RUNTIME, cmdline="kiro-cli acp", children=[])
    return fake


def _add_child(proc: FakeProc, cmdline: str = f"bash -c {_COMMAND}", **kw) -> None:
    proc.add_pid(_CHILD, cmdline=cmdline, **kw)
    proc.add_pid(_RUNTIME, cmdline="kiro-cli acp", children=[_CHILD])


def _block_on_tty(proc: FakeProc) -> None:
    (proc.root / str(_CHILD) / "wchan").write_text("n_tty_read")
    proc.set_blocked_read(_CHILD, 3, "/dev/tty")


_Event = Callable[[], object]


class _Queue:
    """The session queue: a queued frame is read at once; an empty read moves
    the clock one poll, runs what is due at that instant, then hands over the
    frame scheduled for it or times out, which is the watchdog's wake."""

    def __init__(self, clock: _Clock, arrivals, events) -> None:
        self._clock = clock
        self._items: list[JsonRpcMessage | None] = []
        self._arrivals = dict(arrivals)
        self._events = events

    async def get(self) -> JsonRpcMessage | None:
        await asyncio.sleep(0)
        if self._items:
            return self._items.pop(0)
        self._clock.now += _POLL
        for due, event in self._events:
            if due(self._clock.t):
                event()
        if self._clock.t in self._arrivals:
            return self._arrivals.pop(self._clock.t)
        raise asyncio.TimeoutError

    def put_nowait(self, item: JsonRpcMessage | None) -> None:
        self._items.append(item)

    def qsize(self) -> int:
        return len(self._items)


def _roster(*, co_tenant: bool) -> JsonRpcMessage:
    return JsonRpcMessage(
        method=METHOD_SUBAGENT_LIST_UPDATE,
        params={"subagents": []},
        fanout_no_owner=co_tenant,
    )


def _shell_tool(clock: _Clock) -> ToolCallState:
    return ToolCallState(
        title=_COMMAND,
        command=_COMMAND,
        dispatch_ts=clock.now,
        dispatch_boot_ts=clock.now,
        is_shell=True,
    )


class _Turn:
    """One turn with a tool in flight, judged by the real oracle.

    ``during(n, turn)`` runs inside consult ``n`` (1-based), while the loop
    awaits it; ``events`` are ``(due(t), action)`` pairs run on each poll.
    """

    def __init__(
        self,
        clock: _Clock,
        proc: FakeProc,
        *,
        tool: ToolCallState | None = None,
        settings: WatchdogSettings | None = None,
        arrivals: dict[float, JsonRpcMessage | None] | None = None,
        events: list[tuple[Callable[[float], bool], _Event]] | None = None,
        during: Callable[[int, _Turn], None] | None = None,
        oracle: LivenessOracle | None = None,
        runtime_pid: int | None = _RUNTIME,
        answer: Callable[[], tuple[str, str]] | None = None,
    ) -> None:
        rt = MagicMock()
        rt._last_activity = clock.now
        rt.pid = _RUNTIME
        rt.is_alive = MagicMock(return_value=True)
        self.cancelled_at: float | None = None

        async def _note(method, *args, **kwargs):
            if method == "session/cancel" and self.cancelled_at is None:
                self.cancelled_at = clock.t
                # The engine ends the cancelled prompt, as kiro-cli does.
                self.queue.put_nowait(_CANCELLED_ANSWER)

        rt.send_notification = AsyncMock(side_effect=_note)
        self.queue = _Queue(clock, arrivals or {}, events or [])
        handle = AcpSessionHandle(
            "sA", asyncio.Queue(), rt, watchdog=settings or WatchdogSettings()
        )
        handle._queue = self.queue  # type: ignore[assignment]
        handle._turn_done.clear()
        handle._stale_eligible = False
        handle._tool_dispatched = True
        handle._inflight_tool = tool or _shell_tool(clock)
        handle._oracle = oracle or LivenessOracle(str(proc.root), now=clock, sample_min_secs=3.0)
        self.handle = handle
        #: (instant, verdict) of each consult.
        self.readings: list[tuple[float, str]] = []

        async def _consult(*, model_wait: bool) -> tuple[str, str]:
            started = clock.t
            if during is not None:
                during(len(self.readings) + 1, self)
            if answer is not None:
                verdict, evidence = answer()
            else:
                verdict, evidence = handle._oracle.check_tool(runtime_pid, handle._inflight_tool)
            self.readings.append((started, verdict))
            return verdict, evidence

        handle._consult_oracle_offloaded = _consult  # type: ignore[method-assign]

    @property
    def consults(self) -> list[float]:
        return [t for t, _ in self.readings]

    async def run(self, turn_secs: float) -> list:
        return [ev async for ev in self.handle._dispatch_events(1, turn_secs)]


def _every(start: float, step: float, stop: float) -> list[float]:
    out = []
    t = start
    while t <= stop:
        out.append(t)
        t += step
    return out


def _paced(stop: float, first: float = _FIRST) -> list[float]:
    """Two readings on consecutive wakes, then one per check_after_secs."""
    return [first, *_every(first + _POLL, _CHECK, stop)]


@pytest.mark.asyncio
async def test_a_tracked_shell_child_is_asked_once_per_check_after_secs(clock, proc):
    _add_child(proc)
    turn = _Turn(clock, proc)

    events = await turn.run(600.0)

    assert events[-1].stop_reason == "timeout"
    assert {v for _, v in turn.readings} == {VERDICT_WORKING}
    assert turn.consults == _paced(600.0)
    assert len(turn.consults) == 10


@pytest.mark.asyncio
async def test_a_paced_working_tool_vouches_for_its_turn_on_every_wake(clock, proc, monkeypatch):
    """Session health reads a verdict older than its limit as nobody asking: a turn
    whose next consult the pace put off is still one the watchdog holds off for."""
    for module in (session_handle_class, session_handle_watchdog, fabric_session_handle_dispatch):
        monkeypatch.setattr(module, "time", types.SimpleNamespace(monotonic=clock))
    _add_child(proc)
    seen: list[str] = []
    turn = _Turn(
        clock,
        proc,
        settings=WatchdogSettings(check_after_secs=120.0),
        events=[
            (lambda t: t > 120.0 + _POLL, lambda: seen.append(turn.handle.last_liveness_verdict))
        ],
    )

    await turn.run(600.0)

    assert len(turn.consults) == 5
    assert len(seen) > 90
    assert set(seen) == {VERDICT_WORKING}


@pytest.mark.asyncio
async def test_a_paced_unmatched_shell_child_does_not_vouch_for_its_turn(clock, proc):
    _add_child(proc, cmdline="some other program")
    turn = _Turn(clock, proc)

    await turn.run(200.0)

    assert VERDICT_WORKING not in {v for _, v in turn.readings}
    assert turn.handle.last_liveness_verdict == ""


@requires_symlinks
@pytest.mark.asyncio
async def test_a_child_blocked_on_input_from_its_start_reads_stuck_on_the_second_wake(clock, proc):
    """The second consult is on the next wake, so STUCK_INPUT lands when it
    does on every-wake consults: the match primes the sample, the next wake
    compares against it."""
    _add_child(proc)
    _block_on_tty(proc)
    turn = _Turn(clock, proc)

    events = await turn.run(600.0)

    assert events[-1].stop_reason == STOP_REASON_TOOL_STALL
    assert turn.consults == [_FIRST, _FIRST + _POLL]
    assert turn.cancelled_at == _FIRST + _POLL


@requires_symlinks
@pytest.mark.asyncio
async def test_a_child_that_moved_then_blocked_is_seen_within_55_s(clock, proc):
    """Worst case for the pace: the child moves just after a paced consult,
    then blocks on input. The next paced consult finds the reader, so the
    child is not steady; the wake after reads STUCK_INPUT: 195 s, where
    every-wake consults read it at 140 s."""
    _add_child(proc)
    paced = _FIRST + _POLL + _CHECK  # 130 s

    def move_then_block() -> None:
        proc.add_pid(_CHILD, cmdline=f"bash -c {_COMMAND}", cpu=7)
        _block_on_tty(proc)

    # Moves in the poll right after the paced consult: before the next wake.
    turn = _Turn(clock, proc, events=[(lambda t: t == paced + _POLL, move_then_block)])

    await turn.run(600.0)

    every_wake = paced + 2 * _POLL
    assert turn.cancelled_at == paced + _CHECK + _POLL
    assert turn.cancelled_at - every_wake <= _CHECK - _POLL


@pytest.mark.asyncio
@pytest.mark.parametrize("zombie", [False, True], ids=["gone", "zombie"])
async def test_a_tracked_child_that_exits_is_seen_on_the_next_wake(clock, proc, zombie):
    _add_child(proc)
    paced = _FIRST + _POLL + _CHECK

    def exit_child() -> None:
        proc.remove_pid(_CHILD)
        if zombie:
            _add_child(proc, state="Z")
            return
        proc.add_pid(_RUNTIME, cmdline="kiro-cli acp", children=[])

    turn = _Turn(clock, proc, events=[(lambda t: t == paced + 1.0 * _POLL, exit_child)])

    events = await turn.run(600.0)

    assert events[-1].stop_reason == STOP_REASON_TOOL_STALL
    # Gone seen on the wake it happened at, not at the next paced consult; the grace
    # then runs on every wake, so DEAD is read 20 s later, as with no pace.
    assert turn.cancelled_at == paced + _POLL + 20.0


@pytest.mark.asyncio
async def test_an_own_frame_after_the_pace_starts_a_new_run(clock, proc):
    """WORKING, then a frame of this session's, then silent again: the frame
    restarts the idle clock, and two readings are needed again."""
    _add_child(proc)
    turn = _Turn(clock, proc, arrivals={100.0: _roster(co_tenant=False)})

    await turn.run(400.0)

    assert turn.consults == [_FIRST, _FIRST + _POLL, *_paced(400.0, first=100.0 + _FIRST)]


@pytest.mark.asyncio
async def test_no_child_then_a_matched_child_paces_from_the_match(clock, proc):
    """No child yet reads UNKNOWN (shell_child_absent) on every wake; the
    child appearing is matched, and the pace starts from its second reading."""
    appear = 77.0
    turn = _Turn(clock, proc, events=[(lambda t: t == appear + 3.0, lambda: _add_child(proc))])

    await turn.run(220.0)

    assert turn.consults == [_FIRST, _FIRST + _POLL, _FIRST + 2 * _POLL, *_paced(220.0, 80.0)]
    assert [v for _, v in turn.readings[:3]] == [VERDICT_UNKNOWN] * 3


@pytest.mark.asyncio
async def test_a_slow_consult_paces_from_its_return(clock, proc):
    """A consult that takes 7 s: the loop awaits it inline, so no wake falls
    inside it, and the pace runs from when the second one returned."""
    _add_child(proc)

    def during(n: int, turn: _Turn) -> None:
        clock.now += 7.0

    turn = _Turn(clock, proc, during=during)

    await turn.run(220.0)

    second = _FIRST + 7.0 + _POLL
    assert turn.consults == [_FIRST, second, second + 7.0 + _CHECK, second + 2 * (7.0 + _CHECK)]


@pytest.mark.asyncio
async def test_a_co_tenant_frame_during_the_consult_keeps_todays_next_wake(clock, proc):
    """The frame voids that consult's verdict: it is no reading, so the run
    waits for the next one, one wake later."""
    _add_child(proc)

    def during(n: int, turn: _Turn) -> None:
        if n == 2:
            turn.queue.put_nowait(_roster(co_tenant=True))

    turn = _Turn(clock, proc, during=during)

    await turn.run(200.0)

    assert turn.consults == [_FIRST, *_paced(200.0, _FIRST + _POLL)]


@pytest.mark.asyncio
async def test_the_runtime_dying_inside_the_pace_ends_the_turn_at_once(clock, proc):
    _add_child(proc)
    turn = _Turn(clock, proc, arrivals={90.0: None})

    with pytest.raises(Exception, match="Runtime process died"):
        await turn.run(400.0)

    assert turn.consults == [_FIRST, _FIRST + _POLL]


@pytest.mark.asyncio
async def test_a_trusted_wait_inside_its_duration_is_paced(clock, proc):
    tool = ToolCallState(
        title="wait",
        command='{"seconds": 1800}',
        mcp_server_name=CORE_MCP_SERVER,
        tool_name="wait",
        dispatch_ts=clock.now,
    )
    turn = _Turn(clock, proc, tool=tool)

    await turn.run(300.0)

    assert turn.consults == _paced(300.0)


@pytest.mark.asyncio
async def test_a_moving_opaque_mcp_tool_keeps_the_per_wake_cadence(clock, proc):
    """``mcp subtree active`` is judged against the previous sample: a wider
    gap would read movement the 5 s sample does not, so it is not paced."""
    tool = ToolCallState(title="slow_mcp", command="", is_shell=False)
    cpu = iter(range(1, 10_000))

    def move() -> None:
        proc.add_pid(_RUNTIME, cmdline="kiro-cli acp", children=[], cpu=next(cpu))

    turn = _Turn(clock, proc, tool=tool, events=[(lambda t: True, move)])

    await turn.run(120.0)

    assert turn.consults == _every(_FIRST, _POLL, 120.0)


@pytest.mark.asyncio
async def test_a_shell_reading_on_the_darwin_backend_is_not_paced(clock, proc):
    """On macOS a tracked child's WORKING is judged on movement, so the same
    tracked child keeps the per-wake cadence there."""
    _add_child(proc)
    turn = _Turn(clock, proc)

    def during(n: int, t: _Turn) -> None:
        if n == 1:
            t.handle._oracle._darwin = object()  # type: ignore[assignment]

    real = turn.handle._consult_oracle_offloaded

    async def _consult(*, model_wait: bool) -> tuple[str, str]:
        during(len(turn.readings) + 1, turn)
        oracle = turn.handle._oracle
        darwin, oracle._darwin = oracle._darwin, None  # read the /proc tree
        try:
            return await real(model_wait=model_wait)
        finally:
            oracle._darwin = darwin

    turn.handle._consult_oracle_offloaded = _consult  # type: ignore[method-assign]

    await turn.run(120.0)

    assert turn.consults == _every(_FIRST, _POLL, 120.0)


@pytest.mark.asyncio
async def test_a_tree_wide_working_past_the_hard_cap_keeps_the_per_wake_cadence(clock, proc):
    """Not a steady reading, so the hard cap is judged on every wake as before."""
    settings = WatchdogSettings(tool_stall_suspect_secs=100.0, tool_stall_hard_cap_secs=100.0)
    tool = ToolCallState(title="slow_mcp", command="", is_shell=False)
    cpu = iter(range(1, 10_000))

    def move() -> None:
        proc.add_pid(_RUNTIME, cmdline="kiro-cli acp", children=[], cpu=next(cpu))

    turn = _Turn(clock, proc, tool=tool, settings=settings, events=[(lambda t: True, move)])

    events = await turn.run(400.0)

    assert events[-1].stop_reason == STOP_REASON_TOOL_STALL
    assert turn.cancelled_at == 105.0


# ── An unmatched shell command: a live child that matches no cached command ──


def _add_unmatched_child(proc: FakeProc) -> None:
    _add_child(proc, cmdline="node /srv/other-worker.js")


@pytest.mark.asyncio
async def test_an_unmatched_shell_child_is_asked_once_per_check_after_secs(clock, proc):
    _add_unmatched_child(proc)
    turn = _Turn(clock, proc)

    events = await turn.run(600.0)

    assert events[-1].stop_reason == "timeout"
    assert {v for _, v in turn.readings} == {VERDICT_UNKNOWN}
    assert turn.consults == _paced(600.0)


@pytest.mark.asyncio
async def test_an_unmatched_child_then_a_matched_one_starts_a_new_run(clock, proc):
    """The match is a different reading: the run starts over, so the second
    reading of the matched child is on the next wake."""
    _add_unmatched_child(proc)
    turn = _Turn(clock, proc, events=[(lambda t: t == 135.0, lambda: _add_child(proc))])

    await turn.run(320.0)

    assert turn.consults == [*_paced(130.0), *_paced(320.0, first=190.0)]


@pytest.mark.asyncio
async def test_an_unmatched_child_past_the_suspect_window_is_cancelled_at_the_paced_consult(
    clock, proc
):
    """The window is judged at each consult: 130 s against 105 s before."""
    settings = WatchdogSettings(tool_stall_suspect_secs=100.0, tool_stall_hard_cap_secs=100.0)
    _add_unmatched_child(proc)
    turn = _Turn(clock, proc, settings=settings)

    events = await turn.run(400.0)

    assert events[-1].stop_reason == STOP_REASON_TOOL_STALL
    assert turn.cancelled_at == _FIRST + _POLL + _CHECK
    assert turn.cancelled_at - 105.0 <= _CHECK - _POLL


@_needs_tick_rate
@pytest.mark.asyncio
async def test_an_unmatched_child_that_exits_inside_the_window_is_cancelled_as_before(clock, proc):
    """The child exits early: the absence is seen at the next paced consult,
    then judged on every wake, so the 600 s cancel lands where it did."""
    _add_unmatched_child(proc)

    def exit_child() -> None:
        proc.remove_pid(_CHILD)
        proc.add_pid(_RUNTIME, cmdline="kiro-cli acp", children=[_CHILD + 1])
        proc.add_pid(_CHILD + 1, cmdline="sleep 1", starttime=0)

    turn = _Turn(clock, proc, events=[(lambda t: t == 135.0, exit_child)])

    events = await turn.run(900.0)

    assert events[-1].stop_reason == STOP_REASON_TOOL_STALL
    assert turn.cancelled_at == 600.0 + _POLL


@_needs_tick_rate
@pytest.mark.asyncio
async def test_an_unmatched_child_that_exits_past_the_window_is_cancelled_55_s_later(clock, proc):
    """Worst case: it exits on the wake after a paced consult, already past
    the 600 s window. Every-wake consults cancel at that wake (615 s); the
    paced one cancels at the next paced consult (670 s)."""
    _add_unmatched_child(proc)

    def exit_child() -> None:
        proc.remove_pid(_CHILD)
        proc.add_pid(_RUNTIME, cmdline="kiro-cli acp", children=[_CHILD + 1])
        proc.add_pid(_CHILD + 1, cmdline="sleep 1", starttime=0)

    turn = _Turn(clock, proc, events=[(lambda t: t == 615.0, exit_child)])

    events = await turn.run(900.0)

    assert events[-1].stop_reason == STOP_REASON_TOOL_STALL
    assert turn.cancelled_at == 670.0
    assert turn.cancelled_at - 615.0 == _CHECK - _POLL


# ── A reader blocked on a tty or its stdin pipe: never paced ──


def _block_on_stdin_pipe(proc: FakeProc) -> None:
    (proc.root / str(_CHILD) / "wchan").write_text("pipe_read")
    proc.set_blocked_read(_CHILD, 0, "pipe:[777]")


@requires_symlinks
@pytest.mark.asyncio
@pytest.mark.parametrize("period", [10, 20, 30, 45, 55])
@pytest.mark.parametrize("block", [_block_on_tty, _block_on_stdin_pipe], ids=["tty", "stdin-pipe"])
async def test_a_reader_that_moves_now_and_then_reads_stuck_when_it_does_today(
    clock, proc, period, block
):
    """Blocked on input from its start, its IO moves once every *period* s,
    one move at 70 s (``while ! read -t P; do echo waiting; done``). Every-wake
    consults read STUCK_INPUT at 75 s, the first flat 5 s after a move; the
    reader keeps it off the pace, so the same 75 s."""
    _add_child(proc, io_bytes=500)
    block(proc)
    io = iter(range(501, 10_000))

    def move() -> None:
        proc.set_io(_CHILD, next(io))

    moves = (lambda t: t >= 70.0 and (t - 70.0) % period == 0, move)
    turn = _Turn(clock, proc, events=[moves])

    events = await turn.run(1800.0)

    assert events[-1].stop_reason == STOP_REASON_TOOL_STALL
    assert turn.cancelled_at == 75.0


@requires_symlinks
@pytest.mark.asyncio
async def test_a_paced_child_that_starts_reading_a_tty_is_seen_within_55_s(clock, proc):
    """No reader, so paced; it starts reading a tty right after a paced
    consult, without moving. The next paced consult finds the reader on a
    flat subtree: STUCK_INPUT at 190 s against 135 s, 55 s later."""
    _add_child(proc)
    paced = _FIRST + _POLL + _CHECK  # 130 s
    turn = _Turn(clock, proc, events=[(lambda t: t == paced + _POLL, lambda: _block_on_tty(proc))])

    await turn.run(600.0)

    assert turn.consults == [_FIRST, _FIRST + _POLL, paced, paced + _CHECK]
    assert turn.cancelled_at == paced + _CHECK
    assert turn.cancelled_at - (paced + _POLL) == _CHECK - _POLL


@requires_symlinks
@pytest.mark.asyncio
async def test_a_reader_with_a_live_pipe_writer_stays_paced(clock, proc):
    """``producer | consumer``: the consumer reads its stdin pipe, but a live
    writer in the subtree makes it a producer wait, as today: paced."""
    proc.add_pid(_CHILD + 1, cmdline="sleep 70")
    _add_child(proc, children=[_CHILD + 1])
    _block_on_stdin_pipe(proc)
    (proc.root / str(_CHILD + 1) / "fd" / "1").symlink_to("pipe:[777]")
    (proc.root / str(_CHILD + 1) / "fdinfo").mkdir()
    (proc.root / str(_CHILD + 1) / "fdinfo" / "1").write_text("pos:\t0\nflags:\t01\n")
    turn = _Turn(clock, proc)

    await turn.run(600.0)

    assert turn.consults == _paced(600.0)


@pytest.mark.asyncio
async def test_a_busy_child_with_no_reader_stays_paced(clock, proc):
    """The reader scan runs on a consult whose subtree moved, so a build that
    moves on every wake and reads no tty is still paced."""
    _add_child(proc, io_bytes=1)
    io = iter(range(2, 10_000))
    turn = _Turn(clock, proc, events=[(lambda t: True, lambda: proc.set_io(_CHILD, next(io)))])

    await turn.run(600.0)

    assert turn.consults == _paced(600.0)


@requires_symlinks
@pytest.mark.asyncio
async def test_a_wchan_with_trailing_whitespace_is_the_same_reader(clock, proc):
    """``/proc/<pid>/wchan`` is read stripped: ``n_tty_read`` followed by a
    newline is the same tty reader, so the child is not paced and reads
    STUCK_INPUT on the second wake, as one without the newline does."""
    _add_child(proc)
    _block_on_tty(proc)
    (proc.root / str(_CHILD) / "wchan").write_text("n_tty_read\n")
    turn = _Turn(clock, proc)

    events = await turn.run(600.0)

    assert events[-1].stop_reason == STOP_REASON_TOOL_STALL
    assert turn.cancelled_at == _FIRST + _POLL


@pytest.mark.asyncio
async def test_a_child_whose_wchan_cannot_be_read_is_not_paced(clock, proc):
    _add_child(proc)
    (proc.root / str(_CHILD) / "wchan").unlink()
    turn = _Turn(clock, proc)

    await turn.run(120.0)

    assert turn.consults == _every(_FIRST, _POLL, 120.0)


# ── Other UNKNOWN readings keep the per-wake cadence ──


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "evidence", ["no runtime pid", "no in-flight tool state", "oracle error", "no match"]
)
async def test_other_unknown_readings_are_asked_on_every_wake(clock, proc, evidence):
    turn = _Turn(clock, proc, answer=lambda: (VERDICT_UNKNOWN, evidence))

    await turn.run(120.0)

    assert turn.consults == _every(_FIRST, _POLL, 120.0)


@pytest.mark.asyncio
async def test_no_runtime_pid_from_the_oracle_is_asked_on_every_wake(clock, proc):
    turn = _Turn(clock, proc, runtime_pid=None)

    await turn.run(120.0)

    assert turn.consults == _every(_FIRST, _POLL, 120.0)


# ── The other "no matching shell child" sites are paced ──


@pytest.mark.asyncio
async def test_an_unobservable_linux_tree_is_paced(clock, proc):
    """liveness.py: no live descendant and no readable child list."""
    (proc.root / str(_RUNTIME) / "task" / str(_RUNTIME) / "children").unlink()
    turn = _Turn(clock, proc)

    await turn.run(300.0)

    assert {v for _, v in turn.readings} == {VERDICT_UNKNOWN}
    assert turn.consults == _paced(300.0)


def _darwin_oracle(clock: _Clock, tmp_path, backend: FakeBackend) -> LivenessOracle:
    return LivenessOracle(
        str(tmp_path / "nonexistent"),
        now=clock,
        sample_min_secs=3.0,
        darwin_backend=backend,
        wall_now=clock,
        steady_now_fn=clock,
    )


@pytest.mark.asyncio
async def test_an_unreadable_macos_tree_is_paced(clock, proc, tmp_path):
    oracle = _darwin_oracle(clock, tmp_path, FakeBackend(enumerable=False))
    turn = _Turn(clock, proc, oracle=oracle)

    await turn.run(300.0)

    assert {v for _, v in turn.readings} == {VERDICT_UNKNOWN}
    assert turn.consults == _paced(300.0)


@pytest.mark.asyncio
async def test_a_live_unmatched_macos_child_is_paced(clock, proc, tmp_path):
    backend = FakeBackend()
    backend.add(_CHILD, "node /srv/other-worker.js")
    turn = _Turn(clock, proc, oracle=_darwin_oracle(clock, tmp_path, backend))

    await turn.run(300.0)

    assert {v for _, v in turn.readings} == {VERDICT_UNKNOWN}
    assert turn.consults == _paced(300.0)


# ── Stated limit: a reader that appears during the pace, then a busy subtree ──
#
# These pin what the pace does, not what is wanted. Sampled once per
# check_after_secs, a flat stretch shorter than the rest of the gap is not
# seen: a tty reader that appears between two paced consults, with the
# subtree flat for less than that and then moving on every wake, never reads
# STUCK_INPUT, where every-wake consults read it in the flat stretch. A change
# that closes this limit turns these red; update the spec's lateness table
# with them.

_GRANDCHILD = _CHILD + 1


@requires_symlinks
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("appears", "flat", "cancelled_at"),
    [(135.0, 10.0, None), (170.0, 40.0, 190.0)],
    ids=["x135-f10-never", "x170-f40-at-190"],
)
async def test_stated_limit_a_reader_appearing_in_the_pace_then_a_busy_subtree(
    clock, proc, appears, flat, cancelled_at
):
    """``(sleep N; busy) & read x``: two reader-free readings start the pace,
    the child blocks on /dev/tty at *appears*, the subtree stays flat for
    *flat* s, then the grandchild moves IO on every poll. Every-wake consults
    read STUCK_INPUT at *appears*; the pace reads it only when the next paced
    consult (190 s) still finds the subtree flat since the one before."""
    proc.add_pid(_GRANDCHILD, cmdline="sleep 30", io_bytes=1)
    _add_child(proc, children=[_GRANDCHILD])
    io = iter(range(2, 10_000))
    turn = _Turn(
        clock,
        proc,
        events=[
            (lambda t: t == appears, lambda: _block_on_tty(proc)),
            (lambda t: t >= appears + flat, lambda: proc.set_io(_GRANDCHILD, next(io))),
        ],
    )

    events = await turn.run(1200.0)

    assert turn.consults[:3] == [_FIRST, _FIRST + _POLL, _FIRST + _POLL + _CHECK]
    assert turn.cancelled_at == cancelled_at
    if cancelled_at is None:
        assert events[-1].stop_reason == "timeout"
        assert STOP_REASON_TOOL_STALL not in {e.stop_reason for e in events}


# ── A shared reading of the runtime never costs a verdict (the shell scan window) ──

_LATE = 220


@requires_symlinks
@pytest.mark.asyncio
async def test_a_tty_reader_that_appears_after_a_first_unmatched_reading_is_cancelled_on_time(
    clock, proc
):
    """An unmatched call keeps the base's instants (65, 70, 130, ...), so a matching
    tty reader that appears at 70 s, its subtree moving from 100 s, still reads
    STUCK_INPUT at 75 s."""
    _add_unmatched_child(proc)
    io = iter(range(2, 10_000))

    def becomes_a_reader() -> None:
        proc.add_pid(_GRANDCHILD, cmdline="sleep 30", io_bytes=1)
        _add_child(proc, children=[_GRANDCHILD])
        _block_on_tty(proc)

    turn = _Turn(
        clock,
        proc,
        oracle=DispatchLoopOracle(str(proc.root), now=clock, sample_min_secs=3.0),
        events=[
            (lambda t: t == 70.0, becomes_a_reader),
            (lambda t: t >= 100.0, lambda: proc.set_io(_GRANDCHILD, next(io))),
        ],
    )
    await turn.run(600.0)

    assert turn.consults[:3] == [65.0, 70.0, 75.0]
    assert turn.cancelled_at == 75.0


@pytest.mark.asyncio
async def test_a_consult_that_may_act_never_takes_a_sibling_reading(clock, proc):
    """Past the suspect window an UNKNOWN is acted on, so that consult reads the tree
    itself: its command, started after a sibling session's reading, is matched."""
    settings = WatchdogSettings(tool_stall_suspect_secs=100.0, tool_stall_hard_cap_secs=100.0)
    _add_unmatched_child(proc)
    sibling_tool = _shell_tool(clock)
    sibling = DispatchLoopOracle(str(proc.root), now=clock, session_id=lambda: "sess-b")

    def sibling_reads_then_the_command_starts() -> None:
        sibling.check_tool(_RUNTIME, sibling_tool)
        proc.add_pid(_LATE, cmdline=f"bash -c {_COMMAND}")
        proc.add_pid(_RUNTIME, cmdline="kiro-cli acp", children=[_CHILD, _LATE])

    turn = _Turn(
        clock,
        proc,
        oracle=DispatchLoopOracle(str(proc.root), now=clock, sample_min_secs=3.0),
        settings=settings,
        events=[(lambda t: t == 125.0, sibling_reads_then_the_command_starts)],
    )
    await turn.run(300.0)

    assert (130.0, VERDICT_WORKING) in turn.readings
    assert turn.cancelled_at is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("read_at", "start", "cancelled_at"), [(125.0, 126.0, None), (115.0, 116.0, 215.0)]
)
async def test_the_blind_window_a_shared_reading_adds_is_at_most_its_age(
    clock, proc, read_at, start, cancelled_at
):
    """The stated limit. A call's own command that starts after the sibling's reading a
    check takes, and is gone (20 s on) before the call's next check, is never seen, so
    its immediate DEAD is lost: the base loses every start between two checks, and a
    shared reading widens that by its age. A reading older than the window is not
    taken, so a start 14 s before the check is matched and cancelled at 215 s as on the
    base; a window that reaches that reading's age is a regression."""
    _add_unmatched_child(proc)
    sibling_tool = _shell_tool(clock)
    sibling = DispatchLoopOracle(str(proc.root), now=clock, session_id=lambda: "sess-b")
    alive = {"started": False, "gone": False}

    def starts() -> None:
        if not alive["started"]:
            alive["started"] = True
            proc.add_pid(_LATE, cmdline=f"bash -c {_COMMAND}")
            proc.add_pid(_RUNTIME, cmdline="kiro-cli acp", children=[_CHILD, _LATE])

    def exits() -> None:
        if alive["started"] and not alive["gone"]:
            alive["gone"] = True
            proc.add_pid(_RUNTIME, cmdline="kiro-cli acp", children=[_CHILD])

    turn = _Turn(
        clock,
        proc,
        oracle=DispatchLoopOracle(str(proc.root), now=clock, sample_min_secs=3.0),
        events=[
            (lambda t: t == read_at, lambda: sibling.check_tool(_RUNTIME, sibling_tool)),
            (lambda t: t >= start, starts),
            (lambda t: t >= start + 20.0, exits),
        ],
    )
    await turn.run(600.0)

    assert turn.cancelled_at == cancelled_at


@pytest.mark.asyncio
async def test_the_pace_runs_on_the_awake_clock_not_the_monotonic_one(clock, proc, monkeypatch):
    """The pace deadline is compared with ``awake_now()``, so it is stamped on it.

    On Windows ``time.monotonic()`` counts a host sleep and ``awake_now()`` does not:
    a deadline stamped on the first would defer every later consult by the sleep.
    """
    slept = 10_000.0
    monkeypatch.setattr(
        session_handle, "time", types.SimpleNamespace(monotonic=lambda: clock.now + slept)
    )
    _add_child(proc)
    turn = _Turn(clock, proc)

    await turn.run(600.0)

    assert turn.consults == _paced(600.0)
