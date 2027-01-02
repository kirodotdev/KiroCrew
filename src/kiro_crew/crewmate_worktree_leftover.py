# SPDX-License-Identifier: Apache-2.0
"""What a failed ``git worktree remove`` left of a Bot or run worktree, and its removal.

git's ``remove_worktree`` deletes the tree first and drops the registration even
when that delete failed (on Windows, a file another process holds open), so the
folder can stay with no registration. Whether its ``.git`` file stays too depends
on the order git met the entries in. A worktree made again at that path is then
refused. :func:`clear_half_removed` removes what is left, and only in that state.

The folder sits in the agent-writable workspace, so :func:`clear_half_removed`
never walks it by name: on a platform that cannot pin a tree walk (Windows) only
the folder itself is removed, by ``os.rmdir`` once git has emptied it, and a
folder that still holds anything is reported as partly removed. A Bot's or an
isolated run's such folder is recorded as it stood before its removal was checked
(:func:`record_half_removed`), and the Bot or run id made again at that
path empties it by name only through the worktree route's receipt check, each
entry matched against the record before it goes (:func:`reclaim`).
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any

from kiro_crew.jsonl_util import open_regular_nofollow

logger = logging.getLogger(__name__)

#: Why a worktree stays whose folder ``git worktree remove`` left behind unregistered.
PARTLY_REMOVED = "partly removed by git, which has dropped its registration"
#: Why it stays when the folder at its path is not the one git started on.
FOREIGN = "partly removed by git, and another folder now stands at its path"

#: Largest ``.git`` file read; git writes one ``gitdir:`` line.
_MAX_GIT_FILE_BYTES = 64 * 1024

#: The ``branch`` of a receipt :func:`record_half_removed` writes. A Bot's worktree
#: path comes from the Bot's name and a run's from its run id, not from a branch, and
#: no branch name holds a
#: space, so the worktree route never takes such a receipt for one of its own.
_RECEIPT_BRANCH = "bot worktree"


def folder_identity(dest: str) -> Any:
    """The identity of the folder *dest* that :func:`clear_half_removed` checks.

    ``None`` when it cannot be read, or when *dest* has no live ``.git`` before git
    runs, so that :func:`clear_half_removed` touches only a folder git itself unlinked.
    """
    from kiro_crew.dashboard.handlers import worktree_leftovers as leftovers

    try:
        return None if _git_link_is_dead(dest) else leftovers.dir_identity(dest)
    except OSError:
        return None


def folder_entries(dest: str) -> list | None:
    """The entries under *dest* that :func:`record_half_removed` may record, or ``None``.

    Read before the removal is checked, so nothing saved after the check is ever
    recorded (:func:`worktree_leftovers.snapshot_tree`, which never raises).
    """
    from kiro_crew.dashboard.handlers import worktree_leftovers as leftovers

    return leftovers.snapshot_tree(dest)


def _git_link_is_dead(dest: str) -> bool:
    """Whether *dest* has no ``.git``, or a ``.git`` file whose ``gitdir:`` folder is gone.

    Anything else (a ``.git`` folder, a link, a file that cannot be read or does not
    name a ``gitdir:``) answers ``False``, and the caller keeps the worktree.
    """
    dotgit = os.path.join(dest, ".git")
    if not os.path.lexists(dotgit):
        return True
    try:
        with open_regular_nofollow(dotgit, max_bytes=_MAX_GIT_FILE_BYTES) as fh:
            text = fh.read().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    first = text.strip().splitlines()[0] if text.strip() else ""
    if not first.startswith("gitdir:"):
        return False
    target = first[len("gitdir:") :].strip()
    return bool(target) and not os.path.lexists(os.path.join(dest, target))


def clear_half_removed(wt, repo: str, dest: str, identity: Any) -> str | None:
    """After a failed ``git worktree remove`` of *dest*, remove what git left.

    Acts only when git does not register *dest* (by its own path or its real
    path), the folder's ``.git`` is gone or names a ``gitdir:`` folder that is gone
    (:func:`_git_link_is_dead`), and *dest* is still the folder of *identity*, read
    before git ran. Where a tree walk can be pinned, the rest goes through
    :func:`worktree_leftovers.remove_leftover`, which follows no link; elsewhere
    (Windows) only :func:`_rmdir_if_same` runs.

    ``None``: not in that state (a removal git refused before deleting anything),
    so nothing is touched. ``""``: what git left is gone. Any other string: the
    folder stays, and this is why (:data:`PARTLY_REMOVED` or :data:`FOREIGN`).
    Never raises.
    """
    from kiro_crew import pinned_fs
    from kiro_crew.dashboard.handlers import worktree_leftovers as leftovers

    try:
        if identity is None or not _git_link_is_dead(dest):
            return None
        trees = wt._worktree_branches(repo)
        if trees is None:
            return None
        forms = {wt._norm_path(dest), wt._norm_path(os.path.realpath(dest))}
        if not forms.isdisjoint(trees):
            return None
    except Exception:  # noqa: BLE001 - could not tell: kept as git left it
        logger.warning("Worktree %s: its registration could not be read", dest, exc_info=True)
        return None
    if not pinned_fs.supports_pinned_tree_walk():
        return _rmdir_if_same(dest, identity)
    try:
        outcome = leftovers.remove_leftover(dest, identity)
    except Exception:  # noqa: BLE001 - the caller keeps it either way
        logger.warning("Worktree %s: what git left could not be removed", dest, exc_info=True)
        return PARTLY_REMOVED
    if outcome == "gone":
        return ""
    return FOREIGN if outcome == "foreign" else PARTLY_REMOVED


def _rmdir_if_same(dest: str, identity: Any) -> str:
    """Remove *dest* by ``os.rmdir`` only, while it is still the folder of *identity*.

    No walk by name: ``os.rmdir`` takes only an empty folder and follows no link,
    so a folder that still holds anything is kept. Answers as
    :func:`clear_half_removed` does, never ``None``.
    """
    from kiro_crew.dashboard.handlers import worktree_leftovers as leftovers

    try:
        if not os.path.lexists(dest):
            return ""
        if leftovers.dir_identity(dest) != identity:
            return FOREIGN
        os.rmdir(dest)
    except OSError:
        return PARTLY_REMOVED
    return ""


def record_half_removed(repo: str, dest: str, identity: Any, entries: list | None) -> None:
    """Record the folder *dest* that :func:`clear_half_removed` kept as partly removed.

    The receipt goes to the crew-home leaf every sandbox seals read-only, where the
    worktree route records its own leftovers
    (:func:`worktree_leftovers.write_receipt`): the folder's *identity*, read before
    git ran, and *entries*, read before the removal was checked
    (:func:`folder_entries`). ``None`` entries record nothing.
    """
    from kiro_crew.dashboard.handlers import worktree_leftovers as leftovers

    if entries is None:
        logger.warning(
            "Worktree %s unrecorded: its contents could not be listed, or it holds "
            "more than %d entries",
            dest,
            leftovers.SNAPSHOT_MAX_ENTRIES,
        )
        return
    leftovers.write_receipt(repo, _RECEIPT_BRANCH, dest, identity, now=time.time(), entries=entries)


def reclaim(wt, repo: str, dest: str) -> bool:
    """Whether the folder at *dest*, which git does not register, is now removed.

    Only a folder a :func:`record_half_removed` receipt names goes, while its
    identity and every entry in it still match that receipt, as the worktree
    route's own retry removes its leftover (:func:`worktree._reclaim`): on Windows
    by name under a handle that keeps the folder from being renamed, each entry
    checked against the receipt first and a link or junction removed as itself
    (:func:`worktree_leftovers.remove_leftover` names what that walk leaves open).
    ``False``: nothing vouched for the folder, it changed since, or a file in it
    is still held.
    """
    return bool(wt._reclaim(repo, _RECEIPT_BRANCH, dest)[0] == "gone")
