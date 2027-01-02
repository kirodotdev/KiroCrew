"""Which closed dashboard chat a Crew API chat id names, for the close and reopen routes
(``crew_api_chat_close``), the machine owner only, and whether one is an app's own
(:func:`closed_own`). No route lists the closed chats.

A closed chat is a saved transcript no open chat holds; a workflow's result tab that shows
the transcript is not that chat. A close marks its line ``closed``;
for such a line the open list's own rule is the only one, so every chat the open list
shows is found once it is closed. A line without the mark, of a chat a restart did not
open again or one saved before the mark existed, must also pass the stricter test of the
sidebar's Older sessions (``history_reads``), so an old chat can be missing.

That rule is :func:`crew_api_chat_rows.listed`, asked of a stand-in for the slot a reopen
would build from the transcript's metadata line (:func:`_stand_in`). So a chat the open
list would leave out is not found. A saved chat that could not be read is not found either,
and the answer then says that the id looked for may be that chat's: only its own id when its
first line is damaged and its file's name alone says which chat it is (:func:`_sure_key`),
else every id. The chat
of a single API turn carries no mark on its line, so its name tells it
(``remote_turn.is_one_turn``), until somebody opened it as a chat and closed it: a turn's own end
never marks its line ``closed``.

A transcript is found only when a reopened chat would keep it and its id: a dashboard
chat's own file, or the file its line's ``cron:`` or ``taskrunner:`` link names. A side
panel's or a task run's transcript is not. Nothing here writes.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
from collections.abc import Mapping
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, NamedTuple

from kiro_crew import remote_turn
from kiro_crew.dashboard import crew_api_chat_rows

if TYPE_CHECKING:
    from kiro_crew.dashboard.crew_api_chats import _Context

logger = logging.getLogger(__name__)

#: How many damaged chat files the log tells of before it stops, per start.
MAX_DAMAGED_TOLD = 100


class Identity(NamedTuple):
    """Which chat a transcript reopens as: its slot *name* and its *history_key*."""

    name: str
    history_key: str


class ClosedChat(NamedTuple):
    """One closed chat: its id, and what a reopen needs."""

    id: str
    #: The transcript's file name, as the session listing reports it.
    stem: str
    identity: Identity
    #: The line's ``created_at`` as written, the transcript's identity for a reopen.
    created_at: str | None
    #: Whether the line was marked ``closed``. A reopen clears the mark before its last check.
    marked: bool


def _identity(stem: str, meta: Mapping[str, Any]) -> Identity | None:
    """What *stem*'s transcript reopens as, or ``None`` when a reopen would not keep it."""
    from kiro_crew.dashboard.chat_utils import cron_tab_name
    from kiro_crew.dashboard.chat_utils_slots import _history_key_for
    from kiro_crew.dashboard.slot_persistence.metadata_codec import (
        own_cron_link,
        own_linked_session_key,
    )
    from kiro_crew.dashboard.state import _normalize_slot_key
    from kiro_crew.history import transcript_stem

    if cron := own_cron_link(meta, stem):
        return Identity(cron_tab_name(cron), cron)
    name = _normalize_slot_key(stem)
    if meta.get("linked_session_key"):
        link = own_linked_session_key(meta, stem)
        return Identity(name, link) if link else None
    key = _history_key_for(name)
    return Identity(name, key) if transcript_stem(key) == stem else None


def _sure_key(stem: str) -> str | None:
    """The history key of *stem*'s transcript when its name alone gives it, else ``None``.

    The rule of :func:`_identity` for a line with no link. A link counts only when it names
    the line's own file, and for a ``dashboard_`` file that is this same key. Not sure: an
    older build's name, one a tab name does not keep, and every cron, channel or other file,
    whose key is on the line."""
    from kiro_crew.dashboard.chat_utils_slots import _history_key_for, slot_transcript_key
    from kiro_crew.dashboard.state import _normalize_slot_key
    from kiro_crew.history import transcript_stem

    name = _normalize_slot_key(stem)
    key = _history_key_for(name)
    return key if transcript_stem(key) == stem and slot_transcript_key(name) == key else None


def _read_line(log: Any, stem: str) -> tuple[dict[str, Any], str]:
    """The metadata line of *stem*'s transcript and its ``METADATA_LINE_*`` state, read once.
    The log tells of a damaged file once, by its file number: a name can hold a secret."""
    from kiro_crew.history_metadata_line import METADATA_LINE_CORRUPT

    meta, line = log._read_metadata_state(stem)
    told = log._damaged_told
    if line == METADATA_LINE_CORRUPT and stem not in told and len(told) < MAX_DAMAGED_TOLD:
        told.add(stem)
        try:
            number: int | str = log._path(stem).stat().st_ino
        except OSError:
            number = "unknown"
        logger.warning(
            "The first line of a saved chat file is damaged and cannot be read "
            "(file number %s in %s; `ls -i` shows the numbers)",
            number,
            log._dir,
        )
        if len(told) == MAX_DAMAGED_TOLD:
            logger.warning("There may be more damaged chat files. This log tells of no more")
    return meta, line


def _stand_in(identity: Identity, meta: dict[str, Any]) -> tuple[dict[str, Any], Any]:
    """The row and the slot a reopen would build from the line *meta*, as far as
    :func:`crew_api_chat_rows.listed` reads them."""
    from kiro_crew.dashboard.slot_persistence.restore_inputs import (
        is_cron_link,
        is_task_review_link,
        marks_channel,
    )
    from kiro_crew.shared_crew.attribution import SLOT_ATTRIBUTION_ATTR
    from kiro_crew.shared_crew.contracts import SessionAttribution

    link = identity.history_key if meta.get("linked_session_key") else ""
    # As the reopen decides it (``resume_slot_from_history``): any other link is a channel's.
    unattended = is_cron_link(identity.history_key) or is_task_review_link(link)
    slot = SimpleNamespace(
        key=identity.name,
        _pending_memory_mode=None,
        _dashboard_card_exempt=not meta.get("closed") and remote_turn.is_one_turn(identity.name),
        channel_origin=not unattended and marks_channel(meta, identity.name, link),
        linked_session_key=identity.history_key if unattended else link,
    )
    setattr(slot, SLOT_ATTRIBUTION_ATTR, SessionAttribution.from_metadata(meta))
    row = {
        "key": identity.name,
        "history_key": identity.history_key,
        "memory_mode": meta.get("memory_mode", "persistent"),
        "app": meta.get("app"),
    }
    return row, slot


def listable(stem: str, meta: dict[str, Any], ctx: _Context) -> Identity | None:
    """The identity of the closed chat of *stem*'s line *meta*, or ``None`` when the
    open list would leave it out."""
    identity = _identity(stem, meta)
    if identity is None:
        return None
    row, slot = _stand_in(identity, meta)
    return (
        identity
        if crew_api_chat_rows.listed(row, slot, ctx.is_owner(), shared=ctx.shared)
        else None
    )


def _scan(
    log: Any, ctx: _Context, *, restoring: bool
) -> tuple[list[ClosedChat], frozenset[str] | None]:
    """Every listable saved chat, open or not, and the ids of those that could not be read:
    ``None`` when any id may be one. BLOCKING: reads each line."""
    from kiro_crew.dashboard.handlers.sessions import (
        _is_user_listed_row,
        user_hidden_modes,
    )
    from kiro_crew.history_metadata_line import METADATA_LINE_CORRUPT, METADATA_LINE_READABLE

    sources, complete = log.list_sessions_status()
    hidden = user_hidden_modes(sources)
    out: list[ClosedChat] = []
    unread: set[str] = set()
    for source in sources:
        stem = source.get("key")
        if not isinstance(stem, str):
            continue
        # Before any rule: a line that cannot be read must not be dropped by one.
        meta, line = _read_line(log, stem)
        if line != METADATA_LINE_READABLE:
            key = _sure_key(stem) if line == METADATA_LINE_CORRUPT else None
            if key is None:
                complete = False
            else:
                unread.add(crew_api_chat_rows.chat_id(ctx.key, key))
            continue
        if not meta:
            # Gone since the listing, or no metadata line: a reopen refuses it too.
            continue
        # The listing copies ``closed_at`` from a line marked ``closed`` alone.
        marked = "closed_at" in source
        closed = bool(meta.get("closed"))
        if restoring and not marked and not closed:
            # The start may still open it, whatever Older sessions shows.
            complete = complete and listable(stem, meta, ctx) is None
            continue
        # ``closed`` too: a close may have saved since the listing.
        if not (marked or closed) and (
            source.get("memory_mode") != "persistent"
            or not _is_user_listed_row(log, source, indexed=True, hidden=hidden)
        ):
            continue
        if marked and not closed:
            # Reopened since the listing was read.
            continue
        identity = listable(stem, meta, ctx)
        if identity is None:
            continue
        created_at = meta.get("created_at")
        out.append(
            ClosedChat(
                crew_api_chat_rows.chat_id(ctx.key, identity.history_key),
                stem,
                identity,
                created_at if isinstance(created_at, str) and created_at else None,
                closed,
            )
        )
    return out, frozenset(unread) if complete else None


async def closed_chats(state: Any, ctx: _Context) -> tuple[list[ClosedChat], frozenset[str] | None]:
    """The machine owner's closed chats, and the ids of the saved chats that could not be
    read, ``None`` when any id may be one."""
    from kiro_crew.dashboard.handlers.sessions import _open_row_test

    log = state.conversation_log
    if log is None:
        return [], None
    restoring = (
        getattr(state, "restoring_open_slots", False) is True
        or getattr(state, "slot_list_rebuilding", False) is True
    )
    found, unread = await asyncio.to_thread(_scan, log, ctx, restoring=restoring)
    # On the loop and after the read: a chat reopened during it is open, not closed.
    is_open = _open_row_test(
        state,
        [
            slot
            for slot in state._slots.values()
            if not crew_api_chat_rows.is_result_tab(slot.key, slot)
        ],
    )
    return [chat for chat in found if not is_open(chat.stem)], unread


async def find_closed(state: Any, chat: str, ctx: _Context) -> tuple[ClosedChat | None, bool]:
    """The closed chat whose id is *chat*, or ``None``, and whether every saved chat that id
    may name could be read. Only a ``None`` with that says there is no such chat."""
    chats, unread = await closed_chats(state, ctx)
    complete = unread is not None and not any(
        hmac.compare_digest(made.encode(), chat.encode()) for made in unread
    )
    for closed in chats:
        if hmac.compare_digest(closed.id.encode(), chat.encode()):
            return closed, complete
    return None, complete


async def closed_own(state: Any, chat: str, grant: str) -> bool:
    """Whether *chat* names a closed chat of an app's own that *grant* made
    (``crew_api_app_chats``). Reads only the saved chats whose name has its
    ``KEY_PREFIX``."""
    from kiro_crew.dashboard.crew_api_app_chats import KEY_PREFIX
    from kiro_crew.dashboard.crew_api_app_turn import LOCAL_GRANT_APP_PREFIX
    from kiro_crew.dashboard.token_secret import _get_secret

    log = getattr(state, "conversation_log", None)
    if log is None:
        return False
    claim = LOCAL_GRANT_APP_PREFIX + grant

    def scan() -> bool:
        key = crew_api_chat_rows.id_key(_get_secret())
        sources, _complete = log.list_sessions_status()
        found = False
        for source in sources:
            stem = source.get("key")
            if not isinstance(stem, str) or KEY_PREFIX not in stem:
                continue
            meta = log.get_metadata(stem)
            identity = _identity(stem, meta) if meta.get("closed") else None
            if identity is None or meta.get("app") != claim:
                continue
            made = crew_api_chat_rows.chat_id(key, identity.history_key)
            found = hmac.compare_digest(made.encode(), chat.encode()) or found
        return found

    return await asyncio.to_thread(scan)
