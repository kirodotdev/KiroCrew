"""Copy a file a backend names inside its own temp folder to where the chat can read it.

Every gateway-spawned server gets ``TMPDIR`` under ``<data home>/run/t/<token>``
(:mod:`kiro_crew.mcp_gateway.backend_tmp`). A server that saves a large result
there and answers "saved to <path>" names a path the calling chat cannot open:
``run`` is a read+write leaf of the file tools' sensitive-path floor
(``security.paths_lists._CREW_SECRET_LEAVES``), because the gateway executes and
trusts files under it. So the gateway copies each such file into ``mcp_spill/``,
the folder that already holds Kiro Crew's own spilled results and that every chat
reads, and rewrites the path in the result. Nothing under ``run`` becomes readable.

The copy runs in the UNSANDBOXED gateway on a path the server chose, so the copy
is the boundary: it must never hand the chat bytes the server could not read
itself. Only a name relative to THIS backend's own temp folder is considered
(a ``..`` step refuses), every folder on the way and the file itself are opened
without following a link (``dir_fd`` plus ``O_NOFOLLOW`` on POSIX), and only a
regular file with one link is copied. A FIFO, a socket or a device is refused; it is opened ``O_NONBLOCK``
so a FIFO cannot hang the copy. Anything refused leaves the result as it was. On
Windows no shared backend is sandboxed (``backend._sandboxed_backend_argv``), so
the server can already read every file the gateway can; the checks there are
plain path checks.

Every copy is created, and every copied folder removed, relative to one handle of
``mcp_spill/`` opened without following a link (:class:`_Dest`).

A named FOLDER gets its regular files copied, one level: subfolders and other
entries are left out, and one line in the result says how many; at most
``_MAX_FOLDER_ENTRIES`` entries are read. A file is copied at the size it had when
it was checked, only up to ``_MAX_FILE_BYTES``, and only while the disk keeps
``_DISK_RESERVE_BYTES`` free. A copy that would cross a limit, or that fails on
the disk, keeps the result and adds one line saying why.
"""

from __future__ import annotations

import contextlib
import errno
import heapq
import json
import logging
import os
import re
import secrets
import shutil
import stat
import time
from pathlib import Path
from typing import Any, Iterable, Optional
from urllib.parse import quote, unquote, urlsplit

from kiro_crew import platform_compat
from kiro_crew.json_line import parse_json_object_line
from kiro_crew.mcp_gateway import spill

logger = logging.getLogger(__name__)

_WINDOWS = os.name == "nt"
#: Path separators a name may use after the temp folder. On Windows a JSON string
#: inside a text block doubles each backslash.
_SEPARATORS = r"(?:\\\\|\\|/)" if _WINDOWS else "/"
#: Characters that end a path inside free text. A space ends it too, so a name with
#: a space in it is not copied and the result stays as it was.
_PATH_CHARS = r"[^\s\"'`<>|*?()\[\]{},;/\\]"
#: Punctuation that may close a sentence or a quote right after a path ("saved to
#: /x/y.md.", "已保存到 /x/y.md。", a closing curly quote, markdown ``_..._``).
_TRAILING = ".:!?_。，、；：！？…）】」』》”’"
#: The longest path inside the temp folder that is looked up (Linux ``PATH_MAX``).
#: A longer one cannot be opened; it stays as it was, and nothing is built from it.
_MAX_PATH_CHARS = 4096
#: Marks a copy in ``mcp_spill/``: ``<server>-copy-<token>-<name>``.
COPY_TAG = "-copy-"
#: Kept in a copy's name: letters and digits of any script, ``.``, ``_`` and ``-``.
_NAME_KEEP = re.compile(r"[^\w.-]")
#: A copy's name keeps at most this many bytes of the original name's end, so
#: the whole name stays under the 255-byte limit of common filesystems.
_NAME_BYTES = 120
_READ_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_BINARY", 0)
)


#: What ``open`` with ``O_NOFOLLOW`` answers for a link (ELOOP; EMLINK on FreeBSD)
#: or a socket (ENXIO): the entry is not a plain file, not a failed copy.
_NOT_A_PLAIN_FILE = frozenset(
    code for code in (errno.ELOOP, getattr(errno, "EMLINK", None), errno.ENXIO) if code
)


class _Refused(Exception):
    """The named path is not copied; the result keeps it as it was."""


class _NoRoom(Exception):
    """A copy would leave less than ``_DISK_RESERVE_BYTES`` free; the result says so."""


class _TooBig(Exception):
    """A file is larger than ``_MAX_FILE_BYTES``; the result says so."""


class _NothingToCopy(Exception):
    """A named folder holds no plain file; the argument says how many entries it has."""


def line_may_name_temp(line: bytes, temp_dir: Optional[Path]) -> bool:
    """Cheap pre-check: does *line* contain this backend's temp folder name at all?"""
    return isinstance(temp_dir, Path) and temp_dir.name.encode("ascii", "ignore") in line


def _encoded(spelling: str) -> str:
    """*spelling* as a ``file://`` URI writes it (forward slashes, %-escapes)."""
    return quote(spelling.replace("\\", "/") if _WINDOWS else spelling, safe="/:")


def _spellings(temp_dir: Path) -> set[str]:
    spellings = {str(temp_dir), os.path.realpath(temp_dir)}
    if _WINDOWS:
        spellings |= {s.replace("\\", "/") for s in spellings}
        spellings |= {s.replace("\\", "\\\\") for s in spellings if "\\" in s}
    return spellings


def _pattern(temp_dir: Path) -> re.Pattern[str]:
    spellings = _spellings(temp_dir)
    spellings |= {_encoded(s) for s in spellings}
    alternatives = "|".join(re.escape(s) for s in sorted(spellings, key=len, reverse=True))
    # The root must START a path: a longer path that only contains it is left alone.
    # The repeat of path parts is bounded: the regex engine keeps state for each
    # repeat of a group, so an unbounded one costs memory per part. A match the
    # bound cuts short goes on past it, and ``replace`` leaves it as it was.
    return re.compile(
        rf"(?<![\w.~-])(?P<root>{alternatives})"
        rf"(?P<rest>(?:{_SEPARATORS}{_PATH_CHARS}+){{1,{_MAX_PATH_CHARS // 2}}})"
        rf"(?P<more>(?={_SEPARATORS}{_PATH_CHARS}))?",
        re.IGNORECASE if _WINDOWS else 0,
    )


def _without_line_suffix(text: str) -> str:
    """*text* without a ``:line`` or ``:line:column`` suffix, in one pass from the end."""
    end = len(text)
    while True:
        start = end
        while start > 0 and text[start - 1].isdecimal():
            start -= 1
        if start == end or start == 0 or text[start - 1] != ":":
            return text[:end]
        end = start - 1


def _parts(rest: str) -> list[str]:
    parts = [p for p in re.split(_SEPARATORS, rest) if p]
    if not parts or any(p in (".", "..") for p in parts):
        raise _Refused("no name inside the temp folder, or a '..' step")
    return parts


def _safe_name(name: str) -> str:
    kept = _NAME_KEEP.sub("_", name).encode("utf-8", "surrogatepass")[-_NAME_BYTES:]
    return kept.decode("utf-8", "ignore") or "file"


def _check_regular(info: os.stat_result) -> None:
    if not stat.S_ISREG(info.st_mode):
        raise _Refused("not a regular file")
    if info.st_nlink != 1:
        raise _Refused("a file with another hard link")


#: Free space a copy must leave on the data home's disk. It guards the disk every
#: chat and the gateway's own state writes share: a server can name a sparse or
#: huge file that costs it nothing and would cost the copy its full size. A copy
#: that would cross it is not made; the result is kept and one line says why.
_DISK_RESERVE_BYTES = 1024**3

#: The largest file one copy takes. It guards the backend's reply handling, which
#: waits for the copy before the result goes on to the chat (every chat on a shared
#: backend waits with it), and the disk, which keeps each copy until the spill
#: sweep. A larger file is not copied; the result is kept and one line says why.
_MAX_FILE_BYTES = 256 * 1024**2

#: The most entries of one named folder a copy reads, for the same two reasons.
#: The first ones by name are copied; one line counts the rest.
_MAX_FOLDER_ENTRIES = 500

#: The most names one result looks up (each spelling of a path is one name), for
#: the same reasons: a result can name a path many times or many paths. A path
#: past it stays as it was; one line counts them.
_MAX_LOOKUPS = 200

#: A note lists at most this many names, each cut to ``_NOTE_NAME_CHARS``, so a
#: note stays a line however many or long the names are.
_NOTE_NAMES = 20
_NOTE_NAME_CHARS = 100


def _shown(name: str) -> str:
    return name if len(name) <= _NOTE_NAME_CHARS else name[: _NOTE_NAME_CHARS - 1] + "…"


def _names(names: list[str]) -> str:
    shown = ", ".join(_shown(n) for n in names[:_NOTE_NAMES])
    more = len(names) - _NOTE_NAMES
    return shown if more <= 0 else f"{shown} and {more} more"


def _first_names(entries: Iterable[str]) -> tuple[list[str], int]:
    """The first ``_MAX_FOLDER_ENTRIES`` names in order, and how many more there are.

    Reads the listing one entry at a time and holds only the names it keeps.
    """
    count = 0

    def counted() -> Iterable[str]:
        nonlocal count
        for entry in entries:
            count += 1
            yield entry

    kept = heapq.nsmallest(_MAX_FOLDER_ENTRIES, counted())
    return kept, count - len(kept)


class _Dest:
    """A folder the copy writes into, held open where the platform allows.

    On POSIX the folder is opened once with ``O_NOFOLLOW`` and every name is
    created, removed and opened relative to that fd, so every call reaches the
    folder that was opened. On Windows (no ``dir_fd``) names are joined to the
    path; neither the server nor a chat is sandboxed there. The spill folder itself
    is *held* there: while it is open it cannot be renamed or deleted, and a new file
    must really sit in it. Windows turns only an empty folder into a link in place, so
    the held folder keeps one small open file of its own until ``close``.
    """

    def __init__(
        self,
        path: Path,
        fd: Optional[int],
        held: "platform_compat.PinnedDirectory | None" = None,
    ) -> None:
        self.path = path
        self.fd = fd
        self.held = held
        self.kept: tuple[int, str] | None = None

    def keep_not_empty(self) -> None:
        """Make the held folder's own file, before anything else is done by name."""
        name = f".held-{secrets.token_hex(8)}"
        self.kept = (self.create(name), name)

    def _name(self, name: str) -> Any:
        return name if self.fd is not None else self.path / name

    def create(self, name: str) -> int:
        if self.held is not None:
            return self.held.create_file(name)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        return os.open(self._name(name), flags, 0o600, dir_fd=self.fd)

    def unlink(self, name: str) -> None:
        with contextlib.suppress(FileNotFoundError):
            if self.held is not None:
                self.held.unlink(name)
            else:
                os.unlink(self._name(name), dir_fd=self.fd)

    def subfolder(self, name: str) -> "_Dest":
        os.mkdir(self._name(name), 0o700, dir_fd=self.fd)
        if self.fd is None:
            platform_compat.restrict_dir_to_owner(self.path / name)
            return _Dest(self.path / name, None)
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        return _Dest(self.path / name, os.open(name, flags, dir_fd=self.fd))

    def remove_tree(self, name: str) -> None:
        if self.fd is None:
            platform_compat.rmtree_force(self.path / name)
        else:
            shutil.rmtree(name, dir_fd=self.fd, ignore_errors=True)

    def free_bytes(self) -> int:
        if self.fd is None:
            return shutil.disk_usage(self.path).free
        info = os.fstatvfs(self.fd)
        return info.f_bavail * info.f_frsize

    def close(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
        if self.kept is not None:
            fd, name = self.kept
            self.kept = None
            os.close(fd)
            with contextlib.suppress(OSError):  # the daily cleanup takes what stays
                self.unlink(name)
        if self.held is not None:
            self.held.close()


def _open_spill_dir() -> _Dest:
    directory = spill._spill_dir()
    if _WINDOWS:
        if platform_compat.is_link_or_junction(directory):
            raise _Refused("the spill folder is a link")
        with contextlib.suppress(FileExistsError):
            os.mkdir(directory, 0o700)  # never looks behind a link put there meanwhile
        try:
            held = platform_compat.pinned_directory(directory, links_only=True)
        except OSError as exc:
            raise _Refused(f"the spill folder cannot be held ({exc.strerror})") from exc
        folder = _Dest(directory, None, held)
        try:
            folder.keep_not_empty()
            platform_compat.make_owner_only_dir(directory)
        except BaseException:
            folder.close()
            raise
        return folder
    with contextlib.suppress(FileExistsError):
        os.mkdir(directory, 0o700)  # mkdir never follows a link at the name
    try:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError as exc:
        raise _Refused(f"the spill folder is not a plain folder ({exc.strerror})") from exc
    try:
        if os.fstat(fd).st_uid != platform_compat.effective_uid():
            raise _Refused("the spill folder belongs to another account")
        # Owner-only: the folder holds tool results, which may carry secrets.
        os.fchmod(fd, 0o700)  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions  # noqa: E501  # fmt: skip
    except BaseException:
        os.close(fd)
        raise
    return _Dest(directory, fd)


def _open_posix(temp_dir: Path, parts: list[str]) -> int:
    """An fd for ``temp_dir/parts``: no step and not the last name follows a link."""
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(temp_dir, dir_flags)
    try:
        for part in parts[:-1]:
            try:
                nxt = os.open(part, dir_flags, dir_fd=fd)
            except OSError as exc:
                raise _Refused(f"a step that is not a plain folder ({exc.strerror})") from exc
            os.close(fd)
            fd = nxt
        try:
            return os.open(parts[-1], _READ_FLAGS, dir_fd=fd)
        except OSError as exc:
            raise _Refused(f"not opened without following a link ({exc.strerror})") from exc
    finally:
        os.close(fd)


def _windows_path(temp_dir: Path, parts: list[str]) -> Path:
    """``temp_dir/parts`` after the path checks Windows can make (no fd walk there)."""
    current = temp_dir
    for part in parts:
        current = current / part
        if platform_compat.is_link_or_junction(current):
            raise _Refused("a link or junction on the way")
    root = os.path.realpath(temp_dir)
    real = os.path.realpath(current)
    if real == root or os.path.commonpath([root, real]) != root:
        raise _Refused("outside the server's own temp folder")
    return current


def _copy_fd(fd: int, size: int, dest: _Dest, name: str) -> None:
    """Copy the first *size* bytes of *fd* into a new owner-only *name* in *dest*.

    Always closes *fd* and leaves no partial file. *size* is the file's size when
    it was checked, so a file the server keeps growing is copied as it was then.
    """
    try:
        if size > _MAX_FILE_BYTES:
            raise _TooBig()
        if size > dest.free_bytes() - _DISK_RESERVE_BYTES:
            raise _NoRoom()
        out = dest.create(name)
    except BaseException:
        os.close(fd)
        raise
    try:
        with os.fdopen(fd, "rb") as src, os.fdopen(out, "wb") as dst:
            left = size
            while left > 0 and (chunk := src.read(min(left, 1024 * 1024))):
                dst.write(chunk)
                left -= len(chunk)
    except BaseException:
        dest.unlink(name)
        raise


def _copy_regular(fd: int, dest: _Dest, name: str) -> None:
    """Check the open *fd* is a plain file, then copy it. Always closes *fd*."""
    try:
        info = os.fstat(fd)
        _check_regular(info)
    except BaseException:
        os.close(fd)
        raise
    _copy_fd(fd, info.st_size, dest, name)


def _too_big_note(names: list[str]) -> str:
    stays, it = ("stays", "it is") if len(names) == 1 else ("stay", "each is")
    return (
        f"[Kiro Crew: {_names(names)} {stays} in the server's temp folder, which file "
        f"tools cannot open: {it} larger than 256 MiB, the most one copy takes. To read "
        f"{'it' if len(names) == 1 else 'them'}, set TMPDIR, TMP and TEMP in this server's "
        "env to a folder outside the data home, then call the tool again.]"
    )


class _Copier:
    """The copies for ONE result line. The same path named twice is copied once."""

    def __init__(self, temp_dir: Path, server_name: str) -> None:
        self.temp_dir = temp_dir
        self.prefix = spill._sanitize_server_name(server_name) + COPY_TAG
        self.done: dict[tuple[str, ...], tuple[Optional[str], list[str]]] = {}
        self.notes: list[str] = []
        self.skipped = 0  # paths past ``_MAX_LOOKUPS``, left as they were

    def full(self, parts: list[str]) -> bool:
        """Whether *parts* is a new name and this result has looked up its most."""
        return tuple(parts) not in self.done and len(self.done) >= _MAX_LOOKUPS

    def copy(self, parts: list[str]) -> Optional[str]:
        """The copy's path, or None. Its notes are added on every call, so a
        path named again after a caller dropped them still says why;
        ``copy_named_temp_files`` drops the repeats."""
        key = tuple(parts)
        if key not in self.done:
            mark = len(self.notes)
            copied = self._copy(parts)
            self.done[key] = (copied, self.notes[mark:])
            del self.notes[mark:]
        copied, notes = self.done[key]
        self.notes.extend(n for n in notes if n not in self.notes)
        return copied

    def exists(self, parts: list[str]) -> bool:
        """Whether the named entry is there (a link counts), copied or not."""
        return os.path.lexists(os.path.join(self.temp_dir, *parts))

    def _copy(self, parts: list[str]) -> Optional[str]:
        name = f"{self.prefix}{secrets.token_hex(4)}-{_safe_name(parts[-1])}"
        try:
            dest = _open_spill_dir()
            try:
                if _WINDOWS:
                    self._copy_windows(parts, dest, name)
                else:
                    self._copy_posix(parts, dest, name)
            finally:
                dest.close()
        except (_Refused, ValueError) as exc:
            # ValueError: a name ``os.open`` cannot take (an embedded NUL).
            logger.info("temp-copy: a path in %s is not copied: %s", self.temp_dir.name, exc)
            return None
        except _NoRoom:
            self.notes.append(
                f"[Kiro Crew: {_shown(parts[-1])} stays in the server's temp folder, which file tools "
                "cannot open: a copy would leave less than 1 GiB of free disk. Free some "
                "space, then call the tool again.]"
            )
            return None
        except _TooBig as exc:
            # A folder names the files that are too big; a file names itself.
            self.notes.append(_too_big_note(exc.args[0] if exc.args else [parts[-1]]))
            return None
        except _NothingToCopy as exc:
            self.notes.append(
                f"[Kiro Crew: {_shown(parts[-1])} stays in the server's temp folder, which file tools "
                f"cannot open: none of its {exc.args[0]} is a plain file, and only plain "
                "files are copied. To read it, set TMPDIR, TMP and TEMP in this server's env "
                "to a folder outside the data home, then call the tool again.]"
            )
            return None
        except OSError as exc:
            if exc.errno == errno.ENOENT and not self.exists(parts):
                return None  # the named file is gone: nothing to copy, nothing to say
            self.notes.append(
                f"[Kiro Crew: {_shown(parts[-1])} stays in the server's temp folder, which file tools "
                f"cannot open: the copy failed ({exc.strerror or exc}). Call the tool again.]"
            )
            return None
        return str(spill._spill_dir() / name)

    def _copy_posix(self, parts: list[str], dest: _Dest, name: str) -> None:
        fd = _open_posix(self.temp_dir, parts)
        try:
            is_dir = stat.S_ISDIR(os.fstat(fd).st_mode)
        except BaseException:
            os.close(fd)
            raise
        if not is_dir:
            _copy_regular(fd, dest, name)
            return
        try:
            with os.scandir(fd) as listing:
                names, over_cap = _first_names(entry.name for entry in listing)

            def open_child(child: str) -> int:
                return os.open(child, _READ_FLAGS, dir_fd=fd)

            self._copy_folder(_shown(parts[-1]), names, over_cap, open_child, dest, name)
        finally:
            os.close(fd)

    def _copy_windows(self, parts: list[str], dest: _Dest, name: str) -> None:
        source = _windows_path(self.temp_dir, parts)
        if not os.path.isdir(source):
            _copy_regular(os.open(source, _READ_FLAGS), dest, name)
            return

        def open_child(child: str) -> int:
            path = _windows_path(self.temp_dir, [*parts, child])
            if os.path.isdir(path):  # Windows refuses to open a folder; left out, as on POSIX
                raise _Refused("a subfolder")
            return os.open(path, _READ_FLAGS)

        with os.scandir(source) as listing:
            names, over_cap = _first_names(entry.name for entry in listing)
        self._copy_folder(_shown(parts[-1]), names, over_cap, open_child, dest, name)

    def _copy_folder(
        self,
        label: str,
        names: list[str],
        over_cap: int,
        open_child: Any,
        dest: _Dest,
        name: str,
    ) -> None:
        folder = dest.subfolder(name)
        left_out = 0
        no_room: list[str] = []
        too_big: list[str] = []
        failed: list[str] = []
        first_error: Optional[OSError] = None
        copied = 0
        cap_note = (
            f"[Kiro Crew: read only the first {_MAX_FOLDER_ENTRIES} entries of {label}, the "
            f"most one copy reads. {over_cap} more left out.]"
        )
        try:
            used: set[str] = set()
            for index, child_name in enumerate(names):
                try:
                    child = open_child(child_name)
                except (_Refused, ValueError):
                    left_out += 1
                    continue
                except OSError as exc:
                    if exc.errno in _NOT_A_PLAIN_FILE:  # a link or a socket, refused by open
                        left_out += 1
                    elif exc.errno != errno.ENOENT:  # ENOENT: gone since the listing, quiet
                        failed.append(child_name)
                        first_error = first_error or exc
                    continue
                # Two names can clean up to one; the later one gets its index.
                copy_name = _safe_name(child_name)
                while copy_name in used:
                    copy_name = f"{index}-{copy_name}"
                used.add(copy_name)
                try:
                    _copy_regular(child, folder, copy_name)
                except _Refused:
                    left_out += 1
                except _NoRoom:
                    no_room.append(child_name)
                except _TooBig:
                    too_big.append(child_name)
                except OSError as exc:
                    failed.append(child_name)
                    first_error = first_error or exc
                else:
                    copied += 1
            if not copied:
                if over_cap:
                    self.notes.append(cap_note)
                if first_error is not None:
                    raise first_error
                if no_room:
                    raise _NoRoom()
                if too_big:
                    raise _TooBig(too_big)
                if left_out:
                    count = f"{left_out} entries" if left_out != 1 else "1 entry"
                    raise _NothingToCopy(f"first {count}" if over_cap else count)
        except BaseException:
            folder.close()
            dest.remove_tree(name)
            raise
        folder.close()
        if no_room:
            verb, pronoun = ("stays", "it") if len(no_room) == 1 else ("stay", "them")
            self.notes.append(
                f"[Kiro Crew: {_names(no_room)} {verb} in the server's temp folder, "
                f"which file tools cannot open: copying {pronoun} would leave less than "
                "1 GiB of free disk. Free some space, then call the tool again.]"
            )
        if too_big:
            self.notes.append(_too_big_note(too_big))
        if failed and first_error is not None:
            verb = "stays" if len(failed) == 1 else "stay"
            self.notes.append(
                f"[Kiro Crew: {_names(failed)} {verb} in the server's temp folder, which "
                f"file tools cannot open: the copy failed ({first_error.strerror or first_error})."
                " Call the tool again.]"
            )
        if left_out:
            what = (
                "1 entry that is not a plain file (a subfolder or a link) was"
                if left_out == 1
                else f"{left_out} entries that are not plain files (a subfolder or a link) were"
            )
            self.notes.append(
                f"[Kiro Crew: copied the files of {label} so you can read them. {what} left out.]"
            )
        if over_cap:
            self.notes.append(cap_note)


def _rewrite_text(text: str, pattern: re.Pattern[str], copier: _Copier) -> str:
    plain = _spellings(copier.temp_dir)
    fold = str.lower if _WINDOWS else str
    encoded_roots = {fold(_encoded(s)) for s in plain} - {fold(s) for s in plain}

    def attempts(root: str, rest: str) -> list[tuple[str, str, bool]]:
        """``(candidate, name to copy, written as a URI)`` in the order they are tried.

        The whole match first, then one closing punctuation mark shorter at a
        time, then without a ``:line`` suffix, so a real name that ends in one
        of those still wins. A spelling that is there stops the search.
        A %-escaped spelling (a ``file://`` URI in text) is also tried unescaped.
        """
        encoded = fold(root) in encoded_roots
        # One closing mark at a time, so ``notes_.`` tries ``notes_`` before ``notes``.
        # shortcut: only the last three marks step one at a time, then all of them
        # go at once, so a run of marks costs a few tries, not one per mark.
        # No candidate over ``_MAX_PATH_CHARS`` is built (``replace`` checked the
        # stripped one fits).
        stripped = rest.rstrip(_TRAILING)
        last = max(len(rest) - 4, len(stripped))
        ends = range(min(len(rest) - 1, _MAX_PATH_CHARS), last, -1)
        whole = [rest, _without_line_suffix(rest)] if len(rest) <= _MAX_PATH_CHARS else []
        out: list[tuple[str, str, bool]] = []
        for candidate in dict.fromkeys(
            (
                *whole[:1],
                *(rest[:end] for end in ends),
                stripped,
                *whole[1:],
                _without_line_suffix(stripped),
            )
        ):
            # Windows drops a final dot or space from a name, so ``a.md.`` would
            # open ``a.md`` and keep the sentence's dot; the shorter try names it.
            if not candidate or (_WINDOWS and candidate.endswith((".", " "))):
                continue
            if not encoded:
                out.append((candidate, candidate, False))
            if encoded or ("%" in candidate and unquote(candidate) != candidate):
                out.append((candidate, unquote(candidate), True))
        return out

    def replace(match: re.Match[str]) -> str:
        root, rest = match.group("root"), match.group("rest")
        if match.group("more") is not None or (
            len(rest) > _MAX_PATH_CHARS and len(rest.rstrip(_TRAILING)) > _MAX_PATH_CHARS
        ):
            return match.group(0)  # longer than any path that opens
        # When no spelling copies, the notes of the last one that said something
        # are kept, so a refused copy is never silent. A spelling that copies
        # drops the earlier ones and keeps only its own.
        kept: list[str] = []
        for candidate, name, as_uri in attempts(root, rest):
            try:
                parts = _parts(name)
            except _Refused:
                continue
            if copier.full(parts):
                copier.skipped += 1
                return match.group(0)
            mark = len(copier.notes)
            copied = copier.copy(parts)
            said = copier.notes[mark:]
            del copier.notes[mark:]
            if copied is None:
                if copier.exists(parts):
                    # It is there and was refused: no shorter name stands in for
                    # it, and only its own notes say why.
                    kept = said
                    break
                kept = said or kept
                continue
            if as_uri:
                copied = quote(copied.replace("\\", "/"), safe="/:")
            elif "\\\\" in root:
                copied = copied.replace("\\", "\\\\")
            elif _WINDOWS and "\\" not in root:
                # Named with forward slashes (a file URI in text): answer alike.
                copied = copied.replace("\\", "/")
            copier.notes.extend(said)  # what the copy itself reports (a folder's left-outs)
            return copied + rest[len(candidate) :]
        copier.notes.extend(kept)
        return match.group(0)

    return pattern.sub(replace, text)


def _rewrite_uri(uri: str, pattern: re.Pattern[str], copier: _Copier) -> str:
    if not uri.lower().startswith("file:"):
        return uri
    try:
        split = urlsplit(uri)
    except ValueError:  # a malformed host part
        return uri
    path = unquote(split.path)
    if _WINDOWS and re.fullmatch(r"[A-Za-z]:", split.netloc):
        # ``file://C:/...``: the drive was read as the host.
        path = split.netloc + path
    if _WINDOWS and re.match(r"^/[A-Za-z]:", path):
        path = path[1:]
    spellings = {str(copier.temp_dir), os.path.realpath(copier.temp_dir)}
    if _WINDOWS:
        spellings |= {s.replace("\\", "/") for s in spellings}
    for root in sorted(spellings, key=len, reverse=True):
        prefix = path[: len(root)]
        matches = prefix.lower() == root.lower() if _WINDOWS else prefix == root
        if not matches:
            continue
        rest = path[len(root) :]
        if not rest.startswith(("/", "\\") if _WINDOWS else ("/",)):
            continue
        if len(rest) > _MAX_PATH_CHARS:
            return uri  # longer than any path that opens
        try:
            parts = _parts(rest)
        except _Refused:
            return uri
        if copier.full(parts):
            copier.skipped += 1
            return uri
        copied = copier.copy(parts)
        return uri if copied is None else Path(copied).as_uri()
    return uri


def _rewrite_item(item: Any, pattern: re.Pattern[str], copier: _Copier) -> Any:
    if not isinstance(item, dict):
        return item
    kind = item.get("type")
    if kind == "text" and isinstance(item.get("text"), str):
        return {**item, "text": _rewrite_text(item["text"], pattern, copier)}
    if kind == "resource_link" and isinstance(item.get("uri"), str):
        return {**item, "uri": _rewrite_uri(item["uri"], pattern, copier)}
    resource = item.get("resource")
    if kind == "resource" and isinstance(resource, dict) and isinstance(resource.get("uri"), str):
        uri = _rewrite_uri(resource["uri"], pattern, copier)
        return {**item, "resource": {**resource, "uri": uri}}
    return item


def copy_named_temp_files(line: bytes, temp_dir: Path, server_name: str) -> bytes:
    """*line* with every file it names inside *temp_dir* copied out and renamed.

    Only a result's ``content`` items are read: text, a ``resource_link`` and an
    embedded ``resource`` uri. Any failure returns the line unchanged: this
    never breaks a result.
    """
    try:
        msg = parse_json_object_line(line)
        if msg is None or "method" in msg:
            return line
        result = msg.get("result")
        if not isinstance(result, dict):
            return line
        content = result.get("content")
        if not isinstance(content, list):
            return line
        pattern = _pattern(temp_dir)
        copier = _Copier(temp_dir, server_name)
        rewritten = [_rewrite_item(item, pattern, copier) for item in content]
        if copier.skipped:
            more = (
                "1 more path stays" if copier.skipped == 1 else f"{copier.skipped} more paths stay"
            )
            copier.notes.append(
                f"[Kiro Crew: this result names more files than one result copies. {more} in "
                "the server's temp folder, which file tools cannot open. Ask for fewer files "
                "at a time.]"
            )
        if copier.notes:
            rewritten.append({"type": "text", "text": "\n".join(dict.fromkeys(copier.notes))})
        if rewritten == content:
            return line
        out = {**msg, "result": {**result, "content": rewritten}}
        return json.dumps(out, separators=(",", ":")).encode("utf-8") + b"\n"
    except Exception:
        logger.warning("temp-copy: could not rewrite a result of %s", server_name, exc_info=True)
        return line


def cleanup_spill_copy_folders() -> int:
    """Remove copied folders older than the spill folder's own 24 h.

    Runs at gateway start and hourly while it is up.
    """
    return cleanup_old_copy_folders(spill._SPILL_MAX_AGE_SECS, time.time())


def cleanup_old_copy_folders(max_age_secs: float, now: float) -> int:
    """Remove copied FOLDERS in ``mcp_spill/`` older than *max_age_secs*.

    ``spill.cleanup_old_spill_files`` removes copied files (regular files in that
    folder); this takes the folders a named folder was copied into. A link at the
    spill folder or at an entry is never followed. Every delete goes through a
    handle (``pinned_directory``), so a folder swapped for a link after the check
    loses nothing in the link's target.
    """
    directory = spill._spill_dir()
    if platform_compat.is_link_or_junction(directory) or not directory.is_dir():
        return 0
    removed = 0
    with contextlib.suppress(OSError):
        with platform_compat.pinned_directory(directory, links_only=True) as held:
            for name in held.names():
                info = held._lstat(name) if COPY_TAG in name else None
                if info is None or not stat.S_ISDIR(info.st_mode):
                    continue
                if now - info.st_mtime <= max_age_secs:
                    continue
                with contextlib.suppress(OSError):
                    with held.child(name) as folder:  # refuses a link at the name
                        _empty(folder)
                    held.rmdir(name)
                    removed += 1
    return removed


def _empty(folder: platform_compat.PinnedDirectory) -> None:
    """Delete everything in *folder* through its handle. What cannot go stays."""
    for name in folder.names():
        with contextlib.suppress(OSError):
            if not folder.is_dir(name):
                folder.unlink(name)
                continue
            with folder.child(name) as inner:
                _empty(inner)
            folder.rmdir(name)
