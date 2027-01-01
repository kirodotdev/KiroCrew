"""Read another process's command line on Windows, in this process.

``ntdll!NtQueryInformationProcess(ProcessCommandLineInformation)`` on a handle opened
with ``PROCESS_QUERY_LIMITED_INFORMATION``. Windows grants that handle on a process of
the same user in every logon type, so it answers where WMI (``Win32_Process``) does
not: a standard user's network logon (an SSH session) gets an empty
``CommandLine`` from WMI for its own processes. ``platform_compat.process_command_line``
reads through here first and keeps WMI as the fallback; the System page's
``system_windows_probes`` walks the process table with the same reader.

Each reader answers ``None`` when it cannot read, never raises, and off Windows
(no ``ctypes.WinDLL``) there is no reader at all.

Kept out of the ``platform_compat`` owners: each of their module-level names is a
name the facade serves.
"""

from __future__ import annotations

import ctypes
import logging
from typing import Callable

logger = logging.getLogger(__name__)

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
#: ``PROCESSINFOCLASS.ProcessCommandLineInformation`` (Windows 8.1 and later).
_PROCESS_COMMAND_LINE_INFORMATION = 60
#: ``STATUS_INFO_LENGTH_MISMATCH``, ``STATUS_BUFFER_TOO_SMALL`` and
#: ``STATUS_BUFFER_OVERFLOW``: the answer needs the larger buffer it names.
_STATUS_TOO_SMALL = frozenset({0xC0000004, 0xC0000023, 0x80000005})
#: The first buffer tried; a longer command line is read again at the length asked for.
_COMMAND_LINE_FIRST_BUFFER = 4096
#: Windows caps a command line at 32,767 UTF-16 units, so no answer is longer than this.
_COMMAND_LINE_MAX_BUFFER = 65536 + 64


class UnicodeString(ctypes.Structure):
    """``UNICODE_STRING``: the head of a ``ProcessCommandLineInformation`` answer."""

    _fields_ = [
        ("Length", ctypes.c_uint16),
        ("MaximumLength", ctypes.c_uint16),
        ("Buffer", ctypes.c_void_p),
    ]


def command_line_reader() -> Callable[[int], str | None] | None:
    """A function reading one pid's command line, or ``None`` off Windows."""
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        ntdll = ctypes.WinDLL("ntdll")  # type: ignore[attr-defined]
        open_process = kernel32.OpenProcess
        close_handle = kernel32.CloseHandle
        query = ntdll.NtQueryInformationProcess
    except (AttributeError, OSError) as exc:
        logger.debug("process command line reader unavailable: %s", exc)
        return None
    open_process.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    open_process.restype = ctypes.c_void_p
    close_handle.argtypes = [ctypes.c_void_p]
    close_handle.restype = ctypes.c_int
    query.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_uint32),
    ]
    query.restype = ctypes.c_uint32

    def read(pid: int) -> str | None:
        handle = open_process(_PROCESS_QUERY_LIMITED_INFORMATION, 0, pid)
        if not handle:
            return None
        try:
            size = _COMMAND_LINE_FIRST_BUFFER
            while True:
                buf = ctypes.create_string_buffer(size)
                needed = ctypes.c_uint32(0)
                status = query(
                    handle, _PROCESS_COMMAND_LINE_INFORMATION, buf, size, ctypes.byref(needed)
                )
                if status in _STATUS_TOO_SMALL and size < needed.value:
                    if needed.value > _COMMAND_LINE_MAX_BUFFER:
                        return None
                    size = needed.value
                    continue
                if status != 0:
                    return None
                return command_line_from_buffer(buf)
        finally:
            close_handle(handle)

    return read


def read_command_line(pid: int) -> str | None:
    """*pid*'s command line, or ``None`` when it cannot be read here (or off Windows)."""
    reader = command_line_reader()
    if reader is None:
        return None
    try:
        return reader(pid)
    except (OSError, ValueError, ctypes.ArgumentError) as exc:
        logger.debug("process command line native read failed for pid %d: %s", pid, exc)
        return None


def command_line_from_buffer(buf: ctypes.Array[ctypes.c_char]) -> str | None:
    """The command line in a ``ProcessCommandLineInformation`` answer.

    The answer is a ``UNICODE_STRING`` whose ``Buffer`` points into the same block;
    a pointer or length outside the block is refused rather than read.
    """
    head = UnicodeString.from_buffer(buf)
    start = ctypes.addressof(buf)
    offset = (head.Buffer or 0) - start
    length = int(head.Length)
    if not head.Buffer or length % 2 or offset < 0 or offset + length > len(buf):
        return None
    return bytes(buf.raw[offset : offset + length]).decode("utf-16-le", errors="replace")


def split_command_line(command_line: str) -> list[str]:
    """*command_line* split the way the Microsoft C runtime builds ``argv``.

    Spaces and tabs outside quotes separate arguments, and ``"`` toggles quoting
    (an apostrophe is an ordinary character). A run of backslashes is literal
    unless a ``"`` follows it: 2n backslashes then give n and the quote toggles,
    2n+1 give n and a literal ``"``. Inside quotes ``""`` is a literal ``"``.
    So ``"C:\\Program Files\\Python\\python.exe" "-Wignore:x y" -m kiro_crew``
    gives the interpreter path, the one ``-W`` option and the module unquoted.
    """
    args: list[str] = []
    current: list[str] = []
    in_arg = in_quotes = False
    index, length = 0, len(command_line)
    while index < length:
        char = command_line[index]
        if char in " \t" and not in_quotes:
            if in_arg:
                args.append("".join(current))
                current, in_arg = [], False
            index += 1
            continue
        in_arg = True
        if char == "\\":
            run = index
            while index < length and command_line[index] == "\\":
                index += 1
            count = index - run
            if index < length and command_line[index] == '"':
                current.append("\\" * (count // 2))
                if count % 2:
                    current.append('"')
                    index += 1
            else:
                current.append("\\" * count)
            continue
        if char == '"':
            if in_quotes and index + 1 < length and command_line[index + 1] == '"':
                current.append('"')
                index += 2
                continue
            in_quotes = not in_quotes
            index += 1
            continue
        current.append(char)
        index += 1
    if in_arg:
        args.append("".join(current))
    return args
