"""Streaming archive writer for targets that store content-addressed packs.

A pack-storing target (an overlay's Files target, the test fake) implements
``BackupTarget.open_write`` by returning :class:`PackUploadWriter`. The archive builder
streams into it exactly as it streams into a local directory; the bytes go to an
owner-only spool file in the caller's scratch tree, and :meth:`PackUploadWriter.commit`
redacts the spool (upload redaction is for off-host copies) and uploads it in bounded
packs. At most one pack is in memory at a time.
"""

from __future__ import annotations

import hashlib
import json
import tarfile
import time
from pathlib import Path, PurePosixPath
from typing import Any, Callable

from kiro_crew.backup_target import (
    RATE_BACKOFF_SECONDS,
    BackupTarget,
    BackupTargetError,
    classify_429,
)
from kiro_crew.owner_only_files import owner_only_opener

#: The largest pack one upload carries; a bigger archive is split into several.
MAX_PACK_BYTES = 48 * 1024 * 1024


class PackUploadWriter:
    """Spools one archive, then uploads it as a run of packs on :meth:`commit`."""

    def __init__(
        self,
        target: BackupTarget,
        name: str,
        *,
        spool_dir: Path,
        install_id: str,
        redact: Callable[[Path], Path | None] | None = None,
    ) -> None:
        self._target = target
        self._spool = Path(spool_dir) / f"upload-{name}"
        # spool_dir is the caller's owner-only scratch tree, and the file is 0600 from
        # creation, so no byte of the archive is ever readable by another account.
        self._raw = open(self._spool, "xb", opener=owner_only_opener)
        self._install_id = install_id
        self._redact = redact
        self._done = False

    @property
    def name(self) -> Any:
        return self._raw.name

    def write(self, data: bytes) -> int:
        return self._raw.write(data)

    def flush(self) -> None:
        self._raw.flush()

    def commit(self) -> None:
        self._raw.close()
        try:
            source = self._spool
            if self._redact is not None:
                redacted = self._redact(self._spool)
                if redacted is not None:
                    source = redacted
            # The run manifest is read from the archive that leaves, so it is the redacted
            # copy whenever the archive is.
            _upload_run(self._target, source, self._install_id, _archive_manifest(source))
        finally:
            self._spool.unlink(missing_ok=True)
            self._done = True

    def abort(self) -> None:
        if self._done:
            return
        try:
            self._raw.close()
        finally:
            # A flush that fails on close must not leave the partial archive behind.
            self._spool.unlink(missing_ok=True)
            self._done = True


def _archive_manifest(archive: Path) -> dict[str, Any]:
    """The bundle's own ``MANIFEST.json`` (``<root>/MANIFEST.json``) from *archive*."""
    with tarfile.open(archive, mode="r:gz") as tar:
        for member in tar:
            # Tar member names are POSIX paths on every platform.
            parts = PurePosixPath(member.name).parts
            if member.isfile() and len(parts) == 2 and parts[1] == "MANIFEST.json":
                fh = tar.extractfile(member)
                if fh is not None:
                    data: dict[str, Any] = json.load(fh)
                    return data
    raise BackupTargetError(400, "no_manifest", "the archive has no MANIFEST.json")


def _upload_run(
    target: BackupTarget, archive: Path, install_id: str, manifest: dict[str, Any]
) -> None:
    """One run: the archive in bounded packs, then a manifest naming them, committed
    compare-and-set on the set's current head."""
    set_id = target.create_set(install_id, f"kirocrew-{install_id}")["setId"]
    current_head: str | None = None
    for s in target.list_sets().get("sets", []):
        if s.get("setId") == set_id:
            current_head = s.get("headRunId")
            break
    run_id = target.begin_run(set_id, install_id=install_id, base_run_id=current_head)["runId"]

    whole = hashlib.sha256()
    pack_shas: list[str] = []
    with open(archive, "rb") as fh:
        while chunk := fh.read(MAX_PACK_BYTES):
            whole.update(chunk)
            chunk_sha = hashlib.sha256(chunk).hexdigest()
            upload = target.create_pack_upload(set_id, run_id, chunk_sha, len(chunk))
            if not upload.get("exists"):
                _upload_with_retry(target, upload["uploadId"], chunk)
            pack_shas.append(chunk_sha)

    body = json.dumps(
        {"tarball_sha256": whole.hexdigest(), "manifest": manifest, "packs": pack_shas}
    ).encode()
    body_sha = hashlib.sha256(body).hexdigest()
    upload = target.create_manifest_upload(set_id, run_id, body_sha, len(body))
    target.put_upload(upload["uploadId"], body)
    target.commit_run(
        set_id,
        run_id,
        manifest_sha256=body_sha,
        manifest_upload_id=upload["uploadId"],
        if_head=current_head,
    )


def _upload_with_retry(target: BackupTarget, upload_id: str, data: bytes) -> None:
    """Send and land one pack, backing off on rate refusals. A quota stop (daily, total,
    item) and any other error propagate at once."""
    for attempt in range(len(RATE_BACKOFF_SECONDS) + 1):
        try:
            target.put_upload(upload_id, data)
            target.finalize_upload(upload_id)
            return
        except BackupTargetError as e:
            if e.status != 429 or classify_429(str(e)) != "rate":
                raise
            if attempt >= len(RATE_BACKOFF_SECONDS):
                raise
            time.sleep(RATE_BACKOFF_SECONDS[attempt])
