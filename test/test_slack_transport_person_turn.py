"""Whether a Slack transport turn is a person's: told to the context build only with the
runtime fabric on."""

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
from kiro_crew.slack import transport_dispatch
from kiro_crew.start_priority import StartPriority


def _build_of_a_turn(monkeypatch: pytest.MonkeyPatch, priority: str) -> dict[str, Any]:
    """What the context build of one message of start *priority* was given."""
    monkeypatch.setattr(transport_dispatch, "_get_default_agent", lambda: "kirocrew")
    monkeypatch.setattr(
        transport_dispatch, "_hydrate_thread_overrides", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(transport_dispatch, "_hydrate_conv_flags", lambda *a, **k: None)
    monkeypatch.setattr(transport_dispatch, "_thread_agents", {})
    provider = ScriptedProvider(
        [
            make_event(EVENT_TEXT_CHUNK, text="hi"),
            make_event(EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
        ]
    )
    builder = _CapturingCtxBuilder()
    asyncio.run(
        transport_dispatch.handle_message_transport(
            slack=RecordingSlackClient(),
            sessions=_CapturingSessions(provider),
            channel="C1",
            text="hi",
            thread_ts=None,
            msg_ts=_MSG_TS,
            user_id="U_OWNER",
            context_builder=builder,
            conversation_log=None,
            start_priority=StartPriority[priority],
        )
    )
    return builder.captured


@pytest.mark.usefixtures("runtime_fabric_on")
@pytest.mark.parametrize("priority, person", [("FOREGROUND", True), ("BACKGROUND", False)])
def test_a_persons_message_is_a_person_turn_and_a_trusted_bots_is_not(
    monkeypatch, priority, person
):
    assert _build_of_a_turn(monkeypatch, priority).get("person_turn") is person


@pytest.mark.usefixtures("runtime_fabric_off")
@pytest.mark.parametrize("priority", ["FOREGROUND", "BACKGROUND"])
def test_off_a_transport_build_is_not_told_it_is_a_persons_turn(monkeypatch, priority):
    captured = _build_of_a_turn(monkeypatch, priority)
    assert captured and "person_turn" not in captured
