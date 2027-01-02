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
import io
import itertools
import json
import logging
import os
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO

from kiro_crew import (
    history_line_writes,
    history_state_line,
    history_state_places,
    platform_compat,
)
from kiro_crew.atomic_write import (
    TRANSCRIPT_REPLACE_BUDGET_SECONDS,
    atomic_write,
    discard_replacement,
    fsync_dir,
    publish_replacement,
    stage_replacement,
)
from kiro_crew.history_files import _start_cleanup
from kiro_crew.history_late_results import settled
from kiro_crew.history_metadata_line import ROWS_BEFORE_WINDOW_KEY
from kiro_crew.owner_only_files import (
    OWNER_ONLY_FILE_MODE,
    mkdirs_owner_only,
    owner_only_opener,
)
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
        on_staged=lambda fd: history_state_places.replaced(path, fd, content),
    )


#: Infix of the byte-exact copy :func:`_keep_original` keeps of a transcript
#: whose bytes are not all UTF-8: ``transcript.undecodable-<stamp>``.
UNDECODABLE_COPY_INFIX = ".undecodable-"
#: The copy's name before the infix. The folder already names the chat, so the
#: copy's name stays short however long the chat's file name is.
_COPY_STEM = "transcript"


def undecodable_copies(path: Path) -> list[Path]:
    """The byte-exact copies :func:`_keep_original` kept of the transcript *path*."""
    from kiro_crew.chat_attachments import attachments_dir

    adir = attachments_dir(path.parent, path.stem)
    prefix = f"{_COPY_STEM}{UNDECODABLE_COPY_INFIX}"
    # scandir, not glob: glob reads a folder it cannot list as empty, and a
    # caller deciding whether a copy exists must see that failure.
    try:
        with os.scandir(adir) as entries:
            return sorted(adir / e.name for e in entries if e.name.startswith(prefix))
    except FileNotFoundError:
        return []


def is_utf8_file(path: Path) -> bool:
    """Whether every byte of *path* is UTF-8, read one chunk at a time."""
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        with open(path, "rb") as src:
            while chunk := src.read(_STREAM_CHUNK):
                decoder.decode(chunk)
        decoder.decode(b"", final=True)
    except UnicodeDecodeError:
        return False
    return True


def repair_undecodable(log: ConversationLog, key: str) -> None:
    """Rewrite *key*'s transcript as UTF-8 when its rows are not, keeping its original first.

    For a writer that rebuilds the file from text read strictly (the dashboard
    save). Every line stays where it was, a bad byte read as U+FFFD as the full
    read gives it, so a row count the caller took still names the same rows;
    the original goes to a byte-exact copy first. A file whose damage is in line
    0 alone is the save's own corrupt-line heal, and one whose metadata line
    cannot be read is left for the caller, as before. The caller holds *key*'s
    transcript lock.
    """
    path = log._path(key)
    if not path.exists() or is_utf8_file(path):
        return
    data = path.read_bytes()
    _head, _newline, rest = data.partition(b"\n")
    try:
        rest.decode("utf-8")
    except UnicodeDecodeError:
        pass
    else:
        return
    metadata, readable = log.get_metadata_status(key)
    if not readable or not metadata:
        return
    prev_mtime = _history_facade()._safe_mtime(path)
    before = _file_identity(path)
    kept: Path | None = None
    try:
        kept = _keep_original(path, data)
        text = history_state_line.folded(data).decode("utf-8", errors="replace")
        rewrite_transcript(path, text.encode("utf-8"))
    except Exception:
        _drop_unlanded_archive(kept, path, before)
        raise
    _report_kept(key, "repairing", kept)
    _history_facade()._restore_mtime(path, prev_mtime)
    log._invalidate_cache(key)


def _keep_undecodable_copy(path: Path, data: bytes) -> Path:
    """Write *data* to a new owner-only file in *path*'s chat folder, synced.

    The folder is the chat's attachments directory, so the copy lives and dies
    with the chat: a delete, a move to trash, a restore and Session Storage
    already take that folder with the transcript. ``/api/file-raw`` serves only
    image types from it, so it never serves the copy.

    Raises when the copy cannot be made durable, so the caller rewrites nothing:
    until the copy is on disk the transcript holds the only copy of its bytes.
    """
    from kiro_crew.chat_attachments import attachments_dir

    adir = attachments_dir(path.parent, path.stem)
    if platform_compat.is_link_or_junction(adir):
        # A link would carry the chat's bytes outside the session store, where
        # its delete never reaches them.
        raise OSError(f"{adir} is a link; not keeping a copy there")
    mkdirs_owner_only(adir)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    for n in itertools.count():
        suffix = f"-{n}" if n else ""
        candidate = adir / f"{_COPY_STEM}{UNDECODABLE_COPY_INFIX}{stamp}{suffix}"
        try:
            handle = open(candidate, "xb", opener=owner_only_opener)
        except FileExistsError:
            continue
        break
    try:
        with handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        fsync_dir(adir)
        fsync_dir(path.parent)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(candidate)
        raise
    return candidate


def _read_for_rewrite(path: Path) -> tuple[str, bytes | None]:
    """``(path.read_text(encoding="utf-8"), None)``, except bytes that are not UTF-8.

    Those read as U+FFFD, as every transcript reader reads them, so one damaged
    row costs only itself, and the file's bytes come back second. A rewrite of
    that text writes U+FFFD where each byte was, so the caller hands those bytes
    to :func:`_keep_original` before it replaces the file. The text has the chat's
    state on its first line and no state line (``history_state_line``).

    The caller checks the metadata line first (:func:`_require_readable_metadata`).
    """
    data = path.read_bytes()
    try:
        data.decode("utf-8")
        original = None
    except UnicodeDecodeError:
        original = data
    data = history_state_line.folded(data)
    # Universal newlines, as read_text gives them.
    with io.TextIOWrapper(io.BytesIO(data), encoding="utf-8", errors="replace") as text:
        return text.read(), original


def _require_readable_metadata(log: ConversationLog, key: str, original: bytes | None) -> None:
    """Refuse a repairing rewrite of a file whose metadata line cannot be read.

    Compaction and rotation write a new line 0 carrying the old one's
    ``memory_mode``. When ``get_metadata_status`` finds no metadata record on that
    line (bytes that are not UTF-8, cut JSON, a ``\r`` joining it to the next row,
    a blank line, a legacy row) the mode is unknown, and a rebuilt line would read
    a private chat as persistent. So such a file is left as it is, as every file
    that was not UTF-8 was left before.
    """
    if original is None:
        return
    metadata, readable = log.get_metadata_status(key)
    # A readable line that holds no metadata record (a blank line, a legacy
    # row) also leaves the mode unknown: a later line could still be the record.
    if not readable or not metadata:
        raise ValueError(
            f"{key}: bytes that are not UTF-8 and a metadata line that cannot be read; "
            "leaving the transcript as it is"
        )


def _keep_original(path: Path, original: bytes | None) -> Path | None:
    """Keep *original* byte for byte in the chat's folder before a rewrite replaces it."""
    if original is None:
        return None
    return _keep_undecodable_copy(path, original)


def _report_kept(key: str, action: str, kept: Path | None) -> None:
    """Say, once the rewrite landed, that a repair replaced bytes and where the original is."""
    if kept is None:
        return
    _HISTORY_LOGGER.warning(
        "history: %s %s: bytes that are not UTF-8 were written back as U+FFFD; "
        "the original file is kept as %s",
        action,
        key,
        kept,
    )


#: Chunk size for :func:`rewrite_head_streaming`'s copy of the rows.
_STREAM_CHUNK = 1 << 20


class _NotStreamable(Exception):
    """A row holds a byte the whole-file path treats differently; use that path."""


def _streamable_head(path: Path) -> tuple[bytes, str] | None:
    """``(line 0 as bytes, as text)`` when the rows after it can be copied in chunks.

    The text has the chat's current state (``history_state_line``), as every new line 0
    must: :func:`_copy_rows` leaves the state lines out.

    None for a file that is absent, has no row after line 0, or whose line 0 is
    not UTF-8 or holds another ``splitlines`` boundary. A line 0 ending in
    ``\\r\\n`` (``append_line`` on Windows) comes back as text ending in ``\\n``,
    as the whole-file read's universal newlines give it.
    """
    try:
        with open(path, "rb") as src:
            head_raw = src.readline()
            has_rows = bool(src.peek(1))
            if not head_raw.endswith(b"\n") or not has_rows:
                return None
            head_now = history_state_line.head_with_state(head_raw, src, path)
    except FileNotFoundError:
        return None
    try:
        head = head_now.decode("utf-8")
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
    """Write the rows after *head_raw* in *path* to *fd*, one chunk at a time, no state line.

    *fd* ``None`` writes nothing and only runs the checks below.

    Raises :class:`_NotStreamable` when line 0 differs from *head_raw*, or a row
    holds a ``\\r`` not followed by ``\\n`` or bytes that are not UTF-8. A
    ``\\r\\n`` row end is copied as it is. *digest*, when given, is fed every
    byte of *path*, line 0 included.
    """
    decoder = codecs.getincrementaldecoder("utf-8")()
    # A chunk that ends in "\r" is checked against the next chunk's first byte.
    pending_cr = False

    def checked(src: BinaryIO) -> Iterator[bytes]:
        nonlocal pending_cr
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
            yield chunk

    with open(path, "rb") as src:
        if src.read(len(head_raw)) != head_raw:
            raise _NotStreamable
        if digest is not None:
            digest.update(head_raw)
        for rows in history_state_line.rows_only(checked(src)):
            if fd is None:
                continue
            view = memoryview(rows)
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
        history_state_places.replaced(path, fd)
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


def drop_torn_state_line(path: Path) -> None:
    """Before an append to *path*: take out a state line that has no newline at its end.

    An append starts a new line after a cut one, which would complete it. The caller holds
    the transcript lock. Raises when the file cannot be replaced, and leaves it as it is.
    """
    if not history_state_line.ends_torn(path):
        return
    budget = TRANSCRIPT_REPLACE_BUDGET_SECONDS
    if not rewrite_head_streaming(path, str.encode, fsync=True, replace_budget_s=budget):
        rewrite_transcript(path, history_state_line.folded(path.read_bytes()))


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
    archive (or the byte-exact copy :func:`_keep_original` made) is a second
    copy of rows it still holds. Removing it keeps a lasting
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


def _consolidated_rows(metadata_line: str) -> int | None:
    """The rows memory consolidation has read (``last_consolidated``), or ``None``.

    ``None`` when no pass will read the rows: the line records a mode that is
    never consolidated. A line without a readable marker counts 0. Memory writes
    being off does not lift the cap: the rows wait for a pass once writes resume.
    """
    # call-time: history imports this module
    from kiro_crew.execution_context import MEMORY_MODES

    try:
        meta = json.loads(metadata_line) if metadata_line else {}
        mode, marker = meta.get("memory_mode"), meta.get("last_consolidated")
    except (ValueError, RecursionError, AttributeError):
        return 0
    if isinstance(mode, str) and mode.strip().lower() in set(MEMORY_MODES) - {"persistent"}:
        return None
    return marker if type(marker) is int and marker > 0 else 0


def _first_line(path: Path) -> str:
    """*path*'s first line (its metadata line when it has one) with its state, or ``""``."""
    # Bytes, then only this line decoded: a text read decodes ahead, so a bad
    # byte in a later row would hide a readable metadata line.
    try:
        with open(path, "rb") as handle:
            head = history_state_line.head_with_state(handle.readline(), handle, path)
            line = head.decode("utf-8")
    except (OSError, ValueError):
        return ""
    if (cr := line.find("\r")) >= 0:
        # A "\r" or "\r\n" ends the line, as a text read's universal newlines do.
        line = line[:cr] + "\n"
    return line if _is_header(line) else ""


def _is_header(line: str) -> bool:
    """Whether *line*, a transcript's first, is its metadata line and not a message.

    One that does not parse still counts when it names ``_type``: a torn header.
    """
    if line.startswith(('{"_type": "metadata"', '{"_type":"metadata"')):
        return True  # as written; only another shape needs a parse
    if '"_type"' not in line:
        return False
    try:
        record = json.loads(line)
    except (ValueError, RecursionError):
        return True
    return isinstance(record, dict) and record.get("_type") == "metadata"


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
                    if not history_state_line.is_line(raw):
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
            if _streamable_head(path) != read:
                raise _NotStreamable  # a state line came since: the copy left it out
            history_state_places.replaced(path, fd)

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


def _whole_file_content(build: MetadataLineBuild, path: Path, data: bytes | None) -> bytes | None:
    """:func:`_whole_file_build` on *data*, keeping rows that are not UTF-8 byte for byte.

    *data* is folded first: its state goes on line 0 and its state lines go out.
    """
    # Lazy: history_projection imports this module.
    from kiro_crew.history_projection import _head_and_undecodable_rows

    data = history_state_line.folded(data) if data else data
    split = _head_and_undecodable_rows(data) if data else None
    if split is None:
        return _whole_file_build(build, path, _as_text(data))
    head, rest = split
    rows = rest.decode("utf-8", errors="replace").splitlines()
    new_head = build(path, head, lambda: sum(1 for ln in rows if ln.strip()))
    return None if new_head is None else new_head + rest


def _as_text(data: bytes | None) -> str | None:
    # What Path.read_text() returns (UTF-8 with universal newlines), except a
    # first line that is not UTF-8 becomes a blank placeholder, so a metadata
    # write can rebuild that line instead of raising. Later rows decode strictly;
    # _whole_file_content takes rows that are not UTF-8 before this is reached.
    if data is None:
        return None
    # Lazy: history_projection imports this module.
    from kiro_crew.history_projection import _split_transcript_bytes

    return "".join(_split_transcript_bytes(data))


#: The check :func:`commit_check` installs for the metadata rewrites it wraps.
_COMMIT_CHECK: contextvars.ContextVar[Callable[[], None] | None] = contextvars.ContextVar(
    "kiro_crew_history_commit_check", default=None
)


#: The metadata keys :func:`commit_check` has those rewrites leave out.
_COMMIT_DROPS: contextvars.ContextVar[tuple[str, ...]] = contextvars.ContextVar(
    "kiro_crew_history_commit_drops", default=()
)


@contextlib.contextmanager
def commit_check(validate: Callable[[], None], *, drop: tuple[str, ...] = ()) -> Iterator[None]:
    """Run *validate* under the session lock before each metadata rewrite in this block commits.

    For a caller whose claim (a consolidation lease) must still hold at the moment
    of the rename: the replacement is staged and synced with no lock held, and
    *validate* runs first inside the commit lock, so a raise there commits nothing.
    The new line leaves out the *drop* keys: a last write can end the claim itself.
    """
    token = _COMMIT_CHECK.set(validate)
    dropped = _COMMIT_DROPS.set(drop)
    try:
        yield
    finally:
        _COMMIT_DROPS.reset(dropped)
        _COMMIT_CHECK.reset(token)


def _leaving_out(build: MetadataLineBuild, drop: tuple[str, ...]) -> MetadataLineBuild:
    """*build*, with the *drop* keys taken out of the line it gives."""

    def without(path: Path, head: str | None, rows: Callable[[], int]) -> bytes | None:
        line = build(path, head, rows)
        if line is None:
            return None
        meta = {key: value for key, value in json.loads(line).items() if key not in drop}
        return (json.dumps(meta) + "\n").encode("utf-8")

    return without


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
    if drop := _COMMIT_DROPS.get():
        build = _leaving_out(build, drop)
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
            content = _whole_file_content(build, path, data)
            del data
            if content is not None:
                whole = content
                # Owner-only on every root, as rewrite_transcript writes it.
                staged = stage_replacement(
                    path,
                    whole,
                    mode=OWNER_ONLY_FILE_MODE,
                    on_staged=lambda fd: history_state_places.replaced(path, fd, whole),
                )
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
                before = history_line_writes.file_identity(path)
                published = True  # publish_replacement owns the file from here
                publish_replacement(staged, path, budget_s=TRANSCRIPT_REPLACE_BUDGET_SECONDS)
            else:
                # Free the stale staged copy before writing a new one, so the
                # fallback never needs room for two whole-transcript copies.
                if staged is not None:
                    discard_replacement(staged)
                    staged = None
                path = current_path
                content = _whole_file_content(build, path, _snapshot(path))
                if content is None:
                    return
                prev_mtime = facade._safe_mtime(path)
                rewrite_transcript(path, content)
            facade._restore_mtime(path, prev_mtime)
            if published and streamed is not None:
                # The rows were copied byte for byte, so the chat's next save can
                # still append to them. A file built from text may differ in its rows.
                after = history_line_writes.file_identity(path)
                history_line_writes.note(path, before, after)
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
) -> Path | None:
    """Honor post-construction patches of the facade archive helper."""
    extra = {"retain": True} if retain else {}
    return _history_facade()._archive_lines(key, lines, reason, base=base, **extra)


def save_rotation_limit(path: Path, older: int) -> int:
    """The most of the *older* rows ahead of a slot's window its rotation may move, or 0.

    0 means the file is not due. Read from the file's size and metadata line alone,
    so a save this holds back does not read the whole file under the lock.
    """
    keep = _facade_session_keep_lines()
    # A prefix shorter than the rows a rotation keeps would cut a segment of a few
    # rows: it waits until it is worth one.
    if older < keep:
        return 0
    try:
        if path.stat().st_size <= _facade_session_max_bytes():
            return 0
        # Consolidation reads the live file only, so the rows it has not read yet
        # stay; they leave once a pass has read them.
        consolidated = _consolidated_rows(_first_line(path))
    except (OSError, ValueError):
        return 0
    if consolidated is None or consolidated >= older:
        return older
    # Each rotation rewrites the rows that stay, so while passes catch up on a long
    # chat it waits for a quarter of the prefix, not for every few hundred rows a
    # pass reads.
    return consolidated if consolidated >= max(keep, older // 4) else 0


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
        original: bytes | None = None

        # Archive only rows the rewrite drops.  Normalized JSON comparison
        # keeps the decision insensitive to object key order while preserving a
        # malformed row in the archive rather than silently deleting it.
        if path.exists():
            old_text, original = _read_for_rewrite(path)
            _require_readable_metadata(self._log, key, original)
            old_lines = old_text.splitlines(keepends=True)
            del old_text
            if old_lines and _is_header(old_lines[0]):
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
        kept_copy: Path | None = None
        try:
            kept_copy = _keep_original(path, original)
            rewrite_transcript(path, "".join(lines))
        except Exception:
            _drop_unlanded_archive(archived, path, before)
            _drop_unlanded_archive(kept_copy, path, before)
            raise
        _report_kept(key, "compacting", kept_copy)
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

    def _maybe_rotate(
        self,
        path: Path,
        key: str,
        *,
        drop_at_most: int | None = None,
        may_drop: Callable[[list[str]], int] | None = None,
    ) -> int:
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
        waits while such a segment also holds a row it does not drop. ``may_drop``
        lowers the limit again from the file's message lines, once they are read.

        A rotation that could not write notes the file's stem in ``rotation_failed``.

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
        data = path.read_bytes()
        try:
            data.decode("utf-8")
            original: bytes | None = None
        except UnicodeDecodeError:
            original = data
        _require_readable_metadata(self._log, key, original)
        # The chat's state goes back on its first line. No archive holds a state line.
        data = history_state_line.folded(data)
        # Read untranslated, so a line's size here is its size on disk (CRLF on
        # Windows), the unit of the byte budget; rows are kept as a text read
        # gives them. Bytes that are not UTF-8 read as U+FFFD, as the full read
        # gives them, and the original is kept before the rewrite below.
        with io.TextIOWrapper(
            io.BytesIO(data), encoding="utf-8", errors="replace", newline=""
        ) as handle:
            text = handle.read()
        del data
        crlf = "\r" in text
        if original is not None:
            # The metadata record the check above read whole, cut at its own
            # "\n" and written back escaped: a U+2028 inside one of its strings
            # must not split it the way splitlines() splits the rows below. Only
            # the rows the full read keeps follow it: a row the damage broke is
            # in the copy, and in an archive segment it would make the strict
            # archive reader refuse the whole segment.
            head, newline, body = text.partition("\n")
            disk_lines = [head + newline] + [
                line for line in body.splitlines(keepends=True) if message_row(line) is not None
            ]
            lines = [json.dumps(json.loads(head)) + "\n"] + [_lf(line) for line in disk_lines[1:]]
        else:
            disk_lines = text.splitlines(keepends=True)
            lines = [_lf(line) for line in disk_lines] if crlf else disk_lines
        del text
        metadata_line = lines[0] if lines and _is_header(lines[0]) else ""
        message_lines = lines[1:] if metadata_line else lines[:]
        if not message_lines:
            return 0
        if (
            may_drop is not None
            and (allowed := may_drop(message_lines)) < len(message_lines)
            # Not when the held rows alone exceed the budget: the file must still shrink.
            and sum(len(line.encode("utf-8", "replace")) for line in message_lines[allowed:])
            <= _facade_session_max_bytes()
        ):
            drop_limit = allowed if drop_limit is None else min(drop_limit, allowed)
            # As in ``save_rotation_limit``: a segment of a few rows is not worth one.
            if drop_limit < _facade_session_keep_lines():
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
            # Windows writes each line's end as two bytes; the lines here hold one.
            ends = count + 1 if crlf else 0
            return (
                ends
                + metadata_bytes
                + sum(len(line.encode("utf-8")) for line in message_lines[-count:])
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

        # The archive gets each row as a whole save would write it: a tool's result that a
        # later row carries goes on its own row first, and a row compares equal to its
        # archived copy.
        message_lines = settled(message_lines)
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
                self._log.rotation_failed.add(path.stem)
                return 0
        to_archive = [line for i, line in enumerate(dropped) if i not in copies]
        try:
            plan = history_archive_text.rotation_plan(self._log._dir, path, to_archive, kept)
        except (OSError, RecursionError):
            plan = None
        try:
            archived = _facade_archive_lines(
                path.stem,
                to_archive,
                reason="rotate",
                base=self._log._dir,
                retain=drop_at_most is not None,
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
            self._log.rotation_failed.add(path.stem)
            return 0
        history_archive_text.remember_segment(archived, to_archive)

        # Retained row offsets have changed.  Reset consolidation progress and
        # advance the content identity so any in-flight consolidation or derived
        # sidecar tied to the old body is rejected even though mtime is restored.
        if metadata_line:
            try:
                metadata = json.loads(metadata_line)
                # A save's rotation drops only rows older than its window, so the
                # marker moves down by them and the kept rows are not consolidated
                # again; the generation below still rejects an in-flight run.
                marker = metadata.get("last_consolidated")
                metadata["last_consolidated"] = (
                    max(0, marker - len(dropped))
                    if drop_at_most is not None and type(marker) is int
                    else 0
                )
                metadata["rotated_at"] = _history_facade().metadata_now_iso()
                generation = _rotation_generation(metadata)
                metadata["rotation_generation"] = generation + 1
                # The message at the marker stayed, so how far consolidation has
                # read into it stays true: carry that position over to the new
                # generation. A marker reset to 0 points at another message.
                if (
                    drop_at_most is not None
                    and type(marker) is int
                    and marker >= len(dropped)
                    and metadata.get("consolidation_sub_offset_generation") == generation
                ):
                    metadata["consolidation_sub_offset_generation"] = generation + 1
                stamp = _rows_before_window(metadata_line)
                if stamp is not None:
                    metadata[ROWS_BEFORE_WINDOW_KEY] = max(0, stamp - len(dropped))
                metadata_line = json.dumps(metadata) + "\n"
            except json.JSONDecodeError:
                pass
        else:
            metadata_line = new_header

        # Synced before the rename, as compaction is: an unsynced replacement can
        # come back empty after a power loss, and the kept rows are in no archive.
        kept_copy: Path | None = None
        try:
            kept_copy = _keep_original(path, original)
            rewrite_transcript(path, metadata_line + "".join(kept))
        except Exception:
            _drop_unlanded_archive(archived, path, before)
            _drop_unlanded_archive(kept_copy, path, before)
            raise
        _report_kept(key, "rotating", kept_copy)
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
            len(message_lines) + (1 if metadata_line else 0),
            len(kept) + (1 if metadata_line else 0),
        )
        return len(dropped)


__all__ = ["HistoryRewriteCoordinator"]
