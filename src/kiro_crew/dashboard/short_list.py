"""``GET /api/chat/short-list``: every session as a short row, for a page's first moment.

The page asks for it from its first script, before its bundle loads, and draws the rows
until the socket's own list replaces them. A row holds what a session list draws and
nothing more (:data:`short_list_store.FIELDS`): no running state, no approval, no grant.

Each open tab's row comes from the first of these that has one:

* the tab's live slot: the last row the slot list sent for it (:func:`observe`), with the
  title, folder and pin the slot has now;
* while the startup restore still builds the tab (:func:`.owed_tabs.coming`): the row the
  last gateway left (:mod:`.short_list_boot`). These carry ``restoring``.

Only persistent chats are ever listed. A tab closed or deleted since the start, one whose
line says closed, and one past the restore budget has no row here.

:func:`save` keeps the rows for the next start. It runs on the periodic flush, which is
off the event loop, writes at most every :data:`SAVE_EVERY_S` unless a saved tab is gone,
and runs once more at shutdown. What it keeps is decided by each chat's own transcript as
well as its slot, because a channel conversation goes incognito in the channel, on its
transcript alone. :func:`forget` takes a permanently deleted chat out of the file at once.

Text is redacted in full for every reader, whatever the owner's switch says: the file
outlives the setting, and one body serves the owner and a Shared Crew teammate alike. The
socket's list replaces it with what each of them may read.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import threading
import time
import weakref
from collections import deque
from collections.abc import Collection, Iterable, Mapping
from typing import TYPE_CHECKING, Any, Final, NamedTuple

from aiohttp import web

from kiro_crew.dashboard import owed_tabs, short_list_boot
from kiro_crew.dashboard import short_list_store as store
from kiro_crew.dashboard.short_list_boot import LastRows
from kiro_crew.dashboard.short_list_store import DirectoryIdentity, Saved, SavedRow

if TYPE_CHECKING:
    from pathlib import Path

    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.history import ConversationLog

logger = logging.getLogger(__name__)

#: How often the periodic flush may rewrite the file while the same tabs are open.
SAVE_EVERY_S: Final = 30.0
#: How long a request waits after a start to learn which tabs the restore owes.
WAIT_FOR_OWED_S: Final = 2.0


class _Place(NamedTuple):
    """What a live slot says about its row right now: a rename, a move or a pin can reach
    every page as a one-row patch, with no slot list after it."""

    title: str
    folder_id: str
    pinned: bool

    def on(self, row: Mapping[str, Any]) -> dict[str, Any]:
        """*row* with these three fields in place of its own."""
        placed = store.pick(
            {"title": self.title, "folder_id": self.folder_id, "pinned": self.pinned}
        )
        return {**{k: v for k, v in row.items() if k not in _Place._fields}, **placed}


class _Row:
    """One tab's short row as the slot list sent it, and its redacted copy once made."""

    __slots__ = ("sent", "_shown")

    def __init__(self, sent: dict[str, Any]) -> None:
        self.sent = sent
        self._shown: dict[str, Any] | None = None

    def shown(self, clean: frozenset[str]) -> dict[str, Any]:
        """The row with its text redacted. Inside ``always_scan``, off the loop. *clean* is
        text the redaction is known to leave as it is."""
        if self._shown is None:
            self._shown = _redacted(self.sent, clean)
        return self._shown


class _Kept(NamedTuple):
    """What a tab's saved row was made from, so an unchanged tab is not looked at again."""

    row: _Row
    generation: object
    saved: SavedRow


class _Book:
    """One dashboard state's short rows.

    ``seen`` and ``lived`` are written on the loop, ``forgotten`` by one atomic call;
    everything else is touched only with ``lock`` held, off the loop.
    """

    def __init__(self) -> None:
        self.lock = threading.Lock()
        #: The newest slot list, until a due save or an answer cuts it down to short rows: a
        #: list that the next one replaces first is never looked at.
        self.seen: deque[list[dict[str, Any]]] = deque(maxlen=1)
        self.rows: dict[str, _Row] = {}
        self.kept: dict[str, _Kept] = {}
        #: The transcripts' directory when ``kept`` was made, if it was settled: while it
        #: stands, no line of theirs was replaced.
        self.looked: DirectoryIdentity | None = None
        #: What the file holds; ``None`` until it is read or written.
        self.saved: Saved | None = None
        #: The text of those rows: redaction gave it back, so it gives it back again.
        self.clean: frozenset[str] = frozenset()
        self.saved_at: float | None = None
        #: The read of the last gateway's rows, shared by every request that needs them. The
        #: first one can be short of the older chats; the one with all of them follows it.
        self.reading: asyncio.Task[LastRows | None] | None = None
        #: The tabs a list has shown while the restore runs: a saved row never stands in
        #: for one of them again.
        self.lived: set[str] = set()
        #: The transcript stems of permanently deleted chats.
        self.forgotten: set[str] = set()

    def hold(self, saved: Saved) -> Saved:
        """Take *saved* as what the file says. With the lock held."""
        self.saved = saved
        self.clean = frozenset(
            text
            for entry in saved.rows.values()
            for field in _TEXT
            if (text := entry.row.get(field))
        )
        return saved

    def on_disk(self, path: Path) -> Saved:
        """What the file says, read once. With the lock held, off the loop."""
        return self.hold(store.read(path, _rules())) if self.saved is None else self.saved


_BOOKS: weakref.WeakKeyDictionary[Any, _Book] = weakref.WeakKeyDictionary()


def _book_of(state: Any) -> _Book:
    try:
        return _BOOKS.setdefault(state, _Book())
    except TypeError:
        # A state that cannot be keyed (no hash, or no weak reference) keeps nothing.
        return _Book()


def observe(state: Any, rows: list[dict[str, Any]]) -> None:
    """Take the bare rows a slot-list pass just sent. On the loop; keeps a reference only."""
    book = _book_of(state)
    book.seen.append(rows)
    if getattr(state, "restoring_open_slot_keys", None):
        book.lived.update(str(row.get("key") or "") for row in rows)


# ── the file ──


def save(state: Any, *, force: bool = False) -> None:
    """Keep the open tabs' rows for the next start. BLOCKING; never raises.

    A no-op until the startup restore is through: until then the file is what the
    restore's own tabs are shown from, and the live slots are only some of them.
    """
    try:
        _save(state, force)
    except Exception:
        # The next flush tries again.
        logger.debug("Could not save the short session list", exc_info=True)


def _save(state: Any, force: bool) -> None:
    log = state.conversation_log
    if (
        not log
        or state.restoring_open_slots
        or getattr(state, "restoring_open_slot_keys", None)
        or not getattr(state, "open_slots_restored", False)
    ):
        return
    rules = _rules()
    if rules == "unknown":
        return
    book = _book_of(state)
    # What only the restore needed.
    book.reading = None
    book.lived = set()
    with book.lock:
        path = store.path_in(log._dir)
        saved = book.on_disk(path)
        now = time.monotonic()
        if book.saved_at is None:
            # The rest of the start comes first; a file this old is still the right one.
            book.saved_at = now
        gone = not saved.rows.keys() <= {name for name, _slot in _tabs(state)}
        if not (force or gone or now - book.saved_at >= SAVE_EVERY_S):
            return
        _cut_down(book)
        store.make_room(path)
        kept, directory = _collect(state, log, book, last=force)
        rows = {name: entry.saved for name, entry in kept.items()}
        # A directory that moved since the last write disproves that file by itself.
        if rows != saved.rows or directory not in (None, saved.directory):
            _replace(book, path, rules, Saved(rows, directory))
        book.kept = kept
        book.looked = directory
        book.saved_at = now


def _collect(
    state: Any, log: ConversationLog, book: _Book, *, last: bool
) -> tuple[dict[str, _Kept], DirectoryIdentity | None]:
    """Every open tab's row and, when it stood still meanwhile, the transcripts' directory.

    The directory is looked at before the tabs are, and again after the last of them, so a
    chat closed, deleted or taken off the record in between leaves no identity that would
    vouch for it. The *last* save of a gateway looks at every transcript, changed or not.
    """
    from kiro_crew.security.redaction_switch import always_scan

    before = store.directory_identity(log._dir)
    again = last or before is None or before != book.looked
    tabs = _tabs(state)
    kept: dict[str, _Kept] = {}
    with always_scan():
        for name, slot in tabs:
            entry = _keep(log, book, name, slot, again=again)
            if entry is not None:
                kept[name] = entry
    # A tab that went, or was made anew under its key, while the others were looked at.
    still = dict(_tabs(state))
    for name, slot in tabs:
        if still.get(name) is not slot:
            kept.pop(name, None)
    after = store.directory_identity(log._dir)
    if last and after is not None and after == before:
        # A chat used until the end was written a moment ago. No later save vouches for
        # these rows, and without that the next start looks at every transcript.
        wait_ns = store.settles_in_ns(after)
        if 0 < wait_ns <= store.SETTLED_NS:
            time.sleep(wait_ns / 1e9)
            after = store.directory_identity(log._dir)
    return kept, store.settled(before, after)


def _on_record(slot: Any) -> bool:
    """Whether *slot*'s chat is persistent, and not about to stop being so: a save can find
    its session incognito or temporary a moment before the slot follows."""
    from kiro_crew.dashboard.chat_persistence import pending_slot_memory_mode

    return getattr(slot, "memory_mode", "persistent") == "persistent" and (
        pending_slot_memory_mode(slot) in (None, "persistent")
    )


def _tabs(state: Any) -> list[tuple[str, Any]]:
    """The open tabs a start may show, as ``(slot key, slot)``. Any thread."""
    from kiro_crew.dashboard.dashboard_persistence import persistent_tabs

    return [(name, slot) for name, slot in persistent_tabs(state) if _on_record(slot)]


def _keep(log: ConversationLog, book: _Book, name: str, slot: Any, *, again: bool) -> _Kept | None:
    """The row to save for one open tab, or ``None``: no list has sent one, or its
    transcript's line says that no start shows the chat.

    *again* looks at the transcript even when neither the row nor the slot changed.
    """
    from kiro_crew.dashboard.chat_utils_slots import slot_history_key

    row = _row_now(book, name, _place_of(slot))
    if row is None:
        return None
    generation = getattr(slot, "_dirty_gen", None)
    held = book.kept.get(name)
    if not again and held is not None and held.row is row and held.generation == generation:
        return held
    key = slot_history_key(slot)
    # After the flush that ran first, so the identity is of the file as it is now, and
    # before the line: one written in between leaves an identity that does not fit.
    stamp = log.file_identity(key)
    if stamp is None:
        return _Kept(row, generation, SavedRow(None, {}))
    # A kept row's line was read at its stamp or later and a start shows the chat, and the
    # file with that identity has that line: only another file's is read.
    if held is None or held.saved.stamp != stamp:
        line, readable = log.get_metadata_status(key)
        if not readable or not short_list_boot.shows_again(line):
            return None
    return _Kept(row, generation, SavedRow(stamp, row.shown(book.clean)))


def _replace(book: _Book, path: Path, rules: str, saved: Saved) -> None:
    """Make *saved* what the file says. With the lock held; raises what the write raises,
    and then the next look at the file reads what it really holds."""
    book.saved = None
    store.write(path, rules, saved)
    book.hold(saved)


def forget(state: Any, keys: Iterable[str]) -> None:
    """Take permanently deleted chats out of the saved rows, now. BLOCKING; never raises.

    *keys* are any spellings of the chats: slot keys or transcript keys.
    """
    from kiro_crew.history_files import transcript_stems

    stems = {stem for key in keys for stem in transcript_stems(key)}
    book = _book_of(state)
    book.forgotten |= stems
    log = state.conversation_log
    if not log or not stems:
        return
    try:
        with book.lock:
            _take_out(book, store.path_in(log._dir), stems)
    except Exception:
        logger.warning("The short session list may still name a deleted chat", exc_info=True)


def _take_out(book: _Book, path: Path, stems: Collection[str]) -> None:
    """Rewrite the file at *path* without the chats in *stems*. With the lock held."""
    try:
        saved = book.on_disk(path)
        left = {n: e for n, e in saved.rows.items() if not _is_one_of(stems, n, e.row)}
        if left and len(left) == len(saved.rows):
            return
        if left:
            _replace(book, path, _rules(), Saved(left))
            return
    except Exception:
        logger.warning("Could not take a deleted chat out of the short list", exc_info=True)
    # Nothing to keep, a file no reader can use, or one that could not be written again:
    # its text goes with it, and the next save makes it anew.
    book.saved = None
    path.unlink(missing_ok=True)


def _is_one_of(stems: Collection[str], name: str, row: Mapping[str, Any]) -> bool:
    """Whether *name*'s row is a chat whose transcript is in *stems*: a tab's key alone does
    not name it for a chat that runs on another session, as a scheduled job's does."""
    from kiro_crew.history_files import transcript_stems

    own = (name, f"dashboard:{name}", str(row.get("history_key") or name))
    return any(stem in stems for key in own for stem in transcript_stems(key))


def _rules() -> str:
    from kiro_crew.history_index import loaded_rules_marker

    return loaded_rules_marker()


# ── the rows ──


def _cut_down(book: _Book) -> None:
    """Replace the newest full slot list by its short rows. With the lock held."""
    try:
        rows = book.seen.pop()
    except IndexError:
        return
    shared = short_list_boot.shared_crew_on()
    short: dict[str, _Row] = {}
    for full in rows:
        name = full.get("key")
        if not isinstance(name, str) or not name:
            continue
        sent = short_list_boot.in_use(store.pick(full), shared)
        held = book.rows.get(name)
        short[name] = held if held is not None and held.sent == sent else _Row(sent)
    book.rows = short


def _row_now(book: _Book, name: str, place: _Place) -> _Row | None:
    """*name*'s row with the live *place*, or ``None`` before a list sent one."""
    row = book.rows.get(name)
    if row is None:
        return None
    placed = place.on(row.sent)
    if placed != row.sent:
        row = book.rows[name] = _Row(placed)
    return row


def _place_of(slot: Any) -> _Place:
    return _Place(
        title=str(getattr(slot, "display_title", "") or ""),
        folder_id=str(getattr(slot, "folder_id", "") or ""),
        pinned=getattr(slot, "pinned", False) is True,
    )


#: The fields that hold what a person or an agent wrote.
_TEXT: Final = ("title", "last_message")


def _redacted(row: Mapping[str, Any], clean: frozenset[str]) -> dict[str, Any]:
    from kiro_crew.dashboard.chat_utils_display import _redact_for_display

    shown = dict(row)
    for field in _TEXT:
        if field in shown and shown[field] not in clean:
            shown[field] = _redact_for_display(shown[field])
    parent = shown.get("parent")
    if isinstance(parent, dict) and "title" in parent:
        shown["parent"] = {**parent, "title": _redact_for_display(parent["title"])}
    return shown


# ── the route ──


class _Listed(NamedTuple):
    """One row to send: where its text comes from, and what the live stores add to it."""

    name: str
    place: _Place | None
    saved: dict[str, Any] | None
    extra: dict[str, Any]


async def api_chat_short_list(request: web.Request) -> web.Response:
    """GET /api/chat/short-list: ``{v, rows, folders, foldersGeneration, partial}``.

    For a person's own dashboard only. An app token, a Bot and any other internal caller
    is told the route is not there: none of them shows a list before the live one, and
    what each may see is decided on live slots.
    """
    if request.get("app") != "" or request.get("internal_auth") is True:
        return web.json_response({"error": "not found", "code": "not_found"}, status=404)
    from kiro_crew.dashboard.handlers._shared import require_owner_for_dashboard_caller

    denied = await require_owner_for_dashboard_caller(request, "chat.short_list.read")
    if denied is not None:
        return denied
    from kiro_crew.dashboard.conditional_get import conditional_json_response

    state: DashboardState = request.app["state"]
    book = _book_of(state)
    left = await _last_rows(state, book)
    # No await from here to the end of ``_listed``: the rows, their places and the
    # folders they name are read as one.
    listed = _listed(state, book, left.rows)
    envelope = {
        "v": store.VERSION,
        "folders": [dict(folder) for folder in _folders(state)],
        "foldersGeneration": state.folders_generation(),
        "partial": not left.whole or _leaves_one_out(state),
        # The page asks once more when its socket is open.
        "more": left.cut,
    }
    body = await asyncio.to_thread(_body, book, listed, envelope)
    return await conditional_json_response(request, body)


async def _last_rows(state: DashboardState, book: _Book) -> LastRows:
    """The rows of the tabs the startup restore still owes; none once it has ended."""
    log = state.conversation_log
    known = state.owed_slot_keys_known
    if state.slot_list_rebuilding is True and not known.is_set():
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(known.wait(), WAIT_FOR_OWED_S)
        if not known.is_set():
            return LastRows({}, False)
    if not log:
        return LastRows({}, True)
    if not state.restoring_open_slot_keys:
        # With a registry nobody could read, the open chats are not known: they come back
        # one by one, and this list is short of them until then.
        from kiro_crew.dashboard import boot_tabs  # circular import, as in short_list_boot

        tabs = boot_tabs.landed(state)
        return LastRows({}, owed_tabs.over(state) or tabs is None or tabs.known)
    reading = _reading(state, log, book, most=short_list_boot.FIRST_ROWS)
    await asyncio.wait({reading})
    try:
        rows = reading.result()
    except Exception:
        logger.warning("Could not read the last gateway's session rows", exc_info=True)
        rows = None
    if rows is None:
        # Not known in time: the next request asks again.
        book.reading = None
        return LastRows({}, False)
    if rows.cut and book.reading is reading:
        book.reading = None
        _reading(state, log, book, most=None)
    return rows


def read_ahead(state: DashboardState) -> None:
    """Begin to read the rows the last gateway left, for a request that is sure to come: the
    page of a staged start asks again when its first list left chats out. On the loop."""
    log = state.conversation_log
    if log and state.restoring_open_slot_keys:
        _reading(state, log, _book_of(state), most=None)


def _reading(
    state: DashboardState, log: ConversationLog, book: _Book, *, most: int | None
) -> asyncio.Task[LastRows | None]:
    """The one read of those rows, begun now unless it has been: of *most* transcripts, or
    of every one. It serves every request that comes while it is the one, and goes on to its
    end when the one that asked first goes away."""
    if book.reading is None:
        book.reading = asyncio.create_task(
            _read_last_rows(state, log, book, most), name="short-list"
        )
        state._background_tasks.add(book.reading)
        book.reading.add_done_callback(state._background_tasks.discard)
    return book.reading


async def _read_last_rows(
    state: DashboardState, log: ConversationLog, book: _Book, most: int | None
) -> LastRows | None:
    path = store.path_in(log._dir)

    def on_disk() -> tuple[Saved, Collection[str]]:
        with book.lock:
            return book.on_disk(path), store.pinned_or_filed(path) if most is not None else ()

    saved, first = await asyncio.to_thread(on_disk)
    return await short_list_boot.last_rows(state, log, saved, book.lived, most=most, first=first)


def _folders(state: DashboardState) -> list[dict[str, Any]]:
    from kiro_crew.dashboard.state import _safe_folder_tree

    return _safe_folder_tree(getattr(state, "_folders", None))


def _listed(
    state: DashboardState, book: _Book, left: Mapping[str, dict[str, Any]]
) -> list[_Listed]:
    """Every row to send, in one synchronous read of the live state. On the loop."""
    from kiro_crew.dashboard.channel_slots import slot_closed_since
    from kiro_crew.dashboard.slot_read_state import read_state_of
    from kiro_crew.slack.code_channels.dashboard_view import code_channel_views

    pins = {name: at for at, name in enumerate(state._pinned_session_order)}
    manual = state.manual_session_order
    channels = code_channel_views()
    reads = read_state_of(state)
    epoch = reads.row_read_epoch()

    def extra(name: str, pinned: bool) -> dict[str, Any]:
        found = store.order_and_reads(
            pin_rank=pins.get(name) if pinned else None,
            manual_rank=manual.rank(name),
            read_epoch=epoch,
            last_read_ts=reads.row_read_ts(name),
        )
        if name in channels:
            found["code_channel"] = channels[name]
        return found

    listed: list[_Listed] = []
    for name, slot in _tabs(state):
        place = _place_of(slot)
        listed.append(_Listed(name, place, left.get(name), extra(name, place.pinned)))
    # The tabs this start still builds: none the restore found gone, and once the tabs
    # are known, none it leaves to Older Sessions.
    owed = frozenset(owed_tabs.coming(state))
    # A tab a list has shown and that is not live now was closed, deleted or let go.
    gone = book.lived | state._slots.keys()
    for name, row in left.items():
        if name not in owed or name in gone or slot_closed_since(state, name, 0.0):
            continue
        if book.forgotten and _is_one_of(book.forgotten, name, row):
            continue
        rank = extra(name, bool(row.get("pinned")))
        listed.append(_Listed(name, None, row, {**rank, "restoring": True}))
    return listed


def _leaves_one_out(state: DashboardState) -> bool:
    """Whether an open chat has no row here because it is off the record. Which one the
    answer does not say: the live list shows it to whoever may see it."""
    return not all(_on_record(slot) for slot in list(state._slots.values()))


def _body(book: _Book, listed: list[_Listed], envelope: dict[str, Any]) -> bytes:
    """The answer's JSON. BLOCKING: redacts the rows no earlier answer has shown."""
    from kiro_crew.security.redaction_switch import always_scan

    rows: list[dict[str, Any]] = []
    with book.lock, always_scan():
        _cut_down(book)
        for name, place, saved, extra in listed:
            shown = saved
            if place is not None:
                row = _row_now(book, name, place)
                if row is None and saved is not None:
                    # Built since the last list went out.
                    row = _Row(place.on(saved))
                shown = None if row is None else row.shown(book.clean)
            if shown is not None:
                rows.append({"key": name, **shown, **extra})
    return json.dumps({**envelope, "rows": rows}, separators=(",", ":")).encode()
