"""The ``files`` section: disk budgets of the dashboard's file viewer.

``dashboard/file_diff/cache.py`` reads ``diff_cache_max_bytes``: the computed
diffs under ``<data home>/file-diff-cache/``. ``dashboard/file_diff/blob_store.py``
reads ``snapshot_store_max_bytes``: the whole before/after copies of the large
files a chat turn changed, kept under ``<data home>/file-snapshots/`` so
the Files tab can diff them whole.

An owner of the :mod:`kiro_crew.config.sections` facade; it never imports the facade.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from kiro_crew.config.fields import _meta, _safe_int
from kiro_crew.config.sections_defaults import SectionReader

#: The default total size of the file diff cache, ``files.diff_cache_max_bytes``.
DEFAULT_DIFF_CACHE_MAX_BYTES = 4 * 1024 * 1024 * 1024
#: The smallest budget a stored value loads as: one large diff must fit.
MIN_DIFF_CACHE_MAX_BYTES = 64 * 1024 * 1024
#: The largest budget a stored value loads as.
MAX_DIFF_CACHE_MAX_BYTES = 1024 * 1024 * 1024 * 1024

#: ``files.snapshot_store_max_bytes`` default: 2 GiB.
SNAPSHOT_STORE_MAX_BYTES_DEFAULT = 2 * 1024 * 1024 * 1024
#: 0 stores nothing (every large side keeps only the record's top cut); the
#: ceiling keeps a hand-edited value a real number.
SNAPSHOT_STORE_MAX_BYTES_MIN = 0
SNAPSHOT_STORE_MAX_BYTES_MAX = 1024 * 1024 * 1024 * 1024


@dataclass
class FilesConfig:
    """``files``: what the file viewer may keep on disk."""

    diff_cache_max_bytes: int = field(
        default=DEFAULT_DIFF_CACHE_MAX_BYTES,
        metadata=_meta(
            "Diff cache size (bytes)",
            "The most disk space the file viewer's diff cache "
            "($KIROCREW_HOME/file-diff-cache) may use. When a new diff takes it "
            "past this size, the diffs read longest ago are deleted first. "
            "Default 4 GiB; loads clamped to [64 MiB, 1 TiB]. Read when each "
            "diff is stored, so a change applies to the next one.",
        ),
    )
    snapshot_store_max_bytes: int = field(
        default=SNAPSHOT_STORE_MAX_BYTES_DEFAULT,
        metadata=_meta(
            "Snapshot Store Budget (bytes)",
            "Disk space for the whole before and after copies of large files a "
            "chat turn changed, kept so the Files tab can show their complete "
            "diff. Past it the least recently viewed copies are removed and "
            "their diff says the snapshot expired. 0 keeps no copies.",
        ),
    )

    @classmethod
    def from_raw(cls, section: object) -> "FilesConfig":
        """Build from a raw ``files`` dict; a non-dict builds the defaults."""
        if not isinstance(section, dict):
            return cls()
        reader = SectionReader(cls, section)
        return cls(
            diff_cache_max_bytes=reader.read(
                "diff_cache_max_bytes",
                _safe_int,
                MIN_DIFF_CACHE_MAX_BYTES,
                MAX_DIFF_CACHE_MAX_BYTES,
            ),
            snapshot_store_max_bytes=reader.read(
                "snapshot_store_max_bytes",
                _safe_int,
                SNAPSHOT_STORE_MAX_BYTES_MIN,
                SNAPSHOT_STORE_MAX_BYTES_MAX,
            ),
        )
