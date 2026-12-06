"""Which Teams conversation the turn holding each session answers in.

A message steered into a running turn is answered in that turn's conversation. Under
``messaging.dm_scope = "unified"`` every allow-listed person's DM shares one session key,
so the running turn can be another person's: a message from a different conversation
must take the queue path and run as its sender's own turn. ``TeamsDispatcher`` records
the conversation and provider here once a turn holds the session (``_bind_provider``),
removes the record when that turn ends, and asks :meth:`TurnConversations.steers` before
it steers. The same rule as Discord's ``_turn_channels`` and Telegram's ``_turn_chats``.

Not the renderer slot: that is filled before the acquire, so a turn still waiting for
the key has one too, and it outlives a finished reply that left option chips.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from kiro_crew.messaging.link import DM_SCOPE_UNIFIED, channel_namespace_of

if TYPE_CHECKING:
    from kiro_crew.teams.client import TeamsInbound


class TurnConversations:
    """The conversation and provider of the turn that holds each session key."""

    def __init__(self) -> None:
        # session key -> (the turn's token, its conversation id, its provider)
        self._held: dict[str, tuple[object, str, object]] = {}

    def hold(self, session_key: str, turn: object, inbound: TeamsInbound, provider: object) -> None:
        """Record that *turn* (an object unique to it) holds *session_key* now."""
        self._held[session_key] = (turn, inbound.conversation_id, provider)

    def release(self, session_key: str, turn: object) -> None:
        """Drop *turn*'s record. A later turn may have recorded its own: that one stays."""
        held = self._held.get(session_key)
        if held is not None and held[0] is turn:
            del self._held[session_key]

    def steers(self, session_key: str, inbound: TeamsInbound, provider: object) -> bool:
        """Whether *inbound* may be steered into the turn running on *session_key*.

        Only when the turn answers in the message's own conversation. A turn this
        dispatcher did not start records nothing, and a record whose provider is not
        the key's current one is left from a turn a reset replaced: on a unified key
        that turn may be anyone's, on any other key it is this conversation's.
        """
        held = self._held.get(session_key)
        if held is not None and held[2] is provider:
            return held[1] == inbound.conversation_id
        return channel_namespace_of(session_key) != DM_SCOPE_UNIFIED
