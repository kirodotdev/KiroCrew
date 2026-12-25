"""Transcript rewrites for conversation history.

``ConversationLog`` is the identity-bearing owner of transcript paths, locks,
cache generations, and all mutable state.  This module holds the synced
whole-file replace (:func:`rewrite_transcript`), two metadata-line rewrite
helpers (:func:`rewrite_metadata_line`, :func:`rewrite_head_streaming`), and the
two housekeeping workflows, compaction and size-based rotation
(:class:`HistoryRewriteCoordinator`).  Only facade bindings with established
post-construction patch consumers are looked up at call time.
"""

from __future__ import annotations

import codecs
import contextlib
import contextvars
import hashlib
import json
import logging
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew.atomic_write import (
    TRANSCRIPT_REPLACE_BUDGET_SECONDS,
    atomic_write,
    discard_replacement,
    fsync_dir,
    publish_replacement,
    stage_replacement,
)
from kiro_crew.history_files import _start_cleanup
from kiro_crew.history_metadata_line import ROWS_BEFORE_WINDOW_KEY
from kiro_crew.owner_only_files import OWNER_ONLY_FILE_MODE
from kiro_crew.transcript_count import message_row

if TYPE_CHECKING:
    from kiro_crew.history import ConversationLog


_HISTORY_LOGGER = logging.getLogger("kiro_crew.history")


def rewrite_transcript(path: Path, content: str | bytes) -> None:
    """Replace a whole transcript file with *content*, synced before the rename.

    Every history-store rename over a transcript goes through here (the
    dashboard save in ``chat_persistence`` keeps its own ``fsync=True`` call).
    Without ext4's ``auto_da_alloc`` an unsynced file renamed over the old one
    can come back empty after a power loss, so there is no ``fsync`` switch.
    The mode is owner-only on every root: a transcript outside the data home
    (an eval workspace) would otherwise follow the umask and widen.

    The rename carries ``TRANSCRIPT_REPLACE_BUDGET_SECONDS`` so a Windows reader
    holding the file open does not defeat it. The budget is spent only off the
    event loop; on the loop ``replace_with_retry`` re-raises at once.
    """
    atomic_write(
        path,
        content,
        fsync=True,
        mode=OWNER_ONLY_FILE_MODE,
        replace_budget_s=TRANSCRIPT_REPLACE_BUDGET_SECONDS,
    )


#: Chunk size for :func:`rewrite_head_streaming`'s copy of the rows.
_STREAM_CHUNK = 1 << 20


class _NotStreamable(Exception):
    """A row holds a byte the whole-file path treats differently; use that path."""


def _streamable_head(path: Path) -> tuple[bytes, str] | None:
    """``(line 0 as bytes, as text)`` when the rows after it can be copied in chunks.

    None for a file that is absent, has no row after line 0, or whose line 0 is
    not UTF-8 or holds another ``splitlines`` boundary. A line 0 ending in
    ``\\r\\n`` (``append_line`` on Windows) comes back as text ending in ``\\n``,
    as the whole-file read's universal newlines give it.
    """
    try:
        with open(path, "rb") as src:
            head_raw = src.readline()
            has_rows = bool(src.peek(1))
    except FileNotFoundError:
        return None
    if not head_raw.endswith(b"\n") or not has_rows:
        return None
    try:
        head = head_raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if head.endswith("\r\n"):
        head = head[:-2] + "\n"
    if "\r" in head or len(head.splitlines()) != 1:
        return None
    return head_raw, head


class KeepHead:
    """The type of :data:`KEEP_HEAD`."""


#: Returned by a ``replace_head`` callback for a line 0 that stays as it is.
KEEP_HEAD = KeepHead()


def _copy_rows(path: Path, head_raw: bytes, fd: int | None, digest: Any = None) -> None:
    """Write the rows after *head_raw* in *path* to *fd*, one chunk at a time.

    *fd* ``None`` writes nothing and only runs the checks below.

    Raises :class:`_NotStreamable` when line 0 differs from *head_raw*, or a row
    holds a ``\\r`` not followed by ``\\n`` or bytes that are not UTF-8. A
    ``\\r\\n`` row end is copied as it is. *digest*, when given, is fed every
    byte of *path*, line 0 included.
    """
    decoder = codecs.getincrementaldecoder("utf-8")()
    # A chunk that ends in "\r" is checked against the next chunk's first byte.
    pending_cr = False
    with open(path, "rb") as src:
        if src.read(len(head_raw)) != head_raw:
            raise _NotStreamable
        if digest is not None:
            digest.update(head_raw)
        while chunk := src.read(_STREAM_CHUNK):
            if pending_cr and not chunk.startswith(b"\n"):
                raise _NotStreamable
            pending_cr = chunk.endswith(b"\r")
            if chunk.count(b"\r") != chunk.count(b"\r\n") + pending_cr:
                raise _NotStreamable
            # Rows are written ASCII-escaped, so the decode check is
            # usually skipped; a sequence split across chunks is still fed.
            if not chunk.isascii() or decoder.getstate()[0]:
                try:
                    decoder.decode(chunk)
                except UnicodeDecodeError:
                    raise _NotStreamable from None
            if digest is not None:
                digest.update(chunk)
            if fd is None:
                continue
            view = memoryview(chunk)
            while view:
                view = view[os.write(fd, view) :]
    if pending_cr:
        raise _NotStreamable
    try:
        decoder.decode(b"", final=True)
    except UnicodeDecodeError:
        raise _NotStreamable from None


def rewrite_head_streaming(
    path: Path,
    replace_head: Callable[[str], bytes | KeepHead | None],
    *,
    fsync: bool,
    replace_budget_s: float | None,
) -> bool | None:
    """Replace line 0 of *path*, copying the rows after it in fixed-size chunks.

    Gives the same bytes as reading the file, splitting it with
    ``splitlines(keepends=True)``, swapping ``lines[0]`` and joining it again, but
    holds one chunk of the transcript at a time instead of several whole copies.
    The one difference: ``\\r\\n`` row ends (the rows ``append_line`` writes on
    Windows) are kept as they are, where the whole-file read turns them into
    ``\\n``. *replace_head* gets line 0 as text and returns the new line 0 as
    bytes, or ``None`` to write nothing (then this returns False). It returns
    :data:`KEEP_HEAD` for a line 0 that would be written back unchanged: the
    rows still get every check the copy makes, nothing is written, and this
    returns False, or None when a check fails. Returns None,
    having written nothing, for a file the chunked copy cannot handle: one that
    is absent or has no row after line 0, a line 0 that is not UTF-8 or holds
    another ``splitlines`` boundary, and rows with a ``\\r`` not followed by
    ``\\n`` (the whole-file read translates it) or bytes that are not UTF-8 (it
    raises on them). The caller then takes its whole-file path. The caller holds
    the transcript lock.
    """
    # No handle on *path* may be open when atomic_write renames over it: on
    # Windows os.replace cannot swap a file another handle holds. So line 0 is
    # read in its own block, and copy_rows reopens the file and closes it before
    # on_staged returns. The caller's lock keeps the file still in between.
    read = _streamable_head(path)
    if read is None:
        return None
    head_raw, head = read
    new_head = replace_head(head)
    if new_head is None:
        return False
    if isinstance(new_head, KeepHead):
        try:
            _copy_rows(path, head_raw, None)
        except _NotStreamable:
            return None
        return False

    def copy_rows(fd: int) -> None:
        _copy_rows(path, head_raw, fd)
        if fsync:
            os.fsync(fd)

    try:
        atomic_write(
            path,
            new_head,
            mode=OWNER_ONLY_FILE_MODE,
            replace_budget_s=replace_budget_s,
            on_staged=copy_rows,
        )
    except _NotStreamable:
        return None
    return True


#: Marks a snapshot the unlocked pass could not take, so it never matches.
_UNREAD = object()


def _file_identity(path: Path) -> tuple[int, int, int] | None:
    """``(inode, size, mtime_ns)`` of *path*, or ``None`` when it cannot be read."""
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_ino, st.st_size, st.st_mtime_ns)


def _drop_unlanded_archive(
    archived: Path | None, path: Path, before: tuple[int, int, int] | None
) -> None:
    """Remove *archived* when the rewrite of *path* that just raised did not land.

    The transcript is unchanged when its identity still equals *before*, so the
    archive is a second copy of rows it still holds. Removing it keeps a lasting
    rewrite fault (a full disk) from adding one more copy on every retry. A
    rewrite that replaced the file before raising keeps the archive: it is then
    their only copy.
    """
    if archived is None or before is None or _file_identity(path) != before:
        return
    try:
        os.unlink(archived)
    except OSError:
        _HISTORY_LOGGER.warning(
            "Could not remove the archive %s of a rewrite that did not land",
            archived,
            exc_info=True,
        )


#: The rows an append leaves in an open tab's unstamped file: twice what a restore
#: loads (``chat_persistence._WINDOW_ROWS``), so a window loaded shortly before stays.
_UNSTAMPED_KEEP_ROWS = 1000


def _rows_before_window(metadata_line: str) -> int | None:
    """The ``rows_before_window`` a dashboard save stamped on *metadata_line*, or None."""
    try:
        value = json.loads(metadata_line).get(ROWS_BEFORE_WINDOW_KEY)
    except (ValueError, RecursionError, AttributeError):
        return None
    return value if type(value) is int and value >= 0 else None


def _tab_closed(metadata_line: str) -> bool:
    """Whether *metadata_line* marks its tab closed for good, so no open window is on the file."""
    try:
        return bool(json.loads(metadata_line).get("closed"))
    except (ValueError, RecursionError, AttributeError):
        return False


def _tab_bound(metadata_line: str) -> bool:
    """Whether an open tab's save wrote *metadata_line*: ``tab_id``, ``memory_mode``, no ``closed``.

    Every tab save writes both. An append that creates a tab's file writes the
    ``tab_id`` alone, so a file only appends ever wrote does not read as saved.
    A tab closed for good (``closed``, which restore skips) has no window to
    write back, so its file rotates on appends as any other.
    """
    try:
        meta = json.loads(metadata_line)
        value = meta.get("tab_id")
    except (ValueError, RecursionError, AttributeError):
        return False
    return (
        isinstance(value, str) and bool(value) and "memory_mode" in meta and not meta.get("closed")
    )


def _stored_marker(metadata: dict) -> int:
    marker = metadata.get("last_consolidated")
    return marker if type(marker) is int else 0


def _commit_segment(
    metadata: dict,
    earlier: list[Path],
    stem: str,
    segment: Path | None,
    holders: list[Path],
    reused: list[str],
) -> int:
    """Name in *metadata* the newest segment whose rows are out of the file.

    *segment* is the one just written, else the newest of *holders*, which already had
    every row; the name never moves back. A segment between the last named one and
    this, holding none of these rows, is left by a rotation killed before its rewrite:
    its rows stayed and are archived again, so it is noted to be passed over.

    Returns how many rows a holder newer than the last named segment has besides the
    *reused* ones: the marker must count past them to reach the rows that leave.
    """
    from kiro_crew.history_archive_text import oldest_first

    previous = metadata.get("archived_through")
    if not isinstance(previous, str):
        previous = None
    newest = oldest_first(holders, stem)[-1] if holders else None
    last = None
    fresh = holders
    if previous is not None and (reference := segment or newest) is not None:
        last = reference.parent / previous
        order = oldest_first({*holders, last}, stem)
        fresh = order[order.index(last) + 1 :]
    named = segment or newest
    if named is None:
        return 0
    if segment is None and last is not None and not fresh:
        named = last
    # With the marker at 0 or above, no read reaches back past what leaves now.
    if last is not None and segment is not None and _stored_marker(metadata) < 0:
        order = oldest_first({*earlier, last, segment}, stem)
        killed = order[order.index(last) + 1 : order.index(segment)]
        orphans = [p.name for p in killed if p not in holders]
        if orphans:
            present = {p.name for p in earlier}
            noted = metadata.get("archive_skip")
            noted = [n for n in noted if n in present] if isinstance(noted, list) else []
            metadata["archive_skip"] = [*noted, *orphans]
    metadata["archived_through"] = named.name
    return _rows_not_in(fresh, reused)


def _rows_not_in(segments: list[Path], reused: list[str]) -> int:
    """How many rows of *segments* are not lines of *reused*."""
    if not segments:
        return 0
    known = {line.rstrip("\r\n") for line in reused}
    found = 0
    for path in segments:
        try:
            with open(path, encoding="utf-8") as handle:
                next(handle, None)
                found += sum(
                    bool(line.strip()) and line.rstrip("\r\n") not in known for line in handle
                )
        except (OSError, ValueError):
            # Unreadable now: counting further back only reads some rows twice.
            found += len(known)
    return found


def _first_line(path: Path) -> str:
    """*path*'s first line (its metadata line when it has one), or ``""``."""
    try:
        with open(path, encoding="utf-8") as handle:
            line = handle.readline()
    except (OSError, ValueError):
        return ""
    return line if '"_type"' in line else ""


def _leading_row_bytes(path: Path, count: int) -> int | None:
    """The bytes *path*'s first *count* rows take, or ``None`` when no row follows them."""
    with open(path, "rb") as handle:
        handle.readline()
        size = sum(len(handle.readline()) for _ in range(count))
        return size if handle.read(1) else None


def _lf(line: str) -> str:
    """*line* with a CRLF or CR ending read as LF, as a text-mode read gives it."""
    if line.endswith("\r\n"):
        return line[:-2] + "\n"
    return line[:-1] + "\n" if line.endswith("\r") else line


def _rotation_generation(metadata: dict[str, Any]) -> int:
    """The stored ``rotation_generation`` as ``int()`` reads it, or 0 when it cannot."""
    try:
        return int(metadata.get("rotation_generation", 0) or 0)
    except (TypeError, ValueError, OverflowError):
        return 0


def _line_generation(line: str) -> int:
    """The ``rotation_generation`` of the metadata line *line*, or 0 when it has none."""
    try:
        metadata = json.loads(line)
    except (ValueError, RecursionError):
        return 0
    return _rotation_generation(metadata) if isinstance(metadata, dict) else 0


#: ``build(path, head, rows)`` for :func:`rewrite_metadata_line`: *head* is line 0
#: of the file as ``Path.read_text().splitlines(keepends=True)`` gives it (``""``
#: for an empty file, ``None`` when the file is absent; a line 0 that is not UTF-8
#: arrives as a blank placeholder, see :func:`_as_text`). ``rows()`` counts the
#: non-blank lines after it, read only when called. The result is the new line 0
#: as bytes (the rows after it are kept as they are), or ``None`` to write nothing.
MetadataLineBuild = Callable[[Path, "str | None", Callable[[], int]], "bytes | None"]


def _snapshot(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _digest(data: bytes | None) -> bytes | None:
    return None if data is None else hashlib.blake2b(data, digest_size=32).digest()


def _file_digest(path: Path) -> bytes | None:
    """:func:`_digest` of the file's bytes, read one chunk at a time."""
    try:
        src = open(path, "rb")
    except FileNotFoundError:
        return None
    digest = hashlib.blake2b(digest_size=32)
    with src:
        while chunk := src.read(_STREAM_CHUNK):
            digest.update(chunk)
    return digest.digest()


def _whole_file_build(build: MetadataLineBuild, path: Path, text: str | None) -> bytes | None:
    """*build* on a file held whole in memory: the whole replacement, or ``None``."""
    if text is None:
        head = None
        rest: list[str] = []
    else:
        lines = text.splitlines(keepends=True)
        head = lines[0] if lines else ""
        rest = lines[1:]
    new_head = build(path, head, lambda: sum(1 for ln in rest if ln.strip()))
    if new_head is None:
        return None
    return new_head + "".join(rest).encode("utf-8")


def _stage_streamed(path: Path, build: MetadataLineBuild) -> tuple[str | None, object] | None:
    """Stage the replacement without holding the transcript in memory, no lock held.

    Returns ``(staged name, digest of the bytes it was built from)``, or
    ``(None, _UNREAD)`` when build wrote nothing or the file changed between the
    row count and the copy; either way the caller judges again under the lock.
    None for a file only the whole-file path reproduces exactly (see
    :func:`_streamable_head`, :func:`_copy_rows`).
    """
    read = _streamable_head(path)
    if read is None:
        return None
    head_raw, head = read
    counted: dict[str, Any] = {}

    def rows() -> int:
        if not counted:
            digest = hashlib.blake2b(digest_size=32)
            count = 0
            with open(path, "rb") as src:
                if src.readline() != head_raw:
                    raise _NotStreamable
                digest.update(head_raw)
                for raw in src:
                    digest.update(raw)
                    count += sum(1 for ln in raw.decode("utf-8").splitlines() if ln.strip())
            counted["count"], counted["digest"] = count, digest.digest()
        return counted["count"]

    try:
        new_head = build(path, head, rows)
        if new_head is None:
            # Nothing is staged, so rewrite_metadata_line runs build again
            # under the lock.
            return None, _UNREAD
        digest = hashlib.blake2b(digest_size=32)

        def copy_rows(fd: int) -> None:
            _copy_rows(path, head_raw, fd, digest)

        # Owner-only on every root, as rewrite_transcript writes it.
        staged = stage_replacement(path, new_head, mode=OWNER_ONLY_FILE_MODE, on_staged=copy_rows)
    except (_NotStreamable, UnicodeDecodeError):
        return None
    seen = digest.digest()
    if counted and counted["digest"] != seen:
        # The rows were counted on other bytes than the ones copied.
        discard_replacement(staged)
        return None, _UNREAD
    return staged, seen


def _as_text(data: bytes | None) -> str | None:
    # What Path.read_text() returns (UTF-8 with universal newlines), except a
    # first line that is not UTF-8 becomes a blank placeholder, so a metadata
    # write can rebuild that line instead of raising. Later rows decode strictly.
    if data is None:
        return None
    # Lazy: history_projection imports this module.
    from kiro_crew.history_projection import _split_transcript_bytes

    return "".join(_split_transcript_bytes(data))


#: The check :func:`commit_check` installs for the metadata rewrites it wraps.
_COMMIT_CHECK: contextvars.ContextVar[Callable[[], None] | None] = contextvars.ContextVar(
    "kiro_crew_history_commit_check", default=None
)


@contextlib.contextmanager
def commit_check(validate: Callable[[], None]) -> Iterator[None]:
    """Run *validate* under the session lock before each metadata rewrite in this block commits.

    For a caller whose claim (a consolidation lease) must still hold at the moment
    of the rename: the replacement is staged and synced with no lock held, and
    *validate* runs first inside the commit lock, so a raise there commits nothing.
    """
    token = _COMMIT_CHECK.set(validate)
    try:
        yield
    finally:
        _COMMIT_CHECK.reset(token)


def rewrite_metadata_line(
    log: ConversationLog,
    key: str,
    build: MetadataLineBuild,
    validate: Callable[[], None] | None = None,
) -> None:
    """Replace a transcript whose metadata line changed, syncing outside the session lock.

    The sync grows with the transcript and every session writer waits on the
    lock, so ``build`` runs on an unlocked read and the result is staged and
    synced first. Under the lock the file must still hold exactly the bytes
    ``build`` read (compared by digest); any difference discards the stage and
    reruns ``build`` under the lock, so nothing that landed in between is lost.
    The directory is synced after release, best effort: either complete file
    keeps every row.

    The rows after line 0 are copied in chunks, so a long transcript is not held
    in memory several times over for a one-line change. A file the chunked copy
    cannot reproduce exactly, and the rebuild under the lock, take the whole file.

    *validate* (default: the one :func:`commit_check` installed, if any) runs first
    under the lock; when it raises, the staged file is discarded and nothing is
    written.
    """
    if validate is None:
        validate = _COMMIT_CHECK.get()
    path = log._path(key)
    seen: object = _UNREAD
    staged: str | None = None
    # Resolved before staging, so no call runs between the staging pass and the
    # try whose finally discards an unpublished staged file.
    facade = _history_facade()
    published = False
    try:
        streamed = _stage_streamed(path, build)
        if streamed is not None:
            staged, seen = streamed
        else:
            data = _snapshot(path)
            seen = _digest(data)
            content = _whole_file_build(build, path, _as_text(data))
            del data
            if content is not None:
                # Owner-only on every root, as rewrite_transcript writes it.
                staged = stage_replacement(path, content, mode=OWNER_ONLY_FILE_MODE)
    except Exception:
        # The unlocked pass is an optimisation. Whatever stopped it (a read racing
        # a rename, a torn line, a full disk) is judged again under the lock.
        # stage_replacement is its last step and removes its own temp file when
        # it raises, so nothing is staged here.
        seen = _UNREAD
    try:
        with log._locked(key):
            if validate is not None:
                validate()
            current_path = log._path(key)
            if (
                staged is not None
                and current_path == path
                and seen is not _UNREAD
                and _file_digest(current_path) == seen
            ):
                prev_mtime = facade._safe_mtime(path)
                published = True  # publish_replacement owns the file from here
                publish_replacement(staged, path, budget_s=TRANSCRIPT_REPLACE_BUDGET_SECONDS)
            else:
                # Free the stale staged copy before writing a new one, so the
                # fallback never needs room for two whole-transcript copies.
                if staged is not None:
                    discard_replacement(staged)
                    staged = None
                path = current_path
                content = _whole_file_build(build, path, _as_text(_snapshot(path)))
                if content is None:
                    return
                prev_mtime = facade._safe_mtime(path)
                rewrite_transcript(path, content)
            facade._restore_mtime(path, prev_mtime)
            # Inside the lock, so no reader publishes the old line under the new
            # generation.
            log._invalidate_cache(key)
    except BaseException:
        # published hands the staged file over before publish_replacement enters
        # its own try, so an interrupt in that gap reaches neither its cleanup nor
        # the finally below. Discarding a name the rename already moved is a no-op.
        if published and staged is not None:
            discard_replacement(staged)
        raise
    finally:
        if staged is not None and not published:
            discard_replacement(staged)
    fsync_dir(path.parent, best_effort=True)


def _history_facade() -> Any:
    """Return the facade lazily, after its component imports have completed."""
    from kiro_crew import history

    return history


def _facade_session_max_bytes() -> int:
    """Honor post-construction rebinds of the rotation byte budget."""
    return int(_history_facade()._SESSION_MAX_BYTES)


def _facade_session_keep_lines() -> int:
    """Read the paired rotation line budget from the compatibility facade."""
    return int(_history_facade()._SESSION_KEEP_LINES)


def _facade_archive_lines(
    key: str,
    lines: list[str],
    reason: str,
    *,
    base: Path | None = None,
    retain: bool = False,
    damaged: bool = False,
) -> Path | None:
    """Honor post-construction patches of the facade archive helper."""
    extra = {name: True for name, on in (("retain", retain), ("damaged", damaged)) if on}
    return _history_facade()._archive_lines(key, lines, reason, base=base, **extra)


def save_rotation_limit(path: Path, older: int) -> int:
    """The *older* rows ahead of a slot's window when the file is due, or 0.

    Read from the file's size alone, so a save this holds back does not read the whole
    file under the lock.
    """
    # A prefix shorter than the rows a rotation keeps would cut a segment of a few
    # rows: it waits until it is worth one.
    if older < _facade_session_keep_lines():
        return 0
    try:
        return older if path.stat().st_size > _facade_session_max_bytes() else 0
    except OSError:
        return 0


class HistoryRewriteCoordinator:
    """Coordinate transcript compaction rewrites and bounded rotation.

    The coordinator intentionally stores only the facade owner.  Locking,
    paths, metadata reads, cache state, and invalidation generations stay on
    the real ``ConversationLog`` object.
    Calls between facade entry points route back through that owner so replacing
    ``_rewrite_session_locked`` or ``_maybe_rotate`` on an instance remains an
    effective test and diagnostic seam.
    """

    def __init__(self, log: ConversationLog) -> None:
        self._log = log

    def rewrite_session(self, key: str, messages: list[dict]) -> None:
        """Rewrite one session under its cross-process facade lock."""
        with self._log._locked(key):
            # Route through the facade so an instance-level patch remains the
            # seam observed by callers of ``rewrite_session``.
            self._log._rewrite_session_locked(key, messages)

    def _rewrite_session_locked(self, key: str, messages: list[dict]) -> None:
        """Rewrite one locked transcript, archiving only discarded rows."""
        path = self._log._path(key)
        self._log._dir.mkdir(parents=True, exist_ok=True)
        # Compaction is housekeeping rather than new activity.  Preserve the
        # pre-write mtime so session recency continues to reflect real appends.
        prev_mtime = _history_facade()._safe_mtime(path)
        before = _file_identity(path)
        archived: Path | None = None

        # Archive only rows the rewrite drops.  Normalized JSON comparison
        # keeps the decision insensitive to object key order while preserving a
        # malformed row in the archive rather than silently deleting it.
        if path.exists():
            old_lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
            if old_lines and '"_type"' in old_lines[0]:
                old_lines = old_lines[1:]
            kept_serialized = {json.dumps(message, sort_keys=True) for message in messages}
            dropped: list[str] = []
            for line in old_lines:
                if not line.strip():
                    continue
                try:
                    normalized = json.dumps(json.loads(line), sort_keys=True)
                except ValueError:
                    dropped.append(line)
                    continue
                if normalized not in kept_serialized:
                    dropped.append(line)
            # Fail CLOSED, as rotation does: the archive is the precondition of
            # the replace below, which removes these rows. Until it lands the
            # transcript holds their only copy, so an archive failure raises and
            # the transcript is left untouched rather than compacted anyway.
            archived = _facade_archive_lines(
                key,
                dropped,
                reason="compact",
                base=self._log._dir,
            )

        # Compaction owns only these four metadata fields.  Rotation identity,
        # retry accounting, and user-facing slot metadata are carried through
        # verbatim so a housekeeping rewrite cannot erase another layer's state.
        original_metadata = self._log.get_metadata(key) or {}
        metadata = {
            "_type": "metadata",
            "created_at": original_metadata.get(
                "created_at",
                _history_facade().metadata_now_iso(),
            ),
            "last_consolidated": original_metadata.get("last_consolidated", 0),
            "compacted_at": _history_facade().metadata_now_iso(),
        }
        _history_facade().carry_unowned_metadata(
            metadata,
            original_metadata,
            _history_facade()._COMPACT_OWNED_META_KEYS,
        )

        # Preserve the facade's JSONL byte format: default json.dumps spacing,
        # default ensure_ascii behavior, one LF per row, and a trailing LF.
        lines = [json.dumps(metadata) + "\n"]
        lines.extend(json.dumps(message) + "\n" for message in messages)
        # Synced before the rename (rewrite_transcript): the dropped rows are only
        # in the archive now, and an unsynced replacement can come back empty after
        # a power loss, taking the kept rows with it.
        try:
            rewrite_transcript(path, "".join(lines))
        except Exception:
            _drop_unlanded_archive(archived, path, before)
            raise
        _history_facade()._restore_mtime(path, prev_mtime)
        self._log._invalidate_cache(key)

    def _waits_for_expiry(self, path: Path, drop_limit: int) -> bool:
        """Whether the segment the last save of *path* waited for still holds other rows.

        It does while it is there, unmarked, and *drop_limit*, the rows this save may
        drop, is below the count at which the live file has let go of all it holds. A
        rotation or a rewrite, by any writer, moves the live rows, so it ends the wait.
        Asked on each save of a chat over the size cap, so it reads one line. It asks for
        the hourly sweep: only an archive write does otherwise, and a chat that waits
        writes none.
        """
        from kiro_crew.history_archive_text import _segment_key

        waited = self._log.rotation_waits.get(path.stem)
        if waited is None:
            return False
        segment, key, enough, generation = waited
        if (
            (enough is None or drop_limit < enough)
            and _segment_key(segment) == key
            and _line_generation(_first_line(path)) == generation
        ):
            _start_cleanup(self._log._dir)
            return True
        del self._log.rotation_waits[path.stem]
        return False

    def _maybe_rotate(self, path: Path, key: str, *, drop_at_most: int | None = None) -> int:
        """Rotate an oversized transcript while its facade lock is held.

        ``key`` is the logical spelling used by cache readers.  The path stem is
        lossy, so invalidation must use ``key`` even though archive filenames
        continue to use ``path.stem`` for byte-compatible behavior.

        ``drop_at_most`` bounds how many of the oldest rows may leave the file. A
        slot save passes its frozen-prefix count, so the rows its open window
        holds always stay in the live file, whatever their size. The segment such
        a save cuts is marked ``retain``: archive retention leaves it, as it leaves
        rows in the live file, and only deleting the chat removes it. So are the
        segments that already hold rows it drops, which it does not archive again. It
        waits while such a segment also holds a row it does not drop.

        Returns how many message rows left the live file (0 when it did not rotate).
        """
        # The most rows that may leave: a save's own prefix count, or the one a
        # dashboard save stamped on the file. Only a save's own marks the segment.
        drop_limit = drop_at_most
        if drop_at_most is not None:
            drop_limit = save_rotation_limit(path, drop_at_most)
            if not drop_limit or self._waits_for_expiry(path, drop_limit):
                return 0
        else:
            try:
                if path.stat().st_size <= _facade_session_max_bytes():
                    return 0
            except OSError:
                return 0
            # What keeps the file whole is judged from its first lines too: every
            # append asks, and a whole read would repeat until the tab's next save.
            first = _first_line(path)
            stamp = None if _tab_closed(first) else _rows_before_window(first)
            if stamp is None and _tab_bound(first):
                # A tab's transcript that no full save stamped yet (written before
                # the stamp existed): its open window is unknown, so it stays whole
                # until the tab's next full save stamps it and rotates it. A tab
                # with nothing to save is noted, so the periodic flush saves it. A
                # file no loaded tab saves is rotated at twice the cap instead.
                self._log.unstamped_tab_files.add(path.stem)
                if path.stat().st_size <= 2 * _facade_session_max_bytes():
                    return 0
            if stamp is not None and stamp < _facade_session_keep_lines():
                # Too few rows ahead of the window for a segment, and the rest fits.
                ahead = _leading_row_bytes(path, stamp)
                if ahead is not None and path.stat().st_size - ahead <= _facade_session_max_bytes():
                    return 0

        # Rotation follows a genuine append.  Keep that append's mtime instead
        # of restamping the session when the retained tail is rewritten.
        prev_mtime = _history_facade()._safe_mtime(path)
        # Read untranslated, so a line's size here is its size on disk (CRLF on
        # Windows), the unit of the byte budget; rows are kept as a text read
        # gives them.
        with open(path, encoding="utf-8", newline="") as handle:
            text = handle.read()
        crlf = "\r" in text
        disk_lines = text.splitlines(keepends=True)
        del text
        lines = [_lf(line) for line in disk_lines] if crlf else disk_lines
        metadata_line = lines[0] if lines and '"_type"' in lines[0] else ""
        message_lines = lines[1:] if metadata_line else lines[:]
        if not message_lines:
            return 0
        # A file with no metadata line gets one here, so a truncating save pinned
        # at generation 0 sees this rotation too. Built before the rows are picked:
        # its bytes count against the budget.
        new_header = ""
        if not metadata_line:
            header = {
                "_type": "metadata",
                "last_consolidated": 0,
                "rotated_at": _history_facade().metadata_now_iso(),
                "rotation_generation": 1,
            }
            new_header = json.dumps(header) + "\n"
        metadata_bytes = len((metadata_line or new_header).encode("utf-8"))
        if drop_at_most is None and metadata_line:
            # An append's rotation leaves the rows a dashboard save wrote as its
            # open window (and those after it): the tab would write them back next
            # to their archived copy. Not when those rows alone exceed the budget,
            # so a stamp cannot stop the file shrinking, and not once the tab is
            # closed: it has no window to write back.
            closed = _tab_closed(metadata_line)
            stamp = None if closed else _rows_before_window(metadata_line)
            if stamp is None and _tab_bound(metadata_line):
                stamp = max(0, len(message_lines) - _UNSTAMPED_KEEP_ROWS)
            if stamp is not None and stamp < len(message_lines):
                # Measured as on disk: the budget is the file's on-disk size.
                skip = (1 if metadata_line else 0) + stamp
                protected = sum(len(line.encode("utf-8")) for line in disk_lines[skip:])
                disk_metadata = len(disk_lines[0].encode("utf-8")) if metadata_line else 0
                if disk_metadata + protected <= _facade_session_max_bytes():
                    drop_limit = stamp

        def kept_bytes(count: int) -> int:
            return metadata_bytes + sum(
                len(line.encode("utf-8")) for line in message_lines[-count:]
            )

        # First apply the line cap, then shrink the tail until it also fits the
        # byte budget.  This handles sessions made of a few very large rows.
        floor = 1 if drop_limit is None else max(1, len(message_lines) - drop_limit)
        keep_count = max(min(_facade_session_keep_lines(), len(message_lines)), floor)
        while keep_count > floor and kept_bytes(keep_count) > _facade_session_max_bytes():
            keep_count -= 1
        if keep_count >= len(message_lines):
            # A single unsplittable message may exceed the complete budget.
            # Rewriting would drop nothing, so leave the transcript intact.
            return 0

        kept = message_lines[-keep_count:]
        dropped = message_lines[:-keep_count]
        before = _file_identity(path)
        # What this rotation may add to the chat's record of archived rows, judged
        # against the files as they are before it writes. The record is derived
        # data a page read checks again, so a failure here only leaves it out.
        from kiro_crew import history_archive_text

        # A row an earlier rotation already archived (an open tab saved its whole
        # window back into the file) is not archived again: the segment that holds
        # it stays, and a second copy per append is what filled disks. The full
        # read folds such a copy only where it repeats the archive's end, so a
        # second copy of rows from the middle of a segment would show twice.
        try:
            copies, holders = history_archive_text.archived_copies(
                self._log._dir, path.stem, dropped
            )
        except (OSError, RecursionError):
            copies, holders = set(), []
        if drop_at_most is not None and holders:
            # A save's rotation (``retain``) keeps every row it drops past
            # retention, so the segments holding the copies it leaves out are
            # marked to outlive it too. If one cannot be, the save does not
            # rotate: the file stays over budget, and no row is lost or doubled.
            # A mark keeps the whole segment, for good. So one that also holds a row
            # this save does not drop gets none, with retention off too (it can be
            # turned on later): a row only the archive has would outlive its expiry,
            # and a prompt still in the file could not be edited any more. The save
            # waits until that segment is removed, and then archives the rows it left
            # out itself, or until it may drop every row the segment holds.
            try:
                other = history_archive_text.segment_with_other_rows(holders, dropped, kept)
                if other is not None:
                    segment, segment_key, more = other
                    enough = None if more is None else (drop_limit or 0) + more
                    generation = _line_generation(metadata_line)
                    self._log.rotation_waits[path.stem] = segment, segment_key, enough, generation
                    _start_cleanup(self._log._dir)
                    return 0
                history_archive_text.retain_segments(self._log._dir, path.stem, holders)
            except (OSError, ValueError, RecursionError):
                _HISTORY_LOGGER.warning(
                    "Declining to rotate %s: an archived copy could not be retained",
                    path.stem,
                    exc_info=True,
                )
                return 0
        to_archive = [line for i, line in enumerate(dropped) if i not in copies]
        reused = [dropped[i] for i in sorted(copies)]
        try:
            plan = history_archive_text.rotation_plan(self._log._dir, path, to_archive, kept)
        except (OSError, RecursionError):
            plan = None
        # The marker counts message rows, and a damaged line that leaves is not one. A
        # plan exists only for rows that all parse, so the usual rotation parses nothing
        # more here; the rows left out as copies parsed to be matched.
        left = present = sum(bool(line.strip()) for line in dropped)
        if plan is None:
            left = sum(message_row(line) is not None for line in dropped)
        damaged = left != present
        # Listed before anything is written: which segments a killed rotation left
        # is judged from it, and a guess would let their rows be counted.
        try:
            earlier = history_archive_text.rotated_segment_paths(self._log._dir, path.stem)
        except OSError:
            _HISTORY_LOGGER.warning(
                "Declining to rotate %s: the archive cannot be listed", path.stem, exc_info=True
            )
            return 0
        try:
            archived = _facade_archive_lines(
                path.stem,
                to_archive,
                reason="rotate",
                base=self._log._dir,
                retain=drop_at_most is not None,
                damaged=damaged,
            )
        except Exception:
            # Fail closed: until the archive lands this transcript is the rows'
            # only copy, and an oversized file is recoverable where a dropped row
            # is not. Return rather than raise, so a full archive directory does
            # not fail the append that triggered rotation; the transcript is
            # untouched, so the read cache needs no invalidation.
            _HISTORY_LOGGER.warning(
                "Declining to rotate %s: archiving the rotated lines failed",
                path.stem,
                exc_info=True,
            )
            return 0
        history_archive_text.remember_segment(archived, to_archive)

        # Retained row offsets have changed. Move the consolidation marker with them and
        # advance the content identity so any in-flight consolidation or derived
        # sidecar tied to the old body is rejected even though mtime is restored.
        if metadata_line:
            try:
                metadata = json.loads(metadata_line)
                # The marker counts from the first live row, so it moves down by the
                # rows that left. Below 0, that many unread rows are in the archive,
                # where consolidation reads them. The generation below still rejects
                # an in-flight run.
                marker = _stored_marker(metadata)
                twice = _commit_segment(metadata, earlier, path.stem, archived, holders, reused)
                moved = marker - left
                metadata["last_consolidated"] = moved - twice if moved < 0 else moved
                metadata["rotated_at"] = _history_facade().metadata_now_iso()
                generation = _rotation_generation(metadata)
                metadata["rotation_generation"] = generation + 1
                # The message at the marker stayed, so how far consolidation has
                # read into it stays true: carry that position over to the new
                # generation. Among archived rows, one left out as a copy would leave
                # the marker on another message.
                if (marker >= left or not copies) and metadata.get(
                    "consolidation_sub_offset_generation"
                ) == generation:
                    metadata["consolidation_sub_offset_generation"] = generation + 1
                stamp = _rows_before_window(metadata_line)
                if stamp is not None:
                    metadata[ROWS_BEFORE_WINDOW_KEY] = max(0, stamp - len(dropped))
                metadata_line = json.dumps(metadata) + "\n"
            except json.JSONDecodeError:
                pass
        else:
            twice = _commit_segment(header, earlier, path.stem, archived, holders, reused)
            header["last_consolidated"] = -left - twice
            metadata_line = json.dumps(header) + "\n"

        # Synced before the rename, as compaction is: an unsynced replacement can
        # come back empty after a power loss, and the kept rows are in no archive.
        try:
            rewrite_transcript(path, metadata_line + "".join(kept))
        except Exception:
            _drop_unlanded_archive(archived, path, before)
            raise
        _history_facade()._restore_mtime(path, prev_mtime)
        self._log._invalidate_cache(key)
        # Recorded only after the rewrite above took these rows out of the live
        # file. A rotation cut off before this line leaves its segment out of the
        # record, and the read that finds one takes the archive-reading path.
        if plan is not None and archived is not None:
            history_archive_text.record_rotation(self._log._dir, path.stem, archived, plan)
        _HISTORY_LOGGER.info(
            "Rotated session file %s (%d → %d lines)",
            path.name,
            len(lines),
            len(kept) + (1 if metadata_line else 0),
        )
        return len(dropped)


__all__ = ["HistoryRewriteCoordinator"]
