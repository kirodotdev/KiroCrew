"""The session search index writer ends before the gateway that started it does.

It is a process of its own. The gateway's exit and its in-place restart end the process with
the task that supervises the writer still running, so that task's cleanup never comes.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import history_index_worker, history_vectors_fill, pre_exec_stops
from kiro_crew.dashboard import server
from kiro_crew.testing.wait import async_wait_until, finished

#: Longer than any test here runs: the supervisor's next look at its child never comes.
_NEVER = 3600.0


class _Supervisor:
    """A supervisor whose child runs; ``calls`` holds what the gateway asked of it."""

    calls: list[Any] = []
    gave_up = False

    def __init__(self, _sessions_dir: Path) -> None:
        pass

    def start(self) -> bool:
        self.calls.append("start")
        return True

    def poll(self) -> float:
        self.calls.append("poll")
        return _NEVER

    def request_stop(self) -> None:
        self.calls.append("request_stop")

    def reap(self, *, grace_secs: float = 0.0) -> None:
        self.calls.append(("reap", grace_secs))


@pytest.fixture
def running(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """``await running()`` starts the supervision and returns its tasks once it only waits."""
    monkeypatch.setattr(_Supervisor, "calls", [])
    monkeypatch.setattr(history_index_worker, "SessionIndexWorkerSupervisor", _Supervisor)
    fill = SimpleNamespace(step=lambda: _NEVER, close=lambda: None)
    monkeypatch.setattr(history_vectors_fill, "VectorFill", lambda _log: fill)
    monkeypatch.setattr(pre_exec_stops, "_stops", {})
    log = SimpleNamespace(
        _dir=tmp_path,
        _catalog_projection=SimpleNamespace(search_index=SimpleNamespace(available=True)),
        warm_search=lambda: None,
    )
    state = SimpleNamespace(conversation_log=log, _background_tasks=set())

    async def _start() -> set[Any]:
        server._kick_session_search_index(state)
        await async_wait_until(lambda: "poll" in _Supervisor.calls)
        return state._background_tasks

    return _start


async def _end(tasks: set[Any]) -> None:
    for task in tasks:
        task.cancel()
    await finished(asyncio.gather(*tasks, return_exceptions=True), "the supervision")


@pytest.mark.asyncio
@pytest.mark.parametrize("occasion", ["exit", "restart"])
async def test_the_gateway_ends_it_before_it_ends_itself(running: Any, occasion: str) -> None:
    tasks = await running()
    try:
        await pre_exec_stops.run_pre_exec_stops(occasion=occasion)
        assert _Supervisor.calls[2:] == [
            "request_stop",
            ("reap", history_index_worker.EXIT_GRACE_SECS),
        ]
    finally:
        await _end(tasks)


@pytest.mark.asyncio
async def test_a_supervision_that_ended_leaves_no_stop_behind(running: Any) -> None:
    await _end(await running())
    assert _Supervisor.calls[2] == "request_stop"
    assert pre_exec_stops._stops == {}
