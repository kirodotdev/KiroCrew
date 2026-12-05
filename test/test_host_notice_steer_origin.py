"""Crew's own notices steer as automation; another agent's text stays the user's.

kiro's ``_session/steer`` frames a text as "[LIVE STEERING - New message from
user]" unless the request names ``origin: "automation"``. A tool-refusal notice
and a repeat-loop notice are text Kiro Crew writes itself, so each steer names
that origin, and the provider wrapper the notices go through passes it on. A
message another session sent and a ``spawn_steer`` from a parent agent can carry
content from outside sources, so they keep user origin and never reach the model
as the host speaking.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state
from steer_requeue_helpers import _running_slot

from kiro_crew.agent_sdk.steer_origin import STEER_ORIGIN_AUTOMATION
from kiro_crew.dashboard import chat_runner, session_deliver
from kiro_crew.deny_notice import steer_notice_into_refused_turn
from kiro_crew.providers import acp_turns


def _steer_client() -> MagicMock:
    client = MagicMock()
    client.supports_steer = True
    client.supports_steer_retract = True
    client.supports_refusal_steer = True
    client.steer = AsyncMock(return_value=True)
    client.clear_pending_steers = AsyncMock(return_value=True)
    return client


class TestNoticeSteers:
    @pytest.mark.asyncio
    async def test_a_policy_notice_steers_as_automation(self):
        client = _steer_client()
        notices: list[str] = []

        sent = await chat_runner._steer_policy_notice(
            client, "execute_bash", "blocked by policy", notices
        )

        assert sent is True
        assert client.steer.await_args.kwargs == {"origin": STEER_ORIGIN_AUTOMATION}

    @pytest.mark.asyncio
    async def test_a_repeat_loop_notice_steers_as_automation(self):
        client = _steer_client()

        sent = await chat_runner._steer_repeat_loop_notice(client, "stop repeating")

        assert sent is True
        client.steer.assert_awaited_once_with("stop repeating", origin=STEER_ORIGIN_AUTOMATION)

    @pytest.mark.asyncio
    async def test_a_refusal_notice_through_a_provider_steers_as_automation(self):
        provider = _steer_client()

        sent = await steer_notice_into_refused_turn(provider, "the call was refused")

        assert sent is True
        provider.steer.assert_awaited_once_with(
            "the call was refused", origin=STEER_ORIGIN_AUTOMATION
        )

    @pytest.mark.asyncio
    async def test_the_acp_provider_passes_the_origin_to_its_client(self):
        provider = MagicMock()
        provider.steer_needs_loss_recovery = False
        provider._client = _steer_client()

        await acp_turns.steer(provider, "notice", origin=STEER_ORIGIN_AUTOMATION)

        provider._client.steer.assert_awaited_once_with("notice", origin=STEER_ORIGIN_AUTOMATION)


class TestAgentWrittenSteers:
    @pytest.mark.asyncio
    async def test_another_sessions_message_keeps_user_origin(self, tmp_path, monkeypatch):
        # Given: a running turn and a message another session sent into it.
        monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        state.broadcast_ws = MagicMock()
        slot = _running_slot(state)
        slot._acp_client = _steer_client()
        text = "[sent by session peer-1 via session_send]\n\nlook at the logs"

        # When: the message is steered in.
        await session_deliver.deliver(
            state, slot, text, session_deliver.peer(steer=True), admission={}
        )

        # Then: the steer names no origin, so kiro frames it as the user's.
        slot._acp_client.steer.assert_awaited_once_with(text)
