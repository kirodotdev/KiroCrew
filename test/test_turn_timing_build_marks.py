"""The prompt build's hooks and rails spans are split into named pieces.

Under 1000 starting workers the two spans grew 4 -> 31 ms and 9 -> 40 ms, and two
stack samples per message could not say on what. Each piece is its own
``msg.<span>.<piece>`` step, so the pieces of a span add up to the span. The clock
is injected: it moves only where a test step moves it.
"""

from __future__ import annotations

import asyncio
import types
from pathlib import Path

import pytest

from kiro_crew import turn_timing
from kiro_crew.context import ContextBuilder
from kiro_crew.memory import MemoryStore

# The build segments are the runtime fabric's timing points: they record only with it on.
pytestmark = pytest.mark.usefixtures("ample_host_resources", "runtime_fabric_on")

HOOKS = ["msg.hooks.steering", "msg.hooks.provider", "msg.hooks.spec", "msg.hooks.run"]
RAILS = [
    "msg.rails.lines",
    "msg.rails.probe",
    "msg.rails.parts",
    "msg.rails.mcp",
    "msg.rails.aws",
    "msg.rails.worker_mcp",
]


class _Clock:
    """A monotonic clock that moves only when :meth:`advance` is called."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def advance(self, ms: float) -> None:
        self.now += ms / 1000.0


def _costing(clock: _Clock, ms: float, func):
    def wrapped(*args, **kwargs):
        clock.advance(ms)
        return func(*args, **kwargs)

    return wrapped


@pytest.mark.asyncio
async def test_the_hooks_and_rails_pieces_nest_in_their_spans_and_sum_to_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kiro_crew.resource_status as resource_status
    import kiro_crew.steering_off as steering_off
    from kiro_crew.context_assembly import inclusion

    clock = _Clock()
    monkeypatch.setattr(turn_timing, "ENABLED", True)
    monkeypatch.setattr(turn_timing, "time", types.SimpleNamespace(monotonic=clock.monotonic))
    monkeypatch.setattr(
        steering_off, "steering_off_for", _costing(clock, 3, steering_off.steering_off_for)
    )
    monkeypatch.setattr(
        inclusion,
        "_agent_includes_cross_session_context",
        _costing(clock, 7, inclusion._agent_includes_cross_session_context),
    )
    monkeypatch.setattr(resource_status, "probe", _costing(clock, 11, resource_status.probe))
    builder = ContextBuilder(memory=MemoryStore(workspace=tmp_path / "ws"))
    monkeypatch.setattr(builder.hooks, "on_message", _costing(clock, 5, builder.hooks.on_message))

    turn_timing.ensure("chat-marks", "sse")
    rec = turn_timing._current.get()
    await asyncio.to_thread(
        turn_timing.pool_call(builder.build_message), "hello", False, "dashboard:chat-marks"
    )

    steps = rec["steps"]
    names = list(steps)
    assert "msg.hooks" not in steps and "msg.rails" not in steps
    for span, pieces, before, after in (
        ("hooks", HOOKS, "msg.owner", "msg.new_session"),
        ("rails", RAILS, "msg.history", "msg.skills"),
    ):
        at = [names.index(p) for p in pieces]
        assert at == sorted(at), span
        assert names.index(before) < at[0] and at[-1] < names.index(after), span
    assert {p: steps[p] for p in HOOKS} == {
        "msg.hooks.steering": 3.0,
        "msg.hooks.provider": 0.0,
        "msg.hooks.spec": 7.0,
        "msg.hooks.run": 5.0,
    }
    assert steps["msg.rails.probe"] == 11.0
    assert sum(steps[p] for p in RAILS) == 11.0
    # Every injected cost lands in a piece, so the span (the pieces' sum) is whole.
    assert sum(steps[p] for p in HOOKS + RAILS) == 26.0
    assert steps["embed.running"] == sum(v for k, v in steps.items() if k.startswith("msg."))
