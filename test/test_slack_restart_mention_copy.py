"""``@Bot !restart`` reads the same from either copy of the mention.

Slack delivers a message that mentions the bot as BOTH a ``message`` event (routed with
``is_mention=False``) and an ``app_mention`` event. The route admits whichever arrives
first, so the ``!restart`` intercept must read the same text from either copy, as the
``!stop`` intercept already does.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest
from test_channel_activation import _make_orch

from kiro_crew.config.loader import ACTIVATION_ALWAYS, ACTIVATION_MENTION, ChannelConfig
from kiro_crew.slack import midturn
from kiro_crew.slack.events import SeenCache, _route_message
from kiro_crew.slack.events_slash import _handle_restart

_SELF = "UBOT"


async def _route(
    text: str,
    *,
    is_mention: bool,
    activation: str,
    thread_ts: str | None,
    self_uid: str = _SELF,
    owner: bool = True,
) -> tuple[list[tuple[str, Any]], AsyncMock, AsyncMock]:
    """The turns given as ``(text, mid-turn override)``, the restart handler and the posts.

    A non-owner's restart runs the real handler, which refuses before it restarts anything.
    """
    orch = _make_orch(channels={"C1234": ChannelConfig(activation=activation)})
    orch.slack.post_message = AsyncMock()
    orch.sessions = MagicMock()
    orch.sessions.is_busy.return_value = False
    orch.sessions.has_session = MagicMock(return_value=True)
    orch.sessions.enqueue = MagicMock(return_value=False)
    orch.sessions.dequeue = MagicMock(return_value=None)
    orch.sessions.get_session_for_thread = MagicMock(return_value=None)
    orch.sessions.detach_queue = MagicMock(return_value=[])
    event = {"user": "U1", "channel": "C1234", "text": text, "ts": "3.5", "team": "TTEST"}
    if thread_ts:
        event["thread_ts"] = thread_ts
    turns: list[tuple[str, Any]] = []

    async def _turn(_orch: Any, _channel: Any, _thread: Any, body: str, *_a: Any, **_kw: Any):
        inbound = midturn.take_inbound()
        turns.append((body, inbound.override if inbound else None))

    with (
        patch("kiro_crew.slack.events.handle_message", side_effect=_turn),
        patch(
            "kiro_crew.slack.events._handle_restart",
            new_callable=AsyncMock,
            side_effect=None if owner else _handle_restart,
        ) as restart,
        patch("kiro_crew.slack.events.is_allowed_user", return_value=True),
        patch("kiro_crew.slack.events.is_owner", return_value=owner),
        patch("kiro_crew.slack.events.is_shared_user", return_value=False),
        patch("kiro_crew.slack.events.validated_self_user_id", return_value=self_uid),
    ):
        await _route_message(orch, event, SeenCache(), is_mention=is_mention)
        await asyncio.sleep(0)
        await asyncio.gather(*list(orch._handler_tasks), return_exceptions=True)
    return turns, restart, orch.slack.post_message


_WHERE = [
    pytest.param(ACTIVATION_ALWAYS, None, id="always-channel"),
    pytest.param(ACTIVATION_MENTION, "3.0", id="followed-thread"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("activation", "thread_ts"), _WHERE)
@pytest.mark.parametrize(
    ("text", "is_mention"),
    [
        pytest.param("!restart", False, id="plain"),
        pytest.param("<@UBOT> !restart", True, id="app-mention-copy"),
        pytest.param("<@UBOT> !restart", False, id="message-copy"),
        pytest.param("<@UBOT|kirocrew> !restart", False, id="message-copy-with-label"),
    ],
)
async def test_a_restart_is_read_from_either_copy(
    text: str, is_mention: bool, activation: str, thread_ts: str | None
) -> None:
    turns, restart, _posts = await _route(
        text, is_mention=is_mention, activation=activation, thread_ts=thread_ts
    )

    restart.assert_awaited_once_with(ANY, "U1", "", ANY)
    assert turns == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("activation", "thread_ts"), _WHERE)
@pytest.mark.parametrize(
    "is_mention",
    [pytest.param(True, id="app-mention-copy"), pytest.param(False, id="message-copy")],
)
async def test_a_non_owner_restart_is_refused_from_either_copy(
    is_mention: bool, activation: str, thread_ts: str | None
) -> None:
    turns, restart, posts = await _route(
        "<@UBOT> !restart",
        is_mention=is_mention,
        activation=activation,
        thread_ts=thread_ts,
        owner=False,
    )

    restart.assert_awaited_once_with(ANY, "U1", "", ANY)
    posts.assert_awaited_once_with(
        "C1234", "⛔ Only the owner can restart the gateway.", thread_ts or "3.5"
    )
    assert turns == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("activation", "thread_ts"), _WHERE)
@pytest.mark.parametrize(
    ("text", "is_mention"),
    [
        pytest.param("<@UALICE> !restart", False, id="other-only"),
        pytest.param("<@UBOT> <@UALICE> !restart", False, id="bot-then-other-message-copy"),
        pytest.param("<@UBOT> <@UALICE> !restart", True, id="bot-then-other-app-mention-copy"),
        pytest.param("<@UALICE> <@UBOT> !restart", False, id="other-then-bot-message-copy"),
    ],
)
async def test_a_restart_addressed_to_someone_else_is_not_ours(
    text: str, is_mention: bool, activation: str, thread_ts: str | None
) -> None:
    _turns, restart, _posts = await _route(
        text, is_mention=is_mention, activation=activation, thread_ts=thread_ts
    )

    restart.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_message_copy_keeps_its_mention_when_the_bot_id_is_unknown() -> None:
    _turns, restart, _posts = await _route(
        "<@UBOT> !restart",
        is_mention=False,
        activation=ACTIVATION_ALWAYS,
        thread_ts=None,
        self_uid="",
    )

    restart.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("activation", "thread_ts"), _WHERE)
@pytest.mark.parametrize(
    ("text", "is_mention"),
    [
        pytest.param("<@UBOT> hello there", False, id="message-copy"),
        pytest.param("<@UBOT> hello there", True, id="app-mention-copy"),
    ],
)
async def test_a_message_that_is_not_a_restart_reaches_the_turn_as_it_was(
    text: str, is_mention: bool, activation: str, thread_ts: str | None
) -> None:
    turns, restart, _posts = await _route(
        text, is_mention=is_mention, activation=activation, thread_ts=thread_ts
    )

    restart.assert_not_awaited()
    expected = text[len("<@UBOT> ") :] if is_mention else text
    assert turns == [(expected, None)]
