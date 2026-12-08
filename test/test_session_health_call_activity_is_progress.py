"""A call that keeps showing it is alive is not a stall in session health.

The in-band watchdog judges a tool call by its own activity: every frame that
names the call restarts the call's clock (``ToolCallState.last_activity_ts``),
and a blocking Kiro Crew tool (``spawn_sub_agents``, ``wait``) pings
``/api/session-keepalive``, which stamps ``AcpSessionHandle._keepalive_ts``.
Session health's progress marker carries the latest of those two clocks and the
call's dispatch instant, so a shell command that streams output for fifteen
minutes, or a ``spawn_sub_agents`` call whose members wait in the queue while it
pings every 30 s, stays ``running``; a call that shows nothing is still
``stalled`` at ten minutes.

Real ``AcpSessionHandle`` fed real ``session/update`` frames, the real
``AcpSessionProvider.touch_activity`` the keepalive route calls, the real
snapshot and monitor. The handle's clock is a ``ManualClock`` installed on the
``session_handle`` facade; the monitor reads the same clock through the injected
``mono_now``.
"""

from __future__ import annotations

import asyncio
import types
from unittest.mock import MagicMock

import pytest

from kiro_crew.acp import session_handle
from kiro_crew.acp.session_handle import AcpSessionHandle
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import JsonRpcMessage
from kiro_crew.dashboard import session_health as sh
from kiro_crew.testing.clock import ManualClock

SLOT = "chat-1-1"
_START = 1024.0
_STEP = 15  # seconds between health samples


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    fake = ManualClock(monotonic_start=_START)
    fake.install(monkeypatch, session_handle)
    return fake


def _update(update: dict) -> JsonRpcMessage:
    return JsonRpcMessage(method="session/update", params={"sessionId": "sA", "update": update})


def _handle() -> AcpSessionHandle:
    rt = MagicMock()
    rt._last_activity = 0.0
    rt.pid = None
    handle = AcpSessionHandle("sA", asyncio.Queue(), rt)
    handle._turn_done.clear()  # a prompt is in flight
    return handle


def _slot(handle: AcpSessionHandle) -> types.SimpleNamespace:
    return types.SimpleNamespace(key=SLOT, turn_running=True, messages=[], _acp_client=handle)


def _sample(mon: sh.SessionHealthMonitor, slot, clock: ManualClock) -> dict:
    snap = sh.snapshot_slot(slot, mono_now=clock.monotonic())
    return mon.compute(
        sh.HealthSnapshot(slots=[snap], wall_now=clock.time(), mono_now=clock.monotonic())
    )


def _run(
    clock: ManualClock, handle: AcpSessionHandle, *, every_30s, secs: int = 900
) -> list[tuple[float, str]]:
    """Sample health every *_STEP* s for *secs*; *every_30s* runs on every second sample."""
    mon = sh.SessionHealthMonitor(include_log_scan=False)
    slot = _slot(handle)
    seen = []
    for step in range(secs // _STEP + 1):
        if step and step % 2 == 0 and every_30s is not None:
            every_30s()
        out = _sample(mon, slot, clock)
        seen.append((clock.monotonic() - _START, out["slots"][SLOT]["classification"]))
        clock.advance(_STEP)
    return seen


def _shell_call(handle: AcpSessionHandle) -> None:
    handle._handle_update_frame(
        _update(
            {
                "sessionUpdate": "tool_call",
                "toolCallId": "t1",
                "title": "Running: make test",
                "kind": "execute",
                "status": "pending",
                "rawInput": {"command": "make test"},
            }
        )
    )


def test_a_build_that_streams_output_for_15_minutes_is_running(clock: ManualClock):
    handle = _handle()
    _shell_call(handle)
    lines = iter(range(10_000))

    def output() -> None:
        handle._handle_update_frame(
            _update(
                {
                    "sessionUpdate": "tool_call_update",
                    "toolCallId": "t1",
                    "status": "in_progress",
                    "content": [
                        {
                            "type": "content",
                            "content": {"type": "text", "text": f"ok {next(lines)}"},
                        }
                    ],
                }
            )
        )

    seen = _run(clock, handle, every_30s=output)
    stalled_at = [t for t, c in seen if c == sh.HEALTH_STALLED]
    assert stalled_at == [], f"stalled from {stalled_at[0]:.0f}s while the call streamed output"
    assert {c for _t, c in seen} == {sh.HEALTH_RUNNING}


def test_a_wave_whose_members_wait_in_the_queue_is_running(clock: ManualClock):
    """spawn_sub_agents blocks while its members queue for capacity: no child runs
    yet, so it is not waiting_children, and the call pings the keepalive route."""
    handle = _handle()
    handle._handle_update_frame(
        _update(
            {
                "sessionUpdate": "tool_call",
                "toolCallId": "t2",
                "title": "spawn_sub_agents",
                "kind": "other",
                "status": "pending",
                "rawInput": {"agents": [{"task": "a"}, {"task": "b"}]},
                "_meta": {
                    "kiro": {
                        "toolName": "spawn_sub_agents",
                        "mcpServerName": "kirocrew-core",
                    }
                },
            }
        )
    )
    provider = AcpSessionProvider(handle, handle._runtime)
    seen = _run(clock, handle, every_30s=provider.touch_activity)
    stalled_at = [t for t, c in seen if c == sh.HEALTH_STALLED]
    assert stalled_at == [], f"stalled from {stalled_at[0]:.0f}s while the call pinged every 30s"


def test_a_call_that_shows_nothing_is_still_a_stall_at_600s(clock: ManualClock):
    handle = _handle()
    _shell_call(handle)
    stall = int(sh.STALL_AFTER_SECS)
    seen = _run(clock, handle, every_30s=None, secs=stall + _STEP)
    before = [c for t, c in seen if t < stall]
    after = [c for t, c in seen if t >= stall]
    assert before and after
    assert before == [sh.HEALTH_RUNNING] * len(before)
    assert after == [sh.HEALTH_STALLED] * len(after)
