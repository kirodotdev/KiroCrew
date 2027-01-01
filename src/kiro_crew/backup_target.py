"""Where a Crew backup goes: the interface the core talks to, never a product's name.

A target holds *sets* (one per install), *runs* inside a set (each a complete manifest) and
content-addressed *packs* (zips of chunks). The core builds packs and manifests; a target
stores them. An overlay supplies the real implementation; tests supply an in-process fake.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Literal, Protocol

#: Sentence prefixes of the refusals a target answers with HTTP 429. A client tells them
#: apart by prefix, never by status alone: a daily stop resumes after 00:00 UTC, a total
#: stop needs the person to free space, and anything else is a rate backoff.
DAILY_QUOTA_PREFIX = "daily upload quota exceeded"
TOTAL_QUOTA_PREFIX = "total storage quota exceeded"
ITEM_QUOTA_PREFIX = "item quota exceeded"

RefusalKind = Literal["daily", "total", "item", "rate"]

#: Seconds to wait before each retry of a rate refusal.
RATE_BACKOFF_SECONDS: tuple[int, ...] = (1, 2, 4, 8, 16)


class BackupTargetError(Exception):
    """A target answered with an error: an HTTP-like status, a short code, a sentence."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def classify_429(message: str) -> RefusalKind:
    """Which kind of refusal a 429 sentence is. An unknown sentence is a rate refusal."""
    text = message.strip().lower()
    if text.startswith(DAILY_QUOTA_PREFIX):
        return "daily"
    if text.startswith(TOTAL_QUOTA_PREFIX):
        return "total"
    if text.startswith(ITEM_QUOTA_PREFIX):
        return "item"
    return "rate"


class ArchiveWriter(Protocol):
    """A binary sink one archive streams into. Nothing is published before
    :meth:`commit`; :meth:`abort` discards what was written. ``name`` is a file name,
    which gzip records in its header."""

    @property
    def name(self) -> Any: ...

    def write(self, data: bytes) -> int: ...

    def flush(self) -> None: ...

    def commit(self) -> None: ...

    def abort(self) -> None: ...


class BackupTarget(Protocol):
    """The operations a backup run and a restore need. Every call may raise
    :class:`BackupTargetError`."""

    def open_write(
        self,
        name: str,
        *,
        spool_dir: Path,
        install_id: str,
        manifest: dict[str, Any],
        redact: Callable[[Path], Path | None] | None = ...,
    ) -> ArchiveWriter:
        """A streaming writer for the archive *name*. *spool_dir* is an owner-only scratch
        directory the caller holds for the run; *redact* turns an archive into its
        off-host copy (or ``None`` when nothing needs removing)."""
        ...

    def create_set(self, install_id: str, label: str) -> dict[str, Any]:
        """Idempotent on ``install_id``: ``{setId, created}``."""
        ...

    def list_sets(self) -> dict[str, Any]:
        """``{sets: [...], quota: {totalBytes, usedBytes, dailyBytes, usedTodayBytes}}``."""
        ...

    def begin_run(
        self,
        set_id: str,
        *,
        install_id: str,
        base_run_id: str | None = ...,
        crew_version: str = ...,
        format_version: int = ...,
        kind: str = ...,
        takeover: bool = ...,
    ) -> dict[str, Any]:
        """Idempotent per install: an open run of the same install is returned with
        ``resumed: true``, never refused."""
        ...

    def renew_run(self, set_id: str, run_id: str, *, install_id: str) -> dict[str, Any]:
        """Extend the run's lease; never past its hard end."""
        ...

    def check_packs(self, set_id: str, run_id: str, sha256: list[str]) -> dict[str, Any]:
        """``{missing: [...]}``; every pack reported present is leased to the run."""
        ...

    def create_pack_upload(
        self, set_id: str, run_id: str, sha256: str, size: int
    ) -> dict[str, Any]:
        """``{exists: true}`` for a landed pack, else ``{exists: false, uploadId}``."""
        ...

    def create_manifest_upload(
        self, set_id: str, run_id: str, sha256: str, size: int
    ) -> dict[str, Any]:
        """``{uploadId}`` for the run's manifest, which travels like a pack."""
        ...

    def put_upload(self, upload_id: str, data: bytes) -> None:
        """Send the bytes of one staged upload."""
        ...

    def finalize_upload(self, upload_id: str) -> dict[str, Any]:
        """Verify and land a pack; a sha256 that is not the bytes' own is refused 400."""
        ...

    def commit_run(
        self,
        set_id: str,
        run_id: str,
        *,
        manifest_sha256: str,
        manifest_upload_id: str,
        if_head: str | None,
    ) -> dict[str, Any]:
        """Compare-and-set on the set's head run; a moved head is 409 ``head_moved``."""
        ...

    def list_runs(self, set_id: str) -> list[dict[str, Any]]: ...

    def get_run(self, set_id: str, run_id: str) -> dict[str, Any]:
        """The committed run's manifest bytes under ``manifest``."""
        ...

    def get_pack_download(self, set_id: str, sha256: str) -> dict[str, Any]:
        """``{url}`` for a short-lived download of one pack."""
        ...

    def fetch_download(self, url: str) -> bytes: ...
