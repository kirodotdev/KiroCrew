"""A stop that comes during an in-app restart wins over the exec.

The restart takes seconds to close its sessions. A quit of the desktop app in that time gets
its 200, and the app is gone: a new image would run on with nobody to stop it.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from kiro_crew import shutdown_event
from kiro_crew.dashboard.handlers import updates


@pytest.fixture
def restart(monkeypatch: pytest.MonkeyPatch) -> Any:
    """``await restart(during)``: a restart with *during(state)* run while it closes sessions."""
    execs: list[str] = []
    monkeypatch.setattr(updates, "resolve_restart_launcher", lambda: None)
    monkeypatch.setattr(updates, "reexec_python_module", lambda *_a, **_k: execs.append("exec"))

    async def _restart(during: Any) -> list[str]:
        state = SimpleNamespace(
            _gateway_restart_in_progress=False,
            push_update_progress=Mock(),
            sessions=SimpleNamespace(close_all=AsyncMock()),
        )
        state.sessions.close_all.side_effect = lambda: during(state)
        await updates._restart_gateway(state, resolver=lambda: sys.executable)
        assert state._gateway_restart_in_progress is False
        return execs

    shutdown_event.clear()
    yield _restart
    shutdown_event.clear()


@pytest.mark.asyncio
async def test_a_restart_nobody_stops_execs(restart: Any) -> None:
    assert await restart(lambda _state: None) == ["exec"]


@pytest.mark.asyncio
async def test_a_signal_during_the_restart_keeps_it_down(restart: Any) -> None:
    assert await restart(lambda _state: shutdown_event.set()) == []


@pytest.mark.asyncio
async def test_an_accepted_shutdown_request_keeps_it_down_before_its_event_is_set(
    restart: Any,
) -> None:
    """The route sets the event a moment after its 200, and the exec can fall in between."""

    def _accepted(state: Any) -> None:
        state._shutdown_accepted = True

    assert await restart(_accepted) == []
    assert not shutdown_event.is_set()
