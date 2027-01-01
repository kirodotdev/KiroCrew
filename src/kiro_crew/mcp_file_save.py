"""Save the two registries pinned by Linux sandboxes without replacing their inodes."""

from __future__ import annotations

import errno
import logging
import os
import stat
import sys
import time
import zlib
from codecs import BOM_UTF32_BE
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from io import FileIO
from pathlib import Path
from time import monotonic
from typing import Any, TypeVar

from kiro_crew.atomic_write import _write_all, atomic_write, fsync_dir, on_event_loop
from kiro_crew.config.paths import kiro_home, peek_data_home
from kiro_crew.config.write_provenance import RECORD_DIR_LEAF
from kiro_crew.edition_locks import runtime_fabric_on
from kiro_crew.owner_only_files import mkdirs_owner_only
from kiro_crew.platform_compat import effective_uid

logger = logging.getLogger(__name__)
_MARK = b"\0"
_Raw = TypeVar("_Raw", bound=str | bytes | None)


class HalfSaved(ValueError):
    def __init__(self, path: Path):
        reason = (
            "a save was cut short. Restart Kiro Crew to get the earlier version back. "
            "If that does not help, move this file away and add your servers again"
        )
        if os.path.realpath(path) == os.path.realpath(peek_data_home() / "mcp.json"):
            reason += ', or restore a snapshot with "kirocrew restore"'
        self.reason = reason + "."
        super().__init__(f"{path}: {self.reason}")


def _sealed() -> dict[Path, Path]:
    """Map both spellings of each registry to the same recovery note."""
    import hashlib  # an MCP server starts without OpenSSL

    from kiro_crew.sandbox_seals import _resolved_kiro_mcp_registry_targets

    store = peek_data_home() / "mcp.json"
    # Resolved: a home folder is often reached through a link, which the note's writer refuses.
    live = Path(os.path.realpath(store.parent)) / RECORD_DIR_LEAF
    shared = Path(os.path.realpath(Path.home() / ".kiro" / "crew")) / RECORD_DIR_LEAF
    store_real = Path(os.path.realpath(store))
    notes = {}
    for path in (store, *map(Path, _resolved_kiro_mcp_registry_targets())):
        real = Path(os.path.realpath(path))
        # A registry inside this data home is this instance's own, so its note stays there.
        folder = live if real == store_real or live.parent in real.parents else shared
        key = hashlib.sha256(os.fsencode(real)).hexdigest()[:16]
        notes[path] = notes[real] = folder / f"rewrite-{key}.json"
    return notes


def _marked(raw: str | bytes | None) -> bool:
    if isinstance(raw, bytes) and raw.startswith(BOM_UTF32_BE):
        return False
    return raw is not None and raw[:1] in (_MARK, "\0")


def checked_contents(path: Path, raw: _Raw) -> _Raw:
    """Refuse an interrupted read before a locked read-modify-write."""
    if sys.platform == "linux" and path.name == "mcp.json" and _marked(raw) and path in _sealed():
        raise HalfSaved(path)
    return raw


def read_mcp_text(path: Path) -> str:
    return read_settled(path, lambda: path.read_text(encoding="utf-8"))


def read_settled(path: Path, read: Callable[[], _Raw]) -> _Raw:
    """Obtain two matching complete reads through the same caller's checks.

    A save marks the file before it changes any other byte, so a read that mixed two
    versions is followed by a marked or a different one, however soon. On the event loop
    it never pauses, so a file that does not settle at once is refused there.
    """
    if runtime_fabric_on():
        from kiro_crew.resolved_pass_fabric import is_registry  # noqa: PLC0415 -- on only

        if sys.platform != "linux" or path.name != "mcp.json" or not is_registry(path):
            return read()
    elif sys.platform != "linux" or path.name != "mcp.json" or path not in _sealed():
        return read()
    previous: Any = None
    on_loop = on_event_loop()
    for _ in range(3 if on_loop else 50):
        failed: UnicodeDecodeError | None = None
        raw: Any
        try:
            raw = read()
        except UnicodeDecodeError as exc:
            failed, raw = exc, exc.object
        if raw is None or (raw == previous and not _marked(raw)):
            if failed is not None:
                raise failed
            return raw
        if not on_loop and (previous is not None or _marked(raw)):
            time.sleep(0.01)
        previous = raw
    raise HalfSaved(path)


def _open(path: Path, *, readonly: bool = False) -> FileIO:
    flags = (os.O_RDONLY if readonly else os.O_RDWR) | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    return FileIO(path, "r" if readonly else "r+", opener=lambda name, _: os.open(name, flags))


def _eligible(st: os.stat_result) -> bool:
    return stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == effective_uid()


def _overwrite(fd: int, data: bytes, path: Path) -> None:
    os.lseek(fd, 0, os.SEEK_SET)
    _write_all(fd, _MARK, path)
    os.fsync(fd)
    _write_all(fd, data[1:], path)
    os.ftruncate(fd, max(len(data), 1))
    os.fsync(fd)
    os.lseek(fd, 0, os.SEEK_SET)
    _write_all(fd, data[:1], path)
    os.ftruncate(fd, len(data))
    os.fsync(fd)


@contextmanager
def linux_write_lease(fd: int) -> Iterator[None]:
    """Delay new openers during an in-place save whenever the file system permits."""
    import fcntl
    import signal

    deadline = monotonic() + 1
    try:
        try:
            fcntl.fcntl(fd, fcntl.F_SETSIG, signal.SIGURG)
            while True:
                try:
                    fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_WRLCK)
                    break
                except OSError as exc:
                    if exc.errno != errno.EAGAIN or monotonic() >= deadline:
                        break
                    time.sleep(0.001)
        except OSError:
            pass  # the marked write also works without a lease
        yield
    finally:
        with suppress(OSError):  # there may be none; closing the descriptor releases it too
            fcntl.fcntl(fd, fcntl.F_SETLEASE, fcntl.F_UNLCK)


def _check_name(path: Path, fd: int) -> None:
    with suppress(FileNotFoundError):
        if _eligible(st := os.fstat(fd)) and os.path.samestat(path.lstat(), st):
            return
    raise OSError(errno.EBUSY, "the settings changed; try again", str(path))


def _write_note(note: Path, old: bytes) -> None:
    from kiro_crew.pinned_fs import pin_parent

    mkdirs_owner_only(note.parent)
    fsync_dir(note.parent.parent)
    directory = pin_parent(str(note.parent), what="MCP recovery note", refusal=OSError)
    try:
        record = zlib.crc32(old).to_bytes(4, "big") + old
        atomic_write(note.name, record, fsync=True, mode=0o600, parent_dir_fd=directory)
        os.fsync(directory)
    finally:
        os.close(directory)


def save_in_place(path: Path, data: bytes, *, keep_mode: bool = False) -> bool:
    """Save under the caller's MCP lock. False selects its normal rename."""
    if sys.platform != "linux" or path.name != "mcp.json" or (note := _sealed().get(path)) is None:
        return False
    deadline = monotonic() + 1
    while True:
        try:
            file = _open(path)
            break
        except OSError as exc:
            try:
                st = path.lstat()
            except FileNotFoundError:
                return False
            if _eligible(st):
                if isinstance(exc, BlockingIOError) and monotonic() < deadline:
                    time.sleep(0.001)
                    continue
                raise
            if stat.S_ISLNK(st.st_mode):
                from kiro_crew.hooks import safe_read_file_bytes

                checked_contents(path, safe_read_file_bytes(str(path)))
            elif stat.S_ISREG(st.st_mode):
                with suppress(OSError), _open(path, readonly=True) as reader:
                    if stat.S_ISREG(os.fstat(reader.fileno()).st_mode):
                        checked_contents(path, reader.read(len(BOM_UTF32_BE)))
            return False
    with file:
        fd = file.fileno()
        st = os.fstat(fd)
        if not _eligible(st):
            if stat.S_ISREG(st.st_mode):
                checked_contents(path, file.read(len(BOM_UTF32_BE)))
            return False
        with linux_write_lease(fd):
            _check_name(path, fd)
            old = checked_contents(path, file.read())
            mode = stat.S_IMODE(os.fstat(fd).st_mode)
            try:
                if not keep_mode:
                    os.fchmod(fd, mode & 0o700)
                _write_note(note, old)
            except OSError:
                os.fchmod(fd, mode)
                note.unlink(missing_ok=True)
                raise
            try:
                _overwrite(fd, data, path)
                note.unlink()
            except OSError:
                _overwrite(fd, old, path)
                os.fchmod(fd, mode)
                note.unlink(missing_ok=True)
                raise
    return True


def finish_interrupted() -> None:
    """Recover a marked file under its writers' lock, keeping later owner edits."""
    if sys.platform != "linux":
        return
    try:
        registries = _sealed()
        saved = (peek_data_home() / "mcp.json", kiro_home() / "settings" / "mcp.json")
        active = {Path(os.path.realpath(path)) for path in saved}
        for directory in {registries[path].parent for path in active}:
            try:
                mkdirs_owner_only(directory)
            except OSError:
                logger.warning("Could not prepare %s", directory, exc_info=True)
        stopped = {n: Path(os.path.realpath(p)) for p, n in registries.items() if n.is_file()}
        if not stopped:
            return
        from kiro_crew.apps.bridges import _mcp_lock
        from kiro_crew.dashboard.handlers import mcp as page

        for note, path in stopped.items():
            try:
                with page._get_mcp_lock_sync() if path in active else _mcp_lock(target=path):
                    if not note.exists():
                        continue
                    record = note.read_bytes()
                    old = record[4:]
                    if record[:4] != zlib.crc32(old).to_bytes(4, "big") or _marked(old):
                        raise ValueError(f"damaged recovery note {note}")
                    with _open(path) as file:
                        fd = file.fileno()
                        if not _eligible(os.fstat(fd)):
                            raise OSError(f"cannot restore {path} in place")
                        with linux_write_lease(fd):
                            _check_name(path, fd)
                            if _marked(file.read(len(BOM_UTF32_BE))):
                                _overwrite(fd, old, path)
                    note.unlink()
            except Exception:
                logger.warning("Could not recover %s", path, exc_info=True)
    except Exception:
        logger.warning("Could not check for interrupted MCP saves", exc_info=True)
