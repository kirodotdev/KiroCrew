"""Minimal stub for behavior-red tests: signatures only, all raise NotImplementedError.

The real implementation lands in the next commit.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

JOURNAL_FILENAME = "restore-journal.json"


class RestoreJournal:
    """The journal of one data home."""

    def __init__(self, home: Path) -> None:
        self._path = Path(home) / JOURNAL_FILENAME
        self._doc: dict[str, Any] = {}

    def begin(self, run_id: str, manifest_sha256: str) -> bool:
        raise NotImplementedError("stub: real implementation in next commit")

    def is_applied(self, rel: str, sha256: str) -> bool:
        raise NotImplementedError("stub: real implementation in next commit")

    def record(
        self, rel: str, sha256: str, *, rewritten_sha256: str | None = None
    ) -> None:
        raise NotImplementedError("stub: real implementation in next commit")

    def finish(self) -> None:
        raise NotImplementedError("stub: real implementation in next commit")

    def is_complete(self) -> bool:
        raise NotImplementedError("stub: real implementation in next commit")


def apply_file(
    target: Path,
    data: bytes,
    journal: RestoreJournal,
    rel: str,
    sha256: str,
    *,
    rewritten_sha256: str | None = None,
) -> None:
    """Write *data* to *target* atomically, then record in *journal*."""
    raise NotImplementedError("stub: real implementation in next commit")
