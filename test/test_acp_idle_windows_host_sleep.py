"""A host sleep is not silence to a shared-runtime turn's idle windows.

On Windows ``time.monotonic()`` counts a host sleep and ``platform_compat.awake_now()``
does not. Each case here is one window of ``_dispatch_events`` with nothing arriving:
the tool-stall window with a lost call in flight, the model-wait window of a prompt
nothing answers, the post-failure budget after a failed compaction, and an observed
turn's wait for the engine to start. Run as it is, each acts at the first poll its
bound allows. Run with a host sleep far longer than the window a few polls in, each
still acts at the same awake instant, the sleep later on ``time.monotonic()``, and
ends the turn the same way: nothing is ended at wake.

The handle's clock is a fake: each empty queue poll advances both readings by one
exact tick, and the sleep advances ``time.monotonic()`` alone, so every instant below
is computed, not measured.
"""

from __future__ import annotations

import asyncio
import types
from dataclasses import dataclass
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import platform_compat
from kiro_crew.acp import session_handle
from kiro_crew.acp.liveness import VERDICT_UNKNOWN, ToolCallState
from kiro_crew.acp.session_handle import AcpSessionHandle, WatchdogSettings
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    METHOD_COMPACTION_STATUS,
    STOP_REASON_COMPACTION_FAILED,
    STOP_REASON_END_TURN,
    STOP_REASON_STALE_RECOVER,
    STOP_REASON_TOOL_STALL,
    JsonRpcMessage,
)

# Binary fractions, so the clock's sums are exact.
_TICK = 1 / 64
_WINDOW = 16 * _TICK
_START = 1024.0
#: The host sleeps once, inside poll 4: far past every window and the hard cap.
_SLEEP_AFTER_POLLS = 4
_SLEEP = 64 * _WINDOW
#: The turn's own ceiling, on ``time.monotonic()``: past the sleep and every window.
_TURN = 4 * _SLEEP
_REQ_ID = 1
#: The oracle's reading: nothing it can see either way, so the window decides.
_READING = (VERDICT_UNKNOWN, "no runtime pid")
#: The engine's answer to the turn's prompt once it took the cancel.
_CANCELLED_ANSWER = JsonRpcMessage(id=_REQ_ID, result={"stopReason": "cancelled"})


class _Clock:
    """``time.monotonic()`` is ``now``; the awake clock leaves out ``slept``.

    The host has slept once before the turn, so the two clocks already differ: a
    stamp taken on the wrong one reads in the future and its window never acts.
    """

    def __init__(self) -> None:
        self.now = _START + _SLEEP
        self.slept = _SLEEP

    def __call__(self) -> float:
        return self.now

    def awake(self) -> float:
        return self.now - self.slept


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(session_handle, "time", types.SimpleNamespace(monotonic=fake))
    monkeypatch.setattr(platform_compat, "awake_now", fake.awake)
    monkeypatch.setattr(session_handle, "_COMPACTION_FAILED_TURN_BUDGET", _WINDOW)
    return fake


class _PollQueue:
    """The session queue: a queued frame is read at once, and an empty poll is one
    tick that times out. With ``sleep`` set, poll 4 also carries the host sleep."""

    def __init__(self, clock: _Clock, *, sleep: bool) -> None:
        self._clock = clock
        self._sleep = sleep
        self._items: list[JsonRpcMessage] = []
        self._polls = 0

    async def get(self) -> JsonRpcMessage:
        await asyncio.sleep(0)
        if self._items:
            return self._items.pop(0)
        self._polls += 1
        self._clock.now += _TICK
        if self._sleep and self._polls == _SLEEP_AFTER_POLLS:
            self._clock.now += _SLEEP
            self._clock.slept += _SLEEP
        raise asyncio.TimeoutError

    def put_nowait(self, item: JsonRpcMessage) -> None:
        self._items.append(item)

    def qsize(self) -> int:
        return len(self._items)

    def empty(self) -> bool:
        return not self._items


@dataclass(frozen=True)
class _Case:
    """One window: how the turn is set up, when it acts and how the turn ends."""

    name: str
    tool_in_flight: bool = False
    model_wait: bool = False
    failed_compaction: bool = False
    observed: bool = False
    #: Awake seconds into the turn at which the window acts.
    acts_at: float = _WINDOW + _TICK
    stop_reason: str = ""


_CASES = [
    _Case("tool-stall window", tool_in_flight=True, stop_reason=STOP_REASON_TOOL_STALL),
    _Case("model-wait window", model_wait=True, stop_reason=STOP_REASON_STALE_RECOVER),
    _Case(
        "failed-compaction budget",
        failed_compaction=True,
        stop_reason=STOP_REASON_COMPACTION_FAILED,
    ),
    # Ends at the poll that reaches the window, not past it (``>=``).
    _Case(
        "observed turn's start wait",
        observed=True,
        acts_at=_WINDOW,
        stop_reason=STOP_REASON_END_TURN,
    ),
]


async def _run(clock: _Clock, case: _Case, *, sleep: bool) -> tuple[str, float, float]:
    """The turn's stop reason, and the awake and monotonic seconds at which it ended."""
    rt = MagicMock()
    rt._last_activity = clock.now
    rt.pid = None
    rt.acp_backend = ""
    rt.is_alive = MagicMock(return_value=True)
    queue = _PollQueue(clock, sleep=sleep)

    async def _note(method, *args, **kwargs):
        if method == "session/cancel":
            queue.put_nowait(_CANCELLED_ANSWER)

    rt.send_notification = AsyncMock(side_effect=_note)
    handle = AcpSessionHandle(
        "sA",
        asyncio.Queue(),
        rt,
        watchdog=WatchdogSettings(
            check_after_secs=_TICK / 2,
            stale_window_secs=_WINDOW,
            tool_stall_suspect_secs=_WINDOW,
            tool_stall_hard_cap_secs=_WINDOW,
        ),
    )
    handle._queue = queue  # type: ignore[assignment]
    handle._turn_done.clear()
    handle._stale_eligible = case.model_wait
    if case.tool_in_flight:
        handle._tool_dispatched = True
        handle._inflight_tool = ToolCallState(
            title="make build", command="make build", is_shell=True
        )
    if case.failed_compaction:
        queue.put_nowait(
            JsonRpcMessage(method=METHOD_COMPACTION_STATUS, params={"status": {"type": "failed"}})
        )

    async def _consult(*, model_wait: bool) -> tuple[str, str]:
        return _READING

    handle._consult_oracle_offloaded = _consult  # type: ignore[method-assign]
    start_awake, start_mono = clock.awake(), clock.now
    observe_idle = _WINDOW if case.observed else None
    async for event in handle._dispatch_events(_REQ_ID, _TURN, observe_idle=observe_idle):
        if event.kind == EVENT_COMPLETE:
            return event.stop_reason, clock.awake() - start_awake, clock.now - start_mono
    raise AssertionError(f"the {case.name} turn ended with no terminal event")


@pytest.mark.asyncio
@pytest.mark.parametrize("case", _CASES, ids=[c.name for c in _CASES])
async def test_an_awake_silence_ends_the_turn_at_its_window(clock, case):
    """No sleep: the window acts at the first poll its bound allows."""
    stop_reason, awake_at, mono_at = await _run(clock, case, sleep=False)

    assert stop_reason == case.stop_reason
    assert awake_at == case.acts_at
    assert mono_at == case.acts_at


@pytest.mark.asyncio
@pytest.mark.parametrize("case", _CASES, ids=[c.name for c in _CASES])
async def test_a_host_sleep_past_the_window_ends_nothing_at_wake(clock, case):
    """A sleep of 64 windows a few polls in: the window acts at the same awake
    instant as without it, the sleep later on ``time.monotonic()``, the same way."""
    stop_reason, awake_at, mono_at = await _run(clock, case, sleep=True)

    assert stop_reason == case.stop_reason
    assert awake_at == case.acts_at, (
        f"the {case.name} acted {awake_at}s of awake time in, at the first poll "
        "after the host woke, not at its window"
    )
    assert mono_at == case.acts_at + _SLEEP
