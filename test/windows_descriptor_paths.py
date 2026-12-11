"""Files and folders whose owner and DACL a Windows-only test sets itself.

A rights answer predicted from a system file's ACL, the real ``WindowsApps`` folder or the
account type depends on the host the suite runs on: the same ``kernel32.dll`` that grants a
standard user no change right granted one to a CI container's token. Nor is the DACL of
``tmp_path`` fixed: pytest makes it with mode ``0o700``, which CPython 3.12.4 and later turn
into a protected DACL giving its owner full control, and which an earlier CPython leaves to
the DACL the temporary folder passes down. A test here makes the paths it judges under
``tmp_path``, makes this token's user their owner and gives each a protected DACL, so its
answer follows from that descriptor and the token's enabled privileges only.

What the privileges change, measured on Windows Server 2025 as a standard user and as
SYSTEM with take-ownership, then backup and restore, enabled:

* ``AccessCheck`` asked for ``MAXIMUM_ALLOWED`` counts no privilege. Microsoft's
  ``SeAccessCheck`` reference says it "does not do any privilege checks unless the caller
  specifically requests them by setting the ACCESS_SYSTEM_SECURITY or WRITE_OWNER bits",
  which covers the relabel privilege too, though no token measured held it. So
  ``launch_windows._change_rights_granted`` answers from the descriptor alone.
* An open asks for its one right by name, so an enabled take-ownership or relabel privilege
  grants it ``WRITE_OWNER`` (``windows_token_privileges.GRANTS_WRITE_OWNER``), and with
  backup or restore enabled ``windows_rights_by_open`` does not answer at all.

An open for ``DELETE`` is also granted when the parent folder grants
``FILE_DELETE_CHILD``, so a test that expects every open denied makes its paths inside a
sealed :func:`descriptor_folder`, which grants no one that right and whose owner can still
rewrite its DACL to remove them at the end.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
from ctypes import wintypes  # type aliases only; imports cleanly on every platform
from pathlib import Path
from typing import Any, Iterator, Mapping, NamedTuple


class Dacl(NamedTuple):
    """A protected DACL in SDDL, and whether ``GetFileSecurityW`` may read the descriptor back.

    ``GetFileSecurityW`` opens the path without backup intent, so an enabled backup
    privilege does not let it read a descriptor whose DACL refuses this token
    ``READ_CONTROL``, while ``GetNamedSecurityInfoW`` then reads it (both measured on
    Windows Server 2025 as SYSTEM with backup and restore enabled).
    """

    sddl: str
    readable: bool


#: The owner may do anything, and no one else anything: every right, and a path its owner
#: and pytest's own cleanup can always remove.
OWNER_FULL_CONTROL = Dacl("D:P(A;;FA;;;OW)", readable=True)
#: Everyone may read the file, and the ``OWNER RIGHTS`` entry gives its owner read-control
#: only, which takes away the ``WRITE_DAC`` an owner otherwise holds. No change right.
READ_ONLY = Dacl("D:P(A;;FR;;;WD)(A;;RC;;;OW)", readable=True)
#: Synchronize only, for everyone and for the owner: no ``READ_CONTROL``, so this token may
#: not read the descriptor without backup intent, as a standard user may not read
#: ``WindowsApps``'.
UNREADABLE = Dacl("D:P(A;;0x100000;;;WD)(A;;0x100000;;;OW)", readable=False)
#: List and traverse for everyone, and the owner may also read and rewrite the DACL. No
#: one may add, remove or rename an entry in the folder.
SEALED = Dacl("D:P(A;;0x1200a9;;;WD)(A;;RCWD;;;OW)", readable=True)

_TOKEN_QUERY = 0x0008
_TOKEN_USER = 1
_SDDL_REVISION_1 = 1
_OWNER_SECURITY_INFORMATION = 0x00000001
_DACL_SECURITY_INFORMATION = 0x00000004
_PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000
_ERROR_ACCESS_DENIED = 5


def _libraries() -> "tuple[Any, Any]":
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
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
    advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
    ]
    advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
    ]
    advapi32.SetFileSecurityW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p]
    advapi32.GetFileSecurityW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    return advapi32, kernel32


def _fail() -> OSError:
    return ctypes.WinError(ctypes.get_last_error())  # type: ignore[attr-defined]


def _user_sid() -> str:
    """This process's user SID as a string."""
    advapi32, kernel32 = _libraries()
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(
        kernel32.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)
    ):
        raise _fail()
    try:
        size = wintypes.DWORD()
        advapi32.GetTokenInformation(token, _TOKEN_USER, None, 0, ctypes.byref(size))
        buffer = ctypes.create_string_buffer(size.value)
        if not advapi32.GetTokenInformation(token, _TOKEN_USER, buffer, size, ctypes.byref(size)):
            raise _fail()
    finally:
        kernel32.CloseHandle(token)
    # TOKEN_USER is a SID_AND_ATTRIBUTES, whose first member is the SID pointer.
    sid = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]
    text = ctypes.c_void_p()
    if not advapi32.ConvertSidToStringSidW(sid, ctypes.byref(text)):
        raise _fail()
    try:
        return ctypes.wstring_at(text.value)
    finally:
        kernel32.LocalFree(text)


def _sddl_of(descriptor: object) -> str:
    """The owner and DACL of a self-relative security descriptor, as SDDL."""
    advapi32, kernel32 = _libraries()
    text = ctypes.c_void_p()
    if not advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW(
        descriptor,
        _SDDL_REVISION_1,
        _OWNER_SECURITY_INFORMATION | _DACL_SECURITY_INFORMATION,
        ctypes.byref(text),
        None,
    ):
        raise _fail()
    try:
        return ctypes.wstring_at(text.value)
    finally:
        kernel32.LocalFree(text)


@contextlib.contextmanager
def _descriptor(sddl: str) -> Iterator[ctypes.c_void_p]:
    advapi32, kernel32 = _libraries()
    descriptor = ctypes.c_void_p()
    if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        sddl, _SDDL_REVISION_1, ctypes.byref(descriptor), None
    ):
        raise _fail()
    try:
        yield descriptor
    finally:
        kernel32.LocalFree(descriptor)


def descriptor_sddl(path: "str | os.PathLike[str]") -> "str | None":
    """*path*'s owner and DACL as SDDL, or ``None`` when this token may not read them."""
    advapi32, _kernel32 = _libraries()
    wanted = _OWNER_SECURITY_INFORMATION | _DACL_SECURITY_INFORMATION
    size = wintypes.DWORD()
    advapi32.GetFileSecurityW(os.fspath(path), wanted, None, 0, ctypes.byref(size))
    if not size.value:
        if ctypes.get_last_error() == _ERROR_ACCESS_DENIED:  # type: ignore[attr-defined]
            return None
        raise _fail()
    buffer = ctypes.create_string_buffer(size.value)
    if not advapi32.GetFileSecurityW(os.fspath(path), wanted, buffer, size, ctypes.byref(size)):
        raise _fail()
    return _sddl_of(buffer)


def _set(path: "str | os.PathLike[str]", information: int, sddl: str) -> None:
    advapi32, _kernel32 = _libraries()
    with _descriptor(sddl) as descriptor:
        if not advapi32.SetFileSecurityW(os.fspath(path), information, descriptor):
            raise _fail()


def _give_owner_full_control(path: "str | os.PathLike[str]") -> None:
    """Replace *path*'s DACL with :data:`OWNER_FULL_CONTROL`.

    Needs ``WRITE_DAC`` only, which the owner of a path holds whatever its inherited DACL
    grants, so it works on a path this process just made and on a sealed folder alike.
    """
    _set(
        path,
        _DACL_SECURITY_INFORMATION | _PROTECTED_DACL_SECURITY_INFORMATION,
        OWNER_FULL_CONTROL.sddl,
    )


def set_descriptor(path: "str | os.PathLike[str]", dacl: Dacl) -> None:
    """Make this token's user the owner of *path*, which this process made, and *dacl* its DACL.

    Setting the owner needs ``WRITE_OWNER``, which the DACL *path* inherits need not grant,
    so its DACL first gives the owner full control: whoever made *path* owns it, by this
    token's user or its default owner group, and may always rewrite its DACL. A readable
    descriptor must then read back as set, and an unreadable one must refuse the read.
    """
    _give_owner_full_control(path)
    full = f"O:{_user_sid()}{dacl.sddl}"
    _set(
        path,
        _OWNER_SECURITY_INFORMATION
        | _DACL_SECURITY_INFORMATION
        | _PROTECTED_DACL_SECURITY_INFORMATION,
        full,
    )
    with _descriptor(full) as descriptor:
        expected = _sddl_of(descriptor) if dacl.readable else None
    assert descriptor_sddl(path) == expected, (os.fspath(path), full)


@contextlib.contextmanager
def descriptor_folder(
    folder: Path,
    *,
    sealed: bool,
    files: "Mapping[str, Dacl] | None" = None,
    folders: "Mapping[str, Dacl] | None" = None,
) -> Iterator[Path]:
    """*folder*, made with a file for each *files* name and an empty folder for each *folders* one.

    *folder* first gets this token's user as its owner and :data:`OWNER_FULL_CONTROL`, then
    each entry gets the same owner and the DACL it maps to, then *folder* gets
    :data:`SEALED` when *sealed*. On leaving, however far that got, *folder*'s DACL gives
    its owner full control again, so the owner may remove every entry whatever the entry's
    own DACL says, and everything made here is removed, which fails the test if any is left.

    A sealed folder is left behind if the process ends inside the block without unwinding
    (pytest-timeout's thread method ends it with ``os._exit``). Pytest cannot remove it,
    because it only clears read-only attributes: its cleanup of old numbered folders skips
    it without an error, and a later run given the same ``--basetemp`` fails to clear that
    folder. Its owner can remove it after granting itself full control of the sealed
    folder. An unsealed folder never stops pytest's cleanup, as its owner may remove its
    entries.
    """
    entries = [(folder / name, dacl, False) for name, dacl in (files or {}).items()]
    entries += [(folder / name, dacl, True) for name, dacl in (folders or {}).items()]
    folder.mkdir()
    made: "list[tuple[Path, bool]]" = []
    try:
        set_descriptor(folder, OWNER_FULL_CONTROL)
        for path, _dacl, is_folder in entries:
            if is_folder:
                path.mkdir()
            else:
                path.write_bytes(b"MZ")
            made.append((path, is_folder))
        for path, dacl, _is_folder in entries:
            set_descriptor(path, dacl)
        if sealed:
            set_descriptor(folder, SEALED)
        yield folder
    finally:
        _give_owner_full_control(folder)
        for path, is_folder in made:
            if is_folder:
                path.rmdir()
            else:
                path.unlink()
        folder.rmdir()
        assert not os.path.lexists(folder), folder
