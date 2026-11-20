"""The dashboard's Kiro Workflows triggers: the revision push over ``/api/ws``."""

from __future__ import annotations

import pytest

from kiro_crew.dashboard import kas_workflow_triggers as triggers
from kiro_crew.kas_workflows import router as router_mod


class _Owners:
    """A state whose owner fan-out records every frame."""

    def __init__(self) -> None:
        self.frames: list[tuple[str, dict]] = []

    def broadcast_ws_owners(self, msg_type: str, data: dict) -> None:
        self.frames.append((msg_type, dict(data)))


class _Timers:
    """A scheduler that records each armed window; the test fires them by hand."""

    def __init__(self) -> None:
        self.armed: list[tuple[float, object]] = []

    def __call__(self, delay: float, callback) -> None:
        self.armed.append((delay, callback))

    def fire(self) -> None:
        _delay, callback = self.armed.pop(0)
        callback()


def _revisions(state: _Owners) -> list[int]:
    assert all(t == triggers.KAS_REVISION_FRAME for t, _ in state.frames)
    return [d["revision"] for _t, d in state.frames]


def test_a_burst_sends_one_leading_and_one_trailing_frame_with_the_latest_value():
    state, timers = _Owners(), _Timers()
    publish = triggers.revision_publisher(state, window_secs=0.25, schedule=timers)

    publish(1)
    publish(2)
    publish(3)
    assert _revisions(state) == [1]
    assert [d for d, _cb in timers.armed] == [0.25]

    timers.fire()
    assert _revisions(state) == [1, 3]
    # The trailing frame re-arms; a quiet window then disarms.
    timers.fire()
    assert _revisions(state) == [1, 3]
    assert timers.armed == []


def test_a_move_after_a_quiet_window_is_sent_at_once():
    state, timers = _Owners(), _Timers()
    publish = triggers.revision_publisher(state, schedule=timers)

    publish(1)
    timers.fire()
    publish(2)
    assert _revisions(state) == [1, 2]


def test_with_no_running_loop_the_frame_is_sent_inline():
    state = _Owners()
    publish = triggers.revision_publisher(state)

    publish(4)
    publish(5)
    assert _revisions(state) == [4, 5]


@pytest.mark.asyncio
async def test_on_a_running_loop_the_window_is_armed_on_that_loop():
    state = _Owners()
    publish = triggers.revision_publisher(state, window_secs=3600)

    publish(1)
    publish(2)
    assert _revisions(state) == [1]


def test_a_failing_fan_out_is_swallowed():
    class _Broken:
        def broadcast_ws_owners(self, _t, _d):
            raise RuntimeError("socket gone")

    publish = triggers.revision_publisher(_Broken())
    publish(1)


def test_install_adds_the_push_to_the_dashboard_hooks_and_uninstall_removes_them(
    monkeypatch,
):
    monkeypatch.setattr(router_mod, "_ROUTER", None)
    monkeypatch.setattr(router_mod, "_HOOKS", None)
    state = _Owners()

    triggers.install_kas_workflow_triggers(state)
    hooks = router_mod._HOOKS
    assert hooks is not None
    assert hooks.notify is not None and hooks.append_marker is not None
    assert hooks.changed is not None
    hooks.changed(9)
    assert _revisions(state) == [9]

    triggers.uninstall_kas_workflow_triggers()
    assert router_mod._HOOKS is None
