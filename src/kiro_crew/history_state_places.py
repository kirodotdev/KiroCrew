"""Where each transcript's last state line is, so that a file is not searched twice.

A state line (``history_state_line``) can be anywhere after line 0, since messages follow it.
Finding it means a search of the whole file once. How far each file was searched, and what was
found, is kept in memory and in ``<sessions>/.index/state-lines.jsonl``: a header, then one
line per search, the last one of a name being right. So a start searches only what was added.

The file is a shortcut and holds no state and no word of a chat. An entry counts while its
transcript has the same size, times and file number, or has the same file number, is not
shorter and still holds the same bytes before the searched point. Everything after that point
is searched. In every other case the whole transcript is. A save that replaces a transcript
notes the new file while it writes it (:func:`replaced`), so that file is not read again.

A private or temporary chat is never in the file. A deleted chat, or one that turns private,
is overwritten there with spaces (:func:`forget`). It has the transcripts' own protection: who
can write it can change the transcripts too.
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import logging
import os
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import IO, Any, NamedTuple

from kiro_crew import history_patience
from kiro_crew.atomic_write import append_line, atomic_write
from kiro_crew.history_state_line import MARK, parsed
from kiro_crew.jsonl_util import open_regular_nofollow
from kiro_crew.owner_only_files import mkdirs_owner_only

logger = logging.getLogger("kiro_crew.history")

PLACES_FILENAME = "state-lines.jsonl"
#: Changes when this file's own format or the state line's does, and not with a release.
_HEADER = b'{"v": 1}\n'
#: Far above what the most chats a listing takes need; a larger file was not written here.
_MAX_FILE_BYTES = 64 * 2**20
_CHUNK = 1 << 20
#: How many bytes before the searched point are checked.
_TAIL_BYTES = 4096
#: Lines of names already listed again that the file may hold before it is written whole.
_SPARE_LINES = 1000
#: How long :func:`search_rest` rests after a file, as a share of the time the file took.
_REST = 2.0
#: How many seconds a pass waits after a search that did not end well: twice as long each time.
_FIRST_WAIT = 60.0
_LONGEST_WAIT = 3600.0

#: ``(st_mtime_ns, st_ctime_ns, st_size, st_ino)``.
_Stamp = tuple[int, int, int, int]


class _Seen(NamedTuple):
    """One transcript as it was last searched."""

    stamp: _Stamp
    #: Every whole line before this byte was searched.
    end: int
    #: What :func:`_tail` gives for the bytes before ``end``.
    tail: str
    #: Where the last whole state line begins, or -1.
    at: int
    #: Whether the chat may be in the file: only a persistent one.
    kept: bool


#: ``written``, ``spans`` and ``file`` of a :class:`_Folder`.
_OnDisk = tuple[dict[str, _Seen], dict[str, list[tuple[int, int]]], tuple[int, int] | None]


class _Folder:
    """What is known of one sessions folder, and what its file holds."""

    def __init__(self) -> None:
        self.seen: dict[str, _Seen] = {}
        #: As the file says it, so only what changed since is added.
        self.written: dict[str, _Seen] = {}
        #: Where each name's lines are in the file, to overwrite them.
        self.spans: dict[str, list[tuple[int, int]]] = {}
        #: ``(st_ino, st_size)`` of the file these describe, or None: write it whole.
        self.file: tuple[int, int] | None = None
        #: Whether a pass over every chat puts its searches off (:func:`search_later`).
        self.later = False
        #: Searches of a whole file that have not ended well: when :func:`find_again` may
        #: begin the next one, on the monotonic clock, and how long it waited for that.
        self.tried: dict[str, tuple[float, float]] = {}
        #: The file was read, or gave no answer (:func:`load`).
        self.loaded = False
        self.loading = threading.Lock()
        #: The file gave no answer, so this process leaves it alone.
        self.unread = False


#: Taken with ``setdefault``, so it needs no lock.
_folders: dict[str, _Folder] = {}
#: Guards the file and what a folder says of it; a search runs outside it.
_lock = threading.Lock()
_no_search: contextvars.ContextVar[bool] = contextvars.ContextVar("no_search", default=False)


def _stamp(st: os.stat_result) -> _Stamp:
    return st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino


def places_path(sessions_dir: Path) -> Path:
    """The file of this folder. Raises ``OSError`` when ``.index`` is a link that leads out of
    the folder: nothing is read, written or removed there."""
    root = os.path.realpath(sessions_dir)
    path = os.path.join(os.path.realpath(os.path.join(root, ".index")), PLACES_FILENAME)
    if not path.startswith(root.rstrip(os.sep) + os.sep):
        raise OSError("the index folder is not in the sessions folder")
    return Path(path)


def last_line(handle: IO[bytes], path: Path) -> dict[str, Any] | None:
    """The last whole state line of the open transcript *handle*, or None. Moves *handle*."""
    on_loop = _no_search.get()
    folder = _folders.setdefault(str(path.parent), _Folder()) if on_loop else load(path.parent)
    st = os.fstat(handle.fileno())
    stamp, links = _stamp(st), st.st_nlink
    seen = folder.seen.get(path.name)
    if seen is not None and seen.stamp == stamp and seen.at < 0:
        return None
    if seen is not None and not _holds(seen, stamp, handle):
        seen = None
    if on_loop and seen is not None and seen.stamp != stamp and seen.end < stamp[2]:
        seen = None
    if seen is not None:
        found = None if seen.at < 0 else _line_at(handle, seen.at, seen.end)
        if seen.stamp != stamp and not on_loop:
            seen, newer = _search(handle, stamp, seen)
            found = newer or found
            _note_searched(folder, path, seen, handle, links)
        if (found is None) == (seen.at < 0):
            return found
    if on_loop:
        raise history_patience.NoAnswer("the file must be searched first", str(path))
    # Noted before it begins, so one that raises or never ends is not begun by every pass.
    _due, waited = folder.tried.get(path.name, (0.0, _FIRST_WAIT / 2))
    wait = min(2 * waited, _LONGEST_WAIT)
    folder.tried[path.name] = (time.monotonic() + wait, wait)
    seen, found = _search(handle, stamp, None)
    _note_searched(folder, path, seen, handle, links)
    return found


def search_once(handle: IO[bytes]) -> dict[str, Any] | None:
    """:func:`last_line` of a file nobody reads again: nothing is noted. Moves *handle*."""
    return _search(handle, _stamp(os.fstat(handle.fileno())), None)[1]


@contextlib.contextmanager
def without_a_search() -> Iterator[None]:
    """For a read on the event loop: a transcript with any byte that was not searched yet reads
    as one that gives no answer. Neither it nor the file of this folder is read for that."""
    token = _no_search.set(True)
    try:
        yield
    finally:
        _no_search.reset(token)


def search_later(sessions_dir: Path) -> None:
    """At a start: put the searches of passes over every chat off to :func:`search_rest`.

    Reads nothing."""
    _folders.setdefault(str(sessions_dir), _Folder()).later = True


def put_off(handle: IO[bytes], path: Path) -> bool:
    """Whether a pass over every chat leaves the open transcript *handle* unsearched.

    While a start puts searches off, and after a search that did not end well: that one is
    left to :func:`find_again`. Moves *handle*.
    """
    folder = load(path.parent)
    if not folder.later and path.name not in folder.tried:
        return False
    seen = folder.seen.get(path.name)
    return seen is None or not _holds(seen, _stamp(os.fstat(handle.fileno())), handle)


def may_find(path: Path) -> bool:
    """Whether a pass that reads the transcript *path* again can get its state now."""
    folder = load(path.parent)
    return path.name not in folder.tried and (path.name in folder.seen or not folder.later)


def find_again(path: Path) -> bool:
    """:func:`may_find` for a background thread: it first searches again when that is due."""
    folder = load(path.parent)
    tried = folder.tried.get(path.name)
    if tried is None or folder.later or time.monotonic() < tried[0]:
        return may_find(path)
    try:
        _find(path)
    except OSError:
        return False
    return True


def _find(path: Path) -> None:
    with history_patience.asked(path) as ask, open(path, "rb") as handle:
        ask.heard_from(handle)
        last_line(handle, path)


def search_rest(
    sessions_dir: Path, searched: Callable[[str], None], should_stop: Callable[[], bool]
) -> None:
    """Search every transcript that was not searched yet, one by one, resting in between.

    *searched* gets the stem of each one whose place is known, one searched before included.
    One that cannot be read, or gives no answer, is left out (:func:`find_again`). When
    several in a row give no answer, or many in all, the search ends, and passes go on
    putting theirs off until the next start searches the rest.
    """
    folder = load(sessions_dir)
    silent = in_a_row = 0

    def find(path: Path) -> None:
        seen = folder.seen.get(path.name)
        if seen is None or seen.stamp != _stamp(os.lstat(path)):
            _find(path)

    def search(name: str) -> None:
        nonlocal silent, in_a_row
        path, began = sessions_dir / name, time.monotonic()
        try:
            if not history_patience.read_each(find, [path]):
                silent, in_a_row = silent + 1, in_a_row + 1
                return
            in_a_row = 0
            searched(path.stem)
        except Exception as error:  # noqa: BLE001 -- one file never ends the search
            logger.debug("A transcript was not searched: %s", type(error).__name__)
        time.sleep(min(1.0, _REST * (time.monotonic() - began)))

    with os.scandir(sessions_dir) as entries:
        names = [e.name for e in entries if e.name.endswith(".jsonl") and not e.is_symlink()]
    for name in names:
        whole_folder = in_a_row >= history_patience.SILENT_MAX
        if should_stop() or whole_folder or silent >= history_patience.SILENT_IN_A_PASS_MAX:
            return
        search(name)
    folder.later = False


def replaced(path: Path, fd: int, *texts: str | bytes) -> None:
    """Note that the file *fd*, about to replace *path*, needs no search.

    Whoever replaces a transcript writes no state line. *texts* are the parts of the file
    that the caller holds in memory; when one has a state line after all, nothing is noted
    and the next read searches. The rename keeps the file number, and :func:`_holds` checks
    it and the last bytes, so a write that fails or a later writer costs only a search.

    Never raises: a file that cannot be noted is searched by its next read, and the chat is
    saved all the same. What was noted of the old file is forgotten first.
    """
    if folder := _folders.get(str(path.parent)):
        folder.seen.pop(path.name, None)
    try:
        seen = _replacement(fd, texts)
        if seen is not None:
            _note(load(path.parent), path, seen)
    except Exception:
        logger.warning("A replaced transcript was not noted; it is searched again", exc_info=True)


def _replacement(fd: int, texts: Iterable[str | bytes]) -> _Seen | None:
    """What is known of the file *fd*, or None when it must be searched."""
    for text in texts:
        if ("\n" + MARK.decode() in text) if isinstance(text, str) else (b"\n" + MARK in text):
            return None
    at = os.lseek(fd, 0, os.SEEK_CUR)
    try:
        with os.fdopen(os.dup(fd), "rb") as handle:
            st = os.fstat(fd)
            first = max(0, st.st_size - _TAIL_BYTES)
            handle.seek(first)
            # A last line without its newline is left to the next search.
            if not (whole := handle.read().rfind(b"\n") + 1):
                return None
            end = first + whole
            return _Seen(_stamp(st), end, _tail(handle, end), -1, _persistent(handle))
    finally:
        os.lseek(fd, at, os.SEEK_SET)


def _note(folder: _Folder, path: Path, seen: _Seen) -> None:
    folder.seen[path.name] = seen
    folder.tried.pop(path.name, None)
    if seen.kept:
        return
    with _lock:  # a save under way has the entry from before
        listed = path.name in folder.written
    if listed:
        forget(path.parent, (path.name,))  # the chat turned private
        folder.seen[path.name] = seen


def _note_searched(folder: _Folder, path: Path, seen: _Seen, handle: IO[bytes], links: int) -> None:
    """:func:`_note` after a search, unless the file lost its name meanwhile, one of the *links*
    it had: it was replaced or deleted, and what its writer noted, or forgot, is right then."""
    _note(folder, path, seen)
    if os.fstat(handle.fileno()).st_nlink < max(links, 1) and folder.seen.get(path.name) is seen:
        folder.seen.pop(path.name, None)


def _holds(seen: _Seen, stamp: _Stamp, handle: IO[bytes]) -> bool:
    if seen.stamp == stamp:
        return True
    return (
        seen.stamp[3] == stamp[3] and seen.end <= stamp[2] and seen.tail == _tail(handle, seen.end)
    )


def _tail(handle: IO[bytes], end: int) -> str:
    first = max(0, end - _TAIL_BYTES)
    handle.seek(first)
    return hashlib.sha256(handle.read(end - first)).hexdigest()[:32]


def _line_at(handle: IO[bytes], at: int, end: int) -> dict[str, Any] | None:
    """The whole state line that begins at *at*, or None when none does."""
    if not 0 < at < end:
        return None
    handle.seek(at - 1)
    return parsed(handle.readline()) if handle.read(1) == b"\n" else None


def _search(
    handle: IO[bytes], stamp: _Stamp, seen: _Seen | None
) -> tuple[_Seen, dict[str, Any] | None]:
    """Search what *seen* did not cover, to the size in *stamp*."""
    end, at = (seen.end, seen.at) if seen is not None else (0, -1)
    begins: list[int] = []
    handle.seek(end)
    # What is searched begins a line, except at 0: line 0 is no state line.
    pos, held = end, b"\n" if end else b""
    while pos < stamp[2] and (chunk := handle.read(min(_CHUNK, stamp[2] - pos))):
        text, base = held + chunk, pos - len(held)
        found = text.find(b"\n" + MARK)
        while found >= 0:
            begins.append(base + found + 1)
            found = text.find(b"\n" + MARK, found + 1)
        if (newline := text.rfind(b"\n")) >= 0:
            end = base + newline + 1
        pos += len(chunk)
        held = text[-len(MARK) :]
    record = None
    for place in reversed(begins):
        if (record := _line_at(handle, place, end)) is not None:
            at = place
            break
    return _Seen(stamp, end, _tail(handle, end), at, _persistent(handle)), record


def _persistent(handle: IO[bytes]) -> bool:
    handle.seek(0)
    try:
        line = json.loads(handle.readline())
        # An old line says nothing of a mode. Its chat is a persistent one.
        return bool(line.get("memory_mode", "persistent") == "persistent")
    except (ValueError, RecursionError, AttributeError):
        return False


def load(sessions_dir: Path) -> _Folder:
    """The folder, once its file was read. A file that gives no answer holds up nobody for
    longer than a transcript would, and then counts as empty."""
    root = str(sessions_dir)
    folder = _folders.get(root) or _folders.setdefault(root, _Folder())
    if not folder.loaded:
        with folder.loading:
            if not folder.loaded:
                got = history_patience.read_each(_on_disk, [sessions_dir])
                if got:
                    folder.written, folder.spans, folder.file = got[0][1]
                    folder.seen.update(folder.written)
                folder.unread = not got
                folder.loaded = True
    return folder


def _read(sessions_dir: Path, folder: _Folder) -> None:
    """Take *folder*'s written entries from the file as it is. Under :data:`_lock`."""
    folder.written, folder.spans, folder.file = _on_disk(sessions_dir)


def _on_disk(sessions_dir: Path) -> _OnDisk:
    """What the file holds, as :class:`_Folder` keeps it."""
    written: dict[str, _Seen] = {}
    spans: dict[str, list[tuple[int, int]]] = {}
    try:
        path = places_path(sessions_dir)
        with history_patience.asked(path) as ask:
            with open_regular_nofollow(path, max_bytes=_MAX_FILE_BYTES) as handle:
                ask.heard_from(handle)
                data = handle.read()
                inode = os.fstat(handle.fileno()).st_ino
    except OSError:
        return written, spans, None
    if not data.startswith(_HEADER):
        return written, spans, None
    at = len(_HEADER)
    while (newline := data.find(b"\n", at)) >= 0:
        try:
            name, stamp, end, tail, place = json.loads(data[at:newline])
            a, b, c, d = stamp
            numbers = (a, b, c, d, end, place)
            if not all(type(n) is int for n in numbers) or not 0 <= end <= c or place >= end > 0:
                raise ValueError("not an entry")
            written[str(name)] = _Seen((a, b, c, d), end, str(tail), place, True)
            spans.setdefault(str(name), []).append((at, newline))
        except (ValueError, TypeError, RecursionError):
            pass  # blanked, or damaged: its transcript is searched
        at = newline + 1
    # A last line cut by a kill: the next save writes the file whole.
    return written, spans, (inode, len(data)) if at == len(data) else None


def _entry(name: str, seen: _Seen) -> bytes:
    entry = [name, seen.stamp, seen.end, seen.tail, seen.at]
    return json.dumps(entry, separators=(",", ":")).encode("ascii") + b"\n"


def _is_file(sessions_dir: Path, folder: _Folder) -> bool:
    """Whether the file is still the one *folder* describes."""
    try:
        st = os.stat(places_path(sessions_dir))
    except OSError:
        return False
    return folder.file == (st.st_ino, st.st_size)


def save(sessions_dir: Path) -> None:
    """Add what was searched since the last call. A failure is logged and only costs a search.

    Written whole, without the entries of transcripts that are gone, when there is no usable
    file, or when most of its lines name a transcript that a later line names again.
    """
    folder = load(sessions_dir)
    if folder.unread:
        return
    with _lock:
        try:
            path = places_path(sessions_dir)
            if not _is_file(sessions_dir, folder):
                _read(sessions_dir, folder)
            now = {name: seen for name, seen in list(folder.seen.items()) if seen.kept}
            new = {name: s for name, s in now.items() if folder.written.get(name) != s and s.end}
            lines = sum(map(len, folder.spans.values())) + len(new)
            if not new:
                return
            if folder.file is None or lines > 2 * len(now) + _SPARE_LINES:
                _write_whole(sessions_dir, folder, now)
                return
            for name in [n for n, seen in new.items() if not _is_there(sessions_dir / n, seen)]:
                del new[name]  # deleted or replaced while it was searched
                if not os.path.lexists(sessions_dir / name):
                    folder.seen.pop(name, None)
            if not new:
                return
            data = [(name, _entry(name, seen)) for name, seen in new.items()]
            at = folder.file[1]
            append_line(path, b"".join(line for _name, line in data)[:-1].decode("ascii"))
            if os.stat(path).st_size != at + sum(len(line) for _name, line in data):
                _read(sessions_dir, folder)  # lines end in two bytes on Windows
                return
            for name, line in data:
                folder.spans.setdefault(name, []).append((at, at + len(line) - 1))
                at += len(line)
            folder.written.update(new)
            folder.file = (folder.file[0], at)
        except (OSError, ValueError):
            folder.file = None
            logger.debug("Where state lines are was not saved", exc_info=True)


def _is_there(path: Path, seen: _Seen) -> bool:
    """Whether *path* is still the file that *seen* was found in. When not, *seen* may be of
    the file that is about to be there (:func:`replaced`), so memory keeps it."""
    try:
        return os.stat(path).st_ino == seen.stamp[3]
    except OSError:
        return False


def _write_whole(sessions_dir: Path, folder: _Folder, now: dict[str, _Seen]) -> None:
    path = places_path(sessions_dir)
    with os.scandir(sessions_dir) as found:
        present = {entry.name for entry in found}
    data, at = [_HEADER], len(_HEADER)
    folder.written, folder.spans = {}, {}
    for name, seen in now.items():
        if name in present and seen.end and _is_there(sessions_dir / name, seen):
            line = _entry(name, seen)
            data.append(line)
            folder.spans[name] = [(at, at + len(line) - 1)]
            folder.written[name] = seen
            at += len(line)
    mkdirs_owner_only(path.parent)
    atomic_write(path, b"".join(data), restrict_to_owner=True)
    folder.file = (os.stat(path).st_ino, at)
    for name in now.keys() - present:
        folder.seen.pop(name, None)


def drop_gone(sessions_dir: Path) -> None:
    """At a start: forget the transcripts that another release deleted meanwhile."""
    folder = load(sessions_dir)
    if not folder.written:
        return
    try:
        with os.scandir(sessions_dir) as found:
            present = {entry.name for entry in found}
    except OSError:
        return
    forget(sessions_dir, folder.written.keys() - present)


def forget(sessions_dir: Path, names: Iterable[str]) -> None:
    """Take the transcripts *names* (``<stem>.jsonl``) out of memory and out of the file.

    Their lines are overwritten in place, so one delete does not write the whole file. When
    that fails the file is removed: it is only a shortcut.
    """
    folder = load(sessions_dir)
    with _lock:
        gone = list(names)
        for name in gone:
            folder.seen.pop(name, None)
            folder.tried.pop(name, None)
        if folder.unread:  # the next start that can read it takes them out (drop_gone)
            return
        try:
            path = places_path(sessions_dir)
        except OSError:
            return
        try:
            if not _is_file(sessions_dir, folder):
                _read(sessions_dir, folder)
            spans = [span for name in gone for span in folder.spans.pop(name, ())]
            for name in gone:
                folder.written.pop(name, None)
            if not spans:
                return
            with open(path, "r+b") as out:
                if folder.file is not None and os.fstat(out.fileno()).st_ino != folder.file[0]:
                    raise OSError("the file was replaced while it was read")
                for start, end in spans:
                    out.seek(start)
                    out.write(b" " * (end - start))
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            folder.file = None
            try:
                path.unlink(missing_ok=True)
            except OSError:
                logger.warning("A deleted chat's name may remain in %s", PLACES_FILENAME)
