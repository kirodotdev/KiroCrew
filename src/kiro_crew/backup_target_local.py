"""LocalDirectoryBackupTarget: the production BackupTarget for local directory writes.

This is the default target for `kirocrew snapshot`: it writes the tarball and manifest
to the output directory through the BackupTarget protocol. Every snapshot goes through
the same interface, whether to local disk or a remote target.

The implementation executes the same atomic write as the pre-BackupTarget code:
temp file + owner-only permissions + restrict_to_owner + rename. The only difference
is that the write now happens in commit_run instead of directly in _build_snapshot.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.owner_only_files import mkdirs_owner_only, owner_only_opener


class LocalDirectoryBackupTarget:
    """A BackupTarget that writes to a local directory.

    This is the production default: `kirocrew snapshot /path/to/backups` creates a
    LocalDirectoryBackupTarget pointing at that directory, and the snapshot flows
    through the same code path as a remote target.

    The implementation stores uploaded pack data in memory and writes the tarball
    atomically in commit_run: temp file with owner-only permissions from the start,
    restrict_to_owner before rename, then atomic rename.
    """

    # Local targets never apply upload redaction: the full archive stays on disk.
    is_local: bool = True

    def __init__(self, out_dir: Path, *, archive_name: str) -> None:
        """Create a target that writes to *out_dir*.

        *archive_name* is the stem of the tarball (e.g. "kirocrew-snapshot-20270101T120000Z"),
        without the .tar.gz suffix. The target writes <archive_name>.tar.gz to *out_dir*.
        """
        self._out_dir = Path(out_dir)
        self._archive_name = archive_name
        self._tarball_path = self._out_dir / f"{archive_name}.tar.gz"
        # Storage for uploaded data
        self._packs: dict[str, bytes] = {}  # sha256 -> data
        self._manifest_data: bytes | None = None

    @property
    def tarball_path(self) -> Path:
        """The path where the tarball will be written."""
        return self._tarball_path

    # -- BackupTarget protocol ---------------------------------------------------------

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
        self._packs.clear()
        self._manifest_data = None
        return {"runId": "local-run", "resumed": False}

    def renew_run(self, set_id: str, run_id: str, *, install_id: str) -> dict[str, Any]:
        """Local target has no lease to renew."""
        return {}

    def check_packs(self, set_id: str, run_id: str, sha256: list[str]) -> dict[str, Any]:
        """Local target has no deduplication; all packs are missing."""
        return {"missing": sha256}

    def create_pack_upload(
        self, set_id: str, run_id: str, sha256: str, size: int
    ) -> dict[str, Any]:
        """Accept a pack upload request."""
        return {"exists": False, "uploadId": f"pack-{sha256}"}

    def create_manifest_upload(
        self, set_id: str, run_id: str, sha256: str, size: int
    ) -> dict[str, Any]:
        """Accept a manifest upload request."""
        return {"uploadId": "manifest"}

    def put_upload(self, upload_id: str, data: bytes) -> None:
        """Store the upload data for later commit.

        For pack uploads, stores in _packs keyed by sha256.
        For manifest uploads, stores in _manifest_data.
        """
        if upload_id == "manifest":
            self._manifest_data = data
        elif upload_id.startswith("pack-"):
            sha256 = upload_id[5:]  # Remove "pack-" prefix
            # Verify the data matches the claimed sha256
            actual_sha = hashlib.sha256(data).hexdigest()
            if actual_sha != sha256:
                from kiro_crew.backup_target import BackupTargetError

                raise BackupTargetError(400, "sha_mismatch", f"expected {sha256}, got {actual_sha}")
            self._packs[sha256] = data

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

        This is the actual file write: creates the output directory (owner-only),
        writes to a temp file with owner-only permissions from the start,
        calls restrict_to_owner before rename, then atomic rename.

        The tarball is reconstructed from the uploaded packs. For a single-pack
        archive (the common case), this is a direct copy. For multi-pack archives
        (>48MB), the packs are concatenated in order.
        """
        import json

        if not self._packs:
            from kiro_crew.backup_target import BackupTargetError

            raise BackupTargetError(400, "no_data", "no pack data was uploaded")

        # Parse manifest to get pack order (for multi-pack archives)
        if self._manifest_data:
            manifest = json.loads(self._manifest_data)
            pack_shas = manifest.get("packs", list(self._packs.keys()))
        else:
            pack_shas = list(self._packs.keys())

        # Reconstruct the tarball from packs
        tarball_data = b"".join(self._packs[sha] for sha in pack_shas)

        # Create output directory with owner-only permissions
        mkdirs_owner_only(self._out_dir)

        # Write to temp file with owner-only permissions from the start
        tmp_tar = self._tarball_path.with_suffix(".tar.gz.tmp")
        raw = open(tmp_tar, "xb", opener=owner_only_opener)
        try:
            with raw:
                raw.write(tarball_data)
            # Lock the archive down BEFORE it is published: it can hold sel_hmac.key.
            # This sets the Windows owner-only ACE and re-asserts the POSIX mode.
            platform_compat.restrict_to_owner(str(tmp_tar))
            # Atomic rename (retries Windows sharing violations)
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
