"""LocalDirectoryBackupTarget: the production BackupTarget that writes to a local directory.

This is the default target for `kirocrew snapshot`: it writes the tarball and manifest
to the output directory, exactly as the pre-BackupTarget code did, but through the
BackupTarget protocol. Every snapshot and restore therefore goes through the same
interface, and a remote target (the AWS Control app) is a drop-in replacement.

The local target is trivial: it has no sets or runs or quotas, because the local
filesystem needs none. It stores one tarball and its MANIFEST.json, and "commit" is
a no-op because the write itself is the commit.
"""

from __future__ import annotations

import hashlib
import json
import tarfile
from io import BytesIO
from pathlib import Path
from typing import Any

from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.backup_target import BackupTarget, BackupTargetError
from kiro_crew.owner_only_files import mkdirs_owner_only, owner_only_opener
from kiro_crew import platform_compat


class LocalDirectoryBackupTarget:
    """A BackupTarget that writes to a local directory.

    This is the production default: `kirocrew snapshot /path/to/backups` creates a
    LocalDirectoryBackupTarget pointing at that directory, and the snapshot flows
    through the same code path as a remote target.

    The implementation is minimal: sets, runs and quotas exist only in the protocol,
    not in this target. The "manifest" is the tarball's own MANIFEST.json, and
    "commit" writes the tarball atomically (temp + rename).
    """

    def __init__(self, out_dir: Path, *, archive_name: str) -> None:
        """Create a target that writes to *out_dir*.

        *archive_name* is the stem of the tarball (e.g. "kirocrew-snapshot-20270101T120000Z"),
        without the .tar.gz suffix. The target writes <archive_name>.tar.gz to *out_dir*.
        """
        self._out_dir = Path(out_dir)
        self._archive_name = archive_name
        self._tarball_path = self._out_dir / f"{archive_name}.tar.gz"
        self._staged_data: bytes | None = None
        self._staged_sha256: str | None = None
        self._manifest_data: bytes | None = None

    @property
    def tarball_path(self) -> Path:
        """The path where the tarball will be written."""
        return self._tarball_path

    # -- BackupTarget protocol ---------------------------------------------------------
    # The local target implements only the operations snapshot_build actually calls.
    # The others raise NotImplementedError because they have no local meaning.

    def create_set(self, install_id: str, label: str) -> dict[str, Any]:
        """Local target has no sets; return a synthetic set ID."""
        return {"setId": "local", "created": True}

    def list_sets(self) -> dict[str, Any]:
        """Local target has no sets."""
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
        """Local target accepts one pack: the tarball itself."""
        return {"exists": False, "uploadId": "local-upload"}

    def create_manifest_upload(
        self, set_id: str, run_id: str, sha256: str, size: int
    ) -> dict[str, Any]:
        """Local target accepts the manifest."""
        return {"uploadId": "local-manifest-upload"}

    def put_upload(self, upload_id: str, data: bytes) -> None:
        """Stage the upload data for commit."""
        if upload_id == "local-upload":
            self._staged_data = data
            self._staged_sha256 = hashlib.sha256(data).hexdigest()
        elif upload_id == "local-manifest-upload":
            self._manifest_data = data

    def finalize_upload(self, upload_id: str) -> dict[str, Any]:
        """Finalize is a no-op for local; the actual write happens at commit."""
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
        """Write the tarball atomically to the output directory.

        This is the actual file write: temp file, restrict_to_owner, rename.
        """
        if self._staged_data is None:
            raise BackupTargetError(400, "no_data", "no tarball data was staged")

        mkdirs_owner_only(self._out_dir)
        tmp_tar = self._tarball_path.with_suffix(".tar.gz.tmp")

        # Write to temp file with owner-only permissions from the start.
        raw = open(tmp_tar, "xb", opener=owner_only_opener)
        try:
            raw.write(self._staged_data)
            raw.close()
            # Re-assert owner-only before rename (sets Windows ACL too).
            platform_compat.restrict_to_owner(str(tmp_tar))
            replace_with_retry(tmp_tar, self._tarball_path)
        except BaseException:
            tmp_tar.unlink(missing_ok=True)
            raise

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


# Type assertion that LocalDirectoryBackupTarget implements BackupTarget
def _check_protocol() -> None:
    """Static check that LocalDirectoryBackupTarget satisfies BackupTarget."""
    _target: BackupTarget = LocalDirectoryBackupTarget(Path("/tmp"), archive_name="test")
    del _target
