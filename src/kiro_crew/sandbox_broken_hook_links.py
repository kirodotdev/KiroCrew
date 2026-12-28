"""Candidate seals for broken hook symlinks that stop at an absent name."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable


def _broken_hook_link_seals(
    names: list[str],
    sealed: list[str],
    folder_sealable: Callable[[str], bool] | None,
    work_folders: tuple[str, ...] = (),
    owner_uid: int | None = None,
) -> tuple[list[tuple[str, str]], list[str]]:
    """Find candidate seals for a hook link that stops at an absent name.

    *names* are the first missing names where a hooks-folder link's kernel lookup
    stops, collected separately by ``_linked_kiro_hook_files``; *sealed* are the folders
    already sealed whole. Such a hook cannot load (``gate.sh ->
    ~/dotfiles/missing/../gate.sh`` with no ``missing``, or a link to a file that is
    gone). Creating the missing final file, or creating a missing intermediate as a
    folder so lookup can continue, can make the hook load. Returns ``(candidates,
    absent)``. *absent* is every such name, for Seatbelt to deny creating (pass
    *folder_sealable* ``None`` there). On Linux each candidate is the absent name and
    the resolved existing folder that would hold it. The namespace plan decides whether
    to seal it after every mount is known. A folder is not a candidate when
    *folder_sealable* rejects it, it holds one of *work_folders* or a per-user tool
    folder, or the caller cannot rename it. *owner_uid* decides the sticky-folder case:
    in a folder such as ``/tmp`` only the owner of the folder or of the sticky folder can
    rename it. The hook is already broken, so the folder seal is needed only until the
    person fixes or removes the link.
    """
    from kiro_crew import sandbox_seals

    def inside(name: str, folder: str) -> bool:
        return os.path.commonpath([folder, name]) == folder

    def renameable(folder: str) -> bool:
        try:
            folder_stat, parent_stat = os.stat(folder), os.stat(os.path.dirname(folder))
        except OSError:
            return False
        uid = -1 if owner_uid is None else owner_uid
        sticky = parent_stat.st_mode & stat.S_ISVTX
        return not sticky or uid in (folder_stat.st_uid, parent_stat.st_uid)

    absent = [name for name in dict.fromkeys(names) if not os.path.lexists(name)]
    if not absent:
        return [], []
    if folder_sealable is None:
        for name in absent:
            sandbox_seals._warn_link_once(
                "a hook link stops at %s, a name that is not there, so the hook cannot load; "
                "the sandbox denies creating it",
                name,
            )
        return [], absent

    candidates: list[tuple[str, str]] = []
    candidate_folders: dict[str, bool] = {}
    # The folder is wherever the first missing name sits, not one the person linked, so
    # one holding a folder the spawn works in, or a per-user tool folder every session
    # writes (``~/.config``, ``~/.cache``), stays open. All compared resolved.
    kept: list[str] | None = None

    def holds_kept(folder: str) -> bool:
        nonlocal kept
        if kept is None:
            home = str(Path.home())
            xdg = {
                "CONFIG": ".config",
                "CACHE": ".cache",
                "DATA": ".local/share",
                "STATE": ".local/state",
            }
            tool_folders = [os.path.join(home, default) for default in xdg.values()]
            for kind in xdg:
                override = os.environ.get(f"XDG_{kind}_HOME", "")
                if os.path.isabs(override):
                    tool_folders.append(override)
            kept = [os.path.realpath(f) for f in (*work_folders, *tool_folders) if f]
        return any(inside(k, folder) for k in kept)

    for name in absent:
        folder = os.path.dirname(name)
        while not os.path.lexists(folder) and folder != os.path.dirname(folder):
            folder = os.path.dirname(folder)
        folder = os.path.realpath(folder)
        if any(inside(folder, s) for s in sealed):
            continue
        sealable = candidate_folders.get(folder)
        if sealable is None:
            sealable = (
                os.path.isdir(folder)
                and folder_sealable(folder)
                and renameable(folder)
                and not holds_kept(folder)
            )
            candidate_folders[folder] = sealable
        if not sealable:
            sandbox_seals._warn_link_once(
                "a hook link stops at %s, a name that is not there; %s, the folder that would "
                "hold it, holds a hooks folder, the crew data home, a folder this session "
                "works in or a per-user tool folder, or is a shared system folder, so "
                "Kiro Crew does not seal that folder; whether the name can be created is "
                "left to the folder's permissions and other sandbox rules",
                name,
                folder,
            )
            continue
        candidates.append((name, folder))
    return candidates, absent
