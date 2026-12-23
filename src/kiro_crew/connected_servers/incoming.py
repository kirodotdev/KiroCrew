"""Bring the turns teammates ran in a shared chat into this computer's copy of it.

:mod:`.mirror` posts this computer's turns to a chat's folder session; this is
the other direction. While sharing is on, every :data:`POLL_SECONDS` each shared
folder a chat here is linked to (:mod:`.shares`) is asked for its sessions, and a
linked chat whose session has newer entries than it holds copies the ones other
chats posted: a teammate's prompts and the replies they got on the folder's
runner, or on their own computer. The rows carry ``meta.sharedEntry`` and
``meta.sharedBy``, so they show under the teammate's name, are never posted back
and never run again here.

* A chat with a turn running is left for a later pass, so rows never land inside
  a turn.
* A prompt whose reply is not posted yet waits for it: an unanswered prompt at
  the end of a chat reads as a turn of this chat that was cut short.
* The chat's own agent did not run those turns, so its next turn starts with them
  as background context (:meth:`IncomingTurns.admitted`), once.

The same pass keeps the chat's name and its session's the same (:mod:`.shared_titles`).

The marks are on the chat's link: ``seen``, the newest entry looked at, ``told``,
the newest its agent was handed, and ``joined``, the newest there when the chat was
opened on the session.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Any, Iterable, Optional

from kiro_crew.connected_servers import folder_client, mirror, shared_titles, shares
from kiro_crew.connected_servers.client import ServerRefused

logger = logging.getLogger(__name__)

#: How often the shared folders are asked for newer turns.
POLL_SECONDS = 15.0
#: The longest wait before a folder that would not answer is asked again.
MAX_RETRY_SECONDS = 300.0
#: How many shared folders are asked at once.
_AT_ONCE = 4
#: Who the background context names as its source.
CONTEXT_SOURCE = "shared chat"


def _shared_seq(row: dict[str, Any], session: str) -> int:
    """The entry number of a row copied from ``session``'s transcript, else 0.

    A chat shared again after it was stopped has a new session, numbered from 1; a
    row that does not name its session was copied before rows did.
    """
    meta = row.get("meta")
    if not isinstance(meta, dict):
        return 0
    if meta.get(mirror.SHARED_SESSION_META_KEY, session) != session:
        return 0
    seq = meta.get(mirror.SHARED_ENTRY_META_KEY)
    return seq if isinstance(seq, int) else 0


def _newest_shared(rows: Iterable[dict[str, Any]], session: str) -> int:
    return max((_shared_seq(row, session) for row in rows), default=0)


def _sessions_in(rows: Iterable[dict[str, Any]]) -> set[str]:
    """The folder sessions the window holds copied rows of."""
    metas = (row.get("meta") for row in rows)
    return {
        str(meta.get(mirror.SHARED_SESSION_META_KEY) or "")
        for meta in metas
        if isinstance(meta, dict) and mirror.SHARED_ENTRY_META_KEY in meta
    }


def answered(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The entries up to the last reply: prompts still waiting for theirs stay out."""
    last = max((i for i, e in enumerate(entries) if e.get("role") == "assistant"), default=-1)
    return entries[: last + 1]


async def join(
    state: Any,
    slot: Any,
    server_id: str,
    folder_id: str,
    session: str,
    rows: list[dict[str, Any]],
) -> None:
    """Make a chat the copy of the session it was opened on: ``rows``, then what follows.

    The link is what has later turns read into it (:meth:`IncomingTurns.pull`), so it
    is made on opening, also for a session nobody has spoken in yet.
    """
    key = str(slot.key)
    if rows:
        await add_rows(state, slot, rows)
    await asyncio.to_thread(shares.join_session, key, server_id, folder_id, session)
    newest = _newest_shared(rows, session)
    if newest:
        for mark in ("seen", "joined"):
            await asyncio.to_thread(shares.note_mark, key, session, mark, newest)


async def add_rows(state: Any, slot: Any, rows: list[dict[str, Any]]) -> None:
    """Add copied rows to a chat and save it.

    They are copies, not the person's own turns: never appended as a live send,
    which would name this gateway's owner as their author and answer an open
    question card.
    """
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop
    from kiro_crew.security import redact_credentials, redact_exfiltration_urls

    for row in rows:
        content = row["content"]
        if row["role"] != "user":
            content, _ = redact_exfiltration_urls(content)
            content, _ = redact_credentials(content)
        slot.append(row["role"], content, meta=row["meta"], broadcast=False)
    await save_slot_off_loop(state, slot)


def _takes_rows(state: Any, key: str, slot: Any) -> bool:
    return (
        state._slots.get(key) is slot
        and not slot.running
        and not getattr(slot, "is_closing", False)
        and not getattr(slot, "_swap_in_flight", False)
    )


def _keeps_shared(slot: Any) -> bool:
    """Whether anything of the chat may leave: an incognito or temporary one never does."""
    return getattr(slot, "memory_mode", "persistent") not in ("incognito", "temporary")


def context_text(rows: list[dict[str, Any]]) -> str:
    """The copied rows as background for this chat's agent, or ``""`` for none."""
    from kiro_crew.security import redact_credentials

    body = mirror.conversation_text(
        [
            {
                "role": row.get("role"),
                "text": row.get("content"),
                "by": {"name": row["meta"].get(mirror.SHARED_BY_META_KEY)},
            }
            for row in rows
        ]
    )
    if not body:
        return ""
    body, _ = redact_credentials(body)
    return (
        "People this chat is shared with continued it elsewhere, on a shared runner or "
        "on their own computers, where you could not see it. Files they changed there "
        "may not be on this computer:\n\n" + body
    )


class IncomingTurns:
    """Reads teammates' turns into the shared chats open in one gateway."""

    def __init__(self, state: Any) -> None:
        self._state = state
        #: Folder -> (monotonic time to ask again, the wait that led to it).
        self._retry: dict[tuple[str, str], tuple[float, float]] = {}
        #: (chat, session) -> the server's ``last_seq`` when its entries were last read.
        self._read_to: dict[tuple[str, str], int] = {}
        #: (chat, session) -> its ``told`` mark, for a chat whose link is not written yet.
        self._told: dict[tuple[str, str], int] = {}
        self._tasks: set["asyncio.Task[None]"] = set()
        self._polling: Optional["asyncio.Task[None]"] = None

    async def pull(self) -> int:
        """One pass over every shared chat open here; how many rows were added."""
        if mirror.gated():
            return 0
        await self._link_running()
        links = (await asyncio.to_thread(shares.links))["sessions"]
        folders: dict[tuple[str, str], list[tuple[str, dict[str, Any]]]] = {}
        for key, link in links.items():
            if key in self._state._slots:
                folders.setdefault((link["server"], link["folder"]), []).append((key, link))
        turn = asyncio.Semaphore(_AT_ONCE)

        async def one(where: tuple[str, str], chats: list[tuple[str, dict[str, Any]]]) -> int:
            async with turn:
                return await self._pull_folder(where[0], where[1], chats)

        found = await asyncio.gather(
            *(one(w, c) for w, c in folders.items()), return_exceptions=True
        )
        added = 0
        for where, result in zip(folders, found):
            if isinstance(result, BaseException):
                logger.warning("shared folder %s: turns not added", where[1], exc_info=result)
            else:
                added += result
        return added

    async def _link_running(self) -> None:
        """Link the chats in their first turn on a folder's runner to their session.

        Posting that turn links them too, but only once it ends, and the people the
        folder is shared with see the chat, by its name, from its start.
        """
        from kiro_crew.dashboard.chat_utils import effective_session_key

        for key, slot in list(self._state._slots.items()):
            if not slot.running or not _keeps_shared(slot):
                continue
            bound = await asyncio.to_thread(mirror.runner_target, effective_session_key(slot))
            if bound is not None:
                await asyncio.to_thread(shares.join_session, key, *bound)

    async def _pull_folder(
        self, server_id: str, folder_id: str, chats: list[tuple[str, dict[str, Any]]]
    ) -> int:
        where = (server_id, folder_id)
        due, waited = self._retry.get(where, (0.0, 0.0))
        if time.monotonic() < due:
            return 0
        added = 0
        try:
            reach = await mirror.reach_of(server_id)
            if reach is None:
                return 0
            sessions = {
                str(s.get("id") or ""): s
                for s in await folder_client.list_sessions(reach[0], reach[1], folder_id)
            }
            for key, link in chats:
                session = sessions.get(link["session"])
                if session is not None:
                    added += await self._pull_chat(key, link, int(session["last_seq"]), reach)
                    # The slot as it is after that wait, and a name needs no turn to end.
                    slot = self._state._slots.get(key)
                    if slot is not None and _keeps_shared(slot):
                        await shared_titles.sync(
                            self._state, slot, link, session.get("title"), reach
                        )
        except (ServerRefused, OSError, asyncio.TimeoutError) as exc:
            wait = min(max(POLL_SECONDS, waited * 2), MAX_RETRY_SECONDS)
            self._retry[where] = (time.monotonic() + wait, wait)
            logger.info("shared folder %s: turns not read: %s", folder_id, exc)
            return added
        self._retry.pop(where, None)
        return added

    async def _pull_chat(
        self, key: str, link: dict[str, Any], last_seq: int, reach: tuple[str, str]
    ) -> int:
        """Copy what others posted to the chat's session since; how many rows were added."""
        state = self._state
        slot = state._slots.get(key)
        session = str(link["session"])
        seen = shares.mark_of(link, "seen")
        if slot is None or not _takes_rows(state, key, slot):
            return 0
        if last_seq <= max(seen, self._read_to.get((key, session), 0)):
            return 0
        entries = await folder_client.list_all_entries(
            reach[0], reach[1], link["folder"], session, seen
        )
        # The wait may have let a turn start or the chat close: look again, and add
        # the rows with no wait in between.
        if not _takes_rows(state, key, slot):
            return 0
        ready = answered(entries)
        self._read_to[(key, session)] = last_seq
        if not ready:
            return 0
        # Rows a catch-up, or a pass cut off before its mark was written, already added.
        held = _newest_shared(slot.messages, session)
        rows = [
            row
            for row in mirror.catch_up_rows(ready, mirror.origin_of(key), session)
            if _shared_seq(row, session) > held and row["content"].strip()
        ]
        if rows:
            await add_rows(state, slot, rows)
            state.broadcast_ws(
                "chat_rows_added", {"slot": key, "ts": slot.messages[-1].get("ts", "")}
            )
            state.push_slots_update()
        newest = max(int(e.get("seq") or 0) for e in ready)
        await asyncio.to_thread(shares.note_mark, key, session, "seen", newest)
        return len(rows)

    # -- what the chat's own agent is told ---------------------------------------------------

    async def admitted(self, slot: Any, _row: Any) -> None:
        """Hand the turn being admitted the copied turns its agent has not been told of.

        An agent on the folder's runner ran, or was seeded with, everything there: it
        is told only of turns run on someone's computer since.
        """
        from kiro_crew.dashboard.chat_utils import effective_session_key

        if not _sessions_in(slot.messages) or mirror.gated():
            return
        key = str(slot.key)
        link = await asyncio.to_thread(shares.session_link, key)
        if link is None:
            return
        session = str(link["session"])
        told = max(shares.mark_of(link, "told"), self._told.get((key, session), 0))
        rows = [row for row in slot.messages if _shared_seq(row, session) > told]
        if not rows:
            return
        session_key = effective_session_key(slot)
        if await asyncio.to_thread(mirror.runner_target, session_key) is not None:
            # The runner's session is seeded with what was there when the chat joined.
            # Later turns may have missed the seed: saying one twice beats losing it.
            told = max(told, shares.mark_of(link, "joined"))
            rows = [
                r
                for r in rows
                if _shared_seq(r, session) > told
                and r["meta"].get(mirror.SHARED_RAN_META_KEY) != mirror.RAN_RUNNER
            ]
        text = context_text(rows)
        if text and not slot.append_pending_context(
            {
                "content": text,
                "source": CONTEXT_SOURCE,
                # Said in the open: the user reads these rows in the chat.
                "conversation": True,
                "ephemeral": True,
                "injectedAt": time.time(),
            }
        ):
            logger.info("shared chat %s: no room to tell its agent of teammates' turns", key)

    def retired(self, slot: Any) -> None:
        key = str(slot.key)
        for session in _sessions_in(slot.messages) - {""}:
            newest = _newest_shared(slot.messages, session)
            if newest <= self._told.get((key, session), 0):
                continue
            self._told[(key, session)] = newest
            task = asyncio.get_running_loop().create_task(
                asyncio.to_thread(shares.note_mark, key, session, "told", newest)
            )
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    # -- running -----------------------------------------------------------------------------

    async def _poll(self) -> None:
        while True:
            await asyncio.sleep(POLL_SECONDS)
            try:
                await self.pull()
            except Exception:
                logger.warning("shared chats: teammates' turns not read", exc_info=True)

    def start(self) -> None:
        """Start reading teammates' turns, and telling each chat's agent of them."""
        from kiro_crew.dashboard.chat_runner import register_turn_observer

        register_turn_observer(self.admitted, self.retired)
        self._polling = asyncio.get_running_loop().create_task(self._poll())

    async def stop(self) -> None:
        task, self._polling = self._polling, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


__all__ = ["IncomingTurns", "add_rows", "answered", "context_text", "join"]
