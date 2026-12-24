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


def _windows_homes() -> list[pathlib.Path]:
    """``HOMEDRIVE`` + ``HOMEPATH``, then ``USERPROFILE``; one unset or naming a root is left out."""
    env = os.environ
    named = env.get("HOMEDRIVE", "") + env.get("HOMEPATH", ""), env.get("USERPROFILE", "")
    return [home.absolute() for home in map(pathlib.Path, named) if home.parent != home]


#: Read once, before a test moves the profile into a registered folder such as basetemp.
_WINDOWS_HOMES = _windows_homes()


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
        for account in _WINDOWS_HOMES[:1] if temp else _WINDOWS_HOMES:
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


def refuse_real_home(*written: pathlib.Path) -> None:
    """Raise unless every path is strictly inside a permitted root (:func:`permitted_roots`).

    Pass every file or folder the helper writes; with no argument it judges a config save
    (:func:`config_save_paths`). A path that cannot be resolved is refused.
    """
    roots = permitted_roots()
    for target in written or config_save_paths():
        try:
            resolved = pathlib.Path(target).absolute().resolve()
        except (OSError, RuntimeError):  # RuntimeError: a link loop on older Pythons
            resolved = None
        if resolved is None or not any(root in resolved.parents for root in roots):
            raise RuntimeError(
                f"a test helper is about to write to {target}, outside the temp folder, "
                "$KIROCREW_SCRATCH and every registered test folder. Point HOME, "
                "KIROCREW_HOME and KIRO_HOME at temporary folders, or register the folder "
                "with real_data_home.register()."
            )
