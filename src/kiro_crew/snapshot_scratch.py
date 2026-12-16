"""Where a snapshot build or a restore holds its tree in the clear.

The build stages every selected component of the data home before it archives them, and
the restore extracts a bundle before it installs it, so for as long as either runs it
holds an unredacted copy of the data home: the cron store with the session key each job
runs under, the named memory stores, every other file a component carries. The sandbox
decides which of those a process it confines may read at their own paths
(``sandbox_leaves``), and a copy must not sit where that decision does not follow it.
:func:`scratch_tree` therefore makes the tree under the gateway's masked staging root
(``deploy.transfer_staging``), which every sandbox hides, in a pinned, owner-only
directory of its own, never in the data home's ``staging`` leaf (``kiro_crew.staging``),
which every sandbox shows. The root is a direct child of the data home, so the tree stays
on the data home's disk and off a tmpfs ``/tmp``.

A process the sandbox launched (an agent's shell, a command cron) cannot write under the
masked root: there the mask is an empty read-only stand-in, and macOS denies it. Such a
run stages in the ``staging`` leaf, as it always has, and copies only what its own sandbox
already reads (``snapshot_build`` skips every masked tree).

The tree goes when the scope ends, raised or not. A tree a hard crash left behind is
reclaimed under either root by the gateway's hourly ``staging.sweep_staging``.
"""

from __future__ import annotations

import contextlib
import tempfile
from collections.abc import Iterator
from pathlib import Path

from kiro_crew import platform_compat, sandbox_launch_mark
from kiro_crew.staging import staging_dir


@contextlib.contextmanager
def scratch_tree(prefix: str, scratch_dir: Path | None = None) -> Iterator[Path]:
    """A fresh owner-only directory for one tree in the clear, removed on exit.

    *scratch_dir* is an existing directory the caller holds and keeps masked; the tree is
    made in it. Without one the tree is made in a ``<prefix><random>`` directory that
    ``transfer_staging.pinned_staging`` cuts under the masked root for this call alone,
    or in the ``staging`` leaf when this process runs inside a sandbox.
    """
    with contextlib.ExitStack() as scope:
        if scratch_dir is None and sandbox_launch_mark.launched_in_sandbox():
            scratch_dir = staging_dir()
        elif scratch_dir is None:
            # Imported here: the snapshot facade is on the gateway's boot path, and only
            # a command that stages anything needs the masked root.
            from kiro_crew.deploy.transfer_staging import pinned_staging

            scratch_dir, _ = scope.enter_context(pinned_staging(prefix))
        work = scope.enter_context(tempfile.TemporaryDirectory(dir=str(scratch_dir)))
        # Locked down before anything is written: Windows inherits the parent DACL and
        # ignores the 0700 mode mkdtemp sets.
        platform_compat.restrict_dir_to_owner(work)
        yield Path(work)
