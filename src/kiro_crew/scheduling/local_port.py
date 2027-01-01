"""The in-process form of :class:`kiro_crew.scheduling.api.SchedulingPort`, over the
gateway's :class:`~kiro_crew.scheduling.chat_wakes.ChatWakes`.

It holds nothing of its own, so a caller makes one per call. An address is a chat's inbox
(``Conversation.inbox``); one that names no chat has no schedule.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kiro_crew.scheduling import api

if TYPE_CHECKING:
    from kiro_crew.scheduling.chat_wakes import ChatWakes, Conversation


class LocalScheduling:
    """:class:`~kiro_crew.scheduling.api.SchedulingPort` on *wakes*."""

    def __init__(self, wakes: ChatWakes) -> None:
        self._wakes = wakes

    @staticmethod
    def _chat(to: str) -> Conversation | None:
        from kiro_crew.scheduling.chat_wakes import conversation_in

        return conversation_in(to)

    async def delete(
        self, *, to: str, id: str, actor: str | None = None, source: str | None = None
    ) -> bool:
        chat = self._chat(to)
        if chat is None:
            return False
        # Unnamed, the store's audit names the schedule tool, as ``cancel`` does.
        audit = {"actor": actor, "source": source}
        return await self._wakes.cancel(
            chat, id, **{name: value for name, value in audit.items() if value is not None}
        )

    async def list_page(self, *, to: str, after: str | None = None) -> dict[str, Any]:
        chat = self._chat(to)
        rows = await self._wakes.list(chat) if chat is not None else []
        if after is not None:
            # shortcut: a page starts after *after*'s place in today's order, which a change
            # of a next time between two reads can move; a chat holds at most WAKES_MAX (20),
            # one page, so no caller reads a second. Page by id once one address holds more.
            ids = [row["id"] for row in rows]
            if after not in ids:
                raise api.Refused(api.NOT_FOUND, "after names no schedule of this address.")
            rows = rows[ids.index(after) + 1 :]
        kept = rows[: api.PAGE_ROWS]
        return {"rows": kept, "next": kept[-1]["id"] if len(rows) > api.PAGE_ROWS else None}
