"""Windows application launching: an OS catalog, verified against protected roots.

``computer_launch_app`` is the only verb in this package that starts a PROCESS, so
its target resolution is the narrowest thing here. This module answers one question
— "which installed application does this name mean, and may we run it?" — and the
shape of the answer is set by four measurements on Windows 11, all of which say the
obvious approach is unsafe:

* **``HKCU\\…\\App Paths`` is writable by the same unprivileged user the agent runs
  as.** Verified by creating a key and pointing it at another binary.
* **``%LOCALAPPDATA%\\Microsoft\\WindowsApps`` is on ``PATH`` and writable**, and it
  is what ``shutil.which("mspaint")`` resolves to. So a ``PATH`` lookup resolves the
  drawing app through a directory the agent can plant a binary in.
* **The per-user Start Menu is writable too**, so a ``.lnk`` there is agent-authored
  input, not an OS statement.
* **No fully-protected source enumerates a packaged app's AUMID.**
  ``C:\\Program Files\\WindowsApps`` is protected but *not listable*
  (``os.listdir`` → ``WinError 5``), the machine-wide
  ``Windows.Launch\\PackageId`` key holds only system components, and the
  ``StateRepository`` database is unreadable. Paint — the canonical drawing target
  — is a packaged app, so a "trusted catalog only" design cannot reach it at all.

**So the catalog is untrusted INPUT and the verified target is the guarantee.**
:func:`installed_apps` reads every catalog it can, including the writable ones, and
:func:`resolve_target` then refuses anything whose executable does not sit under a
root this user cannot write. That is the same shape ``platform_compat.
trusted_system_bin`` uses — ignore the search path, verify the candidate's
directory — widened from two system directories to the protected install roots,
because an application is not a system binary and does not live in ``System32``.

Three properties make that verification hold rather than merely look strict:

* **``os.path.realpath`` before the prefix test.** A junction is resolved, so a link
  under a writable directory cannot borrow a protected prefix. The reverse — a
  junction *under* a protected root aimed at agent-writable content — was attempted
  and refused by the OS (``mklink /J`` under ``C:\\Program Files`` → "Access is
  denied"), which is what makes the prefix test meaningful in both directions.
* **The basename must match the catalog key.** An agent that rewrites an ``App
  Paths`` value can then only aim it at a file that already exists under a protected
  root *and* is named what the key claims, which reduces the rewrite to "run an app
  that is already installed under its own name". Measured against every real entry
  on this host: 46 of 47 resolvable entries satisfy it, the one exception being a
  deliberate Microsoft alias (``IEDIAG.EXE`` → ``IEDIAGCMD.EXE``), which is refused
  rather than special-cased.
* **No arguments, ever.** The launch argv is exactly ``[executable]``. A document
  path or a URL would make this verb a way to hand attacker-chosen input to an
  arbitrary installed application, which is a different capability from "open the
  drawing app".

Window confirmation is :mod:`apps_windows`' job. The native calls here read a file's or a
folder's owner and the rights its security descriptor grants (:func:`_owned_by_current_user`,
:func:`_change_rights_granted`); where this account may not read that descriptor, the rights
are asked of the kernel by opening the path (:mod:`windows_rights_by_open`). ``ctypes`` and
its ``wintypes`` only describe types and import on every platform, so the one structure
those calls pass is defined at module level;
the libraries themselves (``ctypes.WinDLL``) exist only on Windows and are loaded inside the
functions that call them, so this module still imports on a Linux CI runner.

**``winreg`` is imported inside the function that uses it**, not at module scope, and
that is required rather than tidy: the module does not exist on Linux or macOS, so a
module-scope import would raise ``ImportError`` there — breaking
``test_every_module_imports_on_any_platform`` and, worse, the collection of every test
that transitively touches ``kiro_crew`` on the CI fleet. It is the same rule the
sibling modules follow for their native libraries, applied to a stdlib module that
happens to be platform-specific.
"""

from __future__ import annotations

import ctypes
import enum
import logging
import os
import re
import subprocess
from ctypes import wintypes  # type aliases only; imports cleanly on every platform
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from kiro_crew import platform_compat
from kiro_crew.computer_use import desktop_env, windows_rights_by_open
from kiro_crew.computer_use.types import (
    MAX_LAUNCH_SUGGESTIONS,
    AmbiguousLaunchTarget,
    ComputerUseError,
    LaunchIdentity,
    NoSuchLaunchTarget,
)
from kiro_crew.platform_compat_runtime import _NO_CWD_LOOKUP, _NO_CWD_LOOKUP_OURS

if TYPE_CHECKING:
    from collections.abc import Mapping

logger = logging.getLogger(__name__)

#: ``App Paths`` — the OS's own name-to-executable catalog, read from BOTH hives.
#:
#: The HKCU hive is included even though it is WRITABLE, and that is deliberate: it
#: is where every per-user install registers itself (Paint, Notepad, Teams and the
#: Python launchers are all here on the measured host), so excluding it would leave
#: the catalog naming almost nothing a user actually runs. Its writability is
#: neutralised by :func:`resolve_target`'s protected-root + basename check rather
#: than by refusing to read it.
_APP_PATHS_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
#: Hive ATTRIBUTE NAMES rather than their values, because the values live in
#: ``winreg`` and this module must not touch it at import time (see the docstring).
#: HKLM precedes HKCU so a machine-wide install wins a name collision.
_APP_PATHS_HIVES: "tuple[tuple[str, str], ...]" = (
    ("HKEY_LOCAL_MACHINE", "HKLM"),
    ("HKEY_CURRENT_USER", "HKCU"),
)


def _winreg() -> Any:
    """The ``winreg`` module, imported on first use.

    Deferred for the reason in the module docstring: ``winreg`` is Windows-only, and a
    module-scope import would make this module unimportable on the CI fleet. Typed
    ``Any`` because mypy runs with ``--platform linux``, where the module's attributes
    are genuinely absent — annotating it more precisely would require the platform
    this code is not analysed on.
    """
    import winreg

    return winreg


#: Where the install roots are read FROM, and this is the load-bearing part of the
#: whole boundary: ``HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion``, which an
#: unprivileged user cannot write (verified: ``CreateKeyEx`` → "Access is denied").
#:
#: **NOT ``os.environ``.** ``%ProgramFiles%`` is an ordinary environment variable, so a
#: caller that controls the gateway's environment can point it at a directory it CAN
#: write — and the protected-root check would then admit a planted binary. Measured:
#: with ``ProgramFiles`` set to a temp directory, ``_under_protected()`` answers True for
#: a file written there, which defeats the entire verification in one line. ``platform_compat`` already declines to
#: trust the environment for exactly this reason (see ``_windows_system_dirs``, which
#: prefers ``GetSystemDirectoryW``); this is the same rule applied to the install roots.
_INSTALL_ROOT_KEY = r"SOFTWARE\Microsoft\Windows\CurrentVersion"
_INSTALL_ROOT_VALUES: tuple[str, ...] = (
    "ProgramFilesDir",
    "ProgramFilesDir (x86)",
    "ProgramW6432Dir",
)
_APP_PATHS_VARIABLE_SOURCES: tuple[tuple[str, str], ...] = (
    ("ProgramFiles", "ProgramFilesDir"),
    ("ProgramFiles(x86)", "ProgramFilesDir (x86)"),
    ("CommonProgramFiles", "CommonFilesDir"),
)
_APP_PATHS_VARIABLE = re.compile(r"%([^%]+)%")
#: Fallbacks for the unexpected case where the registry names no install root — a
#: broken image, or a future Windows that moved these values. Hardcoded conventional
#: paths rather than an environment read, because a fallback that trusts the
#: environment reopens the hole the registry lookup exists to close. An absent
#: directory is simply skipped.
#:
#: ``C:\Windows`` is deliberately NOT here, and that is the difference between a root
#: that looks protected and one that is. The directory itself is unwritable, but three
#: of its descendants are writable by an unprivileged user — measured on this host:
#: ``C:\Windows\Temp``, ``C:\Windows\Tasks`` and
#: ``C:\Windows\System32\spool\drivers\color``. A prefix test against ``C:\Windows``
#: therefore accepts a planted ``C:\Windows\Temp\Evil.exe``, and an ``App Paths`` entry
#: in the writable ``HKCU`` hive can name exactly that. The system binaries that DO
#: belong come from ``platform_compat._windows_system_dirs()`` instead, which names
#: ``System32`` specifically (resolved from ``GetSystemDirectoryW``) rather than the
#: whole Windows tree.
_PROTECTED_FALLBACK_ROOTS: tuple[str, ...] = (
    r"C:\Program Files",
    r"C:\Program Files (x86)",
)

#: Executable suffixes an ``App Paths`` key may carry. Mirrors
#: ``platform_compat._WINDOWS_BIN_SUFFIXES``' reasoning: the key is spelled with the
#: extension (``mspaint.exe``) while a user types the stem (``mspaint``).
_EXE_SUFFIX = ".exe"

#: Win32 constants for the file-owner lookup in :func:`_owned_by_current_user`. Named here
#: rather than inline because they are wire values from ``winnt.h`` / ``accctrl.h`` and a
#: transposed one would silently read the wrong security field.
_TOKEN_QUERY = 0x0008
#: ``TokenUser`` in the ``TOKEN_INFORMATION_CLASS`` enum.
_TOKEN_USER_CLASS = 1
#: ``SE_FILE_OBJECT`` in the ``SE_OBJECT_TYPE`` enum.
_SE_FILE_OBJECT = 1
_OWNER_SECURITY_INFORMATION = 0x00000001
_GROUP_SECURITY_INFORMATION = 0x00000002
_DACL_SECURITY_INFORMATION = 0x00000004
#: ``TOKEN_DUPLICATE``, and ``SecurityImpersonation`` in ``SECURITY_IMPERSONATION_LEVEL``:
#: ``AccessCheck`` takes an impersonation token, so the process token is duplicated as one.
_TOKEN_DUPLICATE = 0x0002
_SECURITY_IMPERSONATION = 2
#: ``MAXIMUM_ALLOWED``: ``AccessCheck`` then answers every right the token is granted.
_MAXIMUM_ALLOWED = 0x02000000
#: The file generic mapping from ``winnt.h``: ``FILE_GENERIC_READ``, ``_WRITE``,
#: ``_EXECUTE`` and ``FILE_ALL_ACCESS``.
_FILE_GENERIC_MAPPING = (0x00120089, 0x00120116, 0x001200A0, 0x001F01FF)
#: The rights that let this account change a file's contents or who may change them:
#: ``FILE_WRITE_DATA``, ``FILE_APPEND_DATA``, ``DELETE``, ``WRITE_DAC`` and ``WRITE_OWNER``.
_FILE_CHANGE_RIGHTS = 0x00000002 | 0x00000004 | 0x00010000 | 0x00040000 | 0x00080000
#: The rights that let this account change a FOLDER on a program's path, and so what that
#: path leads to: ``FILE_ADD_FILE`` and ``FILE_ADD_SUBDIRECTORY`` (put an entry in it),
#: ``FILE_DELETE_CHILD`` (remove or rename any entry in it, whatever that entry's own rights
#: say), ``DELETE`` (rename the folder itself), ``WRITE_DAC`` and ``WRITE_OWNER`` (grant
#: itself any of those). The first two share their bits with the file's write and append.
_DIRECTORY_CHANGE_RIGHTS = (
    0x00000002 | 0x00000004 | 0x00000040 | 0x00010000 | 0x00040000 | 0x00080000
)
#: The privileges that let a token change a file or folder whatever its DACL says, by the
#: LUIDs Windows fixes for them: ``SeTakeOwnershipPrivilege`` (9) and
#: ``SeRelabelPrivilege`` (32) give ``WRITE_OWNER``, and ``SeRestorePrivilege`` (18) gives
#: write, delete, ``WRITE_DAC`` and ``WRITE_OWNER`` to an open with backup intent.
#: ``AccessCheck`` asked for ``MAXIMUM_ALLOWED`` counts none of them, and
#: ``SeBackupPrivilege`` gives read rights only.
_PRIVILEGES_THAT_CHANGE_ANY_FILE = frozenset({9, 18, 32})
#: ``FILE_WRITE_ATTRIBUTES``. Not a change right in itself, but an open can be refused by a
#: read-only attribute for a right the ACL grants, and this right clears that attribute, so
#: it is asked too when the rights are asked by opening (:func:`_change_rights_granted`).
_FILE_WRITE_ATTRIBUTES = 0x00000100
#: ``ERROR_ACCESS_DENIED``: this account may not read the security descriptor at all.
_ERROR_ACCESS_DENIED = 5
#: ``ERROR_INSUFFICIENT_BUFFER``, the one failure the privilege-set buffer is retried on.
_ERROR_INSUFFICIENT_BUFFER = 122
_PRIVILEGE_SET_BYTES = 256

#: ASCII letters only, upper to lower: the fold every protected-path comparison uses.
_ASCII_FOLD = str.maketrans(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ",
    "abcdefghijklmnopqrstuvwxyz",
)

#: :attr:`ProgramVerdict.kind` values.
VERDICT_OUTSIDE_ROOTS = "outside_roots"
VERDICT_CHANGEABLE = "changeable"


class _OwnerRead(enum.Enum):
    """The :func:`_owned_by_current_user` answer that is neither yes, no nor a failed read."""

    #: ``GetNamedSecurityInfoW`` refused this account the owner (``ERROR_ACCESS_DENIED``).
    #: Not a failure: what an owner may do is a matter of rights, and the rights can still be
    #: asked of the kernel directly (:func:`_change_rights_granted`), so the owner check
    #: leaves the answer to them (:func:`_owner_refuses`). Any caller that reads this value
    #: as truthy or as "not ``False``" refuses, so it fails closed everywhere else.
    DENIED = "denied"


class _GenericMapping(ctypes.Structure):
    """``GENERIC_MAPPING``, which ``AccessCheck`` reads to expand generic rights.

    Defined once here rather than in :func:`_change_rights_granted`: ctypes keeps every
    pointer type it makes for the life of the process, so a structure defined per call
    would leave one more type alive for every check the gateway runs.
    """

    _fields_ = [
        ("GenericRead", wintypes.DWORD),
        ("GenericWrite", wintypes.DWORD),
        ("GenericExecute", wintypes.DWORD),
        ("GenericAll", wintypes.DWORD),
    ]


#: Name of the throwaway file :func: tries to create. Distinctive
#: so a leftover is attributable, and only ever created in a directory the launch is
#: about to REFUSE (a successful create is the rejection).
_WRITE_PROBE_NAME = ".kirocrew-launch-write-probe"

#: ``FILE_FLAG_DELETE_ON_CLOSE``, which makes the KERNEL remove the write probe when
#: its handle closes -- including the close that process teardown performs, so a run
#: killed while the probe is open leaves nothing behind. 0 on a platform without the
#: flag, which keeps :func:`_directory_is_writable` one code path everywhere: this
#: module only ever runs in production on Windows, but its probe is exercised by the
#: POSIX test shards too, and there the explicit unlink below remains the remover.
_O_DELETE_ON_CLOSE = getattr(os, "O_TEMPORARY", 0)


def _open_self_removing_probe(path: str, flags: int) -> int:
    """``open`` opener that adds delete-on-close to the probe's exclusive create."""
    return os.open(path, flags | _O_DELETE_ON_CLOSE)


#: Executables that are refused as launch targets regardless of where they live.
#:
#: **This is not a security boundary and must not be read as one.** The real
#: boundary is the protected-root verification above; this is a narrow guard against
#: the one shape that would turn "open an app" into "get a shell": a command
#: interpreter takes its work from stdin or from a subsequent keystroke, so the
#: no-arguments rule that bounds every other target buys nothing against it. And
#: because computer use is deliberately NOT governance-gated, a shell launched here
#: would then be typed into by ``computer_type_text`` with none of the
#: ``BUILTIN_DENIED_RULES`` the ``bash`` tool passes.
#:
#: Deliberately short and deliberately not claimed to be complete — an IDE with an
#: embedded terminal defeats it, which is the same honest limit
#: ``policy._DENIED_BUNDLE_PREFIXES`` states about itself. Matched on the resolved
#: basename, case-insensitively.
_REFUSED_EXECUTABLES: frozenset[str] = frozenset(
    {
        "cmd.exe",
        "powershell.exe",
        "pwsh.exe",
        "powershell_ise.exe",
        "wt.exe",
        "conhost.exe",
        "openconsole.exe",
        "bash.exe",
        "sh.exe",
        "git-bash.exe",
        "git-cmd.exe",
        "mintty.exe",
        "wsl.exe",
        "wscript.exe",
        "cscript.exe",
        "mshta.exe",
        "rundll32.exe",
        "regsvr32.exe",
        "msiexec.exe",
        "reg.exe",
        "regedit.exe",
        "installutil.exe",
        "cmstp.exe",
    }
)

_ERR_SHELL_TARGET = (
    "'{name}' is a command interpreter, so it is not a launch target: a shell takes "
    "its instructions from input rather than from the launch, which is the one thing "
    "the no-arguments rule cannot bound. Launch the application you want to use"
)
_ERR_UNTRUSTED_ROOT = (
    "'{name}' resolves to an executable outside the protected install directories, "
    "so it was not launched. A launch target has to be an application installed "
    "system-wide — a per-user or temporary copy is indistinguishable from one this "
    "agent planted"
)
_ERR_CHANGEABLE_TARGET = (
    "'{name}' is inside a protected install directory, but part of its path ({path}) can "
    "be changed by this user or could not be verified, so it was not launched: what it "
    "runs may not be what was installed (a gateway running with administrator rights can "
    "change every install directory). Open the application yourself"
)
_ERR_NAME_MISMATCH = (
    "'{name}' resolves to an executable called '{actual}', so it was not launched: "
    "a catalog entry that points somewhere other than its own name cannot be "
    "distinguished from a redirected one"
)


@dataclass(frozen=True)
class InstalledApp:
    """One entry of the OS catalog: how it is named, and what it would run.

    ``key`` is the catalog's own spelling (``mspaint.exe``) and ``name`` is the stem
    a user would type (``mspaint``). Both are matched, because a model handed a
    ``computer_list_apps`` row sees the stem while an operator reading the Start menu
    sees neither.

    ``executable`` is the RAW catalog value, not yet verified. Verification is
    :func:`resolve_target`'s job and is deliberately separate: this record is also
    what the "which apps are installed" listing is built from, and that listing is
    honest only if it shows what the OS actually said.
    """

    key: str
    name: str
    executable: str
    source: str


def _install_roots_from_registry() -> "list[str]":
    """The install roots as ``HKLM`` states them. Never from ``os.environ``.

    THE line the whole boundary rests on. ``%ProgramFiles%`` is an ordinary
    environment variable, so reading it would let anyone who controls the gateway's
    environment nominate a directory they can WRITE as a "protected" root. Measured:
    with ``ProgramFiles`` pointed at a temp directory, :func:`_under_protected` accepts a
    binary planted there, defeating every other check in this module at once.

    ``HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion`` is where Windows itself keeps
    these paths and is not writable by an unprivileged user (verified: ``CreateKeyEx``
    answers "Access is denied").

    Returns an empty list rather than raising when the key or a value is unreadable;
    :func:`_protected_roots` then falls back to the hardcoded conventional paths, which
    is strictly narrower than trusting the environment.
    """
    values = _install_root_key_values(_INSTALL_ROOT_VALUES)
    return [values[name] for name in _INSTALL_ROOT_VALUES if name in values]


def _install_root_key_values(names: "tuple[str, ...]") -> "dict[str, str]":
    reg = _winreg()
    try:
        key = reg.OpenKey(reg.HKEY_LOCAL_MACHINE, _INSTALL_ROOT_KEY)
    except OSError:
        logger.debug("computer-use launch: install roots unreadable", exc_info=True)
        return {}
    out: dict[str, str] = {}
    try:
        for name in names:
            try:
                value, _kind = reg.QueryValueEx(key, name)
            except OSError:
                continue
            if isinstance(value, str) and value.strip():
                out[name] = value.strip()
    finally:
        reg.CloseKey(key)
    return out


def _app_paths_variables() -> "dict[str, str]":
    values = _install_root_key_values(tuple(name for _, name in _APP_PATHS_VARIABLE_SOURCES))
    out = {
        fold_path(variable): values[name]
        for variable, name in _APP_PATHS_VARIABLE_SOURCES
        if name in values
    }
    windows = _system_windows_folder()
    if windows:
        out[fold_path("SystemRoot")] = windows
    return out


def _expand_app_path(raw: str, variables: "dict[str, str]") -> "str | None":
    unknown: list[str] = []

    def swap(match: "re.Match[str]") -> str:
        value = variables.get(fold_path(match.group(1)))
        if value is None:
            unknown.append(match.group(0))
            return match.group(0)
        return value

    expanded = _APP_PATHS_VARIABLE.sub(swap, raw)
    return None if unknown else expanded


def fold_path(path: str) -> str:
    """*path* with its ASCII letters lowercased and every other character kept as is.

    The fold every protected-path comparison here uses, on both sides. NTFS compares
    names case-insensitively through its own upcase table, which maps one character to
    one character; ``str.casefold`` folds further (the ligature U+FB01 becomes ``fi``),
    so two names it calls equal can be two directories on disk. Folding ASCII
    only can tell such a twin apart from a root. The cost is that a name spelled with a
    different case of a non-ASCII letter does not compare equal, which refuses; both
    sides come from the file system's own resolution, so they carry its spelling.
    """
    return path.translate(_ASCII_FOLD)


def _protected_roots() -> tuple[str, ...]:
    """Directories a launch target may live under, resolved and de-duplicated.

    Two sources, and NEITHER is the process environment:

    * ``platform_compat._windows_system_dirs()`` for ``System32`` — it resolves that
      from ``GetSystemDirectoryW`` rather than ``%SystemRoot%``, which is exactly the
      input this module declines to trust;
    * :func:`_install_roots_from_registry` for the ``Program Files`` pair, read from a
      registry key an unprivileged user cannot write.

    Every path is ``realpath``-ed here so the comparison in :func:`_under_protected`
    is between two resolved paths. A root that does not exist is dropped rather than
    kept as a prefix that could never match.
    """
    candidates: list[str] = list(platform_compat._windows_system_dirs())
    candidates.extend(_install_roots_from_registry())
    candidates.extend(_PROTECTED_FALLBACK_ROOTS)
    resolved: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        if not candidate or not os.path.isdir(candidate):
            continue
        real = os.path.realpath(candidate)
        folded = fold_path(real)
        if folded in seen:
            continue
        seen.add(folded)
        resolved.append(real)
    return tuple(resolved)


@dataclass(frozen=True)
class ProgramVerdict:
    """Why a program file is not one this account cannot change.

    ``kind`` is :data:`VERDICT_OUTSIDE_ROOTS` for a file under no protected root, or
    :data:`VERDICT_CHANGEABLE` for one inside a root where ``changeable_path`` (a
    directory on its path, or the file itself) can be changed by this account or could
    not be checked. Each caller words its own refusal from it.
    """

    kind: str
    changeable_path: str = ""


def installed_program_verdict(path: str, *, identity: bool = False) -> "ProgramVerdict | None":
    """``None`` when *path* is a program file this account cannot change, else why not.

    The one owner of that question for both callers: the launch path asks it of a target
    before starting it, and the app identity check (``identity=True``) asks it of the
    program file a running window's process was created from.

    Protected means under a :func:`_protected_roots` entry, with every directory from the
    file up to and including the root one this account cannot change
    (:func:`_first_writable_directory`: no file can be created in it, this account does not
    own it, and its security descriptor grants it no :data:`_DIRECTORY_CHANGE_RIGHTS` right)
    and the file itself not replaceable (:func:`_file_is_replaceable`). A folder's owner and
    rights are read exactly as the file's are. A descriptor this account may not read is
    answered by opening the path with each right (:func:`_change_rights_granted`), and any
    other unreadable answer refuses, for a folder as for the file.

    A token that holds a privilege in :data:`_PRIVILEGES_THAT_CHANGE_ANY_FILE`, enabled or
    not, can change every file and folder inside a root, since a process may enable any
    privilege its token holds; the file's own folder is then named without any read. So is
    a privilege list that cannot be read.

    ``identity=True`` also accepts a file whose parent is exactly the Windows folder
    (:func:`_system_windows_folder`), under the same walk and file checks. File Explorer
    lives there. It is not a launch root, because the launch path resolves names through
    a catalog that a user can write, and a grandchild such as ``Temp`` is never covered:
    only the folder's own direct children are.
    """
    try:
        real = os.path.realpath(path)
    except OSError:
        return ProgramVerdict(VERDICT_OUTSIDE_ROOTS)
    folded = fold_path(real)
    roots = [fold_path(root).rstrip(os.sep) for root in _protected_roots()]
    under = next(
        (r for r in roots if folded == r or folded.startswith(r + os.sep)),
        None,
    )
    if under is None and identity:
        windows = _system_windows_folder()
        windows_folded = fold_path(windows).rstrip(os.sep)
        if windows and fold_path(os.path.dirname(real)) == windows_folded:
            under = windows_folded
    if under is None:
        return ProgramVerdict(VERDICT_OUTSIDE_ROOTS)
    held = windows_rights_by_open.held_privileges()
    if held is None or held & _PRIVILEGES_THAT_CHANGE_ANY_FILE:
        return ProgramVerdict(VERDICT_CHANGEABLE, os.path.dirname(real))
    changeable = _first_writable_directory(os.path.dirname(real), under)
    if changeable is None and _file_is_replaceable(real):
        changeable = real
    if changeable is None:
        return None
    return ProgramVerdict(VERDICT_CHANGEABLE, changeable)


def _under_protected(path: str) -> bool:
    """Whether *path* is a file this user could not have planted.

    TWO conditions, and the second is not redundant with the first:

    1. it resolves inside one of the :func:`_protected_roots`;
    2. **no directory from its own up to the root can be changed by this user**, tested by
       attempting to create a file in each and by reading each one's owner and the rights
       its security descriptor grants (:func:`_first_writable_directory`).

    A prefix test alone is not sufficient, and the reason is measured rather than
    theoretical: an unwritable root can contain writable DESCENDANTS. On this host
    ``C:\\Windows\\System32\\spool\\drivers\\color`` and
    ``C:\\Windows\\System32\\Microsoft\\Crypto\\RSA\\MachineKeys`` are both writable by
    an unprivileged user while ``System32`` itself is not — so "under System32" admitted
    a planted binary, and an ``App Paths`` entry in the writable ``HKCU`` hive can name
    one. (``C:\\Windows`` is worse still — ``Temp``, ``Tasks`` and the same colour
    directory — so it is not a root at all.)

    ``realpath`` FIRST, and that is load-bearing too: a junction under a writable
    directory would otherwise present a protected-looking prefix while resolving into
    agent-controlled content. Resolving both sides means the comparison is between real
    locations.

    The separator is appended to each root so ``C:\\Program FilesEvil`` cannot pass a
    ``C:\\Program Files`` prefix test, and the root itself is accepted as well as its
    children.

    The writability probe is a real create-and-delete rather than an ACL read. That is
    the honest test — an effective-permissions computation has to model group membership,
    inherited denies and privilege elevation, and getting it subtly wrong fails OPEN —
    and it runs at most once per launch, on a path already known to be under a protected
    root. The probe file is created in the directory being judged and removed
    immediately; a directory where the create SUCCEEDS is rejected, so a leftover probe
    can only ever appear somewhere the launch then refuses. The owner and rights reads
    come on top of the probe, never instead of it: ``AccessCheck`` is the kernel's own
    evaluation rather than a model of it, and its answer can only add a refusal.

    Fails CLOSED on an unresolvable path or an unexpected error: a target we cannot
    vouch for is not one to run.
    """
    return _protection_refusal(path, path) is None


def _protection_refusal(path: str, name: str) -> "str | None":
    """Why *path* is not trusted as a launch target, worded for *name*; ``None`` when it is.

    The refusal names the condition that failed. Inside a root the target sits in a
    system-wide install directory, so the outside-the-roots text would send the user after a
    reinstall that cannot help; :data:`_ERR_CHANGEABLE_TARGET` names the writable directory,
    or the replaceable file, instead. That is what every target inside a root meets on a
    gateway running with administrator rights, which can write every root.
    """
    verdict = installed_program_verdict(path)
    if verdict is None:
        return None
    if verdict.kind == VERDICT_CHANGEABLE:
        return _ERR_CHANGEABLE_TARGET.format(name=name, path=verdict.changeable_path)
    return _ERR_UNTRUSTED_ROOT.format(name=name)


def _system_windows_folder() -> str:
    """The Windows folder from ``GetSystemWindowsDirectoryW``, or ``""``.

    Never ``%SystemRoot%``, which the environment controls, and never
    ``GetWindowsDirectoryW``, which can answer a per-user folder under Terminal Services.
    ``""`` off Windows and on any failure, which leaves the folder uncovered: a file in
    it is then refused as outside the roots, never trusted.
    """
    if not platform_compat.IS_WINDOWS:
        return ""
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        kernel32.GetSystemWindowsDirectoryW.argtypes = [wintypes.LPWSTR, wintypes.UINT]
        kernel32.GetSystemWindowsDirectoryW.restype = wintypes.UINT
        buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH + 1)
        written = kernel32.GetSystemWindowsDirectoryW(buf, len(buf))
        if not 0 < written < len(buf):
            return ""
        return os.path.realpath(buf.value)
    except Exception:  # noqa: BLE001 - an unreadable folder is an uncovered one
        logger.debug("computer-use: the Windows folder could not be read", exc_info=True)
        return ""


def _first_writable_directory(directory: str, root_folded: str) -> "str | None":
    """The first directory from *directory* up to (and including) the root this account can change.

    ``None`` when none is; the refusal names the directory it returns. A directory counts
    when a file can be created in it (:func:`_directory_is_writable`) or when this account
    can change it some other way (:func:`_directory_is_changeable`): it owns it, or its
    security descriptor grants it a right to rename it, to remove or rename an entry in it,
    to add a folder to it, or to rewrite its DACL or owner. A folder that refuses creates
    can still be one this account renames aside or grants itself write on, and either
    changes the program at the end of the path.

    **Every level, not just the immediate parent**, and that is the difference between a
    check and a formality. Write access to any single directory on the path is enough to
    substitute the code that runs: an agent that owns an intermediate
    ``C:\\Program Files\\Vendor`` can rename its ``App`` child aside and recreate it with its
    own binary inside, and a parent-only probe answers "unwritable" for the new leaf it just
    created. Measured. ``launch_macos._writable_component`` probes every level of a bundle
    for exactly this reason.

    The walk stops at the protected root, which is where the guarantee comes from: the root
    itself is probed, and everything above it is off the caller's path by construction — the
    prefix test has already established that ``directory`` is inside it.

    Bounded by the path's own depth: the loop ends when ``dirname`` stops changing, so a
    malformed path cannot spin. Fails CLOSED: :func:`_directory_is_writable` answers ``True``
    for any error it cannot read as a denial, and :func:`_directory_is_changeable` for any
    owner or rights read that fails. The cost per level is one create attempt, one owner
    read and one ``AccessCheck``, and the rights are read only where the create was refused.
    A folder whose descriptor this account may not read costs one open per right instead of
    the ``AccessCheck``; on a stock install that is ``WindowsApps`` alone.
    """
    current = directory
    while True:
        if _directory_is_writable(current) or _directory_is_changeable(current):
            return current
        if fold_path(current).rstrip(os.sep) == root_folded:
            return None
        parent = os.path.dirname(current)
        if parent == current:
            # Reached the filesystem root without meeting the protected root. Should be
            # unreachable (the prefix test ran first), so treat it as unverifiable.
            return current
        current = parent


def _owned_by_current_user(path: str) -> "bool | None | _OwnerRead":
    """Whether *path*'s owner is this process's user. ``None`` when it cannot be determined.

    The durable half of :func:`_file_is_replaceable`. An owner holds ``WRITE_DAC`` implicitly,
    so "write is denied right now" says nothing about whether it will be denied a moment
    later; "someone else owns this" does, because taking ownership requires a privilege an
    ordinary agent does not have.

    Two Win32 calls, both read-only: ``GetNamedSecurityInfoW`` for the file's owner SID and
    ``GetTokenInformation(TokenUser)`` for this process's, compared with ``EqualSid``. No
    account-name lookup, which would add a domain round-trip and a localisation dependency
    for a comparison the SIDs already answer.

    The libraries are loaded HERE rather than at module scope, for the same reason ``winreg``
    is imported late: this module must import on a Linux CI runner, where ``WinDLL`` does not
    exist.

    Never raises. Answers ``None`` on any failure — a missing file, a filesystem with no
    security information, a call that errors — and the caller treats that as "assume
    replaceable", so an ownership question this code cannot answer refuses the launch.
    The one exception is a read this account is refused (``ERROR_ACCESS_DENIED``), answered
    :attr:`_OwnerRead.DENIED`: an owner holds ``READ_CONTROL`` unless the DACL replaces the
    owner's rights, so either this account does not own *path*, or what it may do as owner
    is in the DACL; :func:`_owner_refuses` leaves that to the rights question.
    """
    if not platform_compat.IS_WINDOWS:
        return None
    try:
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)  # type: ignore[attr-defined]
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        # Explicit argtypes: without them ctypes truncates a 64-bit pointer to int on x64,
        # and the comparison would then be between two meaningless values.
        advapi32.GetNamedSecurityInfoW.argtypes = [
            wintypes.LPCWSTR,
            ctypes.c_int,
            wintypes.DWORD,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        advapi32.GetNamedSecurityInfoW.restype = wintypes.DWORD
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
        advapi32.EqualSid.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        advapi32.EqualSid.restype = wintypes.BOOL
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]

        token = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(
            kernel32.GetCurrentProcess(), _TOKEN_QUERY, ctypes.byref(token)
        ):
            return None
        try:
            size = wintypes.DWORD()
            advapi32.GetTokenInformation(token, _TOKEN_USER_CLASS, None, 0, ctypes.byref(size))
            buffer = ctypes.create_string_buffer(size.value)
            if not advapi32.GetTokenInformation(
                token, _TOKEN_USER_CLASS, buffer, size.value, ctypes.byref(size)
            ):
                return None
            # TOKEN_USER is a SID_AND_ATTRIBUTES, whose first member is the SID pointer.
            my_sid = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]
            owner_sid = ctypes.c_void_p()
            descriptor = ctypes.c_void_p()
            error = advapi32.GetNamedSecurityInfoW(
                path,
                _SE_FILE_OBJECT,
                _OWNER_SECURITY_INFORMATION,
                ctypes.byref(owner_sid),
                None,
                None,
                None,
                ctypes.byref(descriptor),
            )
            if error == _ERROR_ACCESS_DENIED:
                return _OwnerRead.DENIED
            if error != 0:
                return None
            try:
                return bool(advapi32.EqualSid(owner_sid, ctypes.c_void_p(my_sid)))
            finally:
                kernel32.LocalFree(descriptor)
        finally:
            kernel32.CloseHandle(token)
    except Exception:  # noqa: BLE001 - an ownership answer we cannot get must not raise
        logger.debug("computer-use launch: could not read the owner of %s", path, exc_info=True)
        return None


def _file_is_replaceable(path: str) -> bool:
    """Whether this user can REWRITE *path* in place, or change who may.

    The second permission, and the one the directory probe cannot see: directory writability
    governs create, unlink and rename, while replacing an existing file's bytes needs write
    on the file itself. So a parent that refuses creates can still hold an executable this
    user rewrites with ``open(path, "r+b")`` (measured), and the protected-root test alone
    accepted it. The macOS sibling makes the same distinction
    (``launch_macos._any_executable_is_writable``); a target has to fail BOTH questions to be
    trusted, on either platform.

    **OWNERSHIP is checked first, and it is the decisive half.** A current write denial is not
    durable: the OWNER of a Windows object holds ``WRITE_DAC`` implicitly, so an account that
    owns a file and then denies itself write can revoke that deny ACE again with no
    privilege. Measured: ``icacls <file> /deny <me>:(WD)`` makes a write open fail and
    ``icacls <file> /remove:d <me>`` makes it succeed again, both as an ordinary user. So a
    file this user OWNS counts as replaceable whatever its ACL currently says, exactly as
    ``launch_macos._file_is_replaceable`` treats ``st_uid``. That still admits the real
    catalog: on the measured host ``System32`` binaries are owned by
    ``NT SERVICE\\TrustedInstaller`` and ``Program Files`` content by ``SYSTEM``.

    **Then the rights the file's security descriptor grants this token**
    (:func:`_change_rights_granted`): write or append data, delete, change the DACL or take
    ownership. That is ``AccessCheck``, the kernel's own evaluation, so it counts every
    group the token holds, including a group that owns the file, and it never reads the
    read-only attribute, which this account could clear. A write open could not answer
    this: it fails with the same "access denied" for a read-only file the ACL lets this
    account write, and with a sharing violation for a running program's mapped file, and
    it never tests the DACL or owner rights.

    Fails CLOSED: a file whose rights cannot be read counts as replaceable, so an
    unverifiable target is refused rather than run. Reads only, so it never changes the
    file it judges, which matters because it runs on a binary about to be ALLOWED. A file
    whose descriptor this account may not read is opened instead, once per right and with
    nothing written (:func:`_change_rights_granted`).
    """
    if _owner_refuses(path):
        return True
    # None, a check that could not run, refuses like a granted right.
    return _change_rights_granted(path, _FILE_CHANGE_RIGHTS) is not False


def _owner_refuses(path: str) -> bool:
    """Whether the owner read alone makes *path* changeable.

    True when this account owns it, or when the owner could not be determined (``None``):
    an ownership answer this code cannot obtain is not evidence that the path belongs to
    someone else. False when another account owns it, and when this account may not read
    the owner at all (:attr:`_OwnerRead.DENIED`), which leaves the answer to the rights
    the kernel grants (:func:`_change_rights_granted`).
    """
    owned = _owned_by_current_user(path)
    return owned is not False and owned is not _OwnerRead.DENIED


def _directory_is_changeable(directory: str) -> bool:
    """Whether this account can change *directory* other than by creating a file in it.

    The folder's half of :func:`_file_is_replaceable`, asked of every folder
    :func:`_first_writable_directory` walks, with the same two reads: the OWNER first
    (:func:`_owned_by_current_user`), because an owner holds ``WRITE_DAC`` whatever the
    folder's ACL says today, and then the rights its security descriptor grants this token
    (:func:`_change_rights_granted` with :data:`_DIRECTORY_CHANGE_RIGHTS`). Either answer
    that cannot be read counts as changeable, so an unverifiable folder refuses. A folder
    whose descriptor this account may not read (``WindowsApps``, for a desktop process) is
    opened once per right instead. Nothing is created, written or changed.
    """
    if _owner_refuses(directory):
        return True
    return _change_rights_granted(directory, _DIRECTORY_CHANGE_RIGHTS) is not False


def _change_rights_granted(path: str, rights: int) -> "bool | None":
    """Whether this process's token holds any of the *rights* bits on *path*.

    *path* is a file or a folder, and *rights* is :data:`_FILE_CHANGE_RIGHTS` or
    :data:`_DIRECTORY_CHANGE_RIGHTS`. ``GetNamedSecurityInfoW`` reads its owner, group and
    DACL, the process token is duplicated as an impersonation token, and ``AccessCheck``
    with ``MAXIMUM_ALLOWED`` answers every right that descriptor grants it, the owner's
    implied rights and every group in the token included. All reads: nothing is opened for
    write and nothing is changed.

    **A descriptor this account may not read is not a failure.** ``GetNamedSecurityInfoW``
    answers ``ERROR_ACCESS_DENIED`` for a folder whose DACL gives this account no
    ``READ_CONTROL``; ``C:\\Program Files\\WindowsApps`` is one for a standard user's
    desktop process (measured). The kernel then answers the same question directly:
    :func:`windows_rights_by_open.rights_granted_by_open` opens *path* once per right in
    *rights* plus :data:`_FILE_WRITE_ATTRIBUTES`, and its answer is this one. The opens
    write nothing and close every handle.

    ``None`` off Windows and on any other failure (a missing path, a descriptor read that
    fails any other way, a call that errors), which both callers count as changeable.
    Never raises.
    """
    if not platform_compat.IS_WINDOWS:
        return None
    try:
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)  # type: ignore[attr-defined]
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
        advapi32.GetNamedSecurityInfoW.argtypes = [
            wintypes.LPCWSTR,
            ctypes.c_int,
            wintypes.DWORD,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        advapi32.GetNamedSecurityInfoW.restype = wintypes.DWORD
        advapi32.OpenProcessToken.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.HANDLE),
        ]
        advapi32.OpenProcessToken.restype = wintypes.BOOL
        advapi32.DuplicateToken.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            ctypes.POINTER(wintypes.HANDLE),
        ]
        advapi32.DuplicateToken.restype = wintypes.BOOL
        advapi32.AccessCheck.argtypes = [
            ctypes.c_void_p,
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.POINTER(_GenericMapping),
            ctypes.c_void_p,
            ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.BOOL),
        ]
        advapi32.AccessCheck.restype = wintypes.BOOL
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p

        descriptor = ctypes.c_void_p()
        error = advapi32.GetNamedSecurityInfoW(
            path,
            _SE_FILE_OBJECT,
            _OWNER_SECURITY_INFORMATION | _GROUP_SECURITY_INFORMATION | _DACL_SECURITY_INFORMATION,
            None,
            None,
            None,
            None,
            ctypes.byref(descriptor),
        )
        if error == _ERROR_ACCESS_DENIED:
            return windows_rights_by_open.rights_granted_by_open(
                path, rights | _FILE_WRITE_ATTRIBUTES
            )
        if error != 0 or not descriptor.value:
            return None
        try:
            token = wintypes.HANDLE()
            if not advapi32.OpenProcessToken(
                kernel32.GetCurrentProcess(),
                _TOKEN_QUERY | _TOKEN_DUPLICATE,
                ctypes.byref(token),
            ):
                return None
            try:
                impersonation = wintypes.HANDLE()
                if not advapi32.DuplicateToken(
                    token, _SECURITY_IMPERSONATION, ctypes.byref(impersonation)
                ):
                    return None
                try:
                    mapping = _GenericMapping(*_FILE_GENERIC_MAPPING)
                    granted = wintypes.DWORD()
                    status = wintypes.BOOL()
                    size = _PRIVILEGE_SET_BYTES
                    for _attempt in range(2):
                        privileges = ctypes.create_string_buffer(size)
                        length = wintypes.DWORD(size)
                        if advapi32.AccessCheck(
                            descriptor,
                            impersonation,
                            _MAXIMUM_ALLOWED,
                            ctypes.byref(mapping),
                            privileges,
                            ctypes.byref(length),
                            ctypes.byref(granted),
                            ctypes.byref(status),
                        ):
                            # A FALSE status with MAXIMUM_ALLOWED means no right at all.
                            return bool(status.value) and bool(granted.value & rights)
                        error = ctypes.get_last_error()  # type: ignore[attr-defined]
                        if error != _ERROR_INSUFFICIENT_BUFFER or length.value <= size:
                            return None
                        size = int(length.value)
                    return None
                finally:
                    kernel32.CloseHandle(impersonation)
            finally:
                kernel32.CloseHandle(token)
        finally:
            kernel32.LocalFree(descriptor)
    except Exception:  # noqa: BLE001 - a rights answer we cannot get must not raise
        logger.debug("computer-use launch: could not check the rights on %s", path, exc_info=True)
        return None


def _directory_is_writable(directory: str) -> bool:
    """Whether this process can create a file in *directory*.

    Fails CLOSED — answers ``True`` ("assume writable", so the caller refuses) — for any
    error other than the permission denial that means "no". An unreadable or vanished
    directory is not evidence that a binary in it is trustworthy, and this predicate is
    only ever consulted to decide whether to START A PROCESS.

    **The probe removes itself, rather than being removed afterwards.** The directories
    this walks are the operator's real install trees, so a create followed by a separate
    unlink leaves a window in which a named file of ours sits in ``C:\\Program Files`` —
    measured: with the removal step withheld, the probe stays on disk, and an explicit
    unlink is best-effort besides (a failure only logs). ``FILE_FLAG_DELETE_ON_CLOSE``
    puts the removal in the kernel, which performs it when the handle closes and therefore
    also when the process is torn down, so on that path no interruption can leave litter.
    Measured on Windows: killed with the handle open, a plain probe survives and this one
    does not. The fallback path below keeps the ordinary best-effort unlink and therefore
    keeps that window — it is reached only where delete-on-close is refused, and the
    correct ANSWER matters more there than the cleanup guarantee.

    The delete-on-close create is attempted FIRST and falls back to a plain one, because
    ``DELETE`` is a separate permission from create: a directory that grants creates could
    refuse delete-on-close, and concluding "unwritable" from that would TRUST a binary
    sitting somewhere this user can write — the one wrong answer this predicate must never
    give. So the fallback keeps the ANSWER identical to a plain create everywhere, and the
    kernel-backed removal is an improvement where it is available, never a new refusal.
    (Measured across the real ``Program Files`` and ``System32`` trees on an elevated host,
    the two creates agreed everywhere; the fallback guards the case that measurement
    cannot enumerate, not one that was observed.)
    """
    probe = os.path.join(directory, _WRITE_PROBE_NAME)
    self_removing = _O_DELETE_ON_CLOSE != 0
    try:
        try:
            with open(probe, "xb", opener=_open_self_removing_probe):
                pass
        except PermissionError:
            if not self_removing:
                raise
            # Create may be permitted where delete-on-close is not; ask the plain
            # question before reporting a denial, and take back the removal.
            self_removing = False
            with open(probe, "xb"):
                pass
    except (PermissionError, FileNotFoundError, NotADirectoryError):
        # PermissionError is the answer we want: the directory refused the write.
        # The other two mean the directory is not there to write to, which is equally
        # not a place a planted binary could be.
        return False
    except FileExistsError:
        # Something already holds the probe name. Cannot conclude "unwritable" from
        # that, so fail closed.
        return True
    except OSError:
        return True
    if self_removing:
        # The handle's close already removed it; an unlink here would race that.
        return True
    try:
        os.unlink(probe)
    except OSError:
        logger.debug("computer-use launch: could not remove the write probe in %s", directory)
    return True


def _app_paths_entries() -> "list[InstalledApp]":
    """Every resolvable ``App Paths`` entry, from both hives, HKLM first.

    HKLM precedes HKCU so a machine-wide install wins a name collision: the per-user
    hive is writable, and while :func:`resolve_target` verifies whatever it returns,
    preferring the unwritable source means an agent cannot even change WHICH installed
    application a name selects.

    Never raises. A hive that will not open, a key without a default value, and a
    value naming a file that does not exist are all ordinary on a real host — an
    unreadable catalog degrades to a smaller one, never to an error inside a tool call.
    """
    reg = _winreg()
    out: list[InstalledApp] = []
    seen: set[str] = set()
    variables: "dict[str, str] | None" = None
    for hive_name, label in _APP_PATHS_HIVES:
        hive = getattr(reg, hive_name)
        try:
            root = reg.OpenKey(hive, _APP_PATHS_KEY)
        except OSError:
            logger.debug("computer-use launch: %s App Paths unavailable", label, exc_info=True)
            continue
        try:
            count = reg.QueryInfoKey(root)[0]
            for position in range(count):
                try:
                    key_name = reg.EnumKey(root, position)
                    with reg.OpenKey(hive, f"{_APP_PATHS_KEY}\\{key_name}") as sub:
                        raw, kind = reg.QueryValueEx(sub, "")
                except OSError:
                    continue
                if kind == reg.REG_EXPAND_SZ and isinstance(raw, str):
                    if variables is None:
                        variables = _app_paths_variables()
                    raw = _expand_app_path(raw, variables)
                # The value is quoted on some entries and bare on others; both are
                # the documented shape, so the quotes are stripped rather than
                # treated as a parse failure.
                executable = str(raw or "").strip().strip('"')
                if not executable or not os.path.isfile(executable):
                    continue
                folded = key_name.casefold()
                if folded in seen:
                    continue
                seen.add(folded)
                stem = key_name[: -len(_EXE_SUFFIX)] if folded.endswith(_EXE_SUFFIX) else key_name
                out.append(
                    InstalledApp(
                        key=key_name, name=stem, executable=executable, source=f"{label} App Paths"
                    )
                )
        finally:
            reg.CloseKey(root)
    return out


def installed_apps() -> "tuple[InstalledApp, ...]":
    """The OS's catalog of installed applications, unverified.

    Unverified on purpose: this is what the "which apps could I launch" answer is
    built from, and that answer is only honest if it reports what the OS said rather
    than what survived our checks. :func:`resolve_target` applies the checks at the
    point a process would actually be created.
    """
    return tuple(_app_paths_entries())


def resolve_target(query: str) -> "tuple[str, str]":
    """Resolve *query* to ``(executable, display_name)``, or raise.

    The one function that decides what may run, applying four checks in the order
    their failures are most legible:

    1. **the QUERY must not name a command interpreter.** Checked before resolution
       and separately from check 3, because those two catch different things — see
       below;
    2. **the catalog must name it** — an exact key or stem match, then a unique
       PREFIX match. A prefix hitting several applications RAISES rather than picking
       one, because launching the wrong application is not undoable;
    3. **the resolved executable must not be a command interpreter** (see
       :data:`_REFUSED_EXECUTABLES` for why that is a narrow guard rather than the
       boundary);
    4. **the executable must sit under a protected root AND be named after the key
       that found it.** This is the boundary. Together the two conditions mean an
       agent that rewrites its own writable catalog entry can still only start an
       application that is already installed system-wide under that same name.

    **Checks 1 and 3 are both needed, and a live run is what proved it.** Check 3
    inspects what the name RESOLVED to, so it cannot see a request for a shell whose
    name resolves elsewhere: asking for ``cmd`` on the measured host matched the
    unrelated ``IEDIAGCMD.EXE`` (an Internet Explorer diagnostic) and LAUNCHED it,
    passing every other check on the way. Check 1 refuses the request by what it
    asked for; check 3 refuses it by what it would run.

    **The fuzzy tier is a PREFIX rather than a substring, for the same reason.** A
    3-character fragment matching inside a 9-character name is a coincidence, not an
    intent — and the ambiguity guard cannot help, because a coincidence usually hits
    exactly one entry. A prefix is what someone typing the beginning of a name
    produces. Where that is too strict the refusal carries the near misses, so a
    model that typed ``paint`` is told about ``mspaint`` rather than being left to
    guess.

    Raises :class:`ComputerUseError` with model-facing prose in every failure case —
    the driver's ``_guarded`` seam turns it into a refusal.
    """
    wanted = (query or "").strip().casefold()
    if not wanted:
        raise NoSuchLaunchTarget()
    # (1) The QUERY, before resolution. See the docstring: a shell name that resolves
    # to something else would otherwise pass the resolved-basename check at (3).
    if wanted in _REFUSED_EXECUTABLES or f"{wanted}{_EXE_SUFFIX}" in _REFUSED_EXECUTABLES:
        raise ComputerUseError(_ERR_SHELL_TARGET.format(name=query))
    catalog = installed_apps()

    matched = [app for app in catalog if wanted in (app.key.casefold(), app.name.casefold())]
    if not matched:
        prefixed = [app for app in catalog if app.name.casefold().startswith(wanted)]
        if len(prefixed) > 1:
            names = ", ".join(sorted({app.name for app in prefixed})[:MAX_LAUNCH_SUGGESTIONS])
            raise AmbiguousLaunchTarget(names, len(prefixed))
        matched = prefixed
    if not matched:
        # No prefix match. A SUBSTRING scan supplies suggestions — never a target —
        # so a query like ``paint`` against ``mspaint`` produces a recoverable refusal
        # instead of a dead end, without loosening what may actually be launched.
        near = sorted({app.name for app in catalog if wanted in app.name.casefold()})
        raise NoSuchLaunchTarget(", ".join(near[:MAX_LAUNCH_SUGGESTIONS]))

    app = matched[0]
    # RESOLVED once, and every later step uses this rather than the raw catalog value. The
    # two differ in the last component whenever a link or an 8.3 alias is involved, and
    # verifying one string while returning the other is how the checks below stop bounding
    # what actually runs.
    try:
        real = os.path.realpath(app.executable)
    except OSError:
        raise ComputerUseError(_ERR_UNTRUSTED_ROOT.format(name=app.name)) from None
    basename = os.path.basename(real)
    # (3) What it would RUN, as opposed to what was asked for at (1).
    if basename.casefold() in _REFUSED_EXECUTABLES:
        raise ComputerUseError(_ERR_SHELL_TARGET.format(name=app.name))
    refusal = _protection_refusal(real, app.name)
    if refusal is not None:
        raise ComputerUseError(refusal)
    if basename.casefold() != app.key.casefold():
        # A catalog entry pointing somewhere other than its own name. Legitimate on
        # exactly one measured entry (Microsoft's IEDIAG.EXE -> IEDIAGCMD.EXE alias)
        # and refused anyway: an alias and a redirected entry are indistinguishable
        # from here, and the safe reading of an ambiguous signal is the strict one.
        raise ComputerUseError(_ERR_NAME_MISMATCH.format(name=app.name, actual=basename))
    # The VERIFIED path, not the raw catalog value. Returning the raw one would hand
    # ``spawn_detached`` a string whose last component was never the one checked — a link or
    # an 8.3 alias resolves elsewhere, and the whole verification then bounds a file the OS
    # will not be asked to run. ``launch_macos`` returns its verified bundle path for the
    # same reason.
    return real, app.name


def target_identity(executable: str, display: str) -> LaunchIdentity:
    """Every name the resolved target is known by, for the pre-spawn policy check.

    Windows has two spellings and they are not interchangeable for policy: a launch is
    requested by the stem (``notepad``), while the running process — and therefore every
    computer-use refusal the operator has ever read — is named by the executable
    (``notepad.exe``). An ``extra_denied_apps`` entry written against the latter matched
    nothing pre-spawn while the display name was the only thing checked, so the deny took
    effect only after the process was running.

    The basename comes from the RESOLVED path — ``realpath`` first — because that is the
    string ``resolve_target`` actually verified, and the raw catalog value can differ from
    it in the last component. Measured: an 8.3 alias (present by default on the system
    volume) lets an ``App Paths`` entry name ``…\\SOMEVE~1.EXE`` for a file whose real name
    is ``SomeVeryLongName.exe``. ``resolve_target`` accepts it, since it compares
    ``basename(realpath(...))`` against the key — but reporting the RAW basename here would
    hand the policy ``SOMEVE~1.EXE``, which the operator's ``someverylongname.exe`` rule
    does not match, and the denied application would spawn. A file symlink does the same
    where one can be created.
    """
    return LaunchIdentity(display=display, key=os.path.basename(os.path.realpath(executable)))


#: WinUser.h's ``SW_SHOWNOACTIVATE``: show the window, do not make it the active one.
#: ``subprocess`` exports ``STARTF_USESHOWWINDOW`` and ``SW_HIDE`` but no other show
#: command, so the number is spelled out here.
_SW_SHOWNOACTIVATE = 4


def _no_activate_startupinfo() -> Any:
    """A ``STARTUPINFO`` asking that the program's first window open without activation.

    ``None`` off Windows, where ``subprocess`` has no ``STARTUPINFO`` and ``Popen``
    refuses one. Typed ``Any`` for the reason :func:`_winreg` gives. Built on each call
    rather than at import, because the class does not exist on the platforms this module
    must still import on.

    What it asks for is narrower than "open behind the user's window", and each limit is
    Windows' rather than this code's:

    * Windows applies it to the program's first ``ShowWindow`` only. A window the
      program shows later, or one it brings forward itself, is not covered.
    * A launcher that hands off (a packaged app's stub, measured in
      :func:`spawn_detached`) passes nothing on: the window comes from another process.
    * A window shown without activation still opens on top of the user's. It only leaves
      the user's foreground window and keyboard focus where they were.
    """
    if not platform_compat.IS_WINDOWS:
        return None
    return subprocess.STARTUPINFO(  # type: ignore[attr-defined]
        dwFlags=subprocess.STARTF_USESHOWWINDOW,  # type: ignore[attr-defined]
        wShowWindow=_SW_SHOWNOACTIVATE,
    )


def _launch_env(base: Mapping[str, str]) -> dict[str, str]:
    """The environment a launched app gets: the desktop allowlist, never the gateway's.

    It keeps ``PATH``, ``PATHEXT`` and a ``NoDefaultCurrentDirectoryInExePath`` the
    user set (their own program lookup), the Windows system names, and drops the
    gateway's secrets and Kiro Crew's own lookup marker.
    """
    env = desktop_env.desktop_env(base, case_insensitive=True)
    for name, value in base.items():
        if name.upper() not in desktop_env.WINDOWS_LAUNCH_NAMES:
            continue
        if name.upper() == _NO_CWD_LOOKUP.upper() and value == _NO_CWD_LOOKUP_OURS:
            continue
        env[name] = value
    return env


def spawn_detached(executable: str) -> None:
    """Start *executable* with NO arguments, fully detached from the gateway.

    Detached on all three axes, each for its own reason:

    * **``creationflags``** — a new process group, so the launched application does
      not receive the console signals the gateway does. Without it, Ctrl-C in a dev
      terminal would take the operator's application down with the gateway.
    * **``stdin``/``stdout``/``stderr`` to ``DEVNULL``** — the child inherits no
      handle on the gateway's pipes. A GUI application that writes to stdout would
      otherwise fill a pipe nobody drains and block, and it would keep the gateway's
      handles alive after it exits.
    * **``cwd`` at the executable's own directory** — never the gateway's. The
      gateway's CWD is the repo checkout under a dev run, and an application that
      writes a file relative to its CWD would drop it there.

    And ``startupinfo`` asks for its first window without activation
    (:func:`_no_activate_startupinfo`), so a launch does not take the user's foreground
    window and keyboard focus by its own request.

    The return is deliberately ``None``: the launched process is NOT tracked, and the
    caller must not read its exit status as the outcome. A packaged-app launcher
    exits immediately and hands off (measured: ``rc=1`` while the application went on
    to open a window 9.9s later), so a launch is confirmed by finding the WINDOW.

    Raises ``OSError`` — the caller turns it into a refusal naming the app.
    """
    subprocess.Popen(  # noqa: S603 - argv is exactly [executable], verified by resolve_target
        [executable],
        cwd=os.path.dirname(executable) or None,
        env=_launch_env(os.environ),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP,
        startupinfo=_no_activate_startupinfo(),
        close_fds=True,
    )


__all__ = [
    "VERDICT_CHANGEABLE",
    "VERDICT_OUTSIDE_ROOTS",
    "InstalledApp",
    "ProgramVerdict",
    "installed_apps",
    "installed_program_verdict",
    "resolve_target",
    "spawn_detached",
    "target_identity",
]
