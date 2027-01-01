"""A long chat list's edits, told from the edited rows alone: Runtime Fabric behaviour.

A rename, a moved parent and a close reach the sidebar as a patch, with no slots
broadcast, so each asks the Crew API's chat list events for a comparison
(``crew_api_chat_list_events.observe_soon``). That comparison builds every row on the
loop, and a fleet's worker titles and closes took a quarter of it at 700 chats. Loaded
only with the Runtime Fabric switch on; over a list of ``_SLICED_PASS_MIN_ROWS`` chats or
more, and over any list while a whole one waits to be compared, an edit then queues one
line that compares what it touched and nothing else:

* a rename or a moved parent (:func:`tell_rows`): the edited chats' rows. A rename knows
  no parent, so the book's ``parent_id`` and ``conductor`` stand;
* a close (:func:`tell_closed`): the chats of the book no open slot has.

The line takes its place on the chain when the edit is made, so a chat's rename or move
reads before the turn that starts after it, and no line waits for one. Edits join the
line made last while it has not started. What a line here leaves out, such as the row of a
closed conductor's worker, comes with the next whole list: after a slots broadcast, and for
a shorter list as soon as its line is written.
"""

from __future__ import annotations

import asyncio
import logging
import weakref
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final

from kiro_crew import fabric_slots_push
from kiro_crew.dashboard import crew_api_chat_list_events as list_events
from kiro_crew.dashboard import crew_api_chat_turn_events as turn_events
from kiro_crew.dashboard.chat_utils_slots import slot_history_key
from kiro_crew.dashboard.crew_api_chat_list_fabric import ChatLines

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

#: The fields a row built without its parent does not know.
_OF_THE_PARENT: Final = ("parent_id", "conductor")


@dataclass
class _Edits:
    """What one queued line tells. Touched only on the loop until the line starts."""

    #: The edited chats' sidebar rows, and those of the parents they moved to, by slot key.
    rows: dict[str, dict[str, Any]] = field(default_factory=dict)
    parents: dict[str, dict[str, Any]] = field(default_factory=dict)
    slots: dict[str, Any] = field(default_factory=dict)
    #: The history keys of the open chats at the last close; ``None`` with no close.
    still_open: set[str] | None = None
    task: asyncio.Task[None] | None = None


#: By state, the line made last. It takes more edits until it starts.
_EDITS: weakref.WeakKeyDictionary[Any, _Edits] = weakref.WeakKeyDictionary()
_LINES: weakref.WeakKeyDictionary[Any, ChatLines] = weakref.WeakKeyDictionary()


def told_by_row(state: DashboardState) -> bool:
    """Whether *state*'s edits are told here: its list is long, or a whole list waits to be
    compared already and each edit would add one."""
    waiting = list_events._WAITING.get(state)
    if waiting is not None and waiting.items:
        return True
    return len(state._slots) >= fabric_slots_push._SLICED_PASS_MIN_ROWS


def tell_rows(state: DashboardState, patches: Iterable[Mapping[str, Any]]) -> None:
    """Tell the readers what changed in the row of each patch's ``key``. A patch that moved
    the chat also carries ``parent``. On the loop; never raises."""
    try:
        edits = _line(state)
        if edits is None:
            return
        sent = getattr(state, "_lineage_sent", None) or {}
        for patch in patches:
            key = patch["key"]
            slot = state._slots.get(key)
            if slot is None:
                continue
            row = {**edits.rows.get(key, {}), **state.serialize_slot(slot)}
            if "parent" in patch:
                parent = row["parent"] = patch["parent"]
                if key in sent:
                    row["crew_mode_root"] = sent[key].crew_stamps[1]
                above = parent.get("key") if isinstance(parent, Mapping) else None
                if above in state._slots:
                    edits.slots[above] = state._slots[above]
                    edits.parents[above] = state.serialize_slot(state._slots[above])
            edits.rows[key], edits.slots[key] = row, slot
            if edits.still_open is not None:  # opened since that close
                edits.still_open.add(slot_history_key(slot))
    except Exception as exc:  # noqa: BLE001 - a list event never fails its caller
        logger.warning("Crew API chat list edit not queued: %s", type(exc).__name__)


def tell_closed(state: DashboardState) -> None:
    """Tell the readers which chats are closed. While the chats of a start still come back
    nothing is: the first whole list tells it. On the loop; never raises."""
    try:
        if getattr(state, "slot_list_rebuilding", False) is True:
            return
        edits = _line(state)
        if edits is not None:
            edits.still_open = {slot_history_key(slot) for slot in state._slots.values()}
    except Exception as exc:  # noqa: BLE001 - a list event never fails its caller
        logger.warning("Crew API chat list close not queued: %s", type(exc).__name__)


def _line(state: DashboardState) -> _Edits | None:
    """The line this edit goes into: the one made last while nothing is queued after it,
    else a new one. ``None``: the edits are not told here, or the line has no place."""
    if state not in list_events._SERVED or list_events._loop() is None or not told_by_row(state):
        return None
    edits = _EDITS.get(state)
    if edits is not None and turn_events._NEWEST.get(state) is edits.task:
        return edits
    made = _Edits()
    # Looked up as it runs: a test replaces it.
    lines = ChatLines("chat list edit", lambda: turn_events._lose_unwritten())
    lines = _LINES.setdefault(state, lines)
    made.task = lines.put(state, lambda: _tell(state, made), on_loop=True)
    if made.task is None:
        return None
    _EDITS[state] = made
    return made


async def _tell(state: DashboardState, edits: _Edits) -> None:
    from kiro_crew.dashboard import tab_restore

    await tab_restore.until_jobs_may_start(state)
    if _EDITS.get(state) is edits:
        del _EDITS[state]  # an edit from here on takes a line of its own
    book, owner_id = list_events._book(state), str(getattr(state, "owner_id", "") or "")
    await list_events.stream_write(lambda: _write_edits(book, owner_id, edits))
    list_events.observe_soon(state)  # asks for nothing while :func:`told_by_row`


def _write_edits(book: list_events._Book, owner_id: str, edits: _Edits) -> None:
    """Compare *edits* with the book, write what changed and update the book. Blocks."""
    from kiro_crew.dashboard.crew_api_chat_rows import chat_id, id_key
    from kiro_crew.dashboard.token_secret import _get_secret

    if book.rows is None:  # the first list reports every chat
        return
    key = id_key(_get_secret())
    if edits.rows:
        rows = {**edits.parents, **edits.rows}
        built = list_events._build(owner_id, list(rows.values()), edits.slots)
        readers = list_events._readers()
        for row in edits.rows.values():
            chat = chat_id(key, str(row.get("history_key") or ""))
            now, before = built.get(chat), book.rows.get(chat)
            if now is None:  # the list leaves it out
                continue
            if before is None or chat in book.held:
                list_events._write_opened(book, readers, {chat: now})
                continue
            if "parent" not in row:
                now.update({name: before[name] for name in _OF_THE_PARENT})
            changed = list_events.changed_fields(before, now)
            if changed:
                list_events._write_updated(readers, chat, changed, now["status"])
                book.rows[chat] = now
    if edits.still_open is not None:
        still_open = {chat_id(key, name) for name in edits.still_open}
        closed = {chat: row for chat, row in book.rows.items() if chat not in still_open}
        if closed:  # with an empty list, a book of these chats alone closes each of them
            list_events._compare(list_events._Book(rows=dict(closed)), owner_id, [], {})
        for chat in closed:
            book.rows.pop(chat, None)
            book.held.discard(chat)
