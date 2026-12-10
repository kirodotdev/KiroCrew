"""``@Bot !stop`` stops the turn whichever copy of the mention Slack delivers first.

Slack delivers a message that mentions the bot as BOTH a ``message`` event
(routed with ``is_mention=False``) and an ``app_mention`` event. The route
admits whichever arrives first and drops the other as a duplicate, so the
``!stop`` intercept must read the same text from either copy. A plain
``message`` copy keeps its leading ``<@BOT>``; read as it stands, the words
would go to the model as chat and leave the turn running.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from test_channel_activation import _make_orch

from kiro_crew.config.loader import ACTIVATION_ALWAYS, ACTIVATION_MENTION, ChannelConfig
from kiro_crew.slack.events import SeenCache, _route_message

_SELF = "UBOT"


async def _route(
    text: str,
    *,
    is_mention: bool,
    activation: str,
    thread_ts: str | None,
    self_uid: str = _SELF,
    allowed: bool = True,
) -> tuple[AsyncMock, AsyncMock, MagicMock]:
    orch = _make_orch(channels={"C1234": ChannelConfig(activation=activation)})
    orch.sessions = MagicMock()
    orch.sessions.is_busy.return_value = False
    orch.sessions.has_session = MagicMock(return_value=True)
    orch.sessions.enqueue = MagicMock(return_value=False)
    orch.sessions.dequeue = MagicMock(return_value=None)
    orch.sessions.get_session_for_thread = MagicMock(return_value=None)
    orch.sessions.detach_queue = MagicMock(return_value=[])
    orch.sessions.stop_turn = AsyncMock(return_value="soft")
    orch.slack.post_ephemeral = AsyncMock()
    event = {"user": "U1", "channel": "C1234", "text": text, "ts": "3.5", "team": "TTEST"}
    if thread_ts:
        event["thread_ts"] = thread_ts
    with (
        patch("kiro_crew.slack.events.handle_message", new_callable=AsyncMock) as handled,
        patch("kiro_crew.slack.events.is_allowed_user", return_value=allowed),
        patch("kiro_crew.slack.events.is_owner", return_value=False),
        patch("kiro_crew.slack.events.is_shared_user", return_value=False),
        patch("kiro_crew.slack.events.validated_self_user_id", return_value=self_uid),
    ):
        await _route_message(orch, event, SeenCache(), is_mention=is_mention)
        await asyncio.sleep(0)
        await asyncio.gather(*list(orch._handler_tasks), return_exceptions=True)
    return handled, orch.sessions.stop_turn, orch


_WHERE = [
    pytest.param(ACTIVATION_ALWAYS, None, id="always-channel"),
    pytest.param(ACTIVATION_MENTION, "3.0", id="followed-thread"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("activation", "thread_ts"), _WHERE)
@pytest.mark.parametrize(
    ("text", "is_mention"),
    [
        pytest.param("!stop", False, id="plain"),
        pytest.param("<@UBOT> !stop", True, id="app-mention-copy"),
        pytest.param("<@UBOT> !stop", False, id="message-copy"),
        pytest.param("<@UBOT|kirocrew> !stop", False, id="message-copy-with-label"),
    ],
)
async def test_a_stop_is_read_from_either_copy(
    text: str, is_mention: bool, activation: str, thread_ts: str | None
) -> None:
    handled, stop_turn, _orch = await _route(
        text, is_mention=is_mention, activation=activation, thread_ts=thread_ts
    )

    stop_turn.assert_awaited_once()
    handled.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(("activation", "thread_ts"), _WHERE)
@pytest.mark.parametrize(
    ("text", "is_mention"),
    [
        pytest.param("<@UALICE> !stop", False, id="other-only"),
        pytest.param("<@UBOT> <@UALICE> !stop", False, id="bot-then-other-message-copy"),
        pytest.param("<@UBOT> <@UALICE> !stop", True, id="bot-then-other-app-mention-copy"),
        pytest.param("<@UALICE> <@UBOT> !stop", False, id="other-then-bot-message-copy"),
        pytest.param("<@UALICE> <@UBOT> !stop", True, id="other-then-bot-app-mention-copy"),
    ],
)
async def test_a_stop_addressed_to_someone_else_is_not_ours(
    text: str, is_mention: bool, activation: str, thread_ts: str | None
) -> None:
    handled, stop_turn, _orch = await _route(
        text, is_mention=is_mention, activation=activation, thread_ts=thread_ts
    )

    stop_turn.assert_not_awaited()
    if activation == ACTIVATION_ALWAYS:
        handled.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(("activation", "thread_ts"), _WHERE)
@pytest.mark.parametrize("is_mention", [True, False], ids=["app-mention-copy", "message-copy"])
async def test_a_sender_not_allowed_to_stop_is_still_refused(
    is_mention: bool, activation: str, thread_ts: str | None
) -> None:
    handled, stop_turn, _orch = await _route(
        "<@UBOT> !stop",
        is_mention=is_mention,
        activation=activation,
        thread_ts=thread_ts,
        allowed=False,
    )

    stop_turn.assert_not_awaited()
    handled.assert_not_called()


@pytest.mark.asyncio
async def test_a_message_copy_keeps_its_mention_when_the_bot_id_is_unknown() -> None:
    _handled, stop_turn, _orch = await _route(
        "<@UBOT> !stop",
        is_mention=False,
        activation=ACTIVATION_ALWAYS,
        thread_ts=None,
        self_uid="",
    )

    stop_turn.assert_not_awaited()
