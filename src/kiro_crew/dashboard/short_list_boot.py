"""The rows the last gateway left, for the tabs the startup restore has yet to build.

:func:`last_rows` answers from the saved file (``short_list_store``) in one of two ways:

* **Nothing moved.** The transcripts' directory and the one of their turn state still have
  the identity the file recorded: no transcript was made, replaced or removed since, so no
  chat was closed, deleted or taken off the record, no turn began or ended, and every saved row
  stands. Three small file reads, whatever the number of chats.
* **Something moved.** Each row is held against its transcript's own identity in
  :class:`~kiro_crew.dashboard.boot_tabs.BootTabs`, and one that does not fit it is made
  again from the transcript's first line and its last few messages: the line is the read
  the restore makes for the tab, found by it in the log's metadata cache.

The first way is what puts the list on screen with the page. A start keeps the event loop
busy, and a worker thread waits for it after every file operation, so looking at each of
1,000 transcripts takes seconds of a start in which the work itself is a tenth of one.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Collection, Mapping
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Final, NamedTuple

from kiro_crew.dashboard import short_list_store as store
from kiro_crew.dashboard.short_list_store import Saved, SavedRow

if TYPE_CHECKING:
    from pathlib import Path

    from kiro_crew.dashboard.boot_tabs import BootTabs
    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.history import ConversationLog

logger = logging.getLogger(__name__)

#: How long a request waits for the open tabs to be read, ordered and stamped.
WAIT_FOR_TABS_S: Final = 6.0
#: The places in the restore budget that :func:`unmoved` leaves to tabs it cannot name:
#: the ones that were focused and visible come first however old they are.
_SEATED_FIRST: Final = 20
#: How many transcripts a first list is read from: more rows than a tall window shows, and as
#: many again for the pinned and the filed chats, which stand above them. Each costs a few
#: milliseconds, which the rest of the start waits for; the list a page asks for with its
#: socket has the others.
FIRST_ROWS: Final = 40


class LastRows(NamedTuple):
    """Rows by slot key, the newest chat first, whether every tab was accounted for, and
    whether the limit of the read left some out."""

    rows: dict[str, dict[str, Any]]
    whole: bool
    cut: bool = False


async def last_rows(
    state: DashboardState,
    log: ConversationLog,
    saved: Saved,
    listed: Collection[str],
    *,
    most: int | None = None,
    first: Collection[str] = (),
) -> LastRows | None:
    """The rows of the tabs the restore still owes, or ``None`` when it is not known in time
    which those are. *listed* grows on the loop with each tab a slot list has shown. *most* is
    how many transcripts may be read for them, the newest first, and how many more for the
    tabs in *first*; the others are left out."""
    shared = shared_crew_on()
    owed = state.restoring_open_slot_keys
    # circular import: boot_tabs -> chat_persistence -> state -> slots_push -> short_list
    from kiro_crew.dashboard import boot_tabs
    from kiro_crew.dashboard import chat_persistence as cp

    rows = await asyncio.to_thread(
        unmoved, log._dir, saved, owed, shared=shared, budget=cp.RESTORE_SLOT_BUDGET
    )
    if rows is not None:
        return rows

    tabs = await boot_tabs.boot_tabs_of(state, WAIT_FOR_TABS_S)
    if tabs is None:
        return None
    return await asyncio.to_thread(
        _held_against_transcripts, log, saved, tabs, shared, listed, most, first
    )


def shared_crew_on() -> bool:
    from kiro_crew.shared_crew.preview import preview_enabled

    return preview_enabled()


def in_use(row: dict[str, Any], shared: bool) -> dict[str, Any]:
    """*row* without who started the chat, unless Shared Crew is on to show it."""
    if not shared:
        row.pop("attribution", None)
    return row


def unmoved(
    sessions_dir: Path, saved: Saved, owed: Collection[str], *, shared: bool, budget: int
) -> LastRows | None:
    """The saved rows of *owed* while the transcripts' directory stands as it did, else
    ``None``. BLOCKING: ``directory_identity``, no transcript. *budget* is how many tabs the restore builds.
    """
    if saved.directory is None or store.directory_identity(sessions_dir) != saved.directory:
        return None
    told = {name: entry for name, entry in saved.rows.items() if name in owed}
    newest = sorted(told, key=lambda name: told[name].stamp or (0,), reverse=True)
    unsaved = len(owed) - len(told)
    # The restore's budget, as ``boot_tabs`` applies it, less every place a tab that has
    # no row here could take. A row left out comes with the live list instead.
    places = len(owed)
    if places > budget:
        places = budget - _SEATED_FIRST - unsaved
    rows: dict[str, dict[str, Any]] = {}
    whole = not unsaved
    for at, name in enumerate(newest):
        entry = told[name]
        if entry.stamp is None:
            continue
        if at < places or entry.row.get("pinned") or entry.row.get("folder_id"):
            rows[name] = in_use(dict(entry.row), shared)
        else:
            whole = False
    return LastRows(rows, whole)


def _held_against_transcripts(
    log: ConversationLog,
    saved: Saved,
    tabs: BootTabs,
    shared: bool,
    listed: Collection[str] = (),
    most: int | None = None,
    first: Collection[str] = (),
) -> LastRows:
    """A row for each tab the restore builds. BLOCKING: reads both ends of one transcript
    per tab whose saved row is missing or does not describe it, with a limit of *most* tabs
    in *first* and as many others.

    The restore builds the first tab first, so this starts at the last one it may read and
    leaves out those *listed* by the time it reaches them: they have their live row.
    """
    from kiro_crew.security.redaction_switch import always_scan

    rows: dict[str, dict[str, Any]] = {}
    to_read: list[tuple[str, SavedRow | None]] = []
    may_read = {True: most, False: most}
    cut = False
    for name in tabs.kept:
        stamp = tabs.stamps.get(name)
        if stamp is None or name in listed:
            continue
        held = saved.rows.get(name)
        if held is not None and held.stamp == stamp:
            rows[name] = in_use(dict(held.row), shared)
            continue
        left = may_read[name in first]
        if left is not None:
            if left <= 0:
                cut = True
                continue
            may_read[name in first] = left - 1
        to_read.append((name, None if held is None or held.stamp is None else held))
    whole = tabs.known and not cut
    with always_scan():
        for name, held in reversed(to_read):
            if name in listed:
                continue
            row, told = _row_from_line(log, tabs, name, held, shared)
            whole = whole and told
            if row is not None:
                rows[name] = row
    return LastRows({name: rows[name] for name in tabs.kept if name in rows}, whole, cut)


def shows_again(line: Mapping[str, Any]) -> bool:
    """Whether a chat with the first line *line* is one a start may show: open, and on the
    record. The slot of a channel conversation can say otherwise for a while."""
    return (
        bool(line)
        and not line.get("closed")
        and line.get("memory_mode", "persistent") == "persistent"
    )


def _row_from_line(
    log: ConversationLog,
    tabs: BootTabs,
    name: str,
    held: SavedRow | None,
    shared: bool,
) -> tuple[dict[str, Any] | None, bool]:
    """``(row, told)`` from the transcript's first line and its newest messages.

    No row for a tab the restore does not build. ``told`` is False for a chat that comes
    back without one: its line could not be read, or is off the record, or names a creator
    and no saved row says which list the chat belongs in. A crew worker shown among the
    person's chats would have to be taken away again.
    """
    # Function-local: the restore's own readers, which import the state module.
    from kiro_crew.dashboard import chat_persistence as cp
    from kiro_crew.dashboard.slot_persistence.metadata_codec import own_linked_session_key
    from kiro_crew.dashboard.state import NEW_SESSION_TITLE

    transcript = tabs.transcript_key(name)
    try:
        meta, readable = log.get_metadata_status(transcript)
        if not readable:
            return None, False
        if not meta or meta.get("closed") or cp._is_app_owned_channel_row(meta, transcript):
            return None, True
        if not shows_again(meta):
            return None, False
        if meta.get("created_by") and held is None:
            return None, False
        titled = isinstance(meta.get("title"), str) and bool(meta["title"])
        named: Any = SimpleNamespace(key=name)
        cp._rehydrate_slot_title(
            named, meta["title"] if titled else name, titled=titled, metadata=meta
        )
        mode = cp._restored_mode(meta.get("mode"))
        linked = own_linked_session_key(meta, transcript)
        remote = meta.get("executor") == "remote" and bool(meta.get("instance_id"))
        row: dict[str, Any] = {
            **{field: meta.get(field) for field in _LINE_FIELDS},
            "title": named.title if titled else NEW_SESSION_TITLE,
            "mode": mode,
            "surface": _surface(mode),
            "executor": "remote" if remote else "",
            "instance_id": meta.get("instance_id") if remote else "",
            "history_key": transcript,
            "linked_session_key": linked,
            "pinned": bool(meta.get("pinned")),
            "muted": bool(meta.get("muted")),
            "created": meta.get("created_at"),
            **_said(log, transcript, mode, created=meta.get("created_at")),
        }
        if held is not None:
            row.update({f: v for f, v in held.row.items() if f in store.LIST_STAMPS})
        elif _hidden_slack_row(name, cp.marks_channel(meta, name, linked)):
            row["slack_list_hidden"] = True
        if shared:
            from kiro_crew.shared_crew.attribution import public_attribution_from_meta

            row["attribution"] = public_attribution_from_meta(meta, key=name)
        return store.pick(row), True
    except Exception:
        logger.debug("No short row for open tab %s", name, exc_info=True)
        return None, False


#: How many of a transcript's newest messages are read first. They hold the last reply in
#: nearly every chat; one that ends in a long run of tool calls is read further back.
_NEWEST: Final = 8


def _said(log: ConversationLog, transcript: str, mode: str, *, created: object) -> dict[str, Any]:
    """What the end of the transcript puts on the row, as the live row will say it: the last
    message, when the chat last moved, and the message that makes it unread."""
    from kiro_crew.dashboard import chat_persistence as cp
    from kiro_crew.dashboard.state import summary_of

    for count in (_NEWEST, cp.LAZY_TAIL_ROWS):
        rows = cp._display_tail(log.read_messages_chained_tail(transcript, count), raw=True)
        summary = summary_of(rows)
        if (summary.last_msg and summary.last_reply_ts) or len(rows) < count:
            break
    if not rows:
        return {}
    unread = summary.last_reply_ts if mode == "member" else summary.last_unread_ts
    said = {
        "last_message": summary.last_msg,
        "last_turn_ts": summary.last_written_ts or created,
        "last_activity_ts": summary.last_activity_ts,
        "last_agent_ts": summary.last_agent_ts,
        "unread_ts": unread,
        "unread_failed": mode != "member" and summary.unread_failed,
        "messages": len(rows),
    }
    return {field: value for field, value in said.items() if value}


#: The fields a transcript's first line keeps under the row's own names.
_LINE_FIELDS: Final = (
    "agent",
    "agent_kind",
    "model",
    "reasoning_effort",
    "origin",
    "app",
    "folder_id",
    "tags",
    "color_index",
    "color_hex",
    "color_theme",
    "project",
    "created_by",
)


def _surface(mode: str) -> str:
    from kiro_crew.apps.hidden_sessions import listed_surface

    return listed_surface(mode)


def _hidden_slack_row(name: str, from_channel: bool) -> bool:
    from kiro_crew.dashboard.slack_session_list import is_slack_born_slot, slack_rows_listed

    born = is_slack_born_slot(SimpleNamespace(key=name, channel_origin=from_channel))
    return born and not slack_rows_listed()
