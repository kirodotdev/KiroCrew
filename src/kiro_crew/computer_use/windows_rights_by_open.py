"""Whether this account holds a right on a path, asked of the kernel by opening the path.

``launch_windows`` judges a program file and every folder above it by reading the security
descriptor and asking ``AccessCheck`` which rights it grants this token. Some folders do not
let this account read their descriptor at all. Measured as a standard user on Windows
Server 2025 (build 26100): ``C:\\Program Files\\WindowsApps`` grants ``BUILTIN\\Users``
access only through a conditional entry that matches packaged processes, so a standard
user's desktop process gets ``ERROR_ACCESS_DENIED`` from ``GetNamedSecurityInfoW``, from
``icacls`` and from ``CreateFileW`` with no access asked for.

The kernel still answers the question the descriptor would have: an open runs the access
check on exactly the access it requests. :func:`rights_granted_by_open` opens the path once
for each right in the mask it is given, with that right alone, and closes any handle at
once. Nothing is created, written or changed. For each right:

* ``STATUS_ACCESS_DENIED`` means the right is not held;
* a successful open, or ``STATUS_SHARING_VIOLATION``, means it is held: the access check
  runs before the share check, so a sharing violation comes from a check already passed;
* any other answer is unknown, and so is the whole question.

It opens with ``NtOpenFile`` rather than ``CreateFileW``. ``CreateFileW`` adds
``SYNCHRONIZE`` and ``FILE_READ_ATTRIBUTES`` to every access it asks for, so on a folder
that withholds either (``WindowsApps`` withholds ``SYNCHRONIZE``) every open is denied
whatever right was asked, so a denial does not say which right is missing. It also turns
several other answers, such as a pending delete, into the same ``ERROR_ACCESS_DENIED``.
``NtOpenFile`` asks for the one right and reports the kernel's own status.

The open options are ``FILE_OPEN_FOR_BACKUP_INTENT`` and ``FILE_OPEN_REPARSE_POINT``: the
second judges the named entry itself, never a link's target. Backup intent changes the
access check only for a token with ``SeBackupPrivilege`` or ``SeRestorePrivilege`` enabled,
which may then read or write whatever the ACL says, so the open would not answer the
question. :func:`rights_granted_by_open` reads the token's privileges first and answers
unknown when either is enabled. A standard user's token holds neither.

The path is converted with ``RtlDosPathNameToNtPathName_U_WithStatus``, the conversion the
Win32 calls on the same string use, so the open judges the object the descriptor read was
refused on.

Never raises: every failure, a fault in a native call included, is an unknown answer, and
the caller counts that as changeable. The structures the calls take are defined once here,
at module level, and the libraries are loaded inside the call, so this module imports on any
platform.
"""

from __future__ import annotations

import ctypes
import logging
import struct
from ctypes import wintypes  # type aliases only; imports cleanly on every platform
from typing import Any

from kiro_crew import platform_compat

logger = logging.getLogger(__name__)

#: ``NTSTATUS`` values from ``ntstatus.h``, compared as unsigned 32-bit numbers.
_STATUS_SUCCESS = 0x00000000
_STATUS_ACCESS_DENIED = 0xC0000022
_STATUS_SHARING_VIOLATION = 0xC0000043
#: The first ``NTSTATUS`` that is not a success: below it the open passed the access check.
_STATUS_FIRST_NOT_SUCCESS = 0x80000000
_NTSTATUS_MASK = 0xFFFFFFFF

#: ``FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE``: the open's own share mode
#: refuses no other open. An open that passes with write-data, append-data or delete access
#: holds it until the close straight after, and for that instant an open elsewhere that
#: does not share that access fails with a sharing violation.
_SHARE_ALL = 0x00000001 | 0x00000002 | 0x00000004
#: ``FILE_OPEN_FOR_BACKUP_INTENT | FILE_OPEN_REPARSE_POINT``.
_OPEN_OPTIONS = 0x00004000 | 0x00200000
#: ``OBJ_CASE_INSENSITIVE``, as the Win32 file calls open a name.
_OBJ_CASE_INSENSITIVE = 0x00000040

#: ``TOKEN_QUERY``, and ``TokenPrivileges`` in the ``TOKEN_INFORMATION_CLASS`` enum.
_TOKEN_QUERY = 0x0008
_TOKEN_PRIVILEGES_CLASS = 3
#: ``SE_BACKUP_PRIVILEGE`` and ``SE_RESTORE_PRIVILEGE``: the LUIDs Windows fixes for
#: ``SeBackupPrivilege`` and ``SeRestorePrivilege`` (high part 0), and ``SE_PRIVILEGE_ENABLED``.
_BACKUP_AND_RESTORE_PRIVILEGES = frozenset({17, 18})
_SE_PRIVILEGE_ENABLED = 0x00000002
#: ``TOKEN_PRIVILEGES``: a ``DWORD`` count, then that many ``LUID_AND_ATTRIBUTES`` entries,
#: each a ``LUID`` (``DWORD`` low part, ``LONG`` high part) and a ``DWORD`` of attributes,
#: packed on four bytes. Read with ``struct`` from the buffer's bytes.
_PRIVILEGE_COUNT = struct.Struct("<I")
_PRIVILEGE_ENTRY = struct.Struct("<IiI")


class _UnicodeString(ctypes.Structure):
    """``UNICODE_STRING``: the converted name, whose buffer the conversion allocates."""

    _fields_ = [
        ("Length", wintypes.USHORT),
        ("MaximumLength", wintypes.USHORT),
        ("Buffer", ctypes.c_void_p),
    ]


class _ObjectAttributes(ctypes.Structure):
    """``OBJECT_ATTRIBUTES``: which object ``NtOpenFile`` opens."""

    _fields_ = [
        ("Length", wintypes.ULONG),
        ("RootDirectory", wintypes.HANDLE),
        ("ObjectName", ctypes.POINTER(_UnicodeString)),
        ("Attributes", wintypes.ULONG),
        ("SecurityDescriptor", ctypes.c_void_p),
        ("SecurityQualityOfService", ctypes.c_void_p),
    ]


class _IoStatusBlock(ctypes.Structure):
    """``IO_STATUS_BLOCK``, which ``NtOpenFile`` fills in and nothing here reads."""

    _fields_ = [("Status", ctypes.c_void_p), ("Information", ctypes.c_size_t)]


def _single_rights(rights: int) -> "list[int]":
    """Each bit set in *rights*, lowest first."""
    return [1 << bit for bit in range(32) if rights & (1 << bit)]


def _privilege_entries(raw: bytes) -> "list[tuple[int, int, int]] | None":
    """Each ``(low, high, attributes)`` in a ``TOKEN_PRIVILEGES`` buffer; ``None`` if malformed."""
    if len(raw) < _PRIVILEGE_COUNT.size:
        return None
    (count,) = _PRIVILEGE_COUNT.unpack_from(raw, 0)
    if _PRIVILEGE_COUNT.size + count * _PRIVILEGE_ENTRY.size > len(raw):
        return None
    return [
        _PRIVILEGE_ENTRY.unpack_from(raw, _PRIVILEGE_COUNT.size + index * _PRIVILEGE_ENTRY.size)
        for index in range(count)
    ]


def _privilege_enabled(raw: bytes, luids: "frozenset[int]") -> "bool | None":
    """Whether a ``TOKEN_PRIVILEGES`` buffer has one of *luids* enabled; ``None`` if malformed."""
    entries = _privilege_entries(raw)
    if entries is None:
        return None
    return any(
        high == 0 and low in luids and attributes & _SE_PRIVILEGE_ENABLED
        for low, high, attributes in entries
    )


def _backup_or_restore_enabled() -> "bool | None":
    """Whether this process's token has ``SeBackupPrivilege`` or ``SeRestorePrivilege`` enabled.

    ``None`` off Windows and when the token's privileges cannot be read. Never raises.
    """
    raw = _token_privileges()
    return None if raw is None else _privilege_enabled(raw, _BACKUP_AND_RESTORE_PRIVILEGES)


def held_privileges() -> "frozenset[int] | None":
    """The LUID of every privilege this process's token holds, enabled or not.

    Only LUIDs with a high part of 0 are listed, as Windows fixes every privilege's. A
    process may enable any privilege its own token holds, so holding one is what counts for
    what this account could do. ``None`` off Windows and when the token's privileges cannot
    be read. Never raises.
    """
    raw = _token_privileges()
    entries = None if raw is None else _privilege_entries(raw)
    if entries is None:
        return None
    return frozenset(low for low, high, _attributes in entries if high == 0)


def _token_privileges() -> "bytes | None":
    """This process's ``TokenPrivileges`` buffer; ``None`` off Windows or unread. Never raises."""
    if not platform_compat.IS_WINDOWS:
        return None
    try:
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)  # type: ignore[attr-defined]
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        advapi32.OpenProcessToken.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.HANDLE),
        ]
        advapi32.OpenProcessToken.restype = wintypes.BOOL
        advapi32.GetTokenInformation.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        advapi32.GetTokenInformation.restype = wintypes.BOOL
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        token = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(
            kernel32.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)
        ):
            return None
        try:
            needed = wintypes.DWORD()
            advapi32.GetTokenInformation(
                token, _TOKEN_PRIVILEGES_CLASS, None, 0, ctypes.byref(needed)
            )
            if needed.value < _PRIVILEGE_COUNT.size:
                return None
            buffer = ctypes.create_string_buffer(needed.value)
            if not advapi32.GetTokenInformation(
                token, _TOKEN_PRIVILEGES_CLASS, buffer, needed.value, ctypes.byref(needed)
            ):
                return None
            return buffer.raw
        finally:
            kernel32.CloseHandle(token)
    except Exception:  # noqa: BLE001 - an unread privilege list leaves the answer unknown
        logger.debug("computer-use: the token's privileges could not be read", exc_info=True)
        return None


def _granted_by_one_open(
    ntdll: Any, kernel32: Any, attributes: _ObjectAttributes, right: int
) -> "bool | None":
    """One open of *attributes*' path with *right* alone: held, not held, or ``None``."""
    handle = wintypes.HANDLE()
    io_status = _IoStatusBlock()
    try:
        status = (
            int(
                ntdll.NtOpenFile(
                    ctypes.byref(handle),
                    right,
                    ctypes.byref(attributes),
                    ctypes.byref(io_status),
                    _SHARE_ALL,
                    _OPEN_OPTIONS,
                )
            )
            & _NTSTATUS_MASK
        )
    finally:
        if handle.value:
            kernel32.CloseHandle(handle)
    if status == _STATUS_ACCESS_DENIED:
        return False
    if status == _STATUS_SHARING_VIOLATION or status < _STATUS_FIRST_NOT_SUCCESS:
        return True
    return None


def rights_granted_by_open(path: str, rights: int) -> "bool | None":
    """Whether this account holds any of the *rights* bits on *path*, asked by opening it.

    ``True`` when an open with one of the rights alone passes the access check, ``False``
    when the kernel denies every one, ``None`` when that cannot be told: off Windows, with
    ``SeBackupPrivilege`` or ``SeRestorePrivilege`` enabled, when the privileges or the
    path cannot be read, when an open answers anything but a success, a sharing violation
    or a denial, and when a native call faults. The opens stop at the first right that is
    held or unknown. Every handle is closed before the next open, and the converted name
    is freed on every path out. Never raises.
    """
    if not platform_compat.IS_WINDOWS:
        return None
    try:
        if _backup_or_restore_enabled() is not False:
            return None
        ntdll = ctypes.WinDLL("ntdll")  # type: ignore[attr-defined]
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        # NTSTATUS is a LONG; read unsigned so it compares with the ntstatus.h values.
        ntdll.RtlDosPathNameToNtPathName_U_WithStatus.argtypes = [
            wintypes.LPCWSTR,
            ctypes.POINTER(_UnicodeString),
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        ntdll.RtlDosPathNameToNtPathName_U_WithStatus.restype = wintypes.ULONG
        ntdll.RtlFreeUnicodeString.argtypes = [ctypes.POINTER(_UnicodeString)]
        ntdll.RtlFreeUnicodeString.restype = None
        ntdll.NtOpenFile.argtypes = [
            ctypes.POINTER(wintypes.HANDLE),
            wintypes.DWORD,
            ctypes.POINTER(_ObjectAttributes),
            ctypes.POINTER(_IoStatusBlock),
            wintypes.ULONG,
            wintypes.ULONG,
        ]
        ntdll.NtOpenFile.restype = wintypes.ULONG
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        name = _UnicodeString()
        converted = ntdll.RtlDosPathNameToNtPathName_U_WithStatus(
            path, ctypes.byref(name), None, None
        )
        if int(converted) & _NTSTATUS_MASK != _STATUS_SUCCESS:
            return None
        try:
            attributes = _ObjectAttributes(
                ctypes.sizeof(_ObjectAttributes),
                None,
                ctypes.pointer(name),
                _OBJ_CASE_INSENSITIVE,
                None,
                None,
            )
            for right in _single_rights(rights):
                held = _granted_by_one_open(ntdll, kernel32, attributes, right)
                if held is not False:
                    return held
            return False
        finally:
            ntdll.RtlFreeUnicodeString(ctypes.byref(name))
    except Exception:  # noqa: BLE001 - a rights answer we cannot get must not raise
        logger.debug("computer-use: could not open %s to check its rights", path, exc_info=True)
        return None


__all__ = ["held_privileges", "rights_granted_by_open"]
