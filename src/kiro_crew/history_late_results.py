"""A tool call's result saved on a later row of the same chat, and put back when it is read.

A slow tool's row reaches the file while the call still runs. Changing that row later means
writing the whole file, so a save adds what the row gained to the next new row instead, as
``meta.crew_tool.late``: ``[{"mid": <the tool row's id>, "meta": {<the keys it gained>}}]``.
Every reader of whole rows puts it back on the tool row through this module. A reply saved
at a tool call without its last word gets that word the same way.

Only an ordinary result goes this way. :func:`fitted` says which one is, for the save that
would write it and for every read: what does not pass is written whole, and is not put back.

A rotation puts each result on its own row before it cuts (:func:`settled`), so a row this
release archives is whole. An earlier release cuts without that: a row in its archive may have
its result on a later row there, or in the live file, and the readers of the archive look there.

The key sits inside ``crew_tool`` because each way out of the gateway, in this release and
in the ones before it, already leaves that key off (``dashboard/crew_tool_data.py``). A row
that carries results keeps them when it is read, so they are still there when it is saved.

``dashboard/late_results.py`` decides what a save may write this way.
"""

from __future__ import annotations

import functools
import hashlib
import io
import json
import os
import re
from collections import deque
from collections.abc import Generator, Iterable, Iterator
from contextlib import closing
from itertools import islice
from pathlib import Path
from typing import Any, BinaryIO, NamedTuple

from kiro_crew import history_patience, history_state_line
from kiro_crew.history_cache import _LRUCache
from kiro_crew.jsonl_util import RECORD_CAP, bounded_records

#: ``crew_tool_data.META_KEY``, which this module cannot import (the dashboard imports it).
TOOL_KEY = "crew_tool"
LATE_KEY = "late"
#: Among the keys a row gained: ``{"role", "at", "text"}``, its new text from character *at*
#: on. A call's title can come after its row, and a reply's last word after the tool call.
#: ``"was"`` is the saved title that a new one replaced.
TEXT_KEY = "row_text"
#: Every line that carries a result holds this, however its JSON is spaced or ordered. Inside
#: a string value its quotes would be escaped. A line that holds it is parsed to be sure.
MARK = b'"late"'
#: The ids a result may name: letters that no JSON writer escapes. The gateway makes them
#: itself (``history_schema.mint_row_mid``, 18 characters), whatever the engine calls the tool.
#: 64 is what the crew log keeps of one.
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_NAMED = re.compile(r'"mid"\s*:\s*"([A-Za-z0-9_-]+)"')


def _meta(row: Any) -> dict[str, Any]:
    meta = row.get("meta") if isinstance(row, dict) else None
    return meta if isinstance(meta, dict) else {}


def _sound(gained: Any) -> bool:
    """Whether *gained* can be put on a row. A file that was brought in can hold anything."""
    if not isinstance(gained, dict) or not isinstance(gained.get(TOOL_KEY, {}), dict):
        return False
    if TEXT_KEY not in gained:
        return True
    text = gained[TEXT_KEY]
    if not isinstance(text, dict) or not isinstance(text.get("text"), str):
        return False
    at = text.get("at")
    return type(at) is int and at >= 0 and isinstance(text.get("was", ""), str)


def _items(row: Any) -> list[tuple[str, dict[str, Any]]]:
    """``(id, what that row gained)`` of each entry of *row*'s list, in its order. The id is
    empty for a record of the row itself (:func:`_with_gains`)."""
    tool = _meta(row).get(TOOL_KEY)
    late = tool.get(LATE_KEY) if isinstance(tool, dict) else None
    found = []
    for item in late if isinstance(late, list) else ():
        mid = item.get("mid") if isinstance(item, dict) else None
        gained = item.get("meta") if isinstance(item, dict) else None
        if isinstance(mid, str) and isinstance(gained, dict) and _sound(gained):
            found.append((mid, gained))
    return found


def carried(row: Any) -> dict[str, dict[str, Any]]:
    """The results *row* carries for rows before it: what each tool row gained, by its id."""
    found: dict[str, dict[str, Any]] = {}
    for mid, gained in _items(row):
        if _ID.fullmatch(mid):
            found[mid] = joined(found.get(mid), gained)
    return found


def without_carried(meta: dict[str, Any]) -> dict[str, Any]:
    """*meta* without the results it carries; the same object when it carries none."""
    tool = meta.get(TOOL_KEY)
    if not isinstance(tool, dict) or LATE_KEY not in tool:
        return meta
    own = {key: value for key, value in tool.items() if key != LATE_KEY}
    if own:
        return {**meta, TOOL_KEY: own}  # in its place among the keys
    return {key: value for key, value in meta.items() if key != TOOL_KEY}


def _listing(row: dict[str, Any], items: list[tuple[str, dict[str, Any]]]) -> dict[str, Any]:
    """A copy of *row* whose list is *items* and nothing else."""
    meta = without_carried(_meta(row))
    if items:
        tool = meta.get(TOOL_KEY)
        late = [{"mid": mid, "meta": gained} for mid, gained in items]
        meta = {**meta, TOOL_KEY: {**(tool if isinstance(tool, dict) else {}), LATE_KEY: late}}
    return {**row, "meta": meta}


def _own_items(row: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    return [item for item in _items(row) if not item[0]]


def carrying(row: dict[str, Any], results: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """A copy of *row* that carries *results* for other rows, and nothing it carried before."""
    return _listing(row, [*_own_items(row), *results.items()])


def without_own_record(row: dict[str, Any]) -> dict[str, Any]:
    """*row* as a whole save writes it: without the record of itself a rotation left on it."""
    return _listing(row, list(carried(row).items())) if _own_items(row) else row


def joined(older: dict[str, Any] | None, newer: dict[str, Any]) -> dict[str, Any]:
    """*older* with the keys of *newer* over it. What a row carries itself is kept."""
    both = {**(older or {}), **newer}
    held = (older or {}).get(TOOL_KEY)
    if TOOL_KEY in newer and isinstance(held, dict) and LATE_KEY in held:
        both[TOOL_KEY] = {**newer[TOOL_KEY], LATE_KEY: held[LATE_KEY]}
    was, now = (older or {}).get(TEXT_KEY), newer.get(TEXT_KEY)
    if isinstance(was, dict) and isinstance(now, dict):
        # The newer text starts where the row's text ended with the older one.
        kept = max(0, (now.get("at") or 0) - (was.get("at") or 0))
        if kept:
            text = str(was.get("text") or "")[:kept] + str(now.get("text") or "")
            both[TEXT_KEY] = {**now, "at": was.get("at") or 0, "text": text}
    return both


def _filled(row: dict, gained: dict[str, Any]) -> dict:
    own = _meta(row)
    # No save writes this key on a row itself. A file that was brought in can have it there.
    odd = {key: value for key, value in own.items() if key == TEXT_KEY}
    meta = joined({key: value for key, value in own.items() if key != TEXT_KEY}, gained)
    new, text = meta.pop(TEXT_KEY, None), row.get("content")
    if isinstance(new, dict) and isinstance(text, str):
        text = text[: new.get("at") or 0] + str(new.get("text") or "")
    return {**row, "content": text, "meta": {**meta, **odd}}


def fitted(row: dict, gained: dict[str, Any]) -> dict | None:
    """The gate: *row* with *gained* on it, or ``None`` when that may not be on a later row.

    It may when *row* still waits for it under an ordinary id (:func:`open_mid`) and the two
    together make a line that can be read again. A save asks before it writes one so, and
    every read before it puts one back.
    """
    if open_mid(row) is None:
        return None
    whole = _filled(row, gained)
    try:
        return whole if len(json.dumps(whole)) < RECORD_CAP else None
    except (TypeError, ValueError, RecursionError):
        return None


def _with_gains(row: dict, gains: list[dict[str, Any]]) -> dict:
    """*row* with *gains*, oldest first, written on it for good.

    A title that one of them replaced stays with the row, as an entry of its own list with
    an empty id: an id, even its own, stands for a row before it. Without room it goes.
    """
    replaced = []
    gained: dict[str, Any] = {}
    for one in gains:
        text = one.get(TEXT_KEY)
        if isinstance(text, dict) and text.get("role") == "tool" and "was" in text:
            replaced.append(("", {TEXT_KEY: text}))
        gained = joined(gained, one)
    row = _filled(row, gained)
    said = _listing(row, [*_items(row), *replaced]) if replaced else row
    return said if said is row or len(json.dumps(said)) < RECORD_CAP else row


def row_texts(row: dict) -> Iterator[tuple[str, str]]:
    """``(role, text)`` of a saved line: its own, and all that its list says of any row."""
    said = [(row.get("role", ""), row.get("content"))]
    for _mid, gained in _items(row):
        if isinstance(new := gained.get(TEXT_KEY), dict):
            said += [(new.get("role", ""), new.get(key)) for key in ("was", "text")]
    for role, text in said:
        if isinstance(text, str) and text:
            yield str(role).lower(), text


def may_grow(row: dict) -> bool:
    """Whether *row* is a reply that ends where a word may still be held back for a check
    (``segment_flush._hold_segment_tail``): it is empty or ends in white space."""
    text = row.get("content")
    return row.get("role") == "assistant" and isinstance(text, str) and not text[-1:].strip()


def open_mid(row: Any) -> str | None:
    """The id of *row* when a later row may carry something for it: a call that has not
    ended, or a reply without its last word, with an ordinary id (:data:`_ID`)."""
    if not isinstance(row, dict):
        return None
    meta = _meta(row)
    if meta.get("done") if row.get("role") == "tool" else not may_grow(row):
        return None
    mid = meta.get("mid")
    return mid if isinstance(mid, str) and _ID.fullmatch(mid) else None


def merged(rows: list[dict]) -> list[dict]:
    """*rows*, oldest first, with each result one of them carries on its own tool row.

    The rows given are not changed (a transcript read is shared), and the list itself
    comes back when none carries a result.
    """
    if not any(map(carried, rows)):
        return rows
    return list(newest_first(reversed(rows)))[::-1]


def carried_on(rows: list[dict]) -> dict[str, dict[str, Any]]:
    """What *rows*, read whole and oldest first, carry for a row that is not one of them."""
    results: dict[str, dict[str, Any]] = {}
    for row in reversed(rows):
        # Newest first: a row takes what later rows carry for it, and not what it carries.
        if results and isinstance(mid := _meta(row).get("mid"), str):
            results.pop(mid, None)
        for mid, gained in carried(row).items():
            results[mid] = joined(gained, results.get(mid) or {})
    return results


def put_on(rows: list[dict], results: dict[str, dict[str, Any]]) -> list[dict]:
    """*rows* with *results*, which rows after them carried: each on the newest row it fits."""
    if not results:
        return rows
    left, out = dict(results), []
    for row in reversed(rows):
        mid = open_mid(row)
        out.append(fitted(row, left.pop(mid)) or row if mid in left else row)
    return out[::-1]


def without_list(row: dict) -> dict:
    """*row* without what it carries, so that two files compare equal row by row wherever
    each keeps its results. The same object when it carries nothing."""
    meta = _meta(row)
    own = without_carried(meta)
    return row if own is meta else {**row, "meta": own}


def _can_carry(row: dict) -> bool:
    """Whether *row* is a message whose ``meta.crew_tool`` can be added to."""
    meta = row.get("meta", {})
    return "role" in row and isinstance(meta, dict) and isinstance(meta.get(TOOL_KEY, {}), dict)


def spread(
    results: dict[str, dict[str, Any]], rows: list[dict], lines: list[str], first: int = 0
) -> dict[str, dict[str, Any]]:
    """Put *results* on the last of *rows*, and on earlier ones down to *first* when a line
    gets too long to be read again. A damaged row gets none and stays as it is. Changes
    *rows* and their *lines*; returns those that fit on none."""
    left, at = results, len(rows) - 1
    while left and at >= first:
        used, taken = len(lines[at]), {}
        for mid, gained in left.items() if _can_carry(rows[at]) else ():
            size = len(json.dumps({"mid": mid, "meta": gained})) + 2
            if used + size < RECORD_CAP - 200:  # what the keys around the list can take
                taken[mid] = gained
                used += size
        if taken:
            rows[at] = carrying(rows[at], {**carried(rows[at]), **taken})
            lines[at] = json.dumps(rows[at]) + "\n"
            left = {mid: gained for mid, gained in left.items() if mid not in taken}
        at -= 1
    return left


def _given(rows: list[dict]) -> dict[int, list[tuple[int, dict[str, Any]]]]:
    """For the place of each of *rows* that gets a result: the places of the rows that carry
    one for it, with that result, oldest first."""
    given: dict[int, list[tuple[int, dict[str, Any]]]] = {}
    waiting: dict[str, list[tuple[int, dict[str, Any]]]] = {}  # newest first
    for at in range(len(rows) - 1, -1, -1):
        if waiting and (got := waiting.pop(open_mid(rows[at]) or "", None)):
            given[at] = got[::-1]
        for mid, gained in carried(rows[at]).items():
            waiting.setdefault(mid, []).append((at, gained))
    return given


def settled(lines: list[str]) -> list[str]:
    """Transcript *lines*, oldest first, with each result on its own row and on no other.

    A result that no read gives to a row stays where it is. The list itself comes back when
    no result moves.
    """
    mark = MARK.decode()
    if not any(mark in line for line in lines):
        return lines
    rows = [(parsed(line) or {}) if mark in line else {} for line in lines]
    wanted = {mid for row in rows for mid in carried(row)}
    for at, line in enumerate(lines):  # of the others, only a row that may get one is parsed
        if not rows[at] and ("\\u00" in line or not wanted.isdisjoint(_NAMED.findall(line))):
            rows[at] = parsed(line) or {}
    given: dict[int, list[dict[str, Any]]] = {}
    moved: dict[int, set[str | None]] = {}
    for at, got in _given(rows).items():
        gains = [gained for _carrier, gained in got]
        if fitted(rows[at], functools.reduce(joined, gains)) is None:
            continue
        given[at] = gains
        for carrier, _gained in got:
            moved.setdefault(carrier, set()).add(open_mid(rows[at]))
    out = list(lines) if given else lines
    for at in given.keys() | moved.keys():
        row = rows[at]
        if gone := moved.get(at):
            row = _listing(row, [item for item in _items(row) if item[0] not in gone])
        if at in given:
            row = _with_gains(row, given[at])
        out[at] = _line(row, lines[at])
    return out


def _line(row: dict, was: str) -> str:
    """The line of *row*, or the one it *was* if the new one is too long to be read again.

    Only a line from elsewhere, with letters that JSON would escape, gets longer when it
    lets go of a result. It keeps that: a row that has its result takes no other.
    """
    line = json.dumps(row) + "\n"
    return line if len(line) <= RECORD_CAP else was


def put_in_text(text: str, results: dict[str, dict[str, Any]]) -> str:
    """The transcript *text* with *results* on their own rows, however long those get, each
    after what a row of *text* carries for the same call. A whole write does the same for the
    rows it writes itself."""
    lines = list(io.StringIO(text, newline="\n"))
    gains = {mid: [gained] for mid, gained in results.items()}
    for at in range(len(lines) - 1, -1, -1):
        if not gains:
            break
        if (row := parsed(lines[at])) is None:
            continue
        own, older = gains.pop(open_mid(row) or "", None), carried(row)
        if taken := older.keys() & gains.keys():
            for mid in taken:
                gains[mid].insert(0, older.pop(mid))
            row = carrying(row, older)
        if own:
            lines[at] = json.dumps(_with_gains(row, own)) + "\n"
        elif taken:
            lines[at] = _line(row, lines[at])
    return "".join(lines)


def end_of(prefix: str, path: Path) -> int:
    """The byte of *path* where the rows after *prefix*, its first rows as text, begin."""
    if (handle := _opened(path)) is None:
        return 0
    with handle:
        raw = handle.read()
    kept = prefix.encode("utf-8", "surrogatepass")
    if (at := raw.find(kept)) >= 0:
        return at + len(kept)
    # The save shortened a row, or the file has ``\r``: the number of lines is the same.
    lines = prefix.count("\n") + (not prefix.endswith("\n"))  # after the metadata line
    at = 0
    for end in re.finditer(rb"\r\n?|\n", raw):
        if not history_state_line.is_line(raw[at : at + len(history_state_line.MARK)]):
            lines -= 1  # a state line is in the file and not in *prefix*
        at = end.end()
        if lines < 0:
            return at
    return len(raw)


def file_copy(raw: bytes) -> bytes:
    """The transcript *raw* for a reader outside Kiro Crew: each result is on its own row.

    A row can still carry what no read gives to a row, but not a piece of a reply: it says
    nothing without the rest. Bytes that are not UTF-8 are given back as they are. The
    chat's state is on the first line and no state line is left.
    """
    raw = history_state_line.folded(raw)
    if MARK not in raw:
        return raw
    try:
        lines = settled(list(io.StringIO(raw.decode("utf-8"), newline="")))
    except UnicodeDecodeError:
        return raw
    for i, line in enumerate(lines):
        row = (parsed(line) or {}) if MARK.decode() in line else {}
        if without_list(row) is row:
            continue
        items = _items(row)
        for at, (mid, gained) in enumerate(items):
            if (gained.get(TEXT_KEY) or {}).get("role") != "tool":
                items[at] = (mid, {key: gained[key] for key in gained if key != TEXT_KEY})
        # Its letters stay as they are: escaping them can make the line too long.
        lines[i] = json.dumps(_listing(row, items), ensure_ascii=False) + "\n"
    return "".join(lines).encode("utf-8", "replace")


def comparable(lines: list[str]) -> Iterator[tuple[str, str | None]]:
    """Each transcript line that is not blank, with its result on it, and as sorted JSON
    without what it carries: ``None`` for a line that does not parse."""
    for line in settled([line for line in lines if line.strip()]):
        try:
            row = json.loads(line)
        except ValueError:
            yield line, None
            continue
        yield line, json.dumps(without_list(row) if isinstance(row, dict) else row, sort_keys=True)


def _complete(gained: dict[str, Any]) -> bool:
    """Whether no later row carries more: the call ended, or the reply got its last word."""
    text = gained.get(TEXT_KEY)
    said = text.get("text") if isinstance(text, dict) and text.get("role") == "assistant" else None
    return bool(gained.get("done")) or (isinstance(said, str) and bool(said[-1:].strip()))


def completed(rows: list[dict], path: Path, start: int) -> list[dict]:
    """:func:`merged`, looking past *rows* for what the rows still open in them are to get.

    *start* is the byte of the file *path* where the rows after them begin. It is only read
    when a tool row of *rows* is not done, or a reply may still grow. BLOCKING; may raise
    ``OSError``.
    """
    return completed_from(rows, [(path, start)])


def completed_from(rows: list[dict], files: Iterable[tuple[Path, int]]) -> list[dict]:
    """:func:`completed` for rows whose later rows are in several *files*, oldest first."""
    whole = merged(rows)
    results = results_for(still_open(whole), files)
    return merged([*rows, carrying({}, results)])[:-1] if results else whole


def still_open(rows: Iterable[dict]) -> set[str]:
    """The ids of those of *rows* that a later row may carry something for."""
    return {mid for row in rows if (mid := open_mid(row)) and not _meta(row).get("done")}


def results_for(wanted: set[str], files: Iterable[tuple[Path, int]]) -> dict[str, dict[str, Any]]:
    """What the rows of *files*, each from its byte on, carry for the rows *wanted* names.

    A file is only read while a row still waits for something. A missing one has nothing.
    """
    open_rows = set(wanted)
    results: dict[str, dict[str, Any]] = {}
    for path, start in files:
        handle = _opened(path) if open_rows else None
        if handle is None:
            continue
        looked = dict.fromkeys(open_rows, start)
        with handle, closing(_carrying(handle, path, start, RECORD_CAP, open_rows)) as found:
            for at, row in found:
                for mid, gained in carried(row).items():
                    if mid not in open_rows:
                        continue
                    if next(_open_rows_at(handle, mid, looked[mid], at), None) is not None:
                        # A nearer copy of the row gets it and the later ones.
                        open_rows.discard(mid)
                        continue
                    looked[mid] = at
                    results[mid] = joined(results.get(mid), gained)
                    if _complete(results[mid]):
                        open_rows.discard(mid)
                if not open_rows:
                    break
    return results


def newest_first(
    rows: Iterable[dict], results: dict[str, dict[str, Any]] | None = None
) -> Iterator[dict]:
    """*rows*, newest first, each tool row with the results the rows before it carried.

    A result goes to the nearest row before it that lacks one: :func:`oldest_first`,
    :func:`completed` and :func:`settled` give it to the same row. *results*, when given, is
    what newer rows still carry; it holds what is left once the rows are read.
    """
    results = {} if results is None else results
    for row in rows:
        own = open_mid(row) if results else None
        # Given away with its row: only what no row has taken yet is held.
        whole = fitted(row, results.pop(own)) or row if own in results else row
        for mid, gained in carried(row).items():
            results[mid] = joined(gained, results.get(mid) or {})
        yield whole


def oldest_first(rows: Iterable[dict], handle: BinaryIO, path: Path) -> Iterator[dict]:
    """*rows*, read from *handle* (*path*, open) as they are asked for, with their results.

    The results are looked for when the first row that may lack one is reached, and only
    their places are held: each is read when its tool row is reached. It is read from
    *handle* too, whose place is put back: a save that replaces the file meanwhile moves
    results to other rows, and a mix of two files would lack them.
    """
    begin = last = handle.tell()
    ahead: deque[_Place] | None = None  # the carrying rows that *rows* has not reached
    met: list[tuple[str, ...]] = []  # what those it reached carry, until *ahead* is told
    where: dict[str, list[int]] = {}
    held: tuple[int, dict[str, dict[str, Any]]] = (-1, {})  # one row can carry many
    since: dict[str, int] = {}  # how many open rows of an id came from byte *last* on
    for row in rows:
        if given := tuple(carried(row)):
            met.append(given)
        own = open_mid(row)
        if own is None or (ahead is not None and own not in where):
            yield row
            continue
        here = handle.tell()
        if ahead is None:
            ahead = deque(place for place, _row in _places(handle, path, begin) if place[1])
            for at, mids in ahead:
                for mid in mids or ():
                    where.setdefault(mid, []).append(at)
        for given in met:
            if ahead and ahead[0][1] == given:  # else a line too long to be searched
                last = ahead.popleft()[0]
                since.clear()
        met.clear()
        gained: dict[str, Any] = {}
        nth = since[own] = since.get(own, 0) + 1
        after = [at for at in where.get(own, ()) if ahead and at >= ahead[0][0]]
        # Those past the next row with this id are for that row.
        copies = _open_rows_at(handle, own, last, after[-1]) if after else iter(())
        stop = next(islice(copies, nth, None), None)
        for at in after:
            if stop is not None and at > stop:
                break
            if held[0] != at:
                held = (at, carried(_row_at(handle, at, RECORD_CAP)))
            gained = joined(gained, held[1].get(own) or {})
        handle.seek(here)
        yield fitted(row, gained) or row if gained else row


def saved_rows(handle: BinaryIO, path: Path, *, label: str) -> Iterator[dict]:
    """The message rows of the open transcript *handle*, oldest first, with their results.

    A line that is over the record limit, or is not JSON, is left out. One past the parser's
    limits raises (``ValueError``, ``RecursionError``): what it holds is not known.
    """

    def rows() -> Iterator[dict]:
        for line in bounded_records(handle, path, label=label):
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict) and row.get("_type") != "metadata":
                yield row

    return oldest_first(rows(), handle, path)


def carriers(path: Path, start: int = 0) -> Iterator[tuple[int, dict]]:
    """``(offset, row)`` of the rows of *path* from byte *start* on that carry a result.

    *start* is where a line begins or ends. A missing file has none.
    """
    handle = _opened(path)
    if handle is None:
        return
    with handle, closing(_carrying(handle, path, start)) as found:
        yield from found


def _carrying(
    handle: BinaryIO, path: Path, start: int, cap: int | None = None, wanted: set[str] | None = None
) -> Generator[tuple[int, dict], None, None]:
    """:func:`carriers` of the open *handle*. Finds the rows by their bytes and parses no other.

    With *wanted*, only those that carry one for a row it names when they are reached. A row
    over *cap* bytes is left out.
    """
    with closing(_places(handle, path, start)) as places:
        for (at, mids), row in places:
            if mids is None:
                row = _row_at(handle, at, cap)
            elif not mids or (wanted is not None and wanted.isdisjoint(mids)):
                continue
            elif row is None:
                row = _row_at(handle, at, cap)
            if row is not None and carried(row):
                yield at, row


def _opened(path: Path) -> BinaryIO | None:
    try:
        with history_patience.asked(path) as ask:
            handle = open(path, "rb")
            ask.heard_from(handle)
    except FileNotFoundError:
        return None
    return handle


def _row_at(handle: BinaryIO, at: int, cap: int | None) -> dict | None:
    """The row whose line begins at byte *at*, unless it is over *cap* or does not parse."""
    handle.seek(at)
    raw = handle.readline(-1 if cap is None else cap + 1)
    return None if cap is not None and len(raw) > cap else parsed(raw)


def parsed(raw: bytes | str) -> dict | None:
    try:
        row = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return row if isinstance(row, dict) else None


#: Where a carrying line begins, and the ids of the rows it carries results for. ``None``
#: for a line over :data:`RECORD_CAP`, which was not read.
_Place = tuple[int, "tuple[str, ...] | None"]


class _Scanned(NamedTuple):
    """Where the carrying lines are in bytes ``[start, end)`` of one file."""

    file: tuple[int, int]
    #: Its size and time of change: with the same size and another time, it was written over.
    stamp: tuple[int, int]
    start: int
    end: int
    #: Digest of the bytes before *end*: a file that only grew still has them there.
    tail: bytes
    places: tuple[_Place, ...]


#: One read of the scan. A search is one call that holds the GIL, so it gets no more.
_CHUNK = 1 << 20
_TAIL_BYTES = 4096
#: Per path. Without it every page of a chat with a call that never ended would search the
#: rest of the file again.
_scanned: _LRUCache[_Scanned] = _LRUCache(
    maxsize=0,
    max_weight=8 << 20,
    weigh=lambda entry: 1024
    + sum(120 + sum(80 + 4 * len(mid) for mid in mids or ()) for _at, mids in entry.places),
)


def _tail(handle: BinaryIO, end: int) -> bytes:
    first = max(0, end - _TAIL_BYTES)
    handle.seek(first)
    return hashlib.sha256(handle.read(end - first)).digest()


def _place(handle: BinaryIO, at: int) -> tuple[_Place, dict | None]:
    handle.seek(at)
    raw = handle.readline(RECORD_CAP + 1)
    if len(raw) > RECORD_CAP:
        return (at, None), None
    row = parsed(raw)
    return (at, tuple(carried(row))), row


def _places(
    handle: BinaryIO, path: Path, start: int
) -> Generator[tuple[_Place, dict | None], None, None]:
    """Each line of *handle* from *start* on that holds :data:`MARK`, with its row if this
    call was the one to read it."""
    st = os.fstat(handle.fileno())
    file, size = (st.st_ino, st.st_dev), st.st_size
    stamp = (size, st.st_mtime_ns)
    if start >= size:
        return
    known = _scanned.get(str(path))
    if known and (
        known.file != file
        or known.end > size
        or (known.stamp[0] == size and known.stamp != stamp)
        or known.tail != _tail(handle, known.end)
    ):
        known = None
    first = start
    places: list[_Place] = []
    if known and known.start <= start <= known.end:
        first, places = known.start, list(known.places)
        yield from ((place, None) for place in known.places if place[0] >= start)
        start = known.end
    elif known and start < known.start:
        for at, _line in _marked(handle, start, known.start):
            if at is not None:
                found = _place(handle, at)
                places.append(found[0])
                yield found
        places += known.places
        yield from ((place, None) for place in known.places)
        start = known.end
    end = start
    try:
        for at, line in _marked(handle, start, size):
            if at is None:
                end = line
            else:
                found = _place(handle, at)
                places.append(found[0])
                yield found
    finally:  # also when the reader has what it wants and stops
        if end > first and (known is None or first < known.start or end > known.end):
            kept = tuple(place for place in places if place[0] < end and place[1] != ())
            _scanned[str(path)] = _Scanned(file, stamp, first, end, _tail(handle, end), kept)


def _marked(
    handle: BinaryIO, start: int, stop: int, mid: str = ""
) -> Iterator[tuple[int | None, int]]:
    """``(place, 0)`` of each line of ``[start, stop)`` that holds :data:`MARK`, or the id
    *mid*, and after each read ``(None, end)``: every line before byte *end* has been
    searched."""
    mark = f'"{mid}"'.encode() if mid else MARK
    line, last, pos, held = start, -1, start, b""
    while pos < stop:
        handle.seek(pos)
        chunk = handle.read(min(_CHUNK, stop - pos))
        if not chunk:
            return
        text, base = held + chunk, pos - len(held)
        at = text.find(mark)
        while at >= 0:
            newline = text.rfind(b"\n", 0, at)
            place = line if newline < 0 else base + newline + 1
            if place != last:
                last = place
                yield place, 0
            at = text.find(mark, at + 1)
        if (newline := text.rfind(b"\n")) >= 0:
            line = base + newline + 1
        pos += len(chunk)
        # No mark spans two lines, and one found before must not count for a later line.
        held = text[max(newline + 1, len(text) + 1 - len(mark)) :]
        yield None, line


def _open_rows_at(handle: BinaryIO, mid: str, start: int, stop: int) -> Iterator[int]:
    """Where in bytes ``[start, stop)`` of *handle* a row begins that a result for *mid* fits."""
    for at, _line in _marked(handle, start, stop, mid):
        if at is not None and (row := _row_at(handle, at, RECORD_CAP)) is not None:
            if row.get("_type") != "metadata" and open_mid(row) == mid:
                yield at


def open_rows(path: Path, mid: str, start: int, stop: int) -> int:
    """How many rows in bytes ``[start, stop)`` of *path* a result for *mid* fits. BLOCKING."""
    with open(path, "rb") as handle:
        return sum(1 for _at in _open_rows_at(handle, mid, start, stop))


def of_rows_in(
    handle: BinaryIO, results: dict[str, dict[str, Any]], start: int, stop: int
) -> dict[str, dict[str, Any]]:
    """Those of *results* whose own row is in bytes ``[start, stop)`` of *handle*. BLOCKING."""
    return {
        mid: gained
        for mid, gained in results.items()
        if next(_open_rows_at(handle, mid, start, stop), None) is not None
    }
