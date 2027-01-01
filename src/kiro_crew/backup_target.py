"""Where a Crew backup goes: the interface the snapshot builder writes through.

The builder streams one archive into :meth:`BackupTarget.open_write` and commits it; it
never names a destination. Core ships :class:`~kiro_crew.backup_target_local.
LocalDirectoryBackupTarget`, the default for every `kirocrew snapshot`. An edition can
supply another target behind the same call.
"""

from __future__ import annotations

from typing import Any, Protocol


class ArchiveWriter(Protocol):
    """A binary sink one archive streams into. Nothing is published before
    :meth:`commit`; :meth:`abort` discards what was written. ``name`` is what gzip reads
    for its header."""

    @property
    def name(self) -> Any: ...

    def write(self, data: bytes) -> int: ...

    def flush(self) -> None: ...

    def commit(self) -> None: ...

    def abort(self) -> None: ...


class BackupTarget(Protocol):
    """A destination for snapshot archives."""

    def open_write(self, name: str) -> ArchiveWriter:
        """A streaming writer for the archive file *name* (e.g. ``<stem>.tar.gz``)."""
        ...
