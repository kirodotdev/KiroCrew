"""Windows security-descriptor reads for the provider-CLI trust policy.

``github_runner``'s trust question is "could anything other than the gateway
user or the system have replaced this binary". On POSIX that is answered from
``st_uid`` plus the group/other write bits. On Windows those fields carry no
information -- ``os.stat`` reports ``st_uid == 0`` and ``st_mode == 0o777`` for
every path -- so the ownership half of the POSIX predicate always passes and
the permission half always refuses, independent of the file examined. This
module supplies the real answer from the object's security descriptor instead.

It deliberately holds NO policy: it reads an owner SID and the set of
principals that hold a right capable of REPLACING the object, and hands both to
``github_runner`` to judge. Keeping the read separate from the decision is what
makes the policy testable against synthetic ACLs.

Only ``ctypes`` is used. ``pywin32`` would be a new platform-conditional
dependency for five calls that the standard library can already make.

Substitution rights, and why the POSIX predicate cannot be ported bit-for-bit
=============================================================================

Two access-mask bits mean different things depending on the object type::

    bit 0x2   FILE = FILE_WRITE_DATA      DIRECTORY = FILE_ADD_FILE
    bit 0x4   FILE = FILE_APPEND_DATA     DIRECTORY = FILE_ADD_SUBDIRECTORY

POSIX collapses every directory mutation into one ``w`` bit, so "the parent
directory is writable" really does imply "the entry can be swapped" -- unlink
and rename come with it. Windows decomposes them, and neither ``FILE_ADD_FILE``
nor ``FILE_ADD_SUBDIRECTORY`` lets the holder touch an *existing* entry.
Replacing one needs ``FILE_DELETE_CHILD`` on the parent, or ``DELETE`` /
``WRITE_DAC`` / ``WRITE_OWNER`` on the entry itself.

The distinction is load-bearing rather than pedantic: the default ACL on ``C:\\``
grants ``NT AUTHORITY\\Authenticated Users`` the ``ADD_SUBDIRECTORY`` right, so a
predicate that reads that bit as a write grant refuses every stock Windows
install once the walk reaches the drive root.
"""

from __future__ import annotations

import ctypes as C
import ntpath
import os
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

# ``from ctypes import wintypes`` RAISES on Linux, so importing it unguarded
# would make this module unimportable off Windows -- and with it every test of
# the policy that consumes it, which is exactly the suite that must run on the
# Ubuntu CI runner. The fallbacks below are layout-identical to the wintypes
# aliases, so the structure definitions are byte-compatible either way; nothing
# in this module actually CALLS into the API off Windows (see ``_load``).
try:  # pragma: no cover - branch depends on the host platform
    from ctypes import wintypes as W
except (ImportError, ValueError):  # pragma: no cover - non-Windows hosts

    class W:  # type: ignore[no-redef]
        """Layout-compatible stand-ins for the wintypes aliases used below."""

        BYTE = C.c_byte
        WORD = C.c_ushort
        DWORD = C.c_ulong
        BOOL = C.c_long
        HANDLE = C.c_void_p
        LPWSTR = C.c_wchar_p
        LPCWSTR = C.c_wchar_p
        LPDWORD = C.POINTER(C.c_ulong)


# ``ctypes.WinDLL`` and ``ctypes.get_last_error`` are Windows-only in typeshed,
# and CI type-checks this file on Linux, where mypy analyses the non-Windows
# branch and cannot see either symbol. The two shims below keep ONE readable
# implementation rather than scattering per-line ignores through every API call.
# Neither weakens anything: the loaded libraries are opaque handles this module
# never introspects, and `_load` still refuses off Windows before any of it runs.
_DLL = Any


def _last_error() -> int:
    """``GetLastError`` for the current thread, fetched opaquely for the checker.

    Falls back to 0 where the symbol does not exist -- ``ctypes.get_last_error``
    is Windows-only. The value only ever decorates an error message, and off
    Windows there is no thread-local Win32 error to report; degrading keeps the
    module's failure paths reachable by a test that injects fake DLL handles,
    which is how they are covered on the Linux runner.
    """
    getter = getattr(C, "get_last_error", None)
    return int(getter()) if getter is not None else 0


__all__ = [
    "AclUnavailable",
    "AclWriteFailed",
    "ComponentSecurity",
    "WELL_KNOWN_TRUSTED_SIDS",
    "Writer",
    "apply_carried_dacl",
    "apply_owner_only",
    "dacl_grants_only",
    "owner_only_dacl_matches",
    "owner_only_dacl_matches_parsed",
    "describe",
    "DirectoryState",
    "lock_directory_owner_only",
    "owner_is_trusted_allocator",
    "read_carried_dacl",
    "read_owner_and_dacl",
    "volume_is_local",
    "volume_is_remote",
]


class AclUnavailable(RuntimeError):
    """The security descriptor could not be read.

    Callers treat this as a refusal, never as "no problem found": a trust check
    that cannot see the ACL has not cleared the binary.
    """


# Principals whose write access does not make a binary untrustworthy, because
# holding them already means owning the host. The direct analog of POSIX
# ``(0, uid)``: LocalSystem and Administrators stand in for root, and
# TrustedInstaller owns everything Windows Update places under Program Files.
#
# That premise -- "holding this SID means owning THIS host" -- is what makes the
# set safe, and it holds only for a path on a LOCAL volume. These are
# machine-local alias SIDs: the same literal string denotes a different
# principal on every machine, so the descriptor of a file on a remote share
# names the FILE SERVER's SYSTEM and Administrators, not this host's. Callers
# must therefore establish that a component is local before consulting this set
# -- see :func:`drive_type`.
WELL_KNOWN_TRUSTED_SIDS = frozenset(
    {
        "S-1-5-18",  # NT AUTHORITY\SYSTEM
        "S-1-5-32-544",  # BUILTIN\Administrators
        # NT SERVICE\TrustedInstaller
        "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464",
    }
)

# GetDriveTypeW return values. Implementation detail of the volume read below --
# the policy sees only the resulting ``volume_is_local`` bool. Local kinds are
# allowlisted rather than remote ones denylisted, so an unexpected or future
# value is treated as not-local instead of passing.
_DRIVE_REMOTE = 4
_LOCAL_DRIVE_TYPES = frozenset({2, 3, 5, 6})  # removable, fixed, cdrom, ramdisk

SE_FILE_OBJECT = 1
OWNER_SECURITY_INFORMATION = 0x00000001
DACL_SECURITY_INFORMATION = 0x00000004

ACCESS_ALLOWED_ACE_TYPE = 0
ACCESS_DENIED_ACE_TYPE = 1
INHERIT_ONLY_ACE = 0x08

# Rights that let a holder replace a FILE's contents.
_SUBSTITUTION_BITS_FILE: dict[int, str] = {
    0x00000002: "WRITE_DATA",
    0x00000004: "APPEND_DATA",
    0x00010000: "DELETE",
    0x00040000: "WRITE_DAC",
    0x00080000: "WRITE_OWNER",
    0x10000000: "GENERIC_ALL",
    0x40000000: "GENERIC_WRITE",
}
# Rights that let a holder replace an entry inside a DIRECTORY. ADD_FILE (0x2)
# and ADD_SUBDIRECTORY (0x4) are deliberately absent -- they create new entries
# and cannot overwrite an existing one. See the module docstring.
_SUBSTITUTION_BITS_DIR: dict[int, str] = {
    0x00000040: "FILE_DELETE_CHILD",
    0x00010000: "DELETE",
    0x00040000: "WRITE_DAC",
    0x00080000: "WRITE_OWNER",
    0x10000000: "GENERIC_ALL",
}


@dataclass(frozen=True)
class Writer:
    """A principal holding a substitution-capable right on one component."""

    sid: str
    name: str
    rights: tuple[str, ...]

    def describe(self) -> str:
        return f"{self.name} ({self.sid}) [{','.join(self.rights)}]"


@dataclass(frozen=True)
class ComponentSecurity:
    """What the trust policy needs to know about one path component."""

    owner_sid: str
    owner_name: str
    #: True when the object has a NULL DACL, which grants EVERYONE full
    #: control. Distinct from an empty DACL (which grants nobody anything), and
    #: the reason "no writers found" must never be read as "clean" on its own.
    null_dacl: bool
    writers: tuple[Writer, ...]
    #: ACE types this module does not know how to parse. Non-empty means the
    #: descriptor was only partially understood, so the caller must refuse
    #: rather than trust an incomplete ``writers`` tuple.
    unparsable_ace_types: tuple[int, ...]
    #: True when the component sits on a volume attached to THIS machine.
    #:
    #: Load-bearing for :data:`WELL_KNOWN_TRUSTED_SIDS`, whose members are
    #: machine-local ALIAS SIDs -- ``S-1-5-18`` and ``S-1-5-32-544`` are the same
    #: literal string on every machine and denote a different principal on each.
    #: So the descriptor of a file on a remote share names the FILE SERVER's
    #: SYSTEM and Administrators, and trusting them would mean "whoever
    #: administers that server may replace the binary this gateway runs".
    #:
    #: It travels here, on the descriptor, rather than being a second call the
    #: policy makes: that keeps the platform-bound reading in ONE place and
    #: leaves the policy a pure function of this dataclass, which is what makes
    #: it testable on a non-Windows CI runner.
    volume_is_local: bool


#: ``BUILTIN\Administrators``. A directory an elevated Windows session creates is owned by
#: this group rather than the creator's own SID.
_BUILTIN_ADMINISTRATORS_SID = "S-1-5-32-544"


def owner_is_trusted_allocator(owner_sid: str, volume_is_local: bool, current_sid: str) -> bool:
    """Whether *owner_sid* is safe for THIS host to adopt as a managed directory's owner.

    The ONE owner-trust rule shared by the workflow allocator
    (:func:`kiro_crew.workflow_memory._allocator_owner`) and the relocated scratch-root
    adoption (:func:`kiro_crew.config.paths.scratch_root_owner_refusal`), so the two cannot
    drift: the current user's own SID, OR ``BUILTIN\\Administrators`` (``S-1-5-32-544``) WHEN
    the volume is LOCAL. An elevated session's new directory is owned by Administrators
    rather than the user's own SID, so a strict ``owner == me`` compare would refuse a root
    this host just created; ``volume_is_local`` keeps that trust honest, because the identical
    Administrators SID on a UNC/mapped share belongs to the file server, a different machine.
    Fail-closed: a falsy *current_sid* trusts nothing.
    """
    if not current_sid:
        return False
    return owner_sid == current_sid or (
        owner_sid == _BUILTIN_ADMINISTRATORS_SID and volume_is_local
    )


class _ACL(C.Structure):
    _fields_ = [
        ("AclRevision", W.BYTE),
        ("Sbz1", W.BYTE),
        ("AclSize", W.WORD),
        ("AceCount", W.WORD),
        ("Sbz2", W.WORD),
    ]


class _ACE_HEADER(C.Structure):
    _fields_ = [("AceType", W.BYTE), ("AceFlags", W.BYTE), ("AceSize", W.WORD)]


class _ACCESS_ACE(C.Structure):
    """Layout shared by ACCESS_ALLOWED_ACE and ACCESS_DENIED_ACE.

    ``SidStart`` is the first DWORD of a variable-length SID, so its struct
    offset is where the SID begins.
    """

    _fields_ = [("Header", _ACE_HEADER), ("Mask", W.DWORD), ("SidStart", W.DWORD)]


def _install_prototypes(advapi32: _DLL, kernel32: _DLL) -> None:  # pragma: no cover
    """Declare the argument and return types for every call this module makes.

    Excluded from coverage as a whole: it only ever runs against real `WinDLL`
    handles, and off Windows there are none to configure. What it declares IS
    covered -- the tests inject plain Python handles and drive the same parsing
    code, so a mistake in how a result is consumed still fails there. A mistake
    in a prototype itself is only observable against the real API, which is what
    the Windows-only real-descriptor suite is for.
    """
    advapi32.GetNamedSecurityInfoW.argtypes = [
        W.LPCWSTR,
        W.DWORD,
        W.DWORD,
        C.POINTER(C.c_void_p),
        C.POINTER(C.c_void_p),
        C.POINTER(C.POINTER(_ACL)),
        C.POINTER(C.POINTER(_ACL)),
        C.POINTER(C.c_void_p),
    ]
    advapi32.GetNamedSecurityInfoW.restype = W.DWORD
    advapi32.GetAce.argtypes = [C.POINTER(_ACL), W.DWORD, C.POINTER(C.c_void_p)]
    advapi32.GetAce.restype = W.BOOL
    # Read side of the PROTECTED bit. The SECURITY_INFORMATION flag that SETS it
    # (_PROTECTED_DACL_SECURITY_INFORMATION) is not readable back; the state lives
    # in the descriptor's control word, which only this call exposes. Needed so
    # owner_only_dacl_matches can tell a protected DACL from an identical-looking
    # inherited one.
    advapi32.GetSecurityDescriptorControl.argtypes = [
        C.c_void_p,
        C.POINTER(W.WORD),
        C.POINTER(W.DWORD),
    ]
    advapi32.GetSecurityDescriptorControl.restype = W.BOOL
    advapi32.ConvertSidToStringSidW.argtypes = [C.c_void_p, C.POINTER(W.LPWSTR)]
    advapi32.ConvertSidToStringSidW.restype = W.BOOL
    advapi32.LookupAccountSidW.argtypes = [
        W.LPCWSTR,
        C.c_void_p,
        W.LPWSTR,
        W.LPDWORD,
        W.LPWSTR,
        W.LPDWORD,
        W.LPDWORD,
    ]
    advapi32.LookupAccountSidW.restype = W.BOOL

    kernel32.LocalFree.argtypes = [C.c_void_p]
    kernel32.LocalFree.restype = C.c_void_p
    kernel32.GetDriveTypeW.argtypes = [C.c_wchar_p]
    kernel32.GetDriveTypeW.restype = C.c_uint

    # ── Write side (see apply_owner_only) ────────────────────────────────────
    advapi32.ConvertStringSidToSidW.argtypes = [W.LPCWSTR, C.POINTER(C.c_void_p)]
    advapi32.ConvertStringSidToSidW.restype = W.BOOL
    advapi32.GetLengthSid.argtypes = [C.c_void_p]
    advapi32.GetLengthSid.restype = W.DWORD
    advapi32.InitializeAcl.argtypes = [C.POINTER(_ACL), W.DWORD, W.DWORD]
    advapi32.InitializeAcl.restype = W.BOOL
    advapi32.AddAccessAllowedAceEx.argtypes = [
        C.POINTER(_ACL),
        W.DWORD,
        W.DWORD,
        W.DWORD,
        C.c_void_p,
    ]
    advapi32.AddAccessAllowedAceEx.restype = W.BOOL
    # LPWSTR, not LPCWSTR: SetNamedSecurityInfoW takes a mutable name in the SDK.
    advapi32.SetNamedSecurityInfoW.argtypes = [
        W.LPWSTR,
        W.DWORD,
        W.DWORD,
        C.c_void_p,
        C.c_void_p,
        C.POINTER(_ACL),
        C.POINTER(_ACL),
    ]
    # Returns a Win32 error code directly, NOT a BOOL -- 0 is the only success.
    advapi32.SetNamedSecurityInfoW.restype = W.DWORD
    # The DACL carry (read_carried_dacl / apply_carried_dacl).
    advapi32.GetSecurityDescriptorLength.argtypes = [C.c_void_p]
    advapi32.GetSecurityDescriptorLength.restype = W.DWORD
    advapi32.SetFileSecurityW.argtypes = [W.LPCWSTR, W.DWORD, C.c_void_p]
    advapi32.SetFileSecurityW.restype = W.BOOL
    advapi32.SetSecurityDescriptorControl.argtypes = [C.c_void_p, W.WORD, W.WORD]
    advapi32.SetSecurityDescriptorControl.restype = W.BOOL
    # The by-handle lock (lock_directory_owner_only).
    advapi32.GetSecurityInfo.argtypes = [
        W.HANDLE,
        W.DWORD,
        W.DWORD,
        C.POINTER(C.c_void_p),
        C.POINTER(C.c_void_p),
        C.POINTER(C.POINTER(_ACL)),
        C.POINTER(C.POINTER(_ACL)),
        C.POINTER(C.c_void_p),
    ]
    advapi32.GetSecurityInfo.restype = W.DWORD
    advapi32.SetSecurityInfo.argtypes = [
        W.HANDLE,
        W.DWORD,
        W.DWORD,
        C.c_void_p,
        C.c_void_p,
        C.POINTER(_ACL),
        C.POINTER(_ACL),
    ]
    advapi32.SetSecurityInfo.restype = W.DWORD


def _load() -> tuple[_DLL, _DLL]:
    """Acquire the two DLL handles this module reads descriptors through.

    This is the module's SINGLE platform seam, which is what makes everything it
    configures testable off Windows: a test substitutes plain Python objects for
    the two handles and the real parsing runs anywhere. The acquisition itself
    cannot -- `WinDLL` does not exist on Linux -- so it is excluded from coverage
    rather than pretended to be reachable, while the refusal below stays counted
    and has its own test.
    """
    if sys.platform != "win32":
        raise AclUnavailable("Windows security descriptors are not available on this platform")
    try:  # pragma: no cover - WinDLL is unavailable off Windows
        advapi32 = getattr(C, "WinDLL")("advapi32", use_last_error=True)
        kernel32 = getattr(C, "WinDLL")("kernel32", use_last_error=True)
    except OSError as exc:  # pragma: no cover - a Windows without advapi32
        raise AclUnavailable(f"cannot load the Windows security API: {exc}") from exc
    _install_prototypes(advapi32, kernel32)
    return advapi32, kernel32


def _sid_to_string(advapi32: _DLL, kernel32: _DLL, psid: C.c_void_p) -> str:
    out = W.LPWSTR()
    if not advapi32.ConvertSidToStringSidW(psid, C.byref(out)):
        raise AclUnavailable(f"ConvertSidToStringSid failed (error {_last_error()})")
    try:
        return out.value or ""
    finally:
        kernel32.LocalFree(out)


def _sid_to_name(advapi32: _DLL, psid: C.c_void_p) -> str:
    """Best-effort display name. Never load-bearing: the policy compares SIDs,
    and an unresolvable SID (a deleted account, a domain that cannot be
    reached) must not turn into a hard failure of the trust check."""
    name = C.create_unicode_buffer(256)
    domain = C.create_unicode_buffer(256)
    name_len = W.DWORD(256)
    domain_len = W.DWORD(256)
    use = W.DWORD()
    ok = advapi32.LookupAccountSidW(
        None, psid, name, C.byref(name_len), domain, C.byref(domain_len), C.byref(use)
    )
    if not ok:
        return "<unresolved>"
    if domain.value:
        return f"{domain.value}\\{name.value}"
    return name.value or "<unnamed>"


def _substitution_rights(mask: int, *, is_dir: bool) -> tuple[str, ...]:
    table = _SUBSTITUTION_BITS_DIR if is_dir else _SUBSTITUTION_BITS_FILE
    return tuple(label for bit, label in table.items() if mask & bit)


def _volume_is_local(kernel32: _DLL, path: Path) -> bool:
    """Whether *path* sits on a volume attached to this machine.

    Two remote shapes have to be caught, and they look nothing alike -- which is
    why this asks the OS instead of inspecting the string:

    * a **UNC** path (``\\\\server\\share\\gh.exe``, or its ``\\\\?\\UNC\\...``
      extended form), which has no drive letter at all; and
    * a **mapped network drive** (``Z:\\gh.exe``), the more common enterprise
      shape, which ``os.path.splitdrive`` reports as plain ``Z:`` and which no
      amount of string matching separates from a local disk.

    ``GetDriveTypeW`` answers both: it reports a UNC root and a mapped drive
    alike as remote. A volume it cannot classify is reported as NOT local, since
    an unclassifiable volume has cleared nothing.
    """
    # GetDriveTypeW wants a ROOT. splitdrive gives "C:" for a letter path and the
    # whole "\\\\server\\share" for a UNC one, so appending a separator produces
    # the root in both cases.
    drive = os.path.splitdrive(os.path.abspath(str(path)))[0]
    if not drive:
        # No drive component: on Windows `abspath` always supplies one, so this
        # is the off-Windows shape, where there is no volume to classify and
        # "not local" is the fail-closed answer.
        return False
    # Windows path semantics from here on: `posixpath.splitdrive` never returns a
    # drive, so these two lines are unreachable off Windows and are covered by
    # the real-ACL suite there rather than by the injected-handle tests.
    root = drive if drive.endswith(os.sep) else drive + os.sep  # pragma: no cover
    return int(kernel32.GetDriveTypeW(root)) in _LOCAL_DRIVE_TYPES  # pragma: no cover


def volume_is_local(path: str | os.PathLike) -> bool:
    """Whether *path* sits on a volume attached to this machine.

    The public form of :func:`_volume_is_local`, for a caller that must decide
    whether a DACL write is affordable BEFORE it starts one. It classifies the
    volume from its ROOT via ``GetDriveTypeW`` and touches no file, so it is safe
    to ask about a path that does not exist yet and costs nothing on the volume
    itself -- which is what lets an on-loop caller ask first and skip the
    unbounded SMB round-trip rather than discover it part way through.

    Returns ``False`` off Windows, where there is no volume to classify. Callers
    reach this from inside an already-Windows branch (``config/loader_document.py``'s
    ``write_config_atomically``), so there is no POSIX-answering wrapper: on POSIX
    ``chmod`` is a local metadata update and there is nothing to rule out.
    """
    _advapi32, kernel32 = _load()
    return _volume_is_local(kernel32, Path(os.fspath(path)))


def _volume_root(path: str) -> str | None:
    """The volume ROOT ``GetDriveTypeW`` wants, or None when *path* names none.

    ``ntpath`` rather than ``os.path``: what the root of ``Z:\\x`` or of
    ``\\\\server\\share\\x`` is, is a question about WINDOWS path grammar, and
    ``posixpath.splitdrive`` answers it with an empty drive for both shapes, so
    the flavour is named here instead of inherited from the host. ``splitdrive``
    gives ``C:`` for a letter path and the whole ``\\\\server\\share`` for a UNC
    one, so appending a separator produces the root in either case.
    """
    drive = ntpath.splitdrive(ntpath.abspath(path))[0]
    if not drive:
        return None
    return drive if drive.endswith("\\") else drive + "\\"


def _volume_remote_verdict(kernel32: _DLL, path: Path) -> bool | None:
    """True when *path*'s volume is a network one, False local, None unclassifiable."""
    root = _volume_root(str(path))
    if root is None:
        return None
    # A share root names its server in the string, so it is remote by spelling. Asking
    # GetDriveTypeW can leave it unclassified, or wait on a server that stopped answering.
    # The device namespaces (\\?\, \\.\) are shares only in their UNC form.
    upper = root.upper()
    if upper.startswith(("\\\\?\\UNC\\", "\\\\.\\UNC\\")) or (
        upper.startswith("\\\\") and not upper.startswith(("\\\\?\\", "\\\\.\\"))
    ):
        return True
    kind = int(kernel32.GetDriveTypeW(root))
    if kind == _DRIVE_REMOTE:
        return True
    if kind in _LOCAL_DRIVE_TYPES:
        return False
    # DRIVE_UNKNOWN, DRIVE_NO_ROOT_DIR and any value this build does not know:
    # the volume was not classified, which is not the same fact as "local".
    return None


def volume_is_remote(path: str | os.PathLike) -> bool | None:
    """Whether *path* sits on a NETWORK volume: True, False local, None unknown.

    The TRI-STATE sibling of :func:`volume_is_local`, which collapses "not
    local" and "could not be classified" onto ``False`` because a trust check
    that cleared nothing must refuse. A caller choosing a SQLite journal mode
    has a third correct answer for a volume it could not classify -- keep the
    default -- and cannot get it from a bool.

    Root-only like its sibling: it asks ``GetDriveTypeW`` about the volume root
    and touches no file, so it is safe for a path that does not exist yet and a
    disconnected mapped drive costs no SMB round trip. A UNC root and a mapped
    network drive both report remote. Raises :class:`AclUnavailable` off
    Windows, where there is no volume to classify.
    """
    _advapi32, kernel32 = _load()
    return _volume_remote_verdict(kernel32, Path(os.fspath(path)))


def describe(path: Path) -> ComponentSecurity:
    """Read one path component's owner and its substitution-capable writers.

    *path* is examined as it is: a directory is judged with the directory right
    semantics and a file with the file ones, because the same mask bits mean
    different things for each.
    """
    advapi32, kernel32 = _load()
    try:
        is_dir = path.is_dir()
    except OSError as exc:
        # `is_dir` stats the path, which reaches the file system. On a network
        # volume that round-trip can fail transiently -- a disconnected mapped
        # drive or an unreachable UNC share answers with WinError 64. Fold it
        # into the same refusal the rest of this function raises: a trust check
        # that cannot even stat the component has cleared nothing, so refusing
        # is the fail-safe answer, and the caller turns `AclUnavailable` into a
        # plain refusal.
        raise AclUnavailable(f"cannot stat the path (error {exc})") from exc
    volume_is_local = _volume_is_local(kernel32, path)

    owner = C.c_void_p()
    dacl = C.POINTER(_ACL)()
    descriptor = C.c_void_p()
    rc = advapi32.GetNamedSecurityInfoW(
        str(path),
        SE_FILE_OBJECT,
        OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION,
        C.byref(owner),
        None,
        C.byref(dacl),
        None,
        C.byref(descriptor),
    )
    if rc != 0:
        raise AclUnavailable(f"cannot read the security descriptor (error {rc})")
    try:
        owner_sid = _sid_to_string(advapi32, kernel32, owner)
        owner_name = _sid_to_name(advapi32, owner)
        if not dacl:
            # NULL DACL: everyone has full control. Report it explicitly so the
            # caller cannot mistake the empty writers tuple for a clean result.
            return ComponentSecurity(
                owner_sid=owner_sid,
                owner_name=owner_name,
                null_dacl=True,
                writers=(),
                unparsable_ace_types=(),
                volume_is_local=volume_is_local,
            )

        writers: list[Writer] = []
        unparsable: list[int] = []
        for index in range(dacl.contents.AceCount):
            ace_pointer = C.c_void_p()
            if not advapi32.GetAce(dacl, index, C.byref(ace_pointer)):
                raise AclUnavailable(f"GetAce({index}) failed (error {_last_error()})")
            ace = C.cast(ace_pointer, C.POINTER(_ACCESS_ACE)).contents
            ace_type = int(ace.Header.AceType)
            if ace_type == ACCESS_DENIED_ACE_TYPE:
                # A deny ACE can only narrow access. Ignoring it is the
                # conservative direction: we may name a writer that is in fact
                # denied, which refuses a binary that would have been fine, and
                # never the reverse.
                continue
            if ace_type != ACCESS_ALLOWED_ACE_TYPE:
                # Object and callback ACEs carry extra fields ahead of the SID,
                # so this layout would read the wrong bytes. Fail closed by
                # reporting it rather than silently skipping a possible grant.
                unparsable.append(ace_type)
                continue
            if ace.Header.AceFlags & INHERIT_ONLY_ACE:
                # Applies to children of this object, not to the object itself.
                continue
            rights = _substitution_rights(ace.Mask, is_dir=is_dir)
            if not rights:
                continue
            # GetAce succeeded, so the pointer is set; refuse rather than skip
            # if it somehow is not, so a missed grant can never read as clean.
            base = ace_pointer.value
            if base is None:  # pragma: no cover - GetAce contract
                raise AclUnavailable(f"GetAce({index}) returned a null ACE pointer")
            sid_pointer = C.c_void_p(base + _ACCESS_ACE.SidStart.offset)
            writers.append(
                Writer(
                    sid=_sid_to_string(advapi32, kernel32, sid_pointer),
                    name=_sid_to_name(advapi32, sid_pointer),
                    rights=rights,
                )
            )
        return ComponentSecurity(
            owner_sid=owner_sid,
            owner_name=owner_name,
            null_dacl=False,
            writers=tuple(writers),
            unparsable_ace_types=tuple(sorted(set(unparsable))),
            volume_is_local=volume_is_local,
        )
    finally:
        kernel32.LocalFree(descriptor)


# ---------------------------------------------------------------------------
# Write side: applying an owner-only DACL
# ---------------------------------------------------------------------------

# ``icacls``' ``:F``. FILE_ALL_ACCESS rather than GENERIC_ALL: the generic rights
# are mapped by the object manager when a handle is opened, so a descriptor
# written with GENERIC_ALL reads back as the mapped specific bits and would not
# compare equal to what this module's own read side reports.
_FILE_ALL_ACCESS = 0x001F01FF

_ACL_REVISION = 2

# AceFlags for a DIRECTORY grant, so entries created inside inherit it. Both are
# meaningless on a file, which is why the file shape passes 0 -- the same split
# that ``restrict_to_owner`` and ``restrict_dir_to_owner`` encode.
_OBJECT_INHERIT_ACE = 0x01
_CONTAINER_INHERIT_ACE = 0x02

_SE_FILE_OBJECT = 1
_DACL_SECURITY_INFORMATION = 0x00000004
# The in-process equivalent of ``icacls /inheritance:r``: it sets SE_DACL_PROTECTED,
# so the object stops inheriting ACEs from its parent. Without it the DACL below
# would be MERGED with whatever the parent grants, which leaves exactly the
# exposure the lockdown exists to close.
_PROTECTED_DACL_SECURITY_INFORMATION = 0x80000000
# The same state as seen from the READ side: the control-word bit that
# _PROTECTED_DACL_SECURITY_INFORMATION sets. Distinct value, same meaning, and the
# only way to observe that inheritance is already stripped.
_SE_DACL_PROTECTED = 0x1000


class AclWriteFailed(RuntimeError):
    """An owner-only DACL could not be applied.

    Distinct from :class:`AclUnavailable`, which means a descriptor could not be
    READ. Callers translate this into the ``OSError`` their POSIX path already
    raises, so a failed lockdown reaches the same warn-or-refuse handler on both
    platforms rather than passing silently.
    """


class AclWriteDenied(AclWriteFailed):
    pass


def owner_only_dacl_matches_parsed(
    *,
    control: int,
    aces: Sequence[tuple[int, int, int, str]],
    inherit: bool,
    sids: tuple[str, ...],
) -> bool:
    """Decide the match from ALREADY-PARSED descriptor values. Platform-independent.

    Split out from the ``advapi32`` plumbing deliberately: every rule that decides
    whether a DACL counts as "already owner-only" lives here, so each one is
    exercised on every test shard rather than only on a Windows host. The caller
    keeps the parts that genuinely need Win32 -- opening the descriptor, walking
    the ACE array, turning a SID pointer into a string.

    Each entry of *aces* is ``(ace_type, ace_flags, mask, sid_string)`` in ACL
    order. *control* is the security descriptor's control word.

    Every rule answers False, never raises: this is the conservative half of a
    security check, so an unrecognised shape must read as "not yet applied".
    """
    if not sids:
        return False
    if not control & _SE_DACL_PROTECTED:
        # Inheritance is not stripped, so applying
        # PROTECTED_DACL_SECURITY_INFORMATION would still change something.
        return False
    if len(aces) != len(sids):
        return False
    expected_flags = (_OBJECT_INHERIT_ACE | _CONTAINER_INHERIT_ACE) if inherit else 0
    for ace_type, ace_flags, mask, sid in aces:
        if ace_type != ACCESS_ALLOWED_ACE_TYPE:
            return False
        if ace_flags != expected_flags:
            return False
        if mask != _FILE_ALL_ACCESS:
            return False
        if not sid:
            return False
    # Order-insensitive: the kernel may normalise ACE order, and the grant SET is
    # what the policy is about. A duplicate would change the count, already checked.
    return {sid for _t, _f, _m, sid in aces} == set(sids)


def owner_only_dacl_matches(
    path: str | os.PathLike,
    *,
    inherit: bool,
    sids: tuple[str, ...],
) -> bool:
    """Is *path*'s DACL ALREADY exactly what :func:`apply_owner_only` would write?

    Exists because the write is not free the way its cost looks. A single
    ``SetNamedSecurityInfoW`` that carries inheritable grants makes Windows
    propagate the ACE to every descendant object, so applying an owner-only DACL
    to a directory costs O(descendants) -- measured at **0.238 ms per descendant**
    on a local NTFS volume, i.e. 86 ms on a 337-object tree and **2.94 s on a
    12358-object one**. A caller that re-applies an unchanged DACL on every boot
    pays that in full for no change, and ``vector_memory.init()`` applies it to
    the whole data home on every gateway start.

    Reading the descriptor is O(1) -- it inspects THIS object only -- so probing
    first turns an unconditional O(descendants) write into an O(1) check on every
    boot after the first.

    Conservative by construction: this returns ``True`` only when the descriptor
    is an exact match, and ANY doubt answers ``False`` so the caller writes. A
    read failure, a NULL DACL, an unprotected DACL, an unexpected ACE count, an
    ACE that is not ``ACCESS_ALLOWED``, a mask that is not ``FILE_ALL_ACCESS``,
    inheritance flags that differ, or a SID set that differs all mean "write".
    The failure direction matters more than the speed: a wrong ``True`` silently
    skips a security control, a wrong ``False`` only costs a redundant write.

    SCOPE, stated plainly because it bounds the guarantee: this verifies the DACL
    of *path* itself, not of its descendants -- verifying those is the
    O(descendants) walk this avoids. A child created inside is still covered,
    because Windows applies the parent's inheritable ACEs at creation time. Two
    states therefore read as matching while a descendant does not: a propagation
    interrupted part way through, and a child moved in on the same NTFS volume,
    since a move preserves the child's ACL instead of inheriting the
    destination's. Skipping the write also stops rewriting such a child's
    INHERITED entries, which the propagation does do; an EXPLICIT grant on the
    child survives it either way. Repairing either needs the walk, so it is a
    non-goal for a caller on the boot path.
    """
    if not sids:
        # apply_owner_only refuses this; never report a no-grant DACL as matching.
        return False
    try:
        return _owner_only_dacl_matches(path, inherit=inherit, sids=sids)
    except Exception:
        # Includes the off-Windows / missing-advapi32 case: there is no descriptor
        # to compare, so the answer must be "write", never "already correct".
        return False


def _owner_only_dacl_matches(
    path: str | os.PathLike,
    *,
    inherit: bool,
    sids: tuple[str, ...],
) -> bool:
    """Descriptor comparison for :func:`owner_only_dacl_matches`. May raise."""
    advapi32, kernel32 = _load()

    dacl = C.POINTER(_ACL)()
    descriptor = C.c_void_p()
    control = W.WORD()
    revision = W.DWORD()
    rc = advapi32.GetNamedSecurityInfoW(
        os.fspath(path),
        _SE_FILE_OBJECT,
        _DACL_SECURITY_INFORMATION,
        None,
        None,
        C.byref(dacl),
        None,
        C.byref(descriptor),
    )
    if rc != 0:
        return False
    try:
        if not dacl:
            # NULL DACL grants everyone full control -- the opposite of a match.
            return False
        if not advapi32.GetSecurityDescriptorControl(
            descriptor, C.byref(control), C.byref(revision)
        ):
            return False
        parsed = _dacl_entries(advapi32, kernel32, dacl)
        if parsed is None:
            return False
        return owner_only_dacl_matches_parsed(
            control=int(control.value), aces=parsed, inherit=inherit, sids=sids
        )
    finally:
        if descriptor:
            kernel32.LocalFree(descriptor)


def _dacl_entries(
    advapi32: _DLL, kernel32: _DLL, dacl: Any
) -> list[tuple[int, int, int, str]] | None:
    """Each ACE of a non-NULL *dacl* as ``(ace_type, ace_flags, mask, sid)``, in ACL order.

    The SID is read only for the allow and deny types, whose layout this module
    knows; any other type carries ``""``. ``None`` when an ACE cannot be fetched.
    """
    parsed: list[tuple[int, int, int, str]] = []
    for index in range(int(dacl.contents.AceCount)):
        ace_pointer = C.c_void_p()
        if not advapi32.GetAce(dacl, index, C.byref(ace_pointer)):
            return None
        ace = C.cast(ace_pointer, C.POINTER(_ACCESS_ACE)).contents
        base = ace_pointer.value
        if base is None:  # pragma: no cover - GetAce contract
            return None
        ace_type = int(ace.Header.AceType)
        sid = ""
        if ace_type in (ACCESS_ALLOWED_ACE_TYPE, ACCESS_DENIED_ACE_TYPE):
            sid_pointer = C.c_void_p(base + _ACCESS_ACE.SidStart.offset)
            sid = _sid_to_string(advapi32, kernel32, sid_pointer)
        parsed.append((ace_type, int(ace.Header.AceFlags), int(ace.Mask), sid))
    return parsed


def dacl_grants_only(aces: Sequence[tuple[int, int, int, str]], sids: tuple[str, ...]) -> bool:
    """Whether *aces* allow no one outside *sids*. Platform-independent.

    *aces* is :func:`read_owner_and_dacl`'s shape. Inherited, explicit and
    inherit-only entries count alike: an inherit-only grant on a directory is
    handed to what is created in it. A deny entry only narrows and is skipped. An
    entry of any other type answers False, since its grant is not read.
    """
    return all(
        ace_type == ACCESS_DENIED_ACE_TYPE or (ace_type == ACCESS_ALLOWED_ACE_TYPE and sid in sids)
        for ace_type, _flags, _mask, sid in aces
    )


def read_owner_and_dacl(
    path: str | os.PathLike,
) -> tuple[str, list[tuple[int, int, int, str]] | None]:
    """*path*'s owner SID and its DACL entries (:func:`_dacl_entries`); ``None`` for a NULL DACL.

    Unlike :func:`describe` it looks up no account name, which can cost a
    round trip to a domain controller, so it is cheap enough for every start.
    Raises :class:`AclUnavailable` when the descriptor cannot be read.
    """
    advapi32, kernel32 = _load()
    owner = C.c_void_p()
    dacl = C.POINTER(_ACL)()
    descriptor = C.c_void_p()
    rc = advapi32.GetNamedSecurityInfoW(
        os.fspath(path),
        SE_FILE_OBJECT,
        OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION,
        C.byref(owner),
        None,
        C.byref(dacl),
        None,
        C.byref(descriptor),
    )
    if rc != 0:
        raise AclUnavailable(f"cannot read the security descriptor (error {rc})")
    try:
        owner_sid = _sid_to_string(advapi32, kernel32, owner)
        if not dacl:
            return owner_sid, None
        aces = _dacl_entries(advapi32, kernel32, dacl)
        if aces is None:
            raise AclUnavailable("cannot read an entry of the access list")
        return owner_sid, aces
    finally:
        kernel32.LocalFree(descriptor)


def apply_owner_only(
    path: str | os.PathLike,
    *,
    inherit: bool,
    sids: tuple[str, ...],
) -> None:
    """Replace *path*'s DACL with an owner-only one, protected from inheritance.

    The in-process replacement for shelling out to ``icacls``. Same resulting
    descriptor -- inheritance stripped, one full-control ACE per entry in *sids*
    -- reached with three ``advapi32`` calls instead of a process spawn, which is
    what lets a caller on the asyncio event loop apply it without parking the
    loop for the duration of a subprocess.

    *sids* are SID strings (``S-1-...``), in the order they should appear in the
    ACL, and the POLICY of which principals to grant stays with the caller: this
    function is deliberately mechanical so the decision about who may read a
    secret lives in one place rather than being split across a ctypes helper.
    An empty *sids* is refused -- an ACL with no ACEs is not "owner-only", it
    denies everyone including the owner, and writing one would brick the file.

    *require_local_volume* deliberately does NOT live here: a caller that cannot
    afford an unbounded SMB round-trip has to know that BEFORE it starts the
    write, so the decision belongs at the call site via :func:`volume_is_local`,
    ahead of any other filesystem work. Asking here would be too late -- the
    caller would already have paid for whatever it did to reach this call.

    Raises :class:`AclWriteFailed` on any failure, having written nothing: the
    descriptor is only handed to the kernel once fully built, so a failure part
    way through construction cannot leave a half-applied DACL.
    """
    if not sids:
        raise AclWriteFailed("refusing to apply a DACL with no grants")
    advapi32, kernel32 = _load()
    with _owner_only_acl(advapi32, kernel32, sids, inherit=inherit) as pacl:
        rc = int(
            advapi32.SetNamedSecurityInfoW(
                os.fspath(path),
                _SE_FILE_OBJECT,
                _DACL_SECURITY_INFORMATION | _PROTECTED_DACL_SECURITY_INFORMATION,
                None,
                None,
                pacl,
                None,
            )
        )
    if rc != 0:
        # The path is NOT included. In this codebase a path can itself be the
        # secret (mcp_gateway/apps.py notes its spool FILENAMES are live
        # capability tokens), so naming it here would be clear-text logging of
        # sensitive information. The caller knows which path it passed.
        failure = AclWriteDenied if rc == _ERROR_ACCESS_DENIED else AclWriteFailed
        raise failure(f"SetNamedSecurityInfoW failed (error {rc})")


@contextmanager
def _owner_only_acl(
    advapi32: _DLL, kernel32: _DLL, sids: tuple[str, ...], *, inherit: bool
) -> Iterator[Any]:
    """An ACL granting each of *sids* full control, alive for the ``with`` block.

    Raises :class:`AclWriteFailed` before yielding when it cannot be built.
    """
    flags = (_OBJECT_INHERIT_ACE | _CONTAINER_INHERIT_ACE) if inherit else 0
    granted: list[C.c_void_p] = []
    try:
        for sid in sids:
            psid = C.c_void_p()
            if not advapi32.ConvertStringSidToSidW(sid, C.byref(psid)):
                raise AclWriteFailed(f"could not parse SID {sid!r} (error {_last_error()})")
            granted.append(psid)
        # Size the ACL from the struct layout, never from hardcoded numbers: the
        # SID is variable-length and starts at SidStart, so that field's offset IS
        # the fixed part of an ACE. Deriving it also keeps this correct under the
        # off-Windows wintypes stand-ins, where DWORD is a 64-bit c_ulong and any
        # hand-computed size would be wrong.
        ace_fixed = _ACCESS_ACE.SidStart.offset
        total = C.sizeof(_ACL) + sum(
            ace_fixed + int(advapi32.GetLengthSid(psid)) for psid in granted
        )
        buffer = C.create_string_buffer(total)
        pacl = C.cast(buffer, C.POINTER(_ACL))
        if not advapi32.InitializeAcl(pacl, total, _ACL_REVISION):
            raise AclWriteFailed(f"InitializeAcl failed (error {_last_error()})")
        for psid in granted:
            if not advapi32.AddAccessAllowedAceEx(
                pacl, _ACL_REVISION, flags, _FILE_ALL_ACCESS, psid
            ):
                raise AclWriteFailed(f"AddAccessAllowedAceEx failed (error {_last_error()})")
        yield pacl
    finally:
        # ConvertStringSidToSidW allocates with LocalAlloc, so every SID that was
        # successfully parsed must be freed even on the failure paths above.
        for psid in granted:
            kernel32.LocalFree(psid)


_READ_CONTROL = 0x00020000
_WRITE_DAC = 0x00040000
_FILE_ATTRIBUTE_DIRECTORY = 0x10
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400


@dataclass(frozen=True)
class DirectoryState:
    """What :func:`lock_directory_owner_only` read through its handle, for the caller's judge."""

    owner: str
    control: int  # the security descriptor's control word
    aces: list[tuple[int, int, int, str]] | None  # as read_owner_and_dacl gives them; None: NULL
    identity: str  # "<volume serial>:<file index>" of the directory that was opened
    writable: bool  # whether this account could open it to change its list


#: ``judge(state)`` -> whether to write the list.
DirectoryJudge = Callable[[DirectoryState], bool]


def _open_directory(
    path: str | os.PathLike, access: int
) -> tuple[int, os.stat_result]:  # pragma: no cover
    """*path* opened for *access* without following a link, as a descriptor and its ``fstat``."""
    from kiro_crew.platform_compat_links import _win_open_without_following

    fd = _win_open_without_following(path, access=access)
    try:
        return fd, os.fstat(fd)
    except BaseException:
        os.close(fd)
        raise


def _os_handle(fd: int) -> int:  # pragma: no cover
    import msvcrt

    return int(msvcrt.get_osfhandle(fd))  # type: ignore[attr-defined]


def _final_path(fd: int) -> str | None:  # pragma: no cover
    from kiro_crew.platform_compat_links import _win_final_path

    return _win_final_path(fd)


def lock_directory_owner_only(
    path: str | os.PathLike, *, sids: tuple[str, ...], judge: DirectoryJudge
) -> bool:
    """Give the directory *path* a protected, inheritable list of *sids*, through one handle.

    For a directory that other accounts may already be able to rename or replace. It is
    opened once without following a link (the open :func:`pin_directory` uses), and a link
    (any reparse point) or a file there is refused, so what is read and written is the
    directory that was there at the open: a link or another folder put at *path* afterwards
    is never touched. *path* must be the resolved path (a ``\\\\?\\`` spelling is compared
    in its plain form): a directory reached through a link above it (a folder above it
    replaced by a link after the caller's checks) has another final path, and is refused.
    While the handle is open, neither the directory nor a folder above it can be renamed or
    deleted. It is opened to change its list when this account may, else to read it only.
    *judge* gets the owner, control word, DACL entries, identity and whether it may be
    changed (:class:`DirectoryState`) and answers whether to write; the policy stays with
    the caller. The write is ``SetSecurityInfo`` on the same handle, one full-control
    ``(OI)(CI)`` entry per SID, and Windows propagates it to everything already in the
    directory that inherits from it and whose list this account may change, so its cost is
    O(descendants) (0.238 ms per object, see :func:`owner_only_dacl_matches`): never call it
    on the event loop.

    Returns whether it wrote. Raises :class:`AclUnavailable` when the directory cannot be
    opened or read, is not a plain directory or is not at *path*, :class:`AclWriteFailed`
    when the write fails or *judge* asks for one it may not make, and whatever *judge*
    raises.
    """
    from kiro_crew.platform_compat_links import strip_extended_length_prefix

    if not sids:
        raise AclWriteFailed("refusing to apply a DACL with no grants")
    advapi32, kernel32 = _load()
    writable = True
    try:
        try:
            fd, info = _open_directory(path, _READ_CONTROL | _WRITE_DAC)
        except PermissionError:
            writable = False
            fd, info = _open_directory(path, _READ_CONTROL)
    except OSError as exc:
        code = getattr(exc, "winerror", None) or exc.errno
        raise AclUnavailable(f"cannot open the directory (error {code})") from None
    try:
        attributes = int(getattr(info, "st_file_attributes", 0))
        if attributes & _FILE_ATTRIBUTE_REPARSE_POINT or not (
            attributes & _FILE_ATTRIBUTE_DIRECTORY
        ):
            raise AclUnavailable("not a plain directory (a link, a file or another reparse point)")
        expected = strip_extended_length_prefix(os.fspath(path))  # the drop _final_path makes
        if _final_path(fd) != expected:  # exact, as _win_check_within compares
            raise AclUnavailable("the directory opened is not at this path (a link above it)")
        handle = _os_handle(fd)
        owner = C.c_void_p()
        dacl = C.POINTER(_ACL)()
        descriptor = C.c_void_p()
        rc = int(
            advapi32.GetSecurityInfo(
                handle,
                SE_FILE_OBJECT,
                OWNER_SECURITY_INFORMATION | DACL_SECURITY_INFORMATION,
                C.byref(owner),
                None,
                C.byref(dacl),
                None,
                C.byref(descriptor),
            )
        )
        if rc != 0:
            raise AclUnavailable(f"cannot read the security descriptor (error {rc})")
        try:
            control = W.WORD()
            revision = W.DWORD()
            if not advapi32.GetSecurityDescriptorControl(
                descriptor, C.byref(control), C.byref(revision)
            ):
                raise AclUnavailable(f"cannot read the descriptor's control word ({_last_error()})")
            owner_sid = _sid_to_string(advapi32, kernel32, owner)
            aces = _dacl_entries(advapi32, kernel32, dacl) if dacl else None
            if dacl and aces is None:
                raise AclUnavailable("cannot read an entry of the access list")
        finally:
            kernel32.LocalFree(descriptor)
        state = DirectoryState(
            owner_sid, int(control.value), aces, f"{info.st_dev}:{info.st_ino}", writable
        )
        if not judge(state):
            return False
        if not writable:
            raise AclWriteFailed("this account may not change the directory's access list")
        with _owner_only_acl(advapi32, kernel32, sids, inherit=True) as pacl:
            rc = int(
                advapi32.SetSecurityInfo(
                    handle,
                    _SE_FILE_OBJECT,
                    _DACL_SECURITY_INFORMATION | _PROTECTED_DACL_SECURITY_INFORMATION,
                    None,
                    None,
                    pacl,
                    None,
                )
            )
        if rc != 0:
            raise AclWriteFailed(f"SetSecurityInfo failed (error {rc})")
        return True
    finally:
        os.close(fd)


# ---------------------------------------------------------------------------
# Carry: reproducing a file's own DACL on its replacement
# ---------------------------------------------------------------------------

_ERROR_FILE_NOT_FOUND = 2
_ERROR_ACCESS_DENIED = 5
_SE_DACL_AUTO_INHERIT_REQ = 0x0100
_SE_DACL_AUTO_INHERITED = 0x0400


def read_carried_dacl(path: str | os.PathLike) -> bytes | None:
    """Snapshot *path*'s DACL, as a self-relative descriptor, for :func:`apply_carried_dacl`.

    ``None`` means nothing to carry: *path* does not exist, or its DACL is NULL
    (everyone allowed), which no folder's inherited DACL is wider than. Raises
    ``OSError`` when the descriptor cannot be read.
    """
    advapi32, kernel32 = _load()
    dacl = C.POINTER(_ACL)()
    descriptor = C.c_void_p()
    rc = advapi32.GetNamedSecurityInfoW(
        os.fspath(path),
        _SE_FILE_OBJECT,
        _DACL_SECURITY_INFORMATION,
        None,
        None,
        C.byref(dacl),
        None,
        C.byref(descriptor),
    )
    if rc == _ERROR_FILE_NOT_FOUND:
        return None
    if rc != 0:
        raise OSError(f"GetNamedSecurityInfoW failed (error {rc})")
    try:
        if not dacl:
            return None
        return C.string_at(descriptor, int(advapi32.GetSecurityDescriptorLength(descriptor)))
    finally:
        kernel32.LocalFree(descriptor)


def apply_carried_dacl(path: str | os.PathLike, snapshot: bytes) -> None:
    """Write a :func:`read_carried_dacl` snapshot onto *path*, exactly. Raises ``OSError``.

    ``SetFileSecurityW``, not ``SetNamedSecurityInfoW``: the latter recomputes the
    inherited entries from the folder, which widens a file moved in from a
    narrower one. This copies every entry and the protected bit as they were.
    """
    advapi32, _kernel32 = _load()
    buffer = C.create_string_buffer(snapshot, len(snapshot))
    control = W.WORD()
    revision = W.DWORD()
    if not advapi32.GetSecurityDescriptorControl(buffer, C.byref(control), C.byref(revision)):
        raise OSError(f"GetSecurityDescriptorControl failed (error {_last_error()})")
    # SetFileSecurityW drops SE_DACL_AUTO_INHERITED unless asked to keep it.
    if control.value & _SE_DACL_AUTO_INHERITED and not advapi32.SetSecurityDescriptorControl(
        buffer, _SE_DACL_AUTO_INHERIT_REQ, _SE_DACL_AUTO_INHERIT_REQ
    ):
        raise OSError(f"SetSecurityDescriptorControl failed (error {_last_error()})")
    if not advapi32.SetFileSecurityW(os.fspath(path), _DACL_SECURITY_INFORMATION, buffer):
        raise OSError(f"SetFileSecurityW failed (error {_last_error()})")
