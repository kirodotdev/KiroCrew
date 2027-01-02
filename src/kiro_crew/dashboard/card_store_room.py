"""Room kept in the change card store for a card whose finished form is not saved yet.

A Bot's own goal change (:mod:`kiro_crew.dashboard.handlers.member_self_apply`) is written
before its finished card is, and that card holds its Undo. The store file has a size limit,
so the room the finished card needs is kept from before the goal changes until the card is
saved or refused.

* **A new proposal** that would take that room is refused before it changes anything
  (:meth:`StoreRoom.fits`).
* **What the owner does** to a card already there (Undo, Decline, Apply) is never refused
  here. ``OWNER_ROOM`` is kept free beside the finished card for it, every save is measured,
  and when the kept room is gone the goal change does not start (:attr:`StoreRoom.intact`).

Memory only, so a gateway that stops keeps nothing. With no room kept, no call here reads,
measures or refuses anything.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

#: Left free when room is kept, for what the owner does to other cards meanwhile: the
#: largest card (64 KiB) grows by at most three times its size when it is applied.
OWNER_ROOM = 256 * 1024
#: What the store file adds around one record: its MAC field and the separator.
_RECORD_EXTRA = 96


def _bytes(text: str) -> int:
    """The UTF-8 size of *text*. Text that UTF-8 cannot hold is measured too: the save is
    what refuses it."""
    return len(text.encode("utf-8", "surrogatepass"))


class StoreRoom:
    """The kept room of one :class:`~kiro_crew.dashboard.change_cards.CardStore`.

    Changed on the event loop only. :attr:`intact` is one flag, so the goal write's worker
    thread may read it.
    """

    def __init__(self) -> None:
        self._kept: dict[str, int] = {}
        #: Card id -> the change number whose save holds its finished form.
        self._finished: dict[str, int] = {}
        self._cap = 0
        #: The last measured size, and the change number it was measured at.
        self._size = 0
        self._size_seq = 0
        #: ``(change number, bytes)`` of each proposal the last measured size leaves out.
        self._added: list[tuple[int, int]] = []
        self._save_failed = False
        #: Whether all kept room is still there and the last save worked.
        self.intact = True

    def _taken(self) -> int:
        return self._size + sum(self._kept.values()) + sum(n for _seq, n in self._added)

    def _judge(self) -> None:
        self.intact = not self._save_failed and self._taken() <= self._cap

    def keep(self, card_id: str, *, size: int, seq: int, need: int, cap: int) -> bool:
        """Keep *need* bytes for *card_id* in a store of *size* bytes, or answer ``False``.

        *size* is every card in memory at change number *seq*, serialized with no await
        before this call.
        """
        if size + sum(self._kept.values()) + need + OWNER_ROOM > cap:
            return False
        self._kept[card_id] = need
        self._cap, self._size, self._size_seq, self._added = cap, size, seq, []
        self._judge()
        return True

    def release(self, card_id: str) -> None:
        """Give *card_id*'s room back. Nothing to do when it holds none."""
        self._kept.pop(card_id, None)
        self._finished.pop(card_id, None)
        self._judge()

    def finished(self, card_id: str, seq: int) -> None:
        """*card_id* is finished at change number *seq*: the save that holds it gives its
        room back."""
        if card_id in self._kept:
            self._finished[card_id] = seq

    def fits(self, rec: dict[str, Any], seq: int, pruned: dict[str, Any] | None = None) -> bool:
        """Whether the new card *rec*, change number *seq*, leaves the kept room free.

        *pruned* is the card that makes place for it when the store holds its most cards.
        """
        if not self._kept:
            return True
        cost = _bytes(json.dumps(rec, ensure_ascii=False)) + _RECORD_EXTRA
        if pruned is not None:
            cost = max(0, cost - _bytes(json.dumps(pruned, ensure_ascii=False)) - _RECORD_EXTRA)
        # A proposal that takes nothing more leaves the kept room as it is.
        if cost and self._taken() + cost + OWNER_ROOM > self._cap:
            return False
        self._added.append((seq, cost))
        return True

    async def write(
        self, write: Callable[[Path, str], None], path: Path, payload: str, seq: int
    ) -> None:
        """Run the store's *write* on a worker thread and measure what it saved."""
        try:
            await asyncio.to_thread(write, path, payload)
        except BaseException:
            # The finished card may not be saved either.
            self._save_failed = True
            self._judge()
            raise
        self._save_failed = False
        if self._kept:
            size = await asyncio.to_thread(_bytes, payload)
            # A save that began before the last measure knows less than it does.
            if seq >= self._size_seq:
                self._size, self._size_seq = size, seq
                self._added = [(at, n) for at, n in self._added if at > seq]
            for card_id in [cid for cid, at in self._finished.items() if at <= seq]:
                self.release(card_id)
        self._judge()
