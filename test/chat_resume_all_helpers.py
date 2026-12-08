"""Fixtures and helpers the Resume-all test modules share.

``test_chat_resume_all.py`` (the Resume-all run) and ``test_restart_resume_boot.py``
(the boot after a planned restart, which resumes through that run) import them by
name. ``dispatched`` is defined as ``dispatched_fixture`` under
``@pytest.fixture(name="dispatched")`` so a test module can import it without each
test's ``dispatched`` parameter shadowing the import.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew.dashboard import chat_handlers as ch
from kiro_crew.testing.wait import await_until


@pytest.fixture(name="dispatched")
def dispatched_fixture(monkeypatch):
    """Stub the real turn dispatcher and the audit sink."""
    started = AsyncMock(return_value=True)
    mock_sel = MagicMock()
    monkeypatch.setattr(ch, "_start_next_queued_turn", started)
    monkeypatch.setattr(ch, "sel", lambda: mock_sel)
    return SimpleNamespace(started=started, sel=mock_sel)


def _interrupted(slot) -> None:
    """A user row with no reply: the shape a gateway restart mid-turn leaves."""
    slot.append("user", "refactor the parser", "msg msg-u")


def _frames(state) -> MagicMock:
    sink = MagicMock()
    state.broadcast_ws_owners = sink
    return sink


async def _drain(state) -> None:
    while state._background_tasks:
        await await_until(
            asyncio.gather(*list(state._background_tasks), return_exceptions=True),
            what="the resume-all background tasks",
        )
