"""LocalDirectoryBackupTarget: the production BackupTarget for local directory writes.

This is the default target for `kirocrew snapshot`: it provides the BackupTarget protocol
for local writes. Every snapshot goes through the BackupTarget interface, whether to
local disk or a remote target.

For local targets, the actual file write happens in _build_snapshot's existing code path
(temp file + restrict_to_owner + rename). This class serves as a protocol-compliant
pass-through that records the operation but lets _build_snapshot handle the I/O.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any


class LocalDirectoryBackupTarget:
    """A BackupTarget that represents a local directory target.

    This is the production default: `kirocrew snapshot /path/to/backups` creates a
    LocalDirectoryBackupTarget. The actual file I/O is handled by _build_snapshot's
    existing code (temp + chmod + rename), so this class implements the protocol
    methods as minimal pass-through operations.
    """

    def __init__(self, out_dir: Path, *, archive_name: str) -> None:
        """Create a target representing a local directory.

        *out_dir* is where the tarball will be written.
        *archive_name* is the stem (e.g. "kirocrew-snapshot-20270101T120000Z").
        """
        self._out_dir = Path(out_dir)
        self._archive_name = archive_name
        self._tarball_path = self._out_dir / f"{archive_name}.tar.gz"

    @property
    def tarball_path(self) -> Path:
        """The path where the tarball will be written."""
        return self._tarball_path

    # -- BackupTarget protocol ---------------------------------------------------------
    # Local target implements minimal pass-through operations. The actual file write
    # happens in _build_snapshot's existing code path.

    def create_set(self, install_id: str, label: str) -> dict[str, Any]:
        """Local target has no sets; return a synthetic set ID."""
        return {"setId": "local", "created": True}

    def list_sets(self) -> dict[str, Any]:
        """Local target has no sets; no head to track."""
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
        """Local target has no runs; return a synthetic run ID."""
        return {"runId": "local-run", "resumed": False}

    def renew_run(self, set_id: str, run_id: str, *, install_id: str) -> dict[str, Any]:
        """Local target has no lease to renew."""
        return {}

    def check_packs(self, set_id: str, run_id: str, sha256: list[str]) -> dict[str, Any]:
        """Local target has no packs; all are missing."""
        return {"missing": sha256}

    def create_pack_upload(
        self, set_id: str, run_id: str, sha256: str, size: int
    ) -> dict[str, Any]:
        """Local target: pack upload is a no-op; actual write is in _build_snapshot."""
        return {"exists": True, "uploadId": "local-upload"}

    def create_manifest_upload(
        self, set_id: str, run_id: str, sha256: str, size: int
    ) -> dict[str, Any]:
        """Local target: manifest upload is a no-op."""
        return {"uploadId": "local-manifest-upload"}

    def put_upload(self, upload_id: str, data: bytes) -> None:
        """Local target: upload is a no-op; actual write is in _build_snapshot."""
        pass

    def finalize_upload(self, upload_id: str) -> dict[str, Any]:
        """Local target: finalize is a no-op."""
        return {}

    def commit_run(
        self,
        set_id: str,
        run_id: str,
        *,
        manifest_sha256: str,
        manifest_upload_id: str,
        if_head: str | None,
    ) -> dict[str, Any]:
        """Local target: commit is a no-op; file was already written by _build_snapshot."""
        return {"runId": run_id, "headRunId": run_id}

    def list_runs(self, set_id: str) -> list[dict[str, Any]]:
        """Local target has no runs."""
        return []

    def get_run(self, set_id: str, run_id: str) -> dict[str, Any]:
        """Not supported for local target."""
        raise NotImplementedError("get_run not supported for local target")

    def get_pack_download(self, set_id: str, sha256: str) -> dict[str, Any]:
        """Not supported for local target."""
        raise NotImplementedError("get_pack_download not supported for local target")

    def fetch_download(self, url: str) -> bytes:
        """Not supported for local target."""
        raise NotImplementedError("fetch_download not supported for local target")
