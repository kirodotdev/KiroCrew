"""A session's notebook, read as entries for the ``memory_recall`` search modes.

A session with no Bot keeps two kinds of memory: database rows, and a notebook of
markdown files (``preferences.md``, ``projects.md`` and one ``history/<day>.md`` per
day). The modes in :mod:`kiro_crew.memory_recall_tools` read the rows; for such a
session they read the notebook too, through this module, so that "none" is said only
after both were read.

The notebook is read from the search index (``MemoryStore.iter_index_documents``) one
document at a time and cut into entries. Every entry is tested, but only one document
and at most ``2 * (limit + 1)`` matching entries are held at once, so the memory a
search holds does not grow with the notebook. A daily file splits at its ``#### HH:MM``
headings: an entry is dated by the file's day and the heading's time. ``preferences.md``
and ``projects.md`` are one undated entry each. Entries are listed in their own block,
apart from the rows: a notebook entry has no match score, key or vector to rank by.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any, NamedTuple

from kiro_crew import memory_edit
from kiro_crew.memory import HISTORY_DIR_NAME
from kiro_crew.memory_history_stamps import is_history_day_header, is_history_stamp

_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_HEADING = re.compile(r"^####[ \t]+(\d{1,2}):(\d{2})\b.*$", re.MULTILINE)
_UNDATED_FILES = ("preferences.md", "projects.md")


class Entry(NamedTuple):
    """One notebook entry. ``when`` is ``YYYY-MM-DD HH:MM``, ``YYYY-MM-DD`` for text
    before a file's first heading, or empty for an undated file. ``folded`` is the text
    folded the way a database row's is, for comparison. ``seq`` numbers entries in the
    order they were read, which orders entries of one minute."""

    source: str
    when: str
    text: str
    folded: str
    seq: int = 0


def _entry(source: str, when: str, text: str) -> Entry | None:
    text = text.strip()
    return Entry(source, when, text, memory_edit._normalized(text)) if text else None


def _day_entries(source: str, day: str, content: str) -> list[Entry]:
    found = list(_HEADING.finditer(content))
    # What precedes the first heading is the file's own title line, unless a person
    # wrote more there.
    lead = "\n".join(
        line
        for line in content[: found[0].start() if found else None].splitlines()
        if not is_history_day_header(line)
    )
    parts = [_entry(source, day, lead)]
    for index, heading in enumerate(found):
        end = found[index + 1].start() if index + 1 < len(found) else len(content)
        when = f"{day} {int(heading.group(1)):02d}:{heading.group(2)}"
        # A stamp names no work; a titled heading ("#### 10:00 deploy chat") is text to find.
        title = "" if is_history_stamp(heading.group(0)) else heading.group(0) + "\n"
        parts.append(_entry(source, when, title + content[heading.end() : end]))
    return [part for part in parts if part]


def entries(documents: Iterable[tuple[str, str]], check: Callable[[], None]) -> Iterator[Entry]:
    """The entries of the notebook documents ``(path, content)``, one document at a time;
    any other path is skipped. *check* is called before each document."""
    seq = 0
    for path, content in documents:
        check()
        where = Path(path)
        if where.parent.name == HISTORY_DIR_NAME and _DAY.fullmatch(where.stem):
            found = _day_entries(f"{HISTORY_DIR_NAME}/{where.name}", where.stem, content)
        elif where.name in _UNDATED_FILES and where.parent.name != HISTORY_DIR_NAME:
            single = _entry(where.name, "", content)
            found = [single] if single else []
        else:
            continue
        for entry in found:
            yield entry._replace(seq=seq)
            seq += 1


class _Newest:
    """The first ``limit`` of the entries offered, and whether more were offered.

    Entries rank by ``rank`` (lower first), then newest ``when`` first, an undated entry
    after every dated one, then, among entries of one minute (headings carry minutes
    only), the later read first. At most ``2 * (limit + 1)`` entries are held however
    many are offered.
    """

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.offered = 0
        self._held: list[tuple[int, Entry]] = []

    def offer(self, entry: Entry, rank: int = 0) -> None:
        self.offered += 1
        self._held.append((rank, entry))
        if len(self._held) > 2 * (self.limit + 1):
            self._held = self._ordered()[: self.limit + 1]

    def _ordered(self) -> list[tuple[int, Entry]]:
        newest = sorted(self._held, key=lambda p: (p[1].when, p[1].source, p[1].seq), reverse=True)
        return sorted(newest, key=lambda pair: pair[0])

    def result(self) -> tuple[list[Entry], bool]:
        return [entry for _, entry in self._ordered()[: self.limit]], self.offered > self.limit


def holding_words(
    notebook: Iterable[Entry], tokens: Sequence[str], limit: int
) -> tuple[list[Entry], bool, set[str]]:
    """The entries holding every folded word of *tokens*, newest first, whether more were
    found, and the words of *tokens* any entry holds."""
    best = _Newest(limit)
    seen: set[str] = set()
    for entry in notebook:
        held = [token for token in tokens if token in entry.folded]
        seen.update(held)
        if len(held) == len(tokens):
            best.offer(entry)
    listed, more = best.result()
    return listed, more, seen


def holding_identifiers(
    notebook: Iterable[Entry], identifiers: Sequence[Any], limit: int
) -> tuple[list[Entry], bool, set[str]]:
    """The entries that hold an identifier of the query, newest first, with the needles found.

    An entry that spells a PR or issue number as one comes before an entry that only holds
    the digits, as for a row. *identifiers* carry ``needle``, ``pattern`` and ``spelled``.
    """
    best = _Newest(limit)
    held: set[str] = set()
    for entry in notebook:
        named = [
            ident
            for ident in identifiers
            if ident.needle in entry.folded and ident.pattern.search(entry.folded)
        ]
        if not named:
            continue
        held.update(ident.needle for ident in named)
        exact = any(ident.spelled is None or ident.spelled.search(entry.folded) for ident in named)
        best.offer(entry, 0 if exact else 1)
    listed, more = best.result()
    return listed, more, held
