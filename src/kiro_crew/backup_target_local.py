"""LocalDirectoryBackupTarget: the default BackupTarget, a local output directory.

The snapshot builder streams the tarball straight into :meth:`open_write`; the writer
puts it in a temp file next to the final name and renames it on commit. Paths, names,
modes and bytes are the ones the inline write in ``_build_snapshot`` produced, and no copy
of the archive is held in memory.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.owner_only_files import mkdirs_owner_only, owner_only_opener


class _LocalArchiveWriter:
    """Streams one archive into a temp beside *final*; :meth:`commit` publishes it.

    The bundle carries credentials, so the temp is created 0600 before its first byte: a
    chmod after the write would not revoke a descriptor another account opened during it.
    It is opened exclusively, so a clash never unlinks a temp this run did not make.
    """

    def __init__(self, final: Path) -> None:
        self._final = final
        self._tmp = final.with_suffix(".tar.gz.tmp")
        self._raw = open(self._tmp, "xb", opener=owner_only_opener)
        self._done = False

    @property
    def name(self) -> Any:
        # The raw file's own name, so gzip writes the header the inline write did.
        return self._raw.name

    def write(self, data: bytes) -> int:
        return self._raw.write(data)

    def flush(self) -> None:
        self._raw.flush()

    def commit(self) -> None:
        self._raw.close()
        # Lock the archive down BEFORE it is published: it can hold sel_hmac.key. This
        # sets the Windows owner-only ACE and re-asserts the POSIX mode. restrict_to_owner
        # fails loud, so a failure publishes nothing. A same-directory rename keeps the
        # Windows owner-only ACE, and replace_with_retry waits out the sharing violation a
        # scanner holding the fresh temp causes, as the restore does.
        platform_compat.restrict_to_owner(str(self._tmp))
        replace_with_retry(self._tmp, self._final)
        self._done = True

    def abort(self) -> None:
        if self._done:
            return
        try:
            self._raw.close()
        finally:
            # A flush that fails on close must not leave the partial archive behind.
            self._tmp.unlink(missing_ok=True)
            self._done = True


class LocalDirectoryBackupTarget:
    """Writes snapshot archives into *out_dir*, made owner-only if it is new."""

    def __init__(self, out_dir: Path) -> None:
        self._out_dir = Path(out_dir)

    def open_write(self, name: str) -> _LocalArchiveWriter:
        mkdirs_owner_only(self._out_dir)
        return _LocalArchiveWriter(self._out_dir / name)
