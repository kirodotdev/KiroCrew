"""The ``wait`` tool's ``until_pid``: the sleep ends when the watched process exits.

Driven with a fake monotonic clock that only the loop's own sleeps advance, and
a fake process table in place of ``platform_compat``'s liveness probes.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest

from kiro_crew import mcp_core
from kiro_crew.mcp_shared import DeferredTool, drive_deferred
from kiro_crew.mcp_tools import control
from kiro_crew.validation import ValidationError


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, secs: float) -> None:
        self.slept.append(secs)
        self.now += secs


class _Sel:
    def log_tool_invocation(self, **_kw: Any) -> None:
        pass

    def __getattr__(self, _name: str):
        return lambda *a, **k: None


class _Process:
    """One pid that runs until ``exits_at``, then is gone or a zombie."""

    def __init__(self, clock: _FakeClock, *, exits_at: float, zombie: bool = False) -> None:
        self.clock = clock
        self.exits_at = exits_at
        self.zombie = zombie
        self.checks: list[float] = []

    def pid_exists(self, pid: int) -> bool:
        self.checks.append(self.clock.now)
        return self.clock.now < self.exits_at or self.zombie

    def pid_is_zombie(self, pid: int) -> bool | None:
        return self.zombie and self.clock.now >= self.exits_at


def _run(
    args: dict[str, Any], *, exits_at: float, zombie: bool = False, identified: bool = False
) -> tuple[str, _FakeClock, _Process, list[dict]]:
    clock = _FakeClock()
    proc = _Process(clock, exits_at=exits_at, zombie=zombie)
    posts: list[dict] = []

    def post(path, body=None, **_kw):
        posts.append(body or {})
        return {}

    strict = "dashboard:chat-1-9" if identified else ""
    with (
        patch.object(mcp_core, "time", clock),
        patch.object(mcp_core, "_resolve_session_key_strict", return_value=strict),
        patch.object(mcp_core, "_resolve_session_key", return_value="dashboard:c"),
        patch.object(mcp_core, "sel", lambda: _Sel()),
        patch("kiro_crew.mcp_shared.sel", lambda: _Sel()),
        patch.object(mcp_core, "_post", post),
        patch.object(control.platform_compat, "pid_exists", proc.pid_exists),
        patch.object(control.platform_compat, "pid_is_zombie", proc.pid_is_zombie),
    ):
        out = mcp_core._call_tool_deferrable("wait", dict(args))
        if isinstance(out, DeferredTool):
            out = drive_deferred(out, clock=clock)
    return out, clock, proc, posts


def test_a_process_that_exits_mid_wait_ends_it_on_the_next_five_second_check():
    out, clock, _proc, posts = _run(
        {"seconds": 900, "reason": "build", "until_pid": 4242}, exits_at=181.0
    )
    assert out == "Process 4242 exited after 185.0s of the requested 900s. Resuming: build"
    # An unidentified sleep keeps its 60s keepalive: four POSTs, not 37.
    assert len(posts) == 4
    assert set(clock.slept) == {5.0}


def test_a_process_already_gone_ends_the_wait_on_the_first_step():
    out, clock, proc, posts = _run(
        {"seconds": 600, "reason": "tests", "until_pid": 4242}, exits_at=0.0
    )
    assert out == "Process 4242 exited after 0.0s of the requested 600s. Resuming: tests"
    assert clock.slept == []
    assert proc.checks == [0.0]
    assert posts == []


def test_a_zombie_counts_as_exited():
    out, _clock, _proc, _posts = _run(
        {"seconds": 600, "reason": "tests", "until_pid": 4242}, exits_at=12.0, zombie=True
    )
    assert out == "Process 4242 exited after 15.0s of the requested 600s. Resuming: tests"


def test_a_process_still_running_at_the_deadline_says_so():
    out, _clock, proc, _posts = _run(
        {"seconds": 60, "reason": "deploy", "until_pid": 4242}, exits_at=1e9, identified=True
    )
    assert out == (
        "Waited 60.0s of the requested 60s; process 4242 is still running. Resuming: deploy"
    )
    # Checked once more at the deadline, so an exit in the last seconds is not missed.
    assert proc.checks[-1] == 60.0


def test_without_until_pid_no_process_is_checked():
    out, clock, proc, _posts = _run({"seconds": 120, "reason": "ci"}, exits_at=0.0)
    assert out == "Waited 120.0s of the requested 120s. Resuming: ci"
    assert proc.checks == []
    assert clock.slept == [60.0, 60.0]


@pytest.mark.parametrize("pid", [0, 1])
def test_a_stand_in_pid_of_0_or_1_waits_the_plain_duration(pid):
    out, clock, proc, _posts = _run(
        {"seconds": 120, "reason": "ci", "until_pid": pid}, exits_at=0.0
    )
    assert out == "Waited 120.0s of the requested 120s. Resuming: ci"
    assert proc.checks == []
    assert clock.slept == [60.0, 60.0]


@pytest.mark.parametrize("pid", [-1, True, 2**31])
def test_a_pid_that_names_a_process_group_or_no_possible_process_is_refused(pid):
    with pytest.raises(ValidationError):
        control.validate_tool_args(
            {"seconds": 60, "reason": "x", "until_pid": pid}, control.WAIT_SCHEMA
        )
