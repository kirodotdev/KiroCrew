"""What the frames of a tool call ask, answered without a walk over the whole chat or a trip to
a worker thread that finds nothing: Runtime Fabric behaviour.

Each frame of a tool call asks which rows of the chat hold the call's id, which of them the
turn appended, and which tool rows still need a note of their backend session
(``chat_turn/tool_rows.py``, ``_note_turn_tool_rows``). Each question walks every row of the
chat, up to ``_MAX_SLOT_MESSAGES`` of them. The turn's table answers them, so a call costs
the same in a long chat as in a short one. Loaded only with the switch on.

No writer of the chat tells the table anything. It keeps the list of rows it was made from
and compares it with the chat's list at every question, which for the same row objects
compares pointers. It forgets the rows that left the front, as the row limit makes them, and
reads the chat on from the first row that is not in its place: new rows, and those of the turn
that moved up because a flushed reply took its chunk rows out or a queued message left. After
any other change, whoever made it, a new table is made from all rows. What the comparison
cannot show is a row whose role, ``ts``, call id or ``meta.mid`` changes while the chat holds
it: a row has these when it is appended, and every later patch of it keeps them.
"""

from __future__ import annotations

from collections import Counter, deque
from typing import Any, NamedTuple

from kiro_crew.dashboard.state import row_mid

#: The turn's attribute that holds its table, which so ends with the turn.
_TABLE = "_tool_rows_fabric"


class CallRows(NamedTuple):
    """Stands in for the slot where a walk over ``slot.messages`` wants one call's rows."""

    key: str
    messages: list[dict[str, Any]]


class _Table:
    """The tool rows of *turn*'s chat as it last read them. A row's place is its index in the
    chat plus the number of rows that have left the front since the table was made."""

    def __init__(self, turn: Any) -> None:
        self._before: frozenset[str] = turn._rows_before_turn
        self._seen: list[dict[str, Any]] = []
        #: Each tool row that holds a call id: its place, that id and the row's own.
        self._tools: deque[tuple[int, str, str | None]] = deque()
        #: How many of them have each row id: a note goes with the last one.
        self._held: Counter[str] = Counter()
        #: Since the last noting: the ids of the turn's own rows that came, and those of the
        #: rows that went. A row can have gone before the table was made, so at first that is
        #: every note there is.
        self._came: list[str] = []
        self._went: list[str] = list(getattr(turn.slot, "_tool_row_sessions", None) or ())
        self.gone = 0
        #: The places of each call id's rows, in transcript order.
        self.places: dict[str, list[int]] = {}
        #: The place after the newest row whose ``ts`` the chat held when the turn started.
        self.own_from = 0

    def follow(self, rows: list[dict[str, Any]]) -> bool:
        """Bring the table level with *rows*, the chat's list as it is now. False when a row from
        before the turn would have to be read again, or when a row changed above one that kept
        its place: the table is then of no use."""
        seen = self._seen
        if seen and rows and seen[0] is not rows[0]:
            left = next((i for i, row in enumerate(seen) if row is rows[0]), len(seen))
            del seen[:left]
            self.gone += left
            while self._tools and self._tools[0][0] < self.gone:
                self._forget(0)
        kept = min(len(seen), len(rows))
        while kept and seen[kept - 1] is not rows[kept - 1]:
            kept -= 1
        start = self.gone + kept
        if start < self.own_from:
            return False
        while self._tools and self._tools[-1][0] >= start:
            self._forget(-1)
        seen[kept:] = rows[kept:]
        if seen != rows:
            return False
        for place, row in enumerate(rows[kept:], start):
            earlier = str(row.get("ts") or "") in self._before
            if earlier:
                self.own_from = place + 1
            meta = row.get("meta") if row.get("role") == "tool" else None
            call = meta.get("tool_call_id") if isinstance(meta, dict) else None
            if not call or not isinstance(call, str):
                continue
            mid = row_mid(row)
            self._tools.append((place, call, mid))
            self.places.setdefault(call, []).append(place)
            if mid is not None:
                self._held[mid] += 1
                if not earlier:
                    self._came.append(mid)
        return True

    def _forget(self, end: int) -> None:
        """Take the first tool row (*end* is 0) or the last one (-1) out of the table."""
        _place, call, mid = self._tools[end]
        del self._tools[end], self.places[call][end]
        if not self.places[call]:
            del self.places[call]
        if mid is not None:
            self._held[mid] -= 1
            if not self._held[mid]:
                del self._held[mid]
                self._went.append(mid)

    def note(self, tag: str, notes: dict[str, str]) -> None:
        for mid in self._came:
            notes.setdefault(mid, tag)
        for mid in self._went:
            if mid not in self._held:
                notes.pop(mid, None)
        self._came, self._went = [], []


def _table_of(turn: Any) -> _Table:
    """The turn's table, level with its chat as it is now."""
    table, rows = vars(turn).get(_TABLE), turn.slot.messages
    if table is None or not table.follow(rows):
        table = vars(turn)[_TABLE] = _Table(turn)
        table.follow(rows)
    return table


def note(turn: Any, tag: str, notes: dict[str, str]) -> bool:
    """Note the session *tag* for the turn's rows that have no note, and drop the notes of rows
    the chat does not hold. False, with nothing done, for a turn that has made no call: it
    gets no table for the noting at its end."""
    if _TABLE not in vars(turn) and not getattr(turn, "_turn_tool_calls", True):
        return False
    _table_of(turn).note(tag, notes)
    return True


def rows_of_call(turn: Any, call: str) -> list[dict[str, Any]]:
    """The tool rows of the chat that hold the id *call*, in transcript order."""
    table, rows = _table_of(turn), turn.slot.messages
    return [rows[place - table.gone] for place in table.places.get(call, ())]


def call_rows(turn: Any, call: str) -> Any:
    """:func:`rows_of_call`, for a walk that reads them off a slot."""
    return CallRows(turn.slot.key, rows_of_call(turn, call))


def own_rows(turn: Any, call: str) -> list[dict[str, Any]]:
    """The tool rows of this turn that hold the id *call*, the newest first."""
    table, rows = _table_of(turn), turn.slot.messages
    places = [place for place in table.places.get(call, ()) if place >= table.own_from]
    return [rows[place - table.gone] for place in reversed(places)]


def head_without_chunks(slot: Any, end: int) -> list[dict[str, Any]]:
    """The first *end* rows of the chat without its chunk rows, for ``_flush_segment``.

    No row above the turn's last reply row is one: whoever writes a reply row takes every chunk
    row out first, and a new one comes at the chat's end. So only the rows below that reply row
    are read, and all of them in a turn that has none."""
    rows, mids = slot.messages, getattr(slot, "_turn_reply_mids", None) or []
    start = end if mids else 0
    while start and row_mid(rows[start - 1]) != mids[-1]:
        start -= 1
    return rows[:start] + [row for row in rows[start:end] if row.get("role") != "chunk"]


def writes_no_file(event: Any) -> bool:
    """Whether the arguments of the call in *event* name no file it writes: the call then has no
    snapshot, and ``_snapshot_tool_writes`` needs no worker thread to find that out.

    A write is kiro-cli's (a ``command`` that writes or, where there is none, a text to replace
    or a diff), another harness's (main's two readers know their arguments), or an edit that
    sends its patch as bare text. Only the arguments are read, never the disk."""
    from kiro_crew.dashboard import chat_runner

    runner: Any = chat_runner  # it binds the names of its owners as it loads
    params = event.raw_tool_params
    if not isinstance(params, dict):
        return bool(event.tool_kind != "edit")
    command = params.get("command")
    if isinstance(command, str) and command in runner._WRITE_COMMANDS:
        return False
    return not (
        event.diff_path
        or "oldStr" in params
        or runner._harness_write_path(params)
        or runner._patch_param_paths(params)
    )
