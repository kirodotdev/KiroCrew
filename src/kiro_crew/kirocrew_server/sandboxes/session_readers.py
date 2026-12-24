"""Whose turn it is: which attached clients a session's frames go to.

Several people may talk in one conversation (a shared folder's chat). What the agent
says in a turn goes to the chat that asked for it: another person's chat shows the turn
once it ended, from the shared transcript, and a runtime given the frames of a turn it
did not start would open one of its own and wait for an end that never comes.

A **reader** is a chat, not a connection: its member and the ``name``
(``contract.FIELD_NAME``) its relay gives itself, the same on every connection it makes.
A client that sends no name (a chat only its owner reaches) reads as
its member. So a relay that lost its connection in a turn gets the rest of that turn, and
the answer to its prompt, on the next one (:meth:`Readers.back`).

A chat that gave no name, on a lease no one else is attached to, is copied to every
client, which all are its owner's.
"""

from __future__ import annotations

from collections import deque
from typing import TYPE_CHECKING, Any, Optional

from kiro_crew.connected_servers import session_host_contract as contract

if TYPE_CHECKING:
    from kiro_crew.kirocrew_server.sandboxes.session_host import SessionHost, _Session

#: The answers kept for a named reader, given again when it is back.
_KEPT_ANSWERS = 16
#: What an agent says about itself rather than in a turn: everyone's to know.
_EVERYONES_UPDATES = ("available_commands_update", "current_mode_update", "config_option_update")
_EVERYONES_METHODS = (
    "_kiro.dev/agent/",
    "_kiro.dev/commands/",
    "_kiro.dev/mcp/",
    "_kiro/mcp/",
    "_kiro/tools/",
)


def is_everyones(msg: Any) -> bool:
    """Whether a harness notification states what the agent can do, not what it said."""
    if not isinstance(msg, dict):
        return False
    method = str(msg.get("method") or "")
    if method != "session/update":
        return method.startswith(_EVERYONES_METHODS)
    params = msg.get("params")
    update = params.get("update") if isinstance(params, dict) else None
    return isinstance(update, dict) and update.get("sessionUpdate") in _EVERYONES_UPDATES


class Readers:
    """The readers behind a host's clients."""

    def __init__(self, host: "SessionHost") -> None:
        self.host = host
        #: client id -> its reader, once it gave a name. Kept when the client leaves, for :meth:`back`.
        self.names: dict[str, str] = {}
        self._answers: dict[str, deque[dict[str, Any]]] = {}

    def note(self, client: str, member: str, frame: dict[str, Any]) -> None:
        name = frame.get(contract.FIELD_NAME)
        if isinstance(name, str) and 0 < len(name) <= contract.MAX_NAME_CHARS:
            self.names[client] = f"{member}/{name}"

    def of(self, client: str, member: str) -> str:
        return self.names.get(client, member)

    def turn_readers(self, session: "_Session") -> Optional[list[str]]:
        """The clients the running (else the last) turn is read by; ``None`` for every one."""
        turn = session.last_turn
        if turn is None:
            return None
        attached = {c: self.of(c, m) for c, m in self.host.clients.items()}
        if turn.reader == turn.member and session.spoke.union(attached.values()) <= {turn.reader}:
            return None
        found = {c for c, reader in attached.items() if reader == turn.reader}
        # Also while the host's own connection just came back and knows no client yet.
        found |= {c for c in (turn.client, *turn.asked) if c not in self.host.local.clients}
        return sorted(found)

    def missed(self, client: str, member: str, frame: dict[str, Any]) -> bool:
        """Whether a frame of the history is ``client``'s to read."""
        if is_everyones(frame.get("msg")):
            return True
        reader = frame.get("reader")
        if reader is None:
            # Said outside any turn: a chat of one person's.
            return client not in self.names
        return bool(reader == self.of(client, member))

    def keep_answer(self, frame: dict[str, Any]) -> None:
        """Keep the answer to a named client's request: its connection may be gone."""
        client, msg = frame.get("to"), frame.get("msg")
        if client not in self.names or not isinstance(msg, dict) or msg.get("method"):
            return
        self._answers.setdefault(self.names[client], deque(maxlen=_KEPT_ANSWERS)).append(frame)

    def back(self, client: str) -> list[dict[str, Any]]:
        """Put ``client`` in the place of its reader's earlier connections.

        Returns the answers they may have missed; the reader drops one it has had.
        """
        name = self.names.get(client)
        if name is None:
            return []
        old = {c for c, n in self.names.items() if n == name and c != client}
        for gone in old:
            del self.names[gone]

        def now(who: Any) -> Any:
            return client if who in old else who

        for session in self.host.sessions.values():
            session.last_client = now(session.last_client)
            session.queue = [(now(c), m, f) for c, m, f in session.queue]
            session.pending = {i: (now(c), n) for i, (c, n) in session.pending.items()}
            if session.last_turn is not None:
                session.last_turn.client = now(session.last_turn.client)
                session.last_turn.asked = {now(c) for c in session.last_turn.asked}
        return [{**frame, "to": client} for frame in self._answers.pop(name, ())]


__all__ = ["Readers", "is_everyones"]
