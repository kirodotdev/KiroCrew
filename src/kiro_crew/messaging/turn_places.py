"""Which place (room, chat, conversation) the turn holding each session answers in.

A message steered into a running turn is answered where that turn answers. Under
``messaging.dm_scope = "unified"`` every allow-listed person's DM shares one session key, so
the running turn can be another person's: a message from a different place must take the
queue path and run as its sender's own turn. A channel dispatcher records the place and
provider here once a turn holds the session, removes the record when that turn ends, and
asks :meth:`TurnPlaces.steers` before it steers. The same rule as Discord's
``_turn_channels`` and Telegram's ``_turn_chats``; Teams keys it by conversation id,
Webex by room id and Feishu by the DM's open_id or the group's chat_id.

Record it once the turn HOLDS the session (a ``bind_provider`` hook), not from the
renderer: that is built before the acquire, so a turn still waiting for the key has one too.
The pipeline gives the session back before the dispatcher's own cleanup runs, so a record
outlives its turn for a moment, long enough for another channel's turn to take the same key
and provider. So the turn's token is a callable saying whether that turn is still answering
(its renderer started and not finished), and a record whose turn is not counts as none.
"""

from __future__ import annotations

from collections.abc import Callable

from kiro_crew.messaging.link import DM_SCOPE_UNIFIED, channel_namespace_of


class TurnPlaces:
    """The place and provider of the turn that holds each session key."""

    def __init__(self) -> None:
        # session key -> (the turn's token, its place, its provider)
        self._held: dict[str, tuple[Callable[[], bool], str, object]] = {}

    def hold(
        self, session_key: str, turn: Callable[[], bool], place: str, provider: object
    ) -> None:
        """Record that *turn* holds *session_key* now.

        *turn* is unique to that turn, and calling it says whether it is still answering.
        """
        self._held[session_key] = (turn, place, provider)

    def release(self, session_key: str, turn: Callable[[], bool]) -> None:
        """Drop *turn*'s record. A later turn may have recorded its own: that one stays."""
        held = self._held.get(session_key)
        if held is not None and held[0] is turn:
            del self._held[session_key]

    def steers(self, session_key: str, place: str, provider: object) -> bool:
        """Whether a message from *place* may be steered into the turn on *session_key*.

        Only when the turn answers in the message's own place. A turn this dispatcher did
        not start records nothing; a record whose turn has stopped answering is left from
        a turn that gave the session back; a record whose provider is not the key's
        current one is left from a turn a reset replaced. On a unified key the running
        turn may then be anyone's; on any other key it is this place's.
        """
        held = self._held.get(session_key)
        if held is not None and held[2] is provider and held[0]():
            return held[1] == place
        return channel_namespace_of(session_key) != DM_SCOPE_UNIFIED
