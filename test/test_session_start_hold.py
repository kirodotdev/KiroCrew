"""The first session or worker of a start waits for the built-in skills, the page does not.

A version's first start copies its skills into the data home while the page is already up.
An agent process reads those folders as it starts and a session's first prompt lists them,
each once, so ``SessionManager.hold_starts_for`` holds both back until the copy is done.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import MagicMock

import pytest

from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.session import SessionManager
from kiro_crew.session_parts import claims
from kiro_crew.testing.wait import await_until


class _Service:
    """What stands behind the manager's doors: it notes each start that got through."""

    def __init__(self, started: list[str]) -> None:
        self._started = started

    def _fold_key(self, key: str) -> str:
        return key

    async def get_or_create(self, key: str, **_kwargs: Any) -> tuple[Any, bool, bool]:
        self._started.append(key)
        return MagicMock(), True, False

    async def get_subagent_runtime(self, parent: str, **_kwargs: Any) -> object:
        self._started.append(parent)
        return object()

    async def start_pool(self, *, blocking: bool) -> None:
        self._started.append("pool")


@pytest.fixture
def started(monkeypatch) -> list[str]:
    order: list[str] = []
    service = _Service(order)
    monkeypatch.setattr(SessionManager, "_allocation_boundary", lambda self: service)
    monkeypatch.setattr(SessionManager, "note_session_head", lambda *_a, **_k: None)
    return order


def _manager(started: list[str]) -> SessionManager:
    manager = SessionManager(KiroCrewConfig(), provider_factory=lambda *_a, **_k: MagicMock())
    manager._pool = _Service(started)
    manager._ensure_cleanup_task = MagicMock()
    return manager


DOORS = {
    "a-session": lambda m: m.get_or_create("dashboard:chat"),
    "a-worker-s-runtime": lambda m: m.get_subagent_runtime("dashboard:chat"),
    "the-warm-pool": lambda m: m.start_pool(blocking=False),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("door", DOORS.values(), ids=DOORS)
async def test_a_start_waits_for_the_work_and_then_runs(started, door) -> None:
    manager = _manager(started)
    copied = asyncio.Event()
    manager.hold_starts_for(asyncio.create_task(copied.wait()))
    start = asyncio.create_task(door(manager))
    # One turn of the loop: a door that does not wait is through by then.
    await asyncio.wait({start}, timeout=0)
    assert started == [] and not start.done()
    copied.set()
    await await_until(start, what="the start")
    assert len(started) == 1


@pytest.mark.asyncio
async def test_a_copy_that_does_not_end_costs_one_wait(started, monkeypatch, caplog) -> None:
    monkeypatch.setattr(claims, "_START_HOLD_SECS", 0)
    manager = _manager(started)
    copy = asyncio.create_task(asyncio.Event().wait())
    manager.hold_starts_for(copy)
    await await_until(asyncio.create_task(manager.get_or_create("one")), what="the first start")
    monkeypatch.setattr(claims, "_START_HOLD_SECS", None)  # a second wait would never end
    await await_until(asyncio.create_task(manager.get_or_create("two")), what="the next start")
    assert started == ["one", "two"]
    said = [r.getMessage() for r in caplog.records if r.name == claims.logger.name]
    assert sum("still being copied" in line for line in said) == 1
    assert not copy.done()
    copy.cancel()


@pytest.mark.asyncio
async def test_before_the_specs_are_settled_a_start_is_refused_at_once(monkeypatch) -> None:
    manager = SessionManager(KiroCrewConfig())
    copy = asyncio.create_task(asyncio.Event().wait())
    manager.hold_starts_for(copy)
    real = asyncio.wait

    async def _wait(tasks: Any, **kwargs: Any) -> Any:
        assert copy not in tasks, "it waited"
        return await real(tasks, **kwargs)

    monkeypatch.setattr(asyncio, "wait", _wait)
    with pytest.raises(RuntimeError, match="No provider factory configured"):
        await manager.get_or_create("dashboard:chat")
    copy.cancel()
