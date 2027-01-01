"""The derived per-day cache of the Telemetry spend breakdown.

``usage_cost.cost_breakdown`` sums a window of daily token shards
(``<data home>/usage/tokens/YYYY-MM-DD.jsonl``). A shard of a day that is over never grows
again, so its rows are reduced once to a table of the values the breakdown adds
(:mod:`telemetry_spend_day_table`) and kept here, one compressed JSON file per shard in
``<data home>/usage/tokens-derived/``: the next open adds a file's columns up instead of
parsing the rows again.

The files are derived data and never the source of a number. A file answers only while
all of these hold, and is otherwise ignored and rebuilt from that one shard:

* it parses and carries this module's :data:`SCHEMA_VERSION`;
* it was built by the same build (:func:`build_id`: the release, the constants the sums
  depend on, and the zone naive stamps are read in), so an upgrade rebuilds;
* the shard still has the size and modification time the file recorded.

Reading and writing never raise: a cache that cannot be read or written leaves the
breakdown as slow as it was, never wrong. Deleting the directory is always safe.
"""

from __future__ import annotations

import json
import logging
import os
import time
import zlib
from pathlib import Path
from typing import Any

from kiro_crew import __version__
from kiro_crew.atomic_write import atomic_write
from kiro_crew.owner_only_files import mkdirs_owner_only

logger = logging.getLogger(__name__)

#: Bump when the payload's shape, or what a row contributes to it, changes.
SCHEMA_VERSION = 1

#: A file larger than this is not read and is rebuilt. The file holds about 30 compressed
#: bytes per row, so this is a day of over two million rows; a shard's rows are capped
#: per record, not per day, and a bigger file is a day that is rebuilt on every open anyway.
_MAX_FILE_BYTES = 64 * 1024 * 1024


def build_id(*constants: object) -> str:
    """What the sums of a build depend on beyond the shard's bytes.

    The release covers the classification code (channels, categories, model names), the
    *constants* the caller passes cover values it reads from elsewhere, and the process
    zone covers a stamp with no offset, which is read in local time.
    """
    return "|".join((__version__, *map(str, constants), *map(str, time.tzname), str(time.timezone)))


def derived_dir(shard: Path) -> Path:
    """The cache directory beside *shard*'s own, so a moved store moves its cache."""
    return shard.parent.with_name(shard.parent.name + "-derived")


def _cache_path(shard: Path) -> Path:
    return derived_dir(shard) / f"{shard.stem}.json.z"


def load(shard: Path, build: str) -> dict[str, Any] | None:
    """The payload kept for *shard*, or ``None`` when there is none that still holds."""
    try:
        st = shard.stat()
        path = _cache_path(shard)
        if path.stat().st_size > _MAX_FILE_BYTES:
            return None
        doc = json.loads(zlib.decompress(path.read_bytes()))
    except (OSError, ValueError, RecursionError, zlib.error):  # missing, unreadable, corrupt
        return None
    if (
        not isinstance(doc, dict)
        or doc.get("v") != SCHEMA_VERSION
        or doc.get("build") != build
        or doc.get("size") != st.st_size
        or doc.get("mtime_ns") != st.st_mtime_ns
    ):
        return None
    payload = doc.get("payload")
    return payload if isinstance(payload, dict) else None


def store(shard: Path, build: str, stat_before: os.stat_result, payload: dict[str, Any]) -> None:
    """Keep *payload* for *shard*, if the shard is still as *stat_before* found it.

    The caller took *stat_before* before reading the shard: a shard that changed while it
    was read (a late append) gets no file, and the next open reads it again.
    """
    try:
        now = shard.stat()
        if (now.st_size, now.st_mtime_ns) != (stat_before.st_size, stat_before.st_mtime_ns):
            return
        doc = {
            "v": SCHEMA_VERSION,
            "build": build,
            "size": now.st_size,
            "mtime_ns": now.st_mtime_ns,
            "payload": payload,
        }
        directory = _cache_path(shard).parent
        mkdirs_owner_only(directory)
        raw = json.dumps(doc, separators=(",", ":")).encode("utf-8")
        atomic_write(_cache_path(shard), zlib.compress(raw, 3))
    except (OSError, ValueError, TypeError):
        logger.debug("spend day cache: could not keep %s", shard, exc_info=True)
