"""A steer from a chat channel content reached ends the run's following of its chat.

``deny_override.steer_keeps_following`` lets an internal caller's steer leave a
sub-agent run following its chat's mode only when the caller's own session
follows its chat. A caller chat whose running turn read a channel-started run's
end (``_turn_run_from_channel``), or that other work has reached
(``_others_wrote``), may be what steers the run, so its steer ends the following.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew.dashboard.deny_override import steer_keeps_following


class _Request(dict):
    def __init__(self, session_key: str) -> None:
        super().__init__(internal_auth=True)
        self.headers = {"X-Session-Key": session_key}


def _state(slot):
    return SimpleNamespace(get_slot=lambda key: slot if key == "chat-b" else None)


def _owner_turn(**marks):
    """Chat B running the owner's own dashboard turn, with *marks* set on it."""
    return SimpleNamespace(running=True, _turn_owner_sent=True, **marks)


def test_an_owners_clean_turn_keeps_the_run_following():
    # Given: chat B runs the owner's turn and nothing else reached it
    state = _state(_owner_turn())

    # When / Then: its steer leaves the run following its chat
    assert steer_keeps_following(_Request("dashboard:chat-b"), state) is True


@pytest.mark.parametrize("mark", ["_turn_run_from_channel", "_others_wrote"])
def test_a_caller_chat_channel_content_reached_ends_the_following(mark):
    # Given: chat B's owner turn read a channel-started run's end, or other work reached B
    state = _state(_owner_turn(**{mark: True}))

    # When / Then: its steer ends the run's following of its chat
    assert steer_keeps_following(_Request("dashboard:chat-b"), state) is False
