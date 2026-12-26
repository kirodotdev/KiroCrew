"""The refusal every test helper that writes calls first.

``conftest.py`` keeps a test off the developer's own data home, but only in a run that loads
it. A helper can also be imported by a file outside the checkout, a ``--noconftest`` run or
a plain script, where ``config.json`` is the live one. So such a helper calls
:func:`refuse_real_home` before it writes.

A helper may write only strictly inside a permitted root: the system temp folder, asked at
each call, ``$KIROCREW_SCRATCH``, or a folder the test run registered with :func:`register`.
Paths and roots are resolved before they are compared, so a link that leads out is caught.
Module-level imports are stdlib only.

Scope: this stops a mistaken write, not a deliberate bypass. A file swapped between the
check and the write is out of scope, a hard link inside a temporary folder to a live file
is not detected, and a data home someone keeps inside a permitted root counts as temporary.
"""

from __future__ import annotations

import os
import pathlib
import tempfile

_REGISTERED: list[pathlib.Path] = []


def register(folder: pathlib.Path) -> pathlib.Path:
    """Permit writes inside *folder*, resolved now, for the rest of this process; return it."""
    _REGISTERED.append(pathlib.Path(folder).resolve())
    return folder


def _account_profile() -> str:
    """The profile folder Windows keeps for this account, whatever ``USERPROFILE`` says; empty
    when it cannot be read, or off Windows."""
    try:
        import ctypes
        from ctypes import wintypes

        kernel32, advapi32, userenv = map(ctypes.WinDLL, ("kernel32", "advapi32", "userenv"))
    except (ImportError, AttributeError, OSError):
        return ""
    handle, dword_out = wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)
    kernel32.GetCurrentProcess.restype = handle
    kernel32.CloseHandle.argtypes = [handle]
    advapi32.OpenProcessToken.argtypes = [handle, wintypes.DWORD, ctypes.POINTER(handle)]
    userenv.GetUserProfileDirectoryW.argtypes = [handle, wintypes.LPWSTR, dword_out]
    token, token_query = handle(), 0x0008
    process = handle(kernel32.GetCurrentProcess())
    if not advapi32.OpenProcessToken(process, token_query, ctypes.byref(token)):
        return ""
    try:
        size = wintypes.DWORD(32768)
        folder = ctypes.create_unicode_buffer(size.value)
        found = userenv.GetUserProfileDirectoryW(token, folder, ctypes.byref(size))
        return folder.value if found else ""
    finally:
        kernel32.CloseHandle(token)


def _windows_homes() -> tuple[list[pathlib.Path], list[pathlib.Path]]:
    """The account's own homes, then those and ``USERPROFILE``; one unset or naming a root is
    left out. The account's are ``HOMEDRIVE`` + ``HOMEPATH`` and :func:`_account_profile`;
    ``USERPROFILE``, which a run may have moved, stands in when neither names a folder."""

    def usable(*named: str) -> list[pathlib.Path]:
        return [home.absolute() for home in map(pathlib.Path, named) if home.parent != home]

    env = os.environ
    mapped = env.get("HOMEDRIVE", "") + env.get("HOMEPATH", "")
    account, profile = usable(mapped, _account_profile()), usable(env.get("USERPROFILE", ""))
    return account or profile, account + profile


#: Read once, before a test moves the profile into a registered folder such as basetemp.
_WINDOWS_ACCOUNT, _WINDOWS_HOMES = _windows_homes()


def _data_homes() -> list[pathlib.Path]:
    """The data home as resolved now, and the one ``config_dir()`` memoised and may return.

    ``peek_data_home()`` only reads, where ``config_dir()`` creates the home it resolves.
    """
    from kiro_crew.config import paths

    memo = paths._config_dir_memo
    key = (os.environ.get("KIROCREW_HOME"), paths._resolved_home)
    return [paths.peek_data_home(), *([memo[2]] if memo and memo[:2] == key else [])]


def _no_permission(temp: bool = False) -> set[pathlib.Path] | None:
    """Resolved folders that permit nothing: a home and its ``.kiro``, ``.kiro/crew`` and
    shared ``.kiro/crew/scratch`` folders, every parent of the account's own home, the
    ``$KIROCREW_HOME`` data home and its ``scratch`` folder, and ``$KIROCREW_SCRATCH_ROOT``.
    Without ``pwd`` (Windows) :data:`_WINDOWS_HOMES` names the account's home; when it is
    empty, ``None`` says that only the system temp folder (*temp*) may permit."""
    homes = []
    try:
        homes.append(pathlib.Path.home())
    except RuntimeError:  # no home can be determined
        pass
    refused: set[pathlib.Path] = set()
    try:
        import pwd

        account = pathlib.Path(pwd.getpwuid(os.getuid()).pw_dir)
        homes.append(account)
        refused.update(account.resolve().parents)
    except ImportError:
        if not (_WINDOWS_HOMES or temp):
            return None
        homes.extend(_WINDOWS_HOMES)
        # A bare script may start with USERPROFILE moved into the temp folder.
        for account in _WINDOWS_ACCOUNT if temp else _WINDOWS_HOMES:
            refused.update(account.resolve().parents)
    except (KeyError, OSError):
        pass
    for home in homes:
        for leaf in ("", ".kiro", ".kiro/crew", ".kiro/crew/scratch"):
            refused.add((home / leaf).resolve())
    for data_home in _data_homes():
        refused.update((data_home.resolve(), (data_home / "scratch").resolve()))
    for name, leaf in (
        ("KIROCREW_HOME", ""),
        ("KIROCREW_HOME", "scratch"),
        ("KIROCREW_SCRATCH_ROOT", ""),
    ):
        if moved := os.environ.get(name):
            refused.add((pathlib.Path(moved).expanduser() / leaf).resolve())
    return refused


def _permitting(value: str | os.PathLike[str] | None, temp: bool = False) -> pathlib.Path | None:
    """*value* resolved, or ``None`` when it is unset, not absolute, a file system root or
    refused. A relative value would follow the current folder."""
    if not value or not pathlib.Path(value).is_absolute():
        return None
    try:
        root = pathlib.Path(value).resolve()
    except (OSError, RuntimeError):
        return None
    refused = _no_permission(temp)
    return None if root.parent == root or refused is None or root in refused else root


def permitted_roots() -> tuple[pathlib.Path, ...]:
    """The resolved folders a test helper may write inside, asked now. A registered folder
    counts only while it still resolves to itself, not once it is replaced by a link."""
    registered = (root if _permitting(root) == root else None for root in _REGISTERED)
    scratch = _permitting(os.environ.get("KIROCREW_SCRATCH"))
    roots = (_permitting(tempfile.gettempdir(), temp=True), scratch, *registered)
    return tuple(root for root in roots if root is not None)


def config_save_paths() -> tuple[pathlib.Path, ...]:
    """What a config save writes: each folder of :func:`_data_homes`, its config files and
    the backup a load that migrates the config makes."""
    leaves = ("", "config.json", "config.json.bak", "config.local.json")
    return tuple(home / leaf for home in _data_homes() for leaf in leaves)


def _inside(target: pathlib.Path, roots: tuple[pathlib.Path, ...]) -> bool:
    """Whether *target* resolves strictly inside one of *roots*; no when it cannot be resolved."""
    try:
        resolved = pathlib.Path(target).absolute().resolve()
    except (OSError, RuntimeError):  # RuntimeError: a link loop on older Pythons
        return False
    return any(root in resolved.parents for root in roots)


def refuse_real_home(*written: pathlib.Path) -> None:
    """Raise unless every path is strictly inside a permitted root (:func:`permitted_roots`).

    Pass every file or folder the helper writes; with no argument it judges a config save
    (:func:`config_save_paths`). A path that cannot be resolved is refused.
    """
    roots = permitted_roots()
    for target in written or config_save_paths():
        if not _inside(target, roots):
            raise RuntimeError(
                f"a test helper is about to write to {target}, outside the temp folder, "
                "$KIROCREW_SCRATCH and every registered test folder. Point HOME, "
                "KIROCREW_HOME and KIRO_HOME at temporary folders, or register the folder "
                "with real_data_home.register()."
            )


def refuse_outside_root(root: pathlib.Path, *written: pathlib.Path) -> None:
    """For a script that writes under a *root* its caller names: raise unless ``HOME`` and
    ``KIROCREW_HOME``, every path in *written* and what a config save writes resolve strictly
    inside *root*, and *root* is no real home and no parent of the account's.

    On Windows a run moves ``USERPROFILE`` into its root, so it does not name the account's
    home here (:func:`_windows_homes`), as it does not for the temp folder.
    """
    root = pathlib.Path(root).resolve()
    for name in ("HOME", "KIROCREW_HOME"):
        value = os.environ.get(name)
        if not value or not _inside(pathlib.Path(value), (root,)):
            raise RuntimeError(f"{name} ({value or 'unset'}) is not inside the root {root}")
    if _permitting(root, temp=True) is None:
        raise RuntimeError(f"the root {root} is a real home or holds one; name a new folder")
    for target in (*config_save_paths(), *written):
        if not _inside(target, (root,)):
            raise RuntimeError(f"{target} leads outside the root {root}")
