"""A scripted stand-in for the Win32 libraries the program-file readers load, on any host.

Each reader loads its libraries with ``ctypes.WinDLL`` inside the call and turns every
failure into its own "unknown" answer, which its caller counts as a refusal. Those
failure answers are the readers' contract, and a real Windows host cannot be made to
fail on demand, so a test installs a :class:`ScriptedWin32` instead: every library a
reader loads then answers from one script of Win32 function names.

A reader writes its out-arguments through ``ctypes.byref``, and a scripted function
fills one in with :func:`set_out`. A call nobody scripted raises inside the reader,
which the reader reports as a failure like any other, so it is also recorded in
:attr:`ScriptedWin32.unscripted` for the test to check.

:class:`ScriptedFileSecurity` scripts the whole program-file check on top of it: the owner
read, the rights read and the single-right opens, answered per path, with every handle,
descriptor and converted name it hands out recorded so a test can check each one is
released.
"""

from __future__ import annotations

import ctypes
import struct
from typing import Callable

from kiro_crew import platform_compat

#: What the scripted ``GetCurrentProcess`` answers: the real call's pseudo-handle.
CURRENT_PROCESS = -1


def set_out(reference: object, value: object) -> None:
    """Write *value* into the ctypes object *reference* (a ``ctypes.byref``) points to."""
    reference._obj.value = value  # type: ignore[attr-defined]


def _handle_value(handle: object) -> object:
    return getattr(handle, "value", handle)


class _ScriptedFunction:
    """One Win32 function. ``argtypes`` and ``restype`` are accepted and ignored."""

    def __init__(self, win32: "ScriptedWin32", name: str) -> None:
        self._win32 = win32
        self._name = name

    def __call__(self, *args: object) -> object:
        return self._win32.call(self._name, args)


class _ScriptedLibrary:
    """One loaded library: every attribute is a function answered by the script."""

    def __init__(self, win32: "ScriptedWin32") -> None:
        self._win32 = win32
        self._functions: dict[str, _ScriptedFunction] = {}

    def __getattr__(self, name: str) -> _ScriptedFunction:
        if name.startswith("_"):
            raise AttributeError(name)
        return self._functions.setdefault(name, _ScriptedFunction(self._win32, name))


class ScriptedWin32:
    """Every library a reader loads, answering from *script*.

    *script* maps a Win32 function name to a callable that takes the call's arguments.
    ``GetCurrentProcess``, ``CloseHandle`` and ``LocalFree`` are scripted already and
    record what was released in :attr:`closed` and :attr:`freed`. :attr:`last_error`
    is what ``ctypes.get_last_error`` answers, and :attr:`calls` names every call made.
    """

    def __init__(self, **script: Callable[..., object]) -> None:
        self.calls: list[str] = []
        self.unscripted: list[str] = []
        self.closed: list[object] = []
        self.freed: list[object] = []
        self.loaded: list[str] = []
        self.last_error = 0
        self.script: dict[str, Callable[..., object]] = {
            "GetCurrentProcess": lambda: CURRENT_PROCESS,
            "CloseHandle": self._close,
            "LocalFree": self._free,
            **script,
        }

    def _close(self, handle: object) -> int:
        self.closed.append(_handle_value(handle))
        return 1

    def _free(self, memory: object) -> None:
        self.freed.append(_handle_value(memory))

    def load(self, name: str, **_options: object) -> _ScriptedLibrary:
        self.loaded.append(name)
        return _ScriptedLibrary(self)

    def call(self, name: str, args: "tuple[object, ...]") -> object:
        self.calls.append(name)
        handler = self.script.get(name)
        if handler is None:
            self.unscripted.append(name)
            raise AssertionError(f"{name} is not scripted")
        return handler(*args)

    def install(self, monkeypatch) -> "ScriptedWin32":
        """Make this the Windows a reader sees, until *monkeypatch* is undone."""
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(ctypes, "WinDLL", self.load, raising=False)
        monkeypatch.setattr(ctypes, "get_last_error", lambda: self.last_error, raising=False)
        return self


#: ``NTSTATUS`` values from ``ntstatus.h`` that the scripted opens answer.
STATUS_SUCCESS = 0x00000000
STATUS_ACCESS_DENIED = 0xC0000022
#: ``TokenUser`` and ``TokenPrivileges`` in the ``TOKEN_INFORMATION_CLASS`` enum.
TOKEN_USER_CLASS = 1
TOKEN_PRIVILEGES_CLASS = 3
#: ``SeChangeNotifyPrivilege``'s fixed LUID and ``SE_PRIVILEGE_ENABLED``.
SE_CHANGE_NOTIFY = 23
SE_PRIVILEGE_ENABLED = 0x2
#: Read and list, read attributes and extended attributes, traverse, read the security
#: descriptor, synchronize: what a standard user holds on an install folder.
READ_EXECUTE = 0x001200A9


def token_privileges(*entries: "tuple[int, int]") -> bytes:
    """A ``TOKEN_PRIVILEGES`` buffer holding ``(luid, attributes)`` *entries*."""
    raw = struct.pack("<I", len(entries))
    for luid, attributes in entries:
        raw += struct.pack("<IiI", luid, 0, attributes)
    return raw


#: What a standard user's token holds: traverse checking enabled, nothing else.
STANDARD_PRIVILEGES = token_privileges((SE_CHANGE_NOTIFY, SE_PRIVILEGE_ENABLED))


class ScriptedFileSecurity:
    """The owner reads, rights reads and single-right opens of the program-file check.

    Answered per path on any host. A path's descriptor reads succeed, with an owner that
    is not this account and an ``AccessCheck`` that grants :attr:`grants` (default
    :data:`READ_EXECUTE`), unless :attr:`descriptor_errors` names the Win32 error both of
    its reads fail with, or :attr:`read_errors` names the error one read fails with, keyed
    by ``("owner", path)`` or ``("rights", path)``. An open of a path with one right answers
    ``opens[path][right]``, and a right it does not name is denied. The token holds
    :attr:`privileges`.

    Every handle, descriptor and converted name it hands out is recorded, so
    :meth:`assert_released` can check that each one was closed or freed. :attr:`reads`
    records every descriptor read as ``(kind, path)`` and :attr:`asked` every open as
    ``(path, right)``, in order.
    """

    def __init__(self, privileges: bytes = STANDARD_PRIVILEGES) -> None:
        self.privileges = privileges
        self.grants: dict[str, int] = {}
        self.descriptor_errors: dict[str, int] = {}
        self.read_errors: dict[tuple[str, str], int] = {}
        self.opens: dict[str, dict[int, int]] = {}
        self.reads: list[tuple[str, str]] = []
        self.asked: list[tuple[str, int]] = []
        self.options: set[tuple[int, int]] = set()
        self.handles: list[int] = []
        self.descriptors: list[int] = []
        self.names: list[int] = []
        self.names_freed: list[int] = []
        self._descriptor_paths: dict[int, str] = {}
        self._name_paths: dict[int, str] = {}
        self._next = 0x1000
        self.win32 = ScriptedWin32(
            GetNamedSecurityInfoW=self._security_info,
            OpenProcessToken=self._open_token,
            GetTokenInformation=self._token_information,
            EqualSid=lambda _owner, _mine: 0,
            DuplicateToken=self._duplicate,
            AccessCheck=self._access_check,
            RtlDosPathNameToNtPathName_U_WithStatus=self._nt_name,
            RtlFreeUnicodeString=self._free_name,
            NtOpenFile=self._open_file,
        )

    def _new(self, into: "list[int]") -> int:
        self._next += 1
        into.append(self._next)
        return self._next

    def _security_info(self, path, _kind, _info, owner, _group, _dacl, _sacl, descriptor) -> int:
        kind = "owner" if owner is not None else "rights"
        self.reads.append((kind, path))
        error = self.read_errors.get((kind, path), self.descriptor_errors.get(path, 0))
        if error:
            return error
        value = self._new(self.descriptors)
        self._descriptor_paths[value] = path
        if owner is not None:
            set_out(owner, 0x51)
        set_out(descriptor, value)
        return 0

    def _open_token(self, _process: object, _access: object, token: object) -> int:
        set_out(token, self._new(self.handles))
        return 1

    def _token_information(self, _token, kind, buffer, size, needed) -> int:
        data = self.privileges if kind == TOKEN_PRIVILEGES_CLASS else bytes(16)
        set_out(needed, len(data))
        if buffer is None or size < len(data):
            return 0
        ctypes.memmove(buffer, data, len(data))
        return 1

    def _duplicate(self, _token: object, _level: object, impersonation: object) -> int:
        set_out(impersonation, self._new(self.handles))
        return 1

    def _access_check(self, descriptor, *args: object) -> int:
        path = self._descriptor_paths[int(_handle_value(descriptor))]  # type: ignore[arg-type]
        set_out(args[5], self.grants.get(path, READ_EXECUTE))
        set_out(args[6], 1)
        return 1

    def _nt_name(self, path: str, name, _part: object, _relative: object) -> int:
        buffer = self._new(self.names)
        self._name_paths[buffer] = path
        name._obj.Buffer = buffer
        name._obj.Length = name._obj.MaximumLength = 2 * len(path)
        return STATUS_SUCCESS

    def _free_name(self, name) -> None:
        self.names_freed.append(name._obj.Buffer)

    def _open_file(self, handle, access, attributes, _io, share, options) -> int:
        path = self._name_paths[attributes._obj.ObjectName.contents.Buffer]
        self.asked.append((path, int(access)))
        self.options.add((int(share), int(options)))
        status = self.opens.get(path, {}).get(int(access), STATUS_ACCESS_DENIED)
        if status == STATUS_SUCCESS:
            set_out(handle, self._new(self.handles))
        return status

    def install(self, monkeypatch) -> "ScriptedFileSecurity":
        """Make this the Windows the program-file check sees, until *monkeypatch* is undone."""
        self.win32.install(monkeypatch)
        return self

    def asked_of(self, path: str) -> "list[int]":
        """Every right *path* was opened with, in order."""
        return [right for opened, right in self.asked if opened == path]

    def assert_released(self) -> None:
        """Every handle closed, every descriptor and converted name freed, nothing unscripted."""
        assert self.win32.unscripted == []
        assert sorted(self.win32.closed) == sorted(self.handles)
        assert sorted(self.win32.freed) == sorted(self.descriptors)
        assert sorted(self.names_freed) == sorted(self.names)
