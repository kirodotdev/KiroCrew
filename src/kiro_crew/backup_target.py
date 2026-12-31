"""Minimal stub for behavior-red tests: signatures only, all raise NotImplementedError.

The real implementation lands in the next commit.
"""

from __future__ import annotations

from typing import Any, Literal, Protocol

DAILY_QUOTA_PREFIX = "daily upload quota exceeded"
TOTAL_QUOTA_PREFIX = "total storage quota exceeded"
ITEM_QUOTA_PREFIX = "item quota exceeded"

RefusalKind = Literal["daily", "total", "item", "rate"]

RATE_BACKOFF_SECONDS: tuple[int, ...] = (1, 2, 4, 8, 16)


class BackupTargetError(Exception):
    """A target answered with an error: an HTTP-like status, a short code, a sentence."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def classify_429(message: str) -> RefusalKind:
    """Which kind of refusal a 429 sentence is."""
    raise NotImplementedError("stub: real implementation in next commit")


class BackupTarget(Protocol):
    """The operations a backup run and a restore need."""

    def create_set(self, install_id: str, label: str) -> dict[str, Any]:
        ...

    def list_sets(self) -> dict[str, Any]:
        ...

    def begin_run(
        self,
        set_id: str,
        *,
        install_id: str,
        crew_version: str,
        format_version: int,
    ) -> dict[str, Any]:
        ...

    def create_pack_upload(
        self, set_id: str, run_id: str, sha256: str, size: int
    ) -> dict[str, Any]:
        ...

    def create_manifest_upload(
        self, set_id: str, run_id: str, sha256: str, size: int
    ) -> dict[str, Any]:
        ...

    def finalize_upload(self, upload_id: str) -> dict[str, Any]:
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
        ...

    def abandon_run(self, set_id: str, run_id: str) -> dict[str, Any]:
        ...

    def list_runs(self, set_id: str) -> dict[str, Any]:
        ...

    def delete_run(self, set_id: str, run_id: str) -> dict[str, Any]:
        ...

    def delete_set(self, set_id: str) -> dict[str, Any]:
        ...
