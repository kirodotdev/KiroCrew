"""The Opus finding on ``turn_entry``: a teammate's turn opens in the chat's mode.

``turn_entry`` hands ``note_turn_opener`` the teammate mark as the owner's origin, so a
teammate's turn in a session gets ``_turn_mode_opener``. If the teammate is revoked
while that turn runs and its model then starts a Kiro Workflows run, the run must be
another's (``RunOrigin.OUTSIDE``: every step waits for a person), not the chat's own
or a channel's, which a Trust session would answer. Driven through a real ``_run_chat``.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from teammate_caller import TEAMMATE_SUBJECT, enable_teammates

import kiro_crew.dashboard.chat_turn.turn_entry as turn_entry
from kiro_crew.dashboard import chat_runner as cr
from kiro_crew.dashboard.chat_turn.kas_step_mode import _kas_turn_channel_reader
from kiro_crew.kas_workflows.router_base import HeldOrigin, RunOrigin
from kiro_crew.shared_crew import ssm_invites

WHO = (TEAMMATE_SUBJECT,)
_INVITE = TEAMMATE_SUBJECT.partition(":")[2]


@pytest.fixture(autouse=True)
def _teammate_admitted(_floor_monkeypatch):
    enable_teammates(_floor_monkeypatch)
    _floor_monkeypatch.setattr(ssm_invites, "_cache", {_INVITE: {"secret_sha256": "x"}})


@pytest.mark.asyncio
async def test_a_run_a_revoked_teammates_turn_starts_waits_for_a_person(tmp_path) -> None:
    from test_acp_tool_identity import _stub_state

    from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, AcpEvent

    assert turn_entry._turn_open is not None  # the entry the finding names
    state = _stub_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    slot._titled = True
    slot._trust = True  # the session the finding names runs on Trust
    seen: list[object] = []

    async def _stream(_msg):
        # The model starts a run while the turn runs: once admitted, once revoked.
        seen.append((slot._turn_mode_opener, _kas_turn_channel_reader(slot)()))
        ssm_invites._cache.pop(_INVITE)  # type: ignore[union-attr]
        seen.append((slot._turn_mode_opener, _kas_turn_channel_reader(slot)()))
        yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="ok")
        yield AcpEvent(kind=EVENT_COMPLETE)

    client = MagicMock()
    client.stream = _stream
    client.stream_command = _stream
    client.context_usage_pct = MagicMock(return_value=1.0)
    client.client = None
    state.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    # As the queue runs a turn: the slot's task is the turn, so ``turn_running`` holds.
    slot.task = asyncio.ensure_future(
        cr._run_chat(
            state, slot, "hello", _directive_user_origin=True, _directive_teammate_origin=WHO
        )
    )
    await slot.task
    (opener_before, before), (opener_after, after) = seen
    assert opener_before is True and opener_after is True, "the teammate's turn opened in mode"
    assert isinstance(before, HeldOrigin) and before.origin is RunOrigin.CHAT
    assert after is RunOrigin.OUTSIDE
