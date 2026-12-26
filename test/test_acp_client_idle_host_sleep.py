"""A host sleep is not silence to the per-chat ``AcpClient``'s idle windows.

On Windows ``time.monotonic()`` counts a host sleep and ``platform_compat.awake_now()``
does not. Each case here is one window of ``_prompt_loop`` with the agent silent: the
tool-stall window with a tool call open, the stale-turn cutoff after text streamed, and
the budget after a failed compaction. Run as it is, each acts at the first silent read
past its window. Run with a host sleep far longer than every window two reads in, each
still acts at the same awake instant, the sleep later on ``time.monotonic()``, and ends
the turn the same way: nothing is ended at wake. A sleep while the consumer holds the
turn at a frame is not budget either, nor is it consumer time the budget leaves out.

``time.monotonic()`` is a manual clock installed on the client modules; the awake clock
reads it minus the time slept. Each silent read advances both by the read's timeout and
the sleep advances ``time.monotonic()`` alone, so every instant below is computed.
"""

from __future__ import annotations

from dataclasses import dataclass
from unittest.mock import AsyncMock, MagicMock

import pytest

import kiro_crew.acp.client as acp_client
from kiro_crew import platform_compat
from kiro_crew.acp.client import AcpClient, AcpProcessDied
from kiro_crew.acp.liveness import VERDICT_DEAD
from kiro_crew.acp.types import METHOD_COMPACTION_STATUS, JsonRpcMessage
from kiro_crew.testing.clock import ManualClock

#: The host sleeps once, inside the second silent read: past every window below.
_SLEEP_IN_READ = 2
_SLEEP = 3600.0
#: The turn's own ceiling, on ``time.monotonic()``: past the sleep and every window.
_TURN = 4 * _SLEEP


def _first_read_past(window: float) -> float:
    """The awake second of the first silent read whose silence exceeds *window*."""
    return (window // acp_client._READ_TIMEOUT + 1) * acp_client._READ_TIMEOUT


class _Clocks:
    """The manual ``time.monotonic()`` and an awake clock that leaves out ``slept``.

    The host has slept once before the turn, so the two already differ: a stamp taken
    on the wrong one reads in the future and its window never acts.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.mono = ManualClock()
        self.mono.install(monkeypatch, acp_client)
        self.slept = _SLEEP
        monkeypatch.setattr(platform_compat, "awake_now", self.awake)

    def awake(self) -> float:
        return self.mono.monotonic() - self.slept

    def sleep(self) -> None:
        self.mono.advance(_SLEEP)
        self.slept += _SLEEP


@dataclass(frozen=True)
class _Case:
    """One window: how the turn is set up and the awake second it acts at."""

    name: str
    window: float
    tool_open: bool = False
    text_streamed: bool = False
    failed_compaction: bool = False


_CASES = [
    _Case("tool-stall window", acp_client._TOOL_STALL_TIMEOUT, tool_open=True),
    _Case("stale-turn cutoff", acp_client._STALE_TURN_TIMEOUT, text_streamed=True),
    _Case(
        "failed-compaction budget",
        acp_client._COMPACTION_FAILED_TURN_BUDGET,
        failed_compaction=True,
    ),
]


async def _run(
    clocks: _Clocks, case: _Case, tmp_path, *, sleep: bool, sleep_in_park: bool = False
) -> tuple[str, float, float]:
    """How the turn ended, and the awake and monotonic seconds into it at which it did."""
    client = AcpClient(work_dir=tmp_path)
    client._turn_done.clear()
    client._is_process_alive = lambda: True
    client._kill_process = AsyncMock()
    client._tool_dispatched = case.tool_open
    client._stale_eligible = case.text_streamed
    client._consult_liveness_model_wait = AsyncMock(return_value=(VERDICT_DEAD, "no activity"))
    frames = []
    if case.failed_compaction:
        frames.append(
            JsonRpcMessage(method=METHOD_COMPACTION_STATUS, params={"status": {"type": "failed"}})
        )
    silent_reads = 0

    async def read(timeout: float = 0.0):
        nonlocal silent_reads
        if frames:
            return frames.pop(0)
        silent_reads += 1
        clocks.mono.advance(timeout)
        if sleep and silent_reads == _SLEEP_IN_READ:
            clocks.sleep()
        return None

    client._read_message = read
    awake0, mono0 = clocks.awake(), clocks.mono.monotonic()
    loop = client._prompt_loop(req_id=1, timeout=_TURN)  # flake-ok: virtual-clock turn ceiling
    try:
        async for action, msg in loop:
            if action == "compaction":
                # What _dispatch_events does with the frame: the arming site.
                client._handle_compaction_status(msg)
                if sleep_in_park:
                    # The host sleeps while the consumer holds the turn here.
                    clocks.sleep()
    except AcpProcessDied as exc:
        assert "tool stalled" in str(exc)
        client._kill_process.assert_awaited_once()
        ended = "tool stalled"
    else:
        if client._compaction_failed_turn:
            ended = "compaction failed"
        elif client._stale_idle_secs is not None:
            assert client._stale_idle_secs == clocks.awake() - awake0
            ended = "stale"
        else:
            ended = "deadline"
    assert client._turn_done.is_set()
    return ended, clocks.awake() - awake0, clocks.mono.monotonic() - mono0


_ENDED = {
    "tool-stall window": "tool stalled",
    "stale-turn cutoff": "stale",
    "failed-compaction budget": "compaction failed",
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", _CASES, ids=[case.name for case in _CASES])
async def test_a_window_acts_at_its_bound_on_an_awake_host(case, tmp_path, monkeypatch):
    clocks = _Clocks(monkeypatch)
    acts_at = _first_read_past(case.window)

    ended, awake, mono = await _run(clocks, case, tmp_path, sleep=False)

    assert (ended, awake, mono) == (_ENDED[case.name], acts_at, acts_at)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", _CASES, ids=[case.name for case in _CASES])
async def test_a_host_sleep_mid_turn_does_not_end_it_at_wake(case, tmp_path, monkeypatch):
    clocks = _Clocks(monkeypatch)
    acts_at = _first_read_past(case.window)

    ended, awake, mono = await _run(clocks, case, tmp_path, sleep=True)

    # The same end at the same awake instant; the sleep shows only on time.monotonic().
    assert (ended, awake, mono) == (_ENDED[case.name], acts_at, acts_at + _SLEEP)


@pytest.mark.asyncio
async def test_a_host_sleep_while_the_consumer_holds_the_turn_is_not_budget(tmp_path, monkeypatch):
    clocks = _Clocks(monkeypatch)
    case = next(case for case in _CASES if case.failed_compaction)
    acts_at = _first_read_past(case.window)

    ended, awake, mono = await _run(clocks, case, tmp_path, sleep=False, sleep_in_park=True)

    assert (ended, awake, mono) == ("compaction failed", acts_at, acts_at + _SLEEP)


def test_a_host_sleep_is_not_inactivity_to_is_responsive(tmp_path, monkeypatch):
    clocks = _Clocks(monkeypatch)
    client = AcpClient(work_dir=tmp_path)
    client._process = MagicMock(returncode=None)
    client.touch_activity()
    clocks.mono.advance(10.0)

    clocks.sleep()
    assert client.is_responsive(stale_threshold=600.0) is True

    clocks.mono.advance(600.0)
    assert client.is_responsive(stale_threshold=600.0) is False
