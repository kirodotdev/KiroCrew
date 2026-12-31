"""The display hold is released on gateway cleanup and before an in-place restart.

``lifecycle_hooks.register`` registers the release on every OS: the display helper
follows the gateway's pid, which an in-place restart keeps, so the release is also a
pre-exec stop that the cleanup hook unregisters.
"""

from __future__ import annotations

import asyncio

import pytest

from kiro_crew import pre_exec_stops
from kiro_crew.computer_use import backend as backend_mod
from kiro_crew.computer_use import display_awake, lifecycle_hooks
from kiro_crew.computer_use.types import PLATFORM_MACOS
from kiro_crew.testing.fake_computer_use import FakeSleepInhibitor
from kiro_crew.testing.wait import default_timeout


class _App:
    def __init__(self) -> None:
        self.on_startup: list = []
        self.on_cleanup: list = []


def _register(monkeypatch: pytest.MonkeyPatch) -> _App:
    monkeypatch.setattr(backend_mod, "platform_id_for_current_os", lambda: PLATFORM_MACOS)
    app = _App()
    lifecycle_hooks.register(app)
    return app


def test_the_release_runs_before_exec_and_on_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    releases: list[str] = []
    monkeypatch.setattr(display_awake, "stop_shared", lambda: releases.append("release"))
    app = _register(monkeypatch)

    async def run() -> None:
        for hook in app.on_startup:
            await hook(app)
        assert lifecycle_hooks.DISPLAY_HOLD_PRE_EXEC_NAME in pre_exec_stops._stops
        await pre_exec_stops.run_pre_exec_stops(timeout=default_timeout())
        for hook in app.on_cleanup:
            await hook(app)
        assert lifecycle_hooks.DISPLAY_HOLD_PRE_EXEC_NAME not in pre_exec_stops._stops

    asyncio.run(run())
    assert releases == ["release", "release"]


def test_a_held_display_is_released_by_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    hold = display_awake.DisplayAwakeHold(FakeSleepInhibitor)
    display_awake.register_shared(hold)
    app = _register(monkeypatch)

    async def run() -> None:
        for hook in app.on_startup:
            await hook(app)
        for hook in app.on_cleanup:
            await hook(app)

    asyncio.run(run())
    assert hold._stopped


def test_a_failing_release_never_blocks_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom() -> None:
        raise RuntimeError("boom")

    app = _register(monkeypatch)

    async def run() -> None:
        for hook in app.on_startup:
            await hook(app)
        for hook in app.on_cleanup:
            await hook(app)

    # Scoped: the suite's own reset releases the shared hold at teardown.
    with monkeypatch.context() as patched:
        patched.setattr(display_awake, "stop_shared", _boom)
        asyncio.run(run())
    assert lifecycle_hooks.DISPLAY_HOLD_PRE_EXEC_NAME not in pre_exec_stops._stops
