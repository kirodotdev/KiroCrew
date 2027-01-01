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

    async def put(
        self,
        *,
        id: str,
        to: str,
        when: dict[str, Any],
        text: str,
        follows: Any,
        agents: tuple[str, ...] = (),
        stop: float | None = None,
    ) -> dict[str, Any]:
        # shortcut: checked only against schedules still stored, so a retry after a
        # one-shot fired makes a new one; keep recent ids once a caller retries (step 8).
        chat = self._chat(to)
        if chat is None:
            raise api.Refused(api.BAD_ARGUMENTS, "to names no chat.")
        try:
            return await self._wakes.schedule(
                chat,
                text,
                when,
                follows=follows,
                pause_began=stop,
                agents_of=lambda _key: agents,
                job_id=id,
            )
        except api.Refused:
            raise
        except ValueError as exc:  # the engine's own check of the time rule
            raise api.Refused(api.BAD_SCHEDULE, str(exc)) from exc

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

    async def page(self, *, to: str, after: str | None = None) -> dict[str, Any]:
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

    async def ended(self, *, event_id: str, outcome: dict[str, Any]) -> None:
        await self._wakes.ended(event_id, outcome)

    async def forget(self, *, to: str) -> list[str]:
        return await self._wakes.forget(to)

    def version(self) -> int:
        return api.PORT_VERSION
