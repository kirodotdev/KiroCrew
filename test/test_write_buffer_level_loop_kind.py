"""Direct tests for ``kiro_crew.write_buffer_level``.

The module decides whether a transport's write-buffer level shows that its
reader is reading. The answer depends only on the event loop class, so the tests
pass stand-in loops and never need a real Windows proactor loop.
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew import write_buffer_level
from kiro_crew.write_buffer_level import is_proactor_loop, level_is_progress_signal


class _FakeProactorLoop:
    """Stands in for ``asyncio.ProactorEventLoop``, which exists only on Windows."""


def _pretend_proactor_exists(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(asyncio, "ProactorEventLoop", _FakeProactorLoop, raising=False)


def test_is_proactor_loop_false_when_platform_has_no_proactor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delattr(asyncio, "ProactorEventLoop", raising=False)
    loop = asyncio.new_event_loop()
    try:
        assert is_proactor_loop(loop) is False
    finally:
        loop.close()


def test_is_proactor_loop_true_for_an_instance_of_the_proactor_class(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _pretend_proactor_exists(monkeypatch)
    assert is_proactor_loop(_FakeProactorLoop()) is True  # type: ignore[arg-type]


def test_is_proactor_loop_false_for_another_loop_when_proactor_exists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _pretend_proactor_exists(monkeypatch)
    loop = asyncio.new_event_loop()
    try:
        assert is_proactor_loop(loop) is False
    finally:
        loop.close()


def test_level_is_progress_signal_true_under_a_selector_style_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delattr(asyncio, "ProactorEventLoop", raising=False)

    async def probe() -> bool:
        return level_is_progress_signal()

    assert asyncio.run(probe()) is True


def test_level_is_progress_signal_false_under_a_proactor_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(write_buffer_level, "is_proactor_loop", lambda loop: True)

    async def probe() -> bool:
        return level_is_progress_signal()

    assert asyncio.run(probe()) is False


def test_level_is_progress_signal_reads_the_running_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[asyncio.AbstractEventLoop] = []

    def spy(loop: asyncio.AbstractEventLoop) -> bool:
        seen.append(loop)
        return False

    monkeypatch.setattr(write_buffer_level, "is_proactor_loop", spy)

    async def probe() -> tuple[bool, asyncio.AbstractEventLoop]:
        return level_is_progress_signal(), asyncio.get_running_loop()

    result, running = asyncio.run(probe())
    assert result is True
    assert seen == [running]
