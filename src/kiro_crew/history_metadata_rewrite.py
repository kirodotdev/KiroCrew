"""Replace a transcript's metadata line while the chat goes on writing.

Only line 0 changes, but the new file holds every row, so it takes longer to write and to sync
the longer the chat is, and every writer of the chat waits on its lock. So the new file is
made with no lock held (:func:`_stage`). The lock covers the proof that it still is the chat
with another line 0 (:meth:`_Copy.holds`), the rename, and what must follow the rename.

The proof compares the copied rows with the rows of the file, byte for byte. The size and the
times of the file would not do: an edit in place can leave both as they were, some file systems
count time in whole seconds, and on Windows a look at a path does not tell when the file last
changed. A chat that goes on only adds rows, so the rows added since the copy are copied after
the others, and no more than those. Any other change throws the copy away. Line 0 is then judged
again and replaced under the lock, from the file as it is there.

Loaded by the first such write: a process that only reads chats does without it. What tests
and callers replace in ``history_rewrite`` is read from there at each call.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO, NamedTuple

from kiro_crew import history_rewrite, history_state_line, history_state_places
from kiro_crew.atomic_write import TRANSCRIPT_REPLACE_BUDGET_SECONDS, discard_replacement
from kiro_crew.owner_only_files import OWNER_ONLY_FILE_MODE
from kiro_crew.transcript_count import rows_in, stored_count

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog
    from kiro_crew.history_rewrite import MetadataLineBuild

#: Chunk size where rows are counted. Smaller than that of the copies: the lines of a chunk are
#: held as text too, and no other thread runs while they are made and looked at.
_COUNT_CHUNK = 1 << 20


def rewrite(
    log: ConversationLog,
    key: str,
    build: MetadataLineBuild,
    validate: Callable[[], None] | None,
) -> None:
    """:func:`~kiro_crew.history_rewrite.rewrite_metadata_line`, which says what it promises."""
    path = log._path(key)
    staged: _Copy | _Text | None = None
    published = False
    # No call runs between the staging and the try whose finally discards what was not published.
    try:
        staged = _stage(path, build)
    except Exception:
        # Staging without the lock only saves time. Whatever stopped it (a read racing a rename,
        # a torn line, a full disk) is judged again under the lock. stage_replacement is its last
        # step and removes its own temp file when it raises, so nothing is staged here.
        staged = None
    try:
        with log._locked(key):
            if validate is not None:
                validate()
            current = log._path(key)
            if staged is not None and current == path and staged.holds(path):
                before = history_rewrite.LineWrite(path)
                # Only now: until the rename a reader of the old file needs what is noted of it.
                with open(staged.name, "rb") as ready:
                    history_state_places.replaced(path, ready.fileno(), *staged.texts)
                published = True  # publish_replacement owns the file from here
                history_rewrite.publish_replacement(
                    staged.name, path, budget_s=TRANSCRIPT_REPLACE_BUDGET_SECONDS
                )
                before.done(log, key, staged.lines)
            else:
                # Free the stale copy before another is written, so the disk never needs room
                # for two.
                if staged is not None:
                    discard_replacement(staged.name)
                    staged = None
                path = current
                if not _replace_locked(log, key, path, build):
                    return
    except BaseException:
        # published hands the staged file over before publish_replacement enters
        # its own try, so an interrupt in that gap reaches neither its cleanup nor
        # the finally below. Discarding a name the rename already moved is a no-op.
        if published and staged is not None:
            discard_replacement(staged.name)
        raise
    finally:
        if staged is not None and not published:
            discard_replacement(staged.name)
    history_rewrite.fsync_dir(path.parent, best_effort=True)


def _replace_locked(log: ConversationLog, key: str, path: Path, build: MetadataLineBuild) -> bool:
    """Replace line 0 of *path* under the lock. False when *build* writes nothing."""

    def line(head: str) -> bytes | None:
        return build(path, head, lambda enough: _rows(path, enough))

    budget = TRANSCRIPT_REPLACE_BUDGET_SECONDS
    written = history_rewrite.replace_line(
        log, key, path, line, fsync=True, replace_budget_s=budget
    )
    if written is not None:
        return written
    content = _whole_file_content(build, path, history_rewrite._snapshot(path))
    if content is None:
        return False
    before = history_rewrite.LineWrite(path)
    history_rewrite.rewrite_transcript(path, content)
    before.done(log, key, None)
    return True


def _stage(path: Path, build: MetadataLineBuild) -> _Copy | _Text | None:
    """Make the new file beside *path*, synced, with no lock held. None when *build* writes nothing.

    The rows are copied in chunks, so a long transcript is not held in memory several times
    over for a one-line change. A file the chunked copy cannot reproduce exactly (see
    ``history_rewrite._streamable_head`` and ``_copy_rows``) is built from its whole text.
    """
    read = history_rewrite._streamable_head(path)
    if read is not None:
        try:
            return _stage_copy(path, read, build)
        except history_rewrite._NotStreamable:
            pass  # its text is built below
    data = history_rewrite._snapshot(path)
    seen = _digest(data)
    content = _whole_file_content(build, path, data)
    del data
    if content is None:
        return None
    # Owner-only on every root, as rewrite_transcript writes it.
    name = history_rewrite.stage_replacement(path, content, mode=OWNER_ONLY_FILE_MODE)
    return _Text(name, seen, content)


class _Copy(NamedTuple):
    """A staged file: a new line 0, and the rows of the transcript copied in chunks."""

    name: str
    #: Line 0 of the transcript, as bytes and as the text the new one was built from.
    read: tuple[bytes, str]
    new_head: bytes
    #: Where the copied rows end in the transcript.
    end: int
    #: Whether every byte up to there was copied. Else state lines were left out.
    whole: bool
    #: At least so many rows must be there, or 0 when that was found in the copy.
    rows: int

    texts: tuple[bytes, ...] = ()

    @property
    def lines(self) -> tuple[bytes, bytes]:
        """The first line as it was and as it is, for rows that stay as they are."""
        return self.read[0], self.new_head

    def holds(self, path: Path) -> bool:
        """Under the lock: whether this is *path* with a new line 0. Takes in the rows added since."""
        head_raw = self.read[0]
        try:
            if history_rewrite._streamable_head(path) != self.read:
                return False
            if _stored_rows(path, head_raw) < self.rows:
                return False
            with open(path, "rb") as now, open(self.name, "rb") as copy:
                now.seek(len(head_raw))
                copy.seek(len(self.new_head))
                copied = _chunks(now, self.end - len(head_raw))
                for rows in copied if self.whole else history_state_line.rows_only(copied):
                    if copy.read(len(rows)) != rows:
                        return False
                if copy.read(1):
                    return False
                now.seek(self.end - 1)
                last, more = now.read(1), now.read(1)
            if not more:
                return True
            if last != b"\n":
                return False  # the last row goes on, so it was not copied as it is
            with open(self.name, "ab", buffering=0) as copy:
                history_rewrite._copy_rows(path, head_raw, copy.fileno(), self.end)
                os.fsync(copy.fileno())
            return True
        except (OSError, history_rewrite._NotStreamable):
            return False


class _Text(NamedTuple):
    """A staged file that was built from the whole transcript in memory, whose rows may differ."""

    name: str
    #: The :func:`_digest` of the transcript it was built from.
    seen: bytes | None
    content: bytes

    lines: None = None

    @property
    def texts(self) -> tuple[bytes, ...]:
        """What of it is in memory (``history_state_places.replaced``)."""
        return (self.content,)

    def holds(self, path: Path) -> bool:
        """Under the lock: whether *path* still has the bytes this was built from."""
        return _digest(history_rewrite._snapshot(path)) == self.seen


def _stage_copy(path: Path, read: tuple[bytes, str], build: MetadataLineBuild) -> _Copy | None:
    """:func:`_stage` for a file whose rows are copied in chunks; *read* is its line 0.

    When the new line counts on rows that are there, the copy is what must have them: it is what
    the chat will hold. So *build* is told that they are, and the stored count is asked under
    the lock. Without one the rows are counted in the copy. Too few of them stop the staging.
    """
    head_raw, head = read
    asked = 0

    def rows(enough: int) -> int:
        nonlocal asked
        asked = max(asked, enough)
        return enough

    new_head = build(path, head, rows)
    if new_head is None:
        return None
    end, whole = 0, True
    stored = _stored_rows(path, head_raw) >= asked

    def copy_rows(fd: int) -> None:
        nonlocal end, whole
        end = history_rewrite._copy_rows(path, head_raw, fd)
        whole = os.lseek(fd, 0, os.SEEK_CUR) - len(new_head) == end - len(head_raw)
        if not stored:
            with os.fdopen(os.dup(fd), "rb") as copy:
                copy.seek(len(new_head))
                if _count_rows(copy) < asked:
                    raise LookupError("the transcript has fewer rows than its new line counts on")

    # Owner-only on every root, as rewrite_transcript writes it.
    name = history_rewrite.stage_replacement(
        path, new_head, mode=OWNER_ONLY_FILE_MODE, on_staged=copy_rows
    )
    return _Copy(name, read, new_head, end, whole, asked if stored else 0)


def _chunks(src: BinaryIO, left: int) -> Iterator[bytes]:
    """The next *left* bytes of *src*, or as many as there are, one chunk at a time."""
    while left > 0 and (chunk := src.read(min(left, history_rewrite._STREAM_CHUNK))):
        left -= len(chunk)
        yield chunk


def _rows(path: Path, enough: int) -> int:
    """How many rows follow line 0 of *path*, or a lower number that is *enough*."""
    with open(path, "rb") as src:
        stored = _stored_rows(path, src.readline())
        return stored if stored >= enough else _count_rows(src)


def _stored_rows(path: Path, head_raw: bytes) -> int:
    """At least so many rows follow *head_raw*, as the count stored for *path* says; 0 without one.

    A row here is any line that is not blank. Each message is one, and the count is of messages.
    """
    stored = stored_count(path)
    return 0 if stored is None else stored - rows_in(head_raw)


def _count_rows(src: BinaryIO) -> int:
    """How many of the lines from here to the end of *src* are not blank and no state line."""

    def filled(data: bytes) -> int:
        lines = data.decode("utf-8", errors="replace").splitlines()
        return sum(map(bool, map(str.strip, lines)))

    count = 0
    cut: list[bytes] = []  # the line that goes on in the next chunk
    chunks = iter(lambda: src.read(_COUNT_CHUNK), b"")
    for chunk in history_state_line.rows_only(chunks):
        lines, newline, rest = chunk.rpartition(b"\n")
        if newline:
            count += filled(b"".join([*cut, lines]))
            cut.clear()
        cut.append(rest)
    return count + filled(b"".join(cut))


def _digest(data: bytes | None) -> bytes | None:
    return None if data is None else hashlib.blake2b(data, digest_size=32).digest()


def _whole_file_build(build: MetadataLineBuild, path: Path, text: str | None) -> bytes | None:
    """*build* on a file held whole in memory: the whole replacement, or ``None``."""
    if text is None:
        head = None
        rest: list[str] = []
    else:
        lines = text.splitlines(keepends=True)
        head = lines[0] if lines else ""
        rest = lines[1:]
    new_head = build(path, head, lambda _enough: sum(1 for ln in rest if ln.strip()))
    if new_head is None:
        return None
    return new_head + "".join(rest).encode("utf-8")


def _whole_file_content(build: MetadataLineBuild, path: Path, data: bytes | None) -> bytes | None:
    """:func:`_whole_file_build` on *data*, keeping rows that are not UTF-8 byte for byte.

    *data* is folded first: its state goes on line 0 and its state lines go out.
    """
    from kiro_crew.history_projection import _head_and_undecodable_rows

    data = history_state_line.folded(data) if data else data
    split = _head_and_undecodable_rows(data) if data else None
    if split is None:
        return _whole_file_build(build, path, _as_text(data))
    head, rest = split
    rows = rest.decode("utf-8", errors="replace").splitlines()
    new_head = build(path, head, lambda _enough: sum(1 for ln in rows if ln.strip()))
    return None if new_head is None else new_head + rest


def _as_text(data: bytes | None) -> str | None:
    # What Path.read_text() returns (UTF-8 with universal newlines), except a
    # first line that is not UTF-8 becomes a blank placeholder, so a metadata
    # write can rebuild that line instead of raising. Later rows decode strictly;
    # _whole_file_content takes rows that are not UTF-8 before this is reached.
    if data is None:
        return None
    from kiro_crew.history_projection import _split_transcript_bytes

    return "".join(_split_transcript_bytes(data))
