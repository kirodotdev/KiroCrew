"""The restore journal: what a restore already applied, so a rerun changes nothing.

``<home>/restore-journal.json`` records, for one run of one manifest, each file applied
(by home-relative path and sha256, plus the post-rewrite sha256 when a path rewrite
changed the bytes) and whether the whole apply finished. A rerun after a crash skips what
is recorded and continues; a rerun after success is a no-op.

:func:`apply_file` is the one writer of restored files: temp file in the target's
directory, fsync, rename, then the journal entry, so a kill leaves the old bytes (or no
file) and no entry.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Any

from kiro_crew.atomic_write import atomic_write

logger = logging.getLogger(__name__)

JOURNAL_FILENAME = "restore-journal.json"
_VERSION = 1


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class RestoreJournal:
    """The journal of one data home. Every mutation is written before the call returns."""

    def __init__(self, home: Path) -> None:
        self._path = Path(home) / JOURNAL_FILENAME
        self._doc: dict[str, Any] = self._empty("", "")

    @staticmethod
    def _empty(run_id: str, manifest_sha256: str) -> dict[str, Any]:
        return {
            "version": _VERSION,
            "runId": run_id,
            "manifestSha256": manifest_sha256,
            "complete": False,
            "files": {},
        }

    def _read(self) -> dict[str, Any] | None:
        try:
            doc = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(doc, dict) or doc.get("version") != _VERSION:
            return None
        if not isinstance(doc.get("files"), dict):
            return None
        return doc

    def _write(self) -> None:
        atomic_write(self._path, json.dumps(self._doc, sort_keys=True), fsync=True, mode=0o600)

    def begin(self, run_id: str, manifest_sha256: str) -> None:
        """Load the journal for this run and manifest, or start a clean one.

        A journal of another run, of the same run with another manifest, or one that
        cannot be read is not trusted: skipping a file on its word could skip a file
        that was never written.
        """
        stored = self._read()
        if (
            stored is not None
            and stored.get("runId") == run_id
            and stored.get("manifestSha256") == manifest_sha256
        ):
            self._doc = stored
            return
        if stored is None and self._path.exists():
            logger.warning("restore journal %s is unreadable; starting clean", self._path)
        self._doc = self._empty(run_id, manifest_sha256)
        self._write()

    def is_applied(self, rel: str, sha256: str) -> bool:
        entry = self._doc["files"].get(rel)
        if not isinstance(entry, dict):
            return False
        return sha256 in (entry.get("sha256"), entry.get("postRewriteSha256"))

    def mark_applied(self, rel: str, sha256: str, post_rewrite_sha256: str | None = None) -> None:
        entry: dict[str, str] = {"sha256": sha256}
        if post_rewrite_sha256 is not None:
            entry["postRewriteSha256"] = post_rewrite_sha256
        self._doc["files"][rel] = entry
        self._write()

    def is_complete(self, run_id: str) -> bool:
        """Did the apply of this run finish? Read from disk, so a new object answers too."""
        stored = self._read()
        return bool(stored and stored.get("runId") == run_id and stored.get("complete") is True)

    def mark_complete(self) -> None:
        self._doc["complete"] = True
        self._write()


def _checked_target(home: Path, rel: str) -> Path:
    posix = PurePosixPath(rel)
    if not rel or posix.is_absolute() or ".." in posix.parts or "\\" in rel:
        raise ValueError(f"restored path is not inside the data home: {rel!r}")
    target = Path(home).joinpath(*posix.parts)
    target.parent.mkdir(parents=True, exist_ok=True)
    return target


def apply_file(
    journal: RestoreJournal,
    home: Path,
    rel: str,
    data: bytes,
    *,
    rewrite: Callable[[bytes], bytes] | None = None,
    on_staged: Callable[[int], None] | None = None,
) -> bool:
    """Write one restored file; return False when the journal says it is already applied.

    *data* is the staged, hash-verified bytes. *rewrite* maps them to the bytes that are
    written (path rewrite); the journal keeps both hashes so a rerun compares like with
    like. *on_staged* is a test seam called once the temp file is complete and before the
    rename.
    """
    staged_sha = _sha256(data)
    if journal.is_applied(rel, staged_sha):
        return False
    target = _checked_target(home, rel)
    out = rewrite(data) if rewrite is not None else data
    atomic_write(target, out, fsync=True, on_staged=on_staged)
    journal.mark_applied(rel, staged_sha, _sha256(out) if out != data else None)
    return True
