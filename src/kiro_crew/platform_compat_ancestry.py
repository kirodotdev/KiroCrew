"""A process's whole chain of parents, or an error: never a chain that was cut short.

``platform_compat.get_ppid`` answers ``-1`` for a process that is gone, one that belongs
to another user and one it could not read, so a walk over it cannot tell the top of the
chain from a gap in it. :func:`process_ancestry` can, on every platform:

* Linux reads ``/proc/<pid>/status``, which any user may read for any process unless
  ``/proc`` is mounted with ``hidepid=``;
* macOS reads ``PROC_PIDT_SHORTBSDINFO``, which the kernel answers for any user's
  process. ``PROC_PIDTBSDINFO``, behind ``get_ppid``, is refused for another user's, and
  the root-owned ``login`` is above every shell in Terminal;
* Windows reads ``NtQuerySystemInformation(SystemProcessInformation)``: one snapshot
  with each process's parent and creation time, which opens no process and so also
  covers those of the system.

:func:`child_map_below` is the way down, on Linux: everything below a few processes,
without reading the others.
"""

from __future__ import annotations

import ctypes
import errno
import os
import sys
from collections.abc import Iterable

from kiro_crew.platform_compat_proctable import (
    _DARWIN_PROC_BSDSHORTINFO_SIZE,
    _DARWIN_PROC_PIDT_SHORTBSDINFO,
    _PROC_READ_CHUNK,
    _darwin_libproc_handle,
)

#: Walks tried before the chain counts as unreadable: two that agree, and one more for a
#: process that ended during them.
_WALKS = 3

_PROC = "/proc"

#: ``SYSTEM_INFORMATION_CLASS.SystemProcessInformation``.
_SYSTEM_PROCESS_INFORMATION = 5
_STATUS_INFO_LENGTH_MISMATCH = 0xC0000004
#: The first buffer tried, and the size past which the table counts as unreadable.
_TABLE_FIRST_BUFFER = 1 << 20
_TABLE_MAX_BUFFER = 1 << 26


def process_ancestry(pid: int) -> list[int]:
    """*pid*, its parent, and so on up to the process that has no parent.

    The top is pid 1, a process whose parent is outside this pid namespace, or on
    Windows one whose parent has exited. On Linux it is also a live process that
    ``hidepid=`` hides from this one, if :func:`_is_beyond_this_user` shows it to be
    another user's or below one: what is above it cannot be read.

    There is no depth limit. Raises ``OSError`` when a parent cannot be read, when the
    chain loops, or when it keeps changing while it is read.
    """
    if sys.platform == "win32":
        return _chain_in_table(pid, _windows_process_table())
    # Two equal walks in a row prove the chain: a parent the second walk still finds
    # above its child has lived since the first, because a child whose parent exits is
    # given another, so its number was never another process's in between.
    previous: list[int] | None = None
    for _ in range(_WALKS):
        chain = _posix_walk(pid)
        if chain is not None and chain == previous:
            return chain
        previous = chain
    raise OSError(f"the parents of process {pid} could not be read")


def child_map_below(roots: Iterable[int]) -> dict[int, list[int]] | None:
    """The children and the session members of *roots* and of everything below them.

    The part of ``proc_child_map(session_members=True)`` that *roots* reach. Linux only.
    Only the processes below them are read: ``getsid`` answers for the others, and it
    opens no file and keeps the GIL, so a busy gateway does not wait once per process.

    The kernel may leave out a child while an earlier one in its list exits, or while the
    thread that started it does. Two equal walks in a row rule that out: whatever left
    between two reads is in the first walk and not in the second. ``None`` when a process
    could not be read or the walks keep differing: read the whole table instead.
    """
    roots = list(roots)
    previous: dict[int, list[int]] | None = None
    for _ in range(_WALKS):
        try:
            found = _walk_down(roots)
        except (OSError, ValueError):
            found = None
        if found is not None and found == previous:
            return found
        previous = found
    return None


def _walk_down(roots: list[int]) -> dict[int, list[int]]:
    """One walk down from *roots*. Raises ``OSError`` when a process below them has gone."""
    listed: set[int] = set()
    members: dict[int, set[int]] = {}
    for name in os.listdir(_PROC):
        if name.isdigit():
            pid = int(name)
            try:
                leader = os.getsid(pid)
            except ProcessLookupError:
                continue  # Exited since the listing.
            listed.add(pid)
            if leader != pid:
                members.setdefault(leader, set()).add(pid)
    found: dict[int, list[int]] = {}
    frontier = list(roots)
    while frontier:
        pid = frontier.pop()
        if pid in found:
            continue
        below = set(members.get(pid, ()))
        # A root may have exited and left its session behind: it has no children to read.
        if pid in listed or pid not in roots or not _is_gone(pid):
            for thread in os.listdir(f"{_PROC}/{pid}/task"):
                children = _read_children(f"{_PROC}/{pid}/task/{thread}/children")
                below.update(map(int, children.split()))
        found[pid] = sorted(below)
        frontier += below
    return found


def _read_children(path: str) -> bytes:
    """A ``task/<tid>/children`` file whole, read until ``os.read`` returns nothing.

    The kernel serves the list a page at a time, so one read of a long list stops short
    of its end. ``os.open`` / ``os.read`` / ``os.close`` for the reason
    ``platform_compat_proctable._read_proc_file`` gives. Raises ``OSError`` as ``open`` does.
    """
    fd = os.open(path, os.O_RDONLY)
    try:
        chunks = []
        while chunk := os.read(fd, _PROC_READ_CHUNK):
            chunks.append(chunk)
    finally:
        os.close(fd)
    return b"".join(chunks)


def _is_gone(pid: int) -> bool:
    """Whether no process has *pid*; one that ``hidepid=`` hides is not gone."""
    try:
        os.getsid(pid)
    except ProcessLookupError:
        return True
    return False


def _posix_walk(pid: int) -> list[int] | None:
    """One walk up from *pid*, or ``None`` when it hit a gap or a loop."""
    chain = [pid]
    seen = {pid}
    while chain[-1] != 1:
        parent = _posix_parent(chain[-1])
        if parent is None or parent in seen:
            return None
        if parent == 0:
            break
        chain.append(parent)
        seen.add(parent)
    return chain


def _posix_parent(pid: int) -> int | None:
    """The parent of *pid*, 0 at the top of the chain, ``None`` when unreadable."""
    return _darwin_parent(pid) if sys.platform == "darwin" else _linux_parent(pid)


def _linux_parent(pid: int) -> int | None:
    try:
        with open(f"{_PROC}/{pid}/status", "rb") as fh:
            for line in fh:
                if line.startswith(b"PPid:"):
                    return int(line[5:])
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.EACCES, errno.EPERM) and _is_beyond_this_user(pid):
            return 0
    except ValueError:
        pass
    return None


def _is_beyond_this_user(pid: int) -> bool:
    """Whether a hidden *pid* is a live process of another user, or in another's session.

    The second is ``sshd``'s own process for a login: it runs as the user, but
    ``hidepid=`` hides it because it changed user after it started. The session it is in
    was made by root's ``sshd`` above it. A session is only ever inherited or made new,
    so a hidden process that this user's processes started has this user's own session
    leader, or one that is gone, and is not taken for the top.
    """
    if _is_another_users(pid):
        return True
    try:
        os.kill(pid, 0)
        leader = os.getsid(pid)
    except (OSError, OverflowError):
        return False
    # 0: the leader is outside this pid namespace. ``kill(0)`` would ask about our own group.
    return leader > 0 and _is_another_users(leader)


def _is_another_users(pid: int) -> bool:
    """Whether *pid* is a live process this user may not signal: only EPERM says so."""
    try:
        os.kill(pid, 0)
    except OSError as exc:
        return exc.errno == errno.EPERM
    except OverflowError:
        pass
    return False


def _darwin_parent(pid: int) -> int | None:
    lib = _darwin_libproc_handle()
    if lib is None:
        return None
    size = _DARWIN_PROC_BSDSHORTINFO_SIZE
    buf = ctypes.create_string_buffer(size)
    if lib.proc_pidinfo(pid, _DARWIN_PROC_PIDT_SHORTBSDINFO, 0, buf, size) != size:
        return None
    # ``pbsi_pid``, then ``pbsi_ppid``: both little-endian uint32.
    if int.from_bytes(buf.raw[0:4], "little") != pid:
        return None
    return int.from_bytes(buf.raw[4:8], "little")


def _chain_in_table(pid: int, table: dict[int, tuple[int, int]]) -> list[int]:
    """The chain above *pid* in a Windows ``{pid: (parent pid, creation time)}`` table.

    Windows keeps the number of a parent that exited, and gives it to a later process. A
    process created after its supposed child is such a later one, not the parent.
    """
    if pid not in table:
        raise OSError(f"process {pid} is not in the process table")
    chain = [pid]
    while True:
        parent, created = table[chain[-1]]
        if parent == 0 or parent not in table or table[parent][1] > created:
            return chain
        if parent in chain:
            raise OSError(f"the parents of process {pid} form a loop")
        chain.append(parent)


class _SystemProcessEntry(ctypes.Structure):
    """The head of ``SYSTEM_PROCESS_INFORMATION``, up to the parent's pid."""

    _fields_ = [
        ("NextEntryOffset", ctypes.c_uint32),
        ("NumberOfThreads", ctypes.c_uint32),
        ("Reserved", ctypes.c_int64 * 3),
        ("CreateTime", ctypes.c_int64),
        ("UserTime", ctypes.c_int64),
        ("KernelTime", ctypes.c_int64),
        ("ImageNameLengths", ctypes.c_uint16 * 2),
        ("ImageNameBuffer", ctypes.c_void_p),
        ("BasePriority", ctypes.c_int32),
        ("UniqueProcessId", ctypes.c_void_p),
        ("InheritedFromUniqueProcessId", ctypes.c_void_p),
    ]


def _windows_process_table() -> dict[int, tuple[int, int]]:
    """``{pid: (parent pid, creation time)}`` of every process, from one snapshot."""
    return _parse_process_table(_windows_process_snapshot())


def _windows_process_snapshot() -> ctypes.Array[ctypes.c_char]:
    query = ctypes.WinDLL("ntdll").NtQuerySystemInformation  # type: ignore[attr-defined]
    query.argtypes = [
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32),
    ]
    query.restype = ctypes.c_uint32
    size = _TABLE_FIRST_BUFFER
    while size <= _TABLE_MAX_BUFFER:
        buf = ctypes.create_string_buffer(size)
        filled = ctypes.c_uint32(0)
        status = query(_SYSTEM_PROCESS_INFORMATION, buf, size, ctypes.byref(filled))
        if status == 0:
            return buf
        if status != _STATUS_INFO_LENGTH_MISMATCH:
            raise OSError(f"NtQuerySystemInformation failed with status {status:#x}")
        size *= 2
    raise OSError("the process table does not fit the largest buffer")


def _parse_process_table(buf: ctypes.Array[ctypes.c_char]) -> dict[int, tuple[int, int]]:
    table: dict[int, tuple[int, int]] = {}
    offset = 0
    while True:
        entry = _SystemProcessEntry.from_buffer(buf, offset)
        table[entry.UniqueProcessId or 0] = (
            entry.InheritedFromUniqueProcessId or 0,
            entry.CreateTime,
        )
        if not entry.NextEntryOffset:
            return table
        offset += entry.NextEntryOffset
