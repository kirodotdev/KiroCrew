"""A Stop recorded while a Slack transport turn builds its prompt ends the turn unprompted.

Between the claim and the prompt, ``handle_message_transport`` awaits the receipt
write, the thread reads and the prompt build (``context_builder.build_message`` in
the embed pool, which can wait for a busy memory pool). A Stop in that window finds
no provider turn to cancel, and a sender without script hooks has no
``ScriptHookTurn.stoppable`` for the driver to read, so only the session's Stop count
records it.

The turn compares that count with the one its claim took right before the driver
runs. A moved count ends the turn with no prompt and no success booked, and gives a
new session's first turn back while the turn still holds the session.

Counts prompts sent, successes booked, releases and first-turn hand-backs; no clock
is read.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import pytest
from slack_transport_dispatch_helpers import (
    _MSG_TS,
    RecordingSlackClient,
    ScriptedProvider,
    _CapturingCtxBuilder,
    _CapturingSessions,
    make_event,
)

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, STOP_REASON_END_TURN
from kiro_crew.messaging.link import canonical_key
from kiro_crew.slack import transport_dispatch


class _Provider(ScriptedProvider):
    """A provider that records every prompt it is sent."""

    def __init__(self, reply: str) -> None:
        super().__init__(
            [
                make_event(EVENT_TEXT_CHUNK, text=reply),
                make_event(EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
            ]
        )
        self.prompts: list[str] = []

    async def stream(self, message: str):
        self.prompts.append(message)
        async for event in super().stream(message):
            yield event


class _Sessions(_CapturingSessions):
    """A session stand-in with the manager's Stop count and first-turn hand-back."""

    def __init__(self, provider: _Provider, *, is_new: bool = False) -> None:
        super().__init__(provider)
        self.stop_gen = 0
        self.is_new = is_new
        self.successes = 0
        self.releases = 0
        self.rearmed: list[tuple[str, Any, bool, int]] = []

    def stop_generation(self, session_key: str) -> int:
        return self.stop_gen

    async def get_or_create(self, session_key, agent=None, channel_id=None, start_priority=None):
        client, _is_new, resumed = await super().get_or_create(
            session_key, agent=agent, channel_id=channel_id, start_priority=start_priority
        )
        return client, self.is_new, resumed

    def record_success(self, session_key: str) -> None:
        self.successes += 1

    def release(self, session_key: str) -> None:
        self.releases += 1

    def rearm_first_turn(self, session_key: str, provider: Any, *, resumed: bool) -> None:
        self.rearmed.append((session_key, provider, resumed, self.releases))


class _StoppedDuringBuild(_CapturingCtxBuilder):
    """A context builder during whose build the person's Stop is recorded."""

    def __init__(self, sessions: _Sessions) -> None:
        super().__init__()
        self._sessions = sessions

    def build_message(self, text: str, is_new: bool, session_key: str, **kw: Any) -> Any:
        # What ``SessionManager.note_stop`` does for a key whose session is held:
        # bump the Stop count. No provider turn exists yet to cancel.
        self._sessions.stop_gen += 1
        return super().build_message(text, is_new, session_key, **kw)


def _run(monkeypatch: pytest.MonkeyPatch, sessions: _Sessions, builder: Any) -> None:
    monkeypatch.setattr(transport_dispatch, "_get_default_agent", lambda: "kirocrew")
    monkeypatch.setattr(
        transport_dispatch, "_hydrate_thread_overrides", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(transport_dispatch, "_hydrate_conv_flags", lambda *a, **k: None)
    monkeypatch.setattr(transport_dispatch, "_thread_agents", {})
    # A channel others read runs no script hooks for any sender.
    asyncio.run(
        transport_dispatch.handle_message_transport(
            slack=RecordingSlackClient(),
            sessions=sessions,
            channel="C1",
            text="hi",
            thread_ts=None,
            msg_ts=_MSG_TS,
            user_id="U_OWNER",
            context_builder=builder,
            conversation_log=None,
        )
    )


def test_a_stop_during_the_build_sends_no_prompt(monkeypatch) -> None:
    provider = _Provider("must not run")
    sessions = _Sessions(provider)

    _run(monkeypatch, sessions, _StoppedDuringBuild(sessions))

    assert provider.prompts == [], "the stopped message was sent to the model"
    assert sessions.successes == 0, "a turn that never ran was booked as a success"
    assert sessions.releases == 1


def test_a_stopped_first_turn_hands_the_new_session_back(monkeypatch) -> None:
    """The claim took a new session's first turn; a Stop before the prompt gives it back."""
    provider = _Provider("must not run")
    sessions = _Sessions(provider, is_new=True)

    _run(monkeypatch, sessions, _StoppedDuringBuild(sessions))

    assert provider.prompts == []
    assert [(k, p, r) for k, p, r, _ in sessions.rearmed] == [
        (canonical_key(_MSG_TS), provider, False)
    ]
    assert sessions.rearmed[0][3] == 0, "handed back while the turn still held the session"


def test_without_a_stop_the_turn_still_runs(monkeypatch) -> None:
    """The control: the check reads the same count and lets an unstopped turn through."""
    provider = _Provider("the reply")
    sessions = _Sessions(provider, is_new=True)

    _run(monkeypatch, sessions, _CapturingCtxBuilder())

    assert len(provider.prompts) == 1
    assert sessions.successes == 1 and sessions.releases == 1
    assert sessions.rearmed == []
