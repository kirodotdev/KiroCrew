"""The gateway's pinned staging directory for a file the AWS CLI must read or write by name.

Some AWS CLI calls take a PATH: ``s3api get-object`` writes the object to one, and on
Windows, where no descriptor can be handed to the child, ``put-object --body`` reads
one. A path in the shared temp directory is same-UID writable, so a watcher could swap
the file for a link between the gateway's create and the CLI's open, and the CLI,
writing with the gateway's reach, would land the bytes wherever the link names. So the
file is staged under :data:`STAGING_DIR_LEAF`, a top-level leaf of the data home that
every agent sandbox bind-masks (``sandbox._CREW_HIDDEN_LEAVES``; a test pins the two
equal), in a fresh private directory that is pinned before anything inside it is named.
Each component is reached through the pin of the one above it, so no name is checked
for a link and then resolved again.

Core owns it, so the MicroVM control calls (``cloud/microvm/api.py``) and an app's own
CLI calls (``apps/aws_cli_sdk.py``) cut their directories from the same root, and no
app has to be installed for core to have one. Nothing here names an app. A snapshot
build and a restore cut theirs here too (``snapshot_scratch``): each holds a copy of the
data home in the clear, which the mask keeps out of every sandbox's reach. The gateway's
hourly ``staging.sweep_staging`` removes a directory here once nothing in it has been
written for six hours, so a call that holds one longer than that without writing to it
can lose it.

The mask hides the directory from the sandboxed CLI as well. :func:`cli_window_dirs`
names a per-call directory in every spelling the masks use for the data home, which is
what ``deploy.engine.run_aws``'s ``extra_private_dirs`` takes to open that one directory
as a window for one child, with the root's mask and every sibling kept hidden. It
refuses when the staging root sits beneath an independently masked directory.
"""

from __future__ import annotations

import contextlib
import errno
import logging
import os
import secrets
import shutil
from collections.abc import Iterator
from pathlib import Path

from kiro_crew import platform_compat

logger = logging.getLogger(__name__)

#: The data-home leaf every staging directory is cut under. Top level rather than under
#: an app's own directory: a mask covers the leaf, not its ancestors, and an
#: agent-writable ancestor could be renamed out from under it mid-transfer. It is also
#: not an app's ``data`` directory, which holds owner-authorization bits and stays
#: masked from the CLI child, whereas this one is exactly what that child is granted.
#: A generic name, so core names no app. The AWS Control app's own copies stage under
#: ``aws-control-staging``, which stays masked beside this one
#: (``sandbox_leaves._CREW_HIDDEN_LEAVES``); nothing here writes it.
STAGING_DIR_LEAF = "transfer-staging"

#: Tries at an unused per-call directory name before giving up.
_NAME_TRIES = 64


class StagingShadowed(ValueError):
    """The staging root sits beneath another masked directory; lifting it would unmask that."""


def _restrict_to_owner(pinned: platform_compat.PinnedDirectory) -> None:
    """Make *pinned* owner-only through its pin, never by a name that could move."""
    if platform_compat.IS_POSIX:
        platform_compat.fchmod_safe(pinned.fileno(), 0o700)
    else:
        # Windows has no descriptor ACL call; the held handle keeps the name on the
        # directory it pinned (no rename or delete while it is open).
        platform_compat.restrict_dir_to_owner(pinned.path)


def _make_dir_in(parent: platform_compat.PinnedDirectory, name: str) -> None:
    """Create *name* in *parent*, relative to the pin where the platform allows it."""
    if platform_compat.IS_POSIX:
        os.mkdir(name, 0o700, dir_fd=parent.fileno())
    else:
        os.mkdir(os.path.join(parent.path, name))


def _pinned_root() -> platform_compat.PinnedDirectory:
    """The owner-only staging root under the data home, created if missing, and pinned.

    No name is screened and then used. The data home is pinned by its resolved path,
    since the operator may keep it behind a link of their own; the leaf is created
    relative to that pin and then opened through it, and that open is the refusal:
    ``O_NOFOLLOW | O_DIRECTORY`` on POSIX, an open that follows no reparse point and
    must sit in the pinned home on Windows. A link or junction at the leaf, there before
    the call or planted between the create and the open, is refused, never followed.

    On a sandboxed host the leaf already exists before any agent runs: the sandbox
    materializes it before every namespace spawn, because a mask can only bind over a
    name that exists.
    """
    from kiro_crew.config.paths import data_home

    # Pinned by the resolved path, named by the operator's own spelling: paths handed
    # out stay the ones the sandbox masks and the callers compare against.
    spelling = os.fspath(data_home())
    home = platform_compat.PinnedDirectory(
        platform_compat.pin_directory(os.path.realpath(spelling)), spelling
    )
    try:
        try:
            _make_dir_in(home, STAGING_DIR_LEAF)
        except FileExistsError:
            pass
        root = home.child(STAGING_DIR_LEAF)
    finally:
        home.close()
    try:
        _restrict_to_owner(root)
    except BaseException:
        root.close()
        raise
    return root


def _cut_child(root: platform_compat.PinnedDirectory, prefix: str) -> str:
    """Create a fresh directory named ``<prefix><random>`` in *root*; its name."""
    for _ in range(_NAME_TRIES):
        name = prefix + secrets.token_hex(6)
        try:
            _make_dir_in(root, name)
        except FileExistsError:
            continue
        return name
    raise FileExistsError(errno.EEXIST, "no unused staging directory name", root.path)


@contextlib.contextmanager
def pinned_staging(prefix: str) -> Iterator[tuple[Path, int]]:
    """A private directory under the staging root and its pinned descriptor.

    Yields ``(path, dir_fd)`` for the scope and removes both on exit. The root is
    pinned first (:func:`_pinned_root`), the directory is created relative to that pin,
    and it is then opened through the pin, which refuses a link or reparse point at
    its name, so neither name is resolved twice. On POSIX the descriptor is a
    resolution root for the caller's own opens; on Windows holding a directory blocks
    its rename and the rename of every directory above it. The directory is owner-only
    on both. On exit its descriptor closes before the tree is removed, because on
    Windows the pin is what would make the removal fail; the root stays pinned until
    the removal is done.

    *prefix* is the first part of the directory's name, so it may not name a path.
    """
    if not isinstance(prefix, str) or os.sep in prefix or "/" in prefix:
        raise ValueError("a staging prefix is a plain name, not a path")
    if os.altsep and os.altsep in prefix:
        raise ValueError("a staging prefix is a plain name, not a path")
    root = _pinned_root()
    try:
        name = _cut_child(root, prefix)
        path = Path(root.path) / name
        try:
            child = root.child(name)
        except BaseException:
            shutil.rmtree(path, ignore_errors=True)
            raise
        try:
            _restrict_to_owner(child)
            yield path, child.fileno()
        finally:
            try:
                _release(child)
            finally:
                shutil.rmtree(path, ignore_errors=True)
    finally:
        _release(root)


def _release(pinned: platform_compat.PinnedDirectory) -> None:
    """Close *pinned*, where a descriptor already gone is the closed state it asks for.

    Once the scope's work is done, ``EBADF`` means the pin was released by something
    else in the process (a stale owner closing a reused descriptor number), which
    must not fail a call that has already succeeded nor skip the removal after it.
    It is logged with the path, so the stale owner can be traced. Any other error
    propagates.
    """
    try:
        pinned.close()
    except OSError as exc:
        if exc.errno != errno.EBADF:
            raise
        logger.warning("staging pin for %s was already closed on exit", pinned.path)


def cli_window_dirs(path: str | os.PathLike[str]) -> tuple[str, ...]:
    """Every spelling of *path* the CLI child must be shown, for ``extra_private_dirs``.

    *path* is a directory :func:`pinned_staging` cut. The masks list the data home
    under each of its spellings (both ``$HOME``-joined prefixes and the resolved
    ``config_dir()``), and a window is matched lexically, so naming one spelling would
    leave another mask to bind an empty directory back over the file. Each spelling's
    staging ROOT is checked with :func:`sandbox.carveout_shadowed_by_foreign_mask`, so
    a root beneath some OTHER masked ancestor refuses, with :class:`StagingShadowed`.
    The check is skipped only where no mask can exist for reasons that cannot change
    before the spawn: a non-POSIX host, or an ``off`` tier, under which ``wrap_argv``
    opens no window.
    """
    from kiro_crew.sandbox import (
        carveout_shadowed_by_foreign_mask,
        crew_home_visible_spellings,
        effective_sandbox_mode,
    )

    spellings = crew_home_visible_spellings(os.fspath(path))
    if platform_compat.IS_POSIX and effective_sandbox_mode("standard") != "off":
        for spelling in spellings:
            if carveout_shadowed_by_foreign_mask(os.path.dirname(spelling), mode="standard"):
                raise StagingShadowed(
                    "the transfer staging directory sits beneath an independently masked "
                    "directory; showing it to the AWS CLI would unmask that tree"
                )
    return spellings


__all__ = [
    "STAGING_DIR_LEAF",
    "StagingShadowed",
    "cli_window_dirs",
    "pinned_staging",
]
