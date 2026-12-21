"""Whether the process a record names is still the one that wrote it.

Ported from Kiro Crew's ``kiro_crew.dashboard.crash_dump_store``
(``pid_identity_alive``, ``current_process_identity``) and the ``platform_compat``
readers they use (``pid_exists``, ``pid_liveness``, ``get_process_start_id``,
``is_exec_supervisor_of_this_process``). Standard library only.

It reads and answers and signals nothing. On Windows ``os.kill(pid, 0)`` TERMINATES
the target instead of probing it, so nothing here calls it there.

One departure from the host: on macOS the host reads a ZOMBIE's start identity from the
kernel's process list when ``libproc`` refuses it. Here that start identity is unknown
(``None``), which every reader treats as "cannot compare" and falls back to plain pid
liveness, the conservative direction.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import re
import socket
import struct
import sys
from ctypes import wintypes
from typing import Any

from ._native import (
    IS_POSIX,
    IS_WINDOWS,
    PROCESS_QUERY_LIMITED_INFORMATION,
    WINDOWS_PID_MAX,
    ProcessEntry32,
    windows_last_error,
)

__all__ = ["current_process_identity", "pid_exists", "pid_identity_alive"]

_PID_DEAD = "dead"
_PID_ALIVE = "alive"
_PID_UNSIGNALABLE = "unsignalable"

#: Shape of a start identity in the current representation: a Linux jiffy count or a
#: Windows ``FILETIME`` (digits), or macOS's ``"<seconds>.<microseconds>"``. An
#: allowlist: a value of any other shape (an old ``ps``-rendered token) is "unknown".
_CURRENT_START_ID_RE = re.compile(r"\A\d+(?:\.\d+)?\Z")

#: Longest ``/proc/<pid>/stat`` token read as a number (a 64-bit counter's digits).
_STAT_TOKEN_MAX_DIGITS = 20

#: Bounds the parent walk of the exec-supervisor check.
_ANCESTRY_MAX_DEPTH = 64

#: A Python interpreter's file name: python, python3, python3.12, python3.13t,
#: python.exe, and the macOS framework build's ``Python``.
_PYTHON_INTERPRETER_NAME = re.compile(r"python(\d+(\.\d+)*)?[a-z]?(\.exe)?", re.IGNORECASE)

_DARWIN_BSDINFO_SIZE = 136
_DARWIN_OFF_START_TVSEC = 120
_DARWIN_OFF_START_TVUSEC = 128
_DARWIN_PIDPATH_MAXSIZE = 4 * 1024

_darwin_libproc: Any = None
_darwin_libproc_loaded = False


# ── liveness ──


def _pid_liveness(pid: int) -> str:
    """Dead, alive, or unsignalable (exists but cannot be signalled, or unknown).

    POSIX: ``os.kill(pid, 0)``. Windows: ``OpenProcess`` for query, then the exit
    code; a failed open is dead only for ``ERROR_INVALID_PARAMETER`` and alive for
    ``ERROR_ACCESS_DENIED``. A pid wider than a DWORD is unsignalable, never truncated.
    """
    if IS_POSIX:
        try:
            os.kill(pid, 0)
            return _PID_ALIVE
        except ProcessLookupError:
            return _PID_DEAD
        except PermissionError:
            return _PID_UNSIGNALABLE
        except OverflowError:
            return _PID_UNSIGNALABLE
        except OSError:
            return _PID_UNSIGNALABLE
    if pid > WINDOWS_PID_MAX:  # pragma: no cover - Windows
        return _PID_UNSIGNALABLE
    try:  # pragma: no cover - Windows
        still_active = 259
        error_access_denied = 5
        error_invalid_parameter = 87
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if handle:
            # OpenProcess succeeds for an exited process while any handle to it is
            # open, so the exit code decides.
            try:
                code = wintypes.DWORD()
                got = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
                if got and code.value != still_active:
                    return _PID_DEAD
                return _PID_ALIVE
            finally:
                kernel32.CloseHandle(handle)
        error = windows_last_error()
        if error == error_invalid_parameter:
            return _PID_DEAD
        return _PID_ALIVE if error == error_access_denied else _PID_UNSIGNALABLE
    except Exception:  # pragma: no cover - Windows
        return _PID_UNSIGNALABLE


def pid_exists(pid: int) -> bool:
    """Whether *pid* exists, best effort: anything but proof of death reads as True."""
    return _pid_liveness(pid) != _PID_DEAD


# ── start identity ──


def _stat_tokens(raw: bytes) -> list[bytes] | None:
    """The fields after ``comm`` in raw ``/proc/<pid>/stat`` bytes, never decoded.

    ``comm`` may hold spaces, ``)`` and bytes that are not UTF-8, so the split is
    after the LAST ``)``. Index 0 is ``state`` (field 3).
    """
    rparen = raw.rfind(b")")
    if rparen < 0:
        return None
    return raw[rparen + 1 :].split()


def _stat_token_int(tokens: list[bytes] | None, index: int) -> int | None:
    if tokens is None or index >= len(tokens):
        return None
    token = tokens[index]
    if not token.isdigit() or len(token) > _STAT_TOKEN_MAX_DIGITS:
        return None
    return int(token)


def _linux_stat(pid: int) -> list[bytes] | None:
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            return _stat_tokens(fh.read())
    except OSError:
        return None


def _darwin_libproc_handle() -> Any:  # pragma: no cover - macOS
    """The cached ``libproc`` handle, or None when it cannot be loaded."""
    global _darwin_libproc, _darwin_libproc_loaded
    if _darwin_libproc_loaded:
        return _darwin_libproc
    _darwin_libproc_loaded = True
    try:
        path = ctypes.util.find_library("proc")
        if path is None:
            return None
        lib = ctypes.CDLL(path)
        lib.proc_pidinfo.argtypes = [
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint64,
            ctypes.c_void_p,
            ctypes.c_int,
        ]
        lib.proc_pidinfo.restype = ctypes.c_int
        lib.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        lib.proc_pidpath.restype = ctypes.c_int
    except Exception:
        return None
    _darwin_libproc = lib
    return lib


def _darwin_bsdinfo(pid: int) -> bytes | None:  # pragma: no cover - macOS
    lib = _darwin_libproc_handle()
    if lib is None:
        return None
    try:
        buf = ctypes.create_string_buffer(_DARWIN_BSDINFO_SIZE)
        ret = lib.proc_pidinfo(pid, 3, 0, buf, _DARWIN_BSDINFO_SIZE)  # PROC_PIDTBSDINFO
        return buf.raw if ret > 0 else None
    except Exception:
        return None


def _windows_creation_time(pid: int) -> str | None:  # pragma: no cover - Windows
    """The creation ``FILETIME`` of *pid*, read through a QUERY-ONLY handle."""
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [
            ctypes.POINTER(wintypes.FILETIME)
        ] * 4
        kernel32.GetProcessTimes.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return None
        try:
            times = [wintypes.FILETIME() for _ in range(4)]
            if not kernel32.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
                return None
            value = (int(times[0].dwHighDateTime) << 32) | int(times[0].dwLowDateTime)
            return str(value) if value > 0 else None
        finally:
            kernel32.CloseHandle(handle)
    except Exception:
        return None


def _process_start_id(pid: int) -> str | None:
    """A start identity of *pid* that differs once the pid is recycled, or ``None``.

    In process and non-blocking: Linux ``/proc/<pid>/stat`` field 22; macOS
    ``proc_pidinfo`` start seconds and microseconds; Windows the creation ``FILETIME``.
    ``None`` means "unknown", never "different".
    """
    if pid <= 0:
        return None
    if sys.platform == "linux":
        ticks = _stat_token_int(_linux_stat(pid), 19)
        return None if ticks is None else str(ticks)
    if sys.platform == "darwin":  # pragma: no cover - macOS
        raw = _darwin_bsdinfo(pid)
        if raw is None:
            return None
        sec = struct.unpack_from("<Q", raw, _DARWIN_OFF_START_TVSEC)[0]
        usec = struct.unpack_from("<Q", raw, _DARWIN_OFF_START_TVUSEC)[0]
        return None if sec == 0 else f"{sec}.{usec:06d}"
    if IS_WINDOWS:  # pragma: no cover - Windows
        return _windows_creation_time(pid)
    return None


def _start_ids_comparable(recorded: str, current: str) -> bool:
    """Whether two start identities are the same kind, so a difference means reuse."""
    return bool(_CURRENT_START_ID_RE.match(recorded) and _CURRENT_START_ID_RE.match(current))


def _pid_domain() -> str:
    """The pid table this process's pid means something in: host name, plus the
    pid-namespace id on Linux, as one whitespace-free token."""
    host = socket.gethostname() or "unknown-host"
    try:
        ns = os.readlink("/proc/self/ns/pid")
        host = f"{host}/{ns}"
    except OSError:
        pass
    return re.sub(r"\s+", "-", host)


# ── the exec supervisor ──


def _get_ppid(pid: int) -> int:
    """The parent of *pid*, or -1 when it cannot be read."""
    if sys.platform == "linux":
        try:
            with open(f"/proc/{pid}/status", "rb") as fh:
                for line in fh:
                    if line.startswith(b"PPid:"):
                        value = _stat_token_int(line[len(b"PPid:") :].split(), 0)
                        return -1 if value is None else value
        except OSError:
            return -1
        return -1
    if sys.platform == "darwin":  # pragma: no cover - macOS
        raw = _darwin_bsdinfo(pid)
        return -1 if raw is None else int(struct.unpack_from("<I", raw, 16)[0])
    if IS_WINDOWS:  # pragma: no cover - Windows
        try:
            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            entry_ptr = ctypes.POINTER(ProcessEntry32)
            kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
            kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
            kernel32.Process32First.argtypes = [wintypes.HANDLE, entry_ptr]
            kernel32.Process32First.restype = wintypes.BOOL
            kernel32.Process32Next.argtypes = [wintypes.HANDLE, entry_ptr]
            kernel32.Process32Next.restype = wintypes.BOOL
            snap = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
            if snap == wintypes.HANDLE(-1).value:
                return -1
            try:
                entry = ProcessEntry32()
                entry.dwSize = ctypes.sizeof(ProcessEntry32)
                if not kernel32.Process32First(snap, ctypes.byref(entry)):
                    return -1
                while True:
                    if entry.th32ProcessID == pid:
                        return int(entry.th32ParentProcessID)
                    if not kernel32.Process32Next(snap, ctypes.byref(entry)):
                        return -1
            finally:
                kernel32.CloseHandle(snap)
        except Exception:
            return -1
    return -1


def _process_executable_path(pid: int) -> str | None:
    """The image *pid* runs now (Linux ``/proc/<pid>/exe``, macOS ``proc_pidpath``), or None."""
    if type(pid) is not int or pid <= 0:
        return None
    try:
        if sys.platform == "linux":
            target = os.readlink(f"/proc/{pid}/exe")
            if target.endswith(" (deleted)"):
                target = target[: -len(" (deleted)")]
            return target or None
        if sys.platform == "darwin":  # pragma: no cover - macOS
            lib = _darwin_libproc_handle()
            if lib is None:
                return None
            buf = ctypes.create_string_buffer(_DARWIN_PIDPATH_MAXSIZE)
            length = lib.proc_pidpath(pid, buf, _DARWIN_PIDPATH_MAXSIZE)
            if length <= 0:
                return None
            return buf.raw[:length].decode("utf-8", errors="replace") or None
    except Exception:
        return None
    return None


def _is_python_interpreter_path(path: str) -> bool:
    name = path.replace("\\", "/").rsplit("/", 1)[-1]
    return _PYTHON_INTERPRETER_NAME.fullmatch(name) is not None


def _is_exec_supervisor_of_this_process(pid: int) -> bool:
    """True when *pid* is a live ancestor running a non-Python image, with no Python
    process between it and this one.

    An in-place restart that ``exec``\\ s a supervising launcher leaves the old pid
    alive as an ancestor with its start identity unchanged; what it recorded ended
    with the exec. A Python ancestor may be a live gateway and keeps its verdict, and
    so does an image the host will not report (Windows) or pid <= 1.
    """
    seen: set[int] = set()
    current = os.getppid()
    for _ in range(_ANCESTRY_MAX_DEPTH):
        if current <= 1 or current in seen:
            return False
        exe = _process_executable_path(current)
        if exe is None or _is_python_interpreter_path(exe):
            return False
        if current == pid:
            return True
        seen.add(current)
        current = _get_ppid(current)
    return False


# ── the public pair ──


def current_process_identity() -> tuple[str, str | None]:
    """``(pid_domain, start_id)`` of this process, to record beside ``os.getpid()``."""
    return _pid_domain(), _process_start_id(os.getpid())


def pid_identity_alive(pid: int, pid_domain: str | None, start_id: str | None) -> bool | None:
    """Whether the process a recorded ``(pid, pid_domain, start_id)`` names is alive.

    * ``None``: the pid belongs to a pid table this process cannot see (another host or
      pid namespace). A ``None`` *pid_domain* is probed here.
    * ``False``: the pid is gone; or it is live under a start identity of the same kind
      that differs (the pid was reused), checked BEFORE the own-pid shortcut, since a
      restarted process can be handed its predecessor's pid; or it is the
      exec-supervisor ancestor an in-place restart left behind.
    * ``True``: this process, or a live pid whose start identity matches or cannot be
      compared, the conservative direction.

    *pid* must be a positive ``int`` (``TypeError`` for a ``bool`` or a non-int,
    ``ValueError`` for pid <= 0), so pid 0 and negative pids, which ``kill`` reads as
    process groups, are never probed. Each identity part must be a ``str`` or ``None``.
    """
    if isinstance(pid, bool) or not isinstance(pid, int):
        raise TypeError("pid must be an int")
    if pid <= 0:
        raise ValueError("pid must be positive")
    for part in (pid_domain, start_id):
        if part is not None and not isinstance(part, str):
            raise TypeError("pid_domain and start_id must each be a str or None")
    if pid_domain is not None and pid_domain != _pid_domain():
        return None
    if start_id is not None:
        current = _process_start_id(pid)
        if current is not None and _start_ids_comparable(start_id, current) and current != start_id:
            return False
    if pid == os.getpid():
        return True
    if not pid_exists(pid):
        return False
    return not _is_exec_supervisor_of_this_process(pid)
