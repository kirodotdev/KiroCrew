"""The listing index's rows, kept in one file so a start opens only the changed transcripts.

:class:`~kiro_crew.history_listing_index.SessionListingIndex` holds one row per
transcript, and the tab-chain index (``TranscriptReadProjection._rebuild_tab_id_index``)
holds one tab id per dashboard transcript. Both are read from the transcripts' first
lines, so without this file a start opens every transcript once for each. The gateway
writes them to ``<sessions>/.index/heads.jsonl``: a header line, then one line per
transcript with its file identity, its row, whether it holds a message, its tab id and
the row's memory charge. It is a line per transcript, not one document, so neither
writing nor reading it holds the GIL for the whole file.

What the file is trusted for. An entry counts only while its transcript is still there
with the same identity (:func:`~kiro_crew.history_files._cache_identity`), the test the
index's own reconcile uses, so a changed transcript is read again and a deleted one is
never listed. The file sits beside the transcripts with the same permissions, so a
writer able to forge an entry can rewrite that transcript's first line instead. Two
readers still go back to the transcripts: a chain joins files only after each member's
first line was read again (``TranscriptReadProjection.chained_keys``), and a derivation
or a fork reads every tab id from the files (``forget_saved_tab_ids``). Any doubt about
the file (another format, other row rules, a line that does not parse, a count that does
not add up) drops all of it, and the start reads the transcripts as it does with no file.

What is never in it: an incognito or temporary chat, a transcript whose first line could
not be read (its mode is unknown), and the owner's name, which is filled in on load
(:func:`~kiro_crew.shared_crew.attribution.without_owner_creator`).
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sys
import threading
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import NamedTuple

from kiro_crew import __version__
from kiro_crew.atomic_write import atomic_write
from kiro_crew.history_files import CacheIdentity
from kiro_crew.jsonl_util import open_regular_nofollow
from kiro_crew.owner_only_files import mkdirs_owner_only
from kiro_crew.shared_crew.attribution import (
    owner_creator,
    with_owner_creator,
    without_owner_creator,
)

logger = logging.getLogger(__name__)

#: The file's name, in the directory the search index keeps its own files in.
HEADS_FILENAME = "heads.jsonl"
_FORMAT = 1

#: Most bytes the file may hold: a larger one is not written, and not read. A typical
#: entry is about 700 bytes, so the listing index's own byte budget binds first.
MAX_FILE_BYTES = 64 * 2**20

#: The one memory mode whose chats are written.
_SAVED_MODE = "persistent"

#: The modules a row is built by. A change to one of them can change what a row holds
#: for a transcript that did not change, so their newest mtime is part of the header.
_ROW_MODULES = (
    "history_search.py",
    "history_search_listing.py",
    "mrkdwn_title.py",
    "shared_crew/attribution.py",
    "shared_crew/participants.py",
    "shared_crew/trigger.py",
)


def _row_rules() -> str:
    """What the rows are built by: this build, and the newest of :data:`_ROW_MODULES`."""
    newest = 0
    for name in _ROW_MODULES:
        with contextlib.suppress(OSError):
            newest = max(newest, (Path(__file__).parent / name).stat().st_mtime_ns)
    return f"{__version__}:{newest}"


#: Read once, at import: an update replaces the modules on disk under a running gateway,
#: whose last save still holds rows its own, older code built.
_ROW_RULES = _row_rules()

#: Serializes the writers in this process: a save takes its rows and replaces the file
#: under it, so a delete either is in those rows or cuts its line out after them.
_write_lock = threading.Lock()


class SavedHead(NamedTuple):
    """One transcript as the file holds it."""

    stamp: CacheIdentity
    row: dict
    has_messages: bool | None
    tab_id: str
    #: The row's memory charge (``history_listing_index._retained_bytes``).
    size: int
    #: ``(title digest, redacted title)`` for the row's title, made under the file's
    #: ``shown`` marker (``search_shown_text.title_marker``); None when not saved.
    shown: tuple[str, str] | None = None


def heads_path(sessions_dir: Path) -> Path:
    return sessions_dir / ".index" / HEADS_FILENAME


def is_saved_mode(row: dict) -> bool:
    """Whether *row*'s chat may be written at all: only a persistent one."""
    return row.get("memory_mode") == _SAVED_MODE


def _entry_line(stem: str, head: SavedHead) -> bytes:
    row = without_owner_creator(head.row)
    entry: list = [stem, list(head.stamp), head.has_messages, head.tab_id, head.size, row]
    if head.shown is not None:
        entry.append(list(head.shown))
    return json.dumps(entry, separators=(",", ":")).encode("ascii")


def _parse_entry(line: bytes, owner: dict) -> tuple[str, SavedHead]:
    """The entry on *line*; raises for any shape :func:`_entry_line` does not write.

    *owner* is the creator a row of the owner's lists (``owner_creator``).
    """
    stem, stamp, has_messages, tab_id, size, row, *rest = json.loads(line)
    shown = _shown_of(rest)
    if not (
        isinstance(stem, str)
        and isinstance(stamp, list)
        and len(stamp) == 4
        and all(type(part) is int for part in stamp)
        and (has_messages is None or isinstance(has_messages, bool))
        and isinstance(tab_id, str)
        and type(size) is int
        and size >= len(line) - _shown_bytes(rest)
        and isinstance(row, dict)
        and row.get("key") == stem
        and isinstance(row.get("modified"), (int, float))
        and is_saved_mode(row)
    ):
        raise ValueError("not a saved transcript head")
    # One object per field name across the rows, as the rows built from the files have.
    row = {sys.intern(field): value for field, value in row.items()}
    identity = (stamp[0], stamp[1], stamp[2], stamp[3])
    head = SavedHead(identity, with_owner_creator(row, owner), has_messages, tab_id, size, shown)
    return stem, head


def _shown_bytes(rest: list) -> int:
    """What an entry's seventh field adds to its line: the row's charge leaves it out."""
    return len(json.dumps(rest[0], separators=(",", ":")).encode("ascii")) + 1 if rest else 0


def seed_titles(marker: str | None, heads: Iterable[SavedHead]) -> int:
    """Hand the saved redacted titles to this process's search memo; how many it took.

    The memo takes them only when *marker* is this process's own
    (``search_shown_text.seed``); every other title is redacted when search uses it.
    """
    if marker is None:
        return 0
    from kiro_crew.search_shown_text import seed

    return seed(
        marker,
        (
            (title, *head.shown)
            for head in heads
            if head.shown is not None and isinstance(title := head.row.get("title"), str)
        ),
    )


def _shown_of(rest: list) -> tuple[str, str] | None:
    """The redacted title an entry's seventh field holds; None for an entry without one.

    Any other shape there is left out, not refused: the row is still good, and its
    title is redacted when it is used.
    """
    if len(rest) == 1 and isinstance(rest[0], list) and len(rest[0]) == 2:
        digest, shown = rest[0]
        if isinstance(digest, str) and isinstance(shown, str):
            return digest, shown
    return None


def load(sessions_dir: Path) -> dict[str, SavedHead]:
    """Transcript stem -> its saved entry; empty when there is no file or any doubt about it."""
    return load_marked(sessions_dir)[0]


def load_marked(sessions_dir: Path) -> tuple[dict[str, SavedHead], str | None]:
    """:func:`load`, and the marker the entries' redacted titles were made under.

    Checks nothing against the transcripts: the caller compares each ``stamp`` with the
    file it names before it uses the entry. A line :func:`forget` blanked is skipped. The
    marker is None for a file with none (an older one): its titles are redacted on use.
    """
    try:
        with open_regular_nofollow(heads_path(sessions_dir), max_bytes=MAX_FILE_BYTES) as handle:
            lines = handle.read().split(b"\n")
    except FileNotFoundError:
        return {}, None
    except OSError:
        logger.debug("Saved transcript heads could not be read", exc_info=True)
        return {}, None
    try:
        header = json.loads(lines[0])
        marker = header.pop("shown", None) if isinstance(header, dict) else None
        if header != {"v": _FORMAT, "rules": _ROW_RULES, "n": len(lines) - 2}:
            return {}, None
        owner = owner_creator()
        rows = dict(_parse_entry(line, owner) for line in lines[1:-1] if line.strip())
        return rows, marker if isinstance(marker, str) else None
    except (ValueError, TypeError, RecursionError):
        logger.info("Saved transcript heads are damaged; reading the transcripts instead")
        return {}, None


def save(
    sessions_dir: Path,
    rows: Callable[[], Iterable[tuple[str, SavedHead]] | None],
    shown_marker: Callable[[], str | None] = lambda: None,
) -> bool:
    """Replace the file with what *rows* returns; True when it was written.

    *rows* is called under this module's writer lock and answers None to leave the
    file alone. An entry whose transcript is gone by then is left out, which covers a
    delete by another process. A failed write is logged and keeps the old file, whose
    entries are checked on use like any other.

    *shown_marker* names what the entries' redacted titles were made under; it is asked
    before and after *rows*, and when the two answers differ, or are None, no redacted
    title is written.
    """
    with _write_lock:
        before = shown_marker()
        taken = rows()
        if taken is None:
            return False
        marker = before if before is not None and shown_marker() == before else None
        if marker is None:
            taken = [(stem, head._replace(shown=None)) for stem, head in taken]
        path = heads_path(sessions_dir)
        try:
            with os.scandir(sessions_dir) as found:
                present = {entry.name for entry in found}
            lines = [_entry_line(stem, head) for stem, head in taken if f"{stem}.jsonl" in present]
            header: dict = {"v": _FORMAT, "rules": _ROW_RULES, "n": len(lines)}
            if marker is not None:
                header["shown"] = marker
            payload = b"\n".join([json.dumps(header).encode("ascii"), *lines, b""])
            if len(payload) > MAX_FILE_BYTES:
                path.unlink(missing_ok=True)
                return False
            mkdirs_owner_only(path.parent)
            atomic_write(path, payload, restrict_to_owner=True)
        except (OSError, TypeError, ValueError):
            logger.warning("Saved transcript heads were not written", exc_info=True)
            return False
    return True


def forget(sessions_dir: Path, stems: Iterable[str]) -> None:
    """Cut the entries of *stems* out of the file, for transcripts that were deleted.

    Each line is overwritten in place with spaces, so the title is gone from the disk
    when this returns and a delete of many chats does not rewrite the file for each.
    When that fails, the whole file is removed instead.
    """
    path = heads_path(sessions_dir)
    with _write_lock:
        try:
            with open_regular_nofollow(path, max_bytes=MAX_FILE_BYTES) as handle:
                data = handle.read()
                inode = os.fstat(handle.fileno()).st_ino
            spans: list[tuple[int, int]] = []
            for stem in stems:
                start = data.find(b"\n" + json.dumps([stem]).encode("ascii")[:-1] + b",")
                if start >= 0:
                    spans.append((start + 1, data.index(b"\n", start + 1)))
            if not spans:
                return
            with open(path, "r+b") as out:
                if os.fstat(out.fileno()).st_ino != inode:
                    raise OSError("the file was replaced while it was read")
                for start, end in spans:
                    out.seek(start)
                    out.write(b" " * (end - start))
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                logger.warning("A deleted chat's row may remain in %s", path, exc_info=True)


def drop(sessions_dir: Path) -> None:
    """Remove the file before many chats are deleted: :func:`forget` reads all of it for each.

    The next save writes the rows that are left. Raises nothing: a file that stays is cut
    as usual.
    """
    path = heads_path(sessions_dir)
    with _write_lock:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.debug("%s stays while chats are deleted", path, exc_info=True)


class SavedHeads:
    """One log's reading of the file: read once, by whichever of its two readers asks first."""

    def __init__(self, sessions_dir: Path) -> None:
        self._dir = sessions_dir
        self._lock = threading.Lock()
        self._loaded = False
        self._rows: dict[str, SavedHead] = {}
        self._tab_ids: dict[str, tuple[CacheIdentity, str]] = {}
        #: The redaction marker the file's titles were made under, once read.
        self.marker: str | None = None

    def _load_once(self) -> None:
        if not self._loaded:
            self._loaded = True
            self._rows, self.marker = load_marked(self._dir)
            self._tab_ids = {stem: (h.stamp, h.tab_id) for stem, h in self._rows.items()}
            seed_titles(self.marker, self._rows.values())

    def rows(self) -> dict[str, SavedHead]:
        """The saved rows, until :meth:`release_rows`; empty after it."""
        with self._lock:
            self._load_once()
            return self._rows

    def release_rows(self) -> None:
        """Let the rows go: the listing index now holds the ones it kept."""
        with self._lock:
            self._loaded = True
            self._rows = {}

    def take_tab_ids(self) -> dict[str, tuple[CacheIdentity, str]]:
        """Transcript stem -> ``(identity, tab id)`` on the first call, then nothing."""
        with self._lock:
            self._load_once()
            taken, self._tab_ids = self._tab_ids, {}
            return taken
