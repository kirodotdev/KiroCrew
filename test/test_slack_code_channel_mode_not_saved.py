"""A Slack mode change says so when a restart may bring the old mode back."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

# The approval select's harness: a bound channel that can really change mode.
from test_slack_code_channel_approval_select import (  # noqa: F401
    OWNER,
    _pick,
    chan,
    env,
)

from kiro_crew.dashboard import chat_trust_restart, mode_scope
from kiro_crew.slack.code_channels import approval_picker


@pytest.mark.parametrize("held", ["trust", "normal"])
@pytest.mark.parametrize("left", [True, False])
def test_a_pick_of_normal_warns_only_when_the_old_mode_may_return(
    chan: Any, monkeypatch: pytest.MonkeyPatch, held: str, left: bool  # noqa: F811
) -> None:
    """``held="normal"`` is the pick that finds the channel already there."""
    chan.slot._trust = held == "trust"
    # The bell notice the shared pick raises beside the Slack reply.
    chan.state.notify = lambda *_args: None
    monkeypatch.setattr(chat_trust_restart, "wider_record_left", lambda _state: left)

    assert asyncio.run(approval_picker.handle_select(chan.orch, _pick("normal")))

    assert not chan.slot._trust
    warnings = [
        (user, text)
        for _channel, user, text in chan.slack.ephemerals
        if mode_scope.OLD_MODE_MAY_RETURN in text
    ]
    assert [user for user, _text in warnings] == ([OWNER] if left else [])
