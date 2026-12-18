"""The privileges enabled in this process's token, by name, for the Windows-only tests.

Some answers the rights checks give depend on the token, not only on the ACL: an enabled
take-ownership or relabel privilege grants ``WRITE_OWNER`` to an open that asks for it, and
an enabled backup or restore privilege leaves the kernel open with no answer. ``AccessCheck``
asked for ``MAXIMUM_ALLOWED`` counts none of them (``windows_descriptor_paths``). A standard
user's desktop session holds none of them enabled, and a CI container's administrator can
hold backup and restore enabled. A Windows-only test judges a path whose descriptor it sets,
reads the token here, and asserts the answer for the token it runs under.

Names come from ``LookupPrivilegeNameW``, not from fixed LUIDs, so a test comparing a
module's own privilege read with this one checks that module's constants too.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes  # type aliases only; imports cleanly on every platform

BACKUP_OR_RESTORE = frozenset({"SeBackupPrivilege", "SeRestorePrivilege"})
#: The privileges that grant ``WRITE_OWNER`` to an open that asks for it, whatever the DACL
#: says. Take-ownership was measured (``windows_descriptor_paths``); for relabel, J. Forshaw,
#: "The Much Misunderstood SeRelabelPrivilege" (2021): "even if the caller does not have
#: any access rights to the resource it will still be granted WRITE_OWNER access".
GRANTS_WRITE_OWNER = frozenset({"SeTakeOwnershipPrivilege", "SeRelabelPrivilege"})
#: The privileges that let a token change any file whatever its DACL says, held enabled or
#: not: the two above, and restore, which gives write rights to an open with backup intent.
CHANGES_ANY_FILE = GRANTS_WRITE_OWNER | {"SeRestorePrivilege"}

_TOKEN_QUERY = 0x0008
_TOKEN_PRIVILEGES = 3
_SE_PRIVILEGE_ENABLED = 0x00000002
_NAME_CHARS = 128


class _Luid(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


class _LuidAndAttributes(ctypes.Structure):
    _fields_ = [("Luid", _Luid), ("Attributes", wintypes.DWORD)]


def enabled_privilege_names() -> "frozenset[str]":
    """Every privilege this process's primary token holds enabled. Windows only; raises on failure."""
    return _privilege_names(enabled_only=True)


def held_privilege_names() -> "frozenset[str]":
    """Every privilege this process's primary token holds, enabled or not. Windows only."""
    return _privilege_names(enabled_only=False)


def _privilege_names(*, enabled_only: bool) -> "frozenset[str]":
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    advapi32.OpenProcessToken.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    advapi32.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi32.LookupPrivilegeNameW.argtypes = [
        wintypes.LPCWSTR,
        ctypes.POINTER(_Luid),
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    token = wintypes.HANDLE()
    process = kernel32.GetCurrentProcess()
    if not advapi32.OpenProcessToken(process, _TOKEN_QUERY, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]
    try:
        size = wintypes.DWORD()
        advapi32.GetTokenInformation(token, _TOKEN_PRIVILEGES, None, 0, ctypes.byref(size))
        buffer = ctypes.create_string_buffer(size.value)
        if not advapi32.GetTokenInformation(
            token, _TOKEN_PRIVILEGES, buffer, size, ctypes.byref(size)
        ):
            raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]
        count = wintypes.DWORD.from_buffer(buffer).value
        header = ctypes.sizeof(wintypes.DWORD)
        assert header + count * ctypes.sizeof(_LuidAndAttributes) <= len(buffer), count
        entries = (_LuidAndAttributes * count).from_buffer(buffer, header)
        names = set()
        for entry in entries:
            if enabled_only and not entry.Attributes & _SE_PRIVILEGE_ENABLED:
                continue
            name = ctypes.create_unicode_buffer(_NAME_CHARS)
            length = wintypes.DWORD(_NAME_CHARS)
            if not advapi32.LookupPrivilegeNameW(
                None, ctypes.byref(entry.Luid), name, ctypes.byref(length)
            ):
                raise ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]
            names.add(name.value)
        return frozenset(names)
    finally:
        kernel32.CloseHandle(token)
