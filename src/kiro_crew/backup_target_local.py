"""LocalDirectoryBackupTarget: the production BackupTarget for local directory writes.

This is the default target for `kirocrew snapshot`: the archive builder streams the
tarball straight into :meth:`LocalDirectoryBackupTarget.open_write`, which writes it to a
temp file in the output directory and atomically renames it on commit. Paths, names,
modes and bytes are the ones the pre-BackupTarget code wrote; no copy of the archive is
ever held in memory.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from kiro_crew import platform_compat
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.owner_only_files import mkdirs_owner_only, owner_only_opener


class _LocalArchiveWriter:
    """Streams one archive into ``<final>.tmp``; :meth:`commit` publishes it.

    The temp is created 0600 before its first byte (the archive can hold sel_hmac.key,
    and a chmod after the write would not revoke a descriptor another account opened
    during it). It is opened exclusively, so a clash never unlinks a temp this run did
    not make.
    """

    def __init__(self, final: Path) -> None:
        self._final = final
        self._tmp = final.with_suffix(".tar.gz.tmp")
        self._raw = open(self._tmp, "xb", opener=owner_only_opener)
        self._done = False

    @property
    def name(self) -> Any:
        # The raw file's own name, so gzip records the same header the direct write did.
        return self._raw.name

    def write(self, data: bytes) -> int:
        return self._raw.write(data)

    def flush(self) -> None:
        self._raw.flush()

    def commit(self) -> None:
        self._raw.close()
        # Lock the archive down BEFORE it is published: it can hold sel_hmac.key.
        # restrict_to_owner fails loud, so a failure publishes nothing. A same-directory
        # rename keeps the Windows owner-only ACE, and replace_with_retry waits out the
        # sharing violation a scanner holding the fresh temp causes.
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
    """A BackupTarget that writes archives into a local directory.

    Only :meth:`open_write` moves data. The set/run/pack operations belong to targets
    that store content-addressed packs; a local directory has none of those, so they
    answer with empty results or refuse.
    """

    # Local targets never apply upload redaction: the full archive stays on disk.
    is_local: bool = True

    def __init__(self, out_dir: Path, *, archive_name: str) -> None:
        """Create a target that writes ``<archive_name>.tar.gz`` into *out_dir*."""
        self._out_dir = Path(out_dir)
        self._tarball_path = self._out_dir / f"{archive_name}.tar.gz"

    @property
    def tarball_path(self) -> Path:
        """The path where the tarball is published."""
        return self._tarball_path

    def open_write(
        self,
        name: str,
        *,
        spool_dir: Path,
        install_id: str,
        redact: Callable[[Path], Path | None] | None = None,
    ) -> _LocalArchiveWriter:
        """A writer for *name* in the output directory. The run context is for remote
        targets; a local archive is never redacted and needs no install id."""
        mkdirs_owner_only(self._out_dir)
        return _LocalArchiveWriter(self._out_dir / name)

    # -- pack/run operations: a local directory has no sets, runs or packs --------------

    def create_set(self, install_id: str, label: str) -> dict[str, Any]:
        return {"setId": "local", "created": False}

    def list_sets(self) -> dict[str, Any]:
        return {"sets": [], "quota": {}}

    def begin_run(
        self,
        set_id: str,
        *,
        install_id: str,
        base_run_id: str | None = None,
        crew_version: str = "",
        format_version: int = 3,
        kind: str = "manual",
        takeover: bool = False,
    ) -> dict[str, Any]:
        raise NotImplementedError("a local directory target has no runs; use open_write")

    def renew_run(self, set_id: str, run_id: str, *, install_id: str) -> dict[str, Any]:
        raise NotImplementedError("a local directory target has no runs")

    def check_packs(self, set_id: str, run_id: str, sha256: list[str]) -> dict[str, Any]:
        raise NotImplementedError("a local directory target has no packs")

    def create_pack_upload(
        self, set_id: str, run_id: str, sha256: str, size: int
    ) -> dict[str, Any]:
        raise NotImplementedError("a local directory target has no packs; use open_write")

    def create_manifest_upload(
        self, set_id: str, run_id: str, sha256: str, size: int
    ) -> dict[str, Any]:
        raise NotImplementedError("a local directory target has no packs; use open_write")

    def put_upload(self, upload_id: str, data: bytes) -> None:
        raise NotImplementedError("a local directory target has no packs; use open_write")

    def finalize_upload(self, upload_id: str) -> dict[str, Any]:
        raise NotImplementedError("a local directory target has no packs; use open_write")

    def commit_run(
        self,
        set_id: str,
        run_id: str,
        *,
        manifest_sha256: str,
        manifest_upload_id: str,
        if_head: str | None,
    ) -> dict[str, Any]:
        raise NotImplementedError("a local directory target has no runs; use open_write")

    def list_runs(self, set_id: str) -> list[dict[str, Any]]:
        return []

    def get_run(self, set_id: str, run_id: str) -> dict[str, Any]:
        raise NotImplementedError("a local directory target has no runs")

    def get_pack_download(self, set_id: str, sha256: str) -> dict[str, Any]:
        raise NotImplementedError("a local directory target has no packs")

    def fetch_download(self, url: str) -> bytes:
        raise NotImplementedError("a local directory target has no downloads")
