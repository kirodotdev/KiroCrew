"""One catalog row from one transcript: what ``list_sessions`` and the listing index share.

:func:`listing_row` stats a transcript, reads its metadata line and, for a session whose
metadata carries no title, the head of the file, and returns the row ``list_sessions``
lists for it plus what the caller needs to keep the row: the file's stat, whether a
later listing must retry the read, and whether the head proved the transcript holds a
message. The directory scan calls it once per file; ``history_listing_index`` calls it
for the files whose stamp moved.

:mod:`kiro_crew.history_search` re-exports every name defined here and is the import path
callers use. A patch of a name defined here through the facade reaches the readers here,
because the facade forwards the write to every member that binds the name
(:mod:`kiro_crew._facade_mirror`). A patch of ``open`` through the facade creates the
name here too, so it reaches the metadata read here, which also reads a cold untitled
transcript's head from its own handle, and the path head scan the facade passes in as
*scan_head*.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import math
import os
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, TYPE_CHECKING, Literal, NamedTuple

from kiro_crew import history_patience, history_state_line
from kiro_crew.history_search_query import logger, tiered_first_hit
from kiro_crew.mrkdwn_title import (
    is_slack_session_key,
    slack_title_text,
    stored_title_is_mrkdwn,
)
from kiro_crew.search_shown_text import WITHHELD, installed_text, shown_text
from kiro_crew.shared_crew.attribution import creator_of_public, public_attribution_from_meta
from kiro_crew.shared_crew.participants import other_participants_from_meta

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog

#: ``scan_head`` title for a head whose read raised an I/O error; never cached.
_UNREADABLE = object()
#: ``scan_head`` title for a head whose read raised anything else, such as a JSON line
#: that is not an object; never cached. It reads the same until the file changes.
_MALFORMED = object()
#: :func:`listing_row`'s marker for a head-cache lookup it has not made yet.
_NOT_LOOKED_UP = object()

#: Longest title the catalog derives from a session's first user message.
_FALLBACK_TITLE_CHARS = 80
#: How much of a Slack first message is read to make that title.
_FALLBACK_SCAN_CHARS = 2000


def _catalog_title(key: str, title: str, *, cut: bool) -> str:
    """*title* as the catalog lists it for session *key*.

    A Slack conversation's text is Slack mrkdwn, so its title is read as plain
    text first (``mrkdwn_title``) and only then, when *cut*, bounded: cutting
    first splits a ``<url|label>`` and leaves a raw half-link. Read on every
    listing rather than rewritten on disk, so a title persisted raw by an earlier
    build lists cleanly with no migration. Every other session's title is its
    own words and is only bounded.
    """
    if is_slack_session_key(key):
        # A first message can be long and is read on every listing: only a
        # bounded head can reach the cut, and a construct the bound opens is
        # read like any other cut-open one.
        title = slack_title_text(title[:_FALLBACK_SCAN_CHARS] if cut else title)
    return title[:_FALLBACK_TITLE_CHARS] if cut else title


def same_chat(log: "ConversationLog", row: dict) -> bool:
    """Whether the chat ranked as *row* is still the one under its key: a chat deleted and
    made again there has another creation time."""
    now = log.list_sessions(keys=(row["key"],))
    return bool(now) and now[0].get("created") == row.get("created")


def installed_snippet(log: "ConversationLog", key: str, tiers: list[list[str]]) -> str:
    """``_content_snippet`` under the rules an installed edition adds: cut from the whole
    matching message as the transcript holds it now. Withheld when the message there is
    not the one that matched: the chat may have been made again under the same key."""
    shown = WITHHELD
    with contextlib.suppress(OSError):
        places: list[int] = []
        found = tiered_first_hit(log._snippet_texts(key), tiers, places)
        if found is None:
            return ""
        raw = itertools.islice(log._iter_message_texts(key, raw=True), places[-1], None)
        if shown_text(message := next(raw, "")) == found[0]:
            shown = installed_text(message)
    # A message that hides the query's words shows its start.
    more = "\u2026" if len(shown) > _FALLBACK_TITLE_CHARS else ""
    start = shown[: _FALLBACK_TITLE_CHARS - len(more)] + more
    return log._catalog_projection._snippet_from([shown], tiers) or start


#: Session files whose stat or read failed with an I/O error other than ENOENT, already
#: warned about. One such file marks every listing incomplete, which keeps the
#: dashboard's unread drain held for the process lifetime, so the warning must
#: be visible; the listing runs every few seconds, so it is also logged only
#: once per path per process rather than on every pass.
_unreadable_session_files_warned: set[str] = set()
#: Listings run on executor threads, so the check and the add share one lock.
_unreadable_session_files_lock = threading.Lock()

#: The metadata-line fields a catalog row carries so a reader can tell a Crew Mode
#: root from a crew member without opening the file: the creator stamp, the agent's
#: namespace and the Crew Mode stamp (``crew_mode.saved_row_is_root``).
_CREW_CATALOG_FIELDS: tuple[str, ...] = ("created_by", "agent_kind", "crew_mode_agent")


class ListingRow(NamedTuple):
    """What :func:`listing_row` read from one transcript.

    ``status`` is ``"row"`` with a ``row``, or ``"gone"`` (absent), ``"unreadable"``
    (stat failed, or the file gives no answer) or ``"link"`` (a handoff alias, never
    listed) with ``row`` None.
    ``volatile`` is True when a read failed with an I/O error, which the next listing
    retries, so a caller that keeps rows must not keep this one past the next
    listing. ``reusable`` is False when any read raised, a metadata line that does
    not parse included, so the scan does not memoize a listing that holds the row.
    ``stat`` is the one stat the row was built after, for a row. ``has_messages`` is
    what :meth:`ConversationLog.has_messages` answers for the file this row was read
    from, when the reads that titled the row settled it, else None: a row titled by
    its metadata, a head of 21 lines holding only metadata, or a failed read.
    ``tab_id`` is the tab the metadata line names, ``""`` for none, and None when that
    line is empty or was not read: the row's memory mode is then a default, not a fact.
    ``unsearched`` is True while the row leaves the chat's state out, because its file was
    not searched for it yet (``history_state_line.Unsearched``). Such a row is not reusable,
    and whoever keeps it reads it again later and never saves it.
    """

    status: str
    row: dict | None
    volatile: bool
    stat: os.stat_result | None
    has_messages: bool | None
    reusable: bool
    tab_id: str | None = None
    unsearched: bool = False


def _project_crew_fields(meta: dict, line: dict) -> None:
    """Copy the non-empty :data:`_CREW_CATALOG_FIELDS` of metadata *line* onto catalog row *meta*."""
    for field in _CREW_CATALOG_FIELDS:
        value = line.get(field)
        if isinstance(value, str) and value:
            meta[field] = value


def _warn_unreadable_session_file(
    path: str, error: OSError | None, *, failed: Literal["stat'd", "read"] = "stat'd"
) -> None:
    """Warn once per path that *path* cannot be stat'd or, with ``failed="read"``, that a
    read of it failed with an I/O error. *error* is None when that read reported no
    exception (a head read by path). Only the path and the error are logged."""
    with _unreadable_session_files_lock:
        if path in _unreadable_session_files_warned:
            return
        _unreadable_session_files_warned.add(path)
    logger.warning(
        "Session file %s cannot be %s (%s); the session list is reported "
        "incomplete and unread dots stay held until it is readable or removed",
        path,
        failed,
        "I/O error" if error is None else error,
    )


def _epoch_seconds(value: object) -> float | None:
    """*value* as a finite number of epoch seconds, else None.

    A ``closed_at`` stamp is written as a number; anything else, such as an ISO
    string or a boolean, carries no close time a row can sort by.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        seconds = float(value)
    except (ValueError, OverflowError):
        return None
    return seconds if math.isfinite(seconds) else None


def _apply_metadata(meta: dict, line: dict, key: str) -> None:
    """Copy the fields of metadata *line* that a catalog row carries onto *meta*.

    ``closed_at`` is copied only while the line says ``closed``: a resume clears
    the flag, and the row of a session open again carries no close time.
    """
    if line.get("created_at"):
        meta["created"] = line["created_at"]
        # Writers stamp it in two zones: a dashboard chat's slot clock is UTC,
        # ``metadata_now_iso`` the host's local time. Readers order rows by the
        # text, which is chronological only within one offset, so the row lists
        # the instant in UTC. A stamp with no offset is read as the host's local
        # time, as ``transcript_sort_key`` reads one; text that does not parse
        # is listed as stored.
        try:
            created = datetime.fromisoformat(meta["created"])
            meta["created"] = created.astimezone(timezone.utc).isoformat()
        except (TypeError, ValueError, OverflowError, OSError):
            pass
    if line.get("title"):
        meta["title"] = line["title"]
    if line.get("agent"):
        meta["agent"] = line["agent"]
    meta["memory_mode"] = line.get("memory_mode", "persistent")
    if isinstance(line.get("mode"), str) and line["mode"]:
        meta["mode"] = line["mode"]
    if line.get("folder_id"):
        meta["folder_id"] = line["folder_id"]
    if line.get("pinned"):
        meta["pinned"] = True
    from kiro_crew.background_session_birth import recorded

    if recorded(key, line.get("created_at")):
        meta["background"] = True
    if line.get("closed"):
        closed_at = _epoch_seconds(line.get("closed_at"))
        if closed_at is not None:
            meta["closed_at"] = closed_at
    if isinstance(line.get("cron_run"), str) and line["cron_run"]:
        meta["cron_run"] = line["cron_run"]
    _project_crew_fields(meta, line)
    meta["attribution"] = public_attribution_from_meta(line, key=key)
    others = other_participants_from_meta(line, creator_of_public(meta["attribution"]).id)
    if others:
        meta["other_participants"] = others


def _parse_metadata_line(
    meta: dict, first_line: str, key: str, handle: IO[str], path: str
) -> dict | None:
    """Apply metadata line *first_line* to *meta*; the ``_meta_cache`` value, else None; may raise.

    *handle* is the open transcript *path*, for the state that a later line can hold.
    """
    if not first_line:
        return None
    d = json.loads(first_line)
    if d.get("_type") == "metadata":
        d = history_state_line.overlay_later(d, handle, Path(path))
        _apply_metadata(meta, d, key)
        return d
    if isinstance(d, dict):
        # A first line that is an object but not metadata reads as no metadata, the
        # same ``{}`` that ``_read_metadata`` caches for it, so the next listing
        # answers from the cache instead of the file.
        return {}
    return None


def _cached_head(
    log: "ConversationLog", key: str, identity: object, stat: os.stat_result
) -> tuple[object, bool | None] | None:
    """``(title, has_messages)`` for an untitled row from a current cache, else None.

    ``_msg_cache`` answers first, then ``_title_scan_cache``; a miss means the head
    must be read. The parse answers only from its first 20 rows, the count of
    message rows the head scan reads after a metadata line, so a parse kept from
    a full read lists the title a cold read lists when no head line was dropped
    from the parse.
    """
    msg_cached = log._msg_cache.get(key)
    if msg_cached and msg_cached[0] == identity and msg_cached[1] == log._cache_gen(key):
        # Every parsed message is a non-metadata record; an empty parse does not
        # prove an empty file, since an unparseable line is content too.
        # ``_scan_head_lines`` reads 21 lines: with a metadata line first, 20 message
        # rows. With none, a 21st row defers to the head scan below.
        # shortcut: the parse drops blank, torn, non-object and extra metadata
        # lines. The head scan counts blank, torn and metadata lines and stops at
        # a non-object one, so with such a line in the head the parse can title a
        # row a cold listing leaves under its key; exact only with each row's line
        # number kept in the parse.
        rows, head_rows = msg_cached[2], 20
        for m in rows[:head_rows]:
            if m.get("role") == "user" and m.get("content"):
                return _catalog_title(key, m["content"], cut=True), True
        if len(rows) <= head_rows:
            return None, (True if rows else None)
        # Past the head's rows, whether the head holds a title is the head scan's answer.
    scanned = log._title_scan_cache.get(key)
    if (
        scanned is not None
        and scanned[0] == (identity, stat.st_size)
        and scanned[1] == log._cache_gen(key)
    ):
        title, has_messages = scanned[2]
        return title, has_messages
    return None


def _has_user_content(log: object, row: dict, *, indexed: bool = False) -> bool:
    """True when *row* has something a reader could resume: a title or a message.

    The one test of a never-used session: Older Sessions lists only rows that pass
    it, and search neither matches nor weighs a row that fails it.

    ``list_sessions`` titles a session from its metadata or its first user
    message, and falls back to the key itself. A titled row is kept without a
    read, even when it has no messages: a title is a user signal. Only a row
    whose title IS its key pays for a check. *indexed* says the row came from
    ``list_sessions_indexed``: the listing index's answer is then used with no
    ``stat``, as current as the row itself.
    """
    key = row.get("key", "")
    if row.get("title", key) != key:
        return True
    try:
        answer = log.indexed_has_messages(key) if indexed else None  # type: ignore[attr-defined]
        if answer is not None:
            return bool(answer)
        return bool(log.listing_has_messages(key))  # type: ignore[attr-defined]
    except OSError:
        # Unreadable is not empty: never hide what could not be read.
        return True


def listing_row(
    log: "ConversationLog",
    path: str,
    key: str,
    entry: "os.DirEntry[str] | None",
    scan_head: Callable[[str], tuple[object, bool | None]],
    scan_head_lines: Callable[[IO[str]], tuple[object, bool | None]],
) -> ListingRow:
    """The :meth:`ConversationLog.list_sessions` row for the transcript at *path*.

    *entry* is the directory entry the caller already holds, or None. *scan_head*
    reads the head of an untitled transcript and returns ``(title, has_messages)``,
    the title being ``_UNREADABLE`` when the read raised an I/O error and
    ``_MALFORMED`` when it raised anything else. *scan_head_lines* answers the same
    from an open handle: when this call reads the metadata line from disk, it reads
    the head from that handle, so a cold read of an untitled transcript opens the
    file once. *scan_head* reads the head when the metadata came from the cache or
    the metadata open raised.
    """
    volatile = False
    reusable = True
    # Snapshot the invalidation generation BEFORE the stat: the first-line fill
    # records this stat's cache identity, and the generation independently proves
    # the stat -> read -> publish window stayed write-free for this process.
    gen = log._cache_gen(key)
    try:
        # Windows DirEntry.stat() reports st_ino as 0, so its cache identity would
        # never equal the one every other reader takes from path.stat(); there the
        # entry answers only is_symlink.
        stat = os.stat(path) if entry is None or os.name == "nt" else entry.stat()
    except FileNotFoundError:
        return ListingRow("gone", None, False, None, None, True)
    except OSError as exc:
        _warn_unreadable_session_file(path, exc)
        return ListingRow("unreadable", None, False, None, None, True)
    identity = log._cache_identity(stat)
    # Skip symlinks: these are handoff aliases pointing to the real session.
    if os.path.islink(path) if entry is None else entry.is_symlink():
        return ListingRow("link", None, False, None, None, True)
    meta: dict = {
        "key": key,
        # A size estimate, not a count: a row holding tool output runs far past 200
        # bytes. ``size_bytes`` is what a listing prints.
        "messages": max(1, int(stat.st_size / 200)),
        "size_bytes": stat.st_size,
        "modified": stat.st_mtime,
        "created": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
    }
    # The head scan's answer when it was read from the metadata line's open handle.
    head: tuple[object, bool | None] | None = None
    # The cached head answer, once looked up; _NOT_LOOKED_UP until then.
    cached_head: object = _NOT_LOOKED_UP
    cached_meta = log._meta_cache.get(key)
    # The metadata line the title came from, read for its ``title_origin``.
    title_line: dict = {}
    line_read = True
    if (
        cached_meta
        and cached_meta[0] == identity
        and cached_meta[1] == log._cache_gen(key)
        and not history_state_line.may_find(cached_meta[2], path)
    ):
        _apply_metadata(meta, cached_meta[2], key)
        title_line = cached_meta[2]
    else:
        # Read the first line for metadata and, for an untitled session whose head no
        # cache answers, the head from the same open handle.
        fill: dict | None = None
        try:
            with history_patience.asked(path) as ask, open(path, encoding="utf-8") as f:
                try:
                    first = f.readline().strip()
                    ask.heard_from(f)  # the search for a state line may be long
                    fill = _parse_metadata_line(meta, first, key, f, path)
                    # The metadata line the title came from, read for its ``title_origin``.
                    title_line = fill or {}
                except Exception as exc:
                    reusable = False
                    volatile = isinstance(exc, OSError)
                    if isinstance(exc, OSError):
                        _warn_unreadable_session_file(path, exc, failed="read")
                if "title" not in meta:
                    cached_head = _cached_head(log, key, identity, stat)
                    if cached_head is None:
                        head = scan_head_lines(f)
            if fill is not None:
                # After the handle closes: on Windows a writer cannot replace an open file.
                log._publish_if_current(
                    log._meta_cache, key, (identity, gen, fill), key=key, gen=gen
                )
        except FileNotFoundError:
            # Gone since its stat: skipped as the stat above skips a missing file.
            return ListingRow("gone", None, False, None, None, True)
        except history_patience.NoAnswer:
            # Not listed under a made-up title: a pass that met the silence itself
            # (``read_each``) has no row for it either.
            return ListingRow("unreadable", None, False, None, None, True)
        except Exception as exc:
            # Any failure keeps the scan's listing out of its memo. Only an I/O error
            # is retried by the next indexed listing: a line that does not parse reads
            # the same until the file changes, and a change moves its stamp or, from
            # this process, its generation.
            reusable = False
            volatile = volatile or isinstance(exc, OSError)
            if isinstance(exc, OSError):
                _warn_unreadable_session_file(path, exc, failed="read")
        line_read = fill is not None
    meta.setdefault("memory_mode", "persistent")
    if (
        "title" in meta
        and is_slack_session_key(key)
        and stored_title_is_mrkdwn(meta["title"], title_line.get("title_origin"))
    ):
        # A stored title may be one an earlier build wrote raw (often a
        # cut-open link): listed as plain text, nothing rewritten on disk. A
        # person's rename and a non-string title are listed as stored.
        meta["title"] = _catalog_title(key, meta["title"], cut=False)
    # A session with no readable metadata line predates attribution: it reads as the
    # owner's, unless its key is a messaging channel's (Unattributed).
    if "attribution" not in meta:
        meta["attribution"] = public_attribution_from_meta(None, key=key)
    has_messages: bool | None = None
    if "title" not in meta:
        # The first user message titles an untitled session.
        if cached_head is _NOT_LOOKED_UP:
            cached_head = _cached_head(log, key, identity, stat)
        if isinstance(cached_head, tuple):
            title, has_messages = cached_head
        else:
            title, has_messages = head if head is not None else scan_head(path)
            if title is _UNREADABLE and head is None:
                # The read by path raised: a file removed since its stat is gone, as the
                # stat above skips it; any other failure is a failed read, below.
                try:
                    os.stat(path)
                except FileNotFoundError:
                    return ListingRow("gone", None, False, None, None, True)
                except OSError:
                    pass
            if title is _UNREADABLE or title is _MALFORMED:
                # As for the metadata read above: kept out of the scan's memo, and
                # retried by the next indexed listing only after an I/O error.
                reusable = False
                volatile = volatile or title is _UNREADABLE
                if title is _UNREADABLE:
                    _warn_unreadable_session_file(path, None, failed="read")
                title = None
            else:
                # Guarded like the metadata fill above.
                log._publish_if_current(
                    log._title_scan_cache,
                    key,
                    ((identity, stat.st_size), gen, (title, has_messages)),
                    key=key,
                    gen=gen,
                )
        if title is not None:
            meta["title"] = title
    if "title" not in meta:
        meta["title"] = key
    tab = title_line.get("tab_id")
    tab_id = (tab if isinstance(tab, str) else "") if line_read else None
    unsearched = isinstance(title_line, history_state_line.Unsearched)
    reusable = reusable and not unsearched
    return ListingRow("row", meta, volatile, stat, has_messages, reusable, tab_id, unsearched)
