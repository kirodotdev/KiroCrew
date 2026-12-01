"""The gateway's pinned staging directory for a file the AWS CLI must read or write by name.

Some AWS CLI calls take a PATH: ``s3api get-object`` writes the object to one, and on
Windows, where no descriptor can be handed to the child, ``put-object --body`` reads
one. A path in the shared temp directory is same-UID writable, so a watcher could swap
the file for a link between the gateway's create and the CLI's open, and the CLI,
writing with the gateway's reach, would land the bytes wherever the link names. So the
file is staged under :data:`STAGING_DIR_LEAF`, a top-level leaf of the data home that
every agent sandbox bind-masks (``sandbox._CREW_HIDDEN_LEAVES``; a test pins the two
equal), in a fresh private directory that is pinned before anything inside it is named.

Core owns it, so the MicroVM control calls (``cloud/microvm/api.py``) and an app's own
CLI calls (``apps/aws_cli_sdk.py``) cut their directories from the same root, and no
app has to be installed for core to have one. Nothing here names an app.

The mask hides the directory from the sandboxed CLI as well. :func:`cli_window_dirs`
names a per-call directory in every spelling the masks use for the data home, which is
what ``deploy.engine.run_aws``'s ``extra_private_dirs`` takes to open that one directory
as a window for one child, with the root's mask and every sibling kept hidden. It
refuses when the staging root sits beneath an independently masked directory.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path

from kiro_crew import platform_compat

#: The data-home leaf every staging directory is cut under. Top level rather than under
#: an app's own directory: a mask covers the leaf, not its ancestors, and an
#: agent-writable ancestor could be renamed out from under it mid-transfer. It is also
#: not an app's ``data`` directory, which holds owner-authorization bits and stays
#: masked from the CLI child, whereas this one is exactly what that child is granted.
STAGING_DIR_LEAF = "aws-control-staging"


class StagingShadowed(ValueError):
    """The staging root sits beneath another masked directory; lifting it would unmask that."""


def staging_root() -> Path:
    """The owner-only staging root under the data home, created if it is missing.

    On a sandboxed host it already exists before any agent runs: the sandbox
    materializes it before every namespace spawn, because a mask can only bind over a
    name that exists. The ``mkdir`` matters only where nothing masks it (sandbox off,
    Windows). A link or junction at the name, or a root that resolves anywhere but
    directly under the data home, is refused rather than followed.
    """
    from kiro_crew.config.paths import data_home

    base = data_home()
    staging = base / STAGING_DIR_LEAF
    if platform_compat.is_link_or_junction(staging):
        raise ValueError("the transfer staging directory is not a real directory")
    # No parents=True: the leaf sits directly under the data home, which exists for as
    # long as the gateway does, so a missing parent is a real error.
    staging.mkdir(exist_ok=True)
    # Re-checked after mkdir: exist_ok accepts a pre-existing link, and resolving both
    # sides catches a component swapped higher up.
    if staging.resolve() != (base.resolve() / STAGING_DIR_LEAF):
        raise ValueError("the transfer staging directory resolves outside the data home")
    if not staging.is_dir():
        raise ValueError("the transfer staging directory is not a real directory")
    _restrict_to_owner(staging)
    return staging


def _restrict_to_owner(path: Path) -> None:
    if platform_compat.IS_POSIX:
        platform_compat.chmod_safe(str(path), 0o700)
    else:
        platform_compat.restrict_dir_to_owner(str(path))


@contextlib.contextmanager
def pinned_staging(prefix: str) -> Iterator[tuple[Path, int]]:
    """A private directory under :func:`staging_root` and its pinned descriptor.

    Yields ``(path, dir_fd)`` for the scope and removes both on exit. The root is
    pinned first, before ``mkdtemp`` names a child under it, so a root swapped for a
    link between the check and the create cannot place the child elsewhere; then the
    child is pinned (:func:`platform_compat.pin_directory` refuses a link or reparse
    point at the name). On POSIX the descriptor is a resolution root for the caller's
    own opens; on Windows holding a directory blocks its rename and the rename of
    every directory above it. The child is owner-only on both. On exit the
    descriptors close before the tree is removed, because on Windows the pin is what
    would make the removal fail.

    *prefix* is the first part of the directory's name, so it may not name a path.
    """
    if not isinstance(prefix, str) or os.sep in prefix or "/" in prefix:
        raise ValueError("a staging prefix is a plain name, not a path")
    if os.altsep and os.altsep in prefix:
        raise ValueError("a staging prefix is a plain name, not a path")
    root = staging_root()
    root_fd = platform_compat.pin_directory(str(root))
    try:
        tmp = tempfile.mkdtemp(prefix=prefix, dir=str(root))
    except BaseException:
        os.close(root_fd)
        raise
    try:
        dir_fd = platform_compat.pin_directory(tmp)
    except BaseException:
        os.close(root_fd)
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    try:
        _restrict_to_owner(Path(tmp))
        yield Path(tmp), dir_fd
    finally:
        if dir_fd >= 0:
            os.close(dir_fd)
        os.close(root_fd)
        shutil.rmtree(tmp, ignore_errors=True)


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
    "staging_root",
]
