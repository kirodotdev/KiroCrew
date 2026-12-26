"""The inbox's ``fetch(offset)`` for a chat app that pushes (a WebSocket feed).

A push platform does not wait for an ack, so the feed keeps every update it built
until the inbox has saved it. The inbox asks ``fetch(offset)`` only after saving
everything below *offset*, so that call is the save mark: updates below it are
dropped here.
"""

from __future__ import annotations

from typing import Any

import anyio

#: The longest ``fetch`` waits when nothing is new.
FETCH_WAIT_S = 20.0


class PushQueue:
    def __init__(self, last_update_id: int = 0):
        """*last_update_id* is the inbox's ``fetched``, so ids keep rising across a
        restart."""
        self.next_id = last_update_id + 1
        #: Built, not yet saved by the inbox. shortcut: no bound while every save
        #: fails (a full disk), so it grows at the senders' rate; bound it at
        #: admission when a full disk is seen in use.
        self.pending: list[dict[str, Any]] = []
        self._changed = anyio.Event()

    def add(self, message: dict[str, Any]) -> None:
        self.pending.append({"update_id": self.next_id, "message": message, "live": True})
        self.next_id += 1
        self._changed.set()

    async def fetch(self, offset: int) -> list[dict[str, Any]]:
        """Updates with ``update_id >= offset``; everything below it is saved."""
        self.pending = [u for u in self.pending if int(u["update_id"]) >= offset]
        if not self.pending:
            self._changed = anyio.Event()
            with anyio.move_on_after(FETCH_WAIT_S):
                await self._changed.wait()
        return list(self.pending)
