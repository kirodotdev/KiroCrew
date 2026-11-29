"""The receipt a failed worktree create leaves for the tree it could not delete.

``POST /api/worktree/create`` (:mod:`.worktree`) claims its destination with an
atomic ``mkdir`` and, when ``git worktree add`` then fails, deletes that
directory. On Windows a file in the new tree held open without delete sharing (a
scanner, the search indexer) refuses the delete and its retry, so the tree stays
while the branch and the registration are gone: nothing proves the folder was
the route's own, and every later create for the same branch would refuse the
derived path as someone else's directory.

The proof that survives the request lives HERE, in a crew-home leaf every sandbox
seals read-only (``worktree-leftovers``, a direct child pre-created at gateway
start and fenced on the file-tool floor, the shape ``host-exec-grants`` uses): not
in the tree, which holds whatever the failed checkout wrote, so a repository
could commit any file the route might look for; and not in an ordinary data-home
file, which a sandboxed agent can write, so a prompt-injected agent could forge
one naming the user's own directory. A receipt binds root, branch and
destination to the identity the directory had when this request's ``mkdir`` made
it (device, inode, birth time), and the removal it authorizes runs against a
descriptor on the directory whose identity was checked.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import logging
import os
import stat
import time
from pathlib import Path
from typing import Literal

from kiro_crew import platform_compat
from kiro_crew.atomic_write import atomic_write
from kiro_crew.config.paths import config_dir

logger = logging.getLogger(__name__)


def _norm_path(path: str) -> str:
    """Normalized, case-folded form, as :func:`.worktree._norm_path` compares paths."""
    return os.path.normcase(os.path.normpath(path))


#: Where :func:`write_receipt` records a destination the cleanup could not
#: delete: a top-level crew-home leaf sealed read-only in every sandbox
#: (``sandbox_leaves._CREW_READONLY_LEAVES``), pre-created and no-follow
#: (``sandbox_precreate``) and write-fenced on the file-tool floor
#: (``security.paths_lists``), so only the unsandboxed gateway writes it. One
#: file per (root, dest), named by their hash, holding the branch it was for:
#: ``_dir_slug`` maps several branches to one destination, and a receipt is
#: about the directory at that path, so a create for any branch that finds the
#: path free clears it.
RECEIPTS_DIR = "worktree-leftovers"

#: How long a receipt stays good. A leftover a user has not cleared in a week is
#: not what the next create is about, and the bound keeps a receipt whose
#: directory was removed and recreated behind this route's back (so neither drop
#: ran) from vouching for a later directory the filesystem handed the same inode
#: number. Past it the receipt is dropped and the plain 409 stands.
RECEIPT_MAX_AGE_S = 7 * 24 * 3600

#: What a receipt pins the directory by: device, inode and birth time. The birth
#: time is what tells a directory recreated under a reused inode number from the
#: one the failed create made, so a filesystem that reports none (``None`` here)
#: gets no receipt and keeps the plain 409 (:func:`platform_compat.birth_time`:
#: ``st_birthtime`` on Windows and macOS, ``statx`` on Linux). Device and inode
#: alone still anchor the cleanup's own delete, which runs in the same request.
DirIdentity = tuple[int, int, float | None]

#: What :func:`receipt_verdict` says about a receipt, and what
#: :func:`remove_leftover` says about the directory it was asked to remove.
Verdict = Literal["ours", "other", "stale"]
Outcome = Literal["gone", "held", "foreign", "touched"]


def stat_identity(
    info: os.stat_result, *, path: str | None = None, fd: int | None = None
) -> DirIdentity | None:
    """The identity a receipt records for the directory ``info`` describes, or None.

    None for anything that is not a directory of its own: a link, and on Windows
    a reparse point that stands for another name (a junction reports as a
    directory there). A cloud-files or dedup directory holds its own contents and
    counts, since a repository under a synced folder is where the held file the
    route recovers from is likeliest. A filesystem with no birth time answers one
    with ``None`` in its place. *path* or *fd* names the directory again for the
    Linux birth-time read; *fd* is the descriptor ``info`` came from.
    """
    if not stat.S_ISDIR(info.st_mode) or platform_compat.lstat_is_name_surrogate(info):
        return None
    return (info.st_dev, info.st_ino, birth_time(info, path=path, dir_fd=fd))


def birth_time(
    info: os.stat_result, *, path: str | None = None, dir_fd: int | None = None
) -> float | None:
    """:func:`platform_compat.birth_time`, the seam the tests pin a birth time through."""
    return platform_compat.birth_time(info, path=path, dir_fd=dir_fd)


def dir_identity(dest: str) -> DirIdentity | None:
    """The identity of the directory at ``dest`` itself, or None.

    None when nothing is there or what is there is not a directory of its own (a
    file, a link, a Windows reparse point standing for another name). The
    directory is opened without following a link (:func:`pin_directory`) and
    device, inode and birth time are all read through that one descriptor, so
    they describe one object even while the name is being swapped under it. Any
    other ``OSError`` (a permission or sharing refusal, an ancestor that cannot
    be read) propagates: "could not look" is not "not ours", and a caller that
    read it so would drop a receipt it still needs.
    """
    try:
        fd = platform_compat.pin_directory(dest, links_only=True)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.EMLINK):  # a symlink, under O_NOFOLLOW
            return None
        raise
    try:
        return stat_identity(os.fstat(fd), fd=fd)
    finally:
        os.close(fd)


def remove_leftover(dest: str, identity: DirIdentity, *, recorded: Rows | None = None) -> Outcome:
    """Remove the recorded leftover at ``dest``: ``"gone"``, ``"held"``, ``"foreign"``
    or ``"touched"``.

    The identity is re-read through a descriptor on the directory itself and the
    removal of the directory itself never trusts a second resolution of the name,
    so a directory swapped in after the check is ``"foreign"`` and untouched. On
    POSIX the whole tree goes by descriptor (:func:`pinned_fs.remove_tree_pinned`
    with the identity as its ``approve`` question). On Windows a tree cannot be
    walked by descriptor: the directory is held open without delete sharing
    (:func:`pin_directory`), which keeps it and every directory above it from
    being renamed or replaced while its entries are removed BY NAME under it
    (:func:`platform_compat.rmtree_force`, which unlinks a link or junction it
    meets rather than entering it), and the directory itself goes last, once the
    handle is released, by ``rmdir``, which removes nothing but an empty
    directory. What that leaves open on Windows is the walk below the root: a
    subdirectory swapped for a junction between the walk's own check and its
    descent is entered. That needs a writer inside the tree racing this
    gateway, with the same access the gateway has, so it gains nothing it could
    not delete itself; it is the exposure every Windows tree removal in this
    code base carries, and it is named here rather than closed.

    ``"held"`` is a tree the OS still refuses to empty (a file in it open without
    delete sharing), or a root the walk had to leave under a staging name; the
    caller answers for it and keeps the receipt.

    *recorded*, when given, is the receipt's snapshot (:func:`recorded_rows`),
    and the tree is compared with it once more at the last moment: on POSIX in
    the walk's ``approve`` question, where every entry the scan is about to
    remove must be a recorded one of the same kind and inode and the tree must
    still read as the snapshot (:func:`tree_differs`); on Windows, which removes
    by name, by that same reading just before the removal. Anything else is
    ``"touched"`` and nothing is removed, so a file saved, replaced or edited in
    the moment between the caller's comparison and the removal is not taken with
    the tree. What stays open, named rather than closed: on Windows the moment
    between this reading and the unlink, since no descriptor pins what is
    removed there; on POSIX an edit saved IN PLACE (same inode) into a recorded
    file while the walk is already unlinking, since the walk removes by device
    and inode and a per-entry re-read would belong to :mod:`pinned_fs`. A save
    by rename gets a new inode and is refused.
    """
    from kiro_crew import pinned_fs

    def _scan_matches(tree: pinned_fs.PinnedTree) -> bool:
        assert recorded is not None
        for kinds, keyed in (("du", tree.dirs), ("fo", tree.files), ("l", tree.links)):
            for key, ino in keyed.items():
                row = recorded.get(os.path.join(*key))
                if row is None or row[1] not in kinds or row[4] != ino:
                    return False
        return True

    def _still_ours() -> Outcome:
        if not os.path.lexists(dest):
            return "gone"  # removed under us (by hand, say): the path is free
        try:
            return "held" if dir_identity(dest) == identity else "foreign"
        except OSError:
            return "held"  # could not look: keep the receipt for the next retry

    if pinned_fs.supports_pinned_tree_walk():

        def _approve(root_fd: int, tree: pinned_fs.PinnedTree) -> str | None:
            if stat_identity(os.fstat(root_fd), fd=root_fd) != identity:
                return "foreign"
            if recorded is None:
                return None
            return None if _scan_matches(tree) and not tree_differs(dest, recorded) else "touched"

        # The walk wants a resolved path, so the PARENT is resolved; the final
        # component is left as written and opened with ``O_NOFOLLOW``, so a link
        # planted at the destination is refused rather than followed to its
        # target, however well that target's identity matches.
        resolved = os.path.join(os.path.realpath(os.path.dirname(dest)), os.path.basename(dest))
        try:
            result = pinned_fs.remove_tree_pinned(
                resolved, what="leftover worktree", approve=_approve, refusal=OSError
            )
        except OSError:
            return _still_ours()
        if result.removed:
            return "gone"
        if result.staged_name:
            # The emptied root survived under its staging name, so the path is
            # free but the leftover is not gone: keep the receipt and say so,
            # rather than report a clean removal over a tree that is still there.
            logger.warning(
                "leftover worktree %s could not be removed and its root was left as %s",
                dest,
                result.staged_name,
            )
            return "held"
        # Anything the walk left standing is re-read by identity: a tree whose root
        # stopped matching mid-way is someone else's now, not a held leftover.
        if result.reason == "foreign":
            return "foreign"
        if result.reason == "touched":
            return "touched"
        return _still_ours()

    try:
        fd = platform_compat.pin_directory(dest, links_only=True)
    except OSError:
        return _still_ours()
    try:
        if stat_identity(os.fstat(fd), fd=fd) != identity:
            return "foreign"
        if recorded is not None:
            if snapshot_tree(dest) is None:
                return "held"  # could not read it now: keep the receipt for the next retry
            if tree_differs(dest, recorded):
                return "touched"
        platform_compat.rmtree_force(dest, failures=[])
    finally:
        os.close(fd)
    try:
        os.rmdir(dest)
    except OSError:
        return _still_ours()
    return "gone"


def receipt_path(root: str, dest: str) -> Path:
    key = hashlib.sha256(
        "\0".join((_norm_path(root), _norm_path(dest))).encode("utf-8")
    ).hexdigest()
    return config_dir() / RECEIPTS_DIR / f"{key}.json"


def write_receipt(root: str, branch: str, dest: str, made: DirIdentity, *, now: float) -> None:
    """Record that this route's failed create left ``dest`` behind.

    On Windows a file in the new tree held open without delete sharing (a scanner,
    the search indexer) refuses the delete and its retry, so the tree stays while
    the branch and the registration are gone. The receipt is what lets
    :func:`.worktree._reclaim_leftover` try the delete again on the next request
    instead of refusing the derived path for good.

    ``made`` is the identity the directory had when the request's ``mkdir`` made
    it. Without a birth time in it no receipt is written: a later directory under
    a reused inode number could pass for this one. The receipt is not written
    when the directory at ``dest`` is seen to be another one (swapped in after
    the refused delete: someone else's, and the next retry must not be handed a
    delete of it). A directory that cannot be looked at right now (a sharing or
    permission refusal, the very thing that held the delete) is still recorded:
    the receipt names ``made``, nothing else, and every delete it authorizes
    re-reads the live identity against it first, so recording cannot reach a
    directory it does not name, while not recording brings the permanent 409
    back.
    """
    if made[2] is None:
        logger.info(
            "worktree cleanup left %s for branch %s unrecorded: this filesystem reports "
            "no birth time",
            dest,
            branch,
        )
        return
    try:
        still_made = dir_identity(dest) == made
    except OSError:
        still_made = True  # could not look: the receipt names ``made``, so it is safe
    if not still_made:
        logger.warning(
            "worktree cleanup left %s for branch %s unrecorded: the directory there is "
            "not the one this request made",
            dest,
            branch,
        )
        return
    entries = snapshot_tree(dest)
    if entries is None:
        logger.warning(
            "worktree cleanup left %s for branch %s unrecorded: its contents could not be "
            "listed, or it holds more than %d entries",
            dest,
            branch,
            SNAPSHOT_MAX_ENTRIES,
        )
        return
    receipt = {
        "root": _norm_path(root),
        "branch": branch,
        "dest": _norm_path(dest),
        "st_dev": made[0],
        "st_ino": made[1],
        "st_birthtime": made[2],
        "written_at": now,
        "entries": entries,
    }
    try:
        path = receipt_path(root, dest)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, json.dumps(receipt), restrict_to_owner=True)
    except OSError as exc:
        logger.warning(
            "worktree cleanup could not record the leftover tree for branch %s: %s", branch, exc
        )
        return
    _sweep_aged_receipts(path.parent, now)


def _sweep_aged_receipts(receipts: Path, now: float) -> None:
    """Drop every receipt older than :data:`RECEIPT_MAX_AGE_S` from ``receipts``.

    A receipt is otherwise deleted only by a later create for its own (root,
    dest), so one for a destination nobody retries would stay for good. Run when
    a receipt is written, the one moment the directory is known to be in use.
    """
    try:
        entries = list(os.scandir(receipts))
    except OSError:
        return
    for entry in entries:
        try:
            if entry.name.endswith(".json") and now - entry.stat().st_mtime > RECEIPT_MAX_AGE_S:
                os.unlink(entry.path)
        except OSError:
            continue


def recorded_rows(root: str, dest: str) -> Rows | None:
    """The receipt's snapshot rows keyed by path, or None when the receipt holds no
    usable snapshot (none, or a malformed one). A receipt that cannot be read right
    now raises the ``OSError``: that is doubt, not a verdict."""
    try:
        data = json.loads(receipt_path(root, dest).read_text(encoding="utf-8"))
        entries = data["entries"]
        if not isinstance(entries, list) or not all(
            isinstance(row, list) and len(row) == 5 and isinstance(row[0], str) for row in entries
        ):
            return None
        return {row[0]: row for row in entries}
    except (ValueError, TypeError, KeyError):
        return None


def has_receipt(root: str, dest: str) -> bool:
    """Whether a receipt for ``dest`` exists at all; a reader that opens nothing else."""
    return receipt_path(root, dest).is_file()


#: The most entries a snapshot records. A failed checkout past it writes no
#: receipt and keeps the plain 409: the receipt is one JSON file in the sealed
#: leaf, and a tree this large is not what the held-file bug is about.
SNAPSHOT_MAX_ENTRIES = 50_000

#: One snapshot row: path relative to the destination, kind (``f`` file, ``l``
#: link, ``d`` directory, ``u`` a directory that could not be listed, ``o``
#: anything else), size, modification time in nanoseconds, and inode. Kind ``d``
#: is compared by inode only: the route's own partial removals move directory
#: stamps, and a directory's children are rows of their own. Kind ``u`` keeps its
#: stamp, the one thing that shows an entry added or removed inside it.
SnapshotRow = list

#: The receipt's rows keyed by path, as :func:`recorded_rows` hands them out.
Rows = dict[str, SnapshotRow]


def snapshot_tree(dest: str) -> list[SnapshotRow] | None:
    """Every entry under ``dest`` as :data:`SnapshotRow` rows, or None.

    Read with ``lstat``, nothing followed, nothing opened. None when the root
    cannot be listed or the tree is past :data:`SNAPSHOT_MAX_ENTRIES`.
    """

    def listing(path: str) -> list[os.DirEntry[str]]:
        with os.scandir(path) as it:
            return list(it)

    rows: list[SnapshotRow] = []
    try:
        stack = [("", listing(dest))]
    except OSError:
        return None
    while stack:
        rel, entries = stack.pop()
        for entry in entries:
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                return None
            path = os.path.join(rel, entry.name) if rel else entry.name
            if stat.S_ISDIR(info.st_mode) and not platform_compat.lstat_is_name_surrogate(info):
                try:
                    children = listing(entry.path)
                except PermissionError:
                    rows.append([path, "u", 0, info.st_mtime_ns, info.st_ino])
                    continue
                except OSError:
                    return None
                rows.append([path, "d", 0, info.st_mtime_ns, info.st_ino])
                stack.append((path, children))
            else:
                kind = (
                    "f"
                    if stat.S_ISREG(info.st_mode)
                    else "l" if stat.S_ISLNK(info.st_mode) else "o"
                )
                rows.append([path, kind, info.st_size, info.st_mtime_ns, info.st_ino])
            if len(rows) > SNAPSHOT_MAX_ENTRIES:
                return None
    return rows


def tree_changed_since_receipt(root: str, dest: str) -> bool:
    """:func:`tree_differs` against the receipt for ``dest``; True when there is none
    to compare with (no receipt, no snapshot in it, or a read that failed), since
    this guards a delete and doubt refuses it."""
    try:
        rows = recorded_rows(root, dest)
    except OSError:
        return True
    return rows is None or tree_differs(dest, rows)


def tree_differs(dest: str, recorded: Rows) -> bool:
    """Whether the tree under ``dest`` differs from the snapshot ``recorded``.

    The receipt is written once the cleanup's delete has given up, and holds a row
    for every entry the failed create left (:func:`snapshot_tree`). The tree is
    read again the same way and compared row by row: an entry the snapshot does
    not have (a file saved, renamed or moved in, a directory made), an entry of
    another kind or inode (replaced), a file or link whose size or stamp differs
    (edited), a directory that could not be listed whose stamp differs, or one
    whose listability changed either way (a subtree the snapshot could not record
    cannot be vouched for), is somebody's work since, which no identity check can
    see, and the tree is not removed. An entry the snapshot has and the tree lacks
    is not a change: the route's own refused removals take what they can, and what
    is missing is nothing to protect. Stamps are compared with stamps the same
    filesystem wrote, never with the gateway's clock, so a volume whose clock runs
    apart from the host's reads the same. A tree that cannot be read counts as
    changed: this guards a delete, so doubt refuses it.

    What a stamp reading cannot tell, named rather than closed: a writer inside
    the tree who edits a file in place and puts its size and stamp back hides
    only its own file in a tree the route is about to remove.
    """
    now = snapshot_tree(dest)
    if now is None:
        return True
    return any(_row_differs(recorded.get(row[0]), row) for row in now)


def _row_differs(before: SnapshotRow | None, now: SnapshotRow) -> bool:
    if before is None or before[1] != now[1] or before[4] != now[4]:
        return True
    return now[1] != "d" and (before[2], before[3]) != (now[2], now[3])


def receipt_verdict(root: str, branch: str, dest: str, identity: DirIdentity | None) -> Verdict:
    """What the receipt for ``dest`` says about the directory of ``identity`` there.

    ``"ours"``: a fresh receipt for this branch names that very directory.
    ``"other"``: the receipt names that directory for ANOTHER branch deriving the
    same destination (``_dir_slug`` keeps a branch's last segment), so it stays
    good for that branch's own retry and this request only answers the plain 409.
    ``"stale"``: no directory, another directory, an aged or malformed receipt,
    or none at all; the caller drops whatever is there. A receipt that exists but
    cannot be read right now (a sharing or permission refusal) raises the
    ``OSError``: that is not evidence against it, and dropping it would bring
    back the permanent 409 the receipt exists to end.
    """
    try:
        data = json.loads(receipt_path(root, dest).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return "stale"
    except ValueError:
        return "stale"
    if not isinstance(data, dict) or identity is None or identity[2] is None:
        return "stale"
    written_at = data.get("written_at")
    if not isinstance(written_at, (int, float)):
        return "stale"
    if not 0 <= time.time() - written_at <= RECEIPT_MAX_AGE_S:
        return "stale"
    if (
        data.get("root") != _norm_path(root)
        or data.get("dest") != _norm_path(dest)
        or data.get("st_dev") != identity[0]
        or data.get("st_ino") != identity[1]
        or data.get("st_birthtime") != identity[2]
    ):
        return "stale"
    return "ours" if data.get("branch") == branch else "other"


def drop_receipt(root: str, dest: str) -> None:
    with contextlib.suppress(OSError):
        receipt_path(root, dest).unlink()
