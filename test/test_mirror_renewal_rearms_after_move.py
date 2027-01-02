"""A mirror renewal held by a paused link or a reconnect ends its timer; the fresh
stream a later move opens starts it again, so a tool running past Slack's limit
on that stream goes on in a renewed one instead of turning into an error."""

from __future__ import annotations

import pytest
from test_slack_mirror_echo import (
    _ANSWER,
    _DONE,
    _SECOND_TOOL,
    _TOOL,
    _a_person_writes,
    _linked_turn,
    _SlackRecorder,
    _streams,
    _titled_cards,
)
from turn_harness import Do, TurnContext, Wait

from kiro_crew.slack.stream_window import CONTINUES_BELOW, STREAM_RENEW_AFTER_S


def _pause(ctx: TurnContext) -> None:
    # The person pauses the link mid-turn: ``is_slack_paused``, which the renewal reads.
    ctx.state.sessions.is_slack_paused.side_effect = lambda key: key == "dashboard:chat-1"


def _resume(ctx: TurnContext) -> None:
    ctx.state.sessions.is_slack_paused.side_effect = lambda key: False


def _drop_client(ctx: TurnContext) -> None:
    # A Slack reconnect retires the published client (``slack.reconnect._close_socket``).
    ctx.state._test_retired_slack_client = ctx.state.slack_client
    ctx.state.slack_client = None


def _reconnected(ctx: TurnContext) -> None:
    ctx.state.slack_client = ctx.state._test_retired_slack_client


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("hold", "release"),
    [(_pause, _resume), (_drop_client, _reconnected)],
    ids=["paused-link", "slack-reconnect"],
)
async def test_a_stream_moved_after_a_held_renewal_is_still_renewed(hold, release) -> None:
    slack = _SlackRecorder()
    await _linked_turn(
        [
            _TOOL,
            Do(hold),
            # The renewal at the first stream's age finds the turn may not publish.
            Wait(STREAM_RENEW_AFTER_S + 5),
            Do(release),
            # A person writes in the thread; the next step moves below it.
            _a_person_writes(),
            _SECOND_TOOL,
            # That step runs on past the fresh stream's own 10-minute limit.
            Wait(STREAM_RENEW_AFTER_S + 100),
            _ANSWER,
            _DONE,
        ],
        slack=slack,
    )
    streams = _streams(slack)
    # first: the turn's first stream; second: the move's; third: its renewal.
    assert len(streams) == 3, _titled_cards(slack)
    _, second, third = streams
    assert (second, "tool_2", "read_2" + CONTINUES_BELOW, "complete") in _titled_cards(slack)
    assert (third, "tool_2", "read_2", "in_progress") in _titled_cards(slack)


@pytest.mark.asyncio
async def test_a_moved_stream_is_still_renewed_by_the_running_timer() -> None:
    # Control: with nothing held, the still-running timer renews the move's stream once.
    slack = _SlackRecorder()
    await _linked_turn(
        [
            _TOOL,
            Wait(STREAM_RENEW_AFTER_S - 100),
            _a_person_writes(),
            _SECOND_TOOL,
            Wait(STREAM_RENEW_AFTER_S + 100),
            _ANSWER,
            _DONE,
        ],
        slack=slack,
    )
    assert len(_streams(slack)) == 3
