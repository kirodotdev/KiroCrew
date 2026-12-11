"""A Stop recorded while a native Slack turn builds its prompt ends the turn unprompted.

The native turn (``handler_runtime/turn.py``: review-mode channels, and every Slack
message when ``messaging.use_transport`` is off) awaits the prompt build
(``context_builder.build_message`` in the embed pool, which can wait for a busy memory
pool) after it took its session. A Stop in that window finds no provider turn to
cancel, and a sender without script hooks (anyone in a channel) has no hook turn whose
check would read it, so only the session's Stop count records it.

The turn compares that count with the one its claim took right before the prompt opens.
A moved count ends the turn with no prompt and no success booked, and gives a new
session's first turn back while the turn still holds the session.

Counts prompts sent, successes booked, releases and first-turn hand-backs; no clock is
read.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from slack_handler_helpers import FakeProvider, FakeSessionManager, _visible_texts

from conftest import MockSlackClient
from kiro_crew.slack import handler


class _Provider(FakeProvider):
    """A provider that records every prompt it is sent."""

    def __init__(self) -> None:
        super().__init__()
        self.prompts: list[str] = []

    async def stream(self, message, timeout=120.0):
        self.prompts.append(message)
        async for event in super().stream(message, timeout):
            yield event


class _Sessions(FakeSessionManager):
    """The fake manager, counting successes, releases and first-turn hand-backs."""

    def __init__(self, provider: _Provider, *, is_new: bool) -> None:
        super().__init__(provider)
        self._is_new = is_new
        self.successes = 0
        self.releases = 0
        self.rearmed: list[tuple[str, Any, bool, int]] = []

    def record_success(self, key):
        self.successes += 1

    def release(self, key):
        self.releases += 1

    def rearm_first_turn(self, key: str, provider: Any, *, resumed: bool) -> None:
        self.rearmed.append((key, provider, resumed, self.releases))


def _builder(sessions: _Sessions, *, stop: bool) -> MagicMock:
    """A context builder; with *stop*, the person's Stop is recorded during its build."""

    def _build(text: str, is_new: bool, session_key: str, **kw: Any) -> tuple[str, None]:
        if stop:
            # What ``SessionManager.note_stop`` does for a key whose session is held:
            # bump the Stop count. No provider turn exists yet to cancel.
            sessions._stop_gen = sessions.stop_generation(session_key) + 1
        return text, None

    builder = MagicMock()
    builder.conversation_log = None
    builder.build_message = MagicMock(side_effect=_build)
    return builder


async def _run(sessions: _Sessions, *, stop: bool) -> MockSlackClient:
    slack = MockSlackClient()
    # A channel others read runs no script hooks for any sender.
    await handler.handle_message(
        slack,
        sessions,
        "C1",
        "hi",
        None,
        "m1",
        "U1",
        context_builder=_builder(sessions, stop=stop),
    )
    return slack


@pytest.mark.asyncio
async def test_a_stop_during_the_build_sends_no_prompt() -> None:
    provider = _Provider()
    sessions = _Sessions(provider, is_new=False)

    slack = await _run(sessions, stop=True)

    assert provider.prompts == [], "the stopped message was sent to the model"
    assert sessions.successes == 0, "a turn that never ran was booked as a success"
    assert sessions.releases == 1
    assert not any("The answer is 42" in t for t in _visible_texts(slack))


@pytest.mark.asyncio
async def test_a_stopped_first_turn_hands_the_new_session_back() -> None:
    """The claim took a new session's first turn; a Stop before the prompt gives it back."""
    provider = _Provider()
    sessions = _Sessions(provider, is_new=True)

    await _run(sessions, stop=True)

    assert provider.prompts == []
    assert [(k, p, r) for k, p, r, _ in sessions.rearmed] == [
        (sessions.keys_seen[0], provider, False)
    ]
    assert sessions.rearmed[0][3] == 0, "handed back while the turn still held the session"


@pytest.mark.asyncio
async def test_without_a_stop_the_turn_still_runs() -> None:
    """The control: the check reads the same count and lets an unstopped turn through."""
    provider = _Provider()
    sessions = _Sessions(provider, is_new=True)

    slack = await _run(sessions, stop=False)

    assert len(provider.prompts) == 1
    assert sessions.successes == 1 and sessions.releases == 1
    assert sessions.rearmed == []
    assert any("The answer is 42" in t for t in _visible_texts(slack))
