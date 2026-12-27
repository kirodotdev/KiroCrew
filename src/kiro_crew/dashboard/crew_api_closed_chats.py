"""Which closed dashboard chat a Crew API chat id names, for the close and reopen routes
(``crew_api_chat_close``), the machine owner only. No route lists the closed chats.

A closed chat is a saved transcript no open chat holds. A close marks its line ``closed``;
for such a line the open list's own rule is the only one, so every chat the open list
shows is found once it is closed. A line without the mark, of a chat a restart did not
open again or one saved before the mark existed, must also pass the stricter test of the
sidebar's Older sessions (``history_reads``), so an old chat can be missing.

That rule is :func:`crew_api_chat_rows.listed`, asked of a stand-in for the slot a reopen
would build from the transcript's metadata line (:func:`_stand_in`). So a chat the open
list would leave out is not found. A saved chat that could not be read is not found either,
and the answer then says it is not complete: the id looked for may be that chat's. The chat
of a single API turn carries no mark on its line, so its name tells it
(``remote_turn.is_one_turn``), until somebody opened it as a chat and closed it: a turn's own end
never marks its line ``closed``.

A transcript is found only when a reopened chat would keep it and its id: a dashboard
chat's own file, or the file its line's ``cron:`` or ``taskrunner:`` link names. A side
panel's or a task run's transcript is not. The listing keeps only the newer of a chat's own
file and an old ``dashboard_dashboard_<name>`` copy of it. When that is the copy, the chat's
own file still answers for the chat; a copy with no such file beside it is not found, since a
chat opened from it would not be saved. Nothing here writes.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import os
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, BinaryIO, NamedTuple

from kiro_crew import remote_turn
from kiro_crew.dashboard import crew_api_chat_rows
from kiro_crew.history_archive_text import rotated_segment_paths
from kiro_crew.history_files import path_present
from kiro_crew.history_threads import THREADS_DIR_NAME

if TYPE_CHECKING:
    from kiro_crew.dashboard.crew_api_chats import _Context

#: What a comparison of two files reads at a time.
_BLOCK_BYTES = 1024 * 1024

#: What a copy's first line may say in its own way: which file it is, its times and counts,
#: and the closed mark, which a reopen lifts.
_MAY_DIFFER = frozenset(
    {
        "_type",
        "closed",
        "closed_at",
        "closed_id",
        "created_at",
        "last_consolidated",
        "last_user_at",
        "rows_before_window",
        "tab_id",
        "title_refresh_mark",
        "updated_at",
    }
)

#: Folders that hold a small ``<stem>.json`` for a transcript: its reply threads, and what
#: changes on every turn.
_SIDE_FOLDERS = (THREADS_DIR_NAME, ".turn-state")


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
    #: The old copy the listing named in place of *stem*, else ``""``.
    copy: str = ""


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


def _scan(log: Any, ctx: _Context, *, restoring: bool) -> tuple[list[ClosedChat], bool]:
    """Every listable saved chat, open or not, and whether all of them could be read.
    BLOCKING: reads each line."""
    from kiro_crew.dashboard.handlers.sessions import _is_user_listed_row, user_hidden_modes
    from kiro_crew.history import ConversationLog

    sources, complete = log.list_sessions_status()
    hidden = user_hidden_modes(sources)
    out: list[ClosedChat] = []
    for source in sources:
        stem = source.get("key")
        if not isinstance(stem, str):
            continue
        # Before any rule: a line that cannot be read must not be dropped by one.
        meta, readable = log.get_metadata_status(stem)
        if not readable:
            complete = False
            continue
        copy, copy_meta = "", meta
        if (own := ConversationLog._canonical_key(stem)) != stem:
            # The start and a save use the chat's own file, so its line decides from here.
            copy, stem = stem, own
            meta, readable = log.get_metadata_status(own)
            complete = complete and readable
        if not meta:
            # Gone since the listing, or no metadata line: a reopen refuses it too.
            continue
        # The listing copies ``closed_at`` from a line marked ``closed`` alone.
        marked = "closed_at" in source and not copy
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
        if (
            identity is None
            or copy
            and listable(stem, {**copy_meta, "closed": closed}, ctx) != identity
        ):
            continue
        created_at = meta.get("created_at")
        out.append(
            ClosedChat(
                crew_api_chat_rows.chat_id(ctx.key, identity.history_key),
                stem,
                identity,
                created_at if isinstance(created_at, str) and created_at else None,
                closed,
                copy,
            )
        )
    return out, complete


def copy_that_may_hold_more(log: Any, closed: ClosedChat) -> str:
    """The name of an old copy of *closed* that may hold something a reopen from the chat's
    own file would hide, or ``""``. A chat can have several copies, of which the listing
    names one.

    Only a copy whose messages are the start of the chat's own file, byte for byte, and whose
    first line and side files add nothing, holds nothing more; the files are not compared
    further. A file that is gone by the end does not count: the reopen itself answers for
    that. BLOCKING; reads a file a piece at a time. Raises ``OSError`` when one cannot be
    read."""
    from kiro_crew.history import ConversationLog

    own = log._path(closed.stem)
    for name in sorted(os.listdir(log._dir)):
        stem = name.removesuffix(".jsonl")
        if stem in (name, closed.stem) or ConversationLog._canonical_key(stem) != closed.stem:
            continue
        copy = own.with_name(name)
        if _may_hold_more(log, closed, own, copy) and path_present(own) and path_present(copy):
            return stem
    return ""


def _may_hold_more(log: Any, closed: ClosedChat, own: Path, copy: Path) -> bool:
    beside = (log._dir / name / f"{copy.stem}.json" for name in _SIDE_FOLDERS)
    if rotated_segment_paths(log._dir, copy.stem) or any(path_present(path) for path in beside):
        return True
    try:
        with open(own, "rb") as mine, open(copy, "rb") as theirs:
            return _line_says_more(closed, mine.readline(), theirs.readline()) or not (
                _starts_with(mine, theirs)
            )
    except FileNotFoundError:
        if path_present(own) and path_present(copy):
            raise
        return False


def _line_says_more(closed: ClosedChat, own_line: bytes, copy_line: bytes) -> bool:
    """Whether the copy's first line has another value than the chat's own. A field the copy
    does not have does not count: an older line has fewer."""

    def value(line: Mapping[str, Any], name: str) -> Any:
        found = line.get(name)
        return None if found is False or found in ("", [], {}) else found

    try:
        own, said = json.loads(own_line), json.loads(copy_line)
    except ValueError:
        return True
    if not isinstance(said, dict) or said.get("_type") != "metadata":
        return True
    if said.get("linked_session_key") == closed.identity.history_key:
        # Its own chat.
        said.pop("linked_session_key", None)
    return any(value(said, name) != value(own, name) for name in said.keys() - _MAY_DIFFER)


def _starts_with(mine: BinaryIO, theirs: BinaryIO) -> bool:
    """Whether the rest of *mine* begins with every row of the rest of *theirs*, byte for
    byte. Reads no further than the first difference."""
    last = b"\n"
    while block := theirs.read(_BLOCK_BYTES):
        if mine.read(len(block)) != block:
            return False
        last = block
    # A row cut short could be the start of a longer one.
    return last.endswith(b"\n") or not mine.read(1)


async def closed_chats(state: Any, ctx: _Context) -> tuple[list[ClosedChat], bool]:
    """The machine owner's closed chats, and whether every saved chat could be read."""
    from kiro_crew.dashboard.handlers.sessions import _open_row_test

    log = state.conversation_log
    if log is None:
        return [], False
    restoring = (
        getattr(state, "restoring_open_slots", False) is True
        or getattr(state, "slot_list_rebuilding", False) is True
    )
    found, complete = await asyncio.to_thread(_scan, log, ctx, restoring=restoring)
    # On the loop and after the read: a chat reopened during it is open, not closed.
    is_open = _open_row_test(state)
    return [chat for chat in found if not is_open(chat.stem)], complete


async def find_closed(state: Any, chat: str, ctx: _Context) -> tuple[ClosedChat | None, bool]:
    """The closed chat whose id is *chat*, or ``None``, and whether every saved chat could be
    read. Only a ``None`` with every chat read says there is no such chat."""
    chats, complete = await closed_chats(state, ctx)
    for closed in chats:
        if hmac.compare_digest(closed.id.encode(), chat.encode()):
            return closed, complete
    return None, complete
